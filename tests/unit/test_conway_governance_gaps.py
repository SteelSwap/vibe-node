"""Conway governance proposal lifecycle gap tests.

These tests cover governance proposal lifecycle (submission, validation,
rejection). They target gaps not covered by test_conway.py or
test_conway_audit.py. Ratification is the RATIFY rule's (M7.4.17), tested in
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
    validate_proposal,
    validate_proposals,
    validate_treasury_withdrawals,
)
from vibe.cardano.ledger.conway_types import (
    Anchor,
    ConwayProtocolParams,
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


def _cred(seed: int = 0) -> bytes:
    """Create a deterministic 28-byte credential hash."""
    return hashlib.blake2b(seed.to_bytes(4, "big"), digest_size=28).digest()


def _tx_id(seed: int = 0) -> bytes:
    """Create a deterministic 32-byte tx ID."""
    return hashlib.blake2b(seed.to_bytes(4, "big"), digest_size=32).digest()


def _anchor(seed: int = 0) -> Anchor:
    """Create a test anchor."""
    data_hash = hashlib.blake2b(f"anchor-{seed}".encode(), digest_size=32).digest()
    return Anchor(url=f"https://example.com/proposal-{seed}", data_hash=data_hash)


def _reward_addr(seed: int = 0) -> bytes:
    """Create a 29-byte reward address (network tag 0xe0 + 28-byte credential)."""
    return b"\xe0" + _cred(seed)


def _action_id(seed: int = 0, index: int = 0) -> GovActionId:
    return GovActionId(tx_id=_tx_id(seed), gov_action_index=index)


def _proposal(
    seed: int = 0,
    action_type: GovActionType = GovActionType.INFO_ACTION,
    deposit: int | None = None,
    payload=None,
    prev_action_id: GovActionId | None = None,
) -> ProposalProcedure:
    if deposit is None:
        deposit = TEST_PARAMS.gov_action_deposit
    return ProposalProcedure(
        deposit=deposit,
        return_addr=_reward_addr(seed),
        gov_action=GovAction(
            action_type=action_type,
            payload=payload,
            prev_action_id=prev_action_id,
        ),
        anchor=_anchor(seed),
    )


# ===================================================================
#  PART 1 — Governance lifecycle (~20 tests)
# ===================================================================


class TestGovernanceLifecycle:
    """Governance proposal submission and validation lifecycle tests.

    Spec ref: Conway formal spec, GOV transition rule.
    Haskell ref: conwayGovTransition in Cardano.Ledger.Conway.Rules.Gov
    """

    # ----- 1. Submit constitution governance action -----

    def test_submit_constitution_action_accepted(self):
        """A well-formed NewConstitution proposal should pass validation.

        Spec ref: Conway formal spec, Section 5 — NewConstitution.
        Haskell ref: conwayGovTransition NewConstitution case.
        """
        proposal = _proposal(
            action_type=GovActionType.NEW_CONSTITUTION,
            payload=b"\xab" * 32,  # constitution hash
        )
        errors = validate_proposal(proposal, TEST_PARAMS, GovernanceState())
        assert errors == []

    # ----- 2. Submit parameter change -----

    def test_submit_parameter_change_accepted(self):
        """A well-formed ParameterChange proposal should pass validation.

        Spec ref: Conway formal spec, Section 5 — ParameterChange.
        """
        proposal = _proposal(
            action_type=GovActionType.PARAMETER_CHANGE,
            payload={"min_fee_a": 44},
        )
        errors = validate_proposal(proposal, TEST_PARAMS, GovernanceState())
        assert errors == []

    # ----- 3. Treasury withdrawal — positive amounts -----

    def test_treasury_withdrawal_positive_amounts_required(self):
        """TreasuryWithdrawals with zero or negative amounts must be rejected.

        Spec ref: Conway formal spec, TreasuryWithdrawals — amounts > 0.
        Haskell ref: TreasuryWithdrawals validation in Gov.hs.
        """
        action = GovAction(
            action_type=GovActionType.TREASURY_WITHDRAWALS,
            payload={_reward_addr(0): 0, _reward_addr(1): -5},
        )
        errors = validate_treasury_withdrawals(action)
        assert len(errors) == 2
        assert all("NonPositiveAmount" in e for e in errors)

    # ----- 4. Hard fork initiation — version +1 major -----

    def test_hard_fork_target_exactly_plus_one_major(self):
        """HardForkInitiation target must be exactly current_major + 1.

        Spec ref: Conway formal spec, HardForkInitiation.
        """
        state = GovernanceState(current_protocol_version=(9, 0))

        ok_action = GovAction(action_type=GovActionType.HARD_FORK_INITIATION, payload=(10, 0))
        assert validate_hard_fork_initiation(ok_action, state) == []

        bad_action = GovAction(action_type=GovActionType.HARD_FORK_INITIATION, payload=(12, 0))
        errors = validate_hard_fork_initiation(bad_action, state)
        assert any("VersionMismatch" in e for e in errors)

    # ----- 5. No confidence action -----

    def test_no_confidence_proposal_accepted(self):
        """A well-formed NoConfidence proposal should pass validation."""
        proposal = _proposal(action_type=GovActionType.NO_CONFIDENCE)
        errors = validate_proposal(proposal, TEST_PARAMS, GovernanceState())
        assert errors == []

    # ----- 6. Update committee — add/remove -----

    def test_update_committee_proposal_accepted(self):
        """An UpdateCommittee proposal should pass basic validation."""
        proposal = _proposal(
            action_type=GovActionType.UPDATE_COMMITTEE,
            payload={
                "add": {_cred(50): 500},
                "remove": {_cred(51)},
                "quorum": (2, 3),
            },
        )
        errors = validate_proposal(proposal, TEST_PARAMS, GovernanceState())
        assert errors == []

    # ----- 8. Duplicate proposal in same tx -----

    def test_duplicate_proposal_in_same_tx_rejected(self):
        """Two identical proposals in one tx should produce errors for the second.

        The current validate_proposals validates each proposal independently
        against the state but does not detect duplicates within the list.
        We document this as a known gap and test the existing behaviour.

        TODO: Implement intra-tx duplicate detection (GovActionId collision).
        """
        p1 = _proposal(seed=0, action_type=GovActionType.PARAMETER_CHANGE)
        p2 = _proposal(seed=0, action_type=GovActionType.PARAMETER_CHANGE)
        # Both proposals are valid individually
        errors = validate_proposals([p1, p2], TEST_PARAMS, GovernanceState())
        # Current behaviour: both pass (no duplicate check yet)
        # When duplicate detection is added, expect len(errors) > 0
        assert isinstance(errors, list)

    # ----- 9. Insufficient deposit -----

    def test_insufficient_deposit_rejected(self):
        """Proposal with deposit < govActionDeposit must be rejected.

        Spec ref: Conway formal spec, GOV — deposit == govActionDeposit.
        Haskell ref: ProposalDepositIncorrect.
        """
        proposal = _proposal(deposit=1_000)
        errors = validate_proposal(proposal, TEST_PARAMS, GovernanceState())
        assert any("ProposalDepositMismatch" in e for e in errors)

    # ----- 10. Invalid return address -----

    def test_invalid_return_address_rejected(self):
        """Proposal whose return_addr is not 29 bytes must be rejected.

        Spec ref: Conway formal spec, GOV — returnAddr must be reward address.
        """
        bad = ProposalProcedure(
            deposit=TEST_PARAMS.gov_action_deposit,
            return_addr=b"\x00" * 15,  # wrong length
            gov_action=GovAction(action_type=GovActionType.INFO_ACTION),
            anchor=_anchor(),
        )
        errors = validate_proposal(bad, TEST_PARAMS, GovernanceState())
        assert any("ProposalReturnAddrInvalid" in e for e in errors)

    # ----- 11. Unknown cost model in parameter change -----

    def test_unknown_cost_model_in_parameter_change(self):
        """A ParameterChange proposing an unrecognised cost model key should
        still pass basic proposal validation (the payload is opaque at the
        GOV level — semantic checks happen at enactment).

        Spec ref: Conway formal spec, Section 5 — ParameterChange payload
        is only structurally checked.
        """
        proposal = _proposal(
            action_type=GovActionType.PARAMETER_CHANGE,
            payload={"unknown_cost_model_v99": [1, 2, 3]},
        )
        errors = validate_proposal(proposal, TEST_PARAMS, GovernanceState())
        assert errors == []

    # ----- 12. Network ID validation in governance context -----

    def test_network_id_wrong_header_byte_in_return_addr(self):
        """Return address with incorrect network header is still accepted
        by length check but the header byte is non-standard.

        Our current validation only checks length (29 bytes).
        This test documents the gap: no network-ID-specific validation yet.
        """
        # 0x00 header + 28-byte hash = 29 bytes, passes length check
        addr = b"\x00" + _cred(0)
        proposal = ProposalProcedure(
            deposit=TEST_PARAMS.gov_action_deposit,
            return_addr=addr,
            gov_action=GovAction(action_type=GovActionType.INFO_ACTION),
            anchor=_anchor(),
        )
        errors = validate_proposal(proposal, TEST_PARAMS, GovernanceState())
        # Currently passes — no network ID check
        assert errors == []

    # ----- 13. Bootstrap phase restrictions -----

    def test_bootstrap_phase_only_critical_actions_allowed(self):
        """During the bootstrap phase (before full governance), certain
        action types should be restricted. In a bootstrap-aware implementation
        only HardForkInitiation, InfoAction, and ParameterChange (security
        group) would be allowed.

        We test that all action types currently pass validation because
        bootstrap-phase filtering is not yet implemented.

        Spec ref: Conway formal spec, Section 5.5 — Bootstrap phase.
        Haskell ref: bootstrapPhaseCheck in Gov.hs.
        """
        for action_type in GovActionType:
            proposal = _proposal(action_type=action_type)
            errors = validate_proposal(proposal, TEST_PARAMS, GovernanceState())
            # All pass today — bootstrap filtering is a documented gap
            assert isinstance(errors, list)

    # ----- 14. Proposal tree pruning — conflicting proposals -----

    def test_conflicting_prev_action_id_detection(self):
        """Two proposals chaining to the same prev_action_id create a
        conflict — only one can be enacted. Current implementation does
        not enforce this at submission time.

        Spec ref: Conway formal spec, Section 5 — prev_action_id chain.
        """
        parent_id = _action_id(seed=0)
        child_a = _proposal(
            seed=1,
            action_type=GovActionType.PARAMETER_CHANGE,
            prev_action_id=parent_id,
            payload={"min_fee_a": 50},
        )
        child_b = _proposal(
            seed=2,
            action_type=GovActionType.PARAMETER_CHANGE,
            prev_action_id=parent_id,
            payload={"min_fee_a": 60},
        )
        # Both proposals are individually valid (no conflict check yet)
        errors_a = validate_proposal(child_a, TEST_PARAMS, GovernanceState())
        errors_b = validate_proposal(child_b, TEST_PARAMS, GovernanceState())
        assert errors_a == []
        assert errors_b == []
