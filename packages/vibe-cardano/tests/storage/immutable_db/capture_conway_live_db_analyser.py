"""Capture what Haskell's ImmutableDB validation does to the M7.0.11c live
devnet chain and to each damaged copy of it (:mod:`.conway_live_corpus`).

For every mutation, and for the untouched chain, ``db-analyser`` 11.2.4 (the
pinned ``infra/haskell-oracle`` image) opens a copy with
``--db-validation validate-all-blocks``, which is ``ValidateAllChunks``
(``maybeValidateAll``, Cardano/Tools/DBAnalyser/Run.hs:295-299; Parsers.hs:107-122),
with the integrity check ``const True`` (Run.hs:195-201) and ``--verbose`` so
the ImmutableDB's trace is printed (``mkVerboseTracer``, Run.hs:166, 284-291).
It records the tip line (``ImmutableDB tip: <Point>``, Run.hs:263-264), the
ImmutableDB trace events other than the cache's, and the SHA-256 of every
file left in ``immutable/``: the same capture as the preprod Byron corpus
(``capture_byron_db_analyser.py``), on Conway blocks with transactions.

The cases run in ``--jobs`` containers at once (each limited to
``--memory``), one ``db-analyser`` process per case. Run from the repository
root, with Docker and the pinned image present::

    uv run python packages/vibe-cardano/tests/storage/immutable_db/capture_conway_live_db_analyser.py \\
        --work <empty scratch directory>

It writes ``tests/conformance/vectors/block/devnet-live-validate-all/``:
``validate-all.jsonl.gz`` (one row per case), ``show-slot-block-no.txt`` (the
untouched chain's rows) and ``validate-all.meta.json`` (the image ID, the
command, the input files' SHA-256 and the files it covers).
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):
    # Run as a script: make the test package importable.
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    __package__ = "tests.storage.immutable_db"

from .capture_byron_db_analyser import failure, immutable_events, tip_line  # noqa: E402
from .conway_live_corpus import (  # noqa: E402
    CONFIG,
    FIXTURE_DIR,
    META,
    OUT_DIR,
    REPO,
    ROWS,
    VECTORS,
    digests,
    file_changes,
    fixture_files,
    mutations,
)
from .db_analyser import parse_show_slot_block_no, render  # noqa: E402

_LOOP = """#!/bin/sh
# Shard $1 of $2: every $2-th case directory, starting at the $1-th.
i=0
for d in /cases/*/; do
  if [ $((i % $2)) -eq "$1" ]; then
    id=$(basename "$d")
    db-analyser --db "$d" --config /cfg/configuration.yaml --show-slot-block-no \\
      --db-validation validate-all-blocks --verbose >"/out/$id.stdout" 2>"/out/$id.stderr"
    echo $? >"/out/$id.rc"
  fi
  i=$((i + 1))
done
"""

COMMAND = (
    "db-analyser --db <case> --config <devnet-live-chain/env/configuration.yaml> "
    "--show-slot-block-no --db-validation validate-all-blocks --verbose"
)


def run_cases(
    image: str,
    work: Path,
    cases: list[tuple[str, dict[str, bytes]]],
    jobs: int,
    memory: str,
) -> None:
    """Write every case's ``immutable/`` under ``work/cases`` and run
    db-analyser on each, in ``jobs`` containers at once.
    """
    cases_dir, out_dir = work / "cases", work / "out"
    cases_dir.mkdir(parents=True)
    out_dir.mkdir()
    for case_id, files in cases:
        d = cases_dir / case_id / "immutable"
        d.mkdir(parents=True)
        for file_name, data in files.items():
            (d / file_name).write_bytes(data)
    (work / "loop.sh").write_text(_LOOP)
    mounts = [
        f"{cases_dir}:/cases",
        f"{out_dir}:/out",
        f"{CONFIG.parent}:/cfg:ro",
        f"{work / 'loop.sh'}:/loop.sh:ro",
    ]
    volume_args = [a for m in mounts for a in ("-v", m)]
    procs = [
        subprocess.Popen(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--memory",
                memory,
                "--name",
                f"m7-0-11c-validate-all-{i}",
                *volume_args,
                image,
                "sh",
                "/loop.sh",
                str(i),
                str(jobs),
            ]
        )
        for i in range(jobs)
    ]
    if any(p.wait() != 0 for p in procs):
        raise RuntimeError("a db-analyser container failed")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--work", required=True, type=Path, help="an empty scratch directory")
    ap.add_argument("--image", default=None, help="the oracle image (default: the pinned tag)")
    ap.add_argument("--jobs", type=int, default=2, help="containers run at once")
    ap.add_argument("--memory", default="1g", help="each container's memory limit")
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
    base = fixture_files()
    cases = [("untouched", base)] + [(m.id, m.apply(base)) for m in mutations()]
    if not args.assemble_only:
        run_cases(toolbox.image, work, cases, args.jobs, args.memory)
    base_digests = digests(base)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # gzip with no name and no time in the header, so the bytes depend only on the rows.
    with VECTORS.open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as f:
        for case_id, _files in cases:
            out = work / "out" / case_id
            rc = int(out.with_suffix(".rc").read_text())
            stdout = out.with_suffix(".stdout").read_text()
            stderr = out.with_suffix(".stderr").read_text()
            left = work / "cases" / case_id / "immutable"
            row = {
                "case": case_id,
                "rc": rc,
                "failure": failure(stderr) if rc else None,
                "tip": tip_line(stdout),
                "events": immutable_events(stderr),
                **file_changes(base_digests, {p.name: p.read_bytes() for p in left.iterdir()}),
            }
            f.write((json.dumps(row, sort_keys=True) + "\n").encode())
    untouched = (work / "out" / "untouched.stderr").read_text()
    rows = parse_show_slot_block_no(untouched)
    ROWS.write_text("".join(render(r) + "\n" for r in rows))
    inputs = {
        p.relative_to(REPO).as_posix(): _sha256(p)
        for p in [*sorted(FIXTURE_DIR.iterdir()), *sorted(CONFIG.parent.iterdir())]
        if p.is_file()
    }
    meta = {
        "what": (
            "M7.0.11c: db-analyser validate-all-blocks on the live devnet chain's "
            "ImmutableDB and on each damaged copy of it (conway_live_corpus.py)"
        ),
        "image": toolbox.image,
        "image_id": toolbox.image_id(),
        "target": "cardano-node 11.2.4",
        "command": COMMAND,
        "cases": len(cases),
        "untouched_rows": len(rows),
        "covers": [VECTORS.name, ROWS.name],
        "files_sha256": {VECTORS.name: _sha256(VECTORS), ROWS.name: _sha256(ROWS)},
        "inputs_sha256": inputs,
    }
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"{len(cases)} cases written to {VECTORS}")
    return 0


if __name__ == "__main__":  # pragma: no cover - manual oracle capture
    sys.exit(main())
