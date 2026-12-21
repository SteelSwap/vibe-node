"""Conway governance state: contract for ``Cardano.Ledger.Conway.Governance``.

Holds ``ConwayGovState`` (Conway's ``GovState era``), the ``Committee`` state record
and ``DefaultVote``. The procedure wire types (``GovAction``, ``ProposalProcedure``,
``VotingProcedures``, ``Voter``, ``GovActionId``, ``Anchor``, ``Constitution``,
``GovPurposeId``) are m7.1.9's, in ``ledger.eras.conway.governance.procedures``
(plan §2.3 #17).

Haskell: Cardano.Ledger.Conway.Governance
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs), and
``Committee`` from Cardano.Ledger.Conway.Governance.Procedures
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Procedures.hs),
which ``Cardano.Ledger.Conway.Governance`` re-exports.

Forward references (not on ``main`` yet; named in annotations only, never imported):
``ConwayPParams`` (m7.4.0a ``ledger.eras.conway.pparams``); ``UnitInterval`` (m7.4.0a
``ledger.core.base_types``); ``Credential`` (m7.1.0 ``ledger.core.credential``);
``KeyHash`` (m7.1.0 ``ledger.core.keys``); ``Constitution`` (m7.1.0
``ledger.eras.conway.governance.procedures``); ``DRepPulsingState`` (m7.4.16,
``ledger.eras.conway.governance.drep_pulser``); ``ConwayAccounts`` (m7.4.4,
``ledger.eras.conway.state.account``).
"""

# ruff: noqa: F821

from __future__ import annotations

import enum
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibe.cardano.ledger.core.state.governance import FuturePParams
from vibe.cardano.ledger.eras.conway.governance.proposals import Proposals

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.state.stake_pool import StakePoolState
    from vibe.cardano.ledger.eras.conway.governance.enact import EnactState, RatifyState

__haskell_api__ = "Cardano.Ledger.Conway.Governance"

_OWNER = "m7.4.3-conway-gov-types"


@dataclass(frozen=True, slots=True)
class Committee:
    """Constitutional committee: member expiry epochs and the voting threshold.

    Haskell: Cardano.Ledger.Conway.Governance.Procedures.Committee
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Procedures.hs:613-620,
    codec :636-654).
    """

    committee_members: Mapping[Credential, int]
    committee_threshold: UnitInterval


@dataclass(frozen=True, slots=True)
class ConwayGovState:
    """Conway's governance state; encoded as a 7-element list in this field order.

    ``cgs_drep_pulsing_state`` is serialized in its completed form (Haskell forces the
    pulser before encoding).

    Haskell: Cardano.Ledger.Conway.Governance.ConwayGovState
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:246-263,
    codec :341-373).
    """

    cgs_proposals: Proposals
    cgs_committee: Committee | None
    cgs_constitution: Constitution
    cgs_cur_pparams: ConwayPParams
    cgs_prev_pparams: ConwayPParams
    cgs_future_pparams: FuturePParams
    cgs_drep_pulsing_state: DRepPulsingState


class DefaultVote(enum.IntEnum):
    """A pool's default vote, from its reward account's DRep delegation (CBOR word8).

    Haskell: Cardano.Ledger.Conway.Governance.DefaultVote
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:529-556).
    """

    DEFAULT_NO = 0
    DEFAULT_ABSTAIN = 1
    DEFAULT_NO_CONFIDENCE = 2


def get_ratify_state(gov_state: ConwayGovState) -> RatifyState:
    """The ratify state, completing the DRep pulser if needed.

    Haskell: Cardano.Ledger.Conway.Governance.getRatifyState
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:297-298).
    """
    raise NotImplementedError("m7.4.16-drep-pulser")


def mk_enact_state(gov_state: ConwayGovState) -> EnactState:
    """The enact state seeded from the governance state.

    Haskell: Cardano.Ledger.Conway.Governance.mkEnactState
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:329-339).
    """
    raise NotImplementedError(_OWNER)


def default_stake_pool_vote(
    pool_id: KeyHash,
    stake_pools: Mapping[KeyHash, StakePoolState],
    accounts: ConwayAccounts,
) -> DefaultVote:
    """A pool's default vote, from the DRep delegation of its reward account.

    Haskell: Cardano.Ledger.Conway.Governance.defaultStakePoolVote
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:564-581).
    """
    raise NotImplementedError("m7.4.17-ratify-enact")
