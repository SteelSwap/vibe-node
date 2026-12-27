"""Tag-30 rationals in Conway transactions get Haskell's verdicts (M7.1.4d, VNODE-686).

Haskell reads every ``BoundedRatio`` of a transaction (a pool margin, a committee
threshold, the pool and DRep voting thresholds, the ``ParameterChange`` ratios) with
cardano-ledger-binary's ``decodeRationalWithTag``: ``assertTag 30``, then
``decodeRationalWithoutTag`` (``decodeListLenOrIndef``, both elements through cborg's
``decodeInteger``, exactly two, a denominator other than zero;
Decoding/Decoder.hs:464-525), then the bounds (BaseTypes.hs:394-428).

vibe decodes the same transaction twice: the pycardano fork's ``Tx.from_cbor`` (whose
rationals run on the cbor2 fork's 6.3.0.post1 release, theeldermillenial/cbor2#4 and
#7) and vibe's own certificate, proposal and ``PParamsUpdate`` decoders (m7.1.9). The
transaction is refused if either refuses.

Evidence: ``../../golden/conway_rationals.oracle.jsonl``, the pinned 11.2.4 ledger
oracle's verdict on 276 probe rows (the card's acceptance forms ``30([n, null])``,
``30([null, d])``, ``30([n, 0])``, float elements and wrong lengths, and the forms
around them, in each of six places) and on a fixed-seed fuzz sweep of 1200 rationals.
Regenerate with ``python -m vibe.tools.oracle.rational_vectors`` (``--check``
compares).

Every row must give Haskell's verdict and error class; an accepted row Haskell's
``TxId``. The offset and text of a refusal are not checked (held off, text only:
docs/development/milestones.md, S1/S3/S5).
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, DecoderError, Version
from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx
from vibe.tools.oracle import rational_vectors as vectors

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

TESTS = Path(__file__).resolve().parents[3]
VECTORS = TESTS / "ledger/golden/conway_rationals.oracle.jsonl"
META = json.loads((TESTS / "ledger/golden/conway_rationals.oracle.meta.json").read_text())
ROWS = [json.loads(line) for line in VECTORS.read_text().splitlines() if line]
PROBES = [r for r in ROWS if r["group"] == "probe"]
FUZZ = [r for r in ROWS if r["group"] == "fuzz"]
CONWAY = int(ERA_PROT_VER_LOW["Conway"])
PINNED_IMAGE = "sha256:0d75268a21b0d6b1be8c1976c1e2716e454c3d78e5931f2dcd16845bba9ab30f"
_ERROR_CLASS = re.compile(r"^(\w+) ")


def _raw(row: dict) -> bytes:
    return vectors.PLACES[row["place"]](bytes.fromhex(row["rational"]))


def _vibe(raw: bytes) -> tuple[bool, Any]:
    try:
        return True, decode_full(Version(CONWAY), "Tx", decode_conway_tx, raw)
    except DecoderError as e:
        return False, e


def _disagreement(row: dict) -> str | None:
    """``None`` when vibe gives Haskell's verdict, error class and ``TxId``."""
    want = row["haskell"]
    ok, got = _vibe(_raw(row))
    if ok != want["ok"]:
        return (
            f"vibe refuses ({got}), Haskell accepts"
            if want["ok"]
            else (f"vibe accepts, Haskell refuses: {want['error']}")
        )
    if ok:
        txid = got.tx_id().hex()
        return None if txid == want["txid"] else f"TxId {txid}, Haskell {want['txid']}"
    m = _ERROR_CLASS.match(want["error"])
    haskell_class = m.group(1) if m else want["error"]
    if type(got).__name__ != haskell_class:
        return f"error class {type(got).__name__}, Haskell {haskell_class}"
    return None


# --- the frozen rows ----------------------------------------------------------------------


def test_the_vectors_are_the_pinned_oracles() -> None:
    assert META["oracle"]["image_id"] == PINNED_IMAGE
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    assert len(ROWS) == META["rows"]
    assert len(PROBES) == META["probes"] == len(vectors.PLACES) * len(vectors.forms())
    assert len(FUZZ) == META["fuzz"] == vectors.FUZZ
    assert META["seed"] == vectors.SEED
    assert [r["case"] for r in ROWS] == list(range(len(ROWS)))
    assert {r["version"] for r in ROWS} == {CONWAY}


def test_the_frozen_rows_are_the_generators() -> None:
    """The rationals are what the generator builds today, the fuzz sweep included."""
    assert [(r["group"], r["place"], r["name"], r["rational"]) for r in ROWS] == [
        (g, p, n, r.hex()) for g, p, n, r in vectors.cases()
    ]


@pytest.mark.parametrize("row", PROBES, ids=[r["name"] for r in PROBES])
def test_probe_rows_agree_with_haskell(row: dict) -> None:
    problem = _disagreement(row)
    assert problem is None, problem


def test_the_fuzz_sweep_has_no_disagreement() -> None:
    """The fixed-seed sweep: every verdict, error class and ``TxId`` is Haskell's."""
    problems = [
        f"{r['name']} ({r['place']}, {r['rational']}): {p}"
        for r in FUZZ
        if (p := _disagreement(r))
    ]
    assert not problems, f"{len(problems)} of {len(FUZZ)} differ:\n" + "\n".join(problems[:20])


def test_the_card_forms_are_refused_in_every_place() -> None:
    """Card M7.1.4d (b): each form is refused, where Haskell says so, in all six places."""
    verdict = {r["name"]: r["haskell"]["ok"] for r in PROBES}
    for place in vectors.PLACES:
        assert verdict[f"{place}: valid 1/20"] is True, place
        for form in (
            "numerator, null",
            "null, denominator",
            "numerator, 0",
            "half float numerator",
            "double float denominator",
            "length 1",
            "length 3",
        ):
            assert verdict[f"{place}: {form}"] is False, (place, form)


def test_the_sweep_reaches_every_outcome() -> None:
    """The fuzz rows are not all one verdict: each place sees acceptances and refusals."""
    seen = Counter((r["place"], r["haskell"]["ok"]) for r in FUZZ)
    for place in vectors.PLACES:
        assert seen[(place, True)] > 0 and seen[(place, False)] > 0, place


_FAILURE_TEXT = re.compile(r'DeserialiseFailure \d+ "(.*)"\)$', re.S)


def test_the_cbor2_fork_alone_reads_tag_30_as_haskell() -> None:
    """The cbor2 fork's own tag 30 (6.3.0.post1: theeldermillenial/cbor2#4, #7).

    Every row whose rational starts with the one-byte tag-30 head: ``cbor2.loads`` of
    the rational accepts it exactly when Haskell's ``decodeRationalWithoutTag`` does
    (a Haskell refusal of the bounds, "An error occured while decoding BoundedRatio",
    comes after it), and refuses with Haskell's text after "error decoding rational: ".
    On main's 6.1.5.post5 cbor2 disagreed in verdict on 178 of these 1102 rows.
    """
    import cbor2

    checked, problems = 0, []
    for r in ROWS:
        rational = bytes.fromhex(r["rational"])
        if rational[:2] != b"\xd8\x1e":
            continue
        checked += 1
        want = None
        if not r["haskell"]["ok"]:
            m = _FAILURE_TEXT.search(r["haskell"]["error"])
            assert m, r["haskell"]["error"]
            text = m.group(1).replace("\\n", "\n")
            if not text.startswith("An error occured while decoding BoundedRatio"):
                want = "error decoding rational: " + text
        try:
            cbor2.loads(rational)
            got = None
        except cbor2.CBORDecodeError as e:
            got = str(e)
        if got != want:
            problems.append(f"{r['name']} ({r['rational']}): cbor2 {got!r}, Haskell {want!r}")
    assert checked == 1102
    assert not problems, f"{len(problems)} differ:\n" + "\n".join(problems[:20])


def test_the_pycardano_fork_alone_gives_haskells_verdict() -> None:
    """The fork's ``Tx.from_cbor`` alone gives Haskell's verdict on every row (M7.1.4d).

    Since theeldermillenial/pycardano#25 the fork leaves tag 30 to cbor2 6.3.0.post1
    instead of its own ``_strict.decode_rational`` (which saw the elements after cbor2
    had resolved their tags and so took the 26 rows with a longer bignum tag head,
    ``d8 02``, ``d9 00 02``, ..., that Haskell refuses). vibe's own decoders no longer
    carry this verdict alone: the first decode agrees on all 1476 rows by itself.
    """
    from vibe.cardano.core_types import Tx

    problems = []
    for r in ROWS:
        try:
            Tx.from_cbor(_raw(r))
            ok = True
        except Exception:  # the fork refuses with its own exception classes
            ok = False
        if ok != r["haskell"]["ok"]:
            problems.append(
                f"{r['name']} ({r['rational']}): fork {ok}, Haskell {r['haskell']['ok']}"
            )
    assert len(ROWS) == 1476
    assert not problems, f"{len(problems)} differ:\n" + "\n".join(problems[:20])


@pytest.mark.oracle
def test_frozen_vectors_are_the_live_oracles() -> None:
    """The live pinned oracle still gives every frozen answer (skips without the image)."""
    from vibe.tools.oracle.conway_tx_vectors import _ask
    from vibe.tools.oracle.ledger import (
        DEFAULT_IMAGE,
        SubprocessLedgerOracle,
        image_available,
        image_id,
        is_pinned,
    )

    if not image_available(DEFAULT_IMAGE) or not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"pinned ledger oracle image {DEFAULT_IMAGE} is not available")
    with SubprocessLedgerOracle() as oracle:
        answers = []
        for r in ROWS:
            a = _ask(oracle, _raw(r))
            a.pop("reencode", None)
            answers.append(a)
    assert answers == [r["haskell"] for r in ROWS]
