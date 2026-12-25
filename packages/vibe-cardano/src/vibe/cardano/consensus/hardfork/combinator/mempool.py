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

Contract module (rework plan §2.2, S3b row). Implementation: plan module
3.13a (m7.3.13a-hfc-wrong-era): ``matchTx`` and ``WrongEra``. Decoding a
transaction of one Shelley-based era in another needs the per-era ``GenTx``
codecs of plan module 1.13 (m7.1.13 gentx-codecs); until then that case raises
``NotImplementedError``, never a ``WrongEra`` verdict. The matched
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
    era_name,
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


def _redecode_in_era(ledger_era: int, tx: GenTx) -> GenTx | None:
    """``de`` of ``matchTx``: decode a transaction of another era as the ledger era's.

    ``deserialiseFromBytes fromCBOR ser`` where ``ser`` is ``toCBOR`` of the
    transaction in its own era; ``None`` (``Comp Nothing``) if that fails or
    leaves bytes over, else the ledger era's ``GenTx``.

    Byron and a Shelley-based era never decode each other's transactions: a
    Byron ``GenTx`` is a ``MempoolPayload`` (``enforceSize "MempoolPayload" 2``
    then a ``Word8`` tag; ByronHFC.hs:239-242, Byron/Ledger/Mempool.hs:330-347,
    cardano-ledger Cardano/Chain/MempoolPayload.hs:63-93), a Shelley-based one
    is ``wrapCBORinCBOR`` (CBOR tag 24; Shelley/Ledger/Mempool.hs:280-290), and
    each decoder rejects the other's first token. Between two Shelley-based
    eras the inner transaction bytes are decoded again by the ledger era's
    ``decCBOR`` at its ``eraProtVerLow``: that needs the per-era ``GenTx``
    codecs of plan module 1.13, so it raises ``NotImplementedError`` until then.

    Haskell: ``matchTx`` and its ``de`` (HardFork/Combinator/InjectTxs.hs:215-247).
    """
    if (tx.era_index == CardanoEra.BYRON) != (ledger_era == CardanoEra.BYRON):
        return None
    raise NotImplementedError(
        f"matchTx: decoding a {era_name(tx.era_index)} transaction as a "
        f"{era_name(ledger_era)} one needs the GenTx codecs of m7.1.13-gentx-codecs"
    )


def _match_tx(tx: GenTx, per_era: HardForkState[Any]) -> GenTx | MismatchEraInfo:
    """``matchTx``: the transaction in the ledger's era, or the ``WrongEra`` mismatch.

    Same era: the transaction itself. Another era: :func:`_redecode_in_era`,
    and only if that gives nothing the mismatch (the tx's era first, the
    ledger's second, each its ``singleEraInfo``).

    Haskell: ``matchTx`` (HardFork/Combinator/InjectTxs.hs:215-247).
    """
    mismatch = match_era(tx.era_index, per_era)
    if mismatch is None:
        return tx
    redecoded = _redecode_in_era(mismatch.ledger_era_index, tx)
    return mismatch if redecoded is None else redecoded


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
    per_era = st.per_era
    matched = _match_tx(tx, per_era)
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
