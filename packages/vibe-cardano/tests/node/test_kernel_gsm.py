"""M7.3.19c: the Genesis State Machine wired into the node kernel, Praos mode.

Haskell: ``Ouroboros.Consensus.NodeKernel`` (NK) and ``Ouroboros.Consensus.Node``
(NODE) at ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/``.
The GSM library itself is tested in ``test_gsm_state_machine.py`` and against
the frozen Haskell runs in ``tests/conformance/genesis/test_gsm_vectors.py``;
these tests check the wiring: the arguments ``runWith`` builds (NODE:565-574,
:982-989), the kernel's initial state (NK:488-496), and the rest of the
kernel's ``GsmView`` and thread (NK:275-334) in the later sections.

The database is the frozen 11.2.4 devnet chain (ImmutableDB to slot 1812),
opened by the node's own ``_open_node`` (``forge_harness.with_devnet_chain_db``).
The wall clock is a :class:`~vibe.core.sim_clock.SimClock`'s, set relative to
the onset of the tip slot, so the age limit is exact.
"""

from __future__ import annotations

import dataclasses
import random
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.network.block import point_slot
from vibe.cardano.node import run as node_run
from vibe.cardano.node.gsm import (
    DEFAULT_MAX_CAUGHT_UP_AGE,
    MARKER_FILE,
    After,
    GsmState,
    has_been_caught_up,
    new_has_been_caught_up,
)
from vibe.cardano.node.kernel_gsm import (
    cardano_ledger_tip_slot,
    init_gsm_state,
    node_gsm_kernel_args,
)
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.ledger_db.ext_ledger import ext_get_tip
from vibe.core import stm
from vibe.core.sim_clock import SimClock

from .forge_harness import DEVNET_TIP_SLOT, with_devnet_chain_db

_NS = 10**9


def _start_ns(start: Any) -> int:
    """The system start as wall-clock nanoseconds since the Unix epoch, exactly."""
    from datetime import UTC, datetime

    delta = start.utc - datetime(1970, 1, 1, tzinfo=UTC)
    return (delta.days * 86_400 + delta.seconds) * _NS + delta.microseconds * 1000


class _Node:
    """The GSM arguments over the devnet ChainDB, at a chosen wall-clock time."""

    def __init__(self, cfg: Any, chain_db: Any) -> None:
        self.cfg, self.chain_db = cfg, chain_db
        self.top = cfg.protocol_info.pinfo_config
        self.start = node_run._system_start(cfg, self.top)
        self.gsm_fs = io_has_fs(MountPoint(str(Path(cfg.db_path) / "gsm")))
        # The tip slot's onset: at the system start, the duration is onset + 20 min.
        probe = self.args(_start_ns(self.start))
        tip = cardano_ledger_tip_slot(chain_db.get_current_ledger().ledger_state)
        d = probe.gsm_duration_until_too_old.get_duration_until_too_old(tip)  # type: ignore[union-attr]
        assert isinstance(d, After)
        self.onset = d.seconds - DEFAULT_MAX_CAUGHT_UP_AGE

    def args(self, wall_ns: int, hbc: Any = None) -> Any:
        return node_gsm_kernel_args(
            self.chain_db,
            self.gsm_fs,
            self.top.ledger,
            self.start,
            anti_thundering_herd=random.Random(0),
            has_been_caught_up=new_has_been_caught_up() if hbc is None else hbc,
            clock=SimClock(start_wall_ns=wall_ns),
        )

    def at_age(self, age: Fraction) -> int:
        """Wall-clock nanoseconds when the tip slot's onset is ``age`` seconds old."""
        return _start_ns(self.start) + int((self.onset + age) * _NS)

    def init(self, age: Fraction) -> tuple[GsmState, Any]:
        hbc = new_has_been_caught_up()
        var = init_gsm_state(
            self.args(self.at_age(age), hbc),
            lambda: self.chain_db.get_current_ledger().ledger_state,
            cardano_ledger_tip_slot,
        )
        return stm.atomically(lambda tx: tx.read(var)), hbc

    def marker(self) -> bool:
        return bool(self.gsm_fs.does_file_exist(MARKER_FILE))

    def touch(self) -> None:
        self.args(self.at_age(Fraction(0))).gsm_marker_file_view.touch_marker_file()


# ---------------------------------------------------------------------------
# 1. The arguments and the initial state (NODE:565-574, :982-989; NK:488-496)
# ---------------------------------------------------------------------------


@pytest.mark.golden
def test_the_node_gsm_arguments_follow_run_with(tmp_path: Path) -> None:
    """``runWith``'s ``GsmNodeKernelArgs`` (NODE:565-574, :982-989).

    ``gsmMinCaughtUpDuration = maxCaughtUpAge`` and ``llrnMaxCaughtUpAge`` are
    both 20 min (NODE:987, :1142); the age limit reads the ChainDB's current
    ledger, whose tip is the devnet tip 1812 (``getTipSlot``, Basics.hs:69-70),
    and counts 20 min from that slot's onset; the marker is ``CaughtUpMarker``
    on the ``gsm`` file system (GSM:555-556, NODE:572-574).
    """

    def body(cfg: Any, chain_db: Any) -> None:
        node = _Node(cfg, chain_db)
        lst = chain_db.get_current_ledger().ledger_state
        assert cardano_ledger_tip_slot(lst) == DEVNET_TIP_SLOT
        assert point_slot(ext_get_tip(chain_db.get_current_ledger())) == DEVNET_TIP_SLOT
        args = node.args(node.at_age(Fraction(200)))
        assert args.gsm_min_caught_up_duration == Fraction(1200)
        d = args.gsm_duration_until_too_old.get_duration_until_too_old(DEVNET_TIP_SLOT)
        assert d == After(Fraction(1000))
        assert not node.marker()
        args.gsm_marker_file_view.touch_marker_file()
        assert (Path(cfg.db_path) / "gsm" / "CaughtUpMarker").is_file()

    with_devnet_chain_db(tmp_path, body)


@pytest.mark.golden
def test_the_initial_state_without_a_marker_is_pre_syncing(tmp_path: Path) -> None:
    """No ``CaughtUpMarker``: ``PreSyncing``, recorded as not caught up (GSM:195-197, NK:495)."""

    def body(cfg: Any, chain_db: Any) -> None:
        node = _Node(cfg, chain_db)
        state, hbc = node.init(Fraction(60))
        assert state is GsmState.PRE_SYNCING
        assert stm.atomically(lambda tx: has_been_caught_up(tx, hbc)) is False
        assert not node.marker()

    with_devnet_chain_db(tmp_path, body)


@pytest.mark.golden
def test_the_initial_state_with_a_young_marker_is_caught_up(tmp_path: Path) -> None:
    """A marker, the tip younger than 20 min: ``CaughtUp``, recorded; the marker stays (GSM:198-204)."""

    def body(cfg: Any, chain_db: Any) -> None:
        node = _Node(cfg, chain_db)
        node.touch()
        state, hbc = node.init(Fraction(1199))
        assert state is GsmState.CAUGHT_UP
        assert stm.atomically(lambda tx: has_been_caught_up(tx, hbc)) is True
        assert node.marker()

    with_devnet_chain_db(tmp_path, body)


@pytest.mark.golden
def test_a_stale_marker_is_removed_and_the_state_is_pre_syncing(tmp_path: Path) -> None:
    """A marker, the tip 20 min old: ``Already``, so the marker is removed, then ``PreSyncing``.

    ``toDur`` gives ``Already`` when the limit is not after now (GSM:486-491),
    so exactly 20 min is too old; ``initializationGsmState`` then removes the
    marker (GSM:204-207) and the kernel records ``PreSyncing`` (NK:495).
    """

    def body(cfg: Any, chain_db: Any) -> None:
        node = _Node(cfg, chain_db)
        node.touch()
        state, hbc = node.init(DEFAULT_MAX_CAUGHT_UP_AGE)
        assert state is GsmState.PRE_SYNCING
        assert stm.atomically(lambda tx: has_been_caught_up(tx, hbc)) is False
        assert not node.marker()

    with_devnet_chain_db(tmp_path, body)


@pytest.mark.golden
def test_the_cardano_kernel_holds_the_initial_gsm_state(tmp_path: Path) -> None:
    """``init_cardano_block_fetch_kernel`` creates ``varGsmState`` first (NK:488-496) and
    ``getGsmState`` reads it (NK:401); without GSM arguments (test kernels) it is ``PreSyncing``.
    """
    from vibe.cardano.consensus.blockchain_time import SystemStart
    from vibe.cardano.node.kernel_fetch import init_cardano_block_fetch_kernel

    def body(cfg: Any, chain_db: Any) -> None:
        node = _Node(cfg, chain_db)
        node.touch()
        hbc = new_has_been_caught_up()
        tlc = cfg.protocol_info.pinfo_config

        def kernel(gsm_args: Any) -> Any:
            return init_cardano_block_fetch_kernel(
                chain_db,
                tlc,
                system_start=SystemStart(cfg.system_start),
                system_time=None,
                get_current_slot=lambda _tx: None,
                gsm_args=gsm_args,
            )

        k = kernel(node.args(node.at_age(Fraction(10)), hbc))
        assert stm.atomically(k.get_gsm_state) is GsmState.CAUGHT_UP
        assert stm.atomically(lambda tx: has_been_caught_up(tx, hbc)) is True
        assert stm.atomically(kernel(None).get_gsm_state) is GsmState.PRE_SYNCING

    with_devnet_chain_db(tmp_path, body)


# ---------------------------------------------------------------------------
# 2. The kernel's GsmView, writeGsmState and the NodeKernel.GSM thread (NK:275-334)
# ---------------------------------------------------------------------------


def _handle(
    seen: list[tuple[str, Any, int]], name: str, fail: bool = False, state: Any = None
) -> Any:
    """A chain-sync handle whose ``cschOnGsmStateChanged`` records ``(name, state, time)``."""
    from vibe.cardano.network.chainsync_client_state import (
        ChainSyncClientHandle,
        initial_chain_sync_state,
    )

    def on_gsm(_tx: stm.Transaction, gsm: Any, time: int) -> None:
        seen.append((name, gsm, time))
        if fail:
            raise RuntimeError(f"{name} refuses")

    return ChainSyncClientHandle(
        csch_gdd_kill=lambda: None,
        csch_on_gsm_state_changed=on_gsm,
        csch_state=stm.TVar(initial_chain_sync_state() if state is None else state),
        csch_jumping=stm.TVar(None),
        csch_jump_info=stm.TVar(None),
    )


def test_write_gsm_state_is_one_transaction_every_handle_sees_the_same_state_and_time() -> None:
    """``writeGsmState`` (NK:318-323) is one ``atomicallyWithMonotonicTime``.

    The monotonic time is read once; the ``varGsmState`` write, ``recordGsmState``
    and every handle's ``cschOnGsmStateChanged gsmState time`` are one
    transaction: every handle gets the same state and time, and when one of
    them fails nothing of the transaction is committed.
    """
    from vibe.cardano.network.chainsync_client_state import (
        new_chain_sync_client_handle_collection,
    )
    from vibe.cardano.node.kernel_gsm import mk_write_gsm_state

    sim = SimClock()
    sim._now_ns = 7 * _NS  # noqa: SLF001 -- a fixed monotonic time for the read
    seen: list[tuple[str, Any, int]] = []
    handles = new_chain_sync_client_handle_collection()
    for name in ("a", "b", "c"):
        h = _handle(seen, name)
        stm.atomically(lambda tx, n=name, h=h: handles.cschc_add_handle(tx, n, h))
    var, hbc = stm.TVar(GsmState.PRE_SYNCING), new_has_been_caught_up()
    write = mk_write_gsm_state(var, hbc, handles, sim)
    write(GsmState.CAUGHT_UP)
    assert stm.atomically(lambda tx: tx.read(var)) is GsmState.CAUGHT_UP
    assert stm.atomically(lambda tx: has_been_caught_up(tx, hbc)) is True
    assert seen == [(n, GsmState.CAUGHT_UP, 7 * _NS) for n in ("a", "b", "c")]

    seen.clear()
    bad = _handle(seen, "d", fail=True)
    stm.atomically(lambda tx: handles.cschc_add_handle(tx, "d", bad))
    with pytest.raises(RuntimeError, match="d refuses"):
        write(GsmState.PRE_SYNCING)
    assert stm.atomically(lambda tx: tx.read(var)) is GsmState.CAUGHT_UP  # rolled back
    assert [n for n, _s, _t in seen] == ["a", "b", "c", "d"]


def test_selection_tip_and_its_machine_fields() -> None:
    """The tracer's selection: ``castTip . either AF.anchorToTip tipFromHeader . AF.head . fst``
    (NK:279-282), rendered as ``LogFormatting (Tip blk)`` renders it (Tracing/Consensus.hs:2336-2350).
    """
    from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, Anchor, AnchoredFragment
    from vibe.cardano.network.block import TIP_GENESIS, Point, Tip
    from vibe.cardano.node.gsm import tip_for_machine
    from vibe.cardano.node.kernel_gsm import selection_tip

    assert selection_tip((AnchoredFragment.empty(ANCHOR_GENESIS), None)) == TIP_GENESIS
    anchor = Anchor(slot=5, hash=b"\x0a" * 32, block_no=2)
    assert selection_tip((AnchoredFragment.empty(anchor), None)) == Tip(Point(5, b"\x0a" * 32), 2)
    assert tip_for_machine(TIP_GENESIS) == {"kind": "TipGenesis"}
    assert tip_for_machine(Tip(Point(5, b"\xab" * 32), 2)) == {
        "kind": "Tip",
        "tipSlotNo": 5,
        "tipHash": "ab" * 32,
        "tipBlockNo": 2,
    }


def test_the_gsm_tracer_logs_the_namespace_and_the_machine_fields(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``Consensus.GSM.<event>`` and the ``forMachine`` object (Tracing/Consensus.hs:2097-2132);
    ``Notice`` events at INFO, ``LeaveCaughtUp`` (``Warning``) at WARNING (:2159-2167).
    """
    import json
    import logging

    from vibe.cardano.network.block import Point, Tip
    from vibe.cardano.node.gsm import (
        ALREADY,
        GsmEventEnterCaughtUp,
        GsmEventLeaveCaughtUp,
    )
    from vibe.cardano.node.kernel_gsm import GSM_LOGGER, gsm_tracer

    caplog.set_level(logging.INFO, logger=GSM_LOGGER)
    tip = Tip(Point(9, b"\x01" * 32), 3)
    gsm_tracer(GsmEventEnterCaughtUp(2, tip))
    gsm_tracer(GsmEventLeaveCaughtUp(tip, ALREADY))
    (enter, leave) = [r for r in caplog.records if r.name == GSM_LOGGER]
    name, body = enter.getMessage().split(" ", 1)
    assert (name, enter.levelno) == ("Consensus.GSM.EnterCaughtUp", logging.INFO)
    assert json.loads(body) == {
        "kind": "GsmEventEnterCaughtUp",
        "peerNumber": 2,
        "currentSelection": {
            "kind": "Tip",
            "tipSlotNo": 9,
            "tipHash": "01" * 32,
            "tipBlockNo": 3,
        },
    }
    name, body = leave.getMessage().split(" ", 1)
    assert (name, leave.levelno) == ("Consensus.GSM.LeaveCaughtUp", logging.WARNING)
    assert json.loads(body)["age"] == "Already"


class _FakeChainDb:
    """``chain_lock``, ``get_current_chain_with_time`` and ``get_current_ledger``, recording the lock."""

    def __init__(self, headers: Any, ledger: Any) -> None:
        import threading

        self.lock = threading.RLock()
        self.held = False
        self.headers = stm.TVar(headers)
        self.ledger = ledger
        self.reads: list[tuple[str, bool]] = []

    def chain_lock(self) -> Any:
        import contextlib

        @contextlib.contextmanager
        def held() -> Any:
            with self.lock:
                self.held = True
                try:
                    yield
                finally:
                    self.held = False

        return held()

    def get_current_chain_with_time(self, tx: stm.Transaction) -> Any:
        self.reads.append(("headers", self.held))
        return tx.read(self.headers)

    def get_current_ledger(self) -> Any:
        from types import SimpleNamespace

        self.reads.append(("ledger", self.held))
        return SimpleNamespace(ledger_state=self.ledger)


def test_the_current_selection_is_read_under_the_chain_lock() -> None:
    """``getCurrentSelection`` (NK:310-313) reads the headers and the ledger in one ``STM``
    transaction; here both are read under the ``cdbChain`` lock, which ``switchTo`` holds
    across its LedgerDB publish and its ``cdbChain`` write, and the headers through the
    transaction, so that a selection change wakes a waiting GSM.
    """
    from vibe.cardano.node.kernel_gsm import chain_db_current_selection

    db = _FakeChainDb("headers-0", "ledger-0")
    get = chain_db_current_selection(db)
    assert stm.atomically(get) == ("headers-0", "ledger-0")
    assert db.reads == [("headers", True), ("ledger", True)]


@pytest.mark.golden
def test_the_selection_of_the_devnet_chain_db_is_one_selection(tmp_path: Path) -> None:
    """Over the node's ChainDB: the headers' head is the ledger's tip (NK:310-313)."""
    from vibe.cardano.node.kernel_gsm import chain_db_current_selection

    def body(_cfg: Any, chain_db: Any) -> None:
        headers, lst = stm.atomically(chain_db_current_selection(chain_db))
        from vibe.cardano.storage.ledger_db.ext_ledger import hard_fork_get_tip

        assert headers.head_point() == hard_fork_get_tip(lst)
        assert cardano_ledger_tip_slot(lst) == DEVNET_TIP_SLOT

    with_devnet_chain_db(tmp_path, body)


def _wait(cond: Any, timeout: float = 10.0) -> None:
    import time

    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.005)


class _Gsm:
    """The kernel's ``GsmView`` over fakes, its ``NodeKernel.GSM`` thread on a real registry.

    The selection is an empty fragment at genesis; ``prefer_candidate`` says
    whether a candidate is better; the age limit is ``After 1000`` unless
    ``too_old``; the marker is on ``tmp_path``. The HAA variable starts
    ``UntrustedState`` (NK:275).
    """

    def __init__(self, tmp_path: Path, sim: SimClock, *, marker: bool = False) -> None:
        from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
        from vibe.cardano.network.block import ORIGIN
        from vibe.cardano.network.chainsync_client_state import (
            new_chain_sync_client_handle_collection,
        )
        from vibe.cardano.network.peer_selection.governor.outbound_state import (
            OutboundConnectionsState,
        )
        from vibe.cardano.node.gsm import (
            GsmNodeKernelArgs,
            WrapDurationUntilTooOld,
            real_marker_file_view,
        )
        from vibe.cardano.node.kernel_gsm import node_gsm_view

        self.sim = sim
        self.fs = io_has_fs(MountPoint(str(tmp_path / "gsm")))
        self.marker_view = real_marker_file_view(None, self.fs)
        if marker:
            self.marker_view.touch_marker_file()
        self.hbc = new_has_been_caught_up()
        self.args = GsmNodeKernelArgs(
            gsm_anti_thundering_herd=random.Random(1),
            gsm_duration_until_too_old=WrapDurationUntilTooOld(lambda _s: After(Fraction(1000))),
            gsm_marker_file_view=self.marker_view,
            gsm_min_caught_up_duration=DEFAULT_MAX_CAUGHT_UP_AGE,
            gsm_has_been_caught_up=self.hbc,
        )
        self.var_state = stm.TVar(GsmState.CAUGHT_UP if marker else GsmState.PRE_SYNCING)
        self.var_ocs = stm.TVar(OutboundConnectionsState.UNTRUSTED_STATE)
        self.trusted = OutboundConnectionsState.TRUSTED_STATE_WITH_EXTERNAL_PEERS
        self.handles = new_chain_sync_client_handle_collection()
        self.selection = stm.TVar((AnchoredFragment.empty(ANCHOR_GENESIS), None))
        self.events: list[Any] = []
        self.view = node_gsm_view(
            self.args,
            var_gsm_state=self.var_state,
            var_outbound_connections_state=self.var_ocs,
            handles=self.handles,
            get_current_selection=lambda tx: tx.read(self.selection),
            prefer_candidate=lambda _ours, _theirs: False,
            get_tip_slot=lambda _lst: ORIGIN,
            clock=sim,
        )

    def fork(self, registry: Any) -> Any:
        import threading

        from vibe.cardano.node.kernel_gsm import fork_gsm

        ended = threading.Event()
        t = fork_gsm(
            registry, self.view, self.var_state, tracer=self.events.append, clock=self.sim
        )
        t.add_done_callback(ended.set)
        return ended

    def state(self) -> GsmState:
        return stm.atomically(lambda tx: tx.read(self.var_state))  # type: ignore[no-any-return]

    def names(self) -> list[str]:
        return [type(e).__name__.removeprefix("GsmEvent") for e in self.events]


def test_closing_the_registry_interrupts_the_gsm_in_its_20_minute_stay(tmp_path: Path) -> None:
    """``minCaughtUpDuration``'s ``threadDelay`` (GSM:310-313) is interruptible, as GHC's is.

    The HAA holds and one idle peer's candidate is not better, so the GSM goes
    ``PreSyncing`` -> ``Syncing`` -> ``CaughtUp`` (writing ``CaughtUp``, then
    touching the marker, GSM:305-309) and sleeps its 20 min on the
    deterministic clock, which never moves here. Closing the registry (the
    node's shutdown) cancels the ``NodeKernel.GSM`` thread there, well within
    the registry's cancel grace (``THREAD_CANCEL_GRACE_S``).
    """
    import time

    from vibe.cardano.network.chainsync_client_state import initial_chain_sync_state
    from vibe.core.resource_registry import THREAD_CANCEL_GRACE_S, with_registry

    with SimClock() as sim:
        g = _Gsm(tmp_path, sim)
        idle = dataclasses.replace(initial_chain_sync_state(), cs_idling=True)
        h = _handle([], "peer", state=idle)
        stm.atomically(lambda tx: g.handles.cschc_add_handle(tx, "peer", h))
        stm.atomically(lambda tx: tx.write(g.var_ocs, g.trusted))
        with with_registry() as reg:
            ended = g.fork(reg)
            _wait(lambda: g.state() is GsmState.CAUGHT_UP and g.marker_view.has_marker_file())
            _wait(lambda: sim.next_timer_ns() == 1200 * _NS)  # the 20 min stay is armed
            assert g.names() == ["InitializedInPreSyncing", "PreSyncingToSyncing", "EnterCaughtUp"]
            assert not ended.is_set()
            t0 = time.monotonic()
        assert ended.wait(THREAD_CANCEL_GRACE_S)
        assert time.monotonic() - t0 < THREAD_CANCEL_GRACE_S
        assert stm.atomically(lambda tx: has_been_caught_up(tx, g.hbc)) is True


def test_without_an_haa_writer_the_gsm_stays_in_pre_syncing(tmp_path: Path) -> None:
    """While ``varOutboundConnectionsState`` stays ``UntrustedState`` (NK:275; an Unrestricted
    node without bootstrap peers, for good), ``isHaaSatisfied`` is false (NK:324-330) and
    ``enterPreSyncing`` waits (GSM:281-288): only ``GsmEventInitializedInPreSyncing`` is
    traced, however long the node runs. Once the variable says ``TrustedStateWithExternalPeers``
    (the governor's write, M7.7.17b) the GSM moves on to ``Syncing``.
    """
    from vibe.core.resource_registry import with_registry

    with SimClock() as sim:
        g = _Gsm(tmp_path, sim)
        with with_registry() as reg:
            g.fork(reg)
            _wait(lambda: g.names() == ["InitializedInPreSyncing"])
            sim.advance(10 * 3600)
            import time

            time.sleep(0.05)
            assert g.state() is GsmState.PRE_SYNCING
            assert g.names() == ["InitializedInPreSyncing"]
            stm.atomically(lambda tx: tx.write(g.var_ocs, g.trusted))
            _wait(lambda: g.state() is GsmState.SYNCING)
            assert g.names() == ["InitializedInPreSyncing", "PreSyncingToSyncing"]


def test_a_missing_marker_removed_on_leaving_caught_up_fails_the_gsm_thread(
    tmp_path: Path,
) -> None:
    """``removeMarkerFile`` of a missing marker throws (GSM:517-519), and the GSM thread is linked:
    the failure reaches the registry's owner, as it ends a Haskell node (NK:332).
    """
    from vibe.core.resource_registry import ExceptionInLinkedThread, with_registry

    with SimClock() as sim:
        g = _Gsm(tmp_path, sim, marker=True)
        g.marker_view.remove_marker_file()  # enterCaughtUp assumes a marker (GSM:163-173)
        with pytest.raises(ExceptionInLinkedThread) as info, with_registry() as reg:
            g.fork(reg)
            _wait(lambda: sim.next_timer_ns() is not None)  # blockWhileCaughtUp's timeout
            sim.advance(1000 + 300)
            _wait(lambda: False, timeout=5.0)
    assert info.value.label == "NodeKernel.GSM"
    assert type(info.value.exception).__name__ == "FsError"
    assert g.names() == ["InitializedInCaughtUp"]
    assert g.state() is GsmState.CAUGHT_UP  # removeMarkerFile before writeGsmState (GSM:275-276)


# ---------------------------------------------------------------------------
# 4. The fetch mode's inputs (NK:511-517; cardano-node Run.hs:387, :430)
# ---------------------------------------------------------------------------


def test_get_use_bootstrap_peers_reads_the_topology() -> None:
    """``useBootstrapVar <- newTVarIO extraConfig`` (Run.hs:387), read as
    ``isBootstrapPeersEnabled`` (Bootstrap.hs:31-33): a topology listing bootstrap
    peers enables them; ``bootstrapPeers: null`` or no topology does not.
    """
    from types import SimpleNamespace

    from vibe.cardano.node import run as run_module
    from vibe.cardano.node.topology import DontUseBootstrapPeers, UseBootstrapPeers

    def read(topology: Any) -> bool:
        get = run_module._use_bootstrap_peers(SimpleNamespace(topology=topology))  # type: ignore[arg-type]  # noqa: SLF001
        return stm.atomically(get)  # type: ignore[no-any-return]

    assert read(SimpleNamespace(extra_config=UseBootstrapPeers(()))) is True
    assert read(SimpleNamespace(extra_config=DontUseBootstrapPeers())) is False
    assert read(None) is False


# ---------------------------------------------------------------------------
# 5. The outbound connections state: the kernel's variable is the GSM's HAA (NK:275, :324-330)
# ---------------------------------------------------------------------------


@pytest.mark.golden
def test_the_node_gsm_waits_on_the_kernels_outbound_connections_state(tmp_path: Path) -> None:
    """The node's GSM (``start_cardano_gsm``) over the Cardano kernel and the devnet ChainDB.

    Without a marker it starts in ``PreSyncing`` (NK:488-496, :331-334) and waits: the kernel's
    ``getOutboundConnectionsState`` is ``UntrustedState`` (NK:275). That variable is the one the
    GSM reads (``isHaaSatisfied``, NK:324-330), so once it says ``TrustedStateWithExternalPeers``
    (what M7.7.17b's governor writes through ``updateOutboundConnectionsState``,
    Node.hs:621-625) the GSM writes ``Syncing`` and the judgement stays ``TooOld``.
    Closing the registry ends the thread.
    """
    import threading

    from vibe.cardano.consensus.blockchain_time import SystemStart
    from vibe.cardano.network.blockfetch.consensus_interface import LedgerStateJudgement
    from vibe.cardano.network.peer_selection.governor.outbound_state import (
        OutboundConnectionsState,
    )
    from vibe.cardano.node.kernel_fetch import init_cardano_block_fetch_kernel
    from vibe.cardano.node.kernel_gsm import GSM_THREAD, start_cardano_gsm
    from vibe.core.resource_registry import with_registry

    def body(cfg: Any, chain_db: Any) -> None:
        node = _Node(cfg, chain_db)
        tlc = cfg.protocol_info.pinfo_config
        with SimClock(start_wall_ns=node.at_age(Fraction(10))) as sim:
            gsm_args = node.args(node.at_age(Fraction(10)), new_has_been_caught_up())
            k = init_cardano_block_fetch_kernel(
                chain_db,
                tlc,
                system_start=SystemStart(cfg.system_start),
                system_time=None,
                get_current_slot=lambda _tx: None,
                gsm_args=gsm_args,
            )
            ocs = k.get_outbound_connections_state
            assert (
                stm.atomically(lambda tx: tx.read(ocs)) is OutboundConnectionsState.UNTRUSTED_STATE
            )
            events: list[Any] = []
            ended = threading.Event()
            with with_registry() as reg:
                t = start_cardano_gsm(reg, k, gsm_args, tlc.block, tracer=events.append, clock=sim)
                t.add_done_callback(ended.set)
                assert t.thread_label == GSM_THREAD
                _wait(lambda: len(events) == 1)
                assert type(events[0]).__name__ == "GsmEventInitializedInPreSyncing"
                assert stm.atomically(k.get_gsm_state) is GsmState.PRE_SYNCING
                stm.atomically(
                    lambda tx: tx.write(
                        ocs, OutboundConnectionsState.TRUSTED_STATE_WITH_EXTERNAL_PEERS
                    )
                )
                _wait(lambda: stm.atomically(k.get_gsm_state) is GsmState.SYNCING)
                judgement = stm.atomically(k.get_ledger_state_judgement)
                assert judgement is LedgerStateJudgement.TOO_OLD
            assert ended.wait(5)

    with_devnet_chain_db(tmp_path, body)


def test_the_node_hands_the_kernels_outbound_state_to_the_governor() -> None:
    """``_kernel_peer_selection`` hands the kernel's ``getOutboundConnectionsState`` to peer
    selection (Node.hs:621-625 writes the kernel's variable, NK:275): the governor's
    ``updateWithState`` (M7.7.17b) writes the very ``TVar`` the GSM reads (NK:324-330).
    A LocalRootsOnly topology with one trustable local root is trusted at the first decision.
    """
    from types import SimpleNamespace

    from vibe.cardano.network.peer_selection.governor.outbound_state import (
        OutboundConnectionsState,
    )

    from .test_haa_producer import PRAOS, T1, _cfg, _group, _topology

    var = stm.TVar(OutboundConnectionsState.UNTRUSTED_STATE)
    kernel = SimpleNamespace(get_outbound_connections_state=var)
    ps = node_run._kernel_peer_selection(
        _cfg(_topology([_group([T1], trustable=True)]), PRAOS), kernel
    )
    assert ps.outbound_connections_state is var
    ps.governor.step()
    assert (
        stm.atomically(lambda tx: tx.read(var))
        is OutboundConnectionsState.TRUSTED_STATE_WITH_EXTERNAL_PEERS
    )
