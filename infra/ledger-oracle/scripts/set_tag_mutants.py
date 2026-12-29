"""Snapshots with one set tag retagged, and Haskell's answer to each (M7.4.3b).

Stdlib only: it runs on the devnet host, from set_tag_mutants_devnet.sh.

The source is a committed devnet chain whose ImmutableDB is committed too, so
db-analyser can start from its snapshot: ``tests/conformance/vectors/block/
devnet-conway-tx-chain`` and its snapshot ``1462_db-analyser`` (both written by
cardano-node 11.2.4). Every CBOR set in a NewEpochState is read with
``allowTag 258`` (cardano-ledger-binary Decoding/Decoder.hs:1338-1345), the
Conway gov state's included since M7.4.3b types it at load. Each case retags the
tag-258 head ``d9 01 02`` at one offset of the snapshot's ``state`` to 259: every
occurrence of those three bytes, so the set is not chosen by our own decoder
(an occurrence inside a byte string only changes the bytes there).

``make WORK`` writes ``WORK/env`` and one db-analyser database per case under
``WORK/cases`` (``control``, the snapshot unchanged, and ``tag259-<offset>``),
each with the chain's ImmutableDB and the snapshot under ``ledger/``.

``collect OUT IMAGE_ID`` reads each case's db-analyser output and exit code from
OUT and writes ``OUT/results.json``.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
CHAIN = REPO / "tests/conformance/vectors/block/devnet-conway-tx-chain"
SLOT = 1462
SNAPSHOT = CHAIN / f"snapshot/{SLOT}_db-analyser"
SET_TAG = bytes.fromhex("d90102")


def offsets(state: bytes) -> list[int]:
    """Every offset of ``d9 01 02`` in ``state``."""
    found, i = [], state.find(SET_TAG)
    while i >= 0:
        found.append(i)
        i = state.find(SET_TAG, i + 1)
    return found


def mutant(state: bytes, i: int) -> bytes:
    """``state`` with the tag-258 head at ``i`` retagged 259."""
    assert state[i : i + 3] == SET_TAG
    return state[: i + 2] + b"\x03" + state[i + 3 :]


def make(work: Path) -> None:
    shutil.copytree(CHAIN / "env", work / "env")
    state = (SNAPSHOT / "state").read_bytes()
    cases = {"control": state} | {f"tag259-{i}": mutant(state, i) for i in offsets(state)}
    for name, body in cases.items():
        db = work / "cases" / name
        shutil.copytree(CHAIN / "immutable", db / "immutable")
        snap = db / "ledger" / f"{SLOT}_db-analyser"
        snap.mkdir(parents=True)
        for f in ("meta", "tables"):
            shutil.copyfile(SNAPSHOT / f, snap / f)
        (snap / "state").write_bytes(body)
    print(f"set_tag_mutants: {len(cases)} cases in {work / 'cases'}")


def collect(out: Path, image_id: str) -> None:
    rows = []
    for rc in sorted(out.glob("*.rc")):
        name = rc.stem
        text = (out / f"{name}.txt").read_text(errors="replace")
        rows.append(
            {
                "case": name,
                "offset": None if name == "control" else int(name.split("-")[1]),
                "exit": int(rc.read_text().strip()),
                "lines": [
                    ln.rstrip() for ln in text.splitlines() if "TraceImmutableDBEvent" not in ln
                ],
            }
        )
    rows.sort(key=lambda r: -1 if r["offset"] is None else r["offset"])
    meta = {
        "module": "m7.4.3b",
        "image_id": image_id,
        "chain": str(CHAIN.relative_to(REPO)),
        "snapshot": SNAPSHOT.name,
        "command": "db-analyser --db CASE --config env/configuration.yaml --in-mem "
        f"--verbose --analyse-from {SLOT} --trace-ledger --num-blocks-to-process 1",
        "cases": rows,
    }
    (out / "results.json").write_text(json.dumps(meta, indent=1) + "\n")


if __name__ == "__main__":
    if sys.argv[1:2] == ["make"] and len(sys.argv) == 3:
        make(Path(sys.argv[2]))
    elif sys.argv[1:2] == ["collect"] and len(sys.argv) == 4:
        collect(Path(sys.argv[2]), sys.argv[3])
    else:
        raise SystemExit("usage: set_tag_mutants.py make WORK | collect OUT IMAGE_ID")
