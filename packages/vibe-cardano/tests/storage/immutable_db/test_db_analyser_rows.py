"""``db-analyser --show-slot-block-no`` against our stream (cardano-node 11.2.4).

The differential check needs a trace recorded by the Haskell oracle image on
the fixture chunks; until one is recorded the comparison is skipped (and,
being marked ``oracle``, fails under ``--require-oracles``). The parser and
our side of the comparison are checked here on their own.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from .db_analyser import (
    SlotBlockNo,
    diff_rows,
    main,
    parse_show_slot_block_no,
    show_slot_block_no,
)
from .haskell_db import REPO, entries_of
from .stream_db import open_fixture_db

RECORDED_TRACE = (
    REPO / "tests/conformance/toolbox/recorded/db-analyser-store-ledger-502.stderr.txt"
)

EXPECTED_ENV = "VIBE_DB_ANALYSER_SHOW_SLOT_BLOCK_NO"
"""Path of a ``db-analyser --show-slot-block-no`` stderr trace recorded on a
DB whose ``immutable/`` holds fixture chunks 00000-00001."""


def test_parser_reads_a_recorded_11_2_4_trace() -> None:
    rows = parse_show_slot_block_no(RECORDED_TRACE.read_text())
    assert rows == [
        SlotBlockNo(
            0, 7, bytes.fromhex("84d0e01270b674ee6cbf0758a150860efd7ceba132bc7bf02e20c858c3611697")
        )
    ]


def test_our_rows_cover_the_fixture_chain(tmp_path: Path) -> None:
    db = open_fixture_db(tmp_path, (0, 1))
    rows = show_slot_block_no(db)
    entries = entries_of(0) + entries_of(1)
    assert [(r.slot, r.hash) for r in rows] == [
        (e.block_or_ebb.slot, e.header_hash)  # type: ignore[union-attr]
        for e in entries
    ]
    assert [r.block_no for r in rows] == list(range(rows[0].block_no, rows[0].block_no + 432))
    # The comparison itself: identical rows give no differences, a changed one does.
    assert diff_rows(rows, rows) == []
    changed = [*rows[:-1], SlotBlockNo(rows[-1].block_no + 1, rows[-1].slot, rows[-1].hash)]
    assert len(diff_rows(rows, changed)) == 1
    # The script end to end, on a trace in db-analyser's format.
    trace = tmp_path / "trace.txt"
    trace.write_text("".join(f"[0.1s] {r.render()}\n" for r in rows) + "[0.2s] Done\n")
    db.close_db()
    assert main(["--expected", str(trace), "--immutable", str(tmp_path)]) == 0


@pytest.mark.oracle
@pytest.mark.skipif(
    not os.environ.get(EXPECTED_ENV),
    reason=(
        "pending Haskell oracle access: db-analyser 11.2.4 (infra/haskell-oracle) "
        "is not reachable from this machine; record `db-analyser --show-slot-block-no` "
        f"on fixture chunks 00000-00001 and set {EXPECTED_ENV} to the stderr trace"
    ),
)
def test_rows_match_db_analyser_show_slot_block_no(tmp_path: Path) -> None:
    expected = parse_show_slot_block_no(Path(os.environ[EXPECTED_ENV]).read_text())
    assert len(expected) == 432
    db = open_fixture_db(tmp_path, (0, 1))
    assert diff_rows(expected, show_slot_block_no(db)) == []
