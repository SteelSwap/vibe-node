"""The Conway mempool instance of ``ShelleyBlock`` (plan part m7.8.9b), unit level.

Haskell: ``Ouroboros.Consensus.Shelley.Ledger.Mempool`` and ``Shelley.Eras`` at the
11.2.4 pin (ouroboros-consensus 88ae3dbc). The corpus-level checks against 11.2.4's
answers are tests/conformance/differential/tx/test_tx_corpus_consensus.py and
tests/conformance/test_ledger_apply_tx_vectors.py.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.ledger.supports_mempool import (
    ApplyTxErrException,
    ByteSize32,
    WhetherToIntervene,
)
from vibe.cardano.consensus.shelley import mempool as m
from vibe.cardano.core_types import TxId
from vibe.cardano.ledger.api.mempool import ApplyTxError, ValidatedTx
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, OrdExUnits
from vibe.cardano.ledger.eras.alonzo.rules.utxos import PassedUnexpectedly
from vibe.cardano.ledger.eras.conway.rules.ledger import (
    ConwayMempoolFailure,
    ConwayTxRefScriptsSizeTooBig,
    ConwayUtxowFailure,
)
from vibe.cardano.ledger.eras.conway.rules.utxo import (
    ExUnitsTooBigUTxO,
    MaxTxSizeUTxO,
    UtxosFailure,
)
from vibe.cardano.ledger.eras.conway.rules.utxos import ValidationTagMismatch
from vibe.cardano.ledger.eras.conway.rules.utxow import UtxoFailure
from vibe.cardano.mempool.node_ledger import MempoolFailClosed

TXID = TxId(bytes(range(32)))
VTM = ConwayUtxowFailure(
    UtxoFailure(UtxosFailure(ValidationTagMismatch(True, PassedUnexpectedly())))
)
OTHER = ConwayMempoolFailure("x")


# ---------------------------------------------------------------------------
# Validation (Data.Validation) and the measure errors
# ---------------------------------------------------------------------------


def test_validation_keeps_both_failures_in_order() -> None:
    """``f <$> a <*> b``: both failures, left first (``TxErrorSG``'s ``Semigroup``)."""
    e1, e2 = ApplyTxError((OTHER,)), ApplyTxError((VTM,))
    ok = m.Validation.ok(1)
    assert m.lift_a2(lambda a, b: (a, b), ok, m.Validation.ok(2)).success == (1, 2)
    assert m.lift_a2(lambda a, b: a, m.Validation.fail(e1), ok).failure == e1
    assert m.lift_a2(lambda a, b: a, ok, m.Validation.fail(e2)).failure == e2
    both = m.lift_a2(lambda a, b: a, m.Validation.fail(e1), m.Validation.fail(e2))
    assert both.failure == ApplyTxError((OTHER, VTM))
    with pytest.raises(ApplyTxErrException) as ei:
        m.run_validation(both)
    assert ei.value.err == ApplyTxError((OTHER, VTM))
    assert m.run_validation(ok) == 1


def _pp(max_tx: int, mem: int, steps: int) -> Any:
    return SimpleNamespace(
        cpp_max_tx_size=max_tx, cpp_max_tx_ex_units=OrdExUnits(ExUnits(mem, steps))
    )


def _tx_with(size: int, total: ExUnits, monkeypatch: pytest.MonkeyPatch) -> Any:
    from vibe.cardano.ledger.eras.alonzo import tx as alonzo_tx

    monkeypatch.setattr(alonzo_tx, "get_total_ex_units", lambda wits: total)
    return SimpleNamespace(size=lambda: size, wits=None)


def test_tx_measure_alonzo_reports_size_then_ex_units(monkeypatch: pytest.MonkeyPatch) -> None:
    """``txMeasureAlonzo``: ``MaxTxSizeUTxO`` then ``ExUnitsTooBigUTxO``, both when both fail
    (Mempool.hs:635-668); within the limits the measure is ``size + perTxOverhead``.
    """
    pp = _pp(100, 10, 10)
    got = m.tx_measure_alonzo(pp, _tx_with(100, ExUnits(10, 10), monkeypatch))
    assert got.success == m.AlonzoMeasure(
        ByteSize32(100 + m.PER_TX_OVERHEAD), m.from_ex_units(ExUnits(10, 10))
    )
    big = m.tx_measure_alonzo(pp, _tx_with(101, ExUnits(10, 11), monkeypatch)).failure
    assert big == ApplyTxError(
        (
            ConwayUtxowFailure(UtxoFailure(MaxTxSizeUTxO(supplied=101, expected=100))),
            ConwayUtxowFailure(
                UtxoFailure(
                    ExUnitsTooBigUTxO(
                        supplied=OrdExUnits(ExUnits(10, 11)), expected=OrdExUnits(ExUnits(10, 10))
                    )
                )
            ),
        )
    )
    # pointWiseExUnits (<=): one component over is enough.
    mem_over = m.tx_measure_alonzo(pp, _tx_with(1, ExUnits(11, 0), monkeypatch)).failure
    assert mem_over is not None and len(mem_over.failures) == 1


def test_ref_script_limit_is_inclusive(monkeypatch: pytest.MonkeyPatch) -> None:
    """``txMeasureRefScripts``: ``txsz <= 200 KiB`` passes, one more byte is
    ``ConwayTxRefScriptsSizeTooBig (Mismatch txsz limit)`` (Mempool.hs:755-786).
    """
    from vibe.cardano.ledger.eras.conway import utxo as conway_utxo

    tx = SimpleNamespace(
        body=SimpleNamespace(
            raw=SimpleNamespace(spend_inputs=frozenset(), reference_inputs=frozenset())
        )
    )
    limit = m.MAX_REF_SCRIPT_SIZE_PER_TX
    monkeypatch.setattr(conway_utxo, "tx_non_distinct_ref_scripts_size", lambda *a: limit)
    assert m.tx_measure_ref_scripts(None, {}, tx).success == m.RefScriptSize(ByteSize32(limit))
    monkeypatch.setattr(conway_utxo, "tx_non_distinct_ref_scripts_size", lambda *a: limit + 1)
    assert m.tx_measure_ref_scripts(None, {}, tx).failure == ApplyTxError(
        (ConwayTxRefScriptsSizeTooBig(supplied=limit + 1, expected=limit),)
    )


def test_mempool_failure_is_one_conway_mempool_failure() -> None:
    """``mkEraMkMempoolApplyTxError @ConwayEra txt = ConwayApplyTxError (singleton
    (ConwayMempoolFailure txt))`` (Eras.hs:208-215); its CBOR is ``[[7, txt]]``
    (``ConwayMempoolFailure`` is tag 7 of ``ConwayLedgerPredFailure``).
    """
    txt = 'MempoolTxTooSlow (2.5s) txid: TxId {unTxId = SafeHash "00"}'
    err = m.CONWAY_LEDGER_SUPPORTS_MEMPOOL.mk_mempool_apply_tx_error(None, txt)
    assert err == ApplyTxError((ConwayMempoolFailure(txt),))
    raw = txt.encode()
    assert err.to_cbor() == b"\x81\x82\x07" + bytes([0x78, len(raw)]) + raw


def test_show_tx_id_is_haskell_s_show() -> None:
    """``show (ShelleyTxId i)`` = ``condense`` = ``"txid: " <> show i``, ``TxId``'s derived
    ``Show`` (Mempool.hs:302-312): the text of the soft-timeout ``MempoolTxTooSlow``.
    """
    got = m.CONWAY_LEDGER_SUPPORTS_MEMPOOL.show_tx_id(TXID)
    assert got == 'txid: TxId {unTxId = SafeHash "' + bytes(range(32)).hex() + '"}'


@pytest.mark.parametrize(
    ("size", "want"),
    [
        (0, 3),
        (0x17, 3 + 0x17),
        (0x18, 4 + 0x18),
        (0xFF, 4 + 0xFF),
        (0x100, 5 + 0x100),
        (0xFFFF, 5 + 0xFFFF),
        (0x10000, 7 + 0x10000),
    ],
)
def test_wrap_cbor_in_cbor_overhead(size: int, want: int) -> None:
    """``wrapCBORinCBOROverhead``: tag 24 (2) + the byte-string head (1/2/3/5) + the payload (Mempool.hs:531-544)."""
    assert m.wrap_cbor_in_cbor_overhead(size) == want


def test_tx_wire_size_is_of_the_re_encoding() -> None:
    """``txWireSize = wrapCBORinCBOROverhead (tx ^. wireSizeTxF)``; ``wireSizeTxF`` the
    length of ``encCBOR tx`` (``ConwayTx.to_cbor``) (Mempool.hs:893).
    """
    gtx = m.GenTx(6, TXID, SimpleNamespace(to_cbor=lambda: b"\x84" + b"\x00" * 299))
    assert m.tx_wire_size(gtx) == m.CONWAY_LEDGER_SUPPORTS_MEMPOOL.tx_wire_size(gtx) == 2 + 3 + 300


# ---------------------------------------------------------------------------
# ShelleyValidatedTx and the flag
# ---------------------------------------------------------------------------


def test_shelley_validated_tx_compares_tx_ids() -> None:
    """``instance Eq (Validated (GenTx ...))``: on the ``TxId`` alone (Mempool.hs:160-167)."""
    a = m.ShelleyValidatedTx(TXID, ValidatedTx(object(), None, 1))  # type: ignore[arg-type]
    b = m.ShelleyValidatedTx(TXID, ValidatedTx(object(), None, 2))  # type: ignore[arg-type]
    c = m.ShelleyValidatedTx(TxId(b"\x01" * 32), a.vtx)
    assert a == b and hash(a) == hash(b) and a != c
    with pytest.raises(AttributeError):
        a.tx_id = c.tx_id  # type: ignore[misc]


def test_is_incorrect_claimed_flag() -> None:
    """``isIncorrectClaimedFlag @ConwayEra``: exactly one ``ConwayUtxowFailure (UtxoFailure
    (UtxosFailure (ValidationTagMismatch _ _)))`` (Eras.hs:338-352).
    """
    assert m.is_incorrect_claimed_flag(ApplyTxError((VTM,)))
    assert not m.is_incorrect_claimed_flag(ApplyTxError((VTM, OTHER)))
    assert not m.is_incorrect_claimed_flag(ApplyTxError((OTHER, VTM)))
    assert not m.is_incorrect_claimed_flag(ApplyTxError((OTHER,)))
    assert not m.is_incorrect_claimed_flag(
        ApplyTxError((ConwayUtxowFailure(UtxoFailure(MaxTxSizeUTxO(2, 1))),))
    )


@dataclass(frozen=True)
class _Tx:
    is_valid: bool


def _ledger(answers: list[Any], seen: list[bool], monkeypatch: pytest.MonkeyPatch) -> None:
    from vibe.cardano.ledger.api import mempool as api

    def apply(_g: Any, _env: Any, _st: Any, tx: Any) -> Any:
        seen.append(tx.is_valid)
        return answers.pop(0)

    monkeypatch.setattr(api, "apply_tx_with_full_validation", apply)


def test_do_not_intervene_claims_phase2_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    """``DoNotIntervene``: ``tx & isPhase2ValidTxL .~ Phase2Valid`` before the ledger runs
    (Eras.hs:257-259): a peer cannot make a node collect collateral by sending ``False``.
    """
    seen: list[bool] = []
    _ledger([("ms", "vtx")], seen, monkeypatch)
    assert m.apply_alonzo_based_tx(
        None, None, None, WhetherToIntervene.DO_NOT_INTERVENE, _Tx(False)
    ) == ("ms", "vtx")
    assert seen == [True]


def test_do_not_intervene_reapplies_on_an_incorrect_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The flag was wrong (``ValidationTagMismatch``): apply again with ``Phase2Invalid``,
    and that answer stands (Eras.hs:260-271); a second failure is thrown.
    """
    seen: list[bool] = []
    _ledger([ApplyTxError((VTM,)), ("ms", "vtx")], seen, monkeypatch)
    assert m.apply_alonzo_based_tx(
        None, None, None, WhetherToIntervene.DO_NOT_INTERVENE, _Tx(True)
    ) == ("ms", "vtx")
    assert seen == [True, False]
    seen.clear()
    _ledger([ApplyTxError((VTM,)), ApplyTxError((OTHER,))], seen, monkeypatch)
    with pytest.raises(ApplyTxErrException) as ei:
        m.apply_alonzo_based_tx(None, None, None, WhetherToIntervene.DO_NOT_INTERVENE, _Tx(True))
    assert ei.value.err == ApplyTxError((OTHER,)) and seen == [True, False]


def test_intervene_and_other_errors_are_thrown(monkeypatch: pytest.MonkeyPatch) -> None:
    """``Intervene`` applies the tx as sent and rethrows even ``ValidationTagMismatch``;
    ``DoNotIntervene`` rethrows anything that is not an incorrect flag.
    """
    seen: list[bool] = []
    _ledger([ApplyTxError((VTM,))], seen, monkeypatch)
    with pytest.raises(ApplyTxErrException):
        m.apply_alonzo_based_tx(None, None, None, WhetherToIntervene.INTERVENE, _Tx(False))
    assert seen == [False]
    seen.clear()
    _ledger([ApplyTxError((VTM, OTHER))], seen, monkeypatch)
    with pytest.raises(ApplyTxErrException):
        m.apply_alonzo_based_tx(None, None, None, WhetherToIntervene.DO_NOT_INTERVENE, _Tx(False))
    assert seen == [True]


# ---------------------------------------------------------------------------
# Failing closed
# ---------------------------------------------------------------------------


def _ticked() -> Any:
    from vibe.cardano.consensus.shelley.ledger import (
        ShelleyTransitionInfo,
        TickedShelleyLedgerState,
    )

    return TickedShelleyLedgerState(None, ShelleyTransitionInfo(0), None, {})


def test_an_unported_rule_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``NotImplementedError`` from the ledger (a Plutus script, m7.4.9b) is
    ``MempoolFailClosed`` naming the owner: neither accepted nor a made-up ledger error,
    and the LocalTxSubmission encoder answers it with no reply.
    """
    from vibe.cardano.mempool.node_ledger import MempoolFailClosedNoReply, encode_node_apply_tx_err

    def boom(_st: Any) -> Any:
        raise NotImplementedError("m7.4.9b")

    monkeypatch.setattr(m, "_stow", boom)
    inst = m.CONWAY_LEDGER_SUPPORTS_MEMPOOL
    gtx = m.GenTx(6, TXID, _Tx(True))
    for call in (
        lambda: inst.apply_tx(None, WhetherToIntervene.INTERVENE, 1, gtx, _ticked()),
        lambda: inst.reapply_tx(None, 1, m.ShelleyValidatedTx(TXID, None), _ticked()),  # type: ignore[arg-type]
    ):
        with pytest.raises(ApplyTxErrException) as ei:
            call()
        assert isinstance(ei.value.err, MempoolFailClosed)
        assert "m7.4.9b" in ei.value.err.reason
    with pytest.raises(MempoolFailClosedNoReply):
        encode_node_apply_tx_err(None)(ei.value.err)


def test_reapply_txs_is_the_class_default_fold() -> None:
    """The class default ``reapplyTxs`` (SupportsMempool.hs:184-201): a left fold of
    ``reapplyTx`` from the input state; a failing tx leaves the state unchanged and is
    consed onto the invalidated list (so newest first, never reversed), the valid ones
    keep the input order (``reverse val``), and the result forgets its tables.
    """
    from vibe.cardano.consensus.shelley.ledger import (
        ShelleyTransitionInfo,
        TickedShelleyLedgerState,
    )

    bad = {b"\x02", b"\x04"}
    seen: list[tuple[bytes, Any]] = []

    class Inst(m.ConwayLedgerSupportsMempool):
        def reapply_tx(self, cfg: Any, slot: int, vtx: Any, st: Any) -> Any:
            seen.append((vtx.vtx, st.ticked_shelley_ledger_tables))
            if vtx.vtx in bad:
                raise ApplyTxErrException(ApplyTxError((ConwayMempoolFailure(vtx.vtx.hex()),)))
            return replace(
                st, ticked_shelley_ledger_tables={**st.ticked_shelley_ledger_tables, vtx.vtx: 1}
            )

        def tx_forget_validated(self, vtx: Any) -> Any:
            return ("forgotten", vtx.vtx)

    st0 = TickedShelleyLedgerState(None, ShelleyTransitionInfo(0), None, {b"\x00": 0})
    items = [
        (m.ShelleyValidatedTx(TxId(bytes([i]) * 32), bytes([i])), f"d{i}", f"e{i}")
        for i in range(1, 6)
    ]
    r = Inst().reapply_txs(None, 7, items, st0)
    assert [x.get_invalidated for x in r.invalidated_txs] == [
        ("forgotten", b"\x04"),
        ("forgotten", b"\x02"),
    ]
    assert [x.get_reason.failures[0].text for x in r.invalidated_txs] == ["04", "02"]
    assert [v[0].vtx for v in r.validated_txs] == [b"\x01", b"\x03", b"\x05"]
    assert [v[1:] for v in r.validated_txs] == [("d1", "e1"), ("d3", "e3"), ("d5", "e5")]
    # each tx sees the state after the previous valid ones; a failure leaves it unchanged
    assert [sorted(t) for _, t in seen] == [
        [b"\x00"],
        [b"\x00", b"\x01"],
        [b"\x00", b"\x01"],
        [b"\x00", b"\x01", b"\x03"],
        [b"\x00", b"\x01", b"\x03"],
    ]
    assert r.resulting_state.ticked_shelley_ledger_tables is None


@pytest.mark.parametrize(
    "era",
    [
        CardanoEra.SHELLEY,
        CardanoEra.ALLEGRA,
        CardanoEra.MARY,
        CardanoEra.ALONZO,
        CardanoEra.BABBAGE,
    ],
)
def test_pre_conway_eras_fail_closed(era: CardanoEra) -> None:
    """DEFER-LOW: Shelley..Babbage refuse every tx with ``MempoolFailClosed``;
    ``mkMempoolApplyTxError`` is ``Nothing`` for them (Eras.hs:177-206).
    """
    inst = m.PreConwayLedgerSupportsMempool(era)
    gtx = m.GenTx(int(era), TXID, _Tx(True))
    for call in (
        lambda: inst.apply_tx(None, WhetherToIntervene.INTERVENE, 1, gtx, _ticked()),
        lambda: inst.reapply_tx(None, 1, None, _ticked()),
        lambda: inst.tx_measure_phase1(None, _ticked(), gtx),
        lambda: inst.tx_measure_phase2(None, _ticked(), gtx),
    ):
        with pytest.raises(ApplyTxErrException) as ei:
            call()
        assert isinstance(ei.value.err, MempoolFailClosed) and "DEFER-LOW" in ei.value.err.reason
    assert inst.mk_mempool_apply_tx_error(None, "x") is None
    with pytest.raises(NotImplementedError):
        inst.block_capacity_tx_measure(None, _ticked())


@pytest.mark.parametrize("era", [CardanoEra.BYRON, CardanoEra.CONWAY])
def test_pre_conway_instance_is_for_pre_conway_eras(era: CardanoEra) -> None:
    with pytest.raises(ValueError):
        m.PreConwayLedgerSupportsMempool(era)


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------


def test_table_operations() -> None:
    """``HasLedgerTables`` over the one UTxO table: left-biased ``union``, ``restrictKeys``,
    right-biased diff append, ``applyMempoolDiffs`` (Tables/Utils.hs), ``EmptyMK`` as ``None``.
    """
    from vibe.cardano.storage.ledger_db.api import Delete, Insert

    inst = m.CONWAY_LEDGER_SUPPORTS_MEMPOOL
    assert inst.union_values({1: "a"}, {1: "b", 2: "c"}) == {1: "a", 2: "c"}
    assert inst.restrict_values({1: "a", 2: "b"}, frozenset({2, 3})) == {2: "b"}
    assert inst.raw_prepend_diffs({1: Insert("a")}, {1: Delete()}) == {1: Delete()}
    st = replace(_ticked(), ticked_shelley_ledger_tables={1: Delete(), 3: Insert("z")})
    got = inst.apply_mempool_diffs({1: "a", 2: "b"}, frozenset({1, 2, 3}), st)
    assert got.ticked_shelley_ledger_tables == {2: "b", 3: "z"}
    assert inst.forget_ledger_tables(got).ticked_shelley_ledger_tables is None
    assert inst.project_ledger_tables(inst.forget_ledger_tables(got)) == {}
    assert inst.tx_measure_zero() == m.TxMeasure(m.AlonzoMeasure.zero(), m.RefScriptSize.zero())
