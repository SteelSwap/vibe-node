# Haskell-written ImmutableDB chunks (preview)

Chunk, primary-index and secondary-index files exactly as the Haskell node
wrote them. They are the byte-level oracle for
`vibe.cardano.storage.immutable_db` (module M7.2.1): every `.primary` and
`.secondary` file must decode and re-encode to the same bytes, every secondary
entry's CRC-32 must match its block, and every header hash must match the
header slice of its block.

| Chunks | Origin | Era |
|---|---|---|
| `00000`, `00001` | preview Mithril snapshot chunks | Alonzo (disk tag 5) |
| `30380`, `30381`, `30382` | preview chain chunks written by cardano-node 11.2.4 | Conway (disk tag 7) |

The chunk after `30382` was still being written when the files were taken, so
it is not included: every chunk here is complete (finalised primary index).

Geometry: preview's security parameter is k = 432, so the chunk size is
10·k = 4320 regular slots plus one EBB slot (relative slot 0), and a
finalised primary index holds 4322 offsets (17 289 bytes). Preview has no
Byron blocks, so relative slot 0 is empty in every chunk here.

## SHA-256

```text
71af78dae598df2f275e432100d70cb966b4f3b5c324236d7351f822d13f6354  00000.chunk
d01c2ec3decc7a3670c95f76c2f0db5a1c0a2f5a1f151c67a31ad4199a91930b  00000.primary
c433bdd5b44dbf5386c2bfe753bdc99abc94e44a54eb1c04a5e47dc0476c531a  00000.secondary
21603c290a4d7409f37aabb8777e41bbf3a39397a8ab03514bd6fb4e33790dd2  00001.chunk
d01c2ec3decc7a3670c95f76c2f0db5a1c0a2f5a1f151c67a31ad4199a91930b  00001.primary
1a7661d71ec20bd43e3cb3f52b8184321e9a0d97a495d3a9531db1f6d844cabd  00001.secondary
75ff41e677a0fb9211b8e8dc68f16db3f4b62297a3ca81efdbc2c35c142d8620  30380.chunk
2001abd156c221b4399bc3c6423908d4e060afd13a7f258d8f389546570a4298  30380.primary
e5662f7af888065510b9d8072cc1b60d91725920e3259fb055833a29e6261c47  30380.secondary
9df33f3532da15ec3101dc3c7ce8bb7f0eb29abb733df79dc5913bcb6b256e65  30381.chunk
69d88a46e52dbc39210ebf0651d3823a2d57aefca26aa979f01846f95f4317a6  30381.primary
45e99c0f10c034a11f1c88cf83d24e610e22979fdc5baf4d7b3dbcdb25b8d356  30381.secondary
21a21b6a23d74cd509c0ff4d1742efdbffbb895f0105f3afee803ef58724ad20  30382.chunk
98ecedc2b58db3892640e50e777e56d29c472cce66f0f25ca090644a38d00cb2  30382.primary
dad25b9d11e089ca67dc7cd378fba25f6c0c0924a89408124ca436ebb987d28b  30382.secondary
```

The tests check these hashes before using the files, so a modified fixture
fails loudly instead of silently changing what "Haskell's bytes" means.
