"""``StateMap`` and ``StateSet`` views of one version of a store-backed table.

A view is a ``Node`` (one version, ``changelog``) plus its table. The records of the
ledger state hold views exactly where they held ``dict``s and ``frozenset``s; their
field names, equality and CBOR do not change. ``copy`` (maps) and ``with_delta``
(sets) open the next version, which is how the records' pure updates
(``addAccountState``, ``Set.insert``) map onto the store.
"""

from __future__ import annotations

from collections.abc import Callable, ItemsView, Iterator, KeysView, Mapping, ValuesView
from typing import TYPE_CHECKING, Any

from vibe.cardano.ledger.core.state.state_map import StateMap, StateSet
from vibe.cardano.ledger.state_store.changelog import DELETED, MISSING, Node

if TYPE_CHECKING:
    from vibe.cardano.ledger.state_store.rows import MapTable, SetTable

__all__ = ["SqliteStateMap", "SqliteStateSet"]


class _Items(ItemsView):  # type: ignore[type-arg]
    __slots__ = ()

    def __iter__(self) -> Iterator[tuple[Any, Any]]:
        return self._mapping.ordered_items()  # type: ignore[attr-defined, no-any-return]


class _Values(ValuesView):  # type: ignore[type-arg]
    __slots__ = ()

    def __iter__(self) -> Iterator[Any]:
        return (v for _k, v in self._mapping.ordered_items())  # type: ignore[attr-defined]


class SqliteStateMap[K, V](StateMap[K, V]):
    """One version of a ``MapTable``: reads see this version, writes make a new diff entry.

    Iteration (``keys``, ``items``, ``values``, ``ordered_items``) is in Haskell
    ``Ord``, streamed from SQLite and merged with the in-memory diffs.
    """

    __slots__ = ("_node", "_table")

    def __init__(self, node: Node, table: MapTable) -> None:
        self._node = node
        self._table = table

    @property
    def key_order(self) -> Callable[[K], Any]:
        return self._table.key_order

    @property
    def node(self) -> Node:
        return self._node

    @property
    def table(self) -> MapTable:
        return self._table

    def _read(self, kb: bytes) -> Any:
        n = self._node
        store = n.lineage.store
        with store._lock:  # the diff lookup and the anchor read see the same anchor
            v = n.lineage.lookup(n, kb)
            if v is MISSING:
                v = store.read_value(self._table, kb)
        return v

    def __getitem__(self, k: K) -> V:
        v = self._read(self._table.key_blob(k))
        if v is DELETED:
            raise KeyError(k)
        return v  # type: ignore[no-any-return]

    def get(self, k: K, default: Any = None) -> Any:  # type: ignore[override]
        try:
            kb = self._table.key_blob(k)
        except AttributeError, TypeError:
            return default
        v = self._read(kb)
        return default if v is DELETED else v

    def __contains__(self, k: object) -> bool:
        try:
            kb = self._table.key_blob(k)
        except AttributeError, TypeError:
            return False
        return self._read(kb) is not DELETED

    def __len__(self) -> int:
        n = self._node
        return n.lineage.size(n)

    def __iter__(self) -> Iterator[K]:
        return (k for k, _v in self.ordered_items())

    def keys(self) -> KeysView[K]:
        return KeysView(self)

    def items(self) -> ItemsView[K, V]:
        return _Items(self)

    def values(self) -> ValuesView[V]:
        return _Values(self)

    def ordered_items(self) -> Iterator[tuple[K, V]]:
        n = self._node
        blob_key = self._table.blob_key
        return ((blob_key(kb), v) for kb, v in n.lineage.store.scan(n))

    def _writable(self) -> Node:
        n = self._node
        if n.frozen:
            n = n.lineage.child(n)
            self._node = n
        else:
            n.lineage.check(n)
        return n

    def _put(self, n: Node, kb: bytes, value: Any) -> None:
        old = n.lineage.lookup(n, kb)
        if old is MISSING:
            present = n.lineage.store.has_key(self._table, kb)
        else:
            present = old is not DELETED
        n.lineage.write(n, kb, value, present)

    def __setitem__(self, k: K, v: V) -> None:
        if v is None:
            raise TypeError("a StateMap value cannot be None (None deletes in apply_delta)")
        kb = self._table.key_blob(k)
        with self._node.lineage.store._lock:
            self._put(self._writable(), kb, v)

    def __delitem__(self, k: K) -> None:
        try:
            kb = self._table.key_blob(k)
        except AttributeError, TypeError:
            raise KeyError(k) from None
        with self._node.lineage.store._lock:
            if self._read(kb) is DELETED:
                raise KeyError(k)
            self._put(self._writable(), kb, DELETED)

    def apply_delta(self, delta: Mapping[K, V | None]) -> None:
        key_blob = self._table.key_blob
        items = [(key_blob(k), DELETED if v is None else v) for k, v in delta.items()]
        with self._node.lineage.store._lock:
            n = self._writable()
            lin = n.lineage
            olds = lin.lookup_many(n, [kb for kb, _v in items])
            unknown = [kb for (kb, _v), o in zip(items, olds, strict=True) if o is MISSING]
            on_disk = lin.store.existing_keys(self._table, unknown) if unknown else set()
            for (kb, v), o in zip(items, olds, strict=True):
                lin.write(n, kb, v, (kb in on_disk) if o is MISSING else (o is not DELETED))

    def copy(self) -> SqliteStateMap[K, V]:
        n = self._node
        return SqliteStateMap(n.lineage.child(n), self._table)

    def __repr__(self) -> str:
        n = self._node
        return f"SqliteStateMap({self._table.name}, depth={n.depth}, serial={n.serial})"

    def __reduce__(self) -> Any:
        raise TypeError("a store-backed StateMap cannot be pickled; encode the ledger state")


class SqliteStateSet[A](StateSet[A]):
    """One version of one owner's delegator set (a ``SetTable`` row range)."""

    __slots__ = ("_node", "_table")

    def __init__(self, node: Node, table: SetTable) -> None:
        self._node = node
        self._table = table

    @property
    def key_order(self) -> Callable[[A], Any]:
        return self._table.key_order

    @property
    def node(self) -> Node:
        return self._node

    @property
    def table(self) -> SetTable:
        return self._table

    @property
    def owner(self) -> bytes:
        return self._node.lineage.owner

    def _has(self, n: Node, mb: bytes) -> bool:
        with n.lineage.store._lock:  # the diff lookup and the anchor read see the same anchor
            v = n.lineage.lookup(n, mb)
            if v is MISSING:
                return n.lineage.store.has_member(self._table, n.lineage.owner, mb)
        return v is not DELETED

    def __contains__(self, x: object) -> bool:
        try:
            mb = self._table.member_blob(x)
        except AttributeError, TypeError:
            return False
        return self._has(self._node, mb)

    def __len__(self) -> int:
        n = self._node
        return n.lineage.size(n)

    def __iter__(self) -> Iterator[A]:
        return self.ordered()

    def ordered(self) -> Iterator[A]:
        n = self._node
        blob_member = self._table.blob_member
        return (blob_member(mb) for mb, _v in n.lineage.store.scan(n))

    def with_delta(self, delta: Mapping[A, bool]) -> SqliteStateSet[A]:
        n = self._node
        lin = n.lineage
        member_blob = self._table.member_blob
        items = [(member_blob(x), True if present else DELETED) for x, present in delta.items()]
        with lin.store._lock:
            c = lin.child(n)
            olds = lin.lookup_many(c, [mb for mb, _v in items])
            unknown = [mb for (mb, _v), o in zip(items, olds, strict=True) if o is MISSING]
            on_disk = (
                lin.store.existing_members(self._table, lin.owner, unknown) if unknown else set()
            )
            for (mb, v), o in zip(items, olds, strict=True):
                lin.write(c, mb, v, (mb in on_disk) if o is MISSING else (o is not DELETED))
        return SqliteStateSet(c, self._table)

    def __repr__(self) -> str:
        n = self._node
        return (
            f"SqliteStateSet({self._table.name}, owner={n.lineage.owner.hex()}, depth={n.depth})"
        )

    def __reduce__(self) -> Any:
        raise TypeError("a store-backed StateSet cannot be pickled; encode the ledger state")
