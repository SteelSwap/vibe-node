"""The hard fork ``rematchValidatedTxs``, ``reapplyTxs`` and the rest of ``LedgerSupportsMempool`` (m7.8.9c).

Every expectation is transcribed from ouroboros-consensus 88ae3dbc:

* ``IT`` = .../HardFork/Combinator/InjectTxs.hs: ``rematchValidatedTxs``
  (:75-213): kept (``Right (Z v)``, :170-171), upgraded or rejected from an
  earlier era (:126-142, :163-168) or a later one (:173-181), ``reject``
  (:105-111), ``toTxsToApply`` (:185-193);
* ``M`` = .../HardFork/Combinator/Mempool.hs: ``reapplyTxs`` (:132-222),
  ``txForgetValidated`` (:224-229), ``getTransactionKeySets`` (:231-240),
  ``prependMempoolDiffs`` (:249-269), ``applyMempoolDiffs`` (:278-294),
  ``mkMempoolApplyTxError`` (:296-305).

The transactions are the vendored ``GenTx_*`` goldens and their one-field
mutants (``test_hfc_match_tx.py``, whose verdicts the ledger oracle checks).
The era instances are fakes installed with ``with_era_ledger_supports_mempool``:
the real Conway instance is m7.8.9b's, and the end-to-end run is m7.8.9d's.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.combinator import inject_txs as itx
from vibe.cardano.consensus.hardfork.combinator import mempool as hfm
from vibe.cardano.consensus.hardfork.combinator.ledger import TickedHardForkLedgerState
from vibe.cardano.consensus.ledger.supports_mempool import (
    ApplyTxErrException,
    Invalidated,
    ReapplyTxsResult,
    WhetherToIntervene,
)
from vibe.cardano.serialization.gentx import GenTx

from .test_hfc_match_tx import BABBAGE, CONWAY, FakeEra, case_gentx
from .test_hfc_wrong_era import _cfg, _mismatch, _ticked_ledger, _tx

pytestmark = pytest.mark.golden

SHELLEY, MARY, DIJKSTRA = 1, 3, 7


@dataclass(frozen=True, slots=True)
class StandInValidated:
    """A stand-in for m7.8.9b's ``ShelleyValidatedTx(tx_id, vtx)``: ``vtx`` holds the ``GenTx``."""

    tx_id: bytes
    vtx: GenTx


def _vtx(case: str) -> hfm.HardForkValidatedGenTx:
    tx = case_gentx(case)
    return hfm.HardForkValidatedGenTx(tx.era_index, StandInValidated(tx.tx_id, tx))


def _forgetting(**impl: Any) -> FakeEra:
    """An era fake whose ``txForgetValidated`` is ``ShelleyTx txid (extractValidatedTx vtx)``."""
    return FakeEra(tx_forget_validated=lambda v: v.vtx, **impl)


def _eras(*indices: int, **impl: Any) -> dict[int, FakeEra]:
    return {i: _forgetting(**impl) for i in indices}


# ---------------------------------------------------------------------------
# rematchValidatedTxs
# ---------------------------------------------------------------------------


def test_the_empty_batch_is_reapply_nothing() -> None:
    """``rematchValidatedTxs _ hfs [] = ([], hmap (\\x -> Pair x (ReapplyTxs [])) hfs)`` (IT:87-88)."""
    got = itx.rematch_validated_txs(_ticked_ledger("Conway").per_era, [], hfm.tx_forget_validated)
    assert got.rejected == () and got.txs_to_apply() == itx.ReapplyTxs(())


def test_ledger_era_txs_are_kept_and_never_forgotten() -> None:
    """``Right (Z v)`` at the tip is kept as is (IT:170-171): no ``toCBOR``, no forgetting."""
    a, b = _vtx("Conway"), hfm.HardForkValidatedGenTx(CONWAY, "opaque")
    with hfm.with_era_ledger_supports_mempool({CONWAY: FakeEra()}):
        got = itx.rematch_validated_txs(
            _ticked_ledger("Conway").per_era, [(a, 1, "x"), (b, 2, "y")], hfm.tx_forget_validated
        )
    assert got.rejected == ()
    assert got.txs_to_apply() == itx.ReapplyTxs(((a, 1, "x"), (b, 2, "y")))


@pytest.mark.parametrize("case", ["Shelley", "Babbage", "Dijkstra"])
def test_another_era_tx_that_decodes_is_upgraded(case: str) -> None:
    """An earlier (IT:163-168) or later (IT:173-181) era's tx that decodes in the ledger's
    era becomes a plain ``GenTx`` of it (``ApplyTxs``): the validated wrapper is dropped.
    """
    v = _vtx(case)
    with hfm.with_era_ledger_supports_mempool(_eras(v.era_index)):
        got = itx.rematch_validated_txs(
            _ticked_ledger("Conway").per_era, [(v, "a", "b")], hfm.tx_forget_validated
        )
    assert got.rejected == ()
    ((t, a, b),) = got.txs_to_apply().txs  # type: ignore[union-attr]
    assert isinstance(got.txs_to_apply(), itx.ApplyTxs)
    assert (a, b) == ("a", "b") and isinstance(t, GenTx)
    assert t.era_index == CONWAY and t.tx_id == v.validated.tx_id


@pytest.mark.parametrize(
    ("case", "ledger", "mismatch"),
    [
        ("Babbage+05a0", "Conway", (BABBAGE, CONWAY)),
        ("Alonzo+05a0", "Conway", (int(CardanoEra.ALONZO), CONWAY)),
        ("Conway", "Babbage", (CONWAY, BABBAGE)),
    ],
)
def test_another_era_tx_that_does_not_decode_is_rejected(
    case: str, ledger: str, mismatch: tuple[int, int]
) -> None:
    """``reject txEraNS`` (IT:105-111): the tx's original era first, the ledger's second."""
    v = _vtx(case)
    with hfm.with_era_ledger_supports_mempool(_eras(v.era_index)):
        got = itx.rematch_validated_txs(
            _ticked_ledger(ledger).per_era, [(v, (), ())], hfm.tx_forget_validated
        )
    assert got.rejected == ((v, _mismatch(*mismatch)),)
    assert got.txs_to_apply() == itx.ReapplyTxs(())


def test_across_byron_nothing_is_forgotten_or_decoded() -> None:
    """A Byron tx on a Shelley-based ledger (and back) can never decode (gentx
    ``crosses_byron_boundary``); Byron's ``txForgetValidated`` is DEFER-LOW and is not run.
    """
    eras = {0: FakeEra(), SHELLEY: FakeEra()}  # any call is an AssertionError
    byron = hfm.HardForkValidatedGenTx(0, b"")
    shelley = hfm.HardForkValidatedGenTx(SHELLEY, b"")
    with hfm.with_era_ledger_supports_mempool(eras):
        got = itx.rematch_validated_txs(
            _ticked_ledger("Conway").per_era, [(byron, (), ())], hfm.tx_forget_validated
        )
        assert got.rejected == ((byron, _mismatch(0, CONWAY)),)
        got = itx.rematch_validated_txs(
            _ticked_ledger("Byron").per_era, [(shelley, (), ())], hfm.tx_forget_validated
        )
        assert got.rejected == ((shelley, _mismatch(SHELLEY, 0)),)
    assert all(not e.calls for e in eras.values())


def test_a_batch_that_mixes_kept_and_upgraded_is_haskells_error() -> None:
    """``toTxsToApply``'s ``step _ _ = error ...`` (IT:192-193), only when the fold is forced."""
    kept, up = _vtx("Conway"), _vtx("Babbage")
    for batch in ([kept, up], [up, kept]):
        with hfm.with_era_ledger_supports_mempool(_eras(BABBAGE)):
            got = itx.rematch_validated_txs(
                _ticked_ledger("Conway").per_era,
                [(v, (), ()) for v in batch],
                hfm.tx_forget_validated,
            )
        assert got.rejected == ()
        with pytest.raises(RuntimeError) as ei:
            got.txs_to_apply()
        assert str(ei.value) == itx.BATCH_SPANS_ERAS


def test_rejections_keep_input_order_and_survivors_too() -> None:
    a, bad1, b, bad2 = _vtx("Shelley"), _vtx("Babbage+05a0"), _vtx("Mary"), _vtx("Babbage+0e80")
    with hfm.with_era_ledger_supports_mempool(_eras(SHELLEY, MARY, BABBAGE)):
        got = itx.rematch_validated_txs(
            _ticked_ledger("Conway").per_era,
            [(a, 1, ()), (bad1, 2, ()), (b, 3, ()), (bad2, 4, ())],
            hfm.tx_forget_validated,
        )
    assert [x for x, _ in got.rejected] == [bad1, bad2]
    assert [k for _, k, _ in got.txs_to_apply().txs] == [1, 3]


def test_tx_forget_validated_dispatches_to_the_tx_s_era() -> None:
    """``txForgetValidated`` (M:224-229); a result of another era is an instance bug."""
    v = _vtx("Babbage")
    with hfm.with_era_ledger_supports_mempool(_eras(BABBAGE)):
        assert hfm.tx_forget_validated(v) is v.validated.vtx
    wrong = FakeEra(tx_forget_validated=lambda _v: case_gentx("Conway"))
    with hfm.with_era_ledger_supports_mempool({BABBAGE: wrong}):
        with pytest.raises(RuntimeError, match="txForgetValidated"):
            hfm.tx_forget_validated(v)
    from vibe.cardano.consensus.shelley.mempool import PreConwayLedgerSupportsMempool

    # Without a fake the tx's era is m7.8.9b's real entry (m7.8.9d registers the table).
    assert isinstance(hfm.era_ledger_supports_mempool(BABBAGE), PreConwayLedgerSupportsMempool)


# ---------------------------------------------------------------------------
# reapplyTxs
# ---------------------------------------------------------------------------


def _era_reapply(results: dict[str, str | None]) -> Any:
    """A fake era ``reapplyTxs``: the default fold's shape, verdicts from ``results`` by tx case."""

    def reapply_txs(_cfg: Any, _slot: int, txs: Any, st: Any) -> ReapplyTxsResult:
        bad, good = [], []
        for v, diffs, extra in txs:
            assert diffs == ()  # ``reapplyTxs @blk @Discard`` (M:184)
            err = results[v.tx_id]
            if err is None:
                good.append((v, diffs, extra))
            else:
                bad.append(Invalidated(v.vtx, err))
        return ReapplyTxsResult(tuple(bad), tuple(good), ("era-st", st))

    return reapply_txs


def test_reapply_in_the_ledger_era_wraps_the_era_s_result() -> None:
    """``modeApplyCurrent ... (ReapplyTxs txs)`` (M:182-197): the era's ``reapplyTxs`` with
    ``(unwrapValidatedGenTx tx, (), (df, tk))``; the era's invalidated get
    ``injectApplyTxErr``, its validated come back ``(HardForkValidatedGenTx x, tk, df)``;
    the state is the era's ``resultingState``, ``TransitionInfo`` kept.
    """
    a, b, c = _vtx("Conway"), _vtx("Conway"), _vtx("Conway")
    a = hfm.HardForkValidatedGenTx(CONWAY, StandInValidated(b"a", a.validated.vtx))
    b = hfm.HardForkValidatedGenTx(CONWAY, StandInValidated(b"b", b.validated.vtx))
    c = hfm.HardForkValidatedGenTx(CONWAY, StandInValidated(b"c", c.validated.vtx))
    st, cfg = _ticked_ledger("Conway"), _cfg()
    era = _forgetting(reapply_txs=_era_reapply({b"a": None, b"b": "bad", b"c": None}))
    with hfm.with_era_ledger_supports_mempool({CONWAY: era}):
        r = hfm.reapply_txs(
            cfg, 42, [(a, "tk-a", "df-a"), (b, "tk-b", "df-b"), (c, "tk-c", "df-c")], st
        )
    ((name, (lcfg, slot, txs, era_st)),) = era.calls
    assert name == "reapply_txs" and lcfg is cfg.per_era[CONWAY] and slot == 42
    assert txs == [
        (x.validated, (), (f"df-{k}", f"tk-{k}")) for x, k in ((a, "a"), (b, "b"), (c, "c"))
    ]
    assert era_st is st.per_era.current.current_state
    assert r.invalidated_txs == (
        Invalidated(b.validated.vtx, hfm.HardForkApplyTxErrFromEra(CardanoEra.CONWAY, "bad")),
    )
    assert r.validated_txs == ((a, "tk-a", "df-a"), (c, "tk-c", "df-c"))
    assert r.resulting_state == TickedHardForkLedgerState(
        st.transition,
        type(st.per_era)(
            st.per_era.past,
            type(st.per_era.current)(st.per_era.current.current_start, ("era-st", era_st)),
        ),
    )


def test_untranslatable_txs_come_first_as_wrong_era() -> None:
    """``map (\\(x, y) -> Invalidated (txForgetValidated x) $ HardForkApplyTxErrWrongEra y)
    mismatched ++ err`` (M:151).
    """
    good, bad = _vtx("Conway"), _vtx("Babbage+05a0")
    eras = _eras(BABBAGE) | {
        CONWAY: _forgetting(reapply_txs=_era_reapply({good.validated.tx_id: "conway-err"}))
    }
    with hfm.with_era_ledger_supports_mempool(eras):
        r = hfm.reapply_txs(_cfg(), 0, [(good, (), ()), (bad, (), ())], _ticked_ledger("Conway"))
    assert r.invalidated_txs == (
        Invalidated(bad.validated.vtx, hfm.HardForkApplyTxErrWrongEra(_mismatch(BABBAGE, CONWAY))),
        Invalidated(
            good.validated.vtx, hfm.HardForkApplyTxErrFromEra(CardanoEra.CONWAY, "conway-err")
        ),
    )
    assert r.validated_txs == ()


def test_upgraded_txs_are_applied_in_full_and_threaded() -> None:
    """``modeApplyCurrent ... (ApplyTxs txs)`` (M:198-222): ``foldApplyTxs``: the era's
    ``applyTx cfg DoNotIntervene slot`` over the batch, each accepted tx's diffs applied
    to the running state (``applyDiffs accSt accSt'``), a rejected one leaving it as it
    was; ``forgetLedgerTables`` of the last state.
    """
    x, y, z = _vtx("Shelley"), _vtx("Babbage"), _vtx("Mary")
    seen: list[Any] = []

    def apply_tx(_cfg: Any, wti: Any, slot: int, tx: GenTx, st: Any) -> Any:
        seen.append((wti, slot, tx.era_index, st))
        if len(seen) == 2:  # y (the Examples bodies, so the TxIds, are equal across eras)
            raise ApplyTxErrException("y-err")
        return (f"diff-{len(seen)}",), f"validated-{len(seen)}"

    era = _forgetting(
        apply_tx=apply_tx,
        apply_diffs=lambda vals, diffs: (
            (*vals, *diffs) if isinstance(vals, tuple) else (vals, *diffs)
        ),
        forget_ledger_tables=lambda st: ("forgotten", st),
    )
    st = _ticked_ledger("Conway")
    cur = st.per_era.current.current_state
    with hfm.with_era_ledger_supports_mempool(_eras(SHELLEY, MARY, BABBAGE) | {CONWAY: era}):
        r = hfm.reapply_txs(_cfg(), 9, [(x, "tx", "ex"), (y, "ty", "ey"), (z, "tz", "ez")], st)
    dni = WhetherToIntervene.DO_NOT_INTERVENE
    assert seen == [
        (dni, 9, CONWAY, cur),
        (dni, 9, CONWAY, (cur, "diff-1")),
        (dni, 9, CONWAY, (cur, "diff-1")),
    ]
    assert r.validated_txs == (
        (hfm.HardForkValidatedGenTx(CONWAY, "validated-1"), "tx", "ex"),
        (hfm.HardForkValidatedGenTx(CONWAY, "validated-3"), "tz", "ez"),
    )
    ((inv,),) = (r.invalidated_txs,)
    assert inv.get_reason == hfm.HardForkApplyTxErrFromEra(CardanoEra.CONWAY, "y-err")
    assert inv.get_invalidated.era_index == CONWAY
    assert inv.get_invalidated.tx_id == y.validated.tx_id
    assert r.resulting_state.per_era.current.current_state == (
        "forgotten",
        (cur, "diff-1", "diff-3"),
    )


def test_reapply_of_a_mixed_batch_is_haskells_error() -> None:
    with hfm.with_era_ledger_supports_mempool(_eras(BABBAGE, CONWAY)):
        with pytest.raises(RuntimeError) as ei:
            hfm.reapply_txs(
                _cfg(),
                0,
                [(_vtx("Conway"), (), ()), (_vtx("Babbage"), (), ())],
                _ticked_ledger("Conway"),
            )
    assert str(ei.value) == itx.BATCH_SPANS_ERAS


# ---------------------------------------------------------------------------
# The remaining methods
# ---------------------------------------------------------------------------


def test_get_transaction_key_sets_is_the_tx_era_s() -> None:
    """``injectLedgerTables idx $ getTransactionKeySets tx`` (M:231-240); the injection is the
    identity on vibe's era-free tables.
    """
    keys = frozenset({"k"})
    with hfm.with_era_ledger_supports_mempool(
        {BABBAGE: FakeEra(get_transaction_key_sets=lambda _t: keys)}
    ):
        assert hfm.get_transaction_key_sets(case_gentx("Babbage")) is keys


def test_prepend_mempool_diffs_needs_aligned_states() -> None:
    """``Tele.alignExtend`` (M:249-269): same era → the era's ``prependMempoolDiffs``, with
    ``st2``'s ``TransitionInfo``, past and ``currentStart``; ``st1`` behind is the
    "un-aligned states" ``error``, ``st1`` ahead violates ``alignExtend``'s precondition.
    """
    conway = FakeEra(prepend_mempool_diffs=lambda a, b: ("merged", a, b))
    st1, st2 = _ticked_ledger("Conway"), _ticked_ledger("Conway")
    with hfm.with_era_ledger_supports_mempool({CONWAY: conway}):
        out = hfm.prepend_mempool_diffs(st1, st2)
        with pytest.raises(RuntimeError) as ei:
            hfm.prepend_mempool_diffs(_ticked_ledger("Babbage"), st2)
        assert str(ei.value) == hfm.PREPEND_UNALIGNED
        with pytest.raises(RuntimeError, match="alignExtend"):
            hfm.prepend_mempool_diffs(st2, _ticked_ledger("Babbage"))
    assert out.transition == st2.transition and out.per_era.past == st2.per_era.past
    assert out.per_era.current.current_start == st2.per_era.current.current_start
    assert out.per_era.current.current_state == (
        "merged",
        st1.per_era.current.current_state,
        st2.per_era.current.current_state,
    )


def test_apply_mempool_diffs_is_the_current_era_s() -> None:
    """``applyMempoolDiffs (ejectLedgerTables idx vals) (ejectLedgerTables idx keys) a`` (M:278-294)."""
    conway = FakeEra(apply_mempool_diffs=lambda v, k, a: ("applied", v, k, a))
    st = _ticked_ledger("Conway")
    with hfm.with_era_ledger_supports_mempool({CONWAY: conway}):
        out = hfm.apply_mempool_diffs("vals", "keys", st)
    assert out.transition == st.transition and out.per_era.past == st.per_era.past
    assert out.per_era.current.current_state == (
        "applied",
        "vals",
        "keys",
        st.per_era.current.current_state,
    )


def test_mk_mempool_apply_tx_error_injects_the_era_s() -> None:
    """``K $ injectApplyTxErr idx <$> mkMempoolApplyTxError tlst txt`` (M:296-305)."""
    st = _ticked_ledger("Conway")
    with hfm.with_era_ledger_supports_mempool(
        {CONWAY: FakeEra(mk_mempool_apply_tx_error=lambda _s, t: f"E {t}")}
    ):
        assert hfm.mk_mempool_apply_tx_error(st, "soft timeout") == hfm.HardForkApplyTxErrFromEra(
            CardanoEra.CONWAY, "E soft timeout"
        )
    with hfm.with_era_ledger_supports_mempool(
        {CONWAY: FakeEra(mk_mempool_apply_tx_error=lambda *_a: None)}
    ):
        assert hfm.mk_mempool_apply_tx_error(st, "x") is None


def test_the_instance_object_is_the_module_functions() -> None:
    inst = hfm.HardForkLedgerSupportsMempool()
    assert inst.tx_invariant(_tx(6)) is True
    tx = case_gentx("Conway")
    assert inst.tx_id(tx) == hfm.tx_id(tx) and inst.tx_wire_size(tx) == hfm.tx_wire_size(tx)


# ---------------------------------------------------------------------------
# Mutation checks: the key branches are each caught by a test above
# ---------------------------------------------------------------------------


def _mutant_rematch_keeps_foreign(per_era: Any, vtxs: Any, forget: Any) -> itx.RematchedTxs:
    return itx.RematchedTxs((), tuple((True, v, a, b) for v, a, b in vtxs))


def _mutant_no_wrong_era_first(cfg: Any, slot: int, vtxs: Any, st: Any) -> Any:
    r = _REAL_REAPPLY(cfg, slot, vtxs, st)
    return ReapplyTxsResult(tuple(reversed(r.invalidated_txs)), r.validated_txs, r.resulting_state)


_REAL_REAPPLY = hfm.reapply_txs


def _wire_size_check() -> None:
    from .test_hfc_match_tx import test_tx_wire_size_is_the_golden_s_length

    test_tx_wire_size_is_the_golden_s_length("Conway")


@pytest.mark.parametrize(
    ("target", "name", "mutant", "check"),
    [
        (
            itx,
            "rematch_validated_txs",
            _mutant_rematch_keeps_foreign,
            lambda: test_another_era_tx_that_decodes_is_upgraded("Babbage"),
        ),
        (
            hfm,
            "reapply_txs",
            _mutant_no_wrong_era_first,
            test_untranslatable_txs_come_first_as_wrong_era,
        ),
        (
            itx,
            "crosses_byron_boundary",
            lambda *_a: False,
            test_across_byron_nothing_is_forgotten_or_decoded,
        ),
        (
            hfm,
            "_era_tx_wire_size",
            lambda tx: len(hfm.encode_gentx_payload(tx)) + 1,
            _wire_size_check,
        ),
    ],
    ids=[
        "rematch-keeps-foreign",
        "wrong-era-not-first",
        "forget-across-byron",
        "wire-size-off-by-one",
    ],
)
def test_mutants_are_caught(
    monkeypatch: pytest.MonkeyPatch, target: Any, name: str, mutant: Any, check: Any
) -> None:
    check()  # the unmutated code passes
    monkeypatch.setattr(target, name, mutant)
    with pytest.raises(AssertionError):
        check()
