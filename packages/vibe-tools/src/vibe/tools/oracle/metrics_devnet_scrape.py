"""Devnet check of ``Mem.resident``: vibe-node's against an 11.2.4 node's, and against ``VmRSS``.

Runs on the Docker host of a running devnet whose configuration gives the
root namespace a ``PrometheusSimple`` backend (both nodes read the same
``configuration.yaml``; the generated devnet configuration has none, so add
``"PrometheusSimple suffix 127.0.0.1 12798"`` to its root backends first). For
each sample and each node it runs, inside the node's container with
``docker exec``: read the node process's ``VmRSS`` (``/proc/<pid>/status``),
``GET /metrics`` on the endpoint, read ``VmRSS`` again. The node process is
PID 1 for vibe-node (the python interpreter, M7.0.13) and the process whose
``comm`` is ``cardano-node`` for a Haskell node.

Both nodes compute the figure the same way: ``rRSS``, field 24 of
``/proc/self/stat`` × 4096 (trace-resources 0.2.4
``src/Cardano/Logging/Resources/Linux.hs:105-130`` at cardano-node commit
``ca412103``; vibe: ``vibe.cardano.node.resources``), which trails ``VmRSS`` by
less than the kernel's per-CPU batch for each of the three RSS counters
(``packages/vibe-cardano/tests/node/linux_rss_check.py`` explains the bound).
The output goes to ``tests/conformance/vectors/node/resources/devnet_scrape.json``
and ``packages/vibe-cardano/tests/node/test_resources.py`` checks it (it skips
while the file is absent): the two nodes' metric names and ``# TYPE`` lines
are the same, and vibe's value is a multiple of 4096 within the per-CPU error
of the ``VmRSS`` reads around it (judged here, on the host, so that the
recorded file does not carry the host's CPU count). Compare the series with the M7.0.13
``memsampler`` run of the same devnet.

Usage (the coordinator runs it under the devnet lock; standard library only)::

    PYTHONPATH=packages/vibe-tools/src python3 -m vibe.tools.oracle.metrics_devnet_scrape \\
        --node vibe=<vibe container> --node haskell=<haskell container> [--samples 60]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

__all__ = ["main", "parse_output", "sample"]

REPO = Path(__file__).resolve().parents[6]
OUT = REPO / "tests/conformance/vectors/node/resources/devnet_scrape.json"

_SNIPPET = r"""
_node_pid() {{
  for p in /proc/[0-9]*; do
    [ "$(cat "$p/comm" 2>/dev/null)" = cardano-node ] && {{ echo "${{p#/proc/}}"; return; }}
  done
}}
pid={pid}
rss() {{ sed -n 's/^VmRSS:[[:space:]]*\([0-9]*\).*/\1/p' /proc/$pid/status; }}
echo "before $(rss)"
echo "nproc $(nproc)"
{get}
echo "after $(rss)"
"""
_BASH_GET = (
    "exec 3<>/dev/tcp/127.0.0.1/{port} && "
    "printf 'GET /metrics HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\nConnection: close\\r\\n\\r\\n' >&3 "
    "&& timeout 3 cat <&3 | grep Mem_resident | sed 's/^/line /'"
)
_PY_GET = (
    "python3 -c \"import socket;s=socket.create_connection(('127.0.0.1',{port}));"
    "s.sendall(b'GET /metrics HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\n\\r\\n');"
    "d=b''.join(iter(lambda:s.recv(65536),b''));"
    "[print('line',l) for l in d.decode().split('\\n') if 'Mem_resident' in l]\""
)


def parse_output(text: str) -> dict[str, Any]:
    """One sample's ``before``/``nproc``/``line``/``after`` lines as a record."""
    out: dict[str, Any] = {"lines": []}
    for raw in text.splitlines():
        key, _, rest = raw.partition(" ")
        if key in ("before", "after", "nproc"):
            out[key] = int(rest)
        elif key == "line":
            out["lines"].append(rest.rstrip("\r"))
    return out


def within_per_cpu_error(record: dict[str, Any]) -> bool:
    """The sampled value lies within the kernel's per-CPU error of the ``VmRSS`` reads around it.

    The bound is less than one batch, ``max(32, 2 × CPUs)`` pages, per CPU for
    each of the three RSS counters (linux_rss_check.py). Only the verdict is
    recorded, not the CPU count.
    """
    nproc = record["nproc"]
    err = 3 * nproc * max(32, 2 * nproc) * 4096
    value = int(record["lines"][-1].rpartition(" ")[2])
    low, high = sorted((record["before"] * 1024, record["after"] * 1024))
    return low - err <= value <= high + err


def sample(container: str, kind: str, port: int, docker: str = "docker") -> dict[str, Any]:
    """Read ``VmRSS``, scrape, read ``VmRSS`` again, inside ``container``.

    The record keeps the two ``VmRSS`` reads (KiB), the resident-memory lines
    and :func:`within_per_cpu_error`'s verdict.
    """
    if kind == "vibe":
        snippet = _SNIPPET.format(pid="1", get=_PY_GET.format(port=port))
    else:
        snippet = _SNIPPET.format(pid="$(_node_pid)", get=_BASH_GET.format(port=port))
    proc = subprocess.run(
        [docker, "exec", container, "bash", "-c", snippet],
        capture_output=True, text=True, check=True, timeout=30,
    )  # fmt: skip
    record = parse_output(proc.stdout)
    record["within_per_cpu_error"] = bool(record["lines"]) and within_per_cpu_error(record)
    del record["nproc"]
    return {"at": time.time(), **record}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="metrics_devnet_scrape", description=__doc__.split("\n")[0])
    p.add_argument(
        "--node", action="append", required=True, help="KIND=CONTAINER, KIND vibe|haskell"
    )
    p.add_argument("--port", type=int, default=12798)
    p.add_argument("--samples", type=int, default=60)
    p.add_argument("--interval", type=float, default=1.0)
    p.add_argument("--docker", default="docker")
    p.add_argument("--out", type=Path, default=OUT)
    args = p.parse_args(argv)
    nodes = [tuple(spec.split("=", 1)) for spec in args.node]
    samples: dict[str, list[dict[str, Any]]] = {kind: [] for kind, _ in nodes}
    for _ in range(args.samples):
        for kind, container in nodes:
            samples[kind].append(sample(container, kind, args.port, args.docker))
        time.sleep(args.interval)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    meta = {"producer": "vibe.tools.oracle.metrics_devnet_scrape", "port": args.port}
    args.out.write_text(json.dumps({"meta": meta, "samples": samples}, indent=1) + "\n")
    print(f"wrote {args.out} ({args.samples} samples per node)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
