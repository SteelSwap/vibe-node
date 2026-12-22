"""Run the A1 UTxO-store matrix and the account-map scaling in a Linux container.

One command (Docker required; read-only on the Haskell database)::

    uv run --group benchmark python benchmarks/value_types/linux/run_linux.py --db <haskell db dir>

What it does, all on this machine:

1. On the host: per-block UTxO deletes/inserts from the ImmutableDB
   (``utxo_store.py rates``) and the real account/stake shapes (``disk_maps.py
   --dump-shapes``); both need the CBOR decoder, which the image does not carry.
2. Builds the image in this directory (python:3.14-slim pinned by digest, numpy and
   pyarrow as in uv.lock).
3. Per scale (1x, 2x, 4x): one container builds the stores from the snapshot's
   ``tables/tvar`` (mounted read-only) into a Docker volume.
4. Per run, scale, candidate and case (cold, warm): one fresh container with a 6 GB
   cgroup limit (``--memory=6g --memory-swap=6g``: no swap) runs
   ``utxo_store.py measure``; every sample records the cgroup's ``memory.max``, so the
   results show the limit in force. Before the pressure phase the container signals through
   the output directory and this script lowers its limit to 2 GB with ``docker
   update``, so the second process inside fills the cgroup and reclaim happens inside
   the benchmark's cgroup only, never across the Docker VM.
5. Per account count and run: one container runs ``disk_maps.py`` with the sqlite and
   Arrow stores.
6. Aggregates median and min-max over the runs into ``results/utxo_store.json`` and
   ``results/account_scaling.json`` (interpreter version only; no hardware).

Raw per-run files stay in ``--out`` (a scratch directory), not in the repository.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
REPO = BENCH.parent.parent
sys.path.insert(0, str(BENCH))

from _common import write_results  # noqa: E402
from _preview_db import db_path, latest_snapshot  # noqa: E402

IMAGE = "vibe-bench-linux:a1"
VOLUME = "vibe-bench-a1"
LIMIT = "6g"
PRESSURE_LIMIT = "2g"
CANDIDATES = (
    "arrow_mmap",
    "arrow_mmap_dontneed",
    "arrow_mmap_pageout",
    "arrow_mmap_sparse",
    "arrow_pieces_lru",
    "sqlite",
    "sqlite_cache64",
)


def sh(*cmd: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def docker_run(
    name: str, args: list[str], tables: Path, out: Path, limit: str = LIMIT
) -> list[str]:
    return [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        f"--memory={limit}",
        f"--memory-swap={limit}",
        "-e",
        "TMPDIR=/data/tmp",
        "-v",
        f"{VOLUME}:/data",
        "-v",
        f"{tables}:/tables:ro",
        "-v",
        f"{REPO}:/repo:ro",
        "-v",
        f"{out}:/out",
        IMAGE,
        "python",
        *args,
    ]


def run_measure(name: str, args: list[str], tables: Path, out: Path, log) -> dict | None:
    hs = out / "hs" / name
    hs.parent.mkdir(exist_ok=True)
    for suffix in (".ready", ".go"):
        hs.with_suffix(suffix).unlink(missing_ok=True)
    res_file = out / "m" / f"{name}.json"
    res_file.parent.mkdir(exist_ok=True)
    cmd = docker_run(
        name,
        [
            "utxo_store.py",
            "measure",
            *args,
            "--handshake",
            f"/out/hs/{name}",
            "--out",
            f"/out/m/{name}.json",
        ],
        tables,
        out,
    )
    p = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
    lowered = False
    t0 = time.time()
    while p.poll() is None:
        if not lowered and hs.with_suffix(".ready").exists():
            sh(
                "docker",
                "update",
                f"--memory={PRESSURE_LIMIT}",
                f"--memory-swap={PRESSURE_LIMIT}",
                name,
            )
            hs.with_suffix(".go").write_text("1")
            lowered = True
        if time.time() - t0 > 3600:
            sh("docker", "kill", name, check=False)
        time.sleep(0.5)
    if p.returncode != 0 or not res_file.exists():
        print(f"   {name}: exit {p.returncode}", flush=True)
        return None
    return json.loads(res_file.read_text())


# -- aggregation ---------------------------------------------------------------------


def flatten(d, prefix: str = "") -> dict[str, float]:
    out: dict[str, float] = {}
    if isinstance(d, dict):
        for k, v in d.items():
            out.update(flatten(v, f"{prefix}{k}."))
    elif isinstance(d, list):
        for s in d:
            if isinstance(s, dict) and "at" in s and s["at"] != "container start":
                out.update(
                    flatten({k: v for k, v in s.items() if k != "at"}, f"{prefix}{s['at']}.")
                )
    elif isinstance(d, (int, float)) and not isinstance(d, bool):
        key = prefix[:-1]
        if not key.endswith(DROP):
            out[key] = d
    return out


# always zero or constant here: kept out of the aggregated file
DROP = (
    "proc.VmRSS",
    "cgroup.file_mapped",
    "cgroup.shmem",
    "proc.RssShmem",
    "events.low",
    "events.high",
    "events.oom_group_kill",
    "hog_exit",
)


def aggregate(rows: list[dict], keys: tuple[str, ...]) -> list[dict]:
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        groups.setdefault(tuple(r[k] for k in keys), []).append(r)
    out = []
    for g, runs in sorted(groups.items(), key=lambda kv: str(kv[0])):
        skip = {*keys, "run", "machine"}
        flat = [flatten({k: v for k, v in r.items() if k not in skip}) for r in runs]
        names = sorted({k for f in flat for k in f})
        stats = {}
        for n in names:
            xs = [f[n] for f in flat if n in f]
            stats[n] = [  # median, min, max over the runs
                round(statistics.median(xs), 3),
                round(min(xs), 3),
                round(max(xs), 3),
            ]
        row = dict(zip(keys, g, strict=True))
        row["runs"] = len(runs)
        digests = {
            r.get("check_lookups", {}).get("values_digest")
            for r in runs
            if isinstance(r.get("check_lookups"), dict)
        }
        if digests - {None}:
            row["values_digest"] = sorted(digests - {None})
        row["stats"] = stats
        out.append(row)
    return out


def write_utxo(out: Path) -> None:
    rows = [json.loads(p.read_text()) for p in sorted((out / "m").glob("*.json"))]
    for r in rows:
        r.setdefault("rate_mult", 1)  # 1: the real per-block rates
    builds = {
        int(p.stem.removeprefix("build_s")): json.loads(p.read_text())
        for p in sorted(out.glob("build_s*.json"))
    }
    write_results(
        "utxo_store",
        {
            "machine": next((r["machine"] for r in rows if "machine" in r), None),
            "measured_in": "Linux container, 6 GB cgroup limit (no swap); "
            f"pressure phase at a {PRESSURE_LIMIT[:-1]} GB limit",
            "block_rates": json.loads((out / "rates.json").read_text())["summary"],
            "builds": builds,
            "groups": aggregate(rows, ("candidate", "scale", "case", "rate_mult")),
        },
    )


def write_accounts(out: Path) -> None:
    rows, datasets, machine = [], {}, None
    for p in sorted((out / "acc").glob("*.json")):
        d = json.loads(p.read_text())
        n = int(p.stem.split("_")[0])
        datasets[n] = d["dataset"]
        machine = d["machine"]
        rows += [{"accounts": n, **r} for r in d["rows"]]
    write_results(
        "account_scaling",
        {
            "machine": machine,
            "measured_in": "Linux container, 6 GB cgroup limit (no swap)",
            "datasets": datasets,
            "groups": aggregate(rows, ("store", "accounts")),
        },
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db")
    ap.add_argument("--out", help="scratch directory for raw per-run files")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--scales", default="1,2,4")
    ap.add_argument("--candidates", default=",".join(CANDIDATES))
    ap.add_argument("--cases", default="cold,warm")
    ap.add_argument("--accounts", default="1300000,2600000,5200000")
    ap.add_argument("--only", default="utxo,accounts")
    ap.add_argument("--skip-build", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="first N UTxO entries (smoke test)")
    ap.add_argument(
        "--rate-mult",
        type=int,
        default=1,
        help="multiply the real per-block UTxO changes (synthetic stress rows)",
    )
    ap.add_argument("--aggregate-only", action="store_true", help="rewrite results from --out")
    a = ap.parse_args()
    if a.aggregate_only:
        out = Path(a.out)
        if (out / "m").is_dir():
            write_utxo(out)
        if (out / "acc").is_dir():
            write_accounts(out)
        return 0
    db = db_path(a.db)
    tables = latest_snapshot(db) / "tables"
    out = Path(a.out or tempfile.mkdtemp(prefix="vibe-a1-"))
    out.mkdir(parents=True, exist_ok=True)
    log = open(out / "containers.log", "a")  # noqa: SIM115
    print(f"scratch output: {out}", flush=True)
    py = sys.executable
    if not (out / "rates.json").exists():
        subprocess.run(
            [
                py,
                str(BENCH / "utxo_store.py"),
                "rates",
                "--db",
                str(db),
                "--out",
                str(out / "rates.json"),
            ],
            check=True,
        )
    if not (out / "shapes.json").exists():
        subprocess.run(
            [
                py,
                str(BENCH / "disk_maps.py"),
                "--db",
                str(db),
                "--dump-shapes",
                str(out / "shapes.json"),
            ],
            check=True,
        )
    subprocess.run(["docker", "build", "-q", "-t", IMAGE, str(HERE)], check=True)
    sh("docker", "volume", "create", VOLUME)
    scales = [int(x) for x in a.scales.split(",")]
    only = set(a.only.split(","))

    if "utxo" in only:
        builds = {}
        for s in scales:
            bf = out / f"build_s{s}.json"
            if not (a.skip_build and bf.exists()):
                print(f"== build {s}x", flush=True)
                subprocess.run(
                    docker_run(
                        f"vibe-a1-build-{s}",
                        [
                            "utxo_store.py",
                            "build",
                            "--tables",
                            "/tables",
                            "--scale",
                            str(s),
                            "--data",
                            f"/data/s{s}",
                            "--out",
                            f"/out/build_s{s}.json",
                            "--limit",
                            str(a.limit),
                        ],
                        tables,
                        out,
                    ),
                    check=True,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            builds[s] = json.loads(bf.read_text())
        for run in range(1, a.runs + 1):
            for s in scales:
                for c in a.candidates.split(","):
                    for case in a.cases.split(","):
                        name = f"vibe-a1-{run}-{s}x-{c}-{case}".replace("_", "-")
                        if a.rate_mult != 1:
                            name += f"-rates-x{a.rate_mult}"
                        t0 = time.time()
                        r = run_measure(
                            name,
                            [
                                "--candidate",
                                c,
                                "--scale",
                                str(s),
                                "--case",
                                case,
                                "--run",
                                str(run),
                                "--data",
                                f"/data/s{s}",
                                "--work",
                                f"/data/work-{name}",
                                "--rates",
                                "/out/rates.json",
                                "--rate-mult",
                                str(a.rate_mult),
                            ],
                            tables,
                            out,
                            log,
                        )
                        print(f"== {name}: {time.time() - t0:.0f} s", flush=True)
                        if r is None:
                            print(f"   {name}: no result", flush=True)
        write_utxo(out)

    if "accounts" in only:
        for run in range(1, a.runs + 1):
            for n in [int(x) for x in a.accounts.split(",")]:
                name = f"vibe-a1-acc-{run}-{n}"
                res = out / "acc" / f"{n}_{run}.json"
                res.parent.mkdir(exist_ok=True)
                t0 = time.time()
                subprocess.run(
                    docker_run(
                        name,
                        [
                            "disk_maps.py",
                            "--shapes",
                            "/out/shapes.json",
                            "--accounts",
                            str(n),
                            "--stores",
                            "sqlite,arrow",
                            "--no-difflayer",
                            "--results-path",
                            f"/out/acc/{n}_{run}.json",
                        ],
                        tables,
                        out,
                    ),
                    check=False,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
                print(f"== {name}: {time.time() - t0:.0f} s", flush=True)
        write_accounts(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
