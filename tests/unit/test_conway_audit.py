"""Conway-era audit gap tests from the Haskell test audit.

Tests cover missing governance validation:
    10. SPO voting role
    12. Hard fork initiation validation
    13. Treasury withdrawal validation

Stake-weighted voting, committee quorum and no-confidence effects (items 9, 11
and 14) are the RATIFY and ENACT rules' (M7.4.17), tested in
packages/vibe-cardano/tests/ledger/eras/conway/test_ratify_*.py.

Spec references:
    - Conway ledger formal spec, Section 5 (Governance)
    - CIP-1694 (on-chain governance)
    - ``cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Gov.hs``
"""

from __future__ import annotations

import hashlib

from vibe.cardano.ledger.conway import (
    validate_hard_fork_initiation,
    validate_spo_vote,
    validate_treasury_withdrawals,
    validate_voting_procedures,
)
from vibe.cardano.ledger.conway_types import (
    Anchor,
    ConwayProtocolParams,
    GovAction,
    GovActionId,
    GovActionType,
    GovernanceState,
    ProposalProcedure,
    Vote,
    Voter,
    VoterRole,
    VotingProcedure,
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
    return GovActionId(tx_id=make_tx_id_bytes(seed), gov_action_index=0)


def make_proposal(
    seed: int = 0,
    action_type: GovActionType = GovActionType.INFO_ACTION,
    deposit: int | None = None,
    payload=None,
) -> ProposalProcedure:
    """Create a test proposal procedure."""
    if deposit is None:
        deposit = TEST_PARAMS.gov_action_deposit
    return ProposalProcedure(
        deposit=deposit,
        return_addr=make_reward_addr(seed),
        gov_action=GovAction(action_type=action_type, payload=payload),
        anchor=make_anchor(seed),
    )


# ---------------------------------------------------------------------------
# Test 10: SPO voting role
# ---------------------------------------------------------------------------


class TestSPOVotingRole:
    """Test that stake pool operators can vote on governance actions,
    specifically HardForkInitiation which requires SPO votes.

    Spec ref: Conway formal spec, Section 6 — SPO voting thresholds.
    Haskell ref: SPO vote handling in ``Cardano.Ledger.Conway.Rules.Ratify``
    """

    def test_unregistered_spo_vote_rejected(self):
        """SPO not in registered_pools should fail validation."""
        spo_cred = make_credential(99)
        state = GovernanceState(
            registered_pools={make_credential(1), make_credential(2)},
        )

        voter = Voter(role=VoterRole.STAKE_POOL, credential=spo_cred)
        errors = validate_spo_vote(voter, state)
        assert any("VoterNotAuthorized" in e for e in errors)

    def test_registered_spo_vote_passes(self):
        """Registered SPO should pass vote validation."""
        spo_cred = make_credential(1)
        state = GovernanceState(
            registered_pools={spo_cred},
        )

        voter = Voter(role=VoterRole.STAKE_POOL, credential=spo_cred)
        errors = validate_spo_vote(voter, state)
        assert errors == []

    def test_spo_vote_in_voting_procedures(self):
        """SPO vote validation should be integrated into validate_voting_procedures."""
        spo_cred = make_credential(99)
        state, action_ids = _make_gov_state_with_proposals(1)
        state.registered_pools = {make_credential(1)}  # spo_cred NOT registered

        voter = Voter(role=VoterRole.STAKE_POOL, credential=spo_cred)
        procedures = {
            voter: {action_ids[0]: VotingProcedure(vote=Vote.YES)},
        }

        errors = validate_voting_procedures(procedures, state, 0, TEST_PARAMS)
        assert any("VoterNotAuthorized" in e for e in errors)


# ---------------------------------------------------------------------------
# Test 12: Hard fork initiation validation
# ---------------------------------------------------------------------------


class TestHardForkInitiationValidation:
    """Test specific validation for HardForkInitiation: must specify
    a valid target protocol version exactly one major version higher.

    Spec ref: Conway formal spec, HardForkInitiation validation.
    Haskell ref: ``HardForkInitiation`` validation in
        ``Cardano.Ledger.Conway.Rules.Gov``
    """

    def test_valid_hard_fork_version(self):
        """Valid hard fork: current (9,0) -> target (10,0)."""
        action = GovAction(
            action_type=GovActionType.HARD_FORK_INITIATION,
            payload=(10, 0),
        )
        state = GovernanceState(current_protocol_version=(9, 0))
        errors = validate_hard_fork_initiation(action, state)
        assert errors == []

    def test_same_major_version_fails(self):
        """Target with same major version should fail."""
        action = GovAction(
            action_type=GovActionType.HARD_FORK_INITIATION,
            payload=(9, 1),
        )
        state = GovernanceState(current_protocol_version=(9, 0))
        errors = validate_hard_fork_initiation(action, state)
        assert any("VersionMismatch" in e for e in errors)

    def test_skip_major_version_fails(self):
        """Skipping a major version should fail."""
        action = GovAction(
            action_type=GovActionType.HARD_FORK_INITIATION,
            payload=(11, 0),
        )
        state = GovernanceState(current_protocol_version=(9, 0))
        errors = validate_hard_fork_initiation(action, state)
        assert any("VersionMismatch" in e for e in errors)

    def test_missing_version_payload_fails(self):
        """HardForkInitiation without a version payload should fail."""
        action = GovAction(
            action_type=GovActionType.HARD_FORK_INITIATION,
            payload=None,
        )
        state = GovernanceState(current_protocol_version=(9, 0))
        errors = validate_hard_fork_initiation(action, state)
        assert any("MissingVersion" in e for e in errors)

    def test_non_hard_fork_action_ignored(self):
        """Non-HardForkInitiation actions should return no errors."""
        action = GovAction(action_type=GovActionType.INFO_ACTION)
        state = GovernanceState()
        errors = validate_hard_fork_initiation(action, state)
        assert errors == []


# ---------------------------------------------------------------------------
# Test 13: Treasury withdrawal validation
# ---------------------------------------------------------------------------


class TestTreasuryWithdrawalValidation:
    """Test that TreasuryWithdrawals validates withdrawal amounts are positive
    and destinations are valid reward addresses.

    Spec ref: Conway formal spec, TreasuryWithdrawals validation.
    Haskell ref: ``TreasuryWithdrawals`` validation in
        ``Cardano.Ledger.Conway.Rules.Gov``
    """

    def test_valid_withdrawal(self):
        """Valid treasury withdrawal with positive amounts and good addresses."""
        addr = make_reward_addr(0)
        action = GovAction(
            action_type=GovActionType.TREASURY_WITHDRAWALS,
            payload={addr: 1_000_000},
        )
        errors = validate_treasury_withdrawals(action)
        assert errors == []

    def test_zero_amount_fails(self):
        """Zero withdrawal amount should fail."""
        addr = make_reward_addr(0)
        action = GovAction(
            action_type=GovActionType.TREASURY_WITHDRAWALS,
            payload={addr: 0},
        )
        errors = validate_treasury_withdrawals(action)
        assert any("NonPositiveAmount" in e for e in errors)

    def test_negative_amount_fails(self):
        """Negative withdrawal amount should fail."""
        addr = make_reward_addr(0)
        action = GovAction(
            action_type=GovActionType.TREASURY_WITHDRAWALS,
            payload={addr: -100},
        )
        errors = validate_treasury_withdrawals(action)
        assert any("NonPositiveAmount" in e for e in errors)

    def test_invalid_address_fails(self):
        """Non-29-byte reward address should fail."""
        bad_addr = b"\x00" * 10
        action = GovAction(
            action_type=GovActionType.TREASURY_WITHDRAWALS,
            payload={bad_addr: 1_000_000},
        )
        errors = validate_treasury_withdrawals(action)
        assert any("InvalidAddr" in e for e in errors)

    def test_empty_payload_fails(self):
        """Treasury withdrawal with None payload should fail."""
        action = GovAction(
            action_type=GovActionType.TREASURY_WITHDRAWALS,
            payload=None,
        )
        errors = validate_treasury_withdrawals(action)
        assert any("TreasuryWithdrawalsEmpty" in e for e in errors)

    def test_multiple_withdrawals(self):
        """Multiple valid withdrawals in one action should pass."""
        addr1 = make_reward_addr(0)
        addr2 = make_reward_addr(1)
        action = GovAction(
            action_type=GovActionType.TREASURY_WITHDRAWALS,
            payload={addr1: 1_000_000, addr2: 2_000_000},
        )
        errors = validate_treasury_withdrawals(action)
        assert errors == []


# ---------------------------------------------------------------------------
# Helper used by SPO test
# ---------------------------------------------------------------------------


def _make_gov_state_with_proposals(
    num_proposals: int = 1,
) -> tuple[GovernanceState, list[GovActionId]]:
    """Create a governance state with active proposals."""
    state = GovernanceState()
    ids = []
    for i in range(num_proposals):
        action_id = make_gov_action_id(i)
        state.proposals[action_id] = make_proposal(i)
        state.votes[action_id] = {}
        ids.append(action_id)
    return state, ids
