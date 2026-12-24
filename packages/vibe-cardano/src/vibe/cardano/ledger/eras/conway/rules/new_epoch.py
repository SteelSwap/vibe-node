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

The rest of NEWEPOCH (``updateRewards``, the EPOCH rule, the DRep pulser outside the
boundary) is M7.4.23's; it composes these two functions. Nothing on the live node's
accept/reject path calls them before checkpoint C2.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Conway.Rules.NewEpoch.newEpochTransition``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/NewEpoch.hs:154-188;
the ``pd'`` binding :178, the result record :180-188), and Shelley's
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/NewEpoch.hs:169-194,
the equivalence comment :170-185).
"""

from __future__ import annotations

import dataclasses

from vibe.cardano.ledger.core.base_types import BlocksMade
from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState, NewEpochState

__all__ = ["new_epoch_boundary_state", "new_epoch_pool_distr"]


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
