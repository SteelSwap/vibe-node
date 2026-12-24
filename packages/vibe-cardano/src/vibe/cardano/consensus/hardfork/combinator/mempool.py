"""Hard fork dispatch of the mempool: apply a transaction in its own era, ``WrongEra``.

Haskell: ``Ouroboros.Consensus.HardFork.Combinator.Mempool``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/HardFork/Combinator/Mempool.hs): ``HardForkApplyTxErr``
(:56-61), ``hardForkApplyTxErrToEither`` (:65-69), the ``LedgerSupportsMempool
(HardForkBlock xs)`` instance (:120-305; ``applyTx = applyHelper`` :127,
``reapplyTxs`` from :132) and ``applyHelper`` (:477-557), which matches the
transaction's era against the ticked ledger's and raises
``HardForkApplyTxErrWrongEra`` on a mismatch.

On the wire (LocalTxSubmission ``MsgRejectTx``) a wrong-era rejection is
``encodeNodeToClient (HardForkApplyTxErr xs) = dispatchEncoderErr .
hardForkApplyTxErrToEither`` (Serialisation/SerialiseNodeToClient.hs:385-388):
the ``Left`` of :func:`hard_fork_apply_tx_err_to_either` through
``encodeEitherMismatch``
(:func:`~vibe.cardano.consensus.hardfork.combinator.state.encode_either_mismatch`),
which gives the ``ApplyTxErr_WrongEra*`` goldens byte for byte (plan module
3.13a). The whole N2C ``ApplyTxErr`` codec, with each era's own
``ApplyTxErr`` encoder for the ``FromEra`` side, is plan module 8.10's.

The mempool-facing ``LedgerSupportsMempool`` Protocol itself is the S8b
contract (``vibe.cardano.consensus.ledger.supports_mempool``); this module is
the hard fork instance's era dispatch.

Contract module (rework plan §2.2, S3b row). Implementation: plan module
3.13a (m7.3.13a-hfc-wrong-era): the era match and ``WrongEra``. The matched
era's ``applyTx`` is the era's own instance: Shelley-based
``applyShelleyBasedTx`` is plan module 8.9's (until then it raises
``NotImplementedError``), Byron's is DEFER-LOW. ``reapplyTx`` of the hard fork
instance is ``error "This method is unreachable"`` (Mempool.hs:129-130), so it
is not ported; its ``reapplyTxs`` (Mempool.hs:132-225) is plan module 8.9's,
with the mempool. The tx path goes live only through plan module 8.9 at
checkpoint C2 (§4.4).
"""

from __future__ import annotations

from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import (
    ByronBlockNotSupported,
    CardanoEra,
    era_of_index,
)
from vibe.cardano.consensus.hardfork.combinator.ledger import TickedHardForkLedgerState
from vibe.cardano.consensus.hardfork.combinator.state import (
    Current,
    HardForkLedgerConfig,
    HardForkState,
    epoch_info_precomputed_transition_info,
    match_era,
)
from vibe.cardano.consensus.hardfork.history.epoch_info import EpochInfo
from vibe.cardano.consensus.ledger.query import MismatchEraInfo
from vibe.cardano.consensus.ledger.supports_mempool import ApplyTxErrException
from vibe.cardano.serialization.gentx import GenTx

__haskell_api__ = "Ouroboros.Consensus.HardFork.Combinator.Mempool"

# --- Consumed contract types -------------------------------------------------
# Defined once by their owners (plan §2.2); typing.Any until those merge.
type ValidatedGenTx = Any  # Validated (GenTx blk) (m7.8.0b supports_mempool)
type WhetherToIntervene = Any  # vibe.cardano.consensus.ledger.supports_mempool (m7.8.0b)

__all__ = [
    "HardForkApplyTxErr",
    "HardForkApplyTxErrFromEra",
    "HardForkApplyTxErrWrongEra",
    "apply_tx",
    "hard_fork_apply_tx_err_to_either",
]


class HardForkApplyTxErr(Exception):
    """``ApplyTxErr`` of the hard fork block.

    Haskell: ``data HardForkApplyTxErr xs = HardForkApplyTxErrFromEra
    !(OneEraApplyTxErr xs) | HardForkApplyTxErrWrongEra !(MismatchEraInfo xs)``
    (Mempool.hs:56-61).
    """


class HardForkApplyTxErrFromEra(HardForkApplyTxErr):
    """The era's ledger rejected the transaction; ``error`` is that era's ``ApplyTxError``.

    Haskell: ``HardForkApplyTxErrFromEra !(OneEraApplyTxErr xs)`` (Mempool.hs:57-58).
    """

    def __init__(self, era: CardanoEra, error: object) -> None:
        super().__init__(f"HardForkApplyTxErrFromEra {era.name}: {error!r}")
        self.era = era
        self.error = error


class HardForkApplyTxErrWrongEra(HardForkApplyTxErr):
    """The transaction is from a different era than the ledger.

    Haskell: ``HardForkApplyTxErrWrongEra !(MismatchEraInfo xs)`` (Mempool.hs:59-60).
    """

    def __init__(self, mismatch: MismatchEraInfo) -> None:
        super().__init__(f"HardForkApplyTxErrWrongEra {mismatch!r}")
        self.mismatch = mismatch


def hard_fork_apply_tx_err_to_either(
    err: HardForkApplyTxErr,
) -> tuple[MismatchEraInfo | None, tuple[CardanoEra, object] | None]:
    """``hardForkApplyTxErrToEither``: ``(mismatch, None)`` or ``(None, (era, error))``.

    Haskell: ``hardForkApplyTxErrToEither`` (Mempool.hs:65-69).
    """
    if isinstance(err, HardForkApplyTxErrWrongEra):
        return err.mismatch, None
    if isinstance(err, HardForkApplyTxErrFromEra):
        return None, (err.era, err.error)
    raise TypeError(f"not a HardForkApplyTxErr constructor: {err!r}")


def _era_apply_tx(
    era: CardanoEra,
    partial_cfg: Any,
    ei: EpochInfo,
    wti: WhetherToIntervene,
    slot: int,
    tx: GenTx,
    st: Any,
) -> tuple[Any, ValidatedGenTx]:
    """The matched era's ``applyTx lcfg wti slot tx' st`` (Mempool.hs:545-553).

    ``lcfg`` is ``completeLedgerConfig'' ei`` of the era's partial config. The
    era signals its ``ApplyTxErr`` with
    :class:`~vibe.cardano.consensus.ledger.supports_mempool.ApplyTxErrException`.
    Shelley-based eras: ``applyShelleyBasedTx`` (ouroboros-consensus-cardano
    Shelley/Ledger/Mempool.hs), plan module 8.9. Byron: DEFER-LOW.
    """
    if era == CardanoEra.BYRON:
        raise ByronBlockNotSupported("transaction (Byron applyTx)")
    raise NotImplementedError(
        "applyTx of the Shelley-based era (applyShelleyBasedTx) lands in "
        "m7.8.9-ledger-supports-mempool"
    )


def apply_tx(
    cfg: HardForkLedgerConfig,
    wti: WhetherToIntervene,
    slot: int,
    tx: GenTx,
    st: TickedHardForkLedgerState,
) -> tuple[TickedHardForkLedgerState, ValidatedGenTx]:
    """``applyTx`` for the hard fork block: apply ``tx`` with its era's ledger rules.

    ``matchTx``: when ``tx.era_index`` is not the ticked ledger's current era,
    raises :class:`HardForkApplyTxErrWrongEra` with the tx's era first and the
    ledger's second, before any era code runs. Otherwise the era's own
    ``applyTx`` runs with its config completed by
    ``epochInfoPrecomputedTransitionInfo``; its ``ApplyTxErr`` becomes
    :class:`HardForkApplyTxErrFromEra` (``injectApplyTxErr``). The bundled
    ``TransitionInfo`` is kept unchanged, as Haskell's comment justifies
    (Mempool.hs:497-513).

    Haskell: ``applyTx = applyHelper`` (Mempool.hs:127, 477-557).
    """
    per_era = st.per_era
    mismatch = match_era(tx.era_index, per_era)
    if mismatch is not None:
        raise HardForkApplyTxErrWrongEra(mismatch)
    era = era_of_index(tx.era_index)
    ei = epoch_info_precomputed_transition_info(cfg.shape, st.transition, per_era)
    try:
        st_era, vtx = _era_apply_tx(
            era, cfg.per_era[era], ei, wti, slot, tx, per_era.current.current_state
        )
    except ApplyTxErrException as e:
        raise HardForkApplyTxErrFromEra(era, e.err) from e
    new_per_era = HardForkState(per_era.past, Current(per_era.current.current_start, st_era))
    return TickedHardForkLedgerState(st.transition, new_per_era), vtx
