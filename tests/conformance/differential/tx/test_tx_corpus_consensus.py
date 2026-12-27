"""The M7.4.21 gate corpus through vibe's Conway mempool instance (plan part m7.8.9b).

:class:`~vibe.tools.conformance.tx_corpus_consensus.ConsensusSink` runs every
decodable corpus case through
:class:`~vibe.cardano.consensus.shelley.mempool.ConwayLedgerSupportsMempool` in
``pureTryAddTx``'s step order (``txMeasurePhase1``, ``applyMempoolDiffs`` of the
transaction's keys, ``txMeasurePhase2``, ``applyTx``; ouroboros-consensus
Mempool/Update.hs:209-347), from the frozen ticked state with its UTxO unstowed into a
table, and must give 11.2.4's stage, mempool step, TxId and era-local
``ApplyTxError`` bytes at PV 10 and PV 11. That includes the 120 ``txMeasure`` cases per
PV that the library sink of test_tx_corpus.py never sees.

The Plutus kinds (:data:`~vibe.tools.conformance.tx_corpus.PHASE2_KINDS`) give
Haskell's verdicts through the instance since M7.4.9b's script collection and
evaluation, none fails closed; ``plutus_extra_redeemer``'s ``BadTranslation`` bytes
are held with M7.8.10's context-error encoder (a PLU-1 strict xfail,
tests/conformance/divergences/ledger-tx.toml), as in test_tx_corpus.py.

``DoNotIntervene`` (a peer's transaction, ``applyAlonzoBasedTx``, Shelley/Eras.hs:233-275)
is checked against ``do_not_intervene.jsonl.gz``: the oracle's ``apply_tx`` with
``intervene: false`` on every decodable case whose is-valid flag is ``False``, frozen
from the pinned e4 image.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.conformance import tx_corpus, tx_corpus_consensus
from vibe.tools.oracle.ledger import is_pinned

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

ROWS = tx_corpus.load_cases()
SHARDS = tx_corpus.shards(len(ROWS))
PVS = tx_corpus.PVS
PHASE2 = tx_corpus.PHASE2_KINDS
MEASURE = frozenset({"txMeasurePhase1", "txMeasurePhase2"})

_SINKS: dict[int, tx_corpus_consensus.ConsensusSink] = {}


def _sink(pv: int) -> tx_corpus_consensus.ConsensusSink:
    if pv not in _SINKS:
        s = tx_corpus_consensus.ConsensusSink(pv)
        s.prepare(ROWS, tx_corpus.load_verdicts(pv))
        _SINKS[pv] = s
    return _SINKS[pv]


def _want(v: dict[str, Any]) -> tuple[Any, ...]:
    return (v["stage"], v["mempool_stage"], v["txid"], v["err"])


def _have(g: tx_corpus_consensus.ConsensusVerdict) -> tuple[Any, ...]:
    return (g.stage, g.mempool_stage, g.txid, g.err)


@pytest.mark.parametrize(
    ("pv", "shard"),
    [(pv, s) for pv in PVS for s in SHARDS],
    ids=[f"pv{pv}-{s:02d}" for pv in PVS for s in SHARDS],
)
def test_instance_matches_haskell(pv: int, shard: int) -> None:
    """Every decodable case of the shard outside :data:`PHASE2`: Haskell's stage, step, TxId, bytes."""
    sink = _sink(pv)
    lo, hi = shard * tx_corpus.SHARD, (shard + 1) * tx_corpus.SHARD
    bad = []
    for r, v in zip(ROWS[lo:hi], tx_corpus.load_verdicts(pv)[lo:hi], strict=True):
        if v["stage"] == "undecodable" or r["kind"] in PHASE2:
            continue
        got = sink.judge(r)
        if _have(got) != _want(v):
            bad.append((r["n"], r["kind"], _want(v), _have(got)))
    assert not bad, bad[:3]


@pytest.mark.parametrize("pv", PVS)
def test_the_measure_cases_are_judged(pv: int) -> None:
    """The 120 ``txMeasurePhase1``/``txMeasurePhase2`` cases per PV (held off by
    test_tx_corpus.py's library sink): ``MaxTxSizeUTxO``, ``ExUnitsTooBigUTxO`` and
    ``ConwayTxRefScriptsSizeTooBig`` at the right step, byte for byte; the
    ``ref_size_over_by_one`` kind is one byte over ``ppMaxRefScriptSizePerTxG``.
    """
    sink = _sink(pv)
    seen: Counter[tuple[str, str]] = Counter()
    for r, v in tx_corpus.iter_rows(pv):
        if v["mempool_stage"] not in MEASURE:
            continue
        got = sink.judge(r)
        assert _have(got) == _want(v), (r["n"], r["kind"])
        seen[(r["kind"], v["mempool_stage"])] += 1
    assert sum(seen.values()) == 120, seen
    assert seen[("ref_size_over_by_one", "txMeasurePhase2")] == 20
    assert seen[("ref_scripts_over_limit", "txMeasurePhase2")] == 40
    assert seen[("plutus_exunits_over", "txMeasurePhase1")] == 20


_PHASE2: dict[int, tuple[list[Any], int, Counter[str]]] = {}


def _held(e: NotImplementedError) -> bool:
    """The error bytes need ``encode_conway_context_error`` (TxInfo.hs:244-268), held for M7.8.10."""
    return str(e).startswith("encode_conway_context_error")


def _phase2(pv: int) -> tuple[list[Any], int, Counter[str]]:
    """The Plutus kinds through the instance: wrong verdicts, fail-closed cases, held cases."""
    if pv in _PHASE2:
        return _PHASE2[pv]
    sink = _sink(pv)
    wrong, closed, held = [], 0, Counter[str]()
    for r, v in tx_corpus.iter_rows(pv):
        if r["kind"] not in PHASE2 or v["stage"] == "undecodable":
            continue
        try:
            got = sink.judge(r)
        except NotImplementedError as e:
            if not _held(e):
                raise
            held[r["kind"]] += 1
            continue
        if got.stage == "fail_closed":
            closed += 1
        elif _have(got) != _want(v):
            wrong.append((r["n"], r["kind"], _want(v), _have(got)))
    _PHASE2[pv] = (wrong, closed, held)
    return _PHASE2[pv]


@pytest.mark.parametrize("pv", PVS)
def test_phase2_kinds_match_haskell(pv: int) -> None:
    """The 430 Plutus cases per PV through the instance since M7.4.9b: Haskell's stage, step,
    TxId and bytes, none fails closed. Only ``plutus_extra_redeemer``'s 20 cases are held
    (their ``BadTranslation`` bytes, the next test).
    """
    wrong, closed, held = _phase2(pv)
    assert not wrong, wrong[:3]
    assert closed == 0, closed
    assert held == Counter({"plutus_extra_redeemer": 20}), held


@pytest.mark.parametrize("pv", PVS)
def test_phase2_extra_redeemer_bytes_wait_on_m7_8_10(pv: int) -> None:
    """``plutus_extra_redeemer`` through the instance: the ``BadTranslation`` payload's
    ``EncCBOR (ConwayContextError)`` (TxInfo.hs:244-268) is held with M7.8.10's purpose
    encoders. Strict xfail (ledger-tx.toml, PLU-1).
    """
    _wrong, _closed, held = _phase2(pv)
    if held:
        raise NotImplementedError(
            f"encode_conway_context_error: {sum(held.values())} plutus_extra_redeemer cases "
            f"at pv{pv} (M7.8.10)"
        )


@pytest.mark.parametrize(
    ("pv", "shard"),
    [(pv, s) for pv in PVS for s in SHARDS],
    ids=[f"pv{pv}-{s:02d}" for pv in PVS for s in SHARDS],
)
def test_instance_post_state_matches_haskell(pv: int, shard: int) -> None:
    """Every frozen ``post_nes_sha256`` outside :data:`PHASE2`: the instance's ``DiffMK``
    applied to the anchor's table, stowed into its ``NewEpochState``, hashes as Haskell's.
    """
    sink = _sink(pv)
    lo, hi = shard * tx_corpus.SHARD, (shard + 1) * tx_corpus.SHARD
    bad = []
    for r, v in zip(ROWS[lo:hi], tx_corpus.load_verdicts(pv)[lo:hi], strict=True):
        want = v.get("post_nes_sha256")
        if want is None or r["kind"] in PHASE2:
            continue
        if sink.post_state_sha256(r) != want:
            bad.append((r["n"], r["kind"]))
    assert not bad, bad[:10]


@pytest.mark.parametrize(
    ("pv", "shard"),
    [(pv, s) for pv in PVS for s in SHARDS],
    ids=[f"pv{pv}-{s:02d}" for pv in PVS for s in SHARDS],
)
def test_reapply_through_the_instance(pv: int, shard: int) -> None:
    """``reapplyShelleyTx`` (Mempool.hs:343-372) of each accepted case's
    ``ShelleyValidatedTx`` on the ``applyTx`` input state gives the ``applyTx`` result:
    the same ``NewEpochState`` and the input values with the ``DiffMK`` applied
    (``ValuesMK``); ``reapplyTxs`` keeps it valid; reapplying on top of its own result
    finds the inputs spent.
    """
    from vibe.cardano.consensus.ledger.supports_mempool import (
        ApplyTxErrException,
        WhetherToIntervene,
    )
    from vibe.cardano.storage.ledger_db.diff import apply_diff

    sink = _sink(pv)
    inst, cfg = sink.inst, sink.cfg
    slot = tx_corpus.MEMPOOL_SLOT
    lo, hi = shard * tx_corpus.SHARD, (shard + 1) * tx_corpus.SHARD
    n = 0
    for r, v in zip(ROWS[lo:hi], tx_corpus.load_verdicts(pv)[lo:hi], strict=True):
        if v["stage"] != "accepted" or r["kind"] in PHASE2:
            continue
        got, _, applied = sink.add(
            sink.state_for(r), bytes.fromhex(r["cbor"]), WhetherToIntervene.INTERVENE
        )
        assert got.stage == "accepted", r["n"]
        st, st2, vtx = applied
        again = inst.reapply_tx(cfg, slot, vtx, st)
        assert again.ticked_shelley_ledger_state == st2.ticked_shelley_ledger_state, r["n"]
        assert again.ticked_shelley_ledger_tables == apply_diff(
            st.ticked_shelley_ledger_tables, st2.ticked_shelley_ledger_tables
        ), r["n"]
        res = inst.reapply_txs(cfg, slot, [(vtx, None, r["n"])], st)
        assert [x[2] for x in res.validated_txs] == [r["n"]] and not res.invalidated_txs
        assert res.resulting_state.ticked_shelley_ledger_tables is None
        if st.ticked_shelley_ledger_tables:  # spends something
            with pytest.raises(ApplyTxErrException):
                inst.reapply_tx(cfg, slot, vtx, again)
        assert inst.tx_forget_validated(vtx).tx_id.hex() == v["txid"]
        n += 1
    assert n or not any(
        v["stage"] == "accepted" and r["kind"] not in PHASE2
        for r, v in zip(ROWS[lo:hi], tx_corpus.load_verdicts(pv)[lo:hi], strict=True)
    )


# ---------------------------------------------------------------------------
# Intervene vs DoNotIntervene
# ---------------------------------------------------------------------------

DNI = tx_corpus_consensus.DO_NOT_INTERVENE
DNI_META = json.loads(tx_corpus_consensus.DO_NOT_INTERVENE_META.read_text())


def test_do_not_intervene_file_is_what_the_meta_says() -> None:
    """The frozen ``intervene: false`` answers: pinned image, this corpus, every is-valid-false case."""
    raw = DNI.read_bytes()
    assert DNI_META["file"] == {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
    assert tx_corpus.gz(gzip.decompress(raw)) == raw
    assert is_pinned(DNI_META["oracle"]["image_id"])
    assert DNI_META["oracle"]["target"] == "cardano-node 11.2.4"
    assert (
        DNI_META["corpus_meta_sha256"] == hashlib.sha256(tx_corpus.META.read_bytes()).hexdigest()
    )
    targets = {r["n"] for r in tx_corpus_consensus.is_valid_false_rows(ROWS)}
    frozen = tx_corpus_consensus.load_do_not_intervene()
    assert len(targets) == DNI_META["cases_per_pv"] == 90
    for pv in PVS:
        assert set(frozen[pv]) == targets, pv


@pytest.mark.parametrize("pv", PVS)
def test_do_not_intervene_matches_haskell(pv: int) -> None:
    """A peer's transaction with the flag ``False`` and no Plutus script: vibe sets it to
    ``Phase2Valid`` before the ledger runs, as ``applyAlonzoBasedTx`` does, and gives
    Haskell's ``DoNotIntervene`` verdict and bytes; ``Intervene`` gives the frozen
    corpus verdict (``ValidationTagMismatch`` and the rest). The two differ on every
    ``mut_is_valid_false`` case (rejected, then accepted).
    """
    from vibe.cardano.consensus.ledger.supports_mempool import WhetherToIntervene

    sink = _sink(pv)
    vs = tx_corpus.load_verdicts(pv)
    flipped = 0
    for n, h in tx_corpus_consensus.load_do_not_intervene()[pv].items():
        if h["kind"] in PHASE2:
            continue
        r = ROWS[n]
        got = sink.judge(r, WhetherToIntervene.DO_NOT_INTERVENE)
        assert (got.stage, got.mempool_stage, got.err) == (
            h["stage"],
            h["mempool_stage"],
            h["err"],
        ), n
        assert _have(sink.judge(r, WhetherToIntervene.INTERVENE)) == _want(vs[n]), n
        flipped += vs[n]["stage"] != h["stage"]
    assert flipped >= 30, flipped


@pytest.mark.parametrize("pv", PVS)
def test_do_not_intervene_plutus_matches_haskell(pv: int) -> None:
    """``plutus_is_valid_false`` under ``DoNotIntervene``: Haskell flips the flag, runs the
    script and accepts; since M7.4.9b vibe does too (``applyAlonzoBasedTx``,
    Shelley/Eras.hs:233-275), none fails closed, with the frozen ``intervene: false``
    answers' stage, step and bytes.
    """
    from vibe.cardano.consensus.ledger.supports_mempool import WhetherToIntervene

    sink = _sink(pv)
    judged = 0
    for n, h in tx_corpus_consensus.load_do_not_intervene()[pv].items():
        if h["kind"] not in PHASE2:
            continue
        got = sink.judge(ROWS[n], WhetherToIntervene.DO_NOT_INTERVENE)
        assert got.stage != "fail_closed", n
        assert (got.stage, got.mempool_stage, got.err) == (
            h["stage"],
            h["mempool_stage"],
            h["err"],
        ), n
        judged += 1
    assert judged > 0


# ---------------------------------------------------------------------------
# EVID-3, the mempool's own error, the store-backed gov state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("pv", PVS)
def test_a_short_pool_metadata_hash_is_admitted(pv: int) -> None:
    """EVID-3: a signed pool registration with a 31-byte metadata hash is valid in Haskell
    (``PoolMetadata``'s hash is a plain ``ByteString``, checked only for being at most 32
    bytes by POOL, Shelley Rules/Pool.hs:245-250) and the instance admits all 20; a
    33-byte one is POOL's ``PoolMedataHashTooBig``, byte for byte.
    """
    sink = _sink(pv)
    seen = Counter()
    for r, v in tx_corpus.iter_rows(pv):
        if r["kind"] in ("pool_metadata_hash_31", "pool_metadata_hash_33"):
            assert _have(sink.judge(r)) == _want(v), r["n"]
            seen[(r["kind"], v["stage"])] += 1
    assert seen == {
        ("pool_metadata_hash_31", "accepted"): 20,
        ("pool_metadata_hash_33", "ledger_reject"): 20,
    }


def test_conway_mempool_failure_bytes_are_haskell_s() -> None:
    """``mkMempoolApplyTxError`` (``ConwayMempoolFailure txt``, Shelley/Eras.hs:208-215)
    writes the bytes Haskell writes for that constructor: every frozen rejection that is
    one ``ConwayMempoolFailure`` (tag 7: the MEMPOOL rule's "All inputs are spent" and
    unelected-committee texts, Rules/Mempool.hs:126-170) is byte-equal to the instance's
    error built from the same text.
    """
    import cbor2

    sink = _sink(10)
    seen: Counter[str] = Counter()
    for pv in PVS:
        for _r, v in tx_corpus.iter_rows(pv):
            if not v["err"]:
                continue
            raw = bytes.fromhex(v["err"])
            failures = cbor2.loads(raw)
            if len(failures) != 1 or failures[0][0] != 7:
                continue
            text = failures[0][1]
            assert sink.inst.mk_mempool_apply_tx_error(sink.start, text).to_cbor() == raw
            seen[text[:20]] += 1
    assert sum(seen.values()) >= 300 and len(seen) >= 2, seen


def test_the_stored_pulser_gov_state_is_decoded_once(tmp_path: Path, monkeypatch: Any) -> None:
    """A ticked state decoded into a ``StateStore`` holds a ``StoredPulserGovState``
    (4.21 left this mempool state to M7.8.9). The instance decodes it once per ticked
    state, not per transaction, and judges a shard as the in-memory state does.
    """
    from vibe.cardano.ledger.api import mempool as api
    from vibe.cardano.ledger.state_store.snapshots import StoredPulserGovState
    from vibe.cardano.ledger.state_store.store import StateStore

    calls = []
    real = api.typed_gov_state

    def spy(gov: Any) -> Any:
        if type(gov).__name__ != "ConwayGovState":  # already typed: returned as is
            calls.append(type(gov).__name__)
        return real(gov)

    monkeypatch.setattr(api, "typed_gov_state", spy)
    with StateStore.open(tmp_path) as store:
        sink = tx_corpus_consensus.ConsensusSink(10, store=store)
        gov = sink.nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
        assert isinstance(gov, StoredPulserGovState)
        vs = tx_corpus.load_verdicts(10)
        sink.prepare(ROWS, vs)
        judged = 0
        for r, v in zip(ROWS[:1000], vs[:1000], strict=True):
            if v["stage"] == "undecodable" or r["kind"] in PHASE2:
                continue
            assert _have(sink.judge(r)) == _want(v), r["n"]
            judged += 1
    assert judged > 500
    assert calls == ["StoredPulserGovState"], calls
