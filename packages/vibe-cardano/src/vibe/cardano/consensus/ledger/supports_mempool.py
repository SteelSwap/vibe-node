"""Ouroboros.Consensus.Ledger.SupportsMempool -- what the mempool needs from a ledger.

Contract module (M7 rework plan §2.2, S8b row). The mempool (m7.8.7) is
generic over :class:`LedgerSupportsMempool` and :class:`TxLimits`; the
Cardano/Conway instance is m7.8.9 (``Ouroboros.Consensus.Shelley.Ledger.Mempool``
plus the HFC dispatch in ``Ouroboros.Consensus.HardFork.Combinator.Mempool``),
which calls the ledger's ``apply_tx``/``reapply_tx`` from
``vibe.cardano.ledger.api.mempool`` (m7.4.0a).

Haskell: ``Ouroboros.Consensus.Ledger.SupportsMempool``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Ledger/SupportsMempool.hs, written ``SupportsMempool.hs``
below), ouroboros-consensus 5.5.0.0 (cardano-node 11.2.4).

**Type families become type parameters.** Haskell indexes everything by the
block type ``blk`` through type and data families (``GenTx blk``,
``Validated (GenTx blk)``, ``ApplyTxErr blk``, ``TxId (GenTx blk)``,
``TickedLedgerState blk mk``, ``LedgerTables blk mk``, ``TxMeasurePhase1 blk``,
``TxMeasurePhase2 blk``, ``TxEbMeasure blk``). Python has no type families, so
the Protocols take them as PEP 695 type parameters, named after the family.
The ledger-table "map kinds" (``ValuesMK``, ``DiffMK``, ``KeysMK``,
``EmptyMK``) are not separate Python types: the docstrings say which one a
value carries, as the Haskell signatures do.

**``Except (ApplyTxErr blk) a``.** A function whose Haskell result is
``Except (ApplyTxErr blk) a`` returns ``a`` and raises
:class:`ApplyTxErrException` carrying the error (``runExcept`` is
``try``/``except``). A tagged exception keeps the error distinguishable from
the result in code that is generic over ``ApplyTxErr``.

**Leios (``TxEbMeasure``, ``txEbMeasure``, ``ebCapacityTxMeasure``,
``mempoolEbReservation``).** They are in the 11.2.4 class, so they are in the
contract. For Conway they are inert: ``ebCapacityTxMeasure`` is zero and the
reservation is the identity (``SupportsMempool.hs:462-495``). Leios behaviour
is NEW (plan §7.2).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol, Self

__haskell_api__ = "Ouroboros.Consensus.Ledger.SupportsMempool"

__all__ = [
    "ApplyTxErrException",
    "ByteSize32",
    "ConvertRawTxId",
    "HasByteSize",
    "HasTxId",
    "HasTxs",
    "IgnoringOverflow",
    "Invalidated",
    "LedgerSupportsMempool",
    "Measure",
    "ReapplyTxsResult",
    "TrivialTxMeasurePhase2",
    "TxLimits",
    "TxMeasure",
    "TxMeasurePhase1Metrics",
    "TxMeasurePhase2Metrics",
    "WhatToDoWithTxDiffs",
    "WhetherToIntervene",
    "nothing_mk_mempool_apply_tx_error",
]

_WORD32 = 1 << 32


# ---------------------------------------------------------------------------
# Data.Measure (package ``measures``; not vendored)
# ---------------------------------------------------------------------------


class Measure(Protocol):
    """``class Measure a``: a lattice-ordered monoid (``zero``, ``plus``, ``min``, ``max``).

    Haskell: ``Data.Measure`` from the ``measures`` package (a dependency of
    ouroboros-consensus 5.5.0.0; not vendored). Every ``TxMeasure`` component
    is a ``Measure``; the mempool and the forge combine them only through
    these operations. ``zero`` is a class-level constant in Haskell; a Python
    type exposes it as a ``zero()`` classmethod.
    """

    @classmethod
    def zero(cls) -> Self:
        """``zero``: the identity of :meth:`plus`."""
        ...

    def plus(self, other: Self) -> Self:
        """``plus``: componentwise sum."""
        ...

    def min(self, other: Self) -> Self:
        """``min``: componentwise meet."""
        ...

    def max(self, other: Self) -> Self:
        """``max``: componentwise join."""
        ...


# ---------------------------------------------------------------------------
# Flags
# ---------------------------------------------------------------------------


class WhetherToIntervene(Enum):
    """Whether the mempool rejects a valid-but-problematic tx to protect its author.

    ``DO_NOT_INTERVENE`` for remote peers (N2N: a valid tx with a failing
    script goes into a block and the ledger charges its collateral);
    ``INTERVENE`` for local clients (N2C: such a tx is rejected).

    Haskell: ``data WhetherToIntervene = DoNotIntervene | Intervene``
    (SupportsMempool.hs:88-97).
    """

    DO_NOT_INTERVENE = "DoNotIntervene"
    INTERVENE = "Intervene"


class WhatToDoWithTxDiffs(Enum):
    """Whether :meth:`LedgerSupportsMempool.reapply_txs` keeps each tx's diffs.

    ``COLLECT`` when re-syncing with the LedgerDB (``InputTxDiffs`` is the
    tx's ``LedgerTables blk DiffMK``); ``DISCARD`` when taking a snapshot for
    forging (``InputTxDiffs`` is ``()``).

    Haskell: ``type data WhatToDoWithTxDiffs = Collect | Discard`` and the
    ``InputTxDiffs`` type family (SupportsMempool.hs:102-108).
    """

    COLLECT = "Collect"
    DISCARD = "Discard"


# ---------------------------------------------------------------------------
# Errors and results
# ---------------------------------------------------------------------------


class ApplyTxErrException[ApplyTxErr](Exception):
    """The ``Left`` of ``Except (ApplyTxErr blk) a``, raised by the methods below.

    Not a Haskell type: Python's encoding of ``Except`` (module docstring).
    ``err`` is the ``ApplyTxErr blk`` value; for Cardano it is the HFC
    ``HardForkApplyTxErr`` (m7.3.0b ``consensus/hardfork/combinator/mempool.py``)
    whose Conway arm is the ledger's ``ApplyTxError`` (m7.4.0a).
    """

    def __init__(self, err: ApplyTxErr) -> None:
        super().__init__(err)
        self.err = err


@dataclass(frozen=True, slots=True)
class Invalidated[GenTx, ApplyTxErr]:
    """A previously valid tx that re-application rejected, with the reason.

    Haskell: ``data Invalidated blk = Invalidated { getInvalidated, getReason }``
    (SupportsMempool.hs:580-583).
    """

    get_invalidated: GenTx
    get_reason: ApplyTxErr


@dataclass(frozen=True, slots=True)
class ReapplyTxsResult[GenTx, ValidatedGenTx, ApplyTxErr, InputTxDiffs, Extra, TickedLedgerState]:
    """Result of :meth:`LedgerSupportsMempool.reapply_txs`.

    ``validated_txs`` keeps the input order (the mempool filters its
    ``TxTicket`` sequence with it); the order of ``invalidated_txs`` does not
    matter. ``resulting_state`` carries no tables (``EmptyMK``).

    Haskell: ``data ReapplyTxsResult extra blk wtd`` (SupportsMempool.hs:260-268).
    """

    invalidated_txs: tuple[Invalidated[GenTx, ApplyTxErr], ...]
    validated_txs: tuple[tuple[ValidatedGenTx, InputTxDiffs, Extra], ...]
    resulting_state: TickedLedgerState


def nothing_mk_mempool_apply_tx_error(state: Any, reason: str) -> None:
    """``mkMempoolApplyTxError`` for a block type that can never build the error.

    Haskell: ``nothingMkMempoolApplyTxError _ _ = Nothing``
    (SupportsMempool.hs:257-258).
    """
    return None


# ---------------------------------------------------------------------------
# LedgerSupportsMempool
# ---------------------------------------------------------------------------


class LedgerSupportsMempool[
    LedgerConfig,
    GenTx,
    ValidatedGenTx,
    ApplyTxErr,
    TickedLedgerState,
    LedgerTables,
](Protocol):
    """The ledger operations the mempool uses, for one block type.

    Methods mirror the class methods in declaration order. The superclasses
    ``UpdateLedger blk`` and ``TxLimits blk`` are separate Protocols
    (:class:`TxLimits` here; ``UpdateLedger`` is the ledger contract's).

    Haskell: ``class LedgerSupportsMempool blk`` (SupportsMempool.hs:110-253).
    """

    def tx_invariant(self, tx: GenTx) -> bool:
        """``txInvariant``: internal invariants of the tx hold (default ``True``).

        Haskell: SupportsMempool.hs:121-123.
        """
        ...

    def apply_tx(
        self,
        cfg: LedgerConfig,
        wti: WhetherToIntervene,
        slot: int,
        tx: GenTx,
        st: TickedLedgerState,
    ) -> tuple[TickedLedgerState, ValidatedGenTx]:
        """``applyTx``: validate a new tx against a ticked state.

        ``slot`` is the slot of the block that will contain the tx. ``st``
        holds only the values this tx needs (``ValuesMK``); the result state
        holds the diffs of this tx alone (``DiffMK``).

        Raises:
            ApplyTxErrException: the ``Left`` of ``Except (ApplyTxErr blk)``.

        Haskell: SupportsMempool.hs:125-141.
        """
        ...

    def reapply_tx(
        self, cfg: LedgerConfig, slot: int, vtx: ValidatedGenTx, st: TickedLedgerState
    ) -> TickedLedgerState:
        """``reapplyTx``: re-apply a previously validated tx to a (possibly different) state.

        Expensive checks (witnesses, scripts) may be skipped; double-spend and
        other state checks are not. Input and result carry values (``ValuesMK``).

        Raises:
            ApplyTxErrException: the ``Left`` of ``Except (ApplyTxErr blk)``.

        Haskell: SupportsMempool.hs:143-161.
        """
        ...

    def reapply_txs(
        self,
        cfg: LedgerConfig,
        slot: int,
        txs: Sequence[tuple[ValidatedGenTx, Any, Any]],
        st: TickedLedgerState,
    ) -> ReapplyTxsResult[GenTx, ValidatedGenTx, ApplyTxErr, Any, Any, TickedLedgerState]:
        """``reapplyTxs``: re-apply a list of validated txs, keeping their order.

        Each element is ``(validated tx, InputTxDiffs blk wtd, extra)``; see
        :class:`WhatToDoWithTxDiffs`. The default is a left fold of
        :meth:`reapply_tx` that drops each invalid tx and continues from the
        previous state; the HFC overrides it to project tables once.

        Haskell: SupportsMempool.hs:163-201.
        """
        ...

    def tx_forget_validated(self, vtx: ValidatedGenTx) -> GenTx:
        """``txForgetValidated``: drop the evidence of validation.

        Haskell: SupportsMempool.hs:203-204.
        """
        ...

    def get_transaction_key_sets(self, tx: GenTx) -> LedgerTables:
        """``getTransactionKeySets``: the table keys (``KeysMK``) needed to apply ``tx``.

        For Cardano this includes the inputs of reference scripts (their size
        enters the tx measure).

        Haskell: SupportsMempool.hs:206-210.
        """
        ...

    def prepend_mempool_diffs(
        self, st1: TickedLedgerState, st2: TickedLedgerState
    ) -> TickedLedgerState:
        """``prependMempoolDiffs``: prepend the diffs of ``st1`` to those of ``st2`` (``DiffMK``).

        Haskell: SupportsMempool.hs:223-231 (default ``prependDiffs``).
        """
        ...

    def apply_mempool_diffs(
        self, values: LedgerTables, keys: LedgerTables, st: TickedLedgerState
    ) -> TickedLedgerState:
        """``applyMempoolDiffs``: apply the diffs in ``st`` to ``values`` restricted to ``keys``.

        ``values`` is ``ValuesMK``, ``keys`` is ``KeysMK``, ``st`` is
        ``DiffMK``; the result is ``ValuesMK``.

        Haskell: SupportsMempool.hs:233-242 (default ``applyDiffForKeysOnTables``).
        """
        ...

    def mk_mempool_apply_tx_error(self, st: TickedLedgerState, reason: str) -> ApplyTxErr | None:
        """``mkMempoolApplyTxError``: the era's error for a mempool-side rejection, if any.

        This is what LocalTxSubmission sends when the mempool rejects a tx
        for its own reasons (for example the soft timeout). ``st`` selects the
        era for the HFC.

        Haskell: SupportsMempool.hs:244-253.
        """
        ...


# ---------------------------------------------------------------------------
# Transaction identifiers
# ---------------------------------------------------------------------------


class HasTxId[Tx, TxId](Protocol):
    """Transactions with an identifier, unique up to the ledger rules.

    Two txs with the same id are the same tx according to the ledger, but
    may differ in, e.g., witnesses. For Cardano the id is the Blake2b-256 of
    the original tx-body bytes (m7.1.13 ``gentx_id``).

    Haskell: ``class HasTxId tx`` with ``txId`` (SupportsMempool.hs:278-293).
    """

    def tx_id(self, tx: Tx) -> TxId:
        """``txId``: the id of ``tx``; cheap, called often."""
        ...


class ConvertRawTxId[TxId](Protocol):
    """Raw hash bytes of a tx id.

    Haskell: ``class ConvertRawTxId tx`` with ``toRawTxIdHash``
    (SupportsMempool.hs:296-299).
    """

    def to_raw_tx_id_hash(self, txid: TxId) -> bytes:
        """``toRawTxIdHash``: the id's raw hash bytes (``ShortByteString``)."""
        ...


class HasTxs[Blk, GenTx](Protocol):
    """Collect the txs of a block (tooling only).

    Haskell: ``class HasTxs blk`` with ``extractTxs`` (SupportsMempool.hs:308-310).
    """

    def extract_txs(self, blk: Blk) -> list[GenTx]:
        """``extractTxs``: the block's txs, in no particular order."""
        ...


# ---------------------------------------------------------------------------
# Tx sizes
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, order=True)
class ByteSize32:
    """A byte size; ``Word32`` arithmetic that wraps on overflow.

    ``plus`` is modular (``IgnoringOverflow``), so callers guard against
    overflow as ``pureTryAddTx`` does. There is deliberately no ``Num``
    instance (no subtraction).

    Haskell: ``newtype ByteSize32 = ByteSize32 { unByteSize32 :: Word32 }``
    (SupportsMempool.hs:517-527), whose ``Semigroup``/``Monoid`` come from
    ``Measure (IgnoringOverflow ByteSize32)`` (SupportsMempool.hs:549-553).
    """

    un_byte_size32: int

    def __post_init__(self) -> None:
        if not 0 <= self.un_byte_size32 < _WORD32:
            raise ValueError(f"ByteSize32 out of Word32 range: {self.un_byte_size32}")

    @classmethod
    def zero(cls) -> ByteSize32:
        """``mempty``/``zero``: ``ByteSize32 0``."""
        return cls(0)

    def plus(self, other: ByteSize32) -> ByteSize32:
        """``<>``/``plus``: ``Word32`` addition, wrapping on overflow."""
        return ByteSize32((self.un_byte_size32 + other.un_byte_size32) % _WORD32)

    def min(self, other: ByteSize32) -> ByteSize32:
        """``min`` on the ``Word32``."""
        return self if self.un_byte_size32 <= other.un_byte_size32 else other

    def max(self, other: ByteSize32) -> ByteSize32:
        """``max`` on the ``Word32``."""
        return self if self.un_byte_size32 >= other.un_byte_size32 else other

    def tx_measure_byte_size(self) -> ByteSize32:
        """``instance HasByteSize ByteSize32``: ``txMeasureByteSize = id`` (SupportsMempool.hs:559-560)."""
        return self

    def tx_measure_metric_tx_size_bytes(self) -> ByteSize32:
        """``instance TxMeasurePhase1Metrics ByteSize32``: ``id`` (SupportsMempool.hs:573-574)."""
        return self

    def tx_measure_metric_ex_units_memory(self) -> int:
        """``txMeasureMetricExUnitsMemory _ = 0`` (SupportsMempool.hs:575)."""
        return 0

    def tx_measure_metric_ex_units_steps(self) -> int:
        """``txMeasureMetricExUnitsSteps _ = 0`` (SupportsMempool.hs:576)."""
        return 0


@dataclass(frozen=True, slots=True, order=True)
class IgnoringOverflow[A]:
    """``a`` with a ``Measure`` that ignores overflow.

    Haskell has a ``Measure`` instance only for ``IgnoringOverflow ByteSize32``,
    which is :class:`ByteSize32`'s own ``plus``/``min``/``max``; this wrapper
    exists so code that names the type has it. Its presence is a warning that
    overflow must be guarded against.

    Haskell: ``newtype IgnoringOverflow a`` (SupportsMempool.hs:540-553).
    """

    un_ignoring_overflow: A


class HasByteSize(Protocol):
    """A measure with a byte-size component.

    Haskell: ``class HasByteSize a`` with ``txMeasureByteSize``
    (SupportsMempool.hs:555-560).
    """

    def tx_measure_byte_size(self) -> ByteSize32:
        """``txMeasureByteSize``: the byte-size component."""
        ...


class TxMeasurePhase1Metrics(Protocol):
    """Metrics of the phase-1 measure (traced and reported over LocalTxMonitor).

    Haskell: ``class TxMeasurePhase1Metrics msr`` (SupportsMempool.hs:562-565);
    the ``ByteSize32`` instance reports zero ExUnits (:573-576).
    """

    def tx_measure_metric_tx_size_bytes(self) -> ByteSize32:
        """``txMeasureMetricTxSizeBytes``."""
        ...

    def tx_measure_metric_ex_units_memory(self) -> int:
        """``txMeasureMetricExUnitsMemory`` (``Natural``)."""
        ...

    def tx_measure_metric_ex_units_steps(self) -> int:
        """``txMeasureMetricExUnitsSteps`` (``Natural``)."""
        ...


class TxMeasurePhase2Metrics(Protocol):
    """Metrics of the phase-2 (UTxO-dependent) measure.

    Haskell: ``class TxMeasurePhase2Metrics msr`` with
    ``txMeasureMetricRefScriptsSizeBytes`` (SupportsMempool.hs:567-571).
    """

    def tx_measure_metric_ref_scripts_size_bytes(self) -> ByteSize32:
        """``txMeasureMetricRefScriptsSizeBytes``."""
        ...


@dataclass(frozen=True, slots=True)
class TxMeasure[Phase1: Measure, Phase2: Measure]:
    """The (multi-dimensional) size of a tx in a block: phase 1 plus phase 2.

    Phase 1 needs no UTxO (bytes, ExUnits); phase 2 does (for Cardano the
    reference-script bytes). The ``Measure`` instance is derived
    generically, i.e. componentwise; ``zero`` is
    ``TxMeasure(Phase1.zero(), Phase2.zero())`` at the use site, because a
    generic Python class cannot name its components' types. The byte size
    and phase-1 metrics come from ``tm_phase1``, the ref-scripts metric from
    ``tm_phase2`` (SupportsMempool.hs:332-343). For Conway, ``Phase1`` is the Alonzo
    measure (byte size, ExUnits) and ``Phase2`` the ref-scripts size
    (``Ouroboros.Consensus.Shelley.Ledger.Mempool``, m7.8.3).

    Haskell: ``data TxMeasure blk = TxMeasure { tmPhase1, tmPhase2 }``
    (SupportsMempool.hs:316-343).
    """

    tm_phase1: Phase1
    tm_phase2: Phase2

    def plus(self, other: TxMeasure[Phase1, Phase2]) -> TxMeasure[Phase1, Phase2]:
        """``plus``, componentwise."""
        return TxMeasure(
            self.tm_phase1.plus(other.tm_phase1), self.tm_phase2.plus(other.tm_phase2)
        )

    def min(self, other: TxMeasure[Phase1, Phase2]) -> TxMeasure[Phase1, Phase2]:
        """``min``, componentwise."""
        return TxMeasure(self.tm_phase1.min(other.tm_phase1), self.tm_phase2.min(other.tm_phase2))

    def max(self, other: TxMeasure[Phase1, Phase2]) -> TxMeasure[Phase1, Phase2]:
        """``max``, componentwise."""
        return TxMeasure(self.tm_phase1.max(other.tm_phase1), self.tm_phase2.max(other.tm_phase2))

    def tx_measure_byte_size(self) -> ByteSize32:
        """``txMeasureByteSize = txMeasureByteSize . tmPhase1`` (SupportsMempool.hs:332-333)."""
        return self.tm_phase1.tx_measure_byte_size()

    def tx_measure_metric_tx_size_bytes(self) -> ByteSize32:
        """Phase 1's ``txMeasureMetricTxSizeBytes`` (SupportsMempool.hs:337-338)."""
        return self.tm_phase1.tx_measure_metric_tx_size_bytes()

    def tx_measure_metric_ex_units_memory(self) -> int:
        """Phase 1's ``txMeasureMetricExUnitsMemory`` (SupportsMempool.hs:339)."""
        return self.tm_phase1.tx_measure_metric_ex_units_memory()

    def tx_measure_metric_ex_units_steps(self) -> int:
        """Phase 1's ``txMeasureMetricExUnitsSteps`` (SupportsMempool.hs:340)."""
        return self.tm_phase1.tx_measure_metric_ex_units_steps()

    def tx_measure_metric_ref_scripts_size_bytes(self) -> ByteSize32:
        """Phase 2's ``txMeasureMetricRefScriptsSizeBytes`` (SupportsMempool.hs:342-343)."""
        return self.tm_phase2.tx_measure_metric_ref_scripts_size_bytes()


@dataclass(frozen=True, slots=True)
class TrivialTxMeasurePhase2:
    """The phase-2 measure of blocks without UTxO-dependent size components.

    Every operation returns the single value; its ref-scripts metric is zero.

    Haskell: ``data TrivialTxMeasurePhase2`` and its ``Measure`` and
    ``TxMeasurePhase2Metrics`` instances (SupportsMempool.hs:345-356).
    """

    @classmethod
    def zero(cls) -> TrivialTxMeasurePhase2:
        """``zero``."""
        return cls()

    def plus(self, other: TrivialTxMeasurePhase2) -> TrivialTxMeasurePhase2:
        """``plus _ _ = TrivialTxMeasurePhase2``."""
        return self

    def min(self, other: TrivialTxMeasurePhase2) -> TrivialTxMeasurePhase2:
        """``min _ _ = TrivialTxMeasurePhase2``."""
        return self

    def max(self, other: TrivialTxMeasurePhase2) -> TrivialTxMeasurePhase2:
        """``max _ _ = TrivialTxMeasurePhase2``."""
        return self

    def tx_measure_metric_ref_scripts_size_bytes(self) -> ByteSize32:
        """``txMeasureMetricRefScriptsSizeBytes _ = mempty``."""
        return ByteSize32(0)


class TxLimits[LedgerConfig, GenTx, TickedLedgerState, TxMeasureT, Phase1, Phase2, TxEbMeasure](
    Protocol
):
    """Per-tx and per-block size limits of one block type.

    ``TxMeasureT`` is ``TxMeasure Phase1 Phase2``. The two invariants the
    mempool relies on (else ``add_tx`` could block forever): a ``Phase1``
    result is ``<=`` the block capacity's phase 1, and likewise phase 2.

    Haskell: ``class TxLimits blk`` (SupportsMempool.hs:371-495).
    """

    def tx_wire_size(self, tx: GenTx) -> int:
        """``txWireSize``: the size the diffusion layer sees (``SizeInBytes``, Word32).

        For Cardano this includes the HFC era envelope and CBOR-in-CBOR
        overhead; it is what TxSubmission advertises.

        Haskell: SupportsMempool.hs:399-400.
        """
        ...

    def tx_measure_phase1(self, cfg: LedgerConfig, st: TickedLedgerState, tx: GenTx) -> Phase1:
        """``txMeasurePhase1``: the UTxO-independent size of ``tx`` in a block.

        ``st`` has no table values (``EmptyMK``): the mempool measures phase 1
        before reading the tables, so it can reject a tx without that read.

        Raises:
            ApplyTxErrException: ``tx`` violates a per-tx limit.

        Haskell: SupportsMempool.hs:402-438.
        """
        ...

    def tx_measure_phase2(self, cfg: LedgerConfig, st: TickedLedgerState, tx: GenTx) -> Phase2:
        """``txMeasurePhase2``: the UTxO-dependent size of ``tx`` (``st`` has ``ValuesMK``).

        Raises:
            ApplyTxErrException: ``tx`` violates a per-tx limit.

        Haskell: SupportsMempool.hs:440-453.
        """
        ...

    def block_capacity_tx_measure(self, cfg: LedgerConfig, st: TickedLedgerState) -> TxMeasureT:
        """``blockCapacityTxMeasure``: the capacity for txs in one block.

        Haskell: SupportsMempool.hs:455-460.
        """
        ...

    def tx_eb_measure(self, measure: TxMeasureT) -> TxEbMeasure:
        """``txEbMeasure``: a tx's Leios endorser-block measure; never zero.

        Haskell: SupportsMempool.hs:462-476 (the ``proxy blk`` argument is the
        Protocol instance itself).
        """
        ...

    def eb_capacity_tx_measure(self, cfg: LedgerConfig, st: TickedLedgerState) -> TxEbMeasure:
        """``ebCapacityTxMeasure``: endorser-block capacity; zero without Leios (Conway).

        Haskell: SupportsMempool.hs:478-485.
        """
        ...

    def mempool_eb_reservation(self, eb: TxEbMeasure) -> TxMeasureT:
        """``mempoolEbReservation``: room the mempool reserves for endorser blocks.

        The identity for blocks without endorser blocks.

        Haskell: SupportsMempool.hs:487-495.
        """
        ...
