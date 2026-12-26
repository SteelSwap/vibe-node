"""The node's Cardano mempool against Haskell 11.2.4 (plan part m7.8.9d).

``MempoolImpl`` over :class:`~vibe.cardano.mempool.node_ledger.CardanoMempoolInstances`
(the hard fork ``LedgerSupportsMempool`` of m7.8.9c, the Conway era entry of m7.8.9b,
the HFC tick, the UTxO tables) on frozen Haskell states
(:mod:`vibe.tools.conformance.cardano_mempool`):

* the M7.4.21 gate corpus at PV 10 and PV 11 through the whole add path (``addTx``
  for a local client, the FIFOs, the timeouts on a simulated clock;
  Mempool/Update.hs:60-454): every decodable non-Plutus case gives Haskell's stage,
  TxId and era-local ``ApplyTxError`` bytes; the Plutus kinds fail closed
  (``MempoolFailClosed``), never with a verdict, and wait on m7.4.9b;
* revalidation (``implSyncWithLedger``, Update.hs:529-692; ``revalidateTxsFor``,
  Mempool/Impl/Common.hs:423-528): after the LedgerDB tip moves to a state Haskell
  froze, vibe keeps and drops exactly the transactions Haskell accepts and rejects
  on it, with the same ``ApplyTxErr`` bytes
  (``tests/conformance/vectors/mempool/revalidation_devnet.json``);
* LocalTxMonitor ``GetSizes``/``GetMeasures`` (Server.hs:66-84) after the corpus's
  accepted transactions: the sums Haskell's measure implies (``txInBlockSize`` =
  ``sizeTxF + perTxOverhead``, Shelley/Ledger/Mempool.hs:426-439) and the capacity
  of the frozen protocol parameters (``computeMempoolCapacity``, two blocks,
  Mempool/Capacity.hs:79-90);
* the key branches, checked by mutating their inputs: the slot the tick gets, the
  capacity's source, the fail-closed unwrap, ``txForgetValidated``, and the live
  tick's dependency on M7.4.25.
"""

from __future__ import annotations

import asyncio
import dataclasses as dc
import json
import os
from collections import Counter
from typing import Any

import pytest

from vibe.tools.conformance import cardano_mempool as cm
from vibe.tools.conformance import tx_corpus, txdiff
from vibe.tools.oracle.ledger import is_pinned

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

ROWS = tx_corpus.load_cases()
SHARDS = tx_corpus.shards(len(ROWS))
PVS = tx_corpus.PVS
PHASE2 = tx_corpus.PHASE2_KINDS

_SINKS: dict[int, cm.GateCorpusMempoolSink] = {}


def _sink(pv: int) -> cm.GateCorpusMempoolSink:
    if pv not in _SINKS:
        s = cm.GateCorpusMempoolSink(pv)
        s.prepare(ROWS, tx_corpus.load_verdicts(pv))
        _SINKS[pv] = s
    return _SINKS[pv]


def _want(v: dict[str, Any]) -> tuple[Any, ...]:
    return (v["stage"], v["txid"], v["err"])


# ---------------------------------------------------------------------------
# The gate corpus through MempoolImpl
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pv", "shard"),
    [(pv, s) for pv in PVS for s in SHARDS],
    ids=[f"pv{pv}-{s:02d}" for pv in PVS for s in SHARDS],
)
def test_mempool_matches_haskell(pv: int, shard: int) -> None:
    """Every decodable case of the shard outside the Plutus kinds: Haskell's stage, TxId, bytes."""
    sink = _sink(pv)
    lo, hi = shard * tx_corpus.SHARD, (shard + 1) * tx_corpus.SHARD
    bad = []
    for r, v in zip(ROWS[lo:hi], tx_corpus.load_verdicts(pv)[lo:hi], strict=True):
        if v["stage"] == "undecodable" or r["kind"] in PHASE2:
            continue
        got = sink.judge(r)
        if got != _want(v):
            bad.append((r["n"], r["kind"], _want(v), got))
    assert not bad, bad[:3]


@pytest.mark.parametrize("pv", PVS)
def test_every_non_plutus_case_is_judged(pv: int) -> None:
    """The counts the shards cover: 7916 decodable non-Plutus cases per PV, every stage seen."""
    seen: Counter[str] = Counter()
    for r, v in zip(ROWS, tx_corpus.load_verdicts(pv), strict=True):
        if v["stage"] != "undecodable" and r["kind"] not in PHASE2:
            seen[v["stage"]] += 1
    assert sum(seen.values()) == 7916, seen
    assert seen["accepted"] > 4000 and seen["ledger_reject"] > 3700, seen


def _phase2(pv: int) -> tuple[list[Any], int]:
    sink = _sink(pv)
    wrong, closed = [], 0
    for r, v in tx_corpus.iter_rows(pv):
        if r["kind"] not in PHASE2 or v["stage"] == "undecodable":
            continue
        got = sink.judge(r)
        if got[0] == "fail_closed":
            closed += 1
        elif got != _want(v):
            wrong.append((r["n"], r["kind"], _want(v), got))
    return wrong, closed


@pytest.mark.parametrize("pv", PVS)
def test_plutus_kinds_fail_closed(pv: int) -> None:
    """The 430 Plutus cases per PV are refused per transaction with ``MempoolFailClosed``:
    never accepted, never a made-up ``ApplyTxError``.
    """
    wrong, closed = _phase2(pv)
    assert not wrong, wrong[:3]
    assert closed == 430, closed


@pytest.mark.parametrize("pv", PVS)
def test_plutus_kinds_through_the_mempool_wait_on_m7_4_9b(pv: int) -> None:
    """Haskell's verdicts for the Plutus kinds through the mempool, once m7.4.9b lands.

    Strict xfail (mempool-forge.toml): a wrong verdict is an ``AssertionError``, not
    the registered failure; the cases that fail closed raise ``NotImplementedError``
    naming ``MempoolFailClosed``.
    """
    wrong, closed = _phase2(pv)
    assert not wrong, wrong[:3]
    if closed:
        raise NotImplementedError(f"MempoolFailClosed: {closed} Plutus cases at pv{pv} (m7.4.9b)")


# ---------------------------------------------------------------------------
# Revalidation
# ---------------------------------------------------------------------------


def test_revalidation_matches_haskell() -> None:
    """``implSyncWithLedger`` on Haskell's new tip: the same kept and dropped txs, the same bytes."""
    frozen = cm.load_revalidation()
    assert is_pinned(frozen["oracle"]["image_id"])
    assert frozen["slot"] == cm.SLOT
    want_kept = [a["n"] for a in frozen["answers"] if a["accepted"]]
    want_dropped = {a["n"]: a["err_cbor"] for a in frozen["answers"] if not a["accepted"]}
    assert len(frozen["mempool"]) == 218
    assert set(want_dropped) == set(frozen["in_new_tip"]) and len(want_dropped) == 15
    kept, dropped = cm.revalidate(frozen)
    assert kept == want_kept
    assert {n: e.hex() for n, e in dropped.items()} == want_dropped


def test_revalidation_with_a_wrong_tip_state_disagrees() -> None:
    """Mutation: revalidating on the start state instead of Haskell's new tip keeps everything,
    so the differential above can fail.
    """
    frozen = dict(cm.load_revalidation())
    frozen["new_tip_nes_cbor"] = json.loads(txdiff.CORPUS_META.read_text())["mempool_start"][
        "nes_cbor"
    ]
    kept, dropped = cm.revalidate(frozen)
    assert not dropped and len(kept) == 218


@pytest.mark.oracle
def test_revalidation_freeze_reproduces() -> None:
    """The oracle (e4, pinned) still gives the frozen revalidation answers."""
    from vibe.tools.oracle.ledger import image_available, image_id

    image = os.environ.get("VIBE_LEDGER_ORACLE_IMAGE", cm.REVALIDATION_IMAGE)
    if not image_available(image) or not is_pinned(image_id(image)):
        pytest.skip(f"ledger oracle image {image} is not a pinned local build")
    assert cm.freeze_revalidation(image) == cm.load_revalidation()


def test_revalidation_after_a_real_block() -> None:
    """``apply_block`` of a devnet-conway block spending mempool inputs, then revalidation."""
    pytest.skip(
        "VNODE-755: no frozen devnet-conway block carries the corpus's transactions and the "
        "forging keys were not kept; the oracle op (forge_block, or a frozen forged block) is "
        "specified in the card's oracle-ops note"
    )


# ---------------------------------------------------------------------------
# LocalTxMonitor sizes and measures
# ---------------------------------------------------------------------------


def _size_tx(cbor: bytes) -> int:
    """``sizeTxF``: the length of ``toCBORForSizeComputation`` (``[body, wits, aux]``,
    Alonzo/Tx.hs:377-385, 485-496), from Haskell's bytes: the four-element transaction
    without its one-byte ``isValid`` (the list header keeps its length).
    """
    assert cbor[0] == 0x84
    return len(cbor) - 1


def test_local_tx_monitor_sizes_and_measures_after_the_corpus() -> None:
    """``MsgReplyGetSizes``/``MsgReplyGetMeasures`` over the mempool with the 218 accepted txs."""
    from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
        CARDANO_NODE_TO_CLIENT_VERSION_19,
    )
    from vibe.cardano.consensus.miniprotocol.local_tx_monitor import codec as consensus_codec
    from vibe.cardano.consensus.miniprotocol.local_tx_monitor import server as consensus_server
    from vibe.cardano.consensus.shelley.ledger import get_pparams
    from vibe.cardano.network.node_to_client.local_tx_monitor import server as ltm_server
    from vibe.cardano.network.node_to_client.local_tx_monitor import type as ltm
    from vibe.core.resource_registry import with_registry

    nes = cm.mempool_start_nes()
    pp = get_pparams(nes)
    accepted = [r for r in txdiff.corpus_rows() if r["accepted"]]
    harness = cm.CardanoMempoolHarness(nes)
    cm.thread(
        harness, {r["n"]: (bytes.fromhex(r["cbor"]), r["accepted"]) for r in txdiff.corpus_rows()}
    )
    codec = consensus_codec.default_codec_local_tx_monitor(CARDANO_NODE_TO_CLIENT_VERSION_19)
    want_bytes = sum(_size_tx(bytes.fromhex(r["cbor"])) + 4 for r in accepted)
    want_cap_bytes = 2 * (pp.cpp_max_b_b_size - 1024)
    want_mem = 2 * pp.cpp_max_block_ex_units.un_ord_ex_units.mem
    want_steps = 2 * pp.cpp_max_block_ex_units.un_ord_ex_units.steps

    class End:
        def __init__(self, out: asyncio.Queue[bytes | None], inn: asyncio.Queue[bytes | None]):
            self.out, self.inn = out, inn

        async def send(self, data: bytes) -> None:
            await self.out.put(data)

        async def recv(self) -> bytes | None:
            return await self.inn.get()

    async def main(reg: Any) -> tuple[Any, Any]:
        c2s: asyncio.Queue[bytes | None] = asyncio.Queue()
        s2c: asyncio.Queue[bytes | None] = asyncio.Queue()
        task = asyncio.ensure_future(
            ltm_server.local_tx_monitor_server_peer(
                codec,
                End(s2c, c2s),
                consensus_server.local_tx_monitor_server(harness.mempool, reg, harness.inst),
            )
        )

        async def ask(msg: bytes) -> bytes:
            await c2s.put(msg)
            got = await asyncio.wait_for(s2c.get(), 10)
            assert got is not None
            return got

        try:
            await ask(bytes.fromhex("8101"))  # MsgAcquire
            sizes, rest = codec.decode(
                ltm.StBusy(ltm.StBusyKind.GetSizes), await ask(bytes.fromhex("8109"))
            )
            assert rest == b""
            measures, rest = codec.decode(
                ltm.StBusy(ltm.StBusyKind.GetMeasures), await ask(bytes.fromhex("810b"))
            )
            assert rest == b""
            return sizes, measures
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    with with_registry() as reg:
        sizes, measures = asyncio.run(main(reg))
    s = sizes.sizes
    assert s.number_of_txs == 218
    assert s.size_in_bytes == want_bytes == 64382 - 218 + 4 * 218
    assert s.capacity_in_bytes == want_cap_bytes
    by = {str(k): (sc.size, sc.capacity) for k, sc in measures.measures.measures_map.items()}
    assert by["transaction_bytes"] == (want_bytes, want_cap_bytes)
    assert by["ex_units_memory"] == (0, want_mem)
    assert by["ex_units_steps"] == (0, want_steps)
    assert by["reference_scripts_bytes"] == (0, 2 * 1024 * 1024)
    assert measures.measures.tx_count == 218


# ---------------------------------------------------------------------------
# The key branches
# ---------------------------------------------------------------------------


def test_the_tick_gets_the_slot_after_the_ledger_tip() -> None:
    """``tickLedgerState`` ticks to the tip's slot plus one (Common.hs:338-358): a mempool
    over a tip one slot earlier asks the frozen tick for 1349, which refuses it.
    """
    nes = cm.mempool_start_nes()
    old = cm.snapshot_telescope().current.current_state.shelley_ledger_tip
    with pytest.raises(AssertionError, match="not 1349"):
        cm.CardanoMempoolHarness(nes, tip=dc.replace(old, shelley_tip_slot_no=1348))


def test_the_live_tick_waits_on_m7_4_25() -> None:
    """Without the frozen stand-in the Conway tick is the era ledger's, which M7.4.25 registers."""
    from vibe.cardano.mempool.api import MEMPOOL_TIMEOUT_DEFAULTS, NoMempoolCapacityBytesOverride
    from vibe.cardano.mempool.init import open_mempool_without_sync_thread
    from vibe.cardano.mempool.node_ledger import CARDANO_MEMPOOL_INSTANCES

    ledger = cm.FrozenLedgerDB(cm.mempool_start_nes())
    with pytest.raises(NotImplementedError, match="m7.4.25"):
        open_mempool_without_sync_thread(
            CARDANO_MEMPOOL_INSTANCES,
            ledger.interface,
            cm.devnet_ledger_config(),
            NoMempoolCapacityBytesOverride(),
            MEMPOOL_TIMEOUT_DEFAULTS,
            lambda _ev: None,
        )


def test_the_capacity_comes_from_the_ticked_ledger(monkeypatch: pytest.MonkeyPatch) -> None:
    """``blockCapacityTxMeasure`` of the ticked state (MEMP-6): with ``maxBlockBodySize`` halved
    in the parameters ``getPParams`` reads from it, the mempool's byte capacity follows.
    """
    from vibe.cardano.consensus.shelley import ledger as shelley_ledger
    from vibe.core.stm import atomically

    nes = cm.mempool_start_nes()
    pp = shelley_ledger.get_pparams(nes)
    full = atomically(cm.CardanoMempoolHarness(nes).mempool.get_capacity)
    assert full.tm_phase1.byte_size.un_byte_size32 == 2 * (pp.cpp_max_b_b_size - 1024)
    small = dc.replace(pp, cpp_max_b_b_size=pp.cpp_max_b_b_size // 2)
    monkeypatch.setattr(shelley_ledger, "get_pparams", lambda _nes: small)
    half = atomically(cm.CardanoMempoolHarness(nes).mempool.get_capacity)
    assert half.tm_phase1.byte_size.un_byte_size32 == 2 * (pp.cpp_max_b_b_size // 2 - 1024)


def test_a_plutus_tx_is_refused_without_a_reply() -> None:
    """The fail-closed unwrap: an era's ``MempoolFailClosed`` leaves its
    ``HardForkApplyTxErrFromEra``, so the mempool's error is the refusal itself and the
    N2C encoder sends nothing (``MempoolFailClosedNoReply``), never an era encoding.
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
        CARDANO_NODE_TO_CLIENT_VERSION_19,
    )
    from vibe.cardano.consensus.hardfork.combinator.mempool import HardForkApplyTxErrFromEra
    from vibe.cardano.mempool.api import MempoolTxRejected
    from vibe.cardano.mempool.node_ledger import (
        MempoolFailClosed,
        MempoolFailClosedNoReply,
        encode_node_apply_tx_err,
    )

    sink = _sink(10)
    row = next(
        r
        for r, v in tx_corpus.iter_rows(10)
        if r["kind"] in PHASE2
        and v["stage"] != "undecodable"
        and sink.judge(r)[0] == "fail_closed"
    )
    state = sink.before[row["base_n"]] if row["base_n"] is not None else sink.start
    sink.harness.restore(state)
    res = sink.harness.add(cm.conway_gentx(bytes.fromhex(row["cbor"])))
    sink.harness.restore(state)
    assert isinstance(res, MempoolTxRejected)
    assert isinstance(res.err, MempoolFailClosed)
    enc = encode_node_apply_tx_err(CARDANO_NODE_TO_CLIENT_VERSION_19)
    with pytest.raises(MempoolFailClosedNoReply):
        enc(res.err)
    with pytest.raises(MempoolFailClosedNoReply):  # wrapped, as the HFC instance raises it
        enc(HardForkApplyTxErrFromEra(CardanoEra.CONWAY, res.err))


def test_tx_forget_validated_gives_back_the_submitted_tx() -> None:
    """``txForgetValidated`` of each mempool entry is the ``GenTx`` that was added, byte for byte."""
    from vibe.cardano.serialization.gentx import encode_gentx_payload

    harness = cm.CardanoMempoolHarness(cm.mempool_start_nes())
    rows = [r for r in txdiff.corpus_rows() if r["accepted"]][:20]
    added = []
    for r in rows:
        g = cm.conway_gentx(bytes.fromhex(r["cbor"]))
        harness.add(g)
        added.append(g)
    back = [harness.inst.tx_forget_validated(t[0]) for t in harness.snapshot().snapshot_txs]
    assert [bytes(b.tx_id) for b in back] == [bytes(g.tx_id) for g in added]
    assert [encode_gentx_payload(b) for b in back] == [encode_gentx_payload(g) for g in added]


def test_open_node_mempool_over_a_ledger_interface(monkeypatch: pytest.MonkeyPatch) -> None:
    """``open_node_mempool(registry, LedgerInterface, cfg)``: the Cardano mempool with its sync
    watcher, its capacity from the ticked ledger, admitting what Haskell accepted; the HFC
    config is required. The watcher thread ticks too, so the frozen tick is the Conway era
    ledger for this test (the registry's threads do not inherit the context).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.hardfork.combinator import ledger as hfl
    from vibe.cardano.mempool.api import AddTxOnBehalfOf, MempoolTxAdded
    from vibe.cardano.mempool.node_ledger import open_node_mempool
    from vibe.core.resource_registry import with_registry
    from vibe.core.stm import atomically

    monkeypatch.setitem(hfl._REAL_ERA_LEDGERS, CardanoEra.CONWAY, cm.FrozenTick())
    ledger = cm.FrozenLedgerDB(cm.mempool_start_nes())
    iface = ledger.interface
    first = next(r for r in txdiff.corpus_rows() if r["accepted"])
    with with_registry() as reg:
        with pytest.raises(TypeError, match="LedgerConfig"):
            open_node_mempool(reg, iface)
        mp, got = open_node_mempool(reg, iface, cm.devnet_ledger_config())
        assert got is iface
        cap = atomically(mp.get_capacity)
        assert cap.tm_phase1.byte_size.un_byte_size32 == 129024
        gtx = cm.conway_gentx(bytes.fromhex(first["cbor"]))
        assert isinstance(mp.add_tx(AddTxOnBehalfOf.ADD_TX_FOR_LOCAL_CLIENT, gtx), MempoolTxAdded)
