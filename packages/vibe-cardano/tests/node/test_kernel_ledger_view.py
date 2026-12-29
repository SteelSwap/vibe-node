"""M7.6.9d: the forge's ledger state, ledger view and stake come from the ChainDB.

Haskell's ``forge`` (ouroboros-consensus-diffusion NodeKernel/Forge.hs:72-149
at 88ae3dbc) takes the ledger state at ``bcPrevPoint`` from
``withReadOnlyForkerAtPoint chainDB (SpecificPoint bcPrevPoint)``: a ``Left``
(``PointNotOnChain`` / ``PointTooOld``, the chain switched since
``getBlockContext``) traces ``TraceNoLedgerState`` and exits; a ``Right``
traces ``TraceLedgerState`` (``forge``, Forge.hs:72-102). ``getLedgerView``
(Forge.hs:327-356) forecasts the view for the slot from that state's ledger
(``ledgerViewForecastAt``): ``OutsideForecastRange`` traces
``TraceNoLedgerView`` and exits, otherwise ``TraceLedgerView``. The stake the
leader check reads is that view's ``plvPoolDistr``: ``nesPd`` of the ledger
state (``protocolLedgerView``, Shelley/Ledger/SupportsProtocol.hs:86-98), so it is exact,
with no copy of it anywhere else (rows 836 and 837).

Evidence:

* the node's own ported ChainDB over the frozen 11.2.4 devnet database
  (ImmutableDB to slot 1812, the LedgerDB replayed by vibe from db-analyser's
  state at slot 0, so across the boundaries into epochs 1, 2 and 3):
  the forker at the tip gives a state whose forecast view's ``plvPoolDistr`` is
  ``nesPd`` of db-analyser's own ledger state at 1812, and past the epoch
  boundary at 2000 that state's ``ssStakeMarkPoolDistr`` (what NEWEPOCH
  installs); past ``1812 + 3k/f``
  the forecast is ``OutsideForecastRange`` with Haskell's bounds; a point off
  the chain is ``PointNotOnChain``; and the running forge loop on that ChainDB
  traces Haskell's events in Haskell's order;
* the running loop over a fake ChainDB for the exits and the sigma.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus import slot_arithmetic
from vibe.cardano.consensus.forecast import OutsideForecastRange
from vibe.cardano.consensus.hardfork.cardano.eras import ByronBlockNotSupported, CardanoEra
from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state
from vibe.cardano.consensus.slot_arithmetic import SlotConfig
from vibe.cardano.forge import trace as trace_mod
from vibe.cardano.forge.api import BlockContext
from vibe.cardano.forge.trace import (
    TraceBlockContext,
    TraceForgedBlock,
    TraceLedgerState,
    TraceLedgerView,
    TraceNodeNotLeader,
    TraceNoLedgerState,
    TraceNoLedgerView,
    TraceStartLeadershipCheck,
)
from vibe.cardano.network.block import Point
from vibe.cardano.node import forge_loop as forge_loop_mod
from vibe.cardano.node.forge_loop import get_block_context, get_ledger_view, leader_sigma
from vibe.cardano.storage.ledger_db.api import PointNotOnChain, SpecificPoint

from .forge_harness import (
    DEVNET_CHAIN,
    DEVNET_TIP_SLOT,
    FakeChainDb,
    SlotTicks,
    run_loop,
    sole_pool_view,
    with_devnet_chain_db,
)
from .test_node import _make_pool_keys

#: Haskell's ``nesPd`` at the devnet tip: db-analyser's ledger state at slot 1812.
HASKELL_1812 = DEVNET_CHAIN / "snapshot/1812_db-analyser/state"
#: The devnet's stability window ``3k/f`` (k = 5, f = 0.05): the forecast's horizon.
STABILITY_WINDOW = 300


def _haskell_pool_distrs() -> tuple[Any, Any]:
    """Haskell's ``nesPd`` at 1812 and the one NEWEPOCH installs at 2000.

    At the boundary ``nesPd' = ssStakeMarkPoolDistr`` of the state's snapshots
    (``newEpochTransition``, Conway/Rules/NewEpoch.hs:154-188, at line 178), which the
    forecast's tick reaches (TICKF).
    """
    st = decode_ext_ledger_state(HASKELL_1812.read_bytes())
    nes = st.ledger_state.current.current_state.shelley_ledger_state
    return nes.nes_pd, nes.nes_es.es_snapshots.ss_stake_mark_pool_distr


def _forker_state(chain_db: Any, point: Point) -> Any:
    with chain_db.with_read_only_forker_at_point(SpecificPoint(point)) as forker:
        assert not isinstance(forker, PointNotOnChain), forker
        return forker.roforker_get_ledger_state()


@pytest.mark.golden
def test_the_view_is_the_forecast_from_the_forker_at_bc_prev_point(tmp_path: Path) -> None:
    """The block context's predecessor is the ImmutableDB tip; the forker there gives
    the Conway state at 1812, and slots across the forecast range get a view whose
    pool distribution is Haskell's, exactly (``Fraction`` sigmas): ``nesPd`` at
    1812 in epoch 3, the mark snapshot's distribution from epoch 4 (slot 2000) on.
    """
    epoch3, epoch4 = _haskell_pool_distrs()
    assert len(epoch3.un_pool_distr) == 3
    assert epoch4 != epoch3

    def body(config: Any, chain_db: Any) -> None:
        cfg = config.protocol_info.pinfo_config
        tip = chain_db.get_tip_point()
        assert tip.slot == DEVNET_TIP_SLOT
        ctx = get_block_context(chain_db, DEVNET_TIP_SLOT + 1)
        assert isinstance(ctx, BlockContext)
        assert ctx.bc_prev_point == tip
        unticked = _forker_state(chain_db, ctx.bc_prev_point)
        assert unticked.ledger_state.era == CardanoEra.CONWAY
        for slot in (DEVNET_TIP_SLOT + 1, 1999, 2000, DEVNET_TIP_SLOT + STABILITY_WINDOW):
            traces: list[Any] = []
            view = get_ledger_view(traces.append, cfg, slot, unticked)
            assert traces == [TraceLedgerView(slot)]
            praos_view = view.per_era.current.current_state
            want = epoch3 if slot < 2000 else epoch4
            assert praos_view.plv_pool_distr == want, slot
            for pool, ips in want.un_pool_distr.items():
                sigma = leader_sigma(praos_view, pool)
                assert isinstance(sigma, Fraction)
                assert sigma == ips.individual_pool_stake

    # From db-analyser's state at slot 0: vibe's LedgerDB replays the whole chain,
    # three epoch boundaries (rewards credited, snapshots rotated) included.
    with_devnet_chain_db(tmp_path, body, snapshot="0_db-analyser")


@pytest.mark.golden
def test_past_the_forecast_range_there_is_no_view(tmp_path: Path) -> None:
    """``OutsideForecastRange``: forecast at 1812, max ``1812 + 3k/f + 1``, for the slot."""

    def body(config: Any, chain_db: Any) -> None:
        cfg = config.protocol_info.pinfo_config
        unticked = _forker_state(chain_db, chain_db.get_tip_point())
        for slot in (DEVNET_TIP_SLOT + STABILITY_WINDOW + 1, 10**6):
            traces: list[Any] = []
            assert get_ledger_view(traces.append, cfg, slot, unticked) is None
            assert traces == [
                TraceNoLedgerView(
                    slot,
                    OutsideForecastRange(
                        DEVNET_TIP_SLOT, DEVNET_TIP_SLOT + STABILITY_WINDOW + 1, slot
                    ),
                )
            ]

    with_devnet_chain_db(tmp_path, body)


@pytest.mark.golden
def test_a_point_off_the_chain_has_no_ledger_state(tmp_path: Path) -> None:
    """``withReadOnlyForkerAtPoint`` of a point the chain does not hold is a ``Left``."""
    off = Point(slot=DEVNET_TIP_SLOT, hash=b"\x00" * 32)

    def body(_config: Any, chain_db: Any) -> Any:
        with chain_db.with_read_only_forker_at_point(SpecificPoint(off)) as forker:
            return forker

    assert with_devnet_chain_db(tmp_path, body) == PointNotOnChain()


@pytest.mark.golden
def test_the_loop_on_the_nodes_chain_db_traces_haskells_events(tmp_path: Path) -> None:
    """The real loop on the ported ChainDB, from the tip's slot: each later slot runs
    the block context, the forker at 1812, the forecast and the tick, and a pool
    that is not in ``nesPd`` never leads (``TraceNodeNotLeader``), in
    Haskell's trace order (``forge``, Forge.hs:72-113).
    """
    keys = _make_pool_keys()

    def body(config: Any, chain_db: Any) -> tuple[list[Any], Point]:
        traces: list[Any] = []
        ticks = SlotTicks(DEVNET_TIP_SLOT)
        sc = SlotConfig(system_start=datetime.now(UTC), slot_length=0.1, epoch_length=500)
        shutdown = threading.Event()

        def forge_thread() -> None:
            try:
                forge_loop_mod.forge_loop(config, sc, shutdown, ticks, chain_db=chain_db)
            finally:
                ticks.exited()

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(slot_arithmetic, "wall_clock_to_slot", lambda _t, _sc: ticks.slot)
            mp.setattr(trace_mod, "trace_forge_event", lambda _l, _c, ev: traces.append(ev))
            t = threading.Thread(target=forge_thread, daemon=True)
            t.start()
            try:
                for _ in range(3):
                    ticks.tick()
                ticks.await_decided()
            finally:
                shutdown.set()
                ticks.release()
                t.join(30)
        assert not t.is_alive()
        return traces, chain_db.get_tip_point()

    traces, tip = with_devnet_chain_db(tmp_path, body, pool_keys=keys)
    slots = range(DEVNET_TIP_SLOT + 1, DEVNET_TIP_SLOT + 4)
    assert [ev for ev in traces if ev.slot in slots] == [
        ev
        for s in slots
        for ev in (
            TraceStartLeadershipCheck(s),
            TraceBlockContext(s, 109, tip),
            TraceLedgerState(s, tip),
            TraceLedgerView(s),
            TraceNodeNotLeader(s),
        )
    ]


# ---------------------------------------------------------------------------
# The running loop's exits, over a fake ChainDB
# ---------------------------------------------------------------------------


def test_a_lost_bc_prev_point_traces_no_ledger_state_and_forges_nothing() -> None:
    """The chain switched away from ``bcPrevPoint``: ``TraceNoLedgerState`` with the
    point, then the next slot; nothing is forged.
    """

    class _Everything(set[Point]):
        def __contains__(self, _p: object) -> bool:
            return True

    def lose_every_point(clock: Any) -> FakeChainDb:
        cdb = FakeChainDb(clock, lag=1)
        cdb.lost = _Everything()
        return cdb

    run = run_loop(_make_pool_keys(), chain_db=lose_every_point, slots=4)
    assert run.blocks == []
    lost = [ev for ev in run.traces if isinstance(ev, TraceNoLedgerState)]
    assert len(lost) == 4
    assert [ev.point for ev in lost] == run.chain_db.forker_points
    assert not any(isinstance(ev, (TraceLedgerState, TraceLedgerView)) for ev in run.traces)


def test_outside_the_forecast_range_the_loop_forges_nothing() -> None:
    run = run_loop(_make_pool_keys(), view=lambda _pool, _slot: None, slots=4)
    assert run.blocks == []
    assert sum(isinstance(ev, TraceNoLedgerView) for ev in run.traces) == 4
    assert not any(isinstance(ev, TraceForgedBlock) for ev in run.traces)


@pytest.mark.parametrize(
    "error",
    [
        NotImplementedError("the cross-era forecast (M7.3.18)"),
        ByronBlockNotSupported("Byron ledger view"),
    ],
)
def test_a_forecast_not_ported_logs_and_skips_the_slot(error: Exception) -> None:
    """The consensus gap entry's residuals (1) and (2): a forecast this port does not
    have yet raises ``NotImplementedError`` (``ByronBlockNotSupported`` is one). The
    loop logs it and forges nothing in the slot; the linked forge thread does not end.
    """

    def not_ported(_pool: bytes, _slot: int) -> Any:
        raise error

    run = run_loop(_make_pool_keys(), view=not_ported, slots=4)
    assert run.raised is None
    assert run.blocks == []
    assert not any(isinstance(ev, (TraceLedgerView, TraceForgedBlock)) for ev in run.traces)
    assert sum(isinstance(ev, TraceLedgerState) for ev in run.traces) == 4


def test_the_loop_forges_again_once_the_forecast_reaches_the_slot() -> None:
    first = 106
    run = run_loop(
        _make_pool_keys(),
        view=lambda pool, slot: sole_pool_view(pool) if slot >= first else None,
        slots=10,
    )
    forged = [b.get_header_fields().slot for b in run.blocks]
    assert forged
    assert min(forged) >= first


def test_a_pool_absent_from_the_view_never_leads() -> None:
    """``maybe 0 individualPoolStake``: sigma 0, never elected (f < 1)."""
    run = run_loop(
        _make_pool_keys(), view=lambda _pool, _slot: sole_pool_view(b"\x0a" * 28), slots=6
    )
    assert run.blocks == []
    assert sum(isinstance(ev, TraceNodeNotLeader) for ev in run.traces) == 6


def test_sigma_is_the_views_exact_individual_pool_stake() -> None:
    """``leader_sigma`` reads the view's ``individualPoolStake`` (a ``Fraction``)."""
    pool = b"\x01" * 28
    view = sole_pool_view(pool)
    assert leader_sigma(view, pool) == Fraction(1)
    assert leader_sigma(view, b"\x02" * 28) == 0
