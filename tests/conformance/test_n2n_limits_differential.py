"""N2N driver limits: vibe-node closes a connection exactly when Haskell 11.2.4 does.

Compares two captures of ``infra/ledger-oracle/scripts/n2n_limits_probe.py``
(module m7.7.3, VNODE-452), one against a Haskell node and one against
vibe-node on the same devnet (``n2n_limits_devnet.sh``). Both captures live in
``tests/conformance/vectors/network/n2n_limits/``, and the test skips until
they exist.

Two checks:

* The Haskell capture matches the Haskell tables. ``runDecoderWithLimit``
  fails only past the limit (``Driver/Limits.hs:281-331``), on a message
  prefix that is valid as far as it goes. A wrong first token (a key no
  message of the state has, or a byte string where ``decodeListLen`` wants an
  array) fails the codec's incremental decoder at once, even in a
  ``waitForever`` state (``case (key, len, stok)`` in ``ChainSync/Codec.hs``,
  ``BlockFetch/Codec.hs``, ``TxSubmission2/Codec.hs``); a lone ``[]`` waits
  for the key that ``decodeWord`` reads after it. ``waitForever`` states never
  time out. Tx-submission ``StTxs`` and ``StTxIds StNonBlocking`` time out
  after ``shortWait`` (``TxSubmission2/Codec.hs:62-88``). This shows that the
  probe measures what it claims to.
* vibe agrees with Haskell on every case: open or closed, and for a timeout
  the same wait within ``TIME_TOLERANCE_S``.

Two behaviours outside the driver are measured too, because they would
otherwise hide it (probe format ``n2n_limits_probe/2``):

* ``no-miniprotocol-idle``: a connection none of whose responders has started
  is released after ``ProtocolIdleTimeout`` (``defaultProtocolIdleTimeout =
  5``, ouroboros-network ``ConnectionManager/Core.hs:279-280``). Every other
  case pings keep-alive at once to stay clear of it.
* ``first_request_after_s``: the tx-submission server's first
  ``MsgRequestTxIds`` comes ``TxSubmissionInitDelay`` after ``MsgInit`` (60 s
  by default, ``TxSubmission/Inbound/V2/Types.hs:856-857``, the
  ``threadDelay`` at ``V2.hs:160``).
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
PROTOCOL_IDLE_TIMEOUT = 5.0
TX_SUBMISSION_INIT_DELAY = 60.0

pytestmark = pytest.mark.skipif(
    not (HASKELL.exists() and VIBE.exists()),
    reason="n2n_limits captures absent: run infra/ledger-oracle/scripts/n2n_limits_devnet.sh",
)

AT_LIMIT = [
    "chainsync-idle-oversize-at-limit",
    "blockfetch-idle-oversize-at-limit",
]
OVER_LIMIT = [
    "chainsync-idle-oversize-over-limit",
    "blockfetch-idle-oversize-over-limit",
]
# DecoderFailure on the first wrong token, before the item ends.
DECODE_FAIL = [
    "chainsync-idle-bad-key",
    "chainsync-idle-bytes-head",
    "blockfetch-idle-bad-key",
    "txsub-init-bad-key",
    "txsub-init-bytes-head",
    "txsub-txids-blocking-bad-key",
]
WAIT_FOREVER = [
    "chainsync-idle-silent",  # StIdle: chain-sync's own idle limit is longer than the hold
    "chainsync-idle-empty-list",  # the decoder waits for the key after []
    "blockfetch-idle-silent",
    "txsub-init-silent",
    "txsub-txids-blocking-silent",
]
SHORT_WAIT_CASES = ["txsub-after-reply-silent"]
IDLE_CASES = ["no-miniprotocol-idle"]
ALL = AT_LIMIT + OVER_LIMIT + DECODE_FAIL + WAIT_FOREVER + SHORT_WAIT_CASES + IDLE_CASES
# The cases that wait for the tx-submission server's first request.
FIRST_REQUEST = [
    "txsub-txids-blocking-bad-key",
    "txsub-txids-blocking-silent",
    "txsub-after-reply-silent",
]
# How soon "at once" is: the probe looks after its 5 s grace.
AT_ONCE_S = 5.0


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


@pytest.mark.parametrize("case", DECODE_FAIL)
def test_haskell_closes_on_a_wrong_token_at_once(haskell, case) -> None:
    got = haskell[case]
    assert got["open"] is False, got
    assert got["closed_after_s"] <= AT_ONCE_S, got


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


@pytest.mark.parametrize("case", IDLE_CASES)
def test_haskell_releases_an_idle_connection(haskell, case) -> None:
    got = haskell[case]
    assert got["open"] is False, got
    assert abs(got["closed_after_s"] - PROTOCOL_IDLE_TIMEOUT) <= TIME_TOLERANCE_S, got


@pytest.mark.parametrize("case", FIRST_REQUEST)
def test_haskell_waits_the_tx_submission_init_delay(haskell, case) -> None:
    got = haskell[case]
    assert abs(got["first_request_after_s"] - TX_SUBMISSION_INIT_DELAY) <= TIME_TOLERANCE_S, got


@pytest.mark.parametrize("case", FIRST_REQUEST)
def test_vibe_waits_as_long_before_its_first_tx_request(haskell, vibe, case) -> None:
    hs, ours = haskell[case], vibe[case]
    assert abs(ours["first_request_after_s"] - hs["first_request_after_s"]) <= TIME_TOLERANCE_S, (
        hs,
        ours,
    )
