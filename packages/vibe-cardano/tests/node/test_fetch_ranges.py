"""Block-fetch ranges stay on one candidate fragment across a rollback.

Haskell sends one MsgRequestRange per AnchoredFragment of the candidate,
from its first to its last block (ouroboros-network f4bf3dd0,
BlockFetch/Client.hs:163-168), so a range never spans two forks. On the
2026-12-24 devnet run vibe-node asked a Haskell node for
StreamFromInclusive (slot 70, hash A) .. StreamToInclusive (slot 70, hash B):
a header of the old fork, a rollback to slot 69, then the new fork's header,
all batched into one range. Haskell answered InvalidIteratorRange and closed
the connection.
"""

from __future__ import annotations

import asyncio

from vibe.cardano.network.chainsync import ORIGIN, Point
from vibe.cardano.node.peer_manager import _fetch_ranges, _RolledBack, _run_range_builder


def _p(slot: int, tag: int) -> Point:
    return Point(slot=slot, hash=bytes([tag]) * 32)


OLD_70 = _p(70, 0xA)
NEW_70 = _p(70, 0xB)
AT_69 = _p(69, 0x9)


async def _ranges_for(items: list[object]) -> list[tuple[Point, Point]]:
    """Run the real range builder over ``items`` queued at once."""
    fetch_queue: asyncio.Queue[object] = asyncio.Queue()
    range_queue: asyncio.Queue[tuple[Point, Point]] = asyncio.Queue()
    for item in items:
        fetch_queue.put_nowait(item)
    stop = asyncio.Event()
    task = asyncio.create_task(_run_range_builder(fetch_queue, range_queue, stop))
    while not fetch_queue.empty():
        await asyncio.sleep(0)
    await asyncio.sleep(0)
    stop.set()
    await asyncio.wait_for(task, timeout=2)
    return [range_queue.get_nowait() for _ in range(range_queue.qsize())]


async def test_a_rollback_between_two_blocks_of_one_slot_gives_no_cross_fork_range() -> None:
    ranges = await _ranges_for([OLD_70, _RolledBack(AT_69), NEW_70])
    assert ranges == [(NEW_70, NEW_70)]
    assert all(lo.slot <= hi.slot and (lo, hi) != (OLD_70, NEW_70) for lo, hi in ranges)


async def test_headers_kept_by_a_rollback_join_the_new_fork_in_one_range() -> None:
    # a, b stay on the candidate and d is b's new child: a..d is one fragment.
    a, b, c = _p(10, 1), _p(11, 2), _p(12, 3)
    d = _p(12, 4)
    ranges = await _ranges_for([a, b, c, _RolledBack(b), d])
    assert ranges == [(a, d)]


async def test_without_a_rollback_one_range_covers_the_batch() -> None:
    pts = [_p(s, s) for s in range(1, 6)]
    assert await _ranges_for(pts) == [(pts[0], pts[-1])]


def test_a_rollback_to_origin_drops_every_queued_header() -> None:
    assert _fetch_ranges([_p(1, 1), _p(2, 2), _RolledBack(ORIGIN), _p(1, 9)]) == [
        (_p(1, 9), _p(1, 9))
    ]


def test_a_rollback_with_nothing_after_it_fetches_only_what_stayed() -> None:
    a, b = _p(1, 1), _p(2, 2)
    assert _fetch_ranges([a, b, _RolledBack(a)]) == [(a, a)]
    assert _fetch_ranges([a, _RolledBack(ORIGIN)]) == []


def test_consecutive_rollbacks_keep_the_deepest_cut() -> None:
    a, b, c = _p(1, 1), _p(2, 2), _p(3, 3)
    assert _fetch_ranges([a, b, c, _RolledBack(c), _RolledBack(a)]) == [(a, a)]
