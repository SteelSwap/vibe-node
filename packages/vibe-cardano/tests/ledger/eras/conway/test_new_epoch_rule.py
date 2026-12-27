"""M7.4.23a (VNODE-688): Conway's NEWEPOCH rule (``newEpochTransition``).

Haskell (cardano-ledger 8af7a3a9), eras/conway/impl/src/Cardano/Ledger/Conway/Rules/NewEpoch.hs:

* ``eNo /= succ eL`` (:161): outside the boundary, ``pulseDRepPulsingState`` then
  ``predictFuturePParams`` (:162-166), nothing else; a jump of two or more epochs and a
  repeated epoch take this branch;
* at the boundary (:167-188): ``es1`` from ``nesRu`` (``SNothing`` -> ``es0``,
  ``Complete`` -> ``updateRewards``, ``Pulsing`` -> ``updateRewards`` of ``completeRupd``),
  ``es2 = EPOCH es1 eNo``,
  ``nesPd = ssStakeMarkPoolDistr (esSnapshots es0)``, ``nesBprev = bcur``,
  ``nesBcur = mempty``, ``nesRu = SNothing``;
* ``updateRewards`` (:198-212) = ``fst (applyRUpdFiltered ru es)``.

EPOCH (``rules.epoch.epoch_transition``) has its own tests; these tests replace it with a
recording stand-in so they check NEWEPOCH's own wiring: what EPOCH receives, and what
the result takes from ``es0`` and from EPOCH's answer.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.binary.decoding import DecoderError
from vibe.cardano.core_types import Credential, KeyHash, TxId
from vibe.cardano.ledger.core.base_types import BlocksMade, unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CompactCoin, DeltaCoin
from vibe.cardano.ledger.core.rewards import Reward, RewardType, reward_set_from_list
from vibe.cardano.ledger.core.state.governance import (
    DefinitePParamsUpdate,
    NoPParamsUpdate,
    PotentialPParamsUpdate,
)
from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
    DRComplete,
    DRepPulser,
    DRPulsing,
    OrderedAccounts,
)
from vibe.cardano.ledger.eras.conway.governance.enact import RatifyState, VotingStakePoolDistr
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    GovActionId,
    ParameterChange,
    ProposalProcedure,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import GovActionState
from vibe.cardano.ledger.eras.conway.governance.state import (
    ConwayGovState,
    encode_conway_gov_state,
)
from vibe.cardano.ledger.eras.conway.rules import epoch as epoch_rule
from vibe.cardano.ledger.eras.conway.rules import new_epoch as new_epoch_rule
from vibe.cardano.ledger.eras.conway.rules.new_epoch import (
    NEWEPOCH,
    new_epoch_transition,
    update_rewards,
)
from vibe.cardano.ledger.eras.conway.state.account import ConwayAccountState
from vibe.cardano.ledger.eras.conway.state.stake import ConwayInstantStake
from vibe.cardano.ledger.eras.shelley.incremental_stake import apply_r_upd_filtered
from vibe.cardano.ledger.eras.shelley.ledger_state import encode_new_epoch_state
from vibe.cardano.ledger.eras.shelley.ledger_state_codec import UndecodedGovState
from vibe.cardano.ledger.eras.shelley.pool_rank import NonMyopic
from vibe.cardano.ledger.eras.shelley.reward_update import Complete, Pulsing, RewardUpdate
from vibe.cardano.ledger.small_steps import TRC, apply_sts

from ..shelley._boundary import base_nes, cred, with_ledger

pytestmark = pytest.mark.unit

GLOBALS = SimpleNamespace(name="globals")
E_L = 5
ENACTED_PP = SimpleNamespace(name="ensCurPParams")
MARK_PD = PoolDistr({}, unsafe_non_zero(Coin(7)))  # es0's mark distribution
EPOCH_PD = PoolDistr({}, unsafe_non_zero(Coin(9)))  # what the EPOCH stand-in installs


def pool(n: int) -> KeyHash:
    return KeyHash(bytes([100 + n]) * 28)


def acct(balance: int) -> ConwayAccountState:
    return ConwayAccountState(CompactCoin(balance), CompactCoin(400_000), None, None)


REG, UNREG = cred(1), cred(2)
NM_NEW = NonMyopic({pool(2): (0.125,)}, Coin(5))


def _gov(nes: Any) -> Any:
    return nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state


def _set_gov(nes: Any, **changes: Any) -> Any:
    es = nes.nes_es
    us = es.es_l_state.ls_utxo_state
    us = dataclasses.replace(
        us, utxos_gov_state=dataclasses.replace(us.utxos_gov_state, **changes)
    )
    ls = dataclasses.replace(es.es_l_state, ls_utxo_state=us)
    return dataclasses.replace(nes, nes_es=dataclasses.replace(es, es_l_state=ls))


def _nes(**changes: Any) -> Any:
    """Devnet genesis at ``eL = 5``: one registered account, a distinctive mark
    ``PoolDistr``, blocks made in the current epoch, and ``changes`` on the record.
    """
    nes = with_ledger(base_nes(), accounts={REG: acct(10)}, fees=300, treasury=1_000)
    es = nes.nes_es
    snaps = dataclasses.replace(es.es_snapshots, ss_stake_mark_pool_distr=MARK_PD)
    nes = dataclasses.replace(
        nes,
        nes_el=E_L,
        nes_bcur=BlocksMade({pool(1): 3}),
        nes_bprev=BlocksMade({pool(2): 4}),
        nes_es=dataclasses.replace(es, es_snapshots=snaps),
    )
    return dataclasses.replace(nes, **changes)


def _reward_update() -> RewardUpdate:
    rs = {
        REG: reward_set_from_list(
            [
                Reward(RewardType.LEADER_REWARD, pool(1), Coin(100)),
                Reward(RewardType.MEMBER_REWARD, pool(2), Coin(7)),
            ]
        ),
        UNREG: reward_set_from_list([Reward(RewardType.MEMBER_REWARD, pool(1), Coin(50))]),
    }
    return RewardUpdate(DeltaCoin(300), DeltaCoin(-477), rs, DeltaCoin(20), NM_NEW)


def _balance(es: Any, c: Credential) -> int | None:
    st = es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map.get(c)
    return None if st is None else st.balance.un_compact_coin


def _gas(i: int, action: Any) -> GovActionState:
    from vibe.cardano.ledger.core.address import AccountAddress, AccountId

    return GovActionState(
        GovActionId(TxId(bytes([i]) * 32), 0),
        {},
        {},
        {},
        ProposalProcedure(Coin(0), AccountAddress(0, AccountId(cred(i))), action, Anchor("", b"")),
        3,
        9,
    )


def _running_pulser(n_accounts: int, ratify: Any) -> DRPulsing:
    """A ``DRPulsing`` over ``n_accounts`` undelegated accounts, one per pulse."""
    accounts = OrderedAccounts({cred(40 + i): acct(i) for i in range(n_accounts)})
    return DRPulsing(
        DRepPulser(
            dp_pulse_size=1,
            dp_accounts=accounts,
            dp_index=0,
            dp_instant_stake=ConwayInstantStake({}),
            dp_voting_stake_pool_distr=VotingStakePoolDistr({}, unsafe_non_zero(Coin(1))),
            dp_drep_distr={},
            dp_drep_state={},
            dp_current_epoch=E_L,
            dp_committee_state=SimpleNamespace(name="committee state"),  # type: ignore[arg-type]
            dp_enact_state=SimpleNamespace(name="enact state"),  # type: ignore[arg-type]
            dp_proposals=(),
            dp_proposal_deposits={},
            dp_globals=SimpleNamespace(name="pulser globals"),  # type: ignore[arg-type]
            dp_stake_pools={},
            dp_ratify=ratify,
        )
    )


class _Epoch:
    """A recording stand-in for ``epoch_transition``."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, Any, int]] = []

    def __call__(self, globals_: Any, es1: Any, e_no: int) -> Any:
        self.calls.append((globals_, es1, e_no))
        snaps = dataclasses.replace(es1.es_snapshots, ss_stake_mark_pool_distr=EPOCH_PD)
        return dataclasses.replace(es1, es_snapshots=snaps)


@pytest.fixture
def epoch(monkeypatch: pytest.MonkeyPatch) -> _Epoch:
    stand_in = _Epoch()
    monkeypatch.setattr(epoch_rule, "epoch_transition", stand_in)
    return stand_in


# ---------------------------------------------------------------------------
# Outside the boundary: eNo /= succ eL (NewEpoch.hs:161-166)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("e_no", [E_L, E_L + 2, E_L + 7, E_L - 1])
def test_non_boundary_touches_only_the_pulser_and_the_prediction(epoch: _Epoch, e_no: int) -> None:
    """A repeated epoch, a skipped one, and an earlier one: no EPOCH, no rewards."""
    nes0 = _set_gov(
        _nes(nes_ru=Complete(_reward_update())), cgs_future_pparams=PotentialPParamsUpdate(None)
    )
    before = encode_new_epoch_state(nes0)
    out = new_epoch_transition(GLOBALS, nes0, e_no)
    assert encode_new_epoch_state(nes0) == before
    assert epoch.calls == []
    assert (out.nes_el, out.nes_bprev, out.nes_bcur, out.nes_ru, out.nes_pd) == (
        nes0.nes_el,
        nes0.nes_bprev,
        nes0.nes_bcur,
        nes0.nes_ru,
        nes0.nes_pd,
    )
    assert out.nes_ru is nes0.nes_ru  # the Complete update is not applied here
    es0, es = nes0.nes_es, out.nes_es
    assert es.es_chain_account_state is es0.es_chain_account_state
    assert es.es_snapshots is es0.es_snapshots and es.es_non_myopic is es0.es_non_myopic
    assert es.es_l_state.ls_cert_state is es0.es_l_state.ls_cert_state
    assert _balance(es, REG) == 10
    g0, g = _gov(nes0), _gov(out)
    for f in dataclasses.fields(g0):
        if f.name != "cgs_future_pparams":
            assert getattr(g, f.name) is getattr(g0, f.name), f.name  # DRComplete: no pulse
    future = g.cgs_future_pparams
    assert isinstance(future, PotentialPParamsUpdate) and future is not g0.cgs_future_pparams
    assert not future.is_evaluated  # predictFuturePParams is lazy
    assert future.pparams is None  # nothing enacted in the genesis pulser
    assert encode_new_epoch_state(out) == before  # Potential Nothing again


@pytest.mark.parametrize("future", [NoPParamsUpdate(), DefinitePParamsUpdate(ENACTED_PP)])
def test_non_boundary_keeps_a_known_future(epoch: _Epoch, future: Any) -> None:
    nes0 = _set_gov(_nes(), cgs_future_pparams=future)
    out = new_epoch_transition(GLOBALS, nes0, E_L)
    assert _gov(out).cgs_future_pparams is future


def test_non_boundary_pulses_before_it_predicts(epoch: _Epoch) -> None:
    """The last pulse completes the pulser (one RATIFY); the prediction reads the
    completed state, so forcing it runs no second RATIFY.
    """
    calls: list[int] = []
    enacted = _gas(1, ParameterChange(None, {}, None))

    def ratify(_g: Any, _env: Any, st: Any, _sig: Any) -> RatifyState:
        calls.append(1)
        return RatifyState(
            SimpleNamespace(ens_cur_pparams=ENACTED_PP), (enacted,), frozenset(), False
        )  # type: ignore[arg-type]

    nes0 = _set_gov(
        _nes(),
        cgs_future_pparams=PotentialPParamsUpdate(None),
        cgs_drep_pulsing_state=_running_pulser(0, ratify),
    )
    out = new_epoch_transition(GLOBALS, nes0, E_L + 2)
    pulsing = _gov(out).cgs_drep_pulsing_state
    assert isinstance(pulsing, DRComplete) and calls == [1]
    assert pulsing.ratify_state.rs_enacted == (enacted,)
    assert _gov(out).cgs_future_pparams.pparams is ENACTED_PP
    assert calls == [1]
    assert isinstance(_gov(nes0).cgs_drep_pulsing_state, DRPulsing)  # input unchanged


def test_non_boundary_pulses_once(epoch: _Epoch) -> None:
    def ratify(*_: Any) -> RatifyState:
        raise AssertionError("an unfinished pulser runs no RATIFY")

    p0 = _running_pulser(3, ratify)
    nes0 = _set_gov(_nes(), cgs_drep_pulsing_state=p0)
    out = new_epoch_transition(GLOBALS, nes0, E_L)
    p1 = _gov(out).cgs_drep_pulsing_state
    assert isinstance(p1, DRPulsing)
    assert (p0.pulser.dp_index, p1.pulser.dp_index) == (0, 1)
    out2 = new_epoch_transition(GLOBALS, out, E_L)
    assert _gov(out2).cgs_drep_pulsing_state.pulser.dp_index == 2


# ---------------------------------------------------------------------------
# At the boundary: eNo == succ eL (NewEpoch.hs:167-188)
# ---------------------------------------------------------------------------


def test_boundary_without_a_reward_update(epoch: _Epoch) -> None:
    nes0 = _nes()
    before = encode_new_epoch_state(nes0)
    out = new_epoch_transition(GLOBALS, nes0, E_L + 1)
    assert encode_new_epoch_state(nes0) == before
    [(g, es1, e_no)] = epoch.calls
    assert g is GLOBALS and es1 is nes0.nes_es and e_no == E_L + 1  # es1 = es0
    assert out.nes_el == E_L + 1
    assert out.nes_bprev == nes0.nes_bcur  # nesBprev = bcur
    assert out.nes_bcur == BlocksMade({})
    assert out.nes_ru is None
    assert out.nes_pd is MARK_PD  # es0's mark, not EPOCH's
    assert out.nes_es.es_snapshots.ss_stake_mark_pool_distr is EPOCH_PD  # nesEs = es2
    assert out.stashed_avvm_addresses == nes0.stashed_avvm_addresses


def test_boundary_applies_a_complete_reward_update_before_epoch(epoch: _Epoch) -> None:
    nes0 = _nes(nes_ru=Complete(_reward_update()))
    es0 = nes0.nes_es
    before = encode_new_epoch_state(nes0)
    out = new_epoch_transition(GLOBALS, nes0, E_L + 1)
    assert encode_new_epoch_state(nes0) == before
    [(_, es1, _)] = epoch.calls
    # what EPOCH received is applyRUpdFiltered's state (SNAP then sees the new fees)
    assert es1.es_chain_account_state.cas_treasury == Coin(1_000 + 300 + 50)
    reserves0 = es0.es_chain_account_state.cas_reserves.un_coin
    assert es1.es_chain_account_state.cas_reserves == Coin(reserves0 - 477)
    assert es1.es_l_state.ls_utxo_state.utxos_fees == Coin(320)
    assert _balance(es1, REG) == 10 + 107  # both rewards, aggregated
    assert _balance(es1, UNREG) is None
    assert es1.es_non_myopic is NM_NEW  # replaced
    assert es1.es_snapshots is es0.es_snapshots
    assert out.nes_ru is None and out.nes_pd is MARK_PD
    assert out.nes_es.es_chain_account_state == es1.es_chain_account_state


def test_boundary_completes_a_pulsing_reward_update_then_applies_it(
    epoch: _Epoch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``SJust p@(Pulsing _ _) -> do (ans, event) <- liftSTS (completeRupd p); ..;
    updateRewards es0 eNo ans`` (NewEpoch.hs:170-173): the pulser's answer is applied
    to ``es0`` before EPOCH, exactly as a ``Complete`` one.
    """
    from vibe.cardano.ledger.eras.shelley import pulsing_reward

    seen: list[Any] = []
    ru = Pulsing(SimpleNamespace(name="snapshot"), SimpleNamespace(name="pulser"))  # type: ignore[arg-type]

    def complete(p: Any) -> Any:
        seen.append(p)
        return _reward_update(), {}

    monkeypatch.setattr(pulsing_reward, "complete_rupd", complete)
    nes0 = _nes(nes_ru=ru)
    es0 = nes0.nes_es
    out = new_epoch_transition(GLOBALS, nes0, E_L + 1)
    assert seen == [ru]
    [(_, es1, _)] = epoch.calls
    reference = new_epoch_rule.update_rewards(es0, E_L + 1, _reward_update())
    assert encode_new_epoch_state(dataclasses.replace(nes0, nes_es=es1, nes_ru=None)) == (
        encode_new_epoch_state(dataclasses.replace(nes0, nes_es=reference, nes_ru=None))
    )
    assert out.nes_ru is None and nes0.nes_ru is ru and nes0.nes_es is es0


def test_boundary_with_an_unknown_reward_update_raises(epoch: _Epoch) -> None:
    """``data PulsingRewUpdate = Pulsing .. | Complete ..`` (eras/shelley/impl/src/
    Cardano/Ledger/Shelley/RewardUpdate.hs:341-343), matched at NewEpoch.hs:168-174:
    anything else is a ``TypeError`` before EPOCH runs.
    """
    nes0 = _nes(nes_ru=object())
    with pytest.raises(TypeError, match="not a PulsingRewUpdate"):
        new_epoch_transition(GLOBALS, nes0, E_L + 1)
    assert epoch.calls == []


def test_boundary_is_only_the_next_epoch(epoch: _Epoch) -> None:
    """``succ eL`` exactly: one boundary per call, so ``eL + 2`` runs no EPOCH."""
    nes0 = _nes()
    new_epoch_transition(GLOBALS, nes0, E_L + 2)
    assert epoch.calls == []
    new_epoch_transition(GLOBALS, nes0, E_L + 1)
    assert len(epoch.calls) == 1


# ---------------------------------------------------------------------------
# updateRewards, the gov-state precondition and the STS instance
# ---------------------------------------------------------------------------


def test_update_rewards_is_the_filtered_apply() -> None:
    nes0 = _nes()
    ru = _reward_update()
    es = update_rewards(nes0.nes_es, E_L + 1, ru)
    ref, _ = apply_r_upd_filtered(ru, nes0.nes_es)
    assert es == ref


def _with_gov(nes0: Any, gov: Any) -> Any:
    es = nes0.nes_es
    us = dataclasses.replace(es.es_l_state.ls_utxo_state, utxos_gov_state=gov)
    return dataclasses.replace(
        nes0,
        nes_es=dataclasses.replace(
            es, es_l_state=dataclasses.replace(es.es_l_state, ls_utxo_state=us)
        ),
    )


@pytest.mark.parametrize("e_no", [E_L, E_L + 1])
def test_an_undecoded_gov_state_is_typed_first(epoch: _Epoch, e_no: int) -> None:
    """The codec's undecoded form of the gov state gives the typed run's state (M7.4.3,
    ``typed_conway_gov_state``); a malformed term fails decoding before EPOCH runs, as
    Haskell's ``DecCBOR (ConwayGovState era)`` fails before any rule.
    """
    nes0 = _nes()
    gov = nes0.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    raw = encode_conway_gov_state(gov)
    want = encode_new_epoch_state(new_epoch_transition(GLOBALS, nes0, e_no))
    calls = len(epoch.calls)
    undecoded = _with_gov(nes0, UndecodedGovState("m7.4.3-conway-gov-types", raw))
    out = new_epoch_transition(GLOBALS, undecoded, e_no)
    assert isinstance(out.nes_es.es_l_state.ls_utxo_state.utxos_gov_state, ConwayGovState)
    assert encode_new_epoch_state(out) == want
    assert len(epoch.calls) == 2 * calls
    with pytest.raises(DecoderError):
        new_epoch_transition(GLOBALS, _with_gov(nes0, UndecodedGovState("m7.4.3", b"\x80")), e_no)
    assert len(epoch.calls) == 2 * calls


@pytest.mark.parametrize("e_no", [E_L, E_L + 1])
def test_newepoch_sts_runs_the_transition_with_the_base_globals(epoch: _Epoch, e_no: int) -> None:
    nes0 = _nes(nes_ru=Complete(_reward_update()))
    out = apply_sts(NEWEPOCH, TRC((), nes0, e_no), GLOBALS)
    ref = new_epoch_transition(GLOBALS, nes0, e_no)
    assert encode_new_epoch_state(out) == encode_new_epoch_state(ref)
    assert out.nes_el == (E_L + 1 if e_no == E_L + 1 else E_L)
    assert all(g is GLOBALS for g, _, _ in epoch.calls)
    assert NEWEPOCH.name == "NEWEPOCH"
