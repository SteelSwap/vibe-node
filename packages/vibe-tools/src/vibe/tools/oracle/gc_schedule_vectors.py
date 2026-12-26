"""Freeze Haskell's own GC schedule test as JSONL vectors (m7.6.7a, storage-model traces pass 4).

The ``storage-traces`` image built at the ``11.2.4-m767a`` tag
(``infra/ledger-oracle/Dockerfile``, target ``storage-traces``; README.md
"Storage-model traces, pass 4: the GC schedule") compiles ouroboros-consensus
5.5.0.0's ``Test.Ouroboros.Storage.ChainDB.GcSchedule`` (storage-test)
unchanged but for its export list. For case ``i`` it draws Haskell's own
``TestSetup`` (``mkTestSetup`` with ``arbitrary``: ``10 * size`` blocks,
block ``n`` in slot ``n`` arriving at ``n`` seconds, ``gcDelay`` from 0 to
100 s, ``gcInterval`` from 1 to 120 s) from seed ``seed0 + i`` at size
``i mod sizes`` and writes:

* ``impl_queues`` and ``impl_gcs``: ``runGcSchedule`` (GcSchedule.hs:353-397),
  which runs the library's real ``newGcSchedule``, ``scheduleGC``,
  ``gcScheduleRunner`` and ``dumpGcSchedule`` (Background.hs:564-662) in
  io-sim: the queue after each block (head first, ``[time, slot]``) and every
  GC performed (newest first, ``[slot, time]``), times in picoseconds;
* ``model``: the test's model after each block (``GcStateSummary``,
  :253-316) as ``[now, queue length, overlap, unnecessary overlap]``, and
  ``model_gcs`` (``processQueueToEnd``);
* ``properties``: QuickCheck's verdict on the case for ``prop_queueLength``,
  ``prop_overlap``, ``prop_unnecessaryOverlap`` and ``prop_model_vs_impl``
  (:76-142): ``holds``, ``discarded`` (``prop_queueLength``'s
  ``testDelay >= testInterval ==>``) or ``fails``.

The replay is ``packages/vibe-cardano/tests/storage/chain_db/test_gc_schedule.py``:
vibe's GC schedule, on a simulated clock, must give the same queues and the
same GCs at the same times.

Usage (needs the pinned ``vibe-node/storage-traces:11.2.4-m767a`` image)::

    python -m vibe.tools.oracle.gc_schedule_vectors           # write the vectors
    python -m vibe.tools.oracle.gc_schedule_vectors --check   # regenerate, compare bytes
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from vibe.tools.oracle.ledger import image_id
from vibe.tools.oracle.toolbox import ImagePin

__all__ = [
    "CASES_PER_FILE",
    "COUNT",
    "DEFAULT_IMAGE",
    "HASKELL_MODULES",
    "META_PATH",
    "OUT_DIR",
    "PINNED_IMAGES",
    "SEED0",
    "SIZES",
    "files",
    "is_pinned",
    "load",
    "main",
]

REPO = Path(__file__).resolve().parents[6]
OUT_DIR = REPO / "tests/conformance/vectors/storage/gc-schedule"
META_PATH = OUT_DIR / "gc-schedule.meta.json"
DEFAULT_IMAGE = "vibe-node/storage-traces:11.2.4-m767a"
ALLOW_UNPINNED_ENV = "VIBE_STORAGE_TRACES_ALLOW_UNPINNED"

PINNED_IMAGES: tuple[ImagePin, ...] = (
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:4625dfafc5d8b7737b21a200724139187c695f2f55aba4d546d269854f3459ee",
        config_digest="sha256:d15826f67068ecb023b12b751822f566e48169017d8faedb1877e648697cbf27",
    ),
)
"""Builds of ``infra/ledger-oracle/Dockerfile`` (target ``storage-traces``) with pass 4.

``manifest_digest`` is the image ID under Docker's containerd image store,
``config_digest`` under the classic store. README.md, "Storage-model traces,
pass 4", records the same IDs and the build command. The pass 1 and 2 image
(``vibe-node/storage-traces:11.2.4``, :data:`vibe.tools.oracle.storage_traces.PINNED_IMAGES`)
is a different build and keeps its pin.
"""

#: ouroboros-consensus commit of the 5.5.0.0 release (vendor/pins.toml).
CONSENSUS_COMMIT = "88ae3dbc203891130b77247d9efd0f5606da1533"

#: The test module the image compiles and the library module it runs, with
#: their SHA-256 (path under vendor/ouroboros-consensus and in the 5.5.0.0
#: tarball). The Dockerfile checks the tarball's copies; the replay test
#: checks the vendored ones.
HASKELL_MODULES: dict[str, str] = {
    "ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ChainDB/GcSchedule.hs": (
        "ff18518c71cf31b76755a64605e1e16bfa4e7d6c0c230f6c63f365816e0e78f3"
    ),
    "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Background.hs": (
        "7d8616901bc6df82ed1e300e83585dad2998f5055ac1e1d8adf7f8286b2478f3"
    ),
}

SEED0 = 20_261_225
COUNT = 100
SIZES = 100
#: Cases ``[i * CASES_PER_FILE, (i + 1) * CASES_PER_FILE)`` go to part file ``i``.
CASES_PER_FILE = 25

JSON_FORM = {
    "time": "int: picoseconds since the simulation's start (diffTimeToPicoseconds)",
    "blocks": "[[slot, arrival time]] (Block n: slot n, arrival n s; GcSchedule.hs:148-156)",
    "impl_queues": (
        "per block, the real GcSchedule's queue after it (dumpGcSchedule, head first) "
        "as [[scheduledGcTime, scheduledGcSlot]]"
    ),
    "impl_gcs": "every GC the real gcScheduleRunner ran, newest first, as [[slot, time]]",
    "model": "per block, the model's GcStateSummary as [now, queue length, overlap, unnecessary]",
    "model_queues_equal_impl": "prop_model_vs_impl's first conjunct (the queues agree)",
    "model_gcs": "the model's processQueueToEnd, newest first, as [[slot, time]]",
    "properties": "QuickCheck's verdict: holds, discarded or fails",
}


def is_pinned(iid: str | None) -> bool:
    """True if ``iid`` is one of :data:`PINNED_IMAGES` (either store's ID)."""
    return iid is not None and any(
        iid in (p.manifest_digest, p.config_digest) for p in PINNED_IMAGES
    )


def _docker(iid: str, *args: str) -> bytes:
    proc = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", iid, *args],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"storage-traces {' '.join(args)} failed: {proc.stderr.decode()}")
    return proc.stdout


def files() -> list[Path]:
    """The part files on disk."""
    return sorted(OUT_DIR.glob("gc-schedule_*.jsonl"))


def load(data: bytes) -> list[dict[str, Any]]:
    """The cases of one part file."""
    return [json.loads(line) for line in data.splitlines()]


def _coverage(cases: list[dict[str, Any]]) -> dict[str, Any]:
    verdicts: Counter[str] = Counter()
    for c in cases:
        for name, v in c["properties"].items():
            verdicts[f"{name} {v}"] += 1
    return {
        "cases": len(cases),
        "blocks": sum(c["num_blocks"] for c in cases),
        "gcs": sum(len(c["impl_gcs"]) for c in cases),
        "zero_delay": sum(c["delay"] == 0 for c in cases),
        "delay_ge_interval": sum(c["delay"] >= c["interval"] for c in cases),
        "interval_divides_delay": sum(
            c["delay"] >= c["interval"] and c["delay"] % c["interval"] == 0 for c in cases
        ),
        "batched": sum(
            any(len(q) > 1 for q in c["impl_queues"]) or len(c["impl_gcs"]) < c["num_blocks"]
            for c in cases
            if c["num_blocks"]
        ),
        "verdicts": dict(sorted(verdicts.items())),
    }


def _meta(
    cases: list[dict[str, Any]], out: dict[str, bytes], iid: str, version: dict[str, Any]
) -> str:
    meta = {
        "exporter": {
            "image": DEFAULT_IMAGE,
            "image_id": iid,
            "dockerfile": "infra/ledger-oracle/Dockerfile (target storage-traces)",
            "compiler": version["compiler"],
            "packages": version["packages"],
            "freeze": "infra/ledger-oracle/cabal.project.freeze (cardano-node 11.2.4)",
            "command": ["gc-schedule", str(SEED0), str(COUNT), str(SIZES)],
        },
        "haskell": {
            "target": "cardano-node 11.2.4",
            "package": "ouroboros-consensus-5.5.0.0",
            "ouroboros_consensus_commit": CONSENSUS_COMMIT,
            "modules": HASKELL_MODULES,
            "generator": "arbitrary :: Gen TestSetup (GcSchedule.hs:430-458)",
            "impl": "runGcSchedule (GcSchedule.hs:353-397) in io-sim's runSimOrThrow",
            "model": "computeTrace / processQueueToEnd (GcSchedule.hs:228-351)",
        },
        "generation": {
            "seed0": SEED0,
            "count": COUNT,
            "sizes": SIZES,
            "rule": "case i (from 0): unGen arbitrary (mkQCGen (seed0 + i)) (i mod sizes)",
            "part_files": f"case i goes to part i // {CASES_PER_FILE}",
        },
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(out.items())},
        "coverage": _coverage(cases),
        "json_form": JSON_FORM,
        "replay": "packages/vibe-cardano/tests/storage/chain_db/test_gc_schedule.py",
        "regenerate": "python -m vibe.tools.oracle.gc_schedule_vectors",
    }
    return json.dumps(meta, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="regenerate and compare with the files")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    args = p.parse_args(argv)

    iid = image_id(args.image)
    if iid is None:
        print(f"{args.image} is not built (infra/ledger-oracle/README.md)", file=sys.stderr)
        return 2
    pinned = is_pinned(iid)
    if not pinned and os.environ.get(ALLOW_UNPINNED_ENV) != "1":
        print(f"{args.image} is {iid}, not a pinned build; nothing is run", file=sys.stderr)
        return 2
    version = json.loads(_docker(iid, "version", "--json", "gc-schedule"))
    lines = _docker(iid, "gc-schedule", str(SEED0), str(COUNT), str(SIZES)).splitlines(
        keepends=True
    )
    assert len(lines) == COUNT, len(lines)
    cases = [json.loads(line) for line in lines]
    out: dict[str, bytes] = {}
    for i, line in enumerate(lines):
        name = f"gc-schedule_{i // CASES_PER_FILE:02d}.jsonl"
        out[name] = out.get(name, b"") + line
    meta = _meta(cases, out, iid, version)
    if args.check:
        have = {f.name: f.read_bytes() for f in files()}
        same = have == out and META_PATH.exists() and META_PATH.read_text() == meta
        print(f"gc-schedule: {len(cases)} cases; " + ("identical" if same else "DIFFERENT"))
        return 0 if same else 1
    if not pinned:
        print("gc-schedule: unpinned image, not written", file=sys.stderr)
        return 2
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for f in files():
        if f.name not in out:
            f.unlink()
    for name, data in out.items():
        (OUT_DIR / name).write_bytes(data)
    META_PATH.write_text(meta)
    print(f"gc-schedule: {len(cases)} cases written to {OUT_DIR.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
