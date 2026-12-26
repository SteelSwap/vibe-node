"""The in-memory table backend against full-dict semantics (Haskell's ``Data.Map`` per handle).

Each handle in Haskell's V2InMemory holds a whole map
(``newInMemoryLedgerTablesHandle``, InMemory.hs:75-103); ``implRead`` is
``restrictKeys`` (:110-119), ``implReadRange`` is ``Map.take n . snd .
Map.split start`` with ``lookupMax`` (:121-129), and ``implDuplicateWithDiffs``
is ``applyDiff`` on a copy (:131-152). These tests build random version trees,
move the base around with ``compact_to`` and close handles, and check that
every open handle answers exactly as its own full dict would.
"""

from __future__ import annotations

import gc
import weakref

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.storage.ledger_db.api import Insert, StateRef
from vibe.cardano.storage.ledger_db.diff import DELETE, apply_diff
from vibe.cardano.storage.ledger_db.v2.backend import (
    HandleAlreadyClosed,
    HandleClosedError,
    TraceLedgerTablesHandleClose,
    TraceLedgerTablesHandleCreate,
    TraceLedgerTablesHandleLeaked,
)
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs

keys = st.integers(min_value=0, max_value=40)
diffs = st.dictionaries(
    keys, st.one_of(st.integers(0, 9).map(Insert), st.just(DELETE)), max_size=8
)


def _model_range(m: dict, start, n):
    ks = sorted(k for k in m if start is None or k > start)[:n]
    out = {k: m[k] for k in ks}
    return out, (ks[-1] if ks else None)


ops = st.lists(
    st.tuples(
        st.sampled_from(["push", "dup", "compact", "close", "check"]),
        st.integers(0, 1000),
        diffs,
        st.one_of(st.none(), keys),
        st.integers(0, 12),
    ),
    min_size=1,
    max_size=40,
)


@pytest.mark.property
@settings(max_examples=150, deadline=None)
@given(st.dictionaries(keys, st.integers(0, 9), max_size=20), ops)
def test_version_tree_matches_full_maps(genesis, script):
    """Every open handle reads, range-reads and counts as its own full map."""
    events: list = []
    res = InMemoryArgs().mk_resources(events.append, None)
    root = res.create_and_populate_state_ref_from_genesis("st", genesis).tables
    handles = [(root, dict(genesis))]
    for op, pick, d, start, n in script:
        open_ = [(h, m) for h, m in handles if not h.closed]
        if not open_:
            break
        h, m = open_[pick % len(open_)]
        if op == "push":
            handles.append((h.duplicate_with_diffs("st", "st", d), apply_diff(m, d)))
        elif op == "dup":
            handles.append((h.duplicate(), m))
        elif op == "compact":
            res.compact_to(StateRef("st", h))
        elif op == "close" and len(open_) > 1:
            h.close()
        for hh, mm in handles:
            if hh.closed:
                continue
            assert hh.read("st", list(range(41))) == mm
            assert hh.tables_size == len(mm)
            assert hh.read_range("st", start, n) == _model_range(mm, start, n)
            assert dict(hh.read_all("st")) == mm
    made = sum(isinstance(e, TraceLedgerTablesHandleCreate) for e in events)
    gone = sum(isinstance(e, TraceLedgerTablesHandleClose) for e in events)
    assert made - gone == res.open_handles == sum(not h.closed for h, _ in handles)


def test_read_omits_absent_keys_and_never_copies_values():
    """``restrictKeys``: absent keys are not in the result; values are the stored objects."""
    v = b"txout-bytes"
    res = InMemoryArgs().mk_resources(lambda _e: None, None)
    h = res.create_and_populate_state_ref_from_genesis(None, {b"a": v}).tables
    h2 = h.duplicate_with_diffs(None, None, {b"b": Insert(v)})
    got = h2.read(None, [b"a", b"b", b"zz"])
    assert set(got) == {b"a", b"b"}
    assert got[b"a"] is v and got[b"b"] is v


def test_read_range_contract():
    """The last key is the largest returned, ``None`` iff nothing was returned."""
    res = InMemoryArgs().mk_resources(lambda _e: None, None)
    h = res.create_and_populate_state_ref_from_genesis(None, {1: "a", 2: "b", 3: "c"}).tables
    h = h.duplicate_with_diffs(None, None, {2: DELETE, 5: Insert("e")})
    assert h.read_range(None, None, 2) == ({1: "a", 3: "c"}, 3)
    assert h.read_range(None, 3, 10) == ({5: "e"}, 5)
    assert h.read_range(None, 5, 10) == ({}, None)
    assert h.read_range(None, None, 0) == ({}, None)


def test_closed_handle_raises_and_close_is_idempotent():
    """A read that starts on a closed handle raises; a second close is a traced no-op."""
    events: list = []
    res = InMemoryArgs().mk_resources(events.append, None)
    h = res.create_and_populate_state_ref_from_genesis(None, {1: "a"}).tables
    d = h.duplicate()
    h.close()
    h.close()
    with pytest.raises(HandleClosedError):
        h.read(None, [1])
    with pytest.raises(HandleClosedError):
        h.duplicate()
    assert d.read(None, [1]) == {1: "a"}
    assert isinstance(events[-1], HandleAlreadyClosed)
    assert sum(isinstance(e, TraceLedgerTablesHandleClose) for e in events) == 1


def test_held_handle_survives_compaction_past_it():
    """A handle on an old version stays readable after the base moved past it."""
    res = InMemoryArgs().mk_resources(lambda _e: None, None)
    old = res.create_and_populate_state_ref_from_genesis(None, {1: "a"}).tables
    cur = old
    for i in range(2, 30):
        cur = cur.duplicate_with_diffs(None, None, {i: Insert(str(i)), i - 1: DELETE})
    res.compact_to(StateRef(None, cur))
    assert old.read(None, [1, 2]) == {1: "a"}
    assert old.tables_size == 1
    assert cur.read(None, [29, 1]) == {29: "29"}
    assert cur.read_range(None, None, 10) == ({29: "29"}, 29)


def test_decode_hook():
    """``SerializeTablesWithHint``: values are decoded for the given state."""
    res = InMemoryArgs(decode=lambda st, v: (st, v)).mk_resources(lambda _e: None, None)
    h = res.create_and_populate_state_ref_from_genesis(None, {1: "a"}).tables
    assert h.read("era", [1]) == {1: ("era", "a")}
    assert h.read_range("era", None, 5) == ({1: ("era", "a")}, 1)


def test_unclosed_unreferenced_handle_pins_nothing():
    """A handle dropped without ``close`` frees its version and is traced as leaked.

    Haskell's InMemory handle is reclaimed by the GC; here the resources hold
    handles weakly (handle-style note §2.4), so nothing keeps the version or
    the inverse diffs between it and the moving root. Run with the cyclic GC
    disabled: plain reference counting must free it (no cycles).
    """
    events: list = []
    res = InMemoryArgs().mk_resources(events.append, None)
    root = res.create_and_populate_state_ref_from_genesis(None, {0: "g"}).tables
    chain = [root]
    for i in range(1, 6):
        chain.append(chain[-1].duplicate_with_diffs(None, None, {i: Insert(b"v" * 1000)}))
    forgotten = chain[2]
    version = weakref.ref(forgotten._version)
    forgotten_id = forgotten.handle_id
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        for h in (chain[0], chain[1], chain[3], chain[4]):
            h.close()
        res.compact_to(StateRef(None, chain[5]))
        del forgotten
        chain[2] = None
        assert version() is None
        assert res.open_handles == 1
    finally:
        if was_enabled:
            gc.enable()
    assert chain[5].read(None, [0, 2, 5]) == {0: "g", 2: b"v" * 1000, 5: b"v" * 1000}
    chain[5].duplicate().close()  # the next trace emits the queued leak
    assert TraceLedgerTablesHandleLeaked(forgotten_id) in events
    made = sum(isinstance(e, TraceLedgerTablesHandleCreate) for e in events)
    gone = sum(
        isinstance(e, (TraceLedgerTablesHandleClose, TraceLedgerTablesHandleLeaked))
        for e in events
    )
    assert made - gone == res.open_handles == 1


def test_resources_hold_no_table_after_its_handles_close():
    """Closing every handle of a table leaves nothing of it reachable from the resources."""
    res = InMemoryArgs().mk_resources(lambda _e: None, None)
    h = res.create_and_populate_state_ref_from_genesis(None, {1: "a"}).tables
    base_version = weakref.ref(h._version)
    h.close()
    del h
    assert base_version() is None
    res.release_resources()
    assert res.released and res.open_handles == 0
