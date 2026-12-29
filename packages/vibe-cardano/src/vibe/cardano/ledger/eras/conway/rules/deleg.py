"""The Conway DELEG rule: stake registration, unregistration and delegation certificates.

DELEG judges one ``ConwayDelegCert``: register an account (with or without the Conway
deposit field), unregister it (with or without the refund field), delegate its stake,
its vote or both, or register and delegate in one certificate. It reads the pool
registry from its environment and the DRep registry from the certificate state, and
keeps both reverse-delegation sets (each pool's ``spsDelegators``, each DRep's
``drepDelegs``) in step with the account's own delegation.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Conway.Rules.Deleg``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Deleg.hs):
``ConwayDelegEnv`` :86-89, ``ConwayDelegPredFailure`` :106-115 with its CBOR :128-158,
the ``STS`` instance :160-180, ``conwayDelegTransition`` :182-304,
``processDelegation`` :308-319, ``processDelegationInternal`` :323-380. The account
helpers are ``registerConwayAccount`` / ``unregisterConwayAccount``
(eras/conway/impl/src/Cardano/Ledger/Conway/State/Account.hs:306-339),
``adjustAccountState`` (libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:182-185),
``unDelegReDelegStakePool`` (libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:287-305)
and ``unDelegReDelegDRep`` (eras/conway/impl/src/Cardano/Ledger/Conway/State/VState.hs:120-143).

Every change to the accounts, the pool registry and the DRep registry is a point
update: one ``with_delta`` / ``apply_delta`` entry per Haskell ``Map.insert`` /
``Map.adjust`` / ``Map.extract``, and one ``set_with_delta`` element per
``Set.insert`` / ``Set.delete`` on a delegator set (Deleg.hs:346, 368; the removals
through ``unDelegReDelegStakePool`` / ``unDelegReDelegDRep`` at Deleg.hs:280-281, 347,
373). A store-backed state therefore writes one row per change, never a rewritten set.

The live path reaches this rule since the M7.6.9d ChainDB cutover: ChainSel's
``validateFork`` applies blocks through BBODY, LEDGERS, LEDGER and CERTS. The
legacy lenient certificate path (``ledger/delegation.py``) was deleted by M7.4.26.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.core.base_types import Mismatch
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
from vibe.cardano.ledger.core.state.stake_pool import StakePoolState
from vibe.cardano.ledger.core.state.state_map import set_with_delta
from vibe.cardano.ledger.core.state_codec import enc_coin, enc_credential
from vibe.cardano.ledger.eras.conway.era import (
    conway_deleg_preserve_incorrect_delegation,
    hardfork_conway_bootstrap_phase,
    hardfork_conway_deleg_incorrect_deposits_and_refunds,
)
from vibe.cardano.ledger.eras.conway.state.account import ConwayAccounts, ConwayAccountState
from vibe.cardano.ledger.eras.conway.tx_cert import (
    ConwayDelegCert,
    ConwayRegCert,
    ConwayRegDelegCert,
    ConwayUnRegCert,
    Delegatee,
    DelegStake,
    DelegStakeVote,
    DelegVote,
    DRep,
    DRepKeyHash,
    DRepScriptHash,
)
from vibe.cardano.ledger.eras.shelley.rules.deleg import (
    AccountAlreadyRegistered,
    check_account_already_registered,
    enc_account_already_registered,
)
from vibe.cardano.ledger.small_steps import STS, Rule

__all__ = [
    "DELEG",
    "ConwayDelegEnv",
    "ConwayDelegPredFailure",
    "DelegAccountAlreadyRegistered",
    "DelegateeDRepNotRegisteredDELEG",
    "DelegateeStakePoolNotRegisteredDELEG",
    "DepositIncorrectDELEG",
    "IncorrectDepositDELEG",
    "RefundIncorrectDELEG",
    "StakeKeyHasNonZeroAccountBalanceDELEG",
    "StakeKeyNotRegisteredDELEG",
    "conway_deleg_transition",
    "drep_to_cred",
    "enc_conway_deleg_pred_failure",
    "process_delegation",
    "process_delegation_internal",
    "register_conway_account",
    "un_deleg_re_deleg_drep",
    "un_deleg_re_deleg_stake_pool",
]


@dataclass(frozen=True, slots=True)
class ConwayDelegEnv:
    """``data ConwayDelegEnv era = ConwayDelegEnv {cdePParams, cdePools}`` (Deleg.hs:86-89).

    ``cde_pparams`` is the era's ``PParams`` (``ConwayPParams``); ``cde_pools`` the
    registered pools (``psStakePools`` of the state CERT starts from).
    """

    cde_pparams: Any
    cde_pools: Mapping[KeyHash, StakePoolState]


# -- ConwayDelegPredFailure (Deleg.hs:106-115), in constructor order -----------------


@dataclass(frozen=True, slots=True)
class IncorrectDepositDELEG:
    """``IncorrectDepositDELEG Coin``: a wrong deposit or refund before PV 11. CBOR tag 1."""

    coin: Coin


@dataclass(frozen=True, slots=True)
class DelegAccountAlreadyRegistered:
    """``DelegAccountAlreadyRegistered (AccountAlreadyRegistered era)``. CBOR tag 2."""

    failure: AccountAlreadyRegistered


@dataclass(frozen=True, slots=True)
class StakeKeyNotRegisteredDELEG:
    """``StakeKeyNotRegisteredDELEG (Credential Staking)``. CBOR tag 3."""

    credential: Credential


@dataclass(frozen=True, slots=True)
class StakeKeyHasNonZeroAccountBalanceDELEG:
    """``StakeKeyHasNonZeroAccountBalanceDELEG Coin``: the balance left. CBOR tag 4."""

    balance: Coin


@dataclass(frozen=True, slots=True)
class DelegateeDRepNotRegisteredDELEG:
    """``DelegateeDRepNotRegisteredDELEG (Credential DRepRole)``. CBOR tag 5."""

    drep: Credential


@dataclass(frozen=True, slots=True)
class DelegateeStakePoolNotRegisteredDELEG:
    """``DelegateeStakePoolNotRegisteredDELEG (KeyHash StakePool)``. CBOR tag 6."""

    pool: KeyHash


@dataclass(frozen=True, slots=True)
class DepositIncorrectDELEG:
    """``DepositIncorrectDELEG (Mismatch RelEQ Coin)``: from PV 11. CBOR tag 7."""

    mismatch: Mismatch[Coin]


@dataclass(frozen=True, slots=True)
class RefundIncorrectDELEG:
    """``RefundIncorrectDELEG (Mismatch RelEQ Coin)``: from PV 11. CBOR tag 8."""

    mismatch: Mismatch[Coin]


ConwayDelegPredFailure = (
    IncorrectDepositDELEG
    | DelegAccountAlreadyRegistered
    | StakeKeyNotRegisteredDELEG
    | StakeKeyHasNonZeroAccountBalanceDELEG
    | DelegateeDRepNotRegisteredDELEG
    | DelegateeStakePoolNotRegisteredDELEG
    | DepositIncorrectDELEG
    | RefundIncorrectDELEG
)
"""``data ConwayDelegPredFailure era`` (Deleg.hs:106-115); the union is in constructor order."""


def _enc_mismatch_coin(e: Encoder, m: Mismatch[Coin]) -> None:
    """``EncCBOR (Mismatch r a)``: ``Rec Mismatch`` of supplied, expected (BaseTypes.hs:861-865)."""
    e.encode_list_len(2)
    enc_coin(e, m.supplied)
    enc_coin(e, m.expected)


def enc_conway_deleg_pred_failure(e: Encoder, f: ConwayDelegPredFailure) -> None:
    """``EncCBOR (ConwayDelegPredFailure era)``: ``Sum`` tags 1-8 (Deleg.hs:128-146)."""
    e.encode_list_len(2)
    match f:
        case IncorrectDepositDELEG(coin):
            e.encode_word(1)
            enc_coin(e, coin)
        case DelegAccountAlreadyRegistered(failure):
            e.encode_word(2)
            enc_account_already_registered(e, failure)
        case StakeKeyNotRegisteredDELEG(cred):
            e.encode_word(3)
            enc_credential(e, cred)
        case StakeKeyHasNonZeroAccountBalanceDELEG(coin):
            e.encode_word(4)
            enc_coin(e, coin)
        case DelegateeDRepNotRegisteredDELEG(cred):
            e.encode_word(5)
            enc_credential(e, cred)
        case DelegateeStakePoolNotRegisteredDELEG(pool):
            e.encode_word(6)
            e.encode_bytes(pool)
        case DepositIncorrectDELEG(mm):
            e.encode_word(7)
            _enc_mismatch_coin(e, mm)
        case RefundIncorrectDELEG(mm):
            e.encode_word(8)
            _enc_mismatch_coin(e, mm)
        case _:
            raise TypeError(f"not a ConwayDelegPredFailure: {f!r}")


# -- account, pool and DRep helpers ----------------------------------------------------


def drep_to_cred(drep: DRep) -> Credential | None:
    """``dRepToCred`` (libs/cardano-ledger-core/src/Cardano/Ledger/DRep.hs:121-124)."""
    if isinstance(drep, DRepKeyHash):
        return key_hash_obj(drep.key_hash)
    if isinstance(drep, DRepScriptHash):
        return script_hash_obj(drep.script_hash)
    return None


def _stake_pool_delegatee(d: Delegatee) -> KeyHash | None:
    """``getStakePoolDelegatee`` (eras/conway/impl/src/Cardano/Ledger/Conway/TxCert.hs:450-454)."""
    return d.pool_id if isinstance(d, (DelegStake, DelegStakeVote)) else None


def _drep_delegatee(d: Delegatee) -> DRep | None:
    """``getDRepDelegatee`` (eras/conway/impl/src/Cardano/Ledger/Conway/TxCert.hs:456-459)."""
    return d.drep if isinstance(d, (DelegVote, DelegStakeVote)) else None


def register_conway_account(
    cred: Credential, deposit: CompactCoin, delegatee: Delegatee | None, accounts: ConwayAccounts
) -> ConwayAccounts:
    """``registerConwayAccount`` (Conway/State/Account.hs:306-324): one ``Map.insert``.

    ``mkConwayAccountState deposit`` (zero balance, no delegation; Account.hs:282-291),
    with the delegatee's pool and DRep when given.
    """
    pool = None if delegatee is None else _stake_pool_delegatee(delegatee)
    drep = None if delegatee is None else _drep_delegatee(delegatee)
    return accounts.with_delta({cred: ConwayAccountState(CompactCoin(0), deposit, pool, drep)})


def _adjust_account_state(
    f: Callable[[ConwayAccountState], ConwayAccountState], cred: Credential, accounts: Any
) -> Any:
    """``adjustAccountState f cred`` (State/Account.hs:182-185): ``Map.adjust``."""
    state = accounts.accounts_map.get(cred)
    return accounts if state is None else accounts.with_delta({cred: f(state)})


def _adjust_pool_delegators(
    pools: Mapping[KeyHash, StakePoolState], delta: Mapping[KeyHash, Mapping[Credential, bool]]
) -> Mapping[KeyHash, StakePoolState]:
    """``Map.adjust (spsDelegatorsL %~ Set.insert/delete cred)`` per pool, in one copy.

    A pool that is not registered is left alone (``Map.adjust``); each delegator set
    changes through ``set_with_delta``, so a store-backed set takes point updates.
    """
    changes = {
        pid: dataclasses.replace(
            pools[pid], sps_delegators=set_with_delta(pools[pid].sps_delegators, d)
        )
        for pid, d in delta.items()
        if pid in pools
    }
    if not changes:
        return pools
    out = dict(pools)
    out.update(changes)
    return out


def _adjust_drep_delegs(vstate: Any, delta: Mapping[Credential, Mapping[Credential, bool]]) -> Any:
    """``vsDRepsL %~ Map.adjust (drepDelegsL %~ Set.insert/delete cred)`` per DRep.

    One ``copy`` of the ``StateMap`` and one ``apply_delta`` of the changed DReps; a DRep
    that is not registered is left alone.
    """
    dreps = vstate.vs_dreps
    changes = {}
    for drep_cred, d in delta.items():
        st = dreps.get(drep_cred)
        if st is not None:
            changes[drep_cred] = dataclasses.replace(
                st, drep_delegs=set_with_delta(st.drep_delegs, d)
            )
    if not changes:
        return vstate
    m = dreps.copy()
    m.apply_delta(changes)
    return dataclasses.replace(vstate, vs_dreps=m)


def un_deleg_re_deleg_stake_pool(
    cred: Credential, account: ConwayAccountState, new_pool: KeyHash | None, pstate: Any
) -> Any:
    """``unDelegReDelegStakePool`` (State/CertState.hs:287-305).

    No current delegation: add the new one. The same pool: no change. Otherwise drop
    ``cred`` from the old pool's delegators, then add it to the new pool's.
    """
    cur = account.stake_pool_delegation
    delta: dict[KeyHash, dict[Credential, bool]] = {}
    if cur is not None:
        if cur == new_pool:
            return pstate
        delta[cur] = {cred: False}
    if new_pool is not None:
        delta.setdefault(new_pool, {})[cred] = True
    pools = _adjust_pool_delegators(pstate.ps_stake_pools, delta)
    return (
        pstate
        if pools is pstate.ps_stake_pools
        else dataclasses.replace(pstate, ps_stake_pools=pools)
    )


def un_deleg_re_deleg_drep(
    cred: Credential, account: ConwayAccountState, new_drep: DRep | None, vstate: Any
) -> Any:
    """``unDelegReDelegDRep`` (Conway/State/VState.hs:120-143).

    The old DRep's set loses ``cred`` only if the old delegation is a DRep credential
    and differs from the new one; a new DRep credential's set gains it. A predefined
    DRep (abstain, no confidence) has no set.
    """
    cur = account.drep_delegation
    cur_cred = None if cur is None else drep_to_cred(cur)
    delta: dict[Credential, dict[Credential, bool]] = {}
    if cur_cred is not None:
        if cur == new_drep:
            return vstate
        delta[cur_cred] = {cred: False}
    new_cred = None if new_drep is None else drep_to_cred(new_drep)
    if new_cred is not None:
        delta.setdefault(new_cred, {})[cred] = True
    return _adjust_drep_delegs(vstate, delta)


def _with_cert_state(
    cs: Any, *, accounts: Any = None, pstate: Any = None, vstate: Any = None
) -> Any:
    """``certDStateL . accountsL .~``, ``certPStateL .~``, ``certVStateL .~`` on ``ConwayCertState``."""
    changes: dict[str, Any] = {}
    if accounts is not None:
        changes["conway_cert_d_state"] = dataclasses.replace(cs.dstate, ds_accounts=accounts)
    if pstate is not None:
        changes["conway_cert_p_state"] = pstate
    if vstate is not None:
        changes["conway_cert_v_state"] = vstate
    return dataclasses.replace(cs, **changes) if changes else cs


def process_delegation_internal(
    preserve_incorrect_delegation: bool,
    cred: Credential,
    m_account: ConwayAccountState | None,
    new_delegatee: Delegatee,
    cert_state: Any,
) -> Any:
    """``processDelegationInternal`` (Deleg.hs:323-380).

    ``m_account`` is the account as it was before this certificate (``Nothing`` for a
    fresh registration). ``DelegStakeVote`` delegates the stake, then the vote.
    ``preserve_incorrect_delegation`` keeps the old DRep's reverse delegation, as PV 9
    did (ledger issue #4772).
    """
    cs = cert_state
    if isinstance(new_delegatee, (DelegStake, DelegStakeVote)):
        cs = _deleg_stake(cred, m_account, new_delegatee.pool_id, cs)
    if isinstance(new_delegatee, (DelegVote, DelegStakeVote)):
        cs = _deleg_vote(preserve_incorrect_delegation, cred, m_account, new_delegatee.drep, cs)
    return cs


def _deleg_stake(
    cred: Credential, m_account: ConwayAccountState | None, pool: KeyHash, cs: Any
) -> Any:
    """``delegStake`` (Deleg.hs:341-348)."""
    accounts = _adjust_account_state(
        lambda s: dataclasses.replace(s, stake_pool_delegation=pool), cred, cs.dstate.ds_accounts
    )
    ps = cs.pstate
    if m_account is None:
        pools = _adjust_pool_delegators(ps.ps_stake_pools, {pool: {cred: True}})
        ps2 = ps if pools is ps.ps_stake_pools else dataclasses.replace(ps, ps_stake_pools=pools)
    else:
        ps2 = un_deleg_re_deleg_stake_pool(cred, m_account, pool, ps)
    return _with_cert_state(cs, accounts=accounts, pstate=ps2)


def _deleg_vote(
    preserve: bool, cred: Credential, m_account: ConwayAccountState | None, drep: DRep, cs: Any
) -> Any:
    """``delegVote`` (Deleg.hs:350-380)."""
    accounts = _adjust_account_state(
        lambda s: dataclasses.replace(s, drep_delegation=drep), cred, cs.dstate.ds_accounts
    )
    drep_cred = drep_to_cred(drep)
    vs = cs.vstate
    if drep_cred is not None and (m_account is None or preserve):
        vs2 = _adjust_drep_delegs(vs, {drep_cred: {cred: True}})
    elif m_account is not None:
        vs2 = un_deleg_re_deleg_drep(cred, m_account, drep, vs)
    else:
        vs2 = vs
    return _with_cert_state(cs, accounts=accounts, vstate=vs2)


def process_delegation(cred: Credential, new_delegatee: Delegatee, cert_state: Any) -> Any:
    """``processDelegation`` (Deleg.hs:308-319): the current account looked up, no #4772 bug."""
    m_account = cert_state.dstate.ds_accounts.accounts_map.get(cred)
    return process_delegation_internal(False, cred, m_account, new_delegatee, cert_state)


# -- the rule ---------------------------------------------------------------------------


def conway_deleg_transition(r: Rule) -> Any:
    """``conwayDelegTransition`` (Deleg.hs:182-304).

    Environment :class:`ConwayDelegEnv`; state the ``ConwayCertState``; signal one
    ``ConwayDelegCert``. As in Haskell, every check accumulates (``?!``) and the state
    is updated whether or not an earlier check failed; only an unregistered account in
    an unregistration or a delegation leaves the state unchanged.
    """
    ctx = r.judgment_context()
    env, cert_state, cert = ctx.env, ctx.state, ctx.signal
    pp, pools = env.cde_pparams, env.cde_pools
    accounts = cert_state.dstate.ds_accounts
    key_deposit_compact: CompactCoin = pp.cpp_key_deposit  # compactCoinOrError ppKeyDeposit
    key_deposit = Coin(key_deposit_compact.un_compact_coin)
    pv = pp.cpp_protocol_version
    report_mismatch = hardfork_conway_deleg_incorrect_deposits_and_refunds(pv)
    preserve = conway_deleg_preserve_incorrect_delegation(pv)

    def check_deposit_against_pparams(deposit: Coin) -> None:
        r.check(
            deposit == key_deposit,
            DepositIncorrectDELEG(Mismatch(deposit, key_deposit))
            if report_mismatch
            else IncorrectDepositDELEG(deposit),
        )

    def check_pool_registered(pool: KeyHash) -> None:
        r.check(pool in pools, DelegateeStakePoolNotRegisteredDELEG(pool))

    def check_drep_registered(drep: DRep) -> None:
        drep_cred = drep_to_cred(drep)
        if drep_cred is None:  # DRepAlwaysAbstain, DRepAlwaysNoConfidence
            return
        if not hardfork_conway_bootstrap_phase(pv):
            r.check(
                drep_cred in cert_state.vstate.vs_dreps,
                DelegateeDRepNotRegisteredDELEG(drep_cred),
            )

    def check_stake_delegatee_registered(d: Delegatee) -> None:
        if isinstance(d, DelegStake):
            check_pool_registered(d.pool_id)
        elif isinstance(d, DelegStakeVote):
            check_pool_registered(d.pool_id)
            check_drep_registered(d.drep)
        else:
            check_drep_registered(d.drep)

    def already_registered(cred: Credential) -> None:
        check_account_already_registered(r, accounts, cred, DelegAccountAlreadyRegistered)

    match cert:
        case ConwayRegCert(cred, deposit):
            if deposit is not None:
                check_deposit_against_pparams(Coin(deposit))
            already_registered(cred)
            return _with_cert_state(
                cert_state,
                accounts=register_conway_account(cred, key_deposit_compact, None, accounts),
            )
        case ConwayUnRegCert(cred, refund):
            m_account, new_accounts = accounts.unregister_account(cred)
            invalid_refund: Any = None
            # The refund is not judged when the credential is not registered (Deleg.hs:247-248).
            if refund is not None and m_account is not None:
                expected = Coin(m_account.deposit.un_compact_coin)
                supplied = Coin(refund)
                if supplied != expected:
                    invalid_refund = (
                        RefundIncorrectDELEG(Mismatch(supplied, expected))
                        if report_mismatch
                        else IncorrectDepositDELEG(supplied)
                    )
            r.fail_on_just(invalid_refund, lambda f: f)
            balance = None
            if m_account is not None and m_account.balance.un_compact_coin != 0:
                balance = Coin(m_account.balance.un_compact_coin)
            r.fail_on_just(balance, StakeKeyHasNonZeroAccountBalanceDELEG)
            if m_account is None:
                r.fail_because(StakeKeyNotRegisteredDELEG(cred))
                return cert_state
            return _with_cert_state(
                cert_state,
                accounts=new_accounts,
                vstate=un_deleg_re_deleg_drep(cred, m_account, None, cert_state.vstate),
                pstate=un_deleg_re_deleg_stake_pool(cred, m_account, None, cert_state.pstate),
            )
        case ConwayDelegCert(cred, delegatee):
            check_stake_delegatee_registered(delegatee)
            m_account = accounts.accounts_map.get(cred)  # lookupAccountStateIntern
            if m_account is None:
                r.fail_because(StakeKeyNotRegisteredDELEG(cred))
                return cert_state
            return process_delegation_internal(preserve, cred, m_account, delegatee, cert_state)
        case ConwayRegDelegCert(cred, delegatee, deposit):
            check_deposit_against_pparams(Coin(deposit))
            already_registered(cred)
            check_stake_delegatee_registered(delegatee)
            cs = _with_cert_state(
                cert_state,
                accounts=register_conway_account(cred, key_deposit_compact, delegatee, accounts),
            )
            return process_delegation_internal(preserve, cred, None, delegatee, cs)
    raise TypeError(f"DELEG signal is a ConwayDelegCert, not {type(cert).__name__}")


class DELEG(STS):
    """``instance STS (DELEG era)`` (Deleg.hs:160-180).

    Environment :class:`ConwayDelegEnv`; state ``CertState`` (``ConwayCertState``);
    signal ``ConwayDelegCert`` (``tx_cert.ConwayDelegCertT``); ``PredicateFailure``
    :data:`ConwayDelegPredFailure`; ``Event`` is ``Void``; ``BaseM`` is ``ShelleyBase``
    (``Globals``), which this rule does not read.
    """

    name = "DELEG"

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``transitionRules = [conwayDelegTransition]``."""
        return (conway_deleg_transition,)
