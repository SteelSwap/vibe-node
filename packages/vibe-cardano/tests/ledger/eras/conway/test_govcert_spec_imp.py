"""Transcription of the Conway Imp ``GovCertSpec`` and ``CertsSpec`` (M7.4.11), at PV 9-11.

Sources: cardano-ledger 8af7a3a9,
eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/GovCertSpec.hs (``GovCertSpec.hs``,
14 ``it`` cases) and Imp/CertsSpec.hs (``CertsSpec.hs``, 3 cases). Imp runs each at every
Conway version (``withImpInitEachEraVersion``, Shelley ImpTest.hs:743-753), so each case
here is parametrised over PV 9 (bootstrap), 10 and 11. The harness is ``_certs.py``: the
transaction goes through the test-only MEMPOOL and LEDGER stand-ins around vibe's CERTS
and GOV, so withdrawal failures are LEDGER's and come in ``ApplyTxError`` order.

An ``UpdateCommittee`` proposal is put in the proposals as GOV would leave it
(``submitUpdateCommittee``; GOV's own checks of the proposal are M7.4.12's and its Imp
transcription). A reward is set as a balance (``submitAndExpireProposalToMakeReward``
needs the epoch boundary's proposal expiry, M7.4.17).

Transcribed: 15 of the 17 cases here, 2 of them in part; the other two and the vote half
of a third run through GOV, GOVCERT and EPOCH in ``test_govcert_spec_votes_imp.py``:

* GovCertSpec "at protocol version 10, the vote is counted once the committee update is
  enacted" and "... the vote is discarded when the committee update is rejected"
  (GovCertSpec.hs:208-246): ``test_govcert_spec_votes_imp.py``.
* GovCertSpec "from protocol version 11, cannot vote until elected" (:247-263): the
  hot-key authorization of a proposed member is here; the vote failures
  (``UnelectedCommitteeVoters``, ``VotersDoNotExist``) are in
  ``test_govcert_spec_votes_imp.py``.
* CertsSpec "Withdrawing with the wrong network" (CertsSpec.hs:91-105), in part:
  ``ConwayWithdrawalsMissingAccounts`` is here; the whole list, UTXO's
  ``WrongNetworkWithdrawal`` first, through the real LEDGER rule, is M7.4.6's
  (rules/test_utxo_spec_imp.py::test_certs_spec_withdrawing_with_the_wrong_network).
"""

from __future__ import annotations

import dataclasses
from fractions import Fraction

import pytest

from vibe.cardano.core_types import Credential, TxId
from vibe.cardano.ledger.core.address import AccountAddress
from vibe.cardano.ledger.core.base_types import Mismatch, Network
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    GovActionId,
    ProposalProcedure,
    UpdateCommittee,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    GovActionState,
    empty_proposals,
    proposals_add_action,
)
from vibe.cardano.ledger.eras.conway.governance.state import Committee
from vibe.cardano.ledger.eras.conway.rules.deleg import StakeKeyHasNonZeroAccountBalanceDELEG
from vibe.cardano.ledger.eras.conway.rules.govcert import (
    ConwayCommitteeHasPreviouslyResigned,
    ConwayCommitteeIsUnknown,
    ConwayDRepAlreadyRegistered,
    ConwayDRepIncorrectDeposit,
    ConwayDRepIncorrectRefund,
    ConwayDRepNotRegistered,
)
from vibe.cardano.ledger.eras.conway.tx_cert import (
    ConwayAuthCommitteeHotKey,
    ConwayDelegCert,
    ConwayRegDRep,
    ConwayResignCommitteeColdKey,
    ConwayUnRegCert,
    ConwayUnRegDRep,
    ConwayUpdateDRep,
    DelegVote,
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
)
from vibe.tools.oracle.certs_standin import (
    ConwayIncompleteWithdrawals,
    ConwayWdrlNotDelegatedToDRep,
    ConwayWithdrawalsMissingAccounts,
)

from ._certs import KEY_DEPOSIT, DelegFailure, GovCertFailure, Imp

pytestmark = pytest.mark.unit

PVS = pytest.mark.parametrize("pv", [9, 10, 11])
POST_BOOTSTRAP = pytest.mark.parametrize("pv", [10, 11])
ANCHOR = Anchor("https://vibe.example/govcert", bytes(32))


def _gf(f: object) -> GovCertFailure:
    return GovCertFailure(f)


def _drep_deposit(imp: Imp, coin: int) -> None:
    """``modifyPParams $ ppDRepDepositL .~ Coin coin``."""
    imp.nes = _with_pparams(imp, cpp_d_rep_deposit=CompactCoin(coin))


def _with_pparams(imp: Imp, **fields: object):
    nes = imp.nes
    es = nes.nes_es
    us = es.es_l_state.ls_utxo_state
    gov = us.utxos_gov_state
    pp = dataclasses.replace(gov.cgs_cur_pparams, **fields)
    us2 = dataclasses.replace(us, utxos_gov_state=dataclasses.replace(gov, cgs_cur_pparams=pp))
    ls = dataclasses.replace(es.es_l_state, ls_utxo_state=us2)
    return dataclasses.replace(nes, nes_es=dataclasses.replace(es, es_l_state=ls))


def _initial_committee(imp: Imp, n: int = 2) -> list[Credential]:
    """The Imp genesis committee (``cgCommittee``) as the gov state's committee."""
    members = [imp.fresh_cred() for _ in range(n)]
    imp.committee = Committee({m: imp.epoch + 100 for m in members}, Fraction(1, 2))
    return members


def _register_initial_committee(imp: Imp) -> list[Credential]:
    """``registerInitialCommittee`` (Conway ImpTest.hs:380-387): one hot key each, in one
    transaction.
    """
    members = _initial_committee(imp)
    imp.submit(*(ConwayAuthCommitteeHotKey(m, imp.fresh_cred()) for m in members))
    return members


def _submit_update_committee(imp: Imp, *added: Credential) -> GovActionId:
    """``submitUpdateCommittee Nothing mempty [(member, term)] (1 %! 2)``: the action as
    GOV leaves it in the proposals (an ``UpdateCommittee`` from the committee root).
    """
    props = empty_proposals() if imp.proposals is None else imp.proposals
    gaid = GovActionId(TxId(bytes([len(props.p_props) + 1]) * 32), 0)
    action = UpdateCommittee(None, frozenset(), {c: imp.epoch + 20 for c in added}, Fraction(1, 2))
    proc = ProposalProcedure(123, imp.register_account_address(), action, ANCHOR)
    gas = GovActionState(gaid, {}, {}, {}, proc, imp.epoch, imp.epoch + 30)
    new = proposals_add_action(gas, props)
    assert new is not None
    imp.proposals = new
    return gaid


# -- GovCertSpec --------------------------------------------------------------------------


@POST_BOOTSTRAP
def test_resigning_proposed_cc_key(pv: int) -> None:
    """GovCertSpec.hs:35-46. In bootstrap the proposal is GOV's failure
    (``DisallowedProposalDuringBootstrap``) and the case stops there.
    """
    imp = Imp(pv)
    cold = imp.fresh_cred()
    _submit_update_committee(imp, cold)
    imp.submit(ConwayResignCommitteeColdKey(cold, None))


@PVS
def test_registering_and_unregistering_a_drep(pv: int) -> None:
    """GovCertSpec.hs:48-59."""
    imp = Imp(pv)
    _drep_deposit(imp, 100)
    drep = imp.fresh_cred()
    imp.submit(ConwayRegDRep(drep, 100, None))
    assert imp.dreps[drep].drep_deposit == CompactCoin(100)
    imp.submit(ConwayUnRegDRep(drep, 100))
    assert drep not in imp.dreps


@PVS
def test_resigning_a_non_cc_key(pv: int) -> None:
    """GovCertSpec.hs:60-67."""
    imp = Imp(pv)
    some = imp.fresh_cred()
    imp.submit_failing(
        [ConwayResignCommitteeColdKey(some, None)], [_gf(ConwayCommitteeIsUnknown(some))]
    )


@PVS
def test_re_registering_a_cc_hot_key(pv: int) -> None:
    """GovCertSpec.hs:68-77: ten new hot keys for each member, each accepted."""
    imp = Imp(pv)
    for cold in _register_initial_committee(imp):
        for _ in range(10):
            hot = imp.fresh_cred()
            imp.submit(ConwayAuthCommitteeHotKey(cold, hot))
            creds = imp.cert_state.vstate.vs_committee_state.cs_committee_creds
            assert creds[cold].hot_credential == hot


@PVS
def test_invalid_deposit_with_drep_registration(pv: int) -> None:
    """GovCertSpec.hs:80-97."""
    imp = Imp(pv)
    _drep_deposit(imp, 100)
    drep = imp.fresh_cred()
    imp.submit_failing(
        [ConwayRegDRep(drep, 110, None)],
        [_gf(ConwayDRepIncorrectDeposit(Mismatch(Coin(110), Coin(100))))],
    )


@PVS
def test_invalid_refund_with_drep_deregistration(pv: int) -> None:
    """GovCertSpec.hs:98-121."""
    imp = Imp(pv)
    _drep_deposit(imp, 100)
    drep = imp.fresh_cred()
    imp.submit(ConwayRegDRep(drep, 100, None))
    imp.submit_failing(
        [ConwayUnRegDRep(drep, 110)],
        [_gf(ConwayDRepIncorrectRefund(Mismatch(Coin(110), Coin(100))))],
    )


@PVS
def test_drep_already_registered(pv: int) -> None:
    """GovCertSpec.hs:122-136."""
    imp = Imp(pv)
    _drep_deposit(imp, 100)
    drep = imp.fresh_cred()
    reg = ConwayRegDRep(drep, 100, None)
    imp.submit(reg)
    imp.submit_failing([reg], [_gf(ConwayDRepAlreadyRegistered(drep))])


@PVS
def test_unregistering_a_nonexistent_drep(pv: int) -> None:
    """GovCertSpec.hs:137-146."""
    imp = Imp(pv)
    _drep_deposit(imp, 100)
    drep = imp.fresh_cred()
    imp.submit_failing([ConwayUnRegDRep(drep, 100)], [_gf(ConwayDRepNotRegistered(drep))])


@PVS
def test_registering_a_resigned_cc_member_hotkey(pv: int) -> None:
    """GovCertSpec.hs:147-165."""
    imp = Imp(pv)
    for cold in _register_initial_committee(imp):
        auth = ConwayAuthCommitteeHotKey(cold, imp.fresh_cred())
        imp.submit(auth)
        imp.submit(ConwayResignCommitteeColdKey(cold, None))
        imp.submit_failing([auth], [_gf(ConwayCommitteeHasPreviouslyResigned(cold))])


@PVS
def test_resigning_a_nonexistent_cc_member_hotkey(pv: int) -> None:
    """GovCertSpec.hs:166-176."""
    imp = Imp(pv)
    _register_initial_committee(imp)
    cold = imp.fresh_cred()
    imp.submit_failing(
        [ConwayResignCommitteeColdKey(cold, None)], [_gf(ConwayCommitteeIsUnknown(cold))]
    )


@POST_BOOTSTRAP
def test_potential_member_can_authorize_but_unknown_cannot(pv: int) -> None:
    """GovCertSpec.hs:193-207 (post-bootstrap only, ``whenPostBootstrap``)."""
    imp = Imp(pv)
    cold, hot = imp.fresh_cred(), imp.fresh_cred()
    auth = ConwayAuthCommitteeHotKey(cold, hot)
    imp.submit_failing([auth], [_gf(ConwayCommitteeIsUnknown(cold))])
    _submit_update_committee(imp, cold)
    imp.submit(auth)


@pytest.mark.parametrize("pv", [11])
def test_proposed_member_registers_a_hot_key_before_election(pv: int) -> None:
    """GovCertSpec.hs:247-254, up to ``registerCommitteeHotKey proposedMember``."""
    imp = Imp(pv)
    member = imp.fresh_cred()
    _submit_update_committee(imp, member)
    hot = imp.fresh_cred()
    imp.submit(ConwayAuthCommitteeHotKey(member, hot))
    assert (
        imp.cert_state.vstate.vs_committee_state.cs_committee_creds[member].hot_credential == hot
    )


# -- CertsSpec ----------------------------------------------------------------------------


def _setup_account_address(imp: Imp, reward: int) -> tuple[AccountAddress, int]:
    """``setupAccountAddress`` (CertsSpec.hs:155-164): a registered account with a reward."""
    addr = imp.register_account_address()
    imp.set_balance(addr.account_id.credential, reward)
    return addr, reward


def _key_hash(addr: AccountAddress):
    from vibe.cardano.core_types import KeyHash
    from vibe.cardano.ledger.core.credential import cred_ord

    return KeyHash(cred_ord(addr.account_id.credential)[1])


@PVS
def test_withdrawing_from_an_unregistered_staking_address(pv: int) -> None:
    """CertsSpec.hs:39-87 (``conwayOnlySpec``). From PV 10 LEDGER also reports the
    withdrawal's key hash as not delegated to a DRep; Haskell's test checks a subset there
    (UTXOW's failures follow); these are LEDGER's whole list.
    """
    imp = Imp(pv)
    unreg = imp.account_address(imp.fresh_cred())

    def expected(missing: dict) -> list:
        # LEDGER's own predicates, in the order they run (Ledger.hs:393-398); Haskell's
        # test checks the set (``submitFailingSubsetTx``), the oracle vectors the order.
        out: list = []
        if pv >= 10:
            out.append(ConwayWdrlNotDelegatedToDRep((_key_hash(unreg),)))
        out.append(ConwayWithdrawalsMissingAccounts(missing))
        return out

    imp.submit_failing_tx(expected({unreg: 20}), withdrawals={unreg: 20})
    registered, reward = _setup_account_address(imp, 1_000)
    imp.submit(
        ConwayDelegCert(registered.account_id.credential, DelegVote(DRepAlwaysNoConfidence()))
    )
    imp.submit_failing_tx(expected({unreg: 0}), withdrawals={unreg: 0, registered: reward})


@PVS
def test_withdrawing_with_the_wrong_network(pv: int) -> None:
    """CertsSpec.hs:91-105, LEDGER's part: a registered credential on the wrong network is
    a missing account (``WrongNetworkWithdrawal`` is UTXO's: the whole list is M7.4.6's
    ``test_certs_spec_withdrawing_with_the_wrong_network``).
    """
    imp = Imp(pv)
    addr = imp.register_account_address()
    imp.submit(ConwayDelegCert(addr.account_id.credential, DelegVote(DRepAlwaysAbstain())))
    wrong = AccountAddress(Network.MAINNET, addr.account_id)
    imp.submit_failing_tx([ConwayWithdrawalsMissingAccounts({wrong: 0})], withdrawals={wrong: 0})


@PVS
def test_withdrawing_the_wrong_amount(pv: int) -> None:
    """CertsSpec.hs:109-153."""
    imp = Imp(pv)
    a1, r1 = _setup_account_address(imp, 1_000)
    a2, r2 = _setup_account_address(imp, 2_000)
    for a in (a1, a2):
        imp.submit(ConwayDelegCert(a.account_id.credential, DelegVote(DRepAlwaysAbstain())))
    imp.submit_failing_tx(
        [ConwayIncompleteWithdrawals({a1: Mismatch(Coin(r1 + 1), Coin(r1))})],
        withdrawals={a1: r1 + 1, a2: r2},
    )
    imp.submit_failing_tx(
        [ConwayIncompleteWithdrawals({a1: Mismatch(Coin(0), Coin(r1))})], withdrawals={a1: 0}
    )


# -- LEDGER around CERTS (no Imp case; the order is Ledger.hs:375-436) ----------------------


@PVS
def test_withdrawal_drains_before_the_certificates(pv: int) -> None:
    """``drainAccounts`` runs before CERTS, so the account can be unregistered in the same
    transaction (Ledger.hs:388-403, the comment on ``validateWithdrawalsDelegated``).
    """
    imp = Imp(pv)
    addr, reward = _setup_account_address(imp, 5_000)
    cred = addr.account_id.credential
    imp.submit(ConwayDelegCert(cred, DelegVote(DRepAlwaysAbstain())))
    imp.submit_failing(
        [ConwayUnRegCert(cred, KEY_DEPOSIT)],
        [DelegFailure(StakeKeyHasNonZeroAccountBalanceDELEG(Coin(reward)))],
    )
    imp.submit_tx(withdrawals={addr: reward}, certs=(ConwayUnRegCert(cred, KEY_DEPOSIT),))
    assert cred not in imp.accounts


@PVS
def test_phase_two_invalid_transaction_changes_no_certificate_state(pv: int) -> None:
    """``isValid = False``: LEDGER skips the withdrawals, CERTS and GOV (Ledger.hs:375-436)."""
    imp = Imp(pv)
    drep = imp.fresh_cred()
    before = imp.cert_state
    imp.submit_tx(
        certs=(ConwayRegDRep(drep, imp.pparams.cpp_d_rep_deposit.un_compact_coin, None),),
        is_valid=False,
    )
    assert imp.cert_state is before


@PVS
def test_later_certificates_see_earlier_ones_and_failures_are_newest_first(pv: int) -> None:
    """CERTS folds in body order on the state each certificate leaves (Certs.hs:202-225),
    and a failing certificate still updates the state (GOVCERT's checks are ``?!``).
    """
    imp = Imp(pv)
    dep = imp.pparams.cpp_d_rep_deposit.un_compact_coin
    d1, d2 = imp.fresh_cred(), imp.fresh_cred()
    imp.submit(ConwayRegDRep(d1, dep, None), ConwayUpdateDRep(d1, ANCHOR))
    assert imp.dreps[d1].drep_anchor == ANCHOR
    # d2 unregistered twice and updated: every check fails; newest first.
    imp.submit_failing(
        [ConwayUnRegDRep(d2, dep), ConwayUpdateDRep(d2, None), ConwayRegDRep(d1, dep + 1, None)],
        [
            _gf(ConwayDRepIncorrectDeposit(Mismatch(Coin(dep + 1), Coin(dep)))),
            _gf(ConwayDRepAlreadyRegistered(d1)),
            _gf(ConwayDRepNotRegistered(d2)),
            _gf(ConwayDRepNotRegistered(d2)),
        ],
    )
