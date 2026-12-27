"""Shelley-family block bodies: ``Cardano.Ledger.Shelley.BlockBody.Internal``.

Ports the segregated-witness block body of the Shelley, Allegra and Mary eras
(``type BlockBody AllegraEra = ShelleyBlockBody AllegraEra``, likewise Mary)
at the cardano-node 11.2.4 pins,
``vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/BlockBody/Internal.hs``
(``I`` below). A body is three CBOR items laid out inline in the block (a
"group", ``listLen = 3``), never a list of its own:

1. the transaction bodies, a sequence;
2. the witness sets, a sequence of the same length;
3. the auxiliary data, a map from a transaction's index to its auxiliary data.

The body hash is the Blake2b-256 of the three Blake2b-256 hashes of the
segments' **original bytes** (:func:`hash_shelley_seg_wits`), and the body
size is the length of the three segments' bytes (``blockBodySize``). Neither
ever re-encodes anything.

Transactions are kept as the original bytes of their parts (:class:`SegWitTx`):
the pre-Conway transactions are plan module 1.15's (Conway's typed parts,
1.12b, live in the Alonzo-family body,
:mod:`vibe.cardano.ledger.eras.alonzo.block_body`). The decoder checks the segments (each element one
well-formed CBOR item), the aux-data index range (:func:`aux_data_seq_decoder`)
and the body/witness count, with Haskell's failure texts; a ``TxPartDecoders``
runs the era's own part decoders too (the strict block codec,
:mod:`vibe.cardano.ledger.core.block`).

Haskell counterparts:

* :class:`ShelleyBlockBody`: ``data ShelleyBlockBody era = ShelleyBlockBodyInternal`` (I:93-106);
* :func:`mk_shelley_block_body`: the ``ShelleyBlockBody`` pattern constructor (I:181-210);
* :meth:`ShelleyBlockBody.enc_cbor_group`: ``instance EncCBORGroup (ShelleyBlockBody era)`` (I:213-218);
* :func:`hash_shelley_seg_wits`: ``hashShelleySegWits`` (I:220-238);
* :func:`aux_data_seq_decoder`: ``auxDataSeqDecoder`` (I:240-252);
* :func:`decode_shelley_block_body`: ``instance DecCBOR (Annotator (ShelleyBlockBody era))`` (I:254-291);
* :func:`block_body_size`: ``blockBodySize (ProtVer v _) = BS.length . serialize' v . encCBORGroup`` (I:113);
* :func:`incr_blocks`: ``incrBlocks`` (I:296-314), BBODY's block-issuer accounting.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoder import decode_map, decode_seq
from vibe.cardano.binary.decoding import Decoder, Version
from vibe.cardano.binary.encoder import (
    Encoder,
    encode_foldable_encoder,
    encode_foldable_map_encoder,
    serialize_encoding,
)

__all__ = [
    "RAW_TX_PARTS",
    "SHELLEY_BODY_LIST_LEN",
    "SegWitTx",
    "ShelleyBlockBody",
    "TxPartDecoders",
    "aux_data_seq_decoder",
    "block_body_size",
    "decode_aux_data_segment",
    "decode_shelley_block_body",
    "different_counts_message",
    "hash_seg_wits",
    "hash_shelley_seg_wits",
    "incr_blocks",
    "mk_shelley_block_body",
    "null_or_raw_item",
    "raw_item",
    "serialize_aux_segment",
    "serialize_segment",
    "sliced_element",
]

SHELLEY_BODY_LIST_LEN = 3
"""``listLen _ = 3`` of ``instance EncCBORGroup (ShelleyBlockBody era)`` (I:218)."""


# ---------------------------------------------------------------------------
# Transactions as the body holds them
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SegWitTx:
    """One transaction of a Shelley-family body: the original bytes of its parts.

    Haskell keeps a typed ``Tx TopTx era`` and takes these bytes from it with
    ``originalBytes`` (``coreBodyBytes``, ``coreWitnessBytes``,
    ``coreAuxDataBytes``, I:163-177). Here the bytes are the value until the
    era's tx decoder lands (1.15; Conway, 1.12b, is an Alonzo-family body).

    Attributes:
        body: the transaction body's bytes (``bodyTxL``).
        wits: the witness set's bytes (``witsTxL``).
        aux_data: the auxiliary data's bytes, ``None`` when the transaction
            has none (``auxDataTxL`` is ``SNothing``).
    """

    body: bytes
    wits: bytes
    aux_data: bytes | None = None

    @classmethod
    def from_tx_bytes(cls, tx: bytes) -> SegWitTx:
        """Split a Shelley-family transaction ``[body, wits, aux_data / null]`` into its parts.

        Structural only: each part must be one well-formed CBOR item, and the
        bytes are sliced, not re-encoded. It does not decode the parts (that
        is the era's tx decoder). Haskell's ``ShelleyTx`` decoder reads the
        same three items (eras/shelley/impl/src/Cardano/Ledger/Shelley/Tx/Internal.hs,
        ``decodeRecordNamed "ShelleyTx" (const 3)``).

        Raises:
            DecoderError: ``tx`` is not a 3-item list of well-formed items.
        """
        from vibe.cardano.binary.decoder import decode_full, enforce_size

        def split(d: Decoder) -> SegWitTx:
            enforce_size(d, "ShelleyTx", 3)
            body = raw_item(d)
            wits = raw_item(d)
            aux = null_or_raw_item(d)
            return cls(body, wits, aux)

        return decode_full(Version(2), "ShelleyTx", split, tx)


def raw_item(d: Decoder) -> bytes:
    """One well-formed CBOR item (RFC 8949), as its original bytes; content judged by the era decoders.

    Not cborg ``decodeTerm``: Haskell slices each part with ``withSlice`` over
    the era's typed part decoder (I:254-262; Alonzo/BlockBody/Internal.hs:216-260),
    and the witness decoder reads Plutus ``Data`` with plutus-core
    ``decodeData``, whose ``decodeBoundedBigInteger`` takes a bignum over an
    indefinite byte string (plutus 261766ad ``PlutusCore/Data.hs:232-246``).
    plutus-core's ``encodeInteger`` writes exactly that above 64 bytes
    (``c2 5f 58 40 ... ff``), which ``decodeTerm`` refuses.
    """
    return d.with_slice(_skip)[1]


def _skip(d: Decoder) -> None:
    """Consume one well-formed item without judging it (see :func:`raw_item`)."""
    d.skip_well_formed()  # type: ignore[attr-defined]


def null_or_raw_item(d: Decoder) -> bytes | None:
    from vibe.cardano.binary.decoding import TokenType

    if d.peek_token_type() is TokenType.NULL:
        d.decode_null()
        return None
    return raw_item(d)


@dataclass(frozen=True, slots=True)
class TxPartDecoders:
    """The era's decoders of one transaction's parts, run inside the body's segments.

    Haskell decodes each element of the segments with the era's
    ``DecCBOR (Annotator (TxBody TopTx era))``, ``DecCBOR (Annotator (TxWits
    era))`` and ``DecCBOR (Annotator (TxAuxData era))`` (I:254-262). The
    body keeps each element's original bytes whatever the decoder returns;
    :data:`RAW_TX_PARTS` checks only that each element is one well-formed
    CBOR item (RFC 8949, not cborg ``decodeTerm``): its content is judged by
    the era decoders, as plutus-core ``decodeData`` judges a witness set's
    ``Data`` (``PlutusCore/Data.hs:232-246``).
    """

    body: Callable[[Decoder], Any]
    wits: Callable[[Decoder], Any]
    aux_data: Callable[[Decoder], Any]


RAW_TX_PARTS = TxPartDecoders(_skip, _skip, _skip)
"""Well-formedness only: the parts of a transaction are kept as raw slices.

Each part is one well-formed item; content is judged by the era decoders
(:func:`raw_item`), so a chunked Plutus bignum (``c2 5f ...``) slices here as
it decodes there (``PlutusCore/Data.hs:232-246``).
"""


def sliced_element(dec: Callable[[Decoder], Any]) -> Callable[[Decoder], bytes]:
    def element(d: Decoder) -> bytes:
        return d.with_slice(dec)[1]

    return element


# ---------------------------------------------------------------------------
# The body
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ShelleyBlockBody:
    """A Shelley-family block body: its transactions and its three segments' bytes.

    Built only by :func:`mk_shelley_block_body` (the pattern constructor) or
    :func:`decode_shelley_block_body`, so the hash and the segment bytes
    always belong together, as with Haskell's ``ShelleyBlockBodyInternal``.

    Haskell: ``data ShelleyBlockBody era = ShelleyBlockBodyInternal`` (I:93-106).

    Attributes:
        sbb_txs: the transactions (``sbbTxs``), in body order.
        sbb_hash: ``sbbHash``, :func:`hash_shelley_seg_wits` of the segments.
        sbb_txs_body_bytes: ``sbbTxsBodyBytes``, the bytes encoding the bodies' sequence.
        sbb_txs_wits_bytes: ``sbbTxsWitsBytes``, the bytes encoding the witness sets' sequence.
        sbb_txs_aux_data_bytes: ``sbbTxsAuxDataBytes``, the bytes encoding the aux-data map.
    """

    sbb_txs: tuple[SegWitTx, ...]
    sbb_hash: bytes
    sbb_txs_body_bytes: bytes
    sbb_txs_wits_bytes: bytes
    sbb_txs_aux_data_bytes: bytes

    def segments(self) -> tuple[bytes, bytes, bytes]:
        """The three segments' bytes, in wire order."""
        return self.sbb_txs_body_bytes, self.sbb_txs_wits_bytes, self.sbb_txs_aux_data_bytes

    def enc_cbor_group(self, e: Encoder) -> None:
        """The segments' bytes, verbatim. Haskell: ``encCBORGroup`` (I:213-217)."""
        e.encode_pre_encoded(b"".join(self.segments()))

    @staticmethod
    def list_len() -> int:
        """Haskell: ``listLen _ = 3`` (I:218)."""
        return SHELLEY_BODY_LIST_LEN

    @property
    def hash(self) -> bytes:
        """``hashBlockBody = sbbHash`` (I:112)."""
        return self.sbb_hash

    @property
    def size(self) -> int:
        """The body size: the length of :meth:`enc_cbor_group`'s bytes (``blockBodySize``, I:113)."""
        return sum(map(len, self.segments()))


def block_body_size(body: ShelleyBlockBody, version: Version | None = None) -> int:
    """``blockBodySize (ProtVer v _) = BS.length . serialize' v . encCBORGroup`` (I:113).

    The group is pre-encoded bytes, so the protocol version changes nothing;
    it is accepted for the signature's sake.
    """
    return body.size


def hash_seg_wits(*segments: bytes) -> bytes:
    """Blake2b-256 of the concatenated Blake2b-256 hashes of each segment's bytes.

    The shared body of ``hashShelleySegWits`` (three segments) and
    ``hashAlonzoSegWits`` (four): ``hashPart = shortByteString .
    hashToBytesShort . hashLazy`` per segment, then ``hashLazy`` of the
    concatenation (I:220-238).
    """
    parts = b"".join(hashlib.blake2b(s, digest_size=32).digest() for s in segments)
    return hashlib.blake2b(parts, digest_size=32).digest()


def hash_shelley_seg_wits(bodies: bytes, wits: bytes, aux_data: bytes) -> bytes:
    """Haskell: ``hashShelleySegWits`` (I:220-238)."""
    return hash_seg_wits(bodies, wits, aux_data)


def _aux_chunk(index: int, aux: bytes | None) -> Callable[[Encoder], None] | None:
    """``metaChunk index m``: ``encCBOR index <> encodePreEncoded metadata``, or nothing (I:194-196)."""
    if aux is None:
        return None

    def chunk(e: Encoder) -> None:
        e.encode_word(index)
        e.encode_pre_encoded(aux)

    return chunk


def serialize_segment(version: Version, items: Sequence[bytes]) -> bytes:
    """``serialize version $ encodeFoldableEncoder encodePreEncoded x`` (I:192-193)."""
    return serialize_encoding(
        version, lambda e: encode_foldable_encoder(e, Encoder.encode_pre_encoded, items)
    )


def serialize_aux_segment(version: Version, aux: Sequence[bytes | None]) -> bytes:
    """``serialize version . encodeFoldableMapEncoder metaChunk`` (I:197-199)."""
    return serialize_encoding(version, lambda e: encode_foldable_map_encoder(e, _aux_chunk, aux))


def mk_shelley_block_body(txs: Iterable[SegWitTx], version: Version) -> ShelleyBlockBody:
    """The ``ShelleyBlockBody`` pattern constructor: a body, with all its bytes, from transactions.

    ``version`` is the era's ``eraProtVerLow`` (Haskell takes it from the
    era type). Sequences and the map use the variable length rule: definite
    up to 23 items, indefinite above (``encodeFoldableEncoder``,
    ``encodeFoldableMapEncoder``); every part is spliced in as its original
    bytes.

    Haskell: ``pattern ShelleyBlockBody`` (I:181-210).
    """
    txs = tuple(txs)
    bodies = serialize_segment(version, [t.body for t in txs])
    wits = serialize_segment(version, [t.wits for t in txs])
    aux = serialize_aux_segment(version, [t.aux_data for t in txs])
    return ShelleyBlockBody(
        sbb_txs=txs,
        sbb_hash=hash_shelley_seg_wits(bodies, wits, aux),
        sbb_txs_body_bytes=bodies,
        sbb_txs_wits_bytes=wits,
        sbb_txs_aux_data_bytes=aux,
    )


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------


def aux_data_seq_decoder(
    d: Decoder, bodies_length: int, aux_data_map: Mapping[int, Any]
) -> list[Any]:
    """Check every index of ``aux_data_map`` is a transaction's, and align the map to the bodies.

    Fails with Haskell's text, ``"Some Auxiliarydata index is not in the
    range: 0 .. " ++ show (bodiesLength - 1)`` (so ``0 .. -1`` for an empty
    body). Returns a list of ``bodies_length`` entries, ``None`` where the map
    has no index.

    Haskell: ``auxDataSeqDecoder`` (I:240-252).
    """
    if not all(0 <= k <= bodies_length - 1 for k in aux_data_map):
        d.fail(f"Some Auxiliarydata index is not in the range: 0 .. {bodies_length - 1}")
    return [aux_data_map.get(i) for i in range(bodies_length)]


def different_counts_message(bodies: int, wits: int) -> str:
    """Haskell's text for a body/witness count mismatch (I:265-272; Alonzo Internal.hs:226-232)."""
    return f"different number of transaction bodies ({bodies}) and witness sets ({wits})"


def decode_aux_data_segment(
    d: Decoder, bodies_length: int, aux: Callable[[Decoder], Any]
) -> list[bytes | None]:
    """The aux-data map (``decCBOR :: IntMap``) and :func:`aux_data_seq_decoder`.

    ``decodeIntMap``: definite or indefinite; from version 9 a repeated index
    fails ("Final number of elements ..."), before 9 the last one wins
    (cardano-ledger-binary Decoder.hs:848-868). Keys are ``decodeInt``.
    """
    m = decode_map(d, lambda d: d.decode_int(), sliced_element(aux))
    return aux_data_seq_decoder(d, bodies_length, m)


def decode_shelley_block_body(
    d: Decoder, parts: TxPartDecoders = RAW_TX_PARTS
) -> ShelleyBlockBody:
    """The three segments, each with its original bytes (``withSlice``), in Haskell's order.

    Bodies, then witness sets (each ``decodeSeq``: definite or indefinite),
    then the aux-data map with its index range check; only then the
    body/witness count check, so a bad aux-data index is reported first.

    Haskell: ``instance DecCBOR (Annotator (ShelleyBlockBody era))`` (I:254-291).

    Raises:
        DecoderErrorDeserialiseFailure: a segment is malformed, an aux-data
            index is out of range, or the counts differ (Haskell's texts).
    """
    bodies, bodies_bytes = d.with_slice(lambda d: decode_seq(d, sliced_element(parts.body)))
    wits, wits_bytes = d.with_slice(lambda d: decode_seq(d, sliced_element(parts.wits)))
    n = len(bodies)
    aux, aux_bytes = d.with_slice(lambda d: decode_aux_data_segment(d, n, parts.aux_data))
    if n != len(wits):
        d.fail(different_counts_message(n, len(wits)))
    return ShelleyBlockBody(
        sbb_txs=tuple(SegWitTx(b, w, a) for b, w, a in zip(bodies, wits, aux, strict=True)),
        sbb_hash=hash_shelley_seg_wits(bodies_bytes, wits_bytes, aux_bytes),
        sbb_txs_body_bytes=bodies_bytes,
        sbb_txs_wits_bytes=wits_bytes,
        sbb_txs_aux_data_bytes=aux_bytes,
    )


# ---------------------------------------------------------------------------
# incrBlocks (I:296-314)
# ---------------------------------------------------------------------------


def incr_blocks(block: Any, first_slot: int, d: Any, blocks_made: Any) -> Any:
    """``blocks_made`` with one more block for ``block``'s issuer, unless its slot is an overlay slot.

    ``Map.insertWith (+) hkAsStakePool 1``: the issuer's count goes up by one
    (a new key starts at 1). The key is ``blockIssuerBlockHeaderG``, the hash of
    the header's cold key, used as a pool key hash whether or not it is one (in
    Shelley it may be a genesis delegate's). ``d`` is ``ppDG``: ``0`` from
    Babbage, so every Babbage and Conway block counts.

    Haskell: ``incrBlocks`` (I:296-314) with ``isOverlaySlot`` (Cardano/Ledger/Slot.hs:117-130).

    Args:
        block: the ledger ``Block`` (:class:`vibe.cardano.ledger.eras.block.Block`).
        first_slot: the first slot of the block's epoch (``slotToEpochBoundary``).
        d: the decentralisation parameter as a ``Fraction``.
        blocks_made: the ``BlocksMade`` so far (``nesBcur``).
    """
    from vibe.cardano.ledger.core.base_types import BlocksMade
    from vibe.cardano.ledger.core.slot import is_overlay_slot
    from vibe.cardano.ledger.eras.block import block_issuer_block_header, slot_no_block_header

    if is_overlay_slot(first_slot, d, slot_no_block_header(block)):
        return blocks_made
    hk = bytes(block_issuer_block_header(block))
    counts = dict(blocks_made.un_blocks_made)
    counts[hk] = counts.get(hk, 0) + 1
    return BlocksMade(counts)
