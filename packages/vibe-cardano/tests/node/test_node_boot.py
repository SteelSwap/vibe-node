"""The node's boot through ``open_chain_db`` over Haskell's own database (M7.6.9d).

``run_with`` (``runWith``'s storage half: ``stdWithCheckedDB``, ``withRegistry``,
``openChainDB``, ``continueWithCleanChainDB``; Node.hs:481-547, 822-848) runs
in-process with the production ``_open_node`` and a stub ``start_threads``, over
a writable copy of the frozen 11.2.4 devnet database
(``tests/conformance/vectors/block/devnet-conway-chain``: the ImmutableDB
Haskell wrote and db-analyser's ledger snapshots, under the node's layout
``immutable/`` and ``ledger/``). Three boots in a row:

1. a first start (no ``clean`` marker): ``ValidateAllChunks`` from chunk 0,
   the open traces in Haskell's order, the LedgerDB replayed from the 1293
   snapshot to db-analyser's header state at 1812; a ``SIGTERM`` (the handler's
   ``SystemExit(0)`` in the main thread) stops the stub thread, the registry
   frees ``closeDB`` after it, and the ``clean`` marker is written after that;
2. a clean start: only the most recent chunk is validated; a ChainDB linked
   thread fails with ``ChainDbFailure``, the failure reaches the main thread as
   ``ExceptionInLinkedThread`` (then Haskell's ``FsResourceDoesNotExist`` from
   the second marker removal) and no ``clean`` marker is written;
3. so the next start validates everything again.

Files the legacy boot read and the ported one must not (the Arrow
``ledger-snapshots/``, ``praos_state.cache.json`` empty and garbage,
``replay.checkpoint.json``, a legacy ``volatile/<hash>.block``) are planted
and left as they are; the boot's state is the same as without them.
"""

from __future__ import annotations

import _thread
import dataclasses
import shutil
import signal
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.node import protocol_info_cardano
from vibe.cardano.consensus.hardfork.cardano.protocol_params import protocol_params_from_files
from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state, encode_header_state
from vibe.cardano.network.block import Point
from vibe.cardano.node import chain_db_trace
from vibe.cardano.node import run as node_run
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.config import NodeConfig
from vibe.cardano.node.protocol.cardano import read_genesis_files
from vibe.cardano.storage.chain_db import background
from vibe.cardano.storage.chain_db import impl as chain_db_impl
from vibe.cardano.storage.chain_db.api import ChainDbFailure
from vibe.cardano.storage.chain_db.types import (
    ClosedDB,
    OpenedDB,
    OpenedImmutableDB,
    OpenedLgrDB,
    OpenedVolatileDB,
    StartedOpeningDB,
    StartedOpeningImmutableDB,
    StartedOpeningLgrDB,
    StartedOpeningVolatileDB,
    TraceImmutableDBEvent,
    TraceOpenEvent,
    TraceVolatileDBEvent,
)
from vibe.cardano.storage.fs.api import FsError, FsErrorType, MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db.types import ChunkValidationEvent, StartedValidatingChunk
from vibe.cardano.storage.volatile_db.types import InvalidFileNames
from vibe.core.resource_registry import ExceptionInLinkedThread

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[4]
CHAIN = ROOT / "tests/conformance/vectors/block/devnet-conway-chain"
MAGIC = 42  # the devnet's networkMagic (env/shelley-genesis.json)
#: db-analyser's snapshots the copy keeps: 1293 is the newest, so the boot replays to 1812.
KEPT_SNAPSHOTS = ("0_db-analyser", "671_db-analyser", "1293_db-analyser")
OPEN_ORDER = [
    StartedOpeningDB,
    StartedOpeningImmutableDB,
    OpenedImmutableDB,
    StartedOpeningVolatileDB,
    OpenedVolatileDB,
    StartedOpeningLgrDB,
    OpenedLgrDB,
    OpenedDB,
]
LEGACY_BLOCK = "ab" * 32 + ".block"


def _config(db: Path) -> NodeConfig:
    nc = build_node_configuration(["run", "--config", str(CHAIN / "env/configuration.yaml")])
    files = read_genesis_files(nc.protocol_config, nc.protocol_files)
    params = protocol_params_from_files(nc.protocol_config, files)
    genesis_dir = Path(nc.protocol_config.shelley.genesis_file).parent
    pinfo = protocol_info_cardano(io_has_fs(MountPoint(str(genesis_dir))), params)
    return NodeConfig(
        network_magic=MAGIC, db_path=db, cardano_protocol_params=params, protocol_info=pinfo
    )


def _database(tmp_path: Path) -> tuple[Path, dict[str, bytes]]:
    """The devnet database in the node's layout, with the legacy boot's files planted."""
    db = tmp_path / "db"
    shutil.copytree(CHAIN / "immutable", db / "immutable")
    for name in KEPT_SNAPSHOTS:
        shutil.copytree(CHAIN / "snapshot" / name, db / "ledger" / name)
    (db / "protocolMagicId").write_text(str(MAGIC))
    planted = {
        "ledger-snapshots/x.arrow": b"ARROW1\x00\x00 not a ledger state",
        "praos_state.cache.json": b"",
        "replay.checkpoint.json": b'{"slot": 999999, "hash": "00"}',
        f"volatile/{LEGACY_BLOCK}": (CHAIN / "foreign-body.cbor").read_bytes(),
    }
    for rel, data in planted.items():
        (db / rel).parent.mkdir(parents=True, exist_ok=True)
        (db / rel).write_bytes(data)
    return db, planted


def _haskell_1812() -> bytes:
    state = (CHAIN / "snapshot/1812_db-analyser/state").read_bytes()
    return encode_header_state(decode_ext_ledger_state(state).header_state)


class _Boot:
    """One ``run_with`` over the database, with a stub for the node's threads."""

    def __init__(self, db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.db = db
        self.trace: list[Any] = []
        self.log: list[str] = []
        self.observed: dict[str, Any] = {}
        self.started = threading.Event()
        monkeypatch.setattr(chain_db_trace, "node_chain_db_tracer", lambda: self.trace.append)
        monkeypatch.setattr(node_run._SHUTDOWN_MASK, "masked", False)
        real_close = chain_db_impl.close_db

        def close_db(h: Any) -> None:
            self.log.append(f"closeDB clean={'yes' if (db / 'clean').exists() else 'no'}")
            real_close(h)

        monkeypatch.setattr(chain_db_impl, "close_db", close_db)

    def start(self, stop: str) -> Any:
        def start_threads(config: NodeConfig, chain_db: Any, threads: Any) -> None:
            self.observed["header_state"] = encode_header_state(
                chain_db.get_current_ledger().header_state
            )
            self.observed["tip"] = chain_db.get_tip_point()

            def idle() -> None:
                threads.shutdown.wait()
                self.log.append("node thread stopped")

            threads.fork_linked_thread("stub-node", idle)
            self.started.set()
            if stop == "sigterm":
                threading.Timer(0.3, _thread.interrupt_main, (signal.SIGTERM,)).start()

        return start_threads

    def run(self, stop: str) -> BaseException:
        cfg = _config(self.db)
        previous = signal.getsignal(signal.SIGTERM)
        node_run.install_sig_term_handler()
        try:
            with pytest.raises(BaseException) as info:
                node_run.run_with(
                    self.db,
                    MAGIC,
                    lambda reg, clean: node_run._open_node(
                        cfg, reg, clean, start_threads=self.start(stop)
                    ),
                )
        finally:
            signal.signal(signal.SIGTERM, previous)
        return info.value

    def opens(self) -> list[type]:
        return [type(e.event) for e in self.trace if isinstance(e, TraceOpenEvent)]

    def validated_chunks(self) -> list[int]:
        return [
            e.event.event.chunk
            for e in self.trace
            if isinstance(e, TraceImmutableDBEvent)
            and isinstance(e.event, ChunkValidationEvent)
            and isinstance(e.event.event, StartedValidatingChunk)
        ]


def _failing_gc_runner(started: threading.Event) -> Any:
    """A GC runner that fails once the node's threads run (after ``continueWithCleanChainDB``)."""

    def run(*_args: Any, **_kw: Any) -> None:
        started.wait(30)
        raise ChainDbFailure("stub: the GC runner's store failed")

    return run


def test_the_boot_passes_the_query_batch_size_to_the_chain_db_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``updateChainDbDefaults`` applies ``updateQueryBatchSize srnQueryBatchSize``
    (Node.hs:1154-1164): the configured size reaches the LedgerDB arguments, and
    none keeps the default. The open itself is stopped before it touches the disk.
    """
    from vibe.cardano.node import chain_db_open
    from vibe.cardano.storage.ledger_db.args import RequestedQueryBatchSize

    class _Stop(Exception):  # noqa: N818 -- a control-flow signal, not an error
        pass

    seen: list[Any] = []

    def fake_open(*_args: Any, def_args: Any, **_kw: Any) -> Any:
        seen.append(def_args)
        raise _Stop

    monkeypatch.setattr(chain_db_open, "open_chain_db", fake_open)
    base = _config(tmp_path / "db")
    for qbs in (None, RequestedQueryBatchSize(7)):
        config = dataclasses.replace(base, query_batch_size=qbs)
        with pytest.raises(_Stop):
            node_run._open_node(config, None, True)  # type: ignore[arg-type]
    assert "lgr_query_batch_size" not in seen[0].lgr_overrides
    assert seen[1].lgr_overrides["lgr_query_batch_size"] == RequestedQueryBatchSize(7)


def test_three_boots_through_open_chain_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, planted = _database(tmp_path)
    want = _haskell_1812()
    last = max(int(p.name[:5]) for p in (db / "immutable").glob("*.chunk"))

    # 1. First start: no clean marker, so ValidateAll; SIGTERM ends it cleanly.
    boot = _Boot(db, monkeypatch)
    exc = boot.run("sigterm")
    assert isinstance(exc, SystemExit) and exc.code == 0
    assert boot.opens() == [*OPEN_ORDER, ClosedDB]
    assert boot.validated_chunks()[0] == 0
    assert boot.observed["header_state"] == want
    assert isinstance(boot.observed["tip"], Point) and boot.observed["tip"].slot == 1812
    # The node thread stopped, then the registry freed closeDB, then the marker.
    assert boot.log == ["node thread stopped", "closeDB clean=no"]
    assert (db / "clean").exists()
    # The legacy volatile file has no file id: traced and kept (State.hs:303-343).
    invalid = [
        e.event
        for e in boot.trace
        if isinstance(e, TraceVolatileDBEvent) and isinstance(e.event, InvalidFileNames)
    ]
    assert [p.fs_path_to_list[-1] for ev in invalid for p in ev.paths] == [LEGACY_BLOCK]

    # 2. Clean start: the most recent chunk only; a ChainDB thread's failure ends it.
    (db / "praos_state.cache.json").write_bytes(b"\x00garbage{")
    planted["praos_state.cache.json"] = b"\x00garbage{"
    with monkeypatch.context() as m:
        boot = _Boot(db, m)
        m.setattr(background, "gc_schedule_runner", _failing_gc_runner(boot.started))
        exc = boot.run("chaindb-failure")
    # The failure reached main as ExceptionInLinkedThread. On a clean start
    # ``removeMarkerOnUncleanShutdown`` then removes a marker that
    # ``continueWithCleanChainDB`` already removed, so FsResourceDoesNotExist
    # replaces it, as in Haskell (Recovery.hs:113-118, :127-133).
    assert isinstance(exc, FsError)
    assert exc.fs_error_type is FsErrorType.FS_RESOURCE_DOES_NOT_EXIST
    chain: list[BaseException] = []
    cur: BaseException | None = exc
    while cur is not None:
        chain.append(cur)
        cur = cur.__context__
    linked = next(e for e in chain if isinstance(e, ExceptionInLinkedThread))
    assert linked.label == "ChainDB.gcBlocksAndPerasScheduleRunner"
    assert isinstance(linked.exception, ChainDbFailure)
    assert boot.validated_chunks() == [last]
    assert boot.observed["header_state"] == want
    assert boot.log == ["node thread stopped", "closeDB clean=no"]
    assert not (db / "clean").exists()  # a ChainDB failure requires recovery

    # 3. So the next start validates everything again.
    boot = _Boot(db, monkeypatch)
    exc = boot.run("sigterm")
    assert isinstance(exc, SystemExit) and exc.code == 0
    assert boot.validated_chunks()[0] == 0
    assert boot.observed["header_state"] == want
    assert (db / "clean").exists()

    # The legacy boot's files were never read or rewritten.
    for rel, data in planted.items():
        assert (db / rel).read_bytes() == data, rel


# ---------------------------------------------------------------------------
# The whole node: the real threads, a local client, SIGTERM (M7.6.9d step 3)
# ---------------------------------------------------------------------------

_RESP = 0x8000
_N2C_V23 = 0x8000 | 23  # NodeToClientV_23 on the wire (Version.hs, nodeToClientVersionCodec)
_LOCAL_CHAIN_SYNC = 5


def _sdu(num: int, payload: bytes) -> bytes:
    import struct

    return struct.pack(">IHH", 0, num, len(payload)) + payload


def _read_message(sock: Any, num: int) -> Any:
    """One whole CBOR message on mini-protocol ``num`` (its SDUs concatenated until it decodes)."""
    import struct

    import cbor2

    buf = b""
    while True:
        head = b""
        while len(head) < 8:
            chunk = sock.recv(8 - len(head))
            assert chunk, "the node closed the connection"
            head += chunk
        _ts, word, n = struct.unpack(">IHH", head)
        body = b""
        while len(body) < n:
            chunk = sock.recv(n - len(body))
            assert chunk, "the node closed the connection"
            body += chunk
        assert word == _RESP | num, f"SDU {word:#06x}"
        buf += body
        try:
            return cbor2.loads(buf)
        except Exception:  # noqa: BLE001 - a message split across SDUs: read on
            continue


def _connect_local(path: str, timeout: float = 30.0) -> Any:
    """A connected ``AF_UNIX`` socket to the node's N2C ``path``, retried until it listens.

    The socket file exists from ``bind``, a moment before ``listen``
    (``asyncio``'s ``create_unix_server`` binds, then ``Server._start_serving``
    listens), and a ``connect`` in between is refused. So a missing file and
    ``ECONNREFUSED`` are retried until ``timeout``; the socket is returned with
    a 10 s timeout on each read.
    """
    import socket

    end = time.monotonic() + timeout
    while True:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(10)
            s.connect(path)
        except FileNotFoundError, ConnectionRefusedError:
            s.close()
            if time.monotonic() > end:
                raise
            time.sleep(0.02)
            continue
        except BaseException:
            s.close()
            raise
        return s


def test_a_local_client_waits_for_a_bound_socket_to_listen() -> None:
    """A socket bound but not yet listening refuses ``connect``; ``_connect_local`` waits for ``listen``."""
    import socket
    import tempfile

    short = Path(tempfile.mkdtemp(prefix="vn-bind-"))
    path = str(short / "node.socket")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(path)  # the file exists from here
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as early:
                with pytest.raises(ConnectionRefusedError):
                    early.connect(path)
            timer = threading.Timer(0.2, server.listen)
            timer.start()
            try:
                with _connect_local(path, timeout=10.0) as client:
                    assert client.getpeername() == path
            finally:
                timer.join()
    finally:
        shutil.rmtree(short, ignore_errors=True)


def _local_chain_sync_client(path: str, out: dict[str, Any]) -> None:
    """``N2C V23``, then local chain-sync from Origin: the initial rollback, then the first block."""
    import cbor2

    from vibe.cardano.network.block import ORIGIN
    from vibe.cardano.network.chainsync import encode_find_intersect, encode_request_next

    with _connect_local(path) as s:
        s.sendall(_sdu(0, cbor2.dumps([0, {_N2C_V23: [MAGIC, False]}])))
        out["handshake"] = _read_message(s, 0)
        s.sendall(_sdu(_LOCAL_CHAIN_SYNC, encode_find_intersect([ORIGIN])))
        out["intersect"] = _read_message(s, _LOCAL_CHAIN_SYNC)
        s.sendall(_sdu(_LOCAL_CHAIN_SYNC, encode_request_next()))
        out["first"] = _read_message(s, _LOCAL_CHAIN_SYNC)
        s.sendall(_sdu(_LOCAL_CHAIN_SYNC, encode_request_next()))
        out["second"] = _read_message(s, _LOCAL_CHAIN_SYNC)


@pytest.mark.parametrize("backend", ["in-memory", "sqlite"])
def test_the_whole_node_serves_a_local_client_and_stops_cleanly_on_sigterm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    backend: str,
) -> None:
    """The real ``start_threads`` (receive, serve, the block-fetch decision loop; no peers, no
    forging), a client, then ``SIGTERM``.

    The serve thread's N2C listener answers a local chain-sync client over
    the ported ChainDB (``aChainSyncServer``, NodeToClient.hs:438-453): the
    intersection at Origin, the follower's initial ``MsgRollBackward``, then
    the first block under ``tag 24``. ``SIGTERM`` then ends the node with
    status 0, the ``clean`` marker written, and no task left pending in any
    thread's loop (no ``Task was destroyed but it is pending!``). Run with
    each LedgerDB backend ``NodeConfig.ledger_db_backend`` selects; the sqlite
    one leaves its store under ``<db>/ledger/``.
    """
    import dataclasses
    import gc
    import logging
    import socket
    import tempfile

    import cbor2

    caplog.set_level(logging.ERROR, logger="asyncio")
    db, _planted = _database(tmp_path)
    short = Path(tempfile.mkdtemp(prefix="vn-boot-"))
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        cfg = dataclasses.replace(
            _config(db),
            host="127.0.0.1",
            port=port,
            socket_path=str(short / "node.socket"),
            ledger_db_backend=backend,
        )
        seen: dict[str, Any] = {}
        failures: list[BaseException] = []

        def start_threads(config: NodeConfig, chain_db: Any, threads: Any) -> None:
            node_run._start_node_threads(config, chain_db, threads)
            seen["threads"] = {t.name for t in threading.enumerate()}

            def client() -> None:
                try:
                    _local_chain_sync_client(str(short / "node.socket"), seen)
                except BaseException as e:  # noqa: BLE001 - reported by the test below
                    failures.append(e)
                finally:
                    _thread.interrupt_main(signal.SIGTERM)

            threading.Thread(target=client, name="test-n2c-client", daemon=True).start()

        previous = signal.getsignal(signal.SIGTERM)
        node_run.install_sig_term_handler()
        monkeypatch.setattr(node_run._SHUTDOWN_MASK, "masked", False)
        try:
            with pytest.raises(SystemExit) as info:
                node_run.run_with(
                    db,
                    MAGIC,
                    lambda reg, clean: node_run._open_node(
                        cfg, reg, clean, start_threads=start_threads
                    ),
                )
        finally:
            signal.signal(signal.SIGTERM, previous)
        assert not failures, failures
        assert info.value.code == 0
        # The kernel's GSM and decision loop are linked threads of the node's
        # registry (NodeKernel.hs:331-334, :372-381), beside the receive and serve
        # threads; SIGTERM ends the GSM too (its waits are interruptible).
        assert {
            "NodeKernel.GSM",
            "NodeKernel.blockFetchLogic",
            "vibe-receive",
            "vibe-serve",
        } <= seen["threads"]
        assert (db / "clean").exists()
        assert (db / "ledger" / "ledger-state-maps.sqlite").exists() == (backend == "sqlite")
        assert seen["handshake"][:2] == [1, _N2C_V23]
        msg_intersect_found, point, tip = seen["intersect"]
        assert msg_intersect_found == 5 and point == []
        assert tip[0][0] == 1812  # the ImmutableDB tip of the frozen chain
        assert seen["first"][0] == 3 and seen["first"][1] == []  # MsgRollBackward Origin
        assert seen["second"][0] == 2  # MsgRollForward of the first block
        assert isinstance(seen["second"][1], cbor2.CBORTag) and seen["second"][1].tag == 24
        gc.collect()
        assert not [r for r in caplog.records if "Task was destroyed" in r.getMessage()]
    finally:
        shutil.rmtree(short, ignore_errors=True)
