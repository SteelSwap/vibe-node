"""The consensus ChainSync client: one peer's candidate chain, kept in step with the peer.

Haskell: ``Ouroboros.Consensus.MiniProtocol.ChainSync.Client``, ouroboros-consensus
88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client.hs``
(C below). The functions keep Haskell's names and structure:

==============================  =======================================================
Haskell                         here
==============================  =======================================================
``bracketChainSyncClient``      :func:`bracket_chain_sync_client` (C:342-497)
``chainSyncClient``             :func:`chain_sync_client` (C:856-998)
``findIntersectionTop``         ``_Client._find_intersection`` / ``_intersect_found`` (C:1000-1158)
``knownIntersectionStateTop``   ``_Client._known_intersection`` (C:1197-1625)
``requestNext``/``handleNext``  ``_Client._request_next`` (C:1386-1474)
``rollForward``/``rollBackward`` ``_Client._roll_forward`` / ``_roll_backward`` (C:1483-1625)
``checkValid``, ``checkLoP``    ``_Client._check_valid`` / ``_check_lop`` (C:1900-1998)
``mkOffsets``                   :func:`mk_offsets` (C:2045-2049)
``attemptRollback``             :func:`attempt_rollback` (C:2067-2082)
==============================  =======================================================

At every connect the client sends ``MsgFindIntersect`` with the points of
``mkOffsets k (length ourFrag)`` over the ChainDB's *current* chain, read
then (C:1050-1081): a reconnect never reuses points from an earlier start.
The candidate starts as our chain rolled back to the intersection, follows
the peer's roll forwards and backwards, and the client ends the protocol
with ``MsgDone`` and a :class:`ChainSyncClientResult` when the peer's chain
can never be adopted (no intersection, a rollback past the candidate's
anchor, our chain no longer intersecting it), or raises a
:class:`ChainSyncClientException` when the peer misbehaves. Requests are
pipelined with :mod:`vibe.cardano.network.pipeline_decision` (200/300 low/high
marks in the node).

Headers are decoded in the codec, as Haskell's ``codecChainSync`` runs the
block's ``decodeNodeToNode``: by default with the strict hard-fork ``NS``
header codec (:func:`read_cardano_header`), which keeps the header's
original bytes; a header that does not decode fails the receive
(``DecoderFailure``) and so the connection.

Every rolled-forward header goes through the :class:`HeaderChecks` of
the :class:`ConfigEnv` in ``rollForward``'s order (C:1483-1527):
``recordHeaderArrival``, ``checkKnownInvalid`` (C:1652-1691), ``checkTime``
(C:1712-1888: the in-future check, the forecast horizon and the waits on
our selection) and ``checkValid``'s ``validateHeader`` (C:1900-1933). The
node's checks are
:class:`~vibe.cardano.network.chainsync_header_checks.ChainSyncHeaderChecks`
(M7.7.13); :func:`bracket_chain_sync_client` runs the
``rejectInvalidBlocks`` watcher (:func:`invalid_block_rejector`, C:2103-2163)
around the client.

Not here (out of this module's scope, see ``docs/specs/gaps/networking.md``):

* ChainSync jumping and the limit on patience are Genesis features, disabled
  in Praos mode (``CSJDisabled``, ``ChainSyncLoPBucketDisabled``,
  ``Node/Genesis.hs:116-117``); the client runs ``noJumping``'s behaviour
  and the LoP bucket handlers are no-ops unless a caller passes others.
* The node's use of the client (``hChainSyncClient``, the peer manager) is
  m7.7.12's.
"""

from __future__ import annotations

import asyncio
import dataclasses
import enum
import logging
import math
import random
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Generic, Protocol, TypeVar

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.consensus.header_validation import (
    AnnTip,
    HeaderStateHistory,
    HeaderStateWithTime,
    HeaderWithTime,
)
from vibe.cardano.consensus.header_validation import HeaderError as HeaderValidationError
from vibe.cardano.network.anchored_fragment import AnchoredFragment, anchor_to_tip
from vibe.cardano.network.block import (
    BlockNo,
    Origin,
    Point,
    PointOrOrigin,
    SlotNo,
    Tip,
    WithOrigin,
    block_hash,
    block_no,
    block_point,
    block_slot,
    get_tip_block_no,
    point_slot,
    read_point,
    read_tip,
)
from vibe.cardano.network.chainsync_client_state import (
    ChainSyncClientHandle,
    ChainSyncClientHandleCollection,
    Disengaged,
    DisengagedInitState,
    initial_chain_sync_state,
)
from vibe.cardano.network.chainsync_codec import ChainSyncCodec
from vibe.cardano.network.chainsync_protocol import (
    DEFAULT_CHAIN_SYNC_IDLE_TIMEOUT,
    ChainSyncProtocol,
    ChainSyncState,
    CsMsgAwaitReply,
    CsMsgDone,
    CsMsgFindIntersect,
    CsMsgIntersectFound,
    CsMsgIntersectNotFound,
    CsMsgRequestNext,
    CsMsgRollBackward,
    CsMsgRollForward,
    byte_limits_chain_sync,
    time_limits_chain_sync,
)
from vibe.cardano.network.pipeline_decision import (
    CHAIN_SYNC_PIPELINING_HIGH_MARK,
    CHAIN_SYNC_PIPELINING_LOW_MARK,
    MkPipelineDecision,
    PipelineDecision,
    pipeline_decision_low_high_mark,
    run_pipeline_decision,
)
from vibe.core.protocols.agency import Message, PeerRole
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import ProtocolTimeLimitsWithRnd
from vibe.core.protocols.runner import ProtocolRunner
from vibe.core.stm import Transaction, atomically
from vibe.core.timer import atomically_with_monotonic_time

if TYPE_CHECKING:
    from vibe.cardano.node.gsm import GsmState

__all__ = [
    "ASSERTIONS",
    "AskedToTerminate",
    "CandidateTooSparse",
    "ChainDbView",
    "ChainSyncClientCodec",
    "ChainSyncClientException",
    "ChainSyncClientResult",
    "ChainSyncStateView",
    "ConfigEnv",
    "ControlMessage",
    "DensityTooLow",
    "DynamicEnv",
    "EmptyBucket",
    "ForkTooDeep",
    "HeaderChecks",
    "HeaderError",
    "HistoricalChainSyncMessage",
    "HistoricityError",
    "Idling",
    "InFutureHeaderExceedsClockSkew",
    "InvalidBlock",
    "InvalidIntersection",
    "InvalidJumpResponse",
    "REJECT_INVALID_BLOCKS_LABEL",
    "KnownIntersectionState",
    "LoPBucket",
    "NoLongerIntersects",
    "NoMoreIntersection",
    "RolledBackPastIntersection",
    "StillIntersects",
    "TraceAccessingForecastHorizon",
    "TraceWaitingBeyondForecastHorizon",
    "UnknownIntersectionState",
    "attempt_rollback",
    "bracket_chain_sync_client",
    "chain_sync_client",
    "check_known_intersection_invariants",
    "default_chain_db_view",
    "default_mk_pipeline_decision",
    "fib",
    "invalid_block_rejector",
    "mk_offsets",
    "our_tip_from_chain",
    "read_cardano_header",
    "with_time",
]

logger = logging.getLogger(__name__)

H = TypeVar("H")

#: ``ENABLE_ASSERTIONS`` of ``Ouroboros.Consensus.Util.Assert.assertWithMsg``
#: (ouroboros-consensus ``.../Ouroboros/Consensus/Util/Assert.hs:8-13``). Off
#: in release builds of the Haskell node, so off here; the tests turn it on.
#: It guards :func:`assert_known_intersection_invariants` and the length check
#: of :func:`with_time`.
ASSERTIONS = False


# ---------------------------------------------------------------------------
# Control messages
# ---------------------------------------------------------------------------


class ControlMessage(enum.Enum):
    """Haskell: ``Ouroboros.Network.ControlMessage.ControlMessage``
    (ouroboros-network ``ouroboros-network/api/lib/Ouroboros/Network/ControlMessage.hs:10-22``).
    """

    CONTINUE = "Continue"
    QUIESCE = "Quiesce"
    TERMINATE = "Terminate"


def continue_forever() -> ControlMessage:
    """Haskell: ``continueForever`` (ControlMessage.hs:30-33)."""
    return ControlMessage.CONTINUE


# ---------------------------------------------------------------------------
# Offsets
# ---------------------------------------------------------------------------

_SQ5 = math.sqrt(5)
_PHI = (1 + _SQ5) / 2


def fib(n: int) -> int:
    """``round $ phi ** fromIntegral n / sq5`` in ``Double`` (Binet's formula).

    Python's ``round`` rounds half to even, as Haskell's does.

    Haskell: ``Ouroboros.Consensus.Util.fib``
    (ouroboros-consensus ``.../Ouroboros/Consensus/Util.hs:444-449``).
    """
    return round(_PHI ** float(n) / _SQ5)


def mk_offsets(k: int, max_offset: int) -> list[int]:
    """``[0] ++ takeWhile (< l) [fib n | n <- [2 ..]] ++ [l]`` with ``l = min k maxOffset``.

    The offsets from our tip of the points we offer in ``MsgFindIntersect``:
    the Fibonacci numbers below ``l``, then ``l`` itself, so the oldest point
    we could still roll back to is always among them. An empty fragment
    gives ``[0, 0]``: the anchor twice.

    Haskell: ``mkOffsets`` (C:2025-2049).
    """
    l = min(k, max_offset)
    out = [0]
    n = 2
    while (f := fib(n)) < l:
        out.append(f)
        n += 1
    out.append(l)
    return out


# ---------------------------------------------------------------------------
# Results and exceptions
# ---------------------------------------------------------------------------


class ChainSyncClientResult:
    """How the client ended gracefully, with ``MsgDone``: the peer's chain is of no use.

    The connection and the peer's other mini-protocols stay up.

    Haskell: ``data ChainSyncClientResult`` (C:2191-2232).
    """


@dataclass(frozen=True, slots=True)
class ForkTooDeep(ChainSyncClientResult):
    """``ForkTooDeep intersection (Our tip) (Their tip)``: no intersection at connect.

    The first ``findIntersection`` passes ``ForkTooDeep GenesisPoint``
    (C:868-876), so ``intersection`` is genesis.
    """

    intersection: PointOrOrigin
    our_tip: Tip
    their_tip: Tip


@dataclass(frozen=True, slots=True)
class NoMoreIntersection(ChainSyncClientResult):
    """``NoMoreIntersection (Our tip) (Their tip)``: our chain stopped intersecting
    the candidate, and a new ``MsgFindIntersect`` found nothing.
    """

    our_tip: Tip
    their_tip: Tip


@dataclass(frozen=True, slots=True)
class RolledBackPastIntersection(ChainSyncClientResult):
    """``RolledBackPastIntersection point (Our tip) (Their tip)``: the peer rolled
    back to a point not on the candidate (past its anchor).
    """

    point: PointOrOrigin
    our_tip: Tip
    their_tip: Tip


@dataclass(frozen=True, slots=True)
class AskedToTerminate(ChainSyncClientResult):
    """``AskedToTerminate``: the control message said ``Terminate``."""


class ChainSyncClientException(Exception):
    """The peer misbehaved: the exception tears the whole connection down.

    Haskell: ``data ChainSyncClientException`` (C:2270-2327); ``disconnect = throwIO`` (C:897).
    """


class HeaderError(ChainSyncClientException):
    """``HeaderError point err (Our tip) (Their tip)``: header validation failed."""

    def __init__(self, point: Point, error: Exception, our_tip: Tip, their_tip: Tip) -> None:
        super().__init__(point, error, our_tip, their_tip)
        self.point, self.error, self.our_tip, self.their_tip = point, error, our_tip, their_tip


class InvalidIntersection(ChainSyncClientException):
    """``InvalidIntersection point (Our tip) (Their tip)``: the peer named an
    intersection that is not on the fragment we offered points from.
    """

    def __init__(self, intersection: PointOrOrigin, our_tip: Tip, their_tip: Tip) -> None:
        super().__init__(intersection, our_tip, their_tip)
        self.intersection, self.our_tip, self.their_tip = intersection, our_tip, their_tip


class InvalidBlock(ChainSyncClientException):
    """``InvalidBlock point hash reason``: the peer's chain holds a block we know is invalid."""

    def __init__(self, point: Point, hash_: bytes, reason: object) -> None:
        super().__init__(point, hash_, reason)
        self.point, self.hash, self.reason = point, hash_, reason


class CandidateTooSparse(ChainSyncClientException):
    """``CandidateTooSparse intersection (Our tip) (Their tip)``."""

    def __init__(self, intersection: PointOrOrigin, our_tip: Tip, their_tip: Tip) -> None:
        super().__init__(intersection, our_tip, their_tip)
        self.intersection, self.our_tip, self.their_tip = intersection, our_tip, their_tip


class InFutureHeaderExceedsClockSkew(ChainSyncClientException):
    """``InFutureHeaderExceedsClockSkew HeaderArrivalException``: a far-future header."""


class HistoricityError(ChainSyncClientException):
    """``HistoricityError HistoricityException``."""


class EmptyBucket(ChainSyncClientException):
    """``EmptyBucket``: the peer lost its race against the LoP bucket."""


class InvalidJumpResponse(ChainSyncClientException):
    """``InvalidJumpResponse``: a wrong answer to a CSJ jump."""


class DensityTooLow(ChainSyncClientException):
    """``DensityTooLow``: the GDD judged the peer's chain too sparse (``cschGDDKill``)."""


# ---------------------------------------------------------------------------
# Trace events (TraceChainSyncClientEvent, C:2387-2427)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TraceDownloadedHeader:
    header: Any


@dataclass(frozen=True, slots=True)
class TraceRolledBack:
    point: PointOrOrigin


@dataclass(frozen=True, slots=True)
class TraceFoundIntersection:
    intersection: PointOrOrigin
    our_tip: Tip
    their_tip: Tip


@dataclass(frozen=True, slots=True)
class TraceException:
    exception: ChainSyncClientException


@dataclass(frozen=True, slots=True)
class TraceTermination:
    result: ChainSyncClientResult


@dataclass(frozen=True, slots=True)
class TraceValidatedHeader:
    header: Any


@dataclass(frozen=True, slots=True)
class TraceWaitingBeyondForecastHorizon:
    """The header's slot is beyond the forecast horizon: the client waits (C:2402-2404)."""

    slot: SlotNo


@dataclass(frozen=True, slots=True)
class TraceAccessingForecastHorizon:
    """The slot that was beyond the forecast horizon has entered it (C:2405-2407)."""

    slot: SlotNo


@dataclass(frozen=True, slots=True)
class TraceGaveLoPToken:
    gave: bool
    header: Any
    best_block_no: BlockNo


@dataclass(frozen=True, slots=True)
class TraceDrainingThePipe:
    n: int


def _no_trace(_event: object) -> None:
    pass


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChainDbView:
    """What the client reads from the ChainDB (each an STM read in Haskell).

    Haskell: ``data ChainDbView m blk`` (C:175-185).

    Attributes:
        get_current_chain: ``getCurrentChain``: the last ``k`` headers of our selection.
        get_header_state_history: ``getHeaderStateHistory``: their header states.
        get_past_ledger: ``getPastLedger``: the ledger at a point of the last ``k``.
        get_is_invalid_block: ``getIsInvalidBlock``.
        get_current_chain_and_header_state_history: vibe-only: the first
            two read together, as ``findIntersection``'s one ``atomically``
            reads them (C:1050-1056). Without it the client reads them one
            after the other, which only a ChainDB no other thread selects
            on may do.
    """

    get_current_chain: Callable[[], AnchoredFragment[Any]]
    get_header_state_history: Callable[[], HeaderStateHistory[Any]]
    get_past_ledger: Callable[[Any], Any] | None = None
    get_is_invalid_block: Callable[[], Any] | None = None
    get_current_chain_and_header_state_history: (
        Callable[[], tuple[AnchoredFragment[Any], HeaderStateHistory[Any]]] | None
    ) = None


def default_chain_db_view(chain_db: Any) -> ChainDbView:
    """Haskell: ``defaultChainDbView`` (C:235-243).

    The joint read is the ChainDB's
    ``get_current_chain_and_header_state_history`` when it has one (the
    node's ChainDB does: :func:`vibe.cardano.storage.chain_db.query.get_current_chain_and_header_state_history`).
    """
    return ChainDbView(
        get_current_chain=chain_db.get_current_chain,
        get_header_state_history=chain_db.get_header_state_history,
        get_past_ledger=chain_db.get_past_ledger,
        get_is_invalid_block=chain_db.get_is_invalid_block,
        get_current_chain_and_header_state_history=getattr(
            chain_db, "get_current_chain_and_header_state_history", None
        ),
    )


@dataclass(frozen=True, slots=True)
class Idling:
    """Mark the peer idle (it sent ``MsgAwaitReply``) or not. Haskell: ``data Idling m`` (C:278-295)."""

    idling_start: Callable[[], None] = lambda: None
    idling_stop: Callable[[], None] = lambda: None


@dataclass(frozen=True, slots=True)
class LoPBucket:
    """The limit-on-patience bucket. Haskell: ``data LoPBucket m`` (C:297-318); the
    defaults are ``noLoPBucket``, which a Praos-mode node runs (``ChainSyncLoPBucketDisabled``).
    """

    lb_pause: Callable[[], None] = lambda: None
    lb_resume: Callable[[], None] = lambda: None
    lb_grant_token: Callable[[], None] = lambda: None


@dataclass(frozen=True, slots=True)
class ChainSyncStateView:
    """The client's handle on its state, given by :func:`bracket_chain_sync_client`.

    Haskell: ``data ChainSyncStateView m blk`` (C:321-333); ``csvJumping`` is
    ``noJumping`` (CSJ disabled) and not modelled.
    """

    csv_set_candidate: Callable[[AnchoredFragment[Any]], None]
    csv_set_latest_slot: Callable[[WithOrigin[SlotNo]], None]
    csv_idling: Idling
    csv_lop_bucket: LoPBucket


class HistoricalChainSyncMessage(enum.Enum):
    """Haskell: ``HistoricalChainSyncMessage`` (``.../ChainSync/Client/HistoricityCheck.hs``)."""

    HISTORICAL_MSG_ROLL_BACKWARD = "HistoricalMsgRollBackward"
    HISTORICAL_MSG_AWAIT_REPLY = "HistoricalMsgAwaitReply"


def no_historicity_check(
    _msg: HistoricalChainSyncMessage, _state: HeaderStateWithTime[Any]
) -> None:
    """``HistoricityCheck.noCheck``: every message passes.

    The node runs it unless a Genesis historicity cutoff is configured, which
    Praos mode never does (ouroboros-consensus
    ``.../Ouroboros/Consensus/Node.hs:576-579``, ``Node/Genesis.hs:119``).

    Haskell: ``noCheck`` (``.../ChainSync/Client/HistoricityCheck.hs:130-134``).
    """


@dataclass(frozen=True, slots=True)
class NoLongerIntersects:
    """Our selection changed so that ``ourFrag`` no longer intersects ``theirFrag``.

    Haskell: ``NoLongerIntersects`` of ``UpdatedIntersectionState`` (C:2000-2008).
    """


@dataclass(frozen=True, slots=True)
class StillIntersects(Generic[H]):
    """``StillIntersects a kis``. Haskell: ``UpdatedIntersectionState`` (C:2000-2008)."""

    value: Any
    kis: KnownIntersectionState


class HeaderChecks(Protocol):
    """The header checks of ``rollForward`` (C:1483-1527), in the order the client calls them.

    The node's are
    :class:`~vibe.cardano.network.chainsync_header_checks.ChainSyncHeaderChecks`;
    the protocol is the seam between the block-agnostic client and the
    block's configuration (Haskell's ``ConfigEnv`` ``cfg``,
    ``someHeaderInFutureCheck``, ``chainDbView`` and
    ``getDiffusionPipeliningSupport``, C:775-785).

    * ``record_header_arrival``: ``InFutureCheck.recordHeaderArrival``
      (C:1495), the header's arrival, called as soon as it arrives.
    * ``check_known_invalid``: ``checkKnownInvalid`` (C:1652-1691); raises
      :class:`InvalidBlock`.
    * ``check_time``: ``checkTime`` (C:1712-1888): ``NoLongerIntersects``, or
      ``StillIntersects((ledger_view, slot_time), kis)``; it reaches the
      current chain only through ``intersects_with_current_chain`` and traces
      the forecast-horizon events to ``tracer``; raises
      :class:`InFutureHeaderExceedsClockSkew` or :class:`CandidateTooSparse`.
    * ``validate_header``: ``HeaderStateHistory.validateHeader cfg`` inside
      ``checkValid`` (C:1926-1933): the history with the header's new state
      appended; raises ``vibe.cardano.consensus.header_validation.HeaderError``,
      which the client wraps in :class:`HeaderError`.
    """

    async def record_header_arrival(self, hdr: Any) -> Any: ...

    def check_known_invalid(self, hdr: Any) -> None: ...

    async def check_time(
        self,
        kis: KnownIntersectionState,
        arrival: Any,
        slot: SlotNo,
        intersects_with_current_chain: Callable[
            [KnownIntersectionState], NoLongerIntersects | StillIntersects[Any]
        ],
        tracer: Callable[[object], None],
    ) -> NoLongerIntersects | StillIntersects[Any]: ...

    def validate_header(
        self, ledger_view: Any, hdr: Any, slot_time: Any, history: HeaderStateHistory[Any]
    ) -> HeaderStateHistory[Any]: ...


def default_mk_pipeline_decision() -> MkPipelineDecision:
    """``pipelineDecisionLowHighMark 200 300``, the node's (consensus ``Network/NodeToNode.hs:316-319``)."""
    return pipeline_decision_low_high_mark(
        CHAIN_SYNC_PIPELINING_LOW_MARK, CHAIN_SYNC_PIPELINING_HIGH_MARK
    )


@dataclass(frozen=True, slots=True)
class ConfigEnv:
    """Arguments fixed by configuration.

    Haskell: ``data ConfigEnv m blk`` (C:776-788); ``cfg`` is reduced to the
    security parameter (``protocolSecurityParam (configConsensus cfg)``) and
    the header checks it parameterises.

    Attributes:
        security_param: ``k``.
        chain_db_view: ``chainDbView``.
        header_checks: the header checks of ``rollForward`` over ``cfg``,
            ``someHeaderInFutureCheck``, ``chainDbView`` and
            ``getDiffusionPipeliningSupport`` (:class:`HeaderChecks`). No
            default: the node passes
            :class:`~vibe.cardano.network.chainsync_header_checks.ChainSyncHeaderChecks`.
        mk_pipeline_decision0: ``mkPipelineDecision0``.
        historicity_check: ``historicityCheck``'s ``judgeMessageHistoricity``;
            raises the ``HistoricityException`` to wrap in :class:`HistoricityError`.
        read_header: the header decoder of the codec (``decodeNodeToNode``).
        tracer: ``tracer``.
    """

    security_param: int
    chain_db_view: ChainDbView
    header_checks: HeaderChecks
    mk_pipeline_decision0: MkPipelineDecision = dataclasses.field(
        default_factory=default_mk_pipeline_decision
    )
    historicity_check: Callable[[HistoricalChainSyncMessage, HeaderStateWithTime[Any]], None] = (
        no_historicity_check
    )
    read_header: Callable[[Any], Any] | None = None
    tracer: Callable[[object], None] = _no_trace


@dataclass(frozen=True, slots=True)
class DynamicEnv:
    """Arguments known per connection.

    Haskell: ``data DynamicEnv m blk`` (C:792-801), without ``jumping``
    (``noJumping``). ``set_candidate``/``set_latest_slot`` run atomically.

    Attributes:
        version: ``version``, the negotiated ``NodeToNodeVersion``.
        control_message: ``controlMessageSTM``.
        set_candidate: ``setCandidate``.
        set_latest_slot: ``setLatestSlot``.
        idling: ``idling``.
        lop_bucket: ``loPBucket``.
        header_metrics_tracer: ``headerMetricsTracer``: ``(slot, arrival time)``.
    """

    set_candidate: Callable[[AnchoredFragment[Any]], None]
    set_latest_slot: Callable[[WithOrigin[SlotNo]], None]
    version: object = None
    control_message: Callable[[], ControlMessage] = continue_forever
    idling: Idling = dataclasses.field(default_factory=Idling)
    lop_bucket: LoPBucket = dataclasses.field(default_factory=LoPBucket)
    header_metrics_tracer: Callable[[SlotNo, float], None] = lambda _s, _t: None

    @classmethod
    def from_state_view(cls, view: ChainSyncStateView, **kw: Any) -> DynamicEnv:
        """The ``DynamicEnv`` fields that ``bracketChainSyncClient``'s view provides."""
        return cls(
            set_candidate=view.csv_set_candidate,
            set_latest_slot=view.csv_set_latest_slot,
            idling=view.csv_idling,
            lop_bucket=view.csv_lop_bucket,
            **kw,
        )


# ---------------------------------------------------------------------------
# Intersection states
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UnknownIntersectionState:
    """Haskell: ``data UnknownIntersectionState blk`` (C:613-631).

    Attributes:
        our_frag: ``ourFrag``: the current chain when the points were chosen.
        our_header_state_history: ``ourHeaderStateHistory``.
        u_best_block_no: ``uBestBlockNo``: the peer's best block so far (for LoP).
    """

    our_frag: AnchoredFragment[Any]
    our_header_state_history: HeaderStateHistory[Any]
    u_best_block_no: BlockNo


@dataclass(frozen=True, slots=True)
class KnownIntersectionState:
    """Haskell: ``data KnownIntersectionState blk`` (C:640-682).

    Attributes:
        most_recent_intersection: ``mostRecentIntersection`` of ``theirFrag`` and ``ourFrag``.
        our_frag: ``ourFrag``: our chain, possibly out of date until re-read.
        their_frag: ``theirFrag``: the candidate, of ``HeaderWithTime`` s.
        their_header_state_history: ``theirHeaderStateHistory``, one state per candidate header.
        k_best_block_no: ``kBestBlockNo``.
    """

    most_recent_intersection: PointOrOrigin
    our_frag: AnchoredFragment[Any]
    their_frag: AnchoredFragment[Any]
    their_header_state_history: HeaderStateHistory[Any]
    k_best_block_no: BlockNo


def _history_tip_point(s: HeaderStateWithTime[Any]) -> PointOrOrigin:
    tip = s.hswt_header_state.header_state_tip
    if isinstance(tip, Origin):
        return tip
    return Point(slot=tip.ann_tip_slot_no, hash=_ann_tip_hash(tip))


def _ann_tip_hash(tip: AnnTip[Any]) -> bytes:
    from vibe.cardano.consensus.header_validation import ann_tip_hash

    return ann_tip_hash(tip)


def check_known_intersection_invariants(kis: KnownIntersectionState) -> str | None:
    """``None`` if the invariants hold, else the message ``throwError`` would carry.

    The three checks, in Haskell's order: the history's tips are the
    candidate's headers and its anchor the candidate's anchor; ``ourFrag``
    and ``theirFrag`` share their anchor; ``mostRecentIntersection`` is their
    intersection point.

    Haskell: ``checkKnownIntersectionInvariants`` (C:691-756). The tips are
    compared as points (``AnnTip`` slot and hash; the block number is a field
    of the header, so equal points carry equal numbers).
    """
    hist = kis.their_header_state_history
    history_tips = [_history_tip_point(s) for s in hist.states]
    fragment_tips = [block_point(h) for h in kis.their_frag.to_oldest_first()]
    if (
        history_tips != fragment_tips
        or _history_tip_point(hist.anchor) != kis.their_frag.anchor_point()
    ):
        return (
            "The tips in theirHeaderStateHistory didn't match the headers in theirFrag: "
            f"{history_tips} vs {fragment_tips} with anchors "
            f"{_history_tip_point(hist.anchor)} vs {kis.their_frag.anchor_point()}"
        )
    if kis.our_frag.anchor_point() != kis.their_frag.anchor_point():
        return (
            "ourFrag and theirFrag have different anchor points: "
            f"{kis.our_frag.anchor_point()} vs {kis.their_frag.anchor_point()}"
        )
    actual = kis.their_frag.intersection_point(kis.our_frag)
    if actual is None or actual != kis.most_recent_intersection:
        return (
            "mostRecentIntersection not the most recent intersection of theirFrag and ourFrag: "
            f"{kis.most_recent_intersection} vs {actual}"
        )
    return None


def assert_known_intersection_invariants(kis: KnownIntersectionState) -> KnownIntersectionState:
    """``assertWithMsg (checkKnownIntersectionInvariants kis) kis`` (C:758-767), under :data:`ASSERTIONS`."""
    if ASSERTIONS:
        msg = check_known_intersection_invariants(kis)
        if msg is not None:
            raise AssertionError(msg)
    return kis


def with_time(
    fragment: AnchoredFragment[Any], history: HeaderStateHistory[Any]
) -> AnchoredFragment[HeaderWithTime[Any]]:
    """Pair each header with the slot time of its state in ``history``.

    PRECONDITION: the fragment and the history have the same length (checked
    under :data:`ASSERTIONS`, as Haskell's ``assertWithMsg``).

    Haskell: ``withTime`` (C:1164-1191).
    """
    if ASSERTIONS and fragment.length() != len(history.states):
        raise AssertionError(
            f"Fragment and history have different lengths (|fragment| = {fragment.length()}, "
            f"|history| = {len(history.states)})"
        )
    return AnchoredFragment.from_oldest_first(
        fragment.anchor,
        [
            HeaderWithTime(hdr, s.hswt_slot_time)
            for hdr, s in zip(fragment.to_oldest_first(), history.states, strict=False)
        ],
    )


def attempt_rollback(
    point: PointOrOrigin,
    frag: AnchoredFragment[Any],
    history: HeaderStateHistory[Any],
) -> tuple[AnchoredFragment[Any], HeaderStateHistory[Any], HeaderStateWithTime[Any] | None] | None:
    """Roll the candidate and its history back to ``point``; ``None`` if either cannot.

    Returns the rolled-back fragment and history and the oldest state rewound
    (``None`` if nothing was).

    Haskell: ``attemptRollback`` (C:2067-2082).
    """
    frag2 = frag.rollback(point)
    if frag2 is None:
        return None
    rewound = history.rewind(point)
    if rewound is None:
        return None
    history2, oldest = rewound
    return frag2, history2, oldest


def our_tip_from_chain(frag: AnchoredFragment[Any]) -> Tip:
    """``Our . AF.anchorToTip . AF.headAnchor`` (C:2051-2055)."""
    return anchor_to_tip(frag.head_anchor())


# ---------------------------------------------------------------------------
# Codec: the server's messages, headers decoded by the block's codec
# ---------------------------------------------------------------------------


def read_cardano_header(d: Any) -> Any:
    """Read one Cardano chain-sync header: the strict hard-fork ``NS`` codec.

    ``decode_n2n_header_strict`` reads the ``[era_index, ...]`` envelope (the
    ``NS`` index of ``CardanoEras``, not a disk tag) and runs the era's header
    decoder over the tag-24 contents; the Shelley-based header memoizes those
    original bytes, from which its hash is computed. The result is the
    ``HardForkHeader`` of ``Header (CardanoBlock c)``.

    Haskell: ``decodeNodeToNode`` of ``Header (HardForkBlock xs)``, ouroboros-consensus
    ``.../HardFork/Combinator/Serialisation/SerialiseNodeToNode.hs`` (``dispatchDecoder``);
    Shelley ``unwrapCBORinCBOR decodeShelleyHeader`` and ``mkShelleyHeader``
    (``.../Shelley/Ledger/Block.hs:228-236``).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
    from vibe.cardano.consensus.shelley.block import mk_shelley_header
    from vibe.cardano.serialization.cardano_block import decode_n2n_header_strict

    ser, value = decode_n2n_header_strict(d)
    if ser.era_index == CardanoEra.BYRON:
        return HardForkHeader(ser.era_index, value)
    return HardForkHeader(ser.era_index, mk_shelley_header(value))


class ChainSyncClientCodec(ChainSyncCodec):
    """``codecChainSync`` for the client: server messages read strictly, headers by ``read_header``.

    Encoding is :class:`ChainSyncCodec`'s (``MsgFindIntersect`` points with
    ``encodeList``). Decoding reads ``[key, ...]`` with ``decodeListLen`` and
    ``decodeWord``, the header with the block's decoder, points and tips with
    ``decodePoint``/``decodeTip``; the prefix check rejects a message the
    state does not allow as its first bytes arrive.

    Haskell: ``codecChainSync`` (ouroboros-network
    ``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/ChainSync/Codec.hs:141-193``).
    """

    def __init__(self, read_header: Callable[[Any], Any] | None = None) -> None:
        self._read_header = read_header if read_header is not None else read_cardano_header

    def decode(self, data: bytes) -> Message[ChainSyncState]:
        try:
            return decode_full(0, "ChainSync", self._read_server_message, data)
        except CodecError:
            raise
        except Exception as exc:
            raise CodecError(f"chain-sync: {exc}") from exc

    def _read_server_message(self, d: Any) -> Message[ChainSyncState]:
        n = d.decode_list_len()
        key = d.decode_word()
        if (key, n) == (1, 1):
            return CsMsgAwaitReply()
        if (key, n) == (2, 3):
            hdr = self._read_header(d)
            return CsMsgRollForward(header=hdr, tip=read_tip(d))
        if (key, n) == (3, 3):
            return CsMsgRollBackward(point=read_point(d), tip=read_tip(d))
        if (key, n) == (5, 3):
            return CsMsgIntersectFound(point=read_point(d), tip=read_tip(d))
        if (key, n) == (6, 2):
            return CsMsgIntersectNotFound(tip=read_tip(d))
        d.fail(f"codecChainSync unexpected key ({key}, {n})")
        raise AssertionError("unreachable")  # pragma: no cover


# ---------------------------------------------------------------------------
# bracketChainSyncClient
# ---------------------------------------------------------------------------


#: The label of the ``rejectInvalidBlocks`` watcher thread (C:382).
REJECT_INVALID_BLOCKS_LABEL = "ChainSync.Client.rejectInvalidBlocks"


def invalid_block_rejector(
    tracer: Callable[[object], None],
    version: object,
    pipelining: Any,
    get_is_invalid_block: Callable[[], Any],
    get_candidate: Callable[[], AnchoredFragment[Any]],
) -> Any:
    """The watcher that disconnects a peer whose candidate holds a block now known invalid.

    It watches ``getIsInvalidBlock`` (its fingerprint) and, on every change,
    and once at the start (``wInitial = Nothing``), scans the candidate
    newest first. Under ``DiffusionPipeliningOn`` the candidate's tip is
    skipped (``drop 1``): it may be a tentative header. The first invalid
    header is traced as :class:`TraceException` and raised as
    :class:`InvalidBlock` of its own point and hash; the watcher thread dies
    with it, and its ``link`` re-raises it in the client
    (:func:`bracket_chain_sync_client`).

    Args:
        get_is_invalid_block: ``getIsInvalidBlock``: a ``WithFingerprint``
            of the lookup ``hash -> reason | None``.
        get_candidate: ``csCandidate <$> readTVar varState``: the candidate,
            of ``HeaderWithTime`` s.

    Haskell: ``invalidBlockRejector`` (C:2103-2163).
    """
    from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
        DiffusionPipeliningSupport,
    )
    from vibe.core.resource_registry import Watcher

    del version  # ``_version``: unused, as in Haskell (C:2120)

    def check_invalid(is_invalid_block: Callable[[bytes], Any]) -> None:
        their_frag = get_candidate()
        newest_first = their_frag.to_newest_first()
        if pipelining is DiffusionPipeliningSupport.DIFFUSION_PIPELINING_ON:
            newest_first = newest_first[1:]
        for hwt in newest_first:
            hdr = hwt.hwt_header
            reason = is_invalid_block(block_hash(hdr))
            if reason is not None:
                ex = InvalidBlock(block_point(hdr), block_hash(hdr), reason)
                tracer(TraceException(ex))
                raise ex

    return Watcher(
        w_fingerprint=lambda w: w.get_fingerprint,
        w_initial=None,
        w_notify=lambda w: check_invalid(w.forget_fingerprint),
        w_reader=lambda _tx: get_is_invalid_block(),
    )


@asynccontextmanager
async def bracket_chain_sync_client(
    var_handles: ChainSyncClientHandleCollection[Any],
    peer: object,
    *,
    tracer: Callable[[object], None],
    chain_db_view: ChainDbView,
    get_gsm_state: Callable[[Transaction], GsmState],
    version: object,
    pipelining: Any,
) -> AsyncIterator[ChainSyncStateView]:
    """Register the peer's :class:`ChainSyncClientHandle` and run the invalid-block watcher.

    A fresh ``ChainSyncState`` (empty candidate anchored at genesis), the
    handle added to ``var_handles`` on entry and removed on exit (also on
    failure), and inside that the ``rejectInvalidBlocks`` watcher
    (:func:`invalid_block_rejector` over ``chain_db_view.get_is_invalid_block``
    and the candidate) around the block, as ``withWatcher`` runs it.

    ``cschGDDKill`` is ``throwTo tid DensityTooLow`` and the watcher's
    ``link`` throws ``ExceptionInLinkedThread`` to the same thread. The
    client is a task, so both go through an
    :class:`~vibe.core.resource_registry.AsyncThrowTarget`: the exception is
    recorded and the task cancelled, from whatever thread throws, and the
    block's ``CancelledError`` is raised as the recorded exception. The
    watcher's failure arrives as ``ExceptionInLinkedThread
    "ChainSync.Client.rejectInvalidBlocks" (InvalidBlock ...)``, as in
    Haskell; the consensus rethrow policy looks through the wrapper either
    way (``RethrowPolicy.hs:117-122``,
    :func:`vibe.cardano.node.static_peers.shuts_down_node`).

    The handle is inserted as ``withCSJCallbacks``'s ``insertHandle`` does
    (C:430-433): one ``atomicallyWithMonotonicTime`` that reads
    ``get_gsm_state`` (the kernel's ``getGsmState``, "only used at startup",
    C:356-357), updates the LoP bucket's configuration for that state and
    time, and adds the handle. The handle's ``cschOnGsmStateChanged`` is the
    same update (C:425), which the kernel's ``writeGsmState`` calls on every
    transition (NodeKernel.hs:318-323).

    The LoP bucket is disabled and CSJ is ``CSJDisabled``: jumping state
    ``Disengaged DisengagedDone``, jump info ``Nothing``. With
    ``ChainSyncLoPBucketDisabled`` (Praos mode) every GSM state gives
    ``LeakyBucket.dummyConfig`` (C:495), so the LoP update is a no-op here;
    the bucket itself is M7.7.14b's.

    Haskell: ``bracketChainSyncClient`` (C:342-497): ``withWatcher
    "ChainSync.Client.rejectInvalidBlocks"`` (C:381-384) inside the
    ``CSJDisabled`` arm of ``withCSJCallbacks`` (C:418-435), and
    ``invalidBlockWatcher`` (C:463-469).
    """
    from vibe.core.resource_registry import AsyncThrowTarget, with_watcher_async
    from vibe.core.stm import TVar

    state = TVar(initial_chain_sync_state())
    target = AsyncThrowTarget()

    def gdd_kill() -> None:
        """``throwTo tid DensityTooLow``: safe from any thread."""
        target.throw_to(DensityTooLow())

    def update_lop_bucket_config(_tx: Transaction, _gsm_state: GsmState, _time: int) -> None:
        """``updateLopBucketConfig lopBucket gsmState time`` (C:471-478).

        ``LeakyBucket.updateConfig`` to ``lopBucketConfig gsmState``, which is
        ``dummyConfig`` for every state when the bucket is disabled (C:482-497,
        ``ChainSyncLoPBucketDisabled``, the Praos-mode default): the dummy
        handlers ignore it (``execAgainstBucket'``, C:377). M7.7.14b ports the
        enabled bucket.
        """

    handle = ChainSyncClientHandle(
        csch_gdd_kill=gdd_kill,
        csch_on_gsm_state_changed=update_lop_bucket_config,
        csch_state=state,
        csch_jumping=TVar(Disengaged(DisengagedInitState.DISENGAGED_DONE)),
        csch_jump_info=TVar(None),
    )

    def modify(f: Callable[[Any], Any]) -> None:
        atomically(lambda tx: tx.write(state, f(tx.read(state))))

    view = ChainSyncStateView(
        csv_set_candidate=lambda c: modify(lambda s: dataclasses.replace(s, cs_candidate=c)),
        csv_set_latest_slot=lambda ls: modify(lambda s: dataclasses.replace(s, cs_latest_slot=ls)),
        csv_idling=Idling(
            idling_start=lambda: modify(lambda s: dataclasses.replace(s, cs_idling=True)),
            idling_stop=lambda: modify(lambda s: dataclasses.replace(s, cs_idling=False)),
        ),
        csv_lop_bucket=LoPBucket(),
    )
    get_is_invalid_block = chain_db_view.get_is_invalid_block
    if get_is_invalid_block is None:
        raise ValueError("bracket_chain_sync_client needs the ChainDbView's getIsInvalidBlock")
    watcher = invalid_block_rejector(
        tracer,
        version,
        pipelining,
        get_is_invalid_block,
        lambda: atomically(lambda tx: tx.read(state).cs_candidate),
    )

    def insert_handle(tx: Transaction, time: int) -> None:
        """``insertHandle`` (C:430-433)."""
        gsm_state = get_gsm_state(tx)
        update_lop_bucket_config(tx, gsm_state, time)
        var_handles.cschc_add_handle(tx, peer, handle)

    atomically_with_monotonic_time(insert_handle)
    try:
        try:
            async with with_watcher_async(REJECT_INVALID_BLOCKS_LABEL, watcher, target):
                yield view
        except asyncio.CancelledError:
            target.reraise()
            raise
    finally:
        target.close()
        atomically(lambda tx: var_handles.cschc_remove_handle(tx, peer))


# ---------------------------------------------------------------------------
# The client
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _FindIntersection:
    """Continue with ``findIntersectionTop best mkResult``."""

    best_block_no: BlockNo
    mk_result: Callable[[Tip, Tip], ChainSyncClientResult]


@dataclass(frozen=True, slots=True)
class _Known:
    """Continue with ``knownIntersectionStateTop theirTip`` from ``kis``."""

    kis: KnownIntersectionState
    their_tip: Tip


_Step = _FindIntersection | _Known | ChainSyncClientResult


class _Client:
    """One run of ``chainSyncClient`` over a :class:`ProtocolRunner`."""

    def __init__(
        self, cfg: ConfigEnv, dyn: DynamicEnv, runner: ProtocolRunner[ChainSyncState]
    ) -> None:
        self.cfg = cfg
        self.dyn = dyn
        self.runner = runner
        self.trace = cfg.tracer

    async def run(self) -> ChainSyncClientResult:
        """``continueWithState () $ findIntersectionTop ... (BlockNo 0) (ForkTooDeep GenesisPoint)`` (C:868-876)."""
        step: _Step = _FindIntersection(0, lambda our, their: ForkTooDeep(Origin(), our, their))
        while True:
            if isinstance(step, ChainSyncClientResult):
                return step
            if isinstance(step, _FindIntersection):
                step = await self._find_intersection(step.best_block_no, step.mk_result)
            else:
                step = await self._known_intersection(step.kis, step.their_tip)

    def _trace_exception(self, exc: ChainSyncClientException) -> None:
        """``traceException`` (C:906-910): trace, then rethrow (the caller re-raises)."""
        self.trace(TraceException(exc))

    # -- InternalEnv ------------------------------------------------------------

    async def _terminate(self, result: ChainSyncClientResult) -> ChainSyncClientResult:
        """``terminate``: trace and send ``MsgDone`` (C:937-942)."""
        self.trace(TraceTermination(result))
        await self.runner.send_message(CsMsgDone())
        return result

    async def _terminate_after_drain(self, result: ChainSyncClientResult) -> ChainSyncClientResult:
        """``terminateAfterDrain`` (C:901-905)."""
        await self._drain_the_pipe()
        return await self._terminate(result)

    async def _drain_the_pipe(self) -> None:
        """Collect and drop every outstanding reply, after ``idlingStop`` (C:912-935).

        Each pipelined request's receiver keeps its ``MsgAwaitReply`` action.
        """
        self.dyn.idling.idling_stop()
        while True:
            n = self.runner.outstanding
            self.trace(TraceDrainingThePipe(n))
            if n == 0:
                return
            await self._collect_reply(None)

    def _intersects_with_current_chain(
        self, kis: KnownIntersectionState
    ) -> NoLongerIntersects | StillIntersects[Any]:
        """Re-read our chain; trim the candidate to its anchor while it still intersects.

        Haskell: ``intersectsWithCurrentChain`` (C:944-993). Read-only.
        """
        our_frag2 = self.cfg.chain_db_view.get_current_chain()
        if kis.our_frag.head_point() == our_frag2.head_point():
            return StillIntersects(None, kis)
        intersection = our_frag2.intersection_point(kis.their_frag)
        if intersection is not None:
            split = kis.their_frag.split_after_point(our_frag2.anchor_point())
            if split is not None:
                trimmed = split[1]
                return StillIntersects(
                    None,
                    assert_known_intersection_invariants(
                        KnownIntersectionState(
                            most_recent_intersection=intersection,
                            our_frag=our_frag2,
                            their_frag=trimmed,
                            their_header_state_history=kis.their_header_state_history.trim(
                                trimmed.length()
                            ),
                            k_best_block_no=kis.k_best_block_no,
                        )
                    ),
                )
        return NoLongerIntersects()

    # -- findIntersectionTop ------------------------------------------------------

    async def _find_intersection(
        self, u_best_block_no: BlockNo, mk_result: Callable[[Tip, Tip], ChainSyncClientResult]
    ) -> _Step:
        """Offer the ``mkOffsets`` points of our *current* chain (C:1050-1088)."""
        view = self.cfg.chain_db_view
        # ``atomically $ (,) <$> getCurrentChain <*> getHeaderStateHistory`` (C:1050-1056).
        if view.get_current_chain_and_header_state_history is not None:
            our_frag, history = view.get_current_chain_and_header_state_history()
        else:
            our_frag = view.get_current_chain()
            history = view.get_header_state_history()
        offsets = mk_offsets(self.cfg.security_param, our_frag.length())
        points = our_frag.select_points(offsets)
        uis = UnknownIntersectionState(our_frag, history, u_best_block_no)
        await self.runner.send_message(CsMsgFindIntersect(points))
        reply = await self.runner.recv_message()
        if isinstance(reply, CsMsgIntersectFound):
            return self._intersect_found(reply.point, reply.tip, uis)
        assert isinstance(reply, CsMsgIntersectNotFound)
        return await self._terminate(mk_result(our_tip_from_chain(our_frag), reply.tip))

    def _intersect_found(
        self, intersection: PointOrOrigin, their_tip: Tip, uis: UnknownIntersectionState
    ) -> _Step:
        """Roll our fragment back to the intersection: the first candidate (C:1086-1158)."""
        our_frag = uis.our_frag
        self.trace(TraceFoundIntersection(intersection, our_tip_from_chain(our_frag), their_tip))
        try:
            r = attempt_rollback(
                intersection,
                with_time(our_frag, uis.our_header_state_history),
                uis.our_header_state_history,
            )
            if r is None:
                raise InvalidIntersection(intersection, our_tip_from_chain(our_frag), their_tip)
        except ChainSyncClientException as exc:
            self._trace_exception(exc)
            raise
        their_frag, their_history, _ = r
        kis = assert_known_intersection_invariants(
            KnownIntersectionState(
                most_recent_intersection=intersection,
                our_frag=our_frag,
                their_frag=their_frag,
                their_header_state_history=their_history,
                k_best_block_no=uis.u_best_block_no,
            )
        )
        self.dyn.set_candidate(their_frag)
        self.dyn.set_latest_slot(their_frag.head_slot())
        return _Known(kis, their_tip)

    # -- knownIntersectionStateTop --------------------------------------------------

    async def _known_intersection(self, kis: KnownIntersectionState, their_tip: Tip) -> _Step:
        """``nextStep mkPipelineDecision0 Zero`` and its loop (C:1197-1625)."""
        mk = self.cfg.mk_pipeline_decision0
        while True:
            # nextStep (C:1258-1298): the control message, then CSJ's next
            # instruction, which is RunNormally without CSJ.
            if self.dyn.control_message() is ControlMessage.TERMINATE:
                return await self._terminate_after_drain(AskedToTerminate())
            self.dyn.lop_bucket.lb_pause()
            self.dyn.lop_bucket.lb_resume()
            msg, mk = await self._request_next(kis, mk, their_tip)
            # handleNext (C:1450-1474)
            self.dyn.idling.idling_stop()
            self.dyn.lop_bucket.lb_resume()
            if isinstance(msg, CsMsgRollForward):
                self.trace(TraceDownloadedHeader(msg.header))
                step = await self._roll_forward(kis, msg.header, msg.tip)
            else:
                assert isinstance(msg, CsMsgRollBackward)
                self.trace(TraceRolledBack(msg.point))
                step = await self._roll_backward(kis, msg.point, msg.tip)
            if not isinstance(step, _Known):
                return step
            kis, their_tip = step.kis, step.their_tip

    async def _request_next(
        self, kis: KnownIntersectionState, mk: MkPipelineDecision, their_tip: Tip
    ) -> tuple[CsMsgRollForward | CsMsgRollBackward, MkPipelineDecision]:
        """``requestNext``: pipeline per the decision until a reply is taken (C:1386-1448).

        ``Pipeline`` and ``CollectOrPipeline`` with nothing ready send one more
        request and decide again with the same tips (Haskell recurses into
        ``requestNext``, not ``nextStep``).
        """
        cand_tip_block_no = kis.their_frag.head_block_no()
        their_tip_block_no = get_tip_block_no(their_tip)
        while True:
            decision, mk2 = run_pipeline_decision(
                mk, self.runner.outstanding, cand_tip_block_no, their_tip_block_no
            )
            mk = mk2
            if decision is PipelineDecision.REQUEST:
                await self.runner.send_message(CsMsgRequestNext())
                msg = await self.runner.recv_message()
                if isinstance(msg, CsMsgAwaitReply):
                    self._on_msg_await_reply(kis)
                    msg = await self.runner.recv_message()
                return msg, mk  # type: ignore[return-value]
            if decision is PipelineDecision.PIPELINE:
                await self.runner.send_pipelined(CsMsgRequestNext())
                continue
            if decision is PipelineDecision.COLLECT_OR_PIPELINE:
                ready = self._try_collect_reply(kis)
                if ready is None:
                    await self.runner.send_pipelined(CsMsgRequestNext())
                    continue
                return ready, mk
            return await self._collect_reply(kis), mk

    def _on_msg_await_reply(self, kis: KnownIntersectionState | None) -> None:
        """``onMsgAwaitReply`` (C:1401-1411): historicity, ``idlingStart``, ``lbPause``."""
        if kis is not None:
            self._judge(
                HistoricalChainSyncMessage.HISTORICAL_MSG_AWAIT_REPLY,
                kis.their_header_state_history.current(),
            )
        self.dyn.idling.idling_start()
        self.dyn.lop_bucket.lb_pause()

    def _judge(self, msg: HistoricalChainSyncMessage, state: HeaderStateWithTime[Any]) -> None:
        try:
            self.cfg.historicity_check(msg, state)
        except ChainSyncClientException:
            raise
        except Exception as exc:
            raise HistoricityError(exc) from exc

    async def _collect_reply(
        self, kis: KnownIntersectionState | None
    ) -> CsMsgRollForward | CsMsgRollBackward:
        """``CollectResponse Nothing``: wait for the oldest reply."""
        msg = await self.runner.collect()
        if isinstance(msg, CsMsgAwaitReply):
            self._on_msg_await_reply(kis)
            msg = await self.runner.collect()
        return msg  # type: ignore[return-value]

    def _try_collect_reply(
        self, kis: KnownIntersectionState
    ) -> CsMsgRollForward | CsMsgRollBackward | None:
        """``CollectResponse (Just k')``: the oldest reply if it is complete, else ``None``.

        A queued ``MsgAwaitReply`` is handled now (Haskell runs its action in
        the receiver as it arrives); the reply is then complete only if its
        roll forward or backward is queued too.
        """
        msg = self.runner.try_collect()
        if isinstance(msg, CsMsgAwaitReply):
            self._on_msg_await_reply(kis)
            msg = self.runner.try_collect()
        return msg  # type: ignore[return-value]

    # -- rollForward / rollBackward -------------------------------------------------

    async def _roll_forward(self, kis: KnownIntersectionState, hdr: Any, their_tip: Tip) -> _Step:
        """Process a header (C:1484-1530)."""
        checks = self.cfg.header_checks
        try:
            arrival = await checks.record_header_arrival(hdr)
            arrival_time = time.monotonic()
            slot = block_slot(hdr)
            checks.check_known_invalid(hdr)
            self.dyn.set_latest_slot(slot)
            # ``pauseBucket``: the LoP bucket is paused for all of ``checkTime`` (C:1726, 1886-1895).
            self.dyn.lop_bucket.lb_pause()
            try:
                r = await checks.check_time(
                    kis, arrival, slot, self._intersects_with_current_chain, self.trace
                )
            finally:
                self.dyn.lop_bucket.lb_resume()
            if isinstance(r, NoLongerIntersects):
                await self._drain_the_pipe()
                return _FindIntersection(
                    kis.k_best_block_no, lambda our, their: NoMoreIntersection(our, their)
                )
            ledger_view, slot_time = r.value
            kis2 = self._check_valid(hdr, slot_time, their_tip, r.kis, ledger_view)
            kis3 = self._check_lop(hdr, kis2)
        except ChainSyncClientException as exc:
            self._trace_exception(exc)
            raise
        self.dyn.set_candidate(kis3.their_frag)
        self.dyn.header_metrics_tracer(slot, arrival_time)
        return _Known(kis3, their_tip)

    def _check_valid(
        self,
        hdr: Any,
        slot_time: Any,
        their_tip: Tip,
        kis: KnownIntersectionState,
        ledger_view: Any,
    ) -> KnownIntersectionState:
        """Validate the header and extend the candidate (C:1900-1965)."""
        hdr_point = block_point(hdr)
        try:
            history2 = self.cfg.header_checks.validate_header(
                ledger_view, hdr, slot_time, kis.their_header_state_history
            )
        except HeaderValidationError as err:
            raise HeaderError(hdr_point, err, our_tip_from_chain(kis.our_frag), their_tip) from err
        their_frag2 = kis.their_frag.add_block(HeaderWithTime(hdr, slot_time))
        # Advance the intersection when our chain has the same header next (C:1941-1950).
        successor = kis.our_frag.successor_block(kis.most_recent_intersection)
        if successor is not None and block_hash(successor) == block_hash(hdr):
            mri = hdr_point
        else:
            mri = kis.most_recent_intersection
        self.trace(TraceValidatedHeader(hdr))
        return assert_known_intersection_invariants(
            KnownIntersectionState(
                most_recent_intersection=mri,
                our_frag=kis.our_frag,
                their_frag=their_frag2,
                their_header_state_history=history2,
                k_best_block_no=kis.k_best_block_no,
            )
        )

    def _check_lop(self, hdr: Any, kis: KnownIntersectionState) -> KnownIntersectionState:
        """A LoP token for a better block number than any seen from the peer (C:1972-1998)."""
        if block_no(hdr) > kis.k_best_block_no:
            self.dyn.lop_bucket.lb_grant_token()
            self.trace(TraceGaveLoPToken(True, hdr, kis.k_best_block_no))
            return dataclasses.replace(kis, k_best_block_no=block_no(hdr))
        self.trace(TraceGaveLoPToken(False, hdr, kis.k_best_block_no))
        return kis

    async def _roll_backward(
        self, kis: KnownIntersectionState, point: PointOrOrigin, their_tip: Tip
    ) -> _Step:
        """Roll the candidate back, or end the client if it cannot (C:1529-1625)."""
        try:
            r = attempt_rollback(point, kis.their_frag, kis.their_header_state_history)
            if r is None:
                # Past the candidate's anchor: never adoptable (C:1552-1582).
                return await self._terminate_after_drain(
                    RolledBackPastIntersection(point, our_tip_from_chain(kis.our_frag), their_tip)
                )
            frag2, history2, oldest = r
            if oldest is not None:
                self._judge(HistoricalChainSyncMessage.HISTORICAL_MSG_ROLL_BACKWARD, oldest)
        except ChainSyncClientException as exc:
            self._trace_exception(exc)
            raise
        # The intersection moves back to the rollback point if that is on our
        # fragment; otherwise it was already before it (C:1593-1606).
        if kis.our_frag.within_fragment_bounds(point):
            mri = point
        else:
            mri = kis.most_recent_intersection
        kis2 = assert_known_intersection_invariants(
            KnownIntersectionState(
                most_recent_intersection=mri,
                our_frag=kis.our_frag,
                their_frag=frag2,
                their_header_state_history=history2,
                k_best_block_no=kis.k_best_block_no,
            )
        )
        self.dyn.set_candidate(frag2)
        self.dyn.set_latest_slot(point_slot(point))
        return _Known(kis2, their_tip)


async def chain_sync_client(
    cfg: ConfigEnv,
    dyn: DynamicEnv,
    channel: object,
    *,
    time_limits: ProtocolTimeLimitsWithRnd | None = None,
    rnd: random.Random | None = None,
) -> ChainSyncClientResult:
    """Run the ChainSync client on a mux channel until it ends.

    Returns the :class:`ChainSyncClientResult` of a graceful end (``MsgDone``
    sent); raises a :class:`ChainSyncClientException`, or the driver's
    ``ExceededSizeLimit``/``ExceededTimeLimit``/``DecoderFailure``, otherwise.
    The driver enforces ``byteLimitsChainSync`` and the given time limits, as
    ``runPipelinedPeerWithLimitsRnd`` does with ``chainSyncTimeouts
    peerTrustable`` (ouroboros-consensus
    ``.../Ouroboros/Consensus/Network/NodeToNode.hs:835-841``).

    Args:
        time_limits: the limits ``aChainSyncClient`` passes the driver:
            ``chainSyncTimeouts peerTrustable``, the ``mkApps`` argument
            (NodeToNode.hs:785-787, :840) that the node builds as
            ``timeLimitsChainSync llrnChainSyncIdleTimeout``
            (``.../Ouroboros/Consensus/Node.hs:700``). ``None`` is that
            node's limits for a peer that is not trustable:
            ``time_limits_chain_sync(DEFAULT_CHAIN_SYNC_IDLE_TIMEOUT, False)``.
        rnd: the generator the ``StMustReply`` draws start from
            (``chainSyncRng``, NodeToNode.hs:796, :837).

    Haskell: ``chainSyncClient`` (C:856-998).
    """
    if time_limits is None:
        time_limits = time_limits_chain_sync(DEFAULT_CHAIN_SYNC_IDLE_TIMEOUT, False)
    runner: ProtocolRunner[ChainSyncState] = ProtocolRunner(
        role=PeerRole.Initiator,
        protocol=ChainSyncProtocol(),
        codec=ChainSyncClientCodec(cfg.read_header),
        channel=channel,
        size_limits=byte_limits_chain_sync(),
        time_limits=time_limits,
        rnd=rnd,
    )
    try:
        return await _Client(cfg, dyn, runner).run()
    finally:
        await runner.aclose()
