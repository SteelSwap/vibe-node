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
import contextlib
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    IteratorExhausted,
    iterator_to_list,
    stream_all,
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


def _row(header: Any) -> Row:
    """``BlockSlotEvent (blockNo hdr) (blockSlot hdr) (headerHash hdr)``
    (Analysis.hs:326-329): all three from the decoded header, so the hash is
    the header's own (Blake2b-256 of its bytes), not its secondary entry's.
    The two differ only on a header whose bytes were changed in a chunk the
    open did not validate.
    """
    fields = header.get_header_fields()
    return (fields.block_no, fields.slot, fields.hash.hex())


def our_rows(db: Any) -> list[Row]:
    """Our rows: ``stream_all`` over the DB with ``GET_HEADER``, as
    ``showSlotBlockNo`` does with ``processAll_ db registry GetHeader``
    (Analysis.hs:321-329); block number, slot and hash come from the decoded
    header's ``get_header_fields()`` (``HasHeader``). Raises what the stream
    raises; :func:`our_stream` records it instead.
    """
    return [_row(h) for h in iterator_to_list(stream_all(db, BlockComponent.GET_HEADER))]


@dataclass(frozen=True)
class StreamError:
    """How a stream from genesis failed, in the terms both sides can show:
    the ``UnexpectedFailure`` constructor (``kind``, e.g. ``FileSystemError``,
    ``ChecksumMismatchError``; API.hs:394-424), the file it names, and for a
    ``FileSystemError`` the ``fsErrorType`` and ``fsErrorString``
    (fs-api ``FsError``). Any other exception keeps its constructor or type
    name as ``kind``, so it never compares equal to a known failure.
    """

    kind: str
    file: str | None = None
    fs_error_type: str | None = None
    fs_error_string: str | None = None

    def __str__(self) -> str:
        parts = [self.kind]
        if self.fs_error_type is not None:
            parts.append(self.fs_error_type)
        if self.file is not None:
            parts.append(self.file)
        if self.fs_error_string is not None:
            parts.append(repr(self.fs_error_string))
        return " ".join(parts)


@dataclass(frozen=True)
class StreamOutcome:
    """What ``--show-slot-block-no`` streams from genesis: the rows before
    the failure, and the failure (``None`` when it reached the tip).
    """

    rows: tuple[Row, ...]
    error: StreamError | None

    def __str__(self) -> str:
        end = "reached the tip" if self.error is None else f"failed: {self.error}"
        return f"{len(self.rows)} rows, {end}"


_DB_FILE = re.compile(r"\d{5}\.(?:chunk|primary|secondary)")


def _file_name(path: object) -> str | None:
    """The DB file a path names: an ``FsPath``/``FsErrorPath`` or a string."""
    inner = getattr(path, "fs_path", path)
    parts = getattr(inner, "fs_path_to_list", None)
    if parts:
        return str(parts[-1])
    m = _DB_FILE.search(str(path))
    return m.group(0) if m else None


def stream_error_of(e: BaseException) -> StreamError:
    """Our exception as a :class:`StreamError`."""
    from vibe.cardano.storage.fs.api import FsError
    from vibe.cardano.storage.immutable_db.api import FileSystemError

    if isinstance(e, FileSystemError) and isinstance(e.fs_error, FsError):
        fe = e.fs_error
        return StreamError(
            "FileSystemError",
            _file_name(fe.fs_error_path),
            fe.fs_error_type.value,
            fe.fs_error_string,
        )
    return StreamError(type(e).__name__, _file_name(getattr(e, "path", None)))


def our_stream(db: Any) -> StreamOutcome:
    """:func:`our_rows`, stopping at the first exception the stream raises
    (opening it or stepping it) and recording it, as db-analyser's
    ``processAllUntil`` dies on it (Analysis.hs:1048-1068).
    """
    rows: list[Row] = []
    try:
        it = stream_all(db, BlockComponent.GET_HEADER)
        try:
            while not isinstance(step := it.next(), IteratorExhausted):
                rows.append(_row(step.value))
        finally:
            with contextlib.suppress(Exception):
                it.close()
    except Exception as e:  # noqa: BLE001 - every failure is recorded and compared
        return StreamOutcome(tuple(rows), stream_error_of(e))
    return StreamOutcome(tuple(rows), None)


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


def _validation(validate_all: bool) -> str:
    return "validate-all-blocks" if validate_all else "minimum-block-validation"


def db_analyser_tip(
    toolbox: Any, db_root: Path, config: Path, validate_all: bool
) -> tuple[int, str] | None:
    """The tip ``validateAndReopen`` leaves, without streaming a block.

    With no analysis flag the analysis is ``OnlyValidation``
    (``pure OnlyValidation``, Parsers.hs:180), which starts from
    ``GenesisPoint`` and does nothing (Analysis.hs:121; Run.hs:236-240), so
    db-analyser only opens the ImmutableDB, repairing it in place, and prints
    ``ImmutableDB tip:`` (Run.hs:263-264). ``--db-validation`` must be given:
    without it ``OnlyValidation`` forces ``ensureValidateAll``
    (``maybeValidateAll``, Run.hs:295-299). Confirmed on the 11.2.4 image: the
    trace is ``Started OnlyValidation``, ``Done``, and the open of a DB whose
    chunk 0 is emptied succeeds under ``minimum-block-validation``.
    """
    out = toolbox.db_analyser(
        str(db_root), str(config), "--db-validation", _validation(validate_all)
    )
    return parse_immutable_tip(out.stdout)


_UNCAUGHT = re.compile(r"^db-analyser: (.*)", re.MULTILINE | re.DOTALL)
_CONSTRUCTOR = re.compile(r"^(?:UnexpectedFailure|ApiMisuse) \((\w+)")
_FS_TYPE = re.compile(r"fsErrorType = (\w+)")
_FS_PATH = re.compile(r"fsErrorPath = ([^,}]+)")
_FS_STRING = re.compile(r'fsErrorString = "((?:[^"\\]|\\.)*)"')


def parse_stream_failure(stderr: str) -> StreamError | None:
    """The exception db-analyser died with, from GHC's ``db-analyser: <show
    exception>`` on stderr, or ``None`` without one. ``kind`` is the
    ``UnexpectedFailure``/``ApiMisuse`` constructor (API.hs:370-424), else
    the first word shown; the file is the DB file the text names.
    """
    m = _UNCAUGHT.search(stderr)
    if m is None:
        return None
    text = m.group(1)
    c = _CONSTRUCTOR.match(text)
    kind = c.group(1) if c else text.split(maxsplit=1)[0] if text.strip() else "?"
    if kind == "FileSystemError":
        fs_type, fs_path, fs_string = (
            _FS_TYPE.search(text),
            _FS_PATH.search(text),
            _FS_STRING.search(text),
        )
        return StreamError(
            kind,
            _file_name(fs_path.group(1)) if fs_path else None,
            fs_type.group(1) if fs_type else None,
            fs_string.group(1) if fs_string else None,
        )
    return StreamError(kind, _file_name(text))


def db_analyser_stream(
    toolbox: Any, db_root: Path, config: Path, validate_all: bool
) -> StreamOutcome:
    """Run ``db-analyser --show-slot-block-no``: it opens (and repairs) the
    ImmutableDB as :func:`db_analyser_tip` does, then streams every header
    from genesis (Analysis.hs:321-329). Under ``minimum-block-validation``
    the chunks before the most recent valid one are not read on open, so a
    damaged older chunk fails the stream, not the open: e.g. an emptied
    chunk 0 dies on the first header with ``UnexpectedFailure
    (FileSystemError (FsError {fsErrorType = FsReachedEOF, ...}))`` from
    ``hGetExactlyAt`` in ``readHeader`` (Iterator.hs:692-704, the call at
    :698). Returns the rows before the failure and the failure.
    """
    from vibe.tools.oracle.toolbox import ToolboxError

    argv = ("--show-slot-block-no", "--db-validation", _validation(validate_all))
    try:
        out = toolbox.db_analyser(str(db_root), str(config), *argv)
    except ToolboxError as e:
        error = parse_stream_failure(e.stderr) or StreamError(f"exit {e.returncode}")
        return StreamOutcome(tuple(parse_show_slot_block_no(e.stdout + e.stderr)), error)
    return StreamOutcome(tuple(parse_show_slot_block_no(out.stdout + out.trace)), None)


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
