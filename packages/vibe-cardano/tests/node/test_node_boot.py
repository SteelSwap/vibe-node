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
import shutil
import signal
import threading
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
