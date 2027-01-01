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

The live paths reach it through the hard-fork ``GenTx``
(:mod:`vibe.cardano.serialization.gentx`, M7.8.7d): N2C local tx-submission, N2N
tx-submission and, since the C2 cutover (M7.8.9), the node's mempool, which judges
it by the ported Conway rules. Forging from the mempool is MEMP-5. A fork refusal is reported
at the transaction's start with the fork's text (the fork tracks no offsets; held off,
text only). The native scripts inside are decoded twice: by the fork's ``NativeScript``
and, over their original bytes, by vibe's ``dec_timelock`` (M7.1.6), which refuses the
``RequireMOf`` counts outside ``Int`` and the slots outside ``Word64`` that the fork
takes (M7.1.10b, :func:`check_tx_native_scripts`): witness key 1
(``tx_wits.check_tx_wits``), the auxiliary data's scripts and every reference
script, the collateral return's included (``tx_out.check_native_script_ref``).

**Inside a block (m7.1.12b).** A block body decodes each transaction part on its
own, never the ``[body, wits, flag, aux]`` record. The part decoders are the same
as this record's parts, at the block's ``eraProtVerLow`` (9): ``decode_conway_tx_body``
for the body, :func:`decode_conway_tx_wits` (the fork's ``TxWits.from_cbor``) for the
witness set and :func:`decode_conway_tx_aux_data` (the fork's ``TxAuxData.from_cbor``)
for the auxiliary data; :mod:`vibe.cardano.ledger.eras.conway.block_body` groups them
as the strict block codec's ``TX_PARTS``, so a part Haskell refuses makes the block
undecodable. :func:`conway_seg_wit_tx` assembles a typed :class:`ConwayTx` from the
parts (``alonzoSegwitTx``); :meth:`ConwayTx.seg_wit_tx` is what
``AlonzoBlockBody.from_txs`` reads.

**The minimum fee (M7.4.5).** Conway's ``getMinFeeTx`` (``C``:94) is
:func:`get_conway_min_fee_tx`: ``alonzoMinFeeTx`` of the transaction's ``sizeTxF`` and
``getTotalExUnits`` plus a reference-script fee whose price per byte grows by a factor
of ``ppRefScriptCostMultiplierG`` (6/5) every ``ppRefScriptCostStrideG`` (25 600) bytes
(:func:`tier_ref_script_fee`). The ``UTxO``-aware ``getConwayMinFeeTxUtxo`` is in
:mod:`vibe.cardano.ledger.eras.conway.utxo`.

Haskell counterpart (11.2.4 pins, ``T`` =
vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs;
``I`` = vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs;
``C`` = vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Tx.hs).
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING

from vibe.cardano.binary.decoding import Decoder, DecoderErrorDeserialiseFailure
from vibe.cardano.core_types import (
    Tx,
    TxAuxData,
    TxAuxDataHash,
    TxId,
    TxWits,
    original_cbor,
)
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.eras.conway.pparams import (
    REF_SCRIPT_COST_MULTIPLIER,
    REF_SCRIPT_COST_STRIDE,
)
from vibe.cardano.ledger.eras.conway.tx_body import ConwayTxBody, conway_tx_body_view

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.plutus.ex_units import ExUnits
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

__haskell_api__ = "Cardano.Ledger.Alonzo.Tx"

__all__ = [
    "ConwayTx",
    "check_tx_native_scripts",
    "conway_seg_wit_tx",
    "decode_conway_tx_aux_data",
    "decode_conway_tx_wits",
    "decode_conway_gen_tx_id_payload",
    "decode_conway_gen_tx_payload",
    "decode_conway_tx",
    "get_conway_min_fee_tx",
    "min_fee_of_size",
    "tier_ref_script_fee",
]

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
    """``atIsPhase2Valid`` (T:211): the flag, ``IsValid True`` when the record has none.

    The ``AlonzoTx`` ``decCBOR`` peeks for the flag (T:589-600).
    """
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

        Haskell: Conway ``sizeTxF = conwayTxL . sizeAlonzoTxF`` (C:88), ``sizeAlonzoTxF``
        with ``toCBORForSizeComputation`` (T:377-385, 485-496):
        :func:`~vibe.cardano.ledger.eras.alonzo.tx.size_alonzo_tx`.

        Raises:
            ValueError: the size is not a ``Word32`` (Haskell's ``errorFail``).
        """
        # alonzo/tx.py is an implementation module, not a contract: imported lazily
        # (tests/contracts/test_api_layering.py).
        from vibe.cardano.ledger.eras.alonzo.tx import size_alonzo_tx

        return size_alonzo_tx(
            self.body.original_bytes(),
            _original(self.wits, "TxWits"),
            None if self.aux_data is None else _aux_bytes_of(self.aux_data),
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

    def seg_wit_tx(self) -> object:
        """The parts' ``originalBytes`` and the flag, as the block body's constructor reads them.

        Returns an ``AlonzoSegWitTx`` (:mod:`vibe.cardano.ledger.eras.alonzo.block_body`,
        imported when called: this contract module imports only contracts).

        Haskell: ``originalBytes . view bodyTxL``, ``witsTxL``, ``auxDataTxL`` and
        ``isPhase2ValidTxL`` in ``pattern AlonzoBlockBody`` (I:126-160).
        """
        from vibe.cardano.ledger.eras.alonzo.block_body import AlonzoSegWitTx

        return AlonzoSegWitTx(
            self.body.original_bytes(),
            _original(self.wits, "TxWits"),
            self.is_valid,
            None if self.aux_data is None else _aux_bytes_of(self.aux_data),
        )


# ---------------------------------------------------------------------------
# The minimum fee: getConwayMinFeeTx and tierRefScriptFee (C:105-145)
# ---------------------------------------------------------------------------


def tier_ref_script_fee(
    multiplier: Fraction, size_increment: int, base_fee: Fraction, size: int
) -> Coin:
    """The reference-script fee: a price per byte that grows by tiers.

    Each full tier of ``size_increment`` bytes costs ``size_increment × price``; the
    price is then multiplied by ``multiplier``. The remainder, fewer than
    ``size_increment`` bytes, costs ``remainder × price``. The sum is exact
    (``Rational``) and rounded down once, at the end.

    Haskell: ``tierRefScriptFee`` (C:126-145), the strict accumulator loop
    ``go acc curTierPrice n``, written as a loop here too.

    Raises:
        ValueError: ``multiplier <= 0`` or ``size_increment <= 0`` (Haskell's
            ``error "Size increment and multiplier must be positive"``).
    """
    if multiplier <= 0 or size_increment <= 0:
        raise ValueError("Size increment and multiplier must be positive")
    acc = Fraction(0)
    cur_tier_price = Fraction(base_fee)
    n = size
    step = Fraction(size_increment)
    while n >= size_increment:
        acc += step * cur_tier_price
        cur_tier_price *= multiplier
        n -= size_increment
    # ``Coin $ floor (acc + toRational n * curTierPrice)``; ``floor`` of a Rational.
    return Coin(math.floor(acc + n * cur_tier_price))


def min_fee_of_size(
    pp: ConwayPParams, size: int, total_ex_units: ExUnits, ref_scripts_size: int
) -> Coin:
    """:func:`get_conway_min_fee_tx` given the transaction's ``sizeTxF`` and
    ``getTotalExUnits`` instead of the transaction.

    For a caller that has the numbers and no decoded transaction (a size bound, a
    test). ``alonzoMinFeeTx pp tx <+> refScriptsFee`` with ``refScriptsFee =
    tierRefScriptFee (unboundRational ppRefScriptCostMultiplierG) (unNonZero
    ppRefScriptCostStrideG) (unboundRational ppMinFeeRefScriptCostPerByteL)
    refScriptsSize``; both getters are constants in Conway (PParams.hs:984-985).

    Haskell: the body of ``getConwayMinFeeTx`` (C:105-122).
    """
    num, den = REF_SCRIPT_COST_MULTIPLIER
    ref_scripts_fee = tier_ref_script_fee(
        Fraction(num, den),
        REF_SCRIPT_COST_STRIDE,
        pp.cpp_min_fee_ref_script_cost_per_byte.unbound_rational(),
        ref_scripts_size,
    )
    from vibe.cardano.ledger.eras.alonzo.tx import alonzo_min_fee_tx  # an implementation module

    return alonzo_min_fee_tx(pp, size, total_ex_units) + ref_scripts_fee


def get_conway_min_fee_tx(pp: ConwayPParams, tx: ConwayTx, ref_scripts_size: int) -> Coin:
    """Conway's minimum fee of a transaction: ``alonzoMinFeeTx pp tx <+> refScriptsFee``.

    ``alonzoMinFeeTx`` (T:498-508) reads ``tx ^. sizeTxF`` (:meth:`ConwayTx.size`, the
    original bytes) and ``getTotalExUnits tx`` (T:330-331,
    :func:`~vibe.cardano.ledger.eras.alonzo.tx.get_total_ex_units` of the witness set).

    Haskell: ``getConwayMinFeeTx pp tx refScriptsSize`` (C:105-122), Conway's
    ``getMinFeeTx`` (C:94).

    Args:
        pp: Conway protocol parameters.
        tx: the transaction.
        ref_scripts_size: ``txNonDistinctRefScriptsSize utxo tx``
            (:func:`vibe.cardano.ledger.eras.conway.utxo.tx_non_distinct_ref_scripts_size`).
    """
    from vibe.cardano.ledger.eras.alonzo.tx import get_total_ex_units  # an implementation module

    return min_fee_of_size(pp, tx.size(), get_total_ex_units(tx.wits), ref_scripts_size)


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

    Haskell: the ``DecCBOR (Annotator (Timelock era))`` instance
    (vendor/cardano-ledger/eras/allegra/impl/src/Cardano/Ledger/Allegra/Scripts.hs:286-287).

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

    Haskell: the ``AlonzoTx`` ``decCBOR`` (T:589-600), on the fork's decode.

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


# ---------------------------------------------------------------------------
# Inside a block: the parts on their own (m7.1.12b)
# ---------------------------------------------------------------------------


def _check_version(version: int, what: str) -> None:
    if version > _FORK_MAX_VERSION:
        raise NotImplementedError(
            f"{what} at protocol version {version}: the pycardano fork decodes up to "
            f"{_FORK_MAX_VERSION} (Dijkstra is upgrade-track)"
        )


def _fork_part(d: Decoder, label: str, decode: object, check: Callable[[Decoder], None]) -> object:
    """The next item, judged in full by the fork's ``from_cbor`` at ``d``'s version,
    then by vibe's ``check`` over the same bytes.

    ``check`` is the whole transaction's own second decode of that part
    (:func:`check_tx_native_scripts`, M7.1.10b): the witness set's ``WitVKey``,
    bootstrap and native-script fields (``tx_wits.check_tx_wits``) and the auxiliary
    data's head and native scripts (:func:`_check_aux_native_scripts`). Haskell's block
    body decodes each part with the same ``DecCBOR (Annotator ...)`` instance as the
    transaction does (I:212-255), so a part the transaction refuses makes the block
    undecodable. A fork refusal is reported at the item's start with the fork's text
    (text only, held off, as for the whole transaction); a ``check`` refusal at
    vibe's offset.
    """
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import DecoderError, Version

    version = int(d.version)
    _check_version(version, label)
    start = d.offset()
    _, raw = _slice(d)
    try:
        value = decode(raw, protocol_version=version)  # type: ignore[operator]
    except Exception as e:  # the fork's DeserializeException / DecodingException
        raise DecoderErrorDeserialiseFailure(label, start, str(e)) from e
    c = VersionedDecoder(raw, Version(version))
    try:
        check(c)
    except DecoderErrorDeserialiseFailure as e:
        raise DecoderErrorDeserialiseFailure(label, start + e.offset, e.message) from e
    except DecoderError as e:
        raise DecoderErrorDeserialiseFailure(label, start + c.offset(), str(e)) from e
    return value


def decode_conway_tx_wits(d: Decoder) -> TxWits:
    """A Conway witness set on its own, memoizing its bytes (the facade's ``TxWits``).

    The fork's ``TxWits.from_cbor`` at ``d``'s version, then ``tx_wits.check_tx_wits``
    over the same bytes: what the whole transaction runs on its second item
    (``AlonzoTxWits``: the ``SparseKeyed`` map, the fixed 64-byte ``WitVKey`` signature,
    the version-9 sets, ``PlutusCore.Data`` in datums and redeemers; vibe's
    ``WitVKey``, bootstrap and ``Timelock`` decoders, M7.1.10b).

    Haskell: ``DecCBOR (Annotator (AlonzoTxWits era))``
    (vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxWits.hs:619-729),
    ``type TxWits ConwayEra = AlonzoTxWits ConwayEra``.

    Raises:
        DecoderErrorDeserialiseFailure: on bytes Haskell rejects.
        NotImplementedError: at version 12 (Dijkstra, upgrade track).
    """
    from vibe.cardano.ledger.eras.conway.tx_wits import check_tx_wits

    return _fork_part(d, "TxWits", TxWits.from_cbor, check_tx_wits)  # type: ignore[return-value]


def decode_conway_tx_aux_data(d: Decoder) -> TxAuxData:
    """Conway auxiliary data on its own, memoizing its bytes (the facade's ``TxAuxData``).

    The fork's ``TxAuxData.from_cbor`` at ``d``'s version (Shelley metadata, the
    Allegra ``[metadata, scripts]`` pair or the Alonzo tag-259 map), then
    :func:`_check_aux_native_scripts` over the same bytes (the head as Haskell reads
    it, and every native script through ``dec_timelock``, M7.1.10b).

    Haskell: ``DecCBOR (Annotator (AlonzoTxAuxData era))``
    (vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxAuxData.hs:215-340),
    ``type TxAuxData ConwayEra = AlonzoTxAuxData ConwayEra``.

    Raises:
        DecoderErrorDeserialiseFailure: on bytes Haskell rejects.
        NotImplementedError: at version 12 (Dijkstra, upgrade track).
    """
    return _fork_part(d, "TxAuxData", TxAuxData.from_cbor, _check_aux_native_scripts)  # type: ignore[return-value]


def conway_seg_wit_tx(
    body: ConwayTxBody, wits: TxWits, is_valid: bool, aux_data: TxAuxData | None
) -> ConwayTx:
    """A transaction from its decoded parts.

    Haskell: ``alonzoSegwitTx`` (I:294-309): ``mkBasicTx txBody & witsTxL .~ txWits &
    auxDataTxL .~ maybeToStrictMaybe txAuxData & isPhase2ValidTxL .~ txIsPhase2Valid``.
    """
    return ConwayTx(
        tx=Tx(body.tx_body, wits, is_valid, aux_data),
        body=body,
        wits=wits,
        is_valid=is_valid,
        aux_data=aux_data,
    )
