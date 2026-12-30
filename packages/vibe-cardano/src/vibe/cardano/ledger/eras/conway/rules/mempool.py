"""Conway's MEMPOOL rule: the checks a transaction meets only on its way into the mempool,
then LEDGER.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9), from
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Mempool.hs
(``M`` below): ``instance STS (MEMPOOL era)`` (M:67-94), ``mempoolTransition``
(M:96-143) and ``Embed LEDGER MEMPOOL`` (M:145-177: ``wrapFailed = id``,
``wrapEvent = id``; MEMPOOL's failure and event types are LEDGER's).

* ``notAllSpent``: some spending input is still in the UTxO, else
  ``ConwayMempoolFailure "All inputs are spent. Transaction has probably already been
  included"``;
* ``whenFailureFreeDefault ledgerState``: after a failure the state is returned and
  nothing else runs;
* before PV 11 (``hardforkConwayDisallowUnelectedCommitteeFromVoting``), votes of hot
  credentials no elected member authorized fail with ``ConwayMempoolFailure`` and
  ``"Unelected committee members are not allowed to cast votes: "`` followed by
  Haskell's ``show`` of the credentials (``NE.toList`` of the ``Set``: ascending);
* ``trans @LEDGER``.

The node's mempool runs it on every transaction since the mempool cutover (M7.8.9).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from vibe.cardano.ledger.small_steps import STS, TRC, Rule

__all__ = [
    "ALL_INPUTS_SPENT",
    "MEMPOOL",
    "UNELECTED_VOTERS_PREFIX",
    "mempool_transition",
]

ALL_INPUTS_SPENT = "All inputs are spent. Transaction has probably already been included"
"""The text of the duplicate check (M:117-123)."""

UNELECTED_VOTERS_PREFIX = "Unelected committee members are not allowed to cast votes: "
"""The prefix of the unelected-voters text (M:133)."""


def mempool_transition(r: Rule) -> Any:
    """``mempoolTransition`` (M:96-143)."""
    from vibe.cardano.ledger.core.credential import cred_ord
    from vibe.cardano.ledger.eras.conway.era import (
        hardfork_conway_disallow_unelected_committee_from_voting,
    )
    from vibe.cardano.ledger.eras.conway.rules.gov import unelected_committee_voters
    from vibe.cardano.ledger.eras.conway.rules.ledger import (
        LEDGER,
        ConwayMempoolFailure,
        show_credential,
    )

    ctx = r.judgment_context()
    env, state, st_ann_tx = ctx.env, ctx.state, ctx.signal
    tx = st_ann_tx.tx
    utxo = state.ls_utxo_state.utxos_utxo.un_utxo
    not_all_spent = any(i in utxo for i in tx.body.raw.spend_inputs)
    r.check(not_all_spent, ConwayMempoolFailure(ALL_INPUTS_SPENT))

    def rest() -> Any:
        if not hardfork_conway_disallow_unelected_committee_from_voting(
            env.ledger_pp.cpp_protocol_version
        ):
            gov_state = state.ls_utxo_state.utxos_gov_state
            unelected = unelected_committee_voters(
                gov_state.cgs_committee,
                state.ls_cert_state.vstate.vs_committee_state,
                tx.body.raw.voting_procedures,
            )
            r.fail_on_non_empty(
                sorted(unelected, key=cred_ord),
                lambda ne: ConwayMempoolFailure(
                    UNELECTED_VOTERS_PREFIX + "[" + ",".join(show_credential(c) for c in ne) + "]"
                ),
            )
        return r.trans(LEDGER, TRC(env, state, st_ann_tx))

    return r.when_failure_free_default(state, rest)


class MEMPOOL(STS):
    """``instance STS (MEMPOOL ConwayEra)`` (M:67-94): LEDGER's environment, state, signal,
    failure and event types; ``transitionRules = [mempoolTransition]``.
    """

    name = "MEMPOOL"

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        return (mempool_transition,)

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        """``Embed LEDGER MEMPOOL``: ``wrapFailed = id`` (M:176)."""
        from vibe.cardano.ledger.eras.conway.rules.ledger import LEDGER

        if sub is LEDGER:
            return failure
        return super().wrap_failed(sub, failure)

    @classmethod
    def wrap_event(cls, sub: type[STS], event: Any) -> Any:
        """``wrapEvent = id`` (M:177)."""
        from vibe.cardano.ledger.eras.conway.rules.ledger import LEDGER

        if sub is LEDGER:
            return event
        return super().wrap_event(sub, event)
