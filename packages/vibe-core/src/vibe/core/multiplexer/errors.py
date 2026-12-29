"""Mux errors: the constructors of Haskell's ``Network.Mux.Trace.Error``.

Haskell: ``data Error`` (ouroboros-network f4bf3dd0,
vendor/ouroboros-network/network-mux/src/Network/Mux/Trace.hs:57-91). The
demuxer throws ``UnknownMiniProtocol``, ``InitiatorOnly``,
``UnexpectedIngress`` and ``IngressQueueOverRun`` (Ingress.hs:130-161), the
bearer throws ``SDUDecodeError`` (Codec.hs:70-83), and any of them fails the
whole mux (``DemuxerException``, Mux.hs:637-660). ``ProtocolAlreadyRunning``
is the ``RuntimeError`` constructor (Types.hs:540-543) that
``runMiniProtocolSTM`` throws for a mini-protocol that is not idle
(Mux.hs:962-965).

A direction is carried as ``is_initiator`` (``True`` for ``InitiatorDir``),
the convention the rest of :mod:`vibe.core.multiplexer` uses.
"""

from __future__ import annotations

__all__ = [
    "IngressQueueOverRun",
    "InitiatorOnly",
    "MuxClosedError",
    "MuxError",
    "MuxShutdown",
    "ProtocolAlreadyRunning",
    "SDUDecodeError",
    "UnexpectedIngress",
    "UnknownMiniProtocol",
]


def _dir(is_initiator: bool) -> str:
    return "InitiatorDir" if is_initiator else "ResponderDir"


class MuxError(Exception):
    """Base of the mux errors (Haskell: ``Network.Mux.Trace.Error``)."""


class MuxClosedError(MuxError):
    """A channel or the mux is used after it was shut down.

    Haskell: the closest constructor is ``Shutdown`` (Trace.hs:84-86), which
    ``runMiniProtocol`` returns once the mux is stopping, stopped or failed.
    """


class MuxShutdown(MuxClosedError):
    """A mini-protocol run the mux ended before it completed.

    Haskell: ``Shutdown (Maybe SomeException) Status`` (Trace.hs:84), the
    ``Left`` that ``runMiniProtocol``'s completion action returns when the
    mux is stopping, stopped or failed and the run's completion variable is
    empty (``completionAction``, Mux.hs:992-1003). ``cause`` is the mux's
    failure, or ``None`` when it stopped.
    """

    def __init__(self, cause: BaseException | None = None) -> None:
        self.cause = cause
        if cause is None:
            super().__init__("mux shutdown error")
        else:
            super().__init__(f"mux shutdown error ({cause!r})")


class UnknownMiniProtocol(MuxError):
    """An SDU for a mini-protocol number the mux does not run.

    Haskell: ``UnknownMiniProtocol MiniProtocolNum`` (Trace.hs:60), thrown by
    the demuxer when ``lookupMiniProtocol`` finds nothing (Ingress.hs:130).
    """

    def __init__(self, num: int) -> None:
        self.num = num
        super().__init__(f"unknown mini-protocol {num}")


class InitiatorOnly(MuxError):
    """An SDU for a direction of a known mini-protocol the mux does not run.

    Haskell: ``InitiatorOnly MiniProtocolNum`` (Trace.hs:67-69), thrown for a
    ``MiniProtocolDirUnused`` slot (Ingress.hs:131-132).
    """

    def __init__(self, num: int) -> None:
        self.num = num
        super().__init__(f"received data on initiator only protocol {num}")


class UnexpectedIngress(MuxError):
    """Data for an eagerly started mini-protocol that is not running.

    Haskell: ``UnexpectedIngress MiniProtocolNum MiniProtocolDir``
    (Trace.hs:70-73); the direction is the local one (Ingress.hs:142-143).
    """

    def __init__(self, num: int, is_initiator: bool) -> None:
        self.num = num
        self.is_initiator = is_initiator
        super().__init__(
            f"unexpected ingress for eager mini-protocol {num} {_dir(is_initiator)} "
            "(data received while idle or left unread at exit)"
        )


class IngressQueueOverRun(MuxError):
    """An SDU that would take an ingress queue past ``maximumIngressQueue``.

    Haskell: ``IngressQueueOverRun MiniProtocolNum MiniProtocolDir``
    (Trace.hs:64-66), thrown with the SDU's own (wire) direction
    (Ingress.hs:160-161). The count includes each SDU's 8-byte header.
    """

    def __init__(self, num: int, is_initiator: bool) -> None:
        self.num = num
        self.is_initiator = is_initiator
        super().__init__(f"ingress queue overrun for {num} {_dir(is_initiator)}")


class ProtocolAlreadyRunning(MuxError):
    """A start of a mini-protocol direction that is not ``StatusIdle``.

    Haskell: ``ProtocolAlreadyRunning MiniProtocolNum MiniProtocolDir
    MiniProtocolStatus`` (Types.hs:540-543), thrown by ``runMiniProtocolSTM``
    (Mux.hs:962-965) when the status is anything but ``StatusIdle``: running,
    waiting for an on-demand start, or killed. ``status`` is a
    :class:`~vibe.core.multiplexer.ingress.MiniProtocolStatus`.
    """

    def __init__(self, num: int, is_initiator: bool, status: object) -> None:
        self.num = num
        self.is_initiator = is_initiator
        self.status = status
        label = getattr(status, "value", status)
        super().__init__(f"mini-protocol {num} {_dir(is_initiator)} already running ({label})")


class SDUDecodeError(MuxError, ValueError):
    """An SDU header that does not decode.

    Haskell: ``SDUDecodeError String`` (Trace.hs:77), returned by
    ``decodeSDUHeader`` for fewer than 8 bytes ("not enough bytes") or a zero
    payload length ("short SDU") (Codec.hs:70-83). It is also a
    :class:`ValueError`, which ``decode_segment`` raised before.
    """
