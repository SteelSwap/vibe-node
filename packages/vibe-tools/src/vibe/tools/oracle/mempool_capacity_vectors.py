"""Freeze ``capacityInBytes`` from a live cardano-node 11.2.4 for the m7.8.3 capacity check.

For each case this starts a peerless, non-forging ``cardano-node run`` in a
network-less container of the Haskell oracle image (``infra/haskell-oracle``,
the 11.2.4 release binaries) and asks it, over LocalTxMonitor, for its
mempool sizes (``cardano-cli conway query tx-mempool info``). The node's
``capacityInBytes`` is ``unByteSize32 (txMeasureByteSize capacity)``
(ouroboros-consensus MiniProtocol/LocalTxMonitor/Server.hs:68-73), the byte
size of ``computeMempoolCapacity`` of its mempool's ticked ledger state.

Every case starts from the devnet ``conway`` profile genesis already frozen
in ``tests/conformance/vectors/ledger/devnet-conway/env`` (no keys), with
``maxBlockBodySize`` (Shelley genesis) set per case, and a legacy node
configuration built from cardano-node's own
``configuration/cardano/testnet-template-config.json`` with every hard fork
at epoch 0 and the case's ``MempoolCapacityBytesOverride`` (parsed by
``POM.hs:473-485``: a byte count, ``"NoOverride"``, or absent). With no chain
the mempool ledger is the genesis state ticked to slot 0, which is Conway.

The cases cover the default (two units) at the devnet profile and at
preview's ``maxBlockBodySize`` (90112), and overrides on every branch of
``unitCount`` (Capacity.hs:79-87): zero and one byte (``max 1``), an exact
multiple, rounding up, and both ``Word32`` overflow cases (rounding down).

Usage (holds the Docker daemon for a few minutes)::

    python -m vibe.tools.oracle.mempool_capacity_vectors \\
        [--image vibe-node/haskell-oracle:11.2.4] [--work DIR]

writes ``tests/conformance/vectors/mempool/capacity.json``, which
``packages/vibe-cardano/tests/mempool/test_capacity.py`` compares with vibe.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from vibe.tools.oracle.haskell_node import NO_PEER_TOPOLOGY
from vibe.tools.oracle.toolbox import DEFAULT_IMAGE

REPO = Path(__file__).resolve().parents[6]
GENESIS_DIR = REPO / "tests/conformance/vectors/ledger/devnet-conway/env"
CONFIG_TEMPLATE = REPO / "vendor/cardano-node/configuration/cardano/testnet-template-config.json"
OUT = REPO / "tests/conformance/vectors/mempool/capacity.json"
MAGIC = 42
GENESIS_FILES = (
    "byron-genesis.json",
    "shelley-genesis.json",
    "alonzo-genesis.json",
    "conway-genesis.json",
)
HARD_FORKS = ("Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway")

#: (label, maxBlockBodySize, MempoolCapacityBytesOverride: None = key absent).
CASES: tuple[tuple[str, int, int | str | None], ...] = (
    ("devnet-conway-default", 65536, None),
    ("devnet-conway-no-override", 65536, "NoOverride"),
    ("preview-max-block-body-size-default", 90112, None),
    ("override-zero-bytes", 65536, 0),
    ("override-one-byte", 65536, 1),
    ("override-one-unit-exact", 65536, 64512),
    ("override-rounds-up", 65536, 100_000),
    ("override-rounds-up-to-five", 65536, 300_000),
    ("override-word32-max-overflows", 65536, 2**32 - 1),
    ("override-just-overflows", 65536, 2**32 - 64512 + 1),
    ("override-largest-without-overflow", 65536, 2**32 - 64512 - 1),
    ("preview-override", 90112, 500_000),
)

# Runs in the container; /w is the work directory. POSIX sh, release binaries only.
_SCRIPT = r"""
set -u
cardano-node --version > /w/node-version.txt
for d in /w/cases/*/; do
  c=${d%/}
  cd "$c"
  cardano-node run --config config.json --topology topology.json --database-path db \
    --socket-path node.socket --host-addr 127.0.0.1 --port 3001 > node.log 2>&1 &
  pid=$!
  ok=0
  i=0
  while [ $i -lt 600 ]; do
    if [ -S node.socket ] && cardano-cli conway query tx-mempool --socket-path node.socket \
        --testnet-magic MAGIC info > info.json 2> info.err; then ok=1; break; fi
    kill -0 $pid 2>/dev/null || break
    i=$((i + 1))
    sleep 1
  done
  cardano-cli conway query tip --socket-path node.socket --testnet-magic MAGIC > tip.json 2> tip.err
  kill -TERM $pid 2>/dev/null
  wait $pid 2>/dev/null
  echo $ok > ok
  rm -rf db node.socket
  echo "case $(basename "$c"): ok=$ok"
done
"""


def _config(override: int | str | None) -> dict[str, object]:
    cfg = json.loads(CONFIG_TEMPLATE.read_text())
    cfg.pop("DijkstraGenesisFile", None)
    for era in HARD_FORKS:
        cfg[f"Test{era}HardForkAtEpoch"] = 0
    cfg["TraceOptions"] = {
        "": {"backends": ["Stdout MachineFormat"], "detail": "DNormal", "severity": "Notice"}
    }
    if override is not None:
        cfg["MempoolCapacityBytesOverride"] = override
    return cfg


def prepare(work: Path) -> None:
    """Write one directory per case under ``work/cases``."""
    for i, (label, max_bb, override) in enumerate(CASES):
        d = work / "cases" / f"{i:02d}-{label}"
        d.mkdir(parents=True)
        for name in GENESIS_FILES:
            shutil.copy(GENESIS_DIR / name, d / name)
        shelley = json.loads((d / "shelley-genesis.json").read_text())
        shelley["protocolParams"]["maxBlockBodySize"] = max_bb
        (d / "shelley-genesis.json").write_text(json.dumps(shelley, indent=2))
        (d / "config.json").write_text(json.dumps(_config(override), indent=2))
        (d / "topology.json").write_text(json.dumps(NO_PEER_TOPOLOGY))


def run(work: Path, image: str) -> None:
    """Run every case in one network-less container, as the calling user."""
    argv = [
        "docker", "run", "--rm", "--network", "none",
        "--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp",
        "-v", f"{work}:/w", image, "sh", "-c", _SCRIPT.replace("MAGIC", str(MAGIC)),
    ]  # fmt: skip
    subprocess.run(argv, check=True)


def collect(work: Path, image: str) -> dict[str, object]:
    """The frozen vector: per case the inputs and what the node answered."""
    image_id = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image],
        check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip
    alonzo = json.loads((GENESIS_DIR / "alonzo-genesis.json").read_text())
    ex = alonzo["maxBlockExUnits"]
    cases = []
    for i, (label, max_bb, override) in enumerate(CASES):
        d = work / "cases" / f"{i:02d}-{label}"
        if (d / "ok").read_text().strip() != "1":
            log = (d / "node.log").read_text()[-4000:]
            raise RuntimeError(f"{label}: no tx-mempool info; node log tail:\n{log}")
        cases.append(
            {
                "label": label,
                "max_block_body_size": max_bb,
                "max_block_ex_units": [ex["memory"], ex["steps"]],
                "override": override,
                "tx_mempool_info": json.loads((d / "info.json").read_text()),
                "tip": json.loads((d / "tip.json").read_text() or "null"),
            }
        )
    return {
        "meta": {
            "tool": "vibe.tools.oracle.mempool_capacity_vectors",
            "image": image,
            "image_id": image_id,
            "cardano_node_version": (work / "node-version.txt").read_text().strip(),
            "genesis": str(GENESIS_DIR.relative_to(REPO)),
            "config_template": str(CONFIG_TEMPLATE.relative_to(REPO)),
            "query": "cardano-cli conway query tx-mempool info (LocalTxMonitor MsgGetSizes)",
        },
        "cases": cases,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--image", default=DEFAULT_IMAGE)
    ap.add_argument(
        "--work", type=Path, default=None, help="work directory (default: a new temp dir)"
    )
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    work = args.work or Path(tempfile.mkdtemp(prefix="mempool-capacity-"))
    work.mkdir(parents=True, exist_ok=True)
    if (work / "cases").exists():
        shutil.rmtree(work / "cases")
    prepare(work)
    run(work, args.image)
    vec = collect(work, args.image)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(vec, indent=2) + "\n")
    print(f"wrote {args.out.relative_to(REPO) if args.out.is_relative_to(REPO) else args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
