"""Capture what Haskell's ImmutableDB validation does to each corrupted copy of
the preprod Byron chunks (:mod:`.byron_corpus`).

For every mutation, and for the untouched chunks, ``db-analyser`` 11.2.4 (the
pinned ``infra/haskell-oracle`` image) opens a copy with
``--db-validation validate-all-blocks``, which is ``ValidateAllChunks``
(``maybeValidateAll``, Cardano/Tools/DBAnalyser/Run.hs:295-299; Parsers.hs:107-122),
with the integrity check ``const True`` (Run.hs:195-201) and ``--verbose`` so
the ImmutableDB's trace is printed (``mkVerboseTracer``, Run.hs:166, 284-291).
It records the tip line (``ImmutableDB tip: <Point>``, Run.hs:263-264), the
ImmutableDB trace events other than the cache's, and the SHA-256 of every
file left in ``immutable/``.

The cases run in ``--jobs`` containers at once, one ``db-analyser`` process
per case. Run from the
repository root, with Docker and the pinned image present::

    uv run python packages/vibe-cardano/tests/storage/immutable_db/capture_byron_db_analyser.py \\
        --work <empty scratch directory>

It rewrites ``tests/fixtures/haskell-db/preprod/db-analyser-validate-all.jsonl.gz``,
``db-analyser-validate-all.meta.json`` (the image ID and the command) and
``db-analyser-show-slot-block-no.txt`` (the untouched copy's rows).
"""

from __future__ import annotations

import argparse
import gzip
import json
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):
    # Run as a script: make the test package importable.
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    __package__ = "tests.storage.immutable_db"

from .byron_corpus import (  # noqa: E402
    META,
    PREPROD_CONFIG,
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
    db-analyser --db "$d" --config /cfg/config.json --show-slot-block-no \\
      --db-validation validate-all-blocks --verbose >"/out/$id.stdout" 2>"/out/$id.stderr"
    echo $? >"/out/$id.rc"
  fi
  i=$((i + 1))
done
"""

COMMAND = (
    "db-analyser --db <case> --config <preprod config.json> --show-slot-block-no "
    "--db-validation validate-all-blocks --verbose"
)


def immutable_events(stderr: str) -> list[str]:
    """The ``TraceImmutableDBEvent`` lines, without the timestamp prefix and
    without the cache's events.
    """
    out = []
    for line in stderr.splitlines():
        _, sep, event = line.partition("] TraceImmutableDBEvent ")
        if sep and "TraceCacheEvent" not in event:
            out.append(event.strip())
    return out


def tip_line(stdout: str) -> str | None:
    """The ``ImmutableDB tip:`` line, ``None`` if db-analyser stopped before it."""
    for line in stdout.splitlines():
        if line.startswith("ImmutableDB tip: "):
            return line.removeprefix("ImmutableDB tip: ")
    return None


def failure(stderr: str) -> str | None:
    """The ``db-analyser: <exception>`` line, without its call stack."""
    for line in stderr.splitlines():
        if line.startswith("db-analyser: "):
            return line.removeprefix("db-analyser: ").split(", fsErrorStack")[0]
    return None


def run_cases(
    image: str, work: Path, cases: list[tuple[str, dict[str, bytes]]], jobs: int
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
        f"{PREPROD_CONFIG.parent}:/cfg:ro",
        f"{work / 'loop.sh'}:/loop.sh:ro",
    ]
    volume_args = [a for m in mounts for a in ("-v", m)]
    procs = [
        subprocess.Popen(
            ["docker", "run", "--rm", *volume_args, image, "sh", "/loop.sh", str(i), str(jobs)]
        )
        for i in range(jobs)
    ]
    if any(p.wait() != 0 for p in procs):
        raise RuntimeError("a db-analyser container failed")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--work", required=True, type=Path, help="an empty scratch directory")
    ap.add_argument("--image", default=None, help="the oracle image (default: the pinned tag)")
    ap.add_argument("--jobs", type=int, default=4, help="containers run at once")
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
        run_cases(toolbox.image, work, cases, args.jobs)
    base_digests = digests(base)
    # gzip with no name and no time in the header, so the bytes depend only on the rows.
    with VECTORS.open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as f:
        for case_id, _files in cases:
            out = work / "out" / case_id
            rc = int(out.with_suffix(".rc").read_text())
            stdout = out.with_suffix(".stdout").read_text()
            stderr = out.with_suffix(".stderr").read_text()
            left = work / "cases" / case_id / "immutable"
            # A non-zero exit comes after the open, so the repair and its trace
            # are complete: ``--show-slot-block-no`` then streams a DB whose
            # repaired tip has the slot of a later chunk, which was removed.
            row = {
                "case": case_id,
                "rc": rc,
                "failure": failure(stderr) if rc else None,
                "tip": tip_line(stdout),
                "events": immutable_events(stderr),
                **file_changes(base_digests, {p.name: p.read_bytes() for p in left.iterdir()}),
            }
            f.write((json.dumps(row, sort_keys=True) + "\n").encode())
    # The untouched copy's ``--show-slot-block-no`` rows: Haskell's block
    # number, slot and hash of every block, as db_analyser.py parses them.
    untouched = (work / "out" / "untouched.stderr").read_text()
    ROWS.write_text("".join(render(r) + "\n" for r in parse_show_slot_block_no(untouched)))
    meta = {"image": toolbox.image, "image_id": toolbox.image_id(), "command": COMMAND}
    META.write_text(json.dumps(meta, indent=2) + "\n")
    print(f"{len(cases)} cases written to {VECTORS}")
    return 0


if __name__ == "__main__":  # pragma: no cover - manual oracle capture
    sys.exit(main())
