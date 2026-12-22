"""Validating the ImmutableDB's files when it is opened, and repairing them.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.Impl.Validation``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/Impl/Validation.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Validation.hs``).

The chunk files are the source of truth; the index files are rebuilt from
them when they are missing, unreadable or disagree. A chunk file is
truncated at its first block that does not decode, fails its check (the CRC
from the secondary index, else the integrity check) or does not point back
to the block before it. Later chunks are then removed: with
``VALIDATE_ALL_CHUNKS`` because the next chunk no longer fits onto the
truncated one, with ``VALIDATE_MOST_RECENT_CHUNK`` because only the most
recent chunk with a valid block is kept. The tip is the last valid block.

Validation runs before the DB is open, on files nobody else has open, so it
reads and writes them directly instead of through the index cache.
"""

from __future__ import annotations

import enum
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.network.block import GENESIS_HASH, ORIGIN, BlockHash, ChainHash, Origin
from vibe.cardano.storage.fs.api import AllowExisting, AppendMode, HasFS, mk_fs_path, with_file
from vibe.cardano.storage.immutable_db import primary, secondary
from vibe.cardano.storage.immutable_db.api import InvalidFileError, Tip
from vibe.cardano.storage.immutable_db.cache import CacheConfig, CacheEnv
from vibe.cardano.storage.immutable_db.chunks import (
    FIRST_CHUNK_NO,
    ChunkInfo,
    ChunkNo,
    NextRelativeSlot,
    NoMoreRelativeSlots,
    chunk_slot_for_block_or_ebb,
    compare_relative_slot,
    first_block_or_ebb,
    next_chunk_no,
    next_relative_slot,
    prev_chunk_no,
    unsafe_epoch_no_to_chunk_no,
)
from vibe.cardano.storage.immutable_db.index import cached_index
from vibe.cardano.storage.immutable_db.parser import BlockSummary, parse_chunk_file
from vibe.cardano.storage.immutable_db.secondary import ENTRY_SIZE, Entry
from vibe.cardano.storage.immutable_db.state import OpenState, mk_open_state
from vibe.cardano.storage.immutable_db.types import (
    EBB,
    Block,
    BlockOrEBB,
    ChunkFileDoesntFit,
    ChunkValidationEvent,
    InvalidChunkFile,
    InvalidPrimaryIndex,
    InvalidSecondaryIndex,
    Migrating,
    MissingChunkFile,
    MissingPrimaryIndex,
    MissingSecondaryIndex,
    NoValidLastLocation,
    RewritePrimaryIndex,
    RewriteSecondaryIndex,
    StartedValidatingChunk,
    TraceCacheEvent,
    TraceChunkValidation,
    ValidatedChunk,
    ValidatedLastLocation,
    ValidationPolicy,
    WithCacheEvent,
    is_block_or_ebb,
)
from vibe.cardano.storage.immutable_db.util import (
    db_files_on_disk,
    fs_path_chunk_file,
    fs_path_primary_index_file,
    fs_path_secondary_index_file,
    parse_db_file,
    remove_files_starting_from,
    wrap_fs_error,
)

__all__ = [
    "ShouldBeFinalised",
    "ValidateEnv",
    "migrate",
    "reconstruct_primary_index",
    "validate",
    "validate_all_chunks",
    "validate_and_reopen",
    "validate_chunk",
    "validate_most_recent_chunk",
]

_MAX_WORD64 = (1 << 64) - 1


@dataclass(frozen=True, slots=True)
class ValidateEnv[H, Blk]:
    """What validation needs.

    Haskell: ``ValidateEnv{hasFS, chunkInfo, tracer, cacheConfig,
    codecConfig, checkIntegrity}`` (Validation.hs:64-76). ``codec_config`` is
    the block codec, an :class:`~.impl.ImmutableDbCodec`; ``tracer``
    receives :data:`~.types.TraceEvent`\\ s.
    """

    has_fs: HasFS[H]
    chunk_info: ChunkInfo
    tracer: Callable[[object], None] | None
    cache_config: CacheConfig
    codec_config: Any
    check_integrity: Callable[[Blk], bool]

    def trace(self, event: object) -> None:
        if self.tracer is not None:
            self.tracer(event)


class ShouldBeFinalised(enum.Enum):
    """Whether a chunk's primary index must be padded to the end of the chunk:
    every chunk but the most recent one is.

    Haskell: ``ShouldBeFinalised`` (Validation.hs:308-316).
    """

    SHOULD_BE_FINALISED = "ShouldBeFinalised"
    SHOULD_NOT_BE_FINALISED = "ShouldNotBeFinalised"


class _TruncateFromHere(Exception):
    """The chunk is missing or does not fit onto the previous one: everything
    from it on goes. The ``throwError ()`` of ``validateChunk``'s ``ExceptT ()``
    (Validation.hs:376-382, 425-431); never leaves this module.
    """


type _ValidationTracer = Callable[[TraceChunkValidation], None]


def _chunk_tracer[H, Blk](env: ValidateEnv[H, Blk]) -> _ValidationTracer:
    """``ChunkValidationEvent`` around each event (Validation.hs:174-182)."""
    return lambda event: env.trace(ChunkValidationEvent(event))


# ---------------------------------------------------------------------------
# Opening (Validation.hs:78-126)
# ---------------------------------------------------------------------------


def validate_and_reopen[H, Blk](
    env: ValidateEnv[H, Blk],
    policy: ValidationPolicy,
    *,
    spawn: Callable[[Callable[[], None]], object] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> OpenState[H]:
    """Validate the files as ``policy`` says (:func:`validate`), then open the
    index cache at the chunk of the tip found and the chunk's write handles.

    ``spawn`` starts the cache's expiry loop (Haskell forks it in the
    registry). File-system errors become :class:`~.api.FileSystemError`.

    Haskell: ``validateAndReopen`` (Validation.hs:80-126).
    """
    with wrap_fs_error():
        chunk, tip = validate(env, policy)

        def cache_tracer(event: TraceCacheEvent) -> None:
            env.trace(WithCacheEvent(event))

        index: CacheEnv[H] = cached_index(
            env.has_fs,
            cache_tracer if env.tracer is not None else None,
            env.cache_config,
            env.chunk_info,
            chunk,
            spawn=spawn,
            clock=clock,
        )
        try:
            if isinstance(tip, Origin):
                assert chunk == FIRST_CHUNK_NO
                env.trace(NoValidLastLocation())
                return mk_open_state(env.has_fs, index, chunk, ORIGIN, AllowExisting.MUST_BE_NEW)
            env.trace(ValidatedLastLocation(chunk, tip))
            return mk_open_state(env.has_fs, index, chunk, tip, AllowExisting.ALLOW_EXISTING)
        except BaseException:
            index.close()
            raise


def validate[H, Blk](
    env: ValidateEnv[H, Blk], policy: ValidationPolicy
) -> tuple[ChunkNo, Tip | Origin]:
    """Migrate old files (:func:`migrate`), then validate the chunks as
    ``policy`` says; return the chunk of the tip and the tip. With no chunk
    file on disk, any left-over index files are removed and the DB is empty.

    Haskell: ``validate`` (Validation.hs:137-182).
    """
    migrate(env)
    chunk_files, _, _ = db_files_on_disk(env.has_fs.list_directory(mk_fs_path([])))
    if not chunk_files:
        remove_files_starting_from(env.has_fs, FIRST_CHUNK_NO)
        return FIRST_CHUNK_NO, ORIGIN
    last_chunk_on_disk = max(chunk_files)
    match policy:
        case ValidationPolicy.VALIDATE_ALL_CHUNKS:
            return validate_all_chunks(env, last_chunk_on_disk)
        case ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK:
            return validate_most_recent_chunk(env, last_chunk_on_disk)
    raise ValueError(f"not a validation policy: {policy!r}")


# ---------------------------------------------------------------------------
# The two policies (Validation.hs:184-306)
# ---------------------------------------------------------------------------


def validate_all_chunks[H, Blk](
    env: ValidateEnv[H, Blk], last_chunk: ChunkNo
) -> tuple[ChunkNo, Tip | Origin]:
    """Validate every chunk from the first to ``last_chunk``, each against the
    last block of the chunks before it, keeping the last valid block. Stop
    at the first chunk that is missing or does not fit; remove the chunks
    after the one holding the last valid block, and unfinalise that chunk's
    primary index if chunks after it were validated (it is now the most
    recent one).

    Haskell: ``validateAllChunks`` (Validation.hs:188-265), its ``go``,
    ``continueOrStop`` and ``cleanup``, as a loop.
    """
    has_fs = env.has_fs
    tracer = _chunk_tracer(env)

    def cleanup(last_valid: tuple[ChunkNo, Tip | Origin], last_validated: ChunkNo) -> None:
        last_valid_chunk, tip = last_valid
        if isinstance(tip, Origin):
            remove_files_starting_from(has_fs, FIRST_CHUNK_NO)
            return
        remove_files_starting_from(has_fs, next_chunk_no(last_valid_chunk))
        if last_valid_chunk < last_validated:
            primary.unfinalise(has_fs, env.chunk_info, last_valid_chunk)

    last_valid: tuple[ChunkNo, Tip | Origin] = (FIRST_CHUNK_NO, ORIGIN)
    chunk = FIRST_CHUNK_NO
    prev_hash: ChainHash = GENESIS_HASH
    while True:
        should_be_finalised = (
            ShouldBeFinalised.SHOULD_NOT_BE_FINALISED
            if chunk == last_chunk
            else ShouldBeFinalised.SHOULD_BE_FINALISED
        )
        try:
            valid_blk = validate_chunk(env, should_be_finalised, chunk, prev_hash, last_chunk)
        except _TruncateFromHere:
            cleanup(last_valid, chunk)
            return last_valid
        if valid_blk is not None:
            last_valid = (chunk, valid_blk)
            prev_hash = BlockHash(valid_blk.hash)
        # continueOrStop (Validation.hs:239-248).
        if chunk < last_chunk:
            tracer(ValidatedChunk(chunk, last_chunk))
            chunk = next_chunk_no(chunk)
            continue
        # Cleanup is only needed when the final chunk was empty, yet valid.
        cleanup(last_valid, chunk)
        return last_valid


def validate_most_recent_chunk[H, Blk](
    env: ValidateEnv[H, Blk], last_chunk: ChunkNo
) -> tuple[ChunkNo, Tip | Origin]:
    """Validate ``last_chunk``; if it has no valid block, the chunk before it,
    and so on, never checking a chunk against the one before it. Remove every
    chunk after the first one found with a valid block, which is left
    unfinalised (the most recent chunk). With none, remove everything.

    Haskell: ``validateMostRecentChunk`` (Validation.hs:271-306).
    """
    tracer = _chunk_tracer(env)
    chunk = last_chunk
    while True:
        try:
            valid_blk = validate_chunk(
                env, ShouldBeFinalised.SHOULD_NOT_BE_FINALISED, chunk, None, last_chunk
            )
        except _TruncateFromHere:
            valid_blk = None
        if valid_blk is not None:
            remove_files_starting_from(env.has_fs, next_chunk_no(chunk))
            result: tuple[ChunkNo, Tip | Origin] = (chunk, valid_blk)
            break
        prev = prev_chunk_no(chunk)
        if prev is None:
            remove_files_starting_from(env.has_fs, FIRST_CHUNK_NO)
            result = (FIRST_CHUNK_NO, ORIGIN)
            break
        chunk = prev
    tracer(ValidatedChunk(last_chunk, last_chunk))
    return result


# ---------------------------------------------------------------------------
# One chunk (Validation.hs:318-553)
# ---------------------------------------------------------------------------


def validate_chunk[H, Blk](
    env: ValidateEnv[H, Blk],
    should_be_finalised: ShouldBeFinalised,
    chunk: ChunkNo,
    prev_hash: ChainHash | None,
    validate_to: ChunkNo,
) -> Tip | None:
    """Validate ``chunk`` and repair it in place; return the tip of its last
    valid block, or ``None`` if it has none.

    1. A missing chunk file stops validation here (everything from this
       chunk on is removed by the caller).
    2. The secondary index's entries give the expected CRCs; a missing or
       unreadable secondary index gives none.
    3. The chunk file is parsed (:func:`~.parser.parse_chunk_file`).
    4. If ``prev_hash`` is given (``None``: unknown) and the first block's
       previous hash differs, the chunk does not fit: stop as in 1, before
       anything is written.
    5. A parse error truncates the chunk file to the end of the last valid
       block.
    6. If the secondary index is missing or its entries differ from the
       parsed blocks', it is rewritten from them.
    7. The primary index is rebuilt from the entries
       (:func:`reconstruct_primary_index`, finalised or not as
       ``should_be_finalised`` says) and rewritten unless the file holds
       exactly that index.

    ``validate_to`` is the most recent chunk on disk, for the trace events.

    Haskell: ``validateChunk`` (Validation.hs:351-553), with ``fixupEBB``
    (Validation.hs:547-553) and ``summaryToTipInfo`` (Validation.hs:494-501).
    """
    has_fs = env.has_fs
    tracer = _chunk_tracer(env)
    chunk_file = fs_path_chunk_file(chunk)
    primary_index_file = fs_path_primary_index_file(chunk)
    secondary_index_file = fs_path_secondary_index_file(chunk)

    tracer(StartedValidatingChunk(chunk, validate_to))
    if not has_fs.does_file_exist(chunk_file):
        tracer(MissingChunkFile(chunk))
        raise _TruncateFromHere

    # The entries of the secondary index, if it exists and parses. The first
    # entry is read as an EBB and fixed up below; block sizes are not needed
    # (hence the dummy chunk file size).
    secondary_index_file_exists = has_fs.does_file_exist(secondary_index_file)
    entries_from_secondary_index: list[Entry]
    if secondary_index_file_exists:
        try:
            entries_from_file = secondary.read_all_entries(
                has_fs, 0, chunk, lambda _e: False, _MAX_WORD64, True
            )
        except InvalidFileError:
            tracer(InvalidSecondaryIndex(chunk))
            entries_from_secondary_index = []
        else:
            entries_from_secondary_index = _fixup_ebb(
                chunk, [e.without_block_size for e in entries_from_file]
            )
    else:
        tracer(MissingSecondaryIndex(chunk))
        entries_from_secondary_index = []

    # Parse the chunk file; matching CRCs spare the integrity check.
    expected_checksums = [e.checksum for e in entries_from_secondary_index]
    entries_with_prev_hashes, mb_err = parse_chunk_file(
        env.codec_config, has_fs, env.check_integrity, chunk_file, expected_checksums
    )

    # Does the first block fit onto the last block of the previous chunk?
    if entries_with_prev_hashes and prev_hash is not None:
        actual_prev_hash = entries_with_prev_hashes[0][1]
        if prev_hash != actual_prev_hash:
            env.trace(ChunkFileDoesntFit(prev_hash, actual_prev_hash))
            raise _TruncateFromHere

    # Truncate the chunk file after its last valid block; the chunks after it
    # are dealt with by the caller.
    if mb_err is not None:
        parse_err, end_of_last_valid_block = mb_err
        tracer(InvalidChunkFile(chunk, parse_err))
        with with_file(has_fs, chunk_file, AppendMode(AllowExisting.ALLOW_EXISTING)) as e_hnd:
            has_fs.h_truncate(e_hnd, end_of_last_valid_block)

    summary = [s for s, _ in entries_with_prev_hashes]
    entries = [s.entry for s in summary]
    if entries_from_secondary_index != entries or not secondary_index_file_exists:
        tracer(RewriteSecondaryIndex(chunk))
        secondary.write_all_entries(has_fs, chunk, entries)

    primary_index = reconstruct_primary_index(
        env.chunk_info, should_be_finalised, chunk, [e.block_or_ebb for e in entries]
    )
    if has_fs.does_file_exist(primary_index_file):
        try:
            primary_index_from_file = primary.load(has_fs, chunk)
        except InvalidFileError:
            tracer(InvalidPrimaryIndex(chunk))
            primary_index_file_matches = False
        else:
            primary_index_file_matches = primary_index_from_file == primary_index
    else:
        tracer(MissingPrimaryIndex(chunk))
        primary_index_file_matches = False
    if not primary_index_file_matches:
        tracer(RewritePrimaryIndex(chunk))
        primary.write(has_fs, chunk, primary_index)

    return _summary_to_tip(summary[-1]) if summary else None


def _summary_to_tip(summary: BlockSummary) -> Tip:
    """Haskell: ``summaryToTipInfo`` (Validation.hs:494-501)."""
    return Tip(
        slot_no=summary.slot_no,
        is_ebb=is_block_or_ebb(summary.entry.block_or_ebb),
        block_no=summary.block_no,
        hash=summary.entry.header_hash,
    )


def _fixup_ebb(chunk: ChunkNo, entries: list[Entry]) -> list[Entry]:
    """The first entry was read as an EBB of the epoch in its last field. It
    is one only if that epoch is this chunk (for EBBs, epoch and chunk
    numbers line up); otherwise the number is a slot.

    A wrong guess (only possible in chunk 0, whose first slot is 0) costs at
    most a needless rewrite of the secondary index: only the CRCs are taken
    from it.

    Haskell: ``fixupEBB`` (Validation.hs:510-553).
    """
    if entries:
        first = entries[0]
        if (
            isinstance(first.block_or_ebb, EBB)
            and unsafe_epoch_no_to_chunk_no(first.block_or_ebb.epoch) != chunk
        ):
            fixed = Entry(
                block_offset=first.block_offset,
                header_offset=first.header_offset,
                header_size=first.header_size,
                checksum=first.checksum,
                header_hash=first.header_hash,
                block_or_ebb=Block(unsafe_epoch_no_to_chunk_no(first.block_or_ebb.epoch)),
            )
            return [fixed, *entries[1:]]
    return entries


def reconstruct_primary_index(
    chunk_info: ChunkInfo,
    should_be_finalised: ShouldBeFinalised,
    chunk: ChunkNo,
    block_or_ebbs: Sequence[BlockOrEBB],
) -> primary.PrimaryIndex:
    """The primary index of a chunk holding these blocks, in order: offset 0,
    then for each block the offsets of the empty slots before it and the end
    of its secondary entry; padded to the end of the chunk if it should be
    finalised.

    Raises ``RuntimeError`` (Haskell's ``error``) if the blocks' relative
    slots do not increase or there are more blocks than slots; the chunk
    file's own blocks never do that.

    Haskell: ``reconstructPrimaryIndex`` (Validation.hs:555-609). As there,
    only the relative slot of each block is used, not its chunk.
    """
    offsets = [0]
    expected: NextRelativeSlot = first_block_or_ebb(chunk_info, chunk)
    last_secondary_offset = 0
    for block_or_ebb in block_or_ebbs:
        rel_slot = chunk_slot_for_block_or_ebb(chunk_info, block_or_ebb).chunk_relative
        if isinstance(expected, NoMoreRelativeSlots):
            # Assumption: when we validate the chunk file, we check its size.
            raise RuntimeError("reconstructPrimaryIndex: too many entries")
        if compare_relative_slot(rel_slot, expected) < 0:
            raise RuntimeError("blocks have non-increasing slot numbers")
        offsets.extend(primary.backfill(rel_slot, expected, last_secondary_offset))
        last_secondary_offset += ENTRY_SIZE
        offsets.append(last_secondary_offset)
        expected = next_relative_slot(rel_slot)
    if should_be_finalised is ShouldBeFinalised.SHOULD_BE_FINALISED:
        offsets.extend(primary.backfill_chunk(chunk_info, chunk, expected, last_secondary_offset))
    index = primary.mk(chunk, offsets)
    if index is None:
        raise RuntimeError("blocks have non-increasing slot numbers")
    return index


# ---------------------------------------------------------------------------
# Migration (Validation.hs:611-676)
# ---------------------------------------------------------------------------


def migrate[H, Blk](env: ValidateEnv[H, Blk]) -> None:
    """Rename old ``NNNNN.epoch`` files to ``NNNNN.chunk``, the only migration
    there is (the contents are the same).

    Haskell: ``migrate`` (Validation.hs:654-676).
    """
    has_fs = env.has_fs
    epoch_files = []
    for name in sorted(has_fs.list_directory(mk_fs_path([]))):
        parsed = parse_db_file(name)
        if parsed is not None and parsed[0] == "epoch":
            epoch_files.append((mk_fs_path([name]), parsed[1]))
    if epoch_files:
        env.trace(Migrating(".epoch files to .chunk files"))
        for epoch_file, chunk in epoch_files:
            has_fs.rename_file(epoch_file, fs_path_chunk_file(chunk))
