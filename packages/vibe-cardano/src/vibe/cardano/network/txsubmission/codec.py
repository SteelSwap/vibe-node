"""The TxSubmission2 mini-protocol: states, messages, limits and codec.

One module for Haskell's ``Ouroboros.Network.Protocol.TxSubmission2.Type``
and ``Ouroboros.Network.Protocol.TxSubmission2.Codec`` (ouroboros-network
f4bf3dd0, ``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/
TxSubmission2/{Type,Codec}.hs``; ``Type.hs`` and ``Codec.hs`` below). The
protocol is parameterised over the transaction id ``txid`` and the
transaction ``tx``: the codec takes their encoders and decoders, as
``codecTxSubmission2`` does (Codec.hs:240-256). The node's instance, with
the hard-fork ``GenTxId``/``GenTx``, is
:func:`vibe.cardano.network.txsubmission.cardano_codec.cardano_codec_tx_submission2`.

.. code-block:: text

    StInit  --MsgInit-->          StIdle
    StIdle  --MsgRequestTxIds-->  StTxIds Blocking | StTxIds NonBlocking
    StTxIds --MsgReplyTxIds-->    StIdle
    StTxIds Blocking --MsgDone--> StDone
    StIdle  --MsgRequestTxs-->    StTxs
    StTxs   --MsgReplyTxs-->      StIdle

The client (outbound, the side with transactions) has agency in ``StInit``,
``StTxIds`` and ``StTxs``; the server (inbound) in ``StIdle``
(``StateAgency``, Type.hs:291-295). ``StTxIds`` is one Python state; its two
Haskell state tokens (``SingTxIds SingBlocking``/``SingNonBlocking``) are
recovered from the ``MsgRequestTxIds`` that led to it
(:meth:`TxSubmissionProtocol.state_token`), and the limits and the decoder
are keyed by token.

Wire format (``encodeTxSubmission2``, Codec.hs:303-360; the lists are
indefinite-length and the decoder accepts nothing else, Codec.hs:407-436)::

    MsgInit          [6]
    MsgRequestTxIds  [0, blocking: bool, ack: word16, req: word16]
    MsgReplyTxIds    [1, [_ [txid, size: word32], ...]]
    MsgRequestTxs    [2, [_ txid, ...]]
    MsgReplyTxs      [3, [_ tx, ...]]
    MsgDone          [4]
"""

from __future__ import annotations

import enum
import logging
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any, ClassVar, Generic, TypeVar

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.network.node_to_client._cbor_codec import (
    new_encoder,
    run_decoder,
    unexpected_key,
)
from vibe.core.protocols.agency import Agency, Protocol, ProtocolError
from vibe.core.protocols.cbor_framing import CborHead
from vibe.core.protocols.cbor_prefix import (
    decode_bool,
    decode_list_len,
    decode_list_len_indef,
    decode_list_len_of,
    decode_sequence_len_indef,
    decode_word,
    decode_word16,
    decode_word32,
    fail,
    skip,
)
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import (
    LARGE_BYTE_LIMIT,
    SHORT_WAIT,
    SMALL_BYTE_LIMIT,
    WAIT_FOREVER,
    ProtocolSizeLimits,
    ProtocolTimeLimits,
)

__all__ = [
    "TX_SUBMISSION_N2N_ID",
    "TX_SUBMISSION_SIZE_LIMITS",
    "TX_SUBMISSION_TIME_LIMITS",
    "MsgDone",
    "MsgInit",
    "MsgReplyTxIds",
    "MsgReplyTxs",
    "MsgRequestTxIds",
    "MsgRequestTxs",
    "TxSubmissionCodec",
    "TxSubmissionMessage",
    "TxSubmissionProtocol",
    "TxSubmissionState",
    "TxSubmissionStateToken",
    "byte_limits_tx_submission2",
    "codec_tx_submission2",
    "state_agency",
    "time_limits_tx_submission2",
    "token_agency",
    "tx_submission_prefix_check",
]

logger = logging.getLogger(__name__)

TxId = TypeVar("TxId")
Tx = TypeVar("Tx")

#: The mini-protocol number of TxSubmission2 on a node-to-node connection
#: (``txSubmissionMiniProtocolNum = MiniProtocolNum 4``, ouroboros-network
#: ``cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:548``).
TX_SUBMISSION_N2N_ID: int = 4

_NAME = "codecTxSubmission2"


# ---------------------------------------------------------------------------
# States and state tokens (Type.hs:64-126)
# ---------------------------------------------------------------------------


class TxSubmissionState(enum.Enum):
    """The protocol states (``data TxSubmission2 txid tx``, Type.hs:64-92).

    ``StTxIds`` stands for both ``StTxIds StBlocking`` and
    ``StTxIds StNonBlocking``; :class:`TxSubmissionStateToken` tells them apart.
    """

    StInit = "StInit"
    StIdle = "StIdle"
    StTxIds = "StTxIds"
    StTxs = "StTxs"
    StDone = "StDone"


class TxSubmissionStateToken(enum.Enum):
    """``SingTxSubmission``, the state tokens; the value is Haskell's ``Show``.

    Haskell: ``SingInit``, ``SingIdle``, ``SingTxIds SingBlocking``,
    ``SingTxIds SingNonBlocking``, ``SingTxs``, ``SingDone`` (Type.hs:111-117).
    """

    StInit = "SingInit"
    StIdle = "SingIdle"
    StTxIdsBlocking = "SingTxIds SingBlocking"
    StTxIdsNonBlocking = "SingTxIds SingNonBlocking"
    StTxs = "SingTxs"
    StDone = "SingDone"


_AGENCY = {
    TxSubmissionState.StInit: Agency.Client,
    TxSubmissionState.StIdle: Agency.Server,
    TxSubmissionState.StTxIds: Agency.Client,
    TxSubmissionState.StTxs: Agency.Client,
    TxSubmissionState.StDone: Agency.Nobody,
}

_T = TxSubmissionStateToken
_STATE_OF_TOKEN = {
    _T.StInit: TxSubmissionState.StInit,
    _T.StIdle: TxSubmissionState.StIdle,
    _T.StTxIdsBlocking: TxSubmissionState.StTxIds,
    _T.StTxIdsNonBlocking: TxSubmissionState.StTxIds,
    _T.StTxs: TxSubmissionState.StTxs,
    _T.StDone: TxSubmissionState.StDone,
}


def state_agency(st: TxSubmissionState) -> Agency:
    """Who may send in ``st``: ``type StateAgency`` (Type.hs:291-295)."""
    return _AGENCY[st]


def token_agency(stok: TxSubmissionStateToken) -> Agency:
    """:func:`state_agency` of a state token."""
    return _AGENCY[_STATE_OF_TOKEN[stok]]


# ---------------------------------------------------------------------------
# Messages (Type.hs:183-288)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MsgInit:
    """The client starts the protocol.

    Haskell: ``MsgInit :: Message (TxSubmission2 txid tx) StInit StIdle`` (Type.hs:185-186).
    """

    from_state: ClassVar[TxSubmissionState] = TxSubmissionState.StInit
    to_state: ClassVar[TxSubmissionState] = TxSubmissionState.StIdle


@dataclass(frozen=True, slots=True)
class MsgRequestTxIds:
    """The server acknowledges ``ack`` txids and asks for up to ``req`` more.

    ``blocking`` is the ``SingBlockingStyle``: a blocking request needs a
    non-empty reply (or ``MsgDone``) and has no timeout; a non-blocking one
    may get an empty reply and has ``shortWait``. Both counts are ``Word16``
    (``NumTxIdsToAck``/``NumTxIdsToReq``, Type.hs:140-152).

    Haskell: ``MsgRequestTxIds :: SingBlockingStyle blocking -> NumTxIdsToAck
    -> NumTxIdsToReq -> Message (TxSubmission2 txid tx) StIdle (StTxIds blocking)``
    (Type.hs:225-231).
    """

    blocking: bool
    ack: int
    req: int
    from_state: ClassVar[TxSubmissionState] = TxSubmissionState.StIdle
    to_state: ClassVar[TxSubmissionState] = TxSubmissionState.StTxIds


@dataclass(frozen=True, slots=True)
class MsgReplyTxIds(Generic[TxId]):
    """The client announces txids with their sizes, in mempool order.

    In ``StTxIds StBlocking`` the list is non-empty (``BlockingReply``), in
    ``StTxIds StNonBlocking`` it may be empty (``NonBlockingReply``); the
    decoder enforces it (Codec.hs:415-425).

    Haskell: ``MsgReplyTxIds :: BlockingReplyList blocking (txid, SizeInBytes)
    -> Message (TxSubmission2 txid tx) (StTxIds blocking) StIdle`` (Type.hs:248-250).
    """

    txids: tuple[tuple[TxId, int], ...]
    from_state: ClassVar[TxSubmissionState] = TxSubmissionState.StTxIds
    to_state: ClassVar[TxSubmissionState] = TxSubmissionState.StIdle


@dataclass(frozen=True, slots=True)
class MsgRequestTxs(Generic[TxId]):
    """The server asks for the transactions of announced txids.

    Haskell: ``MsgRequestTxs :: [txid] -> Message (TxSubmission2 txid tx) StIdle StTxs``
    (Type.hs:265-267).
    """

    txids: tuple[TxId, ...]
    from_state: ClassVar[TxSubmissionState] = TxSubmissionState.StIdle
    to_state: ClassVar[TxSubmissionState] = TxSubmissionState.StTxs


@dataclass(frozen=True, slots=True)
class MsgReplyTxs(Generic[Tx]):
    """The client sends the requested transactions it still has.

    Haskell: ``MsgReplyTxs :: [tx] -> Message (TxSubmission2 txid tx) StTxs StIdle``
    (Type.hs:280-282).
    """

    txs: tuple[Tx, ...]
    from_state: ClassVar[TxSubmissionState] = TxSubmissionState.StTxs
    to_state: ClassVar[TxSubmissionState] = TxSubmissionState.StIdle


@dataclass(frozen=True, slots=True)
class MsgDone:
    """The client ends the protocol, only in reply to a blocking request.

    Haskell: ``MsgDone :: Message (TxSubmission2 txid tx) (StTxIds StBlocking) StDone``
    (Type.hs:287-288).
    """

    from_state: ClassVar[TxSubmissionState] = TxSubmissionState.StTxIds
    to_state: ClassVar[TxSubmissionState] = TxSubmissionState.StDone


type TxSubmissionMessage = (
    MsgInit | MsgRequestTxIds | MsgReplyTxIds | MsgRequestTxs | MsgReplyTxs | MsgDone
)


# ---------------------------------------------------------------------------
# The protocol for the runner
# ---------------------------------------------------------------------------

_VALID: dict[TxSubmissionState, frozenset[type]] = {
    TxSubmissionState.StInit: frozenset({MsgInit}),
    TxSubmissionState.StIdle: frozenset({MsgRequestTxIds, MsgRequestTxs}),
    TxSubmissionState.StTxIds: frozenset({MsgReplyTxIds, MsgDone}),
    TxSubmissionState.StTxs: frozenset({MsgReplyTxs}),
    TxSubmissionState.StDone: frozenset(),
}

_TOKENS = {
    TxSubmissionState.StInit: _T.StInit,
    TxSubmissionState.StIdle: _T.StIdle,
    TxSubmissionState.StTxs: _T.StTxs,
    TxSubmissionState.StDone: _T.StDone,
}


class TxSubmissionProtocol(Protocol[TxSubmissionState]):
    """``instance Protocol (TxSubmission2 txid tx)`` (Type.hs:160-297) for the runner."""

    def initial_state(self) -> TxSubmissionState:
        """``StInit``: the client sends ``MsgInit`` first."""
        return TxSubmissionState.StInit

    def agency(self, state: TxSubmissionState) -> Agency:
        """:func:`state_agency`."""
        return _AGENCY[state]

    def valid_messages(self, state: TxSubmissionState) -> frozenset[type]:  # type: ignore[override]
        """The messages whose ``from`` index is ``state``."""
        return _VALID[state]

    def state_token(self, state: TxSubmissionState, message: Any) -> TxSubmissionStateToken:
        """``StTxIds`` is ``StBlocking`` or ``StNonBlocking`` as the
        ``MsgRequestTxIds`` that led to it says (Type.hs:114-115, :123-124).
        """
        if state is TxSubmissionState.StTxIds:
            if isinstance(message, MsgRequestTxIds) and not message.blocking:
                return _T.StTxIdsNonBlocking
            return _T.StTxIdsBlocking
        return _TOKENS[state]


# ---------------------------------------------------------------------------
# Limits (Codec.hs:46-88)
# ---------------------------------------------------------------------------

#: ``byteLimitsTxSubmission2``'s ``stateToLimit`` (Codec.hs:47-59).
TX_SUBMISSION_SIZE_LIMITS: dict[TxSubmissionStateToken, int] = {
    _T.StInit: SMALL_BYTE_LIMIT,
    _T.StTxIdsBlocking: LARGE_BYTE_LIMIT,
    _T.StTxIdsNonBlocking: LARGE_BYTE_LIMIT,
    _T.StTxs: LARGE_BYTE_LIMIT,
    _T.StIdle: SMALL_BYTE_LIMIT,
}

#: ``timeLimitsTxSubmission2``'s ``stateToLimit`` (Codec.hs:62-88); ``None``
#: is ``waitForever``.
TX_SUBMISSION_TIME_LIMITS: dict[TxSubmissionStateToken, float | None] = {
    _T.StInit: WAIT_FOREVER,
    _T.StTxIdsBlocking: WAIT_FOREVER,
    _T.StTxIdsNonBlocking: SHORT_WAIT,
    _T.StTxs: SHORT_WAIT,
    _T.StIdle: WAIT_FOREVER,
}


def _not_active_state(token: object) -> Any:
    """``notActiveState``: the limits are never asked for ``StDone``."""
    raise ProtocolError(f"tx-submission: no limit in the inactive state {token!r}")


def byte_limits_tx_submission2(data_size: Callable[[bytes], int] = len) -> ProtocolSizeLimits:
    """``byteLimitsTxSubmission2 size`` (Codec.hs:47-59).

    Consensus applies it with ``size = BSL.length`` (ouroboros-consensus
    88ae3dbc, ``Ouroboros/Consensus/Network/NodeToNode.hs:746``).
    """

    def state_to_limit(token: object) -> int:
        try:
            return TX_SUBMISSION_SIZE_LIMITS[token]  # type: ignore[index]
        except KeyError:
            return _not_active_state(token)

    return ProtocolSizeLimits(size_limit_for_state=state_to_limit, data_size=data_size)


def time_limits_tx_submission2() -> ProtocolTimeLimits:
    """``timeLimitsTxSubmission2`` (Codec.hs:78-88)."""

    def state_to_limit(token: object) -> float | None:
        try:
            return TX_SUBMISSION_TIME_LIMITS[token]  # type: ignore[index]
        except KeyError:
            return _not_active_state(token)

    return ProtocolTimeLimits(time_limit_for_state=state_to_limit)


# ---------------------------------------------------------------------------
# Prefix check: decodeTxSubmission2's dispatch, head by head
# ---------------------------------------------------------------------------


def _tx_id_and_size(head: CborHead) -> Generator[None, CborHead]:
    """``decodeListLenOf 2; decodeTxId; decodeWord32`` (Codec.hs:411-414)."""
    decode_list_len_of(head, 2)
    yield from skip((yield))  # the consensus txid decoder
    decode_word32((yield))


def _tx_submission_decode(token: TxSubmissionStateToken) -> Generator[None, CborHead]:
    """``decodeTxSubmission2 ... stok`` as a prefix check (Codec.hs:388-463).

    ``decodeListLen``, ``decodeWord``, then ``case (stok, len, key)``; every
    other combination ``fail``s. Transaction ids and transactions are the
    consensus decoders and are passed over; the full decode checks them.
    """
    n = decode_list_len((yield))
    key = decode_word((yield))
    txids = token in (_T.StTxIdsBlocking, _T.StTxIdsNonBlocking)
    if token is _T.StInit and (n, key) == (1, 6):
        return  # MsgInit
    if token is _T.StIdle and (n, key) == (4, 0):  # MsgRequestTxIds
        decode_bool((yield))
        decode_word16((yield))
        decode_word16((yield))
        return
    if txids and (n, key) == (2, 1):  # MsgReplyTxIds
        decode_list_len_indef((yield))
        count = yield from decode_sequence_len_indef((yield), _tx_id_and_size)
        if token is _T.StTxIdsBlocking and count == 0:
            fail("codecTxSubmission: MsgReplyTxIds: empty list not permitted")
        return
    if token is _T.StIdle and (n, key) == (2, 2):  # MsgRequestTxs
        decode_list_len_indef((yield))
        yield from decode_sequence_len_indef((yield), skip)
        return
    if token is _T.StTxs and (n, key) == (2, 3):  # MsgReplyTxs
        decode_list_len_indef((yield))
        yield from decode_sequence_len_indef((yield), skip)
        return
    if token is _T.StTxIdsBlocking and (n, key) == (1, 4):
        return  # MsgDone
    fail(_fmterr(token, key, n))


def _fmterr(token: TxSubmissionStateToken, key: int, length: int) -> str:
    """``fmterr`` of ``decodeTxSubmission2`` (Codec.hs:459-463)."""
    shown = "ClientHasAgency" if token_agency(token) is Agency.Client else "ServerHasAgency"
    return f"{_NAME} ({shown}, {token.value}) unexpected key ({key}, {length})"


def tx_submission_prefix_check(token: object) -> Generator[None, CborHead] | None:
    """The prefix check for a message awaited in ``token``; ``None`` for ``StDone``."""
    if not isinstance(token, TxSubmissionStateToken) or token is _T.StDone:
        return None
    return _tx_submission_decode(token)


# ---------------------------------------------------------------------------
# Codec
# ---------------------------------------------------------------------------

#: The token a message's ``(len, key)`` belongs to, for :meth:`TxSubmissionCodec.decode`.
#: ``MsgReplyTxIds`` maps to ``StTxIds StNonBlocking`` (an empty list is
#: allowed); the prefix check has already applied the real token's rule.
_TOKEN_OF_KEY = {
    (1, 6): _T.StInit,
    (4, 0): _T.StIdle,
    (2, 1): _T.StTxIdsNonBlocking,
    (2, 2): _T.StIdle,
    (2, 3): _T.StTxs,
    (1, 4): _T.StTxIdsBlocking,
}

#: How much of a message that fails to decode is logged, in bytes.
_HEX_LOG_LIMIT = 4096


class TxSubmissionCodec(Generic[TxId, Tx]):
    """``Codec (TxSubmission2 txid tx) DeserialiseFailure m ByteString``.

    Payload encoders return the CBOR bytes of one value; payload decoders
    read one value from the open decoder (Haskell's ``txid -> Encoding`` and
    ``forall s. Decoder s txid``).

    Haskell: ``codecTxSubmission2 encodeTxId decodeTxId encodeTx decodeTx``
    (Codec.hs:240-256): ``mkCodecCborLazyBS`` over ``encodeTxSubmission2``
    (Codec.hs:303-360) and ``decodeTxSubmission2`` (Codec.hs:370-463). The
    annotated variants (``anncodecTxSubmission2``, Codec.hs:92-135), which
    keep each tx's bytes, are not ported: consensus builds the N2N codec with
    the plain one (ouroboros-consensus 88ae3dbc,
    ``Ouroboros/Consensus/Network/NodeToNode.hs:488-493``).
    """

    __slots__ = ("_decode_tx", "_decode_txid", "_encode_tx", "_encode_txid")

    def __init__(
        self,
        encode_txid: Callable[[TxId], bytes],
        decode_txid: Callable[[Decoder], TxId],
        encode_tx: Callable[[Tx], bytes],
        decode_tx: Callable[[Decoder], Tx],
    ) -> None:
        self._encode_txid = encode_txid
        self._decode_txid = decode_txid
        self._encode_tx = encode_tx
        self._decode_tx = decode_tx

    @staticmethod
    def prefix_check(token: object) -> Generator[None, CborHead] | None:
        """:func:`tx_submission_prefix_check`, for the runner."""
        return tx_submission_prefix_check(token)

    def encode(self, msg: TxSubmissionMessage) -> bytes:
        """The bytes of ``msg``.

        Haskell: ``encodeTxSubmission2`` (Codec.hs:311-360). The three lists
        are ``encodeListLenIndef`` ... ``encodeBreak``.
        """
        e = new_encoder()
        match msg:
            case MsgInit():
                e.encode_list_len(1)
                e.encode_word(6)
            case MsgRequestTxIds(blocking=blocking, ack=ack, req=req):
                e.encode_list_len(4)
                e.encode_word(0)
                e.encode_bool(blocking)
                e.encode_word16(ack)
                e.encode_word16(req)
            case MsgReplyTxIds(txids=txids):
                e.encode_list_len(2)
                e.encode_word(1)
                e.encode_list_len_indef()
                for txid, size in txids:
                    e.encode_list_len(2)
                    e.encode_pre_encoded(self._encode_txid(txid))
                    e.encode_word32(size)
                e.encode_break()
            case MsgRequestTxs(txids=txids):
                e.encode_list_len(2)
                e.encode_word(2)
                e.encode_list_len_indef()
                for txid in txids:
                    e.encode_pre_encoded(self._encode_txid(txid))
                e.encode_break()
            case MsgReplyTxs(txs=txs):
                e.encode_list_len(2)
                e.encode_word(3)
                e.encode_list_len_indef()
                for tx in txs:
                    e.encode_pre_encoded(self._encode_tx(tx))
                e.encode_break()
            case MsgDone():
                e.encode_list_len(1)
                e.encode_word(4)
            case _:
                raise CodecError(f"not a TxSubmission2 message: {msg!r}")
        return e.result()

    @staticmethod
    def _sequence_indef(d: Decoder, item: Callable[[Decoder], Any]) -> list[Any]:
        """``decodeListLenIndef`` then ``decodeSequenceLenIndef`` (Codec.hs:408-409)."""
        d.decode_list_len_indef()
        out = []
        while not d.decode_break_or():
            out.append(item(d))
        return out

    def _tx_id_and_size(self, d: Decoder) -> tuple[TxId, int]:
        """``decodeListLenOf 2; decodeTxId; decodeWord32`` (Codec.hs:411-414)."""
        d.decode_list_len_of(2)
        txid = self._decode_txid(d)
        return txid, d.decode_word32()

    def read(self, stok: TxSubmissionStateToken, d: Decoder) -> TxSubmissionMessage:
        """Read one message sent in state token ``stok`` from ``d``.

        Haskell: ``decodeTxSubmission2`` (Codec.hs:388-463): ``decodeListLen``,
        ``decodeWord``, then ``case (stok, len, key)``; any other combination
        fails with ``fmterr``.

        Raises:
            ProtocolError: ``stok`` is ``StDone`` (``notActiveState``, Codec.hs:441).
        """
        if stok is _T.StDone:
            raise ProtocolError(f"{_NAME}: SingDone is not an active state")
        length = d.decode_list_len()
        key = d.decode_word()
        if stok is _T.StInit and length == 1 and key == 6:
            return MsgInit()
        if stok is _T.StIdle and length == 4 and key == 0:
            blocking = d.decode_bool()
            ack = d.decode_word16()
            req = d.decode_word16()
            return MsgRequestTxIds(blocking, ack, req)
        if stok in (_T.StTxIdsBlocking, _T.StTxIdsNonBlocking) and length == 2 and key == 1:
            txids = self._sequence_indef(d, self._tx_id_and_size)
            if stok is _T.StTxIdsBlocking and not txids:
                d.fail("codecTxSubmission: MsgReplyTxIds: empty list not permitted")
            return MsgReplyTxIds(tuple(txids))
        if stok is _T.StIdle and length == 2 and key == 2:
            return MsgRequestTxs(tuple(self._sequence_indef(d, self._decode_txid)))
        if stok is _T.StTxs and length == 2 and key == 3:
            return MsgReplyTxs(tuple(self._sequence_indef(d, self._decode_tx)))
        if stok is _T.StTxIdsBlocking and length == 1 and key == 4:
            return MsgDone()
        unexpected_key(d, _NAME, token_agency(stok), stok.value, key, length)

    def decode_in(
        self, stok: TxSubmissionStateToken, data: bytes
    ) -> tuple[TxSubmissionMessage, bytes]:
        """Decode one message sent in ``stok``; return it and the bytes after it.

        Raises:
            CodecError: the bytes are not a message of ``stok`` (Haskell's
                ``DeserialiseFailure``).
        """
        if stok is _T.StDone:
            raise ProtocolError(f"{_NAME}: SingDone is not an active state")
        return run_decoder(lambda d: self.read(stok, d), data)

    def decode(self, data: bytes) -> TxSubmissionMessage:
        """Decode one whole message for the protocol runner.

        The runner frames ``data`` as one CBOR item and has already run
        :meth:`prefix_check` for the token the message is awaited in, which
        is ``decodeTxSubmission2``'s ``(stok, len, key)`` dispatch; the runner
        then checks that the message is valid in its state. So the token is
        the one the message's ``(len, key)`` belongs to, and this decodes the
        payloads (txids, sizes, transactions) with :meth:`read`. On failure
        the bytes are logged in hex (finding NET-18: decode failures whose
        bytes were never seen).

        Raises:
            CodecError: the bytes are not a message, or carry trailing bytes.
        """
        try:
            stok = _TOKEN_OF_KEY.get(run_decoder(_list_len_and_key, data)[0])
            if stok is None:
                raise CodecError(f"{_NAME}: no message has this length and key")
            msg, rest = self.decode_in(stok, data)
            if rest:
                raise CodecError(f"{_NAME}: {len(rest)} trailing bytes")
            return msg
        except CodecError as exc:
            _log_failure(data, exc)
            raise
        except Exception as exc:
            _log_failure(data, exc)
            raise CodecError(f"{_NAME}: {type(exc).__name__}: {exc}") from exc


def _list_len_and_key(d: Decoder) -> tuple[int, int]:
    return d.decode_list_len(), d.decode_word()


def _log_failure(data: bytes, exc: BaseException) -> None:
    shown = data[:_HEX_LOG_LIMIT].hex()
    more = "" if len(data) <= _HEX_LOG_LIMIT else f"... ({len(data)} bytes)"
    logger.warning(
        "tx-submission decode failure (%d bytes): %s: %s%s", len(data), exc, shown, more
    )


def codec_tx_submission2(
    encode_txid: Callable[[TxId], bytes],
    decode_txid: Callable[[Decoder], TxId],
    encode_tx: Callable[[Tx], bytes],
    decode_tx: Callable[[Decoder], Tx],
) -> TxSubmissionCodec[TxId, Tx]:
    """Haskell: ``codecTxSubmission2 encodeTxId decodeTxId encodeTx decodeTx``
    (Codec.hs:240-256).
    """
    return TxSubmissionCodec(encode_txid, decode_txid, encode_tx, decode_tx)
