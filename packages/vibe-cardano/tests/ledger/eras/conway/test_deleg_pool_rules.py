"""DELEG and POOL beyond the Imp specs (M7.4.10): failure order, failure CBOR, point updates.

``Deleg.hs`` is cardano-ledger 8af7a3a9
eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Deleg.hs; ``Pool.hs`` is
eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Pool.hs.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterator, Mapping
from typing import Any

import pytest

from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import KeyHash, ScriptHash, VRFVerKeyHash
from vibe.cardano.ledger.core.base_types import Mismatch, Network, ProtVer
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import credential_hash, key_hash_obj, script_hash_obj
from vibe.cardano.ledger.core.state.state_map import InMemoryStateMap, StateSet
from vibe.cardano.ledger.core.state_codec import cred_ord
from vibe.cardano.ledger.eras.conway.era import restrict_pool_metadata_hash
from vibe.cardano.ledger.eras.conway.rules.deleg import (
    DelegAccountAlreadyRegistered,
    DelegateeDRepNotRegisteredDELEG,
    DelegateeStakePoolNotRegisteredDELEG,
    DepositIncorrectDELEG,
    IncorrectDepositDELEG,
    RefundIncorrectDELEG,
    StakeKeyHasNonZeroAccountBalanceDELEG,
    StakeKeyNotRegisteredDELEG,
    enc_conway_deleg_pred_failure,
)
from vibe.cardano.ledger.eras.conway.state.account import ConwayAccounts
from vibe.cardano.ledger.eras.conway.tx_cert import (
    ConwayDelegCert,
    ConwayRegCert,
    ConwayRegDelegCert,
    ConwayUnRegCert,
    DelegStake,
    DelegStakeVote,
    DelegVote,
    DRepKeyHash,
    DRepScriptHash,
)
from vibe.cardano.ledger.eras.shelley.rules.deleg import AccountAlreadyRegistered
from vibe.cardano.ledger.eras.shelley.rules.pool import (
    PoolMedataHashTooBig,
    StakePoolCostTooLowPOOL,
    StakePoolNotRegisteredOnKeyPOOL,
    StakePoolRetirementWrongEpochPOOL,
    VRFKeyHashAlreadyRegistered,
    WrongNetworkPOOL,
    enc_shelley_pool_pred_failure,
)

from ._certs import KEY_DEPOSIT, DelegFailure, Imp

pytestmark = pytest.mark.unit

KH = KeyHash(b"\x11" * 28)
SH = ScriptHash(b"\x22" * 28)
VRF = VRFVerKeyHash(b"\x33" * 32)


def _hex(enc: Callable[[Encoder, Any], None], f: Any) -> str:
    e = Encoder(Version(11))
    enc(e, f)
    return e.result().hex()


# -- failure CBOR ---------------------------------------------------------------------------

_B28_11 = "581c" + "11" * 28
_B28_22 = "581c" + "22" * 28


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        # ``Sum ... !> To x`` (Deleg.hs:128-146): [tag, x]; ``Mismatch`` is [supplied, expected].
        (IncorrectDepositDELEG(Coin(5)), "820105"),
        (
            DelegAccountAlreadyRegistered(AccountAlreadyRegistered(key_hash_obj(KH))),
            "8202" + "8200" + _B28_11,
        ),
        (StakeKeyNotRegisteredDELEG(script_hash_obj(SH)), "8203" + "8201" + _B28_22),
        (StakeKeyHasNonZeroAccountBalanceDELEG(Coin(1_000_000)), "82041a000f4240"),
        (DelegateeDRepNotRegisteredDELEG(key_hash_obj(KH)), "8205" + "8200" + _B28_11),
        (DelegateeStakePoolNotRegisteredDELEG(KH), "8206" + _B28_11),
        (DepositIncorrectDELEG(Mismatch(Coin(3), Coin(2))), "8207" + "820302"),
        (RefundIncorrectDELEG(Mismatch(Coin(0), Coin(24))), "8208" + "82001818"),
    ],
)
def test_conway_deleg_pred_failure_cbor(failure: Any, expected: str) -> None:
    assert _hex(enc_conway_deleg_pred_failure, failure) == expected


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        # Pool.hs:153-170.
        (StakePoolNotRegisteredOnKeyPOOL(KH), "8200" + _B28_11),
        # [1, gtExpected, ltSupplied, ltExpected]
        (StakePoolRetirementWrongEpochPOOL(Mismatch(30, 7), Mismatch(30, 25)), "840107181e1819"),
        (StakePoolCostTooLowPOOL(Mismatch(Coin(1), Coin(2))), "83030102"),
        # [4, expected, supplied, kh]
        (WrongNetworkPOOL(Mismatch(Network.MAINNET, Network.TESTNET), KH), "84040001" + _B28_11),
        (PoolMedataHashTooBig(KH, 33), "8305" + _B28_11 + "1821"),
        (VRFKeyHashAlreadyRegistered(KH, VRF), "8306" + _B28_11 + "5820" + "33" * 32),
    ],
)
def test_shelley_pool_pred_failure_cbor(failure: Any, expected: str) -> None:
    assert _hex(enc_shelley_pool_pred_failure, failure) == expected


def test_restrict_pool_metadata_hash_is_a_soft_fork() -> None:
    """``pv > ProtVer 4 0`` (Shelley/SoftForks.hs:11-14): the minor version counts."""
    assert not restrict_pool_metadata_hash(ProtVer(4, 0))
    assert restrict_pool_metadata_hash(ProtVer(4, 1))
    assert restrict_pool_metadata_hash(ProtVer(10, 0))


# -- failure order and accumulation ---------------------------------------------------------
#
# DELEG checks in rule order and keeps going. The ``ApplyTxError`` lists a single
# certificate's failures newest first: each ``trans`` prepends a sub-rule's failures one
# by one (small-steps Extended.hs:725-733), and the path MEMPOOL > LEDGER > CERTS > CERT >
# DELEG has an odd number of such levels for one certificate. The oracle vectors
# (d13, d20, d25, d29 in tests/conformance/vectors/ledger/deleg-pool/) show the same.


@pytest.mark.parametrize("pv", [9, 10, 11])
def test_reg_deleg_reports_every_failure_newest_first(pv: int) -> None:
    """``ConwayRegDelegCert`` checks deposit, already registered, pool, then DRep
    (Deleg.hs:296-304); the ``ApplyTxError`` has them the other way round.

    The DRep is not checked in bootstrap (``hardforkConwayBootstrapPhase``, Deleg.hs:213-222).
    """
    imp = Imp(pv)
    cred = imp.fresh_cred()
    imp.submit(ConwayRegCert(cred, None))
    pool, drep = imp.fresh_key_hash(), imp.fresh_cred()
    wrong = Coin(KEY_DEPOSIT + 1)
    dep = (
        DepositIncorrectDELEG(Mismatch(wrong, Coin(KEY_DEPOSIT)))
        if pv >= 11
        else IncorrectDepositDELEG(wrong)
    )
    expected = [
        dep,
        DelegAccountAlreadyRegistered(AccountAlreadyRegistered(cred)),
        DelegateeStakePoolNotRegisteredDELEG(pool),
    ]
    if pv != 9:
        expected.append(DelegateeDRepNotRegisteredDELEG(drep))
    cert = ConwayRegDelegCert(
        cred, DelegStakeVote(pool, DRepKeyHash(credential_hash(drep))), wrong.un_coin
    )
    imp.submit_failing([cert], [DelegFailure(f) for f in reversed(expected)])


@pytest.mark.parametrize("pv", [10, 11])
def test_unreg_wrong_refund_and_balance(pv: int) -> None:
    """``ConwayUnRegCert`` checks the refund, then the balance (Deleg.hs:244-262)."""
    imp = Imp(pv)
    cred = imp.fresh_cred()
    imp.submit(ConwayRegCert(cred, KEY_DEPOSIT))
    imp.set_balance(cred, 9)
    refund = (
        RefundIncorrectDELEG(Mismatch(Coin(1), Coin(KEY_DEPOSIT)))
        if pv >= 11
        else IncorrectDepositDELEG(Coin(1))
    )
    imp.submit_failing(
        [ConwayUnRegCert(cred, 1)],
        [DelegFailure(StakeKeyHasNonZeroAccountBalanceDELEG(Coin(9))), DelegFailure(refund)],
    )


def test_unreg_of_an_unregistered_account_ignores_the_refund() -> None:
    """``checkInvalidRefund`` needs the account (Deleg.hs:245-251): one failure, not two."""
    imp = Imp(11)
    cred = imp.fresh_cred()
    imp.submit_failing(
        [ConwayUnRegCert(cred, 5)], [DelegFailure(StakeKeyNotRegisteredDELEG(cred))]
    )


def test_deleg_checks_the_delegatee_before_the_account() -> None:
    """``ConwayDelegCert`` checks the delegatee, then the account (Deleg.hs:285-295)."""
    imp = Imp(10)
    cred, pool = imp.fresh_cred(), imp.fresh_key_hash()
    imp.submit_failing(
        [ConwayDelegCert(cred, DelegStake(pool))],
        [
            DelegFailure(StakeKeyNotRegisteredDELEG(cred)),
            DelegFailure(DelegateeStakePoolNotRegisteredDELEG(pool)),
        ],
    )


def test_script_drep_delegation_is_checked_and_recorded() -> None:
    """``DRepScriptHash`` is a DRep credential (``dRepToCred``, DRep.hs:121-124)."""
    imp = Imp(10)
    cred = imp.fresh_cred()
    imp.submit(ConwayRegCert(cred, None))
    drep = script_hash_obj(ScriptHash(b"\x44" * 28))
    cert = ConwayDelegCert(cred, DelegVote(DRepScriptHash(credential_hash(drep))))
    imp.submit_failing([cert], [DelegFailure(DelegateeDRepNotRegisteredDELEG(drep))])
    imp.register_drep(drep)
    imp.submit(cert)
    assert imp.drep_delegs(drep) == {cred}


def test_reg_cert_stores_the_pparams_deposit_not_the_certificate_one() -> None:
    """``registerConwayAccount cred ppKeyDepositCompact`` (Deleg.hs:235-238): even a wrong
    deposit (the transaction fails) registers with the parameter's deposit.
    """
    imp = Imp(10)
    cred = imp.fresh_cred()
    cs, failures = imp.run([ConwayRegCert(cred, KEY_DEPOSIT + 5)])
    assert failures == (DelegFailure(IncorrectDepositDELEG(Coin(KEY_DEPOSIT + 5))),)
    st = cs.dstate.ds_accounts.accounts_map[cred]
    assert st.deposit == CompactCoin(KEY_DEPOSIT)


# -- point updates ---------------------------------------------------------------------------


class RecordingSet(StateSet[Any]):
    """A ``StateSet`` that logs each ``with_delta``: a store would write exactly those rows."""

    __slots__ = ("_items", "log")

    def __init__(self, items: frozenset[Any], log: list[dict[Any, bool]]) -> None:
        self._items = items
        self.log = log

    @property
    def key_order(self) -> Callable[[Any], Any]:
        return cred_ord

    def ordered(self) -> Iterator[Any]:
        return iter(sorted(self._items, key=cred_ord))

    def with_delta(self, delta: Mapping[Any, bool]) -> RecordingSet:
        self.log.append(dict(delta))
        out = set(self._items)
        for x, present in delta.items():
            (out.add if present else out.discard)(x)
        return RecordingSet(frozenset(out), self.log)

    def __contains__(self, x: object) -> bool:
        return x in self._items

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self) -> Iterator[Any]:
        return iter(self._items)


class RecordingMap(InMemoryStateMap[Any, Any]):
    """An ``InMemoryStateMap`` that logs each ``apply_delta``."""

    __slots__ = ("log",)

    def __init__(self, entries: Mapping[Any, Any], log: list[dict[Any, Any]]) -> None:
        super().__init__(cred_ord, entries)
        self.log = log

    def apply_delta(self, delta: Mapping[Any, Any]) -> None:
        self.log.append(dict(delta))
        super().apply_delta(delta)

    def copy(self) -> RecordingMap:
        return RecordingMap(dict(self), self.log)


def _recording(imp: Imp) -> tuple[list[Any], list[Any], list[Any], list[Any]]:
    """Swap every delegator set, the accounts map and the DRep map for recording ones."""
    set_log: list[Any] = []
    drep_set_log: list[Any] = []
    acct_log: list[Any] = []
    drep_log: list[Any] = []
    cs = imp.cert_state
    pools = {
        k: dataclasses.replace(
            v, sps_delegators=RecordingSet(frozenset(v.sps_delegators), set_log)
        )
        for k, v in cs.pstate.ps_stake_pools.items()
    }
    dreps = RecordingMap(
        {
            k: dataclasses.replace(
                v, drep_delegs=RecordingSet(frozenset(v.drep_delegs), drep_set_log)
            )
            for k, v in cs.vstate.vs_dreps.items()
        },
        drep_log,
    )
    accounts = ConwayAccounts(RecordingMap(dict(cs.dstate.ds_accounts.accounts_map), acct_log))
    cs = dataclasses.replace(
        cs,
        conway_cert_p_state=dataclasses.replace(cs.pstate, ps_stake_pools=pools),
        conway_cert_v_state=dataclasses.replace(cs.vstate, vs_dreps=dreps),
        conway_cert_d_state=dataclasses.replace(cs.dstate, ds_accounts=accounts),
    )
    imp.set_cert_state(cs)
    return set_log, drep_set_log, acct_log, drep_log


def _many_delegators(imp: Imp, pool: KeyHash, drep: Any, n: int) -> list[Any]:
    creds = [imp.fresh_cred() for _ in range(n)]
    imp.submit(
        *(
            ConwayRegDelegCert(
                c, DelegStakeVote(pool, DRepKeyHash(credential_hash(drep))), KEY_DEPOSIT
            )
            for c in creds
        )
    )
    return creds


@pytest.mark.parametrize("pv", [9, 10, 11])
def test_delegator_sets_take_point_updates(pv: int) -> None:
    """Every ``Set.insert`` / ``Set.delete`` on a delegator set is one ``with_delta`` element.

    ``Map.adjust (spsDelegatorsL %~ Set.insert cred)`` (Deleg.hs:346), ``drepDelegsL %~
    Set.insert`` (Deleg.hs:368), and the removals through ``unDelegReDelegStakePool`` /
    ``unDelegReDelegDRep`` (Deleg.hs:280-281, 347, 373; State/VState.hs:120-143). The test
    fails if a rule rebuilds a whole set (it would come back a ``frozenset``, or log more).
    """
    imp = Imp(pv)
    p1, p2 = imp.fresh_key_hash(), imp.fresh_key_hash()
    imp.register_pool(p1)
    imp.register_pool(p2)
    d1, d2 = imp.register_drep(), imp.register_drep()
    others = _many_delegators(imp, p1, d1, 5)
    set_log, drep_set_log, acct_log, _ = _recording(imp)

    cred = imp.fresh_cred()
    imp.submit(
        ConwayRegDelegCert(cred, DelegStakeVote(p1, DRepKeyHash(credential_hash(d1))), KEY_DEPOSIT)
    )
    assert set_log == [{cred: True}]
    assert drep_set_log == [{cred: True}]
    # ``registerConwayAccount`` (Map.insert), then ``adjustAccountState`` for the stake
    # and for the vote (Map.adjust, Deleg.hs:341-380): three single-key writes.
    assert [list(d) for d in acct_log] == [[cred]] * 3
    assert acct_log[-1] == {cred: imp.accounts[cred]}

    set_log.clear(), drep_set_log.clear(), acct_log.clear()
    imp.submit(ConwayDelegCert(cred, DelegStakeVote(p2, DRepKeyHash(credential_hash(d2)))))
    # One element per set: out of p1 and into p2, out of d1 (not in bootstrap) and into d2.
    assert sorted(map(list, set_log), key=repr) == sorted([[cred], [cred]], key=repr)
    assert {False, True} == {v for d in set_log for v in d.values()}
    assert all(len(d) == 1 for d in set_log + drep_set_log)
    assert len(drep_set_log) == (1 if pv == 9 else 2)
    assert all(len(d) == 1 for d in acct_log)

    set_log.clear(), drep_set_log.clear(), acct_log.clear()
    imp.submit(ConwayUnRegCert(cred, KEY_DEPOSIT))
    assert set_log == [{cred: False}]
    assert drep_set_log == [{cred: False}]
    assert acct_log == [{cred: None}]

    for pool in (p1, p2):
        assert isinstance(imp.pstate.ps_stake_pools[pool].sps_delegators, RecordingSet)
    for drep in (d1, d2):
        assert isinstance(imp.dreps[drep].drep_delegs, RecordingSet)
    assert imp.pool_delegs(p1) == set(others)
    # In bootstrap d1 keeps the stale reverse delegation (#4772, Deleg.hs:362-370).
    assert imp.drep_delegs(d1) == set(others) | ({cred} if pv == 9 else set())
    assert imp.pool_delegs(p2) == frozenset()


def test_redelegating_to_the_same_pool_and_drep_writes_no_set() -> None:
    """``unDelegReDelegStakePool`` / ``unDelegReDelegDRep`` are the identity for the same
    delegatee (CertState.hs:287-305, VState.hs:120-143): no row changes.
    """
    imp = Imp(10)
    pool = imp.fresh_key_hash()
    imp.register_pool(pool)
    drep = imp.register_drep()
    cred = imp.fresh_cred()
    imp.submit(
        ConwayRegDelegCert(
            cred, DelegStakeVote(pool, DRepKeyHash(credential_hash(drep))), KEY_DEPOSIT
        )
    )
    set_log, drep_set_log, acct_log, _ = _recording(imp)
    imp.submit(ConwayDelegCert(cred, DelegStakeVote(pool, DRepKeyHash(credential_hash(drep)))))
    assert set_log == [] and drep_set_log == []
    assert len(acct_log) == 2 and all(list(d) == [cred] for d in acct_log)
