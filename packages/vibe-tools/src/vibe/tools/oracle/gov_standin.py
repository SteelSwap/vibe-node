"""Test-only stand-ins for MEMPOOL and LEDGER around vibe's GOV rule.

Module m7.4.12 ports GOV; LEDGER and MEMPOOL are M7.4.21's. A transaction's GOV failures
reach ``applyTx``'s ``ApplyTxError`` through LEDGER (wrapped in ``ConwayGovFailure``)
and MEMPOOL, and each ``trans`` prepends the sub-rule's failures one by one (small-steps
Control/State/Transition/Extended.hs:725-733), so every level reverses the order once:
at the LEDGER level (what the Imp tests read) GOV's failures are in program order, in
the ``ApplyTxError`` (MEMPOOL) they are in reverse. These stand-ins reproduce only that.

* MEMPOOL (Conway Rules/Mempool.hs:126-143): before PV 11, votes by unelected committee
  members fail with ``ConwayMempoolFailure`` (tag 7, Ledger.hs:253) and the text
  ``"Unelected committee members are not allowed to cast votes: "`` followed by
  Haskell's ``show`` of the credentials (a mempool-only check: from PV 11 GOV makes it);
  then ``trans @LEDGER``. The duplicate check (``notAllSpent``, :115-123) passes for
  these transactions and is not reproduced.
* LEDGER (Conway Rules/Ledger.hs:405-428): ``trans @GOV`` with the ``GovEnv`` given,
  failures wrapped in ``ConwayGovFailure`` (CBOR tag 3, Ledger.hs:248). Nothing else
  runs: no UTXOW, no CERTS (the vector transactions have no certificates, so the
  post-CERTS certificate state is the ticked one).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.encoder import Encoder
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
    "ConwayGovFailure",
    "ConwayMempoolFailure",
    "Globals",
    "apply_gov",
    "enc_ledger_gov_failure",
    "show_credential",
]


@dataclass(frozen=True, slots=True)
class ConwayGovFailure:
    """``ConwayLedgerPredFailure``'s ``ConwayGovFailure`` (Ledger.hs:124, CBOR tag 3, :248)."""

    failure: Any


@dataclass(frozen=True, slots=True)
class ConwayMempoolFailure:
    """``ConwayLedgerPredFailure``'s ``ConwayMempoolFailure Text`` (Ledger.hs:128, tag 7)."""

    text: str


def show_credential(c: Any) -> str:
    """Haskell's derived ``Show (Credential kr)`` (Credential.hs:98-101):
    ``KeyHashObj (KeyHash {unKeyHash = "<hex>"})`` or ``ScriptHashObj (ScriptHash "<hex>")``.
    """
    from vibe.cardano.ledger.core.state_codec import cred_ord

    is_key, h = cred_ord(c)
    if is_key == 0:
        return f'ScriptHashObj (ScriptHash "{bytes(h).hex()}")'
    return f'KeyHashObj (KeyHash {{unKeyHash = "{bytes(h).hex()}"}})'


@dataclass(frozen=True)
class Globals:
    """The part of ``Globals`` GOV reads (``networkId``)."""

    network_id: Network = Network.TESTNET


class LEDGER(STS):
    name = "LEDGER"

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        from vibe.cardano.ledger.eras.conway.rules.gov import GOV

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
    from vibe.cardano.ledger.eras.conway.rules.gov import GOV

    ctx = r.judgment_context()
    return r.trans(GOV, TRC(ctx.env, ctx.state, ctx.signal))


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
    if not hardfork_conway_disallow_unelected_committee_from_voting(
        env.ge_pparams.cpp_protocol_version
    ):
        unelected = unelected_committee_voters(
            env.ge_committee,
            env.ge_cert_state.vstate.vs_committee_state,
            ctx.signal.gs_voting_procedures,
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


def apply_gov(
    env: Any, proposals: Any, signal: Any, network: Network = Network.TESTNET
) -> tuple[Any, tuple[ConwayGovFailure | ConwayMempoolFailure, ...], list[Any]]:
    """GOV through MEMPOOL: ``(proposals, failures, events)``, failures in
    ``ApplyTxError`` order.
    """
    (st, failures), events = apply_sts_opts(
        MEMPOOL, _OPTS, TRC(env, proposals, signal), Globals(network)
    )
    return st, failures, list(events)


def enc_ledger_gov_failure(e: Encoder, f: ConwayGovFailure | ConwayMempoolFailure) -> None:
    """``[3, failure]`` or ``[7, text]`` (``Sum ConwayGovFailure 3 !> To x``,
    ``Sum ConwayMempoolFailure 7 !> To t``, Ledger.hs:248, 253).
    """
    from vibe.cardano.ledger.eras.conway.rules.gov import enc_conway_gov_pred_failure

    e.encode_list_len(2)
    if isinstance(f, ConwayMempoolFailure):
        e.encode_word(7), e.encode_string(f.text)
        return
    e.encode_word(3)
    enc_conway_gov_pred_failure(e, f.failure)
