"""The block-fetch logic end to end: ``blockFetchExample1``/``blockFetchExample0`` and their
trace properties, with the real fetch clients against mock block-fetch servers.

Haskell (ouroboros-network f4bf3dd0, ``vendor/ouroboros-network``):

* ``ouroboros-network/tests/lib/Ouroboros/Network/BlockFetch/Examples.hs``
  (E): ``blockFetchExample0`` (E:68-171), ``blockFetchExample1``
  (E:187-287), ``sampleBlockFetchPolicy1`` (E:293-334),
  ``runFetchClientAndServerAsync`` (E:408-484), ``mockBlockFetchServer1``
  (E:496-519) and the block heap (E:532-550).
* ``ouroboros-network/tests/lib/Test/Ouroboros/Network/BlockFetch.hs`` (T):
  ``prop_blockFetchStaticNoOverlap`` (T:102-171),
  ``prop_blockFetchStaticWithOverlap`` (T:173-241), the trace properties
  (T:281-300, 387-418, 486-518, 524-546, 601-669) and ``prop_terminate``
  (T:914-971).
* The generator ``TestChainFork``
  (``ouroboros-network/api/tests-lib/Ouroboros/Network/Mock/ChainGenerators.hs:572-620``),
  with ``genSlotGap`` (:153-161).

Per peer, as ``runFetchClientAndServerAsync`` does: a keep-alive client that
registers ``defaultGSV`` and idles, a chain-sync stand-in inside
``bracketSyncWithFetchClient`` that idles, and the real m7.7.9b
``block_fetch_client`` inside ``bracketFetchClient``, each in its own OS
thread (the client with its own event loop, talking to its mock server over
in-memory queues). ``blockFetchLogic`` runs in its own thread too.

Differences from the IOSim run, none of which the properties depend on:

* Time is real. The run stops once every candidate block is in the heap and
  every client is idle, instead of after 1 s per block (E:283-287); then the
  logic is cancelled (as ``waitAnyCancel`` does), the chain-sync stand-ins
  stop, ``Terminate`` is written, and each fetch client must return
  normally (stronger than ``waitCatch``).
* Trace order. IOSim runs one thread at a time, so each action's trace
  follows its ``atomically`` at once. With real threads another thread's
  commit can come between, so the events are put in commit order: the test
  numbers every STM commit (``Transaction._commit``, under the commit lock)
  and tags each event with its own thread's last commit, which is the
  action's (every state action is one ``atomically`` followed by its trace).
* Sizes are capped (common prefix and each fork at most 12 blocks) to keep
  each run short; IOSim's examples are QuickCheck-sized.
* In ``GenesisFetchMode`` only the longest candidate is fetched, so a run
  counts as finished once one of the longest candidates is in the heap (and
  the clients are idle); it then runs 0.2 s more (five 40 ms decision
  intervals) before it is stopped, where IOSim stops after 1 s per candidate
  block (E:283-287).

The Genesis variants (``prop_blockFetchStatic*Genesis``,
``prop_terminateGenesis``, T:78-87, T:106-108, T:177-179, T:917-918) run the
same examples in ``GenesisFetchMode`` (M7.7.16a), with
``tracePropertyBlocksRequestedAndReceivedPerPeerGenesis`` (T:323-372) and
``tracePropertyBlocksRequestedAndReceivedAllPeersGenesis`` (T:420-480).
"""

from __future__ import annotations

import asyncio
import itertools
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.network.anchored_fragment import AnchoredFragment, AnchorGenesis
from vibe.cardano.network.block import (
    NO_MAX_SLOT_NO,
    HeaderFields,
    MaxSlotNo,
    Origin,
    Point,
    block_point,
    max_slot_no_from_with_origin,
    point_slot,
    read_point,
)
from vibe.cardano.network.blockfetch.consensus_interface import (
    GENESIS_FETCH_MODE,
    ChainSelStarvationEndedAt,
    FetchMode,
    GenesisFetchMode,
    PraosFetchMode,
    initial_with_fingerprint,
)
from vibe.cardano.network.blockfetch_client import block_fetch_client
from vibe.cardano.network.blockfetch_client_registry import (
    bracket_fetch_client,
    bracket_sync_with_fetch_client,
    new_fetch_client_registry,
    read_fetch_clients_state_vars,
)
from vibe.cardano.network.blockfetch_client_state import (
    AcknowledgedFetchRequest,
    AddedFetchRequest,
    CompletedBlockFetch,
    CompletedFetchBatch,
    FetchRequest,
    IsIdle,
    PeerFetchStatusBusy,
    PeerFetchStatusReady,
    RejectedFetchBatch,
    TraceLabelPeer,
    new_fetch_client_state_vars,
)
from vibe.cardano.network.blockfetch_decision import default_fetch_decision_policy
from vibe.cardano.network.blockfetch_logic import (
    BlockFetchConfiguration,
    GenesisBlockFetchConfiguration,
    block_fetch_logic,
    default_block_fetch_configuration,
    fetch_decision_policy,
)
from vibe.cardano.network.blockfetch_state import (
    INITIAL_PEERS_ORDER,
    FetchStateSnapshot,
    fetch_decisions_for_state_snapshot,
)
from vibe.cardano.network.chainsync_client import ControlMessage
from vibe.cardano.network.keepalive_registry import (
    ThreadHandle,
    bracket_keep_alive_client,
    new_keep_alive_registry,
)
from vibe.cardano.network.peer_gsv import DEFAULT_GSV, PICO
from vibe.core import resource_registry as rr
from vibe.core.resource_registry import AsyncCancelled, thread_id
from vibe.core.stm import Transaction, TVar, atomically

pytestmark = pytest.mark.unit

MS = PICO // 1000

# ---------------------------------------------------------------------------
# Blocks and the TestChainFork generator
# ---------------------------------------------------------------------------

_uids = itertools.count(1)
BLOCKS: dict[int, Blk] = {}


@dataclass(frozen=True, slots=True)
class Blk:
    """A mock block that is its own header (``blockMatchesHeader = Just``, E:322)."""

    slot: int
    n: int
    uid: int

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=self.slot, block_no=self.n, hash=self.uid.to_bytes(32, "big"))


#: ``genSlotGap`` (ChainGenerators.hs:153-161): 1 (25), 0 (5), 2 (5), 3 (1).
SLOT_GAPS = st.sampled_from([1] * 25 + [0] * 5 + [2] * 5 + [3])


def _extend(draw: Any, base: list[Blk], n: int) -> list[Blk]:
    out = list(base)
    for _ in range(n):
        gap = draw(SLOT_GAPS)
        slot = (out[-1].slot if out else 0) + gap
        b = Blk(slot=slot, n=len(out), uid=next(_uids))
        BLOCKS[b.uid] = b
        out.append(b)
    return out


@st.composite
def chain_forks(draw: Any, max_len: int = 12) -> tuple[list[Blk], list[Blk], list[Blk]]:
    """``arbitrary :: Gen TestChainFork`` (ChainGenerators.hs:586-600), sizes capped.

    One chance in 20 of three equal chains; otherwise two extensions of
    non-negative length whose first blocks differ (fresh blocks always do).
    """
    common = _extend(draw, [], draw(st.integers(0, max_len)))
    if draw(st.integers(0, 19)) == 0:
        return common, common, common
    left = _extend(draw, common, draw(st.integers(0, max_len)))
    right = _extend(draw, common, draw(st.integers(0, max_len)))
    return common, left, right


def frag(blocks: list[Blk]) -> AnchoredFragment[Blk]:
    """``chainToAnchoredFragment`` (T:243-246): anchored at genesis."""
    return AnchoredFragment.from_oldest_first(AnchorGenesis(), blocks)


def chain_points(f: AnchoredFragment[Blk]) -> list[Point]:
    """``chainPoints`` (T:249-251)."""
    return [block_point(b) for b in f.to_oldest_first()]


# ---------------------------------------------------------------------------
# sampleBlockFetchPolicy1 (E:293-334) over the block heap (E:532-550)
# ---------------------------------------------------------------------------


def _bno(af: AnchoredFragment[Blk]) -> int:
    b = af.head_block_no()
    return -1 if isinstance(b, Origin) else b


class _Comparison:
    def plausible_candidate_chain(self, cur: Any, candidate: Any) -> bool:
        return _bno(candidate) > _bno(cur)

    def compare_candidate_chains(self, c1: Any, c2: Any) -> int:
        x, y = _bno(c1), _bno(c2)
        return (x > y) - (x < y)


class SamplePolicy:
    """``sampleBlockFetchPolicy1``: fixed chains, a ``TVar`` block heap, size 2000."""

    def __init__(
        self,
        mode: FetchMode,
        current: AnchoredFragment[Blk],
        candidates: dict[int, AnchoredFragment[Blk]],
    ) -> None:
        self.mode = mode
        self.current = current
        self.candidates = candidates
        # mkTestFetchedBlockHeap (anchoredChainPoints currentChain)
        self.heap = TVar(frozenset([current.anchor_point(), *chain_points(current)]))
        self.comparison = initial_with_fingerprint(_Comparison())

    def read_candidate_chains(self, tx: Transaction) -> dict[int, AnchoredFragment[Blk]]:
        return self.candidates

    def read_current_chain(self, tx: Transaction) -> AnchoredFragment[Blk]:
        return self.current

    def read_fetch_mode(self, tx: Transaction) -> FetchMode:
        return self.mode

    def read_fetched_blocks(self, tx: Transaction) -> Callable[[Any], bool]:
        heap = tx.read(self.heap)
        return lambda p: p in heap

    def mk_add_fetched_block(self, tx: Transaction) -> Any:
        async def add(p: Any, _b: Any) -> None:
            atomically(lambda t: t.write(self.heap, t.read(self.heap) | {p}))

        return add

    def read_fetched_max_slot_no(self, tx: Transaction) -> MaxSlotNo:
        out = NO_MAX_SLOT_NO
        for p in tx.read(self.heap):
            out = max(out, max_slot_no_from_with_origin(point_slot(p)))
        return out

    def read_chain_comparison(self, tx: Transaction) -> Any:
        return self.comparison

    def block_fetch_size(self, _h: Any) -> int:
        return 2000

    def block_matches_header(self, _h: Any, b: Any) -> Any:
        return b

    def header_forge_utc_time(self, h: Blk) -> datetime:
        # convertSlotToTimeForTestsAssumingNoHardFork: 1 s slots from a fixed start.
        return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=h.slot)

    def read_chain_sel_starvation(self, tx: Transaction) -> ChainSelStarvationEndedAt:
        return ChainSelStarvationEndedAt(0)

    def demote_chain_sync_jumping_dynamo(self, _peer: Any) -> None:
        """``\\_ -> pure ()`` (E:323); synchronous, as the decision loop calls it."""
        return None


#: ``BlockFetchConfiguration`` of the examples (E:148-158, E:267-277).
EXAMPLE_CONFIGURATION = BlockFetchConfiguration(
    max_concurrency_bulk_sync=1,
    max_concurrency_deadline=2,
    max_requests_inflight=10,
    decision_loop_interval_genesis=40 * MS,
    decision_loop_interval_praos=10 * MS,
    salt=0,
    genesis_bf_config=GenesisBlockFetchConfiguration(grace_period=10 * PICO),
)


# ---------------------------------------------------------------------------
# mockBlockFetchServer1 (E:496-519) over in-memory channels
# ---------------------------------------------------------------------------


def _uint(n: int) -> bytes:
    if n < 24:
        return bytes([n])
    for ai, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * size):
            return bytes([ai]) + n.to_bytes(size, "big")
    raise ValueError(n)


def _read_request(msg: bytes) -> tuple[Any, Any] | None:
    def reader(d: Any) -> tuple[Any, Any] | None:
        d.decode_list_len()
        if d.decode_word() == 1:  # MsgClientDone
            return None
        return read_point(d), read_point(d)

    return decode_full(0, "MsgRequestRange", reader, msg)


def read_block(d: Any) -> Blk:
    return BLOCKS[d.decode_word()]


class MockServer:
    """The client's channel and ``mockBlockFetchServer1 chain``.

    ``delay`` is ``delayChannel`` on both ends (network-mux
    ``Network/Mux/Channel.hs:124-129``): every receive is followed by it.
    """

    def __init__(self, chain: AnchoredFragment[Blk], delay: float = 0.0) -> None:
        self.chain = chain
        self.delay = delay
        self.to_client: asyncio.Queue[bytes] = asyncio.Queue()
        self.from_client: asyncio.Queue[bytes] = asyncio.Queue()

    async def send(self, payload: bytes) -> None:
        await self.from_client.put(payload)

    async def recv(self) -> bytes:
        msg = await self.to_client.get()
        if self.delay:
            await asyncio.sleep(self.delay)
        return msg

    async def serve(self) -> None:
        while True:
            msg = await self.from_client.get()
            if self.delay:
                await asyncio.sleep(self.delay)
            req = _read_request(msg)
            if req is None:
                return
            lo, hi = req
            assert point_slot(lo) <= point_slot(hi)
            chain = self.chain.slice_range(lo, hi)
            if chain is None:
                await self.to_client.put(b"\x81\x03")  # MsgNoBlocks
                continue
            await self.to_client.put(b"\x81\x02")  # MsgStartBatch
            for b in chain.to_oldest_first():
                await self.to_client.put(b"\x82\x04" + _uint(b.uid))  # MsgBlock
            await self.to_client.put(b"\x81\x05")  # MsgBatchDone


# ---------------------------------------------------------------------------
# Commit-ordered trace
# ---------------------------------------------------------------------------

_commits = threading.local()


@pytest.fixture(autouse=True)
def _number_commits(monkeypatch: pytest.MonkeyPatch) -> None:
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

    def client_events(self) -> list[TraceLabelPeer[int, Any]]:
        return [e for e in self.events() if isinstance(e, TraceLabelPeer)]


# ---------------------------------------------------------------------------
# The harness
# ---------------------------------------------------------------------------


def _idle(stop: threading.Event) -> None:
    """``forever (threadDelay 1000)``, in 10 ms slices so a ``throwTo`` lands."""
    while not stop.wait(0.01):
        pass


class _Thread:
    def __init__(self, label: str, fn: Callable[[], Any]) -> None:
        self.error: BaseException | None = None
        self.ident: int | None = None
        ready = threading.Event()

        def run() -> None:
            self.ident = threading.get_ident()
            ready.set()
            try:
                fn()
            except BaseException as exc:  # AsyncCancelled is a SystemExit
                self.error = exc

        # A thread of vibe.core.resource_registry, as the node's client apps
        # run in (``my_thread_id`` names only those, M7.7.12f core-A).
        self.os_thread = rr._OSThread(label, run)  # noqa: SLF001
        self.thread = self.os_thread._thread  # noqa: SLF001
        self.os_thread.start()
        ready.wait(1)

    def join(self, bound: float) -> None:
        self.thread.join(bound)
        assert not self.thread.is_alive(), f"{self.thread.name} did not finish"


@dataclass
class Run:
    trace: Trace
    finished: bool
    client_errors: dict[int, BaseException | None]


def run_example(
    mode: FetchMode,
    current: AnchoredFragment[Blk],
    candidates: list[AnchoredFragment[Blk]],
    *,
    delay: float = 0.0,
    terminate_after: float | None = None,
    bound: float = 30.0,
) -> Run:
    """``blockFetchExample1`` (``terminate_after`` unset) or ``blockFetchExample0`` (set).

    Example 1 runs until every candidate block is fetched and every client
    is idle. Example 0 writes ``Terminate`` after ``terminate_after`` seconds
    and requires every fetch client to return within ``bound`` of that.
    """
    fetch_registry = new_fetch_client_registry()
    keep_alive_registry = new_keep_alive_registry()
    iface = SamplePolicy(mode, current, {i + 1: c for i, c in enumerate(candidates)})
    control = TVar(ControlMessage.CONTINUE)
    trace = Trace()
    decisions: list[Any] = []
    stop_sync = threading.Event()
    stop_keep = threading.Event()
    client_returned: dict[int, threading.Event] = {}
    client_errors: dict[int, BaseException | None] = {}
    peers: list[tuple[_Thread, _Thread, _Thread]] = []

    for peer, chain in iface.candidates.items():
        client_returned[peer] = threading.Event()

        def fetch_action(ctx: Any, chain: AnchoredFragment[Blk] = chain, peer: int = peer) -> None:
            async def main() -> None:
                server = MockServer(chain, delay)
                serving = asyncio.ensure_future(server.serve())
                try:
                    await block_fetch_client(
                        ctx,
                        server,
                        control_message=lambda: control.value,
                        read_block=read_block,
                    )
                    await asyncio.wait_for(serving, 5)
                finally:
                    serving.cancel()

            try:
                asyncio.run(main())
                client_errors[peer] = None
            except BaseException as exc:
                client_errors[peer] = exc
                raise
            finally:
                client_returned[peer].set()

        def fetch(peer: int = peer, action: Any = fetch_action) -> None:
            bracket_fetch_client(
                fetch_registry,
                keep_alive_registry,
                None,
                peer,
                action,
                deactivate_timeout=10.0,
                on_exception_timeout=1.0,
            )

        keep = _Thread(
            f"keep-alive-{peer}",
            lambda peer=peer: bracket_keep_alive_client(
                keep_alive_registry, peer, lambda _dq: _idle(stop_keep)
            ),
        )
        sync = _Thread(
            f"registry-{peer}",
            lambda peer=peer: bracket_sync_with_fetch_client(
                fetch_registry, peer, lambda: _idle(stop_sync)
            ),
        )
        client = _Thread(f"block-fetch-client-{peer}", fetch)
        peers.append((keep, sync, client))

    logic = _Thread(
        "block-fetch-logic",
        lambda: block_fetch_logic(
            decisions.append,
            trace,
            iface,
            fetch_registry,
            keep_alive_registry,
            EXAMPLE_CONFIGURATION,
        ),
    )

    genesis = isinstance(mode, GenesisFetchMode)

    def all_fetched() -> bool:
        heap = iface.heap.value
        if genesis:
            # Genesis fetches one longest candidate (DG:442-474).
            return any(all(p in heap for p in chain_points(c)) for c in longest(candidates))
        return all(p in heap for c in candidates for p in chain_points(c))

    initial_heap = iface.heap.value

    def trace_caught_up() -> bool:
        # ``addNewFetchRequest`` commits the request, then traces ``AddedFetchRequest``
        # (ClientState.hs:484-538). With real threads the client can fetch a whole one-request
        # fork in that gap, and killing the logic then would lose the trace event; IOSim has
        # no such gap. So the run counts as finished once every fetched block was also
        # traced as requested: the logic's pending trace call, not a weaker check.
        # Per peer too (M7.7.12g): in Deadline mode a block may be asked of both peers, so
        # the union can be complete while one peer's ``AddedFetchRequest`` is still pending;
        # killing the logic then loses it and that peer's trace reads reqsInFlight = -1.
        # A client traces ``CompletedBlockFetch`` before it is idle, so every point a peer
        # received must be one it was traced as asked for.
        events = trace.client_events()
        requested = requested_points(events)
        union = {p for pts in requested.values() for p in pts}
        return all(p in union for p in iface.heap.value - initial_heap) and all(
            set(pts) <= set(requested.get(peer, ()))
            for peer, pts in received_points(events).items()
        )

    def all_idle() -> bool:
        def stm(tx: Transaction) -> bool:
            for v in read_fetch_clients_state_vars(tx, fetch_registry).values():
                if tx.read(v.in_flight_var).reqs_in_flight or v.request_var.peek(tx) is not None:
                    return False
            return True

        return atomically(stm)

    finished = False
    try:
        if terminate_after is None:
            deadline = time.monotonic() + bound
            while time.monotonic() < deadline:
                if (
                    all_fetched()
                    and all_idle()
                    and len(read_registry(fetch_registry)) == len(candidates)
                    and trace_caught_up()
                ):
                    finished = True
                    break
                time.sleep(0.01)
            if finished and genesis:
                time.sleep(0.2)
        else:
            time.sleep(terminate_after)
            atomically(lambda tx: tx.write(control, ControlMessage.TERMINATE))
        # Kill the fetch logic before the peer threads (E:113-115, E:233-234).
        assert logic.ident is not None
        ThreadHandle(thread_id(logic.os_thread)).throw(AsyncCancelled())
        logic.join(5)
        assert isinstance(logic.error, AsyncCancelled), f"logic ended with {logic.error!r}"
        if terminate_after is None:
            stop_sync.set()
            atomically(lambda tx: tx.write(control, ControlMessage.TERMINATE))
            for ev in client_returned.values():
                assert ev.wait(10), "a fetch client did not terminate"
        else:
            start = time.monotonic()
            for ev in client_returned.values():
                assert ev.wait(max(0.0, bound - (time.monotonic() - start))), (
                    "block-fetch was unstoppable"
                )
            finished = True
            stop_sync.set()
        for _keep, sync, client in peers:
            sync.join(10)
            client.join(10)
        stop_keep.set()
        for keep, _sync, _client in peers:
            keep.join(10)
    finally:
        stop_sync.set()
        stop_keep.set()
        atomically(lambda tx: tx.write(control, ControlMessage.TERMINATE))
    # No registration is left behind.
    assert read_registry(fetch_registry) == {}
    assert atomically(lambda tx: tx.read(fetch_registry.sync_registry)) == {}
    assert atomically(lambda tx: tx.read(keep_alive_registry.dq_registry)) == {}
    assert atomically(lambda tx: tx.read(keep_alive_registry.keep_registry)) == {}
    return Run(trace=trace, finished=finished, client_errors=client_errors)


def longest(candidates: list[AnchoredFragment[Blk]]) -> list[AnchoredFragment[Blk]]:
    n = max(c.length() for c in candidates)
    return [c for c in candidates if c.length() == n]


def read_registry(fetch_registry: Any) -> dict[Any, Any]:
    return atomically(lambda tx: read_fetch_clients_state_vars(tx, fetch_registry))


# ---------------------------------------------------------------------------
# Trace properties (T:281-669)
# ---------------------------------------------------------------------------


def requested_points(events: list[TraceLabelPeer[int, Any]]) -> dict[int, list[Point]]:
    out: dict[int, list[Point]] = {}
    for e in events:
        if isinstance(e.event, AddedFetchRequest):
            for fragment in e.event.request.fragments:
                out.setdefault(e.peer, []).extend(chain_points(fragment))
    return out


def received_points(events: list[TraceLabelPeer[int, Any]]) -> dict[int, list[Point]]:
    out: dict[int, list[Point]] = {}
    for e in events:
        if isinstance(e.event, CompletedBlockFetch):
            out.setdefault(e.peer, []).append(e.event.point)
    return out


def check_blocks_requested_and_received_per_peer(
    fork1: AnchoredFragment[Blk], fork2: AnchoredFragment[Blk], events: list[Any]
) -> None:
    """``tracePropertyBlocksRequestedAndReceivedPerPeerPraos`` (T:281-314)."""
    required = {p: pts for p, pts in ((1, chain_points(fork1)), (2, chain_points(fork2))) if pts}
    assert requested_points(events) == required
    assert received_points(events) == required


def check_blocks_requested_and_received_all_peers(
    fork1: AnchoredFragment[Blk], fork2: AnchoredFragment[Blk], events: list[Any]
) -> None:
    """``tracePropertyBlocksRequestedAndReceivedAllPeersPraos`` (T:387-418)."""
    required = set(chain_points(fork1)) | set(chain_points(fork2))
    assert {p for pts in requested_points(events).values() for p in pts} == required
    assert {p for pts in received_points(events).values() for p in pts} == required


def _genesis_required(
    fork1: Any, fork2: Any, f: Callable[[int, Any], Any], union: Any
) -> list[Any]:
    """The accepted answers: the longer fork's, or with equal lengths either's or both."""
    a, b = f(1, fork1), f(2, fork2)
    if fork1.length() == fork2.length():
        return [a, b, union(a, b)]
    return [b] if fork1.length() < fork2.length() else [a]


def check_blocks_requested_and_received_per_peer_genesis(
    fork1: AnchoredFragment[Blk], fork2: AnchoredFragment[Blk], events: list[Any]
) -> None:
    """``tracePropertyBlocksRequestedAndReceivedPerPeerGenesis`` (T:323-372): the
    per-peer sequences are those of the longer suffix, or either or both if equal.
    """

    def per_peer(peer: int, fork: Any) -> dict[int, list[Point]]:
        pts = chain_points(fork)
        return {peer: pts} if pts else {}

    required = _genesis_required(fork1, fork2, per_peer, lambda a, b: {**a, **b})
    assert requested_points(events) in required, "should request the expected blocks"
    assert received_points(events) in required, "should receive the expected blocks"


def check_blocks_requested_and_received_all_peers_genesis(
    fork1: AnchoredFragment[Blk], fork2: AnchoredFragment[Blk], events: list[Any]
) -> None:
    """``tracePropertyBlocksRequestedAndReceivedAllPeersGenesis`` (T:420-480): the blocks
    requested and received are those of the longer fork, or either or both if equal.
    """
    required = _genesis_required(fork1, fork2, lambda _peer, f: set(chain_points(f)), set.union)
    requested = {p for pts in requested_points(events).values() for p in pts}
    received = {p for pts in received_points(events).values() for p in pts}
    assert requested in required, "should request the expected blocks"
    assert received in required, "should receive the expected blocks"


def check_no_duplicate_blocks_between_peers(events: list[Any]) -> None:
    """``tracePropertyNoDuplicateBlocksBetweenPeers`` (T:486-518)."""
    req = requested_points(events)
    assert not (set(req.get(1, [])) & set(req.get(2, [])))


def check_client_state_sanity(events: list[Any]) -> None:
    """``tracePropertyClientStateSanity`` (T:524-546)."""
    for e in events:
        if not isinstance(e.event, AddedFetchRequest):
            continue
        inflight, status = e.event.inflight, e.event.status
        assert len(inflight.blocks_in_flight) * 2000 == inflight.bytes_in_flight
        assert isinstance(status, PeerFetchStatusReady | PeerFetchStatusBusy)
        if inflight.reqs_in_flight == 0:
            assert not inflight.blocks_in_flight


def check_in_flight(events: list[Any]) -> None:
    """``tracePropertyInFlight`` (T:601-669): rebuild ``fetchClientRequestVar`` and
    ``peerFetchReqsInFlight`` per peer from Added/Acknowledged/Completed/Rejected.
    """
    per_peer: dict[int, list[Any]] = {}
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
            else:  # CompletedFetchBatch, RejectedFetchBatch
                reqs -= 1
        assert pending is None, f"tracePropertyInFlight: peer {peer}: fetch requests in flight"
        assert reqs == 0, f"tracePropertyInFlight: peer {peer}: reqsInFlight = {reqs} /= 0"


# ---------------------------------------------------------------------------
# prop_blockFetchStaticNoOverlap / WithOverlap (T:102-241)
# ---------------------------------------------------------------------------

PROPERTY_SETTINGS = settings(
    max_examples=12,
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)


@pytest.mark.parametrize(
    "mode",
    [PraosFetchMode.FetchModeBulkSync, PraosFetchMode.FetchModeDeadline, GENESIS_FETCH_MODE],
)
@PROPERTY_SETTINGS
@given(forks=chain_forks())
def test_block_fetch_static_no_overlap(mode: FetchMode, forks: Any) -> None:
    """``prop_blockFetchStaticNoOverlap``: the current chain is the common prefix, so only the
    two disjoint suffixes are fetched. Bulk sync (Haskell's Praos run) checks the per-peer
    sequences, Genesis (``prop_blockFetchStaticNoOverlapGenesis``) those of the longer
    suffix; every mode checks client-state sanity and the in-flight accounting.
    """
    common, left, right = forks
    fork1, fork2 = frag(left), frag(right)
    inter = fork1.intersect(fork2)
    assert inter is not None
    _p1, _p2, suffix1, suffix2 = inter
    run = run_example(mode, frag(common), [fork1, fork2])
    assert run.finished, "the blocks were not all fetched"
    assert run.client_errors == {1: None, 2: None}
    events = run.trace.client_events()
    if mode is PraosFetchMode.FetchModeBulkSync:
        check_blocks_requested_and_received_per_peer(suffix1, suffix2, events)
    elif mode is GENESIS_FETCH_MODE:
        check_blocks_requested_and_received_per_peer_genesis(suffix1, suffix2, events)
    check_client_state_sanity(events)
    check_in_flight(events)


@pytest.mark.parametrize(
    "mode",
    [PraosFetchMode.FetchModeBulkSync, PraosFetchMode.FetchModeDeadline, GENESIS_FETCH_MODE],
)
@PROPERTY_SETTINGS
@given(forks=chain_forks())
def test_block_fetch_static_with_overlap(mode: FetchMode, forks: Any) -> None:
    """``prop_blockFetchStaticWithOverlap``: the current chain is empty, so both whole forks are
    fetched; in bulk sync no block is asked of both peers (``InFlightOtherPeer``). Genesis
    (``prop_blockFetchStaticWithOverlapGenesis``) fetches the longer fork, from one peer at a
    time, so no block is asked of both peers either.

    Haskell runs this property only in BulkSync and Genesis (``tests``, T:65-87 at
    ouroboros-network f4bf3dd0); the Deadline variant is vibe's own. There a block may be
    asked of both peers, which the harness's per-peer trace check allows for (M7.7.12g).
    """
    _common, left, right = forks
    fork1, fork2 = frag(left), frag(right)
    run = run_example(mode, AnchoredFragment.empty(AnchorGenesis()), [fork1, fork2])
    assert run.finished, "the blocks were not all fetched"
    assert run.client_errors == {1: None, 2: None}
    events = run.trace.client_events()
    if mode is PraosFetchMode.FetchModeBulkSync:
        check_blocks_requested_and_received_all_peers(fork1, fork2, events)
        check_no_duplicate_blocks_between_peers(events)
    elif mode is GENESIS_FETCH_MODE:
        check_blocks_requested_and_received_all_peers_genesis(fork1, fork2, events)
        check_no_duplicate_blocks_between_peers(events)
    else:
        # Deadline mode may fetch a block from both peers; the union is still all of it.
        check_blocks_requested_and_received_all_peers(fork1, fork2, events)
    check_client_state_sanity(events)
    check_in_flight(events)


def test_a_stalled_added_fetch_request_trace_is_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M7.7.12g: the harness waits for a peer's pending ``AddedFetchRequest`` trace.

    Three equal one-block chains in Deadline mode ask both peers for the block. The logic
    thread stalls 30 ms after each request's commit and wake-up, before its trace
    (``addNewFetchRequest`` commits, then traces, ClientState.hs:497, 529-533 at f4bf3dd0).
    A harness that checked only the union of requested points then killed the logic with
    the second peer's trace lost (CI: "peer 1: reqsInFlight = -1 /= 0").
    """
    from vibe.cardano.network import blockfetch_client_state as bcs

    notify = bcs.TFetchRequestVar.notify

    def stalled(self: Any) -> None:
        notify(self)
        if threading.current_thread().name.startswith("block-fetch-logic"):
            time.sleep(0.03)

    monkeypatch.setattr(bcs.TFetchRequestVar, "notify", stalled)
    b = Blk(slot=1, n=0, uid=next(_uids))
    BLOCKS[b.uid] = b
    fork = frag([b])
    run = run_example(
        PraosFetchMode.FetchModeDeadline, AnchoredFragment.empty(AnchorGenesis()), [fork, fork]
    )
    assert run.finished, "the blocks were not all fetched"
    assert run.client_errors == {1: None, 2: None}
    events = run.trace.client_events()
    check_blocks_requested_and_received_all_peers(fork, fork, events)
    check_client_state_sanity(events)
    check_in_flight(events)


# ---------------------------------------------------------------------------
# prop_terminate (T:914-971) over blockFetchExample0 (E:68-171)
# ---------------------------------------------------------------------------

#: Seconds per IOSim second for the termination runs.
TERMINATE_SCALE = 0.01


@pytest.mark.parametrize(
    "mode",
    [PraosFetchMode.FetchModeBulkSync, PraosFetchMode.FetchModeDeadline, GENESIS_FETCH_MODE],
)
@settings(max_examples=8, derandomize=True, deadline=None)
@given(
    forks=chain_forks(),
    delay=st.floats(min_value=0.1, max_value=4.99, allow_nan=False),
)
def test_terminate(mode: FetchMode, forks: Any, delay: float) -> None:
    """``prop_terminate``: one peer, delayed channels; ``Terminate`` after
    ``length fork * delay / 2``; block fetch must stop within ``delay * 100 + 500``
    (times scaled by :data:`TERMINATE_SCALE`). ``SmallDelay`` is below 5 s (Utils.hs:111-115).
    """
    _common, fork_chain, _other = forks
    fork = frag(fork_chain)
    d = delay * TERMINATE_SCALE
    run = run_example(
        mode,
        AnchoredFragment.empty(AnchorGenesis()),
        [fork],
        delay=d,
        terminate_after=len(fork_chain) * d / 2,
        bound=(delay * 100 + 500) * TERMINATE_SCALE,
    )
    assert run.finished, "block-fetch was unstoppable"
    assert run.client_errors == {1: None}
    check_client_state_sanity(run.trace.client_events())


# ---------------------------------------------------------------------------
# The configuration (BlockFetch.hs:136-170, 220-232; Configuration.hs:89-99)
# ---------------------------------------------------------------------------


def test_default_configuration_is_haskells() -> None:
    """``defaultBlockFetchConfiguration`` (Configuration.hs:89-99)."""
    assert default_block_fetch_configuration(7) == BlockFetchConfiguration(
        max_concurrency_bulk_sync=1,
        max_concurrency_deadline=1,
        max_requests_inflight=100,  # blockFetchPipeliningMax defaultMiniProtocolParameters
        decision_loop_interval_genesis=40 * MS,
        decision_loop_interval_praos=10 * MS,
        salt=7,
        genesis_bf_config=GenesisBlockFetchConfiguration(grace_period=10 * PICO),
    )


def test_policy_projection() -> None:
    """``fetchDecisionPolicy`` in ``blockFetchLogic`` (BlockFetch.hs:220-232); the decision
    module's default policy is the same projection of the default configuration.
    """
    size = lambda _h: 2000  # noqa: E731
    p = fetch_decision_policy(EXAMPLE_CONFIGURATION, size)
    assert (
        p.max_in_flight_reqs_per_peer,
        p.max_concurrency_bulk_sync,
        p.max_concurrency_deadline,
        p.decision_loop_interval_genesis,
        p.decision_loop_interval_praos,
        p.peer_salt,
        p.bulk_sync_grace_period,
        p.block_fetch_size,
    ) == (10, 1, 2, 40 * MS, 10 * MS, 0, 10 * PICO, size)
    assert default_fetch_decision_policy(3, size) == fetch_decision_policy(
        default_block_fetch_configuration(3), size
    )


# ---------------------------------------------------------------------------
# Measurement (not a gate): the decision's cost per iteration, 2 and 10 peers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("n_peers", [2, 10])
def test_iteration_cost_measurement(n_peers: int, record_property: Any) -> None:
    """Time ``fetchDecisionsForStateSnapshot`` on a bulk-sync snapshot of ``n_peers`` peers,
    each on its own 30-block fork of a 30-block common prefix. Recorded, not asserted.
    """
    import random

    rnd = random.Random(0)

    def draw(_s: Any) -> int:
        return rnd.choice([1] * 25 + [0] * 5 + [2] * 5 + [3])

    common = _extend(draw, [], 30)
    chains = {p: frag(_extend(draw, common, 30)) for p in range(1, n_peers + 1)}
    states = {}
    for p in chains:
        sv = new_fetch_client_state_vars()
        states[p] = (PeerFetchStatusReady(frozenset(), IsIdle.IS_IDLE), sv.in_flight_var.value, sv)
    snapshot = FetchStateSnapshot(
        current_chain=frag(common),
        peer_chains=chains,
        peer_states=states,
        peer_gsvs=dict.fromkeys(chains, DEFAULT_GSV),
        fetched_blocks=lambda _p: False,
        fetch_mode=PraosFetchMode.FetchModeBulkSync,
        fetched_max_slot_no=NO_MAX_SLOT_NO,
        chain_sel_starvation=ChainSelStarvationEndedAt(0),
        chain_comparison=_Comparison(),
    )
    pol = fetch_decision_policy(EXAMPLE_CONFIGURATION, lambda _h: 2000)
    handlers = (INITIAL_PEERS_ORDER, lambda _o: None, lambda _p: None)
    rounds = 50
    start = time.perf_counter()
    for _ in range(rounds):
        fetch_decisions_for_state_snapshot(lambda _e: None, pol, snapshot, handlers)
    per_iteration_ms = (time.perf_counter() - start) / rounds * 1000
    record_property(f"iteration_ms_{n_peers}_peers", round(per_iteration_ms, 3))
    print(f"\nfetchDecisionsForStateSnapshot, {n_peers} peers: {per_iteration_ms:.3f} ms")
