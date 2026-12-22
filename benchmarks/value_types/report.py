"""Render the results/*.json of the A8 benchmarks as the markdown tables of the report.

    python benchmarks/value_types/report.py > /tmp/tables.md

The tables in docs/development/benchmarks/value-types.md are this script's output.
"""

from __future__ import annotations

import json
from pathlib import Path

RES = Path(__file__).resolve().parent / "results"


def _load(name: str) -> dict | None:
    p = RES / f"{name}.json"
    return json.loads(p.read_text()) if p.exists() else None


def _table(head: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    out += ["| " + " | ".join("" if c is None else str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def hot_types() -> str:
    d = _load("hot_types")
    if not d:
        return ""
    s = d["block_scan"]
    r = d["resident"]
    per = [[k, v] for k, v in d["per_block"].items() if v >= 0.01 or k.startswith("Account")]
    res = [
        ["UTxO entries (TxIn + TxOut)", f"{r['utxo_entries']:,}"],
        ["mean MemPack TxOut size", f"{r['txout_mempack_bytes_mean']} B"],
        ["accounts", f"{r['accounts']:,}"],
        ["stake pools", f"{r['stake_pools']:,}"],
        ["DReps", f"{r['dreps']:,}"],
        ["ImmutableDB blocks (one index entry each)", f"{r['immutable_blocks']:,}"],
    ]
    return (
        f"Scanned {s['blocks']:,} newest blocks (eras {s['eras']}); UTxO deletes per block "
        f"mean {s['utxo_deletes_per_block']['mean']} (max {s['utxo_deletes_per_block']['max']}), "
        f"inserts mean {s['utxo_inserts_per_block']['mean']} (max {s['utxo_inserts_per_block']['max']}).\n\n"
        + _table(["value built per block", "count / block"], per)
        + "\n\n"
        + _table(
            ["resident between blocks (snapshot slot " + str(r["snapshot_slot"]) + ")", "count"],
            res,
        )
    )


def value_types() -> str:
    d = _load("value_types")
    if not d:
        return ""
    out = []
    by: dict[str, list] = {}
    for r in d["rows"]:
        by.setdefault(r["type"], []).append(r)
    for kind, rows in by.items():
        body = []
        for r in rows:
            if "skipped" in r or "error" in r:
                body.append([r["candidate"], r.get("skipped") or r.get("error")] + [""] * 11)
                continue
            rt = r.get("cbor_roundtrip_ns") or ""
            sp = r.get("spread", {})

            def rng(k: str, r=r, sp=sp) -> str:
                lo, hi = sp.get(k, (None, None))
                return f"{r[k]} ({lo}-{hi})" if lo is not None and lo != hi else str(r.get(k, ""))

            body.append(
                [
                    r["candidate"],
                    r["traced_bytes_per_instance"],
                    rng("footprint_bytes_per_instance"),
                    rng("rss_bytes_per_instance"),
                    max(0.0, r.get("gc_tracked_per_instance", 0)),
                    r.get("gc_full_collect_ms", ""),
                    r["construct_from_fields_ns"],
                    r["construct_from_wire_ns"],
                    f"{r['field_access_ns']} (`{r['hot_field']}`)",
                    r.get("dict_insert_ns", ""),
                    r.get("dict_lookup_ns", ""),
                    r.get("layout_roundtrip_ns", ""),
                    rt,
                ]
            )
        out.append(
            f"#### `{kind}` ({rows[0].get('n', d['n']):,} instances, "
            f"median of {d.get('runs', 1)} fresh interpreters)\n\n"
            + _table(
                [
                    "candidate",
                    "B requested (tracemalloc)",
                    "B footprint (16-B blocks; min-max)",
                    "B RSS (min-max)",
                    "GC-tracked objects / instance",
                    "full gc.collect() with N alive (ms)",
                    "construct from fields (ns)",
                    "construct from wire (ns)",
                    "field read (ns)",
                    "dict insert (ns)",
                    "dict lookup (ns)",
                    "layout round trip (ns)",
                    "CBOR round trip (ns)",
                ],
                body,
            )
        )
    return "\n\n".join(out)


def disk_maps() -> str:
    d = _load("disk_maps")
    if not d:
        return ""
    keys = [
        ("rss_idle_mb", "RSS idle (MB)"),
        ("rss_after_reads_mb", "RSS after reads (MB)"),
        ("peak_rss_during_scan_mb", "peak RSS in scan (MB)"),
        ("rss_end_mb", "RSS at end (MB)"),
        ("point_read_us", "point read (µs)"),
        ("account_write_us", "account write (µs)"),
        ("stake_write_us", "stake write (µs)"),
        ("stake_write_batched_us", "stake write, one batch + commit per block (µs)"),
        ("stake_write_flushed_us", "stake write, commit per 100 blocks (µs)"),
        ("stake_distribution_s", "stake distribution (s)"),
        ("delegators_of_largest_pool_ms", "one large pool's delegators (ms)"),
        ("all_delegator_sets_s", "all delegator sets, key order (s)"),
        ("compaction_s", "compaction (s)"),
        ("build_s", "bulk build (s)"),
        ("disk_mb", "on disk (MB)"),
        ("matches_dict_baseline", "same distribution as dict"),
    ]
    rows = [r for r in d["rows"] if "skipped" not in r]
    body = [[label] + [r.get(k, "") for r in rows] for k, label in keys]
    ds = d["dataset"]
    dl = d.get("diff_layer") or []
    dl_txt = (
        "\n\nIn-RAM diffs of the last k = 2160 blocks in front of the store: "
        + "; ".join(
            f"{x['writes_per_block']} writes / block = {x['entries']:,} entries, "
            f"{x['footprint_mb']} MB ({x['bytes_per_entry']} B / entry)"
            for x in dl
            if isinstance(x, dict) and "entries" in x
        )
        + "."
        if dl
        else ""
    )
    return (
        f"Dataset: {ds['accounts']:,} accounts, {ds['instant_stake_entries']:,} instant-stake entries, "
        f"{ds['pools']:,} pools, {ds['dreps']:,} DReps (shapes from {ds['shape_source_accounts']:,} real "
        f"accounts and {ds['shape_source_stake_credentials']:,} real stake credentials).\n\n"
        + _table(["metric"] + [r["store"] for r in rows], body)
        + dl_txt
    )


def small_maps() -> str:
    d = _load("small_maps")
    if not d:
        return ""
    body = [
        [
            r["map"],
            r["churn_per_block"],
            r["approach"],
            r["distinct_objects"],
            r["traced_mb_for_k_states"],
            r["rss_delta_mb"],
            r["apply_us_per_block_tracemalloc_on"],
            r["lookup_latest_ns"],
        ]
        for r in d["rows"]
        if "skipped" not in r and r["map"] != "pool_delegators"
    ]
    deleg = [
        [
            r["churn_per_block"],
            r["approach"],
            r["distinct_objects"],
            r["traced_mb_one_version"],
            r["traced_mb_for_k_states"],
            r["apply_us_per_block_tracemalloc_on"],
        ]
        for r in d["rows"]
        if r.get("map") == "pool_delegators" and "skipped" not in r
    ]
    first = next((r for r in d["rows"] if r.get("map") == "pool_delegators"), None)
    deleg_txt = (
        f"\n\nPool map with `spsDelegators` ({first['entries']:,} pools, "
        f"{first['delegators']:,} delegators; largest pool {first['max_pool']:,}, "
        f"size-weighted mean {first['size_weighted_mean']:,}):\n\n"
        + _table(
            [
                "delegation changes / block",
                "approach",
                "distinct maps in k states",
                "MB one version (sets only)",
                "MB more for k states",
                "apply (µs / block)",
            ],
            deleg,
        )
        if first
        else ""
    )
    main = _table(
        [
            "map",
            "updates / block",
            "approach",
            "distinct maps in k states",
            "MB for k states (tracemalloc)",
            "RSS delta (MB)",
            "apply (µs / block)",
            "lookup (ns)",
        ],
        body,
    )
    return main + deleg_txt


def component_baseline() -> str:
    d = _load("component_baseline")
    if not d:
        return ""
    u = d.get("untraced", {})
    t = d.get("traced", {})
    mb = 2**20
    counts = u.get("counts", {})
    per = {
        "ImmutableDB index": counts.get("immutable_blocks"),
        "VolatileDB": counts.get("volatile_blocks"),
        "LedgerDB (UTxO tables)": counts.get("utxo_entries"),
        "Ledger state (accounts, pools, DReps)": counts.get("accounts"),
    }
    native = u.get("native", {}).get("pyarrow memory pool", 0)
    body = []
    for c, o in u.get("by_owner", {}).items():
        owned = o["bytes"] + (native if c.startswith("LedgerDB") else 0)
        step = u["steps"][c]["rss_delta_bytes"]
        n = per.get(c) or 0
        body.append(
            [
                c,
                f"{n:,}",
                round(o["bytes"] / mb, 1),
                round(native / mb, 1) if c.startswith("LedgerDB") else "",
                round(owned / n) if n else "",
                round(step / mb, 1),
                round(owned / step, 2) if step > 0 else "n/a",
                round(t["steps"][c]["traced_delta_bytes"] / mb, 1) if t else "",
            ]
        )
    head = [
        "component",
        "entries",
        "owned, Python (MB)",
        "owned, Arrow pool (MB)",
        "B / entry",
        "RSS step (MB)",
        "owned / RSS step",
        "traced during step (MB)",
    ]
    summary = (
        f"\n\nWhole process: RSS grew {round(u['rss_growth_bytes'] / mb)} MB; owned + native "
        f"{round(u['owned_plus_native_bytes'] / mb)} MB (ratio {u['attribution_vs_rss_growth']})."
    )
    return _table(head, body) + summary


if __name__ == "__main__":
    for title, fn in (
        ("Hot types", hot_types),
        ("Value types", value_types),
        ("Disk maps", disk_maps),
        ("Small maps", small_maps),
        ("Component baseline", component_baseline),
    ):
        print(f"<!-- {title} -->\n{fn()}\n")
