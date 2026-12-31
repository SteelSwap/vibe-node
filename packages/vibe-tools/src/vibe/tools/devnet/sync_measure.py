"""Sync throughput and memory of a vibe-node joining a running devnet (M7.8.9).

The host side of ``infra/devnet/scripts/battery_steps/sync_measure.sh``.
Standard library only: it runs on the devnet host's python3 (3.11 or later,
the battery runner's), outside the containers, with ``COMPOSE_FILE`` and
``COMPOSE_PROJECT_NAME`` set by the runner.

One measurement, on a devnet whose Haskell nodes have already made a chain
(the battery's earlier steps, e.g. ``tx_load.sh``):

1. ``tips``: one ``tx-submit`` container polls every node's tip over N2N
   chain-sync each ``interval`` seconds and its mempool sizes over
   LocalTxMonitor (``infra/devnet/scripts/submit_to_vibe.py tips``).
2. The vibe service starts on its empty volume (``docker compose up -d``);
   ``t_start`` is taken just before.
3. The m7.0.13 sampler (:mod:`vibe.tools.oracle.memsampler`) samples vibe and
   the Haskell node every ``mem_interval`` seconds: the cgroup's
   ``memory.current`` and the node process's ``VmRSS``.
4. ``load``: a payment chain to the Haskell node at ``load_rate`` a second,
   each payment's bytes also sent to vibe, so vibe's mempool holds the
   transactions a block will take and its sync watcher has work on every tip
   change (``submit_to_vibe.py load``). ``load_rate`` 0 sends none.
5. Catch-up is the first poll at which vibe's tip is the Haskell node's
   (same hash). Then ``steady`` more seconds with the load still on.

Reported (``analyse``): blocks a second over the catch-up, from the start of
the container (``blocks_per_s_wall``) and from vibe's first block
(``blocks_per_s_sync``), the epochs the catch-up crossed, vibe's lag behind
the Haskell node in the steady window, the memory of both nodes in each
window (count, mean, p50, p95, max of ``cgroup_current_bytes``, ``vmrss_kb``
and the rest of the sampler's metrics), the largest mempool vibe held, and the
load's counts. The verdict: pass when vibe caught up within the timeout and is
at the Haskell node's tip, or within ``max_lag`` blocks of it, at the end.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from vibe.tools.oracle.memsampler import read_rows, summarize

SUBMIT = "/opt/submit/submit_to_vibe.py"


def compose(*args: str) -> list[str]:
    return ["docker", "compose", *args]


def _sh(argv: list[str], **kw: Any) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, check=False, **kw)


def read_tips(path: Path) -> list[dict]:
    """The ``TIP`` rows written so far (a partial last line is skipped)."""
    rows = []
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return rows
    for line in text.splitlines():
        if line.startswith("TIP "):
            try:
                rows.append(json.loads(line[4:]))
            except ValueError:
                pass
    return rows


def caught_up(row: dict, haskell: str, vibe: str) -> bool:
    h, v = row.get(haskell, {}), row.get(vibe, {})
    return bool(h.get("hash")) and h.get("hash") == v.get("hash") and v.get("block_no", 0) > 0


def _stats(values: list[float]) -> dict | None:
    if not values:
        return None
    s = sorted(values)
    return {
        "count": len(s),
        "mean": sum(s) / len(s),
        "p50": s[len(s) // 2],
        "max": s[-1],
    }


def analyse(
    tips: list[dict],
    mem: list[dict],
    *,
    haskell: str,
    vibe: str,
    t_start: float,
    t_end: float,
    epoch_length: int,
    max_lag: int = 2,
) -> dict:
    """The catch-up and steady-window numbers (module docstring)."""
    out: dict[str, Any] = {"t_start": t_start, "t_end": t_end}
    after = [r for r in tips if r["t"] >= t_start]
    first = next((r for r in after if r.get(vibe, {}).get("block_no", 0) > 0), None)
    catch = next((r for r in after if caught_up(r, haskell, vibe)), None)
    h0 = next(
        (
            r[haskell]
            for r in reversed(tips)
            if r["t"] <= t_start and r.get(haskell, {}).get("hash")
        ),
        None,
    )
    out["haskell_at_start"] = h0
    if catch is None:
        out["caught_up"] = False
        last = after[-1] if after else {}
        out["vibe_last"] = last.get(vibe)
        out["haskell_last"] = last.get(haskell)
        return out
    out["caught_up"] = True
    blk, slot = catch[vibe]["block_no"], catch[vibe]["slot"]
    out["catchup"] = {
        "t_catch": catch["t"],
        "block_no": blk,
        "slot": slot,
        "epoch": slot // epoch_length,
        "seconds_from_start": round(catch["t"] - t_start, 3),
        "blocks_per_s_wall": round(blk / (catch["t"] - t_start), 3),
    }
    if first is not None and catch["t"] > first["t"]:
        out["catchup"].update(
            t_first_block=first["t"],
            first_block_no=first[vibe]["block_no"],
            seconds_first_to_catch=round(catch["t"] - first["t"], 3),
            blocks_per_s_sync=round(
                (blk - first[vibe]["block_no"]) / (catch["t"] - first["t"]), 3
            ),
        )
    steady = [r for r in tips if catch["t"] <= r["t"] <= t_end]
    lags = [
        r[haskell]["block_no"] - r[vibe]["block_no"]
        for r in steady
        if "block_no" in r.get(haskell, {}) and "block_no" in r.get(vibe, {})
    ]
    in_sync = [caught_up(r, haskell, vibe) for r in steady]
    last = steady[-1] if steady else catch
    end_lag = last.get(haskell, {}).get("block_no", 0) - last.get(vibe, {}).get("block_no", 0)
    out["steady"] = {
        "seconds": round(t_end - catch["t"], 3),
        "polls": len(steady),
        "share_same_tip": round(sum(in_sync) / len(in_sync), 4) if in_sync else None,
        "lag_blocks": _stats([float(x) for x in lags]),
        "end": {"haskell": last.get(haskell), "vibe": last.get(vibe), "lag_blocks": end_lag},
        "epochs": [
            steady[0][vibe]["slot"] // epoch_length,
            last[vibe].get("slot", 0) // epoch_length,
        ]
        if steady and "slot" in steady[0].get(vibe, {})
        else None,
        "in_sync_at_end": end_lag <= max_lag,
    }
    pools = {}
    for name, lo, hi in (("catchup", t_start, catch["t"]), ("steady", catch["t"], t_end)):
        held = [
            r[vibe]["mempool"]
            for r in tips
            if lo <= r["t"] <= hi
            and isinstance(r.get(vibe, {}).get("mempool"), dict)
            and "count" in r[vibe]["mempool"]
        ]
        pools[name] = {
            "polls": len(held),
            "max_count": max((m["count"] for m in held), default=None),
            "max_size": max((m["size"] for m in held), default=None),
            "capacity": held[-1]["capacity"] if held else None,
        }
    out["vibe_mempool"] = pools
    out["mempool_agreement"] = mempool_agreement(tips, haskell, vibe, catch["t"], t_end)
    rows = read_rows(json.dumps(m) for m in mem)  # the sampler's own row type
    out["memory"] = {
        name: {
            node: {metric: asdict(s) for metric, s in per.items()}
            for node, per in summarize(rows, lo, hi).items()
        }
        for name, lo, hi in (
            ("catchup", t_start, catch["t"]),
            ("steady", catch["t"], t_end),
            ("all", t_start, t_end),
        )
    }
    return out


def mempool_agreement(tips: list[dict], haskell: str, vibe: str, lo: float, hi: float) -> dict:
    """Polls in ``[lo, hi]`` where both mempools answered: how many gave the
    same ``MsgAcquired`` slot, size and count (``differ`` lists the others).
    """
    same, differ = 0, []
    for r in tips:
        h, v = r.get(haskell, {}).get("mempool"), r.get(vibe, {}).get("mempool")
        if not (lo <= r["t"] <= hi and isinstance(h, dict) and isinstance(v, dict)):
            continue
        if "count" not in h or "count" not in v:
            continue
        keys = ("slot", "size", "count", "capacity")
        if all(h.get(k) == v.get(k) for k in keys):
            same += 1
        else:
            differ.append(
                {
                    "t": r["t"],
                    haskell: {k: h.get(k) for k in keys},
                    vibe: {k: v.get(k) for k in keys},
                }
            )
    return {"polls": same + len(differ), "same": same, "differ": differ[:20]}


def load_counts(lines: list[str], t_catch: float | None) -> dict:
    """The mirrored load's answers from its ``LOAD`` and ``LOAD-VIBE`` lines,
    before and after the catch-up (the load container is stopped at the end, so
    its ``LOAD-SUMMARY`` may be missing). A vibe answer counts in the window of
    the Haskell submission of the same txid.
    """
    sent: dict[str, float] = {}
    out: dict[str, dict] = {"haskell": {}, "vibe_before_catchup": {}, "vibe_after_catchup": {}}
    for line in lines:
        if line.startswith("LOAD {"):
            r = json.loads(line[5:])
            if "txid" in r:
                sent[r["txid"]] = r.get("t", 0.0)
                o = r.get("haskell", "error")
                out["haskell"][o] = out["haskell"].get(o, 0) + 1
        elif line.startswith("LOAD-VIBE "):
            r = json.loads(line[10:])
            o = r.get("outcome") or "error"
            if o == "MsgRejectTx":
                o += ":" + _reject_text(r.get("reason_hex", ""))
            after = t_catch is not None and sent.get(r["txid"], 0.0) >= t_catch
            w = out["vibe_after_catchup" if after else "vibe_before_catchup"]
            w[o] = w.get(o, 0) + 1
    return out


def _reject_text(reason_hex: str) -> str:
    """A ``ConwayMempoolFailure`` text, or the reason's first bytes in hex."""
    raw = bytes.fromhex(reason_hex)
    at = raw.find(b"\x82\x07")
    if at >= 0 and len(raw) > at + 3 and raw[at + 2] >> 5 == 3:
        return raw[at + 2 :].decode("utf-8", "replace")[2:60].strip()
    return reason_hex[:24]


def reanalyse(step_dir: Path) -> dict:
    """``measure.json`` again from a step directory's files (the same analysis)."""
    m = json.loads((step_dir / "measure.json").read_text())
    st = m["settings"]
    mem_file = step_dir / "mem.jsonl"
    mem = (
        [json.loads(x) for x in mem_file.read_text().splitlines() if x.strip()]
        if mem_file.exists()
        else []
    )
    res = analyse(
        read_tips(step_dir / "tips.log"), mem, haskell=st["haskell"], vibe=st["vibe"],
        t_start=m["t_start"], t_end=m["t_end"], epoch_length=m["epoch_length"], max_lag=st["max_lag"],
    )  # fmt: skip
    load = step_dir / "load.log"
    lines = load.read_text(errors="replace").splitlines() if load.exists() else []
    res["load_counts"] = load_counts(lines, res.get("catchup", {}).get("t_catch"))
    for k in ("settings", "started_at", "epoch_length", "load"):
        res[k] = m.get(k)
    v, why = verdict(res)
    res.update(verdict=v, reason=why)
    return res


def verdict(result: dict) -> tuple[str, str]:
    if not result.get("caught_up"):
        return "fail", "vibe did not reach the Haskell tip within the catch-up timeout"
    c, s = result["catchup"], result["steady"]
    rate = c.get("blocks_per_s_sync", c["blocks_per_s_wall"])
    text = (
        f"caught up to block {c['block_no']} (epoch {c['epoch']}) in {c['seconds_from_start']} s, "
        f"{rate} blocks/s; {s['seconds']:.0f} s steady, same tip {s['share_same_tip']}"
    )
    if not s["in_sync_at_end"]:
        return "fail", f"{text}; {s['end']['lag_blocks']} blocks behind at the end"
    return "pass", text


def _devnet_json() -> dict:
    r = _sh(
        compose(
            "run", "--rm", "-T", "--no-deps", "--entrypoint", "cat", "probe", "/env/devnet.json"
        )
    )
    return json.loads(r.stdout)


def run(args: argparse.Namespace) -> int:
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    project = os.environ["COMPOSE_PROJECT_NAME"]
    env = _devnet_json()
    epoch_length = int(env["epoch_length"])
    names = {"tips": f"{project}-m789-tips", "load": f"{project}-m789-load"}
    total = args.catchup_timeout + args.steady + 120
    procs: list[subprocess.Popen] = []
    files = []

    def bg(argv: list[str], name: str) -> subprocess.Popen:
        fh = (out / f"{name}.log").open("w")
        files.append(fh)
        p = subprocess.Popen(argv, stdout=fh, stderr=subprocess.STDOUT)
        procs.append(p)
        return p

    run_c = ["--profile", "submit", "run", "--rm", "-T", "--no-deps"]
    tip_cmd = compose(*run_c, "--name", names["tips"], "tx-submit", SUBMIT, "tips",
                      "--node", args.haskell, "--node", args.vibe, "--interval", str(args.interval),
                      "--monitor-every", str(args.monitor_every), "--duration", str(total))  # fmt: skip
    t_start = t_end = time.time()
    result: dict[str, Any] = {
        # Not --out: it is a path on the host, and the record is published.
        "settings": {k: v for k, v in vars(args).items() if k not in ("fn", "out", "cmd")}
    }
    try:
        bg(tip_cmd, "tips")
        time.sleep(args.interval * 5)  # a few polls of the Haskell tip before vibe starts
        t_start = time.time()
        up = _sh(compose("up", "-d", "--no-deps", args.vibe))
        if up.returncode != 0:
            print(
                json.dumps(
                    {"verdict": "fail", "reason": f"up {args.vibe}: {up.stderr.strip()[-300:]}"}
                )
            )
            return 1
        vcid = _sh(compose("ps", "-q", args.vibe)).stdout.strip()
        hcid = _sh(compose("ps", "-q", args.haskell)).stdout.strip()
        result["started_at"] = _sh(
            ["docker", "inspect", "-f", "{{.State.StartedAt}}", vcid]
        ).stdout.strip()
        bg(
            [sys.executable, "-m", "vibe.tools.oracle.memsampler", "sample",
             "--node", f"{args.vibe}=vibe:{vcid}", "--node", f"{args.haskell}=haskell:{hcid}",
             "--interval", str(args.mem_interval), "--out", str(out / "mem.jsonl")],
            "memsampler",
        )  # fmt: skip
        if args.load_rate > 0:
            bg(
                compose(*run_c, "--name", names["load"], "tx-submit", SUBMIT, "load",
                        "--haskell", args.haskell, "--vibe", args.vibe, "--key", str(args.key),
                        "--rate", str(args.load_rate), "--duration", str(total)),
                "load",
            )  # fmt: skip
        deadline = t_start + args.catchup_timeout
        t_catch = None
        while time.time() < deadline:
            time.sleep(args.interval)
            hit = next(
                (
                    r
                    for r in read_tips(out / "tips.log")
                    if r["t"] >= t_start and caught_up(r, args.haskell, args.vibe)
                ),
                None,
            )
            if hit:
                t_catch = hit["t"]
                break
        if t_catch is not None:
            time.sleep(max(0.0, t_catch + args.steady - time.time()))
        t_end = time.time()
    finally:
        for name in names.values():
            _sh(["docker", "stop", "-t", "5", name])
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=30)
            except subprocess.TimeoutExpired:
                p.kill()
        for fh in files:
            fh.close()
    mem = (
        [json.loads(x) for x in (out / "mem.jsonl").read_text().splitlines() if x.strip()]
        if (out / "mem.jsonl").exists()
        else []
    )
    result.update(
        analyse(
            read_tips(out / "tips.log"), mem, haskell=args.haskell, vibe=args.vibe,
            t_start=t_start, t_end=t_end, epoch_length=epoch_length, max_lag=args.max_lag,
        )
    )  # fmt: skip
    result["epoch_length"] = epoch_length
    load = (
        (out / "load.log").read_text(errors="replace").splitlines()
        if (out / "load.log").exists()
        else []
    )
    result["load"] = next(
        (json.loads(x[13:]) for x in reversed(load) if x.startswith("LOAD-SUMMARY ")), None
    )
    result["load_counts"] = load_counts(load, result.get("catchup", {}).get("t_catch"))
    v, why = verdict(result)
    result.update(verdict=v, reason=why)
    print(json.dumps(result, sort_keys=True))
    return 0 if v == "pass" else 1


def _report(args: argparse.Namespace) -> int:
    print(json.dumps(reanalyse(args.dir), sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--vibe", default="vibe-relay")
    r.add_argument("--haskell", default="haskell-node-1")
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--catchup-timeout", type=float, default=3600.0)
    r.add_argument("--steady", type=float, default=600.0)
    r.add_argument("--interval", type=float, default=1.0)
    r.add_argument("--monitor-every", type=int, default=5)
    r.add_argument("--mem-interval", type=float, default=2.0)
    r.add_argument("--load-rate", type=float, default=2.0)
    r.add_argument("--key", type=int, default=3)
    r.add_argument("--max-lag", type=int, default=2)
    r.set_defaults(fn=run)
    rp = sub.add_parser("report", help="measure.json again from a step directory's files")
    rp.add_argument("--dir", type=Path, required=True)
    rp.set_defaults(fn=_report)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
