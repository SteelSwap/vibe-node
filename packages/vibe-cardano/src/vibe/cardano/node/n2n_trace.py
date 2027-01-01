"""The node's N2N client tracers: chain-sync, the fetch decision, the fetch clients, tx-submission.

The node hands these to the client apps (:func:`vibe.cardano.node.n2n_apps.mk_initiator_apps`)
and to the ``NodeKernel.blockFetchLogic`` thread
(:func:`vibe.cardano.node.kernel_fetch.start_block_fetch_logic`). Each logs
one line per event, under the namespace the Haskell node traces it at
(``mkCardanoTracer`` in cardano-node
``cardano-node/src/Cardano/Node/Tracing/Documentation.hs``):
``ChainSync.Client.<event>``, ``BlockFetch.Decision.<event>``,
``BlockFetch.Client.<event>`` and ``TxSubmission.TxOutbound.<event>``, then a
compact JSON body. Points are
``[slot, hash hex]``, ``null`` for genesis; peers are the ``ConnectionId``
(``local-remote``) the registries key them by.

Levels follow Haskell's severities (ouroboros-consensus
``tracing/Ouroboros/Consensus/Tracing/Consensus.hs``: ``severityFor`` of the
chain-sync client events, :409-440; of the decision events, :704-706; of the
fetch-client events, :822-830), with Haskell's ``Notice`` as ``INFO``. Three
groups that Haskell traces at ``Info`` are ``DEBUG`` here, because they are
one line per header or per block during a sync: ``DownloadedHeader``, and
``AcknowledgedFetchRequest``, ``SendFetchRequest``, ``StartedFetchBatch`` and
``CompletedBlockFetch``. So ``INFO`` keeps, per peer, the fetch requests the
decision adds (``AddedFetchRequest``, with every range it asks for) and how
each batch ended (``CompletedFetchBatch``, ``RejectedFetchBatch``): the
evidence that a block is requested from one peer at a time and that a
refused range goes to another peer. ``PeersFetch``, the decision of every
loop iteration, is ``DEBUG`` as in Haskell. The fetch metrics
(``reportFetch`` of ``ReportPeerMetrics``) are ``DEBUG``. The tx-submission
outbound's three events are ``Info`` in Haskell (ouroboros-network
``tracing/Ouroboros/Network/Tracing/TxSubmission/Outbound.hs:34-47``) and
``INFO`` here: one line per request the peer makes, with the txids (as
Haskell's detailed form) and the number of transactions sent, not their bytes.

vibe-only in form (the Haskell node writes its own JSON objects through
trace-dispatcher); gap entry "the node's N2N client traces are vibe's log
lines", ``docs/specs/gaps/networking.md``.

Implementation module (no contract marker).
"""

from __future__ import annotations

import json
import logging
from typing import Any

from vibe.cardano.network.anchored_fragment import AnchoredFragment
from vibe.cardano.network.block import ChainRange, Origin, Tip
from vibe.cardano.network.blockfetch_client_state import (
    AcknowledgedFetchRequest,
    AddedFetchRequest,
    ClientTerminating,
    CompletedBlockFetch,
    CompletedFetchBatch,
    RejectedFetchBatch,
    SendFetchRequest,
    StartedFetchBatch,
    TraceLabelPeer,
)
from vibe.cardano.network.blockfetch_state import PeersFetch, PeerStarvedUs
from vibe.cardano.network.chainsync_client import (
    TraceDownloadedHeader,
    TraceException,
    TraceFoundIntersection,
    TraceRolledBack,
    TraceTermination,
)
from vibe.cardano.network.txsubmission.outbound import (
    TraceControlMessage,
    TraceTxSubmissionOutboundRecvMsgRequestTxs,
    TraceTxSubmissionOutboundSendMsgReplyTxs,
)

__all__ = [
    "BLOCK_FETCH_CLIENT_LOGGER",
    "BLOCK_FETCH_DECISION_LOGGER",
    "CHAIN_SYNC_CLIENT_LOGGER",
    "TX_OUTBOUND_LOGGER",
    "chain_sync_tracer",
    "client_state_tracer",
    "decision_tracer",
    "fetch_metrics_tracer",
    "tx_outbound_tracer",
]

CHAIN_SYNC_CLIENT_LOGGER = "vibe.cardano.node.n2n_trace.chain_sync_client"
BLOCK_FETCH_DECISION_LOGGER = "vibe.cardano.node.n2n_trace.block_fetch_decision"
BLOCK_FETCH_CLIENT_LOGGER = "vibe.cardano.node.n2n_trace.block_fetch_client"
TX_OUTBOUND_LOGGER = "vibe.cardano.node.n2n_trace.tx_outbound"

_cs_logger = logging.getLogger(CHAIN_SYNC_CLIENT_LOGGER)
_decision_logger = logging.getLogger(BLOCK_FETCH_DECISION_LOGGER)
_client_logger = logging.getLogger(BLOCK_FETCH_CLIENT_LOGGER)
_tx_outbound_logger = logging.getLogger(TX_OUTBOUND_LOGGER)


def _point(p: Any) -> list[Any] | None:
    """``[slot, hash hex]`` of a point, ``None`` for genesis."""
    if p is None or isinstance(p, Origin):
        return None
    return [p.slot, p.hash.hex()]


def _tip(t: Tip) -> list[Any]:
    """``[slot, hash hex, block number]``; ``[null, null, 0]`` for ``TipGenesis``."""
    p = _point(t.point)
    return [None, None, t.block_number] if p is None else [*p, t.block_number]


def _range(r: ChainRange[Any]) -> list[Any]:
    return [_point(r.lower), _point(r.upper)]


def _fragment_range(f: AnchoredFragment[Any]) -> list[Any]:
    """The range a fragment of a fetch request asks for: its oldest and newest point, and its length."""
    return [_point(f.last_point()), _point(f.head_point()), f.length()]


def _emit(logger: logging.Logger, level: int, name: str, body: dict[str, Any]) -> None:
    if logger.isEnabledFor(level):
        logger.log(
            level,
            "%s %s",
            name,
            json.dumps(body, separators=(",", ":"), default=str),
            extra={"event": name},
        )


def chain_sync_tracer(labelled: object) -> None:
    """``chainSyncClientTracer``: a ``TraceLabelPeer peer TraceChainSyncClientEvent``.

    ``labelled`` is ``(peer, event)``, as the chain-sync app labels its
    client's events. ``FoundIntersection``, ``RolledBack`` and
    ``Termination`` are ``INFO``, ``Exception`` is ``WARNING``, the rest
    ``DEBUG``.
    """
    peer, ev = labelled  # type: ignore[misc]
    label = str(peer)
    if isinstance(ev, TraceFoundIntersection):
        _emit(
            _cs_logger,
            logging.INFO,
            "ChainSync.Client.FoundIntersection",
            {
                "peer": label,
                "intersection": _point(ev.intersection),
                "ourTip": _tip(ev.our_tip),
                "theirTip": _tip(ev.their_tip),
            },
        )
    elif isinstance(ev, TraceRolledBack):
        _emit(
            _cs_logger,
            logging.INFO,
            "ChainSync.Client.RolledBack",
            {"peer": label, "tip": _point(ev.point)},
        )
    elif isinstance(ev, TraceTermination):
        _emit(
            _cs_logger,
            logging.INFO,
            "ChainSync.Client.Termination",
            {"peer": label, "reason": repr(ev.result)},
        )
    elif isinstance(ev, TraceException):
        _emit(
            _cs_logger,
            logging.WARNING,
            "ChainSync.Client.Exception",
            {"peer": label, "exception": repr(ev.exception)},
        )
    elif isinstance(ev, TraceDownloadedHeader):
        if _cs_logger.isEnabledFor(logging.DEBUG):
            f = ev.header.get_header_fields()
            _emit(
                _cs_logger,
                logging.DEBUG,
                "ChainSync.Client.DownloadedHeader",
                {"peer": label, "slot": f.slot, "block": f.block_no, "hash": f.hash.hex()},
            )
    elif _cs_logger.isEnabledFor(logging.DEBUG):
        _emit(
            _cs_logger,
            logging.DEBUG,
            f"ChainSync.Client.{type(ev).__name__.removeprefix('Trace')}",
            {"peer": label, "event": repr(ev)},
        )


def decision_tracer(ev: object) -> None:
    """``blockFetchDecisionTracer``: ``PeersFetch`` is ``DEBUG``, ``PeerStarvedUs`` is ``INFO``."""
    if isinstance(ev, PeerStarvedUs):
        _emit(
            _decision_logger,
            logging.INFO,
            "BlockFetch.Decision.PeerStarvedUs",
            {"peer": str(ev.peer)},
        )
    elif isinstance(ev, PeersFetch):
        if _decision_logger.isEnabledFor(logging.DEBUG):
            _emit(
                _decision_logger,
                logging.DEBUG,
                "BlockFetch.Decision.PeersFetch",
                {
                    "decisions": [
                        {
                            "peer": str(d.peer),
                            "decision": (
                                [_point(p) for p in d.event]
                                if isinstance(d.event, list)
                                else repr(d.event)
                            ),
                        }
                        for d in ev.decisions
                    ]
                },
            )


def _in_flight(ev: Any) -> dict[str, Any]:
    return {
        "reqsInFlight": ev.inflight.reqs_in_flight,
        "bytesInFlight": ev.inflight.bytes_in_flight,
        "blocksInFlight": len(ev.inflight.blocks_in_flight),
        "lowWatermark": ev.limits.in_flight_bytes_low_watermark,
        "highWatermark": ev.limits.in_flight_bytes_high_watermark,
    }


def client_state_tracer(labelled: TraceLabelPeer[Any, Any]) -> None:
    """``blockFetchClientTracer``: a ``TraceLabelPeer peer (TraceFetchClientState header)``.

    ``AddedFetchRequest`` (each fragment as ``[oldest, newest, length]``),
    ``CompletedFetchBatch``, ``RejectedFetchBatch`` and ``ClientTerminating``
    are ``INFO``; the rest ``DEBUG``.
    """
    peer, ev = str(labelled.peer), labelled.event
    if isinstance(ev, AddedFetchRequest):
        _emit(
            _client_logger,
            logging.INFO,
            "BlockFetch.Client.AddedFetchRequest",
            {
                "peer": peer,
                "ranges": [_fragment_range(f) for f in ev.request.fragments],
                **_in_flight(ev),
            },
        )
    elif isinstance(ev, CompletedFetchBatch | RejectedFetchBatch):
        _emit(
            _client_logger,
            logging.INFO,
            f"BlockFetch.Client.{type(ev).__name__}",
            {"peer": peer, "range": _range(ev.range), **_in_flight(ev)},
        )
    elif isinstance(ev, ClientTerminating):
        _emit(
            _client_logger,
            logging.INFO,
            "BlockFetch.Client.ClientTerminating",
            {"peer": peer, "outstanding": ev.outstanding},
        )
    elif not _client_logger.isEnabledFor(logging.DEBUG):
        return
    elif isinstance(ev, CompletedBlockFetch):
        _emit(
            _client_logger,
            logging.DEBUG,
            "BlockFetch.Client.CompletedBlockFetch",
            {"peer": peer, "point": _point(ev.point), "delay": ev.delay, "size": ev.size},
        )
    elif isinstance(ev, StartedFetchBatch):
        _emit(
            _client_logger,
            logging.DEBUG,
            "BlockFetch.Client.StartedFetchBatch",
            {"peer": peer, "range": _range(ev.range), **_in_flight(ev)},
        )
    elif isinstance(ev, SendFetchRequest):
        _emit(
            _client_logger,
            logging.DEBUG,
            "BlockFetch.Client.SendFetchRequest",
            {"peer": peer, "range": _fragment_range(ev.fragment)},
        )
    elif isinstance(ev, AcknowledgedFetchRequest):
        _emit(
            _client_logger,
            logging.DEBUG,
            "BlockFetch.Client.AcknowledgedFetchRequest",
            {"peer": peer, "ranges": [_fragment_range(f) for f in ev.request.fragments]},
        )
    else:
        _emit(
            _client_logger,
            logging.DEBUG,
            f"BlockFetch.Client.{type(ev).__name__}",
            {"peer": peer, "event": repr(ev)},
        )


def fetch_metrics_tracer(peer: Any, size: int, slot: int, t: float) -> None:
    """``reportFetch`` of ``ReportPeerMetrics``: one fetched block (``DEBUG``)."""
    _emit(
        _client_logger,
        logging.DEBUG,
        "BlockFetch.Client.FetchedBlock",
        {"peer": str(peer), "size": size, "slot": slot, "time": t},
    )


def _txid(txid: Any) -> str:
    """A ``GenTxId`` as its hash in hex (``tx_id``, a ``TransactionId`` over its ``payload``), else its ``repr``."""
    raw = getattr(txid, "tx_id", txid)
    raw = getattr(raw, "payload", raw)
    return raw.hex() if isinstance(raw, bytes | bytearray) else repr(txid)


def tx_outbound_tracer(labelled: object) -> None:
    """``txOutboundTracer``: a ``TraceLabelPeer peer (TraceTxSubmissionOutbound txid tx)`` (``INFO``).

    ``labelled`` is ``(peer, event)``, as the tx-submission app labels its
    client's events. Namespaces ``TxSubmission.TxOutbound.RecvMsgRequest``,
    ``.SendMsgReply`` and ``.ControlMessage`` (ouroboros-network
    ``tracing/Ouroboros/Network/Tracing/TxSubmission/Outbound.hs:35-49``, the
    ``MetaTrace`` instance). The fields are vibe's: the peer, the hex txids and
    the number of transactions sent.
    """
    peer, ev = labelled  # type: ignore[misc]
    label = str(peer)
    if isinstance(ev, TraceTxSubmissionOutboundRecvMsgRequestTxs):
        _emit(
            _tx_outbound_logger,
            logging.INFO,
            "TxSubmission.TxOutbound.RecvMsgRequest",
            {"peer": label, "txIds": [_txid(t) for t in ev.txids]},
        )
    elif isinstance(ev, TraceTxSubmissionOutboundSendMsgReplyTxs):
        _emit(
            _tx_outbound_logger,
            logging.INFO,
            "TxSubmission.TxOutbound.SendMsgReply",
            {"peer": label, "txs": len(ev.txs)},
        )
    elif isinstance(ev, TraceControlMessage):
        _emit(
            _tx_outbound_logger,
            logging.INFO,
            "TxSubmission.TxOutbound.ControlMessage",
            {"peer": label, "kind": f"TraceControlMessage{ev.control_message.value}"},
        )
    else:
        _emit(
            _tx_outbound_logger,
            logging.DEBUG,
            f"TxSubmission.TxOutbound.{type(ev).__name__}",
            {"peer": label, "event": repr(ev)},
        )
