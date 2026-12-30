# Preview PraosState vectors (m7.3.3)

Haskell-written `PraosState` values from the preview testnet, and the original
block headers between them. `tests/consensus/test_praos_chain_dep_state.py`
ticks and reupdates the first state with each header and compares the result
with the second, byte for byte.

| File | Written by | Content |
|---|---|---|
| `praos_state_17331828.cbor`, `praos_state_17340524.cbor` | `db-analyser --store-ledger` of cardano-node 11.2.4 | 8-field `PraosState`, Babbage epoch 200 |
| `praos_state_89735034.cbor`, `praos_state_89743744.cbor`, `praos_state_89765262.cbor`, `praos_state_89766608.cbor`, `praos_state_89771093.cbor` | `db-analyser --store-ledger` of cardano-node 11.2.4 | 8-field `PraosState`, Conway epochs 1038 and 1039 |
| `headers_<lo>_<hi>.cbor` | the same node's ImmutableDB | CBOR sequence of the original headers with `lo <= slot <= hi` |

The source was a preview Haskell node DB. db-analyser replayed its
ImmutableDB from genesis with `--in-mem`, storing the ledger at each slot
above (`--analyse-from` the previous one). The state files and header bytes
were cut out with `python -m vibe.tools.oracle.praos_preview_fixtures`, which
slices bytes and decodes nothing. Every db-analyser run used the pinned oracle
toolbox `vibe-node/haskell-oracle:11.2.4`; `meta.json` names its image ID and
the runs. The states at 89765262 and 89766608 were first a cardano-node 10.x
node's own 7-field snapshots; M7.3.3a re-cut them with db-analyser 11.2.4 from
the snapshot at 89735034, and their first seven fields did not change.

Preview parameters: k = 432, f = 1/20, 86 400-slot epochs from slot 0.
