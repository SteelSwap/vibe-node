"""ChainFollower — per-client chain-sync state machine.

Tracks a client's read position on the chain and detects when fork
switches invalidate that position, producing rollback instructions.

Haskell ref: Ouroboros.Consensus.Storage.ChainDB.Impl.Follower

Interim: this is the follower of the legacy live chain-sync server
(``chainsync_protocol.run_chain_sync_server``). The M7.7.7d repair (NET-M1:
``switchFork``, the stored-header lookup, the follower view lock) is deleted
with that server at M7.7.12, and this file by M7.6.9; the ChainDB follower
(``storage/chain_db/follower.py``, M7.6.5) replaces it.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import TYPE_CHECKING, Any

from vibe.cardano.network.chainsync import ORIGIN, Point, PointOrOrigin, Tip

if TYPE_CHECKING:
    from vibe.cardano.storage.chaindb import ChainDB

logger = logging.getLogger(__name__)


class ChainFollower:
    """Per-client chain-sync follower state machine.

    Tracks the client's read position on the chain fragment maintained
    by ChainDB. When a fork switch orphans the client's position, the
    follower produces a rollback instruction before continuing.

    Two-phase instruction model (matches Haskell):
        instruction()          — non-blocking, returns immediately
        instruction_blocking() — blocks until data available

    The chain-sync server calls instruction() first. If it returns
    "await", the server sends MsgAwaitReply (transitioning the client
    from StCanAwait to StMustReply with a much longer timeout), then
    calls instruction_blocking() to wait for the next block.

    Haskell ref:
        followerInstruction        (non-blocking) in ChainDB.Impl.hs
        followerInstructionBlocking (blocking)     in ChainDB.Impl.hs
        switchFork in Follower.hs
    """

    def __init__(self, follower_id: int, chain_db: ChainDB) -> None:
        self.id = follower_id
        self._chain_db = chain_db
        self.client_point: PointOrOrigin = ORIGIN
        self._pending_rollback: Point | None = None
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
        ``RollForwardFrom`` (Origin, ``FollowerInit``, is never on the
        suffix). A follower behind the intersection, or at it, keeps its
        state: sending it the intersection would be a point its client does
        not have (``RolledBackPastIntersection``, ChainSync/Client.hs:1549-1582).

        M7.7.7d interim (NET-M1), deleted with the legacy server (M7.7.12).
        """
        with self._lock:
            pending = self._pending_rollback
            if pending is not None:
                if pending.hash not in removed_hashes:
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
        ChainDB/Impl/Follower.hs:444-489 at ouroboros-consensus 88ae3dbc:
        ``findM checkIfPointOnChain`` over the client's points, so the answer
        is the first offered point that is on our chain, and ``None``
        (``MsgIntersectNotFound``) when none is. The follower moves only
        when a point is found.

        LIVE-6 / NET-9 interim: this follower sees only the in-memory
        fragment, so a point that is on our chain but older than the
        fragment is not found here (Haskell would find it in the
        ImmutableDB). Before, an unmatched list was answered with
        ``IntersectFound Origin`` even when the client had not offered
        Origin, which Haskell's chain-sync client rejects as
        ``InvalidIntersection``. The M7.6.5 Follower replaces this.

        ``followerForward`` runs atomically against the chain, so the scan
        and the move hold the ChainDB's follower view lock (M7.7.7d); the tip
        is read after it, as ``handleFindIntersect`` does (Server.hs:160-166).
        """
        with self._chain_db._follower_view_lock, self._lock:
            found = self._forward(points)
            return found, self._chain_db.get_tip_as_tip()

    def _forward(self, points: list[PointOrOrigin]) -> PointOrOrigin | None:
        """The body of :meth:`find_intersect`; both locks held."""
        fragment, fragment_index = self._chain_db.fragment_tvar.value
        for point in points:
            if point is ORIGIN or point == ORIGIN:
                # Genesis is on every chain.
                self.client_point = ORIGIN
                self._pending_rollback = None
                return ORIGIN
            if isinstance(point, Point):
                idx = fragment_index.get(point.hash)
                if idx is not None and fragment[idx].slot == point.slot:
                    self.client_point = point
                    self._pending_rollback = None
                    return point
        return None

    def _try_advance(
        self,
    ) -> tuple[str, Any | None, PointOrOrigin | None, Tip]:
        """Non-blocking: the next instruction, or ``"await"`` at the head.

        Shared by :meth:`instruction` and :meth:`instruction_blocking`. Holds
        the ChainDB's follower view lock, then this follower's lock, for the
        whole read, so a fork switch is seen whole (``switchTo``,
        ChainSel.hs:908-957).

        Haskell: ``instructionSTM`` (ouroboros-consensus 88ae3dbc,
        Storage/ChainDB/Impl/Follower.hs:418-442). ``RollBackTo pt`` saves
        ``RollForwardFrom pt`` and returns ``RollBack pt``;
        ``RollForwardFrom pt`` returns ``AddBlock`` of ``pt``'s successor and
        saves its point, or nothing at the head. The header sent is the
        stored one (``getBlockComponentFromHeader``, Follower.hs:313-345): a
        fragment entry without header data is read from the VolatileDB, then
        the ImmutableDB (``ChainDB._stored_wrapped_header``, Query.hs:558-626),
        and if neither has the block this raises ``ChainDbMissingBlock``
        before the follower moves, so no header is skipped. The tip is read
        after the instruction (Server.hs:129, 138).

        The legacy fragment holds the last k blocks only. A follower whose
        point has left it is rolled back to the fragment's oldest block;
        Haskell streams from the ImmutableDB instead (``FollowerInImmutableDB``,
        Follower.hs:260-289). That stays until M7.7.12 (gap entry).

        M7.7.7d interim (NET-M1), deleted with the legacy server (M7.7.12).
        """
        with self._chain_db._follower_view_lock, self._lock:
            # 1. Pending rollback (fork switch happened): RollBackTo pt.
            if self._pending_rollback is not None:
                rollback_point = self._pending_rollback
                self._pending_rollback = None
                self.client_point = rollback_point
                return ("roll_backward", None, rollback_point, self._chain_db.get_tip_as_tip())

            # Read fragment from STM TVar
            fragment, fragment_index = self._chain_db.fragment_tvar.value

            if not fragment:
                return ("await", None, None, self._chain_db.get_tip_as_tip())

            # 2. Find next block after client_point in the chain fragment
            if self.client_point is ORIGIN or self.client_point == ORIGIN:
                next_idx = 0
            elif isinstance(self.client_point, Point):
                idx = fragment_index.get(self.client_point.hash)
                if idx is not None:
                    next_idx = idx + 1
                else:
                    # Point not in fragment — rollback to fragment anchor
                    anchor = Point(
                        slot=fragment[0].slot,
                        hash=fragment[0].block_hash,
                    )
                    self.client_point = anchor
                    return ("roll_backward", None, anchor, self._chain_db.get_tip_as_tip())
            else:
                next_idx = 0

            if next_idx >= len(fragment):
                # At the head — nothing to serve.
                return ("await", None, None, self._chain_db.get_tip_as_tip())

            entry = fragment[next_idx]
            header = entry.header_cbor
            if not header:
                # No header data in the entry (a rebuild that could not read
                # it, a fast-path block added without one, or the immutable
                # tip's placeholder): read the stored header.
                header = self._chain_db._stored_wrapped_header(entry.block_hash, entry.slot)
                if header is None:
                    from vibe.cardano.consensus.block.real_point import RealPoint
                    from vibe.cardano.storage.chain_db.api import ChainDbMissingBlock

                    raise ChainDbMissingBlock(RealPoint(entry.slot, entry.block_hash))
            point = Point(slot=entry.slot, hash=entry.block_hash)
            logger.debug(
                "ChainFollower.Serve: f=%d bn=%d slot=%d",
                self.id,
                entry.block_number,
                entry.slot,
            )
            self.client_point = point
            return ("roll_forward", header, point, self._chain_db.get_tip_as_tip())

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
