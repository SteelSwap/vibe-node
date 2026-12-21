"""Enactment and ratification state: contract for ``Cardano.Ledger.Conway.Governance.Internal``.

``EnactState`` is what ENACT updates; ``RatifyState`` is what RATIFY threads through
and what the DRep pulser yields when it completes. ``RatifyEnv`` and ``RatifySignal``
are RATIFY's environment and signal. The RATIFY and ENACT rules themselves are
m7.4.17's.

Haskell: Cardano.Ledger.Conway.Governance.Internal
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs).

Python representation: ``Map`` is ``Mapping``, ``Set`` is ``AbstractSet``,
``Seq``/``StrictSeq`` are ``Sequence``, ``StrictMaybe a`` is ``a | None``, ``EpochNo``
is ``int``.

Forward references (not on ``main`` yet; named in annotations only, never imported):
``Coin``, ``CompactCoin`` (m7.4.0a ``ledger.core.coin``); ``NonZero`` (m7.4.0a
``ledger.core.base_types``); ``ConwayPParams`` (m7.4.0a ``ledger.eras.conway.pparams``);
``Credential`` (m7.1.0 ``ledger.core.credential``); ``KeyHash`` (m7.1.0
``ledger.core.keys``); ``DRep``, ``DRepState`` (``Cardano.Ledger.DRep``; m7.1.0
``ledger.core``); ``GovActionId``, ``GovPurposeId``, ``Constitution`` (m7.1.0
``ledger.eras.conway.governance.procedures``); ``ConwayInstantStake``,
``ConwayAccounts`` (m7.4.4, ``ledger.eras.conway.state``).
"""

# ruff: noqa: F821

from __future__ import annotations

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibe.cardano.ledger.eras.conway.governance.proposals import GovActionState, GovRelation

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.state.cert_state import CommitteeState
    from vibe.cardano.ledger.core.state.stake_pool import StakePoolState
    from vibe.cardano.ledger.eras.conway.governance.state import Committee

__haskell_api__ = "Cardano.Ledger.Conway.Governance.Internal"


@dataclass(frozen=True, slots=True)
class EnactState:
    """The governance-controlled state that enacted actions change.

    Haskell: Cardano.Ledger.Conway.Governance.Internal.EnactState
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs:135-147,
    codec :219-245).
    """

    ens_committee: Committee | None
    ens_constitution: Constitution
    ens_cur_pparams: ConwayPParams
    ens_prev_pparams: ConwayPParams
    ens_treasury: Coin
    ens_withdrawals: Mapping[Credential, Coin]
    ens_prev_gov_action_ids: GovRelation[GovPurposeId | None]


@dataclass(frozen=True, slots=True)
class RatifyState:
    """Result of ratification: enact state, actions to enact and to expire, delay flag.

    Haskell: Cardano.Ledger.Conway.Governance.Internal.RatifyState
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs:252-283,
    codec :670-703).
    """

    rs_enact_state: EnactState
    rs_enacted: Sequence[GovActionState]
    rs_expired: Set[GovActionId]
    rs_delayed: bool


@dataclass(frozen=True, slots=True)
class RatifySignal:
    """The actions RATIFY considers, in priority order.

    Haskell: Cardano.Ledger.Conway.Governance.Internal.RatifySignal
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs:552-553).
    """

    un_ratify_signal: Sequence[GovActionState]


@dataclass(frozen=True, slots=True)
class VotingStakePoolDistr:
    """Pool stake for SPO voting, including proposal deposits.

    Haskell: Cardano.Ledger.Conway.Governance.Internal.VotingStakePoolDistr
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs:705-715).
    """

    vspd_individual_stake: Mapping[KeyHash, CompactCoin]
    vspd_total_voting_stake: NonZero[Coin]


@dataclass(frozen=True, slots=True)
class RatifyEnv:
    """RATIFY's environment, assembled by the DRep pulser when it completes.

    Haskell: Cardano.Ledger.Conway.Governance.Internal.RatifyEnv
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs:560-570).
    """

    re_instant_stake: ConwayInstantStake
    re_voting_stake_pool_distr: VotingStakePoolDistr
    re_drep_distr: Mapping[DRep, CompactCoin]
    re_drep_state: Mapping[Credential, DRepState]
    re_current_epoch: int
    re_committee_state: CommitteeState
    re_accounts: ConwayAccounts
    re_stake_pools: Mapping[KeyHash, StakePoolState]


def reorder_actions(actions: Sequence[GovActionState]) -> Sequence[GovActionState]:
    """Stable-sort actions by ratification priority.

    Haskell: Cardano.Ledger.Conway.Governance.Internal.reorderActions
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs:549-550).
    """
    raise NotImplementedError("m7.4.17-ratify-enact")
