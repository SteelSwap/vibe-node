"""vibe's mempool answers every step of every script as Haskell's mempool does (m7.8.7a).

Plan module 8.7a (``m7.8.7a-mempool-impl``, Plane VNODE-673). The vectors in
``tests/conformance/vectors/mempool/traces.jsonl`` were computed by Haskell's
own mempool (ouroboros-consensus 5.5.0.0, cardano-node 11.2.4) through the
``mempool-traces`` exporter (``infra/ledger-oracle/mempool-traces``, README.md
"Mempool traces"; ``vibe.tools.oracle.mempool_trace_vectors``): the library's
``openMempoolWithoutSyncThread`` over the ``unstable-mock-block`` UTxO ledger
and consensus-test's mocked ``LedgerInterface``
(``Test/Consensus/Mempool.hs:780-817``), each script run in ``IOSim``.

Each script is replayed on :func:`vibe.cardano.mempool.init.open_mempool_without_sync_thread`
over the Python port of that ledger (``vibe.cardano.testing.mock_ledger``)
and a simulated clock. After every step the result, every trace event (in
order) and the LedgerDB tip, in the exporter's JSON form, must equal
Haskell's exactly: ``addTx`` and ``testTryAddTx`` results with their diffs,
soft-timeout texts and durations, ``ExnMempoolTimeout``, every
``MempoolSnapshot`` field (txs with tickets and sizes, ``snapshotTxsAfter``
and ``snapshotLookupTx`` for every ticket, ``snapshotHasTx``, size, slot,
state hash, point, ``snapshotPartition`` at eight limits), ``getCapacity``,
``getSnapshotFor``. A production ``addTx`` that Haskell left blocked is
run in a thread and must still be blocked, after the same trace, when it
is cancelled. The tx bytes and ids the port computes must equal the bytes
Haskell's ``serialise`` wrote. The Python port of the mock ledger is checked
by the same comparisons: it is a fixture, and Haskell decides every answer.
"""

from __future__ import annotations

import hashlib
import json
import time
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.ledger.supports_mempool import (
    ApplyTxErrException,
    ByteSize32,
    TrivialTxMeasurePhase2,
    TxMeasure,
)
from vibe.cardano.mempool.api import (
    AddTxOnBehalfOf,
    ExnMempoolTimeout,
    MempoolCapacityBytesOverride,
    MempoolTimeoutConfig,
    MempoolTxAdded,
    MempoolTxRejected,
    NoMempoolCapacityBytesOverride,
)
from vibe.cardano.mempool.init import MempoolImpl, open_mempool_without_sync_thread
from vibe.cardano.mempool.internal_state import (
    FallingEdgeWith,
    MempoolClock,
    MempoolRejectedByLedger,
    TraceMempoolAddedTx,
    TraceMempoolAttemptingAdd,
    TraceMempoolCapacityChanged,
    TraceMempoolManuallyRemovedTxs,
    TraceMempoolRejectedTx,
    TraceMempoolRemoveTxs,
    TraceMempoolSynced,
    TraceMempoolSyncNotNeeded,
    TraceMempoolTipMovedBetweenSTMBlocks,
)
from vibe.cardano.network.block import BlockHash, GenesisHash, Origin
from vibe.cardano.testing import mock_ledger as m
from vibe.core.resource_registry import with_async
from vibe.core.stm import TVar, atomically

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

REPO = Path(__file__).resolve().parents[2]

VECTORS = REPO / "tests/conformance/vectors/mempool/traces.jsonl"
META = REPO / "tests/conformance/vectors/mempool/traces.meta.json"
UTIL_HS = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus/test/consensus-test/Test/Consensus/Mempool/Util.hs"
)
#: The Util.hs the exporter compiled (infra/ledger-oracle/mempool-traces/Dockerfile).
UTIL_HS_SHA256 = "b91ce9f8fbf699f3c302f4e08505836f6ead48dbde63d12bf2a9e681f8556d43"
PARTITION_LIMITS = (0, 50, 100, 200, 300, 512, 1024, 4096)
#: How long a blocked production add is watched before it is cancelled.
BLOCKED_WATCH_S = 0.3


def _lines() -> list[dict[str, Any]]:
    return [json.loads(x) for x in VECTORS.read_text().splitlines()]


LINES = _lines()


# --------------------------------------------------------------------------
# Script values -> Python
# --------------------------------------------------------------------------


def _tx(j: dict[str, Any]) -> m.SimpleGenTx:
    expiry = m.DO_NOT_EXPIRE if j["expiry"] is None else m.ExpireAtOnsetOf(j["expiry"])
    ins = frozenset((bytes.fromhex(h), ix) for h, ix in j["ins"])
    return m.mk_simple_gen_tx(m.MockTx(expiry, ins, tuple((a, n) for a, n in j["outs"])))


def _ms(x: int) -> Fraction:
    return Fraction(x, 1000)


# --------------------------------------------------------------------------
# Python answers -> the exporter's JSON form (Main.hs errJ, evJ, snapJ, ...)
# --------------------------------------------------------------------------


def _tx_in(i: tuple[bytes, int]) -> list[Any]:
    return [i[0].hex(), i[1]]


def _err(e: Any) -> dict[str, Any]:
    if isinstance(e, m.MockExpired):
        return {"MockExpired": [e.expired_at, e.now]}
    if isinstance(e, m.MockUtxoError):
        if isinstance(e.err, m.MissingInput):
            return {"MissingInput": _tx_in(e.err.tx_in)}
        return {"InputOutputMismatch": [e.err.input_amount, e.err.output_amount]}
    if isinstance(e, m.MockTxSizeTooBig):
        return {"MockTxSizeTooBig": [e.actual, e.limit]}
    if isinstance(e, m.MockMempoolError):
        return {"MockMempoolError": e.text}
    raise AssertionError(f"unexpected error {e!r}")


def _size(s: Any) -> list[int]:
    return [s.ms_num_txs, s.ms_num_bytes.un_byte_size32]


def _point(p: Any) -> Any:
    return "origin" if isinstance(p, Origin) else [p.slot, p.hash.hex()]


def _chain_hash(h: Any) -> str:
    if isinstance(h, GenesisHash):
        return "genesis"
    assert isinstance(h, BlockHash)
    return h.hash.hex()


def _vtx_id(vtx: m.ValidatedSimpleGenTx) -> str:
    return vtx.forget_validated_simple_gen_tx.simple_gen_tx_id.hex()


def _diffs(d: dict[Any, Any]) -> list[Any]:
    out = []
    for k in sorted(d):
        delta = d[k]
        out.append(
            [_tx_in(k), "delete" if isinstance(delta, m.Delete) else {"insert": list(delta.value)}]
        )
    return out


def _add_res(r: Any) -> dict[str, Any]:
    if isinstance(r, MempoolTxAdded):
        return {"added": _vtx_id(r.validated), "diffs": _diffs(r.diffs)}
    assert isinstance(r, MempoolTxRejected)
    return {"rejected": r.tx.simple_gen_tx_id.hex(), "err": _err(r.err)}


def _measure_bytes(tm: TxMeasure) -> int:
    return tm.tx_measure_byte_size().un_byte_size32


def _ev(e: Any) -> dict[str, Any]:
    if isinstance(e, TraceMempoolAddedTx):
        return {
            "ev": "added",
            "txid": _vtx_id(e.tx),
            "before": _size(e.size_before),
            "after": _size(e.size_after),
        }
    if isinstance(e, TraceMempoolRejectedTx):
        det: Any = (
            "ledger"
            if isinstance(e.details, MempoolRejectedByLedger)
            else {"timeout_soft": float(e.details.duration)}
        )
        return {
            "ev": "rejected",
            "txid": e.tx.simple_gen_tx_id.hex(),
            "err": _err(e.err),
            "details": det,
            "size": _size(e.size),
        }
    if isinstance(e, TraceMempoolRemoveTxs):
        return {
            "ev": "removed",
            "txs": [[t.simple_gen_tx_id.hex(), _err(err)] for t, err in e.txs],
            "size": _size(e.size),
        }
    if isinstance(e, TraceMempoolManuallyRemovedTxs):
        return {
            "ev": "manually_removed",
            "ids": [i.hex() for i in e.tx_ids],
            "invalidated": [t.simple_gen_tx_id.hex() for t in e.txs],
            "size": _size(e.size),
        }
    if isinstance(e, TraceMempoolSynced):
        return {
            "ev": "synced",
            "edge": "falling" if isinstance(e.edge, FallingEdgeWith) else "rising",
        }
    if isinstance(e, TraceMempoolCapacityChanged):
        return {
            "ev": "capacity_changed",
            "before": _measure_bytes(e.before),
            "after": _measure_bytes(e.after),
        }
    if isinstance(e, TraceMempoolSyncNotNeeded):
        return {"ev": "sync_not_needed", "point": _point(e.point)}
    if isinstance(e, TraceMempoolAttemptingAdd):
        return {"ev": "attempting", "txid": e.tx.simple_gen_tx_id.hex()}
    if isinstance(e, TraceMempoolTipMovedBetweenSTMBlocks):
        return {"ev": "tip_moved"}
    raise AssertionError(f"unexpected event {e!r}")


def _limit(n: int) -> TxMeasure:
    return TxMeasure(ByteSize32(n), TrivialTxMeasurePhase2())


def _snap(known: list[m.SimpleGenTx], s: Any) -> dict[str, Any]:
    txs = s.snapshot_txs
    newest = max([0, *(t for _, t, _ in txs)])
    tickets = range(newest + 3)
    partition = []
    for limit in PARTITION_LIMITS:
        in_block, size = s.snapshot_partition(_limit(limit))
        # Haskell's endorser-block part, at a zero limit: absent from vibe's
        # contract (Leios, API.hs:440-452); the exporter's count is checked to be 0.
        partition.append(
            [limit, [_vtx_id(v) for v in in_block], _measure_bytes(size.mm_tx_measure), 0]
        )
    lookups = []
    for n in tickets:
        v = s.snapshot_lookup_tx(n)
        lookups.append(None if v is None else _vtx_id(v))
    return {
        "txs": [[_vtx_id(v), t, _measure_bytes(sz)] for v, t, sz in txs],
        "after": [[t for _, t, _ in s.snapshot_txs_after(n)] for n in tickets],
        "lookup": lookups,
        "has": [s.snapshot_has_tx(tx.simple_gen_tx_id) for tx in known],
        "size": _size(s.snapshot_mempool_size),
        "slot": s.snapshot_slot_no,
        "state_hash": _chain_hash(s.snapshot_state_hash),
        "point": _point(s.snapshot_point),
        "partition": partition,
    }


# --------------------------------------------------------------------------
# Replay
# --------------------------------------------------------------------------


class _Run:
    """One script's mempool, ledger and trace, as Main.hs ``execScript`` sets them up."""

    def __init__(self, script: dict[str, Any]) -> None:
        self.cfg = m.MockConfig(script["max_tx_size"])
        self.ledger_var = TVar(m.test_init_ledger())
        self.events: list[Any] = []
        self.known: list[m.SimpleGenTx] = []
        self.clock = m.SimClock()
        override = (
            NoMempoolCapacityBytesOverride()
            if script["capacity_override"] is None
            else MempoolCapacityBytesOverride(ByteSize32(script["capacity_override"]))
        )
        to = script["timeouts_ms"]
        timeouts = None if to is None else MempoolTimeoutConfig(_ms(to[0]), _ms(to[1]), _ms(to[2]))
        self.mempool: MempoolImpl = open_mempool_without_sync_thread(
            m.SimpleBlockMempool(),
            m.mock_ledger_interface(self.ledger_var),
            self.cfg,
            override,
            timeouts,  # type: ignore[arg-type]
            self.events.append,
            MempoolClock(self.clock.get_monotonic_time, self.clock.thread_delay),
        )

    def note(self, tx: m.SimpleGenTx) -> None:
        if all(k.simple_gen_tx_id != tx.simple_gen_tx_id for k in self.known):
            self.known.append(tx)

    def step(self, step: dict[str, Any], expected: dict[str, Any]) -> Any:
        op = step["op"]
        mp = self.mempool
        if "tx" in step:
            tx = _tx(step["tx"])
            self.note(tx)
        if op == "add":
            who = _who(step["who"])
            if expected["result"] == "blocked":
                return self._blocked_add(who, tx)
            try:
                return _add_res(mp.add_tx(who, tx))
            except ExnMempoolTimeout as e:
                return {"exn_mempool_timeout": float(e.duration)}
        if op == "try_add":
            try:
                r = mp.test_try_add_tx(_ms(step["dt_ms"]), _who(step["who"]), tx)
            except ExnMempoolTimeout as e:
                return {"exn_mempool_timeout": float(e.duration)}
            return "no_space" if r is None else _add_res(r)
        if op == "remove":
            mp.remove_txs_even_if_valid([bytes.fromhex(h) for h in step["txids"]])
            return "ok"
        if op == "apply_to_ledger":
            st = self.ledger_var.value
            try:
                st2 = m.apply_tx_to_ledger(self.cfg, st, tx)
            except ApplyTxErrException as e:
                return {"ledger_error": _err(e.err)}
            atomically(lambda t: t.write(self.ledger_var, st2))
            return "ok"
        if op == "bump_tip":
            st = self.ledger_var.value
            atomically(lambda t: t.write(self.ledger_var, m.bump_tip(st)))
            return "ok"
        if op == "sync":
            return _snap(self.known, mp.test_sync_with_ledger())
        if op == "snapshot":
            return _snap(self.known, atomically(mp.get_snapshot))
        if op == "snapshot_for":
            st = self.ledger_var.value
            tip = st.simple_ledger_state.mock_tip
            slot = (0 if isinstance(tip, Origin) else tip.slot + 1) + step["slot_offset"]
            inst = m.SimpleBlockMempool()
            ticked = inst.apply_chain_tick(
                self.cfg, slot, m.SimpleLedgerState(st.simple_ledger_state, None)
            )
            values = st.simple_ledger_tables
            snap = mp.get_snapshot_for(
                slot, ticked, lambda keys: {k: values[k] for k in keys if k in values}
            )
            return {"slot": slot, "snapshot": _snap(self.known, snap)}
        if op == "capacity":
            return _measure_bytes(atomically(mp.get_capacity))
        raise AssertionError(op)

    def _blocked_add(self, who: AddTxOnBehalfOf, tx: m.SimpleGenTx) -> str:
        """Run the production add in a thread; it must block (Haskell's ``timeout`` ended it)."""
        n0 = len(self.events)

        def inner(thread: Any) -> str:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                attempts = [
                    e for e in self.events[n0:] if isinstance(e, TraceMempoolAttemptingAdd)
                ]
                if len(attempts) >= 2:
                    break
                time.sleep(0.01)
            time.sleep(BLOCKED_WATCH_S)
            return "running" if not thread_done(thread) else "returned"

        state = with_async(lambda: self.mempool.add_tx(who, tx), inner)
        return "blocked" if state == "running" else "returned"


def thread_done(thread: Any) -> bool:
    return thread._done.is_set()  # noqa: SLF001 - _OSThread exposes no poll


def _who(w: str) -> AddTxOnBehalfOf:
    return (
        AddTxOnBehalfOf.ADD_TX_FOR_LOCAL_CLIENT
        if w == "local"
        else AddTxOnBehalfOf.ADD_TX_FOR_REMOTE_PEER
    )


# --------------------------------------------------------------------------
# Tests
# --------------------------------------------------------------------------


def test_vectors_meta_matches() -> None:
    meta = json.loads(META.read_text())
    assert hashlib.sha256(VECTORS.read_bytes()).hexdigest() == meta["sha256"]
    assert meta["coverage"]["scripts"] == len(LINES)
    assert meta["haskell"]["test_module_sha256"] == UTIL_HS_SHA256


def test_exporter_compiled_the_vendored_util_hs() -> None:
    """The Util.hs (test block, ledger moves) the exporter compiled is the vendored pin's."""
    assert hashlib.sha256(UTIL_HS.read_bytes()).hexdigest() == UTIL_HS_SHA256


@pytest.mark.parametrize("line", LINES, ids=[x["script"]["name"] for x in LINES])
def test_tx_bytes_and_ids_match_haskell(line: dict[str, Any]) -> None:
    """``serialise`` and ``hashWithSerialiser`` of every script tx, as Haskell computed them."""
    for txid, cbor in line["answer"]["txs"]:
        assert hashlib.sha256(bytes.fromhex(cbor)).hexdigest() == txid
    by_id = {t: c for t, c in line["answer"]["txs"]}
    for step in line["script"]["steps"]:
        if "tx" in step:
            tx = _tx(step["tx"])
            assert by_id[tx.simple_gen_tx_id.hex()] == m.encode_mock_tx(tx.simple_gen_tx).hex()


@pytest.mark.parametrize("line", LINES, ids=[x["script"]["name"] for x in LINES])
def test_replay_matches_haskell(line: dict[str, Any]) -> None:
    script, answer = line["script"], line["answer"]
    run = _Run(script)
    assert run.events == []
    for i, (step, expected) in enumerate(zip(script["steps"], answer["steps"], strict=True)):
        n0 = len(run.events)
        got = run.step(step, expected)
        trace = [_ev(e) for e in run.events[n0:]]
        tip = _point(run.ledger_var.value.simple_ledger_state.mock_tip)
        where = f"{script['name']} step {i} {step['op']}"
        assert got == expected["result"], where
        assert trace == expected["trace"], where
        assert tip == expected["ledger_tip"], where
    assert [t.simple_gen_tx_id.hex() for t in run.known] == [t for t, _ in answer["txs"]]
