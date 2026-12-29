"""``initialize``'s snapshot decisions, transcribed from Haskell (plan module 6.4, part b).

Each case names the lines of ``initialize`` / ``replayStartingWith`` it
transcribes, in
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs
(``API``) at 88ae3dbc (cardano-node 11.2.4), or the V2 ``TestInternals`` in
``.../Storage/LedgerDB/V2.hs`` (``V2``) and the in-memory backend in
``.../Storage/LedgerDB/V2/InMemory.hs`` (``InMemory``). The LedgerDB runs the
``TestBlock`` ledger with the in-memory backend and the ``TestBlock``
snapshot codec, whose file sizes the Haskell state-machine traces check
(tests/conformance/storage/test_ledger_db_v2_haskell_traces.py).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import block_real_point, real_point_to_point
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.ledger_db import snapshots as sn
from vibe.cardano.storage.ledger_db.api import (
    DiskSnapshot,
    InitFailure,
    InitFailureGenesis,
    InitFailureRead,
    InitFailureTooRecent,
    InitFromGenesis,
    InitFromSnapshot,
    MetadataBackendMismatch,
    MetadataFileDoesNotExist,
    MetadataInvalid,
    ReadMetadataError,
    ReadSnapshotDataCorruption,
    ReadSnapshotFailed,
    ReadSnapshotIsLegacy,
    ReplayedBlock,
    ReplayFromGenesis,
    ReplayFromSnapshot,
    ReplayGoal,
    ReplayStart,
    StreamCorruptedError,
    TraceReplayProgressEvent,
    TraceReplayStartEvent,
    WhereToTakeSnapshot,
    initialize,
    with_tip_forker,
)
from vibe.cardano.storage.ledger_db.open_db import LedgerDBSnapshotEvent, LedgerReplayEvent
from vibe.cardano.testing.ledger_db_test_block import (
    GENESIS_TOKEN,
    TestLedger,
    Token,
    gen_blocks,
)
from vibe.cardano.testing.ledger_db_test_block_codec import test_block_snapshot_codec
from vibe.cardano.testing.ledger_db_v2 import ChainStream, ledger_db_parts, open_ledger_db

K = 3
CHAIN = gen_blocks(10, ORIGIN)  # slots 1..10
CODEC = test_block_snapshot_codec()


def _pt(slot: int) -> Any:
    return CHAIN[slot - 1].point()


def _rp(slot: int) -> Any:
    return block_real_point(CHAIN[slot - 1])


def _ds(slot: int, suffix: str | None = None) -> DiskSnapshot:
    return DiskSnapshot(slot, suffix)


def _fs(tmp_path: Path) -> Any:
    root = tmp_path / "ledger"
    root.mkdir(exist_ok=True)
    return io_has_fs(MountPoint(str(root)))


def _state_at(slot: int) -> tuple[TestLedger, dict[Token, Any]]:
    """The TestBlock ledger state and tables after ``CHAIN[:slot]``."""
    toks = {GENESIS_TOKEN} | {Token(b.point()) for b in CHAIN[:slot]}
    return TestLedger(_pt(slot), frozenset(toks)), {Token(_pt(slot)): ()}


def _write(fs: Any, slot: int, suffix: str | None = None) -> DiskSnapshot:
    st, tables = _state_at(slot)
    took = sn.take_snapshot(
        fs,
        CODEC,
        lambda _e: None,
        suffix,
        st,
        sn.in_memory_take_handle_snapshot(fs, CODEC, tables),
    )
    assert took is not None
    return took[0]


class _Init:
    """``initialize`` over ``mkInitDb`` with the in-memory backend, as ``openDBInternal`` calls it."""

    def __init__(self, tmp_path: Path) -> None:
        self.fs = _fs(tmp_path)
        self.root = tmp_path / "ledger"
        self.parts = ledger_db_parts(K, has_fs=self.fs, codec=CODEC)
        self.replay: list[Any] = []

    def run(
        self, goal: Any, *, is_ebb: bool = False, immutable: list[Any] | None = None
    ) -> tuple[Any, Any]:
        imm = CHAIN[:9] if immutable is None else immutable
        for b in imm:
            self.parts.store[block_real_point(b)] = b
        evs = self.parts.events
        return initialize(
            self.replay.append,
            lambda ev: evs.append(LedgerDBSnapshotEvent(ev)),
            self.parts.args.lgr_config,
            ChainStream(imm),
            goal,
            is_ebb,
            self.parts.init_db,
            self.parts.snap_manager,
        )

    def snap_events(self) -> list[Any]:
        return [e.event for e in self.parts.events if isinstance(e, LedgerDBSnapshotEvent)]

    def listed(self) -> list[str]:
        return sorted(p.name for p in self.root.iterdir())

    def replayed(self) -> list[ReplayedBlock]:
        return [e.event for e in self.replay if isinstance(e, TraceReplayProgressEvent)]


def _tip(db: Any) -> Any:
    return db.current().last_applied_point


def test_no_snapshot_starts_at_genesis_and_replays_every_block(tmp_path: Path) -> None:
    """API:590-606: out of snapshots, ``ReplayFromGenesis``, then one ``ReplayedBlock`` per block."""
    t = _Init(tmp_path)
    log, db = t.run(_pt(9))
    assert log == InitFromGenesis()
    assert t.replay[0] == TraceReplayStartEvent(ReplayFromGenesis())
    assert t.replay[1:] == [
        TraceReplayProgressEvent(
            ReplayedBlock(_rp(s), (), ReplayStart(ORIGIN), ReplayGoal(_pt(9)))
        )
        for s in range(1, 10)
    ]
    assert _tip(db) == _pt(9)


def test_the_newest_snapshot_at_the_goal_loads(tmp_path: Path) -> None:
    """API:579-584 (``IsNotEBB``: ``dsNumber s > slot`` only) and :631-646: the 9 loads, nothing replays."""
    t = _Init(tmp_path)
    for s in (3, 5, 9):
        _write(t.fs, s)
    log, db = t.run(_pt(9))
    assert log == InitFromSnapshot(_ds(9), _rp(9))
    assert t.replay == [
        TraceReplayStartEvent(ReplayFromSnapshot(_ds(9), ReplayStart(real_point_to_point(_rp(9)))))
    ]
    assert _tip(db) == _pt(9)
    assert t.snap_events() == []


def test_an_ebb_goal_makes_its_own_slot_too_recent(tmp_path: Path) -> None:
    """API:579-584 (``IsEBB``: ``dsNumber s >= slot``) and :608-612: 9 is deleted and traced, 5 loads."""
    t = _Init(tmp_path)
    for s in (3, 5, 9):
        _write(t.fs, s)
    log, db = t.run(_pt(9), is_ebb=True)
    err = InitFailureTooRecent(_ds(9), _pt(9))
    assert log == InitFailure(_ds(9), err, InitFromSnapshot(_ds(5), _rp(5)))
    assert t.snap_events() == [sn.DeletedSnapshot(_ds(9)), sn.InvalidSnapshot(_ds(9), err)]
    assert t.listed() == ["3", "5"]
    assert [e.point for e in t.replayed()] == [_rp(s) for s in (6, 7, 8, 9)]
    assert {e.start for e in t.replayed()} == {ReplayStart(_pt(5))}
    assert _tip(db) == _pt(9)


def test_a_goal_at_origin_rejects_every_snapshot(tmp_path: Path) -> None:
    """API:580-581: at ``Origin`` every snapshot is too recent; only temporary ones are deleted."""
    t = _Init(tmp_path)
    _write(t.fs, 3)
    _write(t.fs, 9, "keep")
    log, db = t.run(ORIGIN, immutable=[])
    assert log == InitFailure(
        _ds(9, "keep"),
        InitFailureTooRecent(_ds(9, "keep"), ORIGIN),
        InitFailure(_ds(3), InitFailureTooRecent(_ds(3), ORIGIN), InitFromGenesis()),
    )
    assert t.listed() == ["9_keep"]
    assert _tip(db) == ORIGIN


def test_a_snapshot_without_meta_is_skipped_not_deleted_and_not_rewritten(tmp_path: Path) -> None:
    """API:613-617 (``MetadataFileDoesNotExist``: trace and skip) and InMemory:208-211.

    A snapshot write cut before its ``meta`` (the last file, InMemory:221-226)
    is skipped and kept; the LedgerDB then does not write that slot again,
    because ``implTakeSnapshot`` sees the name listed.
    """
    t = _Init(tmp_path)
    _write(t.fs, 5)
    _write(t.fs, 9)
    (t.root / "9" / "meta").unlink()
    log, db = t.run(_pt(9))
    err = InitFailureRead(ReadMetadataError("9/meta", MetadataFileDoesNotExist()))
    assert log == InitFailure(_ds(9), err, InitFromSnapshot(_ds(5), _rp(5)))
    assert t.snap_events() == [sn.InvalidSnapshot(_ds(9), err)]
    assert t.listed() == ["5", "9"]
    ldb, internals = t.parts.init_db.mk_ledger_db(db)
    internals.take_snapshot_now(WhereToTakeSnapshot.TakeAtVolatileTip, None)
    assert not (t.root / "9" / "meta").exists()
    assert not any(isinstance(e, sn.TookSnapshot) for e in t.snap_events())
    ldb.close_db()


def test_a_meta_of_another_backend_is_skipped_not_deleted(tmp_path: Path) -> None:
    """API:618-622: ``MetadataBackendMismatch`` is traced and skipped, never deleted."""
    t = _Init(tmp_path)
    _write(t.fs, 5)
    _write(t.fs, 9)
    meta = t.root / "9" / "meta"
    m = json.loads(meta.read_text())
    m["backend"] = "utxohd-lsm"
    meta.write_text(json.dumps(m, separators=(",", ":")))
    log, _db = t.run(_pt(9))
    err = InitFailureRead(ReadMetadataError("9/meta", MetadataBackendMismatch()))
    assert log == InitFailure(_ds(9), err, InitFromSnapshot(_ds(5), _rp(5)))
    assert t.listed() == ["5", "9"]


def test_a_legacy_file_snapshot_is_skipped_not_deleted(tmp_path: Path) -> None:
    """API:623-627: ``ledger/<n>`` as a file is ``ReadSnapshotIsLegacy``: traced, skipped, kept."""
    t = _Init(tmp_path)
    _write(t.fs, 5)
    (t.root / "9").write_bytes(b"\x82\x01")
    log, _db = t.run(_pt(9))
    err = InitFailureRead(ReadSnapshotIsLegacy())
    assert log == InitFailure(_ds(9), err, InitFromSnapshot(_ds(5), _rp(5)))
    assert t.snap_events() == [sn.InvalidSnapshot(_ds(9), err)]
    assert t.listed() == ["5", "9"]


@pytest.mark.parametrize("suffix", [None, "keep"])
def test_a_truncated_state_is_deleted_if_temporary(tmp_path: Path, suffix: str | None) -> None:
    """API:628-633: ``ReadSnapshotFailed`` deletes a temporary snapshot (a permanent one stays), then the next loads."""
    t = _Init(tmp_path)
    _write(t.fs, 5)
    s9 = _write(t.fs, 9, suffix)
    (t.root / sn.snapshot_to_dir_name(s9) / "state").write_bytes(b"")
    log, _db = t.run(_pt(9))
    assert isinstance(log, InitFailure) and log.snapshot == s9
    assert isinstance(log.failure, InitFailureRead)
    assert isinstance(log.failure.error, ReadSnapshotFailed)
    assert log.log == InitFromSnapshot(_ds(5), _rp(5))
    assert t.listed() == (["5"] if suffix is None else ["5", "9_keep"])


def test_a_corrupt_newest_snapshot_falls_back_to_the_next_one_whole(tmp_path: Path) -> None:
    """API:559-637 (``tryNewestFirst``): the newest snapshot's state does not decode,
    so ``initialize`` deletes it and loads the next newest, state and tables from
    that one snapshot, then replays to the goal.

    The case the legacy Mithril boot got wrong (milestones row "The Mithril
    boot's snapshot choice beyond the ledger view"): it gave up on the ledger
    state when the newest snapshot did not decode, and read its other pieces
    from whichever snapshot directory sorted last. M7.6.9d boots through
    ``open_chain_db``, whose LedgerDB opens the snapshot itself.
    """
    t = _Init(tmp_path)
    for s in (3, 5, 9):
        _write(t.fs, s)
    state = t.root / "9" / "state"
    state.write_bytes(b"\xff" * len(state.read_bytes()))
    log, db = t.run(_pt(9))
    assert isinstance(log, InitFailure) and log.snapshot == _ds(9)
    assert isinstance(log.failure, InitFailureRead)
    assert isinstance(log.failure.error, ReadSnapshotFailed)
    assert log.log == InitFromSnapshot(_ds(5), _rp(5))
    assert t.listed() == ["3", "5"]
    assert t.replay[0] == TraceReplayStartEvent(
        ReplayFromSnapshot(_ds(5), ReplayStart(real_point_to_point(_rp(5))))
    )
    assert [e.point for e in t.replayed()] == [_rp(s) for s in (6, 7, 8, 9)]
    assert {e.start for e in t.replayed()} == {ReplayStart(_pt(5))}
    assert _tip(db) == _pt(9)


def test_a_checksum_mismatch_is_data_corruption_and_deleted(tmp_path: Path) -> None:
    """API:628-633 with ``ReadSnapshotDataCorruption`` (InMemory:266-270)."""
    t = _Init(tmp_path)
    _write(t.fs, 5)
    _write(t.fs, 9)
    meta = t.root / "9" / "meta"
    m = json.loads(meta.read_text())
    m["checksum"] = (m["checksum"] + 1) % 2**32
    meta.write_text(json.dumps(m, separators=(",", ":")))
    log, _db = t.run(_pt(9))
    err = InitFailureRead(ReadSnapshotDataCorruption())
    assert log == InitFailure(_ds(9), err, InitFromSnapshot(_ds(5), _rp(5)))
    assert t.snap_events() == [sn.DeletedSnapshot(_ds(9)), sn.InvalidSnapshot(_ds(9), err)]
    assert t.listed() == ["5"]


def test_an_invalid_meta_and_a_genesis_state_are_deleted(tmp_path: Path) -> None:
    """API:628-633 for ``MetadataInvalid`` and ``InitFailureGenesis`` (InMemory:244-258)."""
    t = _Init(tmp_path)
    _write(t.fs, 3)
    _write(t.fs, 5)
    (t.root / "5" / "meta").write_bytes(b"{")
    # A snapshot whose state is at Origin, written as implTakeSnapshot writes one.
    g = DiskSnapshot(9, None)
    st, tables = TestLedger(ORIGIN, frozenset({GENESIS_TOKEN})), {GENESIS_TOKEN: ()}
    t.fs.create_directory_if_missing(True, sn.snapshot_to_dir_path(g))
    crc1 = sn.write_ext_ledger_state(t.fs, CODEC, sn.snapshot_to_state_path(g), st)
    crc2 = sn.in_memory_take_handle_snapshot(t.fs, CODEC, tables)(st, "9")
    sn.write_snapshot_metadata(
        t.fs,
        g,
        sn.SnapshotMetadata(
            sn.SnapshotBackend.UTXOHD_MEM,
            sn.crc_of_concat(crc1, crc2),
            sn.TablesCodecVersion.TABLES_CODEC_VERSION1,
        ),
    )
    log, _db = t.run(_pt(9))
    assert log.snapshot == g and log.failure == InitFailureGenesis()
    assert log.log.snapshot == _ds(5)
    assert isinstance(log.log.failure.error, ReadMetadataError)
    assert isinstance(log.log.failure.error.error, MetadataInvalid)
    assert log.log.log == InitFromSnapshot(_ds(3), _rp(3))
    assert t.listed() == ["3"]


def test_the_init_log_nests_outer_first(tmp_path: Path) -> None:
    """API:607-646: ``acc . InitFailure s e``: the first failure is the outermost."""
    t = _Init(tmp_path)
    for s in (3, 5, 9):
        _write(t.fs, s)
    for s in ("5", "9"):
        (t.root / s / "state").write_bytes(b"")
    log, _db = t.run(_pt(9))
    assert isinstance(log, InitFailure) and log.snapshot == _ds(9)
    assert isinstance(log.log, InitFailure) and log.log.snapshot == _ds(5)
    assert log.log.log == InitFromSnapshot(_ds(3), _rp(3))
    kinds = [type(e).__name__ for e in t.snap_events()]
    assert kinds == ["DeletedSnapshot", "InvalidSnapshot", "DeletedSnapshot", "InvalidSnapshot"]


def test_a_snapshot_tip_missing_from_the_stream_is_a_critical_error(tmp_path: Path) -> None:
    """API:678-692: ``streamAll`` answers ``Left``; Haskell calls ``error`` with this text."""
    t = _Init(tmp_path)
    _write(t.fs, 9)
    with pytest.raises(StreamCorruptedError) as e:
        t.run(_pt(9), immutable=CHAIN[:5])
    msg = str(e.value)
    assert msg.startswith(
        "Critical invariant violation: block Point (At (Block {blockPointSlot = SlotNo 9,"
    )
    assert msg.endswith(" that was in immutable db is gone before we could open ledgerdb")


def test_wipe_keeps_permanent_snapshots_and_truncate_only_empties_state(tmp_path: Path) -> None:
    """V2:219 (``destroySnapshots``: ``deleteSnapshotIfTemporary``) and V2:257-261 (only ``state``)."""
    fs = _fs(tmp_path)
    root = tmp_path / "ledger"
    _write(fs, 3)
    _write(fs, 5, "keep")
    db = open_ledger_db(K, CHAIN[:5], has_fs=fs, codec=CODEC)
    sizes = {p: p.stat().st_size for p in root.rglob("*") if p.is_file()}
    db.internals.truncate_snapshots()
    for p, size in sizes.items():
        assert p.stat().st_size == (0 if p.name == "state" else size)
    db.internals.wipe_ledger_db()
    assert sorted(p.name for p in root.iterdir()) == ["5_keep"]
    db.internals.close_ledger_db()


def test_a_snapshot_round_trips_through_close_and_reopen(tmp_path: Path) -> None:
    """V2:209-218 (``takeSnapshotNOW TakeAtVolatileTip``), then ``openDBInternal`` (LedgerDB.hs:144-168)."""
    fs = _fs(tmp_path)
    db = open_ledger_db(K, CHAIN[:6], has_fs=fs, codec=CODEC)
    db.validate(0, CHAIN[6:9])
    handles = db.internals.get_num_ledger_tables_handles()
    balance = db.handle_balance()
    db.internals.take_snapshot_now(WhereToTakeSnapshot.TakeAtVolatileTip, "x")
    assert (db.internals.get_num_ledger_tables_handles(), db.handle_balance()) == (
        handles,
        balance,
    )
    took = [e for e in db.snapshot_events() if isinstance(e, sn.TookSnapshot)]
    assert [(e.snapshot, e.point) for e in took] == [(_ds(9, "x"), _rp(9))] * 2
    tip = db.ldb.get_volatile_tip()
    db.internals.close_ledger_db()
    again = open_ledger_db(K, CHAIN[:9], has_fs=fs, codec=CODEC)
    replay = [e.event for e in again.events if isinstance(e, LedgerReplayEvent)]
    assert replay == [TraceReplayStartEvent(ReplayFromSnapshot(_ds(9, "x"), ReplayStart(_pt(9))))]
    assert again.ldb.get_volatile_tip() == tip
    with with_tip_forker(again.ldb) as frk:
        assert frk.forker_read_tables([Token(_pt(9)), GENESIS_TOKEN]) == {Token(_pt(9)): ()}
    again.internals.close_ledger_db()
