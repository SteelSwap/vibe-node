"""Run the VNODE-18 state-store benchmarks in a Linux container.

One command (Docker required)::

    python benchmarks/state_store/linux/run_linux.py --out SCRATCH_DIR

What it does, all on this machine:

1. Builds the image (``Dockerfile`` here; python:3.14-slim pinned by digest, plus
   pytest) from an empty build context under ``--out``: nothing from the repository is
   baked in. The repository is mounted read-only; the stores live in a Docker volume
   (the VM's own filesystem, so the page cache and ``fsync`` are Linux's).
2. Per account count: one container generates the snapshot components
   (``tests/benchmark/test_bench_state_store.py --one gen``), then every phase runs in a
   fresh container with a 6 GB cgroup limit (``--memory=6g --memory-swap=6g``: no swap):
   ``load`` (in memory and into the store), ``scan`` (in memory; the store cold and
   warm), ``blocks`` (cold and warm), and a longer ``blocks`` run that alternates
   ``synchronous=FULL`` and ``NORMAL`` flush by flush. Cold: the
   store file is copied with its pages dropped from the page cache; warm: the copy is
   read through first. The in-memory runs stop at 2.6 M accounts (5.2 M would not fit
   the limit; the point is the store).
3. One container runs ``delegator_sets.py`` at 1.3 M accounts.
4. Writes ``results/linux_state_store.json`` and ``results/delegator_sets.json``
   (interpreter and SQLite versions only; no hardware), then removes the containers,
   the volume and the image.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
REPO = BENCH.parent.parent
RESULTS = BENCH / "results"
IMAGE = "vibe-bench-linux:vnode18"
VOLUME = "vibe-bench-vnode18"
LIMIT = "6g"
STATE = "tests/benchmark/test_bench_state_store.py"
K, EXTRA, SYNC_EXTRA = 2160, 1000, 4100
MEMORY_MAX_ACCOUNTS = 2_600_000


def sh(*cmd: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def run(name: str, args: list[str], out: Path, log, last_line: bool = True) -> dict | None:  # type: ignore[no-untyped-def]
    """One fresh container; the last stdout line is the phase's JSON row."""
    cmd = [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        f"--memory={LIMIT}",
        f"--memory-swap={LIMIT}",
        "-v",
        f"{VOLUME}:/data",
        "-v",
        f"{REPO}:/repo:ro",
        "-v",
        f"{out}:/out",
        IMAGE,
        "python",
        *args,
    ]
    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True)
    log.write(f"== {name} exit {p.returncode} {time.time() - t0:.0f}s\n{p.stderr[-4000:]}\n")
    log.flush()
    print(f"== {name}: exit {p.returncode}, {time.time() - t0:.0f} s", flush=True)
    if p.returncode != 0:
        return {"error": f"exit {p.returncode}", "oom_killed": p.returncode == 137}
    lines = p.stdout.strip().splitlines()
    return json.loads(lines[-1]) if lines and last_line else None


def state_rows(n: int, out: Path, log) -> list[dict]:  # type: ignore[no-untyped-def]
    w = f"/data/n{n}"
    rows: list[dict] = []

    def one(tag: str, *args: str) -> None:
        r = run(f"vibe-vnode18-{n}-{tag}", [STATE, "--one", *args], out, log)
        if r is not None:
            rows.append({"accounts": n, **r})

    one("gen", "gen", w, str(n))
    modes = ("memory", "store") if n <= MEMORY_MAX_ACCOUNTS else ("store",)
    for mode in modes:
        for case in ("cold", "warm"):
            one(f"load-{mode}-{case}", "load", w, mode, case)
    if "memory" in modes:
        one("scan-memory", "scan", w, "memory", "none")
    for case in ("cold", "warm"):
        one(f"scan-store-{case}", "scan", w, "store", case)
    for case in ("cold", "warm"):
        one(f"blocks-{case}", "blocks", w, str(K + EXTRA), str(K), case, "FULL")
    # synchronous=FULL vs NORMAL, flush by flush on one connection (40 flushes)
    one("blocks-sync", "blocks", w, str(K + SYNC_EXTRA), str(K), "warm", "ALTERNATE")
    sh("docker", "run", "--rm", "-v", f"{VOLUME}:/data", IMAGE, "rm", "-rf", w, check=False)
    return rows


def versions() -> dict[str, str]:
    p = sh(
        "docker",
        "run",
        "--rm",
        IMAGE,
        "python",
        "-c",
        "import platform, sqlite3, json; print(json.dumps({'python': platform.python_version(),"
        " 'implementation': platform.python_implementation(), 'sqlite': sqlite3.sqlite_version}))",
    )
    return json.loads(p.stdout)


def write(name: str, body: dict) -> None:
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / f"{name}.json").write_text(json.dumps(body, indent=1) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", required=True, help="scratch directory (build context, logs)")
    ap.add_argument("--accounts", default="1300000,2600000,5200000")
    ap.add_argument("--only", default="state,delegators")
    ap.add_argument("--keep", action="store_true", help="keep the volume and image")
    a = ap.parse_args()
    out = Path(a.out).resolve()
    ctx = out / "context"
    ctx.mkdir(parents=True, exist_ok=True)
    log = open(out / "containers.log", "a")  # noqa: SIM115
    subprocess.run(
        ["docker", "build", "-q", "-t", IMAGE, "-f", str(HERE / "Dockerfile"), str(ctx)],
        check=True,
    )
    sh("docker", "volume", "create", VOLUME)
    only = set(a.only.split(","))
    env = versions()
    measured_in = f"Linux container, {LIMIT[:-1]} GB cgroup limit (no swap), Docker volume"
    try:
        if "state" in only:
            rows: list[dict] = []
            for n in (int(x) for x in a.accounts.split(",")):
                rows += state_rows(n, out, log)
                (out / "state_rows.json").write_text(json.dumps(rows, indent=1))
            write(
                "linux_state_store",
                {
                    "benchmark": "state_store (tests/benchmark/test_bench_state_store.py)",
                    "machine": env,
                    "measured_in": measured_in,
                    "k": K,
                    "blocks": K + EXTRA,
                    "units": "MiB; footprint_mib = VmRSS growth over the phase's start;"
                    " proc.* and cgroup.* absolute",
                    "rows": rows,
                },
            )
        if "delegators" in only:
            run(
                "vibe-vnode18-delegators",
                [
                    "benchmarks/state_store/delegator_sets.py",
                    "--accounts",
                    "1300000",
                    "--work",
                    "/data/deleg",
                    "--out",
                    "/out/delegator_sets.json",
                ],
                out,
                log,
                last_line=False,
            )
            f = out / "delegator_sets.json"
            if f.exists():
                r = json.loads(f.read_text())
                r["measured_in"] = measured_in
                write("delegator_sets", r)
    finally:
        if not a.keep:
            sh("docker", "volume", "rm", "-f", VOLUME, check=False)
            sh("docker", "rmi", IMAGE, check=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
