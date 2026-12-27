# 2026-12-26 — A Haskell database opens in place (M7.6.4c, VNODE-730)

**Previous entry:** [2026-12-25 — M7.8.15a: the forge's leadership step](2026-12-25-m7-8-15a-forge-leadership.md)

## The problem

The LedgerDB's snapshot container (6.4a) and `initialize` (6.4b) were generic over a
`SnapshotCodec`, but no Cardano codec existed. `initialize` had only run on the test-only
`TestBlock` codec, and `load_snapshot` on Cardano files only with the *opaque* codec, which
checks the CBOR shape and nothing else. With it, a snapshot whose ledger fields or MemPack
bytes Haskell refuses to read loads. Haskell answers `ReadSnapshotFailed`, deletes the
snapshot if it is temporary and tries the next one. A node that restores such a state
instead validates every later block against a ledger Haskell never had: a verdict risk after
any restart (CDB-16, RUN-3, EVID-13).

## What Haskell does

`snapshotManager` takes the codecs from `configCodec` (`V2/InMemory.hs:173-190`). For a
Cardano block they are `decodeDiskExtLedgerState` for the `state` file and the Cardano
`SerializeTablesWithHint` instance for the `tables` file (`Cardano/Ledger.hs:187-255`): the
current era's map at its `eraProtVerLow`, with `BigEndianTxIn` keys and `TxOut` values read
by `decShareCBOR`. `ChainDB.Impl.openDBInternal` opens the LedgerDB with the ImmutableDB's
`streamAPI` and its tip as the replay goal (`ChainDB/Impl.hs:160-205`).

## What changed

```mermaid
flowchart LR
    S["3.14a: typed ExtLedgerState<br/>disk codec"] --> C["cardano_snapshot_codec()"]
    T["4.19: Cardano tables codec,<br/>split into map-only<br/>read/encode_tables_with_hint"] --> C
    C --> L["load_snapshot / take_snapshot<br/>(6.4a)"]
    L --> I["initialize / open_db<br/>(6.4b)"]
```

- `consensus/ledger/snapshot.py` `cardano_snapshot_codec()` assembles the existing typed
  `state` codec, the Cardano header hash (`OneEraHash`), `getTip` and the tables codec.
- `consensus/shelley/snapshot_codec.py` gains `read_tables_with_hint` and
  `encode_tables_with_hint`, the map without `valuesMK`'s 1-list. The whole-file
  `decode_snapshot_tables` / `encode_snapshot_tables` are now thin wrappers kept for the
  oracle vector tools.
- `testing/ledger_snapshot_cases.py` builds ledger-level damage (L1-L11) by walking the CBOR,
  always well-formed, with `meta`'s checksum recomputed.

## Verification

All evidence is Haskell-written, and every new test fails on the base, where the codec does
not exist.

- The ten db-analyser 11.2.4 snapshots in the repo load through `load_snapshot` and are
  written back by `take_snapshot` byte for byte, all three files.
- L1-L10 (a 33-byte key, a `TxOut` tag 6, a repeated key, a short `PraosState`, a short
  `AnnTip`, a 3-field `PerasState`, a 4-field `ExtLedgerState`, a 6-field `NewEpochState`,
  an indefinite map, keys out of order): the expectations were transcribed from the Haskell
  decoders, and the pinned ledger oracle (`vibe-node/ledger-oracle:11.2.4`, image
  `04ad95cf9927`) gave the same answer for all ten. The 72 container cases also run with the
  Cardano codec, and all agree with the oracle (154 oracle tests in total).
- Opaque contrast: with the opaque codec, L1, L2, L4, L5, L6 and L8 load, where Haskell
  refuses them.
- The db-synthesizer devnet database (`immutable/` with 109 Conway blocks, and the four
  db-analyser snapshots moved to `ledger/`) opens in place through `open_db`. With every
  snapshot present it starts from `1812_db-analyser` and replays nothing. With the newer
  ones removed it replays from 1293, 671 or 0 across three epoch boundaries and ends in the
  header state and ledger tip of Haskell's `1812_db-analyser/state`. A permanent snapshot
  beyond a truncated ImmutableDB is kept, a temporary one is deleted before its trace, a
  damaged temporary `1812` is deleted and the next snapshot used, and `takeSnapshotNOW`
  after the open writes `1812_db-analyser`'s three files exactly.

Still pending, on the devnet after 6.9: opening a stopped 11.2.4 node's `db/` in place
(its temporary snapshots) and restarting a Haskell node on a `ledger/` vibe wrote. A fresh
preview Mithril snapshot through `open_db` is an opt-in local run.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The survey expected the opaque codec to load the `state`-level damage cases. Changing a list header without adding or dropping an item made the CBOR itself malformed, so the opaque codec failed too and there was no contrast. | Each state case drops or adds a whole field together with its header, so the bytes stay well-formed and only a ledger decoder can refuse them. |
| A CBOR `TxOut` in the tables (L11) loads in Haskell (`decShareCBOR`) but stops vibe with `NotImplementedError`. | Not fixed here: the CBOR `TxOut` decoder belongs to m7.1.8. Recorded as a strict xfail and a gap entry. 11.2.4 writes MemPack only. |
