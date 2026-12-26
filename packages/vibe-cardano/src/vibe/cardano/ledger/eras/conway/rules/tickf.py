"""Conway's TICKF rule: tick a ``NewEpochState`` to a *future* slot for the ledger view.

Called only by consensus, through ``futureForecast`` (``eras.shelley.api.forecast``),
to forecast the ledger view (``nesPd`` and the current parameters' header/body size
limits and protocol version) up to a stability window ahead. It is an inlined,
reduced NEWEPOCH: solidify next epoch's parameters at the point of no return
(``solidifyNextEpochPParams``, as TICK does); outside the next epoch's boundary
nothing else; at it ``nesPd`` becomes the mark snapshot's ``PoolDistr`` and the
parameters rotate (``cur = nextEpochPParams``, ``prev = cur``, ``future =
NoPParamsUpdate``). SNAP, POOLREAP, governance, HARDFORK, RUPD and the genesis
delegations are all skipped: the ledger view does not read their results, and a
block that relied on a wrong forecast fails in TICK when it is applied. Nothing on
the live node's accept/reject path calls this module before checkpoint C2.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Conway.Rules.Tickf``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Tickf.hs:20-66);
``type instance EraRule "TICKF" ConwayEra = ConwayTICKF``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Era.hs:159).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from vibe.cardano.ledger.small_steps import STS, Rule

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals
    from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState

__all__ = ["TICKF", "tickf_transition"]

#: A gov state that is not the typed ``ConwayGovState``.
_GOV_TYPES_OWNER = "m7.4.3-conway-gov-types"


def tickf_transition(globals_: Globals, nes0: NewEpochState, slot: int) -> NewEpochState:
    """TICKF ``nes0`` to ``slot``. The input is not modified.

    ``(curEpochNo, nes) <- liftSTS $ solidifyNextEpochPParams nes0 slot``; if
    ``curEpochNo /= succ (nesEL nes)`` (also a jump of two or more epochs) ``nes``;
    otherwise ``nes {nesPd = ssStakeMarkPoolDistr (esSnapshots (nesEs nes))}`` with the
    gov state's ``cur = nextEpochPParams govState``, ``prev = cur`` (the old one) and
    ``future = NoPParamsUpdate``. The boundary branch needs the typed
    ``ConwayGovState`` (``NotImplementedError("m7.4.3-conway-gov-types")`` otherwise).

    Haskell: the ``transitionRules`` of ``instance STS (ConwayTICKF era)`` (Tickf.hs:34-66).
    """
    from vibe.cardano.ledger.core.state.governance import NoPParamsUpdate, next_epoch_pparams
    from vibe.cardano.ledger.eras.shelley.rules.tick import solidify_next_epoch_pparams

    cur_epoch_no, nes = solidify_next_epoch_pparams(globals_, nes0, slot)
    es = nes.nes_es
    pd = es.es_snapshots.ss_stake_mark_pool_distr  # pd' = ssStakeMarkPoolDistr ss
    if cur_epoch_no != nes.nes_el + 1:
        return nes
    ls = es.es_l_state
    us = ls.ls_utxo_state
    gov = us.utxos_gov_state
    if not hasattr(gov, "cgs_cur_pparams"):
        raise NotImplementedError(_GOV_TYPES_OWNER)
    gov2 = dataclasses.replace(
        gov,
        cgs_cur_pparams=next_epoch_pparams(gov),
        cgs_prev_pparams=gov.cgs_cur_pparams,
        cgs_future_pparams=NoPParamsUpdate(),
    )
    us2 = dataclasses.replace(us, utxos_gov_state=gov2)
    es2 = dataclasses.replace(es, es_l_state=dataclasses.replace(ls, ls_utxo_state=us2))
    return dataclasses.replace(nes, nes_pd=pd, nes_es=es2)


def _tickf_rule(r: Rule) -> NewEpochState:
    ctx = r.judgment_context()
    return tickf_transition(r.lift_sts(lambda g: g), ctx.state, ctx.signal)


class TICKF(STS):
    """``instance STS (ConwayTICKF era)`` (Tickf.hs:22-34).

    Environment ``()``; state :class:`NewEpochState`; signal ``SlotNo``; ``BaseM``
    ``ShelleyBase`` (pass the ``Globals`` as ``base``); ``PredicateFailure`` ``Void``;
    ``Event`` the empty ``ConwayTickfEvent``; ``initialRules = []``.
    """

    name = "TICKF"

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``transitionRules = pure $ do ...`` (Tickf.hs:34-66)."""
        return (_tickf_rule,)
