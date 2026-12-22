# Ledger Rules

## Overview
UTxO transition rules, delegation, governance, protocol parameters, epoch boundaries. Spans all eras from Byron through Conway. The ledger is *stateless* — a pure function from (state, block) → state.

## Governing Specs
| Spec Source | Key Sections |
|-------------|-------------|
| cardano-ledger formal specs per era, formal-ledger-specs (Agda) | See [specs index](../../specs/index.md) |

## Haskell Package Structure
cardano-ledger with eras/byron (1,679 functions), eras/shelley (1,463), eras/alonzo (486), eras/conway (126). libs/small-steps (83 — STS framework), libs/cardano-ledger-core (625). Key namespaces: `Shelley.Spec.Ledger`, `Cardano.Ledger`.

## Module Decomposition
- STS framework (small-steps)
- UTxO rules per era
- Delegation and stake pools
- Protocol parameter updates
- Epoch boundary processing (rewards)
- Governance (Conway)

## State and epoch contracts

The M7 rework splits the ledger state into contract modules that mirror the Haskell
modules one-to-one (module m7.4.0b). Each holds the frozen records, with fields in the
Haskell order (also the CBOR order of the ledger-state snapshot, except `LedgerState`,
which encodes its cert state first), plus stubs that name the module that implements
them. A golden test
(`packages/vibe-cardano/tests/ledger/test_state_contract_layout.py`) parses the vendored
Haskell source and checks every record's field names and order, every sum type's
constructor order and every cited line range.

| Haskell module | Python contract (`vibe.cardano.ledger.…`) | Main types |
|---|---|---|
| `Cardano.Ledger.Shelley.LedgerState` (`.Types`) | `eras.shelley.ledger_state` | `NewEpochState`, `EpochState`, `LedgerState`, `UTxOState` |
| `Cardano.Ledger.State.{ChainAccount,UTxO,Stake,PoolDistr,SnapShots}` | `core.state.{chain_account,utxo,stake,pool_distr,snapshots}` | `ChainAccountState`, `UTxO`, `PoolDistr`, `SnapShots` (mark/set/go) |
| `Cardano.Ledger.State.{Account,CertState,StakePool,Governance,LeiosCommittee}` | `core.state.{account,cert_state,stake_pool,governance,leios_committee}` | `DState`, `PState`, `StakePoolState`, `FuturePParams` |
| `Cardano.Ledger.Conway.Governance` | `eras.conway.governance.state` | `ConwayGovState`, `Committee`, `DefaultVote` |
| `Cardano.Ledger.Conway.Governance.Proposals` | `eras.conway.governance.proposals` | `Proposals`, `GovActionState`, `GovRelation` |
| `Cardano.Ledger.Conway.Governance.Internal` | `eras.conway.governance.enact` | `EnactState`, `RatifyState`, `RatifyEnv` |
| `Cardano.Ledger.{Shelley,Conway}.Transition` | `eras.{shelley,conway}.transition` | `ConwayTransitionConfig`, `inject_into_test_state` |
| `Cardano.Ledger.Shelley.API.Forecast` | `eras.shelley.api.forecast` | `Forecast`, `future_forecast` (TICKF) |
| `Cardano.Ledger.Api.State.Query` | `api.state_query` | the `query_*` functions behind local state query |

```mermaid
classDiagram
    NewEpochState --> EpochState : nes_es
    NewEpochState --> PoolDistr : nes_pd
    EpochState --> ChainAccountState : es_chain_account_state
    EpochState --> LedgerState : es_l_state
    EpochState --> SnapShots : es_snapshots
    LedgerState --> UTxOState : ls_utxo_state
    LedgerState --> CertState : ls_cert_state
    UTxOState --> UTxO : utxos_utxo
    UTxOState --> ConwayGovState : utxos_gov_state
    ConwayGovState --> Proposals : cgs_proposals
    ConwayGovState --> FuturePParams : cgs_future_pparams
    Proposals --> GovActionState : p_props
    SnapShots --> PoolDistr : ss_stake_mark_pool_distr
    class NewEpochState {
        nes_el epoch
        nes_bprev / nes_bcur blocks made
        nes_ru reward update
    }
```

### Conway governance state (m7.4.3)

The governance records inside `UTxOState` are filled and serialise exactly as
cardano-ledger 1.24 does:

- **`Proposals`** (`Cardano.Ledger.Conway.Governance.Proposals`): the action states in
  proposal order (Haskell's `OMap`, a Python insertion-ordered mapping; that order is
  the ratification order) plus four proposal trees, one per purpose (parameter
  change, hard fork, committee, constitution). Each tree is a root (`PRoot`: the last
  enacted action and its children) and a graph of the pending nodes (`PGraph` of
  `PEdges`). Only the roots and the ordered actions are serialised; `mkProposals`
  rebuilds the trees on decode and fails if an action names a parent that is not in
  its tree. Inside `ConwayGovState`, a repeated action id is dropped silently
  (`OMap.|>`); the standalone decoder rejects it.
- **`EnactState`**, **`RatifyState`**, **`Committee`**, **`FuturePParams`**, and the
  DRep pulser state in its completed form (`DRComplete`: `PulsingSnapshot` plus
  `RatifyState`). Haskell never writes a running pulser: it finishes it first.
- **Ratification order**: `action_priority`/`reorder_actions` (a stable sort:
  no confidence, update committee, new constitution, hard fork, parameter change,
  treasury withdrawals, info).

```mermaid
flowchart TB
  GS["ConwayGovState"] --> P["Proposals"]
  GS --> CM["Committee (StrictMaybe)"]
  GS --> FP["FuturePParams"]
  GS --> DP["DRComplete"]
  DP --> PS["PulsingSnapshot"]
  DP --> RS["RatifyState"]
  RS --> ES["EnactState"]
  P --> OM["OMap GovActionId GovActionState<br/>(serialised, in order)"]
  P --> R["GovRelation PRoot<br/>(roots serialised)"]
  P --> G["GovRelation PGraph<br/>(rebuilt by mkProposals)"]
```

The leaves these records hold belong to other modules: credentials (m7.1.4), the
procedure wire types (m7.1.9), protocol parameters (m7.4.2) and `DRepState`
(m7.1.0b). The governance codecs reach them through one module,
`eras/conway/governance/_wire.py`, which calls the owner's codec where a contract
declares one and otherwise ports the Haskell instance (the wire-type encoders, and
the `KeyHash`/`SafeHash`/`GovActionId`/`Vote`/`Anchor`/`Constitution`/`DRep`
decoders). Until the owners land, the golden tests check these records with the
three missing leaves read by test stand-ins, and the fully typed round trips are
strict-xfail entries in `tests/conformance/divergences/ledger-state.toml`.

## Protocol parameters (Conway)

`vibe.cardano.ledger.eras.conway.pparams` (module m7.4.2) is the single Conway
protocol-parameter type, ported from `Cardano.Ledger.Conway.PParams`. Haskell's
higher-kinded `ConwayPParams f era` becomes two classes: `ConwayPParams` (`f = Identity`,
all 31 fields) and `PParamsUpdate` (`f = StrictMaybe`, 30 optional fields, no
`protocolVersion`). One table, `ERA_PPARAMS`, ports `eraPParams` and drives every codec:

| Codec | Shape | Haskell |
|---|---|---|
| `PParams` CBOR | 31-element array in `eraPParams` order | `Core/PParams.hs:204-219` |
| `PParamsUpdate` CBOR | map from update tag (0-11, 16-33) to value, ascending; duplicate or unknown keys fail | `Core/PParams.hs:250-300` |
| JSON | `ppName` keys in `eraPParams` order (`pairs`); nested objects sorted; numbers spelled as aeson spells a `Scientific` | `Core/PParams.hs:191-202, 313-323, 763-773` |
| `costModels` | raw `Map Word8 [Int64]`, lenient from PV 9; evaluation contexts are S5's (m7.5.8) | `Plutus/CostModels.hs:383-389, 548-564` |

The module also carries the `THKD` parameter groups (`PPGroups`, `DRepGroup`,
`StakePoolGroup`, `modified_pp_groups`), the voting-threshold records, `emptyConwayPParams`,
`conwayApplyPPUpdates` and `ppuWellFormed` (non-zero sizes and deposits; `coinsPerUTxOByte`
only outside the PV 9 bootstrap phase; non-empty; `nOpt /= 0` from PV 11). `ExUnits`,
`OrdExUnits` and `Prices` live in `core.plutus.ex_units`, and `EpochInterval` in
`core.base_types`. Below protocol version 12, `ExUnits` and `Prices` decode with the `RecD`
coder, which checks the list length before reading the fields, so an indefinite-length
encoding is rejected (the 11.2.4 ledger oracle agrees); records decoded with
`decodeRecordNamed`, such as the voting thresholds, accept it. The decoded `queryCurrentPParams`/`queryFuturePParams` goldens re-encode
byte for byte at PV 9-11, and their JSON matches Haskell's golden text exactly.

```mermaid
flowchart LR
    T[ERA_PPARAMS<br/>eraPParams] --> C[CBOR array / tag map]
    T --> J[JSON pairs]
    T --> G[PP_GROUPS<br/>THKD groups]
    U[PParamsUpdate] -->|apply_pp_update| P[ConwayPParams]
    U -->|pp_u_well_formed pv| W{GOV: MalformedProposal?}
    U -->|modified_pp_groups| R[ratification thresholds]
```

## Ledger state: `NewEpochState` (m7.4.4)

Module m7.4.4 fills the state contracts above with the full ledger state and its CBOR.
The state is the Haskell instance chain, era by era: `NewEpochState` → `EpochState` →
`LedgerState` (cert state first) → `UTxOState`, plus `SnapShots`, `NonMyopic`,
`PoolDistr` and `BlocksMade`. Conway is encoded at its lowest protocol version (9),
Shelley at 2 (`toEraCBOR`, `eraProtVerLow`).

```mermaid
classDiagram
    NewEpochState --> EpochState : nes_es
    NewEpochState --> PoolDistr : nes_pd
    NewEpochState --> BlocksMade : nes_bprev, nes_bcur
    EpochState --> ChainAccountState : es_chain_account_state
    EpochState --> LedgerState : es_l_state
    EpochState --> SnapShots : es_snapshots
    EpochState --> NonMyopic : es_non_myopic
    LedgerState --> ConwayCertState : ls_cert_state
    LedgerState --> UTxOState : ls_utxo_state
    ConwayCertState --> VState : conway_cert_v_state
    ConwayCertState --> PState : conway_cert_p_state
    ConwayCertState --> DState : conway_cert_d_state
    DState --> ConwayAccounts : ds_accounts
    VState --> DRepState : vs_dreps
    PState --> StakePoolState : ps_stake_pools
    UTxOState --> UTxO : utxos_utxo (EMPTY_UTXO in memory)
    UTxOState --> ConwayInstantStake : utxos_instant_stake
    UTxOTables --> CompactTxOut : TxIn to output (LedgerDB table)
    SnapShots --> MarkSnapShot
    SnapShots --> SetSnapShot
    SnapShots --> GoSnapShot
    SetSnapShot --> LeiosCommittee : ss_leios_committee
    class NewEpochState {
        nes_el epoch
        nes_ru reward update (m7.4.15)
    }
    class UTxOState {
        utxos_deposited / utxos_fees / utxos_donation
        utxos_gov_state (m7.4.3)
    }
    class CompactTxOut {
        packed : MemPack bytes
        coin() / compact_addr() / staking_credential()
    }
```

| Piece | Python | Haskell |
|---|---|---|
| Records and CBOR of the core state | `ledger.core.state_codec` | `Cardano.Ledger.State.*` (`CertState`, `StakePool`, `SnapShots`, `PoolDistr`, `Stake`, `ChainAccount`) |
| Conway accounts, instant stake, `VState`, `DRepState`, cert state | `ledger.eras.conway.state` | `Cardano.Ledger.Conway.State.*`, `Cardano.Ledger.DRep` |
| Shelley-to-Babbage accounts (with pointers), instant stake, cert state | `ledger.eras.shelley.state` | `Cardano.Ledger.Shelley.State.*` |
| `NonMyopic`, `Likelihood` (types and CBOR) | `ledger.eras.shelley.pool_rank` | `Cardano.Ledger.Shelley.PoolRank` |
| `NewEpochState` … `UTxOState` CBOR, per era | `ledger.eras.shelley.ledger_state_codec` | `Cardano.Ledger.Shelley.LedgerState.Types` |
| UTxO table interface, `stow`/`unstow` | `consensus.ledger.tables` | `LedgerTablesHandle` `read`/`readRange`/`tablesSize`; `CanStowLedgerTables` and its Shelley instance |
| `StateMap` interface for the large maps | `ledger.core.state.state_map` | `Data.Map.Strict.Map` (the representation) |
| In-state `TxOut` (MemPack), `mk_tx_out` | `ledger.core.tx_out`, `ledger.core.mempack` | `BabbageTxOut`/`AlonzoTxOut`/`ShelleyTxOut` `MemPack`, `mkTxOut`; `Data.MemPack` |
| Query results built from these types | `ledger.api.query_codec` | `Cardano.Ledger.Api.State.Query` |

The UTxO holds each output as its MemPack bytes (`CompactTxOut`), the form Haskell keeps
in `UTxOState` and in the LedgerDB tables. `mk_tx_out` chooses the compact constructor
as `mkTxOut` does: an ada-only output to a base address with no datum or a datum hash
becomes `TxOut_AddrHash28_AdaOnly[_DataHash32]`, anything else keeps its address bytes.
Decoding validates exactly what the era's `unpackM` validates (unknown tags, `VarLen`
overflow, short or leftover bytes, a native reference script that does not decode).

Two fields are kept as one undecoded CBOR term until their owners land: the governance
state (m7.4.3, with m7.4.2's protocol parameters) and `nesRu`'s reward pulser (m7.4.15).
Re-encoding writes the bytes back. A CBOR-form `TxOut` inside `UTxOState` (snapshots
written before MemPack) waits for m7.1.8's wire decoder (strict-xfail, finding CDB-16).

**Verification.** `packages/vibe-cardano/tests/ledger/test_ledger_state_golden.py`
decodes and re-encodes, byte for byte, the consensus disk goldens
`LedgerState_{Shelley,Allegra,Mary,Alonzo,Babbage,Conway}`, `ExtLedgerState_Conway` and
`shelley/disk/LedgerState`, and the cardano-ledger-api query goldens
`queryChainAccountState`, `queryAccountsDeposits`, `queryPoolState`,
`queryPoolParameters`, `queryStakeSnapshots`, `queryDRepState` and
`queryStakePoolDelegsAndRewards`, and cardano-ledger-binary's `LeiosCommitteePV12`/`PV13`.
The golden's output is rebuilt with `mk_tx_out` from the Haskell example's address and
value and matches the Haskell MemPack bytes (at the Shelley era too, where an ada-only
base-address output stays `TxOutCompact`).

The MemPack `TxOut` codec and `mk_tx_out` were also checked against every entry of a
preview LedgerDB `tables` file written by a Haskell node (2,811,789 outputs, all six
constructors, inline datums, native and Plutus V1-V3 reference scripts): each one
unpacks and re-packs to the same bytes and is rebuilt byte for byte by `mk_tx_out`.
One vector per shape is frozen in `packages/vibe-cardano/tests/ledger/golden/tx_out_mempack_preview.json`.
`test_instant_stake.py` transcribes Haskell's `InstantStakeIncludesRewards` property.

### Where the state lives (decisions A2 and A3)

**The UTxO is a table, not part of the state (A2).** Haskell's LedgerDB V2 keeps, for
each retained state, the ledger state with *empty* tables plus a handle on the tables
(`StateRef`, vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:140-164).
For Shelley-based eras the table is the UTxO: `unstowLedgerTables` sets `utxosUtxo` to
`mempty` and moves the map into the table, `stowLedgerTables` puts it back
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Ledger.hs:424-456,
via `slUtxoL` :494-501). vibe does the same:

- the in-memory `NewEpochState` carries `EMPTY_UTXO`;
- `UTxOTables` (`consensus.ledger.tables`) is the narrow read interface: `read` (a batch of
  point lookups by `TxIn`), `read_range` (entries after a key, in `TxIn` order) and
  `tables_size`, which are `LedgerTablesHandle`'s `read`/`readRange`/`tablesSize`
  without the era argument (LedgerSeq.hs:107-136). S6's memory-mapped Arrow store (A1)
  implements it; `InMemoryUTxOTables` is the only implementation here, for tests;
- decoding is Haskell's `DecCBOR`: whatever UTxO the bytes hold comes back in the state
  (a golden's single entry; the empty map of a V2 snapshot's `state` file), and
  `unstow_ledger_tables` moves it into a table;
- `encode_new_epoch_state(nes, era, tables)` streams the table into the `utxosUtxo` field
  in `TxIn` order (`Enc.map_ascending`, header from `tables_size`), giving the bytes of
  the stowed state without building it. Without `tables` it writes the state's own,
  empty, UTxO: the `EmptyMK` state a V2 snapshot stores;
- the table must hand its entries over in Haskell's `Ord TxIn` (transaction id, then the
  index as a number), and `iter_tables` fails on the first key out of order. Haskell's
  `readRange` lets a backend's storage order differ (LedgerSeq.hs:116-120) because it
  rebuilds a `Map`; vibe streams straight into the bytes. The trap for S6: the MemPack
  key stores the index little-endian, so a table sorted by packed key bytes puts index
  256 before index 1.

Every consensus disk golden is checked both ways: decoded and re-encoded directly, and
unstowed, re-encoded from the table, byte for byte (`test_ledger_state_golden.py`;
`test_state_maps.py` checks tables of 0 to 80 entries, across the 23-entry switch to
indefinite-length maps). A real 11.2.4 LedgerDB V2 snapshot of the Conway devnet (the
m7.0.10 ledger vectors) confirms the split from the Haskell side: its `state` file's
`NewEpochState` has an empty UTxO and re-encodes byte for byte; its `tables` file
(`valuesMKEncoder`, Tables.hs:276-282) is exactly what the streaming table encoder
writes; and the oracle's stowed state at the next slot re-encodes byte for byte from its
unstowed table.

**The large credential maps sit behind `StateMap` (A3 preparation).** The accounts
(`ConwayAccounts.ca_states`, whose entries carry each account's pool and DRep
delegation; Shelley's `sa_states` and pointer map `sa_ptrs`), the instant stake (`cis_credential_stake`; Shelley's two maps) and
the DReps (`VState.vs_dreps`, each with its delegator set) are `StateMap`s
(`ledger.core.state.state_map`): a `collections.abc.MutableMapping` plus `ordered_items`
(a scan in Haskell `Ord`, used by the encoder and the epoch boundary), `apply_delta`
(one batch of inserts and deletes) and `copy`. Records wrap any `Mapping` they are given
in the in-memory default, `InMemoryStateMap` (a `dict` that knows its key order). The
record classes, their field names and their CBOR do not change when a store is dropped
in. Haskell-style pure updates (`add_account_state`, `unregister_account`,
`add_instant_stake`) return a new record: one `copy` of the map (the store's next
version) and one `apply_delta`, so batches go through one delta
(`ConwayAccounts.with_delta`, `ConwayInstantStake.instant_stake_delta`, and
`add_to_balance_accounts` builds one delta for all rewards). In memory a `copy` of the
1.3 M-account map takes about 5 ms on the benchmark machine, where the HAMT's update was
O(log n): fine for tests and goldens, too slow for per-transaction rule updates, so
cheap versions are part of what the store has to provide.

The interface was checked against a throwaway `sqlite3`-backed `StateMap` (kept outside
the repository and deleted; an interface test, not a store choice): with every
`StateMap` the decoders build replaced by it, the ledger, ledger-property and unit
suites, every consensus golden included, pass unchanged. Two things a real store will
want that the interface leaves to it: the decoders still build each map as a `dict`
before handing it over (a store would take a stream of entries), and `copy` must be
cheap. The stake distribution
computed at the epoch boundary (`ActiveStake`, the mark/set/go `SnapShot`s, `PoolDistr`)
is not a `StateMap`: it stays an ordinary in-memory value. The small maps (pools, VRF key
hashes, retirements, genesis delegations, committee) are plain mappings.

Which disk store backs the `StateMap`s (VNODE-18) is Elder's decision, pending a
benchmark; nothing here chooses one. `immutables` (the C HAMT the first version of this
module used) is gone: the in-memory default does not share structure between versions,
so keeping k = 2160 versions is the job of the UTxO table (diffs for the last k states,
A1) and of the chosen store.

**Memory.** `tests/benchmark/test_bench_ledger_state_rss.py`, run directly, builds each
component of a synthetic mainnet-scale Conway state in a fresh process through the
node's record classes and reports the growth of the process footprint (macOS
`phys_footprint`, which counts compressed pages; `VmRSS` on Linux). The state: 1.3 M
registered credentials (10 % scripts, shared objects as the decoder interns them), 3,000
pools, 1,000 DReps, 95 % of accounts delegated to a pool and 60 % to a DRep, 1.2 M
instant-stake entries. Before = commit 7105d80 (`immutables.Map`, UTxO inside the state);
after = this change.

| Component | Entries | Before | After |
|---|---|---|---|
| Accounts (`ConwayAccounts`) | 1,300,000 | 259.1 MiB | 257.0 MiB |
| Instant stake | 1,200,000 | 184.5 MiB | 188.2 MiB |
| DReps with delegator sets | 1,000 (780 k delegators) | 45.5 MiB | 45.4 MiB |
| Pool delegator sets (`sps_delegators`, unchanged) | 3,000 (1.235 M delegators) | 96.4 MiB | 94.6 MiB |
| UTxO inside `NewEpochState` | 2,000,000 | 652.8 MiB | 0 |
| UTxO inside `NewEpochState` | 4,000,000 | 1,257.4 MiB | 0 |

The UTxO cost about 317 bytes per entry inside the state (the slope from 2 M to 4 M);
at mainnet's size (on the order of 10 M entries) that is about 3 GiB that no longer sits
in the in-memory state. It moves to S6's memory-mapped table, whose cost S6 measures.
For reference, the same 2 M entries in the test-only `InMemoryUTxOTables` (a `dict`) take
710.6 MiB. For one version, a `dict` and the HAMT cost the same (the first four rows):
dropping `immutables` neither saves nor costs resident memory. The `StateMap`s
(accounts, instant stake, DReps: about 490 MiB here) and the shared credential objects
(about 145 MiB) are what the A3 store can take out of RAM. The pools' delegator sets
(95 MiB) live inside the pool map, which A3 counts as small; whether they move too is
an open question for the store decision.

## Library Recommendations
*To be populated during Phase 1 analysis (M1.8)*

## Test Strategy
*To be populated during Phase 1 analysis (M1.8)*

## Phase Assignment
**Implementation Phase:** 3–5
