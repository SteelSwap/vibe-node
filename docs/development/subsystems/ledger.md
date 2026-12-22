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
    UTxOState --> UTxO : utxos_utxo
    UTxOState --> ConwayInstantStake : utxos_instant_stake
    UTxO --> CompactTxOut : TxIn to output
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

### Persistent maps (decision R3)

LedgerDB keeps the last k = 2160 ledger states. Haskell shares everything a block does
not touch because its `Map`s are persistent. A Python `dict` copied per block cannot do
that, so the large maps (UTxO, accounts, instant stake, DReps) are `immutables.Map`, a
C hash array mapped trie (MagicStack's `immutables`, MIT/Apache-2.0). A block's changes
go through one `mutate()` context and produce a new version that shares all untouched
nodes with the old one. The package has no CPython 3.14 wheel yet; it builds from the
sdist with the system C compiler (`uv sync` does this).

Benchmark (`tests/benchmark/test_bench_ledger_state_maps.py`, run directly; preprod
scale: 1,000,000 UTxO entries as `TxIn` → MemPack `CompactTxOut`, 40 spends and 40
creations per block, k = 2160 retained versions; memory from `tracemalloc`):

| | per block | k = 2160 versions |
|---|---|---|
| `immutables.Map` | 4.1 ms, about 73 KiB new nodes and outputs | **158 MiB** above the 58 MiB base map |
| `dict` copied per block | 42.7 ms, 40 MiB per copy | 86,424 MiB (extrapolated from 3 copies) |

One UTxO entry costs about 311 bytes: the `TxIn` (113), the `CompactTxOut` and its
bytes (140) and the trie (58). The RSS gate against the Haskell node (k = 2160,
InMemory backend) is checked during the C2 soak (rework plan §5).

## Library Recommendations
*To be populated during Phase 1 analysis (M1.8)*

## Test Strategy
*To be populated during Phase 1 analysis (M1.8)*

## Phase Assignment
**Implementation Phase:** 3–5
