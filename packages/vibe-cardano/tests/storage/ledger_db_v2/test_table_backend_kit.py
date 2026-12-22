"""The store-seam conformance kit, run against every ``TableBackend`` we have.

The kit (``vibe.cardano.testing.table_backend_kit``) checks the seam's three
rules: one commit is one transaction with one label, a pinned base answers
as committed (pin by pre-images), and no read transaction outlives one call.
It runs against the in-memory reference store; the sqlite backend joins the
parametrisation when it lands (follow-up to PR #200).

Each rule is also run against a deliberately broken store, to show the kit
catches the failure it exists for: the two-transaction commit that f6's seam
review of PR #209 warned about, a pin that holds a read transaction (a WAL
pin), a pin that keeps no pre-images, a commit that collects pre-images only
if a pin is open when it begins, a last-pin close that drops the pre-images
of the commit in flight, and a base check made outside the write
transaction.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86),
no store layer of its own.
"""

from __future__ import annotations

import collections
import threading
from typing import Any

import pytest

from vibe.cardano.network.block import ORIGIN
from vibe.cardano.storage.ledger_db.api import StateRef, ValidateSuccessful
from vibe.cardano.storage.ledger_db.v2.backend import BaseSupersededError, GenLabel
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryResources
from vibe.cardano.storage.ledger_db.v2.reference_store import ReferenceTableStore
from vibe.cardano.testing.ledger_db_test_block import gen_blocks
from vibe.cardano.testing.ledger_db_v2 import open_ledger_db
from vibe.cardano.testing.table_backend_kit import (
    ReferenceHarness,
    check_no_read_txn_outlives_call,
    check_one_commit_per_base,
    check_one_label_atomicity,
    check_pin_during_commit,
    check_pinned_reads_concurrent,
    check_pinned_reads_unaffected,
    run_kit,
)

HARNESSES = [
    pytest.param(ReferenceHarness, id="reference"),
    pytest.param(
        None,
        id="sqlite",
        marks=pytest.mark.skip(
            reason="the sqlite UTxO backend is the follow-up to PR #200 (not in this branch); "
            "it supplies its own harness and joins this parametrisation"
        ),
    ),
]


@pytest.mark.parametrize("make", HARNESSES)
def test_one_commit_one_label(make):
    points = check_one_label_atomicity(make())
    assert points >= 5  # four parts plus COMMIT, so at least five crash points


@pytest.mark.parametrize("make", HARNESSES)
def test_pinned_reads_unaffected_by_later_commits(make):
    check_pinned_reads_unaffected(make())


@pytest.mark.parametrize("make", HARNESSES)
def test_pinned_reads_unaffected_by_concurrent_commits(make):
    check_pinned_reads_concurrent(make())


@pytest.mark.parametrize("make", HARNESSES)
def test_no_read_transaction_outlives_one_call(make):
    check_no_read_txn_outlives_call(make())


@pytest.mark.parametrize("make", HARNESSES)
def test_one_commit_per_base(make):
    check_one_commit_per_base(make())


@pytest.mark.parametrize("make", HARNESSES)
def test_pin_taken_during_a_commit(make):
    check_pin_during_commit(make())


@pytest.mark.parametrize("make", HARNESSES)
def test_whole_kit(make):
    run_kit(make())


# --- the kit catches the bugs it is for --------------------------------------------


class _TwoTransactionStore(ReferenceTableStore):
    """The mismatch of f6's review: the UTxO overlay and the flush (maps, label) commit separately."""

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


class _HeldReadPinStore(ReferenceTableStore):
    """A pin that is a held read transaction (the design f6's review rules out)."""

    def pin(self, base):
        p = super().pin(base)
        with self.db._count_lock:
            self.db._open_reads += 1  # BEGIN on a dedicated connection, held until close
        return p

    def _unpin_locked(self, gen_no):
        with self.db._count_lock:
            self.db._open_reads -= 1
        super()._unpin_locked(gen_no)


class _NoPreimageStore(ReferenceTableStore):
    """A pin that keeps no pre-images: a pinned read sees later commits."""

    def _add_pre_locked(self, g, pre) -> None:
        pass


class _PreimagesOnlyIfPinnedStore(ReferenceTableStore):
    """Collects pre-images only if a pin is open when the commit begins (the race of finding 2)."""

    def commit(self, base, anchor, overlay_sorted, label):
        with self._lock:
            self._skip = not self._pins
        return super().commit(base, anchor, overlay_sorted, label)

    def _add_pre_locked(self, g, pre) -> None:
        if not getattr(self, "_skip", False):
            super()._add_pre_locked(g, pre)


class _DropsInflightStore(ReferenceTableStore):
    """A last-pin close drops every pre-image, the commit in flight's included (the race of finding 1)."""

    def _drop_unneeded_pre_locked(self) -> None:
        oldest = min(self._pins) if self._pins else None
        for j in [j for j in self._pre if oldest is None or j <= oldest]:
            self._drop_gen_locked(j)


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


def test_kit_catches_two_transaction_commit():
    with pytest.raises(AssertionError, match="mixed store"):
        check_one_label_atomicity(ReferenceHarness(make_store=_TwoTransactionStore))


def test_kit_catches_a_read_transaction_pin():
    with pytest.raises(AssertionError):
        check_no_read_txn_outlives_call(ReferenceHarness(make_store=_HeldReadPinStore))


def test_kit_catches_preimages_collected_only_when_pinned():
    with pytest.raises(AssertionError, match="changed"):
        check_pin_during_commit(ReferenceHarness(make_store=_PreimagesOnlyIfPinnedStore))


def test_kit_catches_a_close_that_drops_inflight_preimages():
    with pytest.raises(AssertionError, match="changed"):
        check_pin_during_commit(ReferenceHarness(make_store=_DropsInflightStore))


def test_kit_catches_a_base_check_outside_the_transaction():
    def make(db, parts, **kw):
        st = _CheckOutsideTxnStore(db, parts, **kw)
        st._gate = threading.Barrier(2, timeout=2.0)  # both past the check before either begins
        return st

    with pytest.raises(AssertionError, match="2 of two commits"):
        check_one_commit_per_base(ReferenceHarness(make_store=make))


def test_kit_catches_a_pin_without_preimages():
    with pytest.raises(AssertionError, match="changed"):
        check_pinned_reads_unaffected(ReferenceHarness(make_store=_NoPreimageStore))
    with pytest.raises(AssertionError):
        check_pinned_reads_concurrent(ReferenceHarness(make_store=_NoPreimageStore))


# --- the LedgerDB passes the anchor's whole StateRef ---------------------------------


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


def test_pinned_range_read_fetches_only_its_batch():
    """A pinned range read costs its batch plus the pre-images inside its key range, not all of them."""
    from vibe.cardano.storage.ledger_db.v2.reference_store import TxnDB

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
    assert (
        sum(r.rows_fetched for r in db.reads[mark:]) == 2000
    )  # each row once, not n + m per batch
    pin.close()
    assert st.retained_preimages == 0


# --- the account-map views the node reads through ------------------------------------


@pytest.mark.skip(
    reason="needs PR #200's StateStore and its SqliteStateMap/SqliteStateSet views (not in this "
    "branch) reworked by the sqlite follow-up: a map view on a superseded generation must read "
    "the current rows plus that generation's pre-images, then its lineage diff, and scan must "
    "use one short read transaction per batch instead of one held across the generator"
)
def test_account_map_views_read_a_pinned_generation():
    """The kit's ``accounts`` checks read through ``TableBase``; the node reads through #200's views.

    When the sqlite backend lands, this drives real views: take a
    ``SqliteStateMap`` (and a DRep delegator ``SqliteStateSet``) of the
    anchor state, pin its generation, commit two later versions that
    overwrite, insert and delete account rows, then check that the view's
    point reads (``read_value``, ``existing_keys``) and its ``scan`` answer
    as before the commits, that no ``StaleVersionError`` is raised, and
    that no read transaction stays open between two batches of the scan.
    """
