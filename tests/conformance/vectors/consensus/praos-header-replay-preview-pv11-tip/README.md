# Preview PV 11 Praos header replay evidence, window `pv11-tip` (m7.3.9b, VNODE-683)

The frozen evidence of one PV 11 window of the 3.9b header replay
(`vibe.tools.oracle.praos_header_replay`) over the post-May-2026 preview tail
(after the van Rossem hard fork, ledger protocol version 11.0; header majors 11
and 12). The replay directory (ImmutableDB chunks and db-analyser ledger
snapshots) is not in the repository;
`VIBE_PREVIEW_PV11_TIP_HEADER_REPLAY` names it for the env-gated test.

Epochs 1520, 1521 and 1522 whole and the head of 1523 up to the ImmutableDB tip (chunks 30400-30474, slots 131,328,041 to 131,648,911). It holds the 11.7 and 12.786448 headers (`pvMinor` is a `Word32`).

| File | Written by | Content |
|---|---|---|
| `summary.json` | `python -m vibe.tools.oracle.praos_header_replay_vectors --freeze-live ... --out` | header count, epochs, first and last header, rejections (0), header counts per `hbProtVer`, each epoch's candidate-nonce cut-off and the nearest headers, each snapshot's slot, role and the SHA-256 of Haskell's and vibe's `HeaderState` bytes, the image IDs, run times |
| `header_state_<slot>.cbor` | `db-analyser --in-mem --analyse-from S --store-ledger T` of cardano-node 11.2.4 (`vibe-devnet-init:11.2.4`), chained from the node's own V2 snapshot at slot 129,202,559 | the `HeaderState` cut from the snapshot's `state` file by byte slicing |
| `views.oracle.json` | the pinned ledger oracle (e4) | `protocolLedgerView` of each header's epoch snapshot ticked to the header's slot, for every header (run-length rows, each distinct `PoolDistr` once) |

Regenerate with the recipe in the docstring of `vibe.tools.oracle.praos_header_replay`.
