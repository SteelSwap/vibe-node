#!/usr/bin/env python3
"""A multi-epoch Haskell-forged chain with one ledger snapshot per epoch (m7.3.9b).

Runs inside the devnet-init image (the pinned 11.2.4 release binaries plus
python3; infra/devnet/Dockerfile.init), standard library only, with no network
and no image build::

    docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp \\
        -v "$PWD/infra/devnet/scripts:/scripts:ro" -v "$OUT:/out" \\
        vibe-devnet-init:11.2.4 python3 /scripts/praos_header_chain.py --out /out

It runs ``cardano-testnet create-env`` with the devnet's ``conway`` profile
(/opt/devnet/init_env.py: every hard fork at epoch 0, so the first block is a
Conway block), forges ``EPOCHS`` epochs with ``db-synthesizer`` and the three
pools' credentials (``Cardano.Tools.DBSynthesizer``: each slot, each pool
whose VRF output passes the leader check forges, as a block producer does),
lists the blocks (``db-analyser --show-slot-block-no``) and stores ledger
snapshots with ``db-analyser --store-ledger`` (Cardano/Tools/DBAnalyser/
Analysis.hs:431-500 of ouroboros-consensus 88ae3dbc: the snapshot is taken
after the first block at or after the slot):

* one per epoch ``e``, at slot ``e * epochLength``: the state after the epoch's
  first block. Its ``nesPd`` and protocol parameters are the ones every header
  of epoch ``e`` is validated against (``protocolLedgerView`` changes only at
  NEWEPOCH), and its ``HeaderState`` is a checkpoint of the replay;
* one at the last block's slot: the final ``HeaderState``.

Output in ``--out``: ``env/`` (configuration and genesis files; the keys are
removed), ``immutable/*.chunk`` (the ImmutableDB chunk files, the blocks in the
disk encoding ``[era_tag, block]``), ``snapshot/<slot>_db-analyser`` for each
snapshot, and ``chain.json`` (the block list and the snapshots).
``python -m vibe.tools.oracle.praos_header_replay_vectors --run <out>`` adopts
it and freezes the oracle's ledger views.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path

EPOCHS = 6


def run(*argv: str) -> str:
    r = subprocess.run(argv, capture_output=True, text=True, check=False)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(argv)} failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
    return r.stdout + r.stderr


def store_ledger(db: Path, config: Path, work: Path, slot: int) -> tuple[int, Path]:
    """``db-analyser --store-ledger slot`` on a copy of the ImmutableDB; returns the snapshot."""
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(db, work)
    for sub in ("volatile", "ledger", "lsm"):
        shutil.rmtree(work / sub, ignore_errors=True)
    r = run("db-analyser", "--db", str(work), "--config", str(config),
            "--store-ledger", str(slot))  # fmt: skip
    m = re.search(r"Snapshot stored at SlotNo (\d+)", r)
    if not m:
        raise RuntimeError(f"db-analyser stored no snapshot for slot {slot}:\n{r}")
    at = int(m.group(1))
    return at, work / "ledger" / f"{at}_db-analyser"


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
    creds = []
    for i in (1, 2, 3):
        pool = env / "pools-keys" / f"pool{i}"
        creds.append(
            [json.loads((pool / f).read_text()) for f in ("opcert.cert", "vrf.skey", "kes.skey")]
        )
    creds_file = out / "bulk-creds.json"
    creds_file.write_text(json.dumps(creds))
    db = out / "chain-db"
    work = out / "analyser-db"
    shutil.rmtree(db, ignore_errors=True)
    try:
        run("db-synthesizer", "--config", str(config), "--db", str(db),
            "--bulk-credentials-file", str(creds_file),
            "--slots", str(EPOCHS * epoch_length))  # fmt: skip
        # db-synthesizer writes no DB marker; db-analyser does not need one.
        listing = run("db-analyser", "--db", str(db), "--config", str(config),
                      "--show-slot-block-no")  # fmt: skip
        blocks = sorted(
            (int(s), int(b)) for b, s in re.findall(r"BlockNo (\d+)\tSlotNo (\d+)", listing)
        )
        imm = out / "immutable"
        shutil.rmtree(imm, ignore_errors=True)
        imm.mkdir()
        for chunk in sorted((db / "immutable").glob("*.chunk")):
            shutil.copy(chunk, imm / chunk.name)
        snap = out / "snapshot"
        shutil.rmtree(snap, ignore_errors=True)
        snap.mkdir()
        snapshots = []
        wanted = [(e, e * epoch_length) for e in range(EPOCHS)] + [(None, blocks[-1][0])]
        for e, slot in wanted:
            at, path = store_ledger(db, config, work, slot)
            if e is not None and at // epoch_length != e:
                raise RuntimeError(f"epoch {e} has no block: snapshot at {at}")
            if e is None and at != blocks[-1][0]:
                raise RuntimeError(f"final snapshot at {at}, last block at {blocks[-1][0]}")
            if not (snap / path.name).exists():
                shutil.copytree(path, snap / path.name)
            snapshots.append({"epoch": at // epoch_length, "slot": at, "snapshot": path.name,
                              "role": "final" if e is None else "epoch"})  # fmt: skip
            shutil.rmtree(work)
        meta = {
            "epochs": EPOCHS,
            "epoch_length": epoch_length,
            "blocks": [{"slot": s, "block_no": b} for s, b in blocks],
            "snapshots": snapshots,
        }
        (out / "chain.json").write_text(json.dumps(meta, indent=2) + "\n")
        print(json.dumps(snapshots))
    finally:
        shutil.rmtree(db, ignore_errors=True)
        shutil.rmtree(work, ignore_errors=True)
        creds_file.unlink(missing_ok=True)
        # create-env keeps every key in a subdirectory of env/; only the top-level
        # genesis and configuration files stay.
        for d in env.iterdir():
            if d.is_dir():
                shutil.rmtree(d)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
