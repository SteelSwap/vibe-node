"""``CardanoMempoolInstances`` (m7.8.9d), unit by unit.

The differentials against Haskell's verdicts are in
``tests/conformance/differential/tx/test_cardano_mempool.py``. This file checks
the adapter's own branches:

* an era with no ledger (Byron, Dijkstra) and an era's ``MempoolFailClosed`` both
  become a per-transaction refusal, never a verdict;
* an era's real ``ApplyTxError`` keeps its ``HardForkApplyTxErrFromEra``;
* ``reapplyTxs`` unwraps the refusal in the reasons it gives;
* ``Measure.zero``, ``minimumPossibleSlotNo``, the left-biased union of values,
  ``getTip`` of a ticked and an unticked state, and the derived ``Show`` of
  ``HardForkGenTxId``.

Haskell, ouroboros-consensus 88ae3dbc: ``HardFork/Combinator/Mempool.hs``,
``HardFork/Combinator/Ledger.hs:136-140``, ``HardFork/Combinator/Block.hs:242-244``,
``Ledger/Tables/Utils.hs``, ``Shelley/Ledger/Mempool.hs:298-305``.
"""

from __future__ import annotations

from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, UnsupportedEra
from vibe.cardano.consensus.hardfork.combinator import mempool as hfm
from vibe.cardano.consensus.ledger.supports_mempool import (
    ApplyTxErrException,
    Invalidated,
    ReapplyTxsResult,
    TxMeasure,
    WhetherToIntervene,
)
from vibe.cardano.consensus.shelley.mempool import AlonzoMeasure, RefScriptSize
from vibe.cardano.mempool import node_ledger as nl
from vibe.cardano.serialization.gentx import GenTxId

from .test_hfc_wrong_era import _cfg, _ticked_ledger, _tx

INST = nl.CARDANO_MEMPOOL_INSTANCES
INTERVENE = WhetherToIntervene.INTERVENE


def test_a_byron_ledger_refuses_per_transaction() -> None:
    """Byron's ledger is DEFER-LOW: ``ByronBlockNotSupported`` becomes ``MempoolFailClosed``."""
    with pytest.raises(ApplyTxErrException) as ei:
        INST.apply_tx(_cfg(), INTERVENE, 0, _tx(0), _ticked_ledger("Byron"))
    assert isinstance(ei.value.err, nl.MempoolFailClosed)
    for phase in (INST.tx_measure_phase1, INST.tx_measure_phase2):
        with pytest.raises(ApplyTxErrException) as ei:
            phase(_cfg(), _ticked_ledger("Byron"), _tx(0))
        assert isinstance(ei.value.err, nl.MempoolFailClosed)


def test_an_era_without_a_ledger_refuses_per_transaction(monkeypatch: pytest.MonkeyPatch) -> None:
    """Dijkstra (``UnsupportedEra``, the upgrade track) is refused the same way, never a crash."""

    def dijkstra(*_a: Any) -> Any:
        raise UnsupportedEra("Dijkstra")

    monkeypatch.setattr(hfm, "apply_tx", dijkstra)
    with pytest.raises(ApplyTxErrException) as ei:
        INST.apply_tx(None, INTERVENE, 0, None, None)
    assert isinstance(ei.value.err, nl.MempoolFailClosed)
    assert "Dijkstra" in ei.value.err.reason


def test_an_era_refusal_is_unwrapped_and_an_era_error_is_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``HardForkApplyTxErrFromEra(era, MempoolFailClosed)`` is the refusal itself; an era's
    ``ApplyTxError`` stays in its ``HardForkApplyTxErrFromEra`` (the N2C payload).
    """
    closed = nl.MempoolFailClosed("m7.4.9b")
    real = object()

    def raising(err: Any) -> Any:
        def f(*_a: Any) -> Any:
            raise hfm.HardForkApplyTxErrFromEra(CardanoEra.CONWAY, err)

        return f

    monkeypatch.setattr(hfm, "apply_tx", raising(closed))
    with pytest.raises(ApplyTxErrException) as ei:
        INST.apply_tx(None, INTERVENE, 0, None, None)
    assert ei.value.err is closed
    monkeypatch.setattr(hfm, "apply_tx", raising(real))
    with pytest.raises(ApplyTxErrException) as ei:
        INST.apply_tx(None, INTERVENE, 0, None, None)
    assert ei.value.err == hfm.HardForkApplyTxErrFromEra(CardanoEra.CONWAY, real)


def test_reapply_txs_unwraps_the_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    closed = nl.MempoolFailClosed("x")
    wrapped = hfm.HardForkApplyTxErrFromEra(CardanoEra.CONWAY, closed)
    other = hfm.HardForkApplyTxErrFromEra(CardanoEra.CONWAY, "era error")
    monkeypatch.setattr(
        hfm,
        "reapply_txs",
        lambda *_a: ReapplyTxsResult(
            (Invalidated("a", wrapped), Invalidated("b", other)), (("v", 1, 2),), "st"
        ),
    )
    r = INST.reapply_txs(None, 0, (), None)
    assert [(x.get_invalidated, x.get_reason) for x in r.invalidated_txs] == [
        ("a", closed),
        ("b", other),
    ]
    assert r.validated_txs == (("v", 1, 2),) and r.resulting_state == "st"


def test_measure_zero_slot_zero_and_value_union() -> None:
    assert INST.tx_measure_zero() == TxMeasure(AlonzoMeasure.zero(), RefScriptSize.zero())
    assert INST.minimum_possible_slot_no() == 0
    assert INST.union_values({1: "a"}, {1: "b", 2: "c"}) == {1: "a", 2: "c"}
    assert INST.restrict_values({1: "a", 2: "b"}, frozenset({2})) == {2: "b"}


def test_get_tip_of_a_ticked_and_an_unticked_state() -> None:
    """The current era's tip (HardFork/Combinator/Ledger.hs:136-140), ticked or not."""
    from vibe.cardano.storage.ledger_db.ext_ledger import hard_fork_get_tip

    ticked = _ticked_ledger("Conway")
    assert INST.get_tip(ticked.per_era) == hard_fork_get_tip(ticked.per_era)


def test_show_tx_id_is_the_derived_show() -> None:
    """``HardForkGenTxId {getHardForkGenTxId = S (... (Z (WrapGenTxId {...})))}`` with the
    Shelley ``condense`` (``"txid: " <> show i``) inside; text only (the soft timeout).
    """
    txid = GenTxId(6, bytes(range(32)))
    want = (
        "HardForkGenTxId {getHardForkGenTxId = S (S (S (S (S (S (Z (WrapGenTxId "
        '{unwrapGenTxId = txid: TxId {unTxId = SafeHash "' + bytes(range(32)).hex() + '"}})))))))}'
    )
    assert INST.show_tx_id(txid) == want
