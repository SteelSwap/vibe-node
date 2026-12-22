"""Memory of k = 2160 retained ledger states: persistent HAMT versus copied dicts.

LedgerDB keeps the last k = 2160 ledger states so it can roll back (Haskell:
``Ouroboros.Consensus.Storage.LedgerDB`` keeps k states in memory, sharing all
unchanged structure because Haskell maps are persistent). This benchmark builds a
preprod-scale UTxO (``TxIn`` to MemPack ``CompactTxOut``), then applies k blocks of
spends and creations while keeping every version, once with ``immutables.Map`` and
once by copying a ``dict`` per block (measured for a few blocks and extrapolated:
2160 full copies do not fit in memory).

Run directly for the numbers quoted in docs/development/subsystems/ledger.md::

    .venv/bin/python tests/benchmark/test_bench_ledger_state_maps.py

The pytest entry point runs a reduced size so the benchmark suite stays quick.
"""

from __future__ import annotations

import gc
import random
import sys
import time
import tracemalloc

import immutables

from vibe.cardano.ledger.core.tx_in import TxIn
from vibe.cardano.ledger.core.tx_out import CompactTxOut, mk_tx_out

K = 2160


def _tx_out(rng: random.Random) -> CompactTxOut:
    addr = bytes([0x00]) + rng.randbytes(56)  # base address: key payment, key stake
    return mk_tx_out(addr, rng.randrange(1_000_000, 10**10))


def _build(n: int, rng: random.Random) -> list[tuple[TxIn, CompactTxOut]]:
    return [(TxIn(rng.randbytes(32), rng.randrange(4)), _tx_out(rng)) for _ in range(n)]  # type: ignore[arg-type]


def run(n_utxo: int, k: int, per_block: int, dict_blocks: int) -> dict[str, float]:
    rng = random.Random(2160)
    entries = _build(n_utxo, rng)
    keys = [e[0] for e in entries]
    gc.collect()
    tracemalloc.start()
    base = immutables.Map(entries)
    del entries
    base_bytes = tracemalloc.get_traced_memory()[0]

    t0 = time.perf_counter()
    versions = [base]
    live = keys[:]
    for _ in range(k):
        with versions[-1].mutate() as m:
            for _ in range(per_block):
                victim = live.pop(rng.randrange(len(live)))
                del m[victim]
                txin = TxIn(rng.randbytes(32), 0)  # type: ignore[arg-type]
                m[txin] = _tx_out(rng)
                live.append(txin)
            versions.append(m.finish())
    hamt_seconds = time.perf_counter() - t0
    hamt_bytes = tracemalloc.get_traced_memory()[0] - base_bytes
    del versions
    gc.collect()

    snap = tracemalloc.get_traced_memory()[0]
    plain = dict(base)
    plain_base = tracemalloc.get_traced_memory()[0] - snap
    t0 = time.perf_counter()
    copies = [plain]
    for _ in range(dict_blocks):
        c = dict(copies[-1])
        for _ in range(per_block):
            victim = live.pop(rng.randrange(len(live)))
            c.pop(victim, None)
            txin = TxIn(rng.randbytes(32), 0)  # type: ignore[arg-type]
            c[txin] = _tx_out(rng)
            live.append(txin)
        copies.append(c)
    dict_seconds = (time.perf_counter() - t0) / dict_blocks
    dict_bytes = (tracemalloc.get_traced_memory()[0] - snap - plain_base) / dict_blocks
    tracemalloc.stop()
    return {
        "n_utxo": n_utxo,
        "k": k,
        "per_block": per_block,
        "base_mib": base_bytes / 2**20,
        "hamt_k_versions_mib": hamt_bytes / 2**20,
        "hamt_ms_per_block": 1000 * hamt_seconds / k,
        "dict_copy_mib_per_block": dict_bytes / 2**20,
        "dict_k_versions_mib_extrapolated": dict_bytes * k / 2**20,
        "dict_ms_per_block": 1000 * dict_seconds,
    }


def test_hamt_versions_share_structure() -> None:
    r = run(n_utxo=50_000, k=200, per_block=20, dict_blocks=3)
    # k HAMT versions must cost far less than k dict copies.
    assert r["hamt_k_versions_mib"] * 10 < r["dict_copy_mib_per_block"] * r["k"]


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 1_000_000
    for key, value in run(n_utxo=n, k=K, per_block=40, dict_blocks=3).items():
        print(f"{key:34} {value:12.2f}" if isinstance(value, float) else f"{key:34} {value:12}")
