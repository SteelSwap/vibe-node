"""LocalTxMonitor server (m7.8.11a): the network peer, consensus's server and ``cTxMonitorCodec``, against Haskell.

Every test drives the real server (``localTxMonitorServerPeer`` over
``localTxMonitorServer`` over the M7 mempool) through an in-memory channel.
The expectations are Haskell-produced bytes or are transcribed from the
Haskell sources at the 11.2.4 pins (ouroboros-network f4bf3dd0,
ouroboros-consensus 88ae3dbc), never vibe's own encoder's output:

* the live 11.2.4 LocalTxMonitor session frozen by m7.8.2a
  (``tests/conformance/vectors/network/n2c_sessions.jsonl``, session
  ``local-tx-monitor``; tip slot 1326 in ``n2c_sessions.meta.json``) and the
  six live GetSizes/GetMeasures sessions of m7.8.3b with and without
  ``MempoolCapacityBytesOverride``
  (``tests/conformance/vectors/mempool/measures_devnet.json``, tip slot 1412);
* the vendored N2C goldens ``GenTx_<Era>`` / ``GenTxId_<Era>``
  (``vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/
  QueryVersion3/CardanoNodeToClientVersion19``): ``MsgReplyNextTx`` must carry
  the golden bytes, ``MsgHasTx`` the golden id;
* consensus's ``localTxMonitorServer``
  (``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/
  MiniProtocol/LocalTxMonitor/Server.hs``, "Server.hs" below): the pinned
  snapshot (:37-50), ``recvMsgNextTx`` (:58-63), ``recvMsgHasTx`` on the
  acquired snapshot (:64-65), ``recvMsgGetSizes`` (:66-74), ``recvMsgGetMeasures``
  over the remaining cursor (:75-84), ``recvMsgAwaitAcquire`` and
  ``isSameSnapshot`` (:85-106);
* ``computeMempoolCapacity``'s ``unitCount = 2`` without an override
  (``Mempool/Capacity.hs:79-90``);
* ``OneEraGenTxId``'s ``Eq``, which ignores the era
  (``HardFork/Combinator/AcrossEras.hs:449-463``);
* ``Driver.Simple.runPeer``: a decode failure throws ``DecoderFailure`` and
  nothing is written (``framework/lib/Ouroboros/Network/Driver/Simple.hs:158-170``);
  the codec's state-indexed decoder (``LocalTxMonitor/Codec.hs:120-174``),
  ``decodeNS`` (``AcrossEras.hs:140-158``), the 32-byte ``packedBytesSizeGuard``
  and ``decodeByronGenTxId``'s tag range;
* ouroboros-network's ``prop_channel`` and the codec split properties
  (``protocols/tests-lib/Ouroboros/Network/Protocol/LocalTxMonitor/Test.hs:57-58,
  135-201``) with the example client and server of ``Examples.hs:24-113``.

The fail-closed node mempool admits nothing until m7.8.9, so a test-only
instance that accepts every transaction stands in for the ledger where a test
needs transactions in the mempool (as in ``tests/mempool/test_mempool_node_wiring.py``).
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
    CARDANO_NODE_TO_CLIENT_VERSION_19,
)
from vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client import (
    decode_slot_no,
    encode_slot_no,
)
from vibe.cardano.consensus.ledger.supports_mempool import ByteSize32, TxMeasure
from vibe.cardano.consensus.miniprotocol.local_tx_monitor import codec as consensus_codec
from vibe.cardano.consensus.miniprotocol.local_tx_monitor import server as consensus_server
from vibe.cardano.consensus.shelley.mempool import (
    PER_TX_OVERHEAD,
    AlonzoMeasure,
    ExUnitsNatural,
    RefScriptSize,
)
from vibe.cardano.mempool import node_ledger as nl
from vibe.cardano.mempool.api import (
    MEMPOOL_TIMEOUT_DEFAULTS,
    AddTxOnBehalfOf,
    MempoolCapacityBytesOverride,
    MempoolTxAdded,
    NoMempoolCapacityBytesOverride,
)
from vibe.cardano.mempool.init import MempoolImpl, open_mempool
from vibe.cardano.network.block import Point
from vibe.cardano.network.node_to_client._cbor_codec import new_encoder, run_decoder
from vibe.cardano.network.node_to_client.local_tx_monitor import codec as ltm_codec
from vibe.cardano.network.node_to_client.local_tx_monitor import server as ltm_server
from vibe.cardano.network.node_to_client.local_tx_monitor import type as ltm
from vibe.cardano.network.node_to_client.version import NodeToClientVersion
from vibe.cardano.network.txsubmission.cardano_codec import WireGenTx, decode_wire_gentx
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
VECTORS = ROOT / "tests/conformance/vectors"
N2C_SESSIONS = VECTORS / "network/n2c_sessions.jsonl"
N2C_SESSIONS_META = VECTORS / "network/n2c_sessions.meta.json"
CAPACITY_DEVNET = VECTORS / "mempool/capacity_devnet.json"
MEASURES_DEVNET = VECTORS / "mempool/measures_devnet.json"
#: The live session with transactions in the Haskell mempool (deferred devnet item).
LTM_MEMPOOL = VECTORS / "network/n2c_ltm_mempool.jsonl"
LTM_MEMPOOL_META = VECTORS / "network/n2c_ltm_mempool.meta.json"

V19 = CARDANO_NODE_TO_CLIENT_VERSION_19
CODEC = consensus_codec.default_codec_local_tx_monitor(V19)
ERAS = ["Byron", "Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway", "Dijkstra"]
#: The eras whose ``GenTxId`` golden is ``txId`` of the ``GenTx`` golden
#: (``exampleGenTxId = txId exampleGenTx``, Shelley/Examples.hs:105, :241).
#: Byron's ``exampleGenTx = ByronTx CC.exampleTxId ...`` stores an id that is
#: not the hash of its transaction (Byron/Examples.hs:262-266); a node holds
#: a *decoded* GenTx, whose id ``decodeByronGenTx`` recomputes, so the Byron
#: golden id is not in the mempool.
SHELLEY_BASED = ERAS[1:]
LOCAL = AddTxOnBehalfOf.ADD_TX_FOR_LOCAL_CLIENT
NO = NoMempoolCapacityBytesOverride()
HASH = b"\x5a" * 32  # a header hash; the slot alone reaches the wire

# Client messages, transcribed from LocalTxMonitor/Codec.hs:59-113.
ACQUIRE = bytes.fromhex("8101")
AWAIT_ACQUIRE = bytes.fromhex("8101")
RELEASE = bytes.fromhex("8103")
NEXT_TX = bytes.fromhex("8105")
GET_SIZES = bytes.fromhex("8109")
GET_MEASURES = bytes.fromhex("810b")
DONE = bytes.fromhex("8100")
NO_TX = bytes.fromhex("8106")  # MsgReplyNextTx Nothing
HAS = bytes.fromhex("8208f5")
HAS_NOT = bytes.fromhex("8208f4")


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def _golden(name: str) -> bytes:
    path = GOLDEN / name
    if not path.is_file():  # pragma: no cover - the submodule is checked out in CI
        pytest.skip(f"golden {name} absent (vendor/ouroboros-consensus not checked out)")
    return path.read_bytes()


def _gentx(era: str) -> WireGenTx:
    value, rest = run_decoder(decode_wire_gentx, _golden(f"GenTx_{era}"))
    assert rest == b""
    return value


def _has_tx(txid: bytes) -> bytes:
    """``MsgHasTx txid``: ``[7, txid]`` (Codec.hs:78-80)."""
    return b"\x82\x07" + txid


def _reply_next_tx(gentx: bytes) -> bytes:
    """``MsgReplyNextTx (Just tx)``: ``[6, tx]`` (Codec.hs:94-97)."""
    return b"\x82\x06" + gentx


def _acquired(slot: int) -> bytes:
    """``MsgAcquired slot``: ``[2, word64]`` (Codec.hs:89-91), the head written by hand."""
    if slot < 24:
        return bytes([0x82, 0x02, slot])
    if slot < 0x100:
        return bytes([0x82, 0x02, 0x18, slot])
    if slot < 0x10000:
        return b"\x82\x02\x19" + slot.to_bytes(2, "big")
    return b"\x82\x02\x1a" + slot.to_bytes(4, "big")


# ---------------------------------------------------------------------------
# Channels and the server under test
# ---------------------------------------------------------------------------


class _Pipe:
    """One direction of an in-memory channel: ``send`` / ``recv`` (``None`` at end)."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    async def send(self, data: bytes) -> None:
        await self.queue.put(data)

    def close(self) -> None:
        self.queue.put_nowait(None)


class _End:
    """A channel end: sends on ``out``, receives from ``inn``."""

    def __init__(self, out: _Pipe, inn: _Pipe) -> None:
        self.out, self.inn = out, inn

    async def send(self, data: bytes) -> None:
        await self.out.send(data)

    async def recv(self) -> bytes | None:
        return await self.inn.queue.get()


class _Session:
    """The server peer on a channel; ``ask`` sends one client message and reads the reply."""

    def __init__(self, mp: Any, reg: ResourceRegistry, inst: Any) -> None:
        self.c2s, self.s2c = _Pipe(), _Pipe()
        self.task = asyncio.ensure_future(
            ltm_server.local_tx_monitor_server_peer(
                CODEC,
                _End(self.s2c, self.c2s),
                consensus_server.local_tx_monitor_server(mp, reg, inst),
            )
        )

    async def send(self, data: bytes) -> None:
        await self.c2s.send(data)

    async def reply(self, timeout: float = 10.0) -> bytes:
        got = await asyncio.wait_for(self.s2c.queue.get(), timeout)
        assert got is not None
        return got

    async def ask(self, data: bytes, timeout: float = 10.0) -> bytes:
        await self.send(data)
        return await self.reply(timeout)

    async def silent(self, wait: float = 0.3) -> bool:
        """Nothing is written for ``wait`` seconds."""
        await asyncio.sleep(wait)
        return self.s2c.queue.empty()

    async def done(self) -> tuple[Any, bytes | None]:
        await self.send(DONE)
        return await asyncio.wait_for(self.task, 10)

    async def cancel(self) -> None:
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)


def _node_mempool(
    reg: ResourceRegistry, pp: dict[str, Any], tip_slot: int, override: Any = NO
) -> tuple[MempoolImpl, nl.InterimNodeLedger]:
    """The node's fail-closed mempool at the devnet parameters, its ledger tip at ``tip_slot``."""
    ledger = nl.InterimNodeLedger(nl.NodeMempoolLedgerState(Point(tip_slot, HASH)))
    mp = open_mempool(
        nl.FailClosedCardanoMempool(),
        reg,
        ledger.interface,
        nl.NodeMempoolConfig(nl.interim_capacity_unit(pp)),
        override,
        MEMPOOL_TIMEOUT_DEFAULTS,
        lambda _ev: None,
    )
    return mp, ledger


class _Accepting(nl.FailClosedCardanoMempool):
    """Test-only: every tx is valid (stands in for the m7.8.9 ledger).

    A tx of wire size ``w`` measures ``w`` bytes, ``7w``/``11w`` ExUnits
    memory/steps and ``3w`` reference-script bytes, so every metric of
    ``mkMeasuresMap`` is non-zero and distinct.
    """

    def apply_tx(self, cfg: Any, wti: Any, slot: int, tx: Any, st: Any) -> tuple[Any, Any]:
        return st, tx

    def tx_measure_phase1(self, cfg: Any, st: Any, tx: Any) -> Any:
        w = nl.tx_wire_size(tx)
        return AlonzoMeasure(ByteSize32(w), ExUnitsNatural(7 * w, 11 * w))

    def tx_measure_phase2(self, cfg: Any, st: Any, tx: Any) -> Any:
        return RefScriptSize(ByteSize32(3 * nl.tx_wire_size(tx)))

    def reapply_txs(self, cfg: Any, slot: int, txs: Any, st: Any) -> Any:
        from vibe.cardano.consensus.ledger.supports_mempool import ReapplyTxsResult

        return ReapplyTxsResult((), tuple(txs), st)


#: ``blockCapacityTxMeasure`` of the accepting mempool (one unit).
UNIT_BYTES, UNIT_MEM, UNIT_STEPS, UNIT_REF = 1 << 20, 5_000_000, 9_000_000, 200_000
UNIT = TxMeasure(
    AlonzoMeasure(ByteSize32(UNIT_BYTES), ExUnitsNatural(UNIT_MEM, UNIT_STEPS)),
    RefScriptSize(ByteSize32(UNIT_REF)),
)


def _accepting_mempool(
    reg: ResourceRegistry, tip_slot: int = 1326
) -> tuple[MempoolImpl, nl.InterimNodeLedger]:
    ledger = nl.InterimNodeLedger(nl.NodeMempoolLedgerState(Point(tip_slot, HASH)))
    mp = open_mempool(
        _Accepting(),
        reg,
        ledger.interface,
        nl.NodeMempoolConfig(UNIT),
        NO,
        MEMPOOL_TIMEOUT_DEFAULTS,
        lambda _ev: None,
    )
    return mp, ledger


def _add(mp: MempoolImpl, tx: WireGenTx) -> None:
    assert isinstance(mp.add_tx(LOCAL, tx), MempoolTxAdded)


def _decode_reply(state: Any, data: bytes) -> Any:
    """Read a reply with m7.8.2a's codec (checked against Haskell bytes in tests/mempool/test_capacity.py)."""
    msg, rest = CODEC.decode(state, data)
    assert rest == b""
    return msg


BUSY = {k: ltm.StBusy(k) for k in ltm.StBusyKind}


def _wait_for(pred: Any, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.005)


def _threads(label: str) -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == label]


def _ended(threads: list[threading.Thread]) -> list[threading.Thread]:
    """Those of ``threads`` still alive once each is joined (at most 10 s) (m7.8.11b).

    Cancelling the session returns once the thread has ended in the
    registry's sense, its resource removed (resource-registry 0.4.0.0
    ``Control/ResourceRegistry.hs``:1278-1279, 1333-1337); the OS
    thread runs its last statements just after that, which Haskell cannot
    observe. So a check that no OS thread is left joins them first.
    """
    for t in threads:
        t.join(10)
    return [t for t in threads if t.is_alive()]


# ===========================================================================
# T1, T3: the live 11.2.4 sessions, offline
# ===========================================================================


def _frozen_rows() -> list[dict[str, Any]]:
    rows = [r for r in _jsonl(N2C_SESSIONS) if r["session"] == "local-tx-monitor"]
    assert [r["step"] for r in rows] == list(range(7))
    return rows


async def _replay(sess: _Session, rows: list[dict[str, Any]]) -> None:
    """Send each row's bytes; a row with ``received_hex`` gets exactly that reply, others none."""
    for row in rows:
        sent = bytes.fromhex(row["sent_hex"])
        if row["sent_hex"] == "8100" and row["state"] == "StIdle":
            assert await sess.done() == (None, None), row  # MsgDone: the run returns ()
            continue
        if "received_hex" in row:
            assert (await sess.ask(sent)).hex() == row["received_hex"], row
        else:
            await sess.send(sent)
            assert await sess.silent(0.1), row
    assert sess.task.done()
    assert sess.s2c.queue.empty()


def test_frozen_live_session_through_the_server() -> None:
    """T1: the 11.2.4 node's answers to Acquire, GetSizes, GetMeasures, NextTx, HasTx, Release, Done.

    The mempool is the node's (fail closed, empty) at the parameters of
    ``capacity_devnet.json`` (the session's, test_capacity.py
    ``test_frozen_session_shares_the_devnet_pparams``), its ledger at the
    session's tip slot 1326, so ``snapshotSlotNo`` is 1327 (``820219052f``).
    """
    meta = json.loads(N2C_SESSIONS_META.read_text())
    assert meta["target"] == "cardano-node 11.2.4" and meta["tip"]["slot"] == 1326
    pp = json.loads(CAPACITY_DEVNET.read_text())["protocol_parameters"]

    async def main(reg: ResourceRegistry) -> None:
        mp, _ = _node_mempool(reg, pp, meta["tip"]["slot"])
        await _replay(_Session(mp, reg, nl.FailClosedCardanoMempool()), _frozen_rows())

    with with_registry() as reg:
        asyncio.run(main(reg))


def _measures_cases() -> list[dict[str, Any]]:
    return json.loads(MEASURES_DEVNET.read_text())["cases"]


@pytest.mark.parametrize("case", _measures_cases(), ids=lambda c: c["label"])
def test_live_sizes_and_measures_with_overrides(case: dict[str, Any]) -> None:
    """T3: each m7.8.3b session (Acquire, GetSizes, GetMeasures, Release, Done) through the server.

    The case's own ``query protocol-parameters`` and its
    ``MempoolCapacityBytesOverride``; the two ``Word32``-wrap cases included.
    """
    override = (
        NO
        if case["override"] is None
        else MempoolCapacityBytesOverride(ByteSize32(case["override"]))
    )

    async def main(reg: ResourceRegistry) -> None:
        mp, _ = _node_mempool(reg, case["protocol_parameters"], case["tip"]["slot"], override)
        await _replay(_Session(mp, reg, nl.FailClosedCardanoMempool()), case["local_tx_monitor"])

    with with_registry() as reg:
        asyncio.run(main(reg))


def _size_tx_f(tx_bytes: bytes) -> int:
    """``sizeAlonzoTxF`` of an Alonzo-family transaction's bytes (Alonzo/Tx.hs:377-385).

    The original bytes of ``[body, wits, isValid, aux]``, split with cbor2's stream
    offsets, go to the library's port, :func:`~vibe.cardano.ledger.eras.alonzo.tx.size_alonzo_tx`.
    """
    import io

    import cbor2

    from vibe.cardano.ledger.eras.alonzo.tx import size_alonzo_tx

    assert tx_bytes[0] == 0x84, "a definite 4-element Alonzo-family transaction"
    fp = io.BytesIO(tx_bytes)
    fp.seek(1)
    dec = cbor2.CBORDecoder(fp)
    parts = []
    for _ in range(4):
        start = fp.tell()
        dec.decode()
        parts.append(tx_bytes[start : fp.tell()])
    assert fp.tell() == len(tx_bytes)
    body, wits, _is_valid, aux = parts
    return size_alonzo_tx(body, wits, None if aux == b"\xf6" else aux)


class _LiveConway(nl.FailClosedCardanoMempool):
    """Test-only: a valid Conway tx without scripts, measured as Haskell's ``txMeasure`` does.

    Conway's ``txMeasurePhase1`` is ``txMeasureAlonzo`` and its
    ``txMeasurePhase2`` is ``txMeasureRefScripts`` (Shelley/Ledger/Mempool.hs:887-896);
    ``txMeasureAlonzo`` is ``AlonzoMeasure <$> txInBlockSize st tx <*> exunits``
    (:636-650), and
    ``txInBlockSize`` is ``txsz + perTxOverhead`` with ``txsz = tx ^. sizeTxF``
    and ``perTxOverhead = 4`` (:203-205, :426-439). ``sizeTxF`` is ``sizeAlonzoTxF``
    (Alonzo/Tx.hs:377-385): the size of ``toCBORForSizeComputation`` (:485-496),
    ``[body, wits, aux]`` over their original bytes, without the is-valid flag, so one
    byte less than ``WireGenTx.tx_bytes`` (the live 11.2.4 ``MsgReplyGetSizes`` of
    ``n2c_ltm_mempool.jsonl`` shows it). No scripts: zero ExUnits and zero
    reference-script bytes. ``msNumBytes`` sums these byte measures
    (Mempool/Impl/Common.hs:201, :679), so ``MsgReplyGetSizes`` carries
    ``sizeTxF + 4`` per tx.
    """

    def apply_tx(self, cfg: Any, wti: Any, slot: int, tx: Any, st: Any) -> tuple[Any, Any]:
        return st, tx

    def tx_measure_phase1(self, cfg: Any, st: Any, tx: Any) -> Any:
        return AlonzoMeasure(
            ByteSize32(_size_tx_f(tx.tx_bytes) + PER_TX_OVERHEAD), ExUnitsNatural(0, 0)
        )

    def tx_measure_phase2(self, cfg: Any, st: Any, tx: Any) -> Any:
        return RefScriptSize.zero()

    def reapply_txs(self, cfg: Any, slot: int, txs: Any, st: Any) -> Any:
        from vibe.cardano.consensus.ledger.supports_mempool import ReapplyTxsResult

        return ReapplyTxsResult((), tuple(txs), st)


def test_live_conway_instance_counts_per_tx_overhead() -> None:
    """The replay's test-only instance gives ``sizeInBytes = sizeTxF + perTxOverhead`` per tx.

    ``sizeTxF`` leaves out the is-valid flag: one byte less than the wire bytes.

    Mempool.hs:203-205 (``perTxOverhead = 4``), :426-439 (``txInBlockSize``
    adds it), Mempool/Impl/Common.hs:201, :679 (``msNumBytes`` sums the byte
    measures), Server.hs:66-74 (``MsgReplyGetSizes`` reports it). Without the
    overhead the replayed sizes would fall 4 bytes per tx short of the live
    11.2.4 ``MsgReplyGetSizes``.
    """
    conway = _gentx("Conway")
    babbage = _gentx("Babbage")

    async def main(reg: ResourceRegistry) -> None:
        ledger = nl.InterimNodeLedger(nl.NodeMempoolLedgerState(Point(1326, HASH)))
        inst = _LiveConway()
        mp = open_mempool(
            inst,
            reg,
            ledger.interface,
            nl.NodeMempoolConfig(UNIT),
            NO,
            MEMPOOL_TIMEOUT_DEFAULTS,
            lambda _ev: None,
        )
        _add(mp, conway)
        _add(mp, babbage)
        sess = _Session(mp, reg, inst)
        assert await sess.ask(ACQUIRE) == _acquired(1327)
        sizes = _decode_reply(BUSY[ltm.StBusyKind.GetSizes], await sess.ask(GET_SIZES))
        expected = _size_tx_f(conway.tx_bytes) + _size_tx_f(babbage.tx_bytes) + 2 * PER_TX_OVERHEAD
        assert expected == len(conway.tx_bytes) + len(babbage.tx_bytes) + 2 * (PER_TX_OVERHEAD - 1)
        assert sizes.sizes.size_in_bytes == expected
        assert sizes.sizes.number_of_txs == 2

    with with_registry() as reg:
        asyncio.run(main(reg))


def test_ltm_mempool_live_session_replays() -> None:
    """The live session with transactions in the 11.2.4 mempool, offline (deferred devnet item 2).

    Recorded by ``infra/ledger-oracle/scripts/n2c_session_capture.py
    --ltm-mempool``: tx 1 submitted, Acquire, GetSizes, GetMeasures, NextTx,
    GetMeasures (the cursor moved, Server.hs:75-84), NextTx (none), HasTx tx 1
    (true), HasTx absent (false), AwaitAcquire woken by submitting tx 2,
    NextTx twice, NextTx (none), Release, Done. vibe's mempool gets the same
    transactions at the same points; ``_LiveConway`` measures a Conway tx
    without scripts as Haskell's ``txMeasure`` does (``txInBlockSize`` =
    ``sizeTxF + perTxOverhead``, Mempool.hs:203-205, :426-439; no ExUnits, no
    reference scripts), whose ``sizeInBytes`` the live ``MsgReplyGetSizes``
    confirms.
    """
    meta = json.loads(LTM_MEMPOOL_META.read_text())
    assert meta["target"] == "cardano-node 11.2.4"
    rows = _jsonl(LTM_MEMPOOL)
    txs = [
        run_decoder(decode_wire_gentx, nl_gentx)[0]
        for nl_gentx in (bytes.fromhex(t["gentx_hex"]) for t in meta["txs"])
    ]

    async def main(reg: ResourceRegistry) -> None:
        ledger = nl.InterimNodeLedger(nl.NodeMempoolLedgerState(Point(meta["tip"]["slot"], HASH)))
        inst = _LiveConway()
        mp = open_mempool(
            inst,
            reg,
            ledger.interface,
            nl.NodeMempoolConfig(nl.interim_capacity_unit(meta["protocol_parameters"])),
            NO,
            MEMPOOL_TIMEOUT_DEFAULTS,
            lambda _ev: None,
        )
        _add(mp, txs[0])
        sess = _Session(mp, reg, inst)
        for row in rows:
            sent = bytes.fromhex(row["sent_hex"])
            if row.get("submit_before_reply") is not None:
                await sess.send(sent)
                assert await sess.silent(0.3), row  # AwaitAcquire waits
                _add(mp, txs[row["submit_before_reply"]])
                assert (await sess.reply()).hex() == row["received_hex"], row
            elif sent == DONE and row["state"] == "StIdle":
                assert await sess.done() == (None, None)
            elif "received_hex" in row:
                assert (await sess.ask(sent)).hex() == row["received_hex"], row
            else:
                await sess.send(sent)
                assert await sess.silent(0.1), row

    with with_registry() as reg:
        asyncio.run(main(reg))


# ===========================================================================
# T4: a non-empty snapshot, payloads from the consensus goldens
# ===========================================================================


def test_next_tx_and_has_tx_carry_the_golden_payloads() -> None:
    """T4: ``MsgReplyNextTx`` is ``[6, GenTx_<Era>]`` in ticket order, then ``[6]``; ``MsgHasTx`` by the golden id.

    Server.hs:58-65: ``txForgetValidated`` of the cursor's head; ``snapshotHasTx``
    of the *acquired* snapshot, so a tx NextTx already returned is still
    there. ``OneEraGenTxId``'s ``Eq`` ignores the era (AcrossEras.hs:449-463):
    the Conway hash under the Babbage index is found too. GetSizes is
    ``snapshotMempoolSize`` of the whole snapshot (Server.hs:66-74), unchanged
    by NextTx; its capacity is two units (Capacity.hs:79-90).
    """
    conway_id = _golden("GenTxId_Conway")
    assert conway_id[:4] == b"\x82\x06\x58\x20"
    conway_under_babbage = b"\x82\x05\x58\x20" + conway_id[4:]
    absent = b"\x82\x06\x58\x20" + bytes(32)
    total = sum(len(_golden(f"GenTx_{era}")) for era in ERAS)

    async def main(reg: ResourceRegistry) -> None:
        mp, _ = _accepting_mempool(reg)
        for era in ERAS:
            _add(mp, _gentx(era))
        sess = _Session(mp, reg, _Accepting())
        assert await sess.ask(ACQUIRE) == _acquired(1327)
        sizes = _decode_reply(BUSY[ltm.StBusyKind.GetSizes], await sess.ask(GET_SIZES))
        assert sizes.sizes == ltm.MempoolSizeAndCapacity(2 * UNIT_BYTES, total, len(ERAS))
        for era in SHELLEY_BASED:
            assert await sess.ask(_has_tx(_golden(f"GenTxId_{era}"))) == HAS, era
        assert await sess.ask(_has_tx(_golden("GenTxId_Byron"))) == HAS_NOT
        assert await sess.ask(_has_tx(absent)) == HAS_NOT
        assert await sess.ask(_has_tx(conway_under_babbage)) == HAS
        for era in ERAS:
            assert await sess.ask(NEXT_TX) == _reply_next_tx(_golden(f"GenTx_{era}")), era
        assert await sess.ask(NEXT_TX) == NO_TX
        assert await sess.ask(NEXT_TX) == NO_TX  # the empty cursor stays empty (Server.hs:60-61)
        for era in SHELLEY_BASED:  # the acquired snapshot, not the cursor
            assert await sess.ask(_has_tx(_golden(f"GenTxId_{era}"))) == HAS, era
        again = _decode_reply(BUSY[ltm.StBusyKind.GetSizes], await sess.ask(GET_SIZES))
        assert again == sizes
        await sess.send(RELEASE)
        assert await sess.done() == (None, None)

    with with_registry() as reg:
        asyncio.run(main(reg))


# ===========================================================================
# T5: GetMeasures over the remaining cursor
# ===========================================================================


def test_get_measures_sums_the_remaining_cursor() -> None:
    """T5: ``txsMeasures = foldl plus zero txs`` and ``txCount = length txs`` of the cursor (Server.hs:75-84).

    On a two-tx snapshot: before NextTx both, after one the second, after two
    the zero measure; the capacity half is the snapshot's capacity
    (two units) throughout, and GetSizes still counts both.
    """
    a, b = _gentx("Conway"), _gentx("Babbage")
    wa, wb = len(_golden("GenTx_Conway")), len(_golden("GenTx_Babbage"))

    def expected(count: int, w: int) -> ltm.MempoolMeasures:
        sc = ltm.SizeAndCapacity
        return ltm.MempoolMeasures(
            count,
            {
                ltm.MeasureName("transaction_bytes"): sc(w, 2 * UNIT_BYTES),
                ltm.MeasureName("ex_units_memory"): sc(7 * w, 2 * UNIT_MEM),
                ltm.MeasureName("ex_units_steps"): sc(11 * w, 2 * UNIT_STEPS),
                ltm.MeasureName("reference_scripts_bytes"): sc(3 * w, 2 * UNIT_REF),
            },
        )

    async def main(reg: ResourceRegistry) -> list[Any]:
        mp, _ = _accepting_mempool(reg)
        _add(mp, a)
        _add(mp, b)
        sess = _Session(mp, reg, _Accepting())
        await sess.ask(ACQUIRE)
        got = []
        for _ in range(3):
            m = _decode_reply(BUSY[ltm.StBusyKind.GetMeasures], await sess.ask(GET_MEASURES))
            s = _decode_reply(BUSY[ltm.StBusyKind.GetSizes], await sess.ask(GET_SIZES))
            got.append((m.measures, s.sizes.number_of_txs))
            await sess.ask(NEXT_TX)
        await sess.send(RELEASE)
        await sess.done()
        return got

    with with_registry() as reg:
        got = asyncio.run(main(reg))
    assert got == [(expected(2, wa + wb), 2), (expected(1, wb), 2), (expected(0, 0), 2)]


def test_mk_measures_map_reads_every_metric() -> None:
    """``mkMeasuresMap`` (Server.hs:108-143): the four ``MeasureName``s, each ``(size, capacity)``."""
    size = TxMeasure(
        AlonzoMeasure(ByteSize32(1), ExUnitsNatural(2, 3)), RefScriptSize(ByteSize32(4))
    )
    cap = TxMeasure(
        AlonzoMeasure(ByteSize32(5), ExUnitsNatural(6, 7)), RefScriptSize(ByteSize32(8))
    )
    sc = ltm.SizeAndCapacity
    assert consensus_server.mk_measures_map(size, cap) == {
        "transaction_bytes": sc(1, 5),
        "ex_units_memory": sc(2, 6),
        "ex_units_steps": sc(3, 7),
        "reference_scripts_bytes": sc(4, 8),
    }


# ===========================================================================
# T6: Acquire pins a snapshot; AwaitAcquire waits for another
# ===========================================================================


def test_acquire_pins_the_snapshot_and_await_acquire_takes_the_new_one() -> None:
    """T6: after Acquire a new tx is invisible to NextTx, HasTx and GetSizes (Server.hs:37-74).

    ``MsgAwaitAcquire`` then answers at once, as the mempool's tickets
    differ (``isSameSnapshot``, Server.hs:97-106), and the new cursor has both.
    """
    conway, babbage = _gentx("Conway"), _gentx("Babbage")

    async def main(reg: ResourceRegistry) -> None:
        mp, _ = _accepting_mempool(reg)
        _add(mp, conway)
        sess = _Session(mp, reg, _Accepting())
        assert await sess.ask(ACQUIRE) == _acquired(1327)
        _add(mp, babbage)
        assert await sess.ask(_has_tx(_golden("GenTxId_Babbage"))) == HAS_NOT
        sizes = _decode_reply(BUSY[ltm.StBusyKind.GetSizes], await sess.ask(GET_SIZES))
        assert sizes.sizes.number_of_txs == 1
        assert await sess.ask(NEXT_TX) == _reply_next_tx(_golden("GenTx_Conway"))
        assert await sess.ask(NEXT_TX) == NO_TX
        assert await sess.ask(AWAIT_ACQUIRE) == _acquired(1327)
        assert await sess.ask(_has_tx(_golden("GenTxId_Babbage"))) == HAS
        assert await sess.ask(NEXT_TX) == _reply_next_tx(_golden("GenTx_Conway"))
        assert await sess.ask(NEXT_TX) == _reply_next_tx(_golden("GenTx_Babbage"))
        assert await sess.ask(NEXT_TX) == NO_TX
        await sess.send(RELEASE)
        assert await sess.done() == (None, None)

    with with_registry() as reg:
        asyncio.run(main(reg))


def test_await_acquire_waits_until_an_add() -> None:
    """T6: AwaitAcquire does not answer while the snapshot is the same, nor after a sync that changed nothing.

    ``check (not (snapshot `isSameSnapshot` snapshot'))`` (Server.hs:85-92):
    a sync with the same tip and slot (``TraceMempoolSyncNotNeeded``) leaves
    the tickets and slot alone. An add wakes it; the new snapshot's NextTx
    gives both txs. Meanwhile the event loop keeps running (the wait is in a
    registry thread).
    """
    conway, babbage = _gentx("Conway"), _gentx("Babbage")

    async def main(reg: ResourceRegistry) -> int:
        mp, _ = _accepting_mempool(reg)
        _add(mp, conway)
        sess = _Session(mp, reg, _Accepting())
        await sess.ask(ACQUIRE)
        await sess.send(AWAIT_ACQUIRE)
        ticks = 0
        for _ in range(20):
            await asyncio.sleep(0.01)
            ticks += 1
        assert sess.s2c.queue.empty()
        await asyncio.to_thread(mp.test_sync_with_ledger)
        assert await sess.silent(0.3)
        assert len(_threads(consensus_server.AWAIT_ACQUIRE_THREAD_LABEL)) == 1
        _add(mp, babbage)
        assert await sess.reply() == _acquired(1327)
        assert await sess.ask(NEXT_TX) == _reply_next_tx(_golden("GenTx_Conway"))
        assert await sess.ask(NEXT_TX) == _reply_next_tx(_golden("GenTx_Babbage"))
        await sess.send(RELEASE)
        await sess.done()
        return ticks

    with with_registry() as reg:
        assert asyncio.run(main(reg)) == 20


def test_await_acquire_wakes_on_a_slot_change() -> None:
    """T6: with the same tickets, a ledger tip that moves ``snapshotSlotNo`` wakes it (Server.hs:103-104).

    The sync watcher follows the ledger's tip (Init.hs:54-82); the slot is
    ``succ`` of the tip slot (Common.hs:338-357).
    """
    conway = _gentx("Conway")

    async def main(reg: ResourceRegistry) -> None:
        mp, ledger = _accepting_mempool(reg, tip_slot=1326)
        _add(mp, conway)
        sess = _Session(mp, reg, _Accepting())
        assert await sess.ask(ACQUIRE) == _acquired(1327)
        await sess.send(AWAIT_ACQUIRE)
        assert await sess.silent(0.3)
        atomically(
            lambda t: t.write(ledger.var, nl.NodeMempoolLedgerState(Point(1400, b"\x77" * 32)))
        )
        assert await sess.reply() == _acquired(1401)
        assert await sess.ask(NEXT_TX) == _reply_next_tx(_golden("GenTx_Conway"))
        await sess.send(RELEASE)
        await sess.done()

    with with_registry() as reg:
        asyncio.run(main(reg))


def test_closing_while_await_acquire_waits_leaves_no_thread() -> None:
    """T6: cancelling the peer (the connection going down) ends the waiting registry thread."""

    async def main(reg: ResourceRegistry) -> None:
        mp, _ = _accepting_mempool(reg)
        sess = _Session(mp, reg, _Accepting())
        await sess.ask(ACQUIRE)
        await sess.send(AWAIT_ACQUIRE)
        await asyncio.to_thread(
            _wait_for, lambda: len(_threads(consensus_server.AWAIT_ACQUIRE_THREAD_LABEL)) == 1
        )
        await sess.cancel()
        assert _ended(_threads(consensus_server.AWAIT_ACQUIRE_THREAD_LABEL)) == []

    with with_registry() as reg:
        asyncio.run(main(reg))


def test_acquire_waits_off_the_loop_while_the_state_is_held() -> None:
    """``recvMsgAcquire`` is one ``atomically`` that waits on a held state (Server.hs:37-44); the loop runs on."""
    from vibe.core.stm import put_tmvar, take_tmvar

    async def main(reg: ResourceRegistry) -> int:
        mp, _ = _accepting_mempool(reg)
        var = mp.mp_env.mp_env_state_var
        held = atomically(lambda t: take_tmvar(t, var))
        sess = _Session(mp, reg, _Accepting())
        await sess.send(ACQUIRE)
        ticks = 0
        for _ in range(20):
            await asyncio.sleep(0.01)
            ticks += 1
        assert sess.s2c.queue.empty()
        assert len(_threads(consensus_server.ACQUIRE_THREAD_LABEL)) == 1
        atomically(lambda t: put_tmvar(t, var, held))
        assert await sess.reply() == _acquired(1327)
        await sess.send(RELEASE)
        await sess.done()
        return ticks

    with with_registry() as reg:
        assert asyncio.run(main(reg)) == 20


# ===========================================================================
# T7: malformed and out-of-state input
# ===========================================================================

H32 = bytes(range(32))

#: (id, acquire first, the bad bytes). Each is a DecoderFailure with nothing written.
MALFORMED = [
    # packedBytesSizeGuard: a 31-byte hash (cardano-base PackedBytes/Internal.hs:391-405).
    ("hash-31-bytes", True, b"\x82\x07\x82\x06\x58\x1f" + H32[:31]),
    # decodeNS: no era 8 (AcrossEras.hs:140-158).
    ("era-8", True, b"\x82\x07\x82\x08\x58\x20" + H32),
    # decodeByronGenTxId: tag 0..3 only (Byron/Ledger/Mempool.hs:376-386).
    ("byron-tag-4", True, b"\x82\x07\x82\x00\x82\x04\x58\x20" + H32),
    # Codec.hs:120-174: messages of another state.
    ("release-in-idle", False, b"\x81\x03"),
    ("next-tx-in-idle", False, b"\x81\x05"),
    ("done-in-acquired", True, b"\x81\x00"),
    ("server-message-in-acquired", True, b"\x83\x0c\x00\xa0"),
    ("server-message-in-idle", False, b"\x83\x0c\x00\xa0"),
    # decodeListLen: definite lengths only.
    ("indefinite-acquire", False, b"\x9f\x01\xff"),
    ("indefinite-next-tx", True, b"\x9f\x05\xff"),
]


@pytest.mark.parametrize(
    ("acquire", "bad"), [m[1:] for m in MALFORMED], ids=[m[0] for m in MALFORMED]
)
def test_malformed_input_is_a_decoder_failure_with_no_reply(acquire: bool, bad: bytes) -> None:
    """T7: ``runPeer`` throws ``DecoderFailure`` and writes nothing (Simple.hs:158-170)."""

    async def main(reg: ResourceRegistry) -> None:
        mp, _ = _accepting_mempool(reg)
        _add(mp, _gentx("Conway"))
        sess = _Session(mp, reg, _Accepting())
        if acquire:
            assert await sess.ask(ACQUIRE) == _acquired(1327)
        await sess.send(bad)
        with pytest.raises(DecoderFailure):
            await asyncio.wait_for(sess.task, 10)
        assert sess.s2c.queue.empty()

    with with_registry() as reg:
        asyncio.run(main(reg))


def test_end_of_input_in_acquired_is_a_decoder_failure() -> None:
    """T7: the channel ends in ``StAcquired``: the decoder is fed end of input (Simple.hs:158-170)."""

    async def main(reg: ResourceRegistry) -> None:
        mp, _ = _accepting_mempool(reg)
        sess = _Session(mp, reg, _Accepting())
        await sess.ask(ACQUIRE)
        sess.c2s.close()
        with pytest.raises(DecoderFailure):
            await asyncio.wait_for(sess.task, 10)
        assert sess.s2c.queue.empty()

    with with_registry() as reg:
        asyncio.run(main(reg))


# ===========================================================================
# The SlotNo codec (SerialiseNodeToClient.hs:376-381)
# ===========================================================================


@pytest.mark.parametrize(
    ("wire", "slot"),
    [
        ("182a", 42),  # the golden SlotNo_<Era> (exampleSlotNo = 42)
        ("1b000000000000002a", 42),  # cborg decodeWord64: a non-canonical head is accepted
        ("19052f", 1327),
        ("1bffffffffffffffff", 2**64 - 1),
    ],
)
def test_slot_no_decodes_like_decode_word64(wire: str, slot: int) -> None:
    from vibe.cardano.binary.decoder import decode_full

    assert decode_full(0, "SlotNo", decode_slot_no, bytes.fromhex(wire)) == slot


@pytest.mark.parametrize("wire", ["20", "c249010000000000000000", "f93c00", "40"])
def test_slot_no_rejects_what_decode_word64_rejects(wire: str) -> None:
    """A negative integer, a bignum, a float and a byte string are not a ``Word64``."""
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import DecoderError

    with pytest.raises(DecoderError):
        decode_full(0, "SlotNo", decode_slot_no, bytes.fromhex(wire))


def test_slot_no_encodes_as_the_golden() -> None:
    assert encode_slot_no(42) == _golden("SlotNo_Conway")


# ===========================================================================
# T9: ouroboros-network's prop_channel with the example client and server
# ===========================================================================


def _encode_int(n: int) -> bytes:
    """``Serialise Int``'s ``encodeInt`` (the test's ``TxId``; Test.hs:205-210)."""
    e = new_encoder()
    e.encode_int(n)
    return e.result()


def _decode_int(d: Decoder) -> int:
    return d.decode_int()


#: ``codecLocalTxMonitor maxBound S.encode S.decode ...`` (Test.hs:84-91): V2, ``Tx`` is its ``TxId``.
TEST_CODEC = ltm_codec.cardano_codec_local_tx_monitor(
    NodeToClientVersion.NodeToClientV_23,
    _encode_int,
    _decode_int,
    _encode_int,
    _decode_int,
    encode_slot_no,
    decode_slot_no,
)


def _example_server(slot: int, all_txs: list[int]) -> ltm_server.ServerStIdle[int, int, int, None]:
    """``localTxMonitorServer txId (slot, allTxs)`` (Examples.hs:55-113), with ``txId = id``."""

    async def done() -> None:
        return None

    async def acquire() -> Any:
        return acquiring()

    idle = ltm_server.ServerStIdle(recv_msg_acquire=acquire, recv_msg_done=done)

    def acquiring() -> Any:
        return ltm_server.SendMsgAcquired(slot, acquired(list(all_txs)))

    def acquired(txs: list[int]) -> Any:
        async def await_acquire() -> Any:
            return acquiring()

        async def release() -> Any:
            return idle

        async def next_tx() -> Any:
            if not txs:
                return ltm_server.SendMsgReplyNextTx(None, acquired([]))
            return ltm_server.SendMsgReplyNextTx(txs[0], acquired(txs[1:]))

        async def has_tx(ix: int) -> Any:
            return ltm_server.SendMsgReplyHasTx(ix in all_txs, this)

        async def get_sizes() -> Any:
            n = len(all_txs)
            return ltm_server.SendMsgReplyGetSizes(ltm.MempoolSizeAndCapacity(n, n, n), this)

        async def get_measures() -> Any:
            return ltm_server.SendMsgReplyGetMeasures(
                ltm.MempoolMeasures(
                    len(all_txs),
                    {
                        ltm.MeasureName("tx_size_bytes"): ltm.SizeAndCapacity(192, 1024),
                        ltm.MeasureName("ref_scripts_size_bytes"): ltm.SizeAndCapacity(1024, 4096),
                    },
                ),
                this,
            )

        this = ltm_server.ServerStAcquired(
            recv_msg_next_tx=next_tx,
            recv_msg_has_tx=has_tx,
            recv_msg_get_sizes=get_sizes,
            recv_msg_get_measures=get_measures,
            recv_msg_await_acquire=await_acquire,
            recv_msg_release=release,
        )
        return this

    return idle


async def _ready(x: Any) -> Any:
    return x


async def _example_client(
    channel: _End, cuts: list[list[int]]
) -> tuple[list[tuple[int, bool]], ltm.MempoolSizeAndCapacity]:
    """``localTxMonitorClient txId`` (Examples.hs:24-50) through ``TEST_CODEC``.

    Each message is sent in pieces cut at the next entry of ``cuts`` (the
    ``splits2``/``splits3`` of Test.hs:57-58 applied to the server's input).
    """
    reader = ChannelReader(channel)
    n = 0

    async def send(msg: Any) -> None:
        nonlocal n
        data = TEST_CODEC.encode(msg)
        points = sorted({c % (len(data) + 1) for c in cuts[n % len(cuts)]} | {0, len(data)})
        n += 1
        for lo, hi in zip(points, points[1:], strict=False):
            await channel.send(data[lo:hi])

    async def recv(state: Any) -> Any:
        msg, _ = TEST_CODEC.decode(state, await reader.read(state))
        return msg

    await send(ltm.MsgAcquire())
    assert isinstance(await recv(ltm.StAcquiring), ltm.MsgAcquired)
    acc: list[tuple[int, bool]] = []
    while True:
        await send(ltm.MsgNextTx())
        reply = await recv(BUSY[ltm.StBusyKind.NextTx])
        if reply.tx is None:
            break
        await send(ltm.MsgHasTx(reply.tx))
        acc.append((reply.tx, (await recv(BUSY[ltm.StBusyKind.HasTx])).has))
    await send(ltm.MsgGetSizes())
    sizes = (await recv(BUSY[ltm.StBusyKind.GetSizes])).sizes
    await send(ltm.MsgRelease())
    await send(ltm.MsgDone())
    return acc, sizes


@settings(
    derandomize=True,
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
@given(
    slot=st.integers(0, 2**64 - 1),
    txs=st.lists(st.integers(-(2**63), 2**63 - 1), max_size=12, unique=True),
    cuts=st.lists(st.lists(st.integers(0, 64), max_size=2), min_size=1, max_size=4),
)
def test_prop_channel(slot: int, txs: list[int], cuts: list[list[int]]) -> None:
    """T9: ``prop_channel`` (Test.hs:165-174): the client sees ``[(tx, True) | tx <- txs]``.

    And ``numberOfTxs == length txs`` (``prop_direct``, Test.hs:135-150). Every
    client message reaches the server cut in up to three pieces (Test.hs:57-58).
    """

    async def main() -> tuple[Any, Any]:
        c2s, s2c = _Pipe(), _Pipe()
        server = asyncio.ensure_future(
            ltm_server.local_tx_monitor_server_peer(
                TEST_CODEC, _End(s2c, c2s), _ready(_example_server(slot, txs))
            )
        )
        client = await _example_client(_End(c2s, s2c), cuts)
        return client, await asyncio.wait_for(server, 10)

    (got, sizes), (result, trailing) = asyncio.run(main())
    assert got == [(tx, True) for tx in txs]
    assert sizes.number_of_txs == len(txs)
    assert (result, trailing) == (None, None)


def test_example_server_get_measures_and_await_acquire() -> None:
    """The example server's GetMeasures and AwaitAcquire (Examples.hs:85-112) through the peer.

    ``MsgReplyGetMeasures`` is ``[12, txCount, {text => [size, capacity]}]``
    in ascending key order (Codec.hs:104-108, 183-189); AwaitAcquire answers
    ``MsgAcquired slot`` again.
    """

    async def main() -> list[bytes]:
        c2s, s2c = _Pipe(), _Pipe()
        server = asyncio.ensure_future(
            ltm_server.local_tx_monitor_server_peer(
                TEST_CODEC, _End(s2c, c2s), _ready(_example_server(7, [1, 2]))
            )
        )
        out = []
        for msg in (ACQUIRE, GET_MEASURES, AWAIT_ACQUIRE):
            await c2s.send(msg)
            out.append(await asyncio.wait_for(s2c.queue.get(), 10))
        await c2s.send(RELEASE)
        await c2s.send(DONE)
        assert await asyncio.wait_for(server, 10) == (None, None)
        return out

    acquired, measures, again = asyncio.run(main())
    assert acquired == again == bytes.fromhex("820207")
    assert measures == bytes.fromhex(
        "830c02a2"
        + "76" + b"ref_scripts_size_bytes".hex() + "82" + "190400" + "191000"
        + "6d" + b"tx_size_bytes".hex() + "82" + "18c0" + "190400"
    )  # fmt: skip


def test_trailing_bytes_after_done_are_returned() -> None:
    """``runPeer`` returns the bytes received after ``MsgDone`` (``Maybe bytes``, Simple.hs:158-170)."""

    async def main() -> Any:
        c2s, s2c = _Pipe(), _Pipe()
        server = asyncio.ensure_future(
            ltm_server.local_tx_monitor_server_peer(
                TEST_CODEC, _End(s2c, c2s), _ready(_example_server(0, []))
            )
        )
        await c2s.send(DONE + b"\x81")
        return await asyncio.wait_for(server, 10)

    assert asyncio.run(main()) == (None, b"\x81")
