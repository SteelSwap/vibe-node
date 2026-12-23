"""Tests for vibe.cardano.consensus.hfc: the era-translation stubs.

``translate_ledger_state`` and ``translate_through_eras`` are stubs until plan
module 3.12 ports ``Ouroboros.Consensus.Cardano.CanHardFork``'s translations.
The era history these tests once covered (``HardForkConfig``,
``slot_to_epoch_hfc``, ``PastHorizonError``, ``HFCState``,
``invariant_check``) was deleted by m7.3.4: the port of
``Ouroboros.Consensus.HardFork.History`` is
``vibe.cardano.consensus.hardfork.history`` and is checked against Haskell's
own answers in tests/conformance/consensus/test_hfc_history_replay.py.
"""

from __future__ import annotations

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hfc import translate_ledger_state, translate_through_eras

# ---------------------------------------------------------------------------
# State translation
# ---------------------------------------------------------------------------


class TestStateTranslation:
    """Test that state translation functions don't crash and produce correct metadata."""

    def test_byron_to_shelley(self) -> None:
        result = translate_ledger_state(CardanoEra.BYRON, CardanoEra.SHELLEY, {}, {})
        assert result.era == CardanoEra.SHELLEY
        assert result.metadata["transition"] == "byron_to_shelley"

    def test_shelley_to_allegra(self) -> None:
        result = translate_ledger_state(CardanoEra.SHELLEY, CardanoEra.ALLEGRA, {}, {})
        assert result.era == CardanoEra.ALLEGRA

    def test_allegra_to_mary(self) -> None:
        result = translate_ledger_state(CardanoEra.ALLEGRA, CardanoEra.MARY, {}, {})
        assert result.era == CardanoEra.MARY

    def test_mary_to_alonzo(self) -> None:
        result = translate_ledger_state(CardanoEra.MARY, CardanoEra.ALONZO, {}, {})
        assert result.era == CardanoEra.ALONZO

    def test_alonzo_to_babbage(self) -> None:
        result = translate_ledger_state(CardanoEra.ALONZO, CardanoEra.BABBAGE, {}, {})
        assert result.era == CardanoEra.BABBAGE

    def test_babbage_to_conway(self) -> None:
        result = translate_ledger_state(CardanoEra.BABBAGE, CardanoEra.CONWAY, {}, {})
        assert result.era == CardanoEra.CONWAY

    def test_skip_era_raises(self) -> None:
        """Cannot skip an era (e.g., Byron -> Mary)."""
        with pytest.raises(ValueError, match="one era at a time"):
            translate_ledger_state(CardanoEra.BYRON, CardanoEra.MARY, {}, {})

    def test_same_era_raises(self) -> None:
        """Cannot translate to the same era."""
        with pytest.raises(ValueError, match="one era at a time"):
            translate_ledger_state(CardanoEra.SHELLEY, CardanoEra.SHELLEY, {}, {})

    def test_backward_raises(self) -> None:
        """Cannot translate backward."""
        with pytest.raises(ValueError, match="one era at a time"):
            translate_ledger_state(CardanoEra.CONWAY, CardanoEra.BABBAGE, {}, {})

    def test_utxo_passthrough(self) -> None:
        """UTxO set is passed through in stub translations."""
        utxo = {"key": "value"}
        result = translate_ledger_state(CardanoEra.SHELLEY, CardanoEra.ALLEGRA, utxo, {})
        assert result.utxo_set == utxo

    def test_params_passthrough(self) -> None:
        """Protocol params are passed through in stub translations."""
        params = {"min_fee": 44}
        result = translate_ledger_state(CardanoEra.ALLEGRA, CardanoEra.MARY, {}, params)
        assert result.protocol_params == params


class TestTranslateThroughEras:
    """Test multi-era translation chaining."""

    def test_same_era_noop(self) -> None:
        result = translate_through_eras(CardanoEra.BYRON, CardanoEra.BYRON, {}, {})
        assert result.era == CardanoEra.BYRON

    def test_single_step(self) -> None:
        result = translate_through_eras(CardanoEra.BYRON, CardanoEra.SHELLEY, {}, {})
        assert result.era == CardanoEra.SHELLEY

    def test_full_chain(self) -> None:
        """Translate from Byron all the way to Conway."""
        result = translate_through_eras(CardanoEra.BYRON, CardanoEra.CONWAY, {}, {})
        assert result.era == CardanoEra.CONWAY

    def test_partial_chain(self) -> None:
        """Translate from Shelley to Babbage (4 steps)."""
        result = translate_through_eras(CardanoEra.SHELLEY, CardanoEra.BABBAGE, {}, {})
        assert result.era == CardanoEra.BABBAGE

    def test_backward_raises(self) -> None:
        with pytest.raises(ValueError, match="Cannot translate backward"):
            translate_through_eras(CardanoEra.CONWAY, CardanoEra.BYRON, {}, {})
