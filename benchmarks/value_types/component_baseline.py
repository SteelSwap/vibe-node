"""VNODE-15: first per-component memory baseline, on local data, with today's code.

Builds the components the legacy (pre-rework) node keeps in RAM, from a Haskell
node's database already on this machine, and attributes the process memory to them
with ``vibe.tools.memprof``:

* ImmutableDB index: ``storage.immutable.ImmutableDB._hash_index`` (one
  ``_SecondaryEntry`` per block, the dict decision A4 replaces with mmap'd index files);
* VolatileDB: ``storage.volatile_db`` (A5, Haskell's ``blocks-N.dat`` files) holding
  the newest k = 2160 blocks on disk, with only its index maps in RAM;
* LedgerDB: ``storage.ledger.LedgerDB`` Arrow table plus its TxIn -> row dict, loaded
  with the snapshot's whole UTxO (what A1 replaces);
* Ledger state: ``ledger.shelley_delegation.DelegationState`` rewards, delegations and
  pools from the snapshot (what A3 moves to disk).

It runs twice in fresh interpreters: once untraced (owner sizes and RSS steps; RSS is
then not inflated by tracemalloc) and once traced (allocation sites). The comparison
with the Haskell node's RSS on the same sync run is for the preview soak, not this
local run.

Run::

    uv run --group benchmark python benchmarks/value_types/component_baseline.py --db <haskell db dir>
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from _common import emit, run_child, write_results
from _preview_db import chunk_numbers, db_path, iter_chunk_blocks, iter_tables, latest_snapshot

K = 2160


def build(db: Path, trace: bool) -> dict:
    from _mempack import read_tx_in, read_tx_out

    from vibe.cardano.ledger.shelley_delegation import DelegationState
    from vibe.cardano.serialization import legacy_cbor
    from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
    from vibe.cardano.storage.immutable import ImmutableDB, _SecondaryEntry
    from vibe.cardano.storage.ledger import LedgerDB
    from vibe.cardano.testing.chain_blocks import open_volatile_db
    from vibe.tools.memprof import ComponentProfiler

    tmp = tempfile.TemporaryDirectory(prefix="vibe-membase-")
    prof = ComponentProfiler(trace=trace)
    prof.start()
    chunks = chunk_numbers(db)

    with prof.step("ImmutableDB index"):
        imm = ImmutableDB(Path(tmp.name) / "imm")
        idx = imm._hash_index
        for c in chunks:
            sec = (db / "immutable" / f"{c:05d}.secondary").read_bytes()
            size = (db / "immutable" / f"{c:05d}.chunk").stat().st_size
            offs = [int.from_bytes(sec[j : j + 8], "big") for j in range(0, len(sec), 56)] + [size]
            for n, j in enumerate(range(0, len(sec), 56)):
                h = sec[j + 16 : j + 48]
                slot = int.from_bytes(sec[j + 48 : j + 56], "big")
                idx[h] = _SecondaryEntry(h, c, offs[n], offs[n + 1] - offs[n], slot)
    prof.register("ImmutableDB index", imm)

    with prof.step("VolatileDB"):
        # The node's VolatileDB keeps blocks in blocks-N.dat files and only
        # its index maps in memory (VolatileDB/Impl/State.hs), so it is opened
        # on a real directory.
        vol = open_volatile_db(Path(tmp.name) / "vol")
        newest: list[tuple[bytes, bytes]] = []
        for c in reversed(chunks):
            sec = (db / "immutable" / f"{c:05d}.secondary").read_bytes()
            hashes = [sec[j + 16 : j + 48] for j in range(0, len(sec), 56)]
            newest[:0] = list(zip(hashes, iter_chunk_blocks(db, c), strict=True))
            if len(newest) >= K:
                break
        volatile_blocks = 0
        for _h, raw in newest[-K:]:
            vol.put_block(decode_cardano_disk_block(raw))
            volatile_blocks += 1
        del newest
    prof.register("VolatileDB", vol)

    snap = latest_snapshot(db)
    with prof.step("LedgerDB (UTxO tables)"):
        ldb = LedgerDB(k=K, snapshot_dir=Path(tmp.name) / "ldb")
        batch = []
        for k, v in iter_tables(snap):
            tx_id, ix = read_tx_in(k)
            f = read_tx_out(v)
            batch.append(
                (
                    bytes(k),
                    {
                        "tx_hash": tx_id,
                        "tx_index": ix,
                        "address": f.address.hex(),
                        "value": f.coin,
                        "datum_hash": f.datum if f.tag in (1, 3) else b"",
                    },
                )
            )
        ldb.bulk_load_from_replay(batch)
        del batch
    prof.register("LedgerDB (UTxO tables)", ldb)

    with prof.step("Ledger state (accounts, pools, DReps)"):
        state = legacy_cbor.loads((snap / "state").read_bytes())
        _vstate, pstate, dstate = state[1][0][-1][1][1][1][3][1][0]
        deleg = DelegationState()
        for (_tag, h), v in dstate[0][0].items():
            deleg.rewards[h] = v[0][0][0] if v[0] else 0
            if v[2]:
                deleg.delegations[h] = v[2][0]
        for pid, params in pstate[0].items():
            deleg.pools[pid] = params
        del state
    prof.register("Ledger state (accounts, pools, DReps)", deleg)

    rep = prof.report()
    rep["counts"] = {
        "immutable_blocks": len(imm._hash_index),
        "volatile_blocks": volatile_blocks,
        "utxo_entries": len(ldb),
        "accounts": len(deleg.rewards),
        "pools": len(deleg.pools),
    }
    rep["trace"] = trace
    return rep


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db")
    ap.add_argument("--child", choices=("traced", "untraced"))
    a = ap.parse_args()
    db = db_path(a.db)
    if a.child:
        emit(build(db, a.child == "traced"))
        return
    runs = {}
    for mode in ("untraced", "traced"):
        runs[mode] = run_child(Path(__file__), [mode, "--db", str(db)], timeout=7200)
        print(mode, json.dumps(runs[mode], indent=1)[:4000], flush=True)
    path = write_results(
        "component_baseline",
        {
            "source": "legacy (pre-rework) components built from a preview Haskell node db",
            "note": "local baseline; Haskell RSS comparison is for the preview soak",
            **runs,
        },
    )
    print(path)


if __name__ == "__main__":
    sys.exit(main())
