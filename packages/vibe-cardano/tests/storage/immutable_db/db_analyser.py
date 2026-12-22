"""Row-for-row comparison with ``db-analyser --show-slot-block-no``.

``showSlotBlockNo`` streams every header of the ImmutableDB and traces one
``BlockSlotEvent`` per block (vendor/ouroboros-consensus/ouroboros-consensus-cardano/
src/unstable-cardano-tools/Cardano/Tools/DBAnalyser/Analysis.hs:317-329),
shown as ``BlockNo <n>\\tSlotNo <s>\\t<hash hex>`` (Analysis.hs:255-260) on a
stderr line prefixed with ``[<seconds>s] `` (see the recorded trace in
``tests/conformance/toolbox/recorded/db-analyser-store-ledger-502.stderr.txt``).

:func:`show_slot_block_no` produces the same rows by streaming the DB with
:func:`~vibe.cardano.storage.immutable_db.api.stream_all` and ``GET_HEADER``,
and :func:`diff_rows` compares them with a recorded trace.

Record the trace with the 11.2.4 oracle image (``infra/haskell-oracle``), on a
DB directory whose ``immutable/`` holds the chunks to compare (for the
fixture: ``00000``-``00001``, the only run that starts at genesis), e.g.
``DockerOracleToolbox().db_analyser(db, preview_config, "--show-slot-block-no")``
and save ``.trace``. Then::

    uv run python packages/vibe-cardano/tests/storage/immutable_db/db_analyser.py \\
        --expected show-slot-block-no.stderr.txt --immutable <db>/immutable
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.cardano.storage.immutable_db.api import BlockComponent, iterator_to_list, stream_all

_ROW = re.compile(r"BlockNo (\d+)\tSlotNo (\d+)\t([0-9a-f]{64})\s*$")


@dataclass(frozen=True, slots=True, order=True)
class SlotBlockNo:
    """One ``BlockSlotEvent``: block number, slot and header hash."""

    block_no: int
    slot: int
    hash: bytes

    def render(self) -> str:
        return f"BlockNo {self.block_no}\tSlotNo {self.slot}\t{self.hash.hex()}"


def parse_show_slot_block_no(trace: str) -> list[SlotBlockNo]:
    """The ``BlockSlotEvent`` rows of a db-analyser stderr trace, in order;
    other events (``Started``, ``Done``, ...) are skipped.
    """
    rows = []
    for line in trace.splitlines():
        m = _ROW.search(line)
        if m:
            rows.append(SlotBlockNo(int(m[1]), int(m[2]), bytes.fromhex(m[3])))
    return rows


def show_slot_block_no(db: Any) -> list[SlotBlockNo]:
    """Our rows: ``stream_all`` over the DB with ``GET_HEADER`` and ``GET_HASH``,
    as ``showSlotBlockNo`` does with ``processAll_ db registry GetHeader``.
    """
    from vibe.cardano.storage.immutable_db.api import GetApply, GetPure

    pair = GetApply(
        GetApply(GetPure(lambda h: lambda x: (h, x)), BlockComponent.GET_HEADER),
        BlockComponent.GET_HASH,
    )
    return [
        SlotBlockNo(hdr.block_number, hdr.slot, h)
        for hdr, h in iterator_to_list(stream_all(db, pair))
    ]


def diff_rows(expected: list[SlotBlockNo], ours: list[SlotBlockNo]) -> list[str]:
    """Row-by-row differences, empty when the lists are equal."""
    out = []
    for i in range(max(len(expected), len(ours))):
        e = expected[i] if i < len(expected) else None
        o = ours[i] if i < len(ours) else None
        if e != o:
            out.append(
                f"row {i}: haskell {e.render() if e else '<none>'} | "
                f"vibe {o.render() if o else '<none>'}"
            )
    return out


def main(argv: list[str] | None = None) -> int:
    """Compare a recorded trace with our stream of an ImmutableDB directory."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--expected", required=True, type=Path, help="db-analyser stderr trace")
    ap.add_argument("--immutable", required=True, type=Path, help="the immutable/ directory")
    ap.add_argument("--k", type=int, default=432, help="security parameter (preview: 432)")
    args = ap.parse_args(argv)

    from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info

    from .stream_db import open_dir

    expected = parse_show_slot_block_no(args.expected.read_text())
    db = open_dir(args.immutable, cardano_chunk_info(args.k))
    try:
        diffs = diff_rows(expected, show_slot_block_no(db))
    finally:
        db.close_db()
    for d in diffs[:50]:
        print(d)
    print(f"{len(expected)} Haskell rows, {len(diffs)} differences")
    return 1 if diffs or not expected else 0


if __name__ == "__main__":
    if __package__ in (None, ""):
        # Run as a script: make the test package importable.
        sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
        __package__ = "tests.storage.immutable_db"
    sys.exit(main())
