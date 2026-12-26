"""Tests for the legacy Conway types (governance action and DRep types, error types).

Proposal and vote validation is the GOV rule's now, tested by its GovSpec
transcription (packages/vibe-cardano/tests/ledger/eras/conway/test_gov_spec_imp.py);
ratification, expiry and enactment are the RATIFY and ENACT rules' (M7.4.17), tested in
packages/vibe-cardano/tests/ledger/eras/conway/test_ratify_*.py.

Spec references:
    - Conway ledger formal spec, Section 5 (Governance)
    - Conway ledger formal spec, Section 6 (Ratification)
    - CIP-1694 (on-chain governance)
    - ``cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Gov.hs``

The DRep certificate and vote-delegation tests went with the flat handlers in m7.4.10
(DELEG: tests/ledger/eras/conway/test_deleg_spec_imp.py; GOVCERT: m7.4.11).
"""

from __future__ import annotations

import hashlib

import pytest

from vibe.cardano.ledger.conway import (
    ConwayGovernanceError,
    ConwayValidationError,
)
from vibe.cardano.ledger.conway_types import (
    ConwayProtocolParams,
    DRep,
    DRepType,
    GovActionType,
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


# ---------------------------------------------------------------------------
# Governance action type tests
# ---------------------------------------------------------------------------


class TestGovActionTypes:
    """Tests for governance action type enumeration."""

    def test_all_action_types_defined(self):
        """All seven Conway governance action types should be defined."""
        assert len(GovActionType) == 7

    def test_info_action_value(self):
        """InfoAction should have value 6."""
        assert GovActionType.INFO_ACTION == 6

    def test_parameter_change_value(self):
        """ParameterChange should have value 0."""
        assert GovActionType.PARAMETER_CHANGE == 0


# ---------------------------------------------------------------------------
# Proposal validation tests
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Voting validation tests
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Ratification tests
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Proposal expiry tests
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# DRep type validation tests
# ---------------------------------------------------------------------------


class TestDRepType:
    """Tests for DRep type validation."""

    def test_key_hash_drep(self):
        """KEY_HASH DRep should require 28-byte credential."""
        cred = make_credential(1)
        drep = DRep(drep_type=DRepType.KEY_HASH, credential=cred)
        assert drep.credential == cred

    def test_script_hash_drep(self):
        """SCRIPT_HASH DRep should require 28-byte credential."""
        cred = make_credential(2)
        drep = DRep(drep_type=DRepType.SCRIPT_HASH, credential=cred)
        assert drep.credential == cred

    def test_always_abstain_no_credential(self):
        """ALWAYS_ABSTAIN should not have a credential."""
        drep = DRep(drep_type=DRepType.ALWAYS_ABSTAIN)
        assert drep.credential is None

    def test_always_no_confidence_no_credential(self):
        """ALWAYS_NO_CONFIDENCE should not have a credential."""
        drep = DRep(drep_type=DRepType.ALWAYS_NO_CONFIDENCE)
        assert drep.credential is None

    def test_key_hash_without_credential_fails(self):
        """KEY_HASH without credential should fail."""
        with pytest.raises(ValueError, match="requires a 28-byte credential"):
            DRep(drep_type=DRepType.KEY_HASH, credential=None)

    def test_always_abstain_with_credential_fails(self):
        """ALWAYS_ABSTAIN with credential should fail."""
        with pytest.raises(ValueError, match="should not have a credential"):
            DRep(drep_type=DRepType.ALWAYS_ABSTAIN, credential=make_credential(1))


# ---------------------------------------------------------------------------
# Error type tests
# ---------------------------------------------------------------------------


class TestErrorTypes:
    """Tests for Conway error types."""

    def test_governance_error(self):
        """ConwayGovernanceError should carry message."""
        err = ConwayGovernanceError("test error")
        assert err.message == "test error"
        assert "test error" in str(err)

    def test_validation_error(self):
        """ConwayValidationError should carry error list."""
        err = ConwayValidationError(["err1", "err2"])
        assert err.errors == ["err1", "err2"]
        assert "err1" in str(err)
        assert "err2" in str(err)


# ---------------------------------------------------------------------------
# Hypothesis property tests
# ---------------------------------------------------------------------------
