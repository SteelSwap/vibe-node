"""The bad-tag gov-state snapshots of M7.4.3b, and Haskell's answers to them.

Stdlib only: it runs on the devnet host, from gov_set_tag_mutants_devnet.sh.

``make WORK`` writes ``WORK/env`` (the committed devnet env) and one db-analyser
database per case under ``WORK/cases``: ``control`` (the committed snapshot
1349_db-analyser unchanged) and ``tag259-<offset>`` (its ``state`` with the set
tag 258 at that offset retagged 259). The offsets and the bytes checked around
them are the ones test_sqlite_restore.py's ``_tag_259_state`` uses.

``collect OUT IMAGE_ID`` reads each case's db-analyser output and exit code from
OUT and writes ``OUT/results.json``.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
FIXTURE = REPO / "tests/conformance/vectors/ledger/devnet-conway"
SNAPSHOT = FIXTURE / "snapshot/1349_db-analyser"
SLOT = 1349

#: The three ``drepDelegs`` sets of the completed pulser's ``psDRepState`` and the
#: ``rsExpired`` set of its ``RatifyState``, as in test_sqlite_restore.GOV_SET_TAGS.
OFFSETS = (5466, 5544, 5622, 9424)


def mutant(state: bytes, i: int) -> bytes:
    """``state`` with the set tag at ``i`` (``d9 01 02``) retagged 259."""
    if i == 9424:
        if state[i : i + 5] != bytes.fromhex("d9010280f4"):
            raise SystemExit(f"offset {i}: not rsExpired then rsDelayed")
    elif state[i - 10 : i + 8] != bytes.fromhex("841903e8801a000f4240d90102818200581c"):
        raise SystemExit(f"offset {i}: not a drepDelegs set")
    return state[: i + 2] + b"\x03" + state[i + 3 :]


def make(work: Path) -> None:
    shutil.copytree(FIXTURE / "env", work / "env")
    state = (SNAPSHOT / "state").read_bytes()
    cases = {"control": state} | {f"tag259-{i}": mutant(state, i) for i in OFFSETS}
    for name, body in cases.items():
        snap = work / "cases" / name / "ledger" / f"{SLOT}_db-analyser"
        snap.mkdir(parents=True)
        for f in ("meta", "tables"):
            shutil.copyfile(SNAPSHOT / f, snap / f)
        (snap / "state").write_bytes(body)
    print(f"gov_tag_mutants: {len(cases)} cases in {work / 'cases'}")


def collect(out: Path, image_id: str) -> None:
    rows = []
    for rc in sorted(out.glob("*.rc")):
        name = rc.stem
        text = (out / f"{name}.txt").read_text(errors="replace")
        lines = [
            ln.strip()
            for ln in text.splitlines()
            if "napshot" in ln or "Deserialise" in ln or "tag 25" in ln
        ]
        rows.append(
            {
                "case": name,
                "offset": None if name == "control" else int(name.split("-")[1]),
                "exit": int(rc.read_text().strip()),
                "snapshot_lines": lines,
            }
        )
    meta = {
        "module": "m7.4.3b",
        "image_id": image_id,
        "source": str(SNAPSHOT.relative_to(REPO)),
        "command": "db-analyser --db CASE --config env/configuration.yaml --in-mem "
        "--verbose --analyse-from 1349 --count-blocks",
        "cases": rows,
    }
    (out / "results.json").write_text(json.dumps(meta, indent=1) + "\n")


if __name__ == "__main__":
    if sys.argv[1:2] == ["make"] and len(sys.argv) == 3:
        make(Path(sys.argv[2]))
    elif sys.argv[1:2] == ["collect"] and len(sys.argv) == 4:
        collect(Path(sys.argv[2]), sys.argv[3])
    else:
        raise SystemExit("usage: gov_set_tag_mutants.py make WORK | collect OUT IMAGE_ID")
