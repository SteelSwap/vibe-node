"""The tx differential (module m7.0.9): vibe's verdicts against Haskell 11.2.4's.

Two corpora, one harness (:mod:`vibe.tools.conformance.txdiff`):

* ``vectors/mutations.jsonl.gz``: 444 seeded mutations (37 kinds, 12 each;
  :mod:`vibe.tools.conformance.mutations`) of the transactions Haskell
  accepted in the m7.0.10 corpus, with the verdicts of the ledger oracle
  replaying the node's mempool path (load the devnet-conway snapshot, tick to
  ``S + 1``, thread the corpus, judge each mutation against the state before
  its base). Frozen from a pinned image (``mutations.meta.json``); the GenTx
  codec's verdict (``decodeNodeToClient``, what a live node runs first) is
  recorded beside each one and must agree;
* ``tests/conformance/vectors/ledger/apply_tx.jsonl``: the 500 corpus
  transactions themselves (kinds ``corpus_*``), whose verdicts a live
  11.2.4 node and the oracle agreed on.

``test_vibe_matches_haskell[<sink>-<kind>]`` runs one vibe sink over one
kind. A pair that fails is a strict-xfail entry in the owning system's
divergence file, naming the module whose PR flips it (decode:
serialization.toml; library: ledger-tx.toml; mempool: mempool-forge.toml;
n2c: n2c.toml). A rule or decoder module plugs in by deleting the entries
its PR turns into XPASS; nothing here changes. Since m7.8.9d the mempool and
N2C sinks run ``MempoolImpl`` over ``CardanoMempoolInstances`` and every one
of their pairs passes; a transaction the ledger cannot judge yet (a Plutus
script, m7.4.9b) fails its pair with ``NotImplementedError`` naming
``MempoolFailClosed``, never a verdict.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from collections import Counter
from functools import cache
from pathlib import Path

import pytest

from vibe.tools.conformance import mutations, txdiff
from vibe.tools.oracle.ledger import is_pinned

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

HERE = Path(__file__).parent
META = json.loads(txdiff.FROZEN_META.read_text())
FROZEN = txdiff.FrozenVerdicts()
CORPUS = txdiff.CorpusVerdicts()
CORPUS_ROWS = txdiff.corpus_rows()
N2C_SUBMIT = [
    json.loads(x) for x in (txdiff.VECTORS / "n2c_submit.jsonl").read_text().splitlines() if x
]
SHORT_SIGNATURE_CLASS = ("sig_63", "sig_65", "vkey_31", "vkey_33")


def _groups() -> dict[str, tuple[txdiff.VerdictSource, list[txdiff.TxCase]]]:
    out: dict[str, tuple[txdiff.VerdictSource, list[txdiff.TxCase]]] = {}
    for source, cases in ((FROZEN, FROZEN.cases), (CORPUS, CORPUS.cases)):
        for c in cases:
            out.setdefault(c.kind, (source, []))[1].append(c)
    return out


GROUPS = _groups()


def _applies(sink: str, kind: str) -> bool:
    s = txdiff.SINKS[sink]()
    source, cases = GROUPS[kind]
    return any(s.applies(source.verdict(c)) for c in cases)


PARAMS = [(s, k) for s in txdiff.SINKS for k in GROUPS if _applies(s, k)]


def test_frozen_verdicts_are_what_haskell_said() -> None:
    """The frozen file is a pinned image's answer, and its invariants hold."""
    assert is_pinned(META["oracle"]["image_id"])
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    assert META["generator"]["seed"] == txdiff.SEED
    assert META["generator"]["per_kind"] == txdiff.PER_KIND
    assert META["generator"]["kinds"] == list(mutations.MUTATIONS)
    rows = FROZEN.rows
    assert [r["n"] for r in rows] == list(range(len(rows)))
    assert META["counts"]["cases"] == len(rows) == txdiff.PER_KIND * len(mutations.MUTATIONS)
    stages = Counter(r["haskell"]["stage"] for r in rows)
    assert META["counts"]["by_stage"] == dict(sorted(stages.items()))
    raw = txdiff.FROZEN_ROWS.read_bytes()
    assert txdiff._gzip(gzip.decompress(raw)) == raw  # reproducible gzip
    assert META["gzip"] == {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
    for r in rows:
        v = txdiff.Verdict.from_json(r["haskell"])
        # The N2C GenTx codec and the oracle's apply_tx decode agree on every case.
        assert r["gentx_decodes"] == (v.stage is not txdiff.Stage.UNDECODABLE), r["n"]
        if v.stage is txdiff.Stage.ACCEPTED:
            assert v.txid is not None and v.err_cbor is None
        elif v.stage is txdiff.Stage.LEDGER_REJECT:
            assert v.err_cbor and v.err_class and v.txid is not None, r["n"]
            assert v.err_cbor[:3] == b"\x81\x82\x06", r["n"]  # [[Conway, err]]
            assert v.err_class == txdiff.failure_classes(v.err_text or "")
        else:
            assert v.stage is txdiff.Stage.UNDECODABLE and v.txid is None
            assert v.mempool_stage == "decode"


def test_cases_regenerate_from_the_seed() -> None:
    """Same seed, same bytes: the corpus is a function of the seed (Antithesis determinism)."""
    fresh = txdiff.build_cases(CORPUS_ROWS)
    assert [(c.n, c.kind, c.base_n, c.cbor) for c in fresh] == [
        (c.n, c.kind, c.base_n, c.cbor) for c in FROZEN.cases
    ]


def test_bodies_survive_witness_mutations() -> None:
    """A mutation that leaves the body alone keeps Haskell's TxId: the base's.

    ``txIdTx`` hashes the body's original bytes (Core.hs:671-675), so an
    accepted witness-side mutation (indefinite witness set, non-minimal keys,
    the 3-element form) is the base transaction under another encoding.
    """
    by_n = {r["n"]: r for r in CORPUS_ROWS}
    for c in FROZEN.cases:
        v = FROZEN.verdict(c)
        if not mutations.MUTATIONS[c.kind].body_changed and v.txid is not None:
            assert v.txid.hex() == by_n[c.base_n]["txid"], (c.kind, c.n)


def test_the_short_signature_class_never_reaches_the_ledger() -> None:
    """Haskell refuses a 63/65-byte signature and a 31/33-byte vkey at decode.

    ``WitVKey``'s fixed-size reads (WitVKey.hs:106-110). Over N2C a live
    11.2.4 node closes the connection on such a GenTx, with no
    ``MsgRejectTx`` (``n2c_submit.jsonl``, module m7.0.10b): the verdict is
    ``undecodable``, never a ledger rejection.
    """
    for kind in SHORT_SIGNATURE_CLASS:
        _, cases = GROUPS[kind]
        assert cases
        for c in cases:
            v = FROZEN.verdict(c)
            assert v.stage is txdiff.Stage.UNDECODABLE, (kind, c.n)
            assert "PinnedSizedBytes" in (v.err_text or ""), (kind, c.n)
    shorts = [r for r in N2C_SUBMIT if "short" in r["label"]]
    assert shorts and all(r["node"]["outcome"] == "connection_closed" for r in shorts)


def test_comparator_scopes() -> None:
    """The comparison rules of the harness, on hand-made verdicts."""
    case = txdiff.TxCase(0, "x", 0, 0, b"")
    S = txdiff.Stage
    acc = txdiff.Verdict(S.ACCEPTED, txid=b"\x01" * 32)
    rej = txdiff.Verdict(S.LEDGER_REJECT, txid=b"\x02" * 32, err_cbor=b"\x81", err_class=("A",))
    und = txdiff.Verdict(S.UNDECODABLE, err_class=("DecoderErrorLeftover",))
    assert txdiff.compare(case, acc, acc) == []
    assert (
        txdiff.compare(case, acc, txdiff.Verdict(S.ACCEPTED, txid=b"\x00" * 32))[0].field == "txid"
    )
    assert txdiff.compare(case, acc, txdiff.Verdict(S.ACCEPTED), "n2c") == []
    assert txdiff.compare(case, rej, acc)[0].field == "stage"
    assert (
        txdiff.compare(case, rej, txdiff.Verdict(S.LEDGER_REJECT, err_cbor=b"\x82"))[0].field
        == "err_cbor"
    )
    assert txdiff.compare(case, rej, txdiff.Verdict(S.LEDGER_REJECT, err_class=("A",))) == []
    assert (
        txdiff.compare(case, rej, txdiff.Verdict(S.LEDGER_REJECT, err_class=("B",)))[0].field
        == "err_class"
    )
    # Undecodable: the stage alone (nothing but a closed connection is sent).
    assert txdiff.compare(case, und, txdiff.Verdict(S.UNDECODABLE, err_class=("Other",))) == []
    assert txdiff.compare(case, und, rej)[0].field == "stage"
    # Decode scope: decodability and the TxId.
    assert txdiff.compare(case, rej, acc, "decode")[0].field == "txid"
    assert txdiff.compare(case, rej, txdiff.Verdict(S.ACCEPTED, txid=rej.txid), "decode") == []
    assert txdiff.compare(case, und, acc, "decode")[0].field == "decodes"
    assert txdiff.compare(case, acc, txdiff.Verdict(S.TIMEOUT))[0].field == "stage"


def test_failure_classes_parse_haskell_show_text() -> None:
    """Every corpus rejection's class path is read from its ``show`` text."""
    text = (
        "ConwayApplyTxError (ConwayUtxowFailure (UtxoFailure (WrongNetworkInTxBody "
        "Mismatch (RelEQ) {supplied: Mainnet, expected: Testnet})) :| "
        '[ConwayUtxowFailure (InvalidWitnessesUTXOW (VKey (VerKeyEd25519DSIGN "ab") :| []))])'
    )
    assert txdiff.failure_classes(text) == (
        "ConwayUtxowFailure.UtxoFailure.WrongNetworkInTxBody",
        "ConwayUtxowFailure.InvalidWitnessesUTXOW",
    )
    assert txdiff.failure_classes(
        'ConwayApplyTxError (ConwayMempoolFailure "All inputs are spent." :| [])'
    ) == ("ConwayMempoolFailure",)
    for c in CORPUS.cases:
        v = CORPUS.verdict(c)
        if v.stage is txdiff.Stage.LEDGER_REJECT:
            assert v.err_class and all(v.err_class), c.n


def test_the_n2c_frame_is_haskells() -> None:
    """``MsgSubmitTx`` ``[0, [6, #6.24(tx)]]``: the frames the live 11.2.4 run sent."""
    for r in N2C_SUBMIT:
        assert txdiff.msg_submit_tx(bytes.fromhex(r["cbor"])).hex() == r["sent_hex"], r["label"]


def test_the_mempool_sink_threads_the_corpus_through_the_cardano_mempool() -> None:
    """``MempoolImpl`` over ``CardanoMempoolInstances`` (m7.8.9d) on the frozen start state.

    Every Haskell-accepted corpus transaction is admitted in order (the sink's
    ``prepare`` fails otherwise), the mempool then holds exactly those 218, and a
    transaction already in it is refused when submitted again (its inputs are spent in
    the mempool's ledger state: ``ConwayMempoolFailure "All inputs are spent."``).
    """
    sink = txdiff.MempoolImplSink()
    sink.prepare(CORPUS_ROWS)
    accepted = [r for r in CORPUS_ROWS if r["accepted"]]
    assert len(accepted) == 218
    sink.harness.restore(sink.end)
    size = sink.harness.snapshot().snapshot_mempool_size
    assert size.ms_num_txs == len(accepted)
    again = sink.submit(bytes.fromhex(accepted[0]["cbor"]))
    assert not again.accepted


def test_the_n2c_sink_reads_the_three_answers() -> None:
    """``[1]`` accept, ``[2, err]`` reject, a closed connection: the transport contract, with a fake transport."""
    case = CORPUS.cases[0]
    S = txdiff.Stage
    assert txdiff.N2CSink(lambda f: b"\x81\x01").judge(case).stage is S.ACCEPTED
    assert txdiff.N2CSink(lambda f: None).judge(case).stage is S.UNDECODABLE
    v = txdiff.N2CSink(lambda f: b"\x82\x02\x81\x82\x06\x80").judge(case)
    assert v.stage is S.LEDGER_REJECT and v.err_cbor == b"\x81\x82\x06\x80"


def test_the_n2c_sink_runs_the_node_s_server_in_process() -> None:
    """The default transport is vibe's wired LocalTxSubmission run; ``None`` means ``DecoderFailure`` only.

    ``82 05 ff`` fails the codec's head check in ``StIdle`` (``(2, 5)`` is no
    message, LocalTxSubmission/Codec.hs:150-169): the connection closes, the
    sink reads Haskell's undecodable answer. Anything else that ends the run
    without a reply (the m7.1.13 ``GenTx`` stub, the fail-closed mempool's
    ``MempoolFailClosedNoReply``) is re-raised, so an ``n2c-*`` case cannot
    pass because every connection closes.
    """
    sink = txdiff.N2CSink()
    assert sink.transport is not None
    assert sink.transport(b"\x82\x05\xff") is None
    # The first corpus transaction Haskell accepted: MsgAcceptTx from the Cardano mempool.
    first = next(r for r in CORPUS_ROWS if r["accepted"])
    assert sink.transport(txdiff.msg_submit_tx(bytes.fromhex(first["cbor"]))) == b"\x81\x01"
    # MsgDone [3] ends the run cleanly with no reply: not an answer to a submission.
    with pytest.raises(RuntimeError, match="without a reply"):
        sink.transport(b"\x81\x03")


@cache
def _prepared(sink: str) -> txdiff.TxVerdictSink:
    s = txdiff.SINKS[sink]()
    s.prepare(CORPUS_ROWS)
    return s


@pytest.mark.parametrize(("sink", "kind"), PARAMS, ids=[f"{s}-{k}" for s, k in PARAMS])
def test_vibe_matches_haskell(sink: str, kind: str) -> None:
    """The vibe ``sink`` gives Haskell's verdict on every case of ``kind``."""
    source, cases = GROUPS[kind]
    report = txdiff.run(cases, source, _prepared(sink))
    assert report.rows
    # A transaction the ledger cannot judge yet (a Plutus script, m7.4.9b) is refused
    # per transaction with ``MempoolFailClosed``: never a verdict, and its own failure.
    closed = {case.n for case, _, v in report.rows if v.err_class == ("MempoolFailClosed",)}
    wrong = [d for d in report.disagreements if d.n not in closed]
    assert not wrong, report.summary()
    if closed:
        raise NotImplementedError(f"MempoolFailClosed: {len(closed)} {kind} cases (m7.4.9b)")
    assert not report.disagreements, report.summary()
