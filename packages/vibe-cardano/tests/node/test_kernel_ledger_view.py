"""M7.3.11b: the kernel's ledger view and the forge loop's leader check on it.

``NodeKernel.ledger_view(slot)`` is ``getLedgerView``
(ouroboros-consensus-diffusion NodeKernel/Forge.hs:325-352) on the one
``ExtLedgerState`` the kernel holds, with the interim exits of decision D-I2
(``NoHeldLedgerView``). The forge loop's sigma is ``individualPoolStake`` of that
view (``meetsLeaderThreshold``, Praos.hs:541-561), an exact ``Fraction``.

The Haskell-oracle comparison on the devnet snapshots is
``tests/conformance/consensus/test_kernel_ledger_view_vectors.py``; these are the
branch and mutation checks that need no vectors.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.slot_arithmetic import SlotConfig
from vibe.cardano.ledger.core.base_types import ProtVer, unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake, PoolDistr
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.node.config import NodeConfig
from vibe.cardano.node.forge_loop import forge_loop, leader_sigma
from vibe.cardano.node.kernel import NodeKernel, NoHeldLedgerView, UnprovenLeaderStake

from .test_forge_loop_gates import (
    SLOT,
    _Lock,
    _sole_pool_view,
    _TrailingFragment,
    _TrailingTip,
)
from .test_forge_loop_hotkey import _devnet_params, _Records
from .test_node import _make_pool_keys

#: A devnet pool's relative stake in Haskell's nesPd (epoch 2 of the Conway
#: devnet snapshot at slot 1349, ledger-view-forecast vectors).
DEVNET_SIGMA = Fraction(208423294018, 625314841563)


def _pd(entries: dict[bytes, Fraction]) -> PoolDistr:
    return PoolDistr(
        {
            p: IndividualPoolStake(r, CompactCoin(1), b"\x01" * 32, None)
            for p, r in entries.items()
        },
        unsafe_non_zero(Coin(1)),
    )


def test_no_held_state_has_no_view() -> None:
    """An empty DB before M7.3.16 feeds the genesis state: TraceNoLedgerView."""
    with pytest.raises(NoHeldLedgerView, match="no ledger state"):
        NodeKernel(chain_db=None).ledger_view(10)


def _fake_ext(era: CardanoEra, tip_slot: int, epoch: int) -> tuple[Any, Any]:
    """A ledger config and ``ExtLedgerState`` with only what ``set_ext_ledger_state`` reads."""
    from vibe.cardano.consensus.shelley.ledger import ShelleyLedgerState, ShelleyTip

    nes = SimpleNamespace(
        nes_el=epoch,
        nes_pd=_pd({b"\x0a" * 28: Fraction(1, 2)}),
        nes_es=SimpleNamespace(
            es_snapshots=SimpleNamespace(
                ss_stake_mark_pool_distr=_pd({b"\x0a" * 28: Fraction(3, 4)})
            )
        ),
    )
    state = ShelleyLedgerState(ShelleyTip(tip_slot, 1, b"\x00" * 32), nes, None)  # type: ignore[arg-type]
    ext = SimpleNamespace(
        ledger_state=SimpleNamespace(
            era=era,
            current=SimpleNamespace(
                current_state=state,
                current_start=SimpleNamespace(bound_slot=0, bound_epoch=0),
            ),
        )
    )
    cfg = SimpleNamespace(
        per_era={era: SimpleNamespace(shelley_ledger_config=SimpleNamespace())},
        shape=SimpleNamespace(eras={era: SimpleNamespace(era_epoch_size=100)}),
    )
    return cfg, ext


#: The interim ``Globals`` the fake config completion hands the kernel.
_INTERIM = SimpleNamespace(name="interim globals")


def fake_held_configs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub the config completion: ``_fake_ext``'s config has no HFC shape or summary.

    The completed config is the fake era config itself and the interim ``Globals``
    :data:`_INTERIM`; the real completion is checked on the devnet snapshots
    (``tests/conformance/consensus/test_kernel_ledger_view_vectors.py``).
    """
    import vibe.cardano.node.kernel as k

    monkeypatch.setattr(
        k,
        "_held_configs",
        lambda cfg, _hfs, era: (cfg.per_era[era].shelley_ledger_config, _INTERIM),
    )


def test_a_tpraos_era_state_has_no_view() -> None:
    """Shelley to Alonzo ledger views are TPraos's (M7.3.18)."""
    kernel = NodeKernel(chain_db=None)
    kernel.set_ext_ledger_state(*_fake_ext(CardanoEra.ALONZO, 150, 1))
    assert kernel._pool_distrs == {}
    with pytest.raises(NoHeldLedgerView, match="not a Praos era"):
        kernel.ledger_view(160)


def test_held_state_epochs_and_their_exits(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tip and the forecast range: the library forecast; past it (D-I2) the held
    and the next epoch: TICKF under the interim ``Globals``; a later epoch: the hook's
    pool distribution with the held pparams, or no view; before the tip: no view.

    Mutation checks: the next epoch's protocol version is TICKF's (11.0), not the held
    state's (10.0), so a view that kept the held pparams there fails; the interim
    ``Globals`` reach TICKF, so one run with the completed config's fails.
    """
    import vibe.cardano.node.kernel as k
    from vibe.cardano.consensus.forecast import OutsideForecastRange
    from vibe.cardano.consensus.protocol.praos import PraosLedgerView

    max_for = 171  # the fake stability window: 20 slots after the tip at 150

    def fake_forecast_at(_cfg: Any, st: Any) -> Any:
        at = st.ledger_tip_slot()

        def forecast_for(s: int) -> Any:
            if s == at:
                return ("current", st.shelley_ledger_state.nes_pd)
            if s < max_for:
                return ("future", s)
            raise OutsideForecastRange(at, max_for, s)

        return SimpleNamespace(forecast_at=at, forecast_for=forecast_for)

    def fake_tickf_view(globals_: Any, slot: int, nes: Any) -> Any:
        assert globals_ is _INTERIM
        if slot // 100 == nes.nes_el + 1:  # TICKF's boundary branch
            pd = nes.nes_es.es_snapshots.ss_stake_mark_pool_distr
            return PraosLedgerView(pd, 1100, 65536, ProtVer(11, 0))
        return PraosLedgerView(nes.nes_pd, 1100, 65536, ProtVer(10, 0))

    def fake_protocol_view(_cfg: Any, ticked: Any) -> Any:
        return PraosLedgerView(
            ticked.ticked_shelley_ledger_state.nes_pd, 1100, 65536, ProtVer(10, 0)
        )

    fake_held_configs(monkeypatch)
    monkeypatch.setattr(k, "ledger_view_forecast_at", fake_forecast_at)
    monkeypatch.setattr(k, "_tickf_view", fake_tickf_view)
    monkeypatch.setattr(k, "protocol_ledger_view", fake_protocol_view)
    kernel = NodeKernel(chain_db=None)
    kernel.set_ext_ledger_state(*_fake_ext(CardanoEra.CONWAY, 150, 1))
    pool = b"\x0a" * 28
    assert kernel.ledger_view(150)[0] == "current"  # the tip: forecastFor at
    assert kernel.ledger_view(170) == ("future", 170)  # in range: the library forecast
    view = kernel.ledger_view(199)  # held epoch 1, past maxFor
    assert leader_sigma(view, pool) == Fraction(1, 2)
    assert view.plv_protocol_version == ProtVer(10, 0)
    view = kernel.ledger_view(200)  # epoch 2: TICKF installs the mark and its pparams
    assert leader_sigma(view, pool) == Fraction(3, 4)
    assert view.plv_protocol_version == ProtVer(11, 0)
    with pytest.raises(NoHeldLedgerView, match="epoch 3"):
        kernel.ledger_view(300)
    kernel._pool_distrs[3] = _pd({pool: Fraction(1)})  # what the boundary hook writes
    view = kernel.ledger_view(300)
    assert leader_sigma(view, pool) == Fraction(1)
    assert view.plv_protocol_version == ProtVer(10, 0)  # the held state's
    with pytest.raises(NoHeldLedgerView, match="before the held ledger tip"):
        kernel.ledger_view(149)


#: How long a test waits for a forge trace: 300 slots of ``SLOT``. A passing run
#: needs a few slots; the bound only stops a broken loop from hanging the test,
#: and two waits stay well under CI's 60 s per-test timeout.
TRACE_WAIT = 300 * SLOT


class _TraceLog(_Records):
    """The forge loop's records, with a wait on them.

    A test that must see the loop reach some slot waits for that slot's trace
    here instead of sleeping for a wall-clock window, so a loaded machine slows
    it down but cannot make it fail.
    """

    def __init__(self) -> None:
        super().__init__()
        self._arrived = threading.Condition(self._lock_)

    def emit(self, record: logging.LogRecord) -> None:
        with self._arrived:
            self.records.append(record)
            self._arrived.notify_all()

    def wait_for_trace(
        self, event: str, where: Callable[[logging.LogRecord], bool] = lambda _r: True
    ) -> logging.LogRecord:
        """The first ``event`` trace for which ``where`` holds, once the loop emits it."""

        def first() -> logging.LogRecord | None:
            return next(
                (r for r in self.records if getattr(r, "event", None) == event and where(r)),
                None,
            )

        with self._arrived:
            found = self._arrived.wait_for(first, timeout=TRACE_WAIT)
        assert found is not None, f"no {event} trace within {TRACE_WAIT} s"
        return found


class _ForgeRun(SimpleNamespace):
    forged: list[int]
    records: list[logging.LogRecord]
    all_records: list[logging.LogRecord]
    alive_at_end: bool

    def slots(self, event: str) -> list[int]:
        """The slots of the forge's ``event`` traces (``TraceLabelCreds`` records)."""
        return [r.slot for r in self.records if getattr(r, "event", None) == event]  # type: ignore[attr-defined]


def _run_forge_loop(
    kernel: Any,
    keys: Any = None,
    seconds: float = 0.6,
    during: Callable[[_TraceLog], None] | None = None,
) -> _ForgeRun:
    """The real forge loop on short slots, a tip trailing the clock by a slot.

    The config carries the devnet ``CardanoProtocolParams``, so an elected slot
    forges (as in test_forge_loop_hotkey) and reaches ``add_block_inline``:
    a slot that forges nothing does so because of the view, not because the
    block config is missing. ``during`` replaces the sleep; it gets the loop's
    trace log to wait on. The loop is stopped and joined even if ``during`` fails.
    """
    keys = keys if keys is not None else _make_pool_keys()
    start = datetime.now(UTC) - timedelta(seconds=100 * SLOT)
    config = NodeConfig(
        network_magic=42,
        pool_keys=keys,
        slot_length=SLOT,
        epoch_length=10_000,
        security_param=1,
        active_slot_coeff=0.999,
        system_start=start,
        cardano_protocol_params=_devnet_params(129600, 62),
    )
    sc = SlotConfig(system_start=start, slot_length=SLOT, epoch_length=10_000)
    forged: list[int] = []

    def _add_block_inline(**kw: object) -> SimpleNamespace:
        forged.append(int(kw["slot"]))  # type: ignore[call-overload]
        return SimpleNamespace(adopted=False, rollback_depth=0)

    chain_db = SimpleNamespace(
        tip_tvar=_TrailingTip(sc, 1),
        fragment_tvar=_TrailingFragment(sc, 1),
        immutable_db=SimpleNamespace(get_tip=lambda: ORIGIN),
        praos_nonce_tvar=SimpleNamespace(value=b"\x00" * 32),
        praos_state_tvar=None,
        ledger_db=None,
        _lock=_Lock(),
        _tip=None,
        add_block_inline=_add_block_inline,
    )
    log = _TraceLog()
    logger = logging.getLogger("vibe.cardano.node.forge_loop")
    old_level = logger.level
    logger.setLevel(logging.DEBUG)
    logger.addHandler(log)
    shutdown = threading.Event()
    t = threading.Thread(
        target=forge_loop,
        args=(config, sc, shutdown, threading.Event()),
        kwargs={"chain_db": chain_db, "node_kernel": kernel},
        daemon=True,
    )
    try:
        t.start()
        if during is None:
            time.sleep(seconds)
        else:
            during(log)
        alive = t.is_alive()
    finally:
        shutdown.set()
        t.join(5)
        logger.removeHandler(log)
        logger.setLevel(old_level)
    assert not t.is_alive()
    return _ForgeRun(
        forged=forged, records=log.events(), all_records=list(log.records), alive_at_end=alive
    )


def test_forge_loop_sigma_is_the_views_exact_individual_pool_stake(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sigma handed to checkLeaderNatValue is the view's Fraction, unchanged."""
    import vibe.cardano.consensus.protocol.leader as leader

    keys = _make_pool_keys()
    pool_id = hashlib.blake2b(keys.cold_vk, digest_size=28).digest()
    from vibe.cardano.consensus.protocol.praos import PraosLedgerView

    view = PraosLedgerView(_pd({pool_id: DEVNET_SIGMA}), 1100, 65536, ProtVer(10, 0))
    seen: list[Fraction] = []

    def capture(_bn: Any, sigma: Fraction, _f: Any) -> bool:
        seen.append(sigma)
        return False

    monkeypatch.setattr(leader, "check_leader_nat_value", capture)
    run = _run_forge_loop(
        SimpleNamespace(
            epoch_nonce=SimpleNamespace(value=b""),
            ledger_view=lambda _s: view,
            leader_stake_unproven=lambda _s: None,
        ),
        keys,
    )
    assert run.forged == []
    assert seen
    assert all(type(s) is Fraction and s == DEVNET_SIGMA for s in seen)


def _sole_pool_kernel(keys: Any) -> SimpleNamespace:
    """A kernel whose view holds only ``keys``' pool, at sigma 1: elected nearly every slot."""
    pool_id = hashlib.blake2b(keys.cold_vk, digest_size=28).digest()
    view = _sole_pool_view(pool_id)
    kernel = SimpleNamespace(epoch_nonce=SimpleNamespace(value=b""), view=view)
    kernel.ledger_view = lambda _slot: kernel.view
    kernel.leader_stake_unproven = lambda _slot: None
    return kernel


def test_the_harness_forges_with_a_sole_pool_view() -> None:
    """Control: the same harness with a sigma-1 view forges, so the cases below that
    forge nothing do so because of their view.
    """
    keys = _make_pool_keys()
    run = _run_forge_loop(_sole_pool_kernel(keys), keys)
    assert run.forged
    assert set(run.forged) <= set(run.slots("NodeIsLeader"))


def test_forge_loop_forges_nothing_without_a_view() -> None:
    """NoHeldLedgerView is TraceNoLedgerView, then exitEarly (Forge.hs:343-351):
    no leadership check and nothing forged, with a sigma-1 pool's keys. The trace
    keeps the reason in ``err``.
    """
    keys = _make_pool_keys()

    def no_view(slot: int) -> Any:
        raise NoHeldLedgerView(slot, "test")

    kernel = SimpleNamespace(
        epoch_nonce=SimpleNamespace(value=b""),
        ledger_view=no_view,
        leader_stake_unproven=lambda _s: None,
    )
    run = _run_forge_loop(kernel, keys)
    assert run.forged == []
    assert run.slots("NodeIsLeader") == []
    assert run.slots("NodeNotLeader") == []
    no_view_records = [r for r in run.records if getattr(r, "event", None) == "NoLedgerView"]
    assert no_view_records
    for r in no_view_records:
        assert isinstance(r.err, NoHeldLedgerView)  # type: ignore[attr-defined]
        assert r.err.slot == r.slot  # type: ignore[attr-defined]
    assert run.slots("LedgerView") == []
    assert run.alive_at_end


def test_forge_loop_forges_again_once_a_view_is_held() -> None:
    """``exitEarly`` ends only the slot (Forge.hs:343-351): after slots with no view,
    the next slot with one is checked and forged, on the same thread.

    The kernel holds no view from the loop's first slot. The test waits for the
    loop's ``TraceNoLedgerView`` of a ``NoHeldLedgerView`` slot, then holds the
    view and waits for the forged block's ``TraceDidntAdoptBlock`` (the harness's
    ``add_block_inline`` adopts nothing): slot traces, not wall-clock windows, so
    a loaded run is slower but not red (M7.8.15b). Mutation check: the loop's
    ``continue`` after ``TraceNoLedgerView`` made a ``return`` (``exitEarly``
    ending the thread) times out on the second wait.
    """
    keys = _make_pool_keys()
    kernel = _sole_pool_kernel(keys)
    held = kernel.ledger_view
    missing: list[int] = []

    def no_view(slot: int) -> Any:
        missing.append(slot)
        raise NoHeldLedgerView(slot, "test")

    kernel.ledger_view = no_view

    def during(log: _TraceLog) -> None:
        log.wait_for_trace("NoLedgerView", lambda r: isinstance(r.err, NoHeldLedgerView))  # type: ignore[attr-defined]
        kernel.ledger_view = held
        log.wait_for_trace("DidntAdoptBlock")

    run = _run_forge_loop(kernel, keys, during=during)
    assert missing
    assert run.alive_at_end
    assert run.forged
    assert min(run.forged) > max(missing)
    assert not set(run.forged) & set(missing)


def test_forge_loop_never_leads_when_the_pool_is_absent() -> None:
    """A pool absent from plvPoolDistr has sigma 0 (``maybe 0``) and never leads."""
    from vibe.cardano.consensus.protocol.praos import PraosLedgerView

    view = PraosLedgerView(_pd({b"\xee" * 28: Fraction(1)}), 1100, 65536, ProtVer(10, 0))
    kernel = SimpleNamespace(
        epoch_nonce=SimpleNamespace(value=b""),
        ledger_view=lambda _s: view,
        leader_stake_unproven=lambda _s: None,
    )
    run = _run_forge_loop(kernel)
    assert run.forged == []
    assert run.slots("NodeIsLeader") == []
    assert run.slots("NodeNotLeader")
    assert run.slots("NodeNotLeader") == run.slots("LedgerView")


# ---------------------------------------------------------------------------
# M7.3.16c: the forge fails closed (a deliberate, liveness-only divergence)
# ---------------------------------------------------------------------------


def _fail_closed_records(run: _ForgeRun) -> list[logging.LogRecord]:
    return [r for r in run.all_records if getattr(r, "event", None) == "forge.FailClosed"]


def test_an_unproven_slot_is_not_ours() -> None:
    """With a sigma-1 view (elected nearly every slot, see the control above) and the
    gate refusing every slot, nothing is forged: each checked slot traces
    ``TraceLedgerView`` then ``TraceNodeNotLeader``, never ``TraceNodeIsLeader``, and
    the thread keeps running. One ``forge.FailClosed`` warning names the reason for
    the epoch, however many slots it refuses. The forge state is still updated.
    Mutation check: the gate call removed from the loop forges (the control).
    """
    keys = _make_pool_keys()
    kernel = _sole_pool_kernel(keys)
    kernel.leader_stake_unproven = lambda slot: UnprovenLeaderStake(slot, 7, "test reason")
    run = _run_forge_loop(kernel, keys)
    assert run.forged == []
    assert run.slots("NodeIsLeader") == []
    assert run.slots("LedgerView")
    assert run.slots("NodeNotLeader") == run.slots("LedgerView")
    assert run.alive_at_end
    # updateForgeState still runs in every refused slot (the KES key evolves and its
    # errors are traced as Haskell's are): one ForgeStateInfo per checked slot.
    infos = [r for r in run.all_records if getattr(r, "event", None) == "ForgeStateInfo"]
    assert len(infos) >= len(run.slots("LedgerView"))
    warnings = _fail_closed_records(run)
    assert len(warnings) == 1
    w = warnings[0]
    assert w.levelno == logging.WARNING
    assert (w.epoch, w.reason) == (7, "test reason")  # type: ignore[attr-defined]
    assert w.slot == min(run.slots("LedgerView"))  # type: ignore[attr-defined]


def test_the_fail_closed_warning_is_once_per_epoch() -> None:
    """A new epoch gets one new warning, not one per slot."""
    keys = _make_pool_keys()
    kernel = _sole_pool_kernel(keys)
    kernel.leader_stake_unproven = lambda slot: UnprovenLeaderStake(slot, slot // 4, "r")
    run = _run_forge_loop(kernel, keys, seconds=0.8)
    checked = run.slots("LedgerView")
    epochs = sorted({s // 4 for s in checked})
    assert len(epochs) >= 2
    assert [r.epoch for r in _fail_closed_records(run)] == epochs  # type: ignore[attr-defined]
    assert run.forged == []


def test_the_gate_lets_proven_slots_lead() -> None:
    """Slots the gate proves are checked as before: the sigma-1 pool leads and forges
    in them and only in them.
    """
    keys = _make_pool_keys()
    kernel = _sole_pool_kernel(keys)
    kernel.leader_stake_unproven = lambda slot: (
        UnprovenLeaderStake(slot, slot, "odd") if slot % 2 else None
    )
    run = _run_forge_loop(kernel, keys)
    assert run.forged
    assert all(s % 2 == 0 for s in run.forged)
    assert all(s % 2 == 0 for s in run.slots("NodeIsLeader"))
    assert all(s % 2 for s in run.slots("NodeNotLeader"))


def test_the_kernels_gate_never_raises() -> None:
    """No held state, or an error while deciding, is unproven, never an exception."""
    kernel = NodeKernel(chain_db=None)
    unproven = kernel.leader_stake_unproven(10)
    assert unproven is not None and unproven.reason == "no ledger state is held"

    class _Broken:
        era = CardanoEra.CONWAY

        def epoch_of(self, _slot: int) -> int:
            raise RuntimeError("boom")

    kernel._held = _Broken()  # type: ignore[assignment]
    unproven = kernel.leader_stake_unproven(10)
    assert unproven is not None and "boom" in unproven.reason


def test_the_kernels_gate_on_a_held_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """Held epoch 1: epochs 1 and 2 come from the held state and lead; epoch 3 would
    come from the legacy copy and never leads, whatever the copy holds (the copy is
    never provably ``nesPd``, M7.3.16c review). A non-Praos held state leads nowhere.

    Mutation checks: ``epoch <= held.epoch + 1`` loosened to ``+ 2`` leads in epoch 3;
    tightened to ``held.epoch`` refuses epoch 2; the era check dropped leads on Alonzo.
    """
    fake_held_configs(monkeypatch)
    kernel = NodeKernel(chain_db=None)
    kernel.set_ext_ledger_state(*_fake_ext(CardanoEra.CONWAY, 150, 1))
    for slot in (150, 199, 200, 299):
        assert kernel.leader_stake_unproven(slot) is None
    kernel._pool_distrs[3] = _pd({b"\x0a" * 28: Fraction(1)})  # what the boundary hook writes
    for slot in (300, 399, 400, 10_000):
        unproven = kernel.leader_stake_unproven(slot)
        assert unproven is not None and unproven.epoch == slot // 100
        assert "legacy stake copy" in unproven.reason
    kernel.set_ext_ledger_state(*_fake_ext(CardanoEra.ALONZO, 150, 1))
    unproven = kernel.leader_stake_unproven(150)
    assert unproven is not None and "ALONZO" in unproven.reason
