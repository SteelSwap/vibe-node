"""``getConwayScriptsNeeded`` on 908 preview transactions, against Haskell's verdicts (m7.4.7).

VNODE-469's acceptance: vibe's scripts needed for every transaction of a preview sample
(500 asked; the M7.4.25 replay window holds 908, all used) agree with Haskell. The
window's blocks were validated by cardano-node 11.2.4 (db-analyser replayed A to B; the
pinned e5 oracle's ``tickThenApply`` of the same blocks ends in B,
tests/conformance/vectors/block/preview-replay), so each transaction passed UTXOW's
``babbageMissingScripts`` (eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/
Utxow.hs:208-223, 366-369) and ``hasExactSetOfRedeemers`` (eras/alonzo/impl/src/
Cardano/Ledger/Alonzo/Rules/Utxow.hs:251-274) with Haskell's ``getScriptsNeeded``.
:mod:`vibe.tools.conformance.scripts_needed_preview` documents what that pins:
vibe's needed hashes minus the reference scripts are the witness scripts, and vibe's
Plutus purposes (tag and ``AsIx`` index) are the redeemer keys.

The always-on tests check the frozen rows (tests/conformance/vectors/ledger/
scripts-needed-preview). ``test_vibe_scripts_needed_on_preview`` recomputes every
row from the preview inputs (``VIBE_PREVIEW_DB``, ``VIBE_PREVIEW_SNAPSHOT_A``,
``VIBE_PREVIEW_SNAPSHOT_B``; their SHA-256s are the replay's frozen ones; none is in the
repository) and requires the frozen rows byte for byte.

Haskell's ``getScriptsNeeded`` list itself, from the pinned e7 image's ``scripts_needed``,
is compared with these rows in ``test_scripts_needed_haskell.py``.
"""

from __future__ import annotations

import hashlib

import pytest

from vibe.tools.conformance import scripts_needed_preview as snp

pytestmark = pytest.mark.conformance

META = snp.load_meta_file()
ROWS = snp.load_rows()


def test_rows_are_what_the_meta_says() -> None:
    """The rows' hash, the replay they come from, the sample size and the counts."""
    assert hashlib.sha256(snp.ROWS.read_bytes()).hexdigest() == META["rows_sha256"]
    assert META["module"] == "m7.4.7"
    replay = snp.load_meta(snp.REPLAY)
    assert META["haskell"]["oracle_image_id"] == replay["oracle"]["image_id"]
    assert META["inputs_sha256"]["start_snapshot"] == replay["files"]["start_snapshot"]
    assert META["inputs_sha256"]["chunks"] == replay["files"]["chunks"]
    assert len(ROWS) == replay["txs"] >= snp.SAMPLE
    assert META["counts"] == snp.summary(ROWS)
    assert [r["n"] for r in ROWS] == list(range(len(ROWS)))


def test_every_row_satisfies_haskells_utxow() -> None:
    """Vibe's needed set passes both checks Haskell's acceptance went through, on every row."""
    bad = {r["txid"]: snp.haskell_disagreements(r) for r in ROWS if snp.haskell_disagreements(r)}
    assert not bad, bad
    assert all(r["haskell"] == "accepted" for r in ROWS)


def test_the_sample_exercises_scripts() -> None:
    """Plutus spends, mints, withdrawals and a proposal, witness and reference scripts."""
    c = META["counts"]
    assert c["with_redeemers"] >= 500 and c["with_reference_scripts"] >= 500
    assert c["with_witness_scripts"] > 0
    by = c["needed_by_purpose"]
    assert by["0"] > 0 and by["1"] > 0 and by["3"] > 0 and by["5"] > 0


@pytest.mark.oracle  # the preview ChainDB and snapshots A and B are outside the repository (m7.0.15)
@pytest.mark.skipif(snp.inputs_from_env() is None, reason=f"set {', '.join(snp.ENV)}")
def test_vibe_scripts_needed_on_preview() -> None:
    """Recompute every row from the preview inputs: the frozen rows, and Haskell's checks hold."""
    inputs = snp.inputs_from_env()
    assert inputs is not None
    got = list(snp.rows(inputs))
    assert len(got) == len(ROWS)
    for g, want in zip(got, ROWS, strict=True):
        assert snp.haskell_disagreements(g) == [], g["txid"]
        assert g == want, g["txid"]
