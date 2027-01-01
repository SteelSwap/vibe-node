"""The m7.7.12d initiator-side library: the connection runner, its contexts, codecs, RNG, Q5 read.

* :class:`~vibe.cardano.node.n2n_connection.InitiatorConnection` against
  Haskell's ``startProtocols`` / ``peerMonitoringLoop`` (ouroboros-network
  f4bf3dd0, ``ouroboros-network/lib/Ouroboros/Network/PeerSelection/PeerStateActions.hs``,
  PSA below) and the mux ``monitor`` (network-mux ``Network/Mux.hs:600-660``);
* ``mkInitiatorContext`` (PSA:452-470) and the ``controlMessageBundle``
  (``ConnectionHandler.hs:364-368``), written as ``closePeerConnection`` does
  (one transaction, PSA:1057-1060);
* ``_cardano_codecs`` over the ``CardanoNodeToNodeVersion2`` header goldens;
* ``chainSyncRng``: one split of the apps' generator (cardano-diffusion
  ``NodeToNode.hs:796``, NTN below), the same for every peer (NTN:835-837);
* the Q5 read of the candidates' largest head block number;
* the m7.7.12c re-promotion of a warm connection: ``returnPolicy``
  (ouroboros-consensus ``Ouroboros/Consensus/Node/ExitPolicy.hs:24-37``)
  folded as ``monitorPeerConnection`` does (PSA:908-948), and the runner's
  ``PeerStatus``.

The end-to-end apps over the real ChainSel run through the same runner in
``test_n2n_apps.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import random
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure
from vibe.cardano.network import control_message as cm
from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, Anchor, AnchoredFragment
from vibe.cardano.network.block import ORIGIN, Tip
from vibe.cardano.network.chainsync_client import (
    AskedToTerminate,
    ControlMessage,
    ForkTooDeep,
    NoMoreIntersection,
    RolledBackPastIntersection,
)
from vibe.cardano.network.chainsync_client_state import (
    ChainSyncClientHandle,
    ChainSyncState,
    new_chain_sync_client_handle_collection,
)
from vibe.cardano.network.chainsync_protocol import ChainSyncStateToken
from vibe.cardano.network.connection_id import ConnectionId, SockAddrInet
from vibe.cardano.network.control_message import ControlMessageVar
from vibe.cardano.network.node_to_node import (
    BLOCK_FETCH_MINI_PROTOCOL_NUM,
    CHAIN_SYNC_MINI_PROTOCOL_NUM,
    KEEP_ALIVE_MINI_PROTOCOL_NUM,
    TX_SUBMISSION_MINI_PROTOCOL_NUM,
)
from vibe.cardano.node import n2n_apps
from vibe.cardano.node.gsm import GsmState
from vibe.cardano.node.kernel_fetch import CandidatePeerTip, max_candidate_head_block_no
from vibe.cardano.node.n2n_connection import (
    MUX,
    REPROMOTE_ERROR_DELAY,
    ControlMessageBundle,
    InitiatorConnection,
    MiniProtocolOutcome,
    PeerStatus,
    ProtocolTemperature,
    mk_initiator_context,
    node_to_node_return_policy,
)
from vibe.core.resource_registry import AsyncCancelled, with_registry
from vibe.core.stm import TVar, atomically

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
N2N_GOLDEN = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2"
)
CONN = ConnectionId(
    SockAddrInet(3001, bytes([192, 0, 2, 1])), SockAddrInet(3001, bytes([192, 0, 2, 2]))
)
CS, BF, KA, TX = (
    CHAIN_SYNC_MINI_PROTOCOL_NUM,
    BLOCK_FETCH_MINI_PROTOCOL_NUM,
    KEEP_ALIVE_MINI_PROTOCOL_NUM,
    TX_SUBMISSION_MINI_PROTOCOL_NUM,
)


def wait_until(cond: Any, timeout: float, what: str) -> None:
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.01)


# ---------------------------------------------------------------------------
# A mux that is not a network: channels are labels, run waits for close
# ---------------------------------------------------------------------------


class FakeMux:
    def __init__(self) -> None:
        self.added: list[int] = []
        self.closed = threading.Event()
        self._stop: asyncio.Event | None = None

    def add_protocol(self, num: int) -> str:
        self.added.append(num)
        return f"channel {num}"

    async def run(self) -> None:
        self._stop = asyncio.Event()
        await self._stop.wait()

    async def close(self) -> None:
        self.closed.set()
        if self._stop is not None:
            self._stop.set()

    def end_from_peer(self, loop: asyncio.AbstractEventLoop) -> None:
        """The bearer closed: ``run`` returns (``BearerClosed`` with protocols running)."""
        assert self._stop is not None
        loop.call_soon_threadsafe(self._stop.set)


def _until(ctx: Any, msg: ControlMessage) -> None:
    """A blocking app body: wait (in slices, so a ``throwTo`` lands) for ``msg``."""
    while ctx.control_message() is not msg:
        time.sleep(0.01)


def _forever() -> None:
    while True:
        time.sleep(0.01)


def _tx_until_terminate(ctx: Any) -> None:
    """The tx-submission client's default body: it returns once it reads ``Terminate``.

    ``txSubmissionOutbound`` answers a blocking ``MsgRequestTxIds`` with
    ``MsgDone`` after ``Terminate`` (Outbound.hs:164-172) and returns
    ``NoInitiatorResult``; a Haskell inbound keeps one such request pending.
    """
    _until(ctx, ControlMessage.TERMINATE)


class FakeApps:
    """Each app records its context and channel and runs the given body.

    ``tx`` (the tx-submission client, M7.7.11b) defaults to
    :func:`_tx_until_terminate`; the other bodies must be given.
    """

    def __init__(self, **bodies: Any) -> None:
        self.calls: dict[str, tuple[Any, Any, Any]] = {}
        self.bodies = {"tx": _tx_until_terminate, **bodies}

    def _call(self, name: str, version: Any, ctx: Any, channel: Any) -> Any:
        self.calls[name] = (version, ctx, channel)
        return self.bodies[name](ctx)

    def a_chain_sync_client(self, version: Any, ctx: Any, channel: Any) -> Any:
        return self._call("cs", version, ctx, channel)

    def a_block_fetch_client(self, version: Any, ctx: Any, channel: Any) -> Any:
        return self._call("bf", version, ctx, channel)

    def a_keep_alive_client(self, version: Any, ctx: Any, channel: Any) -> Any:
        return self._call("ka", version, ctx, channel)

    def a_tx_submission_client(self, version: Any, ctx: Any, channel: Any) -> Any:
        return self._call("tx", version, ctx, channel)


class Running:
    """An ``InitiatorConnection`` run on a thread of its own registry."""

    def __init__(self, conn: InitiatorConnection) -> None:
        self.conn = conn
        self.done = threading.Event()
        self.result: dict[str, Any] | None = None
        self._stack = contextlib.ExitStack()
        reg = self._stack.enter_context(with_registry())
        reg.fork_linked_thread("connection under test", self._run)

    def _run(self) -> None:
        try:
            self.result = self.conn.run()
        finally:
            self.done.set()

    def close(self) -> None:
        self._stack.close()


@pytest.fixture
def running() -> Any:
    started: list[Running] = []

    def start(conn: InitiatorConnection) -> Running:
        r = Running(conn)
        started.append(r)
        return r

    yield start
    for r in started:
        r.close()


# ---------------------------------------------------------------------------
# The runner
# ---------------------------------------------------------------------------


def test_apps_get_the_temperature_contexts_and_their_channels(running: Any) -> None:
    """``startProtocols`` (PSA:1149-1196): each app gets its temperature's ``mkInitiatorContext``
    (the hot variable for chain-sync, block fetch and tx-submission, the established one for
    keep-alive) and a ``LoopChannel`` over its own mux channel; the owned mux has exactly the
    four channels.
    """
    apps = FakeApps(
        cs=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
        bf=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
        ka=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
    )
    mux = FakeMux()
    bundle = ControlMessageBundle()
    conn = InitiatorConnection(
        apps,  # type: ignore[arg-type]
        "v14",
        CONN,
        mux,
        control=bundle,
        is_big_ledger_peer=True,
        peer_trustable=True,
    )
    r = running(conn)
    wait_until(lambda: len(apps.calls) == 4, 5, "the four apps start")
    assert sorted(mux.added) == sorted([CS, BF, KA, TX])
    for name, var, num in (
        ("cs", bundle.hot, CS),
        ("bf", bundle.hot, BF),
        ("ka", bundle.established, KA),
        ("tx", bundle.hot, TX),
    ):
        version, ctx, channel = apps.calls[name]
        assert version == "v14"
        assert ctx.eic_connection_id == CONN
        assert ctx.eic_control_message is var, name
        assert ctx.eic_is_big_ledger_peer is True and ctx.eic_extra_flags is True
        assert channel._channel == f"channel {num}"
    bundle.terminate()
    assert r.done.wait(5)
    assert r.result is not None and set(r.result) == {
        "ChainSyncClient",
        "BlockFetchClient",
        "KeepAliveClient",
        "TxSubmissionClient",
        MUX,
    }
    assert all(o.error is None for o in r.result.values())
    assert mux.closed.is_set()


def test_a_hot_return_deactivates_and_keeps_the_connection(running: Any) -> None:
    """``WithHot MiniProtocolSuccess`` (PSA:746-748): ``deactivatePeerConnection`` writes
    ``Terminate`` to the hot variable only (PSA:996-999), so block fetch ends and keep-alive
    and the connection run on; the established return then closes it (PSA:762-767).
    """
    apps = FakeApps(
        cs=lambda ctx: "rolled back",
        bf=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
        ka=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
    )
    mux = FakeMux()
    conn = InitiatorConnection(apps, None, CONN, mux)  # type: ignore[arg-type]
    r = running(conn)
    wait_until(lambda: "BlockFetchClient" in conn.results(), 5, "block fetch ends")
    assert conn.results()["ChainSyncClient"].result == "rolled back"
    assert conn.control.hot() is ControlMessage.TERMINATE
    assert conn.control.established() is ControlMessage.CONTINUE
    time.sleep(0.2)
    assert not r.done.is_set() and not mux.closed.is_set()
    assert "KeepAliveClient" not in conn.results()
    conn.control.established.write(ControlMessage.TERMINATE)
    assert r.done.wait(5)
    assert mux.closed.is_set()


def test_an_established_return_closes_the_connection(running: Any) -> None:
    """``WithEstablished MiniProtocolSuccess`` (PSA:762-767): ``closePeerConnection`` writes
    ``Terminate`` to every variable; the hot apps end and so does the connection.
    """
    apps = FakeApps(
        cs=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
        bf=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
        ka=lambda ctx: "done",
    )
    mux = FakeMux()
    conn = InitiatorConnection(apps, None, CONN, mux)  # type: ignore[arg-type]
    r = running(conn)
    assert r.done.wait(5)
    assert r.result is not None
    assert all(o.error is None for o in r.result.values()), r.result
    assert conn.control.warm() is ControlMessage.TERMINATE
    assert mux.closed.is_set()


def test_an_app_exception_tears_the_connection_down(running: Any) -> None:
    """``MiniProtocolException`` fails the mux (Mux.hs:614-620): the runner cancels the other
    apps, which would run forever, so they end with ``AsyncCancelled``, then closes the mux.
    """
    boom = ValueError("peer misbehaved")

    def fail(_ctx: Any) -> None:
        raise boom

    apps = FakeApps(cs=fail, bf=lambda _c: _forever(), ka=lambda _c: _forever())
    mux = FakeMux()
    conn = InitiatorConnection(apps, None, CONN, mux)  # type: ignore[arg-type]
    r = running(conn)
    assert r.done.wait(5)
    assert r.result is not None
    assert r.result["ChainSyncClient"].error is boom
    assert isinstance(r.result["BlockFetchClient"].error, AsyncCancelled)
    assert isinstance(r.result["KeepAliveClient"].error, AsyncCancelled)
    assert conn.failure is boom
    assert mux.closed.is_set()


def test_the_failure_is_the_first_synchronous_exception_not_the_cleanup_kill(
    running: Any,
) -> None:
    """``miniProtocolKilled`` keeps "the first published synchronous mini-protocol exception"
    (Mux.hs:556-566): a block-fetch failure's cleanup kills the chain-sync client first
    (``bracketFetchClient``'s release, ClientRegistry.hs:181-191), yet the connection ends
    with the block-fetch failure, as Haskell's ``TraceExceptionExit`` names it.
    """
    boom = ValueError("BlockFetchProtocolFailureInvalidBody")
    killed = threading.Event()

    def chain_sync(_ctx: Any) -> None:
        assert killed.wait(5)
        raise AsyncCancelled()  # the release's throwTo, recorded first

    def block_fetch(_ctx: Any) -> None:
        killed.set()
        try:
            _forever()
        finally:
            raise boom  # the release rethrows the client's failure

    apps = FakeApps(cs=chain_sync, bf=block_fetch, ka=lambda _c: _forever())
    conn = InitiatorConnection(apps, None, CONN, FakeMux())  # type: ignore[arg-type]
    r = running(conn)
    assert r.done.wait(5)
    assert r.result is not None
    assert list(r.result)[0] == "ChainSyncClient"
    assert isinstance(r.result["ChainSyncClient"].error, AsyncCancelled)
    assert r.result["BlockFetchClient"].error is boom
    assert conn.failure is boom


def test_with_only_kills_the_failure_is_the_first_kill(running: Any) -> None:
    """No synchronous exception: the mux fails with the kill (``MiniProtocolAsyncException``,
    Mux.hs:570-579), the first one recorded.
    """

    def killed(_ctx: Any) -> None:
        raise AsyncCancelled()

    apps = FakeApps(cs=killed, bf=lambda _c: _forever(), ka=lambda _c: _forever())
    conn = InitiatorConnection(apps, None, CONN, FakeMux())  # type: ignore[arg-type]
    r = running(conn)
    assert r.done.wait(5)
    assert r.result is not None
    assert conn.failure is r.result["ChainSyncClient"].error
    assert isinstance(conn.failure, AsyncCancelled)


class _SnapshotMux(FakeMux):
    """A ``FakeMux`` that takes the runner's outcomes when the runner closes it."""

    def __init__(self) -> None:
        super().__init__()
        self.conn: InitiatorConnection | None = None
        self.at_close: dict[str, Any] | None = None

    async def close(self) -> None:
        if self.at_close is None and self.conn is not None:
            self.at_close = self.conn.results()
        await super().close()


def test_the_apps_are_cancelled_oldest_first_before_the_mux_closes(running: Any) -> None:
    """``withJobPool``'s release (network-mux ``Control/Concurrent/JobPool.hs:105-109``):
    ``mapM_ uninterruptibleCancel`` over the jobs keyed ``(group, ThreadId)`` (:131), so the
    apps still running are cancelled in the order they were forked, keep-alive (the established
    set) before block fetch (the hot set), each waited for. A network-mux channel never fails
    because the mux stops (``recv``, ``Network/Mux.hs:902-916``), so they end with the cancel.

    Here the runner must have ended every app before it closes the mux: closing vibe's mux
    first fails a ``recv`` with ``MuxClosedError``, which a fetch client blocked waiting for a
    block then recorded on a slow runner (CI on e9b7f709). A ``FakeMux`` fails no channel, so the
    order is read at its ``close``: the outcomes, in the order they were recorded.
    """
    boom = ValueError("peer misbehaved")

    def fail(_ctx: Any) -> None:
        wait_until(lambda: {"bf", "ka", "tx"} <= set(apps.calls), 5, "the other apps start")
        raise boom

    apps = FakeApps(
        cs=fail, bf=lambda _c: _forever(), ka=lambda _c: _forever(), tx=lambda _c: _forever()
    )
    mux = _SnapshotMux()
    conn = InitiatorConnection(apps, None, CONN, mux)  # type: ignore[arg-type]
    mux.conn = conn
    r = running(conn)
    assert r.done.wait(5)
    assert mux.at_close is not None
    assert list(mux.at_close) == [
        "ChainSyncClient",
        "KeepAliveClient",
        "BlockFetchClient",
        "TxSubmissionClient",
    ], mux.at_close
    assert mux.at_close["ChainSyncClient"].error is boom
    for label in ("KeepAliveClient", "BlockFetchClient", "TxSubmissionClient"):
        assert isinstance(mux.at_close[label].error, AsyncCancelled), label


def test_the_mux_ending_ends_the_apps(running: Any) -> None:
    """The bearer closing ends ``Mx.run`` and with it the connection's protocols."""
    apps = FakeApps(
        cs=lambda _c: _forever(),
        bf=lambda _c: _forever(),
        ka=lambda _c: _forever(),
        tx=lambda _c: _forever(),
    )
    mux = FakeMux()
    conn = InitiatorConnection(apps, None, CONN, mux)  # type: ignore[arg-type]
    r = running(conn)
    wait_until(lambda: len(apps.calls) == 4, 5, "the apps start")
    assert conn._mux_loop is not None
    mux.end_from_peer(conn._mux_loop)
    assert r.done.wait(5)
    assert r.result is not None and MUX in r.result
    assert all(
        isinstance(r.result[k].error, AsyncCancelled)
        for k in ("ChainSyncClient", "BlockFetchClient", "KeepAliveClient", "TxSubmissionClient")
    )


def test_deactivate_timeout_ends_the_connection(running: Any) -> None:
    """A hot app that ignores ``Terminate`` past ``spsDeactivateTimeout`` stops the mux
    (PSA:1024-1033); here with a test-scale timeout.
    """
    apps = FakeApps(cs=lambda _c: "done", bf=lambda _c: _forever(), ka=lambda _c: _forever())
    mux = FakeMux()
    conn = InitiatorConnection(apps, None, CONN, mux, deactivate_timeout=0.2)  # type: ignore[arg-type]
    t0 = time.monotonic()
    r = running(conn)
    assert r.done.wait(5)
    assert time.monotonic() - t0 >= 0.2
    assert r.result is not None
    assert isinstance(r.result["BlockFetchClient"].error, AsyncCancelled)
    assert mux.closed.is_set()


def test_a_finished_deactivation_drops_the_deactivate_timeout(running: Any) -> None:
    """Once every hot app has ended the peer is ``PeerWarm`` (``AllSucceeded``, PSA:1006-1014):
    ``spsDeactivateTimeout`` no longer applies and the warm connection stays up past it.
    """
    apps = FakeApps(
        cs=lambda _c: "done",
        bf=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
        ka=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
    )
    mux = FakeMux()
    conn = InitiatorConnection(apps, None, CONN, mux, deactivate_timeout=0.2)  # type: ignore[arg-type]
    r = running(conn)
    wait_until(lambda: "BlockFetchClient" in conn.results(), 5, "block fetch ends")
    time.sleep(0.5)
    assert not r.done.is_set() and not mux.closed.is_set()
    assert conn._warm
    conn.control.established.write(ControlMessage.TERMINATE)
    assert r.done.wait(5)


def test_a_warm_connection_is_reactivated(running: Any) -> None:
    """``activatePeerConnection`` on a ``PeerWarm`` connection (PSA:952-979): ``Continue`` to the
    hot variable and the hot protocols started again on the same mux; the monitor waits for
    the new runs, and their return deactivates the connection again.
    """
    runs: list[int] = []

    def cs(ctx: Any) -> str:
        runs.append(1)
        if len(runs) == 1:
            return "rolled back"
        _until(ctx, ControlMessage.TERMINATE)
        return "terminated"

    apps = FakeApps(
        cs=cs,
        bf=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
        ka=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
    )
    mux = FakeMux()
    conn = InitiatorConnection(apps, None, CONN, mux)  # type: ignore[arg-type]
    r = running(conn)
    wait_until(lambda: conn._warm, 5, "the deactivation completes")
    conn.start_protocols(ProtocolTemperature.HOT)
    wait_until(lambda: len(runs) == 2, 5, "chain-sync starts again")
    assert conn.control.hot() is ControlMessage.CONTINUE
    assert "ChainSyncClient" not in conn.results() and "BlockFetchClient" not in conn.results()
    time.sleep(0.1)
    assert not r.done.is_set() and not mux.closed.is_set()
    conn.control.hot.write(ControlMessage.TERMINATE)
    wait_until(lambda: conn._warm, 5, "the second deactivation completes")
    assert conn.results()["ChainSyncClient"].result == "terminated"
    assert not r.done.is_set()
    conn.control.established.write(ControlMessage.TERMINATE)
    assert r.done.wait(5)
    assert mux.closed.is_set()


def test_a_hot_request_on_a_hot_connection_starts_nothing(running: Any) -> None:
    """Hot already: the request is ignored (Haskell's ``activatePeerConnection`` only promotes
    ``PeerWarm``, PSA:963-975), so no second chain-sync runs beside the first.
    """
    runs: list[int] = []

    def cs(ctx: Any) -> None:
        runs.append(1)
        _until(ctx, ControlMessage.TERMINATE)

    apps = FakeApps(
        cs=cs,
        bf=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
        ka=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
    )
    conn = InitiatorConnection(apps, None, CONN, FakeMux())  # type: ignore[arg-type]
    r = running(conn)
    wait_until(lambda: len(runs) == 1, 5, "chain-sync starts")
    conn.start_protocols(ProtocolTemperature.HOT)
    time.sleep(0.2)
    assert len(runs) == 1
    conn.control.terminate()
    assert r.done.wait(5)


def test_close_timeout_ends_the_connection(running: Any) -> None:
    """An established return is ``closePeerConnection`` (PSA:1048-1110): an app that ignores its
    ``Terminate`` past ``spsCloseConnectionTimeout`` is cancelled and the mux stopped.
    """
    apps = FakeApps(
        cs=lambda _c: _forever(),
        bf=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
        ka=lambda _c: "done",
    )
    mux = FakeMux()
    conn = InitiatorConnection(apps, None, CONN, mux, close_timeout=0.2)  # type: ignore[arg-type]
    t0 = time.monotonic()
    r = running(conn)
    assert r.done.wait(5)
    assert time.monotonic() - t0 >= 0.2
    assert r.result is not None
    assert isinstance(r.result["ChainSyncClient"].error, AsyncCancelled)
    assert r.result["BlockFetchClient"].error is None
    assert mux.closed.is_set()


def test_held_protocols_start_on_request_from_another_thread(running: Any) -> None:
    """``start_established=False`` holds keep-alive until ``startProtocols SingEstablished``."""
    ka_started = threading.Event()

    def ka(ctx: Any) -> None:
        ka_started.set()
        _until(ctx, ControlMessage.TERMINATE)

    apps = FakeApps(
        cs=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
        bf=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
        ka=ka,
    )
    conn = InitiatorConnection(apps, None, CONN, FakeMux(), start_established=False)  # type: ignore[arg-type]
    r = running(conn)
    wait_until(lambda: {"cs", "bf"} <= set(apps.calls), 5, "the hot apps start")
    time.sleep(0.1)
    assert not ka_started.is_set()
    conn.start_protocols(ProtocolTemperature.ESTABLISHED)
    assert ka_started.wait(5)
    conn.control.terminate()
    assert r.done.wait(5)


def test_a_mux_running_elsewhere(running: Any) -> None:
    """With ``channels`` and ``mux_loop`` the runner adds no channel and closes the mux on its loop."""
    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_forever, name="mux loop under test", daemon=True)
    t.start()
    try:
        mux = FakeMux()
        channels = {CS: "cs-ch", BF: "bf-ch", KA: "ka-ch", TX: "tx-ch"}
        apps = FakeApps(
            cs=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
            bf=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
            ka=lambda _c: "done",
        )
        conn = InitiatorConnection(apps, None, CONN, mux, channels=channels, mux_loop=loop)  # type: ignore[arg-type]
        r = running(conn)
        assert r.done.wait(5)
        assert mux.added == []
        assert apps.calls["cs"][2]._channel == "cs-ch"
        assert apps.calls["ka"][2]._mux_loop is loop
        assert mux.closed.is_set()
    finally:
        loop.call_soon_threadsafe(loop.stop)
        t.join(5)
        loop.close()
    with pytest.raises(ValueError):
        InitiatorConnection(FakeApps(), None, CONN, FakeMux(), channels={})  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Re-promotion of a warm connection (m7.7.12c): returnPolicy and PeerStatus
# ---------------------------------------------------------------------------

_TIP = Tip(point=ORIGIN, block_number=0)
#: ``returnPolicy`` (ouroboros-consensus ``Ouroboros/Consensus/Node/ExitPolicy.hs:24-37``).
_RETURN_DELAYS = [
    pytest.param(ForkTooDeep(ORIGIN, _TIP, _TIP), 120.0, id="ForkTooDeep"),
    pytest.param(NoMoreIntersection(_TIP, _TIP), 120.0, id="NoMoreIntersection"),
    pytest.param(
        RolledBackPastIntersection(ORIGIN, _TIP, _TIP), 180.0, id="RolledBackPastIntersection"
    ),
    pytest.param(AskedToTerminate(), 10.0, id="AskedToTerminate"),
    pytest.param(None, 10.0, id="NoInitiatorResult"),
]


@pytest.mark.parametrize(("result", "delay"), _RETURN_DELAYS)
def test_node_to_node_return_policy_is_haskells_return_policy(result: Any, delay: float) -> None:
    """One returned app: ``returnPolicy`` of its value (ExitPolicy.hs:24-37)."""
    assert node_to_node_return_policy({"ChainSyncClient": MiniProtocolOutcome(result)}) == delay


def test_node_to_node_return_policy_folds_with_max() -> None:
    """``monitorPeerConnection`` (PSA:908-948): ``RepromoteDelay``'s ``Max`` over every ended
    app; an error is ``repromoteErrorDelay`` (``Diffusion/Policies.hs:82-83``); a running app
    (absent) adds nothing; the mux's own outcome is no app.
    """
    assert node_to_node_return_policy({}) is None
    assert node_to_node_return_policy({MUX: MiniProtocolOutcome()}) is None
    assert REPROMOTE_ERROR_DELAY == 10.0
    assert (
        node_to_node_return_policy({"BlockFetchClient": MiniProtocolOutcome(error=OSError())})
        == 10.0
    )
    outs = {
        "ChainSyncClient": MiniProtocolOutcome(RolledBackPastIntersection(ORIGIN, _TIP, _TIP)),
        "BlockFetchClient": MiniProtocolOutcome(error=AsyncCancelled()),
    }
    assert node_to_node_return_policy(outs) == 180.0


@pytest.mark.parametrize(("result", "delay"), _RETURN_DELAYS)
def test_a_warm_connection_is_repromoted_after_the_return_policy_delay(
    running: Any, result: Any, delay: float
) -> None:
    """Hot apps returned: ``PeerWarm``, the policy's delay armed for the outcomes so far, then
    ``activatePeerConnection`` (PSA:952-979) by the runner itself: the hot apps run again
    and the status is ``PeerHot``. That is the governor's re-promotion of a warm local
    root, by its ``connections`` monitor (``Governor/Monitor.hs:114-190``). The delay here
    is Haskell's, scaled by 1/1000.
    """
    runs: list[float] = []
    seen: list[dict[str, Any]] = []

    def cs(ctx: Any) -> Any:
        runs.append(time.monotonic())
        if len(runs) == 1:
            return result
        _until(ctx, ControlMessage.TERMINATE)
        return None

    def policy(outs: dict[str, Any]) -> float | None:
        seen.append(outs)
        d = node_to_node_return_policy(outs)
        return None if d is None else d / 1000

    apps = FakeApps(
        cs=cs,
        bf=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
        ka=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
    )
    conn = InitiatorConnection(apps, None, CONN, FakeMux(), return_policy=policy)  # type: ignore[arg-type]
    assert conn.peer_status is PeerStatus.COLD
    r = running(conn)
    wait_until(lambda: len(runs) == 2, 5, "chain-sync runs again")
    assert len(seen) == 1
    assert set(seen[0]) == {"ChainSyncClient", "BlockFetchClient", "TxSubmissionClient"}
    assert node_to_node_return_policy(seen[0]) == delay
    assert runs[1] - runs[0] >= delay / 1000
    wait_until(lambda: conn.peer_status is PeerStatus.HOT, 5, "PeerHot")
    assert conn.control.hot() is ControlMessage.CONTINUE
    conn.control.terminate()
    assert r.done.wait(5)
    assert conn.peer_status is PeerStatus.COLD


def test_a_warm_connection_stays_warm_without_a_policy_delay(running: Any) -> None:
    """No ``return_policy``, or one that gives ``Nothing``: no activate time, the
    connection stays ``PeerWarm`` until a start request.
    """
    for policy in (None, lambda _outs: None):
        runs: list[int] = []

        def cs(_ctx: Any) -> str:
            runs.append(1)
            return "rolled back"

        apps = FakeApps(
            cs=cs,
            bf=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
            ka=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
        )
        conn = InitiatorConnection(apps, None, CONN, FakeMux(), return_policy=policy)  # type: ignore[arg-type]
        r = running(conn)
        wait_until(lambda conn=conn: conn.peer_status is PeerStatus.WARM, 5, "PeerWarm")
        time.sleep(0.2)
        assert runs == [1] and conn.peer_status is PeerStatus.WARM
        conn.control.terminate()
        assert r.done.wait(5)


def test_a_start_request_before_the_delay_disarms_the_repromotion(running: Any) -> None:
    """A hot request re-activates a warm connection at once; the armed delay then starts
    nothing (``activatePeerConnection`` only promotes ``PeerWarm``, PSA:963-975).
    """
    runs: list[int] = []

    def cs(ctx: Any) -> Any:
        runs.append(1)
        if len(runs) == 1:
            return AskedToTerminate()
        _until(ctx, ControlMessage.TERMINATE)
        return None

    apps = FakeApps(
        cs=cs,
        bf=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
        ka=lambda ctx: _until(ctx, ControlMessage.TERMINATE),
    )
    conn = InitiatorConnection(apps, None, CONN, FakeMux(), return_policy=lambda _o: 0.3)  # type: ignore[arg-type]
    r = running(conn)
    wait_until(lambda: conn.peer_status is PeerStatus.WARM, 5, "PeerWarm")
    conn.start_protocols(ProtocolTemperature.HOT)
    wait_until(lambda: len(runs) == 2, 5, "the request re-activates")
    time.sleep(0.5)
    assert len(runs) == 2 and conn.peer_status is PeerStatus.HOT
    conn.control.terminate()
    assert r.done.wait(5)


# ---------------------------------------------------------------------------
# mkInitiatorContext and the control-message bundle
# ---------------------------------------------------------------------------


def test_mk_initiator_context_reads_its_temperatures_variable() -> None:
    """``eicControlMessage = readTVar (getControlVar tok appHandles)`` (PSA:452-470)."""
    bundle = ControlMessageBundle()
    for temp, var in (
        (ProtocolTemperature.HOT, bundle.hot),
        (ProtocolTemperature.WARM, bundle.warm),
        (ProtocolTemperature.ESTABLISHED, bundle.established),
    ):
        ctx = mk_initiator_context(temp, CONN, bundle, peer_trustable=True)
        assert ctx.eic_control_message is var
        assert ctx.eic_connection_id is CONN and ctx.eic_extra_flags is True
        assert ctx.eic_is_big_ledger_peer is False
        assert ctx.control_message() is ControlMessage.CONTINUE
    bundle.hot.write(ControlMessage.QUIESCE)
    hot = mk_initiator_context(ProtocolTemperature.HOT, CONN, bundle)
    est = mk_initiator_context(ProtocolTemperature.ESTABLISHED, CONN, bundle)
    assert hot.control_message() is ControlMessage.QUIESCE
    assert est.control_message() is ControlMessage.CONTINUE


def test_terminate_writes_the_bundle_in_one_transaction(monkeypatch: pytest.MonkeyPatch) -> None:
    """``closePeerConnection``'s three writes are one ``atomically`` (PSA:1057-1060)."""
    calls: list[int] = []
    real = cm.atomically

    def counting(fn: Any, *a: Any, **k: Any) -> Any:
        calls.append(1)
        return real(fn, *a, **k)

    monkeypatch.setattr(cm, "atomically", counting)
    bundle = ControlMessageBundle()
    bundle.terminate()
    assert len(calls) == 1
    assert all(
        v() is ControlMessage.TERMINATE for v in (bundle.hot, bundle.warm, bundle.established)
    )


async def test_control_message_var_wakes_an_asyncio_waiter_from_another_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``wait_for`` returns when another thread writes the message, with no poll (row 515):
    it sleeps on nothing and wakes once per write (keep-alive's bridge and the block-fetch
    wait both use it).
    """
    waits: list[int] = []
    real_event = asyncio.Event

    class CountingEvent(real_event):  # type: ignore[valid-type, misc]
        async def wait(self) -> Any:
            waits.append(1)
            return await super().wait()

    async def no_sleep(*_a: Any, **_k: Any) -> None:
        raise AssertionError("wait_for polled")

    monkeypatch.setattr(cm.asyncio, "Event", CountingEvent)
    monkeypatch.setattr(cm.asyncio, "sleep", no_sleep)
    var = ControlMessageVar()
    threading.Timer(0.05, lambda: var.write(ControlMessage.QUIESCE)).start()
    threading.Timer(0.15, lambda: var.write(ControlMessage.TERMINATE)).start()
    await asyncio.wait_for(var.wait_for(ControlMessage.TERMINATE), 5)
    assert waits == [1, 1]  # one wake-up per write, none on a timer
    assert var._watchers == []  # the watch ends with the wait


async def test_block_fetch_wait_is_woken_by_the_control_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``acknowledgeFetchRequest`` with no request returns ``Nothing`` once ``Terminate`` is
    written (``timeoutWithControlMessage``, ControlMessage.hs:43-55), woken by the variable:
    the fallback poll is an hour here.
    """
    from vibe.cardano.network import blockfetch_client_state as bcs

    monkeypatch.setattr(bcs, "CONTROL_MESSAGE_POLL", 3600.0)
    var = ControlMessageVar()
    vars_ = bcs.new_fetch_client_state_vars()
    threading.Timer(0.05, lambda: var.write(ControlMessage.TERMINATE)).start()
    got = await asyncio.wait_for(bcs.acknowledge_fetch_request(lambda _e: None, var, vars_), 5)
    assert got is None


# ---------------------------------------------------------------------------
# chainSyncRng: one split, the same generator for every peer
# ---------------------------------------------------------------------------


def test_chain_sync_rng_is_split_once_and_shared_by_every_peer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``(chainSyncRng, _) = splitGen rng`` once in ``mkApps`` (NTN:796); every peer's
    ``aChainSyncClient`` starts its ``timeLimitsChainSync`` draws from ``chainSyncRng``
    (NTN:835-837), so two peers draw the same sequence; another ``rng`` gives another.
    """
    draws: dict[Any, list[float]] = {}

    async def client(_cfg: Any, _dyn: Any, _ch: Any, *, rnd: random.Random, **_k: Any) -> None:
        draws[_ch] = [rnd.random() for _ in range(4)]

    @contextlib.asynccontextmanager
    async def bracket(_handles: Any, _peer: Any, **_kw: Any) -> Any:
        yield None

    monkeypatch.setattr(n2n_apps, "chain_sync_client", client)
    monkeypatch.setattr(n2n_apps, "bracket_chain_sync_client", bracket)
    monkeypatch.setattr(n2n_apps, "bracket_sync_with_fetch_client", lambda _r, _p, body: body())
    monkeypatch.setattr(n2n_apps, "default_chain_db_view", lambda _db: None)
    monkeypatch.setattr(
        n2n_apps.DynamicEnv, "from_state_view", staticmethod(lambda *_a, **_k: None)
    )
    kernel = SimpleNamespace(
        get_chain_sync_handles=None,
        get_fetch_client_registry=None,
        security_param=2,
        get_chain_db=None,
        header_checks=None,
        get_diffusion_pipelining_support=None,
        get_gsm_state=lambda _tx: GsmState.PRE_SYNCING,
    )
    apps = n2n_apps.mk_initiator_apps(
        kernel, random.Random(7), mk_codecs=lambda _v: n2n_apps.N2NCodecs()
    )  # type: ignore[arg-type]
    assert apps.chain_sync_seed == random.Random(7).getrandbits(64)
    bundle = ControlMessageBundle()
    for peer in ("peer 1", "peer 2"):
        apps.a_chain_sync_client(
            None, mk_initiator_context(ProtocolTemperature.HOT, peer, bundle), peer
        )
    assert draws["peer 1"] == draws["peer 2"]
    other = n2n_apps.mk_initiator_apps(
        kernel, random.Random(8), mk_codecs=lambda _v: n2n_apps.N2NCodecs()
    )  # type: ignore[arg-type]
    other.a_chain_sync_client(
        None, mk_initiator_context(ProtocolTemperature.HOT, "x", bundle), "peer 3"
    )
    assert draws["peer 3"] != draws["peer 1"]


def test_chain_sync_client_runs_under_chain_sync_timeouts_of_the_peer_trustable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``aChainSyncClient`` runs the driver with ``chainSyncTimeouts peerTrustable`` (NTN:840):
    the ``mkApps`` argument (NTN:785-787) applied to the context's ``eicExtraFlags``. Without
    one, ``mk_initiator_apps`` uses the node's ``timeLimitsChainSync llrnChainSyncIdleTimeout``
    (``Node.hs:700``) with the default 3373 s: no ``StMustReply`` limit for a trustable peer.
    """
    got: dict[Any, Any] = {}

    async def client(_cfg: Any, _dyn: Any, ch: Any, *, time_limits: Any, **_k: Any) -> None:
        got[ch] = time_limits

    @contextlib.asynccontextmanager
    async def bracket(_handles: Any, _peer: Any, **_kw: Any) -> Any:
        yield None

    monkeypatch.setattr(n2n_apps, "chain_sync_client", client)
    monkeypatch.setattr(n2n_apps, "bracket_chain_sync_client", bracket)
    monkeypatch.setattr(n2n_apps, "bracket_sync_with_fetch_client", lambda _r, _p, body: body())
    monkeypatch.setattr(n2n_apps, "default_chain_db_view", lambda _db: None)
    monkeypatch.setattr(
        n2n_apps.DynamicEnv, "from_state_view", staticmethod(lambda *_a, **_k: None)
    )
    kernel = SimpleNamespace(
        get_chain_sync_handles=None,
        get_fetch_client_registry=None,
        security_param=2,
        get_chain_db=None,
        header_checks=None,
        get_diffusion_pipelining_support=None,
        get_gsm_state=lambda _tx: GsmState.PRE_SYNCING,
    )
    asked: list[bool] = []

    def timeouts(peer_trustable: bool) -> Any:
        asked.append(peer_trustable)
        return ("limits", peer_trustable)

    apps = n2n_apps.mk_initiator_apps(
        kernel, mk_codecs=lambda _v: n2n_apps.N2NCodecs(), chain_sync_timeouts=timeouts
    )  # type: ignore[arg-type]
    bundle = ControlMessageBundle()
    for peer, trustable in (("trusted", True), ("untrusted", False)):
        ctx = mk_initiator_context(ProtocolTemperature.HOT, peer, bundle, peer_trustable=trustable)
        apps.a_chain_sync_client(None, ctx, peer)
    assert asked == [True, False]
    assert got == {"trusted": ("limits", True), "untrusted": ("limits", False)}

    default = n2n_apps.mk_initiator_apps(kernel)  # type: ignore[arg-type]
    rnd = random.Random(1)
    trusted, untrusted = default.chain_sync_timeouts(True), default.chain_sync_timeouts(False)
    idle = ChainSyncStateToken.StIdle
    must_reply = ChainSyncStateToken.StNextMustReply
    assert trusted.time_limit_for_state_with_rnd(idle, rnd)[0] == 3373
    assert trusted.time_limit_for_state_with_rnd(must_reply, rnd)[0] is None
    assert 601 <= untrusted.time_limit_for_state_with_rnd(must_reply, rnd)[0] <= 911


# ---------------------------------------------------------------------------
# The strict Shelley-era header decoders through the initiator codecs (row 514)
# ---------------------------------------------------------------------------

needs_goldens = pytest.mark.skipif(
    not (N2N_GOLDEN / "Header_Conway").exists(), reason="vendor/ouroboros-consensus goldens absent"
)

_ERAS = [
    ("Header_Shelley", 1),
    ("Header_Allegra", 2),
    ("Header_Mary", 3),
    ("Header_Alonzo", 4),
    ("Header_Babbage", 5),
    ("Header_Conway", 6),
]


@pytest.fixture
def fresh_header_decoders(monkeypatch: pytest.MonkeyPatch) -> None:
    from vibe.cardano.serialization import cardano_block as cb

    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))


@needs_goldens
@pytest.mark.parametrize(("name", "era"), _ERAS)
def test_initiator_codecs_read_the_shelley_era_header_goldens(
    fresh_header_decoders: None, name: str, era: int
) -> None:
    """``_cardano_codecs``' ``read_header`` decodes Haskell's golden ``Header`` of every
    Shelley-based era (``decodeNodeToNode``, NTN:434-544; ``unwrapCBORinCBOR
    decodeShelleyHeader``, ``Shelley/Ledger/Block.hs:347-357``): the ``NS`` index, the header's
    hash over its original bytes, its slot and block number.
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.network.chainsync_client import ChainSyncClientCodec
    from vibe.cardano.serialization import cardano_block as cb

    golden = (N2N_GOLDEN / name).read_bytes()
    codec = ChainSyncClientCodec(n2n_apps._cardano_codecs(None).read_header)
    hdr = decode_full(0, "Header", codec._read_header, golden)
    assert hdr.era_index == era
    ser = decode_full(0, "SerialisedHeader", cb.decode_serialised_header, golden)
    raw = hdr.header.shelley_header_raw
    assert raw.memo.original_bytes == ser.raw
    f = hdr.get_header_fields()
    assert f.hash == hashlib.blake2b(ser.raw, digest_size=32).digest()
    assert (f.slot, f.block_no) == (raw.body.slot_no, raw.body.block_no)


@needs_goldens
def test_registered_decoders_are_strict_and_idempotent(fresh_header_decoders: None) -> None:
    """A second registration keeps the decoders; a truncated or extended header fails."""
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.ledger.eras.block import register_header_decoders
    from vibe.cardano.serialization import cardano_block as cb

    register_header_decoders()
    before = dict(cb._HEADER_DECODERS)
    register_header_decoders()
    n2n_apps._cardano_codecs(None)
    assert cb._HEADER_DECODERS == before
    assert all(before[i] is not cb._DEFAULT_HEADER_DECODERS[i] for i in range(1, 7))
    assert before[0] is cb._DEFAULT_HEADER_DECODERS[0]  # Byron's is register_byron_codecs'
    golden = (N2N_GOLDEN / "Header_Conway").read_bytes()
    assert decode_full(0, "Header", cb.decode_n2n_header_strict, golden)[0].era_index == 6
    # [6, 24(bytes .size 849)]: change the tag-24 payload, keeping the outer framing valid,
    # so the failure is the registered inner decoder's (the defaults raise NotImplementedError)
    head = bytes.fromhex("8206d81859")
    assert golden[:5] == head and int.from_bytes(golden[5:7], "big") == len(golden) - 7 == 849
    inner = golden[7:]
    junk = head + (len(inner) + 1).to_bytes(2, "big") + inner + b"\x00"
    with pytest.raises(DecoderErrorDeserialiseFailure, match="trailing bytes in CBOR-in-CBOR"):
        decode_full(0, "Header", cb.decode_n2n_header_strict, junk)
    short = head + (len(inner) - 1).to_bytes(2, "big") + inner[:-1]
    with pytest.raises(DecoderErrorDeserialiseFailure):
        decode_full(0, "Header", cb.decode_n2n_header_strict, short)


def test_concurrent_codecs_register_once(fresh_header_decoders: None) -> None:
    """The runner forks chain-sync and block fetch at once and each builds its codecs: the
    check-then-register of ``register_header_decoders`` must not race (two registrations of
    one era raise ``ValueError``). Haskell's codecs are pure values with nothing to race on.
    """
    import sys

    from vibe.cardano.serialization import cardano_block as cb

    errors: list[BaseException] = []
    barrier = threading.Barrier(4)

    def build() -> None:
        barrier.wait()
        try:
            n2n_apps._cardano_codecs(None)
        except BaseException as exc:  # noqa: BLE001 - every failure is the test's
            errors.append(exc)

    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=build) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
    finally:
        sys.setswitchinterval(old)
    assert errors == []
    assert all(cb._HEADER_DECODERS[i] is not cb._DEFAULT_HEADER_DECODERS[i] for i in range(1, 7))


def test_start_block_fetch_logic_defaults_to_the_connection_id_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The kernel's decision loop hashes its peers with Haskell's ``Hashable (ConnectionId
    SockAddr)`` by default (``comparePeerGSV``'s ``hashWithSalt salt peer``), not the ``Int``
    instance, which cannot hash a ``ConnectionId`` (row 507).
    """
    from vibe.cardano.network.connection_id import peer_hash_with_salt
    from vibe.cardano.node import kernel_fetch as kf

    seen: dict[str, Any] = {}
    monkeypatch.setattr(kf, "block_fetch_logic", lambda *_a, **k: seen.update(k))

    class Reg:
        def fork_linked_thread(self, _name: str, body: Any) -> None:
            body()

    kernel = SimpleNamespace(
        block_fetch_interface=None, get_fetch_client_registry=None, get_keep_alive_registry=None
    )
    kf.start_block_fetch_logic(Reg(), kernel)  # type: ignore[arg-type]
    assert seen["peer_hash"] is peer_hash_with_salt
    other = ConnectionId(CONN.local_address, SockAddrInet(3002, bytes([192, 0, 2, 2])))
    assert seen["peer_hash"](7, CONN) != seen["peer_hash"](7, other)


# ---------------------------------------------------------------------------
# Q5: the candidates' largest head block number
# ---------------------------------------------------------------------------


class _Hdr:
    def __init__(self, slot: int, block_no: int) -> None:
        self._f = SimpleNamespace(slot=slot, block_no=block_no, hash=bytes([block_no]) * 32)

    def get_header_fields(self) -> Any:
        return self._f

    def header_point(self) -> Any:
        return SimpleNamespace(slot=self._f.slot, hash=self._f.hash)


def _handle(frag: AnchoredFragment[Any], *, idling: bool = False) -> ChainSyncClientHandle:
    return ChainSyncClientHandle(
        csch_gdd_kill=lambda: None,
        csch_on_gsm_state_changed=lambda *_a: None,
        csch_state=TVar(ChainSyncState(cs_candidate=frag, cs_idling=idling, cs_latest_slot=None)),
        csch_jumping=TVar(None),
        csch_jump_info=TVar(None),
    )


def test_max_candidate_head_block_no() -> None:
    """``headBlockNo`` of each ``csCandidate``, the largest; ``Origin`` with no candidate past
    genesis; not monotonic: a peer's handle leaving lowers it. ``CandidatePeerTip`` reads it
    once a peer idles (M7.7.12c, D6; here peer "g" has sent all it has).
    """
    handles = new_chain_sync_client_handle_collection()
    read = lambda: atomically(lambda tx: max_candidate_head_block_no(handles, tx))  # noqa: E731
    tip = CandidatePeerTip(handles)
    assert read() is ORIGIN and tip.value == 0
    atomically(
        lambda tx: handles.cschc_add_handle(
            tx, "g", _handle(AnchoredFragment.empty(ANCHOR_GENESIS), idling=True)
        )
    )
    assert read() is ORIGIN and tip.value == 0
    anchored = AnchoredFragment.empty(Anchor(50, b"\x05" * 32, 5))
    atomically(lambda tx: handles.cschc_add_handle(tx, "a", _handle(anchored)))
    assert read() == 5  # an empty candidate's head is its anchor (AnchoredFragment.hs:342-343)
    longer = AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, [_Hdr(10, 1), _Hdr(20, 9)])
    atomically(lambda tx: handles.cschc_add_handle(tx, "b", _handle(longer)))
    assert read() == 9 and tip.value == 9
    atomically(lambda tx: handles.cschc_remove_handle(tx, "b"))
    assert read() == 5 and tip.value == 5
