"""Replay Haskell's ChainDB state-machine traces over vibe's storage (m7.6.5b, m7.6.5c).

Shared by the follower replay (``test_chaindb_follower_traces.py``, plan
module 6.5b) and the iterator replay (``test_chaindb_iterator_traces.py``,
6.5c). Not a test module.

The traces (``tests/conformance/vectors/storage/chaindb-sm/``, pass 3 of the
storage-model traces, :mod:`vibe.tools.oracle.chaindb_sm_traces`) are
command sequences from Haskell's own ChainDB q-s-m generator
(``Test.Ouroboros.Storage.ChainDB.StateMachine``, ouroboros-consensus
5.5.0.0), each step with the model's response (the response Haskell's real
ChainDB is checked to give) and the model's selected chain and ImmutableDB
after it.

The replay keeps vibe's real ImmutableDB and VolatileDB (in-memory file
system), vibe's followers (``storage/chain_db/follower_impl.py``) and vibe's
iterators (``storage/chain_db/iterator_impl.py``), and moves the rest of the
ChainDB to what Haskell recorded, as Haskell's ChainDB does it:

* ``AddBlock`` stores the block in the VolatileDB unless ``chainSelSync``
  ignores it (ChainSel.hs:419-446): a block no newer than the anchor of
  ``getCurrentChain`` (the newest ``k`` headers of ``cdbChain``,
  ``olderThanImmTip``, ChainSel.hs:572-583) is not stored, and the
  VolatileDB skips a block it holds (``putBlockImpl``). A block ``cdbInvalid`` remembers is always one the
  VolatileDB still holds (``garbageCollectBlocks`` forgets invalid blocks
  older than the GC slot, Background.hs:453-458), so that check adds nothing.
  A new selected chain is installed as ``ChainSel.switchTo`` does
  (ChainSel.hs:903-958): the ``ChainDiff`` from ``Diff.diff`` (plan module
  6.2's ``chain_diff``), then ``fhSwitchFork`` on every follower with
  ``anchorNewest rollback`` of the old fragment when the rollback is
  positive, then the new ``cdbChain``;
* ``PersistBlks`` / ``PersistBlksThenGC`` append the model's new ImmutableDB
  blocks and drop them from ``cdbChain`` (``copyToImmutableDB``,
  Background.hs:161-230), then garbage-collect the VolatileDB at the
  ImmutableDB tip's slot (``persistBlks``, StateMachine.hs:553-559;
  ``garbageCollectBlocks``, Background.hs:453-458);
* ``Close`` runs ``closeAllFollowers`` and ``closeAllIterators`` and closes
  the VolatileDB; ``Reopen`` reopens it from the same file system and
  ``WipeVolatileDB`` (StateMachine.hs:536-547) from an empty one, each in a
  new ChainDB (``StateMachine.reopen``, :454-458) over the same ImmutableDB:
  old followers and iterators then see ``ClosedDBError``. Reopening parses
  the files again and picks the write file as ``mkOpenStateHelper`` does
  (VolatileDB/Impl/State.hs:376-387), so later appends and garbage
  collections see Haskell's file layout.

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
import functools
import io
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cbor2

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    AnchoredFragment,
    anchor_from_block,
)
from vibe.cardano.network.block import (
    GENESIS_HASH,
    ORIGIN,
    AddBlock,
    BlockHash,
    ChainHash,
    HeaderFields,
    Origin,
    Point,
    RollBack,
)
from vibe.cardano.storage.chain_db import chain_diff
from vibe.cardano.storage.chain_db.api import (
    ClosedDBError,
    ClosedFollowerError,
    InvalidIteratorRange,
)
from vibe.cardano.storage.chain_db.follower import ChainType
from vibe.cardano.storage.chain_db.follower_impl import (
    FollowerEnv,
    close_all_followers,
    new_follower,
    notify_switch_fork,
)
from vibe.cardano.storage.chain_db.iterator import (
    ForkTooOld,
    IteratorBlockGCed,
    IteratorExhausted,
    IteratorResult,
    MissingBlock,
)
from vibe.cardano.storage.chain_db.iterator_impl import (
    IteratorEnv,
    close_all_iterators,
    new_iterator,
)
from vibe.cardano.storage.immutable_db.api import (
    BinaryBlockInfo,
    BlockComponent,
    GetApply,
    GetPure,
    StreamFromExclusive,
    StreamFromInclusive,
    StreamToInclusive,
    get_tip_anchor,
    iterator_to_list,
    stream_all,
)
from vibe.cardano.storage.immutable_db.chunks import ChunkSize, UniformChunkSize
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db
from vibe.cardano.storage.volatile_db.types import mk_blocks_per_file
from vibe.cardano.testing.fakes.fs import SimHasFS
from vibe.tools.oracle import chaindb_sm_traces as sm

#: ``volMaxBlocksPerFile`` of the minimal ChainDB arguments the q-s-m test
#: uses (``mkArgs``, StateMachine.hs:2599-2634; Test/Util/ChainDB.hs:119).
VOL_BLOCKS_PER_FILE = 4

FOLLOWER_COMMANDS = ("NewFollower", "FollowerInstruction", "FollowerForward", "FollowerClose")
ITERATOR_COMMANDS = ("Stream", "IteratorNext", "IteratorNextGCed", "IteratorClose")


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
# JSON forms of vibe's answers (chaindb_sm_traces.JSON_FORM; the exporter's
# pointJ, realPointJ, streamFromJ, iterResultJ, unknownRangeJ, errorJ)
# ---------------------------------------------------------------------------


def point_j(p: Any) -> Any:
    if isinstance(p, Origin):
        return "origin"
    return {"hash": int_hash(p.hash), "slot": p.slot}


def point_of(j: Any) -> Any:
    if j == "origin":
        return ORIGIN
    return Point(slot=j["slot"], hash=raw_hash(j["hash"]))


def real_point_j(p: RealPoint) -> dict[str, int]:
    return {"hash": int_hash(p.hash), "slot": p.slot}


def real_point_of(j: dict[str, int]) -> RealPoint:
    return RealPoint(slot=j["slot"], hash=raw_hash(j["hash"]))


def stream_from_of(j: dict[str, Any]) -> Any:
    if "inclusive" in j:
        return StreamFromInclusive(real_point_of(j["inclusive"]))
    return StreamFromExclusive(point_of(j["exclusive"]))


def stream_from_j(f: Any) -> dict[str, Any]:
    if isinstance(f, StreamFromInclusive):
        return {"inclusive": real_point_j(f.point)}
    return {"exclusive": point_j(f.point)}


def stream_to_of(j: dict[str, Any]) -> StreamToInclusive:
    return StreamToInclusive(real_point_of(j["inclusive"]))


def stream_to_j(t: StreamToInclusive) -> dict[str, Any]:
    return {"inclusive": real_point_j(t.point)}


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


def iter_result_j(r: Any) -> dict[str, Any]:
    """``iterResultJ``: ``IteratorExhausted | IteratorResult b | IteratorBlockGCed pt``."""
    if isinstance(r, IteratorExhausted):
        return {"tag": "IteratorExhausted"}
    if isinstance(r, IteratorResult):
        return {"tag": "IteratorResult", "value": components_j(r.value)}
    assert isinstance(r, IteratorBlockGCed), r
    return {"point": real_point_j(r.point), "tag": "IteratorBlockGCed"}


def unknown_range_j(u: Any) -> dict[str, Any]:
    """``unknownRangeJ``: ``MissingBlock pt | ForkTooOld from``."""
    if isinstance(u, MissingBlock):
        return {"point": real_point_j(u.point), "tag": "MissingBlock"}
    assert isinstance(u, ForkTooOld), u
    return {"from": stream_from_j(u.stream_from), "tag": "ForkTooOld"}


async def _answer(coro: Any, ok: Any) -> dict[str, Any]:
    try:
        res = await coro
    except ClosedDBError:
        return {"error": "ClosedDBError"}
    except ClosedFollowerError:
        return {"error": "ClosedFollowerError"}
    except InvalidIteratorRange as e:
        return {
            "error": "InvalidIteratorRange",
            "from": stream_from_j(e.stream_from),
            "to": stream_to_j(e.stream_to),
        }
    return ok(res)


def iterator_result_gced_eq(got: dict[str, Any], want: dict[str, Any]) -> bool:
    """``Eq (IteratorResultGCed blk)`` with ``got`` the real ChainDB's answer and ``want`` the model's.

    The model answers ``IteratorBlockGCed`` for a block it no longer holds
    (``Model.iteratorNext``, Model.hs:776-797); the real ChainDB may still
    have it, because the VolatileDB deletes whole files. So any real answer
    matches a model ``IteratorBlockGCed``; otherwise the real answer must
    equal the model's, and a real ``IteratorBlockGCed`` matches nothing else.

    Haskell: ``instance Eq (IteratorResultGCed blk)`` (StateMachine.hs:640-656),
    ``IteratorResultGCed True got == IteratorResultGCed False want``.
    """
    g, w = got["result"], want["result"]
    if g["tag"] == "IteratorBlockGCed" and w["tag"] == "IteratorBlockGCed":
        return True  # not (real1 && real2)
    if g["tag"] == "IteratorBlockGCed":
        return False  # not real1
    if w["tag"] == "IteratorBlockGCed":
        return True  # not real2
    return g == w  # IteratorResult b1 == b2; IteratorExhausted; otherwise False


# ---------------------------------------------------------------------------
# The ChainDB around the followers and iterators
# ---------------------------------------------------------------------------


class Generation:
    """One opened ChainDB (``ChainDBState``): its follower and iterator environments, open until closed."""

    def __init__(self, env: FollowerEnv[HsBlock, HsHeader], it_env: IteratorEnv[HsBlock]) -> None:
        self.env = env
        self.it_env = it_env
        self.open = True

    def get_env(self) -> FollowerEnv[HsBlock, HsHeader]:
        if not self.open:
            raise ClosedDBError()
        return self.env

    def get_it_env(self) -> IteratorEnv[HsBlock]:
        """``getEnv`` around the iterators (``fromChainDbEnv``, Iterator.hs:192-236)."""
        if not self.open:
            raise ClosedDBError()
        return self.it_env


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
        self.vol_fs = SimHasFS()
        self.vol = self._open_vol()
        self.chain: list[int] = []
        self.imm_chain: list[int] = []
        self.iterator_events: list[Any] = []
        self.gen = self._open()
        self.followers: dict[int, Any] = {}
        self.iterators: dict[int, Any] = {}

    def _open_vol(self) -> Any:
        return open_volatile_db(
            VolatileDbArgs(
                check_integrity=_accept,
                codec=VolCodec(self.blocks),
                has_fs=self.vol_fs,
                max_blocks_per_file=mk_blocks_per_file(VOL_BLOCKS_PER_FILE),
            )
        )

    def _open(self) -> Generation:
        """``openDBInternal``: new environments, ``cdbChain`` from the model's chain."""
        env: FollowerEnv[HsBlock, HsHeader] = FollowerEnv(self.imm, self.vol, unnest=_unnest)
        env.write_chain(self._fragment())
        it_env: IteratorEnv[HsBlock] = IteratorEnv(
            self.imm, self.vol, tracer=self.iterator_events.append
        )
        return Generation(env, it_env)

    def _close(self) -> None:
        """``closeDB``: close the followers and iterators, then the VolatileDB."""
        if self.gen.open:
            close_all_followers(self.gen.env)
            close_all_iterators(self.gen.it_env)
            self.gen.open = False
            self.vol.close_db()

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

    def _older_than_imm_tip(self, blk: HsBlock) -> bool:
        """``olderThanImmTip hdr (AF.anchorBlockNo curChain)`` (ChainSel.hs:427-433, :572-583).

        ``curChain`` is ``Query.getCurrentChain``: the newest ``k`` headers of
        ``cdbChain``, so its anchor is the ``k``-th block from the tip or, on
        a shorter fragment, the ImmutableDB tip.
        """
        vol = self.chain[len(self.imm_chain) :]
        if len(vol) > self.k:
            anchor: int | None = vol[-self.k - 1]
        else:
            anchor = self.imm_chain[-1] if self.imm_chain else None
        if anchor is None:
            return False  # an anchor at genesis: ``NotOrigin bNo <= Origin`` is False
        imm_block_no = self.blocks.by_hash[raw_hash(anchor)].header.block_no
        if blk.header.block_no == imm_block_no and blk.header.is_ebb:
            return False
        return blk.header.block_no <= imm_block_no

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

    async def _new_follower(self, ct: ChainType) -> Any:
        """``newFollower``: ``getEnv`` first (ClosedDBError), then ``newFollower`` (Follower.hs:92-129)."""
        gen = self.gen
        return await new_follower(gen.get_env(), gen.get_env, None, ct, ALL_COMPONENTS)

    async def _stream(self, stream_from: Any, stream_to: Any) -> Any:
        """``stream``: ``getEnv`` first (ClosedDBError), then ``newIterator`` over ``fromChainDbEnv`` (Iterator.hs:192-212)."""
        gen = self.gen
        env = gen.get_it_env()
        return await new_iterator(
            env, gen.get_it_env, None, ALL_COMPONENTS, stream_from, stream_to
        )

    async def _iterator_step(self, name: str, cmd: dict[str, Any], resp: dict[str, Any]) -> Any:
        """``Stream``, ``IteratorNext``, ``IteratorNextGCed``, ``IteratorClose`` (StateMachine.hs:488-491)."""
        if name == "Stream":
            mk = self._stream(stream_from_of(cmd["from"]), stream_to_of(cmd["to"]))
            made: list[Any] = []

            def ok(res: Any) -> dict[str, Any]:
                if isinstance(res, MissingBlock | ForkTooOld):
                    return {"range": unknown_range_j(res), "tag": "UnknownRange"}
                made.append(res)
                return {"tag": "Iter"}

            got = await _answer(mk, ok)
            if made:
                # The trace names iterators by the model's ids (``Map.size``
                # of the model's iterators, reset by ``closeDB``).
                assert "iterator" in resp, (resp, got)
                self.iterators[resp["iterator"]] = made[0]
                got = {"iterator": resp["iterator"], "tag": "Iter"}
            return got
        it = self.iterators[cmd["iterator"]]
        if name == "IteratorClose":
            return await _answer(it.iterator_close(), lambda _r: {"tag": "Unit"})
        tag = "IterResult" if name == "IteratorNext" else "IterResultGCed"
        return await _answer(
            it.iterator_next(), lambda r: {"result": iter_result_j(r), "tag": tag}
        )

    async def step(self, s: dict[str, Any]) -> tuple[Any, Any] | None:
        """Run one command; for follower and iterator commands return ``(vibe's answer, Haskell's)``."""
        cmd, resp = s["cmd"], s["resp"]
        name = cmd["cmd"]
        failed = "error" in resp
        out: tuple[Any, Any] | None = None
        if name == "AddBlock":
            blk = self.blocks.add(cmd["block"])
            if not failed and not self._older_than_imm_tip(blk):
                self.vol.put_block(blk)
        elif name == "NewFollower":
            ct = ChainType[cmd["chain_type"]]
            made: list[Any] = []
            got = await _answer(self._new_follower(ct), lambda f: made.append(f) or {"tag": "Flr"})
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
        elif name in ITERATOR_COMMANDS:
            out = (await self._iterator_step(name, cmd, resp), resp)
        elif name == "Close":
            self._close()
        elif name in ("Reopen", "WipeVolatileDB") and not failed:
            self._close()
            if name == "WipeVolatileDB":
                self.vol_fs = SimHasFS()
            self.vol = self._open_vol()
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
            self.iterators.clear()
        elif changed:
            assert name == "AddBlock" and not failed, (name, resp)
            self.switch_to()
        return out


@dataclass(frozen=True, slots=True)
class CaseRef:
    """Where one case of the part files is: its test id ``<file stem>:<case>``,
    its part file and its position there, and the names of its commands.

    The trace modules parametrize over these, not over the decoded cases, so
    collection keeps no steps alive (test memory: each module used to hold
    about 80 MB of decoded steps for the whole session); the ``case``
    fixture loads one through :func:`case_at`.
    """

    id: str
    file: Path
    ordinal: int
    commands: frozenset[str]


def stream_part(f: Path) -> Iterator[sm.Case]:
    """The cases of one part file, read a line at a time."""
    with f.open("rb") as fh:
        yield from sm.iter_cases(fh)


def stream_cases(files: Iterable[Path]) -> Iterator[sm.Case]:
    """Every case of the part files, in order, one at a time."""
    for f in files:
        yield from stream_part(f)


def case_refs(files: Iterable[Path], commands: Iterable[str] | None = None) -> list[CaseRef]:
    """The cases of the part files in order, as :class:`CaseRef` s: every
    case, or only those with one of ``commands``.

    The four trace modules build the same file list, so the files are read
    once (streamed) and the references shared; they hold only names.
    """
    refs = _case_refs(tuple(files))
    if commands is None:
        return list(refs)
    want = frozenset(commands)
    return [r for r in refs if r.commands & want]


@functools.cache
def _case_refs(files: tuple[Path, ...]) -> tuple[CaseRef, ...]:
    return tuple(
        CaseRef(
            f"{f.stem}:{c.header['case']}",
            f,
            n,
            frozenset(s["cmd"]["cmd"] for s in c.steps),
        )
        for f in files
        for n, c in enumerate(stream_part(f))
    )


@functools.lru_cache(maxsize=1)
def load_part(f: Path) -> tuple[sm.Case, ...]:
    """The cases of one part file.

    Only the last file read stays loaded: the ids run file by file, so a
    worker reads each file about once; each trace module clears it at its
    teardown.
    """
    return tuple(sm.load(f.read_bytes()))


def case_at(ref: CaseRef) -> sm.Case:
    """The case ``ref`` names, decoded from its part file."""
    c = load_part(ref.file)[ref.ordinal]
    assert f"{ref.file.stem}:{c.header['case']}" == ref.id, (ref, c.header)
    return c


# ---------------------------------------------------------------------------
# The opened ChainDB (m7.6.6a, m7.6.7b)
# ---------------------------------------------------------------------------
#
# ``ChainDbReplay`` runs the same traces through vibe's opened ChainDB, as
# Haskell's q-s-m does (StateMachine.hs:446-559): the ``ChainDB`` and
# ``Internal`` records of ``openDBInternal args False``
# (``storage/chain_db/impl.py``) with ``intAddBlockRunner`` in a linked
# thread of the case's registry:
#
# * ``open``: ``open_db_internal`` over the replay's ImmutableDB, VolatileDB
#   and LedgerDB file systems, a V2 in-memory LedgerDB over the TestBlock's
#   ``ExtLedgerState`` (no snapshot, so ``initialize`` starts at genesis and
#   replays the ImmutableDB, Impl.hs:195-205) with the ChainDB's volatile
#   suffix (``mkLedgerDbGetVolatileSuffix``), and ``initialChainSelection``
#   from the ImmutableDB tip; ``close``: cancel the runner, then
#   ``closeDB`` (it closes all three databases); ``Reopen`` opens again over
#   the same file systems, ``WipeVolatileDB`` over an emptied VolatileDB
#   file system (StateMachine.hs:536-547);
# * ``AddBlock`` is ``addBlock`` with ``noPunishment`` (StateMachine.hs:
#   521-527): ``addBlockAsync`` on the record, the runner thread's chain
#   selection, then the ``blockProcessed`` tip. The replay then waits until
#   the runner has dropped the block from the queue's points
#   (``processedChainSelMessage``), the quiescent state of Haskell's model;
# * every query, ``NewFollower`` and ``Stream`` goes through the record, so a
#   closed ChainDB answers through ``getEnv``'s ``ClosedDBError``;
# * ``PersistBlks`` / ``PersistBlksThenGC`` are ``persistBlks`` over
#   ``Internal`` (StateMachine.hs:553-559): ``intCopyToImmutableDB``, then,
#   for the GC and a tip after genesis, ``intGarbageCollect`` (the
#   VolatileDB, ``cdbInvalid`` and the LedgerDB); vibe's ImmutableDB must then
#   hold the model's;
# * ``UpdateLedgerSnapshots`` is ``intTryTakeSnapshot`` (StateMachine.hs:
#   500-511): checked on a closed ChainDB (``ClosedDBError``), skipped and
#   counted on an open one (plan module 6.7c; the LedgerDB's
#   ``tryTakeSnapshot`` is 6.4c).
#
# Its ``step`` returns ``(kind, vibe's answer, Haskell's)`` for every
# response it checks; ``kind`` is the command name, ``"chain"`` for the
# model's selected chain (``currentChain``), which vibe's ImmutableDB plus
# ``cdbChain`` must equal after every step, or :data:`SKIPPED_SNAPSHOT`.

CHAIN_SEL_COMMANDS = (
    "AddBlock",
    "GetCurrentChain",
    "GetTipPoint",
    "GetTipBlock",
    "GetIsValid",
    "GetMaxSlotNo",
    "GetBlockComponent",
    "GetGCedBlockComponent",
    "PersistBlks",
    "PersistBlksThenGC",
    "Close",
    "Reopen",
    "WipeVolatileDB",
)

#: The ``kind`` of an ``UpdateLedgerSnapshots`` on an open ChainDB, not checked (6.7c).
SKIPPED_SNAPSHOT = "UpdateLedgerSnapshots skipped"


def is_valid_result_eq(got: dict[str, Any], want: dict[str, Any]) -> bool:
    """``Eq IsValidResult`` with ``got`` the real ChainDB's answer and ``want`` the model's.

    The real ``Nothing`` (validity unknown) matches anything; a real ``Just``
    must equal the model's ``Just``.

    Haskell: ``instance Eq IsValidResult`` (StateMachine.hs:676-692),
    ``realMatchesModel``.
    """
    if "error" in got or "error" in want:
        return got == want
    return got["valid"] is None or got["valid"] == want["valid"]


def gced_block_eq(got: dict[str, Any], want: dict[str, Any]) -> bool:
    """``Eq (MaybeGCedBlock blk)``, real against model: ``eqIfJust`` (StateMachine.hs:603-620)."""
    if "error" in got or "error" in want:
        return got == want
    g, w = got["value"], want["value"]
    return g is None or w is None or g == w


class _HsBlockMeta:
    """``thChainLength``, ``tbIsValid`` and the certificate's round, read from Haskell's bytes.

    ``testBlockToLazyByteString`` is the generic ``Serialise`` encoding
    ``[0, [0, hash, prev, bodyHash, slot, blockNo, chainLength, isEBB],
    [0, forkNo, isValid, maybeCert]]`` (TestBlock.hs:161-230, :323-324), a
    ``Maybe`` being ``[]`` or ``[x]`` and a ``MockPerasCert`` starting with
    its round (Peras/Cert/Mock.hs:54).
    """

    def __init__(self) -> None:
        self._length: dict[bytes, int] = {}
        self._body: dict[bytes, tuple[bool, int | None]] = {}

    def add(self, blk: HsBlock, j: dict[str, Any]) -> None:
        term = cbor2.loads(blk.raw)
        hdr_t, body_t = term[1], term[2]
        assert hdr_t[1] == j["hash"] and hdr_t[6] == j["chain_length"], (hdr_t, j)
        cert = body_t[3]
        round_no = cert[0][0] if cert else None
        assert body_t[2] == j["is_valid"] and (round_no is not None) == j["has_peras_cert"], j
        self._length[blk.header.hash] = hdr_t[6]
        self._body[blk.header.hash] = (body_t[2], round_no)

    def chain_length_of(self, hdr: HsHeader) -> int:
        return self._length[hdr.hash]

    def body_of(self, blk: HsBlock) -> tuple[bool, int | None]:
        return self._body[blk.header.hash]


class ChainDbReplay(Replay):
    """:class:`Replay` through vibe's opened ChainDB: the ``ChainDB`` and ``Internal`` records."""

    def __init__(self, head: dict[str, Any], registry: Any) -> None:
        from vibe.cardano.storage.ledger_db.api import LedgerDbCfg
        from vibe.cardano.storage.ledger_db.args import LedgerDbArgs
        from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs
        from vibe.cardano.testing.chain_db_test_block import (
            TestBlockConfig,
            TestExtLedger,
            chain_sel_config,
            test_ext_genesis,
        )

        # The base replay's state, without its own ImmutableDB and VolatileDB:
        # ``openDBInternal`` opens them, from these file systems.
        self.k = head["k"]
        self.blocks = Blocks()
        self.chunk_info = UniformChunkSize(
            ChunkSize(head["chunk_can_contain_ebb"], head["chunk_size"])
        )
        self.imm_fs = SimHasFS()
        self.vol_fs = SimHasFS()
        self.lgr_fs = SimHasFS()
        self.chain: list[int] = []
        self.imm_chain: list[int] = []
        self.iterator_events: list[Any] = []
        self.followers: dict[int, Any] = {}
        self.iterators: dict[int, Any] = {}
        self.registry = registry
        self.meta = _HsBlockMeta()
        self.tb_cfg = TestBlockConfig(
            k=self.k,
            epoch_size=head["chunk_size"],
            ebbs_allowed=head["chunk_can_contain_ebb"],
            chain_length_of=self.meta.chain_length_of,
            body_of=self.meta.body_of,
        )
        self.cfg = chain_sel_config(self.tb_cfg)
        self.lgr_args = LedgerDbArgs(
            lgr_config=LedgerDbCfg(
                ledger_db_cfg_sec_param=self.k,
                ledger_db_cfg=TestExtLedger(self.tb_cfg),
                ledger_db_cfg_compute_ledger_events=None,
            ),
            lgr_genesis=test_ext_genesis,
            lgr_backend_args=InMemoryArgs(),
            lgr_has_fs=self.lgr_fs,
        )
        self.trace: list[Any] = []
        self.snapshots_skipped = 0
        self.chain_db: Any = None
        self.internal: Any = None
        self.runner: Any = None
        self._open_chain_db()

    # --- open, close (StateMachine.hs:446-464) ---------------------------------------

    def _args(self) -> Any:
        from vibe.cardano.storage.chain_db.args import ChainDbArgs, ChainDbSpecificArgs

        return ChainDbArgs(
            imm_db_args=ImmutableDbArgs(
                has_fs=self.imm_fs,
                chunk_info=self.chunk_info,
                codec_config=ImmCodec(self.blocks),
                check_integrity=_accept,
                spawn=lambda _fn: None,
            ),
            vol_db_args=VolatileDbArgs(
                check_integrity=_accept,
                codec=VolCodec(self.blocks),
                has_fs=self.vol_fs,
                max_blocks_per_file=mk_blocks_per_file(VOL_BLOCKS_PER_FILE),
            ),
            lgr_db_args=self.lgr_args,
            specific=ChainDbSpecificArgs(
                blocks_to_add_size=2,  # ``cdbsBlocksToAddSize = 2`` (mkArgs, StateMachine.hs:2623)
                registry=self.registry,
                tracer=self.trace.append,
                top_level_config=self.cfg,
            ),
        )

    def _open_chain_db(self) -> None:
        """``open``: ``openDBInternal args False``, then ``intAddBlockRunner`` in a linked thread."""
        from vibe.cardano.storage.chain_db.impl import open_db_internal

        self.chain_db, self.internal = open_db_internal(self._args(), False, unnest=_unnest)
        self.runner = self.registry.fork_linked_thread(
            "addBlockRunner", self.internal.int_add_block_runner
        )
        self._sync_chain()

    def _close_chain_db(self) -> None:
        """``close``: ``cancel addBlockAsync``, then ``closeDB``."""
        from vibe.cardano.storage.chain_db.impl import close_db

        self.runner.cancel_thread()
        close_db(self.chain_db.handle)

    def close(self) -> None:
        """End of the case: close the ChainDB (idempotent) and stop the runner."""
        self._close_chain_db()

    def _env(self) -> Any:
        """The open ChainDB's environment (``getEnv``)."""
        from vibe.cardano.storage.chain_db.types import get_env

        return get_env(self.chain_db.handle, lambda e: e)

    def _sync_chain(self) -> None:
        """``self.chain``: the ImmutableDB's hashes, then ``cdbChain``'s; and the anchor invariant."""
        if not self.chain_db.is_open():
            return
        env = self._env()
        frag = env.cdb_chain.read().ic_without_time
        anchor = get_tip_anchor(env.cdb_immutable_db)
        assert frag.anchor == anchor, (
            "cdbChain is not anchored at the ImmutableDB tip",
            frag.anchor,
            anchor,
        )
        self.chain = self.imm_chain + [int_hash(h.hash) for h in frag.to_oldest_first()]

    def _imm_hashes(self) -> list[int]:
        imm = self._env().cdb_immutable_db
        return [int_hash(h) for h in iterator_to_list(stream_all(imm, BlockComponent.GET_HASH))]

    # --- the record ---------------------------------------------------------------------

    async def _new_follower(self, ct: ChainType) -> Any:
        return await self.chain_db.new_follower(None, ct, ALL_COMPONENTS)

    async def _stream(self, stream_from: Any, stream_to: Any) -> Any:
        return await self.chain_db.stream(None, ALL_COMPONENTS, stream_from, stream_to)

    async def _add_block(self, blk: HsBlock) -> dict[str, Any]:
        from vibe.cardano.storage.chain_db.api import add_block, no_punishment
        from vibe.cardano.storage.chain_db.chain_sel_types import member_chain_sel_queue

        res = await add_block(self.chain_db, no_punishment(), blk)
        # ``processedChainSelMessage`` follows ``blockProcessed`` on the
        # runner's thread; wait for it (Haskell's model is then quiescent).
        queue = self._env().cdb_chain_sel_queue
        pt = RealPoint(blk.header.slot, blk.header.hash)
        while member_chain_sel_queue(queue)(pt):
            await asyncio.sleep(0.0005)
        return {"point": point_j(res.point), "tag": "Point"}

    async def _query(self, name: str, cmd: dict[str, Any]) -> dict[str, Any]:
        db = self.chain_db
        if name == "GetCurrentChain":
            frag = db.get_current_chain()
            return {
                "anchor": point_j(frag.anchor_point()),
                "hashes": [int_hash(h.hash) for h in frag.to_oldest_first()],
                "tag": "Chain",
            }
        if name == "GetTipPoint":
            return {"point": point_j(db.get_tip_point()), "tag": "Point"}
        if name == "GetTipBlock":
            blk = await db.get_tip_block()
            return {"hash": None if blk is None else int_hash(blk.header.hash), "tag": "MbBlock"}
        if name == "GetIsValid":
            return {"tag": "IsValid", "valid": db.get_is_valid()(real_point_of(cmd["point"]))}
        if name == "GetMaxSlotNo":
            return {"slot": db.get_max_slot_no().slot, "tag": "MaxSlot"}
        assert name in ("GetBlockComponent", "GetGCedBlockComponent"), name
        c = await db.get_block_component(ALL_COMPONENTS, real_point_of(cmd["point"]))
        tag = "MbAllComponents" if name == "GetBlockComponent" else "MbGCedAllComponents"
        return {"tag": tag, "value": None if c is None else components_j(c)}

    def _persist(self, gc: bool, want_imm: list[int]) -> dict[str, Any]:
        """``persistBlks`` (StateMachine.hs:553-559) over ``Internal``."""
        slot = self.internal.int_copy_to_immutable_db()
        if gc and not isinstance(slot, Origin):
            self.internal.int_garbage_collect(slot)
        got = self._imm_hashes()
        assert got == want_imm, ("vibe's ImmutableDB is not the model's", got, want_imm)
        self.imm_chain = got
        return {"tag": "Unit"}

    async def _closed_or(self, run: Any) -> dict[str, Any]:
        """``run()``'s answer, or the ``ClosedDBError`` a closed ChainDB's ``getEnv`` raises."""
        try:
            res = run()
            if asyncio.iscoroutine(res):
                res = await res
        except ClosedDBError:
            return {"error": "ClosedDBError"}
        return res  # type: ignore[no-any-return]

    # --- the commands (StateMachine.hs:466-551) ----------------------------------------

    async def step(self, s: dict[str, Any]) -> list[tuple[str, Any, Any]]:  # type: ignore[override]
        """Run one command; return the ``(kind, vibe's answer, Haskell's)`` it checks."""
        cmd, resp = s["cmd"], s["resp"]
        name = cmd["cmd"]
        out: list[tuple[str, Any, Any]] = []
        if name in FOLLOWER_COMMANDS or name in ITERATOR_COMMANDS:
            res = await Replay.step(self, {**s, "chain": None, "imm_db": None})
            assert res is not None
            out.append((name, res[0], res[1]))
        elif name == "AddBlock":
            blk = self.blocks.add(cmd["block"])
            self.meta.add(blk, cmd["block"])
            out.append((name, await self._closed_or(lambda: self._add_block(blk)), resp))
        elif name in (
            "GetCurrentChain",
            "GetTipPoint",
            "GetTipBlock",
            "GetIsValid",
            "GetMaxSlotNo",
            "GetBlockComponent",
            "GetGCedBlockComponent",
        ):
            out.append((name, await self._closed_or(lambda: self._query(name, cmd)), resp))
        elif name in ("PersistBlks", "PersistBlksThenGC"):
            want_imm = s["imm_db"] if s["imm_db"] is not None else self.imm_chain
            got = await self._closed_or(
                lambda: self._persist(name == "PersistBlksThenGC", want_imm)
            )
            out.append((name, got, resp))
        elif name == "UpdateLedgerSnapshots":
            try:
                self.internal.int_try_take_snapshot()
            except ClosedDBError:
                out.append((name, {"error": "ClosedDBError"}, resp))
            except NotImplementedError:
                # ``intTryTakeSnapshot`` (StateMachine.hs:500-511): plan module 6.7c.
                self.snapshots_skipped += 1
                out.append((SKIPPED_SNAPSHOT, None, None))
        elif name == "Close":
            self._close_chain_db()
            out.append((name, {"tag": "Unit"}, resp))
        elif name == "Reopen":
            # PRECONDITION: the ChainDB is closed (StateMachine.hs:453-458).
            assert not self.chain_db.is_open(), "Reopen of an open ChainDB"
            self._open_chain_db()
            self.iterators.clear()
            out.append((name, {"tag": "Unit"}, resp))
        elif name == "WipeVolatileDB":
            # ``wipeVolatileDB`` (StateMachine.hs:536-547): close, empty the
            # VolatileDB's file system, reopen, the tip.
            self._close_chain_db()
            self.vol_fs = SimHasFS()
            self._open_chain_db()
            self.iterators.clear()
            out.append(
                (name, {"point": point_j(self.chain_db.get_tip_point()), "tag": "Point"}, resp)
            )
        else:
            raise AssertionError(f"unexpected command {name}")
        self._sync_chain()
        if s["chain"] is not None:
            out.append(("chain", self.chain, s["chain"]))
        return out


async def replay_chain_sel(case: sm.Case) -> tuple[list[tuple[int, str, Any, Any]], int]:
    """Every checked ``(step, kind, vibe's answer, Haskell's)`` of a case under :class:`ChainDbReplay`, and the snapshot skips."""
    from vibe.core.resource_registry import with_registry

    out: list[tuple[int, str, Any, Any]] = []
    with with_registry() as reg:
        r = ChainDbReplay(case.header, reg)
        try:
            for s in case.steps:
                for kind, got, want in await r.step(s):
                    out.append((s["step"], kind, got, want))
        finally:
            r.close()
    return out, r.snapshots_skipped
