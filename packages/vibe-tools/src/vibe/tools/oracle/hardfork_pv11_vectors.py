"""The devnet PV 10 to 11 hard fork's boundaries, ticked through the 11.2.4 ledger (M7.4.23).

Module M7.0.12's scenario (infra/devnet/scripts/hardfork_pv11.sh, VNODE-689): two
Haskell 11.2.4 nodes elect a committee, propose a ``HardForkInitiation`` to protocol
version 11.0, vote on it with their DReps, pools and the committee, ratify it at one
epoch boundary and enact it at the next (Conway Rules/Epoch.hs:300-319, 371-376 of
cardano-ledger 8af7a3a9). The store step (``hardfork_pv11_store.py``) keeps the
ImmutableDB and ``db-analyser --store-ledger`` snapshots around both boundaries.

``--adopt DIR`` copies that run's output into
tests/conformance/vectors/ledger/hardfork-pv11/: ``chain/`` (the genesis and
configuration files, the snapshots, the ImmutableDB and ``chain.json``) and ``run/``
(the nodes' own answers at each step: gov state, protocol parameters, committee state,
DRep stake, the thresholds, the CLI help and every command line; no key, no log). No
oracle is needed.

``--replay`` freezes the replay segments (:data:`SEGMENTS`) with
``vibe.tools.oracle.replay_vectors --inputs-only`` into ``replay/<segment>/``: each
segment's blocks (slot, hash, transaction count from the ImmutableDB) and its
inputs' SHA-256, no oracle. Haskell's state at each segment's end is db-analyser's
own snapshot there (the pinned toolbox's ``--store-ledger``), and the vibe test
(tests/conformance/differential/block/test_preview_replay.py, "The PV 10 to 11 hard
fork") replays every block of the segment and compares its ``state`` and ``tables``
files with that snapshot's, byte for byte. ``whole`` runs from ``start`` (the last
block before the committee epoch) through every governance transaction and all three
boundaries to the first block of PV 11; ``ratify`` and ``enact`` are the two boundaries
alone (the last block of the epoch before, the first block after).

``--freeze`` ticks each boundary's ``before`` snapshot to the boundary's first slot
with the ledger oracle (``tick``: ``applyChainTick``, TICK then NEWEPOCH, EPOCH and,
at the enacting boundary, HARDFORK, HardFork.hs:66-118) and freezes both
``NewEpochState`` encodings and the new ``nesPd``, as epoch_boundary_vectors does;
it needs a pinned ledger-oracle image on the machine that runs it. The ``early``
snapshots of the 2000-slot epochs cannot be ticked that far: a tick past the safe
zone (3k/f = 300 slots, rounded up to an epoch boundary) fails with ``PastHorizon``
in Haskell.

Usage::

    python -m vibe.tools.oracle.hardfork_pv11_vectors --adopt DIR --toolbox-image-id ID
    python -m vibe.tools.oracle.hardfork_pv11_vectors --replay   # no oracle
    python -m vibe.tools.oracle.hardfork_pv11_vectors --replay --check
    python -m vibe.tools.oracle.hardfork_pv11_vectors --freeze   # needs the pinned oracle
    python -m vibe.tools.oracle.hardfork_pv11_vectors --check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from vibe.tools.oracle.epoch_boundary_vectors import GENESIS, LEDGER, REPO

VECTORS = LEDGER / "hardfork-pv11"
CHAIN = VECTORS / "chain"
RUN = VECTORS / "run"
REPLAY = VECTORS / "replay"
META = VECTORS / "meta.json"
FIXTURE = "hardfork-pv11/chain"
#: The run's own answers kept in ``run/`` (hardfork_pv11.sh's output names).
RUN_FILES = ("result.json", "facts.json", "thresholds.json", "devnet.json", "cli-commands.txt")
RUN_PREFIXES = (
    "gov-state.",
    "protocol-parameters.",
    "committee-state.",
    "drep-stake-distribution.",
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree_sha256(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): _sha256(p) for p in sorted(root.rglob("*")) if p.is_file()}


def chain() -> dict[str, Any]:
    return json.loads((CHAIN / "chain.json").read_text())


def cases() -> list[dict[str, Any]]:
    """Each boundary's ``before`` snapshot, ticked to the boundary's first slot."""
    return [
        {
            "name": f"{c['boundary']}-before",
            "fixture": FIXTURE,
            **{k: c[k] for k in ("boundary", "epoch", "tip_slot", "snapshot", "tick_slot")},
        }
        for c in chain()["cases"]
        if c["role"] == "before"
    ]


#: The replay segments: name -> (start, end), each a ``chain.json`` snapshot named
#: ``"start"`` or ``"<boundary>-<role>"``.
SEGMENTS = {
    "whole": ("start", "enact-after"),
    "ratify": ("ratify-before", "ratify-after"),
    "enact": ("enact-before", "enact-after"),
}


def snapshot_of(name: str) -> dict[str, Any]:
    """The ``chain.json`` entry ``name`` (``start`` or ``<boundary>-<role>``)."""
    ch = chain()
    if name == "start":
        return ch["start"]
    boundary, role = name.split("-")
    return next(c for c in ch["cases"] if (c["boundary"], c["role"]) == (boundary, role))


def replay_args(segment: str) -> list[str]:
    """``replay_vectors`` arguments for ``segment`` (repository-relative paths)."""
    a, b = (snapshot_of(n) for n in SEGMENTS[segment])
    c = CHAIN.relative_to(REPO)
    return [
        "--snapshot", f"{c}/snapshot/{a['snapshot']}",
        "--immutable", f"{c}/immutable",
        "--config", f"{c}/env/configuration.yaml",
        "--end-slot", str(b["tip_slot"]),
        "--end-snapshot", f"{c}/snapshot/{b['snapshot']}",
        "--out", f"{REPLAY.relative_to(REPO)}/{segment}",
        "--inputs-only",
    ]  # fmt: skip


def _stamp(out: Path) -> None:
    """Name the Haskell build of the segment's end state in its meta: db-analyser's
    ``--store-ledger`` from the pinned toolbox the run used (``meta.json``'s
    ``devnet.toolbox_image_id``); ``replay_vectors --inputs-only`` names no image.
    """
    from vibe.tools.oracle.replay_vectors import META as REPLAY_META

    path = out / REPLAY_META
    meta = json.loads(path.read_text())
    meta["haskell"] = {
        "end_state": "db-analyser --store-ledger (hardfork_pv11_store.py)",
        "toolbox_image_id": json.loads(META.read_text())["devnet"]["toolbox_image_id"],
    }
    path.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")


def freeze_replay(check: bool) -> int:
    """``replay_vectors --inputs-only`` for every segment; with ``check``, into a scratch
    directory, compared byte for byte with ``replay/``.
    """
    import os
    import tempfile

    from vibe.tools.oracle import replay_vectors

    bad = []
    cwd = os.getcwd()
    os.chdir(REPO)
    try:
        for seg in SEGMENTS:
            args = replay_args(seg)
            if not check:
                replay_vectors.main(args)
                _stamp(REPLAY / seg)
                continue
            with tempfile.TemporaryDirectory() as tmp:
                out = REPLAY / seg
                args[args.index("--out") + 1] = tmp
                replay_vectors.main(args)
                _stamp(Path(tmp))
                for f in sorted(Path(tmp).iterdir()):
                    if (
                        not (out / f.name).exists()
                        or (out / f.name).read_bytes() != f.read_bytes()
                    ):
                        bad.append(f"{seg}/{f.name}")
    finally:
        os.chdir(cwd)
    if bad:
        print("differ:", *bad, sep="\n  ")
        return 1
    if check:
        print(f"{len(SEGMENTS)} segments: every file agrees")
    return 0


def adopt(src: Path, toolbox_image_id: str) -> None:
    """Copy hardfork_pv11.sh's output directory ``src`` into :data:`VECTORS`."""
    result = json.loads((src / "result.json").read_text())
    if not result.get("ok"):
        raise SystemExit(f"{src} is not a passing run: {result.get('reason')}")
    shutil.rmtree(CHAIN, ignore_errors=True)
    shutil.rmtree(RUN, ignore_errors=True)
    (CHAIN / "env").mkdir(parents=True)
    for name in GENESIS:
        shutil.copy2(src / "env" / name, CHAIN / "env" / name)
    shutil.copytree(src / "snapshot", CHAIN / "snapshot")
    shutil.copytree(src / "chain-db" / "immutable", CHAIN / "immutable")
    shutil.copy2(src / "chain.json", CHAIN / "chain.json")
    RUN.mkdir(parents=True)
    for f in sorted(src.iterdir()):
        if f.is_file() and (f.name in RUN_FILES or f.name.startswith(RUN_PREFIXES)):
            shutil.copy2(f, RUN / f.name)
    shutil.copytree(src / "cli-help", RUN / "cli-help")
    meta = json.loads(META.read_text()) if META.exists() else {}
    meta["devnet"] = {
        "producer": "infra/devnet/scripts/hardfork_pv11.sh (two cardano-node 11.2.4 nodes)",
        # the pinned toolbox image the nodes and db-analyser ran from
        "toolbox_image_id": toolbox_image_id,
        "chain_sha256": _tree_sha256(CHAIN),
        "run_sha256": _tree_sha256(RUN),
        # The files this record vouches for, by path from it (the evidence gate, m7.0.15b).
        "covers": sorted(
            [f"{CHAIN.name}/{f}" for f in _tree_sha256(CHAIN)]
            + [f"{RUN.name}/{f}" for f in _tree_sha256(RUN)]
        ),
    }
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")


def compute() -> tuple[dict[str, dict[str, bytes]], str, object]:
    from vibe.tools.oracle.epoch_boundary_vectors import _compute

    return _compute(cases())


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group()
    g.add_argument("--adopt", type=Path, help="copy hardfork_pv11.sh's output directory")
    g.add_argument("--freeze", action="store_true", help="tick each case, freeze the answers")
    g.add_argument("--replay", action="store_true", help="freeze the replay segments (no oracle)")
    p.add_argument("--check", action="store_true", help="recompute and compare with the vectors")
    p.add_argument("--toolbox-image-id", help="with --adopt: the toolbox image the run used")
    args = p.parse_args(argv)
    if args.adopt:
        if not args.toolbox_image_id:
            p.error("--adopt needs --toolbox-image-id")
        adopt(args.adopt, args.toolbox_image_id)
        print(f"adopted {args.adopt.name} into {VECTORS.relative_to(REPO)}")
        return 0
    if args.replay:
        return freeze_replay(args.check)
    if not (args.freeze or args.check):
        p.error("one of --adopt, --freeze, --replay or --check is required")
    got, iid, target = compute()
    if args.check:
        bad = [
            f"{name}/{f}"
            for name, files in got.items()
            for f, data in files.items()
            if not (VECTORS / name / f).exists() or (VECTORS / name / f).read_bytes() != data
        ]
        meta = json.loads(META.read_text())
        print(f"{len(got)} cases; image {iid} (frozen with {meta['oracle']['image_id']})")
        if bad:
            print("differ:", *bad, sep="\n  ")
            return 1
        print("every vector agrees")
        return 0
    for name, files in got.items():
        d = VECTORS / name
        d.mkdir(parents=True, exist_ok=True)
        for f, data in files.items():
            (d / f).write_bytes(data)
    meta = json.loads(META.read_text())
    # The record names each frozen file (the evidence gate covers only named files, m7.0.15b).
    covers = sorted(f"{name}/{f}" for name, files in got.items() for f in files)
    meta["oracle"] = {"covers": covers, "image_id": iid, "target": target}
    meta["check"] = "python -m vibe.tools.oracle.hardfork_pv11_vectors --check"
    meta["replay"] = "python -m vibe.tools.oracle.hardfork_pv11_vectors --replay --check"
    meta["cases"] = [
        {**c, "sha256": {f: hashlib.sha256(b).hexdigest() for f, b in got[c["name"]].items()}}
        for c in cases()
    ]
    meta["sources_sha256"] = _sha256(Path(__file__))
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"froze {len(got)} cases into {VECTORS.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
