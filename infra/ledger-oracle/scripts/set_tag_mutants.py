"""Ledger snapshots with one set tag retagged, and Haskell's answer to each (M7.4.3b).

Stdlib only: it runs on the devnet host, from set_tag_mutants_devnet.sh.

Every CBOR set in a NewEpochState is read with ``allowTag 258``
(cardano-ledger-binary Decoding/Decoder.hs:1338-1345), the Conway gov state's
included now that M7.4.3b types it at load. The sources are two committed devnet
snapshots written by cardano-node 11.2.4 (:data:`SOURCES`): the one the sqlite
restore tests mutate, and the newest of the tx chain's. Each case retags the
tag-258 head ``d9 01 02`` at one offset of a snapshot's ``state`` to 259, at every
offset where those three bytes occur, so the sets are not chosen by our own
decoder (an occurrence inside a byte string only changes the bytes there).

``make WORK`` writes, per source, ``WORK/<source>/env`` and one snapshot
directory per case, ``WORK/<source>/<case>/<slot>_db-analyser`` (``control`` the
snapshot unchanged, ``tag259-<offset>`` a mutant), and ``WORK/requests.jsonl``: one
ledger-oracle ``load_snapshot`` request per case.

``collect OUT IMAGE_ID`` pairs ``OUT/requests.jsonl`` with the oracle's
``OUT/answers.jsonl`` and writes ``OUT/results.json``.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
VECTORS = REPO / "tests/conformance/vectors"
SOURCES = {
    "devnet-conway-1349": (
        VECTORS / "ledger/devnet-conway/snapshot/1349_db-analyser",
        VECTORS / "ledger/devnet-conway/env",
    ),
    "devnet-conway-tx-chain-1462": (
        VECTORS / "block/devnet-conway-tx-chain/snapshot/1462_db-analyser",
        VECTORS / "block/devnet-conway-tx-chain/env",
    ),
}
SET_TAG = bytes.fromhex("d90102")
#: Where the oracle container sees WORK.
MOUNT = Path("/work")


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
    requests = []
    for source, (snapshot, env) in SOURCES.items():
        shutil.copytree(env, work / source / "env")
        state = (snapshot / "state").read_bytes()
        cases = {"control": state} | {f"tag259-{i}": mutant(state, i) for i in offsets(state)}
        for name, body in cases.items():
            snap = work / source / name / snapshot.name
            snap.mkdir(parents=True)
            for f in ("meta", "tables"):
                shutil.copyfile(snapshot / f, snap / f)
            (snap / "state").write_bytes(body)
            requests.append(
                {
                    "op": "load_snapshot",
                    "path": str(MOUNT / source / name / snapshot.name),
                    "config": str(MOUNT / source / "env/configuration.yaml"),
                    "id": len(requests) + 1,
                }
            )
    (work / "requests.jsonl").write_text("".join(json.dumps(r) + "\n" for r in requests))
    print(f"set_tag_mutants: {len(requests)} cases from {len(SOURCES)} snapshots in {work}")


def collect(out: Path, image_id: str) -> None:
    requests = [json.loads(ln) for ln in (out / "requests.jsonl").read_text().splitlines()]
    answers = {}
    for ln in (out / "answers.jsonl").read_text().splitlines():
        a = json.loads(ln)
        answers[a.get("id")] = a
    rows = []
    for r in requests:
        source, name = Path(r["path"]).relative_to(MOUNT).parts[:2]
        a = answers.get(r["id"], {})
        rows.append(
            {
                "source": source,
                "case": name,
                "offset": None if name == "control" else int(name.split("-")[1]),
                "ok": a.get("ok"),
                "error_text": a.get("error_text"),
                "answer": a,
            }
        )
    meta = {
        "module": "m7.4.3b",
        "image_id": image_id,
        "op": "load_snapshot (LedgerOracle.Ledger.loadSnapshotOp, openStateRefFromSnapshot)",
        "sources": {s: str(p.relative_to(REPO)) for s, (p, _) in SOURCES.items()},
        "cases": rows,
    }
    (out / "results.json").write_text(json.dumps(meta, indent=1) + "\n")
    bad = [r for r in rows if r["ok"] is None]
    print(f"set_tag_mutants: {len(rows)} answers, {len(bad)} missing")


if __name__ == "__main__":
    if sys.argv[1:2] == ["make"] and len(sys.argv) == 3:
        make(Path(sys.argv[2]))
    elif sys.argv[1:2] == ["collect"] and len(sys.argv) == 4:
        collect(Path(sys.argv[2]), sys.argv[3])
    else:
        raise SystemExit("usage: set_tag_mutants.py make WORK | collect OUT IMAGE_ID")
