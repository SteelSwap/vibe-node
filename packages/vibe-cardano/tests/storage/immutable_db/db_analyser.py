"""Differential check against Haskell's ``db-analyser --show-slot-block-no``.

``db-analyser`` (ouroboros-consensus-cardano, ``Cardano.Tools.DBAnalyser``)
streams every header of an ImmutableDB and traces one ``BlockSlotEvent`` per
block: ``showSlotBlockNo`` runs ``processAll_ db registry GetHeader``
(Analysis.hs:317-329) and the event shows as
``show blockNo <TAB> show slotNo <TAB> show headerHash`` (Analysis.hs:255-260),
in vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/unstable-cardano-tools/
Cardano/Tools/DBAnalyser/. A Cardano header hash shows as lowercase hex
(``Show OneEraHash``, HardFork/Combinator/AcrossEras.hs:439-440). The trace
goes to stderr with a ``[<seconds>s] `` prefix (see the recorded trace in
``tests/conformance/toolbox/recorded/db-analyser-store-ledger-502.stderr.txt``).

:func:`our_rows` produces the same rows the same way, by streaming the DB with
:func:`~vibe.cardano.storage.immutable_db.api.stream_all` and ``GET_HEADER``,
and :func:`compare` compares them with Haskell's.

The oracle run happens where a Haskell node's tools are installed (the 11.2.4
oracle image, ``infra/haskell-oracle``), on a DB directory whose ``immutable/``
holds the chunks to compare. For the fixture that is chunks ``00000``-``00001``,
the only run that starts at genesis::

    db-analyser --db <dir> --only-immutable-db --show-slot-block-no \\
        cardano --config <preview config.json> 2> show-slot-block-no.stderr.txt

Then compare by hand (from the repository root)::

    uv run python packages/vibe-cardano/tests/storage/immutable_db/db_analyser.py \\
        --expected show-slot-block-no.stderr.txt --immutable <dir>/immutable

``test_db_analyser.py`` runs the same comparison when a recorded trace is
available.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    iterator_to_list,
    stream_all,
    tuple_component,
)

type Row = tuple[int, int, str]
"""``(block_no, slot_no, header hash hex)``."""

_HEX = re.compile(r"\b[0-9a-f]{64}\b")
_INT = re.compile(r"\d+")


def parse_show_slot_block_no(text: str) -> list[Row]:
    """The ``BlockSlotEvent`` rows of a ``--show-slot-block-no`` trace, in
    order. Other lines (``Started ...``, ``Done``, log lines) are skipped; a
    timestamp or tracer prefix before the first field is tolerated, as is
    either ``show`` of the numbers (``BlockNo 5`` or ``BlockNo {unBlockNo = 5}``).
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


def render(row: Row) -> str:
    """A row as ``db-analyser`` shows it (Analysis.hs:255-260)."""
    block_no, slot, h = row
    return f"BlockNo {block_no}\tSlotNo {slot}\t{h}"


_HEADER_AND_HASH = tuple_component(BlockComponent.GET_HEADER, BlockComponent.GET_HASH)


def our_rows(db: Any) -> list[Row]:
    """Our rows: ``stream_all`` over the DB with ``GET_HEADER`` and
    ``GET_HASH``, as ``showSlotBlockNo`` does with ``processAll_ db registry
    GetHeader``; block number and slot come from the decoded header's
    ``get_header_fields()`` (``blockNo``/``blockSlot`` of ``HasHeader``).
    """
    rows: list[Row] = []
    for header, h in iterator_to_list(stream_all(db, _HEADER_AND_HASH)):
        fields = header.get_header_fields()
        rows.append((fields.block_no, fields.slot, h.hex()))
    return rows


def compare(expected: list[Row], ours: list[Row]) -> list[str]:
    """The differences, as readable lines; empty if the rows agree."""
    problems: list[str] = []
    if len(expected) != len(ours):
        problems.append(f"{len(expected)} rows from db-analyser, {len(ours)} from us")
    for i, (a, b) in enumerate(zip(expected, ours, strict=False)):
        if a != b:
            problems.append(f"row {i}: db-analyser {render(a)} | us {render(b)}")
    return problems


def main(argv: list[str] | None = None) -> int:
    """Compare a recorded trace with our stream of an ImmutableDB directory."""
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--expected", required=True, type=Path, help="db-analyser stderr trace")
    ap.add_argument("--immutable", required=True, type=Path, help="the immutable/ directory")
    ap.add_argument("--k", type=int, default=432, help="security parameter (preview: 432)")
    args = ap.parse_args(argv)

    from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info

    from .imm_db import open_dir

    expected = parse_show_slot_block_no(args.expected.read_text())
    db = open_dir(args.immutable, cardano_chunk_info(args.k))
    try:
        problems = compare(expected, our_rows(db))
    finally:
        db.close_db()
    for p in problems[:50]:
        print(p)
    print(f"{len(expected)} rows from db-analyser, {len(problems)} differences")
    return 1 if problems or not expected else 0


if __name__ == "__main__":  # pragma: no cover - manual oracle run
    if __package__ in (None, ""):
        # Run as a script: make the test package importable.
        sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
        __package__ = "tests.storage.immutable_db"
    sys.exit(main())
