"""Capture what cardano-node 11.2.4 itself does with each database of
:mod:`.byron_integrity_cases`: the oracle for Byron ``nodeCheckIntegrity`` on
the storage path (M7.2.7b).

db-analyser cannot decide these cases: it opens the ImmutableDB with the
integrity check ``const True`` (Cardano/Tools/DBAnalyser/Run.hs:195-201;
:mod:`.capture_byron_db_analyser`). The node opens it with the real one,
``nodeCheckIntegrity (configStorage cfg)`` as ``immCheckIntegrity`` and
``volCheckIntegrity`` (ouroboros-consensus-diffusion
Ouroboros/Consensus/Node.hs:869-879), whose Byron entry is
``verifyBlockIntegrity . getByronBlockConfig`` (Byron/Node.hs:333).

For every case, one ``cardano-node run`` (the pinned ``infra/haskell-oracle``
image) opens a copy of the database with the preprod configuration
(``tests/conformance/vectors/node/configs/preprod``) adjusted for an offline
open: ``ConsensusMode`` ``PraosMode`` (as the fixture's sync ran), absolute
genesis paths, and the trace options below (``Stdout MachineFormat``, the
ImmutableDB and VolatileDB events at ``Debug``); an empty topology; no
network (``--network none``); the socket inside the container. The database
has no ``clean`` marker, so the ChainDB opens with ``ValidateAllChunks`` /
``ValidateAll`` (``ensureValidateAll``, Node.hs:516-522). Once the node
traces ``OpenedDB`` it is stopped with ``SIGINT``. Recorded per case: the
SHA-256 of every input file written before the run (``inputs``, so the test
can tell the frozen result belongs to the database it rebuilds), the exit
code, the ImmutableDB and VolatileDB trace events of the open (not the
cache's, not the close's), the tips ``OpenedImmutableDB`` and ``OpenedDB``
report, and the SHA-256 of every file left in ``immutable/`` and
``volatile/``.

Run from the repository root, with Docker and the pinned image present::

    uv run python packages/vibe-cardano/tests/storage/immutable_db/capture_byron_node_integrity.py \\
        --work <empty scratch directory>

It rewrites ``tests/fixtures/haskell-db/preprod/node-integrity.json`` and
``node-integrity.meta.json`` (the image ID and the command).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    # Run as a script: make the test package importable.
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    __package__ = "tests.storage.immutable_db"

from .byron_corpus import PREPROD_CONFIG, PREPROD_DIR  # noqa: E402
from .byron_integrity_cases import PREPROD_NETWORK_MAGIC, cases  # noqa: E402

VECTORS = PREPROD_DIR / "node-integrity.json"
META = PREPROD_DIR / "node-integrity.meta.json"

#: Per case, at most this many half-second polls for ``OpenedDB``.
POLLS = 240

_LOOP = f"""#!/bin/sh
# One cardano-node per case directory, stopped with SIGINT once it has
# opened the ChainDB (or after {POLLS // 2} s).
for d in /cases/*/; do
  id=$(basename "$d")
  cardano-node run --config /cfg/config.json --topology /cfg/topology.json \\
    --database-path "$d/db" --socket-path "/tmp/$id.socket" \\
    --host-addr 127.0.0.1 --port 3001 >"/out/$id.log" 2>&1 &
  pid=$!
  n=0
  while kill -0 $pid 2>/dev/null && ! grep -q '"OpenedDB"' "/out/$id.log" \\
      && [ $n -lt {POLLS} ]; do
    sleep 0.5
    n=$((n + 1))
  done
  sleep 2
  kill -INT $pid 2>/dev/null
  wait $pid
  echo $? >"/out/$id.rc"
done
"""

COMMAND = (
    "cardano-node run --config <preprod config.json, PraosMode, MachineFormat traces> "
    "--topology <empty> --database-path <case>/db --socket-path /tmp/<case>.socket "
    "--host-addr 127.0.0.1 --port 3001 (docker run --network none; SIGINT after OpenedDB)"
)

TRACE_OPTIONS = {
    "": {"backends": ["Stdout MachineFormat"], "detail": "DNormal", "severity": "Notice"},
    "ChainDB": {"detail": "DDetailed", "severity": "Info"},
    "ChainDB.ImmDbEvent": {"detail": "DDetailed", "severity": "Debug"},
    "ChainDB.ImmDbEvent.CacheEvent": {"severity": "Silence"},
    "ChainDB.VolatileDbEvent": {"detail": "DDetailed", "severity": "Debug"},
}


def node_config() -> dict[str, Any]:
    """The preprod configuration with the offline-open changes above."""
    cfg = json.loads(PREPROD_CONFIG.read_text())
    c = cfg["Configuration"]
    c["Consensus"]["ConsensusMode"] = "PraosMode"
    for era in ("Alonzo", "Byron", "Conway", "Shelley"):
        key = f"{era}GenesisFile"
        c["Protocol"][key] = "/genesis/" + c["Protocol"][key]
    c["HermodTracing"]["TraceOptions"] = TRACE_OPTIONS
    return cfg


TOPOLOGY = {"localRoots": [], "publicRoots": [], "useLedgerAfterSlot": -1}


INPUTS = "inputs.json"
"""Per case, the SHA-256 of the input files as written (in ``--work``)."""


def write_cases(work: Path) -> None:
    inputs: dict[str, dict[str, dict[str, str]]] = {}
    for case in cases():
        db = work / "cases" / case.id / "db"
        for sub, files in (("immutable", case.immutable), ("volatile", case.volatile)):
            (db / sub).mkdir(parents=True)
            for file_name, data in files.items():
                (db / sub / file_name).write_bytes(data)
        (db / "protocolMagicId").write_text(str(PREPROD_NETWORK_MAGIC))
        # Hashed from disk, before the node touches them.
        inputs[case.id] = {sub: files_left(db / sub) for sub in ("immutable", "volatile")}
    (work / INPUTS).write_text(json.dumps(inputs, indent=1, sort_keys=True) + "\n")
    (work / "cfg").mkdir()
    (work / "cfg" / "config.json").write_text(json.dumps(node_config(), indent=1) + "\n")
    (work / "cfg" / "topology.json").write_text(json.dumps(TOPOLOGY) + "\n")
    (work / "loop.sh").write_text(_LOOP)
    (work / "out").mkdir()


def run(image: str, work: Path, name: str, memory: str, timeout_s: int) -> None:
    """One container for all cases, bounded by ``timeout`` inside it."""
    mounts = [
        f"{work / 'cases'}:/cases",
        f"{work / 'out'}:/out",
        f"{work / 'cfg'}:/cfg:ro",
        f"{PREPROD_CONFIG.parent}:/genesis:ro",
        f"{work / 'loop.sh'}:/loop.sh:ro",
    ]
    volume_args = [a for m in mounts for a in ("-v", m)]
    cmd = [
        "docker",
        "run",
        "--rm",
        "--init",
        "--network",
        "none",
        "--memory",
        memory,
        "--name",
        name,
        *volume_args,
        image,
        "timeout",
        str(timeout_s),
        "sh",
        "/loop.sh",
    ]
    if subprocess.run(cmd, check=False).returncode != 0:
        raise RuntimeError("the cardano-node container failed or timed out")


_STORE_EVENTS = ("ChainDB.ImmDbEvent.", "ChainDB.VolatileDbEvent.")
_CLOSE_EVENTS = {"ChainDB.ImmDbEvent.DBClosed", "ChainDB.VolatileDbEvent.DBClosed"}


def parse_log(text: str) -> dict[str, Any]:
    """The store events of the open, and the opened tips, from a MachineFormat log."""
    events: list[dict[str, Any]] = []
    imm_tip = tip = None
    # Split on newlines only: a raw hash rendered as Latin-1 (ChunkErrHashMismatch's
    # hashPrevBlock) can hold characters str.splitlines also breaks at.
    for line in text.split("\n"):
        if not line.startswith("{"):
            continue
        rec = json.loads(line)
        ns, data = rec["ns"], rec["data"]
        if ns == "ChainDB.OpenEvent.OpenedImmutableDB":
            imm_tip = data["immtip"]
        elif ns == "ChainDB.OpenEvent.OpenedDB":
            tip = data["tip"]
        elif ns.startswith(_STORE_EVENTS) and ns not in _CLOSE_EVENTS and tip is None:
            events.append({"ns": ns.removeprefix("ChainDB."), "data": data})
    return {"events": events, "opened_immutable_tip": imm_tip, "opened_tip": tip}


def files_left(d: Path) -> dict[str, str]:
    if not d.is_dir():
        return {}
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(d.iterdir())
        if p.is_file()
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--work", required=True, type=Path, help="an empty scratch directory")
    ap.add_argument("--image", default=None, help="the oracle image (default: the pinned tag)")
    ap.add_argument("--name", default="byron-node-integrity", help="the container name")
    ap.add_argument("--memory", default="1g", help="the container's memory limit")
    ap.add_argument("--timeout", type=int, default=900, help="seconds for all cases")
    ap.add_argument(
        "--assemble-only", action="store_true", help="reuse the outputs already in --work"
    )
    args = ap.parse_args(argv)

    from vibe.tools.oracle.toolbox import DockerOracleToolbox

    toolbox = DockerOracleToolbox(image=args.image)
    if not toolbox.is_pinned():
        print(f"{toolbox.image} is not a pinned Haskell oracle image", file=sys.stderr)
        return 2
    work = args.work.resolve()
    if not args.assemble_only:
        write_cases(work)
        run(toolbox.image, work, args.name, args.memory, args.timeout)
    inputs = json.loads((work / INPUTS).read_text())
    rows = []
    for case in cases():
        out = work / "out" / case.id
        db = work / "cases" / case.id / "db"
        rows.append(
            {
                "case": case.id,
                "description": case.description,
                "inputs": inputs[case.id],
                "rc": int(out.with_suffix(".rc").read_text()),
                **parse_log(out.with_suffix(".log").read_text()),
                "immutable": files_left(db / "immutable"),
                "volatile": files_left(db / "volatile"),
            }
        )
    VECTORS.write_text(json.dumps(rows, indent=1, sort_keys=True) + "\n")
    meta = {
        "image": toolbox.image,
        "image_id": toolbox.image_id(),
        "command": COMMAND,
        "trace_options": TRACE_OPTIONS,
    }
    META.write_text(json.dumps(meta, indent=2) + "\n")
    print(f"{len(rows)} cases written to {VECTORS}")
    return 0


if __name__ == "__main__":  # pragma: no cover - manual oracle capture
    sys.exit(main())
