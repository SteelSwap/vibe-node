"""The node's TxSubmission2 codec: hard-fork ``GenTxId`` and ``GenTx`` on the wire.

Consensus builds the node-to-node TxSubmission2 codec with the hard-fork
block's ``encodeNodeToNode``/``decodeNodeToNode`` of ``GenTxId`` and
``GenTx`` (ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/
Consensus/Network/NodeToNode.hs:488-493``). At ``CardanoNodeToNodeVersion2``
every era is enabled (``Ouroboros/Consensus/Cardano/Node.hs:288-301``), so
both are an ``NS`` (``dispatchEncoder``/``dispatchDecoder``,
``HardFork/Combinator/Serialisation/SerialiseNodeToNode.hs:154-166``), the
envelope of :mod:`vibe.cardano.serialization.ns`::

    GenTxId  [era, txid]          Shelley-based: the 32-byte TxId hash
             [0, [tag, hash]]     Byron: GenTxId (ByronBlock cfg), tag 0..3
    GenTx    [era, #6.24(tx)]     Shelley-based: CBOR-in-CBOR of the ledger tx
             [0, [tag, payload]]  Byron: the MempoolPayload

**Interim values.** The ledger ``GenTx``/``GenTxId`` codecs are plan module
m7.1.13 (``vibe.cardano.serialization.gentx``, still stubs), and the era
transaction decoders m7.1.11/m7.1.15. Until they land, the values here keep
each payload's bytes as received and decode only what tx-submission needs:
the envelope, the txid hash, and a transaction's TxId. Everything this module
rejects, Haskell rejects too; Haskell rejects more (any transaction its ledger
decoder refuses), which is recorded in the gap register
(``docs/specs/gaps/miniprotocols_n2n.md``).

A transaction's TxId is the Blake2b-256 of its body's original bytes
(``txIdTx``; for Shelley-based eras the body is the first field of the
transaction array), as ``mkShelleyTx`` computes it when decoding
(``Shelley/Ledger/Mempool.hs:228-230, :285-290``). Byron ids hash the
payload's annotated bytes (``Byron/Ledger/Mempool.hs:262-282``).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from functools import total_ordering

from vibe.cardano.binary.decoding import (
    ERA_PROT_VER_LOW,
    MIN_VERSION,
    Decoder,
    DecoderErrorCustom,
    DecoderErrorSizeMismatch,
    DecoderErrorUnknownTag,
)
from vibe.cardano.consensus.hardfork.cardano.eras import era_name
from vibe.cardano.network.node_to_client._cbor_codec import new_encoder
from vibe.cardano.network.txsubmission.codec import TxSubmissionCodec, codec_tx_submission2
from vibe.cardano.serialization.ns import decode_ns, encode_ns

__all__ = [
    "WireGenTx",
    "WireGenTxId",
    "cardano_codec_tx_submission2",
    "decode_wire_gentx",
    "decode_wire_gentxid",
    "encode_wire_gentx",
    "encode_wire_gentxid",
]

_BYRON = 0
_HASH_SIZE = 32  # Blake2b-256, every era's txid


@total_ordering
@dataclass(frozen=True, slots=True, eq=False)
class WireGenTxId:
    """A hard-fork ``GenTxId`` as tx-submission carries it.

    Equality, ordering and hashing use the 32-byte txid hash only, ignoring
    the era (and Byron's constructor), as Haskell's ``OneEraGenTxId``
    instances do (``HardFork/Combinator/AcrossEras.hs:449-463``); for Cardano
    the order is ``compareCardanoGenTxId``, the hash read as four big-endian
    64-bit words, which is the byte order of the hash
    (``Cardano/CanHardFork/OptimizedTxIdComparison.hs:56-133``). The inbound
    side's maps and sets of txids (``Map.splitAt``, ``Map.keys`` of a
    request) follow this order.

    Attributes:
        era_index: The ``NS`` index (0 = Byron ... 7 = Dijkstra).
        raw_hash: The txid hash (``toRawTxIdHash``).
        byron_tag: Byron's ``GenTxId`` constructor (0 tx, 1 delegation
            certificate, 2 update proposal, 3 update vote); ``None`` otherwise.
    """

    era_index: int
    raw_hash: bytes
    byron_tag: int | None = None

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, WireGenTxId):
            return NotImplemented
        return self.raw_hash == other.raw_hash

    def __lt__(self, other: WireGenTxId) -> bool:
        return self.raw_hash < other.raw_hash

    def __hash__(self) -> int:
        return hash(self.raw_hash)


@dataclass(frozen=True, slots=True)
class WireGenTx:
    """A hard-fork ``GenTx`` as tx-submission carries it, with its id.

    Attributes:
        era_index: The ``NS`` index.
        tx_bytes: Shelley-based eras: the transaction (the bytes inside the
            CBOR-in-CBOR tag). Byron: the ``MempoolPayload``'s payload item.
        tx_id: The transaction's ``GenTxId`` (``txId``).
        byron_tag: Byron's ``MempoolPayload`` constructor; ``None`` otherwise.
    """

    era_index: int
    tx_bytes: bytes
    tx_id: WireGenTxId = field(compare=False)
    byron_tag: int | None = None


def _plain_bytes(d: Decoder) -> bytes:
    """Cborg ``decodeBytes``: a definite byte string at any version."""
    from vibe.cardano.binary.reader import CborReader

    assert isinstance(d, CborReader)
    return CborReader.decode_bytes(d)


def _shelley_txid_hash(d: Decoder, era_index: int) -> bytes:
    """``fromEraCBOR @era`` of a Shelley-based ``TxId``: a ``Hash`` at ``eraProtVerLow``.

    ``DecCBOR (Hash h a) = hashFromPackedBytes <$> decCBOR``, and
    ``DecCBOR (PackedBytes n) = decCBOR >>= packByteString`` (cardano-ledger
    8af7a3a9, ``libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/
    DecCBOR.hs:555-561``): the ledger's ``decodeBytes`` (indefinite strings
    from version 12, so in Dijkstra) and then ``packedBytesSizeGuard``
    (cardano-base ``cardano-crypto-class/src/Cardano/Crypto/PackedBytes/
    Internal.hs:391-405``).
    """
    raw = d.enforce_decoder_version(  # type: ignore[attr-defined]
        ERA_PROT_VER_LOW[era_name(era_index)], lambda x: x.decode_bytes()
    )
    if len(raw) != _HASH_SIZE:
        d.fail(
            f"Number of bytes mismatch. Expected {_HASH_SIZE} number of bytes, but got {len(raw)}"
        )
    return raw


def _byron_hash(d: Decoder) -> bytes:
    """``DecCBOR (AbstractHash algo a)`` (cardano-ledger
    ``eras/byron/crypto/src/Cardano/Crypto/Hashing.hs:155-167``).
    """
    raw = _plain_bytes(d)
    if len(raw) != _HASH_SIZE:
        raise DecoderErrorCustom("AbstractHash", "Bytes not expected length")
    return raw


def _txid_payload(era_index: int, d: Decoder) -> WireGenTxId:
    if era_index == _BYRON:
        # decodeByronGenTxId (Byron/Ledger/Mempool.hs:376-386).
        n = d.decode_list_len()
        if n != 2:
            raise DecoderErrorSizeMismatch("GenTxId (ByronBlock cfg)", 2, n)
        tag = d.decode_word8()
        if tag > 3:
            raise DecoderErrorUnknownTag("GenTxId (ByronBlock cfg)", tag)
        return WireGenTxId(era_index, _byron_hash(d), tag)
    return WireGenTxId(era_index, _shelley_txid_hash(d, era_index))


def decode_wire_gentxid(d: Decoder) -> WireGenTxId:
    """``decodeNodeToNode`` of ``GenTxId (CardanoBlock c)`` at ``CardanoNodeToNodeVersion2``.

    ``decodeNS`` (``HardFork/Combinator/AcrossEras.hs:140-158``), then the
    era's ``decodeNodeToNode``: ``fromEraCBOR @era`` for the Shelley-based
    eras (``Shelley/Node/Serialisation.hs:228-233``), ``decodeByronGenTxId``
    for Byron (``Byron/Node/Serialisation.hs:148-150``).
    """
    return decode_ns(d, _txid_payload)[1]


def encode_wire_gentxid(txid: WireGenTxId) -> bytes:
    """``encodeNodeToNode`` of ``GenTxId``: ``encodeNS`` of ``toEraCBOR`` (the
    hash's bytes) or ``encodeByronGenTxId`` (``Byron/Ledger/Mempool.hs:365-374``).
    """
    e = new_encoder()
    if txid.era_index == _BYRON:
        e.encode_list_len(2)
        e.encode_word8(0 if txid.byron_tag is None else txid.byron_tag)
    e.encode_bytes(txid.raw_hash)
    return encode_ns(txid.era_index, e.result())


def _blake2b_256(b: bytes) -> bytes:
    return hashlib.blake2b(b, digest_size=_HASH_SIZE).digest()


def _shelley_tx_id(era_index: int, tx_bytes: bytes) -> bytes:
    """``txIdTx``: the hash of the transaction body's original bytes.

    The body is the first field of the transaction array in every
    Shelley-based era. The transaction must be one well-formed CBOR array
    with at least one field and nothing after it; the ledger's own decoder
    (m7.1.11/m7.1.15) asks more of it.

    The fields are skipped as well-formed CBOR (RFC 8949 section 3,
    ``skip_well_formed``), not with cborg ``decodeTerm``'s rules
    (``skip_term``). Haskell decodes them with the era's typed decoder
    (``unwrapCBORinCBOR (eraDecoder (runAnnotator <$> decCBOR))``,
    ``Shelley/Ledger/Mempool.hs:285-290``; from Alonzo the ``AlonzoTx``
    decoder, cardano-ledger ``eras/alonzo/impl/src/Cardano/Ledger/Alonzo/
    Tx.hs:587``), which reads redeemers and datums (in the witnesses and in
    a Babbage/Conway body's inline datums) with plutus-core ``decodeData``.
    That takes a bignum over an indefinite chunked byte string
    (``decodeBoundedBigInteger``, plutus 261766ad ``plutus-core/plutus-core/
    src/PlutusCore/Data.hs:232-245``), which is how plutus-core writes an
    integer above 64 bytes and which ``decodeTerm`` refuses ("expected
    integer"). The one form ``skip_well_formed`` refuses and ``decodeTerm``
    takes, ``0xf8 nn`` below 32, no ledger transaction decoder accepts
    (``decodeBool``, ``decodeNull``, ``decodeData`` and the metadata decoder
    read no other simple value), so everything refused here Haskell refuses
    too. For every input both accept the body slice is the same bytes.
    """
    from vibe.cardano.binary.decoder import decode_full

    def body(d: Decoder) -> bytes:
        n = d.decode_list_len_or_indef()
        if n == 0:
            d.fail("a transaction has a body")
        raw = d.with_slice(lambda x: x.skip_well_formed())[1]  # type: ignore[attr-defined]
        if n is None:
            while not d.decode_break_or():
                d.skip_well_formed()  # type: ignore[attr-defined]
        else:
            for _ in range(n - 1):
                d.skip_well_formed()  # type: ignore[attr-defined]
        return raw

    version = ERA_PROT_VER_LOW[era_name(era_index)]
    return _blake2b_256(decode_full(version, "GenTx", body, tx_bytes))


def _byron_payload_id(tag: int, payload: bytes) -> bytes:
    """The id of a Byron ``MempoolPayload``'s payload.

    ``byronIdTx = hashDecoded . aTaTx`` (the transaction of the ``TxAux``,
    its first field); ``recoverCertificateId``, ``recoverUpId`` and
    ``recoverVoteId`` hash the whole payload (``Byron/Ledger/Mempool.hs:272-282``).
    Haskell hashes the canonical re-encoding (``decodeByronGenTx``'s
    ``canonicalise``, Mempool.hs:346-363); this hashes the bytes as received.
    The fields are skipped with ``decodeTerm``'s rules (``skip_term``): no
    Byron decoder reads plutus ``Data``, so no Byron item Haskell accepts
    carries a bignum over indefinite chunks.
    """
    if tag != 0:
        return _blake2b_256(payload)
    from vibe.cardano.binary.decoder import decode_full

    def first(d: Decoder) -> bytes:
        n = d.decode_list_len_or_indef()
        if n == 0:
            d.fail("a TxAux has a transaction")
        raw = d.with_slice(lambda x: x.skip_term())[1]  # type: ignore[attr-defined]
        if n is None:
            while not d.decode_break_or():
                d.skip_term()  # type: ignore[attr-defined]
        else:
            for _ in range(n - 1):
                d.skip_term()  # type: ignore[attr-defined]
        return raw

    return _blake2b_256(decode_full(MIN_VERSION, "TxAux", first, payload))


def _tx_payload(era_index: int, d: Decoder) -> WireGenTx:
    if era_index == _BYRON:
        # DecCBOR (AMempoolPayload ByteSpan) (cardano-ledger
        # eras/byron/ledger/impl/src/Cardano/Chain/MempoolPayload.hs:87-96).
        n = d.decode_list_len()
        if n != 2:
            raise DecoderErrorSizeMismatch("MempoolPayload", 2, n)
        tag = d.decode_word8()
        if tag > 3:
            raise DecoderErrorUnknownTag("MempoolPayload", tag)
        payload = d.with_slice(lambda x: x.skip_term())[1]  # type: ignore[attr-defined]
        tx_id = WireGenTxId(era_index, _byron_payload_id(tag, payload), tag)
        return WireGenTx(era_index, payload, tx_id, tag)
    from vibe.cardano.serialization.cardano_block import decode_serialised

    tx_bytes = decode_serialised(d)
    tx_id = WireGenTxId(era_index, _shelley_tx_id(era_index, tx_bytes))
    return WireGenTx(era_index, tx_bytes, tx_id)


def decode_wire_gentx(d: Decoder) -> WireGenTx:
    """``decodeNodeToNode`` of ``GenTx (CardanoBlock c)`` at ``CardanoNodeToNodeVersion2``.

    ``decodeNS``, then for a Shelley-based era ``unwrapCBORinCBOR`` of the
    ledger transaction (``Shelley/Ledger/Mempool.hs:285-290``; tag 24 and a
    definite byte string, ``Ouroboros/Network/Block.hs:465-504``), for Byron
    ``decodeByronGenTx`` (``Byron/Ledger/Mempool.hs:346-363``). The ledger
    transaction itself is not decoded (see the module docstring).
    """
    return decode_ns(d, _tx_payload)[1]


def encode_wire_gentx(tx: WireGenTx) -> bytes:
    """``encodeNodeToNode`` of ``GenTx``: ``encodeNS`` of ``wrapCBORinCBOR``
    of the transaction (``Shelley/Ledger/Mempool.hs:280-283``), or of the
    Byron ``MempoolPayload`` (``Chain/MempoolPayload.hs:73-83``).
    """
    e = new_encoder()
    if tx.era_index == _BYRON:
        e.encode_list_len(2)
        e.encode_word8(0 if tx.byron_tag is None else tx.byron_tag)
        e.encode_pre_encoded(tx.tx_bytes)
    else:
        e.encode_tag(24)
        e.encode_bytes(tx.tx_bytes)
    return encode_ns(tx.era_index, e.result())


def cardano_codec_tx_submission2() -> TxSubmissionCodec[WireGenTxId, WireGenTx]:
    """``cTxSubmission2Codec`` of consensus's ``defaultCodecs`` for the Cardano block.

    Haskell: ``codecTxSubmission2 enc dec enc dec`` with ``enc``/``dec`` the
    ``encodeNodeToNode``/``decodeNodeToNode`` of ``GenTxId`` and ``GenTx``
    (``Ouroboros/Consensus/Network/NodeToNode.hs:488-493``).
    """
    return codec_tx_submission2(
        encode_wire_gentxid, decode_wire_gentxid, encode_wire_gentx, decode_wire_gentx
    )
