"""Replay Haskell's ChainDB state-machine traces against vibe's followers (m7.6.5b).

The traces (``tests/conformance/vectors/storage/chaindb-sm/``, pass 3 of the
storage-model traces, :mod:`vibe.tools.oracle.chaindb_sm_traces`) are
command sequences from Haskell's own ChainDB q-s-m generator
(``Test.Ouroboros.Storage.ChainDB.StateMachine``, ouroboros-consensus
5.5.0.0), each step with the model's response (the response Haskell's real
ChainDB is checked to give) and the model's selected chain and ImmutableDB
after it.

The replay keeps vibe's real ImmutableDB and VolatileDB (in-memory file
system) and vibe's followers (``storage/chain_db/follower_impl.py``) and
moves the rest of the ChainDB to what Haskell recorded, as Haskell's ChainDB
does it:

* ``AddBlock`` stores the block in the VolatileDB; a new selected chain is
  installed as ``ChainSel.switchTo`` does (ChainSel.hs:903-958): the
  ``ChainDiff`` from ``Diff.diff`` (plan module 6.2's ``chain_diff``), then
  ``fhSwitchFork`` on every follower with ``anchorNewest rollback`` of the
  old fragment when the rollback is positive, then the new ``cdbChain``;
* ``PersistBlks`` / ``PersistBlksThenGC`` append the model's new ImmutableDB
  blocks and drop them from ``cdbChain`` (``copyToImmutableDB``,
  Background.hs:161-230), then garbage-collect the VolatileDB at the
  ImmutableDB tip's slot (``garbageCollect``, Background.hs:252-280);
* ``Close`` runs ``closeAllFollowers``; ``Reopen`` and ``WipeVolatileDB``
  open a new ChainDB (``StateMachine.reopen``, StateMachine.hs:454-458) over
  the same ImmutableDB (and a new VolatileDB for the wipe): old followers
  then see ``ClosedDBError``.

Every ``NewFollower``, ``FollowerInstruction``, ``FollowerForward`` and
``FollowerClose`` response must equal Haskell's, components included (the
raw header bytes are Haskell's).

Blocks keep Haskell's bytes: ``raw`` is ``testBlockToLazyByteString`` and the
header is ``serialise testHeader`` at offset 2. A ``TestHeaderHash`` is an
``Int``; vibe's ImmutableDB index stores 32-byte hashes, so the replay uses
its 8-byte big-endian form (``Binary``, as ``toRawHash``) behind 24 zero
bytes. Haskell's ``testBlockIsValid`` recomputes ``hashable`` hashes vibe
does not port, so the integrity check accepts every block: no trace corrupts
a file.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    AnchoredFragment,
    anchor_from_block,
)
from vibe.cardano.network.block import (
    GENESIS_HASH,
    AddBlock,
    BlockHash,
    ChainHash,
    HeaderFields,
    Origin,
    Point,
    RollBack,
)
from vibe.cardano.storage.chain_db import chain_diff
from vibe.cardano.storage.chain_db.api import ClosedDBError, ClosedFollowerError
from vibe.cardano.storage.chain_db.follower import ChainType
from vibe.cardano.storage.chain_db.follower_impl import (
    FollowerEnv,
    close_all_followers,
    new_follower,
    notify_switch_fork,
)
from vibe.cardano.storage.immutable_db.api import (
    BinaryBlockInfo,
    BlockComponent,
    GetApply,
    GetPure,
)
from vibe.cardano.storage.immutable_db.chunks import ChunkSize, UniformChunkSize
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db
from vibe.cardano.storage.volatile_db.types import mk_blocks_per_file
from vibe.cardano.testing.fakes.fs import SimHasFS
from vibe.tools.oracle import chaindb_sm_traces as sm

REPO = Path(__file__).resolve().parents[3]
VENDOR = REPO / "vendor/ouroboros-consensus"
#: ``volMaxBlocksPerFile`` of the minimal ChainDB arguments the q-s-m test
#: uses (``mkArgs``, StateMachine.hs:2599-2634; Test/Util/ChainDB.hs:119).
VOL_BLOCKS_PER_FILE = 4

_FILES = sorted(sm.OUT_DIR.glob("*.jsonl")) if sm.OUT_DIR.exists() else []
pytestmark = pytest.mark.skipif(not _FILES, reason="pass-3 traces not generated")


# ---------------------------------------------------------------------------
# Haskell's storage TestBlock, with Haskell's bytes
# ---------------------------------------------------------------------------


def raw_hash(h: int) -> bytes:
    """``toRawHash`` of a ``TestHeaderHash`` (``Binary.encode``) behind 24 zero bytes."""
    return bytes(24) + h.to_bytes(8, "big", signed=True)


def int_hash(b: bytes) -> int:
    return int.from_bytes(b[24:], "big", signed=True)


@dataclass(frozen=True, slots=True)
class HsHeader:
    """``Header TestBlock`` (TestBlock.hs:178-195), with its serialisation."""

    hash: bytes
    prev_hash: ChainHash
    slot: int
    block_no: int
    ebb_epoch: int | None
    raw: bytes = field(repr=False)

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=self.slot, block_no=self.block_no, hash=self.hash)

    @property
    def is_ebb(self) -> bool:
        return self.ebb_epoch is not None

    def header_is_ebb(self) -> int | None:
        return self.ebb_epoch


@dataclass(frozen=True, slots=True)
class HsBlock:
    """``TestBlock`` (TestBlock.hs:161-166) as its ``EncodeDisk`` bytes."""

    header: HsHeader
    raw: bytes = field(repr=False)

    def get_header(self) -> HsHeader:
        return self.header

    def get_header_fields(self) -> HeaderFields:
        return self.header.get_header_fields()


class Blocks:
    """Every block a trace adds, by hash and by bytes (the codecs decode by lookup)."""

    def __init__(self) -> None:
        self.by_hash: dict[bytes, HsBlock] = {}
        self.by_raw: dict[bytes, HsBlock] = {}
        self.hdr_by_raw: dict[bytes, HsHeader] = {}

    def add(self, j: dict[str, Any]) -> HsBlock:
        raw = bytes.fromhex(j["raw"])
        off, size = j["header_offset"], j["header_size"]
        prev: ChainHash = (
            GENESIS_HASH if j["prev"] == "genesis" else BlockHash(raw_hash(j["prev"]))
        )
        hdr = HsHeader(
            raw_hash(j["hash"]), prev, j["slot"], j["block_no"], j["ebb"], raw[off : off + size]
        )
        blk = HsBlock(hdr, raw)
        self.by_hash[hdr.hash] = blk
        self.by_raw[raw] = blk
        self.hdr_by_raw[hdr.raw] = hdr
        return blk


def _disk_block_size(buf: Any, offset: int) -> int:
    """The extent of the CBOR term (``[0, header, body]``) at ``offset``."""
    fp = io.BytesIO(bytes(buf)[offset:])
    cbor2.CBORDecoder(fp).decode()
    return fp.tell()


class ImmCodec:
    """``EncodeDisk``/``DecodeDisk``/``HasBinaryBlockInfo`` of ``TestBlock`` (TestBlock.hs:847-880)."""

    def __init__(self, blocks: Blocks) -> None:
        self.blocks = blocks

    def encode_disk(self, blk: HsBlock) -> bytes:
        return blk.raw

    def get_binary_block_info(self, blk: HsBlock) -> BinaryBlockInfo:
        return BinaryBlockInfo(2, len(blk.header.raw))

    def decode_disk(self, raw: bytes) -> HsBlock:
        return self.blocks.by_raw[bytes(raw)]

    def reconstruct_prefix_len(self) -> int:
        return 0

    def reconstruct_nested_ctxt(self, prefix: bytes, block_size: int) -> object:
        return "CtxtTestBlock"

    def decode_disk_dep(self, ctxt: object, raw_header: bytes) -> HsHeader:
        return self.blocks.hdr_by_raw[bytes(raw_header)]

    def disk_block_size(self, buf: Any, offset: int) -> int:
        return _disk_block_size(buf, offset)

    def block_prev_hash(self, blk: HsBlock) -> ChainHash:
        return blk.header.prev_hash


class VolCodec(ImmCodec):
    """The VolatileDB side of the same codec."""

    def get_nested_ctxt(self, blk: HsBlock) -> object:
        return "CtxtTestBlock"

    def get_binary_block_info(self, blk: HsBlock) -> tuple[int, int]:  # type: ignore[override]
        return 2, len(blk.header.raw)

    def block_hash(self, blk: HsBlock) -> bytes:
        return blk.header.hash

    def block_slot(self, blk: HsBlock) -> int:
        return blk.header.slot

    def block_no(self, blk: HsBlock) -> int:
        return blk.header.block_no

    def block_to_is_ebb(self, blk: HsBlock) -> bool:
        return blk.header.is_ebb


def _unnest(hdr: HsHeader) -> tuple[object, bytes]:
    """``unnest`` + ``encodeDiskDep`` (TestBlock.hs:862-880): the header's own bytes."""
    return "CtxtTestBlock", hdr.raw


def _accept(_blk: Any) -> bool:
    return True


_COMPONENTS = (
    BlockComponent.GET_VERIFIED_BLOCK,
    BlockComponent.GET_BLOCK,
    BlockComponent.GET_HEADER,
    BlockComponent.GET_RAW_BLOCK,
    BlockComponent.GET_RAW_HEADER,
    BlockComponent.GET_HASH,
    BlockComponent.GET_SLOT,
    BlockComponent.GET_IS_EBB,
    BlockComponent.GET_BLOCK_SIZE,
    BlockComponent.GET_HEADER_SIZE,
    BlockComponent.GET_NESTED_CTXT,
)


def _all_components() -> Any:
    """``allComponents`` (StateMachine.hs:347-378) as a tuple."""
    spec: Any = GetPure(())
    for c in _COMPONENTS:
        spec = GetApply(GetApply(GetPure(lambda acc: lambda x: (*acc, x)), spec), c)
    return spec


ALL_COMPONENTS = _all_components()


# ---------------------------------------------------------------------------
# JSON forms of vibe's answers (chaindb_sm_traces.JSON_FORM)
# ---------------------------------------------------------------------------


def point_j(p: Any) -> Any:
    if isinstance(p, Origin):
        return "origin"
    return {"hash": int_hash(p.hash), "slot": p.slot}


def point_of(j: Any) -> Any:
    from vibe.cardano.network.block import ORIGIN

    if j == "origin":
        return ORIGIN
    return Point(slot=j["slot"], hash=raw_hash(j["hash"]))


def components_j(c: tuple[Any, ...]) -> dict[str, Any]:
    vblk, blk, hdr, raw_blk, raw_hdr, h, slot, is_ebb, blk_size, hdr_size, ctxt = c
    assert ctxt == "CtxtTestBlock"
    return {
        "block": int_hash(blk.header.hash),
        "block_size": blk_size,
        "hash": int_hash(h),
        "header": int_hash(hdr.hash),
        "header_size": hdr_size,
        "is_ebb": is_ebb,
        "raw_block": bytes(raw_blk).hex(),
        "raw_header": bytes(raw_hdr).hex(),
        "slot": slot,
        "verified_block": int_hash(vblk.header.hash),
    }


def update_j(u: Any) -> dict[str, Any]:
    if u is None:
        return {"tag": "MbChainUpdate", "update": None}
    if isinstance(u, RollBack):
        return {"tag": "MbChainUpdate", "update": {"point": point_j(u.point), "tag": "RollBack"}}
    assert isinstance(u, AddBlock)
    return {"tag": "MbChainUpdate", "update": {"tag": "AddBlock", "value": components_j(u.block)}}


async def _answer(coro: Any, ok: Any) -> dict[str, Any]:
    try:
        res = await coro
    except ClosedDBError:
        return {"error": "ClosedDBError"}
    except ClosedFollowerError:
        return {"error": "ClosedFollowerError"}
    return ok(res)


# ---------------------------------------------------------------------------
# The ChainDB around the followers
# ---------------------------------------------------------------------------


class Generation:
    """One opened ChainDB (``ChainDBState``): its follower environment, open until closed."""

    def __init__(self, env: FollowerEnv[HsBlock, HsHeader]) -> None:
        self.env = env
        self.open = True

    def get_env(self) -> FollowerEnv[HsBlock, HsHeader]:
        if not self.open:
            raise ClosedDBError()
        return self.env


class Replay:
    def __init__(self, head: dict[str, Any]) -> None:
        self.k = head["k"]
        self.blocks = Blocks()
        chunk = UniformChunkSize(ChunkSize(head["chunk_can_contain_ebb"], head["chunk_size"]))
        self.imm = open_immutable_db(
            ImmutableDbArgs(
                has_fs=SimHasFS(),
                chunk_info=chunk,
                codec_config=ImmCodec(self.blocks),
                check_integrity=_accept,
                spawn=lambda _fn: None,
            )
        )
        self.vol = self._new_vol()
        self.chain: list[int] = []
        self.imm_chain: list[int] = []
        self.gen = self._open()
        self.followers: dict[int, Any] = {}

    def _new_vol(self) -> Any:
        return open_volatile_db(
            VolatileDbArgs(
                check_integrity=_accept,
                codec=VolCodec(self.blocks),
                has_fs=SimHasFS(),
                max_blocks_per_file=mk_blocks_per_file(VOL_BLOCKS_PER_FILE),
            )
        )

    def _open(self) -> Generation:
        """``openDBInternal``: a new environment, ``cdbChain`` from the model's chain."""
        env: FollowerEnv[HsBlock, HsHeader] = FollowerEnv(self.imm, self.vol, unnest=_unnest)
        env.write_chain(self._fragment())
        return Generation(env)

    def _fragment(self) -> AnchoredFragment[HsHeader]:
        """The model's chain without the ImmutableDB prefix, anchored at the ImmutableDB tip."""
        n = len(self.imm_chain)
        assert self.chain[:n] == self.imm_chain, "the chain must extend the ImmutableDB"
        anchor = (
            ANCHOR_GENESIS
            if n == 0
            else anchor_from_block(self.blocks.by_hash[raw_hash(self.imm_chain[-1])].header)
        )
        hdrs = [self.blocks.by_hash[raw_hash(h)].header for h in self.chain[n:]]
        return AnchoredFragment.from_oldest_first(anchor, hdrs)

    def switch_to(self) -> None:
        """``switchTo`` (ChainSel.hs:903-958): followers first, then ``cdbChain``."""
        env = self.gen.env
        new = self._fragment()
        with env.lock:
            cur = env.chain
            d = chain_diff.diff(cur, new)
            if d.get_rollback > 0:
                notify_switch_fork(env, cur.anchor_newest(d.get_rollback))
            applied = chain_diff.apply(cur, d)
            assert applied is not None
            assert applied.to_oldest_first() == new.to_oldest_first()
            env.write_chain(applied)

    def copy_to_immutable(self, imm_now: list[int], gc: bool) -> None:
        """``copyToImmutableDB`` then ``garbageCollect`` (Background.hs:161-280)."""
        assert imm_now[: len(self.imm_chain)] == self.imm_chain
        for h in imm_now[len(self.imm_chain) :]:
            self.imm.append_block(self.blocks.by_hash[raw_hash(h)])
        self.imm_chain = imm_now
        # ``removeFromChain``: no fork switch, only the anchor moves.
        self.gen.env.write_chain(self._fragment())
        if gc and self.imm_chain:
            self.vol.garbage_collect(self.blocks.by_hash[raw_hash(self.imm_chain[-1])].header.slot)

    async def step(self, s: dict[str, Any]) -> tuple[Any, Any] | None:
        """Run one command; for follower commands return ``(vibe's answer, Haskell's)``."""
        cmd, resp = s["cmd"], s["resp"]
        name = cmd["cmd"]
        failed = "error" in resp
        out: tuple[Any, Any] | None = None
        if name == "AddBlock":
            blk = self.blocks.add(cmd["block"])
            if not failed:
                self.vol.put_block(blk)
        elif name == "NewFollower":
            ct = ChainType[cmd["chain_type"]]
            gen = self.gen

            async def mk() -> Any:
                return await new_follower(gen.get_env(), gen.get_env, None, ct, ALL_COMPONENTS)

            made: list[Any] = []
            got = await _answer(mk(), lambda f: made.append(f) or {"tag": "Flr"})
            if made:
                # Vibe's keys restart at 0 per opened ChainDB; the trace
                # names followers by the model's ids, which never repeat.
                assert "follower" in resp, (resp, got)
                self.followers[resp["follower"]] = made[0]
                got = {"follower": resp["follower"], "tag": "Flr"}
            out = (got, resp)
        elif name == "FollowerInstruction":
            f = self.followers[cmd["follower"]]
            out = (await _answer(f.follower_instruction(), update_j), resp)
        elif name == "FollowerForward":
            f = self.followers[cmd["follower"]]
            pts = [point_of(p) for p in cmd["points"]]
            got = await _answer(
                f.follower_forward(pts),
                lambda p: {"point": None if p is None else point_j(p), "tag": "MbPoint"},
            )
            out = (got, resp)
        elif name == "FollowerClose":
            f = self.followers[cmd["follower"]]
            out = (await _answer(f.follower_close(), lambda _r: {"tag": "Unit"}), resp)
        elif name == "Close":
            if self.gen.open:
                close_all_followers(self.gen.env)
                self.gen.open = False
        elif name in ("Reopen", "WipeVolatileDB") and not failed:
            if self.gen.open:
                close_all_followers(self.gen.env)
                self.gen.open = False
            if name == "WipeVolatileDB":
                self.vol = self._new_vol()
        if s["imm_db"] is not None and s["imm_db"] != self.imm_chain:
            assert name in ("PersistBlks", "PersistBlksThenGC"), name
            self.copy_to_immutable(s["imm_db"], gc=name == "PersistBlksThenGC")
        elif name == "PersistBlksThenGC" and not failed and self.imm_chain:
            self.copy_to_immutable(self.imm_chain, gc=True)
        changed = s["chain"] is not None and s["chain"] != self.chain
        if changed:
            self.chain = s["chain"]
        if name in ("Reopen", "WipeVolatileDB") and not failed:
            self.gen = self._open()
        elif changed:
            assert name == "AddBlock" and not failed, (name, resp)
            self.switch_to()
        return out


def _cases() -> list[tuple[str, sm.Case]]:
    out: list[tuple[str, sm.Case]] = []
    for f in _FILES:
        for c in sm.load(f.read_bytes()):
            out.append((f"{f.stem}:{c.header['case']}", c))
    return out


_CASES = _cases()


@pytest.mark.parametrize(("case"), [c for _, c in _CASES], ids=[i for i, _ in _CASES])
def test_follower_responses_equal_haskell(case: sm.Case) -> None:
    """Every follower response of the case equals Haskell's (the model's, which the real ChainDB gave)."""
    assert case.header["real_ok"], case.header

    async def run() -> int:
        r = Replay(case.header)
        n = 0
        for s in case.steps:
            res = await r.step(s)
            if res is not None:
                got, want = res
                assert got == want, (s["step"], s["cmd"], got, want)
                n += 1
        return n

    asyncio.run(run())


# ---------------------------------------------------------------------------
# The files themselves
# ---------------------------------------------------------------------------


def test_vendored_haskell_modules_match_the_exporter() -> None:
    """The modules the image compiled are the vendored ones at the 5.5.0.0 pin."""
    for rel, digest in sm.HASKELL_MODULES.items():
        assert hashlib.sha256((VENDOR / rel).read_bytes()).hexdigest() == digest, rel


@pytest.mark.parametrize("batch", sm.BATCHES, ids=[b.name for b in sm.BATCHES])
def test_meta_matches_files(batch: sm.Batch) -> None:
    """Each batch's meta names its files' SHA-256 and its coverage, recomputed here."""
    meta = json.loads(batch.meta_path.read_text())
    files = {f.name: f.read_bytes() for f in sm.batch_files(batch)}
    assert meta["files"] == {n: hashlib.sha256(d).hexdigest() for n, d in sorted(files.items())}
    cases = [c for d in files.values() for c in sm.load(d)]
    assert meta["coverage"] == sm.coverage(cases)
    assert all(sm.kept(batch, c) for c in cases)
    assert meta["exporter"]["image_id"] in {
        d for p in sm.PINNED_IMAGES for d in (p.manifest_digest, p.config_digest)
    }
    assert meta["generation"]["seed0"] == batch.seed0
    assert meta["generation"]["count"] == batch.count


def test_traces_reach_every_follower_response() -> None:
    """The follower batch has each kind of follower answer Haskell gives."""
    meta = json.loads(sm.BATCHES[1].meta_path.read_text())
    resps = meta["coverage"]["responses"]
    for kind in (
        "NewFollower Flr",
        "NewFollower ClosedDBError",
        "FollowerInstruction MbChainUpdate/RollBack",
        "FollowerInstruction MbChainUpdate/AddBlock",
        "FollowerInstruction MbChainUpdate/Nothing",
        "FollowerInstruction ClosedFollowerError",
        "FollowerForward MbPoint/Just",
        "FollowerForward MbPoint/Nothing",
        "FollowerForward ClosedFollowerError",
        "FollowerClose Unit",
    ):
        assert resps.get(kind, 0) > 0, kind
