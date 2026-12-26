"""Transcription of the Shelley Imp ``DelegSpec`` ``spec`` (M7.4.10), at Conway PV 9, 10, 11.

Source: cardano-ledger 8af7a3a9
eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/Imp/DelegSpec.hs (``DelegSpec.hs``)
``spec`` (:136-314), 11 cases, all transcribed. Conway runs it at each era version
(``withImpInitEachEraVersion``); its failures are the Conway ones the Imp test injects
(``InjectRuleFailure "DELEG" ShelleyDelegPredFailure ConwayEra``,
eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/ImpTest.hs:1918-1922).
``shelleyToBabbageSpec`` (DelegSpec.hs:41-134) runs before Conway only and is out of
scope (pre-Conway DELEG is not ported).

Conway's ``genRegTxCert`` is either ``RegTxCert`` or ``RegDepositTxCert`` with the key
deposit, and ``genUnRegTxCert`` either ``UnRegTxCert`` or ``UnRegDepositTxCert`` with
the stored deposit (Conway ImpTest.hs:426-455): every case runs with both
(``with_deposit``).
"""

from __future__ import annotations

import pytest

from vibe.cardano.core_types import ScriptHash
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import script_hash_obj
from vibe.cardano.ledger.eras.conway.rules.deleg import (
    DelegAccountAlreadyRegistered,
    StakeKeyHasNonZeroAccountBalanceDELEG,
    StakeKeyNotRegisteredDELEG,
)
from vibe.cardano.ledger.eras.conway.tx_cert import (
    ConwayDelegCert,
    ConwayRegCert,
    ConwayUnRegCert,
    DelegStake,
    RetirePool,
)
from vibe.cardano.ledger.eras.shelley.rules.deleg import AccountAlreadyRegistered

from ..conway._certs import KEY_DEPOSIT, POOL_DEPOSIT, DelegFailure, Imp

pytestmark = pytest.mark.unit

CASES = pytest.mark.parametrize(
    ("pv", "with_deposit"), [(pv, d) for pv in (9, 10, 11) for d in (False, True)]
)


def _reg(cred: object, with_deposit: bool) -> ConwayRegCert:
    """``genRegTxCert``."""
    return ConwayRegCert(cred, KEY_DEPOSIT if with_deposit else None)  # type: ignore[arg-type]


def _unreg(imp: Imp, cred: object, with_deposit: bool) -> ConwayUnRegCert:
    """``genUnRegTxCert``: with the stored deposit, or none for an unregistered account."""
    st = imp.accounts.get(cred)  # type: ignore[arg-type]
    if st is None or not with_deposit:
        return ConwayUnRegCert(cred, None)  # type: ignore[arg-type]
    return ConwayUnRegCert(cred, st.deposit.un_compact_coin)  # type: ignore[arg-type]


def _deleg(cred: object, pool: object) -> ConwayDelegCert:
    """``delegStakeTxCert`` (Conway ImpTest.hs:457-462)."""
    return ConwayDelegCert(cred, DelegStake(pool))  # type: ignore[arg-type]


def _registered(imp: Imp, cred: object) -> bool:
    return cred in imp.accounts


def _delegated_to(imp: Imp, cred: object, pool: object) -> bool:
    """``expectDelegatedToPool`` (Shelley ImpTest.hs:2206-2225) as a predicate."""
    delegs = imp.pool_delegs(pool)  # type: ignore[arg-type]
    return imp.delegated_pool(cred) == pool and delegs is not None and cred in delegs  # type: ignore[arg-type]


def _not_delegated_to(imp: Imp, cred: object, pool: object) -> bool:
    """``expectNotDelegatedToPool`` (Shelley ImpTest.hs:2242-2257) as a predicate."""
    delegs = imp.pool_delegs(pool)  # type: ignore[arg-type]
    return imp.delegated_pool(cred) != pool and (delegs is None or cred not in delegs)  # type: ignore[arg-type]


def _not_delegated_to_any(imp: Imp, cred: object) -> bool:
    """``expectNotDelegatedToAnyPool`` (Shelley ImpTest.hs:2227-2240) as a predicate."""
    return imp.delegated_pool(cred) is None and all(  # type: ignore[arg-type]
        cred not in sps.sps_delegators for sps in imp.pstate.ps_stake_pools.values()
    )


# -- Register stake credential ---------------------------------------------------------


@CASES
def test_with_correct_deposit_or_without_any_deposit(pv: int, with_deposit: bool) -> None:
    """DelegSpec.hs:141-148."""
    imp = Imp(pv)
    cred = imp.fresh_cred()
    imp.submit(_reg(cred, with_deposit))
    assert _registered(imp, cred)
    assert imp.accounts[cred].deposit.un_compact_coin == KEY_DEPOSIT


@CASES
def test_when_already_registered(pv: int, with_deposit: bool) -> None:
    """DelegSpec.hs:150-162 (a native-script credential)."""
    imp = Imp(pv)
    cred = script_hash_obj(ScriptHash(b"\x0a" * 28))
    cert = _reg(cred, with_deposit)
    imp.submit(cert)
    imp.submit_failing(
        [cert], [DelegFailure(DelegAccountAlreadyRegistered(AccountAlreadyRegistered(cred)))]
    )
    assert _registered(imp, cred)


# -- Unregister stake credentials --------------------------------------------------------


@CASES
def test_when_registered(pv: int, with_deposit: bool) -> None:
    """DelegSpec.hs:165-178."""
    imp = Imp(pv)
    cred = script_hash_obj(ScriptHash(b"\x0b" * 28))
    imp.submit(_reg(cred, with_deposit))
    assert _registered(imp, cred)
    imp.submit(_unreg(imp, cred, with_deposit))
    assert not _registered(imp, cred)


@CASES
def test_when_not_registered(pv: int, with_deposit: bool) -> None:
    """DelegSpec.hs:180-188."""
    imp = Imp(pv)
    cred = imp.fresh_cred()
    imp.submit_failing(
        [_unreg(imp, cred, with_deposit)], [DelegFailure(StakeKeyNotRegisteredDELEG(cred))]
    )


@CASES
def test_with_non_zero_reward_balance(pv: int, with_deposit: bool) -> None:
    """DelegSpec.hs:190-207 (``registerAndRetirePoolToMakeReward``, Shelley
    ImpTest.hs:2328-2342: the retired pool's deposit is the reward, paid by POOLREAP).
    """
    imp = Imp(pv)
    cred = imp.fresh_cred()
    imp.submit(_reg(cred, with_deposit))
    pool = imp.fresh_key_hash()
    imp.register_pool_params(imp.pool_params(pool, account=imp.account_address(cred)))
    imp.pass_epoch()
    imp.submit(RetirePool(pool, imp.epoch + 2))
    imp.pass_epoch(2)
    balance = imp.accounts[cred].balance.un_compact_coin
    assert balance == POOL_DEPOSIT
    imp.submit_failing(
        [_unreg(imp, cred, with_deposit)],
        [DelegFailure(StakeKeyHasNonZeroAccountBalanceDELEG(Coin(balance)))],
    )
    assert _registered(imp, cred)


@CASES
def test_register_and_unregister_in_the_same_transaction(pv: int, with_deposit: bool) -> None:
    """DelegSpec.hs:209-216 (the unregistration is generated before the registration, so
    it carries no deposit).
    """
    imp = Imp(pv)
    cred = imp.fresh_cred()
    reg, unreg = _reg(cred, with_deposit), _unreg(imp, cred, with_deposit)
    imp.submit(reg, unreg)
    assert not _registered(imp, cred)


# -- Delegate stake -----------------------------------------------------------------------


@CASES
def test_delegate_registered_stake_credentials_to_registered_pool(
    pv: int, with_deposit: bool
) -> None:
    """DelegSpec.hs:219-232."""
    imp = Imp(pv)
    cred = imp.fresh_cred()
    imp.submit(_reg(cred, with_deposit))
    pool = imp.fresh_key_hash()
    imp.register_pool(pool)
    imp.submit(_deleg(cred, pool))
    assert _delegated_to(imp, cred, pool)


@CASES
def test_register_and_delegate_in_the_same_transaction(pv: int, with_deposit: bool) -> None:
    """DelegSpec.hs:234-243."""
    imp = Imp(pv)
    pool = imp.fresh_key_hash()
    imp.register_pool(pool)
    cred = imp.fresh_cred()
    imp.submit(_reg(cred, with_deposit), _deleg(cred, pool))
    assert _delegated_to(imp, cred, pool)


@CASES
def test_delegate_unregistered_stake_credentials(pv: int, with_deposit: bool) -> None:
    """DelegSpec.hs:245-261 (PV 9 on: ``StakeKeyNotRegisteredDELEG``)."""
    imp = Imp(pv)
    cred, pool = imp.fresh_cred(), imp.fresh_key_hash()
    imp.register_pool(pool)
    imp.submit_failing([_deleg(cred, pool)], [DelegFailure(StakeKeyNotRegisteredDELEG(cred))])
    assert not _registered(imp, cred)
    assert _not_delegated_to_any(imp, cred)


@CASES
def test_delegate_already_delegated_credentials(pv: int, with_deposit: bool) -> None:
    """DelegSpec.hs:263-301."""
    imp = Imp(pv)
    cred, pool = imp.fresh_cred(), imp.fresh_key_hash()
    imp.register_pool(pool)
    deleg = _deleg(cred, pool)
    imp.submit(_reg(cred, with_deposit), deleg)
    assert _delegated_to(imp, cred, pool)
    imp.submit(deleg)
    assert _delegated_to(imp, cred, pool)
    pool1 = imp.fresh_key_hash()
    imp.register_pool(pool1)
    imp.submit(_deleg(cred, pool1))
    assert _delegated_to(imp, cred, pool1)
    assert _not_delegated_to(imp, cred, pool)
    pool2, pool3 = imp.fresh_key_hash(), imp.fresh_key_hash()
    imp.register_pool(pool2)
    imp.register_pool(pool3)
    imp.submit(_deleg(cred, pool2), _deleg(cred, pool3))
    assert _delegated_to(imp, cred, pool3)
    assert _not_delegated_to(imp, cred, pool2)
    assert _not_delegated_to(imp, cred, pool)


@CASES
def test_delegate_and_unregister(pv: int, with_deposit: bool) -> None:
    """DelegSpec.hs:303-314."""
    imp = Imp(pv)
    cred, pool = imp.fresh_cred(), imp.fresh_key_hash()
    imp.register_pool(pool)
    reg, unreg = _reg(cred, with_deposit), _unreg(imp, cred, with_deposit)
    imp.submit(reg, _deleg(cred, pool), unreg)
    assert not _registered(imp, cred)
    assert _not_delegated_to_any(imp, cred)
