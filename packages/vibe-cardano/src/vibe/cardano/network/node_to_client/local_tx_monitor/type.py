"""The LocalTxMonitor protocol: states, agency, messages and the mempool snapshot types.

Haskell: ``Ouroboros.Network.Protocol.LocalTxMonitor.Type``
(vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/
Protocol/LocalTxMonitor/Type.hs), parameterised over ``txid``, ``tx`` and
``slot``.

.. code-block:: text

    StIdle --MsgAcquire--> StAcquiring --MsgAcquired--> StAcquired
    StAcquired --MsgAwaitAcquire--> StAcquiring
    StAcquired --MsgNextTx | MsgHasTx | MsgGetSizes | MsgGetMeasures--> StBusy k
    StBusy k --the matching reply--> StAcquired
    StAcquired --MsgRelease--> StIdle
    StIdle --MsgDone--> StDone

``StBusy`` is indexed by ``StBusyKind``, so ``StBusy NextTx`` and
``StBusy HasTx`` are different states, each with its own reply (Type.hs:90,
130-156). ``StAcquiring`` is a state of its own, entered from ``StIdle`` by
``MsgAcquire`` and from ``StAcquired`` by ``MsgAwaitAcquire``.
"""

from __future__ import annotations

import enum
from collections.abc import Mapping
from dataclasses import dataclass
from typing import ClassVar, Generic, NewType, TypeVar

from vibe.core.protocols.agency import Agency

__all__ = [
    "LocalTxMonitorMessage",
    "LocalTxMonitorState",
    "LocalTxMonitorVersion",
    "MeasureName",
    "MempoolMeasures",
    "MempoolSizeAndCapacity",
    "MsgAcquire",
    "MsgAcquired",
    "MsgAwaitAcquire",
    "MsgDone",
    "MsgGetMeasures",
    "MsgGetSizes",
    "MsgHasTx",
    "MsgNextTx",
    "MsgRelease",
    "MsgReplyGetMeasures",
    "MsgReplyGetSizes",
    "MsgReplyHasTx",
    "MsgReplyNextTx",
    "SizeAndCapacity",
    "StAcquired",
    "StAcquiring",
    "StBusy",
    "StBusyKind",
    "StDone",
    "StIdle",
    "State",
    "state_agency",
    "state_name",
]

TxId = TypeVar("TxId")
Tx = TypeVar("Tx")
Slot = TypeVar("Slot")
A = TypeVar("A")


class LocalTxMonitorState(enum.Enum):
    """The states other than ``StBusy``; the value is Haskell's ``Show`` of the token.

    Haskell: ``data LocalTxMonitor txid tx slot`` and ``SingLocalTxMonitor``
    (Type.hs:69-127).
    """

    StIdle = "SingIdle"
    """The client has agency: acquire a snapshot or terminate. No timeout."""
    StAcquiring = "SingAcquiring"
    """The server has agency: it is capturing the latest mempool snapshot."""
    StAcquired = "SingAcquired"
    """The client has agency: query the snapshot, re-acquire or release it."""
    StDone = "SingDone"
    """Nobody has agency: the terminal state."""


StIdle = LocalTxMonitorState.StIdle
StAcquiring = LocalTxMonitorState.StAcquiring
StAcquired = LocalTxMonitorState.StAcquired
StDone = LocalTxMonitorState.StDone


class StBusyKind(enum.Enum):
    """What the server is busy answering; the value is the ``Show`` of its singleton.

    Haskell: ``data StBusyKind`` and ``SingBusyKind`` (Type.hs:130-156).
    """

    NextTx = "SingNextTx"
    HasTx = "SingHasTx"
    GetSizes = "SingGetSizes"
    GetMeasures = "SingGetMeasures"


@dataclass(frozen=True, slots=True)
class StBusy:
    """The server has agency and must answer the request of ``kind``; there is no timeout.

    Haskell: ``StBusy :: StBusyKind -> LocalTxMonitor txid tx slot`` (Type.hs:88-90).
    """

    kind: StBusyKind

    def __str__(self) -> str:
        return f"SingBusy {self.kind.value}"


type State = LocalTxMonitorState | StBusy

_NEXT_TX = StBusy(StBusyKind.NextTx)
_HAS_TX = StBusy(StBusyKind.HasTx)
_GET_SIZES = StBusy(StBusyKind.GetSizes)
_GET_MEASURES = StBusy(StBusyKind.GetMeasures)


def state_agency(st: State) -> Agency:
    """Who may send in ``st``.

    Haskell: ``type StateAgency`` (Type.hs:285-289).
    """
    if isinstance(st, StBusy) or st is StAcquiring:
        return Agency.Server
    if st is StDone:
        return Agency.Nobody
    return Agency.Client


def state_name(st: State) -> str:
    """Haskell's ``Show (SingLocalTxMonitor st)`` (derived, Type.hs:127)."""
    return str(st) if isinstance(st, StBusy) else st.value


@dataclass(frozen=True, slots=True)
class MempoolSizeAndCapacity:
    """Sizes and capacity of a mempool snapshot; every field is a ``Word32``.

    Haskell: ``MempoolSizeAndCapacity`` (Type.hs:158-167).
    """

    capacity_in_bytes: int
    """The mempool's maximum capacity (it may change with the ledger state)."""
    size_in_bytes: int
    """The summed byte size of the transactions in the mempool."""
    number_of_txs: int
    """The number of transactions in the mempool."""


@dataclass(frozen=True, slots=True)
class SizeAndCapacity(Generic[A]):
    """Haskell: ``SizeAndCapacity a = SizeAndCapacity {size, capacity}`` (Type.hs:169-172)."""

    size: A
    capacity: A


MeasureName = NewType("MeasureName", str)
"""Haskell: ``newtype MeasureName = MeasureName Text`` (Type.hs:177-178); ordered as ``Text``."""


@dataclass(frozen=True, slots=True)
class MempoolMeasures:
    """Haskell: ``MempoolMeasures {txCount :: Word32, measuresMap :: Map MeasureName
    (SizeAndCapacity Integer)}`` (Type.hs:180-183).
    """

    tx_count: int
    measures_map: Mapping[MeasureName, SizeAndCapacity[int]]


@dataclass(frozen=True, slots=True)
class MsgAcquire:
    """Acquire the latest mempool snapshot. Haskell: Type.hs:207-208 (``StIdle -> StAcquiring``)."""

    from_state: ClassVar[State] = StIdle
    to_state: ClassVar[State] = StAcquiring


@dataclass(frozen=True, slots=True)
class MsgAcquired(Generic[Slot]):
    """The snapshot is acquired; ``slot`` is that of the block under construction.

    Haskell: Type.hs:213-215 (``StAcquiring -> StAcquired``).
    """

    slot: Slot
    from_state: ClassVar[State] = StAcquiring
    to_state: ClassVar[State] = StAcquired


@dataclass(frozen=True, slots=True)
class MsgAwaitAcquire:
    """Wait for a snapshot different from the acquired one. Haskell: Type.hs:223-224
    (``StAcquired -> StAcquiring``).
    """

    from_state: ClassVar[State] = StAcquired
    to_state: ClassVar[State] = StAcquiring


@dataclass(frozen=True, slots=True)
class MsgNextTx:
    """Ask for the next transaction. Haskell: Type.hs:228-229 (``StAcquired -> StBusy NextTx``)."""

    from_state: ClassVar[State] = StAcquired
    to_state: ClassVar[State] = _NEXT_TX


@dataclass(frozen=True, slots=True)
class MsgReplyNextTx(Generic[Tx]):
    """The next transaction not yet sent for this snapshot, or ``None`` (``Nothing``).

    Haskell: Type.hs:235-237 (``StBusy NextTx -> StAcquired``).
    """

    tx: Tx | None
    from_state: ClassVar[State] = _NEXT_TX
    to_state: ClassVar[State] = StAcquired


@dataclass(frozen=True, slots=True)
class MsgHasTx(Generic[TxId]):
    """Is ``txid`` in the snapshot? Haskell: Type.hs:242-244 (``StAcquired -> StBusy HasTx``)."""

    txid: TxId
    from_state: ClassVar[State] = StAcquired
    to_state: ClassVar[State] = _HAS_TX


@dataclass(frozen=True, slots=True)
class MsgReplyHasTx:
    """Haskell: Type.hs:249-251 (``StBusy HasTx -> StAcquired``)."""

    has: bool
    from_state: ClassVar[State] = _HAS_TX
    to_state: ClassVar[State] = StAcquired


@dataclass(frozen=True, slots=True)
class MsgGetSizes:
    """Haskell: Type.hs:256-257 (``StAcquired -> StBusy GetSizes``)."""

    from_state: ClassVar[State] = StAcquired
    to_state: ClassVar[State] = _GET_SIZES


@dataclass(frozen=True, slots=True)
class MsgReplyGetSizes:
    """Haskell: Type.hs:261-263 (``StBusy GetSizes -> StAcquired``)."""

    sizes: MempoolSizeAndCapacity
    from_state: ClassVar[State] = _GET_SIZES
    to_state: ClassVar[State] = StAcquired


@dataclass(frozen=True, slots=True)
class MsgGetMeasures:
    """Haskell: Type.hs:267-268 (``StAcquired -> StBusy GetMeasures``)."""

    from_state: ClassVar[State] = StAcquired
    to_state: ClassVar[State] = _GET_MEASURES


@dataclass(frozen=True, slots=True)
class MsgReplyGetMeasures:
    """Haskell: Type.hs:271-273 (``StBusy GetMeasures -> StAcquired``)."""

    measures: MempoolMeasures
    from_state: ClassVar[State] = _GET_MEASURES
    to_state: ClassVar[State] = StAcquired


@dataclass(frozen=True, slots=True)
class MsgRelease:
    """Release the snapshot. Haskell: Type.hs:277-278 (``StAcquired -> StIdle``)."""

    from_state: ClassVar[State] = StAcquired
    to_state: ClassVar[State] = StIdle


@dataclass(frozen=True, slots=True)
class MsgDone:
    """Terminate the protocol. Haskell: Type.hs:282-283 (``StIdle -> StDone``)."""

    from_state: ClassVar[State] = StIdle
    to_state: ClassVar[State] = StDone


type LocalTxMonitorMessage = (
    MsgAcquire
    | MsgAcquired
    | MsgAwaitAcquire
    | MsgNextTx
    | MsgReplyNextTx
    | MsgHasTx
    | MsgReplyHasTx
    | MsgGetSizes
    | MsgReplyGetSizes
    | MsgGetMeasures
    | MsgReplyGetMeasures
    | MsgRelease
    | MsgDone
)


class LocalTxMonitorVersion(enum.IntEnum):
    """Which codec version is in use; the value is Haskell's ``fromEnum`` (never on the wire).

    Haskell: ``data LocalTxMonitorVersion = LocalTxMonitor_V1 | LocalTxMonitor_V2``
    (Type.hs:316-318): V1 below ``NodeToClientV_20``, V2 from it. V2 adds
    ``MsgGetMeasures``/``MsgReplyGetMeasures``.
    """

    LocalTxMonitor_V1 = 0
    LocalTxMonitor_V2 = 1
