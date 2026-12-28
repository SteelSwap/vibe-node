# 2026-12-26 — Byron blocks inside the hard fork block (M7.7.9c, VNODE-705 / VNODE-590)

**Previous entry:** [2026-12-26 — A Haskell database opens in place](2026-12-26-m7-6-4c-cardano-snapshot-codec.md)

## The problem

The block type that block fetch delivers and the ported ChainDB stores is `HardForkBlock`,
Haskell's `OneEraBlock` over the eras. For era 0 it did not exist:
`hard_fork_block` raised `ByronBlockNotSupported`, so `read_cardano_block` ended the
connection on a Byron block where Haskell stores it, `estimate_block_size` raised for a
Byron header, and `getHeader`, `headerIsEBB`, `unnest` and the disk codecs of the ported
ChainDB refused Byron too (SER-3 and NET-6 name the receive path; the M7.6.9c limits list
the codecs). The Byron consensus block itself already existed: the decoders and
`ByronBlock`/`ByronHeader` of M7.2.13a and Byron's `blockMatchesHeader` of M7.3.8d. What was
missing was the hard fork block around it.

## What Haskell does

```mermaid
flowchart LR
    W["disk / wire bytes<br/>[0|1, byron block]"] --> D["decodeDiskHfcBlock<br/>Cardano/Node.hs:181-207"]
    D --> B["BlockByron (ByronBlock)<br/>mkByronBlock"]
    B --> H["getHeader<br/>Byron/Ledger/Block.hs:154-174<br/>size hint = len + 7 + 2"]
    H --> F["getHeaderFields: hash, slot,<br/>chain difficulty as block no"]
    H --> E["headerIsEBB: the EBB's epoch"]
    H --> S["estimateHfcBlockSize<br/>Cardano/Node.hs:250-260<br/>Byron: the hint, nothing added"]
```

- A Byron block is stored and sent as Byron's own `[0|1, block]`: tags 0 and 1 are the hard
  fork tags, so `encodeDiskHfcBlock` prepends nothing and `getHfcBinaryBlockInfo` does not
  shift Byron's header offset.
- `estimateBlockSize` of the hard fork block is the Cardano instance's `estimateHfcBlockSize`,
  which **overrides** the combinator's default. The default adds 2 bytes for every era; the
  Cardano instance adds them only after Byron. Our Shelley code cited the default; the
  answer was the same for those eras, but it would have been wrong for Byron.
- A Byron header's size hint is `len(block) + 7 + 2` when it comes from its block, and the
  size its nested context carried when it was decoded from the wire or rebuilt by the
  ImmutableDB (`reconstructNestedCtxt` uses the stored size).

## What changed

- `client_interface.hard_fork_block` wraps the `ByronBlock` that Byron's registered decoders
  build; `HardForkBlock.get_header_fields` answers with Byron's fields.
- `chain_sel.get_header`, `header_to_is_ebb` and `HardForkHeader.header_prev_hash` /
  `header_is_ebb` dispatch to Byron's `getHeader`, `headerIsEBB` and `headerPrevHash`.
- `estimate_block_size` of a Byron header is `byronHeaderBlockSizeHint`, with no wrapper bytes.
- `hard_fork_codec.py`: `encode_disk` is `encodeByronBlock`, `get_binary_block_info` is
  `byronBinaryBlockInfo`, `get_nested_ctxt` and `unnest_header` give Byron's context and
  header bytes, and `decode_disk_dep` runs Byron's `decodeDiskDep` through a new
  `cardano_block.decode_disk_dep_strict` (the HFC's `decodeNested`).

No new decoder was written. The Byron codec config (the epoch size) stays where M7.2.13a put
it, in the strict HFC registry that `register_byron_codecs` fills at boot.

## Verification

Everything is compared with Haskell-written bytes and Haskell's own answers:

- **Block-fetch vectors.** Every Byron pair of the `blockfetch-client-traces` goldens now goes
  through `read_cardano_block`. The header and block points, `blockMatchesHeader` and
  `estimateBlockSize` (869 and 94 bytes for the regular block and the EBB) equal Haskell's.
- **Vendored examples.** `exampleBlock` and `exampleEBB` decode to Haskell's slots, block
  numbers and previous hashes (`Examples.hs`), and the regular block's hash is the
  `HeaderHash_Byron` golden. Both disk goldens re-encode to their bytes.
- **The 46 preprod Byron blocks** that cardano-node 11.2.4 wrote:
    - Through both hard fork codecs, every block's hash, slot, block number, previous hash,
      EBB epoch, header offset and header size equal Haskell's secondary index and
      db-analyser's rows, and each block re-encodes to its bytes.
    - `appendBlock` of the decoded blocks writes the chunk and secondary files cardano-node
      wrote, and the primary files Haskell leaves after its open.
    - A `ValidateAllChunks` open streams db-analyser's rows.
    - On a sample of 276 of db-analyser's 3,599 corrupted copies, the open leaves the same
      tip, the same files and the same validation events as db-analyser's.
- **Mutants.** Ten wrong versions of the new code were planted one at a time, and the tests
  caught each one: the Byron estimate +2; the block number set to the slot; `headerIsEBB`
  always `Nothing`; the previous hash set to the block's own hash; `headerToIsEBB` always
  `IsNotEBB`; the VolatileDB nested context taken from the stored size; the binary block info
  shifted by 2; `encode_disk` dropping the last byte; the unnest size hint off by 7;
  `decodeDiskDep` ignoring the context's size. The review planted six more: the EBB's previous
  hash forced to `GenesisHash`, `encode_disk`'s Byron branch removed and the estimate taken
  from the header's bytes plus 9 were caught. Removing the Byron branch of
  `get_binary_block_info` and dropping the Byron envelope in `hard_fork_block` survived, but
  both give the same results as the real code. `headerIsEBB` always returning epoch 0
  survived because every EBB under test is from epoch 0; it stays open (a candidate held-off
  row) until a later-epoch EBB is captured from Haskell.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The Shelley `estimate_block_size` cited the combinator's default `estimateHfcBlockSize` (+2 for every era). Following it for Byron would give 871 and 96 bytes where Haskell measures 869 and 94. | Cite and port the Cardano override (`Cardano/Node.hs:250-260`): Byron adds nothing. |
| Replaying the whole 3,599-case corruption corpus a second time, through the hard fork codec, takes minutes on one block alone (the byte-swept block with transactions: about 3 minutes). | The legacy codec still replays the whole corpus. The hard fork codec replays every case of the EBB and the last block, and every 16th case of the two byte-swept main blocks: 276 cases in about 10 s. |

Still outside this part (kept as held-off rows): Byron's tiebreaker and select views (chain
selection), the Byron case of `hard_fork_check_integrity`, and the Byron ledger (M7.4.27).
