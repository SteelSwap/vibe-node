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
    # through ``applyBlock`` it is Shelley UnitTests.hs:428's case. Held off (M7.4.6).
    "InputSetEmptyUTxO": "unreachable through applyTx",
    # Kept for the Shelley-era decoder only: no Babbage or later rule raises it
    # (``babbageUtxoValidation`` raises ``BabbageOutputTooSmallUTxO``, Babbage Utxo.hs:415).
    "OutputTooSmallUTxO": "raised by no Conway rule",
    # A Byron address with over 64 bytes of attributes (``validateOutputBootAddrAttrsTooBig``,
    # Shelley Rules/Utxo.hs:551-565; run by Babbage Rules/Utxo.hs:407): no
    # generator kind builds one and no Conway Imp test has one. Held off (M7.4.6, VNODE-713).
    "OutputBootAddrAttrsTooBig": "no corpus kind",
    # ``unsafeLinearExtendEpochInfo slot`` never queries past the ticked slot, which is
    # inside the horizon (see the forecast test below).
    "OutsideForecast": "unreachable through applyTx and applyBlock",
}

#: The kind whose failure is a phase-2 ``CollectErrors`` vibe cannot encode yet
#: (``encode_conway_context_error``, M7.8.10): a UTXOS failure, judged by the gate's
#: registered strict xfail in tests/conformance/divergences/ledger-tx.toml.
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
