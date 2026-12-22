"""The ``db-analyser --show-slot-block-no`` differential check
(:mod:`.db_analyser`, cardano-node 11.2.4): the parser, our side of the
comparison, and the comparison itself when a trace recorded by the Haskell
oracle is available.

The differential test is marked ``oracle``: until a trace is recorded it is
skipped, and it fails under ``--require-oracles``.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from .db_analyser import (
    compare,
    main,
    open_validated,
    our_rows,
    parse_immutable_tip,
    parse_show_slot_block_no,
    render,
)
from .haskell_db import (
    CONSECUTIVE_RUNS,
    FIXTURE_DIR,
    PREVIEW_CHUNK_INFO,
    REPO,
    entries_of,
    fixture_bytes,
    shelley_header_fields,
)
from .imm_db import open_fixture_db
from .test_append_golden import append_run, open_for_run

RECORDED_TRACE = (
    REPO / "tests/conformance/toolbox/recorded/db-analyser-store-ledger-502.stderr.txt"
)
"""A real 11.2.4 ``db-analyser`` stderr trace (one ``BlockSlotEvent``)."""

EXPECTED = FIXTURE_DIR.parent / "db-analyser" / "show-slot-block-no.txt"
"""Where a checked-in oracle trace for fixture chunks 00000-00001 goes."""

EXPECTED_ENV = "VIBE_DB_ANALYSER_SHOW_SLOT_BLOCK_NO"
"""Or: the path of such a trace, recorded elsewhere."""


def fixture_rows(run: tuple[int, ...]) -> list[tuple[int, int, str]]:
    """The rows ``db-analyser`` must print for the fixture chunks of ``run``,
    from the raw files and a minimal CBOR reader independent of the code
    under test.
    """
    rows = []
    for chunk in run:
        data = fixture_bytes(chunk, "chunk")
        for e in entries_of(chunk):
            header = data[
                e.block_offset + e.header_offset : e.block_offset + e.header_offset + e.header_size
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


def test_parser_reads_a_recorded_11_2_4_trace() -> None:
    assert parse_show_slot_block_no(RECORDED_TRACE.read_text()) == [
        (0, 7, "84d0e01270b674ee6cbf0758a150860efd7ceba132bc7bf02e20c858c3611697")
    ]


@pytest.mark.golden
def test_our_rows_match_haskell_files(tmp_path: Path) -> None:
    """Our stream of Haskell's own fixture chunks (0-1, the run from genesis)
    gives the rows the independent reader finds in them, and the comparison
    and the script work end to end.
    """
    db = open_fixture_db(tmp_path, CONSECUTIVE_RUNS[0])
    try:
        rows = our_rows(db)
    finally:
        db.close_db()
    assert compare(fixture_rows(CONSECUTIVE_RUNS[0]), rows) == []
    assert len(rows) == 432
    # The comparison itself: identical rows give no differences, a changed one does.
    assert compare(rows, rows) == []
    bn, slot, h = rows[-1]
    assert len(compare(rows, [*rows[:-1], (bn + 1, slot, h)])) == 1
    # The script end to end, on a trace in db-analyser's stderr format.
    trace = tmp_path / "trace.txt"
    trace.write_text("".join(f"[0.1s] {render(r)}\n" for r in rows) + "[0.2s] Done\n")
    assert main(["--expected", str(trace), "--immutable", str(tmp_path)]) == 0


@pytest.mark.golden
def test_our_rows_over_our_appended_copy(tmp_path: Path) -> None:
    """The same rows from the files our appender wrote for the 0-1 run (the
    reverse direction: db-analyser would read these files).
    """
    run = CONSECUTIVE_RUNS[0]
    db = open_for_run(tmp_path, run, None)
    append_run(db, run)
    db.close_db()
    sdb = open_validated(tmp_path, PREVIEW_CHUNK_INFO)
    try:
        assert compare(fixture_rows(run), our_rows(sdb)) == []
    finally:
        sdb.close_db()


def _expected_trace() -> Path | None:
    if p := os.environ.get(EXPECTED_ENV):
        return Path(p)
    return EXPECTED if EXPECTED.exists() else None


@pytest.mark.oracle
@pytest.mark.golden
@pytest.mark.skipif(
    _expected_trace() is None,
    reason=(
        "pending Haskell oracle access: db-analyser 11.2.4 (infra/haskell-oracle) is not "
        "reachable from this machine. Record `db-analyser --db <ChainDB dir whose immutable/ holds "
        "chunks 00000-00001> --config <preview config> --show-slot-block-no` and put "
        f"the stderr trace at tests/fixtures/haskell-db/preview/db-analyser/{EXPECTED.name} "
        f"or set {EXPECTED_ENV}"
    ),
)
def test_db_analyser_agrees(tmp_path: Path) -> None:
    """Every row ``db-analyser`` printed is ours, in the same order, over the
    files our appender wrote for fixture chunks 00000-00001.
    """
    trace = _expected_trace()
    assert trace is not None
    expected = parse_show_slot_block_no(trace.read_text())
    assert len(expected) == 432, "the trace must cover fixture chunks 00000-00001"
    run = CONSECUTIVE_RUNS[0]
    db = open_for_run(tmp_path, run, None)
    append_run(db, run)
    db.close_db()
    sdb = open_validated(tmp_path, PREVIEW_CHUNK_INFO)
    try:
        assert compare(expected, our_rows(sdb)) == []
    finally:
        sdb.close_db()
