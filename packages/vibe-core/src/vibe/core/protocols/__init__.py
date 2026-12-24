"""vibe.core.protocols — Typed protocol state machine framework.

This package implements the Ouroboros typed-protocols pattern: every
miniprotocol is a state machine where exactly one peer has agency at
each state.  Messages are typed transitions between states, and the
framework enforces agency rules at runtime.

Public API
----------
Agency, PeerRole, Message, Protocol, ProtocolError
    Core abstractions from :mod:`~vibe.core.protocols.agency`.
Codec, CodecError
    Message serialization abstraction from :mod:`~vibe.core.protocols.codec`.
ProtocolRunner
    Drives a protocol state machine over a mux channel under per-state
    size and time limits, with pipelined send/collect, from
    :mod:`~vibe.core.protocols.runner` (Haskell ``Ouroboros.Network.Driver.Limits``).
ProtocolSizeLimits, ProtocolTimeLimits, ProtocolTimeLimitsWithRnd,
ExceededSizeLimit, ExceededTimeLimit, DecoderFailure
    Limits and limit failures from :mod:`~vibe.core.protocols.limits`
    (Haskell ``Ouroboros.Network.Protocol.Limits``).
CborItemScanner
    Structural CBOR message framing from :mod:`~vibe.core.protocols.cbor_framing`.
"""

from .agency import Agency, Message, PeerRole, Protocol, ProtocolError
from .cbor_framing import CborFramingError, CborItemScanner
from .codec import Codec, CodecError
from .limits import (
    DecoderFailure,
    ExceededSizeLimit,
    ExceededTimeLimit,
    ProtocolLimitFailure,
    ProtocolSizeLimits,
    ProtocolTimeLimits,
    ProtocolTimeLimitsWithRnd,
)
from .runner import ProtocolRunner

__all__ = [
    "Agency",
    "CborFramingError",
    "CborItemScanner",
    "Codec",
    "CodecError",
    "DecoderFailure",
    "ExceededSizeLimit",
    "ExceededTimeLimit",
    "Message",
    "PeerRole",
    "Protocol",
    "ProtocolError",
    "ProtocolLimitFailure",
    "ProtocolRunner",
    "ProtocolSizeLimits",
    "ProtocolTimeLimits",
    "ProtocolTimeLimitsWithRnd",
]
