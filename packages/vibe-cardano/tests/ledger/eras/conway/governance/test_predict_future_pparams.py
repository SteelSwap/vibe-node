"""M7.4.23a (VNODE-688) step 0: the lazy ``predictFuturePParams`` and Conway's ``EraGov``.

Haskell (cardano-ledger 8af7a3a9):

* ``FuturePParams`` (libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs:90-102):
  ``PotentialPParamsUpdate``'s field is lazy on purpose, forced by
  ``solidifyFuturePParams`` (:135-140), ``Eq`` (:142) and the encoder (:150-155);
* ``predictFuturePParams`` (eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:303-327):
  No/Definite are kept; a potential update becomes a thunk over
  ``extractDRepPulsingState`` that is ``Just ensCurPParams`` only when a
  ``ParameterChange`` or ``HardForkInitiation`` was enacted;
* ``instance EraGov ConwayEra`` (Governance.hs:409-424): the pparams lenses and
  ``obligationGovState`` (the proposal deposits).

The laziness proof: a running pulser whose RATIFY raises does not raise when its state is
predicted, only when the prediction is read, as Haskell's thunk.
"""

from __future__ import annotations

import copy
import pickle
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import KeyHashObj
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.core.state.cert_state import Obligations
from vibe.cardano.ledger.core.state.governance import (
    DefinitePParamsUpdate,
    NoPParamsUpdate,
    PotentialPParamsUpdate,
    encode_future_pparams,
    next_epoch_pparams,
    next_epoch_updated_pparams,
    solidify_future_pparams,
)
from vibe.cardano.ledger.core.tx_in import TxId
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
    DRComplete,
    DRepPulser,
    DRPulsing,
    OrderedAccounts,
    PulsingSnapshot,
)
from vibe.cardano.ledger.eras.conway.governance.enact import RatifyState, VotingStakePoolDistr
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    GovActionId,
    HardForkInitiation,
    InfoAction,
    ParameterChange,
    ProposalProcedure,
    TreasuryWithdrawals,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    GovActionState,
    empty_proposals,
    proposals_add_action,
)
from vibe.cardano.ledger.eras.conway.governance.state import (
    ConwayGovState,
    predict_future_pparams,
)
from vibe.cardano.ledger.eras.conway.state.stake import ConwayInstantStake

CUR = SimpleNamespace(name="cur pparams")
PREV = SimpleNamespace(name="prev pparams")
ENACTED_PP = SimpleNamespace(name="ensCurPParams")


class RatifyBoom(Exception):
    """Raised by a RATIFY stand-in to show when the pulser is finished."""


def cred(n: int) -> Any:
    """The one place this file builds a staking credential (a key hash ``n``)."""
    return KeyHashObj(KeyHash(bytes([n]) * 28))


def gas(i: int, action: Any, deposit: int = 0) -> GovActionState:
    return GovActionState(
        GovActionId(TxId(bytes([i]) * 32), 0),
        {},
        {},
        {},
        ProposalProcedure(
            Coin(deposit), AccountAddress(0, AccountId(cred(i))), action, Anchor("", bytes(32))
        ),
        3,
        9,
    )


def ratify_state(*enacted: GovActionState) -> RatifyState:
    ens = SimpleNamespace(ens_cur_pparams=ENACTED_PP)
    return RatifyState(ens, enacted, frozenset(), False)  # type: ignore[arg-type]


def running_pulser(ratify: Any) -> DRPulsing:
    """A ``DRPulsing`` over no accounts whose RATIFY is ``ratify``."""
    return DRPulsing(
        DRepPulser(
            dp_pulse_size=1,
            dp_accounts=OrderedAccounts({}),
            dp_index=0,
            dp_instant_stake=ConwayInstantStake({}),
            dp_voting_stake_pool_distr=VotingStakePoolDistr({}, unsafe_non_zero(Coin(1))),
            dp_drep_distr={},
            dp_drep_state={},
            dp_current_epoch=7,
            dp_committee_state=SimpleNamespace(name="committee state"),  # type: ignore[arg-type]
            dp_enact_state=SimpleNamespace(name="enact state"),  # type: ignore[arg-type]
            dp_proposals=(),
            dp_proposal_deposits={},
            dp_globals=SimpleNamespace(name="globals"),  # type: ignore[arg-type]
            dp_stake_pools={},
            dp_ratify=ratify,
        )
    )


def gov(future: Any, pulsing: Any, proposals: Any = None) -> ConwayGovState:
    return ConwayGovState(
        cgs_proposals=empty_proposals() if proposals is None else proposals,
        cgs_committee=None,
        cgs_constitution=SimpleNamespace(name="constitution"),  # type: ignore[arg-type]
        cgs_cur_pparams=CUR,
        cgs_prev_pparams=PREV,
        cgs_future_pparams=future,
        cgs_drep_pulsing_state=pulsing,
    )


def complete(*enacted: GovActionState) -> DRComplete:
    return DRComplete(PulsingSnapshot(), ratify_state(*enacted))


# ---------------------------------------------------------------------------
# predictFuturePParams (Governance.hs:303-327)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("future", [NoPParamsUpdate(), DefinitePParamsUpdate(CUR)])
def test_known_future_is_kept(future: Any) -> None:
    gs = gov(future, complete(gas(1, ParameterChange(None, {}, None))))
    assert predict_future_pparams(gs) is gs


@pytest.mark.parametrize(
    ("enacted", "expected"),
    [
        ((), None),
        ((gas(1, InfoAction()), gas(2, TreasuryWithdrawals({}, None))), None),
        ((gas(1, InfoAction()), gas(2, ParameterChange(None, {}, None))), ENACTED_PP),
        ((gas(1, HardForkInitiation(None, (11, 0))),), ENACTED_PP),
    ],
)
def test_potential_is_predicted_from_the_enacted_actions(enacted: Any, expected: Any) -> None:
    for start in (PotentialPParamsUpdate(None), PotentialPParamsUpdate(PREV)):
        gs = gov(start, complete(*enacted))
        out = predict_future_pparams(gs)
        assert out is not gs and gs.cgs_future_pparams is start  # the input is unchanged
        assert isinstance(out.cgs_future_pparams, PotentialPParamsUpdate)
        assert out.cgs_future_pparams.pparams is expected
        assert (
            out.cgs_proposals,
            out.cgs_cur_pparams,
            out.cgs_prev_pparams,
            out.cgs_drep_pulsing_state,
        ) == (gs.cgs_proposals, CUR, PREV, gs.cgs_drep_pulsing_state)


def test_prediction_is_lazy_in_the_pulser() -> None:
    """A running pulser whose RATIFY raises: predicting is fine, reading raises."""

    def ratify(*_: Any) -> RatifyState:
        raise RatifyBoom

    gs = gov(PotentialPParamsUpdate(None), running_pulser(ratify))
    out = predict_future_pparams(gs)  # must not finish the pulser
    future = out.cgs_future_pparams
    assert isinstance(future, PotentialPParamsUpdate) and not future.is_evaluated
    assert repr(future) == "PotentialPParamsUpdate(<thunk>)"
    # nextEpochPParams / nextEpochUpdatedPParams never force (Governance.hs:116-133)
    assert next_epoch_pparams(out) is CUR
    assert next_epoch_updated_pparams(out) is None
    assert not future.is_evaluated
    # forcing it runs RATIFY, every time while it raises (an erroring thunk)
    with pytest.raises(RatifyBoom):
        _ = future.pparams
    with pytest.raises(RatifyBoom):
        solidify_future_pparams(future)
    with pytest.raises(RatifyBoom):
        encode_future_pparams(future, lambda _: b"")
    assert not future.is_evaluated


def test_prediction_is_memoised() -> None:
    calls: list[int] = []

    def ratify(_g: Any, _env: Any, _st: Any, _sig: Any) -> RatifyState:
        calls.append(1)
        return ratify_state(gas(1, ParameterChange(None, {}, None)))

    out = predict_future_pparams(gov(PotentialPParamsUpdate(None), running_pulser(ratify)))
    assert calls == []
    future = out.cgs_future_pparams
    assert future.pparams is ENACTED_PP
    assert future.pparams is ENACTED_PP
    assert calls == [1] and future.is_evaluated


# ---------------------------------------------------------------------------
# The lazy PotentialPParamsUpdate (State/Governance.hs:90-102, 135-155)
# ---------------------------------------------------------------------------


def test_lazy_potential_solidifies_and_encodes_as_the_eager_one() -> None:
    def enc(pp: Any) -> bytes:
        return b"\xa0" if pp is CUR else b"\xf6"

    none = PotentialPParamsUpdate.lazy(lambda: None)
    some = PotentialPParamsUpdate.lazy(lambda: CUR)
    assert encode_future_pparams(none, enc) == b"\x82\x02\x80"  # Potential Nothing
    assert encode_future_pparams(some, enc) == b"\x82\x02\x81\xa0"
    assert encode_future_pparams(PotentialPParamsUpdate(CUR), enc) == b"\x82\x02\x81\xa0"
    assert solidify_future_pparams(PotentialPParamsUpdate.lazy(lambda: None)) == NoPParamsUpdate()
    assert solidify_future_pparams(PotentialPParamsUpdate.lazy(lambda: CUR)) == (
        DefinitePParamsUpdate(CUR)
    )


def test_eq_forces_and_the_value_is_unhashable() -> None:
    forced: list[int] = []

    def thunk() -> Any:
        forced.append(1)
        return None

    lazy = PotentialPParamsUpdate.lazy(thunk)
    assert lazy == PotentialPParamsUpdate(None) and forced == [1]
    assert PotentialPParamsUpdate.lazy(lambda: CUR) != PotentialPParamsUpdate(None)
    assert PotentialPParamsUpdate(None) != NoPParamsUpdate()
    with pytest.raises(TypeError):
        hash(PotentialPParamsUpdate(None))
    with pytest.raises(AttributeError):
        lazy.pparams = CUR  # type: ignore[misc]


def test_match_copy_and_pickle_see_the_forced_value() -> None:
    match PotentialPParamsUpdate.lazy(lambda: CUR):
        case PotentialPParamsUpdate(pp):
            assert pp is CUR
        case _:
            pytest.fail("no match")
    lazy = PotentialPParamsUpdate.lazy(lambda: None)
    dup = copy.copy(lazy)
    assert dup.is_evaluated and dup == PotentialPParamsUpdate(None)
    back = pickle.loads(pickle.dumps(PotentialPParamsUpdate.lazy(lambda: 5)))
    assert back.is_evaluated and back.pparams == 5


# ---------------------------------------------------------------------------
# instance EraGov ConwayEra (Governance.hs:409-424)
# ---------------------------------------------------------------------------


def test_era_gov_lenses() -> None:
    future = DefinitePParamsUpdate(ENACTED_PP)
    gs = gov(future, complete())
    assert (gs.cur_pparams, gs.prev_pparams, gs.future_pparams) == (CUR, PREV, future)
    assert next_epoch_pparams(gs) is ENACTED_PP
    assert next_epoch_pparams(gov(NoPParamsUpdate(), complete())) is CUR


def test_obligation_gov_state_is_the_proposal_deposits() -> None:
    assert gov(NoPParamsUpdate(), complete()).obligation_gov_state() == Obligations(
        Coin(0), Coin(0), Coin(0), Coin(0)
    )
    props = empty_proposals()
    for i, dep in ((1, 400_000_000), (2, 5), (3, 0)):
        props = proposals_add_action(gas(i, InfoAction(), dep), props)
    assert props is not None
    obl = gov(NoPParamsUpdate(), complete(), props).obligation_gov_state()
    assert obl == Obligations(
        obl_stake=Coin(0), obl_pool=Coin(0), obl_drep=Coin(0), obl_proposal=Coin(400_000_005)
    )
