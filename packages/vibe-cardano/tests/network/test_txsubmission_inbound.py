"""The tx-submission Inbound V1 port, against Haskell's outbound side and V1.hs.

The strongest evidence is a port of Haskell's ``txSubmissionOutbound``
(ouroboros-network f4bf3dd0,
``ouroboros-network/lib/Ouroboros/Network/TxSubmission/Outbound.hs:96-256``;
``Outbound.hs`` below) run against the inbound side over the real codec and
runner. That outbound throws ``ProtocolErrorAckedTooManyTxids``,
``ProtocolErrorRequestedTooManyTxids``, ``ProtocolErrorRequestedNothing``,
``ProtocolErrorRequestBlocking``/``NonBlocking`` and
``ProtocolErrorRequestedUnavailableTx``/``DuplicateTxIds`` at an inbound that
breaks the protocol's rules, and it is what tears a connection down on a
Haskell peer. The property is Haskell's ``prop_txSubmission``
(``ouroboros-network/tests/lib/Test/Ouroboros/Network/TxSubmission/
AppV1.hs:146-205``): an inbound fed by an outbound mempool of unique txids
ends with the valid transactions, in order.

The scripted scenarios follow ``txSubmissionInbound`` (``ouroboros-network/
lib/Ouroboros/Network/TxSubmission/Inbound/V1.hs``; ``V1.hs`` below) step by
step; each says which lines it walks.
"""

from __future__ import annotations

import asyncio
import inspect
import itertools
import time
from dataclasses import dataclass, field

import cbor2
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.network.txsubmission import codec as ts
from vibe.cardano.network.txsubmission import inbound_v1 as v1
from vibe.cardano.network.txsubmission.cardano_codec import (
    WireGenTxId,
    cardano_codec_tx_submission2,
)
from vibe.cardano.network.txsubmission.null_mempool import (
    DiscardingMempoolWriter,
    EmptyMempoolReader,
)
from vibe.core.protocols.agency import PeerRole
from vibe.core.protocols.runner import ProtocolRunner

# ---------------------------------------------------------------------------
# Harness: the test protocol's Tx (Types.hs:76-93), a channel pair, a mempool
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Tx:
    """``Tx txid``: id, size, valid (``Test/Ouroboros/Network/TxSubmission/Types.hs:76-93``)."""

    txid: int
    size: int = 100
    valid: bool = True


def _enc_int(n: int) -> bytes:
    return cbor2.dumps(n)


def _dec_int(d: Decoder) -> int:
    return d.decode_int()


def _enc_tx(tx: Tx) -> bytes:
    return cbor2.dumps([tx.txid, tx.size, tx.valid])


def _dec_tx(d: Decoder) -> Tx:
    d.decode_list_len_of(3)
    return Tx(d.decode_int(), d.decode_word32(), d.decode_bool())


#: ``txSubmissionCodec2`` of the Haskell tests: ``Serialise`` txids and txs.
CODEC = ts.codec_tx_submission2(_enc_int, _dec_int, _enc_tx, _dec_tx)


class End:
    """One end of a connected channel pair (``createConnectedChannels``)."""

    def __init__(self, out: asyncio.Queue[bytes], inp: asyncio.Queue[bytes], log: list[bytes]):
        self._out, self._in, self.log = out, inp, log

    async def send(self, data: bytes) -> None:
        self.log.append(data)
        await self._out.put(data)

    async def recv(self) -> bytes:
        return await self._in.get()


def channel_pair() -> tuple[End, End, list[bytes]]:
    """The outbound end, the inbound end, and the inbound's sent bytes."""
    a: asyncio.Queue[bytes] = asyncio.Queue()
    b: asyncio.Queue[bytes] = asyncio.Queue()
    inbound_sent: list[bytes] = []
    return End(a, b, []), End(b, a, inbound_sent), inbound_sent


@dataclass
class Snapshot:
    txs: list[tuple[Tx, int]]

    def mempool_tx_ids_after(self, idx: int) -> list[tuple[int, int, int]]:
        return [(tx.txid, i, tx.size) for tx, i in self.txs if i > idx]

    def mempool_lookup_tx(self, idx: int) -> Tx | None:
        return next((tx for tx, i in self.txs if i == idx), None)

    def mempool_has_tx(self, tx_id: int) -> bool:
        return any(tx.txid == tx_id for tx, _ in self.txs)


@dataclass
class Mempool:
    """The test mempool (``Mempool/Simple.hs``) with its reader and writer.

    ``mempool_add_txs`` is ``getMempoolWriter`` of ``Types.hs:148-230``
    without tx chains: a tx already present is a duplicate, an invalid one
    is rejected, the rest are added in order.
    """

    txs: list[tuple[Tx, int]] = field(default_factory=list)
    next_idx: int = 1

    @classmethod
    def of(cls, txs: list[Tx]) -> Mempool:
        m = cls()
        for tx in txs:
            m.txs.append((tx, m.next_idx))
            m.next_idx += 1
        return m

    def contents(self) -> list[Tx]:
        return [tx for tx, _ in self.txs]

    async def mempool_get_snapshot(self) -> Snapshot:
        return Snapshot(list(self.txs))

    def mempool_zero_idx(self) -> int:
        return 0

    def tx_id(self, tx: Tx) -> int:
        return tx.txid

    async def mempool_add_txs(self, txs: list[Tx]) -> tuple[list[int], list[tuple[int, str]]]:
        accepted, rejected = [], []
        for tx in txs:
            if any(t.txid == tx.txid for t, _ in self.txs):
                rejected.append((tx.txid, "DuplicateTx"))
            elif not tx.valid:
                rejected.append((tx.txid, "InvalidTx"))
            else:
                self.txs.append((tx, self.next_idx))
                self.next_idx += 1
                accepted.append(tx.txid)
        return accepted, rejected


# ---------------------------------------------------------------------------
# A port of txSubmissionOutbound (Outbound.hs:96-256)
# ---------------------------------------------------------------------------


class OutboundProtocolError(Exception):
    """``TxSubmissionProtocolError`` of the outbound side (Outbound.hs:46-57)."""


async def tx_submission_outbound(
    channel: End, max_unacked: int, mempool: Mempool, *, done_when_drained: bool = True
) -> None:
    """``txSubmissionClientPeer (txSubmissionOutbound ...)``.

    The blocking wait of Outbound.hs:162-168 ends with ``SendMsgDone`` when
    the control message says ``Terminate``; here, when nothing is left to
    announce (``done_when_drained``), which is when the Haskell test's
    ``Terminate`` makes the difference.
    """
    runner = ProtocolRunner(
        role=PeerRole.Initiator,
        protocol=ts.TxSubmissionProtocol(),
        codec=CODEC,
        channel=channel,
        size_limits=ts.byte_limits_tx_submission2(),
        time_limits=ts.time_limits_tx_submission2(),
    )
    requested: set[int] = set()
    unacked: list[tuple[int, int]] = []
    last_idx = mempool.mempool_zero_idx()
    await runner.send_message(ts.MsgInit())
    while True:
        req = await runner.recv_message()
        if isinstance(req, ts.MsgRequestTxIds):
            ack, num = req.ack, req.req
            if ack > len(unacked):  # Outbound.hs:113-114
                raise OutboundProtocolError("ProtocolErrorAckedTooManyTxids")
            if len(unacked) - ack + num > max_unacked:  # Outbound.hs:116-122
                raise OutboundProtocolError(
                    f"ProtocolErrorRequestedTooManyTxids {num} {len(unacked)} {max_unacked}"
                )
            dropped, unacked = unacked[:ack], unacked[ack:]
            requested -= {i for _, i in dropped}
            if req.blocking:
                if num == 0:  # Outbound.hs:156-157
                    raise OutboundProtocolError("ProtocolErrorRequestedNothing")
                if unacked:  # Outbound.hs:158-159
                    raise OutboundProtocolError("ProtocolErrorRequestBlocking")
                new = (await mempool.mempool_get_snapshot()).mempool_tx_ids_after(last_idx)
                if not new:
                    assert done_when_drained
                    await runner.send_message(ts.MsgDone())
                    return
            else:
                if num == 0 and ack == 0:  # Outbound.hs:182-183
                    raise OutboundProtocolError("ProtocolErrorRequestedNothing")
                if not unacked:  # Outbound.hs:184-185
                    raise OutboundProtocolError("ProtocolErrorRequestNonBlocking")
                new = (await mempool.mempool_get_snapshot()).mempool_tx_ids_after(last_idx)
            new = new[:num]
            unacked += [(t, i) for t, i, _ in new]
            if new:
                last_idx = new[-1][1]
            await runner.send_message(ts.MsgReplyTxIds(tuple((t, s) for t, _, s in new)))
        else:
            assert isinstance(req, ts.MsgRequestTxs)
            idxs: list[int] = []
            seen: set[int] = set()
            for txid in req.txids:  # lookupTxIds, Outbound.hs:213-238
                if txid in seen:
                    raise OutboundProtocolError(f"ProtocolErrorDuplicateTxIds {txid}")
                entry = next((i for t, i in unacked if t == txid and i not in requested), None)
                if entry is not None:
                    idxs.append(entry)
                    seen.add(txid)
                elif any(t == txid for t, _ in unacked):
                    raise OutboundProtocolError(f"ProtocolErrorDuplicateTxIds {txid}")
                else:
                    raise OutboundProtocolError("ProtocolErrorRequestedUnavailableTx")
            requested |= set(idxs)
            snap = await mempool.mempool_get_snapshot()
            txs = [tx for tx in (snap.mempool_lookup_tx(i) for i in idxs) if tx is not None]
            await runner.send_message(ts.MsgReplyTxs(tuple(txs)))


async def simulate(
    outbound_txs: list[Tx], max_unacked: int, *, timeout: float = 20.0
) -> tuple[list[Tx], list[object]]:
    """``txSubmissionSimulation`` (AppV1.hs:62-144) without delays: returns the
    inbound mempool and the inbound's traces.
    """
    out_end, in_end, _ = channel_pair()
    inbound_mempool = Mempool()
    traces: list[object] = []
    outbound = asyncio.create_task(
        tx_submission_outbound(out_end, max_unacked, Mempool.of(outbound_txs))
    )
    inbound = asyncio.create_task(
        v1.run_tx_submission_inbound(
            in_end,
            CODEC,
            inbound_mempool,
            inbound_mempool,
            init_delay=None,
            max_unacked=max_unacked,
            tracer=traces.append,
        )
    )
    try:
        await asyncio.wait_for(asyncio.gather(outbound, inbound), timeout)
    finally:
        for t in (outbound, inbound):
            t.cancel()
    return inbound_mempool.contents(), traces


# ---------------------------------------------------------------------------
# prop_txSubmission (AppV1.hs:146-205)
# ---------------------------------------------------------------------------

txs_strategy = st.lists(
    st.builds(
        Tx,
        st.integers(min_value=-(2**31), max_value=2**31 - 1),
        st.integers(min_value=0, max_value=65536),
        st.sampled_from([True, True, True, False]),  # frequency 3:1 (Types.hs:108-110)
    ),
    min_size=1,
    max_size=40,
)


@settings(
    max_examples=60,
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.too_slow],
)
@given(
    max_unacked=st.one_of(st.integers(min_value=1, max_value=12), st.just(65535)),
    outbound_txs=txs_strategy,
)
def test_prop_tx_submission(max_unacked: int, outbound_txs: list[Tx]) -> None:
    """Haskell's ``prop_txSubmission`` over the V1 port: no protocol error on
    either side (an outbound error or an inbound one fails the run), and the
    four cases of AppV1.hs:180-205:

    * unique txids: the inbound mempool is the valid outbound txs, in order.
      Haskell asserts a prefix, because its run is cut off by ``Terminate``;
      this run ends only when the outbound has nothing left, so all of them;
    * duplicate txids, all valid: the inbound txids are a prefix of the
      unique outbound txids;
    * duplicate txids and invalid txs: completing without error is enough.
    """
    inbound, _ = asyncio.run(simulate(outbound_txs, max_unacked))
    unique_ids = list(dict.fromkeys(tx.txid for tx in outbound_txs))
    all_valid = all(tx.valid for tx in outbound_txs)
    valid = [tx for tx in outbound_txs if tx.valid]
    if len(unique_ids) == len(outbound_txs):
        assert inbound == valid
    elif all_valid:
        ids = [tx.txid for tx in inbound]
        assert ids == unique_ids[: len(ids)]


@pytest.mark.parametrize("max_unacked", [1, 2, 3, 10])
def test_hundred_txs_through_a_haskell_outbound(max_unacked: int) -> None:
    """Under load the inbound acknowledges as it goes; the old server's
    ``ack_count=0`` made the outbound throw ``ProtocolErrorRequestedTooManyTxids``
    on its second request (finding NET-3/TXSUB-ACK).
    """
    txs = [Tx(i, 200 + i) for i in range(100)]
    inbound, traces = asyncio.run(simulate(txs, max_unacked))
    assert inbound == txs
    assert isinstance(traces[-1], v1.TraceTxInboundTerminated)
    processed = [t for t in traces if isinstance(t, v1.TraceTxSubmissionProcessed)]
    assert sum(t.count.ptxc_accepted for t in processed) == 100


# ---------------------------------------------------------------------------
# Scripted scenarios (V1.hs step by step)
# ---------------------------------------------------------------------------


class Peer:
    """The outbound side driven by hand, on raw bytes: each inbound message
    arrives as one channel send, and replies are sent the same way. (A
    ``ProtocolRunner`` here would refuse to read the inbound's pipelined
    requests before answering the first.)
    """

    def __init__(self, end: End) -> None:
        self.end = end

    async def recv(self) -> object:
        return CODEC.decode(await asyncio.wait_for(self.end.recv(), 5))

    async def send(self, msg: object) -> None:
        await self.end.send(CODEC.encode(msg))


async def start(
    *,
    max_unacked: int = 10,
    reader: object | None = None,
    writer: object | None = None,
    init_delay: float | None = None,
) -> tuple[Peer, asyncio.Task[None], list[object], Mempool]:
    out_end, in_end, _ = channel_pair()
    mempool = Mempool()
    traces: list[object] = []
    task = asyncio.create_task(
        v1.run_tx_submission_inbound(
            in_end,
            CODEC,
            reader or mempool,
            writer or mempool,
            init_delay=init_delay,
            max_unacked=max_unacked,
            tracer=traces.append,
        )
    )
    peer = Peer(out_end)
    await peer.send(ts.MsgInit())
    return peer, task, traces, mempool


def test_first_request_is_blocking_ack_zero_req_min_three() -> None:
    """``serverIdle Zero`` with nothing available: ``SendMsgRequestTxIdsBlocking
    (numTxsToAcknowledge 0) (maxTxIdsToRequest `min` maxUnacked)`` (V1.hs:170-189).
    """

    async def run(max_unacked: int) -> object:
        peer, task, _, _ = await start(max_unacked=max_unacked)
        msg = await peer.recv()
        task.cancel()
        return msg

    assert asyncio.run(run(10)) == ts.MsgRequestTxIds(True, 0, 3)
    assert asyncio.run(run(2)) == ts.MsgRequestTxIds(True, 0, 2)


def test_done_after_a_blocking_request_ends_the_inbound() -> None:
    """``MsgDone`` -> ``TraceTxInboundTerminated`` and the server returns (V1.hs:186-187)."""

    async def run() -> list[object]:
        peer, task, traces, _ = await start()
        assert await peer.recv() == ts.MsgRequestTxIds(True, 0, 3)
        await peer.send(ts.MsgDone())
        await asyncio.wait_for(task, 5)
        return traces

    traces = asyncio.run(run())
    assert traces == [v1.TraceTxInboundCannotRequestMoreTxs(0), v1.TraceTxInboundTerminated()]


def test_ack_window_walkthrough() -> None:
    """Three txids announced, two then one fetched, then acknowledged.

    * Blocking reply ``[1, 2, 3]``: all available (V1.hs:345-402).
    * ``serverReqTxs Zero``: ``MsgRequestTxs [1, 2]`` (``Map.splitAt 2``),
      then ``serverReqTxIds``: ``min(10 - 3 - 0, 3) = 3`` -> non-blocking,
      ack 0, req 3 (V1.hs:404-448).
    * Replies not there yet and ``3`` still available: ``MsgRequestTxs [3]``
      and ``min(10 - 3 - 3, 3) = 3`` more (V1.hs:194-212, ``CollectPipelined
      (Just ..)``).
    * Nothing more to request: collect in order (V1.hs:214-219). The txs of
      1 and 2 acknowledge 2; the next request carries ``ack = 2``.
    """

    async def run() -> tuple[list[object], list[Tx]]:
        peer, task, _, mempool = await start()
        assert await peer.recv() == ts.MsgRequestTxIds(True, 0, 3)
        await peer.send(ts.MsgReplyTxIds(((1, 10), (2, 20), (3, 30))))
        sent = [await peer.recv() for _ in range(4)]
        assert sent == [
            ts.MsgRequestTxs((1, 2)),
            ts.MsgRequestTxIds(False, 0, 3),
            ts.MsgRequestTxs((3,)),
            ts.MsgRequestTxIds(False, 0, 3),
        ]
        # Replies in request order: txs 1, 2; no txids; tx 3; no txids.
        await peer.send(ts.MsgReplyTxs((Tx(1), Tx(2))))
        await peer.send(ts.MsgReplyTxIds(()))
        await peer.send(ts.MsgReplyTxs((Tx(3),)))
        await peer.send(ts.MsgReplyTxIds(()))
        after = [await peer.recv()]
        task.cancel()
        return after, mempool.contents()

    after, contents = asyncio.run(run())
    # All three acknowledged; window empty and nothing available, so a
    # blocking request acknowledging all three.
    assert after == [ts.MsgRequestTxIds(True, 3, 3)]
    assert contents == [Tx(1), Tx(2), Tx(3)]


#: Three era-wrapped ``GenTxId``s whose arrival, era and hash orders all differ.
#: ``TxId (GenTx (HardForkBlock xs))`` derives ``Ord`` from ``OneEraGenTxId``
#: (``HardFork/Combinator/Mempool.hs:559-562``), whose ``compare`` is
#: ``hardForkCompareGenTxId`` (``AcrossEras.hs:458-463``), for Cardano
#: ``compareCardanoGenTxId`` (``Cardano/CanHardFork.hs:289``): the 32-byte hash
#: as four big-endian ``Word64``s, the era ignored
#: (``OptimizedTxIdComparison.hs:56-63``). ``_B`` and ``_A`` share their first
#: word and differ in the second; ``_C`` is a Byron id with the largest hash.
_A = WireGenTxId(6, bytes(7) + b"\x02" + b"\xff" * 24)  # Conway
_B = WireGenTxId(5, bytes(7) + b"\x02" + bytes(23) + b"\x01")  # Babbage
_C = WireGenTxId(0, b"\xff" * 32, byron_tag=0)  # Byron, ByronTxId


def _wire_txid(era: int, raw_hash: bytes, byron_tag: int | None = None) -> bytes:
    """``encodeNodeToNode`` of a Cardano ``GenTxId``, written out: ``[era, h]``,
    Byron ``[0, [tag, h]]`` (SerialiseNodeToNode.hs:154-166; Byron/Ledger/Mempool.hs:365-374).
    """
    h = b"\x58\x20" + raw_hash
    if byron_tag is None:
        return bytes([0x82, era]) + h
    return bytes([0x82, 0x00, 0x82, byron_tag]) + h


@pytest.mark.parametrize("arrival", list(itertools.permutations((_A, _B, _C))))
def test_txs_are_requested_in_gentxid_order_not_arrival_order(
    arrival: tuple[WireGenTxId, ...],
) -> None:
    """``serverReqTxs``: ``Map.splitAt maxTxToRequest (availableTxids st)``
    (V1.hs:407-418), and the request carries ``Map.keys`` (TxSubmission2/
    Server.hs:130-135), so the txids go out in ``Ord GenTxId`` order, the
    hash's, whatever order the peer announced them in and whatever their eras.
    The bytes are ``encodeTxSubmission2``'s ``MsgRequestTxs`` (Codec.hs:346-350):
    ``[2, [_ ...]]`` with an indefinite list.
    """

    async def run() -> list[bytes]:
        codec = cardano_codec_tx_submission2()
        out_end, in_end, _ = channel_pair()
        task = asyncio.create_task(
            v1.run_tx_submission_inbound(
                in_end,
                codec,
                EmptyMempoolReader(),
                DiscardingMempoolWriter(),
                init_delay=None,
                tracer=lambda _ev: None,
            )
        )
        await out_end.send(codec.encode(ts.MsgInit()))
        recv = lambda: asyncio.wait_for(out_end.recv(), 5)  # noqa: E731
        assert codec.decode(await recv()) == ts.MsgRequestTxIds(True, 0, 3)
        await out_end.send(codec.encode(ts.MsgReplyTxIds(tuple((t, 100) for t in arrival))))
        sent = [await recv() for _ in range(4)]
        task.cancel()
        return sent

    sent = asyncio.run(run())
    first = _wire_txid(5, _B.raw_hash) + _wire_txid(6, _A.raw_hash)
    second = _wire_txid(0, _C.raw_hash, byron_tag=0)
    assert sent[0] == b"\x82\x02\x9f" + first + b"\xff"
    assert sent[2] == b"\x82\x02\x9f" + second + b"\xff"
    # The pipelined txid requests in between and after (V1.hs:426-448).
    assert sent[1] == sent[3] == cbor2.dumps([0, False, 0, 3])


def test_bundle_default_init_delay_is_the_inbound_default() -> None:
    """The responder bundle passes the node's ``defaultTxSubmissionInitDelay``."""
    from vibe.cardano.node.miniprotocol_bundle import launch_responder_bundle

    param = inspect.signature(launch_responder_bundle).parameters["tx_submission_init_delay"]
    assert param.default == v1.DEFAULT_TX_SUBMISSION_INIT_DELAY


def test_txids_already_in_the_mempool_are_not_requested_but_acknowledged() -> None:
    """``acknowledgeTxIds``: ``mempoolHasTx`` txids go to ``bufferedTxs`` as
    ``Nothing`` and are acknowledged without a request (V1.hs:361-394).
    """

    async def run() -> list[object]:
        mempool = Mempool.of([Tx(1), Tx(2)])
        peer, task, _, _ = await start(reader=mempool, writer=mempool)
        assert await peer.recv() == ts.MsgRequestTxIds(True, 0, 3)
        await peer.send(ts.MsgReplyTxIds(((1, 10), (2, 20))))
        msg = await peer.recv()
        task.cancel()
        return [msg]

    assert asyncio.run(run()) == [ts.MsgRequestTxIds(True, 2, 3)]


def test_more_txids_than_requested_is_a_protocol_error() -> None:
    """``ProtocolErrorTxIdsNotRequested`` (V1.hs:236-237)."""

    async def run() -> None:
        peer, task, _, _ = await start(max_unacked=2)
        assert await peer.recv() == ts.MsgRequestTxIds(True, 0, 2)
        await peer.send(ts.MsgReplyTxIds(((1, 1), (2, 2), (3, 3))))
        await asyncio.wait_for(task, 5)

    with pytest.raises(v1.ProtocolErrorTxIdsNotRequested):
        asyncio.run(run())


def test_a_tx_that_was_not_requested_is_a_protocol_error() -> None:
    """``ProtocolErrorTxNotRequested`` (V1.hs:268-269)."""

    async def run() -> None:
        peer, task, _, _ = await start()
        await peer.recv()
        await peer.send(ts.MsgReplyTxIds(((1, 1),)))
        assert await peer.recv() == ts.MsgRequestTxs((1,))
        await peer.send(ts.MsgReplyTxs((Tx(9),)))
        await asyncio.wait_for(task, 5)

    with pytest.raises(v1.ProtocolErrorTxNotRequested):
        asyncio.run(run())


def test_a_tx_the_peer_no_longer_has_is_acknowledged_anyway() -> None:
    """A requested tx missing from the reply is buffered as ``Nothing`` and
    acknowledged (V1.hs:274-287): the next request acks it and nothing is added.
    """

    async def run() -> tuple[object, list[Tx], list[object]]:
        peer, task, traces, mempool = await start(max_unacked=1)
        assert await peer.recv() == ts.MsgRequestTxIds(True, 0, 1)
        await peer.send(ts.MsgReplyTxIds(((5, 1),)))
        # Window full (1 unacked): no txid request pipelined with it.
        assert await peer.recv() == ts.MsgRequestTxs((5,))
        await peer.send(ts.MsgReplyTxs(()))
        msg = await peer.recv()
        task.cancel()
        return msg, mempool.contents(), traces

    msg, contents, traces = asyncio.run(run())
    assert msg == ts.MsgRequestTxIds(True, 1, 1)
    assert contents == []
    assert v1.TraceTxSubmissionProcessed(v1.ProcessedTxCount(0, 0)) in traces


def test_duplicate_txid_in_one_window_is_acknowledged_twice() -> None:
    """``live``: an acknowledged txid still in the window is re-buffered
    (V1.hs:296-301), so both of its entries are acknowledged.
    """

    async def run() -> object:
        peer, task, _, _ = await start()
        await peer.recv()
        await peer.send(ts.MsgReplyTxIds(((7, 1), (7, 1))))
        assert await peer.recv() == ts.MsgRequestTxs((7,))
        assert await peer.recv() == ts.MsgRequestTxIds(False, 0, 3)
        await peer.send(ts.MsgReplyTxs((Tx(7),)))
        await peer.send(ts.MsgReplyTxIds(()))
        msg = await peer.recv()
        task.cancel()
        return msg

    assert asyncio.run(run()) == ts.MsgRequestTxIds(True, 2, 3)


def test_init_delay_holds_the_first_request() -> None:
    """``threadDelay initDelay`` after ``MsgInit`` (V1.hs:139-143); the node's
    default is ``defaultTxSubmissionInitDelay = 60`` s (V2/Types.hs:856-857;
    cardano-node ``POM.hs:845``). Finding NET-19.
    """
    assert v1.DEFAULT_TX_SUBMISSION_INIT_DELAY == 60.0
    assert v1.MAX_UNACKNOWLEDGED_TX_IDS == 10  # V2/Policy.hs:94

    async def run(delay: float | None) -> float:
        t0 = time.monotonic()
        peer, task, _, _ = await start(init_delay=delay)
        await peer.recv()
        task.cancel()
        return time.monotonic() - t0

    assert asyncio.run(run(0.3)) >= 0.3
    assert asyncio.run(run(None)) < 0.3


def test_default_init_delay_is_sixty_seconds() -> None:
    """Nothing is requested in the first seconds with the default delay."""

    async def run() -> bool:
        out_end, in_end, sent = channel_pair()
        task = asyncio.create_task(
            v1.run_tx_submission_inbound(
                in_end, CODEC, EmptyMempoolReader(), DiscardingMempoolWriter()
            )
        )
        await Peer(out_end).send(ts.MsgInit())
        await asyncio.sleep(0.5)
        task.cancel()
        return sent == []

    assert asyncio.run(run())


# ---------------------------------------------------------------------------
# acknowledgeTxIds (V1.hs:345-402), transcribed
# ---------------------------------------------------------------------------


def _snapshot(*in_mempool: int) -> Snapshot:
    return Snapshot([(Tx(t), i) for i, t in enumerate(in_mempool, 1)])


def test_acknowledge_empty_reply_keeps_the_state() -> None:
    state = v1.ServerState(requested_tx_ids_in_flight=3, unacknowledged_tx_ids=[1])
    assert v1.acknowledge_tx_ids(state, [], {}, _snapshot()) is state


def test_acknowledge_partitions_by_mempool_and_window() -> None:
    state = v1.ServerState(
        unacknowledged_tx_ids=[1],
        available_txids={1: 10},
        num_txs_to_acknowledge=4,
    )
    new = v1.acknowledge_tx_ids(state, [2, 1, 3], {2: 20, 1: 11, 3: 30}, _snapshot(3))
    # 1 is already in the window: not available again (availableTxidsU);
    # 3 is in the mempool: ignored and buffered as Nothing.
    assert new.available_txids == {1: 10, 2: 20}
    assert new.buffered_txs == {3: None}
    assert new.unacknowledged_tx_ids == [1, 2, 1, 3]
    assert new.num_txs_to_acknowledge == 4


def test_acknowledge_leading_mempool_txids_are_acked_at_once() -> None:
    new = v1.acknowledge_tx_ids(v1.ServerState(), [3, 4, 5], {3: 1, 4: 1, 5: 1}, _snapshot(3, 4))
    assert new.unacknowledged_tx_ids == [5]
    assert new.num_txs_to_acknowledge == 2
    assert new.buffered_txs == {}
    assert new.available_txids == {5: 1}


def test_acknowledge_keeps_buffered_entries_still_in_the_window() -> None:
    """``bufferedTxs''`` deletes acked txids unless still in the window (V1.hs:397-402)."""
    new = v1.acknowledge_tx_ids(v1.ServerState(), [3, 3], {3: 1}, _snapshot(3))
    assert new.unacknowledged_tx_ids == []
    assert new.num_txs_to_acknowledge == 2
    new = v1.acknowledge_tx_ids(v1.ServerState(), [3, 4, 3], {3: 1, 4: 1}, _snapshot(3))
    assert new.unacknowledged_tx_ids == [4, 3]
    assert new.buffered_txs == {3: None}


# ---------------------------------------------------------------------------
# ProtocolRunner.try_collect: typed-protocols' ``Collect (Just k)``
# ---------------------------------------------------------------------------


def test_try_collect_is_collect_with_a_fallback() -> None:
    """``Collect (Just k') k`` runs ``k'`` when no reply is queued and
    collects otherwise (``tryReadTQueue``, typed-protocols
    ``Network/TypedProtocol/Driver.hs:315-323``).
    """
    from vibe.core.protocols.agency import ProtocolError

    async def run() -> None:
        out_end, in_end, _ = channel_pair()
        runner = ProtocolRunner(
            role=PeerRole.Responder,
            protocol=ts.TxSubmissionProtocol(),
            codec=CODEC,
            channel=in_end,
        )
        peer = Peer(out_end)
        with pytest.raises(ProtocolError):
            runner.try_collect()  # nothing outstanding
        await peer.send(ts.MsgInit())
        assert await runner.recv_message() == ts.MsgInit()
        await runner.send_message(ts.MsgRequestTxIds(True, 0, 1))
        await peer.recv()
        await peer.send(ts.MsgReplyTxIds(((1, 1),)))
        await runner.recv_message()
        await runner.send_pipelined(ts.MsgRequestTxs((1,)))
        assert runner.try_collect() is None  # not arrived yet
        assert await peer.recv() == ts.MsgRequestTxs((1,))
        await peer.send(ts.MsgReplyTxs((Tx(1),)))
        for _ in range(20):
            await asyncio.sleep(0)
            got = runner.try_collect()
            if got is not None:
                break
        assert got == ts.MsgReplyTxs((Tx(1),))
        assert runner.outstanding == 0
        await runner.aclose()

    asyncio.run(run())
