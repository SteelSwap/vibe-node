"""Transcription of the Conway Imp ``DelegSpec`` (M7.4.10), run at Conway PV 9, 10 and 11.

Source: cardano-ledger 8af7a3a9
eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/DelegSpec.hs (``DelegSpec.hs``),
20 ``it`` cases. Imp runs it at each Conway version (``withImpInitEachEraVersion``,
eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/ImpTest.hs:743-753), so each case
here is parametrised over PV 9 (bootstrap), 10 and 11. The harness is ``_certs.py``.

Transcribed: 17 of the 20 cases, 4 of them in part (the part named in each docstring).
Not transcribed, with their owners:

* "Twice the same certificate in the same transaction" (DelegSpec.hs:69-77): the
  certificates' ``OSet`` drops the duplicate when the body is built (``certsTxBodyL``);
  that is the transaction body's (M7.1.9). On the wire, the 11.2.4 oracle's ``applyTx``
  rejects a certificate set holding two byte-identical certificates at the decode
  stage (PV 9, 10 and 11; m7.4.10 adversarial review).
* "Delegate stake to a DRep that is unregistered and reregistered in the same
  transaction" (DelegSpec.hs:230-252): proved by treasury withdrawals that are or are
  not ratified, so it runs at the end of this file through GOV, GOVCERT and EPOCH
  (``_imp_epoch.ImpEpoch``, wave V), not the certificate harness.
* "Delegate vote and unregister after hardfork" (DelegSpec.hs:396-444): a hard fork
  enacted by governance (M7.4.17, M7.4.23) and a reward (M7.4.15).
* *Done in wave V (M7.4.18):* "Transition creates the delegations correctly"
  (DelegSpec.hs:595-612), ``test_transition_creates_the_delegations_correctly``.
"""

from __future__ import annotations

import pytest

from vibe.cardano.core_types import ScriptHash
from vibe.cardano.ledger.core.base_types import Mismatch
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import credential_hash, key_hash_obj, script_hash_obj
from vibe.cardano.ledger.eras.conway.rules.deleg import (
    DelegateeDRepNotRegisteredDELEG,
    DelegateeStakePoolNotRegisteredDELEG,
    DepositIncorrectDELEG,
    IncorrectDepositDELEG,
    RefundIncorrectDELEG,
    StakeKeyHasNonZeroAccountBalanceDELEG,
    StakeKeyNotRegisteredDELEG,
)
from vibe.cardano.ledger.eras.conway.tx_cert import (
    ConwayDelegCert,
    ConwayRegCert,
    ConwayRegDelegCert,
    ConwayUnRegCert,
    DelegStake,
    DelegStakeVote,
    DelegVote,
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
    DRepKeyHash,
    RegPool,
    RetirePool,
)

from ._certs import KEY_DEPOSIT, POOL_DEPOSIT, DelegFailure, Imp

pytestmark = pytest.mark.unit

PVS = pytest.mark.parametrize("pv", [9, 10, 11])


def _df(f: object) -> DelegFailure:
    return DelegFailure(f)


def _drep(c: object) -> DRepKeyHash:
    """``DRepCredential (KeyHashObj kh)``."""
    return DRepKeyHash(credential_hash(c))  # type: ignore[arg-type]


def _expect_delegated_vote(imp: Imp, cred: object, drep: object) -> None:
    """``expectDelegatedVote`` (DelegSpec.hs:614-632)."""
    assert imp.delegated_vote(cred) == drep  # type: ignore[arg-type]
    if isinstance(drep, DRepKeyHash):
        from vibe.cardano.ledger.core.credential import key_hash_obj

        dc = key_hash_obj(drep.key_hash)
        delegs = imp.drep_delegs(dc)
        if delegs is None:
            assert imp.pv == 9, "Expected the DRep to be registered"
        else:
            assert cred in delegs


def _expect_not_delegated_vote(imp: Imp, cred: object) -> None:
    """``expectNotDelegatedVote`` (DelegSpec.hs:634-642)."""
    assert imp.delegated_vote(cred) is None  # type: ignore[arg-type]
    assert all(cred not in st.drep_delegs for st in imp.dreps.values())


def _expect_reverse(imp: Imp, cred: object, drep: object, expected: bool) -> None:
    """``expecteReverseDRepDelegation`` (DelegSpec.hs:644-653)."""
    delegs = imp.drep_delegs(drep)  # type: ignore[arg-type]
    assert (cred in delegs) == expected if delegs is not None else expected is False


def _expect_delegated_to_pool(imp: Imp, cred: object, pool: object) -> None:
    """``expectDelegatedToPool`` (Shelley ImpTest.hs:2206-2225)."""
    assert imp.delegated_pool(cred) == pool  # type: ignore[arg-type]
    delegs = imp.pool_delegs(pool)  # type: ignore[arg-type]
    assert delegs is not None and cred in delegs


def _expect_not_delegated_to_any_pool(imp: Imp, cred: object) -> None:
    """``expectNotDelegatedToAnyPool`` (Shelley ImpTest.hs:2227-2240)."""
    assert imp.delegated_pool(cred) is None  # type: ignore[arg-type]
    assert all(cred not in sps.sps_delegators for sps in imp.pstate.ps_stake_pools.values())


def _expect_not_delegated_to_pool(imp: Imp, cred: object, pool: object) -> None:
    """``expectNotDelegatedToPool`` (Shelley ImpTest.hs:2242-2257)."""
    assert imp.delegated_pool(cred) != pool  # type: ignore[arg-type]
    delegs = imp.pool_delegs(pool)  # type: ignore[arg-type]
    assert delegs is None or cred not in delegs


def _registered(imp: Imp, cred: object) -> bool:
    return cred in imp.accounts


def _make_pool_deposit_reward(imp: Imp, cred: object) -> None:
    """``registerAndRetirePoolToMakeReward`` (Shelley ImpTest.hs:2328-2342).

    The pool's deposit comes back to ``cred``'s account through POOLREAP.
    """
    pool = imp.fresh_key_hash()
    imp.register_pool_params(imp.pool_params(pool, account=imp.account_address(cred)))
    imp.pass_epoch()
    imp.submit(RetirePool(pool, imp.epoch + 2))
    imp.pass_epoch(2)


# -- Register stake credential ---------------------------------------------------------


@PVS
def test_register_with_correct_deposit(pv: int) -> None:
    """DelegSpec.hs:60-67."""
    imp = Imp(pv)
    cred = imp.fresh_cred()
    imp.submit(ConwayRegCert(cred, KEY_DEPOSIT))
    assert _registered(imp, cred)


@PVS
@pytest.mark.parametrize("n", [1, 1_000_000])
def test_register_with_incorrect_deposit(pv: int, n: int) -> None:
    """DelegSpec.hs:78-101 (``Positive n``)."""
    imp = Imp(pv)
    wrong = Coin(KEY_DEPOSIT + n)
    cred = imp.fresh_cred()
    expected = (
        DepositIncorrectDELEG(Mismatch(wrong, Coin(KEY_DEPOSIT)))
        if pv >= 11
        else IncorrectDepositDELEG(wrong)
    )
    imp.submit_failing([ConwayRegCert(cred, wrong.un_coin)], [_df(expected)])
    assert not _registered(imp, cred)


# -- Unregister stake credentials --------------------------------------------------------


@PVS
@pytest.mark.parametrize("n", [1, 77])
def test_unregister_with_incorrect_refund(pv: int, n: int) -> None:
    """DelegSpec.hs:104-133 (a Plutus script credential; the script is irrelevant to DELEG)."""
    imp = Imp(pv)
    cred = script_hash_obj(ScriptHash(b"\x5c" * 28))
    imp.submit(ConwayRegCert(cred, KEY_DEPOSIT))
    wrong = Coin(KEY_DEPOSIT + n)
    expected = (
        RefundIncorrectDELEG(Mismatch(wrong, Coin(KEY_DEPOSIT)))
        if pv >= 11
        else IncorrectDepositDELEG(wrong)
    )
    imp.submit_failing([ConwayUnRegCert(cred, wrong.un_coin)], [_df(expected)])
    assert _registered(imp, cred)


@PVS
@pytest.mark.parametrize("with_refund", [False, True])
def test_deregistering_returns_the_deposit(pv: int, with_refund: bool) -> None:
    """DelegSpec.hs:135-173, the DELEG part.

    Key deposit 2, both accounts registered and delegated by ``RegDepositDelegTxCert``;
    the other account gets a balance of 3 (in Haskell an expired proposal's deposit,
    M7.4.17). Unregistering an account with a balance fails until LEDGER drains it by the
    withdrawal (M7.4.21); with the balance withdrawn, unregistration succeeds. The
    deposit coming back to the transaction is UTXO's balance (M7.4.6).
    """
    imp = Imp(pv)
    import dataclasses

    from vibe.cardano.ledger.core.coin import CompactCoin

    pp = dataclasses.replace(imp.pparams, cpp_key_deposit=CompactCoin(2))
    _set_pparams(imp, pp)
    stake, other = imp.fresh_cred(), imp.fresh_cred()
    pool = imp.fresh_key_hash()
    imp.register_pool(pool)
    imp.submit(
        ConwayRegDelegCert(stake, DelegStakeVote(pool, DRepAlwaysAbstain()), 2),
        ConwayRegDelegCert(other, DelegStakeVote(pool, DRepAlwaysAbstain()), 2),
    )
    assert _registered(imp, stake) and _registered(imp, other)
    imp.set_balance(other, 3)
    refund = 2 if with_refund else None
    imp.submit_failing(
        [ConwayUnRegCert(other, refund)], [_df(StakeKeyHasNonZeroAccountBalanceDELEG(Coin(3)))]
    )
    imp.submit(ConwayUnRegCert(stake, refund))
    assert not _registered(imp, stake)
    imp.set_balance(other, 0)  # the withdrawal of 3 (LEDGER)
    imp.submit(ConwayUnRegCert(other, refund))
    assert not _registered(imp, other)
    assert imp.pool_delegs(pool) == frozenset()


def _set_pparams(imp: Imp, pp: object) -> None:
    """``modifyPParams``."""
    import dataclasses

    es = imp.nes.nes_es
    us = es.es_l_state.ls_utxo_state
    gov = dataclasses.replace(us.utxos_gov_state, cgs_cur_pparams=pp)
    ls = dataclasses.replace(
        es.es_l_state, ls_utxo_state=dataclasses.replace(us, utxos_gov_state=gov)
    )
    imp.nes = dataclasses.replace(imp.nes, nes_es=dataclasses.replace(es, es_l_state=ls))


@PVS
def test_transition_creates_the_delegations_correctly(pv: int) -> None:
    """DelegSpec.hs:595-612 (M7.4.18): ``injectStakeCredentials Testnet (EmbeddedInjection
    stake)`` (Conway Transition.hs:214-237) on the state with two pools and three
    registered accounts gives the pools' state (``psStakePools``, with the delegators) and
    the accounts' pool delegations that three ``DelegTxCert (DelegStake pool)`` give.
    """
    from vibe.cardano.ledger.core.base_types import Network
    from vibe.cardano.ledger.eras.conway import _transition as T
    from vibe.cardano.ledger.eras.shelley.genesis import EmbeddedInjection

    imp = Imp(pv)
    pool1, pool2 = imp.fresh_key_hash(), imp.fresh_key_hash()
    imp.register_pool(pool1)
    imp.register_pool(pool2)
    d1, d2, d3 = imp.fresh_key_hash(), imp.fresh_key_hash(), imp.fresh_key_hash()
    for kh in (d1, d2, d3):
        imp.register_stake_credential(key_hash_obj(kh))
    nes = imp.nes
    stake = EmbeddedInjection(((d1, pool1), (d2, pool1), (d3, pool2)))
    updated = T.inject_stake_credentials(Network.TESTNET, None, stake, nes)
    for kh, pool in ((d1, pool1), (d2, pool1), (d3, pool2)):
        imp.submit(ConwayDelegCert(key_hash_obj(kh), DelegStake(pool)))
    pools = updated.nes_es.es_l_state.ls_cert_state.pstate.ps_stake_pools
    assert dict(imp.pstate.ps_stake_pools) == dict(pools)
    accounts = updated.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map
    for kh, pool in ((d1, pool1), (d2, pool1), (d3, pool2)):
        assert accounts[key_hash_obj(kh)].stake_pool_delegation == pool
        assert accounts[key_hash_obj(kh)] == imp.accounts[key_hash_obj(kh)]


# -- Delegate stake -----------------------------------------------------------------------


@PVS
def test_delegate_to_unregistered_pool(pv: int) -> None:
    """DelegSpec.hs:176-191."""
    imp = Imp(pv)
    cred = imp.fresh_cred()
    imp.submit(ConwayRegCert(cred, None))
    pool = imp.fresh_key_hash()
    imp.submit_failing(
        [ConwayDelegCert(cred, DelegStake(pool))],
        [_df(DelegateeStakePoolNotRegisteredDELEG(pool))],
    )
    _expect_not_delegated_to_any_pool(imp, cred)


# -- Delegate vote ---------------------------------------------------------------------------


@PVS
def test_delegate_vote_of_registered_credentials_to_registered_drep(pv: int) -> None:
    """DelegSpec.hs:194-228, up to the bootstrap repopulation.

    In bootstrap the case goes on to enact a hard fork whose ``updateDRepDelegations``
    rebuilds ``drepDelegs`` from the accounts (HARDFORK, M7.4.23; ratification M7.4.17).
    """
    imp = Imp(pv)
    cred = imp.fresh_cred()
    imp.submit(ConwayRegCert(cred, KEY_DEPOSIT))
    drep = imp.register_drep()
    imp.submit(ConwayDelegCert(cred, DelegVote(_drep(drep))))
    _expect_delegated_vote(imp, cred, _drep(drep))
    _expect_not_delegated_to_any_pool(imp, cred)


@PVS
def test_redelegate_vote_to_the_same_drep(pv: int) -> None:
    """DelegSpec.hs:254-271."""
    imp = Imp(pv)
    cred, drep = imp.fresh_cred(), imp.register_drep()
    imp.submit(ConwayRegDelegCert(cred, DelegVote(_drep(drep)), KEY_DEPOSIT))
    _expect_delegated_vote(imp, cred, _drep(drep))
    imp.submit(ConwayDelegCert(cred, DelegVote(_drep(drep))))
    _expect_delegated_vote(imp, cred, _drep(drep))


@PVS
def test_delegate_vote_of_registered_credentials_to_unregistered_drep(pv: int) -> None:
    """DelegSpec.hs:273-297.

    In bootstrap the delegation is accepted; the clean-up on leaving bootstrap is the
    enacted hard fork's (M7.4.23, M7.4.17) and is not transcribed.
    """
    imp = Imp(pv)
    addr = imp.register_account_address()
    cred = addr.account_id.credential
    drep = imp.fresh_cred()
    certs = [ConwayDelegCert(cred, DelegVote(_drep(drep)))]
    if pv == 9:
        imp.submit(*certs)
        _expect_delegated_vote(imp, cred, _drep(drep))
    else:
        imp.submit_failing(certs, [_df(DelegateeDRepNotRegisteredDELEG(drep))])
        _expect_not_delegated_vote(imp, cred)


@PVS
def test_delegate_vote_of_unregistered_credentials(pv: int) -> None:
    """DelegSpec.hs:299-309."""
    imp = Imp(pv)
    cred, drep = imp.fresh_cred(), imp.register_drep()
    imp.submit_failing(
        [ConwayDelegCert(cred, DelegVote(_drep(drep)))], [_df(StakeKeyNotRegisteredDELEG(cred))]
    )
    assert not _registered(imp, cred)


@PVS
def test_redelegate_vote(pv: int) -> None:
    """DelegSpec.hs:311-347: in bootstrap the old DRep keeps the reverse delegation (#4772)."""
    imp = Imp(pv)
    cred, drep = imp.fresh_cred(), imp.register_drep()
    imp.submit(ConwayRegDelegCert(cred, DelegVote(_drep(drep)), KEY_DEPOSIT))
    _expect_delegated_vote(imp, cred, _drep(drep))
    drep2 = imp.register_drep()
    imp.submit(ConwayDelegCert(cred, DelegVote(_drep(drep2))))
    _expect_delegated_vote(imp, cred, _drep(drep2))
    _expect_reverse(imp, cred, drep2, True)
    _expect_reverse(imp, cred, drep, pv == 9)
    imp.unregister_drep(drep)
    if pv == 9:
        assert imp.delegated_vote(cred) is None
        _expect_reverse(imp, cred, drep2, True)
    else:
        _expect_delegated_vote(imp, cred, _drep(drep2))


@PVS
@pytest.mark.parametrize("predefined", [DRepAlwaysAbstain(), DRepAlwaysNoConfidence()])
def test_redelegate_vote_to_a_predefined_drep(pv: int, predefined: object) -> None:
    """DelegSpec.hs:349-376."""
    imp = Imp(pv)
    cred, drep = imp.fresh_cred(), imp.register_drep()
    imp.submit(ConwayRegDelegCert(cred, DelegVote(_drep(drep)), KEY_DEPOSIT))
    _expect_delegated_vote(imp, cred, _drep(drep))
    _expect_reverse(imp, cred, drep, True)
    imp.submit(ConwayDelegCert(cred, DelegVote(predefined)))  # type: ignore[arg-type]
    _expect_delegated_vote(imp, cred, predefined)
    _expect_reverse(imp, cred, drep, False)
    imp.unregister_drep(drep)
    _expect_delegated_vote(imp, cred, predefined)


@PVS
def test_delegate_vote_and_unregister_stake_credentials(pv: int) -> None:
    """DelegSpec.hs:378-395."""
    imp = Imp(pv)
    cred, drep = imp.fresh_cred(), imp.register_drep()
    imp.submit(ConwayRegDelegCert(cred, DelegVote(_drep(drep)), KEY_DEPOSIT))
    imp.submit(ConwayUnRegCert(cred, KEY_DEPOSIT))
    assert not _registered(imp, cred)
    _expect_not_delegated_vote(imp, cred)
    _expect_not_delegated_to_any_pool(imp, cred)


@PVS
def test_delegate_vote_and_undelegate_after_delegating_to_some_stake_pools(pv: int) -> None:
    """DelegSpec.hs:445-471. ``setupPoolWithStake`` is a registered pool here (its stake is
    for rewards, M7.4.15); the withdrawal of the pool-deposit reward is LEDGER's (M7.4.21),
    written as the zero balance it leaves.
    """
    imp = Imp(pv)
    spo = imp.fresh_key_hash()
    imp.register_pool(spo)
    cred = imp.fresh_cred()
    imp.submit(ConwayRegDelegCert(cred, DelegVote(DRepAlwaysAbstain()), KEY_DEPOSIT))
    _make_pool_deposit_reward(imp, cred)
    assert _registered(imp, cred)
    assert imp.accounts[cred].balance.un_compact_coin == POOL_DEPOSIT
    _expect_delegated_vote(imp, cred, DRepAlwaysAbstain())
    for _ in range(3):
        imp.submit(ConwayDelegCert(cred, DelegStake(spo)))
    imp.pass_epoch(3)
    imp.set_balance(cred, 0)
    imp.submit(ConwayUnRegCert(cred, KEY_DEPOSIT))
    assert not _registered(imp, cred)
    _expect_not_delegated_vote(imp, cred)


@PVS
def test_delegate_retire_and_re_register_pool(pv: int) -> None:
    """DelegSpec.hs:473-539."""
    imp = Imp(pv)
    cred, pool = imp.fresh_cred(), imp.fresh_key_hash()
    addr = imp.register_account_address()
    imp.register_pool(pool)
    drep = imp.register_drep()
    imp.submit(ConwayRegDelegCert(cred, DelegStakeVote(pool, _drep(drep)), KEY_DEPOSIT))
    _expect_delegated_to_pool(imp, cred, pool)
    _expect_delegated_vote(imp, cred, _drep(drep))
    lifetime = 2
    imp.submit(RetirePool(pool, imp.epoch + lifetime))
    # Re-registered after its retirement: all delegations are gone.
    imp.pass_epoch(lifetime)
    _expect_not_delegated_to_any_pool(imp, cred)
    imp.register_pool_params(imp.pool_params(pool, account=addr))
    _expect_not_delegated_to_any_pool(imp, cred)
    _expect_delegated_vote(imp, cred, _drep(drep))
    imp.submit(ConwayDelegCert(cred, DelegStake(pool)))
    _expect_delegated_to_pool(imp, cred, pool)
    # Re-registered before its retirement: the delegations stay.
    imp.submit(RetirePool(pool, imp.epoch + lifetime))
    imp.pass_epoch(lifetime - 1)
    imp.register_pool_params(imp.pool_params(pool, account=addr))
    _expect_delegated_to_pool(imp, cred, pool)
    imp.pass_epoch(2)
    _expect_delegated_to_pool(imp, cred, pool)
    # Retired and re-registered in the same transaction: the delegations stay.
    pps = imp.pool_params(pool, account=addr)
    imp.submit(RetirePool(pool, imp.epoch + lifetime), RegPool(pps))
    _expect_delegated_to_pool(imp, cred, pool)
    imp.pass_epoch(lifetime)
    _expect_delegated_to_pool(imp, cred, pool)


# -- Delegate both stake and vote ------------------------------------------------------------


@PVS
def test_delegate_and_unregister_credentials(pv: int) -> None:
    """DelegSpec.hs:541-564."""
    imp = Imp(pv)
    cred, pool = imp.fresh_cred(), imp.fresh_key_hash()
    imp.register_pool(pool)
    drep = imp.register_drep()
    imp.submit(ConwayRegDelegCert(cred, DelegStakeVote(pool, _drep(drep)), KEY_DEPOSIT))
    _expect_delegated_to_pool(imp, cred, pool)
    _expect_delegated_vote(imp, cred, _drep(drep))
    imp.submit(ConwayUnRegCert(cred, KEY_DEPOSIT))
    assert not _registered(imp, cred)
    assert imp.pool_delegs(pool) == frozenset()
    assert imp.drep_delegs(drep) == frozenset()


@PVS
def test_delegate_to_drep_and_spo_and_change_delegation_to_a_different_spo(pv: int) -> None:
    """DelegSpec.hs:566-593."""
    imp = Imp(pv)
    cred, pool = imp.fresh_cred(), imp.fresh_key_hash()
    imp.register_pool(pool)
    drep = imp.register_drep()
    imp.submit(ConwayRegDelegCert(cred, DelegStakeVote(pool, _drep(drep)), KEY_DEPOSIT))
    _expect_delegated_to_pool(imp, cred, pool)
    _expect_delegated_vote(imp, cred, _drep(drep))
    pool2 = imp.fresh_key_hash()
    imp.register_pool(pool2)
    imp.submit(ConwayDelegCert(cred, DelegStake(pool2)))
    _expect_delegated_to_pool(imp, cred, pool2)
    _expect_not_delegated_to_pool(imp, cred, pool)
    _expect_delegated_vote(imp, cred, _drep(drep))


# -- Through GOV, GOVCERT and EPOCH (wave V) ---------------------------------------------------


@pytest.mark.parametrize("pv", [10, 11])  # ``whenPostBootstrap``
def test_delegate_stake_to_a_drep_unregistered_and_reregistered_in_the_same_tx(pv: int) -> None:
    """DelegSpec.hs:230-252, through ``_imp_epoch.ImpEpoch`` (GOV, GOVCERT, EPOCH).

    ``registerInitialCommittee`` (both Imp genesis members get hot keys),
    ``setupSingleDRep 1_000_000``, a treasury of 5 ADA (``donateToTreasury``; no reward
    update runs). A withdrawal of 1 000 voted by the DRep and the committee is enacted;
    then ``[UnRegDRepTxCert drep deposit, RegDRepTxCert drep deposit SNothing]`` in one
    transaction: the unregistration clears the delegator's vote delegation (GovCert.hs,
    ``ConwayUnRegDRep``), so the re-registered DRep has no stake and the same
    withdrawal is no longer ratified.
    """
    from vibe.cardano.ledger.core.address import AccountAddress, AccountId
    from vibe.cardano.ledger.core.base_types import ProtVer
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.eras.conway.governance.procedures import (
        CommitteeVoter,
        DRepVoter,
        TreasuryWithdrawals,
    )
    from vibe.cardano.ledger.eras.conway.tx_cert import ConwayRegDRep, ConwayUnRegDRep

    from ..shelley._boundary import cred as bcred
    from ..shelley._boundary import with_ledger
    from ._imp_epoch import ImpEpoch
    from .test_ratify_active_voting_stake import Imp as EpochImp
    from .test_ratify_active_voting_stake import deleg, drep

    deposit = 70_000_000
    w = EpochImp(
        accounts={
            deleg(1): (1_000_000, 0, None, drep(1)),
            deleg(5): (0, 0, None, None),
            deleg(6): (0, 0, None, None),
        },
        dreps=[drep(1)],
        pp={
            "cpp_protocol_version": ProtVer(pv, 0),
            "cpp_d_rep_deposit": CompactCoin(deposit),
        },
    )
    imp = ImpEpoch(with_ledger(w.nes(), treasury=5_000_000))
    hots = [
        imp.register_committee_hot_key(c, bcred(170 + i))
        for i, c in enumerate(sorted(imp.committee_members(), key=repr))
    ]

    def enact_treasury_withdrawal(account: object) -> None:
        """``enactTreasuryWithdrawals`` (ImpTest.hs:858-869)."""
        addr = AccountAddress(0, AccountId(account))
        gaid = imp.submit_gov_action(TreasuryWithdrawals({addr: Coin(1_000)}, None), deleg(1))
        imp.submit_yes_vote(DRepVoter(drep(1)), gaid)
        for h in hots:
            imp.submit_yes_vote(CommitteeVoter(h), gaid)
        imp.pass_epoch(2)

    def balance(account: object) -> int:
        accounts = imp.cert_state.dstate.ds_accounts.accounts_map
        return accounts[account].balance.un_compact_coin

    enact_treasury_withdrawal(deleg(5))
    assert balance(deleg(5)) == 1_000
    imp.submit_certs(ConwayUnRegDRep(drep(1), deposit), ConwayRegDRep(drep(1), deposit, None))
    assert imp.cert_state.vstate.vs_dreps[drep(1)].drep_delegs == frozenset()
    assert imp.cert_state.dstate.ds_accounts.accounts_map[deleg(1)].drep_delegation is None
    enact_treasury_withdrawal(deleg(6))
    assert balance(deleg(6)) == 0
