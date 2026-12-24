"""A Conway ledger state to drive SNAP, POOLREAP and the ``nesPd`` step in tests.

``boundary`` runs the parts of an epoch boundary that M7.4.13 ports, in Haskell's
order (Conway ``newEpochTransition``, NewEpoch.hs:154-188, and ``epochTransition``,
Epoch.hs:289-294): SNAP over the ledger state, POOLREAP, then the result record with
``nesPd = ssStakeMarkPoolDistr (esSnapshots es0)``. The reward update, governance
and the DRep pulser (M7.4.15, M7.4.17, M7.4.16; NEWEPOCH as a whole is M7.4.23) are
not run, so a test sets the balances a reward update would have produced itself.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import UnitInterval, unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import Credential, KeyHashObj
from vibe.cardano.ledger.core.keys import KeyHash, VRFVerKeyHash
from vibe.cardano.ledger.core.state.stake_pool import (
    StakePoolParams,
    StakePoolState,
    mk_stake_pool_state,
)
from vibe.cardano.ledger.eras.alonzo.genesis import alonzo_genesis_from_json
from vibe.cardano.ledger.eras.conway import _transition as T
from vibe.cardano.ledger.eras.conway.genesis import conway_genesis_from_json
from vibe.cardano.ledger.eras.conway.rules.new_epoch import new_epoch_boundary_state
from vibe.cardano.ledger.eras.conway.state.account import ConwayAccounts, ConwayAccountState
from vibe.cardano.ledger.eras.conway.state.stake import ConwayInstantStake
from vibe.cardano.ledger.eras.conway.transition import mk_transition_config
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json
from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState
from vibe.cardano.ledger.eras.shelley.rules.pool_reap import (
    POOLREAP,
    ShelleyPoolreapState,
    with_cert_state,
)
from vibe.cardano.ledger.eras.shelley.rules.snap import SNAP, SnapEnv
from vibe.cardano.ledger.small_steps import (
    TRC,
    VALIDATE_ALL,
    ApplySTSOpts,
    AssertionPolicy,
    EventPolicy,
    apply_sts_opts,
)

ROOT = Path(__file__).resolve().parents[6]
ENV = ROOT / "tests/conformance/vectors/ledger/devnet-conway/env"
OPTS = ApplySTSOpts(AssertionPolicy.ASSERTIONS_OFF, VALIDATE_ALL, EventPolicy.EVENT_POLICY_RETURN)


def kh(n: int) -> KeyHash:
    """A distinct 28-byte key hash (test names, not real keys)."""
    return KeyHash(bytes([n]) * 28)


def vrf(n: int) -> VRFVerKeyHash:
    return VRFVerKeyHash(bytes([n]) * 32)


def cred(n: int) -> Credential:
    return KeyHashObj(kh(n))


def params(
    pool: KeyHash,
    vrf_hash: VRFVerKeyHash,
    account: Credential,
    *,
    pledge: int = 0,
    cost: int = 0,
    margin: Fraction = Fraction(0),
    owners: Sequence[KeyHash] = (),
) -> StakePoolParams:
    m = UnitInterval.bound_rational(margin)
    assert m is not None
    return StakePoolParams(
        spp_id=pool,
        spp_vrf=vrf_hash,
        spp_bls_key=None,
        spp_pledge=Coin(pledge),
        spp_cost=Coin(cost),
        spp_margin=m,
        spp_account_address=AccountAddress(0, AccountId(account)),
        spp_owners=frozenset(owners),
        spp_relays=(),
        spp_metadata=None,
    )


def pool_state(
    spp: StakePoolParams, deposit: int, delegators: Sequence[Credential], epoch: int = 0
) -> StakePoolState:
    return mk_stake_pool_state(epoch, CompactCoin(deposit), frozenset(delegators), spp)


def account(balance: int, pool: KeyHash | None, deposit: int = 0) -> ConwayAccountState:
    return ConwayAccountState(CompactCoin(balance), CompactCoin(deposit), pool, None)


def base_nes() -> NewEpochState:
    """``createInitialState`` of the 11.2.4 devnet genesis (no funds, no pools)."""

    def load(name: str) -> Any:
        return a.loads((ENV / name).read_bytes())

    tc = mk_transition_config(
        shelley_genesis_from_json(load("shelley-genesis.json")),
        alonzo_genesis_from_json(load("alonzo-genesis.json")),
        conway_genesis_from_json(load("conway-genesis.json")),
    )
    return T.create_initial_state(tc)


def with_ledger(
    nes: NewEpochState,
    *,
    accounts: Mapping[Credential, ConwayAccountState] | None = None,
    instant: Mapping[Credential, int] | None = None,
    pools: Mapping[KeyHash, StakePoolState] | None = None,
    future: Mapping[KeyHash, StakePoolParams] | None = None,
    retiring: Mapping[KeyHash, int] | None = None,
    vrfs: Mapping[VRFVerKeyHash, int] | None = None,
    fees: int | None = None,
    deposited: int | None = None,
    treasury: int | None = None,
) -> NewEpochState:
    """``nes`` with the named parts of its ledger state replaced."""
    es = nes.nes_es
    ls = es.es_l_state
    us = ls.ls_utxo_state
    cs = ls.ls_cert_state
    ds, ps = cs.dstate, cs.pstate
    if accounts is not None:
        ds = dataclasses.replace(ds, ds_accounts=ConwayAccounts(dict(accounts)))
    ps_changes: dict[str, Any] = {}
    if pools is not None:
        ps_changes["ps_stake_pools"] = dict(pools)
    if future is not None:
        ps_changes["ps_future_stake_pool_params"] = dict(future)
    if retiring is not None:
        ps_changes["ps_retiring"] = dict(retiring)
    if vrfs is not None:
        ps_changes["ps_vrf_key_hashes"] = {k: unsafe_non_zero(v) for k, v in vrfs.items()}
    ps = dataclasses.replace(ps, **ps_changes)
    us_changes: dict[str, Any] = {}
    if instant is not None:
        us_changes["utxos_instant_stake"] = ConwayInstantStake(
            {c: CompactCoin(v) for c, v in instant.items()}
        )
    if fees is not None:
        us_changes["utxos_fees"] = Coin(fees)
    if deposited is not None:
        us_changes["utxos_deposited"] = Coin(deposited)
    us = dataclasses.replace(us, **us_changes)
    cas = es.es_chain_account_state
    if treasury is not None:
        cas = dataclasses.replace(cas, cas_treasury=Coin(treasury))
    ls = dataclasses.replace(
        ls, ls_utxo_state=us, ls_cert_state=with_cert_state(cs, dstate=ds, pstate=ps)
    )
    return dataclasses.replace(
        nes, nes_es=dataclasses.replace(es, es_l_state=ls, es_chain_account_state=cas)
    )


def boundary(nes: NewEpochState, e_no: int | None = None) -> tuple[NewEpochState, list[Any]]:
    """SNAP, POOLREAP and ``nesPd`` at the boundary into ``e_no`` (default: the next epoch)."""
    e = nes.nes_el + 1 if e_no is None else e_no
    es0 = nes.nes_es
    ls0 = es0.es_l_state
    pp = ls0.ls_utxo_state.utxos_gov_state.cgs_cur_pparams
    (snapshots1, f1), ev1 = apply_sts_opts(SNAP, OPTS, TRC(SnapEnv(ls0, pp), es0.es_snapshots, e))
    pr0 = ShelleyPoolreapState(ls0.ls_utxo_state, es0.es_chain_account_state, ls0.ls_cert_state)
    (pr1, f2), ev2 = apply_sts_opts(POOLREAP, OPTS, TRC((), pr0, e))
    assert f1 == () and f2 == ()
    ls1 = dataclasses.replace(ls0, ls_utxo_state=pr1.pr_utxo_st, ls_cert_state=pr1.pr_cert_state)
    es2 = dataclasses.replace(
        es0,
        es_snapshots=snapshots1,
        es_l_state=ls1,
        es_chain_account_state=pr1.pr_chain_account_state,
    )
    return new_epoch_boundary_state(nes, e, es0, es2), [*ev1, *ev2]
