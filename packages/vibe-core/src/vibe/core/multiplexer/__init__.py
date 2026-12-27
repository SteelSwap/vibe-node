"""vibe.core.multiplexer — Ouroboros network multiplexer.

Implements the multiplexer wire format (segment framing), the async socket
bearer, and the mux's egress and ingress as the Haskell network-mux does:
messages split at the SDU size and served round-robin from one egress queue,
ingress dispatched to byte-counted per-mini-protocol queues, and any
protocol violation failing the whole mux.

Spec source: IntersectMBO/ouroboros-network, docs/network-spec/mux.tex
Haskell ref (ouroboros-network f4bf3dd0, network-mux/src/Network/Mux/):
             Codec.hs (encodeSDU / decodeSDUHeader)
             Bearer.hs, Bearer/Socket.hs (makeSocketBearer, socketAsBearer)
             Egress.hs (muxer), Ingress.hs (demuxer), Trace.hs (Error)
             ../Mux.hs (run, muxChannel, runMiniProtocolSTM and the
             monitor's on-demand start)
"""

from vibe.core.multiplexer.bearer import (
    Bearer,
    BearerClosedError,
    BearerError,
    connect,
)
from vibe.core.multiplexer.egress import (
    BATCH_SIZE,
    EGRESS_SOFT_BUFFER_LIMIT,
    MAX_SDUS_PER_BATCH,
    SDU_SIZE,
)
from vibe.core.multiplexer.errors import (
    IngressQueueOverRun,
    InitiatorOnly,
    MuxClosedError,
    MuxError,
    ProtocolAlreadyRunning,
    SDUDecodeError,
    UnexpectedIngress,
    UnknownMiniProtocol,
)
from vibe.core.multiplexer.ingress import MiniProtocolStatus, StartMode
from vibe.core.multiplexer.mux import (
    IngressOverflowError,
    MiniProtocolChannel,
    Multiplexer,
)
from vibe.core.multiplexer.segment import (
    MAX_PAYLOAD_SIZE,
    SEGMENT_HEADER_SIZE,
    MuxSegment,
    decode_segment,
    encode_segment,
)

__all__ = [
    "BATCH_SIZE",
    "Bearer",
    "BearerClosedError",
    "BearerError",
    "EGRESS_SOFT_BUFFER_LIMIT",
    "IngressOverflowError",
    "IngressQueueOverRun",
    "InitiatorOnly",
    "MAX_PAYLOAD_SIZE",
    "MAX_SDUS_PER_BATCH",
    "MiniProtocolChannel",
    "MiniProtocolStatus",
    "Multiplexer",
    "MuxClosedError",
    "MuxError",
    "MuxSegment",
    "ProtocolAlreadyRunning",
    "SDUDecodeError",
    "SDU_SIZE",
    "SEGMENT_HEADER_SIZE",
    "StartMode",
    "UnexpectedIngress",
    "UnknownMiniProtocol",
    "connect",
    "decode_segment",
    "encode_segment",
]
