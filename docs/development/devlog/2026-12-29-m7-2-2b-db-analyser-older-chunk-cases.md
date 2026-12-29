# 2026-12-29 — Haskell's open and Haskell's stream, judged apart (M7.2.2b)

**Previous entry:** [2026-12-28 — The refused lock attempt exits, as the node does](2026-12-28-m7-2-8b-lock-test-child-process.md)

## The problem

The crash-cut corpus's db-analyser check (`test_db_analyser_repairs_as_we_do`) ran against cardano-node
11.2.4's `db-analyser` on the devnet host. It failed on its first case under `minimum-block-validation`.
In that case, `cut-at-boundary-0-0`, chunk 0 is emptied and chunk 1 is intact. db-analyser died with:

```
db-analyser: UnexpectedFailure (FileSystemError (FsError {fsErrorType = FsReachedEOF,
  fsErrorPath = .../immutable/00000.chunk,
  fsErrorString = "hGetExactlyAt found eof before reading 961 bytes", ...
  hGetExactlyAt, called at .../Storage/ImmutableDB/Impl/Iterator.hs:698:7 ...
```

The test read Haskell's tip from the `ImmutableDB tip:` line, which db-analyser prints only after its
analysis. With `--show-slot-block-no` the analysis streams every header from genesis, so the tip line
never came. The `validate-all-blocks` run passed. The loop also stopped at the first failing case, so
nobody knew how many other cases would fail too.

## What Haskell does

`ValidateMostRecentChunk` (`Impl/Validation.hs:271-306`) starts at the most recent chunk and goes
back to the first one that keeps a block. Chunks before that are never read. So the open succeeds on
chunk 1 and leaves chunk 0 as it is. The stream is a separate step: `showSlotBlockNo` runs
`processAll_ db registry GetHeader` from genesis (`Analysis.hs:321-329`). `readHeader` then reads
each header with `hGetExactlyAt` at its secondary entry's offset (`Iterator.hs:692-704`) and fails
on the emptied file. So under this policy Haskell's answer is not "the open failed". It is "the
open succeeded with tip X, and the stream failed in chunk 0".

```mermaid
sequenceDiagram
  participant A as db-analyser (no analysis)
  participant S as db-analyser --show-slot-block-no
  participant I as ImmutableDB
  A->>I: validateAndReopen (most recent chunk only)
  I-->>A: tip in chunk 1, chunk 0 untouched
  A->>A: OnlyValidation, prints "ImmutableDB tip:"
  S->>I: validateAndReopen (same, idempotent)
  S->>I: stream from genesis, GetHeader
  I-->>S: hGetExactlyAt on 00000.chunk: FsReachedEOF
```

To get Haskell's tip without a stream, the test runs db-analyser with no analysis flag. The analysis
is then `OnlyValidation` (`pure OnlyValidation`, `Parsers.hs:180`), which starts from `GenesisPoint`
and does nothing (`Analysis.hs:121`; `Run.hs:236-240`). db-analyser opens and repairs the database
and prints the tip (`Run.hs:263-264`). `--db-validation` must still be given, because without it
`OnlyValidation` forces `ensureValidateAll` (`maybeValidateAll`, `Run.hs:295-299`). We ran this on
the 11.2.4 image. The trace was `Started OnlyValidation`, `Done`, and the tip was chunk 1's last block
(slot 8620). Chunk 0 was left at 0 bytes.

## What we changed

The node is unchanged: it already matched Haskell. The test now checks each case in three steps:

1. **Haskell's open.** db-analyser with no analysis gives the tip and repairs its copy in place.
   Our open of our copy must give the same tip and leave the same files. Under the most-recent policy,
   the chunks before the tip's chunk must also be byte for byte as they were given.
2. **Haskell's stream.** `--show-slot-block-no` on Haskell's repaired copy gives the rows and the
   failure: the `UnexpectedFailure` constructor, the file, and for a `FileSystemError` the
   `fsErrorType` and `fsErrorString`. `our_stream` must give the same rows and the same failure.
3. **Haskell reopens our copy.** It must leave our files unchanged and report our tip.

Every case runs. The test collects one result line per case and makes a single assertion at the
end, listing every mismatch. A row now takes its hash from the decoded header (`headerHash hdr`,
`Analysis.hs:326-329`), as db-analyser does, not from the secondary entry. The two differ on a block
with a changed byte in a chunk the open did not read. Under the most-recent policy, the three
`corrupt-byte-0-*` cases show that changed hash on Haskell's side.

## Results

On the local machine, against `vibe-node/haskell-oracle:11.2.4`, all 116 case-policy pairs (58
cases, 2 policies) agree:

| Case family under `minimum-block-validation` | Haskell open | Haskell stream | vibe |
|---|---|---|---|
| `cut-at-boundary-0-*`, `cut-mid-block-0-*` | tip 8620, chunk 0 untouched | 0, 108 or 215 rows, then `FsReachedEOF` on `00000.chunk` | same |
| `delete-chunk-0`, `delete-primary-0`, `delete-secondary-0` | tip 8620 | 0 rows, `FsResourceDoesNotExist` on that file | same |
| `drop-1-byte-primary-0`, `drop-1-byte-secondary-0` | tip 8620 | 0 rows, `InvalidFileError` on that file | same |
| `drop-1-entry-secondary-0` | tip 8620 | 431 rows, reaches the tip | same |
| `corrupt-byte-0-*`, `corrupt-primary-0`, `corrupt-secondary-crc-0`, `drop-1-offset-primary-0` | tip 8620 | 432 rows, reaches the tip | same |
| crash cases in chunk 0, every chunk 1 case, stray chunks, untouched | chunk repaired as most recent | every kept row, reaches the tip | same |

Under `validate-all-blocks` every stream reaches the tip, because chunk 0's damage is repaired on open.

As a check on the check, we planted one mutant: `readHeader` used a short `pread` instead of
`hGetExactlyAt`. All 58 cases still ran, and the test failed with 6 mismatches, all of them in
the `cut-*-0-*` cases. The mutant raised `ParseError` instead of `FsReachedEOF`, or failed reading
the 2-byte nested context instead of the header.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| Haskell's tip was read from a line printed only after a stream from genesis | Tip from an `OnlyValidation` run, which does not stream |
| The stream's failure under `minimum-block-validation` failed the test instead of being compared | Rows and failure recorded on both sides and compared |
| The loop stopped at the first failing case | Every case runs; one assertion at the end with a per-case report |
| Rows took the secondary entry's hash, not the header's | `headerHash hdr` from the decoded header, as db-analyser shows it |
