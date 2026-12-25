"""The RATIFY rule: decide which governance actions are enacted at the next boundary.

The DRep pulser runs RATIFY once it has folded every account (``finishDRepPulser``):
its environment is the finished stake distributions, its state the pulser's
``EnactState`` with nothing enacted, nothing expired and no delay, and its signal the
proposals in ratification priority order (``reorderActions``). RATIFY never fails
(``PredicateFailure`` is ``Void``).

Haskell's ``ratifyTransition`` is one rule applied recursively, one action per step.
For the action at the head of the signal:

* it is **ratified** when its parent is the last enacted action of its purpose
  (:func:`prev_action_as_expected`), its new committee terms are within
  ``committeeMaxTermLength`` (:func:`valid_committee_term`), no earlier action in this
  run was a delaying one (``rsDelayed``), the treasury left covers its withdrawals
  (:func:`withdrawal_can_withdraw`) and the committee, the stake pools and the DReps all
  accept it (:func:`accepted_by_everyone`). ENACT then applies it to the enact state,
  ``rsDelayed`` becomes :func:`delaying_action` of it, it is appended to ``rsEnacted``,
  and RATIFY continues on the rest of the signal with that new state;
* otherwise RATIFY continues on the rest of the signal with the **same** state, and
  afterwards, if the action expired (``gasExpiresAfter < reCurrentEpoch``), its id is
  added to ``rsExpired``. A ratified action is never marked expired.

The empty signal is the base case: ``ensTreasury`` is set to ``Coin 0``, so every run
ends with a zero treasury in its enact state.

The recursion is run here as a loop. The two are the same: a rejected action's state
is passed unchanged to the rest of the signal, so the loop just keeps the state; and
the only thing done after a recursive call returns is ``Set.insert gasId`` on
``rsExpired``, which neither the base case nor any later step reads (ENACT, the
acceptance checks and the base case never look at ``rsExpired``), and set insertion
commutes, so the expired ids are collected and added once the base case has run.

The acceptance ratios are exact rationals. ``x %? y`` is ``0`` when ``y == 0``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes/NonZero.hs:150-153).
The SPO and DRep ratios accumulate ``CompactCoin`` stakes in ``Word64`` (the fold's
accumulator has the stake's type, ``toInteger`` is applied only to the result), so
those sums wrap modulo ``2^64`` as Haskell's do; the committee counts are ``Integer``.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Conway.Rules.Ratify``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Ratify.hs):
the ``STS`` instance :92-109, ``committeeAccepted`` :120-136, ``committeeAcceptedRatio``
:138-165, ``spoAccepted`` :167-178, ``spoAcceptedRatio`` :197-227, ``dRepAccepted``
:229-239, ``dRepAcceptedRatio`` :253-282, ``delayingAction`` :284-291,
``withdrawalCanWithdraw`` :293-296, ``acceptedByEveryone`` :298-307, ``ratifyTransition``
:309-361 (the base case :361), ``prevActionAsExpected`` :365-368, ``validCommitteeTerm``
:370-384. Run by ``RunConwayRatify.runConwayRatify``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/DRepPulser.hs:375-386).
The threshold functions are ``governance.thresholds`` (Governance/Internal.hs:317-538);
ENACT is ``rules.enact``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from fractions import Fraction
from typing import TYPE_CHECKING

from vibe.cardano.ledger.core.base_types import add_epoch_interval
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import KeyHashObj, ScriptHashObj
from vibe.cardano.ledger.core.state.cert_state import (
    CommitteeHotCredential,
    CommitteeMemberResigned,
)
from vibe.cardano.ledger.eras.conway.era import hardfork_conway_bootstrap_phase
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    HardForkInitiation,
    NewConstitution,
    NoConfidence,
    TreasuryWithdrawals,
    UpdateCommittee,
    Vote,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import with_gov_action_parent
from vibe.cardano.ledger.eras.conway.governance.state import DefaultVote, default_stake_pool_vote
from vibe.cardano.ledger.eras.conway.governance.thresholds import (
    voting_committee_threshold,
    voting_drep_threshold,
    voting_stake_pool_threshold,
)
from vibe.cardano.ledger.eras.conway.rules.enact import EnactSignal, enactment_transition
from vibe.cardano.ledger.eras.conway.tx_cert import (
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
    DRepKeyHash,
    DRepScriptHash,
)

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals, ProtVer
    from vibe.cardano.ledger.core.credential import Credential
    from vibe.cardano.ledger.core.state.cert_state import CommitteeState
    from vibe.cardano.ledger.eras.conway.governance.enact import (
        RatifyEnv,
        RatifySignal,
        RatifyState,
    )
    from vibe.cardano.ledger.eras.conway.governance.procedures import (
        GovAction,
        GovActionId,
        GovPurposeId,
    )
    from vibe.cardano.ledger.eras.conway.governance.proposals import (
        GovActionState,
        GovRelation,
    )
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

__all__ = [
    "accepted_by_everyone",
    "committee_accepted",
    "committee_accepted_ratio",
    "delaying_action",
    "drep_accepted",
    "drep_accepted_ratio",
    "prev_action_as_expected",
    "ratify_transition",
    "spo_accepted",
    "spo_accepted_ratio",
    "valid_committee_term",
    "withdrawal_can_withdraw",
]

_W64 = (1 << 64) - 1


def _ratio_or_zero(x: int, y: int) -> Fraction:
    """``x %? y``: ``0`` when ``y == 0``, else ``x % y`` (NonZero.hs:150-153)."""
    return Fraction(0) if y == 0 else Fraction(x, y)


def _action(gas: GovActionState) -> GovAction:
    return gas.gas_proposal_procedure.gov_action


def _coin_int(c: Coin | int) -> int:
    return c.un_coin if isinstance(c, Coin) else int(c)


# ---------------------------------------------------------------------------
# Committee
# ---------------------------------------------------------------------------


def committee_accepted_ratio(
    members: Mapping[Credential, int],
    votes: Mapping[Credential, Vote],
    committee_state: CommitteeState,
    current_epoch: int,
) -> Fraction:
    """``yes / (yes + no)`` over the committee's active members.

    An expired member (``currentEpoch > expiry``), one with no hot key and one that
    resigned abstain (count in neither). An active member that did not vote counts as
    ``no``. Every member counts once, so several cold keys sharing one hot key are as
    many votes.

    Haskell: ``committeeAcceptedRatio`` (Ratify.hs:138-165).
    """
    yes = tot = 0
    creds = committee_state.cs_committee_creds
    for member, expiry in members.items():
        if current_epoch > expiry:
            continue
        auth = creds.get(member)
        if auth is None or isinstance(auth, CommitteeMemberResigned):
            continue
        assert isinstance(auth, CommitteeHotCredential)
        vote = votes.get(auth.hot_credential)
        if vote is None or vote == Vote.VOTE_NO:
            tot += 1
        elif vote == Vote.VOTE_YES:
            yes += 1
            tot += 1
    return _ratio_or_zero(yes, tot)


def committee_accepted(env: RatifyEnv, rs: RatifyState, gas: GovActionState) -> bool:
    """Whether the committee accepts ``gas``.

    No threshold (no committee, too few active members, an info action) is a ``no``; a
    zero threshold is a ``yes`` without counting.

    Haskell: ``committeeAccepted`` (Ratify.hs:120-136).
    """
    r = voting_committee_threshold(env.re_current_epoch, rs, env.re_committee_state, _action(gas))
    if r is None:
        return False
    if r.unbound_rational() == 0:
        return True
    committee = rs.rs_enact_state.ens_committee
    members: Mapping[Credential, int] = {} if committee is None else committee.committee_members
    ratio = committee_accepted_ratio(
        members, gas.gas_committee_votes, env.re_committee_state, env.re_current_epoch
    )
    return ratio >= r.unbound_rational()


# ---------------------------------------------------------------------------
# Stake pools
# ---------------------------------------------------------------------------


def spo_accepted_ratio(env: RatifyEnv, gas: GovActionState, pv: ProtVer) -> Fraction:
    """``yes / (total - abstain)`` over the pools' voting stake.

    A pool that did not vote counts as ``no`` on a hard fork; otherwise, during the
    bootstrap phase it abstains; after it, its default vote decides
    (``defaultStakePoolVote``, from its reward account's DRep delegation): ``yes`` on a
    no-confidence motion when that is ``AlwaysNoConfidence``, abstain when it is
    ``AlwaysAbstain``, ``no`` otherwise. ``total`` is the total voting stake
    (``vspdTotalVotingStake``), ``yes`` and ``abstain`` are ``Word64`` sums.

    Haskell: ``spoAcceptedRatio`` (Ratify.hs:197-227).
    """
    action = _action(gas)
    distr = env.re_voting_stake_pool_distr
    total = _coin_int(distr.vspd_total_voting_stake.un_non_zero)
    votes = gas.gas_stake_pool_votes
    is_hard_fork = isinstance(action, HardForkInitiation)
    bootstrap = hardfork_conway_bootstrap_phase(pv)
    yes = abstain = 0
    for pool_id, cc in distr.vspd_individual_stake.items():
        stake = cc.un_compact_coin
        vote = votes.get(pool_id)
        if vote is None:
            if is_hard_fork:
                continue
            if bootstrap:
                abstain = (abstain + stake) & _W64
                continue
            dv = default_stake_pool_vote(pool_id, env.re_stake_pools, env.re_accounts)
            if dv == DefaultVote.DEFAULT_NO_CONFIDENCE and isinstance(action, NoConfidence):
                yes = (yes + stake) & _W64
            elif dv == DefaultVote.DEFAULT_ABSTAIN:
                abstain = (abstain + stake) & _W64
        elif vote == Vote.ABSTAIN:
            abstain = (abstain + stake) & _W64
        elif vote == Vote.VOTE_YES:
            yes = (yes + stake) & _W64
    return _ratio_or_zero(yes, total - abstain)


def spo_accepted(env: RatifyEnv, rs: RatifyState, gas: GovActionState) -> bool:
    """Whether the stake pools accept ``gas`` (a zero threshold is a ``yes``).

    Haskell: ``spoAccepted`` (Ratify.hs:167-178).
    """
    r = voting_stake_pool_threshold(rs, _action(gas))
    if r is None:
        return False
    if r.unbound_rational() == 0:
        return True
    pv = rs.rs_enact_state.ens_cur_pparams.cpp_protocol_version
    return spo_accepted_ratio(env, gas, pv) >= r.unbound_rational()


# ---------------------------------------------------------------------------
# DReps
# ---------------------------------------------------------------------------


def drep_accepted_ratio(
    env: RatifyEnv, votes: Mapping[Credential, Vote], action: GovAction
) -> Fraction:
    """``yes / (yes + no)`` over the DRep stake distribution.

    A credential DRep that is not registered or has expired (``currentEpoch >
    drepExpiry``) counts in neither; an active one that did not vote counts as ``no``.
    ``AlwaysNoConfidence`` counts as ``yes`` on a no-confidence motion and ``no``
    otherwise; ``AlwaysAbstain`` counts in neither. Both sums are ``Word64``.

    Haskell: ``dRepAcceptedRatio`` (Ratify.hs:253-282).
    """
    yes = tot = 0
    is_no_confidence = isinstance(action, NoConfidence)
    drep_state = env.re_drep_state
    for drep, cc in env.re_drep_distr.items():
        stake = cc.un_compact_coin
        if isinstance(drep, (DRepKeyHash, DRepScriptHash)):
            cred: Credential = (
                KeyHashObj(drep.key_hash)
                if isinstance(drep, DRepKeyHash)
                else ScriptHashObj(drep.script_hash)
            )
            st = drep_state.get(cred)
            if st is None or env.re_current_epoch > st.drep_expiry:
                continue
            vote = votes.get(cred)
            if vote is None or vote == Vote.VOTE_NO:
                tot = (tot + stake) & _W64
            elif vote == Vote.VOTE_YES:
                yes = (yes + stake) & _W64
                tot = (tot + stake) & _W64
        elif isinstance(drep, DRepAlwaysNoConfidence):
            if is_no_confidence:
                yes = (yes + stake) & _W64
            tot = (tot + stake) & _W64
        elif not isinstance(drep, DRepAlwaysAbstain):
            raise TypeError(f"not a DRep: {drep!r}")
    return _ratio_or_zero(yes, tot)


def drep_accepted(env: RatifyEnv, rs: RatifyState, gas: GovActionState) -> bool:
    """Whether the DReps accept ``gas`` (a zero threshold is a ``yes``).

    Haskell: ``dRepAccepted`` (Ratify.hs:229-239).
    """
    action = _action(gas)
    r = voting_drep_threshold(rs, action)
    if r is None:
        return False
    if r.unbound_rational() == 0:
        return True
    return drep_accepted_ratio(env, gas.gas_drep_votes, action) >= r.unbound_rational()


# ---------------------------------------------------------------------------
# The other checks
# ---------------------------------------------------------------------------


def delaying_action(action: GovAction) -> bool:
    """Whether enacting ``action`` delays every later action of this run.

    Haskell: ``delayingAction`` (Ratify.hs:284-291).
    """
    return isinstance(action, (NoConfidence, HardForkInitiation, UpdateCommittee, NewConstitution))


def withdrawal_can_withdraw(action: GovAction, treasury: Coin) -> bool:
    """Whether the treasury covers a withdrawal action's total (other actions: yes).

    Haskell: ``withdrawalCanWithdraw`` (Ratify.hs:293-296).
    """
    if isinstance(action, TreasuryWithdrawals):
        return sum(_coin_int(c) for c in action.withdrawals.values()) <= treasury.un_coin
    return True


def accepted_by_everyone(env: RatifyEnv, st: RatifyState, gas: GovActionState) -> bool:
    """The committee, the stake pools and the DReps all accept ``gas`` (in that order).

    Haskell: ``acceptedByEveryone`` (Ratify.hs:298-307).
    """
    return (
        committee_accepted(env, st, gas)
        and spo_accepted(env, st, gas)
        and drep_accepted(env, st, gas)
    )


def prev_action_as_expected(
    gas: GovActionState, prev_gov_action_ids: GovRelation[GovPurposeId | None]
) -> bool:
    """The action's parent is the last enacted action of its purpose (no purpose: yes).

    Haskell: ``prevActionAsExpected`` (Ratify.hs:365-368), through
    ``withGovActionParent gas True``.
    """
    parent = with_gov_action_parent(gas)
    if parent is None:
        return True
    field, prev = parent
    return bool(prev == getattr(prev_gov_action_ids, field))


def valid_committee_term(action: GovAction, pp: ConwayPParams, current_epoch: int) -> bool:
    """Every new member's term ends by ``currentEpoch + committeeMaxTermLength``.

    Only a committee update has terms to check.

    Haskell: ``validCommitteeTerm`` (Ratify.hs:370-384).
    """
    if not isinstance(action, UpdateCommittee):
        return True
    limit = add_epoch_interval(current_epoch, pp.cpp_committee_max_term_length)
    return all(e <= limit for e in action.members_to_add.values())


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------


def ratify_transition(
    globals_: Globals, env: RatifyEnv, st: RatifyState, sig: RatifySignal
) -> RatifyState:
    """One RATIFY run: ``TRC (env, st, RatifySignal sig)`` over the whole signal.

    ``globals_`` is the rule's ``BaseM`` (``ShelleyBase``); neither RATIFY nor ENACT
    reads it. Has the shape of ``drep_pulser.RatifyRule``.

    Haskell: ``ratifyTransition`` (Ratify.hs:309-361).
    """
    del globals_
    expired: list[GovActionId] = []
    for gas in sig.un_ratify_signal:
        es = st.rs_enact_state
        action = _action(gas)
        if (
            prev_action_as_expected(gas, es.ens_prev_gov_action_ids)
            and valid_committee_term(action, es.ens_cur_pparams, env.re_current_epoch)
            and not st.rs_delayed
            and withdrawal_can_withdraw(action, es.ens_treasury)
            and accepted_by_everyone(env, st, gas)
        ):
            new_es = enactment_transition(es, EnactSignal(gas.gas_id, action))
            st = dataclasses.replace(
                st,
                rs_enact_state=new_es,
                rs_delayed=delaying_action(action),
                rs_enacted=(*st.rs_enacted, gas),
            )
        elif gas.gas_expires_after < env.re_current_epoch:
            expired.append(gas.gas_id)
    # the base case (Ratify.hs:361), then the deferred ``Set.insert gasId``s
    out = dataclasses.replace(
        st, rs_enact_state=dataclasses.replace(st.rs_enact_state, ens_treasury=Coin(0))
    )
    if expired:
        out = dataclasses.replace(out, rs_expired=frozenset(out.rs_expired) | frozenset(expired))
    return out
