"""DB marker, DB lock, clean-shutdown marker and exit reasons, against the Haskell sources.

Haskell: ``Ouroboros.Consensus.Node.{DbMarker,DbLock,Recovery,Exit}``
(vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/). Byte-for-byte
comparison with a marker written by cardano-node 11.2.4, and lock exclusion
between the two nodes, run the 11.2.4 node from the oracle image
(``vibe.tools.oracle.haskell_node``, marked ``oracle``); they skip, with the
reason, unless the host is Linux and has the image.
"""

from __future__ import annotations

import fcntl
import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from vibe.cardano.node import db_lock, db_marker, recovery
from vibe.cardano.node.db_root_fs import DbRootFS
from vibe.cardano.node.exit import ExitReason, to_exit_reason
from vibe.cardano.storage.chain_db.api import ChainDbFailure, ChainDbMissingBlock, LgrDbFailure
from vibe.cardano.storage.fs.api import (
    AllowExisting,
    AppendMode,
    FsError,
    FsErrorPath,
    FsErrorType,
    FsPath,
    Handle,
    MountPoint,
    WriteMode,
)
from vibe.cardano.storage.immutable_db import api as imm
from vibe.cardano.storage.volatile_db import api as vol
from vibe.cardano.testing.fakes.fs import SimBlockIO, SimHasFS
from vibe.core.resource_registry import AsyncCancelled, ExceptionInLinkedThread
from vibe.tools.oracle.haskell_node import HaskellNodeOnDb, haskell_node_skip_reason

MP = MountPoint("/db")
PREVIEW_CONFIG = (
    Path(__file__).resolve().parents[4] / "infra/preview-deploy/haskell-preview/config"
)
HASKELL_NODE_SKIP = haskell_node_skip_reason()
MARKER = "/db/protocolMagicId"


def _fs_error(kind: FsErrorType) -> FsError:
    return FsError(kind, FsErrorPath(None, FsPath(("x",))), "test", None, False)


def _check_real(mp: MountPoint, magic: int = 2) -> db_marker.DbMarkerError | None:
    """``check_db_marker`` on a real directory, as ``std_with_checked_db`` calls it."""
    fs = DbRootFS(mp)
    return db_marker.check_db_marker(fs, mp, magic, fs)


# ---------------------------------------------------------------------------
# DbMarker
# ---------------------------------------------------------------------------


class TestDbMarkerContents:
    @pytest.mark.parametrize(
        ("magic", "expected"),
        [(2, b"2"), (1, b"1"), (764824073, b"764824073"), (42, b"42"), (2**32 - 1, b"4294967295")],
    )
    def test_decimal_ascii_no_newline(self, magic: int, expected: bytes) -> None:
        # BS.Char8.pack (show (nm :: Word32)) (DbMarker.hs:171-173)
        assert db_marker.db_marker_contents(magic) == expected
        assert db_marker.db_marker_parse(MARKER, expected) == magic

    @pytest.mark.parametrize("magic", [-1, 2**32])
    def test_not_a_word32(self, magic: int) -> None:
        with pytest.raises(ValueError):
            db_marker.db_marker_contents(magic)

    @pytest.mark.parametrize(
        ("contents", "magic"),
        [
            (b"2\n", 2),  # readMaybe allows trailing white space
            (b"  2", 2),
            (b"\t2\r\n", 2),
            (b"\xa02\xa0", 2),  # isSpace '\xa0' on the Latin-1 unpack
            (b"(2)", 2),
            (b"( (2) ) ", 2),
            (b"-1", 2**32 - 1),  # read via Int, wrapped by fromIntegral
            (b"- 1", 2**32 - 1),
            (b"(-2)", 2**32 - 2),
            (b"0x10", 16),
            (b"0X1f", 31),
            (b"0o17", 15),
            (b"007", 7),
            (b"4294967298", 2),  # wraps modulo 2^32
        ],
    )
    def test_parse_accepts_what_haskell_read_accepts(self, contents: bytes, magic: int) -> None:
        assert db_marker.db_marker_parse(MARKER, contents) == magic

    @pytest.mark.parametrize(
        "contents",
        [
            b"",
            b" ",
            b"abc",
            b"2.0",
            b"2e0",
            b"2 3",
            b"+2",
            b"--2",
            b"-(2)",
            b"(2",
            b"2)",
            b"0x",
            b"1_000",
            b"0b1",
        ],
    )
    def test_parse_rejects_the_rest(self, contents: bytes) -> None:
        err = db_marker.db_marker_parse(MARKER, contents)
        assert isinstance(err, db_marker.CorruptDbMarker)
        assert str(err) == f'Corrupt or unreadable "{MARKER}"'


class TestCheckDbMarker:
    def test_empty_dir_gets_the_marker(self) -> None:
        fs = SimHasFS()
        assert db_marker.check_db_marker(fs, MP, 2, SimBlockIO(fs)) is None
        assert bytes(fs.files[("protocolMagicId",)]) == b"2"
        assert db_marker.check_db_marker(fs, MP, 2, SimBlockIO(fs)) is None  # idempotent

    def test_wrong_magic(self) -> None:
        fs = SimHasFS()
        fs.files[("protocolMagicId",)] = bytearray(b"764824073")
        err = db_marker.check_db_marker(fs, MP, 2, SimBlockIO(fs))
        assert isinstance(err, db_marker.NetworkMagicMismatch)
        assert (err.path, err.actual, err.expected) == (MARKER, 764824073, 2)
        assert str(err) == (
            f'Wrong NetworkMagic in "{MARKER}": NetworkMagic 764824073, '
            "but expected: NetworkMagic 2"
        )

    def test_not_empty_without_marker(self) -> None:
        fs = SimHasFS()
        fs.dirs.add(("immutable",))
        err = db_marker.check_db_marker(fs, MP, 2, SimBlockIO(fs))
        assert isinstance(err, db_marker.NoDbMarkerAndNotEmpty)
        assert str(err) == f'Missing "{MARKER}" but the folder was not empty'
        assert ("protocolMagicId",) not in fs.files

    def test_corrupt_marker(self) -> None:
        fs = SimHasFS()
        fs.files[("protocolMagicId",)] = bytearray(b"preview")
        assert isinstance(
            db_marker.check_db_marker(fs, MP, 2, SimBlockIO(fs)), db_marker.CorruptDbMarker
        )

    def test_fs_errors_propagate(self) -> None:
        fs = SimHasFS(errors=lambda op, p: FsErrorType.FS_DEVICE_FULL if op == "h_open" else None)
        with pytest.raises(FsError):
            db_marker.check_db_marker(fs, MP, 2, SimBlockIO(fs))

    def test_real_dir_created_without_parents(self, tmp_path: Path) -> None:
        db = tmp_path / "db"
        mp = MountPoint(str(db))
        assert _check_real(mp) is None
        assert (db / "protocolMagicId").read_bytes() == b"2"
        # createDirectoryIfMissing False: the parent must exist.
        deep = MountPoint(str(tmp_path / "no" / "such"))
        with pytest.raises(FsError) as ei:
            _check_real(deep)
        assert ei.value.fs_error_type is FsErrorType.FS_RESOURCE_DOES_NOT_EXIST


class _NoSync:
    """A ``HasBlockIO`` that synchronises nothing: Haskell's ``checkDbMarker``."""

    def h_synchronise(self, h: object) -> None:
        pass

    def synchronise_directory(self, path: FsPath) -> None:
        pass


def _first_start_then_cut(block_io_of, *, keep_entries: bool) -> SimHasFS:
    """A first start on an empty root, the ChainDB's directories, then a power cut.

    The cut comes before any write-back, as in VNODE-806's seed-2718 cycle 1
    (20.9 s after the first start, LazyFS's write-back is 30 s): nothing the
    node wrote is durable unless it was synchronised.
    """
    fs = SimHasFS()
    crash = SimBlockIO(fs)  # the device: only what is synchronised through it survives
    assert db_marker.check_db_marker(fs, MP, 2, block_io_of(crash)) is None
    for d in ("immutable", "volatile", "ledger"):  # openChainDB's mounts, after the marker
        fs.create_directory(FsPath((d,)))
    lock = fs.h_open(FsPath(("lock",)), WriteMode(AllowExisting.ALLOW_EXISTING))
    fs.h_close(lock)
    crash.power_cut(keep_entries=keep_entries)
    return fs


class TestDbMarkerPowerCut:
    """M7.2.8c (VNODE-808): a power cut right after the first start must not stop restarts.

    ``keep_entries=True`` is LazyFS's cut (entries kept, un-fsynced bytes
    dropped), the one the devnet battery found; ``False`` drops unsynchronised
    entries as well. A real file system may do either.
    """

    @pytest.mark.parametrize("keep_entries", [True, False])
    def test_marker_survives_a_cut_after_creation(self, keep_entries: bool) -> None:
        fs = _first_start_then_cut(lambda crash: crash, keep_entries=keep_entries)
        assert bytes(fs.files[("protocolMagicId",)]) == b"2"
        assert db_marker.check_db_marker(fs, MP, 2, SimBlockIO(fs)) is None

    def test_without_the_fsync_a_cut_leaves_an_empty_marker(self) -> None:
        """Haskell's behaviour, the finding: an empty marker, refused on every restart."""
        fs = _first_start_then_cut(lambda crash: _NoSync(), keep_entries=True)
        assert bytes(fs.files[("protocolMagicId",)]) == b""
        err = db_marker.check_db_marker(fs, MP, 2, SimBlockIO(fs))
        assert isinstance(err, db_marker.CorruptDbMarker)

    def test_the_file_fsync_alone_does_not_keep_the_entry(self) -> None:
        """Without the root's fsync the marker's entry is not durable.

        Here every later entry is lost with it and the restart sees an empty
        root, but POSIX does not order directory updates: a surviving later
        entry (``immutable/``, ``lock``) with no marker is
        ``NoDbMarkerAndNotEmpty`` on every restart. The root's fsync rules
        that out.
        """

        class FileOnly(_NoSync):
            def __init__(self, crash: SimBlockIO) -> None:
                self.crash = crash

            def h_synchronise(self, h: object) -> None:
                self.crash.h_synchronise(h)  # type: ignore[arg-type]

        fs = _first_start_then_cut(FileOnly, keep_entries=False)
        assert ("protocolMagicId",) not in fs.files

    @pytest.mark.parametrize("cut_at", ["h_put_some", "h_synchronise"])
    def test_a_cut_inside_the_creation_is_recovered_on_restart(self, cut_at: str) -> None:
        """The power goes inside the marker's creation, LazyFS-style (entry kept).

        The cut leaves an empty marker, the root's only entry. Haskell
        refuses it on every restart (``CorruptDbMarker``); vibe's restart
        removes it and writes the marker again, durably.
        """

        class _Cut(Exception):
            pass

        fs = SimHasFS()
        crash = SimBlockIO(fs)
        put_some = fs.h_put_some

        def cut_then_raise(*args: object) -> None:
            crash.power_cut(keep_entries=True)
            raise _Cut

        class CutDuringSync(_NoSync):
            def h_synchronise(self, h: object) -> None:
                cut_then_raise()

        if cut_at == "h_put_some":
            fs.h_put_some = cut_then_raise  # type: ignore[method-assign,assignment]
        with pytest.raises(_Cut):
            db_marker.check_db_marker(fs, MP, 2, CutDuringSync())
        fs.h_put_some = put_some  # type: ignore[method-assign]
        assert fs.files == {("protocolMagicId",): bytearray(b"")}
        # the restart
        restart = SimBlockIO(fs)
        assert db_marker.check_db_marker(fs, MP, 2, restart) is None
        assert bytes(fs.files[("protocolMagicId",)]) == b"2"
        # the removal is synchronised before the new marker is created
        assert restart.syncs == [
            ("synchronise_directory", ()),
            ("h_synchronise", ("protocolMagicId",)),
            ("synchronise_directory", ()),
        ]
        restart.power_cut(keep_entries=False)
        assert bytes(fs.files[("protocolMagicId",)]) == b"2"

    def test_the_file_is_synchronised_before_its_directory(self) -> None:
        fs = SimHasFS()
        crash = SimBlockIO(fs)
        assert db_marker.check_db_marker(fs, MP, 2, crash) is None
        assert crash.syncs == [
            ("h_synchronise", ("protocolMagicId",)),
            ("synchronise_directory", ()),
        ]
        # an existing marker is only read: nothing is synchronised
        assert db_marker.check_db_marker(fs, MP, 2, crash) is None
        assert len(crash.syncs) == 2

    @pytest.mark.parametrize("op", ["h_synchronise", "synchronise_directory"])
    def test_a_failed_synchronisation_propagates(self, op: str) -> None:
        fs = SimHasFS(errors=lambda o, p: FsErrorType.FS_OTHER if o == op else None)
        with pytest.raises(FsError):
            db_marker.check_db_marker(fs, MP, 2, SimBlockIO(fs))
        assert not any(fs.h_is_open(Handle(raw, FsPath(()))) for raw in range(4))

    def test_real_dir_fsyncs_the_marker_then_the_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = tmp_path / "db"
        synced: list[tuple[int, int]] = []
        real_fsync = os.fsync

        def fsync(fd: int) -> None:
            st = os.fstat(fd)
            synced.append((st.st_dev, st.st_ino))
            real_fsync(fd)

        monkeypatch.setattr(os, "fsync", fsync)
        assert _check_real(MountPoint(str(db))) is None
        ino = lambda p: (p.stat().st_dev, p.stat().st_ino)  # noqa: E731
        assert synced == [ino(db / "protocolMagicId"), ino(db)]
        synced.clear()
        assert _check_real(MountPoint(str(db))) is None  # the read path does not sync
        assert synced == []


class TestDbMarkerCutCreation:
    """M7.2.8c (VNODE-808): which markers the start-up treats as a cut creation.

    Only a proper prefix of ``dbMarkerContents`` that is the root's only
    entry is written again; everything else is Haskell's ``checkDbMarker``.
    """

    MAINNET = 764824073

    def _lone(self, contents: bytes) -> SimHasFS:
        fs = SimHasFS()
        fs.files[("protocolMagicId",)] = bytearray(contents)
        return fs

    def test_a_lone_empty_marker_is_written_again(self) -> None:
        fs = self._lone(b"")
        crash = SimBlockIO(fs)
        assert db_marker.check_db_marker(fs, MP, 2, crash) is None
        assert fs.files == {("protocolMagicId",): bytearray(b"2")}
        assert [op for op, _ in crash.syncs] == [
            "synchronise_directory",
            "h_synchronise",
            "synchronise_directory",
        ]

    @pytest.mark.parametrize("prefix", [b"7", b"7648", b"76482407"])
    def test_a_lone_prefix_is_written_again(self, prefix: bytes) -> None:
        """Haskell parses these (``NetworkMagicMismatch``); vibe writes the marker again."""
        assert isinstance(
            db_marker.db_marker_parse(MARKER, prefix), int
        )  # Haskell's answer would be a mismatch, not a corruption
        fs = self._lone(prefix)
        assert db_marker.check_db_marker(fs, MP, self.MAINNET, SimBlockIO(fs)) is None
        assert fs.files == {("protocolMagicId",): bytearray(b"764824073")}

    @pytest.mark.parametrize("garbage", [b"x", b"7x", b"8", b" ", b"2\n"])
    def test_lone_non_prefix_contents_are_haskells_answer(self, garbage: bytes) -> None:
        """Not a prefix of ``764824073``: ``checkDbMarker``'s parse decides, unchanged."""
        fs = self._lone(garbage)
        err = db_marker.check_db_marker(fs, MP, self.MAINNET, SimBlockIO(fs))
        parsed = db_marker.db_marker_parse(MARKER, garbage)
        if isinstance(parsed, db_marker.DbMarkerError):
            assert isinstance(err, db_marker.CorruptDbMarker)
        else:
            assert isinstance(err, db_marker.NetworkMagicMismatch)
        assert bytes(fs.files[("protocolMagicId",)]) == garbage  # left alone

    def test_lone_non_prefix_garbage_is_corrupt(self) -> None:
        fs = self._lone(b"x")
        err = db_marker.check_db_marker(fs, MP, 2, SimBlockIO(fs))
        assert isinstance(err, db_marker.CorruptDbMarker)
        assert str(err) == f'Corrupt or unreadable "{MARKER}"'

    @pytest.mark.parametrize(
        "other", [("file", "lock"), ("file", "clean"), ("dir", "immutable"), ("file", ".x")]
    )
    def test_a_prefix_beside_another_entry_is_haskells_corrupt(
        self, other: tuple[str, str]
    ) -> None:
        kind, name = other
        fs = self._lone(b"")
        if kind == "dir":
            fs.dirs.add((name,))
        else:
            fs.files[(name,)] = bytearray()
        crash = SimBlockIO(fs)
        assert isinstance(db_marker.check_db_marker(fs, MP, 2, crash), db_marker.CorruptDbMarker)
        assert bytes(fs.files[("protocolMagicId",)]) == b""
        assert crash.syncs == []

    def test_a_non_empty_prefix_beside_another_entry_is_haskells_mismatch(self) -> None:
        fs = self._lone(b"7648")
        fs.dirs.add(("immutable",))
        err = db_marker.check_db_marker(fs, MP, self.MAINNET, SimBlockIO(fs))
        assert isinstance(err, db_marker.NetworkMagicMismatch)
        assert (err.actual, err.expected) == (7648, self.MAINNET)

    @pytest.mark.parametrize("contents", [b"764824073", b"1", b"22"])
    def test_a_full_wrong_magic_is_a_mismatch(self, contents: bytes) -> None:
        """A whole other magic, or a longer value: never a prefix, so Haskell's answer."""
        fs = self._lone(contents)
        err = db_marker.check_db_marker(fs, MP, 2, SimBlockIO(fs))
        assert isinstance(err, db_marker.NetworkMagicMismatch)
        assert bytes(fs.files[("protocolMagicId",)]) == contents

    def test_a_full_right_marker_is_only_read(self) -> None:
        fs = self._lone(b"2")
        crash = SimBlockIO(fs)
        assert db_marker.check_db_marker(fs, MP, 2, crash) is None
        assert crash.syncs == []

    def test_a_failed_removal_propagates(self) -> None:
        fs = SimHasFS(
            errors=lambda op, p: (
                FsErrorType.FS_INSUFFICIENT_PERMISSIONS if op == "remove_file" else None
            )
        )
        fs.files[("protocolMagicId",)] = bytearray(b"")
        with pytest.raises(FsError):
            db_marker.check_db_marker(fs, MP, 2, SimBlockIO(fs))

    @pytest.mark.parametrize(
        ("contents", "error"), [(b"", "CorruptDbMarker"), (b"7648", "NetworkMagicMismatch")]
    )
    def test_an_unlistable_root_gets_haskells_answer(self, contents: bytes, error: str) -> None:
        """Haskell never lists the root when a marker exists, so a failed listing
        must give its ``DbMarkerError``, not an ``FsError``.
        """
        fs = SimHasFS(
            errors=lambda op, p: (
                FsErrorType.FS_INSUFFICIENT_PERMISSIONS if op == "list_directory" else None
            )
        )
        fs.files[("protocolMagicId",)] = bytearray(contents)
        crash = SimBlockIO(fs)
        result = db_marker.check_db_marker(fs, MP, 764824073, crash)
        assert type(result).__name__ == error
        assert bytes(fs.files[("protocolMagicId",)]) == contents
        assert crash.syncs == []

    def test_real_dir_writes_a_lone_empty_marker_again(self, tmp_path: Path) -> None:
        db = tmp_path / "db"
        db.mkdir()
        (db / "protocolMagicId").write_bytes(b"")
        assert _check_real(MountPoint(str(db))) is None
        assert (db / "protocolMagicId").read_bytes() == b"2"
        assert sorted(p.name for p in db.iterdir()) == ["protocolMagicId"]

    def test_real_dir_empty_marker_beside_the_lock_is_corrupt(self, tmp_path: Path) -> None:
        db = tmp_path / "db"
        db.mkdir()
        (db / "protocolMagicId").write_bytes(b"")
        (db / "lock").write_bytes(b"")
        assert isinstance(_check_real(MountPoint(str(db))), db_marker.CorruptDbMarker)


class TestCheckedDbOrder:
    """The claim the cut-creation rule rests on: the marker is the root's first entry.

    ``std_with_checked_db`` checks (and creates) the marker before ``lock``
    exists and before the ChainDB opens, so a cut inside the marker's
    creation leaves it alone in the root.
    """

    def test_the_marker_is_complete_and_alone_before_the_lock(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from vibe.cardano.node import run

        db = tmp_path / "db"
        seen: dict[str, list[str]] = {}
        real_with_lock_db = run.with_lock_db

        def with_lock_db(mp: MountPoint):  # type: ignore[no-untyped-def]
            seen["before lock"] = sorted(p.name for p in db.iterdir())
            assert (db / "protocolMagicId").read_bytes() == b"2"
            return real_with_lock_db(mp)

        monkeypatch.setattr(run, "with_lock_db", with_lock_db)

        def body(clean: object, cont: object) -> str:
            seen["in body"] = sorted(p.name for p in db.iterdir())
            return "ran"

        assert run.std_with_checked_db(db, 2, body) == "ran"
        assert seen == {"before lock": ["protocolMagicId"], "in body": ["lock", "protocolMagicId"]}

    def test_the_shell_starts_over_a_lone_empty_marker(self, tmp_path: Path) -> None:
        from vibe.cardano.node import run

        db = tmp_path / "db"
        db.mkdir()
        (db / "protocolMagicId").write_bytes(b"")
        assert run.std_with_checked_db(db, 2, lambda clean, cont: "ran") == "ran"
        assert (db / "protocolMagicId").read_bytes() == b"2"


class TestSimBlockIO:
    """The power-cut model the marker tests rely on."""

    def test_unsynchronised_bytes_are_lost_and_synchronised_ones_kept(self) -> None:
        fs = SimHasFS()
        crash = SimBlockIO(fs)
        h = fs.h_open(FsPath(("f",)), AppendMode(AllowExisting.MUST_BE_NEW))
        fs.h_put_some(h, b"abc")
        crash.h_synchronise(h)
        fs.h_put_some(h, b"def")
        crash.power_cut(keep_entries=True)
        assert bytes(fs.files[("f",)]) == b"abc"
        assert not fs.h_is_open(h)

    def test_entries_need_their_directory_synchronised(self) -> None:
        fs = SimHasFS()
        fs.files[("old",)] = bytearray(b"x")
        crash = SimBlockIO(fs)
        fs.create_directory(FsPath(("d",)))
        fs.files[("d", "f")] = bytearray(b"y")
        fs.remove_file(FsPath(("old",)))
        crash.power_cut(keep_entries=False)
        assert fs.dirs == {()}
        assert fs.files == {("old",): bytearray(b"x")}  # the removal was not durable either

    def test_a_rename_keeps_the_synchronised_bytes(self) -> None:
        fs = SimHasFS()
        crash = SimBlockIO(fs)
        h = fs.h_open(FsPath(("tmp",)), AppendMode(AllowExisting.MUST_BE_NEW))
        fs.h_put_some(h, b"v1")
        crash.h_synchronise(h)
        fs.h_close(h)
        fs.rename_file(FsPath(("tmp",)), FsPath(("final",)))
        crash.synchronise_directory(FsPath(()))
        crash.power_cut(keep_entries=False)
        assert fs.files == {("final",): bytearray(b"v1")}

    def test_synchronising_a_missing_directory_fails(self) -> None:
        crash = SimBlockIO(SimHasFS())
        with pytest.raises(FsError) as ei:
            crash.synchronise_directory(FsPath(("nope",)))
        assert ei.value.fs_error_type is FsErrorType.FS_RESOURCE_DOES_NOT_EXIST


@pytest.mark.oracle
@pytest.mark.skipif(HASKELL_NODE_SKIP is not None, reason=HASKELL_NODE_SKIP or "")
def test_marker_bytes_equal_a_haskell_written_marker(tmp_path: Path) -> None:
    """cardano-node 11.2.4 creates the marker of a new preview DB; vibe writes the same bytes."""
    db = tmp_path / "db"
    node = HaskellNodeOnDb(db, PREVIEW_CONFIG)
    try:
        node.start()
        node.wait_ready()
        assert node.stop() == 0, node.logs()
    finally:
        node.close()
    haskell = (db / "protocolMagicId").read_bytes()
    assert haskell == db_marker.db_marker_contents(2) == b"2"
    mp = MountPoint(str(db))
    assert _check_real(mp) is None
    assert (db / "protocolMagicId").read_bytes() == haskell


@pytest.mark.oracle
@pytest.mark.skipif(HASKELL_NODE_SKIP is not None, reason=HASKELL_NODE_SKIP or "")
def test_marker_bytes_equal_a_haskell_preview_db_marker(tmp_path: Path) -> None:
    """The ``protocolMagicId`` file cardano-node 11.2.4 writes into a fresh
    preview database has the bytes vibe writes for preview's magic 2
    (``checkDbMarker``, DbMarker.hs:85-130; the file is the magic in decimal,
    no newline).
    """
    db = tmp_path / "db"
    node = HaskellNodeOnDb(db, PREVIEW_CONFIG)
    try:
        node.start()
        node.wait_ready()
        assert node.stop() == 0, node.logs()
    finally:
        node.close()
    assert (db / "protocolMagicId").read_bytes() == db_marker.db_marker_contents(2)


# ---------------------------------------------------------------------------
# DbLock
# ---------------------------------------------------------------------------


_HOLD_LOCK = textwrap.dedent(
    """
    import fcntl, os, sys, time
    fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT, 0o666)
    fcntl.flock(fd, fcntl.LOCK_EX)
    print("locked", flush=True)
    time.sleep(float(sys.argv[2]))
    """
)


_TRY_LOCK = textwrap.dedent(
    """
    import sys, time
    from vibe.cardano.node import db_lock
    from vibe.cardano.storage.fs.api import MountPoint
    started = time.monotonic()
    try:
        with db_lock.with_lock_db(MountPoint(sys.argv[1])):
            print("taken", flush=True)
            sys.exit(0)
    except db_lock.DbLocked:
        print("DbLocked", time.monotonic() - started, flush=True)
        sys.exit(3)
    """
)


def _hold_lock_elsewhere(path: Path, seconds: float) -> subprocess.Popen[str]:
    proc = subprocess.Popen(
        [sys.executable, "-c", _HOLD_LOCK, str(path), str(seconds)],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    assert proc.stdout.readline().strip() == "locked"
    return proc


class TestDbLock:
    def test_creates_and_releases_the_lock(self, tmp_path: Path) -> None:
        mp = MountPoint(str(tmp_path))
        with db_lock.with_lock_db(mp):
            assert (tmp_path / "lock").exists()
            fd = os.open(tmp_path / "lock", os.O_WRONLY)
            try:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
        fd = os.open(tmp_path / "lock", os.O_WRONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # released on exit
        finally:
            os.close(fd)

    def test_released_on_exception(self, tmp_path: Path) -> None:
        mp = MountPoint(str(tmp_path))
        with pytest.raises(RuntimeError), db_lock.with_lock_db(mp):
            raise RuntimeError
        with db_lock.with_lock_db_(mp, db_lock.DB_LOCK_FS_PATH, 0.5):
            pass

    def test_another_process_holding_flock_gives_db_locked_after_timeout(
        self, tmp_path: Path
    ) -> None:
        """The other side takes a plain ``flock(LOCK_EX)``, which is what filelock's
        ``Flock.hsc`` does for Haskell's ``ioFileLock``.
        """
        proc = _hold_lock_elsewhere(tmp_path / "lock", 30)
        try:
            started = time.monotonic()
            with (
                pytest.raises(db_lock.DbLocked) as ei,
                db_lock.with_lock_db(MountPoint(str(tmp_path))),
            ):
                pytest.fail("lock taken while another process holds it")
            elapsed = time.monotonic() - started
        finally:
            proc.kill()
            proc.wait()
        assert 2.0 <= elapsed < 3.0, elapsed
        assert ei.value.path == str(tmp_path / "lock")
        assert str(ei.value) == (
            f'The db is used by another process. File "{tmp_path / "lock"}" is locked'
        )

    def test_waits_for_a_lock_released_within_the_timeout(self, tmp_path: Path) -> None:
        proc = _hold_lock_elsewhere(tmp_path / "lock", 0.5)
        try:
            with db_lock.with_lock_db(MountPoint(str(tmp_path))):
                pass
        finally:
            proc.wait()

    def test_lock_thread_is_labelled_and_left_running_on_timeout(self, tmp_path: Path) -> None:
        proc = _hold_lock_elsewhere(tmp_path / "lock", 30)
        try:
            with pytest.raises(db_lock.DbLocked):
                with db_lock.with_lock_db_(
                    MountPoint(str(tmp_path)), db_lock.DB_LOCK_FS_PATH, 0.2
                ):
                    pass
            assert any(t.name == "ChainDB lock" for t in threading.enumerate())
        finally:
            proc.kill()
            proc.wait()


@pytest.mark.oracle
@pytest.mark.skipif(HASKELL_NODE_SKIP is not None, reason=HASKELL_NODE_SKIP or "")
def test_lock_excludes_a_haskell_node_both_ways(tmp_path: Path) -> None:
    """The vibe flock on ``<db>/lock`` and cardano-node 11.2.4's ``ioFileLock`` exclude each other."""
    db = tmp_path / "db"
    mp = MountPoint(str(db))
    node = HaskellNodeOnDb(db, PREVIEW_CONFIG)
    try:
        # vibe holds the lock: the Haskell node passes the marker check, then
        # gives up after its 2 s timeout with DbLocked (DbLock.hs:84-98).
        assert _check_real(mp) is None
        with db_lock.with_lock_db(mp):
            node.start()
            assert node.wait_exit(timeout=120) == 1, node.logs()
        assert 'The db is used by another process. File "/db/lock" is locked' in node.logs()
        node.remove()

        # The Haskell node holds the lock: vibe gets DbLocked after 2 s. The
        # refused attempt runs in its own process, which exits on DbLocked as
        # the node does (withLockDB_ leaves its lock thread blocked on the
        # flock, DbLock.hs:51-91; in this test process that orphaned thread
        # would take the lock when cardano-node exits and hold it).
        node.start()
        node.wait_ready()
        refused = subprocess.run(
            [sys.executable, "-c", _TRY_LOCK, str(db)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert refused.returncode == 3, refused.stdout + refused.stderr
        assert 2.0 <= float(refused.stdout.split()[-1]) < 3.0, refused.stdout
        assert node.stop() == 0, node.logs()
        with db_lock.with_lock_db(mp):  # released by the node's exit
            pass
    finally:
        node.close()


# ---------------------------------------------------------------------------
# Exit reasons and recovery
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (KeyboardInterrupt(), ExitReason.KILLED),
        (SystemExit(0), ExitReason.OTHER),
        (AsyncCancelled(), ExitReason.OTHER),
        (RuntimeError("bug"), ExitReason.OTHER),
        (OSError(5, "EIO"), ExitReason.OTHER),
        (db_marker.NoDbMarkerAndNotEmpty("/db/protocolMagicId"), ExitReason.WRONG_DATABASE),
        (ChainDbFailure("x"), ExitReason.DATABASE_CORRUPTION),
        (ChainDbMissingBlock(None), ExitReason.DATABASE_CORRUPTION),  # type: ignore[arg-type]
        (LgrDbFailure(_fs_error(FsErrorType.FS_DEVICE_FULL)), ExitReason.DISK_FULL),
        (LgrDbFailure(_fs_error(FsErrorType.FS_REACHED_EOF)), ExitReason.DATABASE_CORRUPTION),
        (_fs_error(FsErrorType.FS_INSUFFICIENT_PERMISSIONS), ExitReason.INSUFFICIENT_PERMISSIONS),
        (_fs_error(FsErrorType.FS_OTHER), ExitReason.DATABASE_CORRUPTION),
        (imm.InvalidFileError("00001.chunk", "crc"), ExitReason.DATABASE_CORRUPTION),
        (imm.FileSystemError(_fs_error(FsErrorType.FS_DEVICE_FULL)), ExitReason.DISK_FULL),
        (imm.ClosedDBError(), ExitReason.OTHER),
        (vol.FileSystemError(_fs_error(FsErrorType.FS_OTHER)), ExitReason.DATABASE_CORRUPTION),
        (vol.ClosedDBError(None), ExitReason.OTHER),
        (ExceptionInLinkedThread("t", ChainDbFailure("x")), ExitReason.DATABASE_CORRUPTION),
        (ExceptionInLinkedThread("t", RuntimeError("x")), ExitReason.OTHER),
        # VNODE-711: the M7.0.14 ENOTCONN write (FsInvalidArgument) and a full
        # disk, raised in the block-adding runner's linked task.
        (
            ExceptionInLinkedThread(
                "ChainDB.addBlockRunner", _fs_error(FsErrorType.FS_INVALID_ARGUMENT)
            ),
            ExitReason.DATABASE_CORRUPTION,
        ),
        (
            ExceptionInLinkedThread(
                "ChainDB.addBlockRunner", _fs_error(FsErrorType.FS_DEVICE_FULL)
            ),
            ExitReason.DISK_FULL,
        ),
    ],
)
def test_to_exit_reason(error: BaseException, reason: ExitReason) -> None:
    """``toExitReason`` (Exit.hs:96-144)."""
    assert to_exit_reason(error) is reason
    assert recovery.exception_requires_recovery(error) is (
        reason is ExitReason.DATABASE_CORRUPTION
    )


class TestCleanShutdownMarker:
    def test_create_is_idempotent_and_remove_requires_it(self) -> None:
        fs = SimHasFS()
        assert not recovery.has_clean_shutdown_marker(fs)
        recovery.create_clean_shutdown_marker(fs)
        recovery.create_clean_shutdown_marker(fs)
        assert recovery.has_clean_shutdown_marker(fs)
        assert bytes(fs.files[("clean",)]) == b""
        recovery.remove_clean_shutdown_marker(fs)
        with pytest.raises(FsError) as ei:
            recovery.remove_clean_shutdown_marker(fs)
        assert ei.value.fs_error_type is FsErrorType.FS_RESOURCE_DOES_NOT_EXIST


def _run(fs: SimHasFS, *, init_error: BaseException | None, run_error: BaseException | None):
    seen: dict[str, object] = {}

    def body(was_clean, continue_with_clean_chain_db):
        seen["was_clean"] = was_clean.value
        if init_error is not None:
            raise init_error

        def action():
            seen["marker_while_running"] = recovery.has_clean_shutdown_marker(fs)
            if run_error is not None:
                raise run_error
            return "returned"

        return continue_with_clean_chain_db(object(), action)

    traced: list[bool] = []
    try:
        result: object = recovery.run_with_checked_db(
            fs, body, trace_last_shutdown_unclean=lambda: traced.append(True)
        )
    except BaseException as e:  # noqa: BLE001 -- the test inspects whatever ended it
        result = e
    return seen, result, bool(traced), recovery.has_clean_shutdown_marker(fs)


class TestRunWithCheckedDb:
    """``runWithCheckedDB`` (Recovery.hs:93-143), case by case."""

    @staticmethod
    def _fs(clean: bool) -> SimHasFS:
        fs = SimHasFS()
        if clean:
            recovery.create_clean_shutdown_marker(fs)
        return fs

    @pytest.mark.parametrize("clean", [True, False])
    def test_clean_exception_writes_marker(self, clean: bool) -> None:
        seen, result, traced, marker = _run(
            self._fs(clean), init_error=None, run_error=SystemExit(0)
        )
        assert seen == {"was_clean": clean, "marker_while_running": False}
        assert isinstance(result, SystemExit)
        assert traced is not clean
        assert marker

    @pytest.mark.parametrize("clean", [True, False])
    def test_corruption_leaves_no_marker(self, clean: bool) -> None:
        _, result, _, marker = _run(
            self._fs(clean), init_error=None, run_error=ChainDbFailure("x")
        )
        assert not marker
        if clean:
            # The outer handler removes a marker that is already gone (Haskell too).
            assert isinstance(result, FsError)
            assert isinstance(result.__context__, ChainDbFailure)
        else:
            assert isinstance(result, ChainDbFailure)

    def test_normal_return_writes_nothing(self) -> None:
        _, result, _, marker = _run(self._fs(True), init_error=None, run_error=None)
        assert result == "returned"
        assert not marker

    def test_clean_interruption_during_init_keeps_the_marker(self) -> None:
        _, result, _, marker = _run(self._fs(True), init_error=KeyboardInterrupt(), run_error=None)
        assert isinstance(result, KeyboardInterrupt)
        assert marker

    def test_corruption_during_init_removes_the_marker(self) -> None:
        _, result, _, marker = _run(
            self._fs(True), init_error=imm.InvalidFileError("p", "r"), run_error=None
        )
        assert isinstance(result, imm.InvalidFileError)
        assert not marker

    def test_linked_thread_failures_are_classified_by_their_cause(self) -> None:
        _, _, _, marker = _run(
            self._fs(False),
            init_error=None,
            run_error=ExceptionInLinkedThread("t", RuntimeError("bug")),
        )
        assert marker
        _, _, _, marker = _run(
            self._fs(False),
            init_error=None,
            run_error=ExceptionInLinkedThread("t", ChainDbFailure("x")),
        )
        assert not marker
