#!/usr/bin/env python3
"""A real 11.2.4 ImmutableDB and ledger snapshots along it (m7.0.11a, block differential).

Runs inside the devnet-init image (the pinned 11.2.4 release binaries plus
python3; infra/devnet/Dockerfile.init), standard library only, with no network
and no image build::

    docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp \\
        -v "$PWD/infra/devnet/scripts:/scripts:ro" -v "$OUT:/out" \\
        vibe-devnet-init:11.2.4 python3 /scripts/block_chain.py --out /out

It runs ``cardano-testnet create-env`` with the devnet's ``conway`` profile
(/opt/devnet/init_env.py), forges ``CHAIN_SLOTS`` slots with ``db-synthesizer``
and the three pools' credentials (Cardano/Tools/DBSynthesizer of
ouroboros-consensus 88ae3dbc: it forges every slot a pool leads, through the
node's own forging and ChainDB code), lists the blocks (``db-analyser
--show-slot-block-no``) and stores the ledger (``db-analyser --store-ledger``,
Cardano/Tools/DBAnalyser/Analysis.hs:431-500: the snapshot is taken after the
first block at or after the slot) after the first block and after the last
block at or before each slot in ``CHECKPOINTS``, so consecutive snapshots are
an epoch boundary or more apart.

The prepared-chain injector's live cases (M7.3.8i, VNODE-805) run it at the
battery step's start with ``--slots`` (an hour of slots ahead) and
``--no-snapshots``: ``create-env`` stamps a fresh ``systemStart``, so the
chain's slots are the wall clock's from that moment, and the injector replays
the blocks as their slots arrive (``vibe.tools.devnet.injector``, "Live
cases"). That run keeps no keys and takes no snapshot.

``--slots-per-kes-period N`` and ``--max-kes-evolutions N`` go to
``init_env.py`` (its KES knobs, M7.3.10: patched into the Shelley genesis,
with the node's own refusals), and so does ``--active-slots-coeff F``
(create-env's own). M7.3.9d's KES-end case (VNODE-683) forges with
``--slots-per-kes-period 20 --max-kes-evolutions 4 --active-slots-coeff 0.5
--slots 80``: db-synthesizer forges slots 0-79 (``runForge``,
Cardano/Tools/DBSynthesizer/Forging.hs:109-149, one slot per step from the
first): KES periods 0-3, the four that opcerts starting at period 0 allow,
so it never forges past their end. The coefficient is 0.5 because only the
ImmutableDB is kept and the last k = 5 blocks stay in the VolatileDB: at the
profile's 0.05, 80 slots hold about 4 blocks and the ImmutableDB none (the
first live run, M7.3.9d). The injector's ``live-cases`` then adds
``kes_period_past_max`` at slot 80, the first slot of KES period 4.

Output in ``--out``: ``env/`` (configuration and genesis files; the keys are
removed), ``immutable/`` (the chain's ImmutableDB: chunk, primary and
secondary index files, as db-synthesizer wrote them), ``snapshot/<slot>_db-analyser``
for each checkpoint, and ``chain.json`` (the blocks' slots and numbers and the
snapshots). ``python -m vibe.tools.oracle.block_vectors --run <out>`` replays the
chain through the ledger oracle's ``apply_block``, checks it against the
snapshots (the Haskell-vs-Haskell control) and freezes the block verdicts.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path

CHAIN_SLOTS = 2000
#: The devnet-init image's environment generator (infra/devnet/scripts/init_env.py).
INIT_ENV = "/opt/devnet/init_env.py"
CHECKPOINTS = (700, 1300)
#: The files of ``pools-keys/pool<i>`` that ``--keep-keys`` keeps.
KEPT_KEYS = (
    "cold.skey",
    "cold.vkey",
    "kes.skey",
    "kes.vkey",
    "opcert.cert",
    "opcert.counter",
    "vrf.skey",
    "vrf.vkey",
)


def run(*argv: str) -> str:
    r = subprocess.run(argv, capture_output=True, text=True, check=False)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(argv)} failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
    return r.stdout + r.stderr


def store_ledger(db: Path, config: Path, slot: int, out: Path) -> str:
    """``db-analyser --store-ledger SLOT`` on a copy of ``db``; returns the snapshot's name."""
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
    shutil.copytree(work / "ledger" / name, out / "snapshot" / name)
    shutil.rmtree(work)
    return name


def init_args(args: argparse.Namespace) -> list[str]:
    """The KES knobs and ``f`` given, as ``init_env.py`` arguments (it checks the values)."""
    out = []
    for flag, v in (
        ("--slots-per-kes-period", args.slots_per_kes_period),
        ("--max-kes-evolutions", args.max_kes_evolutions),
        ("--active-slots-coeff", args.active_slots_coeff),
    ):
        if v is not None:
            out += [flag, str(v)]
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--keep-keys", action="store_true", help="keep the pools' keys in keys/")
    p.add_argument("--slots", type=int, default=CHAIN_SLOTS, help="slots to forge")
    p.add_argument(
        "--no-snapshots", action="store_true", help="list the blocks, store no ledger snapshot"
    )
    p.add_argument("--slots-per-kes-period", type=int, help="init_env.py's KES knob")
    p.add_argument("--max-kes-evolutions", type=int, help="init_env.py's KES knob")
    p.add_argument("--active-slots-coeff", type=float, help="create-env's f")
    args = p.parse_args(argv)
    out = args.out
    env = out / "env"
    env.mkdir(parents=True, exist_ok=True)
    run("python3", INIT_ENV, "--profile", "conway", "--out", str(env), *init_args(args))
    config = env / "configuration.yaml"
    creds = []
    for i in (1, 2, 3):
        pool = env / "pools-keys" / f"pool{i}"
        creds.append(
            [json.loads((pool / f).read_text()) for f in ("opcert.cert", "vrf.skey", "kes.skey")]
        )
    creds_file = out / "bulk-creds.json"
    creds_file.write_text(json.dumps(creds))
    if args.keep_keys:
        for i in (1, 2, 3):
            kept = out / "keys" / f"pool{i}"
            kept.mkdir(parents=True, exist_ok=True)
            for f in KEPT_KEYS:
                shutil.copy(env / "pools-keys" / f"pool{i}" / f, kept / f)
    db = out / "chain-db"
    shutil.rmtree(db, ignore_errors=True)
    try:
        run("db-synthesizer", "--config", str(config), "--db", str(db),
            "--bulk-credentials-file", str(creds_file), "--slots", str(args.slots))  # fmt: skip
        listing = run("db-analyser", "--db", str(db), "--config", str(config),
                      "--show-slot-block-no")  # fmt: skip
        blocks = sorted(
            (int(s), int(b)) for b, s in re.findall(r"BlockNo (\d+)\tSlotNo (\d+)", listing)
        )
        if not blocks:
            raise RuntimeError(f"db-analyser listed no blocks:\n{listing}")
        slots = [s for s, _ in blocks]
        stops = [] if args.no_snapshots else [slots[0]]
        for c in () if args.no_snapshots else CHECKPOINTS:
            before = [s for s in slots if s <= c]
            if before and before[-1] > stops[-1]:
                stops.append(before[-1])
        if stops and slots[-1] > stops[-1]:
            stops.append(slots[-1])
        (out / "snapshot").mkdir(exist_ok=True)
        snapshots = [{"slot": s, "snapshot": store_ledger(db, config, s, out)} for s in stops]
        shutil.rmtree(out / "immutable", ignore_errors=True)
        shutil.copytree(db / "immutable", out / "immutable")
        meta = {
            "chain_slots": args.slots,
            "blocks": [{"slot": s, "block_no": b} for s, b in blocks],
            "snapshots": snapshots,
        }
        (out / "chain.json").write_text(json.dumps(meta, indent=2) + "\n")
        print(json.dumps(snapshots))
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
