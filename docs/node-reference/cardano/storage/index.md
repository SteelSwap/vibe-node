# Storage

Chain storage — the ChainDB architecture with VolatileDB, ImmutableDB, and LedgerDB.

## Architecture

```
ChainDB
├── VolatileDB     — recent blocks (last k) in Haskell-format blocks-N.dat files,
│                    only the index in RAM (volatile_db package)
├── ImmutableDB    — finalized blocks in Haskell-format NNNNN.chunk/.primary/.secondary
│                    files, opened in place (immutable_db package, since M7.2.7)
├── LedgerDB       — ledger states of the last k blocks (V2: LedgerSeq of
│                    state + table handle), periodic snapshots
├── Chain Fragment — last k blocks of the selected chain (in-memory)
└── Followers      — per-client chain-sync state machines
```

## Contracts

The M7 storage contracts: the Haskell records as typed Python protocols. Implementations land behind them; see [Storage](../../../development/subsystems/storage.md#module-decomposition).

### ImmutableDB contract

::: vibe.cardano.storage.immutable_db.api
    options:
      show_source: false
      members_order: source

### VolatileDB contract

::: vibe.cardano.storage.volatile_db.api
    options:
      show_source: false
      members_order: source

### File-system contract

::: vibe.cardano.storage.fs.api
    options:
      show_source: false
      members_order: source

## ImmutableDB format and chunk geometry

The `immutable_db` package keeps Haskell's on-disk format byte for byte (technology decision
A6), so a Mithril-restored `db/immutable/` opens in place and either node can read what the
other wrote. Since the cutover module M7.2.7 the node runs it (the legacy
`vibe.cardano.storage.immutable` store is deleted); see [In-place open](#in-place-open-m727).
The codecs live in `vibe.cardano.storage.immutable_db`, one module per Haskell module of
`Ouroboros.Consensus.Storage.ImmutableDB` (ouroboros-consensus 5.5.0.0):

| Module | Haskell | What it does |
|---|---|---|
| `chunks` | `Chunks.Internal`, `Chunks.Layout` | Slot ↔ (chunk, relative slot), EBB slots, Cardano chunk size |
| `primary` | `Impl.Index.Primary` | `.primary` codec and queries (`filledSlots`, `nextFilledSlot`, `truncateToSlot`, `unfinalise`, `backfill`, ...) |
| `secondary` | `Impl.Index.Secondary` | `.secondary` entry codec, `readEntries`, `readAllEntries`, `appendEntry`, `truncateToEntry` |
| `index` | `Impl.Index` | The `Index` record, `fileBackedIndex` and `cachedIndex` |
| `cache` | `Impl.Index.Cache` | The index cache: current chunk in memory, past chunks `mmap`ped in an LRU with expiry |
| `types`, `util` | `Impl.Types`, `Impl.Util` | `BlockOrEBB`, `ValidationPolicy`, `ChunkFileError`, the DB, validation and cache trace events; file names `NNNNN.chunk/.primary/.secondary` |
| `state` | `Impl.State` | `OpenState`, the DB environment, `modifyOpenState`/`withOpenState` |
| `parser` | `Impl.Parser` | `parseChunkFile`: the blocks of a chunk file, checked against their CRCs or integrity, as secondary entries |
| `validation` | `Impl.Validation` | `validateAndReopen`: validate the chunks on open, truncate at the first invalid block, rebuild index files |
| `impl` | `Impl`, `Impl.Iterator` | `openDB`, `appendBlock`, `getBlockComponent`, `stream` (`streamImpl` over the DB environment), `getBlockAtOrAfterPoint`, `getTip`, `closeDB` |
| `iterator` | `Impl.Iterator` | `streamImpl`, streaming one chunk at a time (below); `getSlotInfo` and `extractBlockComponent`, the one point lookup and block reader that `getBlockComponent` and the iterators share, decoding through the DB's codec |
| `stream` | `ImmutableDB.Stream` | `StreamAPI`, `streamAPI`, `streamAll`: the LedgerDB replay's view of the DB |
| `cardano_codec` | `Ouroboros.Consensus.Cardano.Node` | Temporary block adapter until the serialization module M7.1.7 lands (see below) |

Every file operation goes through the `HasFS` record. `vibe.cardano.storage.fs.io` is the real
file system (`System.FS.IO.ioHasFS`): raw file descriptors, no user-space buffering and no
`fsync`, as in Haskell. The read-only index functions also take any bytes-like buffer
(`*_in` variants), so index files can be read through `mmap` (decision A4).

### Chunk geometry

A Cardano node uses one chunk size for the whole chain: **10·k slots**, with one extra slot for
an epoch boundary block (EBB). The hard-fork combinator takes the chunk info of the first era,
Byron, whose epoch is `kEpochSlots k = 10·k`; Shelley fixes the same 10·k so a Shelley-only net
has the same layout. Preview (k = 432) has 4320-slot chunks; mainnet (k = 2160) has 21600-slot
chunks, one per Byron epoch.

Relative slot 0 of every chunk is reserved for an EBB. The regular block of slot `s` goes to
chunk `s div 10k`, relative slot `s mod 10k + 1`. An EBB of epoch `e` goes to relative slot 0
of chunk `e` and shares its slot with the chunk's first regular slot, which it precedes.

### Files of one chunk

```mermaid
flowchart LR
    subgraph P["NNNNN.primary"]
        direction TB
        PV["version byte = 1"]
        P0["offset[0] = 0"]
        P1["offset[1] (end of slot 0)"]
        PN["... offset[i+1] (end of slot i) ..."]
        PV --- P0 --- P1 --- PN
    end
    subgraph S["NNNNN.secondary (56 bytes per block)"]
        direction TB
        E0["entry 0: block_offset u64 · header_offset u16 · header_size u16 ·<br/>CRC-32 u32 · header_hash 32 B · slot or epoch u64"]
        E1["entry 1"]
        EN["..."]
        E0 --- E1 --- EN
    end
    subgraph C["NNNNN.chunk"]
        direction TB
        B0["block 0: [era tag, [header, body ...]]"]
        B1["block 1"]
        BN["..."]
        B0 --- B1 --- BN
    end
    PN -- "slot i filled iff offset[i] ≠ offset[i+1];<br/>offset[i] is its entry's position" --> E1
    E1 -- "block_offset; size = next entry's<br/>block_offset (or file size) − this one" --> B1
    E1 -. "header = block[header_offset : + header_size]<br/>hash = Blake2b-256(header)" .-> B1
```

* **Primary index**: a version byte (1), then one big-endian `Word32` per relative slot plus one.
  Slot `i` is filled when `offset[i] ≠ offset[i+1]`, and its secondary entry starts at
  `offset[i]`. A finished chunk is padded to the end ("finalised"), so a 10·k chunk always has
  10·k + 2 offsets (17 289 bytes on preview).
* **Secondary index**: one 56-byte big-endian entry per block, in slot order. Block sizes are
  not stored; they come from the next entry's offset, or the chunk file's size for the last one.
  The last field is the slot, or the epoch for an EBB (only a chunk's first entry can be one).
* **Chunk file**: the blocks' disk encodings, back to back: `[era tag, block]`. For every
  Shelley-based era the header starts at offset 3 (the 2-byte `[tag,` envelope plus the
  block's own list head) and the header hash is Blake2b-256 of that slice. Byron also slices
  from offset 3, but its hash covers `[tag, header]`, so the envelope is put back first.
* **CRC**: CRC-32 of the whole block (fs-api's `computeCRC`, the same function as Python's
  `zlib.crc32`).

### Appending and reading blocks

`ImmutableDBImpl.append_block` is Haskell's `appendBlockImpl`. The block must be newer than the
tip (`CompareTip`: by slot, an EBB before the regular block of its slot); otherwise it raises
`AppendBlockNotNewerThanTipError` and the DB stays open. If the block's chunk is past the open
one, `start_new_chunk` finalises the open chunk (pads its primary index to the end), closes its
handles and creates the next chunk's three files, once per chunk crossed. Then the block's
bytes go to the chunk file (with their CRC-32), a 56-byte entry to the secondary index, and to
the primary index the offsets of the slots it skipped (`backfill`) plus its own. The write
handles stay open in the state between appends; nothing is re-read.

```mermaid
sequenceDiagram
    participant C as caller
    participant DB as ImmutableDBImpl
    participant I as cache (CacheEnv)
    participant F as files
    C->>DB: append_block(blk)
    DB->>DB: CompareTip(blk) > tip? else AppendBlockNotNewerThanTipError
    loop each chunk crossed
        DB->>I: append_offsets(backfill to end of chunk)
        DB->>F: close handles, create next NNNNN.chunk/.primary/.secondary
        DB->>I: open_primary_index: previous chunk becomes a past chunk
    end
    DB->>F: block bytes (CRC-32)
    DB->>I: append_entry (56 bytes) and append_offsets (backfill + own)
    DB->>DB: put state: offsets and tip moved
```

`get_block_component(component, point)` finds a block by **point** (slot and hash) only, as
Haskell does: the primary index says whether the slot holds an EBB, a regular block or both, the
secondary entries give the hashes, and the result is the block or a `MissingBlock`
(`EmptySlot`, `WrongHash`, `NewerThanTip`). There is no hash index. Components can be
combined (`tuple_component`, Haskell's applicative `BlockComponent`); reading the whole block
checks its CRC, and `GET_VERIFIED_BLOCK` also checks its integrity.
`get_block_at_or_after_point` walks forward slot by slot from a point to the first block.
The lookup and the component read are `iterator.get_slot_info` and
`iterator.extract_block_component`, the same functions the iterators use, as in Haskell where
both live in `Impl.Iterator`.

Concurrency follows Haskell's `StrictSVar`: appends hold the DB lock; readers do not wait for
it and read the last state put. An append closes the DB on any exception except an
`ApiMisuse` error (`modifyOpenState`). A read closes it only on an `UnexpectedFailure` (a
checksum mismatch, a parse error, a file-system error, a corrupt block); other errors leave
it open (`withOpenState`).

### The index cache and its memory bound

Every index read and write goes through the cache (`cachedIndex`, `Impl.Index.Cache`). The
**current** chunk's offsets and entries are kept in memory and grow with each append. **Past**
chunks live in an LRU keyed by last use, as Haskell's `IntPSQ`: a miss loads the chunk outside
the lock, adds it, and evicts the least recently used one when there are too many; moving to a
new chunk makes the previous one the most recently used past chunk (peers in sync still read
it). `expire_unused_chunks` is the background loop the caller runs in a thread; every
`expire_unused_after` seconds it drops the past chunks not used for that long. `close` stops it
and `restart` reloads the current chunk.

Haskell decodes each past chunk's indices onto the heap and caches 250 of them (about 250 MB).
Here a past chunk's `.primary` and `.secondary` files are `mmap`ped read-only instead
(technology decision A4): a cached chunk costs a few hundred bytes of heap plus whichever index
pages the OS keeps, and a miss costs two `open`/`mmap` calls, not a parse. The default cache is
therefore small, **16 past chunks** with Haskell's 5-minute expiry: at most 16 chunks' index
files are mapped (about 2.3 MB on Shelley-era mainnet, at most about 21 MB for full Byron
chunks). The mapping holds no file descriptor (`trackfd=False`). The deviation is recorded in
the [storage gap analysis](../../../specs/gaps/storage.md).

A mapped page read past the end of a truncated file kills the process with `SIGBUS`, and
readers never take the DB lock, so `close` does more than Haskell's: it waits for the misses
still loading outside the cache lock (they drop their mappings instead of caching them), and
until `restart` a miss reads the index files into bytes and caches nothing. Once `close`
returns, no index file is mapped, so validation and `deleteAfter` can truncate safely.

### Opening and validation

`open_db(args)` is Haskell's `openDB`: it creates the directory if needed, validates the files
as `args.validation_policy` says (`validateAndReopen`), opens the cached index and the write
handles on the tip's chunk, and starts the cache's expiry loop with `args.spawn` (a daemon
thread by default; `None` leaves the loop to the caller). The node opens it with
`VALIDATE_MOST_RECENT_CHUNK`, and with `VALIDATE_ALL_CHUNKS` after an unclean shutdown
(`ChainDbArgs.ensure_validate_all`, Haskell's `maybeValidateAll` in
`Ouroboros/Consensus/Node.hs:516-522`). Validation repairs the
directory in place, exactly as Haskell does, so that what is on disk after a crash at any
point of an append is the same for both nodes.

```mermaid
flowchart TD
    O["open_db"] --> M["migrate: rename NNNNN.epoch to NNNNN.chunk"]
    M --> L{"any .chunk file?"}
    L -- no --> E["remove left-over index files;<br/>tip = Origin, create empty chunk 0"]
    L -- yes --> P{"validation policy"}
    P -- VALIDATE_ALL_CHUNKS --> A["validate chunks 0, 1, 2, ... in order;<br/>stop at a missing chunk, a truncated chunk<br/>or one whose first block doesn't follow"]
    A --> AC["remove every later chunk;<br/>unfinalise the last valid chunk's primary"]
    P -- VALIDATE_MOST_RECENT_CHUNK --> R["validate the last chunk on disk;<br/>if it has no valid block, the one before, ..."]
    R --> RC["remove the chunks after it"]
    AC --> V["tip = last valid block;<br/>open the cache and the tip chunk's handles"]
    RC --> V
```

`validate_chunk` is Haskell's `validateChunk`. It reads the secondary index (if it is there and
parses) for the CRC of each block, then `parse_chunk_file` (`parseChunkFile`) reads the blocks
one by one: a block whose CRC matches its entry is valid; without a matching entry the
injected `check_integrity` decides. The first block that does not decode, fails its check or
does not point back to the block before it (`ChunkErrRead`, `ChunkErrCorrupt`,
`ChunkErrHashMismatch`) ends the chunk: the `.chunk` file is truncated there. The secondary
index is rewritten from the valid blocks if it differs, and the primary index is rebuilt from
their slots (`reconstructPrimaryIndex`): finalised for a full chunk, not finalised for the most
recent one. So the last chunk's `.primary` loses its padding on every open, as in Haskell;
the next append or `start_new_chunk` pads it again.

The integrity check is the ledger's (`verifyBlockIntegrity`: body hash, KES signature, M7.3.8c).
The node passes it since M7.2.7b (`volatile_db.cardano_codec.cardano_check_integrity`, the
`nodeCheckIntegrity` both stores get): blocks written with their secondary entry pass on their
CRC without calling it; a block whose entry is missing or wrong (a crash between the chunk
write and the index writes) is kept when it verifies and ends the chunk when it does not, as in
Haskell. A Byron block or EBB gets Byron's check (`verifyBlockIntegrity . getByronBlockConfig`,
M7.3.8d; an EBB always passes) with the Byron genesis's `ByronBlockConfig`. The library default, `integrity_unavailable`, rejects every block; only library
tests use it (Haskell has no default, `immCheckIntegrity = noDefault`).

The chunk file is read through `mmap` on the real file system and the mapping is closed
before the file is truncated. Each block is framed by its CBOR item (`disk_block_size`), then
decoded; a block that is cut short or ill-formed is a read error at its first byte, which is
where Haskell's incremental decoder reports it, so the truncation offsets are Haskell's.

Every step emits Haskell's trace events (`StartedValidatingChunk`, `InvalidChunkFile`,
`MissingPrimaryIndex`, `RewriteSecondaryIndex`, `ChunkFileDoesntFit`,
`ValidatedLastLocation`, `DBClosed`, ...) to `args.tracer`, and the cache's events wrapped in
`WithCacheEvent`.

### Block decoding until M7.1.7

The ImmutableDB is generic over its block codec (`ImmutableDbCodec`, Haskell's
`ImmutableDbSerialiseConstraints`). The Cardano codec belongs to the serialization module
M7.1.7; until it lands, `cardano_codec` wraps `vibe.cardano.storage.cardano_disk`, a temporary
adapter shared with the VolatileDB. It reads the disk encoding `[tag, era_block]` with the
token-level CBOR reader, keeps the block bytes as they are, and finds the header's extent and
its block number, slot and previous hash. It handles every well-formed Shelley-based block;
behind a Byron tag, a list of other than 3 items fails to decode as the Byron decoder does,
and a 3-item list raises `ByronBlockNotSupported` (a `NotImplementedError`), also when validation meets one,
unless a Byron epoch size is known: then the block is decoded in full by Byron's decoders
(M7.2.13a), with Haskell's header offset 3, the header's annotation, its wrapped hash, the chain
difficulty as block number and `headerIsEBB`. The epoch size is the codec config
(`CardanoImmutableCodec(byron_epoch_slots)`, Haskell's `immCodecConfig`) or, by default, the one
`run_node` registers at boot from the Byron genesis (`register_byron_codec_config`, M7.2.13b), so
the node validates Byron chunks as Haskell does: on corrupted preprod chunks it truncates and
rewrites exactly where `db-analyser --db-validation validate-all-blocks` 11.2.4 does
(`tests/storage/immutable_db/test_byron_chunks.py`). For a Shelley-based block the rest of the
header and the body are skipped as CBOR terms, not decoded, so a block the era decoder would
reject is not reported as a `ParseError` until M7.1.7 (see the gap analysis).

### How it is verified

The tests in `packages/vibe-cardano/tests/storage/immutable_db/` use chunk triples written by
Haskell (`tests/fixtures/haskell-db/preview/immutable`: preview Mithril snapshot chunks 0-1 and
preview chain chunks written by cardano-node 11.2.4): every primary and secondary file
re-encodes byte for byte, rebuilding the primary index by appending offsets reproduces it, every
one of the 892 blocks matches its CRC and header hash, and the header slices chain by slot and
prev-hash. Haskell's golden disk blocks (`golden/cardano/disk/Block_*`) confirm the header
offset for every era and Byron's hash envelope. Preview has no EBBs, so EBB geometry is
checked on generated data, together with the ported `Primary.hs` and `Chunks.hs` properties.

Appending is checked the same way. Every fixture block is decoded by the adapter (which finds
the header offset and size itself) and appended to an empty DB, or to a DB whose tip is the
block before chunk 30380; the `.chunk`, `.primary` and `.secondary` files that come out have the
same SHA-256 as Haskell's, with the backfilled empty slots and the chunk transitions. Point
lookups of all 892 blocks return Haskell's bytes, header, hash, slot and sizes, both from
Haskell's files and from ours, and the `MissingBlock` cases come back as results. Haskell's
state-machine test (`Test.Ouroboros.Storage.ImmutableDB.StateMachine` and its `Model`) is ported
as a Hypothesis state machine for appends (EBBs included), lookups, `getBlockAtOrAfterPoint`, the
tip, reopening with either validation policy, and Haskell's `Corruption` command (delete a
file, drop bytes from its end or flip a byte, then reopen with `VALIDATE_ALL_CHUNKS` and
check the tip against the model), on 5-slot chunks with a 2-chunk cache. The cache bound is measured: reading
one block from each of 1,000 chunks with the default cache leaves about 6 KB on the Python heap,
the same as reading 50, and 5,000 seeded random lookups mixing hot-chunk hits with evicting
misses leave about 9 KB, with at most 16 past chunks cached and no extra file descriptors. The `db-analyser --show-slot-block-no` comparison is ready
(`tests/storage/immutable_db/db_analyser.py`) and runs once its output is checked in.

Validation is checked on a crash-cut corpus built from the same Haskell-written chunks
(`tests/storage/immutable_db/validation_corpus.py`, `test_validation_corpus.py`): for every one
of the 892 blocks, the chunk file cut at the block's start, cut inside it, a changed byte in
its KES signature (a CRC mismatch), and the three crash points of its append (block written
but no index entries, secondary entry but no primary offset, half the block written); for
every chunk, each index file deleted, cut by one byte or one entry, or corrupted, and the
chunk file deleted; and stray later chunks (index files only, an empty chunk, a garbage
chunk). That is 10,731 broken copies, opened with both policies for run 00000-00001 and with
`VALIDATE_MOST_RECENT_CHUNK` for run 30380-30382 (whose chunk 0 is absent). Each copy must
give the tip and exactly the files Haskell's `validateAndReopen` gives (a model of it written
from `Validation.hs`), byte for byte; opening it again must change nothing; and appending the
lost blocks again must reproduce Haskell's original files byte for byte. Where Haskell would
call its integrity check, the cases run with an oracle check that accepts exactly the
fixture's blocks, and again with the fail-closed default. Opening run 00000-00001 (432 blocks) takes about
20 ms with `VALIDATE_ALL_CHUNKS` and 9 ms with `VALIDATE_MOST_RECENT_CHUNK`. A sample of the
same corpus (58 cases of run 00000-00001: every block family at the first, middle and last
block of each chunk, every index family, the stray chunks, the untouched run) runs through
db-analyser 11.2.4 under both policies (`test_db_analyser_repairs_as_we_do`, M7.2.2b); it needs
the oracle image and is skipped without it. For each case it compares two things. The first is
Haskell's open: db-analyser with no analysis flag runs `OnlyValidation`, which opens and repairs
the copy and prints its tip without reading a block (`Parsers.hs:180`, `Analysis.hs:121`,
`Run.hs:236-264`). The second is Haskell's stream: `--show-slot-block-no` streams every header
from genesis, and the test records the rows and the failure, if any. Our open must give the same
tip and files. Our stream must give the same rows and the same failure. Under
`VALIDATE_MOST_RECENT_CHUNK` both sides open a database whose chunk 0 is cut, emptied or lost
without touching chunk 0. The stream then fails there: an emptied chunk 0 fails on the first
header with `FsReachedEOF` from `hGetExactlyAt` (`Iterator.hs:698`), and a deleted chunk 0 or
index file fails with `FsResourceDoesNotExist`. All 116 case-policy pairs agree. Every case
runs and every mismatch is reported at the end. db-analyser's integrity check is `const True`,
not the node's (`Cardano/Tools/DBAnalyser/Run.hs:195-201`), so it keeps a block whose CRC does
not match; the test opens our copy with the same accept-all check. A row shows the header's own
hash (`headerHash hdr`, `Analysis.hs:326-329`), so a block with a changed byte in a chunk the open
did not read shows its changed hash on both sides.

The chunk assertions of `Chunks.Internal` (`assertSameChunk`, `assertWithinBounds`,
`assertChunkCanContainEBB`) follow Haskell's `asserts` cabal flag: off by default, as in
cardano-node release builds, and on in the tests, as in the ouroboros-consensus test builds.
With them off, an oversized `.primary` file in a chunk that validation skips gives the same
out-of-range relative slots Haskell gives, instead of an error.

### Streaming

`ImmutableDB.stream(component, start, end)` opens an iterator over a range of blocks:
`ImmutableDBImpl.stream` is `iterator.stream_impl` over the DB environment (Haskell's
`stream_ = streamImpl dbEnv`). Opening the stream and every `next()` run under the same
`with_open_state` as the other reads: they read the last state put without taking the DB lock,
raise `ClosedDBError` on a closed DB, and close the DB on an `UnexpectedFailure`. The API
helpers build on it: `stream_after_point` (exclusive start, to the current tip),
`stream_after_known_point` (raises `MissingBlockError` instead of returning the missing block),
`stream_all` (from genesis), `iterator_to_list` and `traverse_iterator`. `stream.StreamAPI` is the
narrow view the LedgerDB replays through after its snapshot.

The bounds are `StreamFromInclusive(RealPoint)`, `StreamFromExclusive(Point or ORIGIN)` and
`StreamToInclusive(RealPoint)`. Opening a stream checks, in Haskell's order:

1. `valid_bounds`: the start is not after the end by slot, and an exclusive start is not the end
   block itself (an EBB and the regular block after it share a slot, so equal slots are allowed);
   otherwise `InvalidIteratorRangeError` is raised.
2. The end bound, then the start bound, are looked up (`get_slot_info`): a slot after the tip is
   `NewerThanTip`; a slot with nothing in it is `EmptySlot`; a filled slot with other hashes is
   `WrongHash` (the EBB's hash first). A missing block is returned, not raised, and the DB stays
   open.
3. A start after the end in the DB (the regular block of a slot to the EBB of that slot, which
   only the hashes tell apart) also raises `InvalidIteratorRangeError`.

```mermaid
stateDiagram-v2
    [*] --> Open: stream() loads the start chunk's entries<br/>(from the start entry to the end hash)
    Open --> Open: next() reads entries[pos] with pread,<br/>pos + 1 within the chunk
    Open --> Open: chunk used up, end chunk not reached:<br/>close its handle, skip empty chunks,<br/>load the next chunk's entries
    Open --> Exhausted: chunk used up in the end chunk
    Open --> Exhausted: close()
    Exhausted --> Exhausted: next() = IteratorExhausted,<br/>has_next() = None
```

An iterator holds one open chunk file and the secondary entries of that chunk that are still to
be streamed, never more (`IteratorState`, Haskell's `itsChunkEntries`). Index-only components
(hash, slot, EBB flag, sizes) need no I/O; `GET_RAW_BLOCK` reads the block with one `pread` at its
offset and checks the entry's CRC-32 (`ChecksumMismatchError`), and `GET_RAW_HEADER` reads the
header slice (no CRC: it is only part of the block). The last block of the chunk being written
takes its size from the open state's chunk offset, not from the file, so an append racing with the
iterator cannot change it. Memory is one chunk's entries plus the block being read, however long
the stream.

The API is synchronous and thread-safe. The iterator state is an immutable record swapped as a
whole, so `has_next()` reads it without a lock, as Haskell reads its `TVar` in `STM`; `next()` and
`close()` take the iterator's lock, so concurrent `next()` calls hand out each block once. The
caller owns the iterator: `close()` (or leaving a `with` block) releases the chunk handle, and so
does exhaustion; an iterator dropped without being closed releases it when garbage-collected, as
Haskell's `ResourceRegistry` would. `next()` on a closed DB raises `ClosedDBError`; an
`UnexpectedFailure` while reading (a CRC mismatch, a decode error, bytes after the decoded item, or
a file system error wrapped as `FileSystemError`) closes the DB, as `withOpenState` does.

Decoding goes through the DB's codec, as `extractBlockComponent` decodes through its
`CodecConfig`: `GET_NESTED_CTXT` reads the codec's `reconstruct_prefix_len` leading bytes and
returns `reconstruct_nested_ctxt` of them and the block size, `GET_BLOCK` is `decode_disk` of the
block and `GET_HEADER` is `decode_disk_dep` of the header slice under that context. With the
Cardano codec (the `cardano_codec` adapter until M7.1.7, above) these are `CardanoNestedCtxt`,
`CardanoDiskBlock` and `CardanoDiskHeader`. A decode failure is `ParseError`, bytes after the
decoded item `TrailingDataError`.

**How streaming is verified.** Every stream test streams a real `ImmutableDBImpl`. Until
`open_db` (M7.2.2) lands, the tests open a copy of the Haskell-written fixture chunks in place
the way validation of an intact DB leaves it (at the tip's chunk with `AllowExisting`, the tip
read from the last secondary entry). Over those chunks (432 Alonzo blocks in chunks 0-1 from
genesis, 460 Conway blocks in chunks 30380-30382), every streamed block is the exact chunk-file
slice its secondary entry points at, with that entry's hash and slot, and its decoded header's
raw bytes, Blake2b-256, block number and slot agree, block numbers rising by one. Bounds across
chunk boundaries, every missing-block case, invalid ranges, `has_next`, closing, a corrupted
block's CRC failure, a malformed header, trailing header bytes, a truncated chunk file and
concurrent `next()` calls are checked on the same files. Streaming from genesis, a truncated
current chunk, and bytes past the current chunk's offset (an append in flight, which must not be
streamed: the last block of the current chunk is sized by the state's `currentChunkOffset`, not
the file size) are also checked over the uncached file-backed index, whose
`read_all_entries` uses the chunk file size it is passed. A port of the
`Stream`, `StreamAll`, `IteratorNext`, `IteratorHasNext` and `IteratorClose` commands of
`Test.Ouroboros.Storage.ImmutableDB.StateMachine` runs against a port of its model on generated
chains of the ported `TestBlock` on a real DB (EBB and regular block in one slot, empty slots,
empty chunks), with `AppendBlock` commands mixed in as `generateCmd` mixes them, so iterators stay
open while blocks are appended to their chunk and new chunks are started; it reads every block
component and checks that every open iterator holds exactly one file handle. `tracemalloc` shows the peak while streaming 60 chunks (14.5 MB) stays
below one chunk file (49 KB against 242 KB), and so it does on the fixtures (178 KB against
219 KB for chunks 0-1, whose 216 small blocks a chunk make the decoded index entries the largest
part; 135 KB against 647 KB for chunks 30380-30382). The index cache's copy of the current
chunk's offsets, built once by the first lookup in that chunk, belongs to the open DB and is
built before measuring. An iterator that read whole chunk files would fail these bounds. The row-for-row comparison with
`db-analyser --show-slot-block-no` (cardano-node 11.2.4) is a helper
(`tests/storage/immutable_db/db_analyser.py`) with a test that stays skipped, and fails under
`--require-oracles`, until a trace recorded by the oracle image is supplied.

### Module reference

::: vibe.cardano.storage.immutable_db.chunks
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.primary
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.secondary
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.index
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.cache
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.types
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.util
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.state
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.parser
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.validation
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.impl
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.iterator
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.stream
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.cardano_codec
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.cardano_disk
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.fs.io
    options:
      show_source: false
      members_order: source

## VolatileDB format, garbage collection and memory

The `volatile_db` package keeps Haskell's on-disk format byte for byte and keeps no block bytes
in RAM (technology decision A5). It is the VolatileDB the node runs; see
[ChainDB over the VolatileDB](#chaindb-over-the-volatiledb) for how the ChainDB uses it. One
module per Haskell module of
`Ouroboros.Consensus.Storage.VolatileDB` (ouroboros-consensus 5.5.0.0):

| Module | Haskell | What it does |
|---|---|---|
| `api` | `API` | The record, `BlockInfo` (7 fields), errors, `withDB`, `getIsMember`, `getPredecessor`, `getKnownBlockComponent` |
| `impl` | `Impl` | `VolatileDbArgs`/`defaultArgs` (1000 blocks per file, `NoValidation`), `openDB`, `putBlock`, `getBlockComponent`, `garbageCollect`, the getters |
| `parser` | `Impl.Parser`, `Util.CBOR.withStreamIncrementalOffsets` | `parseBlockFile`: decode block after block, stop at the first failure |
| `state` | `Impl.State` | `OpenState`, the read-append-write lock, close-on-error, `mkOpenState` (rebuild and truncate on open) |
| `file_info`, `index` | `Impl.FileInfo`, `Impl.Index` | Per-file highest slot and hashes; `canGC`, `isFull` |
| `types`, `util` | `Impl.Types`, `Impl.Util` | `BlockValidationPolicy`, `ParseError`, `TraceEvent`, `InternalBlockInfo`; `blocks-N.dat` names |
| `cardano_codec` | `Cardano.Node` (`SerialiseHFC`) | Temporary adapter over the existing CBOR reader until M7.1.7 |

### Files

A VolatileDB directory holds `blocks-0.dat`, `blocks-1.dat`, ... Each file is the plain
concatenation of up to 1000 blocks in their disk encoding (`[era tag, era block]`), in the order
they were put: no header, no index, no checksum. File numbers order numerically and say nothing
about the blocks inside; other names are ignored (and traced as `InvalidFileNames`).

```mermaid
flowchart LR
    subgraph RAM["RAM: the index only"]
        REV["rev_map<br/>hash → file, offset, size,<br/>BlockInfo, nested ctxt"]
        SUCC["succ_map<br/>prev hash → successor hashes"]
        FI["current_map<br/>file id → max slot, hashes"]
    end
    subgraph DISK["volatile/"]
        F0["blocks-0.dat"]
        F1["blocks-1.dat"]
        F2["blocks-2.dat<br/>(current file)"]
    end
    PUT["put_block"] -- "one write, then index" --> F2
    PUT --> REV
    READ["get_block_component"] -- "lookup" --> REV
    READ -- "read at offset" --> F1
    GC["garbage_collect(slot)"] -- "delete whole files<br/>max slot < slot" --> F0
```

* **`put_block`** appends the block's bytes to the current file with one unbuffered write and
  returns after it: no write buffer, no writer thread, no `fsync` (Haskell's `hPutAll` does not
  sync either). Then it records the block in the index. A block whose hash is already stored is
  not written again (`BlockAlreadyHere`). After the 1000th block of a file the next file is
  created at once, empty.
* **`get_block_component`** looks the hash up in the index and reads the bytes it needs (the
  block, or only the header) from the file at the stored offset.
* **`garbage_collect(slot)`** deletes every file whose highest slot is **less than** `slot`
  (never equal: an EBB shares its successor's slot), except the current file, then drops those
  blocks from the index and recomputes `get_max_slot_no` from the files left.
* **`open_db`** parses every file in file-id order. A block that does not decode (a torn last
  block after a crash, trailing garbage), that fails the integrity check under `ValidateAll`, or
  that repeats a hash already seen truncates its file at that block (`Truncate`). It then appends
  to the highest file if that is not full, otherwise to a new file after it.

No operation modifies a file in place. There is no `fsync`, as in Haskell, so a power loss loses
at most the blocks the operating system had not yet flushed; the next open truncates any partial
or garbage tail (a torn block, zero bytes) at the end of the last good block.

Readers run alongside the appender; garbage collection and closing take the lock exclusively, so
a file is never deleted under a reader. The getters (`get_block_info`, `filter_by_predecessor`,
`get_max_slot_no`) wait while a collection runs and see the index before or after it, never part
of it, as Haskell's `RAWLock.read` retries while a writer holds the lock. An exception while appending or collecting, and a
corrupt block found by a read, close the DB; later calls raise `ClosedDBError` with that
exception as the cause, and a reopen rebuilds the index from the files.

### Memory

Per stored block the index holds an `InternalBlockInfo` (file, offset, size), the seven-field
`BlockInfo`, the hash, the predecessor, the nested context and its entries in the per-file hash
set and the successor sets: about 870 bytes of Python heap. With 10,000 stored blocks of about
4.9 KB (48.6 MB on disk) the heap holds about 8.7 MB, after the puts and after a reopen, and the
peak while parsing stays within the same bound (`test_memory.py`). Mainnet's VolatileDB holds a
few thousand blocks, so a few MB.

### How it is verified

The tests in `packages/vibe-cardano/tests/storage/volatile_db/` use a `blocks-6.dat` written by
a cardano-node 11.2.4 preview relay (`tests/fixtures/haskell-db/preview/volatile`, 774 Conway
blocks with forks):

* opening it indexes every block with the hash, slot, block number, previous hash, header
  offset and size, block offset and size of an independent decode (a separate CBOR scanner and
  `cbor2`), truncates nothing and leaves the file unchanged;
* putting the same blocks, in file order, into an empty DB writes a `blocks-0.dat` identical to
  the fixture (SHA-256), and with 1, 100, 387 or 774 blocks per file the same bytes split at
  every file boundary;
* a crash-cut corpus over the fixture (every block boundary, 1 byte into, halfway through and
  1 byte short of every block, an undecodable byte at every block, a Byron era tag on a Conway
  block, a flipped signature byte under both policies, duplicates within and across files,
  trailing garbage) truncates exactly where Haskell's parser rules put the cut;
* garbage collection over the fixture split 100 blocks per file removes exactly the files whose
  highest slot is below the GC slot, never the current one, for every boundary slot.

The byte-identical re-put checks framing, file numbering and splitting; it cannot catch an
encoder bug, because the adapter writes back the bytes it read (see the adapter entry in the
[storage gaps](../../../specs/gaps/storage.md)).

Three checks against cardano-node 11.2.4 are written as tests over the oracle image; they need a
Linux host and have not run yet:

* the node opens a `volatile/` that vibe-node wrote, next to an empty `immutable/`, and
  truncates nothing (this checks that the node parses and keeps the file, not that it selects
  the blocks);
* next to the `immutable/` and `ledger/` of the preview database the fixture came from, named by
  `VIBE_VOLDB_ORACLE_PREVIEW_DB`, `cardano-cli query tip` reports the highest of our blocks
  (that copy has not been made yet);
* the corruption differential: both nodes open the same damaged files and leave the same bytes.

::: vibe.cardano.storage.volatile_db.impl
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.volatile_db.state
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.volatile_db.parser
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.volatile_db.types
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.volatile_db.file_info
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.volatile_db.index
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.volatile_db.util
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.volatile_db.cardano_codec
    options:
      show_source: false
      members_order: source

## ChainDB/LedgerDB API

The contracts copied from the Haskell records (`Ouroboros.Consensus.Storage.ChainDB.API`
and `Ouroboros.Consensus.Storage.LedgerDB.API`, ouroboros-consensus 5.5.0.0). Other
systems code against these; the implementations land in M7 rework modules 6.2–6.9.
`ChainDiff` (`Ouroboros.Consensus.Fragment.Diff`) and the ChainDB `Paths` below are
implemented (module 6.2); ChainSel (6.6) uses them and the cutover (6.9) puts them on the
running node's path.
See [ChainDB and LedgerDB](../../../development/subsystems/chaindb-ledgerdb.md) for the
Haskell-to-Python mapping.

### ChainDB API

::: vibe.cardano.storage.chain_db.api
    options:
      show_source: false
      members_order: source

### Follower

::: vibe.cardano.storage.chain_db.follower
    options:
      show_source: false
      members_order: source

### Follower implementation

The port of `Ouroboros.Consensus.Storage.ChainDB.Impl.Follower` (m7.6.5b). A follower
starts at genesis, streams from the ImmutableDB while its point is older than `cdbChain`,
moves to the in-memory fragment at the ImmutableDB tip, and after a fork switch rolls back
to the intersection if its point was on the orphaned suffix.

```mermaid
stateDiagram-v2
    [*] --> FollowerInit: new_follower
    FollowerInit --> FollowerInImmutableDB: instruction (RollBack genesis)
    FollowerInit --> FollowerInMem: forward to a point in cdbChain
    FollowerInit --> FollowerInImmutableDB: forward to a point in the ImmutableDB
    FollowerInImmutableDB --> FollowerInImmutableDB: AddBlock from the iterator / new iterator if the DB grew / forward to a point in the ImmutableDB
    FollowerInImmutableDB --> FollowerInMem: iterator ends at the ImmutableDB tip (FollowerSwitchToMem)
    FollowerInImmutableDB --> FollowerInMem: forward to a point in cdbChain
    FollowerInImmutableDB --> FollowerInit: forward to genesis outside cdbChain
    FollowerInMem --> FollowerInImmutableDB: point left cdbChain (FollowerNoLongerInMem)
    FollowerInMem --> FollowerInImmutableDB: forward to a point in the ImmutableDB
    FollowerInMem --> FollowerInMem: AddBlock / RollBack / forward / switch_fork
    FollowerInMem --> FollowerInit: forward to genesis outside cdbChain
```

`forward` (Follower.hs:444-538) picks the target state from where the point is: in the
fragment, anchor included, it is `FollowerInMem (RollBackTo pt)` from any state
(:468-472); a follower in the ImmutableDB already at the point keeps its iterator
(:488-504); genesis outside the fragment is `FollowerInit` (:507-509); any other point is
looked up in the ImmutableDB (:510-525). `switch_fork` (:543-564) moves only an in-memory
follower whose point is on the old suffix *not counting its anchor* (`pointOnFragment`),
so a follower already at the intersection is left alone.

::: vibe.cardano.storage.chain_db.follower_impl
    options:
      show_source: false
      members_order: source

### Iterator

::: vibe.cardano.storage.chain_db.iterator
    options:
      show_source: false
      members_order: source

### ChainDiff

A candidate chain as "roll back *n* blocks, then add this suffix", built from the most
recent intersection with the current chain (`Ouroboros.Consensus.Fragment.Diff`, every
function).

::: vibe.cardano.storage.chain_db.chain_diff
    options:
      show_source: false
      members_order: source

### Paths

Paths through the VolatileDB (`Ouroboros.Consensus.Storage.ChainDB.Impl.Paths`):
`is_reachable` connects a new block to the current chain at the true intersection,
`extend_with_successors` and `maximal_candidates` add every block already stored after
it (so B2 and B3 that arrived before B1 join B1's candidate), and `compute_path` /
`compute_reverse_path` find the VolatileDB part of an iterator range. The functions take
the VolatileDB's `filter_by_predecessor()` and `get_block_info()` snapshots as plain
callables.

| Haskell (`Impl/Paths.hs`) | Python (`vibe.cardano.storage.chain_db.paths`) |
|---|---|
| `LookupBlockInfo` :53 | `LookupBlockInfo` |
| `maximalCandidates` :73-98 | `maximal_candidates` |
| `extendWithSuccessors` :110-134 | `extend_with_successors` |
| `computePath` :148-218, `Path` :225-255 | `compute_path`, `NotInVolatileDB`, `CompletelyInVolatileDB`, `PartiallyInVolatileDB` |
| `headerFieldsFromBlockInfo` :264-270 | `header_fields_from_block_info` |
| `ReversePath` :274-307, `computeReversePath` :311-362 | `StoppedAtGenesis`, `StoppedAt`, `ReversePathSnoc`, `compute_reverse_path` |
| `isReachable` :393-482 | `is_reachable` |

These functions are checked against Haskell's own answers.
`tests/conformance/storage/test_chaindb_paths_replay.py` replays every case of the m7.0.10b
vectors (`tests/conformance/vectors/storage/chaindb-paths/`). Haskell's `ReachableSetup`
generator and the exporter's generators built from Haskell's storage-test helpers
(`genChainHelper`, `generateChain`, `generateFork`) made those cases, and ouroboros-consensus
5.5.0.0's `Impl/Paths.hs` computed every answer ([Testing](../../../reference/testing.md#haskell-storage-model-traces-m7010b)).

| Vectors | Cases | Function | vibe agrees |
|---|---|---|---|
| `is_reachable.jsonl` | 300 | `isReachable` on `ReachableSetup` (`prop_isReachable`) | 300 / 300 |
| `is_reachable_extra.jsonl` | 150 | `isReachable` on inputs `ReachableSetup` never makes | 150 / 150 |
| `compute_path.jsonl` | 300 | `computePath` | 300 / 300 |
| `maximal_candidates.jsonl` | 200 | `maximalCandidates`, with and without a size limit | 200 / 200 |

The self-modelled tests in `packages/vibe-cardano/tests/storage/chain_db/` remain: a
Hypothesis port of `prop_isReachable` and the ChainDB reference model's `chains` and
`getFragmentBetween`, which also cover `extend_with_successors`.

::: vibe.cardano.storage.chain_db.paths
    options:
      show_source: false
      members_order: source

### Opening the ChainDB

`chain_db/impl.py` is `Ouroboros.Consensus.Storage.ChainDB.Impl` (m7.6.7b): `open_db_internal`
opens the ImmutableDB, the VolatileDB and the LedgerDB, runs `initialChainSelection`, builds
the one `ChainDbEnv` (`chain_db/types.py`) and returns the `ChainDB` record
(`ChainDbRecord`, every field through `getEnv`) and the tests' `Internal` record; with
`launch_bg_tasks` it starts `background.launch_bg_tasks` (`addBlockRunner`,
`ledgerDbTaskWatcher`, the GC schedule and the copy runner). The node does not call it until
the cutover (6.9). See
[ChainDB open, records and runners](../../../development/subsystems/chaindb-ledgerdb.md#chaindb-open-records-and-runners-67b-vnode-558).

::: vibe.cardano.storage.chain_db.impl
    options:
      show_source: false
      members_order: source

### LedgerDB API

::: vibe.cardano.storage.ledger_db.api
    options:
      show_source: false
      members_order: source

### LedgerDB V2 core

The V2 LedgerDB of ouroboros-consensus 5.5.0.0 (`Ouroboros.Consensus.Storage.LedgerDB.V2`,
`.V2.LedgerSeq`, `.V2.Forker`, `.V2.InMemory`, `.V2.Backend`, `.Forker`, `.Args`),
generic over the ledger type. It is not wired into the running node until
module 6.9; the snapshot and replay half is module 6.4.

```mermaid
flowchart LR
    subgraph LDB["V2LedgerDB (impl)"]
        cell["PublishCell: LedgerSeq<br/>(ldbSeq)"]
        prev["previously applied<br/>(ldbPrevApplied)"]
        l1["open_handles_lock (L1)"]
    end
    seq["LedgerSeq<br/>anchor + k StateRefs"] --> ref["StateRef<br/>state + table handle"]
    ref --> h["LedgerTablesHandle"]
    h --> mem["in-memory backend<br/>base dict + diff per state"]
    h -.-> sql["sqlite UTxO backend<br/>(built; handle not yet layered)"]
    sql --> store["PR #200 StateStore<br/>utxo + account tables, one label"]
    cell --> seq
    forker["Forker<br/>private LedgerSeq"] -- "forker_commit(txn)" --> cell
    LDB -- "open_forker_at_target" --> forker
```

- **Everything is synchronous and thread-safe.** Readers take no lock on
  published values; opening a state reference takes the `open_handles_lock`
  read side so its handle cannot be closed under it; garbage collection,
  commit cleanup and `close_db` take the write side. The lock order is
  L0 `chain_sel_lock` → L1 `open_handles_lock` → L2 publish lock → L3 leaf
  locks, checked at run time (`v2/locks.py`).
- **Commit through a publish transaction.** `forker_commit(txn)` stages the
  new `LedgerSeq` in the caller's transaction and returns the cleanup; the
  ChainDB (6.6) passes its own transaction so the chain and the ledger switch
  together.
- **One base, one diff per state.** The in-memory backend keeps the tables
  at the anchor as one dict and each newer state as a diff against its
  parent; garbage collection moves the base forward. A held handle keeps
  reading its own version, and a handle dropped without `close` pins
  nothing (the resources hold handles weakly; its finalizer queues a
  `TraceLedgerTablesHandleLeaked`). The memory test (1 000 000 entries, k = 432)
  bounds it at 1.1× one plain base dict plus one plain diff dict per state
  (measured 1.001×).
- **The backend seam.** `backend.py` names Haskell's `Backend` class methods
  (`mk_resources`, `release_resources`,
  `create_and_populate_state_ref_from_genesis`,
  `open_state_ref_from_snapshot`), the vibe-only `compact_to(anchor)` (given
  the anchor's whole `StateRef`; a backend may defer a fold, or skip it while
  the store is busy and catch up on the next call, which is invisible above
  the seam because the `LedgerSeq` still prunes to *k* in memory) and the
  store interface (`TableBase`, `PinnedBase`, `TableBackend`, `PinRegistry`)
  that the sqlite UTxO group of the single ledger store implements on the
  account store of PR #200 (`sqlite_backend.py`, below). One commit writes the UTxO
  overlay, the anchor's account maps, its stake-snapshot groups and the
  label in one transaction; a pinned base is kept readable by pre-images in
  RAM, never by a held read transaction.
- **The pin registry.** `PinRegistry` is the shape of VNODE-597's shared pin module
  (VNODE-597), used by every table and by the sqlite UTxO backend, which has
  no pre-image code of its own (it takes the reference registry until the
  shared one exists): `capture(new_gen, table, rows)` inside each
  commit, `pin(gen)`, `pre_images(pin_gen, seen_gen, table, keys)` (a missing
  key is unchanged, `ABSENT` was inserted since the pin, a value is the value
  at the pin; the oldest pre-image wins; values are bytes for the UTxO and the
  sets and typed row tuples for #200's map tables, kept unencoded), `merge_range(...)` over a key
  window or one set owner's `Prefix`, and `release(pin)`. Set rows are
  `owner || member` keys with a fixed-length or length-prefixed owner. Every
  commit captures, pinned or not, and the registry keeps the newest captured
  generation until a newer one is captured, so a pin admitted while a commit
  is in flight is served; `pin`, `release` and the reads never wait for a
  commit or for the store lock (which M7.4.4c's SNAP holds for seconds).
  Readers read the label *C* inside their short read transaction and pass
  `seen_gen = C`. The one-call rule covers `TableBase` reads; #200's
  `StateStore.scan()`, through which every full iteration of a map view
  runs today, is paged the same way by VNODE-597, leaving the
  epoch-boundary active-stake pass as the stated exception (bounded,
  internal, once per boundary).
- **The seam's conformance kit.** `reference_store.py` is an in-memory store
  over a transaction-recording fake database plus the reference
  `PinRegistry`, and `vibe.cardano.testing.table_backend_kit` checks any
  store and any registry against the seam, generic over table groups (a
  group names its tables, plain maps or composite-key sets, and which ones
  the overlay carries), so VNODE-597 runs it unchanged over the account-map
  and delegator-set tables. For stores: a crash after each write of a commit
  leaves exactly the old or the new labelled version, two commits on one
  base have one winner, pinned reads are unchanged by later and concurrent
  commits, a pin taken inside a commit (from another thread or the
  committing one) reads the base as committed, a commit landing
  between a read's row fetch and its pre-image lookup changes no answer, no
  read transaction outlives one call, and skipped folds change no answer and,
  after a crash on the catch-up, recover to the last label and replay to the
  anchor. For registries: the three outcomes per key, the oldest
  pre-image winning, answers stable under later commits, a commit in flight
  keeping its pre-images for a late pin, and a set-owner prefix collision.
  Broken stores and registries (a
  two-transaction commit, a read-transaction pin, a registry that captures
  nothing, conditional capture, a registry that drops a commit in flight, a
  base check outside the write transaction, a registry that
  ignores `seen_gen`, newest-wins pre-images, a `try_commit` that ignores a
  busy store, raw-concatenated set keys) fail it. Its account-row checks read
  through `TableBase`, so they model the rule #200's map views must follow;
  a skipped check waits for the real views.
- **The sqlite UTxO backend.** `sqlite_backend.py` keeps
  `utxo (txin BLOB PRIMARY KEY, txout BLOB) WITHOUT ROWID` in PR #200's
  `StateStore` file under `<db>/ledger/`: 34-byte `TxIn` keys (TxIx
  big-endian) and the raw MemPack `CompactTxOut` bytes `ledger.core.mempack`
  writes, without the CBOR bytestring wrapper of the `tables` file, in the
  writing state's era form. A commit checks, under the store lock and before
  #200 writes its maps, that the base is the stored label
  (`BaseSupersededError` otherwise, also when both commits carry #200 map
  forks), and is then one `StateStore.flush`: inside its `BEGIN IMMEDIATE`
  transaction a callback checks the base again, reads the old rows of the
  touched keys and hands them to the registry, then writes `DELETE` by key,
  `UPDATE` for keys on disk and `INSERT` for fresh ones (never
  `INSERT OR REPLACE`) in chunked `executemany`, and the row count, before
  #200 writes the label. `try_commit` try-locks the store lock and returns
  `None` while any thread holds it, its own included. The backend refuses a
  labelled store that holds none of its UTxO rows, and once #200's fresh load
  replaces the file it opened (a new inode), every read and commit raises
  `StoreMismatchError` and its readers on the replaced file are closed.
  Reads run on a pool of query-only connections (a new one connects outside
  the pool lock), one short read transaction
  per call or batch that reads the label first; `iter_all` pages by key in
  batches of 100,000 rows, the batch `implReadAll` uses. Pins, releases and
  reads never take the store lock. Its tests run the conformance kit over
  the ledger table group, a crash after every write of a commit that also
  writes #200's `instant_stake` map, a child process `SIGKILL`ed at random
  points (also inside a commit's transaction) that reopens at a committed
  version, and the LedgerDB V2 state-machine tests with every fold mirrored
  into the store (`vibe.cardano.testing.store_mirror`). Measurements are in
  [Data Architecture](../../../development/data-architecture.md#sqlite-utxo-backend-measurements).

::: vibe.cardano.storage.ledger_db.v2.impl
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.v2.ledger_seq
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.v2.forker
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.forker
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.v2.in_memory
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.v2.backend
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.v2.reference_store
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.v2.sqlite_backend
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.v2.sqlite_snapshot
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.v2.locks
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.v2.publish
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.args
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.diff
    options:
      show_source: false
      members_order: source

## Modules

### ChainDB

Top-level storage coordinator — chain selection, block addition, tip management, follower registry. Uses STM TVars for cross-thread consistency.

::: vibe.cardano.storage.chaindb
    options:
      show_source: false
      members_order: source

### Chain Follower

Per-client chain-sync state machine — tracks read position, detects fork switches, produces roll-forward/roll-backward instructions.

::: vibe.cardano.storage.chain_follower
    options:
      show_source: false
      members_order: source

### ChainDB over the VolatileDB

`ChainDB` (`storage/chaindb.py`) uses the VolatileDB only through its public API, as
Haskell's ChainDB does. The node opens it in `node/run.py` `_open_volatile_db` on
`<db>/volatile` with `defaultArgs` (1000 blocks per file), the Cardano codec, the Cardano
integrity check (`cardano_check_integrity`, Haskell's `nodeCheckIntegrity`) and the policy
the run shell chose: `NoValidation` after a clean stop, `ValidateAll` after an unclean one,
when every block's KES signature and body hash are checked and a file is truncated at the
first block that fails (m7.2.6b).

| ChainDB step | VolatileDB call | Haskell |
|---|---|---|
| `add_block` → `_process_block` | `put_block(decode_cardano_disk_block(cbor))`, synchronously, before chain selection | `chainSelSync`: `putBlock` then `chainSelectionForBlock` (ChainDB/Impl/ChainSel.hs:450-457) |
| Successor walks (`_best_candidate_from`, `_walk_chain`, initial selection) | `filter_by_predecessor()`, `get_block_info()`, each taken once per walk (copy-on-write snapshots) | `filterByPredecessor`, `getBlockInfo` (VolatileDB/API.hs) |
| VRF tiebreak | `get_block_component((GetNestedCtxt, GetRawHeader), hash)`, then the header's VRF output (`header_vrf_output`) | `tiebreakerView` is a function of the header (Shelley/Ledger/Protocol.hs:34-41) |
| `get_block`, `get_blocks`, fragment rebuild, promotion | `get_block_component(GetRawBlock, hash)` | `getBlockComponent` (VolatileDB/Impl.hs) |
| Copy to the ImmutableDB | the oldest blocks of the selected chain (walked back from the tip), then `garbage_collect(slot of the last copied block)` | `copyToImmutableDB`, `garbageCollectBlocks` (ChainDB/Impl/Background.hs:171-205, 453-460) |
| `initial_chain_selection` | `get_max_slot_no()`, then the greedy successor walk from the ImmutableDB tip (genesis when it is empty); the restored tip carries its header's VRF output | `initialChainSelection` (ChainSel.hs:130-200) |
| `close` | `close_db()` | `closeDB` |

`garbage_collect` deletes whole files whose blocks all have a slot strictly below the given
slot, never the file being written (VolatileDB/Impl.hs:440-505), so a block can stay in
`volatile/` a while after it was copied to `immutable/`. The ChainDB is its only caller:
the unwired `VolatilePruner` of `node/resource_limits.py`, which called it with
`max_slot - k`, was deleted in M7.2.11b.

```mermaid
sequenceDiagram
    participant P as Peer / forge
    participant C as ChainDB runner
    participant V as VolatileDB
    participant I as ImmutableDB
    P->>C: add_block(slot, hash, prev, block_no, cbor)
    C->>V: put_block(block) (one unbuffered write)
    V-->>C: returns after the write
    C->>V: filter_by_predecessor / get_block_info
    C->>V: header VRF output (GetNestedCtxt, GetRawHeader)
    C->>C: compare candidate with tip (block number, then lower VRF)
    C->>I: copy blocks deeper than k on the selected chain
    C->>V: garbage_collect(slot of last copied block)
    C-->>P: ChainSelectionResult
```

Because the write comes before selection, a block `add_block` returned for is in `volatile/`
when the process dies. `packages/vibe-cardano/tests/storage/test_chaindb_sigkill.py` checks
this: a child process adds a 460-block chain of real preview blocks and is SIGKILLed at least
100 times at random moments; after every kill each acknowledged block is in `volatile/` or
`immutable/`, and a clean restart selects the chain's last block with the same
`praos_state.cache.json` as a run without kills.

The same invariant has a devnet acceptance harness: every adopted block survives a process
kill, because data written before chain selection stays in the page cache (a process kill, not
a power loss). `infra/devnet/scripts/killcycle.sh`, run through `devnet-run`, kills a keyless
vibe-node relay (`vibe-relay`) 100 times while it syncs from two Haskell 11.2.4 nodes, at
seeded random moments. With `VIBE_TRACE_ADD_BLOCK=1` the ChainDB traces every change of the
selected chain as Haskell's `TraceAddBlockEvent` `AddedToCurrentChain` / `SwitchedToAFork`
(ChainSel.hs:967-976), and after each kill `vibe.tools.devnet.killcheck` opens a copy of the
stopped relay's database, mounted read-only, with the node's own storage code and checks that
every traced block is in `volatile/` or `immutable/` (an empty trace, or a relay that died
before its kill, fails). After each restart the harness measures how long vibe takes to pass
the higher of its pre-kill tip and the tip it restored, and at the end it compares vibe's tip
with both Haskell nodes' tips; `infra/devnet/README.md` ("Kill cycles") has the command and the outputs.
The power loss is a separate lane (m7.0.14, `killcycle.sh MODE=power-loss`). The relay's
database sits on LazyFS (`infra/devnet/chaos/`), a FUSE file system that writes file data to the
volume only on `fsync` or at its 30 s writeback checkpoint. A cut, aimed at an ImmutableDB chunk
append, a VolatileDB block write or a ledger snapshot write, drops every un-fsynced page. Because
nothing is fsynced, as in Haskell, blocks may be lost. The invariant is the recovery: the clean
marker is gone, the restart traces `TraceLastShutdownUnclean` and validates everything
(Recovery.hs:28-113), and the node re-converges on the Haskell tip with no intervention. The
checker's `--mode power-loss` opens a copy of what the volume holds and counts the lost adopted
blocks without failing them. A keyless Haskell 11.2.4 relay under the same schedule is the
control. `infra/devnet/README.md` ("Power-loss cycles") has the commands and outputs, and
`infra/devnet/results/m7.0.14/` has the recorded runs.

The nonce cache is not part of Haskell's ChainDB (the nonces live in the LedgerDB's ledger
states), so the boot checks it against the restored chain in `node/run.py`
`_reconcile_praos_cache`. Its `lab_nonce` is the predecessor of the last block it applied
(`praosStateLabNonce`, Praos.hs:505-516). If that is the restored tip's predecessor the cache is
kept; if it is the predecessor of an earlier block of the restored chain (a kill between
`put_block` and the cache write), the later blocks are applied to it with the VRF output from
their stored headers; otherwise it is renamed to `praos_state.cache.json.stale` so the Mithril
bootstrap rebuilds the nonce, or, on a database that is not Mithril-restored (no `ledger/`), kept with an error. The
ChainDB writes the cache to a temporary file and renames it into place.

A database written before the cutover has one `<hash>.block` file per block in `volatile/`.
These names carry no file id, so `parse_fd` rejects them, the VolatileDB opens empty and traces
them as `InvalidFileNames` (VolatileDB/Impl/State.hs:303-343), and the node logs one warning.
They are never read or deleted. `initial_chain_selection` then finds no blocks and
`_restore_selected_chain` makes the ImmutableDB tip the chain tip, as Haskell starts an empty
VolatileDB at the ImmutableDB tip anchor (ChainSel.hs:161, 166-169), with the block number from
the tip block's header; the newer blocks are fetched again. The old nonce cache describes the
old tip, so `_reconcile_praos_cache` sets it aside.

The copy to the ImmutableDB takes the selected chain's blocks only. The pre-cutover ChainDB took
any VolatileDB block with the next block number, whichever fork it was on (finding CDB-04); the
rest of CDB-04 (no `gcDelay`, the copy and the garbage collection running inline in chain
selection rather than in Haskell's background thread) stays with M7.6.7. Successor sets are
walked in ascending hash order, the order of Haskell's `Set (HeaderHash blk)`, where the old
store kept insertion order. A Byron block cannot be stored (the disk adapter raises
`NotImplementedError`), where the old store accepted any bytes; the block-fetch path already
rejects Byron headers. See [Storage](../../../how-it-works/storage.md#upgrading-a-database-from-an-older-vibe-node)
for the operator steps.

### In-place open (M7.2.7)

`--database-path` is a Haskell-layout database: `immutable/`, `volatile/`, `ledger/`, `gsm/`,
`protocolMagicId`, `lock`, `clean` (`ChainDB.Impl.Args`, Args.hs:214-244; opened by
`openChainDB`, Node.hs:869-879). A Mithril download is one. `node/run.py`
`_open_immutable_db` opens `<db>/immutable` where it is (`openDB`, ImmutableDB/Impl.hs:239-251):
the real file system (`ioHasFS`), `node_immutable_db_chunk_info(config)` (the Byron genesis's
`kEpochSlots`, `nodeImmutableDbChunkInfo` of the first era; 10·k slots per chunk), the Cardano
codec, `nodeCheckIntegrity` (`cardano_check_integrity`, since M7.2.7b), and the policy
`ChainDbArgs` gives (`ValidateAllChunks` after an unclean stop). No
block is copied or converted; validation unfinalises the most recent chunk's primary index, as
Haskell's does. The old copy-and-convert import (`import_mithril_snapshot`, its chunk walker
and index parsers, and `VIBE_MITHRIL_SNAPSHOT_PATH`) is deleted.

| Boot step | Haskell | vibe-node (`node/run.py`) |
|---|---|---|
| Open the ImmutableDB | `openDB` (ImmutableDB/Impl.hs:239-251) | `_open_immutable_db` |
| Chain tip when the VolatileDB has no chain | the ImmutableDB tip anchor (`getTipAnchor`, API.hs:612-615; ChainSel.hs:161-169) | `_restore_selected_chain` → `ChainDB.set_immutable_tip(slot, hash, block_no)` from `get_tip()` |
| Copy blocks deeper than k | `copyToImmutableDB` → `appendBlock` (Impl.hs:498-623) | `ChainDB.advance_immutable` / `_maybe_advance_immutable` → `append_block` |
| Look a block up | `getBlockComponent` by `RealPoint` (ChainDB/Impl/Query.hs) | `ChainDB.get_block(hash, slot=None)`: VolatileDB first, then the ImmutableDB by point |
| Nonce bootstrap (legacy) | none: the nonces are in the LedgerDB's ledger states | `sync/mithril.py` `bootstrap_praos_nonce`, one `stream_all` pass (deleted by M7.3.14) |
| Replay (legacy) | LedgerDB replay over `streamAPI` | `sync/replay.py` `_stream_raw_blocks_from`: `getBlockAtOrAfterPoint` + `stream` (deleted by M7.6.9) |

A database is Mithril-restored when it has a `ledger/` directory (Args.hs:225); the node then
runs the legacy nonce, stake, delegation and protocol-parameter bootstraps from it, and may set
aside a nonce cache that does not match the restored chain. The replay anchor
`mithril_anchor.json` is the ImmutableDB tip of the first boot, written only if absent
(`ensure_mithril_anchor`; `TODO(chaindb-ledgerdb: delete with replay.py)`).

Byron chunks are parsed under both policies since M7.2.13b (the M7.2.7 fallback to
`VALIDATE_MOST_RECENT_CHUNK` is deleted at M7.2.7b), and a Byron block without a matching CRC
is checked with Byron's `verifyBlockIntegrity` (M7.3.8d) and the `ByronBlockConfig` that
`node_byron_block_config` builds from the Byron genesis, so it is kept or truncated as
cardano-node 11.2.4 keeps or truncates it (`test_byron_node_integrity.py`). One difference from
Haskell remains, recorded in the [storage gap analysis](../../../specs/gaps/storage.md):

- The ImmutableDB has no hash index, as in Haskell, but the legacy ChainDB API still looks blocks
  up by hash. `ChainDB.get_block` finds an ImmutableDB block when its slot is given or known
  (on the chain fragment, or the ImmutableDB tip); `get_blocks` passes the slots of its
  VolatileDB path.

### Ledger DB

The legacy UTxO state storage the running node still uses, with periodic
snapshots for crash recovery. Module 6.9 replaces it with the V2 LedgerDB above.

::: vibe.cardano.storage.ledger
    options:
      show_source: false
      members_order: source
