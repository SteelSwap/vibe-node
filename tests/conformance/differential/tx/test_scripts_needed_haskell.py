"""vibe's ``get_conway_scripts_needed`` against Haskell's ``getScriptsNeeded`` list (m7.4.7).

VNODE-469's acceptance: the scripts-needed sets for every transaction of a preview sample
of at least 500 equal the oracle's ``getScriptsNeeded``. The pinned e7 oracle's
``scripts_needed`` (``getConwayScriptsNeeded``, cardano-ledger 8af7a3a9,
eras/conway/impl/src/Cardano/Ledger/Conway/UTxO.hs:62-105) answered two sets, frozen by
:mod:`vibe.tools.conformance.scripts_needed_haskell` next to M7.4.7's vectors:

* the 908 transactions of the M7.4.25 preview window, each over its restricted UTxO
  (tests/conformance/vectors/ledger/scripts-needed-preview/haskell.jsonl.gz);
* the 840 cases of :mod:`vibe.tools.conformance.scripts_needed_cases` over the M7.4.21
  corpus's PV 10 pre-state UTxO (tests/conformance/vectors/ledger/scripts-needed/
  haskell.jsonl.gz).

Each question must give the same ordered list of ``(purpose tag, AsIx index, script
hash)`` and the same ``getScriptsHashesNeeded`` set (Alonzo/UTxO.hs:241-242) on both
sides. The cases are recomputed on every run; the preview transactions are compared
through vibe's frozen rows (``scripts-needed-preview/rows.jsonl.gz``, which
``test_scripts_needed_preview.py`` recomputes from the preview inputs), and recomputed
directly when the preview inputs are set (``VIBE_PREVIEW_DB``,
``VIBE_PREVIEW_SNAPSHOT_A``, ``VIBE_PREVIEW_SNAPSHOT_B``; none is in the repository).

The withdrawing index with two or more script withdrawals (``Ord AccountAddress``,
cardano-ledger-core Address.hs:183-191) is pinned by the hand-built transaction of
``tests/conformance/differential/block/test_e7_ops_oracle_live.py`` (four withdrawals,
three of them script accounts out of order); no transaction of these two sets has more
than one withdrawal.
"""

from __future__ import annotations

import hashlib

import pytest

from vibe.tools.conformance import scripts_needed_cases, scripts_needed_haskell, tx_corpus
from vibe.tools.conformance import scripts_needed_preview as snp
from vibe.tools.oracle.ledger import is_pinned

pytestmark = pytest.mark.conformance

#: The e7 image (m7.0.11c), the first with ``scripts_needed``.
E7 = "sha256:47a3d1a8243b86be85a667e4cd2ee9d50016db488ff852fb62c06473e1246b6c"


@pytest.mark.parametrize("name", sorted(scripts_needed_haskell.SETS))
def test_answers_are_what_the_meta_says(name: str) -> None:
    """The rows' hash, the pinned e7 image, the inputs' SHA-256s and the counts."""
    rows_path, _ = scripts_needed_haskell.files(name)
    meta = scripts_needed_haskell.load_meta(name)
    rows = scripts_needed_haskell.load_rows(name)
    assert hashlib.sha256(rows_path.read_bytes()).hexdigest() == meta["rows_sha256"]
    assert meta["module"] == "m7.4.7"
    assert meta["oracle"]["image_id"] == E7 and is_pinned(E7)
    assert meta["oracle"]["op"] == "scripts_needed"
    assert meta["counts"]["disagreements"] == 0
    assert meta["counts"]["questions"] == len(rows)
    assert [r["n"] for r in rows] == list(range(len(rows)))
    assert all(r["era"] == "conway" for r in rows)
    sha = meta["inputs_sha256"]
    if name == "cases":
        assert len(rows) == 840
        assert sha[str(scripts_needed_cases.CASES.relative_to(scripts_needed_cases.REPO))] == (
            hashlib.sha256(scripts_needed_cases.CASES.read_bytes()).hexdigest()
        )
        pre = tx_corpus.pre_path(scripts_needed_cases.PV)
        assert sha[str(pre.relative_to(scripts_needed_cases.REPO))] == (
            hashlib.sha256(pre.read_bytes()).hexdigest()
        )
    else:
        assert len(rows) == 908 >= snp.SAMPLE
        assert sha[str(snp.ROWS.relative_to(scripts_needed_cases.REPO))] == (
            hashlib.sha256(snp.ROWS.read_bytes()).hexdigest()
        )
        assert sha["preview"] == snp.load_meta_file()["inputs_sha256"]


def test_vibe_matches_haskell_on_the_cases() -> None:
    """All 840 cases, recomputed: the ordered list and the hash set are Haskell's."""
    rows = scripts_needed_haskell.load_rows("cases")
    questions = scripts_needed_haskell.case_questions()
    bad = {}
    for r, q in zip(rows, questions, strict=True):
        assert (r["n"], r["txid"]) == (q.n, q.txid)
        assert r["tx_sha256"] == hashlib.sha256(q.tx).hexdigest()
        assert r["utxo_sha256"] == hashlib.sha256(q.utxo).hexdigest()
        d = scripts_needed_haskell.disagreements(r, q.vibe, q.vibe_hashes)
        if d:
            bad[q.n] = d
    assert not bad, bad
    # Minting (native policies), certifying and voting purposes, a case with none.
    tags = {e[1] for r in rows for e in r["needed"]}
    assert tags == {1, 2, 4}
    assert sum(not r["needed"] for r in rows) == 1


def test_vibe_frozen_rows_match_haskell_on_preview() -> None:
    """All 908 preview transactions: vibe's frozen list (its hash set is the list's
    hashes) is Haskell's, for the same transaction and UTxO bytes.
    """
    rows = scripts_needed_haskell.load_rows("preview")
    vibe = snp.load_rows()
    bad = {}
    for r, v in zip(rows, vibe, strict=True):
        assert (r["n"], r["txid"], r["tx_sha256"], r["utxo_sha256"]) == (
            v["n"],
            v["txid"],
            v["tx_sha256"],
            v["utxo_sha256"],
        )
        hashes = sorted({h for *_, h in v["needed"]})
        d = scripts_needed_haskell.disagreements(r, v["needed"], hashes)
        if d:
            bad[r["txid"]] = d
    assert not bad, bad
    # Spending, minting, withdrawing and proposing purposes.
    assert {e[1] for r in rows for e in r["needed"]} == {0, 1, 3, 5}
    assert sum(bool(r["needed"]) for r in rows) == 666


@pytest.mark.oracle  # the preview ChainDB and snapshots A and B are outside the repository (m7.0.15)
@pytest.mark.skipif(snp.inputs_from_env() is None, reason=f"set {', '.join(snp.ENV)}")
def test_vibe_matches_haskell_on_preview() -> None:
    """Recompute vibe's list from the preview inputs and compare it with Haskell's directly."""
    inputs = snp.inputs_from_env()
    assert inputs is not None
    rows = scripts_needed_haskell.load_rows("preview")
    questions = scripts_needed_haskell.preview_questions(inputs)
    bad = {}
    for r, q in zip(rows, questions, strict=True):
        assert (r["n"], r["txid"]) == (q.n, q.txid)
        assert r["tx_sha256"] == hashlib.sha256(q.tx).hexdigest()
        assert r["utxo_sha256"] == hashlib.sha256(q.utxo).hexdigest()
        d = scripts_needed_haskell.disagreements(r, q.vibe, q.vibe_hashes)
        if d:
            bad[q.txid] = d
    assert not bad, bad
    assert len(questions) == 908


def test_disagreements_sees_a_moved_index() -> None:
    """The comparison is not vacuous: a swapped index, a lost hash or a renamed purpose fail."""
    r = next(r for r in scripts_needed_haskell.load_rows("cases") if len(r["needed"]) >= 2)
    vibe = [[tag, ix, h] for _, tag, ix, _, h in r["needed"]]
    hashes = list(r["script_hashes"])
    assert scripts_needed_haskell.disagreements(r, vibe, hashes) == []
    moved = [vibe[1], vibe[0], *vibe[2:]]
    assert scripts_needed_haskell.disagreements(r, moved, hashes)
    assert scripts_needed_haskell.disagreements(r, vibe, hashes[1:] + ["00" * 28])
    renamed = {**r, "needed": [["spending", *r["needed"][0][1:]], *r["needed"][1:]]}
    assert scripts_needed_haskell.disagreements(renamed, vibe, hashes)
