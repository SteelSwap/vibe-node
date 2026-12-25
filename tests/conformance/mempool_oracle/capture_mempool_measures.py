#!/usr/bin/env python3
"""Record a live cardano-node 11.2.4's mempool sizes, measures and protocol parameters together.

Module m7.8.3b (VNODE-694). ``packages/vibe-cardano/tests/mempool/test_capacity.py``
compares every component of vibe's ``computeMempoolCapacity`` (bytes, ExUnits
memory and steps, reference-script bytes) with what the node reports, with and
without a ``MempoolCapacityBytesOverride``. Each case is one node run, and the
node's own answers are recorded in that run: the LocalTxMonitor replies
``MsgReplyGetSizes`` and ``MsgReplyGetMeasures`` as the raw bytes the node
wrote, and ``cardano-cli conway query protocol-parameters`` and ``query tip``.

Run it on the devnet host under the devnet lock, from the shipped tree's root::

    infra/devnet/devnet-run --purpose "m7.8.3b mempool measures" --duration 20m \\
        -- python3 tests/conformance/mempool_oracle/capture_mempool_measures.py

then copy ``$DEVNET_LOG_DIR/$PROJECT-mempool-measures/measures_devnet.json`` to
``tests/conformance/vectors/mempool/measures_devnet.json``. The comparison
test skips while that file is absent.

Two modes. On the host (the default) it builds the devnet-init image (the
pinned 11.2.4 release binaries and Debian's python3, ``infra/devnet``; skip with
``--no-build``) and runs itself with ``--in-container`` in one network-less
container of it. In the container it reuses the m7.0.10b and m7.8.2a pieces in
``infra/ledger-oracle/scripts`` (mounted read-only): ``apply_tx_corpus.chain``
(a fresh ``conway`` profile environment from ``init_env.py --profile conway``
and a chain forged by ``db-synthesizer``, so the tip is a Conway block and
``query protocol-parameters`` answers) and the raw N2C session of
``n2c_session_capture`` (``NodeToClientV_23``). Every case then starts a
peerless, non-forging node on a fresh copy of the chain's ImmutableDB, with:

* ``v2``: the environment's own configuration, unchanged (the configuration of
  the frozen ``tests/conformance/vectors/network/n2c_sessions.jsonl``);
* ``legacy``: a legacy configuration built from cardano-node's own
  ``configuration/cardano/testnet-template-config.json`` (``TEMPLATE`` below)
  on the same genesis files and hashes, with ``MempoolCapacityBytesOverride``
  set when the case has one. The v2 schema is resolved by cardano-config
  (cardano-node ``Configuration/CardanoConfigAdapter.hs:164-166``), whose
  key is outside the vendored sources, and the ``--mempool-capacity-override``
  flag is deprecated (``Configuration/CardanoConfigCompare.hs:41-54``); the
  legacy key is the one the node parses (``POM.hs:473-485``), as
  ``vibe.tools.oracle.mempool_capacity_vectors`` already uses on 11.2.4.

The overrides hit the ``unitCount`` branches that matter for the non-byte
components (``Capacity.hs:79-90``): ``max 1`` (one unit), rounding up (five
units) and both ``Word32`` overflow cases (rounding down to 66575 and 66576
units, where the reference-script bytes wrap at ``Word32`` and the ExUnits do
not).

Wire formats: LocalTxMonitor ``MsgAcquire [1]``, ``MsgGetSizes [9]``,
``MsgGetMeasures [11]``, ``MsgRelease [3]``, ``MsgDone [0]`` and the replies
(ouroboros-network protocols/lib/Ouroboros/Network/Protocol/LocalTxMonitor/Codec.hs:59-113,
183-215); the measures map is ``mkMeasuresMap`` (ouroboros-consensus
Ouroboros/Consensus/MiniProtocol/LocalTxMonitor/Server.hs:105-140).

Standard library only, Python 3.11 syntax (the host's python3 and the image's
3.13). Every key, database and socket is deleted on the host when the run
ends; only the JSON is kept.
"""

from __future__ import annotations

import argparse
import calendar
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

LOCAL_TX_MONITOR = 9
IMAGE = "vibe-devnet-init:11.2.4"
OUT_NAME = "measures_devnet.json"
SCRIPT = "tests/conformance/mempool_oracle/capture_mempool_measures.py"
NODE_PORT = 3902

#: (label, configuration kind, MempoolCapacityBytesOverride: None = key absent).
CASES: tuple[tuple[str, str, int | None], ...] = (
    ("v2-env-default", "v2", None),
    ("legacy-default", "legacy", None),
    ("override-one-byte", "legacy", 1),
    ("override-rounds-up-to-five", "legacy", 300_000),
    ("override-just-overflows", "legacy", 2**32 - 64512 + 1),
    ("override-word32-max-overflows", "legacy", 2**32 - 1),
)

#: cardano-node configuration/cardano/testnet-template-config.json at the
#: 11.2.4 pin, without the genesis file names (set per environment),
#: ``DijkstraGenesisFile`` (the ``conway`` profile has no Dijkstra genesis) and
#: ``TraceOptions`` (``TRACE_OPTIONS`` below). The devnet host ships no
#: vendor/cardano-node, so the values are here; test_capacity.py checks them
#: against the vendored file.
TEMPLATE: dict[str, object] = {
    "ConsensusMode": "PraosMode",
    "ExperimentalHardForksEnabled": False,
    "ExperimentalProtocolsEnabled": True,
    "LastKnownBlockVersion-Alt": 0,
    "LastKnownBlockVersion-Major": 3,
    "LastKnownBlockVersion-Minor": 1,
    "LedgerDB": {
        "Backend": "V2InMemory",
        "QueryBatchSize": 100000,
        "Snapshots": {
            "MaxDelay": 1080,
            "MinDelay": 300,
            "NumOfDiskSnapshots": 2,
            "SlotOffset": 0,
            "SnapshotInterval": 4320,
        },
    },
    "MaxConcurrencyDeadline": 4,
    "RequiresNetworkMagic": "RequiresMagic",
    "TestAllegraHardForkAtEpoch": 0,
    "TestAlonzoHardForkAtEpoch": 0,
    "TestMaryHardForkAtEpoch": 0,
    "TestShelleyHardForkAtEpoch": 0,
    "TraceOptionForwarder": {"queueSize": 128, "maxReconnectDelay": 30},
    "TraceOptionMetricsPrefix": "cardano.node.metrics.",
    "TraceOptionResourceFrequency": 1000,
}
#: The trace options ``mempool_capacity_vectors`` runs 11.2.4 with: stdout only.
TRACE_OPTIONS = {
    "": {"backends": ["Stdout MachineFormat"], "detail": "DNormal", "severity": "Notice"}
}
GENESIS_KEYS = ("ByronGenesis", "ShelleyGenesis", "AlonzoGenesis", "ConwayGenesis")


def ltm_plan(send) -> None:
    """The LocalTxMonitor session of every case: acquire, sizes, measures, release, done."""
    send("StIdle", b"\x81\x01", "StAcquiring")
    send("StAcquired", b"\x81\x09", "StBusy GetSizes")
    send("StAcquired", b"\x81\x0b", "StBusy GetMeasures")
    send("StAcquired", b"\x81\x03", None)
    send("StIdle", b"\x81\x00", None)


def legacy_config(env: Path, override: int | None) -> dict[str, object]:
    """A legacy configuration on ``env``'s genesis files, from ``TEMPLATE``.

    The genesis files, their hashes, ``RequiresNetworkMagic`` and the
    ``Testing`` section (hard forks at epoch 0, no experimental forks) are the
    environment's v2 configuration's, so the ledger is the one the chain was
    forged on.
    """
    v2 = json.loads((env / "configuration.yaml").read_text())["Configuration"]
    proto, testing = v2["Protocol"], v2["Testing"]
    cfg: dict[str, object] = json.loads(json.dumps(TEMPLATE))
    for key in GENESIS_KEYS:
        cfg[f"{key}File"] = str(env / proto[f"{key}File"])
        cfg[f"{key}Hash"] = proto[f"{key}Hash"]
    cfg["RequiresNetworkMagic"] = proto["RequiresNetworkMagic"]
    cfg.update(testing)
    cfg["TraceOptions"] = TRACE_OPTIONS
    if override is not None:
        cfg["MempoolCapacityBytesOverride"] = override
    return cfg


# ---------------------------------------------------------------------------
# in the container
# ---------------------------------------------------------------------------


def _node_case(out: Path, label: str, config: Path, corpus, session) -> dict:
    """One peerless node on a fresh copy of ``obs-db``; its answers for the case."""
    meta = json.loads((out / "chain.json").read_text())
    work = out / "cases" / label
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    db = work / "db"
    shutil.copytree(out / "obs-db", db)
    topo = work / "topology.json"
    topo.write_text(json.dumps({"localRoots": [], "publicRoots": [], "useLedgerAfterSlot": -1}))
    sock = work / "node.socket"

    # Blocks must not be ahead of the wall clock when the node opens them.
    sg = json.loads((out / "env" / "shelley-genesis.json").read_text())
    start = calendar.timegm(time.strptime(sg["systemStart"], "%Y-%m-%dT%H:%M:%SZ"))
    ready_at = start + (meta["tip_slot"] + 50) * float(sg["slotLength"])
    if time.time() < ready_at:
        time.sleep(ready_at - time.time())

    log_path = work / "node.log"
    with log_path.open("w") as log:
        node = subprocess.Popen(
            [
                "cardano-node", "run", "--config", str(config), "--topology", str(topo),
                "--database-path", str(db), "--socket-path", str(sock),
                "--host-addr", "127.0.0.1", "--port", str(NODE_PORT),
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
        )  # fmt: skip
        try:
            cli_env = ["--testnet-magic", str(corpus.MAGIC), "--socket-path", str(sock)]
            deadline = time.time() + 300
            tip = None
            while time.time() < deadline:
                r = corpus.run("cardano-cli", "conway", "query", "tip", *cli_env, check=False)
                if r.returncode == 0:
                    tip = json.loads(r.stdout)
                    if tip.get("slot") == meta["tip_slot"] and tip.get("era") == "Conway":
                        break
                if node.poll() is not None:
                    break
                time.sleep(1)
            if not tip or tip.get("slot") != meta["tip_slot"]:
                tail = log_path.read_text()[-4000:]
                raise RuntimeError(f"{label}: tip {tip}, not {meta['tip_slot']}; log:\n{tail}")
            time.sleep(2)
            # str: socket.connect in the image's python3 takes no Path.
            rows = session(str(sock), corpus.MAGIC, LOCAL_TX_MONITOR, "local-tx-monitor", ltm_plan)
            pparams = json.loads(
                corpus.run(
                    "cardano-cli", "conway", "query", "protocol-parameters", *cli_env
                ).stdout
            )
            after = json.loads(
                corpus.run("cardano-cli", "conway", "query", "tip", *cli_env).stdout
            )
            if node.poll() is not None:
                raise RuntimeError(f"{label}: the node exited")
        finally:
            node.send_signal(signal.SIGINT)
            try:
                node.wait(timeout=60)
            except subprocess.TimeoutExpired:
                node.kill()
    shutil.rmtree(db, ignore_errors=True)
    return {"tip": after, "protocol_parameters": pparams, "local_tx_monitor": rows}


def in_container(out: Path, scripts: Path) -> None:
    """Forge the chain, run every case, write ``out/measures_devnet.json``."""
    sys.path.insert(0, str(scripts))
    import apply_tx_corpus as corpus  # noqa: PLC0415
    import n2c_session_capture as sessions  # noqa: PLC0415

    corpus.chain(out)
    env = out / "env"
    cases = []
    for label, kind, override in CASES:
        if kind == "v2":
            if override is not None:
                raise ValueError(f"{label}: a v2 case takes no override")
            config = env / "configuration.yaml"
        else:
            config = out / "cases" / f"{label}.config.json"
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text(json.dumps(legacy_config(env, override), indent=2) + "\n")
        answers = _node_case(out, label, config, corpus, sessions._session)
        cases.append({"label": label, "config": kind, "override": override, **answers})
        print(f"capture_mempool_measures: {label} done", flush=True)
    version = corpus.run("cardano-node", "--version").stdout.strip()
    doc = {
        "meta": {
            "script": SCRIPT,
            "target": "cardano-node 11.2.4",
            "node_version": version,
            "image": IMAGE,
            "handshake": "NodeToClientV_23",
            "network_magic": corpus.MAGIC,
            "profile": "conway",
            "chain": json.loads((out / "chain.json").read_text()),
        },
        "cases": cases,
    }
    (out / OUT_NAME).write_text(json.dumps(doc, indent=2) + "\n")
    os.system(f"chmod -R a+rX {out}")  # noqa: S605 - readable for the copy back


# ---------------------------------------------------------------------------
# on the host
# ---------------------------------------------------------------------------


def _cleanup(out: Path) -> None:
    """Keep only the JSON and the node logs: every database, socket and key goes."""
    for name in ("chain-db", "obs-db", "analyser-db", "snapshot", "observer", "tmp"):
        shutil.rmtree(out / name, ignore_errors=True)
    (out / "bulk-creds.json").unlink(missing_ok=True)
    for parent in (out / "cases", out / "env"):
        if parent.is_dir():
            for sub in parent.iterdir():
                if parent.name == "env" and sub.is_dir():
                    shutil.rmtree(sub, ignore_errors=True)  # the keys and certificates
                elif sub.is_dir():
                    shutil.rmtree(sub / "db", ignore_errors=True)
                    (sub / "node.socket").unlink(missing_ok=True)


def on_host(out: Path, build: bool) -> None:
    root = Path(__file__).resolve().parents[3]
    if build:
        subprocess.run(
            ["docker", "compose", "-f", "infra/devnet/docker-compose.yml", "build", "-q", "devnet-init"],
            check=True, cwd=root,
        )  # fmt: skip
    out.mkdir(parents=True, exist_ok=True)
    project = os.environ.get("PROJECT", "vibe")
    argv = [
        "docker", "run", "--rm", "--name", f"{project}-mempool-measures", "--network", "none",
        "--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp",
        "-v", f"{root / 'infra/ledger-oracle/scripts'}:/scripts:ro",
        "-v", f"{Path(__file__).resolve().parent}:/capture:ro",
        "-v", f"{out.resolve()}:/out",
        IMAGE, "python3", f"/capture/{Path(__file__).name}",
        "--in-container", "--out", "/out", "--scripts", "/scripts",
    ]  # fmt: skip
    try:
        subprocess.run(argv, check=True, cwd=root)
    finally:
        _cleanup(out)
    print(f"capture_mempool_measures: wrote {out / OUT_NAME}")
    print(f"copy it to tests/conformance/vectors/mempool/{OUT_NAME}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--out", type=Path, default=None, help="default $DEVNET_LOG_DIR/$PROJECT-mempool-measures"
    )
    ap.add_argument("--in-container", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--scripts", type=Path, default=Path("/scripts"), help=argparse.SUPPRESS)
    ap.add_argument(
        "--no-build", action="store_true", help="use the devnet-init image already built"
    )
    args = ap.parse_args(argv)
    if args.in_container:
        args.out.mkdir(parents=True, exist_ok=True)
        in_container(args.out, args.scripts)
        return 0
    out = args.out
    if out is None:
        log_dir, project = os.environ.get("DEVNET_LOG_DIR"), os.environ.get("PROJECT")
        if not log_dir or not project:
            ap.error("--out, or run me through infra/devnet/devnet-run")
        out = Path(log_dir) / f"{project}-mempool-measures"
    on_host(out, build=not args.no_build)
    return 0


if __name__ == "__main__":
    sys.exit(main())
