"""Plutus ``Data`` CBOR through :mod:`vibe.cardano.core_types`, against the live plutus 1.71.0.0 ``uplc`` sidecar.

Re-asks the oracle every boundary case of
:mod:`vibe.cardano.testing.plutus_data_oracle`; the recorded answers in
``golden/data_oracle_1.71.0.0.json`` cover CI. Skips without
``VIBE_PLUTUS_ORACLE_URL``; ``--require-oracles`` turns the skip into a failure.
"""

from __future__ import annotations

import pytest

from vibe.cardano.core_types import memory_usage
from vibe.cardano.testing.plutus_data_oracle import (
    DECODE_CASES,
    ENCODE_CASES,
    MEMORY_BASELINE,
    MEMORY_BASELINE_USAGE,
    ask_decode,
    ask_encode,
    ask_memory_cpu,
    flat_template,
    vibe_decode_answer,
    vibe_encode_answer,
)
from vibe.cardano.testing.plutus_oracle import plutus_oracle_from_env

pytestmark = pytest.mark.oracle


@pytest.fixture(scope="module")
def oracle():
    o = plutus_oracle_from_env()
    if o is None:
        pytest.skip("VIBE_PLUTUS_ORACLE_URL not set (start infra/plutus-oracle)")
    with o:
        yield o


@pytest.fixture(scope="module")
def template(oracle) -> bytes:
    return flat_template(oracle)


@pytest.fixture(scope="module")
def baseline_cpu(oracle) -> int:
    return ask_memory_cpu(oracle, MEMORY_BASELINE)


@pytest.mark.parametrize("case", DECODE_CASES, ids=lambda c: c.name)
def test_decode_matches_live_oracle(case, oracle, template):
    """``decodeData`` accept/reject and value, via a flat ``data`` constant."""
    assert vibe_decode_answer(case) == ask_decode(oracle, template, case)


@pytest.mark.parametrize("case", ENCODE_CASES, ids=lambda c: c.name)
def test_encode_matches_live_oracle(case, oracle):
    """``encodeData`` via the ``serialiseData`` builtin."""
    assert vibe_encode_answer(case) == ask_encode(oracle, case)


@pytest.mark.parametrize("case", ENCODE_CASES, ids=lambda c: c.name)
def test_memory_usage_matches_live_oracle(case, oracle, baseline_cpu):
    """``memoryUsage`` via ``equalsData`` CPU budgets (``min_size`` costing)."""
    slope = oracle.model("G")["equalsData-cpu-arguments-slope"]
    delta = ask_memory_cpu(oracle, case.build()) - baseline_cpu
    assert delta % slope == 0
    assert memory_usage(case.build()) == MEMORY_BASELINE_USAGE + delta // slope
