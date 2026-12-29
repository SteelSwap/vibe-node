#!/usr/bin/env python3
"""cardano-cli 11.7.0.0 queries against an 11.2.4 node opened on a preview LedgerDB snapshot (M7.4.19).

Module M7.4.19 (VNODE-568, findings EPOCH-10 and LTX-MISS-4), the card's first
acceptance item: ``GetCurrentPParams``, ``GetStakeSnapshots``,
``GetStakeDistribution2``, ``GetGovState``, ``GetChainAccountState``
(``GetAccountState``), ``GetUTxOWhole`` and ``GetPoolState`` from a Haskell 11.2.4
node opened on the preview snapshot, through cardano-cli, against vibe's answers on
the same snapshot. This is the Haskell half; ``vibe.tools.oracle.preview_snapshot_queries``
is vibe's.

Runs inside the devnet-init image (the pinned 11.2.4 release binaries plus
Debian's python3; standard library only, no 3.14-only syntax), through
``preview_snapshot_cli_devnet.sh``: one network-less container.

The node's database is built from a seed directory (``--seed``, read only):
``db/ledger/<slot>/`` (the snapshot's ``state``, ``tables`` and ``meta``),
``db/immutable/`` holding only the chunk whose last block is the snapshot's tip
(its ``.chunk``, ``.primary`` and ``.secondary`` files as a Haskell node wrote
them), ``db/protocolMagicId`` and an empty ``db/clean``. With the clean marker the
ChainDB opens the ImmutableDB with ``ValidateMostRecentChunk``, which validates the
newest chunk only (ouroboros-consensus 88ae3dbc,
Storage/ImmutableDB/Impl/Validation.hs:271-298), so the ImmutableDB's tip is the
snapshot's tip, the LedgerDB loads the snapshot and replays no block, and every
query is answered at the snapshot's state. The seed is copied first, as the node
writes into its database.

The node runs with the published preview configuration
(``infra/preview-deploy/haskell-preview/config/``, unchanged) and a topology with no
peers, so its chain never moves; ``query tip`` before and after the commands checks
that. Every command runs as ``cardano-cli ... --socket-path <proxy>``: the proxy
forwards bytes verbatim and writes each connection's two byte streams to
``--out/streams/<command>.<n>.{c2s,s2c}.bin`` (SDU headers included; the offline
side splits them, network-mux Codec.hs:39-90).

Output in ``--out``: ``preview_cli.jsonl`` (one row per command: argv, exit code,
stdout or its SHA-256 and length past 1 MiB, stderr, the stream files),
``preview_cli.meta.json`` (versions, the seed's file hashes, the tips),
``streams/`` and ``node.log``.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path

MAGIC = 2
NODE_SOCKET = "/tmp/node.socket"
PROXY_SOCKET = "/tmp/proxy.socket"
STDOUT_LIMIT = 1 << 20
COMMAND_TIMEOUT = 1800.0
START_TIMEOUT = 1800.0

#: The card's queries, each by the cardano-cli command that sends it (the argv
#: Haskell's own ``hprop_cli_queries`` uses, cardano-testnet/test/cardano-testnet-test/
#: Cardano/Testnet/Test/Cli/Query.hs), and ``query tip`` before and after.
COMMANDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("query-tip-before", ("query", "tip")),
    ("query-protocol-parameters", ("query", "protocol-parameters")),  # GetCurrentPParams
    ("query-stake-snapshot-all", ("query", "stake-snapshot", "--all-stake-pools")),
    ("query-stake-distribution", ("query", "stake-distribution")),  # GetStakeDistribution2
    ("query-gov-state", ("query", "gov-state")),  # GetGovState
    ("query-treasury", ("query", "treasury")),  # GetAccountState
    ("query-pool-state-all", ("query", "pool-state", "--all-stake-pools")),  # GetPoolState
    ("query-utxo-whole", ("query", "utxo", "--whole-utxo", "--output-json")),  # GetUTxOWhole
    ("query-tip-after", ("query", "tip")),
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


class StreamProxy:
    """Accept on ``listen``; one upstream connection to ``upstream`` per client.

    Bytes go through verbatim, one ``recv`` at a time; each direction is also
    appended to its own file. The end of one direction is passed on as a half close.
    """

    def __init__(self, listen: str, upstream: str, out: Path) -> None:
        self.upstream, self.out = upstream, out
        self.label = "none"
        self.files: list[dict] = []
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self._count: dict[str, int] = {}
        with contextlib.suppress(FileNotFoundError):
            os.unlink(listen)
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(listen)
        self._server.listen(16)
        self._server.settimeout(0.2)
        self._stop = threading.Event()
        self._accept = threading.Thread(target=self._loop, daemon=True)
        self._accept.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                client, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            client.settimeout(None)
            with self._lock:
                n = self._count.get(self.label, 0)
                self._count[self.label] = n + 1
                stem = f"{self.label}.{n}"
                self.files.append({"label": self.label, "n": n, "stem": stem})
            up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            up.connect(self.upstream)
            for src, dst, d in ((client, up, "c2s"), (up, client, "s2c")):
                t = threading.Thread(
                    target=self._pump, args=(src, dst, self.out / f"{stem}.{d}.bin"), daemon=True
                )
                t.start()
                self._threads.append(t)

    @staticmethod
    def _pump(src: socket.socket, dst: socket.socket, path: Path) -> None:
        with path.open("wb") as f:
            try:
                while True:
                    try:
                        data = src.recv(1 << 16)
                    except OSError:
                        data = b""
                    if not data:
                        break
                    f.write(data)
                    try:
                        dst.sendall(data)
                    except OSError:
                        break
            finally:
                with contextlib.suppress(OSError):
                    dst.shutdown(socket.SHUT_WR)

    def drain(self, timeout: float = 60.0) -> None:
        deadline = time.monotonic() + timeout
        for t in list(self._threads):
            t.join(max(0.0, deadline - time.monotonic()))

    def close(self) -> None:
        self._stop.set()
        self._server.close()


def cli(*args: str, socket_path: str, timeout: float = 120.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "cardano-cli",
            "conway",
            *args,
            "--testnet-magic",
            str(MAGIC),
            "--socket-path",
            socket_path,
        ],
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def wait_for_tip(want_slot: int, node: subprocess.Popen) -> dict:
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        if node.poll() is not None:
            raise RuntimeError(f"cardano-node exited with {node.returncode}")
        if os.path.exists(NODE_SOCKET):
            r = cli("query", "tip", socket_path=NODE_SOCKET)
            if r.returncode == 0:
                tip = json.loads(r.stdout)
                if tip.get("slot") != want_slot:
                    raise RuntimeError(f"the node's tip is {tip}, not slot {want_slot}")
                return tip
        time.sleep(5)
    raise RuntimeError("the node did not answer query tip in time")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--seed", type=Path, required=True)
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    out = a.out
    streams = out / "streams"
    streams.mkdir(parents=True, exist_ok=True)
    seed_db = a.seed / "db"
    (snap,) = sorted((seed_db / "ledger").iterdir())
    want_slot = int(snap.name.split("_", 1)[0])
    seed_files = sorted(str(f.relative_to(a.seed)) for f in a.seed.rglob("*") if f.is_file())
    meta: dict = {
        "module": "M7.4.19 (VNODE-568)",
        "producer": "preview_snapshot_cli.py in vibe-devnet-init:11.2.4",
        "node_version": subprocess.run(
            ["cardano-node", "--version"], capture_output=True, text=True, check=True
        ).stdout.strip(),
        "cli_version": subprocess.run(
            ["cardano-cli", "--version"], capture_output=True, text=True, check=True
        ).stdout.strip(),
        "network_magic": MAGIC,
        "snapshot": snap.name,
        "seed_sha256": {f: sha256_file(a.seed / f) for f in seed_files},
        "config_sha256": {
            f.name: sha256_file(f) for f in sorted(a.config.iterdir()) if f.is_file()
        },
    }
    db = out / "db"
    shutil.rmtree(db, ignore_errors=True)
    shutil.copytree(seed_db, db)
    cfg = out / "cfg"
    shutil.rmtree(cfg, ignore_errors=True)
    shutil.copytree(a.config, cfg)
    # No peers at all: "bootstrapPeers": null is DontUseBootstrapPeers, which needs
    # no trustable local root (isValidTrustedPeerConfiguration, cardano-diffusion
    # Cardano/Network/Diffusion/Topology.hs:19-43; an empty list is UseBootstrapPeers []
    # and is refused at start), and a negative useLedgerAfterSlot is DontUseLedgerPeers.
    (cfg / "topology.json").write_text(
        json.dumps(
            {"bootstrapPeers": None, "localRoots": [], "publicRoots": [], "useLedgerAfterSlot": -1}
        )
    )
    log = (out / "node.log").open("wb")
    t0 = time.monotonic()
    node = subprocess.Popen(
        [
            "cardano-node",
            "run",
            "--database-path",
            str(db),
            "--socket-path",
            NODE_SOCKET,
            "--config",
            str(cfg / "config.json"),
            "--topology",
            str(cfg / "topology.json"),
            "--host-addr",
            "127.0.0.1",
            "--port",
            "3001",
            "+RTS",
            "-N4",
            "-RTS",
        ],  # fmt: skip
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    rows = []
    try:
        meta["tip_at_start"] = wait_for_tip(want_slot, node)
        meta["node_ready_s"] = round(time.monotonic() - t0)
        proxy = StreamProxy(PROXY_SOCKET, NODE_SOCKET, streams)
        for cid, argv in COMMANDS:
            proxy.label = cid
            t = time.monotonic()
            r = cli(*argv, socket_path=PROXY_SOCKET, timeout=COMMAND_TIMEOUT)
            proxy.drain()
            row = {
                "id": cid,
                "argv": [
                    "cardano-cli",
                    "conway",
                    *argv,
                    "--testnet-magic",
                    str(MAGIC),
                    "--socket-path",
                    "<socket>",
                ],  # fmt: skip
                "exit_code": r.returncode,
                "seconds": round(time.monotonic() - t, 1),
                "stderr": r.stderr.decode(errors="replace"),
                "streams": [f["stem"] for f in proxy.files if f["label"] == cid],
            }
            if len(r.stdout) > STDOUT_LIMIT:
                row["stdout_sha256"] = hashlib.sha256(r.stdout).hexdigest()
                row["stdout_len"] = len(r.stdout)
                if cid == "query-utxo-whole" and r.returncode == 0:
                    utxo = json.loads(r.stdout)
                    row["utxo_count"] = len(utxo)
                    row["utxo_lovelace"] = sum(int(v["value"]["lovelace"]) for v in utxo.values())
            else:
                row["stdout"] = r.stdout.decode(errors="replace")
            rows.append(row)
            print(f"{cid}: exit {r.returncode} in {row['seconds']} s", flush=True)
        proxy.close()
        tip_after = next(r for r in rows if r["id"] == "query-tip-after")
        meta["tip_at_end"] = (
            json.loads(tip_after["stdout"]) if tip_after["exit_code"] == 0 else None
        )
    finally:
        node.send_signal(signal.SIGINT)
        try:
            node.wait(300)
        except subprocess.TimeoutExpired:
            node.kill()
        log.close()
        shutil.rmtree(db, ignore_errors=True)
        shutil.rmtree(cfg, ignore_errors=True)
    meta["stream_sha256"] = {
        f.name: sha256_file(f) for f in sorted(streams.iterdir()) if f.is_file()
    }
    (out / "preview_cli.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (out / "preview_cli.meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    return 0 if all(r["exit_code"] == 0 for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
