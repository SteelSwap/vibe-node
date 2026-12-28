"""The node's TxSubmission2 codec: hard-fork ``GenTxId`` and ``GenTx`` on the wire.

Consensus builds the node-to-node TxSubmission2 codec with the hard-fork
block's ``encodeNodeToNode``/``decodeNodeToNode`` of ``GenTxId`` and
``GenTx`` (ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/
Consensus/Network/NodeToNode.hs:488-493``). At ``CardanoNodeToNodeVersion2``
every era is enabled (``Ouroboros/Consensus/Cardano/Node.hs:288-301``), so
both are an ``NS`` (``dispatchEncoder``/``dispatchDecoder``,
``HardFork/Combinator/Serialisation/SerialiseNodeToNode.hs:153-166``), the
envelope of :mod:`vibe.cardano.serialization.ns`::

    GenTxId  [era, txid]          Shelley-based: the 32-byte TxId hash
             [0, [tag, hash]]     Byron: GenTxId (ByronBlock cfg), tag 0..3
    GenTx    [era, #6.24(tx)]     Shelley-based: CBOR-in-CBOR of the ledger tx
             [0, [tag, payload]]  Byron: the MempoolPayload

The values are the production ``GenTx``/``GenTxId`` of
:mod:`vibe.cardano.serialization.gentx` (m7.1.13, m7.1.15a, m7.1.13b), the type
the node's mempool holds (m7.8.7d): a Shelley-based ``GenTx`` is the era's
ledger transaction, decoded in full at the era's ``eraProtVerLow``
(``fromCBOR``, ``Shelley/Ledger/Mempool.hs:285-290``), with its TxId from the
body's original bytes. A transaction the ledger decoder refuses (a 63-byte
signature, a duplicate map key, trailing bytes in the CBOR-in-CBOR, ...) is a
decode failure of the message: the runner raises ``DecoderFailure`` and the
connection closes, as ``runPeer`` throws ``DecoderFailure`` and the mux takes
the connection down in Haskell (``Driver/Limits.hs:139-141``,
``network-mux Mux.hs:607-621``). The ledger decoders read plutus ``Data``
with ``decodeData``'s rules, so a redeemer or datum holding a bignum over an
indefinite chunked byte string (``decodeBoundedBigInteger``, plutus 261766ad
``plutus-core/plutus-core/src/PlutusCore/Data.hs:232-245``) decodes, and the
other parts are framed as well-formed CBOR (``skip_well_formed``), not with
cborg ``decodeTerm``'s rules (M7.1.12c;
``tests/network/test_txsubmission_bignum_data.py``).

**Byron ``GenTx``.** Byron's ledger codecs are M7.4.27's (DEFER-LOW), so
:func:`vibe.cardano.serialization.gentx.decode_gentx` raises
``ByronBlockNotSupported`` for a Byron ``GenTx`` after its ``enforceSize
"MempoolPayload" 2``. Over node-to-node this module decodes it as far as it
can instead (:func:`_byron_gentx`): the ``MempoolPayload`` envelope, the
payload kept as received, and the id. Haskell decodes a well-formed Byron
``GenTx`` and its Conway mempool rejects it (``matchTx`` gives
``HardForkApplyTxErrWrongEra``, ``HardFork/Combinator/InjectTxs.hs:215-247``),
without a disconnect; vibe's mempool rejects it too. The residual (a 2-item
payload that is not a real Byron transaction passes here where Haskell's full
decoder fails and disconnects; a non-canonical payload hashes to another id)
is held under M7.4.27 (``docs/development/milestones.md``).
"""

from __future__ import annotations

import hashlib

from vibe.cardano.binary.decoding import (
    MIN_VERSION,
    Decoder,
    DecoderErrorSizeMismatch,
    DecoderErrorUnknownTag,
)
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.core_types import TxId
from vibe.cardano.network.txsubmission.codec import TxSubmissionCodec, codec_tx_submission2
from vibe.cardano.serialization.gentx import (
    GenTx,
    GenTxId,
    decode_gentx_in_era,
    decode_gentxid,
    encode_gentx,
    encode_gentxid,
)
from vibe.cardano.serialization.ns import decode_ns

__all__ = ["cardano_codec_tx_submission2", "decode_node_to_node_gentx"]

_HASH_SIZE = 32  # Blake2b-256
_BYRON_MAX_TAG = 3  # MempoolTx, MempoolDlg, MempoolUpdateProposal, MempoolUpdateVote


def _blake2b_256(b: bytes) -> bytes:
    return hashlib.blake2b(b, digest_size=_HASH_SIZE).digest()


def _skip_rest(d: Decoder, n: int | None) -> None:
    if n is None:
        while not d.decode_break_or():
            d.skip_term()  # type: ignore[attr-defined]
    else:
        for _ in range(n):
            d.skip_term()  # type: ignore[attr-defined]


def _byron_payload_id(tag: int, payload: bytes) -> bytes:
    """The id of a Byron ``MempoolPayload``'s payload.

    ``byronIdTx = hashDecoded . aTaTx`` (the transaction of the ``TxAux``,
    its first field); ``recoverCertificateId``, ``recoverUpId`` and
    ``recoverVoteId`` hash the whole payload (ouroboros-consensus 88ae3dbc,
    ``ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Ledger/
    Mempool.hs:272-282``). Haskell hashes the canonical re-encoding
    (``decodeByronGenTx``'s ``canonicalise``, Mempool.hs:346-363); this hashes
    the bytes as received, the same bytes for a canonical payload: the 11.2.4
    oracle's ``gentx`` id of the ``GenTx_Byron`` golden is this one
    (``tests/mempool/test_mempool_gentx.py``).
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
        _skip_rest(d, None if n is None else n - 1)
        return raw

    return _blake2b_256(decode_full(MIN_VERSION, "TxAux", first, payload))


def _byron_gentx(d: Decoder) -> GenTx:
    """A Byron ``GenTx`` as far as vibe can decode it before M7.4.27 (module docstring).

    ``DecCBOR (AMempoolPayload ByteSpan)``: ``enforceSize "MempoolPayload" 2``,
    a ``Word8`` constructor tag (above 3: ``DecoderErrorUnknownTag``), then the
    payload (cardano-ledger 8af7a3a9,
    ``eras/byron/ledger/impl/src/Cardano/Chain/MempoolPayload.hs:84-96``),
    which is kept as received and not decoded further. The value is the
    ``GenTx`` form :class:`~vibe.cardano.serialization.gentx.GenTx` allows for
    Byron: ``tx`` is ``encCBOR`` of the ``AMempoolPayload ByteString``,
    ``[tag, payload]`` (MempoolPayload.hs:71-79), and ``tx_id`` the payload's
    id (:func:`_byron_payload_id`).
    """
    n = d.decode_list_len()
    if n != 2:
        raise DecoderErrorSizeMismatch("MempoolPayload", 2, n)
    tag = d.decode_word8()
    if tag > _BYRON_MAX_TAG:
        raise DecoderErrorUnknownTag("MempoolPayload", tag)
    payload = d.with_slice(lambda x: x.skip_term())[1]  # type: ignore[attr-defined]
    return GenTx(
        CardanoEra.BYRON, TxId(_byron_payload_id(tag, payload)), bytes([0x82, tag]) + payload
    )


def _era_gentx(era_index: int, d: Decoder) -> GenTx:
    if era_index == CardanoEra.BYRON:
        return _byron_gentx(d)
    return decode_gentx_in_era(era_index, d)


def decode_node_to_node_gentx(d: Decoder) -> GenTx:
    """``decodeNodeToNode`` of ``GenTx (CardanoBlock c)`` at ``CardanoNodeToNodeVersion2``.

    ``fmap (HardForkGenTx . OneEraGenTx) .: dispatchDecoder``
    (SerialiseNodeToNode.hs:153-158), ``decodeNS`` (AcrossEras.hs:140-158),
    then the era's ``decodeNodeToNode``: ``fromCBOR`` of the Shelley-based
    ``GenTx`` (:func:`~vibe.cardano.serialization.gentx.decode_gentx_in_era`;
    Shelley/Node/Serialisation.hs:222-226) or ``decodeByronGenTx``
    (Byron/Node/Serialisation.hs:144-146; :func:`_byron_gentx`).
    """
    _, tx = decode_ns(d, _era_gentx)
    return tx


def cardano_codec_tx_submission2() -> TxSubmissionCodec[GenTxId, GenTx]:
    """``cTxSubmission2Codec`` of consensus's ``defaultCodecs`` for the Cardano block.

    Haskell: ``codecTxSubmission2 enc dec enc dec`` with ``enc``/``dec`` the
    ``encodeNodeToNode``/``decodeNodeToNode`` of ``GenTxId`` and ``GenTx``
    (``Ouroboros/Consensus/Network/NodeToNode.hs:488-493``): ``encode_gentxid``
    and ``decode_gentxid`` (Byron's ``[tag, hash]`` included), ``encode_gentx``
    (Haskell's re-encoding) and :func:`decode_node_to_node_gentx`.
    """
    return codec_tx_submission2(
        encode_gentxid, decode_gentxid, encode_gentx, decode_node_to_node_gentx
    )
