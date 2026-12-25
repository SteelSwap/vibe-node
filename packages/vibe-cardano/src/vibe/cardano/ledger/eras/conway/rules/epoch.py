"""Conway's EPOCH rule: the epoch-boundary step NEWEPOCH runs after the reward update.

In Haskell order (``epochTransition``): SNAP takes the new mark snapshot and rotates
mark -> set -> go; POOLREAP promotes future pool parameters and retires pools; the DRep
pulser started at the previous boundary is finished (``extractDRepPulsingState``); the
enacted treasury withdrawals are paid to registered accounts; the enacted, expired and
superseded proposals leave the proposal forest and their deposits are refunded (to the
treasury when the return account is gone); the protocol parameters rotate (``cur`` from
``nextEpochPParams``, ``prev`` the old ``cur``, the future reset to a potential update);
the dormant-epoch counter and the committee hot keys are updated; the donations and
unclaimed deposits go to the treasury; the deposit pot is recomputed from the
obligations; HARDFORK runs when the protocol version changed; and a fresh DRep pulser
is started over the new state (``setFreshDRepPulsingState``, which ends with
``predictFuturePParams`` on its gov state).

Three choices are vibe's, none of them observable in the result:

* **HARDFORK is checked first.** Haskell runs HARDFORK after the rotation when
  ``cur.pv /= prev.pv`` (Epoch.hs:371-375): the new ``cur`` is ``nextEpochPParams
  govState0`` and the new ``prev`` the old ``cur`` (:327-328), so the condition is
  ``nextEpochPParams(gov0).pv /= gov0.cur.pv``, known before anything runs. HARDFORK
  is M7.4.23b's; :func:`epoch_transition_rule` raises
  ``NotImplementedError("m7.4.23b-hardfork")`` on it before any step runs, so no store
  group (the new mark, the pulser's copies) is built and then orphaned.
* **The store's bulk section.** When the accounts are store-backed (a
  ``SqliteStateMap``), the whole rule runs in one ``StateStore.bulk_section``: SNAP's
  mark and the fresh pulser's copies read the same account pages, so the WAL
  checkpoint and the page-cache drop happen once, at the end. The store is reached
  through the map's public ``node.lineage.store``, as ``drep_pulser.fresh_drep_pulser``
  does; nothing else of the store is touched.
* **RATIFY is the empty-signal base case** (``rules.ratify.ratify_transition``): the
  fresh pulser carries it, so a post-boundary state with no proposals left encodes; one
  with proposals raises ``NotImplementedError("m7.4.17-ratify-enact")`` when its pulser
  is finished (by the encoder, or by a forced ``predictFuturePParams``).

The gov state must be a typed ``ConwayGovState``; NEWEPOCH (``rules.new_epoch``) types
an undecoded one first. Nothing on the live node's accept/reject path calls this
module before checkpoint C2.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Conway.Rules.Epoch``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Epoch.hs):
``ConwayEpochEvent`` :112-126, the ``STS`` instance :146-181, ``returnProposalDeposits``
:183-197, ``updateNumDormantEpochs`` :201-205, ``applyEnactedWithdrawals`` :213-246,
``epochTransition`` :248-376 (the HARDFORK gate :371-375, ``setFreshDRepPulsingState``
:376), the ``Embed`` instances :378-421, ``updateCommitteeState`` :423-427.
``mkConwayCertState``: eras/conway/impl/src/Cardano/Ledger/Conway/State/CertState.hs:86-89.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from vibe.cardano.ledger.core.coin import (
    Coin,
    CompactCoin,
    add_compact_coin,
    compact_coin_or_error,
    sum_compact_coin,
)
from vibe.cardano.ledger.core.state.account import add_to_balance_accounts, is_account_registered
from vibe.cardano.ledger.core.state.cert_state import CommitteeState
from vibe.cardano.ledger.core.state.governance import PotentialPParamsUpdate, next_epoch_pparams
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
    extract_drep_pulsing_state,
    set_fresh_drep_pulsing_state,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import proposals_apply_enactment
from vibe.cardano.ledger.eras.conway.governance.state import ConwayGovState
from vibe.cardano.ledger.eras.conway.rules.ratify import ratify_transition
from vibe.cardano.ledger.eras.conway.state.cert_state import ConwayCertState
from vibe.cardano.ledger.eras.shelley.ledger_state import total_obligation
from vibe.cardano.ledger.eras.shelley.rules.pool_reap import POOLREAP, ShelleyPoolreapState
from vibe.cardano.ledger.eras.shelley.rules.snap import SNAP, SnapEnv
from vibe.cardano.ledger.small_steps import STS, TRC, Rule, STSFailures, apply_sts

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals
    from vibe.cardano.ledger.core.credential import Credential
    from vibe.cardano.ledger.core.state.account import Accounts
    from vibe.cardano.ledger.core.state.cert_state import DState
    from vibe.cardano.ledger.core.state.chain_account import ChainAccountState
    from vibe.cardano.ledger.eras.conway.governance.enact import EnactState, RatifyState
    from vibe.cardano.ledger.eras.conway.governance.procedures import GovActionId
    from vibe.cardano.ledger.eras.conway.governance.proposals import GovActionState, Proposals
    from vibe.cardano.ledger.eras.conway.governance.state import Committee
    from vibe.cardano.ledger.eras.conway.state.vstate import VState
    from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState

__all__ = [
    "EPOCH",
    "HARDFORK_PENDING",
    "EpochBoundaryRatifyState",
    "GovInfoEvent",
    "PoolReapEvent",
    "SnapEvent",
    "apply_enacted_withdrawals",
    "epoch_transition",
    "epoch_transition_rule",
    "hard_fork_pending",
    "return_proposal_deposits",
    "update_committee_state",
    "update_num_dormant_epochs",
]

HARDFORK_PENDING = "m7.4.23b-hardfork"
"""The ``NotImplementedError`` message of a boundary that changes the protocol version."""


# ---------------------------------------------------------------------------
# Events (ConwayEpochEvent, Epoch.hs:112-126)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PoolReapEvent:
    """``PoolReapEvent (Event (EraRule "POOLREAP" era))``: POOLREAP's ``RetiredPools``."""

    event: Any


@dataclass(frozen=True, slots=True)
class SnapEvent:
    """``SnapEvent (Event (EraRule "SNAP" era))``: SNAP's ``StakeDistEvent``."""

    event: Any


@dataclass(frozen=True, slots=True)
class EpochBoundaryRatifyState:
    """``EpochBoundaryRatifyState (RatifyState era)``: the ratify state the boundary applied."""

    ratify_state: RatifyState


@dataclass(frozen=True, slots=True)
class GovInfoEvent:
    """``GovInfoEvent``: enacted, removed-by-enactment, expired, unclaimed (Epoch.hs:116-124).

    Haskell's three ``Set (GovActionState era)`` are ``Set.fromList . Map.elems``. The
    ``Ord`` of ``GovActionState`` is derived (Governance/Procedures.hs:232-241) and its
    first field is ``gasId``, unique within each map, so the set's order is the
    ``GovActionId`` order: the tuples here are in exactly Haskell's order.
    """

    enacted: Sequence[GovActionState]
    removed_due_to_enactment: Sequence[GovActionState]
    expired: Sequence[GovActionState]
    unclaimed: Mapping[GovActionId, Coin]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _coin(c: Coin | int) -> Coin:
    # ``pProcDeposit`` is a Coin; the procedure wire type may hold it as a plain int.
    return c if isinstance(c, Coin) else Coin(int(c))


def return_proposal_deposits(
    removed: Mapping[GovActionId, GovActionState], accounts: Accounts
) -> tuple[Accounts, dict[GovActionId, Coin]]:
    """Refund removed proposals' deposits to their return accounts; collect the rest.

    ``foldr'`` over ``removed`` (a ``Map``, so in descending ``GovActionId`` order):
    each ``gasDeposit`` is added (``Word64`` ``<>``, ``compactCoinOrError``) to the
    balance of the return address's credential when that account is registered
    (``updateLookupAccountState`` finds it), otherwise it is recorded under the
    action's ``gasId`` in the ``unclaimed`` map, which EPOCH adds to the treasury. The
    refunds are one ``with_delta``; with none, the accounts are returned as they are.

    Haskell: Cardano.Ledger.Conway.Rules.Epoch.returnProposalDeposits (Epoch.hs:183-197).
    """
    current = accounts.accounts_map
    delta: dict[Credential, Any] = {}
    unclaimed: dict[GovActionId, Coin] = {}
    for gai in sorted(removed, reverse=True):
        gas = removed[gai]
        pp = gas.gas_proposal_procedure
        cred = pp.return_addr.account_id.credential
        state = delta[cred] if cred in delta else current.get(cred)
        if state is not None:
            refund = compact_coin_or_error(_coin(pp.deposit))
            delta[cred] = dataclasses.replace(
                state, balance=add_compact_coin(state.balance, refund)
            )
        else:
            unclaimed[gas.gas_id] = _coin(pp.deposit)
    new_accounts = accounts.with_delta(delta) if delta else accounts
    return new_accounts, {k: unclaimed[k] for k in sorted(unclaimed)}


def update_num_dormant_epochs(e: int, ps: Proposals, vs: VState) -> VState:
    """``succ vsNumDormantEpochs`` unless some proposal has ``e <= gasExpiresAfter``.

    ``e`` is the epoch being entered and ``ps`` the proposals left after enactment
    (``null (OMap.filter ((currentEpoch <=) . gasExpiresAfter) (ps ^. pPropsL))``: no
    proposal can still be voted on).

    Haskell: Cardano.Ledger.Conway.Rules.Epoch.updateNumDormantEpochs (Epoch.hs:201-205).
    """
    if any(e <= gas.gas_expires_after for gas in ps.p_props.values()):
        return vs
    return dataclasses.replace(vs, vs_num_dormant_epochs=vs.vs_num_dormant_epochs + 1)


def apply_enacted_withdrawals(
    cas: ChainAccountState, dstate: DState, ens: EnactState
) -> tuple[ChainAccountState, DState, EnactState]:
    """Pay the enacted treasury withdrawals to registered accounts.

    Only ``ensWithdrawals`` entries whose credential is registered are paid
    (``Map.mapMaybeWithKey``; ``compactCoinOrError`` runs on the registered ones only);
    the treasury drops (``Integer`` ``<->``) by ``fromCompact`` of their
    ``CompactCoin`` ``fold`` (a ``Word64`` sum) and the balances rise by them
    (``addToBalanceAccounts``); unregistered withdrawals stay in the treasury. The
    returned enact state has ``ensWithdrawals = {}`` and ``ensTreasury = mempty``.

    Haskell: Cardano.Ledger.Conway.Rules.Epoch.applyEnactedWithdrawals (Epoch.hs:213-246).
    """
    accounts = dstate.ds_accounts
    successful: dict[Credential, CompactCoin] = {
        cred: compact_coin_or_error(_coin(w))
        for cred, w in ens.ens_withdrawals.items()
        if is_account_registered(cred, accounts)
    }
    total = sum_compact_coin(successful.values()).un_compact_coin
    cas2 = dataclasses.replace(cas, cas_treasury=cas.cas_treasury - Coin(total))
    # ``addToBalanceAccounts`` of an empty map is the identity: no new accounts version.
    ds2 = (
        dataclasses.replace(dstate, ds_accounts=add_to_balance_accounts(successful, accounts))
        if successful
        else dstate
    )
    ens2 = dataclasses.replace(ens, ens_withdrawals={}, ens_treasury=Coin(0))
    return cas2, ds2, ens2


def update_committee_state(committee: Committee | None, cs: CommitteeState) -> CommitteeState:
    """Keep the hot-key authorizations of committee members only.

    ``CommitteeState (Map.intersection creds (foldMap' committeeMembers committee))``:
    an expired member is still a member and keeps its entry; ``SNothing`` (``None``)
    wipes every entry. The kept entries stay in ``creds``' order.

    Haskell: Cardano.Ledger.Conway.Rules.Epoch.updateCommitteeState (Epoch.hs:423-427).
    """
    members: Mapping[Credential, int] = {} if committee is None else committee.committee_members
    return CommitteeState({c: a for c, a in cs.cs_committee_creds.items() if c in members})


def hard_fork_pending(gov_state: ConwayGovState) -> bool:
    """Whether EPOCH would run HARDFORK: ``(nextEpochPParams gov).pv /= gov.cur.pv``.

    After the rotation ``cur = nextEpochPParams govState0`` and ``prev = curPParams``
    (Epoch.hs:327-328), so the gate ``curPv /= prevPv`` (:371-375) is this. The old
    ``prev`` plays no part: the boundary after a hard fork, where ``prev.pv /= cur.pv``
    and there is no definite update, does not run HARDFORK again. A
    ``PotentialPParamsUpdate`` is not forced (``nextEpochPParams`` reads only a
    ``DefinitePParamsUpdate``).
    """
    new_pv = next_epoch_pparams(gov_state).cpp_protocol_version
    return new_pv != gov_state.cur_pparams.cpp_protocol_version


def _state_store(es: EpochState) -> Any:
    """The ``StateStore`` behind ``es``' accounts, or ``None`` for in-memory accounts."""
    from vibe.cardano.ledger.state_store.views import SqliteStateMap

    accounts = es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map
    if isinstance(accounts, SqliteStateMap):
        return accounts.node.lineage.store
    return None


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------


def epoch_transition_rule(r: Rule) -> EpochState:
    """``epochTransition`` (Epoch.hs:248-376) as the transition rule of :class:`EPOCH`.

    Environment ``()``; state the epoch state after the reward update; signal the epoch
    being entered; the ``Globals`` come from ``liftSTS``. The HARDFORK pre-check and the
    store's ``bulk_section`` are described in the module docstring.
    """
    ctx = r.judgment_context()
    es0, e_no = ctx.state, ctx.signal
    gov0 = es0.es_l_state.ls_utxo_state.utxos_gov_state
    if not isinstance(gov0, ConwayGovState):
        raise TypeError(f"EPOCH needs a typed ConwayGovState, not {type(gov0).__name__}")
    if hard_fork_pending(gov0):
        raise NotImplementedError(HARDFORK_PENDING)
    store = _state_store(es0)
    if store is None:
        return _epoch_body(r, es0, e_no)
    return store.bulk_section(lambda: _epoch_body(r, es0, e_no))


def _epoch_body(r: Rule, epoch_state0: EpochState, e_no: int) -> EpochState:
    """The steps of ``epochTransition`` in Haskell order (Epoch.hs:283-376)."""
    # :283-288
    ledger_state0 = epoch_state0.es_l_state
    chain_account_state0 = epoch_state0.es_chain_account_state
    utxo_state0 = ledger_state0.ls_utxo_state
    gov_state0: ConwayGovState = utxo_state0.utxos_gov_state
    cur_pparams = gov_state0.cur_pparams
    cert_state0 = ledger_state0.ls_cert_state
    v_state = cert_state0.vstate

    # SNAP (:289-290), on the ledger state after the reward update.
    snapshots1 = r.trans(
        SNAP, TRC(SnapEnv(ledger_state0, cur_pparams), epoch_state0.es_snapshots, e_no)
    )

    # POOLREAP (:292-294).
    pr1 = r.trans(
        POOLREAP,
        TRC((), ShelleyPoolreapState(utxo_state0, chain_account_state0, cert_state0), e_no),
    )
    utxo_state1 = pr1.pr_utxo_st
    chain_account_state1 = pr1.pr_chain_account_state
    cert_state1 = pr1.pr_cert_state

    # :296-301: ``stakePoolDistr`` (:297) is the new mark's pool distribution, taken
    # before POOLREAP's refunds (#5014); the pulser started at the previous boundary,
    # finished.
    stake_pool_distr = snapshots1.ss_stake_mark_pool_distr
    ratify_state = extract_drep_pulsing_state(gov_state0.cgs_drep_pulsing_state)

    # :303-304
    chain_account_state2, d_state2, ens = apply_enacted_withdrawals(
        chain_account_state1, cert_state1.dstate, ratify_state.rs_enact_state
    )

    # :318-319: applied to the working proposals (a superset of the pulser's).
    new_proposals, enacted_actions, removed_due_to_enactment, expired_actions = (
        proposals_apply_enactment(
            ratify_state.rs_enacted, ratify_state.rs_expired, gov_state0.cgs_proposals
        )
    )

    # :322-329: the committee and constitution from the pulser's enact state; the
    # pparams rotation.
    gov_state1 = dataclasses.replace(
        gov_state0,
        cgs_proposals=new_proposals,
        cgs_committee=ens.ens_committee,
        cgs_constitution=ens.ens_constitution,
        cgs_cur_pparams=next_epoch_pparams(gov_state0),
        cgs_prev_pparams=cur_pparams,
        cgs_future_pparams=PotentialPParamsUpdate(None),
    )

    # :331-333: ``Map.unions [expired, enacted, removed]`` (left-biased).
    all_removed = {**removed_due_to_enactment, **enacted_actions, **expired_actions}
    new_accounts, unclaimed = return_proposal_deposits(all_removed, d_state2.ds_accounts)
    r.tell_event(
        GovInfoEvent(
            tuple(enacted_actions[k] for k in sorted(enacted_actions)),
            tuple(removed_due_to_enactment[k] for k in sorted(removed_due_to_enactment)),
            tuple(expired_actions[k] for k in sorted(expired_actions)),
            unclaimed,
        )
    )

    # :341-350: ``mkConwayCertState v p d``; ``v`` from the VState before POOLREAP
    # (POOLREAP leaves it alone).
    v = update_num_dormant_epochs(e_no, new_proposals, v_state)
    v = dataclasses.replace(
        v,
        vs_committee_state=update_committee_state(gov_state1.cgs_committee, v.vs_committee_state),
    )
    cert_state2 = ConwayCertState(
        v, cert_state1.pstate, dataclasses.replace(d_state2, ds_accounts=new_accounts)
    )

    # :351-354: donations and unclaimed proposal deposits to the treasury.
    to_treasury = utxo_state0.utxos_donation + Coin(sum(c.un_coin for c in unclaimed.values()))
    chain_account_state3 = dataclasses.replace(
        chain_account_state2, cas_treasury=chain_account_state2.cas_treasury + to_treasury
    )

    # :355-369: the deposit pot recomputed, the donations cleared; the new epoch state.
    utxo_state2 = dataclasses.replace(
        utxo_state1,
        utxos_deposited=total_obligation(cert_state2, gov_state1),
        utxos_donation=Coin(0),
        utxos_gov_state=gov_state1,
    )
    ledger_state1 = dataclasses.replace(
        ledger_state0, ls_cert_state=cert_state2, ls_utxo_state=utxo_state2
    )
    epoch_state1 = dataclasses.replace(
        epoch_state0,
        es_chain_account_state=chain_account_state3,
        es_snapshots=snapshots1,
        es_l_state=ledger_state1,
    )
    r.tell_event(EpochBoundaryRatifyState(ratify_state))

    # :371-375: HARDFORK when ``cur.pv /= prev.pv``. That is ``hard_fork_pending``, which
    # ``epoch_transition_rule`` raised on before the first step, so here it is ``pure``.
    epoch_state2 = epoch_state1

    # :376: ``setFreshDRepPulsingState`` (Governance.hs:462-520), which ends with
    # ``predictFuturePParams`` on its gov state (:496-497).
    globals_ = r.lift_sts(lambda g: g)
    return set_fresh_drep_pulsing_state(
        e_no, stake_pool_distr, epoch_state2, globals_, ratify=ratify_transition
    )


class EPOCH(STS):
    """``instance STS (EPOCH era)`` (Epoch.hs:146-181).

    Environment ``()``; state ``EpochState``; signal ``EpochNo``; ``PredicateFailure``
    is ``Void`` (EPOCH never fails); ``BaseM`` is ``ShelleyBase`` (pass the ``Globals``
    as ``base``); events, in emission order, :class:`SnapEvent`, :class:`PoolReapEvent`,
    :class:`GovInfoEvent` and :class:`EpochBoundaryRatifyState`. The ``Embed`` instances
    (Epoch.hs:378-398; RATIFY's and HARDFORK's :399-421): SNAP's and POOLREAP's
    failures are ``Void`` (``wrapFailed = \\case {}``), their events are wrapped in
    :class:`SnapEvent` and :class:`PoolReapEvent`.
    """

    name = "EPOCH"

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``transitionRules = [epochTransition]``."""
        return (epoch_transition_rule,)

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        """``wrapFailed``: SNAP and POOLREAP have ``Void`` failures, so this never runs."""
        if sub is SNAP or sub is POOLREAP:
            raise TypeError(f"{sub.name} never fails (Void): {failure!r}")
        return super().wrap_failed(sub, failure)

    @classmethod
    def wrap_event(cls, sub: type[STS], event: Any) -> Any:
        """``wrapEvent``: ``SnapEvent`` and ``PoolReapEvent``."""
        if sub is SNAP:
            return SnapEvent(event)
        if sub is POOLREAP:
            return PoolReapEvent(event)
        return super().wrap_event(sub, event)


def epoch_transition(globals_: Globals, es1: EpochState, e_no: int) -> EpochState:
    """EPOCH on ``es1`` (the epoch state after the reward update) entering epoch ``e_no``.

    ``applySTS @EPOCH`` with ``globals_`` as the ``ShelleyBase`` reader (events
    discarded, assertions as in release builds). Haskell order: SNAP, POOLREAP,
    ``stakePoolDistr`` from the new mark, ``extractDRepPulsingState``,
    ``applyEnactedWithdrawals``, ``proposalsApplyEnactment``, the gov-state rotation,
    ``returnProposalDeposits``, ``mkConwayCertState`` with the dormant-epoch and
    committee updates, donations and unclaimed deposits to the treasury, the recomputed
    deposit pot, the HARDFORK gate (``cur.pv /= prev.pv``; a change raises
    ``NotImplementedError("m7.4.23b-hardfork")``, checked first so no store group is
    built for nothing) and ``setFreshDRepPulsingState`` with the empty-signal RATIFY
    (``rules.ratify.ratify_transition``), which ends with ``predictFuturePParams``. Store-backed
    accounts run it all in one ``StateStore.bulk_section``. The input is not modified.

    Haskell: Cardano.Ledger.Conway.Rules.Epoch.epochTransition (Epoch.hs:248-376).
    """
    out = apply_sts(EPOCH, TRC((), es1, e_no), globals_)
    if isinstance(out, STSFailures):  # PredicateFailure EPOCH is Void
        raise AssertionError(f"EPOCH failed: {out.failures!r}")
    return out
