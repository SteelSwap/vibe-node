"""A Haskell database opened in place by the V2 LedgerDB (m7.6.4c).

The database is the db-synthesizer 11.2.4 devnet chain
``tests/conformance/vectors/block/devnet-conway-chain``: 37 ImmutableDB chunks,
109 Conway blocks up to slot 1812 (every block body empty), and the four
LedgerDB snapshots db-analyser 11.2.4 wrote at slots 0, 671, 1293 and 1812
(``storeLedgerStateAt`` = ``takeSnapshotNOW … (Just "db-analyser")``,
ouroboros-consensus-cardano/src/unstable-cardano-tools/Cardano/Tools/DBAnalyser/Analysis.hs:431-500).
``env/`` is its node configuration (k = 5, 500-slot epochs, every era from
epoch 0).

Each test lays the database out as a node's ``db/`` (``immutable/`` and
``ledger/``, ``ChainDB/Impl/Args.hs:225``), opens the M7.2 ImmutableDB on
``immutable/`` and calls :func:`~vibe.cardano.storage.ledger_db.open_db.open_db`
as ``ChainDB.Impl.openDBInternal`` does: the ImmutableDB's ``streamAPI``, the
replay goal ``tipToPoint`` of its tip and ``tipIsEBB`` of it
(Storage/ChainDB/Impl.hs:160-205), the in-memory backend and
:func:`~vibe.cardano.consensus.ledger.snapshot.cardano_snapshot_codec`. What is
checked is Haskell's ``initialize`` (Storage/LedgerDB/API.hs:532-662) on real
Cardano data: which snapshot is picked, which are deleted, the traces, and
that the replay reaches the header state Haskell wrote at the tip.

The era ledger is the test fake ``EnvelopeOnlyEraLedger`` (M7.4.25's rename of the
reapply-only placeholder), so the
replay moves the ledger tip and the header state (``reupdateChainDepState``)
but does not run the ledger rules: the ``NewEpochState`` after a replay is not
compared (its epoch-boundary work is M7.4.25's). The block bodies are empty, so
the tables are the same at every point (all four ``tables`` files are equal).
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.blockchain_time import SlotLength
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    max_major_prot_ver,
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.combinator import ledger as hfl
from vibe.cardano.consensus.hardfork.combinator import protocol as hfp
from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
from vibe.cardano.consensus.ledger.extended import ExtLedgerCfg, TopLevelConfig
from vibe.cardano.consensus.ledger.snapshot import (
    cardano_snapshot_codec,
    decode_ext_ledger_state,
    encode_disk_ext_ledger_state,
    encode_header_state,
)
from vibe.cardano.consensus.protocol import praos as P
from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer
from vibe.cardano.consensus.shelley.block import mk_shelley_header
from vibe.cardano.consensus.shelley.snapshot_codec import decode_snapshot_tables
from vibe.cardano.ledger.core.base_types import UnitInterval, mk_active_slot_coeff
from vibe.cardano.network.block import Point
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.protocol.praos.header import decode_header
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db.api import Tip, tip_to_point
from vibe.cardano.storage.immutable_db.cardano_codec import CardanoImmutableCodec
from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info, chunk_index_of_slot
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db
from vibe.cardano.storage.immutable_db.stream import NextItem, stream_api
from vibe.cardano.storage.immutable_db.types import ValidationPolicy
from vibe.cardano.storage.ledger_db import ext_ledger as xl
from vibe.cardano.storage.ledger_db import open_db as open_db_module
from vibe.cardano.storage.ledger_db import snapshots as sn
from vibe.cardano.storage.ledger_db.api import (
    DiskSnapshot,
    InitFailure,
    InitFailureRead,
    InitFailureTooRecent,
    InitFromSnapshot,
    LedgerDbCfg,
    NoPreviousQuery,
    ReadSnapshotFailed,
    ReplayedBlock,
    ReplayFromSnapshot,
    ReplayStart,
    TraceReplayProgressEvent,
    TraceReplayStartEvent,
    VolatileTip,
    WhereToTakeSnapshot,
)
from vibe.cardano.storage.ledger_db.args import LedgerDbArgs, praos_get_volatile_suffix
from vibe.cardano.storage.ledger_db.open_db import (
    LedgerDBSnapshotEvent,
    LedgerReplayEvent,
    open_db,
)
from vibe.cardano.storage.ledger_db.snapshot_policy import (
    DEFAULT_SNAPSHOT_POLICY_ARGS,
    ConfiguredSnapshotPolicy,
    SnapshotPolicyMismatch,
    snapshot_policy_info,
    snapshot_policy_interval_time,
    snapshot_policy_mismatches,
)
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs
from vibe.cardano.storage.volatile_db.cardano_codec import cardano_check_integrity
from vibe.cardano.testing.fakes.era_ledger import EnvelopeOnlyEraLedger
from vibe.cardano.testing.ledger_snapshot_cases import (
    l8_new_epoch_state_of_6,
    l12_corrupted_tx_out,
    write_case,
)

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[5]
CHAIN = ROOT / "tests/conformance/vectors/block/devnet-conway-chain"
CONFIG = CHAIN / "env/configuration.yaml"
CONWAY = CardanoEra.CONWAY
K = 5
"""``securityParam`` of the chain's Shelley genesis (and ``k`` of its Byron genesis)."""
SLOTS_PER_KES_PERIOD = 129600
CHUNK_INFO = cardano_chunk_info(K)
"""10·k = 50 slots per chunk: ``simpleChunkInfo . kEpochSlots`` of the Byron genesis."""
SNAP = {s: f"{s}_db-analyser" for s in (0, 671, 1293, 1812)}


# ---------------------------------------------------------------------------
# The node configuration of the chain
# ---------------------------------------------------------------------------


def _top_level_config() -> TopLevelConfig:
    """The ``TopLevelConfig`` of ``env/configuration.yaml``, as the 6.3b test builds it.

    The Praos parameters are the chain's Shelley genesis (``activeSlotsCoeff``
    0.05, ``slotsPerKESPeriod`` 129600, ``maxKESEvolutions`` 60, k = 5) and the
    node's ``maxMajorProtVer``.
    """
    npc = build_node_configuration(["run", "--config", str(CONFIG)])
    params = read_cardano_protocol_params(npc.protocol_config)
    ledger = cardano_ledger_config(params)
    asc = mk_active_slot_coeff(UnitInterval.bound_rational(Fraction(1, 20)))
    per_era: list[Any] = [object()] * 8
    for era in (CardanoEra.BABBAGE, CONWAY):
        per_era[era] = P.mk_praos_params(
            era,
            slots_per_kes_period=SLOTS_PER_KES_PERIOD,
            active_slots_coeff=asc,
            security_param=K,
            max_kes_evolutions=60,
            max_major_pv=MaxMajorProtVer(max_major_prot_ver(params)),
        )
    protocol = hfp.HardForkConsensusConfig(K, ledger.shape, tuple(per_era))
    return TopLevelConfig(
        protocol=protocol, ledger=ledger, block=None, codec=None, storage=None, checkpoints={}
    )


# ---------------------------------------------------------------------------
# The blocks, as far as the LedgerDB and the reapply path read them
# ---------------------------------------------------------------------------


def _assert_no_transactions(raw: bytes) -> None:
    """The disk block ``[tag, [header, txBodies, witnesses, auxData, invalidTxs]]`` has
    no transaction bodies.
    """
    r = CborReader(raw)
    r.decode_list_len_of(2)
    r.decode_word()
    r.decode_list_len_of(5)
    r.skip_term()
    assert r.decode_list_len() == 0, "a devnet-conway-chain block holds transactions"


class _Block:
    """A Conway block with an empty body, for the LedgerDB and ``tick_then_reapply``.

    ``get_header`` is the header decoded from the block's own header bytes
    (``decode_header``, then ``mk_shelley_header``); ``needed_tx_ins_for_block`` is
    ``neededTxInsForBlock`` of a block without transactions, the empty set
    (cardano-ledger Block.hs:99-109), and the constructor asserts the body is empty.
    The raw ``CardanoBlock`` gets both from m7.3.8c / M7.4.25.
    """

    def __init__(self, disk: Any) -> None:
        assert disk.header.disk_tag == int(CONWAY) + 1, disk.header.disk_tag
        _assert_no_transactions(disk.raw)
        self.era_index = int(CONWAY)
        hdr = decode_header(VersionedDecoder(disk.header.raw, 9))
        self._header = HardForkHeader(int(CONWAY), mk_shelley_header(hdr))
        assert self._header.get_header_fields().hash == disk.header.hash

    def get_header(self) -> HardForkHeader:
        return self._header

    def get_header_fields(self) -> Any:
        return self._header.get_header_fields()

    def needed_tx_ins_for_block(self) -> frozenset[Any]:
        return frozenset()


class _AdaptedStream:
    """The ImmutableDB's ``streamAPI`` with each block wrapped in :class:`_Block`."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def stream_after[B](self, tip: Any, k: Callable[[Any], B]) -> B:
        def k2(next_or_missing: Any) -> B:
            if isinstance(next_or_missing, RealPoint):
                return k(next_or_missing)

            def get_next() -> Any:
                item = next_or_missing()
                return NextItem(_Block(item.value)) if isinstance(item, NextItem) else item

            return k(get_next)

        return self._inner.stream_after(tip, k2)


# ---------------------------------------------------------------------------
# The database and the opener
# ---------------------------------------------------------------------------


def _db(tmp_path: Path) -> Path:
    """The chain as a node's ``db/``: ``immutable/`` and the snapshots in ``ledger/``."""
    db = tmp_path / "db"
    shutil.copytree(CHAIN / "immutable", db / "immutable")
    (db / "ledger").mkdir()
    for name in SNAP.values():
        shutil.copytree(CHAIN / "snapshot" / name, db / "ledger" / name)
    return db


def _chain_slots() -> list[int]:
    """The slots of the chain's 109 blocks (``chain.json``)."""
    return [b["slot"] for b in json.loads((CHAIN / "chain.json").read_text())["blocks"]]


def _truncate_after_successor_of(db: Path, slot: int) -> None:
    """Drop every chunk after the one holding the first block after ``slot``."""
    succ = next(s for s in _chain_slots() if s > slot)
    last = int(chunk_index_of_slot(CHUNK_INFO, succ))
    for f in (db / "immutable").iterdir():
        if int(f.stem) > last:
            f.unlink()


def _files(d: Path) -> dict[str, bytes]:
    return {str(p.relative_to(d)): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()}


def _configured() -> ConfiguredSnapshotPolicy:
    """``ConfiguredSnapshotPolicy`` for k = 5, the default policy and 0.1 s slots."""
    return ConfiguredSnapshotPolicy(
        snapshot_policy_info(K, DEFAULT_SNAPSHOT_POLICY_ARGS, SlotLength(Fraction(1, 10)))
    )


class _Opened:
    """``open_db`` over a Haskell ``db/``, with every LedgerDB trace recorded."""

    def __init__(self, db: Path) -> None:
        self.db = db
        self.events: list[Any] = []
        self.init_log: Any = None
        imm = open_immutable_db(
            ImmutableDbArgs(
                has_fs=io_has_fs(MountPoint(str(db / "immutable"))),
                chunk_info=CHUNK_INFO,
                codec_config=CardanoImmutableCodec(),
                check_integrity=cardano_check_integrity(SLOTS_PER_KES_PERIOD),
                validation_policy=ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK,
                spawn=None,
            )
        )
        self.imm = imm
        tip = imm.get_tip()
        assert isinstance(tip, Tip)
        self.tip = tip
        args = LedgerDbArgs(
            lgr_config=LedgerDbCfg(
                ledger_db_cfg_sec_param=K,
                ledger_db_cfg=xl.ExtLedgerApplyBlock(ExtLedgerCfg(_top_level_config())),
                ledger_db_cfg_compute_ledger_events=None,
            ),
            lgr_genesis=_no_genesis,
            lgr_backend_args=InMemoryArgs(upgrade=xl.upgrade_tables),
            lgr_tracer=self.events.append,
            lgr_has_fs=io_has_fs(MountPoint(str(db / "ledger"))),
            lgr_snapshot_codec=cardano_snapshot_codec(),
        )
        initialize = open_db_module.initialize

        def spy(*a: Any, **kw: Any) -> Any:
            # ``openDBInternal`` drops the ``InitLog``; keep it for the test.
            self.init_log, db0 = initialize(*a, **kw)
            return self.init_log, db0

        with (
            hfl.with_era_ledgers({CONWAY: EnvelopeOnlyEraLedger("Conway")}),
            mock.patch.object(open_db_module, "initialize", spy),
        ):
            self.ldb, self.internals = open_db(
                args,
                _AdaptedStream(stream_api(imm)),
                tip_to_point(tip),
                tip.is_ebb,
                _no_get_block,
                praos_get_volatile_suffix(K),
                internals=True,
            )

    def snap_events(self) -> list[Any]:
        return [e.event for e in self.events if isinstance(e, LedgerDBSnapshotEvent)]

    def replay_events(self) -> list[Any]:
        return [e.event for e in self.events if isinstance(e, LedgerReplayEvent)]

    def replayed(self) -> list[ReplayedBlock]:
        return [
            e.event
            for e in self.replay_events()
            if isinstance(e, TraceReplayProgressEvent) and isinstance(e.event, ReplayedBlock)
        ]

    def starts(self) -> list[Any]:
        return [e.event for e in self.replay_events() if isinstance(e, TraceReplayStartEvent)]

    def close(self) -> None:
        self.imm.close_db()


def _no_genesis() -> Any:
    raise AssertionError("initialize fell back to genesis")


def _no_get_block(_pt: RealPoint) -> Any:
    raise AssertionError("no volatile blocks in these tests")


def _haskell(slot: int) -> Any:
    """The state Haskell wrote at ``slot`` (``1812_db-analyser/state`` etc.)."""
    return decode_ext_ledger_state((CHAIN / "snapshot" / SNAP[slot] / "state").read_bytes())


def _haskell_point(slot: int) -> RealPoint:
    tip = _haskell(slot).header_state.header_state_tip
    return RealPoint(tip.ann_tip_slot_no, tip.ann_tip_info.tip_info)


def _ds(slot: int, suffix: str | None = "db-analyser") -> DiskSnapshot:
    return DiskSnapshot(slot, suffix)


def _assert_reaches_haskells_1812_header_state(o: _Opened) -> None:
    st = o.ldb.get_volatile_tip()
    want = _haskell(1812)
    assert encode_header_state(st.header_state) == encode_header_state(want.header_state)
    assert xl.ext_get_tip(st) == xl.ext_get_tip(want)
    assert o.ldb.get_immutable_tip() is st


def _tables_of(o: _Opened) -> dict[Any, Any]:
    """The volatile tip's whole table, through a forker (``forkerRangeReadTables``)."""
    frk = o.ldb.open_forker_at_target(VolatileTip())
    try:
        values, _ = frk.forker_range_read_tables(NoPreviousQuery())
        return dict(values)
    finally:
        frk.forker_close()


def _haskell_tables() -> dict[Any, Any]:
    """Haskell's 1812 table (all four ``tables`` files are equal: the bodies are empty)."""
    st = _haskell(1812)
    t = decode_snapshot_tables(
        st.ledger_state, (CHAIN / "snapshot" / SNAP[1812] / "tables").read_bytes()
    )
    return dict(t.read_range(None, t.tables_size)[0])


# ---------------------------------------------------------------------------
# The tests
# ---------------------------------------------------------------------------


def test_a_haskell_database_opens_in_place_at_its_newest_snapshot(tmp_path: Path) -> None:
    """The newest snapshot is at the ImmutableDB tip: ``InitFromSnapshot`` with no block
    replayed (API.hs:626-633), nothing in ``ledger/`` changes, and the volatile tip is
    Haskell's 1812 state byte for byte.
    """
    db = _db(tmp_path)
    before = _files(db / "ledger")
    o = _Opened(db)
    try:
        assert o.tip.slot_no == 1812
        assert o.init_log == InitFromSnapshot(_ds(1812), _haskell_point(1812))
        assert o.starts() == [
            ReplayFromSnapshot(_ds(1812), ReplayStart(Point(1812, _haskell_point(1812).hash)))
        ]
        assert o.replayed() == []
        # ``mkLedgerDb`` traces the policy it opened with (V2.hs:115-120): the
        # Mithril default, 40 k = 200 slots of 0.1 s (shelley-genesis.json
        # ``slotLength``), 20 s, under both the 6 h write delay and the 10 min rate
        # limit (``snapshotPolicyMismatches``, Snapshots.hs:774-789).
        assert o.snap_events() == [_configured()]
        info = o.snap_events()[0].info
        assert info.interval_slots == 200
        assert snapshot_policy_interval_time(info) == 20
        assert snapshot_policy_mismatches(info) == [
            SnapshotPolicyMismatch.WriteDelayExceedsInterval,
            SnapshotPolicyMismatch.RateLimitExceedsInterval,
        ]
        assert _files(db / "ledger") == before
        st = o.ldb.get_volatile_tip()
        assert encode_disk_ext_ledger_state(st) == encode_disk_ext_ledger_state(_haskell(1812))
        state_file = (CHAIN / "snapshot" / SNAP[1812] / "state").read_bytes()
        assert sn.encode_l(encode_disk_ext_ledger_state(st)) == state_file
        assert _tables_of(o) == _haskell_tables()
    finally:
        o.close()


@pytest.mark.parametrize(
    ("deleted", "start"),
    [((1812,), 1293), ((1812, 1293), 671), ((1812, 1293, 671), 0)],
    ids=["from-1293", "from-671", "from-0"],
)
def test_replay_from_an_older_snapshot_reaches_haskells_header_state(
    deleted: tuple[int, ...], start: int, tmp_path: Path
) -> None:
    """With the newer snapshots gone, ``initialize`` loads the newest left and replays the
    ImmutableDB to slot 1812 across the epoch boundaries at 500, 1000 and 1500
    (``replayStartingWith``, API.hs:664-707). The header state and the ledger tip are the
    ones Haskell wrote in ``1812_db-analyser/state``; the tables are Haskell's 1812 table.
    One ``ReplayedBlock`` per block after the start.
    """
    db = _db(tmp_path)
    for s in deleted:
        shutil.rmtree(db / "ledger" / SNAP[s])
    o = _Opened(db)
    try:
        pt = _haskell_point(start)
        assert o.starts() == [ReplayFromSnapshot(_ds(start), ReplayStart(Point(pt.slot, pt.hash)))]
        replayed = o.replayed()
        slots = [ev.point.slot for ev in replayed]
        assert slots == sorted(slots) and slots[0] > start and slots[-1] == 1812
        all_blocks = _chain_slots()
        assert slots == [s for s in all_blocks if s > start]
        _assert_reaches_haskells_1812_header_state(o)
        assert _tables_of(o) == _haskell_tables()
    finally:
        o.close()


def test_a_permanent_snapshot_beyond_the_immutable_tip_is_kept(tmp_path: Path) -> None:
    """The ImmutableDB ends below 1812: ``1812_db-analyser`` is ``InitFailureTooRecent``
    (``snapshotTooRecent``, API.hs:579-584) and, having a suffix, is permanent, so it is
    traced and not deleted (``deleteSnapshotIfTemporary``, Snapshots.hs:326-336;
    API.hs:607-613). Then 1293 loads and replays to the new tip.
    """
    db = _db(tmp_path)
    _truncate_after_successor_of(db, 1293)
    o = _Opened(db)
    try:
        assert 1293 < o.tip.slot_no < 1812
        goal = tip_to_point(o.tip)
        too_recent = InitFailureTooRecent(_ds(1812), goal)
        assert o.snap_events() == [sn.InvalidSnapshot(_ds(1812), too_recent), _configured()]
        # The InitLog nests the skipped snapshot outside the one that loaded
        # (``acc . InitFailure s e``, API.hs:575-578).
        assert o.init_log == InitFailure(
            _ds(1812), too_recent, InitFromSnapshot(_ds(1293), _haskell_point(1293))
        )
        assert (db / "ledger" / SNAP[1812]).is_dir()
        assert o.starts() == [
            ReplayFromSnapshot(_ds(1293), ReplayStart(Point(1293, _haskell_point(1293).hash)))
        ]
        assert [ev.point.slot for ev in o.replayed()] == [
            s for s in _chain_slots() if 1293 < s <= o.tip.slot_no
        ]
        assert xl.ext_get_tip(o.ldb.get_volatile_tip()) == goal
    finally:
        o.close()


def test_a_mithril_layout_temporary_snapshot_too_recent_is_deleted(tmp_path: Path) -> None:
    """A node's (or Mithril's) snapshot has no suffix, so it is temporary: ``1812`` beyond
    the ImmutableDB tip is deleted *before* the ``InvalidSnapshot`` trace (API.hs:607-613,
    ``defaultDeleteSnapshotIfTemporary`` traces ``DeletedSnapshot`` first), and 1293 loads.
    """
    db = _db(tmp_path)
    (db / "ledger" / SNAP[1812]).rename(db / "ledger" / "1812")
    _truncate_after_successor_of(db, 1293)
    o = _Opened(db)
    try:
        goal = tip_to_point(o.tip)
        assert o.snap_events() == [
            sn.DeletedSnapshot(_ds(1812, None)),
            sn.InvalidSnapshot(_ds(1812, None), InitFailureTooRecent(_ds(1812, None), goal)),
            _configured(),
        ]
        assert not (db / "ledger" / "1812").exists()
        assert o.starts()[0].snapshot == _ds(1293)
    finally:
        o.close()


def test_a_damaged_temporary_snapshot_is_deleted_and_the_next_one_used(tmp_path: Path) -> None:
    """``1812`` (temporary) whose ``NewEpochState`` lost a field (damage L8, checksum
    recomputed) is ``ReadSnapshotFailed``: deleted, then traced (API.hs:626-630), and
    ``1293_db-analyser`` loads and replays to Haskell's 1812 header state.

    The opaque codec loads this ``1812``: a node restoring it would validate every later
    block against a ledger state Haskell refuses to read.
    """
    db = _db(tmp_path)
    src = CHAIN / "snapshot" / SNAP[1812]
    shutil.rmtree(db / "ledger" / SNAP[1812])
    state, tables = l8_new_epoch_state_of_6(
        (src / "state").read_bytes(), (src / "tables").read_bytes()
    )
    write_case(db / "ledger" / "1812", state, tables)
    o = _Opened(db)
    try:
        evs = o.snap_events()
        assert [type(e).__name__ for e in evs] == [
            "DeletedSnapshot",
            "InvalidSnapshot",
            "ConfiguredSnapshotPolicy",
        ]
        assert evs[0] == sn.DeletedSnapshot(_ds(1812, None))
        inv = evs[1]
        assert inv.snapshot == _ds(1812, None)
        assert isinstance(inv.failure, InitFailureRead)
        assert isinstance(inv.failure.error, ReadSnapshotFailed)
        assert inv.failure.error.reason.startswith("ReadFailed ")
        assert not (db / "ledger" / "1812").exists()
        assert o.starts()[0].snapshot == _ds(1293)
        _assert_reaches_haskells_1812_header_state(o)
    finally:
        o.close()


@pytest.mark.parametrize("value", ["uint", "list-of-4", "map-without-value"])
def test_a_corrupted_table_value_deletes_the_snapshot_and_the_next_one_is_used(
    value: str, tmp_path: Path
) -> None:
    """``1812`` (temporary) whose first table value is neither MemPack bytes nor a
    ``TxOut`` (damage L12, checksum recomputed): ``decShareCBOR``'s ``decodeBabbageTxOut``
    (Babbage/TxOut.hs:534-541) refuses it, so ``readIncremental`` is ``ReadFailed`` and
    ``initialize`` deletes the snapshot, traces it and tries ``1293_db-analyser``
    (API.hs:634-639), which loads and replays to Haskell's 1812 header state. vibe's
    CBOR ``TxOut`` decoder raises a ``DecoderError`` here, not another exception that
    would stop ``initialize``.
    """
    db = _db(tmp_path)
    src = CHAIN / "snapshot" / SNAP[1812]
    shutil.rmtree(db / "ledger" / SNAP[1812])
    state, tables = l12_corrupted_tx_out(value)(
        (src / "state").read_bytes(), (src / "tables").read_bytes()
    )
    write_case(db / "ledger" / "1812", state, tables)
    o = _Opened(db)
    try:
        evs = o.snap_events()
        assert [type(e).__name__ for e in evs] == [
            "DeletedSnapshot",
            "InvalidSnapshot",
            "ConfiguredSnapshotPolicy",
        ]
        assert evs[0] == sn.DeletedSnapshot(_ds(1812, None))
        inv = evs[1]
        assert inv.snapshot == _ds(1812, None)
        assert isinstance(inv.failure, InitFailureRead)
        assert isinstance(inv.failure.error, ReadSnapshotFailed)
        assert inv.failure.error.reason.startswith("ReadFailed ")
        assert not (db / "ledger" / "1812").exists()
        assert o.starts()[0].snapshot == _ds(1293)
        _assert_reaches_haskells_1812_header_state(o)
    finally:
        o.close()


def test_take_snapshot_now_after_open_rewrites_haskells_files(tmp_path: Path) -> None:
    """After the in-place open, ``takeSnapshotNOW TakeAtVolatileTip (Just "vibe")``
    (V2.hs:198-260) writes ``ledger/1812_vibe/`` whose three files are
    ``1812_db-analyser``'s, ``meta`` checksum included: a Haskell node would load it.
    """
    db = _db(tmp_path)
    o = _Opened(db)
    try:
        o.internals.take_snapshot_now(WhereToTakeSnapshot.TakeAtVolatileTip, "vibe")
        assert [type(e).__name__ for e in o.snap_events()] == [
            "ConfiguredSnapshotPolicy",
            "TookSnapshot",
            "TookSnapshot",
        ]
        ours, theirs = db / "ledger" / "1812_vibe", CHAIN / "snapshot" / SNAP[1812]
        for f in ("state", "tables", "meta"):
            assert (ours / f).read_bytes() == (theirs / f).read_bytes(), f
    finally:
        o.close()
