"""The LocalStateQuery codec: Haskell's tags and shapes, parametric in point, query and result.

Haskell: ``Ouroboros.Network.Protocol.LocalStateQuery.Codec.codecLocalStateQuery``
(vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/
Protocol/LocalStateQuery/Codec.hs:41-213), a stateful codec
(``Stateful.mkCodecCborLazyBS``), and the node's wrapper
``Cardano.Network.Protocol.LocalStateQuery.Codec.codecLocalStateQuery``
(vendor/ouroboros-network/cardano-diffusion/protocols/lib/Cardano/Network/
Protocol/LocalStateQuery/Codec.hs:28-43), which ignores the negotiated
``NodeToClientVersion`` and always uses ``LocalStateQuery_V2``. Consensus builds
it with ``encodePoint (encodeRawHash p)``, ``queryEncodeNodeToClient`` and
``encodeResult`` (vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToClient.hs:215-223).

Wire format (``local-state-query.cddl``)::

    MsgAcquire    [0, point] (SpecificPoint) / [8] (VolatileTip) / [10] (ImmutableTip)
    MsgAcquired   [1]
    MsgFailure    [2, 0 (PointTooOld) / 1 (PointNotOnChain)]
    MsgQuery      [3, query]
    MsgResult     [4, result]
    MsgRelease    [5]
    MsgReAcquire  [6, point] / [9] / [11]
    MsgDone       [7]

:func:`local_state_query_prefix_check` is the ``decode`` in head-by-head form
(:mod:`vibe.core.protocols.cbor_prefix`), so a wrong token fails as it
arrives, as the ``cborg`` decoder does under the stateful
``runDecoderWithChannel`` (Driver/Stateful.hs:166-180).
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from typing import Generic, TypeVar, cast

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.network.block_prefix import decode_point
from vibe.cardano.network.node_to_client._cbor_codec import (
    new_encoder,
    run_decoder,
    unexpected_key,
)
from vibe.cardano.network.node_to_client.local_state_query.type import (
    IMMUTABLE_TIP,
    VOLATILE_TIP,
    AcquireFailure,
    ImmutableTip,
    LocalStateQueryMessage,
    LocalStateQueryState,
    LocalStateQueryVersion,
    MsgAcquire,
    MsgAcquired,
    MsgDone,
    MsgFailure,
    MsgQuery,
    MsgReAcquire,
    MsgRelease,
    MsgResult,
    SpecificPoint,
    StAcquired,
    StAcquiring,
    State,
    StateQuerying,
    StDone,
    StIdle,
    StQuerying,
    Target,
    VolatileTip,
    state_agency,
)
from vibe.cardano.network.node_to_client.version import NodeToClientVersion
from vibe.core.protocols.agency import Agency, ProtocolError
from vibe.core.protocols.cbor_framing import CborHead
from vibe.core.protocols.cbor_prefix import decode_list_len, decode_word, decode_word8, fail, skip

__all__ = [
    "LocalStateQueryCodec",
    "cardano_codec_local_state_query",
    "codec_local_state_query",
    "decode_failure",
    "encode_failure",
    "local_state_query_prefix_check",
]

P = TypeVar("P")
Q = TypeVar("Q")
R = TypeVar("R")

_NAME = "codecLocalStateQuery"


def encode_failure(e: Encoder, failure: AcquireFailure) -> None:
    """Haskell: ``encodeFailure`` (Codec.hs:63-65): ``encodeWord8`` 0 or 1."""
    e.encode_word8(int(failure))


def decode_failure(d: Decoder) -> AcquireFailure:
    """Haskell: ``decodeFailure`` (Codec.hs:67-73): ``decodeWord8``, then 0 or 1."""
    tag = d.decode_word8()
    if tag == 0:
        return AcquireFailure.AcquireFailurePointTooOld
    if tag == 1:
        return AcquireFailure.AcquireFailurePointNotOnChain
    d.fail(f"decodeFailure: invalid tag {tag}")


# ---------------------------------------------------------------------------
# Prefix check: the codec's decode, head by head
# ---------------------------------------------------------------------------


def _decode_failure(head: CborHead) -> None:
    """``decodeFailure`` (Codec.hs:67-73) as a prefix check: ``decodeWord8``, then 0 or 1."""
    tag = decode_word8(head)
    if tag not in (0, 1):
        fail(f"decodeFailure: invalid tag {tag}")


def _local_state_query_decode(stok: LocalStateQueryState) -> Generator[None, CborHead]:
    """``decode stok f`` of ``codecLocalStateQuery`` as a prefix check (Codec.hs:143-213).

    ``decodeListLen``, ``decodeWord``, then ``case (stok, f, len, key)``
    (Codec.hs:148-206); every other combination ``fail``s with ``fmterr``
    (Codec.hs:192-201, 209-213). ``f`` is not needed: ``SingQuerying`` comes
    with ``StateQuerying query`` at run time (Type.hs:266-280). Points are
    ``decodePoint`` (:func:`vibe.cardano.network.block_prefix.decode_point`,
    Block.hs:417-428). The query and the result are the consensus decoders
    (``queryDecodeNodeToClient`` and ``decodeResult``, NodeToClient.hs:215-223)
    and are passed over; the full decode checks them when the item ends.
    """
    n = decode_list_len((yield))
    key = decode_word((yield))
    match (n, key):
        case (2, 0) if stok is StIdle:  # MsgAcquire (SpecificPoint pt)
            yield from decode_point((yield))
            return
        case (1, 8) | (1, 10) | (1, 7) if stok is StIdle:
            return  # MsgAcquire VolatileTip / ImmutableTip, MsgDone
        case (1, 1) if stok is StAcquiring:
            return  # MsgAcquired
        case (2, 2) if stok is StAcquiring:  # MsgFailure
            _decode_failure((yield))
            return
        case (2, 3) if stok is StAcquired:  # MsgQuery
            yield from skip((yield))
            return
        case (2, 4) if stok is StQuerying:  # MsgResult
            yield from skip((yield))
            return
        case (1, 5) | (1, 9) | (1, 11) if stok is StAcquired:
            return  # MsgRelease, MsgReAcquire VolatileTip / ImmutableTip
        case (2, 6) if stok is StAcquired:  # MsgReAcquire (SpecificPoint pt)
            yield from decode_point((yield))
            return
    fail(_fmterr(stok, key, n))


def _fmterr(stok: LocalStateQueryState, key: int, length: int) -> str:
    """``fmterr`` (Codec.hs:209-213), the text ``unexpected_key`` also writes."""
    shown = "ClientHasAgency" if state_agency(stok) is Agency.Client else "ServerHasAgency"
    return f"{_NAME} ({shown}, {stok.value}) unexpected key ({key}, {length})"


def local_state_query_prefix_check(token: object) -> Generator[None, CborHead] | None:
    """The prefix check for a message awaited in ``token``; ``None`` for ``StDone``.

    ``StDone`` is never awaited (``notActiveState``, Codec.hs:206).
    """
    if not isinstance(token, LocalStateQueryState) or token is StDone:
        return None
    return _local_state_query_decode(token)


class LocalStateQueryCodec(Generic[P, Q, R]):
    """``Stateful.Codec (LocalStateQuery block point query) DeserialiseFailure State m ByteString``.

    ``encode_result`` and ``decode_result`` take the outstanding query first, as
    Haskell's ``query result -> result -> Encoding`` and
    ``query result -> Decoder s result`` do.
    """

    __slots__ = (
        "_decode_point",
        "_decode_query",
        "_decode_result",
        "_encode_point",
        "_encode_query",
        "_encode_result",
        "version",
    )

    def __init__(
        self,
        version: LocalStateQueryVersion,
        encode_point: Callable[[P], bytes],
        decode_point: Callable[[Decoder], P],
        encode_query: Callable[[Q], bytes],
        decode_query: Callable[[Decoder], Q],
        encode_result: Callable[[Q, R], bytes],
        decode_result: Callable[[Q, Decoder], R],
    ) -> None:
        self.version = version
        self._encode_point = encode_point
        self._decode_point = decode_point
        self._encode_query = encode_query
        self._decode_query = decode_query
        self._encode_result = encode_result
        self._decode_result = decode_result

    @staticmethod
    def prefix_check(token: object) -> Generator[None, CborHead] | None:
        """:func:`local_state_query_prefix_check`, for the driver."""
        return local_state_query_prefix_check(token)

    def _encode_target(
        self, e: Encoder, target: Target, point_key: int, tip_keys: tuple[int, int]
    ) -> None:
        match target:
            case SpecificPoint(point=pt):
                e.encode_list_len(2)
                e.encode_word(point_key)
                e.encode_pre_encoded(self._encode_point(pt))
            case VolatileTip():
                e.encode_list_len(1)
                e.encode_word(tip_keys[0])
            case ImmutableTip():
                # ``| canAcquireImmutable`` (Codec.hs:89-96, 130-137): always true,
                # ``LocalStateQuery_V2`` being the only version (Type.hs:282).
                e.encode_list_len(1)
                e.encode_word(tip_keys[1])
            case _:
                raise TypeError(f"not a Target: {target!r}")

    def encode(self, f: State, msg: LocalStateQueryMessage) -> bytes:
        """The bytes of ``msg``, sent in protocol state ``f``.

        Haskell: ``encode`` (Codec.hs:75-141). Only ``MsgResult`` looks at ``f``:
        its encoder needs the query being answered (``StateQuerying query``).

        Raises:
            ValueError: ``MsgResult`` outside ``StateQuerying`` (Haskell's types
                rule that out).
        """
        e = new_encoder()
        match msg:
            case MsgAcquire(target=target):
                self._encode_target(e, target, 0, (8, 10))
            case MsgAcquired():
                e.encode_list_len(1)
                e.encode_word(1)
            case MsgFailure(failure=failure):
                e.encode_list_len(2)
                e.encode_word(2)
                encode_failure(e, failure)
            case MsgQuery(query=query):
                e.encode_list_len(2)
                e.encode_word(3)
                e.encode_pre_encoded(self._encode_query(query))
            case MsgResult(result=result):
                if not isinstance(f, StateQuerying):
                    raise ValueError(
                        f"{_NAME}: MsgResult is sent only in StateQuerying, not {f!r}"
                    )
                e.encode_list_len(2)
                e.encode_word(4)
                e.encode_pre_encoded(self._encode_result(cast(Q, f.query), result))
            case MsgRelease():
                e.encode_list_len(1)
                e.encode_word(5)
            case MsgReAcquire(target=target):
                self._encode_target(e, target, 6, (9, 11))
            case MsgDone():
                e.encode_list_len(1)
                e.encode_word(7)
            case _:
                raise TypeError(f"not a LocalStateQuery message: {msg!r}")
        return e.result()

    def read(self, stok: LocalStateQueryState, f: State, d: Decoder) -> LocalStateQueryMessage:
        """Read one message sent in state ``stok`` (protocol state ``f``) from ``d``.

        Haskell: ``decode`` (Codec.hs:143-206): ``decodeListLen``, ``decodeWord``,
        then the ``(stok, f, len, key)`` table; ``MsgResult`` decodes only with
        ``StateQuerying query``, whose query its decoder gets.

        Raises:
            ProtocolError: ``stok`` is ``StDone`` (``notActiveState``, Codec.hs:206).
        """
        if stok is StDone:
            raise ProtocolError(f"{_NAME}: StDone is not an active state")
        length = d.decode_list_len()
        key = d.decode_word()
        match (length, key):
            case (2, 0) if stok is StIdle:
                return MsgAcquire(SpecificPoint(self._decode_point(d)))
            case (1, 8) if stok is StIdle:
                return MsgAcquire(VOLATILE_TIP)
            case (1, 10) if stok is StIdle:
                return MsgAcquire(IMMUTABLE_TIP)
            case (1, 1) if stok is StAcquiring:
                return MsgAcquired()
            case (2, 2) if stok is StAcquiring:
                return MsgFailure(decode_failure(d))
            case (2, 3) if stok is StAcquired:
                return MsgQuery(self._decode_query(d))
            case (2, 4) if stok is StQuerying and isinstance(f, StateQuerying):
                return MsgResult(self._decode_result(cast(Q, f.query), d))
            case (1, 5) if stok is StAcquired:
                return MsgRelease()
            case (2, 6) if stok is StAcquired:
                return MsgReAcquire(SpecificPoint(self._decode_point(d)))
            case (1, 9) if stok is StAcquired:
                return MsgReAcquire(VOLATILE_TIP)
            case (1, 11) if stok is StAcquired:
                return MsgReAcquire(IMMUTABLE_TIP)
            case (1, 7) if stok is StIdle:
                return MsgDone()
        unexpected_key(d, _NAME, state_agency(stok), stok.value, key, length)

    def decode(
        self, stok: LocalStateQueryState, f: State, data: bytes
    ) -> tuple[LocalStateQueryMessage, bytes]:
        """Decode one message sent in state ``stok``; return it and the bytes after it.

        Raises:
            CodecError: the bytes are not a message of ``stok``.
        """
        if stok is StDone:
            raise ProtocolError(f"{_NAME}: StDone is not an active state")
        return run_decoder(lambda d: self.read(stok, f, d), data)


def codec_local_state_query(
    version: LocalStateQueryVersion,
    encode_point: Callable[[P], bytes],
    decode_point: Callable[[Decoder], P],
    encode_query: Callable[[Q], bytes],
    decode_query: Callable[[Decoder], Q],
    encode_result: Callable[[Q, R], bytes],
    decode_result: Callable[[Q, Decoder], R],
) -> LocalStateQueryCodec[P, Q, R]:
    """Haskell: ``Ouroboros.Network.Protocol.LocalStateQuery.Codec.codecLocalStateQuery``
    (Codec.hs:41-59).
    """
    return LocalStateQueryCodec(
        version,
        encode_point,
        decode_point,
        encode_query,
        decode_query,
        encode_result,
        decode_result,
    )


def cardano_codec_local_state_query(
    version: NodeToClientVersion,
    encode_point: Callable[[P], bytes],
    decode_point: Callable[[Decoder], P],
    encode_query: Callable[[Q], bytes],
    decode_query: Callable[[Decoder], Q],
    encode_result: Callable[[Q, R], bytes],
    decode_result: Callable[[Q, Decoder], R],
) -> LocalStateQueryCodec[P, Q, R]:
    """The codec the node runs: ``LocalStateQuery_V2`` whatever the N2C version.

    Haskell: ``Cardano.Network.Protocol.LocalStateQuery.Codec.codecLocalStateQuery
    _version = Codec.codecLocalStateQuery Codec.LocalStateQuery_V2``
    (cardano-diffusion/protocols/lib/Cardano/Network/Protocol/LocalStateQuery/Codec.hs:28-43).
    """
    del version
    return codec_local_state_query(
        LocalStateQueryVersion.LocalStateQuery_V2,
        encode_point,
        decode_point,
        encode_query,
        decode_query,
        encode_result,
        decode_result,
    )
