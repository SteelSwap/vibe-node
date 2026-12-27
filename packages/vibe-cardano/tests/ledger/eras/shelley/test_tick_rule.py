"""TICK, RUPD's branches, TICKF and the slot of no return (m7.4.24, m7.4.15b).

Unit tests of each step against its Haskell definition: ``getTheSlotOfNoReturn`` and
``(*-)`` (Cardano/Ledger/Slot.hs:63-64, :102-114) over real ``EpochInfo`` s (the devnet
and preprod summaries, including the Byron to Shelley change of epoch size);
``adoptGenesisDelegs``, ``solidifyNextEpochPParams``, ``bheadTransition`` (Shelley
Rules/Tick.hs:111-278); ``determineRewardTiming`` and ``rupdTransition`` (Rules/
Rupd.hs:101-152); Conway's TICKF (Rules/Tickf.hs:34-66); ``applyTick`` /
``applyTickNoEvents`` (API/Validation.hs:55-86, :186-193). The 11.2.4 ledger's own
answers on real states are in ``eras/conway/test_tick_vectors.py``.
"""

from __future__ import annotations

import dataclasses
from fractions import Fraction
from typing import Any

import pytest

from vibe.cardano.consensus.blockchain_time import SlotLength
from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info
from vibe.cardano.consensus.hardfork.history.qry import PastHorizonException
from vibe.cardano.core_types import KeyHash, VRFVerKeyHash
from vibe.cardano.ledger.core.base_types import BlocksMade
from vibe.cardano.ledger.core.keys import GenDelegPair, GenDelegs
from vibe.cardano.ledger.core.slot import get_the_slot_of_no_return, slot_minus_duration
from vibe.cardano.ledger.core.state.cert_state import FutureGenDeleg
from vibe.cardano.ledger.core.state.governance import (
    DefinitePParamsUpdate,
    NoPParamsUpdate,
    PotentialPParamsUpdate,
)
from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
from vibe.cardano.ledger.eras.conway.rules.tickf import TICKF, tickf_transition
from vibe.cardano.ledger.eras.shelley.api.forecast import future_forecast
from vibe.cardano.ledger.eras.shelley.api.validation import apply_tick, apply_tick_no_events
from vibe.cardano.ledger.eras.shelley.reward_update import Complete, Pulsing
from vibe.cardano.ledger.eras.shelley.rules.tick import (
    RUPD,
    TICK,
    RewardTiming,
    RupdEnv,
    RupdEvent,
    TickNewEpochEvent,
    TickRupdEvent,
    adopt_genesis_delegs,
    determine_reward_timing,
    rupd_transition,
    solidify_next_epoch_pparams,
)
from vibe.cardano.ledger.small_steps import (
    GLOBAL_ASSERTION_POLICY,
    STS,
    TRC,
    VALIDATE_NONE,
    ApplySTSOpts,
    EventPolicy,
    Rule,
    apply_sts,
    apply_sts_opts_result,
)

from ._boundary import (
    PREPROD,
    base_nes,
    devnet_globals,
    globals_,
    hfc_epoch_info,
    kh,
    preprod_transitions,
    with_ledger,
)


def _gov(nes: Any) -> Any:
    return nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state


def _with_future(nes: Any, future: Any) -> Any:
    return with_ledger(nes, gov=dataclasses.replace(_gov(nes), cgs_future_pparams=future))


def _ds(nes: Any) -> Any:
    return nes.nes_es.es_l_state.ls_cert_state.dstate


def _with_gen_delegs(nes: Any, future: dict[Any, Any], gen: dict[Any, Any]) -> Any:
    es = nes.nes_es
    ls = es.es_l_state
    cs = ls.ls_cert_state
    ds = dataclasses.replace(cs.dstate, ds_future_gen_delegs=future, ds_gen_delegs=GenDelegs(gen))
    cs2 = dataclasses.replace(cs, conway_cert_d_state=ds)
    return dataclasses.replace(
        nes, nes_es=dataclasses.replace(es, es_l_state=dataclasses.replace(ls, ls_cert_state=cs2))
    )


def _pair(n: int) -> GenDelegPair:
    return GenDelegPair(KeyHash(bytes([0xA0 + n]) * 28), VRFVerKeyHash(bytes([0xB0 + n]) * 32))


def _fixed(epoch_size: int, **changes: Any) -> Any:
    return dataclasses.replace(
        globals_(), epoch_info=fixed_epoch_info(epoch_size, SlotLength(Fraction(1))), **changes
    )


# -- (*-) and getTheSlotOfNoReturn ------------------------------------------------------


def test_slot_minus_duration_saturates_at_zero() -> None:
    """``SlotNo s *- Duration d = SlotNo (if s > d then s - d else 0)`` (Slot.hs:63-64)."""
    assert slot_minus_duration(10, 3) == 7
    assert slot_minus_duration(3, 3) == 0
    assert slot_minus_duration(2, 3) == 0


def test_the_slot_of_no_return_is_two_stability_windows_before_the_next_epoch() -> None:
    g = _fixed(432_000, stability_window=129_600)
    assert get_the_slot_of_no_return(g, 0) == (0, 432_000 - 2 * 129_600, 1)
    assert get_the_slot_of_no_return(g, 431_999) == (0, 172_800, 1)
    assert get_the_slot_of_no_return(g, 432_000) == (1, 864_000 - 259_200, 2)


def test_the_slot_of_no_return_uses_the_stability_window_not_the_randomness_one() -> None:
    g = _fixed(1000, stability_window=100, randomness_stabilisation_window=300)
    assert get_the_slot_of_no_return(g, 5) == (0, 800, 1)


def test_the_devnet_slot_of_no_return_is_before_the_epoch_starts() -> None:
    """Epochs of 500 slots and a stability window of 300: two windows reach back into the
    previous epoch, so every slot of an epoch is past its point of no return.
    """
    g = devnet_globals(1349)
    assert g.stability_window == 300
    assert get_the_slot_of_no_return(g, 1000) == (2, 900, 3)
    assert get_the_slot_of_no_return(g, 1499) == (2, 900, 3)
    assert get_the_slot_of_no_return(g, 1500) == (3, 1400, 4)
    assert get_the_slot_of_no_return(devnet_globals(0), 0) == (0, 0, 1)  # saturates


def test_past_the_horizon_the_epoch_info_raises_as_in_haskell() -> None:
    """From a tip at 1349 the devnet's summary ends at slot 2000 (epoch 4): a tick to 2000
    needs ``epochInfoFirst 5``, which the 11.2.4 oracle's ``tick`` also fails with
    ``PastHorizon`` (called from ``getTheSlotOfNoReturn``, Tick.hs:150).
    """
    g = devnet_globals(1349)
    assert get_the_slot_of_no_return(g, 1999) == (3, 1400, 4)
    with pytest.raises(PastHorizonException):
        get_the_slot_of_no_return(g, 2000)


def test_the_slot_of_no_return_across_the_byron_to_shelley_epoch_size_change() -> None:
    """Preprod: Byron epochs of 21600 slots (k = 2160) until the Shelley hard fork at
    epoch 4, then epochs of 432000. The ``EpochInfo`` answers per era; nothing divides a
    slot by one epoch length. In the last Byron epoch the point of no return (the first
    Shelley slot less two Shelley stability windows) saturates at 0. The transitions are
    Haskell's preprod telescope (the frozen vector of ``test_epoch_info_preprod.py``).
    """
    ei = hfc_epoch_info(PREPROD, 10_000_000, preprod_transitions())
    g = dataclasses.replace(globals_(), epoch_info=ei, stability_window=129_600)
    assert ei.epoch_info_first(4) == 4 * 21_600
    assert get_the_slot_of_no_return(g, 4 * 21_600 - 1) == (3, 0, 4)
    first5 = 4 * 21_600 + 432_000
    assert get_the_slot_of_no_return(g, 4 * 21_600) == (4, first5 - 259_200, 5)
    assert get_the_slot_of_no_return(g, first5) == (5, first5 + 432_000 - 259_200, 6)


# -- adoptGenesisDelegs -----------------------------------------------------------------


def test_nothing_due_leaves_the_epoch_state_alone() -> None:
    nes = _with_gen_delegs(base_nes(), {FutureGenDeleg(10, kh(1)): _pair(1)}, {})
    assert adopt_genesis_delegs(nes.nes_es, 9) is nes.nes_es


def test_due_delegations_are_adopted_latest_per_key_and_replace_the_old() -> None:
    """``s <= slot`` is due; of one key's due delegations the latest slot wins
    (``latestPerGKey``); ``Map.union genDelegs' genDelegs`` keeps the old pairs of other
    keys and replaces the adopted keys' (Tick.hs:111-139).
    """
    future = {
        FutureGenDeleg(5, kh(1)): _pair(1),
        FutureGenDeleg(7, kh(1)): _pair(2),
        FutureGenDeleg(7, kh(2)): _pair(3),
        FutureGenDeleg(8, kh(3)): _pair(4),
    }
    nes = _with_gen_delegs(base_nes(), future, {kh(1): _pair(9), kh(4): _pair(8)})
    ds = _ds(dataclasses.replace(nes, nes_es=adopt_genesis_delegs(nes.nes_es, 7)))
    assert dict(ds.ds_gen_delegs.gen_delegs) == {kh(1): _pair(2), kh(2): _pair(3), kh(4): _pair(8)}
    assert dict(ds.ds_future_gen_delegs) == {FutureGenDeleg(8, kh(3)): _pair(4)}


# -- solidifyNextEpochPParams ----------------------------------------------------------


def _pp(nes: Any, **changes: Any) -> Any:
    return dataclasses.replace(_gov(nes).cgs_cur_pparams, **changes)


def test_solidify_waits_for_the_point_of_no_return() -> None:
    """Epochs of 1000 slots, window 100: the point of no return of epoch 0 is slot 800."""
    g = _fixed(1000, stability_window=100)
    nes = base_nes()
    pp = _pp(nes, cpp_max_b_h_size=1234)
    nes = _with_future(nes, PotentialPParamsUpdate(pp))
    assert solidify_next_epoch_pparams(g, nes, 799) == (0, nes)
    e, out = solidify_next_epoch_pparams(g, nes, 800)
    assert e == 0
    assert _gov(out).cgs_future_pparams == DefinitePParamsUpdate(pp)
    nothing = _with_future(nes, PotentialPParamsUpdate(None))
    assert _gov(solidify_next_epoch_pparams(g, nothing, 999)[1]).cgs_future_pparams == (
        NoPParamsUpdate()
    )


@pytest.mark.parametrize("future", [NoPParamsUpdate(), "definite"])
def test_solidify_leaves_a_settled_update_alone(future: Any) -> None:
    nes = base_nes()
    if future == "definite":
        future = DefinitePParamsUpdate(_pp(nes, cpp_max_b_h_size=1))
    nes = _with_future(nes, future)
    assert solidify_next_epoch_pparams(_fixed(1000, stability_window=100), nes, 900)[1] is nes


# -- RUPD -------------------------------------------------------------------------------


def test_determine_reward_timing() -> None:
    """``currentSlot > endSlot`` first, then ``<= startAfterSlot`` (Rupd.hs:101-105)."""
    assert determine_reward_timing(10, 10, 20) is RewardTiming.TOO_EARLY
    assert determine_reward_timing(11, 10, 20) is RewardTiming.JUST_RIGHT
    assert determine_reward_timing(20, 10, 20) is RewardTiming.JUST_RIGHT
    assert determine_reward_timing(21, 10, 20) is RewardTiming.TOO_LATE
    assert determine_reward_timing(5, 10, 3) is RewardTiming.TOO_LATE


COMPLETE = Complete(None)  # type: ignore[arg-type]
PULSING = Pulsing(None, None)  # type: ignore[arg-type]


def _rupd(ru: Any, slot: int) -> Any:
    g = _fixed(1000, randomness_stabilisation_window=300)  # too early up to 300, late from 601
    env = RupdEnv(BlocksMade({}), base_nes().nes_es)
    return rupd_transition(g, env, ru, slot)


@pytest.mark.parametrize("ru", [None, COMPLETE, PULSING])
def test_too_early_is_no_update_whatever_was_there(ru: Any) -> None:
    """``RewardsTooEarly -> pure SNothing`` (Rupd.hs:122-123), also for a ``Complete``."""
    assert _rupd(ru, 1300) is None
    assert _rupd(ru, 1000) is None


@pytest.mark.parametrize("slot", [301, 600, 601, 999])
def test_a_complete_update_is_kept_past_the_window(slot: int) -> None:
    assert _rupd(COMPLETE, slot) is COMPLETE


class _Phases:
    """Stand-ins for ``startStep``/``pulseStep``/``completeStep`` that record the calls."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from vibe.cardano.ledger.eras.shelley import pulsing_reward

        self.calls: list[tuple[Any, ...]] = []
        self.started = Pulsing("started", None)  # type: ignore[arg-type]
        self.pulsed = Pulsing("pulsed", None)  # type: ignore[arg-type]
        self.done = Complete("done")  # type: ignore[arg-type]
        monkeypatch.setattr(pulsing_reward, "start_step", self.start)
        monkeypatch.setattr(pulsing_reward, "pulse_step", self.pulse)
        monkeypatch.setattr(pulsing_reward, "complete_step", self.complete)

    def start(self, *args: Any) -> Any:
        self.calls.append(("start", *args))
        return self.started

    def pulse(self, p: Any) -> Any:
        self.calls.append(("pulse", p))
        return self.pulsed, {"pulse": 1}

    def complete(self, p: Any) -> Any:
        self.calls.append(("complete", p))
        return self.done, {"complete": 1}


def _rupd_told(ru: Any, slot: int) -> tuple[Any, list[Any]]:
    g = _fixed(1000, randomness_stabilisation_window=300)
    env = RupdEnv(BlocksMade({kh(3): 2}), base_nes().nes_es)
    told: list[Any] = []
    return rupd_transition(g, env, ru, slot, told.append), told


@pytest.mark.parametrize("slot", [301, 600])
def test_just_right_starts_the_pulser_without_an_event(
    monkeypatch: pytest.MonkeyPatch, slot: int
) -> None:
    """``SNothing -> (pure . SJust) (startStep slotsPerEpoch b es maxsupply asc k)``
    (Rupd.hs:127-130): the epoch's size, ``nesBprev``, ``nesEs``, ``maxLovelaceSupply``,
    the coefficient and ``k`` of the globals.
    """
    ph = _Phases(monkeypatch)
    out, told = _rupd_told(None, slot)
    assert out is ph.started and told == []
    [(name, spe, b, es, ms, asc, k)] = ph.calls
    g = _fixed(1000, randomness_stabilisation_window=300)
    assert (name, spe, b) == ("start", 1000, BlocksMade({kh(3): 2}))
    assert es == base_nes().nes_es
    assert (ms.un_coin, asc, k) == (
        g.max_lovelace_supply,
        g.active_slot_coeff,
        g.security_parameter,
    )


@pytest.mark.parametrize("slot", [301, 600])
def test_just_right_pulses_a_pulsing_update_and_tells_the_next_epoch(
    monkeypatch: pytest.MonkeyPatch, slot: int
) -> None:
    """``SJust p@(Pulsing _ _) -> pulseStep p; tellRupd (RupdEvent (succ e) event)``
    (Rupd.hs:131-135); the slot is in epoch 0, so the event is for epoch 1.
    """
    ph = _Phases(monkeypatch)
    out, told = _rupd_told(PULSING, slot)
    assert out is ph.pulsed and ph.calls == [("pulse", PULSING)]
    assert told == [RupdEvent(1, {"pulse": 1})]


@pytest.mark.parametrize("slot", [601, 999])
def test_too_late_completes_what_was_started(monkeypatch: pytest.MonkeyPatch, slot: int) -> None:
    """``SJust p@(Pulsing _ _) -> completeStep p`` (Rupd.hs:147-151)."""
    ph = _Phases(monkeypatch)
    out, told = _rupd_told(PULSING, slot)
    assert out is ph.done and ph.calls == [("complete", PULSING)]
    assert told == [RupdEvent(1, {"complete": 1})]


@pytest.mark.parametrize("slot", [601, 999])
def test_too_late_with_nothing_started_starts_then_completes(
    monkeypatch: pytest.MonkeyPatch, slot: int
) -> None:
    """``SNothing -> let pulser = startStep ..; completeStep pulser`` (Rupd.hs:141-146)."""
    ph = _Phases(monkeypatch)
    out, told = _rupd_told(None, slot)
    assert out is ph.done
    assert [c[0] for c in ph.calls] == ["start", "complete"]
    assert ph.calls[1] == ("complete", ph.started)
    assert told == [RupdEvent(1, {"complete": 1})]


def test_an_empty_reward_event_is_not_told(monkeypatch: pytest.MonkeyPatch) -> None:
    """``tellRupd _ (RupdEvent _ m) | Map.null m = pure ()`` (Rupd.hs:94-95)."""
    from vibe.cardano.ledger.eras.shelley import pulsing_reward

    _Phases(monkeypatch)
    monkeypatch.setattr(pulsing_reward, "pulse_step", lambda p: (p, {}))
    out, told = _rupd_told(PULSING, 400)
    assert out is PULSING and told == []


# -- TICK -------------------------------------------------------------------------------


class _Seen:
    newepoch: list[Any] = []
    rupd: list[Any] = []


class _FakeNewEpoch(STS):
    name = "NEWEPOCH"

    @classmethod
    def transition_rules(cls) -> Any:
        def rule(r: Rule) -> Any:
            ctx = r.judgment_context()
            _Seen.newepoch.append((ctx.state, ctx.signal))
            r.tell_event("newepoch")
            return dataclasses.replace(
                ctx.state, nes_bprev=BlocksMade({kh(7): 1}), nes_ru=COMPLETE
            )

        return (rule,)


class _FakeRupd(STS):
    name = "RUPD"

    @classmethod
    def transition_rules(cls) -> Any:
        def rule(r: Rule) -> Any:
            ctx = r.judgment_context()
            _Seen.rupd.append((ctx.env, ctx.state, ctx.signal))
            r.tell_event("rupd")
            return None

        return (rule,)


class _PluggedTick(TICK):
    newepoch = _FakeNewEpoch
    rupd = _FakeRupd


def test_tick_runs_solidify_newepoch_adopt_then_rupd_with_the_input_state() -> None:
    """``bheadTransition``: NEWEPOCH gets the solidified state and the slot's epoch; the
    genesis delegations are adopted on NEWEPOCH's result; RUPD gets ``RupdEnv bprev es``
    of the *input* state, NEWEPOCH's ``nesRu`` and the slot (Tick.hs:244-278). Events
    are wrapped in ``TickNewEpochEvent`` / ``TickRupdEvent``.
    """
    _Seen.newepoch.clear()
    _Seen.rupd.clear()
    g = _fixed(1000, stability_window=100)
    nes0 = base_nes()
    pp = _pp(nes0, cpp_max_b_h_size=4321)
    nes0 = _with_gen_delegs(
        _with_future(nes0, PotentialPParamsUpdate(pp)), {FutureGenDeleg(1500, kh(1)): _pair(1)}, {}
    )
    res = apply_sts_opts_result(
        _PluggedTick,
        ApplySTSOpts(GLOBAL_ASSERTION_POLICY, VALIDATE_NONE, EventPolicy.EVENT_POLICY_RETURN),
        TRC((), nes0, 1800),
        g,
    )
    [(ne_state, ne_epoch)] = _Seen.newepoch
    assert ne_epoch == 1
    assert _gov(ne_state).cgs_future_pparams == DefinitePParamsUpdate(pp)
    [(env, ru, slot)] = _Seen.rupd
    assert env == RupdEnv(nes0.nes_bprev, nes0.nes_es)  # not NEWEPOCH's bprev
    assert (ru, slot) == (COMPLETE, 1800)
    assert res.state.nes_ru is None
    assert res.state.nes_bprev == BlocksMade({kh(7): 1})
    assert dict(_ds(res.state).ds_gen_delegs.gen_delegs) == {kh(1): _pair(1)}
    assert res.events == (TickNewEpochEvent("newepoch"), TickRupdEvent("rupd"))


def test_the_default_sub_rules_are_conways_newepoch_and_rupd() -> None:
    from vibe.cardano.ledger.eras.conway.rules.new_epoch import NEWEPOCH

    assert TICK.newepoch_rule() is NEWEPOCH
    assert TICK.rupd_rule() is RUPD


def test_apply_tick_inside_the_epoch_before_the_reward_window() -> None:
    """Conway's NEWEPOCH outside the boundary pulses the DRep pulser and re-predicts the
    parameters; RUPD is too early; no events. ``applyTickNoEvents`` is its state.
    """
    g = devnet_globals(0)
    nes = base_nes()
    out, events = apply_tick(EventPolicy.EVENT_POLICY_RETURN, g, nes, 400)
    assert events == ()
    assert out.nes_el == nes.nes_el and out.nes_ru is None and out.nes_pd == nes.nes_pd
    again = apply_tick_no_events(g, nes, 400)
    assert again.nes_es.es_l_state.ls_cert_state == out.nes_es.es_l_state.ls_cert_state
    assert _gov(again).cgs_cur_pparams == _gov(out).cgs_cur_pparams


def test_apply_tick_in_the_reward_window_starts_the_reward_pulser() -> None:
    """The devnet's first slot past ``epochInfoFirst 0 + sr`` (400): RUPD runs ``startStep``
    on the pre-tick ``nesBprev``/``nesEs`` (an empty genesis: no blocks, no delegators).
    """
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.eras.shelley.pulsing_reward import start_step

    g = devnet_globals(0)
    nes = base_nes()
    out = apply_tick_no_events(g, nes, 401)
    assert isinstance(out.nes_ru, Pulsing)
    expect = start_step(
        g.epoch_info.epoch_info_size(0),
        nes.nes_bprev,
        nes.nes_es,
        Coin(g.max_lovelace_supply),
        g.active_slot_coeff,
        g.security_parameter,
    )
    assert out.nes_ru == expect
    assert out.nes_ru.pulser.pulse_size == 1 and len(out.nes_ru.pulser.balance) == 0


# -- TICKF ------------------------------------------------------------------------------


def _marked(nes: Any) -> tuple[Any, PoolDistr]:
    """``nes`` whose mark snapshot's ``PoolDistr`` differs from ``nesPd``."""
    from vibe.cardano.ledger.core.base_types import unsafe_non_zero
    from vibe.cardano.ledger.core.coin import Coin, CompactCoin
    from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake

    ips = IndividualPoolStake(Fraction(1), CompactCoin(7), VRFVerKeyHash(b"\x05" * 32), None)
    pd = PoolDistr({kh(5): ips}, unsafe_non_zero(Coin(7)))
    ss = dataclasses.replace(nes.nes_es.es_snapshots, ss_stake_mark_pool_distr=pd)
    return dataclasses.replace(nes, nes_es=dataclasses.replace(nes.nes_es, es_snapshots=ss)), pd


def test_tickf_inside_the_epoch_only_solidifies() -> None:
    g = _fixed(1000, stability_window=100)
    nes, _pd = _marked(base_nes())
    pp = _pp(nes, cpp_max_b_h_size=99)
    nes = _with_future(nes, PotentialPParamsUpdate(pp))
    out = tickf_transition(g, nes, 950)
    assert _gov(out).cgs_future_pparams == DefinitePParamsUpdate(pp)
    assert out.nes_pd == nes.nes_pd and _gov(out).cgs_cur_pparams == _gov(nes).cgs_cur_pparams
    assert tickf_transition(g, nes, 100) is nes


def test_tickf_at_the_next_epoch_rotates_the_parameters_and_installs_the_mark() -> None:
    """``nesPd = ssStakeMarkPoolDistr``, ``cur = nextEpochPParams``, ``prev = cur``,
    ``future = NoPParamsUpdate``; ``nesEL`` and the rest untouched (Tickf.hs:50-66).
    """
    g = _fixed(1000, stability_window=100)
    nes, pd = _marked(base_nes())
    old = _gov(nes).cgs_cur_pparams
    pp = _pp(nes, cpp_max_b_h_size=99)
    nes = _with_future(nes, DefinitePParamsUpdate(pp))
    # An old ``prev`` unlike ``cur``, so ``prev = cur`` is distinguishable from keeping it.
    old_prev = _pp(nes, cpp_max_b_h_size=77)
    nes = with_ledger(nes, gov=dataclasses.replace(_gov(nes), cgs_prev_pparams=old_prev))
    assert old_prev != old
    out = apply_sts(TICKF, TRC((), nes, 1000), g)
    gov = _gov(out)
    assert (gov.cgs_cur_pparams, gov.cgs_prev_pparams) == (pp, old)
    assert gov.cgs_future_pparams == NoPParamsUpdate()
    assert out.nes_pd == pd and out.nes_el == nes.nes_el
    assert out.nes_es.es_snapshots == nes.nes_es.es_snapshots
    assert out.nes_es.es_l_state.ls_cert_state == nes.nes_es.es_l_state.ls_cert_state
    f = future_forecast(g, 1000, nes)
    assert (f.bf_pool_distr, f.bf_max_block_header_size) == (pd, 99)


def test_tickf_drops_a_potential_update_not_yet_solid_at_the_new_epochs_slot() -> None:
    """Solidifying looks at the *signal's* epoch: slot 1000 is before epoch 1's point of
    no return (1800), so a potential update is not solidified, ``nextEpochPParams`` keeps
    the current parameters and ``future`` becomes ``NoPParamsUpdate`` (Tickf.hs:42, :62-66).
    """
    g = _fixed(1000, stability_window=100)
    nes = base_nes()
    old = _gov(nes).cgs_cur_pparams
    nes = _with_future(nes, PotentialPParamsUpdate(_pp(nes, cpp_max_b_h_size=99)))
    gov = _gov(tickf_transition(g, nes, 1000))
    assert (gov.cgs_cur_pparams, gov.cgs_prev_pparams) == (old, old)
    assert gov.cgs_future_pparams == NoPParamsUpdate()


def test_tickf_two_epochs_ahead_is_not_the_boundary() -> None:
    g = _fixed(1000, stability_window=100)
    nes, _pd = _marked(base_nes())
    assert tickf_transition(g, nes, 2000) == nes
