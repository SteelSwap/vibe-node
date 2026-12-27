"""Hard fork dispatch of the mempool: apply a transaction in its own era, ``WrongEra``.

Haskell: ``Ouroboros.Consensus.HardFork.Combinator.Mempool``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/HardFork/Combinator/Mempool.hs): ``HardForkApplyTxErr``
(:56-61), ``hardForkApplyTxErrToEither`` (:65-69), the ``LedgerSupportsMempool
(HardForkBlock xs)`` instance (:120-305; ``applyTx = applyHelper`` :127,
``reapplyTxs`` from :132) and ``applyHelper`` (:477-557), which matches the
transaction against the ticked ledger with ``matchTx``
(HardFork/Combinator/InjectTxs.hs:215-247): a transaction of the ledger's era
is applied as is; one of another era is serialised and decoded again with the
ledger era's ``GenTx`` decoder, and only if that fails is it
``HardForkApplyTxErrWrongEra``.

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

The HFC ``TxLimits`` instance's ``txMeasurePhase1``/``txMeasurePhase2``
(Mempool.hs:357-435) start with the same ``matchTx``: a wrong-era tx is
rejected there, before any era code, and a re-decoded tx is measured by the
ledger era's rules; the era's measure is injected into the Cardano HFC
measure (``hardForkInjTxMeasurePhase1/2``,
:func:`~vibe.cardano.consensus.hardfork.cardano.can_hard_fork.hard_fork_inj_tx_measure_phase1`).
``txWireSize`` is not matched (Mempool.hs:314-326).

Contract module (rework plan §2.2, S3b row). Implementation: plan module
3.13a (m7.3.13a-hfc-wrong-era): ``WrongEra``; plan module 8.9 part a
(m7.8.9a-matchtx-redecode): ``matchTx`` is
:func:`vibe.cardano.consensus.hardfork.combinator.inject_txs.match_tx`, which
decodes a transaction of one Shelley-based era in another through the
``GenTxEraCodec`` registry there (the real codecs are plan module 1.13's,
m7.1.13-gentx-codecs; with none registered it raises ``NotImplementedError``
naming that module, never a verdict), and the two tx measures. The matched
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
)
from vibe.cardano.consensus.hardfork.history.epoch_info import EpochInfo
from vibe.cardano.consensus.ledger.query import MismatchEraInfo
from vibe.cardano.consensus.ledger.supports_mempool import (
    ApplyTxErrException,
    WhetherToIntervene,
)
from vibe.cardano.serialization.gentx import GenTx

__haskell_api__ = "Ouroboros.Consensus.HardFork.Combinator.Mempool"

# --- Consumed contract types -------------------------------------------------
# ``Validated (GenTx (HardForkBlock xs))`` is ``HardForkValidatedGenTx
# (OneEraValidatedGenTx xs)`` (HardFork/Combinator/Mempool.hs); vibe has no
# type for it until plan module 8.9 (m7.8.9-ledger-supports-mempool) defines
# the per-era validated transaction, so it is ``Any`` here.
type ValidatedGenTx = Any

# ``HardForkTxMeasurePhase1 (CardanoEras c) = AlonzoMeasure`` and
# ``HardForkTxMeasurePhase2 (CardanoEras c) = RefScriptSize`` (ouroboros-consensus-cardano
# Cardano/CanHardFork.hs:135-136): ``vibe.cardano.consensus.shelley.mempool``'s
# ``AlonzoMeasure``/``RefScriptSize``, which a contract module cannot import, so ``Any``.
type HardForkTxMeasurePhase1 = Any
type HardForkTxMeasurePhase2 = Any

__all__ = [
    "HardForkApplyTxErr",
    "HardForkApplyTxErrFromEra",
    "HardForkApplyTxErrWrongEra",
    "apply_tx",
    "hard_fork_apply_tx_err_to_either",
    "tx_measure_phase1",
    "tx_measure_phase2",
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

    ``matchTx``: a transaction of another era than the ticked ledger's is
    first decoded again as a transaction of the ledger's era; only if that
    fails is it :class:`HardForkApplyTxErrWrongEra`, with the tx's era first
    and the ledger's second, before any era code runs. Otherwise the ledger
    era's own ``applyTx`` runs with its config completed by
    ``epochInfoPrecomputedTransitionInfo``; its ``ApplyTxErr`` becomes
    :class:`HardForkApplyTxErrFromEra` (``injectApplyTxErr``). The bundled
    ``TransitionInfo`` is kept unchanged, as Haskell's comment justifies
    (Mempool.hs:497-513).

    Haskell: ``applyTx = applyHelper`` (Mempool.hs:127, 477-557).
    """
    from vibe.cardano.consensus.hardfork.combinator.inject_txs import match_tx

    per_era = st.per_era
    matched = match_tx(tx, per_era)
    if isinstance(matched, MismatchEraInfo):
        raise HardForkApplyTxErrWrongEra(matched)
    tx = matched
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


def _era_tx_measure_phase1(
    era: CardanoEra, partial_cfg: Any, ei: EpochInfo, st: Any, tx: GenTx
) -> Any:
    """The matched era's ``txMeasurePhase1 (completeLedgerConfig'' ei pcfg) st tx`` (Mempool.hs:382-395).

    The era signals its ``ApplyTxErr`` with
    :class:`~vibe.cardano.consensus.ledger.supports_mempool.ApplyTxErrException`.
    Its measure is the era's ``TxMeasurePhase1``: ``IgnoringOverflow ByteSize32``
    (``txInBlockSize``) for Byron, Shelley, Allegra and Mary, ``AlonzoMeasure``
    (``txMeasureAlonzo``) from Alonzo on (ouroboros-consensus-cardano
    Shelley/Ledger/Mempool.hs:546-551, 561-566, 576-581, 716-720, 873-877,
    891-895, 909-913). Shelley-based eras: plan module 8.9. Byron: DEFER-LOW.
    """
    if era == CardanoEra.BYRON:
        raise ByronBlockNotSupported("transaction (Byron txMeasurePhase1)")
    raise NotImplementedError(
        "txMeasurePhase1 of the Shelley-based era (txInBlockSize/txMeasureAlonzo) lands in "
        "m7.8.9-ledger-supports-mempool"
    )


def _era_tx_measure_phase2(
    era: CardanoEra, partial_cfg: Any, ei: EpochInfo, st: Any, tx: GenTx
) -> Any:
    """The matched era's ``txMeasurePhase2 (completeLedgerConfig'' ei pcfg) st tx`` (Mempool.hs:422-435).

    The era's ``TxMeasurePhase2``: ``TrivialTxMeasurePhase2`` up to Babbage,
    ``RefScriptSize`` (``txMeasureRefScripts``) for Conway and Dijkstra
    (Shelley/Ledger/Mempool.hs:546-551, 716-720, 873-877, 891-895, 909-913).
    Shelley-based eras: plan module 8.9. Byron: DEFER-LOW.
    """
    if era == CardanoEra.BYRON:
        raise ByronBlockNotSupported("transaction (Byron txMeasurePhase2)")
    raise NotImplementedError(
        "txMeasurePhase2 of the Shelley-based era (txMeasureRefScripts) lands in "
        "m7.8.9-ledger-supports-mempool"
    )


def _tx_measure(
    phase: int, cfg: HardForkLedgerConfig, st: TickedHardForkLedgerState, tx: GenTx
) -> Any:
    """The shared body of the HFC ``txMeasurePhase1``/``txMeasurePhase2`` (Mempool.hs:357-435)."""
    from vibe.cardano.consensus.hardfork.cardano.can_hard_fork import (
        hard_fork_inj_tx_measure_phase1,
        hard_fork_inj_tx_measure_phase2,
    )
    from vibe.cardano.consensus.hardfork.combinator.inject_txs import match_tx

    per_era = st.per_era
    matched = match_tx(tx, per_era)
    if isinstance(matched, MismatchEraInfo):
        raise HardForkApplyTxErrWrongEra(matched)
    era = era_of_index(matched.era_index)
    ei = epoch_info_precomputed_transition_info(cfg.shape, st.transition, per_era)
    hook = _era_tx_measure_phase1 if phase == 1 else _era_tx_measure_phase2
    try:
        m = hook(era, cfg.per_era[era], ei, per_era.current.current_state, matched)
    except ApplyTxErrException as e:
        raise HardForkApplyTxErrFromEra(era, e.err) from e
    inject = hard_fork_inj_tx_measure_phase1 if phase == 1 else hard_fork_inj_tx_measure_phase2
    return inject(int(era), m)


def tx_measure_phase1(
    cfg: HardForkLedgerConfig, st: TickedHardForkLedgerState, tx: GenTx
) -> HardForkTxMeasurePhase1:
    """``txMeasurePhase1`` of the hard fork block: ``tx`` measured by its matched era.

    ``matchTx`` first: a tx that does not match the ticked ledger's era (and
    does not decode again as one of it) is :class:`HardForkApplyTxErrWrongEra`,
    raised before any era code ("safe b/c the tx will be found invalid",
    Mempool.hs:361-362). Otherwise the matched era's ``txMeasurePhase1`` runs
    with its config completed by ``epochInfoPrecomputedTransitionInfo``; its
    ``ApplyTxErr`` becomes :class:`HardForkApplyTxErrFromEra`, its measure is
    ``hardForkInjTxMeasurePhase1 . injectNS idx`` (an ``AlonzoMeasure``).
    ``st`` has no table values (``EmptyMK``).

    Like :func:`apply_tx`, this raises the ``HardForkApplyTxErr`` itself; the
    Cardano ``TxLimits`` instance of plan module 8.9 wraps it in
    ``ApplyTxErrException`` for the generic mempool.

    Haskell: ``txMeasurePhase1`` of ``instance TxLimits (HardForkBlock xs)``
    (Mempool.hs:357-395).
    """
    return _tx_measure(1, cfg, st, tx)


def tx_measure_phase2(
    cfg: HardForkLedgerConfig, st: TickedHardForkLedgerState, tx: GenTx
) -> HardForkTxMeasurePhase2:
    """``txMeasurePhase2`` of the hard fork block (``st`` has ``ValuesMK``).

    The same shape as :func:`tx_measure_phase1`: ``matchTx``, ``WrongEra``
    before any era code (Mempool.hs:401-402), the matched era's
    ``txMeasurePhase2``, ``HardForkApplyTxErrFromEra`` for its error, and
    ``hardForkInjTxMeasurePhase2 . injectNS idx`` (a ``RefScriptSize``).

    Haskell: ``txMeasurePhase2`` of ``instance TxLimits (HardForkBlock xs)``
    (Mempool.hs:397-435).
    """
    return _tx_measure(2, cfg, st, tx)
