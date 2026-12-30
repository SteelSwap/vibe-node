"""Conway LEDGER (M7.4.21): the Imp ``LedgerSpec`` transcribed, and the rule's own checks.

Transcribed from cardano-ledger 8af7a3a9,
eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/LedgerSpec.hs (``LS`` below), on
the real devnet mempool state with signed transactions (:mod:`._imp`). The rule is
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Ledger.hs
(``L``): ``conwayLedgerTransitionTRC`` (L:335-451).
"""

from __future__ import annotations

import dataclasses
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
def test_tx_ref_scripts_size_too_big(pv: int) -> None:
    """LS:36-57: reference inputs whose scripts sum past ``maxRefScriptSizePerTx`` fail
    with ``ConwayTxRefScriptsSizeTooBig (Mismatch (size * n) maxRefScriptSizePerTx)``.

    Imp's script is a Plutus V3 one; the check reads only the scripts' original sizes,
    so a large native script is used. A native reference script provides no Plutus
    script, so UTXOS evaluates none.
    """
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
    """LS:87-113: the withdrawing key is not delegated at all (``kh``), so the check fails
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
    """LS:114-133 (``disableInConformanceIt``; Haskell runs it): the refund is the deposit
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
    """LS:164-185 (``disableInConformanceIt``; Haskell runs it)."""
    imp = TxImp(pv)
    drep, k = setup_single_drep(imp)
    imp.set_balance(k.credential(), 5_000_000)
    imp.set_drep_expiry(drep.credential(), imp.epoch - 1)
    imp.submit(withdraw(imp, k, imp.balance(k.credential())))


#: ``alwaysSucceedsNoDatum SPlutusV3``'s stand-in: ``(program 1.1.0 (lam ctx (con unit
#: ())))`` flattened and CBOR-wrapped (the always-succeed V3 script of
#: tests/plutus/ledger/phase2_cases.py; PlutusTx's bytes are not in the vendor tree).
ALWAYS_SUCCEEDS_V3 = bytes.fromhex("450101002499")
SCRIPT_EX_UNITS = [2_000_000, 1_000_000_000]
CERTIFYING, REWARDING = 2, 3  # conway.cddl ``redeemer_tag``


def v3_script_tx(imp: TxImp, script: bytes, purposes: list[tuple[int, int]], **body: Any) -> bytes:
    """``fixupTx`` for a transaction that runs a Plutus V3 script: the script in the
    witnesses (key 7), one redeemer (``0``, ``SCRIPT_EX_UNITS``) per ``(tag, index)``, a
    collateral input and the script integrity hash (``hashScriptIntegrity``: the
    redeemers' bytes, no datums, the V3 language view), then :meth:`TxImp.tx`.
    """
    from vibe.cardano.ledger.core.plutus.cost_models import encode_lang_views, get_language_view
    from vibe.cardano.ledger.core.plutus.language import Language

    from ._imp import cset, h32

    redeemers = {(tag, ix): [0, SCRIPT_EX_UNITS] for tag, ix in sorted(purposes)}
    pp = imp.pparams
    view = get_language_view(
        int(pp.cpp_protocol_version.major), pp.cpp_cost_models, Language.PlutusV3
    )
    integrity = h32(cbor2.dumps(redeemers) + encode_lang_views([view]))
    coll = imp.fresh_funded_tx_in()
    return imp.tx(
        k11=integrity,
        k13=cset([[bytes(coll.transaction_id), coll.index]]),
        witnesses={5: redeemers, 7: [script]},
        **body,
    )


def test_withdraw_from_delegated_and_non_delegated_staking_script() -> None:
    """LS:187-202: a Plutus V3 ``alwaysSucceedsNoDatum`` staking script is registered,
    delegated to ``DRepAlwaysAbstain``, and withdraws its balance, then zero; each
    transaction runs the script (its ``RegDepositTxCert``, ``DelegTxCert`` and withdrawal
    need its witness) and is accepted.

    ``modifyPParams $ ppGovActionLifetimeL .~ EpochInterval 2`` only shortens
    ``submitAndExpireProposalToMakeReward``, whose reward balance is written
    (:meth:`TxImp.set_balance`, as in the other withdrawal cases here).
    """
    from vibe.cardano.ledger.core.credential import script_hash_obj

    from ._imp import FEE, FUND, h28

    imp = TxImp()
    script_hash = h28(b"\x03" + ALWAYS_SUCCEEDS_V3)  # hashScript: the language tag, the bytes
    cred = [1, script_hash]
    reward_account = b"\xf0" + script_hash  # a testnet script reward address
    # registerStakeCredential cred
    imp.submit(
        v3_script_tx(
            imp, ALWAYS_SUCCEEDS_V3, [(CERTIFYING, 0)], k4=[[7, cred, DEPOSIT]], deposits=DEPOSIT
        )
    )
    # delegateToDRep cred (Coin 1_000_000) DRepAlwaysAbstain: an output to a fresh payment
    # key staked by the script, and the vote delegation.
    stake = 1_000_000
    staked = b"\x20" + imp.fresh_key().key_hash + script_hash  # base address, script stake
    imp.submit(
        v3_script_tx(
            imp,
            ALWAYS_SUCCEEDS_V3,
            [(CERTIFYING, 0)],
            k1=[[imp.address, FUND - FEE - stake], [staked, stake]],
            k4=[[9, cred, ALWAYS_ABSTAIN]],
        )
    )
    # submitAndExpireProposalToMakeReward cred; balance <- getBalance cred
    credential = script_hash_obj(script_hash)
    imp.set_balance(credential, 5_000_000)
    balance = imp.balance(credential)
    for amount in (balance, 0):
        imp.submit(
            v3_script_tx(imp, ALWAYS_SUCCEEDS_V3, [(REWARDING, 0)], k5={reward_account: amount})
        )
    assert imp.balance(credential) == 0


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


def _native_ref_output(imp: TxImp, size: int) -> Any:
    """A planted output whose native reference script is exactly ``size`` bytes: a
    ``script_any`` of ``script_pubkey`` clauses (32 bytes each) padded with
    ``invalid_before`` clauses of 3, 4 or 5 bytes (``[4, 0]``, ``[4, 24]``, ``[4, 256]``).
    """
    n, r = divmod(size - 5, 32)  # [2, list] with a 3-byte list header (256+ clauses)
    if r in (1, 2):
        n, r = n - 1, r + 32
    pads = []
    while r:
        w = 5 if r >= 8 or r == 5 else r if r in (3, 4) else 3
        pads.append([4, {3: 0, 4: 24, 5: 256}[w]])
        r -= w
    script = cbor2.dumps([2, [[0, i.to_bytes(28, "big")] for i in range(1, n + 1)] + pads])
    assert len(script) == size
    return imp.add_output(
        {0: imp.address, 1: 50_000_000, 3: cbor2.CBORTag(24, b"\x82\x00" + script)}
    )


def test_ref_script_size_boundary() -> None:
    """``validateRefScriptSize`` (L:467-481) is ``total <= maxRefScriptSizePerTx``: exactly
    204,800 bytes passes, 204,801 fails with ``Mismatch 204801 204800``.

    In Haskell's mempool a transaction over the limit never reaches ``applyTx``:
    consensus's ``txMeasure`` refuses it first (the gate corpus freezes ``ref_size_over_by_one``
    at ``txMeasurePhase2``, which is M7.8.9's); LEDGER's own check is what refuses it
    inside a block (LEDGERS under BBODY, whose default is ``conway_ledgers()`` since
    m7.4.25), so the boundary is pinned here. The block itself is M7.0.11g's
    ``tx_refs_at_limit`` and ``tx_refs_over_by_one``, judged by the pinned e7
    ``apply_block`` at PV 10 and 11 (``test_block_only_cases.py``).
    """
    imp = TxImp()
    a = _native_ref_output(imp, 110_021)
    at = _native_ref_output(imp, MAX_REF_SCRIPT_SIZE_PER_TX - 110_021)
    over = _native_ref_output(imp, MAX_REF_SCRIPT_SIZE_PER_TX - 110_021 + 1)
    imp.submit_failing(
        imp.tx(k18=[a, over], fee=200_000_000),
        [
            ConwayTxRefScriptsSizeTooBig(
                supplied=MAX_REF_SCRIPT_SIZE_PER_TX + 1, expected=MAX_REF_SCRIPT_SIZE_PER_TX
            )
        ],
    )
    imp.submit(imp.tx(k18=[a, at], fee=200_000_000))


def test_ledger_checks_fail_in_haskell_order() -> None:
    """L:379-398: ``validateTreasuryValue`` before ``validateRefScriptSize`` before
    ``validateWithdrawalsDelegated`` before ``testIncompleteAndMissingWithdrawals``, all
    ``runTest`` (every failure kept), then CERTS, GOV and UTXOW (whose failures follow).

    The mempool cannot show the first two together (consensus's ``txMeasure`` refuses a
    transaction over the reference-script limit before ``applyTx``); a block can (BBODY
    runs ``conway_ledgers()`` since m7.4.25). That block is M7.0.11g's ``x2_control_valid``,
    judged by the pinned e7 ``apply_block`` (``test_block_only_cases.py``): Haskell's
    ``BlockTransitionError`` there lists the GOV, CERTS and these four failures last
    first, and vibe's block path gives the same list.
    """
    from vibe.cardano.ledger.core.address import AccountAddress, AccountId
    from vibe.cardano.ledger.core.base_types import Network

    imp = TxImp()
    actual = imp.env.ledger_account.cas_treasury.un_coin
    a = _native_ref_output(imp, 110_021)
    over = _native_ref_output(imp, MAX_REF_SCRIPT_SIZE_PER_TX - 110_021 + 1)
    ghost = imp.fresh_key()
    cbor = imp.tx(
        k18=[a, over],
        k21=actual + 1,
        k5={ghost.reward_address(): 0},
        signers=[ghost],
        fee=200_000_000,
    )
    gacct = AccountAddress(Network.TESTNET, AccountId(ghost.credential()))
    imp.submit_failing(
        cbor,
        [
            ConwayTreasuryValueMismatch(supplied=Coin(actual + 1), expected=Coin(actual)),
            ConwayTxRefScriptsSizeTooBig(
                supplied=MAX_REF_SCRIPT_SIZE_PER_TX + 1, expected=MAX_REF_SCRIPT_SIZE_PER_TX
            ),
            ConwayWdrlNotDelegatedToDRep((KeyHash(ghost.key_hash),)),
            ConwayWithdrawalsMissingAccounts({gacct: 0}),
        ],
    )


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


def test_drep_expiries_are_updated_before_certs() -> None:
    """L:399-403: before CERTS, ``updateDormantDRepExpiries`` (a transaction with a
    proposal: every DRep's expiry moves on by ``vsNumDormantEpochs``, which drops to 0)
    then ``updateVotingDRepExpiries`` (each voting DRep's expiry becomes
    ``computeDRepExpiry drepActivity curEpoch numDormantEpochs``), Conway
    Rules/Certs.hs:236-271 and Rules/GovCert.hs:294-307.

    The gate corpus freezes Haskell's post-``applyTx`` states, but its seeded DRep
    already sits at ``computeDRepExpiry``; here the expiries are moved off it first.
    """
    from .test_mempool import _propose, _register_account

    imp = TxImp()
    drep, _ = setup_single_drep(imp)
    gov_action_id = _propose(imp, [6], _register_account(imp))  # info_action = (6)
    activity = imp.pparams.cpp_d_rep_activity.un_epoch_interval
    vs = imp.cert_state.vstate
    assert vs.vs_num_dormant_epochs == 0  # the proposal reset it

    def set_dormant(n: int) -> None:
        cs = imp.cert_state
        v = dataclasses.replace(cs.vstate, vs_num_dormant_epochs=n)
        imp.set_cert_state(dataclasses.replace(cs, conway_cert_v_state=v))

    # A vote: the voter's expiry is recomputed with the dormant epochs subtracted.
    imp.set_drep_expiry(drep.credential(), imp.epoch + 5)
    set_dormant(3)
    imp.submit(imp.tx(k19={(2, drep.key_hash): {tuple(gov_action_id): [1, None]}}, signers=[drep]))
    assert (
        imp.cert_state.vstate.vs_dreps[drep.credential()].drep_expiry == imp.epoch + activity - 3
    )
    assert imp.cert_state.vstate.vs_num_dormant_epochs == 3  # no proposal: unchanged

    # A proposal: every unexpired DRep's expiry gains the dormant epochs, which reset.
    imp.set_drep_expiry(drep.credential(), imp.epoch + 5)
    _propose(imp, [6], _register_account(imp))
    assert imp.cert_state.vstate.vs_dreps[drep.credential()].drep_expiry == imp.epoch + 5 + 3
    assert imp.cert_state.vstate.vs_num_dormant_epochs == 0


def test_withdrawal_failure_maps_are_in_haskell_order() -> None:
    """The ``Map AccountAddress`` of ``ConwayWithdrawalsMissingAccounts`` (tag 8) is written in
    Haskell's derived ``Ord AccountAddress``: ``Testnet`` before ``Mainnet``
    (cardano-ledger-core Address.hs:183-191), then every ``ScriptHashObj`` before every
    ``KeyHashObj`` (Credential.hs:98-101): not in the order of the serialised reward
    accounts, where a key account (``0xe0``) sorts before a script account (``0xf0``).
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder
    from vibe.cardano.ledger.core.address import AccountAddress, AccountId
    from vibe.cardano.ledger.core.base_types import Network
    from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj

    key = AccountAddress(Network.TESTNET, AccountId(key_hash_obj(b"\x01" * 28)))
    script = AccountAddress(Network.TESTNET, AccountId(script_hash_obj(b"\x02" * 28)))
    main = AccountAddress(Network.MAINNET, AccountId(script_hash_obj(b"\x00" * 28)))
    e = Encoder(Version(9))
    ConwayWithdrawalsMissingAccounts({key: 1, main: 3, script: 2}).enc_cbor(e)
    assert cbor2.loads(e.result()) == [
        8,
        {b"\xf0" + b"\x02" * 28: 2, b"\xe0" + b"\x01" * 28: 1, b"\xf1" + b"\x00" * 28: 3},
    ]
    assert e.result().index(b"\xf0" + b"\x02" * 28) < e.result().index(b"\xe0" + b"\x01" * 28)
    assert e.result().index(b"\xe0" + b"\x01" * 28) < e.result().index(b"\xf1" + b"\x00" * 28)
