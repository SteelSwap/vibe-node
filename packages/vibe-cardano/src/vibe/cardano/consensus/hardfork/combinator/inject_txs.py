"""Hard fork ``matchTx``: a transaction of another era, decoded again in the ledger's era.

Haskell module: ``Ouroboros.Consensus.HardFork.Combinator.InjectTxs``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/HardFork/Combinator/InjectTxs.hs at 88ae3dbc). This module
ports ``matchTx`` (:215-247), which the HFC ``applyTx`` (``applyHelper``,
Mempool.hs:490-557) and ``txMeasurePhase1``/``txMeasurePhase2``
(Mempool.hs:357-435) call before any era code runs. ``rematchValidatedTxs``
(:75-193), the revalidation path when the ledger changes era under the
mempool, is plan module 8.9's part b.

``matchTx`` in Haskell::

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

The per-era ``toCBOR``/``fromCBOR`` of ``GenTx`` are reached through the
:class:`GenTxEraCodec` registry below. It is empty on ``main``: the real
codecs are plan module 1.13's (m7.1.13-gentx-codecs), and until they are
registered a cross-era match between two Shelley-based eras raises
``NotImplementedError`` naming that module, never a ``WrongEra`` verdict.
Tests install fakes with :func:`with_gentx_era_codecs`.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Protocol

from vibe.cardano.binary.decoding import DecoderError
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, era_name
from vibe.cardano.consensus.hardfork.combinator.state import HardForkState, match_era
from vibe.cardano.consensus.ledger.query import MismatchEraInfo
from vibe.cardano.serialization.gentx import GenTx

__all__ = [
    "GenTxEraCodec",
    "gentx_era_codec",
    "match_tx",
    "with_gentx_era_codecs",
]


class GenTxEraCodec(Protocol):
    """The ``ToCBOR``/``FromCBOR`` of one era's ``GenTx``, as ``matchTx`` uses them.

    Shelley-based eras (ouroboros-consensus-cardano
    ``src/shelley/Ouroboros/Consensus/Shelley/Ledger/Mempool.hs:280-290``)::

        toCBOR (ShelleyTx _txid tx) = wrapCBORinCBOR toCBOR tx
        fromCBOR = mkShelleyTx <$> unwrapCBORinCBOR (eraDecoder @era (... decCBOR))

    **``to_cbor`` is the era's ``toCBOR``, not the bytes the tx arrived in.**
    The ledger ``Tx``'s ``ToCBOR`` is ``toEraCBOR`` of its ``EncCBOR``, which
    rebuilds the outer list from the memoised components (body, witnesses and
    auxiliary data keep their original bytes):

    * Shelley, Allegra, Mary: ``[body, wits, aux / null]`` (cardano-ledger
      ``eras/shelley/impl/src/Cardano/Ledger/Shelley/Tx.hs:294-309``);
    * Alonzo, Babbage, Conway: ``toCBORForMempoolSubmission``, a definite
      4-element ``[body, wits, isValid, aux / null]``
      (``eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs:540-575``; Conway
      derives it, ``eras/conway/impl/src/Cardano/Ledger/Conway/Tx.hs:64-66``),
      even when the wire form left ``isValid`` out (the decoder takes 3 or 4
      elements, ``Alonzo/Tx.hs:587-604``) or used an indefinite-length list;
    * Dijkstra: ``[body, wits, aux / null]``, ``isValid`` always omitted
      (``OmitC``, ``eras/dijkstra/impl/src/Cardano/Ledger/Dijkstra/Tx.hs:500-520``);
      its decoder accepts an explicit ``true`` only (:152-169).

    ``deserialise_from_bytes`` decodes at this era's ``eraProtVerLow`` and the
    inner tag-24 payload must be consumed whole (``unwrapCBORinCBOR``,
    ``decodeFullAnnotator``). Byron's ``GenTx`` is DEFER-LOW.
    """

    def to_cbor(self, tx: GenTx) -> bytes:
        """``toCBOR (GenTx blk)`` of this era: the tag-24 envelope included, no ``NS``.

        ``tx.era_index`` is this era.
        """
        ...

    def deserialise_from_bytes(self, data: bytes) -> tuple[bytes, GenTx]:
        """``deserialiseFromBytes fromCBOR data`` of this era: ``(rest, value)``.

        ``rest`` is the unconsumed suffix of ``data``; ``value.era_index`` is
        this era.

        Raises:
            DecoderError: on any decode failure, truncated input included
                (Haskell's ``Left DeserialiseFailure``). Any other exception
                is a bug and propagates out of :func:`match_tx`.
        """
        ...


_REAL_GENTX_ERA_CODECS: dict[int, GenTxEraCodec] = {}
"""The ``GenTx`` codecs of ``main``, keyed by ``CardanoEras`` index 0..7
(Dijkstra is 7, not a :class:`CardanoEra` member). M7.1.13 fills this table
here, one entry per Shelley-based era and Dijkstra; Byron is DEFER-LOW."""

_GENTX_ERA_CODEC_OVERRIDES: ContextVar[Mapping[int, GenTxEraCodec]] = ContextVar(
    "_GENTX_ERA_CODEC_OVERRIDES", default={}
)
"""Codecs installed by :func:`with_gentx_era_codecs` (tests only), per context."""


@contextmanager
def with_gentx_era_codecs(codecs: Mapping[int, GenTxEraCodec]) -> Iterator[None]:
    """Use ``codecs`` for their eras inside the ``with`` block (this context only).

    For tests: fakes reach :func:`match_tx` only through here, never through
    a live path. A nested block overrides only the eras it names.
    """
    token = _GENTX_ERA_CODEC_OVERRIDES.set({**_GENTX_ERA_CODEC_OVERRIDES.get(), **codecs})
    try:
        yield
    finally:
        _GENTX_ERA_CODEC_OVERRIDES.reset(token)


def gentx_era_codec(era_index: int) -> GenTxEraCodec:
    """The :class:`GenTxEraCodec` of ``era_index``: an installed one, else the real one.

    With neither, ``NotImplementedError`` naming plan module 1.13, the owner
    of the per-era ``GenTx`` codecs.
    """
    found = _GENTX_ERA_CODEC_OVERRIDES.get().get(era_index)
    if found is None:
        found = _REAL_GENTX_ERA_CODECS.get(era_index)
    if found is not None:
        return found
    raise NotImplementedError(
        f"the {era_name(era_index)} GenTx codec (toCBOR/fromCBOR) lands in m7.1.13-gentx-codecs"
    )


def _redecode_in_era(ledger_era: int, tx: GenTx) -> GenTx | None:
    """``de`` of ``matchTx``: ``tx`` decoded as a ``GenTx`` of ``ledger_era``, or ``None``.

    ``ser`` is ``toCBOR`` of ``tx`` in its own era (InjectTxs.hs:239); ``de``
    is ``deserialiseFromBytes fromCBOR ser`` in the ledger era (:243-247):
    ``Left _`` is ``None``, ``Right (rest, v)`` is ``v`` only if ``rest`` is
    empty. Only a :class:`~vibe.cardano.binary.decoding.DecoderError` is a
    ``Left``; anything else is a bug and propagates. A decode that yields a
    ``GenTx`` of another era than ``ledger_era`` is a codec bug
    (``RuntimeError``), never a verdict.

    Byron and a Shelley-based era never decode each other's transactions: a
    Byron ``GenTx`` is a ``MempoolPayload`` (``enforceSize "MempoolPayload" 2``
    then a ``Word8`` tag; ByronHFC.hs:239-242, Byron/Ledger/Mempool.hs:330-347,
    cardano-ledger Cardano/Chain/MempoolPayload.hs:63-93), a Shelley-based one
    is ``wrapCBORinCBOR`` (CBOR tag 24; Shelley/Ledger/Mempool.hs:280-290),
    and each decoder rejects the other's first token. So across that boundary
    the answer is ``None`` with no codec (Byron's are DEFER-LOW).
    """
    if (tx.era_index == CardanoEra.BYRON) != (ledger_era == CardanoEra.BYRON):
        return None
    ser = gentx_era_codec(tx.era_index).to_cbor(tx)
    target = gentx_era_codec(ledger_era)
    try:
        rest, value = target.deserialise_from_bytes(ser)
    except DecoderError:
        return None
    if rest:
        return None
    if value.era_index != ledger_era:
        raise RuntimeError(
            f"GenTx codec bug: the {era_name(ledger_era)} fromCBOR returned a "
            f"{era_name(value.era_index)} transaction"
        )
    return value


def match_tx(tx: GenTx, per_era: HardForkState[Any]) -> GenTx | MismatchEraInfo:
    """``matchTx``: the transaction in the ledger's era, or the ``WrongEra`` mismatch.

    Same era (``Right m`` of ``matchTelescope``, InjectTxs.hs:223): ``tx``
    itself, no codec is looked up. Another era: :func:`_redecode_in_era` in the
    telescope's current era; only if that gives nothing the mismatch, the tx's
    era first and the ledger's second, each its ``singleEraInfo``
    (InjectTxs.hs:224-234).

    Haskell: ``matchTx`` (HardFork/Combinator/InjectTxs.hs:215-247).
    """
    mismatch = match_era(tx.era_index, per_era)
    if mismatch is None:
        return tx
    redecoded = _redecode_in_era(mismatch.ledger_era_index, tx)
    return mismatch if redecoded is None else redecoded
