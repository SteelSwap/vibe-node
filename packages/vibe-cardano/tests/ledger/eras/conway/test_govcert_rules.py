"""GOVCERT, CERT and CERTS: CBOR, DRep expiry, the CERTS fold, LEDGER's CERTS helpers.

Haskell (cardano-ledger 8af7a3a9): Conway Rules/GovCert.hs, Rules/Cert.hs, Rules/Certs.hs;
libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs (withdrawal checks and
``drainAccounts``). The rules' Imp transcriptions are ``test_govcert_spec_imp.py``; the
Haskell evidence (``applyTx`` of the oracle) is
``tests/conformance/test_govcert_matches_haskell.py``.
"""

from __future__ import annotations

import dataclasses
import random
import sys

import pytest

from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import EpochInterval, Mismatch, Network, ProtVer
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
from vibe.cardano.ledger.core.state.account import (
    drain_accounts,
    withdrawals_that_do_not_drain_accounts,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    CommitteeVoter,
    DRepVoter,
    VotingProcedures,
)
from vibe.cardano.ledger.eras.conway.rules.cert import (
    DelegFailure,
    GovCertFailure,
    PoolFailure,
    enc_conway_cert_pred_failure,
)
from vibe.cardano.ledger.eras.conway.rules.certs import (
    CertFailure,
    enc_conway_certs_pred_failure,
    update_dormant_drep_expiries,
    update_dormant_drep_expiry,
    update_voting_drep_expiries,
)
from vibe.cardano.ledger.eras.conway.rules.deleg import StakeKeyNotRegisteredDELEG
from vibe.cardano.ledger.eras.conway.rules.govcert import (
    ConwayCommitteeHasPreviouslyResigned,
    ConwayCommitteeIsUnknown,
    ConwayDRepAlreadyRegistered,
    ConwayDRepIncorrectDeposit,
    ConwayDRepIncorrectRefund,
    ConwayDRepNotRegistered,
    compute_drep_expiry,
    compute_drep_expiry_versioned,
    enc_conway_gov_cert_pred_failure,
)
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
from vibe.cardano.ledger.eras.shelley.rules.pool import StakePoolNotRegisteredOnKeyPOOL
from vibe.cardano.ledger.small_steps import (
    STS,
    TRC,
    VALIDATE_ALL,
    ApplySTSOpts,
    AssertionPolicy,
    EventPolicy,
    apply_sts_opts,
)
from vibe.tools.oracle.certs_standin import LedgerSignal

from ._certs import Imp

pytestmark = pytest.mark.unit

W64 = 1 << 64


def kcred(n: int):
    return key_hash_obj(KeyHash(bytes([n]) * 28))


def enc(f, fn) -> str:
    e = Encoder(Version(10))
    fn(e, f)
    return e.result().hex()


# -- CBOR ---------------------------------------------------------------------------------

KC = "8200581c" + "07" * 28  # [0, key hash] of kcred(7)
SC = "8201581c" + "09" * 28  # [1, script hash]


@pytest.mark.parametrize(
    ("failure", "hex_"),
    [
        (ConwayDRepAlreadyRegistered(kcred(7)), "8200" + KC),
        (ConwayDRepNotRegistered(kcred(7)), "8201" + KC),
        (ConwayDRepIncorrectDeposit(Mismatch(Coin(10), Coin(100))), "83020a1864"),
        (ConwayCommitteeHasPreviouslyResigned(kcred(7)), "8203" + KC),
        (ConwayDRepIncorrectRefund(Mismatch(Coin(110), Coin(100))), "8304186e1864"),
        (ConwayCommitteeIsUnknown(script_hash_obj(bytes([9]) * 28)), "8205" + SC),
    ],
)
def test_gov_cert_failure_cbor(failure, hex_) -> None:
    """``EncCBOR ConwayGovCertPredFailure`` (GovCert.hs:128-136): ``Sum`` tags 0-5, a
    ``Mismatch`` as ``ToGroup`` (supplied, expected inline).
    """
    assert enc(failure, enc_conway_gov_cert_pred_failure) == hex_


def test_cert_and_certs_failure_cbor() -> None:
    """``ConwayCertPredFailure`` tags 1-3 (Cert.hs:267-281); ``ConwayCertsPredFailure``
    ``[1, x]`` (Certs.hs:157-165).
    """
    g = GovCertFailure(ConwayDRepNotRegistered(kcred(7)))
    assert enc(g, enc_conway_cert_pred_failure) == "8203" + "8201" + KC
    d = DelegFailure(StakeKeyNotRegisteredDELEG(kcred(7)))
    assert enc(d, enc_conway_cert_pred_failure).startswith("8201")
    p = PoolFailure(StakePoolNotRegisteredOnKeyPOOL(KeyHash(bytes([7]) * 28)))
    assert enc(p, enc_conway_cert_pred_failure).startswith("8202")
    assert enc(CertFailure(g), enc_conway_certs_pred_failure) == "8201" + "8203" + "8201" + KC


# -- DRep expiry --------------------------------------------------------------------------


def test_compute_drep_expiry_is_word64() -> None:
    """``binOpEpochNo (-)`` of ``addEpochInterval`` (GovCert.hs:294-306): ``Word64``."""
    assert compute_drep_expiry(EpochInterval(20), 5, 3) == 22
    assert compute_drep_expiry(EpochInterval(2), 1, 5) == W64 - 2


@pytest.mark.parametrize(("pv", "expiry"), [(9, 25), (10, 22), (11, 22)])
def test_registration_expiry_counts_dormant_epochs_from_pv10(pv: int, expiry: int) -> None:
    """``computeDRepExpiryVersioned`` (GovCert.hs:278-292)."""
    pp = dataclasses.replace(
        Imp(pv).pparams, cpp_d_rep_activity=EpochInterval(20), cpp_protocol_version=ProtVer(pv, 0)
    )
    assert compute_drep_expiry_versioned(pp, 5, 3) == expiry


# -- the CERTS fold -----------------------------------------------------------------------


class Step(STS):
    """A CERT-like rule whose failures, events and state depend on the signal and on
    whether its caller is already failing (``whenFailureFree``).
    """

    name = "STEP"

    @classmethod
    def transition_rules(cls):
        def rule(r):
            ctx = r.judgment_context()
            x = ctx.signal
            for i in range(x % 4):
                r.fail_because(("f", x, i))
            r.tell_event(("ev", x))
            r.when_failure_free(lambda: r.tell_event(("free", x)))
            return (
                ctx.state * 3 + x if r.if_failure_free(lambda: True, lambda: False) else ctx.state
            )

        return (rule,)


def _step_ctx(env, st, x):
    return TRC(env, st, x)


class RecCerts(STS):
    """``conwayCertsTransition`` literally: ``trans @self`` of the init, then the step."""

    name = "REC"

    @classmethod
    def wrap_failed(cls, sub, failure):
        return ("w", failure) if sub is Step else super().wrap_failed(sub, failure)

    @classmethod
    def wrap_event(cls, sub, event):
        return ("we", event) if sub is Step else super().wrap_event(sub, event)

    @classmethod
    def transition_rules(cls):
        def rule(r):
            ctx = r.judgment_context()
            sig = ctx.signal
            if not sig:
                return ctx.state
            st = r.trans(RecCerts, TRC(ctx.env, ctx.state, sig[:-1]))
            return r.trans(Step, TRC(ctx.env, st, sig[-1]))

        return (rule,)


class FoldCerts(RecCerts):
    name = "FOLD"

    @classmethod
    def wrap_failed(cls, sub, failure):
        return ("w", failure) if sub is Step else super().wrap_failed(sub, failure)

    @classmethod
    def transition_rules(cls):
        def rule(r):
            ctx = r.judgment_context()
            return r.trans_snoc_fold(FoldCerts, Step, ctx.env, ctx.state, ctx.signal, _step_ctx)

        return (rule,)


class Outer(STS):
    """A caller with failures of its own before CERTS (as LEDGER's withdrawal checks)."""

    name = "OUTER"

    @classmethod
    def wrap_failed(cls, sub, failure):
        return ("o", failure)

    @classmethod
    def wrap_event(cls, sub, event):
        return ("oe", event)

    @classmethod
    def transition_rules(cls):
        def rule(r):
            ctx = r.judgment_context()
            sts, pre, sig = ctx.env
            for i in range(pre):
                r.fail_because(("pre", i))
            return r.trans(sts, TRC(None, ctx.state, sig))

        return (rule,)


OPTS = ApplySTSOpts(AssertionPolicy.ASSERTIONS_OFF, VALIDATE_ALL, EventPolicy.EVENT_POLICY_RETURN)


def _run(sts, pre, sig):
    return apply_sts_opts(Outer, OPTS, TRC((sts, pre, tuple(sig)), 1, None), None)


@pytest.mark.parametrize("seed", range(40))
def test_snoc_fold_equals_the_literal_recursion(seed: int) -> None:
    """``trans_snoc_fold`` gives the recursion's state, failures (order included) and
    events, with and without failures before it (``already_failing``).
    """
    rng = random.Random(seed)
    sig = [rng.randrange(12) for _ in range(rng.randrange(0, 12))]
    pre = rng.randrange(2)
    rec, fold = _run(RecCerts, pre, sig), _run(FoldCerts, pre, sig)
    assert fold[0][0] == rec[0][0]
    # The self-embedding wraps nothing, so only the step's tags differ in name.
    assert list(fold[0][1]) == list(rec[0][1])
    assert list(fold[1]) == list(rec[1])


def test_snoc_fold_takes_a_long_certificate_list() -> None:
    """600 certificates (more than fit a 16 KiB body) without ``RecursionError``."""
    assert len(range(600)) * 4 > sys.getrecursionlimit() // 2
    (st, failures), events = _run(FoldCerts, 0, [4 * i for i in range(600)])
    assert failures == () and len(events) == 1200


# -- LEDGER's CERTS helpers -----------------------------------------------------------------


def _vstate(imp: Imp, dreps: dict, dormant: int):
    vs = imp.cert_state.vstate
    m = vs.vs_dreps.copy()
    m.apply_delta(dreps)
    return dataclasses.replace(vs, vs_dreps=m, vs_num_dormant_epochs=dormant)


def _drep(expiry: int) -> DRepState:
    return DRepState(expiry, None, CompactCoin(1), frozenset())


def test_update_dormant_drep_expiry() -> None:
    """``updateDormantDRepExpiry`` (Certs.hs:286-307): ``expiry + dormant`` unless that is
    before the current epoch; the counter goes to 0; nothing when it is 0.
    """
    imp = Imp(10)
    vs = _vstate(imp, {kcred(1): _drep(3), kcred(2): _drep(10), kcred(3): _drep(W64 - 1)}, 2)
    out = update_dormant_drep_expiry(10, vs)
    assert out.vs_num_dormant_epochs == 0
    assert [out.vs_dreps[kcred(i)].drep_expiry for i in (1, 2, 3)] == [
        3,
        12,
        W64 - 1,
    ]  # 1 (wrapped) < 10: kept
    assert update_dormant_drep_expiry(0, vs).vs_dreps[kcred(3)].drep_expiry == 1
    quiet = dataclasses.replace(vs, vs_num_dormant_epochs=0)
    assert update_dormant_drep_expiry(10, quiet) is quiet


def test_update_dormant_drep_expiry_boundary() -> None:
    """The bump is kept only when ``actualExpiry < currentEpoch`` (Certs.hs:303-307), so
    ``expiry + dormant == currentEpoch`` takes the bumped expiry, and one below keeps
    the old one.
    """
    imp = Imp(10)
    vs = _vstate(imp, {kcred(1): _drep(8), kcred(2): _drep(7)}, 2)
    out = update_dormant_drep_expiry(10, vs)
    assert out.vs_dreps[kcred(1)].drep_expiry == 10  # 8 + 2 == 10: not < 10, bumped
    assert out.vs_dreps[kcred(2)].drep_expiry == 7  # 7 + 2 == 9 < 10: kept


def test_dormant_and_voting_updates_follow_the_transaction() -> None:
    """``updateDormantDRepExpiries`` only with proposals (Certs.hs:236-245);
    ``updateVotingDRepExpiries`` for each registered ``DRepVoter`` (Certs.hs:247-272).
    """
    imp = Imp(10)
    vs = _vstate(imp, {kcred(1): _drep(30), kcred(2): _drep(30)}, 2)
    cs = dataclasses.replace(imp.cert_state, conway_cert_v_state=vs)
    none = LedgerSignal(voting_procedures=VotingProcedures({}))
    assert update_dormant_drep_expiries(none, 5, cs) is cs
    with_prop = LedgerSignal(proposal_procedures=("p",), voting_procedures=VotingProcedures({}))
    cs2 = update_dormant_drep_expiries(with_prop, 5, cs)
    assert (
        cs2.vstate.vs_num_dormant_epochs == 0 and cs2.vstate.vs_dreps[kcred(1)].drep_expiry == 32
    )
    votes = VotingProcedures(
        {DRepVoter(kcred(1)): {}, DRepVoter(kcred(9)): {}, CommitteeVoter(kcred(2)): {}}
    )
    cs3 = update_voting_drep_expiries(
        LedgerSignal(voting_procedures=votes), 5, EpochInterval(20), cs
    )
    # computeDRepExpiry with the state's dormant count (2): 5 + 20 - 2.
    assert cs3.vstate.vs_dreps[kcred(1)].drep_expiry == 23
    assert cs3.vstate.vs_dreps[kcred(2)].drep_expiry == 30
    assert kcred(9) not in cs3.vstate.vs_dreps
    assert update_voting_drep_expiries(none, 5, EpochInterval(20), cs) is cs


def test_withdrawal_checks_and_drain() -> None:
    """``withdrawalsThatDoNotDrainAccounts`` (Account.hs:198-266) and ``drainAccounts``
    (Account.hs:270-331).
    """
    imp = Imp(10)
    a1, a2 = imp.register_account_address(), imp.register_account_address()
    imp.set_balance(a1.account_id.credential, 50)
    accounts = imp.cert_state.dstate.ds_accounts
    unreg = AccountAddress(Network.TESTNET, AccountId(kcred(200)))
    mainnet = AccountAddress(Network.MAINNET, a2.account_id)
    assert withdrawals_that_do_not_drain_accounts({a1: 50, a2: 0}, 0, accounts) is None
    missing, incomplete = withdrawals_that_do_not_drain_accounts(
        {a1: 49, unreg: 0, mainnet: 0}, 0, accounts
    )
    assert missing == {unreg: 0, mainnet: 0}
    assert incomplete == {a1: Mismatch(Coin(49), Coin(50))}
    drained = drain_accounts({a1: 50, unreg: 7, mainnet: 0}, accounts)
    assert drained.accounts_map[a1.account_id.credential].balance == CompactCoin(0)
    assert kcred(200) not in drained.accounts_map
    assert drain_accounts({unreg: 1}, accounts) is accounts
