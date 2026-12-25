"""Diff algebra: port of ``Test.Consensus.Ledger.Tables.Diff``.

Haskell: vendor/ouroboros-consensus/ouroboros-consensus/test/consensus-test/Test/Consensus/Ledger/Tables/Diff.hs
(``prop_diffThenApply``, ``prop_applyMempty``, ``prop_applySum``,
``prop_applyDiffNumInsertsDeletes``, ``prop_applyDiffNumInsertsDeletesExact``
and the ``semigroupLaws`` / ``monoidLaws`` of ``quickcheck-classes``), with
``K = Int`` and ``V = Char`` as there.
"""

from __future__ import annotations

from functools import reduce

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from vibe.cardano.storage.ledger_db.api import Delete, Insert
from vibe.cardano.storage.ledger_db.diff import (
    DELETE,
    apply_diff,
    apply_diff_for_keys,
    diff,
    diff_append,
    from_list_deletes,
    from_map_deletes,
    from_map_inserts,
    from_set_deletes,
    num_deletes,
    num_inserts,
)

pytestmark = pytest.mark.property

keys = st.integers(min_value=-50, max_value=50)
values = st.characters(codec="ascii")
maps = st.dictionaries(keys, values, max_size=30)
deltas = st.one_of(values.map(Insert), st.just(DELETE))
diffs = st.dictionaries(keys, deltas, max_size=30)


@given(maps, maps)
def test_diff_then_apply(x, y):
    """``prop_diffThenApply``: ``applyDiff x (diff x y) == y``."""
    assert apply_diff(x, diff(x, y)) == y


@given(maps)
def test_apply_mempty(x):
    """``prop_applyMempty``."""
    assert apply_diff(x, {}) == x


@given(maps, st.lists(diffs, max_size=6))
def test_apply_sum(x, ds):
    """``prop_applySum``: applying one by one equals applying the ``mconcat``."""
    one_by_one = reduce(apply_diff, ds, x)
    assert one_by_one == apply_diff(x, reduce(diff_append, ds, {}))


@given(maps, maps)
def test_apply_diff_num_inserts_deletes_exact(m1, m2):
    """``prop_applyDiffNumInsertsDeletesExact`` (disjoint key sets)."""
    assume(not (m1.keys() & m2.keys()))
    d = diff(m1, m2)
    assert len(apply_diff(m1, d)) == len(m1) + num_inserts(d) - num_deletes(d)


@given(maps, diffs)
def test_apply_diff_num_inserts_deletes(m, d):
    """``prop_applyDiffNumInsertsDeletes``: the size moves within the counts."""
    n2 = len(apply_diff(m, d))
    assert len(m) - num_deletes(d) <= n2 <= len(m) + num_inserts(d)


@given(diffs, diffs, diffs)
def test_semigroup_associative(a, b, c):
    """``semigroupLaws``: associativity."""
    assert diff_append(diff_append(a, b), c) == diff_append(a, diff_append(b, c))


@given(diffs)
def test_monoid_identity(a):
    """``monoidLaws``: left and right identity, ``mconcat``."""
    assert diff_append({}, a) == a
    assert diff_append(a, {}) == a
    assert reduce(diff_append, [a, a], {}) == diff_append(a, a)


@given(diffs, diffs)
def test_delta_right_biased(a, b):
    """``instance Semigroup (Delta v)``: the later delta wins on a shared key."""
    ab = diff_append(a, b)
    for k, v in b.items():
        assert ab[k] == v


def test_constructors_and_for_keys():
    """``fromMapInserts``, ``fromMapDeletes``, ``fromSetDeletes``, ``applyDiffForKeys``."""
    assert from_map_inserts({1: "a"}) == {1: Insert("a")}
    assert from_map_deletes({1: "a"}) == {1: Delete()}
    assert from_set_deletes({2}) == {2: Delete()}
    assert from_list_deletes([(3, "c")]) == {3: Delete()}
    m = {1: "a", 2: "b"}
    d = {1: DELETE, 3: Insert("c"), 4: Insert("d")}
    assert apply_diff_for_keys(m, {3}, d) == {2: "b", 3: "c"}
