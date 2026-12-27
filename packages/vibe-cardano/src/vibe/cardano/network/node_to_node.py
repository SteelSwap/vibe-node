"""The node-to-node protocol set of one connection, with Haskell's ingress budgets.

Port of ``Cardano.Network.NodeToNode`` (ouroboros-network f4bf3dd0,
``cardano-diffusion/lib/Cardano/Network/NodeToNode.hs``) and of the
direction logic of ``mkMiniProtocolInfo`` (``ouroboros-network/framework/
lib/Ouroboros/Network/Mux.hs:288-327``):

* :class:`MiniProtocolParameters` and :data:`DEFAULT_MINI_PROTOCOL_PARAMETERS`
  are ``MiniProtocolParameters``/``defaultMiniProtocolParameters``
  (NodeToNode.hs:160-231). The Haskell node runs with the defaults:
  ``stdLowLevelRunNodeArgsIO`` sets ``miniProtocolParameters =
  defaultMiniProtocolParameters`` (ouroboros-consensus 88ae3dbc,
  ``Ouroboros/Consensus/Node.hs:980``) and cardano-node does not override it.
* :func:`node_to_node_protocols` is ``nodeToNodeProtocols``
  (NodeToNode.hs:250-335): the protocols a connection runs, chosen from the
  version data the handshake agreed. Peer sharing (protocol 10) is in the set
  only when the agreed ``peerSharing`` is ``PeerSharingEnabled``; the Peras
  protocols only when ``perasSupport`` is ``PerasSupported``.
* :func:`chain_sync_protocol_limits` and the other ``*_protocol_limits`` are
  the ``*ProtocolLimits`` budgets (NodeToNode.hs:357-538), built from
  :func:`framed_size` and :func:`ingress_limit_with_margin` (:337-355).
* :func:`register_node_to_node_protocols` registers the set on a vibe
  :class:`~vibe.core.multiplexer.Multiplexer` after the handshake, the way
  the connection handler builds the mux from ``mkMiniProtocolInfos`` of the
  negotiated bundle (``ConnectionHandler.hs:380-385`` outbound, ``:455-458``
  inbound): each direction with its own ``maximumIngressQueue``. A number
  that is not in the set is ``UnknownMiniProtocol``, an unregistered
  direction of a registered number ``InitiatorOnly``, and a queue past its
  budget ``IngressQueueOverRun`` (network-mux ``Ingress.hs:126-161``).

The responders start by ``miniProtocolStart``: each responder run awaits
:meth:`~vibe.core.multiplexer.MiniProtocolChannel.start` (the mux's
``runMiniProtocolSTM`` and on-demand start, network-mux ``Mux.hs:930-990``,
``581-606``, ``747-770``) before it runs, so chain-sync, block-fetch,
tx-submission and peer sharing start on their first SDU and keep-alive
(``StartOnDemandAny``) on its own or with any of them
(:func:`vibe.cardano.node.miniprotocol_bundle.launch_responder_bundle`).

Not ported: the ``TemperatureBundle`` start and stop of hot, warm and
established initiators (vibe-node has no peer-selection governor, NET-15),
and the initiators' ``StartEagerly`` mode: vibe's initiator runs do not
start through ``MiniProtocolChannel.start``, so an eagerly started initiator
would fail on its first reply. Initiators are registered ``StartOnDemand``,
which queues ingress the same way.
"""

from __future__ import annotations

import dataclasses
import enum
from collections.abc import Sequence

from vibe.core.multiplexer import MiniProtocolChannel, Multiplexer, StartMode
from vibe.core.multiplexer.segment import SEGMENT_HEADER_SIZE
from vibe.core.protocols.limits import SMALL_BYTE_LIMIT

__haskell_module__ = "Cardano.Network.NodeToNode"

__all__ = [
    "BLOCK_FETCH_MINI_PROTOCOL_NUM",
    "CHAIN_SYNC_MINI_PROTOCOL_NUM",
    "DEFAULT_MINI_PROTOCOL_PARAMETERS",
    "KEEP_ALIVE_MINI_PROTOCOL_NUM",
    "MAX_TX_SIZE",
    "PEER_SHARING_MINI_PROTOCOL_NUM",
    "PERAS_CERT_DIFFUSION_MINI_PROTOCOL_NUM",
    "PERAS_VOTE_DIFFUSION_MINI_PROTOCOL_NUM",
    "TX_SUBMISSION_MINI_PROTOCOL_NUM",
    "DirectionalLimits",
    "MiniProtocolParameters",
    "N2NMiniProtocol",
    "Temperature",
    "add_safety_margin",
    "block_fetch_protocol_limits",
    "chain_sync_protocol_limits",
    "framed_size",
    "ingress_limit_with_margin",
    "keep_alive_protocol_limits",
    "node_to_node_protocols",
    "peer_sharing_protocol_limits",
    "peras_cert_diffusion_protocol_limits",
    "peras_vote_diffusion_protocol_limits",
    "register_node_to_node_protocols",
    "symmetric_limits",
    "tx_submission_protocol_limits",
]

# ---------------------------------------------------------------------------
# Protocol numbers (NodeToNode.hs:540-560)
# ---------------------------------------------------------------------------

#: ``chainSyncMiniProtocolNum = MiniProtocolNum 2`` (NodeToNode.hs:542).
CHAIN_SYNC_MINI_PROTOCOL_NUM = 2
#: ``blockFetchMiniProtocolNum = MiniProtocolNum 3`` (NodeToNode.hs:545).
BLOCK_FETCH_MINI_PROTOCOL_NUM = 3
#: ``txSubmissionMiniProtocolNum = MiniProtocolNum 4`` (NodeToNode.hs:548).
TX_SUBMISSION_MINI_PROTOCOL_NUM = 4
#: ``keepAliveMiniProtocolNum = MiniProtocolNum 8`` (NodeToNode.hs:551).
KEEP_ALIVE_MINI_PROTOCOL_NUM = 8
#: ``peerSharingMiniProtocolNum = MiniProtocolNum 10`` (NodeToNode.hs:554).
PEER_SHARING_MINI_PROTOCOL_NUM = 10
#: ``perasCertDiffusionMiniProtocolNum = MiniProtocolNum 16`` (NodeToNode.hs:557).
PERAS_CERT_DIFFUSION_MINI_PROTOCOL_NUM = 16
#: ``perasVoteDiffusionMiniProtocolNum = MiniProtocolNum 17`` (NodeToNode.hs:560).
PERAS_VOTE_DIFFUSION_MINI_PROTOCOL_NUM = 17

#: ``max_TX_SIZE = 65_540`` (ouroboros-network
#: ``lib/Ouroboros/Network/TxSubmission/Inbound/V2/Policy.hs:27``).
MAX_TX_SIZE = 65_540

#: The node-to-node socket bearer's SDU payload size, as ``framedSize``
#: hard-codes it (NodeToNode.hs:346-352).
_N2N_SDU_PAYLOAD = 12_288

#: ``maxBound :: Int`` on the 64-bit platforms the Haskell node runs on.
_MAX_INT = 2**63 - 1


# ---------------------------------------------------------------------------
# MiniProtocolParameters (NodeToNode.hs:160-231)
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True, slots=True)
class MiniProtocolParameters:
    """``MiniProtocolParameters`` (NodeToNode.hs:160-216).

    ``max_unacknowledged_tx_ids`` is the one field of ``txDecisionPolicy``
    (``TxDecisionPolicy``) the budgets read.
    """

    chain_sync_pipelining_high_mark: int
    chain_sync_pipelining_low_mark: int
    block_fetch_pipelining_max: int
    max_unacknowledged_tx_ids: int
    peras_cert_diffusion_max_objects_unacknowledged: int
    peras_vote_diffusion_max_objects_unacknowledged: int

    def replace(self, **changes: int) -> MiniProtocolParameters:
        """Haskell's record update (``defaults { field = value }``)."""
        return dataclasses.replace(self, **changes)


#: ``defaultMiniProtocolParameters`` (NodeToNode.hs:218-231), with
#: ``defaultTxDecisionPolicy``'s ``maxUnacknowledgedTxIds = 10``
#: (TxSubmission/Inbound/V2/Policy.hs:91-94).
DEFAULT_MINI_PROTOCOL_PARAMETERS = MiniProtocolParameters(
    chain_sync_pipelining_high_mark=300,
    chain_sync_pipelining_low_mark=200,
    block_fetch_pipelining_max=100,
    max_unacknowledged_tx_ids=10,
    peras_cert_diffusion_max_objects_unacknowledged=10,
    peras_vote_diffusion_max_objects_unacknowledged=50,
)


# ---------------------------------------------------------------------------
# Budgets (NodeToNode.hs:337-538)
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True, slots=True)
class DirectionalLimits:
    """``DirectionalLimits`` (framework ``Mux.hs:246-254``), in bytes.

    ``initiator`` is ``maximumIngressQueue`` of the initiator side (what the
    remote responder sends), ``responder`` that of the responder side (what
    the remote initiator sends).
    """

    initiator: int
    responder: int


def symmetric_limits(limit: int) -> DirectionalLimits:
    """``symmetricLimits`` (framework ``Mux.hs:258-263``)."""
    return DirectionalLimits(initiator=limit, responder=limit)


def _div_round_up(n: int, d: int) -> int:
    """``divRoundUp`` (NodeToNode.hs:354-355)."""
    return (n + d - 1) // d


def ingress_limit_with_margin(nbytes: int) -> int:
    """``ingressLimitWithMargin`` (NodeToNode.hs:343-345): plus 10 % (rounded
    down), capped at ``maxBound :: Int``.
    """
    return min(_MAX_INT, nbytes + nbytes // 10)


def add_safety_margin(nbytes: int) -> int:
    """``addSafetyMargin = ingressLimitWithMargin . toInteger`` (NodeToNode.hs:338-339)."""
    return ingress_limit_with_margin(nbytes)


def framed_size(payload: int) -> int:
    """``framedSize`` (NodeToNode.hs:350-352): a message sent on its own, with
    an 8-byte mux header (``msHeaderLength``, network-mux ``Types.hs:472``) per
    12,288-byte SDU.
    """
    return payload + _div_round_up(payload, _N2N_SDU_PAYLOAD) * SEGMENT_HEADER_SIZE


def chain_sync_protocol_limits(params: MiniProtocolParameters) -> DirectionalLimits:
    """``chainSyncProtocolLimits`` (NodeToNode.hs:366-381).

    Initiator: ``chainSyncPipeliningHighMark`` MsgRollForward replies of a
    1,400-byte header. Responder: one full ``MsgFindIntersect``
    (``smallByteLimit``).
    """
    return DirectionalLimits(
        initiator=ingress_limit_with_margin(
            params.chain_sync_pipelining_high_mark * framed_size(1400)
        ),
        responder=ingress_limit_with_margin(framed_size(SMALL_BYTE_LIMIT)),
    )


def block_fetch_protocol_limits(params: MiniProtocolParameters) -> DirectionalLimits:
    """``blockFetchProtocolLimits`` (NodeToNode.hs:383-405).

    Initiator: the larger of ten 2 MiB Byron blocks and
    ``blockFetchPipeliningMax`` 88 KiB blocks, each a singleton batch.
    Responder: ``MsgRequestRange``\\ s of 90 bytes, at least
    ``smallByteLimit`` of them and at least the pipeline depth.
    """
    range_size = 90

    def block_in_batch(size: int) -> int:
        # MsgStartBatch, MsgBlock and MsgBatchDone can be sent separately.
        return framed_size(2) + framed_size(size) + framed_size(2)

    range_request_count = max(
        _div_round_up(SMALL_BYTE_LIMIT, range_size), params.block_fetch_pipelining_max
    )
    return DirectionalLimits(
        initiator=ingress_limit_with_margin(
            max(
                10 * block_in_batch(2_097_154),
                params.block_fetch_pipelining_max * block_in_batch(90_112),
            )
        ),
        responder=ingress_limit_with_margin(range_request_count * framed_size(range_size)),
    )


def tx_submission_protocol_limits(params: MiniProtocolParameters) -> DirectionalLimits:
    """``txSubmissionProtocolLimits`` (NodeToNode.hs:407-495).

    Initiator (the outbound side, which the remote inbound sends requests):
    per unacknowledged txid a one-body ``MsgRequestTxs`` (48 bytes), an
    acknowledging and a replacing ``MsgRequestTxIds`` (5 bytes each), each
    framed on its own, for at least ``smallByteLimit`` of payload.
    Responder (the inbound side, which receives replies): per unacknowledged
    txid a singleton ``MsgReplyTxIds`` (48 bytes) and a ``max_TX_SIZE``
    ``MsgReplyTxs``.
    """
    request_payload_sizes = (4 + 44, 5, 5)
    request_payload_bytes_per_tx_id = sum(request_payload_sizes)
    framed_request_bytes_per_tx_id = sum(framed_size(s) for s in request_payload_sizes)
    request_window_tx_id_count = max(
        _div_round_up(SMALL_BYTE_LIMIT, request_payload_bytes_per_tx_id),
        params.max_unacknowledged_tx_ids,
    )
    id_reply_bytes = 48
    framed_reply_bytes_per_requested_tx = framed_size(id_reply_bytes) + framed_size(MAX_TX_SIZE)
    return DirectionalLimits(
        initiator=ingress_limit_with_margin(
            request_window_tx_id_count * framed_request_bytes_per_tx_id
        ),
        responder=ingress_limit_with_margin(
            params.max_unacknowledged_tx_ids * framed_reply_bytes_per_requested_tx
        ),
    )


def keep_alive_protocol_limits(params: MiniProtocolParameters) -> DirectionalLimits:
    """``keepAliveProtocolLimits`` (NodeToNode.hs:497-501): one small
    outstanding message, ``ingressLimitWithMargin (framedSize 1280)`` = 1,416
    bytes both ways.
    """
    del params
    return symmetric_limits(ingress_limit_with_margin(framed_size(1280)))


def peer_sharing_protocol_limits(params: MiniProtocolParameters) -> DirectionalLimits:
    """``peerSharingProtocolLimits`` (NodeToNode.hs:503-517): a reply in four
    1,440-byte TCP segments; a request in one segment plus the margin.
    """
    del params
    return DirectionalLimits(initiator=4 * 1440, responder=add_safety_margin(1440))


def _peras_diffusion_limits(window: int, id_size: int, object_size: int) -> DirectionalLimits:
    """``perasDiffusionLimits`` (NodeToNode.hs:531-538)."""
    return symmetric_limits(
        ingress_limit_with_margin(
            window * (framed_size(4 + id_size) + framed_size(4 + object_size))
        )
    )


def peras_cert_diffusion_protocol_limits(params: MiniProtocolParameters) -> DirectionalLimits:
    """``perasCertDiffusionProtocolLimits`` (NodeToNode.hs:519-521)."""
    return _peras_diffusion_limits(
        params.peras_cert_diffusion_max_objects_unacknowledged, 9, 20_000
    )


def peras_vote_diffusion_protocol_limits(params: MiniProtocolParameters) -> DirectionalLimits:
    """``perasVoteDiffusionProtocolLimits`` (NodeToNode.hs:523-525)."""
    return _peras_diffusion_limits(
        params.peras_vote_diffusion_max_objects_unacknowledged, 13, 1_000
    )


# ---------------------------------------------------------------------------
# nodeToNodeProtocols (NodeToNode.hs:250-335)
# ---------------------------------------------------------------------------


class Temperature(enum.Enum):
    """The ``TemperatureBundle`` slot of a protocol (``WithHot``,
    ``WithWarm``, ``WithEstablished``; NodeToNode.hs:262-335).
    """

    HOT = "hot"
    WARM = "warm"
    ESTABLISHED = "established"


@dataclasses.dataclass(frozen=True, slots=True)
class N2NMiniProtocol:
    """One ``MiniProtocol`` of the bundle, without its run callback
    (framework ``Mux.hs:270-281``).

    ``start`` is ``miniProtocolStart``, the responder's start mode.
    """

    num: int
    start: StartMode
    limits: DirectionalLimits
    temperature: Temperature


def node_to_node_protocols(
    params: MiniProtocolParameters = DEFAULT_MINI_PROTOCOL_PARAMETERS,
    *,
    peer_sharing: bool,
    peras_support: bool = False,
) -> tuple[N2NMiniProtocol, ...]:
    """``nodeToNodeProtocols`` (NodeToNode.hs:250-335), flattened in bundle order.

    Hot: chain-sync, block-fetch, tx-submission, then the Peras pair when
    ``perasSupport`` is ``PerasSupported`` (:262-307). Warm: none (:311).
    Established: keep-alive (``StartOnDemandAny``), then peer sharing when the
    agreed ``peerSharing`` is ``PeerSharingEnabled`` (:313-335).

    Args:
        params: the node's ``MiniProtocolParameters``.
        peer_sharing: the agreed ``peerSharing`` is ``PeerSharingEnabled``
            (:func:`~vibe.cardano.network.handshake_protocol.peer_sharing_enabled`).
        peras_support: the agreed ``perasSupport`` is ``PerasSupported``. It can
            only be agreed at ``NodeToNodeV_16`` with the Peras feature flag
            (``getLocalPerasSupport``, NodeToNode/Version.hs:160-165); vibe-node
            offers neither, so it is always ``False`` today.
    """
    on_demand = StartMode.ON_DEMAND
    hot = Temperature.HOT
    protocols = [
        N2NMiniProtocol(
            CHAIN_SYNC_MINI_PROTOCOL_NUM, on_demand, chain_sync_protocol_limits(params), hot
        ),
        N2NMiniProtocol(
            BLOCK_FETCH_MINI_PROTOCOL_NUM, on_demand, block_fetch_protocol_limits(params), hot
        ),
        N2NMiniProtocol(
            TX_SUBMISSION_MINI_PROTOCOL_NUM, on_demand, tx_submission_protocol_limits(params), hot
        ),
    ]
    if peras_support:
        protocols += [
            N2NMiniProtocol(
                PERAS_CERT_DIFFUSION_MINI_PROTOCOL_NUM,
                on_demand,
                peras_cert_diffusion_protocol_limits(params),
                hot,
            ),
            N2NMiniProtocol(
                PERAS_VOTE_DIFFUSION_MINI_PROTOCOL_NUM,
                on_demand,
                peras_vote_diffusion_protocol_limits(params),
                hot,
            ),
        ]
    protocols.append(
        N2NMiniProtocol(
            KEEP_ALIVE_MINI_PROTOCOL_NUM,
            StartMode.ON_DEMAND_ANY,
            keep_alive_protocol_limits(params),
            Temperature.ESTABLISHED,
        )
    )
    if peer_sharing:
        protocols.append(
            N2NMiniProtocol(
                PEER_SHARING_MINI_PROTOCOL_NUM,
                on_demand,
                peer_sharing_protocol_limits(params),
                Temperature.ESTABLISHED,
            )
        )
    return tuple(protocols)


def register_node_to_node_protocols(
    mux: Multiplexer,
    protocols: Sequence[N2NMiniProtocol],
    *,
    outbound: bool,
    duplex: bool,
) -> tuple[dict[int, MiniProtocolChannel], dict[int, MiniProtocolChannel]]:
    """Register the negotiated protocol set on ``mux``, as ``mkMiniProtocolInfo`` does.

    The directions (framework ``Mux.hs:319-327``, for the
    ``InitiatorAndResponderProtocol`` apps every node-to-node protocol of the
    Haskell node is): an outbound ``Unidirectional`` connection registers only
    ``InitiatorDirection``, an inbound one only ``ResponderDirection``, and a
    ``Duplex`` one both. ``Duplex`` is an agreed
    ``InitiatorAndResponderDiffusionMode`` (``ntnDataFlow``,
    NodeToNode.hs:606-610). The initiator side gets ``initiatorLimits``, the
    responder side ``responderLimits`` and the responder starts by
    ``miniProtocolStart`` (``Mux.hs:304-317``).

    Call it after the handshake and before the next ``await``: the Haskell
    connection handler builds the mux only from the negotiated bundle
    (``ConnectionHandler.hs:380-385``, ``:455-458``), and the remote sends
    nothing on these protocols before its own handshake end. On the
    inbound side the accept is queued by a send that does not yield, so no
    SDU can be read before the registration. On the outbound side the
    remote's responders speak only when asked, and its initiators on our
    connection start only when its governor promotes it, so nothing for these
    protocols arrives with the accept.

    Returns:
        ``(initiator_channels, responder_channels)``, keyed by protocol number.
    """
    if mux.is_initiator is not outbound:
        raise ValueError("an outbound connection's mux is the initiator's, an inbound one's not")
    init: dict[int, MiniProtocolChannel] = {}
    resp: dict[int, MiniProtocolChannel] = {}
    for p in protocols:
        if duplex:
            ich, rch = mux.add_protocol_pair(
                p.num, p.limits.initiator, responder_start_mode=p.start
            )
            # add_protocol_pair takes one limit; each direction has its own.
            rch.max_ingress_size = p.limits.responder
            init[p.num], resp[p.num] = ich, rch
        elif outbound:
            init[p.num] = mux.add_protocol(p.num, p.limits.initiator)
        else:
            resp[p.num] = mux.add_protocol(p.num, p.limits.responder, start_mode=p.start)
    return init, resp
