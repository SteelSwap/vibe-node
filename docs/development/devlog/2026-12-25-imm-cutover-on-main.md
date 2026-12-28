# 2026-12-25 — The ImmutableDB cutover lands, with Haskell's integrity check (M7.2.7b, VNODE-480)

**Previous entry:** [2026-12-25 — A storage failure ends the node](2026-12-25-storage-failure-exit.md)

## The problem

PR #230 (M7.2.7) made the node open a Mithril download, or a stopped Haskell node's database, where it is, with the Haskell-format ImmutableDB, and deleted the old vibe-format store and its copy-and-convert import. It was written before the VolatileDB cutover, the Byron codec and the storage-failure exit reached main, so it could not merge as it was. It also left three things short of Haskell's `openChainDB`:

- both stores opened without `nodeCheckIntegrity`: the ImmutableDB with a check that rejects every block, the VolatileDB with `NoValidation` whatever the `clean` marker said;
- `ValidateAllChunks` on a database with Byron chunks fell back to `ValidateMostRecentChunk`;
- the chunk size was 10·k, not the first era's `nodeImmutableDbChunkInfo`.

Findings closed: STOR-IV-3, STOR-IV-4, STOR-IV-13, RUN-13, RUN-17, BHFC-10.

## What Haskell does

`openChainDB` (`ouroboros-consensus-diffusion` Node.hs:869-879) passes `nodeImmutableDbChunkInfo` and `nodeCheckIntegrity` to `completeChainDbArgs`, which gives the same `checkIntegrity` to the ImmutableDB and the VolatileDB (ChainDB/Impl/Args.hs:201, 211, 219). After an unclean stop `ensureValidateAll` sets `ValidateAllChunks` and `ValidateAll` (Args.hs:162-175). The hard-fork combinator takes the chunk info of the first era (InitStorage.hs:21-28); for Cardano that is Byron's `simpleChunkInfo . kEpochSlots` (Byron/Node.hs:313-319). The check only runs for a block whose CRC does not match its secondary entry (ImmutableDB/Impl/Parser.hs:95-175); for a Shelley-based block it is `verifyBlockIntegrity`, the KES signature and the body hash (Shelley/Ledger/Integrity.hs:15-22).

## What changed

```mermaid
flowchart LR
    G[Byron genesis kEpochSlots] --> CI[node_immutable_db_chunk_info]
    CL{clean marker?} -->|absent| VA[ValidateAllChunks + ValidateAll]
    CL -->|present| VM[ValidateMostRecentChunk + NoValidation]
    CI --> IMM[_open_immutable_db]
    VA --> IMM
    VM --> IMM
    VA --> VOL[_open_volatile_db]
    VM --> VOL
    K[cardano_check_integrity: verify_block_integrity] --> IMM
    K --> VOL
```

- #230 is merged onto current main, with the conflicts resolved toward main's later work (the M7.2.8b storage-failure exit, the VolatileDB cutover, the sync-only topology).
- `cardano_check_integrity` decodes the era block and calls the oracle-checked `verify_block_integrity`. Both stores get it, and both get the `ensureValidateAll` policies.
- The Byron fallback is deleted. Byron blocks decode since M7.2.13b, so every chunk is parsed under `ValidateAllChunks`.
- The chunk size comes from the Byron genesis (21600 on preprod and mainnet, 50 on the devnet).
- The chain-sync header lookup reads the ImmutableDB by `RealPoint`.
- Three preview diagnostics that could only read the deleted store are deleted.

## Verification

All the tests below compare against files the Haskell node wrote and against db-analyser 11.2.4, and they fail on the old fail-closed check:

- A chunk whose `.secondary` was deleted is rebuilt byte-equal to Haskell's, with every block kept, under both policies.
- A flipped KES-signature byte truncates the chunk, or the VolatileDB file, at that block.
- The Haskell-written `blocks-6.dat` keeps all 774 blocks under `ValidateAll`, in about 0.6 s.
- The preprod Byron chunks stream db-analyser's 46 rows through the node's open.
- `cardano_check_integrity` gives the 11.2.4 ledger oracle's answer on all 319 integrity cases, 169 of them invalid.

Still pending on the devnet and the preview host: the m7.int.c1 rehearsal (since done: it passed on 2026-12-27, below), db-analyser over the whole migrated preview database, a 1 h sync next to an 11.2.4 node, boot RSS, and the power-loss re-run with the policies applied.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The spec asked for the Byron branch of the check to answer `False`. Under `ValidateAllChunks` that would truncate chunk 0 and delete every later chunk of a preprod or mainnet database whose first `.secondary` is damaged. | The Byron branch raises `ByronBlockNotSupported`, so the open stops and changes nothing. A strict xfail asserts Haskell's outcome until M7.3.8 ports the Byron check. Decided by Elder (2026-12-26): the open stops with `ByronBlockNotSupported` and truncates nothing, where Haskell would verify and keep the block, until the S1/S3/S5 lane's next wave ports Byron's `verifyBlockIntegrity` (an M7.3.8 part). |
| Deleting the first chunk's secondary in the 30380-30381 fixture also removed chunk 30381. | That is Haskell's `validateMostRecentChunk` (Validation.hs:285-305), and the test asserts it. |
| The db-analyser append test pointed at a config path one directory too shallow. | It now uses the repository's preview config. |

## Addendum (2026-12-26, wave S2b): the Byron check is wired

The interim Byron case is gone. `node/run.py` builds the Byron `BlockConfig` once from the Byron genesis (`node_byron_block_config`, as `protocolInfoByron` builds `ByronStorageConfig (mkByronConfig compactedGenesisConfig ...)`: the genesis protocol magic and `10 k` epoch slots) and passes it to both stores. `node_check_integrity` now answers the M7.3.8d `verify_block_integrity` for disk tags 0 and 1, with an EBB always passing, as Haskell's Byron `nodeCheckIntegrity` does. `ByronBlockNotSupported` no longer comes out of the integrity path; the decoder path keeps it where no Byron epoch size is registered.

db-analyser could not be the oracle here: it opens with `const True`. So the oracle is cardano-node 11.2.4 itself. `capture_byron_node_integrity.py` gives it 14 preprod Byron databases with no `clean` marker, so it opens the ChainDB with `ValidateAllChunks` and `ValidateAll` and the real check. It freezes the trace, the tips and the files to `tests/fixtures/haskell-db/preprod/node-integrity.json`. `test_byron_node_integrity.py` opens the same databases through the node's openers and matches all 14 cases:

```mermaid
flowchart LR
    A["preprod Byron chunks (Haskell-written)"] --> B["14 mutated databases"]
    B --> H["cardano-node 11.2.4 open (pinned image, --network none)"]
    B --> V["vibe node openers + Byron BlockConfig"]
    H --> J["node-integrity.json: events, tips, file SHA-256"]
    V --> C{"same?"}
    J --> C
    C -- "14 / 14" --> OK["kept / truncated as Haskell"]
```

| Case | Haskell's verdict |
|---|---|
| every `.secondary` removed | all 46 blocks checked and kept; indexes rebuilt byte-equal |
| CRC changed on the EBB, a main block, the last block | kept; secondary index rewritten |
| block-signature byte bumped (chunk 0, chunk 2); protocol magic bumped | `ChunkErrCorrupt` at the block; later chunks removed |
| a body byte bumped (chunk 0 block 2's update-proposal signature; header intact) | `ChunkErrCorrupt` at the block (`blockMatchesHeader` fails on the update proof); later chunks removed |
| a byte of the genesis EBB's previous hash bumped | EBB kept; `ChunkErrHashMismatch` at the next block |
| VolatileDB: chunk 0 (EBB first), chunk 3, a bumped signature, a bumped magic | all kept; or `Truncate (BlockCorruptedErr)` at the block |

Four planted mutants of the wiring (always `True`, always `False`, the wrong protocol magic, an EBB that fails) each break between 5 and 13 of these comparisons.

The adversarial review then planted four more, and the tests grew to catch each one (all now fail). Dropping the body check (`blockMatchesHeader`): no case changed a body until `imm-body-0-2` was added, captured from cardano-node 11.2.4 like the others. Reverting the node's call site to no Byron config: a test now drives `_legacy_open_chain_db_and_ledger` and checks that both openers get the same `ByronBlockConfig(1, 21600)`. Building the config from the NodeConfig's magic and `k` instead of the Byron genesis: the tests now give the NodeConfig 42 and 7. A drift in the cases: the capture now records every input file's SHA-256 (`inputs`), and the test rebuilds each case and compares. The 13 earlier results came out unchanged in the recapture.

| Issue | Fix |
|---|---|
| The first capture bumped the VolatileDB cases at offsets relative to the block, not to the file, so it hit block 0. | The VolatileDB file is chunk 3's bytes, so the cases use chunk offsets; the capture was rerun. |
| `str.splitlines` broke a MachineFormat line, because `ChunkErrHashMismatch` renders raw hashes as Latin-1. | The capture splits on `\n` only. |
| With the corrupted EBB, cardano-node stops in ledger replay ("can't be from other era") after both stores opened. | The comparison is of the store opens, which were complete; recorded in the test's docstring. |


## The c1 rehearsal: a valid preview chunk truncated (VNODE-763)

The m7.int.c1 check opens a migrated preview Mithril database three times, in a container with no network: a clean open, a `SIGKILL`, then the open after the unclean stop, which applies `ValidateAllChunks` and `ValidateAll`. The first open matched db-analyser 11.2.4's tip exactly (slot 108419517, block 4156506), in about 200 s. The second **truncated the ImmutableDB to slot 7995187**, in chunk 01850, where cardano-node 11.2.4's `validate-all-blocks` keeps every block.

The block it stopped at is block 126 of chunk 01850, a Babbage block at slot 7995211 whose CRC matches the secondary index. One of its transactions carries a Plutus datum holding an integer longer than 64 bytes. plutus-core's `encodeInteger` writes such an integer as a bignum, tag 2, over an *indefinite, chunked* byte string (`c2 5f … ff`). The Plutus `Data` decoder reads it; cborg's generic `decodeTerm` refuses it ("expected integer"). We checked both against the pinned oracle: Haskell's `decodeTerm` refuses the same bytes at the same offset. So vibe's term decoder is faithful, and the bug is that **the storage adapter judged block bodies with `decodeTerm`'s rules instead of the era decoder's.**

```mermaid
flowchart TD
    B["block 126 of chunk 01850<br/>(Plutus datum: tag 2 over chunked bytes)"] --> H["Haskell decodeDisk<br/>= the era decoder"]
    B --> O["vibe adapter before the fix<br/>= decodeTerm skip over the body"]
    H --> K["decodes: block kept"]
    O --> T["'expected integer':<br/>ChunkErrRead, truncate"]
    B --> N["vibe adapter after the fix<br/>= the M7.1.7 strict codec, then<br/>an RFC 8949 well-formed skip"]
    N --> K2["decodes: block kept"]
```

There were three places with the same cut, all on stored-block paths:

1. `storage/cardano_disk.py`, the adapter both stores decode with, skipped the body items with `decodeTerm`. A Shelley-based block (tags 2-7) is now first decoded in full by `cardano_block.decode_disk_block_strict`, Haskell's `decodeDiskHfcBlock` with each era's decoder at its `eraProtVerLow`. The adapter then steps over the body as well-formed CBOR to read the header fields it needs. A block is now refused exactly when, and with the error with which, Haskell's decoder refuses it. The adapter also accepts an indefinite-length block list, as the era decoder does.
2. `storage/volatile_db/parser.py` found each block's extent in the block file with `skip_term`, so after (1) a reopen still truncated the file. It now frames with `skip_well_formed`.
3. `init_storage.node_check_integrity` re-read the envelope with `cardano_block.decode_disk_block`, whose skip is also `decodeTerm`, and decoded the body with raw transaction slices that cut the same way. It now takes the era from the envelope byte and decodes with the registered strict decoder.

The regression lives in `tests/storage/test_chunked_bignum_block.py`, over Haskell's own files for chunk 01850 (`tests/fixtures/haskell-db/preview/immutable-01850/`, with SHA-256s):

- both store codecs decode the block;
- `ValidateAllChunks` with Haskell's CRCs keeps all 170 blocks;
- a received block is written to the VolatileDB and read back, through a `ValidateAll` reopen;
- `decodeTerm` still refuses it, at Haskell's offset.

Five planted mutants each fail at least one test: restoring each of the three cuts, dropping the strict pre-decode, and reverting the indefinite-list support. The VolatileDB integrity tests that pinned the old leniency now assert Haskell's verdict: a body Haskell's decoder rejects is refused by the codec, as `BlockReadErr`, at the block's offset, before the integrity check runs.

The cost is decode time. Over chunk 01850's blocks the strict decode takes about 0.7 ms a block where the adapter took 0.1 ms, so a full preview `ValidateAllChunks` (about 4.16 million blocks) runs roughly 50 minutes longer. It only runs after an unclean stop. We kept the correct decoder and recorded the cost.

### The re-run (2026-12-27): c1 passes

We re-ran c1 on the devnet host with the fix (commit d26f16d0), over the same migrated snapshot, in a container with no network and a 16 GiB limit:

| Open | Validation | Ready after | Peak memory | End | Tip |
|---|---|---|---|---|---|
| 1 | the fast path (last chunk, nothing in the VolatileDB) | 191 s | 680.8 MiB | `SIGKILL` | slot 108419517, block 4156506 |
| 2 | `TraceLastShutdownUnclean`, so `ValidateAllChunks` and `ValidateAll` | 2935 s | 3.76 GiB | clean | slot 108419517, block 4156506 |
| 3 | the fast path after a clean stop | 101 s | 200.8 MiB | clean | slot 108419517, block 4156506 |

All three opens reached db-analyser's tip, chunk 25097 included, and none truncated: chunk 01850 and its block 126 survive the full validation. The full-validation open's 3.76 GiB peak is the figure to watch for the memory criterion. It applies only to the open after an unclean stop, and c1 does not judge it.

Haskell's `encodeInteger` output also reaches two places that are not on stored-block paths: the default raw-transaction slices of the ledger block decoder and the tx-submission codec. Their framing is M7.1.12c.

| Issue | Fix |
|---|---|
| The first c1 run stopped at once: the scratch database it migrated from had been removed. | The job migrates from the read-only Mithril snapshot into a new scratch volume. |
| Switching `cardano_block.decode_disk_block`'s own skip to `skip_well_formed` broke four Haskell error-offset goldens for truncated blocks (cborg reports "end of input" at the cut, the structural skip at the item's start). | That codec is left as is; the stores no longer use it for judging, and its framing is M7.1.12c. |
| The rewritten integrity tests found that the adapter refused an indefinite-length block list, which Haskell's decoder accepts (`block_indefinite` rows). | The adapter reads either list form. |
| The full suite found three block builders whose bodies no Haskell decoder accepts: a byte string in place of each transaction body (the VolatileDB and ChainDB synthetic blocks), and an output address with network id 5 (a pipeline benchmark). They passed only because the adapter never read the body. | `testing.chain_blocks.filler_body_items`: one minimal transaction whose metadata carries the filler bytes, which the era decoder reads; the benchmark uses a mainnet base address. |
| Three tests of a header with no VRF output wrote `null` in its place, which Haskell's decoder refuses, so the block never reached the path under test. | They write an empty output, which Haskell's `OutputVRF` decoder (any byte string) reads. |
| The VolatileDB memory test went over its bound: the first full decode imports the ledger's decoders inside the measured window, and one block's full decode peaks at about 62 KB of transient heap (2.7 KB for the header alone). Retention per stored block is unchanged, 885 bytes against 870. | The test warms the codec before its baseline, and the peak bound allows one block's decode (256 KB). The per-block bound is unchanged. |
| M7.2.8's `test_second_process_gets_db_locked_after_two_seconds` failed on a loaded CI runner (6.07 s against `< 6.0`). Its clock started before the second process launched, so the span held interpreter start-up and imports (about 1.2 s idle: 3.16 s measured from the test, 2.005 s inside the process). | The stub records the span from its own lock attempt to its `DbLocked` (`lock-refused-after`), and the test asserts that, with the bounds unchanged: the 2.0 floor is Haskell's `dbLockTimeout`. A 0.5 s timeout mutant fails it. |
| #291's CI: the VolatileDB memory test went past the 60 s per-test timeout (61 s locally too). The warm-up added for VNODE-763 ran inside `tracemalloc`. Tracing the one-time era-decoder import left so many live traces that every later allocation slowed threefold (the put loop took 30.6 s against 10.2 s). | The warm-up runs before tracing starts, which also keeps the import out of the trace. The test takes 17.9 s (17.1-17.3 s over 10 rounds beside 8 busy loops) with the bounds unchanged. A mutant that keeps each block's bytes still fails (59.6 MB against 10.2 MB). |
| #291's CI on c08f0336: the VolatileDB memory test went past the 60 s per-test timeout again, now in the reopen (17.9 s locally; CI's runner is at least 3.4 times slower). The test decodes every block twice under `tracemalloc`, once for the puts and once for the reopen, each a full decode (VNODE-763) through the filler metadata's per-item type checks. The bounds are per block, so 10,000 blocks were more than the claim needs: 2,500 keep the same 880-900 bytes each (903 after the puts, 885 after the reopen; 883 and 878 with 10,000) | `N_BLOCKS` is 2,500 (12.6 MB written): 4.5 s here, 4.6-5.9 s in 10 rounds beside 8 busy loops. A mutant that keeps each block's bytes still fails (14.9 MB against the 2.56 MB bound) |
