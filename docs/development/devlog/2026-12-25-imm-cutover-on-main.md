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

Still pending on the devnet and the preview host: the m7.int.c1 rehearsal, db-analyser over the whole migrated preview database, a 1 h sync next to an 11.2.4 node, boot RSS, and the power-loss re-run with the policies applied.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The spec asked for the Byron branch of the check to answer `False`. Under `ValidateAllChunks` that would truncate chunk 0 and delete every later chunk of a preprod or mainnet database whose first `.secondary` is damaged. | The Byron branch raises `ByronBlockNotSupported`, so the open stops and changes nothing. A strict xfail asserts Haskell's outcome until M7.3.8 ports the Byron check. Decided by Elder (2026-12-26): the open stops with `ByronBlockNotSupported` and truncates nothing, where Haskell would verify and keep the block, until the S1/S3/S5 lane's next wave ports Byron's `verifyBlockIntegrity` (an M7.3.8 part). |
| Deleting the first chunk's secondary in the 30380-30381 fixture also removed chunk 30381. | That is Haskell's `validateMostRecentChunk` (Validation.hs:285-305), and the test asserts it. |
| The db-analyser append test pointed at a config path one directory too shallow. | It now uses the repository's preview config. |
