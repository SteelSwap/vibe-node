"""VNODE-99: which value types does a real block path instantiate most?

The node's block path is mid-rework (M7 contracts), so instead of profiling today's
code this counts, on real blocks from a Haskell node's ImmutableDB, how many values
of each ledger type one block makes the node build, whatever representation is
chosen. It adds the resident populations the node holds between blocks (UTxO,
accounts, pools, DReps, one index entry per block) from the same database's ledger
snapshot.

Run (one command; read-only on the database)::

    uv run --group benchmark python benchmarks/value_types/hot_types.py --db <haskell db dir> [--blocks 5000]

Haskell field numbers: Conway tx body / witness set CDDL,
vendor/cardano-ledger/eras/conway/impl/cddl-files/conway.cddl (transaction_body,
transaction_witness_set, certificate).
"""

from __future__ import annotations

import argparse
import collections
import statistics
import sys
import time

from _common import write_results
from _mempack import read_tx_out
from _preview_db import (
    chunk_numbers,
    db_path,
    iter_chunk_blocks,
    iter_tables,
    latest_snapshot,
)

from vibe.cardano.serialization import legacy_cbor

# conway.cddl certificate tags
CERT_NAMES = {
    0: "stake_registration",
    1: "stake_deregistration",
    2: "stake_delegation",
    3: "pool_registration",
    4: "pool_retirement",
    7: "reg_cert",
    8: "unreg_cert",
    9: "vote_deleg_cert",
    10: "stake_vote_deleg_cert",
    11: "stake_reg_deleg_cert",
    12: "vote_reg_deleg_cert",
    13: "stake_vote_reg_deleg_cert",
    14: "auth_committee_hot_cert",
    15: "resign_committee_cold_cert",
    16: "reg_drep_cert",
    17: "unreg_drep_cert",
    18: "update_drep_cert",
}
ACCOUNT_CERTS = {0, 1, 2, 7, 8, 9, 10, 11, 12, 13}


def _items(x):
    if isinstance(x, legacy_cbor.CBORTag):  # tag 258 set
        x = x.value
    return list(x) if x is not None else []


def _assets(ma) -> int:
    return sum(len(v) for v in ma.values()) if isinstance(ma, dict) else 0


def count_block(raw: bytes, c: collections.Counter) -> int:
    """Add one block's value counts to ``c``; return its era tag."""
    era, blk = legacy_cbor.loads(raw)
    c["Header"] += 1
    if era < 2:  # Byron: not on today's block path
        return era
    bodies, wits = blk[1], blk[2]
    for body in bodies:
        c["TxBody"] += 1
        ins = _items(body.get(0))
        c["TxIn (spent)"] += len(ins)
        c["TxIn (collateral)"] += len(_items(body.get(13)))
        c["TxIn (reference)"] += len(_items(body.get(18)))
        outs = list(body.get(1, []))
        if 16 in body:
            outs.append(body[16])
        c["TxOut"] += len(outs)
        c["Coin"] += 1 + len(outs)  # fee + one per output
        for o in outs:
            if isinstance(o, dict):
                v = o.get(1)
                if 2 in o:
                    c["Datum (in output)"] += 1
                if 3 in o:
                    c["Script (reference)"] += 1
            else:
                v = o[1]
                if len(o) > 2:
                    c["Datum (in output)"] += 1
            if isinstance(v, list):
                c["MultiAsset entry"] += _assets(v[1])
        for cert in _items(body.get(4)):
            name = CERT_NAMES.get(cert[0], f"cert_{cert[0]}")
            c[f"Cert: {name}"] += 1
            c["TxCert"] += 1
            if cert[0] in ACCOUNT_CERTS:
                c["Account write (cert)"] += 1
        wd = body.get(5) or {}
        c["Withdrawal (RewardAccount)"] += len(wd)
        c["Account write (withdrawal)"] += len(wd)
        c["Coin"] += len(wd)
        c["MultiAsset entry (mint)"] += _assets(body.get(9) or {})
        c["KeyHash (required signer)"] += len(_items(body.get(14)))
        c["Vote"] += sum(len(v) for v in (body.get(19) or {}).values())
        c["ProposalProcedure"] += len(_items(body.get(20)))
    for w in wits:
        c["VKeyWitness"] += len(_items(w.get(0)))
        c["Script (witness)"] += sum(len(_items(w.get(k))) for k in (1, 3, 6, 7))
        c["Datum (witness)"] += len(_items(w.get(4)))
        r = w.get(5)
        c["Redeemer"] += len(r) if isinstance(r, (list, dict)) else 0
    return era


def scan_blocks(db, n_blocks: int) -> tuple[collections.Counter, dict]:
    c: collections.Counter = collections.Counter()
    eras: collections.Counter = collections.Counter()
    per_block_ins: list[int] = []
    per_block_outs: list[int] = []
    seen = 0
    t0 = time.perf_counter()
    for chunk in reversed(chunk_numbers(db)):
        for raw in iter_chunk_blocks(db, chunk):
            before_i = c["TxIn (spent)"]
            before_o = c["TxOut"]
            eras[count_block(raw, c)] += 1
            per_block_ins.append(c["TxIn (spent)"] - before_i)
            per_block_outs.append(c["TxOut"] - before_o)
            seen += 1
        if seen >= n_blocks:
            break
    info = {
        "blocks": seen,
        "eras": dict(eras),
        "scan_seconds": round(time.perf_counter() - t0, 1),
        "utxo_deletes_per_block": {
            "mean": round(statistics.fmean(per_block_ins), 2),
            "max": max(per_block_ins),
        },
        "utxo_inserts_per_block": {
            "mean": round(statistics.fmean(per_block_outs), 2),
            "max": max(per_block_outs),
        },
    }
    return c, info


def resident(db) -> dict:
    """Populations held between blocks, from the newest ledger snapshot and the index."""
    snap = latest_snapshot(db)
    n = 0
    sizes: collections.Counter = collections.Counter()
    total = 0
    tags: collections.Counter = collections.Counter()
    for _k, v in iter_tables(snap):
        f = read_tx_out(v)
        n += 1
        total += len(v)
        tags[f.tag] += 1
        sizes[min(len(v) // 32 * 32, 1024)] += 1
    state = legacy_cbor.loads((snap / "state").read_bytes())
    # ExtLedgerState -> HFC telescope current era -> ShelleyLedgerState -> NewEpochState
    nes = state[1][0][-1][1][1][1]
    cert_state = nes[3][1][0]
    vstate, pstate, dstate = cert_state
    accounts = dstate[0][0] if isinstance(dstate[0], list) else dstate[0]
    blocks = sum(
        (db / "immutable" / f"{c:05d}.secondary").stat().st_size // 56 for c in chunk_numbers(db)
    )
    return {
        "snapshot_slot": int(snap.name),
        "utxo_entries": n,
        "txout_mempack_bytes_mean": round(total / n, 1),
        "txout_constructor_tags": {str(k): v for k, v in sorted(tags.items())},
        "accounts": len(accounts),
        "stake_pools": len(pstate[0]),
        "dreps": len(vstate[0]),
        "immutable_blocks": blocks,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db")
    ap.add_argument("--blocks", type=int, default=50000)
    a = ap.parse_args()
    db = db_path(a.db)
    counts, info = scan_blocks(db, a.blocks)
    res = resident(db)
    per_block = {k: round(v / info["blocks"], 3) for k, v in counts.most_common()}
    payload = {
        "source": "a preview Haskell node db (read-only); newest blocks first",
        "block_scan": info,
        "per_block": per_block,
        "totals": dict(counts.most_common()),
        "resident": res,
    }
    path = write_results("hot_types", payload)
    print(f"{info['blocks']} blocks scanned in {info['scan_seconds']} s -> {path}")
    for k, v in list(per_block.items())[:25]:
        print(f"  {k:32s} {v:10.3f} / block")
    print("resident:", res)


if __name__ == "__main__":
    sys.exit(main())
