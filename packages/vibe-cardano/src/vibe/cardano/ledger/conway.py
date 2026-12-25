"""Legacy Conway-era rules: DRep certificates, ratification, enactment helpers.

The GOV rule (proposals and votes, ``ConwayGovPredFailure``) is ported in
``vibe.cardano.ledger.eras.conway.rules.gov`` (M7.4.12); its earlier stand-ins here
(``validate_proposal(s)``, ``validate_voting_procedures``, ``validate_spo_vote``,
``validate_hard_fork_initiation``, ``validate_treasury_withdrawals``, ``apply_conway_tx``)
are gone. What remains is legacy, replaced by its own M7.4 modules.

DRep rules:
    - **DRepAlreadyRegistered**: Cannot register an already-registered DRep
    - **DRepNotRegistered**: Cannot deregister/update an unregistered DRep
    - **DRepDepositMismatch**: DRep deposit must match drepDeposit param
    - **DelegVoteNotRegistered**: Delegator credential must be registered

Ratification (simplified):
    - Check approval thresholds per action type
    - Enactment at epoch boundary when thresholds are met

Spec references:
    * Conway ledger formal spec, Section 5 (Governance)
    * Conway ledger formal spec, Section 6 (Ratification)
    * CIP-1694 (on-chain governance)
    * ``cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/GovCert.hs``

Haskell references:
    * ``conwayGovCertTransition`` in ``Cardano.Ledger.Conway.Rules.GovCert``
"""

from __future__ import annotations

from copy import deepcopy

from vibe.cardano.ledger.conway_types import (
    DEFAULT_RATIFICATION_THRESHOLDS,
    ConwayCertificate,
    ConwayProtocolParams,
    DelegVote,
    DRep,
    DRepDeregistration,
    DRepRegistration,
    DRepType,
    DRepUpdate,
    GovActionId,
    GovActionType,
    GovernanceState,
    RatificationThresholds,
    Vote,
    VoterRole,
)

# ---------------------------------------------------------------------------
# DRep certificate processing
# ---------------------------------------------------------------------------


def process_drep_registration(
    cert: DRepRegistration,
    gov_state: GovernanceState,
    params: ConwayProtocolParams,
) -> GovernanceState:
    """Process a DRep registration certificate.

    Spec (GOVCERT rule, RegDRep case):
        - Precondition: credential not in dom dreps (not already registered)
        - Precondition: deposit == drepDeposit pp
        - Effect: dreps' = dreps union {credential -> deposit}

    Haskell ref: ``conwayGovCertTransition`` RegDRep case in
        ``Cardano.Ledger.Conway.Rules.GovCert``

    Raises:
        ConwayGovernanceError: DRepAlreadyRegistered, DRepDepositMismatch
    """
    if cert.credential in gov_state.dreps:
        raise ConwayGovernanceError(
            f"DRepAlreadyRegistered: credential {cert.credential.hex()[:16]}... "
            f"is already registered"
        )

    if cert.deposit != params.drep_deposit:
        raise ConwayGovernanceError(
            f"DRepDepositMismatch: deposit={cert.deposit}, required={params.drep_deposit}"
        )

    new_state = deepcopy(gov_state)
    new_state.dreps[cert.credential] = cert.deposit
    return new_state


def process_drep_deregistration(
    cert: DRepDeregistration,
    gov_state: GovernanceState,
) -> GovernanceState:
    """Process a DRep deregistration certificate.

    Spec (GOVCERT rule, UnRegDRep case):
        - Precondition: credential in dom dreps (must be registered)
        - Precondition: deposit_refund == dreps[credential]
        - Effect: dreps' = dreps \\ {credential}

    Haskell ref: ``conwayGovCertTransition`` UnRegDRep case in
        ``Cardano.Ledger.Conway.Rules.GovCert``

    Raises:
        ConwayGovernanceError: DRepNotRegistered, DRepDepositRefundMismatch
    """
    if cert.credential not in gov_state.dreps:
        raise ConwayGovernanceError(
            f"DRepNotRegistered: credential {cert.credential.hex()[:16]}... is not registered"
        )

    if cert.deposit_refund != gov_state.dreps[cert.credential]:
        raise ConwayGovernanceError(
            f"DRepDepositRefundMismatch: refund={cert.deposit_refund}, "
            f"expected={gov_state.dreps[cert.credential]}"
        )

    new_state = deepcopy(gov_state)
    del new_state.dreps[cert.credential]
    # Remove delegations pointing to this DRep
    new_state.drep_delegations = {
        k: v
        for k, v in new_state.drep_delegations.items()
        if not (v.credential == cert.credential)
    }
    return new_state


def process_drep_update(
    cert: DRepUpdate,
    gov_state: GovernanceState,
) -> GovernanceState:
    """Process a DRep update certificate (metadata update).

    Spec (GOVCERT rule, UpdateDRep case):
        - Precondition: credential in dom dreps (must be registered)
        - Effect: no state change (metadata is off-chain via anchor)

    Haskell ref: ``conwayGovCertTransition`` UpdateDRep case in
        ``Cardano.Ledger.Conway.Rules.GovCert``

    Raises:
        ConwayGovernanceError: DRepNotRegistered
    """
    if cert.credential not in gov_state.dreps:
        raise ConwayGovernanceError(
            f"DRepNotRegistered: credential {cert.credential.hex()[:16]}... "
            f"is not registered — cannot update"
        )

    # DRep update is a no-op on-chain (metadata is off-chain)
    return gov_state


def process_deleg_vote(
    cert: DelegVote,
    gov_state: GovernanceState,
    registered_credentials: set[bytes],
) -> GovernanceState:
    """Process a vote delegation certificate.

    Spec (GOVCERT rule, DelegVote case):
        - Precondition: credential in dom rewards (stake cred must be registered)
        - Precondition: if DRep is key/script, it must be registered
        - Effect: drep_delegations' = drep_delegations union {credential -> drep}

    Haskell ref: ``conwayGovCertTransition`` DelegVote case in
        ``Cardano.Ledger.Conway.Rules.GovCert``

    Args:
        cert: The delegation certificate.
        gov_state: Current governance state.
        registered_credentials: Set of registered stake credential hashes.

    Raises:
        ConwayGovernanceError: DelegVoteNotRegistered, DRepNotRegistered
    """
    if cert.credential not in registered_credentials:
        raise ConwayGovernanceError(
            f"DelegVoteNotRegistered: stake credential "
            f"{cert.credential.hex()[:16]}... is not registered"
        )

    # For key/script DReps, the DRep must be registered
    if cert.drep.drep_type in (DRepType.KEY_HASH, DRepType.SCRIPT_HASH):
        if cert.drep.credential not in gov_state.dreps:
            raise ConwayGovernanceError(
                f"DRepNotRegistered: DRep {cert.drep.credential.hex()[:16]}... "  # type: ignore[union-attr]
                f"is not registered — cannot delegate to it"
            )

    new_state = deepcopy(gov_state)
    new_state.drep_delegations[cert.credential] = cert.drep
    return new_state


# ---------------------------------------------------------------------------
# Certificate dispatch
# ---------------------------------------------------------------------------


def process_conway_certificate(
    cert: ConwayCertificate,
    gov_state: GovernanceState,
    params: ConwayProtocolParams,
    registered_credentials: set[bytes] | None = None,
) -> GovernanceState:
    """Process a single Conway governance certificate.

    Routes to the appropriate handler based on certificate type.

    Args:
        cert: The certificate to process.
        gov_state: Current governance state.
        params: Conway protocol parameters.
        registered_credentials: Set of registered stake credential hashes
            (needed for DelegVote validation).

    Returns:
        New GovernanceState with the certificate applied.

    Raises:
        ConwayGovernanceError: If the certificate violates any rule.
        TypeError: If the certificate type is not recognized.
    """
    if registered_credentials is None:
        registered_credentials = set()

    if isinstance(cert, DRepRegistration):
        return process_drep_registration(cert, gov_state, params)
    elif isinstance(cert, DRepDeregistration):
        return process_drep_deregistration(cert, gov_state)
    elif isinstance(cert, DRepUpdate):
        return process_drep_update(cert, gov_state)
    elif isinstance(cert, DelegVote):
        return process_deleg_vote(cert, gov_state, registered_credentials)
    else:
        raise TypeError(f"Unrecognized Conway certificate type: {type(cert).__name__}")


# ---------------------------------------------------------------------------
# Default SPO vote logic
# ---------------------------------------------------------------------------


class DefaultVote:
    """Possible default votes for non-voting SPOs.

    Spec ref: Conway formal spec, Section 6 — default SPO vote logic.
    Haskell ref: ``spoAcceptedRatio`` in ``Cardano.Ledger.Conway.Rules.Ratify``
    """

    YES = "yes"
    NO = "no"
    ABSTAIN = "abstain"


def default_stake_pool_vote(
    pool_id: bytes,
    action_type: GovActionType,
    protocol_version_major: int,
    reward_account_delegations: dict[bytes, DRep],
) -> str:
    """Determine the default vote for a non-voting stake pool.

    Follows the Haskell ``spoAcceptedRatio`` logic from ``Ratify.hs``:

    1. HardForkInitiation: non-voters always abstain (any PV).
    2. Bootstrap phase (PV < 10): non-voters abstain.
    3. PV >= 10: check the pool's reward account DRep delegation:
       - AlwaysAbstain -> abstain
       - AlwaysNoConfidence + NoConfidence action -> yes
       - AlwaysNoConfidence + other action -> no
       - Otherwise (no delegation or key/script DRep) -> no

    Spec ref: Conway formal spec, Section 6 (default SPO vote).
    Haskell ref: ``spoAcceptedRatio`` in
        ``Cardano.Ledger.Conway.Rules.Ratify``

    Args:
        pool_id: 28-byte pool key hash.
        action_type: The governance action type being voted on.
        protocol_version_major: Current major protocol version.
        reward_account_delegations: Pool reward account credential -> DRep.

    Returns:
        One of DefaultVote.YES, DefaultVote.NO, DefaultVote.ABSTAIN.
    """
    # HardForkInitiation: non-voters always abstain
    if action_type == GovActionType.HARD_FORK_INITIATION:
        return DefaultVote.ABSTAIN

    # Bootstrap phase (PV < 10): non-voters abstain
    if protocol_version_major < 10:
        return DefaultVote.ABSTAIN

    # PV >= 10: check reward account delegation
    drep = reward_account_delegations.get(pool_id)
    if drep is None:
        return DefaultVote.NO

    if drep.drep_type == DRepType.ALWAYS_ABSTAIN:
        return DefaultVote.ABSTAIN

    if drep.drep_type == DRepType.ALWAYS_NO_CONFIDENCE:
        if action_type == GovActionType.NO_CONFIDENCE:
            return DefaultVote.YES
        return DefaultVote.NO

    # Key/script DRep delegation — default is No
    return DefaultVote.NO


# ---------------------------------------------------------------------------
# Ratification
# ---------------------------------------------------------------------------


def _threshold_met(
    yes_count: int,
    total_count: int,
    threshold: tuple[int, int],
) -> bool:
    """Check if a voting threshold is met.

    Uses integer arithmetic to avoid floating point:
        yes_count * denominator >= threshold_numerator * total_count

    Args:
        yes_count: Number of yes votes.
        total_count: Total eligible voters (excluding abstentions in some cases).
        threshold: (numerator, denominator) tuple.

    Returns:
        True if the threshold is met.
    """
    if total_count == 0:
        return False
    num, denom = threshold
    return yes_count * denom >= num * total_count


def check_ratification(
    action_id: GovActionId,
    gov_state: GovernanceState,
    params: ConwayProtocolParams,
    thresholds: RatificationThresholds | None = None,
) -> bool:
    """Check if a governance action has been ratified.

    Ratification requires meeting all applicable thresholds for the
    action type. InfoActions are automatically ratified.

    Spec ref: Conway formal spec, Section 6 (Ratification).
    Haskell ref: ``ratifyAction`` in
        ``Cardano.Ledger.Conway.Rules.Ratify``

    Args:
        action_id: The governance action to check.
        gov_state: Current governance state with votes.
        params: Conway protocol parameters.
        thresholds: Override thresholds (default: from action type).

    Returns:
        True if the action is ratified.
    """
    if action_id not in gov_state.proposals:
        return False

    proposal = gov_state.proposals[action_id]
    action_type = proposal.gov_action.action_type

    # InfoAction is automatically ratified
    if action_type == GovActionType.INFO_ACTION:
        return True

    if thresholds is None:
        thresholds = DEFAULT_RATIFICATION_THRESHOLDS.get(
            action_type,
            RatificationThresholds(),
        )

    # Collect votes for this action
    action_votes = gov_state.votes.get(action_id, {})

    # --- CC threshold ---
    if thresholds.cc_threshold is not None:
        cc_yes = 0
        cc_total = len(gov_state.committee)
        for voter, procedure in action_votes.items():
            if voter.role == VoterRole.CONSTITUTIONAL_COMMITTEE:
                if procedure.vote == Vote.YES:
                    cc_yes += 1
        if not _threshold_met(cc_yes, cc_total, thresholds.cc_threshold):
            return False

    # --- DRep threshold (stake-weighted) ---
    # Spec ref: Conway formal spec, Section 6 — DRep votes are weighted
    # by delegated stake, not counted equally.
    # Haskell ref: ``ratifyAction`` DRep stake calculation in
    #     ``Cardano.Ledger.Conway.Rules.Ratify``
    if thresholds.drep_threshold is not None:
        drep_yes_stake = 0
        drep_total_stake = 0

        # Calculate total active DRep stake
        if gov_state.drep_stake:
            # Stake-weighted mode: use delegated stake per DRep
            # (DRep expiry is RATIFY's, m7.4.17; the stake is the pulser's, m7.4.16)
            for drep_cred in gov_state.dreps:
                drep_total_stake += gov_state.drep_stake.get(drep_cred, 0)

            for voter, procedure in action_votes.items():
                if voter.role == VoterRole.DREP:
                    stake = gov_state.drep_stake.get(voter.credential, 0)
                    if procedure.vote == Vote.YES:
                        drep_yes_stake += stake
        else:
            # Fallback: count-based (backwards compatible for tests without stake)
            drep_total_stake += len(gov_state.dreps)
            for voter, procedure in action_votes.items():
                if voter.role == VoterRole.DREP and procedure.vote == Vote.YES:
                    drep_yes_stake += 1

        if not _threshold_met(drep_yes_stake, drep_total_stake, thresholds.drep_threshold):
            return False

    # --- SPO threshold (stake-weighted) ---
    # Spec ref: Conway formal spec, Section 6 — SPO votes weighted by pool stake.
    # Haskell ref: ``spoAcceptedRatio`` in
    #     ``Cardano.Ledger.Conway.Rules.Ratify``
    #
    # CONSENSUS-CRITICAL: We must iterate ALL pools in the stake distribution,
    # not just those that voted. Non-voting pools get a default vote based on
    # protocol version and their reward account's DRep delegation.
    #
    # ratio = yesStake / (totalActiveStake - abstainStake)
    if thresholds.spo_threshold is not None:
        spo_yes_stake = 0
        spo_abstain_stake = 0
        spo_total_stake = 0

        if gov_state.pool_stake:
            # Build lookup: pool_id -> Vote for pools that voted explicitly
            explicit_votes: dict[bytes, Vote] = {}
            for voter, procedure in action_votes.items():
                if voter.role == VoterRole.STAKE_POOL:
                    explicit_votes[voter.credential] = procedure.vote

            pv_major = gov_state.current_protocol_version[0]

            # Iterate ALL pools in the stake distribution
            for pool_id, stake in gov_state.pool_stake.items():
                spo_total_stake += stake

                if pool_id in explicit_votes:
                    # Pool voted explicitly
                    vote = explicit_votes[pool_id]
                    if vote == Vote.YES:
                        spo_yes_stake += stake
                    elif vote == Vote.ABSTAIN:
                        spo_abstain_stake += stake
                    # Vote.NO: stays in denominator, nothing to add
                else:
                    # Pool did NOT vote — apply default vote logic
                    dv = default_stake_pool_vote(
                        pool_id,
                        action_type,
                        pv_major,
                        gov_state.reward_account_delegations,
                    )
                    if dv == DefaultVote.YES:
                        spo_yes_stake += stake
                    elif dv == DefaultVote.ABSTAIN:
                        spo_abstain_stake += stake
                    # DefaultVote.NO: stays in denominator

            # Effective denominator excludes abstainers
            effective_denominator = spo_total_stake - spo_abstain_stake
        else:
            # Fallback: count-based (for backwards-compatible tests without stake)
            effective_denominator = 0
            for voter, procedure in action_votes.items():
                if voter.role == VoterRole.STAKE_POOL:
                    if procedure.vote == Vote.ABSTAIN:
                        continue
                    effective_denominator += 1
                    if procedure.vote == Vote.YES:
                        spo_yes_stake += 1

        # When denominator is 0 (all abstain), ratio is 0 -> threshold not met.
        # _threshold_met already returns False when total_count == 0, so we
        # can always call it.
        if not _threshold_met(spo_yes_stake, effective_denominator, thresholds.spo_threshold):
            return False

    # --- Committee min size check ---
    # Spec ref: Conway formal spec, committeeMinSize parameter.
    # Haskell ref: ``ratifyAction`` committee size check in
    #     ``Cardano.Ledger.Conway.Rules.Ratify``
    if thresholds.cc_threshold is not None:
        if len(gov_state.committee) < params.committee_min_size:
            return False

    return True


# ---------------------------------------------------------------------------
# No confidence effects
# ---------------------------------------------------------------------------


def apply_no_confidence(
    gov_state: GovernanceState,
) -> GovernanceState:
    """Apply the effects of a NoConfidence action being enacted.

    When NoConfidence passes, the constitutional committee is dissolved.
    All CC members are removed.

    Spec ref: Conway formal spec, NoConfidence enactment.
    Haskell ref: ``enactNoConfidence`` in
        ``Cardano.Ledger.Conway.Rules.Enact``

    Args:
        gov_state: Current governance state.

    Returns:
        New GovernanceState with the committee dissolved.
    """
    new_state = deepcopy(gov_state)
    new_state.committee.clear()
    return new_state


# ---------------------------------------------------------------------------
# Proposal expiry
# ---------------------------------------------------------------------------


def expire_proposals(
    gov_state: GovernanceState,
    current_epoch: int,
    proposal_epochs: dict[GovActionId, int],
    params: ConwayProtocolParams,
) -> GovernanceState:
    """Remove expired proposals from governance state.

    Proposals expire after ``govActionLifetime`` epochs from the epoch
    they were submitted.

    Spec ref: Conway formal spec, proposal expiry at epoch boundary.
    Haskell ref: ``processProposals`` in
        ``Cardano.Ledger.Conway.Rules.Epoch``

    Args:
        gov_state: Current governance state.
        current_epoch: Current epoch number.
        proposal_epochs: Map from action_id -> epoch when proposed.
        params: Conway protocol parameters.

    Returns:
        New GovernanceState with expired proposals removed.
    """
    new_state = deepcopy(gov_state)

    expired_ids = []
    for action_id, proposed_epoch in proposal_epochs.items():
        if current_epoch - proposed_epoch > params.gov_action_lifetime:
            expired_ids.append(action_id)

    for action_id in expired_ids:
        new_state.proposals.pop(action_id, None)
        new_state.votes.pop(action_id, None)

    return new_state


# ---------------------------------------------------------------------------
# Reference script size validation (Conway-era)
# ---------------------------------------------------------------------------


def validate_tx_ref_scripts_size(
    ref_script_sizes: list[int],
    max_ref_script_size: int = 204800,
) -> list[str]:
    """Validate that total reference script size does not exceed the limit.

    In Conway (and late Babbage), the total serialized size of all reference
    scripts used by a transaction must not exceed ``maxRefScriptSizePerTx``.
    This function takes pre-computed sizes to avoid coupling to UTxO lookup.

    Spec ref: Conway formal spec, ``TxRefScriptsSizeTooBig`` predicate failure.
    Haskell ref: ``ConwayUtxoPredFailure`` ``TxRefScriptsSizeTooBig`` in
        ``Cardano.Ledger.Conway.Rules.Utxo``

    Args:
        ref_script_sizes: List of individual reference script sizes in bytes.
        max_ref_script_size: Maximum total bytes (default: 204800 = 200KB).

    Returns:
        List of error strings (empty = valid).
    """
    total = sum(ref_script_sizes)
    if total > max_ref_script_size:
        return [
            f"TxRefScriptsSizeTooBig: total_ref_script_size={total}, max={max_ref_script_size}"
        ]
    return []


# ---------------------------------------------------------------------------
# Withdrawal delegation validation (Conway-specific)
# ---------------------------------------------------------------------------


def validate_withdrawal_delegation(
    withdrawal_credential: bytes,
    gov_state: GovernanceState,
) -> list[str]:
    """Validate that a reward withdrawal credential has delegated to a DRep.

    Conway requires that any stake credential withdrawing rewards must have
    delegated its voting power to a DRep (including AlwaysAbstain or
    AlwaysNoConfidence). This prevents undelegated stake from withdrawing
    without participating in governance.

    Spec ref: Conway formal spec, ``UTXOW`` rule, withdrawal delegation check.
    Haskell ref: ``ConwayUtxowPredFailure`` ``WithdrawalsNotInRewardsDELEGS``
        and ``notDelegatedAddrs`` check in
        ``Cardano.Ledger.Conway.Rules.Utxow``

    Args:
        withdrawal_credential: 28-byte stake credential hash.
        gov_state: Current governance state with DRep delegations.

    Returns:
        List of error strings (empty = valid).
    """
    if withdrawal_credential not in gov_state.drep_delegations:
        return [
            f"WithdrawalNotDelegated: stake credential "
            f"{withdrawal_credential.hex()[:16]}... has not delegated "
            f"voting power to any DRep"
        ]
    return []


# ---------------------------------------------------------------------------
# Error type
# ---------------------------------------------------------------------------


class ConwayGovernanceError(Exception):
    """Raised when a Conway governance operation fails validation.

    Attributes:
        message: Human-readable error description.
    """

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


class ConwayValidationError(Exception):
    """Raised when a Conway transaction or block fails validation.

    Attributes:
        errors: List of human-readable error descriptions.
    """

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__(f"Conway validation failed: {'; '.join(errors)}")
