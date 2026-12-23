"""The hard-fork history vectors exported from Haskell load and agree with their meta.

m7.3.4 exports Haskell's own hard-fork history answers as JSONL
(``vibe.tools.oracle.hfc_history``; ``infra/ledger-oracle/README.md``, "HFC
history vectors") under ``tests/conformance/vectors/consensus/hfc-history/``.
These tests need no Docker. They check that each file is what its meta says
(case count, seeds, SHA-256, coverage, the pinned exporter image, the JSON
form), and that the Haskell sources the meta names are the vendored ones at
the cardano-node 11.2.4 pin. The replay against vibe's code is
``test_hfc_history_replay.py``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.oracle.hfc_history import (
    CONSENSUS_COMMIT,
    FIELDS,
    HASKELL_MODULES,
    INFRA_TEST,
    INFRA_TEST_SHA256,
    JSON_FORM,
    OUT_DIR,
    SPECS,
    Spec,
    coverage,
    is_pinned,
    load,
)

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[3]
CONSENSUS = ROOT / "vendor" / "ouroboros-consensus"
SPEC_IDS = [s.name for s in SPECS]


def _files(spec: Spec) -> tuple[bytes, dict[str, Any]]:
    data = (OUT_DIR / f"{spec.name}.jsonl").read_bytes()
    meta = json.loads((OUT_DIR / f"{spec.name}.meta.json").read_text())
    return data, meta


@pytest.mark.parametrize("spec", SPECS, ids=SPEC_IDS)
def test_file_matches_meta(spec: Spec) -> None:
    data, meta = _files(spec)
    cases = load(data)
    assert len(cases) == spec.count == meta["cases"]
    assert hashlib.sha256(data).hexdigest() == meta["sha256"]
    assert meta["coverage"] == coverage(spec.name, cases)
    assert meta["exporter"]["command"] == list(spec.argv())
    assert is_pinned(meta["exporter"]["image_id"])
    assert meta["haskell"]["ouroboros_consensus_commit"] == CONSENSUS_COMMIT
    assert meta["haskell"]["test_module_sha256"] == INFRA_TEST_SHA256
    assert meta["haskell"]["library_modules"] == HASKELL_MODULES
    assert meta["json_form"] == JSON_FORM
    assert meta["fields"] == FIELDS[spec.name]
    if spec.seed0 is not None:
        assert [c["seed"] for c in cases] == [spec.seed0 + i for i in range(spec.count)]
        assert [c["size"] for c in cases] == [i % spec.sizes for i in range(spec.count)]


@pytest.mark.parametrize("spec", SPECS, ids=SPEC_IDS)
def test_cases_have_the_documented_fields(spec: Spec) -> None:
    data, _ = _files(spec)
    for case in load(data):
        assert set(case) == set(FIELDS[spec.name]), case.keys()


def test_coverage_reaches_every_outcome() -> None:
    cov = {s.name: _files(s)[1]["coverage"] for s in SPECS}
    for name in ("summary", "summarize", "network"):
        c = cov[name]
        assert c["slot_past_horizon"] and c["epoch_past_horizon"] and c["time_past_horizon"]
        assert c["slot_answered_by_later_era"]
    assert set(cov["summary"]["n_eras"]) == {"1", "2", "3", "4"}
    assert cov["summarize"]["ledger_tip_origin"]
    assert cov["invariant"]["holds"] and cov["invariant"]["fails"]
    assert cov["codec"]["ok"] and cov["codec"]["rejected"]
    assert cov["codec"]["reencode_differs"] and cov["codec"]["whole_ok_with_leftover"]


def _vendored(rel: str) -> Path:
    path = CONSENSUS / rel
    if not path.exists():
        pytest.skip("vendor/ouroboros-consensus not checked out")
    return path


def test_vendored_sources_are_the_exported_ones() -> None:
    """The Haskell files the exporter compiled are vendor/ouroboros-consensus's."""
    infra = _vendored(INFRA_TEST)
    assert hashlib.sha256(infra.read_bytes()).hexdigest() == INFRA_TEST_SHA256
    for rel, digest in HASKELL_MODULES.items():
        assert hashlib.sha256(_vendored(rel).read_bytes()).hexdigest() == digest, rel
