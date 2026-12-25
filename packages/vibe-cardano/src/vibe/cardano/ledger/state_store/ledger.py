"""Ledger-state walks over the store: flush a whole ``NewEpochState``; the active stake scan.

``flush_ledger_state`` is what the LedgerDB calls when a version becomes immutable (k
blocks back): every store-backed map and delegator set of that ``NewEpochState`` is
written in one transaction, tagged with the LedgerDB's point.

``active_stake`` is ``resolveActiveInstantStakeCredentials``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Stake.hs:225-255)
for store-backed accounts and instant stake: one SQL join over the anchor rows, with the
credentials changed in memory since the anchor recomputed from their current values.
The result (one entry per delegating credential) is the in-RAM stake distribution input,
as decided (A3: the computed distribution stays in memory).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Set
from typing import Any

from vibe.cardano.ledger.core.state.state_map import StateMap
from vibe.cardano.ledger.state_store.changelog import DELETED, MISSING, Lineage, Node
from vibe.cardano.ledger.state_store.rows import (
    ACCOUNTS,
    INSTANT_STAKE,
    POOL_DELEGATORS,
    SetTable,
    key_cred,
    to_u64,
)
from vibe.cardano.ledger.state_store.store import ReaderLease, StateStore
from vibe.cardano.ledger.state_store.views import SqliteStateMap

__all__ = ["active_stake", "flush_ledger_state", "ledger_state_store_parts"]

_U64 = 1 << 64


def ledger_state_store_parts(
    nes: Any,
) -> tuple[list[StateMap[Any, Any]], dict[SetTable, dict[bytes, Set[Any]]]]:
    """The large maps of ``nes`` (the ``StateMap`` fields) and its pools' delegator sets (by pool id)."""
    ls = nes.nes_es.es_l_state
    cs = ls.ls_cert_state
    maps: list[StateMap[Any, Any]] = []
    ist = ls.ls_utxo_state.utxos_instant_stake
    for name in ("cis_credential_stake", "sis_credential_stake", "sis_ptr_stake"):
        m = getattr(ist, name, None)
        if m is not None:
            maps.append(m)
    acc = cs.dstate.ds_accounts
    for name in ("ca_states", "sa_states", "sa_ptrs"):
        m = getattr(acc, name, None)
        if m is not None:
            maps.append(m)
    vs = getattr(cs, "conway_cert_v_state", None)
    if vs is not None:
        maps.append(vs.vs_dreps)
    pools = {bytes(k): v.sps_delegators for k, v in cs.pstate.ps_stake_pools.items()}
    return maps, {POOL_DELEGATORS: pools}


def flush_ledger_state(store: StateStore, nes: Any, label: bytes) -> None:
    """Make ``nes`` the store's anchor: one atomic, durable flush tagged ``label``.

    Every large map of ``nes`` must be a view of ``store``: an in-memory one (say, built
    by an era translation) would not be written, and the store would carry ``label``
    over rows of an older version, so it raises ``TypeError`` (as does a view of another
    store). A delegator set may be any ``Set`` (rewritten in full). Pools absent from
    ``nes`` lose their delegator rows. Afterwards versions older than ``nes`` (and forks
    below it) raise ``StaleVersionError``. The frozen groups ``nes`` refers to (its
    stake snapshots and DRep pulser tables) become the anchor's, and groups no live
    version refers to are dropped, in the same transaction.
    """
    from vibe.cardano.ledger.state_store.snapshots import ledger_state_groups

    maps, sets = ledger_state_store_parts(nes)
    views = [m for m in maps if isinstance(m, SqliteStateMap)]
    if len(views) != len(maps):
        bad = next(m for m in maps if not isinstance(m, SqliteStateMap))
        raise TypeError(f"flush_ledger_state: a {type(bad).__name__} is not in the store")
    store.flush(views, sets, label=label, groups=ledger_state_groups(nes))


def active_stake(accounts: Any, stake: Any) -> Iterator[tuple[Any, int, bytes]] | None:
    """``(credential, stake + balance, pool)`` per delegating credential, in ``Ord``.

    ``None`` unless ``accounts`` and ``stake`` are this store's Conway accounts and
    instant stake views (the caller then uses the generic walk). Same rules as
    ``ConwayInstantStake.resolve_instant_stake``: registered credentials delegating to
    a pool; stake + balance (``Word64`` sum) when the credential has instant stake,
    else the balance when non-zero.
    """
    if not (isinstance(accounts, SqliteStateMap) and isinstance(stake, SqliteStateMap)):
        return None
    if accounts.table is not ACCOUNTS or stake.table is not INSTANT_STAKE:
        return None
    store = accounts.node.lineage.store
    if stake.node.lineage.store is not store:
        return None
    return _active_stake(store, accounts.node, stake.node)


def _current(store: StateStore, lin: Lineage, cum: dict[bytes, Any], kb: bytes, table: Any) -> Any:
    v = cum.get(kb, MISSING)
    if v is MISSING:
        v = DELETED if lin.fresh else store.read_value(table, kb)
    return v


def _active_stake(store: StateStore, an: Node, sn: Node) -> Iterator[tuple[Any, int, bytes]]:
    alin, slin = an.lineage, sn.lineage
    pools: dict[bytes, bytes] = {}
    with store._lock:
        store._check_open()
        acum = alin.cumulative(an)
        scum = slin.cumulative(sn)
        dirty = set(acum) | set(scum)
        over: list[tuple[bytes, int, bytes]] = []
        for kb in sorted(dirty):
            a = _current(store, alin, acum, kb, ACCOUNTS)
            if a is DELETED or a.stake_pool_delegation is None:
                continue
            s = _current(store, slin, scum, kb, INSTANT_STAKE)
            bal = a.balance.un_compact_coin
            if s is not DELETED:
                total = (s.un_compact_coin + bal) % _U64
            elif bal != 0:
                total = bal
            else:
                continue
            pool = bytes(a.stake_pool_delegation)
            over.append((kb, total, pools.setdefault(pool, pool)))
        if alin.fresh:
            return _merge_stake(iter(()), over, dirty, pools, None)
        lease, db = store._lease()  # masked: the pop and its lease (m7.8.16b part b)
        try:
            db.execute("BEGIN")
            if slin.fresh:
                cur = db.execute(
                    f"SELECT key, balance, NULL, pool FROM {ACCOUNTS.name}"
                    " WHERE pool IS NOT NULL ORDER BY key"
                )
            else:
                cur = db.execute(
                    f"SELECT a.key, a.balance, s.coin, a.pool FROM {ACCOUNTS.name} a"
                    f" LEFT JOIN {INSTANT_STAKE.name} s ON s.key = a.key"
                    " WHERE a.pool IS NOT NULL ORDER BY a.key"
                )
            store._track(db, cur)
            first = cur.fetchmany(4096)
        except BaseException:
            lease.release()
            raise
    rows = _batches(first, lambda: store._fetch(db, cur, 4096))
    return _merge_stake(rows, over, dirty, pools, lease)


def _batches(first: list[Any], fetch: Callable[[], list[Any]]) -> Iterator[Any]:
    batch = first
    while batch:
        yield from batch
        batch = fetch()


def _merge_stake(
    rows: Iterator[Any],
    over: list[tuple[bytes, int, bytes]],
    dirty: set[bytes],
    pools: dict[bytes, bytes],
    lease: ReaderLease | None,
) -> Iterator[tuple[Any, int, bytes]]:
    try:
        i, n_over = 0, len(over)
        for kb, bal_i, coin_i, pool in rows:
            if kb in dirty:
                continue
            while i < n_over and over[i][0] < kb:
                okb, total, opool = over[i]
                yield key_cred(okb), total, opool
                i += 1
            bal = to_u64(bal_i)
            if coin_i is not None:
                total = (to_u64(coin_i) + bal) % _U64
            elif bal != 0:
                total = bal
            else:
                continue
            yield key_cred(kb), total, pools.setdefault(pool, pool)
        while i < n_over:
            okb, total, opool = over[i]
            yield key_cred(okb), total, opool
            i += 1
    finally:
        if lease is not None:
            lease.release()
