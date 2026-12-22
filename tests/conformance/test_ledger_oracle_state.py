"""The ledger oracle's m7.0.10 endpoints, replayed against their frozen output.

``decode_primitive`` must still give the frozen verdicts on the m7.1.1
primitive corpus, and ``load_snapshot``/``tick``/``apply_tx``/``digests``
must still reproduce the ledger-rule vectors from the committed 11.2.4
snapshot (both frozen files were agreed with Haskell when they were written;
see infra/ledger-oracle/README.md). Needs the oracle image, so ``oracle``:
never in CI, skipped without the image (failing under ``--require-oracles``).
"""

from __future__ import annotations

import json
from collections.abc import Iterator

import pytest

from vibe.tools.oracle import apply_tx_vectors, primitive_table
from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    LedgerOracleError,
    SubprocessLedgerOracle,
    image_available,
)

pytestmark = pytest.mark.oracle

FIXTURE = apply_tx_vectors.FIXTURE


@pytest.fixture(scope="module")
def oracle() -> Iterator[SubprocessLedgerOracle]:
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(
            f"ledger oracle image {DEFAULT_IMAGE} is not built (infra/ledger-oracle/README.md)"
        )
    with SubprocessLedgerOracle(mounts=[str(FIXTURE.resolve())]) as o:
        if "apply_tx" not in o.version().get("ops", []):  # type: ignore[operator]
            pytest.skip(
                f"{DEFAULT_IMAGE} predates m7.0.10: rebuild it (infra/ledger-oracle/README.md)"
            )
        yield o


def test_decode_primitive_reproduces_the_frozen_table(oracle: SubprocessLedgerOracle) -> None:
    rows = primitive_table.corpus_rows(primitive_table.load_corpus())
    fresh = list(primitive_table.run_oracle(rows, oracle))
    assert fresh == primitive_table.read_golden()


def test_apply_tx_reproduces_the_frozen_vectors(oracle: SubprocessLedgerOracle) -> None:
    assert apply_tx_vectors.main(["--check", "--image", DEFAULT_IMAGE]) == 0


def test_ledger_ops_fail_closed(oracle: SubprocessLedgerOracle) -> None:
    """Questions the oracle cannot answer raise; they are never verdicts."""
    chain = json.loads((FIXTURE / "chain.json").read_text())
    config = str((FIXTURE / "env" / "configuration.yaml").resolve())
    with pytest.raises(LedgerOracleError):
        oracle.load_snapshot(str(FIXTURE / "snapshot" / "no-such-snapshot"), config)
    state = oracle.load_snapshot(str((FIXTURE / "snapshot" / chain["snapshot"]).resolve()), config)
    with pytest.raises(LedgerOracleError):  # apply_tx needs a ticked state
        oracle.apply_tx_detailed(state, b"\x80")
    ticked = oracle.tick(state)
    with pytest.raises(LedgerOracleError):  # a ticked state is not ticked again
        oracle.tick(ticked)
    with pytest.raises(LedgerOracleError):
        oracle.digests(ticked)  # no ExtLedgerState hash for a ticked state
    oracle.drop_state(state)
    with pytest.raises(LedgerOracleError):
        oracle.digests_detailed(state)
