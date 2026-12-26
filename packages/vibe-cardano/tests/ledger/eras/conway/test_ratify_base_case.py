"""M7.4.23a (VNODE-688): RATIFY's empty-signal base case.

Haskell (cardano-ledger 8af7a3a9):
eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Ratify.hs ``ratifyTransition``
:309-361; the base case :361 is ``st & rsEnactStateL . ensTreasuryL .~ Coin 0``. The
DRep pulser runs it through ``runConwayRatify`` (Governance/DRepPulser.hs:375-386) when
it finishes (``finishDRepPulser`` :388-430), so a pulser over no proposals completes with
``ensTreasury = 0`` and nothing enacted or expired. The frozen epoch-boundary vectors
show exactly that: their completed ratify states carry ``ensTreasury = 0`` while the
treasury is not 0. A non-empty signal runs the full rule (M7.4.17, ``test_ratify_rule``);
here only that it still ends in the base case.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Any

from vibe.cardano.core_types import TxId
from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
    DRComplete,
    DRepPulser,
    DRPulsing,
    OrderedAccounts,
    complete_drep_pulsing_state,
    finish_drep_pulser,
    run_conway_ratify,
)
from vibe.cardano.ledger.eras.conway.governance.enact import (
    EnactState,
    RatifySignal,
    RatifyState,
    VotingStakePoolDistr,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    Constitution,
    GovActionId,
    InfoAction,
    ProposalProcedure,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import GovActionState
from vibe.cardano.ledger.eras.conway.rules.ratify import ratify_transition
from vibe.cardano.ledger.eras.conway.state.stake import ConwayInstantStake

from ..shelley._boundary import cred

TREASURY = Coin(79_928_016_000)
GLOBALS = SimpleNamespace(name="globals")
ENV = SimpleNamespace(name="ratify env")


def enact_state(treasury: Coin = TREASURY) -> EnactState:
    return EnactState(
        ens_committee=None,
        ens_constitution=Constitution(Anchor("https://c", bytes(32)), None),
        ens_cur_pparams=SimpleNamespace(name="cur"),  # type: ignore[arg-type]
        ens_prev_pparams=SimpleNamespace(name="prev"),  # type: ignore[arg-type]
        ens_treasury=treasury,
        ens_withdrawals={cred(1): Coin(5)},
        ens_prev_gov_action_ids=SimpleNamespace(name="prev ids"),  # type: ignore[arg-type]
    )


def gas(i: int) -> GovActionState:
    return GovActionState(
        GovActionId(TxId(bytes([i]) * 32), 0),
        {},
        {},
        {},
        ProposalProcedure(
            Coin(0), AccountAddress(0, AccountId(cred(i))), InfoAction(), Anchor("", bytes(32))
        ),
        3,
        9,
    )


def test_empty_signal_zeroes_the_treasury_and_keeps_the_rest() -> None:
    st = RatifyState(enact_state(), (gas(7),), frozenset({gas(8).gas_id}), True)
    out = ratify_transition(GLOBALS, ENV, st, RatifySignal(()))  # type: ignore[arg-type]
    assert out.rs_enact_state == dataclasses.replace(st.rs_enact_state, ens_treasury=Coin(0))
    assert (out.rs_enacted, out.rs_expired, out.rs_delayed) == (
        st.rs_enacted,
        st.rs_expired,
        st.rs_delayed,
    )
    assert st.rs_enact_state.ens_treasury == TREASURY  # the input is unchanged
    # the RatifyRule shape: run through runConwayRatify (reorderActions of nothing)
    assert run_conway_ratify(ratify_transition, GLOBALS, ENV, st, RatifySignal(())) == out  # type: ignore[arg-type]


def test_non_empty_signal_ends_in_the_base_case() -> None:
    """An ``InfoAction`` is never ratified (no committee threshold, Internal.hs:465); an
    expired one (``gasExpiresAfter 9 < 10``) is recorded, and the treasury still ends at 0.
    """
    st = RatifyState(enact_state(), (), frozenset(), False)
    env = SimpleNamespace(re_current_epoch=10, re_committee_state=None)
    out = ratify_transition(GLOBALS, env, st, RatifySignal((gas(1),)))  # type: ignore[arg-type]
    assert out == RatifyState(
        dataclasses.replace(st.rs_enact_state, ens_treasury=Coin(0)),
        (),
        frozenset({gas(1).gas_id}),
        False,
    )


def _pulser(ratify: Any, proposals: tuple[GovActionState, ...] = ()) -> DRepPulser:
    return DRepPulser(
        dp_pulse_size=1,
        dp_accounts=OrderedAccounts({}),
        dp_index=0,
        dp_instant_stake=ConwayInstantStake({}),
        dp_voting_stake_pool_distr=VotingStakePoolDistr({}, unsafe_non_zero(Coin(1))),
        dp_drep_distr={},
        dp_drep_state={},
        dp_current_epoch=3,
        dp_committee_state=SimpleNamespace(name="committee state"),  # type: ignore[arg-type]
        dp_enact_state=enact_state(),
        dp_proposals=proposals,
        dp_proposal_deposits={},
        dp_globals=GLOBALS,  # type: ignore[arg-type]
        dp_stake_pools={},
        dp_ratify=ratify,
    )


def test_a_pulser_without_proposals_completes_with_a_zero_treasury() -> None:
    """``finishDRepPulser`` with the base case: nothing enacted, expired or delayed."""
    p = _pulser(ratify_transition)
    _, rs = finish_drep_pulser(DRPulsing(p))
    assert rs == RatifyState(
        dataclasses.replace(p.dp_enact_state, ens_treasury=Coin(0)), (), frozenset(), False
    )
    assert p.dp_enact_state.ens_treasury == TREASURY
    done = complete_drep_pulsing_state(DRPulsing(p))
    assert isinstance(done, DRComplete) and done.ratify_state == rs


def test_the_default_rule_is_ratify() -> None:
    """Every pulser carries the RATIFY rule unless a test passes another (M7.4.16b):
    ``RunConwayRatify ConwayEra`` is ``applySTS @(RATIFY ConwayEra)``
    (Governance/DRepPulser.hs:365-386).
    """
    from vibe.cardano.ledger.eras.conway.governance import drep_pulser

    assert DRepPulser.__dataclass_fields__["dp_ratify"].default is ratify_transition
    assert not hasattr(drep_pulser, "ratify_unavailable")
    for f in (drep_pulser.fresh_drep_pulser, drep_pulser.set_fresh_drep_pulsing_state):
        assert f.__defaults__ == (ratify_transition,)
    p = dataclasses.replace(_pulser(ratify_transition), dp_proposals=(gas(1),))
    _, rs = finish_drep_pulser(DRPulsing(p))
    assert rs.rs_expired == frozenset() and rs.rs_enacted == ()  # expires after 9, epoch 3
