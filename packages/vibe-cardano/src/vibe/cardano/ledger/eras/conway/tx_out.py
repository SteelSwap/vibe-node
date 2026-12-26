"""Conway transaction outputs: the wire contract for ``TxOut ConwayEra``.

Conway reuses Babbage's output type: ``TxOut ConwayEra = BabbageTxOut ConwayEra``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxOut.hs). The
wire type is the pycardano fork's ``TransactionOutput``, re-exported by the facade as
``TxOut`` (design decision D-I1, wave I): the fork decodes the legacy array form and
the post-Alonzo map form with Haskell's rules at the decoder's protocol version
(``decodeBabbageTxOut``, ``decodeMaryValue``, ``decodeMultiAsset``, the ``Datum`` and
``Script`` decoders) and keeps the output's original bytes (``original_cbor``). This
module does not decode an output itself: it hands the next CBOR item to the fork.

The compact in-state form is the ledger state's (``vibe.cardano.ledger.core.tx_out``,
``CompactTxOut``), built from a decoded output by ``tx_out_from_wire`` (rework plan
§2.3, conflict 19).

Haskell counterpart (11.2.4 pins, ``B`` =
vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs).
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoding import Decoder, DecoderErrorDeserialiseFailure
from vibe.cardano.core_types import TxOut

__haskell_api__ = "Cardano.Ledger.Babbage.TxOut"

__all__ = [
    "BabbageTxOut",
    "ConwayTxOut",
    "SizedTxOut",
    "decode_babbage_tx_out",
    "decode_sized_tx_out",
    "decode_tx_out_bytes",
]

BabbageTxOut = TxOut
"""Haskell: ``data BabbageTxOut era`` (B:134-160), its pattern ``BabbageTxOut :: Addr ->
Value era -> Datum era -> StrictMaybe (Script era) -> BabbageTxOut era`` (B:420-430).

The fork's ``TransactionOutput``: ``address``, ``amount`` (the ``MaryValue``),
``datum_hash`` or ``datum`` (the ``Datum``) and ``script`` (the reference script)."""

ConwayTxOut = TxOut
"""Haskell: ``type TxOut ConwayEra = BabbageTxOut ConwayEra``."""

# The pycardano fork decodes protocol versions 2 to 11 (``pycardano._strict``); version 12
# is Dijkstra, whose ``decodeTxOut``/``decodeMultiAsset`` branches it does not implement.
_FORK_MIN_VERSION = 2
_FORK_MAX_VERSION = 11


@dataclass(frozen=True, slots=True)
class SizedTxOut:
    """An output together with its encoded size, as tx bodies carry them.

    Haskell: ``data Sized a = Sized {sizedValue :: !a, sizedSize :: Int64}``
    (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Sized.hs:31-36);
    ``ctbrOutputs :: StrictSeq (Sized (TxOut era))`` and ``ctbrCollateralReturn``
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxBody.hs:129-130).
    ``decodeSized`` takes the size from the bytes the decoder consumed, so ``size`` is
    ``len(original_cbor(value))``.

    Attributes:
        value: The output.
        size: Number of bytes the output was decoded from (its original size).
    """

    value: TxOut
    size: int


def decode_tx_out_bytes(raw: bytes, version: int, offset: int = 0) -> TxOut:
    """Decode the encoded output ``raw`` (exactly one CBOR item) at ``version``.

    The fork's ``TransactionOutput.from_cbor`` at the protocol version: from 7 the map
    or array form of ``decodeBabbageTxOut fromCborBothAddr`` (B:521-523, 555-616),
    below 7 the array of ``AlonzoTxOut`` (5, 6) or ``ShelleyTxOut`` (2 to 4). The
    output keeps ``raw`` as its original bytes.

    Raises:
        DecoderErrorDeserialiseFailure: where Haskell's decoder fails, at ``offset``
            (the output's position in the enclosing input) with the fork's message.
            Haskell reports the offset inside the output where its decoder stopped;
            the fork does not track offsets (held off: the pycardano fork lane,
            docs/development/milestones.md).
        NotImplementedError: for a version the fork has no decoder for (12, Dijkstra).
    """
    if not _FORK_MIN_VERSION <= version <= _FORK_MAX_VERSION:
        raise NotImplementedError(
            f"TxOut at protocol version {version}: the pycardano fork decodes "
            f"{_FORK_MIN_VERSION} to {_FORK_MAX_VERSION} (Dijkstra is upgrade-track)"
        )
    try:
        out = TxOut.from_cbor(raw, protocol_version=version)
    except Exception as e:  # the fork's DeserializeException / DecodingException
        raise DecoderErrorDeserialiseFailure("", offset, str(e)) from e
    return out


def _next_item(d: Decoder) -> tuple[int, bytes]:
    """The offset and bytes of the next CBOR item (``decodeTerm``'s extent)."""
    start = d.offset()
    _, raw = d.with_slice(lambda d: d.skip_term())  # type: ignore[attr-defined]
    return start, raw


def decode_babbage_tx_out(d: Decoder) -> TxOut:
    """Decode either output form at ``d``'s version; the address decoder is ``fromCborBothAddr``.

    Haskell: ``DecCBOR (BabbageTxOut era)`` = ``decodeBabbageTxOut fromCborBothAddr``
    (B:521-523, 555-592; map form ``decodeTxOut`` B:618-676). The next item is handed
    to the fork (``decode_tx_out_bytes``).

    Raises:
        DecoderErrorDeserialiseFailure: on bytes Haskell rejects, at the output's offset.
    """
    start, raw = _next_item(d)
    return decode_tx_out_bytes(raw, int(d.version), start)


def decode_sized_tx_out(d: Decoder) -> SizedTxOut:
    """``DecCBOR (Sized (TxOut era))``: the output and the number of bytes it took.

    Haskell: ``decodeSized`` and ``DecCBOR (Sized a)`` (Sized.hs:63-71) over ``decodeBabbageTxOut fromCborBothAddr``.
    """
    start, raw = _next_item(d)
    return SizedTxOut(decode_tx_out_bytes(raw, int(d.version), start), len(raw))
