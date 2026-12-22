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

    db-analyser --db <dir> --config <preview config.json> \\
        --show-slot-block-no > show-slot-block-no.txt 2>&1

(``<dir>`` is a ChainDB directory, the ImmutableDB in ``<dir>/immutable``;
the 11.2.4 db-analyser always reads the ImmutableDB, Parsers.hs:93-106, and
has no ``--only-immutable-db`` or era subcommand).

Then compare by hand (from the repository root)::

    uv run python packages/vibe-cardano/tests/storage/immutable_db/db_analyser.py \\
        --expected show-slot-block-no.txt --immutable <dir>/immutable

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
from vibe.cardano.storage.immutable_db.chunks import ChunkInfo
from vibe.cardano.storage.immutable_db.impl import ImmutableDBImpl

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


def open_validated(db_dir: Path, chunk_info: ChunkInfo) -> ImmutableDBImpl[Any, Any]:
    """``db_dir`` opened as the node opens it (``VALIDATE_MOST_RECENT_CHUNK``),
    on the Cardano adapter. Opening unfinalises the last chunk's primary
    index, as Haskell's does, so open a copy.
    """
    from vibe.cardano.storage.fs.api import MountPoint
    from vibe.cardano.storage.fs.io import io_has_fs
    from vibe.cardano.storage.immutable_db.cardano_codec import CardanoImmutableCodec
    from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs, open_db

    return open_db(
        ImmutableDbArgs(
            has_fs=io_has_fs(MountPoint(str(db_dir))),
            chunk_info=chunk_info,
            codec_config=CardanoImmutableCodec(),
            spawn=None,
        )
    )


# ---------------------------------------------------------------------------
# Running db-analyser (needs the Haskell oracle image)
# ---------------------------------------------------------------------------

_TIP = re.compile(r"ImmutableDB tip: (.*)")
_SLOT = re.compile(r"SlotNo (?:\{unSlotNo = )?(\d+)")


def parse_immutable_tip(stdout: str) -> tuple[int, str] | None:
    """The ``ImmutableDB tip: <show Point>`` line db-analyser prints after
    its analysis (Run.hs:263-264): ``(slot, hash hex)``, or ``None`` for
    ``Origin``. Raises ``ValueError`` without the line.
    """
    m = _TIP.search(stdout)
    if m is None:
        raise ValueError("no 'ImmutableDB tip:' line in the db-analyser output")
    point = m.group(1)
    slot, h = _SLOT.search(point), _HEX.search(point)
    if slot is None or h is None:
        if "Origin" in point:
            return None
        raise ValueError(f"cannot read the point {point!r}")
    return int(slot.group(1)), h.group(0)


def db_analyser_open(
    toolbox: Any, db_root: Path, config: Path, validate_all: bool
) -> tuple[tuple[int, str] | None, list[Row]]:
    """Run ``db-analyser --show-slot-block-no`` on the ChainDB directory
    ``db_root`` (its ImmutableDB in ``db_root/immutable``), which opens and
    repairs the ImmutableDB in place with Haskell's ``validateAndReopen``:
    ``--db-validation validate-all-blocks`` is ``ValidateAllChunks``,
    ``minimum-block-validation`` is ``ValidateMostRecentChunk``
    (``maybeValidateAll``, defined at Run.hs:295-299 and applied at
    Run.hs:223; Parsers.hs:107-122). Unlike the node, db-analyser's integrity
    check is ``const True`` (Run.hs:195-201, which becomes
    ``immCheckIntegrity`` at ChainDB/Impl/Args.hs:211), so it keeps every
    block whose CRC does not match its secondary entry. Returns the tip
    and the rows streamed. ``toolbox`` is a
    :class:`vibe.tools.oracle.toolbox.DockerOracleToolbox`.
    """
    validation = "validate-all-blocks" if validate_all else "minimum-block-validation"
    out = toolbox.db_analyser(
        str(db_root), str(config), "--show-slot-block-no", "--db-validation", validation
    )
    return parse_immutable_tip(out.stdout), parse_show_slot_block_no(out.stdout + out.trace)


def main(argv: list[str] | None = None) -> int:
    """Compare a recorded trace with our stream of an ImmutableDB directory."""
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--expected", required=True, type=Path, help="db-analyser stderr trace")
    ap.add_argument("--immutable", required=True, type=Path, help="the immutable/ directory")
    ap.add_argument("--k", type=int, default=432, help="security parameter (preview: 432)")
    args = ap.parse_args(argv)

    import shutil
    import tempfile

    from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info

    expected = parse_show_slot_block_no(args.expected.read_text())
    with tempfile.TemporaryDirectory() as tmp:
        # Opening unfinalises the last chunk's primary index, as Haskell's
        # does, so open a copy.
        copy = Path(tmp) / "immutable"
        shutil.copytree(args.immutable, copy)
        db = open_validated(copy, cardano_chunk_info(args.k))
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
