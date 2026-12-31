#!/usr/bin/env python3
"""Forked 11.2.4 ChainDBs from one prefix (m7.0.11 part b, chain-selection differential).

Runs inside the devnet-init image (the pinned 11.2.4 release binaries plus
python3; infra/devnet/Dockerfile.init), standard library only, with no network
and no image build::

    docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp \\
        -v "$PWD/infra/devnet/scripts:/scripts:ro" -v "$OUT:/out" \\
        vibe-devnet-init:11.2.4 python3 /scripts/fork_chains.py --out /out

It runs ``cardano-testnet create-env`` with the devnet's ``conway`` profile
(/opt/devnet/init_env.py; k = 5, f = 0.05, three pools), forges a prefix of
``PREFIX_SLOTS`` slots with all three pools' credentials (``db-synthesizer``,
Cardano/Tools/DBSynthesizer of ouroboros-consensus 88ae3dbc: the node's own
forging loop and ChainDB, one block per slot a pool leads), copies that
ChainDB once per pool set in ``FORKS`` and appends ``FORK_SLOTS`` more slots
to each copy with only that set's credentials (``db-synthesizer -a``). A pool
set leads a different subset of the slots, so the copies fork from the prefix
(or later, where two sets' first leader is the same pool) and have different
lengths and tips.

Output in ``--out``: ``env/`` (configuration and genesis files; the keys are
removed), ``db/<fork>/`` (each ChainDB's ``immutable/`` and ``volatile/``
directories, as db-synthesizer left them) and ``forks.json`` (each fork's
pool set and slot ranges). ``python -m vibe.tools.oracle.chaindb_vectors --run
<out>`` opens each ChainDB in the ledger oracle (Haskell's verdict on what
db-synthesizer's ChainDB recorded), exports the blocks and freezes the
chain-selection scenarios built from them.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

PREFIX_SLOTS = 300
FORK_SLOTS = 300
FORKS: dict[str, tuple[int, ...]] = {
    "all": (1, 2, 3),
    "p1": (1,),
    "p2": (2,),
    "p3": (3,),
    "p12": (1, 2),
    "p13": (1, 3),
    "p23": (2, 3),
}
"""Fork name -> the pools whose credentials forge it after the prefix."""

#: The ``conway`` values this script's constants assume (k = 5, f = 0.05,
#: 500-slot epochs). Checked on the environment it generates
#: (``init_env.require_env``), so a changed profile stops the run before it
#: forges anything, never a silent run with another k or f.
CONWAY_ENV = {
    "profile": "conway",
    "security_param": 5,
    "active_slots_coeff": 0.05,
    "epoch_length": 500,
}


def require_conway_env(env: Path) -> None:
    """Refuse an environment that is not the ``conway`` profile's k = 5, f = 0.05."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import init_env  # noqa: PLC0415  (the tree's copy, beside this script)

    init_env.require_env(env, CONWAY_ENV, "fork_chains")


def run(*argv: str) -> str:
    r = subprocess.run(argv, capture_output=True, text=True, check=False)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(argv)} failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
    return r.stdout + r.stderr


def creds_file(env: Path, pools: tuple[int, ...], out: Path) -> Path:
    """A ``--bulk-credentials-file`` with ``pools``' opcert, VRF and KES keys."""
    creds = []
    for i in pools:
        pool = env / "pools-keys" / f"pool{i}"
        creds.append(
            [json.loads((pool / f).read_text()) for f in ("opcert.cert", "vrf.skey", "kes.skey")]
        )
    path = out / f"bulk-creds-{''.join(map(str, pools))}.json"
    path.write_text(json.dumps(creds))
    return path


def keep_chain_db(src: Path, dst: Path) -> None:
    """Copy a ChainDB's ImmutableDB and VolatileDB (not its ledger snapshots or GSM marker)."""
    shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir(parents=True)
    for sub in ("immutable", "volatile"):
        if (src / sub).is_dir():
            shutil.copytree(src / sub, dst / sub)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    out = p.parse_args().out
    env = out / "env"
    env.mkdir(parents=True, exist_ok=True)
    run("python3", "/opt/devnet/init_env.py", "--profile", "conway", "--out", str(env))
    require_conway_env(env)
    config = env / "configuration.yaml"
    work = out / "work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    created: list[Path] = []
    try:
        prefix = work / "prefix"
        all_creds = creds_file(env, (1, 2, 3), work)
        created.append(all_creds)
        run("db-synthesizer", "--config", str(config), "--db", str(prefix),
            "--bulk-credentials-file", str(all_creds), "--slots", str(PREFIX_SLOTS))  # fmt: skip
        meta: dict[str, object] = {
            "prefix_slots": PREFIX_SLOTS,
            "fork_slots": FORK_SLOTS,
            "forks": {},
        }
        for name, pools in FORKS.items():
            db = work / name
            shutil.copytree(prefix, db)
            creds = creds_file(env, pools, work)
            created.append(creds)
            log = run("db-synthesizer", "--config", str(config), "--db", str(db), "-a",
                      "--bulk-credentials-file", str(creds), "--slots", str(FORK_SLOTS))  # fmt: skip
            forged = [ln for ln in log.splitlines() if "forged and adopted" in ln]
            keep_chain_db(db, out / "db" / name)
            meta["forks"][name] = {  # type: ignore[index]
                "pools": list(pools),
                "slots": [PREFIX_SLOTS, PREFIX_SLOTS + FORK_SLOTS - 1],
                "db_synthesizer": forged[-1].strip() if forged else None,
            }
        (out / "forks.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
        print(json.dumps(meta["forks"]))
    finally:
        shutil.rmtree(work, ignore_errors=True)
        for c in created:
            c.unlink(missing_ok=True)
        # create-env keeps every key in a subdirectory of env/; only the top-level
        # genesis and configuration files stay.
        for d in env.iterdir():
            if d.is_dir():
                shutil.rmtree(d)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
