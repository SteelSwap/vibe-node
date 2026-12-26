"""Conway transactions: the contract for ``Tx TopTx ConwayEra``.

Conway's transaction is ``newtype Tx l ConwayEra = MkConwayTx (AlonzoTx l
ConwayEra)`` (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Tx.hs:64-67).
``AlonzoTx`` itself is not memoized; its body, witnesses and auxiliary data
are, so the TxId, the size and the auxiliary-data hash are functions of the
original bytes (SER-10).

Design D-I1 (wave I): the decoder is the pycardano fork's ``Tx.from_cbor`` (the
facade's ``Tx``) at the decoder's version, for a transaction Conway's
``eraProtVerLow`` = 9 (decision 2). The fork applies ``DecCBOR (Annotator (AlonzoTx
l era))``: the record of 3 or 4 items, the body (``ConwayTxBodyRaw``), the witness set
(``AlonzoTxWits``, with the fixed 64-byte ``WitVKey`` signature), the is-valid flag
and ``AlonzoTxAuxData``. Plutus data inside (inline datums, witness datums and
redeemers) is checked with the ``PlutusCore.Data`` rules (``decodeData``, PLU-M3)
by the fork's ``check_plutus_data``. A :class:`ConwayTx` is the Haskell-named view
over the fork's value, with the functions the fork lacks: ``tx_id``, ``size``
(``sizeAlonzoTxF``), ``aux_data_hash`` (``hashTxAuxData``) and the encoder
(``toCBORForMempoolSubmission``), all over the original bytes.

Not yet called by the live paths: N2C local tx-submission (M7.6), the mempool
(M7.8.7), forging (M7.8.9) and N2N tx-submission (M7.8.10) still use the legacy
decode and ``tx_id``; each switches when its module lands. A fork refusal is reported
at the transaction's start with the fork's text (the fork tracks no offsets; held off,
text only). The native scripts inside are decoded twice: by the fork's ``NativeScript``
and, over their original bytes, by vibe's ``dec_timelock`` (M7.1.6), which refuses the
``RequireMOf`` counts outside ``Int`` and the slots outside ``Word64`` that the fork
takes (M7.1.10b, :func:`check_tx_native_scripts`): witness key 1
(``tx_wits.check_tx_wits``), the auxiliary data's scripts and every reference
script, the collateral return's included (``tx_out.check_native_script_ref``).

Haskell counterpart (11.2.4 pins, ``T`` =
vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from vibe.cardano.binary.decoding import Decoder, DecoderErrorDeserialiseFailure
from vibe.cardano.core_types import (
    Tx,
    TxAuxData,
    TxAuxDataHash,
    TxId,
    TxWits,
    original_cbor,
)
from vibe.cardano.ledger.eras.conway.tx_body import ConwayTxBody, conway_tx_body_view

__haskell_api__ = "Cardano.Ledger.Alonzo.Tx"

__all__ = [
    "ConwayTx",
    "check_tx_native_scripts",
    "decode_conway_gen_tx_id_payload",
    "decode_conway_gen_tx_payload",
    "decode_conway_tx",
]

_LIST_LEN_3 = b"\x83"  # encodeListLen 3
_LIST_LEN_4 = b"\x84"  # encodeListLen 4 (Rec AlonzoTx, 4 fields)
_NULL = b"\xf6"  # encodeNull
_TRUE = b"\xf5"
_FALSE = b"\xf4"
# The pycardano fork decodes protocol versions 2 to 11; 12 is Dijkstra (upgrade track).
_FORK_MAX_VERSION = 11


def _original(value: object, what: str) -> bytes:
    raw = original_cbor(value)
    if raw is None:
        raise ValueError(f"a decoded {what} keeps its original bytes; this one has none")
    return raw


def _aux_bytes_of(aux: TxAuxData) -> bytes:
    """``originalBytes`` of the memoized ``AlonzoTxAuxData``."""
    return _original(aux, "TxAuxData")


def _with_flag(is_valid: bool) -> bytes:
    """``encCBOR IsPhase2Valid`` = ``encCBOR . isPhase2Valid`` (T:180-181)."""
    return _TRUE if is_valid else _FALSE


def _flag_of(tx: Tx) -> bool:
    """``atIsPhase2Valid``: the flag, ``IsValid True`` when the record has none (T:597-600)."""
    return bool(tx.valid)


def _slice(d: Decoder) -> tuple[object, bytes]:
    """The next item's bytes: only its extent (RFC 8949 well-formedness), which the
    fork's decoder then judges in full.
    """
    return d.with_slice(lambda d: d.skip_well_formed())  # type: ignore[attr-defined]


@dataclass(frozen=True, slots=True)
class ConwayTx:
    """A Conway transaction.

    Haskell: ``data AlonzoTx l era = AlonzoTx {atBody, atWits, atIsPhase2Valid,
    atAuxData}`` (T:207-213) under ``MkConwayTx``.

    Attributes:
        tx: The facade's ``Tx`` (the pycardano fork's), as decoded.
        body: ``atBody``, the view over ``tx``'s body.
        wits: ``atWits`` (the facade's ``TxWits``, memoized).
        is_valid: ``atIsPhase2Valid`` (``IsValid True`` when the flag is absent).
        aux_data: ``atAuxData`` (the facade's ``TxAuxData``, memoized), or ``None``.
    """

    tx: Tx
    body: ConwayTxBody
    wits: TxWits
    is_valid: bool
    aux_data: TxAuxData | None

    def tx_id(self) -> TxId:
        """Haskell: ``txIdTx tx = txIdTxBody (tx ^. bodyTxL)``
        (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:671-672).
        """
        return self.body.tx_id()

    def _aux_bytes(self) -> bytes:
        return _NULL if self.aux_data is None else _aux_bytes_of(self.aux_data)

    def size(self) -> int:
        """The fee-relevant size: the length of ``[body, wits, aux_data]``.

        The is-valid flag is *not* counted, and the memoized parts contribute their
        original bytes. Serialised at ``eraProtVerLow @ConwayEra`` (9).

        Haskell: ``sizeAlonzoTxF`` with ``toCBORForSizeComputation`` (T:377-385,
        485-496); Conway ``sizeTxF = conwayTxL . sizeAlonzoTxF`` (Conway/Tx.hs:88).
        """
        return (
            len(_LIST_LEN_3)
            + len(self.body.original_bytes())
            + len(_original(self.wits, "TxWits"))
            + len(self._aux_bytes())
        )

    def aux_data_hash(self) -> TxAuxDataHash | None:
        """Blake2b-256 of the auxiliary data's original bytes, ``None`` without one.

        Haskell: ``hashTxAuxData = TxAuxDataHash . hashAnnotated``
        (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:506-507).
        """
        if self.aux_data is None:
            return None
        raw = _aux_bytes_of(self.aux_data)
        return TxAuxDataHash(hashlib.blake2b(raw, digest_size=32).digest())

    def to_cbor(self) -> bytes:
        """``[body, wits, is_valid, aux_data / null]`` over the parts' original bytes.

        Always four items, whether or not the decoded bytes carried the flag.

        Haskell: ``encCBOR = toCBORForMempoolSubmission`` (T:530-566): ``Rec AlonzoTx
        !> To atBody !> To atWits !> To atIsPhase2Valid !> E (encodeNullStrictMaybe
        encCBOR) atAuxData``; each memoized part writes its bytes back
        (``encodePreEncoded``).
        """
        return (
            _LIST_LEN_4
            + self.body.original_bytes()
            + _original(self.wits, "TxWits")
            + _with_flag(self.is_valid)
            + self._aux_bytes()
        )

    def enc_cbor(self, e: object) -> None:
        """``EncCBOR``: :meth:`to_cbor` as pre-encoded bytes."""
        e.encode_pre_encoded(self.to_cbor())  # type: ignore[attr-defined]


_ALONZO_AUX_TAG = 259
_ALONZO_AUX_NATIVE_KEY = 1


def _check_aux_native_scripts(d: Decoder) -> None:
    """Consume one auxiliary-data item (or null); ``dec_timelock`` over its native scripts.

    Haskell: ``DecCBOR (Annotator (AlonzoTxAuxDataRaw era))`` below version 12
    (eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxAuxData.hs:215-300), chosen by
    ``decodeTxAuxDataByTokenType`` on the next token: a map is Shelley metadata (no
    scripts), a list is the Allegra ``[metadata, scripts]`` record (``decodeStrictSeq``
    of ``Timelock``), and tag 259 is the Alonzo sparse map whose key 1 holds native
    scripts (``decodeStrictSeq``). The fork has already judged the item; only the
    native scripts are decoded here. The heads read on the way (list, tag, map, keys)
    are read as Haskell reads them, so a tag other than 259 is refused (``assertTag``:
    ``Expecteg tag 259 but got tag N``) as Haskell refuses it.
    """
    from vibe.cardano.binary.decoder import assert_tag, decode_list
    from vibe.cardano.binary.decoding import TokenType
    from vibe.cardano.ledger.eras.allegra.scripts import dec_timelock

    tt = d.peek_token_type()
    if tt in (TokenType.LIST_LEN, TokenType.LIST_LEN64, TokenType.LIST_LEN_INDEF):
        n = d.decode_list_len_or_indef()
        d.skip_well_formed()  # type: ignore[attr-defined]  # the metadata
        decode_list(d, dec_timelock)
        if n is None:
            d.decode_break_or()
        return
    if tt in (TokenType.TAG, TokenType.TAG64):
        assert_tag(d, _ALONZO_AUX_TAG)  # ``TagD 259``: any other tag is refused
        n = d.decode_map_len_or_indef()
        i = 0
        while (i < n) if n is not None else not d.decode_break_or():
            if d.decode_word() == _ALONZO_AUX_NATIVE_KEY:
                decode_list(d, dec_timelock)
            else:
                d.skip_well_formed()  # type: ignore[attr-defined]
            i += 1
        return
    d.skip_well_formed()  # type: ignore[attr-defined]


def check_tx_native_scripts(data: bytes, version: int) -> None:
    """Decode every native script outside the body with ``dec_timelock`` (M7.1.10b).

    ``data`` is one transaction the fork accepted: ``[body, wits, is_valid?, aux]``.
    The witness set's key 1 and the auxiliary data's scripts are decoded with the
    Allegra ``Timelock`` decoder over their original bytes; the body's reference
    scripts are the body view's (:func:`conway_tx_body_view`). Haskell refuses the
    transaction where its ``Timelock`` decoder fails; so does this.

    Raises:
        DecoderErrorDeserialiseFailure: a native script Haskell refuses (offsets into
            ``data``).
    """
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import DecoderError, TokenType, Version
    from vibe.cardano.ledger.eras.conway.tx_wits import check_tx_wits

    d = VersionedDecoder(data, Version(version))
    try:
        n = d.decode_list_len_or_indef()
        d.skip_well_formed()  # type: ignore[attr-defined]  # the body
        check_tx_wits(d)
        if n == 4 or (n is None and d.peek_token_type() is TokenType.BOOL):
            d.decode_bool()
        _check_aux_native_scripts(d)
    except DecoderErrorDeserialiseFailure:
        raise
    except DecoderError as e:
        raise DecoderErrorDeserialiseFailure("Tx", d.offset(), str(e)) from e


def conway_tx_view(tx: Tx, data: bytes, version: int) -> ConwayTx:
    """The view over a transaction the fork decoded from all of ``data`` at ``version``.

    Raises:
        DecoderErrorDeserialiseFailure: vibe's decoder of body field 4, 19 or 20, or of
            a native script, refuses (offsets into ``data``).
    """
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import Version

    d = VersionedDecoder(data, Version(version))
    d.decode_list_len_or_indef()
    body = conway_tx_body_view(tx.transaction_body, data, d.offset(), Version(version))
    check_tx_native_scripts(data, version)
    return ConwayTx(
        tx=tx,
        body=body,
        wits=tx.transaction_witness_set,
        is_valid=_flag_of(tx),
        aux_data=tx.auxiliary_data,
    )


def decode_conway_tx(d: Decoder) -> ConwayTx:
    """Decode ``[body, wits, is_valid?, aux_data / null]`` at ``d``'s version.

    The is-valid flag is optional: when the third item is not a bool it defaults
    to valid and the record length is 3, otherwise 4 (``decodeRecordNamed``
    checks it). The next CBOR item is handed to the fork (``Tx.from_cbor`` at
    ``d``'s version), then viewed.

    Haskell: ``DecCBOR (Annotator (AlonzoTx l era))`` (T:577-604) behind
    ``DecCBOR (Annotator (Tx l ConwayEra))`` (Conway/Tx.hs:152-153).

    Raises:
        DecoderErrorDeserialiseFailure: on bytes Haskell rejects. A malformed CBOR
            item fails where vibe's reader stops; a failure the fork finds is
            reported at the transaction's offset with the fork's message (Haskell
            reports the byte where cborg stopped; text only, held off).
        NotImplementedError: at version 12 (Dijkstra, upgrade track).
    """
    version = int(d.version)
    if version > _FORK_MAX_VERSION:
        raise NotImplementedError(
            f"Tx at protocol version {version}: the pycardano fork decodes up to "
            f"{_FORK_MAX_VERSION} (Dijkstra is upgrade-track)"
        )
    start = d.offset()
    _, raw = _slice(d)
    try:
        tx = Tx.from_cbor(raw, protocol_version=version)
    except Exception as e:  # the fork's DeserializeException / DecodingException
        raise DecoderErrorDeserialiseFailure("Tx", start, str(e)) from e
    try:
        return conway_tx_view(tx, raw, version)
    except DecoderErrorDeserialiseFailure as e:
        raise DecoderErrorDeserialiseFailure("Tx", start + e.offset, e.message) from e


def decode_conway_gen_tx_payload(d: Decoder) -> tuple[TxId, ConwayTx]:
    """A Conway ``GenTx`` payload: CBOR-in-CBOR of the transaction, and its TxId.

    The inner bytes decode at ``eraProtVerLow @ConwayEra`` (9) and must be consumed
    in full. The TxId is recomputed from the body's original bytes, never read.

    Haskell: ``fromCBOR`` of ``GenTx (ShelleyBlock proto era)`` =
    ``mkShelleyTx <$> unwrapCBORinCBOR (eraDecoder @era decCBOR)``
    (ouroboros-consensus-cardano Shelley/Ledger/Mempool.hs:285-290);
    ``mkShelleyTx tx = ShelleyTx (txIdTx tx) tx`` (:228-230). The hard-fork ``NS``
    around it is m7.1.13's (``serialization/gentx.py``).
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, decode_nested_cbor_bytes

    inner = decode_nested_cbor_bytes(d)
    tx = decode_full(ERA_PROT_VER_LOW["Conway"], "GenTx", decode_conway_tx, inner)
    return tx.tx_id(), tx


def decode_conway_gen_tx_id_payload(d: Decoder) -> TxId:
    """A Conway ``GenTxId`` payload: the 32-byte TxId.

    Haskell: ``decodeNodeToNode _ _ = fromEraCBOR @era`` of ``ShelleyTxId`` (Shelley
    Node/Serialisation.hs:229-233; N2C :392-396): ``DecCBOR TxId`` = ``decodeHash``,
    a fixed-size byte string.
    """
    return TxId(d.decode_fixed_sized(32))
