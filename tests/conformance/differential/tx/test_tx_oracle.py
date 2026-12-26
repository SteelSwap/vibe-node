"""The tx differential's Haskell side, asked again: the oracle must still give the frozen verdicts.

``python -m vibe.tools.conformance.txdiff --check`` replays the m7.0.10
corpus in the ledger oracle (load the devnet-conway snapshot, tick, thread
the corpus, reach the frozen final mempool state), regenerates the 444
mutations from the seed and asks the oracle for each verdict and the GenTx
codec's answer; every row must equal ``vectors/mutations.jsonl.gz``. Needs the
pinned oracle image, so ``oracle``: never in CI, skipped without the image
(failing under ``--require-oracles``).
"""

from __future__ import annotations

import pytest

from vibe.tools.conformance import txdiff
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, image_available, image_id, is_pinned

pytestmark = pytest.mark.oracle


def test_the_oracle_reproduces_the_frozen_verdicts() -> None:
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(
            f"ledger oracle image {DEFAULT_IMAGE} is not built (infra/ledger-oracle/README.md)"
        )
    if not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"{DEFAULT_IMAGE} is not a pinned build")
    assert txdiff.main(["--check", "--image", DEFAULT_IMAGE]) == 0
