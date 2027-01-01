"""vibe's running N2C listener against a live cardano-node 11.2.4, byte for byte.

``run_n2c_server`` is started on a Unix socket and driven the way
``infra/ledger-oracle/scripts/n2c_handshake_capture.py`` drove a peerless
11.2.4 node (module m7.8.1a): one fresh connection per proposal, the proposal
sent as handshake SDUs (mini-protocol 0, initiator direction, at most 12,288
bytes each). The answers are the committed capture,
``tests/conformance/vectors/network/n2c_handshake.jsonl``:

* ``reply``: the node wrote these bytes; vibe must write the same ones;
* ``closed``: the node closed the connection with no reply (a decoder failure
  or the 5,760-byte limit, ``runHandshakeServer`` throws); vibe must too;
* ``no_reply``: the proposal was cut short and the node waited, with no reply
  and no close (``noTimeLimitsHandshake``,
  vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/Diffusion.hs:92-100).

What happens after the reply is read off the Haskell connection handler
(vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/
ConnectionHandler.hs:443-479): a refusal (``Left err``) ends the handler, so
the socket closes; an agreed version starts the mux on the socket; after a
version query the handler sleeps ``handshake_QUERY_SHUTDOWN_DELAY`` (20 s,
Protocol/Handshake.hs:279-283), but the connection manager ends the connection
first (ConnectionManager/Core.hs:903-905) and the server closes the socket
(Server.hs:241-248), so the socket closes right after the reply.

After the handshake the mux runs the four node-to-client mini-protocols
(5, 6, 7 and 9, ``nodeToClientProtocols``,
vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:147-189),
and a mini-protocol that throws fails the whole mux
(``MiniProtocolException``, vendor/ouroboros-network/network-mux/src/Network/Mux.hs:614-621),
which closes the socket.

Local tx-submission (mini-protocol 6) is the M7 port (m7.8.10b): with the
node's mempool the listener runs ``aTxSubmissionServer`` over it; a wrong head
closes the connection at once and the pre-M7 flat frame is a codec failure.
Since M7.8.9 the node's mempool reads the ChainDB's ledger: over the node's
ChainDB at the tip a live 11.2.4 node held
(``tests/conformance/vectors/ledger/n2c_submit.jsonl``), each of the 12 frames
that node received gets its answer on a fresh connection, byte for byte
(``MsgAcceptTx``, ``MsgRejectTx`` with the node's ``ApplyTxErr``, or EOF).

Local state-query (mini-protocol 7) is the M7 port (m7.8.12c): with the node's
``TopLevelConfig`` and the ported ChainDB (passed since M7.6.9d) the listener
runs ``aStateQueryServer`` over them; the served path is tested in
test_lsq_server.py.

Local tx-monitor (mini-protocol 9) is the M7 port (m7.8.11a): with the node's
mempool the listener answers the frozen live 11.2.4 LocalTxMonitor session
(``tests/conformance/vectors/network/n2c_sessions.jsonl``, m7.8.2a) byte for
byte, restarts after ``MsgDone``, and closes the connection on bytes the
codec rejects (``DecoderFailure``, Driver/Simple.hs:158-170).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import struct
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from vibe.cardano.node.inbound_server import run_n2c_server

pytestmark = [pytest.mark.conformance, pytest.mark.golden]

_ROOT = Path(__file__).resolve().parents[5]
_VECTORS = _ROOT / "tests" / "conformance" / "vectors" / "network"
ROWS = [
    json.loads(x) for x in (_VECTORS / "n2c_handshake.jsonl").read_text().splitlines() if x.strip()
]
META = json.loads((_VECTORS / "n2c_handshake.meta.json").read_text())
MAGIC = META["network_magic"]
_BY_LABEL = {r["label"]: r for r in ROWS}

#: The capture script's SDU size (n2c_handshake_capture.py ``SDU_MAX``).
SDU_MAX = 12288
_RESPONDER = 0x8000


def _sdus(protocol: int, data: bytes) -> bytes:
    """``data`` as initiator-direction SDUs (network-mux Codec.hs:39-53)."""
    out = b""
    for at in range(0, len(data), SDU_MAX):
        chunk = data[at : at + SDU_MAX]
        out += struct.pack(">IHH", 0, protocol, len(chunk)) + chunk
    return out


class Conn:
    """A raw client connection to the N2C socket."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer
        self.eof = False

    async def send(self, protocol: int, data: bytes) -> None:
        self.writer.write(_sdus(protocol, data))
        await self.writer.drain()

    async def read_sdu(self, timeout: float) -> tuple[int, bytes] | None:
        """The next SDU (``(mode|protocol, payload)``), ``None`` at EOF; raises on timeout."""
        try:
            header = await asyncio.wait_for(self.reader.readexactly(8), timeout)
            _ts, mode_proto, length = struct.unpack(">IHH", header)
            payload = await asyncio.wait_for(self.reader.readexactly(length), timeout)
        except asyncio.IncompleteReadError, ConnectionError:
            self.eof = True
            return None
        return mode_proto, payload

    async def read_handshake(self, want: int, timeout: float = 2.0) -> bytes:
        """Handshake bytes until ``want`` arrived or the connection ended."""
        buf = b""
        while len(buf) < want:
            sdu = await self.read_sdu(timeout)
            if sdu is None:
                break
            mode_proto, payload = sdu
            assert mode_proto == _RESPONDER | 0, f"unexpected SDU header {mode_proto:#06x}"
            buf += payload
        return buf

    async def closes_within(self, timeout: float) -> bool:
        """True if the server closes the connection within ``timeout`` (nothing else is sent)."""
        try:
            sdu = await self.read_sdu(timeout)
        except TimeoutError:
            return False
        assert sdu is None, f"unexpected SDU {sdu!r}"
        return True

    def close(self) -> None:
        self.writer.close()


@pytest.fixture
async def n2c_socket() -> AsyncIterator[str]:
    """``run_n2c_server`` on a fresh Unix socket, with no ChainDB, ``TopLevelConfig`` or mempool."""
    tmp = tempfile.mkdtemp(prefix="vn-n2c-")
    path = os.path.join(tmp, "node.socket")
    shutdown = asyncio.Event()
    task = asyncio.create_task(run_n2c_server(path, MAGIC, None, None, shutdown))
    for _ in range(500):
        if os.path.exists(path):
            break
        await asyncio.sleep(0.01)
    try:
        yield path
    finally:
        shutdown.set()
        await asyncio.wait_for(task, 10)
        shutil.rmtree(tmp, ignore_errors=True)


_SESSIONS = _VECTORS / "n2c_sessions.jsonl"
_SESSIONS_META = json.loads((_VECTORS / "n2c_sessions.meta.json").read_text())
_LTM_ROWS = [
    r
    for r in (json.loads(x) for x in _SESSIONS.read_text().splitlines() if x.strip())
    if r["session"] == "local-tx-monitor"
]
_DEVNET_PP = json.loads(
    (_ROOT / "tests/conformance/vectors/mempool/capacity_devnet.json").read_text()
)["protocol_parameters"]
LOCAL_TX_MONITOR = 9


@pytest.fixture
async def n2c_socket_mempool() -> AsyncIterator[str]:
    """``run_n2c_server`` with an empty mempool over the stand-in ledger, at the frozen session's tip.

    The frozen LocalTxMonitor session's tip (slot 1326) has no frozen ledger
    state, so the mempool runs over the shared stand-in
    (``vibe.cardano.testing.fakes.mempool_ledger``): the capacity of
    ``capacity_devnet.json``'s parameters (tests/mempool/test_capacity.py), a
    ledger tip at slot 1326 (so ``MsgAcquired`` carries 1327), and every tx
    refused per transaction.
    """
    from vibe.cardano.network.block import Point
    from vibe.cardano.testing.fakes.mempool_ledger import (
        FixedTipLedger,
        FixedTipLedgerState,
        capacity_unit_of_protocol_params,
        open_stand_in_mempool,
    )
    from vibe.core.resource_registry import with_registry

    tmp = tempfile.mkdtemp(prefix="vn-n2c-")
    path = os.path.join(tmp, "node.socket")
    shutdown = asyncio.Event()
    with with_registry() as reg:
        tip = Point(_SESSIONS_META["tip"]["slot"], b"\x5a" * 32)
        mempool, _ = open_stand_in_mempool(
            reg,
            ledger=FixedTipLedger(FixedTipLedgerState(tip)),
            capacity_unit=capacity_unit_of_protocol_params(_DEVNET_PP),
        )
        task = asyncio.create_task(run_n2c_server(path, MAGIC, None, mempool, shutdown))
        for _ in range(500):
            if os.path.exists(path):
                break
            await asyncio.sleep(0.01)
        try:
            yield path
        finally:
            shutdown.set()
            await asyncio.wait_for(task, 10)
            shutil.rmtree(tmp, ignore_errors=True)


async def _connect(path: str) -> Conn:
    reader, writer = await asyncio.open_unix_connection(path)
    return Conn(reader, writer)


async def _handshake_v23(path: str) -> Conn:
    """A connection on which ``NodeToClientV_23`` was agreed (the ``v23`` row)."""
    row = _BY_LABEL["v23"]
    conn = await _connect(path)
    await conn.send(0, bytes.fromhex(row["proposal_hex"]))
    assert (await conn.read_handshake(len(row["reply_hex"]) // 2)).hex() == row["reply_hex"]
    return conn


def test_capture_covers_every_outcome() -> None:
    """The capture is the 11.2.4 node's (38 proposals, all three outcomes)."""
    assert "11.2.4" in META["node_version"]
    assert len(ROWS) == 38
    assert {r["outcome"] for r in ROWS} == {"reply", "closed", "no_reply"}


@pytest.mark.parametrize("label", [r["label"] for r in ROWS])
async def test_listener_answers_like_haskell(n2c_socket: str, label: str) -> None:
    """Same proposal on a fresh connection, same answer as the 11.2.4 node."""
    row = _BY_LABEL[label]
    conn = await _connect(n2c_socket)
    try:
        await conn.send(0, bytes.fromhex(row["proposal_hex"]))
        if row["outcome"] == "reply":
            got = await conn.read_handshake(len(row["reply_hex"]) // 2)
            assert got.hex() == row["reply_hex"]
        elif row["outcome"] == "closed":
            # No reply, and the connection ends (EOF).
            assert await conn.closes_within(1.0), "the server kept the connection open"
        else:
            # No reply and no close: the server keeps waiting for the rest.
            assert not await conn.closes_within(0.5), "the server answered or closed"
    finally:
        conn.close()


def _reply_tag(row: dict) -> int:
    """The message key of a reply, ``[key, ...]`` (one-byte list head, small key)."""
    return bytes.fromhex(row["reply_hex"])[1]


_REFUSED = [r["label"] for r in ROWS if r["outcome"] == "reply" and _reply_tag(r) == 2]
_ACCEPTED = [r["label"] for r in ROWS if r["outcome"] == "reply" and _reply_tag(r) == 1]


@pytest.mark.parametrize("label", _REFUSED)
async def test_refusal_closes_the_connection(n2c_socket: str, label: str) -> None:
    """``MsgRefuse`` ends the connection handler (``Left !err``, ConnectionHandler.hs:443-446)."""
    row = _BY_LABEL[label]
    conn = await _connect(n2c_socket)
    try:
        await conn.send(0, bytes.fromhex(row["proposal_hex"]))
        assert (await conn.read_handshake(len(row["reply_hex"]) // 2)).hex() == row["reply_hex"]
        assert await conn.closes_within(1.0)
    finally:
        conn.close()


@pytest.mark.parametrize("label", _ACCEPTED)
async def test_agreed_version_keeps_the_connection(n2c_socket: str, label: str) -> None:
    """``MsgAcceptVersion`` starts the mux on the socket (ConnectionHandler.hs:447-474)."""
    row = _BY_LABEL[label]
    conn = await _connect(n2c_socket)
    try:
        await conn.send(0, bytes.fromhex(row["proposal_hex"]))
        assert (await conn.read_handshake(len(row["reply_hex"]) // 2)).hex() == row["reply_hex"]
        assert not await conn.closes_within(0.3)
    finally:
        conn.close()


async def test_query_reply_closes_the_connection(n2c_socket: str) -> None:
    """After ``MsgQueryReply`` the socket closes at once, as the 11.2.4 node's does.

    The handler writes ``HandshakeConnectionQuery`` and then sleeps
    ``handshake_QUERY_SHUTDOWN_DELAY`` (ConnectionHandler.hs:475-479), but the
    connection manager returns ``Disconnected`` for it
    (ConnectionManager/Core.hs:903-905) and the server closes the socket
    (Server.hs:241-248). The capture of the same proposal (row ``query``)
    traced the connection gone 37 µs after ``Send.QueryReply``. The bound is
    far below the 20 s delay, so a listener that held the connection fails.
    """
    row = _BY_LABEL["query"]
    conn = await _connect(n2c_socket)
    try:
        await conn.send(0, bytes.fromhex(row["proposal_hex"]))
        assert (await conn.read_handshake(len(row["reply_hex"]) // 2)).hex() == row["reply_hex"]
        assert await conn.closes_within(2.0), "the listener held the version-query connection"
    finally:
        conn.close()


def test_query_shutdown_delay_is_haskells() -> None:
    """``handshake_QUERY_SHUTDOWN_DELAY = 20`` (Protocol/Handshake.hs:282-283)."""
    from vibe.cardano.network.handshake import server as srv

    assert srv.HANDSHAKE_QUERY_SHUTDOWN_DELAY_S == 20.0


async def test_proposal_in_two_sdus_is_answered(n2c_socket: str) -> None:
    """The driver keeps reading until the proposal is complete (``runDecoderWithLimit``,
    Driver/Limits.hs:281-330, over ``bearerAsChannel``, network-mux Types.hs:507-518).
    """
    row = _BY_LABEL["v23"]
    proposal = bytes.fromhex(row["proposal_hex"])
    conn = await _connect(n2c_socket)
    try:
        await conn.send(0, proposal[:4])
        assert not await conn.closes_within(0.2)
        await conn.send(0, proposal[4:])
        assert (await conn.read_handshake(len(row["reply_hex"]) // 2)).hex() == row["reply_hex"]
    finally:
        conn.close()


async def test_handshake_protocol_is_not_in_the_mux(n2c_socket: str) -> None:
    """After the handshake the mux runs 5, 6, 7 and 9 only (NodeToClient.hs:147-189).

    An SDU for mini-protocol 0 is then ``UnknownMiniProtocol`` (network-mux
    Ingress.hs:130), which fails the mux and closes the socket.
    """
    conn = await _handshake_v23(n2c_socket)
    try:
        await conn.send(0, bytes.fromhex(_BY_LABEL["v23"]["proposal_hex"]))
        assert await conn.closes_within(1.0)
    finally:
        conn.close()


async def test_decoder_failure_in_one_protocol_closes_the_connection(
    n2c_socket_mempool: str,
) -> None:
    """Bytes local tx-submission cannot decode fail its driver, so the whole mux.

    ``DecoderFailure`` (Driver/Simple.hs:158-170) is a ``MiniProtocolException``
    that sets the mux ``Failed`` and rethrows (network-mux Mux.hs:614-621);
    the client sees EOF. Local tx-submission runs over the node's mempool, so
    the listener is started with one (m7.8.10b).
    """
    conn = await _handshake_v23(n2c_socket_mempool)
    try:
        assert not await conn.closes_within(0.2)
        await conn.send(6, b"\xff\xff")
        assert await conn.closes_within(1.0)
    finally:
        conn.close()


async def test_exception_in_one_protocol_closes_the_connection(
    n2c_socket_mempool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any exception of one mini-protocol tears the connection down (Mux.hs:614-621).

    The responders start on demand (``StartOnDemand``,
    cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:147-189): the run
    begins when the client's first local tx-monitor bytes arrive.
    """
    from vibe.cardano.network.node_to_client.local_tx_monitor import server as ltm_server

    started = asyncio.Event()

    async def failing_monitor(_codec: object, _channel: object, server: object) -> None:
        started.set()
        server.close()  # type: ignore[attr-defined] - the unawaited server coroutine
        await asyncio.sleep(0.2)
        raise RuntimeError("injected fault in local tx-monitor")

    monkeypatch.setattr(ltm_server, "local_tx_monitor_server_peer", failing_monitor)
    conn = await _handshake_v23(n2c_socket_mempool)
    try:
        assert not await conn.closes_within(0.2)
        assert not started.is_set()
        await conn.send(LOCAL_TX_MONITOR, b"\x81\x01")  # MsgAcquire starts the run
        await asyncio.wait_for(started.wait(), 1.0)
        assert await conn.closes_within(1.0)
    finally:
        conn.close()


async def test_client_close_ends_the_connection_handler(n2c_socket: str) -> None:
    """A client that closes after the handshake leaves no connection behind."""
    conn = await _handshake_v23(n2c_socket)
    conn.close()
    await asyncio.sleep(0.2)
    # A new connection is still served.
    conn2 = await _handshake_v23(n2c_socket)
    conn2.close()


async def test_responder_that_returns_is_restarted(n2c_socket_mempool: str) -> None:
    """A clean exit keeps the connection, and the responder runs again.

    ``MsgDone`` of local tx-submission (``[3]``, LocalTxSubmission/Codec.hs:150-169)
    ends the run cleanly (``TraceCleanExit``, network-mux Mux.hs:607-612); the
    local inbound governor restarts the responder (InboundGovernor.hs:458-470,
    the local server's governor, Diffusion.hs:403-420). The restarted run reads
    the next bytes: a second ``MsgDone`` ends it cleanly again, and
    undecodable bytes then fail it and close the connection.
    """
    conn = await _handshake_v23(n2c_socket_mempool)
    try:
        await conn.send(6, b"\x81\x03")
        assert not await conn.closes_within(0.3)
        await conn.send(6, b"\x81\x03")
        assert not await conn.closes_within(0.3)
        await conn.send(6, b"\xff\xff")
        assert await conn.closes_within(1.0)
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("protocol", "data"),
    [(6, b"\x81\x03\xff\xff"), (LOCAL_TX_MONITOR, b"\x81\x00\xff")],
    ids=["local-tx-submission", "local-tx-monitor"],
)
async def test_bytes_after_msg_done_are_pushed_back_to_the_next_run(
    n2c_socket_mempool: str, protocol: int, data: bytes
) -> None:
    """Bytes in the ``MsgDone`` SDU start the restarted run, which fails on them (M7.8.1, N2C mux push-back).

    The run returns ``runPeer``'s trailing bytes and its mux job pushes them
    back to the ingress queue (``pushBackIngressQueue``, network-mux
    Mux.hs:390-393); the inbound governor restarts the responder, the new run
    reads ``ff`` first, and its ``DecoderFailure`` fails the mux (Mux.hs:614-621).
    A Haskell node closes such a connection; before the push-back vibe dropped
    the bytes and kept it open.
    """
    conn = await _handshake_v23(n2c_socket_mempool)
    try:
        await conn.send(protocol, data)
        assert await conn.closes_within(5.0)
    finally:
        conn.close()


async def test_message_after_msg_done_is_answered_by_the_next_run(n2c_socket_mempool: str) -> None:
    """``MsgDone`` and ``MsgAcquire`` in one SDU: the restarted tx-monitor run answers ``MsgAcquired``."""
    conn = await _handshake_v23(n2c_socket_mempool)
    try:
        await conn.send(LOCAL_TX_MONITOR, b"\x81\x00\x81\x01")
        sdu = await conn.read_sdu(5.0)
        assert sdu is not None
        mode_proto, payload = sdu
        assert mode_proto == _RESPONDER | LOCAL_TX_MONITOR
        assert payload[:2] == b"\x82\x02"  # MsgAcquired slot (Codec.hs:87-88)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Local tx-submission (mini-protocol 6, m7.8.10b)
# ---------------------------------------------------------------------------

LOCAL_TX_SUBMISSION = 6
_SUBMIT_ROWS = [
    json.loads(x)
    for x in (_ROOT / "tests/conformance/vectors/ledger/n2c_submit.jsonl").read_text().splitlines()
    if x.strip()
]


@pytest.mark.parametrize(
    "head",
    [b"\x82\x05", b"\x83\x00", b"\x81\x00", b"\x82\x03"],
    ids=["key-5", "submit-len-3", "submit-len-1", "done-len-2"],
)
async def test_local_tx_submission_wrong_head_closes_at_once(
    n2c_socket_mempool: str, head: bytes
) -> None:
    """A head ``decodeLocalTxSubmission`` cannot match fails at once, with the rest still to come.

    ``case (stok, len, key)`` in ``StIdle`` takes only ``(2, 0)`` and ``(1, 3)``
    (LocalTxSubmission/Codec.hs:150-169); cborg's incremental decoder fails
    on the first wrong token (``runDecoderWithChannel``, Driver/Simple.hs:322-336),
    so the driver does not wait for the item to end: EOF, no reply.
    """
    conn = await _handshake_v23(n2c_socket_mempool)
    try:
        await conn.send(LOCAL_TX_SUBMISSION, head)
        assert await conn.closes_within(1.0)
    finally:
        conn.close()


async def test_local_tx_submission_flat_legacy_frame_is_a_codec_failure(
    n2c_socket_mempool: str,
) -> None:
    """``[0, 6, h'tx']`` is not ``MsgSubmitTx``: the codec wants ``(2, 0)`` (Codec.hs:150-153); EOF, no reply.

    The pre-M7 server read exactly this flat frame and answered it with a CBOR
    text; Haskell's ``MsgSubmitTx`` carries the hard fork ``GenTx``
    ``[0, [era, #6.24(tx)]]`` (Codec.hs:110-113, AcrossEras.hs:128-138).
    """
    tx = bytes.fromhex(_SUBMIT_ROWS[0]["cbor"])
    assert len(tx) < 0x10000
    flat = b"\x83\x00\x06\x59" + len(tx).to_bytes(2, "big") + tx
    conn = await _handshake_v23(n2c_socket_mempool)
    try:
        await conn.send(LOCAL_TX_SUBMISSION, flat)
        assert await conn.closes_within(1.0)
    finally:
        conn.close()


@pytest.fixture
async def n2c_socket_live_mempool() -> AsyncIterator[str]:
    """``run_n2c_server`` with the node's mempool over the node's ChainDB at the frozen submit session's tip.

    :func:`vibe.tools.conformance.cardano_mempool.open_n2c_submit_chain_db` (the
    LedgerDB anchored at the ``1358_db-analyser`` state the live node held) and
    ``open_node_mempool(registry, chain_db_ledger_interface(CARDANO_MEMPOOL_INSTANCES,
    chain_db), configLedger)``, as ``run.py`` opens them (NodeKernel.hs:499-506), on a
    simulated clock (``sim_mempool_clock``): the tests check the answers, not the timeouts,
    which the wall clock of a loaded machine trips (VNODE-814).
    """
    from vibe.cardano.mempool.internal_state import chain_db_ledger_interface
    from vibe.cardano.mempool.node_ledger import CARDANO_MEMPOOL_INSTANCES, open_node_mempool
    from vibe.core.resource_registry import with_registry
    from vibe.tools.conformance.cardano_mempool import (
        open_n2c_submit_chain_db,
        sim_mempool_clock,
    )

    tmp = tempfile.mkdtemp(prefix="vn-n2c-")
    path = os.path.join(tmp, "node.socket")
    shutdown = asyncio.Event()
    with with_registry() as reg:
        chain_db, pinfo = open_n2c_submit_chain_db(reg)
        mempool = open_node_mempool(
            reg,
            chain_db_ledger_interface(CARDANO_MEMPOOL_INSTANCES, chain_db),
            pinfo.pinfo_config.ledger,
            clock=sim_mempool_clock(),
        )
        task = asyncio.create_task(
            run_n2c_server(
                path, MAGIC, chain_db, mempool, shutdown, top_level_config=pinfo.pinfo_config
            )
        )
        for _ in range(500):
            if os.path.exists(path):
                break
            await asyncio.sleep(0.01)
        try:
            yield path
        finally:
            shutdown.set()
            await asyncio.wait_for(task, 10)
            shutil.rmtree(tmp, ignore_errors=True)


async def test_local_tx_submission_frozen_frames_get_the_nodes_answers(
    n2c_socket_live_mempool: str,
) -> None:
    """The 12 frames a live 11.2.4 node received, in its order, each on a fresh V23 connection: its answers.

    ``control_valid`` gets ``MsgAcceptTx``; ``control_flip`` and
    ``control_valid_again`` get ``MsgRejectTx`` with the node's ``ApplyTxErr``
    bytes, encoded at the agreed block version (``CardanoNodeToClientVersion19``
    for V23, NodeToClient.hs:209-213, 242), and the connection stays open; the
    nine 63-byte-signature frames close the connection with no reply, as the
    node's did (``closed_by`` EOF, the node still serving). A new connection is
    served after each.
    """
    path = n2c_socket_live_mempool
    for row in _SUBMIT_ROWS:
        node = row["node"]
        conn = await _handshake_v23(path)
        try:
            await conn.send(LOCAL_TX_SUBMISSION, bytes.fromhex(row["sent_hex"]))
            if node["answer_hex"] is None:
                assert node["closed_by"] == "EOF" and node["running_after"] is True
                assert await conn.closes_within(5.0), row["label"]
            else:
                sdu = await conn.read_sdu(30.0)
                assert sdu is not None, row["label"]
                mode_proto, payload = sdu
                assert mode_proto == _RESPONDER | LOCAL_TX_SUBMISSION
                assert payload.hex() == node["answer_hex"], row["label"]
                assert not await conn.closes_within(0.2), row["label"]
        finally:
            conn.close()
        conn2 = await _handshake_v23(path)
        try:
            assert not await conn2.closes_within(0.2)
        finally:
            conn2.close()


async def test_local_tx_submission_is_skipped_without_a_mempool(n2c_socket: str) -> None:
    """With no mempool the responder is not registered, as local tx-monitor's (the node always passes one)."""
    conn = await _handshake_v23(n2c_socket)
    try:
        await conn.send(LOCAL_TX_SUBMISSION, b"\xff\xff")
        # No responder reads them (a registered one would fail and close the
        # connection); the mux keeps the bytes and the connection stays up.
        assert not await conn.closes_within(0.3)
    finally:
        conn.close()


def test_local_tx_submission_codec_is_at_the_agreed_block_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The responder runs ``cTxSubmissionCodec`` at the agreed ``BlockNodeToClientVersion``.

    ``mkCodecs ... version`` takes ``encodeNodeToClient ccfg version`` for the tx and
    its ``ApplyTxErr`` (ouroboros-consensus-diffusion Network/NodeToClient.hs:209-213,
    238-242). Every socket test negotiates V23, whose block version is the default, so
    this checks the plumbing with a block version no default can stand in for: the
    responder's codec is ``node_codec_local_tx_submission(block_version)``.
    """
    from collections import defaultdict

    from vibe.cardano.mempool import node_ledger
    from vibe.cardano.node import inbound_server

    agreed = object()
    codec = object()
    built: list[object] = []
    ran: list[tuple[object, object]] = []

    def node_codec(version: object = None) -> object:
        built.append(version)
        return codec

    def server(_channel: object, mempool: object, *, codec: object = None) -> object:
        ran.append((mempool, codec))
        return None

    monkeypatch.setattr(node_ledger, "node_codec_local_tx_submission", node_codec)
    monkeypatch.setattr(inbound_server, "run_local_tx_submission_server", server)
    mempool = object()
    responders = inbound_server._n2c_responders(
        defaultdict(object), None, mempool, version=None, block_version=agreed
    )
    (run_once,) = [r for name, _ch, r in responders if name == "n2c-local-txsubmission"]
    run_once()
    assert built == [agreed]
    assert ran == [(mempool, codec)]


# ---------------------------------------------------------------------------
# Local state-query (mini-protocol 7, m7.8.12c; over the ported ChainDB since M7.6.9d)
# ---------------------------------------------------------------------------

LOCAL_STATE_QUERY = 7


async def test_local_state_query_runs_over_the_chain_db_and_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the node's ChainDB and ``TopLevelConfig``, protocol 7 is ``aStateQueryServer``.

    ``withRegistry $ \\rr -> Stateful.runPeer cStateQueryCodec channel StateIdle
    (localStateQueryServerPeer (hStateQueryServer rr))``, with ``hStateQueryServer
    rr = localStateQueryServer (ExtLedgerCfg cfg) $ \\target ->
    ChainDB.allocInRegistryReadOnlyForkerAtPoint getChainDB target rr``
    (``aStateQueryServer``, ouroboros-consensus-diffusion
    Ouroboros/Consensus/Network/NodeToClient.hs:467-479; the fields at :142-144 and
    :215-223). The node passes ``pInfoConfig`` and the ChainDB
    (``mkNodeToClientApps nodeKernelArgs nodeKernel``, Consensus/Node.hs:712-717).
    The served answers are test_lsq_server.py's; here the listener's wiring: the
    first state-query message starts the server over this ChainDB's view and
    this config, in a registry of the run's own.
    """
    from vibe.cardano.consensus.miniprotocol.local_state_query import server as lsq
    from vibe.cardano.network.node_to_client.local_state_query import server as lsq_peer

    class Follower:
        async def follower_close(self) -> None:
            return None

    class ChainDb:
        """Only what local chain-sync's idle run touches: its follower."""

        async def new_follower(self, *_args: object) -> Follower:
            return Follower()

    chain_db, config = ChainDb(), object()
    seen: dict[str, object] = {}
    started = asyncio.Event()

    def get_view(db: object, rr: object) -> str:
        seen["view_db"], seen["view_rr"] = db, rr
        return "view"

    def server(ext_cfg: object, view: object, rr: object) -> str:
        seen["cfg"], seen["view"], seen["rr"] = ext_cfg.top_level_config, view, rr  # type: ignore[attr-defined]
        return "server"

    async def run_peer(srv: object, _codec: object, channel: object) -> None:
        seen["server"] = srv
        seen["first"] = await channel.recv()  # type: ignore[attr-defined]
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(lsq, "chain_db_get_view", get_view)
    monkeypatch.setattr(lsq, "local_state_query_server", server)
    monkeypatch.setattr(lsq_peer, "run_local_state_query_server_peer", run_peer)
    tmp = tempfile.mkdtemp(prefix="vn-n2c-")
    path = os.path.join(tmp, "node.socket")
    shutdown = asyncio.Event()
    task = asyncio.create_task(
        run_n2c_server(path, MAGIC, chain_db, None, shutdown, top_level_config=config)
    )
    try:
        for _ in range(500):
            if os.path.exists(path):
                break
            await asyncio.sleep(0.01)
        conn = await _handshake_v23(path)
        try:
            await conn.send(LOCAL_STATE_QUERY, b"\x81\x08")  # MsgAcquire VolatileTip
            await asyncio.wait_for(started.wait(), 2)
        finally:
            conn.close()
    finally:
        shutdown.set()
        await asyncio.wait_for(task, 10)
        shutil.rmtree(tmp, ignore_errors=True)
    assert seen["view_db"] is chain_db and seen["cfg"] is config
    assert seen["view"] == "view" and seen["server"] == "server"
    assert seen["view_rr"] is seen["rr"] is not None
    assert seen["first"] == b"\x81\x08"


async def test_local_state_query_without_chain_db_has_no_responder(
    n2c_socket_mempool: str,
) -> None:
    """A listener test without a ChainDB and config runs no protocol-7 responder.

    The node always passes both (``run._run_serve_thread``); a listener started
    without them leaves a state-query message unread, as one without a mempool
    leaves protocol 6, and the other responders run as before. The fail-closed
    shim of m7.8.12c is gone (M7.6.9d).
    """
    conn = await _handshake_v23(n2c_socket_mempool)
    try:
        await conn.send(LOCAL_STATE_QUERY, b"\x81\x08")
        assert not await conn.closes_within(0.3)
        await conn.send(LOCAL_TX_MONITOR, b"\x81\x01")  # MsgAcquire
        assert (await _ltm_reply(conn)).hex() == "820219052f"
        assert not await conn.closes_within(0.3)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Local tx-monitor (mini-protocol 9, m7.8.11a)
# ---------------------------------------------------------------------------


async def _ltm_reply(conn: Conn, timeout: float = 2.0) -> bytes:
    """One local tx-monitor message from the responder (every reply fits one SDU)."""
    sdu = await conn.read_sdu(timeout)
    assert sdu is not None, "the server closed the connection"
    mode_proto, payload = sdu
    assert mode_proto == _RESPONDER | LOCAL_TX_MONITOR, f"unexpected SDU header {mode_proto:#06x}"
    return payload


async def _replay_frozen_ltm(conn: Conn) -> None:
    for row in _LTM_ROWS:
        await conn.send(LOCAL_TX_MONITOR, bytes.fromhex(row["sent_hex"]))
        if "received_hex" in row:
            assert (await _ltm_reply(conn)).hex() == row["received_hex"], row


async def test_local_tx_monitor_answers_the_frozen_session(n2c_socket_mempool: str) -> None:
    """T2: the 11.2.4 node's answers, byte for byte, then a restart after ``MsgDone``.

    Acquire ``820219052f``, GetSizes, GetMeasures, NextTx ``8106``, HasTx
    ``8208f4``, Release and Done get no reply; the responder is restarted
    (InboundGovernor.hs:458-470), so the same session runs again on the same
    connection, and the connection stays open.
    """
    assert len(_LTM_ROWS) == 7
    conn = await _handshake_v23(n2c_socket_mempool)
    try:
        await _replay_frozen_ltm(conn)
        assert not await conn.closes_within(0.2)
        await _replay_frozen_ltm(conn)
        assert not await conn.closes_within(0.2)
    finally:
        conn.close()


_H32 = bytes(range(32))

#: (id, acquire first, bytes the codec rejects): Codec.hs:120-174, decodeNS,
#: the 32-byte size guard and decodeByronGenTxId's tag range.
_LTM_MALFORMED = [
    ("hash-31-bytes", True, b"\x82\x07\x82\x06\x58\x1f" + _H32[:31]),
    ("era-8", True, b"\x82\x07\x82\x08\x58\x20" + _H32),
    ("byron-tag-4", True, b"\x82\x07\x82\x00\x82\x04\x58\x20" + _H32),
    ("release-in-idle", False, b"\x81\x03"),
    ("next-tx-in-idle", False, b"\x81\x05"),
    ("done-in-acquired", True, b"\x81\x00"),
    ("server-message", True, b"\x83\x0c\x00\xa0"),
    ("indefinite-acquire", False, b"\x9f\x01\xff"),
]


@pytest.mark.parametrize(
    ("acquire", "bad"), [m[1:] for m in _LTM_MALFORMED], ids=[m[0] for m in _LTM_MALFORMED]
)
async def test_local_tx_monitor_malformed_input_closes_the_connection(
    n2c_socket_mempool: str, acquire: bool, bad: bytes
) -> None:
    """T7: a ``DecoderFailure`` fails the mux; the client gets no reply and EOF within 1 s."""
    conn = await _handshake_v23(n2c_socket_mempool)
    try:
        if acquire:
            await conn.send(LOCAL_TX_MONITOR, b"\x81\x01")
            assert (await _ltm_reply(conn)).hex() == "820219052f"
        await conn.send(LOCAL_TX_MONITOR, bad)
        assert await conn.closes_within(1.0)
    finally:
        conn.close()
