"""The N2C server peers answer malformed heads as cardano-node 11.2.4 does (M7.8.11c).

Every row of ``tests/conformance/vectors/network/n2c_bad_prefix.jsonl`` (the
Haskell half of the N2C bad-prefix differential, frozen from an 11.2.4 node's
socket by the N1 battery, M7.8.2b) is replayed against the peer the node runs
for its mini-protocol, with the codec the node builds for it:

* 6, LocalTxSubmission: ``local_tx_submission_server_peer`` with
  ``default_codec_local_tx_submission`` (``aTxSubmissionServer``,
  NodeToClient.hs:455-465);
* 9, LocalTxMonitor: ``local_tx_monitor_server_peer`` with
  ``default_codec_local_tx_monitor`` (``aTxMonitorServer``, NodeToClient.hs:483-492);
* 7, LocalStateQuery: ``run_local_state_query_server_peer`` with
  ``default_codec_local_state_query`` (``aStateQueryServer``, NodeToClient.hs:467-479).

Haskell's ``closed`` is a ``DecoderFailure`` out of the peer (the mux then
closes the connection), within a millisecond on the node; ``open`` is a peer
still waiting for input after the node's three-second window. The cause is in
the decoders and the driver, not the transport: ``runDecoderWithLimit``
(Limits.hs:281-331) feeds the incremental decoder until it is done or fails, a
wrong key or a byte-string head fails it at once, and after a lone ``80``
``decodeWord`` reads past the empty list, so the decode is partial and the
driver waits (cborg ``decodeListLen``, Decoding.hs:701). A peer that frames a
whole CBOR item before decoding does the opposite on both: the N1 battery
found the LocalTxMonitor peer doing exactly that (its ``ChannelReader`` had no
``prefix_check``), and LocalStateQuery's ``80`` closed while the node still ran
the fail-closed shim the ChainDB cutover removed (M7.6.9d).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
    CARDANO_NODE_TO_CLIENT_VERSION_19,
)
from vibe.cardano.consensus.miniprotocol.local_state_query.codec import (
    default_codec_local_state_query,
)
from vibe.cardano.consensus.miniprotocol.local_tx_monitor.codec import (
    default_codec_local_tx_monitor,
)
from vibe.cardano.consensus.miniprotocol.local_tx_submission.codec import (
    default_codec_local_tx_submission,
)
from vibe.cardano.network.node_to_client.local_state_query import server as lsq_server
from vibe.cardano.network.node_to_client.local_state_query import type as lsq
from vibe.cardano.network.node_to_client.local_tx_monitor import server as ltm_server
from vibe.cardano.network.node_to_client.local_tx_monitor import type as ltm
from vibe.cardano.network.node_to_client.local_tx_submission import server as lts_server
from vibe.cardano.network.node_to_client.local_tx_submission import type as lts
from vibe.core.protocols.limits import DecoderFailure

pytestmark = pytest.mark.conformance  # frozen Haskell evidence: never skips

ROOT = Path(__file__).resolve().parents[5]
FROZEN = ROOT / "tests/conformance/vectors/network/n2c_bad_prefix.jsonl"
V19 = CARDANO_NODE_TO_CLIENT_VERSION_19

#: How long a peer must keep waiting to count as ``open``. Haskell closed every
#: ``closed`` row within 1 ms (``elapsed_ms``), so half a second is generous for a
#: decode failure and long enough to tell a wait from one.
OPEN_AFTER_S = 0.5

#: The client's ``MsgAcquire`` that puts LocalTxMonitor in ``StAcquired``: ``[1]``
#: (``encode``, Ouroboros/Network/Protocol/LocalTxMonitor/Codec.hs:63-66); the node
#: answered ``MsgAcquired``.
LTM_ACQUIRE = b"\x81\x01"


def _rows() -> list[dict[str, Any]]:
    return [json.loads(line) for line in FROZEN.read_text().splitlines() if line.strip()]


class Feed:
    """A channel that never ends: ``recv`` waits once the chunks are used up."""

    def __init__(self, *chunks: bytes) -> None:
        self.queue: asyncio.Queue[bytes] = asyncio.Queue()
        self.sent: list[bytes] = []
        for c in chunks:
            self.queue.put_nowait(c)

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def recv(self) -> bytes:
        return await self.queue.get()


async def _never(*_args: object) -> Any:  # pragma: no cover - a malformed head never reaches it
    raise AssertionError("a malformed head reached the server")


def _lts_peer(feed: Feed) -> Any:
    async def server() -> lts_server.LocalTxSubmissionServer:
        return lts_server.LocalTxSubmissionServer(recv_msg_submit_tx=_never, recv_msg_done=None)

    codec = default_codec_local_tx_submission(V19)
    return lts_server.local_tx_submission_server_peer(codec, feed, server())


def _ltm_peer(feed: Feed) -> Any:
    acquired = ltm_server.ServerStAcquired(
        recv_msg_next_tx=_never,
        recv_msg_has_tx=_never,
        recv_msg_get_sizes=_never,
        recv_msg_get_measures=_never,
        recv_msg_await_acquire=_never,
        recv_msg_release=_never,
    )

    async def acquire() -> ltm_server.SendMsgAcquired:
        return ltm_server.SendMsgAcquired(slot=844, next=acquired)

    async def server() -> ltm_server.ServerStIdle:
        return ltm_server.ServerStIdle(recv_msg_acquire=acquire, recv_msg_done=_never)

    codec = default_codec_local_tx_monitor(V19)
    return ltm_server.local_tx_monitor_server_peer(codec, feed, server())


def _lsq_peer(feed: Feed) -> Any:
    async def idle() -> lsq_server.ServerStIdle:
        return lsq_server.ServerStIdle(recv_msg_acquire=_never, recv_msg_done=_never)

    server = lsq_server.LocalStateQueryServer(run_local_state_query_server=idle)
    codec = default_codec_local_state_query(V19)
    return lsq_server.run_local_state_query_server_peer(server, codec, feed)


#: (protocol, state) -> the peer, the client bytes that reach the state, and the token
#: a ``DecoderFailure`` must name.
PEERS = {
    (6, "StIdle"): (_lts_peer, b"", lts.StIdle),
    (9, "StIdle"): (_ltm_peer, b"", ltm.StIdle),
    (9, "StAcquired"): (_ltm_peer, LTM_ACQUIRE, ltm.StAcquired),
    (7, "StIdle"): (_lsq_peer, b"", lsq.StIdle),
}


async def _outcome(protocol: int, state: str, sent: bytes) -> tuple[str, Feed]:
    peer, setup, token = PEERS[(protocol, state)]
    feed = Feed(*(c for c in (setup, sent) if c))
    try:
        await asyncio.wait_for(peer(feed), OPEN_AFTER_S)
    except TimeoutError:
        return "open", feed
    except DecoderFailure as e:
        assert e.state == token, (e.state, token)
        return "closed", feed
    return "returned", feed


def test_the_frozen_half_is_the_whole_case_table() -> None:
    """16 cases over the four (protocol, state) pairs, each an 11.2.4 answer."""
    rows = _rows()
    assert len(rows) == 16
    assert {(r["protocol"], r["state"]) for r in rows} == set(PEERS)
    assert all(r["outcome"] == r["expected"] for r in rows)


@pytest.mark.parametrize("row", _rows(), ids=lambda r: r["case"])
async def test_the_peer_answers_as_the_haskell_node(row: dict[str, Any]) -> None:
    got, feed = await _outcome(row["protocol"], row["state"], bytes.fromhex(row["sent_hex"]))
    assert got == row["outcome"], (
        f"{row['case']}: vibe {got}, cardano-node 11.2.4 {row['outcome']}"
    )
    # Nothing is answered to a malformed head; StAcquired's setup gets MsgAcquired only.
    want = [b"\x82\x02\x19\x03\x4c"] if row["state"] == "StAcquired" else []
    assert feed.sent == want, feed.sent
