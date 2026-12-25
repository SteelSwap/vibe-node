"""The RATIFY rule: decide which governance actions are enacted at the next boundary.

The DRep pulser runs RATIFY once it has folded every account (``finishDRepPulser``):
its environment is the finished stake distributions, its state the pulser's
``EnactState`` with nothing enacted, nothing expired and no delay, and its signal the
proposals in ratification priority order. RATIFY is one rule applied recursively, one
action per step; every run ends in the empty-signal base case, which sets the enact
state's treasury to ``Coin 0`` (so a completed pulser always shows ``ensTreasury = 0``).

Only that base case is ported here (M7.4.23a): an epoch boundary with no proposals left
runs RATIFY on an empty signal. A non-empty signal (the acceptance checks, ENACT,
expiry, the delaying actions) is M7.4.17's and raises until it lands in this module.
:func:`ratify_transition` has the shape of ``drep_pulser.RatifyRule``; pass it as the
``ratify`` argument of ``fresh_drep_pulser``/``set_fresh_drep_pulsing_state``. Their
default stays ``ratify_unavailable``.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Conway.Rules.Ratify.ratifyTransition``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Ratify.hs:309-361;
the ``SSeq.Empty`` base case :361), run by ``RunConwayRatify.runConwayRatify``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/DRepPulser.hs:375-386).
Its ``PredicateFailure`` is ``Void``: RATIFY never fails.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from vibe.cardano.ledger.core.coin import Coin

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals
    from vibe.cardano.ledger.eras.conway.governance.enact import (
        RatifyEnv,
        RatifySignal,
        RatifyState,
    )

__all__ = ["ratify_transition"]


def ratify_transition(
    globals_: Globals, env: RatifyEnv, st: RatifyState, sig: RatifySignal
) -> RatifyState:
    """One RATIFY run: ``TRC (env, st, RatifySignal sig)``.

    With an empty signal it is the base case ``st & rsEnactStateL . ensTreasuryL .~
    Coin 0`` (Ratify.hs:361): everything else in ``st`` is kept. A non-empty signal
    raises ``NotImplementedError("m7.4.17-ratify-enact")``; ``globals_`` and ``env`` are
    read only by the non-empty case.
    """
    if len(sig.un_ratify_signal) != 0:
        raise NotImplementedError("m7.4.17-ratify-enact")
    return dataclasses.replace(
        st, rs_enact_state=dataclasses.replace(st.rs_enact_state, ens_treasury=Coin(0))
    )
