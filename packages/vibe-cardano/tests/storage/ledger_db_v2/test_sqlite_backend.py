"""The sqlite UTxO backend on PR #200's ``StateStore``: what the generic kit cannot see.

The conformance kit runs over this backend in ``test_table_backend_kit.py``.
This module adds what needs the real store and real processes:

* the kit catches deliberately broken sqlite backends (so its sqlite harness
  is not vacuous): a registry that captures nothing, conditional capture, a
  commit split into two transactions, reads outside a read transaction, and
  a ``try_commit`` that ignores a busy store;
* one commit, one label with #200's own typed map tables: a crash after every
  write of a commit that writes an ``instant_stake`` map version (through
  ``StateStore.flush``) and the UTxO overlay leaves both, and the label, at
  the old version or both at the new one;
* durability across ``SIGKILL``: a child process commits versions and is
  killed at random points, including inside a commit's transaction; the
  reopened store's label is a committed version and the ``utxo`` table is
  exactly that version, over several seeds and restarts;
* reads never take the store lock: they answer while the lock is held (4.4c's
  SNAP) and while a commit sleeps inside its transaction;
* the write rule: ``UPDATE`` for keys on disk, ``INSERT`` for fresh ones,
  ``DELETE`` by key, never ``INSERT OR REPLACE``; the table's shape;
* the base check with #200's real maps: of two commits of map forks on one
  base the loser raises the seam's ``BaseSupersededError`` and writes nothing;
* the store file is the backend's own: a labelled store with no UTxO rows is
  refused, and after #200's fresh load replaces the file every read and
  commit fails closed instead of serving the replaced file;
* ``try_commit`` skips while its own thread holds the store lock.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs:124-379),
the on-disk V2 backend it stands for.
"""

from __future__ import annotations

import os
import random
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import KeyHashObj
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.state_store import FILE_NAME, StateStore
from vibe.cardano.ledger.state_store.rows import INSTANT_STAKE, cred_key
from vibe.cardano.ledger.state_store.store import _StoreLock
from vibe.cardano.storage.ledger_db.api import StateRef
from vibe.cardano.storage.ledger_db.v2.backend import ABSENT, BaseSupersededError, GenLabel
from vibe.cardano.storage.ledger_db.v2.reference_store import ReferencePinRegistry, SimulatedCrash
from vibe.cardano.storage.ledger_db.v2.sqlite_backend import (
    UTXO,
    SqliteStateParts,
    SqliteTableBackend,
    StoreMismatchError,
)
from vibe.cardano.testing.sqlite_backend_harness import (
    CrashingConnection,
    SqliteHarness,
    _CrashPoints,
    durability_label,
    durability_versions,
)
from vibe.cardano.testing.table_backend_kit import (
    LEDGER_TABLES,
    check_no_read_txn_outlives_call,
    check_one_label_atomicity,
    check_pin_during_commit,
    check_pinned_reads_unaffected,
    check_skipped_folds_then_crash,
)

# --- broken sqlite backends: the kit must fail them ----------------------------------


class _NoCaptureRegistry(ReferencePinRegistry):
    def capture(self, new_gen, table, rows) -> None:
        pass


class _ConditionalCaptureRegistry(ReferencePinRegistry):
    def capture(self, new_gen, table, rows) -> None:
        with self._lock:
            needed = any(g < new_gen for g in self._pins)
        if needed:
            super().capture(new_gen, table, rows)


class _TwoTransactionBackend(SqliteTableBackend):
    """Writes the UTxO overlay and the label in one flush, the state's rows in a second one."""

    def _write_table(self, db, table, changes, rows, capture_gen):
        if table != "utxo" and not self._second:
            self._deferred.append((table, changes, rows, capture_gen))
            return
        super()._write_table(db, table, changes, rows, capture_gen)

    def _flush(self, parts, write, label):
        self._deferred: list[Any] = []
        self._second = False
        super()._flush(parts, write, label)
        deferred, self._second = self._deferred, True

        def second(db):
            for table, changes, rows, g in deferred:
                SqliteTableBackend._write_table(self, db, table, changes, rows, g)

        self._store.flush(label=label.encode(), in_txn=second)
        self._second = False


class _NoReadTxnBackend(SqliteTableBackend):
    """Reads in autocommit mode: the label and the rows come from different snapshots."""

    @contextmanager
    def _read_txn(self):
        db = self._checkout()
        try:
            yield db
        finally:
            self._checkin(db)


class _NoTryLockBackend(SqliteTableBackend):
    """A ``try_commit`` that does not look at the store lock."""

    def try_commit(self, base, anchor, overlay_sorted, label):
        st = self._store
        # A fresh, unheld store lock: the commit never sees the real one busy.
        real, st._lock = st._lock, _StoreLock()
        try:
            return self._commit(base, anchor, overlay_sorted, label, blocking=True)
        finally:
            st._lock = real


@pytest.fixture
def harness(tmp_path):
    made: list[SqliteHarness] = []

    def build(**kw):
        h = SqliteHarness(tmp_path / f"h{len(made)}", **kw)
        made.append(h)
        return h

    yield build
    for h in made:
        h.close()


def test_kit_catches_a_sqlite_backend_that_captures_nothing(harness):
    with pytest.raises(AssertionError, match="changed"):
        check_pinned_reads_unaffected(harness(make_registry=_NoCaptureRegistry))


def test_kit_catches_conditional_capture_on_sqlite(harness):
    """A pin admitted mid-commit (real ``BEGIN IMMEDIATE`` … ``COMMIT``) loses its pre-images."""
    with pytest.raises(AssertionError, match="changed"):
        check_pin_during_commit(harness(make_registry=_ConditionalCaptureRegistry))


def test_kit_catches_a_two_transaction_sqlite_commit(harness):
    with pytest.raises(AssertionError, match="mixed store"):
        check_one_label_atomicity(harness(backend_cls=_TwoTransactionBackend))


def test_kit_catches_reads_outside_a_read_transaction(harness):
    with pytest.raises(AssertionError, match="label first"):
        check_no_read_txn_outlives_call(harness(backend_cls=_NoReadTxnBackend))


def test_kit_catches_a_sqlite_try_commit_that_ignores_a_busy_store(harness):
    with pytest.raises(AssertionError, match="while the store was busy"):
        check_skipped_folds_then_crash(harness(backend_cls=_NoTryLockBackend))


def test_crash_points_cover_every_write_of_a_commit(harness):
    """The crash injection counts each row write, the meta writes, the label and ``COMMIT``."""
    h = harness()
    points = check_one_label_atomicity(h, LEDGER_TABLES)
    assert points >= 10
    assert h._points.writes > points


# --- one commit, one label with #200's typed map tables -------------------------------


def _cred(i: int) -> Any:
    return KeyHashObj(KeyHash(bytes([i]) * 28))


def _durable_instant_stake(path: Path) -> dict[bytes, int]:
    db = sqlite3.connect(path)
    try:
        return {bytes(k): c for k, c in db.execute("SELECT key, coin FROM instant_stake")}
    finally:
        db.close()


def _durable_utxo(path: Path) -> tuple[GenLabel | None, dict[bytes, bytes], int | None]:
    db = sqlite3.connect(path)
    try:
        meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
        rows = {bytes(k): bytes(v) for k, v in db.execute("SELECT txin, txout FROM utxo")}
    finally:
        db.close()
    raw = meta.get("label")
    n = meta.get("rows:utxo")
    return (None if raw is None else GenLabel.decode(bytes(raw))), rows, n


def _txin(i: int) -> bytes:
    return i.to_bytes(32, "big") + b"\x00\x01"


def test_one_commit_writes_200s_maps_the_utxo_and_the_label_together(tmp_path):
    """A crash after any write of a commit leaves #200's map rows, the UTxO and the label at one version."""
    utxo0 = {_txin(i): b"out%d" % i for i in range(6)}
    utxo1 = {**{k: v for k, v in utxo0.items() if k != _txin(0)}, _txin(9): b"new"}
    utxo1[_txin(1)] = b"overwritten"  # the kit's map semantics (the UTxO itself never overwrites)
    stake0 = {cred_key(_cred(1)): 1, cred_key(_cred(2)): 2}
    stake1 = {cred_key(_cred(1)): 10, cred_key(_cred(3)): 3}
    l0, l1 = GenLabel(0, b"\x00" * 32, 0), GenLabel(5, b"\x05" * 32, 1)
    overlay = [
        ("utxo", _txin(0), None),
        ("utxo", _txin(1), b"overwritten"),
        ("utxo", _txin(9), b"new"),
    ]
    completed = None
    for point in range(200):
        d = tmp_path / f"p{point}"
        store = StateStore.open(d)
        pts = _CrashPoints()
        store._db = CrashingConnection(store._db, pts)  # type: ignore[assignment]
        be = SqliteTableBackend(store, lambda st: SqliteStateParts(maps=[st]))
        m0 = store.empty_map(INSTANT_STAKE)
        m0[_cred(1)] = CompactCoin(1)
        m0[_cred(2)] = CompactCoin(2)
        base = be.create_and_populate_from_genesis(
            m0, sorted(("utxo", k, v) for k, v in utxo0.items()), l0
        )
        m1 = m0.copy()
        m1[_cred(1)] = CompactCoin(10)
        del m1[_cred(2)]
        m1[_cred(3)] = CompactCoin(3)
        pts.arm(point)
        try:
            be.commit(base, StateRef(m1, None), overlay, l1)
        except SimulatedCrash:
            be.close()
            store.close()
            label, rows, n = _durable_utxo(d / FILE_NAME)
            assert (label, rows, n) == (l0, utxo0, len(utxo0)), f"crash after {point} writes"
            assert _durable_instant_stake(d / FILE_NAME) == stake0, f"crash after {point} writes"
            continue
        be.close()
        store.close()
        label, rows, n = _durable_utxo(d / FILE_NAME)
        assert (label, rows, n) == (l1, utxo1, len(utxo1))
        assert _durable_instant_stake(d / FILE_NAME) == stake1
        completed = point
        break
    assert (
        completed is not None and completed >= 8
    )  # 3 map writes, 3 UTxO rows, meta, label, COMMIT


def test_in_txn_failure_rolls_back_200s_flush(tmp_path):
    """The hook runs inside ``flush``'s transaction: its failure undoes the maps and the label too."""
    store = StateStore.open(tmp_path)
    m = store.empty_map(INSTANT_STAKE)
    m[_cred(1)] = CompactCoin(1)
    store.flush([m], label=b"v0")

    def boom(db):
        db.execute("INSERT INTO meta VALUES ('probe', 1)")
        raise RuntimeError("in_txn failed")

    m2 = m.copy()
    m2[_cred(1)] = CompactCoin(99)
    with pytest.raises(RuntimeError, match="in_txn failed"):
        store.flush([m2], label=b"v1", in_txn=boom)
    assert store.label == b"v0"
    assert store._meta("probe") is None
    assert _durable_instant_stake(store.path) == {cred_key(_cred(1)): 1}
    store.close()


# --- durability across SIGKILL ---------------------------------------------------------


_K = 10


def _spawn(d: Path, seed: int, sleepy: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "vibe.cardano.testing.sqlite_backend_harness",
            str(d),
            str(seed),
            str(_K),
            sleepy,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _run_until(proc: subprocess.Popen[str], want: str, delay: float) -> list[str]:
    """Read the child's lines until ``want``, wait ``delay``, then ``SIGKILL`` it; return its lines."""
    lines: list[str] = []
    seen = threading.Event()

    def reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.append(line.strip())
            if line.strip() == want:
                seen.set()
        seen.set()  # the child ended

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    assert seen.wait(60), f"the child never printed {want!r}: {lines}"
    if delay:
        time.sleep(delay)
    if proc.poll() is None:
        os.kill(proc.pid, signal.SIGKILL)
    proc.wait(30)
    t.join(10)
    return lines


def _last(lines: list[str], word: str) -> int:
    got = [int(x.split()[1]) for x in lines if x.startswith(word + " ")]
    return max(got) if got else -1


@pytest.mark.parametrize("seed", range(6))
def test_sigkill_at_random_points_recovers_a_committed_version(tmp_path, seed):
    """Kill a committing process at random points (mid-commit included), reopen, check, continue."""
    rng = random.Random(seed)
    versions = durability_versions(seed, _K)
    d = tmp_path / "ledger"
    kills = []
    for round_ in range(3):
        start = _durable_utxo(d / FILE_NAME)[0] if (d / FILE_NAME).exists() else None
        first = 1 if start is None else start.gen_no + 1
        if first > _K:
            break
        target = rng.randrange(first, _K + 1)
        mode = ("in-txn", "begin", "done")[(seed + round_) % 3]
        sleepy = str(target) if mode == "in-txn" else ""
        delay = 0.0 if mode == "in-txn" else rng.uniform(0.0, 0.012)
        lines = _run_until(_spawn(d, seed, sleepy), f"{mode} {target}", delay)
        done = max(_last(lines, "done"), _last(lines, "open"))  # the newest version known durable
        label, rows, n = _durable_utxo(d / FILE_NAME)
        assert label is not None
        g = label.gen_no
        kills.append((mode, target, done, g))
        if mode == "in-txn":
            assert g == target - 1, f"a kill inside commit {target}'s transaction left {g}"
        assert done <= g <= min(done + 1, _K), f"{mode} {target}: done {done}, label {g}"
        assert label == durability_label(g)
        assert rows == versions[g], f"the utxo table is not version {g} after the kill"
        assert n == len(versions[g])
    # a last clean run finishes the history from wherever the kills left it
    proc = _spawn(d, seed, "")
    out, err = proc.communicate(timeout=120)
    assert proc.returncode == 0, err
    label, rows, n = _durable_utxo(d / FILE_NAME)
    assert label == durability_label(_K) and rows == versions[_K] and n == len(versions[_K])
    assert kills


# --- reads never take the store lock ---------------------------------------------------


def _small(tmp_path):
    store = StateStore.open(tmp_path)
    be = SqliteTableBackend(store, batch_rows=2)
    rows = [("utxo", _txin(i), b"v%d" % i) for i in range(5)]
    base = be.create_and_populate_from_genesis(None, rows, GenLabel(0, b"", 0))
    return store, be, base


def test_reads_and_pins_never_wait_for_the_store_lock(tmp_path):
    """With the store lock held on another thread (SNAP), pins and every read answer at once."""
    store, be, base = _small(tmp_path)
    got: dict[str, Any] = {}
    entered, leave, done = threading.Event(), threading.Event(), threading.Event()

    def snap() -> None:
        with be.busy():
            entered.set()
            leave.wait(10)

    def reader() -> None:
        p = be.pin(base)
        got["get"] = p.get_many("utxo", [_txin(1), _txin(9)])
        got["range"] = p.range_after("utxo", _txin(1), 2)
        got["all"] = [kv for b in p.iter_all("utxo") for kv in b]
        got["skip"] = be.try_commit(base, StateRef(None, None), [], GenLabel(1, b"", 1))
        p.close()
        done.set()

    t = threading.Thread(target=snap)
    t.start()
    entered.wait()
    r = threading.Thread(target=reader)
    r.start()
    finished = done.wait(5.0)
    leave.set()
    t.join()
    r.join()
    assert finished, "a read or a pin waited for the store lock"
    assert got["get"] == {_txin(1): b"v1"}
    assert got["range"] == [(_txin(2), b"v2"), (_txin(3), b"v3")]
    assert len(got["all"]) == 5 and got["skip"] is None
    be.close()
    store.close()


def test_reads_answer_while_a_commit_sleeps_inside_its_transaction(tmp_path):
    """A commit holding ``BEGIN IMMEDIATE`` blocks no reader: WAL readers see the last commit."""
    store, be, base = _small(tmp_path)
    inside, release = threading.Event(), threading.Event()

    def hold() -> None:
        inside.set()
        release.wait(10)

    be.hooks["before_commit"] = hold
    pin = be.pin(base)
    t = threading.Thread(
        target=lambda: be.commit(
            base, StateRef(None, None), [("utxo", _txin(1), None)], GenLabel(1, b"", 1)
        )
    )
    t.start()
    inside.wait()
    t0 = time.perf_counter()
    assert pin.get_many("utxo", [_txin(1)]) == {_txin(1): b"v1"}
    assert base.get_many("utxo", [_txin(1)]) == {_txin(1): b"v1"}  # still the newest label
    elapsed = time.perf_counter() - t0
    release.set()
    t.join()
    be.hooks.clear()
    assert elapsed < 1.0
    assert pin.get_many("utxo", [_txin(1)]) == {_txin(1): b"v1"}  # pinned: the pre-image
    pin.close()
    with pytest.raises(BaseSupersededError):
        base.get_many("utxo", [_txin(1)])  # superseded and no longer pinned
    be.close()
    store.close()


# --- the table and the write rule -------------------------------------------------------


def test_utxo_table_shape_and_write_statements(tmp_path):
    """``utxo(txin BLOB PRIMARY KEY, txout BLOB) WITHOUT ROWID``; UPDATE / INSERT / DELETE, never OR REPLACE."""
    store, be, base = _small(tmp_path)
    ddl = store._db.execute("SELECT sql FROM sqlite_master WHERE name = 'utxo'").fetchone()[0]
    assert "txin BLOB PRIMARY KEY" in ddl and "txout BLOB" in ddl and "WITHOUT ROWID" in ddl
    assert UTXO.sql == "utxo"
    sqls: list[str] = []
    store._db.set_trace_callback(sqls.append)
    overlay = [
        ("utxo", _txin(0), None),  # spent
        ("utxo", _txin(2), b"changed"),  # on disk: UPDATE
        ("utxo", _txin(7), b"fresh"),  # fresh: INSERT
        ("utxo", _txin(8), None),  # a delete of a key not on disk: no statement
    ]
    new = be.commit(base, StateRef(None, None), overlay, GenLabel(1, b"", 1))
    store._db.set_trace_callback(None)
    utxo_writes = [s for s in sqls if "utxo" in s and not s.lstrip().upper().startswith("SELECT")]
    assert not any("OR REPLACE" in s.upper() for s in utxo_writes)
    assert sum(s.startswith("DELETE FROM utxo") for s in utxo_writes) == 1
    assert sum(s.startswith("UPDATE utxo") for s in utxo_writes) == 1
    assert sum(s.startswith("INSERT INTO utxo") for s in utxo_writes) == 1
    # the base check reads the label under the store lock, then flush's one transaction
    assert sqls[0] == "SELECT value FROM meta WHERE key = 'label'"
    assert sqls[1] == "BEGIN IMMEDIATE" and sqls[-1] == "COMMIT"
    assert new.rows == {"utxo": 5}
    assert be.committed().rows == {"utxo": 5}  # type: ignore[union-attr]
    # the pre-images of that commit, unconditionally captured
    assert be.registry.pre_images(0, 1, "utxo", [_txin(0), _txin(2), _txin(7), _txin(8)]) == {
        _txin(0): b"v0",
        _txin(2): b"v2",
        _txin(7): ABSENT,
        _txin(8): ABSENT,
    }
    be.close()
    store.close()


def test_committed_reads_the_label_on_open_and_genesis_needs_an_empty_store(tmp_path):
    store, be, base = _small(tmp_path)
    be.commit(base, StateRef(None, None), [("utxo", _txin(1), None)], GenLabel(3, b"\x03", 1))
    be.close()
    store.close()
    store = StateStore.open(tmp_path)
    be = SqliteTableBackend(store)
    got = be.committed()
    assert got is not None and got.gen_label == GenLabel(3, b"\x03", 1) and got.rows == {"utxo": 4}
    assert got.get_many("utxo", [_txin(1), _txin(2)]) == {_txin(2): b"v2"}
    with pytest.raises(ValueError, match="non-empty"):
        be.create_and_populate_from_genesis(None, [], GenLabel(0, b"", 0))
    assert be.committed().gen_label.gen_no == 1  # type: ignore[union-attr]
    be.close()
    store.close()
    empty = StateStore.open(tmp_path / "empty")
    be = SqliteTableBackend(empty)
    assert be.committed() is None
    be.close()
    empty.close()


# --- the base check with #200's maps ------------------------------------------------------


def test_two_map_forks_on_one_base_the_loser_raises_base_superseded(tmp_path):
    """Both commits carry #200 map versions forked from one base: the loser gets the seam's error."""
    store = StateStore.open(tmp_path)
    be = SqliteTableBackend(store, lambda st: SqliteStateParts(maps=[st]))
    m0 = store.empty_map(INSTANT_STAKE)
    m0[_cred(1)] = CompactCoin(1)
    base = be.create_and_populate_from_genesis(
        m0, [("utxo", _txin(0), b"v0")], GenLabel(0, b"\x00" * 32, 0)
    )
    m1, m2 = m0.copy(), m0.copy()
    m1[_cred(1)] = CompactCoin(10)
    m2[_cred(1)] = CompactCoin(20)
    l1 = GenLabel(1, b"\x01" * 32, 1)
    be.commit(base, StateRef(m1, None), [("utxo", _txin(1), b"a")], l1)
    with pytest.raises(BaseSupersededError):
        be.commit(
            base, StateRef(m2, None), [("utxo", _txin(2), b"b")], GenLabel(1, b"\x02" * 32, 1)
        )
    be.close()
    store.close()
    label, rows, n = _durable_utxo(tmp_path / FILE_NAME)
    assert (label, rows, n) == (l1, {_txin(0): b"v0", _txin(1): b"a"}, 2)
    assert _durable_instant_stake(tmp_path / FILE_NAME) == {cred_key(_cred(1)): 10}


# --- the store file is the backend's own -------------------------------------------------


def test_a_labelled_store_without_utxo_rows_is_refused(tmp_path):
    """#200's flush with a label (no UTxO) is never adopted as an empty UTxO, on open or later."""
    store = StateStore.open(tmp_path / "a")
    store.flush([], label=GenLabel(100, b"\x07" * 32, 5).encode())
    with pytest.raises(StoreMismatchError, match="utxo_schema missing"):
        SqliteTableBackend(store)
    assert (
        store._db.execute("SELECT name FROM sqlite_master WHERE name = 'utxo'").fetchone() is None
    )
    store.close()
    # opened on an empty store, then labelled by #200 alone before any genesis
    store = StateStore.open(tmp_path / "b")
    be = SqliteTableBackend(store)
    store.flush([], label=GenLabel(100, b"\x07" * 32, 5).encode())
    with pytest.raises(StoreMismatchError, match="rows"):
        be.committed()
    be.close()
    with pytest.raises(StoreMismatchError):
        SqliteTableBackend(store)
    store.close()


def test_a_fresh_load_that_replaces_the_file_fails_the_backend_closed(tmp_path):
    """After #200's fresh load swaps a new file in, reads and commits raise; none serves the old file."""
    store, be, base = _small(tmp_path)
    pin = be.pin(base)
    assert base.get_many("utxo", [_txin(1)]) == {_txin(1): b"v1"}  # a pooled reader is open
    store.loading(
        lambda: store.load_map(INSTANT_STAKE, [(cred_key(_cred(2)), CompactCoin(7))]),
        fresh=True,
    )
    store.flush([], label=b"after-load")
    for read in (
        lambda: base.get_many("utxo", [_txin(1)]),
        lambda: pin.range_after("utxo", None, 2),
        lambda: list(pin.iter_all("utxo")),
        be.committed,
    ):
        with pytest.raises(StoreMismatchError, match="replaced"):
            read()
    with pytest.raises(StoreMismatchError, match="replaced"):
        be.commit(base, StateRef(None, None), [("utxo", _txin(9), b"x")], GenLabel(1, b"", 1))
    assert be._all_readers == [] and be._idle == []  # the replaced file's readers are closed
    assert store.label == b"after-load"
    pin.close()
    be.close()
    store.close()
    db = sqlite3.connect(tmp_path / FILE_NAME)
    try:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute("SELECT name FROM sqlite_master WHERE name = 'utxo'").fetchone() is None
    finally:
        db.close()


# --- try_commit and the reader pool --------------------------------------------------------


def test_try_commit_skips_while_its_own_thread_holds_the_store_lock(tmp_path):
    """The store lock is an RLock: a SNAP on the compactor's thread still makes the fold skip."""
    store, be, base = _small(tmp_path)
    with be.busy():
        assert be.try_commit(base, StateRef(None, None), [], GenLabel(1, b"", 1)) is None
    assert be.committed().gen_label == base.gen_label  # type: ignore[union-attr]
    new = be.try_commit(base, StateRef(None, None), [], GenLabel(1, b"", 1))
    assert new is not None and be.committed().gen_label == new.gen_label  # type: ignore[union-attr]
    be.close()
    store.close()


class _InterruptedOnceLock(_StoreLock):
    """A store lock whose first ``release_to`` is interrupted, as a ``KeyboardInterrupt`` would."""

    __slots__ = ("calls",)

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def release_to(self, keep: int) -> None:
        self.calls += 1
        if self.calls == 1:
            raise KeyboardInterrupt
        super().release_to(keep)


def test_try_commit_undoes_its_hold_when_an_interrupt_lands_in_the_release(tmp_path):
    """The redo pattern: an interrupt inside ``release_to`` runs it again, then is raised."""
    store, be, base = _small(tmp_path)
    real, store._lock = store._lock, _InterruptedOnceLock()
    lock = store._lock
    try:
        with pytest.raises(KeyboardInterrupt):
            be.try_commit(base, StateRef(None, None), [], GenLabel(1, b"", 1))
        assert lock.calls == 2
        assert lock.held() == 0 and not lock.locked()  # nothing left held, on any thread
    finally:
        store._lock = real
    be.close()
    store.close()


def test_a_reader_connect_does_not_hold_the_pool_lock(tmp_path, monkeypatch):
    """A new reader connects outside the pool lock: a slow connect stalls no other checkout or checkin."""
    import vibe.cardano.storage.ledger_db.v2.sqlite_backend as sb

    store, be, base = _small(tmp_path)
    be.close()
    be = SqliteTableBackend(store, readers=2)
    held = be._checkout()  # reader 1
    entered, release = threading.Event(), threading.Event()
    real = sb._connect

    def slow(path, kib):
        entered.set()
        release.wait(10)
        return real(path, kib)

    monkeypatch.setattr(sb, "_connect", slow)
    t = threading.Thread(target=lambda: be._checkin(be._checkout()))  # connects reader 2
    t.start()
    assert entered.wait(5)
    t0 = time.perf_counter()
    be._checkin(held)  # needs the pool lock while reader 2 is connecting
    again = be._checkout()  # the idle reader 1, without waiting for the connect
    elapsed = time.perf_counter() - t0
    release.set()
    t.join(10)
    be._checkin(again)
    assert elapsed < 1.0
    assert len(be._all_readers) == 2 and be._opening == 0
    be.close()
    store.close()
