# 2026-12-26 — The VolatileDB checks its blocks after an unclean stop (m7.2.6b, VNODE-698)

**Previous entry:** [2026-12-25 — A storage failure ends the node](2026-12-25-storage-failure-exit.md)

## The problem

After a power loss or a `kill -9` the Haskell node starts without the `clean` marker and opens its VolatileDB with `ValidateAll`: every recent block's KES signature and body hash are checked, and a file is cut at the first block that fails. vibe-node computed the same policy (M7.2.8) but only logged it. Its VolatileDB opened with `NoValidation` every time, because the Cardano integrity check it would have used still raised `NotImplementedError` ("fails closed until M7.3.8").

So a block that a power cut left decodable but damaged, or that a flipped bit spoiled on disk, stayed in vibe's VolatileDB. vibe could select it and serve it to peers. The Haskell node would have dropped it. That is a block-validity disagreement after a power loss (criteria 8 and 9), and it is the VolatileDB half of the residuals RUN-16 and STOR-IV-12 that the #218 kill-cycle follow-ups (VNODE-698, with a comment on VNODE-470) left open.

## What Haskell does

`openChainDB` hands one function to both block stores: `nodeCheckIntegrity (configStorage cfg)` (ouroboros-consensus-diffusion `Node.hs:869-879`). For the hard fork block it dispatches on the era (`HardFork/Combinator/Node/InitStorage.hs:32-41`). For every Shelley-based era it is `verifyBlockIntegrity` at the genesis's `slotsPerKESPeriod` (`Shelley/Node/Common.hs:113-114`): the header's KES signature, then `blockMatchesHeader`. `parseBlockFile` keeps a block under `ValidateAll` only if that check passes, and otherwise stops with `BlockCorruptedErr hash` at the block's offset (`VolatileDB/Impl/Parser.hs:98-107`).

## What changed

```mermaid
flowchart LR
    M{"clean marker?"} -- "missing" --> E["ensure_validate_all"]
    E --> O["_open_volatile_db(VALIDATE_ALL)"]
    O --> P["parse_block_file"]
    P --> C["node_check_integrity"]
    C -- "KES and body hash OK" --> K["keep"]
    C -- "fails" --> T["Truncate: file cut at the block"]
```

- New `consensus/hardfork/combinator/init_storage.py`: `CardanoStorageConfig` and `node_check_integrity`, the era dispatch. Shelley to Conway decode the era block with the era's own decoder, wrap it with `mk_shelley_block` and run `verify_block_integrity` (ported in M7.3.8c). Byron raises, naming m7.4.27. Dijkstra raises `UnsupportedEra`.
- `volatile_db.cardano_codec.cardano_check_integrity` is now that check, not a stub. The ImmutableDB codec re-exports it, so the ImmutableDB cutover (M7.2.7) can pass it in place of the fail-closed default.
- `node/run.py` threads the `ChainDbArgs` into `_legacy_async_init` and opens the VolatileDB with `vol_validation_policy`. It logs how many blocks `ValidateAll` checked and how long that took. The duplicate `BlockValidationPolicy` enum is gone; the run shell uses the VolatileDB port's.

## One correction to the survey

The survey said a block the strict era decoder rejects never reaches Haskell's check, because `decodeDisk` fails, and that we should answer `False` for every such block. That holds for a `DecoderError`: Haskell truncates at the same offset as a `BlockReadErr`, and our `False` cuts the file at the same place (only the trace constructor differs, gap entry). It does not hold for an Alonzo-family body whose IsValid indices are in range but not ascending. There Haskell's `alignedValidFlags` calls `Seq.replicate` with a negative count while `runAnnotator` builds the transactions (`Alonzo/BlockBody/Internal.hs:233, 248-251, 284-291`). That is an `ErrorCall` thrown out of the open under either policy, not a decoder failure. The check follows Haskell and raises `AlignedValidFlagsError` instead of answering.

## Verification

The tests come from Haskell-written bytes and Haskell verdicts, and the new ones fail on the old code:

- **Haskell-adopted blocks.** The check passes all 774 blocks an 11.2.4 relay wrote into `blocks-6.dat`. `ValidateAll` over that file leaves it byte-identical with no trace. The check also passes all 892 blocks of the preview ImmutableDB fixture.
- **Damage.** A flipped KES-signature byte at blocks 0, 1, 386, 772 and 773, and a swapped body: `ValidateAll` cuts the file at the damaged block, as Parser.hs says.
- **Undecodable bodies.** The rows the 11.2.4 decoder rejects (frozen `block_body.oracle.jsonl`) answer `False`. The rows it throws on raise.
- **Era dispatch.** Every `disk/Block_<era>` consensus golden gives the Haskell verdict.
- **`GET_VERIFIED_BLOCK`** returns a good block and raises `CorruptBlockError` on a corrupt one.
- **The run shell.** An unclean start opens the VolatileDB with `VALIDATE_ALL`, a clean one with `NO_VALIDATION`.
- **The ImmutableDB corpus.** On all 10,731 cases the real check gave the same tip and files as the transcribed oracle check. The suite keeps the cases the check decides: the index, stray and untouched cases and two block families.
- **Live against 11.2.4.** On every request of the `block_integrity` oracle op (goldens, fixture blocks, flipped signatures, swapped bodies), the storage check gives Haskell's `integrity`.

Cost: about 0.6 ms per block, so a full 2,160-block VolatileDB adds about 1.3 s to a start after an unclean stop.

Still pending:

- **The VolatileDB corruption differential** against cardano-node 11.2.4, with the new flipped-signature and swapped-body cases. It needs the Linux oracle host.
- **killcheck's `parent_of`** reading the ImmutableDB as well as the VolatileDB (VNODE-698 item 1, m7.2.6c, after #230).
- **Kill cycles across a fork switch** (item 4).
- **The re-run of the 50 power-loss cycles** on the Haskell-format stores.
- **The mux suspect** (item 3) stays open until it reproduces.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The first swapped-body pair in the differential (blocks 500 and 501) has two bodies with the same hash, so swapping them changes nothing | Use blocks 502 and 503, whose bodies differ |
| The survey's "return `False` on any strict decode failure" disagreed with Haskell for unsorted IsValid indices | Raise `AlignedValidFlagsError`, as Haskell's open throws |
