#!/usr/bin/env python3
"""A devnet genesis whose staking, DReps and delegations are in the legacy fields (M7.4.18).

Module M7.4.18 (VNODE-559, finding EPOCH-16), the held row "Genesis injection with
content against a Haskell state". ``cardano-testnet create-env`` writes its pools,
stake credentials, initial DReps and delegations into the genesis ``extraConfig``
(the embedded injection source), and the Shelley ``staking`` and Conway
``initialDReps``/``delegs`` fields stay empty. This script moves all of them into
those legacy fields and adds entries create-env never writes, so
``resolveInjectionSource`` takes the legacy branch (cardano-ledger 8af7a3a9,
eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs:497-517: no
``extraConfig`` gives ``EmbeddedInjection legacy``) for every source:

* Shelley ``initialFunds`` (the three base and three enterprise addresses, plus a
  base address staked by a new credential);
* Shelley ``staking.pools``: the three forging pools and two more, one written with
  the old field names ``publicKey``/``rewardAccount`` (FromJSON StakePoolParams,
  libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:589-604) with an
  owner, a single-host-address relay and metadata, one with a script reward
  account, a single-host-name and a multi-host-name relay (StakePool.hs:374-394);
* Shelley ``staking.stake``: the three funded credentials and three new ones;
* Conway ``initialDReps``: the three key DReps, a key DRep with an anchor and a
  script DRep (DRep.hs:213-221);
* Conway ``delegs`` (TxCert.hs:401-409, folded by ``processDelegation``,
  Conway/Rules/Deleg.hs:308-375): a pool re-delegation with a vote
  (``DelegStakeVote``), a plain re-delegation (``DelegStake``), votes to
  ``drep-alwaysAbstain`` and ``drep-alwaysNoConfidence``, and a ``DelegStakeVote``
  of a script credential that ``staking.stake`` never registered (``adjustAccountState``
  leaves the accounts alone, while the pool's ``spsDelegators`` and the DRep's
  ``drepDelegs`` gain it: Deleg.hs:341-368).

The new hashes are Blake2b-224 of fixed labels, so the file is the same on every run.
No key is made for them; the three forging pools keep cardano-testnet's keys, which
``db-synthesizer`` uses and which are deleted at the end.

Runs inside the devnet-init image (the pinned 11.2.4 release binaries plus python3),
standard library only, with no network and no image build::

    docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp \\
        -v "$PWD/infra/devnet/scripts:/scripts:ro" -v "$OUT:/out" \\
        vibe-devnet-init:11.2.4 python3 /scripts/genesis_staking_chain.py --out /out

Output in ``--out``: ``env/`` (configuration and genesis files, the genesis hashes in
the configuration recomputed; no keys), ``immutable/`` (the ImmutableDB
``db-synthesizer`` forged over ``CHAIN_SLOTS`` slots), ``snapshot/<slot>_db-analyser``
(``db-analyser --store-ledger`` at the first block, Cardano/Tools/DBAnalyser/Analysis.hs:431-500),
``chain.json`` (the blocks and the snapshot) and ``meta.json`` (``cardano-node
--version`` and the SHA-256 of every file). ``tests/conformance/test_genesis_block0_state.py``
compares vibe's state after the first block with the snapshot, byte for byte.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

CHAIN_SLOTS = 450
"""Slots forged, within epoch 0 (500 slots). db-analyser reads only the ImmutableDB,
which holds the blocks more than k = 5 behind the tip: at f = 0.05 a 120-slot run
(about six blocks) can leave it empty, as the first devnet run did."""
POOL_FUNDS = 2_000_000_000_000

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

    init_env.require_env(env, CONWAY_ENV, "genesis_staking_chain")


def run(*argv: str) -> str:
    r = subprocess.run(argv, capture_output=True, text=True, check=False)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(argv)} failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
    return r.stdout + r.stderr


def h28(label: str) -> str:
    """A fixed 28-byte hash for ``label`` (Blake2b-224, hex)."""
    return hashlib.blake2b(label.encode(), digest_size=28).hexdigest()


def h32(label: str) -> str:
    return hashlib.blake2b(label.encode(), digest_size=32).hexdigest()


def blake2b_256(path: Path) -> str:
    return hashlib.blake2b(path.read_bytes(), digest_size=32).hexdigest()


def legacy_genesis(env: Path) -> dict[str, object]:
    """Move create-env's ``extraConfig`` sources to the legacy fields and add entries."""
    sg_path, cg_path = env / "shelley-genesis.json", env / "conway-genesis.json"
    sg = json.loads(sg_path.read_text())
    cg = json.loads(cg_path.read_text())
    extra = sg.pop("extraConfig")
    funds = dict(extra["initialFunds"]["data"])
    stake = dict(extra["stakeCredentials"]["data"])
    pools = dict(extra["stakePools"]["data"])
    cextra = cg.pop("extraConfig")
    dreps = dict(cextra["initialDReps"]["data"])
    delegs = dict(cextra["delegs"]["data"])
    forging = sorted(pools)
    p4, p5 = h28("m7.4.18 pool 4"), h28("m7.4.18 pool 5")
    s4, s5, s6 = (h28(f"m7.4.18 stake {i}") for i in (4, 5, 6))
    s7_script = h28("m7.4.18 unregistered script credential")
    d4, d5_script = h28("m7.4.18 drep 4"), h28("m7.4.18 drep 5 script")
    pools[
        p4
    ] = {  # the old field names, an owner, a relay by address (RFC 5737 TEST-NET-1), metadata
        "publicKey": p4,
        "vrf": h32("m7.4.18 vrf 4"),
        "pledge": 1_000_000_000,
        "cost": 340_000_000,
        "margin": 0.05,
        "rewardAccount": {"credential": {"keyHash": s4}, "network": "Testnet"},
        "owners": [s4],
        "relays": [{"single host address": {"IPv4": "192.0.2.10", "IPv6": None, "port": 3001}}],
        "metadata": {"url": "https://example.invalid/p4.json", "hash": h32("m7.4.18 meta 4")},
    }
    pools[p5] = {  # a script reward account, relays by name
        "poolId": p5,
        "vrf": h32("m7.4.18 vrf 5"),
        "blsKey": None,
        "pledge": 0,
        "cost": 170_000_000,
        "margin": 0.25,
        "accountAddress": {
            "credential": {"scriptHash": h28("m7.4.18 reward script")},
            "network": "Testnet",
        },
        "owners": [],
        "relays": [
            {"single host name": {"dnsName": "relay5.example.invalid", "port": 6000}},
            {"multi host name": {"dnsName": "pool5.example.invalid"}},
        ],
        "metadata": None,
    }
    stake.update({s4: p4, s5: p5, s6: p4})
    # A base address (header 0x00: key payment, key stake, network 0) staked by s4.
    funds["00" + h28("m7.4.18 payment 4") + s4] = POOL_FUNDS
    dreps[f"keyHash-{d4}"] = {
        "expiry": 900,
        "deposit": 1_000_000,
        "anchor": {"url": "https://example.invalid/d4.json", "dataHash": h32("m7.4.18 anchor 4")},
    }
    dreps[f"scriptHash-{d5_script}"] = {"expiry": 1100, "deposit": 2_000_000}
    funded = sorted(k.split("-", 1)[1] for k in delegs)
    delegs[f"keyHash-{funded[1]}"] = {"dRep": "drep-alwaysNoConfidence"}
    delegs[f"keyHash-{s4}"] = {"poolId": p5, "dRep": f"drep-keyHash-{d4}"}
    delegs[f"keyHash-{s5}"] = {"dRep": "drep-alwaysAbstain"}
    delegs[f"keyHash-{s6}"] = {"poolId": p5}
    delegs[f"scriptHash-{s7_script}"] = {"poolId": p4, "dRep": f"drep-scriptHash-{d5_script}"}
    sg["initialFunds"] = funds
    sg["staking"] = {"pools": pools, "stake": stake}
    cg["initialDReps"] = dreps
    cg["delegs"] = delegs
    sg_path.write_text(json.dumps(sg, indent=2) + "\n")
    cg_path.write_text(json.dumps(cg, indent=2) + "\n")
    cfg = env / "configuration.yaml"
    text = cfg.read_text()
    for era, path in (("Shelley", sg_path), ("Conway", cg_path)):
        text, n = re.subn(
            rf'("{era}GenesisHash": ")[0-9a-f]{{64}}', rf"\g<1>{blake2b_256(path)}", text
        )
        if n != 1:
            raise RuntimeError(f"{era}GenesisHash not found once in {cfg}")
    cfg.write_text(text)
    return {
        "forging_pools": forging,
        "added_pools": [p4, p5],
        "added_stake": [s4, s5, s6],
        "unregistered_delegator": f"scriptHash-{s7_script}",
        "added_dreps": [f"keyHash-{d4}", f"scriptHash-{d5_script}"],
        "initial_funds": len(funds),
        "stake": len(stake),
        "dreps": len(dreps),
        "delegs": len(delegs),
    }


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


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    out = p.parse_args().out
    env = out / "env"
    env.mkdir(parents=True, exist_ok=True)
    run("python3", "/opt/devnet/init_env.py", "--profile", "conway", "--out", str(env))
    require_conway_env(env)
    config = env / "configuration.yaml"
    content = legacy_genesis(env)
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
        listing = run("db-analyser", "--db", str(db), "--config", str(config),
                      "--show-slot-block-no")  # fmt: skip
        blocks = sorted(
            (int(s), int(b)) for b, s in re.findall(r"BlockNo (\d+)\tSlotNo (\d+)", listing)
        )
        if not blocks:
            raise RuntimeError(f"db-analyser listed no blocks:\n{listing}")
        (out / "snapshot").mkdir(exist_ok=True)
        first = blocks[0][0]
        snapshot = store_ledger(db, config, first, out)
        shutil.rmtree(out / "immutable", ignore_errors=True)
        shutil.copytree(db / "immutable", out / "immutable")
        (out / "chain.json").write_text(
            json.dumps(
                {
                    "chain_slots": CHAIN_SLOTS,
                    "blocks": [{"slot": s, "block_no": b} for s, b in blocks],
                    "snapshots": [{"slot": first, "snapshot": snapshot}],
                    "genesis": content,
                },
                indent=2,
            )
            + "\n"
        )
    finally:
        shutil.rmtree(db, ignore_errors=True)
        creds_file.unlink(missing_ok=True)
        # create-env keeps every key in a subdirectory of env/; only the top-level
        # genesis and configuration files stay.
        for d in env.iterdir():
            if d.is_dir():
                shutil.rmtree(d)
    files = sorted(
        str(f.relative_to(out))
        for sub in ("env", "immutable", "snapshot")
        for f in (out / sub).rglob("*")
        if f.is_file()
    ) + ["chain.json"]
    meta = {
        "module": "M7.4.18 (VNODE-559)",
        "producer": "genesis_staking_chain.py in vibe-devnet-init:11.2.4",
        "node_version": run("cardano-node", "--version").strip(),
        "db_analyser": "the image's release db-analyser and db-synthesizer (cardano-node 11.2.4)",
        "files_sha256": {f: hashlib.sha256((out / f).read_bytes()).hexdigest() for f in files},
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(json.dumps({"blocks": len(blocks), "first": blocks[0], "snapshot": snapshot, **content}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
