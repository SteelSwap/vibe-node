"""Conformance kit for the V2 store seam: checks every ``TableBackend`` must pass.

The seam (:mod:`vibe.cardano.storage.ledger_db.v2.backend`) states rules that
no type checker can see. This kit turns them into reusable checks, run
against any backend through a :class:`TableBackendHarness`:

* :func:`check_one_label_atomicity`: one commit is one transaction. A crash
  after any number of the commit's writes leaves, after a restart, either
  every part of the previous version with its label, or every part of the new
  one with its label (UTxO rows, account rows, groups, label), never a mix.
* :func:`check_one_commit_per_base`: two commits on one base, started
  together, cannot both succeed (the base check is inside the write
  transaction); the loser raises ``BaseSupersededError`` and writes nothing.
* :func:`check_pinned_reads_unaffected`: a pinned base answers ``get_many``,
  ``range_after``, ``iter_all`` and ``rows`` exactly as when it was committed,
  across later commits that insert, overwrite and delete; a superseded base
  nothing pins raises ``BaseSupersededError``; the pre-images go once every
  pin is closed.
* :func:`check_pinned_reads_concurrent`: the same while another thread
  commits (the writer pins the base it folds onto, as the compactor does).
* :func:`check_pin_during_commit`: a pin taken on the base from another
  thread while a commit runs (before its ``COMMIT``, and after it but before
  ``commit`` returns), with no other pin open or right after the last other
  pin closed, reads the base as committed: pre-images are collected whether
  or not a pin is open, and a commit's own are never dropped while it is in
  flight.
* :func:`check_no_read_txn_outlives_call`: every read call ends all its read
  transactions before it returns (``iter_all``: before each batch is yielded),
  and each of them reads the label first.

The harness for the in-memory reference store is :class:`ReferenceHarness`.
The sqlite backend (the follow-up to PR #200) supplies its own harness: crash
injection by failing the n-th statement on the writer connection, restart by
opening a new ``StateStore`` on the same file, the read-transaction log from
``set_trace_callback`` on the pooled readers, and the commit hooks around
its ``BEGIN IMMEDIATE`` and ``COMMIT``.

Limits of the model, which the sqlite harness must cover with the real
objects:

* **Account rows.** The kit reads the ``accounts`` table through
  :class:`~vibe.cardano.storage.ledger_db.v2.backend.TableBase`. The node
  reads its account maps through PR #200's ``SqliteStateMap`` and
  ``SqliteStateSet`` views, not through ``TableBase``, so for them the
  ``accounts`` checks are a model of the rule the views must follow (the
  seam's ``TableBackend`` docstring), not a test of the views. The test
  module carries a skipped check for the real views.
* **Groups.** A group is a name in the label's ``meta`` row here: the kit
  checks that the anchor's group list commits with the label, not M7.4.4c's
  retirement of unnamed groups or its ``REAP_ROWS`` reaping inside the same
  flush.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86)
has no store layer and no such kit; the pinned-read check is the property
Haskell's InMemory handle has by construction (a held handle's ``Data.Map``
never changes, ``InMemory.hs:90-103``).
"""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from vibe.cardano.storage.ledger_db.api import StateRef
from vibe.cardano.storage.ledger_db.v2.backend import (
    BaseSupersededError,
    GenLabel,
    PinnedBase,
    TableBackend,
    TableBase,
)
from vibe.cardano.storage.ledger_db.v2.reference_store import (
    META,
    ReferenceTableStore,
    SimulatedCrash,
    StateParts,
    TxnDB,
)

__all__ = [
    "ACCOUNTS",
    "UTXO",
    "Durable",
    "KitState",
    "ReferenceHarness",
    "TableBackendHarness",
    "check_no_read_txn_outlives_call",
    "check_one_commit_per_base",
    "check_one_label_atomicity",
    "check_pin_during_commit",
    "check_pinned_reads_concurrent",
    "check_pinned_reads_unaffected",
    "kit_state_parts",
    "run_kit",
]

UTXO = "utxo"
ACCOUNTS = "accounts"


@dataclass(frozen=True)
class KitState:
    """A stand-in anchor ledger state: its point, account-row changes and named groups."""

    slot: int
    header_hash: bytes
    accounts: tuple[tuple[bytes, bytes | None], ...] = ()
    groups: tuple[int, ...] = ()


def kit_state_parts(state: Any) -> StateParts:
    """The reference store's ``state_parts`` hook for :class:`KitState`."""
    if not isinstance(state, KitState):
        return StateParts()
    return StateParts(tuple((ACCOUNTS, k, v) for k, v in state.accounts), state.groups)


@dataclass(frozen=True)
class Durable:
    """What a restarted process finds: the label, the tables and the anchor's groups."""

    label: GenLabel | None
    tables: Mapping[str, Mapping[bytes, bytes]]
    groups: tuple[int, ...]


@dataclass
class _ReadLog:
    label_read_first: bool
    closed: bool


class TableBackendHarness(Protocol):
    """How the kit drives one backend implementation."""

    name: str

    def fresh(self) -> TableBackend:
        """A backend on a new, empty store."""
        ...

    def restart(self) -> TableBackend:
        """A new backend (a new process) on the durable state of the current store."""
        ...

    def arm_crash(self, after_writes: int | None) -> None:
        """Make the next write transaction crash after ``after_writes`` writes (``None`` disarms)."""
        ...

    @property
    def crash_type(self) -> type[BaseException]:
        """The exception an armed crash raises."""
        ...

    def durable(self) -> Durable:
        """The durable state of the current store, read without the backend."""
        ...

    def open_read_transactions(self) -> int:
        """Read transactions currently open on the current store."""
        ...

    def read_log_mark(self) -> int:
        """A position in the read-transaction log."""
        ...

    def read_log_since(self, mark: int) -> Sequence[_ReadLog]:
        """The read transactions begun since ``mark``."""
        ...

    def retained_preimages(self, backend: TableBackend) -> int | None:
        """Pre-image rows the backend holds, or ``None`` if it cannot tell."""
        ...

    def set_commit_hook(self, point: str, fn: Callable[[], None] | None) -> None:
        """Run ``fn`` on the committing thread at ``point`` of every later commit (``None`` clears).

        Points: ``before_begin`` (before ``BEGIN IMMEDIATE``),
        ``before_commit`` (after the commit's last write, before ``COMMIT``)
        and ``after_commit`` (after ``COMMIT``, before ``commit`` returns).
        """
        ...


@dataclass
class ReferenceHarness:
    """The harness for :class:`~vibe.cardano.storage.ledger_db.v2.reference_store.ReferenceTableStore`."""

    name: str = "reference"
    batch_rows: int = 3
    make_store: Callable[..., Any] = ReferenceTableStore
    db: TxnDB = field(default_factory=TxnDB)

    def fresh(self) -> TableBackend:
        self.db = TxnDB()
        return self.make_store(self.db, kit_state_parts, batch_rows=self.batch_rows)

    def restart(self) -> TableBackend:
        self.db.arm_crash(None)
        return self.make_store(self.db, kit_state_parts, batch_rows=self.batch_rows)

    def arm_crash(self, after_writes: int | None) -> None:
        self.db.arm_crash(after_writes)

    @property
    def crash_type(self) -> type[BaseException]:
        return SimulatedCrash

    def durable(self) -> Durable:
        tables = self.db.durable()
        meta = tables.pop(META, {})
        raw = meta.get(b"label")
        groups = meta.get(b"groups", b"")
        return Durable(
            None if raw is None else GenLabel.decode(raw),
            tables,
            tuple(int(g) for g in groups.split()),
        )

    def open_read_transactions(self) -> int:
        return self.db.open_read_transactions

    def read_log_mark(self) -> int:
        return len(self.db.reads)

    def read_log_since(self, mark: int) -> Sequence[_ReadLog]:
        return [_ReadLog(r.label_read_first, r.closed) for r in self.db.reads[mark:]]

    def retained_preimages(self, backend: TableBackend) -> int | None:
        return getattr(backend, "retained_preimages", None)

    def set_commit_hook(self, point: str, fn: Callable[[], None] | None) -> None:
        if point not in ("before_begin", "before_commit", "after_commit"):
            raise ValueError(f"unknown commit hook point {point!r}")
        if fn is None:
            self.db.hooks.pop(point, None)
        else:
            self.db.hooks[point] = fn


# --- the scripted history the checks run -----------------------------------------


def _k(i: int) -> bytes:
    return i.to_bytes(32, "big") + b"\x00\x00"  # a 34-byte TxIn-shaped key


def _label(gen: int) -> GenLabel:
    return GenLabel(slot=10 * gen, header_hash=bytes([gen]) * 32, gen_no=gen)


@dataclass
class _Version:
    label: GenLabel
    tables: dict[str, dict[bytes, bytes]]
    groups: tuple[int, ...]


def _genesis() -> tuple[KitState, list[tuple[str, bytes, bytes]]]:
    entries = [(UTXO, _k(i), b"g%d" % i) for i in range(0, 40, 2)]
    state = KitState(0, b"\x00" * 32, tuple((_k(i), b"a%d" % i) for i in range(5)), (1, 2, 3))
    return state, entries


def _step(rng: random.Random, prev: _Version, gen: int) -> tuple[KitState, list, _Version]:
    """A commit's inputs: UTxO inserts, overwrites and deletes, account changes, new groups."""
    utxo = dict(prev.tables.get(UTXO, {}))
    acc = dict(prev.tables.get(ACCOUNTS, {}))
    overlay: dict[bytes, bytes | None] = {}
    for _ in range(rng.randint(3, 9)):
        k = _k(rng.randrange(0, 48))
        if k in utxo and rng.random() < 0.5:
            overlay[k] = None
        else:
            overlay[k] = b"u%d-%d" % (gen, rng.randrange(1000))
    for k, v in overlay.items():
        if v is None:
            utxo.pop(k, None)
        else:
            utxo[k] = v
    changes: dict[bytes, bytes | None] = {}
    for _ in range(rng.randint(1, 3)):
        k = _k(100 + rng.randrange(0, 8))
        changes[k] = (
            None if (k in acc and rng.random() < 0.3) else b"a%d-%d" % (gen, rng.randrange(1000))
        )
    for k, v in changes.items():
        if v is None:
            acc.pop(k, None)
        else:
            acc[k] = v
    groups = tuple(sorted({*prev.groups[1:], 3 + gen}))  # mark/set/go rotate, one new group
    state = KitState(10 * gen, bytes([gen]) * 32, tuple(changes.items()), groups)
    ov = sorted((UTXO, k, v) for k, v in overlay.items())
    return state, ov, _Version(_label(gen), {UTXO: utxo, ACCOUNTS: acc}, groups)


class _KitTables:
    """A read-only table handle on one version's UTxO, for the anchor ``StateRef`` the kit passes.

    The reference store reads only ``anchor.state``; a backend that also
    looks at ``anchor.tables`` (the seam's type allows it) finds a handle
    that answers for the anchor's version. Keys are the kit's raw bytes.
    """

    def __init__(self, utxo: Mapping[bytes, bytes]) -> None:
        self._utxo = dict(utxo)
        self._keys = sorted(self._utxo)

    def close(self) -> None:
        pass

    def duplicate(self) -> _KitTables:
        return self

    def duplicate_with_diffs(self, *_a: Any) -> Any:
        raise NotImplementedError("the kit's anchor handle is read-only")

    def take_handle_snapshot(self, *_a: Any) -> int | None:
        raise NotImplementedError("the kit's anchor handle takes no snapshot")

    def read(self, _state: Any, keys: Collection[bytes]) -> dict[bytes, bytes]:
        return {k: self._utxo[k] for k in keys if k in self._utxo}

    def read_range(
        self, _state: Any, start: bytes | None, count: int
    ) -> tuple[dict[bytes, bytes], bytes | None]:
        ks = [k for k in self._keys if start is None or k > start][: max(count, 0)]
        return {k: self._utxo[k] for k in ks}, (ks[-1] if ks else None)

    def read_all(self, _state: Any) -> Iterator[tuple[bytes, bytes]]:
        return iter([(k, self._utxo[k]) for k in self._keys])

    @property
    def tables_size(self) -> int:
        return len(self._utxo)


def _anchor(state: KitState, v: _Version) -> StateRef[Any]:
    return StateRef(state, _KitTables(v.tables.get(UTXO, {})))  # type: ignore[arg-type]


def _start(h: TableBackendHarness) -> tuple[TableBackend, TableBase, _Version]:
    be = h.fresh()
    state, entries = _genesis()
    base = be.create_and_populate_from_genesis(state, entries, _label(0))
    v0 = _Version(
        _label(0),
        {UTXO: {k: v for _t, k, v in entries}, ACCOUNTS: {k: v for k, v in state.accounts if v}},
        state.groups,
    )
    return be, base, v0


def _durable_matches(d: Durable, v: _Version) -> bool:
    tables = {t: dict(rows) for t, rows in d.tables.items() if rows}
    want = {t: rows for t, rows in v.tables.items() if rows}
    return d.label == v.label and tables == want and d.groups == v.groups


# --- the checks ---------------------------------------------------------------------


def check_one_label_atomicity(h: TableBackendHarness, *, max_points: int = 10_000) -> int:
    """A crash after each write of a commit leaves exactly the old or the new version; returns the crash points tried.

    The groups part is the anchor's group list only (see the module's limits).
    """
    for point in range(max_points):
        rng = random.Random(0xC0FFEE)  # the same two commits at every crash point
        be, base, v0 = _start(h)
        state1, ov1, v1 = _step(rng, v0, 1)
        base = be.commit(base, _anchor(state1, v1), ov1, v1.label)
        state2, ov2, v2 = _step(rng, v1, 2)
        h.arm_crash(point)
        try:
            be.commit(base, _anchor(state2, v2), ov2, v2.label)
        except h.crash_type:
            d = h.durable()
            assert _durable_matches(d, v1), (
                f"{h.name}: crash after {point} writes left a mixed store: "
                f"label {d.label}, expected every part at {v1.label}"
            )
            again = h.restart().committed()
            assert again is not None and again.gen_label == v1.label
            assert dict(_all_rows(again, UTXO)) == v1.tables[UTXO]
            continue
        h.arm_crash(None)
        d = h.durable()
        assert _durable_matches(d, v2), f"{h.name}: a completed commit is not the new version"
        assert point >= 4, f"{h.name}: a commit of four parts finished in {point} writes"
        return point + 1
    raise AssertionError(f"{h.name}: the commit never completed within {max_points} writes")


def _all_rows(base: TableBase, table: str) -> Iterator[tuple[bytes, bytes]]:
    for batch in base.iter_all(table):
        yield from batch


def _check_reads(
    h: TableBackendHarness, base: TableBase, v: _Version, probe: Sequence[bytes]
) -> None:
    for table in (UTXO, ACCOUNTS):
        want = v.tables.get(table, {})
        got = base.get_many(table, list(probe))
        assert got == {k: want[k] for k in probe if k in want}, (
            f"{h.name}: get_many of a pinned {v.label} changed after later commits"
        )
        assert dict(_all_rows(base, table)) == want, f"{h.name}: iter_all of {v.label} changed"
        keys = sorted(want)
        for start in (None, *probe[::5]):
            for n in (1, 2, 7, 100):
                exp = [(k, want[k]) for k in keys if start is None or k > start][:n]
                assert base.range_after(table, start, n) == exp, (
                    f"{h.name}: range_after({start!r}, {n}) of {v.label} changed"
                )
    for table in (UTXO, ACCOUNTS):
        assert base.rows.get(table, 0) == len(v.tables.get(table, {})), f"{h.name}: rows changed"


def check_pinned_reads_unaffected(h: TableBackendHarness, *, commits: int = 12) -> None:
    """Pinned bases answer as committed across later commits; unpinned superseded bases refuse; pre-images go."""
    rng = random.Random(0xBA5E)
    be, base, v = _start(h)
    probe = [_k(i) for i in range(0, 50)] + [_k(100 + i) for i in range(8)]
    pins: list[tuple[PinnedBase, _Version]] = [(be.pin(base), v)]
    for gen in range(1, commits + 1):
        state, ov, nv = _step(rng, v, gen)
        old = base
        if gen % 3 == 0:  # pin the base being superseded, as the compactor does
            pins.append((be.pin(base), v))
        base = be.commit(base, _anchor(state, nv), ov, nv.label)
        v = nv
        if gen % 4 == 0 and len(pins) > 1:  # close a middle pin
            pins.pop(1)[0].close()
        for p, pv in pins:
            _check_reads(h, p, pv, probe)
        _check_reads(h, base, v, probe)
        if not any(pv.label == old.gen_label for _p, pv in pins):
            try:
                old.get_many(UTXO, probe[:3])
            except BaseSupersededError:
                pass
            else:
                raise AssertionError(f"{h.name}: an unpinned superseded base still answered")
    for p, _pv in pins:
        p.close()
        p.close()  # idempotent
    retained = h.retained_preimages(be)
    if retained is not None:
        assert retained == 0, f"{h.name}: {retained} pre-image rows kept after every pin closed"


def check_no_read_txn_outlives_call(h: TableBackendHarness) -> None:
    """Each read call ends its read transactions before it returns, and each reads the label first."""
    rng = random.Random(0x5EED)
    be, base, v = _start(h)
    pin = be.pin(base)
    for gen in range(1, 4):
        state, ov, v = _step(rng, v, gen)
        base = be.commit(base, _anchor(state, v), ov, v.label)

    def one(call: Callable[[], Any]) -> None:
        mark = h.read_log_mark()
        assert h.open_read_transactions() == 0
        call()
        assert h.open_read_transactions() == 0, f"{h.name}: a read transaction outlived its call"
        log = h.read_log_since(mark)
        assert log, f"{h.name}: a read ran outside any read transaction"
        assert all(r.closed for r in log)
        assert all(r.label_read_first for r in log), (
            f"{h.name}: a pinned read did not read the label in the same transaction"
        )

    for b in (pin, base):
        one(lambda b=b: b.get_many(UTXO, [_k(i) for i in range(10)]))
        one(lambda b=b: b.range_after(UTXO, None, 5))
        one(lambda b=b: b.range_after(ACCOUNTS, _k(100), 2))
        it = b.iter_all(UTXO)
        batches = 0
        while True:
            mark = h.read_log_mark()
            try:
                next(it)
            except StopIteration:
                break
            batches += 1
            assert h.open_read_transactions() == 0, (
                f"{h.name}: iter_all held a read transaction across a yield"
            )
            assert all(r.closed and r.label_read_first for r in h.read_log_since(mark))
        assert batches >= 2, f"{h.name}: iter_all test needs more than one batch"
    pin.close()


def check_pinned_reads_concurrent(h: TableBackendHarness, *, commits: int = 40) -> None:
    """Reads of a pinned base on one thread while another thread commits always give the pinned answer."""
    rng = random.Random(0xFEED)
    be, base, v0 = _start(h)
    pin = be.pin(base)
    want = dict(v0.tables[UTXO])
    probe = [_k(i) for i in range(0, 50)]
    errors: list[BaseException] = []
    done = threading.Event()

    def writer() -> None:
        nonlocal base
        v = v0
        try:
            for gen in range(1, commits + 1):
                state, ov, v = _step(rng, v, gen)
                guard = be.pin(base)  # the compactor pins what it folds onto
                base = be.commit(base, _anchor(state, v), ov, v.label)
                guard.close()
                time.sleep(0.001)  # let the reader interleave between commits
        except BaseException as e:  # reported on the main thread
            errors.append(e)
        finally:
            done.set()

    t = threading.Thread(target=writer, name="kit-writer")
    t.start()
    reads = 0
    try:
        while not done.is_set() or reads < 3:
            assert pin.get_many(UTXO, probe) == {k: want[k] for k in probe if k in want}, (
                f"{h.name}: a pinned get_many changed under a concurrent commit"
            )
            assert dict(_all_rows(pin, UTXO)) == want, (
                f"{h.name}: a pinned iter_all changed under a concurrent commit"
            )
            reads += 1
    finally:
        t.join()
    assert not errors, f"{h.name}: writer failed: {errors[0]!r}"
    pin.close()


def _in_thread(fn: Callable[[], None], name: str) -> None:
    """Run ``fn`` on another thread and wait for it; its exception is re-raised here."""
    errors: list[BaseException] = []

    def run() -> None:
        try:
            fn()
        except BaseException as e:  # re-raised on the calling thread
            errors.append(e)

    t = threading.Thread(target=run, name=name)
    t.start()
    t.join()
    if errors:
        raise errors[0]


def check_pin_during_commit(h: TableBackendHarness) -> None:
    """A pin on the base taken from another thread inside a commit reads the base as committed.

    Run at ``before_commit`` (``pin`` must accept the base, which is still
    the newest) and at ``after_commit`` (``pin`` may accept it or raise
    ``BaseSupersededError``, but never answer with the new version), each
    with no other pin open, and with the only other pin closed inside the
    same window just before (the last pin closing must not drop the
    pre-images of the commit in flight).
    """
    probe = [_k(i) for i in range(0, 50)] + [_k(100 + i) for i in range(8)]
    for point in ("before_commit", "after_commit"):
        for close_other in (False, True):
            be, base, v0 = _start(h)
            state, ov, v1 = _step(random.Random(0xD1CE), v0, 1)
            other = be.pin(base) if close_other else None
            taken: list[PinnedBase] = []

            def take(
                be: Any = be,
                base: TableBase = base,
                v0: _Version = v0,
                other: PinnedBase | None = other,
                point: str = point,
            ) -> None:
                if other is not None:
                    other.close()
                try:
                    p = be.pin(base)
                except BaseSupersededError:
                    if point == "before_commit":
                        raise AssertionError(
                            f"{h.name}: pin of the newest base refused while a commit runs"
                        ) from None
                    return
                taken.append(p)
                _check_reads(h, p, v0, probe)  # inside the window

            h.set_commit_hook(point, lambda take=take: _in_thread(take, "kit-pinner"))
            try:
                base1 = be.commit(base, _anchor(state, v1), ov, v1.label)
            finally:
                h.set_commit_hook(point, None)
            if point == "before_commit":
                assert taken, f"{h.name}: the {point} hook never ran"
            for p in taken:
                _check_reads(h, p, v0, probe)  # after the commit returned
                p.close()
            _check_reads(h, base1, v1, probe)
            retained = h.retained_preimages(be)
            if retained is not None:
                assert retained == 0, (
                    f"{h.name}: {retained} pre-image rows kept after every pin closed"
                )


def check_one_commit_per_base(h: TableBackendHarness) -> None:
    """Two commits on one base, started together: exactly one wins and the store is its version."""
    be, base, v0 = _start(h)
    rng = random.Random(0xB0B)
    state_a, ov_a, v_a = _step(rng, v0, 1)
    state_b, ov_b, v_b = _step(rng, v0, 1)
    v_b = replace(v_b, label=GenLabel(slot=11, header_hash=b"\xbb" * 32, gen_no=1))
    gate = threading.Barrier(2, timeout=2.0)

    def meet() -> None:
        try:
            gate.wait()  # both at BEGIN together (a backend that serialises earlier times out)
        except threading.BrokenBarrierError:
            pass

    results: dict[str, Any] = {}

    def run(name: str, state: KitState, ov: list, v: _Version) -> None:
        try:
            results[name] = be.commit(base, _anchor(state, v), ov, v.label)
        except BaseException as e:  # inspected on the main thread
            results[name] = e

    h.set_commit_hook("before_begin", meet)
    try:
        ts = [
            threading.Thread(target=run, args=("a", state_a, ov_a, v_a), name="kit-commit-a"),
            threading.Thread(target=run, args=("b", state_b, ov_b, v_b), name="kit-commit-b"),
        ]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
    finally:
        h.set_commit_hook("before_begin", None)
    won = [n for n, r in results.items() if not isinstance(r, BaseException)]
    lost = [r for r in results.values() if isinstance(r, BaseException)]
    assert len(won) == 1, f"{h.name}: {len(won)} of two commits on one base succeeded"
    assert isinstance(lost[0], BaseSupersededError), (
        f"{h.name}: the losing commit raised {lost[0]!r}, not BaseSupersededError"
    )
    v = v_a if won[0] == "a" else v_b
    assert _durable_matches(h.durable(), v), f"{h.name}: the store is not the winner's version"
    newest = be.committed()
    assert newest is not None and newest.gen_label == v.label
    assert newest.rows.get(UTXO, 0) == len(v.tables[UTXO]), f"{h.name}: rows mix both commits"


def run_kit(h: TableBackendHarness) -> None:
    """Every check of the kit, in order."""
    check_one_label_atomicity(h)
    check_one_commit_per_base(h)
    check_pinned_reads_unaffected(h)
    check_pinned_reads_concurrent(h)
    check_pin_during_commit(h)
    check_no_read_txn_outlives_call(h)
