"""Tests for Conway ledger spec gaps.

Tests cover:
    - TxRefScriptsSizeTooBig validation
    - Withdrawal delegation checks (Conway-specific)
    - ApplyTx integration for full Conway transaction processing

Spec references:
    - Conway ledger formal spec, UTXO rule (TxRefScriptsSizeTooBig)
    - Conway ledger formal spec, UTXOW rule (withdrawal delegation check)
    - Conway ledger formal spec, GOV transition rule
    - ``cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Gov.hs``
    - ``cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Utxo.hs``
"""

from __future__ import annotations

import hashlib

from vibe.cardano.ledger.conway import (
    validate_tx_ref_scripts_size,
    validate_withdrawal_delegation,
)
from vibe.cardano.ledger.conway_types import (
    Anchor,
    ConwayProtocolParams,
    DRep,
    DRepType,
    GovAction,
    GovActionId,
    GovActionType,
    GovernanceState,
    ProposalProcedure,
)

# ---------------------------------------------------------------------------
# Fixtures & helpers
# ---------------------------------------------------------------------------


TEST_PARAMS = ConwayProtocolParams(
    min_fee_a=1,
    min_fee_b=100,
    max_tx_size=16384,
    drep_deposit=500_000_000,
    drep_activity=20,
    gov_action_lifetime=6,
    gov_action_deposit=100_000_000_000,
    committee_min_size=7,
    committee_max_term_length=146,
)


def make_credential(seed: int = 0) -> bytes:
    """Create a deterministic 28-byte credential hash."""
    return hashlib.blake2b(seed.to_bytes(4, "big"), digest_size=28).digest()


def make_tx_id_bytes(seed: int = 0) -> bytes:
    """Create a deterministic 32-byte tx ID."""
    return hashlib.blake2b(seed.to_bytes(4, "big"), digest_size=32).digest()


def make_anchor(seed: int = 0) -> Anchor:
    """Create a test anchor."""
    data_hash = hashlib.blake2b(f"anchor-{seed}".encode(), digest_size=32).digest()
    return Anchor(url=f"https://example.com/proposal-{seed}", data_hash=data_hash)


def make_reward_addr(seed: int = 0) -> bytes:
    """Create a 29-byte reward address."""
    return b"\xe0" + make_credential(seed)


def make_gov_action_id(seed: int = 0) -> GovActionId:
    """Create a test governance action ID."""
    return GovActionId(
        tx_id=make_tx_id_bytes(seed),
        gov_action_index=0,
    )


def make_proposal(
    seed: int = 0,
    action_type: GovActionType = GovActionType.INFO_ACTION,
    deposit: int | None = None,
) -> ProposalProcedure:
    """Create a test proposal procedure."""
    if deposit is None:
        deposit = TEST_PARAMS.gov_action_deposit
    return ProposalProcedure(
        deposit=deposit,
        return_addr=make_reward_addr(seed),
        gov_action=GovAction(action_type=action_type),
        anchor=make_anchor(seed),
    )


class TestTxRefScriptsSizeTooBig:
    """Tests for reference script size limit validation.

    Spec ref: Conway formal spec, ``TxRefScriptsSizeTooBig`` predicate failure.
    Haskell ref: ``ConwayUtxoPredFailure`` ``TxRefScriptsSizeTooBig`` in
        ``Cardano.Ledger.Conway.Rules.Utxo``
    """

    def test_within_limit_passes(self):
        """Reference scripts within the 200KB limit should pass."""
        sizes = [50_000, 50_000, 50_000]  # 150KB total
        errors = validate_tx_ref_scripts_size(sizes)
        assert errors == []

    def test_exceeds_limit_fails(self):
        """Reference scripts exceeding 200KB should produce TxRefScriptsSizeTooBig."""
        sizes = [100_000, 100_000, 50_000]  # 250KB total > 204800
        errors = validate_tx_ref_scripts_size(sizes)
        assert len(errors) == 1
        assert "TxRefScriptsSizeTooBig" in errors[0]
        assert "250000" in errors[0]

    def test_exact_limit_passes(self):
        """Reference scripts exactly at the limit should pass."""
        sizes = [204800]
        errors = validate_tx_ref_scripts_size(sizes)
        assert errors == []

    def test_empty_ref_scripts_passes(self):
        """No reference scripts should pass."""
        errors = validate_tx_ref_scripts_size([])
        assert errors == []

    def test_custom_limit(self):
        """Custom limit should be respected."""
        sizes = [5000]
        errors = validate_tx_ref_scripts_size(sizes, max_ref_script_size=1000)
        assert len(errors) == 1
        assert "TxRefScriptsSizeTooBig" in errors[0]


# ---------------------------------------------------------------------------
# Withdrawal delegation tests (Conway-specific)
# ---------------------------------------------------------------------------


class TestWithdrawalDelegation:
    """Tests for Conway withdrawal delegation requirement.

    Conway requires that reward withdrawals come from stake credentials
    that have delegated voting power to a DRep. This ensures participation
    in governance as a prerequisite for reward withdrawal.

    Spec ref: Conway formal spec, UTXOW rule, withdrawal delegation check.
    Haskell ref: ``notDelegatedAddrs`` check in
        ``Cardano.Ledger.Conway.Rules.Utxow``
    """

    def test_withdrawal_from_delegated_key_succeeds(self):
        """Withdrawal from a credential that has delegated to a DRep
        should produce no errors.
        """
        cred = make_credential(1)
        drep_cred = make_credential(2)
        drep = DRep(drep_type=DRepType.KEY_HASH, credential=drep_cred)

        state = GovernanceState(
            drep_delegations={cred: drep},
        )

        errors = validate_withdrawal_delegation(cred, state)
        assert errors == []

    def test_withdrawal_from_non_delegated_key_fails(self):
        """Withdrawal from a credential that has NOT delegated to any DRep
        should produce WithdrawalNotDelegated error.

        This is a Conway-specific requirement — pre-Conway, withdrawals
        did not require voting delegation.
        """
        cred = make_credential(1)
        state = GovernanceState()  # No delegations

        errors = validate_withdrawal_delegation(cred, state)
        assert len(errors) == 1
        assert "WithdrawalNotDelegated" in errors[0]

    def test_withdrawal_delegated_to_always_abstain_succeeds(self):
        """Delegation to AlwaysAbstain satisfies the withdrawal requirement."""
        cred = make_credential(1)
        drep = DRep(drep_type=DRepType.ALWAYS_ABSTAIN)

        state = GovernanceState(
            drep_delegations={cred: drep},
        )

        errors = validate_withdrawal_delegation(cred, state)
        assert errors == []


# ---------------------------------------------------------------------------
# ApplyTx integration tests
# ---------------------------------------------------------------------------
