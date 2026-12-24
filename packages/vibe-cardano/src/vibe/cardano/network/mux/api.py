"""Multiplexer and protocol-driver contract: mini-protocol limits, channels, runner.

Contract module (M7 rework plan §2.2, owner m7.7.0). It mirrors three Haskell
APIs that every mini-protocol (N2N and N2C) is run through:

* ``Network.Mux`` / ``Network.Mux.Types`` / ``Network.Mux.Channel``: the
  per-mini-protocol description and ingress limit, the byte channel, and the
  mux handle (vendor/ouroboros-network/network-mux/src/Network/Mux*.hs).
  Implemented by m7.7.2 (egress SDU splitting, byte-counted ingress).
* ``Ouroboros.Network.Protocol.Limits``: per-state size and time limits and
  their standard values
  (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Protocol/Limits.hs).
* ``Ouroboros.Network.Driver.Limits``: the driver that runs a protocol peer
  over a channel under those limits, here :class:`ProtocolRunner`
  (vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/Driver/Limits.hs).
  Implemented by m7.7.3: ``vibe.core.protocols.runner.ProtocolRunner``, with
  the limits and failures of ``vibe.core.protocols.limits``.

The existing ``vibe.core.multiplexer`` and ``vibe.core.protocols.runner``
are the implementations being repaired onto this contract.
"""

from __future__ import annotations

import dataclasses
import enum
import random
from collections.abc import Awaitable, Callable
from typing import NewType, Protocol, TypeVar

__haskell_api__ = "Network.Mux"

__all__ = [
    "LARGE_BYTE_LIMIT",  # noqa: F822 (module __getattr__)
    "LONG_WAIT",  # noqa: F822 (module __getattr__)
    "SHORT_WAIT",  # noqa: F822 (module __getattr__)
    "SMALL_BYTE_LIMIT",  # noqa: F822 (module __getattr__)
    "WAIT_FOREVER",  # noqa: F822 (module __getattr__)
    "ByteChannel",
    "DecoderFailure",  # noqa: F822 (module __getattr__)
    "ExceededSizeLimit",  # noqa: F822 (module __getattr__)
    "ExceededTimeLimit",  # noqa: F822 (module __getattr__)
    "MiniProtocolDir",
    "MiniProtocolDirection",
    "MiniProtocolInfo",
    "MiniProtocolLimits",
    "MiniProtocolNum",
    "Mode",
    "Mux",
    "ProtocolLimitFailure",  # noqa: F822 (module __getattr__)
    "ProtocolRunner",
    "ProtocolSizeLimits",
    "ProtocolTimeLimits",
    "ProtocolTimeLimitsWithRnd",
    "StartOnDemandOrEagerly",
]

A = TypeVar("A")
St = TypeVar("St")
St_contra = TypeVar("St_contra", contravariant=True)
Msg = TypeVar("Msg")


# ---------------------------------------------------------------------------
# Network.Mux.Types
# ---------------------------------------------------------------------------

#: Mini-protocol number on the wire (a ``Word16``).
#:
#: Haskell: ``newtype MiniProtocolNum = MiniProtocolNum Word16``
#: (vendor/ouroboros-network/network-mux/src/Network/Mux/Types.hs:100-107).
MiniProtocolNum = NewType("MiniProtocolNum", int)


@dataclasses.dataclass(frozen=True, slots=True)
class MiniProtocolLimits:
    """Per-mini-protocol ingress limit.

    Haskell: ``Network.Mux.Types.MiniProtocolLimits``
    (vendor/ouroboros-network/network-mux/src/Network/Mux/Types.hs:109-117).

    Attributes:
        maximum_ingress_queue: ``maximumIngressQueue``, the most bytes that may
            be queued in the mini-protocol's ingress queue. Exceeding it is
            ``IngressQueueOverRun``, which tears down the whole mux.
    """

    maximum_ingress_queue: int


class Mode(enum.Enum):
    """Statically configured mux mode.

    Haskell: ``Network.Mux.Types.Mode`` (Types.hs:130-141).
    """

    InitiatorMode = "InitiatorMode"
    ResponderMode = "ResponderMode"
    InitiatorResponderMode = "InitiatorResponderMode"


class MiniProtocolDirection(enum.Enum):
    """A mini-protocol's direction, constrained by the mux :class:`Mode`.

    Haskell: GADT ``Network.Mux.Types.MiniProtocolDirection`` (Types.hs:172-180).
    """

    InitiatorDirectionOnly = "InitiatorDirectionOnly"
    ResponderDirectionOnly = "ResponderDirectionOnly"
    InitiatorDirection = "InitiatorDirection"
    ResponderDirection = "ResponderDirection"


class MiniProtocolDir(enum.Enum):
    """Initiator or responder side, irrespective of the mux mode.

    Haskell: ``Network.Mux.Types.MiniProtocolDir`` (Types.hs:414-415).
    """

    InitiatorDir = "InitiatorDir"
    ResponderDir = "ResponderDir"


class StartOnDemandOrEagerly(enum.Enum):
    """How a mini-protocol is started.

    ``StartEagerly`` must be used by the side that sends the first message;
    ingress for it while it is not running is ``UnexpectedIngress``.
    ``StartOnDemand`` starts it when data arrives (queued up to its
    ``maximum_ingress_queue``). ``StartOnDemandAny`` starts it when data
    arrives for any on-demand mini-protocol.

    Haskell: ``Network.Mux.Types.StartOnDemandOrEagerly`` (Types.hs:182-207).
    """

    StartEagerly = "StartEagerly"
    StartOnDemand = "StartOnDemand"
    StartOnDemandAny = "StartOnDemandAny"


@dataclasses.dataclass(frozen=True, slots=True)
class MiniProtocolInfo:
    """Static description of one mini-protocol run by a mux.

    Haskell: ``Network.Mux.Types.MiniProtocolInfo`` (Types.hs:153-170).

    Attributes:
        mini_protocol_num: ``miniProtocolNum``.
        mini_protocol_dir: ``miniProtocolDir``.
        mini_protocol_limits: ``miniProtocolLimits``.
        mini_protocol_capability: ``miniProtocolCapability``, the GHC
            capability to run on (``None``: any). Kept for parity; ignored.
        mini_protocol_start_mode: ``miniProtocolStartMode``.
    """

    mini_protocol_num: MiniProtocolNum
    mini_protocol_dir: MiniProtocolDirection
    mini_protocol_limits: MiniProtocolLimits
    mini_protocol_capability: int | None
    mini_protocol_start_mode: StartOnDemandOrEagerly


# ---------------------------------------------------------------------------
# Network.Mux.Channel / Network.Mux
# ---------------------------------------------------------------------------


class ByteChannel(Protocol):
    """A bidirectional byte channel for one mini-protocol direction.

    Haskell: ``Network.Mux.Channel.Channel`` record
    (vendor/ouroboros-network/network-mux/src/Network/Mux/Channel.hs:58-75)
    at ``type ByteChannel m = Channel m LBS.ByteString`` (Channel.hs:192).
    """

    async def send(self, data: bytes) -> None:
        """``send``: write bytes; the mux egress splits them into SDUs."""
        ...

    async def recv(self) -> bytes | None:
        """``recv``: the next chunk of ingress bytes, or ``None`` at EOF."""
        ...


class Mux(Protocol):
    """A mux handle over one bearer.

    Haskell: ``Network.Mux`` (vendor/ouroboros-network/network-mux/src/Network/Mux.hs):
    ``new`` (:142-166) registers the :class:`MiniProtocolInfo` list, ``run``
    (:244) drives the bearer, ``runMiniProtocol`` (:1048-1060) starts one
    mini-protocol, ``stop`` (:191-197) shuts the mux down.
    """

    async def run(self, bearer: object) -> None:
        """Run the mux over ``bearer`` until it stops or fails.

        Haskell: ``Network.Mux.run`` (Mux.hs:244-262). Raises the mux
        ``Error`` (``Network.Mux.Trace.Error``) on failure.
        """
        ...

    def run_mini_protocol(
        self,
        num: MiniProtocolNum,
        direction: MiniProtocolDirection,
        action: Callable[[ByteChannel], Awaitable[tuple[A, bytes | None]]],
    ) -> Awaitable[A]:
        """Start ``action`` on the mini-protocol's channel; await its result.

        ``action`` returns its result and any trailing bytes. The start mode
        is the registered :class:`MiniProtocolInfo`'s.

        Haskell: ``Network.Mux.runMiniProtocol`` (Mux.hs:1048-1060).
        """
        ...

    async def stop(self) -> None:
        """Haskell: ``Network.Mux.stop`` (Mux.hs:191-197)."""
        ...


# ---------------------------------------------------------------------------
# Ouroboros.Network.Protocol.Limits
# ---------------------------------------------------------------------------

# The constants and the limit failures are defined once, in
# ``vibe.core.protocols.limits`` (the driver raises them; m7.7.3), and
# re-exported here, lazily through the module ``__getattr__`` below (a
# contract imports only contracts at import time, plan §2.1), so both names
# are the same objects:
# ``largeByteLimit``/``smallByteLimit``/``shortWait``/``longWait``/``waitForever``
# (Limits.hs:105-118), ``ExceededSizeLimit``/``ExceededTimeLimit``
# (Limits.hs:42-56) and ``Ouroboros.Network.Driver.Simple.DecoderFailure``
# (Simple.hs:92-101).


class ProtocolSizeLimits(Protocol[St_contra]):
    """Per-state byte limit on one incoming message.

    Haskell: ``Ouroboros.Network.Protocol.Limits.ProtocolSizeLimits``
    (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Protocol/Limits.hs:25-30).
    """

    def size_limit_for_state(self, state: St_contra) -> int:
        """``sizeLimitForState``: the limit in the state the peer has agency in."""
        ...

    def data_size(self, data: bytes) -> int:
        """``dataSize``: how many bytes a chunk counts for."""
        ...


class ProtocolTimeLimits(Protocol[St_contra]):
    """Per-state time limit on waiting for the next message (``None``: forever).

    Haskell: ``Ouroboros.Network.Protocol.Limits.ProtocolTimeLimits`` (Limits.hs:32-35).
    """

    def time_limit_for_state(self, state: St_contra) -> float | None:
        """``timeLimitForState``, in seconds."""
        ...


class ProtocolTimeLimitsWithRnd(Protocol[St_contra]):
    """Per-state time limit drawn with a pseudorandom generator.

    N2N chain-sync uses this form: in ``StNext StMustReply`` an untrusted
    peer's timeout is drawn uniformly from ``minChainSyncTimeout`` 601 s to
    ``maxChainSyncTimeout`` 911 s (ChainSync/Codec.hs:56-63; the comment in
    TimeLimits.hs still says 135-269 s)
    (``Cardano.Network.Protocol.ChainSync.Codec.TimeLimits.timeLimitsChainSync``,
    vendor/ouroboros-network/cardano-diffusion/protocols/lib/Cardano/Network/Protocol/ChainSync/Codec/TimeLimits.hs).
    The generator is threaded through: the call returns the limit and the
    next generator state.

    Haskell: ``Ouroboros.Network.Protocol.Limits.ProtocolTimeLimitsWithRnd`` (Limits.hs:37-40).
    """

    def time_limit_for_state_with_rnd(
        self, state: St_contra, rnd: random.Random
    ) -> tuple[float | None, random.Random]:
        """``timeLimitForStateWithRnd``: the limit in seconds and the next generator."""
        ...


# ---------------------------------------------------------------------------
# Ouroboros.Network.Driver.Limits
# ---------------------------------------------------------------------------


class ProtocolRunner(Protocol[St, Msg]):
    """Runs one side of a typed mini-protocol over a :class:`ByteChannel`.

    The Python counterpart of a typed-protocols ``Driver`` built by
    ``driverWithLimits``: each send encodes one message; each receive decodes
    one message within the state's size and time limits, keeping trailing
    bytes for the next receive. Pipelined sends are collected in FIFO order.

    Haskell: ``Ouroboros.Network.Driver.Limits.mkDriverWithLimits``
    (vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/Driver/Limits.hs:72-141),
    ``runPeerWithLimits`` (:400-425) and ``runPipelinedPeerWithLimits`` (:497-522);
    with :class:`ProtocolTimeLimitsWithRnd` (N2N chain-sync),
    ``mkDriverWithLimitsRnd`` (:183-255), ``runPeerWithLimitsRnd`` (:460-487) and
    ``runPipelinedPeerWithLimitsRnd`` (:555-581). A missing time limit
    (``None``) never times out.
    """

    @property
    def state(self) -> St:
        """The current protocol state."""
        ...

    async def send_message(self, message: Msg) -> None:
        """``sendMessage``: encode ``message`` and send it; advance the state."""
        ...

    async def recv_message(self) -> Msg:
        """``recvMessage``: receive and decode one message in the current state.

        Raises :class:`ExceededSizeLimit`, :class:`ExceededTimeLimit` or
        :class:`DecoderFailure`, as ``mkDriverWithLimits`` throws them.
        """
        ...

    async def send_pipelined(self, message: Msg) -> None:
        """Send without waiting for the reply (typed-protocols ``YieldPipelined``)."""
        ...

    async def collect(self) -> Msg:
        """Receive the reply to the oldest outstanding pipelined send (``Collect``)."""
        ...

    @property
    def outstanding(self) -> int:
        """Number of pipelined sends not yet collected."""
        ...


_LIMITS_REEXPORTS = frozenset(
    {
        "LARGE_BYTE_LIMIT",
        "LONG_WAIT",
        "SHORT_WAIT",
        "SMALL_BYTE_LIMIT",
        "WAIT_FOREVER",
        "DecoderFailure",
        "ExceededSizeLimit",
        "ExceededTimeLimit",
        "ProtocolLimitFailure",
    }
)


def __getattr__(name: str) -> object:
    """The re-exports of ``vibe.core.protocols.limits``, imported on first use (PEP 562)."""
    if name in _LIMITS_REEXPORTS:
        from vibe.core.protocols import limits

        return getattr(limits, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
