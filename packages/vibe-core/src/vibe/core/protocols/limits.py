"""Per-state size and time limits for mini-protocol drivers.

Python counterpart of ``Ouroboros.Network.Protocol.Limits``
(vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Protocol/Limits.hs)
and of the limit failures ``Ouroboros.Network.Driver.Limits`` throws
(vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/Driver/Limits.hs).

A limit is a function of the protocol's *state token*: Haskell's
``StateToken st`` singleton, which can be finer than the state the agency map
uses (chain-sync's ``SingNext SingCanAwait`` and ``SingNext SingMustReply``
are one ``StNext`` state with two tokens). :meth:`Protocol.state_token
<vibe.core.protocols.agency.Protocol.state_token>` computes it.

The contract module ``vibe.cardano.network.mux.api`` re-exports the constants
and failures defined here, so both names refer to the same objects.
"""

from __future__ import annotations

import dataclasses
import random
from collections.abc import Callable

from vibe.core.protocols.codec import CodecError

__all__ = [
    "LARGE_BYTE_LIMIT",
    "LONG_WAIT",
    "SHORT_WAIT",
    "SMALL_BYTE_LIMIT",
    "WAIT_FOREVER",
    "DecoderFailure",
    "ExceededSizeLimit",
    "ExceededTimeLimit",
    "ProtocolLimitFailure",
    "ProtocolSizeLimits",
    "ProtocolTimeLimits",
    "ProtocolTimeLimitsWithRnd",
]

#: Haskell: ``largeByteLimit = 2500000`` (Limits.hs:105-106).
LARGE_BYTE_LIMIT: int = 2_500_000
#: Haskell: ``smallByteLimit = 0xffff`` (Limits.hs:108-109).
SMALL_BYTE_LIMIT: int = 0xFFFF
#: Haskell: ``shortWait = Just 10`` seconds (Limits.hs:111-112).
SHORT_WAIT: float | None = 10.0
#: Haskell: ``longWait = Just 60`` seconds (Limits.hs:114-115).
LONG_WAIT: float | None = 60.0
#: Haskell: ``waitForever = Nothing`` (Limits.hs:117-118).
WAIT_FOREVER: float | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class ProtocolSizeLimits:
    """Per-state byte limit on one incoming message.

    Haskell: the ``ProtocolSizeLimits`` record (Limits.hs:25-30).

    Attributes:
        size_limit_for_state: ``sizeLimitForState``: the limit, in units of
            ``data_size``, for a state token the peer has agency in.
        data_size: ``dataSize``: how much one received chunk counts for.
            Haskell's ``byteLimits`` uses the byte length
            (ouroboros-consensus ``Network/NodeToNode.hs:740-756``).
    """

    size_limit_for_state: Callable[[object], int]
    data_size: Callable[[bytes], int] = len


@dataclasses.dataclass(frozen=True, slots=True)
class ProtocolTimeLimits:
    """Per-state limit on waiting for one incoming message; ``None`` waits forever.

    Haskell: the ``ProtocolTimeLimits`` newtype (Limits.hs:32-35), in seconds.
    """

    time_limit_for_state: Callable[[object], float | None]


@dataclasses.dataclass(frozen=True, slots=True)
class ProtocolTimeLimitsWithRnd:
    """Per-state time limit drawn with a pseudorandom generator.

    Haskell: the ``ProtocolTimeLimitsWithRnd`` newtype (Limits.hs:37-40). The
    generator is threaded through the driver state (``mkDriverWithLimitsRnd``,
    Limits.hs:239-244): the call returns the limit and the generator for the
    next message. Python's :class:`random.Random` is mutable, so an
    implementation may return the generator it was given.
    """

    time_limit_for_state_with_rnd: Callable[
        [object, random.Random], tuple[float | None, random.Random]
    ]


class ProtocolLimitFailure(Exception):
    """A peer broke a size or time limit; the connection is torn down.

    Haskell: ``ProtocolLimitFailure`` (Limits.hs:42-56); ``state`` is the
    ``StateToken`` of the state the message was awaited in.
    """

    def __init__(self, state: object) -> None:
        super().__init__(state)
        self.state = state

    def __str__(self) -> str:
        # Haskell's Show instance: "ExceededSizeLimit (<protocol>) <agency> (<token>)"
        # (Limits.hs:58-78). The protocol and agency are not known here.
        return f"{type(self).__name__} ({self.state!r})"


class ExceededSizeLimit(ProtocolLimitFailure):
    """``ExceededSizeLimit (StateToken st)`` (Limits.hs:43-49).

    Thrown by ``mkDriverWithLimits`` when ``runDecoderWithLimit`` returns
    ``Left Nothing`` (Driver/Limits.hs:140, :254).
    """


class ExceededTimeLimit(ProtocolLimitFailure):
    """``ExceededTimeLimit (StateToken st)`` (Limits.hs:50-56).

    Thrown by ``mkDriverWithLimits`` when the ``timeoutFn`` around the decode
    returns ``Nothing`` (Driver/Limits.hs:141, :255).
    """


class DecoderFailure(CodecError):
    """The codec failed to decode a message awaited in ``state``.

    Haskell: ``Ouroboros.Network.Driver.Simple.DecoderFailure``
    (vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/Driver/Simple.hs:92-101),
    thrown by ``mkDriverWithLimits`` on ``Left (Just failure)``
    (Driver/Limits.hs:139). It subclasses :class:`CodecError` so callers that
    caught the runner's earlier decode errors still catch it.
    """

    def __init__(self, state: object, failure: object) -> None:
        super().__init__(f"DecoderFailure ({state!r}) {failure}")
        self.state = state
        self.failure = failure
