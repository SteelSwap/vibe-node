"""The store-seam conformance kit, run against every ``TableBackend`` and ``PinRegistry`` we have.

The kit (``vibe.cardano.testing.table_backend_kit``) checks the seam's rules:
one commit is one transaction with one label, a pinned base answers as
committed (pin by pre-images through a ``PinRegistry`` that captures every
commit, never makes a pin wait, and keeps the newest commit's pre-images
while it may be in flight), reads do not
tear when a commit lands between their row read and their pre-image lookup,
no ``TableBase`` read transaction outlives one call, and a fold skipped while
the store is busy changes nothing. Every check runs over two table groups:
the node's store (UTxO, accounts, pool delegators) and the account-map and
delegator-set group VNODE-597 runs with VNODE-597's shared registry. The sqlite
UTxO backend (``v2/sqlite_backend.py``, on PR #200's ``StateStore``) runs the
whole kit over the ledger group through its own harness
(``vibe.cardano.testing.sqlite_backend_harness``: crash injection on the
writer connection, a read log from ``set_trace_callback``); over the
account-map group it waits for VNODE-597, which owns those tables' pins.

Each rule is also run against a deliberately broken store or registry, to
show the kit catches the failure it exists for: the two-transaction commit
that the storage lane's seam review of PR #209 warned about, a pin that holds a read
transaction (a WAL pin), a registry that captures nothing, a registry that
loses a commit in flight (conditional capture with a pin that does not
serialise, and unconditional capture with no in-flight drop rule), a base
check made
outside the write transaction, a registry that ignores ``seen_gen``, one
where the newest pre-image wins, a ``try_commit`` that ignores a busy store,
and a set-key encoding that concatenates variable-length owners raw.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86),
no store layer of its own.
"""

from __future__ import annotations

import collections
import pickle
import threading
from typing import Any

import pytest

from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.storage.ledger_db.api import (
    NoPreviousQuery,
    PreviousQueryWasUpTo,
    SpecificPoint,
    StateRef,
    ValidateSuccessful,
)
from vibe.cardano.storage.ledger_db.v2.backend import ABSENT, BaseSupersededError, GenLabel
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryResources
from vibe.cardano.storage.ledger_db.v2.reference_store import (
    ReferencePinRegistry,
    ReferenceTableStore,
    TxnDB,
)
from vibe.cardano.storage.ledger_db.v2.sqlite_backend import SqliteTableBackend
from vibe.cardano.testing.ledger_db_test_block import gen_blocks
from vibe.cardano.testing.ledger_db_v2 import open_ledger_db
from vibe.cardano.testing.sqlite_backend_harness import SqliteHarness
from vibe.cardano.testing.table_backend_kit import (
    ACCOUNT_TABLES,
    LEDGER_TABLES,
    ReferenceHarness,
    check_no_read_txn_outlives_call,
    check_one_commit_per_base,
    check_one_label_atomicity,
    check_owner_encoding,
    check_pin_during_commit,
    check_pinned_reads_concurrent,
    check_pinned_reads_unaffected,
    check_reads_do_not_tear,
    check_registry_contract,
    check_registry_keeps_in_flight_capture,
    check_registry_prefix_collision,
    check_registry_seen_gen_stable,
    check_registry_typed_values,
    check_skipped_folds_change_no_answer,
    check_skipped_folds_then_crash,
    run_kit,
    run_registry_kit,
)


def _reference(_root):
    return ReferenceHarness()


def _sqlite(root):
    return SqliteHarness(root)


_VNODE_597 = pytest.mark.skip(
    reason="VNODE-597: the account-map and delegator-set tables (#200's typed map and set "
    "tables) get their pins, pre-images and paged reads from VNODE-597's shared module; the sqlite "
    "UTxO backend covers the UTxO group only"
)
HARNESSES = [
    pytest.param(_reference, id="reference"),
    pytest.param(_sqlite, id="sqlite"),
]
CASES = [
    pytest.param(_reference, LEDGER_TABLES, id="reference-ledger"),
    pytest.param(_reference, ACCOUNT_TABLES, id="reference-account-maps"),
    pytest.param(_sqlite, LEDGER_TABLES, id="sqlite-ledger"),
    pytest.param(_sqlite, ACCOUNT_TABLES, id="sqlite-account-maps", marks=_VNODE_597),
]


@pytest.fixture
def mk(tmp_path):
    """Build a harness from a factory; close every sqlite store it opened at teardown."""
    made: list[Any] = []

    def build(factory):
        h = factory(tmp_path)
        made.append(h)
        return h

    yield build
    for h in made:
        close = getattr(h, "close", None)
        if close is not None:
            close()


REGISTRIES = [
    pytest.param(ReferencePinRegistry, id="reference"),
    pytest.param(
        None,
        id="vnode-597",
        marks=pytest.mark.skip(
            reason="VNODE-597's shared pin module is not in this branch; it joins this "
            "parametrisation with its factory and runs the registry kit unchanged"
        ),
    ),
]


@pytest.mark.parametrize(("make", "group"), CASES)
def test_one_commit_one_label(make, group, mk):
    points = check_one_label_atomicity(mk(make), group)
    assert points >= 5  # several tables, groups, row counts, the label and COMMIT


@pytest.mark.parametrize(("make", "group"), CASES)
def test_pinned_reads_unaffected_by_later_commits(make, group, mk):
    check_pinned_reads_unaffected(mk(make), group)


@pytest.mark.parametrize(("make", "group"), CASES)
def test_pinned_reads_unaffected_by_concurrent_commits(make, group, mk):
    check_pinned_reads_concurrent(mk(make), group)


@pytest.mark.parametrize(("make", "group"), CASES)
def test_no_read_transaction_outlives_one_call(make, group, mk):
    check_no_read_txn_outlives_call(mk(make), group)


@pytest.mark.parametrize(("make", "group"), CASES)
def test_one_commit_per_base(make, group, mk):
    check_one_commit_per_base(mk(make), group)


@pytest.mark.parametrize(("make", "group"), CASES)
def test_pin_attempted_during_a_commit_reads_the_base(make, group, mk):
    check_pin_during_commit(mk(make), group)


@pytest.mark.parametrize(("make", "group"), CASES)
def test_reads_do_not_tear_when_a_commit_lands_mid_read(make, group, mk):
    check_reads_do_not_tear(mk(make), group)


@pytest.mark.parametrize(("make", "group"), CASES)
def test_skipped_folds_then_crash_recover_the_last_label_and_replay(make, group, mk):
    assert check_skipped_folds_then_crash(mk(make), group) >= 5


@pytest.mark.parametrize(("make", "group"), CASES)
def test_skipped_folds_change_no_answer(make, group, mk):
    check_skipped_folds_change_no_answer(mk(make), group)


@pytest.mark.parametrize("make", HARNESSES)
def test_whole_kit(make, mk):
    run_kit(mk(make))


GROUPS = [
    pytest.param(LEDGER_TABLES, id="ledger"),
    pytest.param(ACCOUNT_TABLES, id="account-maps"),
]


@pytest.mark.parametrize("group", GROUPS)
@pytest.mark.parametrize("make_registry", REGISTRIES)
def test_registry_kit(make_registry, group):
    run_registry_kit(make_registry, group)


def test_registry_kit_on_the_sqlite_backends_registry(tmp_path):
    """The registry the sqlite UTxO backend uses (until VNODE-597's) passes the registry kit over the ledger group."""
    store = StateStore.open(tmp_path)
    made: list[SqliteTableBackend] = []

    def make_registry():
        be = SqliteTableBackend(store)
        made.append(be)
        return be.registry

    try:
        run_registry_kit(make_registry, LEDGER_TABLES, name="sqlite-backend registry")
        assert made and all(isinstance(b.registry, ReferencePinRegistry) for b in made)
    finally:
        for be in made:
            be.close()
        store.close()


class _PickledRegistry(ReferencePinRegistry):
    """Serialises every captured value and deserialises it on the way out: equal, but not unencoded."""

    def capture(self, new_gen, table, rows) -> None:
        super().capture(
            new_gen,
            table,
            {k: v if v is ABSENT else pickle.loads(pickle.dumps(v)) for k, v in rows.items()},
        )


def test_registry_keeps_typed_values_unencoded():
    """VNODE-597's ``PinRegistry[V]``: typed row tuples with a NULL column come back as the objects captured."""
    check_registry_typed_values(ReferencePinRegistry)
    with pytest.raises(AssertionError, match="captured at the pin"):
        check_registry_typed_values(_PickledRegistry)


# --- broken registries ------------------------------------------------------------------


class _NoCaptureRegistry(ReferencePinRegistry):
    """Keeps no pre-images: a pinned read sees later commits."""

    def capture(self, new_gen, table, rows) -> None:
        pass


class _ConditionalCaptureRegistry(ReferencePinRegistry):
    """VNODE-597's spec taken literally: keeps nothing unless an older generation is pinned; ``pin`` does not serialise."""

    def capture(self, new_gen, table, rows) -> None:
        with self._lock:
            needed = any(g < new_gen for g in self._pins)
        if needed:
            super().capture(new_gen, table, rows)


class _NoInFlightRuleRegistry(ReferencePinRegistry):
    """Captures every commit, but drops the newest captured generation like any other once no older pin is open."""

    def _gc_locked(self) -> None:
        oldest = min(self._pins) if self._pins else None
        for j in [j for j in self._pre if oldest is None or j <= oldest]:
            self._drop_gen_locked(j)


class _IgnoresSeenGenRegistry(ReferencePinRegistry):
    """Applies every captured generation newer than the pin, whatever label the reader saw."""

    def pre_images(self, pin_gen, seen_gen, table, keys):
        return super().pre_images(pin_gen, 1 << 62, table, keys)

    def merge_range(self, pin_gen, seen_gen, table, start_excl, end_or_prefix, rows):
        return super().merge_range(pin_gen, 1 << 62, table, start_excl, end_or_prefix, rows)


class _NewestWinsRegistry(ReferencePinRegistry):
    """Applies the newest pre-image in (pin, seen] instead of the oldest."""

    def _value_at_locked(self, table, k, pin_gen, seen_gen):
        c = self._chain.get(table, {}).get(k)
        if c is None:
            return super()._value_at_locked(table, k, pin_gen, seen_gen)
        newer = [g for g in c if pin_gen < g <= seen_gen]
        if not newer:
            return super()._value_at_locked(table, k, pin_gen, seen_gen)
        return self._pre[newer[-1]][(table, k)]


def _with_registry(cls):
    def make(db, parts, **kw):
        return ReferenceTableStore(db, parts, make_registry=cls, **kw)

    return make


# --- broken stores ----------------------------------------------------------------------


class _TwoTransactionStore(ReferenceTableStore):
    """The mismatch of VNODE-597's review: the overlay and the flush (state rows, label) commit separately."""

    def commit(self, base, anchor, overlay_sorted, label):
        rows: collections.Counter[str] = collections.Counter(base.rows)
        with self.db.write_txn() as w:
            for table, k, v in overlay_sorted:
                self._write_row(w, table, k, v, rows, None)
            self._write_meta(w, label, rows)
        parts = self._state_parts(anchor.state)
        with self.db.write_txn() as w:
            for table, k, v in parts.rows:
                self._write_row(w, table, k, v, rows, None)
            self._write_groups(w, parts.groups)
            self._write_meta(w, label, rows)
        self._newest = label
        return type(base)(self, label, rows)


class _HeldReadRegistry(ReferencePinRegistry):
    """A pin that is a held read transaction (the design VNODE-597's review rules out)."""

    db: TxnDB

    def pin(self, gen):
        h = super().pin(gen)
        with self.db._count_lock:
            self.db._open_reads += 1  # BEGIN on a dedicated connection, held until release
        return h

    def release(self, pin) -> None:
        if not pin.released:
            with self.db._count_lock:
                self.db._open_reads -= 1
        super().release(pin)


def _held_read_store(db, parts, **kw):
    def make_registry():
        reg = _HeldReadRegistry()
        reg.db = db
        return reg

    return ReferenceTableStore(db, parts, make_registry=make_registry, **kw)


class _CheckOutsideTxnStore(ReferenceTableStore):
    """Checks that ``base`` is the newest before ``BEGIN``, not inside the write transaction."""

    def commit(self, base, anchor, overlay_sorted, label):
        if base.gen_label != self._newest:
            raise BaseSupersededError("stale base")
        gate = getattr(self, "_gate", None)
        if gate is not None:
            gate.wait()
        rows: collections.Counter[str] = collections.Counter(base.rows)
        parts = self._state_parts(anchor.state)
        with self.db.write_txn() as w:
            for table, k, v in overlay_sorted:
                self._write_row(w, table, k, v, rows, None)
            for table, k, v in parts.rows:
                self._write_row(w, table, k, v, rows, None)
            self._write_groups(w, parts.groups)
            self._write_meta(w, label, rows)
        self._newest = label
        return type(base)(self, label, rows)


class _NoTryLockStore(ReferenceTableStore):
    """A ``try_commit`` that does not look at the store lock: it folds while the store is busy."""

    def try_commit(self, base, anchor, overlay_sorted, label):
        real, self.lock = self.lock, threading.RLock()
        try:
            return self._commit(base, anchor, overlay_sorted, label, blocking=True)
        finally:
            self.lock = real


def test_kit_catches_two_transaction_commit():
    with pytest.raises(AssertionError, match="mixed store"):
        check_one_label_atomicity(ReferenceHarness(make_store=_TwoTransactionStore))


def test_kit_catches_a_read_transaction_pin():
    with pytest.raises(AssertionError, match="outlived"):
        check_no_read_txn_outlives_call(ReferenceHarness(make_store=_held_read_store))


def test_kit_catches_a_registry_that_captures_nothing():
    h = ReferenceHarness(make_store=_with_registry(_NoCaptureRegistry))
    with pytest.raises(AssertionError, match="changed"):
        check_pinned_reads_unaffected(h)
    with pytest.raises(AssertionError):
        check_pinned_reads_concurrent(h)
    with pytest.raises(AssertionError):
        check_registry_contract(_NoCaptureRegistry)


@pytest.mark.parametrize(
    "registry",
    [
        pytest.param(_ConditionalCaptureRegistry, id="conditional-capture-unserialised-pin"),
        pytest.param(_NoInFlightRuleRegistry, id="unconditional-no-in-flight-rule"),
    ],
)
def test_kit_catches_a_registry_that_loses_a_commit_in_flight(registry):
    """The reconciliation's proof: either loses the pre-images a pin taken mid-commit needs."""
    with pytest.raises(AssertionError, match="changed"):
        check_pin_during_commit(ReferenceHarness(make_store=_with_registry(registry)))
    with pytest.raises(AssertionError, match="in flight"):
        check_registry_keeps_in_flight_capture(registry)


def test_pin_never_waits_for_a_busy_store():
    """SNAP holds the store lock for seconds: a pin returns at once and the compactor's ``try_commit`` skips."""
    db = TxnDB()
    st = ReferenceTableStore(db)
    base = st.create_and_populate_from_genesis(None, [("u", b"k", b"v0")], GenLabel(0, b"", 0))
    h = ReferenceHarness()
    done = threading.Event()
    got: dict[str, Any] = {}

    def compactor() -> None:  # §3.5's order: pin g, then try_commit g+1
        got["pin"] = st.pin(base)
        got["new"] = st.try_commit(
            base, StateRef(None, None), [("u", b"k", b"v1")], GenLabel(1, b"", 1)
        )
        done.set()

    with h.hold_busy(st):
        t = threading.Thread(target=compactor, name="compactor")
        t.start()
        finished = done.wait(5.0)  # while the store is still busy
    t.join()
    assert finished, "pin or try_commit waited for the busy store"
    assert got["new"] is None
    assert got["pin"].get_many("u", [b"k"]) == {b"k": b"v0"}
    got["pin"].close()


def test_kit_catches_a_base_check_outside_the_transaction():
    def make(db, parts, **kw):
        st = _CheckOutsideTxnStore(db, parts, **kw)
        st._gate = threading.Barrier(2, timeout=2.0)  # both past the check before either begins
        return st

    with pytest.raises(AssertionError, match="2 of two commits"):
        check_one_commit_per_base(ReferenceHarness(make_store=make))


def test_kit_catches_a_registry_that_ignores_seen_gen():
    with pytest.raises(AssertionError, match="ignores seen_gen"):
        check_registry_seen_gen_stable(_IgnoresSeenGenRegistry)


def test_ignoring_seen_gen_still_gives_exact_answers():
    """Evidence for the report: with exact pre-images, a later generation's are the values at ``seen_gen``.

    The oldest pre-image in (pin, ∞) of a key not changed in (pin, C] is its
    value at C, which is the row the reader already holds; so the end-to-end
    answer cannot tear, and ``seen_gen`` is the contract that keeps the
    registry's own answer a function of (pin, C, keys) (checked above).
    """
    check_reads_do_not_tear(ReferenceHarness(make_store=_with_registry(_IgnoresSeenGenRegistry)))


def test_kit_catches_newest_pre_image_winning():
    with pytest.raises(AssertionError, match="oldest pre-image must win|range at the pin"):
        check_registry_contract(_NewestWinsRegistry)


def test_kit_catches_a_try_commit_that_ignores_a_busy_store():
    with pytest.raises(AssertionError, match="while the store was busy"):
        check_skipped_folds_then_crash(ReferenceHarness(make_store=_NoTryLockStore))
    with pytest.raises(AssertionError, match="while the store was busy"):
        check_skipped_folds_change_no_answer(ReferenceHarness(make_store=_NoTryLockStore))


def test_raw_concatenated_set_keys_collide():
    """The caller requirement on set keys: raw ``owner || member`` with variable-length owners fails."""
    a, b = b"\x01\x01\x01", b"\x01\x01\x01\x01"
    with pytest.raises(AssertionError, match="collide"):
        check_owner_encoding(lambda o: o, [a, b])
    check_registry_prefix_collision(ReferencePinRegistry)


# --- the LedgerDB above the seam -----------------------------------------------------------


def test_gen_label_round_trips():
    for lab in (GenLabel(-1, b"", 0), GenLabel(113745455, bytes(range(32)), 7)):
        assert GenLabel.decode(lab.encode()) == lab


def test_compact_to_gets_the_anchor_state_ref(monkeypatch):
    """``init_reapply_block`` and ``garbage_collect`` pass the anchor ``StateRef`` (state and tables)."""
    seen: list[Any] = []
    orig = InMemoryResources.compact_to

    def record(self, anchor):
        seen.append(anchor)
        return orig(self, anchor)

    monkeypatch.setattr(InMemoryResources, "compact_to", record)
    chain = gen_blocks(8, ORIGIN)
    db = open_ledger_db(3, chain[:2])
    assert len(seen) == 2 and all(isinstance(a, StateRef) for a in seen)
    assert seen[-1].state.last_applied_point == chain[1].point()
    seen.clear()
    assert isinstance(db.validate(0, chain[2:]), ValidateSuccessful)
    db.ldb.garbage_collect(db.ldb.get_immutable_tip().last_applied_point.slot)
    assert len(seen) == 1 and isinstance(seen[0], StateRef)
    anchor = db.ldb._get_env().seq.value.anchor_handle()  # the LedgerSeq anchor after the prune
    assert seen[0] is anchor and seen[0].tables is not None


def _volatile_answers(db, chain) -> dict[Any, dict[Any, Any]]:
    out: dict[Any, dict[Any, Any]] = {}
    for b in chain:
        frk = db.ldb.open_forker_at_target(SpecificPoint(b.point()))
        if not hasattr(frk, "forker_range_read_tables"):
            continue  # older than the volatile anchor
        try:
            got, prev = {}, NoPreviousQuery()
            while True:
                batch, last = frk.forker_range_read_tables(prev)
                got.update(batch)
                if last is None:
                    break
                prev = PreviousQueryWasUpTo(last)
            out[b.point()] = got
        finally:
            frk.forker_close()
    return out


def test_skipped_compactions_are_invisible_above_the_seam(monkeypatch):
    """The LedgerDB above the seam: ``compact_to`` returning without a fold on two of every three calls changes no forker answer and no pruned seq.

    The in-memory backend's ``compact_to`` only reroots, so this shows that
    nothing above the seam depends on a fold having happened (the LedgerSeq
    prunes to *k* in memory regardless). The store-level evidence that a
    skipped fold changes no answer is the kit's
    ``check_skipped_folds_change_no_answer``.
    """
    chain = gen_blocks(14, ORIGIN)

    def run() -> tuple[dict[Any, Any], int]:
        db = open_ledger_db(3, chain[:4])
        for i in range(4, len(chain), 2):
            assert isinstance(db.validate(0, chain[i : i + 2]), ValidateSuccessful)
            db.ldb.garbage_collect(db.ldb.get_immutable_tip().last_applied_point.slot)
        return _volatile_answers(db, chain), len(db.ldb._get_env().seq.value.refs)

    eager = run()
    calls = {"n": 0}
    orig = InMemoryResources.compact_to

    def skipping(self, anchor):
        calls["n"] += 1
        if calls["n"] % 3:
            return None  # the fold is skipped; the next call catches up
        return orig(self, anchor)

    monkeypatch.setattr(InMemoryResources, "compact_to", skipping)
    skipped = run()
    assert calls["n"] >= 6
    assert skipped == eager
    assert len(eager[0]) >= 4


def test_pinned_range_read_fetches_only_its_batch():
    """A pinned range read costs its batch plus the pre-images inside its key range, not all of them."""
    db = TxnDB()
    st = ReferenceTableStore(db, batch_rows=10)
    keys = [i.to_bytes(4, "big") for i in range(2000)]
    base0 = st.create_and_populate_from_genesis(
        None, [("u", k, b"old") for k in keys], GenLabel(0, b"", 0)
    )
    pin = st.pin(base0)
    st.commit(base0, StateRef(None, None), [("u", k, b"new") for k in keys], GenLabel(1, b"", 1))
    assert st.retained_preimages == 2000
    mark = len(db.reads)
    assert pin.range_after("u", None, 10) == [(k, b"old") for k in keys[:10]]
    assert sum(r.rows_fetched for r in db.reads[mark:]) == 10
    mark = len(db.reads)
    batches = list(pin.iter_all("u"))
    assert [kv for b in batches for kv in b] == [(k, b"old") for k in keys]
    assert len(db.reads) - mark == 201  # one short read transaction per batch, plus the empty end
    assert sum(r.rows_fetched for r in db.reads[mark:]) == 2000  # each row once
    pin.close()
    # the newest commit's pre-images stay (its in-flight protection) until the next capture
    assert st.retained_preimages == st.newest_preimages == 2000
    st.commit(
        st.committed(), StateRef(None, None), [("u", keys[0], b"newer")], GenLabel(2, b"", 2)
    )
    assert st.retained_preimages == st.newest_preimages == 1


def test_capture_is_unconditional_and_keeps_only_the_newest_without_pins():
    """With no pin, the reference registry keeps exactly the newest commit's rows; ``ABSENT`` marks inserts."""
    reg = ReferencePinRegistry()
    reg.capture(1, "t", {b"k": ABSENT})
    assert reg.retained_rows == reg.newest_rows == 1
    p = reg.pin(1)
    reg.capture(2, "t", {b"k": ABSENT, b"j": b"old"})
    # a second capture of a key in one commit: the first wins
    reg.capture(2, "t", {b"j": b"newer"})
    assert reg.retained_rows == 2  # generation 1's rows went: no pin older than 1
    assert reg.pre_images(1, 2, "t", [b"k", b"j", b"x"]) == {b"k": ABSENT, b"j": b"old"}
    assert reg.pre_images(1, 1, "t", [b"k", b"j"]) == {}
    reg.release(p)
    assert reg.retained_rows == reg.newest_rows == 2
    reg.capture(3, "t", {b"z": b"z0"})
    assert reg.retained_rows == reg.newest_rows == 1


# --- the account-map views the node reads through ------------------------------------


@pytest.mark.skip(
    reason="VNODE-597: PR #200's SqliteStateMap/SqliteStateSet views move onto the shared "
    "PinRegistry: a map view on a superseded generation must read the current rows plus that "
    "generation's pre-images, then its lineage diff; scan pages by key the same way"
)
def test_account_map_views_read_a_pinned_generation():
    """The kit's account-map and delegator-set checks read through ``TableBase``; the node reads through #200's views.

    When VNODE-597 lands, this drives real views: take a
    ``SqliteStateMap`` (and a DRep delegator ``SqliteStateSet``) of the
    anchor state, pin its generation, commit two later versions that
    overwrite, insert and delete account rows, then check that the view's
    point reads (``read_value``, ``existing_keys``) and its ``scan`` answer
    as before the commits, that ``scan`` holds no read transaction across a
    batch, and that no ``StaleVersionError`` is raised.
    """
