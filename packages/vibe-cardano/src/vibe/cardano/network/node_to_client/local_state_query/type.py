"""The LocalStateQuery protocol: states, agency, targets, messages and the protocol state.

Haskell: ``Ouroboros.Network.Protocol.LocalStateQuery.Type``
(vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/
Protocol/LocalStateQuery/Type.hs), parameterised over ``block``, ``point`` and
``query`` (a GADT indexed by its result type).

.. code-block:: text

    StIdle --MsgAcquire target--> StAcquiring --MsgAcquired--> StAcquired
    StAcquiring --MsgFailure failure--> StIdle
    StAcquired --MsgQuery q--> StQuerying --MsgResult r--> StAcquired
    StAcquired --MsgReAcquire target--> StAcquiring
    StAcquired --MsgRelease--> StIdle
    StIdle --MsgDone--> StDone

The codec is *stateful*: alongside the state token it gets the protocol
state :data:`State` (``StateQuerying query`` while a query is outstanding), so
the result decoder knows which query it answers (Type.hs:266-280).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import ClassVar, Generic, TypeVar

from vibe.core.protocols.agency import Agency

__all__ = [
    "IMMUTABLE_TIP",
    "STATE_ACQUIRED",
    "STATE_ACQUIRING",
    "STATE_DONE",
    "STATE_IDLE",
    "VOLATILE_TIP",
    "AcquireFailure",
    "ImmutableTip",
    "LocalStateQueryMessage",
    "LocalStateQueryState",
    "LocalStateQueryVersion",
    "MsgAcquire",
    "MsgAcquired",
    "MsgDone",
    "MsgFailure",
    "MsgQuery",
    "MsgReAcquire",
    "MsgRelease",
    "MsgResult",
    "SpecificPoint",
    "StAcquired",
    "StAcquiring",
    "StDone",
    "StIdle",
    "StQuerying",
    "State",
    "StateAcquired",
    "StateAcquiring",
    "StateDone",
    "StateIdle",
    "StateQuerying",
    "Target",
    "VolatileTip",
    "state_agency",
]

P = TypeVar("P")
Q = TypeVar("Q")
R = TypeVar("R")


class LocalStateQueryState(enum.Enum):
    """The protocol states; the value is Haskell's ``Show`` of the state token.

    Haskell: ``data LocalStateQuery block point query`` and
    ``SingLocalStateQuery`` (Type.hs:40-111). The ``Show`` instance spells
    ``SingAcquiring`` as ``"SingAcuiring"`` (Type.hs:108); it is kept.
    """

    StIdle = "SingIdle"
    """The client has agency: acquire a state or terminate. No timeout."""
    StAcquiring = "SingAcuiring"
    """The server has agency: acquire the requested state or report a failure."""
    StAcquired = "SingAcquired"
    """The client has agency: query the acquired state, re-acquire or release it."""
    StQuerying = "SingQuerying"
    """The server has agency: answer the query (``StQuerying result``)."""
    StDone = "SingDone"
    """Nobody has agency: the terminal state."""


StIdle = LocalStateQueryState.StIdle
StAcquiring = LocalStateQueryState.StAcquiring
StAcquired = LocalStateQueryState.StAcquired
StQuerying = LocalStateQueryState.StQuerying
StDone = LocalStateQueryState.StDone

_AGENCY = {
    StIdle: Agency.Client,
    StAcquired: Agency.Client,
    StAcquiring: Agency.Server,
    StQuerying: Agency.Server,
    StDone: Agency.Nobody,
}


def state_agency(st: LocalStateQueryState) -> Agency:
    """Who may send in ``st``. Haskell: ``type StateAgency`` (Type.hs:196-200)."""
    return _AGENCY[st]


# -- Target (Type.hs:114-131) --------------------------------------------------


@dataclass(frozen=True, slots=True)
class VolatileTip:
    """The tip of the volatile chain; cannot fail to be acquired."""


@dataclass(frozen=True, slots=True)
class SpecificPoint(Generic[P]):
    """A point; fails unless it lies between the immutable and the volatile tip."""

    point: P


@dataclass(frozen=True, slots=True)
class ImmutableTip:
    """The tip of the immutable chain; cannot fail to be acquired (NodeToClientV_16+)."""


VOLATILE_TIP = VolatileTip()
IMMUTABLE_TIP = ImmutableTip()

type Target = VolatileTip | SpecificPoint | ImmutableTip
"""Haskell: ``data Target point = VolatileTip | SpecificPoint point | ImmutableTip``."""


class AcquireFailure(enum.IntEnum):
    """Why a point could not be acquired; the value is its wire tag (Codec.hs:63-65).

    Haskell: ``data AcquireFailure`` (Type.hs:218-220).
    """

    AcquireFailurePointTooOld = 0
    AcquireFailurePointNotOnChain = 1


# -- Messages (Type.hs:139-193) ------------------------------------------------


@dataclass(frozen=True, slots=True)
class MsgAcquire(Generic[P]):
    """Make ``target`` available to query. Haskell: Type.hs:144-146 (``StIdle -> StAcquiring``)."""

    target: Target
    from_state: ClassVar[LocalStateQueryState] = StIdle
    to_state: ClassVar[LocalStateQueryState] = StAcquiring


@dataclass(frozen=True, slots=True)
class MsgAcquired:
    """Haskell: Type.hs:150-151 (``StAcquiring -> StAcquired``)."""

    from_state: ClassVar[LocalStateQueryState] = StAcquiring
    to_state: ClassVar[LocalStateQueryState] = StAcquired


@dataclass(frozen=True, slots=True)
class MsgFailure:
    """Haskell: Type.hs:156-158 (``StAcquiring -> StIdle``)."""

    failure: AcquireFailure
    from_state: ClassVar[LocalStateQueryState] = StAcquiring
    to_state: ClassVar[LocalStateQueryState] = StIdle


@dataclass(frozen=True, slots=True)
class MsgQuery(Generic[Q]):
    """Haskell: Type.hs:162-164 (``StAcquired -> StQuerying result``)."""

    query: Q
    from_state: ClassVar[LocalStateQueryState] = StAcquired
    to_state: ClassVar[LocalStateQueryState] = StQuerying


@dataclass(frozen=True, slots=True)
class MsgResult(Generic[R]):
    """Haskell: Type.hs:168-170 (``StQuerying result -> StAcquired``)."""

    result: R
    from_state: ClassVar[LocalStateQueryState] = StQuerying
    to_state: ClassVar[LocalStateQueryState] = StAcquired


@dataclass(frozen=True, slots=True)
class MsgRelease:
    """Haskell: Type.hs:175-176 (``StAcquired -> StIdle``)."""

    from_state: ClassVar[LocalStateQueryState] = StAcquired
    to_state: ClassVar[LocalStateQueryState] = StIdle


@dataclass(frozen=True, slots=True)
class MsgReAcquire(Generic[P]):
    """Move to another state without releasing first; a failure is as ``MsgRelease``.

    Haskell: Type.hs:186-188 (``StAcquired -> StAcquiring``).
    """

    target: Target
    from_state: ClassVar[LocalStateQueryState] = StAcquired
    to_state: ClassVar[LocalStateQueryState] = StAcquiring


@dataclass(frozen=True, slots=True)
class MsgDone:
    """Haskell: Type.hs:192-193 (``StIdle -> StDone``)."""

    from_state: ClassVar[LocalStateQueryState] = StIdle
    to_state: ClassVar[LocalStateQueryState] = StDone


type LocalStateQueryMessage = (
    MsgAcquire
    | MsgAcquired
    | MsgFailure
    | MsgQuery
    | MsgResult
    | MsgRelease
    | MsgReAcquire
    | MsgDone
)


# -- The protocol state (Type.hs:266-280) --------------------------------------


@dataclass(frozen=True, slots=True)
class StateIdle:
    """Haskell: ``StateIdle :: State StIdle``."""


@dataclass(frozen=True, slots=True)
class StateAcquiring:
    """Haskell: ``StateAcquiring :: State StAcquiring``."""


@dataclass(frozen=True, slots=True)
class StateAcquired:
    """Haskell: ``StateAcquired :: State StAcquired``."""


@dataclass(frozen=True, slots=True)
class StateQuerying(Generic[Q]):
    """The query being answered. Haskell: ``StateQuerying :: query result -> State (StQuerying result)``."""

    query: Q


@dataclass(frozen=True, slots=True)
class StateDone:
    """Haskell: ``StateDone :: State StDone``."""


STATE_IDLE = StateIdle()
STATE_ACQUIRING = StateAcquiring()
STATE_ACQUIRED = StateAcquired()
STATE_DONE = StateDone()

type State = StateIdle | StateAcquiring | StateAcquired | StateQuerying | StateDone


class LocalStateQueryVersion(enum.IntEnum):
    """Which codec version is in use; the value is Haskell's ``fromEnum`` (never on the wire).

    Haskell: ``data LocalStateQueryVersion = LocalStateQuery_V2 -- >= NodeToClientV_17``
    (Type.hs:282-283). It is the only constructor, so ``canAcquireImmutable``
    (Codec.hs:61) always holds and the ``ImmutableTip`` encoder never errors.
    """

    LocalStateQuery_V2 = 0
