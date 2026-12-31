"""M7.7.12c: the node's N2N client tracers (``vibe.cardano.node.n2n_trace``).

Each event of ``TraceChainSyncClientEvent``, ``TraceDecisionEvent`` and
``TraceFetchClientState`` goes through its tracer, under ``caplog``. The
tests pin what the loopback's LIVE-1 check reads from the INFO lines (the
namespace, the level, a compact JSON body with ``ranges`` as
``[[slot, hash], [slot, hash], length]`` and ``range`` as ``[[slot, hash],
[slot, hash]]``), the severities (ouroboros-consensus
``tracing/Ouroboros/Consensus/Tracing/Consensus.hs``, ``severityFor``), and
that no event raises: the tracers run on the ``NodeKernel.blockFetchLogic``
thread and on the fetch-client threads, where an exception would end the
node or the connection.
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.network.anchored_fragment import Anchor, AnchoredFragment
from vibe.cardano.network.block import NO_MAX_SLOT_NO, ORIGIN, ChainRange, Point, Tip
from vibe.cardano.network.blockfetch_client_state import (
    AcknowledgedFetchRequest,
    AddedFetchRequest,
    ClientTerminating,
    CompletedBlockFetch,
    CompletedFetchBatch,
    FetchRequest,
    PeerFetchInFlight,
    PeerFetchInFlightLimits,
    PeerFetchStatusBusy,
    RejectedFetchBatch,
    SendFetchRequest,
    StartedFetchBatch,
    TraceLabelPeer,
)
from vibe.cardano.network.blockfetch_decision import FetchDeclineAlreadyFetched
from vibe.cardano.network.blockfetch_state import PeersFetch, PeerStarvedUs
from vibe.cardano.network.chainsync_client import (
    AskedToTerminate,
    InvalidIntersection,
    TraceDownloadedHeader,
    TraceException,
    TraceFoundIntersection,
    TraceRolledBack,
    TraceTermination,
    TraceValidatedHeader,
)
from vibe.cardano.network.peer_gsv import DEFAULT_GSV
from vibe.cardano.node import n2n_trace

PEER = "192.0.2.1:3001-192.0.2.2:3001"


def _hash(n: int) -> bytes:
    return bytes([n]) * 32


class _Hdr:
    """A header with its fields: slot ``10 * n``, block ``n``."""

    def __init__(self, n: int) -> None:
        self._f = SimpleNamespace(slot=10 * n, block_no=n, hash=_hash(n))

    def get_header_fields(self) -> Any:
        return self._f


def _frag(lo: int, hi: int) -> AnchoredFragment[Any]:
    """Headers ``lo .. hi`` (inclusive), anchored at header ``lo - 1``."""
    anchor = Anchor(10 * (lo - 1), _hash(lo - 1), lo - 1)
    return AnchoredFragment.from_oldest_first(anchor, [_Hdr(n) for n in range(lo, hi + 1)])


def _p(n: int) -> list[Any]:
    """A point as the tracers write it."""
    return [10 * n, _hash(n).hex()]


INFLIGHT = PeerFetchInFlight(1, 2048, frozenset({Point(20, _hash(2))}), NO_MAX_SLOT_NO)
LIMITS = PeerFetchInFlightLimits(
    in_flight_bytes_high_watermark=4000, in_flight_bytes_low_watermark=3000
)
STATUS = PeerFetchStatusBusy()
IN_FLIGHT_KEYS = {
    "reqsInFlight",
    "bytesInFlight",
    "blocksInFlight",
    "lowWatermark",
    "highWatermark",
}


def _records(
    caplog: pytest.LogCaptureFixture, logger: str
) -> list[tuple[int, str, dict[str, Any]]]:
    """``(level, event name, JSON body)`` of every line ``logger`` wrote."""
    out = []
    for r in caplog.records:
        if r.name != logger:
            continue
        name, body = r.getMessage().split(" ", 1)
        assert r.event == name  # type: ignore[attr-defined]
        parsed = json.loads(body)
        assert json.dumps(parsed, separators=(",", ":")) == body  # compact JSON
        out.append((r.levelno, name, parsed))
    return out


# ---------------------------------------------------------------------------
# Block-fetch client: the LIVE-1 evidence at INFO
# ---------------------------------------------------------------------------


def test_added_fetch_request_is_info_with_every_range(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, n2n_trace.BLOCK_FETCH_CLIENT_LOGGER)
    request = FetchRequest((_frag(2, 4), _frag(7, 7)))
    n2n_trace.client_state_tracer(
        TraceLabelPeer(PEER, AddedFetchRequest(request, INFLIGHT, LIMITS, STATUS))
    )
    [(level, name, body)] = _records(caplog, n2n_trace.BLOCK_FETCH_CLIENT_LOGGER)
    assert level == logging.INFO
    assert name == "BlockFetch.Client.AddedFetchRequest"
    assert body["peer"] == PEER
    assert body["ranges"] == [[_p(2), _p(4), 3], [_p(7), _p(7), 1]]
    assert set(body) == {"peer", "ranges", *IN_FLIGHT_KEYS}
    assert body["reqsInFlight"] == 1 and body["bytesInFlight"] == 2048
    assert body["blocksInFlight"] == 1
    assert body["lowWatermark"] == 3000 and body["highWatermark"] == 4000


@pytest.mark.parametrize("event", [CompletedFetchBatch, RejectedFetchBatch])
def test_fetch_batch_ends_are_info_with_their_range(
    caplog: pytest.LogCaptureFixture, event: type
) -> None:
    caplog.set_level(logging.INFO, n2n_trace.BLOCK_FETCH_CLIENT_LOGGER)
    rng = ChainRange(Point(20, _hash(2)), Point(40, _hash(4)))
    n2n_trace.client_state_tracer(TraceLabelPeer(PEER, event(rng, INFLIGHT, LIMITS, STATUS)))
    [(level, name, body)] = _records(caplog, n2n_trace.BLOCK_FETCH_CLIENT_LOGGER)
    assert level == logging.INFO
    assert name == f"BlockFetch.Client.{event.__name__}"
    assert body["peer"] == PEER and body["range"] == [_p(2), _p(4)]
    assert set(body) == {"peer", "range", *IN_FLIGHT_KEYS}


def test_client_terminating_is_info(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, n2n_trace.BLOCK_FETCH_CLIENT_LOGGER)
    n2n_trace.client_state_tracer(TraceLabelPeer(PEER, ClientTerminating(2)))
    assert _records(caplog, n2n_trace.BLOCK_FETCH_CLIENT_LOGGER) == [
        (logging.INFO, "BlockFetch.Client.ClientTerminating", {"peer": PEER, "outstanding": 2})
    ]


def _debug_client_events() -> list[Any]:
    rng = ChainRange(Point(20, _hash(2)), Point(40, _hash(4)))
    return [
        AcknowledgedFetchRequest(FetchRequest((_frag(2, 4),))),
        SendFetchRequest(_frag(2, 4), DEFAULT_GSV),
        StartedFetchBatch(rng, INFLIGHT, LIMITS, STATUS),
        CompletedBlockFetch(Point(20, _hash(2)), INFLIGHT, LIMITS, STATUS, 0.25, 900),
    ]


def test_per_block_client_events_are_debug_only(caplog: pytest.LogCaptureFixture) -> None:
    """At INFO they write nothing; at DEBUG each writes one line with its points."""
    caplog.set_level(logging.INFO, n2n_trace.BLOCK_FETCH_CLIENT_LOGGER)
    for ev in _debug_client_events():
        n2n_trace.client_state_tracer(TraceLabelPeer(PEER, ev))
    assert _records(caplog, n2n_trace.BLOCK_FETCH_CLIENT_LOGGER) == []

    caplog.set_level(logging.DEBUG, n2n_trace.BLOCK_FETCH_CLIENT_LOGGER)
    for ev in _debug_client_events():
        n2n_trace.client_state_tracer(TraceLabelPeer(PEER, ev))
    n2n_trace.fetch_metrics_tracer(PEER, 900, 20, 1.5)
    got = {
        name: (level, body)
        for level, name, body in _records(caplog, n2n_trace.BLOCK_FETCH_CLIENT_LOGGER)
    }
    assert {level for level, _ in got.values()} == {logging.DEBUG}
    assert got["BlockFetch.Client.AcknowledgedFetchRequest"][1]["ranges"] == [[_p(2), _p(4), 3]]
    assert got["BlockFetch.Client.SendFetchRequest"][1]["range"] == [_p(2), _p(4), 3]
    assert got["BlockFetch.Client.StartedFetchBatch"][1]["range"] == [_p(2), _p(4)]
    assert got["BlockFetch.Client.CompletedBlockFetch"][1] == {
        "peer": PEER,
        "point": _p(2),
        "delay": 0.25,
        "size": 900,
    }
    assert got["BlockFetch.Client.FetchedBlock"][1] == {
        "peer": PEER,
        "size": 900,
        "slot": 20,
        "time": 1.5,
    }


def test_an_unknown_client_event_is_written_by_name(caplog: pytest.LogCaptureFixture) -> None:
    class SomethingNew:
        pass

    caplog.set_level(logging.DEBUG, n2n_trace.BLOCK_FETCH_CLIENT_LOGGER)
    n2n_trace.client_state_tracer(TraceLabelPeer(PEER, SomethingNew()))
    [(level, name, body)] = _records(caplog, n2n_trace.BLOCK_FETCH_CLIENT_LOGGER)
    assert (level, name) == (logging.DEBUG, "BlockFetch.Client.SomethingNew")
    assert body["peer"] == PEER and "SomethingNew" in body["event"]


# ---------------------------------------------------------------------------
# Block-fetch decision
# ---------------------------------------------------------------------------


def test_decision_events(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, n2n_trace.BLOCK_FETCH_DECISION_LOGGER)
    n2n_trace.decision_tracer(PeerStarvedUs(PEER))
    n2n_trace.decision_tracer(
        PeersFetch(
            (
                TraceLabelPeer(PEER, [Point(20, _hash(2)), Point(30, _hash(3))]),
                TraceLabelPeer("other", FetchDeclineAlreadyFetched()),
            )
        )
    )
    [starved, fetch] = _records(caplog, n2n_trace.BLOCK_FETCH_DECISION_LOGGER)
    assert starved == (logging.INFO, "BlockFetch.Decision.PeerStarvedUs", {"peer": PEER})
    level, name, body = fetch
    assert (level, name) == (logging.DEBUG, "BlockFetch.Decision.PeersFetch")
    assert body["decisions"][0] == {"peer": PEER, "decision": [_p(2), _p(3)]}
    assert body["decisions"][1]["peer"] == "other"
    assert "AlreadyFetched" in body["decisions"][1]["decision"]


def test_peers_fetch_is_not_written_at_info(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, n2n_trace.BLOCK_FETCH_DECISION_LOGGER)
    n2n_trace.decision_tracer(PeersFetch((TraceLabelPeer(PEER, [Point(20, _hash(2))]),)))
    assert _records(caplog, n2n_trace.BLOCK_FETCH_DECISION_LOGGER) == []


# ---------------------------------------------------------------------------
# Chain-sync client
# ---------------------------------------------------------------------------


def test_chain_sync_events(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, n2n_trace.CHAIN_SYNC_CLIENT_LOGGER)
    tip = Tip(Point(50, _hash(5)), 5)
    exc = InvalidIntersection(Point(20, _hash(2)), tip, tip)
    for ev in (
        TraceFoundIntersection(Point(20, _hash(2)), tip, Tip(ORIGIN, 0)),
        TraceRolledBack(ORIGIN),
        TraceTermination(AskedToTerminate()),
        TraceException(exc),
        TraceDownloadedHeader(_Hdr(6)),
        TraceValidatedHeader(_Hdr(6)),
    ):
        n2n_trace.chain_sync_tracer((PEER, ev))
    got = _records(caplog, n2n_trace.CHAIN_SYNC_CLIENT_LOGGER)
    assert [(level, name) for level, name, _ in got] == [
        (logging.INFO, "ChainSync.Client.FoundIntersection"),
        (logging.INFO, "ChainSync.Client.RolledBack"),
        (logging.INFO, "ChainSync.Client.Termination"),
        (logging.WARNING, "ChainSync.Client.Exception"),
        (logging.DEBUG, "ChainSync.Client.DownloadedHeader"),
        (logging.DEBUG, "ChainSync.Client.ValidatedHeader"),
    ]
    bodies = [body for _, _, body in got]
    assert bodies[0] == {
        "peer": PEER,
        "intersection": _p(2),
        "ourTip": [*_p(5), 5],
        "theirTip": [None, None, 0],
    }
    assert bodies[1] == {"peer": PEER, "tip": None}
    assert "AskedToTerminate" in bodies[2]["reason"]
    assert "InvalidIntersection" in bodies[3]["exception"]
    assert bodies[4] == {"peer": PEER, "slot": 60, "block": 6, "hash": _hash(6).hex()}
    assert bodies[5]["peer"] == PEER


def test_per_header_chain_sync_events_are_debug_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, n2n_trace.CHAIN_SYNC_CLIENT_LOGGER)
    n2n_trace.chain_sync_tracer((PEER, TraceDownloadedHeader(_Hdr(6))))
    n2n_trace.chain_sync_tracer((PEER, TraceValidatedHeader(_Hdr(6))))
    assert _records(caplog, n2n_trace.CHAIN_SYNC_CLIENT_LOGGER) == []


# ---------------------------------------------------------------------------
# Tx-submission outbound (M7.7.11b): Haskell's TxSubmission.TxOutbound at INFO
# ---------------------------------------------------------------------------


def test_tx_outbound_events_are_info(caplog: pytest.LogCaptureFixture) -> None:
    from vibe.cardano.network.chainsync_client import ControlMessage
    from vibe.cardano.network.txsubmission import outbound as ob

    caplog.set_level(logging.INFO, n2n_trace.TX_OUTBOUND_LOGGER)
    gen_txid = SimpleNamespace(tx_id=SimpleNamespace(payload=b"\xab" * 32))
    for ev in (
        ob.TraceTxSubmissionOutboundRecvMsgRequestTxs((gen_txid, 7)),
        ob.TraceTxSubmissionOutboundSendMsgReplyTxs(("tx-a", "tx-b")),
        ob.TraceControlMessage(ControlMessage.TERMINATE),
    ):
        n2n_trace.tx_outbound_tracer((PEER, ev))
    assert _records(caplog, n2n_trace.TX_OUTBOUND_LOGGER) == [
        (
            logging.INFO,
            "TxSubmission.TxOutbound.RecvMsgRequest",
            {"peer": PEER, "txIds": ["ab" * 32, "7"]},
        ),
        (logging.INFO, "TxSubmission.TxOutbound.SendMsgReply", {"peer": PEER, "txs": 2}),
        (
            logging.INFO,
            "TxSubmission.TxOutbound.ControlMessage",
            {"peer": PEER, "kind": "TraceControlMessageTerminate"},
        ),
    ]
