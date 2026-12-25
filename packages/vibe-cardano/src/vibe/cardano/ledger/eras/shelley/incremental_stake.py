"""Applying a complete reward update at the epoch boundary (``applyRUpdFiltered``).

NEWEPOCH's ``updateRewards`` applies the ``RewardUpdate`` the reward pulser produced
over the previous epoch: the treasury and reserves move by their deltas, the fee pot by
``deltaF``, each registered credential's rewards are aggregated and added to its
balance, the rewards of credentials that deregistered since go to the treasury, and the
non-myopic state is replaced. The rewards are split first (``filterAllRewards'``) into
registered, ignored (pre-Allegra only) and unregistered.

**Status: signatures only (M7.4.23a step 0).** The functions raise
``NotImplementedError("m7.4.23a unit A/B")`` until unit A fills them in.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Shelley.LedgerState.IncrementalStake``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/IncrementalStake.hs):
``applyRUpdFiltered`` :95-128, ``FilteredRewards`` :130-143, ``filterAllRewards'``
:154-169. The reward helpers it uses are ``eras.shelley.rewards`` (``filterRewards``,
``aggregateRewards``, ``aggregateCompactRewards``).
"""

from __future__ import annotations

from collections.abc import Mapping, Set
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import ProtVer
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.credential import Credential
    from vibe.cardano.ledger.core.rewards import RewardSet
    from vibe.cardano.ledger.core.state.cert_state import DState
    from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState
    from vibe.cardano.ledger.eras.shelley.reward_update import RewardUpdate

__all__ = ["FilteredRewards", "apply_r_upd_filtered", "filter_all_rewards"]

_PENDING = "m7.4.23a unit A/B"


@dataclass(frozen=True, slots=True)
class FilteredRewards:
    """A reward map split by registration (``data FilteredRewards era``).

    ``fr_registered``: rewards of registered credentials that are delivered;
    ``fr_shelley_ignored``: rewards of registered credentials ignored before Allegra
    (always empty from Allegra, ``hardforkAllegraAggregatedRewards``);
    ``fr_unregistered``: the credentials no longer registered;
    ``fr_total_unregistered``: the total of their aggregated rewards, which goes to the
    treasury. Haskell keeps only the first field strict; the port computes all four.

    Haskell: IncrementalStake.hs:130-143.
    """

    fr_registered: Mapping[Credential, RewardSet]
    fr_shelley_ignored: Mapping[Credential, RewardSet]
    fr_unregistered: Set[Credential]
    fr_total_unregistered: Coin


def filter_all_rewards(
    rewards: Mapping[Credential, RewardSet], pv: ProtVer, dstate: DState
) -> FilteredRewards:
    """Split ``rewards`` on ``isAccountRegistered`` in ``dstate``'s accounts.

    The registered part goes through ``filterRewards pv`` (registered, ignored); the
    unregistered credentials are kept as a set and their ``aggregateRewards pv`` total
    as ``fr_total_unregistered``. ``pv`` is the previous epoch's protocol version.

    Haskell: Cardano.Ledger.Shelley.LedgerState.IncrementalStake.filterAllRewards'
    (IncrementalStake.hs:154-169).
    """
    raise NotImplementedError(_PENDING)


def apply_r_upd_filtered(ru: RewardUpdate, es: EpochState) -> tuple[EpochState, FilteredRewards]:
    """Apply ``ru`` to ``es``, returning the new epoch state and the filtered rewards.

    ``casTreasury = addDeltaCoin T deltaT <> frTotalUnregistered``,
    ``casReserves = addDeltaCoin R deltaR`` (``Integer`` coins), ``utxosFees +=
    deltaF``, ``addToBalanceAccounts (aggregateCompactRewards pv frRegistered)`` and
    ``esNonMyopic = nonMyopic ru`` (replaced, not merged); the snapshots are not
    touched. ``pv`` is the protocol version of ``es``'s previous pparams. The input is
    not modified.

    Haskell: Cardano.Ledger.Shelley.LedgerState.IncrementalStake.applyRUpdFiltered
    (IncrementalStake.hs:95-128).
    """
    raise NotImplementedError(_PENDING)
