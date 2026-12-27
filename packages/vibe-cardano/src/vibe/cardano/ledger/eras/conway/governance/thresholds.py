"""Voting thresholds of the Conway governance actions, per voting body.

Which threshold an action needs from the committee, the DReps and the stake pools, and
whether that body may vote on it at all. RATIFY (``rules.ratify``) reads the thresholds
through :func:`voting_committee_threshold`, :func:`voting_drep_threshold` and
:func:`voting_stake_pool_threshold`; GOV (M7.4.12) reads only the ``is_*_voting_allowed``
predicates.

A ``VotingThreshold`` is one of three: a concrete threshold (:class:`VotingThreshold`),
no threshold, so the action cannot be ratified by that body (:data:`NO_VOTING_THRESHOLD`),
or no voting allowed, so the body's votes do not count and its threshold is 0
(:data:`NO_VOTING_ALLOWED`). ``toRatifyVotingThreshold`` maps them to ``StrictMaybe
UnitInterval`` (``UnitInterval | None``): ``SJust t``, ``SNothing``, ``SJust minBound``.

Haskell: the threshold half of ``Cardano.Ledger.Conway.Governance.Internal``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Internal.hs):
``pparamsUpdateThreshold`` :317-332, ``VotingThreshold`` :335-342,
``toRatifyVotingThreshold`` :344-348, ``isVotingAllowed`` :350-354,
``isStakePoolVotingAllowed`` :356-366, ``votingStakePoolThreshold`` :368-377,
``votingStakePoolThresholdInternal`` :379-411, ``isCommitteeVotingAllowed`` :414-430,
``votingCommitteeThreshold`` :432-448, ``votingCommitteeThresholdInternal`` :450-485,
``isDRepVotingAllowed`` :487-497, ``votingDRepThreshold`` :499-508,
``votingDRepThresholdInternal`` :510-538. ``hardforkConwayBootstrapPhase`` is
``pvMajor == 9`` (eras/conway/impl/src/Cardano/Ledger/Conway/Era.hs:256-257).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from vibe.cardano.ledger.core.base_types import UnitInterval
from vibe.cardano.ledger.core.state.cert_state import CommitteeMemberResigned
from vibe.cardano.ledger.eras.conway.era import hardfork_conway_bootstrap_phase
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    HardForkInitiation,
    InfoAction,
    NewConstitution,
    NoConfidence,
    ParameterChange,
    TreasuryWithdrawals,
    UpdateCommittee,
)
from vibe.cardano.ledger.eras.conway.pparams import (
    ConwayPParams,
    DRepGroup,
    DRepVotingThresholds,
    StakePoolGroup,
    modified_pp_groups,
)

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.state.cert_state import CommitteeState
    from vibe.cardano.ledger.eras.conway.governance.enact import RatifyState
    from vibe.cardano.ledger.eras.conway.governance.procedures import GovAction
    from vibe.cardano.ledger.eras.conway.governance.state import Committee
    from vibe.cardano.ledger.eras.conway.pparams import PParamsUpdate

__all__ = [
    "NO_VOTING_ALLOWED",
    "NO_VOTING_THRESHOLD",
    "VotingThreshold",
    "is_committee_voting_allowed",
    "is_drep_voting_allowed",
    "is_stake_pool_voting_allowed",
    "is_voting_allowed",
    "pparams_update_threshold",
    "to_ratify_voting_threshold",
    "voting_committee_threshold",
    "voting_committee_threshold_internal",
    "voting_drep_threshold",
    "voting_drep_threshold_internal",
    "voting_stake_pool_threshold",
    "voting_stake_pool_threshold_internal",
]


@dataclass(frozen=True, slots=True)
class VotingThreshold:
    """``VotingThreshold UnitInterval``: the body votes against this threshold."""

    threshold: UnitInterval


class _NoVotingThreshold:
    """``NoVotingThreshold``: no threshold, so the body cannot ratify the action."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "NoVotingThreshold"


class _NoVotingAllowed:
    """``NoVotingAllowed``: the body does not vote on the action (threshold 0)."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "NoVotingAllowed"


NO_VOTING_THRESHOLD: Final = _NoVotingThreshold()
NO_VOTING_ALLOWED: Final = _NoVotingAllowed()

type VotingThresholdT = VotingThreshold | _NoVotingThreshold | _NoVotingAllowed
"""``data VotingThreshold`` (Internal.hs:335-342)."""


def to_ratify_voting_threshold(vt: VotingThresholdT) -> UnitInterval | None:
    """``toRatifyVotingThreshold`` (Internal.hs:344-348)."""
    if isinstance(vt, VotingThreshold):
        return vt.threshold
    if vt is NO_VOTING_THRESHOLD:
        return None
    return UnitInterval.min_bound()


def is_voting_allowed(vt: VotingThresholdT) -> bool:
    """``isVotingAllowed`` (Internal.hs:350-354): everything but ``NoVotingAllowed``."""
    return vt is not NO_VOTING_ALLOWED


def _pparams(ratify_state: RatifyState) -> ConwayPParams:
    return ratify_state.rs_enact_state.ens_cur_pparams


def _is_elected_committee(ratify_state: RatifyState) -> bool:
    return ratify_state.rs_enact_state.ens_committee is not None


# ---------------------------------------------------------------------------
# Parameter updates
# ---------------------------------------------------------------------------


def pparams_update_threshold(thresholds: DRepVotingThresholds, ppu: PParamsUpdate) -> UnitInterval:
    """The DRep threshold of a parameter update: the largest of its groups' thresholds.

    ``Set.foldr' max minBound`` over the DRep group threshold of every modified group, so
    an empty update gives ``minBound`` (0).

    Haskell: ``pparamsUpdateThreshold`` (Internal.hs:317-332).
    """
    by_group = {
        DRepGroup.NetworkGroup: thresholds.dvt_p_p_network_group,
        DRepGroup.GovGroup: thresholds.dvt_p_p_gov_group,
        DRepGroup.TechnicalGroup: thresholds.dvt_p_p_technical_group,
        DRepGroup.EconomicGroup: thresholds.dvt_p_p_economic_group,
    }
    out = UnitInterval.min_bound()
    for grp in modified_pp_groups(ppu):
        t = by_group[grp.drep_group]
        if t > out:
            out = t
    return out


# ---------------------------------------------------------------------------
# Stake pools
# ---------------------------------------------------------------------------


def voting_stake_pool_threshold_internal(
    pp: ConwayPParams, is_elected_committee: bool, action: GovAction
) -> VotingThresholdT:
    """The stake pools' threshold for ``action``.

    A parameter change needs the SPOs only when it touches a security-relevant parameter;
    a new constitution and a treasury withdrawal are not theirs to vote on; an info
    action has no threshold.

    Haskell: ``votingStakePoolThresholdInternal`` (Internal.hs:379-411).
    """
    pvt = pp.cpp_pool_voting_thresholds
    if isinstance(action, NoConfidence):
        return VotingThreshold(pvt.pvt_motion_no_confidence)
    if isinstance(action, UpdateCommittee):
        return VotingThreshold(
            pvt.pvt_committee_normal if is_elected_committee else pvt.pvt_committee_no_confidence
        )
    if isinstance(action, NewConstitution):
        return NO_VOTING_ALLOWED
    if isinstance(action, HardForkInitiation):
        return VotingThreshold(pvt.pvt_hard_fork_initiation)
    if isinstance(action, ParameterChange):
        if any(
            g.stake_pool_group == StakePoolGroup.SecurityGroup
            for g in modified_pp_groups(action.pparams_update)  # type: ignore[arg-type]
        ):
            return VotingThreshold(pvt.pvt_p_p_security_group)
        return NO_VOTING_ALLOWED
    if isinstance(action, TreasuryWithdrawals):
        return NO_VOTING_ALLOWED
    if isinstance(action, InfoAction):
        return NO_VOTING_THRESHOLD
    raise TypeError(f"not a GovAction: {action!r}")


def is_stake_pool_voting_allowed(action: GovAction) -> bool:
    """Whether the stake pools vote on ``action`` (``emptyPParams``, no committee).

    Haskell: ``isStakePoolVotingAllowed`` (Internal.hs:356-366).
    """
    return is_voting_allowed(
        voting_stake_pool_threshold_internal(ConwayPParams.empty(), False, action)
    )


def voting_stake_pool_threshold(
    ratify_state: RatifyState, action: GovAction
) -> UnitInterval | None:
    """The stake pools' threshold, from the enact state's parameters and committee.

    Haskell: ``votingStakePoolThreshold`` (Internal.hs:368-377).
    """
    return to_ratify_voting_threshold(
        voting_stake_pool_threshold_internal(
            _pparams(ratify_state), _is_elected_committee(ratify_state), action
        )
    )


# ---------------------------------------------------------------------------
# Committee
# ---------------------------------------------------------------------------


def voting_committee_threshold_internal(
    current_epoch: int,
    pp: ConwayPParams,
    committee: Committee | None,
    committee_state: CommitteeState,
    action: GovAction,
) -> VotingThresholdT:
    """The committee's threshold for ``action``.

    The committee does not vote on a no-confidence motion or a committee update. For
    the others its threshold is the committee's own, provided there is a committee and,
    outside the bootstrap phase, at least ``committeeMinSize`` of its members are active
    (an authorized hot key that has not resigned, and not expired: ``currentEpoch <=
    validUntil``); otherwise there is no threshold. An info action has none.

    Haskell: ``votingCommitteeThresholdInternal`` (Internal.hs:450-485).
    """
    if isinstance(action, (NoConfidence, UpdateCommittee)):
        return NO_VOTING_ALLOWED
    if isinstance(action, InfoAction):
        return NO_VOTING_THRESHOLD
    if not isinstance(
        action, (NewConstitution, HardForkInitiation, ParameterChange, TreasuryWithdrawals)
    ):
        raise TypeError(f"not a GovAction: {action!r}")
    if committee is None:
        return NO_VOTING_THRESHOLD
    hot_keys = committee_state.cs_committee_creds

    def is_active(cold: object, valid_until: int) -> bool:
        auth = hot_keys.get(cold)  # type: ignore[call-overload]
        if auth is None or isinstance(auth, CommitteeMemberResigned):
            return False
        return current_epoch <= valid_until

    if hardfork_conway_bootstrap_phase(pp.cpp_protocol_version):
        return VotingThreshold(committee.committee_threshold)
    active = sum(1 for c, e in committee.committee_members.items() if is_active(c, e))
    if active >= pp.cpp_committee_min_size:
        return VotingThreshold(committee.committee_threshold)
    return NO_VOTING_THRESHOLD


def is_committee_voting_allowed(
    current_epoch: int, committee_state: CommitteeState, action: GovAction
) -> bool:
    """Whether the committee votes on ``action`` (``def`` parameters, no committee).

    Haskell: ``isCommitteeVotingAllowed`` (Internal.hs:414-430).
    """
    return is_voting_allowed(
        voting_committee_threshold_internal(
            current_epoch, ConwayPParams.empty(), None, committee_state, action
        )
    )


def voting_committee_threshold(
    current_epoch: int,
    ratify_state: RatifyState,
    committee_state: CommitteeState,
    action: GovAction,
) -> UnitInterval | None:
    """The committee's threshold, from the enact state's committee and parameters.

    Haskell: ``votingCommitteeThreshold`` (Internal.hs:432-448).
    """
    return to_ratify_voting_threshold(
        voting_committee_threshold_internal(
            current_epoch,
            _pparams(ratify_state),
            ratify_state.rs_enact_state.ens_committee,
            committee_state,
            action,
        )
    )


# ---------------------------------------------------------------------------
# DReps
# ---------------------------------------------------------------------------


def voting_drep_threshold_internal(
    pp: ConwayPParams, is_elected_committee: bool, action: GovAction
) -> VotingThresholdT:
    """The DReps' threshold for ``action``.

    During the bootstrap phase every DRep threshold is ``def`` (0), so the DReps accept
    everything but an info action, which never has a threshold.

    Haskell: ``votingDRepThresholdInternal`` (Internal.hs:510-538).
    """
    if hardfork_conway_bootstrap_phase(pp.cpp_protocol_version):
        dvt = DRepVotingThresholds.default()
    else:
        dvt = pp.cpp_d_rep_voting_thresholds
    if isinstance(action, NoConfidence):
        return VotingThreshold(dvt.dvt_motion_no_confidence)
    if isinstance(action, UpdateCommittee):
        return VotingThreshold(
            dvt.dvt_committee_normal if is_elected_committee else dvt.dvt_committee_no_confidence
        )
    if isinstance(action, NewConstitution):
        return VotingThreshold(dvt.dvt_update_to_constitution)
    if isinstance(action, HardForkInitiation):
        return VotingThreshold(dvt.dvt_hard_fork_initiation)
    if isinstance(action, ParameterChange):
        return VotingThreshold(pparams_update_threshold(dvt, action.pparams_update))  # type: ignore[arg-type]
    if isinstance(action, TreasuryWithdrawals):
        return VotingThreshold(dvt.dvt_treasury_withdrawal)
    if isinstance(action, InfoAction):
        return NO_VOTING_THRESHOLD
    raise TypeError(f"not a GovAction: {action!r}")


def is_drep_voting_allowed(action: GovAction) -> bool:
    """Whether the DReps vote on ``action``: always (they have a threshold or none).

    Haskell: ``isDRepVotingAllowed`` (Internal.hs:487-497).
    """
    return is_voting_allowed(voting_drep_threshold_internal(ConwayPParams.empty(), False, action))


def voting_drep_threshold(ratify_state: RatifyState, action: GovAction) -> UnitInterval | None:
    """The DReps' threshold, from the enact state's parameters and committee.

    Haskell: ``votingDRepThreshold`` (Internal.hs:499-508).
    """
    return to_ratify_voting_threshold(
        voting_drep_threshold_internal(
            _pparams(ratify_state), _is_elected_committee(ratify_state), action
        )
    )
