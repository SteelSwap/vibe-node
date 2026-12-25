"""Transcription of the Shelley Imp ``EpochSpec`` (M7.4.23a, VNODE-688), as Conway runs it.

Source: cardano-ledger 8af7a3a9
eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/Imp/EpochSpec.hs (``EpochSpec.hs``);
Conway runs Shelley's Imp specs for every Conway protocol version. ``passEpoch``
(eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/ImpTest.hs:1849-1877) ticks
slot by slot until ``nesEL`` grows; each TICK runs NEWEPOCH with the slot's epoch, so
the ticks inside the epoch take NEWEPOCH's non-boundary branch (``eNo == eL``) and the
first slot of the next epoch its boundary branch. Here ``pass_epoch`` calls
``new_epoch_transition`` the same way; the rest of TICK (``solidifyNextEpochPParams``,
``adoptGenesisDelegs``, RUPD) is M7.4.24's and M7.4.15b's and is not run. Like
``passEpoch`` (:1877) it ends with ``epochBoundaryCheck`` (:1879-1896), ADA
preservation: :func:`_total_ada` before and after must be equal.

Each case runs twice: with unit B's EPOCH (``rules.epoch.epoch_transition``; the case
is an xfail while that is still the step-0 stub), and with an EPOCH stand-in that
returns its input, which checks NEWEPOCH's own part.

Not transcribed: the ``submitTxAnn_ "simple transaction"`` step of "Runs basic
transaction" (EpochSpec.hs:36) is the LEDGER rule's (M7.4.22); the zero-obligation
checks before it and the ``passEpoch`` after it are below.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core.base_types import mk_shelley_globals
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state.account import sum_balances_accounts
from vibe.cardano.ledger.core.state.cert_state import Obligations
from vibe.cardano.ledger.core.state.utxo import sum_coin_utxo
from vibe.cardano.ledger.eras.conway.rules import epoch as epoch_rule
from vibe.cardano.ledger.eras.conway.rules.new_epoch import new_epoch_transition
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json
from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState, total_obligation

from ._boundary import ENV, base_nes

pytestmark = pytest.mark.unit

_STEP0_STUB = "m7.4.23a unit A/B"
#: Ticks inside the epoch before the boundary tick (any number; NEWEPOCH is a no-op
#: on everything but the DRep pulser and the prediction there).
_TICKS_PER_EPOCH = 3


def _globals() -> Any:
    genesis = shelley_genesis_from_json(a.loads((Path(ENV) / "shelley-genesis.json").read_bytes()))
    return mk_shelley_globals(genesis, epoch_info=None)


@pytest.fixture(params=["unit-b-epoch", "epoch-stand-in"])
def pass_epoch(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Callable[[NewEpochState], NewEpochState]:
    """``passEpoch``: ticks inside the epoch, then the boundary tick."""
    if request.param == "epoch-stand-in":
        monkeypatch.setattr(epoch_rule, "epoch_transition", lambda _g, es1, _e: es1)
    globals_ = _globals()

    def run(nes: NewEpochState) -> NewEpochState:
        e_l = nes.nes_el
        pre_sum = _total_ada(nes)
        for _ in range(_TICKS_PER_EPOCH):
            nes = new_epoch_transition(globals_, nes, e_l)
            assert nes.nes_el == e_l
        try:
            post = new_epoch_transition(globals_, nes, e_l + 1)
        except NotImplementedError as e:
            if str(e) == _STEP0_STUB and request.param == "unit-b-epoch":
                pytest.xfail("EPOCH (rules.epoch.epoch_transition) is unit B's; still the stub")
            raise
        assert _total_ada(post) == pre_sum  # epochBoundaryCheck preNES postNES (:1877)
        return post

    return run


def _total_ada(nes: NewEpochState) -> Coin:
    """``sumAdaPots (totalAdaPotsES es) <+> utxosDonation`` (``epochBoundaryCheck``'s
    ``tot``, ImpTest.hs:1893-1896).

    ``totalAdaPotsES`` (eras/shelley/impl/src/Cardano/Ledger/Shelley/AdaPots.hs:51-72):
    treasury, reserves, the account balances (``sumBalancesAccounts``), the UTxO's coin
    (``sumCoinUTxO``), the fee pot and the obligations (``obligationCertState <>
    obligationGovState``); ``sumAdaPots`` (:74-89) adds them as ``Integer`` coins.
    """
    es = nes.nes_es
    ls = es.es_l_state
    us = ls.ls_utxo_state
    cas = es.es_chain_account_state
    return Coin(
        cas.cas_treasury.un_coin
        + cas.cas_reserves.un_coin
        + sum_balances_accounts(ls.ls_cert_state.dstate.ds_accounts).un_coin
        + sum_coin_utxo(us.utxos_utxo).un_coin
        + us.utxos_fees.un_coin
        + total_obligation(ls.ls_cert_state, us.utxos_gov_state).un_coin
        + us.utxos_donation.un_coin
    )


def _obligation_and_deposited(nes: NewEpochState) -> tuple[Coin, Coin]:
    ls = nes.nes_es.es_l_state
    us = ls.ls_utxo_state
    obl = total_obligation(ls.ls_cert_state, us.utxos_gov_state)
    return obl, us.utxos_deposited


def test_runs_basic_transaction(pass_epoch: Callable[[NewEpochState], NewEpochState]) -> None:
    """EpochSpec.hs:28-37 ("Runs basic transaction"), without the transaction."""
    nes = base_nes()
    ls = nes.nes_es.es_l_state
    gov = ls.ls_utxo_state.utxos_gov_state
    assert ls.ls_cert_state.obligation_cert_state() == Obligations(
        Coin(0), Coin(0), Coin(0), Coin(0)
    )
    assert gov.obligation_gov_state() == Obligations(Coin(0), Coin(0), Coin(0), Coin(0))
    assert _obligation_and_deposited(nes) == (Coin(0), Coin(0))  # totalObligation, deposited
    after = pass_epoch(nes)
    assert after.nes_el == nes.nes_el + 1
    # EPOCH recomputes utxosDeposited as totalObligation (Conway Epoch.hs:357)
    obl, deposited = _obligation_and_deposited(after)
    assert obl == deposited == Coin(0)


@pytest.mark.parametrize("n", [1, 2, 4])
def test_crosses_epoch_boundaries(
    pass_epoch: Callable[[NewEpochState], NewEpochState], n: int
) -> None:
    """EpochSpec.hs:39-43 ("Crosses epoch boundaries"): ``passNEpochs n`` advances
    ``nesEL`` by exactly ``n`` (``addEpochInterval``).
    """
    nes = base_nes()
    start = nes.nes_el
    for _ in range(n):  # passNEpochs (ImpTest.hs:1899-1907)
        nes = pass_epoch(nes)
    assert nes.nes_el == start + n
    assert nes.nes_ru is None
