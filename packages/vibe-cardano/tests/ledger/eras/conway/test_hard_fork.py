"""Conway's HARDFORK rule (M7.4.23b, VNODE-689): the two state updates and the version switch.

Haskell (cardano-ledger 8af7a3a9):
eras/conway/impl/src/Cardano/Ledger/Conway/Rules/HardFork.hs (``HardFork.hs``):
``hardforkTransition`` :66-78, ``updateDRepDelegations`` :80-103,
``oldPopulateVRFKeyHashes`` :105-118; ``addVRFKeyHashOccurrence``
libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:501-511. The Imp
transcriptions are of eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/HardForkSpec.hs
(``HardForkSpec.hs``). Each unit test names the mutation it kills.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.core_types import ScriptHash
from vibe.cardano.ledger.core.base_types import ProtVer, unsafe_non_zero
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import credential_hash, script_hash_obj
from vibe.cardano.ledger.core.state.cert_state import add_vrf_key_hash_occurrence
from vibe.cardano.ledger.core.state.governance import (
    DefinitePParamsUpdate,
    decode_future_pparams,
)
from vibe.cardano.ledger.core.state.state_map import StateSet, set_with_delta
from vibe.cardano.ledger.core.state_codec import cred_ord
from vibe.cardano.ledger.eras.conway.governance.state import (
    decode_conway_gov_state,
    encode_conway_gov_state,
)
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.ledger.eras.conway.rules.epoch import EPOCH, HardForkEvent, epoch_transition
from vibe.cardano.ledger.eras.conway.rules.hard_fork import (
    HARDFORK,
    ConwayHardForkEvent,
    hardfork_transition,
    old_populate_vrf_key_hashes,
    update_drep_delegations,
)
from vibe.cardano.ledger.eras.conway.rules.new_epoch import new_epoch_transition
from vibe.cardano.ledger.eras.conway.state.cert_state import enc_conway_cert_state
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
from vibe.cardano.ledger.eras.conway.tx_cert import (
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
    DRepKeyHash,
    DRepScriptHash,
    RegPool,
)
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.rules.pool import (
    POOL,
    PoolEnv,
    VRFKeyHashAlreadyRegistered,
)
from vibe.cardano.ledger.small_steps import TRC, apply_sts_opts
from vibe.cardano.ledger.state_store.snapshots import StoredPulserGovState
from vibe.cardano.ledger.state_store.store import StateStore

from ..shelley._boundary import (
    OPTS,
    ROOT,
    account,
    base_nes,
    cred,
    globals_,
    kh,
    params,
    pool_state,
    vrf,
    with_ledger,
)

pytestmark = pytest.mark.unit

W64_MAX = 2**64 - 1
POOL_DEPOSIT = 500_000_000


def drep(expiry: int = 100, delegs: tuple[Any, ...] = ()) -> DRepState:
    return DRepState(expiry, None, CompactCoin(500_000_000), frozenset(delegs))


def _cs(nes: Any) -> Any:
    return nes.nes_es.es_l_state.ls_cert_state


def _counts(ps: Any) -> dict[Any, int]:
    return {k: v.un_non_zero for k, v in ps.ps_vrf_key_hashes.items()}


# ---------------------------------------------------------------------------
# updateDRepDelegations (HardFork.hs:80-103)
# ---------------------------------------------------------------------------


def _drep_world() -> Any:
    """DReps 20 (key) and 30 (script) registered; 21 not. Accounts:

    * 10 -> DRep 20, but missing from 20's set (inconsistent: added);
    * 11 -> DRep 21 (unregistered: the delegation is dropped);
    * 12 -> AlwaysAbstain, 13 -> AlwaysNoConfidence (kept, in no set);
    * 14 -> script DRep 30 (already in 30's set: kept);
    * 15 -> no DRep, but listed in 20's set (removed);
    * 16 (unregistered) listed in 30's set (removed).
    """
    sh = ScriptHash(bytes([30]) * 28)
    return with_ledger(
        base_nes(),
        accounts={
            cred(10): account(0, None, 0, DRepKeyHash(kh(20))),
            cred(11): account(0, None, 0, DRepKeyHash(kh(21))),
            cred(12): account(0, None, 0, DRepAlwaysAbstain()),
            cred(13): account(0, None, 0, DRepAlwaysNoConfidence()),
            cred(14): account(0, None, 0, DRepScriptHash(sh)),
            cred(15): account(0, None, 0, None),
        },
        dreps={
            cred(20): drep(delegs=(cred(15),)),
            script_hash_obj(sh): drep(delegs=(cred(14), cred(16))),
        },
    )


def test_update_drep_delegations_rebuilds_the_sets_and_drops_dangling_delegations() -> None:
    """The sets are rebuilt from the accounts only (``drepDelegs = Set.empty`` first), a
    delegation to an unregistered DRep is cleared (``Map.updateLookupWithKey`` gives
    ``Nothing``), predefined DReps are left alone. Mutation guards: not resetting the
    sets (15 and 16 stay); keeping 11's delegation; clearing AlwaysAbstain.
    """
    nes = _drep_world()
    sh = script_hash_obj(ScriptHash(bytes([30]) * 28))
    cs = update_drep_delegations(_cs(nes))
    dreps = dict(cs.vstate.vs_dreps)
    assert dreps[cred(20)].drep_delegs == frozenset({cred(10)})
    assert dreps[sh].drep_delegs == frozenset({cred(14)})
    assert dreps[cred(20)].drep_expiry == 100  # the rest of the DRep state is kept
    acc = dict(cs.dstate.ds_accounts.accounts_map)
    assert acc[cred(11)].drep_delegation is None
    assert acc[cred(10)].drep_delegation == DRepKeyHash(kh(20))
    assert acc[cred(12)].drep_delegation == DRepAlwaysAbstain()
    assert acc[cred(13)].drep_delegation == DRepAlwaysNoConfidence()
    assert acc[cred(11)].balance == CompactCoin(0)  # only the DRep field changes
    # the input is not modified
    old = _cs(nes)
    assert dict(old.vstate.vs_dreps)[cred(20)].drep_delegs == frozenset({cred(15)})
    assert old.dstate.ds_accounts.accounts_map[cred(11)].drep_delegation == DRepKeyHash(kh(21))


def test_update_drep_delegations_on_a_consistent_state_changes_nothing() -> None:
    """A consistent state comes back as it is (the same object, no new map versions)."""
    nes = with_ledger(
        base_nes(),
        accounts={cred(10): account(0, None, 0, DRepKeyHash(kh(20)))},
        dreps={cred(20): drep(delegs=(cred(10),)), cred(21): drep()},
    )
    cs = _cs(nes)
    assert update_drep_delegations(cs) is cs


# ---------------------------------------------------------------------------
# oldPopulateVRFKeyHashes (HardFork.hs:105-118), addVRFKeyHashOccurrence
# ---------------------------------------------------------------------------


def test_old_populate_adds_on_top_of_the_existing_counts() -> None:
    """Bug-compatible: the counts already there are kept and added to, and a future VRF
    key hash equal to the current one counts twice. Pools 1 and 2 share vrf 1; pool 2's
    future parameters keep vrf 1; pool 3 re-registers with vrf 9; a stray count of vrf 7
    stays. Mutation guards: starting from an empty map (``populateVRFKeyHashes``);
    skipping a future VRF equal to the current one; skipping the future parameters.
    """
    pools = {
        kh(1): pool_state(params(kh(1), vrf(1), cred(10)), POOL_DEPOSIT, []),
        kh(2): pool_state(params(kh(2), vrf(1), cred(10)), POOL_DEPOSIT, []),
        kh(3): pool_state(params(kh(3), vrf(3), cred(10)), POOL_DEPOSIT, []),
    }
    future = {kh(2): params(kh(2), vrf(1), cred(10)), kh(3): params(kh(3), vrf(9), cred(10))}
    nes = with_ledger(base_nes(), pools=pools, future=future, vrfs={vrf(1): 1, vrf(7): 4})
    ps = old_populate_vrf_key_hashes(_cs(nes).pstate)
    assert _counts(ps) == {vrf(1): 4, vrf(3): 1, vrf(7): 4, vrf(9): 1}
    assert list(ps.ps_vrf_key_hashes) == sorted(ps.ps_vrf_key_hashes, key=bytes)
    assert ps.ps_stake_pools == _cs(nes).pstate.ps_stake_pools  # nothing else changes


def test_add_vrf_key_hash_occurrence_saturates_at_word64_max() -> None:
    """``fromMaybe oldVal $ mapNonZero (+ 1) oldVal``: ``maxBound + 1`` wraps to 0, which
    is not a ``NonZero``, so the old count stays. Mutation guard: an unbounded ``+ 1``.
    """
    m = {vrf(1): unsafe_non_zero(W64_MAX), vrf(2): unsafe_non_zero(W64_MAX - 1)}
    add_vrf_key_hash_occurrence(vrf(1), m)
    add_vrf_key_hash_occurrence(vrf(2), m)
    add_vrf_key_hash_occurrence(vrf(3), m)
    assert {k: v.un_non_zero for k, v in m.items()} == {
        vrf(1): W64_MAX,
        vrf(2): W64_MAX,
        vrf(3): 1,
    }


# ---------------------------------------------------------------------------
# hardforkTransition (HardFork.hs:66-78)
# ---------------------------------------------------------------------------


def _both_world() -> Any:
    """A state both updates would change: a dangling DRep delegation and an unpopulated
    VRF count.
    """
    return with_ledger(
        _drep_world(),
        pools={kh(1): pool_state(params(kh(1), vrf(1), cred(10)), POOL_DEPOSIT, [])},
    )


@pytest.mark.parametrize(
    ("pv", "dreps_rebuilt", "vrfs_populated"),
    [
        (ProtVer(9, 0), False, False),
        (ProtVer(10, 0), True, False),
        (ProtVer(10, 3), True, False),
        (ProtVer(11, 0), False, True),
        (ProtVer(11, 1), False, True),
        (ProtVer(12, 0), False, False),
    ],
)
def test_hardfork_selects_the_update_by_major_version(
    pv: ProtVer, dreps_rebuilt: bool, vrfs_populated: bool
) -> None:
    """Major 10 rebuilds the DRep delegations, 11 populates the VRF key hashes, anything
    else is ``id`` (major 12, Dijkstra, is the combinator's translation, not this rule's).
    The event carries the signal. Mutation guards: comparing the whole ``ProtVer`` (the
    minor bumps); swapping the two updates.
    """
    nes = _both_world()
    es0 = nes.nes_es
    (es, failures), events = apply_sts_opts(HARDFORK, OPTS, TRC((), es0, pv), globals_())
    assert failures == ()
    assert list(events) == [ConwayHardForkEvent(pv)]
    cs, cs0 = es.es_l_state.ls_cert_state, es0.es_l_state.ls_cert_state
    acc = cs.dstate.ds_accounts.accounts_map
    assert (acc[cred(11)].drep_delegation is None) is dreps_rebuilt
    assert (_counts(cs.pstate) == {vrf(1): 1}) is vrfs_populated
    if not dreps_rebuilt and not vrfs_populated:
        assert es is es0
    assert hardfork_transition(globals_(), es0, pv) == es
    assert cs0.dstate.ds_accounts.accounts_map[cred(11)].drep_delegation is not None


# ---------------------------------------------------------------------------
# The store: delegator sets stay in the store, written as deltas
# ---------------------------------------------------------------------------

VECTORS = ROOT / "tests/conformance/vectors/ledger/epoch-boundary"
META = json.loads((VECTORS / "meta.json").read_text()) if (VECTORS / "meta.json").exists() else {}
CASES = {c["name"]: c for c in META.get("cases", [])}


def _pre(store: StateStore | None = None) -> Any:
    if "chain-e1" not in CASES:
        pytest.skip("epoch-boundary vectors not recorded")
    data = (VECTORS / "chain-e1" / "pre.nes.cbor").read_bytes()
    assert hashlib.sha256(data).hexdigest() == CASES["chain-e1"]["sha256"]["pre.nes.cbor"]
    return nes_codec.decode_new_epoch_state(data, nes_codec.CONWAY, store)


def _make_inconsistent(nes: Any) -> Any:
    """The first account re-delegates to an unregistered DRep (its old DRep still lists
    it); the second DRep's set gains the third account, which does not delegate to it.
    """
    cs = _cs(nes)
    accounts = cs.dstate.ds_accounts
    creds = sorted(accounts.accounts_map, key=cred_ord)
    a0 = accounts.accounts_map[creds[0]]
    accounts2 = accounts.with_delta(
        {creds[0]: dataclasses.replace(a0, drep_delegation=DRepKeyHash(kh(99)))}
    )
    dreps = cs.vstate.vs_dreps
    d_keys = sorted(dreps, key=cred_ord)
    d1 = dreps[d_keys[1]]
    dreps2 = dreps.copy()
    dreps2.apply_delta(
        {
            d_keys[1]: dataclasses.replace(
                d1, drep_delegs=set_with_delta(d1.drep_delegs, {creds[2]: True})
            )
        }
    )
    cs2 = dataclasses.replace(
        cs,
        conway_cert_v_state=dataclasses.replace(cs.vstate, vs_dreps=dreps2),
        conway_cert_d_state=dataclasses.replace(cs.dstate, ds_accounts=accounts2),
    )
    return _with_cs(nes, cs2)


def _with_cs(nes: Any, cs: Any) -> Any:
    es = nes.nes_es
    ls = dataclasses.replace(es.es_l_state, ls_cert_state=cs)
    return dataclasses.replace(nes, nes_es=dataclasses.replace(es, es_l_state=ls))


def test_update_drep_delegations_on_the_store_matches_memory(tmp_path: Path) -> None:
    """On store-backed accounts and DReps the result equals the in-memory one; a changed
    DRep's set stays a store ``StateSet`` (a delta on the old one, not a rewrite) and an
    unchanged DRep keeps its state object.
    """
    mem = update_drep_delegations(_cs(_make_inconsistent(_pre())))
    with StateStore.open(tmp_path) as store:
        pre = _make_inconsistent(_pre(store))
        before = dict(_cs(pre).vstate.vs_dreps.items())
        cs = update_drep_delegations(_cs(pre))
        after = dict(cs.vstate.vs_dreps.items())
        assert {k: set(v.drep_delegs) for k, v in after.items()} == {
            k: set(v.drep_delegs) for k, v in mem.vstate.vs_dreps.items()
        }
        assert dict(cs.dstate.ds_accounts.accounts_map) == dict(
            mem.dstate.ds_accounts.accounts_map
        )
        changed = [k for k in after if set(after[k].drep_delegs) != set(before[k].drep_delegs)]
        assert len(changed) == 2  # the old DRep of account 0, and DRep 1
        assert all(isinstance(after[k].drep_delegs, StateSet) for k in changed)
    # In memory: the two sets back to the consistent ones, account 0's DRep dropped.
    acc = mem.dstate.ds_accounts.accounts_map
    creds = sorted(acc, key=cred_ord)
    assert acc[creds[0]].drep_delegation is None
    for d, s in mem.vstate.vs_dreps.items():
        assert set(s.drep_delegs) == {
            c for c, a in acc.items() if a.drep_delegation == DRepKeyHash(credential_hash(d))
        }


# ---------------------------------------------------------------------------
# Imp: HardForkSpec.hs
# ---------------------------------------------------------------------------


def _at_v10_with_v11_next(nes: Any) -> Any:
    gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    cur = gov.cgs_cur_pparams
    assert cur.cpp_protocol_version.major == 10
    bumped = dataclasses.replace(cur, cpp_protocol_version=ProtVer(11, 0))
    return with_ledger(
        nes, gov=dataclasses.replace(gov, cgs_future_pparams=DefinitePParamsUpdate(bumped))
    )


def _boundary(nes: Any) -> Any:
    es = epoch_transition(globals_(), nes.nes_es, nes.nes_el + 1)
    return dataclasses.replace(nes, nes_es=es, nes_el=nes.nes_el + 1)


def test_imp_vrf_keyhashes_get_populated_at_the_v11_hard_fork() -> None:
    """HardForkSpec.hs:28-52 "VRF Keyhashes get populated at v11 HardFork", at the
    boundary that enacts PV 11 (the ``HardForkInitiation`` vote is M7.4.17's; the
    certificates are the POOL rule's, so the PState they leave is written directly).

    Before the fork (PV 10, ``psVRFKeyHashes`` empty, :50): kh1 registered with vrf1 and
    re-registered with vrf3 (future parameters, promoted by POOLREAP at the boundary);
    kh2 and kh3 share vrf2; kh4 (vrf4) retires at this boundary; kh5 (vrf5) retires
    later. After: ``[(vrf2, 2), (vrf3, 1), (vrf5, 1)]`` (:52). POOLREAP runs before
    HARDFORK in the same EPOCH, so the promoted vrf3 counts and vrf1 and vrf4 do not.
    """
    pools = {
        kh(i): pool_state(params(kh(i), vrf(v), cred(10)), POOL_DEPOSIT, [])
        for i, v in ((1, 1), (2, 2), (3, 2), (4, 4), (5, 5))
    }
    nes = with_ledger(
        base_nes(),
        accounts={cred(10): account(0, None)},
        pools=pools,
        future={kh(1): params(kh(1), vrf(3), cred(10))},
        retiring={kh(4): 1, kh(5): 5},
        deposited=5 * POOL_DEPOSIT,
    )
    assert _cs(nes).pstate.ps_vrf_key_hashes == {}
    out = _boundary(_at_v10_with_v11_next(nes))
    assert _counts(_cs(out).pstate) == {vrf(2): 2, vrf(3): 1, vrf(5): 1}


def test_imp_retiring_a_pool_with_a_duplicate_vrf_after_the_v11_hard_fork() -> None:
    """HardForkSpec.hs:54-82 "Retiring a stake pool with a duplicate VRF Keyhash after
    v11 HardFork", its boundary steps: three pools with one VRF before the fork give
    ``[(vrf, 3)]`` (:65); kh1 and kh2 retire at the next boundary, leaving
    ``[(vrf, 1)]`` (:71); kh3 retires at the one after, leaving ``[]`` (:82). In between,
    the POOL rule (``poolTransition``, eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/
    Pool.hs:208-324, ported in M7.4.10) refuses a new pool with the still-registered VRF
    (``VRFKeyHashAlreadyRegistered kh4 vrf``, :73-78) and accepts it once the count is
    gone (:84-85). The retirements, the vote and the transaction around the certificates
    are written directly.
    """
    pools = {
        kh(i): pool_state(params(kh(i), vrf(1), cred(10)), POOL_DEPOSIT, []) for i in (1, 2, 3)
    }
    nes = with_ledger(
        base_nes(),
        accounts={cred(10): account(0, None)},
        pools=pools,
        deposited=3 * POOL_DEPOSIT,
    )
    nes = _boundary(_at_v10_with_v11_next(nes))
    assert _counts(_cs(nes).pstate) == {vrf(1): 3}
    nes = with_ledger(nes, retiring={kh(1): nes.nes_el + 1, kh(2): nes.nes_el + 1})
    nes = _boundary(nes)
    assert _counts(_cs(nes).pstate) == {vrf(1): 1}
    # :73-78, registration of the same vrf is disallowed
    _ps, failures = _pool(nes, RegPool(params(kh(4), vrf(1), cred(10))))
    assert failures == (VRFKeyHashAlreadyRegistered(kh(4), vrf(1)),)
    nes = with_ledger(nes, retiring={kh(3): nes.nes_el + 1})
    nes = _boundary(nes)
    assert _counts(_cs(nes).pstate) == {}
    # :84-85, and allowed once no pool holds it
    ps, failures = _pool(nes, RegPool(params(kh(4), vrf(1), cred(10))))
    assert failures == ()
    assert _counts(ps) == {vrf(1): 1}


def _pool(nes: Any, cert: Any) -> tuple[Any, tuple[Any, ...]]:
    """One POOL step (Pool.hs:208-324) on ``nes``'s ``PState``, at its epoch and current
    parameters (``PoolEnv``, Pool.hs:74-76).
    """
    cur = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.cgs_cur_pparams
    (ps, failures), _events = apply_sts_opts(
        POOL, OPTS, TRC(PoolEnv(nes.nes_el, cur), _cs(nes).pstate, cert), globals_()
    )
    return ps, tuple(failures)


def test_the_hard_fork_event_is_wrapped_by_epoch() -> None:
    nes = _at_v10_with_v11_next(base_nes())
    (_es, failures), events = apply_sts_opts(
        EPOCH, OPTS, TRC((), nes.nes_es, nes.nes_el + 1), globals_()
    )
    assert failures == ()
    assert events[-1] == HardForkEvent(ConwayHardForkEvent(ProtVer(11, 0)))


# ---------------------------------------------------------------------------
# The 11.2.4 ledger: hard-fork epoch boundaries (epoch-boundary-hardfork vectors)
# ---------------------------------------------------------------------------

HF_VECTORS = ROOT / "tests/conformance/vectors/ledger/epoch-boundary-hardfork"
HF_META = (
    json.loads((HF_VECTORS / "meta.json").read_text())
    if (HF_VECTORS / "meta.json").exists()
    else {}
)
HF_CASES = {c["name"]: c for c in HF_META.get("cases", [])}
CONWAY = nes_codec.CONWAY


def _hf_files(name: str) -> dict[str, bytes]:
    case = HF_CASES[name]
    out = {f: (HF_VECTORS / name / f).read_bytes() for f in case["sha256"]}
    for f, data in out.items():
        assert hashlib.sha256(data).hexdigest() == case["sha256"][f], f
    return out


def _gov_fields(raw: bytes) -> list[bytes]:
    """The seven fields of an encoded ``ConwayGovState`` (Governance.hs:363-373), as terms."""
    r = CborReader(raw)
    assert r.decode_list_len() == 7
    out = []
    for _ in range(7):
        start = r.offset()
        r.skip_term()
        out.append(raw[start : r.offset()])
    assert r.at_end()
    return out


def _pparams(raw_gov: bytes) -> tuple[Any, Any, Any]:
    """``cgsCurPParams``, ``cgsPrevPParams`` and ``cgsFuturePParams`` of an encoded gov state."""
    f = _gov_fields(raw_gov)
    v = CONWAY.version
    future = decode_future_pparams(VersionedDecoder(f[5], v), ConwayPParams.decode)
    return ConwayPParams.from_cbor(f[3], v), ConwayPParams.from_cbor(f[4], v), future


def _typed_with_versions(nes: Any, raw_gov: bytes | None = None) -> Any:
    """``nes`` with the vector's own gov state decoded typed (``DecCBOR (ConwayGovState
    era)``, Governance.hs:341-356): its ``cur``, ``prev`` and ``future`` parameters carry
    the hard fork. ``raw_gov`` gives the bytes to decode in memory; without it, a
    store's ``StoredPulserGovState`` gives its typed view (M7.4.3).
    """
    held = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    if raw_gov is None and isinstance(held, StoredPulserGovState):
        raw_gov, gov = held.encoded(), held.typed()
    else:
        if raw_gov is None:
            raw_gov = held.raw
        gov = decode_full(CONWAY.version, "ConwayGovState", decode_conway_gov_state, raw_gov)
    assert encode_conway_gov_state(gov) == raw_gov
    return with_ledger(nes, gov=gov)


def _enc(fn: Any, v: Any) -> bytes:
    e = Encoder(CONWAY.version)
    fn(e, v)
    return e.result()


def _compare_hard_fork(es: Any, post: Any) -> None:
    want = post.nes_es
    cs, want_cs = es.es_l_state.ls_cert_state, want.es_l_state.ls_cert_state
    assert _enc(enc_conway_cert_state, cs) == _enc(enc_conway_cert_state, want_cs)
    assert es.es_chain_account_state == want.es_chain_account_state
    assert es.es_snapshots == want.es_snapshots
    us, want_us = es.es_l_state.ls_utxo_state, want.es_l_state.ls_utxo_state
    assert us.utxos_deposited == want_us.utxos_deposited
    gov = us.utxos_gov_state
    want_cur, want_prev, _ = _pparams(want_us.utxos_gov_state.raw)
    assert (gov.cgs_cur_pparams, gov.cgs_prev_pparams) == (want_cur, want_prev)
    # the whole gov state's bytes (the fresh pulser forced as EncCBOR forces it)
    assert encode_conway_gov_state(gov) == want_us.utxos_gov_state.raw


def _hf_names() -> list[str]:
    return sorted(HF_CASES) or ["(none recorded)"]


@pytest.mark.parametrize("name", _hf_names())
def test_hard_fork_boundaries_match_haskell(name: str) -> None:
    """EPOCH, with HARDFORK at its place, on the frozen 11.2.4 hard-fork boundaries: the
    whole cert state (DReps and their delegator sets, accounts, ``psVRFKeyHashes``)
    equals Haskell's byte for byte, and so do the pots, the snapshots and the rotated
    protocol versions. Each case is named in vibe.tools.oracle.epoch_boundary_mutations.
    """
    if name not in HF_CASES:
        pytest.skip("hard-fork vectors not recorded")
    files = _hf_files(name)
    pre = nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY)
    post = nes_codec.decode_new_epoch_state(files["post.nes.cbor"], CONWAY)
    nes = _typed_with_versions(pre)
    (es, failures), events = apply_sts_opts(
        EPOCH, OPTS, TRC((), nes.nes_es, post.nes_el), globals_()
    )
    assert failures == ()
    new_pv = es.es_l_state.ls_utxo_state.utxos_gov_state.cgs_cur_pparams.cpp_protocol_version
    assert events[-1] == HardForkEvent(ConwayHardForkEvent(new_pv))
    _compare_hard_fork(es, post)


@pytest.mark.parametrize("name", _hf_names())
def test_hard_fork_boundaries_give_haskells_whole_state(name: str) -> None:
    """NEWEPOCH (NewEpoch.hs:133-188) across each frozen hard-fork boundary gives
    Haskell's post ``NewEpochState`` byte for byte. The pre-state's future is already
    the definite version change, ``nesRu`` is ``SNothing`` and the tick is the epoch's
    first slot, so TICK's other steps change nothing (Tick.hs:175-181).
    """
    if name not in HF_CASES:
        pytest.skip("hard-fork vectors not recorded")
    files = _hf_files(name)
    pre = _typed_with_versions(nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY))
    gov = pre.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    assert isinstance(gov.cgs_future_pparams, DefinitePParamsUpdate)
    assert pre.nes_ru is None
    out = new_epoch_transition(globals_(), pre, pre.nes_el + 1)
    assert nes_codec.encode_new_epoch_state(out, CONWAY) == files["post.nes.cbor"]


@pytest.mark.parametrize("name", ["chain-e1-hf10", "chain-e1-hf11"])
def test_hard_fork_boundaries_on_the_store_match_haskell(name: str, tmp_path: Path) -> None:
    """The same boundaries with the accounts and DReps in a ``StateStore``; the store
    keeps the gov state as a ``StoredPulserGovState``, run through its typed view.
    """
    if name not in HF_CASES:
        pytest.skip("hard-fork vectors not recorded")
    files = _hf_files(name)
    post = nes_codec.decode_new_epoch_state(files["post.nes.cbor"], CONWAY)
    with StateStore.open(tmp_path) as store:
        pre = nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY, store)
        nes = _typed_with_versions(pre)
        es = epoch_transition(globals_(), nes.nes_es, post.nes_el)
        _compare_hard_fork(es, post)


def test_the_hard_fork_vectors_are_not_vacuous() -> None:
    """Each case changes what HARDFORK changes: the pre-state differs from Haskell's
    post-state in the DRep delegations (major 10) or the VRF key hash counts (major 11).
    """
    if not HF_CASES:
        pytest.skip("hard-fork vectors not recorded")
    assert HF_META["oracle"]["target"] == "cardano-node 11.2.4"
    for name in HF_CASES:
        files = _hf_files(name)
        pre = nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY)
        post = nes_codec.decode_new_epoch_state(files["post.nes.cbor"], CONWAY)
        cur, _prev, future = _pparams(pre.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.raw)
        new = future.pparams.cpp_protocol_version
        assert new != cur.cpp_protocol_version
        p, q = _cs(pre), _cs(post)
        if new.major == 10:
            assert dict(p.vstate.vs_dreps) != dict(q.vstate.vs_dreps)
        else:
            assert _counts(p.pstate) != _counts(q.pstate)
    hf11 = _cs(
        nes_codec.decode_new_epoch_state(_hf_files("chain-e1-hf11-minor")["post.nes.cbor"], CONWAY)
    )
    assert set(_counts(hf11.pstate).values()) == {2}  # bug-compatible double count
