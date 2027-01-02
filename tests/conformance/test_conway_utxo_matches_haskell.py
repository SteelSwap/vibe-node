"""Conway's UTXO rule against Haskell's verdicts (M7.4.6, VNODE-463, LTX-9).

Haskell: ``conwayUtxoTransition`` (cardano-ledger 8af7a3a9,
eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Utxo.hs), its checks
``babbageUtxoValidation`` (eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/Utxo.hs:
340-427), its failures ``ConwayUtxoPredFailure`` (Conway Rules/Utxo.hs:77-140, CBOR
:322-348).

The evidence is the M7.4.21 gate corpus (tests/conformance/differential/tx/corpus):
transactions judged by the pinned 11.2.4 ledger oracle (``applyTx`` on the devnet
state, at protocol versions 10 and 11). This file reads its frozen verdicts and

* names, per ``ConwayUtxoPredFailure`` constructor, how many of Haskell's rejections
  carry it, and why the ones that carry none cannot (:data:`NOT_IN_CORPUS`);
* runs vibe's ``applyTx`` on every case of every kind where one appears, and on the
  ``coll_return`` kind (11 of whose cases put the collateral exactly at
  ``collateralPercentage``), and asks for Haskell's verdict and error bytes;
* checks the reference-input overlap at PV 10 (``BabbageNonDisjointRefInputs``) and
  its acceptance at PV 11 (``disjointRefInputs``, Babbage Rules/Utxo.hs:299-313).
* checks that ``MaxTxSizeUTxO`` and ``ExUnitsTooBigUTxO``, which reach Haskell's verdicts
  only through the mempool's ``txMeasure``, are the bytes vibe's ``applyTx`` gives.

The paths and orders no gate case pins (two failures whose order a reordering of
vibe's checks would change, a collateral return below its minimum, Byron outputs, a
Plutus bound past the horizon) are the ``utxo-order`` vectors: signed transactions of
:mod:`vibe.tools.conformance.utxo_order_cases` on the gate corpus's pre-states, judged by
the pinned e7 image (see :data:`ORDER_EXPECTED`).

``OutsideForecast`` cannot be produced through ``applyTx`` or ``applyBlock`` (see
:func:`test_outside_forecast_on_haskells_devnet_summary`); its check is run against the
epoch info of Haskell's own devnet ``Summary`` (the HFC summary vectors).
"""

from __future__ import annotations

import functools
import json
from collections import Counter
from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.eras.allegra.scripts import ValidityInterval
from vibe.cardano.ledger.eras.conway.rules import utxo as U
from vibe.tools.conformance import tx_corpus, txdiff

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

PVS = tx_corpus.PVS

#: Every ``ConwayUtxoPredFailure`` constructor, in tag order (Conway Rules/Utxo.hs:77-140).
CONSTRUCTORS = (
    "UtxosFailure",
    "BadInputsUTxO",
    "OutsideValidityIntervalUTxO",
    "MaxTxSizeUTxO",
    "InputSetEmptyUTxO",
    "FeeTooSmallUTxO",
    "ValueNotConservedUTxO",
    "WrongNetwork",
    "WrongNetworkWithdrawal",
    "OutputTooSmallUTxO",
    "OutputBootAddrAttrsTooBig",
    "OutputTooBigUTxO",
    "InsufficientCollateral",
    "ScriptsNotPaidUTxO",
    "ExUnitsTooBigUTxO",
    "CollateralContainsNonADA",
    "WrongNetworkInTxBody",
    "OutsideForecast",
    "TooManyCollateralInputs",
    "NoCollateralInputs",
    "IncorrectTotalCollateralField",
    "BabbageOutputTooSmallUTxO",
    "BabbageNonDisjointRefInputs",
)

#: The constructors no Haskell rejection in the corpus carries, and why.
NOT_IN_CORPUS = {
    # MEMPOOL's own check comes first: ``ConwayMempoolFailure`` (Conway Rules/Mempool.hs);
    # Shelley UnitTests.hs:407-428's case is transcribed at LEDGER
    # (rules/test_utxo_spec_imp.py); the applyBlock case is held (M7.0.11 part b).
    "InputSetEmptyUTxO": "unreachable through applyTx",
    # Kept for the Shelley-era decoder only: no Babbage or later rule raises it
    # (``babbageUtxoValidation`` raises ``BabbageOutputTooSmallUTxO``, Babbage Utxo.hs:415).
    "OutputTooSmallUTxO": "raised by no Conway rule",
    # A Byron address with over 64 bytes of attributes (``validateOutputBootAddrAttrsTooBig``,
    # Shelley Rules/Utxo.hs:551-565; run by Babbage Rules/Utxo.hs:407): no gate kind
    # builds one; the utxo-order vectors below do (Haskell's verdicts, e7).
    "OutputBootAddrAttrsTooBig": "no corpus kind",
    # ``unsafeLinearExtendEpochInfo slot`` never queries past the ticked slot, which is
    # inside the horizon (see the forecast test below).
    "OutsideForecast": "unreachable through applyTx and applyBlock",
}

#: The kind whose failure is a phase-2 ``CollectErrors`` (``BadTranslation``): a UTXOS
#: failure, judged with its bytes by the gate corpus's phase-2 tests (test_tx_corpus.py).
UTXOS_ONLY = frozenset({"plutus_extra_redeemer"})


def _constructor(cls: str) -> str | None:
    """The ``ConwayUtxoPredFailure`` constructor a failure-class path names, if any."""
    parts = cls.split(".")
    if "UtxoFailure" in parts:
        i = parts.index("UtxoFailure")
        if i + 1 < len(parts):
            return parts[i + 1]
    return None


@functools.cache
def _rows() -> list[dict[str, Any]]:
    return tx_corpus.load_cases()


@functools.cache
def _verdicts(pv: int) -> list[dict[str, Any]]:
    return tx_corpus.load_verdicts(pv)


@functools.cache
def _sink(pv: int) -> tx_corpus.CorpusLibrarySink:
    s = tx_corpus.CorpusLibrarySink(pv)
    s.prepare(_rows(), _verdicts(pv))
    return s


def _haskell_counts(pv: int, stage: str | None = None) -> tuple[Counter[str], set[str]]:
    """Haskell's rejections per constructor, and the kinds they are in (``stage``: only
    those of that mempool stage).
    """
    counts: Counter[str] = Counter()
    kinds: set[str] = set()
    for r, v in zip(_rows(), _verdicts(pv), strict=True):
        if stage is not None and v["mempool_stage"] != stage:
            continue
        for c in v["classes"] or ():
            con = _constructor(c)
            if con is not None:
                counts[con] += 1
                kinds.add(r["kind"])
    return counts, kinds


def test_every_constructor_is_in_the_corpus_or_recorded() -> None:
    """Each constructor is in some Haskell rejection at PV 10 or 11, or is one of
    :data:`NOT_IN_CORPUS` and in none.
    """
    seen: Counter[str] = Counter()
    for pv in PVS:
        seen += _haskell_counts(pv)[0]
    assert set(seen) <= set(CONSTRUCTORS), set(seen) - set(CONSTRUCTORS)
    for con in CONSTRUCTORS:
        if con in NOT_IN_CORPUS:
            assert seen[con] == 0, (con, seen[con])
        else:
            assert seen[con] > 0, con


@pytest.mark.parametrize("pv", PVS)
def test_vibe_gives_haskells_verdicts_on_the_utxo_kinds(pv: int) -> None:
    """Every case of every kind with a ``ConwayUtxoPredFailure`` in a Haskell verdict, and
    every ``coll_return`` case: vibe's ``applyTx`` accepts what Haskell accepts (same
    TxId) and rejects the rest with the same ``ApplyTxError`` bytes.
    """
    kinds = (_haskell_counts(pv, "applyTx")[1] | {"coll_return"}) - UTXOS_ONLY
    report = tx_corpus.run_shard(_sink(pv), pv, None, kinds=frozenset(kinds))
    judged = Counter(c.kind for c, _, _ in report.rows)
    assert set(judged) == kinds
    assert sum(judged.values()) > 1_000
    assert not report.disagreements, report.summary()


@pytest.mark.parametrize("pv", PVS)
def test_the_mempool_measure_failures_are_utxos_bytes(pv: int) -> None:
    """``MaxTxSizeUTxO`` and ``ExUnitsTooBigUTxO`` reach Haskell's verdicts only through
    the mempool's ``txMeasure`` (ouroboros-consensus Shelley/Ledger/Mempool.hs), which
    stops before ``applyTx`` and reports them as UTXO failures. Where a case fails nothing
    else (``corpus_too_big``, ``plutus_exunits_over``) vibe's ``applyTx`` gives exactly
    those bytes; the ``mut_oversize_over_limit`` padding also drops the metadata hash, a
    second failure ``txMeasure`` never reaches (M7.8.9's measure, not this rule).
    """
    counts, kinds = _haskell_counts(pv, "txMeasurePhase1")
    assert set(counts) == {"MaxTxSizeUTxO", "ExUnitsTooBigUTxO"}
    assert kinds == {"corpus_too_big", "plutus_exunits_over", "mut_oversize_over_limit"}
    sink = _sink(pv)
    n = 0
    for r, v in zip(_rows(), _verdicts(pv), strict=True):
        if r["kind"] in {"corpus_too_big", "plutus_exunits_over"}:
            assert v["mempool_stage"] == "txMeasurePhase1", r["n"]
            got = sink.judge(r)
            assert got.err_cbor is not None and got.err_cbor.hex() == v["err"], r["n"]
            n += 1
    assert n == 30


def _collateral_at_percentage(pv: int) -> list[dict[str, Any]]:
    """The ``coll_return`` cases with ``100 * totalCollateral == collateralPercentage *
    fee``: the boundary of ``validateInsufficientCollateral`` (``Val.scale 100 bal >=
    Val.scale prc fee``, Alonzo Rules/Utxo.hs:348-363).
    """
    pct = tx_corpus.context().collateral_percent
    out = []
    for r in _rows():
        if r["kind"] != "coll_return":
            continue
        body = cbor2.loads(bytes.fromhex(r["cbor"]))[0]
        if 100 * body[17] == pct * body[2]:
            out.append(r)
    return out


@pytest.mark.parametrize("pv", PVS)
def test_collateral_exactly_at_the_percentage_is_accepted(pv: int) -> None:
    """Collateral exactly ``collateralPercentage`` of the fee is enough, in Haskell and in vibe."""
    rows = _collateral_at_percentage(pv)
    assert len(rows) == 11
    vs = {v["n"]: v for v in _verdicts(pv)}
    sink = _sink(pv)
    for r in rows:
        h = tx_corpus.frozen_verdict(vs[r["n"]])
        assert h.stage is txdiff.Stage.ACCEPTED, r["n"]
        got = sink.judge(r)
        assert got.stage is txdiff.Stage.ACCEPTED and got.txid == h.txid, r["n"]


def test_reference_input_overlap_pv10_rejects_pv11_accepts() -> None:
    """``ref_overlap``: Haskell rejects every case at PV 10 with ``BabbageNonDisjointRefInputs``
    and accepts it at PV 11 (``disjointRefInputs`` holds only for ``pvMajor`` 9 and 10,
    Babbage Rules/Utxo.hs:299-313); vibe agrees on each, bytes included.
    """
    cases = [r for r in _rows() if r["kind"] == "ref_overlap"]
    assert cases
    for pv, want in ((10, txdiff.Stage.LEDGER_REJECT), (11, txdiff.Stage.ACCEPTED)):
        vs = {v["n"]: v for v in _verdicts(pv)}
        for r in cases:
            v = vs[r["n"]]
            assert txdiff.Stage(v["stage"]) is want, (pv, r["n"])
            if want is txdiff.Stage.LEDGER_REJECT:
                assert any(_constructor(c) == "BabbageNonDisjointRefInputs" for c in v["classes"])
        report = tx_corpus.run_shard(_sink(pv), pv, None, kinds=frozenset({"ref_overlap"}))
        assert len(report.rows) == len(cases)
        assert not report.disagreements, report.summary()


# ---------------------------------------------------------------------------
# OutsideForecast on Haskell's devnet Summary
# ---------------------------------------------------------------------------

SUMMARY = Path(__file__).parent / "vectors" / "consensus" / "hfc-summary" / "summary.oracle.jsonl"


@functools.cache
def _devnet_epoch_info() -> Any:
    """The ``EpochInfo`` of the Haskell node's HFC ``Summary`` on the devnet state at slot
    1349 (``summaryToEpochInfo``, the mempool's ``epochInfoPrecomputedTransitionInfo``,
    ouroboros-consensus HardFork/Combinator/Mempool.hs:162-167). Conway's era ends, as far
    as that summary can tell, at slot 2000 (the safe zone past the tip's epoch).
    """
    from vibe.cardano.consensus.hardfork.history.epoch_info import summary_to_epoch_info
    from vibe.cardano.consensus.hardfork.history.qry import decode_interpreter

    for line in SUMMARY.read_text().splitlines():
        row = json.loads(line)
        if row["name"] == "devnet-1349":
            summary = decode_interpreter(bytes.fromhex(row["interpreter_cbor"]), 8).summary
            assert summary.eras[-1].era_end.bound_slot == 2000
            return summary_to_epoch_info(summary)
    raise AssertionError("devnet-1349 is not in the HFC summary vectors")


@pytest.mark.parametrize(
    ("slot", "ifj", "redeemers", "want"),
    [
        (1350, None, True, []),  # no upper bound
        (1350, 1_000_000, False, []),  # no redeemers
        (1350, 1_000_000, True, []),  # far past the horizon: extended linearly from 1350
        (1350, 1999, True, []),
        (1350, 1000, True, []),  # in the past
        (1999, 5000, True, []),  # the last slot inside the horizon
        (2000, 2001, True, [U.OutsideForecast(2001)]),  # the ticked slot is past it
        (2000, 1999, True, []),  # ``ifj <= slot``: only ``ifj`` is asked, not the slot
        (2500, 2400, True, [U.OutsideForecast(2400)]),  # ``ifj <= slot``: ``ifj`` asked
        (2500, 2400, False, []),
    ],
)
def test_outside_forecast_on_haskells_devnet_summary(
    slot: int, ifj: int | None, redeemers: bool, want: list[Any]
) -> None:
    """``validateOutsideForecast`` (Alonzo Rules/Utxo.hs:379-398) on the epoch info of
    Haskell's own summary: ``epochInfoSlotToUTCTime (unsafeLinearExtendEpochInfo slot ei)
    sysSt ifj`` fails only when the epoch info cannot answer for ``min slot ifj``
    (cardano-slotting EpochInfo/Extend.hs:23-77). Through ``applyTx`` the slot is the
    ticked one, which the ticked state's summary always covers, so the failure cannot be
    met there: the rows past slot 2000 are the check alone.
    """
    vi = ValidityInterval(None, ifj)
    got = U.validate_outside_forecast(_devnet_epoch_info(), slot, vi, redeemers)
    assert got == want


def test_outside_forecast_cbor() -> None:
    """``OutsideForecast a -> Sum OutsideForecast 17 !> To a`` (Conway Rules/Utxo.hs:322-348)."""
    e = Encoder(Version(9))
    U.enc_conway_utxo_pred_failure(e, U.OutsideForecast(2001))
    assert e.result().hex() == "8211" + "1907d1"


# ---------------------------------------------------------------------------
# The paths and orders no gate case pins (VNODE-713's M7.4.6 cases)
# ---------------------------------------------------------------------------

ORDER_VECTORS = Path(__file__).parent / "vectors" / "ledger" / "utxo-order"

#: Haskell's failure classes of each case (the same at PV 10 and 11), the property the
#: case pins: two or more failures in Haskell's order, a collateral return checked with
#: the outputs, two outputs over ``maxValSize`` listed in reverse, the Byron attribute
#: limit to the byte. The bytes are compared below; this names what they say.
_U = "ConwayUtxowFailure.UtxoFailure."
_W = ["ConwayWdrlNotDelegatedToDRep", "ConwayWithdrawalsMissingAccounts"]
ORDER_EXPECTED: dict[str, list[str] | None] = {
    "fee-low-and-collateral-non-ada": [_U + "FeeTooSmallUTxO", _U + "CollateralContainsNonADA"],
    "fee-low-and-total-collateral-wrong": [
        _U + "FeeTooSmallUTxO",
        _U + "IncorrectTotalCollateralField",
    ],
    "fee-low-and-no-collateral": [
        _U + "FeeTooSmallUTxO",
        _U + "InsufficientCollateral",
        _U + "NoCollateralInputs",
    ],
    "fee-low-and-collateral-script-address": [_U + "FeeTooSmallUTxO", _U + "ScriptsNotPaidUTxO"],
    "collateral-script-and-tokens": [_U + "ScriptsNotPaidUTxO", _U + "CollateralContainsNonADA"],
    "collateral-tokens-then-script": [_U + "ScriptsNotPaidUTxO", _U + "CollateralContainsNonADA"],
    "collateral-parts-3-to-6": [
        _U + "ScriptsNotPaidUTxO",
        _U + "CollateralContainsNonADA",
        _U + "InsufficientCollateral",
        _U + "IncorrectTotalCollateralField",
    ],
    "collateral-insufficient-and-total-wrong": [
        _U + "InsufficientCollateral",
        _U + "IncorrectTotalCollateralField",
    ],
    "collateral-return-below-min": [_U + "BabbageOutputTooSmallUTxO"],
    "collateral-return-tokens-below-min": [_U + "BabbageOutputTooSmallUTxO"],
    "collateral-return-at-min": None,
    "output-and-collateral-return-below-min": [_U + "BabbageOutputTooSmallUTxO"],
    "two-outputs-over-max-val-size": [_U + "OutputTooBigUTxO"],
    "wrong-network-output-and-withdrawal": [
        *_W,
        _U + "WrongNetwork",
        _U + "WrongNetworkWithdrawal",
    ],
    "wrong-network-output-withdrawal-and-body": [
        *_W,
        _U + "WrongNetwork",
        _U + "WrongNetworkWithdrawal",
        _U + "WrongNetworkInTxBody",
    ],
    "byron-output-attrs-64": None,
    "byron-output-attrs-65": [_U + "OutputBootAddrAttrsTooBig"],
    "byron-output-unknown-attrs-65": [_U + "OutputBootAddrAttrsTooBig"],
    "byron-output-unknown-attrs-64": None,
    "byron-outputs-two-too-big": [_U + "OutputBootAddrAttrsTooBig"],
    "byron-attrs-too-big-and-mainnet": [
        *_W,
        _U + "OutputBootAddrAttrsTooBig",
        _U + "WrongNetwork",
        _U + "WrongNetworkWithdrawal",
    ],
    "byron-output-mainnet": [_U + "WrongNetwork"],
    "plutus-upper-bound-past-horizon": [_U + "UtxosFailure.CollectErrors"],
}


@functools.cache
def _order_rows() -> tuple[dict[str, Any], ...]:
    lines = (ORDER_VECTORS / "cases.jsonl").read_text().splitlines()
    return tuple(json.loads(x) for x in lines if x)


@functools.cache
def _order_sink(pv: int) -> tx_corpus.CorpusLibrarySink:
    """The gate sink, the vibe MEMPOOL on the gate corpus's pre-state. Its epoch info is
    the one Haskell's ledger has: the HFC ``Summary`` of the devnet state (horizon slot
    2000), as the node's ``completeLedgerConfig'`` gives it (ouroboros-consensus
    HardFork/Combinator/Basics.hs, vibe ``complete_ledger_config``; ``txdiff.devnet_globals``
    since the M7.4.21 harness fix of wave V).
    """
    s = tx_corpus.CorpusLibrarySink(pv)
    s.prepare((), ())
    from vibe.cardano.consensus.hardfork.history.qry import PastHorizonException

    s.globals.epoch_info.epoch_info_slot_to_relative_time(1999)
    with pytest.raises(PastHorizonException):  # the summary's horizon, slot 2000
        s.globals.epoch_info.epoch_info_slot_to_relative_time(2000)
    return s


def test_order_cases_are_the_frozen_bytes_on_the_corpus_state() -> None:
    """The builders regenerate every frozen transaction, and Haskell judged them on the
    gate corpus's pre-states (the ``pre_nes_sha256`` of each version).
    """
    from vibe.tools.conformance import utxo_order_cases

    rows = _order_rows()
    assert [r["name"] for r in rows] == utxo_order_cases.names() == list(ORDER_EXPECTED)
    for r in rows:
        assert utxo_order_cases.build(r["name"]).hex() == r["cbor"], r["name"]
    meta = json.loads((ORDER_VECTORS / "meta.json").read_text())
    corpus = json.loads(tx_corpus.META.read_text())["states"]
    for pv in PVS:
        assert meta["states"][f"pv{pv}"]["pre_nes_sha256"] == corpus[f"pv{pv}"]["pre_nes_sha256"]
    assert meta["oracle"]["image_id"].startswith("sha256:47a3d1a8")  # e7


@pytest.mark.parametrize("pv", PVS)
def test_order_cases_haskell_classes(pv: int) -> None:
    """Haskell's failure classes of every case are the ones it pins (accepted: none)."""
    for r in _order_rows():
        h = r[f"pv{pv}"]
        assert h["classes"] == ORDER_EXPECTED[r["name"]], r["name"]
        want = "accepted" if ORDER_EXPECTED[r["name"]] is None else "ledger_reject"
        assert h["stage"] == want and h["mempool_stage"] in (None, "applyTx"), r["name"]


@pytest.mark.parametrize("pv", PVS)
@pytest.mark.parametrize("name", list(ORDER_EXPECTED))
def test_order_cases_give_haskells_verdict_and_bytes(name: str, pv: int) -> None:
    """The vibe ``applyTx`` gives Haskell's stage, TxId and ``ApplyTxError`` bytes, on every
    case. ``plutus-upper-bound-past-horizon``'s ``CollectErrors`` holds a
    ``TimeTranslationPastHorizon`` whose text is ``show`` of the ``PastHorizonException``
    (call stack and summary): vibe gives the same failure
    (:func:`test_upper_bound_past_the_horizon_is_a_collect_error`) and, since M7.8.10c's
    ``encode_conway_context_error``, the same bytes up to that text (byte 16, the text's
    head after ``[3, [8, [7, ...``). The text names GHC unit IDs of one build: a strict
    xfail in the ledger-tx divergence registry.
    """
    row = {r["name"]: r for r in _order_rows()}[name]
    h = row[f"pv{pv}"]
    got = _order_sink(pv).judge({"cbor": row["cbor"], "base_n": None})
    assert got.stage.value == h["stage"]
    assert got.txid is not None and got.txid.hex() == h["txid"]
    have = None if got.err_cbor is None else got.err_cbor.hex()
    if have != h["err"] and have is not None and h["err"] is not None:
        at = next(
            (
                i
                for i, (a, b) in enumerate(zip(bytes.fromhex(have), bytes.fromhex(h["err"])))
                if a != b
            ),
            min(len(have), len(h["err"])) // 2,
        )
        raise AssertionError(f"ApplyTxError bytes first differ at byte {at}: {have[:80]}…")
    assert have == h["err"]


@pytest.mark.parametrize("pv", PVS)
def test_upper_bound_past_the_horizon_is_a_collect_error(pv: int) -> None:
    """A PlutusV3 spend whose upper bound (slot 10,000,000) is past the horizon (2000):
    ``validateOutsideForecast`` passes (``unsafeLinearExtendEpochInfo``, Alonzo
    Rules/Utxo.hs:379-398), but the script context's ``transValidityInterval`` asks the
    unextended epoch info (``epochInfoSlotToUTCTime``, cardano-ledger-core
    Plutus/TxInfo.hs:160-176), so UTXOS fails with ``CollectErrors [BadTranslation
    (TimeTranslationPastHorizon _)]``: Haskell's verdict, and vibe's.
    """
    from vibe.cardano.ledger.api import mempool
    from vibe.cardano.ledger.eras.conway.rules.utxo import UtxosFailure
    from vibe.cardano.ledger.eras.conway.rules.utxow import UtxoFailure

    row = {r["name"]: r for r in _order_rows()}["plutus-upper-bound-past-horizon"]
    text = row[f"pv{pv}"]["text"]
    for part in ("UtxosFailure (CollectErrors (BadTranslation", "TimeTranslationPastHorizon"):
        assert part in text
    s = _order_sink(pv)
    tx = txdiff._decode_conway_tx(bytes.fromhex(row["cbor"]))
    got = mempool.apply_tx_with_full_validation(s.globals, s.env, s.start, tx)
    assert isinstance(got, mempool.ApplyTxError)
    (f,) = got.failures  # ConwayUtxowFailure (UtxoFailure (UtxosFailure ...)) alone
    assert isinstance(f.failure, UtxoFailure) and isinstance(f.failure.failure, UtxosFailure)
    (err,) = f.failure.failure.failure.errors
    assert type(err).__name__ == "BadTranslation"
    assert "TimeTranslationPastHorizon" in repr(err)


# ---------------------------------------------------------------------------
# The order of babbageUtxoValidation's last four checks: block-path cases
# ---------------------------------------------------------------------------


def _leaf_names(failures: Any) -> list[str]:
    """The innermost constructor name of each failure of a ``BlockTransitionError``."""
    out = []
    for f in failures:
        cur = f
        for _ in range(8):
            nxt = getattr(cur, "failure", None) or getattr(cur, "error", None)
            if nxt is None:
                break
            cur = nxt
        out.append(type(cur).__name__)
    return out


@functools.cache
def _block_tail_vibe() -> dict[str, list[str]]:
    """The vibe BBODY on each block-path case, on vibe's own state after chain block 1."""
    from vibe.tools.conformance import bbody_cases as bc
    from vibe.tools.conformance import utxo_order_cases as uoc
    from vibe.tools.conformance.blockdiff import LibraryExtLedgerSink, _block_transition_error

    blocks = bc.chain()
    sink = LibraryExtLedgerSink(bc.CHAIN / "env/configuration.yaml")
    state = sink.load_state(bc.CHAIN / "snapshot" / bc.START_SNAPSHOT)
    state = sink.apply(state, blocks[1].raw, "validate").state
    out = {}
    for name in uoc.BLOCK_TAIL_CASES:
        v = sink.apply(state, uoc.block_tail_case(name, blocks[2]), "validate")
        assert not v.accepted
        out[name] = _leaf_names(_block_transition_error(v.exception).failures)
    return out


def test_block_tail_cases_fail_both_checks_of_their_pair() -> None:
    """The block-path cases for the last four checks (Babbage Rules/Utxo.hs:416-427) are
    what they say: block 2's PlutusV3 transaction over ``maxTxSize`` (16,384), over
    ``maxTxExUnits`` steps, with four collateral inputs (``maxCollateralInputs`` 3) or the
    mainnet network id, the header kept; and vibe's BBODY reports both failures of each
    pair. Their order is not checked here: it is pinned once Haskell's ``apply_block``
    answer for them is frozen (held row, M7.4.6), as the ``bbody_cases`` vectors are.
    """
    import dataclasses

    from vibe.tools.conformance import bbody_cases as bc
    from vibe.tools.conformance import utxo_order_cases as uoc
    from vibe.tools.conformance.mutations import encode, map_get

    blocks = bc.chain()
    b = blocks[2]
    head = b.header_offset + b.header_size
    for name, (edits, pair) in uoc.BLOCK_TAIL_CASES.items():
        raw = uoc.block_tail_case(name, b)
        assert raw[:head] == b.raw[:head], name
        bodies, wits, aux, _ = bc.body_fields(dataclasses.replace(b, raw=raw))
        tx = bc.PLUTUS_V3_TX
        a = {int(k.arg): v for k, v in aux.pairs()}.get(tx)  # type: ignore[arg-type]
        size = 1 + len(encode(bodies.children[tx])) + len(encode(wits.children[tx]))
        size += 1 if a is None else len(encode(a))
        assert (size > uoc.CHAIN_MAX_TX_SIZE) == edits.get("pad", False), name
        steps = int(bc.redeemer_ex_units(wits.children[tx])[0].children[1].arg)  # type: ignore[arg-type]
        assert (steps > uoc.CHAIN_MAX_TX_EX_UNITS_STEPS) == ("steps" in edits), name
        coll = map_get(bodies.children[tx], 13)
        assert coll is not None
        n_coll = len(coll.children[0].children)
        assert (n_coll > uoc.CHAIN_MAX_COLLATERAL_INPUTS) == ("extra_collateral" in edits), name
        net = map_get(bodies.children[tx], 15)
        assert (net is not None and net.arg == 1) == ("network" in edits), name
        leaves = _block_tail_vibe()[name]
        assert leaves.count(pair[0]) == leaves.count(pair[1]) == 1, (name, leaves)
