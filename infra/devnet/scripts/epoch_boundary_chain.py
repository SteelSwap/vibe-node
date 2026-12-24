#!/usr/bin/env python3
"""Real 11.2.4 ledger snapshots before three consecutive epoch boundaries (m7.4.13).

Runs inside the devnet-init image (the pinned 11.2.4 release binaries plus
python3; infra/devnet/Dockerfile.init), standard library only, with no network
and no image build::

    docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp \\
        -v "$PWD/infra/devnet/scripts:/scripts:ro" -v "$OUT:/out" \\
        vibe-devnet-init:11.2.4 python3 /scripts/epoch_boundary_chain.py --out /out

It runs ``cardano-testnet create-env`` with the devnet's ``conway`` profile
(/opt/devnet/init_env.py), forges ``CHAIN_SLOTS`` slots with ``db-synthesizer``
and the three pools' credentials, lists the blocks (``db-analyser
--show-slot-block-no``), and for each epoch ``e`` in ``EPOCHS`` stores the
ledger (``db-analyser --store-ledger``, Cardano/Tools/DBAnalyser/Analysis.hs:
431-500 of ouroboros-consensus 88ae3dbc: the snapshot is taken after the first
block at or after the slot) after the last block at or before
``e * epochLength + 4k/f``. A ledger state there has no reward update yet
(``nesRu = SNothing``: Shelley RUPD starts after the randomness stabilisation
window, Rules/Rupd.hs), so ticking it through the next boundary runs NEWEPOCH
without ``applyRUpd``; that is the part of the boundary m7.4.13 ports (SNAP,
POOLREAP, ``nesPd``).

Output in ``--out``: ``env/`` (configuration and genesis files; the keys are
removed), ``snapshot/<slot>_db-analyser`` for each epoch, and ``chain.json``
(the snapshots, their epochs and the boundary slot each one is ticked to).
``python -m vibe.tools.oracle.epoch_boundary_vectors --run <out>`` ticks each
one through the ledger oracle and freezes the vectors.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path

CHAIN_SLOTS = 2100
EPOCHS = (1, 2, 3)


def run(*argv: str) -> str:
    r = subprocess.run(argv, capture_output=True, text=True, check=False)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(argv)} failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
    return r.stdout + r.stderr


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    out = p.parse_args().out
    env = out / "env"
    env.mkdir(parents=True, exist_ok=True)
    run("python3", "/opt/devnet/init_env.py", "--profile", "conway", "--out", str(env))
    config = env / "configuration.yaml"
    sg = json.loads((env / "shelley-genesis.json").read_text())
    epoch_length = sg["epochLength"]
    window = int(4 * sg["securityParam"] / sg["activeSlotsCoeff"])
    creds = []
    for i in (1, 2, 3):
        pool = env / "pools-keys" / f"pool{i}"
        creds.append(
            [json.loads((pool / f).read_text()) for f in ("opcert.cert", "vrf.skey", "kes.skey")]
        )
    creds_file = out / "bulk-creds.json"
    creds_file.write_text(json.dumps(creds))
    db = out / "chain-db"
    shutil.rmtree(db, ignore_errors=True)
    try:
        run("db-synthesizer", "--config", str(config), "--db", str(db),
            "--bulk-credentials-file", str(creds_file), "--slots", str(CHAIN_SLOTS))  # fmt: skip
        # db-synthesizer writes no DB marker; db-analyser does not need one.
        listing = run("db-analyser", "--db", str(db), "--config", str(config),
                      "--show-slot-block-no")  # fmt: skip
        slots = sorted(int(s) for s in re.findall(r"BlockNo \d+\tSlotNo (\d+)", listing))
        snap = out / "snapshot"
        shutil.rmtree(snap, ignore_errors=True)
        snap.mkdir()
        cases = []
        for e in EPOCHS:
            lo, hi = e * epoch_length, e * epoch_length + window
            inside = [s for s in slots if lo <= s <= hi]
            if not inside:
                raise RuntimeError(f"no block in slots [{lo}, {hi}] of epoch {e}")
            slot = inside[-1]
            work = out / "analyser-db"
            shutil.rmtree(work, ignore_errors=True)
            shutil.copytree(db, work)
            for sub in ("volatile", "ledger", "lsm"):
                shutil.rmtree(work / sub, ignore_errors=True)
            r = run("db-analyser", "--db", str(work), "--config", str(config),
                    "--store-ledger", str(slot))  # fmt: skip
            m = re.search(r"Snapshot stored at SlotNo (\d+)", r)
            if not m or int(m.group(1)) != slot:
                raise RuntimeError(f"db-analyser did not store a snapshot at {slot}:\n{r}")
            name = f"{slot}_db-analyser"
            shutil.copytree(work / "ledger" / name, snap / name)
            shutil.rmtree(work)
            cases.append(
                {
                    "epoch": e,
                    "tip_slot": slot,
                    "snapshot": name,
                    "tick_slot": (e + 1) * epoch_length,
                }
            )
        meta = {"chain_slots": CHAIN_SLOTS, "block_slots": slots, "cases": cases}
        (out / "chain.json").write_text(json.dumps(meta, indent=2) + "\n")
        print(json.dumps(cases))
    finally:
        shutil.rmtree(db, ignore_errors=True)
        creds_file.unlink(missing_ok=True)
        # create-env keeps every key in a subdirectory of env/; only the top-level
        # genesis and configuration files stay.
        for d in env.iterdir():
            if d.is_dir():
                shutil.rmtree(d)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
