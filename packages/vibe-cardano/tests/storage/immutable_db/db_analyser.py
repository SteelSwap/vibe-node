"""Differential check against Haskell's ``db-analyser --show-slot-block-no``.

``db-analyser`` (ouroboros-consensus-cardano, ``Cardano.Tools.DBAnalyser``)
prints one ``BlockSlotEvent`` per block it streams from an ImmutableDB:
``show blockNo <TAB> show slotNo <TAB> show headerHash``
(Analysis.hs:255-260 and ``showSlotBlockNo``, Analysis.hs:321-329, in
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/unstable-cardano-tools/
Cardano/Tools/DBAnalyser/). A Cardano header hash shows as lowercase hex
(``Show OneEraHash``, HardFork/Combinator/AcrossEras.hs:439-440).

The oracle run happens where a Haskell node's tools are installed, on a copy
of a DB this code wrote (the reverse oracle: Haskell reads our files)::

    db-analyser --db <dir> --only-immutable-db --show-slot-block-no \\
        cardano --config <preview config.json> > show-slot-block-no.txt

and the output file is compared here with what our DB returns for the same
blocks. Run it by hand as::

    python -m tests.storage.immutable_db.db_analyser EXPECTED DB_DIR

(from ``packages/vibe-cardano``). ``test_db_analyser.py`` does the same for
the fixture runs when the expected file is checked in.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.immutable_db import secondary
from vibe.cardano.storage.immutable_db.api import BlockComponent, tuple_component
from vibe.cardano.storage.immutable_db.chunks import ChunkInfo, slot_no_of_block_or_ebb
from vibe.cardano.storage.immutable_db.impl import ImmutableDBImpl

type Row = tuple[int, int, str]
"""``(block_no, slot_no, header hash hex)``."""

_HEX = re.compile(r"\b[0-9a-f]{64}\b")
_INT = re.compile(r"\d+")


def parse_show_slot_block_no(text: str) -> list[Row]:
    """The ``BlockSlotEvent`` rows of a ``--show-slot-block-no`` output. Other
    lines (``Started ...``, ``Done``, log lines) are skipped; a timestamp or
    tracer prefix before the first field is tolerated, as is either ``show``
    of the numbers (``BlockNo 5`` or ``BlockNo {unBlockNo = 5}``).
    """
    rows: list[Row] = []
    for line in text.splitlines():
        fields = line.rstrip("\r").split("\t")
        if len(fields) < 3:
            continue
        bn, sn, h = fields[-3], fields[-2], fields[-1].strip()
        if "BlockNo" not in bn or "SlotNo" not in sn or not _HEX.fullmatch(h):
            continue
        rows.append((int(_INT.findall(bn)[-1]), int(_INT.findall(sn)[-1]), h))
    return rows


_ROW = tuple_component(BlockComponent.GET_HEADER, BlockComponent.GET_SLOT, BlockComponent.GET_HASH)


def our_rows(db: ImmutableDBImpl[Any, Any], points: Iterable[RealPoint]) -> list[Row]:
    """The same rows from our DB: the header's block number, the slot and the
    hash, each read through ``get_block_component``.
    """
    rows: list[Row] = []
    for pt in points:
        found = db.get_block_component(_ROW, pt)
        if not isinstance(found, tuple):
            raise AssertionError(f"{pt}: {found!r}")
        header, slot, h = found
        rows.append((header.get_header_fields().block_no, slot, h.hex()))
    return rows


def points_in(db_dir: Path, chunk_info: ChunkInfo) -> list[RealPoint]:
    """Every block's point, chunk by chunk, from the secondary indices in
    ``db_dir`` (the iterators, which ``db-analyser`` uses, are M7.2.4).
    """
    points: list[RealPoint] = []
    for path in sorted(db_dir.glob("*.secondary")):
        chunk = int(path.stem)
        size = (db_dir / f"{path.stem}.chunk").stat().st_size
        first_ebb = False  # Byron EBBs are not decoded yet (cardano_codec).
        for e in secondary.read_all_entries_in(
            path.read_bytes(), 0, chunk, lambda _e: False, size, first_ebb
        ):
            entry = e.without_block_size
            points.append(
                RealPoint(
                    slot_no_of_block_or_ebb(chunk_info, entry.block_or_ebb), entry.header_hash
                )
            )
    return points


def compare(expected: list[Row], ours: list[Row]) -> list[str]:
    """The differences, as readable lines; empty if the rows agree."""
    problems: list[str] = []
    if len(expected) != len(ours):
        problems.append(f"{len(expected)} rows from db-analyser, {len(ours)} from us")
    for i, (a, b) in enumerate(zip(expected, ours, strict=False)):
        if a != b:
            problems.append(f"row {i}: db-analyser {a}, us {b}")
    return problems


def open_read_only(db_dir: Path, chunk_info: ChunkInfo, points: list[RealPoint]) -> Any:
    """``db_dir`` open at its last chunk with its last block as the tip, as
    validation would leave it (opening is M7.2.2). The tip's block number is
    only reported, never used by the lookups, so it is read from the last
    block's header through the Cardano adapter.
    """
    from vibe.cardano.storage.fs.api import AllowExisting
    from vibe.cardano.storage.immutable_db.api import Tip
    from vibe.cardano.storage.immutable_db.cardano_codec import decode_cardano_disk_block

    from .imm_db import open_db_at

    last_chunk = max(int(p.stem) for p in db_dir.glob("*.secondary"))
    data = (db_dir / f"{last_chunk:05d}.chunk").read_bytes()
    entries = secondary.read_all_entries_in(
        (db_dir / f"{last_chunk:05d}.secondary").read_bytes(),
        0,
        last_chunk,
        lambda _e: False,
        len(data),
        False,
    )
    last_entry = entries[-1].without_block_size
    block_no = decode_cardano_disk_block(data[last_entry.block_offset :]).header.block_no
    last = points[-1]
    return open_db_at(
        db_dir,
        chunk_info=chunk_info,
        chunk=last_chunk,
        tip=Tip(last.slot, False, block_no, last.hash),
        existing=AllowExisting.ALLOW_EXISTING,
    )


def main(argv: list[str]) -> int:  # pragma: no cover - manual oracle run
    from .haskell_db import PREVIEW_CHUNK_INFO

    expected_file, db_dir = Path(argv[0]), Path(argv[1])
    points = points_in(db_dir, PREVIEW_CHUNK_INFO)
    expected = parse_show_slot_block_no(expected_file.read_text())
    db = open_read_only(db_dir, PREVIEW_CHUNK_INFO, points)
    try:
        problems = compare(expected, our_rows(db, points))
    finally:
        db.close_db()
    for p in problems:
        print(p)
    print(f"{len(expected)} rows compared, {len(problems)} differences")
    return 1 if problems else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
