"""The Conway CERT rule: one certificate, dispatched to DELEG, POOL or GOVCERT.

Every Conway certificate tag goes to exactly one sub-rule (``ConwayTxCert``'s three
constructors, flattened in ``tx_cert.py``): the delegation certificates (tags 0-2, 7-13)
to DELEG with the registered pools of the state CERT starts from, the pool certificates
(tags 3, 4) to POOL on the ``PState``, the governance certificates (tags 14-18) to
GOVCERT. The genesis-delegation and MIR tags (5, 6) never reach a rule: the certificate
decoder refuses them.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Conway.Rules.Cert``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Cert.hs):
``CertEnv`` :81-87, ``ConwayCertPredFailure`` :105-109, ``ConwayCertEvent`` :146-150,
the ``STS`` instance :164-192, ``certTransition`` :194-232, the ``Embed`` instances
:234-265 and the failure CBOR :267-281.

Nothing on the live path calls this rule before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.eras.conway.governance.procedures import GovPurposeId
from vibe.cardano.ledger.eras.conway.governance.proposals import GovActionState
from vibe.cardano.ledger.eras.conway.governance.state import Committee
from vibe.cardano.ledger.eras.conway.rules.deleg import (
    DELEG,
    ConwayDelegEnv,
    enc_conway_deleg_pred_failure,
)
from vibe.cardano.ledger.eras.conway.rules.govcert import (
    GOVCERT,
    ConwayGovCertEnv,
    enc_conway_gov_cert_pred_failure,
)
from vibe.cardano.ledger.eras.conway.tx_cert import (
    ConwayAuthCommitteeHotKey,
    ConwayDelegCert,
    ConwayRegCert,
    ConwayRegDelegCert,
    ConwayRegDRep,
    ConwayResignCommitteeColdKey,
    ConwayUnRegCert,
    ConwayUnRegDRep,
    ConwayUpdateDRep,
    RegPool,
    RetirePool,
)
from vibe.cardano.ledger.eras.shelley.rules.pool import (
    POOL,
    PoolEnv,
    enc_shelley_pool_pred_failure,
)
from vibe.cardano.ledger.small_steps import STS, TRC, Rule

__all__ = [
    "CERT",
    "CertEnv",
    "ConwayCertEvent",
    "ConwayCertPredFailure",
    "DelegFailure",
    "GovCertFailure",
    "PoolEvent",
    "PoolFailure",
    "cert_transition",
    "enc_conway_cert_pred_failure",
]

_DELEG_CERTS = (ConwayRegCert, ConwayUnRegCert, ConwayDelegCert, ConwayRegDelegCert)
_POOL_CERTS = (RegPool, RetirePool)
_GOV_CERTS = (
    ConwayRegDRep,
    ConwayUnRegDRep,
    ConwayUpdateDRep,
    ConwayAuthCommitteeHotKey,
    ConwayResignCommitteeColdKey,
)


@dataclass(frozen=True, slots=True)
class CertEnv:
    """``data CertEnv era = CertEnv {cePParams, ceCurrentEpoch, ceCurrentCommittee,
    ceCommitteeProposals}`` (Cert.hs:81-87); the fields as in ``ConwayGovCertEnv``.
    """

    ce_pparams: Any
    ce_current_epoch: int
    ce_current_committee: Committee | None
    ce_committee_proposals: Mapping[GovPurposeId, GovActionState]


# -- ConwayCertPredFailure (Cert.hs:105-109) and ConwayCertEvent (:146-150) ---------------


@dataclass(frozen=True, slots=True)
class DelegFailure:
    """``DelegFailure (PredicateFailure (EraRule "DELEG" era))``. CBOR tag 1."""

    failure: Any


@dataclass(frozen=True, slots=True)
class PoolFailure:
    """``PoolFailure (PredicateFailure (EraRule "POOL" era))``. CBOR tag 2."""

    failure: Any


@dataclass(frozen=True, slots=True)
class GovCertFailure:
    """``GovCertFailure (PredicateFailure (EraRule "GOVCERT" era))``. CBOR tag 3."""

    failure: Any


ConwayCertPredFailure = DelegFailure | PoolFailure | GovCertFailure
"""``data ConwayCertPredFailure era`` (Cert.hs:105-109), in constructor order."""


@dataclass(frozen=True, slots=True)
class PoolEvent:
    """``PoolEvent (Event (EraRule "POOL" era))``: the only CERT event (DELEG's and
    GOVCERT's are ``Void``, ``wrapEvent = absurd``, Cert.hs:240, 264).
    """

    event: Any


ConwayCertEvent = PoolEvent
"""``data ConwayCertEvent era`` (Cert.hs:146-150): ``DelegEvent`` and ``GovCertEvent``
carry ``Void`` and never occur."""


def enc_conway_cert_pred_failure(e: Encoder, f: ConwayCertPredFailure) -> None:
    """``EncCBOR (ConwayCertPredFailure era)``: ``Sum`` tags 1-3 (Cert.hs:267-281)."""
    e.encode_list_len(2)
    match f:
        case DelegFailure(x):
            e.encode_word(1)
            enc_conway_deleg_pred_failure(e, x)
        case PoolFailure(x):
            e.encode_word(2)
            enc_shelley_pool_pred_failure(e, x)
        case GovCertFailure(x):
            e.encode_word(3)
            enc_conway_gov_cert_pred_failure(e, x)
        case _:
            raise TypeError(f"not a ConwayCertPredFailure: {f!r}")


# -- the rule ---------------------------------------------------------------------------


def cert_transition(r: Rule) -> Any:
    """``certTransition`` (Cert.hs:194-232).

    The pools DELEG reads are ``psStakePools`` of the state CERT starts from; POOL runs
    on the ``PState`` alone and its result replaces it (``certPStateL .~``).
    """
    ctx = r.judgment_context()
    env, cert_state, c = ctx.env, ctx.state, ctx.signal
    pp = env.ce_pparams
    pstate = cert_state.pstate
    if isinstance(c, _DELEG_CERTS):
        return r.trans(DELEG, TRC(ConwayDelegEnv(pp, pstate.ps_stake_pools), cert_state, c))
    if isinstance(c, _POOL_CERTS):
        new_pstate = r.trans(POOL, TRC(PoolEnv(env.ce_current_epoch, pp), pstate, c))
        return _with_pstate(cert_state, new_pstate)
    if isinstance(c, _GOV_CERTS):
        gov_env = ConwayGovCertEnv(
            pp, env.ce_current_epoch, env.ce_current_committee, env.ce_committee_proposals
        )
        return r.trans(GOVCERT, TRC(gov_env, cert_state, c))
    raise TypeError(f"CERT signal is a ConwayTxCert, not {type(c).__name__}")


def _with_pstate(cert_state: Any, pstate: Any) -> Any:
    """``certState & certPStateL .~ newPState``."""
    import dataclasses

    if pstate is cert_state.pstate:
        return cert_state
    return dataclasses.replace(cert_state, conway_cert_p_state=pstate)


class CERT(STS):
    """``instance STS (CERT era)`` (Cert.hs:164-192).

    Environment :class:`CertEnv`; state ``CertState`` (``ConwayCertState``); signal one
    ``ConwayTxCert``; ``PredicateFailure`` :data:`ConwayCertPredFailure`; ``Event``
    :data:`ConwayCertEvent`; ``BaseM`` is ``ShelleyBase`` (POOL reads ``networkId``).
    """

    name = "CERT"

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``transitionRules = [certTransition]``."""
        return (cert_transition,)

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        """``Embed DELEG CERT``, ``Embed POOL CERT``, ``Embed GOVCERT CERT``
        (``wrapFailed``, Cert.hs:234-265).
        """
        if sub is DELEG:
            return DelegFailure(failure)
        if sub is POOL:
            return PoolFailure(failure)
        if sub is GOVCERT:
            return GovCertFailure(failure)
        return super().wrap_failed(sub, failure)

    @classmethod
    def wrap_event(cls, sub: type[STS], event: Any) -> Any:
        """``wrapEvent``: ``PoolEvent`` for POOL (Cert.hs:252); DELEG and GOVCERT have
        no events (``absurd``).
        """
        if sub is POOL:
            return PoolEvent(event)
        if sub in (DELEG, GOVCERT):
            raise TypeError(f"{sub.name} has no events (Void)")
        return super().wrap_event(sub, event)
