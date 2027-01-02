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
* ``openDBInternal``'s open traces come in Haskell's order (Impl.hs:141, :165-231),
  the ImmutableDB tip is chain.json's, and ``initialChainSelection`` over an
  empty VolatileDB leaves ``cdbChain`` empty at the ImmutableDB tip;
* the per-database events reach the ChainDB tracer wrapped in their
  ``TraceEvent`` constructors (``updateTracer``, Args.hs:249-264).

The era ledger is the test fake ``EnvelopeOnlyEraLedger`` (M7.4.25's rename
of the reapply-only placeholder, which its real Conway ledger replaced on the
live path), installed in the test only: the replay moves the ledger tip and the
header state but does not run the ledger rules, which this chain (empty
bodies) does not need.

Findings: RUN-2, RUN-M1, EPOCH-17, CDB-03 (library form; they close live at
the 6.9d cutover).
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import random
import threading
import time
from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.cardano.node import ProtocolInfo, protocol_info_cardano
from vibe.cardano.consensus.hardfork.cardano.protocol_params import protocol_params_from_files
from vibe.cardano.consensus.hardfork.combinator import ledger as hfl
from vibe.cardano.consensus.hardfork.combinator.init_storage import node_check_integrity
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
from vibe.cardano.testing.fakes.era_ledger import EnvelopeOnlyEraLedger
from vibe.cardano.testing.fakes.fs import SimHasFS
from vibe.cardano.testing.fakes.read_only_fs import ReadOnlyHasFS
from vibe.cardano.testing.sim_time import SimTime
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
    with hfl.with_era_ledgers({CardanoEra.CONWAY: EnvelopeOnlyEraLedger("Conway")}):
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
    "ChainDB.snapshotRunner",
)
"""``launchBgTasks``' threads (Background.hs:96-143)."""


def _bg_threads() -> list[str]:
    return sorted(t.name for t in threading.enumerate() if t.name in BG_THREADS)


def test_open_chain_db_launches_the_background_threads_and_closes(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
) -> None:
    """``openChainDB`` is ``openDBInternal args True`` (Consensus/Node.hs:850-883, Impl.hs:141-148).

    The entry point the 6.9d boot calls: the background threads run, the
    returned arguments are what ``customiseArgs`` returned, and ``closeDB``
    stops the threads. The ``cdbChain`` of this database is empty, so no
    copy to the ImmutableDB starts and no snapshot is requested; the
    snapshot path over this chain is the ``_Grow`` tests below.
    """
    pinfo, storage = pinfo_and_storage
    fs = _InPlace(visible=SNAPS)
    customised: list[ChainDbArgs] = []

    def customise(a: ChainDbArgs) -> ChainDbArgs:
        customised.append(dataclasses.replace(a))
        return customised[-1]

    assert _bg_threads() == []
    with with_registry() as reg:
        with hfl.with_era_ledgers({CardanoEra.CONWAY: EnvelopeOnlyEraLedger("Conway")}):
            db, args = cdo.open_chain_db(
                reg,
                pinfo.pinfo_config,
                pinfo.pinfo_init_ledger,
                fs.mk_imm_fs,
                fs.mk_vol_fs,
                storage,
                snapshot_delay_rng=random.Random(0),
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


def test_open_chain_db_without_a_snapshot_delay_rng_is_refused_before_opening(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
) -> None:
    """``cdbsSnapshotDelayRNG = noDefault`` (Args.hs:137): no ChainDB without the RNG.

    Haskell's ``Incomplete`` arguments do not type-check as complete ones
    until the RNG is given (``runWith``, Consensus/Node.hs:481, passes
    ``openChainDB`` the ``snapshotDelayRng`` its ``where`` splits off the node's
    ``StdGen`` at line 664). vibe's argument record defaults it to ``None``, so
    ``open_chain_db`` refuses it before anything is opened or forked,
    rather than the snapshot runner failing at its first delayed request.
    """
    pinfo, storage = pinfo_and_storage
    fs = _InPlace(visible=SNAPS)
    traced: list[Any] = []
    assert _bg_threads() == []
    with with_registry() as reg:
        with pytest.raises(ValueError, match="cdbsSnapshotDelayRNG"):
            cdo.open_chain_db(
                reg,
                pinfo.pinfo_config,
                pinfo.pinfo_init_ledger,
                fs.mk_imm_fs,
                fs.mk_vol_fs,
                storage,
                def_args=cdo.update_chain_db_defaults(default_args(), tracer=traced.append),
            )
        assert _bg_threads() == []
    assert traced == []  # not even ``StartedOpeningDB``: nothing was opened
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
    """``maybeValidateAll`` (Consensus/Node.hs:516-522): unclean, both stores validate everything.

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
    """``updateChainDbDefaults`` (Consensus/Node.hs:1154-1164).

    The override validates all; the tracer wraps.
    """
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
    """``stdMkChainDbHasFS``: ``rootPath </> relPath`` (Consensus/Node.hs:1035-1040)."""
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
    KES signature byte fails (``verifyHeaderIntegrity``).
    """
    from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec
    from vibe.tools.conformance.blockdiff import read_immutable

    _, storage = pinfo_and_storage
    check = functools.partial(node_check_integrity, storage.integrity)
    codec = HardForkVolatileCodec()
    chain = read_immutable(CHAIN / "immutable")
    assert all(check(codec.decode_disk(b.raw)) for b in chain)
    b = chain[7]
    end = b.header_offset + b.header_size
    flipped = b.raw[: end - 1] + bytes([b.raw[end - 1] ^ 1]) + b.raw[end:]
    assert check(codec.decode_disk(flipped)) is False


def test_the_integrity_check_passes_the_preprod_byron_blocks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Byron dispatches to Byron's ``nodeCheckIntegrity``, which is
    ``verifyBlockIntegrity . getByronBlockConfig`` (Byron/Node.hs:333), with the Byron
    entry ``cardano_storage_config`` builds from the preprod genesis: all 46
    Haskell-written preprod Byron blocks (the genesis EBB first) pass; a bumped
    signature byte of a main block fails (cardano-node 11.2.4's own verdicts on the
    same blocks: ``test_byron_node_integrity.py``).
    Before M7.6.9d the ChainDB's check raised ``ByronBlockNotSupported`` here.
    """
    from vibe.cardano.consensus.byron import serialisation as bs
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        read_cardano_protocol_params,
    )
    from vibe.cardano.serialization import cardano_block as cb
    from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec

    preprod_dir = ROOT / "packages/vibe-cardano/tests/fixtures/haskell-db/preprod/immutable"
    preprod_config = ROOT / "tests/conformance/vectors/node/configs/preprod/config.json"
    npc = build_node_configuration(["run", "--config", str(preprod_config)]).protocol_config
    storage = cdo.cardano_storage_config(read_cardano_protocol_params(npc))
    assert storage.integrity.byron is not None
    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    bs.register_byron_codecs(bs.ByronCodecConfig(storage.integrity.byron.epoch_slots))
    check = functools.partial(node_check_integrity, storage.integrity)
    codec = HardForkVolatileCodec()
    raws: list[bytes] = []
    for c in range(4):
        chunk = (preprod_dir / f"{c:05d}.chunk").read_bytes()
        sec = (preprod_dir / f"{c:05d}.secondary").read_bytes()
        starts = [int.from_bytes(sec[i : i + 8], "big") for i in range(0, len(sec), 56)]
        raws += [chunk[a:z] for a, z in zip(starts, [*starts[1:], len(chunk)], strict=True)]
    assert len(raws) == 46
    blocks = [codec.decode_disk(raw) for raw in raws]
    assert all(blk.era_index == 0 for blk in blocks)
    assert all(check(blk) for blk in blocks)
    # A byte of main block 2's block signature (the header's ``consensusData``,
    # ``[2, [certificate, signature]]``): Byron's check fails.
    raw = raws[2]
    sig = cbor2.loads(raw)[1][0][3][3][1][1]
    at = raw.find(b"\x58\x40" + sig) + 2
    bumped = raw[:at] + bytes([raw[at] ^ 1]) + raw[at + 1 :]
    assert check(codec.decode_disk(bumped)) is False


# ---------------------------------------------------------------------------
# The snapshot path over Haskell's chain (m7.6.7c)
# ---------------------------------------------------------------------------

#: ``k`` of the devnet (``securityParam`` 5 in its Shelley genesis).
K_DEVNET = 5


def _expected_snapshots(imm_slots: list[int], interval: int, offset: int) -> list[int]:
    """``expectedSnapshots``: the last slot of each group but the last (LedgerSnapshots.hs:569-591)."""

    def group(s: int) -> int | None:
        return None if s < offset else (s - offset) // interval

    groups: list[list[int]] = []
    for s in imm_slots:
        if groups and group(groups[-1][-1]) == group(s):
            groups[-1].append(s)
        else:
            groups.append([s])
    return [g[-1] for g in groups[:-1]]


class _ContextRegistry:
    """The registry, forking each thread in a copy of the forking thread's context.

    The test's envelope-only era ledger is a ``ContextVar`` override
    (``with_era_ledgers``); the background threads need it too.
    """

    def __init__(self, reg: Any) -> None:
        self._reg = reg

    def fork_linked_thread(self, label: str, body: Any) -> Any:
        import contextvars

        ctx = contextvars.copy_context()
        return self._reg.fork_linked_thread(label, lambda: ctx.run(body))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._reg, name)


class _Grow:
    """Haskell's chain grown block by block through a ChainDB opened by ``open_chain_db``.

    The ImmutableDB holds block 0 (appended with the ChainDB's own codec), the
    LedgerDB starts from a writable copy of ``0_db-analyser`` (the state
    after block 0), and blocks 1 to 108 go through chain selection, as the
    block differential's ``ChainSelSink`` does. ``mode``:

    * ``"open"``: ``open_chain_db`` (``openDBInternal args True``), the
      background threads on the real clock;
    * ``"sim"``: ``open_chain_db_internal(launch_bg_tasks=False)``, then
      ``launch_bg_tasks`` on a simulated clock (``SimTime``), with
      ``gcDelay`` 0 so that only the snapshot runner's delay moves time;
    * ``"internal"``: no background threads but ``intAddBlockRunner``; the
      test copies and snapshots through ``Internal`` itself.

    The LedgerDB's clock is the simulated clock in every mode; each block is
    followed by the ``threadDelay 1`` and the wait for no snapshot in flight
    of Haskell's ``runTest`` (LedgerSnapshots.hs:358-366).
    """

    def __init__(
        self,
        pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
        root: Path,
        monkeypatch: pytest.MonkeyPatch,
        reg: Any,
        *,
        policy: Any,
        mode: str,
        rng: Any = None,
        delay_snapshots: Any = lambda: True,
    ) -> None:
        import shutil

        from vibe.cardano.storage.chain_db import background as bg
        from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
        from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db
        from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkImmutableCodec
        from vibe.tools.conformance.blockdiff import read_immutable

        pinfo, storage = pinfo_and_storage
        self.raw = [b.raw for b in read_immutable(CHAIN / "immutable")]
        self.slots = [b["slot"] for b in _blocks()]
        self.sim = SimTime()
        self.trace: list[Any] = []
        imm_fs = SimHasFS()
        codec = HardForkImmutableCodec()
        imm = open_immutable_db(
            ImmutableDbArgs(
                has_fs=imm_fs,
                chunk_info=storage.chunk_info,
                codec_config=codec,
                check_integrity=functools.partial(node_check_integrity, storage.integrity),
                spawn=None,
            )
        )
        try:
            imm.append_block(codec.decode_disk(self.raw[0]))
        finally:
            imm.close_db()
        self.ledger_dir = root / "ledger"
        self.ledger_dir.mkdir()
        shutil.copytree(CHAIN / "snapshot/0_db-analyser", self.ledger_dir / "0_db-analyser")
        mounts = {
            "volatile": SimHasFS(),
            "ledger": io_has_fs(MountPoint(str(self.ledger_dir))),
            "gsm": SimHasFS(),
        }
        sim_mode = mode == "sim"

        def customise(a: ChainDbArgs) -> ChainDbArgs:
            spec = dataclasses.replace(a.specific, delay_snapshots=delay_snapshots)
            if sim_mode:
                spec = dataclasses.replace(spec, gc_delay=0, gc_interval=1)
            return dataclasses.replace(a, specific=spec)

        def record(ev: Any) -> None:
            self.trace.append((self.sim.now, ev))

        creg = _ContextRegistry(reg)
        with hfl.with_era_ledgers({CardanoEra.CONWAY: EnvelopeOnlyEraLedger("Conway")}):
            self.db, _args, self.internal = cdo.open_chain_db_internal(
                creg,
                pinfo.pinfo_config,
                pinfo.pinfo_init_ledger,
                lambda _rel: imm_fs,
                lambda rel: mounts[rel.path],
                storage,
                snapshot_delay_rng=rng,
                def_args=cdo.update_chain_db_defaults(
                    default_args(), tracer=record, snapshot_policy_args=policy
                ),
                customise=customise,
                launch_bg_tasks=mode == "open",
            )
            self.env = self.db._get_env()
            self.ldb = self.env.cdb_ledger_db
            monkeypatch.setattr(self.ldb.env, "clock", self.sim.ledger_clock)
            self.gc_slots: list[int] = []
            real_gc = self.ldb.garbage_collect

            def gc(slot: int) -> None:
                real_gc(slot)
                self.gc_slots.append(slot)

            monkeypatch.setattr(self.ldb, "garbage_collect", gc)
            if sim_mode:
                bg.launch_bg_tasks(self.env, self.sim.io())
            elif mode == "internal":
                creg.fork_linked_thread("addBlockRunner", self.internal.int_add_block_runner)

    def add(self, i: int, after: Any = None) -> None:
        """Add block ``i``; wait as ``runTest`` does; ``after`` replaces the background threads' work."""
        from vibe.cardano.storage.chain_db.api import add_block, no_punishment
        from vibe.cardano.storage.ledger_db.snapshot_policy import snapshot_request_in_flight
        from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec

        t0 = self.sim.now
        blk = HardForkVolatileCodec().decode_disk(self.raw[i])
        asyncio.run(add_block(self.db, no_punishment(), blk))
        imm = i - K_DEVNET
        if after is not None:
            after(imm)
        elif imm >= 1:
            q = self.ldb.snapshot_request_queue
            _wait(
                lambda: (
                    self.gc_slots[-1:] == [self.slots[imm]] and not snapshot_request_in_flight(q)
                )
            )
        self.sim.now = max(self.sim.now, t0 + 1)

    def snapshot_events(self) -> list[tuple[Any, Any]]:
        from vibe.cardano.storage.ledger_db.open_db import LedgerDBSnapshotEvent

        return [
            (t, ev.event.event)
            for t, ev in self.trace
            if isinstance(ev, TraceLedgerDBEvent) and isinstance(ev.event, LedgerDBSnapshotEvent)
        ]

    def taken(self) -> list[tuple[Any, int]]:
        """``actualSnapshots``: the ``TookSnapshot`` falling edges, with their times (LedgerSnapshots.hs:555-567)."""
        from vibe.cardano.storage.ledger_db import snapshots as sn

        return [
            (t, ev.point.slot)
            for t, ev in self.snapshot_events()
            if isinstance(ev, sn.TookSnapshot) and isinstance(ev.edge, sn.FallingEdgeWith)
        ]

    def on_disk(self) -> list[int]:
        """The temporary (unsuffixed) snapshots on disk; ``0_db-analyser`` is permanent."""
        from vibe.cardano.storage.ledger_db import snapshots as sn

        listed = sn.default_list_snapshots(io_has_fs(MountPoint(str(self.ledger_dir))))
        return sorted(ds.ds_number for ds in listed if ds.ds_suffix is None)


def _wait(cond: Any, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.002)


def _policy(interval: int, offset: int, rate_limit: int, delay: tuple[int, int], num: int) -> Any:
    from vibe.cardano.storage.ledger_db.snapshot_policy import (
        RequestedSnapshotInterval,
        SnapshotDelayRange,
        SnapshotFrequencyArgs,
        SnapshotPolicyArgs,
    )

    return SnapshotPolicyArgs(
        SnapshotFrequencyArgs(
            RequestedSnapshotInterval(interval), offset, rate_limit, SnapshotDelayRange(*delay)
        ),
        num,
    )


def _check_outcome(g: _Grow, policy: Any, delaying: bool) -> list[int]:
    """``checkTestOutcome`` (LedgerSnapshots.hs:481-526) on the grown chain; the snapshot slots."""
    from vibe.cardano.storage.ledger_db.snapshot_policy import SnapshotRequestDelayed

    freq = policy.frequency
    imm_slots = g.slots[:-K_DEVNET]
    # The immutable tip: ``AF.headAnchor immChain`` (the anchor of ``getCurrentChain``),
    # and ``cdbChain`` anchored there (all copied).
    assert g.db.get_current_chain().anchor_point().slot == imm_slots[-1]
    assert g.env.cdb_chain.read().ic_without_time.anchor_point().slot == imm_slots[-1]
    taken = g.taken()
    actual = [s for _t, s in taken]
    assert actual == sorted(set(actual))  # strictly increasing
    assert len(g.on_disk()) == min(len(actual), policy.num)
    assert g.on_disk() == actual[len(actual) - min(len(actual), policy.num) :]
    times = [t for t, _s in taken]
    assert all(b - a >= freq.rate_limit for a, b in zip(times, times[1:], strict=False))
    expect = _expected_snapshots(imm_slots, freq.interval.slots, freq.offset)
    if freq.rate_limit <= 0:
        assert actual == expect
    else:
        assert actual and set(actual) <= set(expect)
    # The delays: each served request waited exactly its delay, inside the range or 0.
    evs = g.snapshot_events()
    served = []
    for i, (t1, ev) in enumerate(evs):
        if isinstance(ev, SnapshotRequestDelayed):
            t2 = next(t for t, e in evs[i + 1 :] if type(e).__name__ == "SnapshotRequestCompleted")
            served.append((ev.delay, t2 - t1))
    # The slots of the requests traced are the snapshots taken. A slot can be
    # requested twice: the watcher's ``garbageCollect`` keeps the newest state
    # before its slot as the anchor (``prune``'s ``splitAtMeasure``,
    # V2/LedgerSeq.hs:285-290), so the next ``tryTakeSnapshot`` selects it
    # again, and ``takeSnapshot`` skips a snapshot already on disk
    # (V2/InMemory.hs:203-210), as in Haskell.
    delayed = [ev for _t, ev in evs if isinstance(ev, SnapshotRequestDelayed)]
    assert sorted({s for ev in delayed for s in ev.slots}) == actual
    assert len(served) == len(delayed) > 0
    lo, hi = freq.delay_snapshot_range.minimum_delay, freq.delay_snapshot_range.maximum_delay
    for delay, waited in served:
        assert waited == delay
        assert (lo <= delay <= hi) if delaying else delay == 0
    return actual


@pytest.mark.parametrize(
    ("interval", "offset", "rate_limit", "delay", "num"),
    [
        (100, 0, 0, (300, 450), 40),
        (250, 37, 0, (600, 900), 2),
        (40, 1, 0, (0, 0), 5),
        (100, 0, 600, (300, 600), 3),
    ],
)
def test_the_watcher_queue_and_runner_take_haskells_model_snapshots(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    interval: int,
    offset: int,
    rate_limit: int,
    delay: tuple[int, int],
    num: int,
) -> None:
    """``prop_ledgerSnapshots`` (LedgerSnapshots.hs:63-120, :337-526) over Haskell's devnet chain.

    ``copyToImmutableDBRunner`` copies each newly immutable block, the
    ``ledgerDbTaskWatcher`` calls ``tryTakeSnapshot`` (which enqueues) and
    ``garbageCollect``, and the ``snapshotRunner`` copies, draws a delay in
    the range, traces it, waits it out on the simulated clock and writes.
    The outcome is ``checkTestOutcome``'s: the immutable tip, strictly
    increasing snapshots, ``min (length actual) num`` on disk (the newest),
    the rate limit between snapshot times, ``actual == expectedSnapshots``
    without a rate limit and a subset with one, and every request written
    exactly its delay after it was traced, the delay in the range. Where
    one of vibe's snapshots is at a slot db-analyser also snapshotted (671,
    1293), its header state is db-analyser's, byte for byte.
    """
    policy = _policy(interval, offset, rate_limit, delay, num)
    with with_registry() as reg:
        g = _Grow(
            pinfo_and_storage,
            tmp_path,
            monkeypatch,
            reg,
            policy=policy,
            mode="sim",
            rng=random.Random(interval * 1000 + offset),
        )
        try:
            for i in range(1, len(g.raw)):
                g.add(i)
            actual = _check_outcome(g, policy, delaying=True)
            checked = []
            for slot in (671, 1293):
                if slot in g.on_disk():
                    ours = decode_ext_ledger_state(
                        (g.ledger_dir / str(slot) / "state").read_bytes()
                    )
                    assert encode_header_state(ours.header_state) == encode_header_state(
                        _haskell(slot).header_state
                    )
                    checked.append(slot)
        finally:
            asyncio.run(g.db.close_db())
    if (interval, offset, rate_limit) == (100, 0, 0):
        assert checked == [671, 1293] and len(actual) == 16


@pytest.mark.parametrize("how", ["no delay", "zero range"])
def test_open_chain_db_serves_the_snapshot_requests_on_the_real_clock(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    how: str,
) -> None:
    """``openChainDB`` itself (``openDBInternal args True``): the five threads, the real ``IO``.

    With ``cdbsDelaySnapshots = pure False`` (``tsDelaySnapshots = False``),
    or a ``SnapshotDelayRange 0 0``, every delay is 0, so the snapshots
    follow the model on the real clock and ``closeDB`` stops the runner.
    """
    delay = (0, 0) if how == "zero range" else (300, 21600)
    policy = _policy(100, 0, 0, delay, 3)
    with with_registry() as reg:
        g = _Grow(
            pinfo_and_storage,
            tmp_path,
            monkeypatch,
            reg,
            policy=policy,
            mode="open",
            rng=random.Random(1),
            delay_snapshots=(lambda: True) if how == "zero range" else (lambda: False),
        )
        try:
            assert _bg_threads() == sorted(BG_THREADS)
            for i in range(1, len(g.raw)):
                g.add(i)
            _check_outcome(g, policy, delaying=how == "zero range")
        finally:
            asyncio.run(g.db.close_db())
        _wait(lambda: _bg_threads() == [], 5)


def test_close_db_stops_a_snapshot_runner_waiting_for_the_gsm(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """``delaySnapshotsOnceCaughtUp`` (Consensus/Node.hs:896-907) before a GSM state is recorded.

    ``cdbsDelaySnapshots`` is ``atomically (awaitHasBeenCaughtUp hbc)``, which
    ``retry``s while nothing is recorded (GSM.hs:603-605): the snapshot runner
    takes the first request and waits there, writing nothing. ``closeDB``
    still stops it (``cdbKillBgThreads`` cancels the runner, ChainDB/Impl.hs:430-449;
    an STM ``retry`` is interruptible), and every background thread ends.
    """
    from vibe.cardano.node.gsm import new_has_been_caught_up
    from vibe.cardano.storage.ledger_db.snapshot_policy import (
        SnapshotRequestDelayed,
        snapshot_request_in_flight,
    )

    from .test_gsm import delay_of

    hbc = new_has_been_caught_up()  # nothing recorded: the boot's state before initNodeKernel
    gsm_delay = delay_of(hbc)
    entered = threading.Event()

    def delay() -> bool:
        entered.set()
        return gsm_delay()  # type: ignore[operator,no-any-return]

    policy = _policy(40, 1, 0, (300, 450), 5)
    with with_registry() as reg:
        g = _Grow(
            pinfo_and_storage,
            tmp_path,
            monkeypatch,
            reg,
            policy=policy,
            mode="open",
            rng=random.Random(2),
            delay_snapshots=delay,
        )
        try:
            i = 1
            while not entered.is_set() and i < len(g.raw):
                g.add(i, after=lambda _imm: None)
                i += 1
            assert entered.wait(30), "no snapshot was requested"
            time.sleep(0.3)
            assert snapshot_request_in_flight(g.ldb.snapshot_request_queue)
            assert not any(
                isinstance(ev, SnapshotRequestDelayed) for _t, ev in g.snapshot_events()
            )
            assert g.taken() == []
            started = time.monotonic()
        finally:
            asyncio.run(g.db.close_db())
        _wait(lambda: _bg_threads() == [], 5)
        assert time.monotonic() - started < 5
        assert g.on_disk() == []


def test_the_first_snapshot_delay_is_0_before_caught_up_and_drawn_after(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The snapshot delay follows the GSM the kernel records (M7.3.19c).

    The kernel records its initial state (``PreSyncing`` without a marker,
    NodeKernel.hs:488-496) in the ``HasBeenCaughtUp`` that
    ``delaySnapshotsOnceCaughtUp`` reads (Node.hs:896-907): the runner's first
    request gets delay 0 (``cdbsDelaySnapshots`` is ``False`` while the node
    has never been ``CaughtUp``, GSM.hs:593-605). Then the kernel's
    ``writeGsmState CaughtUp`` (NodeKernel.hs:318-323) records ``CaughtUp``,
    and every later request's delay is drawn from the range
    (``SnapshotDelayRange 300 450``), sticky.
    """
    from vibe.cardano.network.chainsync_client_state import (
        new_chain_sync_client_handle_collection,
    )
    from vibe.cardano.node.gsm import GsmState, new_has_been_caught_up, record_gsm_state
    from vibe.cardano.node.kernel_gsm import mk_write_gsm_state
    from vibe.cardano.storage.ledger_db.snapshot_policy import SnapshotRequestDelayed
    from vibe.core import stm

    from .test_gsm import delay_of

    hbc = new_has_been_caught_up()
    stm.atomically(lambda tx: record_gsm_state(tx, hbc, GsmState.PRE_SYNCING))
    write = mk_write_gsm_state(
        stm.TVar(GsmState.PRE_SYNCING), hbc, new_chain_sync_client_handle_collection()
    )
    policy = _policy(100, 0, 0, (300, 450), 40)
    with with_registry() as reg:
        g = _Grow(
            pinfo_and_storage,
            tmp_path,
            monkeypatch,
            reg,
            policy=policy,
            mode="sim",
            rng=random.Random(19),
            delay_snapshots=delay_of(hbc),
        )

        def delays() -> list[int]:
            return [
                ev.delay
                for _t, ev in g.snapshot_events()
                if isinstance(ev, SnapshotRequestDelayed)
            ]

        try:
            i = 1
            while not delays() and i < len(g.raw):
                g.add(i)
                i += 1
            assert delays() == [0]
            write(GsmState.CAUGHT_UP)
            while i < len(g.raw):
                g.add(i)
                i += 1
            later = delays()[1:]
            assert later and all(300 <= d <= 450 for d in later)
        finally:
            asyncio.run(g.db.close_db())


def test_int_try_take_snapshot_writes_what_the_ledger_dbs_own_try_take_snapshot_writes(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """``intTryTakeSnapshot = tryTakeSnapshot >> tryServeSnapshotRequestNow`` (Impl.hs:354-359).

    Two ChainDBs over the same chain, no background threads but the
    chain-selection runner. After each block both copy to the ImmutableDB;
    then one runs ``Internal.int_try_take_snapshot``, the other the
    LedgerDB's own ``try_take_snapshot`` and serves the request it queued
    (``tryWithSnapshotRequest ... writeSnapshots``), leaving nothing in
    flight; both then garbage-collect the LedgerDB, as the watcher does. The two ``ledger/``
    directories end up identical, file for file and byte for byte, with the
    model's snapshots; and ``int_try_take_snapshot`` never copies (called
    with ``k + 1`` blocks selected, the ImmutableDB tip stays at block 0).
    """
    from vibe.cardano.storage.ledger_db.snapshot_policy import (
        snapshot_request_in_flight,
        try_with_snapshot_request,
    )

    policy = _policy(100, 0, 0, (300, 450), 40)

    def own(g: _Grow) -> None:
        g.ldb.try_take_snapshot()
        try_with_snapshot_request(g.ldb.snapshot_request_queue, lambda r: r.write_snapshots())

    def run(root: Path, take: Any) -> tuple[_Grow, dict[str, bytes]]:
        root.mkdir()
        with with_registry() as reg:
            g = _Grow(pinfo_and_storage, root, monkeypatch, reg, policy=policy, mode="internal")
            try:

                def after(imm: int) -> None:
                    if imm == 1:
                        take(g)  # before the copy: k + 1 selected
                        ic = g.env.cdb_chain.read().ic_without_time
                        assert ic.length() == K_DEVNET + 1 and ic.anchor_point().slot == 0
                    if imm >= 1:
                        g.internal.int_copy_to_immutable_db()
                        take(g)
                        # Served in the same call that queued it: take, then serve.
                        assert not snapshot_request_in_flight(g.ldb.snapshot_request_queue)
                        g.ldb.garbage_collect(g.slots[imm])

                for i in range(1, len(g.raw)):
                    g.add(i, after)
            finally:
                asyncio.run(g.db.close_db())
        files = {
            str(p.relative_to(g.ledger_dir)): p.read_bytes()
            for p in sorted(g.ledger_dir.rglob("*"))
            if p.is_file()
        }
        return g, files

    a, files_a = run(tmp_path / "internal", lambda g: g.internal.int_try_take_snapshot())
    b, files_b = run(tmp_path / "own", own)
    want = _expected_snapshots(a.slots[:-K_DEVNET], 100, 0)
    assert [s for _t, s in a.taken()] == want == [s for _t, s in b.taken()]
    assert a.on_disk() == want
    assert files_a == files_b
    assert not any(type(ev).__name__ == "SnapshotRequestDelayed" for _t, ev in a.snapshot_events())
