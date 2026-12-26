"""The LocalTxSubmission codec: Haskell's tags and shapes, parametric in ``tx`` and ``reject``.

Haskell: ``Ouroboros.Network.Protocol.LocalTxSubmission.Codec.codecLocalTxSubmission``
(vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/
Protocol/LocalTxSubmission/Codec.hs:241-292), which is ``mkCodecCborLazyBS``
over ``encodeLocalTxSubmission`` (Codec.hs:101-128) and
``decodeLocalTxSubmission`` (Codec.hs:131-175). The node builds it in
``Ouroboros.Consensus.Network.NodeToClient.defaultCodecs`` with
``encodeNodeToClient``/``decodeNodeToClient`` of ``GenTx`` and ``ApplyTxErr``
(vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/
Ouroboros/Consensus/Network/NodeToClient.hs:209-214).

Wire format (``local-tx-submission.cddl``)::

    MsgSubmitTx  [0, tx]
    MsgAcceptTx  [1]
    MsgRejectTx  [2, reject]
    MsgDone      [3]

The annotated variant (``anncodecLocalTxSubmission``, Codec.hs:42-98, which
keeps each tx's bytes) is not ported: the node's N2C server uses the plain
codec.

:func:`local_tx_submission_prefix_check` is ``decodeLocalTxSubmission`` in
head-by-head form (:mod:`vibe.core.protocols.cbor_prefix`): the driver feeds
it every item head as it arrives, so a wrong key fails at once, as the
``cborg`` decoder does under ``runDecoderWithChannel``
(Driver/Simple.hs:322-336), and not when the item ends.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from typing import Generic, TypeVar

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.network.node_to_client._cbor_codec import (
    new_encoder,
    run_decoder,
    unexpected_key,
)
from vibe.cardano.network.node_to_client.local_tx_submission.type import (
    LocalTxSubmissionMessage,
    LocalTxSubmissionState,
    MsgAcceptTx,
    MsgDone,
    MsgRejectTx,
    MsgSubmitTx,
    StBusy,
    StDone,
    StIdle,
    state_agency,
)
from vibe.core.protocols.agency import Agency, ProtocolError
from vibe.core.protocols.cbor_framing import CborHead
from vibe.core.protocols.cbor_prefix import decode_list_len, decode_word, fail, skip

__all__ = [
    "LocalTxSubmissionCodec",
    "codec_local_tx_submission",
    "local_tx_submission_prefix_check",
]

Tx = TypeVar("Tx")
Reject = TypeVar("Reject")

_NAME = "codecLocalTxSubmission"


# ---------------------------------------------------------------------------
# Prefix check: decodeLocalTxSubmission, head by head
# ---------------------------------------------------------------------------


def _local_tx_submission_decode(stok: LocalTxSubmissionState) -> Generator[None, CborHead]:
    """``decodeLocalTxSubmission ... stok`` as a prefix check (Codec.hs:131-175).

    ``decodeListLen``, ``decodeWord``, then ``case (stok, len, key)``
    (Codec.hs:150-169); every other combination ``fail``s with ``fmterr``
    (Codec.hs:171-175). The ``GenTx`` and the ``ApplyTxErr`` are the consensus
    decoders (``decodeNodeToClient``, NodeToClient.hs:209-213) and are passed
    over; the full decode checks them when the item ends.
    """
    n = decode_list_len((yield))
    key = decode_word((yield))
    if stok is StIdle and (n, key) == (2, 0):  # MsgSubmitTx
        yield from skip((yield))
        return
    if stok is StBusy and (n, key) == (1, 1):
        return  # MsgAcceptTx
    if stok is StBusy and (n, key) == (2, 2):  # MsgRejectTx
        yield from skip((yield))
        return
    if stok is StIdle and (n, key) == (1, 3):
        return  # MsgDone
    fail(_fmterr(stok, key, n))


def _fmterr(stok: LocalTxSubmissionState, key: int, length: int) -> str:
    """``fmterr`` (Codec.hs:171-175), the text ``unexpected_key`` also writes."""
    shown = "ClientHasAgency" if state_agency(stok) is Agency.Client else "ServerHasAgency"
    return f"{_NAME} ({shown}, {stok.value}) unexpected key ({key}, {length})"


def local_tx_submission_prefix_check(token: object) -> Generator[None, CborHead] | None:
    """The prefix check for a message awaited in ``token``; ``None`` for ``StDone``.

    ``StDone`` is never awaited (``notActiveState``, Codec.hs:167).
    """
    if not isinstance(token, LocalTxSubmissionState) or token is StDone:
        return None
    return _local_tx_submission_decode(token)


class LocalTxSubmissionCodec(Generic[Tx, Reject]):
    """``Codec (LocalTxSubmission tx reject) DeserialiseFailure m ByteString``.

    Payload encoders return the CBOR bytes of one value; payload decoders read
    one value from the open decoder (Haskell's ``tx -> Encoding`` and
    ``forall s. Decoder s tx``).
    """

    __slots__ = ("_decode_reject", "_decode_tx", "_encode_reject", "_encode_tx")

    def __init__(
        self,
        encode_tx: Callable[[Tx], bytes],
        decode_tx: Callable[[Decoder], Tx],
        encode_reject: Callable[[Reject], bytes],
        decode_reject: Callable[[Decoder], Reject],
    ) -> None:
        self._encode_tx = encode_tx
        self._decode_tx = decode_tx
        self._encode_reject = encode_reject
        self._decode_reject = decode_reject

    @staticmethod
    def prefix_check(token: object) -> Generator[None, CborHead] | None:
        """:func:`local_tx_submission_prefix_check`, for the driver."""
        return local_tx_submission_prefix_check(token)

    def encode(self, msg: LocalTxSubmissionMessage) -> bytes:
        """The bytes of ``msg``.

        Haskell: ``encodeLocalTxSubmission`` (Codec.hs:107-128).
        """
        e = new_encoder()
        match msg:
            case MsgSubmitTx(tx=tx):
                e.encode_list_len(2)
                e.encode_word(0)
                e.encode_pre_encoded(self._encode_tx(tx))
            case MsgAcceptTx():
                e.encode_list_len(1)
                e.encode_word(1)
            case MsgRejectTx(reject=reject):
                e.encode_list_len(2)
                e.encode_word(2)
                e.encode_pre_encoded(self._encode_reject(reject))
            case MsgDone():
                e.encode_list_len(1)
                e.encode_word(3)
            case _:
                raise TypeError(f"not a LocalTxSubmission message: {msg!r}")
        return e.result()

    def read(self, stok: LocalTxSubmissionState, d: Decoder) -> LocalTxSubmissionMessage:
        """Read one message sent in state ``stok`` from ``d``.

        Haskell: ``decodeLocalTxSubmission`` (Codec.hs:148-169): the list
        length and the key are read first (``decodeListLen``, ``decodeWord``),
        then matched with the state.

        Raises:
            ProtocolError: ``stok`` is ``StDone`` (``notActiveState``, Codec.hs:167).
        """
        if stok is StDone:
            raise ProtocolError(f"{_NAME}: StDone is not an active state")
        length = d.decode_list_len()
        key = d.decode_word()
        if stok is StIdle and length == 2 and key == 0:
            return MsgSubmitTx(self._decode_tx(d))
        if stok is StBusy and length == 1 and key == 1:
            return MsgAcceptTx()
        if stok is StBusy and length == 2 and key == 2:
            return MsgRejectTx(self._decode_reject(d))
        if stok is StIdle and length == 1 and key == 3:
            return MsgDone()
        unexpected_key(d, _NAME, state_agency(stok), stok.value, key, length)

    def decode(
        self, stok: LocalTxSubmissionState, data: bytes
    ) -> tuple[LocalTxSubmissionMessage, bytes]:
        """Decode one message sent in state ``stok``; return it and the bytes after it.

        Raises:
            CodecError: the bytes are not a message of ``stok`` (Haskell's
                ``DeserialiseFailure``).
        """
        if stok is StDone:
            raise ProtocolError(f"{_NAME}: StDone is not an active state")
        return run_decoder(lambda d: self.read(stok, d), data)


def codec_local_tx_submission(
    encode_tx: Callable[[Tx], bytes],
    decode_tx: Callable[[Decoder], Tx],
    encode_reject: Callable[[Reject], bytes],
    decode_reject: Callable[[Decoder], Reject],
) -> LocalTxSubmissionCodec[Tx, Reject]:
    """Haskell: ``codecLocalTxSubmission encodeTx decodeTx encodeReject decodeReject``
    (Codec.hs:241-292).
    """
    return LocalTxSubmissionCodec(encode_tx, decode_tx, encode_reject, decode_reject)
