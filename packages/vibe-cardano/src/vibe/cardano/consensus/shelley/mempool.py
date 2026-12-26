"""Ouroboros.Consensus.Shelley.Ledger.Mempool -- the Conway tx measure and block capacity.

Haskell: ``Ouroboros.Consensus.Shelley.Ledger.Mempool``
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Mempool.hs,
``Mempool.hs`` below; ouroboros-consensus-cardano at the 11.2.4 pin).

This is the measure half of that module, as module 8.3 needs it for the
mempool capacity: the Conway ``TxMeasure`` (phase 1 ``AlonzoMeasure``, phase
2 ``RefScriptSize``, Mempool.hs:887-903), the block capacity it is measured
against, and ``txInBlockSize``; and ``getTransactionKeySets`` (m7.4.25), the table
keys a transaction reads. The rest of the module (``applyShelleyTx``,
``reapplyShelleyTx``, the ``GenTx`` codecs, ``txMeasureAlonzo`` and
``txMeasureRefScripts`` with their ledger errors, and the ``TxLimits``
instance as a whole) is module 8.9.

The Haskell functions take the ticked ledger state and read its protocol
parameters (``getPParams . tickedShelleyLedgerState``); the Python functions
take the ``PParams ConwayEra`` directly
(:class:`vibe.cardano.ledger.eras.conway.pparams.ConwayPParams`), and 8.9's
instance does the ``getPParams``.

Haskell's ``IgnoringOverflow ByteSize32`` is the contract's
:class:`~vibe.cardano.consensus.ledger.supports_mempool.ByteSize32`, whose
``plus`` already wraps at ``Word32`` (SupportsMempool.hs:540-553).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibe.cardano.consensus.ledger.supports_mempool import ByteSize32, TxMeasure

if TYPE_CHECKING:
    from vibe.cardano.core_types import TxIn
    from vibe.cardano.ledger.core.plutus.ex_units import ExUnits
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
    from vibe.cardano.serialization.gentx import GenTx

__all__ = [
    "FIXED_BLOCK_BODY_OVERHEAD",
    "MAX_REF_SCRIPT_SIZE_PER_BLOCK",
    "MAX_REF_SCRIPT_SIZE_PER_TX",
    "PER_TX_OVERHEAD",
    "AlonzoMeasure",
    "ConwayTxMeasure",
    "ExUnitsNatural",
    "RefScriptSize",
    "block_capacity_alonzo_measure",
    "block_capacity_conway_measure",
    "block_capacity_tx_measure_conway",
    "from_ex_units",
    "get_transaction_key_sets",
    "tx_in_block_size",
    "txs_max_bytes",
]

_WORD32 = 1 << 32

#: ``fixedBlockBodyOverhead = 1024``: bytes reserved per block body, because the
#: summed tx sizes are not the size of the serialised block body (Mempool.hs:183-201).
FIXED_BLOCK_BODY_OVERHEAD = 1024

#: ``perTxOverhead = 4``: bytes added to each tx's size for the same reason (Mempool.hs:203-205).
PER_TX_OVERHEAD = 4

#: ``ppMaxRefScriptSizePerTxG = const (200 * 1024)``: a Conway constant, not a
#: protocol parameter (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/PParams.hs:982).
MAX_REF_SCRIPT_SIZE_PER_TX = 200 * 1024

#: ``ppMaxRefScriptSizePerBlockG = const (1024 * 1024)`` (Conway PParams.hs:983).
MAX_REF_SCRIPT_SIZE_PER_BLOCK = 1024 * 1024


# ---------------------------------------------------------------------------
# The measures
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExUnitsNatural:
    """``ExUnits' Natural``: execution units as a ``Measure`` (componentwise, no overflow).

    ``Measure`` is derived generically (``InstantiatedAt Generic``) over the
    ``Natural`` instance (``plus = (+)``), and ``Semigroup`` is that ``plus``.
    The ledger's ``ExUnits`` wraps this record (``WrapExUnits``).

    Haskell: ``data ExUnits' a = ExUnits' { exUnitsMem', exUnitsSteps' }``
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/ExUnits.hs:81-92).
    """

    ex_units_mem: int
    ex_units_steps: int

    def __post_init__(self) -> None:
        if self.ex_units_mem < 0 or self.ex_units_steps < 0:
            raise ValueError("ExUnits' Natural fields are Natural")

    @classmethod
    def zero(cls) -> ExUnitsNatural:
        """``zero``: both components 0."""
        return cls(0, 0)

    def plus(self, other: ExUnitsNatural) -> ExUnitsNatural:
        """``plus``: componentwise ``+``."""
        return ExUnitsNatural(
            self.ex_units_mem + other.ex_units_mem, self.ex_units_steps + other.ex_units_steps
        )

    def min(self, other: ExUnitsNatural) -> ExUnitsNatural:
        """``min``: componentwise."""
        return ExUnitsNatural(
            min(self.ex_units_mem, other.ex_units_mem),
            min(self.ex_units_steps, other.ex_units_steps),
        )

    def max(self, other: ExUnitsNatural) -> ExUnitsNatural:
        """``max``: componentwise."""
        return ExUnitsNatural(
            max(self.ex_units_mem, other.ex_units_mem),
            max(self.ex_units_steps, other.ex_units_steps),
        )


def from_ex_units(ex: ExUnits) -> ExUnitsNatural:
    """``fromExUnits = unWrapExUnits`` (Mempool.hs:619-620)."""
    return ExUnitsNatural(ex.mem, ex.steps)


@dataclass(frozen=True, slots=True)
class AlonzoMeasure:
    """The phase-1 measure of an Alonzo-and-later tx: its byte size and its ExUnits.

    ``Measure`` is derived generically (componentwise, Mempool.hs:593-601);
    ``Semigroup`` is componentwise ``<>`` (Mempool.hs:606-608), the same
    ``plus``. The byte size wraps at ``Word32`` (``IgnoringOverflow``).

    Haskell: ``data AlonzoMeasure = AlonzoMeasure { byteSize, exUnits }``
    (Mempool.hs:593-617).
    """

    byte_size: ByteSize32
    ex_units: ExUnitsNatural

    @classmethod
    def zero(cls) -> AlonzoMeasure:
        """``zero`` = ``mempty = AlonzoMeasure mempty mempty`` (Mempool.hs:610-612)."""
        return cls(ByteSize32(0), ExUnitsNatural.zero())

    def plus(self, other: AlonzoMeasure) -> AlonzoMeasure:
        """``plus``: componentwise."""
        return AlonzoMeasure(
            self.byte_size.plus(other.byte_size), self.ex_units.plus(other.ex_units)
        )

    def min(self, other: AlonzoMeasure) -> AlonzoMeasure:
        """``min``: componentwise."""
        return AlonzoMeasure(
            self.byte_size.min(other.byte_size), self.ex_units.min(other.ex_units)
        )

    def max(self, other: AlonzoMeasure) -> AlonzoMeasure:
        """``max``: componentwise."""
        return AlonzoMeasure(
            self.byte_size.max(other.byte_size), self.ex_units.max(other.ex_units)
        )

    def tx_measure_byte_size(self) -> ByteSize32:
        """``txMeasureByteSize = unIgnoringOverflow . byteSize`` (Mempool.hs:603-604)."""
        return self.byte_size

    def tx_measure_metric_tx_size_bytes(self) -> ByteSize32:
        """``txMeasureMetricTxSizeBytes . byteSize`` (Mempool.hs:615)."""
        return self.byte_size

    def tx_measure_metric_ex_units_memory(self) -> int:
        """``exUnitsMem' . exUnits`` (Mempool.hs:616)."""
        return self.ex_units.ex_units_mem

    def tx_measure_metric_ex_units_steps(self) -> int:
        """``exUnitsSteps' . exUnits`` (Mempool.hs:617)."""
        return self.ex_units.ex_units_steps


@dataclass(frozen=True, slots=True)
class RefScriptSize:
    """The phase-2 measure of a Conway tx: the bytes of the reference scripts it uses.

    ``Measure``, ``Semigroup`` and ``Monoid`` are the newtype's
    (``IgnoringOverflow ByteSize32``: wrapping ``Word32``).

    Haskell: ``newtype RefScriptSize = RefScriptSize { refScriptsSize }``
    and its ``TxMeasurePhase2Metrics`` instance (Mempool.hs:732-737).
    """

    ref_scripts_size: ByteSize32

    @classmethod
    def zero(cls) -> RefScriptSize:
        """``zero``: 0 bytes."""
        return cls(ByteSize32(0))

    def plus(self, other: RefScriptSize) -> RefScriptSize:
        """``plus``: ``Word32`` addition, wrapping."""
        return RefScriptSize(self.ref_scripts_size.plus(other.ref_scripts_size))

    def min(self, other: RefScriptSize) -> RefScriptSize:
        """``min``."""
        return RefScriptSize(self.ref_scripts_size.min(other.ref_scripts_size))

    def max(self, other: RefScriptSize) -> RefScriptSize:
        """``max``."""
        return RefScriptSize(self.ref_scripts_size.max(other.ref_scripts_size))

    def tx_measure_metric_ref_scripts_size_bytes(self) -> ByteSize32:
        """``txMeasureMetricRefScriptsSizeBytes = unIgnoringOverflow . refScriptsSize`` (Mempool.hs:736-737)."""
        return self.ref_scripts_size


#: ``TxMeasure (ShelleyBlock p ConwayEra)``: ``TxMeasure AlonzoMeasure RefScriptSize``
#: (``type TxMeasurePhase1``/``TxMeasurePhase2``, Mempool.hs:891-892).
type ConwayTxMeasure = TxMeasure[AlonzoMeasure, RefScriptSize]


# ---------------------------------------------------------------------------
# Sizes and block capacity
# ---------------------------------------------------------------------------


def txs_max_bytes(pp: ConwayPParams) -> ByteSize32:
    """``txsMaxBytes``: ``maxBlockBodySize - fixedBlockBodyOverhead``, at ``Word32`` (Mempool.hs:414-424).

    ``ppMaxBBSizeL`` is a ``Word32`` (cardano-ledger-core Core/PParams.hs:572),
    so a ``maxBlockBodySize`` below 1024 wraps; Haskell only comments that
    it "is expected to be bigger".
    """
    return ByteSize32((pp.cpp_max_b_b_size - FIXED_BLOCK_BODY_OVERHEAD) % _WORD32)


def tx_in_block_size(pp: ConwayPParams, tx_size: int) -> ByteSize32 | None:
    """``txInBlockSize``: a tx's size plus ``perTxOverhead``, if it is within ``maxTxSize``.

    ``tx_size`` is ``tx ^. sizeTxF`` (``Word32``, cardano-ledger-core
    Core.hs:200). ``None`` is the ``Nothing`` that ``validateMaybe`` turns
    into the era's ``maxTxSizeUTxO txsz limit`` error (Mempool.hs:401-405);
    building that ``ApplyTxError`` is 8.9's ``txMeasurePhase1``. The sum is
    ``Word32`` addition, which wraps.

    Haskell: Mempool.hs:426-439.
    """
    if tx_size <= pp.cpp_max_tx_size:
        return ByteSize32((tx_size + PER_TX_OVERHEAD) % _WORD32)
    return None


def block_capacity_alonzo_measure(pp: ConwayPParams) -> AlonzoMeasure:
    """``blockCapacityAlonzoMeasure``: ``(txsMaxBytes, maxBlockExUnits)`` (Mempool.hs:622-633)."""
    return AlonzoMeasure(
        txs_max_bytes(pp), from_ex_units(pp.cpp_max_block_ex_units.un_ord_ex_units)
    )


def block_capacity_conway_measure(pp: ConwayPParams) -> tuple[AlonzoMeasure, RefScriptSize]:
    """``blockCapacityConwayMeasure``: the Alonzo capacity and ``ppMaxRefScriptSizePerBlockG`` (Mempool.hs:739-753)."""
    return (
        block_capacity_alonzo_measure(pp),
        RefScriptSize(ByteSize32(MAX_REF_SCRIPT_SIZE_PER_BLOCK)),
    )


def block_capacity_tx_measure_conway(pp: ConwayPParams) -> ConwayTxMeasure:
    """``blockCapacityTxMeasure _cfg = uncurry TxMeasure . blockCapacityConwayMeasure`` (Mempool.hs:896)."""
    phase1, phase2 = block_capacity_conway_measure(pp)
    return TxMeasure(phase1, phase2)


# ---------------------------------------------------------------------------
# The table keys of a transaction
# ---------------------------------------------------------------------------


def get_transaction_key_sets(tx: GenTx) -> frozenset[TxIn]:
    """``getTransactionKeySets``: the UTxO keys the mempool reads before applying ``tx``.

    ``tx ^. bodyTxL . allInputsTxBodyF`` of the ``ShelleyTx`` (spending, collateral and
    reference inputs; the reference inputs' outputs carry the scripts whose size the
    measure counts). Only Conway's transaction type exists here; another era's
    ``GenTx`` raises ``NotImplementedError`` naming its decoders' owner. Wiring this
    into the ``LedgerSupportsMempool`` instance is module 8.9's.

    Haskell: ``getTransactionKeySets (ShelleyTx _ tx)`` (Mempool.hs:219-223).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.ledger.eras.conway.tx_body import all_inputs_tx_body

    if tx.era_index != CardanoEra.CONWAY:
        raise NotImplementedError(
            f"getTransactionKeySets of a {CardanoEra(tx.era_index).name} GenTx: its "
            "transaction type is m7.1.15 pre-conway-tx-decoders"
        )
    return all_inputs_tx_body(tx.tx.body)  # type: ignore[attr-defined]
