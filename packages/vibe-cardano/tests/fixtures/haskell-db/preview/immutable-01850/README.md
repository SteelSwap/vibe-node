# Haskell-written ImmutableDB chunk 01850 (preview)

Chunk, primary-index and secondary-index files of preview chunk `01850`,
exactly as they are in the preview Mithril snapshot (written by the Haskell
node). They are the regression fixture of VNODE-763 (M7.2.7b).

Block 126 of the chunk (Babbage, disk tag 6, slot 7995211, header hash
`89340fd7f80d2224b020495a8f34c88985e196e9a34159832c8c110de4d5a416`, at
offset 747928, 4476 bytes) carries a Plutus `I` datum written as tag 2 over
an indefinite, chunked byte string: plutus-core's `encodeInteger` writes
every bignum longer than 64 bytes that way. Haskell's era decoder reads it;
cborg's `decodeTerm` does not. Before VNODE-763 the storage disk adapter
skipped block bodies with a `decodeTerm`-style skip, so an ImmutableDB
opened with `ValidateAllChunks` truncated preview at this block, where
db-analyser 11.2.4 `validate-all-blocks` accepts the whole chunk.

Geometry: preview's k = 432, so a finalised primary index holds 4322 offsets
(17 289 bytes). The chunk holds 170 blocks, all Babbage.

## SHA-256

```text
95173920843f2f7fb62976ab011a91adfd81f9295185da62986fd6175426a71b  01850.chunk
a32b98ac9d08813451875ff998ceac5a8913fbaa254b89452a0754b54c77cda5  01850.primary
0d084b5dd18ef3f07b0273c1ff7d8c87605eef767ce15b14d24d8ba1f86185b8  01850.secondary
```

The tests check these hashes before using the files.
