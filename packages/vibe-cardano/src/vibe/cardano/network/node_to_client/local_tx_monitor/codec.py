"""The LocalTxMonitor codec: Haskell's tags and shapes, parametric in ``txid``, ``tx`` and ``slot``.

Haskell: ``Ouroboros.Network.Protocol.LocalTxMonitor.Codec.codecLocalTxMonitor``
(vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/
Protocol/LocalTxMonitor/Codec.hs:37-215), and the node's wrapper
``Cardano.Network.Protocol.LocalTxMonitor.Codec.codecLocalTxMonitor``
(vendor/ouroboros-network/cardano-diffusion/protocols/lib/Cardano/Network/
Protocol/LocalTxMonitor/Codec.hs:29-42), which ignores the negotiated
``NodeToClientVersion`` and always uses ``LocalTxMonitor_V2``. Consensus builds
it with ``encodeNodeToClient``/``decodeNodeToClient`` of ``GenTxId``, ``GenTx``
and ``SlotNo`` (vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToClient.hs:224-233).

Wire format (``local-tx-monitor.cddl``)::

    MsgDone              [0]
    MsgAcquire           [1]        (from StIdle)
    MsgAwaitAcquire      [1]        (from StAcquired: same bytes, other state)
    MsgAcquired          [2, slot]
    MsgRelease           [3]
    MsgNextTx            [5]
    MsgReplyNextTx       [6] / [6, tx]
    MsgHasTx             [7, txid]
    MsgReplyHasTx        [8, bool]
    MsgGetSizes          [9]
    MsgReplyGetSizes     [10, [capacity, size, count]]   (each a word32)
    MsgGetMeasures       [11]                            (encoded from V2 only)
    MsgReplyGetMeasures  [12, txCount, {* text => [integer, integer]}]   (V2 only)

The version gates only the encoder; the decoder accepts tags 11 and 12 at any
version (Codec.hs:140-141, 165-169).

:func:`local_tx_monitor_prefix_check` is the ``decode`` in head-by-head form
(:mod:`vibe.core.protocols.cbor_prefix`), so a wrong token fails as it
arrives, as the ``cborg`` decoder does under ``runDecoderWithChannel``
(Driver/Simple.hs:322-336).
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from typing import Generic, TypeVar

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.network.node_to_client._cbor_codec import (
    new_encoder,
    run_decoder,
    unexpected_key,
)
from vibe.cardano.network.node_to_client.local_tx_monitor.type import (
    LocalTxMonitorMessage,
    LocalTxMonitorState,
    LocalTxMonitorVersion,
    MeasureName,
    MempoolMeasures,
    MempoolSizeAndCapacity,
    MsgAcquire,
    MsgAcquired,
    MsgAwaitAcquire,
    MsgDone,
    MsgGetMeasures,
    MsgGetSizes,
    MsgHasTx,
    MsgNextTx,
    MsgRelease,
    MsgReplyGetMeasures,
    MsgReplyGetSizes,
    MsgReplyHasTx,
    MsgReplyNextTx,
    SizeAndCapacity,
    StAcquired,
    StAcquiring,
    State,
    StBusy,
    StBusyKind,
    StDone,
    StIdle,
    state_agency,
    state_name,
)
from vibe.cardano.network.node_to_client.version import NodeToClientVersion
from vibe.core.protocols.agency import Agency, ProtocolError
from vibe.core.protocols.cbor_framing import CborHead
from vibe.core.protocols.cbor_prefix import (
    decode_bool,
    decode_integer,
    decode_list_len,
    decode_map_len,
    decode_string,
    decode_word,
    decode_word32,
    fail,
    skip,
)

__all__ = [
    "LocalTxMonitorCodec",
    "cardano_codec_local_tx_monitor",
    "codec_local_tx_monitor",
    "decode_measure_map",
    "encode_measure_map",
    "local_tx_monitor_prefix_check",
]

TxId = TypeVar("TxId")
Tx = TypeVar("Tx")
Slot = TypeVar("Slot")

_NAME = "codecLocalTxMonitor"
_NEXT_TX = StBusy(StBusyKind.NextTx)
_HAS_TX = StBusy(StBusyKind.HasTx)
_GET_SIZES = StBusy(StBusyKind.GetSizes)
_GET_MEASURES = StBusy(StBusyKind.GetMeasures)


def encode_measure_map(e: Encoder, m: dict[MeasureName, SizeAndCapacity[int]]) -> None:
    """A definite map in ascending key order, each value ``[size, capacity]`` as ``Integer``s.

    Haskell: ``encodeMeasureMap`` (Codec.hs:183-189, ``Map.foldMapWithKey`` walks
    the keys in ascending ``Text`` order, which is Python's ``str`` order: both
    compare code points), ``encodeMeasureName`` (198-199) and
    ``encodeSizeAndCapacity`` (204-208).
    """
    e.encode_map_len(len(m))
    for name in sorted(m):
        sc = m[name]
        e.encode_string(name)
        e.encode_list_len(2)
        e.encode_integer(sc.size)
        e.encode_integer(sc.capacity)


def decode_measure_map(d: Decoder) -> dict[MeasureName, SizeAndCapacity[int]]:
    """A definite map of ``text => [integer, integer]``; a repeated key keeps its last value.

    Haskell: ``decodeMeasureMap`` (Codec.hs:191-196, ``Map.fromList``),
    ``decodeMeasureName`` (201-202) and ``decodeSizeAndCapacity`` (210-215),
    which reads the pair's list length and ignores it.
    """
    n = d.decode_map_len()
    out: dict[MeasureName, SizeAndCapacity[int]] = {}
    for _ in range(n):
        name = MeasureName(d.decode_string())
        d.decode_list_len()  # ``_len``: read and ignored
        size = d.decode_integer()
        capacity = d.decode_integer()
        out[name] = SizeAndCapacity(size=size, capacity=capacity)
    return out


# ---------------------------------------------------------------------------
# Prefix check: the codec's decode, head by head
# ---------------------------------------------------------------------------


def _measure_map(head: CborHead) -> Generator[None, CborHead]:
    """``decodeMeasureMap`` (Codec.hs:191-196) as a prefix check.

    ``decodeMapLen``, then per entry ``decodeMeasureName`` (``decodeString``,
    Codec.hs:201-202) and ``decodeSizeAndCapacity`` (Codec.hs:210-215): a
    list length read and ignored (``_len``), then two ``decodeInteger``.
    """
    for _ in range(decode_map_len(head)):
        decode_string((yield))
        decode_list_len((yield))  # ``_len``: read and ignored
        yield from decode_integer((yield))
        yield from decode_integer((yield))


def _local_tx_monitor_decode(stok: State) -> Generator[None, CborHead]:
    """``decode stok`` of ``codecLocalTxMonitor`` as a prefix check (Codec.hs:115-181).

    ``decodeListLen``, ``decodeWord``, then ``case (stok, len, key)``
    (Codec.hs:120-172); every other combination ``fail``s with ``fmterr``
    (Codec.hs:177-181). The tx id, the transaction and the slot are the
    consensus decoders (``decodeNodeToClient``, NodeToClient.hs:224-233) and
    are passed over; the full decode checks them when the item ends.
    """
    n = decode_list_len((yield))
    key = decode_word((yield))
    match (n, key):
        case (1, 0) | (1, 1) if stok is StIdle:
            return  # MsgDone, MsgAcquire
        case (1, 1) | (1, 3) | (1, 5) | (1, 9) | (1, 11) if stok is StAcquired:
            return  # MsgAwaitAcquire, MsgRelease, MsgNextTx, MsgGetSizes, MsgGetMeasures
        case (2, 7) if stok is StAcquired:  # MsgHasTx
            yield from skip((yield))
            return
        case (2, 2) if stok is StAcquiring:  # MsgAcquired
            yield from skip((yield))
            return
        case (1, 6) if stok == _NEXT_TX:
            return  # MsgReplyNextTx Nothing
        case (2, 6) if stok == _NEXT_TX:  # MsgReplyNextTx (Just tx)
            yield from skip((yield))
            return
        case (2, 8) if stok == _HAS_TX:  # MsgReplyHasTx
            decode_bool((yield))
            return
        case (2, 10) if stok == _GET_SIZES:  # MsgReplyGetSizes (Codec.hs:157-163)
            decode_list_len((yield))  # ``_len``: read and ignored
            decode_word32((yield))
            decode_word32((yield))
            decode_word32((yield))
            return
        case (3, 12) if stok == _GET_MEASURES:  # MsgReplyGetMeasures (Codec.hs:165-169)
            decode_word32((yield))
            yield from _measure_map((yield))
            return
    fail(_fmterr(stok, key, n))


def _fmterr(stok: State, key: int, length: int) -> str:
    """``fmterr`` (Codec.hs:177-181), the text ``unexpected_key`` also writes."""
    shown = "ClientHasAgency" if state_agency(stok) is Agency.Client else "ServerHasAgency"
    return f"{_NAME} ({shown}, {state_name(stok)}) unexpected key ({key}, {length})"


def local_tx_monitor_prefix_check(token: object) -> Generator[None, CborHead] | None:
    """The prefix check for a message awaited in ``token``; ``None`` for ``StDone``.

    ``StDone`` is never awaited (``notActiveState``, Codec.hs:171).
    """
    if not isinstance(token, LocalTxMonitorState | StBusy) or token is StDone:
        return None
    return _local_tx_monitor_decode(token)


class LocalTxMonitorCodec(Generic[TxId, Tx, Slot]):
    """``Codec (LocalTxMonitor txid tx slot) DeserialiseFailure m ByteString``.

    Payload encoders return the CBOR bytes of one value; payload decoders read
    one value from the open decoder.
    """

    __slots__ = (
        "_decode_slot",
        "_decode_tx",
        "_decode_txid",
        "_encode_slot",
        "_encode_tx",
        "_encode_txid",
        "version",
    )

    def __init__(
        self,
        version: LocalTxMonitorVersion,
        encode_txid: Callable[[TxId], bytes],
        decode_txid: Callable[[Decoder], TxId],
        encode_tx: Callable[[Tx], bytes],
        decode_tx: Callable[[Decoder], Tx],
        encode_slot: Callable[[Slot], bytes],
        decode_slot: Callable[[Decoder], Slot],
    ) -> None:
        self.version = version
        self._encode_txid = encode_txid
        self._decode_txid = decode_txid
        self._encode_tx = encode_tx
        self._decode_tx = decode_tx
        self._encode_slot = encode_slot
        self._decode_slot = decode_slot

    @staticmethod
    def prefix_check(token: object) -> Generator[None, CborHead] | None:
        """:func:`local_tx_monitor_prefix_check`, for the driver."""
        return local_tx_monitor_prefix_check(token)

    @property
    def can_handle_measures(self) -> bool:
        """Haskell: ``canHandleMeasures = version >= LocalTxMonitor_V2`` (Codec.hs:57)."""
        return self.version >= LocalTxMonitorVersion.LocalTxMonitor_V2

    def encode(self, msg: LocalTxMonitorMessage) -> bytes:
        """The bytes of ``msg``.

        Haskell: ``encode`` (Codec.hs:59-113).

        Raises:
            ValueError: ``MsgGetMeasures``/``MsgReplyGetMeasures`` below V2
                (Haskell's ``error "encodeFailure: local tx monitor: ..."``), or a
                ``Word32`` field out of range.
        """
        e = new_encoder()
        match msg:
            case MsgDone():
                e.encode_list_len(1)
                e.encode_word(0)
            case MsgAcquire():
                e.encode_list_len(1)
                e.encode_word(1)
            case MsgAwaitAcquire():
                e.encode_list_len(1)
                e.encode_word(1)
            case MsgRelease():
                e.encode_list_len(1)
                e.encode_word(3)
            case MsgNextTx():
                e.encode_list_len(1)
                e.encode_word(5)
            case MsgHasTx(txid=txid):
                e.encode_list_len(2)
                e.encode_word(7)
                e.encode_pre_encoded(self._encode_txid(txid))
            case MsgGetSizes():
                e.encode_list_len(1)
                e.encode_word(9)
            case MsgGetMeasures():
                if not self.can_handle_measures:
                    raise ValueError(_encode_failure("MsgGetMeasures"))
                e.encode_list_len(1)
                e.encode_word(11)
            case MsgAcquired(slot=slot):
                e.encode_list_len(2)
                e.encode_word(2)
                e.encode_pre_encoded(self._encode_slot(slot))
            case MsgReplyNextTx(tx=None):
                e.encode_list_len(1)
                e.encode_word(6)
            case MsgReplyNextTx(tx=tx):
                e.encode_list_len(2)
                e.encode_word(6)
                e.encode_pre_encoded(self._encode_tx(tx))
            case MsgReplyHasTx(has=has):
                e.encode_list_len(2)
                e.encode_word(8)
                e.encode_bool(has)
            case MsgReplyGetSizes(sizes=sz):
                e.encode_list_len(2)
                e.encode_word(10)
                e.encode_list_len(3)
                e.encode_word32(sz.capacity_in_bytes)
                e.encode_word32(sz.size_in_bytes)
                e.encode_word32(sz.number_of_txs)
            case MsgReplyGetMeasures(measures=measures):
                if not self.can_handle_measures:
                    raise ValueError(_encode_failure("MsgReplyGetMeasures"))
                e.encode_list_len(3)
                e.encode_word(12)
                e.encode_word32(measures.tx_count)
                encode_measure_map(e, dict(measures.measures_map))
            case _:
                raise TypeError(f"not a LocalTxMonitor message: {msg!r}")
        return e.result()

    def read(self, stok: State, d: Decoder) -> LocalTxMonitorMessage:
        """Read one message sent in state ``stok`` from ``d``.

        Haskell: ``decode`` (Codec.hs:120-174): ``decodeListLen``, ``decodeWord``,
        then the ``(stok, len, key)`` table.

        Raises:
            ProtocolError: ``stok`` is ``StDone`` (``notActiveState``, Codec.hs:171).
        """
        if stok is StDone:
            raise ProtocolError(f"{_NAME}: StDone is not an active state")
        length = d.decode_list_len()
        key = d.decode_word()
        match (length, key):
            case (1, 0) if stok is StIdle:
                return MsgDone()
            case (1, 1) if stok is StIdle:
                return MsgAcquire()
            case (1, 1) if stok is StAcquired:
                return MsgAwaitAcquire()
            case (1, 3) if stok is StAcquired:
                return MsgRelease()
            case (1, 5) if stok is StAcquired:
                return MsgNextTx()
            case (2, 7) if stok is StAcquired:
                return MsgHasTx(self._decode_txid(d))
            case (1, 9) if stok is StAcquired:
                return MsgGetSizes()
            case (1, 11) if stok is StAcquired:
                return MsgGetMeasures()
            case (2, 2) if stok is StAcquiring:
                return MsgAcquired(self._decode_slot(d))
            case (1, 6) if stok == _NEXT_TX:
                return MsgReplyNextTx(None)
            case (2, 6) if stok == _NEXT_TX:
                return MsgReplyNextTx(self._decode_tx(d))
            case (2, 8) if stok == _HAS_TX:
                return MsgReplyHasTx(d.decode_bool())
            case (2, 10) if stok == _GET_SIZES:
                d.decode_list_len()  # ``_len``: read and ignored (Codec.hs:158)
                capacity = d.decode_word32()
                size = d.decode_word32()
                count = d.decode_word32()
                return MsgReplyGetSizes(MempoolSizeAndCapacity(capacity, size, count))
            case (3, 12) if stok == _GET_MEASURES:
                tx_count = d.decode_word32()
                return MsgReplyGetMeasures(MempoolMeasures(tx_count, decode_measure_map(d)))
        unexpected_key(d, _NAME, state_agency(stok), state_name(stok), key, length)

    def decode(self, stok: State, data: bytes) -> tuple[LocalTxMonitorMessage, bytes]:
        """Decode one message sent in state ``stok``; return it and the bytes after it.

        Raises:
            CodecError: the bytes are not a message of ``stok``.
        """
        if stok is StDone:
            raise ProtocolError(f"{_NAME}: StDone is not an active state")
        return run_decoder(lambda d: self.read(stok, d), data)


def _encode_failure(what: str) -> str:
    # Codec.hs:82-86, 109-113.
    return (
        f"encodeFailure: local tx monitor: {what} is only supported on NodeToClient "
        "versions >= v20"
    )


def codec_local_tx_monitor(
    version: LocalTxMonitorVersion,
    encode_txid: Callable[[TxId], bytes],
    decode_txid: Callable[[Decoder], TxId],
    encode_tx: Callable[[Tx], bytes],
    decode_tx: Callable[[Decoder], Tx],
    encode_slot: Callable[[Slot], bytes],
    decode_slot: Callable[[Decoder], Slot],
) -> LocalTxMonitorCodec[TxId, Tx, Slot]:
    """Haskell: ``Ouroboros.Network.Protocol.LocalTxMonitor.Codec.codecLocalTxMonitor``
    (Codec.hs:37-55).
    """
    return LocalTxMonitorCodec(
        version, encode_txid, decode_txid, encode_tx, decode_tx, encode_slot, decode_slot
    )


def cardano_codec_local_tx_monitor(
    version: NodeToClientVersion,
    encode_txid: Callable[[TxId], bytes],
    decode_txid: Callable[[Decoder], TxId],
    encode_tx: Callable[[Tx], bytes],
    decode_tx: Callable[[Decoder], Tx],
    encode_slot: Callable[[Slot], bytes],
    decode_slot: Callable[[Decoder], Slot],
) -> LocalTxMonitorCodec[TxId, Tx, Slot]:
    """The codec the node runs: ``LocalTxMonitor_V2`` whatever the N2C version.

    Haskell: ``Cardano.Network.Protocol.LocalTxMonitor.Codec.codecLocalTxMonitor
    _version = Codec.codecLocalTxMonitor Codec.LocalTxMonitor_V2``
    (cardano-diffusion/protocols/lib/Cardano/Network/Protocol/LocalTxMonitor/Codec.hs:29-42).
    """
    del version
    return codec_local_tx_monitor(
        LocalTxMonitorVersion.LocalTxMonitor_V2,
        encode_txid,
        decode_txid,
        encode_tx,
        decode_tx,
        encode_slot,
        decode_slot,
    )
