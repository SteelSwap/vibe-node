# Haskell-written ImmutableDB chunks (preprod, Byron)

Chunk, primary-index and secondary-index files exactly as cardano-node 11.2.4
wrote them. They hold every Byron block of preprod: the genesis EBB and the 45
main blocks of epochs 0 to 3 (the Shelley hard fork is at slot 86400, the
first slot of chunk `00004`, which is not included). They are the byte-level
oracle for Byron chunk validation in `vibe.cardano.storage.immutable_db`
(module M7.2.13b): every block must parse to the secondary entry Haskell
wrote, and every corrupted copy must be repaired the way db-analyser repairs
it (`tests/storage/immutable_db/test_byron_chunks.py`).

| Chunks | Origin | Era |
|---|---|---|
| `00000` | EBB of epoch 0 (disk tag 0) and 10 main blocks, one of them with transactions | Byron |
| `00001`, `00002`, `00003` | main blocks (disk tag 1); `00002` has a block with transactions | Byron |

Geometry: preprod's Byron `k` is 2160, so the chunk size is 10·k = 21 600
regular slots plus one EBB slot (relative slot 0), and a finalised primary
index holds 21 602 offsets (86 409 bytes). Preprod's only EBB is the genesis
one; the later chunks start with a main block.

## How the files were taken

cardano-node 11.2.4 from the pinned oracle image (`infra/haskell-oracle`,
`vibe-node/haskell-oracle:11.2.4`) synced preprod from genesis with the
official configuration in `tests/conformance/vectors/node/configs/preprod`,
`ConsensusMode` set to `PraosMode` and the published bootstrap peer
`preprod-node.play.dev.cardano.org:3001` as its only peer, until the
ImmutableDB held chunk `00008`; it was then stopped with `SIGTERM` and chunks
`00000`-`00003` copied. Chunk `00003` was not the last chunk, so its primary
index is finalised.

```bash
docker run -d --name preprod-sync -v "$PWD/preprod:/data" vibe-node/haskell-oracle:11.2.4 \
  cardano-node run --config /data/config/config.json --topology /data/config/topology.json \
  --database-path /data/db --socket-path /data/node.socket --port 3001
```

The db-analyser vectors next to this directory (`../db-analyser-*.{jsonl.gz,txt}`)
are made from these files by `tests/storage/immutable_db/capture_byron_db_analyser.py`.

## SHA-256

```text
836a1ba1c349e99dbaa470029dd5cd7260013084759bc5f8df4bcbbd18c7250b  00000.chunk
c9f5fdd0130909b44faabc6d5b052aa2434ba879fe50bbcd17d169701841f917  00000.primary
78712484b1036062ec5f9a571ffdb1fb9fbe96588aecf7bf662d198f5d490dfb  00000.secondary
d2c9ff8b9dfea76b1d9db33e2c36c37c5ad19f1ca4c1eda1580364854d51ca00  00001.chunk
ff24c9d93e2d2d515e06608ad3521dee192c713ad6e30687bd900a3be3cd560d  00001.primary
0c82ea9eb89d957696da39104cdb3df27e8bfa12e0817a4a3a003120e6eb6958  00001.secondary
b1bed1567f849baab2b99143cb612d0a8bd0e30e0eb26362e45248beb40f01c5  00002.chunk
1871323c815621d372b54d07613e65f7d798e9136bf7c693b7ce00465c647b0b  00002.primary
59da85027655245e40af15cbaa0af656dbcea3985ab6022580642a777e149b28  00002.secondary
63040b6804de8cf98aece93722f97be55064d3bddbec2b7445ecd7015d874121  00003.chunk
774f641b02685bbbae31679ffa5c80193c0abc8fb8962364ac79717822b99a3c  00003.primary
be4131f589000a4a7ebc30c179c76f4dd0afcdd448568926ad6c3bf497d37cae  00003.secondary
```

The tests check these hashes before using the files, so a modified fixture
fails loudly instead of silently changing what "Haskell's bytes" means.
