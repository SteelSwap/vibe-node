# 2026-12-26 — Every Shelley-era query result is Haskell's (M7.8.13b, VNODE-556)

**Previous entry:** [2026-12-26 — A Haskell database opens in place](2026-12-26-m7-6-4c-cardano-snapshot-codec.md)

## The problem

A LocalStateQuery result has no tag of its own: the decoder must already know which query it
answers, and Haskell picks the codec per `BlockQuery` constructor (`encodeShelleyResult`,
`Shelley/Ledger/Query.hs:891-981`). Part a (m7.8.13a) ported the dispatcher and the nine queries the
`Result_*` goldens cover: eight of the 37 constructors, as `GetLedgerPeerSnapshot` counts once per
peer kind. The other 24 constructors, and the five Conway governance constructors m7.8.6c added,
raised `NotImplementedError`. So vibe could not read a single `cardano-cli query utxo`,
`query ledger-state` or `query gov-state` reply from a Haskell node, nor write one (N2C-06). The 24
`itGoldenToJSON` goldens of the cardano-ledger-api query results were strict xfails (EVID-5).

## What Haskell does

`blockQueryIsSupportedOnVersion` is `const True` and `ShelleyNodeToClientVersion15` is the only
version, so no result is version-gated. Three encoder kinds remain:

```mermaid
flowchart LR
  Q["BlockQuery constructor"] --> A["LC.toEraCBOR @era<br/>at eraProtVerLow"]
  Q --> B["plain toCBOR<br/>(version 0)"]
  Q --> C["Serialise"]
  A --> A1["UTxO · EpochState · NewEpochState<br/>pools · snapshots · gov state<br/>RewardProvenance · RewardInfoPools<br/>delegations and rewards · Conway governance (10)"]
  B --> B1["GetStakePools: tag 258 Set"]
  C --> C1["GetCBOR: tag 24 bytes<br/>DebugChainDepState: PraosState / TPraosState"]
```

The ten Conway governance constructors carry a `CG.ConwayEraGov era` constraint in the GADT, so
Haskell cannot even build one for an earlier era.

## What changed

- `consensus/shelley/query_result.py`: a case for every one of the 37 constructors; the
  `_later`/`_no_case` fallbacks are gone. A Conway-only constructor at an earlier era is a
  `TypeError` before any byte is read or written.
- `ledger/core/tx_out.py`: `enc_tx_out_cbor` writes the era's `EncCBOR (TxOut era)` from vibe's
  compact in-state form (Babbage's map and array forms, Alonzo's and Shelley's arrays, the Mary
  value), with `compact_multi_asset_from_rep`, Haskell's `from` for the compact multi-asset.
- `ledger/eras/shelley/ledger_state_codec.py`: `enc_utxo_cbor`, the era-indexed
  `enc_`/`dec_epoch_state` and `ERA_CODECS`.
- `ledger/eras/shelley/reward_provenance.py` (new) and `shelley/api/wallet.py`: `RewardProvenance`,
  `RewardProvenancePool`, `Desirability`, `RewardParams`, `RewardInfoPool` and their `Rec` codecs.
- `ledger/api/query_json.py` (new): the `ToJSON` of the 24 ledger-api query results, each traced to
  its instance, with aeson's `Generic` conventions (`tag`/`contents`, nullary sums as strings).

## Verification

Haskell-written bytes, decoded and re-encoded exactly:

- every element of the 21 Conway cardano-ledger-api `cbor/query*.cbor` goldens, through the N2C
  codec at Conway's `eraProtVerLow` (the goldens are written at 11; none of these codecs branches
  between 9 and 11);
- the `ChainDepState_<Era>` and `LedgerState_<Era>` consensus disk goldens of all six Shelley-based
  eras, and the bare Shelley ones: `DebugChainDepState`, `DebugNewEpochState`, `DebugEpochState`,
  `GetAccountState`, `GetGovState`;
- every output of the six `eras/<era>/impl/golden/tx.cbor` goldens, put in its compact form and
  written back by the new `TxOut` encoder;
- 22 frozen cardano-cli 11.2.4 replies now round-trip (their strict xfails are deleted), and the
  node's `GetCBOR` payloads are opened and decoded by the wrapped query: its 13 KB
  `DebugNewEpochState`, `DebugChainDepState`, `GetPoolState`, `GetStakeSnapshots`, `GetPoolDistr2`;
- the 24 Conway `itGoldenToJSON` goldens, printed from the sibling CBOR golden's values (their
  strict xfails are deleted).

Structure only, with no Haskell bytes in the repo: `GetRewardProvenance`, `GetRewardInfoPools`, the
compact `TxOut` tags 3 and 4 and the pre-Conway `GetFuturePParams`. Their expected bytes are
transcribed from the cited instances.

Still open: the `query-gov-state` reply carries a pulsing snapshot with registered DReps, and the
snapshot's `DRepState` codec is still m7.1.0b's stub. Allegra, Mary and Alonzo `UTxO` results with
CBOR outputs do not decode (M7.1.15). The era answers that would send these results are not wired,
so the server still fails closed on them.

N2C-06 stays open, and the module has no status file yet: the live N2C socket still runs the pre-M7
LocalStateQuery server (`network/local_statequery_protocol.py`), and the `test_lsq_session_through_vibe_server`
strict xfails still name m7.8.13. Both parts are library work; the module closes when the era answers
replace that server.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The first Haskell line numbers cited for `RewardProvenance` and the wallet records were off. | Re-read the `data`, `instance` and `deriving` lines and corrected every citation. |
| `MemberStatus` printed as `ACTIVE`: vibe's enum names are Python's, not the constructors'. | An explicit constructor-name table, as aeson's `Generic` prints it. |
| `Url` and `DnsName` printed as their Python `repr`. | Print their text, as the `deriving newtype ToJSON` instances do. |
| The tx goldens never use the compact tags 3 and 4. | A structure test transcribed from `encodeTxOut`, labelled as such, and a gap entry. |
| The frozen `query-gov-state` reply fails in the pulser's `DRepState` stub, outside this module. | Not fixed here: the entry is re-owned to m7.1.0b with the real cause. |
| Review: the pair in `GetRewardInfoPools` was read with `decodeRecordNamed`, which also takes an indefinite array. | `decodeTuple 2` as Haskell has it (`DecCBOR.hs:297-309`): `decodeListLenOf 2` below version 12, with a test. |
| Review: the `RecD` length checks and `nOpt`'s `Word16` bound had no test that would fail without them. | Wrong-length arrays with every field present (asserting "Record RecD"), a `Word16` overflow both ways, and the canonical NaN. |
| Review: a status file marked the whole module merged and closed N2C-06. | Removed; see above. |
