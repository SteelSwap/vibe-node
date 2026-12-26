"""Conway LEDGER (M7.4.21): the Imp ``LedgerSpec`` transcribed, and the rule's own checks.

Transcribed from cardano-ledger 8af7a3a9,
eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/LedgerSpec.hs (``LS`` below), on
the real devnet mempool state with signed transactions (:mod:`._imp`). The rule is
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Ledger.hs
(``L``): ``conwayLedgerTransitionTRC`` (L:335-451).
"""

from __future__ import annotations

from typing import Any

import cbor2
import pytest

from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.eras.conway.pparams import MAX_REF_SCRIPT_SIZE_PER_TX
from vibe.cardano.ledger.eras.conway.rules.ledger import (
    ConwayIncompleteWithdrawals,
    ConwayTreasuryValueMismatch,
    ConwayTxRefScriptsSizeTooBig,
    ConwayWdrlNotDelegatedToDRep,
    ConwayWithdrawalsMissingAccounts,
)

from ._imp import Key, TxImp

DEPOSIT = 400_000  # the devnet's keyDeposit
DREP_DEPOSIT = 1_000_000

# Conway CDDL certificates (conway.cddl ``certificate``) and DReps (``drep``).
ALWAYS_ABSTAIN = [2]


def reg_cert(k: Key, deposit: int) -> list[Any]:
    return [7, k.cred(), deposit]


def unreg_cert(k: Key, refund: int) -> list[Any]:
    return [8, k.cred(), refund]


def vote_deleg_cert(k: Key, drep: list[Any]) -> list[Any]:
    return [9, k.cred(), drep]


def reg_drep_cert(k: Key, deposit: int) -> list[Any]:
    return [16, k.cred(), deposit, None]


def unreg_drep_cert(k: Key, refund: int) -> list[Any]:
    return [17, k.cred(), refund]


def drep_key(k: Key) -> list[Any]:
    return [0, k.key_hash]


def register_stake_credential(imp: TxImp, k: Key) -> None:
    """``registerStakeCredential``: a ``RegDepositTxCert`` with the key deposit (witnessed:
    Conway's ``getVKeyWitnessConwayTxCert`` asks for the credential of a registration with
    a deposit).
    """
    imp.submit(
        imp.tx(
            k4=[reg_cert(k, DEPOSIT)],
            signers=[k],
            deposits=DEPOSIT,
        )
    )


def delegate_to_drep(imp: TxImp, k: Key, drep: list[Any]) -> None:
    """``delegateToDRep``: a ``DelegTxCert (DelegVote drep)``, witnessed by the stake key."""
    imp.submit(imp.tx(k4=[vote_deleg_cert(k, drep)], signers=[k]))


def setup_single_drep(imp: TxImp) -> tuple[Key, Key]:
    """``setupSingleDRep``: a registered DRep and a registered credential delegated to it."""
    drep, delegator = imp.fresh_key(), imp.fresh_key()
    imp.submit(
        imp.tx(
            k4=[reg_drep_cert(drep, DREP_DEPOSIT)],
            signers=[drep],
            deposits=DREP_DEPOSIT,
        )
    )
    register_stake_credential(imp, delegator)
    delegate_to_drep(imp, delegator, drep_key(drep))
    return drep, delegator


def withdraw(imp: TxImp, k: Key, amount: int, **kw: object) -> bytes:
    return imp.tx(k5={k.reward_address(): amount}, signers=[k], **kw)


def _bootstrap(pv: int) -> bool:
    return pv < 10  # hardforkConwayBootstrapPhase (Conway/Era.hs:257)


PVS = (9, 10, 11)


@pytest.mark.parametrize("pv", PVS)
def test_tx_ref_scripts_size_too_big(pv: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """LS:36-57: reference inputs whose scripts sum past ``maxRefScriptSizePerTx`` fail
    with ``ConwayTxRefScriptsSizeTooBig (Mismatch (size * n) maxRefScriptSizePerTx)``.

    Imp's script is a Plutus V3 one; vibe evaluates no Plutus here (m7.4.9b), and the
    check reads only the scripts' original sizes, so a large native script is used. The
    phase-2 seam (m7.4.9a) stops at any reference script, so it is told that these
    native ones provide no Plutus script, which is true.
    """
    from vibe.cardano.ledger.eras.alonzo.plutus import evaluate

    monkeypatch.setattr(evaluate, "provides_plutus_scripts", lambda tx, utxo: False)
    imp = TxImp(pv)
    # ``script_all`` of 2000 ``script_pubkey``s (conway.cddl ``native_script``)
    script = cbor2.dumps([1, [[0, i.to_bytes(28, "big")] for i in range(1, 2001)]])
    size = len(script)  # ``originalBytesSize`` of a Timelock
    n = MAX_REF_SCRIPT_SIZE_PER_TX // size + 1
    # script_ref = #6.24(bytes .cbor [0, native_script])
    out = {0: imp.address, 1: 50_000_000, 3: cbor2.CBORTag(24, b"\x82\x00" + script)}
    refs = [imp.add_output(out) for _ in range(n)]
    cbor = imp.tx(k18=refs, fee=200_000_000)
    imp.submit_failing(
        cbor,
        [ConwayTxRefScriptsSizeTooBig(supplied=size * n, expected=MAX_REF_SCRIPT_SIZE_PER_TX)],
    )
    # One fewer reference script is within the limit.
    imp.submit(imp.tx(k18=refs[:-1], fee=200_000_000))


@pytest.mark.parametrize("pv", PVS)
def test_withdraw_from_delegated_and_non_delegated_staking_key(pv: int) -> None:
    """LS:59-85. In the bootstrap phase the DRep check does not apply."""
    imp = TxImp(pv)
    k = imp.fresh_key()
    register_stake_credential(imp, k)
    imp.set_balance(k.credential(), 5_000_000)
    balance = imp.balance(k.credential())
    tx = withdraw(imp, k, balance)
    check = not _bootstrap(pv)
    if check:
        imp.submit_failing(tx, [ConwayWdrlNotDelegatedToDRep((KeyHash(k.key_hash),))])
    else:
        imp.submit(tx)
    delegate_to_drep(imp, k, ALWAYS_ABSTAIN)
    imp.submit(withdraw(imp, k, balance if check else 0))
    assert imp.balance(k.credential()) == 0


@pytest.mark.parametrize("pv", PVS)
def test_withdraw_from_a_key_delegated_to_an_unregistered_drep(pv: int) -> None:
    """LS:87-117: the withdrawing key is not delegated at all (``kh``), so the check fails
    outside the bootstrap phase.
    """
    imp = TxImp(pv)
    k = imp.fresh_key()
    register_stake_credential(imp, k)
    imp.set_balance(k.credential(), 5_000_000)
    balance = imp.balance(k.credential())
    drep, _ = setup_single_drep(imp)
    imp.submit(
        imp.tx(
            k4=[unreg_drep_cert(drep, DREP_DEPOSIT)],
            signers=[drep],
            refunds=DREP_DEPOSIT,
        )
    )
    assert drep.credential() not in imp.cert_state.vstate.vs_dreps  # expectDRepNotRegistered
    tx = withdraw(imp, k, balance)
    if not _bootstrap(pv):
        imp.submit_failing(tx, [ConwayWdrlNotDelegatedToDRep((KeyHash(k.key_hash),))])
    else:
        imp.submit(tx)
        assert imp.balance(k.credential()) == 0


@pytest.mark.parametrize("pv", PVS)
def test_withdraw_and_unregister_staking_credential_in_the_same_transaction(pv: int) -> None:
    """LS:119-133 (``disableInConformanceIt``; Haskell runs it): the refund is the deposit
    paid, not the new ``keyDeposit``; the withdrawal is checked on the accounts before
    CERTS.
    """
    imp = TxImp(pv)
    _, k = setup_single_drep(imp)
    imp.set_pparams(cpp_key_deposit=type(imp.pparams.cpp_key_deposit)(DEPOSIT + 123))
    imp.set_balance(k.credential(), 7_000_000)
    balance = imp.balance(k.credential())
    imp.submit(
        withdraw(
            imp,
            k,
            balance,
            k4=[unreg_cert(k, DEPOSIT)],
            refunds=DEPOSIT,
        )
    )
    assert k.credential() not in imp.cert_state.dstate.ds_accounts.accounts_map


@pytest.mark.parametrize("pv", PVS)
def test_withdraw_from_a_key_delegated_to_an_expired_drep(pv: int) -> None:
    """LS:135-163: the DRep expired before the delegation; the withdrawal still goes
    through (the check asks only for a DRep delegation).
    """
    imp = TxImp(pv)
    k = imp.fresh_key()
    register_stake_credential(imp, k)
    imp.set_balance(k.credential(), 5_000_000)
    balance = imp.balance(k.credential())
    drep, _ = setup_single_drep(imp)
    imp.set_drep_expiry(drep.credential(), imp.epoch - 1)
    delegate_to_drep(imp, k, drep_key(drep))
    imp.submit(withdraw(imp, k, balance))


@pytest.mark.parametrize("pv", PVS)
def test_withdraw_from_a_key_delegated_to_a_drep_that_expired_after_delegation(pv: int) -> None:
    """LS:165-185 (``disableInConformanceIt``; Haskell runs it)."""
    imp = TxImp(pv)
    drep, k = setup_single_drep(imp)
    imp.set_balance(k.credential(), 5_000_000)
    imp.set_drep_expiry(drep.credential(), imp.epoch - 1)
    imp.submit(withdraw(imp, k, imp.balance(k.credential())))


@pytest.mark.xfail(
    strict=True,
    raises=NotImplementedError,
    reason="m7.4.9b (UTXOS phase 2): the Plutus V3 staking script must be run",
)
def test_withdraw_from_delegated_and_non_delegated_staking_script() -> None:
    """LS:187-202: a Plutus V3 ``alwaysSucceeds`` staking script is registered (its
    ``RegDepositTxCert`` needs the script run), delegated, and withdraws its balance.
    vibe's phase-2 seam stops at the first transaction that provides a Plutus script
    (``NotImplementedError("m7.4.9b")``); module 4.9b runs it. The script bytes are a
    stand-in: nothing evaluates them before 4.9b.
    """
    from ._imp import h28

    imp = TxImp()
    script = bytes.fromhex("450101002499")
    script_hash = h28(b"\x03" + script)  # hashScript: the language tag, then the bytes
    imp.submit(
        imp.tx(
            k4=[[7, [1, script_hash], DEPOSIT]],
            deposits=DEPOSIT,
            witnesses={7: [script]},  # plutus_v3_script
        )
    )


# -- the rule's own checks, outside the Imp spec -----------------------------------------


def test_treasury_value_mismatch() -> None:
    """``validateTreasuryValue`` (L:453-465): a stated ``currentTreasuryValue`` must be the
    env's treasury; ``[5, expected, supplied]``.
    """
    imp = TxImp()
    actual = imp.env.ledger_account.cas_treasury.un_coin
    imp.submit_failing(
        imp.tx(k21=actual + 1),
        [ConwayTreasuryValueMismatch(supplied=Coin(actual + 1), expected=Coin(actual))],
    )
    imp.submit(imp.tx(k21=actual))


def test_withdrawals_missing_and_incomplete() -> None:
    """``testIncompleteAndMissingWithdrawals`` (Shelley Rules/Ledger.hs:356-374): a missing
    account (tag 8) before an incomplete withdrawal (tag 9). A missing account has no DRep
    delegation either, so ``validateWithdrawalsDelegated`` (L:483-498, run first at L:394)
    reports its key hash too.
    """
    from vibe.cardano.ledger.core.address import AccountAddress, AccountId
    from vibe.cardano.ledger.core.base_types import Mismatch, Network

    imp = TxImp()
    k, ghost = imp.fresh_key(), imp.fresh_key()
    register_stake_credential(imp, k)
    delegate_to_drep(imp, k, ALWAYS_ABSTAIN)
    imp.set_balance(k.credential(), 5_000_000)
    cbor = imp.tx(
        k5={k.reward_address(): 4_000_000, ghost.reward_address(): 1},
        signers=[k, ghost],
    )
    acct = AccountAddress(Network.TESTNET, AccountId(k.credential()))
    gacct = AccountAddress(Network.TESTNET, AccountId(ghost.credential()))
    imp.submit_failing(
        cbor,
        [
            ConwayWdrlNotDelegatedToDRep((KeyHash(ghost.key_hash),)),
            ConwayWithdrawalsMissingAccounts({gacct: 1}),
            ConwayIncompleteWithdrawals({acct: Mismatch(Coin(4_000_000), Coin(5_000_000))}),
        ],
    )
