"""VNODE-18 store at mainnet scale: memory, epoch-boundary scan, per-block cost, disk size.

A synthetic Conway state shaped like mainnet's (as ``test_bench_ledger_state_rss.py``):
1.3 million registered credentials (one in ten a script), 3,000 pools, 1,000 DReps;
95 % of accounts delegate to a pool, 60 % to a DRep; 12 of 13 hold instant stake. Its
four large components (``ConwayAccounts``, ``ConwayInstantStake``, ``VState`` with the
DRep delegator sets, ``PState`` with the pool delegator sets) are encoded once with the
node's encoders, then each phase runs in a fresh interpreter:

* ``load``: decode the components, in memory (``dict``/``frozenset``) or streamed into
  the store; peak and final footprint growth, wall time, disk size;
* ``scan``: open what ``load`` left (store) or decode it again (memory), then
  ``resolve_instant_stake`` (the epoch-boundary active stake); idle footprint, peak
  footprint during the scan, wall time;
* ``blocks``: 3,160 blocks of changes on the store (10 account and 100 instant-stake
  writes each, one version per block), flushing the version k = 2160 blocks back every
  100 blocks, as LedgerDB V1 did; time per block, time per flush, footprint with k
  versions of diffs resident.

Footprint: macOS ``phys_footprint`` (counts compressed pages), Linux ``VmRSS``, sampled
every 5 ms for the peak. Run directly for the numbers in the PR and in
docs/development/subsystems/ledger.md::

    .venv/bin/python tests/benchmark/test_bench_state_store.py [N_ACCOUNTS]

The pytest entry point runs a reduced size.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import gc
import json
import os
import random
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

N_POOLS, N_DREPS = 3000, 1000
REPO = Path(__file__).resolve().parents[2]
V2_STATE = REPO / "tests/conformance/vectors/ledger/devnet-conway/snapshot/1349_db-analyser/state"


def footprint() -> int:
    if sys.platform == "darwin":
        libc = ctypes.CDLL(ctypes.util.find_library("c"))
        buf = ctypes.create_string_buffer(512)
        if libc.proc_pid_rusage(os.getpid(), 2, buf) != 0:
            raise OSError("proc_pid_rusage failed")
        return struct.unpack_from("<8Q", buf.raw, 16)[7]
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    raise OSError("no VmRSS")


class Peak:
    """Samples the footprint in a thread; ``peak`` is the highest value seen."""

    def __init__(self) -> None:
        self.peak = footprint()
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(0.005):
            self.peak = max(self.peak, footprint())

    def __enter__(self) -> Peak:
        self._t.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._t.join()
        self.peak = max(self.peak, footprint())


def _mib(b: float) -> float:
    return round(b / 2**20, 1)


def _devnet_templates():  # type: ignore[no-untyped-def]
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec

    state = V2_STATE.read_bytes()
    d = VersionedDecoder(state, 2)
    d.decode_list_len()
    d.decode_word()
    off = d.offset()
    # locate the NewEpochState inside the ExtLedgerState as the golden tests do
    sys.path.insert(0, str(REPO / "packages/vibe-cardano/tests/ledger"))
    from test_ledger_state_golden import _nes_in_ext  # type: ignore[import-not-found]

    s, e = _nes_in_ext(state[off:])
    nes = nes_codec.decode_new_epoch_state(state[off + s : off + e], nes_codec.CONWAY)
    cs = nes.nes_es.es_l_state.ls_cert_state
    return cs.pstate, cs.vstate


def generate(path: Path, n_accounts: int) -> dict[str, int]:
    """Encode the four components to ``path`` (CBOR list of 4, version 9)."""
    import dataclasses

    from vibe.cardano.ledger.core._encoder import Enc
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.credential import KeyHashObj, ScriptHashObj
    from vibe.cardano.ledger.core.keys import KeyHash, ScriptHash
    from vibe.cardano.ledger.core.state_codec import enc_pstate
    from vibe.cardano.ledger.eras.conway.state import (
        ConwayAccounts,
        ConwayAccountState,
        ConwayInstantStake,
    )
    from vibe.cardano.ledger.eras.conway.state.account import enc_conway_accounts
    from vibe.cardano.ledger.eras.conway.state.stake import enc_conway_instant_stake
    from vibe.cardano.ledger.eras.conway.state.vstate import DRepState, enc_vstate
    from vibe.cardano.ledger.eras.conway.tx_cert import DRepAlwaysAbstain, DRepKeyHash

    rng = random.Random(1300)
    creds = [
        ScriptHashObj(ScriptHash(rng.randbytes(28)))
        if i % 10 == 0
        else KeyHashObj(KeyHash(rng.randbytes(28)))
        for i in range(n_accounts)
    ]
    pools = [KeyHash(rng.randbytes(28)) for _ in range(N_POOLS)]
    drep_creds = [KeyHashObj(KeyHash(rng.randbytes(28))) for _ in range(N_DREPS)]
    abstain = DRepAlwaysAbstain()
    deposit = CompactCoin(2_000_000)
    accounts = {}
    psets: list[list[object]] = [[] for _ in range(N_POOLS)]
    dsets: list[list[object]] = [[] for _ in range(N_DREPS)]
    for i, c in enumerate(creds):
        p = rng.randrange(N_POOLS) if i % 20 else None
        d = (rng.randrange(N_DREPS) if i % 50 else N_DREPS) if i % 5 < 3 else None
        if p is not None:
            psets[p].append(c)
        if d is not None and d < N_DREPS:
            dsets[d].append(c)
        accounts[c] = ConwayAccountState(
            CompactCoin(rng.randrange(10**9)),
            deposit,
            None if p is None else pools[p],
            None
            if d is None
            else (abstain if d == N_DREPS else DRepKeyHash(drep_creds[d].key_hash)),
        )
    stake = {c: CompactCoin(rng.randrange(1, 10**12)) for i, c in enumerate(creds) if i % 13}
    ps0, vs0 = _devnet_templates()
    tpl = next(iter(ps0.ps_stake_pools.values()))
    pstate = dataclasses.replace(
        ps0,
        ps_stake_pools={
            p: dataclasses.replace(tpl, sps_delegators=frozenset(s))
            for p, s in zip(pools, psets, strict=True)
        },
    )
    vstate = dataclasses.replace(
        vs0,
        vs_dreps={
            c: DRepState(500, None, CompactCoin(500_000_000), frozenset(s))
            for c, s in zip(drep_creds, dsets, strict=True)
        },
    )
    e = Enc(9)
    e.list_len(4)
    enc_conway_accounts(e, ConwayAccounts(accounts))
    enc_conway_instant_stake(e, ConwayInstantStake(stake))
    enc_vstate(e, vstate)
    enc_pstate(e, pstate)
    path.write_bytes(e.result())
    return {
        "accounts": len(accounts),
        "instant_stake": len(stake),
        "pool_delegators": sum(map(len, psets)),
        "drep_delegators": sum(map(len, dsets)),
        "bytes": path.stat().st_size,
    }


def _decode(raw: bytes, store):  # type: ignore[no-untyped-def]
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.ledger.core.state_codec import Interns, dec_pstate
    from vibe.cardano.ledger.eras.conway.state.account import dec_conway_accounts
    from vibe.cardano.ledger.eras.conway.state.stake import dec_conway_instant_stake
    from vibe.cardano.ledger.eras.conway.state.vstate import dec_vstate

    d = VersionedDecoder(raw, 9)
    ix = Interns(store)
    assert d.decode_list_len() == 4
    return (
        dec_conway_accounts(d, ix),
        dec_conway_instant_stake(d, ix),
        dec_vstate(d, ix),
        dec_pstate(d, ix),
    )


def phase_load(work: Path, mode: str) -> dict[str, object]:
    from vibe.cardano.ledger.state_store import StateStore

    raw = (work / "components.cbor").read_bytes()
    gc.collect()
    base = footprint()
    store = None
    if mode == "store":
        db = work / "store"
        if db.exists():
            for f in db.iterdir():
                f.unlink()
        store = StateStore.open(db)
    t0 = time.perf_counter()
    with Peak() as pk:
        if store is not None:
            with store.loading(fresh=True):
                parts = _decode(raw, store)
            store.flush([], label=b"loaded")
        else:
            parts = _decode(raw, None)
    dt = time.perf_counter() - t0
    gc.collect()
    out: dict[str, object] = {
        "phase": f"load_{mode}",
        "seconds": round(dt, 1),
        "peak_mib": _mib(pk.peak - base),
        "after_mib": _mib(footprint() - base),
    }
    if store is not None:
        out["disk_mib"] = _mib(store.disk_bytes())
        store.close()
    del parts
    return out


def phase_scan(work: Path, mode: str) -> dict[str, object]:
    from vibe.cardano.ledger.eras.conway.state import ConwayAccounts, ConwayInstantStake
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS, INSTANT_STAKE

    gc.collect()
    base = footprint()
    if mode == "store":
        store = StateStore.open(work / "store")
        acc = ConwayAccounts(store.anchor_map(ACCOUNTS))
        ist = ConwayInstantStake(store.anchor_map(INSTANT_STAKE))
        n = len(acc.ca_states)
    else:
        raw = (work / "components.cbor").read_bytes()
        acc, ist, _v, _p = _decode(raw, None)
        del raw, _v, _p
        n = len(acc.ca_states)
    gc.collect()
    idle = footprint() - base
    t0 = time.perf_counter()
    with Peak() as pk:
        active = ist.resolve_instant_stake(acc)
    dt = time.perf_counter() - t0
    out = {
        "phase": f"scan_{mode}",
        "accounts": n,
        "active": len(active.un_active_stake),
        "idle_mib": _mib(idle),
        "scan_peak_mib": _mib(pk.peak - base),
        "seconds": round(dt, 2),
    }
    del active
    gc.collect()
    out["after_scan_mib"] = _mib(footprint() - base)
    return out


def phase_blocks(work: Path, n_blocks: int, k: int, flush_every: int) -> dict[str, object]:
    import dataclasses

    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.eras.conway.state import ConwayAccounts, ConwayInstantStake
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS, INSTANT_STAKE, key_cred

    store = StateStore.open(work / "store")
    acc = ConwayAccounts(store.anchor_map(ACCOUNTS))
    ist = ConwayInstantStake(store.anchor_map(INSTANT_STAKE))
    rng = random.Random(7)
    keys = [key_cred(r[0]) for r in store._db.execute(f"SELECT key FROM {ACCOUNTS.name}")]
    gc.collect()
    base = footprint()
    chain = [(acc, ist)]
    t_block = t_flush = 0.0
    flushes = 0
    zero = CompactCoin(0)
    for b in range(n_blocks):
        # one block's inputs, drawn outside the timed region
        withdrawals = [rng.choice(keys) for _ in range(10)]
        stake_delta = {rng.choice(keys): CompactCoin(rng.randrange(1, 10**12)) for _ in range(100)}
        t0 = time.perf_counter()
        a, s = chain[-1]
        ad = {}
        for c in withdrawals:  # reward withdrawals: read the account, zero its balance
            st = a.ca_states.get(c)
            if st is not None:
                ad[c] = dataclasses.replace(st, balance=zero)
        a = a.with_delta(ad)
        m = s.cis_credential_stake.copy()
        m.apply_delta(stake_delta)
        chain.append((a, ConwayInstantStake(m)))
        t_block += time.perf_counter() - t0
        if len(chain) > k + flush_every:
            j = len(chain) - 1 - k
            t0 = time.perf_counter()
            fa, fs = chain[j]
            store.flush([fa.ca_states, fs.cis_credential_stake], label=f"b{b}".encode())
            t_flush += time.perf_counter() - t0
            flushes += 1
            del chain[:j]
    gc.collect()
    grown = footprint() - base
    store.close()
    return {
        "phase": "blocks",
        "blocks": n_blocks,
        "k": k,
        "flushes": flushes,
        "us_per_block_apply": round(t_block / n_blocks * 1e6, 1),
        "ms_per_flush": round(t_flush / max(flushes, 1) * 1e3, 1),
        "us_per_block_amortised_flush": round(t_flush / n_blocks * 1e6, 1),
        "diffs_resident_mib": _mib(grown),
    }


def _child(*args: str) -> dict[str, object]:
    res = subprocess.run(
        [sys.executable, __file__, "--one", *args], check=True, capture_output=True, text=True
    )
    return json.loads(res.stdout.strip().splitlines()[-1])  # type: ignore[no-any-return]


def run(n_accounts: int, work: Path, k: int = 2160, extra: int = 1000) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = [_child("gen", str(work), str(n_accounts))]
    for mode in ("memory", "store"):
        rows.append(_child("load", str(work), mode))
    for mode in ("memory", "store"):
        rows.append(_child("scan", str(work), mode))
    rows.append(_child("blocks", str(work), str(k + extra), str(k)))
    return rows


def test_state_store_bench_small(tmp_path: Path) -> None:
    rows = {r.get("phase", "gen"): r for r in run(20_000, tmp_path, k=50, extra=150)}
    assert rows["scan_store"]["active"] == rows["scan_memory"]["active"]
    assert rows["blocks"]["flushes"] > 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--one":
        phase, work = sys.argv[2], Path(sys.argv[3])
        if phase == "gen":
            work.mkdir(parents=True, exist_ok=True)
            print(json.dumps(generate(work / "components.cbor", int(sys.argv[4]))))
        elif phase == "load":
            print(json.dumps(phase_load(work, sys.argv[4])))
        elif phase == "scan":
            print(json.dumps(phase_scan(work, sys.argv[4])))
        elif phase == "blocks":
            print(json.dumps(phase_blocks(work, int(sys.argv[4]), int(sys.argv[5]), 100)))
    else:
        n = int(sys.argv[1]) if len(sys.argv) > 1 else 1_300_000
        with tempfile.TemporaryDirectory() as td:
            for row in run(n, Path(td)):
                print(json.dumps(row))
