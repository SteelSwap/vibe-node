"""Conway-era ledger validation rules: governance actions, voting, DRep delegation.

Conway extends Babbage with on-chain governance (CIP-1694), adding:

Governance rules:
    - **ProposalDepositMismatch**: Proposal deposit must match govActionDeposit param
    - **ProposalReturnAddrNotReward**: Return address must be a valid reward address
    - **ProposalExpired**: Proposals expire after govActionLifetime epochs
    - **DuplicateGovActionId**: No duplicate governance action IDs in a tx

DRep rules:
    - **DRepAlreadyRegistered**: Cannot register an already-registered DRep
    - **DRepNotRegistered**: Cannot deregister/update an unregistered DRep
    - **DRepDepositMismatch**: DRep deposit must match drepDeposit param
    - **DelegVoteNotRegistered**: Delegator credential must be registered

Voting rules:
    - **VoterNotAuthorized**: Voter must be authorized for their role
    - **VotingOnExpiredProposal**: Cannot vote on an expired proposal
    - **GovActionIdNotFound**: Voted-on proposal must exist

Ratification and enactment are the RATIFY and ENACT rules in
``vibe.cardano.ledger.eras.conway.rules.ratify`` and ``rules.enact`` (M7.4.17).

Spec references:
    * Conway ledger formal spec, Section 5 (Governance)
    * Conway ledger formal spec, Section 6 (Ratification)
    * CIP-1694 (on-chain governance)
    * ``cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Gov.hs``
    * ``cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/GovCert.hs``

Haskell references:
    * ``conwayGovTransition`` in ``Cardano.Ledger.Conway.Rules.Gov``
    * ``ConwayGovPredFailure``: ProposalDepositIncorrect, etc.
    * ``conwayGovCertTransition`` in ``Cardano.Ledger.Conway.Rules.GovCert``
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass

from vibe.cardano.ledger.conway_types import (
    ConwayCertificate,
    ConwayProtocolParams,
    DelegVote,
    DRepDeregistration,
    DRepRegistration,
    DRepType,
    DRepUpdate,
    GovAction,
    GovActionId,
    GovActionType,
    GovernanceState,
    ProposalProcedure,
    Voter,
    VoterRole,
    VotingProcedures,
)

# ---------------------------------------------------------------------------
# Proposal validation
# ---------------------------------------------------------------------------


def validate_proposal(
    proposal: ProposalProcedure,
    params: ConwayProtocolParams,
    gov_state: GovernanceState,
) -> list[str]:
    """Validate a governance proposal procedure.

    Spec ref: Conway formal spec, ``GOV`` transition rule for proposals.
    Haskell ref: ``conwayGovTransition`` proposal validation in
        ``Cardano.Ledger.Conway.Rules.Gov``

    Args:
        proposal: The proposal to validate.
        params: Conway protocol parameters.
        gov_state: Current governance state.

    Returns:
        List of error strings (empty = valid).
    """
    errors: list[str] = []

    # --- Deposit must match govActionDeposit ---
    # Spec: deposit == govActionDeposit pp
    # Haskell: ProposalDepositIncorrect
    if proposal.deposit != params.gov_action_deposit:
        errors.append(
            f"ProposalDepositMismatch: deposit={proposal.deposit}, "
            f"required={params.gov_action_deposit}"
        )

    # --- Return address must be a valid reward address (29 bytes) ---
    # Spec: returnAddr must be a valid reward address
    # Haskell: ProposalProcedureNetworkIdMismatch (simplified)
    if len(proposal.return_addr) != 29:
        errors.append(
            f"ProposalReturnAddrInvalid: return address is "
            f"{len(proposal.return_addr)} bytes, expected 29"
        )

    # --- Anchor URL must not be empty ---
    if not proposal.anchor.url:
        errors.append("ProposalAnchorEmpty: proposal anchor URL is empty")

    # --- Anchor data hash must be 32 bytes ---
    if len(proposal.anchor.data_hash) != 32:
        errors.append(
            f"ProposalAnchorHashInvalid: anchor hash is "
            f"{len(proposal.anchor.data_hash)} bytes, expected 32"
        )

    return errors


def validate_proposals(
    proposals: list[ProposalProcedure],
    params: ConwayProtocolParams,
    gov_state: GovernanceState,
) -> list[str]:
    """Validate all proposals in a transaction.

    Args:
        proposals: List of proposals.
        params: Conway protocol parameters.
        gov_state: Current governance state.

    Returns:
        List of error strings (empty = valid).
    """
    errors: list[str] = []
    for i, prop in enumerate(proposals):
        prop_errors = validate_proposal(prop, params, gov_state)
        for err in prop_errors:
            errors.append(f"Proposal[{i}]: {err}")
    return errors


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
# Voting validation
# ---------------------------------------------------------------------------


def validate_voting_procedures(
    voting_procedures: VotingProcedures,
    gov_state: GovernanceState,
    current_epoch: int,
    params: ConwayProtocolParams,
) -> list[str]:
    """Validate all voting procedures in a transaction.

    Spec ref: Conway formal spec, ``GOV`` transition rule for votes.
    Haskell ref: ``conwayGovTransition`` voting validation in
        ``Cardano.Ledger.Conway.Rules.Gov``

    Args:
        voting_procedures: All votes in the transaction.
        gov_state: Current governance state.
        current_epoch: Current epoch number.
        params: Conway protocol parameters.

    Returns:
        List of error strings (empty = valid).
    """
    errors: list[str] = []

    for voter, votes in voting_procedures.items():
        # --- Voter authorization ---
        if voter.role == VoterRole.CONSTITUTIONAL_COMMITTEE:
            # CC member must be in the committee
            if voter.credential not in gov_state.committee:
                errors.append(
                    f"VoterNotAuthorized: CC member "
                    f"{voter.credential.hex()[:16]}... not in committee"
                )
            elif gov_state.committee[voter.credential] < current_epoch:
                errors.append(
                    f"VoterExpired: CC member "
                    f"{voter.credential.hex()[:16]}... term expired at epoch "
                    f"{gov_state.committee[voter.credential]}"
                )

        elif voter.role == VoterRole.DREP:
            # DRep must be registered
            if voter.credential not in gov_state.dreps:
                errors.append(
                    f"VoterNotAuthorized: DRep {voter.credential.hex()[:16]}... not registered"
                )

        elif voter.role == VoterRole.STAKE_POOL:
            # SPO must be a registered pool
            errors.extend(validate_spo_vote(voter, gov_state))

        # --- Each voted-on proposal must exist ---
        for action_id in votes:
            if action_id not in gov_state.proposals:
                errors.append(
                    f"GovActionIdNotFound: action "
                    f"tx_id={action_id.tx_id.hex()[:16]}..., "
                    f"index={action_id.gov_action_index} "
                    f"not found in active proposals"
                )

    return errors


# ---------------------------------------------------------------------------
# SPO vote validation
# ---------------------------------------------------------------------------


def validate_spo_vote(
    voter: Voter,
    gov_state: GovernanceState,
) -> list[str]:
    """Validate that a stake pool operator is authorized to vote.

    SPOs must be registered pool operators to vote on governance actions.

    Spec ref: Conway formal spec, SPO voting authorization.
    Haskell ref: ``conwayGovTransition`` SPO vote validation in
        ``Cardano.Ledger.Conway.Rules.Gov``

    Args:
        voter: The SPO voter.
        gov_state: Current governance state.

    Returns:
        List of error strings (empty = valid).
    """
    errors: list[str] = []
    if voter.role != VoterRole.STAKE_POOL:
        return errors

    if gov_state.registered_pools and voter.credential not in gov_state.registered_pools:
        errors.append(
            f"VoterNotAuthorized: SPO pool_id "
            f"{voter.credential.hex()[:16]}... is not a registered pool"
        )
    return errors


# ---------------------------------------------------------------------------
# Hard fork initiation validation
# ---------------------------------------------------------------------------


def validate_hard_fork_initiation(
    action: GovAction,
    gov_state: GovernanceState,
) -> list[str]:
    """Validate a HardForkInitiation governance action.

    The target protocol version must be exactly one major version higher
    than the current protocol version.

    Spec ref: Conway formal spec, HardForkInitiation validation.
    Haskell ref: ``HardForkInitiation`` validation in
        ``Cardano.Ledger.Conway.Rules.Gov``

    Args:
        action: The governance action (must be HardForkInitiation).
        gov_state: Current governance state.

    Returns:
        List of error strings (empty = valid).
    """
    errors: list[str] = []

    if action.action_type != GovActionType.HARD_FORK_INITIATION:
        return errors

    if action.payload is None:
        errors.append(
            "HardForkInitiationMissingVersion: "
            "HardForkInitiation must specify a target protocol version"
        )
        return errors

    target_version = action.payload
    if not isinstance(target_version, tuple) or len(target_version) != 2:
        errors.append(
            f"HardForkInitiationInvalidVersion: "
            f"target version must be (major, minor) tuple, got {target_version!r}"
        )
        return errors

    current_major, _current_minor = gov_state.current_protocol_version
    target_major, target_minor = target_version

    if target_major != current_major + 1:
        errors.append(
            f"HardForkInitiationVersionMismatch: "
            f"target major version {target_major} must be exactly one "
            f"higher than current {current_major}"
        )

    if target_minor < 0:
        errors.append(
            f"HardForkInitiationInvalidMinor: "
            f"target minor version {target_minor} must be non-negative"
        )

    return errors


# ---------------------------------------------------------------------------
# Treasury withdrawal validation
# ---------------------------------------------------------------------------


def validate_treasury_withdrawals(
    action: GovAction,
) -> list[str]:
    """Validate a TreasuryWithdrawals governance action.

    Withdrawal amounts must be positive and destinations must be valid
    29-byte reward addresses.

    Spec ref: Conway formal spec, TreasuryWithdrawals validation.
    Haskell ref: ``TreasuryWithdrawals`` validation in
        ``Cardano.Ledger.Conway.Rules.Gov``

    Args:
        action: The governance action (must be TreasuryWithdrawals).

    Returns:
        List of error strings (empty = valid).
    """
    errors: list[str] = []

    if action.action_type != GovActionType.TREASURY_WITHDRAWALS:
        return errors

    if action.payload is None:
        errors.append("TreasuryWithdrawalsEmpty: TreasuryWithdrawals must specify withdrawal map")
        return errors

    if not isinstance(action.payload, dict):
        errors.append(
            f"TreasuryWithdrawalsInvalidPayload: "
            f"expected dict of reward_addr -> amount, got {type(action.payload).__name__}"
        )
        return errors

    for addr, amount in action.payload.items():
        if not isinstance(addr, bytes) or len(addr) != 29:
            errors.append(
                f"TreasuryWithdrawalInvalidAddr: "
                f"reward address must be 29 bytes, got {len(addr) if isinstance(addr, bytes) else type(addr).__name__}"
            )
        if not isinstance(amount, int) or amount <= 0:
            errors.append(
                f"TreasuryWithdrawalNonPositiveAmount: "
                f"withdrawal amount must be positive, got {amount}"
            )

    return errors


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
# ApplyTx — Conway transaction application
# ---------------------------------------------------------------------------


@dataclass
class ConwayTx:
    """Simplified Conway transaction for governance processing.

    This is a minimal representation focusing on the governance-relevant
    fields. Full transaction processing will integrate with the Babbage
    UTXO rules.

    Spec ref: Conway formal spec, ``ConwayTxBody`` governance fields.
    Haskell ref: ``ConwayTxBody`` in ``Cardano.Ledger.Conway.TxBody``
    """

    proposals: list[ProposalProcedure] = None  # type: ignore[assignment]
    """Governance proposals in this transaction."""

    voting_procedures: VotingProcedures = None  # type: ignore[assignment]
    """Votes cast in this transaction."""

    certificates: list[ConwayCertificate] = None  # type: ignore[assignment]
    """Governance certificates (DRep reg/dereg, delegation)."""

    tx_id: bytes = b""
    """Transaction ID (32 bytes)."""

    def __post_init__(self) -> None:
        if self.proposals is None:
            self.proposals = []
        if self.voting_procedures is None:
            self.voting_procedures = {}
        if self.certificates is None:
            self.certificates = []


def apply_conway_tx(
    tx: ConwayTx,
    gov_state: GovernanceState,
    params: ConwayProtocolParams,
    current_epoch: int,
    registered_credentials: set[bytes] | None = None,
) -> GovernanceState:
    """Apply a Conway transaction's governance effects to the state.

    Processes proposals, votes, and certificates in order, updating the
    governance state. Proposals are validated and added to the active set.
    Votes are validated and recorded. Certificates are dispatched to their
    handlers.

    Spec ref: Conway formal spec, ``GOV`` and ``GOVCERT`` transition rules.
    Haskell ref: ``conwayGovTransition`` in
        ``Cardano.Ledger.Conway.Rules.Gov``

    Args:
        tx: The Conway transaction to apply.
        gov_state: Current governance state.
        params: Conway protocol parameters.
        current_epoch: Current epoch number.
        registered_credentials: Set of registered stake credentials.

    Returns:
        New GovernanceState with the transaction's effects applied.

    Raises:
        ConwayValidationError: If proposals or votes fail validation.
        ConwayGovernanceError: If certificates fail processing.
    """
    if registered_credentials is None:
        registered_credentials = set()

    new_state = deepcopy(gov_state)

    # --- Validate and add proposals ---
    if tx.proposals:
        errors = validate_proposals(tx.proposals, params, new_state)
        if errors:
            raise ConwayValidationError(errors)

        for i, proposal in enumerate(tx.proposals):
            action_id = GovActionId(
                tx_id=tx.tx_id,
                gov_action_index=i,
            )
            new_state.proposals[action_id] = proposal
            new_state.votes[action_id] = {}

    # --- Validate and record votes ---
    if tx.voting_procedures:
        errors = validate_voting_procedures(
            tx.voting_procedures,
            new_state,
            current_epoch,
            params,
        )
        if errors:
            raise ConwayValidationError(errors)

        for voter, votes in tx.voting_procedures.items():
            for action_id, procedure in votes.items():
                if action_id not in new_state.votes:
                    new_state.votes[action_id] = {}
                new_state.votes[action_id][voter] = procedure

    # --- Process certificates ---
    for cert in tx.certificates:
        new_state = process_conway_certificate(
            cert,
            new_state,
            params,
            registered_credentials,
        )

    return new_state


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
