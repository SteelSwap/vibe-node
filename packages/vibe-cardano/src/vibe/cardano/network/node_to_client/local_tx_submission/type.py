"""The LocalTxSubmission protocol: states, agency and messages.

Haskell: ``Ouroboros.Network.Protocol.LocalTxSubmission.Type``
(vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/
Protocol/LocalTxSubmission/Type.hs). The protocol is parameterised over the
transaction type ``tx`` and the rejection reason ``reject``; here they are the
type parameters of the message classes.

.. code-block:: text

    StIdle --MsgSubmitTx--> StBusy --MsgAcceptTx | MsgRejectTx--> StIdle
    StIdle --MsgDone--> StDone

Each message class carries the state it leaves (``from_state``) and the state
it enters (``to_state``), the indices of Haskell's
``Message (LocalTxSubmission tx reject) from to``.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import ClassVar, Generic, TypeVar

from vibe.core.protocols.agency import Agency

__all__ = [
    "LocalTxSubmissionMessage",
    "LocalTxSubmissionState",
    "MsgAcceptTx",
    "MsgDone",
    "MsgRejectTx",
    "MsgSubmitTx",
    "StBusy",
    "StDone",
    "StIdle",
    "SubmitFail",
    "SubmitResult",
    "SubmitSuccess",
    "state_agency",
]

Tx = TypeVar("Tx")
Reject = TypeVar("Reject")


class LocalTxSubmissionState(enum.Enum):
    """The protocol states; the value is Haskell's ``Show`` of the state token.

    Haskell: ``data LocalTxSubmission tx reject`` and ``SingLocalTxSubmission``
    (Type.hs:35-81).
    """

    StIdle = "SingIdle"
    """The client has agency: submit a transaction or terminate. No timeout."""
    StBusy = "SingBusy"
    """The server has agency: accept or reject the submitted transaction."""
    StDone = "SingDone"
    """Nobody has agency: the terminal state."""


StIdle = LocalTxSubmissionState.StIdle
StBusy = LocalTxSubmissionState.StBusy
StDone = LocalTxSubmissionState.StDone

_AGENCY = {StIdle: Agency.Client, StBusy: Agency.Server, StDone: Agency.Nobody}


def state_agency(st: LocalTxSubmissionState) -> Agency:
    """Who may send in ``st``.

    Haskell: ``type StateAgency`` (Type.hs:130-132).
    """
    return _AGENCY[st]


@dataclass(frozen=True, slots=True)
class MsgSubmitTx(Generic[Tx]):
    """The client submits one transaction and must wait for the reply.

    Haskell: ``MsgSubmitTx :: tx -> Message (LocalTxSubmission tx reject) StIdle StBusy``
    (Type.hs:108-110).
    """

    tx: Tx
    from_state: ClassVar[LocalTxSubmissionState] = StIdle
    to_state: ClassVar[LocalTxSubmissionState] = StBusy


@dataclass(frozen=True, slots=True)
class MsgAcceptTx:
    """The server accepted the transaction.

    Haskell: ``MsgAcceptTx :: Message (LocalTxSubmission tx reject) StBusy StIdle``
    (Type.hs:115-116).
    """

    from_state: ClassVar[LocalTxSubmissionState] = StBusy
    to_state: ClassVar[LocalTxSubmissionState] = StIdle


@dataclass(frozen=True, slots=True)
class MsgRejectTx(Generic[Reject]):
    """The server rejected the transaction, with a reason.

    Haskell: ``MsgRejectTx :: reject -> Message (LocalTxSubmission tx reject) StBusy StIdle``
    (Type.hs:121-123).
    """

    reject: Reject
    from_state: ClassVar[LocalTxSubmissionState] = StBusy
    to_state: ClassVar[LocalTxSubmissionState] = StIdle


@dataclass(frozen=True, slots=True)
class MsgDone:
    """The client terminates the protocol.

    Haskell: ``MsgDone :: Message (LocalTxSubmission tx reject) StIdle StDone``
    (Type.hs:127-128).
    """

    from_state: ClassVar[LocalTxSubmissionState] = StIdle
    to_state: ClassVar[LocalTxSubmissionState] = StDone


type LocalTxSubmissionMessage = MsgSubmitTx | MsgAcceptTx | MsgRejectTx | MsgDone


@dataclass(frozen=True, slots=True)
class SubmitSuccess:
    """Haskell: ``SubmitSuccess`` of ``data SubmitResult reason`` (Type.hs:86-89)."""


@dataclass(frozen=True, slots=True)
class SubmitFail(Generic[Reject]):
    """Haskell: ``SubmitFail reason`` of ``data SubmitResult reason`` (Type.hs:86-89)."""

    reason: Reject


type SubmitResult = SubmitSuccess | SubmitFail
