"""N2N driver limits: vibe-node closes a connection exactly when Haskell 11.2.4 does.

Compares two captures of ``infra/ledger-oracle/scripts/n2n_limits_probe.py``
(module m7.7.3, VNODE-452), one against a Haskell node and one against
vibe-node on the same devnet (``n2n_limits_devnet.sh``). Both captures live in
``tests/conformance/vectors/network/n2n_limits/``, and the test skips until
they exist.

Two checks:

* The Haskell capture matches the Haskell tables. ``runDecoderWithLimit``
  fails only past the limit (``Driver/Limits.hs:281-331``). ``waitForever``
  states never time out. Tx-submission ``StTxs`` and ``StTxIds StNonBlocking``
  time out after ``shortWait`` (``TxSubmission2/Codec.hs:62-88``). This shows
  that the probe measures what it claims to.
* vibe agrees with Haskell on every case: open or closed, and for a timeout
  the same wait within ``TIME_TOLERANCE_S``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

VECTORS = Path(__file__).parent / "vectors" / "network" / "n2n_limits"
HASKELL = VECTORS / "haskell.json"
VIBE = VECTORS / "vibe.json"
SHORT_WAIT = 10.0
TIME_TOLERANCE_S = 2.0

pytestmark = pytest.mark.skipif(
    not (HASKELL.exists() and VIBE.exists()),
    reason="n2n_limits captures absent: run infra/ledger-oracle/scripts/n2n_limits_devnet.sh",
)

AT_LIMIT = [
    "chainsync-idle-oversize-at-limit",
    "blockfetch-idle-oversize-at-limit",
    "txsub-init-oversize-at-limit",
]
OVER_LIMIT = [
    "chainsync-idle-oversize-over-limit",
    "blockfetch-idle-oversize-over-limit",
    "txsub-init-oversize-over-limit",
]
WAIT_FOREVER = [
    "chainsync-idle-silent",  # StIdle: the idle timeout (3373 s) is longer than the hold
    "blockfetch-idle-silent",
    "txsub-init-silent",
    "txsub-txids-blocking-silent",
]
SHORT_WAIT_CASES = ["txsub-after-reply-silent"]
ALL = AT_LIMIT + OVER_LIMIT + WAIT_FOREVER + SHORT_WAIT_CASES


def _cases(path: Path) -> dict:
    return json.loads(path.read_text())["cases"]


@pytest.fixture(scope="module")
def haskell() -> dict:
    return _cases(HASKELL)


@pytest.fixture(scope="module")
def vibe() -> dict:
    return _cases(VIBE)


@pytest.mark.parametrize("case", AT_LIMIT + WAIT_FOREVER)
def test_haskell_keeps_the_connection(haskell, case) -> None:
    assert "error" not in haskell[case], haskell[case]
    assert haskell[case]["open"] is True


@pytest.mark.parametrize("case", OVER_LIMIT)
def test_haskell_closes_past_the_size_limit(haskell, case) -> None:
    assert haskell[case]["open"] is False


@pytest.mark.parametrize("case", SHORT_WAIT_CASES)
def test_haskell_times_out_after_short_wait(haskell, case) -> None:
    got = haskell[case]
    assert got["open"] is False
    assert abs(got["closed_after_request_s"] - SHORT_WAIT) <= TIME_TOLERANCE_S, got


@pytest.mark.parametrize("case", ALL)
def test_vibe_agrees_with_haskell(haskell, vibe, case) -> None:
    hs, ours = haskell[case], vibe[case]
    assert "error" not in ours, ours
    assert ours["open"] is hs["open"], (hs, ours)
    if hs.get("closed_after_request_s") is not None:
        assert abs(ours["closed_after_request_s"] - hs["closed_after_request_s"]) <= (
            TIME_TOLERANCE_S
        ), (hs, ours)
