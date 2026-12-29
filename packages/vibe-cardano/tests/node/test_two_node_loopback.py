"""Two real nodes over loopback TCP: a fresh node syncs Haskell's devnet chain from a serving one (M7.7.12c).

Each node is the real entry point, ``python -m vibe.cardano.node run`` with the
devnet's configuration (``tests/conformance/vectors/block/devnet-conway-chain``:
the ImmutableDB a Haskell 11.2.4 devnet wrote, to slot 1812, block 108), one
node per process because the run shell installs signal handlers and sizes the
thread stacks. Node A is keyless and serves a copy of that database; node B
starts on an empty database with A as its only local root. B's outbound
connection goes through the whole M7 N2N path: the static-peer connector, the
handshake on the bearer, the mux with Haskell's ingress budgets, the socket's
``ConnectionId``, the initiator apps on their own threads (chain-sync with the
Cardano header decoders and the slot-time header checks, block-fetch through
the kernel's decision loop, keep-alive), ``addFetchedBlock`` into ChainSel.

* B's tip, read over its N2C socket (local chain-sync, ``aChainSyncServer``,
  ``Ouroboros/Consensus/Network/NodeToClient.hs:438-453``), reaches A's; B logs the connect lines the devnet
  scripts parse, and no ``PeerSentAnInvalidBlockException``,
  ``ExceededTimeLimit`` or ``IngressQueueOverRun``.
* With two upstream peers (A and A2 serve the same database), both are asked
  for blocks and no block is asked of two live connections: two
  ``AddedFetchRequest`` traces (``blockFetchClientTracer``, ``TraceLabelPeer
  peer (AddedFetchRequest ...)``) of different connections overlap only when
  the decision that made the later one no longer saw the first connection
  (its chain-sync client had ended, so its blocks in flight no longer
  counted), read from that decision's ``PeersFetch`` trace (B runs with the
  decision logger at ``DEBUG``). That is the fetch decision's "not already
  in flight with another peer" in bulk sync (``fetchDecisions``), the LIVE-1
  check of ``docs/development/milestones.md`` over sockets.

B dials each server once and keeps the connection for the whole sync. The
devnet chain's 500-slot epochs put headers past the intersection ledger's
horizon a few times per sync (slots 505, 1023 and 1519). The chain-sync
client then waits for B's selection to move, as Haskell's ``readLedgerState``
does (``MiniProtocol/ChainSync/Client.hs:1786-1830``), instead of ending the
connection, so no ``PastHorizon`` line and no second connect appear.

Both nodes stop on ``SIGTERM`` with status 0.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.node.n2n_trace import BLOCK_FETCH_DECISION_LOGGER
from vibe.tools.devnet import live_fetch

from .test_node_boot import _LOCAL_CHAIN_SYNC, _N2C_V23, _connect_local, _read_message, _sdu

pytestmark = pytest.mark.timeout(300)

ROOT = Path(__file__).resolve().parents[4]
CHAIN = ROOT / "tests/conformance/vectors/block/devnet-conway-chain"
CONFIG = CHAIN / "env/configuration.yaml"
MAGIC = 42  # the devnet's networkMagic (env/shelley-genesis.json)
TIP_SLOT, TIP_BLOCK_NO = 1812, 108  # the frozen chain's ImmutableDB tip
#: db-analyser's newest snapshot below the tip: the serving node replays 1293 to 1812.
SNAPSHOT = "1293_db-analyser"
STARTED = "Node started: receive, serve and chainsel threads"
#: What B's log must not contain: a peer punished for an invalid block, a
#: protocol time limit, an ingress budget overrun.
FORBIDDEN = (
    "PeerSentAnInvalidBlockException",
    "ExceededTimeLimit",
    "IngressQueueOverRun",
    "PastHorizon",
)
#: ``python -m vibe.cardano.node`` with the decision logger at ``DEBUG`` first:
#: the node's own ``configure_logging`` sets only the root logger's level.
_DECISIONS_AT_DEBUG = (
    "import logging, runpy; "
    f"logging.getLogger({BLOCK_FETCH_DECISION_LOGGER!r}).setLevel(logging.DEBUG); "
    "runpy.run_module('vibe.cardano.node', run_name='__main__', alter_sys=True)"
)
SYNC_TIMEOUT = 180.0


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _serving_db(path: Path) -> Path:
    """Haskell's devnet ImmutableDB and its 1293 ledger snapshot, in the node's layout."""
    shutil.copytree(CHAIN / "immutable", path / "immutable")
    shutil.copytree(CHAIN / "snapshot" / SNAPSHOT, path / "ledger" / SNAPSHOT)
    (path / "protocolMagicId").write_text(str(MAGIC))
    return path


def _topology(path: Path, roots: list[int]) -> Path:
    """A topology whose one local-root group (trustable, all hot) is ``roots`` on loopback."""
    local_roots = (
        [
            {
                "accessPoints": [{"address": "127.0.0.1", "port": p} for p in roots],
                "advertise": False,
                "trustable": True,
                "hotValency": len(roots),
                "warmValency": len(roots),
            }
        ]
        if roots
        else []
    )
    path.write_text(
        json.dumps(
            {
                "bootstrapPeers": None,
                "localRoots": local_roots,
                "publicRoots": [],
                "useLedgerAfterSlot": -1,
            }
        )
    )
    return path


@dataclass
class _Node:
    """One ``python -m vibe.cardano.node run`` process; its log is a file."""

    name: str
    work: Path
    db: Path
    port: int
    roots: list[int] = field(default_factory=list)
    #: Log the fetch decision's ``PeersFetch`` (``DEBUG``) too.
    decisions: bool = False
    proc: subprocess.Popen[bytes] | None = None

    @property
    def socket_path(self) -> Path:
        return self.work / f"{self.name}.socket"

    @property
    def log_path(self) -> Path:
        return self.work / f"{self.name}.log"

    def log(self) -> str:
        return self.log_path.read_text(errors="replace") if self.log_path.exists() else ""

    def start(self) -> None:
        topology = _topology(self.work / f"{self.name}-topology.json", self.roots)
        entry = ["-c", _DECISIONS_AT_DEBUG] if self.decisions else ["-m", "vibe.cardano.node"]
        argv = [
            sys.executable,
            *entry,
            "run",
            "--config",
            str(CONFIG),
            "--topology",
            str(topology),
            "--database-path",
            str(self.db),
            "--socket-path",
            str(self.socket_path),
            "--host-addr",
            "127.0.0.1",
            "--port",
            str(self.port),
        ]
        with self.log_path.open("wb") as out:
            self.proc = subprocess.Popen(
                argv, stdout=out, stderr=subprocess.STDOUT, env=dict(os.environ), cwd=ROOT
            )

    def wait_started(self, timeout: float = 90.0) -> None:
        """Until the start-up line is logged and the N2C socket exists (the serve
        thread binds it after the line; :meth:`tip` waits for its ``listen``).
        """
        end = time.monotonic() + timeout
        while STARTED not in self.log() or not self.socket_path.exists():
            assert self.proc is not None
            if self.proc.poll() is not None:
                pytest.fail(f"{self.name} exited {self.proc.returncode}:\n{self.log()[-4000:]}")
            if time.monotonic() > end:
                pytest.fail(f"{self.name} did not start:\n{self.log()[-4000:]}")
            time.sleep(0.1)

    def tip(self) -> list[Any]:
        """``[[slot, hash], blockNo]`` (``[[], 0]`` at genesis) from N2C local chain-sync."""
        import cbor2

        from vibe.cardano.network.block import ORIGIN
        from vibe.cardano.network.chainsync import encode_find_intersect

        with _connect_local(str(self.socket_path)) as s:
            s.sendall(_sdu(0, cbor2.dumps([0, {_N2C_V23: [MAGIC, False]}])))
            _read_message(s, 0)
            s.sendall(_sdu(_LOCAL_CHAIN_SYNC, encode_find_intersect([ORIGIN])))
            msg = _read_message(s, _LOCAL_CHAIN_SYNC)
        assert msg[0] == 5, msg  # MsgIntersectFound Origin
        return list(msg[2])

    def stop(self) -> int | None:
        """``SIGTERM``, then the exit status (``None``: it had to be killed)."""
        if self.proc is None:
            return None
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                return self.proc.wait(30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(10)
                return None
        return self.proc.returncode


@pytest.fixture
def work() -> Iterator[Path]:
    # A short directory: a Unix socket path is limited to about 100 bytes.
    path = Path(tempfile.mkdtemp(prefix="vn-lb-"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _sync(work: Path, upstreams: int) -> tuple[_Node, list[_Node]]:
    """Start ``upstreams`` serving nodes and a fresh one rooted at all of them; wait for the sync."""
    servers = [
        _Node(f"a{i}", work, _serving_db(work / f"a{i}-db"), _free_port())
        for i in range(upstreams)
    ]
    fresh = _Node(
        "b",
        work,
        work / "b-db",
        _free_port(),
        roots=[a.port for a in servers],
        decisions=upstreams > 1,
    )
    nodes = [*servers, fresh]
    try:
        for a in servers:
            a.start()
        for a in servers:
            a.wait_started()
        want = servers[0].tip()
        assert want[0][0] == TIP_SLOT and want[1] == TIP_BLOCK_NO, want
        for a in servers[1:]:
            assert a.tip() == want
        fresh.start()
        fresh.wait_started()
        end = time.monotonic() + SYNC_TIMEOUT
        got = fresh.tip()
        while got != want:
            assert fresh.proc is not None and fresh.proc.poll() is None, fresh.log()[-4000:]
            if time.monotonic() > end:
                pytest.fail(f"b's tip {got} did not reach {want}:\n{fresh.log()[-6000:]}")
            time.sleep(0.5)
            got = fresh.tip()
    finally:
        statuses = {n.name: n.stop() for n in reversed(nodes)}
    assert statuses == {n.name: 0 for n in nodes}, (statuses, fresh.log()[-6000:])
    return fresh, servers


def _assert_clean_connects(fresh: _Node, servers: list[_Node]) -> None:
    log = fresh.log()
    for a in servers:
        # The lines infra/devnet/scripts/n2n_both_ways.sh and
        # tests/conformance/network_oracle/test_devnet_topology_dial.py parse.
        assert log.count(f"Peer 127.0.0.1:{a.port} connecting") == 1, "redialled"
        assert f"Peer 127.0.0.1:{a.port} connected (v" in log
    for needle in FORBIDDEN:
        assert needle not in log, needle


def _remote_port(peer: str) -> int:
    """The remote port of a ``ConnectionId`` printed as ``local-remote``."""
    return int(peer.rsplit(":", 1)[1])


def test_a_fresh_node_syncs_the_devnet_chain_from_a_serving_node(work: Path) -> None:
    fresh, servers = _sync(work, 1)
    _assert_clean_connects(fresh, servers)
    requests = live_fetch.parse(fresh.log()).requests
    assert requests, "no AddedFetchRequest trace"
    assert {_remote_port(r.peer) for r in requests} == {servers[0].port}


def test_two_upstream_peers_are_never_asked_for_the_same_block(work: Path) -> None:
    """No block in flight with a peer the decision still sees is asked of another peer (LIVE-1).

    The rule is :func:`vibe.tools.devnet.live_fetch.live1_violations`'s (the
    devnet battery step ``live_fetch.sh`` runs the same checker); B runs with
    the decision logger at ``DEBUG`` for the ``PeersFetch`` traces it reads.
    """
    fresh, servers = _sync(work, 2)
    _assert_clean_connects(fresh, servers)
    log = fresh.log()
    fetch = live_fetch.parse(log)
    # Bulk sync fetches from one peer at a time (``bfcMaxConcurrencyBulkSync = 1`` of
    # ``defaultBlockFetchConfiguration``, ouroboros-network
    # cardano-diffusion/lib/Cardano/Network/Diffusion/Configuration.hs:89-99), so how
    # the requests spread over A and A2 depends on timing; each goes to one of them.
    peers = {_remote_port(r.peer) for r in fetch.requests}
    assert peers and peers <= {a.port for a in servers}
    assert fetch.decisions, "no PeersFetch trace"
    assert not live_fetch.live1_violations(fetch)
    # The INFO-only rule the devnet step falls back to holds on the same real log.
    assert not live_fetch.in_flight_violations(fetch)
    # The checker's report over the same log, as the battery step reads it: the
    # decision rule, every range judged (the chain's slots are long past), and
    # LIVE-10 void, since neither server answers MsgNoBlocks. Both servers took
    # part (each in the decisions), and every trace line parsed.
    report = live_fetch.check(log)
    assert report["live1"]["rule"] == "decisions"
    assert report["live1"]["judged"] == len(fetch.requests)
    assert report["live1"]["peers_max"] == 2, report["live1"]
    assert report["counts"]["unparsed_event_lines"] == 0
    assert report["live1"]["verdict"] == "pass", report["live1"]
    assert report["live10"]["verdict"] == "void", report["live10"]
