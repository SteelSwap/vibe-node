"""``openChainDB`` (m7.6.9c) opens a Haskell node database in place.

The database is the frozen db-synthesizer 11.2.4 devnet chain
``tests/conformance/vectors/block/devnet-conway-chain``: 37 ImmutableDB chunks
holding 109 Conway blocks up to slot 1812 (every body empty), and the
LedgerDB snapshots db-analyser 11.2.4 wrote at slots 0, 671, 1293 and 1812
(``snapshot/*_db-analyser``). ``env/`` is its node configuration.

:func:`~vibe.cardano.node.chain_db_open.open_chain_db` runs as the node will at
the 6.9d cutover: ``protocol_info_cardano`` of ``env/`` (``pInfoConfig``,
``pInfoInitLedger``), the storage config of its genesis files, the
ImmutableDB on ``immutable/`` and the LedgerDB on the snapshots directory,
both through a read-only view (nothing in the vector directory may change;
any write raises), and a fresh VolatileDB in memory (the frozen database has
none). The checks are Haskell's:

* ``initialize`` (Storage/LedgerDB/API.hs:586-639, ``tryNewestFirst``) picks
  the newest snapshot it is given: with 1812 hidden, 1293, and replays the
  ImmutableDB from there to chain.json's tip, one ``ReplayedBlock`` per
  block (``replayStartingWith``, API.hs:664-707), across the 1500 epoch
  boundary;
* the LedgerDB tip's ``encodeHeaderState`` (HeaderValidation.hs:728-739) is
  db-analyser's at slot 1812, byte for byte;
* ``openDBInternal``'s open traces come in Haskell's order (Impl.hs:165-231),
  the ImmutableDB tip is chain.json's, and ``initialChainSelection`` over an
  empty VolatileDB leaves ``cdbChain`` empty at the ImmutableDB tip;
* the per-database events reach the ChainDB tracer wrapped in their
  ``TraceEvent`` constructors (``updateTracer``, Args.hs:249-264).

The era ledger is the test-only reapply-only placeholder (M7.4.25 replaces
it), installed in the test only: the replay moves the ledger tip and the
header state but does not run the ledger rules, which this chain (empty
bodies) does not need.

Findings: RUN-2, RUN-M1, EPOCH-17, CDB-03 (library form; they close live at
the 6.9d cutover).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.cardano.node import ProtocolInfo, protocol_info_cardano
from vibe.cardano.consensus.hardfork.cardano.protocol_params import protocol_params_from_files
from vibe.cardano.consensus.hardfork.combinator import ledger as hfl
from vibe.cardano.consensus.hardfork.combinator.reapply_only import ReapplyOnlyEraLedger
from vibe.cardano.consensus.ledger.extended import ComputeLedgerEvents
from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state, encode_header_state
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import HardForkBlock
from vibe.cardano.network.block import Point
from vibe.cardano.node import chain_db_open as cdo
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.protocol.cardano import read_genesis_files
from vibe.cardano.storage.chain_db.args import (
    ChainDbArgs,
    RelativeMountPoint,
    default_args,
    update_query_batch_size,
    update_snapshot_policy_args,
    update_tracer,
)
from vibe.cardano.storage.chain_db.types import (
    OpenedDB,
    OpenedImmutableDB,
    OpenedLgrDB,
    OpenedVolatileDB,
    StartedOpeningDB,
    StartedOpeningImmutableDB,
    StartedOpeningLgrDB,
    StartedOpeningVolatileDB,
    TraceImmutableDBEvent,
    TraceLedgerDBEvent,
    TraceOpenEvent,
    TraceVolatileDBEvent,
)
from vibe.cardano.storage.fs.api import MountPoint, mk_fs_path
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db.api import BlockComponent
from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info
from vibe.cardano.storage.immutable_db.types import ValidationPolicy
from vibe.cardano.storage.ledger_db import open_db as open_db_module
from vibe.cardano.storage.ledger_db.api import (
    DiskSnapshot,
    InitFromSnapshot,
    ReplayedBlock,
    TraceReplayProgressEvent,
)
from vibe.cardano.storage.ledger_db.open_db import LedgerReplayEvent
from vibe.cardano.storage.volatile_db.types import BlockValidationPolicy
from vibe.cardano.testing.fakes.fs import SimHasFS
from vibe.cardano.testing.fakes.read_only_fs import ReadOnlyHasFS
from vibe.core.resource_registry import with_registry

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[4]
CHAIN = ROOT / "tests/conformance/vectors/block/devnet-conway-chain"
SNAPS = ("0_db-analyser", "671_db-analyser", "1293_db-analyser", "1812_db-analyser")


@pytest.fixture(scope="module")
def pinfo_and_storage() -> tuple[ProtocolInfo, cdo.NodeStorageConfig]:
    nc = build_node_configuration(["run", "--config", str(CHAIN / "env/configuration.yaml")])
    files = read_genesis_files(nc.protocol_config, nc.protocol_files)
    params = protocol_params_from_files(nc.protocol_config, files)
    genesis_dir = Path(nc.protocol_config.shelley.genesis_file).parent
    pinfo = protocol_info_cardano(io_has_fs(MountPoint(str(genesis_dir))), params)
    return pinfo, cdo.cardano_storage_config(params)


def _blocks() -> list[dict[str, Any]]:
    return json.loads((CHAIN / "chain.json").read_text())["blocks"]  # type: ignore[no-any-return]


def _haskell(slot: int) -> Any:
    return decode_ext_ledger_state((CHAIN / "snapshot" / f"{slot}_db-analyser/state").read_bytes())


class _InPlace:
    """The frozen database as a node's ``db/``: ``immutable/`` and ``ledger/`` read-only."""

    def __init__(self, visible: tuple[str, ...], immutable: Path | None = None) -> None:
        self.imm: Any = (
            ReadOnlyHasFS(io_has_fs(MountPoint(str(CHAIN / "immutable"))))
            if immutable is None
            else io_has_fs(MountPoint(str(immutable)))
        )
        self.ledger = ReadOnlyHasFS(
            io_has_fs(MountPoint(str(CHAIN / "snapshot"))),
            hidden=[s for s in SNAPS if s not in visible],
        )
        self.volatile = SimHasFS()
        self.gsm = SimHasFS()

    def mk_imm_fs(self, rel: RelativeMountPoint) -> Any:
        assert rel.path == "immutable"
        return self.imm

    def mk_vol_fs(self, rel: RelativeMountPoint) -> Any:
        return {"volatile": self.volatile, "ledger": self.ledger, "gsm": self.gsm}[rel.path]


def _open(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
    fs: _InPlace,
    trace: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    reg: Any,
    customise: Any = lambda a: a,
) -> tuple[Any, ChainDbArgs, Any, list[Any]]:
    pinfo, storage = pinfo_and_storage
    init_logs: list[Any] = []
    initialize = open_db_module.initialize

    def spy(*a: Any, **kw: Any) -> Any:
        # ``openDBInternal`` drops the ``InitLog``; keep it for the test.
        log, db0 = initialize(*a, **kw)
        init_logs.append(log)
        return log, db0

    monkeypatch.setattr(open_db_module, "initialize", spy)
    defaults = cdo.update_chain_db_defaults(default_args(), tracer=trace.append)
    with hfl.with_era_ledgers({CardanoEra.CONWAY: ReapplyOnlyEraLedger("Conway")}):
        db, args, internal = cdo.open_chain_db_internal(
            reg,
            pinfo.pinfo_config,
            pinfo.pinfo_init_ledger,
            fs.mk_imm_fs,
            fs.mk_vol_fs,
            storage,
            def_args=defaults,
            customise=customise,
            launch_bg_tasks=False,
        )
    return db, args, internal, init_logs


def test_storage_config_is_the_chains(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
) -> None:
    """``nodeImmutableDbChunkInfo``: Byron's ``10 * k`` = 50 slots (k = 5), as the chunks Haskell wrote."""
    _, storage = pinfo_and_storage
    assert storage.chunk_info == cardano_chunk_info(5)
    assert storage.integrity.slots_per_kes_period == 129600


def test_open_in_place_replays_from_1293_to_haskells_1812_header_state(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With ``1812_db-analyser`` absent, ``tryNewestFirst`` loads 1293 and replays to the tip."""
    blocks = _blocks()
    h1812 = _haskell(1812).header_state.header_state_tip
    tip = Point(h1812.ann_tip_slot_no, h1812.ann_tip_info.tip_info)
    assert (tip.slot, h1812.ann_tip_block_no) == (blocks[-1]["slot"], blocks[-1]["block_no"])
    fs = _InPlace(visible=SNAPS[:3])
    trace: list[Any] = []
    with with_registry() as reg:
        db, args, _internal, init_logs = _open(pinfo_and_storage, fs, trace, monkeypatch, reg)
        try:
            # tryNewestFirst over 1293, 671, 0: the newest loads.
            h1293 = _haskell(1293).header_state.header_state_tip
            assert [type(x) for x in init_logs] == [InitFromSnapshot]
            assert init_logs[0].snapshot == DiskSnapshot(1293, "db-analyser")
            assert init_logs[0].point.slot == h1293.ann_tip_slot_no == 1293
            # One ReplayedBlock per block after 1293, up to chain.json's tip.
            replayed = [
                e.event.event.event
                for e in trace
                if isinstance(e, TraceLedgerDBEvent)
                and isinstance(e.event, LedgerReplayEvent)
                and isinstance(e.event.event, TraceReplayProgressEvent)
                and isinstance(e.event.event.event, ReplayedBlock)
            ]
            assert [r.point.slot for r in replayed] == [
                b["slot"] for b in blocks if b["slot"] > 1293
            ]
            # The LedgerDB tip's header state is db-analyser's at 1812, byte for byte.
            st = db.get_current_ledger()
            assert encode_header_state(st.header_state) == encode_header_state(
                _haskell(1812).header_state
            )
            # The ImmutableDB tip is chain.json's; cdbChain is empty there.
            assert db.get_tip_point() == tip
            assert db.get_current_chain().length() == 0
            opens = [e.event for e in trace if isinstance(e, TraceOpenEvent)]
            assert [type(e) for e in opens] == [
                StartedOpeningDB,
                StartedOpeningImmutableDB,
                OpenedImmutableDB,
                StartedOpeningVolatileDB,
                OpenedVolatileDB,
                StartedOpeningLgrDB,
                OpenedLgrDB,
                OpenedDB,
            ]
            assert opens[2].immutable_tip == tip
            # updateTracer: every database's events reach the ChainDB tracer.
            assert any(isinstance(e, TraceImmutableDBEvent) for e in trace)
            # (an empty VolatileDB traces nothing on open: its tracer is checked directly).
            args.vol_db_args.tracer("probe")
            assert trace[-1] == TraceVolatileDBEvent("probe")
            # The stores hold the ported block type, with getHeader.
            blk = asyncio.run(
                db.get_block_component(BlockComponent.GET_BLOCK, RealPoint(tip.slot, tip.hash))
            )
            assert type(blk) is HardForkBlock
            assert blk.get_header().get_header_fields().hash == tip.hash
            assert (
                args.imm_db_args.validation_policy == ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK
            )
            assert args.vol_db_args.validation_policy == BlockValidationPolicy.NO_VALIDATION
            # configLedgerDb cfg evs (Args.hs:221-224): k = 5, the defaults' OmitLedgerEvents.
            lgr_cfg = args.lgr_db_args.lgr_config
            assert lgr_cfg.ledger_db_cfg_sec_param == 5
            assert (
                lgr_cfg.ledger_db_cfg_compute_ledger_events == ComputeLedgerEvents.OmitLedgerEvents
            )
            # The updates work on the complete arguments too (Args.hs:249-278).
            other: list[Any] = []
            done = update_tracer(other.append, args)
            done.imm_db_args.tracer("i")
            done.vol_db_args.tracer("v")
            done.lgr_db_args.lgr_tracer("l")
            assert done.specific.tracer == other.append
            assert other == [
                TraceImmutableDBEvent("i"),
                TraceVolatileDBEvent("v"),
                TraceLedgerDBEvent("l"),
            ]
            assert update_query_batch_size(9, args).lgr_db_args.lgr_query_batch_size == 9
            policy = object()
            assert (
                update_snapshot_policy_args(policy, args).lgr_db_args.lgr_snapshot_policy_args
                is policy
            )
            assert args.lgr_db_args.lgr_query_batch_size != 9
            # Nothing in the vector directory was written: the view refuses writes,
            # and the ImmutableDB opened its current chunk for appending (read-only).
            assert fs.imm.write_opens
            assert fs.ledger.write_opens == []
        finally:
            asyncio.run(db.close_db())


BG_THREADS = (
    "ChainDB.addBlockRunner",
    "ChainDB.ledgerDbTaskWatcher",
    "ChainDB.gcBlocksAndPerasScheduleRunner",
    "ChainDB.copyToImmutableDBRunner",
)
"""``launchBgTasks``' threads (Background.hs:96-143; ``snapshotRunner`` is M7.6.7c)."""


def _bg_threads() -> list[str]:
    return sorted(t.name for t in threading.enumerate() if t.name in BG_THREADS)


def test_open_chain_db_launches_the_background_threads_and_closes(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
) -> None:
    """``openChainDB`` is ``openDBInternal args True`` (Node.hs:850-883, Impl.hs:141-148).

    The entry point the 6.9d boot calls: the background threads run, the
    returned arguments are what ``customiseArgs`` returned, and ``closeDB``
    stops the threads. The ``cdbChain`` of this database is empty, so no
    copy to the ImmutableDB starts, and the LedgerDB's ``tryTakeSnapshot``
    (still M7.6.7c in V2) is never reached.
    """
    pinfo, storage = pinfo_and_storage
    fs = _InPlace(visible=SNAPS)
    customised: list[ChainDbArgs] = []

    def customise(a: ChainDbArgs) -> ChainDbArgs:
        customised.append(dataclasses.replace(a))
        return customised[-1]

    assert _bg_threads() == []
    with with_registry() as reg:
        with hfl.with_era_ledgers({CardanoEra.CONWAY: ReapplyOnlyEraLedger("Conway")}):
            db, args = cdo.open_chain_db(
                reg,
                pinfo.pinfo_config,
                pinfo.pinfo_init_ledger,
                fs.mk_imm_fs,
                fs.mk_vol_fs,
                storage,
                def_args=cdo.update_chain_db_defaults(default_args(), tracer=lambda _e: None),
                customise=customise,
            )
        try:
            assert len(customised) == 1 and args is customised[0]
            assert _bg_threads() == sorted(BG_THREADS)
            h1812 = _haskell(1812).header_state.header_state_tip
            assert db.get_tip_point() == Point(1812, h1812.ann_tip_info.tip_info)
        finally:
            asyncio.run(db.close_db())
        deadline = time.monotonic() + 5
        while _bg_threads() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert _bg_threads() == []
        assert fs.ledger.write_opens == []


def test_open_in_place_at_the_newest_snapshot_replays_nothing(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All four snapshots visible: 1812 is at the ImmutableDB tip, ``InitFromSnapshot`` and no replay
    (API.hs:626-633); the volatile tip is db-analyser's 1812 header state.
    """
    fs = _InPlace(visible=SNAPS)
    trace: list[Any] = []
    with with_registry() as reg:
        db, _args, _internal, init_logs = _open(pinfo_and_storage, fs, trace, monkeypatch, reg)
        try:
            assert [x.snapshot for x in init_logs] == [DiskSnapshot(1812, "db-analyser")]
            assert not any(
                isinstance(e, TraceLedgerDBEvent)
                and isinstance(e.event, LedgerReplayEvent)
                and isinstance(e.event.event, TraceReplayProgressEvent)
                for e in trace
            )
            assert encode_header_state(db.get_current_ledger().header_state) == (
                encode_header_state(_haskell(1812).header_state)
            )
        finally:
            asyncio.run(db.close_db())


def test_maybe_validate_all_after_an_unclean_shutdown_validates_every_chunk(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """``maybeValidateAll`` (Node.hs:516-522): unclean, both stores validate everything.

    Every chunk Haskell wrote passes ``ValidateAllChunks``: the open keeps all
    109 blocks, and the files come out byte for byte as Haskell wrote them.
    The one write is Haskell's own: chunk 0's secondary index is rewritten
    (``RewriteSecondaryIndex 0``) with the same bytes, because ``fixupEBB``
    (ImmutableDB/Impl/Validation.hs:547-553) reads the first entry of chunk 0
    as ``EBB 0`` and the parsed block is ``Block 0`` (no Byron era on this
    devnet), so ``entriesFromSecondaryIndex /= entries`` (Validation.hs:450-455).
    The ImmutableDB is a copy for this reason; the read-only view refuses
    that rewrite.
    """
    import shutil

    from vibe.cardano.storage.immutable_db.types import RewritePrimaryIndex, RewriteSecondaryIndex

    imm = tmp_path / "immutable"
    shutil.copytree(CHAIN / "immutable", imm)
    before = {p.name: p.read_bytes() for p in sorted(imm.iterdir())}
    fs = _InPlace(visible=SNAPS, immutable=imm)
    trace: list[Any] = []
    with with_registry() as reg:
        db, args, _internal, _logs = _open(
            pinfo_and_storage, fs, trace, monkeypatch, reg, cdo.maybe_validate_all(False)
        )
        try:
            assert args.imm_db_args.validation_policy == ValidationPolicy.VALIDATE_ALL_CHUNKS
            assert args.vol_db_args.validation_policy == BlockValidationPolicy.VALIDATE_ALL
            h1812 = _haskell(1812).header_state.header_state_tip
            assert db.get_tip_point() == Point(1812, h1812.ann_tip_info.tip_info)
        finally:
            asyncio.run(db.close_db())
    rewrites = [
        e.event.event
        for e in trace
        if isinstance(e, TraceImmutableDBEvent)
        and isinstance(
            getattr(e.event, "event", None), RewriteSecondaryIndex | RewritePrimaryIndex
        )
    ]
    assert [(type(r).__name__, int(r.chunk)) for r in rewrites] == [("RewriteSecondaryIndex", 0)]
    assert {p.name: p.read_bytes() for p in sorted(imm.iterdir())} == before
    assert cdo.maybe_validate_all(True)(args) is args


def test_the_read_only_view_refuses_the_validate_all_rewrite(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Negative control: in place, ``ValidateAllChunks``' rewrite of chunk 0 is refused."""
    from vibe.cardano.storage.immutable_db.api import FileSystemError

    fs = _InPlace(visible=SNAPS)
    with with_registry() as reg, pytest.raises(FileSystemError, match="read-only view"):
        _open(pinfo_and_storage, fs, [], monkeypatch, reg, cdo.maybe_validate_all(False))


def test_update_chain_db_defaults_follows_node_hs() -> None:
    """``updateChainDbDefaults`` (Node.hs:1154-1164): the override validates all; the tracer wraps."""
    trace: list[Any] = []
    plain = cdo.update_chain_db_defaults(default_args(), tracer=trace.append)
    assert "validation_policy" not in plain.imm_overrides
    assert plain.specific.tracer == trace.append
    plain.imm_overrides["tracer"]("i")
    plain.lgr_overrides["lgr_tracer"]("l")
    assert trace == [TraceImmutableDBEvent("i"), TraceLedgerDBEvent("l")]
    assert "lgr_snapshot_policy_args" not in plain.lgr_overrides
    assert "lgr_query_batch_size" not in plain.lgr_overrides
    policy = object()
    forced = cdo.update_chain_db_defaults(
        default_args(),
        tracer=trace.append,
        validate_override=True,
        query_batch_size=7,
        snapshot_policy_args=policy,
    )
    assert forced.imm_overrides["validation_policy"] == ValidationPolicy.VALIDATE_ALL_CHUNKS
    assert forced.vol_overrides["validation_policy"] == BlockValidationPolicy.VALIDATE_ALL
    assert forced.lgr_overrides["lgr_query_batch_size"] == 7
    assert forced.lgr_overrides["lgr_snapshot_policy_args"] is policy


def test_std_mk_chain_db_has_fs_mounts_each_relative_path(tmp_path: Path) -> None:
    """``rootPath </> relPath`` (Node.hs:1035-1040)."""
    mk = cdo.std_mk_chain_db_has_fs(tmp_path)
    for rel in ("immutable", "volatile", "ledger", "gsm"):
        (tmp_path / rel).mkdir()
        fs = mk(RelativeMountPoint(rel))
        assert fs.unsafe_to_file_path(mk_fs_path(["x"])) == str(tmp_path / rel / "x")


def test_genesis_ledger_splits_the_tables_off(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
) -> None:
    """``lgrGenesis``: the genesis state without tables, and its ``ValuesMK`` as a mapping."""
    from vibe.cardano.consensus.ledger.tables import iter_tables

    pinfo, _ = pinfo_and_storage
    state, values = cdo.genesis_ledger(pinfo.pinfo_init_ledger)()
    cur = pinfo.pinfo_init_ledger.ledger_state.current.current_state
    want = dict(iter_tables(cur.shelley_ledger_tables))
    assert values == want and len(values) > 0
    assert state.ledger_state.current.current_state.shelley_ledger_tables is None
    assert state.header_state == pinfo.pinfo_init_ledger.header_state


def test_the_integrity_check_is_verify_block_integrity_per_era(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
) -> None:
    """``nodeCheckIntegrity`` (InitStorage.hs:32-41): every Haskell block passes; a flipped
    KES signature byte fails (``verifyHeaderIntegrity``); Byron raises.
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import ByronBlockNotSupported
    from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec
    from vibe.tools.conformance.blockdiff import read_immutable

    _, storage = pinfo_and_storage
    check = cdo.hard_fork_check_integrity(storage.integrity)
    codec = HardForkVolatileCodec()
    chain = read_immutable(CHAIN / "immutable")
    assert all(check(codec.decode_disk(b.raw)) for b in chain)
    b = chain[7]
    end = b.header_offset + b.header_size
    flipped = b.raw[: end - 1] + bytes([b.raw[end - 1] ^ 1]) + b.raw[end:]
    assert check(codec.decode_disk(flipped)) is False
    with pytest.raises(ByronBlockNotSupported):
        check(HardForkBlock(CardanoEra.BYRON, object()))
