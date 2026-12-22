"""The ``db-analyser --show-slot-block-no`` differential check
(:mod:`.db_analyser`): the parser, our side of the comparison, and the
comparison itself when the oracle's output is checked in.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from .db_analyser import (
    compare,
    open_validated,
    our_rows,
    parse_immutable_tip,
    parse_show_slot_block_no,
    points_in,
)
from .haskell_db import (
    CONSECUTIVE_RUNS,
    FIXTURE_DIR,
    PREVIEW_CHUNK_INFO,
    entries_of,
    fixture_bytes,
    shelley_header_fields,
)
from .test_append_golden import append_run, open_for_run

EXPECTED = FIXTURE_DIR.parent / "db-analyser" / "show-slot-block-no.txt"


def fixture_rows() -> list[tuple[int, int, str]]:
    """The rows ``db-analyser`` must print for the fixture chunks, from the
    raw files and a minimal CBOR reader independent of the code under test.
    """
    rows = []
    for run in CONSECUTIVE_RUNS:
        for chunk in run:
            data = fixture_bytes(chunk, "chunk")
            for e in entries_of(chunk):
                header = data[
                    e.block_offset + e.header_offset : e.block_offset
                    + e.header_offset
                    + e.header_size
                ]
                fields = shelley_header_fields(header)
                rows.append((fields.block_no, fields.slot, e.header_hash.hex()))
    return rows


def test_parse_show_slot_block_no() -> None:
    h1, h2 = "ab" * 32, "0f" * 32
    text = "\n".join(
        [
            "Started ShowSlotBlockNo",
            f"BlockNo 4\tSlotNo 90\t{h1}",
            f"[2026-12-22 00:00:00 UTC] BlockNo {{unBlockNo = 5}}\tSlotNo {{unSlotNo = 93}}\t{h2}",
            "some log line\twith\ttabs",
            "Done",
            "",
        ]
    )
    assert parse_show_slot_block_no(text) == [(4, 90, h1), (5, 93, h2)]


def test_parse_immutable_tip() -> None:
    h = "ab" * 32
    out = f"Started\nImmutableDB tip: At (Block {{blockPointSlot = SlotNo 8620, blockPointHash = {h}}})\n"
    assert parse_immutable_tip(out) == (8620, h)
    assert parse_immutable_tip("ImmutableDB tip: Origin\n") is None
    with pytest.raises(ValueError):
        parse_immutable_tip("Done\n")


@pytest.mark.golden
def test_our_rows_match_the_fixture_headers(tmp_path: Path) -> None:
    """Our side of the comparison, over our appended copy of every fixture
    run: the rows ``db-analyser`` would print for Haskell's own files.
    """
    ours = []
    for run in CONSECUTIVE_RUNS:
        d = tmp_path / f"run-{run[0]}"
        db = open_for_run(d, run, None)
        append_run(db, run)
        db.close_db()
        points = [p for p in points_in(d, PREVIEW_CHUNK_INFO) if p.slot // 4320 in run]
        db = open_validated(d, PREVIEW_CHUNK_INFO)
        ours += our_rows(db, points)
        db.close_db()
    assert compare(fixture_rows(), ours) == []
    assert len(ours) == 892


@pytest.mark.golden
def test_db_analyser_agrees(tmp_path: Path) -> None:
    """Every row ``db-analyser`` printed must be ours, in the same order.

    The fixture's chunks are not contiguous (00000-00001, 30380-30382), and
    ``db-analyser`` streams from genesis, so the oracle output covers the
    0-1 run (a DB directory holding only chunks 00000-00001); the rows are
    matched by slot.
    """
    if not EXPECTED.exists():
        pytest.skip(
            "db-analyser oracle output not checked in: the Haskell tools are not "
            f"reachable from this machine. Produce {EXPECTED.name} with "
            "`db-analyser --db <dir with immutable/ holding chunks 00000-00001> "
            "--config <preview config> --show-slot-block-no` and put it in "
            "tests/fixtures/haskell-db/preview/db-analyser/"
        )
    expected = parse_show_slot_block_no(EXPECTED.read_text())
    assert expected, "no BlockSlotEvent rows in the oracle output"
    d = tmp_path / "ours"
    db = open_for_run(d, CONSECUTIVE_RUNS[0], None)
    append_run(db, CONSECUTIVE_RUNS[0])
    db.close_db()
    points = points_in(d, PREVIEW_CHUNK_INFO)
    db = open_validated(d, PREVIEW_CHUNK_INFO)
    try:
        ours = our_rows(db, points)
    finally:
        db.close_db()
    slots = {row[1] for row in expected}
    assert compare(expected, [row for row in ours if row[1] in slots]) == []
