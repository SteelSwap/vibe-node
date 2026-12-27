"""The tx-submission outbound port, against Haskell's own outbound properties (m7.7.11a).

Haskell (ouroboros-network f4bf3dd0 = 2.1.1.0, the version cardano-node
11.2.4 links):

* ``Outbound.hs`` = ``ouroboros-network/lib/Ouroboros/Network/TxSubmission/Outbound.hs``:
  ``txSubmissionOutbound`` (85-255), its seven ``TxSubmissionProtocolError``
  constructors and their ``displayException`` texts (46-82);
* ``Simple.hs`` = ``.../TxSubmission/Mempool/Simple.hs``: the in-memory mempool
  the Haskell tests run it over (45-125);
* ``Client.hs`` = ``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/
  TxSubmission2/Client.hs``: ``txSubmissionClientPeer`` (85-109);
* ``ControlMessage.hs`` = ``ouroboros-network/api/lib/Ouroboros/Network/
  ControlMessage.hs``: ``timeoutWithControlMessage`` (43-55);
* ``OutboundTest.hs`` = ``ouroboros-network/tests/lib/Test/Ouroboros/Network/
  TxSubmission/Outbound.hs``: the six properties transcribed here, with the
  same generators (``Positive (Small Word16)`` is ``integers(1, 100)``; the
  txs of the scripted properties are ``Tx`` with ``Int`` ids, nubbed).

The properties are Hypothesis tests with ``derandomize=True`` (fixed seeds,
as Antithesis replays need). The unit cases each cite the lines they walk.
Haskell-computed vectors for the same function are
``tests/conformance/network/test_txsubmission_outbound_vectors.py``.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from typing import Any

import cbor2
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.network.chainsync_client import ControlMessage, continue_forever
from vibe.cardano.network.txsubmission import codec as ts
from vibe.cardano.network.txsubmission import outbound as ob
from vibe.cardano.network.txsubmission import simple_mempool as sm
from vibe.cardano.network.txsubmission.mempool import (
    TxSubmissionMempoolReaderSTM,
    map_tx_submission_mempool_reader,
)
from vibe.cardano.network.txsubmission.null_mempool import EmptyMempoolReader
from vibe.core.protocols.agency import PeerRole
from vibe.core.protocols.runner import ProtocolRunner
from vibe.core.resource_registry import ResourceRegistry, with_registry
from vibe.core.stm import atomically, wake_retrying

# ---------------------------------------------------------------------------
# Harness: the test Tx (Types.hs:76-93), its codec, a channel pair
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Tx:
    """``Tx TxId`` of the Haskell tests: id and (advertised) size."""

    txid: int
    size: int = 100


def tx_id(tx: Tx) -> int:
    return tx.txid


def tx_size(tx: Tx) -> int:
    return tx.size


def _enc_int(n: int) -> bytes:
    return cbor2.dumps(n)


def _dec_int(d: Decoder) -> int:
    return d.decode_int()


def _enc_tx(tx: Tx) -> bytes:
    return cbor2.dumps([tx.txid, tx.size])


def _dec_tx(d: Decoder) -> Tx:
    d.decode_list_len_of(2)
    return Tx(d.decode_int(), d.decode_word32())


#: ``txSubmissionCodec2`` of the Haskell tests (``Serialise`` txids and txs).
CODEC = ts.codec_tx_submission2(_enc_int, _dec_int, _enc_tx, _dec_tx)


class End:
    """One end of a connected channel pair (``createConnectedChannels``)."""

    def __init__(self, out: asyncio.Queue[bytes], inp: asyncio.Queue[bytes]) -> None:
        self._out, self._in = out, inp

    async def send(self, data: bytes) -> None:
        await self._out.put(data)

    async def recv(self) -> bytes:
        return await self._in.get()


def channel_pair() -> tuple[End, End]:
    a: asyncio.Queue[bytes] = asyncio.Queue()
    b: asyncio.Queue[bytes] = asyncio.Queue()
    return End(a, b), End(b, a)


def mempool_of(txids: list[int]) -> sm.Mempool:
    """``newMempool [Tx txid 100 ...]``: indices ``0 .. n-1``, zero index ``-1``."""
    return sm.new(tx_id, [Tx(t) for t in txids])


def outbound(
    mempool: sm.Mempool,
    max_unacked: int,
    registry: ResourceRegistry,
    *,
    control: Any = continue_forever,
    tracer: Any = None,
) -> ob.TxSubmissionOutbound:
    return ob.tx_submission_outbound(
        tracer if tracer is not None else (lambda _ev: None),
        max_unacked,
        sm.get_reader(tx_id, tx_size, mempool),
        (),
        control,
        registry=registry,
    )


def run(main: Any) -> Any:
    """Run ``main(registry)`` in a fresh event loop and registry."""
    with with_registry() as reg:
        return asyncio.run(main(reg))


async def _try(aw: Any) -> Any:
    try:
        return await aw
    except ob.TxSubmissionProtocolError as err:
        return err


PROPS = settings(
    max_examples=100,
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.too_slow],
)

small_positive = st.integers(min_value=1, max_value=100)

# ---------------------------------------------------------------------------
# prop_blockingRequest_zeroWindow / _positiveWindow (OutboundTest.hs:67-123)
# ---------------------------------------------------------------------------


def blocking_request(max_unacked: int, req_no: int, n: int) -> Any:
    """``blockingRequest`` (OutboundTest.hs:71-92): an error, the reply's txids, or ``None``."""

    async def main(reg: ResourceRegistry) -> Any:
        client = outbound(mempool_of(list(range(1, n + 1))), max_unacked, reg)
        reply = await _try(client.recv_msg_request_tx_ids(True, 0, req_no))
        if isinstance(reply, list):
            return [t for t, _ in reply]
        return reply

    return run(main)


@PROPS
@given(req_no=small_positive, n=small_positive)
def test_prop_blocking_request_zero_window(req_no: int, n: int) -> None:
    """``prop_blockingRequest_zeroWindow`` (OutboundTest.hs:95-104)."""
    assert isinstance(blocking_request(0, req_no, n), ob.ProtocolErrorRequestedTooManyTxids)


@PROPS
@given(window=small_positive, req_no=small_positive, n=small_positive)
def test_prop_blocking_request_positive_window(window: int, req_no: int, n: int) -> None:
    """``prop_blockingRequest_positiveWindow`` (OutboundTest.hs:107-123)."""
    result = blocking_request(window, req_no, n)
    if req_no > window:
        assert isinstance(result, ob.ProtocolErrorRequestedTooManyTxids)
    else:
        assert result == list(range(1, min(req_no, n) + 1))


# ---------------------------------------------------------------------------
# prop_nonBlockingRequests_respectWindow (OutboundTest.hs:126-198)
# ---------------------------------------------------------------------------


def run_requests(
    max_unacked: int, n: int, requests: list[tuple[bool, int, int]]
) -> tuple[list[list[int]], Any]:
    """``runRequests`` (OutboundTest.hs:136-170): replies up to the first error or ``MsgDone``."""

    async def main(reg: ResourceRegistry) -> tuple[list[list[int]], Any]:
        client = outbound(mempool_of(list(range(1, n + 1))), max_unacked, reg)
        replies: list[list[int]] = []
        for blocking, ack, req in requests:
            reply = await _try(client.recv_msg_request_tx_ids(blocking, ack, req))
            if isinstance(reply, ob.TxSubmissionProtocolError):
                return replies, reply
            if reply is None:
                return replies, None
            replies.append([t for t, _ in reply])
        return replies, None

    return run(main)


@PROPS
@given(w0=small_positive, k0=small_positive)
def test_prop_non_blocking_requests_respect_window(w0: int, k0: int) -> None:
    """``prop_nonBlockingRequests_respectWindow`` (OutboundTest.hs:173-198)."""
    w = max(2, w0)
    k = min(k0, w - 1)
    requests = [(True, 0, w), (False, k, k), (False, 1, 0), (False, 0, 1), (False, 0, 1)]
    expected = [
        list(range(1, w + 1)),
        list(range(w + 1, w + k + 1)),
        [],
        [w + k + 1],
    ]
    replies, err = run_requests(w, w + k + 1, requests)
    assert isinstance(err, ob.ProtocolErrorRequestedTooManyTxids)
    assert replies == expected


# ---------------------------------------------------------------------------
# The scripted inbound (OutboundTest.hs:201-449)
# ---------------------------------------------------------------------------


class ReAddAnnounced:
    """``reAddAnnounced`` (OutboundTest.hs:351-401).

    Re-adds every newly announced tx once, right after it was announced: it
    moves to the end of the mempool under a fresh index (``reAdd``,
    OutboundTest.hs:367-379), so the next reply announces it again.
    """

    def __init__(self, mempool: sm.Mempool, inner: ob.TxSubmissionOutbound) -> None:
        self.mempool = mempool
        self.inner = inner
        self.re_added: set[int] = set()

    def re_add(self, txids: list[int]) -> None:
        def stm(tx: Any) -> None:
            ms: sm.MempoolSeq = tx.read(self.mempool.var)
            moved = [w for w in ms.mempool_seq if tx_id(w.get_tx) in txids]
            kept = [w for w in ms.mempool_seq if tx_id(w.get_tx) not in txids]
            moved2 = [sm.WithIndex(ms.next_idx + i, w.get_tx) for i, w in enumerate(moved)]
            tx.write(
                self.mempool.var,
                sm.MempoolSeq(ms.mempool_set, (*kept, *moved2), ms.next_idx + len(moved)),
            )

        atomically(stm)

    async def recv_msg_request_tx_ids(self, blocking: bool, ack: int, req: int) -> Any:
        reply = await self.inner.recv_msg_request_tx_ids(blocking, ack, req)
        if reply is not None:
            new = [t for t, _ in reply if t not in self.re_added]
            self.re_add(new)
            self.re_added |= set(new)
        return reply

    async def recv_msg_request_txs(self, txids: list[int]) -> list[Tx]:
        return await self.inner.recv_msg_request_txs(txids)


SCRIPTS = ("RequestAfterReAnnounce", "RequestTwice", "RequestAcrossReAnnounce")


async def scripted_inbound(
    end: End, req_no: int, txs_no: int, received: list[list[int]], script: str
) -> None:
    """``scriptedInbound`` (OutboundTest.hs:224-348), one request in flight at a time.

    Haskell's server pipelines each request and collects it at once
    (``SendMsgRequest*Pipelined ... CollectPipelined``), so the outbound sees
    the same messages in the same order. ``MsgRequestTxs`` sends the keys of
    a ``Map`` (``Map.keys``, Server.hs:130-132): ascending txids. Returning
    is ``done``.
    """
    runner: ProtocolRunner[Any] = ProtocolRunner(
        role=PeerRole.Responder,
        protocol=ts.TxSubmissionProtocol(),
        codec=CODEC,
        channel=end,
        size_limits=ts.byte_limits_tx_submission2(),
        time_limits=ts.time_limits_tx_submission2(),
    )
    assert isinstance(await runner.recv_message(), ts.MsgInit)
    announced: dict[int, int] = {}  # txid -> number of announcements

    def announce(txids: tuple[tuple[int, int], ...]) -> None:
        for t, _ in txids:
            announced[t] = announced.get(t, 0) + 1

    async def request_txs(txids: list[int]) -> None:
        await runner.send_message(ts.MsgRequestTxs(tuple(sorted(txids))))
        reply = await runner.recv_message()
        assert isinstance(reply, ts.MsgReplyTxs)
        received.append([t.txid for t in reply.txs])

    async def request_more_tx_ids() -> None:
        missing = 2 * txs_no - sum(announced.values())
        await runner.send_message(ts.MsgRequestTxIds(False, 0, min(req_no, missing)))
        reply = await runner.recv_message()
        assert isinstance(reply, ts.MsgReplyTxIds)
        assert reply.txids, "scriptedInbound: empty reply"
        announce(reply.txids)

    await runner.send_message(ts.MsgRequestTxIds(True, 0, min(req_no, 2 * txs_no)))
    first = await runner.recv_message()
    assert isinstance(first, ts.MsgReplyTxIds)
    announce(first.txids)
    if script == "RequestAfterReAnnounce":
        while 2 * txs_no - sum(announced.values()) != 0:
            await request_more_tx_ids()
        await request_txs(list(announced))
        await request_txs(list(announced))
    elif script == "RequestTwice":
        await request_txs(list(announced))
        await request_txs(sorted(announced)[:1])
    else:
        txid = first.txids[0][0]
        await request_txs([txid])
        while announced.get(txid, 0) < 2:
            await request_more_tx_ids()
        await request_txs([txid])
        await runner.send_message(ts.MsgRequestTxIds(False, 1, 0))
        assert isinstance(await runner.recv_message(), ts.MsgReplyTxIds)
        await request_txs([txid])


def run_outbound_with_scripted_inbound(
    re_add: bool, script: str, req_no: int, txs: list[Tx]
) -> tuple[Any, list[list[int]]]:
    """``runOutboundWithScriptedInbound`` (OutboundTest.hs:404-451).

    The outbound runs as ``txSubmissionClientPeer`` (``run_tx_submission_outbound``)
    over the real codec and runner. Returns the outbound's protocol error
    (``None`` if the script finished) and the txids of every ``MsgReplyTxs``.
    """

    async def main(reg: ResourceRegistry) -> tuple[Any, list[list[int]]]:
        mempool = sm.new(tx_id, txs)
        out_end, in_end = channel_pair()
        inner = outbound(mempool, 2 * len(txs), reg)
        client: Any = ReAddAnnounced(mempool, inner) if re_add else inner
        received: list[list[int]] = []
        out_task = asyncio.ensure_future(
            ob.run_tx_submission_outbound(out_end, client, codec=CODEC)
        )
        in_task = asyncio.ensure_future(
            scripted_inbound(in_end, req_no, len(txs), received, script)
        )
        done, _ = await asyncio.wait({out_task, in_task}, return_when=asyncio.FIRST_COMPLETED)
        for t in (out_task, in_task):
            if t not in done:
                t.cancel()
        await asyncio.gather(out_task, in_task, return_exceptions=True)
        if in_task in done:
            in_task.result()  # an inbound failure fails the test
            return None, received
        exc = out_task.exception()
        assert isinstance(exc, ob.TxSubmissionProtocolError), exc
        return exc, received

    return run(main)


scripted_txs = st.lists(
    st.builds(Tx, st.integers(min_value=-1000, max_value=1000), st.integers(0, 65536)),
    min_size=1,
    max_size=20,
).map(lambda txs: list({t.txid: t for t in reversed(txs)}.values())[::-1])
"""``genScriptedInput`` (OutboundTest.hs:454-461): ``nubBy ((==) `on` getTxId)``, first kept."""


@PROPS
@given(txs=scripted_txs, req_no=small_positive)
def test_prop_re_announced_tx_served(txs: list[Tx], req_no: int) -> None:
    """``prop_reAnnouncedTxServed`` (OutboundTest.hs:464-478)."""
    err, replies = run_outbound_with_scripted_inbound(True, "RequestAfterReAnnounce", req_no, txs)
    assert err is None
    assert [sorted(r) for r in replies] == [[], sorted(t.txid for t in txs)]


@PROPS
@given(txs=scripted_txs, req_no=small_positive)
def test_prop_duplicate_request_rejected(txs: list[Tx], req_no: int) -> None:
    """``prop_duplicateRequestRejected`` (OutboundTest.hs:481-498)."""
    announced = [t.txid for t in txs[:req_no]]
    err, replies = run_outbound_with_scripted_inbound(False, "RequestTwice", req_no, txs)
    assert isinstance(err, ob.ProtocolErrorDuplicateTxIds)
    assert len(replies) == 1
    assert sorted(replies[0]) == sorted(announced)
    assert err.txid == min(announced)


@PROPS
@given(txs=scripted_txs, req_no=small_positive)
def test_prop_ack_older_entry(txs: list[Tx], req_no: int) -> None:
    """``prop_ackOlderEntry`` (OutboundTest.hs:501-518)."""
    err, replies = run_outbound_with_scripted_inbound(True, "RequestAcrossReAnnounce", req_no, txs)
    assert isinstance(err, ob.ProtocolErrorDuplicateTxIds)
    assert err.txid == txs[0].txid
    assert replies == [[], [txs[0].txid]]


# ---------------------------------------------------------------------------
# The seven errors and their displayException texts (Outbound.hs:46-82)
# ---------------------------------------------------------------------------


async def _err_case(reg: ResourceRegistry, case: str) -> Any:
    client = outbound(mempool_of([1, 2, 3]), 10, reg)
    if case == "acked":
        return await _try(client.recv_msg_request_tx_ids(True, 1, 1))
    if case == "too_many":  # ProtocolErrorRequestedTooManyTxids 10 10 10
        client = outbound(mempool_of(list(range(1, 11))), 10, reg)
        assert len(await client.recv_msg_request_tx_ids(True, 0, 10)) == 10
        return await _try(client.recv_msg_request_tx_ids(False, 0, 10))
    if case == "nothing":
        return await _try(client.recv_msg_request_tx_ids(True, 0, 0))
    if case == "blocking":
        await client.recv_msg_request_tx_ids(True, 0, 1)
        return await _try(client.recv_msg_request_tx_ids(True, 0, 1))
    if case == "non_blocking":
        return await _try(client.recv_msg_request_tx_ids(False, 0, 1))
    if case == "unavailable":
        await client.recv_msg_request_tx_ids(True, 0, 1)
        return await _try(client.recv_msg_request_txs([9]))
    assert case == "duplicate"
    await client.recv_msg_request_tx_ids(True, 0, 2)
    return await _try(client.recv_msg_request_txs([2, 2]))


ERRORS = [
    (
        "acked",
        ob.ProtocolErrorAckedTooManyTxids,
        "The peer tried to acknowledged more txids than are available to do so.",
    ),
    (
        "too_many",
        ob.ProtocolErrorRequestedTooManyTxids,
        "The peer requested NumTxIdsToReq 10 txids which would put the total in flight over "
        "the limit of NumTxIdsToAck 10. Number of unacked txids 10",
    ),
    ("nothing", ob.ProtocolErrorRequestedNothing, "The peer requested zero txids."),
    (
        "blocking",
        ob.ProtocolErrorRequestBlocking,
        "The peer made a blocking request for more txids when there are still unacknowledged "
        "txids. It should have used a non-blocking request.",
    ),
    (
        "non_blocking",
        ob.ProtocolErrorRequestNonBlocking,
        "The peer made a non-blocking request for more txids when there are no "
        "unacknowledged txids. It should have used a blocking request.",
    ),
    (
        "unavailable",
        ob.ProtocolErrorRequestedUnavailableTx,
        "The peer requested a transaction which is not available, either because it was "
        "never available or because it was previously requested.",
    ),
    ("duplicate", ob.ProtocolErrorDuplicateTxIds, "The peer requested duplicate txIds: 2"),
]


@pytest.mark.parametrize(("case", "cls", "text"), ERRORS, ids=[e[0] for e in ERRORS])
def test_each_error_and_its_display_exception(case: str, cls: type, text: str) -> None:
    """Every constructor, from a minimal state, with its ``displayException`` (Outbound.hs:58-82).

    ``show`` of ``NumTxIdsToReq``/``NumTxIdsToAck`` is ``Quiet``'s
    (Type.hs:140-152): the constructor and the number, no record syntax.
    The vectors confirm every text against the Haskell build.
    """
    err = run(lambda reg: _err_case(reg, case))
    assert type(err) is cls
    assert isinstance(err, ob.TxSubmissionProtocolError)
    assert str(err) == text


def test_requested_too_many_carries_its_numbers() -> None:
    """``ProtocolErrorRequestedTooManyTxids reqNo unackedNo maxUnacked`` (Outbound.hs:116-122)."""
    err = run(lambda reg: _err_case(reg, "too_many"))
    assert (err.req_no, err.unacked_no, err.max_unacked) == (10, 10, 10)


# ---------------------------------------------------------------------------
# The order of the checks (Outbound.hs:112-194)
# ---------------------------------------------------------------------------


def test_ack_check_comes_before_the_window_check() -> None:
    """``ackNo > length unackedSeq`` is checked first (Outbound.hs:113-114), then the window (116-122)."""
    replies, err = run_requests(1, 5, [(True, 2, 100)])
    assert replies == []
    assert isinstance(err, ob.ProtocolErrorAckedTooManyTxids)


def test_non_blocking_ack_zero_req_zero_is_requested_nothing() -> None:
    """``reqNo == 0 && ackNo == 0`` (Outbound.hs:183-184) before the empty-window check (185-186)."""
    replies, err = run_requests(10, 5, [(False, 0, 0)])
    assert isinstance(err, ob.ProtocolErrorRequestedNothing)


def test_non_blocking_ack_all_req_zero_is_request_non_blocking() -> None:
    """``ack 1 req 0`` with one unacked: the window is empty after the ack (Outbound.hs:128, 185-186)."""
    replies, err = run_requests(10, 5, [(True, 0, 1), (False, 1, 0)])
    assert replies == [[1]]
    assert isinstance(err, ob.ProtocolErrorRequestNonBlocking)


def test_blocking_req_zero_is_requested_nothing_before_blocking() -> None:
    """Blocking ``reqNo == 0`` (Outbound.hs:159-160) before the non-empty window (161-162)."""
    replies, err = run_requests(10, 5, [(True, 0, 1), (True, 0, 0)])
    assert isinstance(err, ob.ProtocolErrorRequestedNothing)


def test_window_counts_the_acknowledged_entries_out() -> None:
    """``unackedNo - ackNo + reqNo > maxUnacked`` (Outbound.hs:118-122): an ack frees room in the same request."""
    replies, err = run_requests(3, 10, [(True, 0, 3), (False, 2, 2), (False, 0, 1)])
    assert replies == [[1, 2, 3], [4, 5]]
    assert isinstance(err, ob.ProtocolErrorRequestedTooManyTxids)
    assert (err.req_no, err.unacked_no, err.max_unacked) == (1, 3, 3)


def test_failed_check_commits_nothing() -> None:
    """An exception ends the client before ``client'`` is built (Outbound.hs:113-153): no state changes."""

    async def main(reg: ResourceRegistry) -> Any:
        client = outbound(mempool_of([1, 2, 3]), 3, reg)
        await client.recv_msg_request_tx_ids(True, 0, 2)
        before = (client.requested_idxs, client.unacked, client.last_idx)
        await _try(client.recv_msg_request_tx_ids(False, 1, 5))
        await _try(client.recv_msg_request_txs([3]))
        return before, (client.requested_idxs, client.unacked, client.last_idx)

    before, after = run(main)
    assert before == after == (frozenset(), ((1, 0), (2, 1)), 1)


# ---------------------------------------------------------------------------
# lookupTxIds: foldr, the requested indices, removed txs (Outbound.hs:196-255)
# ---------------------------------------------------------------------------


def test_lookup_runs_right_to_left_duplicate_wins() -> None:
    """``foldr lookupTxIds`` (Outbound.hs:238-241) checks the last txid first.

    Window ``[(x, 0)]``; a request ``[y, x, x]`` with ``y`` never announced:
    the last ``x`` is found, the middle ``x`` is in ``seen`` (219-220) and
    raises ``ProtocolErrorDuplicateTxIds x`` before ``y`` is looked at. A
    left-to-right loop would raise ``ProtocolErrorRequestedUnavailableTx``.
    """

    async def main(reg: ResourceRegistry) -> Any:
        client = outbound(mempool_of([7]), 10, reg)
        await client.recv_msg_request_tx_ids(True, 0, 1)
        return await _try(client.recv_msg_request_txs([99, 7, 7]))

    err = run(main)
    assert isinstance(err, ob.ProtocolErrorDuplicateTxIds)
    assert err.txid == 7


def test_lookup_right_to_left_unavailable_wins() -> None:
    """``[x, y]`` with ``y`` unknown: ``y`` is checked first, ``ProtocolErrorRequestedUnavailableTx`` (229-230)."""

    async def main(reg: ResourceRegistry) -> Any:
        client = outbound(mempool_of([7]), 10, reg)
        await client.recv_msg_request_tx_ids(True, 0, 1)
        return await _try(client.recv_msg_request_txs([7, 99]))

    assert isinstance(run(main), ob.ProtocolErrorRequestedUnavailableTx)


def test_reply_keeps_request_order_and_marks_indices_requested() -> None:
    """``idx : idxs`` under ``foldr`` is the request order (222-223); the indices join ``requestedIdxs`` (243-244)."""

    async def main(reg: ResourceRegistry) -> Any:
        client = outbound(mempool_of([5, 6, 7]), 10, reg)
        await client.recv_msg_request_tx_ids(True, 0, 3)
        txs = await client.recv_msg_request_txs([7, 5])
        return [t.txid for t in txs], client.requested_idxs

    assert run(main) == ([7, 5], frozenset({2, 0}))


def test_empty_request_returns_nothing() -> None:
    """``foldr`` over ``[]`` is ``Right ([], {})``: an empty reply, no error."""

    async def main(reg: ResourceRegistry) -> Any:
        client = outbound(mempool_of([5]), 10, reg)
        await client.recv_msg_request_tx_ids(True, 0, 1)
        return await client.recv_msg_request_txs([])

    assert run(main) == []


def test_removed_tx_is_omitted_but_stays_requested() -> None:
    """``mapMaybe mempoolLookupTx`` (Outbound.hs:246-249) omits a tx that left the mempool.

    Its index still joins ``requestedIdxs``: asking again is
    ``ProtocolErrorDuplicateTxIds`` (225-227); once acknowledged, the txid is
    gone from the window and asking is ``ProtocolErrorRequestedUnavailableTx``.
    """

    async def main(reg: ResourceRegistry) -> Any:
        mp = mempool_of([5, 6])
        client = outbound(mp, 10, reg)
        await client.recv_msg_request_tx_ids(True, 0, 2)

        def remove(tx: Any) -> None:
            ms = tx.read(mp.var)
            tx.write(
                mp.var,
                sm.MempoolSeq(
                    ms.mempool_set - {5},
                    tuple(w for w in ms.mempool_seq if w.get_tx.txid != 5),
                    ms.next_idx,
                ),
            )

        atomically(remove)
        first = [t.txid for t in await client.recv_msg_request_txs([5, 6])]
        again = await _try(client.recv_msg_request_txs([5]))
        await client.recv_msg_request_tx_ids(False, 1, 0)
        after_ack = await _try(client.recv_msg_request_txs([5]))
        return first, again, after_ack

    first, again, after_ack = run(main)
    assert first == [6]
    assert isinstance(again, ob.ProtocolErrorDuplicateTxIds) and again.txid == 5
    assert isinstance(after_ack, ob.ProtocolErrorRequestedUnavailableTx)


def test_ack_releases_requested_indices() -> None:
    """``requestedIdxs Set.\\\\ (snd <$> droppedSeq)`` (Outbound.hs:128-130)."""

    async def main(reg: ResourceRegistry) -> Any:
        client = outbound(mempool_of([5, 6, 7]), 10, reg)
        await client.recv_msg_request_tx_ids(True, 0, 3)
        await client.recv_msg_request_txs([5, 6])
        await client.recv_msg_request_tx_ids(False, 1, 0)
        return client.requested_idxs, client.unacked

    assert run(main) == (frozenset({1}), ((6, 1), (7, 2)))


def test_traces_of_a_txs_request() -> None:
    """``TraceTxSubmissionOutboundRecvMsgRequestTxs`` then ``...SendMsgReplyTxs`` (Outbound.hs:200, 253)."""

    async def main(reg: ResourceRegistry) -> list[Any]:
        events: list[Any] = []
        client = outbound(mempool_of([5, 6]), 10, reg, tracer=events.append)
        await client.recv_msg_request_tx_ids(True, 0, 2)
        await client.recv_msg_request_txs([6])
        await _try(client.recv_msg_request_txs([9]))
        return events

    assert run(main) == [
        ob.TraceTxSubmissionOutboundRecvMsgRequestTxs((6,)),
        ob.TraceTxSubmissionOutboundSendMsgReplyTxs((Tx(6),)),
        ob.TraceTxSubmissionOutboundRecvMsgRequestTxs((9,)),
    ]


# ---------------------------------------------------------------------------
# The blocking wait: timeoutWithControlMessage (ControlMessage.hs:43-55)
# ---------------------------------------------------------------------------


def _waiting_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == ob.OUTBOUND_THREAD_LABEL]


async def _until_waiting(task: asyncio.Task[Any]) -> None:
    for _ in range(500):
        if _waiting_threads() or task.done():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the request never started waiting")


def test_blocking_wait_wakes_when_a_tx_arrives() -> None:
    """``check (not (null (mempoolTxIdsAfter lastIdx)))`` retries until the mempool ``TVar`` changes (164-169)."""

    async def main(reg: ResourceRegistry) -> Any:
        mp = sm.new(tx_id, [])  # nextIdx 0 (Simple.hs:79); `empty` starts at -1
        client = outbound(mp, 10, reg)
        task = asyncio.ensure_future(client.recv_msg_request_tx_ids(True, 0, 2))
        await _until_waiting(task)
        assert not task.done()

        def add(tx: Any) -> None:
            ms = tx.read(mp.var)
            w = sm.WithIndex(ms.next_idx, Tx(42, 7))
            tx.write(
                mp.var, sm.MempoolSeq(ms.mempool_set | {42}, (*ms.mempool_seq, w), ms.next_idx + 1)
            )

        atomically(add)
        reply = await asyncio.wait_for(task, 10)
        return reply, client.unacked, client.last_idx

    assert run(main) == ([(42, 7)], ((42, 0),), 0)


def test_terminate_while_waiting_is_msg_done() -> None:
    """``Terminate -> return Nothing`` (ControlMessage.hs:52), then ``SendMsgDone ()`` (Outbound.hs:172).

    vibe's control message is not a ``TVar``: the setter calls
    ``wake_retrying`` so the waiting transaction re-runs at once (gap entry
    "the tx-submission outbound sees Terminate at its next STM re-run").
    """
    control = {"msg": ControlMessage.CONTINUE}

    async def main(reg: ResourceRegistry) -> Any:
        client = outbound(sm.new(tx_id, []), 10, reg, control=lambda: control["msg"])
        task = asyncio.ensure_future(client.recv_msg_request_tx_ids(True, 0, 2))
        await _until_waiting(task)
        control["msg"] = ControlMessage.TERMINATE
        wake_retrying()
        return await asyncio.wait_for(task, 10), client.last_idx

    assert run(main) == (None, -1)


def test_terminate_wins_over_available_txs() -> None:
    """The left branch of ``orElse`` is tried first (ControlMessage.hs:48-55): ``Terminate`` with txs is ``MsgDone``."""

    async def main(reg: ResourceRegistry) -> Any:
        client = outbound(mempool_of([1, 2]), 10, reg, control=lambda: ControlMessage.TERMINATE)
        return await client.recv_msg_request_tx_ids(True, 0, 2)

    assert run(main) is None


def test_quiesce_waits_like_continue() -> None:
    """``Quiesce -> retry`` (ControlMessage.hs:54): with txs the right branch answers."""

    async def main(reg: ResourceRegistry) -> Any:
        client = outbound(mempool_of([1, 2]), 10, reg, control=lambda: ControlMessage.QUIESCE)
        return await client.recv_msg_request_tx_ids(True, 0, 1)

    assert run(main) == [(1, 100)]


def test_non_blocking_request_ignores_the_control_message() -> None:
    """The non-blocking branch reads the mempool in a plain ``atomically`` (Outbound.hs:188-191)."""

    async def main(reg: ResourceRegistry) -> Any:
        client = outbound(mempool_of([1, 2]), 10, reg)
        await client.recv_msg_request_tx_ids(True, 0, 1)
        client._control_message = lambda: ControlMessage.TERMINATE  # noqa: SLF001
        return await client.recv_msg_request_tx_ids(False, 0, 1)

    assert run(main) == [(2, 100)]


def test_cancelled_wait_leaves_no_thread() -> None:
    """Cancelling a waiting request cancels its registry thread; the state is unchanged."""

    async def main(reg: ResourceRegistry) -> Any:
        client = outbound(sm.new(tx_id, []), 10, reg)
        task = asyncio.ensure_future(client.recv_msg_request_tx_ids(True, 0, 1))
        await _until_waiting(task)
        assert len(_waiting_threads()) == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for _ in range(500):
            if not _waiting_threads():
                break
            await asyncio.sleep(0.01)
        return _waiting_threads(), client.unacked, client.last_idx

    assert run(main) == ([], (), -1)


# ---------------------------------------------------------------------------
# The driver: txSubmissionClientPeer (Client.hs:85-109)
# ---------------------------------------------------------------------------


def test_driver_sends_init_then_answers_and_ends_with_done() -> None:
    """``Yield MsgInit``, then ``MsgReplyTxIds``/``MsgReplyTxs``, ``SendMsgDone`` -> ``MsgDone`` (Client.hs:88-109)."""
    control = {"msg": ControlMessage.CONTINUE}

    async def main(reg: ResourceRegistry) -> list[Any]:
        out_end, in_end = channel_pair()
        client = outbound(mempool_of([3, 4]), 10, reg, control=lambda: control["msg"])
        task = asyncio.ensure_future(ob.run_tx_submission_outbound(out_end, client, codec=CODEC))
        got: list[Any] = [CODEC.decode(await in_end.recv())]
        await in_end.send(CODEC.encode(ts.MsgRequestTxIds(True, 0, 2)))
        got.append(CODEC.decode(await in_end.recv()))
        await in_end.send(CODEC.encode(ts.MsgRequestTxs((4,))))
        got.append(CODEC.decode(await in_end.recv()))
        control["msg"] = ControlMessage.TERMINATE
        await in_end.send(CODEC.encode(ts.MsgRequestTxIds(True, 2, 1)))
        got.append(CODEC.decode(await in_end.recv()))
        await asyncio.wait_for(task, 10)
        return got

    assert run(main) == [
        ts.MsgInit(),
        ts.MsgReplyTxIds(((3, 100), (4, 100))),
        ts.MsgReplyTxs((Tx(4),)),
        ts.MsgDone(),
    ]


def test_driver_propagates_the_protocol_error() -> None:
    """The client's exception leaves ``runPeerWithLimits`` (the mux then takes the connection down)."""

    async def main(reg: ResourceRegistry) -> Any:
        out_end, in_end = channel_pair()
        client = outbound(mempool_of([3]), 10, reg)
        task = asyncio.ensure_future(ob.run_tx_submission_outbound(out_end, client, codec=CODEC))
        await in_end.recv()
        await in_end.send(CODEC.encode(ts.MsgRequestTxIds(False, 0, 1)))
        return await _try(asyncio.wait_for(task, 10))

    assert isinstance(run(main), ob.ProtocolErrorRequestNonBlocking)


# ---------------------------------------------------------------------------
# The STM reader accessor (vibe-only) and the node's reader
# ---------------------------------------------------------------------------


def test_readers_implement_the_stm_accessor() -> None:
    """Every reader the outbound can be given has ``mempool_get_snapshot_stm``."""
    from vibe.cardano.mempool.tx_submission import MempoolReader

    readers = [
        sm.get_reader(tx_id, tx_size, sm.empty()),
        EmptyMempoolReader(),
        map_tx_submission_mempool_reader(lambda t: t, EmptyMempoolReader()),
    ]
    for r in readers:
        assert isinstance(r, TxSubmissionMempoolReaderSTM)
    assert callable(MempoolReader.mempool_get_snapshot_stm)
    assert EmptyMempoolReader().mempool_zero_idx == 0
    assert atomically(EmptyMempoolReader().mempool_get_snapshot_stm).mempool_tx_ids_after(0) == []


def test_simple_mempool_reader_is_haskells() -> None:
    """``Mempool.Simple.getReader`` (Simple.hs:89-125): zero index ``-1``, ``idx > idx'``, lookup by index."""
    mp = sm.new(tx_id, [Tx(5, 1), Tx(6, 2)])
    r = sm.get_reader(tx_id, tx_size, mp)
    assert r.mempool_zero_idx == -1
    snap = atomically(r.mempool_get_snapshot_stm)
    assert snap.mempool_tx_ids_after(-1) == [(5, 0, 1), (6, 1, 2)]
    assert snap.mempool_tx_ids_after(0) == [(6, 1, 2)]
    assert snap.mempool_lookup_tx(1) == Tx(6, 2)
    assert snap.mempool_lookup_tx(2) is None
    assert snap.mempool_has_tx(5) and not snap.mempool_has_tx(7)
    assert sm.read(mp) == [Tx(5, 1), Tx(6, 2)]
    assert atomically(lambda t: t.read(sm.empty().var)) == sm.MempoolSeq(frozenset(), (), -1)


def test_node_mempool_reader_end_to_end() -> None:
    """``hTxSubmissionClient``'s reader (NodeToNode.hs:336-347) over the mock-ledger mempool.

    ``mapTxSubmissionMempoolReader txForgetValidated (getMempoolReader
    getMempool)``: a waiting blocking request wakes when ``addTx`` commits,
    and announces ``(txId, ticket, txWireSize)`` as the snapshot gives them
    (``convertSnapshot``, NodeKernel.hs:590-609); the requested tx is the
    ``GenTx``.
    """
    from vibe.cardano.mempool.api import AddTxOnBehalfOf, NoMempoolCapacityBytesOverride
    from vibe.cardano.mempool.init import open_mempool_without_sync_thread
    from vibe.cardano.mempool.internal_state import MempoolClock
    from vibe.cardano.node.kernel_api import get_mempool_reader
    from vibe.cardano.testing import mock_ledger as m
    from vibe.core.stm import TVar

    inst = m.SimpleBlockMempool()
    cfg = m.MockConfig()

    def mk(ins: list[tuple[bytes, int]], outs: list[tuple[str, int]]) -> Any:
        return m.mk_simple_gen_tx(m.MockTx(m.DO_NOT_EXPIRE, frozenset(ins), tuple(outs)))

    fan_out = mk([(m.mock_tx_id(m.genesis_tx(m.mk_addr_dist(5))), 0)], [("a", 50)] * 20)
    spend = [mk([(fan_out.simple_gen_tx_id, i)], [("b", 50)]) for i in range(2)]
    clock = m.SimClock()
    mp = open_mempool_without_sync_thread(
        inst,
        m.mock_ledger_interface(TVar(m.apply_tx_to_ledger(cfg, m.test_init_ledger(), fan_out))),
        cfg,
        NoMempoolCapacityBytesOverride(),
        None,
        (lambda _e: None),
        MempoolClock(clock.get_monotonic_time, clock.thread_delay),
    )

    async def main(reg: ResourceRegistry) -> Any:
        reader = map_tx_submission_mempool_reader(
            inst.tx_forget_validated, get_mempool_reader(mp, inst, reg)
        )
        assert isinstance(reader, TxSubmissionMempoolReaderSTM)
        client = ob.tx_submission_outbound(
            lambda _e: None, 10, reader, (), continue_forever, registry=reg
        )
        task = asyncio.ensure_future(client.recv_msg_request_tx_ids(True, 0, 3))
        await _until_waiting(task)
        assert not task.done()
        for tx in spend:
            await asyncio.to_thread(mp.add_tx, AddTxOnBehalfOf.ADD_TX_FOR_REMOTE_PEER, tx)
        first = await asyncio.wait_for(task, 10)
        snap = await reader.mempool_get_snapshot()
        rest = await client.recv_msg_request_tx_ids(False, 0, 2)
        txs = await client.recv_msg_request_txs([t for t, _ in first + rest])
        return first, rest, snap.mempool_tx_ids_after(reader.mempool_zero_idx), txs

    first, rest, all_after, txs = run(main)
    # the wait wakes on the first commit, or later: every tx is announced once, in ticket order
    assert first + rest == [(t, s) for t, _, s in all_after]
    assert [t for t, _, _ in all_after] == [inst.tx_id(tx) for tx in spend]
    assert [i for _, i, _ in all_after] == [1, 2]
    assert txs == spend
