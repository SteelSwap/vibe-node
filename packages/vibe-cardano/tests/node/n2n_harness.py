"""A node under test for the N2N initiator apps (m7.7.12b, m7.7.12d), after Haskell's peer simulator.

The node is the real ChainSel over the storage TestBlock, its add-block
runner thread, the block-fetch kernel (:mod:`vibe.cardano.node.kernel_fetch`)
with its ``NodeKernel.blockFetchLogic`` thread, and per peer one outbound
connection run by the node's connection layer
(:class:`~vibe.cardano.node.n2n_connection.InitiatorConnection`, m7.7.12d):
the initiator :class:`~vibe.core.multiplexer.mux.Multiplexer` on its own
thread and the four initiator apps (:mod:`vibe.cardano.node.n2n_apps`),
each on its own thread through a
:class:`~vibe.core.multiplexer.thread_channel.LoopChannel`. The other end of
each connection, on a thread and loop of its own over an in-memory bearer
that crosses the two loops, runs scheduled chain-sync, block-fetch and
keep-alive servers and a tx-submission inbound. The chain-sync client runs the node's
header checks (M7.7.13,
:class:`~vibe.cardano.network.chainsync_header_checks.ChainSyncHeaderChecks`) over the
TestBlock's instances
(:func:`~vibe.cardano.testing.chain_db_test_block.test_block_chain_sync_header_checks`):
each header is validated against the header states of the ChainDB's LedgerDB, and its
slot time is its onset under ``neverForksHardForkSummary``, with a clock far past every
onset.

The structure is the peer simulator's (ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-diffusion/test/consensus-test/Test/Consensus/PeerSimulator/``):

* ``Run.hs:418-486`` (``startNode``): per peer a linked thread ("Peer
  overview") with a registry of its own for the peer's threads; the fetch
  and keep-alive registries and the chain-sync handles are the node's.
* ``Run.hs:172-268``: the chain-sync client runs inside
  ``bracketSyncWithFetchClient``; the block-fetch client inside
  ``bracketFetchClient``; ``BlockFetch.hs:173-185``, the keep-alive client
  inside ``bracketKeepAliveClient`` (here the real keep-alive protocol).
* ``Handlers.hs``: the servers' answers (``handlerFindIntersection``,
  ``handlerRequestNext``, ``handlerBlockFetch``, ``handlerSendBlocks``), over a
  block tree and a ``NodeState`` (tip, header and block points) the test moves.
* ``Run.hs:145-158`` (``defaultSchedulerConfig``): timeouts on, LoE, LoP and
  CSJ off, which is the Praos-mode node.

Two departures, both to run real threads instead of IOSim:

* A peer's connection ends when one of its apps fails, or when all of them
  have returned: the node's runner does it, as network-mux tears a
  connection down when a mini-protocol thread throws (``Network/Mux.hs``,
  ``monitor``) and keeps it while the others run. The peer simulator's
  runners catch every exception, so there any end is ``waitAnyThread``'s
  (``Run.hs:482``). Each app's outcome is recorded, as the simulator's
  ``StateViewTracers`` record them. The peer's side keeps its end open once
  its servers have returned, as a Haskell node's inbound governor keeps an
  idle connection for ``protocolIdleTimeout`` (:meth:`Peer.peer_side`), so
  the node's runner closes the connection. As in the
  mux, the runner's teardown can reach an app that is still in a masked
  bracket release (a sibling's unregister, R:43-96, CR:75-207), so a recorded
  outcome can be the teardown's ``AsyncCancelled``: tests check what an app
  raised with :func:`raised`.
* The test moves a peer's ``NodeState`` and waits on the node's state
  instead of a point schedule on a simulated clock.

The ChainDB is built as ``tests/storage/chain_db/test_chain_sel.py:176-298``
builds it (copied, a test module is never imported). Blocks older than
``k`` are copied to the ImmutableDB after each add, as ``copyToImmutableDB``
does in its own thread (CC ``Storage/ChainDB/Impl/Background.hs:161-230``).
"""

from __future__ import annotations

import asyncio
import collections
import concurrent.futures
import io
import itertools
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from fractions import Fraction
from typing import Any

import cbor2

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.block.supports_diffusion_pipelining import (
    update_tentative_header_state,
)
from vibe.cardano.consensus.blockchain_time import RelativeTime, SystemStart
from vibe.cardano.consensus.header_validation import (
    HeaderStateHistory,
    mk_header_state_with_time_from_summary,
)
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
    BlockFetchChainDbView,
    DiffusionPipeliningSupport,
    PraosChainComparison,
)
from vibe.cardano.network.anchored_fragment import (
    AnchoredFragment,
    anchor_from_block,
)
from vibe.cardano.network.block import (
    ORIGIN,
    Origin,
    Point,
    PointOrOrigin,
    Tip,
    block_point,
    encode_point,
    encode_tip,
    tip_from_header,
)
from vibe.cardano.network.blockfetch_client_state import (
    AcknowledgedFetchRequest,
    AddedFetchRequest,
    CompletedFetchBatch,
    FetchRequest,
    RejectedFetchBatch,
    TraceLabelPeer,
)
from vibe.cardano.network.keepalive_protocol import run_keep_alive_server
from vibe.cardano.network.node_to_node import (
    BLOCK_FETCH_MINI_PROTOCOL_NUM,
    CHAIN_SYNC_MINI_PROTOCOL_NUM,
    KEEP_ALIVE_MINI_PROTOCOL_NUM,
    TX_SUBMISSION_MINI_PROTOCOL_NUM,
)
from vibe.cardano.network.txsubmission.cardano_codec import cardano_codec_tx_submission2
from vibe.cardano.network.txsubmission.inbound_v1 import run_tx_submission_inbound
from vibe.cardano.network.txsubmission.null_mempool import (
    DiscardingMempoolWriter,
    EmptyMempoolReader,
)
from vibe.cardano.node.kernel_fetch import (
    BlockFetchKernel,
    init_block_fetch_kernel,
    start_block_fetch_logic,
)
from vibe.cardano.node.n2n_apps import N2NCodecs, N2NInitiatorApps, mk_initiator_apps
from vibe.cardano.node.n2n_connection import (
    ControlMessageBundle,
    InitiatorConnection,
    MiniProtocolOutcome,
    ProtocolTemperature,
)
from vibe.cardano.storage.chain_db import query
from vibe.cardano.storage.chain_db.chain_sel import (
    add_block_async,
    chain_sel_sync,
)
from vibe.cardano.storage.chain_db.chain_sel_types import (
    InternalChain,
    get_chain_sel_message,
    get_max_slot_no_chain_sel_queue,
    member_chain_sel_queue,
    processed_chain_sel_message,
)
from vibe.cardano.storage.chain_db.follower_impl import FollowerEnv
from vibe.cardano.storage.chain_db.query import get_current_chain
from vibe.cardano.storage.chain_db.types import ChainDbEnv
from vibe.cardano.storage.immutable_db.api import BlockComponent
from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db
from vibe.cardano.storage.ledger_db.api import LedgerDbCfg
from vibe.cardano.storage.ledger_db.args import LedgerDbArgs, praos_get_volatile_suffix
from vibe.cardano.storage.ledger_db.v2.impl import V2InitDB
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs
from vibe.cardano.storage.volatile_db.api import get_is_member
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db
from vibe.cardano.storage.volatile_db.types import mk_blocks_per_file
from vibe.cardano.testing.chain_db_test_block import (
    _SIMPLE_CHAIN_ORDER,
    ImmTestBlockCodec,
    TestBlock,
    TestBlockConfig,
    TestBody,
    TestExtLedger,
    TestHeader,
    VolTestBlockCodec,
    _header_from_term,
    chain_sel_config,
    compare_bft_with_ebbs,
    decode_test_block,
    encode_test_block,
    encode_test_header,
    first_block,
    hash_body,
    mk_next_block,
    select_view,
    test_block_chain_sync_header_checks,
    test_block_hard_fork_summary,
    test_block_is_valid,
    test_ext_genesis,
)
from vibe.cardano.testing.fakes.clock import FakeClock
from vibe.cardano.testing.fakes.fs import SimHasFS
from vibe.core.multiplexer import Multiplexer
from vibe.core.resource_registry import AsyncCancelled, asyncio_run, with_registry
from vibe.core.stm import Transaction, TVar, atomically

#: ``k`` of the ChainSel unit tests (Unit.hs:379-380).
K = 2
CHUNK = 100
#: ``blockFetchSize`` of every TestBlock header (any constant: the decision only adds them up).
BLOCK_SIZE = 2000

CS = CHAIN_SYNC_MINI_PROTOCOL_NUM
BF = BLOCK_FETCH_MINI_PROTOCOL_NUM
KA = KEEP_ALIVE_MINI_PROTOCOL_NUM
TX = TX_SUBMISSION_MINI_PROTOCOL_NUM

SYSTEM_START = SystemStart(datetime(2020, 1, 1, tzinfo=UTC))


def fork(i: int, valid: bool = True) -> TestBody:
    """``fork i = TestBody i True`` (Unit.hs:138), optionally invalid."""
    return TestBody(i, valid, None)


def chain(
    n: int,
    *,
    after: TestBlock | None = None,
    fork_no: int = 0,
    slot0: int | None = None,
    invalid_at: int | None = None,
) -> list[TestBlock]:
    """``n`` blocks, one per slot, after ``after`` (genesis if ``None``), on fork ``fork_no``."""
    out: list[TestBlock] = []
    prev = after
    slot = (prev.header.slot + 1 if prev is not None else 0) if slot0 is None else slot0
    for i in range(n):
        body = fork(fork_no, valid=invalid_at != i)
        b = first_block(slot, body) if prev is None else mk_next_block(prev, slot, body)
        out.append(b)
        prev = b
        slot += 1
    return out


def pt(b: TestBlock | None) -> PointOrOrigin:
    return ORIGIN if b is None else block_point(b)


# ---------------------------------------------------------------------------
# Wire codecs: TestBlock headers and blocks inside CBOR byte strings
# ---------------------------------------------------------------------------
#
# The node's N2N codecs wrap a header or block in its era envelope; the
# TestBlock has no era, so it travels as a byte string of its own encoding.


def read_header(d: Any) -> TestHeader:
    return _header_from_term(cbor2.loads(d.decode_bytes()))


def read_block(d: Any) -> TestBlock:
    return decode_test_block(d.decode_bytes())


def test_codecs(_version: object) -> N2NCodecs:
    return N2NCodecs(read_header=read_header, read_block=read_block)


def _cs_roll_forward(b: TestBlock, tip: Tip) -> bytes:
    return b"\x83\x02" + cbor2.dumps(encode_test_header(b.header)) + encode_tip(tip)


def _bf_block(b: TestBlock) -> bytes:
    return b"\x82\x04" + cbor2.dumps(encode_test_block(b))


class _CborReader:
    """Whole CBOR terms from a channel, however the mux splits them into SDUs."""

    def __init__(self, channel: Any) -> None:
        self.channel = channel
        self.buf = b""

    async def next(self) -> Any:
        while True:
            if self.buf:
                fp = io.BytesIO(self.buf)
                try:
                    term = cbor2.CBORDecoder(fp).decode()
                except cbor2.CBORDecodeEOF, EOFError:
                    pass
                else:
                    self.buf = self.buf[fp.tell() :]
                    return term
            self.buf += await self.channel.recv()


def _point_of_term(t: list[Any]) -> PointOrOrigin:
    return ORIGIN if t == [] else Point(slot=t[0], hash=t[1])


# ---------------------------------------------------------------------------
# The block tree and the peer's state (Test.Consensus.BlockTree, PointSchedule)
# ---------------------------------------------------------------------------


class BlockTree:
    """Every block a peer may serve, each with its path from genesis (``deforestBlockTree``)."""

    def __init__(self, *chains: list[TestBlock]) -> None:
        self.paths: dict[bytes, tuple[TestBlock, ...]] = {}
        for c in chains:
            for b in c:
                parent = b.header.prev_hash
                before = () if not hasattr(parent, "hash") else self.paths[parent.hash]
                self.paths[b.header.hash] = (*before, b)

    def path(self, b: TestBlock | None) -> tuple[TestBlock, ...]:
        return () if b is None else self.paths[b.header.hash]

    def find_fragment(self, p: PointOrOrigin) -> tuple[TestBlock, ...] | None:
        """``findFragment``: the blocks from genesis to ``p``; ``None`` if not in the tree."""
        if isinstance(p, Origin):
            return ()
        path = self.paths.get(p.hash)
        return path if path is not None and block_point(path[-1]) == p else None

    def is_ancestor_of(self, a: TestBlock | None, d: TestBlock | None) -> bool:
        """``isAncestorOf`` over ``WithOrigin`` blocks (BlockTree.hs:307-320)."""
        if a is None:
            return True
        if d is None:
            return False
        pa, pd = self.path(a), self.path(d)
        return pd[: len(pa)] == pa

    def find_path(
        self, source: PointOrOrigin, target: PointOrOrigin
    ) -> tuple[bool, PointOrOrigin, tuple[TestBlock, ...]]:
        """``findPath source target`` (BlockTree.hs:178-191): (anchored at source, anchor, suffix)."""
        sf, tf = self.find_fragment(source), self.find_fragment(target)
        if sf is None or tf is None:
            raise AssertionError("findPath: intersection and header point should be in the tree")
        n = 0
        while n < min(len(sf), len(tf)) and sf[n] == tf[n]:
            n += 1
        anchor = ORIGIN if n == 0 else block_point(tf[n - 1])
        return anchor == source, anchor, tf[n:]


@dataclass(frozen=True)
class NodeState:
    """``NodeState``: the tip, header and block points a peer has reached (PointSchedule.hs)."""

    tip: TestBlock | None = None
    header: TestBlock | None = None
    block: TestBlock | None = None


def banal(b: TestBlock | None) -> NodeState:
    """Tip, header and block point all at ``b`` (``banalSchedulePoints``, Rollback.hs:157-162)."""
    return NodeState(b, b, b)


# ---------------------------------------------------------------------------
# The scheduled servers (Handlers.hs)
# ---------------------------------------------------------------------------

_AWAIT = object()


class _ServedState:
    """A peer's ``NodeState`` on the connection loop; servers wait for it to change."""

    def __init__(self, tree: BlockTree, state: NodeState) -> None:
        self.tree = tree
        self.state = state
        self.version = 0
        self._changed = asyncio.Event()

    def set(self, state: NodeState) -> None:
        self.state = state
        self.version += 1
        self._changed.set()
        self._changed = asyncio.Event()

    async def wait_change(self, version: int) -> None:
        while self.version == version:
            await self._changed.wait()


def _tip_of(b: TestBlock | None) -> Tip:
    return Tip(ORIGIN, 0) if b is None else tip_from_header(b.header)


async def chain_sync_server(channel: Any, served: _ServedState, sent: list[Any]) -> None:
    """The scheduled chain-sync server (ScheduledChainSyncServer.hs, ``handlerFindIntersection``
    and ``handlerRequestNext``, Handlers.hs): answers from the current ``NodeState``, waiting
    for it to change when it has nothing to say.
    """
    tree = served.tree
    reader = _CborReader(channel)
    intersection: PointOrOrigin = ORIGIN

    def request_next() -> Any:
        nonlocal intersection
        st = served.state
        tip = _tip_of(st.tip)
        at_source, anchor, suffix = tree.find_path(intersection, pt(st.header))
        if at_source and not suffix:
            # TraceChainIsFullyServed / TraceIntersectionIsHeaderPoint
            return _AWAIT if tree.is_ancestor_of(st.tip, st.header) else None
        if at_source:
            nxt = suffix[0]
            intersection = block_point(nxt)
            sent.append(("RollForward", block_point(nxt)))
            return _cs_roll_forward(nxt, tip)
        if not suffix:
            return None  # TraceIntersectionIsStrictDescendentOfHeaderPoint
        intersection = anchor
        sent.append(("RollBackward", anchor))
        return b"\x83\x03" + encode_point(anchor) + encode_tip(tip)

    while True:
        msg = await reader.next()
        if msg == [7]:  # MsgDone
            return
        if msg[0] == 4:  # MsgFindIntersect
            st = served.state
            frag = tree.find_fragment(pt(st.tip))
            assert frag is not None
            on = {ORIGIN, *(block_point(b) for b in frag)}
            found = next((p for p in map(_point_of_term, msg[1]) if p in on), None)
            if found is None:
                await channel.send(b"\x82\x06" + encode_tip(_tip_of(st.tip)))
            else:
                intersection = found
                await channel.send(b"\x83\x05" + encode_point(found) + encode_tip(_tip_of(st.tip)))
            continue
        assert msg == [0], msg  # MsgRequestNext
        awaited = False
        while True:
            v = served.version
            r = request_next()
            if r is _AWAIT:
                if not awaited:
                    await channel.send(b"\x81\x01")  # MsgAwaitReply
                    awaited = True
            elif r is not None:
                await channel.send(r)
                break
            await served.wait_change(v)


async def block_fetch_server(channel: Any, served: _ServedState, sent: list[Any]) -> None:
    """The scheduled block-fetch server (``handlerBlockFetch``, ``handlerSendBlocks``, Handlers.hs):
    a block goes out once the block point has reached it, or once the schedule rolled back past it.
    """
    tree = served.tree
    reader = _CborReader(channel)
    while True:
        msg = await reader.next()
        if msg == [1]:  # MsgClientDone
            return
        assert msg[0] == 0, msg  # MsgRequestRange
        frm, to = _point_of_term(msg[1]), _point_of_term(msg[2])
        frag = tree.find_fragment(to)
        assert frag is not None, "BlockFetch: Could not find upper range bound in the block tree"
        start = next(i for i, b in enumerate(frag) if block_point(b) == frm)
        await channel.send(b"\x81\x02")  # MsgStartBatch
        for nxt in frag[start:]:
            while True:
                v = served.version
                st = served.state
                compensate = (
                    not tree.is_ancestor_of(nxt, st.header)
                    and tree.is_ancestor_of(st.block, st.header)
                    and not tree.is_ancestor_of(st.block, nxt)
                )
                if tree.is_ancestor_of(nxt, st.block) or compensate:
                    break
                await served.wait_change(v)  # TraceBlockPointIsBehind
            sent.append(("Block", block_point(nxt)))
            await channel.send(_bf_block(nxt))
        await channel.send(b"\x81\x05")  # MsgBatchDone


# ---------------------------------------------------------------------------
# The in-memory bearer
# ---------------------------------------------------------------------------


class _PipeEnd:
    """One end of an in-memory bearer pair: writes go to the other end's reads.

    The two ends run on different threads and loops (the node's mux, the
    peer's), so a write appends under a lock and wakes the reader's loop
    with ``call_soon_threadsafe``.
    """

    def __init__(self) -> None:
        self.peer: _PipeEnd | None = None
        self.closed = False
        self._lock = threading.Lock()
        self._buf: collections.deque[Any] = collections.deque()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._event: asyncio.Event | None = None

    def _deliver(self, seg: Any) -> None:
        with self._lock:
            self._buf.append(seg)
            loop, event = self._loop, self._event
        if loop is not None and event is not None and not loop.is_closed():
            loop.call_soon_threadsafe(event.set)

    async def read_segment(self) -> Any:
        if self.closed:
            raise ConnectionError("pipe closed")
        with self._lock:
            if self._loop is None:
                self._loop, self._event = asyncio.get_running_loop(), asyncio.Event()
        assert self._event is not None
        while True:
            with self._lock:
                if self._buf:
                    seg = self._buf.popleft()
                    break
                self._event.clear()
            await self._event.wait()
        if seg is None:
            self.closed = True
            raise ConnectionError("peer closed")
        return seg

    async def write_many(self, segments: list[Any]) -> None:
        if self.closed:
            raise ConnectionError("pipe closed")
        assert self.peer is not None
        for seg in segments:
            self.peer._deliver(seg)

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._deliver(None)
            if self.peer is not None:
                self.peer._deliver(None)


# ---------------------------------------------------------------------------
# The ChainDB (test_chain_sel.ChainDb, copied) and its two views
# ---------------------------------------------------------------------------


def _unnest(hdr: TestHeader) -> tuple[object, bytes]:
    return "CtxtTestBlock", encode_test_header(hdr)


class ChainDb:
    """The real ChainSel over the TestBlock, with its add-block runner and its views."""

    def __init__(self, k: int = K) -> None:
        self.tb_cfg = TestBlockConfig(k=k, epoch_size=CHUNK, ebbs_allowed=True)
        self.cfg = chain_sel_config(self.tb_cfg)
        self.imm = open_immutable_db(
            ImmutableDbArgs(
                has_fs=SimHasFS(),
                chunk_info=simple_chunk_info(CHUNK),
                codec_config=ImmTestBlockCodec(),
                check_integrity=test_block_is_valid,
                spawn=lambda _fn: None,
            )
        )
        self.vol = open_volatile_db(
            VolatileDbArgs(
                check_integrity=test_block_is_valid,
                codec=VolTestBlockCodec(),
                has_fs=SimHasFS(),
                max_blocks_per_file=mk_blocks_per_file(4),
            )
        )
        self.trace: list[Any] = []
        self.immutable: list[TestBlock] = []
        self.ldb = self._open_ledger_db()
        self.cdb: ChainDbEnv[TestBlock, TestHeader] = ChainDbEnv(
            immutable_db=self.imm,
            volatile_db=self.vol,
            ledger_db=self.ldb,
            unnest=_unnest,
            top_level_config=self.cfg,
            tracer=self.trace.append,
            blocks_to_add_size=4,
        )
        self.env: FollowerEnv[TestBlock, TestHeader] = self.cdb.follower_env
        #: Bumped after each processed block, so a decision-loop transaction
        #: that read the chain is retried (the ChainDB's state is not in TVars).
        self.version = TVar(0)
        self._per_thread = threading.local()

    def _open_ledger_db(self) -> Any:
        lcfg = LedgerDbCfg(
            ledger_db_cfg_sec_param=self.tb_cfg.k,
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

        def resolve(rp: RealPoint) -> TestBlock:
            from vibe.cardano.storage.chain_db.follower_impl import (
                get_any_known_block_component,
            )

            return get_any_known_block_component(  # type: ignore[no-any-return]
                self.imm, self.vol, BlockComponent.GET_BLOCK, rp
            )

        init = V2InitDB(args, resolve, praos_get_volatile_suffix(self.tb_cfg.k), res)
        ldb, _ = init.mk_ledger_db(init.init_from_genesis())
        return ldb

    # -- the add-block runner (Background.addBlockRunner) ------------------

    def add_block_runner(self) -> None:
        """``addBlockRunner``: take each queued block, run chain selection for it, forever."""
        cdb = self.cdb
        loop = asyncio.new_event_loop()
        try:
            while True:
                msg = get_chain_sel_message(
                    self.trace.append, cdb.cdb_chain_sel_starvation, cdb.cdb_chain_sel_queue
                )
                loop.run_until_complete(chain_sel_sync(cdb, msg))
                processed_chain_sel_message(cdb.cdb_chain_sel_queue, msg)
                self._copy_to_immutable_db()
                atomically(lambda tx: tx.write(self.version, tx.read(self.version) + 1))
        finally:
            loop.close()

    def _copy_to_immutable_db(self) -> None:
        """``copyToImmutableDB`` (Background.hs:161-230): the blocks beyond the newest ``k``."""
        cvar = self.cdb.cdb_chain
        ic = cvar.read()
        hdrs = ic.ic_without_time.to_oldest_first()
        n = max(0, len(hdrs) - self.tb_cfg.k)
        for h in hdrs[:n]:
            blk = self.vol_block(h.hash)
            self.imm.append_block(blk)
            self.immutable.append(blk)
        if n:
            anchor = anchor_from_block(hdrs[n - 1])
            wt = ic.ic_with_time.to_oldest_first()
            cvar.write(
                InternalChain(
                    AnchoredFragment.from_oldest_first(anchor, hdrs[n:]),
                    AnchoredFragment.from_oldest_first(anchor, wt[n:]),
                )
            )

    # -- inspection ----------------------------------------------------------

    def vol_block(self, h: bytes) -> TestBlock:
        return self.vol.get_block_component(BlockComponent.GET_BLOCK, h)  # type: ignore[no-any-return]

    def in_volatile_db(self, b: TestBlock) -> bool:
        return get_is_member(self.vol)(b.header.hash)

    def selection(self) -> list[TestBlock]:
        """The selected chain from genesis: ImmutableDB blocks, then ``cdbChain``."""
        frag = self.cdb.cdb_chain.read().ic_without_time
        return self.immutable + [self.vol_block(h.hash) for h in frag.to_oldest_first()]

    def tip(self) -> PointOrOrigin:
        return self.cdb.cdb_chain.read().ic_without_time.head_point()

    # -- chain-sync's ChainDbView (C:175-185), plain reads ------------------

    def get_past_ledger(self, point: PointOrOrigin) -> Any:
        """``getPastLedger``: the LedgerDB's state at ``point`` of the last ``k`` (Query.hs)."""
        return self.ldb.get_past_ledger_state(point)

    def get_current_chain(self) -> AnchoredFragment[Any]:
        frag = get_current_chain(self.cdb)
        self._per_thread.frag = frag
        return frag

    def get_header_state_history(self) -> HeaderStateHistory[Any]:
        """``getHeaderStateHistory`` (Query.hs:187-190): the LedgerDB's header states."""
        return self.get_current_chain_and_header_state_history()[1]

    def get_current_chain_and_header_state_history(self) -> tuple[Any, Any]:
        """The chain and its header states of one selection (``findIntersection``, C:1050-1056).

        The header states are the LedgerDB's, at the anchor and every header of the
        chain, read under the ``cdbChain`` lock as
        :func:`~vibe.cardano.storage.chain_db.query.get_current_chain_and_header_state_history`
        reads them; each with its slot time under ``neverForksHardForkSummary``
        (``implGetHeaderStateHistory``, V2.hs:286-308, over the TestBlock's summary; the
        library builds the times from the hard fork block's summary only).
        """
        with self.cdb.cdb_chain.lock:
            frag = get_current_chain(self.cdb)
            points = [frag.anchor_point()] + [block_point(h) for h in frag.to_oldest_first()]
            states = [self.ldb.get_past_ledger_state(p) for p in points]
        summary = test_block_hard_fork_summary(self.tb_cfg)
        with_time = [
            mk_header_state_with_time_from_summary(summary, st.header_state) for st in states
        ]
        self._per_thread.frag = frag
        return frag, HeaderStateHistory(with_time[0], tuple(with_time[1:]))

    def get_is_invalid_block(self) -> Any:
        """``getIsInvalidBlock`` (Query.hs:258-264): ``cdbInvalid``'s reasons by hash."""
        return query.get_is_invalid_block(self.cdb)

    def get_current_chain_tx(self, tx: Transaction) -> AnchoredFragment[Any]:
        """``getCurrentChain`` inside ``tx``: a block processed bumps :attr:`version`, so a
        transaction blocked on the chain (``readLedgerState``'s ``retry``) wakes.
        """
        tx.read(self.version)
        return get_current_chain(self.cdb)

    # -- block fetch's ChainDbView (CI:63-72) -------------------------------

    def block_fetch_view(self) -> BlockFetchChainDbView:
        cdb = self.cdb
        k = self.tb_cfg.k
        queue = cdb.cdb_chain_sel_queue

        def current(tx: Transaction) -> AnchoredFragment[Any]:
            tx.read(self.version)
            return get_current_chain(cdb)

        def current_with_time(tx: Transaction) -> AnchoredFragment[Any]:
            tx.read(self.version)
            return cdb.cdb_chain.read().ic_with_time.anchor_newest(k)

        def is_fetched(tx: Transaction) -> Callable[[PointOrOrigin], bool]:
            """``getIsFetched`` (Query.hs:246-256): queued or in the VolatileDB."""
            tx.read(self.version)
            check_queue = member_chain_sel_queue(queue)
            check_vol = get_is_member(self.vol)

            def fetched(p: PointOrOrigin) -> bool:
                if isinstance(p, Origin):
                    return False
                return check_queue(RealPoint(p.slot, p.hash)) or check_vol(p.hash)

            return fetched

        def max_slot_no(tx: Transaction) -> Any:
            """``getMaxSlotNo`` (Query.hs:258-268): the VolatileDB's and the queue's."""
            tx.read(self.version)
            return max(self.vol.get_max_slot_no(), get_max_slot_no_chain_sel_queue(queue))

        return BlockFetchChainDbView(
            get_current_chain=current,
            get_current_chain_with_time=current_with_time,
            get_is_fetched=is_fetched,
            get_max_slot_no=max_slot_no,
            add_block_async=lambda punish, blk: add_block_async(cdb, punish, blk),
            get_chain_sel_starvation=lambda _tx: cdb.cdb_chain_sel_starvation.read(),
        )


class ForDiffusionPipelining:
    """``mkForDiffusionPipelining`` for the TestBlock, recording every header it is given.

    Haskell: ``mkForDiffusionPipelining`` (CC
    ``Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:66-88``): a ``TVar`` of
    the tentative header state per fetch client; the invalid block is forgiven
    when ``updateTentativeHeaderState`` accepts its header, and ``punish`` is
    enacted otherwise.
    """

    def __init__(self, pipelining: Any) -> None:
        self.pipelining = pipelining
        self.headers: list[Any] = []
        self.forgiven: list[Any] = []

    def allocate(self, tx: Transaction) -> Any:
        var = TVar(self.pipelining.initial_tentative_header_state())

        def punishment(cfg: Any, new: Any, punish: Any) -> Any:
            self.headers.append(new)
            outer = self

            class _P:
                async def enact(self, invalidity: Any) -> None:
                    def stm(tx: Transaction) -> bool:
                        st = update_tentative_header_state(
                            outer.pipelining, cfg, new, tx.read(var)
                        )
                        if st is None:
                            return False
                        tx.write(var, st)
                        return True

                    if atomically(stm):
                        outer.forgiven.append(new)
                    else:
                        await punish.enact(invalidity)

            return _P()

        return punishment


# ---------------------------------------------------------------------------
# The commit-ordered trace (test_blockfetch_logic.py:357-391, copied)
# ---------------------------------------------------------------------------

_commits = threading.local()


def number_commits(monkeypatch: Any) -> None:
    """Number every STM commit, in commit order (``_commit`` runs under the commit lock)."""
    counter = itertools.count()
    original = Transaction._commit

    def numbered(self: Transaction) -> None:
        _commits.seq = next(counter)
        original(self)

    monkeypatch.setattr(Transaction, "_commit", numbered)


class Trace:
    """The run's events, each tagged with its thread's last commit."""

    def __init__(self) -> None:
        self._events: list[tuple[int, int, Any]] = []
        self._arrival = itertools.count()
        self.lock = threading.Lock()

    def __call__(self, event: Any) -> None:
        seq = getattr(_commits, "seq", -1)
        with self.lock:
            self._events.append((seq, next(self._arrival), event))

    def events(self) -> list[Any]:
        with self.lock:
            return [e for _s, _a, e in sorted(self._events, key=lambda t: (t[0], t[1]))]

    def client_events(self) -> list[TraceLabelPeer[Any, Any]]:
        return [e for e in self.events() if isinstance(e, TraceLabelPeer)]


def requested_points(events: list[Any]) -> dict[Any, list[Point]]:
    out: dict[Any, list[Point]] = {}
    for e in events:
        if isinstance(e.event, AddedFetchRequest):
            for fragment in e.event.request.fragments:
                out.setdefault(e.peer, []).extend(
                    block_point(b) for b in fragment.to_oldest_first()
                )
    return out


def check_no_duplicate_blocks_between_peers(events: list[Any]) -> None:
    """``tracePropertyNoDuplicateBlocksBetweenPeers`` (ouroboros-network
    ``tests/lib/Test/Ouroboros/Network/BlockFetch.hs:486-518``), over every pair of peers.
    """
    req = {p: set(v) for p, v in requested_points(events).items()}
    for a, b in itertools.combinations(sorted(req), 2):
        assert not (req[a] & req[b]), f"requested from peers {a} and {b}: {req[a] & req[b]}"


def check_in_flight(events: list[Any]) -> None:
    """``tracePropertyInFlight`` (BlockFetch.hs:601-669): rebuild ``fetchClientRequestVar`` and
    ``peerFetchReqsInFlight`` per peer from Added/Acknowledged/Completed/Rejected.
    """
    per_peer: dict[Any, list[Any]] = {}
    for e in events:
        if isinstance(
            e.event,
            AddedFetchRequest
            | AcknowledgedFetchRequest
            | CompletedFetchBatch
            | RejectedFetchBatch,
        ):
            per_peer.setdefault(e.peer, []).append(e.event)
    for peer, trace in per_peer.items():
        pending: FetchRequest[Any] | None = None
        reqs = 0
        for ev in trace:
            if isinstance(ev, AddedFetchRequest):
                merged = ev.request if pending is None else pending + ev.request
                assert reqs + len(merged.fragments) == ev.inflight.reqs_in_flight, (
                    f"tracePropertyInFlight: peer {peer}: {reqs} + {len(merged.fragments)} "
                    f"/= {ev.inflight.reqs_in_flight}"
                )
                pending = merged
            elif isinstance(ev, AcknowledgedFetchRequest):
                if pending is not None:
                    reqs += len(pending.fragments)
                    pending = None
            else:
                reqs -= 1
        assert pending is None, f"tracePropertyInFlight: peer {peer}: fetch requests in flight"
        assert reqs == 0, f"tracePropertyInFlight: peer {peer}: reqsInFlight = {reqs} /= 0"


# ---------------------------------------------------------------------------
# A connected peer
# ---------------------------------------------------------------------------

APPS = ("ChainSyncClient", "BlockFetchClient", "KeepAliveClient", "TxSubmissionClient")

#: How long a harness thread blocks at a time, so that a ``throwTo`` reaches it.
_SLICE = 0.05

#: ``defaultProtocolIdleTimeout = 5`` (ouroboros-network
#: ``framework/lib/Ouroboros/Network/ConnectionManager/Core.hs:279-280``), the N2N
#: server's ``IG.idleTimeout`` (``lib/Ouroboros/Network/Diffusion.hs:762``).
PROTOCOL_IDLE_TIMEOUT = 5.0

#: How long ``Peer.overview`` waits, once the node's runner has returned, for the
#: peer's side to read the close and end by itself (it takes milliseconds).
PEER_END_WAIT = 5.0

#: How a thread ended (the runner's record).
Outcome = MiniProtocolOutcome


def raised(outcome: Outcome, cls: type[BaseException]) -> bool:
    """Whether the app whose thread ended with ``outcome`` raised ``cls``: as its outcome, or under the teardown's cancel.

    A connection's teardown can reach an app while it is in a masked bracket
    release (``bracketFetchClient``'s unregister waiting for its chain-sync
    client, CR:75-207). vibe then raises the teardown's ``AsyncCancelled``
    in place of the exception the release was cleaning up after, which is
    left as its ``__context__``, at either of two points: inside the
    release, where ``_Uninterruptible.reraise`` (``keepalive_registry``)
    raises the throw its uninterruptible wait held, or when the mask pops
    (``resource_registry`` ``general_bracket``, ``_pop_mask_raising``). GHC
    keeps the original: the throw stays pending while the bracket's handler
    runs masked and rethrows it (network-mux ``Network/Mux.hs:1036-1047``
    relies on this). So the outcome counts if it is ``cls``, or an
    ``AsyncCancelled`` raised directly over a ``cls``; nothing deeper.
    """
    exc = outcome.error
    if isinstance(exc, cls):
        return True
    return isinstance(exc, AsyncCancelled) and isinstance(exc.__context__, cls)


class _CountingMux(Multiplexer):
    """The node's mux; it counts the ``LoopChannel`` calls still pending on its loop when it closes."""

    pending_on_close: int | None = None

    async def close(self) -> None:
        if self.pending_on_close is None:
            self.pending_on_close = _channel_tasks()
        await super().close()


@dataclass
class Peer:
    """One connection: the peer's servers on a loop of their own, the node's runner and four apps."""

    pid: int
    tree: BlockTree
    state: NodeState = field(default_factory=NodeState)
    with_keep_alive: bool = True
    #: The peer's tx-submission inbound: its codec and mempool writer (``None``:
    #: the Cardano codec and a writer that keeps nothing).
    tx_codec: Any = None
    tx_writer: Any = None
    served_log: list[Any] = field(default_factory=list)
    control: ControlMessageBundle = field(default_factory=ControlMessageBundle)
    ended: threading.Event = field(default_factory=threading.Event)
    connection: InitiatorConnection | None = None
    _ready: threading.Event = field(default_factory=threading.Event)
    _peer_ended: threading.Event = field(default_factory=threading.Event)
    _loop: asyncio.AbstractEventLoop | None = None
    _served: _ServedState | None = None
    _mux: _CountingMux | None = None

    # -- the test's side ------------------------------------------------------

    def set_state(self, state: NodeState) -> None:
        """Move the peer's tip, header and block points (a point-schedule step)."""
        self.state = state
        loop, served = self._loop, self._served
        if loop is None or served is None:
            return
        coro = _set(served, state)
        try:
            fut = asyncio.run_coroutine_threadsafe(coro, loop)
            # In slices, so that a peer side that ends with the step queued ends the wait.
            # If the step lands as the loop stops, after asyncio.run has cancelled the
            # pending tasks, the loop never runs it and no one cancels it. A plain
            # result(5) then waited out the full 5 s and raised TimeoutError (the close-at-once
            # test's kill branch, under load).
            deadline = time.monotonic() + 5
            while True:
                try:
                    fut.result(_SLICE)
                    return
                except concurrent.futures.TimeoutError:
                    if self._peer_ended.is_set():  # the peer's side has ended: nothing served
                        fut.cancel()
                        coro.close()
                        return
                    if time.monotonic() >= deadline:
                        raise
        except RuntimeError:  # the connection has ended: nothing is served any more
            coro.close()
            if not loop.is_closed():
                raise
        except concurrent.futures.CancelledError:
            # The connection ended with the step queued: the peer's loop cancels the tasks
            # still pending as it shuts down (nothing else cancels this one), so nothing is
            # served any more either.
            pass

    def start_keep_alive(self) -> None:
        """Start a keep-alive app held back with ``with_keep_alive=False`` (``startProtocols SingEstablished``)."""
        assert self.connection is not None
        self.connection.start_protocols(ProtocolTemperature.ESTABLISHED)

    def wait_ended(self, timeout: float) -> None:
        """Wait up to ``timeout`` for the connection to end; if it does not, fail with what
        was running: the runner's outcomes and the stack of every live thread.

        A diagnostic for teardown stalls that only show on loaded CI runners
        (VNODE-596): which app, mux or registry wait held the connection open.
        """
        if self.ended.wait(timeout):
            return
        import sys
        import traceback

        frames = sys._current_frames()
        stacks = []
        for t in threading.enumerate():
            f = frames.get(t.ident) if t.ident is not None else None
            body = "".join(traceback.format_stack(f)) if f is not None else "  (no frame)\n"
            stacks.append(f"--- thread {t.name!r}:\n{body}")
        outs = {} if self.connection is None else self.connection.results()
        raise AssertionError(
            f"peer {self.pid}'s connection did not end in {timeout} s\n"
            f"outcomes: {outs!r}\n" + "".join(stacks)
        )

    @property
    def pending_on_mux_loop(self) -> int | None:
        """``LoopChannel`` calls pending on the node's mux loop when the runner closed the mux."""
        return None if self._mux is None else self._mux.pending_on_close

    @property
    def outcomes(self) -> dict[str, Outcome]:
        """The apps that have ended so far (the runner's record), the mux's excluded."""
        if self.connection is None:
            return {}
        return {k: v for k, v in self.connection.results().items() if k in APPS}

    # -- the peer's side ----------------------------------------------------------

    def peer_side(self, bearer: _PipeEnd) -> None:
        """The peer's loop: its mux and its servers.

        It ends when the bearer closes or a server fails. A server that
        returns leaves the connection up; once every server has returned the
        peer keeps its end open for :data:`PROTOCOL_IDLE_TIMEOUT`, as a
        Haskell node's inbound governor does with a connection whose
        responders are all idle (``WaitIdleRemote`` then ``RemoteIdle``,
        ``CommitRemote`` when ``idleTimeout`` expires: ouroboros-network
        ``framework/lib/Ouroboros/Network/InboundGovernor.hs:479-498, 545-562,
        728-731, 977-989``). So the node's runner, not the peer, closes the
        connection its apps end, as ``closePeerConnection`` does.
        """

        async def keep_alive_server(channel: Any) -> None:
            await run_keep_alive_server(channel)
            self.served_log.append(("KeepAliveDone", None))  # it read MsgDone

        async def tx_submission_server(channel: Any) -> None:
            # A Haskell node's inbound (V1, no init delay) over a mempool of its own: it
            # keeps one blocking MsgRequestTxIds pending, which the node's client, with no
            # transactions, answers with MsgDone once it reads Terminate.
            await run_tx_submission_inbound(
                channel,
                self.tx_codec if self.tx_codec is not None else cardano_codec_tx_submission2(),
                EmptyMempoolReader(),
                self.tx_writer if self.tx_writer is not None else DiscardingMempoolWriter(),
                init_delay=None,
            )
            self.served_log.append(("TxSubmissionDone", None))  # it read MsgDone

        async def main() -> None:
            resp = Multiplexer(bearer, is_initiator=False)
            rcs, rbf, rka, rtx = (resp.add_protocol(n) for n in (CS, BF, KA, TX))
            run = asyncio.ensure_future(resp.run())
            self._served = _ServedState(self.tree, self.state)
            servers = [
                asyncio.ensure_future(chain_sync_server(rcs, self._served, self.served_log)),
                asyncio.ensure_future(block_fetch_server(rbf, self._served, self.served_log)),
                asyncio.ensure_future(keep_alive_server(rka)),
                asyncio.ensure_future(tx_submission_server(rtx)),
            ]
            self._loop = asyncio.get_running_loop()
            self._ready.set()
            try:
                waiting: set[asyncio.Future[None]] = {run, *servers}
                while run in waiting:
                    if waiting == {run}:  # every server returned: RemoteIdle
                        await asyncio.wait(waiting, timeout=PROTOCOL_IDLE_TIMEOUT)
                        break
                    done, waiting = await asyncio.wait(waiting, return_when="FIRST_COMPLETED")
                    if any(t is not run and not t.cancelled() and t.exception() for t in done):
                        break
            finally:
                for t in servers:
                    t.cancel()
                await resp.close()
                run.cancel()
                await asyncio.gather(*servers, run, return_exceptions=True)

        asyncio_run(main())

    # -- the node's side ------------------------------------------------------------

    def overview(self, apps: N2NInitiatorApps) -> None:
        """``Peer overview`` (Run.hs:451-482): the peer's side, then the node's connection runner.

        The runner (``InitiatorConnection``) runs the node's mux on its own
        thread and the four apps on theirs, and returns once the connection
        has ended. Then the overview waits, up to :data:`PEER_END_WAIT`, for
        the peer's side to end by itself before its registry closes, which
        cancels whatever of the peer still runs.

        The peer stands for another node, and a remote node reads every SDU
        that reached its end of the bearer before it reads the close: the
        socket delivers the bytes ahead of the FIN, and the peer's
        ``demuxer`` (``network-mux/src/Network/Mux/Ingress.hs:104-160``)
        queues each SDU for its mini-protocol in the order read. The node's
        runner closes the bearer last, so the peer's side ends by itself
        once it has handled what the node wrote. Cancelling it at once,
        as this overview did, could drop a message the node had written:
        under CPU load the peer's thread got no turn between the node
        writing keep-alive's ``MsgDone`` and the cancel, which then cut off
        the keep-alive server before it handled ``MsgDone`` (CI,
        ``test_close_at_once_tears_the_connection_down``, M7.7.12e).
        Haskell's peer simulator has no such window: its servers talk to the
        clients over ``createConnectedChannels`` (ouroboros-consensus
        ``ouroboros-consensus-diffusion/test/consensus-test/Test/Consensus/PeerSimulator/Run.hs:207,
        251``), without a mux or a bearer to close.
        """
        node_end, peer_end = _PipeEnd(), _PipeEnd()
        node_end.peer, peer_end.peer = peer_end, node_end

        def peer_thread() -> None:
            try:
                self.peer_side(peer_end)
            finally:
                self._peer_ended.set()

        try:
            with with_registry() as reg:
                reg.fork_linked_thread(f"PeerSimulator {self.pid}", peer_thread)
                while not self._ready.wait(_SLICE):
                    pass
                self._mux = _CountingMux(node_end, is_initiator=True)
                self.connection = InitiatorConnection(
                    apps,
                    None,
                    self.pid,
                    self._mux,
                    control=self.control,
                    start_established=self.with_keep_alive,
                )
                self.connection.run()
                # in slices, so that a throwTo (the node registry's cancel) lands
                deadline = time.monotonic() + PEER_END_WAIT
                while not self._peer_ended.wait(_SLICE) and time.monotonic() < deadline:
                    pass
        finally:
            self.ended.set()


async def _set(served: _ServedState, state: NodeState) -> None:
    served.set(state)


def _channel_tasks() -> int:
    """Tasks on this (mux) loop running a ``LoopChannel`` call (a channel's ``send``/``recv``)."""
    n = 0
    for t in asyncio.all_tasks():
        coro = t.get_coro()
        name = getattr(coro, "__qualname__", "")
        if name.startswith("MiniProtocolChannel."):
            n += 1
    return n


# ---------------------------------------------------------------------------
# The node under test
# ---------------------------------------------------------------------------


class Node:
    """The ChainDB, the block-fetch kernel and its decision loop, and the connected peers."""

    def __init__(
        self,
        registry: Any,
        *,
        k: int = K,
        pipelining: DiffusionPipeliningSupport = DiffusionPipeliningSupport.DIFFUSION_PIPELINING_OFF,
        chain_sync_timeouts: Any = None,
        tx_submission_reader: Any = None,
        tx_codec: Any = None,
    ) -> None:
        self.registry = registry
        self.db = ChainDb(k)
        tb_cfg = self.db.tb_cfg
        self.pipelining_stand_in = ForDiffusionPipelining(self.db.cfg.pipelining)
        self.trace = Trace()
        self.kernel: BlockFetchKernel = init_block_fetch_kernel(
            self.db,
            tb_cfg,
            security_param=k,
            block_fetch_size=lambda _h: BLOCK_SIZE,
            mk_pipelining_punishment=self.pipelining_stand_in.allocate,
            chain_comparison=PraosChainComparison(
                select_view=lambda hwt: select_view(tb_cfg, hwt.hwt_header),
                tiebreaker_order=_SIMPLE_CHAIN_ORDER,
                chain_order_config=None,
                compare_tiebreaker=compare_bft_with_ebbs,
            ),
            system_start=SYSTEM_START,
            get_current_slot=lambda _tx: None,
            pipelining=pipelining,
            block_fetch_chain_db_view=self.db.block_fetch_view(),
            header_checks=test_block_chain_sync_header_checks(
                tb_cfg,
                FakeClock(RelativeTime(Fraction(10**12))),
                get_past_ledger=self.db.get_past_ledger,
                get_is_invalid_block=self.db.get_is_invalid_block,
                get_current_chain=self.db.get_current_chain_tx,
                pipelining=pipelining,
            ),
            header_matches_block=lambda h, b: hash_body(b.body) == h.body_hash,
            get_header=lambda b: b.header,
        )

        # ``chainSyncTimeouts`` of ``mkApps`` (NTN:785-787); ``None`` is the node's. The
        # tx-submission client reads ``tx_submission_reader`` (``None``: no transactions).
        def codecs(version: object) -> N2NCodecs:
            base = test_codecs(version)
            return N2NCodecs(base.read_header, base.read_block, tx_codec)

        self.apps = mk_initiator_apps(
            self.kernel,
            mk_codecs=codecs,
            chain_sync_timeouts=chain_sync_timeouts,
            tx_submission_reader=tx_submission_reader,
        )
        self.peers: dict[int, Peer] = {}
        registry.fork_linked_thread("ChainDB.addBlockRunner", self.db.add_block_runner)
        start_block_fetch_logic(
            registry,
            self.kernel,
            decision_tracer=self.trace,
            client_state_tracer=self.trace,
        )

    def connect(self, peer: Peer) -> Peer:
        self.peers[peer.pid] = peer
        self.registry.fork_linked_thread(
            f"Peer overview {peer.pid}", lambda: peer.overview(self.apps)
        )
        return peer

    def wait_tip(self, b: TestBlock | None, timeout: float = 10.0) -> None:
        wait_until(lambda: self.db.tip() == pt(b), timeout, f"the node's tip reaches {pt(b)}")

    def handles(self) -> set[Any]:
        return set(atomically(self.kernel.get_chain_sync_handles.cschc_map))


def wait_until(cond: Callable[[], bool], timeout: float = 10.0, what: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting until {what}")
        time.sleep(0.01)


def rss_bytes() -> int:
    """The process's resident set size (``/proc/self/statm`` or ``ru_maxrss``), for the measurement."""
    try:
        with open("/proc/self/statm") as f:
            return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except OSError:
        import resource

        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
