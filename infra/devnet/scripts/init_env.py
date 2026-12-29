"""Generate the devnet environment with cardano-testnet and apply a profile.

Runs inside the devnet-init container (stdlib only). The environment is
generated fresh at bring-up and never committed: genesis files, the node
configuration, every key and operational certificate, and the topologies.

Haskell counterpart: ``cardano-testnet create-env`` of cardano-node 11.2.4
(vendor/cardano-node/cardano-testnet/src/Parsers/Run.hs:72-97 and
Testnet/Start/Cardano.hs). Its output is a Dijkstra chain from epoch 0
(Testnet/Defaults.hs:222-226, Parsers/Cardano.hs:71): the ``Testing`` section
of the v2 configuration sets ``ExperimentalHardForksEnabled: true`` and
``TestDijkstraHardForkAtEpoch: 0``, and the Shelley genesis carries protocol
version 12.0. Dijkstra is outside the repair target, so the two Conway profiles
patch that output (rework plan §2.4, decision D1):

* ``conway``: drop ``TestDijkstraHardForkAtEpoch`` and the Dijkstra genesis,
  set ``ExperimentalHardForksEnabled: false`` and the Shelley genesis
  ``protocolVersion`` to 10.0 (cardano-testnet's Conway mapping). Headers then
  carry ProtVer 11.6, like preview and mainnet nodes
  (cardano-node/src/Cardano/Node/Protocol/Cardano.hs:192-194).
* ``conway-experimental``: drop ``TestDijkstraHardForkAtEpoch`` only, keep
  ``ExperimentalHardForksEnabled: true`` and set the Shelley genesis
  ``protocolVersion`` to 10.0 (header ProtVer 12.0, Conway ledger). The
  Dijkstra genesis stays: 11.2.4 refuses a configuration with experimental
  hard forks enabled and no ``DijkstraGenesisFile``/``DijkstraGenesisHash``
  ("The configuration is inconsistent"; the node's v2 configuration is
  resolved by cardano-config, CardanoConfigResolve.hs:189-203). Without the
  test hard-fork epoch, Dijkstra starts only on a protocol-version-12 update.
* ``testnet-default``: cardano-testnet's output unpatched (informational only;
  expected to fail until the upgrade track).

All three profiles rewrite the topologies from cardano-testnet's 127.0.0.1
ports to the compose service names, and restrict key file permissions.

``--ledgerdb-snapshots INTERVAL[,RATE_LIMIT]`` (default: the configuration as
generated) writes a LedgerDB snapshot policy into ``configuration.yaml``, so
that ledger snapshots are written often enough on a 0.1 s-slot devnet for the
power-loss lane's ``ledger-snapshot`` cuts to fire (VNODE-482): see
:func:`apply_ledger_snapshots`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

PROFILES = ("conway", "conway-experimental", "testnet-default")
NODE_PORT = 3001
# Pool i of cardano-testnet runs as this compose service. Pool 3 is vibe-node.
SERVICES = {1: "haskell-node-1", 2: "haskell-node-2", 3: "vibe-node"}
# Header protocol version each profile must produce (Cardano.hs:192-194).
EXPECTED_HEADER_PV = {
    "conway": [11, 6],
    "conway-experimental": [12, 0],
    "testnet-default": [12, 0],
}


def blake2b_256(path: Path) -> str:
    """Genesis hash as cardano-node computes it: Blake2b-256 of the file bytes."""
    return hashlib.blake2b(path.read_bytes(), digest_size=32).hexdigest()


def create_env(out: Path, args: argparse.Namespace) -> None:
    """Run ``cardano-testnet create-env`` into ``out``."""
    env = dict(os.environ)
    # Outside a cabal tree cardano-testnet needs the binaries named explicitly.
    env["CARDANO_CLI"] = shutil.which("cardano-cli") or "cardano-cli"
    env["CARDANO_NODE"] = shutil.which("cardano-node") or "cardano-node"
    cmd = [
        "cardano-testnet",
        "create-env",
        "--num-pool-nodes",
        "3",
        "--testnet-magic",
        str(args.testnet_magic),
        "--output",
        str(out),
    ]
    for flag, value in (
        ("--epoch-length", args.epoch_length),
        ("--slot-length", args.slot_length),
        ("--active-slots-coeff", args.active_slots_coeff),
        ("--num-dreps", args.num_dreps),
    ):
        if value is not None:
            cmd += [flag, str(value)]
    subprocess.run(cmd, check=True, env=env)


def apply_profile(out: Path, profile: str) -> None:
    """Patch cardano-testnet's output into ``profile``."""
    cfg_path = out / "configuration.yaml"  # JSON content, v2 schema
    cfg = json.loads(cfg_path.read_text())
    if profile != "testnet-default":
        testing = cfg["Configuration"]["Testing"]
        experimental = profile == "conway-experimental"
        testing.pop("TestDijkstraHardForkAtEpoch", None)
        testing["ExperimentalHardForksEnabled"] = experimental
        if not experimental:
            testing.pop("DijkstraGenesisFile", None)
            testing.pop("DijkstraGenesisHash", None)
            (out / "dijkstra-genesis.json").unlink(missing_ok=True)

        sg_path = out / "shelley-genesis.json"
        sg = json.loads(sg_path.read_text())
        sg["protocolParams"]["protocolVersion"] = {"major": 10, "minor": 0}
        sg_path.write_text(json.dumps(sg, indent=4) + "\n")
        cfg["Configuration"]["Protocol"]["ShelleyGenesisHash"] = blake2b_256(sg_path)
    cfg_path.write_text(json.dumps(cfg, indent=4) + "\n")


#: The snapshot policy's keys, as the 11.2.4 release's own v2 configuration
#: spells them (vendor/cardano-node/configuration/cardano/mainnet-config.json:113,
#: ``Configuration.Storage.LedgerDB.Snapshots``) and as vibe reads them
#: (vibe.cardano.node.cardano_config._snapshot_policy).
SNAPSHOT_KEYS = ("Interval", "RateLimit", "MinDelay", "MaxDelay")


def parse_ledger_snapshots(text: str) -> tuple[int, int]:
    """``INTERVAL[,RATE_LIMIT]`` -> (interval in slots, rate limit in seconds, default 0)."""
    parts = text.split(",")
    if len(parts) > 2 or not all(p.strip().isdigit() for p in parts):
        raise argparse.ArgumentTypeError(
            f"--ledgerdb-snapshots wants INTERVAL[,RATE_LIMIT] (whole numbers), not {text!r}"
        )
    interval, rate = int(parts[0]), int(parts[1]) if len(parts) == 2 else 0
    if interval <= 0:
        # cardano-node: "Non-positive SnapshotInterval" (POM.hs:494); the
        # envelope's Interval is a NonZero too (CardanoConfigAdapter.hs:250).
        raise argparse.ArgumentTypeError("--ledgerdb-snapshots: INTERVAL must be positive")
    return interval, rate


def apply_ledger_snapshots(out: Path, interval: int, rate_limit: int) -> dict:
    """Set ``Configuration.Storage.LedgerDB.Snapshots`` in ``configuration.yaml``.

    cardano-node 11.2.4 maps the envelope's policy onto ``SnapshotPolicyArgs``
    in ``fromCfgSnapshotPolicy``
    (vendor/cardano-node/cardano-node/src/Cardano/Node/Configuration/CardanoConfigAdapter.hs:244-267):
    ``Interval`` is in slots, ``RateLimit``, ``MinDelay`` and ``MaxDelay`` in
    seconds, and a key left out keeps the default, which is
    ``mithrilSnapshotPolicyArgs`` (ouroboros-consensus
    Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:672-686): 40k slots, a
    600 s rate limit and a 300 s to 6 h write delay. On the devnet (k = 5,
    0.1 s slots) that is a snapshot due every 20 s whose write waits at least
    5 minutes, so a power-loss cycle never sees one; both Haskell nodes trace
    ``ImplausibleSnapshotPolicy`` for it (``snapshotPolicyMismatches``,
    Snapshots.hs:776-790: the longest delay, and the rate limit, are at least
    the interval's wall-clock time).

    Here the delay range is 0 to 0 (write at once) and the rate limit is
    ``rate_limit`` (0, the default, disables it: Snapshots.hs:620-623). A rate
    limit at least the interval's wall-clock time is refused, since Haskell
    would trace it as implausible (RateLimitExceedsInterval). ``Offset`` and
    ``NumOfDiskSnapshots`` keep their defaults (0 and 2).
    """
    sg = json.loads((out / "shelley-genesis.json").read_text())
    interval_s = interval * float(sg["slotLength"])
    if rate_limit >= interval_s:
        raise SystemExit(
            f"init_env: --ledgerdb-snapshots rate limit {rate_limit}s is not below the interval "
            f"({interval} slots = {interval_s:g}s): Haskell traces ImplausibleSnapshotPolicy "
            "(RateLimitExceedsInterval)"
        )
    policy = dict(zip(SNAPSHOT_KEYS, (interval, rate_limit, 0, 0), strict=True))
    cfg_path = out / "configuration.yaml"  # JSON content, v2 schema
    cfg = json.loads(cfg_path.read_text())
    storage = cfg["Configuration"].setdefault("Storage", {})
    storage.setdefault("LedgerDB", {})["Snapshots"] = policy
    cfg_path.write_text(json.dumps(cfg, indent=4) + "\n")
    return policy


def rewrite_topologies(out: Path) -> None:
    """Point each node's local roots at the other pools' compose services."""
    for i, _service in SERVICES.items():
        node_dir = out / "node-data" / f"node{i}"
        topo_path = node_dir / "topology.json"
        topo = json.loads(topo_path.read_text())
        peers = [{"address": SERVICES[j], "port": NODE_PORT} for j in SERVICES if j != i]
        (root,) = topo["localRoots"]
        root["accessPoints"] = peers
        root["hotValency"] = root["warmValency"] = len(peers)
        topo_path.write_text(json.dumps(topo, indent=4) + "\n")
        (node_dir / "port").write_text(f"{NODE_PORT}\n")


def restrict_keys(out: Path) -> None:
    """cardano-node refuses signing keys readable by group or others."""
    for path in out.rglob("*"):
        if path.is_file() and path.suffix in (".skey", ".key", ".counter", ".cert"):
            path.chmod(0o600)


def main(argv: list[str] | None = None) -> int:
    """Generate (once) and print the environment summary."""
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--profile", choices=PROFILES, default="conway")
    p.add_argument("--out", type=Path, default=Path("/env"))
    p.add_argument("--testnet-magic", type=int, default=42)
    p.add_argument("--epoch-length", type=int)
    p.add_argument("--slot-length", type=float)
    p.add_argument("--active-slots-coeff", type=float)
    p.add_argument("--num-dreps", type=int)
    p.add_argument(
        "--ledgerdb-snapshots",
        dest="ledger_snapshots",
        type=parse_ledger_snapshots,
        metavar="INTERVAL[,RATE_LIMIT]",
        help="write a LedgerDB snapshot policy: every INTERVAL slots, written at once, "
        "rate limit RATE_LIMIT seconds (default 0: none)",
    )
    args = p.parse_args(argv)

    out: Path = args.out
    meta_path = out / "devnet.json"
    if meta_path.exists():
        print(f"environment already generated: {meta_path.read_text().strip()}")
        return 0
    staging = out / "generated"
    shutil.rmtree(staging, ignore_errors=True)
    create_env(staging, args)
    apply_profile(staging, args.profile)
    snapshots = None
    if args.ledger_snapshots is not None:
        snapshots = apply_ledger_snapshots(staging, *args.ledger_snapshots)
    rewrite_topologies(staging)
    restrict_keys(staging)
    for item in staging.iterdir():
        item.rename(out / item.name)
    staging.rmdir()

    sg = json.loads((out / "shelley-genesis.json").read_text())
    meta = {
        "profile": args.profile,
        "testnet_magic": args.testnet_magic,
        "epoch_length": sg["epochLength"],
        "slot_length": sg["slotLength"],
        "active_slots_coeff": sg["activeSlotsCoeff"],
        "system_start": sg["systemStart"],
        "security_param": sg["securityParam"],
        "genesis_protocol_version": sg["protocolParams"]["protocolVersion"],
        "expected_header_protocol_version": EXPECTED_HEADER_PV[args.profile],
    }
    if snapshots is not None:
        meta["ledger_snapshots"] = snapshots
    meta_path.write_text(json.dumps(meta) + "\n")
    print(json.dumps(meta))
    return 0


if __name__ == "__main__":
    sys.exit(main())
