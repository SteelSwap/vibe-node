"""An Imp-style harness through GOV, CERTS, RATIFY and EPOCH (M7.4.17, M7.4.11).

Haskell's Imp tests (cardano-ledger 8af7a3a9, eras/conway/impl/testlib/Test/Cardano/
Ledger/Conway/ImpTest.hs) submit whole transactions through LEDGER (``submitTx`` is
``tryRunImpRule @"LEDGER"``, not MEMPOOL, so the pre-PV 11 mempool check on unelected
committee voters does not apply) and pass epochs through TICK. LEDGER is M7.4.21's, so
here a transaction is one of its two governance halves, each run with vibe's rule on the
``NewEpochState``:

* certificates: vibe's CERTS (with GOVCERT) through the test-only stand-in
  (``vibe.tools.oracle.certs_standin.apply_certs``), with the gov state's committee and
  proposals as ``CertsEnv`` gets them (Ledger.hs:405-428);
* proposals and votes: vibe's GOV (``GovEnv`` from the state: the current epoch,
  ``curPParams``, the constitution's guardrails hash, the cert state and the committee,
  Ledger.hs:429-436), its new proposals written back to the gov state.

``pass_epoch`` is TICK's solidification of the predicted parameters, then Conway's EPOCH
plus NEWEPOCH's ``nesPd`` step (``_boundary.boundary``): SNAP, the running DRep pulser finished (vibe's RATIFY), ENACT, the proposals' enactment
and expiry, and a fresh pulser for the next epoch. The starting state (accounts with
UTxO stake, DReps, pools, the Imp genesis committee and governance parameters) is
:class:`test_ratify_active_voting_stake.Imp`'s.

The queries are the Imp helpers': ``isCommitteeAccepted`` (ImpTest.hs:1212-1220) on
``getRatifyEnvAndState`` (:1178-1190: ``reCurrentEpoch = eNo - 1`` and the current
committee state, ImpTest.hs:1030-1050), ``getCommitteeMembers``,
``getLastEnactedHardForkInitiation``/``getLastEnactedCommittee`` (the proposals' roots).
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Mapping, Sequence
from typing import Any

from vibe.cardano.core_types import TxId
from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state.cert_state import CommitteeHotCredential
from vibe.cardano.ledger.core.state.governance import solidify_future_pparams
from vibe.cardano.ledger.eras.conway.governance.enact import RatifyState
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    GovAction,
    GovActionId,
    ProposalProcedure,
    Vote,
    VotingProcedure,
    VotingProcedures,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    proposals_lookup_id,
    to_prev_gov_action_ids,
)
from vibe.cardano.ledger.eras.conway.governance.state import mk_enact_state
from vibe.cardano.ledger.eras.conway.rules.gov import GovEnv, GovSignal
from vibe.cardano.ledger.eras.conway.rules.ratify import committee_accepted
from vibe.cardano.ledger.eras.conway.tx_cert import ConwayAuthCommitteeHotKey
from vibe.cardano.ledger.small_steps import TRC, apply_sts_opts
from vibe.tools.oracle.certs_standin import apply_certs

from ..shelley._boundary import boundary, with_ledger
from . import _gov
from . import _ratify as g

ANCHOR = Anchor("", bytes(32))


class ImpEpoch:
    """A ``NewEpochState`` moved by GOV, CERTS and EPOCH, as an Imp test moves it."""

    def __init__(self, nes: Any) -> None:
        self.nes = nes
        self._txs = 0

    # -- state access -------------------------------------------------------------

    @property
    def gov(self) -> Any:
        return self.nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state

    @property
    def cert_state(self) -> Any:
        return self.nes.nes_es.es_l_state.ls_cert_state

    @property
    def pparams(self) -> Any:
        return self.gov.cgs_cur_pparams

    @property
    def epoch(self) -> int:
        return self.nes.nes_el

    def _set_proposals(self, props: Any) -> None:
        self.nes = with_ledger(self.nes, gov=dataclasses.replace(self.gov, cgs_proposals=props))

    def _next_tx_id(self) -> TxId:
        self._txs += 1
        return TxId(hashlib.blake2b(f"imp-epoch-{self._txs}".encode(), digest_size=32).digest())

    # -- transactions ---------------------------------------------------------------

    def submit_certs(self, *certs: Any) -> None:
        """A certificate-only transaction (``submitTx_``): CERTS with GOVCERT."""
        cs, failures, _ = apply_certs(
            self.pparams,
            self.epoch,
            self.cert_state,
            certs,
            committee=self.gov.cgs_committee,
            proposals=self.gov.cgs_proposals,
        )
        assert failures == (), failures
        es = self.nes.nes_es
        ls = dataclasses.replace(es.es_l_state, ls_cert_state=cs)
        self.nes = dataclasses.replace(self.nes, nes_es=dataclasses.replace(es, es_l_state=ls))

    def run_gov(
        self,
        proposals: Sequence[ProposalProcedure] = (),
        votes: Mapping[Any, Mapping[GovActionId, Vote]] | None = None,
    ) -> tuple[TxId, list[Any]]:
        """GOV on one transaction; the state moves on only if it is accepted."""
        tx_id = self._next_tx_id()
        vps = VotingProcedures(
            {
                v: {a: VotingProcedure(vote, None) for a, vote in vs.items()}
                for v, vs in (votes or {}).items()
            }
        )
        env = GovEnv(
            tx_id,
            self.epoch,
            self.pparams,
            self.gov.cgs_constitution.guardrails_script_hash,
            self.cert_state,
            self.gov.cgs_committee,
        )
        sig = GovSignal(vps, tuple(proposals), ())
        (props, failures), _ = apply_sts_opts(
            _gov.LEDGER, _gov.OPTS, TRC(env, self.gov.cgs_proposals, sig), _gov.Base()
        )
        if not failures:
            self._set_proposals(props)
        return tx_id, list(failures)

    def submit_gov_action(self, action: GovAction, return_to: Any) -> GovActionId:
        """``submitGovAction``: one proposal with the current deposit, its deposit returned
        to the registered account ``return_to``.
        """
        proposal = ProposalProcedure(
            Coin(self.pparams.cpp_gov_action_deposit.un_compact_coin),
            AccountAddress(0, AccountId(return_to)),
            action,
            ANCHOR,
        )
        tx_id, failures = self.run_gov([proposal])
        assert failures == [], failures
        return GovActionId(tx_id, 0)

    def submit_vote(self, voter: Any, gaid: GovActionId, vote: Vote = Vote.VOTE_YES) -> list[Any]:
        """``submitVote``: the failures (empty when the vote is recorded)."""
        return self.run_gov(votes={voter: {gaid: vote}})[1]

    def submit_yes_vote(self, voter: Any, gaid: GovActionId) -> None:
        """``submitYesVote_``."""
        failures = self.submit_vote(voter, gaid)
        assert failures == [], failures

    def register_committee_hot_key(self, cold: Any, hot: Any) -> Any:
        """``registerCommitteeHotKey``: ``AuthCommitteeHotKeyTxCert`` through GOVCERT."""
        self.submit_certs(ConwayAuthCommitteeHotKey(cold, hot))
        assert self.cert_state.vstate.vs_committee_state.cs_committee_creds[
            cold
        ] == CommitteeHotCredential(hot)
        return hot

    def pass_epoch(self, n: int = 1) -> None:
        """``passEpoch``/``passNEpochs``: TICK's ``solidifyNextEpochPParams`` past the slot
        of no return (Shelley Rules/Tick.hs:141-156; the Imp ticks through every slot),
        then the boundary. Without the first step a ratified ``ParameterChange`` or
        ``HardForkInitiation`` would never reach ``curPParams``: EPOCH takes
        ``nextEpochPParams``, which reads only a solidified (definite) update
        (Conway Rules/Epoch.hs:327, ``knownFuturePParams``,
        cardano-ledger-core State/Governance.hs:111-133).
        """
        for _ in range(n):
            gov = self.gov
            solid = solidify_future_pparams(gov.cgs_future_pparams)
            if solid is not gov.cgs_future_pparams:
                self.nes = with_ledger(
                    self.nes, gov=dataclasses.replace(gov, cgs_future_pparams=solid)
                )
            self.nes, _ = boundary(self.nes)

    # -- queries --------------------------------------------------------------------

    def committee_members(self) -> frozenset[Any]:
        """``getCommitteeMembers``."""
        c = self.gov.cgs_committee
        return frozenset() if c is None else frozenset(c.committee_members)

    def committee_expiry(self, cold: Any) -> int:
        """``getCCExpiry``."""
        return self.gov.cgs_committee.committee_members[cold]

    def cc_is_expired(self, cold: Any) -> bool:
        """``ccShouldBeExpired`` holds: ``curEpochNo > expiry`` (ImpTest.hs:1062-1070)."""
        return self.epoch > self.committee_expiry(cold)

    def gov_action(self, gaid: GovActionId) -> Any:
        gas = proposals_lookup_id(gaid, self.gov.cgs_proposals)
        assert gas is not None, gaid
        return gas

    def is_committee_accepted(self, gaid: GovActionId) -> bool:
        """``isCommitteeAccepted``: ``committeeAccepted`` on ``getRatifyEnvAndState``."""
        env = g.ratify_env(
            epoch=self.epoch - 1,
            committee_state=self.cert_state.vstate.vs_committee_state.cs_committee_creds,
        )
        rs = RatifyState(mk_enact_state(self.gov), (), frozenset(), False)
        return committee_accepted(env, rs, self.gov_action(gaid))

    def has_gov_action(self, gaid: GovActionId) -> bool:
        return proposals_lookup_id(gaid, self.gov.cgs_proposals) is not None

    def last_enacted(self, purpose: str) -> Any:
        """``getLastEnacted*``: the root of one purpose (``gr_hard_fork``, ...)."""
        return getattr(to_prev_gov_action_ids(self.gov.cgs_proposals.p_roots), purpose)

    def protocol_version(self) -> Any:
        return self.pparams.cpp_protocol_version
