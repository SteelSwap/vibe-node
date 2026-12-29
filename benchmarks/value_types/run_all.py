"""Run every A8 benchmark (VNODE-95..99, VNODE-15) and write results/*.json.

One command, read-only on the Haskell database it is pointed at::

    uv run --group benchmark python benchmarks/value_types/run_all.py --db <haskell node db dir> \\
        [--lmdb-python <interpreter with lmdb>] [--only hot_types,value_types,...]

The database is any Haskell cardano-node ``db`` directory with an ImmutableDB and a
``utxohd-mem`` ledger snapshot (``ledger/<slot>/{state,tables/tvar}``). Not part of CI.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
#: ``component_baseline`` measures the pre-rework node and runs only at a commit
#: before the M7.6.9d ChainDB cutover (it imports the deleted legacy LedgerDB).
ORDER = ("hot_types", "value_types", "small_maps", "disk_maps")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", required=True)
    ap.add_argument("--lmdb-python")
    ap.add_argument("--only", default=",".join(ORDER))
    a = ap.parse_args()
    for name in a.only.split(","):
        cmd = [sys.executable, str(HERE / f"{name}.py"), "--db", a.db]
        if name == "disk_maps" and a.lmdb_python:
            cmd += ["--lmdb-python", a.lmdb_python]
        t0 = time.perf_counter()
        print(f"== {name}", flush=True)
        rc = subprocess.call(cmd)
        print(f"== {name}: exit {rc} in {time.perf_counter() - t0:.0f} s", flush=True)
        if rc:
            return rc
    return 0


if __name__ == "__main__":
    sys.exit(main())
