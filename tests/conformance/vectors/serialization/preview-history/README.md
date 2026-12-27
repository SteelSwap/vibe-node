# Preview history vectors (M7.1.12 C2 gate, VNODE-534; M7.1.15 full-history gate, VNODE-561)

The source is a preview ImmutableDB written by a 10.x Haskell node, chunks
00000-20780: 3,558,963 blocks up to the immutable tip at slot 89,771,093,
protocol magic 2. Preview hard-forks through Alonzo at epoch 0, so the chunks
hold Alonzo (disk tag 5), Babbage (6) and Conway (7) blocks only. No chunk
bytes are in the repository beyond the existing fixtures.

| File | Written by | Content |
|---|---|---|
| `summary.json` | `python -m vibe.tools.oracle.preview_history` | per era and in total: vibe's walk (counters, failures, the check counts, SHA-256 of the block listing, of the per-block rows and of the TxIds) and db-analyser 11.2.4's over the same chunks (image `vibe-devnet-init:11.2.4`, its ID recorded) |
| `oracle_sample.jsonl` | the same, with `--oracle-sample` | the pinned e4 ledger oracle's answer (`decode`, kind `tx`) for 7,434 sampled transactions: TxId, verdict, and whether its re-encoding is the transaction's bytes |
| `oracle_sample.meta.json` | the same | the oracle image and ID, the sampling policy and the row format |
| `summary.json`, the `txouts` row of Alonzo and Babbage and the `txout` check count | `python -m vibe.tools.oracle.preview_history --pre-conway` (M7.1.15) | per pre-Conway era: the counts of outputs, collateral returns, array and map forms, datum hashes, inline datums, reference scripts and output bytes, and the SHA-256 of every output's bytes concatenated in chain order (each transaction's key-1 items, then its key 16) |
| `pre_conway_tx.oracle.jsonl` | `python -m vibe.tools.oracle.pre_conway_tx_vectors --group preview-history` (M7.1.15) | the 5,836 Alonzo and Babbage rows of the sample asked of the e4 oracle as `tx` at `eraProtVerLow` and as `gentx` (the `preview` group's format, with the transaction's sample `id`, length and Blake2b-256 instead of its bytes) |
| `pre_conway_tx.oracle.meta.json` | the same | the oracle image and ID, per-era counts and the row format |

db-analyser ran four streaming analyses over the whole ImmutableDB, with no
ledger: `--show-slot-block-no`, `--show-block-txs-size`, `--count-tx-outputs`
and `--show-block-header-size` (ouroboros-consensus 88ae3dbc,
`Cardano/Tools/DBAnalyser/Analysis.hs`). Each run worked on its own
copy-on-write copy of the chunks. Both sides reduce to the same normal form:

* listing: `blockNo\tslot\theaderHash\n` per block;
* rows: `blockNo\tslot\ttxs\ttxBytes\toutputs\theaderSize\tblockSize\n` per
  block (`txBytes` is the sum of `sizeTxF`);
* TxIds: `txId\n` per transaction in chain order (vibe only; db-analyser prints
  none).

db-analyser prints no era, so its rows are split at the first slot of each
era as the walk found it from the disk tags. The whole-chain digests compare
without that split.

To regenerate (needs the ImmutableDB, the four db-analyser outputs and the
pinned oracle image):

```bash
VIBE_LEDGER_ORACLE_IMAGE=vibe-node/ledger-oracle:11.2.4-e4 \
  python -m vibe.tools.oracle.preview_history --immutable <db>/immutable \
  --haskell <db-analyser outputs> --jobs 14 --oracle-sample [--check]
```

The pre-Conway rows (M7.1.15) need only the ImmutableDB and the image:

```bash
python -m vibe.tools.oracle.preview_history --immutable <db>/immutable --pre-conway --jobs 14 [--check]
VIBE_LEDGER_ORACLE_IMAGE=vibe-node/ledger-oracle:11.2.4-e4 \
  python -m vibe.tools.oracle.pre_conway_tx_vectors --group preview-history \
  --immutable <db>/immutable [--check]
```

`packages/vibe-cardano/tests/protocol/praos/test_header_preview.py` compares
the two halves offline, and `packages/vibe-cardano/tests/ledger/eras/test_pre_conway_tx.py`
the pre-Conway rows. With `VIBE_PREVIEW_IMMUTABLE` set to the same
`immutable/` directory, it also walks the history again and rebuilds the
sampled transactions.
