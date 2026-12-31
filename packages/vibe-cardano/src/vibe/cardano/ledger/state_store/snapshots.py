"""Stake snapshots and DRep pulser state as frozen table groups (M7.4.4c, VNODE-596).

Elder's decision 1 (2026-12-22): the mark/set/go stake snapshots and the DRep pulser's
sets live in the node's one SQLite store, next to the account maps; only ``PoolDistr``
and the per-pool aggregates stay in RAM. The records keep their Haskell shape and CBOR:
a ``SnapShot`` still holds an ``ActiveStake``, whose map is a read-only ``FrozenMap``
over a store table instead of a ``VMap`` (docs/specs/gaps/ledger.md, "Stake snapshots
and DRep pulser state as sqlite tables").

**Frozen groups.** A snapshot never changes once taken, so it is not a diff over the
anchor (``changelog``): it is a *group* of physical tables ``g<gid>_<name>`` written
once, in one transaction, and registered in ``frozen_groups`` (``StateStore.building``).

* ``stake``: ``active`` (credential -> stake, pool: ``ssActiveStake``) and ``pools``
  (pool key hash -> CBOR of its ``StakePoolSnapShot``; the record holds the same map
  in RAM).
* ``drep_pulser``: the copies ``setFreshDRepPulsingState`` takes at the epoch boundary
  (``dpAccounts``, ``dpInstantStake``, ``dpDRepState`` with each DRep's delegators).
  The accounts copy keeps only what the pulser reads: balance, pool and DRep delegation
  (``DRepPulserAccount``); the deposit is never read. Its pool column is the 28-byte
  pool key hash, copied as the account table stores it (no ``pool_ids`` join).

**Pool ids** (Elder's decision of 2026-12-22 on the boundary cost, narrowed on
2026-12-23 to ``active`` only, questions 21/25). The pool column of a ``stake`` group's
``active`` table (the mark when built; set and go are earlier marks' groups) holds a
small integer from the store-wide ``pool_ids`` dictionary instead of the 28-byte key
hash (36% fewer bytes per ``active`` row). The DRep pulser's ``accounts`` copy keeps the
hash: its id join was the slowest statement measured, and its copy is fastest narrow
with hashes. The epoch boundary gives the registered pools and the pools its diffs name an id
before it copies, inside the build's transaction; a pool the dictionary lacks (an anchor
delegation to an unregistered pool) keeps its hash, so the column is exact either way.
Reading back (``StateStore.pool_name``) gives one ``KeyHash`` object per pool. The
dictionary only grows and is never renumbered, so a group (and the anchor's groups after
a restart) can always resolve its ids; a rolled-back build's ids vanish with its rows.
An id means a pool of its own file's dictionary: a fresh load starts a new file with its
own numbering, so a row of a replaced file (the rest of a stream's fetched batch) raises
``StaleVersionError`` instead of being named through the new file's ids.
Keys are unchanged (credentials, and pool key hashes in ``pools``), so every map still
streams in Haskell's ``Ord`` and every byte is Haskell's.
* ``pulsing_snapshot``: ``psDRepState`` of a completed pulser (``DRComplete``), with
  each DRep's delegator set.

**Rotation and rollback.** ``rotate_snapshots`` (``snapTransition``) builds the new mark
group and returns ``SnapShots`` whose set and go are the previous mark and set *groups*:
"rename" is the new version's mark/set/go -> group mapping, not ``ALTER TABLE``. The
version before the boundary keeps its own mapping, so a rollback across the boundary
(up to k blocks, which can cross an epoch boundary) reads the previous mark, set and go
unchanged. A group is retired only by a flush (``StateStore.flush``) once neither the
new anchor nor any live handle refers to it: every version the LedgerDB still holds,
at or above the immutable anchor, holds its handles. The anchor's groups are recorded
in the flush's own transaction; on open, groups the anchor does not refer to (built by
versions a crash discarded) are retired. A retired group's rows are deleted a bounded
number per flush (``StateStore._reap``): a ``DROP TABLE`` of millions of rows reads
every page and would stall one flush for seconds. Crash safety is the store's: a
group's ``active`` table and registry row commit together, or not at all; an orphan
(built, never recorded by a flush) is retired at the next open.

**The epoch boundary's builds** are meant to run in ``StateStore.bulk_section(body)``: the
WAL is checkpointed and truncated, and the store file's cached pages dropped, once at the
end (cgroup ``memory.current`` counts the page cache), not between the mark and the
pulser's copies, which read the same account pages. No production code calls it yet (only
the benchmarks and tests do); the boundary's caller, the EPOCH/NEWEPOCH port (M7.4.23a, VNODE-688),
is to wrap its builds in it.

**Pinned views (M7.6.3).** A group never changes, so a forker that pins a version needs
nothing beyond the group handles that version holds: pinning the version's
``NewEpochState`` keeps them live, and its reads never meet a flush. M7.6.3's per-forker
views over the account maps and the UTxO tables are what remain to build.

**The DRep pulser's accounts and instant stake are copies, not a store version.** Haskell's
``DRepPulser`` holds the whole ``Accounts`` and ``InstantStake`` of the boundary
(``dpAccounts``, ``dpInstantStake``; Governance.hs:503-505) and reads them for the whole
epoch, long after the boundary version has passed the immutable anchor (an epoch is
about 21,600 blocks on mainnet, ten times the volatile window k). A reference to the store version would have
to keep that version readable for an epoch: with diffs over the anchor, an epoch of
diffs in RAM. Haskell shares the structure; SQLite has no cheap snapshot except a
read transaction, which would pin the WAL for an epoch. So the pulser group copies the
rows (``INSERT ... SELECT`` of the anchor plus the version's in-memory diff), measured in
``tests/benchmark/test_bench_stake_snapshots.py``.

Haskell (pins: cardano-ledger 8af7a3a9):

* ``SnapShot``/``SnapShots``/``MarkSnapShot``/``SetSnapShot``/``GoSnapShot`` and their
  codecs: libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:316-563;
  ``snapShotFromInstantStake`` :619-631, ``resetStakePoolsSnapShot`` :608-617,
  ``mkStakePoolSnapShot`` :217-258, ``mkSnapShot`` :589-596, ``mkSetSnapShot``
  :499-516, ``mkGoSnapShot`` :519-521, ``calculatePoolDistr`` :647-667;
* ``ActiveStake``, ``StakeWithDelegation``, ``sumAllActiveStake``,
  ``sumCredentialsCompactActiveStake``, ``resolveActiveInstantStakeCredentials``:
  libs/cardano-ledger-core/src/Cardano/Ledger/State/Stake.hs:104-167, 220-246;
* ``snapTransition``: eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Snap.hs:75-104;
* ``DRepPulser``/``PulsingSnapshot``/``DRepPulsingState``:
  eras/conway/impl/src/Cardano/Ledger/Conway/Governance/DRepPulser.hs:98-172, 250-284,
  436-489; ``setFreshDRepPulsingState``: .../Conway/Governance.hs:462-520;
  ``ConwayGovState`` and its decoder: .../Conway/Governance.hs:247-262, 341-358;
* the reward pulser's ``VMap.splitAt`` over the go snapshot:
  eras/shelley/impl/src/Cardano/Ledger/Shelley/RewardUpdate.hs:300-311.
"""

from __future__ import annotations

import itertools
import os
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping, Set
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary.decoder import (
    decode_list_like,
    decode_map_into,
    decode_rec_d,
    decode_set_into,
    decode_strict_maybe,
    decode_vmap,
    decode_vmap_into,
    match_size,
)
from vibe.cardano.binary.decoding import DecoderErrorCustom, Version
from vibe.cardano.binary.encoder import Encoder, encode_map
from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.core.base_types import NonZero, unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import (
    cred_ord,
    key_hash_obj,
)
from vibe.cardano.ledger.core.state.leios_committee import EMPTY_LEIOS_COMMITTEE
from vibe.cardano.ledger.core.state.snapshots import (
    GoSnapShot,
    MarkSnapShot,
    SetSnapShot,
    SnapShot,
    SnapShots,
    StakePoolSnapShot,
)
from vibe.cardano.ledger.core.state.stake import ActiveStake, StakeWithDelegation
from vibe.cardano.ledger.core.state.state_map import StateMap, StateSet
from vibe.cardano.ledger.core.state_codec import (
    dec_anchor,
    dec_compact_coin,
    dec_credential_key,
    dec_stake_with_delegation,
    enc_credential,
    enc_stake_pool_snap_shot,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import Anchor
from vibe.cardano.ledger.state_store.changelog import DELETED, MISSING
from vibe.cardano.ledger.state_store.rows import (
    ACCOUNTS,
    DREP_DELEGATORS,
    DREPS,
    INSTANT_STAKE,
    POOL_DELEGATORS,
    MapTable,
    _blob_drep,
    _drep_blob,
    cred_key,
    key_cred,
    to_i64,
    to_u64,
)
from vibe.cardano.ledger.state_store.store import ReaderLease, StateStore
from vibe.cardano.ledger.state_store.views import SqliteStateMap, SqliteStateSet
from vibe.core.resource_registry import masked

if TYPE_CHECKING:
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.ledger.core.state.stake_pool import StakePoolState
    from vibe.cardano.ledger.core.state_codec import Interns
    from vibe.cardano.ledger.eras.conway.tx_cert import DRep

__all__ = [
    "DRepPulserAccount",
    "DRepPulserInputs",
    "FrozenGroup",
    "FrozenMap",
    "FrozenSet",
    "StoredPulserGovState",
    "active_stake_split_at",
    "dec_gov_state_into_store",
    "dec_pulser_into_store",
    "dec_snap_shot_into_store",
    "drep_pulser_page",
    "freeze_account_keys",
    "freeze_drep_pulser_inputs",
    "ledger_state_groups",
    "rotate_snapshots",
    "snap_shot_from_instant_stake",
    "stake_pools_snap_shot",
    "stored_snap_shot",
]

_U64 = 1 << 64
_FETCH = 4096
_IN_CHUNK = 500
_POOL_BATCH = 8192  # rows per pool-id assignment of a streamed insert (``_insert_pooled``)
_PARALLEL = min(8, os.cpu_count() or 1)  # reader threads of a boundary aggregation
_MMAP_BYTES = 1 << 40  # capped by SQLite's compile-time SQLITE_MAX_MMAP_SIZE (2 GiB default)

# -- groups and their tables -----------------------------------------------------------


class FrozenGroup:
    """Handle of one frozen table group; the group lives while a handle does (or the anchor refers to it)."""

    __slots__ = ("__weakref__", "gen", "gid", "kind", "store", "tables")

    def __init__(
        self, store: StateStore, gid: int, kind: str, gen: int, tables: Mapping[str, str]
    ) -> None:
        self.store = store
        self.gid = gid
        self.kind = kind
        self.gen = gen
        self.tables = dict(tables)

    def check(self) -> None:
        self.store.check_group(self.gen)

    def __repr__(self) -> str:
        return f"FrozenGroup({self.kind}, gid={self.gid})"


_POOL_ID = "coalesce((SELECT id FROM pool_ids WHERE pool = ?{n}), ?{n})"
"""A pool hash parameter as the pool column stores it: its ``pool_ids`` id, else the hash."""


@dataclass(frozen=True, slots=True)
class GroupTable:
    """One keyed table of a group: ``key BLOB PRIMARY KEY`` plus the value's columns.

    ``pool``: the index in ``to_row``'s tuple of the pool column (a pool's ``pool_ids`` id,
    or its 28-byte hash when the dictionary lacks it; ``StateStore.pool_name`` reads it
    back), or ``None``. ``copy``: the column expressions over a source row ``t`` (and
    ``p``, its pool's ``pool_ids`` row) that copy a store table into this one.
    """

    suffix: str
    columns: tuple[str, ...]
    key_order: Callable[[Any], Any]
    key_blob: Callable[[Any], bytes]
    blob_key: Callable[[bytes], Any]
    to_row: Callable[[Any], tuple[Any, ...]]
    from_row: Callable[[FrozenGroup, bytes, tuple[Any, ...]], Any]
    pool: int | None = None
    copy: str = ""

    def ddl(self) -> str:
        return "key BLOB PRIMARY KEY" + "".join(f", {c}" for c in self.columns)

    def names(self) -> str:
        return ", ".join(c.split()[0] for c in self.columns)

    def insert_sql(self, table: str, verb: str = "INSERT") -> str:
        """``verb INTO table VALUES (...)`` for ``(key bytes, *to_row(v))`` parameters."""
        marks = [f"?{i + 2}" for i in range(len(self.columns))]
        if self.pool is not None:
            marks[self.pool] = _POOL_ID.format(n=self.pool + 2)
        return f"{verb} INTO {table} VALUES (?1, {', '.join(marks)})"

    def copy_join(self) -> str:
        return " LEFT JOIN pool_ids p ON p.pool = t.pool" if self.pool is not None else ""


_SET_DDL = "owner BLOB NOT NULL, member BLOB NOT NULL, PRIMARY KEY (owner, member)"


def _swd_row(s: StakeWithDelegation) -> tuple[Any, ...]:
    return (to_i64(s.swd_stake.un_non_zero.un_compact_coin), bytes(s.swd_delegation))


def _swd_value(g: FrozenGroup, _k: bytes, r: tuple[Any, ...]) -> StakeWithDelegation:
    return StakeWithDelegation(
        unsafe_non_zero(CompactCoin(to_u64(r[0]))), g.store.pool_name(r[1], g.gen)
    )


ACTIVE = GroupTable(
    "active",
    ("stake INTEGER NOT NULL", "pool NOT NULL"),  # pool: a pool_ids id, or the hash
    cred_ord,
    cred_key,
    key_cred,
    _swd_row,
    _swd_value,
    pool=1,
)
"""``ssActiveStake``: ``VMap VB VS (Credential Staking) StakeWithDelegation`` (Stake.hs:146-148)."""

STAKE_DDL = {"active": ACTIVE.ddl(), "pools": "key BLOB PRIMARY KEY, snap BLOB NOT NULL"}


def _from_map_table(t: MapTable) -> Callable[[FrozenGroup, bytes, tuple[Any, ...]], Any]:
    def from_row(g: FrozenGroup, k: bytes, r: tuple[Any, ...]) -> Any:
        return t.from_row(g.store, k, r)

    return from_row


def _drep_value(g: FrozenGroup, k: bytes, r: tuple[Any, ...]) -> Any:
    from vibe.cardano.ledger.eras.conway.state.vstate import DRepState

    return DRepState(
        r[0],
        None if r[1] is None else Anchor(r[1], r[2]),
        CompactCoin(to_u64(r[3])),
        FrozenSet(g, "drep_delegators", k),
    )


@dataclass(frozen=True, slots=True)
class DRepPulserAccount:
    """What the DRep pulser reads of one ``dpAccounts`` entry (a Conway ``AccountState``).

    ``computeDRepDistr`` reads ``balanceAccountStateL``, ``stakePoolDelegationAccountStateL``
    and ``dRepDelegationAccountStateL`` (DRepPulser.hs:200-242); ``defaultStakePoolVote``,
    through ``reAccounts``, the DRep delegation (Governance.hs:564-581); ``done`` and
    ``pulseM`` the size and key order (DRepPulser.hs:293-300). Nothing reads the deposit,
    and a pulser is never encoded (``DRPulsing`` is written as ``DRComplete`` of
    ``finishDRepPulser``, DRepPulser.hs:468-472), so the boundary copy leaves it out. The
    field names are ``ConwayAccountState``'s.
    """

    balance: CompactCoin
    stake_pool_delegation: KeyHash | None
    drep_delegation: DRep | None


def _pulser_account_row(s: Any) -> tuple[Any, ...]:
    pool = s.stake_pool_delegation
    return (
        to_i64(s.balance.un_compact_coin),
        None if pool is None else bytes(pool),
        _drep_blob(s.drep_delegation),
    )


def _pulser_account_value(_g: FrozenGroup, _k: bytes, r: tuple[Any, ...]) -> DRepPulserAccount:
    return DRepPulserAccount(
        CompactCoin(to_u64(r[0])), None if r[1] is None else r[1], _blob_drep(r[2])
    )


P_ACCOUNTS = GroupTable(
    "accounts",
    ("balance INTEGER NOT NULL", "pool BLOB", "drep BLOB"),  # pool: the key hash, or NULL
    cred_ord,
    cred_key,
    key_cred,
    _pulser_account_row,
    _pulser_account_value,
    copy="t.balance, t.pool, t.drep",
)
"""``dpAccounts`` (DRepPulser.hs:250-284), narrow. No pool ids (Elder, 2026-12-23)."""
P_INSTANT_STAKE = GroupTable(
    "instant_stake",
    INSTANT_STAKE.columns,
    cred_ord,
    cred_key,
    key_cred,
    INSTANT_STAKE.to_row,
    _from_map_table(INSTANT_STAKE),
    copy="t.coin",
)
P_DREPS = GroupTable(
    "dreps",
    DREPS.columns,
    cred_ord,
    cred_key,
    key_cred,
    DREPS.to_row,
    _drep_value,
    copy="t.expiry, t.anchor_url, t.anchor_hash, t.deposit",
)

PULSER_DDL = {
    "accounts": P_ACCOUNTS.ddl(),
    "instant_stake": P_INSTANT_STAKE.ddl(),
    "dreps": P_DREPS.ddl(),
    "drep_delegators": _SET_DDL,
}
PULSING_SNAPSHOT_DDL = {"dreps": P_DREPS.ddl(), "drep_delegators": _SET_DDL}
RUPD_DDL = {"active": ACTIVE.ddl(), "addrs": _SET_DDL}
"""A reward pulser's own tables (M7.4.15b): a decoded ``RSLP``'s balance (``active``, the
go snapshot's columns) and ``fvAddrsRew`` (``addrs``, one owner, :data:`_ADDRS_OWNER`)."""
_ADDRS_OWNER = b""


# -- read-only views -------------------------------------------------------------------


def _scan(
    g: FrozenGroup, sql: str, params: tuple[Any, ...]
) -> tuple[list[Any], Callable[[], list[Any]], ReaderLease]:
    """A read transaction on a scan connection: first batch, fetch, lease."""
    store = g.store
    with store._lock:
        g.check()
        lease, db = store._lease()  # masked: the pop and its lease (m7.8.16b part b)
        try:
            db.execute("BEGIN")
            cur = db.execute(sql, params)
            store._track(db, cur)
            first = cur.fetchmany(_FETCH)
        except BaseException:
            lease.release()
            raise
    return first, lambda: store._fetch(db, cur, _FETCH), lease


def _stream(first: list[Any], fetch: Callable[[], list[Any]], lease: ReaderLease) -> Iterator[Any]:
    try:
        batch = first
        while batch:
            yield from batch
            batch = fetch()
    finally:
        lease.release()


class FrozenMap[K, V](StateMap[K, V]):
    """A read-only map over one table of a frozen group, in Haskell ``Ord``.

    ``after``: a lower bound (exclusive) on the key bytes, the suffix ``VMap.splitAt``
    leaves. Mutations raise ``TypeError``: a snapshot is immutable (``copy`` is the map
    itself, as sharing a persistent map is in Haskell).
    """

    __slots__ = ("_after", "_group", "_n", "_spec")

    def __init__(
        self,
        group: FrozenGroup,
        spec: GroupTable,
        n: int | None = None,
        after: bytes | None = None,
    ) -> None:
        self._group = group
        self._spec = spec
        self._n = n
        self._after = after

    @property
    def group(self) -> FrozenGroup:
        return self._group

    @property
    def key_order(self) -> Callable[[K], Any]:
        return self._spec.key_order

    def _table(self) -> str:
        return self._group.tables[self._spec.suffix]

    def _where(self) -> tuple[str, tuple[Any, ...]]:
        return ("", ()) if self._after is None else (" WHERE key > ?", (self._after,))

    def read_blob(self, kb: bytes) -> Any:
        """The value at key bytes ``kb``, or ``MISSING``."""
        g = self._group
        store = g.store
        if self._after is not None and kb <= self._after:
            return MISSING
        with store._lock:
            g.check()
            r = store._db.execute(
                f"SELECT {self._spec.names()} FROM {self._table()} WHERE key = ?", (kb,)
            ).fetchone()
        return MISSING if r is None else self._spec.from_row(g, kb, r)

    def __getitem__(self, k: K) -> V:
        try:
            kb = self._spec.key_blob(k)
        except AttributeError, TypeError:
            raise KeyError(k) from None
        v = self.read_blob(kb)
        if v is MISSING:
            raise KeyError(k)
        return v  # type: ignore[no-any-return]

    def __contains__(self, k: object) -> bool:
        try:
            kb = self._spec.key_blob(k)
        except AttributeError, TypeError:
            return False
        return self.read_blob(kb) is not MISSING

    def __len__(self) -> int:
        if self._n is None:
            g = self._group
            where, params = self._where()
            with g.store._lock:
                g.check()
                r = g.store._db.execute(f"SELECT count(*) FROM {self._table()}{where}", params)
                self._n = int(r.fetchone()[0])
        return self._n

    def __iter__(self) -> Iterator[K]:
        return (k for k, _v in self.ordered_items())

    def ordered_rows(self) -> Iterator[tuple[Any, ...]]:
        """``(key bytes, *columns)`` in key order: the raw rows, for SQL-shaped consumers.

        Raw: a pool-id column (``GroupTable.pool``: ``active``'s only) holds a ``pool_ids``
        id (or the hash of a pool the dictionary lacks), not the pool; ``ordered_items``
        names it (``StateStore.pool_name``).
        """
        where, params = self._where()
        sql = f"SELECT key, {self._spec.names()} FROM {self._table()}{where} ORDER BY key"
        return _stream(*_scan(self._group, sql, params))

    def ordered_items(self) -> Iterator[tuple[K, V]]:
        g, blob_key, from_row = self._group, self._spec.blob_key, self._spec.from_row
        return ((blob_key(r[0]), from_row(g, r[0], r[1:])) for r in self.ordered_rows())

    def split_at(self, n: int) -> tuple[list[tuple[K, V]], FrozenMap[K, V]]:
        """``VMap.splitAt n``: the first ``n`` entries, and the map of the rest."""
        it = self.ordered_rows()
        head: list[tuple[K, V]] = []
        last = self._after
        g, blob_key, from_row = self._group, self._spec.blob_key, self._spec.from_row
        try:
            for r in it:
                if len(head) >= n:
                    break
                head.append((blob_key(r[0]), from_row(g, r[0], r[1:])))
                last = r[0]
        finally:
            it.close()  # type: ignore[attr-defined]
        rest = len(self) - len(head)
        return head, FrozenMap(self._group, self._spec, rest, last)

    # -- immutable -----------------------------------------------------------------------

    def __setitem__(self, k: K, v: V) -> None:
        raise TypeError("a frozen snapshot table is immutable")

    def __delitem__(self, k: K) -> None:
        raise TypeError("a frozen snapshot table is immutable")

    def apply_delta(self, delta: Mapping[K, V | None]) -> None:
        raise TypeError("a frozen snapshot table is immutable")

    def copy(self) -> FrozenMap[K, V]:
        return self

    def __repr__(self) -> str:
        return f"FrozenMap({self._table()}, after={self._after!r})"

    def __reduce__(self) -> Any:
        raise TypeError("a store-backed snapshot cannot be pickled; encode the ledger state")


class FrozenSet[A](StateSet[A]):
    """One owner's read-only set (a DRep's delegators) in a frozen group's set table."""

    __slots__ = ("_group", "_n", "_owner", "_suffix")

    def __init__(self, group: FrozenGroup, suffix: str, owner: bytes) -> None:
        self._group = group
        self._suffix = suffix
        self._owner = owner
        self._n: int | None = None

    @property
    def group(self) -> FrozenGroup:
        return self._group

    @property
    def key_order(self) -> Callable[[A], Any]:
        return cred_ord

    def _table(self) -> str:
        return self._group.tables[self._suffix]

    def __contains__(self, x: object) -> bool:
        try:
            mb = cred_key(x)  # type: ignore[arg-type]
        except AttributeError, TypeError:
            return False
        g = self._group
        with g.store._lock:
            g.check()
            r = g.store._db.execute(
                f"SELECT 1 FROM {self._table()} WHERE owner = ? AND member = ?", (self._owner, mb)
            ).fetchone()
        return r is not None

    def __len__(self) -> int:
        if self._n is None:
            g = self._group
            with g.store._lock:
                g.check()
                r = g.store._db.execute(
                    f"SELECT count(*) FROM {self._table()} WHERE owner = ?", (self._owner,)
                ).fetchone()
            self._n = int(r[0])
        return self._n

    def __iter__(self) -> Iterator[A]:
        return self.ordered()

    def ordered(self) -> Iterator[A]:
        sql = f"SELECT member FROM {self._table()} WHERE owner = ? ORDER BY member"
        return (key_cred(r[0]) for r in _stream(*_scan(self._group, sql, (self._owner,))))

    def with_delta(self, delta: Mapping[A, bool]) -> StateSet[A]:
        raise TypeError("a frozen snapshot set is immutable")

    def __repr__(self) -> str:
        return f"FrozenSet({self._table()}, owner={self._owner.hex()})"

    def __reduce__(self) -> Any:
        raise TypeError("a store-backed snapshot cannot be pickled; encode the ledger state")


# -- helpers ---------------------------------------------------------------------------


def _store_map(m: Any, table: MapTable, store: StateStore) -> bool:
    return isinstance(m, SqliteStateMap) and m.table is table and m.node.lineage.store is store


def _dirty_table(db: sqlite3.Connection, keys: Iterable[bytes]) -> str:
    """Fill the connection's temp table of keys changed since the anchor; its name."""
    db.execute("CREATE TEMP TABLE IF NOT EXISTS snap_dirty (key BLOB PRIMARY KEY) WITHOUT ROWID")
    db.execute("DELETE FROM temp.snap_dirty")
    db.executemany("INSERT INTO temp.snap_dirty VALUES (?)", ((k,) for k in keys))
    return "temp.snap_dirty"


def _read_parallel(store: StateStore, queries: list[tuple[str, tuple[Any, ...]]]) -> list[Any]:
    """Run read-only queries side by side, one leased reader connection and thread each.

    ``sqlite3`` releases the GIL while a statement runs, and each reader maps the store
    file (``mmap_size``) for the duration, so the queries scale with the cores instead
    of queueing on ``pread``: on the 1.3 M-account benchmark the per-pool join takes
    0.71 s on one mapped reader and 0.18 s on four (unmapped, 1.5-1.8 s however many).
    The readers see the last committed state: the caller commits what they read first.

    Approved by Elder Millenial on 2026-12-22 as store-internal SQLite configuration (no
    new technology), bounded: at most ``_PARALLEL`` readers, each mapped and holding one
    read transaction for one statement of one epoch-boundary aggregation, then unmapped
    and released. The pages a mapped reader touches are the page cache's (file pages,
    counted by ``memory.current`` mapped or not), not anonymous memory; the boundary
    probe reports the anon peak and ``memory.current`` with them on.
    """
    leases: list[tuple[ReaderLease, sqlite3.Connection]] = []
    try:
        with store._lock:
            store._check_open()
            for _ in queries:  # each masked: the pop and its lease (m7.8.16b part b)
                leases.append(store._lease())
        dbs = [db for _lease, db in leases]
        for db in dbs:
            store._mapped.add(db)  # first: its hand-back unmaps it (``StateStore._release``)
            db.execute(f"PRAGMA mmap_size={_MMAP_BYTES}")

        def one(db: sqlite3.Connection, q: str, args: tuple[Any, ...]) -> list[Any]:
            # under the connection's scan lock, as ``StateStore._fetch``: a fresh load's
            # ``_close_readers`` then waits for the statement instead of closing under it
            lock = store._scan_locks.get(db)
            if lock is None:
                raise sqlite3.ProgrammingError("reader closed: a fresh load replaced the store")
            with lock:
                return db.execute(q, args).fetchall()

        if len(queries) == 1:
            return [one(dbs[0], *queries[0])]
        # The pool runs masked from its first ``submit`` to its shutdown (M7.7.12f row 15): a
        # throw that landed in ``submit`` left ``concurrent.futures``' process-wide
        # ``_global_shutdown_lock`` held (every later ``submit`` and ``asyncio.to_thread``
        # then blocked), and one that landed in a ``result`` wait left the future's
        # ``Condition`` held by this thread, so the worker's ``set_result`` and the
        # pool's ``shutdown(wait=True)`` deadlocked. Masked, a throw is raised once the pool
        # has shut down. That costs no cancel latency: the statements cannot be interrupted
        # and the shutdown joins the workers either way (Haskell: ``mapConcurrently``'s
        # ``withAsync``s cancel their children and wait for them, ``uninterruptibleCancel``).
        with masked(), ThreadPoolExecutor(len(queries)) as ex:
            futs = [ex.submit(one, db, q, a) for db, (q, a) in zip(dbs, queries, strict=True)]
            return [f.result() for f in futs]
    finally:
        # Follow-up 2 (Elder, 2026-12-24): every lease handed back, whatever lands where. Each
        # hand-back unmaps its connection (``StateStore._release``, the finaliser's path too),
        # and the loop is the store's redo pattern (``state_store.store``, top of the module):
        # a throw in one ``release`` is raised after the others, which before were left to
        # their finalisers, still mapped. ``release`` is idempotent (a lease gives its
        # connection back once).
        landed: BaseException | None = None
        while True:
            try:
                while leases:
                    leases[-1][0].release()
                    leases.pop()
            except Exception:
                if landed is None:
                    raise
            except BaseException as e:
                landed = e
                continue
            break
        if landed is not None:
            try:
                raise landed
            finally:
                landed = None  # no cycle through this frame (the redo pattern)


def _mapped_reads[T](store: StateStore, body: Callable[[], T]) -> T:
    """Run ``body()`` (a boundary aggregation) with the store file read through ``mmap``.

    The joins of an aggregation touch every page of the account, instant-stake and
    delegator tables, in key order but not sequentially; with SQLite's 16 MiB page
    cache each miss is a ``pread``. Mapped, the same pages are read in place (the page
    cache holds them either way; cgroup ``memory.current`` counts them either way, as
    file pages); about 2-3x faster on the 1.3 M-account benchmark. Unmapped again
    afterwards, so the node's idle ``RssFile`` is unchanged. Under the store's lock, as
    every statement on its connection. Approved with the parallel readers
    (``_read_parallel``) by Elder Millenial on 2026-12-22: store-internal and bounded by
    the build it wraps.

    A function, not a ``@contextmanager`` (Elder's decision 1, 2026-12-24;
    ``StateStore.loading``): a throw in contextlib's frames left the generator suspended
    holding ``_lock``, the writer mapped. The map is set inside the ``try`` and reset in the
    redo pattern, masked, so no throw leaves the writer mapped.
    """
    with store._lock:
        db = store._db
        try:
            db.execute(f"PRAGMA mmap_size={_MMAP_BYTES}")
            return body()
        finally:
            landed: BaseException | None = None  # the redo pattern (``state_store.store``)
            while True:
                try:
                    with store._lock.masked():
                        db.execute("PRAGMA mmap_size=0")
                except Exception:
                    if landed is None:
                        raise
                except BaseException as e:
                    landed = e
                    continue
                break
            if landed is not None:
                try:
                    raise landed
                finally:
                    landed = None  # no cycle through this frame (the redo pattern)


def _lookup_stakes(db: sqlite3.Connection, table: str, kbs: list[bytes]) -> dict[bytes, int]:
    """Stake (as ``Word64``) of each key of ``kbs`` present in the active-stake table."""
    out: dict[bytes, int] = {}
    for i in range(0, len(kbs), _IN_CHUNK):
        chunk = kbs[i : i + _IN_CHUNK]
        q = f"SELECT key, stake FROM {table} WHERE key IN ({','.join('?' * len(chunk))})"
        for k, s in db.execute(q, chunk):
            out[k] = to_u64(s)
    return out


def _insert(store: StateStore, sql: str, rows: Iterable[tuple[Any, ...]]) -> None:
    store._insert_rows(sql, rows)


def _insert_pooled(
    store: StateStore, spec: GroupTable, sql: str, rows: Iterable[tuple[Any, ...]]
) -> None:
    """Insert ``(key, *to_row)`` rows of a table with a pool column, batch by batch.

    Each batch's new pools get their ``pool_ids`` first, in the same transaction, so the
    batch stores ids (``_POOL_ID``) instead of hashes. For streams of unknown pools (a
    snapshot being decoded); the epoch boundary assigns its ids up front.
    """
    assert spec.pool is not None
    at = spec.pool + 1
    seen: set[bytes] = set()
    for batch in itertools.batched(rows, _POOL_BATCH):
        new = {r[at] for r in batch if r[at] is not None} - seen
        if new:
            store.assign_pool_ids(sorted(new))
            seen |= new
        _insert(store, sql, batch)


# -- mark: snapShotFromInstantStake ----------------------------------------------------


def _fill_active_stake(
    store: StateStore, g: FrozenGroup, instant_stake: Any, accounts: Any, pools: Iterable[Any]
) -> None:
    """``resolveInstantStake`` into the group's ``active`` table (Stake.hs:220-246).

    Store-backed Conway accounts and instant stake: one ``INSERT ... SELECT`` over the
    anchor rows (the epoch scan, in SQL), the credentials changed since the anchor
    recomputed from the version's values. Anything else: the record's own
    ``resolve_instant_stake``, inserted row by row. ``pools`` (the registered pools)
    and the pools the changed credentials name get their ``pool_ids`` first, so the
    rows store ids; a delegation to a pool outside the dictionary keeps the hash.
    """
    name = g.tables["active"]
    db = store._db
    acc = getattr(accounts, "accounts_map", None)
    ist = getattr(instant_stake, "instant_stake_credentials", None)
    sql = ACTIVE.insert_sql(name)
    if not (_store_map(acc, ACCOUNTS, store) and _store_map(ist, INSTANT_STAKE, store)):
        active = instant_stake.resolve_instant_stake(accounts).un_active_stake
        rows = sorted((cred_key(c), *_swd_row(s)) for c, s in active.items())
        store.assign_pool_ids(sorted({bytes(p) for p in pools} | {r[2] for r in rows}))
        _insert(store, sql, rows)
        return
    alin, slin = acc.node.lineage, ist.node.lineage
    acum = alin.cumulative(acc.node)
    scum = slin.cumulative(ist.node)
    dirty = set(acum) | set(scum)
    tmp = _dirty_table(db, dirty) if dirty else None
    # the anchor's (balance, pool) and coin of the changed keys the diffs do not hold:
    # one join each, raw columns (no record is decoded)
    adisk: dict[bytes, tuple[int, bytes | None]] = {}
    sdisk: dict[bytes, int] = {}
    if tmp is not None and not alin.fresh:
        q = f"SELECT t.key, t.balance, t.pool FROM {ACCOUNTS.name} t JOIN {tmp} d ON d.key = t.key"
        adisk = {k: (to_u64(b), pl) for k, b, pl in db.execute(q) if k not in acum}
    if tmp is not None and not slin.fresh:
        q = f"SELECT t.key, t.coin FROM {INSTANT_STAKE.name} t JOIN {tmp} d ON d.key = t.key"
        sdisk = {k: to_u64(c) for k, c in db.execute(q) if k not in scum}
    over: list[tuple[bytes, int, bytes]] = []
    for kb in sorted(dirty):  # same rules as resolve_instant_stake / ledger.active_stake
        a = acum.get(kb, MISSING)
        if a is MISSING:
            bal, pool = adisk.get(kb, (0, None))
        elif a is DELETED:
            continue
        else:
            bal = a.balance.un_compact_coin
            pool = None if a.stake_pool_delegation is None else bytes(a.stake_pool_delegation)
        if pool is None:  # no account (deleted or absent), or not delegated to a pool
            continue
        c = scum.get(kb, MISSING)
        coin = sdisk.get(kb) if c is MISSING else None if c is DELETED else c.un_compact_coin
        if coin is not None:
            total = (coin + bal) % _U64
        elif bal != 0:
            total = bal
        else:
            continue
        over.append((kb, to_i64(total), pool))
    store.assign_pool_ids(sorted({bytes(p) for p in pools} | {r[2] for r in over}))
    if not alin.fresh:
        excl = f" AND a.key NOT IN (SELECT key FROM {tmp})" if tmp else ""
        pid = "coalesce(p.id, a.pool) FROM"  # the pool's id, else its hash
        join = " LEFT JOIN pool_ids p ON p.pool = a.pool"
        if slin.fresh:  # no instant stake rows on disk
            copy = (
                f"INSERT INTO {name} SELECT a.key, a.balance, {pid} {ACCOUNTS.name} a{join}"
                f" WHERE a.pool IS NOT NULL AND a.balance != 0{excl}"
            )
        else:
            # Word64 sums: the columns hold two's-complement int64s, so the int64 sum is
            # the Word64 sum mod 2^64 unless SQLite overflows (it then makes a REAL,
            # which _total_active_stake detects and _repair_overflows recomputes)
            copy = (
                f"INSERT INTO {name} SELECT a.key,"
                f" CASE WHEN s.coin IS NULL THEN a.balance ELSE s.coin + a.balance END, {pid}"
                f" {ACCOUNTS.name} a LEFT JOIN {INSTANT_STAKE.name} s ON s.key = a.key{join}"
                f" WHERE a.pool IS NOT NULL AND (s.coin IS NOT NULL OR a.balance != 0){excl}"
            )
        db.execute(copy)
    if over:
        db.executemany(sql, over)


def _repair_overflows(
    store: StateStore, g: FrozenGroup, instant_stake: Any, accounts: Any
) -> None:
    """Recompute exactly the rows whose SQL sum overflowed int64 (a ``REAL``)."""
    name = g.tables["active"]
    db = store._db
    bad = [r[0] for r in db.execute(f"SELECT key FROM {name} WHERE typeof(stake) != 'integer'")]
    acc = accounts.accounts_map
    ist = instant_stake.instant_stake_credentials
    for kb in bad:
        c = key_cred(kb)
        a = acc[c]
        s = ist.get(c)
        total = (a.balance.un_compact_coin + (0 if s is None else s.un_compact_coin)) % _U64
        db.execute(f"UPDATE {name} SET stake = ? WHERE key = ?", (to_i64(total), kb))


def _total_active_stake(store: StateStore, g: FrozenGroup) -> tuple[int, int, bool]:
    """``sumAllActiveStake`` (an ``Integer`` sum, no wrap; Stake.hs:157-160), the row count,
    and whether every stake is an integer (no SQL overflow to repair).
    """
    name = g.tables["active"]
    db = store._db
    try:
        total, lo, n, reals = db.execute(
            f"SELECT sum(stake), min(stake), count(*), sum(typeof(stake) != 'integer') FROM {name}"
        ).fetchone()
    except sqlite3.OperationalError as e:  # integer overflow in sum()
        if "overflow" not in str(e):
            raise
        total, lo, n, reals = None, None, None, None
    if reals:
        return 0, int(n), False
    if n is None or not isinstance(total, int) or (lo is not None and lo < 0):
        total = 0
        n = 0
        for (s,) in db.execute(f"SELECT stake FROM {name}"):
            total += to_u64(s)
            n += 1
    return int(total or 0), int(n), True


def _pool_sums(
    store: StateStore, g: FrozenGroup
) -> tuple[dict[bytes, int | None], dict[bytes, int]]:
    """Per pool id: the anchor delegators' active stake (``None``: recompute) and count.

    ``sumCredentialsCompactActiveStake`` over the anchor's ``spsDelegators`` rows: a join
    of ``pool_delegators`` with the group's committed ``active`` table, split by owner
    range over parallel readers (``_read_parallel``). A pool whose sum overflowed int64
    or met a negative (>= 2^63) stake is ``None``: ``_pool_stake`` sums it in Python.
    """
    name = g.tables["active"]
    db = store._db
    counts = {
        o: int(c)
        for o, c in db.execute(
            f"SELECT owner, count(*) FROM {POOL_DELEGATORS.name} GROUP BY owner"
        )
    }
    owners = sorted(counts)
    n = max(1, min(_PARALLEL, len(owners) // 64))
    bounds = [owners[i * len(owners) // n] for i in range(n)] if owners else []
    q = (
        f"SELECT d.owner, sum(a.stake), min(a.stake) FROM {POOL_DELEGATORS.name} d"
        f" JOIN {name} a ON a.key = d.member WHERE d.owner >= ?{{hi}} GROUP BY d.owner"
    )
    queries = [
        (q.format(hi=" AND d.owner < ?" if i + 1 < n else ""), (lo, *bounds[i + 1 : i + 2]))
        for i, lo in enumerate(bounds)
    ]
    sums: dict[bytes, int | None] = {}
    try:
        for part in _read_parallel(store, queries) if queries else []:
            for owner, s, lo in part:
                sums[owner] = s if isinstance(s, int) and lo >= 0 else None
    except sqlite3.OperationalError as e:  # integer overflow: every pool by lookups
        if "overflow" not in str(e):
            raise
        sums = dict.fromkeys(owners)
    return sums, counts


def _pool_stake(
    store: StateStore,
    g: FrozenGroup,
    pool_id: bytes,
    delegators: Set[Credential],
    sums: dict[bytes, int | None],
    counts: dict[bytes, int],
) -> tuple[int, int]:
    """``sumCredentialsCompactActiveStake activeStake spsDelegators`` (a ``Word64`` sum)
    and ``Set.size spsDelegators`` (SnapShots.hs:241, 258).
    """
    name = g.tables["active"]
    db = store._db
    s = delegators
    if (
        isinstance(s, SqliteStateSet)
        and s.table is POOL_DELEGATORS
        and s.node.lineage.store is store
        and not s.node.lineage.fresh
        and s.owner == pool_id
        and sums.get(pool_id, 0) is not None
    ):
        lin = s.node.lineage
        cum = lin.cumulative(s.node)
        stake = sums.get(pool_id) or 0
        n = counts.get(pool_id, 0)
        if cum:
            on_disk = store.existing_members(POOL_DELEGATORS, pool_id, list(cum))
            add = [k for k, v in cum.items() if v is not DELETED and k not in on_disk]
            rem = [k for k, v in cum.items() if v is DELETED and k in on_disk]
            look = _lookup_stakes(db, name, add + rem)
            stake += sum(look.get(k, 0) for k in add) - sum(look.get(k, 0) for k in rem)
            n += len(add) - len(rem)
        return stake % _U64, n
    members = [cred_key(c) for c in s]
    look = _lookup_stakes(db, name, members)
    return sum(look.values()) % _U64, len(s)


def _reset_stake_pools_snap_shot(
    store: StateStore,
    g: FrozenGroup,
    stake_pools: Mapping[KeyHash, StakePoolState],
    total: NonZero[Coin],
) -> dict[KeyHash, StakePoolSnapShot]:
    """``resetStakePoolsSnapShot``: ``mkStakePoolSnapShot`` of every registered pool
    (SnapShots.hs:217-258, 608-617). The per-pool stake sums run in SQL.
    """
    name = g.tables["active"]
    db = store._db
    sums, counts = _pool_sums(store, g)
    tot_int = total.un_non_zero.un_coin
    out: dict[KeyHash, StakePoolSnapShot] = {}
    for pool_id in sorted(stake_pools, key=bytes):
        sps = stake_pools[pool_id]
        stake, n = _pool_stake(store, g, bytes(pool_id), sps.sps_delegators, sums, counts)
        owners = frozenset(o for o in sps.sps_owners if key_hash_obj(o) in sps.sps_delegators)
        own = _lookup_stakes(db, name, [cred_key(key_hash_obj(o)) for o in owners])
        out[pool_id] = StakePoolSnapShot(
            spss_stake=CompactCoin(stake),
            spss_stake_ratio=Fraction(stake, tot_int),
            spss_self_delegated_owners=owners,
            spss_self_delegated_owners_stake=Coin(sum(own.values()) % _U64),
            spss_vrf=sps.sps_vrf,
            spss_bls_key=sps.sps_bls_key,
            spss_pledge=sps.sps_pledge,
            spss_cost=sps.sps_cost,
            spss_margin=sps.sps_margin,
            spss_num_delegators=n,
            spss_account_id=sps.sps_account_id,
        )
    return out


def _write_pools(
    store: StateStore, g: FrozenGroup, pools: Mapping[KeyHash, StakePoolSnapShot]
) -> None:
    rows = []
    for pid, spss in pools.items():
        e = Encoder(Version(9))
        enc_stake_pool_snap_shot(e, spss)
        rows.append((bytes(pid), e.result()))
    store._db.executemany(f"INSERT INTO {g.tables['pools']} VALUES (?, ?)", rows)


def _coin_non_zero(total: int) -> NonZero[Coin]:
    """``nonZeroOr`` 1 (Stake.hs:158-159)."""
    return unsafe_non_zero(Coin(total if total != 0 else 1))


def snap_shot_from_instant_stake(
    instant_stake: Any, dstate: Any, pstate: Any, store: StateStore
) -> SnapShot:
    """``snapShotFromInstantStake`` (SnapShots.hs:619-631) into a new ``stake`` group.

    ``mkSnapShot`` of the resolved active stake, then ``resetStakePoolsSnapShot`` over
    every pool in ``psStakePools``. The active stake is a table; the per-pool snapshot
    is in RAM (and copied into the group's ``pools`` table).
    """
    accounts = dstate.ds_accounts
    # The store's lock is held throughout. Step 2 reads the anchor's delegator rows (SQL
    # sums) and corrects them with the sets' diffs over the anchor; a flush on another
    # thread (the LedgerDB's) that moved the anchor in between would mix two anchors
    # (test_stake_snapshot_adversarial.py). The parallel readers take no store lock.
    with store._lock:
        # 1. the active stake, committed with the group's registry row: the parallel
        #    readers of step 2 see only committed rows. A crash before the flush that
        #    records the group leaves an orphan, which the next open drops.
        def fill(g: FrozenGroup) -> tuple[FrozenGroup, int, int]:
            _fill_active_stake(store, g, instant_stake, accounts, pstate.ps_stake_pools)
            total, n, ok = _total_active_stake(store, g)
            if not ok:
                _repair_overflows(store, g, instant_stake, accounts)
                total, n, ok = _total_active_stake(store, g)
            store.set_group_totals(g.gid, total, n)
            return g, total, n

        g, total, n = _mapped_reads(
            store, lambda: store.building("stake", STAKE_DDL, fill, release=False)
        )
        try:
            # 2. the rows into the database file (a mapped reader maps the file, not the
            #    WAL), then the per-pool sums on parallel readers
            store._db.execute("PRAGMA wal_checkpoint(PASSIVE)")
            nz = _coin_non_zero(total)
            pools = _reset_stake_pools_snap_shot(store, g, pstate.ps_stake_pools, nz)
            # 3. the per-pool snapshots, so that the group is self-contained. Review of the
            #    final follow-ups of m7.8.16b part b (VNODE-660): ``BEGIN`` and ``COMMIT``
            #    inside the ``try`` and the rollback in the redo pattern, masked, as
            #    ``StateStore.building``'s. With the ``BEGIN`` before the ``try`` a throw at
            #    its return left the transaction open, and the ``finally``'s release then
            #    raised "database table is locked" in place of the throw. The handler
            #    rolls back whatever transaction is open, so none may be open before the
            #    ``BEGIN`` (none can be today: this runs under ``_lock``, outside loads,
            #    after ``building`` committed its own).
            if store._db.in_transaction:
                raise RuntimeError("a transaction is already open on the store's writer")
            try:
                store._db.execute("BEGIN IMMEDIATE")
                _write_pools(store, g, pools)
                store._db.execute("COMMIT")
            except BaseException:
                landed: BaseException | None = None  # the redo pattern (``state_store.store``)
                while True:
                    try:
                        with store._lock.masked():  # a ``bracket`` release
                            if store._db.in_transaction:
                                store._db.execute("ROLLBACK")
                    except Exception:
                        if landed is None:
                            raise
                    except BaseException as e:
                        landed = e
                        continue
                    break
                if landed is not None:
                    try:
                        raise landed
                    finally:
                        landed = None  # no cycle through this frame (the redo pattern)
                raise
        finally:
            store._release_bulk_pages()
    return SnapShot(ActiveStake(FrozenMap(g, ACTIVE, n)), nz, pools)


def _materialize_snap_shot(
    store: StateStore,
    active: Mapping[Credential, StakeWithDelegation],
    pools: Mapping[KeyHash, StakePoolSnapShot],
) -> SnapShot:
    """An in-memory snapshot's rows written into a new ``stake`` group."""

    def fill(g: FrozenGroup) -> tuple[FrozenGroup, int, int]:
        _insert_pooled(
            store,
            ACTIVE,
            ACTIVE.insert_sql(g.tables["active"], "INSERT OR REPLACE"),
            sorted((cred_key(c), *_swd_row(s)) for c, s in active.items()),
        )
        total, n, _ok = _total_active_stake(store, g)
        store.set_group_totals(g.gid, total, n)
        _write_pools(store, g, pools)
        return g, total, n

    g, total, n = store.building("stake", STAKE_DDL, fill)
    return SnapShot(ActiveStake(FrozenMap(g, ACTIVE, n)), _coin_non_zero(total), pools)


def stored_snap_shot(g: FrozenGroup) -> SnapShot:
    """The ``SnapShot`` a ``stake`` group holds (reattaching the anchor's after a restart).

    ``ssTotalActiveStake`` and the size come from the registry (``set_group_totals``,
    written with the table): no row of ``active`` is read until a consumer streams it.
    """
    with g.store._lock:
        g.check()
        total, n = g.store.group_totals(g.gid)
    return SnapShot(
        ActiveStake(FrozenMap(g, ACTIVE, n)), _coin_non_zero(total), stake_pools_snap_shot(g)
    )


def stake_pools_snap_shot(g: FrozenGroup) -> dict[KeyHash, StakePoolSnapShot]:
    """The ``pools`` table of a ``stake`` group, decoded (a self-contained group's RAM part)."""
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.ledger.core.state_codec import Interns, dec_stake_pool_snap_shot

    with g.store._lock:
        g.check()
        rows = g.store._db.execute(
            f"SELECT key, snap FROM {g.tables['pools']} ORDER BY key"
        ).fetchall()
    ix = Interns()
    return {k: dec_stake_pool_snap_shot(VersionedDecoder(v, 9), ix) for k, v in rows}


# -- decode (a NewEpochState loaded with a store) --------------------------------------


def _joined[T](store: StateStore, d: Any, body: Callable[[], T]) -> T:
    """``body()`` joining the enclosing load (input progress for its staged commits), if any."""
    if store._in_load:
        return store.loading(body, fresh=False, position=d.offset)
    return body()


def dec_snap_shot_into_store(d: VersionedDecoder, ix: Interns) -> SnapShot:
    """``DecShareCBOR SnapShot`` (SnapShots.hs:341-369) streaming ``ssActiveStake`` into a group.

    The 2-field form streams (``decodeVMap``: a duplicate key fails at every version,
    after the whole map); the pre-1.23 3-field form is decoded in memory, then written.
    The bytes accepted and rejected are ``state_codec.dec_snap_shot``'s.
    """
    from vibe.cardano.ledger.core.state_codec import (
        _dec_pools_snap_shot,
        dec_snap_shot_old_fields,
    )

    store: StateStore = ix.store
    n = d.decode_list_len()
    if n == 2:

        def fill(g: FrozenGroup) -> SnapShot:
            name = g.tables["active"]
            sql = ACTIVE.insert_sql(name, "INSERT OR REPLACE")

            def sink(it: Iterator[tuple[bytes, StakeWithDelegation]]) -> int:
                _insert_pooled(store, ACTIVE, sql, ((kb, *_swd_row(s)) for kb, s in it))
                return int(store._db.execute(f"SELECT count(*) FROM {name}").fetchone()[0])

            size = decode_vmap_into(
                d, dec_credential_key, lambda d, _k: dec_stake_with_delegation(d, ix), sink
            )
            pools = _dec_pools_snap_shot(d, ix)
            total, _n, _ok = _total_active_stake(store, g)
            store.set_group_totals(g.gid, total, size)
            _write_pools(store, g, pools)
            return SnapShot(ActiveStake(FrozenMap(g, ACTIVE, size)), _coin_non_zero(total), pools)

        return _joined(store, d, lambda: store.building("stake", STAKE_DDL, fill))
    if n == 3:
        active, pools = dec_snap_shot_old_fields(d, ix)
        return _joined(store, d, lambda: _materialize_snap_shot(store, active, pools))
    d.fail(f"Expected 2 or 3 fields for SnapShot, got {n}")
    raise AssertionError("unreachable")


# -- SNAP: rotation --------------------------------------------------------------------


def _mk_set_snap_shot(mark: MarkSnapShot, max_key_age: int) -> SetSnapShot:
    """``mkSetSnapShot`` (SnapShots.hs:499-516) for pre-Dijkstra marks (committee size 0).

    ``selectLeiosCommittee _ _ 0 _ = emptyLeiosCommittee`` (LeiosCommittee.hs:67); a
    non-zero size (Dijkstra) is not ported (``core.state.leios_committee``).
    """
    from vibe.cardano.ledger.core.state_codec import calculate_pool_distr

    if mark.ms_leios_committee_size != 0:
        raise NotImplementedError("selectLeiosCommittee with a non-zero size (Dijkstra)")
    snap = mark.ms_snap_shot
    return SetSnapShot(snap, calculate_pool_distr(snap), EMPTY_LEIOS_COMMITTEE)


def rotate_snapshots(
    store: StateStore, snapshots: SnapShots, ledger_state: Any, epoch_no: int
) -> SnapShots:
    """``snapTransition`` (Snap.hs:75-104): new mark from the store, mark -> set -> go.

    The new mark is a new ``stake`` group built from the ledger state's accounts and
    instant stake (one SQL aggregation, ``snap_shot_from_instant_stake``); set and go
    are the previous mark's and set's groups, unchanged. ``ssStakeMarkPoolDistr`` (the
    ``PoolDistr`` that stays in RAM) is ``calculatePoolDistr`` of the new mark.
    """
    from vibe.cardano.ledger.core.state_codec import calculate_pool_distr

    utxo_state = ledger_state.ls_utxo_state
    cs = ledger_state.ls_cert_state
    mark = snap_shot_from_instant_stake(
        utxo_state.utxos_instant_stake, cs.dstate, cs.pstate, store
    )
    return SnapShots(
        ss_stake_mark=MarkSnapShot(mark, epoch_no, 0),
        ss_stake_mark_pool_distr=calculate_pool_distr(mark),
        ss_stake_set=_mk_set_snap_shot(snapshots.ss_stake_mark, 0),
        ss_stake_go=GoSnapShot(snapshots.ss_stake_set.ss_snap_shot),  # mkGoSnapShot :519-521
        ss_fee=utxo_state.utxos_fees,
    )


def active_stake_split_at(
    active_stake: ActiveStake, n: int
) -> tuple[list[tuple[Credential, StakeWithDelegation]], ActiveStake]:
    """``VMap.splitAt n`` of an active stake: the reward pulser's step (RewardUpdate.hs:303-311).

    A stored snapshot's rest is a view of the same group from the last key taken; an
    in-memory one is split in ``Ord``.
    """
    m = active_stake.un_active_stake
    if isinstance(m, FrozenMap):
        head, rest = m.split_at(n)
        return head, ActiveStake(rest)
    items = sorted(m.items(), key=lambda kv: cred_ord(kv[0]))
    return items[:n], ActiveStake(dict(items[n:]))


# -- DRep pulser -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DRepPulserInputs:
    """The boundary copies a ``DRepPulser`` reads all epoch (Governance.hs:503-508).

    ``dp_accounts`` (``dpAccounts``' map), ``dp_instant_stake`` (``dpInstantStake``'s
    credential map), ``dp_drep_state`` (``dpDRepState``; each ``DRepState``'s
    ``drepDelegs`` a ``FrozenSet``). ``dp_drep_state`` is also the completed pulser's
    ``psDRepState`` (``finishDRepPulser``, DRepPulser.hs:393-400).
    """

    dp_accounts: FrozenMap[Credential, Any]
    dp_instant_stake: FrozenMap[Credential, CompactCoin]
    dp_drep_state: FrozenMap[Credential, Any]

    @property
    def group(self) -> FrozenGroup:
        return self.dp_drep_state.group


def _copy_map(
    store: StateStore, g: FrozenGroup, spec: GroupTable, table: MapTable, m: Mapping[Any, Any]
) -> tuple[int, set[bytes]]:
    """Copy version ``m`` of a store map: its anchor rows by one ``INSERT ... SELECT`` of
    the columns ``spec`` keeps, then its diff from memory, in key order.

    Returns the row count and the keys the diff changed (their values came from memory).
    A table with a pool-id column (``GroupTable.pool``) first gives the diff's pools their
    ``pool_ids``; the pulser's tables have none (pool ids are ``active``'s only).
    """
    name = g.tables[spec.suffix]
    db = store._db
    sql = spec.insert_sql(name)
    if not _store_map(m, table, store):
        rows = sorted((spec.key_blob(k), *spec.to_row(v)) for k, v in m.items())
        if spec.pool is not None:
            store.assign_pool_ids(sorted({r[spec.pool + 1] for r in rows} - {None}))
        _insert(store, sql, rows)
        return len(rows), set()
    lin = m.node.lineage  # type: ignore[attr-defined]
    cum = lin.cumulative(m.node)  # type: ignore[attr-defined]
    over = [(kb, *spec.to_row(v)) for kb, v in sorted(cum.items()) if v is not DELETED]
    if spec.pool is not None:
        store.assign_pool_ids(sorted({r[spec.pool + 1] for r in over} - {None}))
    n = 0
    if not lin.fresh:
        excl = f" WHERE t.key NOT IN (SELECT key FROM {_dirty_table(db, cum)})" if cum else ""
        n = db.execute(
            f"INSERT INTO {name} SELECT t.key, {spec.copy} FROM {table.name} t"
            f"{spec.copy_join()}{excl}"
        ).rowcount
    if over:
        n += db.executemany(sql, over).rowcount
    return n, set(cum)


def freeze_drep_pulser_inputs(
    store: StateStore,
    accounts: Mapping[Credential, Any],
    instant_stake: Mapping[Credential, Any],
    dreps: Mapping[Credential, Any],
) -> DRepPulserInputs:
    """``setFreshDRepPulsingState``'s snapshot (Governance.hs:503-508) as a ``drep_pulser`` group.

    ``accounts``: ``caStates``; ``instant_stake``: ``cisCredentialStake``; ``dreps``:
    ``vsDReps``. Copies of the version given (a store map's anchor rows by SQL plus its
    in-memory diff), so the pulser reads the boundary's values all epoch.
    """

    def fill(g: FrozenGroup) -> DRepPulserInputs:
        na, _ = _copy_map(store, g, P_ACCOUNTS, ACCOUNTS, accounts)
        ni, _ = _copy_map(store, g, P_INSTANT_STAKE, INSTANT_STAKE, instant_stake)
        nd, dirty = _copy_map(store, g, P_DREPS, DREPS, dreps)
        dl = g.tables["drep_delegators"]
        db = store._db
        if _store_map(dreps, DREPS, store) and not dreps.node.lineage.fresh:  # type: ignore[attr-defined]
            # a DRep's delegators change only with its DRepState value, so the rows of
            # every DRep not in the diff are the anchor's
            excl = (
                f" WHERE owner NOT IN (SELECT key FROM {_dirty_table(db, dirty)})" if dirty else ""
            )
            db.execute(f"INSERT INTO {dl} SELECT owner, member FROM {DREP_DELEGATORS.name}{excl}")
            changed = [k for k in sorted(dirty) if (v := dreps.get(key_cred(k))) is not None]
        else:
            changed = sorted(cred_key(k) for k in dreps)
        for kb in changed:
            v = dreps[key_cred(kb)]
            db.executemany(
                f"INSERT OR IGNORE INTO {dl} VALUES (?, ?)",
                sorted((kb, cred_key(c)) for c in v.drep_delegs),
            )
        return DRepPulserInputs(
            FrozenMap(g, P_ACCOUNTS, na),
            FrozenMap(g, P_INSTANT_STAKE, ni),
            FrozenMap(g, P_DREPS, nd),
        )

    return _mapped_reads(store, lambda: store.building("drep_pulser", PULSER_DDL, fill))


def drep_pulser_page(
    accounts: FrozenMap[Credential, Any],
    instant_stake: FrozenMap[Credential, CompactCoin] | None,
    after: bytes | None,
    n: int,
) -> tuple[
    list[tuple[Credential, DRepPulserAccount]], dict[Credential, CompactCoin], bytes | None
]:
    """One pulse's chunk of a ``drep_pulser`` group, read by key (Elder, Q24, 2026-12-24).

    ``Map.take n (Map.drop i dpAccounts)`` (DRepPulser.hs:300) as ``WHERE key > after
    ORDER BY key LIMIT n``: ``after`` is the last key the earlier chunks consumed (the
    ``i``-th in ``Ord``; the group never changes), ``None`` for the first. With
    ``instant_stake`` (the same group's ``dpInstantStake``) its entries for the chunk's
    keys are joined in, the only keys ``computeDRepDistr`` looks up (DRepPulser.hs:214-215).
    Returns the chunk, those instant-stake entries and the new cursor (``after`` when the
    chunk is empty).
    """
    g = accounts.group
    acc = g.tables[P_ACCOUNTS.suffix]
    where, params = ("", ()) if after is None else (" WHERE a.key > ?", (after,))
    if instant_stake is None:
        cols, join = "NULL", ""
    else:
        if instant_stake.group is not g:
            raise ValueError("drep_pulser_page: the instant stake is another group's")
        cols = "i.coin"
        join = f" LEFT JOIN {g.tables[P_INSTANT_STAKE.suffix]} i ON i.key = a.key"
    sql = (
        f"SELECT a.key, a.balance, a.pool, a.drep, {cols} FROM {acc} a{join}{where}"
        " ORDER BY a.key LIMIT ?"
    )
    store = g.store
    with store._lock:
        g.check()
        rows = store._db.execute(sql, (*params, n)).fetchall()
    chunk: list[tuple[Credential, DRepPulserAccount]] = []
    stake: dict[Credential, CompactCoin] = {}
    for kb, balance, pool, drep, coin in rows:
        c = key_cred(kb)
        chunk.append((c, _pulser_account_value(g, kb, (balance, pool, drep))))
        if coin is not None:
            stake[c] = CompactCoin(to_u64(coin))
    return chunk, stake, (rows[-1][0] if rows else after)


# -- the completed pulser inside the Conway gov state ----------------------------------


@dataclass(frozen=True, slots=True, eq=False)
class StoredPulserGovState:
    """``ConwayGovState`` with its pulser's ``psDRepState`` in the store.

    ``head``: the bytes from the start of the record to ``psDRepState`` (proposals,
    committee, constitution, the three protocol-parameter fields, the ``DRComplete``
    and ``PulsingSnapshot`` headers, ``psProposals``, ``psDRepDistr``); ``tail``: the
    bytes after it (``psPoolDistr``, ``RatifyState``, the record's end). Both are kept
    as bytes, as the whole record is without a store; :meth:`typed` is the typed
    ``ConwayGovState`` view of them (M7.4.3), whose ``psDRepState`` is this store map.
    The encoding writes ``head``, ``psDRepState`` streamed from the store in ``Ord``
    (``encodeMap``), and ``tail``: the original bytes.
    """

    owner: str
    head: bytes
    ps_drep_state: FrozenMap[Credential, Any]
    tail: bytes

    def typed(self) -> Any:
        """The record as a typed ``ConwayGovState`` (``DecCBOR (ConwayGovState era)``,
        Governance.hs:341-358), its pulser a ``DRComplete`` whose ``psDRepState`` is
        :attr:`ps_drep_state` (the store's map, not a copy). Decoded on each call at
        Conway's version 9, the version :meth:`encoded` writes; ``encode_conway_gov_state``
        of it gives :meth:`encoded`'s bytes.
        """
        from vibe.cardano.ledger.eras.conway.governance.state import (
            decode_conway_gov_state_around,
        )

        return decode_conway_gov_state_around(9, self.head, self.ps_drep_state, self.tail)

    def obligation_gov_state(self) -> Any:
        """``obligationGovState`` (Governance.hs:418-424): the proposal deposits, read
        from the typed view.
        """
        return self.typed().obligation_gov_state()

    def encoded(self) -> bytes:
        """The record's CBOR (Conway, version 9: the only era this form exists in)."""
        e = Encoder(Version(9))
        enc_stored_gov_state(e, self)
        return e.result()

    def __eq__(self, other: object) -> bool:
        """``Eq (ConwayGovState era)`` on what is decoded: the same bytes, the typed
        record of the same bytes (what the codec decodes without a store, M7.4.3b), or an
        undecoded term of the same bytes.
        """
        if isinstance(other, StoredPulserGovState):
            return (
                self.head == other.head
                and self.tail == other.tail
                and self.ps_drep_state == other.ps_drep_state
            )
        from vibe.cardano.ledger.eras.conway.governance.state import (
            ConwayGovState,
            encode_conway_gov_state,
        )

        if isinstance(other, ConwayGovState):
            return self.encoded() == encode_conway_gov_state(other)
        raw = getattr(other, "raw", None)
        if isinstance(raw, bytes):
            return self.encoded() == raw
        return NotImplemented

    __hash__ = None  # type: ignore[assignment]


def _dec_drep_state_into_group(d: VersionedDecoder, store: StateStore, g: FrozenGroup) -> int:
    """``decodeMap (interns cd <$> decCBOR) (decShareCBOR cs)`` of ``psDRepState``
    (DRepPulser.hs:169) into the group: each ``DRepState`` (DRep.hs:183-191) a row,
    its ``drepDelegs`` (``decodeSet``) rows of ``drep_delegators``.
    """
    dreps, dl = g.tables["dreps"], g.tables["drep_delegators"]
    set_sql = f"INSERT OR IGNORE INTO {dl} VALUES (?, ?)"

    def value(d: VersionedDecoder, kb: bytes) -> tuple[Any, ...]:
        def body(d: VersionedDecoder) -> tuple[Any, ...]:
            expiry = d.decode_word64()
            anchor = decode_strict_maybe(d, dec_anchor)
            deposit = dec_compact_coin(d)
            store._db.execute(
                f"DELETE FROM {dl} WHERE owner = ?", (kb,)
            )  # a repeated DRep: last wins

            def sink(it: Iterator[bytes]) -> int:
                _insert(store, set_sql, ((kb, m) for m in it))
                return int(
                    store._db.execute(
                        f"SELECT count(*) FROM {dl} WHERE owner = ?", (kb,)
                    ).fetchone()[0]
                )

            decode_set_into(d, dec_credential_key, sink)
            return (
                expiry,
                None if anchor is None else anchor.url,
                None if anchor is None else bytes(anchor.data_hash),
                to_i64(deposit.un_compact_coin),
            )

        return decode_rec_d(d, 4, body)  # RecD DRepState (DRep.hs:183-191)

    def sink(it: Iterator[tuple[bytes, tuple[Any, ...]]]) -> int:
        _insert(
            store,
            f"INSERT OR REPLACE INTO {dreps} VALUES (?, ?, ?, ?, ?)",
            ((k, *r) for k, r in it),
        )
        return int(store._db.execute(f"SELECT count(*) FROM {dreps}").fetchone()[0])

    return decode_map_into(d, dec_credential_key, value, sink)


def _end_record(d: VersionedDecoder, name: str, n: int | None, size: int) -> None:
    """The end of a ``decodeRecordNamed`` record (Decoder.hs:644-658, 669-698)."""
    if n is None:
        if not d.decode_break_or():
            raise DecoderErrorCustom(name, "Excess terms in array")
    else:
        match_size(f"Record {name}", n, size)


def _rec_d_header(d: VersionedDecoder, n: int) -> None:
    """``decode (RecD ...)``'s length check before its fields (Coders.hs:482)."""
    decode_list_like(
        d, "RecD", lambda _: None, lambda _, length: match_size("Record RecD", length, n)
    )


def dec_gov_state_into_store(d: VersionedDecoder, store: StateStore) -> StoredPulserGovState:
    """``DecShareCBOR (ConwayGovState era)`` (Governance.hs:341-358), ``psDRepState`` into the store.

    Every field around ``psDRepState`` is decoded with the typed decoder
    ``decode_conway_gov_state_around`` runs (the six fields before the pulser,
    ``psProposals``, ``psDRepDistr``, ``psPoolDistr`` and the ``RatifyState``, ``DecCBOR``
    Internal.hs:686-687), on the file's decoder, so
    the store restore refuses at the file offset what Haskell's ``decShareCBOR`` refuses
    (M7.4.3b: a set tag other than 258 in ``rsExpired`` too, not only in
    ``psDRepState``). The store keeps its layout: the fields around ``psDRepState`` are
    held as their bytes (``head``, ``tail``) and the typed values are dropped; the record
    and the ``DRComplete`` / ``PulsingSnapshot`` headers are checked as Haskell checks
    them (``decodeRecordNamedT`` const 7; ``RecD`` of 2 and of 4, DRepPulser.hs:164-170,
    482-489); ``psDRepState`` streams into a ``pulsing_snapshot`` group.
    """
    from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
        dec_ps_drep_distr,
        dec_ps_pool_distr,
        dec_ps_proposals,
    )
    from vibe.cardano.ledger.eras.conway.governance.enact import decode_ratify_state
    from vibe.cardano.ledger.eras.conway.governance.state import _decode_fields_before_pulser

    def before(d: VersionedDecoder) -> int | None:
        n = d.decode_list_len_or_indef()
        _decode_fields_before_pulser(d)
        _rec_d_header(d, 2)  # DRComplete
        _rec_d_header(d, 4)  # PulsingSnapshot
        dec_ps_proposals(d)
        dec_ps_drep_distr(d)
        return n

    n, head = d.with_slice(before)

    def fill(g: FrozenGroup) -> tuple[FrozenGroup, int]:
        return g, _dec_drep_state_into_group(d, store, g)

    g, size = _joined(
        store, d, lambda: store.building("pulsing_snapshot", PULSING_SNAPSHOT_DDL, fill)
    )

    def after(d: VersionedDecoder) -> None:
        dec_ps_pool_distr(d)
        decode_ratify_state(d)  # RecD RatifyState (Internal.hs:686-687)
        _end_record(d, "ConwayGovState", n, 7)

    _, tail = d.with_slice(after)
    return StoredPulserGovState("m7.4.3-conway-gov-types", head, FrozenMap(g, P_DREPS, size), tail)


def enc_stored_gov_state(e: Encoder, gs: StoredPulserGovState) -> None:
    """The bytes ``dec_gov_state_into_store`` read: head, ``psDRepState`` (``encodeMap``), tail."""
    from vibe.cardano.ledger.eras.conway.state.vstate import enc_drep_state

    e.encode_pre_encoded(gs.head)
    encode_map(e, enc_credential, enc_drep_state, gs.ps_drep_state, key=cred_ord)
    e.encode_pre_encoded(gs.tail)


# -- the reward pulser (M7.4.15b) ------------------------------------------------------


def freeze_account_keys(accounts: Any) -> FrozenSet[Credential] | None:
    """``Map.keysSet (accounts ^. accountsMapL)`` of a store-backed accounts map, frozen.

    ``startStep``'s ``fvAddrsRew`` (PulsingReward.hs:201): the registered credentials at
    the start of the reward calculation, which the pulser carries (and its encoding
    writes) all epoch while the accounts move on. A ``rupd`` group's ``addrs`` table gets
    the anchor's keys by one ``INSERT ... SELECT`` and the version's diff from memory, as
    the DRep pulser's copies (``_copy_map``). ``None`` for an in-memory map (the caller
    keeps a ``frozenset``).
    """
    if not isinstance(accounts, SqliteStateMap) or accounts.table is not ACCOUNTS:
        return None
    store: StateStore = accounts.node.lineage.store

    def fill(g: FrozenGroup) -> FrozenSet[Credential]:
        name = g.tables["addrs"]
        db = store._db
        lin = accounts.node.lineage
        cum = lin.cumulative(accounts.node)
        if not lin.fresh:
            excl = f" WHERE t.key NOT IN (SELECT key FROM {_dirty_table(db, cum)})" if cum else ""
            db.execute(
                f"INSERT INTO {name} SELECT ?, t.key FROM {ACCOUNTS.name} t{excl}", (_ADDRS_OWNER,)
            )
        over = [(_ADDRS_OWNER, kb) for kb, v in sorted(cum.items()) if v is not DELETED]
        if over:
            db.executemany(f"INSERT OR IGNORE INTO {name} VALUES (?, ?)", over)
        return FrozenSet(g, "addrs", _ADDRS_OWNER)

    return _mapped_reads(store, lambda: store.building("rupd", {"addrs": _SET_DDL}, fill))


def dec_pulser_into_store(d: VersionedDecoder, ix: Interns) -> Any:
    """``DecCBOR Pulser`` (RewardUpdate.hs:336-338) with the large parts in a ``rupd`` group.

    ``RecD RSLP``: the pulse size (``decodeInt``), ``FreeVars`` (RewardUpdate.hs:238-245)
    whose ``fvAddrsRew`` set streams into ``addrs``, the balance (``decodeVMap``) streamed
    into ``active``, then the answer in memory. The bytes accepted and rejected are
    ``reward_update.dec_pulser``'s.
    """
    from vibe.cardano.ledger.core.base_types import ProtVer
    from vibe.cardano.ledger.core.state_codec import dec_coin, dec_key_hash
    from vibe.cardano.ledger.eras.shelley.reward_update import (
        FreeVars,
        RewardPulser,
        dec_reward_ans,
    )
    from vibe.cardano.ledger.eras.shelley.rewards import dec_pool_reward_info

    store: StateStore = ix.store

    def fill(g: FrozenGroup) -> Any:
        addrs, active = g.tables["addrs"], g.tables["active"]
        set_sql = f"INSERT OR IGNORE INTO {addrs} VALUES (?, ?)"
        active_sql = ACTIVE.insert_sql(active, "INSERT OR REPLACE")

        def addrs_sink(it: Iterator[bytes]) -> int:
            _insert(store, set_sql, ((_ADDRS_OWNER, kb) for kb in it))
            return int(store._db.execute(f"SELECT count(*) FROM {addrs}").fetchone()[0])

        def active_sink(it: Iterator[tuple[bytes, StakeWithDelegation]]) -> int:
            _insert_pooled(store, ACTIVE, active_sql, ((kb, *_swd_row(s)) for kb, s in it))
            return int(store._db.execute(f"SELECT count(*) FROM {active}").fetchone()[0])

        def free_body(d: VersionedDecoder) -> Any:
            decode_set_into(d, dec_credential_key, addrs_sink)
            total = dec_coin(d)
            pv = ProtVer.decode(d)
            info = decode_vmap(d, lambda d: dec_key_hash(d, ix), dec_pool_reward_info)
            return FreeVars(FrozenSet(g, "addrs", _ADDRS_OWNER), total, pv, info)

        def body(d: VersionedDecoder) -> Any:
            n = d.decode_int()
            free = decode_rec_d(d, 4, free_body)
            size = decode_vmap_into(
                d, dec_credential_key, lambda d, _k: dec_stake_with_delegation(d, ix), active_sink
            )
            return RewardPulser(n, free, FrozenMap(g, ACTIVE, size), dec_reward_ans(d, ix))

        return decode_rec_d(d, 4, body)

    return _joined(store, d, lambda: store.building("rupd", RUPD_DDL, fill))


def _pulser_groups(ru: Any) -> list[int]:
    """The frozen groups a ``Pulsing`` reward update reads: its balance (the go snapshot's
    group, or its own ``rupd`` group) and its frozen ``fvAddrsRew``.
    """
    pulser = getattr(ru, "pulser", None)
    if pulser is None:
        return []
    out: list[int] = []
    for m in (pulser.balance, pulser.free_vars.fv_addrs_rew):
        if isinstance(m, (FrozenMap, FrozenSet)):
            out.append(m.group.gid)
    return out


# -- the groups a ledger state refers to -----------------------------------------------


def ledger_state_groups(nes: Any) -> list[int]:
    """The frozen groups a ``NewEpochState`` refers to (its snapshots, its pulser state)."""
    gids: list[int] = []
    es = nes.nes_es
    ss = es.es_snapshots
    for snap in (
        ss.ss_stake_mark.ms_snap_shot,
        ss.ss_stake_set.ss_snap_shot,
        ss.ss_stake_go.gs_snap_shot,
    ):
        m = snap.ss_active_stake.un_active_stake
        if isinstance(m, FrozenMap):
            gids.append(m.group.gid)
    gov = es.es_l_state.ls_utxo_state.utxos_gov_state
    if isinstance(gov, StoredPulserGovState):
        gids.append(gov.ps_drep_state.group.gid)
    pulser = getattr(gov, "drep_pulser_inputs", None)
    if isinstance(pulser, DRepPulserInputs):
        gids.append(pulser.group.gid)
    # a running DRep pulser (m7.4.16) reads its boundary copies all epoch; once it is
    # complete, its snapshot's psDRepState is still that copy's dreps table
    # (finishDRepPulser keeps dpDRepState, DRepPulser.hs:393-400)
    pulsing = getattr(gov, "cgs_drep_pulsing_state", None)
    running = getattr(pulsing, "pulser", None)
    snapshot = getattr(pulsing, "snapshot", None)
    for m in (
        getattr(running, "dp_accounts", None),
        getattr(snapshot, "ps_drep_state", None),
    ):
        if isinstance(m, FrozenMap) and m.group.gid not in gids:
            gids.append(m.group.gid)
    # a pulsing reward update (M7.4.15b) reads its balance and its frozen fvAddrsRew
    for gid in _pulser_groups(getattr(nes, "nes_ru", None)):
        if gid not in gids:
            gids.append(gid)
    return gids
