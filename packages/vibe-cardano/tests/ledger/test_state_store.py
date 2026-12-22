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
import hashlib
import json
import os
import random
import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import DecoderError
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import KeyHashObj, Ptr, ScriptHashObj
from vibe.cardano.ledger.core.keys import KeyHash, ScriptHash
from vibe.cardano.ledger.core.state.state_map import InMemoryStateMap, set_with_delta
from vibe.cardano.ledger.core.state_codec import Interns, cred_ord, ptr_ord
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
from vibe.cardano.ledger.state_store import StaleVersionError, StateStore
from vibe.cardano.ledger.state_store.ledger import flush_ledger_state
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
    return ScriptHashObj(ScriptHash(h)) if rng.random() < 0.3 else KeyHashObj(KeyHash(h))


# -- keys sort in Haskell Ord ------------------------------------------------------------


def test_key_bytes_sort_in_haskell_ord() -> None:
    """``ORDER BY key`` is ``Map.toAscList``: memcmp of the key bytes is ``Ord``.

    The CBOR tags of a credential are the other way round (``[0, keyhash]``), so CBOR
    bytes would put key hashes first; the MemPack tags put script hashes first, as
    Haskell's derived ``Ord`` does (Credential.hs:98-101, 104-118).
    """
    rng = random.Random(3)
    creds = [_cred(rng) for _ in range(500)]
    creds += [KeyHashObj(KeyHash(b"\x00" * 28)), ScriptHashObj(ScriptHash(b"\xff" * 28))]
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


_needs_devnet = pytest.mark.skipif(
    not V2_SNAPSHOT.is_dir(), reason="m7.0.10 ledger vectors not present"
)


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

    e = Enc(version)
    e.map_len(len(entries))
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
                e1, e2 = Enc(version), Enc(version)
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
                KeyHash(rng.choice(pools + pool_ids)) if pools and rng.random() < 0.8 else None,
                rng.choice([None, *_DREPS, DRepKeyHash(KeyHash(rng.randbytes(28)))]),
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
                    stake_pool_delegation=KeyHash(rng.choice(pools)) if pools else None,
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
            sp[KeyHash(new_pool)] = dataclasses.replace(template, sps_delegators=empty)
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
    from vibe.cardano.ledger.core._encoder import Enc
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.credential import KeyHashObj
    from vibe.cardano.ledger.core.keys import KeyHash
    from vibe.cardano.ledger.eras.conway.state import ConwayAccounts, ConwayAccountState
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS
    from vibe.cardano.ledger.eras.conway.state.account import enc_conway_accounts

    path, mode = sys.argv[1], sys.argv[2]
    rng = random.Random(77)
    store = StateStore(path)
    accounts = ConwayAccounts(store.empty_map(ACCOUNTS))

    def digest(a):
        e = Enc(9)
        enc_conway_accounts(e, a)
        return hashlib.sha256(e.result()).hexdigest()

    for i in range(1000):
        delta = {
            KeyHashObj(KeyHash(rng.randbytes(28))): ConwayAccountState(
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
        e = Enc(9)
        enc_conway_accounts(e, ConwayAccounts(store.anchor_map(ACCOUNTS)))
        assert hashlib.sha256(e.result()).hexdigest() == digests[label.decode()]
        if mode == "inject":
            assert label == b"v2"  # v3's flush was killed before COMMIT


def test_crash_mid_flush_leaves_the_previous_version(tmp_path: Path) -> None:
    _crash_and_reopen(tmp_path, "inject")


def test_kill_during_flushes_leaves_a_flushed_version(tmp_path: Path) -> None:
    _crash_and_reopen(tmp_path, "kill")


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
    e = Enc(9)
    enc_conway_instant_stake(e, ConwayInstantStake(plain))
    raw = e.result()
    with StateStore.open(tmp_path) as store:
        got = dec_conway_instant_stake(VersionedDecoder(raw, 9), Interns(store))
        assert dict(got.cis_credential_stake.items()) == plain
        e2 = Enc(9)
        enc_conway_instant_stake(e2, got)
        assert e2.result() == raw


def test_drep_script_hash_delegation_round_trips(tmp_path: Path) -> None:
    rng = random.Random(10)
    c = _cred(rng)
    st = ConwayAccountState(
        CompactCoin(5),
        CompactCoin(6),
        KeyHash(rng.randbytes(28)),
        DRepScriptHash(ScriptHash(rng.randbytes(28))),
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
        with store.loading(fresh=True):
            store.load_set(POOL_DELEGATORS, pool, (cred_key(c) for c in members))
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
