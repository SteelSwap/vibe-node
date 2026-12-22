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


# -- A1 UTxO store and account-map scaling (Linux container runs) ---------------------

BASE = "samples.op inputs loaded"


def _st(g: dict, key: str) -> dict | None:
    """``{"median", "min", "max"}`` of one aggregated metric (stored as a 3-list)."""
    x = g["stats"].get(key)
    return None if x is None else dict(zip(("median", "min", "max"), x, strict=True))


def _med(g: dict, key: str) -> float | None:
    x = _st(g, key)
    return None if x is None else x["median"]


def _fmt(v: float | None, nd: int = 0) -> str:
    if v is None:
        return ""
    return f"{v:,.{nd}f}"


def _mr(g: dict, key: str, nd: int = 0, base: str | None = None) -> str:
    """Median (min-max) of ``key``, minus the median of ``base`` if given."""
    x = _st(g, key)
    if x is None:
        return ""
    b = _med(g, base) if base else 0.0
    b = b or 0.0
    med, lo, hi = x["median"] - b, x["min"] - b, x["max"] - b
    if _fmt(lo, nd) == _fmt(hi, nd):
        return _fmt(med, nd)
    return f"{_fmt(med, nd)} ({_fmt(lo, nd)}-{_fmt(hi, nd)})"


def _af(g: dict, at: str) -> str:
    """Process RssAnon / RssFile growth (MB) over the pre-open baseline."""
    k = f"samples.{at}.proc"
    if _st(g, f"{k}.RssAnon") is None:
        return ""
    return (
        f"{_mr(g, k + '.RssAnon', 0, BASE + '.proc.RssAnon')} / "
        f"{_mr(g, k + '.RssFile', 0, BASE + '.proc.RssFile')}"
    )


UTXO_ORDER = (
    "arrow_mmap",
    "arrow_mmap_dontneed",
    "arrow_mmap_pageout",
    "arrow_mmap_sparse",
    "arrow_pieces_lru",
    "sqlite",
    "sqlite_cache64",
)
ADVISED = ("arrow_mmap_dontneed", "arrow_mmap_pageout", "arrow_mmap_sparse")


def utxo_scaling() -> str:
    """One row per candidate: how memory, disk and lookups move from 1x to 2x to 4x."""
    d = _load("utxo_store")
    if not d:
        return ""
    real = [g for g in d["groups"] if g.get("rate_mult", 1) == 1]
    by = {(g["candidate"], g["scale"], g["case"]): g for g in real}
    scales = sorted({g["scale"] for g in real})
    disk_key = {"arrow_pieces_lru": "arrow_pieces_lru"}

    def per_scale(c: str, case: str, key: str, base: str | None = None, nd: int = 0) -> str:
        vals = []
        for sc in scales:
            g = by.get((c, sc, case))
            m = None if g is None else _med(g, key)
            if m is not None and base:
                m -= _med(g, base) or 0.0
            vals.append(_fmt(m, nd))
        return " / ".join(vals)

    rows = []
    for c in UTXO_ORDER:
        if not any(k[0] == c for k in by):
            continue
        dk = disk_key.get(c, "sqlite" if c.startswith("sqlite") else "arrow_mmap")
        disk = " / ".join(_fmt(d["builds"][str(sc)]["disk_mb"][dk]) for sc in scales)
        rows.append(
            [
                c,
                per_scale(
                    c,
                    "warm",
                    "samples.after 3160 blocks (10 flushes).proc.RssAnon",
                    BASE + ".proc.RssAnon",
                ),
                per_scale(
                    c, "warm", "samples.after compaction.proc.RssAnon", BASE + ".proc.RssAnon"
                ),
                per_scale(
                    c, "cold", "samples.after 100k lookups.proc.RssFile", BASE + ".proc.RssFile"
                ),
                per_scale(
                    c,
                    "cold",
                    "samples.after 3160 blocks (10 flushes).proc.RssFile",
                    BASE + ".proc.RssFile",
                ),
                per_scale(c, "cold", "pressure.rescanned.cgroup.docker_stats"),
                disk,
                per_scale(c, "warm", "lookups.p50_us", nd=1),
                per_scale(c, "cold", "lookups.p50_us", nd=1),
            ]
        )
    sc_lbl = " / ".join(f"{s}x" for s in scales)
    return _table(
        [
            "candidate",
            f"anon, steady state ({sc_lbl})",
            "anon after a compaction",
            "RssFile after 100k cold lookups",
            "RssFile after 3160 blocks (cold)",
            "docker stats, store fully read (cold)",
            "on disk (MB)",
            "lookup p50 warm (µs)",
            "lookup p50 cold (µs)",
        ],
        rows,
    )


def utxo_stress() -> str:
    """Rows run at a multiple of the real per-block rates (synthetic stress)."""
    d = _load("utxo_store")
    if not d:
        return ""
    gs = [g for g in d["groups"] if g.get("rate_mult", 1) != 1]
    order = {c: i for i, c in enumerate(UTXO_ORDER)}
    gs.sort(key=lambda g: (g["rate_mult"], g["scale"], order.get(g["candidate"], 9), g["case"]))
    rows = []
    for g in gs:
        rows.append(
            [
                f"{g['candidate']} ({g['case']})",
                f"{g['scale']}x, rates x{g['rate_mult']}",
                _mr(g, "apply.deletes_per_block_mean", 1),
                _mr(g, "apply.k_window_entries"),
                _mr(g, "apply.k_window_rss_anon_mb"),
                _mr(g, "apply.rss_file_before_flush_max_mb", 0, BASE + ".proc.RssFile"),
                _af(g, "after 3160 blocks (10 flushes)"),
                _mr(g, "apply.apply_us_per_block_p50", 0),
                _mr(g, "apply.flush_rows_mean"),
                _mr(g, "apply.flush_ms_p50", 1),
            ]
        )
    return _table(
        [
            "candidate (case)",
            "scale, rates",
            "deletes per block",
            "k-window entries",
            "k window, RssAnon (MB)",
            "RssFile before a flush, max (MB)",
            "after 3160 blocks: anon / file (MB)",
            "apply p50 (µs / block)",
            "rows per flush",
            "flush p50 (ms)",
        ],
        rows,
    )


def utxo_store() -> str:
    d = _load("utxo_store")
    if not d:
        return ""
    out = []
    r = d["block_rates"]
    out.append(
        f"Per-block rates from the newest {r['blocks']:,} preview blocks: "
        f"{r['deletes_mean']} UTxO deletes and {r['inserts_mean']} inserts per block "
        f"(max {r['deletes_max']} and {r['inserts_max']})."
    )
    bh = [
        "scale",
        "entries",
        "TxOut bytes mean / p50 / p99",
        "multi-asset / datum / script share",
        "Arrow file (MB)",
        "Arrow, 256-row batches (MB)",
        "sqlite (MB)",
        "uint64 index in RAM (MB)",
    ]
    brow = []
    for sc, b in sorted(d["builds"].items(), key=lambda kv: int(kv[0])):
        dm = b["disk_mb"]
        brow.append(
            [
                f"{sc}x",
                f"{b['entries']:,}",
                f"{b['value_bytes_mean']} / {b['value_bytes_p50']} / {b['value_bytes_p99']}",
                f"{b['multi_asset_share']} / {b['datum_share']} / {b['script_share']}",
                _fmt(dm["arrow_mmap"]),
                _fmt(dm["arrow_pieces_lru"]),
                _fmt(dm["sqlite"]),
                _fmt(dm["prefix_index_ram"], 1),
            ]
        )
    out.append("#### Data and on-disk size\n\n" + _table(bh, brow))
    groups = [g for g in d["groups"] if g.get("rate_mult", 1) == 1]
    scales = sorted({g["scale"] for g in groups})
    order = {c: i for i, c in enumerate(UTXO_ORDER)}
    for sc in scales:
        gs = sorted(
            (g for g in groups if g["scale"] == sc),
            key=lambda g: (order.get(g["candidate"], 9), g["case"]),
        )
        mem = []
        for g in gs:
            adv = _af(g, "after scan + madvise") if g["candidate"] in ADVISED else ""
            mem.append(
                [
                    f"{g['candidate']} ({g['case']})",
                    _af(g, "idle after open"),
                    _af(g, "after 100k lookups"),
                    _af(g, "after full scan"),
                    adv,
                    _af(g, "after 3160 blocks (10 flushes)"),
                    _af(g, "after compaction"),
                    _mr(g, "samples.after full scan.page_cache_mb"),
                    _mr(g, "samples.after scan + madvise.page_cache_mb"),
                    _mr(g, "samples.after full scan.cgroup.docker_stats"),
                    _mr(g, "pressure.rescanned.proc.RssFile", 0, BASE + ".proc.RssFile"),
                    _mr(g, "pressure.under.proc.RssFile", 0, BASE + ".proc.RssFile"),
                    _mr(g, "pressure.rescanned.page_cache_mb"),
                    _mr(g, "pressure.under.page_cache_mb"),
                    _mr(g, "pressure.events.max"),
                    _mr(g, "pressure.events.oom_kill"),
                    _mr(g, "pressure.valid"),
                ]
            )
        out.append(
            f"#### {sc}x: memory (MB; process RssAnon / RssFile growth over the pre-open "
            f"baseline; median (min-max) of {gs[0]['runs']} runs)\n\n"
            + _table(
                [
                    "candidate (case)",
                    "idle after open",
                    "after 100k lookups",
                    "after full scan",
                    "after scan + madvise",
                    "after 3160 blocks (10 flushes)",
                    "after compaction",
                    "store file in page cache after scan",
                    "... after madvise",
                    "docker stats after scan (container)",
                    "RssFile re-scanned, before pressure",
                    "RssFile under pressure",
                    "store file in page cache before pressure",
                    "... under pressure",
                    "cgroup limit hits (memory.events max)",
                    "OOM kills",
                    "pressure held (1 = hog resident throughout)",
                ],
                mem,
            )
        )
        tim = []
        for g in gs:
            tim.append(
                [
                    f"{g['candidate']} ({g['case']})",
                    _mr(g, "open_s", 2),
                    _mr(g, "lookups.p50_us", 1),
                    _mr(g, "lookups.p99_us", 0),
                    _mr(g, "scan_s", 1),
                    _mr(g, "apply.apply_us_per_block_p50", 1),
                    _mr(g, "apply.flush_ms_p50", 1),
                    _mr(g, "compact_s", 1),
                    _mr(g, "compact_peak.RssAnon", 0, BASE + ".proc.RssAnon"),
                    _mr(g, "disk_mb_after"),
                    _mr(g, "durability.durable_flush_ms_p50", 1),
                    _mr(g, "durability.snapshot_s", 1),
                    _mr(g, "durability.snapshot_new_disk_mb"),
                    _mr(g, "pressure.lookups.p50_us", 1),
                    _mr(g, "pressure.lookups.p99_us", 0),
                    _mr(g, "samples.after full scan.loadavg_1m", 0),
                    _mr(g, "swap_pages_delta.pswpout"),
                ]
            )
        out.append(
            f"#### {sc}x: timings (rankings, not absolute numbers)\n\n"
            + _table(
                [
                    "candidate (case)",
                    "open (s)",
                    "lookup p50 (µs)",
                    "lookup p99 (µs)",
                    "full scan (s)",
                    "apply p50 (µs / block)",
                    "flush p50 (ms / 100 blocks)",
                    "compaction (s)",
                    "compaction peak RssAnon (MB)",
                    "on disk after (MB)",
                    "durable flush p50 (ms / 500 rows)",
                    "tables snapshot (s)",
                    "snapshot: new bytes on disk (MB)",
                    "lookup p50 under pressure (µs)",
                    "lookup p99 under pressure (µs)",
                    "load (1 min)",
                    "VM swap-out pages",
                ],
                tim,
            )
        )
    return "\n\n".join(out)


def account_scaling() -> str:
    d = _load("account_scaling")
    if not d:
        return ""
    groups = sorted(d["groups"], key=lambda g: (g["accounts"], g["store"]))
    body = []
    for g in groups:
        lm = "linux_mem."

        def af(at: str, g=g, lm=lm) -> str:
            k = f"{lm}{at}"
            if _st(g, k + ".RssAnon") is None:
                return ""
            return (
                f"{_mr(g, k + '.RssAnon', 0, lm + 'baseline.RssAnon')} / "
                f"{_mr(g, k + '.RssFile', 0, lm + 'baseline.RssFile')}"
            )

        body.append(
            [
                f"{g['accounts']:,}",
                g["store"],
                af("idle"),
                af("after_reads"),
                af("after_writes"),
                af("after_distribution"),
                _mr(g, lm + "peak_during_distribution.RssAnon", 0, lm + "baseline.RssAnon"),
                _mr(g, lm + "after_distribution.cgroup.file"),
                _mr(g, "point_read_us", 1),
                _mr(g, "stake_write_batched_us", 1),
                _mr(g, "stake_write_flushed_us", 1),
                _mr(g, "account_write_us", 1),
                _mr(g, "stake_distribution_s", 2),
                _mr(g, "compaction_s", 2),
                _mr(g, "build_s", 1),
                _mr(g, "disk_mb"),
            ]
        )
    return _table(
        [
            "accounts",
            "store",
            "idle: anon / file (MB)",
            "after 100k reads",
            "after writes",
            "after stake distribution",
            "peak anon in distribution (MB)",
            "cgroup page cache (MB)",
            "point read (µs)",
            "stake write, commit per block (µs / row)",
            "stake write, commit per 100 blocks (µs / row)",
            "account write (µs)",
            "stake distribution (s)",
            "compaction (s)",
            "bulk build (s)",
            "on disk (MB)",
        ],
        body,
    )


if __name__ == "__main__":
    for title, fn in (
        ("Hot types", hot_types),
        ("Value types", value_types),
        ("Disk maps", disk_maps),
        ("Small maps", small_maps),
        ("Component baseline", component_baseline),
        ("UTxO scaling (A1)", utxo_scaling),
        ("UTxO store (A1)", utxo_store),
        ("UTxO rate stress (A1)", utxo_stress),
        ("Account-map scaling", account_scaling),
    ):
        print(f"<!-- {title} -->\n{fn()}\n")
