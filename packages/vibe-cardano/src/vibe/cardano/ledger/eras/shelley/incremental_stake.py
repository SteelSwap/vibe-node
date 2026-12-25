"""Applying a complete reward update at the epoch boundary (``applyRUpdFiltered``).

NEWEPOCH's ``updateRewards`` applies the ``RewardUpdate`` the reward pulser produced
over the previous epoch: the treasury and reserves move by their deltas, the fee pot by
``deltaF``, each registered credential's rewards are aggregated and added to its
balance, the rewards of credentials that deregistered since go to the treasury, and the
non-myopic state is replaced. The rewards are split first (``filterAllRewards'``) into
registered, ignored (pre-Allegra only) and unregistered.

Only ``applyRUpdFiltered`` and its filter are ported here; the rest of Haskell's
module (the incremental stake itself) lives in ``core.state.stake``. The functions are
pure: the input ``EpochState`` is never modified. A store-backed accounts map receives
the balance top-up as one ``with_delta`` (``add_to_balance_accounts``).

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Shelley.LedgerState.IncrementalStake``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/IncrementalStake.hs):
``applyRUpdFiltered`` :95-128, ``FilteredRewards`` :130-143, ``filterAllRewards'``
:154-169. The reward helpers it uses are ``eras.shelley.rewards`` (``filterRewards``,
``aggregateRewards``, ``aggregateCompactRewards``).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Set
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from vibe.cardano.ledger.core.coin import Coin, add_delta_coin
from vibe.cardano.ledger.core.state.account import (
    add_to_balance_accounts,
    is_account_registered,
)
from vibe.cardano.ledger.eras.shelley.rewards import (
    aggregate_compact_rewards,
    aggregate_rewards,
    filter_rewards,
)
from vibe.cardano.ledger.eras.shelley.rules.pool_reap import with_cert_state

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import ProtVer
    from vibe.cardano.ledger.core.credential import Credential
    from vibe.cardano.ledger.core.rewards import RewardSet
    from vibe.cardano.ledger.core.state.cert_state import DState
    from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState
    from vibe.cardano.ledger.eras.shelley.reward_update import RewardUpdate

__all__ = ["FilteredRewards", "apply_r_upd_filtered", "filter_all_rewards"]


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

    ``Map.partitionWithKey`` keeps each side in the input's key order, and so does the
    port. ``fold`` of the unregistered ``aggregateRewards`` is an ``Integer`` ``Coin``
    sum (no ``Word64`` wrap, unlike the registered ``aggregateCompactRewards``).

    Haskell: Cardano.Ledger.Shelley.LedgerState.IncrementalStake.filterAllRewards'
    (IncrementalStake.hs:154-169); ``filterRewards`` and ``aggregateRewards``
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rewards.hs:170-191);
    ``isAccountRegistered``
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:178-180).
    """
    accounts = dstate.ds_accounts
    # (registeredRewardsUpdate, unregisteredRewardsUpdate) =
    #   Map.partitionWithKey (\cred _ -> isAccountRegistered cred (dState ^. accountsL)) rewards
    registered_rewards_update: dict[Credential, RewardSet] = {}
    unregistered_rewards_update: dict[Credential, RewardSet] = {}
    for cred, rs in rewards.items():
        if is_account_registered(cred, accounts):
            registered_rewards_update[cred] = rs
        else:
            unregistered_rewards_update[cred] = rs
    # totalUnregistered = fold $ aggregateRewards protVer unregisteredRewardsUpdate
    total_unregistered = Coin(
        sum(c.un_coin for c in aggregate_rewards(pv, unregistered_rewards_update).values())
    )
    # unregistered = Map.keysSet unregisteredRewardsUpdate
    unregistered = frozenset(unregistered_rewards_update)
    # (registered, shelleyIgnored) = filterRewards protVer registeredRewardsUpdate
    registered, shelley_ignored = filter_rewards(pv, registered_rewards_update)
    return FilteredRewards(registered, shelley_ignored, unregistered, total_unregistered)


def _pp_protocol_version(pp: Any) -> ProtVer:
    """``pp ^. ppProtocolVersionL`` for any era's ``PParams`` record.

    The Shelley-to-Babbage records (``PParamsRecord``) mark their version field in
    ``ERA_PPARAMS`` (``prot_ver``: ``spp_``, ``app_``, ``bpp_protocol_version``); Conway's
    record has no such table and names it ``cpp_protocol_version``.

    Haskell: ``ppProtocolVersionL``, a method of ``EraPParams``
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core/PParams.hs:495-497).
    """
    era_pparams = getattr(type(pp), "ERA_PPARAMS", None)
    if era_pparams is None:
        return pp.cpp_protocol_version
    (attr,) = (p.attr for p in era_pparams if p.prot_ver)
    return getattr(pp, attr)


def apply_r_upd_filtered(ru: RewardUpdate, es: EpochState) -> tuple[EpochState, FilteredRewards]:
    """Apply ``ru`` to ``es``, returning the new epoch state and the filtered rewards.

    ``casTreasury = addDeltaCoin T deltaT <> frTotalUnregistered``,
    ``casReserves = addDeltaCoin R deltaR`` (``Integer`` coins), ``utxosFees +=
    deltaF``, ``addToBalanceAccounts (aggregateCompactRewards pv frRegistered)`` and
    ``esNonMyopic = nonMyopic ru`` (replaced, not merged); the snapshots are not
    touched. ``pv`` is the protocol version of ``es``'s previous pparams, read from any
    era's ``PParams`` record (:func:`_pp_protocol_version`). The input is not modified.

    The ``curPParamsEpochStateL``/``prevPParamsEpochStateL`` re-sets at :106-107 write
    back the values ``es`` already holds, so they are no-ops and are not ported.
    ``addToBalanceAccounts`` adds as ``Word64`` (``CompactForm Coin``'s ``<>``) and
    drops a key with no account (its ``assert False`` is compiled out); every key of
    ``frRegistered`` is registered, so none is dropped here.

    Haskell: Cardano.Ledger.Shelley.LedgerState.IncrementalStake.applyRUpdFiltered
    (IncrementalStake.hs:95-128); ``aggregateCompactRewards``
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rewards.hs:205-210);
    ``addToBalanceAccounts``
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:132-149).
    """
    # es@(EpochState as ls ss _nm)
    as_ = es.es_chain_account_state
    ls = es.es_l_state
    utxo_state = ls.ls_utxo_state
    cert_state = ls.ls_cert_state
    d_state = cert_state.dstate
    # prevProVer = es ^. prevPParamsEpochStateL . ppProtocolVersionL
    prev_pro_ver = _pp_protocol_version(utxo_state.utxos_gov_state.prev_pparams)
    filtered_rewards = filter_all_rewards(ru.rs, prev_pro_ver, d_state)
    # registeredAggregated = aggregateCompactRewards prevProVer frRegistered
    registered_aggregated = aggregate_compact_rewards(prev_pro_ver, filtered_rewards.fr_registered)
    as2 = dataclasses.replace(
        as_,
        cas_treasury=add_delta_coin(as_.cas_treasury, ru.delta_t)
        + filtered_rewards.fr_total_unregistered,
        cas_reserves=add_delta_coin(as_.cas_reserves, ru.delta_r),
    )
    # ls & lsUTxOStateL . utxosFeesL %~ (`addDeltaCoin` deltaF ru)
    #    & lsCertStateL . certDStateL . accountsL %~ addToBalanceAccounts registeredAggregated
    d_state2 = dataclasses.replace(
        d_state, ds_accounts=add_to_balance_accounts(registered_aggregated, d_state.ds_accounts)
    )
    ls2 = dataclasses.replace(
        ls,
        ls_utxo_state=dataclasses.replace(
            utxo_state, utxos_fees=add_delta_coin(utxo_state.utxos_fees, ru.delta_f)
        ),
        ls_cert_state=with_cert_state(cert_state, dstate=d_state2),
    )
    # EpochState as' ls' ss nm', nm' = nonMyopic ru
    es2 = dataclasses.replace(
        es, es_chain_account_state=as2, es_l_state=ls2, es_non_myopic=ru.non_myopic
    )
    return es2, filtered_rewards
