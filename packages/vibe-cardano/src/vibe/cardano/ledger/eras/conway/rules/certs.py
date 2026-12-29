"""The Conway CERTS rule: a transaction's certificates, folded in order.

CERTS runs CERT on each certificate of the body's ``OSet``, in the order the body lists
them (``StrictSeq.fromStrict (txBody ^. certsTxBodyL)``, Conway Rules/Ledger.hs:410), each
judged against the state the previous ones left. Haskell writes the fold as a left
recursion (CERTS of all but the last certificate, then CERT of the last), and that
recursion decides the order of the failures in the ``ApplyTxError``; vibe runs the same
recursion as a loop (``Rule.trans_snoc_fold``), failure for failure.

The module also holds the voting-state helpers Haskell exports from it, which LEDGER
applies to the certificate state before CERTS (Conway Rules/Ledger.hs:399-403):

* ``updateDormantDRepExpiries``: a transaction with proposals ends the dormant period,
  every DRep's expiry is pushed back by the dormant epochs and the counter is reset;
* ``updateVotingDRepExpiries``: every DRep voting in the transaction has its expiry
  renewed;
* ``updateDormantDRepExpiry``: the ``VState`` part of the first, also used by
  ``queryDRepState`` (``ledger/api/state_query.py``).

The withdrawal checks and the draining of withdrawn accounts are LEDGER's in
cardano-ledger 8af7a3a9 (``testIncompleteAndMissingWithdrawals``,
``validateWithdrawalsDelegated``, ``drainAccounts``; Conway Rules/Ledger.hs:388-403); the
account functions they use are ``ledger.core.state.account``'s.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Conway.Rules.Certs``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Certs.hs):
``CertsEnv`` :89-96, ``ConwayCertsPredFailure`` :113-116 with its CBOR :157-175,
``ConwayCertsEvent`` :147-148, the ``STS`` instance :177-200, ``conwayCertsTransition``
:202-225, ``updateDormantDRepExpiries`` :227-245, ``updateVotingDRepExpiries`` :247-272,
the ``Embed CERT CERTS`` instance :274-284 and ``updateDormantDRepExpiry`` :286-307.

Nothing on the live path calls this rule before checkpoint C2; LEDGER (M7.4.21) embeds it.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import Credential
from vibe.cardano.ledger.eras.conway.governance.procedures import DRepVoter, GovPurposeId
from vibe.cardano.ledger.eras.conway.governance.proposals import GovActionState
from vibe.cardano.ledger.eras.conway.governance.state import Committee
from vibe.cardano.ledger.eras.conway.rules.cert import (
    CERT,
    CertEnv,
    enc_conway_cert_pred_failure,
)
from vibe.cardano.ledger.eras.conway.rules.govcert import compute_drep_expiry
from vibe.cardano.ledger.small_steps import STS, TRC, Rule

__all__ = [
    "CERTS",
    "CertEvent",
    "CertFailure",
    "CertsEnv",
    "ConwayCertsPredFailure",
    "conway_certs_transition",
    "enc_conway_certs_pred_failure",
    "update_dormant_drep_expiries",
    "update_dormant_drep_expiry",
    "update_voting_drep_expiries",
]

_W64 = 2**64


@dataclass(frozen=True, slots=True)
class CertsEnv:
    """``data CertsEnv era = CertsEnv {certsPParams, certsCurrentEpoch,
    certsCurrentCommittee, certsCommitteeProposals}`` (Certs.hs:89-96).

    LEDGER builds it from the parameters, the current epoch, the gov state's committee
    and ``proposalsWithPurpose grCommitteeL`` of its proposals (Ledger.hs:380-385, 408).
    """

    certs_pparams: Any
    certs_current_epoch: int
    certs_current_committee: Committee | None
    certs_committee_proposals: Mapping[GovPurposeId, GovActionState]


@dataclass(frozen=True, slots=True)
class CertFailure:
    """``newtype ConwayCertsPredFailure era = CertFailure (PredicateFailure (EraRule
    "CERT" era))`` (Certs.hs:113-116). CBOR tag 1.
    """

    failure: Any


ConwayCertsPredFailure = CertFailure
"""``ConwayCertsPredFailure`` has the one constructor (Certs.hs:113-116)."""


@dataclass(frozen=True, slots=True)
class CertEvent:
    """``newtype ConwayCertsEvent era = CertEvent (Event (EraRule "CERT" era))``
    (Certs.hs:147-148).
    """

    event: Any


def enc_conway_certs_pred_failure(e: Encoder, f: ConwayCertsPredFailure) -> None:
    """``EncCBOR (ConwayCertsPredFailure era)``: ``Sum CertFailure 1 !> To x``
    (Certs.hs:157-165): ``[1, cert failure]``.
    """
    if not isinstance(f, CertFailure):
        raise TypeError(f"not a ConwayCertsPredFailure: {f!r}")
    e.encode_list_len(2), e.encode_word(1)
    enc_conway_cert_pred_failure(e, f.failure)


# -- the rule ------------------------------------------------------------------------------


def _cert_ctx(env: CertsEnv, state: Any, cert: Any) -> TRC[Any, Any, Any]:
    """``TRC (CertEnv pp currentEpoch committee committeeProposals, certState', txCert)``."""
    cert_env = CertEnv(
        env.certs_pparams,
        env.certs_current_epoch,
        env.certs_current_committee,
        env.certs_committee_proposals,
    )
    return TRC(cert_env, state, cert)


def conway_certs_transition(r: Rule) -> Any:
    """``conwayCertsTransition`` (Certs.hs:202-225)::

        case certificates of
          Empty -> pure certState
          gamma :|> txCert -> do
            certState' <- trans @(CERTS era) $ TRC (env, certState, gamma)
            trans @(EraRule "CERT" era) $ TRC (CertEnv ..., certState', txCert)

    Environment :class:`CertsEnv`; state the ``ConwayCertState``; signal the
    certificates as a sequence in body order. The recursion is
    :meth:`Rule.trans_snoc_fold`, which yields the same state, failures and events.
    """
    ctx = r.judgment_context()
    return r.trans_snoc_fold(CERTS, CERT, ctx.env, ctx.state, tuple(ctx.signal), _cert_ctx)


class CERTS(STS):
    """``instance STS (CERTS era)`` (Certs.hs:177-200).

    Environment :class:`CertsEnv`; state ``CertState`` (``ConwayCertState``); signal
    ``Seq (TxCert era)``; ``PredicateFailure`` :data:`ConwayCertsPredFailure`; ``Event``
    :class:`CertEvent`; ``BaseM`` is ``ShelleyBase``.
    """

    name = "CERTS"

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``transitionRules = [conwayCertsTransition]``."""
        return (conway_certs_transition,)

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        """``Embed CERT CERTS``: ``wrapFailed = CertFailure`` (Certs.hs:274-284); the
        self-embedding is the identity (small-steps Extended.hs:279).
        """
        if sub is CERT:
            return CertFailure(failure)
        return super().wrap_failed(sub, failure)

    @classmethod
    def wrap_event(cls, sub: type[STS], event: Any) -> Any:
        """``wrapEvent = CertEvent`` (Certs.hs:283)."""
        if sub is CERT:
            return CertEvent(event)
        return super().wrap_event(sub, event)


# -- the DRep-expiry helpers LEDGER applies before CERTS -------------------------------------


def update_dormant_drep_expiry(current_epoch: int, vstate: Any) -> Any:
    """``updateDormantDRepExpiry`` (Certs.hs:286-307).

    Unchanged when ``vsNumDormantEpochs`` is 0. Otherwise the counter goes to 0 and each
    DRep's expiry becomes ``expiry + numDormantEpochs`` (``binOpEpochNo (+)``, ``Word64``)
    unless that is before ``current_epoch``, in which case the expiry is kept.
    ``Map.map`` over the DReps is one ``apply_delta`` of the DReps whose expiry changes
    (the others map to themselves).
    """
    dormant = vstate.vs_num_dormant_epochs
    if dormant == 0:
        return vstate
    delta = {}
    for cred, st in vstate.vs_dreps.items():
        actual = (dormant + st.drep_expiry) % _W64
        if actual >= current_epoch and actual != st.drep_expiry:
            delta[cred] = dataclasses.replace(st, drep_expiry=actual)
    dreps = vstate.vs_dreps
    if delta:
        dreps = dreps.copy()
        dreps.apply_delta(delta)
    return dataclasses.replace(vstate, vs_dreps=dreps, vs_num_dormant_epochs=0)


def _body(tx: Any) -> Any:
    """``tx ^. bodyTxL``'s typed fields: a ``ConwayTx``'s ``body.raw``; a body view's
    ``raw``; or the ``ConwayTxBodyRaw`` itself.
    """
    body = getattr(tx, "body", tx)
    return getattr(body, "raw", body)


def update_dormant_drep_expiries(tx: Any, current_epoch: int, cert_state: Any) -> Any:
    """``updateDormantDRepExpiries`` (Certs.hs:227-245): ``updateDormantDRepExpiry`` on
    the ``VState`` when the transaction has proposal procedures, else nothing.
    """
    if not _body(tx).proposal_procedures:
        return cert_state
    vs = update_dormant_drep_expiry(current_epoch, cert_state.vstate)
    return dataclasses.replace(cert_state, conway_cert_v_state=vs)


def update_voting_drep_expiries(
    tx: Any, current_epoch: int, drep_activity: Any, cert_state: Any
) -> Any:
    """``updateVotingDRepExpiries`` (Certs.hs:247-272).

    For every ``DRepVoter`` of the transaction's voting procedures (``Map.foldlWithKey'``
    over the voters), ``Map.adjust (drepExpiryL .~ computeDRepExpiry drepActivity
    currentEpoch numDormantEpochs)``: a voter that is not a registered DRep is skipped.
    ``numDormantEpochs`` is read from the state given (after
    ``updateDormantDRepExpiries``, which resets it when the transaction has proposals).
    """
    vs = cert_state.vstate
    expiry = compute_drep_expiry(drep_activity, current_epoch, vs.vs_num_dormant_epochs)
    dreps = vs.vs_dreps
    delta: dict[Credential, Any] = {}
    for voter in _body(tx).voting_procedures.procedures:
        if isinstance(voter, DRepVoter):
            st = dreps.get(voter.credential)
            if st is not None:
                delta[voter.credential] = dataclasses.replace(st, drep_expiry=expiry)
    if not delta:
        return cert_state
    m = dreps.copy()
    m.apply_delta(delta)
    return dataclasses.replace(cert_state, conway_cert_v_state=dataclasses.replace(vs, vs_dreps=m))
