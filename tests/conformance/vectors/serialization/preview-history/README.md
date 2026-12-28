# Preview history vectors (M7.1.12 C2 gate, VNODE-534; M7.1.15 full-history gate, VNODE-561)

The source is a preview ImmutableDB, chunks 00000-30474: 4,998,033 blocks up
to the immutable tip at slot 131,648,911 (block 4,998,032, hash
`c7a517e1d4c573e30473b619975c47a36e3bd8975bf4741cf4bf1672ced970b7`), protocol
magic 2. A 10.x Haskell node wrote it up to slot 89,771,093 (the earlier
00000-20780 freeze) and a cardano-node 11.2.4 after it, through the van Rossem
hard fork (protocol version 11) in May 2026. Chunks 00000-20779 are byte for
byte the earlier DB's; the 11.2.4 node appended to chunk 20780, where the old
tip sat. Preview hard-forks through Alonzo at epoch 0, so the chunks hold
Alonzo (disk tag 5), Babbage (6) and Conway (7) blocks only. No chunk bytes
are in the repository beyond the existing fixtures (chunks 00000, 00001 and
30380-30382 of `tests/fixtures/haskell-db/preview/immutable` are byte for byte
this DB's).

Two of these blocks, which Haskell adopted, carry deep metadata: block 4,821,137
(slot 127,055,999, chunk 29411) and block 4,821,415 (slot 127,062,625, chunk
29412). Each holds a transaction whose metadata nests lists about 16,050 and 4,000
deep. Until the repin onto pycardano fork main `4781d47a` (fork PR #24 decodes
metadata at any depth) vibe refused both, and the first freeze recorded the two
refusals. The summary is frozen again since: every block agrees with db-analyser,
per era, per header major and over the whole chain, with 0 refusals
(`test_preview_history_summary_is_db_analysers`, the C2 gate
`test_preview_history_gate_holds`), and the two transactions decode with Haskell's
TxIds and bytes (`deep_metadata_txs.oracle.jsonl`). The re-freeze changed only the
vibe walk and db-analyser's per-major bucketing; the vibe sample's digest is
unchanged, so `oracle_sample.jsonl` stands.

| File | Written by | Content |
|---|---|---|
| `summary.json` | `python -m vibe.tools.oracle.preview_history` | per era and in total: vibe's walk (counters, failures, the check counts, SHA-256 of the block listing, of the per-block rows and of the TxIds) and db-analyser 11.2.4's over the same chunks (image `vibe-devnet-init:11.2.4`, its ID recorded) |
| `summary.json`, `protocol_versions` | the same | the same rows split by the major of the protocol version each header announces (6 to 12); db-analyser's rows are bucketed with the walk's `blockNo` to major map, and a block the walk did not decode lands in `unknown` |
| `summary.meta.json` | the same | the provenance record the evidence gate reads (M7.0.15b): the db-analyser and oracle image IDs copied from `summary.json`, covering it |
| `oracle_sample.jsonl` | the same, with `--oracle-sample` | the pinned e4 ledger oracle's answer (`decode`, kind `tx`) for 10,390 sampled transactions: TxId, verdict, and whether its re-encoding is the transaction's bytes (per header major: 6 of 7, 4,410 of 8, 1,861 of 9, 2,593 of 10, 1,424 of 11, 96 of 12) |
| `oracle_sample.meta.json` | the same | the oracle image and ID, the sampling policy, the rows per major and the row format |
| `deep_metadata_txs.oracle.jsonl` | the e4 oracle (`decode`, kind `tx`) over the deep-metadata transaction of each of the two blocks, rebuilt as `[body, wits, flag, aux]` | the transaction's bytes and Haskell's verdict, TxId and re-encoding check (`test_deep_metadata_transaction_decodes_as_haskells`) |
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
era as the walk found it from the disk tags. It prints no protocol version
either: its rows are split by major with the walk's `blockNo` to major map
(the majors interleave for about twenty epochs around each intra-era hard
fork, so the split is per block, not per slot). The whole-chain digests
compare without either split.

The sample policy is the earlier one (the first non-empty block of every 10th
chunk, the era-change chunks, the first era's chunks) plus protocol-version
strata in Conway: in those chunks also the first non-empty Conway block of each
header major, and every transaction of the chunks that hold the first or the
last Conway block of each major. Its pre-Conway rows are unchanged (M7.1.15
freezes them).

The pre-Conway rows were frozen on the earlier 00000-20780 DB and checked again
on this one (M7.1.15, wave R2): `--pre-conway --check` gives 0 differences, and
also requires the walk's pre-Conway blocks per header major to be the full
walk's (all at majors 6 to 10; the PV 11 tail, majors 11 and 12, holds no
pre-Conway block) and the era-change chunks to be 60 and 12920.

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
