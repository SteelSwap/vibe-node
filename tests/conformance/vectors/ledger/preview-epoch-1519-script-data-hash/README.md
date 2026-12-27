# Preview epoch 1519: Haskell's pparams and UTxO for the `script_data_hash` sweep

M7.1.10b (VNODE-715; LTX-3, SER-11, CRYPTO-14). The inputs of
`test_preview_plutus_script_data_hash` in
`packages/vibe-cardano/tests/ledger/eras/conway/test_tx_wits.py`. The test recomputes the
`script_data_hash` (body key 11) of the 184 Plutus transactions of the preview fixture
chunks 30380-30382 with vibe's `mk_script_integrity_tx` and compares it to the hash in the
body. Haskell accepted all 184 in blocks.

| File | What | From |
|---|---|---|
| `pparams.cbor` | epoch 1519's `PParams` (protocol version 11.0, the PlutusV1/V2/V3 cost models), 2,993 bytes | the 11.2.4 ledger oracle (e4 image `sha256:0d75268a…`), `load_snapshot` of `131241693_db-analyser` then `digests` → `pparams_cbor` (`curPParamsEpochStateL` at `eraProtVerLow`) |
| `utxo.jsonl` | 228 outputs: every spending, collateral and reference input of the 184 transactions that the chunks do not create themselves. Each is `{"txin": "<txid>#<ix>", "txout_mempack": "<MemPack TxOut>"}` | the `tables` file of `131241582_db-analyser`, read with vibe's `decode_snapshot_tables` |
| `summary.json` | the oracle's digests of both snapshots, the image ID, the counts | `python -m vibe.tools.oracle.script_data_hash_sweep` |
| `meta.json` | the provenance record the evidence gate reads (M7.0.15b): the oracle's image ID copied from `summary.json`, and the three files it covers | the same |

## The two snapshots

Both were written by db-analyser 11.2.4 (`vibe-devnet-init:11.2.4`, image
`sha256:e68ae13f…`, `--in-mem`) over a preview ImmutableDB written by a Haskell
cardano-node 11.2.4. The fixture chunks 30380-30382 are byte-identical to that DB's.

- `131241582_db-analyser`: `--analyse-from 129859219 --store-ledger 131241582`. This is the
  state after the last block before chunk 30380 (slot 131,241,582, hash `3939cdd0…`,
  epoch 1518). It is the UTxO the chunks start from. Its pparams are byte for byte those
  of epoch 1519.
- `131241693_db-analyser`: `--store-ledger 131241600`, the state after the first block of
  epoch 1519 (slot 131,241,693). Wave R2's M7.3.9b chain wrote it. Its `pparams_cbor` is
  the frozen file.

## Why the UTxO read is Haskell's

The tool decodes the whole `tables` file of `131241582_db-analyser`: 3,205,905 entries.
It encodes them as the ledger's `EncCBOR (UTxO ConwayEra)`: `encodeMap` in `Ord TxIn`
order, with each compact `BabbageTxOut` written as Babbage/TxOut.hs:506-511 and 586-601
write it (`utxo_digest`, `enc_tx_out`). The SHA-256 of that encoding is
`d6d07900…b7b0`, and it equals the oracle's `utxo_sha256` for the same snapshot. The
size, 3,205,905, equals the oracle's `utxo_size`.

The tool refuses to freeze on any difference, and also when an input the sweep needs is
missing from the snapshot.

The first block of chunk 30380 (slot 131,241,693) spends inputs that the later snapshot
no longer holds. That is why the UTxO comes from the snapshot before the chunks.

## Regenerate

You need both snapshots on disk and the oracle image locally. Leave the oracle about
7.5 GiB of memory: its `digests` of a preview ledger peaks at 7.3 GiB even with
`GHCRTS=-c -M6500m` (the tool sets it), and without those options it is killed for
memory.

```
python -m vibe.tools.oracle.script_data_hash_sweep --digests answers.json \
  --utxo-snapshot <dir>/131241582_db-analyser --pparams-snapshot <dir>/131241693_db-analyser \
  --config infra/preview-deploy/haskell-preview/config/config.json \
  --image vibe-node/ledger-oracle:11.2.4-e4
python -m vibe.tools.oracle.script_data_hash_sweep --freeze answers.json \
  --utxo-snapshot <dir>/131241582_db-analyser --pparams-snapshot <dir>/131241693_db-analyser
```

`VIBE_PREVIEW_SDH_UTXO_SNAPSHOT=<dir>/131241582_db-analyser` turns on the live test
`test_preview_sweep_utxo_is_the_snapshots`. It re-reads the snapshot and checks the
digest and every frozen row.
