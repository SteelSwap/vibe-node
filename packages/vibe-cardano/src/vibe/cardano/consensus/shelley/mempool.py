"""Ouroboros.Consensus.Shelley.Ledger.Mempool -- the Conway mempool instances of ``ShelleyBlock``.

Haskell: ``Ouroboros.Consensus.Shelley.Ledger.Mempool``
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Mempool.hs,
``Mempool.hs`` below; ouroboros-consensus-cardano at the 11.2.4 pin, 88ae3dbc), with
the per-era ``applyShelleyBasedTx`` of ``Ouroboros.Consensus.Shelley.Eras``
(.../Shelley/Eras.hs, ``Eras.hs`` below).

Module 8.3 put the measure half here: the Conway ``TxMeasure`` (phase 1
``AlonzoMeasure``, phase 2 ``RefScriptSize``, Mempool.hs:887-903), the block
capacity it is measured against, and ``txInBlockSize``; m7.4.25 added
``getTransactionKeySets`` (:func:`get_transaction_key_sets`), the table keys a
transaction reads. Plan part 8.9b adds the rest of the Conway instance:

* ``Validated (GenTx (ShelleyBlock proto era))`` (:class:`ShelleyValidatedTx`,
  Mempool.hs:144-167), ``mkShelleyTx`` and ``mkShelleyValidatedTx`` (:226-240);
* ``applyShelleyTx`` and ``reapplyShelleyTx`` (:305-372) over the ledger's
  ``Cardano.Ledger.Shelley.API.Mempool`` (:mod:`vibe.cardano.ledger.api.mempool`,
  m7.4.21), with ``applyAlonzoBasedTx`` and Conway's ``SupportsTwoPhaseValidation``
  (Eras.hs:233-275, 338-352);
* ``txMeasureAlonzo``, ``txMeasureRefScripts`` and their ledger errors
  (``MaxTxSizeUTxO``, ``ExUnitsTooBigUTxO``, ``TxRefScriptsSizeTooBig``), combined
  with ``Data.Validation``'s applicative as ``runValidation`` does (:376-439,
  635-786);
* ``wrapCBORinCBOROverhead`` and ``txWireSize`` (:531-549, 893);
* the ``LedgerSupportsMempool`` instance (:207-224) and the Conway ``TxLimits``
  instance (:885-903), as :class:`ConwayLedgerSupportsMempool`.

**GenTx.** Haskell's ``GenTx (ShelleyBlock proto era) = ShelleyTx !TxId !(Tx TopTx
era)`` is vibe's :class:`~vibe.cardano.serialization.gentx.GenTx` with the era's
index (the HFC ``NS`` tag folded into the value): its ``tx_id`` and ``tx`` are
``ShelleyTx``'s two fields. The HFC instance (8.9c) passes it through.

**Ledger tables.** :class:`~vibe.cardano.consensus.shelley.ledger.TickedShelleyLedgerState`
carries its UTxO table in ``ticked_shelley_ledger_tables``; the map kind is the one
the Haskell signature names: ``None`` for ``EmptyMK``, a ``dict`` ``TxIn ->
CompactTxOut`` for ``ValuesMK`` (only the transaction's keys, read through the
mempool's forker), a ``dict`` ``TxIn -> Insert | Delete``
(:mod:`vibe.cardano.storage.ledger_db.diff`) for ``DiffMK``. ``stowLedgerTables``
puts the values into the ``NewEpochState``'s ``utxosUtxo``, ``unstowLedgerTables``
takes them out again (Shelley/Ledger/Ledger.hs:424-456), as
:mod:`vibe.cardano.consensus.ledger.tables` does for whole tables.

**Fail-closed arm (no wrong verdict).** Where the ledger stops at a rule that is
not ported yet it raises ``NotImplementedError`` (a transaction that provides a
Plutus script: m7.4.9b). The instance turns that into
``ApplyTxErrException(MempoolFailClosed(reason))``
(:class:`vibe.cardano.mempool.node_ledger.MempoolFailClosed`): the transaction is
neither accepted nor given a made-up ledger error, and the add thread does not
crash; the node's LocalTxSubmission encoder answers it with no reply
(``MempoolFailClosedNoReply``; Elder's 2026-12-26 decision, per transaction). The
pre-Conway Shelley-based eras are DEFER-LOW (VNODE-573 "Not in scope"):
:class:`PreConwayLedgerSupportsMempool` fails closed on every transaction.

**Protocol parameters.** The Haskell functions read ``getPParams .
tickedShelleyLedgerState``; the measure functions below take the
``PParams ConwayEra``
(:class:`vibe.cardano.ledger.eras.conway.pparams.ConwayPParams`) and the
instance does the ``getPParams``.

Haskell's ``IgnoringOverflow ByteSize32`` is the contract's
:class:`~vibe.cardano.consensus.ledger.supports_mempool.ByteSize32`, whose
``plus`` already wraps at ``Word32`` (SupportsMempool.hs:540-553).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.ledger.supports_mempool import (
    ApplyTxErrException,
    ByteSize32,
    Invalidated,
    ReapplyTxsResult,
    TxMeasure,
    WhetherToIntervene,
)
from vibe.cardano.ledger.api.mempool import ApplyTxError, ValidatedTx, extract_validated_tx
from vibe.cardano.serialization.gentx import GenTx

if TYPE_CHECKING:
    from vibe.cardano.consensus.shelley.ledger import ShelleyLedgerConfig, TickedShelleyLedgerState
    from vibe.cardano.core_types import TxId, TxIn
    from vibe.cardano.ledger.core.plutus.ex_units import ExUnits
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
    from vibe.cardano.serialization.gentx import GenTx

__all__ = [
    "CONWAY_LEDGER_SUPPORTS_MEMPOOL",
    "FIXED_BLOCK_BODY_OVERHEAD",
    "MAX_REF_SCRIPT_SIZE_PER_BLOCK",
    "MAX_REF_SCRIPT_SIZE_PER_TX",
    "PER_TX_OVERHEAD",
    "AlonzoMeasure",
    "ConwayLedgerSupportsMempool",
    "ConwayTxMeasure",
    "ExUnitsNatural",
    "PreConwayLedgerSupportsMempool",
    "RefScriptSize",
    "ShelleyValidatedTx",
    "Validation",
    "apply_alonzo_based_tx",
    "block_capacity_alonzo_measure",
    "block_capacity_conway_measure",
    "block_capacity_tx_measure_conway",
    "ex_units_too_big_utxo",
    "from_ex_units",
    "get_transaction_key_sets",
    "is_incorrect_claimed_flag",
    "max_tx_size_utxo",
    "mk_conway_mempool_apply_tx_error",
    "mk_shelley_tx",
    "mk_shelley_validated_tx",
    "run_validation",
    "tx_in_block_size",
    "tx_in_block_size_validation",
    "tx_measure_alonzo",
    "tx_measure_ref_scripts",
    "tx_ref_scripts_size_too_big",
    "tx_wire_size",
    "txs_max_bytes",
    "wrap_cbor_in_cbor_overhead",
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
    measure counts). Only Conway's transaction type is judged here; another era's
    ``GenTx`` raises ``NotImplementedError``. The instance's method is
    :meth:`ConwayLedgerSupportsMempool.get_transaction_key_sets` (8.9b).

    Haskell: ``getTransactionKeySets (ShelleyTx _ tx)`` (Mempool.hs:219-223).
    """
    from vibe.cardano.ledger.eras.conway.tx_body import all_inputs_tx_body

    if tx.era_index != CardanoEra.CONWAY:
        raise NotImplementedError(
            f"getTransactionKeySets of a {CardanoEra(tx.era_index).name} GenTx: its "
            "transaction type is m7.1.15 pre-conway-tx-decoders"
        )
    return all_inputs_tx_body(tx.tx.body)  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# GenTx and Validated GenTx (Mempool.hs:135-240)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, eq=False)
class ShelleyValidatedTx:
    """``Validated (GenTx (ShelleyBlock proto era)) = ShelleyValidatedTx !TxId !(ValidatedTx era)``.

    ``tx_id`` is the transaction's ``TxId`` (``txIdTx``, the Blake2b-256 of the body's
    original bytes), ``vtx`` the ledger's
    :class:`~vibe.cardano.ledger.api.mempool.ValidatedTx`. Equality is on ``tx_id``
    alone, as Haskell's hand-written ``Eq`` instance: the ``StAnnTx`` inside has no
    ``Eq`` (Mempool.hs:144-167).
    """

    tx_id: TxId
    vtx: ValidatedTx

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ShelleyValidatedTx):
            return NotImplemented
        return self.tx_id == other.tx_id

    def __hash__(self) -> int:
        return hash(self.tx_id)


def mk_shelley_tx(era: CardanoEra, tx: Any) -> GenTx:
    """``mkShelleyTx tx = ShelleyTx (txIdTx tx) tx`` (Mempool.hs:226-230), in ``era``'s ``NS`` slot."""
    return GenTx(int(era), tx.tx_id(), tx)


def mk_shelley_validated_tx(vtx: ValidatedTx) -> ShelleyValidatedTx:
    """``mkShelleyValidatedTx vtx = ShelleyValidatedTx (txIdTx (extractValidatedTx vtx)) vtx`` (Mempool.hs:232-239)."""
    return ShelleyValidatedTx(extract_validated_tx(vtx).tx_id(), vtx)


# ---------------------------------------------------------------------------
# Data.Validation and runValidation (Mempool.hs:376-396)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Validation[A]:
    """``V.Validation (TxErrorSG era) a``: a failure (``ApplyTxError``) or a value.

    Its ``Applicative`` (``<*>``) runs both sides and, when both fail, concatenates the
    errors left to right (``TxErrorSG``'s ``Semigroup`` is ``ApplyTxError``'s
    ``NonEmpty`` append, Mempool.hs:378-381): unlike ``Except``, a second check still
    reports after a first one failed.

    Haskell: ``Data.Validation`` (package ``validation``) and ``validateMaybe``
    (Mempool.hs:383-387).
    """

    failure: ApplyTxError | None
    success: A | None = None

    @classmethod
    def ok(cls, value: A) -> Validation[A]:
        """``V.Success``."""
        return cls(None, value)

    @classmethod
    def fail(cls, err: ApplyTxError) -> Validation[A]:
        """``V.Failure (TxErrorSG err)``."""
        return cls(err, None)


def lift_a2[A, B, C](f: Callable[[A, B], C], a: Validation[A], b: Validation[B]) -> Validation[C]:
    """``f <$> a <*> b`` in ``Validation``: both failures, in order, or ``f`` of both values."""
    if a.failure is not None and b.failure is not None:
        return Validation.fail(a.failure + b.failure)
    if a.failure is not None:
        return Validation.fail(a.failure)
    if b.failure is not None:
        return Validation.fail(b.failure)
    return Validation.ok(f(a.success, b.success))  # type: ignore[arg-type]


def run_validation[A](v: Validation[A]) -> A:
    """``runValidation = liftEither . (unTxErrorSG +++ id) . view V.either`` (Mempool.hs:389-392).

    Raises:
        ApplyTxErrException: the ``Left`` (the ``ApplyTxError``).
    """
    if v.failure is not None:
        raise ApplyTxErrException(v.failure)
    return v.success  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# The measures' ledger errors (Conway arms, Mempool.hs:440-529, 670-731, 788-806)
# ---------------------------------------------------------------------------


def max_tx_size_utxo(tx_size: int, limit: int) -> ApplyTxError:
    """``maxTxSizeUTxO @ConwayEra``: ``ConwayApplyTxError . pure $ ConwayUtxowFailure $
    UtxoFailure $ MaxTxSizeUTxO (Mismatch txSize limit)`` (Mempool.hs:500-509).
    """
    from vibe.cardano.ledger.eras.conway.rules.ledger import ConwayUtxowFailure
    from vibe.cardano.ledger.eras.conway.rules.utxo import MaxTxSizeUTxO
    from vibe.cardano.ledger.eras.conway.rules.utxow import UtxoFailure

    return ApplyTxError(
        (ConwayUtxowFailure(UtxoFailure(MaxTxSizeUTxO(supplied=tx_size, expected=limit))),)
    )


def ex_units_too_big_utxo(tx_ex_units: ExUnits, limit: ExUnits) -> ApplyTxError:
    """``exUnitsTooBigUTxO @ConwayEra``: ``ConwayApplyTxError . pure $ ConwayUtxowFailure $
    UtxoFailure $ ExUnitsTooBigUTxO (Mismatch (OrdExUnits txsz) (OrdExUnits limit))``
    (Mempool.hs:687-696).
    """
    from vibe.cardano.ledger.core.plutus.ex_units import OrdExUnits
    from vibe.cardano.ledger.eras.conway.rules.ledger import ConwayUtxowFailure
    from vibe.cardano.ledger.eras.conway.rules.utxo import ExUnitsTooBigUTxO
    from vibe.cardano.ledger.eras.conway.rules.utxow import UtxoFailure

    return ApplyTxError(
        (
            ConwayUtxowFailure(
                UtxoFailure(
                    ExUnitsTooBigUTxO(supplied=OrdExUnits(tx_ex_units), expected=OrdExUnits(limit))
                )
            ),
        )
    )


def tx_ref_scripts_size_too_big(tx_size: int, limit: int) -> ApplyTxError:
    """``txRefScriptsSizeTooBig @ConwayEra``: ``ConwayApplyTxError . pure $
    ConwayTxRefScriptsSizeTooBig (Mismatch txsz limit)`` (Mempool.hs:788-795).
    """
    from vibe.cardano.ledger.eras.conway.rules.ledger import ConwayTxRefScriptsSizeTooBig

    return ApplyTxError((ConwayTxRefScriptsSizeTooBig(supplied=tx_size, expected=limit),))


def mk_conway_mempool_apply_tx_error(txt: str) -> ApplyTxError:
    """``mkEraMkMempoolApplyTxError @ConwayEra``: ``\\txt -> ConwayApplyTxError (NE.singleton
    (ConwayMempoolFailure txt))`` (Eras.hs:208-215).
    """
    from vibe.cardano.ledger.eras.conway.rules.ledger import ConwayMempoolFailure

    return ApplyTxError((ConwayMempoolFailure(txt),))


# ---------------------------------------------------------------------------
# The Conway measures (Mempool.hs:426-439, 635-668, 755-786)
# ---------------------------------------------------------------------------


def tx_in_block_size_validation(pp: ConwayPParams, tx: Any) -> Validation[ByteSize32]:
    """``txInBlockSize st (ShelleyTx _ tx)``: ``validateMaybe (maxTxSizeUTxO txsz limit)``
    of :func:`tx_in_block_size` (Mempool.hs:426-439); ``txsz = tx ^. sizeTxF``
    (``ConwayTx.size``, ``sizeAlonzoTxF``), ``limit = ppMaxTxSizeL``.
    """
    txsz = tx.size()
    got = tx_in_block_size(pp, txsz)
    if got is None:
        return Validation.fail(max_tx_size_utxo(txsz, pp.cpp_max_tx_size))
    return Validation.ok(got)


def tx_measure_alonzo(pp: ConwayPParams, tx: Any) -> Validation[AlonzoMeasure]:
    """``txMeasureAlonzo st tx = AlonzoMeasure <$> txInBlockSize st tx <*> exunits``
    (Mempool.hs:635-668).

    ``exunits`` checks ``pointWiseExUnits (<=) (getTotalExUnits tx) ppMaxTxExUnitsL``;
    both checks run and both errors are kept, size first (the ``Applicative``).
    """
    from vibe.cardano.ledger.core.plutus.ex_units import point_wise_ex_units
    from vibe.cardano.ledger.eras.alonzo.tx import get_total_ex_units

    total = get_total_ex_units(tx.wits)
    limit = pp.cpp_max_tx_ex_units.un_ord_ex_units
    if point_wise_ex_units(lambda a, b: a <= b, total, limit):
        exunits: Validation[ExUnitsNatural] = Validation.ok(from_ex_units(total))
    else:
        exunits = Validation.fail(ex_units_too_big_utxo(total, limit))
    return lift_a2(AlonzoMeasure, tx_in_block_size_validation(pp, tx), exunits)


def tx_measure_ref_scripts(
    pp: ConwayPParams, values: Mapping[TxIn, Any], tx: Any
) -> Validation[RefScriptSize]:
    """``txMeasureRefScripts st tx`` (Mempool.hs:755-786).

    ``values`` is the ``ValuesMK`` of the state (``projectLedgerTables st``): the
    transaction's keys after the mempool's diffs. ``txsz = txNonDistinctRefScriptsSize
    (UTxO utxo) tx`` must be at most ``ppMaxRefScriptSizePerTxG`` (200 KiB in Conway,
    a constant); the measure is ``ByteSize32 (fromIntegral txsz)``.
    """
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.eras.conway.rules.bbody import ref_script_original_size
    from vibe.cardano.ledger.eras.conway.utxo import tx_non_distinct_ref_scripts_size

    del pp  # ppMaxRefScriptSizePerTxG is a Conway constant (PParams.hs:982)
    raw = tx.body.raw
    txsz = tx_non_distinct_ref_scripts_size(
        UTxO(dict(values)), raw.spend_inputs, raw.reference_inputs, ref_script_original_size
    )
    limit = MAX_REF_SCRIPT_SIZE_PER_TX
    if txsz <= limit:
        return Validation.ok(RefScriptSize(ByteSize32(txsz % _WORD32)))
    return Validation.fail(tx_ref_scripts_size_too_big(txsz, limit))


def wrap_cbor_in_cbor_overhead(size: int) -> int:
    """``wrapCBORinCBOROverhead``: the ``SizeInBytes`` of a payload of ``size`` bytes in
    ``wrapCBORinCBOR``: 2 for ``encodeTag 24``, the byte string's head (1, 2, 3 or 5
    bytes, an upper bound fixed by the maximum tx size), then the payload
    (Mempool.hs:531-544). The one definition: the node's interim instance and 8.7d
    call it.
    """
    if size <= 0x17:
        head = 1
    elif size <= 0xFF:
        head = 2
    elif size <= 0xFFFF:
        head = 3
    else:
        head = 5
    return 2 + head + size


def tx_wire_size(gentx: GenTx) -> int:
    """``txWireSize (ShelleyTx _ tx) = wrapCBORinCBOROverhead (tx ^. wireSizeTxF)`` (Mempool.hs:893).

    ``wireSizeTxF`` is the length of ``serialize (eraProtVerLow @era) (encCBOR tx)``
    (cardano-ledger-core Core.hs:676-690): for Conway ``toCBORForMempoolSubmission``,
    the four-item record over the parts' original bytes (``ConwayTx.to_cbor``), so a
    transaction decoded from a three-item or indefinite record has the size of its
    re-encoding, not of its bytes. The era envelope (HFC, 2 bytes) is the HFC
    instance's.
    """
    return wrap_cbor_in_cbor_overhead(len(gentx.tx.to_cbor()))


# ---------------------------------------------------------------------------
# applyAlonzoBasedTx and SupportsTwoPhaseValidation (Eras.hs:233-275, 338-352)
# ---------------------------------------------------------------------------


def is_incorrect_claimed_flag(err: ApplyTxError) -> bool:
    """``isIncorrectClaimedFlag @ConwayEra`` (Eras.hs:338-352).

    True exactly for a one-element ``ConwayApplyTxError`` whose failure is
    ``ConwayUtxowFailure (UtxoFailure (UtxosFailure (ValidationTagMismatch _ _)))``.
    """
    from vibe.cardano.ledger.eras.conway.rules.ledger import ConwayUtxowFailure
    from vibe.cardano.ledger.eras.conway.rules.utxo import UtxosFailure
    from vibe.cardano.ledger.eras.conway.rules.utxos import ValidationTagMismatch
    from vibe.cardano.ledger.eras.conway.rules.utxow import UtxoFailure

    if len(err.failures) != 1:
        return False
    f = err.failures[0]
    return (
        isinstance(f, ConwayUtxowFailure)
        and isinstance(f.failure, UtxoFailure)
        and isinstance(f.failure.failure, UtxosFailure)
        and isinstance(f.failure.failure.failure, ValidationTagMismatch)
    )


def _with_is_valid(tx: Any, flag: bool) -> Any:
    """``tx & isPhase2ValidTxL .~ flag``: Conway's ``AlonzoTx`` is not memoized, so the flag
    is the record's field (``conwayTxL . isPhase2ValidAlonzoTxL``, Conway/Tx.hs:148-150).
    """
    return tx if tx.is_valid is flag else replace(tx, is_valid=flag)


def apply_alonzo_based_tx(
    globals_: Any, env: Any, state: Any, wti: WhetherToIntervene, tx: Any
) -> tuple[Any, ValidatedTx]:
    """``applyAlonzoBasedTx`` (Eras.hs:233-275), Conway's ``applyShelleyBasedTx``.

    ``DoNotIntervene`` (a peer's tx) first sets the is-valid flag to ``Phase2Valid``;
    if the ledger then refuses with :func:`is_incorrect_claimed_flag`, it applies the
    tx again with ``Phase2Invalid`` (the ledger collects the collateral) and that
    answer stands. ``Intervene`` (a local client's tx) applies the tx as sent and
    rethrows (``defaultApplyShelleyBasedTx``: ``SL.applyTxWithFullValidation``,
    Eras.hs:154-175).

    Raises:
        ApplyTxErrException: the ``ApplyTxError``.
        NotImplementedError: from the ledger (the instance fails closed on it).
    """
    from vibe.cardano.ledger.api.mempool import apply_tx_with_full_validation

    intervened = tx if wti is WhetherToIntervene.INTERVENE else _with_is_valid(tx, True)
    out = apply_tx_with_full_validation(globals_, env, state, intervened)
    if isinstance(out, ApplyTxError):
        if wti is WhetherToIntervene.DO_NOT_INTERVENE and is_incorrect_claimed_flag(out):
            out = apply_tx_with_full_validation(globals_, env, state, _with_is_valid(tx, False))
            if isinstance(out, ApplyTxError):
                raise ApplyTxErrException(out)
            return out
        raise ApplyTxErrException(out)
    return out


# ---------------------------------------------------------------------------
# Stowing, the typed gov state, failing closed
# ---------------------------------------------------------------------------

#: The last gov state typed for the mempool: ``(held form, ConwayGovState)``. One
#: ticked ledger state serves every transaction until the next sync, so its
#: store-backed (``StoredPulserGovState``) or explicitly undecoded
#: (``UndecodedGovState``) gov state is decoded once per ticked state, keyed by
#: identity (a plain snapshot decode already holds it typed, M7.4.3b). The states the instance
#: returns already hold the typed value.
_typed_gov_cache: tuple[object, object] | None = None


def _typed_gov_once(gov: Any) -> Any:
    global _typed_gov_cache
    from vibe.cardano.ledger.api.mempool import typed_gov_state
    from vibe.cardano.ledger.eras.conway.governance.state import ConwayGovState

    if isinstance(gov, ConwayGovState):
        return gov
    cached = _typed_gov_cache
    if cached is not None and cached[0] is gov:
        return cached[1]
    typed = typed_gov_state(gov)
    _typed_gov_cache = (gov, typed)
    return typed


def _with_ledger_state(nes: Any, ls: Any) -> Any:
    """``SL.overNewEpochState``'s setter: ``nes { nesEs = (nesEs nes) { esLState = ls } }``
    (Shelley/API/Mempool.hs:387-400; ``theLedgerLens``, Mempool.hs:356-372).
    """
    return replace(nes, nes_es=replace(nes.nes_es, es_l_state=ls))


def _stow(st: TickedShelleyLedgerState) -> Any:
    """``tickedShelleyLedgerState (stowLedgerTables st)``: the ``NewEpochState`` with the
    table's values in ``utxosUtxo`` (Shelley/Ledger/Ledger.hs:428-442), its gov state typed.
    """
    from vibe.cardano.ledger.core.state.utxo import UTxO

    nes = st.ticked_shelley_ledger_state
    ls = nes.nes_es.es_l_state
    us = ls.ls_utxo_state
    values = st.ticked_shelley_ledger_tables or {}
    us2 = replace(
        us, utxos_utxo=UTxO(dict(values)), utxos_gov_state=_typed_gov_once(us.utxos_gov_state)
    )
    return _with_ledger_state(nes, replace(ls, ls_utxo_state=us2))


def _unstow(nes: Any, ms: Any) -> tuple[Any, dict[Any, Any]]:
    """``unstowLedgerTables (set theLedgerLens ms st1)``: the ``NewEpochState`` with the
    mempool state ``ms`` and an empty ``utxosUtxo``, and the UTxO as the table's values
    (Shelley/Ledger/Ledger.hs:443-456).
    """
    from vibe.cardano.ledger.core.state.utxo import EMPTY_UTXO

    us = ms.ls_utxo_state
    values = dict(us.utxos_utxo.un_utxo)
    ms2 = replace(ms, ls_utxo_state=replace(us, utxos_utxo=EMPTY_UTXO))
    return _with_ledger_state(nes, ms2), values


def _fail_closed(e: NotImplementedError) -> ApplyTxErrException[Any]:
    """The ledger stopped at an unported rule: ``MempoolFailClosed``, never a verdict (module docstring)."""
    from vibe.cardano.mempool.node_ledger import MempoolFailClosed

    owner = str(e) or type(e).__name__
    return ApplyTxErrException(
        MempoolFailClosed(
            f"the Conway ledger stops at a rule that is not ported ({owner}): "
            "the transaction is refused without a ledger verdict"
        )
    )


# ---------------------------------------------------------------------------
# The instances (Mempool.hs:207-224, 885-903)
# ---------------------------------------------------------------------------


class ConwayLedgerSupportsMempool:
    """``LedgerSupportsMempool (ShelleyBlock (Praos c) ConwayEra)`` and its ``TxLimits``.

    The methods of the Protocols
    :class:`~vibe.cardano.consensus.ledger.supports_mempool.LedgerSupportsMempool` and
    :class:`~vibe.cardano.consensus.ledger.supports_mempool.TxLimits`, plus ``HasTxId``
    and the ``HasLedgerTables`` operations of the generic mempool's
    ``MempoolInstances`` at this block's one table (the UTxO). The ledger config is a
    :class:`~vibe.cardano.consensus.shelley.ledger.ShelleyLedgerConfig`
    (``shelleyLedgerGlobals``); a ledger state is a
    :class:`~vibe.cardano.consensus.shelley.ledger.TickedShelleyLedgerState` (module
    docstring for its map kinds). Ticking, ``getTip`` and the hard-fork dispatch are not
    here (8.9c).

    Haskell: Mempool.hs:207-224 (``LedgerSupportsMempool``), 885-903 (``TxLimits``),
    258-266 (``HasTxId``).
    """

    era: CardanoEra = CardanoEra.CONWAY

    # -- LedgerSupportsMempool -----------------------------------------------

    def tx_invariant(self, tx: GenTx) -> bool:
        """``txInvariant = const True`` (Mempool.hs:211)."""
        return True

    def apply_tx(
        self,
        cfg: ShelleyLedgerConfig,
        wti: WhetherToIntervene,
        slot: int,
        tx: GenTx,
        st: TickedShelleyLedgerState,
    ) -> tuple[TickedShelleyLedgerState, ShelleyValidatedTx]:
        """``applyTx = applyShelleyTx`` (Mempool.hs:305-341).

        ``st`` holds the transaction's values (``ValuesMK``). Stow them, run
        ``applyShelleyBasedTx`` (:func:`apply_alonzo_based_tx`) on
        ``mkMempoolEnv``/``mkMempoolState`` of the stowed ``NewEpochState`` at ``slot``,
        put the new mempool state back (``theLedgerLens``), unstow, and return the
        difference against ``st``'s values (``calculateDifference``, then
        ``trackingToDiffs``: ``DiffMK``) with ``mkShelleyValidatedTx vtx``.

        Raises:
            ApplyTxErrException: the ``ApplyTxError``, or ``MempoolFailClosed``.
        """
        from vibe.cardano.ledger.api.mempool import mk_mempool_env, mk_mempool_state
        from vibe.cardano.storage.ledger_db.diff import diff

        try:
            nes = _stow(st)
            ms, vtx = apply_alonzo_based_tx(
                cfg.shelley_ledger_globals,
                mk_mempool_env(nes, slot),
                mk_mempool_state(nes),
                wti,
                tx.tx,
            )
        except NotImplementedError as e:
            raise _fail_closed(e) from e
        nes2, values = _unstow(nes, ms)
        diffs = diff(st.ticked_shelley_ledger_tables or {}, values)
        return (
            replace(st, ticked_shelley_ledger_state=nes2, ticked_shelley_ledger_tables=diffs),
            mk_shelley_validated_tx(vtx),
        )

    def reapply_tx(
        self,
        cfg: ShelleyLedgerConfig,
        slot: int,
        vtx: ShelleyValidatedTx,
        st: TickedShelleyLedgerState,
    ) -> TickedShelleyLedgerState:
        """``reapplyTx = reapplyShelleyTx`` (Mempool.hs:343-372): ``SL.reapplyValidatedTx``
        on the stowed state; the result carries the new values (``ValuesMK``).

        Raises:
            ApplyTxErrException: the ``ApplyTxError``, or ``MempoolFailClosed``.
        """
        from vibe.cardano.ledger.api.mempool import (
            mk_mempool_env,
            mk_mempool_state,
            reapply_validated_tx,
        )

        try:
            nes = _stow(st)
            out = reapply_validated_tx(
                cfg.shelley_ledger_globals,
                mk_mempool_env(nes, slot),
                mk_mempool_state(nes),
                vtx.vtx,
            )
        except NotImplementedError as e:
            raise _fail_closed(e) from e
        if isinstance(out, ApplyTxError):
            raise ApplyTxErrException(out)
        nes2, values = _unstow(nes, out)
        return replace(st, ticked_shelley_ledger_state=nes2, ticked_shelley_ledger_tables=values)

    def reapply_txs(
        self,
        cfg: ShelleyLedgerConfig,
        slot: int,
        txs: Sequence[tuple[ShelleyValidatedTx, Any, Any]],
        st: TickedShelleyLedgerState,
    ) -> ReapplyTxsResult[Any, Any, Any, Any, Any, Any]:
        """The class default ``reapplyTxs``: a left fold of :meth:`reapply_tx` that drops an
        invalid tx and goes on from the previous state; the valid ones keep their order,
        the invalidated come out newest first; the result forgets its tables
        (SupportsMempool.hs:184-201).
        """
        errs: list[Invalidated[Any, Any]] = []
        valid: list[tuple[ShelleyValidatedTx, Any, Any]] = []
        for item in txs:
            try:
                st = self.reapply_tx(cfg, slot, item[0], st)
            except ApplyTxErrException as e:
                errs.insert(0, Invalidated(self.tx_forget_validated(item[0]), e.err))
            else:
                valid.append(item)
        return ReapplyTxsResult(tuple(errs), tuple(valid), self.forget_ledger_tables(st))

    def tx_forget_validated(self, vtx: ShelleyValidatedTx) -> GenTx:
        """``txForgetValidated (ShelleyValidatedTx txid vtx) = ShelleyTx txid (extractValidatedTx vtx)`` (Mempool.hs:217)."""
        return GenTx(int(self.era), vtx.tx_id, extract_validated_tx(vtx.vtx))

    def get_transaction_key_sets(self, tx: GenTx) -> frozenset[TxIn]:
        """``getTransactionKeySets (ShelleyTx _ tx) = KeysMK (tx ^. bodyTxL . allInputsTxBodyF)``
        (Mempool.hs:219-223): spending, collateral and reference inputs (Babbage
        ``allInputsTxBodyF``), so the measure sees the reference scripts.
        """
        raw = tx.tx.body.raw
        return frozenset(raw.spend_inputs) | raw.collateral_inputs | raw.reference_inputs

    def prepend_mempool_diffs(
        self, st1: TickedShelleyLedgerState, st2: TickedShelleyLedgerState
    ) -> TickedShelleyLedgerState:
        """The default ``prependMempoolDiffs = prependDiffs``: ``st2`` with ``d1 <> d2`` (SupportsMempool.hs:223-231)."""
        return self.with_ledger_tables(
            st2,
            self.raw_prepend_diffs(
                self.project_ledger_tables(st1), self.project_ledger_tables(st2)
            ),
        )

    def apply_mempool_diffs(
        self, values: Mapping[TxIn, Any], keys: frozenset[TxIn], st: TickedShelleyLedgerState
    ) -> TickedShelleyLedgerState:
        """The default ``applyMempoolDiffs = applyDiffForKeysOnTables`` (SupportsMempool.hs:233-242)."""
        from vibe.cardano.storage.ledger_db.diff import apply_diff_for_keys

        return self.with_ledger_tables(
            st, apply_diff_for_keys(values, keys, self.project_ledger_tables(st))
        )

    def mk_mempool_apply_tx_error(self, st: Any, reason: str) -> ApplyTxError | None:
        """``mkMempoolApplyTxError _tlst txt = ($ txt) <$> mkEraMkMempoolApplyTxError (Proxy @era)``
        (Mempool.hs:224): Conway's ``ConwayMempoolFailure`` (:func:`mk_conway_mempool_apply_tx_error`).
        """
        return mk_conway_mempool_apply_tx_error(reason)

    # -- TxLimits (Mempool.hs:885-903) ---------------------------------------

    def tx_wire_size(self, tx: GenTx) -> int:
        """``txWireSize`` (:func:`tx_wire_size`)."""
        return tx_wire_size(tx)

    def tx_measure_phase1(
        self, cfg: ShelleyLedgerConfig, st: TickedShelleyLedgerState, tx: GenTx
    ) -> AlonzoMeasure:
        """``txMeasurePhase1 _cfg st tx = runValidation $ txMeasureAlonzo st tx`` (Mempool.hs:894).

        Raises:
            ApplyTxErrException: ``MaxTxSizeUTxO`` and/or ``ExUnitsTooBigUTxO``.
        """
        from vibe.cardano.consensus.shelley.ledger import get_pparams

        try:
            return run_validation(
                tx_measure_alonzo(get_pparams(st.ticked_shelley_ledger_state), tx.tx)
            )
        except NotImplementedError as e:
            raise _fail_closed(e) from e

    def tx_measure_phase2(
        self, cfg: ShelleyLedgerConfig, st: TickedShelleyLedgerState, tx: GenTx
    ) -> RefScriptSize:
        """``txMeasurePhase2 _cfg st tx = runValidation $ txMeasureRefScripts st tx`` (Mempool.hs:895).

        ``st`` holds the transaction's values (``ValuesMK``).

        Raises:
            ApplyTxErrException: ``ConwayTxRefScriptsSizeTooBig``.
        """
        from vibe.cardano.consensus.shelley.ledger import get_pparams

        try:
            return run_validation(
                tx_measure_ref_scripts(
                    get_pparams(st.ticked_shelley_ledger_state),
                    st.ticked_shelley_ledger_tables or {},
                    tx.tx,
                )
            )
        except NotImplementedError as e:
            raise _fail_closed(e) from e

    def block_capacity_tx_measure(
        self, cfg: ShelleyLedgerConfig, st: TickedShelleyLedgerState
    ) -> ConwayTxMeasure:
        """``blockCapacityTxMeasure _cfg = uncurry TxMeasure . blockCapacityConwayMeasure`` (Mempool.hs:896)."""
        from vibe.cardano.consensus.shelley.ledger import get_pparams

        return block_capacity_tx_measure_conway(get_pparams(st.ticked_shelley_ledger_state))

    def tx_measure_zero(self) -> ConwayTxMeasure:
        """``Measure.zero :: TxMeasure (ShelleyBlock p ConwayEra)``."""
        return TxMeasure(AlonzoMeasure.zero(), RefScriptSize.zero())

    # -- HasTxId and Show (GenTxId blk) (Mempool.hs:241-266, 302-312) ---------

    def tx_id(self, tx: GenTx) -> TxId:
        """``txId (ShelleyTx i _) = ShelleyTxId i`` (Mempool.hs:258-259)."""
        return tx.tx_id

    def show_tx_id(self, txid: TxId) -> str:
        """``show = condense`` of a ``GenTxId``: ``"txid: " <> show i`` (Mempool.hs:302-312),
        ``show`` of ``TxId`` the derived record ``TxId {unTxId = SafeHash "<hex>"}``
        (cardano-ledger-core TxIn.hs:65-66, Hashes.hs:309-311; a ``Hash`` shows as its
        quoted hex).
        """
        return f'txid: TxId {{unTxId = SafeHash "{bytes(txid).hex()}"}}'

    # -- HasLedgerTables (Shelley/Ledger/Ledger.hs:400-456) and Tables.Utils ------

    def empty_keys(self) -> frozenset[TxIn]:
        """``emptyLedgerTables :: LedgerTables blk KeysMK``."""
        return frozenset()

    def union_keys(self, a: frozenset[TxIn], b: frozenset[TxIn]) -> frozenset[TxIn]:
        """``(<>)`` on ``KeysMK`` (``Set.union``)."""
        return a | b

    def empty_values(self) -> dict[TxIn, Any]:
        """``emptyLedgerTables :: LedgerTables blk ValuesMK``."""
        return {}

    def union_values(self, a: Mapping[TxIn, Any], b: Mapping[TxIn, Any]) -> dict[TxIn, Any]:
        """``ltliftA2 unionValues``: left-biased ``Map.union`` (Tables/Utils.hs:332-337)."""
        out = dict(b)
        out.update(a)
        return out

    def restrict_values(
        self, values: Mapping[TxIn, Any], keys: frozenset[TxIn]
    ) -> dict[TxIn, Any]:
        """``ltliftA2 restrictValuesMK``: ``Map.restrictKeys`` (Tables/Utils.hs:320-325)."""
        return {k: v for k, v in values.items() if k in keys}

    def empty_diffs(self) -> dict[TxIn, Any]:
        """``emptyLedgerTables :: LedgerTables blk DiffMK``."""
        return {}

    def raw_prepend_diffs(self, d1: Mapping[TxIn, Any], d2: Mapping[TxIn, Any]) -> dict[TxIn, Any]:
        """``rawPrependDiffs``: ``d1 <> d2``, right-biased per key (Tables/Utils.hs:129-136, Diff.hs:76-91)."""
        from vibe.cardano.storage.ledger_db.diff import diff_append

        return diff_append(d1, d2)

    def project_ledger_tables(self, st: Any) -> Any:
        """``projectLedgerTables``: the ticked (or unticked) state's table; ``{}`` for ``EmptyMK``."""
        t = (
            st.ticked_shelley_ledger_tables
            if hasattr(st, "ticked_shelley_ledger_tables")
            else st.shelley_ledger_tables
        )
        return {} if t is None else t

    def with_ledger_tables(self, st: Any, tables: Any) -> Any:
        """``withLedgerTables``: ``st`` with ``tables``."""
        if hasattr(st, "ticked_shelley_ledger_tables"):
            return replace(st, ticked_shelley_ledger_tables=tables)
        return replace(st, shelley_ledger_tables=tables)

    def forget_ledger_tables(self, st: Any) -> Any:
        """``forgetLedgerTables``: the state with ``EmptyMK`` (``None``)."""
        return self.with_ledger_tables(st, None)

    def apply_diffs(self, st_values: Any, st_diffs: Any) -> Any:
        """``applyDiffs l1 l2 = ltwith l2 (ltliftA2 applyDiffsMK (ltprj l1) (ltprj l2))``:
        ``st_diffs`` with ``st_values``'s values and its own diffs applied (``ValuesMK``;
        Ledger/Tables/Utils.hs:157-179). The HFC ``reapplyTxs`` folds it over a batch
        upgraded from another era (HardFork/Combinator/Mempool.hs:198-222; m7.8.9d).
        """
        from vibe.cardano.storage.ledger_db.diff import apply_diff

        return self.with_ledger_tables(
            st_diffs,
            apply_diff(
                self.project_ledger_tables(st_values), self.project_ledger_tables(st_diffs)
            ),
        )


#: The Conway instance (one object: it holds no state).
CONWAY_LEDGER_SUPPORTS_MEMPOOL = ConwayLedgerSupportsMempool()


class PreConwayLedgerSupportsMempool(ConwayLedgerSupportsMempool):
    """The Shelley..Babbage instances, failing closed (DEFER-LOW, VNODE-573 "Not in scope").

    Their ledger rules are not ported: ``applyTx``, ``reapplyTx`` and both measures
    raise ``MempoolFailClosed``, so no transaction of these eras is accepted or given a
    made-up error. ``mkMempoolApplyTxError`` is Haskell's ``Nothing`` for them
    (``mkEraMkMempoolApplyTxError _prx = Nothing``, Eras.hs:177-206). The block
    capacity has era-specific shapes (Mempool.hs:808-880) and is not ported either.
    """

    def __init__(self, era: CardanoEra) -> None:
        if not CardanoEra.SHELLEY <= era < CardanoEra.CONWAY:
            raise ValueError(f"{era.name} is not a pre-Conway Shelley-based era")
        self.era = era

    def _closed(self) -> ApplyTxErrException[Any]:
        return _fail_closed(NotImplementedError(f"{self.era.name} applyTx: DEFER-LOW (S4)"))

    def apply_tx(self, cfg: Any, wti: WhetherToIntervene, slot: int, tx: Any, st: Any) -> Any:
        """Fails closed."""
        raise self._closed()

    def reapply_tx(self, cfg: Any, slot: int, vtx: Any, st: Any) -> Any:
        """Fails closed."""
        raise self._closed()

    def tx_measure_phase1(self, cfg: Any, st: Any, tx: Any) -> Any:
        """Fails closed."""
        raise self._closed()

    def tx_measure_phase2(self, cfg: Any, st: Any, tx: Any) -> Any:
        """Fails closed."""
        raise self._closed()

    def mk_mempool_apply_tx_error(self, st: Any, reason: str) -> None:
        """``Nothing`` before Conway (Eras.hs:177-206)."""
        return None

    def block_capacity_tx_measure(self, cfg: Any, st: Any) -> Any:
        """Not ported (DEFER-LOW).

        Raises:
            NotImplementedError: always.
        """
        raise NotImplementedError(f"{self.era.name} blockCapacityTxMeasure: DEFER-LOW (S4)")
