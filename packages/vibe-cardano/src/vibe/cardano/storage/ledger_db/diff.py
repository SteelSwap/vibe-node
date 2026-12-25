"""Table diffs: ``Diff k v``, a map from keys to ``Insert v`` / ``Delete``.

Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Tables/Diff.hs,
pin ``release-ouroboros-consensus-5.5.0.0``; line numbers below refer to that file).

A diff is a plain ``Mapping[K, Insert | Delete]`` (the contract's
:data:`~vibe.cardano.storage.ledger_db.api.Diff`), so the functions here take
and return dicts. The ``Semigroup`` is :func:`diff_append` (right-biased per
key, ``Diff.hs:76-91``) and ``mempty`` is the empty dict. Haskell's ``Ord k``
becomes "hashable", because a Python dict needs no order; callers that need
key order (range reads) sort themselves.

The ``Functor`` instance, ``filterWithKeyOnly``, ``foldMapDelta`` and
``traverseDeltaWithKey_`` are not ported: no LedgerDB code path uses them.
"""

from __future__ import annotations

from collections.abc import Hashable, Iterable, Mapping
from collections.abc import Set as AbstractSet

from vibe.cardano.storage.ledger_db.api import Delete, Delta, Insert

__all__ = [
    "DELETE",
    "apply_diff",
    "apply_diff_for_keys",
    "diff",
    "diff_append",
    "from_list",
    "from_list_deletes",
    "from_list_inserts",
    "from_map_deletes",
    "from_map_inserts",
    "from_set_deletes",
    "keys_set",
    "null",
    "num_deletes",
    "num_inserts",
    "size",
]

DELETE = Delete()
"""The one ``Delete`` value (``Delete`` has no fields, so every diff can share it)."""


def diff[K: Hashable, V](m1: Mapping[K, V], m2: Mapping[K, V]) -> dict[K, Delta]:
    """The diff that turns ``m1`` into ``m2``.

    Keys only in ``m1`` become ``Delete``, keys only in ``m2`` ``Insert``, and
    keys in both ``Insert`` of the new value when the values differ.

    Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.diff`` (Diff.hs:104-116).
    """
    out: dict[K, Delta] = {k: DELETE for k in m1 if k not in m2}
    for k, v2 in m2.items():
        if k not in m1:
            out[k] = Insert(v2)
        elif m1[k] != v2:
            out[k] = Insert(v2)
    return out


def from_map_inserts[K, V](m: Mapping[K, V]) -> dict[K, Delta]:
    """Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.fromMapInserts`` (Diff.hs:121-122)."""
    return {k: Insert(v) for k, v in m.items()}


def from_map_deletes[K, V](m: Mapping[K, V]) -> dict[K, Delta]:
    """Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.fromMapDeletes`` (Diff.hs:124-125)."""
    return dict.fromkeys(m, DELETE)


def from_set_deletes[K](ks: Iterable[K]) -> dict[K, Delta]:
    """Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.fromSetDeletes`` (Diff.hs:127-128)."""
    return dict.fromkeys(ks, DELETE)


def from_list[K](kvs: Iterable[tuple[K, Delta]]) -> dict[K, Delta]:
    """Later entries win, as ``Map.fromList``. Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.fromList`` (Diff.hs:130-131)."""
    return dict(kvs)


def from_list_inserts[K, V](kvs: Iterable[tuple[K, V]]) -> dict[K, Delta]:
    """Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.fromListInserts`` (Diff.hs:133-134)."""
    return {k: Insert(v) for k, v in kvs}


def from_list_deletes[K, V](kvs: Iterable[tuple[K, V]]) -> dict[K, Delta]:
    """Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.fromListDeletes`` (Diff.hs:136-137)."""
    return {k: DELETE for k, _ in kvs}


def keys_set[K](d: Mapping[K, Delta]) -> AbstractSet[K]:
    """Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.keysSet`` (Diff.hs:97-98)."""
    return d.keys()


def null(d: Mapping[object, Delta]) -> bool:
    """Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.null`` (Diff.hs:143-144)."""
    return not d


def size(d: Mapping[object, Delta]) -> int:
    """Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.size`` (Diff.hs:146-147)."""
    return len(d)


def num_inserts(d: Mapping[object, Delta]) -> int:
    """Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.numInserts`` (Diff.hs:149-153)."""
    return sum(1 for v in d.values() if isinstance(v, Insert))


def num_deletes(d: Mapping[object, Delta]) -> int:
    """Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.numDeletes`` (Diff.hs:155-159)."""
    return sum(1 for v in d.values() if not isinstance(v, Insert))


def diff_append[K](d1: Mapping[K, Delta], d2: Mapping[K, Delta]) -> dict[K, Delta]:
    """``d1 <> d2``: the union, ``d2`` winning on a shared key (``Delta`` is right-biased).

    Haskell: ``instance Semigroup (Diff k v)`` and ``instance Semigroup (Delta v)`` (Diff.hs:76-91).
    """
    out = dict(d1)
    out.update(d2)
    return out


def apply_diff[K, V](m: Mapping[K, V], d: Mapping[K, Delta]) -> dict[K, V]:
    """Apply ``d`` to ``m``: ``Insert`` sets the value, ``Delete`` removes the key if present.

    Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.applyDiff`` (Diff.hs:165-184).
    """
    out = dict(m)
    for k, delta in d.items():
        if isinstance(delta, Insert):
            out[k] = delta.value
        else:
            out.pop(k, None)
    return out


def apply_diff_for_keys[K, V](
    m: Mapping[K, V], ks: AbstractSet[K], d: Mapping[K, Delta]
) -> dict[K, V]:
    """Apply only the part of ``d`` whose keys are in ``m`` or in ``ks``.

    Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.applyDiffForKeys`` (Diff.hs:186-195).
    """
    return apply_diff(m, {k: v for k, v in d.items() if k in m or k in ks})
