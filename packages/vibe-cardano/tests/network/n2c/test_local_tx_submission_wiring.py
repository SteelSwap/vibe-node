"""The node's LocalTxSubmission run (m7.8.10b): ``aTxSubmissionServer`` over the node mempool, against Haskell.

:func:`vibe.cardano.node.inbound_server.run_local_tx_submission_server` is
what the running N2C listener registers on mini-protocol 6. It is
``aTxSubmissionServer`` (ouroboros-consensus 88ae3dbc,
ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToClient.hs:455-465):
``runPeer cTxSubmissionCodec channel (localTxSubmissionServerPeer (pure
hTxSubmissionServer))`` with ``hTxSubmissionServer = localTxSubmissionServer
tracer getMempool`` (``mkHandlers``, NodeToClient.hs:132-141). Every test here
drives it over an in-memory channel pair.

The ``GenTx`` decoder of plan module m7.1.13 (:mod:`vibe.cardano.serialization.gentx`)
is still a stub, so most tests inject the envelope decoder
:func:`~vibe.cardano.network.txsubmission.cardano_codec.decode_wire_gentx`
(``decodeNS`` and ``unwrapCBORinCBOR``) into the codec, exactly as the m7.8.10a
tests do. The node itself never runs that decoder: it reads only the envelope
and the body hash, so it would let a 63-byte signature through
(:func:`test_no_n2c_path_accepts_a_short_signature` pins that the node's codec
is the production one).

Expectations, all Haskell-produced or transcribed from Haskell:

* the 12 ``MsgSubmitTx`` frames a live 11.2.4 node received and its answers
  (``tests/conformance/vectors/ledger/n2c_submit.jsonl``, m7.0.10b):
  ``control_valid`` answered ``8101``; nine frames (63-byte signatures) closed
  the connection with no reply;
* the vendored N2C golden ``ApplyTxErr_WrongEraShelley``
  (vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/QueryVersion3/CardanoNodeToClientVersion19),
  ``encodeNodeToClient`` of ``exampleApplyTxErrWrongEraShelley``
  (ouroboros-consensus-cardano Test/Consensus/Cardano/Examples.hs:439-454);
* ``addLocalTxs`` blocks while the mempool is full and the reply waits for it
  (Mempool/API.hs:369-375, Mempool/Update.hs:81-110);
* the codec reads the message with ``decodeListLen`` and ``decodeWord``
  (ouroboros-network f4bf3dd0, ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalTxSubmission/Codec.hs:146-169),
  so an indefinite-length array is a decoder failure (cborg's
  ``decodeListLen`` takes definite lengths only).

The vibe-only rule (``docs/specs/gaps/mempool.md``, VNODE-551): while the node's
mempool fails closed (until M7.8.9) a transaction it refused gets no reply at
all; the run ends with :class:`~vibe.cardano.mempool.node_ledger.MempoolFailClosedNoReply`
and the mux closes the connection. No non-Haskell reject bytes are ever sent.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
    CARDANO_NODE_TO_CLIENT_VERSION_19,
)
from vibe.cardano.consensus.hardfork.combinator.mempool import HardForkApplyTxErrWrongEra
from vibe.cardano.consensus.ledger.query import MismatchEraInfo, SingleEraInfo
from vibe.cardano.consensus.ledger.supports_mempool import (
    ApplyTxErrException,
    ByteSize32,
    ReapplyTxsResult,
    TxMeasure,
)
from vibe.cardano.consensus.miniprotocol.local_tx_submission import codec as consensus_codec
from vibe.cardano.consensus.shelley.mempool import AlonzoMeasure, ExUnitsNatural, RefScriptSize
from vibe.cardano.mempool import node_ledger as nl
from vibe.cardano.mempool.api import (
    MempoolCapacityBytesOverride,
    NoMempoolCapacityBytesOverride,
)
from vibe.cardano.mempool.init import MempoolImpl, open_mempool
from vibe.cardano.network.node_to_client.local_tx_submission import server as lts_server
from vibe.cardano.network.node_to_client.local_tx_submission import type as lts
from vibe.cardano.network.node_to_client.local_tx_submission.codec import (
    local_tx_submission_prefix_check,
)
from vibe.cardano.network.txsubmission.cardano_codec import (
    decode_wire_gentx,
    encode_wire_gentx,
)
from vibe.cardano.node import inbound_server
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import DecoderFailure
from vibe.core.protocols.runner import ChannelReader
from vibe.core.resource_registry import ResourceRegistry, with_registry
from vibe.core.stm import atomically

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[5]
GOLDEN = (
    ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "QueryVersion3/CardanoNodeToClientVersion19"
)
ROWS = [
    json.loads(x)
    for x in (ROOT / "tests/conformance/vectors/ledger/n2c_submit.jsonl").read_text().splitlines()
    if x.strip()
]
BY_LABEL = {r["label"]: r for r in ROWS}
CLOSED = [r for r in ROWS if r["node"]["outcome"] == "connection_closed"]
V19 = CARDANO_NODE_TO_CLIENT_VERSION_19


def _golden(name: str) -> bytes:
    path = GOLDEN / name
    if not path.is_file():  # pragma: no cover - the submodule is always checked out in CI
        pytest.skip("ouroboros-consensus submodule not checked out")
    return path.read_bytes()


def _sent(label: str) -> bytes:
    return bytes.fromhex(BY_LABEL[label]["sent_hex"])


def test_the_frozen_run_is_the_one_cited() -> None:
    """Twelve frames; nine closed by EOF with the node still running; ``control_valid`` got ``8101``."""
    assert len(ROWS) == 12
    assert len(CLOSED) == 9
    assert {r["label"] for r in CLOSED} == {
        "control_short",
        "control_short_after_valid",
        *(r["label"] for r in ROWS if r["label"].startswith("frozen_short_")),
    }
    for r in CLOSED:
        assert r["node"]["closed_by"] == "EOF" and r["node"]["running_after"] is True
        assert r["node"]["after"]["mempool_txs"] == r["node"]["before"]["mempool_txs"]
    assert BY_LABEL["control_valid"]["node"]["answer_hex"] == "8101"


# ---------------------------------------------------------------------------
# An in-memory channel pair (``createConnectedChannels``)
# ---------------------------------------------------------------------------


class _Pipe:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.sent: list[bytes] = []

    async def send(self, data: bytes) -> None:
        self.sent.append(data)
        await self.queue.put(data)


class _End:
    def __init__(self, out: _Pipe, inn: _Pipe) -> None:
        self.out, self.inn = out, inn

    async def send(self, data: bytes) -> None:
        await self.out.send(data)

    async def recv(self) -> bytes | None:
        return await self.inn.queue.get()


def _channels() -> tuple[_End, _End, _Pipe]:
    """(client end, server end, the server-to-client pipe)."""
    c2s, s2c = _Pipe(), _Pipe()
    return _End(c2s, s2c), _End(s2c, c2s), s2c


def _injected_codec() -> Any:
    """``cTxSubmissionCodec`` with the envelope decoder injected and the node's reject encoder."""
    return consensus_codec.default_codec_local_tx_submission(
        V19,
        decode_gentx=decode_wire_gentx,
        encode_gentx=encode_wire_gentx,
        encode_apply_tx_err=nl.encode_node_apply_tx_err(V19),
    )


async def _reply(client: _End, timeout: float = 10.0) -> bytes:
    reader = ChannelReader(client, prefix_check=local_tx_submission_prefix_check)
    return await asyncio.wait_for(reader.read(lts.StBusy), timeout)


# ---------------------------------------------------------------------------
# Test-only mempool instances (the M7.8.9 ledger stands in)
# ---------------------------------------------------------------------------


class _AcceptingCardanoMempool(nl.FailClosedCardanoMempool):
    """Test-only: every tx is valid, measured by its wire size."""

    def apply_tx(self, cfg: Any, wti: Any, slot: int, tx: Any, st: Any) -> tuple[Any, Any]:
        return st, tx

    def tx_measure_phase1(self, cfg: Any, st: Any, tx: Any) -> Any:
        return AlonzoMeasure(ByteSize32(nl.tx_wire_size(tx)), ExUnitsNatural(0, 0))

    def tx_measure_phase2(self, cfg: Any, st: Any, tx: Any) -> Any:
        return RefScriptSize.zero()

    def reapply_txs(self, cfg: Any, slot: int, txs: Any, st: Any) -> Any:
        return ReapplyTxsResult((), tuple(txs), st)


#: ``exampleEraMismatchShelley = MismatchEraInfo $ ML eraInfoByron (Z (LedgerEraInfo
#: eraInfoShelley))`` (Examples.hs:439-446): the tx is Byron's, the ledger Shelley's.
WRONG_ERA_SHELLEY = HardForkApplyTxErrWrongEra(
    MismatchEraInfo(0, SingleEraInfo("Byron"), 1, SingleEraInfo("Shelley"))
)


class _WrongEraCardanoMempool(nl.FailClosedCardanoMempool):
    """Test-only: ``txMeasure`` rejects with ``exampleApplyTxErrWrongEraShelley`` (Examples.hs:447-454)."""

    def tx_measure_phase1(self, cfg: Any, st: Any, tx: Any) -> Any:
        raise ApplyTxErrException(WRONG_ERA_SHELLEY)


_BIG_UNIT = TxMeasure(
    AlonzoMeasure(ByteSize32(1 << 20), ExUnitsNatural(0, 0)), RefScriptSize(ByteSize32(0))
)


def _open(
    reg: ResourceRegistry,
    instances: Any,
    unit: TxMeasure = _BIG_UNIT,
    override: Any = None,
) -> MempoolImpl:
    return open_mempool(
        instances,
        reg,
        nl.InterimNodeLedger().interface,
        nl.NodeMempoolConfig(unit),
        NoMempoolCapacityBytesOverride() if override is None else override,
        None,
        lambda _ev: None,
    )


def _txs(mp: MempoolImpl) -> list[Any]:
    return [v for v, _, _ in atomically(mp.get_snapshot).snapshot_txs]


async def _run_one(mp: MempoolImpl, frame: bytes, codec: Any) -> tuple[bytes | None, Any]:
    """Send ``frame`` to a fresh run; (the reply, or ``None`` if the run ended first; the run task)."""
    client, server, s2c = _channels()
    task = asyncio.ensure_future(
        inbound_server.run_local_tx_submission_server(server, mp, codec=codec)
    )
    await client.send(frame)
    reply = asyncio.ensure_future(_reply(client))
    await asyncio.wait({task, reply}, return_when=asyncio.FIRST_COMPLETED)
    if reply.done():
        return reply.result(), task
    reply.cancel()
    await asyncio.gather(reply, return_exceptions=True)
    assert s2c.sent == [], "the run wrote bytes and then ended"
    return None, task


async def _finish(client_frame_task: Any) -> None:
    client_frame_task.cancel()
    await asyncio.gather(client_frame_task, return_exceptions=True)


# ---------------------------------------------------------------------------
# 1. Accept: the frozen control_valid frame, MsgAcceptTx 8101
# ---------------------------------------------------------------------------


async def test_a_tx_the_mempool_admits_gets_the_node_s_accept() -> None:
    """``MempoolTxAdded`` is ``SubmitSuccess`` (LocalTxSubmission/Server.hs:30-36): the node's ``8101``."""
    row = BY_LABEL["control_valid"]
    with with_registry() as reg:
        mp = _open(reg, _AcceptingCardanoMempool())
        reply, task = await _run_one(mp, _sent("control_valid"), _injected_codec())
        assert reply is not None and reply.hex() == row["node"]["answer_hex"]
        await _finish(task)
        (vtx,) = _txs(mp)
        assert vtx.tx_bytes == bytes.fromhex(row["cbor"])
        assert vtx.tx_id.raw_hash.hex() == row["txid"]


async def test_msg_done_ends_the_run_with_haskell_s_result() -> None:
    """``MsgDone`` returns ``recvMsgDone`` (``()``) and no trailing bytes (Server.hs:56-70; Simple.hs:210)."""
    with with_registry() as reg:
        mp = _open(reg, _AcceptingCardanoMempool())
        client, server, s2c = _channels()
        task = asyncio.ensure_future(
            inbound_server.run_local_tx_submission_server(server, mp, codec=_injected_codec())
        )
        await client.send(b"\x81\x03")
        assert await asyncio.wait_for(task, 5) == (None, None)
        assert s2c.sent == []


# ---------------------------------------------------------------------------
# 2. A Haskell-golden reject
# ---------------------------------------------------------------------------


async def test_a_rejected_tx_gets_the_golden_apply_tx_err() -> None:
    """``MsgRejectTx`` carries ``encodeNodeToClient`` of the ``ApplyTxErr``: ``82 02`` and the golden."""
    golden = _golden("ApplyTxErr_WrongEraShelley")
    with with_registry() as reg:
        mp = _open(reg, _WrongEraCardanoMempool())
        reply, task = await _run_one(mp, _sent("control_valid"), _injected_codec())
        await _finish(task)
        assert reply == b"\x82\x02" + golden
        assert _txs(mp) == []


# ---------------------------------------------------------------------------
# 3. Fail closed: no reply
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("label", ["control_valid", "control_flip", "control_valid_again"])
async def test_fail_closed_mempool_sends_no_reply(label: str) -> None:
    """The fail-closed mempool's refusal is never put on the wire: the run raises, nothing is written."""
    with with_registry() as reg:
        mp, _ = nl.open_node_mempool(reg)
        reply, task = await _run_one(mp, _sent(label), _injected_codec())
        assert reply is None
        with pytest.raises(nl.MempoolFailClosedNoReply):
            await task
        assert _txs(mp) == []


def test_the_node_reject_encoder_refuses_only_the_fail_closed_error() -> None:
    """``_encode``: ``MempoolFailClosed`` raises; a ``HardForkApplyTxErr`` is ``encodeNodeToClient`` of it."""
    enc = nl.encode_node_apply_tx_err(V19)
    with pytest.raises(nl.MempoolFailClosedNoReply, match="M7.8.9"):
        enc(nl.FAIL_CLOSED)
    assert enc(WRONG_ERA_SHELLEY) == _golden("ApplyTxErr_WrongEraShelley")
    # The node's codec writes MsgRejectTx [2, ApplyTxErr] with it, at its default version and at V19.
    for codec in (nl.node_codec_local_tx_submission(), nl.node_codec_local_tx_submission(V19)):
        frame = codec.encode(lts.MsgRejectTx(WRONG_ERA_SHELLEY))
        assert frame == b"\x82\x02" + _golden("ApplyTxErr_WrongEraShelley")
        with pytest.raises(nl.MempoolFailClosedNoReply):
            codec.encode(lts.MsgRejectTx(nl.FAIL_CLOSED))


# ---------------------------------------------------------------------------
# 4. The production codec on the frozen frames
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("label", sorted(BY_LABEL))
async def test_the_node_codec_writes_nothing_for_any_frozen_frame_today(label: str) -> None:
    """The node's own codec (``node_codec_local_tx_submission``) over the fail-closed mempool: no reply, the run raised.

    Before m7.1.13 the ``GenTx`` stub raises; after it the nine short
    signatures are a ``DecoderFailure`` and the three decodable frames meet the
    fail-closed mempool. Either way the connection closes with no reply.
    """
    with with_registry() as reg:
        mp, _ = nl.open_node_mempool(reg)
        reply, task = await _run_one(mp, _sent(label), None)
        assert reply is None
        with pytest.raises(Exception):  # noqa: B017, PT011 - the class depends on m7.1.13
            await task
        assert _txs(mp) == []


# ---------------------------------------------------------------------------
# 5. A full mempool: the reply waits, the loop keeps running (N2C-09)
# ---------------------------------------------------------------------------


async def test_a_full_mempool_holds_the_reply_and_the_loop_runs() -> None:
    """``addLocalTxs`` blocks while there is no room (Update.hs:81-110); the reply waits until a removal frees it.

    The capacity is one unit (``MempoolCapacityBytesOverride 1``: ``max 1``
    of the rounded unit count, Capacity.hs:79-87), and the unit holds either
    transaction but not both. The second submission waits; a parallel
    coroutine keeps ticking; ``removeTxsEvenIfValid`` of the first frees the
    room, and the server answers ``MsgAcceptTx``.
    """
    a, b = _sent("control_valid"), _sent("frozen_short_38")
    a_size, b_size = len(a) - 2, len(b) - 2  # the GenTx after [0, ...]: its txWireSize
    unit_bytes = max(a_size, b_size)
    assert a_size + b_size > unit_bytes
    unit = TxMeasure(
        AlonzoMeasure(ByteSize32(unit_bytes), ExUnitsNatural(0, 0)), RefScriptSize(ByteSize32(0))
    )
    with with_registry() as reg:
        mp = _open(
            reg, _AcceptingCardanoMempool(), unit, MempoolCapacityBytesOverride(ByteSize32(1))
        )
        client, server, _ = _channels()
        task = asyncio.ensure_future(
            inbound_server.run_local_tx_submission_server(server, mp, codec=_injected_codec())
        )
        reader = ChannelReader(client, prefix_check=local_tx_submission_prefix_check)
        await client.send(a)
        assert (await asyncio.wait_for(reader.read(lts.StBusy), 10)).hex() == "8101"
        (va,) = _txs(mp)
        await client.send(b)
        pending = asyncio.ensure_future(reader.read(lts.StBusy))
        ticks = 0
        for _ in range(20):
            await asyncio.sleep(0.01)
            ticks += 1
        assert ticks == 20 and not pending.done() and not task.done()
        await asyncio.to_thread(mp.remove_txs_even_if_valid, [va.tx_id])
        assert (await asyncio.wait_for(pending, 10)).hex() == "8101"
        assert [v.tx_bytes for v in _txs(mp)] == [_tx_bytes(b)]
        await client.send(b"\x81\x03")
        assert await asyncio.wait_for(task, 5) == (None, None)


def _tx_bytes(frame: bytes) -> bytes:
    from vibe.cardano.network.node_to_client._cbor_codec import run_decoder

    gtx, rest = run_decoder(decode_wire_gentx, frame[2:])
    assert rest == b""
    return gtx.tx_bytes


# ---------------------------------------------------------------------------
# The codec's framing: an indefinite array is a decoder failure
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "data"),
    [
        (lts.StBusy, b"\x9f\x01\xff"),  # MsgAcceptTx, indefinite
        (lts.StIdle, b"\x9f\x03\xff"),  # MsgDone, indefinite
        (lts.StIdle, b"\x9f\x00" + _sent("control_valid")[2:] + b"\xff"),  # MsgSubmitTx
    ],
    ids=["accept", "done", "submit"],
)
def test_an_indefinite_message_array_is_a_codec_error(state: Any, data: bytes) -> None:
    """``decodeListLen`` (Codec.hs:150) takes a definite length only."""
    codec = _injected_codec()
    with pytest.raises(CodecError):
        codec.decode(state, data)


async def test_an_indefinite_submit_closes_the_run_at_its_head() -> None:
    """The prefix check fails on the ``9f`` head: ``DecoderFailure`` before the item ends."""
    with with_registry() as reg:
        mp = _open(reg, _AcceptingCardanoMempool())
        client, server, s2c = _channels()
        task = asyncio.ensure_future(
            inbound_server.run_local_tx_submission_server(server, mp, codec=_injected_codec())
        )
        await client.send(b"\x9f\x00")
        with pytest.raises(DecoderFailure):
            await asyncio.wait_for(task, 5)
        assert s2c.sent == [] and _txs(mp) == []


# ---------------------------------------------------------------------------
# The short-signature guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("label", [r["label"] for r in CLOSED])
async def test_no_n2c_path_accepts_a_short_signature(label: str) -> None:
    """The node's codec never answers a frame Haskell closed on, even over a mempool that admits everything.

    Haskell: the 64-byte ``SignedDSIGN`` read fails, ``decodeNodeToClient``
    of the ``GenTx`` fails, the codec throws ``DecoderFailure`` and the client
    sees EOF (the row's ``closed_by``). The node's codec is the production
    ``GenTx`` decoder (a stub until m7.1.13, which raises; afterwards a
    ``DecoderFailure``): the run must end with no reply. The contrast below is
    the hazard this guards against: the envelope decoder reads only the
    envelope and the body hash, so with it the same frame **is** accepted.
    """
    frame = _sent(label)
    with with_registry() as reg:
        mp = _open(reg, _AcceptingCardanoMempool())
        reply, task = await _run_one(mp, frame, None)
        assert reply is None, f"the node's codec answered {reply!r} to a short signature"
        with pytest.raises(Exception):  # noqa: B017, PT011 - the class depends on m7.1.13
            await task
        assert _txs(mp) == []
    with with_registry() as reg:
        mp = _open(reg, _AcceptingCardanoMempool())
        lenient, task = await _run_one(mp, frame, _injected_codec())
        await _finish(task)
        assert lenient == b"\x81\x01", "the envelope decoder must not be the node's (hazard)"


def test_mini_protocol_6_is_local_tx_submission() -> None:
    """``localTxSubmissionMiniProtocolNum = MiniProtocolNum 6`` (cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:127)."""
    assert inbound_server.LOCAL_TX_SUBMISSION_ID == lts_server.LOCAL_TX_SUBMISSION_ID == 6
    assert lts_server.LOCAL_TX_SUBMISSION_ID in inbound_server.N2C_PROTOCOL_IDS
