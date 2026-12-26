"""The node's mempool: Cardano ids and sizes, failing closed, and its wiring into N2N and N2C (m7.8.7c).

Haskell expectations, with their sources (ouroboros-consensus 88ae3dbc under
``vendor/ouroboros-consensus/``; ``Update.hs``, ``Common.hs`` and ``Init.hs``
are ``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Mempool/``):

* the ``GenTx``/``GenTxId`` goldens of ``CardanoNodeToNodeVersion2``
  (``ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2/``):
  the node's ``txId`` of each Shelley-based ``GenTx_<era>`` is
  ``GenTxId_<era>`` (the same example, ``Shelley/Examples.hs:105, :241``), and
  the ``txWireSize`` of every era's
  (``HardFork/Combinator/Mempool.hs:314-326`` over
  ``Shelley/Ledger/Mempool.hs:531-549`` and ``Byron/Ledger/Mempool.hs:150-157``)
  is the length of the golden;
* the m7.0.10b devnet run (``tests/conformance/vectors/ledger/n2c_submit.jsonl``):
  each sent ``MsgSubmitTx``'s ``GenTx``, its ``txid`` and, where the node
  decoded it, the oracle's ``gentx_txid``;
* the sync watcher (Init.hs:54-82): it syncs once at start and on every tip
  change; the slot is ``succ`` of the tip slot, ``minimumPossibleSlotNo`` at
  ``Origin`` (Common.hs:338-357); a sync is enclosed in
  ``TraceMempoolSynced`` (Update.hs:546), and one with neither tip nor slot
  changed traces ``TraceMempoolSyncNotNeeded`` (Update.hs:566);
* ``localTxMonitorServer`` (``MiniProtocol/LocalTxMonitor/Server.hs:36-100``)
  and ``localTxSubmissionServer`` (``MiniProtocol/LocalTxSubmission/Server.hs:30-36``);
* ``Network/NodeToNode.hs:364-374`` (the V1 inbound's reader and writer).

The fail-closed verdict (every transaction rejected) is Elder's decision on
VNODE-551 until M7.8.9 (``docs/specs/gaps/mempool.md``); a test-only
instance that accepts every tx stands in for the ledger where a test needs a
tx in the mempool.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.ledger.supports_mempool import ByteSize32, TxMeasure
from vibe.cardano.consensus.shelley.mempool import AlonzoMeasure, ExUnitsNatural, RefScriptSize
from vibe.cardano.mempool import node_ledger as nl
from vibe.cardano.mempool.api import (
    AddTxOnBehalfOf,
    MempoolTxAdded,
    MempoolTxRejected,
    NoMempoolCapacityBytesOverride,
)
from vibe.cardano.mempool.init import SYNC_WATCHER_LABEL, MempoolImpl, open_mempool
from vibe.cardano.mempool.internal_state import (
    TraceMempoolSynced,
    TraceMempoolSyncNotNeeded,
)
from vibe.cardano.network.block import Point
from vibe.cardano.network.node_to_client._cbor_codec import run_decoder
from vibe.cardano.network.txsubmission import codec as ts
from vibe.cardano.network.txsubmission import inbound_v1 as v1
from vibe.cardano.network.txsubmission.cardano_codec import (
    WireGenTx,
    cardano_codec_tx_submission2,
    decode_wire_gentx,
    decode_wire_gentxid,
    encode_wire_gentxid,
)
from vibe.cardano.network.txsubmission.mempool import map_tx_submission_mempool_reader
from vibe.cardano.node.kernel_api import get_mempool_reader, get_mempool_writer
from vibe.core.protocols.agency import PeerRole
from vibe.core.protocols.runner import ProtocolRunner
from vibe.core.resource_registry import ExceptionInLinkedThread, ResourceRegistry, with_registry
from vibe.core.stm import atomically

REMOTE = AddTxOnBehalfOf.ADD_TX_FOR_REMOTE_PEER
LOCAL = AddTxOnBehalfOf.ADD_TX_FOR_LOCAL_CLIENT
INST = nl.CardanoTxSubmissionInstances()

_ROOT = Path(__file__).resolve().parents[4]
_GOLDEN = (
    _ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "CardanoNodeToNodeVersion2"
)
_N2C_SUBMIT = _ROOT / "tests/conformance/vectors/ledger/n2c_submit.jsonl"
ERAS = ["Byron", "Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway", "Dijkstra"]
#: The eras whose ``GenTxId`` golden is ``txId`` of the ``GenTx`` golden
#: (``exampleGenTxId = txId exampleGenTx``, Shelley/Examples.hs:105, :241).
#: Byron's examples are independent values (Byron/Examples.hs).
SHELLEY_BASED = ERAS[1:]


def _golden(name: str) -> bytes:
    path = _GOLDEN / name
    if not path.exists():  # pragma: no cover - the submodule is always checked out in CI
        pytest.skip(f"golden {name} absent (vendor/ouroboros-consensus not checked out)")
    return path.read_bytes()


def _gentx(era: str) -> WireGenTx:
    value, rest = run_decoder(decode_wire_gentx, _golden(f"GenTx_{era}"))
    assert rest == b""
    return value


def _n2c_rows() -> list[dict[str, Any]]:
    if not _N2C_SUBMIT.exists():  # pragma: no cover - committed with m7.0.10b
        pytest.skip("n2c_submit.jsonl absent")
    return [json.loads(line) for line in _N2C_SUBMIT.read_text().splitlines() if line.strip()]


def _sent_gentx_bytes(row: dict[str, Any]) -> bytes:
    """The ``GenTx`` of the row's ``MsgSubmitTx`` frame ``[0, genTx]`` (LocalTxSubmission/Codec.hs)."""
    sent = bytes.fromhex(row["sent_hex"])
    assert sent[:2] == b"\x82\x00"
    return sent[2:]


def _wait(pred: Any, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.005)


# --------------------------------------------------------------------------
# txId and txWireSize against the goldens and the devnet run
# --------------------------------------------------------------------------


@pytest.mark.parametrize("era", SHELLEY_BASED)
def test_tx_id_of_each_golden_gentx_is_its_golden_gentxid(era: str) -> None:
    """``txId`` (SupportsMempool.hs:278-293) of ``GenTx_<era>`` is ``GenTxId_<era>`` (Examples.hs:105, :241)."""
    golden_id, rest = run_decoder(decode_wire_gentxid, _golden(f"GenTxId_{era}"))
    assert rest == b""
    tx_id = INST.tx_id(_gentx(era))
    assert tx_id == golden_id
    assert tx_id.raw_hash == golden_id.raw_hash
    assert encode_wire_gentxid(tx_id) == _golden(f"GenTxId_{era}")


@pytest.mark.parametrize("era", ERAS)
def test_tx_wire_size_of_each_golden_is_its_length(era: str) -> None:
    """``txWireSize`` is the wire size of the ``GenTx``: the HFC's two bytes, CBOR-in-CBOR or Byron's two."""
    assert INST.tx_wire_size(_gentx(era)) == len(_golden(f"GenTx_{era}"))


def test_wrap_cbor_in_cbor_overhead_matches_haskell_at_each_head_size() -> None:
    """``wrapCBORinCBOROverhead`` (Shelley/Ledger/Mempool.hs:531-544): 2 + head + size."""
    expected = {0: 3, 0x17: 26, 0x18: 28, 0xFF: 259, 0x100: 261, 0xFFFF: 65540, 0x10000: 65543}
    for size, total in expected.items():
        assert nl._wrap_cbor_in_cbor_overhead(size) == total  # noqa: SLF001


def test_tx_id_of_the_devnet_submissions_is_the_node_s() -> None:
    """Every sent ``GenTx``'s id is the body hash the run recorded; where 11.2.4 decoded it, its ``gentx_txid``."""
    rows = _n2c_rows()
    for row in rows:
        frame = _sent_gentx_bytes(row)
        gtx, rest = run_decoder(decode_wire_gentx, frame)
        assert rest == b""
        assert gtx.era_index == 6  # Conway
        assert gtx.tx_bytes == bytes.fromhex(row["cbor"]), row["label"]
        assert INST.tx_id(gtx).raw_hash.hex() == row["txid"], row["label"]
        assert INST.tx_wire_size(gtx) == len(frame), row["label"]
        if row["oracle"]["gentx_txid"] is not None:
            assert INST.tx_id(gtx).raw_hash.hex() == row["oracle"]["gentx_txid"], row["label"]
        same = nl.wire_gentx(6, bytes.fromhex(row["cbor"]))
        assert same == gtx and same.tx_id == gtx.tx_id
    assert sum(r["oracle"]["gentx_txid"] is not None for r in rows) == 3


# --------------------------------------------------------------------------
# Failing closed
# --------------------------------------------------------------------------


def _all_txs() -> list[WireGenTx]:
    txs = [_gentx(era) for era in ERAS]
    for row in _n2c_rows():
        txs.append(run_decoder(decode_wire_gentx, _sent_gentx_bytes(row))[0])
    return txs


def _submitted_bytes(tx: WireGenTx) -> bytes:
    """What the pre-M7 LocalTxSubmission codec hands over: the tx, or Byron's ``[tag, payload]``."""
    if tx.era_index == 0:
        return bytes([0x82, tx.byron_tag or 0]) + tx.tx_bytes
    return tx.tx_bytes


def _snapshot(mp: MempoolImpl) -> Any:
    return atomically(mp.get_snapshot)


def test_fail_closed_mempool_rejects_every_tx_and_admits_none() -> None:
    """Every golden and every devnet submission, remote or local: ``MempoolTxRejected``, snapshot empty."""
    with with_registry() as reg:
        mp, _ = nl.open_node_mempool(reg)
        for tx in _all_txs():
            for who in (REMOTE, LOCAL):
                result = mp.add_tx(who, tx)
                assert isinstance(result, MempoolTxRejected)
                assert result.tx is tx and result.err is nl.FAIL_CLOSED
        snap = _snapshot(mp)
        assert snap.snapshot_txs == []
        assert not any(snap.snapshot_has_tx(INST.tx_id(tx)) for tx in _all_txs())
        assert snap.snapshot_mempool_size.ms_num_txs == 0


def test_fail_closed_n2n_writer_rejects_and_the_inbound_keeps_going() -> None:
    """N2N: the V1 inbound pulls every tx, the writer rejects them all, the session ends cleanly at ``MsgDone``.

    ``mempoolAddTxs`` answers ``(accepted, [(txid, ())])`` (NodeKernel.hs:611-634);
    the inbound only traces rejections (Inbound/V1.hs:314-329), so the
    connection carries on: no protocol error, no mux error.
    """
    txs = _all_txs()
    by_id = {INST.tx_id(t): t for t in txs}
    txs = list(by_id.values())  # the short-signature rows share one body, so one id

    async def outbound(channel: Any, codec: Any) -> None:
        runner: ProtocolRunner[Any] = ProtocolRunner(
            role=PeerRole.Initiator,
            protocol=ts.TxSubmissionProtocol(),
            codec=codec,
            channel=channel,
            size_limits=ts.byte_limits_tx_submission2(),
            time_limits=ts.time_limits_tx_submission2(),
        )
        pending = list(txs)
        try:
            await runner.send_message(ts.MsgInit())
            while True:
                req = await runner.recv_message()
                if isinstance(req, ts.MsgRequestTxIds):
                    new, pending = pending[: req.req], pending[req.req :]
                    if req.blocking and not new:
                        await runner.send_message(ts.MsgDone())
                        return
                    await runner.send_message(
                        ts.MsgReplyTxIds(tuple((INST.tx_id(t), INST.tx_wire_size(t)) for t in new))
                    )
                else:
                    await runner.send_message(ts.MsgReplyTxs(tuple(by_id[i] for i in req.txids)))
        finally:
            await runner.aclose()

    async def main(reg: ResourceRegistry, mp: MempoolImpl) -> tuple[list[Any], Any]:
        a: asyncio.Queue[bytes] = asyncio.Queue()
        b: asyncio.Queue[bytes] = asyncio.Queue()
        codec = cardano_codec_tx_submission2()
        traces: list[Any] = []
        reader = map_tx_submission_mempool_reader(
            INST.tx_forget_validated, get_mempool_reader(mp, INST, reg)
        )
        writer = get_mempool_writer(mp, INST, reg)
        out = asyncio.ensure_future(outbound(_End(a, b), codec))
        err = None
        try:
            await asyncio.wait_for(
                v1.run_tx_submission_inbound(
                    _End(b, a), codec, reader, writer, init_delay=None, tracer=traces.append
                ),
                20,
            )
        except Exception as e:  # noqa: BLE001 - the inbound's exit is what is checked
            err = e
        finally:
            out.cancel()
            await asyncio.gather(out, return_exceptions=True)
        return traces, err

    with with_registry() as reg:
        mp, _ = nl.open_node_mempool(reg)
        traces, err = asyncio.run(main(reg, mp))
        assert err is None
        added = [t for t in traces if isinstance(t, v1.TraceTxInboundAddedToMempool)]
        assert [i for t in added for i in t.txids] == []
        collected = {
            i for t in traces if isinstance(t, v1.TraceTxSubmissionCollected) for i in t.txids
        }
        assert collected == set(by_id)
        assert _snapshot(mp).snapshot_txs == []


def test_fail_closed_local_submission_rejects_with_a_reason() -> None:
    """N2C: ``addLocalTxs`` answers ``SubmitFail`` (LocalTxSubmission/Server.hs:33-36); nothing is admitted."""
    from vibe.cardano.serialization import legacy_cbor

    async def main(reg: ResourceRegistry, mp: MempoolImpl) -> list[bytes | None]:
        out = []
        for tx in _all_txs():
            out.append(await nl.submit_local_tx(mp, reg, tx.era_index, _submitted_bytes(tx)))
        out.append(await nl.submit_local_tx(mp, reg, 6, b"\xff"))  # does not decode
        return out

    with with_registry() as reg:
        mp, _ = nl.open_node_mempool(reg)
        answers = asyncio.run(main(reg, mp))
        assert _snapshot(mp).snapshot_txs == []
    assert all(a is not None for a in answers)
    assert {legacy_cbor.loads(a) for a in answers[:-1]} == {nl.FAIL_CLOSED.reason}  # type: ignore[arg-type]
    assert legacy_cbor.loads(answers[-1]).startswith("the transaction does not decode")  # type: ignore[arg-type]


# --------------------------------------------------------------------------
# With a tx in the mempool: a test-only instance that accepts every tx
# --------------------------------------------------------------------------


class _AcceptingCardanoMempool(nl.FailClosedCardanoMempool):
    """Test-only: every tx is valid, measured by its wire size (stands in for the M7.8.9 ledger)."""

    def apply_tx(self, cfg: Any, wti: Any, slot: int, tx: Any, st: Any) -> tuple[Any, Any]:
        return st, tx

    def tx_measure_phase1(self, cfg: Any, st: Any, tx: Any) -> Any:
        return AlonzoMeasure(ByteSize32(nl.tx_wire_size(tx)), ExUnitsNatural(0, 0))

    def tx_measure_phase2(self, cfg: Any, st: Any, tx: Any) -> Any:
        return RefScriptSize.zero()

    def reapply_txs(self, cfg: Any, slot: int, txs: Any, st: Any) -> Any:
        from vibe.cardano.consensus.ledger.supports_mempool import ReapplyTxsResult

        return ReapplyTxsResult((), tuple(txs), st)


_UNIT = TxMeasure(
    AlonzoMeasure(ByteSize32(1 << 20), ExUnitsNatural(0, 0)), RefScriptSize(ByteSize32(0))
)


def _accepting_mempool(reg: ResourceRegistry) -> MempoolImpl:
    return open_mempool(
        _AcceptingCardanoMempool(),
        reg,
        nl.InterimNodeLedger().interface,
        nl.NodeMempoolConfig(_UNIT),
        NoMempoolCapacityBytesOverride(),
        None,
        lambda _ev: None,
    )


def test_a_golden_in_the_mempool_is_found_by_its_golden_id_everywhere() -> None:
    """``snapshotHasTx``, the reader's ``mempoolHasTx`` and LocalTxMonitor ``HasTx`` all answer true on ``GenTxId_Conway``.

    And LocalTxMonitor's ``NextTx`` gives the tx back (``txForgetValidated``,
    Server.hs:63-64), ``GetSizes`` counts it (Server.hs:67-75), and an id
    not in the mempool answers false.
    """
    golden_id, _ = run_decoder(decode_wire_gentxid, _golden("GenTxId_Conway"))
    other_id, _ = run_decoder(decode_wire_gentxid, _golden("GenTxId_Babbage"))
    conway = _gentx("Conway")

    async def main(reg: ResourceRegistry, mp: MempoolImpl) -> dict[str, Any]:
        reader = map_tx_submission_mempool_reader(
            INST.tx_forget_validated, get_mempool_reader(mp, INST, reg)
        )
        rsnap = await reader.mempool_get_snapshot()
        session = nl.TxMonitorSession(mp, reg)
        slot = await session.acquire()
        return {
            "reader": (rsnap.mempool_has_tx(golden_id), rsnap.mempool_has_tx(other_id)),
            "ids_after": rsnap.mempool_tx_ids_after(reader.mempool_zero_idx),
            "monitor": (
                await session.has_tx(golden_id.raw_hash),
                await session.has_tx(other_id.raw_hash),
            ),
            "slot": slot,
            "next": [await session.next_tx(), await session.next_tx()],
            "sizes": await session.sizes(),
        }

    with with_registry() as reg:
        mp = _accepting_mempool(reg)
        assert isinstance(mp.add_tx(REMOTE, conway), MempoolTxAdded)
        snap = _snapshot(mp)
        assert snap.snapshot_has_tx(golden_id) and not snap.snapshot_has_tx(other_id)
        got = asyncio.run(main(reg, mp))
    assert got["reader"] == (True, False)
    assert got["ids_after"] == [(golden_id, 1, len(_golden("GenTx_Conway")))]
    assert got["monitor"] == (True, False)
    assert got["slot"] == 0  # minimumPossibleSlotNo at Origin (Common.hs:355-357)
    assert got["next"] == [(6, conway.tx_bytes), None]
    assert got["sizes"] == (1, len(_golden("GenTx_Conway")), 2 * (1 << 20))


def test_tx_monitor_snapshot_is_the_acquired_one() -> None:
    """``HasTx`` and ``NextTx`` read the snapshot of the ``Acquire``, not the mempool now (Server.hs:44-66)."""
    conway, babbage = _gentx("Conway"), _gentx("Babbage")

    async def main(reg: ResourceRegistry, mp: MempoolImpl) -> tuple[bool, Any, bool]:
        session = nl.TxMonitorSession(mp, reg)
        await session.acquire()
        mp.add_tx(LOCAL, babbage)
        before = await session.has_tx(INST.tx_id(babbage).raw_hash)
        first = await session.next_tx()
        await session.acquire()
        after = await session.has_tx(INST.tx_id(babbage).raw_hash)
        return before, first, after

    with with_registry() as reg:
        mp = _accepting_mempool(reg)
        mp.add_tx(LOCAL, conway)
        before, first, after = asyncio.run(main(reg, mp))
    assert before is False
    assert first == (6, conway.tx_bytes)
    assert after is True


def test_tx_monitor_acquire_waits_off_the_loop_while_the_state_is_held() -> None:
    """``recvMsgAcquire`` is one ``atomically`` that waits on a held state; other coroutines keep running."""
    from vibe.core.stm import put_tmvar, take_tmvar

    async def main(reg: ResourceRegistry, mp: MempoolImpl) -> tuple[int, int]:
        var = mp.mp_env.mp_env_state_var
        held = atomically(lambda t: take_tmvar(t, var))
        task = asyncio.ensure_future(nl.TxMonitorSession(mp, reg).acquire())
        ticks = 0
        for _ in range(20):
            await asyncio.sleep(0.01)
            ticks += 1
        assert not task.done()
        atomically(lambda t: put_tmvar(t, var, held))
        return await asyncio.wait_for(task, 10), ticks

    with with_registry() as reg:
        mp, _ = nl.open_node_mempool(reg)
        slot, ticks = asyncio.run(main(reg, mp))
    assert (slot, ticks) == (0, 20)


def test_tx_monitor_without_a_mempool_is_empty() -> None:
    """The pre-M7 N2C server may run with no mempool (tests of the server alone): an empty one at slot 0."""

    async def main(reg: ResourceRegistry) -> tuple[Any, ...]:
        s = nl.TxMonitorSession(None, reg)
        return await s.acquire(), await s.next_tx(), await s.has_tx(b"\x00" * 32), await s.sizes()

    with with_registry() as reg:
        assert asyncio.run(main(reg)) == (0, None, False, (0, 0, 0))


# --------------------------------------------------------------------------
# The sync watcher over the interim ledger
# --------------------------------------------------------------------------


def test_watcher_follows_the_ledger_tip() -> None:
    """``forkSyncStateOnTipPointChange`` (Init.hs:54-82): a linked watcher; the slot is ``succ`` of the tip slot."""
    events: list[Any] = []
    ledger = nl.InterimNodeLedger()
    with with_registry() as reg:
        mp, got_ledger = nl.open_node_mempool(reg, ledger=ledger, tracer=events.append)
        assert got_ledger is ledger
        assert SYNC_WATCHER_LABEL in {t.name for t in threading.enumerate()}
        _wait(lambda: sum(isinstance(e, TraceMempoolSynced) for e in events) >= 2)
        assert _snapshot(mp).snapshot_slot_no == 0  # Origin: minimumPossibleSlotNo
        tip = Point(1358, b"\xd8" * 32)
        atomically(lambda t: t.write(ledger.var, nl.NodeMempoolLedgerState(tip)))
        _wait(lambda: _snapshot(mp).snapshot_slot_no == 1359)
        _wait(lambda: sum(isinstance(e, TraceMempoolSynced) for e in events) >= 4)
        n = len(events)
        mp.test_sync_with_ledger()  # neither tip nor slot changed
        assert [type(e) for e in events[n:]][1:-1] == [TraceMempoolSyncNotNeeded]
        assert events[n + 1] == TraceMempoolSyncNotNeeded(tip)


def test_watcher_failure_takes_the_registry_owner_down() -> None:
    """``forkLinkedWatcher``: the watcher is linked, so its exception reaches the node (Init.hs:66-67)."""
    ledger = nl.InterimNodeLedger()
    with pytest.raises(ExceptionInLinkedThread) as info:
        with with_registry() as reg:
            nl.open_node_mempool(reg, ledger=ledger)
            atomically(lambda t: t.write(ledger.var, object()))  # get_tip fails on it
            time.sleep(5)
    assert info.value.label == SYNC_WATCHER_LABEL  # type: ignore[attr-defined]


# --------------------------------------------------------------------------
# The node wiring
# --------------------------------------------------------------------------


def test_bundle_hands_the_inbound_the_node_reader_and_writer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NodeToNode.hs:364-374: ``mapTxSubmissionMempoolReader txForgetValidated $ getMempoolReader``, ``getMempoolWriter``.

    The responder bundle gives the V1 inbound the node mempool's reader and
    writer, over a registry of the connection's own that is closed when the
    server ends.
    """
    from vibe.cardano.network.txsubmission.codec import TX_SUBMISSION_N2N_ID
    from vibe.cardano.node.miniprotocol_bundle import launch_responder_bundle
    from vibe.core.multiplexer import MiniProtocolChannel

    seen: dict[str, Any] = {}
    stop = asyncio.Event()

    async def fake_inbound(channel: Any, codec: Any, reader: Any, writer: Any, **_kw: Any) -> None:
        tx = _gentx("Conway")
        seen["accepted"] = await writer.mempool_add_txs([tx])
        seen["has"] = (await reader.mempool_get_snapshot()).mempool_has_tx(INST.tx_id(tx))
        seen["registry"] = writer._registry  # noqa: SLF001
        stop.set()

    monkeypatch.setattr(v1, "run_tx_submission_inbound", fake_inbound)

    async def main(mp: MempoolImpl) -> None:
        channels = {
            TX_SUBMISSION_N2N_ID: MiniProtocolChannel(
                protocol_id=TX_SUBMISSION_N2N_ID, is_initiator=False
            )
        }
        # The responder starts on demand (StartOnDemand, Network/Mux.hs:581-606):
        # queue the peer's MsgInit ([6]) so the run starts.
        init = b"\x81\x06"
        channels[TX_SUBMISSION_N2N_ID].ingress.queue(init, 8 + len(init))
        tasks = await launch_responder_bundle(
            channels, None, mp, stop, peer_info="t", tx_submission_init_delay=None
        )
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 10)

    with with_registry() as reg:
        mp, _ = nl.open_node_mempool(reg)
        asyncio.run(main(mp))
    assert seen["accepted"] == ([], [(INST.tx_id(_gentx("Conway")), ())])
    assert seen["has"] is False
    assert seen["registry"] is not reg
    assert seen["registry"]._closing  # noqa: SLF001 - closed with the server


def test_node_no_longer_imports_the_legacy_mempool() -> None:
    """``run.py`` opens the M7 mempool; the pre-M7 module and ``LedgerTxValidator`` are gone from the node."""
    import vibe.cardano.node.run as run

    src = Path(run.__file__).read_text()
    assert "mempool.mempool" not in src and "LedgerTxValidator" not in src
    assert "open_node_mempool(threads.registry" in src
    mempool_pkg = Path(run.__file__).parents[1] / "mempool"
    assert not (mempool_pkg / "mempool.py").exists()
    assert not (mempool_pkg / "types.py").exists()


class _End:
    def __init__(self, out: asyncio.Queue[bytes], inp: asyncio.Queue[bytes]) -> None:
        self._out, self._in = out, inp

    async def send(self, data: bytes) -> None:
        await self._out.put(data)

    async def recv(self) -> bytes:
        return await self._in.get()
