"""Alonzo-era types: execution units, redeemers, cost models, script purposes.

Alonzo introduces Plutus script support to Cardano, adding:
    - ExUnits: execution budgets (memory + CPU steps)
    - Redeemers: script inputs paired with execution budgets
    - CostModels: per-language cost parameters for Plutus evaluation
    - ScriptPurpose: the reason a script is being run (spending, minting, etc.)
    - Extended protocol parameters for script execution limits and collateral

Spec references:
    * Alonzo ledger formal spec, Section 4 (Transactions)
    * Alonzo ledger formal spec, Section 5 (Scripts and Validation)
    * Alonzo ledger formal spec, Figure 1 (Protocol parameters)
    * ``cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Scripts.hs``
    * ``cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxWits.hs``
    * ``cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/PParams.hs``

Haskell references:
    * ``ExUnits`` in ``Cardano.Ledger.Alonzo.Scripts``
    * ``Redeemers`` in ``Cardano.Ledger.Alonzo.TxWits``
    * ``CostModels`` in ``Cardano.Ledger.Alonzo.Scripts``
    * ``AlonzoEraPParams`` in ``Cardano.Ledger.Alonzo.PParams``
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import IntEnum
from fractions import Fraction

from vibe.cardano.ledger.allegra_mary import MaryProtocolParams
from vibe.cardano.ledger.core.base_types import NonNegativeInterval

# Re-export shims (rework plan §6, module 5.8): ``ExUnits``, ``Prices`` (was
# ``ExUnitPrices``), ``Language`` and ``CostModels`` have one definition each,
# in ``vibe.cardano.ledger.core.plutus``. The ledger system deletes this module.
from vibe.cardano.ledger.core.plutus.cost_models import (
    CostModels,
    encode_lang_views,
    get_language_view,
    mk_cost_model_lazy,
    mk_cost_models,
)
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, Prices
from vibe.cardano.ledger.core.plutus.language import Language

__all__ = [
    "ALONZO_MAINNET_PARAMS",
    "AlonzoProtocolParams",
    "CertifyingPurpose",
    "CostModels",
    "ExUnits",
    "Language",
    "MintingPurpose",
    "Prices",
    "Redeemer",
    "RedeemerTag",
    "RewardingPurpose",
    "ScriptPurpose",
    "SpendingPurpose",
    "as_cost_models",
    "compute_script_integrity_hash",
]

# ---------------------------------------------------------------------------
# RedeemerTag — script purpose tag in the redeemer map
# ---------------------------------------------------------------------------


class RedeemerTag(IntEnum):
    """Redeemer tag identifying the script purpose.

    Spec ref: Alonzo formal spec, ``RdmrPtr = Tag x Ix``.
    Haskell ref: ``Tag`` in ``Cardano.Ledger.Alonzo.Scripts``

    The integer values match the CBOR encoding used on-chain.
    """

    SPEND = 0
    """Spending a UTxO locked by a Plutus script."""

    MINT = 1
    """Minting tokens under a Plutus minting policy."""

    CERT = 2
    """Certifying (stake delegation, pool registration, etc.)."""

    REWARD = 3
    """Withdrawing rewards from a Plutus-locked reward account."""


# ---------------------------------------------------------------------------
# Redeemer
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Redeemer:
    """A redeemer entry: script input data paired with an execution budget.

    Spec ref: Alonzo formal spec, ``Redeemers = RdmrPtr -> (Data x ExUnits)``.
    Haskell ref: ``Redeemers`` in ``Cardano.Ledger.Alonzo.TxWits``

    The (tag, index) pair forms the ``RdmrPtr`` that identifies which
    script purpose this redeemer is for:
        - (Spend, i): redeemer for the i-th sorted spending input
        - (Mint, i): redeemer for the i-th sorted minting policy
        - (Cert, i): redeemer for the i-th certificate
        - (Reward, i): redeemer for the i-th sorted reward withdrawal
    """

    tag: RedeemerTag
    """Which type of script purpose this redeemer targets."""

    index: int
    """Index into the sorted list of items for this tag."""

    data: bytes
    """Plutus data (PlutusData CBOR encoding). Opaque at this layer."""

    ex_units: ExUnits
    """Execution budget allocated for this script evaluation."""

    def __post_init__(self) -> None:
        if self.index < 0:
            raise ValueError(f"Redeemer index must be non-negative, got {self.index}")


# ---------------------------------------------------------------------------
# ScriptPurpose — resolved from redeemer pointers
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SpendingPurpose:
    """Script purpose: spending a UTxO.

    Spec ref: Alonzo formal spec, ``Spending TxIn``.
    """

    tx_in_id: bytes
    """Transaction ID of the UTxO being spent (32 bytes)."""

    tx_in_index: int
    """Output index of the UTxO being spent."""


@dataclass(frozen=True, slots=True)
class MintingPurpose:
    """Script purpose: minting tokens under a policy.

    Spec ref: Alonzo formal spec, ``Minting PolicyID``.
    """

    policy_id: bytes
    """28-byte policy ID (script hash) of the minting policy."""


@dataclass(frozen=True, slots=True)
class RewardingPurpose:
    """Script purpose: withdrawing rewards from a script-locked account.

    Spec ref: Alonzo formal spec, ``Rewarding StakeCredential``.
    """

    stake_credential: bytes
    """28-byte stake credential hash."""


@dataclass(frozen=True, slots=True)
class CertifyingPurpose:
    """Script purpose: a certificate referencing a script credential.

    Spec ref: Alonzo formal spec, ``Certifying DCert``.
    """

    cert_index: int
    """Index of the certificate in the transaction body."""


# Union type for all script purposes
ScriptPurpose = SpendingPurpose | MintingPurpose | RewardingPurpose | CertifyingPurpose


# ---------------------------------------------------------------------------
# Alonzo protocol parameters
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AlonzoProtocolParams(MaryProtocolParams):
    """Alonzo-era protocol parameters extending Mary.

    Spec ref: Alonzo ledger formal spec, Figure 1 (Protocol parameters).
    Haskell ref: ``AlonzoEraPParams`` in ``Cardano.Ledger.Alonzo.PParams``

    Adds parameters for Plutus script execution, collateral, and
    script integrity verification.
    """

    collateral_percentage: int = 150
    """Collateral must be >= this percentage of total script fees.
    Alonzo mainnet: 150 (i.e., 150% of script fees).

    Spec ref: ``collateralPercentage`` in Alonzo formal spec.
    Haskell ref: ``appCollateralPercentage`` in ``AlonzoEraPParams``
    """

    max_collateral_inputs: int = 3
    """Maximum number of collateral inputs allowed per transaction.
    Alonzo mainnet: 3.

    Spec ref: ``maxCollateralInputs`` in Alonzo formal spec.
    Haskell ref: ``appMaxCollateralInputs`` in ``AlonzoEraPParams``
    """

    cost_models: CostModels = field(default_factory=CostModels)
    """Cost models per Plutus language version.

    Spec ref: ``costmdls`` in Alonzo formal spec.
    Haskell ref: ``appCostModels`` in ``AlonzoEraPParams``
    """

    execution_unit_prices: Prices = field(
        default_factory=lambda: Prices(
            NonNegativeInterval.bound_rational(Fraction(577, 10_000)),
            NonNegativeInterval.bound_rational(Fraction(721, 10_000_000)),
        )
    )
    """Prices for script execution units (Alonzo mainnet: 577/10000 and 721/10000000).

    Spec ref: ``prices`` in Alonzo formal spec.
    Haskell ref: ``appPrices`` in ``AlonzoEraPParams``
    """

    max_tx_ex_units: ExUnits = field(
        default_factory=lambda: ExUnits(mem=10_000_000_000, steps=10_000_000_000_000)
    )
    """Maximum total execution units per transaction.
    Alonzo mainnet: mem=10B, steps=10T (approximately).

    Spec ref: ``maxTxExUnits`` in Alonzo formal spec.
    Haskell ref: ``appMaxTxExUnits`` in ``AlonzoEraPParams``
    """

    max_block_ex_units: ExUnits = field(
        default_factory=lambda: ExUnits(mem=50_000_000_000, steps=40_000_000_000_000)
    )
    """Maximum total execution units per block.
    Alonzo mainnet: mem=50B, steps=40T (approximately).

    Spec ref: ``maxBlockExUnits`` in Alonzo formal spec.
    Haskell ref: ``appMaxBlockExUnits`` in ``AlonzoEraPParams``
    """

    max_val_size: int = 5000
    """Maximum serialized size (in bytes) of a transaction output value.
    Alonzo mainnet: 5000.

    Spec ref: ``maxValSize`` in Alonzo formal spec.
    Haskell ref: ``appMaxValSize`` in ``AlonzoEraPParams``
    """

    coins_per_utxo_word: int = 4310
    """Lovelace per UTxO word for the Alonzo min-UTxO calculation.
    Replaces Mary's minUTxOValue-based formula.
    Alonzo mainnet: 4310.

    Spec ref: ``coinsPerUTxOWord`` in Alonzo formal spec.
    Haskell ref: ``appCoinsPerUTxOWord`` in ``AlonzoEraPParams``
    """


# Alonzo mainnet defaults (genesis-like values for testing)
ALONZO_MAINNET_PARAMS = AlonzoProtocolParams()


# ---------------------------------------------------------------------------
# Script integrity hash computation
# ---------------------------------------------------------------------------


def as_cost_models(cost_models: CostModels | Mapping[Language, Sequence[int]]) -> CostModels:
    """The legacy validators' cost models as the one ``CostModels`` type.

    A ``Language -> [Int64]`` mapping holds each language's parameters in
    ``ParamName`` order (the on-chain form); it is built with
    ``mkCostModelLazy``. Removed with this module.
    """
    if isinstance(cost_models, CostModels):
        return cost_models
    return mk_cost_models(
        {Language(lang): mk_cost_model_lazy(lang, params) for lang, params in cost_models.items()}
    )


def compute_script_integrity_hash(
    redeemers: list[Redeemer],
    datums: list[bytes],
    cost_models: CostModels | Mapping[Language, Sequence[int]],
    languages_used: set[Language],
    pv_major: int,
) -> bytes:
    """Compute the script integrity hash for an Alonzo transaction.

    scriptIntegrityHash = hash(redeemers || datums || language_views)

    The language views are Haskell's (``getLanguageView`` / ``encodeLangViews``,
    module 5.8). The redeemer and datum parts still re-encode instead of
    hashing the original bytes: that is SER-11, owned by serialization 1.10
    (``hashScriptIntegrity``), which replaces this whole function.

    This binds the script execution context to the transaction, preventing
    malleability of redeemer data and ensuring cost model agreement.

    Spec ref: Alonzo formal spec, ``hashScriptIntegrity``.
    Haskell ref: ``hashScriptIntegrity`` in
        ``Cardano.Ledger.Alonzo.TxBody``

    Args:
        redeemers: List of redeemers in the transaction.
        datums: List of datum CBOR encodings witnessed in the transaction.
        cost_models: Cost models from protocol parameters.
        languages_used: Plutus language versions used in the transaction.
        pv_major: Major protocol version (``getLanguageView``'s ``version``).

    Returns:
        32-byte Blake2b-256 hash.
    """
    from vibe.cardano.serialization import legacy_cbor

    # Encode redeemers as a CBOR array of [tag, index, data, [mem, steps]]
    redeemer_entries = []
    for r in sorted(redeemers, key=lambda x: (x.tag.value, x.index)):
        redeemer_entries.append(
            [
                r.tag.value,
                r.index,
                legacy_cbor.loads(r.data) if r.data else None,
                [r.ex_units.mem, r.ex_units.steps],
            ]
        )
    redeemers_cbor = legacy_cbor.dumps(redeemer_entries)

    # Encode datums as a CBOR array
    datum_values = [legacy_cbor.loads(d) for d in datums]
    datums_cbor = legacy_cbor.dumps(datum_values)

    # ``encodeLangViews (Set.map (getLanguageView pp) langs)`` (Alonzo/PParams.hs:554-585).
    lang_views_cbor = encode_lang_views(
        {get_language_view(pv_major, as_cost_models(cost_models), lang) for lang in languages_used}
    )

    # Concatenate and hash
    preimage = redeemers_cbor + datums_cbor + lang_views_cbor
    return hashlib.blake2b(preimage, digest_size=32).digest()
