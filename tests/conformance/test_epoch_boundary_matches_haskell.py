"""SNAP, POOLREAP and ``nesPd`` against the 11.2.4 ledger at real epoch boundaries (m7.4.13).

The vectors (tests/conformance/vectors/ledger/epoch-boundary/) were frozen by
``python -m vibe.tools.oracle.epoch_boundary_vectors``: for each case the ledger
oracle loaded a v1 snapshot db-analyser wrote for a devnet chain, before its
epoch's reward-update window, and ticked it to the first slot of the next epoch.
``pre.nes.cbor`` is the state before the tick, ``post.nes.cbor`` after it,
``post.pd.cbor`` the post state's ``PoolDistr`` as the oracle encodes it.

vibe decodes ``pre``, runs its SNAP (``snapTransition``, Shelley Rules/Snap.hs:
75-104) and POOLREAP (``poolReapTransition``, Rules/PoolReap.hs:131-238) in EPOCH's
order (Conway Rules/Epoch.hs:289-294) and the ``nesPd`` step of Conway NEWEPOCH
(NewEpoch.hs:178-188), and must give Haskell's snapshots, ``nesPd`` and pool state
exactly: the same values and the same bytes, no tolerance. The ``chain-e1``,
``chain-e2`` and ``chain-e3`` cases are three consecutive boundaries of one chain.
The ``chain-e1-<mutation>`` cases are ``chain-e1`` with its ledger state edited
(vibe.tools.oracle.epoch_boundary_mutations) so that POOLREAP retires, promotes and
refunds, and ``calculatePoolDistr`` meets zero-stake and zero-delegator pools; the
oracle ticked the edited snapshot, so the post states are still Haskell's.

What is not compared, and why: the state before each boundary has no reward
update (``nesRu = SNothing``), so ``applyRUpd`` does not run (M7.4.15/M7.4.23);
the governance half of EPOCH (enactment, proposals, the DRep pulser, the dormant
counter, ``totalObligation``; M7.4.16/M7.4.17/M7.4.23) is checked only where it
leaves POOLREAP's results unchanged: the chains carry no transactions, so the
deposit pot, the pots and the accounts are compared too.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.core.state.snapshots import calculate_pool_distr
from vibe.cardano.ledger.core.state_codec import enc_pool_distr, enc_pstate, enc_snap_shots
from vibe.cardano.ledger.eras.conway.rules.new_epoch import new_epoch_boundary_state
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.rules.pool_reap import POOLREAP, ShelleyPoolreapState
from vibe.cardano.ledger.eras.shelley.rules.snap import SNAP, SnapEnv
from vibe.cardano.ledger.small_steps import TRC, apply_sts
from vibe.cardano.ledger.state_store.store import StateStore

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

VECTORS = Path(__file__).resolve().parent / "vectors/ledger/epoch-boundary"
META = json.loads((VECTORS / "meta.json").read_text()) if (VECTORS / "meta.json").exists() else {}
CASES = {c["name"]: c for c in META.get("cases", [])}
CONWAY = nes_codec.CONWAY


def _files(name: str) -> dict[str, bytes]:
    case = CASES[name]
    out = {f: (VECTORS / name / f).read_bytes() for f in case["sha256"]}
    for f, data in out.items():
        assert hashlib.sha256(data).hexdigest() == case["sha256"][f], f
    return out


def _bytes(fn: Any, v: Any) -> bytes:
    e = Enc(CONWAY.version)
    fn(e, v)
    return e.result()


def vibe_boundary(nes: Any, e_no: int) -> Any:
    """EPOCH's SNAP and POOLREAP, then NEWEPOCH's result record (``es1 = es0``: no
    reward update to apply).
    """
    es0 = nes.nes_es
    ls0 = es0.es_l_state
    # ``snapTransition`` does not read the protocol parameters (Snap.hs:75-104); the
    # Conway gov state is not decoded here (M7.4.23).
    snapshots1 = apply_sts(SNAP, TRC(SnapEnv(ls0, None), es0.es_snapshots, e_no))
    pr0 = ShelleyPoolreapState(ls0.ls_utxo_state, es0.es_chain_account_state, ls0.ls_cert_state)
    pr1 = apply_sts(POOLREAP, TRC((), pr0, e_no))
    ls1 = dataclasses.replace(ls0, ls_utxo_state=pr1.pr_utxo_st, ls_cert_state=pr1.pr_cert_state)
    es2 = dataclasses.replace(
        es0,
        es_snapshots=snapshots1,
        es_l_state=ls1,
        es_chain_account_state=pr1.pr_chain_account_state,
    )
    return new_epoch_boundary_state(nes, e_no, es0, es2)


def _compare(name: str, pre: Any, post: Any, files: dict[str, bytes]) -> Any:
    case = CASES[name]
    assert pre.nes_ru is None, "the vector must start before the reward-update window"
    assert (pre.nes_el, post.nes_el) == (case["epoch"], case["epoch"] + 1)
    got = vibe_boundary(pre, post.nes_el)
    ss, want_ss = got.nes_es.es_snapshots, post.nes_es.es_snapshots
    assert ss.ss_stake_mark == want_ss.ss_stake_mark
    assert ss.ss_stake_mark_pool_distr == want_ss.ss_stake_mark_pool_distr
    assert ss.ss_stake_set == want_ss.ss_stake_set
    assert ss.ss_stake_go == want_ss.ss_stake_go
    assert ss.ss_fee == want_ss.ss_fee
    assert _bytes(enc_snap_shots, ss) == _bytes(enc_snap_shots, want_ss)
    assert got.nes_pd == post.nes_pd
    assert _bytes(enc_pool_distr, got.nes_pd) == files["post.pd.cbor"]
    # Shelley NewEpoch.hs:169-185: the same as ``calculatePoolDistr`` of the new set.
    assert got.nes_pd == calculate_pool_distr(want_ss.ss_stake_set.ss_snap_shot)
    ps, want_ps = (
        got.nes_es.es_l_state.ls_cert_state.pstate,
        post.nes_es.es_l_state.ls_cert_state.pstate,
    )
    assert ps == want_ps
    assert _bytes(enc_pstate, ps) == _bytes(enc_pstate, want_ps)
    assert (got.nes_el, got.nes_bprev, got.nes_bcur) == (
        post.nes_el,
        post.nes_bprev,
        post.nes_bcur,
    )
    # NEWEPOCH's ``nesRu = SNothing``; the tick's RUPD at the first slot of an epoch
    # does nothing (before the window), so the post state has none either.
    assert got.nes_ru is None is post.nes_ru
    # The chains carry no transactions, so no proposal, donation or enactment: EPOCH's
    # governance half leaves the deposit pot, the pots and the accounts as POOLREAP
    # set them (Epoch.hs:300-370).
    us, want_us = got.nes_es.es_l_state.ls_utxo_state, post.nes_es.es_l_state.ls_utxo_state
    assert us.utxos_deposited == want_us.utxos_deposited
    assert us.utxos_fees == want_us.utxos_fees
    assert got.nes_es.es_chain_account_state == post.nes_es.es_chain_account_state
    accs = got.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map
    want_accs = post.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map
    assert dict(accs) == dict(want_accs)
    return got


@pytest.mark.parametrize("name", sorted(CASES))
def test_epoch_boundary_equals_the_ledger(name: str) -> None:
    files = _files(name)
    pre = nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY)
    post = nes_codec.decode_new_epoch_state(files["post.nes.cbor"], CONWAY)
    _compare(name, pre, post, files)


@pytest.mark.parametrize("name", sorted(CASES))
def test_epoch_boundary_on_the_state_store_equals_the_ledger(name: str, tmp_path: Path) -> None:
    """The same boundary with the large maps in a ``StateStore``: SNAP takes the
    store's ``snapShotFromInstantStake`` (state_store/snapshots.py) and gives the
    same snapshots.
    """
    files = _files(name)
    post = nes_codec.decode_new_epoch_state(files["post.nes.cbor"], CONWAY)
    with StateStore.open(tmp_path) as store:
        pre = nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY, store)
        _compare(name, pre, post, files)


def test_three_consecutive_boundaries_are_covered() -> None:
    if not CASES:
        pytest.skip("epoch-boundary vectors not recorded")
    chain = sorted(
        c["epoch"]
        for c in CASES.values()
        if c["fixture"] == "epoch-boundary/chain" and "mutation" not in c
    )
    assert chain == [1, 2, 3]
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    # Not vacuous: each boundary has three pools with stake, and the sigmas move.
    pds = []
    for n in ("chain-e1", "chain-e2", "chain-e3"):
        post = nes_codec.decode_new_epoch_state(_files(n)["post.nes.cbor"], CONWAY)
        pd = post.nes_es.es_snapshots.ss_stake_mark_pool_distr
        assert len(pd.un_pool_distr) == 3
        pds.append(pd)
    assert pds[0] != pds[1] != pds[2]


def _haskell(name: str) -> tuple[Any, Any]:
    files = _files(name)
    return (
        nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY),
        nes_codec.decode_new_epoch_state(files["post.nes.cbor"], CONWAY),
    )


def _cert(nes: Any) -> tuple[Any, Any]:
    cs = nes.nes_es.es_l_state.ls_cert_state
    return cs.pstate, cs.dstate.ds_accounts.accounts_map


def test_the_mutated_boundaries_are_not_vacuous() -> None:
    """What Haskell did with each edited state, read from its own post state: the
    vectors exercise retirement, promotion, refunds, the treasury, the ``Word64``
    pot drop and ``calculatePoolDistr``'s filter, not an unchanged pool state.
    """
    if not any("mutation" in c for c in CASES.values()):
        pytest.skip("mutated epoch-boundary vectors not recorded")
    # reap: every pool retired; 500 + 300 ADA refunded to one account (pool 2 through
    # its promoted parameters), 200 ADA unclaimed into the treasury; delegations gone;
    # only pool 3's second VRF reference is left.
    pre, post = _haskell("chain-e1-reap")
    ps, accs = _cert(post)
    assert dict(ps.ps_stake_pools) == {} and dict(ps.ps_retiring) == {}
    assert sorted(a.balance.un_compact_coin for a in accs.values()) == [0, 0, 800_000_000]
    assert all(a.stake_pool_delegation is None for a in accs.values())
    assert [n.un_non_zero for n in ps.ps_vrf_key_hashes.values()] == [1]
    t0 = pre.nes_es.es_chain_account_state.cas_treasury.un_coin
    assert post.nes_es.es_chain_account_state.cas_treasury.un_coin == t0 + 200_000_000
    # promote: three promoted states (one dropped for an unregistered pool), pool 3
    # still retiring, one dangling VRF key hash gone.
    pre, post = _haskell("chain-e1-promote")
    ps0, _ = _cert(pre)
    ps, _ = _cert(post)
    assert (len(ps0.ps_future_stake_pool_params), len(ps.ps_future_stake_pool_params)) == (3, 0)
    assert len(ps.ps_stake_pools) == 3 and list(ps.ps_retiring.values()) == [3]
    assert (len(ps0.ps_vrf_key_hashes), len(ps.ps_vrf_key_hashes)) == (5, 4)
    # zero: nesPd keeps the pool whose one delegator has no stake (share 0) and drops
    # the pool without delegators; the new mark has both.
    _, post = _haskell("chain-e1-zero")
    pd = post.nes_pd.un_pool_distr
    zero, none = KeyHash(b"\x55" * 28), KeyHash(b"\x44" * 28)
    assert pd[zero].individual_pool_stake == 0 and none not in pd
    mark = post.nes_es.es_snapshots.ss_stake_mark.ms_snap_shot.ss_stake_pools_snap_shot
    assert mark[none].spss_num_delegators == 0 and mark[zero].spss_stake.un_compact_coin == 0
    # wrap: 2^63 refunded and 2^63 unclaimed; the pot drops by their Word64 sum, 0.
    pre, post = _haskell("chain-e1-wrap")
    dep = lambda n: n.nes_es.es_l_state.ls_utxo_state.utxos_deposited  # noqa: E731
    assert dep(post) == dep(pre)
    t0 = pre.nes_es.es_chain_account_state.cas_treasury.un_coin
    assert post.nes_es.es_chain_account_state.cas_treasury.un_coin == t0 + 2**63
