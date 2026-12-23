"""Hard Fork Combinator — era dispatch, state translation, and era boundary detection.

The Hard Fork Combinator (HFC) is the mechanism by which Cardano handles
transitions between ledger eras. It dispatches block decoding, ledger rule
application, and protocol parameter lookup to the correct era handler, and
translates ledger state across era boundaries.

Legacy module: nothing on the node's path imports it. Eras are the one
index of ``vibe.cardano.consensus.hardfork.cardano.eras`` (m7.3.2 deleted this
module's own ``Era`` enum, its protocol-version tables and the header-PV
transition detection, which has no Haskell counterpart: transitions come from
the ledger state, plan module 3.12). m7.3.4 deleted the invented era history
(hard-coded transition epochs, ``slot_to_epoch_hfc``, ``PastHorizonError``,
``HFCState``): the history is ``vibe.cardano.consensus.hardfork.history``, a
port of ``Ouroboros.Consensus.HardFork.History``. What is left are the
translation stubs, which module 3.12 replaces; 3.17 deletes the file.

Timeline: Byron -> Shelley -> Allegra -> Mary -> Alonzo -> Babbage -> Conway

Spec references:
    - ouroboros-consensus: Ouroboros.Consensus.HardFork.Combinator
    - ouroboros-consensus: Ouroboros.Consensus.HardFork.History.Summary
    - ouroboros-consensus: Ouroboros.Consensus.HardFork.History.EraParams
    - cardano-node: Cardano.Node.Protocol.Cardano (hardForkTransitions)

Haskell references:
    - ``HardForkBlock`` in ``Ouroboros.Consensus.HardFork.Combinator.Basics``
    - ``EraTranslation`` in ``Ouroboros.Consensus.HardFork.Combinator.Translation``
    - ``interpretQuery`` in ``Ouroboros.Consensus.HardFork.Combinator.Ledger.Query``
    - ``translateLedgerState`` in era-specific translation modules
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra

# ---------------------------------------------------------------------------
# Ledger state translation across era boundaries
# ---------------------------------------------------------------------------


@dataclass
class TranslatedState:
    """Result of translating ledger state across an era boundary.

    This is a generic wrapper that carries the translated state and
    metadata about the translation.

    Attributes:
        era: The target era of the translation.
        utxo_set: The translated UTxO set.
        protocol_params: Translated protocol parameters for the new era.
        metadata: Additional translation metadata (era-specific).
    """

    era: CardanoEra
    utxo_set: Any
    protocol_params: Any
    metadata: dict[str, Any] = field(default_factory=dict)


def translate_ledger_state(
    from_era: CardanoEra,
    to_era: CardanoEra,
    utxo_set: Any,
    protocol_params: Any,
) -> TranslatedState:
    """Translate ledger state from one era to the next.

    State translation happens at era boundaries. Each transition has
    specific requirements for how the UTxO set and protocol parameters
    are converted.

    Spec ref: ``translateLedgerState`` in ouroboros-consensus era translations.
    Haskell ref: ``translateLedgerState*`` in era-specific translation modules
        (e.g., ``Ouroboros.Consensus.Shelley.ShelleyHFC``)

    Major transitions:
        - Byron -> Shelley: Genesis delegation, initial UTxO conversion,
          protocol param translation. This is the most complex translation.
        - Shelley -> Allegra: Add ValidityInterval support (minimal).
        - Allegra -> Mary: Add multi-asset value support.
        - Mary -> Alonzo: Add script/datum/redeemer support, cost models.
        - Alonzo -> Babbage: Add inline datums, reference scripts,
          coinsPerUTxOByte replacing coinsPerUTxOWord.
        - Babbage -> Conway: Add governance state, DRep state.

    Args:
        from_era: Source era.
        to_era: Target era (must be from_era + 1).
        utxo_set: UTxO set in the source era format.
        protocol_params: Protocol parameters in the source era format.

    Returns:
        TranslatedState with the translated state.

    Raises:
        ValueError: If the transition is not a valid single-step transition.
    """
    if to_era != from_era + 1:
        if from_era + 1 <= CardanoEra.CONWAY:
            expected_name = CardanoEra(from_era + 1).name
        else:
            expected_name = f"CardanoEra({from_era + 1})"
        raise ValueError(
            f"Can only translate one era at a time: {from_era.name} -> {to_era.name}. "
            f"Expected {expected_name}."
        )

    if from_era == CardanoEra.BYRON and to_era == CardanoEra.SHELLEY:
        return _translate_byron_to_shelley(utxo_set, protocol_params)
    elif from_era == CardanoEra.SHELLEY and to_era == CardanoEra.ALLEGRA:
        return _translate_shelley_to_allegra(utxo_set, protocol_params)
    elif from_era == CardanoEra.ALLEGRA and to_era == CardanoEra.MARY:
        return _translate_allegra_to_mary(utxo_set, protocol_params)
    elif from_era == CardanoEra.MARY and to_era == CardanoEra.ALONZO:
        return _translate_mary_to_alonzo(utxo_set, protocol_params)
    elif from_era == CardanoEra.ALONZO and to_era == CardanoEra.BABBAGE:
        return _translate_alonzo_to_babbage(utxo_set, protocol_params)
    elif from_era == CardanoEra.BABBAGE and to_era == CardanoEra.CONWAY:
        return _translate_babbage_to_conway(utxo_set, protocol_params)
    else:
        raise ValueError(f"Unknown era transition: {from_era.name} -> {to_era.name}")


def translate_through_eras(
    from_era: CardanoEra,
    to_era: CardanoEra,
    utxo_set: Any,
    protocol_params: Any,
) -> TranslatedState:
    """Translate ledger state through multiple era boundaries.

    Chains single-step translations from ``from_era`` to ``to_era``.

    Args:
        from_era: Source era.
        to_era: Target era (must be >= from_era).
        utxo_set: UTxO set in the source era format.
        protocol_params: Protocol parameters in the source era format.

    Returns:
        TranslatedState with the final translated state.

    Raises:
        ValueError: If to_era < from_era.
    """
    if to_era < from_era:
        raise ValueError(f"Cannot translate backward: {from_era.name} -> {to_era.name}")

    if to_era == from_era:
        return TranslatedState(
            era=from_era,
            utxo_set=utxo_set,
            protocol_params=protocol_params,
        )

    current_utxo = utxo_set
    current_params = protocol_params
    current_era = from_era

    while current_era < to_era:
        next_era = CardanoEra(current_era + 1)
        result = translate_ledger_state(current_era, next_era, current_utxo, current_params)
        current_utxo = result.utxo_set
        current_params = result.protocol_params
        current_era = next_era

    return TranslatedState(
        era=to_era,
        utxo_set=current_utxo,
        protocol_params=current_params,
    )


# ---------------------------------------------------------------------------
# Individual era translations (stubs — full fidelity in conformance testing)
# ---------------------------------------------------------------------------


def _translate_byron_to_shelley(
    utxo_set: Any,
    protocol_params: Any,
) -> TranslatedState:
    """Translate Byron ledger state to Shelley.

    This is the most complex translation — the "big one":
        - Genesis delegation certificates become initial stake distribution
        - Byron UTxO entries (keyed by (tx_id_bytes, index) -> ByronTxOut)
          become Shelley UTxO entries (keyed by TransactionInput -> TransactionOutput)
        - Byron fee parameters (linear model a + b*size) map to Shelley's
          fee params (min_fee_a, min_fee_b)
        - Protocol magic and security parameter carry through
        - Initial reserves = maxLovelaceSupply - sum(utxo)

    Spec ref: Shelley formal spec, genesis block processing.
    Haskell ref: ``translateLedgerStateByronToShelleyWrapper`` in
        ``Ouroboros.Consensus.Cardano.ShelleyBased``

    For now: pass through the UTxO set unchanged. Full translation requires
    conversion between Byron and Shelley UTxO types, which we'll implement
    during conformance testing with real chain data.
    """
    return TranslatedState(
        era=CardanoEra.SHELLEY,
        utxo_set=utxo_set,
        protocol_params=protocol_params,
        metadata={"transition": "byron_to_shelley", "notes": "stub — full translation pending"},
    )


def _translate_shelley_to_allegra(
    utxo_set: Any,
    protocol_params: Any,
) -> TranslatedState:
    """Translate Shelley ledger state to Allegra.

    Minimal translation:
        - UTxO set carries through unchanged (same pycardano types)
        - Protocol parameters carry through (Allegra uses Shelley params)
        - ValidityInterval support is added at the transaction level,
          not the ledger state level

    Haskell ref: ``translateLedgerStateShelleyToAllegra`` in
        ``Ouroboros.Consensus.Shelley.ShelleyHFC``
    """
    return TranslatedState(
        era=CardanoEra.ALLEGRA,
        utxo_set=utxo_set,
        protocol_params=protocol_params,
        metadata={"transition": "shelley_to_allegra"},
    )


def _translate_allegra_to_mary(
    utxo_set: Any,
    protocol_params: Any,
) -> TranslatedState:
    """Translate Allegra ledger state to Mary.

    Key changes:
        - UTxO values conceptually become multi-asset Values (Value = coin + MultiAsset)
        - In practice, existing UTxOs are pure-ADA and pycardano's
          TransactionOutput already supports both int and Value amounts
        - Protocol parameters gain utxo_entry_size_without_val for
          multi-asset min UTxO calculation

    Haskell ref: ``translateLedgerStateAllegraToMary`` in
        ``Ouroboros.Consensus.Shelley.ShelleyHFC``
    """
    return TranslatedState(
        era=CardanoEra.MARY,
        utxo_set=utxo_set,
        protocol_params=protocol_params,
        metadata={"transition": "allegra_to_mary"},
    )


def _translate_mary_to_alonzo(
    utxo_set: Any,
    protocol_params: Any,
) -> TranslatedState:
    """Translate Mary ledger state to Alonzo.

    Key changes:
        - Protocol parameters gain Plutus-related fields:
          execution_unit_prices, max_tx_ex_units, max_block_ex_units,
          collateral_percentage, max_collateral_inputs, coins_per_utxo_word
        - Cost models for PlutusV1 are introduced
        - UTxO set carries through (outputs can now reference datum hashes)

    Haskell ref: ``translateLedgerStateMaryToAlonzo`` in
        ``Ouroboros.Consensus.Shelley.ShelleyHFC``
    """
    return TranslatedState(
        era=CardanoEra.ALONZO,
        utxo_set=utxo_set,
        protocol_params=protocol_params,
        metadata={"transition": "mary_to_alonzo"},
    )


def _translate_alonzo_to_babbage(
    utxo_set: Any,
    protocol_params: Any,
) -> TranslatedState:
    """Translate Alonzo ledger state to Babbage.

    Key changes:
        - coinsPerUTxOWord -> coinsPerUTxOByte (more granular min UTxO)
        - Outputs can now contain inline datums and reference scripts
        - PlutusV2 cost model introduced
        - Collateral return outputs supported

    Haskell ref: ``translateLedgerStateAlonzoToBabbage`` in
        ``Ouroboros.Consensus.Shelley.ShelleyHFC``
    """
    return TranslatedState(
        era=CardanoEra.BABBAGE,
        utxo_set=utxo_set,
        protocol_params=protocol_params,
        metadata={"transition": "alonzo_to_babbage"},
    )


def _translate_babbage_to_conway(
    utxo_set: Any,
    protocol_params: Any,
) -> TranslatedState:
    """Translate Babbage ledger state to Conway.

    Key changes:
        - Governance state initialized (empty proposals, votes, committee)
        - DRep state initialized (empty DRep registry)
        - Protocol parameters gain governance-related fields:
          gov_action_deposit, drep_deposit, gov_action_lifetime, etc.
        - PlutusV3 cost model introduced

    Haskell ref: ``translateLedgerStateBabbageToConway`` in
        ``Ouroboros.Consensus.Shelley.ShelleyHFC``
    """
    return TranslatedState(
        era=CardanoEra.CONWAY,
        utxo_set=utxo_set,
        protocol_params=protocol_params,
        metadata={"transition": "babbage_to_conway"},
    )
