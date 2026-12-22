"""The large ledger-state maps behind one storage interface: ``StateMap``.

Haskell keeps every map of the ledger state as a persistent ``Data.Map.Strict.Map``
inside ``NewEpochState``. Four of them grow with the number of stake credentials
(mainnet: about 1.3 million): the accounts (``ConwayAccounts``/``ShelleyAccounts``),
the instant stake (``ConwayInstantStake``/``ShelleyInstantStake``), the DReps
(``VState``'s ``vsDReps``, with each DRep's delegator set) and, before Conway, the
pointer map. Elder's decision A3 (VNODE-18) puts these in a disk-backed store
(``vibe.cardano.ledger.state_store``, stdlib ``sqlite3``). This module is the interface
the store implements, so it is dropped in without changing the record classes or their
CBOR:

* every ``collections.abc.MutableMapping`` operation (point reads and writes);
* ``ordered_items``: a scan in ascending Haskell ``Ord`` of the keys, which is what
  ``encodeMap`` writes and what the epoch boundary walks;
* ``apply_delta``: one batch of inserts and deletes, the shape of a block's (or an
  epoch boundary's) certificate changes;
* ``copy``: an independent version, for the pure Haskell-style updates
  (``addAccountState`` and friends return a new map and leave the old one alone).

``InMemoryStateMap`` is the in-memory implementation: a ``dict`` that knows its key
order. It does not share structure between versions (``copy`` is O(n)), so it is for
tests, goldens and a single live state. ``vibe.cardano.ledger.state_store`` is the
disk-backed one (VNODE-18): stdlib ``sqlite3`` under in-memory diffs for the last k
versions.

Two delegator sets grow with the credentials too: each pool's ``spsDelegators``
(``StakePoolState``) and each DRep's ``drepDelegs`` (``DRepState``). Their records keep
the ``Set`` field Haskell has; the store puts a ``StateSet`` there, a ``Set`` that adds
the scan in ``Ord`` and a pure ``with_delta``. ``set_with_delta`` updates either kind.
The stake distribution computed at the epoch boundary (``ActiveStake``,
``SnapShot``, ``PoolDistr``) is not a ``StateMap``: it stays a plain in-memory value.

Haskell: the maps are ``Data.Map.Strict.Map`` (containers); the ledger fields are
``caStates`` (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/State/Account.hs:158-162),
``cisCredentialStake`` (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/State/Stake.hs:45-48),
``vsDReps`` (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/State/VState.hs:56-60),
``saStates``/``saPtrs`` (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/State/Account.hs:96-101)
and ``sisCredentialStake``/``sisPtrStake`` (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/State/Stake.hs:57-62).
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable, Iterable, Iterator, Mapping, MutableMapping, Set
from typing import Any

__haskell_api__ = "Data.Map.Strict"

__all__ = ["InMemoryStateMap", "StateMap", "StateSet", "as_state_map", "set_with_delta"]


class StateMap[K, V](MutableMapping[K, V]):
    """A large ledger-state map: ``MutableMapping`` plus the bulk operations a store needs.

    ``key_order`` maps a key to a sort key that orders keys as Haskell's ``Ord`` does
    (for credentials, ``state_codec.cred_ord``). Equality is by contents, as for a
    ``Mapping``, so records holding a ``StateMap`` compare like records holding a ``Map``.
    """

    __slots__ = ()

    @property
    @abstractmethod
    def key_order(self) -> Callable[[K], Any]:
        """The sort key giving Haskell's ``Ord`` on keys."""

    @abstractmethod
    def ordered_items(self) -> Iterator[tuple[K, V]]:
        """Every entry in ascending ``key_order`` (``Map.toAscList``)."""

    @abstractmethod
    def apply_delta(self, delta: Mapping[K, V | None]) -> None:
        """Apply one batch in place: a value inserts or replaces, ``None`` deletes.

        Deleting a missing key is a no-op, as ``Map.delete`` is.
        """

    @abstractmethod
    def copy(self) -> StateMap[K, V]:
        """An independent map with the same entries (the next version)."""


class InMemoryStateMap[K, V](dict[K, V], StateMap[K, V]):  # type: ignore[misc]
    """The in-memory default: a ``dict`` with its key order. No structure sharing."""

    __slots__ = ("_key_order",)

    def __init__(
        self,
        key_order: Callable[[K], Any],
        entries: Mapping[K, V] | Iterable[tuple[K, V]] = (),
    ) -> None:
        dict.__init__(self, entries)
        self._key_order = key_order

    @property
    def key_order(self) -> Callable[[K], Any]:
        return self._key_order

    def ordered_items(self) -> Iterator[tuple[K, V]]:
        order = self._key_order
        return iter(sorted(dict.items(self), key=lambda kv: order(kv[0])))

    def apply_delta(self, delta: Mapping[K, V | None]) -> None:
        for k, v in delta.items():
            if v is None:
                dict.pop(self, k, None)
            else:
                dict.__setitem__(self, k, v)

    def copy(self) -> InMemoryStateMap[K, V]:
        return InMemoryStateMap(self._key_order, self)

    def __repr__(self) -> str:
        return f"InMemoryStateMap({dict.__repr__(self)})"

    def __reduce__(self) -> tuple[Any, ...]:
        return (InMemoryStateMap, (self._key_order, dict(self)))


def as_state_map[K, V](
    m: Mapping[K, V] | Iterable[tuple[K, V]], key_order: Callable[[K], Any]
) -> StateMap[K, V]:
    """``m`` itself if it is already a ``StateMap``, else an ``InMemoryStateMap`` of it."""
    if isinstance(m, StateMap):
        return m
    return InMemoryStateMap(key_order, m)


class StateSet[A](Set[A]):
    """A large ledger-state set (a delegator set): ``Set`` plus the bulk operations a store needs.

    Immutable, as Haskell's ``Data.Set.Set``: ``with_delta`` returns the next version.
    Set algebra (``|``, ``&``, ``-``) gives a plain ``frozenset``.
    """

    __slots__ = ()

    @property
    @abstractmethod
    def key_order(self) -> Callable[[A], Any]:
        """The sort key giving Haskell's ``Ord`` on elements."""

    @abstractmethod
    def ordered(self) -> Iterator[A]:
        """Every element in ascending ``key_order`` (``Set.toAscList``)."""

    @abstractmethod
    def with_delta(self, delta: Mapping[A, bool]) -> StateSet[A]:
        """A new set with ``delta`` applied: ``True`` inserts, ``False`` deletes (``Set.insert``/``delete``)."""

    @classmethod
    def _from_iterable(cls, it: Iterable[A]) -> frozenset[A]:  # type: ignore[override]
        return frozenset(it)

    def __hash__(self) -> int:
        return self._hash()


def set_with_delta[A](s: Set[A], delta: Mapping[A, bool]) -> Set[A]:
    """``s`` with ``delta`` applied (``True`` inserts, ``False`` deletes); ``s`` is unchanged.

    A ``StateSet`` stays in its store (``with_delta``); any other ``Set`` becomes a
    ``frozenset``, which is what the decoders build in memory.
    """
    if isinstance(s, StateSet):
        return s.with_delta(delta)
    out = set(s)
    for x, present in delta.items():
        if present:
            out.add(x)
        else:
            out.discard(x)
    return frozenset(out)
