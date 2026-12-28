"""The VNODE-18 store (``ledger.state_store``) against the in-memory reference.

A ``NewEpochState`` held in the SQLite store (anchor + in-memory diffs of the last k
versions) must answer every read, give the same stake distribution and encode to the
same bytes as the same state held in ``dict``s and ``frozenset``s, through any sequence
of updates, rollbacks within k and flushes; it must survive a restart and a crash in the
middle of a flush; and every Haskell golden must stay byte-identical when decoded into
the store.
"""

from __future__ import annotations

import dataclasses
import errno
import hashlib
import itertools
import json
import mmap
import os
import random
import re
import sqlite3
import subprocess
import sys
import textwrap
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import DecoderError, Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import (
    Ptr,
    cred_ord,
    key_hash_obj,
    script_hash_obj,
)
from vibe.cardano.ledger.core.state.state_map import InMemoryStateMap, set_with_delta
from vibe.cardano.ledger.core.state_codec import Interns, ptr_ord
from vibe.cardano.ledger.eras.conway.state import ConwayAccountState
from vibe.cardano.ledger.eras.conway.state.account import (
    ConwayAccounts,
    dec_conway_accounts,
    enc_conway_accounts,
)
from vibe.cardano.ledger.eras.conway.state.stake import (
    ConwayInstantStake,
    dec_conway_instant_stake,
    enc_conway_instant_stake,
)
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
from vibe.cardano.ledger.eras.conway.tx_cert import (
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
    DRepKeyHash,
    DRepScriptHash,
)
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.state_store import FILE_NAME, StaleVersionError, StateStore
from vibe.cardano.ledger.state_store import store as store_mod
from vibe.cardano.ledger.state_store.ledger import flush_ledger_state
from vibe.cardano.ledger.state_store.load import (
    RELEASE_MODES,
    InputRelease,
    load_new_epoch_state,
    mapped,
    release_behind,
)
from vibe.cardano.ledger.state_store.rows import (
    ACCOUNTS,
    DREP_DELEGATORS,
    DREPS,
    INSTANT_STAKE,
    POOL_DELEGATORS,
    cred_key,
    ptr_key,
    to_i64,
    to_u64,
)
from vibe.cardano.ledger.state_store.store import _SIDE_FILES, STAGING_SUFFIX
from vibe.cardano.storage.fs.api import FsError, FsErrorPath, FsErrorType, FsPath, MountPoint

from .test_ledger_state_golden import (
    CONSENSUS,
    DEVNET,
    DISK,
    V2_SNAPSHOT,
    _nes_in_ext,
)

CONWAY = nes_codec.CONWAY
K = 6  # the rollback window of the model (mainnet: 2160)


def _cred(rng: random.Random) -> Any:
    h = rng.randbytes(28)
    return script_hash_obj(h) if rng.random() < 0.3 else key_hash_obj(h)


# -- keys sort in Haskell Ord ------------------------------------------------------------


def test_key_bytes_sort_in_haskell_ord() -> None:
    """``ORDER BY key`` is ``Map.toAscList``: memcmp of the key bytes is ``Ord``.

    The CBOR tags of a credential are the other way round (``[0, keyhash]``), so CBOR
    bytes would put key hashes first; the MemPack tags put script hashes first, as
    Haskell's derived ``Ord`` does (Credential.hs:98-101, 104-118).
    """
    rng = random.Random(3)
    creds = [_cred(rng) for _ in range(500)]
    creds += [key_hash_obj(b"\x00" * 28), script_hash_obj(b"\xff" * 28)]
    assert sorted(creds, key=cred_key) == sorted(creds, key=cred_ord)
    ptrs = [
        Ptr(rng.randrange(2**32), rng.randrange(2**16), rng.randrange(2**16)) for _ in range(500)
    ]
    ptrs += [Ptr(255, 0, 0), Ptr(256, 0, 0), Ptr(0, 256, 1), Ptr(0, 1, 256)]
    assert sorted(ptrs, key=ptr_key) == sorted(ptrs, key=ptr_ord)
    for x in (0, 1, 2**63 - 1, 2**63, 2**64 - 1):
        assert to_u64(to_i64(x)) == x


# -- goldens -----------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "era", "locate"), DISK, ids=[d[0] for d in DISK])
def test_goldens_round_trip_through_the_store(
    tmp_path: Path, name: str, era: nes_codec.EraCodec, locate: Callable[[bytes], tuple[int, int]]
) -> None:
    data = (CONSENSUS / name).read_bytes()
    s, e = locate(data)
    with StateStore.open(tmp_path) as store:
        nes = nes_codec.decode_new_epoch_state(data[s:e], era, store)
        assert nes_codec.encode_new_epoch_state(nes, era) == data[s:e]
        assert nes == nes_codec.decode_new_epoch_state(data[s:e], era)


def _devnet_state() -> bytes:
    state = (V2_SNAPSHOT / "state").read_bytes()
    d = VersionedDecoder(state, 2)
    d.decode_list_len()
    d.decode_word()
    s, e = _nes_in_ext(state[d.offset() :])
    return state[s + d.offset() : e + d.offset()]


_needs_devnet = pytest.mark.conformance  # frozen Haskell evidence: never skips (m7.0.15b audit)


@_needs_devnet
def test_devnet_states_round_trip_through_the_store(tmp_path: Path) -> None:
    """Real 11.2.4 states (accounts, instant stake, pools and DReps with delegators)."""
    meta = json.loads((DEVNET / "apply_tx.meta.json").read_text())
    for raw in (_devnet_state(), bytes.fromhex(meta["mempool_start"]["nes_cbor"])):
        with StateStore.open(tmp_path) as store:
            nes = nes_codec.decode_new_epoch_state(raw, CONWAY, store)
            assert store.count_rows(ACCOUNTS, b"") > 0
            assert store.count_rows(DREPS, b"") > 0
            assert nes_codec.encode_new_epoch_state(nes, CONWAY) == raw
            ref = nes_codec.decode_new_epoch_state(raw, CONWAY)
            assert nes == ref
            ls, rls = nes.nes_es.es_l_state, ref.nes_es.es_l_state
            acc = ls.ls_cert_state.dstate.ds_accounts
            racc = rls.ls_cert_state.dstate.ds_accounts
            assert ls.ls_utxo_state.utxos_instant_stake.resolve_instant_stake(
                acc
            ) == rls.ls_utxo_state.utxos_instant_stake.resolve_instant_stake(racc)


# -- streaming decode keeps the Haskell decoder's verdicts ---------------------------------


def _accounts_cbor(version: int, entries: list[tuple[Any, ConwayAccountState]]) -> bytes:
    """A ``ConwayAccounts`` map written in the given wire order (duplicates allowed)."""
    from vibe.cardano.ledger.core.state_codec import enc_credential
    from vibe.cardano.ledger.eras.conway.state.account import _enc_account_state

    e = Encoder(version)
    e.encode_map_len(len(entries))
    for c, s in entries:
        enc_credential(e, c)
        _enc_account_state(e, s)
    return e.result()


def _acct(rng: random.Random) -> ConwayAccountState:
    return ConwayAccountState(
        CompactCoin(rng.randrange(2**64)), CompactCoin(2_000_000), None, None
    )


@pytest.mark.parametrize("version", [1, 2, 9])
def test_streamed_map_decode_matches_in_memory(tmp_path: Path, version: int) -> None:
    rng = random.Random(version)
    creds = sorted({_cred(rng) for _ in range(40)}, key=cred_ord)
    entries = [(c, _acct(rng)) for c in creds]
    dup = [*entries, (entries[3][0], _acct(rng))]
    shuffled = entries[:]
    rng.shuffle(shuffled)
    with StateStore.open(tmp_path) as store:
        for wire in (entries, dup, shuffled):
            raw = _accounts_cbor(version, wire)
            try:
                ref: Any = dec_conway_accounts(VersionedDecoder(raw, version), Interns())
            except DecoderError as err:
                ref = type(err)
            try:
                got: Any = dec_conway_accounts(VersionedDecoder(raw, version), Interns(store))
            except DecoderError as err:
                got = type(err)
            if isinstance(ref, type):
                assert got is ref
                assert store.count_rows(ACCOUNTS, b"") in (0, len(entries))  # rolled back
            else:
                assert dict(got.ca_states.items()) == dict(ref.ca_states.items())
                e1, e2 = Encoder(version), Encoder(version)
                enc_conway_accounts(e1, got)
                enc_conway_accounts(e2, ref)
                assert e1.result() == e2.result()


def test_duplicate_failure_rolls_the_load_back(tmp_path: Path) -> None:
    rng = random.Random(5)
    entries = [(c, _acct(rng)) for c in sorted({_cred(rng) for _ in range(10)}, key=cred_ord)]
    with StateStore.open(tmp_path) as store:
        good = dec_conway_accounts(VersionedDecoder(_accounts_cbor(9, entries), 9), Interns(store))
        assert len(good.ca_states) == 10
        bad = _accounts_cbor(9, [*entries, (entries[0][0], _acct(rng))])
        with pytest.raises(DecoderError, match="Final number of elements: 10 does not match"):
            dec_conway_accounts(VersionedDecoder(bad, 9), Interns(store))
        assert store.count_rows(ACCOUNTS, b"") == 10  # the failed load left nothing behind
        with pytest.raises(StaleVersionError):
            len(good.ca_states)  # but every older view is invalid after a load


# -- the model: random blocks, rollbacks within k, flushes ---------------------------------


@dataclasses.dataclass
class _World:
    """The same chain of versions held twice: in the store and in memory."""

    store: StateStore
    sys: list[Any]  # NewEpochState versions over the store (oldest = the anchor's)
    ref: list[Any]  # the same versions in memory


def _parts(nes: Any) -> tuple[Any, Any, Any, Any]:
    ls = nes.nes_es.es_l_state
    cs = ls.ls_cert_state
    return cs.dstate.ds_accounts, ls.ls_utxo_state.utxos_instant_stake, cs.pstate, cs.vstate


def _with_parts(nes: Any, acc: Any, ist: Any, ps: Any, vs: Any) -> Any:
    r = dataclasses.replace
    ls = nes.nes_es.es_l_state
    cs = ls.ls_cert_state
    cs2 = r(cs, conway_cert_d_state=r(cs.dstate, ds_accounts=acc), conway_cert_p_state=ps)
    cs2 = r(cs2, conway_cert_v_state=vs)
    ls2 = r(ls, ls_cert_state=cs2, ls_utxo_state=r(ls.ls_utxo_state, utxos_instant_stake=ist))
    return r(nes, nes_es=r(nes.nes_es, es_l_state=ls2))


_DREPS = (DRepAlwaysAbstain(), DRepAlwaysNoConfidence())


def _block(w: _World, rng: random.Random, pool_ids: list[bytes]) -> None:
    """One block's changes, generated from the reference tip and applied to both."""
    ref_acc, ref_ist, ref_ps, ref_vs = _parts(w.ref[-1])
    accounts = list(ref_acc.ca_states)
    dreps = list(ref_vs.vs_dreps)
    pools = list(ref_ps.ps_stake_pools)
    acc_delta: dict[Any, Any] = {}
    for _ in range(rng.randrange(0, 12)):
        r = rng.random()
        if r < 0.4 or not accounts:
            c = _cred(rng)
            acc_delta[c] = ConwayAccountState(
                CompactCoin(rng.choice([0, rng.randrange(1, 10**9)])),
                CompactCoin(2_000_000),
                rng.choice(pools + pool_ids) if pools and rng.random() < 0.8 else None,
                rng.choice([None, *_DREPS, DRepKeyHash(rng.randbytes(28))]),
            )
            accounts.append(c)
        elif r < 0.55:
            acc_delta[rng.choice(accounts)] = None
        else:
            c = rng.choice(accounts)
            old = acc_delta.get(c) or ref_acc.ca_states.get(c)
            if old is not None:
                acc_delta[c] = dataclasses.replace(
                    old,
                    balance=CompactCoin(rng.randrange(0, 2**64)),
                    stake_pool_delegation=rng.choice(pools) if pools else None,
                )
    stake_delta: dict[Any, Any] = {}
    for _ in range(rng.randrange(0, 15)):
        c = rng.choice(accounts) if accounts and rng.random() < 0.8 else _cred(rng)
        stake_delta[c] = None if rng.random() < 0.2 else CompactCoin(rng.randrange(1, 2**64))
    pool_changes: dict[bytes, dict[Any, bool]] = {}
    for _ in range(rng.randrange(0, 6)):
        if not pools:
            break
        p = rng.choice(pools)
        pool_changes.setdefault(p, {})[rng.choice(accounts) if accounts else _cred(rng)] = (
            rng.random() < 0.7
        )
    new_pool = rng.choice([p for p in pool_ids if p not in pools]) if rng.random() < 0.1 else None
    if new_pool is not None and len(pool_ids) == len(pools):
        new_pool = None
    retire = rng.choice(pools) if pools and rng.random() < 0.05 else None
    drep_delta: dict[Any, Any] = {}
    drep_new: list[Any] = []
    for _ in range(rng.randrange(0, 3)):
        r = rng.random()
        if r < 0.3 or not dreps:
            c = _cred(rng)
            drep_new.append(c)
            dreps.append(c)
        elif r < 0.4:
            drep_delta[rng.choice(dreps)] = None
        else:
            drep_delta[rng.choice(dreps)] = {
                (rng.choice(accounts) if accounts else _cred(rng)): rng.random() < 0.7
                for _ in range(rng.randrange(1, 4))
            }
    copies = rng.randrange(1, 3)  # some rules take more than one version per block

    for chain, store in ((w.sys, w.store), (w.ref, None)):
        acc, ist, ps, vs = _parts(chain[-1])
        for i in range(copies):
            acc = acc.with_delta(acc_delta if i == 0 else {})
        m = ist.cis_credential_stake.copy()
        m.apply_delta(stake_delta)
        ist = ConwayInstantStake(m)
        sp = dict(ps.ps_stake_pools)
        for p, ch in pool_changes.items():
            if p in sp:
                sp[p] = dataclasses.replace(
                    sp[p], sps_delegators=set_with_delta(sp[p].sps_delegators, ch)
                )
        if new_pool is not None:
            template = next(iter(sp.values()))
            empty: Any = (
                frozenset() if store is None else store.empty_set(POOL_DELEGATORS, new_pool)
            )
            sp[new_pool] = dataclasses.replace(template, sps_delegators=empty)
        if retire is not None:
            sp.pop(retire, None)
        ps = dataclasses.replace(ps, ps_stake_pools=sp)
        dm = vs.vs_dreps.copy()
        upd: dict[Any, Any] = {}
        for c, ch in drep_delta.items():
            if ch is None:
                upd[c] = None
            else:
                old = upd.get(c) or dm.get(c)
                if old is not None:
                    upd[c] = dataclasses.replace(
                        old, drep_delegs=set_with_delta(old.drep_delegs, ch)
                    )
        for c in drep_new:
            empty = frozenset() if store is None else store.empty_set(DREP_DELEGATORS, cred_key(c))
            upd[c] = DRepState(500, None, CompactCoin(500_000_000), empty)
        dm.apply_delta(upd)
        vs = dataclasses.replace(vs, vs_dreps=dm)
        chain.append(_with_parts(chain[-1], acc, ist, ps, vs))


def _check(w: _World, rng: random.Random, i: int) -> None:
    s, r = w.sys[i], w.ref[i]
    assert nes_codec.encode_new_epoch_state(s, CONWAY) == nes_codec.encode_new_epoch_state(
        r, CONWAY
    )
    sacc, sist, sps, svs = _parts(s)
    racc, rist, rps, rvs = _parts(r)
    assert sist.resolve_instant_stake(sacc) == rist.resolve_instant_stake(racc)
    keys = list(racc.ca_states)[:20] + [_cred(rng) for _ in range(3)]
    for c in keys:
        assert sacc.ca_states.get(c) == racc.ca_states.get(c)
        assert (c in sacc.ca_states) == (c in racc.ca_states)
        assert sist.cis_credential_stake.get(c) == rist.cis_credential_stake.get(c)
    assert len(sacc.ca_states) == len(racc.ca_states)
    assert len(sist.cis_credential_stake) == len(rist.cis_credential_stake)
    for p, st in rps.ps_stake_pools.items():
        ss = sps.ps_stake_pools[p].sps_delegators
        assert len(ss) == len(st.sps_delegators)
        assert list(ss) == sorted(st.sps_delegators, key=cred_ord)
    for c, d in rvs.vs_dreps.items():
        assert svs.vs_dreps[c] == d


def _start(tmp_path: Path) -> _World:
    raw = _devnet_state()
    store = StateStore.open(tmp_path)
    return _World(
        store,
        [nes_codec.decode_new_epoch_state(raw, CONWAY, store)],
        [nes_codec.decode_new_epoch_state(raw, CONWAY)],
    )


def _run_model(w: _World, rng: random.Random, steps: int) -> int:
    """Blocks, rollbacks within k and flushes; returns the number of flushes."""
    pool_ids = [rng.randbytes(28) for _ in range(4)] + [
        bytes(p) for p in _parts(w.ref[0])[2].ps_stake_pools
    ]
    flushes = 0
    for step in range(steps):
        r = rng.random()
        if r < 0.15 and len(w.sys) > 1:
            n = rng.randrange(1, min(K, len(w.sys) - 1) + 1)  # never below the anchor
            del w.sys[-n:], w.ref[-n:]
        else:
            _block(w, rng, pool_ids)
        if len(w.sys) > K + 1:  # the version k back is immutable: flush it (V1 batches these)
            j = len(w.sys) - 1 - K
            flush_ledger_state(w.store, w.sys[j], f"slot-{step}".encode())
            old = w.sys[0]
            del w.sys[:j], w.ref[:j]
            flushes += 1
            _check_disk_owners(w.store, w.sys[0])
            if j > 0:
                with pytest.raises(StaleVersionError):
                    _ = len(_parts(old)[0].ca_states) + len(
                        old.nes_es.es_l_state.ls_cert_state.vstate.vs_dreps
                    )
        _check(w, rng, rng.randrange(len(w.sys)))
        _check(w, rng, len(w.sys) - 1)
    return flushes


def _check_disk_owners(store: StateStore, nes: Any) -> None:
    """After a flush, only live pools and DReps own delegator rows (retired ones are gone)."""
    _acc, _ist, ps, vs = _parts(nes)
    db = store._db
    pools = {r[0] for r in db.execute(f"SELECT DISTINCT owner FROM {POOL_DELEGATORS.name}")}
    assert pools <= {bytes(p) for p in ps.ps_stake_pools}
    dreps = {r[0] for r in db.execute(f"SELECT DISTINCT owner FROM {DREP_DELEGATORS.name}")}
    assert dreps <= {cred_key(c) for c in vs.vs_dreps}


@_needs_devnet
@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_store_matches_in_memory_reference(tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)
    w = _start(tmp_path)
    try:
        assert _run_model(w, rng, 60) > 0
        for i in range(len(w.sys)):
            _check(w, rng, i)
    finally:
        w.store.close()


@_needs_devnet
def test_restart_reopens_the_flushed_version(tmp_path: Path) -> None:
    """Close and reopen: the store is exactly the last flushed version, with its label."""
    rng = random.Random(21)
    w = _start(tmp_path)
    _run_model(w, rng, 25)
    flush_ledger_state(w.store, w.sys[-1], b"tip")
    expected = nes_codec.encode_new_epoch_state(w.ref[-1], CONWAY)
    ref = w.ref[-1]
    w.store.close()
    with StateStore.open(tmp_path) as store:
        assert store.label == b"tip"
        nes = _reattach(store, ref)
        assert nes_codec.encode_new_epoch_state(nes, CONWAY) == expected


def _reattach(store: StateStore, ref: Any) -> Any:
    """``ref`` with its big maps replaced by the store's anchor views."""
    acc, _ist, ps, vs = _parts(ref)
    sp = {
        p: dataclasses.replace(st, sps_delegators=store.anchor_set(POOL_DELEGATORS, bytes(p)))
        for p, st in ps.ps_stake_pools.items()
    }
    return _with_parts(
        ref,
        ConwayAccounts(store.anchor_map(ACCOUNTS)),
        ConwayInstantStake(store.anchor_map(INSTANT_STAKE)),
        dataclasses.replace(ps, ps_stake_pools=sp),
        dataclasses.replace(vs, vs_dreps=store.anchor_map(DREPS)),
    )


# -- crash in the middle of a flush --------------------------------------------------------

_CRASH_CHILD = textwrap.dedent(
    """
    import hashlib, os, random, signal, sys
    from vibe.cardano.binary.encoder import Encoder
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.credential import key_hash_obj
    from vibe.cardano.core_types import KeyHash
    from vibe.cardano.ledger.eras.conway.state import ConwayAccounts, ConwayAccountState
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS
    from vibe.cardano.ledger.eras.conway.state.account import enc_conway_accounts

    path, mode = sys.argv[1], sys.argv[2]
    rng = random.Random(77)
    store = StateStore(path)
    accounts = ConwayAccounts(store.empty_map(ACCOUNTS))

    def digest(a):
        e = Encoder(Version(9))
        enc_conway_accounts(e, a)
        return hashlib.sha256(e.result()).hexdigest()

    for i in range(1000):
        delta = {
            key_hash_obj(rng.randbytes(28)): ConwayAccountState(
                CompactCoin(rng.randrange(2**64)), CompactCoin(i), None, None
            )
            for _ in range(500)
        }
        accounts = accounts.with_delta(delta)
        label = f"v{i}"
        print(label, digest(accounts), flush=True)  # before the flush can commit
        if mode == "inject" and i == 3:
            orig = StateStore._flush_map

            def boom(self, m, done):
                orig(self, m, done)  # every row written, not yet committed
                os.kill(os.getpid(), signal.SIGKILL)

            StateStore._flush_map = boom
        store.flush([accounts.ca_states], label=label.encode())
    """
)


def _crash_and_reopen(tmp_path: Path, mode: str) -> None:
    db = tmp_path / "s.sqlite"
    proc = subprocess.Popen(
        [sys.executable, "-c", _CRASH_CHILD, str(db), mode],
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONHASHSEED": "0"},
    )
    digests: dict[str, str] = {}
    assert proc.stdout is not None
    for line in proc.stdout:
        label, dig = line.split()
        digests[label] = dig
        if mode == "kill" and len(digests) == 6:
            proc.kill()
            break
    proc.wait()
    proc.stdout.close()
    assert proc.returncode != 0
    with StateStore(db) as store:
        assert store._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        label = store.label
        assert label is not None
        e = Encoder(Version(9))
        enc_conway_accounts(e, ConwayAccounts(store.anchor_map(ACCOUNTS)))
        assert hashlib.sha256(e.result()).hexdigest() == digests[label.decode()]
        if mode == "inject":
            assert label == b"v2"  # v3's flush was killed before COMMIT


def test_crash_mid_flush_leaves_the_previous_version(tmp_path: Path) -> None:
    _crash_and_reopen(tmp_path, "inject")


def test_kill_during_flushes_leaves_a_flushed_version(tmp_path: Path) -> None:
    _crash_and_reopen(tmp_path, "kill")


# SIGKILL at a chosen statement of a flush or a snapshot load. The child flushes v0..v2,
# then arms the kill and runs v3 (a flush, or a load: the points of a load are below). ``_db`` is
# wrapped so the kill lands right after the named statement (before the WAL checkpoint),
# or after 100 rows of a batched insert. The expected label after reopening is the last version that must
# have survived.
_POINT_CHILD = textwrap.dedent(
    """
    import hashlib, os, random, signal, sys
    from vibe.cardano.binary.encoder import Encoder
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.credential import key_hash_obj
    from vibe.cardano.core_types import KeyHash
    from vibe.cardano.ledger.eras.conway.state import ConwayAccounts, ConwayAccountState
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS, cred_key
    from vibe.cardano.ledger.eras.conway.state.account import enc_conway_accounts

    path, point = sys.argv[1], sys.argv[2]
    rng = random.Random(78)
    store = StateStore(path)
    armed = False

    def die():
        os.kill(os.getpid(), signal.SIGKILL)

    class Cur:
        def __init__(self, c):
            self._c = c

        def executemany(self, sql, rows):
            if armed and point == "mid_rows" and sql.startswith("INSERT OR REPLACE"):
                def gen():
                    for i, r in enumerate(rows):
                        if i == 100:
                            die()
                        yield r
                return self._c.executemany(sql, gen())
            return self._c.executemany(sql, rows)

        def __getattr__(self, a):
            return getattr(self._c, a)

    class Db:
        def __init__(self, db):
            self._db = db

        def execute(self, sql, *args):
            r = self._db.execute(sql, *args)
            if armed and (
                (point == "after_delete" and sql.startswith("DELETE FROM conway_accounts"))
                or (point == "after_label" and "('label'" in sql)
                or (point == "after_commit" and sql == "COMMIT")
            ):
                die()
            return r

        def cursor(self):
            return Cur(self._db.cursor())

        def __getattr__(self, a):
            return getattr(self._db, a)

    store._db = Db(store._db)

    def digest(a):
        e = Encoder(Version(9))
        enc_conway_accounts(e, a)
        return hashlib.sha256(e.result()).hexdigest()

    def entries():
        return {
            key_hash_obj(rng.randbytes(28)): ConwayAccountState(
                CompactCoin(rng.randrange(2**64)), CompactCoin(7), None, None
            )
            for _ in range(500)
        }

    accounts = ConwayAccounts(store.empty_map(ACCOUNTS))
    for i in range(4):
        label = f"v{i}"
        if i == 3 and point == "load":
            new = dict(sorted(entries().items(), key=lambda kv: cred_key(kv[0])))
            print(label, digest(ConwayAccounts(new)), flush=True)
            armed = True

            def load():
                store.load_map(ACCOUNTS, ((cred_key(c), s) for c, s in new.items()))
                store.set_label(label.encode())
                die()

            store.loading(load, fresh=True)
            break
        accounts = (
            ConwayAccounts(store.empty_map(ACCOUNTS)) if i == 3 else accounts
        ).with_delta(entries())
        print(label, digest(accounts), flush=True)
        armed = i == 3
        store.flush([accounts.ca_states], label=label.encode())
    """
)


@pytest.mark.parametrize(
    ("point", "survivor"),
    [
        ("after_delete", "v2"),  # a fresh map's first flush emptied the table, uncommitted
        ("mid_rows", "v2"),  # 100 rows of the batched insert written, uncommitted
        ("after_label", "v2"),  # every row and the new label written, uncommitted
        ("after_commit", "v3"),  # committed: durable before ``flush`` returns
        ("load", "v2"),  # a snapshot load, killed before it completed (see below)
    ],
)
def test_sigkill_at_each_point_leaves_one_flushed_version(
    tmp_path: Path, point: str, survivor: str
) -> None:
    db = tmp_path / "s.sqlite"
    res = subprocess.run(
        [sys.executable, "-c", _POINT_CHILD, str(db), point],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONHASHSEED": "0"},
        check=False,
    )
    assert res.returncode == -9, res.stderr
    digests = dict(line.split() for line in res.stdout.splitlines())
    assert set(digests) == {"v0", "v1", "v2", "v3"}
    with StateStore(db) as store:
        assert store._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert store.label == survivor.encode()
        e = Encoder(Version(9))
        enc_conway_accounts(e, ConwayAccounts(store.anchor_map(ACCOUNTS)))
        assert hashlib.sha256(e.result()).hexdigest() == digests[survivor]


# -- a fresh (whole-state) load: staging file, chunked commits, atomic rename ---------------
#
# The child flushes v0..v2, then loads v3 fresh with 300-row chunks (100-row batches)
# and is killed at the named point. ``mid_chunk``: 150 rows into the second chunk;
# ``between_chunks``: right after the second chunk's commit; ``before_fsync``: every
# row committed to the staging file, not yet fsynced; ``after_unlink_fsync``: the old
# store's -wal/-shm removed and that made durable; ``before_rename`` / ``after_rename``
# / ``after_dir_fsync``: around the rename; ``complete``: after the load returned.
_LOAD_CHILD = textwrap.dedent(
    """
    import hashlib, os, random, signal, sys
    from vibe.cardano.binary.encoder import Encoder
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.credential import key_hash_obj
    from vibe.cardano.core_types import KeyHash
    from vibe.cardano.ledger.eras.conway.state import ConwayAccounts, ConwayAccountState
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store import store as st
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS, cred_key
    from vibe.cardano.ledger.eras.conway.state.account import enc_conway_accounts

    path, point = sys.argv[1], sys.argv[2]
    st.LOAD_CHUNK_ROWS, st._LOAD_BATCH = 300, 100
    rng = random.Random(79)
    store = StateStore(path)

    def die():
        os.kill(os.getpid(), signal.SIGKILL)

    def digest(a):
        e = Encoder(Version(9))
        enc_conway_accounts(e, a)
        return hashlib.sha256(e.result()).hexdigest()

    def entries(n):
        return {
            key_hash_obj(rng.randbytes(28)): ConwayAccountState(
                CompactCoin(rng.randrange(2**64)), CompactCoin(7), None, None
            )
            for _ in range(n)
        }

    accounts = ConwayAccounts(store.empty_map(ACCOUNTS))
    for i in range(3):
        accounts = accounts.with_delta(entries(500))
        print(f"v{i}", digest(accounts), flush=True)
        store.flush([accounts.ca_states], label=f"v{i}".encode())
    new = dict(sorted(entries(1000).items(), key=lambda kv: cred_key(kv[0])))
    print("v3", digest(ConwayAccounts(new)), flush=True)

    state = {"rows": 0, "commits": 0, "dir_fsyncs": 0}

    class Cur:
        def __init__(self, c):
            self._c = c

        def executemany(self, sql, rows):
            def gen():
                for r in rows:
                    state["rows"] += 1
                    if point == "mid_chunk" and state["rows"] == 450:
                        die()
                    yield r
            return self._c.executemany(sql, gen())

        def __getattr__(self, a):
            return getattr(self._c, a)

    class Db:
        def __init__(self, db):
            self._db = db

        def execute(self, sql, *args):
            r = self._db.execute(sql, *args)
            if sql == "COMMIT":
                state["commits"] += 1
                if point == "between_chunks" and state["commits"] == 2:
                    die()
            return r

        def cursor(self):
            return Cur(self._db.cursor())

        def __getattr__(self, a):
            return getattr(self._db, a)

    connect_staging, fsync_path, replace = st._connect_staging, st._fsync_path, os.replace

    def fsync(p, directory=False):
        if point == "before_fsync" and not directory:
            die()
        fsync_path(p, directory=directory)
        if directory:
            state["dir_fsyncs"] += 1
            if (point, state["dir_fsyncs"]) in {("after_unlink_fsync", 1), ("after_dir_fsync", 2)}:
                die()

    def rename(a, b):
        if point == "before_rename":
            die()
        replace(a, b)
        if point == "after_rename":
            die()

    st._connect_staging = lambda p: Db(connect_staging(p))
    st._fsync_path = fsync
    os.replace = rename

    def load():
        store.load_map(ACCOUNTS, ((cred_key(c), s) for c, s in new.items()))
        store.set_label(b"v3")

    store.loading(load, fresh=True)
    assert state["commits"] >= 4, state  # the load was chunked
    die()
    """
)


@pytest.mark.parametrize(
    ("point", "survivor"),
    [
        ("mid_chunk", "v2"),
        ("between_chunks", "v2"),
        ("before_fsync", "v2"),
        ("after_unlink_fsync", "v2"),  # the old WAL's removal made durable, no rename yet
        ("before_rename", "v2"),
        ("after_rename", "v3"),
        ("after_dir_fsync", "v3"),
        ("complete", "v3"),
    ],
)
def test_sigkill_during_a_chunked_fresh_load_leaves_the_old_or_the_new_store(
    tmp_path: Path, point: str, survivor: str
) -> None:
    db = tmp_path / "s.sqlite"
    res = subprocess.run(
        [sys.executable, "-c", _LOAD_CHILD, str(db), point],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONHASHSEED": "0"},
        check=False,
    )
    assert res.returncode == -9, res.stderr
    digests = dict(line.split() for line in res.stdout.splitlines())
    assert set(digests) == {"v0", "v1", "v2", "v3"}
    with StateStore(db) as store:
        assert not Path(f"{db}{STAGING_SUFFIX}").exists()  # a leftover is deleted on open
        assert store._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert store._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert store.label == survivor.encode()
        e = Encoder(Version(9))
        enc_conway_accounts(e, ConwayAccounts(store.anchor_map(ACCOUNTS)))
        assert hashlib.sha256(e.result()).hexdigest() == digests[survivor]
    assert sorted(p.name for p in tmp_path.iterdir() if STAGING_SUFFIX in p.name) == []


def _small_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store_mod, "LOAD_CHUNK_ROWS", 5)
    monkeypatch.setattr(store_mod, "_LOAD_BATCH", 2)


def _live_label(db: Path) -> bytes | None:
    """The label of the file at ``db`` as another process would read it."""
    import sqlite3

    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        r = c.execute("SELECT value FROM meta WHERE key = 'label'").fetchone()
    finally:
        c.close()
    return None if r is None else bytes(r[0])


@_needs_devnet
def test_fresh_load_is_staged_and_swapped_in_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While a fresh load runs the store file still holds the old version; no journal grows."""
    _small_chunks(monkeypatch)
    raw = _devnet_state()
    seen: list[tuple[bytes | None, bool, list[str]]] = []
    real = StateStore._commit_chunk

    def spy(self: StateStore) -> None:
        real(self)
        side = [p.name for p in tmp_path.iterdir() if p.name.endswith(_SIDE_FILES)]
        seen.append((_live_label(self.path), self._staging_path.exists(), side))

    monkeypatch.setattr(StateStore, "_commit_chunk", spy)
    with StateStore.open(tmp_path) as store:
        store.set_label(b"old")
        store.checkpoint()
        nes = nes_codec.decode_new_epoch_state(raw, CONWAY, store)
        assert len(seen) >= 2
        for label, staged, side in seen:
            assert label == b"old" and staged
            assert all(not n.startswith(f"{FILE_NAME}{STAGING_SUFFIX}") for n in side), side
        assert store.label is None  # a fresh load clears the label
        assert not store._staging_path.exists()
        assert nes_codec.encode_new_epoch_state(nes, CONWAY) == raw


@_needs_devnet
@pytest.mark.parametrize("cut", ["truncated", "corrupt"])
def test_decode_error_mid_file_leaves_the_old_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    """A load that fails after chunks were committed to the staging file changes nothing."""
    _small_chunks(monkeypatch)
    raw = _devnet_state()
    commits: list[int] = []
    real = StateStore._commit_chunk
    monkeypatch.setattr(StateStore, "_commit_chunk", lambda self: (commits.append(1), real(self)))
    with StateStore.open(tmp_path) as store:
        nes = nes_codec.decode_new_epoch_state(raw, CONWAY, store)
        store.set_label(b"good")
        n_commits = len(commits)
        if cut == "truncated":
            bad = raw[: len(raw) * 3 // 4]
        else:  # a non-CBOR byte two thirds in, after most of the accounts
            i = len(raw) * 2 // 3
            bad = raw[:i] + b"\xfc" * 64 + raw[i + 64 :]
        with pytest.raises(DecoderError):
            nes_codec.decode_new_epoch_state(bad, CONWAY, store)
        assert len(commits) > n_commits  # it failed after committing chunks
        assert not store._staging_path.exists()
        assert store.label == b"good"
        with pytest.raises(StaleVersionError):
            len(nes.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.ca_states)
        again = nes_codec.decode_new_epoch_state(raw, CONWAY, None)
        reread = _reattach(store, again)
        assert nes_codec.encode_new_epoch_state(reread, CONWAY) == raw


@pytest.mark.parametrize(("name", "era", "locate"), DISK, ids=[d[0] for d in DISK])
def test_mapped_snapshot_decodes_as_the_bytes_do(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    era: nes_codec.EraCodec,
    locate: Callable[[bytes], tuple[int, int]],
) -> None:
    """A snapshot file from an ``mmap``, small chunks, pages dropped behind: golden bytes."""
    _small_chunks(monkeypatch)
    data = (CONSENSUS / name).read_bytes()
    s, e = locate(data)
    f = tmp_path / "state"
    f.write_bytes(data[s:e])
    with StateStore.open(tmp_path / "db") as store:
        nes = load_new_epoch_state(f, era, store, step=mmap.PAGESIZE)
        assert nes_codec.encode_new_epoch_state(nes, era) == data[s:e]
        assert nes == nes_codec.decode_new_epoch_state(data[s:e], era)


@_needs_devnet
def test_mapped_devnet_state_matches_the_in_memory_decode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _small_chunks(monkeypatch)
    raw = _devnet_state()
    f = tmp_path / "state"
    f.write_bytes(raw)
    with StateStore.open(tmp_path / "db") as store:
        nes = load_new_epoch_state(f, CONWAY, store, step=mmap.PAGESIZE)
        assert nes_codec.encode_new_epoch_state(nes, CONWAY) == raw
        assert nes == nes_codec.decode_new_epoch_state(raw, CONWAY)
    with mapped(f) as m:
        assert isinstance(m, mmap.mmap)
        d = VersionedDecoder(m, 9)
        assert d._data is m  # read in place, not copied
        assert type(d.with_slice(lambda d: d.decode_list_len())[1]) is bytes


# -- the snapshot's pages are dropped behind the decoder ------------------------------------


def _big_devnet_state(n: int) -> bytes:
    """The devnet state with ``n`` more accounts: many pages, gov state and all."""
    nes = nes_codec.decode_new_epoch_state(_devnet_state(), CONWAY)
    acc, ist, ps, vs = _parts(nes)
    rng = random.Random(23)
    acc = acc.with_delta({_cred(rng): _acct(rng) for _ in range(n)})
    return nes_codec.encode_new_epoch_state(_with_parts(nes, acc, ist, ps, vs), CONWAY)


def _spy_releases(monkeypatch: pytest.MonkeyPatch) -> tuple[list[tuple[int, int]], list[int]]:
    """Record every dropped range; each drop asserts it is behind the decoder.

    A drop during the decode ends at or before the offset the decoder reported (never
    ahead of it: those pages are still to be read). A ``with_slice`` re-reads
    ``[start, offset)`` when its term ends: if one were open across a drop, the range
    dropped would be read again.
    """
    ranges: list[tuple[int, int]] = []
    open_slices: list[int] = []
    reported: list[int] = []  # the decoder's offsets handed to ``advance``
    finishing: list[bool] = []
    real_drop, real_slice = InputRelease._drop_pages, VersionedDecoder.with_slice
    real_advance, real_finish = InputRelease.advance, InputRelease.finish

    def drop(self: InputRelease, start: int, end: int) -> None:
        assert all(s >= end for s in open_slices), (open_slices, start, end)
        if not finishing:
            assert reported and end <= reported[-1], (reported[-1:], start, end)
        ranges.append((start, end))
        real_drop(self, start, end)

    def advance(self: InputRelease, offset: int) -> None:
        reported.append(offset)
        real_advance(self, offset)

    def finish(self: InputRelease) -> None:
        finishing.append(True)
        try:
            real_finish(self)
        finally:
            finishing.pop()

    def with_slice(self: VersionedDecoder, f: Any) -> Any:
        open_slices.append(self.offset())
        try:
            return real_slice(self, f)
        finally:
            open_slices.pop()

    monkeypatch.setattr(InputRelease, "_drop_pages", drop)
    monkeypatch.setattr(InputRelease, "advance", advance)
    monkeypatch.setattr(InputRelease, "finish", finish)
    monkeypatch.setattr(VersionedDecoder, "with_slice", with_slice)
    return ranges, open_slices


@_needs_devnet
def test_input_pages_are_released_behind_the_decoder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contiguous, increasing, page-aligned drops while decoding; never a re-read range."""
    _small_chunks(monkeypatch)
    raw = _big_devnet_state(3000)
    page = mmap.PAGESIZE
    assert len(raw) > 8 * page
    f = tmp_path / "state"
    f.write_bytes(raw)
    ranges, open_slices = _spy_releases(monkeypatch)
    with StateStore.open(tmp_path / "db") as store:
        nes = load_new_epoch_state(f, CONWAY, store, step=page)
        assert nes_codec.encode_new_epoch_state(nes, CONWAY) == raw
        assert nes == nes_codec.decode_new_epoch_state(raw, CONWAY)
    assert not open_slices
    assert len(ranges) >= 4  # dropped while decoding, not only at the end
    assert ranges[0][0] == 0 and ranges[-1][1] == len(raw)
    for (s0, e0), (s1, _e1) in itertools.pairwise(ranges):
        assert e0 == s1  # contiguous, so increasing
    for s0, e0 in ranges:
        assert s0 < e0 and s0 % page == 0
    for _s0, e0 in ranges[:-1]:
        assert e0 % page == 0  # only the last ends unaligned, at the file's end


@_needs_devnet
def test_a_failed_load_still_releases_the_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _small_chunks(monkeypatch)
    raw = _big_devnet_state(3000)
    f = tmp_path / "state"
    f.write_bytes(raw[: len(raw) * 3 // 4])
    ranges, _ = _spy_releases(monkeypatch)
    with StateStore.open(tmp_path / "db") as store:
        store.set_label(b"old")
        with pytest.raises(DecoderError):
            load_new_epoch_state(f, CONWAY, store, step=mmap.PAGESIZE)
        assert store.label == b"old"
    assert ranges and ranges[-1][1] == f.stat().st_size


def test_input_release_bookkeeping(tmp_path: Path) -> None:
    page = mmap.PAGESIZE
    f = tmp_path / "in"
    f.write_bytes(os.urandom(10 * page + 7))
    for mode in RELEASE_MODES:
        with mapped(f) as m:
            assert isinstance(m, mmap.mmap)
            with release_behind(f, m, mode=mode, step=2 * page) as rel:
                for off in (1, page + 5, 2 * page + 1, 3 * page, 4 * page + 9, 3 * page):
                    rel.advance(off)  # syscalls on Linux, a no-op on macOS
                assert rel._done == 4 * page
                assert m[: 10 * page + 7] == f.read_bytes()  # dropped pages read back
            assert rel._done == 10 * page + 7 and rel._fd is None
    with pytest.raises(ValueError, match="mode"):
        InputRelease(f, b"", mode="pageout")
    with pytest.raises(ValueError, match="step"):
        InputRelease(f, b"", step=page + 1)
    with release_behind(f, b"") as rel:  # an empty file maps to b"": nothing to drop
        rel.advance(0)


@pytest.mark.parametrize("version", [1, 2, 9])
def test_streamed_fresh_load_verdicts_match_in_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: int
) -> None:
    """The chunked fresh load keeps the in-memory decoder's verdicts; a failure keeps the store."""
    _small_chunks(monkeypatch)
    rng = random.Random(100 + version)
    creds = sorted({_cred(rng) for _ in range(40)}, key=cred_ord)
    entries = [(c, _acct(rng)) for c in creds]
    dup = [*entries, (entries[3][0], _acct(rng))]
    shuffled = entries[:]
    rng.shuffle(shuffled)
    with StateStore.open(tmp_path) as store:
        store.set_label(b"before")
        for wire in (entries, dup, shuffled):
            raw = _accounts_cbor(version, wire)
            f = tmp_path / "accounts.cbor"
            f.write_bytes(raw)
            try:
                ref: Any = dec_conway_accounts(VersionedDecoder(raw, version), Interns())
            except DecoderError as err:
                ref = type(err)
            before = (store.label, store.count_rows(ACCOUNTS, b""))
            try:
                with mapped(f) as m:

                    def load():
                        got: Any = dec_conway_accounts(
                            VersionedDecoder(m, version), Interns(store)
                        )
                        return got

                    got = store.loading(load, fresh=True)
            except DecoderError as err:
                got = type(err)
            if isinstance(ref, type):
                assert got is ref
                assert (store.label, store.count_rows(ACCOUNTS, b"")) == before
            else:
                assert dict(got.ca_states.items()) == dict(ref.ca_states.items())
                e1, e2 = Encoder(version), Encoder(version)
                enc_conway_accounts(e1, got)
                enc_conway_accounts(e2, ref)
                assert e1.result() == e2.result()


def test_a_fresh_load_closes_scans_of_the_replaced_file(tmp_path: Path) -> None:
    """The swap closes every reader of the old file; a scan left open fails, none leaks."""
    rng = random.Random(18)
    with StateStore.open(tmp_path) as store:
        m = store.empty_map(INSTANT_STAKE)
        for _ in range(10_000):
            m[_cred(rng)] = CompactCoin(1)
        store.flush([m])
        it = iter(store.anchor_map(INSTANT_STAKE).items())
        next(it)
        store.loading(lambda: store.load_map(INSTANT_STAKE, iter(())), fresh=True)
        with pytest.raises((StaleVersionError, sqlite3.Error)):
            list(it)
        assert not store._open_readers
        assert store.count_rows(INSTANT_STAKE, b"") == 0


def test_a_full_disk_mid_load_leaves_the_old_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLITE_FULL after chunks were committed: the old store stays, the staging file goes."""
    _small_chunks(monkeypatch)
    rng = random.Random(22)
    connect = store_mod._connect_staging

    def small(path: Path) -> sqlite3.Connection:
        db = connect(path)
        db.execute("PRAGMA max_page_count=40")  # the "disk" fills a few chunks in
        return db

    monkeypatch.setattr(store_mod, "_connect_staging", small)
    commits: list[int] = []
    real = StateStore._commit_chunk
    monkeypatch.setattr(StateStore, "_commit_chunk", lambda self: (commits.append(1), real(self)))
    with StateStore.open(tmp_path) as store:
        m = store.empty_map(INSTANT_STAKE)
        m[_cred(rng)] = CompactCoin(1)
        store.flush([m], label=b"old")
        entries = sorted((cred_key(_cred(rng)), CompactCoin(2)) for _ in range(5_000))
        with pytest.raises(sqlite3.OperationalError, match="full"):
            store.loading(lambda: store.load_map(INSTANT_STAKE, iter(entries)), fresh=True)
        assert commits  # it failed after chunks were committed to the staging file
        assert not any(Path(f"{store._staging_path}{x}").exists() for x in ("", *_SIDE_FILES))
        assert store.label == b"old"
        assert store.count_rows(INSTANT_STAKE, b"") == 1
        assert store._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_a_swap_waits_for_a_scan_step_on_another_thread(tmp_path: Path) -> None:
    """The swap closes a leased scan only between its steps (``StateStore._fetch``).

    The test holds the scan's lock as a step in flight on another thread would: the
    load must wait, then swap in (no "WAL busy"), and the scan's next fetch fails.
    """
    rng = random.Random(20)
    with StateStore.open(tmp_path) as store:
        m = store.empty_map(INSTANT_STAKE)
        for _ in range(10_000):
            m[_cred(rng)] = CompactCoin(1)
        store.flush([m], label=b"old")
        it = iter(store.anchor_map(INSTANT_STAKE).items())
        next(it)
        (db,) = store._open_readers
        lock = store._scan_locks[db]
        errors: list[BaseException] = []

        def load() -> None:
            try:

                def load2():
                    store.load_map(INSTANT_STAKE, iter(()))
                    store.set_label(b"new")

                store.loading(load2, fresh=True)
            except BaseException as e:  # reported below
                errors.append(e)

        with lock:
            t = threading.Thread(target=load)
            t.start()
            t.join(0.3)
            assert t.is_alive()  # waiting for the step to finish
            assert db.in_transaction  # not closed under the step
        t.join(10)
        assert not t.is_alive() and errors == []
        assert store.label == b"new"
        with pytest.raises(sqlite3.ProgrammingError):
            list(it)
        assert not store._open_readers and not store._scan_locks


# Scans on another thread racing fresh loads: before the scan lock, closing a cursor
# from the loading thread during ``sqlite3_step`` crashed CPython (SIGSEGV) or was
# refused and left the WAL pinned (the load aborted with "WAL busy").
_RACE_CHILD = textwrap.dedent(
    """
    import random, sqlite3, sys, threading, time
    from pathlib import Path
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.credential import key_hash_obj
    from vibe.cardano.core_types import KeyHash
    from vibe.cardano.ledger.state_store import StaleVersionError, StateStore
    from vibe.cardano.ledger.state_store.rows import INSTANT_STAKE

    sys.setswitchinterval(1e-6)
    rng = random.Random(21)
    creds = [key_hash_obj(rng.randbytes(28)) for _ in range(int(sys.argv[2]))]
    store = StateStore.open(Path(sys.argv[1]))
    for _ in range(int(sys.argv[3])):
        m = store.empty_map(INSTANT_STAKE)
        for c in creds:
            m[c] = CompactCoin(1)
        store.flush([m], label=b"old")
        view = store.anchor_map(INSTANT_STAKE)
        started = threading.Event()
        seen = []

        def scan():
            try:
                for i, _kv in enumerate(view.items()):
                    if i == 0:
                        started.set()
                    if i % 50 == 0:
                        time.sleep(0)
                seen.append("complete")
            except (sqlite3.Error, StaleVersionError):
                seen.append("failed")
            finally:
                started.set()

        t = threading.Thread(target=scan)
        t.start()
        started.wait()

        def load():
            store.load_map(INSTANT_STAKE, iter(()))
            store.set_label(b"new")

        store.loading(load, fresh=True)
        t.join()
        assert store.label == b"new" and seen, seen
    print("ok")
    """
)


def test_scans_on_another_thread_survive_fresh_loads(tmp_path: Path) -> None:
    res = subprocess.run(
        [sys.executable, "-c", _RACE_CHILD, str(tmp_path), "20000", "100"],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert res.returncode == 0 and res.stdout.strip() == "ok", (res.returncode, res.stderr)


def test_a_wal_pinned_outside_the_store_keeps_the_old_store(tmp_path: Path) -> None:
    """If the old WAL cannot be folded back, the load is not swapped in (no stale WAL pairing).

    The old store is kept whole, its file generation included (follow-up 1 of m7.8.16b part
    b, Elder 2026-12-24): before, the load's new generation stayed on the old file, so the
    old file's groups raised ``StaleVersionError``.
    """
    from vibe.cardano.ledger.state_store.snapshots import STAKE_DDL

    rng = random.Random(19)
    with StateStore.open(tmp_path) as store:
        m = store.empty_map(INSTANT_STAKE)
        m[_cred(rng)] = CompactCoin(1)

        def fill(group):
            return group

        group = store.building("stake", STAKE_DDL, fill)
        store.flush([m], label=b"old", groups=[group.gid])
        gen = store._file_gen
        other = sqlite3.connect(store.path, isolation_level=None)
        other.execute("BEGIN")
        other.execute("SELECT count(*) FROM instant_stake").fetchone()
        m2 = store.anchor_map(INSTANT_STAKE).copy()
        m2[_cred(rng)] = CompactCoin(2)
        store.flush([m2], label=b"newer")  # a frame the pinned reader keeps in the WAL
        with pytest.raises(RuntimeError, match="WAL busy"):
            store.loading(lambda: store.load_map(INSTANT_STAKE, iter(())), fresh=True)
        other.close()
        assert not store._staging_path.exists()
        assert store.label == b"newer"
        assert store.count_rows(INSTANT_STAKE, b"") == 2
        assert store._file_gen == gen
        group.check()  # the old file's group still reads


def _fail_dir_fsync(
    monkeypatch: pytest.MonkeyPatch, store: StateStore, *, after_rename: bool, err: int
) -> list[Path]:
    """Make the swap's directory fsync fail, before or after the rename (``os.replace``)."""
    real = store_mod._fsync_path
    failed: list[Path] = []

    def fsync(path: Path, *, directory: bool = False) -> None:
        renamed = not store._staging_path.exists()
        if directory and renamed == after_rename:
            failed.append(path)
            raise OSError(err, os.strerror(err), str(path))
        real(path, directory=directory)

    monkeypatch.setattr(store_mod, "_fsync_path", fsync)
    return failed


@pytest.mark.parametrize(
    ("err", "kind"),
    [
        (errno.EIO, FsErrorType.FS_OTHER),
        (errno.ENOSPC, FsErrorType.FS_DEVICE_FULL),
        (errno.EACCES, FsErrorType.FS_INSUFFICIENT_PERMISSIONS),
    ],
    ids=["EIO", "ENOSPC", "EACCES"],
)
def test_a_failed_directory_fsync_after_the_rename_raises_fs_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, err: int, kind: FsErrorType
) -> None:
    """After the rename the new store is in place: the failure is an ``FsError`` (as fs-api
    raises), chained from the ``OSError``, and the store stays open on the new file.

    The node maps the ``FsError`` with ``to_exit_reason`` (#205, ``Exit.hs:141-145``):
    ``FsDeviceFull`` to DiskFull, ``FsInsufficientPermissions`` to
    InsufficientPermissions, anything else to DatabaseCorruption.
    """
    rng = random.Random(23)
    entries = sorted((cred_key(_cred(rng)), CompactCoin(2)) for _ in range(20))
    with StateStore.open(tmp_path) as store:
        m = store.empty_map(INSTANT_STAKE)
        m[_cred(rng)] = CompactCoin(1)
        store.flush([m], label=b"old")
        failed = _fail_dir_fsync(monkeypatch, store, after_rename=True, err=err)
        with pytest.raises(FsError) as info:
            store.loading(lambda: store.load_map(INSTANT_STAKE, iter(entries)), fresh=True)
        monkeypatch.undo()
        e = info.value
        assert failed == [tmp_path]  # only the fsync after the rename failed
        assert e.fs_error_type is kind and e.fs_error_no == err
        assert e.fs_error_path == FsErrorPath(None, FsPath((FILE_NAME,)))
        assert e.fs_error_path.mount_point == MountPoint(str(tmp_path))
        assert isinstance(e.__cause__, OSError) and e.__cause__.errno == err
        # the new store is in place and open, nothing staged is left
        assert not any(Path(f"{store._staging_path}{x}").exists() for x in ("", *_SIDE_FILES))
        assert store.label is None
        assert store.count_rows(INSTANT_STAKE, b"") == len(entries)
        assert store._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        store.set_label(b"new")
    with StateStore.open(tmp_path) as again:
        assert again.label == b"new"
        assert again.count_rows(INSTANT_STAKE, b"") == len(entries)
        assert again._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert again._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_a_failed_directory_fsync_before_the_rename_keeps_the_old_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before the rename nothing changed: the ``OSError`` goes up as it is, the old store stays."""
    rng = random.Random(24)
    with StateStore.open(tmp_path) as store:
        m = store.empty_map(INSTANT_STAKE)
        m[_cred(rng)] = CompactCoin(1)
        store.flush([m], label=b"old")
        failed = _fail_dir_fsync(monkeypatch, store, after_rename=False, err=errno.EIO)
        with pytest.raises(OSError) as info:
            store.loading(
                lambda: store.load_map(
                    INSTANT_STAKE, iter([(cred_key(_cred(rng)), CompactCoin(2))])
                ),
                fresh=True,
            )
        monkeypatch.undo()
        assert not isinstance(info.value, FsError)
        assert failed == [tmp_path]
        assert not any(Path(f"{store._staging_path}{x}").exists() for x in ("", *_SIDE_FILES))
        assert store.label == b"old"
        assert store.count_rows(INSTANT_STAKE, b"") == 1
    with StateStore.open(tmp_path) as again:
        assert again.label == b"old"


_WORD64 = 2**64


def _read_word64(s: str) -> int | None:
    """``readMaybe s :: Maybe Word64``, accepting at least what GHC's ``Read`` does.

    ``Read Word64`` reads an ``Integer`` and wraps it (``fromInteger``): surrounding
    white space, any nesting of parentheses, a leading ``-``, and decimal, ``0x`` or
    ``0o`` literals. Every string it accepts starts with white space, ``(``, ``-`` or
    a digit.
    """
    t = s.strip()
    while True:
        if t.startswith("(") and t.endswith(")"):
            t = t[1:-1].strip()
        elif t.startswith("-"):
            t = t[1:].strip()
            v = _read_word64(t)
            return None if v is None else -v % _WORD64
        else:
            break
    if re.fullmatch(r"[0-9]+", t):
        return int(t) % _WORD64
    if re.fullmatch(r"0[xX][0-9a-fA-F]+|0[oO][0-7]+", t):
        return int(t, 0) % _WORD64
    return None


def _snapshot_from_path(name: str) -> tuple[int, str | None] | None:
    """Port of ``snapshotFromPath`` (Snapshots.hs:305-315): the number before the first
    ``_`` (``readMaybe``) and the suffix after it (``Nothing`` when there is no ``_``).
    ``defaultListSnapshots`` (:317-323) applies it to every entry of the LedgerDB's
    directory.
    """
    prefix, sep, rest = name.partition("_")
    n = _read_word64(prefix)
    if n is None:
        return None
    return n, (rest if sep else None)


def test_the_parse_port_reads_snapshot_names() -> None:
    assert _snapshot_from_path("4492799") == (4492799, None)
    assert _snapshot_from_path("4492799_db-analyser") == (4492799, "db-analyser")
    assert _snapshot_from_path("12_") == (12, "")
    assert _snapshot_from_path(" (0x1f) _a_b") == (31, "a_b")
    assert _snapshot_from_path("-1") == (_WORD64 - 1, None)
    for bad in ("", "_12", "1e3", "12a", "lock", "clean", "ledger-state-maps.sqlite"):
        assert _snapshot_from_path(bad) is None, bad


def test_store_file_names_are_never_taken_for_snapshots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store lives in the LedgerDB's directory, where Haskell lists snapshots by name:
    neither the store, its staging file nor any SQLite sibling may parse as one.
    """
    names = {
        f"{base}{side}"
        for base in (FILE_NAME, f"{FILE_NAME}{STAGING_SUFFIX}")
        for side in ("", *_SIDE_FILES)
    }
    _small_chunks(monkeypatch)
    rng = random.Random(25)
    seen: set[str] = set()
    real = StateStore._commit_chunk

    def spy(self: StateStore) -> None:
        real(self)
        seen.update(p.name for p in tmp_path.iterdir())

    monkeypatch.setattr(StateStore, "_commit_chunk", spy)
    with StateStore.open(tmp_path) as store:  # every name a flush and a fresh load write
        m = store.empty_map(INSTANT_STAKE)
        m[_cred(rng)] = CompactCoin(1)
        store.flush([m], label=b"old")
        seen.update(p.name for p in tmp_path.iterdir())
        store.loading(
            lambda: store.load_map(
                INSTANT_STAKE,
                iter(sorted((cred_key(_cred(rng)), CompactCoin(2)) for _ in range(20))),
            ),
            fresh=True,
        )
        seen.update(p.name for p in tmp_path.iterdir())
    assert f"{FILE_NAME}{STAGING_SUFFIX}" in seen and f"{FILE_NAME}-wal" in seen
    for name in names | seen:
        assert name[:1].isalpha(), name
        assert _snapshot_from_path(name) is None, name


# -- versions ------------------------------------------------------------------------------


def test_copy_semantics_match_dict(tmp_path: Path) -> None:
    """``copy`` and in-place writes behave as ``InMemoryStateMap`` does, sibling forks included."""
    rng = random.Random(9)
    cs = [_cred(rng) for _ in range(6)]
    with StateStore.open(tmp_path) as store:
        a = store.empty_map(INSTANT_STAKE)
        ra = InMemoryStateMap(cred_ord)
        for m in (a, ra):
            m[cs[0]] = CompactCoin(1)
            m[cs[1]] = CompactCoin(2)
        b, rb = a.copy(), ra.copy()
        a[cs[2]] = CompactCoin(3)  # a forks off: a sibling of b
        ra[cs[2]] = CompactCoin(3)
        del b[cs[0]]
        del rb[cs[0]]
        b.apply_delta({cs[3]: CompactCoin(4), cs[1]: None, cs[5]: None})
        rb.apply_delta({cs[3]: CompactCoin(4), cs[1]: None, cs[5]: None})
        for x, y in ((a, ra), (b, rb)):
            assert dict(x.items()) == dict(y) and len(x) == len(y)
            assert list(x) == sorted(y, key=cred_ord)
        with pytest.raises(KeyError):
            del b[cs[4]]
        store.flush([b])
        assert dict(b.items()) == dict(rb)
        with pytest.raises(StaleVersionError):
            a.get(cs[0])  # a is on a fork below the new anchor
        c = b.copy()
        c[cs[4]] = CompactCoin(5)
        assert len(c) == len(rb) + 1 and cs[4] not in b


def test_coins_above_int64_round_trip(tmp_path: Path) -> None:
    rng = random.Random(4)
    c = _cred(rng)
    with StateStore.open(tmp_path) as store:
        m = store.empty_map(INSTANT_STAKE)
        m[c] = CompactCoin(2**64 - 1)
        store.flush([m])
        assert store.anchor_map(INSTANT_STAKE)[c] == CompactCoin(2**64 - 1)


def test_instant_stake_decode_into_store(tmp_path: Path) -> None:
    rng = random.Random(8)
    plain = {_cred(rng): CompactCoin(rng.randrange(1, 2**64)) for _ in range(30)}
    e = Encoder(Version(9))
    enc_conway_instant_stake(e, ConwayInstantStake(plain))
    raw = e.result()
    with StateStore.open(tmp_path) as store:
        got = dec_conway_instant_stake(VersionedDecoder(raw, 9), Interns(store))
        assert dict(got.cis_credential_stake.items()) == plain
        e2 = Encoder(Version(9))
        enc_conway_instant_stake(e2, got)
        assert e2.result() == raw


def test_drep_script_hash_delegation_round_trips(tmp_path: Path) -> None:
    rng = random.Random(10)
    c = _cred(rng)
    st = ConwayAccountState(
        CompactCoin(5),
        CompactCoin(6),
        rng.randbytes(28),
        DRepScriptHash(rng.randbytes(28)),
    )
    with StateStore.open(tmp_path) as store:
        m = store.empty_map(ACCOUNTS)
        m[c] = st
        store.flush([m])
        assert store.anchor_map(ACCOUNTS)[c] == st


def test_reregistered_owner_starts_empty(tmp_path: Path) -> None:
    """A pool retired and registered again starts from an empty set, whatever is on disk."""
    rng = random.Random(12)
    pool = rng.randbytes(28)
    members = sorted({_cred(rng) for _ in range(8)}, key=cred_ord)
    with StateStore.open(tmp_path) as store:
        store.loading(
            lambda: store.load_set(POOL_DELEGATORS, pool, (cred_key(c) for c in members)),
            fresh=True,
        )
        old = store.anchor_set(POOL_DELEGATORS, pool)
        assert list(old) == members
        x = _cred(rng)
        new = store.empty_set(POOL_DELEGATORS, pool).with_delta({x: True, members[0]: False})
        assert list(new) == [x] and members[1] not in new and len(new) == 1
        store.flush([], {POOL_DELEGATORS: {pool: new}})
        assert list(store.anchor_set(POOL_DELEGATORS, pool)) == [x]
        with pytest.raises(StaleVersionError):
            list(old)  # the owner's rows were replaced


def test_flush_invalidates_other_versions_of_an_owner(tmp_path: Path) -> None:
    """Two reads of a DRep from the anchor are two lineages; flushing one retires the other."""
    rng = random.Random(14)
    c, x = _cred(rng), _cred(rng)
    with StateStore.open(tmp_path) as store:
        m = store.empty_map(DREPS)
        m[c] = DRepState(10, None, CompactCoin(1), store.empty_set(DREP_DELEGATORS, cred_key(c)))
        store.flush([m])
        m = store.anchor_map(DREPS)
        s1, s2 = m.copy(), m.copy()
        d1 = s1[c]
        d2 = s2[c]  # a second lineage of the same rows
        s1[c] = dataclasses.replace(d1, drep_delegs=d1.drep_delegs.with_delta({x: True}))
        store.flush([s1])
        assert list(store.anchor_map(DREPS)[c].drep_delegs) == [x]
        with pytest.raises(StaleVersionError):
            len(d2.drep_delegs)


def test_flush_drops_the_flushed_history(tmp_path: Path) -> None:
    """After a flush only the writes above the new anchor stay in memory."""
    rng = random.Random(16)
    with StateStore.open(tmp_path) as store:
        versions = [store.empty_map(INSTANT_STAKE)]
        for i in range(10):
            m = versions[-1].copy()
            m[_cred(rng)] = CompactCoin(i + 1)
            versions.append(m)
        lin = versions[-1].node.lineage
        assert len(lin.hist) == 10
        store.flush([versions[5]])
        assert len(lin.hist) == 5
        assert len(versions[-1]) == 10 and len(versions[5]) == 5


# -- threads: a flush on one thread, reads of held versions on another -----------------------


def test_point_read_racing_a_flush_never_sees_a_newer_version(tmp_path: Path) -> None:
    """Thread B reads x at version n; thread A flushes f, a descendant that changed x.

    B's diff lookup finds nothing (x is unchanged since the anchor), so B reads the
    anchor. A must not move the anchor to f in between, or B returns f's value for n.
    """
    from vibe.cardano.ledger.state_store.changelog import Lineage

    x = key_hash_obj(b"\x01" * 28)
    with StateStore.open(tmp_path) as store:
        m = store.empty_map(INSTANT_STAKE)
        m[x] = CompactCoin(1)
        store.flush([m])
        n = store.anchor_map(INSTANT_STAKE).copy()
        f = n.copy()
        f[x] = CompactCoin(2)
        looked, flushed = threading.Event(), threading.Event()
        orig = Lineage.lookup

        def lookup(self: Lineage, node: Any, kb: bytes) -> Any:
            v = orig(self, node, kb)
            if threading.current_thread().name == "reader":
                looked.set()
                flushed.wait(0.5)  # the flush gets its chance here
            return v

        got: list[Any] = []

        def reader() -> None:
            try:
                got.append(n.get(x))
            except StaleVersionError as e:
                got.append(e)

        def flusher() -> None:
            looked.wait()
            store.flush([f])
            flushed.set()

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(Lineage, "lookup", lookup)
            ts = [threading.Thread(target=reader, name="reader"), threading.Thread(target=flusher)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        assert got == [CompactCoin(1)]
        assert store.anchor_map(INSTANT_STAKE)[x] == CompactCoin(2)


def test_drep_scan_racing_a_flush_does_not_yield_newer_delegators(tmp_path: Path) -> None:
    """A lazy scan of the DReps of version n, with a flush of a descendant in between.

    The DRepState of a row read after the flush holds a view of its delegator rows; if
    the flush rewrote them, that view is a newer version's set, so the scan must raise.
    """
    k1, k2, x = (key_hash_obj(bytes([i]) * 28) for i in (1, 2, 9))
    with StateStore.open(tmp_path) as store:
        m = store.empty_map(DREPS)
        for k in (k1, k2):
            m[k] = DRepState(
                10, None, CompactCoin(1), store.empty_set(DREP_DELEGATORS, cred_key(k))
            )
        store.flush([m])
        n = store.anchor_map(DREPS).copy()
        f = n.copy()
        d2 = f[k2]
        f[k2] = dataclasses.replace(d2, drep_delegs=d2.drep_delegs.with_delta({x: True}))
        g = n.copy()  # a version whose DRep 1 is untouched by the flush below
        it = iter(n.items())
        first_key, first = next(it)
        store.flush([f])
        with pytest.raises(StaleVersionError, match="rewritten by a flush"):
            next(it)
        assert first_key == k1 and list(first.drep_delegs) == []  # k1's rows were not touched
        with pytest.raises(StaleVersionError):
            list(g.items())  # n's siblings are below the new anchor anyway


def test_reads_of_held_versions_on_another_thread_agree_with_the_reference(
    tmp_path: Path,
) -> None:
    """A writer thread applies blocks and flushes k back; a reader thread reads held versions.

    Every read the reader gets back is the value that version had (or a
    ``StaleVersionError`` once the version falls below the anchor), never another one's.
    """
    rng = random.Random(31)
    creds = [_cred(rng) for _ in range(40)]
    k = 4
    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        with StateStore.open(tmp_path) as store:
            versions: list[tuple[Any, dict[Any, Any]]] = [(store.empty_map(INSTANT_STAKE), {})]
            stop = threading.Event()
            bad: list[str] = []
            reads = [0]

            def reader() -> None:
                r = random.Random(32)
                while not stop.is_set():
                    sm, ref = versions[r.randrange(len(versions))]
                    c = r.choice(creds)
                    try:
                        got = sm.get(c)
                    except StaleVersionError:
                        continue
                    reads[0] += 1
                    if got != ref.get(c):
                        bad.append(f"{c}: {got} != {ref.get(c)}")

            t = threading.Thread(target=reader)
            t.start()
            try:
                for _ in range(400):
                    sm, ref = versions[-1]
                    delta = {
                        rng.choice(creds): (
                            None if rng.random() < 0.3 else CompactCoin(rng.randrange(1, 10**6))
                        )
                        for _ in range(5)
                    }
                    nm = sm.copy()
                    nm.apply_delta(delta)
                    nref = {**ref, **delta}
                    nref = {c: v for c, v in nref.items() if v is not None}
                    versions = [*versions[-(k + 2) :], (nm, nref)]
                    if len(versions) > k + 1:
                        store.flush([versions[-1 - k][0]])
            finally:
                stop.set()
                t.join()
            assert reads[0] > 0
            assert not bad, bad[:5]
    finally:
        sys.setswitchinterval(old_interval)


@_needs_devnet
def test_flush_refuses_a_large_map_held_in_memory(tmp_path: Path) -> None:
    """An in-memory accounts map (say, from an era translation) would not be written."""
    w = _start(tmp_path)
    try:
        flush_ledger_state(w.store, w.sys[0], b"loaded")
        acc, ist, ps, vs = _parts(w.sys[0])
        plain = ConwayAccounts(InMemoryStateMap(cred_ord, dict(acc.ca_states.items())))
        with pytest.raises(TypeError, match="InMemoryStateMap is not in the store"):
            flush_ledger_state(w.store, _with_parts(w.sys[0], plain, ist, ps, vs), b"next")
        assert w.store.label == b"loaded"
    finally:
        w.store.close()


def test_fresh_drep_map_flush_retires_every_delegator_view(tmp_path: Path) -> None:
    """A DRep map built from empty replaces every DRep's rows; older views of them go stale."""
    rng = random.Random(15)
    c, x = _cred(rng), _cred(rng)
    with StateStore.open(tmp_path) as store:
        m = store.empty_map(DREPS)
        s = store.empty_set(DREP_DELEGATORS, cred_key(c)).with_delta({x: True})
        m[c] = DRepState(10, None, CompactCoin(1), s)
        store.flush([m])
        held = store.anchor_map(DREPS)[c]
        assert list(held.drep_delegs) == [x]
        store.flush([store.empty_map(DREPS)])  # e.g. an era translation's new map
        with pytest.raises(StaleVersionError):
            list(held.drep_delegs)


def test_a_scan_dropped_before_its_first_item_gives_its_connection_back(tmp_path: Path) -> None:
    """``zip`` over an empty map and a store map opens the store scan and never advances it."""
    rng = random.Random(17)
    with StateStore.open(tmp_path) as store:
        m = store.empty_map(INSTANT_STAKE)
        m[_cred(rng)] = CompactCoin(1)
        store.flush([m])
        a = store.anchor_map(INSTANT_STAKE)
        assert list(zip({}.items(), a.items(), strict=False)) == []
        assert len(store._readers) == 1 and not store._readers[0].in_transaction
        busy = store._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        assert busy == 0  # no reader pins the WAL


def test_checkpoint_with_a_reader_open_never_waits_and_is_redone_after_a_flush(
    tmp_path: Path,
) -> None:
    """``checkpoint`` holds the store lock: a reader pinning the WAL must not make it wait.

    The ``TRUNCATE`` checkpoint waits for readers through the connection's busy handler
    (5 s); under the store's lock every point read and flush on another thread waits with
    it (memory review, open question 12). It must return at once, partial, and be redone
    after a later flush once the reader has gone, as the bulk release is (66737c16).
    """
    import time

    rng = random.Random(23)
    with StateStore.open(tmp_path) as store:
        wal = Path(f"{store.path}-wal")
        m = store.empty_map(INSTANT_STAKE)
        for _ in range(200):
            m[_cred(rng)] = CompactCoin(rng.randrange(1, 1 << 40))
        store.flush([m])
        m = m.copy()
        m[_cred(rng)] = CompactCoin(2)
        store.flush([m])  # frames in the WAL, which the reader's snapshot will include
        rows = store.anchor_map(INSTANT_STAKE).ordered_items()
        first = next(rows)  # a scan's read transaction pins the WAL
        m = m.copy()
        m[_cred(rng)] = CompactCoin(3)
        store.flush([m])  # frames after the reader's snapshot
        t0 = time.perf_counter()
        done = store.checkpoint()
        waited = time.perf_counter() - t0
        assert waited < 1.0, waited  # no busy wait under the store lock
        assert done is False and wal.stat().st_size > 0  # partial: the reader pins the WAL
        assert [first, *rows][-1] is not None  # the reader ends
        m = m.copy()
        m[_cred(rng)] = CompactCoin(4)
        store.flush([m])
        assert wal.stat().st_size == 0  # redone after the flush: the WAL is truncated
        assert store.checkpoint() is True


@pytest.mark.parametrize("pending", ["checkpoint", "release", "release-driven"])
def test_a_housekeeping_error_after_the_commit_still_advances_the_anchor(
    tmp_path: Path, pending: str
) -> None:
    """A flush's commit is durable before its WAL housekeeping runs.

    A redone checkpoint (``_checkpoint_retry``) runs after ``COMMIT``. If it raises (an
    I/O error, a full disk while checkpointing), the error goes up, but the anchor must
    already have moved: otherwise a version older than the committed one reads the new
    rows through its stale diffs and yields a value it never had, silently, instead of
    raising ``StaleVersionError``. ``release``: a boundary backlog is pending as well and
    no maintenance driver is attached, so the flush folds it (follow-up 4, as before
    follow-up 3) and the error goes up the same way. ``release-driven``: a driver is
    attached, so the flush leaves the backlog (and the redone checkpoint) to
    ``StateStore.maintain``, runs no checkpoint and nothing raises.
    """
    rng = random.Random(29)
    with StateStore.open(tmp_path) as store:
        a, b = _cred(rng), _cred(rng)
        m = store.empty_map(INSTANT_STAKE)
        m[a] = CompactCoin(1)
        store.flush([m])
        older = m.copy()
        older[a] = CompactCoin(2)  # a version between the anchor and the flushed one
        newer = older.copy()
        newer[b] = CompactCoin(3)  # ``b`` only ever exists in ``newer``
        store._checkpoint_retry = True
        if pending.startswith("release"):
            store._maint_pending = True
        driver = object()
        if pending == "release-driven":
            store._maint_drivers.add(driver)  # registered without its PRAGMA, as before

        def fail() -> bool:
            raise sqlite3.OperationalError("disk I/O error")

        store._checkpoint_nowait = fail  # type: ignore[method-assign]
        if pending == "release-driven":
            store.flush([newer])  # no checkpoint on the tip path
        else:
            with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
                store.flush([newer])
        del store._checkpoint_nowait
        store._maint_pending = False
        store._maint_drivers.discard(driver)
        assert store.read_value(INSTANT_STAKE, INSTANT_STAKE.key_blob(b)) == CompactCoin(3)
        with pytest.raises(StaleVersionError):
            older.get(b)  # older than the committed anchor: unreadable, never ``newer``'s row
        assert newer[b] == CompactCoin(3)


def test_every_committing_connection_is_wal_and_synchronous_full(tmp_path: Path) -> None:
    """The durability the commit gate measured (VNODE-596) is the store's, on every writer.

    A flush is durable once it returns only under WAL with ``synchronous=FULL``; the
    gate's latencies assume it. The writer connection is replaced when a fresh load
    swaps the file in (``_swap_in``), so the pragmas are checked on the replacement
    too, and the reader connections must never write.
    """

    def pragmas(db: sqlite3.Connection) -> tuple[Any, ...]:
        return (
            db.execute("PRAGMA journal_mode").fetchone()[0],
            db.execute("PRAGMA synchronous").fetchone()[0],
            db.execute("PRAGMA journal_size_limit").fetchone()[0],
        )

    want = ("wal", 2, store_mod.JOURNAL_SIZE_LIMIT)
    rng = random.Random(31)
    with StateStore.open(tmp_path) as store:
        assert pragmas(store._db) == want
        m = store.empty_map(INSTANT_STAKE)
        m[_cred(rng)] = CompactCoin(1)
        store.flush([m])
        store.loading(lambda: store.load_map(INSTANT_STAKE, iter(())), fresh=True)
        assert pragmas(store._db) == want  # the connection a fresh load opened
        rows = store.anchor_map(INSTANT_STAKE).ordered_items()
        list(rows)
        (reader,) = store._readers
        assert reader.execute("PRAGMA query_only").fetchone()[0] == 1
