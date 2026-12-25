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

The rest of NEWEPOCH is M7.4.23a's: :func:`update_rewards` (the reward update ``es1``)
and :func:`new_epoch_transition` (the rule itself: the DRep pulse and
``predictFuturePParams`` outside the boundary; ``updateRewards``, EPOCH
(``rules.epoch.epoch_transition``) and these two functions at it). **Status: those two
are signatures only (step 0)** and raise ``NotImplementedError("m7.4.23a unit A/B")``
until unit A fills them in. Nothing on the live node's accept/reject path calls this
module before checkpoint C2.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Conway.Rules.NewEpoch.newEpochTransition``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/NewEpoch.hs:133-188;
the branch on ``eNo /= succ eL`` :161, the ``pd'`` binding :178, the result record
:180-188), ``updateRewards`` (NewEpoch.hs:198-212), and Shelley's
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/NewEpoch.hs:169-194,
the equivalence comment :170-185).
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from vibe.cardano.ledger.core.base_types import BlocksMade
from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState, NewEpochState

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals
    from vibe.cardano.ledger.eras.shelley.reward_update import RewardUpdate

__all__ = [
    "new_epoch_boundary_state",
    "new_epoch_pool_distr",
    "new_epoch_transition",
    "update_rewards",
]

_PENDING = "m7.4.23a unit A/B"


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
    raise NotImplementedError(_PENDING)


def new_epoch_transition(globals_: Globals, nes: NewEpochState, e_no: int) -> NewEpochState:
    """NEWEPOCH on ``nes`` with signal ``e_no`` (``epochInfoEpoch`` of the tick's slot).

    If ``e_no != nes.nes_el + 1`` (any epoch other than the next, so a jump of two or
    more takes this branch too): one ``pulseDRepPulsingState`` and
    ``predictFuturePParams``, nothing else. Otherwise: ``es1`` is ``nesEs`` (``nesRu``
    ``None``), :func:`update_rewards` of a ``Complete`` update, or, for ``Pulsing``,
    ``NotImplementedError("m7.4.15b-rupd-pulser")`` before any state is touched; then
    ``es2 = epoch_transition(globals_, es1, e_no)`` and
    :func:`new_epoch_boundary_state` ``(nes, e_no, es0, es2)``. The input is not
    modified.

    Haskell: Cardano.Ledger.Conway.Rules.NewEpoch.newEpochTransition (NewEpoch.hs:133-188).
    """
    raise NotImplementedError(_PENDING)
