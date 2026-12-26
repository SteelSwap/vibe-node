"""Hard fork ``matchTx`` and ``rematchValidatedTxs``: a transaction of another era, decoded again.

Haskell module: ``Ouroboros.Consensus.HardFork.Combinator.InjectTxs``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/HardFork/Combinator/InjectTxs.hs at 88ae3dbc, ``IT`` below).
This module ports ``TxsToApply`` (IT:42-49), ``rematchValidatedTxs``
(IT:75-213) and ``matchTx`` (IT:215-247).

``matchTx`` runs before any era code in the HFC ``applyTx`` (``applyHelper``,
Mempool.hs:490-557) and ``txMeasurePhase1``/``txMeasurePhase2``
(Mempool.hs:357-435)::

    case matchTelescope tx tele of
      Right m -> Right ...                -- same era: the tx as is
      Left mm -> case sequence (hcmap de tele) of
        Nothing -> Left (MismatchEraInfo ...)   -- tx era first, ledger era second
        Just n  -> Right n                      -- decoded in the ledger era
     where
      ser = toLazyByteString (toCBOR tx)        -- the tx's own era
      de (Current s st) = case deserialiseFromBytes fromCBOR ser of
        Left _ -> Nothing
        Right (rest, v) | BS.null rest -> Just v
                        | otherwise    -> Nothing

``rematchValidatedTxs`` is the same re-decode for already validated
transactions: the HFC ``reapplyTxs`` (Mempool.hs:132-222) and
``hardForkForgeBlock``'s ``injectValidatedTxs`` (Forging.hs:341-366) call it.
A transaction of the ledger's era keeps its validation (``ReapplyTxs``); one
of any other era is serialised with its own era's ``toCBOR`` after
``txForgetValidated`` and decoded as a plain ``GenTx`` of the ledger's era
(``ApplyTxs``: it lost its evidence and must be applied in full), or, if that
fails, is rejected with its ``MismatchEraInfo``. Nothing is re-wrapped as
validated: the validated wrapper of an upgraded transaction is the one the
ledger era's ``applyTx`` builds when the HFC ``reapplyTxs`` applies it.

The per-era ``toCBOR``/``fromCBOR`` of ``GenTx`` are the codecs of
:mod:`vibe.cardano.serialization.gentx` (every Shelley-based era and
Dijkstra), reached through :func:`~vibe.cardano.serialization.gentx.rematch_gentx`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import era_name
from vibe.cardano.consensus.hardfork.combinator.state import HardForkState, match_era
from vibe.cardano.consensus.ledger.query import MismatchEraInfo
from vibe.cardano.serialization.gentx import GenTx, crosses_byron_boundary, rematch_gentx

__all__ = [
    "BATCH_SPANS_ERAS",
    "ApplyTxs",
    "ReapplyTxs",
    "RematchedTxs",
    "match_tx",
    "rematch_validated_txs",
]

BATCH_SPANS_ERAS = "rematchValidatedTxs: the batch spans more than one era; this is a bug"
"""``toTxsToApply``'s ``error`` for a batch that mixes kept and upgraded transactions (IT:192-193)."""

_EXPECTED_MISMATCH = (
    "rematchValidatedTxs: expected an era mismatch, but the transaction and "
    "ledger eras agreed; this is a bug"
)
"""``reject``'s ``error`` (IT:108-111)."""


def _redecode_in_era(ledger_era: int, tx: GenTx) -> GenTx | None:
    """``de`` of ``matchTx``: ``tx`` decoded as a ``GenTx`` of ``ledger_era``, or ``None``.

    ``ser`` is ``toCBOR`` of ``tx`` in its own era (IT:239); ``de`` is
    ``deserialiseFromBytes fromCBOR ser`` in the ledger era (IT:243-247):
    ``Left _`` is ``None``, ``Right (rest, v)`` is ``v`` only if ``rest`` is
    empty. Both are :func:`~vibe.cardano.serialization.gentx.rematch_gentx`,
    which also answers ``None`` without a codec across the Byron/Shelley
    boundary (its docstring gives the Haskell first-token reasons). Only a
    :class:`~vibe.cardano.binary.decoding.DecoderError` is a ``Left`` there;
    anything else is a bug and propagates. A decode that yields a ``GenTx``
    of another era than ``ledger_era`` is a codec bug (``RuntimeError``),
    never a verdict.
    """
    value = rematch_gentx(tx, ledger_era)
    if value is not None and value.era_index != ledger_era:
        raise RuntimeError(
            f"GenTx codec bug: the {era_name(ledger_era)} fromCBOR returned a "
            f"{era_name(value.era_index)} transaction"
        )
    return value


def match_tx(tx: GenTx, per_era: HardForkState[Any]) -> GenTx | MismatchEraInfo:
    """``matchTx``: the transaction in the ledger's era, or the ``WrongEra`` mismatch.

    Same era (``Right m`` of ``matchTelescope``, IT:223): ``tx`` itself, no
    codec runs. Another era: :func:`_redecode_in_era` in the telescope's
    current era; only if that gives nothing the mismatch, the tx's era first
    and the ledger's second, each its ``singleEraInfo`` (IT:224-234).

    Haskell: ``matchTx`` (IT:215-247).
    """
    mismatch = match_era(tx.era_index, per_era)
    if mismatch is None:
        return tx
    redecoded = _redecode_in_era(mismatch.ledger_era_index, tx)
    return mismatch if redecoded is None else redecoded


# ---------------------------------------------------------------------------
# rematchValidatedTxs (IT:38-213)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ReapplyTxs:
    """``ReapplyTxs [(WrapValidatedGenTx blk, a, b)]`` (IT:45).

    The transactions are already in the ledger's era and keep their
    validation: ``txs[i]`` is ``(the hard fork validated tx, a, b)``; its
    ``validated`` is the era's ``Validated (GenTx blk)``.
    """

    txs: tuple[tuple[Any, Any, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class ApplyTxs:
    """``ApplyTxs [(GenTx blk, a, b)]`` (IT:49): upgraded from another era, applied in full."""

    txs: tuple[tuple[GenTx, Any, Any], ...]


type TxsToApply = ReapplyTxs | ApplyTxs
"""``data TxsToApply a b blk`` (IT:42-49), at the ledger's era."""


@dataclass(frozen=True, slots=True)
class RematchedTxs:
    """The result of :func:`rematch_validated_txs`.

    ``rejected`` is the first component of Haskell's pair: each untranslatable
    transaction with its ``MismatchEraInfo``, in input order (IT:84, 160).
    ``survivors`` are the ``Acc``'s tagged survivors (IT:195-198): ``(True,
    validated, a, b)`` for a transaction kept as is (``Left v``), ``(False,
    gentx, a, b)`` for one upgraded (``Right t``). Haskell's second component
    is the telescope whose tip carries ``toTxsToApply survivors``; Haskell
    forces it lazily, so :meth:`txs_to_apply` folds only when a caller asks
    (``injectValidatedTxs`` looks at the rejections first and never forces
    it when there are any, Forging.hs:354-366).
    """

    rejected: tuple[tuple[Any, MismatchEraInfo], ...]
    survivors: tuple[tuple[bool, Any, Any, Any], ...]

    def txs_to_apply(self) -> TxsToApply:
        """``toTxsToApply`` (IT:185-193): one ``TxsToApply`` for the ledger's era.

        All kept is ``ReapplyTxs`` (the empty batch too), all upgraded is
        ``ApplyTxs``, order kept. A mix is Haskell's ``error``
        (:data:`BATCH_SPANS_ERAS`, a ``RuntimeError``).
        """
        kept = [s for s in self.survivors if s[0]]
        if len(kept) == len(self.survivors):
            return ReapplyTxs(tuple((v, a, b) for _, v, a, b in self.survivors))
        if not kept:
            return ApplyTxs(tuple((t, a, b) for _, t, a, b in self.survivors))
        raise RuntimeError(BATCH_SPANS_ERAS)


def rematch_validated_txs(
    per_era: HardForkState[Any],
    vtxs: Sequence[tuple[Any, Any, Any]],
    tx_forget_validated: Callable[[Any], GenTx],
) -> RematchedTxs:
    """``rematchValidatedTxs getHardForkValidatedGenTx``: validated txs re-matched to the ledger's era.

    ``vtxs`` are ``(hard fork validated tx, a, b)``; each validated tx has an
    ``era_index`` (its ``NS`` position, ``getOneEraValidatedGenTx``). Haskell
    walks the telescope (IT:113-181); for the one ledger era at its tip that
    comes to, per transaction, in input order:

    * the ledger's era (``Right (Z v)`` at the tip, IT:170-171): kept, with
      its validation;
    * an earlier era (serialised at its own position while passing it,
      IT:126-142, and decoded at the tip, IT:163-168) or a later one
      (``Right (S tx)``, serialised and decoded at the tip, IT:173-181):
      ``toCBOR . txForgetValidated`` in its own era, then ``fromCBOR`` of the
      ledger's era, all bytes consumed (:func:`_redecode_in_era`, the same
      ``de`` as :func:`match_tx`): upgraded to that plain ``GenTx``, or else
      rejected with ``reject txEraNS`` (IT:105-111), the tx's era first and
      the ledger's second.

    ``tx_forget_validated`` is the HFC ``txForgetValidated`` (it dispatches to
    the transaction's own era, Mempool.hs:224-229); it runs only for a
    transaction of another era than the ledger's, as in Haskell, where
    ``Right (Z t)`` at the tip is never forgotten.

    Haskell: ``rematchValidatedTxs`` (IT:75-213; empty batch IT:87-88).
    """
    ledger_era = len(per_era.past)
    rejected: list[tuple[Any, MismatchEraInfo]] = []
    survivors: list[tuple[bool, Any, Any, Any]] = []
    for vtx, a, b in vtxs:
        if vtx.era_index == ledger_era:
            survivors.append((True, vtx, a, b))
            continue
        upgraded = (
            None  # ``de`` always fails across Byron; nothing is forgotten (gentx docstring)
            if crosses_byron_boundary(vtx.era_index, ledger_era)
            else _redecode_in_era(ledger_era, tx_forget_validated(vtx))
        )
        if upgraded is not None:
            survivors.append((False, upgraded, a, b))
            continue
        mismatch = match_era(vtx.era_index, per_era)
        if mismatch is None:
            raise RuntimeError(_EXPECTED_MISMATCH)
        rejected.append((vtx, mismatch))
    return RematchedTxs(tuple(rejected), tuple(survivors))
