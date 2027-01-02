"""``evalTimelock`` and scripts needed against 11.2.4's ``applyTx`` (m7.4.7).

VNODE-469's acceptance: the ``evalTimelock`` truth tables (cardano-ledger 8af7a3a9,
eras/allegra/impl/src/Cardano/Ledger/Allegra/Scripts.hs:489-521) checked against the
11.2.4 oracle evaluating the same scripts. The 600 native-script cases of
:mod:`vibe.tools.conformance.scripts_needed_cases` (frozen in
tests/conformance/vectors/ledger/scripts-needed/ by the pinned e5 image) each mint under 1 to
3 native-script policies; Haskell's UTXOW evaluates every needed native script
(``validateFailedBabbageScripts``, Babbage/Rules/Utxow.hs:226-244, through
``validateNativeScript`` = ``validateTimelock``, Conway/Tx.hs:91, Allegra/Tx.hs:108-114)
and names the ones that fail in ``ScriptWitnessNotValidatingUTXOW``. Nothing else in
any case fails, so Haskell's verdict is the scripts' truth value.

* ``test_haskell_truth_table``: Haskell's verdicts on the ``table`` family are the table
  transcribed from ``lteNegInfty``/``ltePosInfty`` (Scripts.hs:491-499):
  ``RequireTimeStart s`` holds iff the interval has a start and ``s <= start``,
  ``RequireTimeExpire s`` iff it has a TTL and ``ttl <= s``. A missing bound fails the
  lock (finding LTX-11).
* ``test_vibe_eval_timelock_matches_haskell``: for every witnessed script of every case,
  vibe's ``eval_timelock`` of the vkey witnesses' key hashes and the body's interval
  holds exactly when Haskell did not name the script.
* ``test_vibe_mempool_matches_haskell``: vibe's library ``MEMPOOL`` gives Haskell's
  stage, TxId and ``ApplyTxError`` bytes on every case, the 240 ``purposes`` cases too.
* ``test_vibe_scripts_needed_matches_haskell``: on the ``purposes`` family (script
  DReps and stake credentials that register and vote, Plutus redeemers at Haskell's
  ``AsIx`` indices or moved), vibe's ``get_conway_scripts_needed`` passes
  ``hasExactSetOfRedeemers`` (Alonzo/Rules/Utxow.hs:251-274) exactly when Haskell
  reports no ``MissingRedeemers``/``ExtraRedeemers``, and ``babbageMissingScripts``
  (Babbage/Rules/Utxow.hs:208-223) exactly when it reports no missing or extraneous
  script witness: the certifying and voting indices (``Ord Voter``) and hash sets
  are Haskell's.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from collections import Counter

import pytest

from vibe.tools.conformance import scripts_needed_cases, tx_corpus, txdiff
from vibe.tools.conformance.mutations import parse
from vibe.tools.oracle.ledger import is_pinned

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

META = json.loads(scripts_needed_cases.META.read_text())
ROWS = scripts_needed_cases.load_cases()
VERDICTS = scripts_needed_cases.load_verdicts()
#: ``ConwayUtxowFailure`` (``ConwayApplyTxError`` index 1), Conway Rules/Ledger.hs, and
#: its ``ScriptWitnessNotValidatingUTXOW`` (tag 4, Conway Rules/Utxow.hs ``EncCBOR``).
UTXOW_FAILURE = 1
SCRIPT_WITNESS_NOT_VALIDATING = 4


def _failed_hashes(err_hex: str | None) -> frozenset[bytes]:
    """The script hashes of a frozen ``ApplyTxError`` that holds only
    ``ScriptWitnessNotValidatingUTXOW``; empty for an accepted case.
    """
    if err_hex is None:
        return frozenset()
    top = parse(bytes.fromhex(err_hex))
    assert len(top.children) == 1, "one failure"
    utxow = top.children[0]
    assert utxow.children[0].arg == UTXOW_FAILURE
    inner = utxow.children[1]
    assert inner.children[0].arg == SCRIPT_WITNESS_NOT_VALIDATING
    s = inner.children[1]
    if s.major == 6:  # the set tag 258
        s = s.children[0]
    return frozenset(bytes(c.payload) for c in s.children)


def _decoded(row: dict) -> tuple[frozenset[bytes], object, dict]:
    """Vibe's decoding: the vkey witnesses' key hashes, the body's interval, the native scripts."""
    from vibe.cardano.ledger.eras.allegra.scripts import ValidityInterval
    from vibe.cardano.ledger.eras.alonzo.scripts import TimelockScript
    from vibe.cardano.ledger.eras.alonzo.tx_wits import wit_vkey_hash
    from vibe.cardano.ledger.eras.conway.rules.utxow import tx_wits_fields

    tx = txdiff._decode_conway_tx(bytes.fromhex(row["cbor"]))
    wits = tx_wits_fields(tx)
    body = tx.body.raw
    vhks = frozenset(bytes(wit_vkey_hash(w)) for w in wits.addr_tx_wits)
    vi = ValidityInterval(body.invalid_before, body.invalid_hereafter)
    natives = {
        bytes(h): s for h, s in wits.script_tx_wits.items() if isinstance(s, TimelockScript)
    }
    assert len(natives) == len(wits.script_tx_wits), "native scripts only"
    return vhks, vi, natives


def test_files_are_what_the_meta_says() -> None:
    """Hashes, the pinned image, the seed and counts, and the corpus pv10 pre-state."""
    assert is_pinned(META["oracle"]["image_id"])
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    assert META["module"] == "m7.4.7"
    assert META["seed"] == scripts_needed_cases.SEED
    assert META["counts_per_family"] == scripts_needed_cases.COUNTS
    for f, want in META["files"].items():
        raw = (scripts_needed_cases.OUT / f).read_bytes()
        assert {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)} == want, f
        assert tx_corpus.gz(gzip.decompress(raw)) == raw, f
    pre = tx_corpus.load_pre(scripts_needed_cases.PV)
    assert hashlib.sha256(pre).hexdigest() == META["state"]["pre_nes_sha256"]
    assert [r["n"] for r in ROWS] == [v["n"] for v in VERDICTS] == list(range(len(ROWS)))


def test_cases_regenerate_from_the_seed() -> None:
    """The frozen bytes are :func:`scripts_needed_cases.cases`' (Antithesis determinism)."""
    assert [dict(r) for r in ROWS] == scripts_needed_cases.cases()


NATIVE_FAMILIES = ("table", "combinator", "tree")


def test_every_rejection_is_a_script_witness_failure() -> None:
    """Haskell refuses the native-script cases only with ``ScriptWitnessNotValidatingUTXOW``;
    every family has both verdicts.
    """
    by: Counter[tuple[str, str]] = Counter()
    for r, v in zip(ROWS, VERDICTS, strict=True):
        by[(r["family"], v["stage"])] += 1
        if r["family"] not in NATIVE_FAMILIES:
            continue
        assert v["stage"] in ("accepted", "ledger_reject"), (r["n"], v["stage"])
        if v["stage"] == "ledger_reject":
            assert v["mempool_stage"] == "applyTx"
            assert v["classes"] == ["ConwayUtxowFailure.ScriptWitnessNotValidatingUTXOW"]
            assert _failed_hashes(v["err"]), r["n"]
    for family in scripts_needed_cases.COUNTS:
        assert by[(family, "accepted")] and by[(family, "ledger_reject")], family


def _table_truth(shape: str, lock: str, slot: int) -> bool:
    """``evalTimelock`` of one time lock, transcribed (Scripts.hs:491-499, 506-507)."""
    start, ttl = scripts_needed_cases._interval(shape)
    if lock == "start":  # RequireTimeStart lockStart: lockStart `lteNegInfty` invalidBefore
        return start is not None and slot <= start
    return ttl is not None and ttl <= slot  # RequireTimeExpire: invalidHereafter `ltePosInfty`


def test_haskell_truth_table() -> None:
    """Haskell's verdicts on the ``table`` family, every interval shape and bound."""
    seen: Counter[tuple[str, str, bool]] = Counter()
    for r, v in zip(ROWS, VERDICTS, strict=True):
        if r["family"] != "table":
            continue
        shape, script = scripts_needed_cases.TABLE[r["index"] % len(scripts_needed_cases.TABLE)]
        lock = "start" if script.children[0].arg == 4 else "expire"
        slot = script.children[1].arg
        want = _table_truth(shape, lock, slot)
        assert (v["stage"] == "accepted") is want, (shape, lock, slot, v["text"])
        seen[(shape, lock, want)] += 1
    # The acceptance's two named rows: a start lock without a start, an expiry lock
    # without a TTL, are false in Haskell.
    assert seen[("none", "start", False)] and seen[("ttl", "start", False)]
    assert seen[("none", "expire", False)] and seen[("start", "expire", False)]
    assert seen[("start", "start", True)] and seen[("ttl", "expire", True)]
    assert seen[("both", "start", True)] and seen[("both", "expire", True)]


def test_combinator_rows_cover_isvalidmof() -> None:
    """The combinator family has the empty ``AllOf``/``AnyOf`` and ``MOf`` with m = -1, 0,
    n and n + 1; Haskell accepts the empty ``AllOf`` and every ``m <= 0``, refuses the empty
    ``AnyOf`` and every ``m > n`` (Scripts.hs:508-521).
    """
    for r, v in zip(ROWS, VERDICTS, strict=True):
        if r["family"] != "combinator":
            continue
        k = r["index"] % 8
        ok = v["stage"] == "accepted"
        if k in (0, 4, 5):
            assert ok, (r["n"], k)
        if k in (1, 7):
            assert not ok, (r["n"], k)


def test_vibe_eval_timelock_matches_haskell() -> None:
    """Per script: vibe's ``eval_timelock`` holds exactly when Haskell did not name it."""
    from vibe.cardano.ledger.eras.allegra.scripts import eval_timelock

    scripts = 0
    for r, v in zip(ROWS, VERDICTS, strict=True):
        if r["family"] not in NATIVE_FAMILIES:
            continue
        vhks, vi, natives = _decoded(r)
        failed = _failed_hashes(v["err"])
        assert failed <= set(natives), r["n"]
        for h, s in natives.items():
            assert eval_timelock(vhks, vi, s.timelock) is (h not in failed), (r["n"], h.hex())
            scripts += 1
    assert scripts == 1098, scripts


#: Haskell's ``NoRedeemer`` of a certificate or voter purpose: vibe builds the same
#: ``CollectErrors``, and since M7.8.10c its ``EncCBOR (ConwayPlutusPurpose AsItem)`` of
#: a certificate or voter item is UTXOW's (``_enc_purpose_as_item``), so the bytes agree.
_HELD_PURPOSE = re.compile(r"NoRedeemer \((ConwayCertifying|ConwayVoting)")


def _held(v: dict) -> bool:
    return bool(_HELD_PURPOSE.search(v["text"] or ""))


def _mempool_report(held: bool) -> txdiff.DiffReport:
    sink = tx_corpus.CorpusLibrarySink(scripts_needed_cases.PV)
    sink.prepare([], [])
    report = txdiff.DiffReport(sink.name)
    for r, v in zip(ROWS, VERDICTS, strict=True):
        if _held(v) is not held:
            continue
        h = tx_corpus.frozen_verdict(v)
        case = txdiff.TxCase(
            r["n"],
            r["family"],
            scripts_needed_cases.SEED,
            -1,
            bytes.fromhex(r["cbor"]),
            pv=(10, 0),
        )
        got = sink.judge({"cbor": r["cbor"], "base_n": None})
        report.rows.append((case, h, got))
        report.disagreements += txdiff.compare(case, h, got, sink.scope)
    return report


def test_vibe_mempool_matches_haskell() -> None:
    """Vibe's ``MEMPOOL`` over every case but the 48 below: Haskell's stage, TxId, error bytes."""
    report = _mempool_report(held=False)
    assert not report.disagreements, report.summary()
    assert len(report.rows) == sum(not _held(v) for v in VERDICTS) >= 790


def test_vibe_mempool_rejects_the_held_purpose_cases_as_haskell() -> None:
    """The cases whose ``CollectErrors`` name a certificate or voter: vibe rejects them, with
    Haskell's ``NoRedeemer`` purposes in Haskell's order (the bytes are the strict xfail below).
    """
    from vibe.cardano.ledger.api import mempool

    names = {2: "ConwayCertifying", 4: "ConwayVoting"}
    sink = tx_corpus.CorpusLibrarySink(scripts_needed_cases.PV)
    sink.prepare([], [])
    n = 0
    for r, v in zip(ROWS, VERDICTS, strict=True):
        if not _held(v):
            continue
        tx = txdiff._decode_conway_tx(bytes.fromhex(r["cbor"]))
        got = mempool.apply_tx_with_full_validation(sink.globals, sink.env, sink.start, tx)
        assert isinstance(got, mempool.ApplyTxError), r["n"]
        text = repr(got)
        vibe = [
            names[int(t)]
            for t in re.findall(
                r"NoRedeemer\(purpose=PlutusPurpose\(tag=<PurposeTag\.\w+: (\d)>", text
            )
        ]
        assert vibe == _HELD_PURPOSE.findall(v["text"]), r["n"]
        n += 1
    assert n == 48


def test_vibe_mempool_held_purpose_bytes() -> None:
    """The 48 cases' ``ApplyTxError`` bytes; strict xfail (PLU-1, M7.8.10's purpose encoders)."""
    report = _mempool_report(held=True)
    assert not report.disagreements, report.summary()


def _top_level_items(err: bytes) -> list[bytes]:
    """The ``ConwayLedgerPredFailure`` items of a frozen ``ApplyTxError`` (a CBOR list)."""
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import Version

    d = VersionedDecoder(err, Version(scripts_needed_cases.PV))
    n = d.decode_list_len_or_indef()
    items = []
    while (n is None and not d.decode_break_or()) or (n is not None and len(items) < n):
        start = d.offset()
        d.skip_term()
        items.append(err[start : d.offset()])
    return items


def test_vibe_missing_redeemers_of_a_certificate_is_haskells() -> None:
    """The ``MissingRedeemers`` of a certifying purpose, ``[2, cert]`` with the certificate
    through m7.1.9's ``encode_conway_tx_cert`` (``EncCBOR (ConwayTxCert era)``,
    Conway/TxCert.hs:783-787): byte for byte one of the items of Haskell's ``ApplyTxError``
    on each of the 48 cases that report one (36 ``ConwayRegDRep``, 12 ``ConwayRegCert``).
    The rest of those errors is the held ``CollectErrors`` payload (strict xfail above).
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import serialize
    from vibe.cardano.ledger.api import mempool
    from vibe.cardano.ledger.eras.conway.rules import utxow as W

    certifying = re.compile(r"MissingRedeemers \(\(ConwayCertifying")
    sink = tx_corpus.CorpusLibrarySink(scripts_needed_cases.PV)
    sink.prepare([], [])
    n = 0
    for r, v in zip(ROWS, VERDICTS, strict=True):
        if not certifying.search(v["text"] or ""):
            continue
        tx = txdiff._decode_conway_tx(bytes.fromhex(r["cbor"]))
        got = mempool.apply_tx_with_full_validation(sink.globals, sink.env, sink.start, tx)
        assert isinstance(got, mempool.ApplyTxError), r["n"]
        mine = [
            f
            for f in got.failures
            if isinstance(getattr(f, "failure", None), W.MissingRedeemers)
            and any(tag == 2 for (tag, _item), _h in f.failure.redeemers)
        ]
        assert len(mine) == 1, r["n"]
        haskell = _top_level_items(bytes.fromhex(v["err"]))
        assert serialize(Version(scripts_needed_cases.PV), mine[0]) in haskell, r["n"]
        n += 1
    assert n == 48


REDEEMER_CLASSES = {"ConwayUtxowFailure.MissingRedeemers", "ConwayUtxowFailure.ExtraRedeemers"}
WITNESS_CLASSES = {
    "ConwayUtxowFailure.MissingScriptWitnessesUTXOW",
    "ConwayUtxowFailure.ExtraneousScriptWitnessesUTXOW",
}


def _planted_utxo() -> object:
    from vibe.cardano.core_types import TxId, TxIn
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.tools.conformance.tx_corpus_gen import PLANT_TXID, PLANTED

    return UTxO(
        {TxIn(TxId(PLANT_TXID), ix): tx_corpus.planted_tx_out(p) for ix, p in PLANTED.items()}
    )


def test_vibe_scripts_needed_matches_haskell() -> None:
    """Per ``purposes`` case: vibe's needed set passes Haskell's two UTXOW checks exactly when
    Haskell's verdict has no failure from them.
    """
    from vibe.cardano.ledger.eras.alonzo.scripts import PlutusScript
    from vibe.cardano.ledger.eras.conway.rules.utxow import tx_wits_fields
    from vibe.cardano.ledger.eras.conway.utxo import (
        get_conway_scripts_needed,
        get_scripts_hashes_needed,
    )
    from vibe.tools.conformance.tx_corpus_gen import PLUTUS_V3_HASH

    utxo = _planted_utxo()
    seen: Counter[str] = Counter()
    for r, v in zip(ROWS, VERDICTS, strict=True):
        if r["family"] != "purposes":
            continue
        tx = txdiff._decode_conway_tx(bytes.fromhex(r["cbor"]))
        wits = tx_wits_fields(tx)
        needed = get_conway_scripts_needed(utxo, tx.body.raw)  # type: ignore[arg-type]
        ptrs = sorted(
            {p.as_ix() for p, h in needed if isinstance(wits.script_tx_wits.get(h), PlutusScript)}
        )
        classes = set(v["classes"] or ())
        redeemers_ok = ptrs == sorted(wits.rdmrs_keys)
        assert redeemers_ok is not bool(classes & REDEEMER_CLASSES), (r["n"], ptrs, v["text"])
        witnesses_ok = get_scripts_hashes_needed(needed) == frozenset(wits.script_tx_wits)
        assert witnesses_ok is not bool(classes & WITNESS_CLASSES), (r["n"], v["text"])
        tags = {t for t, _ in ptrs}
        if v["stage"] == "accepted":
            seen.update(f"accepted:{t}" for t in tags)
            # A Plutus voter whose Ord Voter index differs from its wire position.
            body = parse(bytes.fromhex(r["cbor"])).children[0]
            votes = next((x for k, x in body.pairs() if k.arg == 19), None)
            if votes is not None:
                wire = [bytes(k.children[1].payload) for k, _ in votes.pairs()]
                if PLUTUS_V3_HASH in wire:
                    ix = next(i for t, i in ptrs if t == 4)
                    if wire.index(PLUTUS_V3_HASH) != ix:
                        seen["accepted:ord_differs_from_wire"] += 1
        else:
            seen.update(c for c in classes if c in REDEEMER_CLASSES | WITNESS_CLASSES)
    assert seen["accepted:2"] and seen["accepted:4"], seen
    assert seen["accepted:ord_differs_from_wire"], seen
    for c in REDEEMER_CLASSES | WITNESS_CLASSES:
        assert seen[c], (c, seen)
