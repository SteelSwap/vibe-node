"""Conway transaction outputs: the wire contract for ``TxOut ConwayEra``.

Conway reuses Babbage's output type: ``TxOut ConwayEra = BabbageTxOut ConwayEra``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxOut.hs). The
wire type is the pycardano fork's ``TransactionOutput``, re-exported by the facade as
``TxOut`` (design decision D-I1, wave I): the fork decodes the legacy array form and
the post-Alonzo map form with Haskell's rules at the decoder's protocol version
(``decodeBabbageTxOut``, ``decodeMaryValue``, ``decodeMultiAsset``, the ``Datum`` and
``Script`` decoders) and keeps the output's original bytes (``original_cbor``). This
module does not decode an output itself: it hands the next CBOR item to the fork.
The one exception is a native reference script: the fork's ``NativeScript`` takes a
``RequireMOf`` count outside ``Int`` and a slot outside ``Word64``, so
:func:`check_native_script_ref` runs vibe's ``dec_timelock`` (M7.1.6) over the
original bytes of every ``[0, native_script]`` reference script (M7.1.10b).

The compact in-state form is the ledger state's (``vibe.cardano.ledger.core.tx_out``,
``CompactTxOut``), built from a decoded output by ``tx_out_from_wire`` (rework plan
§2.3, conflict 19).

Haskell counterpart (11.2.4 pins, ``B`` =
vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs).
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderErrorDeserialiseFailure,
    TokenType,
    Version,
)
from vibe.cardano.core_types import TxOut

__haskell_api__ = "Cardano.Ledger.Babbage.TxOut"

__all__ = [
    "BabbageTxOut",
    "ConwayTxOut",
    "SizedTxOut",
    "check_native_script_ref",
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
    or array form of ``decCBOR = decodeBabbageTxOut fromCborBothAddr`` (B:521-523, 555-616),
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
    _check_script_ref_bytes(raw, version, offset)
    return out


_SCRIPT_REF_KEY = 3
_ENCODED_CBOR_TAG = 24
_NATIVE_SCRIPT = 0
# cborg's ``decodeTag`` reads a tag at any head width; an 8-byte head is ``TypeTag64``.
_REF_TAG_TOKENS = (TokenType.TAG, TokenType.TAG64)


def check_native_script_ref(d: Decoder) -> None:
    """Consume one output at ``d``; run ``dec_timelock`` over its native reference script.

    The fork has already judged the output; this adds the one verdict it gets wrong.
    A map-form output's key 3 is ``decodeCIC "Script"`` of ``Script era`` (``decodeTxOut``,
    B:618-676):
    tag 24 around the script's bytes, decoded in full as ``AlonzoScript``, whose
    summand 0 is ``NativeScript`` (``Summands "AlonzoScript" decodeScript``,
    eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Scripts.hs:728-744), the Allegra
    ``Timelock`` decoder (eras/allegra/impl/src/Cardano/Ledger/Allegra/Scripts.hs:246-287).
    An array-form output has no reference script. The tag is cborg's ``decodeTag``, so
    any head width of tag 24 is read (an 8-byte head is ``TypeTag64``); the bytes are
    ``decodeNestedCborBytes`` = ``decodeNestedCborTag >> decodeBytes``
    (libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding.hs:238-239), definite
    only below version 12 (Decoding/Decoder.hs:358-363), so indefinite-length script bytes
    are refused (``expected bytes``) where the pinned fork takes them. Any other tag under
    key 3 is the fork's verdict and is skipped here.

    Raises:
        DecoderErrorDeserialiseFailure: the native script is one Haskell refuses
            (``expected int``, ``expected word``, ...), at the offset after the
            script's bytes, with the inner failure as ``Script: ...``.
    """
    from vibe.cardano.binary.decoding import DecoderError

    if d.peek_token_type() not in (
        TokenType.MAP_LEN,
        TokenType.MAP_LEN64,
        TokenType.MAP_LEN_INDEF,
    ):
        d.skip_well_formed()  # type: ignore[attr-defined]
        return
    n = d.decode_map_len_or_indef()
    i = 0
    while (i < n) if n is not None else not d.decode_break_or():
        key = d.decode_word()
        if key == _SCRIPT_REF_KEY and d.peek_token_type() in _REF_TAG_TOKENS:
            if d.decode_tag64() != _ENCODED_CBOR_TAG:
                d.skip_well_formed()  # type: ignore[attr-defined]
            else:
                inner = _decode_script_ref_bytes(d)
                try:
                    _check_script_bytes(inner, d.version)
                except DecoderError as e:
                    raise DecoderErrorDeserialiseFailure("", d.offset(), f"Script: {e}") from e
        else:
            d.skip_well_formed()  # type: ignore[attr-defined]
        i += 1


def _decode_script_ref_bytes(d: Decoder) -> bytes:
    """``decodeBytes`` after ``decodeNestedCborTag``: definite below version 12."""
    return d.decode_bytes()


def _check_script_bytes(inner: bytes, version: Version) -> None:
    """``[0, timelock]`` inside a tag-24 script: ``dec_timelock`` over the timelock."""
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.ledger.eras.allegra.scripts import dec_timelock

    d = VersionedDecoder(inner, version)
    d.decode_list_len_or_indef()
    if d.decode_word() == _NATIVE_SCRIPT:
        dec_timelock(d)


def _check_script_ref_bytes(raw: bytes, version: int, offset: int) -> None:
    """:func:`check_native_script_ref` over one encoded output; offsets into the input."""
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import DecoderError

    d = VersionedDecoder(raw, Version(version))
    try:
        check_native_script_ref(d)
    except DecoderErrorDeserialiseFailure as e:
        raise DecoderErrorDeserialiseFailure("", offset + e.offset, e.message) from e
    except DecoderError as e:
        raise DecoderErrorDeserialiseFailure("", offset + d.offset(), str(e)) from e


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
