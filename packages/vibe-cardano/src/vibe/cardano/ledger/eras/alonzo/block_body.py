"""Alonzo-family block bodies: ``Cardano.Ledger.Alonzo.BlockBody.Internal``.

Ports the segregated-witness block body of the Alonzo, Babbage and Conway
eras (``type BlockBody BabbageEra = AlonzoBlockBody BabbageEra``, likewise
Conway; ``hashBlockBody = alonzoBlockBodyHash = abbHash``) at the
cardano-node 11.2.4 pins,
``vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs``
(``I`` below). The body is the Shelley body's three segments plus a fourth:

4. the indices of the transactions that are ``Phase2Invalid`` (``IsValid``
   false), a list of ``Int`` (``nonValidatingIndices``).

The body hash is :func:`hash_alonzo_seg_wits` of the four segments' original
bytes; the body size is their total length. Transactions are kept as the
original bytes of their parts plus their validity flag (:class:`AlonzoSegWitTx`),
as in :mod:`vibe.cardano.ledger.eras.shelley.block_body`.

The decoder checks, in Haskell's order: bodies, witness sets, the aux-data
map with its index range (``auxDataSeqDecoder``), the IsValid list, then the
body/witness count, then the IsValid index range. The validity flags are
computed from the indices only when the transactions are asked for
(:meth:`AlonzoBlockBody.txs`), as Haskell's lazy ``alignedValidFlags`` is:
indices that are in range but unsorted or repeated decode, and fail only
there (:class:`AlignedValidFlagsError`).

Haskell counterparts:

* :class:`AlonzoBlockBody`: ``data AlonzoBlockBody era = AlonzoBlockBodyInternal`` (I:79-94);
* :func:`mk_alonzo_block_body`: the ``AlonzoBlockBody`` pattern constructor (I:126-160);
* :meth:`AlonzoBlockBody.enc_cbor_group`: ``instance EncCBORGroup (AlonzoBlockBody era)`` (I:182-187);
* :func:`hash_alonzo_seg_wits`: ``hashAlonzoSegWits`` (I:189-210);
* :func:`decode_alonzo_block_body`: ``instance DecCBOR (Annotator (AlonzoBlockBody era))`` (I:212-255);
* :func:`non_validating_indices`, :func:`aligned_valid_flags`: I:261-291;
* :meth:`AlonzoBlockBody.from_txs`: the pattern constructor over typed transactions
  (``originalBytes`` of each part, I:126-160);
* :meth:`AlonzoBlockBody.typed_txs`: ``abbTxs``, ``Seq.zipWith4 alonzoSegwitTx``
  over the decoded parts (I:248-250, I:294-309).

**Typed parts (m7.1.12b).** A strict decode (a :class:`TxPartDecoders` of the
era, e.g. Conway's ``TX_PARTS`` in :mod:`vibe.cardano.ledger.eras.conway.block_body`)
also keeps each part's decoded value (:attr:`AlonzoBlockBody.abb_tx_values`),
so the body's transactions are Haskell's typed ``Tx TopTx era`` values, built
by the era's ``alonzoSegwitTx`` (:meth:`AlonzoBlockBody.typed_txs`). The
values are not compared: two bodies are equal when their bytes are, as two
memoized ``Tx`` values are.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, TypeVar

from vibe.cardano.binary.decoder import decode_list, decode_map, decode_seq
from vibe.cardano.binary.decoding import Decoder, Version
from vibe.cardano.binary.encoder import Encoder, encode_list, serialize_encoding
from vibe.cardano.ledger.eras.shelley.block_body import (
    RAW_TX_PARTS,
    TxPartDecoders,
    aux_data_seq_decoder,
    different_counts_message,
    hash_seg_wits,
    raw_item,
    serialize_aux_segment,
    serialize_segment,
)

__all__ = [
    "ALONZO_BODY_LIST_LEN",
    "AlignedValidFlagsError",
    "AlonzoBlockBody",
    "AlonzoEraTx",
    "AlonzoSegWitTx",
    "aligned_valid_flags",
    "block_body_size",
    "decode_alonzo_block_body",
    "hash_alonzo_seg_wits",
    "is_valid_range_message",
    "mk_alonzo_block_body",
    "non_validating_indices",
]

ALONZO_BODY_LIST_LEN = 4
"""``listLen _ = 4`` of ``instance EncCBORGroup (AlonzoBlockBody era)`` (I:187)."""


@dataclass(frozen=True, slots=True)
class AlonzoSegWitTx:
    """One transaction of an Alonzo-family body: its parts' original bytes and its validity.

    Attributes:
        body: the transaction body's bytes (``bodyTxL``).
        wits: the witness set's bytes (``witsTxL``).
        is_valid: ``isPhase2ValidTxL == Phase2Valid``.
        aux_data: the auxiliary data's bytes, ``None`` for ``SNothing``.
    """

    body: bytes
    wits: bytes
    is_valid: bool = True
    aux_data: bytes | None = None

    @classmethod
    def from_tx_bytes(cls, tx: bytes) -> AlonzoSegWitTx:
        """Split an Alonzo-family transaction ``[body, wits, is_valid, aux_data / null]``.

        Structural only, as :meth:`SegWitTx.from_tx_bytes
        <vibe.cardano.ledger.eras.shelley.block_body.SegWitTx.from_tx_bytes>`:
        four items, the third a CBOR bool, the parts sliced and never decoded
        (``AlonzoTx`` has the same four fields,
        eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs).

        Raises:
            DecoderError: ``tx`` is not such a list.
        """
        from vibe.cardano.binary.decoder import decode_full, enforce_size
        from vibe.cardano.ledger.eras.shelley.block_body import null_or_raw_item

        def split(d: Decoder) -> AlonzoSegWitTx:
            enforce_size(d, "AlonzoTx", 4)
            body = raw_item(d)
            wits = raw_item(d)
            is_valid = d.decode_bool()
            return cls(body, wits, is_valid, null_or_raw_item(d))

        return decode_full(Version(5), "AlonzoTx", split, tx)


class AlonzoEraTx(Protocol):
    """A typed transaction of an Alonzo-family era, as the body constructor reads it.

    Haskell: the ``AlonzoEraTx era`` lenses the ``AlonzoBlockBody`` pattern uses
    (``bodyTxL``, ``witsTxL``, ``auxDataTxL``, ``isPhase2ValidTxL``; I:126-160).
    :meth:`seg_wit_tx` gives the parts' ``originalBytes`` and the flag; the
    three attributes are the parts themselves.
    """

    @property
    def body(self) -> Any: ...

    @property
    def wits(self) -> Any: ...

    @property
    def aux_data(self) -> Any: ...

    def seg_wit_tx(self) -> AlonzoSegWitTx: ...


_T = TypeVar("_T")


class AlignedValidFlagsError(ValueError):
    """The IsValid indices are in range but not strictly ascending.

    Haskell's ``alignedValidFlags`` then asks ``Seq.replicate`` for a negative
    count, which is an ``error`` call (a crash when the transactions are
    forced), not a decoder failure: the block itself decodes.
    """


def non_validating_indices(txs: Iterable[AlonzoSegWitTx]) -> list[int]:
    """The indices of the ``Phase2Invalid`` transactions, ascending. Haskell: ``nonValidatingIndices`` (I:261-275)."""
    return [i for i, tx in enumerate(txs) if not tx.is_valid]


def aligned_valid_flags(n: int, indices: Sequence[int]) -> list[bool]:
    """``n`` validity flags, false at ``indices``: the inverse of :func:`non_validating_indices`.

    Haskell: ``alignedValidFlags = alignedValidFlags' (-1)`` (I:277-291),
    which replicates ``x - prev - 1`` valid flags before each index ``x``
    and ends with the remaining count.

    Raises:
        AlignedValidFlagsError: a replicate count would be negative (the
            indices are not strictly ascending, or one exceeds ``n - 1``),
            where Haskell's ``Seq.replicate`` calls ``error``.
    """
    flags: list[bool] = []
    prev = -1
    remaining = n
    for x in indices:
        run = x - prev - 1
        if run < 0:
            raise AlignedValidFlagsError(
                f"alignedValidFlags: Seq.replicate {run} (indices {list(indices)})"
            )
        flags.extend([True] * run)
        flags.append(False)
        remaining -= x - prev
        prev = x
    if remaining < 0:
        raise AlignedValidFlagsError(
            f"alignedValidFlags: Seq.replicate {remaining} (indices {list(indices)})"
        )
    flags.extend([True] * remaining)
    return flags


@dataclass(frozen=True, slots=True)
class AlonzoBlockBody:
    """An Alonzo-family block body: its transactions' parts and its four segments' bytes.

    Built only by :func:`mk_alonzo_block_body` or :func:`decode_alonzo_block_body`.
    The parts are stored per segment and the validity flags as the decoded
    IsValid indices, so :meth:`txs` aligns them as Haskell's lazy
    ``Seq.zipWith4 alonzoSegwitTx`` does.

    Haskell: ``data AlonzoBlockBody era = AlonzoBlockBodyInternal`` (I:79-94).

    Attributes:
        abb_tx_bodies: each transaction body's bytes.
        abb_tx_wits: each witness set's bytes.
        abb_tx_aux_data: each transaction's aux-data bytes, ``None`` if absent.
        abb_is_valid_indices: the IsValid segment's indices, in wire order.
        abb_hash: ``abbHash``, :func:`hash_alonzo_seg_wits` of the segments.
        abb_txs_body_bytes: ``abbTxsBodyBytes``.
        abb_txs_wits_bytes: ``abbTxsWitsBytes``.
        abb_txs_aux_data_bytes: ``abbTxsAuxDataBytes``.
        abb_txs_is_valid_bytes: ``abbTxsIsValidBytes``.
        abb_tx_values: each transaction's decoded parts ``(body, wits,
            aux_data or None)``, as the era's :class:`TxPartDecoders` (or
            :meth:`from_txs`) gave them; ``None`` entries for raw slices
            (:data:`RAW_TX_PARTS`). Not compared.
    """

    abb_tx_bodies: tuple[bytes, ...]
    abb_tx_wits: tuple[bytes, ...]
    abb_tx_aux_data: tuple[bytes | None, ...]
    abb_is_valid_indices: tuple[int, ...]
    abb_hash: bytes
    abb_txs_body_bytes: bytes
    abb_txs_wits_bytes: bytes
    abb_txs_aux_data_bytes: bytes
    abb_txs_is_valid_bytes: bytes
    abb_tx_values: tuple[tuple[Any, Any, Any], ...] = field(default=(), compare=False, repr=False)

    @classmethod
    def from_txs(cls, txs: Iterable[AlonzoEraTx], version: Version) -> AlonzoBlockBody:
        """The ``AlonzoBlockBody`` pattern constructor over typed transactions.

        Each segment is built from the parts' ``originalBytes`` (``originalBytes .
        view bodyTxL``, ``witsTxL``, ``auxDataTxL``) and the IsValid segment from
        the flags, exactly as :func:`mk_alonzo_block_body`; the typed parts are
        kept (:attr:`abb_tx_values`), as ``abbTxs = txns``. ``version`` is the
        era's ``eraProtVerLow``.

        Haskell: ``pattern AlonzoBlockBody`` (I:126-160).
        """
        txs = tuple(txs)
        body = mk_alonzo_block_body((t.seg_wit_tx() for t in txs), version)
        return replace(body, abb_tx_values=tuple((t.body, t.wits, t.aux_data) for t in txs))

    def typed_txs(self, seg_wit_tx: Callable[[Any, Any, bool, Any], _T]) -> tuple[_T, ...]:
        """``abbTxs``: the era's typed transactions, built from the decoded parts.

        ``seg_wit_tx(body, wits, is_valid, aux_data_or_None)`` is the era's
        ``alonzoSegwitTx`` (``mkBasicTx body & witsTxL .~ wits & auxDataTxL .~
        aux & isPhase2ValidTxL .~ flag``, I:294-309). The flags are aligned as
        in :meth:`txs`.

        Raises:
            ValueError: the body was decoded with raw slices (no typed parts).
            AlignedValidFlagsError: see :func:`aligned_valid_flags`.
        """
        n = len(self.abb_tx_bodies)
        if len(self.abb_tx_values) != n or any(v[0] is None for v in self.abb_tx_values):
            raise ValueError("this body was decoded without the era's tx part decoders")
        flags = aligned_valid_flags(n, self.abb_is_valid_indices)
        return tuple(
            seg_wit_tx(b, w, v, a) for (b, w, a), v in zip(self.abb_tx_values, flags, strict=True)
        )

    def txs(self) -> tuple[AlonzoSegWitTx, ...]:
        """``abbTxs``: the transactions, with their validity flags aligned.

        Raises:
            AlignedValidFlagsError: see :func:`aligned_valid_flags`.
        """
        flags = aligned_valid_flags(len(self.abb_tx_bodies), self.abb_is_valid_indices)
        return tuple(
            AlonzoSegWitTx(b, w, v, a)
            for b, w, v, a in zip(
                self.abb_tx_bodies, self.abb_tx_wits, flags, self.abb_tx_aux_data, strict=True
            )
        )

    def segments(self) -> tuple[bytes, bytes, bytes, bytes]:
        """The four segments' bytes, in wire order."""
        return (
            self.abb_txs_body_bytes,
            self.abb_txs_wits_bytes,
            self.abb_txs_aux_data_bytes,
            self.abb_txs_is_valid_bytes,
        )

    def enc_cbor_group(self, e: Encoder) -> None:
        """The segments' bytes, verbatim. Haskell: ``encCBORGroup`` (I:182-186)."""
        e.encode_pre_encoded(b"".join(self.segments()))

    @staticmethod
    def list_len() -> int:
        """Haskell: ``listLen _ = 4`` (I:187)."""
        return ALONZO_BODY_LIST_LEN

    @property
    def hash(self) -> bytes:
        """``hashBlockBody = abbHash`` (I:103; ``alonzoBlockBodyHash`` for Babbage and Conway)."""
        return self.abb_hash

    @property
    def size(self) -> int:
        """The body size: the length of :meth:`enc_cbor_group`'s bytes (``blockBodySize``, I:104)."""
        return sum(map(len, self.segments()))


def block_body_size(body: AlonzoBlockBody, version: Version | None = None) -> int:
    """``blockBodySize (ProtVer v _) = BS.length . serialize' v . encCBORGroup`` (I:104).

    The group is pre-encoded bytes, so the version changes nothing.
    """
    return body.size


def hash_alonzo_seg_wits(bodies: bytes, wits: bytes, aux_data: bytes, is_valids: bytes) -> bytes:
    """Haskell: ``hashAlonzoSegWits`` (I:189-210)."""
    return hash_seg_wits(bodies, wits, aux_data, is_valids)


def mk_alonzo_block_body(txs: Iterable[AlonzoSegWitTx], version: Version) -> AlonzoBlockBody:
    """The ``AlonzoBlockBody`` pattern constructor: a body, with all its bytes, from transactions.

    ``version`` is the era's ``eraProtVerLow``. The three Shelley segments
    are built as there; the IsValid segment is ``serialize version $ encCBOR
    (nonValidatingIndices txns)``, a list of ``Int`` (``encodeList``:
    definite up to 23 indices, indefinite above, from version 2).

    Haskell: ``pattern AlonzoBlockBody`` (I:126-160).
    """
    txs = tuple(txs)
    invalid = non_validating_indices(txs)
    bodies = serialize_segment(version, [t.body for t in txs])
    wits = serialize_segment(version, [t.wits for t in txs])
    aux = serialize_aux_segment(version, [t.aux_data for t in txs])
    is_valids = serialize_encoding(version, lambda e: encode_list(e, Encoder.encode_int, invalid))
    return AlonzoBlockBody(
        abb_tx_bodies=tuple(t.body for t in txs),
        abb_tx_wits=tuple(t.wits for t in txs),
        abb_tx_aux_data=tuple(t.aux_data for t in txs),
        abb_is_valid_indices=tuple(invalid),
        abb_hash=hash_alonzo_seg_wits(bodies, wits, aux, is_valids),
        abb_txs_body_bytes=bodies,
        abb_txs_wits_bytes=wits,
        abb_txs_aux_data_bytes=aux,
        abb_txs_is_valid_bytes=is_valids,
    )


def is_valid_range_message(bodies_length: int, indices: Sequence[int]) -> str:
    """Haskell's text for an out-of-range IsValid index (I:233-238).

    ``"Some IsValid index is not in the range: 0 .. " ++ show (bodiesLength -
    1) ++ ", " ++ show isValIdxs``; ``show`` of an ``[Int]`` has no spaces.
    """
    shown = "[" + ",".join(str(i) for i in indices) + "]"
    return f"Some IsValid index is not in the range: 0 .. {bodies_length - 1}, {shown}"


def decode_alonzo_block_body(d: Decoder, parts: TxPartDecoders = RAW_TX_PARTS) -> AlonzoBlockBody:
    """The four segments, each with its original bytes (``withSlice``), in Haskell's order.

    Bodies and witness sets (``decodeSeq``), the aux-data map with its index
    range check, the IsValid list (``decCBOR :: [Int]`` = ``decodeList
    decodeInt``: definite or indefinite from version 2); then the
    body/witness count check; then every IsValid index must be in ``0 ..
    n - 1``.

    Haskell: ``instance DecCBOR (Annotator (AlonzoBlockBody era))`` (I:212-255).

    Raises:
        DecoderErrorDeserialiseFailure: a segment is malformed, an aux-data
            or IsValid index is out of range, or the counts differ (Haskell's texts).
    """
    bodies, bodies_bytes = d.with_slice(lambda d: decode_seq(d, _typed_element(parts.body)))
    wits, wits_bytes = d.with_slice(lambda d: decode_seq(d, _typed_element(parts.wits)))
    n = len(bodies)
    aux, aux_bytes = d.with_slice(lambda d: _decode_aux_data_segment(d, n, parts.aux_data))
    idxs, is_valid_bytes = d.with_slice(lambda d: decode_list(d, lambda d: d.decode_int()))
    if n != len(wits):
        d.fail(different_counts_message(n, len(wits)))
    if not all(0 <= x <= n - 1 for x in idxs):
        d.fail(is_valid_range_message(n, idxs))
    return AlonzoBlockBody(
        abb_tx_bodies=tuple(raw for raw, _ in bodies),
        abb_tx_wits=tuple(raw for raw, _ in wits),
        abb_tx_aux_data=tuple(None if a is None else a[0] for a in aux),
        abb_is_valid_indices=tuple(idxs),
        abb_hash=hash_alonzo_seg_wits(bodies_bytes, wits_bytes, aux_bytes, is_valid_bytes),
        abb_txs_body_bytes=bodies_bytes,
        abb_txs_wits_bytes=wits_bytes,
        abb_txs_aux_data_bytes=aux_bytes,
        abb_txs_is_valid_bytes=is_valid_bytes,
        abb_tx_values=tuple(
            (b, w, None if a is None else a[1])
            for (_, b), (_, w), a in zip(bodies, wits, aux, strict=True)
        ),
    )


def _typed_element(dec: Callable[[Decoder], Any]) -> Callable[[Decoder], tuple[bytes, Any]]:
    """One segment element: its original bytes (``withSlice``) and the part decoder's value."""

    def element(d: Decoder) -> tuple[bytes, Any]:
        value, raw = d.with_slice(dec)
        return raw, value

    return element


def _decode_aux_data_segment(
    d: Decoder, bodies_length: int, aux: Callable[[Decoder], Any]
) -> list[tuple[bytes, Any] | None]:
    """The aux-data map (``decCBOR :: IntMap``, ``decodeInt`` keys) and ``auxDataSeqDecoder``.

    As :func:`~vibe.cardano.ledger.eras.shelley.block_body.decode_aux_data_segment`,
    keeping each value's bytes and decoded value (I:221-223, Shelley I:240-252).
    """
    m = decode_map(d, lambda d: d.decode_int(), _typed_element(aux))
    return aux_data_seq_decoder(d, bodies_length, m)
