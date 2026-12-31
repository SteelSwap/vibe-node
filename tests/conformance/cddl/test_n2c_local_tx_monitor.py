"""CDDL lane, LocalTxMonitor: every frame vibe's running server writes against local-tx-monitor.cddl.

Haskell counterpart: the ``LocalTxMonitor`` encoding case of cardano-diffusion's
``protocols-cddl`` suite (ouroboros-network, cardano-diffusion/protocols/cddl/
Main.hs, ``prop_encodeLocalTxMonitor``): every message the codec writes is a
``localTxMonitorMessage`` (``specs/local-tx-monitor.cddl``). There ``txId``,
``tx`` are ``any`` and ``slotNo`` is ``word64`` (``specs/network.base.cddl``).

Here the frames are the ones the m7.8.11a server (consensus's
``localTxMonitorServer`` through ``localTxMonitorServerPeer`` and
``cTxMonitorCodec``) writes in three runs:

* the frozen live 11.2.4 session (``tests/conformance/vectors/network/
  n2c_sessions.jsonl``) on an empty mempool over the stand-in ledger
  (``vibe.cardano.testing.fakes.mempool_ledger``);
* every m7.8.3b GetSizes/GetMeasures session with its capacity override
  (``tests/conformance/vectors/mempool/measures_devnet.json``);
* a snapshot holding every era's ``GenTx`` golden (test-only accepting
  instance): Acquire, GetSizes, GetMeasures, HasTx, NextTx to the end,
  AwaitAcquire woken by an add.

The byte-for-byte checks against Haskell are in
packages/vibe-cardano/tests/network/n2c/test_local_tx_monitor_server.py.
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
from vibe.cardano.consensus.ledger.supports_mempool import ByteSize32, TxMeasure
from vibe.cardano.consensus.miniprotocol.local_tx_monitor import codec as ltm_codec
from vibe.cardano.consensus.miniprotocol.local_tx_monitor import server as ltm_cserver
from vibe.cardano.consensus.shelley.mempool import AlonzoMeasure, ExUnitsNatural, RefScriptSize
from vibe.cardano.mempool import node_ledger as nl
from vibe.cardano.mempool.api import (
    MEMPOOL_TIMEOUT_DEFAULTS,
    AddTxOnBehalfOf,
    MempoolCapacityBytesOverride,
    NoMempoolCapacityBytesOverride,
)
from vibe.cardano.mempool.init import open_mempool
from vibe.cardano.network.block import Point
from vibe.cardano.network.node_to_client._cbor_codec import run_decoder
from vibe.cardano.network.node_to_client.local_tx_monitor import server as ltm_server
from vibe.cardano.network.txsubmission.cardano_codec import decode_node_to_node_gentx
from vibe.cardano.testing.fakes.mempool_ledger import (
    FixedTipLedger,
    FixedTipLedgerState,
    StandInCardanoMempoolInstances,
    StandInMempoolConfig,
    capacity_unit_of_protocol_params,
)
from vibe.core.resource_registry import with_registry
from vibe.tools.oracle.cddl import CddlOracle

pytestmark = pytest.mark.oracle

SPEC = "network/local-tx-monitor"
ROOT = Path(__file__).resolve().parents[3]
VECTORS = ROOT / "tests/conformance/vectors"
GOLDEN = (
    ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "QueryVersion3/CardanoNodeToClientVersion19"
)
ERAS = ["Byron", "Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway", "Dijkstra"]
CODEC = ltm_codec.default_codec_local_tx_monitor(CARDANO_NODE_TO_CLIENT_VERSION_19)
HASH = b"\x5a" * 32


class _Pipe:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    async def send(self, data: bytes) -> None:
        await self.queue.put(data)

    async def recv(self) -> bytes | None:
        return await self.queue.get()


class _End:
    def __init__(self, out: _Pipe, inn: _Pipe) -> None:
        self.out, self.inn = out, inn

    async def send(self, data: bytes) -> None:
        await self.out.send(data)

    async def recv(self) -> bytes | None:
        return await self.inn.recv()


class _Accepting(StandInCardanoMempoolInstances):
    """Test-only: every tx is valid, measured by its wire size."""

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


def _mempool(reg: Any, inst: Any, unit: Any, tip_slot: int, override: Any) -> Any:
    ledger = FixedTipLedger(FixedTipLedgerState(Point(tip_slot, HASH)))
    return open_mempool(
        inst,
        reg,
        ledger.interface,
        StandInMempoolConfig(unit),
        override,
        MEMPOOL_TIMEOUT_DEFAULTS,
        lambda _ev: None,
    )


async def _run(mp: Any, inst: Any, reg: Any, script: list[Any]) -> list[bytes]:
    """Send ``script`` (bytes to send, or a callable to run first); collect every frame written."""
    c2s, s2c = _Pipe(), _Pipe()
    task = asyncio.ensure_future(
        ltm_server.local_tx_monitor_server_peer(
            CODEC, _End(s2c, c2s), ltm_cserver.local_tx_monitor_server(mp, reg, inst)
        )
    )
    for step in script:
        if callable(step):
            await asyncio.sleep(0.2)
            step()
        else:
            await c2s.send(step)
    await asyncio.wait_for(task, 10)
    frames = []
    while not s2c.queue.empty():
        frame = s2c.queue.get_nowait()
        assert frame is not None
        frames.append(frame)
    return frames


def _frames() -> list[tuple[str, bytes]]:
    out: list[tuple[str, bytes]] = []
    sessions = [
        json.loads(x)
        for x in (VECTORS / "network/n2c_sessions.jsonl").read_text().splitlines()
        if x.strip()
    ]
    frozen = [bytes.fromhex(r["sent_hex"]) for r in sessions if r["session"] == "local-tx-monitor"]
    pp = json.loads((VECTORS / "mempool/capacity_devnet.json").read_text())["protocol_parameters"]
    cases = json.loads((VECTORS / "mempool/measures_devnet.json").read_text())["cases"]
    golden = [(GOLDEN / f"GenTx_{era}").read_bytes() for era in ERAS]
    txs = [run_decoder(decode_node_to_node_gentx, g)[0] for g in golden]
    ids = [(GOLDEN / f"GenTxId_{era}").read_bytes() for era in ERAS]
    unit = TxMeasure(
        AlonzoMeasure(ByteSize32(1 << 20), ExUnitsNatural(5_000_000, 9_000_000)),
        RefScriptSize(ByteSize32(200_000)),
    )

    async def main(reg: Any) -> None:
        refusing = StandInCardanoMempoolInstances()
        mp = _mempool(
            reg,
            refusing,
            capacity_unit_of_protocol_params(pp),
            1326,
            NoMempoolCapacityBytesOverride(),
        )
        out.extend(("frozen", f) for f in await _run(mp, refusing, reg, frozen))
        for case in cases:
            override = (
                NoMempoolCapacityBytesOverride()
                if case["override"] is None
                else MempoolCapacityBytesOverride(ByteSize32(case["override"]))
            )
            mp = _mempool(
                reg,
                refusing,
                capacity_unit_of_protocol_params(case["protocol_parameters"]),
                case["tip"]["slot"],
                override,
            )
            sent = [bytes.fromhex(r["sent_hex"]) for r in case["local_tx_monitor"]]
            out.extend((case["label"], f) for f in await _run(mp, refusing, reg, sent))
        inst = _Accepting()
        mp = _mempool(reg, inst, unit, 1326, NoMempoolCapacityBytesOverride())
        for tx in txs[:-1]:
            mp.add_tx(AddTxOnBehalfOf.ADD_TX_FOR_LOCAL_CLIENT, tx)
        script: list[Any] = [b"\x81\x01", b"\x81\x09", b"\x81\x0b"]
        script += [b"\x82\x07" + i for i in ids]
        script += [b"\x81\x05"] * len(ERAS)
        script += [b"\x81\x0b", b"\x81\x01"]  # GetMeasures on the empty cursor, AwaitAcquire
        script += [lambda: mp.add_tx(AddTxOnBehalfOf.ADD_TX_FOR_LOCAL_CLIENT, txs[-1])]
        script += [b"\x81\x05"] * (len(ERAS) + 1) + [b"\x81\x03", b"\x81\x00"]
        out.extend(("goldens", f) for f in await _run(mp, inst, reg, script))

    with with_registry() as reg:
        asyncio.run(main(reg))
    return out


def test_every_server_frame_is_a_local_tx_monitor_message(cddl: CddlOracle) -> None:
    """Every frame of the three runs validates as ``localTxMonitorMessage``."""
    frames = _frames()
    assert len(frames) > 40
    kinds = {f[1] for _, f in frames}
    assert kinds >= {
        2,
        6,
        8,
        10,
        12,
    }  # Acquired, ReplyNextTx, ReplyHasTx, ReplyGetSizes, ReplyGetMeasures
    bad = []
    for label, data in frames:
        v = cddl.check(SPEC, data, "localTxMonitorMessage")
        if not v.valid:
            bad.append(f"{label}: {data.hex()[:120]}: {v.message[:400]}")
    assert not bad, "\n".join(bad[:10])
