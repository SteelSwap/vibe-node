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

## Library Recommendations
*To be populated during Phase 1 analysis (M1.8)*

## Test Strategy
*To be populated during Phase 1 analysis (M1.8)*

## Phase Assignment
**Implementation Phase:** 3–5
