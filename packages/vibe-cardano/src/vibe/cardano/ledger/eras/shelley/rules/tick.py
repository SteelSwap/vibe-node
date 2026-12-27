"""The TICK rule: bring a ``NewEpochState`` to a slot, crossing an epoch boundary if due.

Consensus ticks the ledger once before each block (``applyChainTick``, through
``applyTick``): TICK solidifies next epoch's parameters once the slot is at or past
the point of no return, runs NEWEPOCH with the slot's epoch, adopts the genesis
delegations that are due, then runs RUPD, the reward-update step. Conway uses this
rule unchanged (``type instance EraRule "TICK" ConwayEra = Shelley.TICK ConwayEra``)
with its own NEWEPOCH; RUPD is Shelley's.

The sub-rules are class attributes of :class:`TICK`, so an era (or a later module)
plugs in its own: :attr:`TICK.newepoch` is Conway's NEWEPOCH
(``eras.conway.rules.new_epoch``) and :attr:`TICK.rupd` is :class:`RUPD`, the whole
rule with the reward pulser (``eras.shelley.rules.rupd``, M7.4.15b; its names are
re-exported here). Nothing on the live node's accept/reject path calls this module
before checkpoint C2.

Haskell (cardano-ledger 8af7a3a9):

* ``Cardano.Ledger.Shelley.Rules.Tick``
  (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Tick.hs):
  ``ShelleyTickEvent`` :66-68, the ``STS`` instance :85-109, ``adoptGenesisDelegs``
  :111-139, ``solidifyNextEpochPParams`` :141-156, ``validatingTickTransition``
  :158-181, ``bheadTransition`` :244-278, the ``Embed`` instances :280-297;
* ``Cardano.Ledger.Shelley.Rules.Rupd``: ``eras.shelley.rules.rupd``;
* ``Cardano.Ledger.Slot.getTheSlotOfNoReturn`` (``ledger.core.slot``);
* Conway: ``EraRule "TICK"``/``"RUPD"`` = Shelley's
  (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Era.hs:251, :247).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core.keys import GenDelegPair, GenDelegs
from vibe.cardano.ledger.core.slot import get_the_slot_of_no_return
from vibe.cardano.ledger.eras.shelley.rules.rupd import (
    RUPD,
    RewardTiming,
    RupdEnv,
    RupdEvent,
    determine_reward_timing,
    rupd_transition,
)
from vibe.cardano.ledger.small_steps import STS, TRC, Rule

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals
    from vibe.cardano.ledger.core.state.cert_state import FutureGenDeleg
    from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState, NewEpochState

__all__ = [
    "RUPD",
    "TICK",
    "RewardTiming",
    "RupdEnv",
    "RupdEvent",
    "TickNewEpochEvent",
    "TickRupdEvent",
    "adopt_genesis_delegs",
    "determine_reward_timing",
    "rupd_transition",
    "solidify_next_epoch_pparams",
    "validating_tick_transition",
]

# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TickNewEpochEvent:
    """``TickNewEpochEvent (Event (EraRule "NEWEPOCH" era))`` (Tick.hs:67)."""

    event: Any


@dataclass(frozen=True, slots=True)
class TickRupdEvent:
    """``TickRupdEvent (Event (EraRule "RUPD" era))`` (Tick.hs:68)."""

    event: Any


# ---------------------------------------------------------------------------
# adoptGenesisDelegs, solidifyNextEpochPParams
# ---------------------------------------------------------------------------


def adopt_genesis_delegs(es: EpochState, slot: int) -> EpochState:
    """Adopt every future genesis delegation whose slot is at or before ``slot``.

    ``(curr, fGenDelegs') = Map.partitionWithKey (\\(FutureGenDeleg s _) _ -> s <=
    slot) fGenDelegs``; of ``curr`` the delegation with the latest slot per genesis key
    wins (``latestPerGKey``; the keys are unique per ``(slot, key)``, so the fold order
    does not matter); ``dsGenDelegs = genDelegs' `Map.union` genDelegs`` (left-biased:
    the adopted ones replace the old). Runs on every tick, not only at the boundary.
    With nothing due the state is returned unchanged.

    Haskell: Cardano.Ledger.Shelley.Rules.Tick.adoptGenesisDelegs (Tick.hs:111-139).
    """
    ls = es.es_l_state
    dp = ls.ls_cert_state
    ds = dp.dstate
    f_gen_delegs: Mapping[FutureGenDeleg, GenDelegPair] = ds.ds_future_gen_delegs
    curr = [(k, v) for k, v in f_gen_delegs.items() if k.f_gen_deleg_slot <= slot]
    if not curr:
        return es
    rest = {k: v for k, v in f_gen_delegs.items() if k.f_gen_deleg_slot > slot}
    latest: dict[KeyHash, tuple[int, GenDelegPair]] = {}
    for k, delegate in curr:  # latestPerGKey
        s, gkh = k.f_gen_deleg_slot, k.f_gen_deleg_gen_key_hash
        t = latest.get(gkh)
        if t is None or s > t[0]:
            latest[gkh] = (s, delegate)
    adopted = {gkh: d for gkh, (_s, d) in latest.items()}
    gen_delegs = {**ds.ds_gen_delegs.gen_delegs, **adopted}  # Map.union genDelegs' genDelegs
    ds2 = dataclasses.replace(ds, ds_future_gen_delegs=rest, ds_gen_delegs=GenDelegs(gen_delegs))
    return dataclasses.replace(
        es, es_l_state=dataclasses.replace(ls, ls_cert_state=_with_dstate(dp, ds2))
    )


def _with_dstate(dp: Any, ds: Any) -> Any:
    """``dp & certDStateL .~ ds`` for the Conway and the Shelley cert state."""
    if hasattr(dp, "conway_cert_d_state"):
        return dataclasses.replace(dp, conway_cert_d_state=ds)
    if hasattr(dp, "shelley_cert_d_state"):
        return dataclasses.replace(dp, shelley_cert_d_state=ds)
    raise TypeError(f"not a cert state: {type(dp).__name__}")


def solidify_next_epoch_pparams(
    globals_: Globals, nes: NewEpochState, slot: int
) -> tuple[int, NewEpochState]:
    """``(curEpochNo, nes')``: at or past the point of no return, next epoch's
    parameters are fixed (``solidifyFuturePParams``: a potential update becomes a
    definite one, or no update).

    ``(curEpochNo, slotOfNoReturn, _) <- getTheSlotOfNoReturn slot``; ``slot <
    slotOfNoReturn`` leaves ``nes`` alone, otherwise ``newEpochStateGovStateL .
    futurePParamsGovStateL %~ solidifyFuturePParams``. ``NoPParamsUpdate`` and
    ``DefinitePParamsUpdate`` are fixed points, so only a potential update changes the
    state (and only that case needs the typed gov state).

    Haskell: Cardano.Ledger.Shelley.Rules.Tick.solidifyNextEpochPParams (Tick.hs:141-156).
    """
    from vibe.cardano.ledger.core.state.governance import solidify_future_pparams
    from vibe.cardano.ledger.eras.shelley.ledger_state import future_pparams_epoch_state

    cur_epoch_no, slot_of_no_return, _ = get_the_slot_of_no_return(globals_, slot)
    if slot < slot_of_no_return:
        return cur_epoch_no, nes
    future = future_pparams_epoch_state(nes.nes_es)
    solid = solidify_future_pparams(future)
    if solid is future:
        return cur_epoch_no, nes
    return cur_epoch_no, _with_future_pparams(nes, solid)


def _with_future_pparams(nes: NewEpochState, future: Any) -> NewEpochState:
    """``nes & newEpochStateGovStateL . futurePParamsGovStateL .~ future``.

    An undecoded or store-held gov state is set through its typed Conway view
    (``typed_conway_gov_state``, M7.4.3), as ``future_pparams_epoch_state`` read it as
    Conway's; the result holds the typed record.
    """
    es = nes.nes_es
    ls = es.es_l_state
    us = ls.ls_utxo_state
    gov = us.utxos_gov_state
    if hasattr(gov, "sgs_future_pparams"):
        gov2 = dataclasses.replace(gov, sgs_future_pparams=future)
    else:
        from vibe.cardano.ledger.eras.conway.governance.state import typed_conway_gov_state

        gov2 = dataclasses.replace(typed_conway_gov_state(gov), cgs_future_pparams=future)
    us2 = dataclasses.replace(us, utxos_gov_state=gov2)
    ls2 = dataclasses.replace(ls, ls_utxo_state=us2)
    return dataclasses.replace(nes, nes_es=dataclasses.replace(es, es_l_state=ls2))


# ---------------------------------------------------------------------------
# TICK
# ---------------------------------------------------------------------------


def validating_tick_transition(
    r: Rule, newepoch: type[STS], nes0: NewEpochState, slot: int
) -> NewEpochState:
    """Solidify, NEWEPOCH with the slot's epoch, then adopt the due genesis delegations.

    ``(curEpochNo, nes) <- liftSTS $ solidifyNextEpochPParams nes0 slot``; ``nes' <- trans
    @(EraRule "NEWEPOCH" era) $ TRC ((), nes, curEpochNo)``; ``nes' {nesEs =
    adoptGenesisDelegs (nesEs nes') slot}``.

    Haskell: Cardano.Ledger.Shelley.Rules.Tick.validatingTickTransition (Tick.hs:158-181).
    """
    globals_ = r.lift_sts(lambda g: g)
    cur_epoch_no, nes = solidify_next_epoch_pparams(globals_, nes0, slot)
    nes1 = r.trans(newepoch, TRC((), nes, cur_epoch_no))
    return dataclasses.replace(nes1, nes_es=adopt_genesis_delegs(nes1.nes_es, slot))


def bhead_transition(r: Rule, tick: type[TICK] | None = None) -> NewEpochState:
    """TICK's one transition: :func:`validating_tick_transition`, then RUPD.

    ``ru'' <- trans @(EraRule "RUPD" era) $ TRC (RupdEnv bprev es, nesRu nes1, slot)``
    with ``bprev`` and ``es`` from the *input* state ``nes0``, and ``nes1 {nesRu =
    ru''}``. Haskell forces the new mark snapshot and its ``PoolDistr`` here
    (Tick.hs:264-271); vibe's values are never lazy, so there is nothing to force.
    ``tick`` is the running TICK class (its sub-rules; :class:`TICK` by default).

    Haskell: Cardano.Ledger.Shelley.Rules.Tick.bheadTransition (Tick.hs:244-278).
    """
    ctx = r.judgment_context()
    nes0, slot = ctx.state, ctx.signal
    tick = TICK if tick is None else tick
    nes1 = validating_tick_transition(r, tick.newepoch_rule(), nes0, slot)
    ru2 = r.trans(tick.rupd_rule(), TRC(RupdEnv(nes0.nes_bprev, nes0.nes_es), nes1.nes_ru, slot))
    return dataclasses.replace(nes1, nes_ru=ru2)


class TICK(STS):
    """``instance STS (TICK era)`` (Tick.hs:85-109), for Conway.

    Environment ``()``; state :class:`NewEpochState`; signal ``SlotNo``; ``BaseM``
    ``ShelleyBase`` (pass the ``Globals`` as ``base``); ``PredicateFailure`` ``Void``;
    events :class:`TickNewEpochEvent` and :class:`TickRupdEvent` (the ``Embed``
    instances, Tick.hs:280-297). ``initialRules = []``.

    The sub-rules are pluggable: :meth:`newepoch_rule` (``EraRule "NEWEPOCH"``,
    Conway's) and :meth:`rupd_rule` (``EraRule "RUPD"``, :class:`RUPD`). A subclass
    overrides :attr:`newepoch` / :attr:`rupd`.
    """

    name = "TICK"
    #: ``EraRule "NEWEPOCH" era``; ``None`` means Conway's (imported on first use).
    newepoch: ClassVar[type[STS] | None] = None
    #: ``EraRule "RUPD" era``.
    rupd: ClassVar[type[STS]] = RUPD

    @classmethod
    def newepoch_rule(cls) -> type[STS]:
        """``EraRule "NEWEPOCH" era``: :attr:`newepoch`, else Conway's NEWEPOCH."""
        if cls.newepoch is not None:
            return cls.newepoch
        from vibe.cardano.ledger.eras.conway.rules.new_epoch import NEWEPOCH

        return NEWEPOCH

    @classmethod
    def rupd_rule(cls) -> type[STS]:
        """``EraRule "RUPD" era``."""
        return cls.rupd

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``transitionRules = [bheadTransition]``, with this class's sub-rules."""
        return (lambda r: bhead_transition(r, cls),)

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        """``wrapFailed = \\case {}``: NEWEPOCH and RUPD never fail (``Void``)."""
        if sub is cls.newepoch_rule() or sub is cls.rupd_rule():
            raise TypeError(f"{sub.name} never fails (Void): {failure!r}")
        return super().wrap_failed(sub, failure)

    @classmethod
    def wrap_event(cls, sub: type[STS], event: Any) -> Any:
        """``wrapEvent = TickNewEpochEvent`` / ``TickRupdEvent``."""
        if sub is cls.newepoch_rule():
            return TickNewEpochEvent(event)
        if sub is cls.rupd_rule():
            return TickRupdEvent(event)
        return super().wrap_event(sub, event)
