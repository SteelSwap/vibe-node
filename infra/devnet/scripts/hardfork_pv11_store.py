#!/usr/bin/env python3
"""Store the 11.2.4 ledger around the PV 11 hard fork's boundaries (M7.0.12).

The second half of infra/devnet/scripts/hardfork_pv11.sh. It runs in the
devnet-init image (the pinned 11.2.4 release binaries plus python3;
infra/devnet/Dockerfile.init), standard library only, with no network, after
both Haskell nodes have stopped::

    docker run --rm --network none -e HOME=/tmp \\
        -v <node1 volume>:/vol:ro -v <env volume>:/env:ro \\
        -v "$PWD/infra/devnet/scripts:/scripts:ro" -v "$OUT:/out" \\
        vibe-devnet-init:11.2.4 python3 /scripts/hardfork_pv11_store.py \\
        --db /vol/db --env /env --out /out --facts /out/facts.json --owner UID:GID

It runs as the image's user, which can read the node's database whatever its
file modes, and hands every file it writes to ``--owner`` at the end.

``facts.json`` (written by the shell script) names the two boundaries: the
ratifying one (the first slot of the epoch after the proposal's, where EPOCH
starts the DRep pulser over the proposal and its votes, Conway
Rules/Epoch.hs:376 of cardano-ledger 8af7a3a9) and the enacting one (the next,
where EPOCH takes the pulser's ratify state, Epoch.hs:300-301, enacts it,
:319, and runs HARDFORK, :371-375).

It lists the ImmutableDB's blocks (``db-analyser --show-slot-block-no``) and,
for each boundary ``B`` of epoch ``e``, stores the ledger (``db-analyser
--store-ledger``, Cardano/Tools/DBAnalyser/Analysis.hs:431-500 of
ouroboros-consensus 88ae3dbc: the snapshot is taken after the first block at
or after the slot) at three blocks:

* ``early``: the last block at or before ``(e - 1) * epochLength + 4k/f``, the
  convention of the epoch-boundary vectors (epoch_boundary_chain.py): no reward
  update yet (``nesRu = SNothing``), so the ledger oracle can tick it to ``B``;
* ``before``: the last block before ``B`` (the end of the epoch);
* ``after``: the first block at or after ``B``.

It also stores a ``start`` snapshot: the last block before the committee epoch
``a`` (the chain's first block if ``a`` is epoch 0), so that one replay from
``start`` to the enacting boundary's ``after`` covers every governance
transaction of the scenario and all three boundaries (committee enacted,
ratified, enacted).

Output in ``--out``: ``env/`` (the configuration and genesis files only, no
key), ``snapshot/<slot>_db-analyser`` for each stored block, ``chain-db/``
(the ImmutableDB, enough to replay every snapshot with db-analyser) and
``chain.json``: the block slots, the boundaries and one case per snapshot,
with the fields ``epoch_boundary_vectors._adopt`` and ``_cases`` read
(``epoch``, ``tip_slot``, ``snapshot``, ``tick_slot``) plus ``role`` and
``boundary``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

# The top-level files of the environment that the offline replay needs; the
# key directories of create-env (pools-keys, utxo-keys, drep-keys, ...) never
# leave the run.
GENESIS = (
    "configuration.yaml",
    "byron-genesis.json",
    "shelley-genesis.json",
    "alonzo-genesis.json",
    "conway-genesis.json",
)


def run(*argv: str) -> str:
    r = subprocess.run(argv, capture_output=True, text=True, check=False)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(argv)} failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
    return r.stdout + r.stderr


def fresh_copy(db: Path, work: Path) -> Path:
    """The ImmutableDB alone (no volatile/, ledger/ or lsm/).

    epoch_boundary_chain.py analyses its chain the same way.
    """
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    shutil.copytree(db / "immutable", work / "immutable")
    if (db / "protocolMagicId").exists():
        shutil.copy2(db / "protocolMagicId", work / "protocolMagicId")
    return work


def chown_tree(root: Path, owner: str) -> None:
    uid, gid = (int(v) for v in owner.split(":"))
    for path in [root, *root.rglob("*")]:
        os.chown(path, uid, gid, follow_symlinks=False)


def pick(slots: list[int], epoch_length: int, window: int, boundary_epoch: int) -> dict[str, int]:
    """The ``early``, ``before`` and ``after`` blocks of the boundary into ``boundary_epoch``."""
    b = boundary_epoch * epoch_length
    lo = (boundary_epoch - 1) * epoch_length
    early = [s for s in slots if lo <= s <= lo + window]
    before = [s for s in slots if lo <= s < b]
    after = [s for s in slots if s >= b]
    missing = [n for n, v in (("early", early), ("before", before), ("after", after)) if not v]
    if missing:
        raise RuntimeError(f"boundary into epoch {boundary_epoch}: no {', '.join(missing)} block")
    return {"early": early[-1], "before": before[-1], "after": after[0]}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--db", type=Path, required=True, help="the stopped node's database")
    p.add_argument("--env", type=Path, required=True, help="the generated environment")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--facts", type=Path, required=True, help="facts.json from hardfork_pv11.sh")
    p.add_argument("--owner", help="UID:GID to hand the output to")
    a = p.parse_args()
    facts = json.loads(a.facts.read_text())
    out: Path = a.out
    env = out / "env"
    env.mkdir(parents=True, exist_ok=True)
    for name in GENESIS:
        shutil.copy2(a.env / name, env / name)
    config = env / "configuration.yaml"
    sg = json.loads((env / "shelley-genesis.json").read_text())
    epoch_length = sg["epochLength"]
    window = int(4 * sg["securityParam"] / sg["activeSlotsCoeff"])

    work = Path("/tmp/hf-pv11-db")
    chain_db = out / "chain-db"
    shutil.rmtree(chain_db, ignore_errors=True)
    shutil.copytree(fresh_copy(a.db, work), chain_db)
    listing = run(
        "db-analyser", "--db", str(work), "--config", str(config), "--show-slot-block-no"
    )
    slots = sorted(int(s) for s in re.findall(r"BlockNo \d+\tSlotNo (\d+)", listing))
    if not slots:
        raise RuntimeError(f"db-analyser listed no block:\n{listing}")

    boundaries = {
        "ratify": int(facts["ratify_boundary_epoch"]),
        "enact": int(facts["enact_boundary_epoch"]),
    }
    snap = out / "snapshot"
    shutil.rmtree(snap, ignore_errors=True)
    snap.mkdir()
    cases = []
    stored: dict[int, str] = {}
    for boundary, e in boundaries.items():
        for role, slot in pick(slots, epoch_length, window, e).items():
            if slot not in stored:
                fresh_copy(a.db, work)
                r = run("db-analyser", "--db", str(work), "--config", str(config),
                        "--store-ledger", str(slot))  # fmt: skip
                m = re.search(r"Snapshot stored at SlotNo (\d+)", r)
                if not m or int(m.group(1)) != slot:
                    raise RuntimeError(f"db-analyser did not store a snapshot at {slot}:\n{r}")
                name = f"{slot}_db-analyser"
                shutil.copytree(work / "ledger" / name, snap / name)
                stored[slot] = name
            cases.append(
                {
                    "boundary": boundary,
                    "role": role,
                    # The epoch the snapshot's ledger is in, and the slot the
                    # oracle ticks it to (the boundary), as in chain.json of
                    # epoch_boundary_chain.py. An ``after`` snapshot is already
                    # past its boundary: its tick_slot is null.
                    "epoch": e if role == "after" else e - 1,
                    "tip_slot": slot,
                    "snapshot": stored[slot],
                    "tick_slot": None if role == "after" else e * epoch_length,
                }
            )
    a_slot = int(facts["committee_epoch"]) * epoch_length
    start = max([s for s in slots if s < a_slot], default=slots[0])
    if start not in stored:
        fresh_copy(a.db, work)
        r = run("db-analyser", "--db", str(work), "--config", str(config),
                "--store-ledger", str(start))  # fmt: skip
        m = re.search(r"Snapshot stored at SlotNo (\d+)", r)
        if not m or int(m.group(1)) != start:
            raise RuntimeError(f"db-analyser did not store a snapshot at {start}:\n{r}")
        stored[start] = f"{start}_db-analyser"
        shutil.copytree(work / "ledger" / stored[start], snap / stored[start])
    shutil.rmtree(work, ignore_errors=True)
    meta = {
        "epoch_length": epoch_length,
        "randomness_window": window,
        "boundaries": {k: {"epoch": e, "slot": e * epoch_length} for k, e in boundaries.items()},
        "governance": facts,
        "block_slots": slots,
        "start": {"tip_slot": start, "snapshot": stored[start]},
        "cases": cases,
    }
    (out / "chain.json").write_text(json.dumps(meta, indent=2) + "\n")
    if a.owner:
        chown_tree(out, a.owner)
    print(json.dumps(cases))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
