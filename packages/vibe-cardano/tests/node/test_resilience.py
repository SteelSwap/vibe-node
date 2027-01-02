"""The static-peer connector's redial policy: Haskell's retry delays, fail count and rethrow policy.

:class:`~vibe.cardano.node.static_peers.StaticPeerConnector` stands in for the
peer-selection governor's handling of one peer (ouroboros-network f4bf3dd0):

* a failed connect or handshake (a failed cold to warm promotion) waits
  ``fuzz + 5 * 2^min(n-1, 5)`` seconds, ``fuzz`` from ``randomR (-2, 2)``
  (``jobPromoteColdPeer``,
  ``ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/EstablishedPeers.hs:470-560``);
* an established connection that ends (an asynchronous demotion to cold) waits
  its ``RepromoteDelay`` plus ``randomR (0.1, 4)`` (the governor's
  ``connections``, ``PeerSelection/Governor/Monitor.hs:114-190``): 10 s for an
  error, ``repromoteErrorDelay`` (``Diffusion/Policies.hs:82-83``);
* every failure counts (``reportFailures``,
  ``PeerSelection/State/KnownPeers.hs:452-500``), and the count is cleared once
  the peer has been hot for ``policyClearFailCountDelay`` (``setCurrentTime``,
  KnownPeers.hs:307-345);
* an exception the node's rethrow policy calls ``ShutdownNode``
  (``consensusRethrowPolicy``, ouroboros-consensus
  ``Ouroboros/Consensus/Node/RethrowPolicy.hs:50-144``) ends the node; any
  other ends only the connection (``ShutdownPeer``).

The connections here are in memory: a fake mux whose channels fail with
``MuxClosedError`` once it stops, under the real runner on its linked thread.
The socket-level connection is ``test_outbound_n2n_connection.py``.
"""

from __future__ import annotations

import asyncio
import itertools
import random
import threading
from typing import Any

import pytest

from vibe.cardano.consensus.blockchain_time import SystemClockMovedBackException
from vibe.cardano.consensus.header_validation import HeaderEnvelopeFailure, UnexpectedBlockNo
from vibe.cardano.network.block import ORIGIN, Point, Tip
from vibe.cardano.network.chainsync_client import (
    REJECT_INVALID_BLOCKS_LABEL,
    HeaderError,
    InvalidBlock,
    RolledBackPastIntersection,
)
from vibe.cardano.network.connection_id import ConnectionId, SockAddrInet
from vibe.cardano.node import static_peers
from vibe.cardano.node.config import PeerAddress
from vibe.cardano.node.db_lock import DbLocked
from vibe.cardano.node.n2n_connection import MiniProtocolOutcome, node_to_node_return_policy
from vibe.cardano.node.static_peers import (
    CLEAR_FAIL_COUNT_DELAY,
    StaticPeer,
    StaticPeerConnector,
    _Connection,
    cold_peer_retry_delay,
    shuts_down_node,
)
from vibe.cardano.storage.chain_db.api import ClosedDBError, PeerSentAnInvalidBlockException
from vibe.core.multiplexer import BearerClosedError, MuxClosedError
from vibe.core.protocols.limits import ExceededTimeLimit
from vibe.core.resource_registry import ExceptionInLinkedThread, with_registry

from .static_peer_harness import ConnectorApps, LoopThread, Sleeps, serve, wait_until

pytestmark = pytest.mark.unit

MAGIC = 42
SEED = 7
ADDR = PeerAddress(host="192.0.2.1", port=3001)
CONN = ConnectionId(
    SockAddrInet(40000, bytes([192, 0, 2, 9])), SockAddrInet(3001, bytes([192, 0, 2, 1]))
)


# ---------------------------------------------------------------------------
# An in-memory connection: channels that fail once the mux stops
# ---------------------------------------------------------------------------


class _FakeChannel:
    def __init__(self) -> None:
        self._closed = asyncio.Event()

    @property
    def is_closed(self) -> bool:
        return self._closed.is_set()

    @property
    def egress_buffered(self) -> int:
        return 0

    async def send(self, _payload: bytes) -> None:
        if self.is_closed:
            raise MuxClosedError("channel closed")

    async def recv(self) -> bytes:
        await self._closed.wait()
        raise MuxClosedError("channel closed")

    def close(self) -> None:
        self._closed.set()


class _FakeMux:
    """``run`` until ``close`` (or ``after`` seconds, then ``error``); the channels close with it."""

    def __init__(self, error: BaseException | None = None, after: float | None = None) -> None:
        self.channels = {n: _FakeChannel() for n in (2, 3, 4, 8)}
        self.error = error
        self.after = after
        self._stop = asyncio.Event()

    async def run(self) -> None:
        try:
            if self.after is None:
                await self._stop.wait()
            else:
                await asyncio.wait_for(self._stop.wait(), self.after)
        except TimeoutError:
            if self.error is not None:
                raise self.error from None
        finally:
            for ch in self.channels.values():
                ch.close()

    async def close(self) -> None:
        self._stop.set()
        for ch in self.channels.values():
            ch.close()


class _FakeBearer:
    async def close(self) -> None:
        return None


class _Connects:
    """The connector's ``_connect``: each call takes the next step.

    A step is an exception (the connect fails with it) or a ``_FakeMux``
    factory (the connect succeeds on it); once the steps run out, the call
    waits until the connector stops.
    """

    def __init__(self, steps: list[Any]) -> None:
        self.steps = list(steps)
        self.calls = 0

    async def __call__(self, address: PeerAddress) -> _Connection:
        self.calls += 1
        if not self.steps:
            await asyncio.Event().wait()
        step = self.steps.pop(0)
        if isinstance(step, BaseException):
            raise step
        mux = step()
        return _Connection(
            address=address,
            bearer=_FakeBearer(),  # type: ignore[arg-type]
            mux=mux,
            mux_task=asyncio.ensure_future(mux.run()),
            connection_id=CONN,
            version=None,
            channels=mux.channels,
            resp_channels={},
            duplex=False,
            peer_sharing=False,
        )


def _run(
    steps: list[Any], waits: int, apps: ConnectorApps | None = None
) -> tuple[StaticPeerConnector, Sleeps, _Connects]:
    """Run one static peer through ``steps`` until the connector has waited ``waits`` times."""
    sleeps = Sleeps(waits)
    connects = _Connects(steps)
    with with_registry() as reg:
        lt = LoopThread(reg)
        connector = StaticPeerConnector(
            [StaticPeer(ADDR)],
            network_magic=MAGIC,
            peer_sharing=False,
            apps=apps or ConnectorApps(),
            registry=reg,
            rng=random.Random(SEED),
            sleep=sleeps,
        )
        connector._connect = connects  # type: ignore[method-assign]
        lt.call(connector.start())
        wait_until(lambda: len(sleeps.delays) >= waits, 15, f"{waits} redial waits")
        # the dial after the last wait (the steps have run out: it waits for the stop)
        wait_until(lambda: connects.calls > waits, 5, "the redial after the last wait")
        lt.call(connector.stop())
        lt.close()
    return connector, sleeps, connects


def _fail_count(connector: StaticPeerConnector) -> int:
    return connector._peers[str(ADDR)].fail_count


# ---------------------------------------------------------------------------
# A failed connect: jobPromoteColdPeer's backoff
# ---------------------------------------------------------------------------


def test_cold_peer_retry_delay_is_haskells_formula() -> None:
    """``delay failCount = fuzz + 5 * 2 ^ (pred failCount `min` 5)``: 5, 10, 20, 40, 80, 160."""
    assert [cold_peer_retry_delay(n, 0.0) for n in range(1, 9)] == [
        5,
        10,
        20,
        40,
        80,
        160,
        160,
        160,
    ]
    assert cold_peer_retry_delay(3, -1.5) == 18.5


def test_failed_connects_wait_haskells_delays_with_the_seeded_fuzz() -> None:
    """Eight refusals in a row: each wait is the formula with the next ``randomR (-2, 2)``."""
    connector, sleeps, connects = _run([ConnectionRefusedError()] * 8, waits=8)
    rng = random.Random(SEED)
    want = [cold_peer_retry_delay(n, rng.uniform(-2.0, 2.0)) for n in range(1, 9)]
    assert sleeps.delays == want
    assert connects.calls == 9
    assert _fail_count(connector) == 8


@pytest.mark.parametrize(
    "error",
    [
        MuxClosedError("mux closed"),
        BearerClosedError("bearer closed"),
        ConnectionError("Handshake with 192.0.2.1:3001 failed: handshake outcome refused"),
        OSError("no route to host"),
        TimeoutError(),
    ],
    ids=lambda e: type(e).__name__,
)
def test_every_connect_error_redials(error: BaseException) -> None:
    """Whatever the connect or handshake raised, the peer is dialled again after the first delay."""
    _connector, sleeps, connects = _run([error], waits=1)
    rng = random.Random(SEED)
    assert sleeps.delays == [cold_peer_retry_delay(1, rng.uniform(-2.0, 2.0))]
    assert connects.calls == 2


# ---------------------------------------------------------------------------
# An established connection that ends: the asynchronous demotion to cold
# ---------------------------------------------------------------------------


def _ends_with(error: BaseException) -> Any:
    return lambda: _FakeMux(error=error, after=0.05)


def _boom(_ctx: Any, _channel: Any) -> None:
    raise ValueError("a client failed")


def _invalid_block(_ctx: Any, _channel: Any) -> None:
    # what mkPunishThisThread throws into the fetch client's thread
    raise PeerSentAnInvalidBlockException()


_P5 = Point(slot=5, hash=b"\x05" * 32)


def _header_error(_ctx: Any, _channel: Any) -> None:
    # the chain-sync client's disconnect = throwIO (ChainSync/Client.hs:897, 1928-1932)
    raise HeaderError(
        _P5, HeaderEnvelopeFailure(UnexpectedBlockNo(6, 5)), Tip(ORIGIN, 0), Tip(_P5, 5)
    )


def _rejected_invalid_block(_ctx: Any, _channel: Any) -> None:
    # invalidBlockRejector's InvalidBlock through withWatcher's link (Util/STM.hs:218-221):
    # a SystemExit subclass in vibe
    raise ExceptionInLinkedThread(
        REJECT_INVALID_BLOCKS_LABEL, InvalidBlock(_P5, _P5.hash, "invalid")
    )


@pytest.mark.parametrize(
    ("step", "app"),
    [
        pytest.param(_ends_with(MuxClosedError("mux closed")), {}, id="MuxClosedError"),
        pytest.param(_ends_with(BearerClosedError("peer closed")), {}, id="BearerClosedError"),
        pytest.param(_ends_with(ConnectionResetError()), {}, id="ConnectionResetError"),
        pytest.param(_FakeMux, {"cs": _boom}, id="runner-error"),
        pytest.param(_FakeMux, {"bf": _invalid_block}, id="invalid-block"),
        pytest.param(_FakeMux, {"cs": _header_error}, id="chain-sync-HeaderError"),
        pytest.param(
            _FakeMux, {"cs": _rejected_invalid_block}, id="chain-sync-InvalidBlock-linked"
        ),
    ],
)
def test_an_established_failure_waits_the_error_delay_then_redials(
    step: Any, app: dict[str, Any]
) -> None:
    """``ShutdownPeer``: the connection ends, the peer is cold with ``repromoteErrorDelay`` 10 s
    plus ``randomR (0.1, 4)``, one failure counted, then the peer is dialled again.

    The chain-sync cases are M7.7.13's drop: a ``ChainSyncClientException``, bare or inside
    ``ExceptionInLinkedThread`` (a ``SystemExit`` subclass in vibe), is ``ShutdownPeer``
    (``consensusRethrowPolicy``, ``Ouroboros/Consensus/Node/RethrowPolicy.hs:117, 119-122,
    139``), so the connector redials and the node runs on. The connections themselves are
    ``test_n2n_apps.py``'s section 10.
    """
    connector, sleeps, connects = _run([step], waits=1, apps=ConnectorApps(**app))
    rng = random.Random(SEED)
    rng.getrandbits(64)  # the connection's own generator, split off at its start
    assert sleeps.delays == [10.0 + rng.uniform(0.1, 4.0)]
    assert _fail_count(connector) == 1
    assert connects.calls == 2
    assert connector.connected_count == 0


def test_the_fail_count_clears_once_the_peer_was_hot_long_enough(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two refusals, a connection that fails, a refusal: the last wait is for ``n = 4`` while
    the clear is pending (``policyClearFailCountDelay`` 120 s), for ``n = 2`` once it has fired.
    """
    assert CLEAR_FAIL_COUNT_DELAY == 120.0
    steps = [
        ConnectionRefusedError(),
        ConnectionRefusedError(),
        _ends_with(MuxClosedError("mux closed")),
        ConnectionRefusedError(),
    ]
    connector, sleeps, _ = _run(steps, waits=4)
    rng = random.Random(SEED)
    want = [cold_peer_retry_delay(n, rng.uniform(-2.0, 2.0)) for n in (1, 2)]
    rng.getrandbits(64)  # the connection's own generator, split off at its start
    want.append(10.0 + rng.uniform(0.1, 4.0))
    want.append(cold_peer_retry_delay(4, rng.uniform(-2.0, 2.0)))
    assert sleeps.delays == want
    assert _fail_count(connector) == 4

    monkeypatch.setattr(static_peers, "CLEAR_FAIL_COUNT_DELAY", 0.0)
    connector, sleeps, _ = _run(steps, waits=4)
    fuzz4 = want[3] - cold_peer_retry_delay(4, 0.0)  # the same fourth draw
    assert sleeps.delays == [*want[:3], cold_peer_retry_delay(2, fuzz4)]
    assert _fail_count(connector) == 2


def test_the_warm_and_cold_delays_add_the_governors_fuzz() -> None:
    """The governor's ``connections`` (Monitor.hs:114-190) adds ``randomR (0.1, 10)`` to
    the return delay of a peer gone warm, ``randomR (0.1, 4)`` to one gone cold; no ended
    app: no warm delay, a cold one of 0.
    """
    tip = Tip(point=ORIGIN, block_number=0)
    outs = {"ChainSyncClient": MiniProtocolOutcome(RolledBackPastIntersection(ORIGIN, tip, tip))}
    connector = StaticPeerConnector(
        [], network_magic=MAGIC, peer_sharing=False, rng=random.Random(SEED)
    )
    rng = random.Random(SEED)
    conn_rng = random.Random(SEED + 1)
    assert connector._warm_return_policy(outs, random.Random(SEED + 1)) == 180.0 + (
        conn_rng.uniform(0.1, 10.0)
    )
    assert connector._cold_delay(outs) == 180.0 + rng.uniform(0.1, 4.0)
    assert connector._cold_delay({}) == 0.0
    assert connector._warm_return_policy({}, conn_rng) is None


class _ThreadRecordingRandom(random.Random):
    """A ``random.Random`` that records the thread of every draw."""

    def __init__(self, seed: int) -> None:
        self.threads: set[int] = set()
        super().__init__(seed)

    def random(self) -> float:
        self.threads.add(threading.get_ident())
        return super().random()

    def getrandbits(self, k: int, /) -> int:
        self.threads.add(threading.get_ident())
        return super().getrandbits(k)


def test_the_connectors_generator_is_drawn_only_on_the_event_loop() -> None:
    """A connection goes warm (chain-sync rolled back past the intersection): its warm fuzz is
    drawn on the connection's runner thread from the connection's own generator, split off the
    connector's on the loop, so the connector's generator is never drawn off the loop and a
    seed gives the same draws whatever the threads' timing (the governor's ``connections``
    draws every fuzz from one generator, Monitor.hs:114-190).
    """
    tip = Tip(point=ORIGIN, block_number=0)
    rolled_back = RolledBackPastIntersection(ORIGIN, tip, tip)
    warm_calls: list[float | None] = []

    def policy(outcomes: dict[str, MiniProtocolOutcome]) -> float | None:
        delay = node_to_node_return_policy(outcomes)
        warm_calls.append(delay)
        return delay

    rng = _ThreadRecordingRandom(SEED)
    sleeps = Sleeps(0)
    connects = _Connects([_FakeMux])
    with with_registry() as reg:
        lt = LoopThread(reg)

        async def loop_ident() -> int:
            return threading.get_ident()

        loop_thread = lt.call(loop_ident())
        connector = StaticPeerConnector(
            [StaticPeer(ADDR)],
            network_magic=MAGIC,
            peer_sharing=False,
            apps=ConnectorApps(cs=lambda _ctx, _ch: rolled_back),
            registry=reg,
            rng=rng,
            return_policy=policy,
            sleep=sleeps,
        )
        connector._connect = connects  # type: ignore[method-assign]
        lt.call(connector.start())
        wait_until(lambda: 180.0 in warm_calls, 10, "the connection going warm")
        lt.call(connector.stop())
        lt.close()
    assert rng.threads == {loop_thread}


class _RecordingGovernor:
    """The governor's event methods the connector calls; each records its call (thread-safe)."""

    def __init__(self) -> None:
        self.events: list[tuple[str, Any]] = []
        self._lock = threading.Lock()

    def _record(self, name: str, peer: Any) -> None:
        with self._lock:
            self.events.append((name, peer))

    def snapshot(self) -> list[tuple[str, Any]]:
        with self._lock:
            return list(self.events)

    def public_roots(self, _public: Any, _bootstrap: Any) -> None:
        return None

    def local_roots(self, _roots: Any, _configs: Any = None) -> None:
        return None

    def promote_cold_done(self, peer: Any, _peer_sharing: Any) -> None:
        self._record("promote_cold_done", peer)

    def promote_warm_done(self, peer: Any) -> None:
        self._record("promote_warm_done", peer)

    def demoted_to_warm(self, peer: Any) -> None:
        self._record("demoted_to_warm", peer)

    def demoted_to_cold(self, peer: Any, _delay: Any) -> None:
        self._record("demoted_to_cold", peer)

    def promote_cold_failed(self, peer: Any) -> None:
        self._record("promote_cold_failed", peer)


def test_a_connection_going_warm_and_hot_again_is_reported_to_the_governor() -> None:
    """M7.7.17b: the connection's chain-sync returns, so its hot protocols end and it is
    ``PeerWarm`` (PeerStateActions.hs:1006-1014): the governor hears the asynchronous
    demotion to warm (``Monitor.connections``' warm branch, Monitor.hs:114-257). The runner
    re-promotes it after the return policy's delay (here 0): the governor hears the
    warm-to-hot completion (``jobPromoteWarmPeer``, ActivePeers.hs:560-595). The first
    promotion is the handshake's report, once; a stop of the node is no demotion to cold.
    """
    from vibe.cardano.network.peersharing import PeerAddress as SockAddr

    tip = Tip(point=ORIGIN, block_number=0)
    rolled_back = RolledBackPastIntersection(ORIGIN, tip, tip)
    cs_runs = itertools.count()

    def cs(ctx: Any, channel: Any) -> Any:
        if next(cs_runs) == 0:
            return rolled_back
        return serve(ctx, channel)

    gov = _RecordingGovernor()
    x = SockAddr.from_socket(ADDR.host, ADDR.port)
    want = [
        ("promote_cold_done", x),
        ("promote_warm_done", x),
        ("demoted_to_warm", x),
        ("promote_warm_done", x),
    ]
    apps = ConnectorApps(cs=cs)
    connects = _Connects([_FakeMux])
    with with_registry() as reg:
        lt = LoopThread(reg)
        connector = StaticPeerConnector(
            [StaticPeer(ADDR)],
            network_magic=MAGIC,
            peer_sharing=False,
            apps=apps,
            registry=reg,
            rng=random.Random(SEED),
            governor=gov,
            # below the fuzz's (0.1, 10): the re-promotion is due at once
            return_policy=lambda _outcomes: -20.0,
            sleep=Sleeps(0),
        )
        connector._connect = connects  # type: ignore[method-assign]
        lt.call(connector.start())
        wait_until(lambda: len(gov.snapshot()) >= len(want), 10, "warm and hot again")
        wait_until(lambda: apps.count("cs") >= 2, 5, "the hot protocols started again")
        lt.call(connector.stop())
        lt.close()
    assert gov.snapshot() == want


# ---------------------------------------------------------------------------
# The rethrow policy: ShutdownNode ends the node
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "fatal"),
    [
        (ClosedDBError(), True),
        (DbLocked("/db/lock"), True),
        (SystemClockMovedBackException(10, 5), True),
        (ExceptionInLinkedThread("t", ClosedDBError()), True),
        (PeerSentAnInvalidBlockException(), False),
        (ExceededTimeLimit("StNext"), False),
        (MuxClosedError("x"), False),
        (ConnectionResetError(), False),
        (OSError("a network error"), False),
        (TimeoutError(), False),
        (ValueError(), False),
    ],
    ids=lambda v: type(v).__name__ if isinstance(v, BaseException) else str(v),
)
def test_shuts_down_node_is_the_consensus_rethrow_policy(
    error: BaseException, fatal: bool
) -> None:
    assert shuts_down_node(error) is fatal


def test_a_storage_failure_in_a_connection_ends_the_node() -> None:
    """``ShutdownNode``: the ``Connection`` thread re-raises the failure, linked to the
    registry's owner, as ``classifyExceptions`` throws to the main thread
    (ConnectionHandler.hs:294-313); no redial.
    """

    def fails(_ctx: Any, _channel: Any) -> None:
        raise ClosedDBError()

    sleeps = Sleeps(1)
    connects = _Connects([_FakeMux])
    with pytest.raises(ExceptionInLinkedThread) as info:
        with with_registry() as reg:
            lt = LoopThread(reg)
            connector = StaticPeerConnector(
                [StaticPeer(ADDR)],
                network_magic=MAGIC,
                peer_sharing=False,
                apps=ConnectorApps(cs=fails),
                registry=reg,
                rng=random.Random(SEED),
                sleep=sleeps,
            )
            connector._connect = connects  # type: ignore[method-assign]
            lt.call(connector.start())
            wait_until(lambda: False, 10, "the linked failure")
    assert info.value.label == f"Connection {CONN}"
    assert isinstance(info.value.exception, ClosedDBError)
    assert sleeps.delays == []
    assert connects.calls == 1
