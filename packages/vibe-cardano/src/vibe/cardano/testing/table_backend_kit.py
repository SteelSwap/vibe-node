"""Conformance kit for the V2 store seam: checks every ``TableBackend`` and ``PinRegistry`` must pass.

The seam (:mod:`vibe.cardano.storage.ledger_db.v2.backend`) states rules that
no type checker can see. This kit turns them into reusable checks. Every
check is **generic over a table group**: a :class:`TableGroup` names the
tables and their key kind (a plain map, or a set whose rows are composite
``owner || member`` keys with value ``b""``) and which of them the commit's
overlay carries (the UTxO) rather than the anchor state (#200's account maps
and delegator sets). :data:`LEDGER_TABLES` is the node's store (UTxO,
accounts, pool delegators); :data:`ACCOUNT_TABLES` is the account-map and
delegator-set group VNODE-597 runs the kit over, unchanged, with VNODE-597's shared
registry.

**Backend checks**, run against any backend through a
:class:`TableBackendHarness`:

* :func:`check_one_label_atomicity`: one commit is one transaction. A crash
  after any number of the commit's writes leaves, after a restart, either
  every table of the previous version with its label and groups, or every
  table of the new one, never a mix.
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
* :func:`check_pin_during_commit`: a pin attempted while a commit is in
  flight (after its capture and before its ``COMMIT``, and after ``COMMIT``
  but before its bookkeeping), from another thread or from the committing
  thread, with no other pin, with the last other pin closing inside the
  same window, or with another pin kept, reads the base exactly as
  committed, both inside the window and after the commit returns (or is
  refused, if it landed after the bookkeeping); with another pin kept it
  is accepted. This is the race the storage lane's review of the pin-registry fold reproduced; the
  seam's :class:`~vibe.cardano.storage.ledger_db.v2.backend.PinRegistry`
  answers it with unconditional capture and the in-flight drop rule, and
  no pin waits for the commit.
* :func:`check_reads_do_not_tear`: a whole commit lands between a read's row
  fetch and its pre-image lookup, for every read and every table; the
  answer is the pinned version's.
* :func:`check_no_read_txn_outlives_call`: every ``TableBase`` read
  (``get_many``, ``range_after``, ``iter_all``) ends all its read
  transactions before it returns (``iter_all``: before each batch is
  yielded), and each of them reads the label first. The rule is scoped to
  these reads; #200's ``StateStore.scan()`` is the seam's stated exception.
* :func:`check_skipped_folds_then_crash` and
  :func:`check_skipped_folds_change_no_answer`: ``try_commit`` skips, writing
  nothing, while the store is busy, for several folds with an advancing
  anchor; a crash at every write of the catch-up fold recovers to the last
  committed label, and replaying the catch-up from it on the restarted
  backend reaches the anchor's version; and the answers above the seam (the
  committed base plus the overlays not yet folded) never change with
  skipped folds.

**Registry checks**, run against any ``PinRegistry`` factory (a callable
with no arguments):

* :func:`check_registry_contract`: three outcomes per key (missing =
  unchanged; ``ABSENT`` = inserted since the pin; bytes = the value at the
  pin), the oldest pre-image winning across many commits, set rows present
  or ``ABSENT``, ``merge_range`` over key windows and set-owner
  :class:`~vibe.cardano.storage.ledger_db.v2.backend.Prefix` ranges, and
  every pre-image but the newest commit's released once the pins close
  (and that one dropped by the next capture).
* :func:`check_registry_seen_gen_stable`: the tearing interleaving at the
  registry: the answer for ``(pin_gen, seen_gen)`` is the same before and
  after a later commit is captured.
* :func:`check_registry_keeps_in_flight_capture`: the race at the
  registry: a commit captures with no pin open, or its last older pin
  closes before its bookkeeping, and then a pin on its base arrives; the
  pin still gets that commit's pre-images. A registry that captures
  conditionally, or drops the newest captured generation on release,
  fails it.
* :func:`check_registry_prefix_collision`: two set owners where one is a
  byte prefix of the other, length-prefixed; neither owner's ranges or
  pre-images take in the other's rows. :func:`check_owner_encoding` is the
  caller-side requirement (fixed-length or length-prefixed owners), which
  raw concatenation fails.
* :func:`check_registry_typed_values`: the registry is generic over the
  row value (``PinRegistry[V]``): typed row tuples with a nullable column,
  as #200's map tables hold, come back from ``pre_images`` and
  ``merge_range`` as the very objects captured, never encoded or copied.
  The other checks model values as ``bytes``, as the UTxO and the set
  tables store them.

**Handle checks** (M7.6.9d), run against any LedgerDB backend's
``Resources`` with the in-memory backend
(:mod:`~vibe.cardano.storage.ledger_db.v2.in_memory`, Haskell's V2InMemory)
as the reference: :func:`check_handles_against_reference` drives both with
one random script of genesis, ``duplicate``, ``duplicate_with_diffs``,
``compact_to`` (some while the store is held busy), ``close`` and handles
dropped without a close, and after every step every open handle of the
subject answers ``read``, ``read_range`` (from every start, several counts),
``read_all`` and ``tables_size`` exactly as its reference twin, and the open
handle counts agree. :func:`check_held_handle_survives_folds`: a handle held
while the anchor moves past it through many folds keeps its answers.
:func:`run_handle_kit` runs them over several seeds.

The harness for the in-memory reference store is :class:`ReferenceHarness`.
The sqlite UTxO backend's is
:class:`~vibe.cardano.testing.sqlite_backend_harness.SqliteHarness`: crash
injection by failing the n-th statement on the writer connection, restart by
opening a new ``StateStore`` on the same file, the read-transaction log from
``set_trace_callback`` on the pooled readers, the commit hooks around its
``BEGIN IMMEDIATE`` and ``COMMIT``, a read hook between its row fetch and
its pre-image lookup, a busy section that holds the store lock, and the
pre-image rows its registry holds beyond the newest commit's.

Limits of the model, which the sqlite harness must cover with the real
objects:

* **Account rows.** The kit reads every table through
  :class:`~vibe.cardano.storage.ledger_db.v2.backend.TableBase`. The node
  reads its account maps through PR #200's ``SqliteStateMap`` and
  ``SqliteStateSet`` views, so for them these checks are a model of the
  rule the views must follow (the seam's ``TableBackend`` docstring), not a
  test of the views. The test module carries a skipped check for the real
  views.
* **Groups.** A group is a name in the label's ``meta`` row here: the kit
  checks that the anchor's group list commits with the label, not M7.4.4c's
  retirement of unnamed groups or its ``REAP_ROWS`` reaping inside the same
  flush.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86)
has no store layer and no such kit; the pinned-read checks are the property
Haskell's InMemory handle has by construction
(``newInMemoryLedgerTablesHandle`` closes over the tables: a held handle's
``Data.Map`` never changes, ``InMemory.hs:75-103``).
"""

from __future__ import annotations

import enum
import random
import threading
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from vibe.cardano.storage.ledger_db.api import StateRef
from vibe.cardano.storage.ledger_db.v2.backend import (
    ABSENT,
    BaseSupersededError,
    GenLabel,
    PinHandle,
    PinnedBase,
    PinRegistry,
    Prefix,
    PreImage,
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
    "ACCOUNT_TABLES",
    "LEDGER_TABLES",
    "Durable",
    "KeyKind",
    "KitState",
    "ReferenceHarness",
    "TableBackendHarness",
    "TableGroup",
    "TableSpec",
    "check_no_read_txn_outlives_call",
    "check_one_commit_per_base",
    "check_one_label_atomicity",
    "check_owner_encoding",
    "check_pin_during_commit",
    "check_pinned_reads_concurrent",
    "check_pinned_reads_unaffected",
    "check_reads_do_not_tear",
    "check_registry_contract",
    "check_registry_keeps_in_flight_capture",
    "check_registry_prefix_collision",
    "check_registry_seen_gen_stable",
    "check_registry_typed_values",
    "check_skipped_folds_then_crash",
    "check_skipped_folds_change_no_answer",
    "check_handles_against_reference",
    "check_held_handle_survives_folds",
    "fixed_owner",
    "kit_state_parts",
    "length_prefixed_owner",
    "run_handle_kit",
    "run_kit",
    "run_registry_kit",
]


# --- table groups -------------------------------------------------------------------


class KeyKind(enum.Enum):
    """A table's key kind: a plain map, or a set of composite ``owner || member`` keys."""

    MAP = "map"
    SET = "set"


def fixed_owner(n: int) -> Callable[[bytes], bytes]:
    """The owner part of a set key for fixed-length owners: the owner itself, checked to be ``n`` bytes."""

    def enc(owner: bytes) -> bytes:
        if len(owner) != n:
            raise ValueError(f"owner of {len(owner)} bytes in a table of {n}-byte owners")
        return owner

    return enc


def length_prefixed_owner(owner: bytes) -> bytes:
    """The owner part of a set key for variable-length owners: one length byte, then the owner."""
    if len(owner) > 255:
        raise ValueError("owner longer than 255 bytes")
    return bytes([len(owner)]) + owner


@dataclass(frozen=True)
class TableSpec:
    """One table of a group: its name, key kind and key shapes, and whether the overlay carries it.

    A map key is ``key_len`` bytes. A set row's key is ``owner_key(owner) +
    member`` with an ``owner_len``-byte owner and a ``member_len``-byte member,
    and its value is ``b""``. ``via_overlay`` tables reach the commit as its
    ``overlay_sorted`` (the UTxO); the others as the anchor state's rows
    (#200's account maps and delegator sets).
    """

    name: str
    kind: KeyKind = KeyKind.MAP
    via_overlay: bool = False
    key_len: int = 34
    owner_len: int = 28
    member_len: int = 29
    owner_key: Callable[[bytes], bytes] | None = None

    def map_key(self, i: int) -> bytes:
        return i.to_bytes(self.key_len, "big")

    def owner(self, i: int) -> bytes:
        return (0x40 + i).to_bytes(self.owner_len, "big")

    def set_key(self, owner: bytes, member: bytes) -> bytes:
        enc = self.owner_key or fixed_owner(self.owner_len)
        return enc(owner) + member

    def set_key_ix(self, owner_ix: int, member_ix: int) -> bytes:
        return self.set_key(
            self.owner(owner_ix), (0x80 + member_ix).to_bytes(self.member_len, "big")
        )

    def owner_prefix(self, owner_ix: int) -> Prefix:
        return Prefix((self.owner_key or fixed_owner(self.owner_len))(self.owner(owner_ix)))


@dataclass(frozen=True)
class TableGroup:
    """A named group of tables the kit's histories write and read."""

    name: str
    tables: tuple[TableSpec, ...]

    def spec(self, name: str) -> TableSpec:
        return next(t for t in self.tables if t.name == name)


LEDGER_TABLES = TableGroup(
    "ledger",
    (
        TableSpec("utxo", via_overlay=True, key_len=34),
        TableSpec("accounts", key_len=29),
        TableSpec("pool_delegators", KeyKind.SET, owner_len=28, member_len=29),
    ),
)
"""The node's store: the UTxO (overlay), an account map and a delegator set (anchor state)."""

ACCOUNT_TABLES = TableGroup(
    "account-maps",
    (
        TableSpec("accounts", key_len=29),
        TableSpec("dreps", key_len=29),
        TableSpec("pool_delegators", KeyKind.SET, owner_len=28, member_len=29),
        TableSpec("drep_delegators", KeyKind.SET, owner_len=29, member_len=29),
    ),
)
"""#200's account maps and delegator sets (VNODE-597): 29-byte credential keys, 28-byte pool owners."""

_MAP_POOL = 48  # map keys 0..47 are written; 48, 49 are probed and never written
_OWNERS = 4  # set owners 0..3 are written; 4 is probed and never written
_MEMBERS = 6  # set members 0..5 are written; 6 is probed and never written


def _probes(t: TableSpec) -> list[bytes]:
    if t.kind is KeyKind.MAP:
        return [t.map_key(i) for i in range(_MAP_POOL + 2)]
    return sorted(t.set_key_ix(o, m) for o in range(_OWNERS + 1) for m in range(_MEMBERS + 1))


# --- the anchor state, the durable view, the harness ---------------------------------


@dataclass(frozen=True)
class KitState:
    """A stand-in anchor ledger state: its point, its non-overlay row changes and its named groups."""

    slot: int
    header_hash: bytes
    rows: tuple[tuple[str, bytes, bytes | None], ...] = ()
    groups: tuple[int, ...] = ()


def kit_state_parts(state: Any) -> StateParts:
    """The reference store's ``state_parts`` hook for :class:`KitState`."""
    if not isinstance(state, KitState):
        return StateParts()
    return StateParts(state.rows, state.groups)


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

    def leaked_preimages(self, backend: TableBackend) -> int | None:
        """Pre-image rows the backend holds beyond the newest commit's, or ``None`` if it cannot tell.

        Asked once every pin is closed, when it must be 0: the registry may
        keep the newest commit's rows (its in-flight protection) and nothing
        else.
        """
        ...

    def set_commit_hook(self, point: str, fn: Callable[[], None] | None) -> None:
        """Run ``fn`` on the committing thread at ``point`` of every later commit (``None`` clears).

        Points: ``before_begin`` (at the start of ``commit``, before the store
        lock and ``BEGIN IMMEDIATE``), ``before_commit`` (after the commit's
        last write, before ``COMMIT``) and ``after_commit`` (after ``COMMIT``,
        before the commit's bookkeeping records the new label).
        """
        ...

    def set_read_hook(self, fn: Callable[[], None] | None) -> None:
        """Run ``fn`` on the reading thread after a read's rows are fetched (its read transaction ended), before its pre-image lookup."""
        ...

    def hold_busy(self, backend: TableBackend) -> AbstractContextManager[None]:
        """Hold the store busy (its lock taken on another thread, as 4.4c's SNAP) while the block runs."""
        ...


@dataclass
class ReferenceHarness:
    """The harness for :class:`~vibe.cardano.storage.ledger_db.v2.reference_store.ReferenceTableStore`."""

    name: str = "reference"
    batch_rows: int = 3
    make_store: Callable[..., Any] = ReferenceTableStore
    store_kw: Mapping[str, Any] = field(default_factory=dict)
    db: TxnDB = field(default_factory=TxnDB)

    def fresh(self) -> TableBackend:
        self.db = TxnDB()
        return self.make_store(
            self.db, kit_state_parts, batch_rows=self.batch_rows, **self.store_kw
        )

    def restart(self) -> TableBackend:
        self.db.arm_crash(None)
        return self.make_store(
            self.db, kit_state_parts, batch_rows=self.batch_rows, **self.store_kw
        )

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

    def leaked_preimages(self, backend: TableBackend) -> int | None:
        total = getattr(backend, "retained_preimages", None)
        if total is None:
            return None
        return int(total) - int(getattr(backend, "newest_preimages", 0))

    def set_commit_hook(self, point: str, fn: Callable[[], None] | None) -> None:
        if point not in ("before_begin", "before_commit", "after_commit"):
            raise ValueError(f"unknown commit hook point {point!r}")
        self._set_hook(point, fn)

    def set_read_hook(self, fn: Callable[[], None] | None) -> None:
        self._set_hook("after_rows", fn)

    def _set_hook(self, point: str, fn: Callable[[], None] | None) -> None:
        if fn is None:
            self.db.hooks.pop(point, None)
        else:
            self.db.hooks[point] = fn

    @contextmanager
    def hold_busy(self, backend: TableBackend) -> Iterator[None]:
        entered, leave = threading.Event(), threading.Event()

        def hold() -> None:
            with backend.busy():  # type: ignore[attr-defined]
                entered.set()
                leave.wait()

        t = threading.Thread(target=hold, name="kit-busy", daemon=True)
        t.start()
        entered.wait()
        try:
            yield
        finally:
            leave.set()
            t.join()


# --- the scripted histories the checks run --------------------------------------------


def _label(gen: int) -> GenLabel:
    return GenLabel(slot=10 * gen, header_hash=bytes([gen % 256]) * 32, gen_no=gen)


type _Tables = dict[str, dict[bytes, bytes]]
type _Changes = dict[str, dict[bytes, bytes | None]]


@dataclass
class _Version:
    label: GenLabel
    tables: _Tables
    groups: tuple[int, ...]


def _genesis_tables(group: TableGroup) -> _Tables:
    out: _Tables = {}
    for t in group.tables:
        if t.kind is KeyKind.SET:
            out[t.name] = {
                t.set_key_ix(o, m): b"" for o, m in ((0, 0), (0, 1), (0, 2), (1, 0), (1, 3))
            }
        elif t.via_overlay:
            out[t.name] = {t.map_key(i): b"g%d" % i for i in range(0, 40, 2)}
        else:
            out[t.name] = {t.map_key(i): b"a%d" % i for i in range(5)}
    return out


def _step_changes(rng: random.Random, group: TableGroup, prev: _Tables, gen: int) -> _Changes:
    """One commit's changes: map inserts, overwrites and deletes; set adds, removes and owner retirements."""
    ch: _Changes = {}
    for t in group.tables:
        cur = prev.get(t.name, {})
        c: dict[bytes, bytes | None] = {}
        if t.kind is KeyKind.MAP:
            for _ in range(rng.randint(3, 9) if t.via_overlay else rng.randint(1, 4)):
                k = t.map_key(rng.randrange(_MAP_POOL))
                if k in cur and rng.random() < 0.4:
                    c[k] = None
                else:
                    c[k] = b"%s-%d-%d" % (t.name.encode(), gen, rng.randrange(1000))
        else:
            if rng.random() < 0.15:  # an owner retired: every member row goes
                o = rng.randrange(_OWNERS)
                pre = t.owner_prefix(o).prefix
                for k in cur:
                    if k.startswith(pre):
                        c[k] = None
            for _ in range(rng.randint(1, 4)):
                k = t.set_key_ix(rng.randrange(_OWNERS), rng.randrange(_MEMBERS))
                c[k] = None if (k in cur and rng.random() < 0.5) else b""
        ch[t.name] = c
    return ch


def _apply(prev: _Tables, ch: _Changes) -> _Tables:
    out = {t: dict(rows) for t, rows in prev.items()}
    for t, c in ch.items():
        rows = out.setdefault(t, {})
        for k, v in c.items():
            if v is None:
                rows.pop(k, None)
            else:
                rows[k] = v
    return out


def _diff(a: _Tables, b: _Tables) -> _Changes:
    ch: _Changes = {}
    for t in set(a) | set(b):
        ra, rb = a.get(t, {}), b.get(t, {})
        c: dict[bytes, bytes | None] = {k: None for k in ra if k not in rb}
        c.update({k: v for k, v in rb.items() if ra.get(k) != v})
        ch[t] = c
    return ch


def _inputs(
    group: TableGroup, ch: _Changes, label: GenLabel, groups: tuple[int, ...]
) -> tuple[KitState, list[tuple[str, bytes, bytes | None]]]:
    """The commit's inputs for ``ch``: the overlay (overlay tables, in key order) and the anchor state."""
    overlay: list[tuple[str, bytes, bytes | None]] = []
    state_rows: list[tuple[str, bytes, bytes | None]] = []
    for t in group.tables:
        rows = sorted(ch.get(t.name, {}).items())
        (overlay if t.via_overlay else state_rows).extend((t.name, k, v) for k, v in rows)
    return KitState(label.slot, label.header_hash, tuple(state_rows), groups), overlay


def _step(
    rng: random.Random, group: TableGroup, prev: _Version, gen: int
) -> tuple[KitState, list[tuple[str, bytes, bytes | None]], _Version]:
    """A commit's inputs and the version it makes."""
    ch = _step_changes(rng, group, prev.tables, gen)
    groups = tuple(sorted({*prev.groups[1:], 3 + gen}))  # mark/set/go rotate, one new group
    v = _Version(_label(gen), _apply(prev.tables, ch), groups)
    state, overlay = _inputs(group, ch, v.label, groups)
    return state, overlay, v


class _KitTables:
    """A read-only table handle on one version's first overlay table, for the anchor ``StateRef`` the kit passes.

    The reference store reads only ``anchor.state``; a backend that also
    looks at ``anchor.tables`` (the seam's type allows it) finds a handle
    that answers for the anchor's version. Keys are the kit's raw bytes.
    """

    def __init__(self, rows: Mapping[bytes, bytes]) -> None:
        self._rows = dict(rows)
        self._keys = sorted(self._rows)

    def close(self) -> None:
        pass

    def duplicate(self) -> _KitTables:
        return self

    def duplicate_with_diffs(self, *_a: Any) -> Any:
        raise NotImplementedError("the kit's anchor handle is read-only")

    def take_handle_snapshot(self, *_a: Any) -> int | None:
        raise NotImplementedError("the kit's anchor handle takes no snapshot")

    def read(self, _state: Any, keys: Collection[bytes]) -> dict[bytes, bytes]:
        return {k: self._rows[k] for k in keys if k in self._rows}

    def read_range(
        self, _state: Any, start: bytes | None, count: int
    ) -> tuple[dict[bytes, bytes], bytes | None]:
        ks = [k for k in self._keys if start is None or k > start][: max(count, 0)]
        return {k: self._rows[k] for k in ks}, (ks[-1] if ks else None)

    def read_all(self, _state: Any) -> Iterator[tuple[bytes, bytes]]:
        return iter([(k, self._rows[k]) for k in self._keys])

    @property
    def tables_size(self) -> int:
        return len(self._rows)


def _anchor(group: TableGroup, state: KitState, v: _Version) -> StateRef[Any]:
    first = next((t.name for t in group.tables if t.via_overlay), None)
    rows = v.tables.get(first, {}) if first is not None else {}
    return StateRef(state, _KitTables(rows))  # type: ignore[arg-type]


def _start(h: TableBackendHarness, group: TableGroup) -> tuple[TableBackend, TableBase, _Version]:
    be = h.fresh()
    tables = _genesis_tables(group)
    v0 = _Version(_label(0), tables, (1, 2, 3))
    entries = [
        (t.name, k, v)
        for t in group.tables
        if t.via_overlay
        for k, v in sorted(tables[t.name].items())
    ]
    state_rows = tuple(
        (t.name, k, v)
        for t in group.tables
        if not t.via_overlay
        for k, v in sorted(tables[t.name].items())
    )
    state = KitState(0, b"\x00" * 32, state_rows, v0.groups)
    base = be.create_and_populate_from_genesis(state, entries, v0.label)
    return be, base, v0


def _durable_matches(d: Durable, v: _Version) -> bool:
    tables = {t: dict(rows) for t, rows in d.tables.items() if rows}
    want = {t: rows for t, rows in v.tables.items() if rows}
    return d.label == v.label and tables == want and d.groups == v.groups


def _all_rows(base: TableBase, table: str) -> Iterator[tuple[bytes, bytes]]:
    for batch in base.iter_all(table):
        yield from batch


def _check_reads(h: TableBackendHarness, base: TableBase, v: _Version, group: TableGroup) -> None:
    for t in group.tables:
        probe = _probes(t)
        want = v.tables.get(t.name, {})
        got = base.get_many(t.name, probe)
        assert got == {k: want[k] for k in probe if k in want}, (
            f"{h.name}: get_many of {t.name} at {v.label} changed after later commits"
        )
        assert dict(_all_rows(base, t.name)) == want, (
            f"{h.name}: iter_all of {t.name} at {v.label} changed"
        )
        keys = sorted(want)
        for start in (None, *probe[::7]):
            for n in (1, 2, 7, 100):
                exp = [(k, want[k]) for k in keys if start is None or k > start][:n]
                assert base.range_after(t.name, start, n) == exp, (
                    f"{h.name}: range_after({t.name}, {start!r}, {n}) of {v.label} changed"
                )
        assert base.rows.get(t.name, 0) == len(want), f"{h.name}: rows of {t.name} changed"


# --- the backend checks ---------------------------------------------------------------


def check_one_label_atomicity(
    h: TableBackendHarness, group: TableGroup = LEDGER_TABLES, *, max_points: int = 10_000
) -> int:
    """A crash after each write of a commit leaves exactly the old or the new version; returns the crash points tried.

    The groups part is the anchor's group list only (see the module's limits).
    """
    for point in range(max_points):
        rng = random.Random(0xC0FFEE)  # the same two commits at every crash point
        be, base, v0 = _start(h, group)
        state1, ov1, v1 = _step(rng, group, v0, 1)
        base = be.commit(base, _anchor(group, state1, v1), ov1, v1.label)
        state2, ov2, v2 = _step(rng, group, v1, 2)
        h.arm_crash(point)
        try:
            be.commit(base, _anchor(group, state2, v2), ov2, v2.label)
        except h.crash_type:
            d = h.durable()
            assert _durable_matches(d, v1), (
                f"{h.name}: crash after {point} writes left a mixed store: "
                f"label {d.label}, expected every table at {v1.label}"
            )
            again = h.restart().committed()
            assert again is not None and again.gen_label == v1.label
            for t in group.tables:
                assert dict(_all_rows(again, t.name)) == v1.tables[t.name]
            continue
        h.arm_crash(None)
        assert _durable_matches(h.durable(), v2), (
            f"{h.name}: a completed commit is not the new version"
        )
        assert point >= 2, f"{h.name}: a commit of several tables finished in {point} writes"
        return point + 1
    raise AssertionError(f"{h.name}: the commit never completed within {max_points} writes")


def check_pinned_reads_unaffected(
    h: TableBackendHarness, group: TableGroup = LEDGER_TABLES, *, commits: int = 12
) -> None:
    """Pinned bases answer as committed across later commits; unpinned superseded bases refuse; pre-images go."""
    rng = random.Random(0xBA5E)
    be, base, v = _start(h, group)
    probe = _probes(group.tables[0])[:3]
    pins: list[tuple[PinnedBase, _Version]] = [(be.pin(base), v)]
    for gen in range(1, commits + 1):
        state, ov, nv = _step(rng, group, v, gen)
        old = base
        if gen % 3 == 0:  # pin the base being superseded, as the compactor does
            pins.append((be.pin(base), v))
        base = be.commit(base, _anchor(group, state, nv), ov, nv.label)
        v = nv
        if gen % 4 == 0 and len(pins) > 1:  # close a middle pin
            pins.pop(1)[0].close()
        for p, pv in pins:
            _check_reads(h, p, pv, group)
        _check_reads(h, base, v, group)
        if not any(pv.label == old.gen_label for _p, pv in pins):
            try:
                old.get_many(group.tables[0].name, probe)
            except BaseSupersededError:
                pass
            else:
                raise AssertionError(f"{h.name}: an unpinned superseded base still answered")
    for p, _pv in pins:
        p.close()
        p.close()  # idempotent
    leaked = h.leaked_preimages(be)
    if leaked is not None:
        assert leaked == 0, (
            f"{h.name}: {leaked} pre-image rows beyond the newest commit's kept after every pin closed"
        )


def check_no_read_txn_outlives_call(
    h: TableBackendHarness, group: TableGroup = LEDGER_TABLES
) -> None:
    """Each ``TableBase`` read ends its read transactions before it returns, and each reads the label first.

    Scoped to ``get_many``, ``range_after`` and ``iter_all``: #200's
    ``StateStore.scan()`` is the seam's stated exception (bounded, internal,
    used at the epoch boundary) and is not a ``TableBase`` read.
    """
    rng = random.Random(0x5EED)
    be, base, v = _start(h, group)
    pin = be.pin(base)
    for gen in range(1, 4):
        state, ov, v = _step(rng, group, v, gen)
        base = be.commit(base, _anchor(group, state, v), ov, v.label)

    def one(call: Callable[[], Any]) -> None:
        mark = h.read_log_mark()
        assert h.open_read_transactions() == 0, (
            f"{h.name}: a read transaction outlived its call (one is open between calls)"
        )
        call()
        assert h.open_read_transactions() == 0, f"{h.name}: a read transaction outlived its call"
        log = h.read_log_since(mark)
        assert log, f"{h.name}: a read ran outside any read transaction"
        assert all(r.closed for r in log)
        assert all(r.label_read_first for r in log), (
            f"{h.name}: a read did not read the label first in its transaction"
        )

    most_batches = 0
    for b in (pin, base):
        for t in group.tables:
            probe = _probes(t)
            one(lambda b=b, t=t, probe=probe: b.get_many(t.name, probe[:10]))
            one(lambda b=b, t=t: b.range_after(t.name, None, 5))
            one(lambda b=b, t=t, probe=probe: b.range_after(t.name, probe[0], 2))
            it = b.iter_all(t.name)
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
            most_batches = max(most_batches, batches)
    assert most_batches >= 2, f"{h.name}: the iter_all check needs a table of more than one batch"
    pin.close()


def check_pinned_reads_concurrent(
    h: TableBackendHarness, group: TableGroup = LEDGER_TABLES, *, commits: int = 40
) -> None:
    """Reads of a pinned base on one thread while another thread commits always give the pinned answer."""
    rng = random.Random(0xFEED)
    be, base, v0 = _start(h, group)
    pin = be.pin(base)
    errors: list[BaseException] = []
    done = threading.Event()

    def writer() -> None:
        nonlocal base
        v = v0
        try:
            for gen in range(1, commits + 1):
                state, ov, v = _step(rng, group, v, gen)
                guard = be.pin(base)  # the compactor pins what it folds onto
                base = be.commit(base, _anchor(group, state, v), ov, v.label)
                guard.close()
                threading.Event().wait(0.001)  # let the reader interleave between commits
        except BaseException as e:  # reported on the main thread
            errors.append(e)
        finally:
            done.set()

    t = threading.Thread(target=writer, name="kit-writer")
    t.start()
    reads = 0
    try:
        while not done.is_set() or reads < 3:
            for spec in group.tables:
                want = v0.tables[spec.name]
                probe = _probes(spec)
                assert pin.get_many(spec.name, probe) == {
                    k: want[k] for k in probe if k in want
                }, f"{h.name}: a pinned get_many of {spec.name} changed under a concurrent commit"
                assert dict(_all_rows(pin, spec.name)) == want, (
                    f"{h.name}: a pinned iter_all of {spec.name} changed under a concurrent commit"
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


def check_pin_during_commit(
    h: TableBackendHarness, group: TableGroup = LEDGER_TABLES, *, window: float = 0.5
) -> None:
    """A pin attempted inside a commit reads the base exactly as committed, or is refused; it never reads the new rows.

    At ``before_commit`` (after the commit's capture, before ``COMMIT``) and
    at ``after_commit`` (after ``COMMIT``, before its bookkeeping records the
    new label), the commit's base is pinned: from another thread with no
    other pin open (``none``), with the only other pin closed inside the same
    window just before (``closed``: the last older pin closing mid-commit),
    and with another pin kept open (``kept``); and on the committing thread
    itself (``same-thread``). The hook waits up to ``window`` seconds for the
    other thread's pin to be taken or refused, so a pin that does not wait
    for the commit (the seam's design) lands inside the commit. The pin is
    read as soon as it is held and again after the commit returns; both must
    be the base's version. In ``kept`` and ``same-thread`` the pin must be
    accepted. Once every pin is closed the store holds no pre-image beyond
    the newest commit's.
    """
    for point in ("before_commit", "after_commit"):
        for mode in ("none", "closed", "kept", "same-thread"):
            be, base, v0 = _start(h, group)
            state, ov, v1 = _step(random.Random(0xD1CE), group, v0, 1)
            other = be.pin(base) if mode in ("closed", "kept") else None
            result: dict[str, Any] = {}
            taken = threading.Event()
            threads: list[threading.Thread] = []

            def pinner(be: Any = be, base: TableBase = base, v0: _Version = v0) -> None:
                try:
                    try:
                        p = be.pin(base)
                    except BaseSupersededError:
                        result["refused"] = True
                        return
                    finally:
                        taken.set()
                    result["pin"] = p
                    _check_reads(h, p, v0, group)  # as soon as the pin is taken
                except BaseException as e:  # re-raised on the main thread
                    result["error"] = e

            def hook(
                other: PinnedBase | None = other,
                mode: str = mode,
                be: Any = be,
                base: TableBase = base,
                v0: _Version = v0,
            ) -> None:
                if threads:
                    return
                if mode == "closed" and other is not None:
                    other.close()
                if mode == "same-thread":
                    threads.append(threading.current_thread())
                    result["pin"] = p = be.pin(base)
                    _check_reads(h, p, v0, group)
                    return
                t = threading.Thread(target=pinner, name="kit-pinner")
                t.start()
                threads.append(t)
                taken.wait(window)

            h.set_commit_hook(point, hook)
            try:
                base1 = be.commit(base, _anchor(group, state, v1), ov, v1.label)
            finally:
                h.set_commit_hook(point, None)
            for t in threads:
                if t is not threading.current_thread():
                    t.join(timeout=30)
            assert threads, f"{h.name}: the {point} hook never ran"
            if "error" in result:
                raise result["error"]
            p = result.get("pin")
            if p is not None:
                _check_reads(h, p, v0, group)  # after the commit returned
                p.close()
            if mode in ("kept", "same-thread"):
                assert p is not None, f"{h.name}: a pin on the newest or a pinned base was refused"
            if other is not None:
                other.close()
            _check_reads(h, base1, v1, group)
            leaked = h.leaked_preimages(be)
            if leaked is not None:
                assert leaked == 0, (
                    f"{h.name}: {leaked} pre-image rows beyond the newest commit's kept after "
                    "every pin closed"
                )


def check_reads_do_not_tear(h: TableBackendHarness, group: TableGroup = LEDGER_TABLES) -> None:
    """A commit landing between a read's row fetch and its pre-image lookup changes no answer.

    The read hook runs a whole commit (on another thread, waited for) after
    each read transaction ends and before its pre-images are applied, for
    ``get_many``, ``range_after`` and every batch of ``iter_all``, on a pin of
    an old generation and on a pin of the generation that was newest when the
    read began. The rows the read fetched are from label *C*; the lookup must
    use ``seen_gen = C``.
    """
    rng = random.Random(0x7EA2)
    be, base, v = _start(h, group)
    old = (be.pin(base), v)
    for gen in range(1, 4):
        state, ov, v = _step(rng, group, v, gen)
        guard = be.pin(base)
        base = be.commit(base, _anchor(group, state, v), ov, v.label)
        guard.close()
    newest = (be.pin(base), v)
    cur: dict[str, Any] = {"base": base, "v": v, "gen": 3, "landed": 0}

    def land_commit() -> None:
        def run() -> None:
            g = cur["gen"] + 1
            st, ov, nv = _step(rng, group, cur["v"], g)
            cur["base"] = be.commit(cur["base"], _anchor(group, st, nv), ov, nv.label)
            cur["v"], cur["gen"] = nv, g
            cur["landed"] += 1

        _in_thread(run, "kit-tearing-commit")

    try:
        for p, pv in (old, newest):
            for t in group.tables:
                want = pv.tables[t.name]
                probe = _probes(t)
                reads: list[tuple[str, Callable[[], Any], Any]] = [
                    (
                        "get_many",
                        lambda p=p, t=t, probe=probe: p.get_many(t.name, probe),
                        {k: want[k] for k in probe if k in want},
                    ),
                    (
                        "range_after",
                        lambda p=p, t=t: p.range_after(t.name, None, 7),
                        sorted(want.items())[:7],
                    ),
                    ("iter_all", lambda p=p, t=t: dict(_all_rows(p, t.name)), want),
                ]
                for what, call, exp in reads:
                    h.set_read_hook(land_commit)
                    try:
                        got = call()
                    finally:
                        h.set_read_hook(None)
                    assert got == exp, (
                        f"{h.name}: {what} of {t.name} at {pv.label} tore when a commit landed "
                        "between its row read and its pre-image lookup"
                    )
    finally:
        h.set_read_hook(None)
    assert cur["landed"] >= 6 * len(group.tables), f"{h.name}: the read hook never ran"
    old[0].close()
    newest[0].close()


def check_one_commit_per_base(h: TableBackendHarness, group: TableGroup = LEDGER_TABLES) -> None:
    """Two commits on one base, started together: exactly one wins and the store is its version."""
    be, base, v0 = _start(h, group)
    rng = random.Random(0xB0B)
    state_a, ov_a, v_a = _step(rng, group, v0, 1)
    state_b, ov_b, v_b = _step(rng, group, v0, 1)
    v_b = replace(v_b, label=GenLabel(slot=11, header_hash=b"\xbb" * 32, gen_no=1))
    state_b = replace(state_b, slot=11, header_hash=b"\xbb" * 32)
    gate = threading.Barrier(2, timeout=2.0)

    def meet() -> None:
        try:
            gate.wait()  # both at the start of commit together
        except threading.BrokenBarrierError:
            pass

    results: dict[str, Any] = {}

    def run(name: str, state: KitState, ov: list, v: _Version) -> None:
        try:
            results[name] = be.commit(base, _anchor(group, state, v), ov, v.label)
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
    for t in group.tables:
        assert newest.rows.get(t.name, 0) == len(v.tables[t.name]), (
            f"{h.name}: rows mix both commits"
        )


def check_skipped_folds_then_crash(
    h: TableBackendHarness,
    group: TableGroup = LEDGER_TABLES,
    *,
    skips: int = 3,
    max_points: int = 10_000,
) -> int:
    """Folds skipped while the store is busy write nothing; after a crash on the catch-up, replay from the last label reaches the anchor.

    After one committed fold, ``skips`` folds are skipped while the store is
    busy, each to a newer anchor, and each must leave the store at the last
    committed version. The catch-up fold to the newest anchor is then
    crashed after each of its writes in turn (crash injection standing in
    for SIGKILL). After each crash the restarted backend must find the last
    committed label and its tables, and committing the same catch-up fold on
    it, from its ``committed()`` base, must make the store exactly the
    newest anchor's version. Returns the crash points tried.
    """
    if skips < 1:
        raise ValueError("skips must be at least 1")
    for point in range(max_points):
        rng = random.Random(0x5C1F)
        be, base, v0 = _start(h, group)
        state1, ov1, v1 = _step(rng, group, v0, 1)
        base = be.commit(base, _anchor(group, state1, v1), ov1, v1.label)
        v = v1
        for i in range(2, skips + 2):
            _st, _ov, v = _step(rng, group, v, i)
            label = replace(v.label, gen_no=2)  # a skipped fold consumes no generation
            st, ov = _inputs(group, _diff(v1.tables, v.tables), label, v.groups)
            with h.hold_busy(be):
                skipped = be.try_commit(base, _anchor(group, st, v), ov, label)
            assert skipped is None, f"{h.name}: try_commit committed while the store was busy"
            assert _durable_matches(h.durable(), v1), f"{h.name}: a skipped fold changed the store"
        target = replace(v, label=replace(v.label, gen_no=2))
        st, ov = _inputs(group, _diff(v1.tables, target.tables), target.label, target.groups)
        h.arm_crash(point)
        try:
            new = be.try_commit(base, _anchor(group, st, target), ov, target.label)
        except h.crash_type:
            d = h.durable()
            assert _durable_matches(d, v1), (
                f"{h.name}: a crash after {point} writes of the catch-up fold left label {d.label}, "
                f"not the last committed {v1.label}"
            )
            again_be = h.restart()
            again = again_be.committed()
            assert again is not None and again.gen_label == v1.label, (
                f"{h.name}: the restarted backend did not find the last committed label"
            )
            for t in group.tables:
                assert dict(_all_rows(again, t.name)) == v1.tables.get(t.name, {})
            replayed = again_be.commit(again, _anchor(group, st, target), ov, target.label)
            assert _durable_matches(h.durable(), target), (
                f"{h.name}: replaying the catch-up fold from the recovered label after a crash at "
                f"write {point} did not reach the anchor's version"
            )
            for t in group.tables:
                assert dict(_all_rows(replayed, t.name)) == target.tables.get(t.name, {})
            continue
        h.arm_crash(None)
        assert new is not None, f"{h.name}: the catch-up fold was skipped on an idle store"
        assert _durable_matches(h.durable(), target), (
            f"{h.name}: the catch-up fold is not the anchor's version"
        )
        return point + 1
    raise AssertionError(f"{h.name}: the catch-up fold never completed within {max_points} writes")


def check_skipped_folds_change_no_answer(
    h: TableBackendHarness, group: TableGroup = LEDGER_TABLES, *, steps: int = 12
) -> None:
    """Folds skipped while the store is busy (two of every three here) never change an answer above the seam.

    The model compactor folds the anchor's version after every step with
    ``try_commit``; when the store is busy the fold is skipped and the
    overlay since the last committed version stays in memory, as the
    LedgerSeq's states keep their diffs. Every step reads every table
    through the committed base plus that overlay and compares it with the
    anchor's version; the last fold catches up.
    """
    rng = random.Random(0xF01D)
    be, base, committed = _start(h, group)
    v = committed
    next_gen, skipped, folds = 1, 0, 0
    for i in range(1, steps + 2):
        if i <= steps:
            _st, _ov, v = _step(rng, group, v, i)
        busy = i <= steps and i % 3 != 0
        label = replace(v.label, gen_no=next_gen)
        state, ov = _inputs(group, _diff(committed.tables, v.tables), label, v.groups)
        with h.hold_busy(be) if busy else nullcontext():
            new = be.try_commit(base, _anchor(group, state, v), ov, label)
        if new is None:
            assert busy, f"{h.name}: try_commit skipped on an idle store"
            skipped += 1
        else:
            assert not busy, f"{h.name}: try_commit committed while the store was busy"
            base, committed = new, replace(v, label=label)
            next_gen, folds = next_gen + 1, folds + 1
        pending = _diff(committed.tables, v.tables)
        for t in group.tables:
            above = dict(_all_rows(base, t.name))
            for k, val in pending.get(t.name, {}).items():
                if val is None:
                    above.pop(k, None)
                else:
                    above[k] = val
            assert above == v.tables[t.name], (
                f"{h.name}: {t.name} above the seam changed after {skipped} skipped folds"
            )
    assert skipped >= 4 and folds >= 2
    assert _durable_matches(h.durable(), committed) and committed.tables == v.tables, (
        f"{h.name}: the catch-up fold did not reach the anchor's version"
    )


def run_kit(h: TableBackendHarness, group: TableGroup = LEDGER_TABLES) -> None:
    """Every backend check of the kit, in order, over ``group``."""
    check_one_label_atomicity(h, group)
    check_one_commit_per_base(h, group)
    check_pinned_reads_unaffected(h, group)
    check_pinned_reads_concurrent(h, group)
    check_pin_during_commit(h, group)
    check_reads_do_not_tear(h, group)
    check_no_read_txn_outlives_call(h, group)
    check_skipped_folds_then_crash(h, group)
    check_skipped_folds_change_no_answer(h, group)


# --- the handle checks (LedgerDB backend resources against the in-memory reference) -----


type ResourcesFactory = Callable[[Callable[[Any], None]], Any]
"""Builds a fresh LedgerDB backend ``Resources`` given its tracer (``BackendArgs.mk_resources``)."""

KIT_KEYS = range(41)
"""The handle checks' keys: small non-negative ints (8-byte big-endian on a byte store)."""


def kit_key_bytes(k: int) -> bytes:
    """The kit's key encoding for a byte store: 8-byte big-endian, so byte order is int order."""
    return k.to_bytes(8, "big")


def kit_key_from_bytes(b: bytes) -> int:
    """The inverse of :func:`kit_key_bytes`."""
    return int.from_bytes(b, "big")


def kit_value_bytes(_state: Any, v: int) -> bytes:
    """The kit's value encoding for a byte store (the state is the hint, unused)."""
    return v.to_bytes(4, "big")


def kit_value_from_bytes(_state: Any, b: bytes) -> int:
    """The inverse of :func:`kit_value_bytes`."""
    return int.from_bytes(b, "big")


def _hold_busy(res: Any) -> AbstractContextManager[None]:
    """Hold the subject's store busy on another thread (4.4c's SNAP), if it has a store."""
    be = getattr(res, "backend", None)
    busy = getattr(be, "busy", None)
    if busy is None:
        return nullcontext()

    @contextmanager
    def held() -> Iterator[None]:
        entered, leave = threading.Event(), threading.Event()

        def hold() -> None:
            with busy():
                entered.set()
                leave.wait()

        t = threading.Thread(target=hold, name="kit-busy", daemon=True)
        t.start()
        entered.wait()
        try:
            yield
        finally:
            leave.set()
            t.join()

    return held()


def _same_answers(subject: Any, ref: Any, state: Any, rng: random.Random) -> None:
    probe = list(KIT_KEYS)
    rng.shuffle(probe)
    got, want = subject.read(state, probe), ref.read(state, probe)
    assert got == want, f"read: {got} != {want}"
    assert subject.tables_size == ref.tables_size, "tables_size"
    for start in (None, *rng.sample(list(KIT_KEYS), 4)):
        for n in (1, 3, 7, 100):
            assert subject.read_range(state, start, n) == ref.read_range(state, start, n), (
                f"read_range({start}, {n})"
            )
    assert list(subject.read_all(state)) == list(ref.read_all(state)), "read_all"


def check_handles_against_reference(
    make_subject: ResourcesFactory,
    *,
    seed: int,
    steps: int = 120,
    busy_every: int = 5,
) -> None:
    """One random script over the subject and the in-memory reference; every open handle answers alike.

    The script is the in-memory handle test's (push, duplicate, compact,
    close, drop), with the subject's folds held busy every ``busy_every``-th
    compaction (``try_commit`` skips, the next fold catches up) and handles
    dropped without a close (their finalizer releases what they hold). The
    compactions follow the LedgerSeq's discipline: each anchor is the
    previous anchor or one of its descendants (``LedgerSeq.prune`` keeps the
    newest *k* states, LedgerSeq.hs:275-299, and a fork switch rolls back at
    most to the anchor), while any handle, a descendant or not, may be held.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory.newInMemoryLedgerTablesHandle`` (V2/InMemory.hs:75-103), the reference semantics; ``V2.LSM.newLSMLedgerTablesHandle`` (LSM.hs:214-238), the on-disk handle checked against it.
    """
    import gc

    from vibe.cardano.storage.ledger_db.api import Insert
    from vibe.cardano.storage.ledger_db.diff import DELETE
    from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs

    rng = random.Random(seed)
    subject = make_subject(lambda _e: None)
    ref = InMemoryArgs().mk_resources(lambda _e: None, None)
    try:
        genesis = {k: rng.randrange(1000) for k in rng.sample(list(KIT_KEYS), 15)}
        # each entry: [subject handle, reference handle, parent entry index or -1]
        pairs: list[list[Any]] = [
            [
                subject.create_and_populate_state_ref_from_genesis("st", genesis).tables,
                ref.create_and_populate_state_ref_from_genesis("st", genesis).tables,
                -1,
            ]
        ]
        anchor = 0

        def descends(i: int) -> bool:
            while i != -1:
                if i == anchor:
                    return True
                i = pairs[i][2]
            return False

        compactions = 0
        for _ in range(steps):
            live = [i for i, p in enumerate(pairs) if p[0] is not None and not p[0].closed]
            i = live[rng.randrange(len(live))]
            a, b = pairs[i][0], pairs[i][1]
            op = rng.choice(["push", "push", "push", "dup", "compact", "compact", "close", "drop"])
            if op == "push":
                d = {
                    k: (DELETE if rng.random() < 0.3 else Insert(rng.randrange(1000)))
                    for k in rng.sample(list(KIT_KEYS), rng.randrange(0, 6))
                }
                pairs.append(
                    [
                        a.duplicate_with_diffs("st", "st", d),
                        b.duplicate_with_diffs("st", "st", d),
                        i,
                    ]
                )
            elif op == "dup":
                pairs.append([a.duplicate(), b.duplicate(), i])
            elif op == "compact":
                cands = [j for j in live if descends(j)]
                if cands:
                    anchor = cands[rng.randrange(len(cands))]
                    compactions += 1
                    busy = bool(busy_every) and compactions % busy_every == 0
                    with _hold_busy(subject) if busy else nullcontext():
                        subject.compact_to(StateRef("st", pairs[anchor][0]))
                    ref.compact_to(StateRef("st", pairs[anchor][1]))
            elif op in ("close", "drop") and len(live) > 1:
                if op == "close":
                    a.close()
                    b.close()
                else:
                    pairs[i][0] = pairs[i][1] = None  # dropped: collected unclosed
                    del a, b
                    gc.collect()
            for p in pairs:
                if p[0] is not None and not p[0].closed:
                    _same_answers(p[0], p[1], "st", rng)
            want = sum(p[0] is not None and not p[0].closed for p in pairs)
            assert subject.open_handles == ref.open_handles == want
        for p in pairs:
            if p[0] is not None and not p[0].closed:
                p[0].close()
                p[1].close()
        assert subject.open_handles == 0
    finally:
        subject.release_resources()


def check_held_handle_survives_folds(make_subject: ResourcesFactory, *, folds: int = 12) -> None:
    """A handle held while the anchor is folded past it, fold after fold, keeps its answers.

    The LedgerSeq's anchor moves forward one push at a time and each
    anchor is folded; a handle taken at the start (a forker on a state the
    LedgerSeq has since pruned) is read after every fold, against its twin
    in the reference, as an LSM table duplicate stays readable.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.duplicate`` (LedgerSeq.hs:103-106), the guarantee.
    """
    from vibe.cardano.storage.ledger_db.api import Insert
    from vibe.cardano.storage.ledger_db.diff import DELETE
    from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs

    rng = random.Random(folds)
    subject = make_subject(lambda _e: None)
    ref = InMemoryArgs().mk_resources(lambda _e: None, None)
    try:
        genesis = {k: k for k in range(0, 41, 2)}
        a = subject.create_and_populate_state_ref_from_genesis("st", genesis).tables
        b = ref.create_and_populate_state_ref_from_genesis("st", genesis).tables
        held = [(a.duplicate(), b.duplicate())]
        for i in range(folds):
            d = {
                k: (DELETE if (k + i) % 3 == 0 else Insert(i * 100 + k))
                for k in rng.sample(list(KIT_KEYS), 5)
            }
            a2, b2 = a.duplicate_with_diffs("st", "st", d), b.duplicate_with_diffs("st", "st", d)
            a.close()
            b.close()
            a, b = a2, b2
            if i % 4 == 0:
                held.append((a.duplicate(), b.duplicate()))
            subject.compact_to(StateRef("st", a))
            ref.compact_to(StateRef("st", b))
            for x, y in [*held, (a, b)]:
                _same_answers(x, y, "st", rng)
        for x, y in [*held, (a, b)]:
            x.close()
            y.close()
        assert subject.open_handles == 0
    finally:
        subject.release_resources()


def run_handle_kit(make_subject: ResourcesFactory, *, seeds: Sequence[int] = range(8)) -> None:
    """Every handle check of the kit."""
    for seed in seeds:
        check_handles_against_reference(make_subject, seed=seed)
    check_held_handle_survives_folds(make_subject)


# --- the registry checks --------------------------------------------------------------


type RegistryFactory = Callable[[], PinRegistry[Any]]
"""Builds a fresh registry (VNODE-597's module passes its constructor)."""


def _capture(reg: PinRegistry[bytes], gen: int, prev: _Tables, ch: _Changes) -> None:
    """A commit as the registry sees it: the old rows of every touched key, per table."""
    for t, c in ch.items():
        if c:
            old: dict[bytes, PreImage[bytes]] = {k: prev.get(t, {}).get(k, ABSENT) for k in c}
            reg.capture(gen, t, old)


def _leaked(reg: PinRegistry[Any]) -> int | None:
    """Pre-image rows held beyond the newest commit's, if the registry tells (``retained_rows``, ``newest_rows``)."""
    total = getattr(reg, "retained_rows", None)
    if total is None:
        return None
    return int(total) - int(getattr(reg, "newest_rows", 0))


def _at(v: _Tables, t: str, k: bytes) -> PreImage[bytes]:
    return v.get(t, {}).get(k, ABSENT)


def _check_answers(
    name: str,
    reg: PinRegistry[bytes],
    group: TableGroup,
    versions: list[_Tables],
    p: int,
    seen: int,
) -> None:
    vp, vs = versions[p], versions[seen]
    for t in group.tables:
        probe = _probes(t)
        ans = reg.pre_images(p, seen, t.name, probe)
        assert set(ans) <= set(probe), f"{name}: pre_images answered keys it was not asked"
        for k in probe:
            at_p, at_s = _at(vp, t.name, k), _at(vs, t.name, k)
            if k in ans:
                assert ans[k] == at_p, (
                    f"{name}: pre_images({p}, {seen}, {t.name}) gave a value that is not the value at "
                    "the pin (the oldest pre-image must win)"
                )
                if t.kind is KeyKind.SET:
                    assert ans[k] in (b"", ABSENT), (
                        f"{name}: a set row's pre-image is not present/ABSENT"
                    )
            else:
                assert at_s == at_p, (
                    f"{name}: pre_images({p}, {seen}, {t.name}) omitted a key changed since the pin"
                )
        keys_s = sorted(vs.get(t.name, {}))
        keys_p = sorted(vp.get(t.name, {}))
        windows: list[tuple[bytes | None, bytes | Prefix | None]] = [(None, None)]
        for a in probe[::9]:
            windows.append((a, None))
            for b in probe[::11]:
                if b >= a:
                    windows.append((a, b))
        if t.kind is KeyKind.SET:
            for o in range(_OWNERS + 1):
                pre = t.owner_prefix(o)
                windows.append((None, pre))
                windows.append((t.set_key_ix(o, 2), pre))

        def inside(k: bytes, start: bytes | None, end: bytes | Prefix | None) -> bool:
            if start is not None and k <= start:
                return False
            if isinstance(end, Prefix):
                return k.startswith(end.prefix)
            return end is None or k <= end

        for start, end in windows:
            rows = [(k, vs[t.name][k]) for k in keys_s if inside(k, start, end)]
            exp = [(k, vp[t.name][k]) for k in keys_p if inside(k, start, end)]
            got = reg.merge_range(p, seen, t.name, start, end, rows)
            assert got == exp, (
                f"{name}: merge_range({p}, {seen}, {t.name}, {start!r}, {end!r}) is not the "
                "range at the pin"
            )


def check_registry_contract(
    make_registry: RegistryFactory,
    group: TableGroup = ACCOUNT_TABLES,
    *,
    name: str = "registry",
    commits: int = 16,
) -> None:
    """``pre_images`` and ``merge_range`` answer exactly the pinned version, for every open pin and every ``seen_gen``."""
    rng = random.Random(0x9E61)
    reg = make_registry()
    versions: list[_Tables] = [_genesis_tables(group)]
    pins: list[PinHandle] = [reg.pin(0)]
    for gen in range(1, commits + 1):
        if rng.random() < 0.5:  # pin the newest generation, between commits (as the compactor)
            pins.append(reg.pin(gen - 1))
        ch = _step_changes(rng, group, versions[-1], gen)
        _capture(reg, gen, versions[-1], ch)
        versions.append(_apply(versions[-1], ch))
        if len(pins) > 2 and rng.random() < 0.3:
            reg.release(pins.pop(rng.randrange(1, len(pins))))
        for pin in pins:
            for seen in sorted({pin.gen + 1, gen, (pin.gen + gen + 1) // 2} - {pin.gen}):
                if pin.gen < seen <= gen:
                    _check_answers(name, reg, group, versions, pin.gen, seen)
    for pin in pins:
        reg.release(pin)
        reg.release(pin)  # idempotent
    leaked = _leaked(reg)
    if leaked is not None:
        assert leaked == 0, (
            f"{name}: {leaked} pre-image rows beyond the newest commit's kept after every pin "
            "was released"
        )
    ch = _step_changes(rng, group, versions[-1], commits + 1)  # a commit with no pin open
    _capture(reg, commits + 1, versions[-1], ch)
    retained = getattr(reg, "retained_rows", None)
    if retained is not None:
        touched = sum(len(c) for c in ch.values())
        assert retained == touched, (
            f"{name}: with no pin open the registry holds {retained} rows, not only the newest "
            f"commit's {touched}"
        )


def check_registry_seen_gen_stable(
    make_registry: RegistryFactory, group: TableGroup = ACCOUNT_TABLES, *, name: str = "registry"
) -> None:
    """The tearing interleaving at the registry: a commit after ``seen_gen`` changes no answer for ``seen_gen``.

    A reader read its rows at label *C*; before its lookup, commit *C*+1 is
    captured, changing keys that were unchanged in (pin, *C*], deleting and
    inserting. ``pre_images`` and ``merge_range`` for ``seen_gen = C`` must
    answer as before that capture, and the reader's corrected rows are the
    pinned version.
    """
    rng = random.Random(0x5EE7)
    reg = make_registry()
    versions: list[_Tables] = [_genesis_tables(group)]
    pin = reg.pin(0)
    for gen in range(1, 4):
        ch = _step_changes(rng, group, versions[-1], gen)
        _capture(reg, gen, versions[-1], ch)
        versions.append(_apply(versions[-1], ch))
    c = 3
    vc = versions[c]
    before = {
        t.name: (
            reg.pre_images(0, c, t.name, _probes(t)),
            reg.merge_range(0, c, t.name, None, None, sorted(vc.get(t.name, {}).items())),
        )
        for t in group.tables
    }
    late: _Changes = {}
    for t in group.tables:  # every key unchanged in (0, C]: overwrite, delete or insert it
        cl: dict[bytes, bytes | None] = {}
        for k in _probes(t):
            if _at(versions[0], t.name, k) == _at(vc, t.name, k):
                present = k in vc.get(t.name, {})
                cl[k] = (
                    None
                    if present and len(cl) % 2
                    else (b"" if t.kind is KeyKind.SET else b"late")
                )
        late[t.name] = cl
    _capture(reg, c + 1, vc, late)
    for t in group.tables:
        rows_c = sorted(vc.get(t.name, {}).items())
        after = (
            reg.pre_images(0, c, t.name, _probes(t)),
            reg.merge_range(0, c, t.name, None, None, rows_c),
        )
        assert after == before[t.name], (
            f"{name}: the answer for seen_gen={c} on {t.name} changed when commit {c + 1} was "
            "captured: the registry ignores seen_gen"
        )
        assert after[1] == sorted(versions[0].get(t.name, {}).items())
    reg.release(pin)


def check_registry_keeps_in_flight_capture(
    make_registry: RegistryFactory, group: TableGroup = ACCOUNT_TABLES, *, name: str = "registry"
) -> None:
    """A pin on a commit's base that arrives while the commit is in flight still gets its pre-images.

    The race the storage lane's review of the pin-registry fold reproduced, at the registry: commit 1
    captures and has not yet recorded its label, so the store still admits a
    pin on generation 0. In ``no-pin`` nothing was pinned when commit 1
    captured; in ``last-pin-closes`` the only pin on 0 closes after the
    capture. Either way the new pin on 0 must read generation 0 for
    ``seen_gen = 1``, and keep doing so after commit 2 lands. A registry
    that captures conditionally (nothing pinned, nothing kept) or that drops
    the newest captured generation when the last pin closes fails here.
    """
    rng = random.Random(0x1F17)
    for scenario in ("no-pin", "last-pin-closes"):
        reg = make_registry()
        versions: list[_Tables] = [_genesis_tables(group)]
        other = reg.pin(0) if scenario == "last-pin-closes" else None
        ch = _step_changes(rng, group, versions[0], 1)
        _capture(reg, 1, versions[0], ch)  # commit 1: captured, its label not yet recorded
        versions.append(_apply(versions[0], ch))
        if other is not None:
            reg.release(other)  # the last older pin closes while commit 1 is in flight
        pin = reg.pin(0)  # admitted: the store still records 0 as the newest
        try:
            _check_answers(name, reg, group, versions, 0, 1)
            ch2 = _step_changes(rng, group, versions[1], 2)
            _capture(reg, 2, versions[1], ch2)
            versions.append(_apply(versions[1], ch2))
            _check_answers(name, reg, group, versions, 0, 1)
            _check_answers(name, reg, group, versions, 0, 2)
        except AssertionError as e:
            raise AssertionError(
                f"{name}: lost the pre-images of a commit in flight ({scenario}): {e}"
            ) from e
        reg.release(pin)
        leaked = _leaked(reg)
        if leaked is not None:
            assert leaked == 0, f"{name}: {leaked} pre-image rows kept after the pin was released"


def check_owner_encoding(owner_key: Callable[[bytes], bytes], owners: Sequence[bytes]) -> None:
    """The caller-side requirement: no owner's key prefix is a byte prefix of another owner's (fixed-length or length-prefixed)."""
    enc = {o: owner_key(o) for o in owners}
    for a in owners:
        for b in owners:
            if a != b:
                assert not enc[b].startswith(enc[a]), (
                    f"owner {a!r}'s key prefix is a prefix of owner {b!r}'s: composite set keys collide"
                )


def check_registry_prefix_collision(
    make_registry: RegistryFactory, *, name: str = "registry"
) -> None:
    """Two set owners, one a byte prefix of the other, length-prefixed: pre-images and owner ranges stay apart.

    Raw concatenation would make ``(a, 0x01 || m)`` and ``(b, m)`` one key
    (``b = a || 0x01``); with the length prefix they are distinct keys and
    each owner's :class:`~vibe.cardano.storage.ledger_db.v2.backend.Prefix`
    covers only its own rows.
    """
    t = TableSpec("delegators", KeyKind.SET, owner_key=length_prefixed_owner)
    a, b = b"\x01\x01\x01", b"\x01\x01\x01\x01"
    m_a, m_b, x, y = b"\x01\x07\x07\x07", b"\x07\x07\x07", b"\x09", b"\x0a"
    assert a + m_a == b + m_b  # raw concatenation collides
    check_owner_encoding(length_prefixed_owner, [a, b])
    ka, kb = t.set_key(a, m_a), t.set_key(b, m_b)
    assert ka != kb
    reg = make_registry()
    v0: _Tables = {t.name: {ka: b"", kb: b"", t.set_key(b, x): b""}}
    pin = reg.pin(0)
    ch1: _Changes = {t.name: {ka: None, t.set_key(a, y): b""}}  # a: m_a removed, y added
    _capture(reg, 1, v0, ch1)
    v1 = _apply(v0, ch1)
    ch2: _Changes = {t.name: {kb: None}}  # b: m_b removed
    _capture(reg, 2, v1, ch2)
    v2 = _apply(v1, ch2)
    for owner in (a, b):
        pre = Prefix(length_prefixed_owner(owner))
        rows = sorted((k, val) for k, val in v2[t.name].items() if k.startswith(pre.prefix))
        exp = sorted((k, val) for k, val in v0[t.name].items() if k.startswith(pre.prefix))
        got = reg.merge_range(0, 2, t.name, None, pre, rows)
        assert got == exp, (
            f"{name}: owner {owner!r}'s range at the pin took in another owner's rows"
        )
        keys = [t.set_key(owner, m) for m in (m_a, m_b, x, y)]
        ans = reg.pre_images(0, 2, t.name, keys)
        for k in keys:
            if k in ans:
                assert ans[k] == _at(v0, t.name, k), f"{name}: a pre-image crossed owners"
            else:
                assert _at(v2, t.name, k) == _at(v0, t.name, k)
    reg.release(pin)


def check_registry_typed_values(make_registry: RegistryFactory, *, name: str = "registry") -> None:
    """Typed row values (tuples with a nullable column) round-trip through the registry unencoded.

    #200's map tables are ``key BLOB PRIMARY KEY`` plus typed SQL columns
    (``rows.py``; the DReps' anchor columns are nullable), and VNODE-597
    captures the row tuples it reads. Over three commits (an overwrite, a
    delete of a row with a ``NULL`` column, an insert, and a second
    overwrite of the same key), ``pre_images`` and ``merge_range`` for a pin
    on generation 0 must return the very tuple objects captured for it (the
    oldest pre-image), equal and identical, with ``None`` columns kept, and
    hide the inserted row.
    """
    t = "dreps"
    k1, k2, k3, k4 = (bytes([1, i]) * 15 for i in range(1, 5))  # 30-byte keys, k1 < k2 < k3 < k4
    v1 = (500, b"https://a", b"\x11" * 32, 2_000_000)
    v2 = (510, None, None, 2_000_000)  # a DRep with no anchor: NULL columns
    v4 = (520, b"https://d", b"\x44" * 32, 0)
    v1b = (600, None, None, 2_000_000)
    v1c = (700, b"https://c", b"\x33" * 32, 2_000_000)
    v3 = (530, b"https://n", b"\x55" * 32, 2_000_000)
    reg: PinRegistry[tuple[Any, ...]] = make_registry()
    pin = reg.pin(0)
    reg.capture(1, t, {k1: v1, k2: v2, k3: ABSENT})  # k1 overwritten, k2 deleted, k3 inserted
    reg.capture(2, t, {k1: v1b})  # k1 overwritten again: generation 0's value must win
    try:
        ans = reg.pre_images(0, 2, t, [k1, k2, k3, k4])
        assert set(ans) == {k1, k2, k3}, f"{name}: typed pre_images answered {sorted(ans)}"
        assert ans[k1] is v1 and ans[k2] is v2 and ans[k3] is ABSENT, (
            f"{name}: a typed row value did not come back as the object captured at the pin"
        )
        assert ans[k2][1] is None and ans[k2][2] is None, f"{name}: a NULL column was not kept"
        rows_now = [(k1, v1c), (k3, v3), (k4, v4)]  # the current rows at generation 2
        got = reg.merge_range(0, 2, t, None, None, rows_now)
        assert got == [(k1, v1), (k2, v2), (k4, v4)], (
            f"{name}: merge_range over typed rows is not the range at the pin"
        )
        assert got[0][1] is v1 and got[1][1] is v2 and got[2][1] is v4, (
            f"{name}: merge_range copied or re-encoded a typed row value"
        )
        assert reg.pre_images(0, 1, t, [k1]) == {k1: v1}
    finally:
        reg.release(pin)


def run_registry_kit(
    make_registry: RegistryFactory, group: TableGroup = ACCOUNT_TABLES, *, name: str = "registry"
) -> None:
    """Every registry check of the kit, over ``group``."""
    check_registry_contract(make_registry, group, name=name)
    check_registry_seen_gen_stable(make_registry, group, name=name)
    check_registry_keeps_in_flight_capture(make_registry, group, name=name)
    check_registry_prefix_collision(make_registry, name=name)
    check_registry_typed_values(make_registry, name=name)
