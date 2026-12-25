"""``Cardano.Chain.UTxO``: the Byron transaction payload of a block.

Decoders only, ported from the Haskell ``DecCBOR`` instances at
``byronProtVer``; no witness is verified. Haskell (``CU`` =
vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/UTxO):

* ``ATxPayload`` (CU/TxPayload.hs:43-45, 70-71): ``[ATxAux]``, an indefinite list;
* ``ATxAux`` (CU/TxAux.hs:60-64, 108-115): ``enforceSize "TxAux" 2``, the
  annotated ``Tx`` and the annotated ``TxWitness``;
* ``Tx`` (CU/Tx.hs:55-61, 110-113): ``enforceSize "Tx" 3``, ``NonEmpty TxIn``,
  ``NonEmpty TxOut``, ``Attributes ()``;
* ``TxIn`` (CU/Tx.hs:140-143, 171-177): ``[0, tag24 (TxId, Word16)]``;
* ``TxOut`` (CU/Tx.hs:187-190, 216-219): ``[Address, Lovelace]``;
* ``TxWitness = Vector TxInWitness`` (CU/TxWitness.hs:60), a definite list;
  ``TxInWitness`` (CU/TxWitness.hs:63-67, 118-128): ``[0, tag24 (VerificationKey,
  TxSig)]`` or ``[2, tag24 (RedeemVerificationKey, RedeemSignature TxSigData)]``.
  Haskell checks the list length with ``matchSize label len 2``: the
  *encoded* length is the "expected" size of the mismatch.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoder import (
    decode_list,
    decode_non_empty_list,
    enforce_size,
    match_size,
)
from vibe.cardano.binary.decoding import Decoder, DecoderErrorUnknownTag
from vibe.cardano.ledger.eras.byron.binary import (
    decode_known_cbor_data_item,
    decode_tuple,
    decode_vector,
)
from vibe.cardano.ledger.eras.byron.chain.common import (
    Address,
    Attributes,
    decode_address,
    decode_lovelace,
    decode_unit_attributes,
)
from vibe.cardano.ledger.eras.byron.crypto import (
    decode_hash,
    decode_redeem_signature,
    decode_redeem_verification_key,
    decode_signature,
    decode_verification_key,
)

__all__ = [
    "ATxAux",
    "RedeemWitness",
    "Tx",
    "TxIn",
    "TxInWitness",
    "TxOut",
    "VKWitness",
    "decode_tx",
    "decode_tx_aux",
    "decode_tx_in",
    "decode_tx_in_witness",
    "decode_tx_out",
    "decode_tx_payload",
    "decode_tx_witness",
]


@dataclass(frozen=True, slots=True)
class TxIn:
    """``TxInUtxo TxId Word16`` (CU/Tx.hs:140-143)."""

    tx_id: bytes
    index: int


@dataclass(frozen=True, slots=True)
class TxOut:
    """``TxOut { txOutAddress, txOutValue }`` (CU/Tx.hs:187-190)."""

    address: Address
    value: int


@dataclass(frozen=True, slots=True)
class Tx:
    """``UnsafeTx { txInputs, txOutputs, txAttributes }`` (CU/Tx.hs:55-61)."""

    inputs: tuple[TxIn, ...]
    outputs: tuple[TxOut, ...]
    attributes: Attributes[None]


@dataclass(frozen=True, slots=True)
class VKWitness:
    """``VKWitness VerificationKey TxSig`` (CU/TxWitness.hs:64-65)."""

    key: bytes
    signature: bytes


@dataclass(frozen=True, slots=True)
class RedeemWitness:
    """``RedeemWitness RedeemVerificationKey (RedeemSignature TxSigData)`` (CU/TxWitness.hs:66-67)."""

    key: bytes
    signature: bytes


TxInWitness = VKWitness | RedeemWitness


@dataclass(frozen=True, slots=True)
class ATxAux:
    """``ATxAux { aTaTx, aTaWitness, aTaAnnotation }`` (CU/TxAux.hs:60-64).

    Attributes:
        tx: The transaction; ``tx_bytes`` its annotation (``Annotated Tx``).
        witness: The witnesses; ``witness_bytes`` their annotation.
        annotation: The bytes of the whole ``[tx, witness]`` pair.
    """

    tx: Tx
    tx_bytes: bytes
    witness: tuple[TxInWitness, ...]
    witness_bytes: bytes
    annotation: bytes


def _tx_id_index(d: Decoder) -> TxIn:
    # DecCBOR (TxId, Word16): decodeTuple 2 (LB/Decoding/DecCBOR.hs:305-309).
    return decode_tuple(d, 2, lambda d: TxIn(decode_hash(d), d.decode_word16()))


def decode_tx_in(d: Decoder) -> TxIn:
    """``DecCBOR TxIn`` (CU/Tx.hs:171-177)."""
    enforce_size(d, "TxIn", 2)
    tag = d.decode_word8()
    if tag != 0:
        raise DecoderErrorUnknownTag("TxIn", tag)
    return decode_known_cbor_data_item(d, "(AbstractHash Blake2b_256 Tx,Word16)", _tx_id_index)


def decode_tx_out(d: Decoder) -> TxOut:
    """``DecCBOR TxOut`` (CU/Tx.hs:216-219)."""
    enforce_size(d, "TxOut", 2)
    return TxOut(decode_address(d), decode_lovelace(d))


def decode_tx(d: Decoder) -> Tx:
    """``DecCBOR Tx`` (CU/Tx.hs:110-113); ``NonEmpty`` is ``decodeNonEmptyList``
    (LB/Decoding/DecCBOR.hs:455-456).
    """
    enforce_size(d, "Tx", 3)
    inputs = tuple(decode_non_empty_list(d, decode_tx_in))
    outputs = tuple(decode_non_empty_list(d, decode_tx_out))
    return Tx(inputs, outputs, decode_unit_attributes(d))


def _vk_witness(d: Decoder) -> VKWitness:
    return decode_tuple(d, 2, lambda d: VKWitness(decode_verification_key(d), decode_signature(d)))


def _redeem_witness(d: Decoder) -> RedeemWitness:
    return decode_tuple(
        d,
        2,
        lambda d: RedeemWitness(decode_redeem_verification_key(d), decode_redeem_signature(d)),
    )


def decode_tx_in_witness(d: Decoder) -> TxInWitness:
    """``DecCBOR TxInWitness`` (CU/TxWitness.hs:118-128)."""
    n = d.decode_list_len()
    tag = d.decode_word8()
    if tag == 0:
        match_size("TxInWitness.VKWitness", n, 2)
        return decode_known_cbor_data_item(d, "(VerificationKey,Signature TxSigData)", _vk_witness)
    if tag == 2:
        match_size("TxInWitness.RedeemWitness", n, 2)
        return decode_known_cbor_data_item(
            d, "(RedeemVerificationKey,RedeemSignature TxSigData)", _redeem_witness
        )
    raise DecoderErrorUnknownTag("TxInWitness", tag)


def decode_tx_witness(d: Decoder) -> tuple[TxInWitness, ...]:
    """``TxWitness = Vector TxInWitness``: ``decodeVector`` (a definite list)."""
    return tuple(decode_vector(d, decode_tx_in_witness))


def decode_tx_aux(d: Decoder) -> ATxAux:
    """``DecCBOR (ATxAux ByteSpan)`` (CU/TxAux.hs:108-115)."""

    def body(d: Decoder) -> tuple[Tx, bytes, tuple[TxInWitness, ...], bytes]:
        enforce_size(d, "TxAux", 2)
        tx, tx_bytes = d.with_slice(decode_tx)
        witness, witness_bytes = d.with_slice(decode_tx_witness)
        return tx, tx_bytes, witness, witness_bytes

    (tx, tx_bytes, witness, witness_bytes), annotation = d.with_slice(body)
    return ATxAux(tx, tx_bytes, witness, witness_bytes, annotation)


def decode_tx_payload(d: Decoder) -> tuple[ATxAux, ...]:
    """``DecCBOR (ATxPayload ByteSpan) = ATxPayload <$> decCBOR``: ``decodeList``
    (indefinite only at ``byronProtVer``; CU/TxPayload.hs:70-71).
    """
    return tuple(decode_list(d, decode_tx_aux))
