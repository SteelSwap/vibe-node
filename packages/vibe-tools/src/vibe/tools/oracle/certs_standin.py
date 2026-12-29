"""Test-only stand-ins for MEMPOOL and LEDGER around vibe's CERTS and GOV.

CERTS, CERT, DELEG, POOL and GOVCERT are vibe's rules (M7.4.10, M7.4.11); GOV is M7.4.12's.
LEDGER and MEMPOOL are M7.4.21's. A transaction's failures reach ``applyTx``'s
``ApplyTxError`` through those two levels, and each ``trans`` of a sub-rule prepends the
sub-rule's failures one by one (``Embed``, small-steps
Control/State/Transition/Extended.hs:721-731), so the order Haskell reports depends on
the nesting. These stand-ins reproduce the part of LEDGER and MEMPOOL that a transaction
of certificates, withdrawals, proposals and votes goes through, with vibe's small-steps
interpreter. UTXOW is not run (the vector transactions are balanced and signed).

* MEMPOOL (Conway Rules/Mempool.hs:126-143): before PV 11 the unelected-committee vote
  check (``ConwayMempoolFailure``, as in ``gov_standin``); then ``trans @LEDGER``.
* LEDGER (Conway Rules/Ledger.hs:375-436), for a phase-2-valid transaction only (else the
  certificate state and the proposals are unchanged):

  - from PV 10, ``validateWithdrawalsDelegated`` (:483-501) on the accounts before the
    certificates: ``ConwayWdrlNotDelegatedToDRep`` (tag 4) with the key hashes of the
    withdrawals whose account has no DRep delegation, in ``Map`` order;
  - ``testIncompleteAndMissingWithdrawals`` (Shelley Rules/Ledger.hs:356-373):
    ``ConwayWithdrawalsMissingAccounts`` (tag 8), then ``ConwayIncompleteWithdrawals``
    (tag 9) (the injection, Conway Ledger.hs:201-202);
  - ``updateDormantDRepExpiries``, ``updateVotingDRepExpiries`` and ``drainAccounts`` on
    the certificate state (:399-403), then ``trans @CERTS`` (failures wrapped in
    ``ConwayCertsFailure``, tag 2) with ``proposalsWithPurpose grCommitteeL`` of the
    proposals, then ``trans @GOV`` on the post-CERTS state (``ConwayGovFailure``, tag 3).
    The treasury-value and reference-script-size checks pass for these transactions and
    are not reproduced.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.binary.encoder import Encoder, encode_map
from vibe.cardano.ledger.core.base_types import Network
from vibe.cardano.ledger.eras.conway.rules.cert import DelegFailure, GovCertFailure, PoolFailure
from vibe.cardano.ledger.eras.conway.rules.certs import CertEvent, CertFailure
from vibe.cardano.ledger.small_steps import (
    STS,
    TRC,
    VALIDATE_ALL,
    ApplySTSOpts,
    AssertionPolicy,
    EventPolicy,
    Rule,
    apply_sts_opts,
)
from vibe.tools.oracle.gov_standin import ConwayGovFailure, ConwayMempoolFailure, show_credential

__all__ = [
    "CertFailure",
    "ConwayCertsFailure",
    "ConwayGovFailure",
    "ConwayIncompleteWithdrawals",
    "ConwayMempoolFailure",
    "ConwayWdrlNotDelegatedToDRep",
    "ConwayWithdrawalsMissingAccounts",
    "DelegFailure",
    "Globals",
    "GovCertFailure",
    "LedgerSignal",
    "PoolFailure",
    "apply_certs",
    "apply_ledger",
    "enc_ledger_failure",
]


@dataclass(frozen=True, slots=True)
class ConwayCertsFailure:
    """``ConwayLedgerPredFailure``'s ``ConwayCertsFailure`` (Ledger.hs:123, CBOR tag 2)."""

    failure: CertFailure


@dataclass(frozen=True, slots=True)
class ConwayWdrlNotDelegatedToDRep:
    """``ConwayWdrlNotDelegatedToDRep (NonEmpty (KeyHash Staking))`` (Ledger.hs:125, tag 4)."""

    key_hashes: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class ConwayWithdrawalsMissingAccounts:
    """``ConwayWithdrawalsMissingAccounts Withdrawals`` (Ledger.hs:129, tag 8)."""

    withdrawals: Mapping[Any, int]


@dataclass(frozen=True, slots=True)
class ConwayIncompleteWithdrawals:
    """``ConwayIncompleteWithdrawals (NonEmptyMap AccountAddress (Mismatch RelEQ Coin))``
    (Ledger.hs:130, tag 9).
    """

    withdrawals: Mapping[Any, Any]


@dataclass(frozen=True)
class Globals:
    """The part of ``Globals`` POOL and LEDGER read (``networkId``)."""

    network_id: Network = Network.TESTNET


@dataclass(frozen=True, slots=True)
class LedgerSignal:
    """The parts of a transaction LEDGER reads here (``ConwayTxBodyRaw`` field names,
    so the CERTS helpers read it as a body), and its phase-2 flag.
    """

    certs: tuple[Any, ...] = ()
    withdrawals: Mapping[Any, int] = field(default_factory=dict)
    voting_procedures: Any = None
    proposal_procedures: tuple[Any, ...] = ()
    is_valid: bool = True


@dataclass(frozen=True, slots=True)
class LedgerEnv:
    """What LEDGER reads besides the signal: the parameters, the epoch, and the gov
    state's committee, proposals and constitution guardrails hash; the transaction id
    for GOV.
    """

    pparams: Any
    epoch: int
    committee: Any
    proposals: Any
    guardrails_script_hash: Any
    tx_id: Any


@dataclass(frozen=True, slots=True)
class LedgerOut:
    """The stand-in's state: the certificate state and the proposals."""

    cert_state: Any
    proposals: Any


def _voting_procedures(sig: LedgerSignal) -> Any:
    from vibe.cardano.ledger.eras.conway.governance.procedures import VotingProcedures

    return VotingProcedures({}) if sig.voting_procedures is None else sig.voting_procedures


class LEDGER(STS):
    name = "LEDGER"

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        from vibe.cardano.ledger.eras.conway.rules.certs import CERTS
        from vibe.cardano.ledger.eras.conway.rules.gov import GOV

        if sub is CERTS:
            return ConwayCertsFailure(failure)
        if sub is GOV:
            return ConwayGovFailure(failure)
        return super().wrap_failed(sub, failure)

    @classmethod
    def wrap_event(cls, sub: type[STS], event: Any) -> Any:
        return event

    @classmethod
    def transition_rules(cls) -> Sequence[Any]:
        return (_ledger,)


def _ledger(r: Rule) -> Any:
    from vibe.cardano.core_types import KeyHash
    from vibe.cardano.ledger.core.credential import cred_ord
    from vibe.cardano.ledger.core.state.account import (
        drain_accounts,
        withdrawals_that_do_not_drain_accounts,
    )
    from vibe.cardano.ledger.eras.conway.era import hardfork_conway_bootstrap_phase
    from vibe.cardano.ledger.eras.conway.governance._wire import account_address_key
    from vibe.cardano.ledger.eras.conway.governance.proposals import proposals_with_purpose
    from vibe.cardano.ledger.eras.conway.rules.certs import (
        CERTS,
        CertsEnv,
        update_dormant_drep_expiries,
        update_voting_drep_expiries,
    )
    from vibe.cardano.ledger.eras.conway.rules.gov import GOV, GovEnv, GovSignal

    ctx = r.judgment_context()
    env, state, sig = ctx.env, ctx.state, ctx.signal
    if not sig.is_valid:
        return state
    cs = state.cert_state
    pp = env.pparams
    accounts = cs.dstate.ds_accounts
    votes = _voting_procedures(sig)
    body = dataclasses.replace(sig, voting_procedures=votes)
    if not hardfork_conway_bootstrap_phase(pp.cpp_protocol_version):
        # validateWithdrawalsDelegated (Ledger.hs:483-501), on the accounts before CERTS.
        amap = accounts.accounts_map
        not_delegated = []
        for addr in sorted(sig.withdrawals, key=account_address_key):
            rank, h = cred_ord(addr.account_id.credential)
            if rank == 0:  # a script hash (credKeyHash: key-hash credentials only)
                continue
            st = amap.get(addr.account_id.credential)
            if st is None or st.drep_delegation is None:
                not_delegated.append(KeyHash(h))
        r.fail_on_non_empty(not_delegated, ConwayWdrlNotDelegatedToDRep)
    network = r.lift_sts(lambda g: g.network_id)
    bad = withdrawals_that_do_not_drain_accounts(sig.withdrawals, network, accounts)
    missing, incomplete = ({}, {}) if bad is None else bad
    r.fail_on_non_empty_map(missing, ConwayWithdrawalsMissingAccounts)
    r.fail_on_non_empty_map(incomplete, ConwayIncompleteWithdrawals)
    cs1 = update_dormant_drep_expiries(body, env.epoch, cs)
    cs1 = update_voting_drep_expiries(body, env.epoch, pp.cpp_d_rep_activity, cs1)
    drained = drain_accounts(sig.withdrawals, cs1.dstate.ds_accounts)
    if drained is not cs1.dstate.ds_accounts:
        dstate = dataclasses.replace(cs1.dstate, ds_accounts=drained)
        cs1 = dataclasses.replace(cs1, conway_cert_d_state=dstate)
    committee_props = proposals_with_purpose("gr_committee", env.proposals)
    certs_env = CertsEnv(pp, env.epoch, env.committee, committee_props)
    cs2 = r.trans(CERTS, TRC(certs_env, cs1, tuple(sig.certs)))
    gov_env = GovEnv(env.tx_id, env.epoch, pp, env.guardrails_script_hash, cs2, env.committee)
    gov_sig = GovSignal(votes, tuple(sig.proposal_procedures), tuple(sig.certs))
    props = r.trans(GOV, TRC(gov_env, env.proposals, gov_sig))
    return LedgerOut(cs2, props)


class MEMPOOL(STS):
    name = "MEMPOOL"

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        if sub is LEDGER:
            return failure
        return super().wrap_failed(sub, failure)

    @classmethod
    def wrap_event(cls, sub: type[STS], event: Any) -> Any:
        return event

    @classmethod
    def transition_rules(cls) -> Sequence[Any]:
        return (_mempool,)


def _mempool(r: Rule) -> Any:
    from vibe.cardano.ledger.core.state_codec import cred_ord
    from vibe.cardano.ledger.eras.conway.era import (
        hardfork_conway_disallow_unelected_committee_from_voting,
    )
    from vibe.cardano.ledger.eras.conway.rules.gov import unelected_committee_voters

    ctx = r.judgment_context()
    env = ctx.env
    votes = _voting_procedures(ctx.signal)
    if votes.procedures and not hardfork_conway_disallow_unelected_committee_from_voting(
        env.pparams.cpp_protocol_version
    ):
        unelected = unelected_committee_voters(
            env.committee, ctx.state.cert_state.vstate.vs_committee_state, votes
        )
        prefix = "Unelected committee members are not allowed to cast votes: "
        r.fail_on_non_empty(
            sorted(unelected, key=cred_ord),
            lambda ne: ConwayMempoolFailure(
                prefix + "[" + ",".join(show_credential(c) for c in ne) + "]"
            ),
        )
    return r.trans(LEDGER, TRC(ctx.env, ctx.state, ctx.signal))


_OPTS = ApplySTSOpts(AssertionPolicy.ASSERTIONS_OFF, VALIDATE_ALL, EventPolicy.EVENT_POLICY_RETURN)


def apply_ledger(
    pparams: Any,
    epoch: int,
    cert_state: Any,
    signal: LedgerSignal,
    *,
    committee: Any = None,
    proposals: Any = None,
    guardrails_script_hash: Any = None,
    tx_id: Any = None,
    network: Network = Network.TESTNET,
) -> tuple[Any, Any, tuple[Any, ...], list[Any]]:
    """The transaction through MEMPOOL: ``(cert state, proposals, failures, events)``,
    failures in ``ApplyTxError`` order. ``proposals`` defaults to none.
    """
    from vibe.cardano.ledger.eras.conway.governance.proposals import empty_proposals

    props = empty_proposals() if proposals is None else proposals
    env = LedgerEnv(pparams, epoch, committee, props, guardrails_script_hash, tx_id)
    (out, failures), events = apply_sts_opts(
        MEMPOOL, _OPTS, TRC(env, LedgerOut(cert_state, props), signal), Globals(network)
    )
    return out.cert_state, out.proposals, failures, list(events)


def apply_certs(
    pparams: Any,
    epoch: int,
    cert_state: Any,
    certs: Sequence[Any],
    network: Network = Network.TESTNET,
    *,
    committee: Any = None,
    proposals: Any = None,
) -> tuple[Any, tuple[Any, ...], list[Any]]:
    """A certificate-only transaction through MEMPOOL: ``(state, failures, events)``,
    failures in ``ApplyTxError`` order; the events are CERTS' only (GOV's are dropped),
    the POOL events unwrapped from ``CertEvent`` and ``PoolEvent``.
    """
    cs, _, failures, events = apply_ledger(
        pparams,
        epoch,
        cert_state,
        LedgerSignal(certs=tuple(certs)),
        committee=committee,
        proposals=proposals,
        network=network,
    )
    return cs, failures, [_unwrap(e) for e in events if isinstance(e, CertEvent)]


def _unwrap(e: CertEvent) -> Any:
    from vibe.cardano.ledger.eras.conway.rules.cert import PoolEvent

    inner = e.event
    return inner.event if isinstance(inner, PoolEvent) else inner


def enc_ledger_failure(e: Encoder, f: Any) -> None:
    """One ``ConwayLedgerPredFailure`` (Ledger.hs:236-255) of those above: ``[2, certs
    failure]``, ``[3, gov failure]`` or ``[7, text]``, ``[4, [key hash, ...]]``,
    ``[8, {account: coin}]``, ``[9, {account: [supplied, expected]}]``.
    """
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.state_codec import enc_account_address, enc_coin
    from vibe.cardano.ledger.eras.conway.governance._wire import account_address_key
    from vibe.cardano.ledger.eras.conway.rules.certs import enc_conway_certs_pred_failure
    from vibe.tools.oracle.gov_standin import enc_ledger_gov_failure

    match f:
        case ConwayCertsFailure(x):
            e.encode_list_len(2), e.encode_word(2)
            enc_conway_certs_pred_failure(e, x)
        case ConwayGovFailure() | ConwayMempoolFailure():
            enc_ledger_gov_failure(e, f)
        case ConwayWdrlNotDelegatedToDRep(khs):
            e.encode_list_len(2), e.encode_word(4), e.encode_list_len(len(khs))
            for k in khs:
                e.encode_bytes(k)
        case ConwayWithdrawalsMissingAccounts(w):
            e.encode_list_len(2), e.encode_word(8)
            encode_map(
                e,
                enc_account_address,
                lambda e, c: enc_coin(e, Coin(c)),
                w,
                key=account_address_key,
            )
        case ConwayIncompleteWithdrawals(w):

            def mismatch(e: Encoder, m: Any) -> None:  # ``Rec Mismatch``: [supplied, expected]
                e.encode_list_len(2)
                enc_coin(e, m.supplied)
                enc_coin(e, m.expected)

            e.encode_list_len(2), e.encode_word(9)
            encode_map(e, enc_account_address, mismatch, w, key=account_address_key)
        case _:
            raise TypeError(f"not a stand-in LEDGER failure: {f!r}")
