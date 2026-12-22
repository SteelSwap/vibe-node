"""The Plutus oracle sidecar reproduces the plutus-conformance 1.71 corpus (m7.5.0 acceptance).

Proves the sidecar (``infra/plutus-oracle``, plutus 1.71.0.0 ``uplc``) agrees
with the Haskell-produced golden files before any Plutus module trusts it as an
oracle: for 20 corpus cases drawn with a fixed seed, run from both the
``.uplc`` and the ``.flat`` input, the result is alpha-equivalent to
``.uplc.expected``/``.flat.expected`` and the budget equals
``.budget.expected``. Comparison rules follow the conformance runner
(``vendor/plutus/plutus-conformance/src/PlutusConformance/Common.hs``).

Needs the sidecar (``VIBE_PLUTUS_ORACLE_URL``); never runs in CI.
"""

from __future__ import annotations

import os
import random
from pathlib import Path

import pytest

from vibe.cardano.testing.plutus_oracle import (
    ExpectedOutcome,
    normalise_program_text,
    parse_budget_expected,
    parse_expected,
    parse_flat_expected,
    plutus_oracle_from_env,
)

pytestmark = pytest.mark.oracle

ROOT = Path(__file__).resolve().parents[4]
CORPUS = ROOT / "vendor/plutus/plutus-conformance/test-cases/uplc/evaluation"
SAMPLE_SEED = 20261221
SAMPLE_SIZE = 20
# Set to "all" to run every corpus case instead of the 20-case sample.
SAMPLE_ENV = "VIBE_PLUTUS_CORPUS_SAMPLE"


def _cases() -> list[Path]:
    """Every case directory (one holding ``<dir name>.uplc``), sorted for a stable sample."""
    return sorted(p.parent for p in CORPUS.rglob("*.uplc") if p.stem == p.parent.name)


def _sample() -> list[tuple[Path, str]]:
    """20 seeded cases (or all, see ``SAMPLE_ENV``), each from ``.uplc`` and, where the corpus has one, from ``.flat``."""
    cases = _cases()
    if not cases:
        return []
    if os.environ.get(SAMPLE_ENV) == "all":
        picked = cases
    else:
        picked = sorted(random.Random(SAMPLE_SEED).sample(cases, SAMPLE_SIZE))
    return [
        (case, fmt)
        for case in picked
        for fmt in ("uplc", "flat")
        if (case / f"{case.name}.{fmt}").exists()
    ]


@pytest.fixture(scope="module")
def oracle():
    client = plutus_oracle_from_env()
    if client is None:
        pytest.skip("VIBE_PLUTUS_ORACLE_URL is not set (start infra/plutus-oracle)")
    with client:
        assert client.health()["uplc"].startswith("1.71.0.0")
        yield client


def test_corpus_is_vendored():
    """The vendored plutus 1.71 corpus is present (vendor/plutus at tag 1.71.0.0)."""
    assert len(_cases()) > 900


@pytest.mark.parametrize(
    ("case", "fmt"), _sample(), ids=lambda v: v if isinstance(v, str) else v.name
)
def test_sidecar_reproduces_corpus_case(oracle, case: Path, fmt: str):
    name = case.name
    src = case / f"{name}.{fmt}"
    got = (
        oracle.evaluate(text=src.read_text(), variant="G")
        if fmt == "uplc"
        else oracle.evaluate(flat=src.read_bytes(), variant="G")
    )

    if fmt == "uplc":
        expected = parse_expected((case / f"{name}.uplc.expected").read_text())
        want_flat = oracle.convert(text=expected.program_text) if expected.program_text else None
    else:
        parsed = parse_flat_expected((case / f"{name}.flat.expected").read_bytes())
        if isinstance(parsed, bytes):
            expected = ExpectedOutcome(None, None)
            want_flat = oracle.convert(flat=parsed)
            assert want_flat is not None, "the .flat.expected program does not decode"
        else:
            expected, want_flat = parsed, None

    assert got.error_class == expected.error_class, got.stderr
    if expected.error_class is None:
        if want_flat is not None:
            # Alpha-equivalence: both sides re-encoded as de Bruijn flat.
            assert got.result_flat == want_flat, got.result_text
        else:
            # The expected program has no flat encoding (BLS12-381 points), so
            # it binds no variables: compare the printed programs up to layout,
            # as the conformance runner's textual fallback does
            # (compareAlphaEq, Common.hs:452-458).
            assert expected.program_text is not None
            assert "(lam " not in expected.program_text
            version = expected.program_text.split()[1]
            assert normalise_program_text(
                f"(program {version} {got.result_text})"
            ) == normalise_program_text(expected.program_text)

    budget = parse_budget_expected((case / f"{name}.budget.expected").read_text())
    if isinstance(budget, tuple):
        assert (got.cpu, got.mem) == budget
    else:
        assert got.error_class == budget.error_class
