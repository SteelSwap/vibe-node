"""Test-only stand-ins for MEMPOOL, LEDGER, CERTS and CERT around vibe's DELEG and POOL.

Module m7.4.10 ports DELEG and POOL; the rules above them are other modules' (CERTS and
CERT: M7.4.11; LEDGER and MEMPOOL: M7.4.21). A transaction's failures reach
``applyTx``'s ``ApplyTxError`` through those levels, and each ``trans`` of a sub-rule
prepends the sub-rule's failures one by one (``Embed``, small-steps
Control/State/Transition/Extended.hs:725-733), so the order Haskell reports depends on
the nesting. These stand-ins reproduce only that: the nesting and the wrappers, with
vibe's small-steps interpreter, for certificate-only transactions.

* MEMPOOL (Conway Rules/Mempool.hs:136-143): ``trans @LEDGER``; its failure type is
  LEDGER's.
* LEDGER (Conway Rules/Ledger.hs:405-411): ``trans @CERTS``, failures wrapped in
  ``ConwayCertsFailure`` (CBOR tag 2, Ledger.hs:245-247). Nothing else runs: no
  withdrawals are drained (the transactions have none), no UTXOW, no GOV.
* CERTS (Conway Rules/Certs.hs:212-225): CERTS of all but the last certificate, then CERT
  of the last; CERT's failures wrapped in ``CertFailure`` (tag 1, Certs.hs:165).
* CERT (Conway Rules/Cert.hs:222-232): DELEG with ``ConwayDelegEnv pp (psStakePools)``
  of the state it starts from, or POOL with ``PoolEnv epoch pp`` on the ``PState``;
  failures wrapped in ``DelegFailure`` (tag 1) or ``PoolFailure`` (tag 2) (Cert.hs:279-281).
  GOVCERT certificates are not handled.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.base_types import Network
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

__all__ = [
    "CertFailure",
    "CertsEnv",
    "ConwayCertsFailure",
    "DelegFailure",
    "Globals",
    "PoolFailure",
    "apply_certs",
    "enc_ledger_failure",
]


@dataclass(frozen=True, slots=True)
class DelegFailure:
    """``ConwayCertPredFailure``'s ``DelegFailure`` (Cert.hs:279)."""

    failure: Any


@dataclass(frozen=True, slots=True)
class PoolFailure:
    """``ConwayCertPredFailure``'s ``PoolFailure`` (Cert.hs:280)."""

    failure: Any


@dataclass(frozen=True, slots=True)
class CertFailure:
    """``ConwayCertsPredFailure``'s ``CertFailure`` (Certs.hs:165)."""

    failure: DelegFailure | PoolFailure


@dataclass(frozen=True, slots=True)
class ConwayCertsFailure:
    """``ConwayLedgerPredFailure``'s ``ConwayCertsFailure`` (Ledger.hs:246)."""

    failure: CertFailure


@dataclass(frozen=True, slots=True)
class CertsEnv:
    """The part of ``CertsEnv`` DELEG and POOL read: the parameters and the epoch."""

    pparams: Any
    epoch: int


@dataclass(frozen=True)
class Globals:
    """The part of ``Globals`` POOL reads (``networkId``)."""

    network_id: Network = Network.TESTNET


def _is_pool_cert(cert: Any) -> bool:
    from vibe.cardano.ledger.eras.conway.tx_cert import RegPool, RetirePool

    return isinstance(cert, (RegPool, RetirePool))


class CERT(STS):
    name = "CERT"

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        from vibe.cardano.ledger.eras.conway.rules.deleg import DELEG
        from vibe.cardano.ledger.eras.shelley.rules.pool import POOL

        if sub is DELEG:
            return DelegFailure(failure)
        if sub is POOL:
            return PoolFailure(failure)
        return super().wrap_failed(sub, failure)

    @classmethod
    def wrap_event(cls, sub: type[STS], event: Any) -> Any:
        return event

    @classmethod
    def transition_rules(cls) -> Sequence[Any]:
        return (_cert,)


def _cert(r: Rule) -> Any:
    from vibe.cardano.ledger.eras.conway.rules.deleg import DELEG, ConwayDelegEnv
    from vibe.cardano.ledger.eras.shelley.rules.pool import POOL, PoolEnv
    from vibe.cardano.ledger.eras.shelley.rules.pool_reap import with_cert_state

    ctx = r.judgment_context()
    env, cs, cert = ctx.env, ctx.state, ctx.signal
    if _is_pool_cert(cert):
        ps = r.trans(POOL, TRC(PoolEnv(env.epoch, env.pparams), cs.pstate, cert))
        return with_cert_state(cs, pstate=ps)
    return r.trans(DELEG, TRC(ConwayDelegEnv(env.pparams, cs.pstate.ps_stake_pools), cs, cert))


class CERTS(STS):
    name = "CERTS"

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        if sub is CERT:
            return CertFailure(failure)
        return super().wrap_failed(sub, failure)

    @classmethod
    def wrap_event(cls, sub: type[STS], event: Any) -> Any:
        return event

    @classmethod
    def transition_rules(cls) -> Sequence[Any]:
        return (_certs,)


def _certs(r: Rule) -> Any:
    ctx = r.judgment_context()
    env, cs, certs = ctx.env, ctx.state, ctx.signal
    if not certs:
        return cs
    cs1 = r.trans(CERTS, TRC(env, cs, certs[:-1]))
    return r.trans(CERT, TRC(env, cs1, certs[-1]))


class LEDGER(STS):
    name = "LEDGER"

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        if sub is CERTS:
            return ConwayCertsFailure(failure)
        return super().wrap_failed(sub, failure)

    @classmethod
    def wrap_event(cls, sub: type[STS], event: Any) -> Any:
        return event

    @classmethod
    def transition_rules(cls) -> Sequence[Any]:
        return (_ledger,)


def _ledger(r: Rule) -> Any:
    ctx = r.judgment_context()
    return r.trans(CERTS, TRC(ctx.env, ctx.state, ctx.signal))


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
    ctx = r.judgment_context()
    return r.trans(LEDGER, TRC(ctx.env, ctx.state, ctx.signal))


_OPTS = ApplySTSOpts(AssertionPolicy.ASSERTIONS_OFF, VALIDATE_ALL, EventPolicy.EVENT_POLICY_RETURN)


def apply_certs(
    pparams: Any,
    epoch: int,
    cert_state: Any,
    certs: Sequence[Any],
    network: Network = Network.TESTNET,
) -> tuple[Any, tuple[ConwayCertsFailure, ...], list[Any]]:
    """The certificates through MEMPOOL: ``(state, failures, events)``, failures in
    ``ApplyTxError`` order.
    """
    (cs, failures), events = apply_sts_opts(
        MEMPOOL, _OPTS, TRC(CertsEnv(pparams, epoch), cert_state, tuple(certs)), Globals(network)
    )
    return cs, failures, list(events)


def enc_ledger_failure(e: Enc, f: ConwayCertsFailure) -> None:
    """``[2, [1, [1 | 2, failure]]]`` (Ledger.hs:246, Certs.hs:165, Cert.hs:279-280)."""
    from vibe.cardano.ledger.eras.conway.rules.deleg import enc_conway_deleg_pred_failure
    from vibe.cardano.ledger.eras.shelley.rules.pool import enc_shelley_pool_pred_failure

    inner = f.failure.failure
    e.list_len(2), e.word(2), e.list_len(2), e.word(1), e.list_len(2)
    if isinstance(inner, DelegFailure):
        e.word(1)
        enc_conway_deleg_pred_failure(e, inner.failure)
    else:
        e.word(2)
        enc_shelley_pool_pred_failure(e, inner.failure)
