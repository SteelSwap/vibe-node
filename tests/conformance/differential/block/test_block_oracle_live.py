"""The frozen block verdicts against the live ledger oracle (m7.0.11a).

Needs Docker and a pinned ledger-oracle image with the ``apply_block`` op
(first in e5, ``sha256:f7550510…``), so ``oracle``: never in CI. Without
Docker, or with an image that does not list the op, the test skips.

It recomputes every case of ``tests/conformance/vectors/block/verdicts.jsonl``
(``vibe.tools.oracle.block_vectors.compute``: the chain from the first
snapshot through ``apply_block``, each mutation on its parent's state) and
the Haskell-vs-Haskell control, and requires both to equal the frozen files.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.tools.oracle import block_vectors, ledger

pytestmark = pytest.mark.oracle

OP = "apply_block"


def test_frozen_verdicts_match_the_oracle() -> None:
    if not ledger.image_available(ledger.DEFAULT_IMAGE):
        pytest.skip(f"{ledger.DEFAULT_IMAGE} is not built (infra/ledger-oracle/README.md)")
    try:
        with ledger.SubprocessLedgerOracle() as o:
            ops = o.version().get("ops", [])
    except ledger.LedgerOracleError as e:
        pytest.skip(str(e))
    if OP not in ops:  # type: ignore[operator]
        pytest.skip(f"{ledger.DEFAULT_IMAGE} has no {OP} op (needs e5 or later)")
    cases, extra, iid = block_vectors.compute()
    assert ledger.is_pinned(iid)
    assert block_vectors.render(cases) == block_vectors.VERDICTS.read_text()
    meta = json.loads(Path(block_vectors.META).read_text())
    assert extra["control"] == meta["control"]
