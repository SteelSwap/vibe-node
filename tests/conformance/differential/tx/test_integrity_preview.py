"""The script integrity hash of 908 preview transactions, against Haskell's verdicts (m7.4.8).

VNODE-478's acceptance: vibe's script integrity hash equals the on-chain one for every
Plutus transaction of a preview sample. Every transaction of the M7.4.25 replay window is
in a block cardano-node 11.2.4 validated, so it passed ``checkScriptIntegrityHash``
(eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Rules/Utxow.hs:278-298) and its on-chain hash
is Haskell's ``hashScriptIntegrity <$> mkScriptIntegrity pp tx langs``;
:mod:`vibe.tools.conformance.integrity_preview` documents the inputs.

The always-on tests check the frozen rows (tests/conformance/vectors/ledger/
integrity-preview). ``test_vibe_integrity_hashes_on_preview`` recomputes every row from
the preview inputs (``VIBE_PREVIEW_DB``, ``VIBE_PREVIEW_SNAPSHOT_A``,
``VIBE_PREVIEW_SNAPSHOT_B``; none is in the repository) and requires the frozen rows.

What the window holds: 659 Plutus transactions (582 with PlutusV2 scripts, 77 with
PlutusV3), all at protocol version 10, none with two languages, none with ``IsValid
False``, 26 after the epoch boundary (whose parameters equal the earlier epoch's). No
PlutusV1 script runs in it; the V1 language view (its doubly serialised tag and
parameters) meets Haskell in the devnet transaction chain's PlutusV1 spend (block 2 of
``devnet-conway-tx-chain``, accepted by the pinned oracle and by vibe's ledger,
tests/conformance/differential/block/test_block_differential.py), not here.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from vibe.tools.conformance import integrity_preview as ip
from vibe.tools.conformance import scripts_needed_preview as snp
from vibe.tools.oracle.replay_vectors import load_meta

pytestmark = pytest.mark.conformance

META = ip.load_meta_file()
ROWS = ip.load_rows()


E5 = "sha256:f75505101b61bb5812cc71b2eb3a2e532f8b89841119dee4d2adff782fbc3060"
E7_AMD64 = "sha256:b6c7702c35b4dc253ff974958ed79f6a4be684693264bb46e2522add2fc8c173"
REFROZEN_FROM = {E7_AMD64: E5}
"""The replay's re-freezes: M7.0.11c re-froze ``preview-replay`` with the pinned amd64 e7
image from the same input files, and it reproduces the e5 freeze on every digest that one
had (test_preview_replay.py). The rows here were derived from the e5 freeze, so its image
is the one they record."""


def _images_of(replay: dict) -> set[str]:
    """The oracle images whose freeze of this replay's inputs the committed one reproduces."""
    image = replay["oracle"]["image_id"]
    return {image} | ({REFROZEN_FROM[image]} if image in REFROZEN_FROM else set())


def test_rows_are_what_the_meta_says() -> None:
    """The rows' hash, the replay they come from, the module that wrote them, the counts."""
    assert hashlib.sha256(ip.ROWS.read_bytes()).hexdigest() == META["rows_sha256"]
    assert META["module"] == "m7.4.8"
    replay = load_meta(snp.REPLAY)
    assert META["haskell"]["oracle_image_id"] in _images_of(replay)
    assert META["inputs_sha256"]["start_snapshot"] == replay["files"]["start_snapshot"]
    assert META["inputs_sha256"]["chunks"] == replay["files"]["chunks"]
    assert len(ROWS) == replay["txs"]
    assert META["counts"] == ip.summary(ROWS)
    assert [r["n"] for r in ROWS] == list(range(len(ROWS)))
    src = Path(ip.__file__).read_bytes()
    assert hashlib.sha256(src).hexdigest() == META["sources_sha256"]


def test_the_txids_are_the_replays() -> None:
    """The same transactions, in the same order, as the scripts-needed rows of the window."""
    assert [r["txid"] for r in ROWS] == [r["txid"] for r in snp.load_rows()]


def test_every_plutus_transaction_has_haskells_hash() -> None:
    """The on-chain hash is vibe's on every row; a Plutus transaction has one."""
    bad = [r["txid"] for r in ROWS if r["on_chain"] != r["vibe"]]
    assert not bad, bad
    assert all(r["on_chain"] is not None for r in ROWS if r["langs"])
    c = META["counts"]
    assert c["disagreements"] == 0
    assert c["plutus_txs"] >= 500
    assert c["by_language"]["1"] > 0 and c["by_language"]["2"] > 0


@pytest.mark.oracle  # the preview ChainDB and snapshots A and B are outside the repository (m7.0.15)
@pytest.mark.skipif(snp.inputs_from_env() is None, reason=f"set {', '.join(snp.ENV)}")
def test_vibe_integrity_hashes_on_preview() -> None:
    """Recompute every row from the preview inputs: the frozen rows."""
    inputs = snp.inputs_from_env()
    assert inputs is not None
    got = list(ip.rows(inputs))
    assert len(got) == len(ROWS)
    for g, want in zip(got, ROWS, strict=True):
        assert g == want, g["txid"]
