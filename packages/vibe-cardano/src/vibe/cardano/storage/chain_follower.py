"""ChainFollower — per-client chain-sync state machine.

Tracks a client's read position on the chain and detects when fork
switches invalidate that position, producing rollback instructions.

Haskell ref: Ouroboros.Consensus.Storage.ChainDB.Impl.Follower

Interim: this is the follower of the legacy live chain-sync server
(``chainsync_protocol.run_chain_sync_server``). The M7.7.7d repair (NET-M1:
``switchFork``, the stored-header lookup, the follower view lock) and the
M7.7.7e port of the follower's ImmutableDB state (VNODE-735: ``FollowerInit``,
``FollowerInImmutableDB``, ``FollowerInMem``) are deleted with that server at
M7.7.12, and this file by M7.6.9; the ChainDB follower
(``storage/chain_db/follower.py``, M7.6.5) replaces it.

The follower's states (ouroboros-consensus 88ae3dbc,
``Storage/ChainDB/Impl/Types.hs:492-537``)::

    FollowerInit                         -- RollBackTo GenesisPoint, no iterator
    FollowerInImmutableDB rollState it   -- streaming the ImmutableDB
    FollowerInMem rollState              -- reading the in-memory chain

    rollState = RollBackTo pt | RollForwardFrom pt

Here ``_state`` is the constructor, and the roll state is ``RollBackTo pt``
when ``_pending_rollback`` is ``pt``, else ``RollForwardFrom client_point``.

The legacy ChainDB's fragment holds the last k blocks of the selected chain
and copies a block to the ImmutableDB only after it has left the fragment, so
the in-memory chain Haskell keeps in ``cdbChain`` (every block after the
ImmutableDB tip, Follower.hs:462-465) is here the selected chain's VolatileDB
blocks below the fragment that the ImmutableDB does not have yet, then the
fragment (:meth:`ChainFollower._mem_chain`).
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import TYPE_CHECKING, Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.chainsync import ORIGIN, Point, PointOrOrigin, Tip

from .chaindb import _ZERO_HASH, FragmentEntry, _prev_bytes
from .immutable_db.api import (
    BlockComponent,
    EmptySlot,
    IteratorExhausted,
    NewerThanTip,
    WrongHash,
    get_tip_point,
    has_block,
    stream_after_point,
    tuple_component,
)

if TYPE_CHECKING:
    from vibe.cardano.storage.chaindb import ChainDB
    from vibe.cardano.storage.immutable_db.api import ImmutableDB
    from vibe.cardano.storage.immutable_db.api import Iterator as ImmIterator

logger = logging.getLogger(__name__)

#: ``FollowerInit`` (Types.hs:493-506).
_INIT = "init"
#: ``FollowerInImmutableDB`` (Types.hs:507-519).
_IN_IMMUTABLE_DB = "immutable"
#: ``FollowerInMem`` (Types.hs:520).
_IN_MEM = "mem"


def _is_origin(p: object) -> bool:
    return p is ORIGIN or p == ORIGIN


def _point_slot(p: PointOrOrigin) -> int:
    """``pointSlot`` with ``Origin`` below every slot."""
    return -1 if _is_origin(p) else p.slot  # type: ignore[union-attr]


def _imm_tip_point(imm: ImmutableDB) -> PointOrOrigin:
    """``ImmutableDB.getTipPoint`` (ouroboros-consensus 88ae3dbc,
    Storage/ImmutableDB/API.hs:607-610).

    M7.7.7e interim, deleted with the legacy server (M7.7.12).
    """
    return get_tip_point(imm)


def _missing_block(slot: int, block_hash: bytes) -> Exception:
    from vibe.cardano.consensus.block.real_point import RealPoint
    from vibe.cardano.storage.chain_db.api import ChainDbMissingBlock

    return ChainDbMissingBlock(RealPoint(slot, block_hash))


_SLOT_AND_HASH = tuple_component(BlockComponent.GET_SLOT, BlockComponent.GET_HASH)
"""The component the follower's ImmutableDB iterator reads: ``(slot, hash)``;
the header is then read by point (:meth:`ChainFollower._header_of`)."""


class _ImmEntry:
    """A block the ImmutableDB iterator streamed: its slot and hash."""

    __slots__ = ("block_hash", "slot")

    def __init__(self, slot: int, block_hash: bytes) -> None:
        self.slot = slot
        self.block_hash = block_hash


class _ImmutableIterator:
    """The iterator of ``FollowerInImmutableDB``: positioned on a point (its
    next block is the point's successor), streaming to what was the
    ImmutableDB's tip when it was opened.

    Haskell: ``ImmutableDB.streamAfterPoint`` (ouroboros-consensus 88ae3dbc,
    Storage/ImmutableDB/API.hs:542-576), ``StreamFromExclusive point`` to
    ``StreamToInclusive tip``, and the invariant of ``FollowerInImmutableDB``
    (Types.hs:512-515), over the Haskell-format ImmutableDB's own iterator
    (``immutable_db.api.stream_after_point``), which reads each chunk's
    secondary index as it reaches it.

    M7.7.7e interim, deleted with the legacy server (M7.7.12).
    """

    def __init__(self, it: ImmIterator[Any]) -> None:
        self._it = it

    def next(self) -> _ImmEntry | None:
        """``iteratorNext``: the next stored block, or ``None`` when exhausted."""
        step = self._it.next()
        if isinstance(step, IteratorExhausted):
            return None
        slot, block_hash = step.value
        return _ImmEntry(slot, block_hash)


class ChainFollower:
    """Per-client chain-sync follower state machine.

    Tracks the client's read position on the chain (the ImmutableDB, then the
    in-memory chain maintained by ChainDB). When a fork switch orphans the
    client's position, the follower produces a rollback instruction before
    continuing.

    Two-phase instruction model (matches Haskell):
        instruction()          — non-blocking, returns immediately
        instruction_blocking() — blocks until data available

    The chain-sync server calls instruction() first. If it returns
    "await", the server sends MsgAwaitReply (transitioning the client
    from StCanAwait to StMustReply with a much longer timeout), then
    calls instruction_blocking() to wait for the next block.

    Haskell ref:
        newFollower, followerInstruction(Blocking) (instructionHelper),
        followerForward (forward) and switchFork in
        Storage/ChainDB/Impl/Follower.hs (ouroboros-consensus 88ae3dbc).
    """

    def __init__(self, follower_id: int, chain_db: ChainDB) -> None:
        self.id = follower_id
        self._chain_db = chain_db
        # ``newFollower``: ``newTVarIO FollowerInit`` (Follower.hs:105-114).
        # M7.7.7e interim, deleted with the legacy server (M7.7.12).
        self._state = _INIT
        self._imm_it: _ImmutableIterator | None = None
        self.client_point: PointOrOrigin = ORIGIN
        self._pending_rollback: PointOrOrigin | None = None
        self._last_seen_generation: int = 0
        # Lock protecting _pending_rollback writes (from notify_fork_switch
        # on Thread 2) and reads (from instruction() on Thread 3).
        self._lock = threading.Lock()
        # Asyncio event for instant cross-thread wake.
        self._async_event: asyncio.Event | None = None
        self._event_loop: asyncio.AbstractEventLoop | None = None

    def notify_fork_switch(
        self,
        removed_hashes: set[bytes],
        intersection_point: Point,
    ) -> None:
        """Move this follower off the orphaned suffix of a fork switch.

        ``removed_hashes`` are the blocks of the old chain after the
        intersection (the suffix without its anchor, ``_compute_chain_diff``)
        and ``intersection_point`` the suffix's anchor. Called by the ChainDB
        under its follower view lock, after the fragment write.

        Haskell: ``switchFork`` (ouroboros-consensus 88ae3dbc,
        Storage/ChainDB/Impl/Follower.hs:540-564)::

            FollowerInMem (RollBackTo pt)      | isOnOldSuffix pt -> FollowerInMem (RollBackTo ipoint)
            FollowerInMem (RollForwardFrom pt) | isOnOldSuffix pt -> FollowerInMem (RollBackTo ipoint)
            followerState -> followerState

        with ``isOnOldSuffix = AF.pointOnFragment``, which ignores the anchor
        (ouroboros-network ``AnchoredFragment.hs:428-432``). A pending
        rollback is ``RollBackTo``; otherwise the client point is
        ``RollForwardFrom``. ``FollowerInit`` and ``FollowerInImmutableDB``
        are left alone: the ImmutableDB never rolls back (M7.7.7e). A
        follower behind the intersection, or at it, keeps its state: sending
        it the intersection would be a point its client does not have
        (``RolledBackPastIntersection``, ChainSync/Client.hs:1549-1582).

        M7.7.7d interim (NET-M1), deleted with the legacy server (M7.7.12).
        """
        with self._lock:
            if self._state != _IN_MEM:
                return
            pending = self._pending_rollback
            if pending is not None:
                if not isinstance(pending, Point) or pending.hash not in removed_hashes:
                    return
            elif not (
                isinstance(self.client_point, Point) and self.client_point.hash in removed_hashes
            ):
                return
            self._pending_rollback = intersection_point
            logger.info(
                "ChainFollower.NotifyForkSwitch: follower=%d intersection_slot=%s",
                self.id,
                getattr(intersection_point, "slot", "?"),
            )

    async def find_intersect(
        self,
        points: list[PointOrOrigin],
    ) -> tuple[PointOrOrigin | None, Tip]:
        """Find intersection and update follower position.

        Haskell ref: ``forward`` (``followerForward``),
        ChainDB/Impl/Follower.hs:444-538 at ouroboros-consensus 88ae3dbc:
        ``findM checkIfPointOnChain`` over the client's points, so the answer
        is the first offered point that is on our chain, and ``None``
        (``MsgIntersectNotFound``) when none is. The follower moves only
        when a point is found, to ``RollBackTo`` it, so its next instruction
        is ``RollBack`` to the point found. On our chain means on the
        in-memory chain or in the ImmutableDB (M7.7.7e), where a point
        matches on both slot and hash.

        ``followerForward`` runs atomically against the chain, so the scan
        and the move hold the ChainDB's follower view lock (M7.7.7d); the tip
        is read after it, as ``handleFindIntersect`` does (Server.hs:160-166).
        """
        with self._chain_db._follower_view_lock, self._lock:
            found = self._forward(points)
            return found, self._chain_db.get_tip_as_tip()

    def _forward(self, points: list[PointOrOrigin]) -> PointOrOrigin | None:
        """The body of :meth:`find_intersect`; both locks held.

        Haskell: ``checkIfPointOnChain`` (ouroboros-consensus 88ae3dbc,
        Storage/ChainDB/Impl/Follower.hs:460-525) for each point in turn:

        * within the in-memory chain's bounds: ``FollowerInMem (RollBackTo pt)``
          (:468-472);
        * ``FollowerInit`` asked for Genesis: unchanged (:482-487);
        * ``FollowerInImmutableDB (RollBackTo pt)``: unchanged; from
          ``RollForwardFrom pt``: ``RollBackTo pt`` on the same iterator
          (:488-504);
        * Genesis: ``FollowerInit`` (:505-509);
        * a point the ImmutableDB has (``streamAfterPoint`` is ``Right``):
          ``FollowerInImmutableDB (RollBackTo pt)`` on a new iterator
          (:510-522); otherwise not on our chain (:523-525).

        M7.7.7e interim, deleted with the legacy server (M7.7.12).
        """
        fragment, fragment_index = self._chain_db.fragment_tvar.value
        for point in points:
            within, _successor = self._mem_successor(point, fragment, fragment_index)
            if within:
                self._become(_IN_MEM, rollback=point)
                return point
            if self._state == _INIT and _is_origin(point):
                return point
            if self._state == _IN_IMMUTABLE_DB:
                if self._pending_rollback is not None and self._pending_rollback == point:
                    return point
                if self._pending_rollback is None and self.client_point == point:
                    self._pending_rollback = point
                    return point
            if _is_origin(point):
                self._become(_INIT)
                return point
            it = self._stream_after_point(point)
            if it is not None:
                self._become(_IN_IMMUTABLE_DB, rollback=point, iterator=it)
                return point
        return None

    def _become(
        self,
        state: str,
        *,
        rollback: PointOrOrigin | None = None,
        iterator: _ImmutableIterator | None = None,
    ) -> None:
        """``updateState`` (Follower.hs:527-538): the new state, the old
        iterator dropped. The dropped ImmutableDB iterator can still hold its
        open chunk file: it is released when the iterator reaches its end bound
        or is collected (``weakref.finalize``), where Haskell's ``updateState``
        closes it explicitly (and the follower closes it on exhaustion,
        Follower.hs:372-375). Held off until M7.7.12c deletes this follower.

        M7.7.7e interim, deleted with the legacy server (M7.7.12).
        """
        self._state = state
        self._imm_it = iterator
        self._pending_rollback = rollback
        self.client_point = ORIGIN if rollback is None else rollback

    # ------------------------------------------------------------------
    # The in-memory chain and the ImmutableDB
    # ------------------------------------------------------------------

    def _below_fragment(self, fragment: list[FragmentEntry]) -> tuple[list[FragmentEntry], bytes]:
        """The selected chain's blocks below the fragment that the ImmutableDB
        does not have yet, oldest first, and the hash they rest on (the
        in-memory chain's anchor: the ImmutableDB tip, or zeros for genesis).

        Haskell keeps every block after the ImmutableDB tip in ``cdbChain``
        until ``copyToImmutableDB`` has copied it (ouroboros-consensus
        88ae3dbc, Storage/ChainDB/Impl/Background.hs:171-205), and the
        follower reads ``cdbChain``, not the last k (Follower.hs:462-465).
        The legacy fragment drops a block before it is copied, so those blocks
        are found here, through the VolatileDB's predecessors. Normally there
        are none: the fragment's first block rests on the ImmutableDB tip.

        M7.7.7e interim, deleted with the legacy server (M7.7.12).
        """
        imm = self._chain_db.immutable_db
        if not fragment:
            tip = _imm_tip_point(imm)
            return [], _ZERO_HASH if _is_origin(tip) else tip.hash  # type: ignore[union-attr]
        info_of = self._chain_db.volatile_db.get_block_info()
        below: list[FragmentEntry] = []
        h = fragment[0].predecessor_hash
        # The ImmutableDB is read by point (it has no hash index): a block the
        # VolatileDB still has is checked at its slot.
        while (
            h != _ZERO_HASH
            and (info := info_of(h)) is not None
            and not has_block(imm, RealPoint(info.slot_no, h))
        ):
            below.append(
                FragmentEntry(
                    slot=info.slot_no,
                    block_hash=info.hash,
                    block_number=info.block_no,
                    predecessor_hash=_prev_bytes(info),
                    header_cbor=None,
                )
            )
            h = _prev_bytes(info)
        below.reverse()
        return below, h

    def _mem_successor(
        self,
        point: PointOrOrigin,
        fragment: list[FragmentEntry],
        fragment_index: dict[bytes, int],
    ) -> tuple[bool, FragmentEntry | None]:
        """``(AF.withinFragmentBounds point curChain, AF.successorBlock point curChain)``
        on the in-memory chain (:meth:`_below_fragment`, then the fragment).

        Haskell: ``withinFragmentBounds`` and ``successorBlock``
        (ouroboros-network ``AnchoredFragment.hs:418-426, 452-457``) over
        ``cdbChain``, whose anchor is the ImmutableDB tip. The anchor counts
        only when it is the ImmutableDB tip (or genesis with the ImmutableDB
        empty): a fragment rebuilt over blocks the ImmutableDB also has rests
        on an older block, which is then reached through the ImmutableDB.

        M7.7.7e interim, deleted with the legacy server (M7.7.12).
        """
        if isinstance(point, Point):
            idx = fragment_index.get(point.hash)
            if idx is not None and idx < len(fragment) and fragment[idx].slot == point.slot:
                return True, fragment[idx + 1] if idx + 1 < len(fragment) else None
        below, anchor_hash = self._below_fragment(fragment)
        chain = below + fragment
        if isinstance(point, Point):
            for i, entry in enumerate(below):
                if entry.block_hash == point.hash and entry.slot == point.slot:
                    return True, chain[i + 1] if i + 1 < len(chain) else None
        tip = _imm_tip_point(self._chain_db.immutable_db)
        if _is_origin(point):
            at_anchor = _is_origin(tip) and anchor_hash == _ZERO_HASH
        else:
            at_anchor = tip == point and anchor_hash == point.hash  # type: ignore[union-attr]
        if at_anchor:
            return True, chain[0] if chain else None
        return False, None

    def _stream_after_point(self, point: PointOrOrigin) -> _ImmutableIterator | None:
        """``ImmutableDB.streamAfterPoint`` (ouroboros-consensus 88ae3dbc,
        Storage/ImmutableDB/API.hs:542-576): an iterator positioned on
        ``point``, or ``None`` (``Left MissingBlock``) when ``point`` is newer
        than the tip or not stored.

        M7.7.7e interim, deleted with the legacy server (M7.7.12).
        """
        it = stream_after_point(self._chain_db.immutable_db, _SLOT_AND_HASH, point)
        if isinstance(it, EmptySlot | WrongHash | NewerThanTip):
            return None
        return _ImmutableIterator(it)

    def _stream_after_known_point(self, point: PointOrOrigin) -> _ImmutableIterator:
        """``ImmutableDB.streamAfterKnownPoint`` (API.hs:578-589): as
        :meth:`_stream_after_point`, but a point the ImmutableDB does not
        have is a failure (``throwUnexpectedFailure . MissingBlockError``),
        here ``ChainDbMissingBlock``, which ends the connection.

        M7.7.7e interim, deleted with the legacy server (M7.7.12).
        """
        it = self._stream_after_point(point)
        if it is None:
            raise _missing_block(point.slot, point.hash)  # type: ignore[union-attr]
        return it

    def _header_of(self, entry: Any) -> Any:
        """The stored header to send for ``entry`` (a fragment entry or an
        ImmutableDB index entry): the entry's own header data, else
        ``ChainDB._stored_wrapped_header``; ``ChainDbMissingBlock`` if neither
        database has it (M7.7.7d, ``getBlockComponentFromHeader``,
        Follower.hs:313-345).
        """
        header = getattr(entry, "header_cbor", None)
        if not header:
            header = self._chain_db._stored_wrapped_header(entry.block_hash, entry.slot)
            if header is None:
                raise _missing_block(entry.slot, entry.block_hash)
        return header

    # ------------------------------------------------------------------
    # Instructions
    # ------------------------------------------------------------------

    def _try_advance(
        self,
    ) -> tuple[str, Any | None, PointOrOrigin | None, Tip]:
        """Non-blocking: the next instruction, or ``"await"`` at the head.

        Shared by :meth:`instruction` and :meth:`instruction_blocking`. Holds
        the ChainDB's follower view lock, then this follower's lock, for the
        whole read, so a fork switch is seen whole (``switchTo``,
        ChainSel.hs:908-957).

        Haskell: ``instructionHelper`` (ouroboros-consensus 88ae3dbc,
        Storage/ChainDB/Impl/Follower.hs:236-289):

        * ``FollowerInit`` is ``RollBackTo GenesisPoint`` without an iterator
          (:245-246);
        * ``FollowerInMem`` whose point is within the in-memory chain's bounds
          reads it (``instructionSTM``, :249-259, :418-442);
        * otherwise the point has moved to the ImmutableDB
          (``FollowerNoLongerInMem``, :260-265) and an iterator is opened
          after it (``streamAfterKnownPoint``, :277-283);
        * in the ImmutableDB, ``RollBackTo pt`` gives ``RollBack pt`` and
          becomes ``RollForwardFrom pt`` (:286-289), and ``RollForwardFrom pt``
          streams the next block (``rollForwardImmutableDB``, :358-415).

        The header sent is the stored one (``getBlockComponentFromHeader``,
        Follower.hs:313-345; ``ChainDB._stored_wrapped_header``); if neither
        database has the block this raises ``ChainDbMissingBlock`` before the
        follower moves past it, so no header is skipped. The tip is read after
        the instruction (Server.hs:129, 138).

        M7.7.7d interim (NET-M1) and M7.7.7e interim, deleted with the legacy
        server (M7.7.12).
        """
        with self._chain_db._follower_view_lock, self._lock:
            fragment, fragment_index = self._chain_db.fragment_tvar.value
            if self._state == _IN_MEM:
                roll_point = (
                    self._pending_rollback
                    if self._pending_rollback is not None
                    else self.client_point
                )
                within, successor = self._mem_successor(roll_point, fragment, fragment_index)
                if within:
                    return self._instruction_mem(successor)
                logger.info(
                    "ChainFollower.FollowerNoLongerInMem: follower=%d slot=%s",
                    self.id,
                    _point_slot(roll_point),
                )
                self._imm_it = self._stream_after_known_point(roll_point)
                self._state = _IN_IMMUTABLE_DB
            elif self._state == _INIT:
                self._imm_it = self._stream_after_known_point(ORIGIN)
                self._state = _IN_IMMUTABLE_DB
                self._pending_rollback = ORIGIN
                self.client_point = ORIGIN
            if self._pending_rollback is not None:
                rollback_point = self._pending_rollback
                self._pending_rollback = None
                self.client_point = rollback_point
                return ("roll_backward", None, rollback_point, self._chain_db.get_tip_as_tip())
            return self._roll_forward_immutable_db(fragment, fragment_index)

    def _instruction_mem(
        self, successor: FragmentEntry | None
    ) -> tuple[str, Any | None, PointOrOrigin | None, Tip]:
        """``instructionSTM`` (ouroboros-consensus 88ae3dbc,
        Storage/ChainDB/Impl/Follower.hs:418-442): ``RollBackTo pt`` saves
        ``RollForwardFrom pt`` and returns ``RollBack pt``;
        ``RollForwardFrom pt`` returns ``AddBlock`` of ``pt``'s successor and
        saves its point, or nothing at the head. Both locks held.

        M7.7.7d interim (NET-M1), deleted with the legacy server (M7.7.12).
        """
        if self._pending_rollback is not None:
            rollback_point = self._pending_rollback
            self._pending_rollback = None
            self.client_point = rollback_point
            return ("roll_backward", None, rollback_point, self._chain_db.get_tip_as_tip())
        if successor is None:
            return ("await", None, None, self._chain_db.get_tip_as_tip())
        header = self._header_of(successor)
        point = Point(slot=successor.slot, hash=successor.block_hash)
        logger.debug(
            "ChainFollower.Serve: f=%d bn=%d slot=%d",
            self.id,
            successor.block_number,
            successor.slot,
        )
        self.client_point = point
        return ("roll_forward", header, point, self._chain_db.get_tip_as_tip())

    def _roll_forward_immutable_db(
        self,
        fragment: list[FragmentEntry],
        fragment_index: dict[bytes, int],
    ) -> tuple[str, Any | None, PointOrOrigin | None, Tip]:
        """``rollForwardImmutableDB`` (ouroboros-consensus 88ae3dbc,
        Storage/ChainDB/Impl/Follower.hs:358-415) from ``client_point``; both
        locks held.

        The next block of the iterator is ``AddBlock`` and the new
        ``RollForwardFrom``. An exhausted iterator compares its point with the
        ImmutableDB's tip now: past it is an error (:383); at it the follower
        switches to the in-memory chain (``FollowerSwitchToMem``, :385-396),
        where ``instructionSTM (RollForwardFrom pt)`` saves ``FollowerInMem``
        only when there is a successor (at the head nothing is saved and the
        follower stays in the ImmutableDB state); below it the ImmutableDB has
        grown, so a new iterator is opened after the point
        (``FollowerNewImmIterator``, :406-415).

        M7.7.7e interim, deleted with the legacy server (M7.7.12).
        """
        imm = self._chain_db.immutable_db
        point = self.client_point
        reopened_at: PointOrOrigin | None = None
        while True:
            entry = self._imm_it.next() if self._imm_it is not None else None
            if entry is not None:
                header = self._header_of(entry)
                self.client_point = Point(slot=entry.slot, hash=entry.block_hash)
                return ("roll_forward", header, self.client_point, self._chain_db.get_tip_as_tip())
            tip = _imm_tip_point(imm)
            if _point_slot(point) > _point_slot(tip):
                raise RuntimeError("follower streamed beyond tip of the ImmutableDB")
            if point == tip or reopened_at == tip:
                # A reopened iterator with nothing after the point at an
                # unchanged tip cannot happen in Haskell (the ImmutableDB is one
                # chain); here it falls through to the in-memory chain rather
                # than loop.
                within, successor = self._mem_successor(point, fragment, fragment_index)
                if successor is None:
                    if not within:
                        logger.warning(
                            "ChainFollower.ImmutableTipNotOnMemChain: follower=%d slot=%s",
                            self.id,
                            _point_slot(point),
                        )
                    return ("await", None, None, self._chain_db.get_tip_as_tip())
                logger.debug(
                    "ChainFollower.FollowerSwitchToMem: follower=%d slot=%s imm_tip_slot=%s",
                    self.id,
                    _point_slot(point),
                    _point_slot(tip),
                )
                self._state = _IN_MEM
                self._imm_it = None
                return self._instruction_mem(successor)
            logger.debug(
                "ChainFollower.FollowerNewImmIterator: follower=%d slot=%s imm_tip_slot=%s",
                self.id,
                _point_slot(point),
                _point_slot(tip),
            )
            self._imm_it = self._stream_after_known_point(point)
            reopened_at = tip

    async def instruction(
        self,
    ) -> tuple[str, Any | None, PointOrOrigin | None, Tip]:
        """Non-blocking: get the next instruction or "await" if at tip.

        Haskell ref: followerInstruction in ChainDB.Impl.hs
            Returns Nothing when at tip (server should send MsgAwaitReply).

        The chain-sync server calls this first. If it returns "await",
        the server sends MsgAwaitReply to transition Haskell's client
        from StCanAwait (10s timeout) to StMustReply (601-911s timeout),
        then calls instruction_blocking() to wait for data.
        """
        return self._try_advance()

    async def instruction_blocking(
        self,
    ) -> tuple[str, Any | None, PointOrOrigin | None, Tip]:
        """Blocking: wait for new data then return the next instruction.

        Called AFTER the server has sent MsgAwaitReply. Blocks until
        a new block arrives or a fork switch happens.

        Haskell ref: followerInstructionBlocking in ChainDB.Impl.hs
            Uses STM retry to block until the chain tip changes.
        """
        # Ensure async event is registered for cross-thread wake
        if self._async_event is None:
            self._async_event = asyncio.Event()
            self._event_loop = asyncio.get_event_loop()
            self._chain_db._register_async_follower(
                self.id,
                self._async_event,
                self._event_loop,
            )

        # Loop until we have data to return
        while True:
            # Non-blocking check first (data may have arrived between
            # the server's instruction() call and this call)
            result = self._try_advance()
            if result[0] != "await":
                return result

            # Wait for tip change. Don't clear BEFORE waiting — that
            # causes a lost-wakeup race if _notify_tip_changed fires
            # between the check and here. Wait (returns instantly if
            # already set), then clear AFTER we've been woken.
            t_wait_start = time.monotonic()
            try:
                await asyncio.wait_for(
                    self._async_event.wait(),
                    timeout=5.0,
                )
            except TimeoutError:
                pass
            t_wait_done = time.monotonic()
            self._async_event.clear()
            self._last_seen_generation = self._chain_db._tip_generation

            wait_ms = (t_wait_done - t_wait_start) * 1000
            if wait_ms > 1000.0:
                logger.info(
                    "ChainFollower.Timing: follower=%d wait=%.1fms",
                    self.id,
                    wait_ms,
                )
