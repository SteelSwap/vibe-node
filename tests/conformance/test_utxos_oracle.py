"""The utxos vectors, recomputed by the ledger oracle (m7.4.9a).

``python -m vibe.tools.oracle.utxos_vectors --check`` rebuilds the set-up snapshot,
applies every case's transaction through the oracle again and compares the bytes with
tests/conformance/vectors/ledger/utxos/ (and, with ``--set stake``,
tests/conformance/vectors/ledger/utxos-stake/). Needs the oracle image, so ``oracle``: never in
CI, skipped without a pinned image.
"""

from __future__ import annotations

import pytest

from vibe.tools.oracle import utxos_vectors
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, image_available, image_id, is_pinned

pytestmark = pytest.mark.oracle


def test_oracle_reproduces_the_utxos_vectors() -> None:
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(f"ledger oracle image {DEFAULT_IMAGE} is not built")
    if not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"{DEFAULT_IMAGE} is not a pinned build")
    assert utxos_vectors.main(["--check"]) == 0
    assert utxos_vectors.main(["--check", "--set", "stake"]) == 0
