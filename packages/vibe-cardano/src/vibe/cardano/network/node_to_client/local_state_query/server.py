"""The LocalStateQuery server side: the server's states and the loop that runs them on a channel.

Haskell (ouroboros-network f4bf3dd0):

* ``Ouroboros.Network.Protocol.LocalStateQuery.Server``
  (``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalStateQuery/Server.hs``;
  ``Server.hs`` below): the continuation records ``LocalStateQueryServer``
  (:26-28), ``ServerStIdle`` (:38-43), ``ServerStAcquiring`` (:51-57),
  ``ServerStAcquired`` (:68-77), ``ServerStQuerying`` (:83-87), and
  ``localStateQueryServerPeer`` (:91-146), which turns them into a stateful
  ``Server`` peer;
* ``Network.TypedProtocol.Stateful.Driver.runPeer`` with
  ``Ouroboros.Network.Driver.Simple``'s driver, which is how consensus runs it:
  ``Stateful.runPeer tracer cStateQueryCodec channel LocalStateQuery.StateIdle
  (localStateQueryServerPeer ...)`` (ouroboros-consensus 88ae3dbc,
  ``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToClient.hs:471-481``).
  Unlike the node-to-node protocols there are **no per-state byte or time
  limits** (gap entry "no per-state byte or time limits on the local
  protocols").

The Haskell server is a chain of continuations, one record per protocol
state; :func:`run_local_state_query_server_peer` is the one loop that
``localStateQueryServerPeer`` plus ``runPeer`` amount to. In each state it
awaits the client's message (the state's ``Await``), updates the protocol
state ``State`` as the ``Await`` does (``StateAcquiring``, ``StateQuerying
query``, ``StateIdle``, ``StateDone``), runs the handler (the ``Effect``), and
sends what the handler answers (the ``Yield``) encoded in that protocol state
(a ``SendMsgResult`` with ``encode_in`` is encoded through it, off the loop;
vibe-only, see :class:`SendMsgResult`).
A decode failure, a closed channel, or an exception from a handler
propagates: the connection is torn down, as the Haskell mux does with an
exception from a mini-protocol thread.

The handlers are coroutines (``m`` in Haskell); the consensus server that
fills them in is
:mod:`vibe.cardano.consensus.miniprotocol.local_state_query.server`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from vibe.cardano.network.node_to_client.local_state_query.codec import LocalStateQueryCodec
from vibe.cardano.network.node_to_client.local_state_query.type import (
    STATE_ACQUIRED,
    STATE_ACQUIRING,
    STATE_IDLE,
    AcquireFailure,
    LocalStateQueryState,
    MsgAcquire,
    MsgAcquired,
    MsgDone,
    MsgFailure,
    MsgQuery,
    MsgReAcquire,
    MsgRelease,
    MsgResult,
    StAcquired,
    State,
    StateQuerying,
    StIdle,
    Target,
)
from vibe.core.protocols.agency import ProtocolError
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import DecoderFailure
from vibe.core.protocols.runner import ChannelReader

__all__ = [
    "LOCAL_STATE_QUERY_ID",
    "LocalStateQueryServer",
    "SendMsgAcquired",
    "SendMsgFailure",
    "SendMsgResult",
    "ServerStAcquired",
    "ServerStAcquiring",
    "ServerStIdle",
    "ServerStQuerying",
    "run_local_state_query_server_peer",
]

A = TypeVar("A")
Q = TypeVar("Q")

#: ``localStateQueryMiniProtocolNum = MiniProtocolNum 7``
#: (cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:129-130).
LOCAL_STATE_QUERY_ID = 7


@dataclass(frozen=True, slots=True)
class ServerStIdle(Generic[A]):
    """``StIdle``: the client has agency; the server awaits an acquire or the end.

    Haskell: ``ServerStIdle { recvMsgAcquire, recvMsgDone }`` (Server.hs:38-43).
    """

    recv_msg_acquire: Callable[[Target], Awaitable[ServerStAcquiring[A]]]
    recv_msg_done: Callable[[], Awaitable[A]]


@dataclass(frozen=True, slots=True)
class SendMsgAcquired(Generic[A]):
    """``StAcquiring``: the state is acquired. Haskell: ``SendMsgAcquired`` (Server.hs:52-53)."""

    next: ServerStAcquired[A]


@dataclass(frozen=True, slots=True)
class SendMsgFailure(Generic[A]):
    """``StAcquiring``: the state cannot be acquired; back to idle.

    Haskell: ``SendMsgFailure`` (Server.hs:55-57).
    """

    failure: AcquireFailure
    next: ServerStIdle[A]


type ServerStAcquiring[A] = SendMsgAcquired[A] | SendMsgFailure[A]
"""``StAcquiring``: the server has agency. Haskell: ``ServerStAcquiring`` (Server.hs:51-57)."""


@dataclass(frozen=True, slots=True)
class ServerStAcquired(Generic[A]):
    """``StAcquired``: the client has agency; a query, a re-acquire or a release.

    Haskell: ``ServerStAcquired { recvMsgQuery, recvMsgReAcquire,
    recvMsgRelease }`` (Server.hs:68-77).
    """

    recv_msg_query: Callable[[Any], Awaitable[SendMsgResult[A]]]
    recv_msg_re_acquire: Callable[[Target], Awaitable[ServerStAcquiring[A]]]
    recv_msg_release: Callable[[], Awaitable[ServerStIdle[A]]]


@dataclass(frozen=True, slots=True)
class SendMsgResult(Generic[A]):
    """``StQuerying``: the answer, then back to acquired.

    Haskell: ``SendMsgResult`` (Server.hs:83-87).

    ``encode_in`` is vibe-only: when set, the peer runs the ``MsgResult``'s
    ``encode f msg`` through it (it gets the encoding as a thunk and returns
    the bytes) instead of on the loop that runs the peer. The consensus server
    sets it for the traversing queries, whose result is the whole UTxO, so the
    O(UTxO) encoding runs on a worker thread as their table read does (gap
    entry "LocalStateQuery answers the traversing queries on a worker
    thread"). The bytes are the same either way.
    """

    result: Any
    next: ServerStAcquired[A]
    encode_in: Callable[[Callable[[], bytes]], Awaitable[bytes]] | None = None


type ServerStQuerying[A] = SendMsgResult[A]
"""``StQuerying result``: the server has agency. Haskell: ``ServerStQuerying`` (Server.hs:83-87)."""


@dataclass(frozen=True, slots=True)
class LocalStateQueryServer(Generic[A]):
    """The server: an action giving its idle state.

    Haskell: ``newtype LocalStateQueryServer = LocalStateQueryServer {
    runLocalStateQueryServer :: m (ServerStIdle ...) }`` (Server.hs:26-28).
    """

    run_local_state_query_server: Callable[[], Awaitable[ServerStIdle[A]]]


async def run_local_state_query_server_peer(
    server: LocalStateQueryServer[A],
    codec: LocalStateQueryCodec[Any, Any, Any],
    channel: object,
) -> tuple[A, bytes]:
    """Run ``server`` on ``channel`` until the client's ``MsgDone``; return its result.

    Returns what ``recvMsgDone`` returns and the bytes received after
    ``MsgDone`` (``runPeer``'s ``(a, Maybe bytes)``).

    Haskell: ``localStateQueryServerPeer`` (Server.hs:91-146) run by
    ``Stateful.runPeer`` from ``StateIdle`` with no limits
    (``NodeToClient.hs:471-481``). Each ``Await`` is one CBOR item framed from
    the channel and decoded by ``codec`` in the current state and protocol
    state (``decode stok f``, ``LocalStateQuery/Codec.hs:143-206``); each
    ``Yield`` is ``encode f msg`` (``Codec.hs:75-141``).

    Each item is framed with the codec's ``prefix_check``, so a head that is
    wrong for the state fails as soon as it arrives, as the incremental
    ``cborg`` decoder does (``runDecoderWithChannel``, Stateful.hs:166-180).

    Raises:
        DecoderFailure: The client's bytes are not a message of the current
            state: not one CBOR item, a head the prefix check rejects, or a
            failure of the full decode, including the query decoder's
            (``Left failure -> throwIO (DecoderFailure tok failure)``,
            Stateful.hs:127-128); or the channel ended.
        ProtocolError: A decoded message is not the client's in the state
            (unreachable with the LocalStateQuery codec, which decodes only
            the state's own messages).
    """
    reader = ChannelReader(channel, prefix_check=codec.prefix_check)

    async def await_msg(stok: LocalStateQueryState, f: State) -> object:
        data = await reader.read(stok)
        try:
            msg, rest = codec.decode(stok, f, data)
        except CodecError as exc:
            raise DecoderFailure(stok, exc) from exc
        if rest:  # the reader framed exactly one item
            raise ProtocolError(f"LocalStateQuery: {len(rest)} bytes after one message")
        return msg

    async def yield_msg(
        f: State,
        msg: object,
        encode_in: Callable[[Callable[[], bytes]], Awaitable[bytes]] | None = None,
    ) -> None:
        if encode_in is None:
            data = codec.encode(f, msg)
        else:  # vibe-only: the encoding off this loop (SendMsgResult.encode_in)
            data = await encode_in(lambda: codec.encode(f, msg))
        await channel.send(data)  # type: ignore[attr-defined]

    idle: ServerStIdle[A] = await server.run_local_state_query_server()
    while True:
        # handleStIdle (Server.hs:99-109)
        msg = await await_msg(StIdle, STATE_IDLE)
        match msg:
            case MsgAcquire(target=target):
                acquiring = await idle.recv_msg_acquire(target)
            case MsgDone():
                result = await idle.recv_msg_done()
                return result, reader.trailing
            case _:
                raise ProtocolError(f"LocalStateQuery: {msg!r} in StIdle")
        # handleStAcquiring / handleStAcquired / handleStQuerying
        # (Server.hs:111-146), until the next StIdle.
        while True:
            match acquiring:
                case SendMsgAcquired(next=acquired):
                    await yield_msg(STATE_ACQUIRING, MsgAcquired())
                case SendMsgFailure(failure=failure, next=idle):
                    await yield_msg(STATE_ACQUIRING, MsgFailure(failure))
                    break
                case _:
                    raise TypeError(f"not a ServerStAcquiring: {acquiring!r}")
            nxt = await _serve_acquired(acquired, await_msg, yield_msg)
            if isinstance(nxt, ServerStIdle):
                idle = nxt
                break
            acquiring = nxt


async def _serve_acquired(
    acquired: ServerStAcquired[A],
    await_msg: Callable[[LocalStateQueryState, State], Awaitable[object]],
    yield_msg: Callable[..., Awaitable[None]],
) -> ServerStIdle[A] | ServerStAcquiring[A]:
    """``handleStAcquired``/``handleStQuerying`` (Server.hs:124-146) until a re-acquire or a release."""
    while True:
        msg = await await_msg(StAcquired, STATE_ACQUIRED)
        match msg:
            case MsgQuery(query=query):
                f = StateQuerying(query)
                querying = await acquired.recv_msg_query(query)
                if not isinstance(querying, SendMsgResult):
                    raise TypeError(f"not a ServerStQuerying: {querying!r}")
                await yield_msg(f, MsgResult(querying.result), querying.encode_in)
                acquired = querying.next
            case MsgReAcquire(target=target):
                return await acquired.recv_msg_re_acquire(target)
            case MsgRelease():
                return await acquired.recv_msg_release()
            case _:
                raise ProtocolError(f"LocalStateQuery: {msg!r} in StAcquired")
