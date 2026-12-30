"""The Conway GOVCERT rule: DRep and constitutional-committee certificates.

GOVCERT judges one ``ConwayGovCert``: register a DRep (with the DRep deposit), unregister
it (refunding the deposit it paid, and clearing the DRep delegation of every account in
its ``drepDelegs``), update its anchor (which also renews its expiry), authorize a
committee member's hot key, or resign a committee member. Committee certificates are
accepted for a current member and for a member some ``UpdateCommittee`` proposal would
add; a member that resigned cannot authorize or resign again.

As in Haskell every check is a non-fatal predicate (``?!``, ``failOnJust``) and the state
is updated whether or not an earlier check failed, so a later certificate of the same
transaction is judged against that state.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Conway.Rules.GovCert``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/GovCert.hs):
``ConwayGovCertEnv`` :82-90, ``ConwayGovCertPredFailure`` :108-118 with its CBOR
:128-146, the ``STS`` instance :148-168, ``conwayGovCertTransition`` :170-276,
``computeDRepExpiryVersioned`` :278-292, ``computeDRepExpiry`` :294-306. The DRep state
is ``DRepState`` (libs/cardano-ledger-core/src/Cardano/Ledger/DRep.hs:166-200), the
committee state ``CommitteeState`` / ``CommitteeAuthorization``
(libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:308-337).

The CERT rule (``rules/cert.py``) dispatches here. The live path reaches it since
the M7.6.9d ChainDB cutover (ChainSel's ``validateFork`` through BBODY, LEDGERS,
LEDGER, CERTS and CERT); the legacy lenient certificate path
(``ledger/delegation.py``) was deleted by M7.4.26.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import Credential
from vibe.cardano.ledger.core.base_types import EpochInterval, Mismatch, add_epoch_interval
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state.cert_state import (
    CommitteeAuthorization,
    CommitteeHotCredential,
    CommitteeMemberResigned,
    CommitteeState,
)
from vibe.cardano.ledger.core.state_codec import enc_coin, enc_credential
from vibe.cardano.ledger.eras.conway.era import hardfork_conway_bootstrap_phase
from vibe.cardano.ledger.eras.conway.governance.procedures import GovPurposeId, UpdateCommittee
from vibe.cardano.ledger.eras.conway.governance.proposals import GovActionState
from vibe.cardano.ledger.eras.conway.governance.state import Committee
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
from vibe.cardano.ledger.eras.conway.tx_cert import (
    ConwayAuthCommitteeHotKey,
    ConwayRegDRep,
    ConwayResignCommitteeColdKey,
    ConwayUnRegDRep,
    ConwayUpdateDRep,
)
from vibe.cardano.ledger.small_steps import STS, Rule

__all__ = [
    "GOVCERT",
    "ConwayCommitteeHasPreviouslyResigned",
    "ConwayCommitteeIsUnknown",
    "ConwayDRepAlreadyRegistered",
    "ConwayDRepIncorrectDeposit",
    "ConwayDRepIncorrectRefund",
    "ConwayDRepNotRegistered",
    "ConwayGovCertEnv",
    "ConwayGovCertPredFailure",
    "compute_drep_expiry",
    "compute_drep_expiry_versioned",
    "conway_gov_cert_transition",
    "enc_conway_gov_cert_pred_failure",
]

_W64 = 2**64


@dataclass(frozen=True, slots=True)
class ConwayGovCertEnv:
    """``data ConwayGovCertEnv era`` (GovCert.hs:82-90).

    ``cgce_pparams`` is the era's ``PParams`` (``ConwayPParams``);
    ``cgce_current_committee`` is ``StrictMaybe (Committee era)`` (``None`` for
    ``SNothing``); ``cgce_committee_proposals`` are all the active proposals of the
    committee purpose (``proposalsWithPurpose grCommitteeL``, built by LEDGER,
    Conway Rules/Ledger.hs:380-385), by their purpose id.
    """

    cgce_pparams: Any
    cgce_current_epoch: int
    cgce_current_committee: Committee | None
    cgce_committee_proposals: Mapping[GovPurposeId, GovActionState]


# -- ConwayGovCertPredFailure (GovCert.hs:108-118), in constructor order --------------


@dataclass(frozen=True, slots=True)
class ConwayDRepAlreadyRegistered:
    """``ConwayDRepAlreadyRegistered (Credential DRepRole)``. CBOR tag 0."""

    credential: Credential


@dataclass(frozen=True, slots=True)
class ConwayDRepNotRegistered:
    """``ConwayDRepNotRegistered (Credential DRepRole)``. CBOR tag 1."""

    credential: Credential


@dataclass(frozen=True, slots=True)
class ConwayDRepIncorrectDeposit:
    """``ConwayDRepIncorrectDeposit (Mismatch RelEQ Coin)``. CBOR tag 2."""

    mismatch: Mismatch[Coin]


@dataclass(frozen=True, slots=True)
class ConwayCommitteeHasPreviouslyResigned:
    """``ConwayCommitteeHasPreviouslyResigned (Credential ColdCommitteeRole)``. CBOR tag 3."""

    cold_credential: Credential


@dataclass(frozen=True, slots=True)
class ConwayDRepIncorrectRefund:
    """``ConwayDRepIncorrectRefund (Mismatch RelEQ Coin)``. CBOR tag 4."""

    mismatch: Mismatch[Coin]


@dataclass(frozen=True, slots=True)
class ConwayCommitteeIsUnknown:
    """``ConwayCommitteeIsUnknown (Credential ColdCommitteeRole)``: neither a current
    member nor in any committee-update proposal. CBOR tag 5.
    """

    cold_credential: Credential


ConwayGovCertPredFailure = (
    ConwayDRepAlreadyRegistered
    | ConwayDRepNotRegistered
    | ConwayDRepIncorrectDeposit
    | ConwayCommitteeHasPreviouslyResigned
    | ConwayDRepIncorrectRefund
    | ConwayCommitteeIsUnknown
)
"""``data ConwayGovCertPredFailure era`` (GovCert.hs:108-118); the union is in constructor order."""


def _enc_mismatch_group(e: Encoder, m: Mismatch[Coin]) -> None:
    """``ToGroup mm``: ``encCBORGroup`` of a ``Mismatch``, supplied then expected, inline
    in the sum's list (BaseTypes.hs:875-877).
    """
    enc_coin(e, m.supplied)
    enc_coin(e, m.expected)


def enc_conway_gov_cert_pred_failure(e: Encoder, f: ConwayGovCertPredFailure) -> None:
    """``EncCBOR (ConwayGovCertPredFailure era)``: ``Sum`` tags 0-5 (GovCert.hs:128-136).

    A credential is ``[tag, cred]``; a ``Mismatch`` is ``ToGroup``, so its two coins sit
    in the sum's own list: ``[tag, supplied, expected]``.
    """
    match f:
        case ConwayDRepAlreadyRegistered(cred):
            e.encode_list_len(2), e.encode_word(0)
            enc_credential(e, cred)
        case ConwayDRepNotRegistered(cred):
            e.encode_list_len(2), e.encode_word(1)
            enc_credential(e, cred)
        case ConwayDRepIncorrectDeposit(mm):
            e.encode_list_len(3), e.encode_word(2)
            _enc_mismatch_group(e, mm)
        case ConwayCommitteeHasPreviouslyResigned(cred):
            e.encode_list_len(2), e.encode_word(3)
            enc_credential(e, cred)
        case ConwayDRepIncorrectRefund(mm):
            e.encode_list_len(3), e.encode_word(4)
            _enc_mismatch_group(e, mm)
        case ConwayCommitteeIsUnknown(cred):
            e.encode_list_len(2), e.encode_word(5)
            enc_credential(e, cred)
        case _:
            raise TypeError(f"not a ConwayGovCertPredFailure: {f!r}")


# -- DRep expiry ----------------------------------------------------------------------------


def compute_drep_expiry(drep_activity: EpochInterval, current_epoch: int, num_dormant: int) -> int:
    """``computeDRepExpiry`` (GovCert.hs:294-306): ``(currentEpoch + drepActivity) -
    numDormantEpochs``, in ``Word64`` (``binOpEpochNo (-)``, Slot.hs:136-137), so it wraps
    rather than going negative.
    """
    return (add_epoch_interval(current_epoch, drep_activity) - num_dormant) % _W64


def compute_drep_expiry_versioned(pparams: Any, current_epoch: int, num_dormant: int) -> int:
    """``computeDRepExpiryVersioned`` (GovCert.hs:278-292): a registration's expiry.

    In the bootstrap phase (PV 9, ``hardforkConwayBootstrapPhase``) the dormant epochs
    are not counted: ``currentEpoch + drepActivity``. From PV 10, ``computeDRepExpiry``.
    A DRep update always uses ``computeDRepExpiry`` (GovCert.hs:265-269).
    """
    activity = pparams.cpp_d_rep_activity
    if hardfork_conway_bootstrap_phase(pparams.cpp_protocol_version):
        return add_epoch_interval(current_epoch, activity) % _W64
    return compute_drep_expiry(activity, current_epoch, num_dormant)


# -- state updates ---------------------------------------------------------------------------


def _with_vstate(cert_state: Any, vstate: Any) -> Any:
    return dataclasses.replace(cert_state, conway_cert_v_state=vstate)


def _with_dreps(cert_state: Any, delta: Mapping[Credential, DRepState | None]) -> Any:
    """``certVStateL . vsDRepsL %~ Map.insert / Map.delete / Map.adjust``: one point
    update of the ``StateMap`` (``copy`` then ``apply_delta``).
    """
    vs = cert_state.vstate
    dreps = vs.vs_dreps.copy()
    dreps.apply_delta(delta)
    return _with_vstate(cert_state, dataclasses.replace(vs, vs_dreps=dreps))


def _clear_drep_delegations(cert_state: Any, delegs: Any) -> Any:
    """``clearDRepDelegations`` (GovCert.hs:246-254): ``Map.adjust
    (dRepDelegationAccountStateL .~ Nothing)`` for every credential in the DRep's
    ``drepDelegs``. An unregistered credential is left alone; a registered one loses its
    DRep delegation whatever it is (a stale reverse delegation from the PV 9 bug,
    ledger issue 4772, clears a delegation to another DRep).
    """
    accounts = cert_state.dstate.ds_accounts
    amap = accounts.accounts_map
    delta = {}
    for cred in delegs:
        st = amap.get(cred)
        if st is not None:
            delta[cred] = dataclasses.replace(st, drep_delegation=None)
    if not delta:
        return cert_state
    dstate = dataclasses.replace(cert_state.dstate, ds_accounts=accounts.with_delta(delta))
    return dataclasses.replace(cert_state, conway_cert_d_state=dstate)


# -- the rule ----------------------------------------------------------------------------------


def conway_gov_cert_transition(r: Rule) -> Any:
    """``conwayGovCertTransition`` (GovCert.hs:170-276).

    Environment :class:`ConwayGovCertEnv`; state the ``ConwayCertState``; signal one
    ``ConwayGovCert``.
    """
    ctx = r.judgment_context()
    env, cert_state, cert = ctx.env, ctx.state, ctx.signal
    pp = env.cgce_pparams
    dep_compact = pp.cpp_d_rep_deposit  # ppDRepDepositCompactL
    dep = Coin(dep_compact.un_compact_coin)
    activity = pp.cpp_d_rep_activity
    vstate = cert_state.vstate
    dreps = vstate.vs_dreps
    num_dormant = vstate.vs_num_dormant_epochs

    def check_and_overwrite(cold: Credential, new: CommitteeAuthorization) -> Any:
        """``checkAndOverwriteCommitteeMemberState`` (GovCert.hs:190-208)."""
        creds = vstate.vs_committee_state.cs_committee_creds
        resigned = cold if isinstance(creds.get(cold), CommitteeMemberResigned) else None
        r.fail_on_just(resigned, ConwayCommitteeHasPreviouslyResigned)
        committee = env.cgce_current_committee
        is_current = committee is not None and cold in committee.committee_members

        def in_update(gas: GovActionState) -> bool:
            ga = gas.gas_proposal_procedure.gov_action
            return isinstance(ga, UpdateCommittee) and cold in ga.members_to_add

        # ``any`` over the proposals map: evaluated only when the check runs (lazily,
        # ``||`` short-circuits on a current member).
        r.check(
            lambda: is_current or any(in_update(g) for g in env.cgce_committee_proposals.values()),
            ConwayCommitteeIsUnknown(cold),
        )
        new_creds = dict(creds)
        new_creds[cold] = new
        vs2 = dataclasses.replace(vstate, vs_committee_state=CommitteeState(new_creds))
        return _with_vstate(cert_state, vs2)

    match cert:
        case ConwayRegDRep(cred, deposit, anchor):
            r.check(cred not in dreps, ConwayDRepAlreadyRegistered(cred))
            supplied = Coin(deposit)
            r.check(supplied == dep, ConwayDRepIncorrectDeposit(Mismatch(supplied, dep)))
            state = DRepState(
                compute_drep_expiry_versioned(pp, env.cgce_current_epoch, num_dormant),
                anchor,
                dep_compact,  # the parameter's deposit, not the certificate's
                frozenset(),  # drepDelegs = mempty
            )
            return _with_dreps(cert_state, {cred: state})  # Map.insert
        case ConwayUnRegDRep(cred, refund):
            m_state = dreps.get(cred)
            supplied = Coin(refund)
            mismatch = None
            if m_state is not None:
                paid = Coin(m_state.drep_deposit.un_compact_coin)
                if supplied != paid:
                    mismatch = paid
            r.check(m_state is not None, ConwayDRepNotRegistered(cred))
            r.fail_on_just(
                mismatch, lambda paid: ConwayDRepIncorrectRefund(Mismatch(supplied, paid))
            )
            if m_state is None:
                return cert_state  # Map.delete of an absent key
            cs = _with_dreps(cert_state, {cred: None})
            return _clear_drep_delegations(cs, m_state.drep_delegs)
        case ConwayUpdateDRep(cred, anchor):
            m_state = dreps.get(cred)
            r.check(m_state is not None, ConwayDRepNotRegistered(cred))
            if m_state is None:
                return cert_state  # Map.adjust of an absent key
            updated = dataclasses.replace(
                m_state,
                drep_expiry=compute_drep_expiry(activity, env.cgce_current_epoch, num_dormant),
                drep_anchor=anchor,
            )
            return _with_dreps(cert_state, {cred: updated})
        case ConwayAuthCommitteeHotKey(cold, hot):
            return check_and_overwrite(cold, CommitteeHotCredential(hot))
        case ConwayResignCommitteeColdKey(cold, anchor):
            return check_and_overwrite(cold, CommitteeMemberResigned(anchor))
    raise TypeError(f"GOVCERT signal is a ConwayGovCert, not {type(cert).__name__}")


class GOVCERT(STS):
    """``instance STS (GOVCERT era)`` (GovCert.hs:148-168).

    Environment :class:`ConwayGovCertEnv`; state ``CertState`` (``ConwayCertState``);
    signal ``ConwayGovCert`` (``tx_cert.ConwayGovCert``); ``PredicateFailure``
    :data:`ConwayGovCertPredFailure`; ``Event`` is ``Void``; ``BaseM`` is
    ``ShelleyBase``, which this rule does not read.
    """

    name = "GOVCERT"

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``transitionRules = [conwayGovCertTransition]``."""
        return (conway_gov_cert_transition,)
