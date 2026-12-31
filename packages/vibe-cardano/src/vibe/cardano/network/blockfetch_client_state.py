"""Block-fetch client state: the records the fetch decision reads, and the STM
functions the fetch client and the decision update them with.

Haskell counterparts (ouroboros-network at the pin, ``vendor/ouroboros-network``):

* ``Ouroboros.Network.BlockFetch.ClientState``
  (ouroboros-network/lib/Ouroboros/Network/BlockFetch/ClientState.hs, ``CS``
  below): the context and policy records (:66-86), ``FetchClientStateVars``
  with ``newFetchClientStateVars`` and ``readFetchClientState`` (:96-139),
  ``PeerFetchStatus`` (:145-182), ``IsIdle`` (:186-192), ``PeerFetchInFlight``
  (:198-244), the in-flight updates ``addHeadersInFlight`` /
  ``deleteHeader(s)InFlight`` (:252-323), ``FetchRequest`` and its
  ``Semigroup`` (:326-359), ``TraceFetchClientState`` (:368-436), the six
  state-changing actions ``addNewFetchRequest``, ``acknowledgeFetchRequest``,
  ``startedFetchBatch``, ``completeBlockDownload``, ``completeFetchBatch`` and
  ``rejectedFetchBatch`` (:484-694), the status policies (:703-742) and the
  ``TFetchRequestVar`` (:760-792).
* ``TMergeVar`` (ouroboros-network/lib/Control/Concurrent/Class/MonadSTM/Strict/TMergeVar.hs:20-48).
* ``timeoutWithControlMessage`` (ouroboros-network/api/lib/Ouroboros/Network/ControlMessage.hs:35-55).
* ``PeerFetchInFlightLimits`` lives in ``Ouroboros.Network.BlockFetch.DeltaQ``
  (ouroboros-network/lib/Ouroboros/Network/BlockFetch/DeltaQ.hs:28-32); it is
  a plain record, so it sits with the others here.

``SizeInBytes`` is a ``Word32`` (ouroboros-network/api/lib/Ouroboros/Network/
SizeInBytes.hs:17-22): byte counts are ``int`` values in ``[0, 2**32)`` and
every sum and difference wraps as ``Word32`` arithmetic does.
``peerFetchReqsInFlight`` is a ``Word`` (64 bits) and wraps the same way.
The node is built with ``ouroboros-network -asserts`` (the 11.2.4 freeze file,
``infra/ledger-oracle/cabal.project.freeze``), so the library's ``assert``
calls are compiled out; :data:`ASSERTIONS` turns the same checks on for tests.

The shared variables are :class:`vibe.core.stm.TVar` s, so the decision
(M7.7.12) can read them inside its own transactions, as Haskell's
``readFetchClientState`` is an ``STM`` action. Every action that is an
``atomically`` block in Haskell is one :func:`vibe.core.stm.atomically` call
here, followed by the trace, in Haskell's order. Waiting for a request
(``takeTMergeVar`` under ``timeoutWithControlMessage``) is the one blocking
transaction: :func:`acknowledge_fetch_request` awaits it without blocking the
event loop (see :class:`TFetchRequestVar`).
"""

from __future__ import annotations

import asyncio
import contextlib
import enum
from collections.abc import Awaitable, Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from vibe.cardano.network.anchored_fragment import AnchoredFragment
from vibe.cardano.network.block import (
    NO_MAX_SLOT_NO,
    ChainRange,
    HasHeader,
    MaxSlotNo,
    Origin,
    Point,
    block_point,
)
from vibe.cardano.network.peer_gsv import PeerGSV
from vibe.core.resource_registry import MaskedLock
from vibe.core.stm import RetryTransaction, Transaction, TVar, atomically

if TYPE_CHECKING:
    from vibe.cardano.network.chainsync_client import ControlMessage

# Haskell counterpart: Ouroboros.Network.BlockFetch.ClientState. An implementation module, not a
# §2.2 contract, so no ``__haskell_api__`` marker.

__all__ = [
    "ASSERTIONS",
    "AcknowledgedFetchRequest",
    "AddedFetchRequest",
    "ClientTerminating",
    "CompletedBlockFetch",
    "CompletedFetchBatch",
    "FetchClientContext",
    "FetchClientPolicy",
    "FetchClientStateVars",
    "INITIAL_PEER_FETCH_IN_FLIGHT",
    "RejectedFetchBatch",
    "SendFetchRequest",
    "StartedFetchBatch",
    "TFetchRequestVar",
    "TMergeVar",
    "TraceFetchClientState",
    "TraceLabelPeer",
    "WORD_MASK",
    "acknowledge_fetch_request",
    "add_headers_in_flight",
    "add_new_fetch_request",
    "busy_if_over_high_watermark",
    "complete_block_download",
    "complete_fetch_batch",
    "delete_header_in_flight",
    "delete_headers_in_flight",
    "fetch_request_max_slot_no",
    "idle_if",
    "new_fetch_client_state_vars",
    "read_fetch_client_state",
    "ready_if_under_low_watermark",
    "rejected_fetch_batch",
    "started_fetch_batch",
    "update_current_status",
    "PEER_FETCH_STATUS_ABERRANT",
    "PEER_FETCH_STATUS_BUSY",
    "PEER_FETCH_STATUS_SHUTDOWN",
    "PEER_FETCH_STATUS_STARTING",
    "FetchRequest",
    "IsIdle",
    "PeerFetchInFlight",
    "PeerFetchInFlightLimits",
    "PeerFetchStatus",
    "PeerFetchStatusAberrant",
    "PeerFetchStatusBusy",
    "PeerFetchStatusReady",
    "PeerFetchStatusShutdown",
    "PeerFetchStatusStarting",
    "WORD32_MASK",
]

H = TypeVar("H", bound=HasHeader)
P = TypeVar("P")
E = TypeVar("E")

#: ``SizeInBytes`` is a ``Word32``: arithmetic on it wraps modulo ``2**32``.
WORD32_MASK: int = 0xFFFFFFFF

#: ``Word`` (``peerFetchReqsInFlight``) is 64 bits on the node's platforms.
WORD_MASK: int = (1 << 64) - 1

#: Haskell's ``assert`` in ``ClientState`` (compiled out: ``ouroboros-network
#: -asserts`` in the 11.2.4 build plan). Off, as in the node; tests turn it on
#: to check the preconditions the library states.
ASSERTIONS = False


def _assert(cond: bool, what: str) -> None:
    if ASSERTIONS and not cond:
        raise AssertionError(what)


class IsIdle(enum.Enum):
    """Whether the mini-protocol instance is in its ``Idle`` state.

    Haskell: ``data IsIdle = IsIdle | IsNotIdle`` (ClientState.hs:186-188).
    """

    IS_IDLE = "IsIdle"
    IS_NOT_IDLE = "IsNotIdle"


def idle_if(b: bool) -> IsIdle:
    """Haskell: ``idleIf`` (ClientState.hs:191-192)."""
    return IsIdle.IS_IDLE if b else IsIdle.IS_NOT_IDLE


class _Nullary:
    """A nullary ``PeerFetchStatus`` constructor: one instance per subclass."""

    __slots__ = ()
    _instances: dict[type, _Nullary] = {}

    def __new__(cls) -> _Nullary:
        inst = _Nullary._instances.get(cls)
        if inst is None:
            inst = super().__new__(cls)
            _Nullary._instances[cls] = inst
        return inst

    def __repr__(self) -> str:
        return type(self).__name__

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self)

    def __hash__(self) -> int:
        return hash(type(self).__name__)


class PeerFetchStatusShutdown(_Nullary):
    """The peer's fetch thread is shutting down (ClientState.hs:146-151)."""

    __slots__ = ()


class PeerFetchStatusStarting(_Nullary):
    """Block fetch is waiting on the peer's chain-sync (ClientState.hs:153-154)."""

    __slots__ = ()


class PeerFetchStatusAberrant(_Nullary):
    """The peer missed a soft response deadline (ClientState.hs:156-166)."""

    __slots__ = ()


class PeerFetchStatusBusy(_Nullary):
    """The peer is above its low watermark and takes no new requests (ClientState.hs:168-176)."""

    __slots__ = ()


@dataclass(frozen=True, slots=True)
class PeerFetchStatusReady:
    """The peer is ready for new requests.

    Haskell: ``PeerFetchStatusReady (Set (Point header)) IsIdle``
    (ClientState.hs:178-182).

    Attributes:
        blocks_in_flight: the points of the blocks in flight.
        is_idle: whether the protocol instance is idle.
    """

    blocks_in_flight: frozenset[Point]
    is_idle: IsIdle


PEER_FETCH_STATUS_SHUTDOWN = PeerFetchStatusShutdown()
PEER_FETCH_STATUS_STARTING = PeerFetchStatusStarting()
PEER_FETCH_STATUS_ABERRANT = PeerFetchStatusAberrant()
PEER_FETCH_STATUS_BUSY = PeerFetchStatusBusy()

#: Haskell ``data PeerFetchStatus header`` (ClientState.hs:145-183, ``deriving Eq``).
type PeerFetchStatus = (
    PeerFetchStatusShutdown
    | PeerFetchStatusStarting
    | PeerFetchStatusAberrant
    | PeerFetchStatusBusy
    | PeerFetchStatusReady
)


@dataclass(frozen=True, slots=True)
class PeerFetchInFlight:
    """What is in flight with one peer.

    Haskell: ``data PeerFetchInFlight header`` (ClientState.hs:198-235).

    Attributes:
        reqs_in_flight: ``peerFetchReqsInFlight`` (``Word``): requests, not blocks.
        bytes_in_flight: ``peerFetchBytesInFlight`` (``SizeInBytes``).
        blocks_in_flight: ``peerFetchBlocksInFlight``: the points in flight.
        max_slot_no: ``peerFetchMaxSlotNo``: the highest slot that has *ever*
            been in flight with this peer.
    """

    reqs_in_flight: int
    bytes_in_flight: int
    blocks_in_flight: frozenset[Point]
    max_slot_no: MaxSlotNo


#: ``initialPeerFetchInFlight`` (ClientState.hs:237-244).
INITIAL_PEER_FETCH_IN_FLIGHT = PeerFetchInFlight(
    reqs_in_flight=0,
    bytes_in_flight=0,
    blocks_in_flight=frozenset(),
    max_slot_no=NO_MAX_SLOT_NO,
)


@dataclass(frozen=True, slots=True)
class PeerFetchInFlightLimits:
    """The bytes-in-flight watermarks of one peer.

    Haskell: ``data PeerFetchInFlightLimits`` (DeltaQ.hs:28-32); computed by
    ``calculatePeerFetchInFlightLimits``
    (:func:`vibe.cardano.network.blockfetch_decision.calculate_peer_fetch_in_flight_limits`).

    Attributes:
        in_flight_bytes_high_watermark: ``inFlightBytesHighWatermark``.
        in_flight_bytes_low_watermark: ``inFlightBytesLowWatermark``.
    """

    in_flight_bytes_high_watermark: int
    in_flight_bytes_low_watermark: int


@dataclass(frozen=True, slots=True)
class FetchRequest(Generic[H]):
    """A fetch request: one range request per fragment.

    Haskell: ``newtype FetchRequest header = FetchRequest
    { fetchRequestFragments :: [AnchoredFragment header] }`` (ClientState.hs:326-328).

    Attributes:
        fragments: ``fetchRequestFragments``.
    """

    fragments: tuple[AnchoredFragment[H], ...]

    def __add__(self, other: FetchRequest[H]) -> FetchRequest[H]:
        """The ``Semigroup``: join the last fragment of ``self`` to the first of
        ``other`` when they touch (``AF.join``), else append the lists.

        Haskell: ``instance Semigroup (FetchRequest header)`` (ClientState.hs:348-354).
        """
        afs, bfs = self.fragments, other.fragments
        if afs and bfs:
            f = afs[-1].join(bfs[0])
            if f is not None:
                return FetchRequest(afs[:-1] + (f,) + bfs[1:])
        return FetchRequest(afs + bfs)


def fetch_request_max_slot_no(req: FetchRequest[Any]) -> MaxSlotNo:
    """The highest head slot of the request's fragments (``NoMaxSlotNo`` if none has a block).

    Haskell: ``fetchRequestMaxSlotNo`` (ClientState.hs:356-359): ``foldl' max
    NoMaxSlotNo . map MaxSlotNo . mapMaybe (withOriginToMaybe . AF.headSlot)``.
    """
    out = NO_MAX_SLOT_NO
    for af in req.fragments:
        slot = af.head_slot()
        if not isinstance(slot, Origin):
            out = max(out, MaxSlotNo(slot=slot))
    return out


def _request_headers(req: FetchRequest[H]) -> Iterable[H]:
    for fragment in req.fragments:
        yield from fragment.to_oldest_first()


# ---------------------------------------------------------------------------
# In-flight updates (pure)
# ---------------------------------------------------------------------------


def add_headers_in_flight(
    block_fetch_size: Callable[[H], int],
    old_req: FetchRequest[H] | None,
    added_req: FetchRequest[H],
    merged_req: FetchRequest[H],
    inflight: PeerFetchInFlight,
) -> PeerFetchInFlight:
    """Account for ``added_req`` (``old <> added = merged``).

    The request count changes by the *difference* in fragments between the
    merged and the old request (a merge can join two ranges into one); bytes
    and blocks are those of the added request, which the precondition says
    are all new.

    Haskell: ``addHeadersInFlight`` (ClientState.hs:252-297). The precondition
    is an ``assert`` (:264-266).
    """
    added = list(_request_headers(added_req))
    _assert(
        all(block_point(h) not in inflight.blocks_in_flight for h in added),
        "addHeadersInFlight: a requested block is already in flight",
    )
    old_n = 0 if old_req is None else len(old_req.fragments)
    reqs = (inflight.reqs_in_flight + len(merged_req.fragments) - old_n) & WORD_MASK
    nbytes = inflight.bytes_in_flight
    for h in added:
        nbytes = (nbytes + block_fetch_size(h)) & WORD32_MASK
    return PeerFetchInFlight(
        reqs_in_flight=reqs,
        bytes_in_flight=nbytes,
        blocks_in_flight=inflight.blocks_in_flight | frozenset(block_point(h) for h in added),
        max_slot_no=max(inflight.max_slot_no, fetch_request_max_slot_no(added_req)),
    )


def delete_header_in_flight(
    block_fetch_size: Callable[[H], int], header: H, inflight: PeerFetchInFlight
) -> PeerFetchInFlight:
    """Remove one delivered or rejected block from the in-flight set and bytes.

    Haskell: ``deleteHeaderInFlight`` (ClientState.hs:299-313); the two
    ``assert`` s (:305-306) are compiled out, so a block that is not in flight
    is a no-op on the set and the bytes wrap as ``Word32``.
    """
    size = block_fetch_size(header)
    pt = block_point(header)
    _assert(inflight.bytes_in_flight >= size, "deleteHeaderInFlight: bytes underflow")
    _assert(pt in inflight.blocks_in_flight, "deleteHeaderInFlight: block not in flight")
    return PeerFetchInFlight(
        reqs_in_flight=inflight.reqs_in_flight,
        bytes_in_flight=(inflight.bytes_in_flight - size) & WORD32_MASK,
        blocks_in_flight=inflight.blocks_in_flight - {pt},
        max_slot_no=inflight.max_slot_no,
    )


def delete_headers_in_flight(
    block_fetch_size: Callable[[H], int], headers: Iterable[H], inflight: PeerFetchInFlight
) -> PeerFetchInFlight:
    """Haskell: ``deleteHeadersInFlight`` (ClientState.hs:315-323): a left fold of
    :func:`delete_header_in_flight`.
    """
    for h in headers:
        inflight = delete_header_in_flight(block_fetch_size, h, inflight)
    return inflight


# ---------------------------------------------------------------------------
# Status policies
# ---------------------------------------------------------------------------


def busy_if_over_high_watermark(
    limits: PeerFetchInFlightLimits, inflight: PeerFetchInFlight
) -> PeerFetchStatus:
    """Busy at or above the high watermark, else ready.

    Haskell: ``busyIfOverHighWatermark`` (ClientState.hs:720-729).
    """
    if inflight.bytes_in_flight >= limits.in_flight_bytes_high_watermark:
        return PEER_FETCH_STATUS_BUSY
    return PeerFetchStatusReady(inflight.blocks_in_flight, idle_if(inflight.reqs_in_flight == 0))


def ready_if_under_low_watermark(
    limits: PeerFetchInFlightLimits, inflight: PeerFetchInFlight
) -> PeerFetchStatus:
    """Ready at or below the low watermark, else busy.

    Between the two watermarks the status is decided by which action ran
    last: adding a request only ever makes the peer busy (above the high
    mark), a delivery only ever makes it ready (below the low mark). That is
    the hysteresis that batches new requests.

    Haskell: ``readyIfUnderLowWatermark`` (ClientState.hs:733-742).
    """
    if inflight.bytes_in_flight <= limits.in_flight_bytes_low_watermark:
        return PeerFetchStatusReady(
            inflight.blocks_in_flight, idle_if(inflight.reqs_in_flight == 0)
        )
    return PEER_FETCH_STATUS_BUSY


def update_current_status(
    tx: Transaction,
    decide_current_status: Callable[[PeerFetchInFlight], PeerFetchStatus],
    status_var: TVar,
    inflight: PeerFetchInFlight,
) -> PeerFetchStatus:
    """Write the decided status, only if it changed (no spurious wake-ups).

    Haskell: ``updateCurrentStatus`` (ClientState.hs:703-716), an ``STM`` action.
    """
    new = decide_current_status(inflight)
    if new != tx.read(status_var):
        tx.write(status_var, new)
    return new


# ---------------------------------------------------------------------------
# TMergeVar and TFetchRequestVar
# ---------------------------------------------------------------------------


class _Empty:
    __slots__ = ()

    def __repr__(self) -> str:
        return "<empty>"


_EMPTY = _Empty()


class TMergeVar:
    """A one-place variable whose write merges with the value already there.

    ``take`` empties it (and ``retry``-es when empty); ``write`` never blocks:
    into an empty var it puts the value, otherwise it stores ``old <> new``.
    The merge is a function argument (Haskell's ``Semigroup`` constraint).

    Haskell: ``newtype TMergeVar m a = TMergeVar (StrictTMVar m a)``,
    ``newTMergeVar``, ``writeTMergeVar``, ``takeTMergeVar`` and
    ``tryReadTMergeVar`` (TMergeVar.hs:20-48).
    """

    __slots__ = ("_tvar", "_merge")

    def __init__(self, merge: Callable[[Any, Any], Any]) -> None:
        self._tvar = TVar(_EMPTY)
        self._merge = merge

    def write(self, tx: Transaction, x: Any) -> Any:
        """``writeTMergeVar``: store ``x`` or ``old <> x``; return what is stored."""
        x0 = tx.read(self._tvar)
        new = x if x0 is _EMPTY else self._merge(x0, x)
        tx.write(self._tvar, new)
        return new

    def take(self, tx: Transaction) -> Any:
        """``takeTMergeVar``: the value, leaving the var empty; ``retry`` if empty."""
        x = tx.read(self._tvar)
        if x is _EMPTY:
            raise RetryTransaction
        tx.write(self._tvar, _EMPTY)
        return x

    def try_read(self, tx: Transaction) -> Any | None:
        """``tryReadTMergeVar``: the value, or ``None`` when empty."""
        x = tx.read(self._tvar)
        return None if x is _EMPTY else x


def _merge_request_triple(
    a: tuple[FetchRequest[Any], PeerGSV, PeerFetchInFlightLimits],
    b: tuple[FetchRequest[Any], PeerGSV, PeerFetchInFlightLimits],
) -> tuple[FetchRequest[Any], PeerGSV, PeerFetchInFlightLimits]:
    # (FetchRequest, Last PeerGSV, Last PeerFetchInFlightLimits): the requests
    # merge, the GSVs and limits keep the newer value (Data.Semigroup.Last).
    return (a[0] + b[0], b[1], b[2])


class TFetchRequestVar:
    """The decision thread's mailbox to one fetch client.

    A :class:`TMergeVar` of ``(FetchRequest, Last PeerGSV, Last
    PeerFetchInFlightLimits)``: the decision may replace (merge into) a
    request until the client takes it.

    Waking the client. The node's STM is thread based, and a transaction that
    ``retry`` s blocks its thread; the client runs on the event loop, so it
    must not. :func:`acknowledge_fetch_request` therefore runs the take as a
    non-blocking transaction and, when it would ``retry``, awaits a wake-up:
    :meth:`write` (called by :func:`add_new_fetch_request` after its commit)
    wakes the waiters, from any thread; a
    :class:`~vibe.cardano.network.control_message.ControlMessageVar` wakes
    them too when it is written (a plain control-message callable, which
    cannot be watched, is re-read by a short poll). This changes when the
    client wakes, never what it reads. The waiter list's lock is a
    :class:`~vibe.core.resource_registry.MaskedLock` (M7.7.12f row 17): the
    decision thread's :meth:`notify` runs unmasked, and with a bare lock a
    cancel landing right after its acquire left the lock held, so the
    client's next :meth:`waiter` blocked for good.

    Haskell: ``type TFetchRequestVar m header`` and
    ``newTFetchRequestVar`` / ``writeTFetchRequestVar`` /
    ``peekTFetchRequestVar`` / ``takeTFetchRequestVar`` (ClientState.hs:760-792).
    """

    __slots__ = ("_var", "_lock", "_waiters")

    def __init__(self) -> None:
        self._var = TMergeVar(_merge_request_triple)
        self._lock = MaskedLock()
        self._waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []

    def write(
        self,
        tx: Transaction,
        req: FetchRequest[Any],
        gsv: PeerGSV,
        limits: PeerFetchInFlightLimits,
    ) -> FetchRequest[Any]:
        """``writeTFetchRequestVar``: merge in the request; return the merged request."""
        merged, _, _ = self._var.write(tx, (req, gsv, limits))
        return merged  # type: ignore[no-any-return]

    def peek(self, tx: Transaction) -> FetchRequest[Any] | None:
        """``peekTFetchRequestVar``: the pending request, if any."""
        x = self._var.try_read(tx)
        return None if x is None else x[0]

    def take(self, tx: Transaction) -> tuple[FetchRequest[Any], PeerGSV, PeerFetchInFlightLimits]:
        """``takeTFetchRequestVar``: take the request with its GSVs and limits; ``retry`` if none."""
        return self._var.take(tx)  # type: ignore[no-any-return]

    # --- waking the asyncio client -----------------------------------------

    def notify(self) -> None:
        """Wake every waiting client (thread safe). Call after a write commits."""
        with self._lock:
            waiters = list(self._waiters)
        for loop, event in waiters:
            if loop.is_closed():
                continue
            loop.call_soon_threadsafe(event.set)

    @contextlib.contextmanager
    def waiter(
        self, control_message: object = None
    ) -> Iterator[Callable[[float], Awaitable[None]]]:
        """Register for :meth:`notify` for the duration of the block.

        Registering *before* the transaction that finds the var empty means a
        write that commits in between still wakes the waiter. The yielded
        coroutine function waits for a wake-up or ``timeout`` seconds.

        A ``control_message`` that can be watched (a
        :class:`~vibe.cardano.network.control_message.ControlMessageVar`) wakes
        the same waiter when it is written, and the wait then has no
        timeout: the transaction reads both variables, as Haskell's
        ``timeoutWithControlMessage`` does, and either change wakes it (m7.7.12d).
        """
        loop = asyncio.get_running_loop()
        event = asyncio.Event()
        entry = (loop, event)
        watch = getattr(control_message, "watch", None)
        with self._lock:
            self._waiters.append(entry)

        async def wait(timeout: float) -> None:
            try:
                await asyncio.wait_for(event.wait(), None if watch is not None else timeout)
            except TimeoutError:
                pass

        try:
            with watch(loop, event) if watch is not None else contextlib.nullcontext():
                yield wait
        finally:
            with self._lock:
                self._waiters.remove(entry)


# ---------------------------------------------------------------------------
# FetchClientStateVars
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FetchClientStateVars:
    """The variables shared between the decision thread and one peer's fetch client.

    Haskell: ``data FetchClientStateVars m header`` (ClientState.hs:97-122).

    Attributes:
        status_var: ``fetchClientStatusVar``: a ``TVar`` of :data:`PeerFetchStatus`;
            its changes trigger new fetch decisions.
        in_flight_var: ``fetchClientInFlightVar``: a ``TVar`` of :class:`PeerFetchInFlight`.
        request_var: ``fetchClientRequestVar``.
    """

    status_var: TVar
    in_flight_var: TVar
    request_var: TFetchRequestVar


def new_fetch_client_state_vars() -> FetchClientStateVars:
    """Fresh variables: nothing in flight, status ``Starting``, no request.

    Haskell: ``newFetchClientStateVars`` (ClientState.hs:124-129).
    """
    return FetchClientStateVars(
        status_var=TVar(PEER_FETCH_STATUS_STARTING),
        in_flight_var=TVar(INITIAL_PEER_FETCH_IN_FLIGHT),
        request_var=TFetchRequestVar(),
    )


def read_fetch_client_state(
    tx: Transaction, state_vars: FetchClientStateVars
) -> tuple[PeerFetchStatus, PeerFetchInFlight, FetchClientStateVars]:
    """Haskell: ``readFetchClientState`` (ClientState.hs:131-139), an ``STM`` action."""
    return tx.read(state_vars.status_var), tx.read(state_vars.in_flight_var), state_vars


# ---------------------------------------------------------------------------
# Policy, context and traces
# ---------------------------------------------------------------------------

B = TypeVar("B")
M = TypeVar("M")


@dataclass(frozen=True, slots=True)
class FetchClientPolicy(Generic[H, B, M]):
    """What the fetch client needs from consensus.

    Haskell: ``data FetchClientPolicy header block matchedBlock m`` (ClientState.hs:80-86).

    Attributes:
        block_fetch_size: ``blockFetchSize`` (``SizeInBytes``).
        block_matches_header: ``blockMatchesHeader``: the matched block, or
            ``None`` when the body does not belong to the header.
        add_fetched_block: ``addFetchedBlock``: hand the matched block to the ChainDB.
        header_forge_utc_time: ``headerForgeUTCTime``.
    """

    block_fetch_size: Callable[[H], int]
    block_matches_header: Callable[[H, B], M | None]
    add_fetched_block: Callable[[Point, M], Awaitable[None]]
    header_forge_utc_time: Callable[[H], datetime]


@dataclass(frozen=True, slots=True)
class AddedFetchRequest:
    """The decision added a request (traced by the decision thread).

    Haskell: ``AddedFetchRequest`` (ClientState.hs:373-377).
    """

    request: FetchRequest[Any]
    inflight: PeerFetchInFlight
    limits: PeerFetchInFlightLimits
    status: PeerFetchStatus


@dataclass(frozen=True, slots=True)
class AcknowledgedFetchRequest:
    """The client took a request (``AcknowledgedFetchRequest``, ClientState.hs:383-384)."""

    request: FetchRequest[Any]


@dataclass(frozen=True, slots=True)
class SendFetchRequest:
    """One range request goes on the wire (``SendFetchRequest``, ClientState.hs:388-390)."""

    fragment: AnchoredFragment[Any]
    gsv: PeerGSV


@dataclass(frozen=True, slots=True)
class StartedFetchBatch:
    """``MsgStartBatch`` arrived (``StartedFetchBatch``, ClientState.hs:396-400)."""

    range: ChainRange[Point]
    inflight: PeerFetchInFlight
    limits: PeerFetchInFlightLimits
    status: PeerFetchStatus


@dataclass(frozen=True, slots=True)
class CompletedBlockFetch:
    """One block of a batch was stored (``CompletedBlockFetch``, ClientState.hs:407-413).

    ``delay`` is seconds since the header's forge time (``NominalDiffTime``).
    """

    point: Point
    inflight: PeerFetchInFlight
    limits: PeerFetchInFlightLimits
    status: PeerFetchStatus
    delay: float
    size: int


@dataclass(frozen=True, slots=True)
class CompletedFetchBatch:
    """``MsgBatchDone`` closed a complete batch (``CompletedFetchBatch``, ClientState.hs:417-421)."""

    range: ChainRange[Point]
    inflight: PeerFetchInFlight
    limits: PeerFetchInFlightLimits
    status: PeerFetchStatus


@dataclass(frozen=True, slots=True)
class RejectedFetchBatch:
    """``MsgNoBlocks``: the peer refused the range (``RejectedFetchBatch``, ClientState.hs:426-430)."""

    range: ChainRange[Point]
    inflight: PeerFetchInFlight
    limits: PeerFetchInFlightLimits
    status: PeerFetchStatus


@dataclass(frozen=True, slots=True)
class ClientTerminating:
    """The client is terminating with ``outstanding`` replies still to collect
    (``ClientTerminating Int``, ClientState.hs:435).
    """

    outstanding: int


#: Haskell ``data TraceFetchClientState header`` (ClientState.hs:368-436).
type TraceFetchClientState = (
    AddedFetchRequest
    | AcknowledgedFetchRequest
    | SendFetchRequest
    | StartedFetchBatch
    | CompletedBlockFetch
    | CompletedFetchBatch
    | RejectedFetchBatch
    | ClientTerminating
)


@dataclass(frozen=True, slots=True)
class TraceLabelPeer(Generic[P, E]):
    """A trace event labelled with the peer it is about.

    Haskell: ``data TraceLabelPeer peerid a = TraceLabelPeer peerid a``
    (network-mux ``network-mux/src/Network/Mux/Trace.hs:129``), re-exported
    by ``Ouroboros.Network.BlockFetch.ClientState``.
    """

    peer: P
    event: E


def _no_trace(_ev: object) -> None:
    return None


@dataclass(frozen=True, slots=True)
class FetchClientContext(Generic[H, B, M]):
    """What a fetch client is started with.

    Haskell: ``data FetchClientContext header block matchedBlock m`` (ClientState.hs:69-74).

    Attributes:
        tracer: ``fetchClientCtxTracer``.
        policy: ``fetchClientCtxPolicy``.
        state_vars: ``fetchClientCtxStateVars``.
    """

    policy: FetchClientPolicy[H, B, M]
    state_vars: FetchClientStateVars
    tracer: Callable[[TraceFetchClientState], None] = _no_trace


# ---------------------------------------------------------------------------
# The state-changing actions
# ---------------------------------------------------------------------------


def add_new_fetch_request(
    tracer: Callable[[TraceFetchClientState], None],
    block_fetch_size: Callable[[H], int],
    added_req: FetchRequest[H],
    gsvs: PeerGSV,
    state_vars: FetchClientStateVars,
) -> PeerFetchStatus:
    """Post a request to the peer's client (decision thread), merging with an
    unacknowledged one, and account for it as in flight at once.

    One transaction: peek the old request, write (merge) the new one, add the
    added headers to the in-flight state, and set the status busy if that
    went over the high watermark (``busyIfOverHighWatermark``). Then trace
    ``AddedFetchRequest`` with the *added* request, and wake the client.
    The limits are ``calculatePeerFetchInFlightLimits gsvs``.

    Precondition: no block of ``added_req`` is in flight already.

    Haskell: ``addNewFetchRequest`` (ClientState.hs:484-538).
    """
    from vibe.cardano.network.blockfetch_decision import calculate_peer_fetch_in_flight_limits

    limits = calculate_peer_fetch_in_flight_limits(gsvs)

    def stm(tx: Transaction) -> tuple[PeerFetchInFlight, PeerFetchStatus]:
        old_req = state_vars.request_var.peek(tx)
        merged_req = state_vars.request_var.write(tx, added_req, gsvs, limits)
        inflight = tx.read(state_vars.in_flight_var)
        inflight2 = add_headers_in_flight(
            block_fetch_size, old_req, added_req, merged_req, inflight
        )
        tx.write(state_vars.in_flight_var, inflight2)
        status = update_current_status(
            tx,
            lambda i: busy_if_over_high_watermark(limits, i),
            state_vars.status_var,
            inflight2,
        )
        return inflight2, status

    inflight2, status = atomically(stm)
    state_vars.request_var.notify()
    tracer(AddedFetchRequest(added_req, inflight2, limits, status))
    return status


#: How often a waiting client re-reads a control message it cannot watch
#: (seconds): a plain callable. A ``ControlMessageVar`` wakes it instead.
CONTROL_MESSAGE_POLL: float = 0.05


async def acknowledge_fetch_request(
    tracer: Callable[[TraceFetchClientState], None],
    control_message: Callable[[], ControlMessage],
    state_vars: FetchClientStateVars,
) -> tuple[FetchRequest[Any], PeerGSV, PeerFetchInFlightLimits] | None:
    """Take the next request, or ``None`` once the control message says ``Terminate``.

    ``timeoutWithControlMessage``: in one transaction, ``Terminate`` gives
    ``None`` (checked first, so it wins over a waiting request); ``Continue``
    and ``Quiesce`` fall through to taking the request; with no request the
    transaction waits, woken by a new request or, for a
    :class:`~vibe.cardano.network.control_message.ControlMessageVar`, by a
    new control message (another callable is re-read every
    :data:`CONTROL_MESSAGE_POLL`). A taken request is traced ``AcknowledgedFetchRequest``.
    From here the request is the client's: the decision can no longer change
    it, and the in-flight state already counts it.

    Haskell: ``acknowledgeFetchRequest`` (ClientState.hs:543-558) over
    ``timeoutWithControlMessage`` (ControlMessage.hs:43-55).
    """
    from vibe.cardano.network.chainsync_client import ControlMessage

    read_in_tx = getattr(control_message, "read", None)

    def stm(tx: Transaction) -> object:
        msg = read_in_tx(tx) if read_in_tx is not None else control_message()
        if msg is ControlMessage.TERMINATE:
            return None
        try:
            return state_vars.request_var.take(tx)
        except RetryTransaction:
            return _EMPTY

    while True:
        with state_vars.request_var.waiter(control_message) as wait:
            result = atomically(stm)
            if result is not _EMPTY:
                break
            await wait(CONTROL_MESSAGE_POLL)
    if result is None:
        return None
    request, gsv, limits = result  # type: ignore[misc]
    tracer(AcknowledgedFetchRequest(request))
    return request, gsv, limits


def started_fetch_batch(
    tracer: Callable[[TraceFetchClientState], None],
    limits: PeerFetchInFlightLimits,
    rng: ChainRange[Point],
    state_vars: FetchClientStateVars,
) -> None:
    """``MsgStartBatch``: no state change, only the trace of the current state.

    Haskell: ``startedFetchBatch`` (ClientState.hs:560-578).
    """
    inflight, status = atomically(
        lambda tx: (tx.read(state_vars.in_flight_var), tx.read(state_vars.status_var))
    )
    tracer(StartedFetchBatch(rng, inflight, limits, status))


def complete_block_download(
    tracer: Callable[[TraceFetchClientState], None],
    block_fetch_size: Callable[[H], int],
    limits: PeerFetchInFlightLimits,
    header: H,
    block_delay: float,
    state_vars: FetchClientStateVars,
) -> None:
    """One block delivered: drop it from the in-flight state; ready if under the low watermark.

    Runs after ``addFetchedBlock``, so the block never vanishes from the
    in-flight set before it is in the fetched set (the decision would fetch
    it again).

    Haskell: ``completeBlockDownload`` (ClientState.hs:580-616).
    """

    def stm(tx: Transaction) -> tuple[PeerFetchInFlight, PeerFetchStatus]:
        inflight = delete_header_in_flight(
            block_fetch_size, header, tx.read(state_vars.in_flight_var)
        )
        tx.write(state_vars.in_flight_var, inflight)
        status = update_current_status(
            tx,
            lambda i: ready_if_under_low_watermark(limits, i),
            state_vars.status_var,
            inflight,
        )
        return inflight, status

    inflight, status = atomically(stm)
    tracer(
        CompletedBlockFetch(
            block_point(header), inflight, limits, status, block_delay, block_fetch_size(header)
        )
    )


def complete_fetch_batch(
    tracer: Callable[[TraceFetchClientState], None],
    limits: PeerFetchInFlightLimits,
    rng: ChainRange[Point],
    state_vars: FetchClientStateVars,
) -> None:
    """``MsgBatchDone``: one request fewer in flight; idle when nothing is left.

    The status moves only from ``Ready <empty> IsNotIdle`` to ``Ready <empty>
    IsIdle``, and only when no request remains; any other status is kept.
    The assertion that the last request leaves no bytes or blocks behind
    (:633-636) is compiled out.

    Haskell: ``completeFetchBatch`` (ClientState.hs:619-655).
    """

    def stm(tx: Transaction) -> tuple[PeerFetchInFlight, PeerFetchStatus]:
        inflight = tx.read(state_vars.in_flight_var)
        _assert(
            inflight.reqs_in_flight != 1
            or (inflight.bytes_in_flight == 0 and not inflight.blocks_in_flight),
            "completeFetchBatch: the last request left bytes or blocks in flight",
        )
        inflight2 = PeerFetchInFlight(
            reqs_in_flight=(inflight.reqs_in_flight - 1) & WORD_MASK,
            bytes_in_flight=inflight.bytes_in_flight,
            blocks_in_flight=inflight.blocks_in_flight,
            max_slot_no=inflight.max_slot_no,
        )
        tx.write(state_vars.in_flight_var, inflight2)
        status = tx.read(state_vars.status_var)
        if (
            isinstance(status, PeerFetchStatusReady)
            and status.is_idle is IsIdle.IS_NOT_IDLE
            and not status.blocks_in_flight
            and inflight2.reqs_in_flight == 0
        ):
            status = PeerFetchStatusReady(frozenset(), IsIdle.IS_IDLE)
            tx.write(state_vars.status_var, status)
        return inflight2, status

    inflight, status = atomically(stm)
    tracer(CompletedFetchBatch(rng, inflight, limits, status))


def rejected_fetch_batch(
    tracer: Callable[[TraceFetchClientState], None],
    block_fetch_size: Callable[[H], int],
    limits: PeerFetchInFlightLimits,
    rng: ChainRange[Point],
    headers: Iterable[H],
    state_vars: FetchClientStateVars,
) -> None:
    """``MsgNoBlocks``: the whole range leaves the in-flight state; ready if under the low mark.

    Haskell: ``rejectedFetchBatch`` (ClientState.hs:658-694).
    """
    headers = list(headers)

    def stm(tx: Transaction) -> tuple[PeerFetchInFlight, PeerFetchStatus]:
        inflight0 = tx.read(state_vars.in_flight_var)
        deleted = delete_headers_in_flight(block_fetch_size, headers, inflight0)
        inflight = PeerFetchInFlight(
            reqs_in_flight=(inflight0.reqs_in_flight - 1) & WORD_MASK,
            bytes_in_flight=deleted.bytes_in_flight,
            blocks_in_flight=deleted.blocks_in_flight,
            max_slot_no=deleted.max_slot_no,
        )
        tx.write(state_vars.in_flight_var, inflight)
        status = update_current_status(
            tx,
            lambda i: ready_if_under_low_watermark(limits, i),
            state_vars.status_var,
            inflight,
        )
        return inflight, status

    inflight, status = atomically(stm)
    tracer(RejectedFetchBatch(rng, inflight, limits, status))
