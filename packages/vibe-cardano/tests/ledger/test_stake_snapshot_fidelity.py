"""M7.4.4c adversarial review (VNODE-596): cases where the store could disagree with Haskell.

* a group built after a restart must not reuse the table names of a group that the
  restart retired and no flush has reaped yet (criterion 8: a restart inside the k-block
  window after an epoch boundary replays the boundary and rebuilds its mark);
* ``psDRepState`` streamed into the store keeps Haskell's verdicts: ``DRepState`` and,
  below version 12, ``Anchor`` are ``RecD`` records, so an indefinite-length array is
  rejected (Coders.hs:482);
* SNAP before Conway resolves the pointer stake (``resolveShelleyInstantStake``,
  Shelley/State/Stake.hs:148-172), and a delegation to an unregistered pool still counts;
* a rollback across two epoch boundaries finds the old mark, set and go, and a fork that
  re-crosses them builds the same snapshots.
"""

from __future__ import annotations

import dataclasses
import gc
import random
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import DecoderError, Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core.base_types import unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import (
    Ptr,
    key_hash_obj,
)
from vibe.cardano.ledger.core.state.stake import StakeWithDelegation
from vibe.cardano.ledger.core.state_codec import (
    calculate_pool_distr,
    enc_anchor,
    enc_credential,
    enc_snap_shot,
    enc_snap_shots,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import Anchor
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState, enc_drep_state
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.state import (
    ShelleyAccounts,
    ShelleyAccountState,
    ShelleyInstantStake,
)
from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.ledger.state_store.ledger import flush_ledger_state
from vibe.cardano.ledger.state_store.snapshots import (
    StoredPulserGovState,
    _materialize_snap_shot,
    dec_gov_state_into_store,
    ledger_state_groups,
    rotate_snapshots,
)

from .test_ledger_state_golden import CONSENSUS, DISK
from .test_state_store import _cred, _devnet_state, _needs_devnet

CONWAY = nes_codec.CONWAY
_U64 = 1 << 64


def _swd(rng: random.Random) -> StakeWithDelegation:
    return StakeWithDelegation(
        unsafe_non_zero(CompactCoin(rng.randrange(1, 1 << 40))), rng.randbytes(28)
    )


def _enc(snap: Any) -> bytes:
    e = Encoder(Version(9))
    enc_snap_shot(e, snap)
    return e.result()


# -- group ids after a restart ---------------------------------------------------------------


def test_a_group_built_after_a_restart_never_reuses_a_retired_groups_tables(
    tmp_path: Path,
) -> None:
    """Built, not flushed, restarted: the open retires the group; the replay rebuilds it.

    The retired group's tables wait in ``dead_tables`` until flushes reap them, so the
    rebuilt group needs a new id; reaping must never touch the new group's rows.
    """
    rng = random.Random(3)
    active = {_cred(rng): _swd(rng) for _ in range(7)}
    with StateStore.open(tmp_path) as store:
        snap = _materialize_snap_shot(store, active, {})
        old_gid = snap.ss_active_stake.un_active_stake.group.gid
        want = _enc(snap)
        del snap
        gc.collect()
    with StateStore.open(tmp_path) as store:
        assert old_gid not in store.group_ids()  # retired on open
        assert store.dead_tables()  # not reaped: no flush yet
        again = _materialize_snap_shot(store, active, {})
        assert again.ss_active_stake.un_active_stake.group.gid != old_gid
        assert _enc(again) == want
        for _ in range(10):
            if not store.dead_tables():
                break
            store.flush([], label=b"x")
        assert not store.dead_tables()
        assert _enc(again) == want
    # and once more across a second restart, now with the rebuilt group flushed away too
    with StateStore.open(tmp_path) as store:
        third = _materialize_snap_shot(store, active, {})
        assert _enc(third) == want


# -- psDRepState verdicts --------------------------------------------------------------------


def _gov_with_drep_state(gov: StoredPulserGovState, cred: Any, drep_state: bytes) -> bytes:
    """The gov state with ``psDRepState`` replaced by one DRep whose state is ``drep_state``."""
    e = Encoder(Version(9))
    e.encode_pre_encoded(gov.head)
    e.encode_map_len(1)
    enc_credential(e, cred)
    e.encode_pre_encoded(drep_state)
    e.encode_pre_encoded(gov.tail)
    return e.result()


def _drep_state_bytes(s: DRepState) -> bytes:
    e = Encoder(Version(9))
    enc_drep_state(e, s)
    return e.result()


def _indefinite(definite: bytes, n: int) -> bytes:
    assert definite[0] == 0x80 + n
    return b"\x9f" + definite[1:] + b"\xff"


@_needs_devnet
@pytest.mark.parametrize("form", ["definite", "indefinite_drep_state", "indefinite_anchor"])
def test_streamed_ps_drep_state_keeps_the_recd_verdicts(tmp_path: Path, form: str) -> None:
    """``DRepState`` is ``RecD`` (DRep.hs:178-191) and so, at version 9, is ``Anchor``
    (BaseTypes.hs:1003-1011): ``decodeCount (RecD cn) n = decodeRecordNamed "RecD"
    (const n) (pure (n, cn))`` (Coders.hs:482) checks the length before any field, so an
    indefinite-length array fails with "Excess terms in array". A definite one decodes.
    """
    rng = random.Random(9)
    with StateStore.open(tmp_path) as store:
        nes = nes_codec.decode_new_epoch_state(_devnet_state(), CONWAY, store)
        gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
        assert isinstance(gov, StoredPulserGovState)
        anchor = Anchor("https://example.com/a.json", bytes(range(32)))
        s = DRepState(321, anchor, CompactCoin(500_000_000), frozenset({_cred(rng)}))
        body = _drep_state_bytes(s)
        if form == "indefinite_drep_state":
            body = _indefinite(body, 4)
        elif form == "indefinite_anchor":
            ea = Encoder(Version(9))
            enc_anchor(ea, anchor)
            a = ea.result()
            assert body.count(a) == 1
            body = body.replace(a, _indefinite(a, 2))
        data = _gov_with_drep_state(gov, _cred(rng), body)
        if form == "definite":
            got = dec_gov_state_into_store(VersionedDecoder(data, 9), store)
            assert got.encoded() == data
            return
        with pytest.raises(DecoderError, match="Excess terms in array"):
            dec_gov_state_into_store(VersionedDecoder(data, 9), store)


# -- SNAP before Conway: pointer stake ---------------------------------------------------------


def _ref_resolve_shelley(ist: ShelleyInstantStake, acc: ShelleyAccounts) -> dict[Any, Any]:
    """``resolveShelleyInstantStake`` transcribed (Shelley/State/Stake.hs:148-172, core
    Stake.hs:220-246): the credential stake merged with the accounts, then each pointer's
    stake added to the registered, delegated credential its pointer names.
    """
    out: dict[Any, tuple[int, bytes]] = {}
    for cred, a in acc.sa_states.items():
        pool = a.stake_pool_delegation
        if pool is None:
            continue
        inst = ist.sis_credential_stake.get(cred)
        bal = a.balance.un_compact_coin
        if inst is not None:
            out[cred] = ((inst.un_compact_coin + bal) % _U64, pool)
        elif bal != 0:
            out[cred] = (bal, pool)
    for ptr, c in ist.sis_ptr_stake.items():
        cred = acc.sa_ptrs.get(ptr)
        if cred is None:
            continue
        a = acc.sa_states.get(cred)
        if a is None or a.stake_pool_delegation is None:
            continue
        old = out.get(cred)
        total = c.un_compact_coin if old is None else (old[0] + c.un_compact_coin) % _U64
        out[cred] = (total, a.stake_pool_delegation)
    return {
        k: StakeWithDelegation(unsafe_non_zero(CompactCoin(s)), p) for k, (s, p) in out.items()
    }


def _babbage_nes() -> Any:
    name, era, locate = next(d for d in DISK if d[0].endswith("LedgerState_Babbage"))
    data = (CONSENSUS / name).read_bytes()
    s, e = locate(data)
    return nes_codec.decode_new_epoch_state(data[s:e], era), era


def test_pre_conway_snap_counts_the_pointer_stake(tmp_path: Path) -> None:
    nes, _era = _babbage_nes()
    rng = random.Random(4)
    ls = nes.nes_es.es_l_state
    pools = list(ls.ls_cert_state.pstate.ps_stake_pools)
    pool = bytes(pools[0]) if pools else rng.randbytes(28)
    gone = rng.randbytes(28)  # a pool that is not registered (retired)
    creds = [key_hash_obj(rng.randbytes(28)) for _ in range(7)]
    a, b, c, d_, e_, f, g = creds
    ptrs = [Ptr(10 + i, i, 0) for i in range(7)]

    def acct(i: int, bal: int, p: KeyHash | None) -> ShelleyAccountState:
        return ShelleyAccountState(ptrs[i], CompactCoin(bal), CompactCoin(2_000_000), p)

    states = {
        a: acct(0, 5, pool),  # instant 10 + balance 5 + pointer 7
        b: acct(1, 0, pool),  # only pointer stake: 3
        c: acct(2, 4, None),  # not delegated: nothing
        f: acct(5, 8, gone),  # delegated to an unregistered pool: still active stake
        g: acct(6, 0, pool),  # pointer stake only, wrapping Word64 with its instant stake
    }
    accounts = ShelleyAccounts(states, {ptrs[i]: creds[i] for i in (0, 1, 2, 5, 6)})
    ist = ShelleyInstantStake(
        {a: CompactCoin(10), e_: CompactCoin(9), g: CompactCoin(_U64 - 2)},  # e_: unregistered
        {
            ptrs[0]: CompactCoin(7),
            ptrs[1]: CompactCoin(3),
            ptrs[2]: CompactCoin(4),
            ptrs[3]: CompactCoin(11),  # names no account (d_ never registered)
            Ptr(99, 0, 0): CompactCoin(13),  # names nothing
            ptrs[6]: CompactCoin(5),
        },
    )
    del d_
    cs = ls.ls_cert_state
    dstate = dataclasses.replace(cs.dstate, ds_accounts=accounts)
    cs2 = dataclasses.replace(cs, shelley_cert_d_state=dstate)
    us = dataclasses.replace(ls.ls_utxo_state, utxos_instant_stake=ist)
    ls2 = dataclasses.replace(ls, ls_utxo_state=us, ls_cert_state=cs2)
    want = _ref_resolve_shelley(ist, accounts)
    assert want[a].swd_stake.un_non_zero.un_compact_coin == 22
    assert want[b].swd_stake.un_non_zero.un_compact_coin == 3
    assert f in want and c not in want and e_ not in want
    assert want[g].swd_stake.un_non_zero.un_compact_coin == 3  # (2^64 - 2 + 5) mod 2^64
    with StateStore.open(tmp_path) as store:
        ss = rotate_snapshots(store, nes.nes_es.es_snapshots, ls2, 77)
        mark = ss.ss_stake_mark.ms_snap_shot
        assert dict(mark.ss_active_stake.un_active_stake.items()) == want
        total = sum(v.swd_stake.un_non_zero.un_compact_coin for v in want.values())
        assert mark.ss_total_active_stake.un_non_zero == Coin(total)
        assert ss.ss_stake_mark_pool_distr == calculate_pool_distr(mark)


# -- rollback across two epoch boundaries ------------------------------------------------------


def _with_snapshots(nes: Any, ss: Any) -> Any:
    return dataclasses.replace(nes, nes_es=dataclasses.replace(nes.nes_es, es_snapshots=ss))


def _enc_all(ss: Any) -> bytes:
    e = Encoder(Version(9))
    enc_snap_shots(e, ss)
    return e.result()


@_needs_devnet
def test_rollback_across_two_epoch_boundaries_and_a_fork_that_recrosses_them(
    tmp_path: Path,
) -> None:
    with StateStore.open(tmp_path) as store:
        nes0 = nes_codec.decode_new_epoch_state(_devnet_state(), CONWAY, store)
        flush_ledger_state(store, nes0, b"v0")
        ls = nes0.nes_es.es_l_state
        want0 = _enc_all(nes0.nes_es.es_snapshots)
        pd0 = nes0.nes_es.es_snapshots.ss_stake_mark_pool_distr
        ss1 = rotate_snapshots(store, nes0.nes_es.es_snapshots, ls, 101)
        ss2 = rotate_snapshots(store, ss1, ls, 102)
        want2 = _enc_all(ss2)
        built = set(ledger_state_groups(_with_snapshots(nes0, ss2))) - set(
            ledger_state_groups(nes0)
        )
        assert len(built) == 2
        # roll back across both boundaries: the two marks have no version left
        del ss1, ss2
        gc.collect()
        flush_ledger_state(store, nes0, b"v0")
        assert not built & set(store.group_ids())
        assert _enc_all(nes0.nes_es.es_snapshots) == want0
        assert nes0.nes_es.es_snapshots.ss_stake_mark_pool_distr == pd0
        # the fork re-crosses both boundaries: new groups, the same snapshots
        ss2b = rotate_snapshots(
            store, rotate_snapshots(store, nes0.nes_es.es_snapshots, ls, 101), ls, 102
        )
        assert not built & set(ledger_state_groups(_with_snapshots(nes0, ss2b)))
        for _ in range(100):
            if not store.dead_tables():
                break
            store.flush([], label=b"v0")
        assert _enc_all(ss2b) == want2
        nes2 = _with_snapshots(nes0, ss2b)
        del nes0
        gc.collect()
        flush_ledger_state(store, nes2, b"v2")
        assert nes_codec.encode_new_epoch_state(nes2, CONWAY)  # encodes from the tables
        assert _enc_all(nes2.nes_es.es_snapshots) == want2


# -- other RecD records on the snapshot / NES path ---------------------------------------------


def _bls_key_state_bytes() -> bytes:
    import pyblst

    from vibe.cardano.ledger.core.state_codec import BlsKey, BlsKeyState, enc_bls_key_state

    vk = pyblst.BlstP2Element().hash_to_group(b"vk", b"vibe-test").compress()
    pop = pyblst.BlstP1Element().hash_to_group(b"pop", b"vibe-test").compress()
    e = Encoder(Version(9))
    enc_bls_key_state(e, BlsKeyState(BlsKey(vk, pop), 12))
    return e.result()


def _pool_distr_bytes() -> bytes:
    from vibe.cardano.ledger.core.state_codec import PoolDistr, enc_pool_distr

    e = Encoder(Version(9))
    enc_pool_distr(e, PoolDistr({}, unsafe_non_zero(Coin(7))))
    return e.result()


@pytest.mark.parametrize("record", ["BlsKeyState", "PoolDistr"])
@pytest.mark.parametrize("indef", [False, True])
def test_recd_records_reject_an_indefinite_array(record: str, indef: bool) -> None:
    """``BlsKeyState`` (``spssBlsKey`` in every ``StakePoolSnapShot``; StakePool.hs:551-556)
    and ``PoolDistr`` (``nesPd``; PoolDistr.hs:151-156) are ``RecD``: an indefinite-length
    array fails with "Excess terms in array" (Coders.hs:482); a definite one decodes.
    """
    from vibe.cardano.ledger.core.state_codec import dec_bls_key_state, dec_pool_distr

    data, dec = (
        (_bls_key_state_bytes(), dec_bls_key_state)
        if record == "BlsKeyState"
        else (_pool_distr_bytes(), dec_pool_distr)
    )
    if not indef:
        dec(VersionedDecoder(data, 9))
        return
    with pytest.raises(DecoderError, match="Excess terms in array"):
        dec(VersionedDecoder(_indefinite(data, 2), 9))
