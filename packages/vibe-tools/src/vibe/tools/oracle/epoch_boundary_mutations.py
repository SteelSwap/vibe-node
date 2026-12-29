"""Edited pre-boundary states that make POOLREAP and ``calculatePoolDistr`` do real work.

Module m7.4.13. The devnet chains carry no transactions: no pool retires, no pool
re-registers, every pool has one delegator and a zero deposit, so at their epoch
boundaries POOLREAP changes nothing and every pool passes ``calculatePoolDistr``'s
filter. Each mutation here edits ``chain-e1``'s pre-boundary ``NewEpochState`` (the
ledger snapshot db-analyser wrote at slot 873, epoch 1) inside its ``state`` file;
the ledger oracle loads the edited snapshot and ticks it across the boundary, so the
result is the 11.2.4 ledger's own answer for the edited state, not vibe's.

The edits are values the ledger rules can reach (retirement certificates, pool
re-registrations, reward accounts, deposits, delegations, ``psVRFKeyHashes`` counts),
written directly; Haskell's decoder checks none of the cross-field invariants
(``DecShareCBOR PState``, CertState.hs:266-271), and the release build runs no
assertions, exactly as for a state the rules produced.

* ``reap``: all three pools retire at the boundary. Pool 1 pays a registered
  account; pool 2 has re-registered parameters (new VRF key hash, cost, pledge,
  reward account = pool 1's) that POOLREAP promotes before reaping it, so its refund
  goes to the promoted account and both refunds add up there (``fromListWith``);
  pool 3's account is unregistered, so its deposit goes to the treasury. The old VRF
  key hash of pool 2 is dangling; pool 3's VRF count drops from 2 to 1.
* ``promote``: re-registrations without retirement: pool 1 (same VRF, new cost,
  margin and owners, so its self-delegated owners change at the next mark), pool 2
  (new VRF), and parameters of an unregistered pool (dropped). Pool 3 retires later.
* ``zero``: a registered pool with no delegators and one whose only delegator has no
  stake, both in the ledger and in the pre-boundary mark: the new mark keeps both
  (``mkStakePoolSnapShot``), the ``nesPd`` from the old mark keeps only the second,
  with share 0 (``spssNumDelegators > 0``). One delegator also gets a reward balance,
  so the shares are not all equal.
* ``wrap``: two retiring pools with deposits of 2^63 each, one refunded, one
  unclaimed: ``unclaimed <> refunded`` is a ``Word64`` sum and wraps to 0
  (PoolReap.hs:219, Coin.hs:148-151), so the deposit pot does not move (it is left
  as it was, below the deposits: the pot is decoded as a ``Word64`` and cannot hold
  their sum).

The hard-fork mutations (module m7.4.23b, :data:`HARDFORK_MUTATIONS`) also edit the
gov state, which vibe does not decode yet: its seven fields are split as CBOR terms
and ``curPParams``/``futurePParams`` re-encoded with vibe's ``ConwayPParams`` and
``FuturePParams`` codecs (Governance.hs:358-373, State/Governance.hs:150-155), the
other five kept as bytes. Each sets ``futurePParams = DefinitePParamsUpdate`` with a
new protocol version, so EPOCH runs HARDFORK (Conway Rules/HardFork.hs:66-118):

* ``hf10``: PV 9.0 -> 10.0 (``updateDRepDelegations``) over inconsistent DRep
  delegations: account 0 delegates to an unregistered DRep (dropped), account 1 to
  ``AlwaysNoConfidence`` while DRep 1's set lists it and account 2, and DRep 2's set
  is empty although account 2 delegates to it (rebuilt).
* ``hf10-minor``: PV 10.0 -> 10.1 with account 0's dangling delegation: a minor bump
  runs ``updateDRepDelegations`` again.
* ``hf11``: PV 10.0 -> 11.0 (``oldPopulateVRFKeyHashes``) on top of existing counts:
  pool 1 retires at this boundary (POOLREAP drops its count before HARDFORK), pool 2
  re-registers with its own VRF key hash, pool 3 with a new one (its old one is
  dangling), and a stray count of 5 stays.
* ``hf11-minor``: PV 11.0 -> 11.1 with every pool counted once: the counts double
  (bug-compatible, nothing is reset).

The tick mutations (module m7.4.24, :data:`TICK_MUTATIONS`) give TICK's own steps
something to do (Shelley Rules/Tick.hs:111-156); ``vibe.tools.oracle.tick_vectors``
ticks them to slots inside the epoch and across the boundary:

* ``potential``: ``futurePParams = PotentialPParamsUpdate (Just pp)`` with ``pp`` the
  current parameters with ``maxBHSize`` one larger: past the point of no return TICK
  solidifies it into a ``DefinitePParamsUpdate`` (and at the boundary EPOCH adopts it).
* ``potential-none``: ``PotentialPParamsUpdate Nothing``, which solidifies into
  ``NoPParamsUpdate``.
* ``gendelegs``: four future genesis delegations, two for the same genesis key at slots
  880 and 890, one at 950 and one at 1200: ``adoptGenesisDelegs`` adopts those at or
  before the tick's slot, the latest per key.

Two more (module M7.4.15b) make the previous epoch's parameters differ from the current
ones in what RUPD's ``startStep`` reads from ``pr = es ^. prevPParamsEpochStateL``
(Shelley LedgerState/PulsingReward.hs:120): ``rho`` (``deltaR1``, :121-124), ``tau``
(``deltaT1``, :140), through ``mkPoolRewardInfo pr`` (:144-151, Rewards.hs:382-384)
``a0`` and ``nOpt``, and the protocol version (``rewProtocolVersion``, :189, and the
``FreeVars``', :203); ``d`` is constant from Babbage on. They edit ``devnet-conway``'s
state (slot 1349, before its reward window, with 26 blocks made the epoch before, so
``eta > 0``):

* ``prev-pparams``: ``prevPParams`` with :data:`_REWARD_PP` (``rho`` 1/5, ``tau`` 1/4,
  ``a0`` 3/10, ``nOpt`` 2, protocol version 9.0, as after a hard fork), ``curPParams``
  as it was;
* ``cur-pparams``: the reverse, ``curPParams`` with them and ``prevPParams`` as it was.

Two more (module M7.4.23, :data:`NEWEPOCH_MUTATIONS`) give NEWEPOCH's boundary branch
work the nine devnet boundaries do not (``vibe.tools.oracle.newepoch_vectors``):

* ``donation``: ``utxosDonation`` of 1,234,567,890 lovelace, which EPOCH adds to the
  treasury and clears (Conway Rules/Epoch.hs:351-360);
* ``reap-one``: only pool 1 retires at the boundary, with a 500 ada deposit refunded to
  its registered reward account (POOLREAP, Shelley Rules/PoolReap.hs:168-229); the other
  two pools stay.
"""

from __future__ import annotations

import dataclasses as dc
import json
import zlib
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

__all__ = [
    "HARDFORK_MUTATIONS",
    "MUTATIONS",
    "NEWEPOCH_MUTATIONS",
    "TICK_MUTATIONS",
    "write_mutated_snapshot",
]

_NEW_VRF = b"\x77" * 32
_HF_VRF = b"\x88" * 32
_UNREGISTERED_DREP = b"\x99" * 28


def _parts(nes: Any) -> tuple[Any, Any, Any, Any]:
    es = nes.nes_es
    ls = es.es_l_state
    cs = ls.ls_cert_state
    return es, ls, cs, cs.pstate


def _with(nes: Any, *, ls: Any, cs: Any, ps: Any, es_changes: dict[str, Any] | None = None) -> Any:
    from vibe.cardano.ledger.eras.shelley.rules.pool_reap import with_cert_state

    es = nes.nes_es
    ls2 = dc.replace(ls, ls_cert_state=with_cert_state(cs, pstate=ps))
    return dc.replace(nes, nes_es=dc.replace(es, es_l_state=ls2, **(es_changes or {})))


def _pools(ps: Any) -> tuple[dict[Any, Any], list[Any], dict[Any, Any], dict[Any, Any]]:
    """The pools, their ids in order, each pool's (only) delegator and VRF key hash."""
    pools = dict(ps.ps_stake_pools)
    ids = sorted(pools, key=bytes)
    if len(ids) != 3 or any(len(pools[p].sps_delegators) != 1 for p in ids):
        raise ValueError("expected chain-e1's three pools with one delegator each")
    deleg = {p: next(iter(pools[p].sps_delegators)) for p in ids}
    vrf = {p: pools[p].sps_vrf for p in ids}
    return pools, ids, deleg, vrf


def _spp(pools: dict[Any, Any], pool: Any, **changes: Any) -> Any:
    from vibe.cardano.ledger.core.state.stake_pool import stake_pool_state_to_stake_pool_params

    return dc.replace(stake_pool_state_to_stake_pool_params(0, pool, pools[pool]), **changes)


def _vrfs(counts: dict[Any, int]) -> dict[Any, Any]:
    from vibe.cardano.ledger.core.base_types import unsafe_non_zero

    return {k: unsafe_non_zero(n) for k, n in sorted(counts.items(), key=lambda kv: bytes(kv[0]))}


def _with_deposits(
    ls: Any, pools: dict[Any, Any], deposits: dict[Any, int], *, raise_pot: bool = True
) -> tuple[Any, Any]:
    """The pools with these deposits, and the deposit pot raised by their sum."""
    from vibe.cardano.ledger.core.coin import Coin, CompactCoin

    pools2 = {
        p: dc.replace(s, sps_deposit=CompactCoin(deposits.get(p, 0))) for p, s in pools.items()
    }
    if not raise_pot:
        return pools2, ls
    us = ls.ls_utxo_state
    us2 = dc.replace(us, utxos_deposited=us.utxos_deposited + Coin(sum(deposits.values())))
    return pools2, dc.replace(ls, ls_utxo_state=us2)


def _reap(nes: Any) -> Any:
    from vibe.cardano.core_types import VRFVerKeyHash
    from vibe.cardano.ledger.core.address import AccountAddress, AccountId
    from vibe.cardano.ledger.core.coin import Coin

    es, ls, cs, ps = _parts(nes)
    pools, (p1, p2, p3), deleg, vrf = _pools(ps)
    new_vrf = VRFVerKeyHash(_NEW_VRF)
    pools[p1] = dc.replace(pools[p1], sps_account_id=AccountId(deleg[p1]))
    future = {
        p2: _spp(
            pools,
            p2,
            spp_vrf=new_vrf,
            spp_account_address=AccountAddress(0, AccountId(deleg[p1])),
            spp_cost=Coin(345_000_000),
            spp_pledge=Coin(7),
        )
    }
    pools, ls = _with_deposits(ls, pools, {p1: 500_000_000, p2: 300_000_000, p3: 200_000_000})
    ps2 = dc.replace(
        ps,
        ps_stake_pools=pools,
        ps_future_stake_pool_params=future,
        ps_retiring={p1: 2, p2: 2, p3: 2},
        ps_vrf_key_hashes=_vrfs({vrf[p1]: 1, vrf[p2]: 1, new_vrf: 1, vrf[p3]: 2}),
    )
    return _with(nes, ls=ls, cs=cs, ps=ps2)


def _promote(nes: Any) -> Any:
    from vibe.cardano.core_types import KeyHash, VRFVerKeyHash
    from vibe.cardano.ledger.core.base_types import UnitInterval
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.credential import cred_key_hash

    es, ls, cs, ps = _parts(nes)
    pools, (p1, p2, p3), deleg, vrf = _pools(ps)
    new_vrf = VRFVerKeyHash(_NEW_VRF)
    p9, v9 = KeyHash(b"\x99" * 28), VRFVerKeyHash(b"\x99" * 32)
    margin = UnitInterval.bound_rational(Fraction(3, 7))
    future = {
        p1: _spp(
            pools,
            p1,
            spp_cost=Coin(400_000_000),
            spp_margin=margin,
            spp_owners=frozenset({cred_key_hash(deleg[p1])}),
        ),
        p2: _spp(pools, p2, spp_vrf=new_vrf),
        p9: _spp(pools, p3, spp_id=p9, spp_vrf=v9),
    }
    pools, ls = _with_deposits(ls, pools, {p1: 500_000_000, p2: 300_000_000, p3: 200_000_000})
    ps2 = dc.replace(
        ps,
        ps_stake_pools=pools,
        ps_future_stake_pool_params=future,
        ps_retiring={p3: 3},
        ps_vrf_key_hashes=_vrfs({vrf[p1]: 2, vrf[p2]: 1, new_vrf: 1, vrf[p3]: 1, v9: 1}),
    )
    return _with(nes, ls=ls, cs=cs, ps=ps2)


def _zero(nes: Any) -> Any:
    from vibe.cardano.core_types import KeyHash, VRFVerKeyHash
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.credential import key_hash_obj
    from vibe.cardano.ledger.core.state.snapshots import mk_stake_pool_snap_shot
    from vibe.cardano.ledger.core.state.stake_pool import mk_stake_pool_state
    from vibe.cardano.ledger.eras.conway.state.account import ConwayAccountState

    es, ls, cs, ps = _parts(nes)
    pools, (p1, p2, p3), deleg, vrf = _pools(ps)
    p4, p5 = KeyHash(b"\x44" * 28), KeyHash(b"\x55" * 28)
    v4, v5 = VRFVerKeyHash(b"\x44" * 32), VRFVerKeyHash(b"\x55" * 32)
    d5 = key_hash_obj(KeyHash(b"\x5d" * 28))
    acc = cs.dstate.ds_accounts
    acc2 = acc.with_delta(
        {
            d5: ConwayAccountState(CompactCoin(0), CompactCoin(0), p5, None),
            deleg[p2]: dc.replace(acc.accounts_map[deleg[p2]], balance=CompactCoin(123_456_789)),
        }
    )
    sp4 = mk_stake_pool_state(
        0, CompactCoin(0), frozenset(), _spp(pools, p3, spp_id=p4, spp_vrf=v4)
    )
    sp5 = mk_stake_pool_state(
        0, CompactCoin(0), frozenset({d5}), _spp(pools, p3, spp_id=p5, spp_vrf=v5)
    )
    pools2 = {**pools, p4: sp4, p5: sp5}
    counts = {k: v.un_non_zero for k, v in ps.ps_vrf_key_hashes.items()} | {v4: 1, v5: 1}
    ps2 = dc.replace(
        ps,
        ps_stake_pools={k: pools2[k] for k in sorted(pools2, key=bytes)},
        ps_vrf_key_hashes=_vrfs(counts),
    )
    from vibe.cardano.ledger.eras.shelley.rules.pool_reap import with_cert_state

    cs2 = with_cert_state(cs, dstate=dc.replace(cs.dstate, ds_accounts=acc2))
    # the pre-boundary mark gets both pools too, so that the nesPd NEWEPOCH installs
    # (calculatePoolDistr of that mark) shows the filter
    ss = es.es_snapshots
    mark = ss.ss_stake_mark.ms_snap_shot
    extra = {
        p: mk_stake_pool_snap_shot(mark.ss_active_stake, mark.ss_total_active_stake, s)
        for p, s in ((p4, sp4), (p5, sp5))
    }
    mp = {**mark.ss_stake_pools_snap_shot, **extra}
    mark2 = dc.replace(mark, ss_stake_pools_snap_shot={k: mp[k] for k in sorted(mp, key=bytes)})
    ss2 = dc.replace(ss, ss_stake_mark=dc.replace(ss.ss_stake_mark, ms_snap_shot=mark2))
    return _with(nes, ls=ls, cs=cs2, ps=ps2, es_changes={"es_snapshots": ss2})


def _wrap(nes: Any) -> Any:
    from vibe.cardano.ledger.core.address import AccountId

    es, ls, cs, ps = _parts(nes)
    pools, (p1, p2, p3), deleg, vrf = _pools(ps)
    pools[p1] = dc.replace(pools[p1], sps_account_id=AccountId(deleg[p1]))  # registered
    half = 2**63
    # p2's account is unregistered. The pot stays as it is: ``Coin`` decodes as a
    # ``Word64``, so it cannot hold 2^64; it drops by the wrapped sum, 0.
    pools, ls = _with_deposits(ls, pools, {p1: half, p2: half}, raise_pot=False)
    ps2 = dc.replace(
        ps,
        ps_stake_pools=pools,
        ps_retiring={p1: 2, p2: 2},
        ps_vrf_key_hashes=_vrfs({vrf[p1]: 1, vrf[p2]: 1, vrf[p3]: 1}),
    )
    return _with(nes, ls=ls, cs=cs, ps=ps2)


MUTATIONS: dict[str, Callable[[Any], Any]] = {
    "reap": _reap,
    "promote": _promote,
    "zero": _zero,
    "wrap": _wrap,
}


# -- hard-fork mutations (m7.4.23b) ------------------------------------------------------


def _gov_with_versions(nes: Any, cur: tuple[int, int], future: tuple[int, int]) -> Any:
    """``nes`` with its gov state's ``curPParams`` at protocol version ``cur`` and
    ``futurePParams = DefinitePParamsUpdate`` of those parameters at ``future``.
    """
    from vibe.cardano.binary.reader import CborReader
    from vibe.cardano.ledger.core.base_types import ProtVer
    from vibe.cardano.ledger.core.state.governance import (
        DefinitePParamsUpdate,
        encode_future_pparams,
    )
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import UndecodedGovState

    es = nes.nes_es
    ls = es.es_l_state
    us = ls.ls_utxo_state
    gov = us.utxos_gov_state
    if not isinstance(gov, UndecodedGovState):
        raise TypeError(f"expected an undecoded gov state, not {type(gov).__name__}")
    raw = gov.raw
    r = CborReader(raw)
    if r.decode_list_len() != 7:
        raise ValueError("ConwayGovState is a record of 7 fields")
    items = []
    for _ in range(7):
        start = r.offset()
        r.skip_term()
        items.append(raw[start : r.offset()])
    if not r.at_end():
        raise ValueError("trailing bytes after ConwayGovState")
    pp = ConwayPParams.from_cbor(items[3], cur[0])
    cur_pp = dc.replace(pp, cpp_protocol_version=ProtVer(*cur))
    fut_pp = dc.replace(pp, cpp_protocol_version=ProtVer(*future))
    items[3] = cur_pp.to_cbor()
    items[5] = encode_future_pparams(DefinitePParamsUpdate(fut_pp), lambda p: p.to_cbor())
    gov2 = UndecodedGovState(gov.owner, b"\x87" + b"".join(items))
    us2 = dc.replace(us, utxos_gov_state=gov2)
    return dc.replace(nes, nes_es=dc.replace(es, es_l_state=dc.replace(ls, ls_utxo_state=us2)))


def _dreps(cs: Any) -> tuple[list[Any], dict[Any, Any], list[Any]]:
    """chain-e1's three accounts in key order, their DReps, and the DReps' credentials."""
    from vibe.cardano.ledger.core.credential import key_hash_obj
    from vibe.cardano.ledger.core.state_codec import cred_ord
    from vibe.cardano.ledger.eras.conway.tx_cert import DRepKeyHash

    acc = cs.dstate.ds_accounts.accounts_map
    creds = sorted(acc, key=cred_ord)
    dreps = dict(cs.vstate.vs_dreps)
    of = []
    for c in creds:
        d = acc[c].drep_delegation
        if not isinstance(d, DRepKeyHash) or dreps[key_hash_obj(d.key_hash)].drep_delegs != {c}:
            raise ValueError("expected chain-e1's accounts each delegating to its own DRep")
        of.append(key_hash_obj(d.key_hash))
    if len(creds) != 3 or len(dreps) != 3:
        raise ValueError("expected chain-e1's three accounts and three DReps")
    return creds, dreps, of


def _with_vstate_dstate(nes: Any, dreps: dict[Any, Any], accounts_delta: dict[Any, Any]) -> Any:
    es, ls, cs, ps = _parts(nes)
    vs2 = dc.replace(cs.vstate, vs_dreps=dreps)
    ds2 = dc.replace(cs.dstate, ds_accounts=cs.dstate.ds_accounts.with_delta(accounts_delta))
    cs2 = dc.replace(cs, conway_cert_v_state=vs2, conway_cert_d_state=ds2)
    return dc.replace(nes, nes_es=dc.replace(es, es_l_state=dc.replace(ls, ls_cert_state=cs2)))


def _dangling(nes: Any, *, inconsistent: bool) -> Any:
    from vibe.cardano.core_types import KeyHash
    from vibe.cardano.ledger.eras.conway.tx_cert import DRepAlwaysNoConfidence, DRepKeyHash

    _es, _ls, cs, _ps = _parts(nes)
    creds, dreps, of = _dreps(cs)
    acc = cs.dstate.ds_accounts.accounts_map
    delta = {
        creds[0]: dc.replace(
            acc[creds[0]], drep_delegation=DRepKeyHash(KeyHash(_UNREGISTERED_DREP))
        )
    }
    if inconsistent:
        delta[creds[1]] = dc.replace(acc[creds[1]], drep_delegation=DRepAlwaysNoConfidence())
        dreps[of[1]] = dc.replace(dreps[of[1]], drep_delegs=frozenset({creds[1], creds[2]}))
        dreps[of[2]] = dc.replace(dreps[of[2]], drep_delegs=frozenset())
    return _with_vstate_dstate(nes, dreps, delta)


def _hf10(nes: Any) -> Any:
    return _gov_with_versions(_dangling(nes, inconsistent=True), (9, 0), (10, 0))


def _hf10_minor(nes: Any) -> Any:
    return _gov_with_versions(_dangling(nes, inconsistent=False), (10, 0), (10, 1))


def _hf11(nes: Any) -> Any:
    from vibe.cardano.core_types import VRFVerKeyHash

    _es, ls, cs, ps = _parts(nes)
    pools, (p1, p2, p3), _deleg, vrf = _pools(ps)
    new_vrf = VRFVerKeyHash(_HF_VRF)
    future = {p2: _spp(pools, p2), p3: _spp(pools, p3, spp_vrf=new_vrf)}
    ps2 = dc.replace(
        ps,
        ps_future_stake_pool_params=future,
        ps_retiring={p1: nes.nes_el + 1},
        ps_vrf_key_hashes=_vrfs({vrf[p1]: 1, vrf[p3]: 1, VRFVerKeyHash(_NEW_VRF): 5}),
    )
    return _gov_with_versions(_with(nes, ls=ls, cs=cs, ps=ps2), (10, 0), (11, 0))


def _hf11_minor(nes: Any) -> Any:
    _es, ls, cs, ps = _parts(nes)
    _pools_, ids, _deleg, vrf = _pools(ps)
    ps2 = dc.replace(ps, ps_vrf_key_hashes=_vrfs({vrf[p]: 1 for p in ids}))
    return _gov_with_versions(_with(nes, ls=ls, cs=cs, ps=ps2), (11, 0), (11, 1))


HARDFORK_MUTATIONS: dict[str, Callable[[Any], Any]] = {
    "hf10": _hf10,
    "hf10-minor": _hf10_minor,
    "hf11": _hf11,
    "hf11-minor": _hf11_minor,
}


# -- tick mutations (m7.4.24) -------------------------------------------------------------


def _gov_future(nes: Any, future: Callable[[Any], Any]) -> Any:
    """``nes`` with its gov state's ``futurePParams`` set to ``future(curPParams)``."""
    from vibe.cardano.binary.reader import CborReader
    from vibe.cardano.ledger.core.state.governance import encode_future_pparams
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import CONWAY, UndecodedGovState

    es = nes.nes_es
    ls = es.es_l_state
    us = ls.ls_utxo_state
    gov = us.utxos_gov_state
    if not isinstance(gov, UndecodedGovState):
        raise TypeError(f"expected an undecoded gov state, not {type(gov).__name__}")
    raw = gov.raw
    r = CborReader(raw)
    if r.decode_list_len() != 7:
        raise ValueError("ConwayGovState is a record of 7 fields")
    items = []
    for _ in range(7):
        start = r.offset()
        r.skip_term()
        items.append(raw[start : r.offset()])
    if not r.at_end():
        raise ValueError("trailing bytes after ConwayGovState")
    pp = ConwayPParams.from_cbor(items[3], CONWAY.version)
    items[5] = encode_future_pparams(future(pp), lambda p: p.to_cbor())
    gov2 = UndecodedGovState(gov.owner, b"\x87" + b"".join(items))
    us2 = dc.replace(us, utxos_gov_state=gov2)
    return dc.replace(nes, nes_es=dc.replace(es, es_l_state=dc.replace(ls, ls_utxo_state=us2)))


def _potential(nes: Any) -> Any:
    from vibe.cardano.ledger.core.state.governance import PotentialPParamsUpdate

    return _gov_future(
        nes,
        lambda pp: PotentialPParamsUpdate(
            dc.replace(pp, cpp_max_b_h_size=pp.cpp_max_b_h_size + 1)
        ),
    )


def _potential_none(nes: Any) -> Any:
    from vibe.cardano.ledger.core.state.governance import PotentialPParamsUpdate

    return _gov_future(nes, lambda _pp: PotentialPParamsUpdate(None))


def _gendelegs(nes: Any) -> Any:
    from vibe.cardano.core_types import KeyHash, VRFVerKeyHash
    from vibe.cardano.ledger.core.keys import GenDelegPair
    from vibe.cardano.ledger.core.state.cert_state import FutureGenDeleg

    es, ls, cs, _ps = _parts(nes)
    ds = cs.dstate
    g = sorted(ds.ds_gen_delegs.gen_delegs, key=bytes)
    if len(g) != 3 or ds.ds_future_gen_delegs:
        raise ValueError("expected chain-e1's three genesis keys and no future delegations")

    def pair(n: int) -> Any:
        return GenDelegPair(KeyHash(bytes([0xA0 + n]) * 28), VRFVerKeyHash(bytes([0xB0 + n]) * 32))

    future = {
        FutureGenDeleg(880, g[0]): pair(1),
        FutureGenDeleg(890, g[0]): pair(2),
        FutureGenDeleg(950, g[1]): pair(3),
        FutureGenDeleg(1200, g[2]): pair(4),
    }
    ds2 = dc.replace(ds, ds_future_gen_delegs=future)
    cs2 = dc.replace(cs, conway_cert_d_state=ds2)
    return dc.replace(nes, nes_es=dc.replace(es, es_l_state=dc.replace(ls, ls_cert_state=cs2)))


# -- reward-parameter mutations (M7.4.15b) -----------------------------------------------

#: The reward parameters the edited ``prevPParams``/``curPParams`` carry: ``rho``, ``tau``,
#: ``a0``, ``nOpt`` and the protocol version, each unlike devnet-conway's (1/10, 1/10, 0,
#: 100, 10.0).
_REWARD_PP = {
    "rho": Fraction(1, 5),
    "tau": Fraction(1, 4),
    "a0": Fraction(3, 10),
    "n_opt": 2,
    "protocol_version": (9, 0),
}


def _reward_pp(pp: Any) -> Any:
    from vibe.cardano.ledger.core.base_types import NonNegativeInterval, ProtVer, UnitInterval

    return dc.replace(
        pp,
        cpp_rho=UnitInterval.bound_rational(_REWARD_PP["rho"]),
        cpp_tau=UnitInterval.bound_rational(_REWARD_PP["tau"]),
        cpp_a0=NonNegativeInterval.bound_rational(_REWARD_PP["a0"]),
        cpp_n_opt=_REWARD_PP["n_opt"],
        cpp_protocol_version=ProtVer(*_REWARD_PP["protocol_version"]),
    )


def _gov_reward_pp(nes: Any, field: int) -> Any:
    """``nes`` with gov-state field ``field`` (3: ``curPParams``, 4: ``prevPParams``,
    Governance.hs:358-373) re-encoded with :data:`_REWARD_PP`; the others kept as bytes.
    """
    from vibe.cardano.binary.reader import CborReader
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import CONWAY, UndecodedGovState

    es = nes.nes_es
    ls = es.es_l_state
    us = ls.ls_utxo_state
    gov = us.utxos_gov_state
    if not isinstance(gov, UndecodedGovState):
        raise TypeError(f"expected an undecoded gov state, not {type(gov).__name__}")
    raw = gov.raw
    r = CborReader(raw)
    if r.decode_list_len() != 7:
        raise ValueError("ConwayGovState is a record of 7 fields")
    items = []
    for _ in range(7):
        start = r.offset()
        r.skip_term()
        items.append(raw[start : r.offset()])
    if not r.at_end():
        raise ValueError("trailing bytes after ConwayGovState")
    if items[3] != items[4]:
        raise ValueError("expected equal curPParams and prevPParams")
    pp = ConwayPParams.from_cbor(items[field], CONWAY.version)
    if pp.to_cbor() != items[field]:
        raise ValueError("the parameters do not round-trip")
    items[field] = _reward_pp(pp).to_cbor()
    gov2 = UndecodedGovState(gov.owner, b"\x87" + b"".join(items))
    us2 = dc.replace(us, utxos_gov_state=gov2)
    return dc.replace(nes, nes_es=dc.replace(es, es_l_state=dc.replace(ls, ls_utxo_state=us2)))


def _prev_pparams(nes: Any) -> Any:
    return _gov_reward_pp(nes, 4)


def _cur_pparams(nes: Any) -> Any:
    return _gov_reward_pp(nes, 3)


TICK_MUTATIONS: dict[str, Callable[[Any], Any]] = {
    "potential": _potential,
    "potential-none": _potential_none,
    "gendelegs": _gendelegs,
    "prev-pparams": _prev_pparams,
    "cur-pparams": _cur_pparams,
}


def _donation(nes: Any) -> Any:
    from vibe.cardano.ledger.core.coin import Coin

    es, ls, _cs, _ps = _parts(nes)
    us2 = dc.replace(ls.ls_utxo_state, utxos_donation=Coin(1_234_567_890))
    return dc.replace(nes, nes_es=dc.replace(es, es_l_state=dc.replace(ls, ls_utxo_state=us2)))


def _reap_one(nes: Any) -> Any:
    from vibe.cardano.ledger.core.address import AccountId

    _es, ls, cs, ps = _parts(nes)
    pools, (p1, _p2, _p3), deleg, _vrf = _pools(ps)
    pools[p1] = dc.replace(pools[p1], sps_account_id=AccountId(deleg[p1]))  # registered
    pools, ls = _with_deposits(ls, pools, {p1: 500_000_000})
    ps2 = dc.replace(ps, ps_stake_pools=pools, ps_retiring={p1: nes.nes_el + 1})
    return _with(nes, ls=ls, cs=cs, ps=ps2)


NEWEPOCH_MUTATIONS: dict[str, Callable[[Any], Any]] = {
    "donation": _donation,
    "reap-one": _reap_one,
}


def write_mutated_snapshot(src: Path, dst: Path, mutation: str) -> Path:
    """``src``'s snapshot with its current ``NewEpochState`` edited by ``mutation``.

    The ``state`` file is decoded and re-encoded with vibe's disk codecs (byte-exact
    on the unedited file, checked here); ``tables`` is copied; ``meta``'s checksum is
    recomputed (``crcOfConcat``, Storage/LedgerDB/Snapshots.hs:212-249).
    """
    from vibe.cardano.consensus.shelley.snapshot_codec import (
        decode_snapshot_state,
        encode_snapshot_state,
    )

    data = (src / "state").read_bytes()
    st = decode_snapshot_state(data)
    if encode_snapshot_state(st) != data:
        raise ValueError(f"{src}: the state file does not round-trip")
    cur = st.ledger_state.current
    sls = cur.current_state
    edit = {**MUTATIONS, **HARDFORK_MUTATIONS, **TICK_MUTATIONS, **NEWEPOCH_MUTATIONS}[mutation]
    sls2 = dc.replace(sls, shelley_ledger_state=edit(sls.shelley_ledger_state))
    ledger = dc.replace(st.ledger_state, current=dc.replace(cur, current_state=sls2))
    new = encode_snapshot_state(dc.replace(st, ledger_state=ledger))
    out = dst / src.name
    out.mkdir(parents=True)
    tables = (src / "tables").read_bytes()
    (out / "state").write_bytes(new)
    (out / "tables").write_bytes(tables)
    meta = json.loads((src / "meta").read_text())
    meta["checksum"] = zlib.crc32(f"{zlib.crc32(new)}{zlib.crc32(tables)}".encode())
    (out / "meta").write_text(json.dumps(meta))
    return out
