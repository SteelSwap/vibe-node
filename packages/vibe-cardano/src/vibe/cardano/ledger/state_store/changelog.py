"""The last k versions of a store-backed map as in-memory diffs over a flushed anchor.

Behaviour to match: LedgerDB **V2**, the only flavour in the pinned tree (cardano-node
11.2.4 pins ouroboros-consensus 5.5.0.0; paths under
``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/``):

* ``V2/LedgerSeq.hs:76-125``: ``LedgerTablesHandle`` (``close``, ``duplicate``,
  ``duplicateWithDiffs``, ``read``, ``readRange``). Applying a block duplicates the
  handle and pushes the block's diffs into the copy; a duplicate keeps access to all
  the data of the original while the original may change or close.
* ``V2.hs:601-622``: ``openStateRef`` duplicates the handle of the requested state
  under read access to ``ldbOpenHandlesLock`` (``V2.hs:489-500``), so a forker
  (``openNewForkerAtTarget``/``newForker``, ``V2.hs:667-724``; ``V2/Forker.hs:114-162``)
  owns its own handle and its acquired point stays readable until it closes it.
  Pruning takes write access to the same lock.

**Version handling: decided, not yet built here.** Elder's decision 1 (2026-12-22,
docs/development/subsystems/ledger.md, "The account-map store") pins the store to V2's
handle design: each forker pins its version, as V2's duplicated handle
does. The mechanism below
(the anchor is what SQLite holds; every newer version is a ``Node`` holding only its own
diff; a flush writes the cumulative diff up to a chosen version in one transaction and
makes it the anchor; a rollback drops newer versions) is a diff-over-anchor design in
the style of the removed LedgerDB V1 (``DbChangelog``/``DiffSeq``, cited for design
provenance only at ``ouroboros-consensus@48e3c4c0d4^``: ``V1/DbChangelog.hs:265-288,
529-549, 610-620, 652-690``, ``V1/DiffSeq.hs:165-218, 314-318``,
``V1/BackingStore/API.hs:95-115``). It is kept because criterion 6 (memory) rules out
k whole copies of the large maps (docs/specs/gaps/ledger.md). Where it differs from V2's
observable behaviour, V2 wins: today a version below the anchor raises
``StaleVersionError``, whereas a V2 forker's duplicated handle keeps answering. M7.6.3's
pinned read view per forker (the UTxO tables and these maps at the same version) removes
that error, building on this module; until then nothing outside the ledger thread holds
a store version.

How a read finds "the newest diff on the ancestry" cheaply: each lineage keeps
``hist``, key -> the writes of that key still in memory as ``(depth, serial, value)``, in
write order. A write at depth ``d`` is on version ``n``'s ancestry iff ``n``'s ancestor
at depth ``d`` has that serial, and a ``Branch`` (the serials of one line of versions,
shared until a fork) answers "ancestor at depth d" by indexing. Keys not written since
the anchor (nearly all of them) cost one dict miss and one SQLite point read.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from vibe.cardano.ledger.state_store.store import StateStore

__all__ = ["DELETED", "MISSING", "Lineage", "Node", "StaleVersionError"]

_SWEEP_EVERY = 32


class _Sentinel:
    __slots__ = ("_name",)

    def __init__(self, name: str) -> None:
        self._name = name

    def __repr__(self) -> str:
        return self._name


DELETED: Final = _Sentinel("DELETED")
"""A diff entry deleting the key (``Delete`` in the removed V1's ``Diff``)."""

MISSING: Final = _Sentinel("MISSING")
"""No in-memory diff has the key: read the anchor (SQLite)."""


class StaleVersionError(RuntimeError):
    """A read or write on a version that is no longer on top of the store's anchor.

    The version is older than the last flush, on a fork that branched off below it, or
    from before a reload. V2 has no such error: a forker owns a duplicated
    ``LedgerTablesHandle`` and keeps reading its acquired point until it closes it
    (V2.hs:601-622). This error is a known divergence that M7.6.3's pinned read views
    remove (decision 1, 2026-12-22); it must never become observable. The removed
    V1's ``RewindReadFwdError`` (DbChangelog.hs:529-549 at ouroboros-consensus@48e3c4c0d4^)
    is the provenance of the current shape.
    """


class Branch:
    """The serials of one line of versions, by depth: ``serials[d - base]``."""

    __slots__ = ("base", "serials")

    def __init__(self, base: int, serials: list[int]) -> None:
        self.base = base
        self.serials = serials


class Node:
    """One version: its own diff over its parent; ``delta`` is its size minus the root's."""

    __slots__ = ("branch", "delta", "depth", "diff", "frozen", "lineage", "parent", "serial")

    def __init__(
        self, lineage: Lineage, parent: Node | None, serial: int, depth: int, delta: int
    ) -> None:
        self.lineage = lineage
        self.parent = parent
        self.serial = serial
        self.depth = depth
        self.delta = delta
        self.diff: dict[bytes, Any] = {}
        self.frozen = False
        self.branch: Branch


class Lineage:
    """All in-memory versions of one map (or one owner's set) over one SQLite anchor.

    ``owner`` is ``b""`` for a whole-table map and the owner key for a delegator set.
    ``fresh`` means the base is empty, not the SQLite rows (a set created empty, e.g.
    for a newly registered pool), until its first flush replaces the rows.
    """

    __slots__ = (
        "anchor",
        "flushed_delta",
        "flushes",
        "fresh",
        "hist",
        "owner",
        "root_count",
        "stamp",
        "store",
        "table",
    )

    def __init__(self, store: StateStore, table: Any, owner: bytes, *, fresh: bool) -> None:
        self.store = store
        self.table = table
        self.owner = owner
        self.fresh = fresh
        self.stamp = store.stamp(table.name, owner)
        self.root_count: int | None = 0 if fresh else None
        self.flushed_delta = 0  # the ``delta`` of what SQLite holds (the last flushed version)
        self.flushes = 0
        self.hist: dict[bytes, list[tuple[int, int, Any]]] = {}
        root = Node(self, None, store.next_serial(), 0, 0)
        root.branch = Branch(0, [root.serial])
        self.anchor = root

    # -- validity ------------------------------------------------------------------------

    def check(self, n: Node) -> None:
        """Raise ``StaleVersionError`` unless ``n`` descends from the current anchor."""
        st = self.store.stamp(self.table.name, self.owner)
        if st != self.stamp and not (self.fresh and st[0] == self.stamp[0]):
            raise StaleVersionError(f"{self.table.name}: the store moved on (flush or reload)")
        a = self.anchor
        b = n.branch
        i = a.depth - b.base
        if n.depth < a.depth or i < 0 or i >= len(b.serials) or b.serials[i] != a.serial:
            raise StaleVersionError(f"{self.table.name}: version is not above the flushed anchor")

    # -- reads ---------------------------------------------------------------------------

    def lookup(self, n: Node, kb: bytes) -> Any:
        """The value ``n`` sees in memory: a value, ``DELETED``, or ``MISSING`` (read SQLite)."""
        with self.store._lock:
            self.check(n)
            ents = self.hist.get(kb)
            if ents is not None:
                b = n.branch
                base = b.base
                serials = b.serials
                nd = n.depth
                for i in range(len(ents) - 1, -1, -1):
                    depth, serial, value = ents[i]
                    if base <= depth <= nd and serials[depth - base] == serial:
                        return value
            return DELETED if self.fresh else MISSING

    def lookup_many(self, n: Node, kbs: list[bytes]) -> list[Any]:
        """``lookup`` of each key, with one validity check."""
        with self.store._lock:
            self.check(n)
            hist = self.hist
            b = n.branch
            base = b.base
            serials = b.serials
            nd = n.depth
            miss = DELETED if self.fresh else MISSING
            out: list[Any] = []
            for kb in kbs:
                ents = hist.get(kb)
                v = miss
                if ents is not None:
                    for i in range(len(ents) - 1, -1, -1):
                        depth, serial, value = ents[i]
                        if base <= depth <= nd and serials[depth - base] == serial:
                            v = value
                            break
                out.append(v)
            return out

    def cumulative(self, n: Node) -> dict[bytes, Any]:
        """The removed V1's ``cumulativeDiff``: every key changed from the anchor (inclusive) up to ``n``."""
        with self.store._lock:
            self.check(n)
            out: dict[bytes, Any] = {}
            x: Node | None = n
            while True:
                assert x is not None
                for k, v in x.diff.items():
                    if k not in out:
                        out[k] = v
                if x is self.anchor:
                    return out
                x = x.parent
                if x is None:
                    raise StaleVersionError(f"{self.table.name}: version lost its ancestry")

    # -- new versions and writes ---------------------------------------------------------

    def child(self, p: Node) -> Node:
        """A new, writable version on top of ``p``; ``p`` becomes read-only."""
        with self.store._lock:
            self.check(p)
            p.frozen = True
            c = Node(self, p, self.store.next_serial(), p.depth + 1, p.delta)
            b = p.branch
            if b.base + len(b.serials) - 1 == p.depth:
                b.serials.append(c.serial)
                c.branch = b
            else:  # p already has a child on its branch: fork, copying the ancestry from the anchor
                a = self.anchor.depth
                c.branch = Branch(a, [*b.serials[a - b.base : p.depth - b.base + 1], c.serial])
            return c

    def write(self, n: Node, kb: bytes, value: Any, present_before: bool) -> None:
        """Record ``value`` (or ``DELETED``) for ``kb`` in ``n``'s diff."""
        with self.store._lock:
            if n.frozen:
                raise RuntimeError("write to a version that already has a newer version")
            if value is DELETED:
                if not present_before:
                    return  # Map.delete / Set.delete of a missing key: no change
                n.delta -= 1
            elif not present_before:
                n.delta += 1
            n.diff[kb] = value
            e = (n.depth, n.serial, value)
            ents = self.hist.get(kb)
            if ents is None:
                self.hist[kb] = [e]
            elif ents[-1][1] == n.serial:
                ents[-1] = e
            else:
                ents.append(e)

    # -- flush ---------------------------------------------------------------------------

    def advance_anchor(
        self, f: Node, flushed: Iterable[bytes], new_stamp: tuple[int, int]
    ) -> None:
        """After a committed flush of ``f``: ``f`` is the anchor, older diffs are dropped.

        ``flushed`` are the keys written (their in-memory history up to ``f`` is now in
        SQLite). Writes left behind by abandoned forks below ``f`` are swept every
        ``_SWEEP_EVERY`` flushes; until then they are unreachable, not wrong.
        """
        self.anchor = f
        self.flushed_delta = f.delta
        f.parent = None
        f.diff = {}
        b = f.branch
        cut = f.depth - b.base
        if cut > 0:
            del b.serials[:cut]
            b.base = f.depth
        self.flushes += 1
        hist = self.hist
        keys = list(hist) if self.flushes % _SWEEP_EVERY == 0 else flushed
        d = f.depth
        for kb in keys:
            ents = hist.get(kb)
            if ents is None:
                continue
            keep = [e for e in ents if e[0] > d]
            if keep:
                hist[kb] = keep
            else:
                del hist[kb]
        self.fresh = False
        self.stamp = new_stamp

    def size(self, n: Node) -> int:
        with self.store._lock:
            self.check(n)
            if self.root_count is None:
                self.root_count = (
                    self.store.count_rows(self.table, self.owner) - self.flushed_delta
                )
            return self.root_count + n.delta
