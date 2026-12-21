"""Cardano.Ledger.Shelley.API.Mempool -- the ledger's transaction API for the mempool.

Contract module (M7 rework plan §2.2, S4a row). This is what consensus's
``Ouroboros.Consensus.Shelley.Ledger.Mempool`` (``applyShelleyTx``,
``reapplyShelleyTx``) calls, and what the mempool (m7.8.7/8.9) and
LocalTxSubmission (m7.8.10) consume: ``apply_tx_with_full_validation``,
``reapply_validated_tx``, ``ApplyTxError`` and its CBOR, ``mk_mempool_env``,
``mk_mempool_state``.

Haskell: ``Cardano.Ledger.Shelley.API.Mempool``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Mempool.hs),
with the Conway instance in ``Cardano.Ledger.Conway``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway.hs:48-57).
cardano-ledger-api 1.x at the 11.2.4 pin has no ``Cardano.Ledger.Api.Mempool``
module; the plan places this contract at ``ledger/api/mempool.py`` and it
mirrors the Shelley API module the node actually uses.

Only the Conway era is in scope (plan §2.4; earlier eras are DEFER-LOW).
The rule behind it (MEMPOOL → LEDGER) is m7.4.21; here the entry points are
stubs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Self

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals, ProtVer, TxIx
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
    from vibe.cardano.ledger.small_steps import ValidationPolicy

__haskell_api__ = "Cardano.Ledger.Shelley.API.Mempool"

__all__ = [
    "ApplyTxError",
    "LedgerEnv",
    "MempoolEnv",
    "MempoolState",
    "Validated",
    "ValidatedTx",
    "apply_tx",
    "apply_tx_with_full_validation",
    "internal_apply_tx_with_validation",
    "internal_reapply_validated_tx",
    "mk_mempool_env",
    "mk_mempool_state",
    "reapply_tx",
    "reapply_validated_tx",
]

_STUB = "lands in m7.4.21-conway-ledger-mempool"


@dataclass(frozen=True, slots=True)
class LedgerEnv:
    """``LedgerEnv era``: the environment of the LEDGER and MEMPOOL rules.

    Haskell: Cardano.Ledger.Shelley.Rules.Ledger.LedgerEnv
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Ledger.hs:102-108).
    Conway's LEDGER uses the same record. ``ledger_epoch_no`` is
    ``Maybe EpochNo`` (``None`` from :func:`mk_mempool_env`); ``ledger_account``
    is the ``ChainAccountState`` (m7.4.0b contract).
    """

    ledger_slot_no: int
    ledger_epoch_no: int | None
    ledger_ix: TxIx
    ledger_pp: ConwayPParams
    ledger_account: Any  # ChainAccountState (vibe.cardano.ledger.core.state, m7.4.0b)


#: ``type MempoolEnv era = LedgerEnv era`` (Mempool.hs:346).
MempoolEnv = LedgerEnv

#: ``type MempoolState era = LedgerState era`` (Mempool.hs:348). The type is
#: S4b's ``LedgerState`` (``vibe.cardano.ledger.eras.shelley.ledger_state``,
#: m7.4.0b); this alias is documentation only.
MempoolState = Any


@dataclass(frozen=True, slots=True)
class ApplyTxError:
    """``ApplyTxError ConwayEra = ConwayApplyTxError (NonEmpty (ConwayLedgerPredFailure ConwayEra))``.

    ``failures`` is non-empty and in the order the STS interpreter returns it.
    ``Semigroup`` (``<>``) concatenates (``+``). CBOR is the derived newtype
    encoding of the ``NonEmpty`` list: the era-local inner bytes that
    consensus wraps in the HFC era envelope (``ApplyTxErr``).

    Haskell: Cardano.Ledger.Conway.ApplyTxError (Conway.hs:48-51);
    class ApplyTx (Mempool.hs:169-259).
    """

    failures: tuple[Any, ...]

    def __post_init__(self) -> None:
        if not self.failures:
            raise ValueError("ApplyTxError holds a NonEmpty list")

    def __add__(self, other: ApplyTxError) -> ApplyTxError:
        return ApplyTxError(self.failures + other.failures)

    def to_cbor(self) -> bytes:
        """``encCBOR``: the ``NonEmpty ConwayLedgerPredFailure`` list."""
        raise NotImplementedError(f"ApplyTxError.to_cbor {_STUB}")

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        """``decCBOR``."""
        raise NotImplementedError(f"ApplyTxError.from_cbor {_STUB}")


@dataclass(frozen=True, slots=True)
class ValidatedTx:
    """``ValidatedTx era``: a tx validated against some chain state (Mempool.hs:80-90).

    ``st_ann_tx`` is the era's ``StAnnTx TopTx`` (for Conway the tx plus the
    state-derived annotation built by ``mkAlonzoStAnnTx``); ``protocol_version``
    and ``slot_no`` record where validation happened, so
    :func:`reapply_validated_tx` can force a full re-validation after a major
    protocol-version change.
    """

    st_ann_tx: Any
    protocol_version: ProtVer
    slot_no: int


@dataclass(frozen=True, slots=True)
class Validated:
    """``newtype Validated tx`` (deprecated in Haskell; Mempool.hs:111-115)."""

    tx: Any


def mk_mempool_env(nes: Any, slot: int) -> LedgerEnv:
    """``mkMempoolEnv``: ``LedgerEnv slot Nothing minBound curPParams chainAccountState`` (Mempool.hs:363-376)."""
    raise NotImplementedError(f"mk_mempool_env {_STUB}")


def mk_mempool_state(nes: Any) -> Any:
    """``mkMempoolState``: ``esLState (nesEs nes)`` (Mempool.hs:384-385)."""
    raise NotImplementedError(f"mk_mempool_state {_STUB}")


def internal_apply_tx_with_validation(
    policy: ValidationPolicy, globals_: Globals, env: LedgerEnv, state: Any, tx: Any
) -> tuple[Any, ValidatedTx] | ApplyTxError:
    """``internalApplyTxWithValidation`` for Conway: ``defaultApplyTxWithValidation @"MEMPOOL"``.

    Haskell: Mempool.hs:267-293 (``defaultApplyTxWithValidation``), Conway.hs:55.
    """
    raise NotImplementedError(f"internal_apply_tx_with_validation {_STUB}")


def internal_reapply_validated_tx(
    globals_: Globals, env: LedgerEnv, state: Any, vtx: ValidatedTx
) -> Any | ApplyTxError:
    """``internalReapplyValidatedTx``: MEMPOOL under ``ValidateSuchThat (notElem lblStatic)``.

    Haskell: Mempool.hs:298-322 (``defaultReapplyValidatedTx``), Conway.hs:57.
    """
    raise NotImplementedError(f"internal_reapply_validated_tx {_STUB}")


def apply_tx_with_full_validation(
    globals_: Globals, env: LedgerEnv, state: Any, tx: Any
) -> tuple[Any, ValidatedTx] | ApplyTxError:
    """``applyTxWithFullValidation`` = ``internalApplyTxWithValidation ValidateAll`` (Mempool.hs:406-413).

    This is the entry point consensus's ``applyShelleyBasedTx`` calls.
    """
    raise NotImplementedError(f"apply_tx_with_full_validation {_STUB}")


def reapply_validated_tx(
    globals_: Globals, env: LedgerEnv, state: Any, vtx: ValidatedTx
) -> Any | ApplyTxError:
    """``reapplyValidatedTx``: reapply, or fully re-validate if the major PV changed (Mempool.hs:420-439)."""
    raise NotImplementedError(f"reapply_validated_tx {_STUB}")


def apply_tx(
    globals_: Globals, env: LedgerEnv, state: Any, tx: Any
) -> tuple[Any, Validated] | ApplyTxError:
    """``applyTx`` (deprecated in Haskell; Mempool.hs:447-456)."""
    raise NotImplementedError(f"apply_tx {_STUB}")


def reapply_tx(
    globals_: Globals, env: LedgerEnv, state: Any, vtx: Validated
) -> Any | ApplyTxError:
    """``reapplyTx`` (deprecated in Haskell; Mempool.hs:465-474)."""
    raise NotImplementedError(f"reapply_tx {_STUB}")
