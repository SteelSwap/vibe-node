"""Conformance tests: Plutus script evaluation against the Haskell node.

Unit-level checks of ExUnits type invariants and cost-model serialization.
(The live Ogmios tier and the Ogmios-JSON fixture checks were removed by
m7.0.2: they compared the Haskell node with itself. Version availability and
cost-model parameter names moved to ``uplc.ledger_api`` (m7.5.3, then the
uplc fork in m7.5.2b) and are tested against the vendored Haskell in
``packages/vibe-cardano/tests/plutus/test_ledger_api_haskell_pin.py``. The plutus system replaces
this file with the plutus-conformance 1.71 corpus, PLU-14.)

Spec references:
    * Alonzo ledger formal spec, Section 4.1 (Script evaluation)
    * Alonzo ledger formal spec, Section 4.2 (Cost models)
    * Alonzo ledger formal spec, Section 4.4 (Evaluating scripts)
    * CIP-0055 (PlutusV3 cost model parameters)

Haskell references:
    * ``evalPlutusScript`` in ``Cardano.Ledger.Alonzo.Plutus.Evaluate``
    * ``CostModel`` in ``Cardano.Ledger.Alonzo.Scripts``
"""

from __future__ import annotations

import pytest

from vibe.cardano.plutus.cost_model import (
    CostModel,
    ExUnits,
    PlutusVersion,
)

# ===================================================================
# Unit-level Plutus cost-model checks
# ===================================================================


class TestExUnitsInvariants:
    """Verify ExUnits type behavior and invariants.

    Spec ref: Alonzo ledger spec, ``ExUnits = (Natural, Natural)``.
    """

    def test_non_negative_invariant(self) -> None:
        """ExUnits must reject negative values."""
        with pytest.raises(ValueError, match="non-negative"):
            ExUnits(mem=-1, steps=0)
        with pytest.raises(ValueError, match="non-negative"):
            ExUnits(mem=0, steps=-1)

    def test_fits_within(self) -> None:
        """fits_within should compare both mem and steps."""
        small = ExUnits(mem=100, steps=200)
        big = ExUnits(mem=1000, steps=2000)
        assert small.fits_within(big)
        assert not big.fits_within(small)

    def test_fits_within_equal(self) -> None:
        """ExUnits should fit within identical budget."""
        eu = ExUnits(mem=500, steps=1000)
        assert eu.fits_within(eu)

    def test_fits_within_partial_exceeds(self) -> None:
        """If mem fits but steps don't, it should not fit."""
        a = ExUnits(mem=100, steps=2000)
        b = ExUnits(mem=1000, steps=1000)
        assert not a.fits_within(b)  # steps exceed


class TestCostModelSerialization:
    """Verify cost model CBOR serialization for script integrity hash.

    The script integrity hash depends on deterministic CBOR encoding of
    cost model parameter vectors.

    Spec ref: Alonzo spec Section 4.5, ``hashScriptIntegrity``.
    """

    def test_serialize_round_trip(self) -> None:
        """Serialized cost model should be valid CBOR."""
        import cbor2

        params = list(range(166))
        cm = CostModel.from_list(PlutusVersion.V1, params)
        serialized = cm.serialize_for_integrity_hash()
        decoded = cbor2.loads(serialized)
        assert decoded == params

    def test_language_ids(self) -> None:
        """Language IDs must be 0-indexed (V1=0, V2=1, V3=2)."""
        cm1 = CostModel.from_list(PlutusVersion.V1, [0] * 166)
        cm2 = CostModel.from_list(PlutusVersion.V2, [0] * 175)
        cm3 = CostModel.from_list(PlutusVersion.V3, [0] * 251)
        assert cm1.language_id == 0
        assert cm2.language_id == 1
        assert cm3.language_id == 2
