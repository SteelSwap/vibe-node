"""Legacy Conway-era helpers, each replaced by its own M7.4 module.

The GOV rule (proposals and votes, ``ConwayGovPredFailure``) is ported in
``vibe.cardano.ledger.eras.conway.rules.gov`` (M7.4.12); its earlier stand-ins here
(``validate_proposal(s)``, ``validate_voting_procedures``, ``validate_spo_vote``,
``validate_hard_fork_initiation``, ``validate_treasury_withdrawals``, ``apply_conway_tx``)
are gone. Ratification and enactment are the RATIFY and ENACT rules in
``vibe.cardano.ledger.eras.conway.rules.ratify`` and ``rules.enact`` (M7.4.17); the
legacy ``check_ratification``, ``default_stake_pool_vote``, ``apply_no_confidence`` and
``expire_proposals`` are gone too.

The flat DRep and vote-delegation certificate handlers were deleted in m7.4.10:
Conway DELEG is eras/conway/rules/deleg.py; DRep certificates are GOVCERT's (m7.4.11).

What remains: the reference-script size and withdrawal-delegation checks, which the
Conway UTXO and UTXOW ports replace (Haskell: ``TxRefScriptsSizeTooBig``,
``Cardano.Ledger.Conway.Rules.Utxo``; ``WithdrawalsNotInRewardsDELEGS``,
``Cardano.Ledger.Conway.Rules.Utxow``), and the two error types.
"""

from __future__ import annotations

from vibe.cardano.ledger.conway_types import (
    GovernanceState,
)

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
