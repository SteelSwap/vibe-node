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


# ---------------------------------------------------------------------------
# The ChainDB with vibe's chain selection (m7.6.6a)
# ---------------------------------------------------------------------------
#
# ``ChainSelReplay`` runs the same traces with vibe's ChainSel
# (``storage/chain_db/chain_sel.py``) driving ``cdbChain``, instead of the
# replay copying the model's selected chain:
#
# * ``AddBlock`` is ``addBlock`` with ``noPunishment`` (StateMachine.hs:521-527):
#   ``addBlockAsync``, then what ``addBlockRunner`` does with the message
#   (Background.hs:682-720: ``getChainSelMessage``, ``chainSelSync``,
#   ``processedChainSelMessage``), then the ``blockProcessed`` promise's tip;
# * the ledger is the TestBlock's ``ExtLedgerState``
#   (``vibe.cardano.testing.chain_db_test_block``) in a V2 LedgerDB, opened
#   from genesis plus a replay of the ImmutableDB as ``openDBInternal`` does
#   (Impl.hs:195-205), and every block is resolved from the ImmutableDB or the
#   VolatileDB (``Query.getAnyKnownBlock``);
# * opening, ``Reopen`` and ``WipeVolatileDB`` run ``initialChainSelection``
#   from the ImmutableDB tip (Impl.hs:213-240) with a fresh ``cdbInvalid``;
# * ``PersistBlks`` / ``PersistBlksThenGC`` still follow the model's
#   ImmutableDB, but the copied blocks must be the oldest of vibe's
#   ``cdbChain`` (``copyToImmutableDB``, Background.hs:161-230), and the
#   collection is ``intGarbageCollect`` (Impl.hs:349-353): the VolatileDB, the
#   invalid blocks older than the slot (``garbageCollectBlocks``,
#   Background.hs:453-458) and the LedgerDB (``LedgerDB.garbageCollect``);
# * ``UpdateLedgerSnapshots`` (``intTryTakeSnapshot``) changes nothing chain
#   selection reads and is skipped (snapshots are plan module 6.4).
#
# Its ``step`` returns ``(kind, vibe's answer, Haskell's)`` for every
# response it checks; ``kind`` is the command name, or ``"chain"`` for the
# model's selected chain (``currentChain``), which vibe's ImmutableDB plus
# ``cdbChain`` must equal after every step.

CHAIN_SEL_COMMANDS = (
    "AddBlock",
    "GetCurrentChain",
    "GetTipPoint",
    "GetTipBlock",
    "GetIsValid",
    "WipeVolatileDB",
)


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


def _run_sync(coro: Any) -> Any:
    """Run a coroutine that never suspends (no punishment to await) to its result."""
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value
    coro.close()
    raise AssertionError("initial chain selection suspended")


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


class ChainSelReplay(Replay):
    """:class:`Replay` with vibe's chain selection deciding ``cdbChain``."""

    def __init__(self, head: dict[str, Any]) -> None:
        from vibe.cardano.testing.chain_db_test_block import TestBlockConfig

        self.meta = _HsBlockMeta()
        self.tb_cfg = TestBlockConfig(
            k=head["k"],
            epoch_size=head["chunk_size"],
            ebbs_allowed=head["chunk_can_contain_ebb"],
            chain_length_of=self.meta.chain_length_of,
            body_of=self.meta.body_of,
        )
        self.trace: list[Any] = []
        super().__init__(head)

    # --- opening and closing ---------------------------------------------------------

    def _open_ledger_db(self) -> Any:
        """``LedgerDB.openDB``: genesis, then the ImmutableDB's blocks (Impl.hs:195-205)."""
        from vibe.cardano.storage.chain_db.follower_impl import get_any_known_block_component
        from vibe.cardano.storage.ledger_db.api import LedgerDbCfg
        from vibe.cardano.storage.ledger_db.args import LedgerDbArgs, praos_get_volatile_suffix
        from vibe.cardano.storage.ledger_db.v2.impl import V2InitDB
        from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs
        from vibe.cardano.testing.chain_db_test_block import TestExtLedger, test_ext_genesis

        lcfg = LedgerDbCfg(
            ledger_db_cfg_sec_param=self.k,
            ledger_db_cfg=TestExtLedger(self.tb_cfg),
            ledger_db_cfg_compute_ledger_events=None,
        )
        args = LedgerDbArgs(
            lgr_config=lcfg,
            lgr_genesis=test_ext_genesis,
            lgr_backend_args=InMemoryArgs(),
            lgr_tracer=lambda _ev: None,
        )
        res = args.lgr_backend_args.mk_resources(lambda _ev: None, None)

        def resolve(rp: RealPoint) -> Any:
            return get_any_known_block_component(self.imm, self.vol, BlockComponent.GET_BLOCK, rp)

        init = V2InitDB(args, resolve, praos_get_volatile_suffix(self.k), res)
        db = init.init_from_genesis()
        for h in self.imm_chain:
            db = init.init_reapply_block(lcfg, self.blocks.by_hash[raw_hash(h)], db)
        ldb, _internals = init.mk_ledger_db(db)
        return ldb

    def _open(self) -> Generation:
        """``openDBInternal`` (Impl.hs:180-330) with ``initialChainSelection``."""
        from vibe.cardano.network.blockfetch.consensus_interface import (
            ChainSelStarvationOngoing,
            initial_with_fingerprint,
        )
        from vibe.cardano.storage.chain_db.chain_sel import ChainSelCdb, initial_chain_selection
        from vibe.cardano.storage.chain_db.chain_sel_types import (
            ChainVar,
            InternalChain,
            Var,
            new_chain_sel_queue,
        )
        from vibe.cardano.testing.chain_db_test_block import chain_sel_config

        cfg = chain_sel_config(self.tb_cfg)
        self.ldb = self._open_ledger_db()
        var_invalid: Any = Var(initial_with_fingerprint({}))
        chain = _run_sync(
            initial_chain_selection(
                self.imm, self.vol, self.ldb, self.trace.append, cfg, var_invalid
            )
        )
        cur_ledger = self.ldb.get_volatile_tip()
        with_time = chain.map_anchored_fragment(lambda h: cfg.mk_header_with_time(cur_ledger, h))
        env: FollowerEnv[HsBlock, HsHeader] = FollowerEnv(self.imm, self.vol, unnest=_unnest)
        cvar = ChainVar(env, InternalChain(chain, with_time))
        self.cdb = ChainSelCdb(
            cdb_immutable_db=self.imm,
            cdb_volatile_db=self.vol,
            cdb_ledger_db=self.ldb,
            cdb_chain=cvar,
            cdb_tentative_state=Var(cfg.pipelining.initial_tentative_header_state()),
            cdb_invalid=var_invalid,
            cdb_top_level_config=cfg,
            cdb_tracer=self.trace.append,
            cdb_chain_sel_queue=new_chain_sel_queue(1),
            cdb_chain_sel_starvation=Var(ChainSelStarvationOngoing()),
        )
        self._sync_chain()
        it_env: IteratorEnv[HsBlock] = IteratorEnv(
            self.imm, self.vol, tracer=self.iterator_events.append
        )
        return Generation(env, it_env)

    def _close(self) -> None:
        if self.gen.open:
            super()._close()
            self.ldb.close_db()

    def _sync_chain(self) -> None:
        """``self.chain``: the ImmutableDB's hashes, then ``cdbChain``'s."""
        frag = self.cdb.cdb_chain.read().ic_without_time
        self.chain = self.imm_chain + [int_hash(h.hash) for h in frag.to_oldest_first()]

    # --- copyToImmutableDB and garbage collection ------------------------------------

    def copy_to_immutable(self, imm_now: list[int], gc: bool) -> None:
        """``copyToImmutableDB`` then ``intGarbageCollect`` (Background.hs:161-230; Impl.hs:349-353)."""
        from vibe.cardano.network.blockfetch.consensus_interface import WithFingerprint
        from vibe.cardano.storage.chain_db.chain_sel_types import InternalChain

        assert imm_now[: len(self.imm_chain)] == self.imm_chain
        new = imm_now[len(self.imm_chain) :]
        cvar = self.cdb.cdb_chain
        ic = cvar.read()
        oldest = ic.ic_without_time.to_oldest_first()
        # ``nbToCopy = length curChain - length (getCurrentChain)`` (Background.hs:172-181).
        n_to_copy = max(0, len(oldest) - min(self.k, len(oldest)))
        got = [int_hash(h.hash) for h in oldest[:n_to_copy]]
        assert got == new, ("vibe would copy other blocks than Haskell", got, new)
        for h in new:
            self.imm.append_block(self.blocks.by_hash[raw_hash(h)])
        self.imm_chain = imm_now
        if new:
            # ``removeFromChain``: drop the copied blocks; only the anchor moves.
            n = len(new)
            anchor = anchor_from_block(oldest[n - 1])
            with_time = ic.ic_with_time.to_oldest_first()
            cvar.write(
                InternalChain(
                    AnchoredFragment.from_oldest_first(anchor, oldest[n:]),
                    AnchoredFragment.from_oldest_first(anchor, with_time[n:]),
                )
            )
        if gc and self.imm_chain:
            slot = self.blocks.by_hash[raw_hash(self.imm_chain[-1])].header.slot
            self.vol.garbage_collect(slot)
            w = self.cdb.cdb_invalid.read()
            kept = {
                h: i for h, i in w.forget_fingerprint.items() if i.invalid_block_slot_no >= slot
            }
            # ``fmap`` keeps the fingerprint (``deriving Functor``).
            self.cdb.cdb_invalid.write(WithFingerprint(kept, w.get_fingerprint))
            self.ldb.garbage_collect(slot)

    # --- the commands -----------------------------------------------------------------

    async def _add_block(self, blk: HsBlock) -> dict[str, Any]:
        from vibe.cardano.storage.chain_db.api import no_punishment
        from vibe.cardano.storage.chain_db.chain_sel import add_block_async, chain_sel_sync
        from vibe.cardano.storage.chain_db.chain_sel_types import (
            get_chain_sel_message,
            processed_chain_sel_message,
        )

        cdb = self.cdb
        promise = await add_block_async(cdb, no_punishment(), blk)
        msg = get_chain_sel_message(
            self.trace.append, cdb.cdb_chain_sel_starvation, cdb.cdb_chain_sel_queue
        )
        await chain_sel_sync(cdb, msg)
        processed_chain_sel_message(cdb.cdb_chain_sel_queue, msg)
        res = await promise.block_processed()
        return {"point": point_j(res.point), "tag": "Point"}

    def _query(self, name: str, cmd: dict[str, Any]) -> dict[str, Any]:
        from vibe.cardano.consensus.block.real_point import RealPoint as RP
        from vibe.cardano.storage.chain_db.chain_sel import get_current_chain, get_tip_point
        from vibe.cardano.storage.chain_db.follower_impl import get_any_known_block_component

        cdb = self.cdb
        if name == "GetCurrentChain":
            frag = get_current_chain(cdb)
            return {
                "anchor": point_j(frag.anchor_point()),
                "hashes": [int_hash(h.hash) for h in frag.to_oldest_first()],
                "tag": "Chain",
            }
        if name == "GetTipPoint":
            return {"point": point_j(get_tip_point(cdb)), "tag": "Point"}
        if name == "GetTipBlock":
            tip = get_tip_point(cdb)
            if isinstance(tip, Origin):
                return {"hash": None, "tag": "MbBlock"}
            blk = get_any_known_block_component(
                self.imm, self.vol, BlockComponent.GET_BLOCK, RP(tip.slot, tip.hash)
            )
            return {"hash": int_hash(blk.header.hash), "tag": "MbBlock"}
        assert name == "GetIsValid", name
        # ``Query.getIsValid`` (Query.hs:273-288).
        rp = real_point_of(cmd["point"])
        if rp.hash in cdb.cdb_invalid.read().forget_fingerprint:
            valid: bool | None = False
        elif rp in self.ldb.get_prev_applied():
            valid = True
        else:
            valid = None
        return {"tag": "IsValid", "valid": valid}

    async def step(self, s: dict[str, Any]) -> list[tuple[str, Any, Any]]:  # type: ignore[override]
        """Run one command; return the ``(kind, vibe's answer, Haskell's)`` it checks."""
        cmd, resp = s["cmd"], s["resp"]
        name = cmd["cmd"]
        failed = "error" in resp
        out: list[tuple[str, Any, Any]] = []
        if name in FOLLOWER_COMMANDS or name in ITERATOR_COMMANDS:
            res = await Replay.step(self, {**s, "chain": None, "imm_db": None})
            assert res is not None
            out.append((name, res[0], res[1]))
        elif name == "AddBlock":
            blk = self.blocks.add(cmd["block"])
            self.meta.add(blk, cmd["block"])
            got = {"error": "ClosedDBError"} if not self.gen.open else await self._add_block(blk)
            out.append((name, got, resp))
        elif name in ("GetCurrentChain", "GetTipPoint", "GetTipBlock", "GetIsValid"):
            got = {"error": "ClosedDBError"} if not self.gen.open else self._query(name, cmd)
            out.append((name, got, resp))
        elif name == "Close":
            self._close()
        elif name in ("Reopen", "WipeVolatileDB"):
            assert not failed, resp
            self._close()
            if name == "WipeVolatileDB":
                self.vol_fs = SimHasFS()
            self.vol = self._open_vol()
            self.gen = self._open()
            self.iterators.clear()
            if name == "WipeVolatileDB":
                out.append((name, self._query("GetTipPoint", cmd), resp))
        if s["imm_db"] is not None and s["imm_db"] != self.imm_chain:
            assert name in ("PersistBlks", "PersistBlksThenGC"), name
            self.copy_to_immutable(s["imm_db"], gc=name == "PersistBlksThenGC")
        elif name == "PersistBlksThenGC" and not failed and self.imm_chain:
            self.copy_to_immutable(self.imm_chain, gc=True)
        if self.gen.open:
            self._sync_chain()
        if s["chain"] is not None:
            out.append(("chain", self.chain, s["chain"]))
        return out


async def replay_chain_sel(case: sm.Case) -> list[tuple[int, str, Any, Any]]:
    """Every checked ``(step, kind, vibe's answer, Haskell's)`` of a case under :class:`ChainSelReplay`."""
    r = ChainSelReplay(case.header)
    out: list[tuple[int, str, Any, Any]] = []
    for s in case.steps:
        for kind, got, want in await r.step(s):
            out.append((s["step"], kind, got, want))
    return out
