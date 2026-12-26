"""The leader-election stake distribution step of Conway's NEWEPOCH rule (``nesPd``).

At an epoch boundary NEWEPOCH applies the reward update (``es1``), runs EPOCH
(``es2``: SNAP, POOLREAP, governance, HARDFORK) and then installs a new ``nesPd``:
``pd' = ssStakeMarkPoolDistr (esSnapshots es0)``, the mark snapshot's ``PoolDistr``
*before* EPOCH ran. Shelley's NEWEPOCH explains why that equals the spec's
``calculatePoolDistr (ssStakeSet (esSnapshots es'''))``: SNAP rotates the old mark
into the set position, RUPD and MIR do not touch the snapshots, and
``ssStakeMarkPoolDistr`` is ``calculatePoolDistr`` of that mark, memoised at the
previous boundary (ADR-7). Consensus reads ``nesPd`` as the ledger view's
``plvPoolDistr`` (M7.3.11b); forecasting beyond the tip is M7.4.24's.

The rest of NEWEPOCH (M7.4.23a): :func:`update_rewards` (the reward update ``es1``)
and :func:`new_epoch_transition`, the rule itself, with :class:`NEWEPOCH` its ``STS``
instance. Outside the boundary (``eNo /= succ eL``, which a jump of two or more epochs
also takes) it pulses the DRep pulser once and re-predicts next epoch's parameters
(``predictFuturePParams``, lazily). At the boundary it applies the reward update
(``nesRu``: none, ``Complete``, or ``Pulsing``, which is completed first with the reward
pulser's ``completeRupd``, M7.4.15b), runs EPOCH
(``rules.epoch.epoch_transition``) and builds the result with the two functions above.
The gov state must be the typed ``ConwayGovState``; an undecoded or store-held one
raises ``NotImplementedError("m7.4.3-conway-gov-types")`` (the caller types it first,
e.g. ``consensus.shelley.snapshot_codec.with_typed_gov_state``). Nothing on the live
node's accept/reject path calls this module before checkpoint C2.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Conway.Rules.NewEpoch.newEpochTransition``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/NewEpoch.hs:133-188;
the branch on ``eNo /= succ eL`` :161, the ``pd'`` binding :178, the result record
:180-188), ``updateRewards`` (NewEpoch.hs:198-212), and Shelley's
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/NewEpoch.hs:169-194,
the equivalence comment :170-185).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from vibe.cardano.ledger.core.base_types import BlocksMade
from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState, NewEpochState
from vibe.cardano.ledger.small_steps import STS, Rule

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals
    from vibe.cardano.ledger.eras.conway.governance.state import ConwayGovState
    from vibe.cardano.ledger.eras.shelley.reward_update import RewardUpdate

__all__ = [
    "NEWEPOCH",
    "new_epoch_boundary_state",
    "new_epoch_pool_distr",
    "new_epoch_transition",
    "update_rewards",
]

#: A gov state that is not the typed ``ConwayGovState`` (undecoded, or store-held).
_GOV_TYPES_OWNER = "m7.4.3-conway-gov-types"


def new_epoch_pool_distr(es0: EpochState) -> PoolDistr:
    """``pd' = ssStakeMarkPoolDistr (esSnapshots es0)`` (NewEpoch.hs:178).

    ``es0`` is the ``NewEpochState``'s epoch state before the reward update and the
    EPOCH rule: its mark is the one SNAP took at the previous boundary.
    """
    return es0.es_snapshots.ss_stake_mark_pool_distr


def new_epoch_boundary_state(
    nes: NewEpochState, e_no: int, es0: EpochState, es2: EpochState
) -> NewEpochState:
    """The boundary branch's result (NewEpoch.hs:180-188).

    ``nes { nesEL = eNo, nesBprev = bcur, nesBcur = BlocksMade mempty, nesEs = es2,
    nesRu = SNothing, nesPd = pd' }``, with ``pd'`` from :func:`new_epoch_pool_distr`
    of ``es0`` (``nesEs nes`` before the reward update) and ``es2`` the EPOCH rule's
    result.
    """
    return dataclasses.replace(
        nes,
        nes_el=e_no,
        nes_bprev=nes.nes_bcur,
        nes_bcur=BlocksMade({}),
        nes_es=es2,
        nes_ru=None,
        nes_pd=new_epoch_pool_distr(es0),
    )


def update_rewards(es: EpochState, e_no: int, ru: RewardUpdate) -> EpochState:
    """Apply a complete reward update at the boundary into epoch ``e_no``.

    ``fst (applyRUpdFiltered ru es)`` (``eras.shelley.incremental_stake``); the
    ``assert`` that ``dt + dr + sumRewards + df`` is zero is compiled out of release
    builds (the oracle is built with ``-asserts``) and is skipped. ``e_no`` only tags
    Haskell's ``RestrainedRewards``/``TotalRewardEvent`` events, which are not state.

    Haskell: Cardano.Ledger.Conway.Rules.NewEpoch.updateRewards (NewEpoch.hs:198-212).
    """
    from vibe.cardano.ledger.eras.shelley.incremental_stake import apply_r_upd_filtered

    # updateRewards es e ru'@(RewardUpdate dt dr rs_ df _): the assert (:204-206) is
    # inert in release builds; the events (:208-211) are not state.
    es2, _filtered = apply_r_upd_filtered(ru, es)
    return es2


def new_epoch_transition(globals_: Globals, nes: NewEpochState, e_no: int) -> NewEpochState:
    """NEWEPOCH on ``nes`` with signal ``e_no`` (``epochInfoEpoch`` of the tick's slot).

    If ``e_no != nes.nes_el + 1`` (any epoch other than the next, so a jump of two or
    more takes this branch too): one ``pulseDRepPulsingState`` and
    ``predictFuturePParams``, nothing else. Otherwise: ``es1`` is ``nesEs`` (``nesRu``
    ``None``), :func:`update_rewards` of a ``Complete`` update, or, for ``Pulsing``,
    :func:`update_rewards` of ``completeRupd`` of it (the rest of the delegators
    rewarded now, ``pulsing_reward.complete_rupd``); then
    ``es2 = epoch_transition(globals_, es1, e_no)`` and
    :func:`new_epoch_boundary_state` ``(nes, e_no, es0, es2)``. The input is not
    modified.

    ``globals_`` is the rule's ``BaseM`` (``ShelleyBase``), passed on to EPOCH. EPOCH is
    called as a function: its ``PredicateFailure`` is ``Void``, so ``trans`` cannot fail.
    The ``TotalAdaPotsEvent``/``DeltaRewardEvent`` events (the latter carries
    ``completeRupd``'s reward event) are not state and are not produced.

    Haskell: Cardano.Ledger.Conway.Rules.NewEpoch.newEpochTransition (NewEpoch.hs:133-188).
    """
    from vibe.cardano.ledger.eras.conway.rules import epoch as epoch_rule
    from vibe.cardano.ledger.eras.shelley.reward_update import Complete, Pulsing

    # TRC (_, nes@(NewEpochState eL _ bcur es0 ru _ _), eNo)
    e_l, es0, ru = nes.nes_el, nes.nes_es, nes.nes_ru
    gov0 = _typed_gov_state(es0)
    if e_no != e_l + 1:  # eNo /= succ eL (:161)
        return _with_gov_state(nes, _non_boundary_gov_state(gov0))
    # es1 <- case ru of (:168-174)
    if ru is None:
        es1 = es0
    elif isinstance(ru, Pulsing):
        # SJust p@(Pulsing _ _) -> (ans, event) <- liftSTS (completeRupd p); tellReward
        # (DeltaRewardEvent ..); updateRewards es0 eNo ans (:170-173)
        from vibe.cardano.ledger.eras.shelley.pulsing_reward import complete_rupd

        ans, _event = complete_rupd(ru)
        es1 = update_rewards(es0, e_no, ans)
    elif isinstance(ru, Complete):
        es1 = update_rewards(es0, e_no, ru.reward_update)
    else:
        raise TypeError(f"nesRu: not a PulsingRewUpdate: {type(ru).__name__}")
    # es2 <- trans @(EraRule "EPOCH" era) $ TRC ((), es1, eNo) (:175)
    es2 = epoch_rule.epoch_transition(globals_, es1, e_no)
    # pd' = ssStakeMarkPoolDistr (esSnapshots es0) (:178), and the result (:180-188)
    return new_epoch_boundary_state(nes, e_no, es0, es2)


def _typed_gov_state(es: EpochState) -> ConwayGovState:
    """The epoch state's gov state, which must be the typed ``ConwayGovState``.

    The ``NewEpochState`` codec holds it undecoded (``UndecodedGovState``) or, on the
    state store, as a ``StoredPulserGovState``; neither has the pulser or the proposals
    as values, so this raises the owner's ``NotImplementedError`` before any work.
    """
    gov = es.es_l_state.ls_utxo_state.utxos_gov_state
    if not hasattr(gov, "cgs_drep_pulsing_state"):
        raise NotImplementedError(_GOV_TYPES_OWNER)
    return gov


def _non_boundary_gov_state(gov: ConwayGovState) -> ConwayGovState:
    """``newEpochStateDRepPulsingStateL %~ pulseDRepPulsingState``, then
    ``newEpochStateGovStateL %~ predictFuturePParams`` (NewEpoch.hs:162-166).

    The prediction's thunk reads the pulser *after* the pulse.
    """
    from vibe.cardano.ledger.eras.conway.governance.drep_pulser import pulse_drep_pulsing_state
    from vibe.cardano.ledger.eras.conway.governance.state import predict_future_pparams

    pulsed = dataclasses.replace(
        gov, cgs_drep_pulsing_state=pulse_drep_pulsing_state(gov.cgs_drep_pulsing_state)
    )
    return predict_future_pparams(pulsed)


def _with_gov_state(nes: NewEpochState, gov: ConwayGovState) -> NewEpochState:
    """``newEpochStateGovStateL .~ gov``: ``nesEs . esLState . lsUTxOState . utxosGovState``."""
    es = nes.nes_es
    ls = es.es_l_state
    us = dataclasses.replace(ls.ls_utxo_state, utxos_gov_state=gov)
    return dataclasses.replace(
        nes,
        nes_es=dataclasses.replace(es, es_l_state=dataclasses.replace(ls, ls_utxo_state=us)),
    )


def _new_epoch_rule(r: Rule) -> NewEpochState:
    """``transitionRules = [newEpochTransition]``: ``globals_`` is the rule's base."""
    ctx = r.judgment_context()
    return new_epoch_transition(r.lift_sts(lambda g: g), ctx.state, ctx.signal)


class NEWEPOCH(STS):
    """``instance STS (ConwayNEWEPOCH era)`` (NewEpoch.hs:89-131).

    Environment ``()``; state :class:`NewEpochState`; signal ``EpochNo``; ``BaseM``
    ``ShelleyBase`` (the base passed to ``apply_sts`` is the ``Globals``);
    ``PredicateFailure`` is ``Void`` (:116): the rule never fails. ``initialRules``
    (:119-129, an epoch-0 state of defaults) is not ported: no caller starts a chain
    from it.
    """

    name = "NEWEPOCH"

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``transitionRules = [newEpochTransition]`` (:131)."""
        return (_new_epoch_rule,)
