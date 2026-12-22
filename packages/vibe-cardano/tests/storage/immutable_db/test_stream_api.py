"""``Stream.hs``'s ``StreamAPI`` over Haskell-written chunks (LedgerDB replay's view).

``streamAPI'`` (Stream.hs:89-122) opens ``streamAfterPoint`` from the snapshot
point and hands the continuation either the missing point (the snapshot is
newer than the ImmutableDB) or a ``getNext`` action; ``streamAll``
(Stream.hs:58-82) folds over it. The iterator is released when the
continuation returns or raises (``withRegistry``). The DB is a real
``ImmutableDBImpl`` opened in place on a copy of the files.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint, real_point_to_point
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.storage.immutable_db.api import BlockComponent
from vibe.cardano.storage.immutable_db.cardano_codec import CardanoDiskBlock
from vibe.cardano.storage.immutable_db.impl import ImmutableDBImpl
from vibe.cardano.storage.immutable_db.stream import (
    NextItem,
    NoMoreItems,
    stream_all,
    stream_api,
    stream_api_with,
)

from .haskell_db import entries_of
from .imm_db import open_fixture_db

pytestmark = pytest.mark.golden


@pytest.fixture
def db(tmp_path: Path) -> ImmutableDBImpl:
    return open_fixture_db(tmp_path, (0, 1))


def points() -> list[RealPoint]:
    return [
        RealPoint(e.block_or_ebb.slot, e.header_hash)  # type: ignore[union-attr]
        for e in entries_of(0) + entries_of(1)
    ]


def test_stream_all_folds_every_block_from_genesis(db: ImmutableDBImpl) -> None:
    def count(blk: CardanoDiskBlock, n: int) -> int:
        assert isinstance(blk, CardanoDiskBlock)
        return n + 1

    assert stream_all(stream_api(db), ORIGIN, lambda pt: pt, 0, count) == 432


def test_stream_after_a_snapshot_point(db: ImmutableDBImpl) -> None:
    pts = points()
    api = stream_api_with(NextItem, BlockComponent.GET_HASH, db)
    got = stream_all(
        api, real_point_to_point(pts[99]), lambda pt: pt, [], lambda h, acc: [*acc, h]
    )
    assert got == [p.hash for p in pts[100:]]


def test_snapshot_newer_than_the_tip_reports_its_point(db: ImmutableDBImpl) -> None:
    pts = points()
    newer = RealPoint(pts[-1].slot + 10, pts[-1].hash)
    out = stream_all(
        stream_api(db), real_point_to_point(newer), lambda pt: ("missing", pt), 0, None
    )  # type: ignore[arg-type]
    assert out == ("missing", newer)


def test_should_stop_ends_the_stream_and_the_iterator_is_released(db: ImmutableDBImpl) -> None:
    pts = points()
    stop_after = pts[9].slot

    def should_stop(slot: int) -> NextItem[int] | NoMoreItems:
        return NoMoreItems.NO_MORE_ITEMS if slot > stop_after else NextItem(slot)

    api = stream_api_with(should_stop, BlockComponent.GET_SLOT, db)
    seen: list[object] = []

    def k(get_next: object) -> list[int]:
        assert callable(get_next)
        out = []
        while not isinstance(item := get_next(), NoMoreItems):
            out.append(item.value)
        seen.append(get_next)
        return out

    assert api.stream_after(ORIGIN, k) == [p.slot for p in pts[:10]]

    # The continuation raising still closes the iterator.
    class Boom(Exception):
        pass

    captured: list[object] = []

    def k_raises(get_next: object) -> None:
        captured.append(get_next)
        raise Boom

    with pytest.raises(Boom):
        api.stream_after(ORIGIN, k_raises)
    # After stream_after returns, getNext reads a closed iterator: exhausted.
    assert captured[0]() is NoMoreItems.NO_MORE_ITEMS  # type: ignore[operator]
    assert seen[0]() is NoMoreItems.NO_MORE_ITEMS  # type: ignore[operator]
