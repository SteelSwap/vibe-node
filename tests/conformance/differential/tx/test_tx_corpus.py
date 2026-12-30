"""The M7.4.21 gate corpus: vibe's ``MEMPOOL`` against 11.2.4's ``applyTx`` at PV 10 and PV 11.

The corpus (``corpus/``, frozen by :mod:`vibe.tools.conformance.tx_corpus`
from a pinned ledger-oracle image) holds over 10,000 Conway transactions:
the m7.0.10 devnet corpus and m7.0.9's mutations of it, and seeded
generated transactions of every body and witness field class, the
short-signature class among them. Each has Haskell's verdict and exact
era-local ``ApplyTxError`` bytes at a protocol-version 10 and a
protocol-version 11 state.

The offline checks below always run: the files are what the meta says, the
verdicts are well formed, the generated cases regenerate from the seed, and
the facts the corpus records about 11.2.4 hold (the short-signature class is
refused at decode, the PV 10 / PV 11 differences are where the rules put
them).

``test_vibe_matches_haskell[pv<N>-<shard>]`` is the gate itself: vibe's
library ``MEMPOOL`` (:class:`~vibe.tools.conformance.tx_corpus.CorpusLibrarySink`,
``applyTxWithFullValidation``, Shelley/API/Mempool.hs:406-413) over one shard of
250 cases must give Haskell's stage, TxId and error bytes. The cases of
:data:`~vibe.tools.conformance.tx_corpus.PHASE2_KINDS` provide a Plutus script,
collected and evaluated by m7.4.9b's UTXOS phase 2 (LTX-12); they are judged apart,
one kind at a time, in ``test_phase2_kinds_wait_on_m7_4_9b[pv<N>-<kind>]``. All 15
kinds agree on Haskell's verdict; 14 agree byte for byte and ``plutus_extra_redeemer``
is a strict xfail in tests/conformance/divergences/ledger-tx.toml until M7.8.10 ports
its context-error encoder; ``test_plutus_extra_redeemer_is_haskells_but_the_payload``
checks its verdict, TxId and every other byte meanwhile. ``test_vibe_reapply_matches_haskell``
checks ``reapplyValidatedTx`` and ``reapplyTx`` (Mempool.hs:420-474) against the
same frozen verdicts.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from collections import Counter
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from vibe.tools.conformance import mutations, tx_corpus, tx_corpus_gen, txdiff
from vibe.tools.oracle.ledger import is_pinned

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

META = json.loads(tx_corpus.META.read_text())
# The cases are read inside the tests (``tx_corpus.load_cases``, cached for the
# module and released at its end), not at collection, so a worker that never
# runs this module never holds them. The shard ids come from the meta's count,
# which test_the_corpus_is_large_enough checks equals the number of cases.
SHARDS = tx_corpus.shards(META["counts"]["cases"])
PVS = tx_corpus.PVS
SHORT = "short_signature"

PHASE2 = tx_corpus.PHASE2_KINDS


@pytest.fixture(autouse=True, scope="module")
def _release_the_frozen_corpus() -> Iterator[None]:
    """Drop the src loaders' cached cases, verdicts and pre-states when the module ends."""
    yield
    tx_corpus.load_cases.cache_clear()
    tx_corpus.load_verdicts.cache_clear()
    tx_corpus.load_pre.cache_clear()


def test_files_are_what_the_meta_says() -> None:
    """Every frozen file's hash, the pinned image, the seed and the generator version."""
    assert is_pinned(META["oracle"]["image_id"])
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    assert META["module"] == "m7.4.21"
    gen = META["generator"]
    assert gen["seed"] == tx_corpus_gen.SEED
    # The frozen version is the generator's, or the one before it while the newer
    # version's rows wait for their freeze in pending/ (test_tx_corpus_v3.py).
    assert gen["version"] == tx_corpus_gen.GENERATOR_VERSION or (
        gen["version"] == tx_corpus_gen.GENERATOR_VERSION - 1 and tx_corpus.PENDING.exists()
    )
    assert gen["mutation_per_kind"] == tx_corpus.MUTATION_PER_KIND
    assert gen["kinds"] == {
        k: {"cls": v.cls, "count": v.count}
        for k, v in tx_corpus_gen.kinds_at(gen["version"]).items()
    }
    assert META["shard"] == tx_corpus.SHARD
    for f, want in META["files"].items():
        raw = (tx_corpus.OUT / f).read_bytes()
        assert {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)} == want, f
        assert tx_corpus.gz(gzip.decompress(raw)) == raw, f  # reproducible gzip
    for pv in PVS:
        pre = tx_corpus.load_pre(pv)
        assert hashlib.sha256(pre).hexdigest() == META["states"][f"pv{pv}"]["pre_nes_sha256"]
    total = sum(r.stat().st_size for r in tx_corpus.OUT.rglob("*") if r.is_file())
    assert total < 8 * 2**20, total  # compact: a few MB


def test_the_corpus_is_large_enough() -> None:
    """At least 10,000 transactions, each with a verdict at both protocol versions."""
    rows = tx_corpus.load_cases()
    assert len(rows) >= 10_000
    assert [r["n"] for r in rows] == list(range(len(rows)))
    assert META["counts"]["cases"] == len(rows)
    for pv in PVS:
        vs = tx_corpus.load_verdicts(pv)
        assert [v["n"] for v in vs] == list(range(len(rows))), pv
    classes = {r["cls"] for r in rows if r["family"] == "generated"}
    assert classes >= {
        "inputs",
        "outputs",
        "fees",
        "validity",
        "certificates",
        "withdrawals",
        "governance",
        "treasury",
        "ref_inputs",
        "collateral",
        "metadata",
        "witnesses",
        "ledger",
        SHORT,
    }


@pytest.mark.parametrize("pv", PVS)
def test_verdicts_are_well_formed(pv: int) -> None:
    """Accepted: a TxId. Rejected: era-local error bytes that parse, classes from the text. Undecodable: none."""
    counts = Counter()
    for r, v in tx_corpus.iter_rows(pv):
        counts[v["stage"]] += 1
        # The N2C GenTx codec and the oracle's apply_tx decoder agree on every case.
        assert v["gentx_decodes"] == (v["stage"] != "undecodable"), r["n"]
        if v["stage"] == "accepted":
            assert v["txid"] and v["err"] is None, r["n"]
            body = mutations.body_bytes(bytes.fromhex(r["cbor"]))
            assert hashlib.blake2b(body, digest_size=32).hexdigest() == v["txid"], r["n"]
        elif v["stage"] == "ledger_reject":
            assert v["err"] and v["txid"] and v["classes"], r["n"]
            err = bytes.fromhex(v["err"])
            assert mutations.encode(mutations.parse(err)) == err, r["n"]
            assert tuple(v["classes"]) == txdiff.failure_classes(v["text"]), r["n"]
            assert v["mempool_stage"] in {"txMeasurePhase1", "txMeasurePhase2", "applyTx"}
        else:
            assert v["stage"] == "undecodable" and v["mempool_stage"] == "decode", r["n"]
            assert v["txid"] is None and v["err"] is None, r["n"]
    assert dict(sorted(counts.items())) == META["counts"][f"pv{pv}"]["by_stage"]


def test_the_short_signature_class_is_refused_at_decode() -> None:
    """A vkey witness signature one byte short (the class that disqualified an entry), at both PVs.

    ``WitVKey``'s ``decodeSignedDSIGN``/``decodeVerKeyDSIGN`` are fixed-size
    reads (cardano-ledger-core Keys/WitVKey.hs:106-110): 11.2.4 never lets
    such a transaction reach the ledger. ``sig_63`` and every other wrong
    length of a signature or a vkey is ``undecodable`` at PV 10 and PV 11.
    """
    for pv in PVS:
        seen = 0
        for r, v in tx_corpus.iter_rows(pv):
            if (
                r["kind"].startswith(("sig_", "vkey_", "mut_sig_", "mut_vkey_"))
                and r["kind"] != "sig_64_wrong"
            ):
                assert v["stage"] == "undecodable", (pv, r["kind"], r["n"])
                assert "PinnedSizedBytes" in v["text"] or "Size mismatch" in v["text"], (
                    pv,
                    r["n"],
                )
                seen += 1
        assert seen >= 1_000, (pv, seen)


def test_pv10_and_pv11_differ_where_the_rules_say() -> None:
    """The version gates 11.2.4 applies, seen in the frozen verdicts.

    * ``disjointRefInputs`` only below PV 11 (Babbage Rules/Utxo.hs:214-227);
    * ``PPViewHashesDontMatch`` below PV 11, ``ScriptIntegrityHashMismatch``
      from it (Alonzo Rules/Utxow.hs:284-299);
    * ``hardforkConwayDELEGIncorrectDepositsAndRefunds`` (Conway Era.hs:264-266,
      Rules/Deleg.hs:206-260);
    * ``hardforkConwayDisallowUnelectedCommitteeFromVoting`` (Era.hs:259-262):
      MEMPOOL before PV 11 (Rules/Mempool.hs:126-140), GOV from it;
    * a pool reusing a registered VRF key from PV 11 (``oldPopulateVRFKeyHashes``
      fills the map on entering it, Rules/HardFork.hs:104-115);
    * a hot key authorized and voting in one transaction: MEMPOOL's check before PV 11
      reads the state before the transaction (Rules/Mempool.hs:126-140), GOV's from it
      the certificate state after CERTS (Rules/Ledger.hs:406-433).
    """
    rows = tx_corpus.load_cases()
    v10, v11 = tx_corpus.load_verdicts(10), tx_corpus.load_verdicts(11)

    def classes(v: dict) -> set[str]:
        return {c.split(".")[-1] for c in v["classes"] or []}

    expect = {
        "ref_overlap": (
            lambda a: "BabbageNonDisjointRefInputs" in classes(a),
            lambda b: b["stage"] == "accepted",
        ),
        "plutus_bad_integrity": (
            lambda a: "PPViewHashesDontMatch" in classes(a),
            lambda b: "ScriptIntegrityHashMismatch" in classes(b),
        ),
        "reg_deposit_wrong": (
            lambda a: "IncorrectDepositDELEG" in classes(a),
            lambda b: "DepositIncorrectDELEG" in classes(b),
        ),
        "vote_cc_unelected": (
            lambda a: "ConwayMempoolFailure" in classes(a),
            lambda b: "UnelectedCommitteeVoters" in classes(b),
        ),
        "pool_reg_dup_vrf": (
            lambda a: a["stage"] == "accepted",
            lambda b: "VRFKeyHashAlreadyRegistered" in classes(b),
        ),
        "cc_auth_and_vote": (
            lambda a: "ConwayMempoolFailure" in classes(a),
            lambda b: not classes(b) & {"ConwayMempoolFailure", "UnelectedCommitteeVoters"},
        ),
    }
    for kind, (at10, at11) in expect.items():
        idx = [r["n"] for r in rows if r["kind"] == kind]
        assert idx, kind
        assert all(at10(v10[n]) for n in idx), kind
        assert all(at11(v11[n]) for n in idx), kind


@pytest.mark.parametrize("shard", SHARDS[::8])
def test_generated_cases_regenerate_from_the_seed(shard: int) -> None:
    """Same seed, same bytes (Antithesis determinism): every eighth shard is rebuilt here."""
    rows = tx_corpus.load_cases()
    ctx = tx_corpus.context()
    lo, hi = shard * tx_corpus.SHARD, (shard + 1) * tx_corpus.SHARD
    for r in rows[lo:hi]:
        if r["family"] == "generated":
            assert tx_corpus_gen.build_case(r["kind"], r["index"], ctx).hex() == r["cbor"], r["n"]


def test_mutation_cases_regenerate_from_the_seed() -> None:
    """The m7.0.9 mutations of the devnet corpus, at this corpus's seed and size."""
    rows = tx_corpus.load_cases()
    fresh = txdiff.build_cases(
        txdiff.corpus_rows(), seed=tx_corpus_gen.SEED, per_kind=tx_corpus.MUTATION_PER_KIND
    )
    frozen = [r for r in rows if r["family"] == "corpus_mutation"]
    assert [(f"mut_{c.kind}", c.base_n, c.cbor.hex()) for c in fresh] == [
        (r["kind"], r["base_n"], r["cbor"]) for r in frozen
    ]


def test_vibe_decoder_agrees_with_haskell() -> None:
    """The vibe Conway ``Tx`` decoder (m7.1.11) on every case: decodable exactly when Haskell's is, same TxId.

    ``decodeFullAnnotator`` at ``eraProtVerLow`` (cardano-ledger-binary
    Decoding.hs:171-179; txdiff's :class:`~vibe.tools.conformance.txdiff.DecodeOnlySink`).
    The decode verdict does not depend on the ledger's protocol version, so the
    PV 10 rows serve for both.
    """
    sink = txdiff.DecodeOnlySink()
    bad = []
    for r, v in tx_corpus.iter_rows(10):
        case = txdiff.TxCase(r["n"], r["kind"], 0, -1, bytes.fromhex(r["cbor"]))
        bad += txdiff.compare(case, tx_corpus.frozen_verdict(v), sink.judge(case), sink.scope)
    assert not bad, bad[:5]


@pytest.mark.parametrize(
    ("pv", "shard"),
    [(pv, s) for pv in PVS for s in SHARDS],
    ids=[f"pv{pv}-{s:02d}" for pv in PVS for s in SHARDS],
)
def test_vibe_matches_haskell(pv: int, shard: int) -> None:
    """The vibe ``MEMPOOL`` gives Haskell's verdict and error bytes on every case of the shard.

    Every case that reaches Haskell's ``applyTx`` but the :data:`PHASE2` kinds: an
    accepted case must be accepted with the same TxId, a rejected one rejected with the
    same era-local ``ApplyTxError`` bytes. A case outside :data:`PHASE2` that stops at
    the phase-2 seam raises here and fails the test, so the partition cannot hide one.
    """
    rows = tx_corpus.load_cases()
    sink = _prepared(pv)
    report = tx_corpus.run_shard(sink, pv, shard, exclude=PHASE2)
    lo, hi = shard * tx_corpus.SHARD, (shard + 1) * tx_corpus.SHARD
    vs = tx_corpus.load_verdicts(pv)[lo:hi]
    want = [
        r["n"]
        for r, v in zip(rows[lo:hi], vs, strict=True)
        if r["kind"] not in PHASE2 and sink.applies(tx_corpus.frozen_verdict(v))
    ]
    assert [c.n for c, _, _ in report.rows] == want  # some shards hold only PHASE2 kinds
    assert not report.disagreements, report.summary()


@pytest.mark.parametrize(
    ("pv", "kind"),
    [(pv, k) for pv in PVS for k in sorted(PHASE2)],
    ids=[f"pv{pv}-{k}" for pv in PVS for k in sorted(PHASE2)],
)
def test_phase2_kinds_wait_on_m7_4_9b(pv: int, kind: str) -> None:
    """The Plutus kinds: Haskell's verdicts and bytes with m7.4.9b's collect and evaluate.

    Every case of the kind is judged. A disagreement is a plain failure. A case that
    still stops at the old phase-2 seam (``NotImplementedError("m7.4.9b")``) fails the
    kind too; a held encoder's ``NotImplementedError`` (another message) is re-raised,
    which makes the kind its registered strict xfail, and the XPASS tells the encoder's
    owner to delete the entry.
    """
    sink = _prepared(pv)
    stopped = 0
    report = None
    for shard in SHARDS:
        try:
            got = tx_corpus.run_shard(sink, pv, shard, kinds=frozenset({kind}))
        except NotImplementedError as e:
            if str(e) != "m7.4.9b":
                raise
            stopped += 1
            continue
        assert not got.disagreements, got.summary()
        report = got if report is None else report
    if stopped:
        raise NotImplementedError(f"m7.4.9b: {kind} stops at the phase-2 seam in {stopped} shards")
    assert report is not None


@pytest.mark.parametrize("pv", PVS, ids=[f"pv{pv}" for pv in PVS])
def test_plutus_extra_redeemer_is_haskells_but_the_payload(
    pv: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``plutus_extra_redeemer`` while its strict xfail waits: Haskell's stage, TxId and
    every ``ApplyTxError`` byte but the held ``BadTranslation`` payload.

    The held encoder (``encode_conway_context_error``, M7.8.10) is replaced by a sentinel
    that records each context error vibe builds. Then every byte of vibe's error around
    the sentinels must be Haskell's, each gap in Haskell's bytes must be one CBOR item,
    and that item must be the ``EncCBOR`` of the error vibe built:
    ``BabbageContextError`` is ``[8, e]`` (Conway/TxInfo.hs:252-253), its
    ``RedeemerPointerPointsToNothing ptr`` is ``[2, ptr]`` (Babbage/TxInfo.hs:304-305) and
    the ``ConwaySpending (AsIx i)`` pointer is ``[0, i]``. When M7.8.10 ports the
    encoder, the strict xfail's XPASS takes over and this test goes with the entry.
    """
    import io

    import cbor2

    from vibe.cardano.ledger.eras.babbage.tx_info import RedeemerPointerPointsToNothing
    from vibe.cardano.ledger.eras.conway import tx_info

    sentinel = cbor2.dumps("m7.8.10: held ConwayContextError payload")
    seen: list[object] = []

    def held(err: object) -> bytes:
        seen.append(err)
        return sentinel

    monkeypatch.setattr(tx_info, "encode_conway_context_error", held)
    sink = _prepared(pv)
    judged = 0
    for r, v in tx_corpus.iter_rows(pv):
        if r["kind"] != "plutus_extra_redeemer":
            continue
        h = tx_corpus.frozen_verdict(v)
        seen.clear()
        got = sink.judge(r)
        assert (got.stage, got.txid) == (h.stage, h.txid), r["n"]
        assert got.err_cbor is not None and h.err_cbor is not None, r["n"]
        pieces = got.err_cbor.split(sentinel)
        assert len(pieces) == len(seen) + 1 and seen, r["n"]
        at = 0
        for i, err in enumerate(seen):
            assert h.err_cbor.startswith(pieces[i], at), r["n"]
            at += len(pieces[i])
            stream = io.BytesIO(h.err_cbor[at:])
            payload = cbor2.CBORDecoder(stream).decode()
            at += stream.tell()
            assert isinstance(err, tx_info.BabbageContextError), r["n"]
            assert isinstance(err.error, RedeemerPointerPointsToNothing), r["n"]
            ptr = err.error.ptr
            assert ptr.item is None and ptr.index is not None, r["n"]
            assert payload == [8, [2, [int(ptr.tag), ptr.index]]], r["n"]
        assert h.err_cbor[at:] == pieces[-1], r["n"]
        judged += 1
    assert judged == 20, judged


@pytest.mark.parametrize(
    ("pv", "shard"),
    [(pv, s) for pv in PVS for s in SHARDS],
    ids=[f"pv{pv}-{s:02d}" for pv in PVS for s in SHARDS],
)
def test_vibe_reapply_matches_haskell(pv: int, shard: int) -> None:
    """``reapplyValidatedTx`` and ``reapplyTx`` against the frozen ``applyTx`` verdicts.

    For each generated case Haskell accepts at ``pv`` (outside :data:`PHASE2`), the
    ``ValidatedTx`` vibe returns is reapplied:

    * at the same state (same major version): ``internalReapplyValidatedTx`` under
      ``ValidateSuchThat (notElem lblStatic)`` (Mempool.hs:298-322, 420-427) must give
      the state ``applyTx`` gave, and so must the deprecated ``reapplyTx``
      (Mempool.hs:465-474);
    * at the other version's state: the major version changed, so ``reapplyValidatedTx``
      validates in full again with a fresh ``StAnnTx`` (Mempool.hs:428-436), and its
      verdict must be Haskell's frozen ``applyTx`` verdict at that version, error bytes
      included.
    """
    rows = tx_corpus.load_cases()
    from vibe.cardano.ledger.api import mempool

    here, there = _prepared(pv), _prepared(next(p for p in PVS if p != pv))
    v_here, v_there = tx_corpus.load_verdicts(pv), tx_corpus.load_verdicts(there.pv)
    lo, hi = shard * tx_corpus.SHARD, (shard + 1) * tx_corpus.SHARD
    for r in rows[lo:hi]:
        if r["family"] != "generated" or r["kind"] in PHASE2:
            continue
        if v_here[r["n"]]["stage"] != "accepted":
            continue
        tx = txdiff._decode_conway_tx(bytes.fromhex(r["cbor"]))
        g, env, st = here.globals, here.env, here.state_for(r)
        applied = mempool.apply_tx_with_full_validation(g, env, st, tx)
        assert not isinstance(applied, mempool.ApplyTxError), r["n"]
        state, vtx = applied
        assert vtx.protocol_version.major == pv, r["n"]
        assert mempool.reapply_validated_tx(g, env, st, vtx) == state, r["n"]
        assert mempool.reapply_tx(g, env, st, mempool.Validated(tx)) == state, r["n"]
        cross = mempool.reapply_validated_tx(there.globals, there.env, there.state_for(r), vtx)
        h = v_there[r["n"]]
        if h["stage"] == "accepted":
            assert not isinstance(cross, mempool.ApplyTxError), (r["n"], cross)
        elif h["mempool_stage"] == "applyTx":
            assert isinstance(cross, mempool.ApplyTxError), r["n"]
            assert cross.to_cbor().hex() == h["err"], r["n"]


@pytest.mark.parametrize("pv", PVS)
def test_the_post_states_are_the_rule_s(pv: int) -> None:
    """``post_nes_sha256`` is frozen exactly for :func:`~vibe.tools.conformance.tx_corpus.post_state_rows`.

    Per kind the first three cases Haskell accepts, and the end of the threaded devnet
    corpus: none is silently missing, and the state checks below cannot shrink.
    """
    rows = tx_corpus.load_cases()
    vs = tx_corpus.load_verdicts(pv)
    want = tx_corpus.post_state_rows(rows, lambda n: vs[n]["stage"] == "accepted")
    assert [v["n"] for v in vs if v.get("post_nes_sha256")] == sorted(want)
    assert len(want) >= 200, len(want)


@pytest.mark.parametrize(
    ("pv", "shard"),
    [(pv, s) for pv in PVS for s in SHARDS],
    ids=[f"pv{pv}-{s:02d}" for pv in PVS for s in SHARDS],
)
def test_vibe_post_state_matches_haskell(pv: int, shard: int) -> None:
    """The ``LedgerState`` vibe's ``applyTx`` leaves is Haskell's, byte for byte.

    For every frozen ``post_nes_sha256`` (outside :data:`PHASE2`) the ``NewEpochState``
    with vibe's post-``applyTx`` mempool state (``mkMempoolState``'s ``esLState``) must
    hash as Haskell's does: the UTxO, deposits, fees and donation, the certificate state
    (accounts drained, DRep expiries updated, CERTS's changes) and the proposals GOV
    added (Conway Rules/Ledger.hs:376-451).
    """
    rows = tx_corpus.load_cases()
    sink = _prepared(pv)
    vs = tx_corpus.load_verdicts(pv)
    lo, hi = shard * tx_corpus.SHARD, (shard + 1) * tx_corpus.SHARD
    bad = []
    for r in rows[lo:hi]:
        want = vs[r["n"]].get("post_nes_sha256")
        if want is None or r["kind"] in PHASE2:
            continue
        if sink.post_state_sha256(r) != want:
            bad.append((r["n"], r["kind"]))
    assert not bad, bad[:10]


def test_vibe_reapply_rethreads_the_devnet_corpus() -> None:
    """The 500 devnet transactions threaded by ``applyTx``, then again by ``reapplyValidatedTx``.

    The mempool revalidates its transactions after a new block (``revalidateTxsFor``,
    ouroboros-consensus Mempool/Update.hs), reapplying each ``ValidatedTx`` on the new
    state. Over the same start state, every transaction Haskell accepts reapplies and the
    two threads end in the same state, at both versions.
    """
    rows = tx_corpus.load_cases()
    from vibe.cardano.ledger.api import mempool

    for pv in PVS:
        sink = _prepared(pv)
        vs = tx_corpus.load_verdicts(pv)
        g, env = sink.globals, sink.env
        applied = reapplied = sink.start
        n = 0
        for r in rows:
            if r["family"] != "corpus" or vs[r["n"]]["stage"] != "accepted":
                continue
            tx = txdiff._decode_conway_tx(bytes.fromhex(r["cbor"]))
            out = mempool.apply_tx_with_full_validation(g, env, applied, tx)
            assert not isinstance(out, mempool.ApplyTxError), (pv, r["n"])
            applied, vtx = out
            again = mempool.reapply_validated_tx(g, env, reapplied, vtx)
            assert not isinstance(again, mempool.ApplyTxError), (pv, r["n"])
            reapplied = again
            n += 1
        assert n >= 200, (pv, n)
        assert reapplied == applied, pv
        # A second reapplication of the last one finds its inputs spent.
        dup = mempool.reapply_validated_tx(g, env, reapplied, vtx)
        assert isinstance(dup, mempool.ApplyTxError), pv


_SINKS: dict[int, tx_corpus.CorpusLibrarySink] = {}


def _prepared(pv: int) -> tx_corpus.CorpusLibrarySink:
    if pv not in _SINKS:
        s = tx_corpus.CorpusLibrarySink(pv)
        s.prepare(tx_corpus.load_cases(), tx_corpus.load_verdicts(pv))
        _SINKS[pv] = s
    return _SINKS[pv]


# ---------------------------------------------------------------------------
# The forecast horizon of the gate sink's Globals (M7.4.21, found in wave V)
# ---------------------------------------------------------------------------


def _past_horizon() -> dict:
    """M7.4.6's frozen e7 case on the gate corpus's own pre-states: a PlutusV3 spend whose
    upper bound (slot 10,000,000) is past the horizon (slot 2000), with Haskell's answer at
    PV 10 and 11 (tests/conformance/vectors/ledger/utxo-order).
    """
    from vibe.tools.conformance import utxo_order_cases

    return {r["name"]: r for r in utxo_order_cases.load()}["plutus-upper-bound-past-horizon"]


def test_the_gate_globals_have_haskells_devnet_summary() -> None:
    """The gate sink's epoch info is the HFC summary's (``completeLedgerConfig'``): the summary
    :func:`~vibe.tools.conformance.txdiff.devnet_summary` builds for the tip 1349 is the one
    the Haskell node gives for that state (``devnet-1349`` of the hfc-summary vectors), its
    horizon at slot 2000.
    """
    from vibe.cardano.consensus.hardfork.history.qry import decode_interpreter

    path = txdiff.REPO / "tests/conformance/vectors/consensus/hfc-summary/summary.oracle.jsonl"
    rows = {json.loads(x)["name"]: json.loads(x) for x in path.read_text().splitlines() if x}
    haskell = decode_interpreter(bytes.fromhex(rows["devnet-1349"]["interpreter_cbor"]), 8)
    assert txdiff.devnet_summary(txdiff.DEVNET_LEDGER_TIP) == haskell.summary
    assert haskell.summary.eras[-1].era_end.bound_slot == 2000


def _judge_typed(sink: tx_corpus.CorpusLibrarySink, cbor: str) -> object:
    from vibe.cardano.ledger.api import mempool

    tx = txdiff._decode_conway_tx(bytes.fromhex(cbor))
    return mempool.apply_tx_with_full_validation(sink.globals, sink.env, sink.start, tx)


@pytest.mark.parametrize("pv", PVS)
def test_the_gate_sink_refuses_a_plutus_bound_past_the_horizon(pv: int) -> None:
    """Haskell 11.2.4 rejects the transaction: ``validateOutsideForecast`` lets the bound
    through (Alonzo Rules/Utxo.hs:375-398) and UTXOS fails with ``CollectErrors
    [BadTranslation (TimeTranslationPastHorizon _)]`` (Alonzo Plutus/TxInfo.hs:230,
    273-274). The gate sink gives that failure, alone. Its bytes carry Haskell's ``show``
    of the exception, so the sink's encoder stops at M7.8.10's seam instead of answering.
    """
    from vibe.cardano.ledger.api import mempool
    from vibe.cardano.ledger.eras.conway.rules.utxo import UtxosFailure
    from vibe.cardano.ledger.eras.conway.rules.utxos import CollectErrors
    from vibe.cardano.ledger.eras.conway.rules.utxow import UtxoFailure

    row = _past_horizon()
    h = row[f"pv{pv}"]
    assert h["stage"] == "ledger_reject" and h["mempool_stage"] == "applyTx"
    assert h["classes"] == ["ConwayUtxowFailure.UtxoFailure.UtxosFailure.CollectErrors"]
    assert "TimeTranslationPastHorizon" in h["text"]
    sink = tx_corpus.CorpusLibrarySink(pv)
    sink.prepare((), ())
    got = _judge_typed(sink, row["cbor"])
    assert isinstance(got, mempool.ApplyTxError)
    (f,) = got.failures
    assert isinstance(f.failure, UtxoFailure) and isinstance(f.failure.failure, UtxosFailure)
    collect = f.failure.failure.failure
    assert isinstance(collect, CollectErrors)
    assert "TimeTranslationPastHorizon" in repr(collect)
    with pytest.raises(NotImplementedError, match="M7.8.10"):
        sink.judge({"cbor": row["cbor"], "base_n": None})


@pytest.mark.parametrize("pv", PVS)
def test_a_fixed_epoch_info_in_the_gate_sink_would_disagree(pv: int) -> None:
    """The mutant: the fixed epoch info the gate sink had before (``fixedEpochInfo``,
    cardano-slotting EpochInfo/Impl.hs:21-31, no horizon) translates the bound and accepts
    the transaction Haskell rejects. If the harness regresses, this test and
    :func:`test_the_gate_sink_refuses_a_plutus_bound_past_the_horizon` fail.
    """
    import dataclasses
    from fractions import Fraction

    from vibe.cardano.consensus.blockchain_time import SlotLength
    from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info

    row = _past_horizon()
    sink = tx_corpus.CorpusLibrarySink(pv)
    sink.prepare((), ())
    sink.globals = dataclasses.replace(
        sink.globals, epoch_info=fixed_epoch_info(500, SlotLength(Fraction(1, 10)))
    )
    got = sink.judge({"cbor": row["cbor"], "base_n": None})
    assert got.stage is txdiff.Stage.ACCEPTED
    assert got.stage.value != row[f"pv{pv}"]["stage"]


# ---------------------------------------------------------------------------
# Generator version 3 (M7.4.21d): the audit's G2, G7 and C-04 rows
# ---------------------------------------------------------------------------

#: The rule each version-3 kind was built to reach, as the conformance audit names it
#: (G2, G7, C-04), and the ``ConwayUtxowFailure`` constructor that rule raises
#: (Shelley Rules/Utxow.hs:395, 434 and 453; Alonzo Rules/Utxow.hs:241-242 and 272-273;
#: Babbage Rules/Utxow.hs:218 and 282). ``None``: a kind whose cases the rule lets through.
V3_RULES: dict[str, tuple[str | None, str | None]] = {
    # (at PV 10, at PV 11)
    "reg_deposit_unsigned": ("MissingVKeyWitnessesUTXOW",) * 2,
    "vote_drep_unsigned": ("MissingVKeyWitnessesUTXOW",) * 2,
    "vote_cc_unsigned": ("MissingVKeyWitnessesUTXOW",) * 2,
    "vote_spo_unsigned": ("MissingVKeyWitnessesUTXOW",) * 2,
    "vote_many_one_unsigned": ("MissingVKeyWitnessesUTXOW",) * 2,
    "pool_reg_owner_unsigned": ("MissingVKeyWitnessesUTXOW",) * 2,
    "plutus_datum_supplied": (None, None),
    "plutus_datum_missing": ("MissingRequiredDatums",) * 2,
    "plutus_no_datum_v1v2": ("UnspendableUTxONoDatumHash",) * 2,
    "plutus_no_datum_v3": (None, None),
    "out_ref_script_plutus": (None, None),
    "out_ref_script_malformed": ("MalformedReferenceScripts",) * 2,
    "out_ref_script_pv11": ("MalformedReferenceScripts", None),
    "coll_return_ref_script_malformed": ("MalformedReferenceScripts",) * 2,
    "md_plutus_ok": (None, None),
    "md_plutus_malformed": ("InvalidMetadata",) * 2,
    "md_plutus_pv11": ("InvalidMetadata", None),
    "wd_script_native": (None, None),
    "wd_script_native_missing": ("MissingScriptWitnessesUTXOW",) * 2,
    "wd_script_plutus": (None, None),
    "wd_script_plutus_wire_index": ("MissingRedeemers",) * 2,
    "prop_guard_script_missing": ("MissingScriptWitnessesUTXOW",) * 2,
}
#: The edge kinds (a script at the size, version or builtin limits): some cases on each side.
V3_EDGE = {"out_ref_script_edge": "MalformedReferenceScripts", "md_plutus_edge": "InvalidMetadata"}


def test_the_version_3_kinds_reach_their_rules_in_haskells_answers() -> None:
    """Coverage, read from the frozen answers: every case of a version-3 kind reaches the
    rule it was built for in Haskell's verdict (the constructor is among Haskell's failure
    classes), or Haskell accepts it where the kind is the rule's accepted side; an edge kind
    has both. So the audit's G2, G7 and C-04 rows have Haskell answers in CI, and the
    verdict-and-bytes gates above (library, instance, node mempool, N2C server) judge vibe
    on them. Nothing here is vibe's.
    """
    rows = tx_corpus.load_cases()
    v3 = {k for k, v in tx_corpus_gen.KINDS.items() if v.since == 3}
    assert set(V3_RULES) | set(V3_EDGE) == v3
    for i, pv in enumerate(PVS):
        vs = tx_corpus.load_verdicts(pv)
        setup = [vs[r["n"]] for r in rows if r["family"] == tx_corpus.SETUP_FAMILY]
        assert [v["stage"] for v in setup] == ["accepted"], pv
        for kind in v3:
            got = [vs[r["n"]] for r in rows if r["kind"] == kind]
            assert len(got) == tx_corpus_gen.KINDS[kind].count, (pv, kind)
            leaves = [{c.split(".")[-1] for c in v["classes"] or []} for v in got]
            if kind in V3_EDGE:
                assert any(V3_EDGE[kind] in x for x in leaves), (pv, kind)
                assert any(v["stage"] == "accepted" for v in got), (pv, kind)
                continue
            rule = V3_RULES[kind][i]
            if rule is None:
                assert all(v["stage"] == "accepted" for v in got), (pv, kind)
            else:
                assert all(v["mempool_stage"] == "applyTx" for v in got), (pv, kind)
                assert all(rule in x for x in leaves), (pv, kind)


def _no_regs(real: Callable[..., Any]) -> Callable[..., Any]:
    from vibe.cardano.ledger.eras.conway.tx_cert import ConwayRegCert

    return lambda cert: None if isinstance(cert, ConwayRegCert) else real(cert)


def _without_voters(cls_name: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def mutate(real: Callable[..., Any]) -> Callable[..., Any]:
        import dataclasses

        from vibe.cardano.ledger.eras.conway.governance import procedures as gp

        cls = getattr(gp, cls_name)

        def f(vp: Any) -> Any:
            kept = {v: p for v, p in vp.procedures.items() if not isinstance(v, cls)}
            return real(dataclasses.replace(vp, procedures=kept))

        return f

    return mutate


def _no_owners(real: Callable[..., Any]) -> Callable[..., Any]:
    import dataclasses

    from vibe.cardano.ledger.eras.conway.tx_cert import RegPool

    def f(utxo: Any, body: Any) -> Any:
        certs = tuple(
            dataclasses.replace(c, params=dataclasses.replace(c.params, spp_owners=frozenset()))
            if isinstance(c, RegPool)
            else c
            for c in body.certs
        )
        return real(utxo, dataclasses.replace(body, certs=certs))

    return f


#: G2's mutants of vibe's ``getConwayWitsVKeyNeeded`` (Conway UTxO.hs:172-194), each
#: dropping one needed-witness source, and the version-3 kind that must kill it.
G2_MUTANTS: dict[str, tuple[str, Callable[[Callable[..., Any]], Callable[..., Any]], str]] = {
    # a tag-7 registration (with a deposit) needs its key (getVKeyWitnessConwayTxCert,
    # Conway TxCert.hs:836-837); the mutant treats it as tag 0, which needs none
    "tag7": ("get_vkey_witness_conway_tx_cert", _no_regs, "reg_deposit_unsigned"),
    # voterWitnesses (UTxO.hs:182-194), one voter kind dropped
    "committee": ("voter_witnesses", _without_voters("CommitteeVoter"), "vote_cc_unsigned"),
    "drep": ("voter_witnesses", _without_voters("DRepVoter"), "vote_drep_unsigned"),
    "spo": ("voter_witnesses", _without_voters("StakePoolVoter"), "vote_spo_unsigned"),
    # the owners of a pool registration (Shelley UTxO.hs:237-244)
    "owners": ("get_shelley_wits_vkey_needed_no_gov", _no_owners, "pool_reg_owner_unsigned"),
}


@pytest.mark.parametrize("mutant", sorted(G2_MUTANTS))
def test_the_g2_kinds_kill_a_needed_witness_mutant(
    mutant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gate has teeth on the missing-signature class: with one needed-witness source
    dropped from vibe's ``getConwayWitsVKeyNeeded``, vibe's ``MEMPOOL`` differs from
    Haskell's frozen verdict on every case of the kind built for that source (it accepts a
    transaction Haskell refuses, or its ``ApplyTxError`` bytes lose the missing key).
    Without the mutant the same cases agree (``test_vibe_matches_haskell``).
    """
    from vibe.cardano.ledger.eras.conway import utxo as cu

    name, mutate, kind = G2_MUTANTS[mutant]
    sink = _prepared(10)
    monkeypatch.setattr(cu, name, mutate(getattr(cu, name)))
    report = tx_corpus.run_shard(sink, 10, None, kinds=frozenset({kind}))
    assert len(report.rows) == tx_corpus_gen.KINDS[kind].count
    assert {d.n for d in report.disagreements} == {c.n for c, _, _ in report.rows}, mutant
