# Preview Praos header replay evidence (m7.3.9b, VNODE-683)

The frozen evidence of the preview run of the 3.9b header replay
(`vibe.tools.oracle.praos_header_replay`). The replay directory itself (the
ImmutableDB chunks and the db-analyser ledger snapshots, about 3.5 GB) is not in
the repository; `VIBE_PREVIEW_HEADER_REPLAY` names it for the env-gated test.

| File | Written by | Content |
|---|---|---|
| `summary.json` | `python -m vibe.tools.oracle.praos_header_replay_vectors --freeze-live` | header count, epochs, first and last header, rejections (0), each snapshot's slot, role and the SHA-256 of Haskell's and vibe's `HeaderState` bytes, the image IDs, run times |
| `header_state_<slot>.cbor` | `db-analyser --store-ledger` of cardano-node 11.2.4 (`vibe-devnet-init:11.2.4`) | the `HeaderState` (`[WithOrigin AnnTip, ChainDepState telescope]`) cut from the snapshot's `state` file by byte slicing; nothing decoded or re-encoded |
| `views.oracle.json` | the pinned ledger oracle (e4) | `protocolLedgerView` of each header's epoch snapshot ticked to the header's slot, for every header: run-length rows (`slots`) and each distinct `PoolDistr` once |
| `replay.meta.json` | hand (EVID-4); `--freeze-live` leaves it alone | the provenance record of this directory: the `vibe-devnet-init:11.2.4` image ID (pinned in `infra/devnet/README.md`) and its haskell-oracle base, the e4 ledger oracle's image ID, and the regeneration commands |

The run starts from the snapshot at the first block of epoch 1036
(slot 89,510,405) and ends at the ImmutableDB tip (slot 89,771,093). The
snapshots at 89,735,034, 89,743,744 and 89,771,093 share their slot with
M7.3.3's preview `PraosState` fixtures (`packages/vibe-cardano/tests/fixtures/praos/preview`);
their `PraosState` is byte-identical to those fixtures.

Regenerate with the recipe in the docstring of
`vibe.tools.oracle.praos_header_replay`.
