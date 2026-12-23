"""The crash-cut corpus for ImmutableDB validation, and the outcome Haskell's
``validateAndReopen`` gives on each case.

A case is a DB directory built from the Haskell-written preview fixture
chunks (``haskell_db``) with one thing broken: a chunk file cut at a block
boundary or inside a block, a byte of a block changed, a crash between the
chunk write and the index writes, an index file deleted, cut or changed, a
chunk file deleted, a stray later chunk. Each case also says how many leading
blocks of each chunk Haskell's parser keeps (``valid``): the blocks before
the first one that does not decode, fails its CRC and its integrity check,
or is cut.

:func:`haskell_outcome` derives the result of opening the case with a
validation policy from the rules of ``Impl/Validation.hs`` (pin
``release-ouroboros-consensus-5.5.0.0``), written independently of the code
under test:

* ``ValidateAllChunks`` (Validation.hs:188-265) walks the chunks from 0. A
  missing chunk file stops the walk (``MissingChunkFile``, Validation.hs:
  379-382), as does a chunk whose first kept block does not point back to the
  last valid block (``ChunkFileDoesntFit``, Validation.hs:422-431: once a
  chunk is cut short, the next chunk's first block no longer fits, and chunk
  0's must point to genesis). The tip is the last valid block before the stop.
* ``ValidateMostRecentChunk`` (Validation.hs:271-306) takes the most recent
  chunk on disk and goes back one chunk at a time to the first that keeps a
  block; earlier chunks are not read.
* The chunk of the tip is truncated to its kept blocks and its two index
  files are rebuilt from them, unfinalised (it is the most recent chunk:
  ``ShouldNotBeFinalised``, Validation.hs:216-218, 293). Every later file is
  removed (``removeFilesStartingFrom``, Validation.hs:263, 297). Under
  ``ValidateAllChunks`` the earlier chunks are valid and complete, so they
  end up as Haskell wrote them (finalised); under
  ``ValidateMostRecentChunk`` they are left as they are, broken or not.
* No valid block at all: every file is removed and the DB is empty
  (Validation.hs:259-261, 302-306), with chunk 0's three files created
  afresh when it opens (Validation.hs:118-120).

The integrity check decides the blocks whose CRC cannot be confirmed by a
secondary entry. :func:`oracle_integrity` stands in for Haskell's
``verifyBlockIntegrity`` (KES signature and body hash): it accepts exactly
the blocks Haskell wrote. Every corrupted block in the corpus has a changed
byte inside its header's KES signature, which ``verifyBlockIntegrity``
rejects. With the default fail-closed check
(:func:`~vibe.cardano.storage.immutable_db.impl.integrity_unavailable`) only
CRC-confirmed blocks are kept; ``valid_fail_closed`` gives the counts then.
"""

from __future__ import annotations

import functools
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.storage.immutable_db.api import Tip
from vibe.cardano.storage.immutable_db.types import ValidationPolicy

from .haskell_db import (
    CONSECUTIVE_RUNS,
    PREVIEW_CHUNK_INFO,
    entries_of,
    fixture_bytes,
    shelley_header_fields,
)

CHUNK_SLOTS = PREVIEW_CHUNK_INFO.chunk_size.num_regular_blocks
PRIMARY_OFFSETS = CHUNK_SLOTS + 2
"""Offsets in a finalised preview primary index: one per relative slot (EBB
slot included) plus the end offset."""

EXTS = ("chunk", "primary", "secondary")


def name(chunk: int, ext: str) -> str:
    return f"{chunk:05d}.{ext}"


@dataclass(frozen=True)
class FixtureChunk:
    """One fixture chunk: its files, its blocks' extents and tips."""

    chunk: int
    files: dict[str, bytes]
    starts: tuple[int, ...]
    ends: tuple[int, ...]
    header_ends: tuple[int, ...]
    """Offset (in the chunk file) just past each block's header."""
    tips: tuple[Tip, ...]
    rel_slots: tuple[int, ...]

    @property
    def n(self) -> int:
        return len(self.starts)


@functools.cache
def fixture_chunk(chunk: int) -> FixtureChunk:
    data = fixture_bytes(chunk, "chunk")
    entries = entries_of(chunk)
    starts = tuple(e.block_offset for e in entries)
    ends = (*starts[1:], len(data))
    header_ends = tuple(e.block_offset + e.header_offset + e.header_size for e in entries)
    tips = []
    rel_slots = []
    for e, header_end in zip(entries, header_ends, strict=True):
        fields = shelley_header_fields(data[header_end - e.header_size : header_end])
        tips.append(Tip(fields.slot, False, fields.block_no, e.header_hash))
        rel_slots.append(fields.slot - chunk * CHUNK_SLOTS + 1)
    return FixtureChunk(
        chunk,
        {ext: fixture_bytes(chunk, ext) for ext in EXTS},
        starts,
        ends,
        header_ends,
        tuple(tips),
        tuple(rel_slots),
    )


@functools.cache
def haskell_blocks() -> frozenset[bytes]:
    """The bytes of every block Haskell wrote in the fixture."""
    out = set()
    for run in CONSECUTIVE_RUNS:
        for chunk in run:
            fc = fixture_chunk(chunk)
            data = fc.files["chunk"]
            out.update(data[s:e] for s, e in zip(fc.starts, fc.ends, strict=True))
    return frozenset(out)


def oracle_integrity(blk: Any) -> bool:
    """Haskell's ``verifyBlockIntegrity`` on the corpus: true exactly for the
    blocks Haskell wrote (see the module docstring).
    """
    return blk.raw in haskell_blocks()


def primary_bytes(chunk: int, k: int, finalised: bool) -> bytes:
    """The primary index Haskell writes for the first ``k`` blocks of a
    fixture chunk: the prefix of Haskell's own (finalised) file up to the
    end offset of block ``k - 1``, padded to the end of the chunk with the
    last offset when ``finalised`` (``reconstructPrimaryIndex``,
    Validation.hs:555-609; ``backfillChunk``, Primary.hs:640-659).
    """
    fc = fixture_chunk(chunk)
    if k == 0:
        out = b"\x01" + bytes(4)
        nb = 1
    else:
        nb = fc.rel_slots[k - 1] + 2
        out = fc.files["primary"][: 1 + 4 * nb]
    if finalised:
        out += (56 * k).to_bytes(4) * (PRIMARY_OFFSETS - nb)
    return out


@dataclass
class Case:
    """One corpus case: the files on disk and the blocks the parser keeps.

    ``valid`` maps every chunk with a chunk file on disk to the number of
    leading blocks Haskell keeps with a real integrity check;
    ``valid_fail_closed`` overrides it for the fail-closed check (when the
    two differ). ``broken`` is the chunk the case breaks.
    """

    name: str
    run: tuple[int, ...]
    files: dict[str, bytes]
    valid: dict[int, int]
    broken: int
    valid_fail_closed: dict[int, int] = field(default_factory=dict)

    def kept(self, fail_closed: bool) -> dict[int, int]:
        return {**self.valid, **self.valid_fail_closed} if fail_closed else self.valid


@dataclass(frozen=True)
class Outcome:
    """What ``validateAndReopen`` leaves: the tip (chunk and number of kept
    blocks in it), or ``None`` for an empty DB, and every file's bytes.
    """

    tip: tuple[int, int] | None
    files: dict[str, bytes]

    def tip_value(self) -> Tip | None:
        if self.tip is None:
            return None
        chunk, k = self.tip
        return fixture_chunk(chunk).tips[k - 1]


def haskell_outcome(case: Case, policy: ValidationPolicy, fail_closed: bool = False) -> Outcome:
    """The outcome of opening ``case`` with ``policy`` (module docstring)."""
    valid = case.kept(fail_closed)
    on_disk = sorted(valid)
    tip: tuple[int, int] | None = None
    if policy is ValidationPolicy.VALIDATE_ALL_CHUNKS:
        complete = True  # every block so far kept: the next chunk still fits
        chunk = 0
        while on_disk and chunk <= on_disk[-1]:
            if chunk not in valid:
                break  # MissingChunkFile
            k = valid[chunk]
            n = fixture_chunk(chunk).n if chunk in case.run else 0
            if k > 0:
                # The first block's previous hash: genesis for chunk 0, else
                # the last block of the chunk before it.
                if not complete or (chunk > 0 and tip is None):
                    break  # ChunkFileDoesntFit
                tip = (chunk, k)
            complete = complete and k == n
            chunk += 1
    else:
        for chunk in reversed(on_disk):
            if valid[chunk] > 0:
                tip = (chunk, valid[chunk])
                break

    files: dict[str, bytes] = {}
    if tip is None:
        # Everything is removed, then the DB opens chunk 0 afresh
        # (``mkOpenState ... MustBeNew``, State.hs:100-137): an empty chunk
        # file and secondary index, and a primary index holding its version
        # byte and offset 0 (``Primary.open``, Primary.hs:413-441).
        files = {name(0, "chunk"): b"", name(0, "primary"): b"\x01" + bytes(4)}
        files[name(0, "secondary")] = b""
    else:
        tip_chunk, k = tip
        if policy is ValidationPolicy.VALIDATE_ALL_CHUNKS:
            # Validated, complete and finalised: rebuilt as Haskell wrote them.
            for chunk in on_disk:
                if chunk < tip_chunk:
                    for ext in EXTS:
                        files[name(chunk, ext)] = fixture_chunk(chunk).files[ext]
        else:
            # Not read: left as they are.
            for file_name, data in case.files.items():
                if int(file_name.split(".")[0]) < tip_chunk:
                    files[file_name] = data
        fc = fixture_chunk(tip_chunk)
        files[name(tip_chunk, "chunk")] = fc.files["chunk"][: fc.ends[k - 1]]
        files[name(tip_chunk, "secondary")] = fc.files["secondary"][: 56 * k]
        files[name(tip_chunk, "primary")] = primary_bytes(tip_chunk, k, finalised=False)
    return Outcome(tip, files)


# ---------------------------------------------------------------------------
# Building the cases
# ---------------------------------------------------------------------------


def _run_files(run: tuple[int, ...], upto: int | None = None) -> dict[str, bytes]:
    files = {}
    for chunk in run:
        if upto is not None and chunk > upto:
            break
        for ext in EXTS:
            files[name(chunk, ext)] = fixture_chunk(chunk).files[ext]
    return files


def _full(run: tuple[int, ...], upto: int | None = None) -> dict[int, int]:
    return {c: fixture_chunk(c).n for c in run if upto is None or c <= upto}


def _bump(data: bytes, offset: int) -> bytes:
    """Haskell's ``Corrupt``: add 1 to one byte (TestBlock.hs:932-944)."""
    return data[:offset] + bytes([(data[offset] + 1) % 256]) + data[offset + 1 :]


BLOCK_FAMILIES = (
    "cut-at-boundary",
    "cut-mid-block",
    "corrupt-byte",
    "crash-before-indices",
    "crash-before-primary",
    "crash-mid-block-write",
)
"""Cases made for every block of a chunk."""

INDEX_FAMILIES = (
    "delete-primary",
    "drop-1-byte-primary",
    "drop-1-offset-primary",
    "corrupt-primary",
    "delete-secondary",
    "drop-1-byte-secondary",
    "drop-1-entry-secondary",
    "corrupt-secondary-crc",
    "delete-chunk",
)
"""Cases made once per chunk."""

STRAY_FAMILIES = ("stray-index-files", "stray-empty-chunk", "stray-garbage-chunk")
"""Cases made once per run: files of a chunk after the run's last one."""


def block_cases(run: tuple[int, ...], chunk: int, family: str) -> Iterator[Case]:
    """One case per block ``i`` of ``chunk``."""
    fc = fixture_chunk(chunk)
    data = fc.files["chunk"]
    for i in range(fc.n):
        start, end = fc.starts[i], fc.ends[i]
        mid = start + (end - start) // 2
        valid = _full(run)
        fail_closed: dict[int, int] = {}
        if family == "cut-at-boundary":
            files = _run_files(run)
            files[name(chunk, "chunk")] = data[:start]
            valid[chunk] = i
        elif family == "cut-mid-block":
            files = _run_files(run)
            files[name(chunk, "chunk")] = data[:mid]
            valid[chunk] = i
        elif family == "corrupt-byte":
            files = _run_files(run)
            # Inside the KES signature, the last item of the header.
            files[name(chunk, "chunk")] = _bump(data, fc.header_ends[i] - 20)
            valid[chunk] = i
        else:
            # A crash while appending block i: the DB holds the run up to this
            # chunk, the earlier blocks of this chunk with their indices
            # (primary index unfinalised, as the open chunk's is), and:
            files = _run_files(run, upto=chunk)
            valid = _full(run, upto=chunk)
            if family == "crash-before-indices":
                # block i written, neither index entry
                files[name(chunk, "chunk")] = data[:end]
                files[name(chunk, "secondary")] = fc.files["secondary"][: 56 * i]
                valid[chunk] = i + 1
                fail_closed = {chunk: i}
            elif family == "crash-before-primary":
                # block i and its secondary entry written, not its offsets
                files[name(chunk, "chunk")] = data[:end]
                files[name(chunk, "secondary")] = fc.files["secondary"][: 56 * (i + 1)]
                valid[chunk] = i + 1
            elif family == "crash-mid-block-write":
                # block i partly written
                files[name(chunk, "chunk")] = data[:mid]
                files[name(chunk, "secondary")] = fc.files["secondary"][: 56 * i]
                valid[chunk] = i
            else:
                raise ValueError(family)
            files[name(chunk, "primary")] = primary_bytes(chunk, i, finalised=False)
        yield Case(f"{family}-{chunk}-{i}", run, files, valid, chunk, fail_closed)


def index_case(run: tuple[int, ...], chunk: int, family: str) -> Case:
    fc = fixture_chunk(chunk)
    files = _run_files(run)
    valid = _full(run)
    fail_closed: dict[int, int] = {}
    p, s = name(chunk, "primary"), name(chunk, "secondary")
    match family:
        case "delete-primary":
            del files[p]
        case "drop-1-byte-primary":
            files[p] = files[p][:-1]
        case "drop-1-offset-primary":
            files[p] = files[p][:-4]
        case "corrupt-primary":
            files[p] = _bump(files[p], 1 + 4 * (fc.rel_slots[fc.n // 2] + 1) - 1)
        case "delete-secondary":
            del files[s]
            fail_closed = {chunk: 0}
        case "drop-1-byte-secondary":
            files[s] = files[s][:-1]
            fail_closed = {chunk: 0}
        case "drop-1-entry-secondary":
            files[s] = files[s][:-56]
            fail_closed = {chunk: fc.n - 1}
        case "corrupt-secondary-crc":
            j = fc.n // 2
            files[s] = _bump(files[s], 56 * j + 12)  # the CRC field of entry j
            fail_closed = {chunk: j}
        case "delete-chunk":
            del files[name(chunk, "chunk")]
            del valid[chunk]
        case _:
            raise ValueError(family)
    return Case(f"{family}-{chunk}", run, files, valid, chunk, fail_closed)


def stray_case(run: tuple[int, ...], family: str) -> Case:
    last = run[-1]
    files = _run_files(run)
    valid = _full(run)
    match family:
        case "stray-index-files":
            stray = last + 1
            files[name(stray, "primary")] = b"\x01" + bytes(4)
            files[name(stray, "secondary")] = b""
        case "stray-empty-chunk":
            stray = last + 3
            files[name(stray, "chunk")] = b""
            valid[stray] = 0
        case "stray-garbage-chunk":
            stray = last + 2
            files[name(stray, "chunk")] = b"\xff not a block"
            valid[stray] = 0
        case _:
            raise ValueError(family)
    return Case(f"{family}-{stray}", run, files, valid, stray)


def untouched_case(run: tuple[int, ...]) -> Case:
    return Case("untouched", run, _run_files(run), _full(run), run[-1])
