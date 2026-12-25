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

import io
from dataclasses import dataclass, field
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

    async def _iterator_step(self, name: str, cmd: dict[str, Any], resp: dict[str, Any]) -> Any:
        """``Stream``, ``IteratorNext``, ``IteratorNextGCed``, ``IteratorClose`` (StateMachine.hs:488-491)."""
        if name == "Stream":
            gen = self.gen

            async def mk() -> Any:
                # ``stream``: ``getEnv`` first (ClosedDBError), then
                # ``newIterator`` over ``fromChainDbEnv`` (Iterator.hs:192-212).
                env = gen.get_it_env()
                return await new_iterator(
                    env,
                    gen.get_it_env,
                    None,
                    ALL_COMPONENTS,
                    stream_from_of(cmd["from"]),
                    stream_to_of(cmd["to"]),
                )

            made: list[Any] = []

            def ok(res: Any) -> dict[str, Any]:
                if isinstance(res, MissingBlock | ForkTooOld):
                    return {"range": unknown_range_j(res), "tag": "UnknownRange"}
                made.append(res)
                return {"tag": "Iter"}

            got = await _answer(mk(), ok)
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


def cases(files: list[Any]) -> list[tuple[str, sm.Case]]:
    """Every case of the part files, with a test id ``<file stem>:<case>``."""
    out: list[tuple[str, sm.Case]] = []
    for f in files:
        for c in sm.load(f.read_bytes()):
            out.append((f"{f.stem}:{c.header['case']}", c))
    return out
