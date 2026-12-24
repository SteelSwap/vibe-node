"""The POOLREAP rule: promote future pool parameters, then retire the pools whose epoch has come.

The EPOCH rule runs POOLREAP right after SNAP (Conway Epoch.hs:292-294), so the mark
snapshot just taken still holds the old parameters and the retiring pools'
delegations; both changes show in the next boundary's mark.

1. **Promotion.** A pool with re-registered (future) parameters gets a new state from
   them (``mkStakePoolState`` with the epoch being entered, keeping its deposit and
   delegators); future parameters of pools that are no longer registered are dropped;
   ``psFutureStakePoolParams`` is emptied. A VRF key hash that a re-registration
   replaced is "dangling" and loses its ``psVRFKeyHashes`` entry.
2. **Retirement.** The pools whose ``psRetiring`` epoch is the epoch being entered:
   each deposit goes back to the pool's reward account when that account is
   registered, else to the treasury; the deposit pot drops by both; their delegators'
   pool delegations are cleared; the pools leave ``psStakePools``, ``psRetiring``, and
   their VRF key hashes lose one reference each.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Shelley.Rules.PoolReap``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/PoolReap.hs):
``ShelleyPoolreapState`` :61-65, ``ShelleyPoolreapEvent`` :79-86, the ``STS`` instance
and its assertions :97-129, ``poolReapTransition`` :131-238. Conway uses it unchanged
(``type instance EraRule "POOLREAP" ConwayEra = Shelley.POOLREAP ConwayEra``,
eras/conway/impl/src/Cardano/Ledger/Conway/Era.hs:245).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import dataclass
from typing import Any

from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import Credential
from vibe.cardano.ledger.core.keys import KeyHash, VRFVerKeyHash
from vibe.cardano.ledger.core.state.account import (
    add_to_balance_accounts,
    is_account_registered,
    remove_stake_pool_delegations,
)
from vibe.cardano.ledger.core.state.cert_state import PState, remove_vrf_key_hash_occurrence
from vibe.cardano.ledger.core.state.chain_account import ChainAccountState
from vibe.cardano.ledger.core.state.stake_pool import StakePoolState, mk_stake_pool_state
from vibe.cardano.ledger.small_steps import STS, PostCondition, Rule

__all__ = [
    "POOLREAP",
    "RetiredPools",
    "ShelleyPoolreapState",
    "pool_reap_transition",
    "with_cert_state",
]

_WORD64 = 2**64


@dataclass(frozen=True, slots=True)
class ShelleyPoolreapState:
    """``data ShelleyPoolreapState era = PoolreapState`` (PoolReap.hs:61-65).

    ``pr_utxo_st`` is a ``UTxOState``; ``pr_cert_state`` the era's ``CertState``
    (``ConwayCertState`` from Conway on).
    """

    pr_utxo_st: Any
    pr_chain_account_state: ChainAccountState
    pr_cert_state: Any


@dataclass(frozen=True, slots=True)
class RetiredPools:
    """``data ShelleyPoolreapEvent era = RetiredPools`` (PoolReap.hs:79-86).

    Per reward account, the deposit of each retiring pool that pays it: refunded
    (``refund_pools``, registered accounts) or sent to the treasury
    (``unclaimed_pools``).
    """

    refund_pools: Mapping[Credential, Mapping[KeyHash, CompactCoin]]
    unclaimed_pools: Mapping[Credential, Mapping[KeyHash, CompactCoin]]
    epoch_no: int


def with_cert_state(cert_state: Any, *, dstate: Any = None, pstate: PState | None = None) -> Any:
    """``certDStateL .~`` / ``certPStateL .~`` on the era's ``CertState`` record."""
    changes: dict[str, Any] = {}
    for prefix in ("conway_cert", "shelley_cert"):
        if hasattr(cert_state, f"{prefix}_d_state"):
            if dstate is not None:
                changes[f"{prefix}_d_state"] = dstate
            if pstate is not None:
                changes[f"{prefix}_p_state"] = pstate
            return dataclasses.replace(cert_state, **changes)
    raise TypeError(f"no EraCertState lenses for {type(cert_state).__name__}")


def _key_sorted[V](m: Mapping[KeyHash, V]) -> dict[KeyHash, V]:
    return {k: m[k] for k in sorted(m, key=bytes)}


def _dangling_vrf_key_hashes(ps0: PState) -> set[VRFVerKeyHash]:
    """VRF key hashes a re-registration replaces (PoolReap.hs:138-149).

    ``Map.merge dropMissing dropMissing (zipWithMaybeMatched ...)`` of the current
    states and the future parameters: the current VRF key hash of each pool in both
    whose future parameters name a different one.
    """
    future = ps0.ps_future_stake_pool_params
    return {
        sps.sps_vrf
        for pid, sps in ps0.ps_stake_pools.items()
        if pid in future and sps.sps_vrf != future[pid].spp_vrf
    }


def _activate_future_stake_pools(ps0: PState, e: int) -> PState:
    """Promote future parameters into ``psStakePools`` (PoolReap.hs:151-166).

    ``Map.merge dropMissing preserveMissing (zipWithMatched ...)`` with the future
    parameters on the left: a pool in both gets ``mkStakePoolState e deposit
    delegators futureParams``; a pool with only a current state keeps it; future
    parameters of an unregistered pool are dropped. ``psFutureStakePoolParams`` is
    emptied.
    """
    future = ps0.ps_future_stake_pool_params
    pools: dict[KeyHash, StakePoolState] = {}
    for pid, cur in ps0.ps_stake_pools.items():
        params = future.get(pid)
        pools[pid] = (
            cur
            if params is None
            else mk_stake_pool_state(e, cur.sps_deposit, cur.sps_delegators, params)
        )
    return dataclasses.replace(
        ps0, ps_stake_pools=_key_sorted(pools), ps_future_stake_pool_params={}
    )


def pool_reap_transition(r: Rule) -> ShelleyPoolreapState:
    """``poolReapTransition`` (PoolReap.hs:131-238).

    Environment ``()``; state :class:`ShelleyPoolreapState`; signal the epoch being
    entered.
    """
    ctx = r.judgment_context()
    st, e = ctx.state, ctx.signal
    us, a, cs0 = st.pr_utxo_st, st.pr_chain_account_state, st.pr_cert_state
    ps0 = cs0.pstate
    dangling = _dangling_vrf_key_hashes(ps0)
    ps = _activate_future_stake_pools(ps0, e)
    cs = with_cert_state(cs0, pstate=ps)

    ds = cs.dstate
    # The set of pools retiring this epoch, and their (promoted) states.
    retired = sorted((k for k, v in ps.ps_retiring.items() if v == e), key=bytes)
    retiring_pools = {k: ps.ps_stake_pools[k] for k in retired if k in ps.ps_stake_pools}
    retired_vrf_key_hashes = [sps.sps_vrf for sps in retiring_pools.values()]

    # Map.fromListWith (<>): two pools paying the same account add up (Word64 <>).
    account_refunds: dict[Credential, int] = {}
    for sps in retiring_pools.values():
        cred = sps.sps_account_id.credential
        account_refunds[cred] = (
            account_refunds.get(cred, 0) + sps.sps_deposit.un_compact_coin
        ) % _WORD64
    accounts = ds.ds_accounts
    # (k ∈ dom (rewards ds)): refunded to registered accounts, else unclaimed.
    refunds = {
        c: CompactCoin(v) for c, v in account_refunds.items() if is_account_registered(c, accounts)
    }
    unclaimed_deposits = {
        c: CompactCoin(v)
        for c, v in account_refunds.items()
        if not is_account_registered(c, accounts)
    }
    refunded = sum(v.un_compact_coin for v in refunds.values()) % _WORD64
    unclaimed = sum(v.un_compact_coin for v in unclaimed_deposits.values()) % _WORD64

    r.tell_event(_retired_pools_event(retiring_pools, accounts, e))

    # delegsToClear cs retired: foldMap spsDelegators over the retiring pools
    # (PoolReap.hs:236-238), read from the promoted state, before the pools go.
    delegs_to_clear: set[Credential] = set()
    for sps in retiring_pools.values():
        delegs_to_clear.update(sps.sps_delegators)
    # removeStakePoolDelegations (delegsToClear cs retired) . addToBalanceAccounts refunds
    accounts2 = remove_stake_pool_delegations(
        delegs_to_clear, add_to_balance_accounts(refunds, accounts)
    )
    retired_set: Set[KeyHash] = frozenset(retired)
    vrfs = {k: v for k, v in ps.ps_vrf_key_hashes.items() if k not in dangling}
    for vrf in retired_vrf_key_hashes:  # foldl' (flip removeVRFKeyHashOccurrence)
        vrfs = remove_vrf_key_hash_occurrence(vrf, vrfs)
    ps2 = dataclasses.replace(
        ps,
        ps_stake_pools={k: v for k, v in ps.ps_stake_pools.items() if k not in retired_set},
        ps_retiring={k: v for k, v in ps.ps_retiring.items() if k not in retired_set},
        ps_vrf_key_hashes={k: vrfs[k] for k in sorted(vrfs, key=bytes)},
    )
    cs2 = with_cert_state(cs, dstate=dataclasses.replace(ds, ds_accounts=accounts2), pstate=ps2)
    # ``fromCompact (unclaimed <> refunded)``: ``<>`` on ``CompactForm Coin`` is
    # ``Sum Word64`` (Coin.hs:148-151), so the sum wraps before the subtraction.
    pot_drop = Coin((unclaimed + refunded) % _WORD64)
    return ShelleyPoolreapState(
        dataclasses.replace(us, utxos_deposited=us.utxos_deposited - pot_drop),
        dataclasses.replace(a, cas_treasury=a.cas_treasury + Coin(unclaimed)),
        cs2,
    )


def _retired_pools_event(
    retiring_pools: Mapping[KeyHash, StakePoolState], accounts: Any, e: int
) -> RetiredPools:
    """The ``RetiredPools`` event (PoolReap.hs:200-216): deposits by reward account."""
    by_account: dict[Credential, dict[KeyHash, CompactCoin]] = {}
    for pid, sps in retiring_pools.items():
        by_account.setdefault(sps.sps_account_id.credential, {})[pid] = sps.sps_deposit
    refund = {c: m for c, m in by_account.items() if is_account_registered(c, accounts)}
    unclaimed = {c: m for c, m in by_account.items() if not is_account_registered(c, accounts)}
    return RetiredPools(refund, unclaimed, e)


def _pot_equals_obligation(_trc: Any, st: ShelleyPoolreapState) -> bool:
    from vibe.cardano.ledger.eras.shelley.ledger_state import pot_equals_obligation

    return pot_equals_obligation(st.pr_cert_state, st.pr_utxo_st)


def _accounts_count_unchanged(trc: Any, st: ShelleyPoolreapState) -> bool:
    before = trc.state.pr_cert_state.dstate.ds_accounts.accounts_map
    return len(before) == len(st.pr_cert_state.dstate.ds_accounts.accounts_map)


class POOLREAP(STS):
    """``instance STS (POOLREAP era)`` (PoolReap.hs:97-129).

    Environment ``()``; state :class:`ShelleyPoolreapState`; signal ``EpochNo``;
    ``PredicateFailure`` is ``Void``; event :class:`RetiredPools`. The two
    post-conditions run only under an assertion policy that checks them (release
    builds of cardano-node never do, ``GLOBAL_ASSERTION_POLICY``).
    """

    name = "POOLREAP"
    assertions = (
        PostCondition("Deposit pot must equal obligation (PoolReap)", _pot_equals_obligation),
        PostCondition(
            "PoolReap may not create or remove account addresses", _accounts_count_unchanged
        ),
    )

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``transitionRules = [poolReapTransition]``."""
        return (pool_reap_transition,)
