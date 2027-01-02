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
- **The DRep pulser** (M7.4.16, `governance/drep_pulser.py`, Haskell
  `Cardano.Ledger.Conway.Governance.DRepPulser`): `DRepPulser` with Haskell's fields,
  `computeDRepDistr` (balance + instant stake + proposal deposits per account,
  registered DReps only, `Word64` sums; deposits also credited to the delegatee pool in
  `psPoolDistr`), the pulse size `floor (max 1 (accounts / 4k))`, `pulse`/`done`/
  `complete`, `finishDRepPulser` (the snapshot, then RATIFY over the finished
  distributions: every pulser carries `rules.ratify.ratify_transition`, M7.4.16b) and
  `setFreshDRepPulsingState`'s inputs. Over the store,
  the boundary accounts are frozen into the `drep_pulser` group and each pulse reads
  its chunk by key (`snapshots.drep_pulser_page`). `GetDRepStakeDistr`,
  `GetRegisteredDRepStakeDistr` and `GetSPOStakeDistr` read the finished snapshot
  (`ledger/api/state_query.py`). Evidence: the 11.2.4 oracle's `DRComplete` after a
  tick across an epoch boundary, matched byte for byte at every pulse count
  (`tests/conformance/test_ledger_drep_pulser_vectors.py`), and the ledger-api goldens.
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
(m7.1.0b; until it lands, the `DRepState` leaf delegates to the voting state's port in
`eras/conway/state/vstate.py`, M7.4.23a). The governance codecs reach them through one module,
`eras/conway/governance/_wire.py`, which calls the owner's codec where a contract
declares one and otherwise ports the Haskell instance (the wire-type encoders, and
the `KeyHash`/`SafeHash`/`GovActionId`/`Vote`/`Anchor`/`Constitution`/`DRep`
decoders). Every leaf now decodes for real: credentials (m7.1.4), the procedure wire
types (m7.1.9) and `DRepState` (through vstate's port, M7.4.23a), so a real snapshot's
gov state round-trips fully typed. **Verified (wave V):** `test_gov_state_goldens.py::test_golden_roundtrip`
decodes the five cardano-ledger-api query goldens (`queryProposals`, `queryGovState`,
`queryRatifyState`, `queryConstitution`, `queryConstitutionHash`) and the consensus
`LedgerState_Conway` disk golden fully typed with vibe's own decoders and re-encodes
them to Haskell's bytes; the stand-in structure round trip is kept as a second level.
Haskell's Proposals and GovActionReorderSpec properties are ported in `test_proposals.py`.

**The store-held typed view (wave X, the held row; finding EPOCH-10).** The
`NewEpochState` codec holds a Conway gov state in one of two forms: the typed
`ConwayGovState` (the default since M7.4.3b) or, decoded into the state store, a
`StoredPulserGovState` (the completed pulser's `psDRepState` in a
`pulsing_snapshot` group, the rest of the record as bytes around it).
`StoredPulserGovState.typed()` (`governance.state.decode_conway_gov_state_around`) reads
those bytes with the decoders `decode_conway_gov_state` uses, in Haskell's order
(`decodeRecordNamedT "ConwayGovState" (const 7)`, `Governance.hs:350-358`; `RecD
DRComplete`, `RecD PulsingSnapshot`, `DRepPulser.hs:164-170, 482-486`), and puts the
store's map in `psDRepState`: nothing is copied out of the store.
`typed_conway_gov_state` gives the typed record of either form, and of a third that
only a caller builds (one undecoded term, `UndecodedGovState`). Every rule
and query that took only the typed record now reads the store-loaded state through it:
NEWEPOCH (and so EPOCH's `setFreshDRepPulsingState` and `fresh_drep_pulser`), TICKF,
TICK's `solidifyNextEpochPParams`, RUPD's `startStep` (`prevPParamsEpochStateL`), the
gov-state queries, `mkMempoolState`, `obligationGovState` and the snapshot codec's
typed hook (`with_typed_gov_state_nes`). Evidence (`test_stored_gov_state_view.py`):
the view re-encodes to Haskell's gov-state bytes on 108 frozen 11.2.4 states and equals
the in-memory decode field by field; one mutant per field family (proposals, committee,
constitution, current/previous parameters, future parameters, `psProposals`,
`psDRepDistr`, `psDRepState`, `psPoolDistr`, `RatifyState`) is killed; TICK on a
store-loaded pre-state gives Haskell's post `NewEpochState` byte for byte on all 28
tick, epoch-boundary and hard-fork cases; TICKF gives Haskell's forecast views; the
kernel's forecast past the tip now equals Haskell's frozen view
(`test_kernel_ledger_view_vectors.py`). The two era-generic seams (`startStep`,
`solidifyNextEpochPParams`) read an undecoded term as Conway's, as the parameter
accessors beside them already did; a pre-Conway undecoded gov state is not read there
(gap entry "the HFC reads Conway's next-epoch parameters by projection, and has no
pre-Conway `ShelleyGovState`" in `docs/specs/gaps/consensus.md`).

**The gov state typed at load (M7.4.3b, VNODE-777).** The codec decodes a Conway gov
state in place, on the file's decoder, as Haskell's `decShareCBOR` of `UTxOState` does
(`utxosGovState <- decShareCBOR is`, Shelley `LedgerState/Types.hs:268-284`): without a
store with `decode_conway_gov_state`, with one through `dec_gov_state_into_store`, which
now decodes every field with the same typed decoders (the `RatifyState` with `RecD
RatifyState`, Governance/Internal.hs:686-687) and keeps the store's layout. A malformed
gov state is refused at load, at its file offset, with Haskell's text: each set tag of
the 1349 devnet snapshot's gov state tagged 259 gives `DeserialiseFailure <tag offset +
3> "Expecteg tag 258 but got tag 259"` from both restores
(`test_sqlite_restore.py`; the text and offset are cborg's `allowTag`,
cardano-ledger-binary `Decoding/Decoder.hs:1338-1345`, which fails once the 3-byte tag
is consumed, and are observed from 11.2.4: the pinned e7 ledger oracle's `load_snapshot`
refuses all 52 set-tag mutants of two committed snapshots this way and loads both
controls, `vectors/ledger/set-tag-mutants`), and a seeded 1500-flip fuzz of the gov state gives both the
same answer in every case. Good snapshots still re-encode byte for byte (the ten
db-analyser snapshots, the 18 epoch-boundary states, the disk goldens). The vector
tools that splice the gov state's fields (`vibe.tools.oracle.gov_state_edit`) write the
same snapshots as before: 43 tool outputs are byte-identical to the pre-M7.4.3b tools'
and 17 committed Haskell `pre.nes.cbor` gov states equal the edited ones. A pre-Conway
gov state (Shelley to Babbage) is still one undecoded term, held to the pre-Conway
`ShelleyGovState` hook ([milestones](../milestones.md#s0s4)).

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

Against the card (VNODE-453), all from Haskell
(`packages/vibe-cardano/tests/ledger/eras/test_conway_pparams.py`): the Conway JSON goldens
`pparams.json` and `pparams-update.json` decode and re-encode to the same JSON value.
Haskell's `GoldenSpec` only decodes `pparams.json` (`goldenJsonPParamsSpec`,
Core/JSON.hs:70-76; the file is not in `eraPParams` order), but `pparams-update.json` is
Haskell's own output, compared text for text (`goldenJsonPParamsUpdateSpec`, :78-87:
`encodePretty` of a generated update, keys sorted). vibe's update, keys sorted, is that
text but for one number: aeson-pretty prints the coin 10124690807669371467, above
`maxBound :: Int64`, as `1.0124690807669371467e19`, vibe in digits as aeson's `encode`
does (same value; the wave V review's `test_pparams_update_json_golden_is_haskells_text`).
The key order of vibe's encoding is also checked against the JSON Haskell writes, the
`queryCurrentPParams` and `queryFuturePParams` goldens, text for text; their CBOR round-trips byte for byte; the
version gates of `ppuWellFormed` (PParams.hs:950-954) and the ten `testMalformedProposal`
cases plus "PPU cannot be empty" of the Conway Imp GovSpec (GovSpec.hs:182-236) are
transcribed. That makes the module verified.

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
        nes_ru reward update (m7.4.15a, pulser m7.4.15b)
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

A Conway governance state is decoded in place at load into m7.4.3's `ConwayGovState`
(M7.4.3b, below) and re-encoded with its encoder; a pre-Conway one (Shelley to Babbage)
is still kept as one undecoded CBOR term, written back as its bytes, until the
pre-Conway `ShelleyGovState` hook lands. `nesRu` is typed
(m7.4.15a, below). A CBOR-form `TxOut` inside `UTxOState` (snapshots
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

Against the card (VNODE-501) this makes the module verified: the consensus and
ledger-api goldens round-trip byte for byte, the MemPack bytes of the golden's output
are Haskell's (and every output of a Haskell-written preview `tables` file is), and the
memory benchmarks (our own measurement, at mainnet scale, above preprod's, with k = 2,160
versions of diffs resident) are under "Where the state lives" and "The account-map
store". The card leaves the RSS gate
itself to the C2 soak. The in-state reference script, language included, is read by
`CompactTxOut.reference_script` (MemPack tag 5, Alonzo/Scripts.hs:518-532), which
`getBabbageScriptsProvided` and the block's reference-script size use; the Haskell-checked
phase-2 cases that spend and mint through a reference script
(`packages/vibe-cardano/tests/plutus/ledger/test_phase2_haskell.py -k reference`) fail
when that accessor reports the wrong language.

### Ledger state encoding: the snapshot `state` and `tables` files (m7.4.19)

A cardano-node 11.2.4 LedgerDB snapshot, the one a Mithril snapshot ships, holds two
CBOR files. `vibe.cardano.consensus.shelley.snapshot_codec` decodes both into our types
and writes the same bytes back. It is the codec and the check only: the snapshot
directory, its `meta` file, the CRC and the restore order at boot are the LedgerDB's
(module 6.4, [storage](../../specs/gaps/storage.md)).

```mermaid
flowchart LR
    subgraph state["state file"]
        V["[1, …] encoding v1<br/>(encodeL)"] --> E["ExtLedgerState<br/>[ledger, headerState, perasState]"]
        E --> T["HFC telescope<br/>past bounds + current era"]
        T --> S["ShelleyLedgerState<br/>[2, [tip, NewEpochState, transition]]"]
        S --> N["NewEpochState<br/>(m7.4.4 codec, UTxO empty)"]
        E --> H["HeaderState<br/>[AnnTip, ChainDepState telescope]"]
    end
    subgraph tables["tables file"]
        M["[map]<br/>BigEndianTxIn → MemPack TxOut"]
    end
    N -. "era picks the TxOut codec<br/>(valuesMKDecoder hint)" .-> M
    M --> U["UTxOTables<br/>(LedgerDB table, A2)"]
```

| Part | Python | Haskell (ouroboros-consensus 88ae3dbc) |
|---|---|---|
| Encoding version: `[1, l]`, the old `[tip, chainLength, l]`, anything else fails | `snapshot_encoding_version`, `UnknownSnapshotEncodingVersion`, `InvalidSnapshotStart` | `encodeL`, `decodeLBackwardsCompatible` (Storage/LedgerDB/Snapshots.hs:461-512); `decodeVersionWithHook` (Util/Versioned.hs:134-162) |
| `ExtLedgerState`, 2 or 3 fields | `decode_snapshot_state`, `encode_snapshot_state` (a strip until 3.14) | `encodeExtLedgerState`, `decodeExtLedgerState` (Ledger/Extended.hs:411-505); `encodeHeaderState` (HeaderValidation.hs:728-750) |
| The telescope and `ShelleyLedgerState` | m7.3.12's `serialise_disk`, `consensus.shelley.ledger` | SerialiseDisk.hs; Shelley/Ledger/Ledger.hs:773-868 |
| `NewEpochState` | m7.4.4's `ledger_state_codec` | `Cardano.Ledger.Shelley.LedgerState.Types` |
| The `tables` file | `decode_snapshot_tables`, `encode_snapshot_tables` | `valuesMKEncoder`/`valuesMKDecoder` (Ledger/Tables.hs:276-292); Cardano `SerializeTablesWithHint` (Cardano/Ledger.hs:187-255) |
| Typed Conway `GovState` (`typed_gov=True`) | `with_typed_gov_state`, m7.4.3's `decode_conway_gov_state` | `DecCBOR (ConwayGovState era)` (Conway/Governance.hs:341-373) |

Five behaviours to know:

* **A version other than 1 fails loudly.** cardano-node 11.3 is expected to write
  snapshot encoding v2 (rework plan, risk R6). 11.2.4 rejects it with `UnknownVersion 2`;
  so do we, with a typed error, before anything else is read. We never guess at a layout we do not know.
* **A snapshot written before ledger-core 1.23 cannot be read.** The on-disk ledger
  state changed shape (among others `SnapShots`: mark, set and go with the Leios
  committee; cardano-ledger-core CHANGELOG, "requires replay"). The local preview
  snapshot, written before cardano-node 10.7, is rejected by 11.2.4 and by us at the
  same byte (m7.3.12's check); seeding needs a snapshot written by an 11.2.4 node, or a
  replay.
* **A table key is not the ledger's `MemPack TxIn`.** Consensus keys the table with
  `BigEndianTxIn` (ouroboros-consensus-cardano Shelley/Ledger/Ledger.hs:329-356): the
  index is written big-endian (`byteSwap16`) so that the packed keys sort as `Ord TxIn`.
  The ledger's `MemPack TxIn` (`tx_out.pack_tx_in`) is little-endian. Read with the
  ledger's layout, index 1 comes out as 256. The devnet tables only hold index 0, so the
  preview snapshot is what caught it.
* **The tables decoder is stricter than the state decoder.** Inside `UTxOState` a
  `TxIn` may be MemPack bytes or CBOR `[txid, ix]`; in the `tables` file only MemPack
  is accepted (`decodeMemPack`). A Byron tip has an empty map.
* **A Conway governance state is typed at load (M7.4.3b).** `ledger_state_codec`
  decodes it in place into m7.4.3's `ConwayGovState` and writes it back with its
  encoder; a pre-Conway one stays one undecoded term until the `ShelleyGovState` hook.
  `typed_gov=True` only matters for a store-held state (`StoredPulserGovState`, given
  its typed view); for an in-memory Conway state it changes nothing.
  Credentials (m7.1.4), proposal procedures (m7.1.9, `decode_proposal_procedure`
  and `decode_gov_action`) and, since M7.4.23a, the pulser snapshot's `DRepState`
  values (the `_wire` leaf delegates to the voting state's port, DRep.hs:178-199)
  decode, so a real snapshot's gov state decodes fully typed and round-trips with no
  stand-in. `mkProposals` reads each proposal's purpose from its
  `GovAction`, which m7.1.9 now decodes, so the `queryProposals` and `queryRatifyState`
  goldens decode and re-encode byte for byte.

Until module 3.14 replaces the `ExtLedgerState` strip, two positions accept any
well-formed CBOR term where 11.2.4 checks the structure: the `WithOrigin AnnTip` and the
`PerasState`. A snapshot that is malformed in one of those places loads here and fails
in Haskell. (The Conway governance state was a third until M7.4.3b typed it at load; a
pre-Conway one is still undecoded, held to the `ShelleyGovState` hook.) The codec is not on
the live path, and the gap is recorded in the
[storage gaps](../../specs/gaps/storage.md). The AnnTip and PerasState cases are strict
xfails owned by 3.14.

**Verification** (`packages/vibe-cardano/tests/ledger/test_mithril_nes.py`). The two
db-analyser 11.2.4 snapshots of the Conway devnet decode and re-encode byte for byte,
`state` and `tables`, from bytes and from a read-only `mmap`. Against the 11.2.4 ledger
oracle's frozen `digests` of the first one: the re-encoded `state` has Haskell's
`ext_ledger_state_sha256`, and the tip, epoch, UTxO size, `nesPd`, Praos state,
governance-state hash and (typed) current protocol parameters are Haskell's. The other
tests cover each encoding-version case, both `ExtLedgerState` lengths and the order of
the length check, trailing bytes, a non-canonical version word, and the table key,
duplicate (refused from Conway, last value kept before it), definite-byte-string and
wrapper rules.
Hypothesis round-trips random UTxO tables of Haskell-written outputs, up to 60
entries, any index up to 65535, so both map headers and the `Ord TxIn` key order are
exercised. A pinned two-entry table checks the big-endian index directly.

On preview (run 2026-12-23, with `VIBE_PREVIEW_SNAPSHOT` naming the snapshot directory,
which is not in the repository), we used the post-10.7 relay snapshot at slot 131397079,
the one the 11.2.4 ledger oracle loads in m7.3.12's evidence
([consensus gaps](../../specs/gaps/consensus.md)). Its `state` (50,420,608 bytes) and
`tables` (673,564,115 bytes, 3,205,496 entries) decode and re-encode byte for byte, in
about 26 s and 4.5 GB peak memory, with the table read through a read-only `mmap`.
The files were written by a Haskell node after 10.7, not by 11.2.4 itself, so the
byte-for-byte result shows that we write what that node wrote. 11.2.4's own re-encoding
of the preview `state` has not been compared; on the devnet it has (the
`ext_ledger_state_sha256` above).

**cardano-cli on the preview snapshot (run 2026-12-29).** A Haskell cardano-node
11.2.4 opened that snapshot on the devnet host
(`infra/ledger-oracle/scripts/preview_snapshot_cli.py`, through
`preview_snapshot_cli_devnet.sh`, in the devnet-init image with no network). Its
database held only the snapshot, the one ImmutableDB chunk that ends at the snapshot's
block (chunk 30415, whose last block is slot 131,397,079), `protocolMagicId` and a
`clean` marker. With the marker the ImmutableDB validates only that chunk
(`ValidateMostRecentChunk`), so the node's tip was the snapshot's (block 4,987,892, hash
`41116eba…632bc8`, epoch 1520) and it replayed no block. The published preview
configuration was used unchanged, with a topology of no peers (`bootstrapPeers: null`;
an empty list is refused at start). The tip was the same before and after the commands.
cardano-cli 11.7.0.0 then ran `query protocol-parameters` (`GetCurrentPParams`),
`stake-snapshot --all-stake-pools` (`GetCBOR GetStakeSnapshots`), `stake-distribution`
(`GetStakeDistribution2`), `gov-state` (`GetGovState`), `treasury` (`GetAccountState`,
the card's `GetChainAccountState`), `pool-state --all-stake-pools` (`GetEpochNo`, then
`GetCBOR GetPoolState`), `utxo --whole-utxo` (`GetUTxOWhole`) and `query tip` (the era
probe, `GetInterpreter`, the chain point, block number and system start) through a
proxy that recorded both byte streams of every connection.
`vibe.tools.oracle.preview_snapshot_queries` answered every `MsgQuery` from vibe's own
decode of the same `state` and `tables` and encoded vibe's `MsgResult` with the node's
codec at the negotiated version (NodeToClientV_23). All 41 answers are byte-identical to
Haskell's, the whole UTxO included: a 664,822,482-byte result, 3,205,496 entries,
29,991,822,969,130,829 lovelace (cardano-cli's own count and sum). The comparison took
about 12 minutes and 5.7 GB peak memory.

vibe's server does not answer these queries yet: its pure-query hook fails closed
until m7.8.13 lands. So the harness maps each Conway query to the ledger function
Haskell's `answerPureBlockQuery` arm calls (Shelley/Ledger/Query.hs:409-525):
`getPParams`, `queryStakeSnapshots`, `poolsByTotalStakeFraction`, `queryGovState` on
the typed `ConwayGovState`, `queryChainAccountState`, `queryPoolState`, the compact
genesis, and `encodeShelleyResult maxBound` for `GetCBOR`. Every other query goes
through vibe's own `answerQuery` on a V2 LedgerDB forker, including `GetUTxOWhole` on
the traversing path (m7.8.13c). On the devnet cli capture the same harness gives
Haskell's bytes for every query of the same eight commands, and that check runs in CI.
The Haskell side is frozen in
`tests/conformance/vectors/ledger/preview-snapshot-cli`: every client stream, every
server stream except three, and a record naming the node version and every file. The
three are kept as SHA-256 and length only: the whole UTxO's (664 MB), and the gov-state
and pool-state answers, which carry what other preview operators registered on chain
(pool relays, many of them private-network addresses, and metadata URLs); the
repository does not republish those, so cardano-cli's stdout of those two commands is
kept as SHA-256 and length too. `tests/conformance/test_preview_snapshot_cli.py`
repeats the comparison when `VIBE_PREVIEW_SNAPSHOT` names the snapshot directory, after
checking its SHA-256 against the record.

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
  without the era argument (LedgerSeq.hs:107-136). The LedgerDB's UTxO tables implement
  it: by Elder's decision of 2026-12-22 they are tables in the node's single SQLite store
  (M7.6.3; see "The account-map store" below), not the memory-mapped Arrow file first
  planned (A1). `InMemoryUTxOTables` is the only implementation here, for tests;
- decoding is Haskell's `DecCBOR`: whatever UTxO the bytes hold comes back in the state
  (a golden's single entry; the empty map of a V2 snapshot's `state` file), and
  `unstow_ledger_tables` moves it into a table;
- `encode_new_epoch_state(nes, era, tables)` streams the table into the `utxosUtxo` field
  in `TxIn` order (`encode_map_ascending`, header from `tables_size`), giving the bytes of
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

The stake distribution computed at the epoch boundary (`ActiveStake`, the mark/set/go
`SnapShot`s, `PoolDistr`) is not a `StateMap`; today it is an ordinary in-memory value.
Elder's decision of 2026-12-22 moved the mark/set/go snapshots into the store as tables
(M7.4.4c, built: "Stake snapshots and the DRep pulser in the store" below); only
`PoolDistr` and per-pool aggregates stay in RAM. The small maps (pools, VRF key hashes, retirements, genesis delegations, committee) are
plain mappings. Decision A3 chose the store behind the `StateMap`s: stdlib `sqlite3`
(see "The account-map store" below). `immutables` (the C HAMT the first version of this
module used) is gone.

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
in the in-memory state. It moves to the LedgerDB's UTxO tables, which the same decision
puts in the SQLite store (M7.6.3); S6 measures their cost.
For reference, the same 2 M entries in the test-only `InMemoryUTxOTables` (a `dict`) take
710.6 MiB. For one version, a `dict` and the HAMT cost the same (the first four rows):
dropping `immutables` neither saves nor costs resident memory. The `StateMap`s
(accounts, instant stake, DReps: about 490 MiB here) and the shared credential objects
(about 145 MiB) are what the A3 store can take out of RAM. The pools' delegator sets
(95 MiB) live inside the pool map; Elder's decision moved them into the store too.

**Memory after the core-types swap (M7.1.4, VNODE-492).** The credentials, hashes and
`TxIn`s in the state became the pycardano fork's lean types (`vibe.cardano.core_types`:
a hash is a `bytes` subclass with no `__dict__`, a credential holds its tag and its exact
hash bytes in two slots, a `TxIn` its exact tx-id bytes and index). Same harness, same
mainnet-shaped synthetic set, two runs each (three for accounts); before = origin/main
17f5a6b9 (vibe's own `KeyHashObj`/`ScriptHashObj`/`TxIn` dataclasses), after = this
change. Measured with the RSS harness, mainnet-shaped synthetic set.

| Component | Entries | Before | After |
|---|---|---|---|
| Credentials themselves (new row) | 1,300,000 | 151.1-151.3 MiB | 149.4-149.5 MiB |
| `TxIn` keys alone (new row) | 2,000,000 | 262.3-262.5 MiB | 260.5 MiB |
| Accounts (`ConwayAccounts`) | 1,300,000 | 257.2-258.9 MiB | 257.0-258.8 MiB |
| Instant stake | 1,200,000 | 188.0-188.5 MiB | 188.0-188.6 MiB |
| DReps with delegator sets | 1,000 (780 k delegators) | 43.5-45.6 MiB | 38.8-41.3 MiB |
| Pool delegator sets | 3,000 (1.235 M delegators) | 96.6 MiB | 88.8-92.2 MiB |

No component grew: the swap is at parity or slightly below on every row (decision E1,
"L+F", chose the layout for exactly this).

### The account-map store (VNODE-18, m7.4.4b)

Elder's decision (2026-12-22, after the A8 benchmark): the large account maps live in
stdlib `sqlite3`, behind the `StateMap`/`StateSet` interfaces, with the last k versions
as in-memory diffs. Package: `vibe.cardano.ledger.state_store`.

**Scope: the node's single store.** A second decision the same day (decision 1, on the
evidence of PR #201's UTxO-store benchmark) made this the node's **one** SQLite
store: the UTxO, the account maps, the stake snapshots and the DRep pulser sets live in one
sqlite database under `<db>/ledger/`, covered by one version label (decided 2026-12-22).
Table layout and the UTxO table group's schema are M7.6.3's. This PR builds the account
maps; the later modules below extend the same store. The ledger-state records and every CBOR byte stay
Haskell's throughout.

| What | Haskell (11.2.4 pins) | Module | State |
|---|---|---|---|
| Account maps and delegator sets (table below) | `caStates`, `cisCredentialStake`, `vsDReps`, `drepDelegs`, `spsDelegators`, Shelley `saStates`/`saPtrs` | M7.4.4b (this PR) | built |
| The mark/set/go stake snapshots: tables built by SQL aggregation from the account and instant-stake tables, rotated mark → set → go by remapping each version's groups; only `PoolDistr` (and per-pool aggregates) stays in RAM ("Stake snapshots and the DRep pulser in the store" below) | `SnapShot { ssActiveStake, ssTotalActiveStake, ssStakePoolsSnapShot }` and `SnapShots { ssStakeMark, ssStakeMarkPoolDistr, ssStakeSet, ssStakeGo, ssFee }` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:316-325, 529-535), in-RAM `VMap`s; `ActiveStake` (.../State/Stake.hs:146-148) | M7.4.4c (VNODE-596) | built |
| The DRep pulser's state: the boundary's accounts, instant stake and DReps with their delegator sets (`DRPulsing`), and a completed pulser's `psDRepState` (`DRComplete`, decoded from and encoded back into the Conway gov state) | `dpAccounts`, `dpInstantStake`, `dpDRepState` in `DRepPulser` and `psDRepState` in `PulsingSnapshot` (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/DRepPulser.hs:250-284, 98-104): each `DRepState` carries its `drepDelegs` | M7.4.4c (VNODE-596) | built (the pulser's stepping is m7.4.16's) |
| The UTxO, as the LedgerDB's tables (it stays out of `NewEpochState`, A2) | `LedgerTablesHandle` (V2/LedgerSeq.hs:77-137); the InMemory backend keeps a `Data.Map` (V2/InMemory.hs:75-103), the LSM backend keeps the table on disk (ouroboros-consensus-lsm V2/LSM.hs:124, 214-238) | M7.6.3 (VNODE-528, the table-group/backend seam), M7.6.4 (VNODE-535, importing Haskell's tables file), M7.6.9 (VNODE-566, deleting the Arrow storage code) | to build |

Haskell decodes mark, set and go with one shared intern table (`decShareCBOR`,
SnapShots.hs:341-351, 555-563), so in its RAM the three snapshots share their credential
and pool-id objects. That sharing is a heap property, not a byte property: as rows, each
snapshot holds its keys as bytes, and the encoded bytes are the same. `ssStakeMarkPoolDistr`
is not serialised and is recomputed from the mark snapshot at decode (:562); it is the
`PoolDistr` that stays in RAM.

| Haskell field | Store table | Key (byte order = Haskell `Ord`) | Columns |
|---|---|---|---|
| `caStates` (Conway accounts, with each account's pool and DRep delegation) | `conway_accounts` | credential | balance, deposit, pool, drep |
| `saStates` / `saPtrs` (Shelley to Babbage) | `shelley_accounts` / `ptrs` | credential / pointer | ptr, balance, deposit, pool / credential |
| `cisCredentialStake` (`sisCredentialStake`) / `sisPtrStake` | `instant_stake` / `ptr_stake` | credential / pointer | coin |
| `vsDReps` | `dreps` | credential | expiry, anchor, deposit |
| each DRep's `drepDelegs` | `drep_delegators` | (DRep, credential) | |
| each pool's `spsDelegators` | `pool_delegators` | (pool id, credential) | |

The pools themselves (about 3,000) and the protocol parameters stay plain in-memory
records (A8: `immutables` was not justified). Nothing else changes for the ledger: the
records keep their Haskell field names and shapes, a `StakePoolState` or `DRepState`
holds a `StateSet` where it held a `frozenset`, and every encoder is unchanged.

```mermaid
flowchart LR
    subgraph RAM["In memory"]
        NES["NewEpochState records<br/>(Haskell shape)"]
        VS["version n-k ... n<br/>Node = own diff"]
        H["hist: key → writes<br/>(depth, serial, value)"]
    end
    subgraph Disk["ledger-state-maps.sqlite (WAL, synchronous=FULL)"]
        A["anchor = last flushed version<br/>+ label (LedgerDB point)"]
    end
    NES -- "StateMap / StateSet views" --> VS
    VS --> H
    VS -- "read miss" --> A
    VS -- "flush (one transaction):<br/>cumulative diff up to the immutable tip" --> A
```

**Versions, as this PR builds them.** SQLite holds one version,
the anchor. Every newer version is a `Node` holding only its own diff; `copy()` (maps)
and `with_delta()` (sets) open the next one, which is how `addAccountState`-style pure
updates map onto the store. A read takes the newest write of the key on the version's
ancestry, else the anchor, in the style of the removed V1's `applyDiffForKeys values keys
(cumulativeDiff diffs)`. Each lineage keeps a per-key list of in-memory writes plus a `Branch` (the
serials of one line of versions, by depth), so "is this write on my ancestry" is one
index lookup. A key not written since the anchor, which is nearly every key, costs one
dict miss and one SQLite point read. A rollback drops versions and their diffs. `flush`
writes the cumulative diff from the anchor up to a chosen version in **one**
transaction, together with a label, and makes that version the anchor. Older versions,
and forks that branch off below it, then raise `StaleVersionError`. The LedgerDB (S6) picks the version to flush: the immutable tip,
k blocks back.

The behaviour to match is LedgerDB **V2**, the only flavour in the pin (ouroboros-consensus
5.5.0.0): a state's tables are a `LedgerTablesHandle` (`V2/LedgerSeq.hs:76-125`);
applying a block duplicates the handle and pushes diffs into the copy; `openStateRef`
duplicates a state's handle under read access to `ldbOpenHandlesLock` (`V2.hs:489-500,
601-622`), so a forker (`V2.hs:667-724`, `V2/Forker.hs:114-162`) keeps its acquired point
readable until it closes its handle. **Decided (2026-12-22, decision 1):** the store's
version handling follows this V2 handle design, for the UTxO tables and these maps at
the same version: each forker pins its version, as V2's duplicated handle does, rather
than reading V1-style diffs over a backing store that a flush can move past. So
`StaleVersionError` must never become observable. M7.6.3's pinned read views (one per
forker) are what remove it; until then nothing outside the ledger thread reads a store
version (nothing on the live path is wired to the store yet). Snapshots carry their own
tables, as V2's `takeHandleSnapshot` writes each snapshot's tables (V2/LedgerSeq.hs:130).
The in-memory diffs per version can stay underneath (k whole copies of these maps do not
fit criterion 6; diffs are how a duplicated handle stays cheap), but a version a forker
holds must stay readable after a flush passes it. This PR's
snapshot load, anchor and flush are the base M7.6.3 builds on. The diff-over-anchor
mechanism follows the removed LedgerDB V1; V1 is cited for design provenance only, at
`ouroboros-consensus@48e3c4c0d4^`:
`V1/DbChangelog.hs:265-288, 529-549, 610-620, 652-690`, `V1/DiffSeq.hs:165-218, 314-318`,
`V1/BackingStore/API.hs:95-115`, `V1/Args.hs:26-30`.

```mermaid
sequenceDiagram
    participant R as Ledger rules
    participant M as SqliteStateMap (version n)
    participant C as Lineage (diffs)
    participant S as StateStore (SQLite)
    R->>M: copy() then apply_delta({cred: state | None})
    M->>C: child(n) and lookup_many(keys)
    C-->>M: in-memory hits / MISSING
    M->>S: existing_keys(missing) (one IN query)
    M->>C: write(n+1, key, value)
    Note over R,S: k blocks later the version is immutable
    R->>S: flush_ledger_state(store, nes, label)
    S->>S: BEGIN IMMEDIATE, apply cumulative diff, set label, COMMIT (fsync)
    S->>C: advance_anchor(version), drop the flushed history
```

**Haskell order in the bytes.** Keys are stored as bytes whose `memcmp` order is
Haskell's `Ord`, so `ORDER BY key` is `Map.toAscList` and the encoders stream a table
straight into `encodeMap`/`encodeSet`. For a credential that is its `MemPack` form: tag
0 for `ScriptHashObj`, 1 for `KeyHashObj`, then the hash. That matches the derived
`Ord` (Credential.hs:98-118); hashes are `PackedBytes28` of big-endian words, so they
compare as bytes (PackedBytes/Internal.hs:91-98, 122-127). The CBOR tags run the other
way (`[0, keyhash]`), so CBOR bytes would **not** sort correctly. This is the same trap
as #191's `TxIn` index finding. A pointer is slot, tx index and cert index, big-endian.
`test_key_bytes_sort_in_haskell_ord` checks both against the `Ord` sort keys.

**Loading.** Decoding a `NewEpochState` with a store (`decode_new_epoch_state(data, era,
store)`) streams the large maps and sets into it, with no full map in memory.
`decode_map_into`/`decode_set_into` (binary/decoder.py) are `decodeMapByKey`/`decodeSet`
with the same version gates, duplicate rules and failure messages; their sink is the
store.

* *The input is mapped, not read.* `state_store.load.load_new_epoch_state(path, era,
  store)` (or `mapped(path)` around any decoder) hands the decoder a read-only `mmap`
  of the snapshot file. The token reader reads an `mmap` in place: indexing it gives an
  `int` and slicing it a new `bytes`, exactly as `bytes` does, so every decoded value is
  independent of the map. The file's pages are file-backed and reclaimable
  (`RssFile`), not a copy on the heap (`RssAnon`).
* *The input's pages are dropped behind the decoder.* `load_new_epoch_state` wraps the
  load in `release_behind(path, data)`: after every batch the staging file takes, the
  store reads the decoder's offset (the streaming decoders pass `d.offset` to their
  `loading` block) and, each time it has moved 8 MiB, the pages before it are dropped:
  `madvise(MADV_DONTNEED)` on that range of the mapping, then
  `posix_fadvise(POSIX_FADV_DONTNEED)` on the file; the rest of the file goes when the
  load ends or fails. Both calls are needed (measured below): `fadvise` skips pages a
  process still maps, which is every page the decoder touched, and `madvise` only
  unmaps them (`RssFile` falls, the page cache and the cgroup's `file` do not). The
  dropped bytes are never read again: the reader only moves forward, and the one
  backward read, `with_slice`, wraps an undecoded term (gov state, reward update,
  stashed AVVM addresses) inside which no store load, and so no drop, runs
  (`test_input_pages_are_released_behind_the_decoder` asserts it at every drop, and that
  no drop during the decode ends past the offset the decoder reported). A
  re-read would still be correct, only slower: the file is read-only. A no-op where
  `posix_fadvise` does not exist (macOS). `binary/` is untouched: the offset is read
  through the reader's existing `offset()`.
* *The load is staged and swapped in whole (criterion 8).* A fresh load writes a
  staging file next to the store (`ledger-state-maps.sqlite.loading`) with no journal
  (`journal_mode=OFF`, `synchronous=OFF`: nothing reads it, and a failure discards it)
  and commits every 100,000 rows, so neither a WAL nor SQLite's dirty pages grow with
  the state; on Linux the pages it wrote are dropped from the page cache at each commit
  (the keys arrive in key order, so they are not read again). Only after the whole input
  decoded, trailing bytes included: the staging file is fsynced; the old store's WAL is
  checkpointed, every connection to it closed and its `-wal`/`-shm` files removed, and
  the directory fsynced so the removals are durable before the rename can be (a leftover
  WAL would be replayed into the new file); the staging file is renamed over the store
  and the directory fsynced again. A crash at any point leaves the old store (and a
  staging file, deleted when the store opens) or the new one; a decode error or a full
  disk deletes the staging file and leaves the old store untouched. Scans still open on
  the old file fail when it is replaced (a load invalidates every older view anyway):
  each scan steps its cursor under a per-connection lock, and the swap takes that lock
  before it closes the cursor, so a scan on another thread fails at its next fetch
  (`sqlite3.ProgrammingError`) and never sees a row of the new file. Without the lock
  the review reproduced a CPython crash (SIGSEGV: a cursor closed from the loading
  thread while the scan thread was inside `sqlite3_step`) and spurious "WAL busy"
  aborts. A connection opened outside the store (another process; the node opens none)
  kept reading the old file it had opened, whole, in the review's check; if it holds a
  read transaction on the old WAL when the swap checkpoints it, the load is refused
  ("WAL busy") and the old store kept.

```mermaid
flowchart TD
    D["decoder over mmap(state file)"] -- "rows, in key order" --> S["staging file<br/>journal_mode=OFF<br/>COMMIT every 100k rows"]
    S -- "decode error / crash" --> X["staging file deleted<br/>(old store untouched)"]
    S -- "whole input decoded" --> F["fsync staging file"]
    F --> C["old store: checkpoint WAL,<br/>close connections (after each scan's step),<br/>remove -wal/-shm, fsync directory"]
    C --> R["rename staging → store<br/>fsync directory"]
    R --> O["reopen (WAL, synchronous=FULL)"]
    R -. "directory fsync fails" .-> E["FsError (new store open;<br/>label checked on next start)"]
```

**Where the store lives, and who may open it.** The state directory is the LedgerDB's
directory, `<db>/ledger/`, where Haskell mounts the LedgerDB
(`ChainDB/Impl/Args.hs:225`, `RelativeMountPoint "ledger"`). The store takes no lock
of its own. The DB root's `lock` file (`withLockDB`, `DbLock.hs:28-38`, held around
the whole node run at `Node.hs:845`; vibe's `with_lock_db` lands with #205) covers the
whole tree, so one process owns the store; inside that process only the LedgerDB opens
it. A tool or a test that opens a real DB directory must hold `with_lock_db` as well.
That is stricter than Haskell, whose db-analyser takes no lock at the pin.

**Names.** Haskell lists snapshots by parsing every entry of that directory as
`<number>[_suffix]` (`snapshotFromPath`: `readMaybe` on the text before the first `_`;
`defaultListSnapshots`, `Snapshots.hs:305-323`). The store's file
(`ledger-state-maps.sqlite`), its staging file (`.loading`) and SQLite's
`-wal`/`-shm`/`-journal` siblings all start with a letter, so none of them can be taken
for a snapshot. `test_store_file_names_are_never_taken_for_snapshots` pins this with a
port of the parse, over the fixed names and every name a flush and a fresh load write.

**A failure after the rename.** Everything before the rename leaves the old store, and
its error goes up as it was raised (`OSError`, `sqlite3.Error`, or `RuntimeError` for a
pinned WAL). Once the staging file is renamed over the store, the new store is in
place and stays open, but the rename may not be durable. A failed directory fsync
there raises `FsError` (the fs-api type; `FsErrorType` from the errno as
`ioToFsErrorType` maps it, the store's directory as mount point and its file name as
path), chained from the `OSError`. The node's exit mapping (`to_exit_reason`, #205)
turns it into DatabaseCorruption, or DiskFull / InsufficientPermissions for
`FsDeviceFull` / `FsInsufficientPermissions` (`Exit.hs:141-145`). Only
DatabaseCorruption withholds the clean-shutdown marker (`exceptionRequiresRecovery`,
`Recovery.hs:66-74`); after DiskFull or InsufficientPermissions the marker is written,
so the store's label check must run on every open, not only after an unclean
shutdown (as Haskell's LedgerDB always picks its snapshot with `tryNewestFirst`,
below). `test_a_failed_directory_fsync_after_the_rename_raises_fs_error` and
`test_a_failed_directory_fsync_before_the_rename_keeps_the_old_store` pin both sides.

**A label mismatch on reopen is repaired, never refused.** After that failure, or after
a crash between the rename and the next LedgerDB snapshot, the store's `label` can
differ from the point of the snapshot being restored. The LedgerDB then rebuilds the
store from the snapshot, or treats that snapshot as invalid and tries the next older
one, in the end replaying from genesis, as Haskell's `tryNewestFirst` does with a
snapshot it cannot use (`LedgerDB/API.hs:586-653`). The node never refuses to start
(criterion 8). That logic belongs to the LedgerDB's open path (M7.6.3/M7.6.9), not to
this module.

**The epoch boundary.** `ConwayInstantStake.resolve_instant_stake` over store-backed
maps is one SQL join over the anchor rows. Credentials changed in memory since the
anchor are recomputed from their current values and merged in `Ord`. The resulting
`ActiveStake` it returns is in RAM. The snapshots themselves do not use it: decision 1
put the mark/set/go snapshots into store tables, aggregated in SQL (M7.4.4c,
`rotate_snapshots`, below); only `PoolDistr` and per-pool aggregates stay in RAM.

**Crash safety (criterion 8).** WAL journal and `synchronous=FULL`. A flush is one
transaction: after a crash the store is exactly the previous flushed version with its
label. Once `flush` returns, the flush is durable. Flushes are batched, so the fsync
per commit is negligible. With `NORMAL`, power loss could undo a committed flush, and
the store would then disagree with a LedgerDB snapshot written after it.
`test_crash_mid_flush_leaves_the_previous_version` kills a writer between the rows and
the `COMMIT`; `test_kill_during_flushes_leaves_a_flushed_version` kills a flushing
writer at an arbitrary moment; `test_sigkill_at_each_point_leaves_one_flushed_version`
kills it after a fresh table's `DELETE`, after 100 rows of a batched insert, after the
label is written, just after `COMMIT` (the new version must survive) and inside a
snapshot load. `test_sigkill_during_a_chunked_fresh_load_leaves_the_old_or_the_new_store`
kills a fresh load (300-row chunks) mid-chunk, between two chunk commits, before the
staging file's fsync, after the old WAL's removal was made durable, before and after the
rename, after the directory fsync and after the load returned. Each checks that `PRAGMA integrity_check` passes, that no staging
file is left and that the reopened store's bytes equal the labelled version's (the old
one up to the rename, the new one after it). `test_decode_error_mid_file_leaves_the_old_store`
fails a load (truncated input, a corrupt byte) after chunks were committed;
`test_a_full_disk_mid_load_leaves_the_old_store` fails one with `SQLITE_FULL`.
`test_a_swap_waits_for_a_scan_step_on_another_thread` and
`test_scans_on_another_thread_survive_fresh_loads` (100 swaps under a scanning thread,
in a subprocess so a crash fails the test) cover the scan lock. `flush_ledger_state` refuses (`TypeError`) a `NewEpochState` whose large map
is held in memory (an era translation that built a `dict`, say): it would not be
written, and the store would carry the new label over an older version's rows. Left to
S6 (M7.6.3/M7.6.4): writing each LedgerDB snapshot with its own tables, as V2 does
(decision 1). On restart S6
must open the store, compare its `label` with the snapshot's point, and either reattach
the anchor views or rebuild the store from the snapshot's `state` file by decoding it
with the store (a mismatch is repaired, never refused: see above). It must also replay the blocks after the anchor.

**Threads.** SQLite access, version bookkeeping and flushes are serialised by the
store's lock. A point read (and the read before a write) holds the lock across both
the diff lookup and the SQLite read, so a flush on another thread cannot move the
anchor between them: a reader of version n gets n's value or `StaleVersionError`,
never a newer version's value. Scans run on their own read connection inside a read
transaction, so a flush that commits during a scan does not change the rows it yields.
A `DRepState` built by a DReps scan holds a view of that DRep's delegator rows; if a
flush rewrote them after the scan began, the scan raises `StaleVersionError` rather
than yield a newer version's set. A scan dropped before its first item still gives its
read connection back (`ReaderLease`). The adversarial review (2026-12-22) found the
first two races and added `test_point_read_racing_a_flush_never_sees_a_newer_version`,
`test_drep_scan_racing_a_flush_does_not_yield_newer_delegators` and a two-thread
stress test.

**Queries on old versions (decided; built by M7.6.3).** In this PR a version below the
anchor raises `StaleVersionError`. The ledger thread never reads one, but a
local-state-query client that acquired a point and keeps querying it could, once a flush
passes that point. In V2 (the pin) a forker owns a duplicated `LedgerTablesHandle`,
taken in `openStateRef` under read access to `ldbOpenHandlesLock` (`V2.hs:489-500,
601-622`; `V2/LedgerSeq.hs:76-125`), so its acquired point stays readable until the
forker closes it. Decision 1 pins the store to that design, so `StaleVersionError` must
never become observable: M7.6.3 gives these maps and the UTxO tables, at the same
version, a pinned read view per forker, and that is what removes the error. Until then
nothing outside the ledger thread holds a store version.

**Numbers at mainnet scale, local (non-container) run** (`tests/benchmark/test_bench_state_store.py`, run
directly: 1.3 M accounts, 1.2 M instant-stake entries, 3,000 pools with 1.235 M
delegators, 1,000 DReps with 754 k delegators; each phase in a fresh process; footprint
growth = `phys_footprint`, which does not split anonymous memory from file
pages; the Linux figures below are the ones that count for criterion 6):

| Measure | In memory (`dict`/`frozenset`) | SQLite store |
|---|---|---|
| Snapshot load: peak footprint growth | 1,132.0 MiB | 26.0 MiB |
| Snapshot load: footprint after | 1,048.3 MiB | 26.0 MiB |
| Snapshot load: time | 18.9 s | 21.1 s |
| Idle (state opened, before the epoch scan) | 1,266.2 MiB | 20.0 MiB |
| Epoch scan (`resolve_instant_stake`, 1.235 M entries): time | 2.32 s | 3.06 s (+0.74 s) |
| Epoch scan: peak footprint (incl. the in-RAM `ActiveStake` result) | 1,487.2 MiB | 463.8 MiB |
| Per block (10 account + 100 instant-stake writes, reads included) | | 0.41 ms |
| Flush of 100 blocks (about 11 k rows, one fsynced transaction) | | 165 ms (1.65 ms per block) |
| Diffs of k = 2,160 blocks resident | | 114.6 MiB |
| Disk (database + WAL) | | 317.8 MiB |

After the scan the `ActiveStake` is freed, but the store run's footprint stays at
322.8 MiB. `tracemalloc` shows no live Python objects: the allocator keeps the freed
memory, and the next scan reuses it. The in-memory run does not show this, because its
scan shares the credential objects the state already holds. The A8 benchmark's
store-only numbers (PR #198) are of the same order.

#### Linux (cgroup v2): anonymous memory, page cache and the 10-day measure

The same phases in a Linux container (`benchmarks/state_store/linux/run_linux.py`:
one fresh container per phase, a 6 GB cgroup limit with no swap, the stores on a
Docker volume). Every row records the cgroup's `memory.max` and `memory.swap.max`
(6,144 and 0 MiB in every row: the limit was applied), `/proc/self/status`
`RssAnon`/`RssFile`/`VmSwap`, the cgroup's `memory.current` and `memory.stat`
`anon`/`file`/`active_file`/`inactive_file`, the store file's page-cache residency
(`mincore`) and the 1-minute load average. *Cold*: the store file is copied with its
pages dropped from the page cache, and dropped again just before the timed region
(opening the store counts the accounts and the block run lists every account key, both
of which read the account table); every cold row records 0 MiB of the store file
cached when the clock starts. *Warm*: the copy is read through first. SQLite's own page
cache is 16 MiB for the writer connection and 2 MiB per scan reader (`cache_size`),
inside `RssAnon`; the store does not memory-map the file (`mmap_size` 0), so its pages
never appear in `RssFile` (about 12 MiB throughout: the interpreter and libraries).
`VmSwap` was 0 in every row. Raw rows:
`benchmarks/state_store/results/linux_state_store.json`. Figures in MiB; "anon" is the
process's `RssAnon`, absolute; "cache" is the cgroup's `file`.

**The measure for criterion 6 (decision 1, 2026-12-22).** The 10-day memory comparison
uses the node container's total cgroup v2 `memory.current`, page cache included; the
memory sampler already records it (`vibe.tools.oracle.memsampler`,
`cgroup_current_bytes`), with `VmRSS`, anon and file as breakdowns. So everything the
store keeps in memory or in the page cache counts: SQLite's page cache, per connection
(`cache_size` in `store.py`: 16 MiB for the writer connection and for a fresh load's
staging connection, 2 MiB for each scan reader, one reader per concurrent scan, kept for
reuse; anonymous memory); any `PRAGMA mmap_size` (the store sets none, so it is 0; pages
mapped from the file would be page cache and would count either way, so mapping saves
the copy into SQLite's cache but not the pages); the snapshot input's pages while a load
reads them (now dropped behind the decoder, below); and the staging file's dirty pages
during a fresh load (118 / 241 / 495 MiB at the load peak at 1.3 M / 2.6 M / 5.2 M
accounts, the remaining load-peak item). A `docker stats` reading
(`memory.current - inactive_file`) would hide the clean file pages; it is not the
measure.

| Measure (SQLite store, cold unless noted) | 1.3 M accounts | 2.6 M | 5.2 M |
|---|---|---|---|
| Load: see the before/after table below | | | |
| Disk after load (database; no WAL) | 317 | 634 | 1,268 |
| Idle, store opened: anon (growth over the bare interpreter) | 32 (16) | 32 (16) | 32 (16) |
| Idle: store file in the page cache (opening counts the accounts) | 125 | 249 | 498 |
| Epoch scan (`resolve_instant_stake`): time cold / warm | 2.81 / 2.79 s | 5.82 / 5.92 s | 12.5 / 13.8 s |
| Epoch scan: peak anon (the in-RAM `ActiveStake` result) | 434 | 833 | 1,629 |
| Epoch scan: peak cache | 179 | 357 | 714 |
| After the scan, result freed: anon | 246 | 360 | 381 |
| Blocks: apply per block, cold / warm | 0.70 / 0.42 ms | 0.86 / 0.39 ms | 1.06 / 0.48 ms |
| Blocks: k = 2,160 versions of diffs resident (anon growth) | 105 | 105 | 105 |
| Flush of 100 blocks, median (max), `synchronous=FULL`, cold | 115 (121) ms | 160 (168) ms | 257 (315) ms |
| Flush: visiting every pool's unchanged delegator set (3,000 owners) | 4.6 ms | 4.8 ms | 5.4 ms |
| Around the last flush: anon before → after (incl. the benchmark's key list) | 286 → 286 | 435 → 435 | 734 → 734 |
| Around the last flush: cache before → after | 196 → 196 | 279 → 279 | 405 → 405 |

**Snapshot load, before and after the mapped, staged load.** Same container, limit and
inputs (the snapshot components generated by this tree for both runs); "before" is the
load as of `57ca130` (the input read whole into a `bytes`, one transaction into the live
store), mounted from `git archive`. *Cold*: the snapshot file's pages are dropped first,
so the loading container reads them and its cgroup is charged for them; *warm*: the file
is already in the page cache, charged to the container that generated it. Raw:
`benchmarks/state_store/results/linux_state_store_load_before.json` and
`..._load_after.json` (the `nodrop` variant keeps the staging file's written pages
cached, to show what dropping them does).

| Load, MiB (before → after) | 1.3 M accounts | 2.6 M | 5.2 M |
|---|---|---|---|
| Peak anon (`RssAnon`, absolute) | 258 → **38** | 478 → **39** | 918 → **38** |
| Snapshot input: heap copy (anon) → mapped file pages (`RssFile`) | 220 → 220 | 440 → 440 | 880 → 880 |
| Peak WAL (before: the store's; after: staging has no journal, the store's stays empty) | 319 → **0** | 638 → **0** | 1,276 → **0** |
| Peak cache, cold (after without the drop: `nodrop`) | 858 → **238** (538) | 1,714 → **472** (1,075) | 3,436 → **958** (2,149) |
| … of which the snapshot file's own pages | 221 | 441 | 880 |
| Peak `memory.current`, cold | 1,137 → **279** | 2,233 → **513** | 4,435 → **1,001** |
| Peak cache / peak `memory.current`, warm | 637 / 919 → **123 / 164** | 1,274 / 1,795 → **251 / 293** | 2,547 / 3,546 → **490 / 533** |
| After load, cold: cache / `memory.current` | 539 / 588 → 221 / 262 | 1,076 / 1,136 → 441 / 483 | 2,161 / 2,241 → 890 / 934 |
| After load: the store file in the page cache | 317 → 0 | 634 → 0 | 1,268 → 0 |
| Time, cold | 16.7 → **14.9 s** | 32.5 → **30.2 s** | 68.0 → **59.1 s** |

* *Anonymous memory is flat:* 38 MiB at every scale (the interpreter, SQLite's 16 MiB
  page cache and the decoder's working set); the snapshot is no longer copied to the
  heap. Its pages are file-backed and reclaimable instead (`RssFile`, `inactive_file`).
* *No WAL:* the staging file is written once, without a journal, so the store's pages
  pass through the page cache once instead of twice (database plus WAL), and the load
  is about 10 % faster. On disk, a load that replaces a store briefly holds the old store
  plus the new one (before: the database plus a WAL of the same size).
* *Dropping the written pages* (on Linux, at each 100,000-row commit and after the final
  fsync) costs no measurable time (14.9 vs 14.9 s at 1.3 M, 59.1 vs 59.9 s at 5.2 M) and
  halves the peak cache; the remaining staging pages at the peak are the ones not yet
  written back. The price: the store starts uncached after a load, so the first reads
  are cold reads (block application 0.70 ms cold against 0.42 ms warm at 1.3 M, below).
* *What remained was the snapshot file's own pages* (cold: 221 / 441 / 880 MiB at the
  peak and after), clean `inactive_file` that the kernel reclaims under pressure but
  that `memory.current` counts. They are now dropped behind the decoder (next table).

**Snapshot load: the snapshot's pages dropped behind the decoder.** Same container,
limit and generated inputs; each row a fresh container. "Before" is the `input-off`
variant (the same code with nothing dropped, as the table above); `input-fadvise` and
`input-madvise` make one of the two calls only. *Cold*: the loading container reads the
file and is charged for it. *Warm*: a separate container read the file through just
before, so it is cached and charged to another cgroup. The snapshot's residency is
`mincore` every 100 ms. Raw: `benchmarks/state_store/results/linux_state_store_load_release.json`.

| Load, MiB (nothing dropped → both calls) | 1.3 M accounts | 2.6 M | 5.2 M |
|---|---|---|---|
| Peak `memory.current`, cold | 279 → **167** | 520 → **291** | 991 → **547** |
| Peak cache (cgroup `file`), cold | 238 → **127** | 479 → **250** | 947 → **504** |
| … the snapshot file's pages at their peak, cold | 220 → **9** | 439 → **9** | 880 → **9** |
| Peak `RssFile` | 232 → 20 | 452 → 21 | 892 → 20 |
| After load, cold: `memory.current` | 262 → **42** | 484 → **43** | 925 → **53** |
| After load: the snapshot file cached (cold and warm) | 220 → 0 | 440 → 0 | 880 → 0 |
| One call only, cold peak `memory.current`: `fadvise` / `madvise` | 279 / 279 | 513 / 513 | 985 / 990 |
| Peak `memory.current`, warm | 165 → 173 | 288 → 289 | 534 → 553 |
| Time, cold | 14.5 → 14.9 s | 29.6 → 29.6 s | 60.5 → 60.9 s |
| Minor page faults, cold | 8,550 → 8,410 | 12,243 → 12,009 | 19,262 → 19,026 |

* *Cold, the case a restart from a snapshot is:* the snapshot's own residency falls from
  its whole size to 9 MiB, and after the load nothing of it stays charged (262 / 484 /
  925 → 42 / 43 / 53 MiB). The peak `memory.current` falls by 112 / 229 / 444 MiB,
  about half the snapshot's size, not all of it: the two peaks are at different times.
  Nothing dropped, the peak comes at the end of the load, when the whole snapshot is
  cached; with the drop it is the staging file's own written pages (118 / 241 / 495
  MiB: the cache peak less the snapshot's 9), which a chunk commit drops only once they
  are written back. A review re-measure (kernel `memory.peak`, cold) agrees: 283 → 172
  MiB at 1.3 M, 518 → 295 MiB at 2.6 M.
* *One call is not enough* (verified, not assumed): `fadvise` alone and `madvise` alone
  leave the cgroup's `file` and `memory.current` where they were; `madvise` alone only
  moves `RssFile`.
* *Warm:* the pages belong to another cgroup, so `memory.current` is the same within
  4 % either way; the drop still empties them from the page cache after the load.
* *No re-read and no time cost:* time within noise; minor faults slightly fewer, never
  more (a dropped range read again would fault back in); major faults 0 or 1 in every
  row.

The in-memory (`dict`/`frozenset`) runs on Linux, for comparison: load peak growth
1,105 MiB (1.3 M) and 2,168 MiB (2.6 M), peak anon 1,340 and 2,624 MiB; idle 754 and
1,505 MiB; epoch scan 2.33 s and 5.30 s. The 5.2 M in-memory run was not attempted
(it would not fit the 6 GB limit).

**What changes from the local-run table.**

* *Idle and steady state hold:* 16 MiB of anonymous memory over the bare interpreter,
  flat from 1.3 M to 5.2 M accounts; the k versions of diffs are 105 MiB at every scale.
  Flushing adds nothing measurable to anonymous memory. The "around the last flush"
  anon figures are mostly the benchmark's own list of every account key (149 / 299 /
  597 MiB, held to draw random accounts), not the store.
* *The load (fixed in this module, table above):* the 26 MiB local-run load figure was
  growth *beyond* the `state` file, which the decoder used to hold whole (the process
  peaked at 258 / 478 / 918 MiB anon), and the one-transaction load grew the WAL to the
  whole database, so the store's pages peaked in the page cache at about twice the
  database. Page cache is clean `inactive_file` that the kernel reclaims under pressure
  (nothing was swapped or OOM-killed at 5.2 M in 6 GB), but it is inside
  `memory.current`; a cgroup-limit or `memory.current` reading counts it while a
  `docker stats` reading (`current - inactive_file`) does not. The 10-day comparison
  uses `memory.current` (decision 1, above), so these pages count; the snapshot's own
  pages are now dropped behind the decoder.
* *The epoch scan's peak is the result, not the store:* 434 MiB anon at 1.3 M is the
  `ActiveStake` (about 340 bytes per active credential), linear in accounts (1.6 GB at
  5.2 M). After it is freed, about 250 MiB stays with the allocator (local run: 323 MiB).
  The `NewEpochState` keeps three such snapshots (mark, set, go); decision 1 moved them
  into store tables built by SQL aggregation (M7.4.4c, below), leaving only `PoolDistr`
  and per-pool aggregates in RAM.
* *Flush cost grows with the table:* 115 → 160 → 257 ms per 100-block flush from 1.3 M
  to 5.2 M accounts (an earlier run: 108 / 160 / 215 ms; local run 1.3 M: 165 ms), about
  1.1 to 2.6 ms per block amortised. The timed flushes write the account and
  instant-stake maps only; `flush_ledger_state` also hands every pool's delegator set
  to `flush`, which costs about 5 ms per flush when none changed.
* *Cold versus warm:* the epoch scan takes the same time with none of the store cached
  (2.81 s) as with all of it (2.79 s): it is bound by Python decoding, not reads. Block
  application is not: 0.70 ms per block cold against 0.42 ms warm at 1.3 M, 1.06 against
  0.48 ms at 5.2 M (random point reads). Caveat: "cold" is cold for the container's page cache
  only; the host file cache was not dropped, so a cold read on an uncached disk can cost
  more than here. The 5.2 M warm runs also lost part of their cache to reclaim outside
  the cgroup (memory pressure outside the container, with `memory.current` well under
  the limit), so warm 5.2 M figures are not fully warm.

**`synchronous=FULL` versus `NORMAL` (Linux).** In WAL mode `FULL` adds one `fsync`
of the WAL per commit; `NORMAL` syncs only at checkpoints. Measured flush by flush on
one connection (40 flushes of 100 blocks, alternating): median 109.7 vs 110.8 ms at
1.3 M accounts, 155.4 vs 156.0 ms at 2.6 M, 242.3 vs 243.7 ms at 5.2 M (an earlier run:
111.4 vs 110.6, 155.2 vs 157.2, 239.3 vs 235.1): no difference beyond noise (a 4 KiB
`fsync` on the volume took 0.36 to 1.95 ms). `FULL` stays. These figures are for the
benchmark's Docker volume; a bare-metal disk's `fsync` may cost more, but one `fsync` per 100 blocks stays a
fraction of a 100 ms flush.

#### Delegator sets: separate tables or partial indexes on the account rows

The store keeps each pool's `spsDelegators` and each DRep's `drepDelegs` as
`(owner, member)` rows in `pool_delegators` and `drep_delegators` (`WITHOUT ROWID`),
next to the pool and DRep columns of the account rows, as Haskell keeps both the
account's delegation and the reverse sets. The alternative derives the sets from the
account rows through partial indexes: `(pool) WHERE pool IS NOT NULL` and
`(drep) WHERE drep < x'02'` (DRep credentials only). `benchmarks/state_store/delegator_sets.py`
compares them at 1.3 M accounts, with the per-pool and per-DRep sizes of the preview
ledger (`benchmarks/state_store/preview_delegation_skew.json`, quantile-mapped to 3,000
pools and 1,000 DReps: largest pool 44,775 delegators, median 45; largest DRep 16,630,
median 693), in the same Linux container, in two layouts: indexes created before the
rows (grown row by row, pages scattered) and indexes created after them (as a snapshot
load would build them; pages in order). The tables are filled owner by owner, as the
decoder streams them, so the fair comparison is with the late-built indexes. Writes are
medians of 15 flushes of 1,000 changes. Raw: `benchmarks/state_store/results/delegator_sets.json`.

| Measure (1.3 M accounts, Linux) | Tables (current) | Indexes, built late | Indexes, built early |
|---|---|---|---|
| Disk: the sets / the indexes (whole database) | 86 + 53 MiB (317 MiB) | 76 + 47 MiB (300 MiB) | 85 + 53 MiB (315 MiB) |
| Build (one transaction) | 5.1 s | 3.5 s | 5.1 s |
| Delegation change (account row + both sets), `REPLACE` / `UPDATE` | 95 / 114 µs | 115 / 134 µs | 122 / 128 µs |
| Balance-only write, `INSERT OR REPLACE` (what `flush` issues) / `UPDATE` | 26 / 5.4 µs | 71 / 6.2 µs | 65 / 5.4 µs |
| Epoch reward write (1.235 M balances), `REPLACE` / `UPDATE` | 1.39 / 1.32 s | 4.60 / 1.40 s | 4.28 / 1.43 s |
| One pool's set: mean, median, largest (44,775) | 77 µs, 13 µs, 7.3 ms | 76 µs, 13 µs, 7.1 ms | 92 µs, 14 µs, 9.2 ms |
| All pool sets in `Ord`: read, cold / warm; read + encode | 0.31 / 0.30 s; 0.84 s | 0.31 / 0.31 s; 0.84 s | 0.97 / 0.96 s; 0.89 s |
| All DRep sets in `Ord`, read + encode | 0.51 s (one scan) | 0.47 s per DRep; 0.59 s (two scans) | 0.50 s per DRep; 0.64 s (two scans) |
| Encoded bytes equal to `encodeSet` over the in-memory sets (`Enc.set_` when measured; `encode_set` since M7.4.1b) | yes | yes (not with one `ORDER BY drep` scan) | yes (not with one scan) |
| Stake-distribution query: plan; time cold / warm | `SCAN a` + PK join; 0.80 / 0.77 s | same plan; 0.92 / 0.80 s | same plan; 0.99 / 0.78 s |
| Per flush: visit every pool's set (`flush_ledger_state`) | about 5 ms | none | none |

Run-to-run noise is large here: an earlier run
put the early-built index's cold ordered pool read at 0.81 s and a later one at 7.6 s,
and the write medians move by 10 to 20 %. What holds across runs: the tables are 15 to
20 % cheaper per delegation change than the late-built indexes (against the early-built
ones the gap ranged from 25 % cheaper to 5 % dearer); the late-built indexes are 12 %
smaller (17 MiB at 1.3 M) and build faster; reads are the same once the indexes are laid
out in order; `REPLACE` costs 3 to 12 times an `UPDATE` once any index covers the row.

The stake-distribution query (`state_store/ledger.py`) keeps its plan with the partial
index present: `SCAN a` (the account table in key order) and a primary-key lookup into
the instant stake, also after `ANALYZE`; `+a.pool IS NOT NULL` and `NOT INDEXED` give
the same plan and time (plans for every query are in the raw results). One `ORDER BY
drep` index scan does not give the DRep sets in `Ord`: the account row's DRep blob is
tagged as the `DRep` CBOR (key hash 0, script 1), while `Credential` `Ord` puts scripts
first (`vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Credential.hs:98-101`,
derived `Ord`), so it yields the key-hash DReps first and
the bytes differ. Two range scans of the same index, script DReps (`drep >= x'01'`) then
key-hash DReps (`drep < x'01'`), each with the index's own `drep < x'02'` term so the
partial index serves them, do give `Ord`, and their bytes match.

*Consistency.* With tables, a delegation change is three writes (the account row and
two set rows) that must agree; they commit in one transaction, so the risk is a rule
that updates one and not the other, exactly as in Haskell, which maintains both.
With indexes there is one write and nothing to disagree. But Haskell's two copies do
not always agree, and the bytes must follow Haskell (cardano-ledger at the 11.2.4
pin, paths under `vendor/cardano-ledger/eras/*/impl/src/Cardano/Ledger/`):

* `drepDelegs`: during the Conway bootstrap (protocol version 9) a re-delegation left
  the credential in the old DRep's set (`processDelegationInternal`'s
  `preserveIncorrectDelegation`, ledger issue 4772;
  `Conway/Rules/Deleg.hs:323-380`), delegations to unregistered DReps were allowed
  (`Deleg.hs:223-229`), and unregistering a DRep clears the delegation of every
  credential in its set, stale ones included (`Conway/Rules/GovCert.hs:234-254`). The
  protocol-version-10 hard fork rebuilds the sets from the accounts
  (`Conway/Rules/HardFork.hs:73-104`). A set derived from the account rows cannot hold
  a stale member, so it would encode version-9 states differently, answer DRep-state
  queries differently, and, through the unregistration rule, leave accounts delegated
  that Haskell cleared; the difference would outlive the hard fork. A node that syncs
  from genesis replays that period. Deriving `drepDelegs` is therefore not an option.
* `spsDelegators`: the `LEDGER` rule's postcondition "Reverse stake pool delegations
  must match" compares the pool sets with the sets derived from the accounts
  (`Shelley/Rules/Ledger.hs:274-279, 447-468`). It runs only in builds with
  `STS_ASSERT`
  (`vendor/cardano-ledger/libs/small-steps/src/Control/State/Transition/Extended.hs:636-642`; the released
  node has assertions off), so it states the invariant the rules keep rather than
  checking it in production; `POOLREAP` clears retired pools' accounts through
  `spsDelegators` (`Shelley/Rules/PoolReap.hs:221, 236-238`). For pools a derived set is
  equivalent while that invariant holds.

*Decision (m7.4.4b, 2026-12-22): separate `(owner, member)` tables for both
relations.* The reasons, at the 11.2.4 pin:

* `drepDelegs` must be stored, not derived. The PV9 re-delegation left stale members
  in the old DRep's set (`Conway/Rules/Deleg.hs:323-380`, ledger issue 4772); DRep
  unregistration clears the delegation of every member, stale ones included
  (`Conway/Rules/GovCert.hs:234-254`); the PV10 hard fork rebuilds the sets
  (`Conway/Rules/HardFork.hs:73-104`). A set derived from the account rows cannot hold
  a stale member, so `NewEpochState` bytes and query answers would diverge from
  Haskell's.
* `spsDelegators` is read by `POOLREAP` to clear retired pools' delegations
  (`Shelley/Rules/PoolReap.hs:221, 236-238`), and its equality with the derived set is
  only an `STS_ASSERT` postcondition (`small-steps`
  `Control/State/Transition/Extended.hs:636-642`), not something the released node
  checks. A derived pool set would be equivalent while the invariant holds and would
  save 11 MiB at 1.3 M and the 5 ms per-flush visit, at about a fifth more per
  re-delegation; it is not worth a second representation.
* One representation for both relations: the same table shape, flush path and tests.
  A late-built pool index stays the fallback if disk or flush time ever matter more.

One finding applies to
the current schema: `flush` rewrites every changed account with `INSERT OR REPLACE`,
which costs 26 µs per balance-only write against 5.4 µs for an `UPDATE` of the changed
columns (and about 70 µs once any index covers the row). An `UPDATE` path for keys
known to exist (the changelog knows whether a key was in the anchor) is worth taking
when S6 tunes the flush.

### Stake snapshots and the DRep pulser in the store (VNODE-596, m7.4.4c)

Decision 1 (2026-12-22) puts the mark/set/go stake snapshots and the DRep pulser's state
in the same SQLite file as the account maps. Package: `vibe.cardano.ledger.state_store.snapshots`.
The records keep Haskell's shape and bytes: a `SnapShot` still holds an `ActiveStake`,
its total and its per-pool `StakePoolSnapShot`s; only the `ActiveStake`'s map is a
read-only `FrozenMap` over a table instead of a `VMap`. `PoolDistr`, the per-pool
snapshots and `ssTotalActiveStake` stay in RAM (3,000 pools: a few MiB).

**Frozen table groups.** A snapshot never changes once taken, so it is not a diff over
the anchor like the account maps. It is a *group* of physical tables `g<gid>_<name>`,
written once in one transaction and registered in `frozen_groups`
(`StateStore.building`):

| Group kind | Tables | Haskell |
|---|---|---|
| `stake` | `active` (credential → stake, pool as a `pool_ids` id) and `pools` (pool key hash → CBOR of its `StakePoolSnapShot`) | `ssActiveStake`, `ssStakePoolsSnapShot` (`SnapShots.hs:316-327`) |
| `drep_pulser` | `accounts` (balance, pool key hash, DRep delegation only; follow-up 6), `instant_stake`, `dreps`, `drep_delegators`: copies taken at the boundary | `dpAccounts`, `dpInstantStake`, `dpDRepState` (`DRepPulser.hs:250-284`; set by `setFreshDRepPulsingState`, `Governance.hs:462-520`) |
| `pulsing_snapshot` | `dreps`, `drep_delegators` | `psDRepState` of a completed pulser (`DRComplete`, `DRepPulser.hs:98-104, 436-440`) |

Keys are the store's: credential bytes in MemPack order, so `ORDER BY key` is Haskell's
`Ord` and a `FrozenMap` iterates as `VMap.toAscList` does (`test_frozen_active_stake_is_in_haskell_ord`).

**Rotation and rollback.** `rotate_snapshots` is `snapTransition` (`Shelley/Rules/Snap.hs:75-104`).
It builds the new mark as a new `stake` group and returns a `SnapShots` whose set and go
are the previous mark's and set's groups. Rotation is the new version's mark → set → go
mapping to groups; no table is renamed or changed. `ALTER TABLE ... RENAME` would not
work with versions: the version before the boundary must still see its own mark as its
mark, and a rollback of up to k blocks can cross an epoch boundary. A group is retired
only by a flush, inside the flush's own transaction, and only once the new anchor does
not refer to it and no live handle does. Every version the LedgerDB still holds keeps
its groups' handles alive (a weak registry, `StateStore._groups`). No handle is in a
reference cycle, so dropping the last version that holds one frees it at once and the
next flush retires the group without a garbage collection. The flush-loop tests run with
the cyclic GC off and fail if any collection runs inside the loop
(`test_stake_snapshot_tables.py`, `_without_the_cyclic_gc`). They used to call
`gc.collect()` after every flush; a full collection costs as much as the whole heap, and
an xdist worker's heap holds every test it ran before, so on CI's smaller runners each
collection took about 1.4 s and seed 12's 62 collections passed the 60 s timeout.
When the timeout's signal landed inside Hypothesis's GC callback, Python dropped the
exception ("Exception ignored while calling GC callback") and the test passed with only a
warning, so the module turns `PytestUnraisableExceptionWarning` into an error
(`test_an_exception_in_a_gc_callback_fails_the_test`).
The anchor's group ids are recorded with the anchor; on open, groups the anchor does
not name (built by versions a crash discarded) are retired.
Group ids are never reused within a process, and never reuse the id of a group whose
tables wait in `dead_tables`: a restart within
k blocks after an epoch boundary retires the boundary's new mark, and the replay
rebuilds it before flushes have reaped the old tables (found by the M7.4.4c fidelity
review, `test_stake_snapshot_fidelity.py`).
A retired group's registry row goes at once; its tables join `dead_tables`, and each reap
step deletes up to `REAP_ROWS` (250,000) of their rows, in key order, and drops a table
once it is empty. *Since M7.4.4d (VNODE-780)* the reap step runs in the maintenance
loop, not in the flush: `reap_step` takes the store lock and deletes in its own
transaction, as Haskell's `garbageCollect` runs in the ChainDB's `ledgerDbTaskWatcher`
(`ChainDB/Impl/Background.hs:321-342` at 88ae3dbc) and closes the pruned handles after
the LedgerDB's lock (`implGarbageCollect`, `Storage/LedgerDB/V2.hs:348-355`). A flush
that retires a group wakes the loop. A store with no loop attached still reaps in each
flush, as it still folds the WAL there. A `DROP TABLE` reads every page of the table: in the first benchmark
run (below) dropping the old go and pulser groups took 1.5 s at 1.3 M accounts and up
to 24 s at 5.2 M, all inside one flush.

```mermaid
flowchart LR
    subgraph versions["Versions (NewEpochState) in the LedgerDB"]
        A["anchor<br/>epoch e-1"]
        B["... k blocks ..."]
        C["tip<br/>epoch e (after SNAP)"]
    end
    A -- mark --> G3["group 3"]
    A -- set --> G2["group 2"]
    A -- go --> G1["group 1"]
    C -- mark --> G4["group 4 (new)"]
    C -- set --> G3
    C -- go --> G2
    G1 -. "dropped by the flush that moves the anchor past the boundary" .-> X(("drop"))
```

**Building the mark.** `snap_shot_from_instant_stake` is `snapShotFromInstantStake`
(`SnapShots.hs:619-631`), which is `mkSnapShot` of `resolveInstantStake`
(`Stake.hs:220-246`) followed by `resetStakePoolsSnapShot` (`:608-617`):

1. *Active stake.* One `INSERT ... SELECT` over the anchor's accounts `LEFT JOIN`
   instant stake: delegated accounts, stake = instant stake + balance (`Word64` addition,
   done as int64 two's complement), and balance alone when the account has no instant
   stake and a non-zero balance. The credentials changed since the anchor are excluded
   and recomputed in Python from the version's diffs. One join per table reads their
   anchor values; nothing is decoded. A sum that overflows SQLite's int64 becomes a
   `REAL`; it is detected (`typeof`) and recomputed exactly. This is Conway's
   `resolveConwayInstantStake`. Shelley to Babbage resolve in memory with
   `ShelleyInstantStake.resolve_instant_stake` (`resolveShelleyInstantStake`,
   Shelley `Stake.hs:147-172`). That path adds each pointer's stake to the registered,
   delegated credential its pointer names; their accounts live in `shelley_accounts`,
   which the SQL does not read.
2. *Committed first.* The group and its `active` table are committed, with the
   snapshot's total (`sumAllActiveStake`, an `Integer`) and row count in its
   `frozen_groups` row, then
   checkpointed into the database file. A crash before the flush that records the group
   leaves an orphan, which the next open drops.
3. *Per-pool sums.* `mkStakePoolSnapShot` (`:217-258`) sums the active stake of each
   pool's `spsDelegators`. It does not use the pool column of the active stake: the
   stored delegator sets can differ from the accounts' delegations, which is why
   `pool_delegators` is a table (above). The join of `pool_delegators` with `active` is
   split by owner range over parallel reader connections. `sqlite3` releases the GIL
   while a statement runs, and each reader maps the file (`mmap_size`) while it runs.
   Delegator changes since the anchor are applied as corrections from the sets' diffs.
   Pools whose SQL sum is not exact are summed in Python.
4. The per-pool snapshots go into the group's `pools` table, so the group is
   self-contained. Then the WAL is checkpointed and truncated, and the file's cached pages
   are dropped (`_release_bulk_pages`). The rows are written once and read rarely, and
   `memory.current` counts the page cache. The epoch boundary wraps the mark and the
   pulser's copies in `StateStore.bulk_section(body)`, so this happens once, after both:
   the copies read the account pages the mark has just cached. M7.4.23a's EPOCH
   (`eras.conway.rules.epoch.epoch_transition`) is that caller.

`ssStakeMarkPoolDistr` is `calculatePoolDistr` of the new mark (`:647-667`), in RAM.
`mkSetSnapShot` with Leios committee size 0 gives the empty committee
(`LeiosCommittee.hs:67`); m7.4.13's `select_leios_committee` does the same and refuses a
non-zero size (Dijkstra, outside the repair target; see the gap entry).

**The DRep pulser's inputs are copies, not a store version.** `setFreshDRepPulsingState`
gives the pulser the boundary's whole `Accounts`, `InstantStake` and `vsDReps`
(`Governance.hs:503-508`). The pulser reads them for the whole epoch, long after the
boundary version has passed the immutable anchor: an epoch is about 21,600 blocks on
mainnet, ten times k. A reference to the store version would have two costs. With diffs
over the anchor, it would keep an epoch of diffs in RAM. With SQLite's only cheap
snapshot, a read transaction, it would pin the WAL for an epoch. Haskell shares the
structure for free; here `freeze_drep_pulser_inputs` copies the rows into a
`drep_pulser` group: the anchor's rows by `INSERT ... SELECT`, plus the version's
in-memory diff. Its cost is measured below.

**The completed pulser in the gov state.** A Conway `NewEpochState` decoded with a store
keeps the `ConwayGovState` record (`Governance.hs:247-262, 341-358`) as bytes, except
`psDRepState` (the per-DRep `DRepState`s with their delegator sets). That map streams
into a `pulsing_snapshot` group (`StoredPulserGovState`). Haskell always writes the pulser
as `DRComplete` (`DRepPulser.hs:468-472`), so a snapshot never holds `DRPulsing`. The
record and the `DRComplete`/`PulsingSnapshot` headers are checked as Haskell checks them
(`decodeRecordNamedT` with 7 fields, `RecD` of 2 and of 4). Encoding writes the same
bytes back.

**Decoding.** `dec_snap_shots` with a store streams each snapshot's `ssActiveStake` into
a group (`dec_snap_shot_into_store`). The decoder is `decodeVMap`: a duplicate key fails
at every version, after the whole map is read (`Decoder.hs:872-882`;
`test_streamed_decode_vmap_keeps_the_verdicts`). `ssStakeMarkPoolDistr` and each set
snapshot's `ssPoolDistr` are recomputed at decode, as Haskell recomputes them
(`SnapShots.hs:424-459, 552-563`). The pre-1.23 three-field `SnapShot` decodes in memory
and is then written to a group.

**API for the epoch-boundary modules** (all named after their Haskell counterparts):

| Module | Uses |
|---|---|
| 4.13 SNAP / POOLREAP | the contract `core.state.snapshots.snap_shot_from_instant_stake`, which hands a store-backed state to the store's `snap_shot_from_instant_stake`; `rotate_snapshots` is the same rotation at store level |
| 4.14 reward calculation | the go snapshot's `FrozenMap` (`ordered_items()` streams in `Ord`), `ss_stake_pools_snap_shot` and `ss_total_active_stake` in RAM; `stake_pools_snap_shot(group)` |
| 4.15 RUPD pulser | `active_stake_split_at(active, n)` and `FrozenMap.split_at(n)`: `VMap.splitAt` (`RewardUpdate.hs:300-311`); the rest stays a view |
| 4.16 DRep pulser | `freeze_drep_pulser_inputs(store, accounts, instant_stake, dreps)` → `DRepPulserInputs` (`dp_accounts`, `dp_instant_stake`, `dp_drep_state`, whose `drep_delegs` are `FrozenSet`s) |
| 4.23 EPOCH | done in M7.4.23a: `eras.conway.rules.epoch.epoch_transition` runs the whole rule (SNAP's mark, POOLREAP, the fresh pulser's copies) inside one `store.bulk_section(body)` when the accounts are store-backed, reaching the store through the accounts map's `node.lineage.store`; a protocol-version change raises before any group is built. The caller (the LedgerDB, S6) then runs `flush_ledger_state`, which records `ledger_state_groups(nes)` as the anchor's groups |

**Pinned views (M7.6.3).** A group never changes once built, so a forker that pins a
version needs only the group handles that version holds. Pinning the version's
`NewEpochState` keeps them alive, and its reads never meet a drop. Scans run on the
store's reader connections and see committed rows only; a group is committed before any
version refers to it. M7.6.3's per-forker views over the account maps and the UTxO
tables are what remain to build.

**Measured** (Linux container, 6 GB cgroup limit, no swap; four epoch boundaries per run,
each after 2,660 blocks, so the tip carries k = 2,160 versions of diffs with about
168,000 changed credentials; `benchmarks/state_store/results/linux_stake_snapshots.json`):

| | 1.3 M accounts | 2.6 M | 5.2 M (first revision) |
|---|---|---|---|
| SNAP: the mark built + `PoolDistr` (`rotate_snapshots`), median cold / warm | 2.92 s / 2.71 s | 4.74 s / 5.03 s | 9.71 s / 13.5 s |
| of which the active-stake `INSERT ... SELECT` and overlay | 2.1-2.6 s | 3.6-4.1 s | 6.8-12.5 s |
| of which the per-pool sums (parallel mapped readers) | 0.16-0.21 s | 0.38-0.56 s | 0.87-2.4 s |
| DRep pulser copies (`freeze_drep_pulser_inputs`) | 2.3-2.7 s | 4.3-5.0 s | 7.5-21 s |
| Whole boundary (both, plus the one WAL checkpoint and page drop) | 4.8-5.8 s | 9.1-10.3 s | about 17-30 s |
| Peak `memory.current` during the boundary (page cache included) / peak `RssAnon` | 0.7-1.9 GB / 300 MiB | 1.2-3.3 GB / 306 MiB | 2.1-4.5 GB / 310 MiB |
| `memory.current` right after the boundary's builds | 253-299 MiB | 253-317 MiB | (not sampled) |
| Idle after a restart: mark, set and go reattached, `PoolDistr` in RAM (`memory.current`, nothing dropped; review probe, below) | 33 MiB | 36 MiB | 37 MiB |
| The same three snapshots as in-RAM `ActiveStake` maps (VmRSS growth) | 807 MiB | 1,575 MiB | does not fit beside the in-RAM state in 6 GB |
| One streaming pass over a snapshot (the reward calculation's read) | 0.40 s | 0.95 s | 1.89 s |
| Store file with three stake groups, one pulser group and retired tables not yet reaped | 1.35 GB | 2.84 GB | 4.55 GB |

Reading the numbers:

* *Idle memory is the win.* The three snapshots cost 807 MiB of heap at 1.3 M accounts
  in RAM (about 262 MiB each; 1,575 MiB at 2.6 M). In the store, a restarted node holds
  them in 33-37 MiB of `memory.current` at every scale, most of it the per-pool
  snapshots and `PoolDistr`. (The first revision reported 46-51 MiB, but only after the
  benchmark itself dropped the file from the page cache: reattaching scanned every
  `active` table and left 273 MiB at 1.3 M and 528 MiB at 2.6 M cached. The memory/crash
  review below removed the scan.)
* *The boundary is slower than the target.* SNAP meets the 5 s target at 1.3 M and is at
  it at 2.6 M (4.6-5.5 s). At 5.2 M it is about twice the target. Its cost is the single
  writer's `INSERT ... SELECT` (about 1.4 µs a row), which no reader thread can share.
  With the DRep pulser's copies, the whole boundary takes 5-6 s at 1.3 M and 9-10 s at
  2.6 M. Haskell's boundary is lazy and its pulsers spread the work over the epoch, so a
  pause like this is a vibe-node cost, left as an open question for Elder Millenial.
* *The boundary's page cache is transient but counts.* While the groups are written, the
  WAL and the new pages are cached: `memory.current` peaks at 1.9 GB at 1.3 M and 4.5 GB
  at 5.2 M, inside the 6 GB limit and without swapping or OOM. Anonymous memory stays near
  300 MiB, which is the k = 2,160 versions of diffs plus the boundary's overlay. The release
  after the builds brings `memory.current` back to about 250-320 MiB.
* *Dropping groups.* The first revision dropped the old go and pulser groups inside one
  flush: 1.5 s at 1.3 M and up to 24 s at 5.2 M. They are now reaped 250,000 rows per
  flush, which raised the benchmark's 100-block flush median from about 130 ms to about
  130-230 ms (1.3 M) while tables were being reaped. On mainnet an epoch has about 200
  such flushes, enough to reap about 50 M rows.
* *5.2 M.* The 5.2 M rows come from the first revision: the same aggregation, with the
  whole-table drop and a page release after each build. Two re-runs with the final code
  could not start: the generator, which holds the whole synthetic state in RAM, was
  OOM-killed in the 6 GB container. Those rows are labelled in the results file.
  The review probe below measured 5.2 M with the final code: the generator runs outside
  the limit (it is a test harness), every measured phase inside it.

**Memory and crash review** (adversarial, after the fidelity review;
`packages/vibe-cardano/tests/ledger/test_stake_snapshot_adversarial.py`, failing tests
first). Four defects, each fixed in its own commit:

| Finding | Effect | Fix |
|---|---|---|
| SNAP released the store lock between the mark's `INSERT ... SELECT` and the per-pool sums, and the sums' statements on the main connection ran without it | A flush on another thread (the LedgerDB's) in between moved the anchor: the SQL sums came from the old anchor's `pool_delegators` rows and the diff corrections from the new one, so `spssStake` / `spssNumDelegators` and two epochs later `PoolDistr` were wrong (reproduced) | `snap_shot_from_instant_stake` holds the lock from the mark's build to the `pools` commit; the parallel readers take no store lock, so a concurrent flush waits for SNAP |
| `stored_snap_shot` (a restart reattaching the anchor's snapshots) scanned each `active` table for the total and the size | 273 MiB (1.3 M) and 528 MiB (2.6 M) of page cache left charged to `memory.current` after a restart; the published idle figure was taken after the benchmark dropped the cache itself | `frozen_groups` records each stake group's total (as text: an `Integer`, `Stake.hs:157-160`) and size in the transaction that builds it; reattaching reads no row (0.15 s at every scale) |
| A reader open across the boundary makes its `TRUNCATE` checkpoint partial; SQLite reuses the WAL from its start but never shrinks it | The WAL file stays at the builds' size (1.3 GB at 5.2 M with a scan open), its pages cached, until the next boundary | `PRAGMA journal_size_limit` (64 MiB) on every store connection: the first WAL reset after the reader ends truncates it |
| With a reader open, the release's checkpoint waited for it through the connection's busy handler (5 s, under the store's lock), and its page drop came before the checkpoint that later wrote the pinned frames into the file | The boundary stalled 5 s; three flushes after the reader ended `memory.current` was still 1.97 GB at 5.2 M with the WAL limit, 3.25 GB without | The release's checkpoint runs without the busy handler and the release is redone after each flush until a checkpoint completes: 67-72 MiB three flushes later at 1.3 M and 5.2 M (`linux_boundary_probe_walpin.json`). Since follow-up 3 the redo is the maintenance step's, off the tip path (below) |

Checked and found sound (tests kept as regression guards): a SIGKILL at every phase (the
mark's build; after its commit, before the `pools` table; inside the `pools`
transaction; inside the DRep pulser's copy; between the release's checkpoint and its
page drop; mid-reap inside the retiring flush; mid-reap in a later flush; while a fresh
snapshot load streams a mark or `psDRepState`; after the flush) leaves one anchor with
exactly its groups, a later build gets fresh table names, every retired table is reaped,
and no staging file is left. A scan that has started keeps its rows while its group is
retired, deleted and dropped under it (its read transaction is a WAL snapshot). A held
`DRepState` delegator set, the rest of a `split_at` or a running `ordered_items` keeps
its group registered; a rotation whose version was discarded and a build that failed
after its `active` commit are retired by the next flush. Anonymous memory grows by 15-73
MiB during a boundary at every scale: no table is loaded into Python.

Independent numbers (`benchmarks/state_store/linux/boundary_probe.py`: own clock, a
5 ms sampler of cgroup v2 `memory.current` / `memory.stat` and `/proc/self/status`, and
`memory.peak` before and after each boundary; same synthetic state and blocks as above;
four boundaries per run, cold and warm; `benchmarks/state_store/results/linux_boundary_probe.json`):

| | 1.3 M accounts | 2.6 M | 5.2 M |
|---|---|---|---|
| Whole boundary (SNAP + `PoolDistr` + pulser copies + release) | 4.7-5.3 s | 8.7-10.0 s | 18.5-24.5 s |
| of which SNAP (`rotate_snapshots`) | 2.4-2.8 s | 4.4-5.5 s | 9.6-12.2 s |
| of which the DRep pulser's copies | 2.2-2.6 s | 4.2-4.8 s | 8.5-12.1 s |
| Peak `memory.current` during the boundary (sampled max, equal to `memory.peak`; warm includes the probe's read-through of the file) | 1,160-1,904 MiB | 2,026-3,406 MiB | 3,409-3,606 MiB |
| of which peak anon / `file_dirty` / WAL file | 300 / 258 / 232 MiB | 301 / 376 / 457 MiB | 310 / 375 / 921 MiB |
| `memory.current` right after the release | 254-303 MiB | 256-319 MiB | 257-313 MiB |
| Idle after a restart (fresh copy of the store file, cold, nothing dropped) | 33 MiB | 36 MiB | 37 MiB |
| One streaming pass over go, then idle | +95 MiB | +180 MiB | +368 MiB |
| 100-block flush median, no retired tables / while reaping | 119-120 / 200-219 ms | 176-180 / 256-279 ms | 243-258 / 331-392 ms |

* *The 5 s target is missed at 2.6 M and 5.2 M,* by about 2x and 4-5x, for the whole
  boundary; SNAP alone is at the target at 2.6 M. The cost is single-writer row
  copying, about 2 µs a row, three copies of the account-sized tables per boundary
  (the mark's active stake, the pulser's accounts and its instant stake) plus the
  DRep delegators. With the lock now held through SNAP, every store read on the main
  connection waits for the boundary too (scans on reader connections do not).
* *Page cache after the boundary's consumers.* A pass over the go snapshot (the
  reward calculation, 4.14 / 4.15) leaves its table cached: +368 MiB at 5.2 M. The DRep
  pulser's pass over its copies (4.16) will do the same for about 0.9 GB. The boundary's
  release drops the whole file, so these accumulate for at most one epoch; dropping a
  group's own pages after its pass needs their file offsets (SQLite's `dbstat`), and is
  left for those modules.
* *Between boundaries.* With nothing dropped, `memory.current` at the end of a
  benchmark epoch (2,660 blocks of flushes and reaps, the k versions of diffs held:
  210-290 MiB of anon) was 500-690 / 625-830 / 760-980 MiB at 1.3 M / 2.6 M / 5.2 M
  accounts; 1,320 MiB after the first 5.2 M epoch, which follows the load and the
  benchmark's own scan of the accounts (`linux_boundary_probe_rerun.json`, whose times
  are not used).
* *Peak memory is page cache.* The boundary peak is the source tables read and the
  groups' pages and WAL written; at most 376 MiB of it is dirty at once, anon stays near
  300 MiB, and no run swapped or was OOM-killed.

**Follow-up: `checkpoint()` without a reader wait** (open question 12 of the review).
`StateStore.checkpoint()` (and so the end of a non-fresh load) still ran its `TRUNCATE`
checkpoint through the 5 s busy handler while holding the store lock: a scan open across
it stalled every point read and flush for 5.4 s (the failing test). It now uses the
release's no-wait checkpoint, returns whether the checkpoint completed, and a partial
one is redone after each later flush until it completes
(`test_checkpoint_with_a_reader_open_never_waits_and_is_redone_after_a_flush`).
`scan()` holds one read transaction for a whole scan, and it is *not* exempt from #209's
rule that no read transaction outlives one call (corrected in follow-up 2, below): view
iteration (`views.py` `ordered_items` / `ordered`, the only callers of `StateStore.scan`)
and the ledger CBOR encoder (`binary/encoder.py`: `encode_map` and `encode_set` stream a
store view through them, M7.4.1b) go through it, and VNODE-597's pinned, paged reads (one short
read transaction per batch, with pre-images) convert them. Only the epoch boundary's
active-stake pass (`state_store/ledger.py` `_active_stake`, its own reader transaction)
and SNAP's bounded aggregation readers (`snapshots._read_parallel`) keep one
transaction by design. The frozen groups' streams (`snapshots._scan`, behind
`FrozenMap` / `FrozenSet`) also hold one read transaction per stream today.

**Follow-up: the durable-commit latency gate.** Decision 1 puts the UTxO in this file as
`utxo (k BLOB PRIMARY KEY, v BLOB) WITHOUT ROWID` (34-byte `TxIn` keys, MemPack `TxOut`
values). S6's backend, behind #209's seam, will commit its overlay inside
`StateStore.flush`'s one `BEGIN IMMEDIATE`, together with the account maps, the label and
the group retirement and reaping, and may fold every N blocks. Before that backend is
built, `benchmarks/state_store/linux/commit_gate.py` measures that one
`synchronous=FULL` commit. The setup:

* *Store.* The stores are loaded from the benchmark's synthetic components at 1.3 M, 2.6 M
  and 5.2 M accounts. A synthetic `utxo` table is added at mainnet's ratio: 11 M, 22 M and
  44 M rows. Keys are uniform random, values are 60-200 bytes. The files are 2.3, 4.7 and
  9.4 GB; at 5.2 M the file is larger than the 6 GB cgroup.
* *What one flush writes.* The account churn of N blocks goes through the real path
  (store-backed `conway_accounts` and `instant_stake` versions and the changed pools'
  delegator sets). A `StateStore` subclass writes the UTxO overlay in key order inside
  the same transaction: 2 x tx-count `TxIn`s deleted and as many inserted per block.
* *Block profiles.*
    * `mainnet`: 30 transactions per block, the densest mainnet epoch's average. Epoch
      525 had 624,145 transactions in about 21,000 blocks; the average over epochs
      523-622 is about 9.6 a block (cardano.org/insights/transactions). The account
      churn is the stake-snapshot benchmark's: 100 instant-stake changes, 10 withdrawals
      and one delegation in ten blocks.
    * `full`: a block at the 90,112-byte body limit, filled with about 300 small
      transactions. That is 600 + 600 UTxO changes, 600 instant-stake changes, 40
      withdrawals and one delegation per block.
* *Cases.* `cold` is a fresh container with a fresh copy whose pages are dropped,
  dropped again before each N. `warm` reads the account tables through, makes 100,000
  spaced point reads into `utxo` and runs a few unmeasured flushes first. In `reap-*` a
  4.4c reap is pending in every measured flush: a real DRep-pulser group is built and
  retired whenever the dead tables run out, so each flush also deletes 250,000 retired
  rows. `reap-cold` drops the file's pages at each such build, as the boundary does.
* *fsync share.* Every other flush runs under `synchronous=OFF` followed by an explicit
  `fdatasync` of the WAL and the database, timed apart. That flush's total equals the
  `FULL` flush's within a few percent.
* Python 3.14.11 (CPython), SQLite 3.46.1, Linux container, 6 GB cgroup, no swap. Results
  are in `benchmarks/state_store/results/linux_commit_gate.json`, with load average per
  row.

At 5.2 M accounts and 44 M UTxO rows, the time of one `synchronous=FULL` flush:

| Profile, N blocks per fold | cold p50 / p99 / max | warm p50 / p99 / max | reap pending, cold p50 / p99 / max | reap pending, warm p50 / p99 / max | fsync share (p50) | WAL after (max) | peak `memory.current` |
|---|---|---|---|---|---|---|---|
| mainnet, N = 1 | 0.04 / 0.08 / 0.08 s | 0.04 / 0.10 / 0.10 s | 0.29 / 1.85 / 2.40 s | 0.11 / 0.64 / 0.64 s | 1-18% | 5-25 MiB | 0.6-2.8 GB |
| mainnet, N = 10 | 0.34 / 0.75 / 0.93 s | 0.41 / 0.74 / 1.15 s | 0.68 / 1.82 / 1.91 s | 0.41 / 0.66 / 1.09 s | 14-22% | 9-34 MiB | 1.7-3.1 GB |
| mainnet, N = 100 | 4.2 / 7.9 / 7.9 s | 4.0 / 7.0 / 7.0 s | 3.3 / 6.4 / 6.4 s | 3.8 / 23.3 / 23.3 s | 29-35% | 91-115 MiB | 3.5-3.6 GB |
| full, N = 1 | 0.34 / 0.52 / 0.59 s | 0.26 / 0.33 / 0.39 s | 0.58 / 1.24 / 1.34 s | 0.42 / 0.84 / 0.95 s | 14-24% | 8-32 MiB | 1.4-3.1 GB |
| full, N = 10 | 3.2 / 5.4 / 5.4 s | 3.0 / 3.9 / 3.9 s | 3.3 / 5.9 / 5.9 s | 3.2 / 4.0 / 4.0 s | 29-39% | 74-99 MiB | 3.3-3.7 GB |
| full, N = 100 | 37 / 86 / 86 s | 28 / 44 / 44 s | 26 / 37 / 37 s | 27 / 28 / 28 s | 22-27% | 684-708 MiB | 3.3-3.8 GB |

The mainnet profile, p99 (max) of the `FULL` flush at every scale (each cell is the worse
of `cold` and `warm`, or of the two reap cases):

| N | 1.3 M / 11 M UTxO | 2.6 M / 22 M | 5.2 M / 44 M |
|---|---|---|---|
| 1, no reap / reap pending | 0.22 (0.35) / 0.43 (0.49) s | 0.14 (0.19) / 0.60 (0.81) s | 0.10 (0.10) / 1.85 (2.40) s |
| 10, no reap / reap pending | 0.44 (0.54) / 0.80 (1.03) s | 0.75 (1.48) / 1.34 (1.51) s | 0.75 (1.15) / 1.82 (1.91) s |
| 100, no reap / reap pending | 2.9 (2.9) / 4.0 (4.0) s | 5.6 (5.6) / 5.4 (5.4) s | 7.9 (7.9) / 23.3 (23.3) s |

Samples per cell: 150 / 75 / 30 `FULL` flushes for the mainnet profile and 60 / 20 / 6
for the full profile (N = 1 / 10 / 100). Anon stays at 106-278 MiB, and no run swapped
or was OOM-killed.

* *Gate.* The commit must stay well under the 20 s mainnet block interval (taken as
  p99 at most 2 s, a tenth of it, and max under 20 s). It also must not hold the store
  lock longer than a 4.4c boundary does (18.5-24.5 s whole, 9.6-12.2 s SNAP alone at
  5.2 M).
    * At 5.2 M the gate **passes for N = 1 and N = 10** with mainnet-like blocks:
      p99 at most 1.85 s and max at most 2.4 s in every case, reap included.
      The review's independent re-run on a busier machine (below) narrows that to N = 1.
    * With full blocks it passes for **N = 1 only**: p99 at most 1.24 s, max 1.34 s.
    * It fails for N = 100. The p99 is 6.4-7.9 s with mainnet blocks, one flush took
      23.3 s with a reap pending, and full blocks take 26-86 s.
    * A re-run of N = 100 recorded every flush
      (`linux_commit_gate_n100_rerun.json`). It ran at a higher load average (4-12, recorded
      per row), so its times are not comparable with the table. The spikes, 18-24 s for
      `FULL` flushes and up to 135 s for `OFF` ones, came with and without a reap and
      away from the pulser builds. They are not fsync, which `OFF` skips. A 100-block
      flush is I/O-bound and fragile under contention; ten-block flushes stayed under
      1.9 s in every case of the main run.
    * Against a 1 s slot, mainnet-like N = 1 and N = 10 pass without a reap (p99 at most
      0.75 s). With a reap pending they reach 1.8 s.
    * The two-file fallback (the UTxO in an `ATTACH`ed file) was not needed and was not
      measured.
* *Folding does not amortize at 5.2 M.* A flush costs about 150-185 µs per changed key
  whatever N is: random b-tree leaves of a file larger than the cgroup, read and
  rewritten. A mainnet-like block costs 35-42 ms of commit and a full block 260-370 ms.
  fsync is 1-39% of it, so `synchronous=NORMAL` would not rescue a large N. At 1.3 M,
  where most of the file stays cached, N = 100 does amortize (8.8 ms a block). The fold
  should therefore be bounded by size: about 2,500 changed keys (ten mainnet-like blocks,
  or one full block) keeps every measured case at p99 of at most 1.9 s.
* *Reap.* A pending reap adds about 0.25 s to every flush (250,000 rows deleted). Its
  spikes, up to 2.4 s, come from the checkpoints of its WAL.
* *Memory.* `memory.current` grows with the fold, from 0.6 GB at N = 1 cold to 3.6 GB at
  N = 100. That growth is the page cache of the leaves touched plus the WAL. The WAL
  after a 100-full-block flush is 684-708 MiB, above `journal_size_limit` until the next
  reset.
* *Open for S6 and Elder.*
    * Catch-up throughput: at 35-40 ms of commit per mainnet-like block at 5.2 M, a
      replay or a sync that commits every block durably would be capped near 25-30
      blocks a second by this commit alone.
    * The boundary's whole-file page drop now also drops the UTxO's cached pages.

**Review of the follow-up: the gate re-run independently.** A second probe,
`benchmarks/state_store/linux/commit_gate_review.py`, re-measured the gate with its own
choices so that a shared mistake would show as a disagreement. It used its own timer,
ran every measured flush under `synchronous=FULL` (asserted before each, with no `OFF`
flushes interleaved) and wrote the overlay from another hook in the same transaction.
In its `pre` cases the `TxIn`s and stake entries were read before the flush, as block
validation reads them. The machine was busier than in the first run (load average
recorded per row; the stores took 1.3-1.5 times as long to generate). Python 3.14.11
(CPython), SQLite 3.46.1. Results: `benchmarks/state_store/results/linux_commit_gate_review.json`.

At 5.2 M accounts and 44 M UTxO rows, mainnet-like blocks, one `FULL` flush, p50 / p95 /
max in seconds:

| N | cold | warm | warm, pre-read | reap pending, pre-read |
|---|---|---|---|---|
| 1 | 0.11 / 0.18 / 0.44 | 0.08 / 0.18 / 0.47 | 0.03 / 0.07 / 0.13 | 0.24 / 0.73 / 1.83 |
| 10 | 0.83 / 1.40 / 5.39 | 0.71 / 1.81 / 5.55 | 0.41 / 0.56 / 0.67 | 3.77 / 7.35 / 7.44 |
| 100 | 7.6 / 11.5 / 11.5 | 11.0 / 15.4 / 15.4 | 9.0 / 39.8 / 39.8 | 12.8 / 34.1 / 34.1 |

Full blocks (warm, pre-read) took 0.69 / 1.91 / 3.29 s at N = 1 and 7.9 / 14.5 / 14.5 s
at N = 10. The cases ran 100 / 30 / 8 flushes (60 / 20 / 6 with a reap; 40 / 10 for full
blocks). At 2.6 M accounts, N = 10 reached 1.35 s cold and 2.35 s warm.

* *The verdict is narrower than the first run's.* Only **N = 1 passes robustly** at 5.2 M.
  A run of 1,500 consecutive one-block flushes had p99 0.35 s and max 2.6 s. With a reap
  pending, p99 was 1.73 s.
    * N = 10 stays under 20 s and under a boundary's lock hold, but three of its four cases
      had a flush of 5.4-7.4 s. That is above the 2 s p99 the gate set, so N = 10 passes
      only on a quiet machine.
    * N = 100 fails. One flush took 39.8 s, longer than a 4.4c boundary holds the lock.
    * Full blocks at N = 1 reach 3.3 s.
    * The first run's 2,500-changed-key fold leaves no margin under contention. About
      250 (one mainnet-like block) is the size that held in every case.
* *The fsync is real.* Under `strace -f -e fsync,fdatasync` a cold 2.6 M run of 51 commits
  made 86 `fdatasync`s of the WAL and 18 of the database file. That is at least one WAL
  sync per commit, plus a WAL and a database sync per auto-checkpoint. A 4 KiB
  `fdatasync` on the container's volume took 0.34 ms at p50 and 3.3 ms at p99. A disk
  without power-loss protection can be slower, which would raise the fsync share.
* *The WAL stays bounded.* Over the 1,500 flushes it never passed 4.7 MiB; a 100-block
  fold left 86-111 MiB. Anon stayed at 104-127 MiB. `memory.current` rose only with page
  cache (inactive file pages), and closing the store and dropping its pages brought it back
  to within 8-17 MiB of the baseline. That difference is the probe's own anon.
* *A boundary release that a reader made partial lands on the next flush.* A scan open
  across the DRep pulser build left `_release_retry` set. The next one-block flush then
  checkpointed a 929 MiB WAL and dropped the file's pages, which took 3.9-5.7 s instead of
  about 0.05 s. That is under a boundary's own lock hold, but it is a tip flush, and S6's
  flush scheduling should expect it. *Fixed in follow-up 3* (below): the tip flush no
  longer carries it.
* *Defect found and fixed: the anchor moves before the post-commit housekeeping.* The
  redone checkpoint (new in this follow-up) and the redone bulk release ran after `COMMIT`
  but before `flush` advanced the anchors. If either raised (an I/O error, a full disk
  while checkpointing), the rows were durable but the lineage still named the old anchor,
  so a version older than the committed one read the new rows through its stale diffs: a
  value it never had, with no `StaleVersionError`. The fix moves the anchors before the
  housekeeping
  (`test_a_housekeeping_error_after_the_commit_still_advances_the_anchor`). The
  `checkpoint()` change itself takes no new lock, and the retry flag is cleared only by a
  checkpoint that completes (after a later flush, once the reader has gone). WAL growth
  while a scan stays open remains VNODE-597's.
* `test_every_committing_connection_is_wal_and_synchronous_full` checks WAL,
  `synchronous=FULL` and `journal_size_limit` on the writer, including the one a fresh load
  opens, and that reader connections are `query_only`.
* *The harness needed the cbor2 fork.* After main's #197 the node's packages import cbor2,
  so the image of `benchmarks/state_store/linux/Dockerfile` now installs the fork's
  wheel the lock file pins (6.1.5.post5 then, 6.3.0.post1 since M7.1.4d).

**Follow-up 2: the cheap boundary fixes (decided by Elder Millenial, 2026-12-22).** The
review probe measured the whole boundary at 4.7-5.3 / 8.7-10.0 / 18.5-24.5 s against a
target of under 5 s at 2.6 M and 5.2 M accounts. Elder chose to build only the cheap
fixes, without changing the frozen-group layout (the `stake`, `drep_pulser` and
`pulsing_snapshot` kinds and their tables stay), to re-measure, and to stop there if the
target was still missed:

* *(a) Pool ids.* The pool column of a stake group's `active` table and of the pulser's
  `accounts` copy holds a small integer from a store-wide `pool_ids` dictionary
  (`id INTEGER PRIMARY KEY, pool BLOB UNIQUE`; schema 3) instead of the 28-byte key hash.
  *(Follow-up 6, Elder's decision of 2026-12-23: ids stay in `active` only; the pulser's
  `accounts` copy holds the hash again. See "Follow-up 6" below.)*
  The boundary gives the registered pools (`psStakePools`) and the pools its diffs name
  an id first, inside the build's transaction, and the `INSERT ... SELECT` writes
  `coalesce(p.id, a.pool)` through a `LEFT JOIN pool_ids`. A delegation to a pool the
  dictionary lacks (an anchor account delegated to a pool that is not registered) keeps
  its hash, so the column is exact either way (`test_snapshot_tables_store_registered_pools_as_small_ids`).
  The dictionary only grows and is never renumbered, so every group, and the anchor's
  groups after a restart, can resolve its ids. An id assigned by a build that rolls back
  vanishes with that build's rows, and every rollback path replaces the store's id →
  `KeyHash` cache (`test_pool_ids_survive_a_rolled_back_build_and_a_restart`). The cache
  is one (file generation, dictionary) pair, replaced and never emptied in place, because
  its hit path takes no lock (`test_a_rollback_never_empties_the_pool_names_a_reader_is_using`).
  An id names a pool of its own file's dictionary only: a fresh load starts a new file
  with its own numbering, so a row of the replaced file (the rest of a stream's fetched
  batch) raises `StaleVersionError` instead of being named through the new file's ids
  (`test_a_stream_across_a_fresh_load_never_reads_its_pool_ids_in_the_new_file`; found by
  the follow-up's adversarial review). Keys do not change,
  so every stream is still in Haskell's `Ord`, and every CBOR byte is Haskell's (all
  goldens and both devnet states).
* *(b) A narrower pulser copy.* The pulser's `accounts` copy keeps only the columns the
  DRep pulser reads: the balance and the DRep delegation (`computeDRepDistr`,
  `DRepPulser.hs:200-242`), the stake-pool delegation (`computeDRepDistr` with a
  proposal deposit, and `defaultStakePoolVote` through `reAccounts`,
  `Governance.hs:564-581`). The deposit is never read, and `DRPulsing` is encoded as the
  `DRComplete` of `finishDRepPulser` (`DRepPulser.hs:468-472`), so it is not copied. Its
  rows read back as `DRepPulserAccount` (balance, stake-pool delegation, DRep
  delegation; `ConwayAccountState`'s field names). `dpInstantStake` and `dpDRepState`
  keep all their columns. The pulser sees exactly `setFreshDRepPulsingState`'s
  `dpAccounts` / `dpInstantStake` / `dpDRepState` contents (`Governance.hs:500-507`)
  projected onto what it reads (`test_drep_pulser_accounts_copy_only_what_the_pulser_reads`).
  The copies insert their diffs in key order and take the row count from `rowcount`
  instead of a `count(*)` scan.
* *Fusion was measured and not built.* Fusing the instant stake into the accounts copy
  (one pass over `conway_accounts LEFT JOIN instant_stake`) needs a per-row join. On the
  2.6 M store it took 2.3 s, plus 0.6 s for the instant stake of credentials without an
  account (Haskell's `InstantStake` keeps them). The two plain copies took about 1.6 s
  together. Deriving the mark from a fused copy (0.7 s) does not pay for the fused copy.
  The pulser is set after SNAP, POOLREAP and ENACT, so its version is in general not the
  mark's. One `INSERT ... SELECT` per table is the minimum.

The re-measure ran the same probe as before (`boundary_probe.py`: Linux container, 6 GB
cgroup, no swap, cold and warm, four boundaries per run). The commit before the change
(`git archive` of it, with the new probe in it) and the new code ran side by side,
interleaved per account count and case, in one session
(`benchmarks/state_store/results/linux_boundary_probe_pool_ids.json`; container load
average per row). The machine was busier than in the review: the "before" figures are
slower than the review's. The 5.2 M warm runs were contended (100-block flushes of
0.8-2.9 s instead of about 0.4 s), so their times are not used. An interleaved
before/after/before/after re-run at 5.2 M was stopped: the machine got busier still, and
its first "before" boundary took 57 s (22 s in the main run).

| | 1.3 M before → after | 2.6 M before → after | 5.2 M (cold) before → after |
|---|---|---|---|
| Whole boundary, median cold / warm | 6.9 / 6.7 → 6.1 / 5.5 s | 10.3 / 10.7 → 15.8 / 10.6 s | 22.3 → 31.2 s |
| Whole boundary, range | 5.5-15.3 → 5.4-6.6 s | 9.6-12.3 → 10.1-24.3 s | 20.8-24.0 → 26.7-53.7 s |
| SNAP (`rotate_snapshots`), median cold / warm | 3.5 / 3.2 → 3.1 / 2.9 s | 5.1 / 5.1 → 8.0 / 5.4 s | 11.4 → 17.8 s |
| DRep pulser copies, median cold / warm | 3.4 / 3.4 → 3.0 / 2.6 s | 5.1 / 5.3 → 7.8 / 5.1 s | 10.7 → 14.7 s |
| Peak `memory.current` (= `memory.peak`) | 1,122-1,780 → 1,038-1,601 MiB | 1,984-2,653 → 1,757-2,564 MiB | 2,157-3,124 → 2,161-3,032 MiB |
| Peak anon | 286-302 → 286-302 MiB | 286-302 → 286-302 MiB | 281-311 → 281-311 MiB |
| Peak `file_dirty` | 157-258 → 186-215 MiB | 285-324 → 237-356 MiB | 262-320 → 284-334 MiB |
| Peak WAL | 232 → 189 MiB | 457 → 376 MiB | 921 → 760 MiB |
| `memory.current` right after the boundary | 258-302 → 255-304 MiB | 256-319 → 258-302 MiB | 253-310 → 258-321 MiB |
| Mark `active` table | 90.3 → 56.1 MiB (76.7 → 47.6 B a row) | 175.5 → 110.0 MiB | 363.4 → 227.7 MiB (77.1 → 48.3 B) |
| Pulser `accounts` table | 122.0 → 82.5 MiB (98.4 → 66.6 B a row) | 246.4 → 166.7 MiB | 495.2 → 335.2 MiB (99.8 → 67.6 B) |
| Pulser `instant_stake` / `drep_delegators` | 55.6 → 52.2 / 52.7 MiB (unchanged) | 101.7 / 105.3 MiB (unchanged) | 209.5 / 210.6 MiB (unchanged) |
| Store file after the boundary's flush | 638-1,350 → 562-1,091 MiB | 1,264-2,842 → 1,119-2,342 MiB | 2,547-6,053 → 2,252-4,976 MiB |
| Idle after a restart (cold, nothing dropped) / after one pass over go | 34 / +95 → 34 / +60 MiB | 37 / +180 → 37 / +114 MiB | 43 / +367 → 37 / +232 MiB |

* *The 5 s target is still missed* at 2.6 M (about 10-11 s on an uncontended run) and
  5.2 M (22-31 s cold). Per the decision, work stopped after measuring: option (e), one
  shared boundary table with the mark and the pulser as views, was not started. Option
  (c), attached files, is rejected (one database). Option (d), accepting the pause, is
  the fallback and is Elder's to choose. *(Decided 2026-12-23: option (d); see
  "Follow-up 6" below.)*
* *Pool ids save bytes, not time.* The mark's `active` rows shrink by 38% and the
  pulser's `accounts` rows by 32%. The WAL peak drops by 17-19%, the store file by
  12-20%, and a pass over go caches 35-37% less. The `LEFT JOIN pool_ids` costs about as
  much as the bytes save. In an interleaved A/B of the statements alone on the 2.6 M
  store (three repetitions, statement plus commit), the mark took 3.1 s with hashes and
  3.8 s with ids. The pulser's accounts copy took 2.4 s as before (deposit, hash), 2.9 s
  narrow with ids, and 2.4-3.9 s narrow with hashes. At 1.3 M the boundary was 10-18%
  faster. At 2.6 M warm it was unchanged and at 2.6 M cold slower. At 5.2 M cold it was
  slower. Busy-machine noise is the same size as these differences.
* Anon is unchanged (the boundary overlay is the same). `memory.current` after the
  boundary is back to 255-321 MiB.
* *mmap and the parallel readers* (approved by Elder Millenial, 2026-12-22, as
  store-internal and bounded; `snapshots._read_parallel`, `_mapped_reads`): all the
  figures above were taken with them on. The pages they map are page cache (`file`), so
  they appear in `memory.current` and not in anon, which peaked at 311 MiB. Since
  M7.7.12f (lane S6) the readers' `ThreadPoolExecutor` runs masked from its first
  `submit` to its shutdown, so a throw can no longer leave `concurrent.futures`'
  process-wide `_global_shutdown_lock` held (the storage gap entry "throw-safe storage
  locks").

*The once-per-boundary page drop, both ways* (Elder's decision 3: no new drops; the
existing `StateStore._release_bulk_pages` stays the default, and a store-internal
constructor switch `StateStore(..., release_bulk_pages=False)` keeps the WAL checkpoint
and truncation but skips the drop, `test_the_bulk_page_drop_is_a_constructor_switch`).
New code, same session; the 100 blocks after each boundary and its flush made 1,204-1,213
point reads into the store:

| | 1.3 M drop / no drop | 2.6 M drop / no drop | 5.2 M drop / no drop |
|---|---|---|---|
| `memory.current` right after the boundary | 255-304 / 827-1,415 MiB | 258-302 / 1,392-2,253 MiB | 258-321 / 1,419-2,411 MiB |
| 1 s after the boundary's flush | 473-542 / 905-1,480 MiB | 541-606 / 1,472-2,318 MiB | 492-738 / 1,552-2,471 MiB |
| Highest over the next 100 blocks | 477-545 / 906-1,482 MiB | 545-610 / 1,472-2,318 MiB | 501-742 / 1,556-2,472 MiB |
| Anon after the flush | 252-287 / 255-286 MiB | 249-285 / 258-285 MiB | 250-295 / 239-292 MiB |
| Read from storage by the next 100 blocks (page-cache misses, read-ahead included) | 2.9-3.3 / 0 MiB | 3.8-4.1 / 0 MiB | 4.2-4.2 / 0-0.05 MiB (cold) |
| Time of the next 100 blocks | 0.10-0.28 / 0.09-0.14 s | 0.14-1.01 / 0.15-0.27 s | 0.31-1.90 / 0.30-0.36 s (cold) |
| The boundary's flush | 1.9-2.2 / 1.2-1.5 s | 2.8-16.7 / 1.6-2.8 s | 11-23 / 4.3-8.6 s (cold) |
| Peak `memory.current` during the boundary | 1,038-1,601 / 1,040-1,610 MiB | 1,757-2,564 / 1,798-2,614 MiB | 2,161-3,032 / 2,264-3,124 MiB |

* With the drop, the next 100 blocks read 3-4 MiB from storage (about 0.6-0.9 of a
  4 KiB read per point read, read-ahead included). That costs them about 0.1 s in all at
  1.3 M and 2.6 M. Without it, they read nothing, and the boundary's flush is 0.6-1.3 s
  faster at 1.3 M and 2.6 M. The cost of not dropping is 0.6-1.7 GB more `memory.current`,
  held until the kernel reclaims it, and it grows with the store.
* Decision 3 (Elder Millenial, 2026-12-22) stands: the existing once-per-boundary drop
  stays as the default, and no other drop is added.

*Docstring correction (Elder, 2026-12-22).* `StateStore.scan()` holds one read
transaction per scan, and it is not exempt from #209's rule: view iteration and the CBOR
encoder go through it, and VNODE-597 converts them (above, under the `checkpoint()`
follow-up; the store module's "Reads" bullet and `scan()`'s docstring say the same).

*Assigned elsewhere (not built here).* The ops review assigned the boundary-tick
memoization to M7.6.6 ChainSel, M7.8.9 mempool and the forge module: they memoize the
state at the first slot of the new epoch, keyed on (version, target epoch), and run the
rest of the tick per call. S6's account reads during a boundary tick go through
VNODE-597's pins.

**Review of follow-up 2 (fidelity and memory, 2026-12-23).** The pool ids and the narrow
pulser copy were attacked for disagreement with Haskell, and the boundary was re-measured
with a separate harness.

* *Two defects, failing tests first, fixed.* Both were in the id → `KeyHash` reading, not
  in the stored bytes. (1) A stream that had fetched a batch before a fresh load named the
  rest of that batch through the *new* file's `pool_ids`, whose numbering differs, so
  id 1 could name another pool. Now `StateStore.pool_name` takes the group's file
  generation and raises `StaleVersionError` for a replaced file. (2) A rollback emptied
  the shared id cache in place while a reader on another thread was in its lock-free hit
  path, so the reader got a `KeyError` for an id that is in the file. The cache is now
  one (file generation, dictionary) pair, replaced on every rollback.
* *Held up.* Pools registered and retired between boundaries, accounts delegated to
  unregistered pools, rollbacks across boundaries and a restart, with every version's
  snapshots encoding as the in-memory reference's and every pulser copy equal to the
  reference's `dpAccounts` projection, `dpInstantStake` and `dpDRepState`
  (`test_pool_ids_and_pulser_follow_the_reference_through_pool_churn`, both devnet
  states, two seeds). Ids are never renumbered. SIGKILL once a fresh load's mark has
  assigned its ids leaves the old store (`load-pool-ids`). The narrow copy keeps every
  key, so `done`'s `Map.size` and `pulseM`'s key order are Haskell's. What reads
  `reAccounts` (`defaultStakePoolVote`, `Governance.hs:573-577`) reads only the DRep
  delegation, and `RatifyEnv`'s `EncCBOR` (`Governance/Internal.hs:640-652`) is used by
  the ledger's tests only, never by the node's encoders.
* *Independent numbers* (`benchmarks/state_store/linux/boundary_review.py`: own clock with
  wall and CPU time per phase, and its own sampler process reading `memory.current`,
  `memory.stat`, `/proc/<pid>/status` and the WAL size every 2 ms; Linux container,
  6 GB cgroup, no swap; two boundaries per run; the commit before follow-up 2, the new
  code, and the new code with `release_bulk_pages=False`, interleaved per account count
  and case; with no other test suite or benchmark running, host load 2.4-5.1,
  container load 1.0-2.4; `benchmarks/state_store/results/linux_boundary_review.json`):

| | 2.6 M before → after | 5.2 M before → after |
|---|---|---|
| Whole boundary, cold and warm | 7.80-8.08 → 8.18-8.42 s | 15.23-16.13 → 16.08-16.82 s |
| SNAP | 4.04-4.30 → 4.34-4.51 s | 8.31-9.02 → 8.49-9.13 s |
| DRep pulser copies | 3.64-3.73 → 3.80-3.91 s | 6.77-7.02 → 7.49-7.63 s |
| CPU time of the boundary (parallel readers) | 8.9-9.2 → 9.2-9.4 s | 18.1-21.3 → 18.5-21.4 s |
| Peak `memory.current` (= `memory.peak`), cold / warm | 2,020-2,024 → 1,793-1,797 / 2,029-2,666 → 1,804-2,295 MiB | 2,956-3,161 → 3,340-3,364 / 3,812-4,550 → 3,348-4,362 MiB |
| Peak anon (`RssAnon`) during the boundary | 303-306 (285-288) → 303-306 (285-288) MiB | 298-306 (280-288) → 298-306 (280-288) MiB |
| Anon before the boundary → right after it, old code; new code | 230-252 → 236-265; 231-257 → 242-271 MiB | 230-259 → 235-282; 230-264 → 239-288 MiB |
| Peak WAL | 456-457 → 376 MiB | 921 → 760 MiB |
| `memory.current` right after the boundary | 249-278 → 253-282 MiB | 250-297 → 258-305 MiB |
| WAL 1 s after the boundary's flush | 64 → 64 MiB | 64 → 64 MiB |
| Store file after the boundary's flush | 1,264-1,893 → 1,119-1,603 MiB | 2,547-3,827 → 2,252-3,236 MiB |

* *The 5 s target is missed* at 2.6 M (8.2-8.4 s) and 5.2 M (16.1-16.8 s), and follow-up 2
  made the boundary about 6% *slower* (medians 7.86 → 8.31 s and 15.54 → 16.40 s) on a quiet machine, consistently, with no overlap
  at 2.6 M. The mark-only and pulser-only statements explain it. The harness's
  `statements` A/B ran each statement alone on a warm, mapped store, three shuffled
  repetitions, statement plus commit:

| Statement | 2.6 M | 5.2 M | Table |
|---|---|---|---|
| Mark `active`, pool hashes | 1.55-1.58 s | 3.44-3.77 s | 188 / 375 MiB |
| Mark `active`, pool ids (`LEFT JOIN pool_ids`) | 1.82-1.83 s | 4.04-4.15 s | 118 / 235 MiB |
| Pulser `accounts`, all columns, hashes (before) | 0.92-0.93 s | 1.91-1.93 s | 249 / 497 MiB |
| Pulser `accounts`, narrow, hashes | 0.83-0.85 s | 1.74-1.77 s | 238 / 475 MiB |
| Pulser `accounts`, narrow, ids (follow-up 2) | 1.24-1.30 s | 2.67-2.73 s | 169 / 337 MiB |

  The id join costs 0.3-0.6 s on the mark and 0.4-0.9 s on the pulser copy. It
  shrinks the tables by 29-37%, the WAL peak by 17-18% and the store file by 11-16%.
  The narrow copy on its own (hashes) is 8-10% faster than the full copy. No measured
  combination comes near 5 s.
* *mmap and the parallel readers leave nothing behind.* After every boundary no mapping
  of the store file is left in `/proc/self/maps`, the eight pooled reader connections
  are idle, the WAL is back to its 64 MiB `journal_size_limit` after the flush in every
  run (no reader pins it), and anon is back within 5-25 MiB of its value before the
  boundary, in both trees alike. Anon peaks at 298-306 MiB during SNAP, 50-75 MiB above
  the anon before the boundary. The new code's anon after the boundary is about 5 MiB
  above the old code's.
* *The page-drop switch behaves as documented.* With `release_bulk_pages=False` the WAL is
  still checkpointed and truncated (64 MiB) and nothing is dropped. Drop / no drop, new
  code:

| | 2.6 M drop / no drop | 5.2 M drop / no drop |
|---|---|---|
| `memory.current` right after the boundary | 253-282 / 1,389-1,923 MiB | 258-305 / 2,538-3,611 MiB |
| 1 s after the boundary's flush | 543-596 / 1,468-1,989 MiB | 664-738 / 2,621-3,675 MiB |
| After the next 100 blocks | 546-600 / 1,467-1,989 MiB | 668-743 / 2,621-3,676 MiB |
| Anon after the next 100 blocks | 251-271 / 251-271 MiB | 249-287 / 249-287 MiB |
| Read from storage by the next 100 blocks (1,207-1,213 point reads) | 3.94-3.97 / 0 MiB | 4.15-4.25 / 0 MiB |
| Time of the next 100 blocks | 0.083-0.094 / 0.056-0.060 s | 0.087-0.093 / 0.055-0.057 s |
| The boundary's flush | 2.12-2.23 / 1.01-1.16 s | 3.03-3.20 / 1.35-1.50 s |
| Whole boundary | 8.18-8.42 / 8.14-9.12 s | 16.08-16.82 / 15.93-17.09 s |

  With the drop, the next 100 blocks pay about 0.03 s and 4 MiB of reads, and the
  boundary's flush pays 1.0-1.7 s. Without it, `memory.current` stays 1.1-3.3 GB higher
  until the kernel reclaims it.

**Follow-up 3: the boundary's WAL backlog off the tip path** (PR #208 question 17,
2026-12-23). A scan open across the boundary's builds makes the boundary's checkpoint
partial: a checkpoint stops at the oldest reader's end mark (SQLite,
[Write-Ahead Logging](https://www.sqlite.org/wal.html), "Concurrency"). The builds then
stay in the WAL (929 MiB at 5.2 M accounts), and the next *tip* flush copied them into
the database file. Two things in that flush did the copy. The redone release did. So did
SQLite's automatic checkpoint, which is PASSIVE and runs inside the `COMMIT` that finds
the WAL at 1,000 pages or more ("Automatic Checkpoint"). The WAL keeps its frame count
until it is rewound, so the first small commit after the reader ended copied the whole
backlog. A 153 MiB local reproduction went into the file inside one small `UPDATE`.

The fix (`StateStore.maintain`, `run_maintenance`; `state_store/store.py`):

```mermaid
sequenceDiagram
    participant B as Boundary (store lock)
    participant T as Tip flushes (store lock)
    participant M as Maintenance (own connection, no store lock)
    participant S as SQLite WAL
    B->>S: TRUNCATE checkpoint, no busy handler
    S-->>B: partial (a scan pins the WAL)
    B->>B: page drop, autocheckpoint off, pending
    T->>S: COMMIT appends frames, no checkpoint
    Note over M: woken when the scan ends (or 10 ms..1 s retry)
    M->>S: PASSIVE checkpoint: the backlog into the file (never waits)
    M->>S: TRUNCATE, no busy handler: frames since, WAL to 0 bytes
    M->>T: under the store lock: autocheckpoint back on, pending cleared
    M->>M: the boundary's page drop
```

* *No checkpoint on the tip path while a backlog is pending.* The writer's automatic
  checkpoint is off (`PRAGMA wal_autocheckpoint=0`) from the partial release until the
  step completes. `flush` runs no checkpoint then either; the small redone
  `checkpoint()` (follow-up 1) is kept when no backlog is pending. Tip commits only
  append to the WAL, which they did anyway, because a WAL is not rewound before every
  frame in it is checkpointed. `journal_size_limit` is unchanged.
* *The step runs on its own connection, outside the store lock.*
  * It first runs a PASSIVE checkpoint
    ([`sqlite3_wal_checkpoint_v2`](https://www.sqlite.org/c3ref/wal_checkpoint_v2.html)).
    PASSIVE never invokes the busy handler and needs no writer lock, so tip flushes and
    point reads go on while it copies.
  * Once the copy reaches every frame that was in the WAL, it runs a `TRUNCATE` with the
    busy handler off. That takes the writer lock only if it is free, copies the few
    frames committed since, and truncates the WAL to zero bytes.
  * Then, under the store lock, it turns the automatic checkpoint back on. Outside the
    lock it does the boundary's page drop: the same once-per-boundary drop the old retry
    did, not a new one (Elder, 2026-12-22).
  * A reader still pinning the WAL makes a step return `False`, and nothing waits.
* *Page drop.* `posix_fadvise(DONTNEED)` only evicts clean cached pages and leaves dirty or
  mapped ones. A running reader loses no data; it re-reads a dropped page.
* *Lock order:* `_lock` → `_maint_lock`. A fresh load's swap and `close` hold the store
  lock and wait for a step in progress. `maintain` takes each lock alone, never one inside
  the other, and its SQLite locks never wait. A fresh load or a close drops the pending
  step with the file. A step finishes only the backlog it started with: a release made
  partial meanwhile keeps it pending.
* *Crash safety is unchanged.* A checkpoint never changes committed content. SQLite syncs
  the WAL before content moves into the database, and syncs the database before the WAL
  is reset (wal.html, "Checkpoint"; `synchronous=FULL` on the step's connection too). A
  crash before the reset replays the WAL on the next open.
* *Who calls it.* *Since M7.4.4d (VNODE-780):* the ChainDB. The sqlite backend's
  `SqliteResources.maintenance()` returns the store's `run_maintenance`, the V2 LedgerDB
  passes it on (`backend_maintenance`, a vibe-only method, not a field of Haskell's
  `LedgerDB` record, so not of the contract type), and `launch_bg_tasks` forks it as the linked
  thread `LedgerDB.storeMaintenance` of `cdbRegistry`, right after
  `ChainDB.ledgerDbTaskWatcher`, and cancels it right after the watcher in
  `cdbKillBgThreads`. `closeDB` kills the background threads before it closes the
  LedgerDB (`Impl.hs:430-466`), so the loop has ended before `release_resources` closes
  the store. In memory there is no job. The text below is from before M7.4.4d.
  `state_store.driver.open_with_maintenance(registry, state_dir)`
  (M7.8.16c, VNODE-613). It allocates the store in the LedgerDB's `ResourceRegistry`, with `close` as
  its release, and then forks `run_maintenance` as the linked thread `ledgerdb-maintenance`
  (`fork_linked_thread`, #177). Haskell's `launchBgTasks` forks
  `ChainDB.ledgerDbTaskWatcher` in `cdbRegistry` the same way
  (`ChainDB/Impl/Background.hs:107-115` at 88ae3dbc), so an error in the step takes the
  node down. Nothing in the node calls it yet: the node calls it once it opens the store,
  in the M7.6.9 wiring. The loop is
  woken by a partial release and by a scan's end, and retries an incomplete step after
  10 ms, doubling up to 1 s. Until it is wired, a pending backlog is folded by the next
  boundary's own release, or by SQLite when the last connection closes. *Review of follow-up 3:* until then the WAL also keeps every tip flush's frames,
  about 22 MiB per mainnet-like block here, and `memory.current` keeps the backlog's
  cached WAL pages (open question 31). *Follow-up 4:* the automatic checkpoint is now off
  only while `run_maintenance` runs. With no driver the next tip flush folds the backlog,
  as before follow-up 3, and a hard bound covers a stuck driver (see below).

Tests (failing first, 5dd806ec; `test_state_store_maintenance.py`):

* a tip flush after a partial release leaves the database file as it was (the boundary's
  pages are not written), and the step writes them and truncates the WAL;
* the step returns `False` at once while the reader pins the WAL, and completes once it
  has gone: WAL truncated, one page drop, the automatic checkpoint restored;
* the loop is woken by the scan's end while tip flushes run on another thread;
* a fresh load or a close with the step pending leaves nothing behind;
* an I/O error goes up from the step and keeps it pending;
* SIGKILL mid-copy, after the copy and after the truncation leaves the last commit: label,
  rows, the group's rows and `integrity_check` all as committed.

The two WAL-pin tests and the housekeeping-error test now expect the step instead of the
next flush.

Numbers (`benchmarks/state_store/linux/maintenance_probe.py`). The setup:

* a fresh container per tree and case (6 GB cgroup, no swap), cold and warm, three
  repetitions;
* the commit before the fix (01de61ec) and the fix, on a `commit_gate.py gen` store with
  1 M UTxO rows (not the review's 44 M);
* *non-decisive*: no other benchmark ran, but one other session's single test worker was
  busy throughout. Host load was 3.1-3.9 and container load 1.0-2.0, recorded per row. A
  quiet re-run comes later.

Results are in `benchmarks/state_store/results/linux_maintenance_probe.json`.

| | 2.6 M before → after | 5.2 M before → after |
|---|---|---|
| WAL left by the boundary (a scan open across it) | 453 MiB | 906-907 MiB |
| The tip flush after the partial release | 0.34-0.48 → 0.06-0.12 s | 0.65-0.80 → 0.07-0.08 s |
| `memory.current` after that tip flush | 134-135 → 1,086-1,094 MiB (the backlog still cached) | 132-133 → 2,011-2,022 MiB |
| `maintain()`, the step's own time | — → 0.28-0.29 s | — → 0.58-0.83 s |
| Peak `memory.current` during the step (anon) | — → 1,550-1,552 MiB (110 MiB) | — → 2,939-2,941 MiB (106 MiB) |
| `memory.current` after the step | — → 136-137 MiB | — → 134-136 MiB |
| The next tip flush (after the page drop), and `memory.current` after it | 0.09-0.31 s, 183-184 MiB → 0.08-0.32 s, 184-185 MiB | 0.08-0.23 s, 175-176 MiB → 0.08-0.25 s, 176-177 MiB |
| The step on another thread: its wall time / tip flushes meanwhile (p50, max) | 0.50-0.53 s / 0.14-0.16, 0.21-0.24 s | 0.71-1.11 s / 0.14-0.27, 0.18-0.38 s |

* *The tip flush no longer carries the backlog:* 0.06-0.12 s at both scales, against
  0.34-0.80 s here and 3.9-5.7 s in the review's busier run on the 44 M-UTxO store. The
  copy itself takes 0.3 / 0.6-0.8 s when the machine is this quiet, so most of the
  review's figure was contention.
* *Memory returns to the existing figures:* 134-137 MiB after the step, against 132-135 MiB
  after the old in-flush release, and the same 175-185 MiB after the next flush.
  Between the partial release and the step, `memory.current` holds the backlog's
  cached WAL pages (1.1 / 2.0 GB). The linked thread runs the step as soon as the scan
  ends, so that window is the scan's own length plus at most one retry.
* *Tip flushes while the step copies* take 0.14-0.38 s (I/O shared with the copy), not
  the 0.06-0.08 s of an idle store. None waits for the step.

**Review of follow-up 3** (adversarial, 2026-12-23). Verdict: the design holds. No tip
flush checkpoints the boundary backlog through `flush`, the redone `checkpoint()` or the
writer's automatic checkpoint. The review tried these and found them sound (probes, not
all kept as tests):

* a reader opened in the middle of a step;
* a step racing tip flushes, scans, boundary builds and `checkpoint()` calls on six
  threads (three 20 s seeds: no error, rows equal, `integrity_check` ok, WAL 0 after the
  last step);
* `close()` and a fresh load in the middle of a step. Both wait for the copy (0.5 s with
  a slowed copy) and end the loop thread cleanly.

It found two paths that still put a large copy on the tip path, each fixed with a failing
test first:

| Defect | Effect | Fix |
|---|---|---|
| The step's `TRUNCATE` copied every frame its single PASSIVE pass had not reached, while holding the writer lock (RESTART and TRUNCATE checkpoint "all frames in the log", [`wal_checkpoint_v2`](https://www.sqlite.org/c3ref/wal_checkpoint_v2.html)) | A large commit that lands during the seconds-long copy, such as the boundary's reward flush or a second build, was copied there. A tip flush waits for that on its 5 s busy handler, under the store lock, and fails with `database is locked` past it. The test measured 6.9 MB written under the lock | `_passive_until_short`: PASSIVE runs again until a pass copies at most 1,000 frames (`_TAIL_FRAMES`), at most 8 passes per step. Only then does the `TRUNCATE` run, so it copies only that short tail |
| The pending flag is in memory only. After a crash, SQLite rebuilds the WAL index from the WAL ([file format](https://www.sqlite.org/fileformat2.html), 4.6) and copies no frame: the reopened index's backfill count was 0 | With a backlog in the WAL at the crash, the first commit to reach the automatic checkpoint copied it. When the open had nothing to write, that commit was the first tip flush (7.7 MB in the test, the whole backlog in the node) | The open runs the no-wait `TRUNCATE` first, on the boot path. A reader in another process makes it partial, and the open then hands the rest to the step |

Independent numbers (`maintenance_probe.py`, now with `--large`). The setup:

* a fresh container per tree, 6 GB cgroup, no swap, cold, a 1 M-UTxO store;
* *non-decisive*: one other session's single test process was busy. Host load was
  3.1-4.4 and container load 0.8-1.7, recorded per row.

| | 2.6 M | 5.2 M |
|---|---|---|
| Tip flush after a partial release, 01de61ec → fix (`linux_maintenance_review_q17.json`) | 0.36-0.40 → 0.063-0.070 s | 0.65-0.69 → 0.064-0.071 s |
| `memory.current` between the partial release and the step | 1,086-1,095 MiB | 2,011-2,022 MiB |
| `maintain()` / its peak `memory.current` (anon) / after it | 0.29-0.30 s / 1,551 MiB (110-111) / 136-137 MiB | 0.62-0.67 s / 2,939-2,941 MiB (106-107) / 133-136 MiB |
| Large write during the step: its `TRUNCATE`, 543342ad → fix (`linux_maintenance_review_tail.json`, before-after-before) | 67-70 → 5 ms | 120-122 → 8 ms |
| The first tip flush after that write, 543342ad → fix | 139-170 → 80 ms | 204-210 → 121 ms |

These confirm the implementer's figures. `memory.current` returns to 133-137 MiB after
the step. The large-write gap is small at this scale because the stand-in flush is
300 k entries. It grows with the size of the write that lands during the copy.

Open questions from the review (PR #208, 31-33):

* **31.** *The store relies on its caller.* While a backlog is pending, the writer's
  automatic checkpoint is off. A mainnet-like tip flush appends about 22 MiB of WAL
  (measured), so until `run_maintenance` runs the WAL and its cached pages grow by that
  much per block. Nothing calls it yet, so "folded by the next boundary" means a WAL of
  hundreds of GB on mainnet. S6 must fork the loop. A store-owned fallback would remove
  the dependency: a thread that the first partial release starts, whose error is raised
  by the next `flush`. That fallback needs a decision.
* **32.** *A finalizer can deadlock on the lock order.* `ReaderLease.__del__` takes
  `_lock`, and the cyclic GC can run it on any thread, including one that holds
  `_maint_lock` (the step) or a scan lock (`_fetch`). If another thread holds `_lock`
  and waits for that lock (`close`, a fresh load's swap), neither moves. This needs a
  lease in a garbage cycle. The scan-lock case predates follow-up 3. A non-blocking
  release from `__del__` (try the lock; otherwise queue the connection for the next
  holder) would remove both.
* **33.** *`close()` waits for a running copy* (up to the copy's length, 0.6 s here at
  5.2 M) while it holds the store lock. `Connection.interrupt()` on the step's connection
  would cut that short, but the step would then have to treat the interrupt as "not
  done" rather than as an error.

**Follow-up 4: the WAL is never left unbounded, and a finaliser never waits** (PR #208
questions 31, 32 and 28, 2026-12-23). Question 31 was a regression that must not reach
`main` in any merge order: with nothing running `run_maintenance`, follow-up 3 left the
writer's automatic checkpoint off from a partial release until the next boundary, so the
WAL and its cached pages kept every tip flush's frames.

```mermaid
flowchart TD
    R[Boundary release partial: a scan pins the WAL] --> P[Backlog pending; WAL size at hand-over recorded]
    P --> D{run_maintenance attached?}
    D -- no --> A1[Automatic checkpoint stays on]
    A1 --> F1[Each tip flush: no-wait TRUNCATE after its commit]
    F1 -- a reader still pins --> F1
    F1 -- completes --> E[WAL 0 bytes, pending cleared, the boundary's page drop once]
    D -- yes --> A0[Automatic checkpoint off]
    A0 --> S[The step folds it off the tip path]
    S --> E
    S -- a reader still pins the WAL --> RA[Re-arm: bound measured from the WAL now, a trip undone]
    RA --> A0
    A0 --> G{WAL grown past MAINTENANCE_WAL_GROWTH since the hand-over or the last re-arm?}
    G -- yes --> L{"Follow-up 5: did the driver pass a checkpoint in the MAINTENANCE_LIVENESS_S before the flush, or is it inside its step's checkpoint section (review of follow-up 5)?"}
    L -- no: stale --> A1
    L -- yes: healthy --> W[Wake the driver; its next step folds it]
    W --> S
    A0 --> X[The loop exits: stop, close, an error]
    X --> A1
```

* *Off only while a driver runs.* `run_maintenance` registers itself as the store's
  driver in its own `try`/`finally` (`_attach_maintenance_driver`,
  `_detach_maintenance_driver`). The automatic checkpoint is off only while a backlog is
  pending **and** a driver is attached (`_sync_autocheckpoint`, run when one of those
  changes, never per flush). No thread is added: a store-owned fallback thread was not
  built (Elder's call).
* *No driver: follow-up 2's behaviour.* After each tip flush's commit, `_tip_fold` runs a
  no-wait `TRUNCATE` until one completes, then the boundary's page drop once, outside the
  lock. That is the pre-follow-up-3 cost on the first flush after the reader ends
  (0.34-0.80 s in follow-up 3's measurement). A driver that exits (stop set, the store closed, an error in the
  step) hands the backlog back to the tip path the same way.
* *A hard bound with a driver.* Once the WAL has grown `MAINTENANCE_WAL_GROWTH` (256 MiB)
  past its size at the hand-over, the flush turns the automatic checkpoint back on and
  folds the backlog itself. A driver that never completes therefore bounds the WAL at the
  hand-over size plus the bound plus one flush. A reader that pins the WAL still stops
  every checkpoint (wal.html, "Concurrency"), so no bound holds while one does; removing
  long-lived reads is VNODE-597's.
* *Why 256 MiB* (`maintenance_probe.py --window 5`, results below):
  * a mainnet-like tip flush appends 22.3-24.2 MiB of WAL, so the bound is about 10 of
    them, minutes at one flush per block;
  * a working step lets the WAL grow 45-69 MiB (0.4-1.7 s, with a tip flush every 0.1 s),
    well under the bound;
  * the extra cached WAL it allows is under a quarter of the smallest backlog measured
    (453 MiB of WAL, 1.06 GB of `memory.current` at 2.6 M accounts), and it is 4x
    `JOURNAL_SIZE_LIMIT`.
  * A slow step can pass it: one re-reading a dropped WAL took 2.3-5.1 s, and the WAL grew
    260-539 MiB meanwhile. The tip path's no-wait fold then returns busy at once while
    the step's PASSIVE holds the checkpoint lock
    ([`wal_checkpoint_v2`](https://www.sqlite.org/c3ref/wal_checkpoint_v2.html)). Those runs
    had no error, and tip flushes took 0.10-0.11 s at p50 and 0.22-0.43 s at most.
* *Question 32, a finaliser never waits.* `ReaderLease.__del__` now calls
  `_release_nowait`. That tries the lease's scan lock and `_lock` without waiting; both
  are re-entrant, so a finaliser on the thread that already holds them releases at once,
  as before. If either lock is held elsewhere, the connection goes into a `deque`.
  `_drain_released` releases it under `_lock` through the existing `_release` (scan lock
  after `_lock`, the existing order), and the next scan, flush, `checkpoint()` or
  `close()` drains the queue (a step drained it too until follow-up 5, which keeps the
  loop thread away from leases). The explicit release (a scan's own `finally`) is
  unchanged. Until it is drained, the queued connection keeps its read transaction, as a
  lease not yet collected does.
* *Question 28, measured and not done.* Dropping the WAL file's clean pages in the
  partial release's once-per-boundary drop does lower `memory.current` in the window by
  the WAL's size. But tip flushes in the window get slower, the step re-reads the WAL from
  disk, and tip flushes that overlap the step peak higher, as does `memory.current` during
  the step. After the step the WAL is truncated to 0 bytes, which drops its cached pages
  anyway, so a drop there has nothing left to evict.

Tests (failing first: e33651c8 for question 31, 69f6a65f for question 32;
`test_state_store_maintenance.py`):

* with no driver, the next tip flush that finds no reader folds the backlog, and the
  page drop runs once;
* a driver whose step never completes, plus 80 tip flushes, keeps the WAL within the bound
  plus one flush while the backlog is pending, and the tip path then folds it (the bound
  patched to 1 MiB);
* a driver that exits (stop set, or an I/O error in the step) restores the automatic
  checkpoint, and the next tip flush folds the backlog;
* a lease finalised on a thread holding `_maint_lock` while `close()` waits for it, and
  one finalised on a thread holding another scan's lock while a fresh load's swap waits
  for it: neither deadlocks (10 s bounded), and the queued release is drained;
* follow-up 3's tests that call `maintain()` themselves attach a driver (`_driven`, the
  two SIGKILL children), with their assertions unchanged. The SIGKILL with a driver
  attached and a backlog pending reopens cleanly through the boot path's `TRUNCATE`. The
  housekeeping-error test gains a `release-driven` case. Its `release` case (no driver)
  raises again, as it did before follow-up 3.

Numbers (`benchmarks/state_store/results/linux_maintenance_fu4_q28.json`). The setup:

* a fresh container and store copy per run (6 GB cgroup, no swap), cold and warm, in the
  order after / WAL drop / after, three repetitions plus one concurrent, five tip flushes
  in the window, a 1 M-UTxO store;
* *non-decisive*: one other session's single test process was busy. Host load was
  2.8-9.4 and container load 1.2-1.9, recorded per row. The quiet 44 M re-run comes
  later.

| | 2.6 M: no drop → WAL drop | 5.2 M: no drop → WAL drop |
|---|---|---|
| WAL left by the boundary | 453 MiB | 906-907 MiB |
| `memory.current` right after the release | 1,062-1,071 → 595-604 MiB | 1,987-1,999 → 1,054-1,065 MiB |
| WAL per tip flush in the window | 24.0-24.1 MiB | 22.3-24.2 MiB |
| `memory.current` across the window's five tip flushes | 1,086-1,199 → 642-846 MiB | 2,011-2,125 → 1,100-1,303 MiB |
| Tip flushes in the window, median (p90) | 0.063-0.065 (0.072-0.076) → 0.073 (0.078-0.079) s | 0.072-0.073 (0.078-0.081) → 0.077-0.083 (0.080-0.088) s |
| `maintain()` | 0.30-0.43 → 0.41-2.43 s | 0.60-0.74 → 0.81-5.94 s |
| Peak `memory.current` during the step | 1,655-1,656 → 1,642-1,643 MiB | 3,041-3,044 → 3,016-3,018 MiB |
| `memory.current` after the step | 136-138 → 137-138 MiB | 133-137 → 136-137 MiB |
| The step on another thread: wall, tip flushes meanwhile, their max | 0.41-0.42 s, 2, 0.12-0.15 s → 2.35-2.39 s, 11, 0.22-0.23 s | 0.65-1.66 s, 3, 0.16-1.19 s → 5.07-5.13 s, 22-23, 0.38-0.43 s |
| …WAL growth and peak `memory.current` during it | 46 MiB, 1,579 MiB → 260 MiB, 1,805 MiB | 45-69 MiB, 2,966-2,992 MiB → 520-539 MiB, 3,449-3,470 MiB |

* *The window* holds the backlog's WAL pages: about 1.06 / 1.99 GB, plus about 24 MiB
  per tip flush. Dropping the WAL nearly halves it, but the condition was "tip flushes
  no worse". In the window they are 5-16% slower at the median. While the step runs,
  their maximum rises from 0.12-0.15 s to 0.22-0.23 s at 2.6 M (at 5.2 M one run without
  the drop had a 1.19 s outlier).
* *A working driver* keeps the WAL 45-69 MiB past the hand-over, so 256 MiB is never
  reached when the step runs. A stuck driver is cut off after about 10 tip flushes.

Open questions (continuing from 33):

* **34.** *(The quiet re-run recommends the tip-path fold until S6 wires the loop;
  follow-up 5 makes the driver API S6 wires stable.)* *The tip path folds when nothing
  drives the step.* Until S6 forks
  `run_maintenance`, the first tip flush after the reader ends pays the whole copy again
  (0.34-0.80 s here, 3.9-5.7 s in the busier 44 M run). That is bounded, and it is what
  `main` had before follow-up 3, but should S6's LedgerDB wiring (M7.6.3) be a
  precondition for merging the node's use of the boundary, or is the tip-path fold
  acceptable until then?
* **35.** *256 MiB is a non-decisive choice.* The quiet 44 M-UTxO re-run should
  re-measure the WAL per tip flush and a working step's growth at that size. A boundary
  reward flush that lands while a backlog is pending also counts towards the bound; its
  size on a mainnet-sized store is not measured yet.

**Review of follow-up 4** (adversarial, 2026-12-23). Verdict: questions 31 and 32 hold,
with one defect in the bound, fixed with failing tests first (8e7231be, fix 86a47d60).
Tried and found sound:

* no driver, a driver that exits (stop, close, an error) and a SIGKILL with one attached:
  each leaves the next tip flush that finds no reader to fold the backlog, and the boot
  path's `TRUNCATE` after a crash;
* the driver counter: changed only under `_lock`, in the loop's own `try`/`finally`; a
  close or a fresh load with a loop attached ends the pending step and leaves the new
  writer's automatic checkpoint on;
* a finaliser's queued release drained after a fresh load replaced the file, or after a
  close: the swap had closed the connection, so the drain neither raises nor puts it back
  in the pool, and a close closes it (two new tests);
* lock order: `_release_nowait` only try-acquires; the drain takes the scan lock after
  `_lock`, the existing order.

The defect:

| Defect | Effect | Fix |
|---|---|---|
| The bound counted WAL growth while a reader pinned the WAL. No checkpoint can fold the backlog then, the step's or the tip path's ([wal.html](https://www.sqlite.org/wal.html), "Concurrency"), so that growth says nothing about the driver | A scan longer than about ten mainnet-like tip flushes tripped the bound with a healthy loop attached. The automatic checkpoint went back on, and the first tip `COMMIT` after the scan ended copied the whole backlog whenever it reached the checkpoint lock before the loop did: question 17's stall again. A reward-sized flush during the pin did the same in one flush | `_passive_until_short` now also reports a pass stopped by a reader (no busy, frames left). The step then re-arms the bound under `_lock` (`_rearm_wal_bound`): the base moves to the WAL's size now, and a trip made meanwhile is undone (the automatic checkpoint off again). A loop that makes no step, or whose step fails for any other reason, never re-arms it, so the stuck-driver bound holds as before |

Independent numbers (`maintenance_probe.py --pin 14`; results
`linux_maintenance_fu4_review_pin.json`, and `..._pin_gc.json` with a `gc.collect()`
between the scan's end and the tip flush). The setup:

* the scan stays open after the boundary through a reward-sized flush (every sampled
  account's instant stake) and 14 mainnet-like tip flushes 0.1 s apart, with
  `run_maintenance` on its own thread at its default poll; then the scan ends and a tip
  flush follows;
* a fresh container and store copy per run (6 GB cgroup, no swap), cold, before
  (731cab00) / after (the fix) twice each, two repetitions per run, a 1 M-UTxO store;
* *non-decisive*: container load 1.1-1.5 and host load 1.8-2.8, recorded per row.

| | 2.6 M | 5.2 M |
|---|---|---|
| WAL left by the boundary | 453-455 MiB | 906-908 MiB |
| Reward-sized flush during the pin (306-325 k entries): its WAL | 128-130 MiB | 235-238 MiB |
| A tip flush's WAL during the pin | 18.5-24.2 MiB | 22.3-24.2 MiB |
| WAL growth since the hand-over when the scan ends | 440-442 MiB | 571-574 MiB |
| Bound tripped: before → after the fix | yes, every run → no | yes, every run → no |
| First tip flush right after the scan ends: before → after | 0.42-0.52 → 0.053-0.062 s | 0.82-0.94 → 0.065-0.067 s |
| …the same with the `gc.collect()` gap (the loop wins the race in both trees) | 0.059-0.074 → 0.057-0.062 s | 0.070-0.081 → 0.068-0.080 s |
| The loop folds the backlog after the scan ends (after the fix) | 0.31-0.40 s | 0.66-0.88 s |

Before the fix the copy landed on the tip path in every run where the tip flush followed
the scan's end at once (in each run's first repetition the database file grew by the
backlog's 450 / 901 MiB inside that flush); after it the loop always folded it. With the gap the loop won in both trees,
which is why follow-up 4's own numbers did not show it.

Open questions (continuing from 35):

* **36.** *(Resolved in follow-up 5: the bound is a liveness test.)* *A reward flush
  larger than the bound, outside a pin.* A step re-arms the bound
  only when it runs. A flush that grows the WAL past 256 MiB on its own, after the hand-over
  and before the loop's next step, still trips it; if no reader pins at that moment, that
  flush folds the backlog itself. The reward-sized stand-in here (306 k entries at 5.2 M)
  appends 235-238 MiB, so a full reward flush on a mainnet-sized store likely passes the
  bound alone. Should the bound count only the growth since the loop's last step started
  (a liveness test, not a size test), or should the boundary order its reward flush before
  the builds? This needs S6's boundary order (M7.6.3) to settle.
* **37.** *The re-arm keeps a slow loop "healthy".* A loop that keeps retrying behind a
  reader that never ends (a leaked lease) re-arms forever; the WAL then grows until the
  reader goes, which no bound can prevent (VNODE-597 removes long-lived reads).
  *(Review of follow-up 5: documented as unbounded in `run_maintenance`'s docstring and
  the S6 driver API below; the liveness test does not change it, since the pinned passes
  are not refused as busy and so count as progress.)*

**Quiet re-run** (decisive, 2026-12-23; PR #208 questions 20, 29, 30 and 34-36). Measurement
only: no store code changed. The harness is `benchmarks/state_store/linux/quiet_rerun.py`.
The setup:

* *Runs.* Every run is a fresh Linux container (6 GB cgroup, no swap) on a fresh copy of
  the store. The cases are cold (the copy's pages dropped) and warm (the account tables
  read through), with three repetitions. The trees are interleaved and their order
  rotates per repetition. The probes are head's. The node's packages come from a
  `git archive` of the commit measured.
* *Stores.* The earlier review's 44 M-UTxO store did not survive a reboot of the benchmark
  machine, so it was regenerated the way the review made it. The stake-snapshot
  benchmark's components (`test_bench_stake_snapshots.py --one gen`) were loaded by
  `commit_gate.py gen`, and 44 M synthetic UTxO rows were added. That was done at 2.6 M
  *and* 5.2 M accounts (the review had 22 M UTxO rows at 2.6 M). The files are 8.7 and
  9.4 GB. The pools' parameters, which the store does not hold, are kept beside it as
  the `PState`'s CBOR with empty delegator sets; the probes put the store's
  `pool_delegators` sets back.
* *Quiet.* Before each run the driver checked for a `pytest -n` process and a host load
  average of at most 4, and recorded every wait. There was one pause, of 541 s, while
  a test suite ran. No other benchmark ran. Host load was 1.6-4.0 and
  container load 0.6-3.0, recorded per row.
* *Environment.* Python 3.14.11 (CPython), SQLite 3.46.1. Results are in
  `benchmarks/state_store/results/linux_quiet_rerun_*.json`.
* *The storage* (`linux_quiet_rerun_io.json`). After the container's page drop, a random
  4 KiB read of the store took 18 µs at p50 and 147-172 µs at p99. A 4 KiB `fdatasync`
  took 0.1 ms at p50. The cold-read figures (18 µs p50) were served from a cache below
  the container, not from the device, so they hold for this storage only. The
  CPU-bound boundary does not depend on this. The I/O-bound paths do: the commit gate
  and the WAL folds. They were re-measured on an uncached disk (VNODE-602, below), and
  there they are several to tens of times slower, and the gate fails with a reap pending.

*The uncached-disk re-measure* (M7.4.4, VNODE-602, 2026-12-29;
`benchmarks/state_store/linux/uncached_remeasure.sh`,
`linux_quiet_rerun_uncached_*.json`). The same two trees (the probes of 082dd749, the
node's packages of 952571da) and the same `quiet_rerun.py` series ran again on the
devnet host, whose containers use the host's own kernel and disk, so a dropped page is
read from the device. The stores were regenerated the same way (8,720 and 9,354 MiB).
The quiet rule held (no `pytest -n`, host load at most 4; 345 s of waits in all).
Host load was 1.3-4.0 and container load 1.3-4.9.

* *The storage* (`linux_quiet_rerun_uncached_io.json`, 20,000 reads × 3 per store,
  before and after the series). A random 4 KiB read of a dropped store took 96-99 µs at
  p50 (it was 18 µs), 108-176 µs at p99, and up to 3.2 ms at most. A 4 KiB `fdatasync`
  took 2.4-3.3 ms at p50 (it was 0.1 ms), 5.7-20 ms at p99, and up to 91 ms at most.
* *The commit gate, no reap* (`_uncached_gate.json`, 900 / 90 flushes per case): it
  passed in 20 of the 24 run-cases, with p99 0.09-0.83 s. It failed in four.
  Three were cold N = 1 runs, with p99 5.82, 4.75 and 3.35 s and max 8.05, 6.67 and
  4.18 s. The fourth was a warm N = 10 run at 5.2 M, where 2 of the 30 flushes took
  19.9 s (p99 19.87 s, just under the 20 s max). The p50 rose from 0.005-0.017 s to
  0.028-0.042 s at N = 1, and from 0.10-0.20 s to 0.26-0.42 s at N = 10. Anon stayed at
  109-117 MiB.
* *The commit gate with a reap pending* (`_uncached_gate_reap.json`): it **failed in
  every run**. The p50 was 0.65-0.78 s at N = 1 (it was 0.15 s) and 0.75-1.12 s at
  N = 10 (it was 0.29-0.33 s). The p99 was 2.5-24.1 s at N = 1 and 2.0-21.2 s at
  N = 10. The max was 8.6-38.7 s at N = 1 and 2.0-21.2 s at N = 10. The gate allows
  2 s at p99 and 20 s at max.
* *The WAL folds* (`_uncached_maint.json`, one sequential and one concurrent repetition
  per run; the quiet re-run had two sequential, so the first is compared):
  * The boundary's build and flush took 7.1-36.2 s; it was 1.6-3.6 s.
  * `maintain()` took 2.4-48.5 s; it was 0.31-0.66 s.
  * The tip flushes around it took 0.22-2.38 s; they were 0.08-0.36 s.
  * In the concurrent step, the fold took 6.1-20.9 s, with 11 tip flushes during it
    at p50 0.28-1.60 s and max 0.89-6.02 s (no errors). WAL growth was 260-262 MiB;
    it was 22-69 MiB.

Every run of every series exited 0, and the reaps and folds were complete. Only the
time changed. The run did not show why the slow outliers happen. They come in a
minority of runs (in the gate without a reap, mostly cold runs that started at a host
load of 2.8-4.0), and a 4 KiB `fdatasync` here costs 24 to 33 times what it did, which
alone moves every synchronous flush. **The recommendations below that rest on
the quiet re-run's I/O figures (the gate passes with a reap; items 34 and 35) do not
hold on this disk.** This is a verdict-level finding for the owner of M7.4.4: it is
recorded here and not fixed.

*The parts re-run* (M7.4.4, VNODE-602, 2026-12-29;
`benchmarks/state_store/linux/parts_remeasure.sh` and `parts.py`,
`linux_quiet_rerun_parts_{gate_reap_sync,gate_reap_nosync,maint_sync,maint_nosync}.json`).
The two failing series, the gate with a reap pending and maint, ran again on the same
disk, probes, code and stores, with timers on the store's own functions. This time the
host had to be quiet before each run: a 1-minute host load of 1.0 or less (2,747 s of
waits in all; each run started at host load 0.81-1.05). Each case ran after `sync(2)`,
and the 5.2 M cases also ran without it.

* *The gate with a reap pending passed in all six run-cases.* N = 1 gave p50 0.50-0.52 s,
  p99 0.99-1.11 s and max 1.53-1.79 s. N = 10 gave p99 and max 1.01-1.59 s. The gate
  allows 2 s at p99 and 20 s at max. With or without the `sync` the result was the same.
  The earlier failures (p99 2.0-24.1 s) ran at host load 1.3-4.0. So on this disk the
  gate tracks the host's other load, not the reap alone.
* *The reap is most of a tip flush.* Over the gate's 1,053 timed flushes, `_reap`
  took 75-77 % of flush time. Each reap deleted 250,000 rows in 0.37-0.40 s on average and at most 1.6 s. Collecting
  the groups took nothing measurable. The rest (map writes and the commit's
  `fdatasync`) took about 0.12 s a flush.
* *Around a WAL fold, the tip flush's commit stalls, not its reap.*
  * `maintain()` took 1.3-9.8 s, almost all of it in its first `PASSIVE` checkpoint
    (1.0-9.5 s).
  * In the concurrent step, one `maintain()` call's checkpoint took up to 14.4 s,
    and the tip flushes during the fold took up to 4.8, 7.7, 9.1 and 20.05 s. Their reap took 0.07 s; the rest is the commit waiting for the device
    the checkpoint is writing to.
  * The first drain flushes after a fold took 14-33 s, nearly all in `_reap` (13.9-32.8 s
    for 250,000 rows): the reap reads pages the fold has just dropped.
  * No run gave an error. Every fold completed.

*Where Haskell does this work.* Haskell's LedgerDB V2 keeps the equivalent work off the
path that adds blocks:
* `launchBgTasks` forks `ledgerDbTaskWatcher` as its own linked thread
  (`ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Background.hs:107-115`).
* That thread runs `tryTakeSnapshot` and `garbageCollect` when the immutable tip moves
  (`Background.hs:321-342`).
* Its `implGarbageCollect` drops old states from the in-memory `LedgerSeq` and closes
  their handles (`Storage/LedgerDB/V2.hs:348-355`).
* The snapshot itself is written by `snapshotRunner` (`Background.hs:128-130`).

Ours runs inside each flush's transaction: `StateStore.flush` calls
`self._reap(REAP_ROWS)` before the commit (`ledger/state_store/store.py:1607`,
`_reap` at 1841). Today no node code calls the SQLite backend's commit; only the test
harnesses do. So whether this commit would sit on block adoption is for the store's
wiring to decide.

**The follow-up (VNODE-780, ruled 2026-12-29):** move the reap out of the flush into a
background linked thread, as Haskell's `ledgerDbTaskWatcher` does, so that a tip
commit pays only its map writes and `fdatasync`. Keep the fold off any thread that
must commit a tip. It lands before any node code commits through the SQLite backend.
Its acceptance measures the commit p99 with a fold running at the same time, and re-runs
the no-reap and reap-pending gates at host load at most 1 with the code as wired.
**The gate depends on host load:** every failure came at host load 1.3-4.0. The memory
and timing soaks run beside a Haskell node, so they must take this into account. The gate figures above say the reap is three quarters of a tip
flush, and the fold figures say a commit that shares the device with a fold can wait
20 s.

*1. The commit gate* (`commit_gate_review.py ... driver`, `linux_quiet_rerun_gate.json` and
`_gate_reap.json`). The `run_maintenance` loop ran in a `ResourceRegistry` linked thread
(`fork_linked_thread`), as S6 will wire it. Mainnet-like blocks, every flush
`synchronous=FULL`, 44 M UTxO rows. Per case, 900 flushes at N = 1 and 90 at N = 10 (three
runs). `reap` is warm with a real DRep-pulser group retired, so every flush also reaps
250,000 rows. Seconds:

| Accounts, case | N | p50 | p95 | p99 | max | WAL max | host / container load |
|---|---|---|---|---|---|---|---|
| 2.6 M cold | 1 | 0.009-0.017 | 0.036-0.045 | 0.039-0.050 | 0.043-0.056 | 4.7 MiB | 1.9-2.1 / 1.1-1.4 |
| 2.6 M cold | 10 | 0.133-0.200 | 0.144-0.211 | 0.144-0.212 | 0.144-0.212 | 9.3 MiB | 1.9-2.1 / 1.1-1.4 |
| 2.6 M warm | 1 | 0.005-0.009 | 0.031-0.035 | 0.032-0.037 | 0.033-0.041 | 4.7 MiB | 1.7-2.3 / 1.3-1.5 |
| 2.6 M warm | 10 | 0.102-0.151 | 0.108-0.158 | 0.115-0.170 | 0.115-0.170 | 9.3 MiB | 1.7-2.3 / 1.2-1.5 |
| 2.6 M reap | 1 | 0.153-0.157 | 0.229-0.239 | 0.247-0.293 | 0.262-0.303 | 24.2 MiB | 1.8-2.6 / 1.1-1.6 |
| 2.6 M reap | 10 | 0.306-0.327 | 0.365-0.383 | 0.373-0.389 | 0.373-0.389 | 32.5 MiB | 1.8-2.6 / 1.2-1.5 |
| 5.2 M cold | 1 | 0.009 | 0.041-0.044 | 0.043-0.048 | 0.047-0.050 | 4.7 MiB | 1.7-2.7 / 1.2-2.1 |
| 5.2 M cold | 10 | 0.129-0.142 | 0.136-0.150 | 0.137-0.161 | 0.137-0.161 | 9.3 MiB | 1.7-2.7 / 1.2-2.1 |
| 5.2 M warm | 1 | 0.006-0.009 | 0.037-0.041 | 0.039-0.045 | 0.042-0.047 | 4.7 MiB | 1.8-3.5 / 1.4-1.9 |
| 5.2 M warm | 10 | 0.122-0.125 | 0.128-0.130 | 0.131-0.134 | 0.131-0.134 | 9.3 MiB | 1.8-3.5 / 1.4-2.0 |
| 5.2 M reap | 1 | 0.151-0.155 | 0.230-0.234 | 0.236-0.241 | 0.243-0.253 | 24.2 MiB | 2.2-2.9 / 1.3-1.5 |
| 5.2 M reap | 10 | 0.286-0.318 | 0.393-0.430 | 0.398-0.437 | 0.398-0.437 | 32.5 MiB | 2.2-2.9 / 1.3-1.4 |

* *The gate passes for N = 1 and N = 10* at both scales, in every case, reap included.
  The criterion is p99 at most 2 s and max under 20 s, held for less time than a boundary
  holds the lock. The worst p99 was 0.44 s and the worst flush 0.44 s. Anon stayed at
  109-117 MiB.
* The review's N = 10 flushes of 5.4-7.4 s and its 2.6 s N = 1 maximum ran on this
  machine under contention. The flush is I/O-bound and sensitive to other work.
* The earlier "N = 1 only" verdict was a contended machine's, and N = 100 was not re-run.

*2. The epoch boundary* (`quiet_rerun.py probe-boundary`, `linux_quiet_rerun_boundary.json`).
The trees are 01de61ec (before follow-ups 3 and 4) and head, with `run_maintenance` in a
linked thread (*driver*) or with none (*no driver*). Each run first applies an epoch of
2,660 blocks, so the tip carries k = 2,160 versions of diffs. Then comes the boundary as
EPOCH does it (`rotate_snapshots`, then `freeze_drep_pulser_inputs`, in one
`bulk_section`), with a separate 2 ms sampler, then the boundary's flush and five
mainnet-like tip flushes with their UTxO overlay. Ranges over cold and warm and all
three trees (they agree within noise):

| | 2.6 M accounts | 5.2 M accounts |
|---|---|---|
| Whole boundary: 01de61ec / head, driver / head, no driver | 8.37-8.64 / 8.19-8.62 / 8.29-8.69 s | 16.52-16.76 / 16.43-16.87 / 16.42-17.20 s |
| SNAP (`rotate_snapshots`) | 4.44-4.63 s | 8.67-9.24 s |
| DRep pulser copies | 3.71-4.03 s | 7.58-7.89 s |
| CPU time of the boundary (parallel readers) | 10.4-10.8 s | 21.1-21.8 s |
| The boundary's flush (under the store lock) | 2.11-2.21 s | 3.00-3.15 s |
| Peak `memory.current` (= `memory.peak`) | 1,874-1,883 MiB | 3,396-3,421 MiB |
| Peak anon (`RssAnon`) | 344-347 (326-329) MiB | 340-343 (322-325) MiB |
| Peak WAL | 376 MiB | 760 MiB |
| `memory.current` right after the boundary | 352-358 MiB | 329-355 MiB |
| …after its flush and five tip flushes | 641-647 MiB | 739-763 MiB |
| First tip flush after the boundary (every tree, with or without a driver) | 0.022-0.037 s | 0.024-0.043 s |
| Host / container load | 1.6-3.6 / 0.6-3.0 | 1.9-4.0 / 1.7-2.9 |

After 100 more blocks the probe ran the same boundary with a scan open across the builds
and the release, so the release was partial. The scan then ended, and tip flushes
followed at once, one every 0.1 s, until the backlog was folded:

| | 2.6 M: 01de61ec / head, no driver / head, driver | 5.2 M: the same |
|---|---|---|
| WAL left by the boundary and its flush | 557 MiB | 1,062 MiB |
| `memory.current` while the backlog is pending | 925-928 / 990-992 / 993-995 MiB | 1,422-1,423 / 1,492-1,511 / 1,496-1,516 MiB |
| **First tip flush after the scan ends** | **0.571-0.682 / 0.536-0.657 / 0.072-0.084 s** | **0.947-1.239 / 0.964-1.073 / 0.081-0.097 s** |
| …the database file grew during it | 499 / 499 / 121-179 MiB (the loop's concurrent copy) | 998 / 998 / 110-171 MiB |
| Slowest later tip flush (with the driver: the one overlapping the step) | 0.087-0.109 / 0.089-0.104 / 0.329-0.455 s | 0.091-0.262 / 0.092-0.113 / 0.265-0.502 s |
| The backlog folded, from the scan's end | 0.58-0.69 / 0.52-0.65 / 0.54-0.73 s | 0.95-1.25 / 0.94-1.05 / 0.96-1.19 s |
| `memory.current` after the first tip flush | 353-355 / 354-356 / 1,157-1,217 MiB | 330-335 / 330-352 / 1,651-1,733 MiB |
| …1 s after the fifth | 446-448 / 447-448 / 431-434 MiB | 423-425 / 423-444 / 390-425 MiB |
| Peak `memory.current` / WAL during that boundary | 1,534-1,584 / 574-591 MiB | 2,650-2,688 / 1,081-1,115 MiB |
| The 256 MiB bound tripped | never | never |

* *Question 30.* On a quiet machine the tip-path fold of a full boundary's backlog takes
  0.54-0.68 s at 2.6 M and 0.95-1.24 s at 5.2 M. The review measured 3.9-5.7 s on the
  same store (a pulser-only backlog of 929 MiB). As follow-up 3 found at 1 M UTxO, most
  of that was contention.
* With the driver the first tip flush is an ordinary one (0.07-0.10 s), and the loop
  folds the backlog within 0.5-1.2 s of the scan's end. One tip flush overlaps the step,
  at 0.27-0.50 s. Until the step completes, `memory.current` holds the backlog's cached
  WAL pages (1.2-1.7 GB). The tip-path fold drops them at once.

*3. Maintenance-bound inputs* (`maintenance_probe.py probe --window 5` on the 44 M store,
head, `linux_quiet_rerun_maint.json`). The probe's boundary is a pulser-only build with a
scan open across it. A driver is attached, and the probe runs the steps itself: two
sequential repetitions and one with the step on another thread, three runs per case:

| | 2.6 M | 5.2 M |
|---|---|---|
| WAL left by the boundary | 453-454 MiB | 906-907 MiB |
| WAL appended per mainnet-like tip flush while the backlog is pending | 22.3-24.2 MiB | 22.3-24.2 MiB |
| Those tip flushes, p50 / max | 0.083 / 0.183 s | 0.089 / 0.151 s |
| `maintain()` | 0.31-0.62 s | 0.62-2.04 s |
| Peak `memory.current` during the step (anon) / after it | 1,658-1,659 (111) / 138 MiB | 2,959-3,047 (106-107) / 118-138 MiB |
| The step on another thread: wall time / tip flushes overlapping it | 0.37-0.60 s / 1-2 | 0.74-1.13 s / 3-4 |
| …those flushes, p50 / max | 0.165-0.268 / 0.182-0.306 s | 0.127-0.192 / 0.176-0.244 s |
| …the WAL's growth during the working step | 22-46 MiB | 69 MiB |
| Host / container load | 2.8-4.0 / 1.8-3.0 | 2.4-3.8 / 1.3-2.4 |

*A full-size reward flush* (`quiet_rerun.py probe-reward`, `linux_quiet_rerun_reward.json`).
In one flush, every delegated account's balance changes, as `applyRUpd` credits each
reward (`addToBalanceAccounts`, Shelley `LedgerState/IncrementalStake.hs:85-127`). That is 2.47 M accounts at 2.6 M and 4.94 M at 5.2 M. The probe built the
reward version as one diff over the anchor. Its reap was off, so the WAL is the reward's
own. It was measured alone (WAL checkpointed to 0 first), and with a backlog pending
(pulser-only, 453 / 906 MiB) and a driver attached that had not stepped yet:

| | 2.6 M | 5.2 M |
|---|---|---|
| The flush alone / its WAL | 4.41-4.64 s / 250.2 MiB | 24.1-25.1 s / 500.3 MiB |
| Peak anon during it (the version's in-memory diff) / peak `memory.current` | 2,135-2,136 / 2,676-2,956 MiB | 4,151-4,152 / 5,191-5,752 MiB |
| With the backlog pending | 4.37-4.53 s, WAL +250.2 MiB, bound not passed, backlog still pending | 25.6-27.0 s; the WAL reached 1,407 MiB, passed the bound, and the flush folded the backlog itself (the file +901 MiB, WAL 0) |
| …peak `memory.current` | 3,353-3,392 MiB | 6,064-6,144 MiB, the limit: page cache reclaimed, no swap, no OOM |
| Host / container load | 2.7-3.7 / 1.3-1.7 | 2.2-3.3 / 1.4-2.0 |

What the numbers imply. These are recommendations for Elder Millenial, not decisions:

* **20 (the 5 s target).** It is missed on a quiet machine: the whole boundary takes
  8.2-8.7 s at 2.6 M and 16.4-17.2 s at 5.2 M. SNAP alone is 4.4-4.6 s at 2.6 M, under
  the target, and 8.7-9.2 s at 5.2 M. Follow-ups 3 and 4 did not change the boundary
  (01de61ec and head agree). The boundary's flush adds 2.1 / 3.0-3.2 s under the store
  lock. Option (e) can save at most the pulser copies' share (3.7-4.0 / 7.6-7.9 s),
  which leaves 5.2 M at SNAP's 9 s. Only spreading the work over the epoch, as Haskell's
  pulsers do, could reach 5 s at 5.2 M. The choice between (d) and (e) is unchanged.
  *(Decided 2026-12-23: option (d), revisited inside M7.4.15/4.16; see "Follow-up 6".)*
* **29.** The tip flushes that overlap a step took at most 0.31 s in the probe (p50
  0.13-0.27 s) and 0.27-0.50 s after a full boundary. That is under the gate's 2 s by 4x
  or more.
  Recommendation: acceptable; no scheduling is needed.
* **34.** With no driver, the first tip flush after a pinning scan pays 0.54-0.68 s at
  2.6 M and 0.95-1.24 s at 5.2 M, once per boundary that a scan pinned. With a driver it
  is 0.07-0.10 s. Both pass the gate, and the no-driver path releases the backlog's page
  cache sooner. Recommendation: the tip-path fold is acceptable until S6 wires the
  loop, so the wiring is not a precondition for merging. On an uncached disk
  (VNODE-602, above) the gate fails with a reap pending, and the folds take 2.4-48.5 s,
  so this recommendation holds for cached storage only. *Follow-up 5* makes the API S6 wires stable and safe under the
  registry's cancellation (below).
* **35.** A tip flush appends 22.3-24.2 MiB of WAL on the 44 M store, the same as on the
  1 M store, and a working step grows the WAL 22-69 MiB (at most 27% of the bound).
  Recommendation: keep 256 MiB as the stuck-driver bound for tip flushes, about 10 of
  them.
* **36.** A full reward flush appends 250.2 MiB at 2.6 M (98% of the bound) and 500.3 MiB
  at 5.2 M, about 106 bytes per changed account. Above about 2.5 M delegated accounts it
  passes the bound on its own. At 5.2 M it then folded a 906 MiB backlog inside a 25 s
  flush: whenever a backlog is pending when the reward flush lands, a healthy driver
  loses it to the tip path.
  Recommendation: make the bound a liveness test (growth since the loop's last step
  *started*), not a size test; or have S6 order the reward flush before the builds.
  *Done in follow-up 5* (below): past the bound the tip path takes the backlog back only
  from a driver that passed no checkpoint for `MAINTENANCE_LIVENESS_S`.
* **38 (new).** The reward version's diff held 2.1 GB of anon at 2.6 M and 4.2 GB at 5.2 M
  (about 800 bytes per changed account). At 5.2 M `memory.current` hit the 6 GB limit and the
  flush took 24-25 s under the store lock, against 4.4-4.6 s at 2.6 M (the reclaim at
  the limit). The probe models `applyRUpd` with the existing diff machinery; no 4.15 /
  4.23 code exists yet. Recommendation: the reward application in 4.15 / 4.23 should
  stream into the store (or be chunked), not build one in-memory diff of every account.
  The LedgerDB would hold such a diff for k blocks.
  *Still open after M7.4.23a:* its `apply_r_upd_filtered` adds the rewards with one
  `with_delta`, as Haskell's `addToBalanceAccounts` does, and changes no store code.
  Whether a chunked or streamed apply becomes a store card is pending (see the
  M7.4.23a record below).

**Follow-up 5: S6's maintenance driver, safe under registry cancellation** (PR #208
questions 34 and 36, 2026-12-23). S6's LedgerDB (M7.6.3) will run `run_maintenance` as a
linked thread of its `ResourceRegistry` (`vibe.core.resource_registry`). Closing the
registry cancels the thread with `AsyncCancelled`, a `SystemExit` subclass thrown with
`PyThreadState_SetAsyncExc` (`_throw_to`). CPython raises it at the thread's next
eval-breaker check: the start of a Python function, the return of a call to a C function,
or a backward jump. Haskell masks asynchronous exceptions while it acquires and releases;
CPython cannot (the registry's module docstring). So every one of those points in the loop
must leave the store consistent, and the API S6 wires must not change under it.

Defects found by reading 952571da, then by a sweep that raises `AsyncCancelled` at each
of those points in turn (`sys.monitoring`, below):

| Defect | Effect | Fix |
|---|---|---|
| The driver's attach ran before the loop's `try` | A cancel landing after the count went up left a driver registered for good: the automatic checkpoint stayed off and no tip flush folded the backlog (question 31's unbounded WAL again). One landing in the detach's PRAGMA left the checkpoint off | The driver is a token in a set, so attach and detach are idempotent. The attach is inside the `try`; the exit is redone if a cancel lands in it |
| A cancel landing just after `with lock:` acquired the lock, before the statement's handler covers it, leaves it held. The probe measured 1.6-2.1% of 1,000 random landings in a tight loop (`benchmarks/state_store/async_with_probe.py`, two runs, CPython 3.14; `results/async_with_probe.json`). The sweep found it at point 3, the return of `RLock.__enter__` in the attach | Every later `flush` or `close` blocked for good | `maintain` records the lock counts it was entered with and restores them on any exit by exception (`_release_held`). The loop's exit releases any store lock its thread holds; between its sections it holds none. `_maint_lock` is an `RLock`, so an interrupted step can tell whether it holds it |
| `threading.Event.wait` runs Python code around its condition's lock | A cancel landing there could leave that lock held, and the tip path sets the wake under the store lock | The wake is a plain lock (`_Wake`): every operation is one C call |
| The exit's cleanup was a helper call in a `finally` (found by the sweep after the first fix) | A cancel landing at the helper's first instruction skipped it: a driver left registered | The redo is written inline in the `finally`, with no instruction that checks before its `try` (the "redo pattern" at the top of `store.py`) |
| The idle loop waited `_MAINTENANCE_POLL_S` = 1 s in one C call, which a cancel cannot interrupt. `THREAD_CANCEL_GRACE_S` is 1 s too | A cancel that arrived just after a wake took 0.98 s and timed out the grace, so the registry abandoned the thread | The loop waits in 50 ms slices (`_MAINTENANCE_CANCEL_SLICE_S`). Idle, that costs 2.5 ms of CPU per 5 s |
| `ReaderLease.__del__` (any thread, the loop's included) acquired then entered its `try` | The same window as `with` | It restores the counts it found, inline |

`maintain` also starts without the store lock now, and no longer drains a finaliser's
queued release: the next flush, scan, `checkpoint()` or `close` does. The loop thread
touches no lease.

**S6 driver API (stable).** S6 wires exactly this:

```python
from vibe.cardano.ledger.state_store import StateStore

key, store = registry.allocate(lambda _rid: StateStore.open(state_dir), StateStore.close)
thread = registry.fork_linked_thread("ledgerdb-maintenance", store.run_maintenance)
```

* `StateStore.run_maintenance(stop=None, *, poll=1.0)` is the thread's body. It refuses
  to start under the store lock. It returns when the store closes, `stop_maintenance()` is
  called, or `stop` is set. An error in a step goes up, so the linked thread takes the
  node down.
* `StateStore.stop_maintenance()` never blocks. Every running loop returns at once, or
  after its current step; `thread.wait_thread()` waits for it. Measured idle: the call
  0.008-0.025 ms, the loop gone 0.05-0.21 ms after it. *(Review of follow-up 5: the stop
  is sticky for the store's life. A loop started afterwards, including one forked before
  the call whose thread had not yet reached `run_maintenance`, returns at once. A loop
  that must be stopped and restarted on the same store takes its own `stop` event.)*
* `StateStore.close()` stops every loop too, and waits for a step in progress.
* `StateStore.maintain()` is one step, for a caller that wants one off the tip path
  (idle time, shutdown). It is a step, not a driver: only a running loop turns the tip
  path's fold off.

The shutdown is the registry's close (`_release_all_by`, `resource_registry.py:733-752`).
It cancels the threads first, newest first, within one `THREAD_CANCEL_GRACE_S` (1 s). Then
it releases the resources, newest first, so `store.close` runs after the loop has been
cancelled:

```mermaid
sequenceDiagram
    participant O as Registry owner (close)
    participant L as Maintenance loop (linked thread)
    participant S as StateStore
    O->>L: cancel_thread: AsyncCancelled thrown (one per thread)
    alt idle: in a 50 ms wait slice
        L-->>O: lands at the slice's end; the exit unregisters the driver
    else inside a step's checkpoint (one C call, up to seconds)
        Note over O,L: past the 1 s grace the registry abandons the thread
        O->>S: close: waits for the step (_maint_lock), then closes
        L-->>S: the cancel lands as the checkpoint returns; the exit sees the store closed
    end
    O->>S: close (the resource's release), unless done above
```

Measured: a registry cancel of an idle loop took 0.17-55 ms (median 24 ms) over 50 runs,
and S6's recipe shuts down in tens of ms (the test bounds it at 0.25 s).

*Guarantees.* Once the thread has ended, whether by return, an error, or `AsyncCancelled`
at any point (attach and detach included):

* none of its driver registration is left;
* the automatic checkpoint matches the state (on, with no driver);
* it holds no store lock;
* the next tip flush that finds no reader folds a pending backlog;
* committed rows are unchanged (a checkpoint never changes committed content);
* a new loop can attach and complete a step.

A cancel abandoned after the grace still leaves all of that once it lands. Two limits
apply. These guarantees rely on the registry throwing one `AsyncCancelled` per thread
(`_OSThread.cancel_thread`). And CPython swallows an exception that lands inside a
garbage-collector finaliser running on the thread ("Exception ignored in"); since m7.8.16b
the registry throws it again after the finaliser, so the loop still ends cancelled, but a
scan lease finalised there may keep its connection leased past the close (follow-up 7,
question 41, below).

**Question 36: the bound is a liveness test.** Past `MAINTENANCE_WAL_GROWTH`, a tip flush
takes the backlog back only from a stale driver. A driver is stale when it passed no
checkpoint (a PASSIVE pass not refused as busy) in the `MAINTENANCE_LIVENESS_S` (10 s)
before the flush took the store lock, and is not inside its step's checkpoint section
(review of follow-up 5, below). A healthy driver is woken instead. Reaching the
bound never refuses or blocks a commit; it only ever leads to a fold attempt, the
driver's or the tip path's no-wait one.

* *Why.* Conway's NEWEPOCH applies the reward update (`updateRewards`,
  `applyRUpdFiltered`) before EPOCH, and so before SNAP (cardano-ledger 8af7a3a915,
  `eras/conway/impl/src/Cardano/Ledger/Conway/Rules/NewEpoch.hs:168-175`, `:207`;
  `Epoch.hs:290`). The reward flush therefore lands right after the hand-over. A full one
  appends 250.2 MiB at 2.6 M delegated accounts and 500.3 MiB at 5.2 M (the quiet re-run).
  As a size test alone, at 5.2 M it handed a healthy driver's 906 MiB backlog to that
  25 s flush.
* *Progress is recorded without a lock*, after every pass. A driver therefore stays live
  while a long flush holds the store lock (the step starts without it). Liveness is
  judged as of the flush's start, because a driver cannot finish a step while that flush
  holds the lock.
* *Why 10 s* (non-decisive). A healthy driver passes a checkpoint at least every `poll`
  (1 s) plus one pass. A pass took 0.3-2.0 s on the 44 M store, and 5.9 s at most in
  follow-up 4's slowed WAL-drop runs. A stale driver bounds the WAL at the hand-over size,
  plus the bound, plus 10 s of flushes. That is about one flush at one flush per block,
  and more while syncing (question 40: Elder kept the time window, follow-up 7 below).
* *Unchanged.* No driver → the tip path folds, as before. The stuck-driver test keeps its
  assertions, with the window pinned to 0. A long reader with a healthy driver → re-arm,
  not a tip-path fold. The reward flush is still one transaction (splitting it is a
  separate design, for Elder).

Tests (failing first, e4c0db60; `test_state_store_cancellation.py`, and the question 36
tests in `test_state_store_maintenance.py`):

* `AsyncCancelled` landing in the attach's or the detach's PRAGMA leaves no driver and the
  checkpoint on. Before: a driver left registered, or the checkpoint left off.
* A registry cancel ends an idle loop within a quarter of the grace (before: 0.98 s), and
  `stop_maintenance` ends one polling at 30 s at once.
* **The sweep.** `AsyncCancelled` is raised at each eval-breaker point of the loop thread
  in turn (`sys.monitoring` `PY_START`, `C_RETURN` and `JUMP` in `store.py` and
  `threading`). The fold path has 95 points and the re-arm path (a reader pinning first)
  247. After every run the invariants above are checked, and every eighth run (and at the
  end) adds `integrity_check` and a new driver completing a step. Before the fix it failed
  at point 3 with a store lock held, and the next `close` hung.
* **The registry's own cancellation at random delays.** `cancel_thread`, or `_throw_to`
  directly. Tip flushes run on their own thread every 0-3 ms, a scan pins the WAL for a
  random time, a backlog is pending, and the poll is 0-20 ms. At least 20 seeds run, for
  20 s. The same invariants are checked. This test did not catch the defects on 952571da in
  its 20 s; the sweep is the one that does.
* A cancel abandoned after the grace (the step inside a 1.5 s checkpoint), with the store
  left open and with the registry closing it: consistent once the cancel lands, and the
  reopened store intact.
* S6's recipe shuts down within 0.25 s, and the reopened store is intact.
* Question 36: a reward-sized flush past the bound (patched to 1 MiB) with a healthy
  driver, pinned and not, copies no backlog and wakes the driver, whose step folds it.
  Before: the flush folded it, or turned the checkpoint back on. A driver stale for longer
  than the window loses the backlog to the next flush past the bound.

**Numbers (non-decisive).** These are only `maintenance_probe`'s pin and large cases, re-run with `--before` = dd9d1b6a (follow-up 4 plus the quiet re-run) against `after` = this branch. They ran in the Linux container (6 GB cgroup, CPython 3.14.11, SQLite 3.46.1), interleaved before/after.

The host load was 33-79, so the timings only show that nothing moved by an order of magnitude. Each row's container and host load are recorded in `benchmarks/state_store/results/linux_maintenance_fu5_pin.json` and `linux_maintenance_fu5_large.json`.

| Case (cold, 2 runs × 2 reps per tree) | 2.6M before | 2.6M after | 5.2M before | 5.2M after |
|---|---|---|---|---|
| Pin: WAL growth since hand-over through 14 pinned tips, MiB | 440-442 | 440-442 | 571-574 | 571-574 |
| Pin: overflow / automatic checkpoint before the reader's release | no / off | no / off | no / off | no / off |
| Pin: slowest pinned tip flush, s | 0.31-0.62 | 0.30-0.47 | 0.32-0.39 | 0.16-0.31 |
| Pin: fold done after the release, s | 0.25-1.06 | 0.57-0.83 | 1.16-13.35 | 1.22-13.32 |
| Container load (1 min) | 17.3-18.1 | 17.7-18.4 | 16.5-17.7 | 16.9-18.0 |

| Large case (one run per tree, 4 reps) | 2.6M before | 2.6M after | 5.2M before | 5.2M after |
|---|---|---|---|---|
| Cold: tip flush with the backlog pending, s | 0.22-0.23 | 0.14-0.16 | 0.23-0.32 | 0.09-0.22 |
| Cold: `maintain()` step, s | 0.52-0.68 | 0.49-0.59 | 0.99-5.04 | 0.95-7.89 |
| Cold: peak / after `memory.current`, MiB | 1551-1552 / 134-135 | 1551-1552 / 134 | 2939-2940 / 130-132 | 2923-2940 / 112-133 |
| Cold: maintain wall with a 325k-entry flush in flight, s | 9.43 | 14.34 | 9.45 | 16.07 |
| Warm: maintain wall with a 325k-entry flush in flight, s | 5.78 | 9.97 | 18.01 | 14.31 |
| Container load (1 min) | 17.3-19.1 | 17.6-18.2 | 14.8-18.5 | 14.1-20.8 |

Both trees agree on the pin case: the bound never trips, the checkpoint stays off while the reader pins, there are no loop errors, and the backlog folds after the release. The 13 s folds (one rep in each tree at 5.2M) are the same checkpoint waiting behind the host's I/O. Memory is unchanged.

The one large-case flush-in-flight run per tree spreads 5.8-18 s in both trees, so it does not separate them. The follow-up's own figures are the latencies above: stop call 0.008-0.025 ms; loop gone 0.05-0.21 ms; registry cancel 0.17-55 ms, median 24 ms, over 50 runs at load 25-37; 2.5 ms of CPU per 5 s idle.

Open questions (continuing from 38):

* **39. The same `with` hazard exists wherever an asynchronous exception can land.**
  **Superseded (m7.8.16b part b, VNODE-660, 2026-12-24):** the store's `_lock`,
  `_maint_lock` and scan locks are now `MaskedLock` locks (part a, VNODE-641: the
  registry's mask). Their acquire and release are masked and their body is not, as
  `withMVar` and `RAWLock.withWriteAccess` are, so a linked failure or a cancel can no
  longer leave one held, on the owner's tip path or on a worker. See the record below the
  original text.

  *The original record:* the
  registry owner receives `ExceptionInLinkedThread` there: the node's main thread, which
  flushes. A landing just after any `with self._lock:` in the store's tip path leaves the
  lock held by the owner. `_lock` is re-entrant, so the owner's own `close` still works,
  but a maintenance step then blocks on it until the process ends. The registry's own
  `_OSThread._run` and `_deliver` use `with self._lock` the same way. This needs a
  registry-wide answer (the #177 lane). One option: deliver to the owner only at points
  it polls, as Haskell's `mask` effectively does.
  *Decided (2026-12-24): accepted and recorded here for #208; the registry-wide fix,
  linked-failure delivery masked around lock acquire and release as Haskell's `bracket`
  and `mask` do, is VNODE-641 (M7.8.16b, the #177 lane).*

  *The part b record (VNODE-660).* Haskell's choice is the default. ouroboros-consensus
  guards LedgerDB and ChainDB state with `RAWLock.withReadAccess` and `withWriteAccess`:
  a `bracket` and a `generalBracket`, so the acquire and the release are masked and the
  body runs unmasked (RAWLock.hs:161-165, 189-198 at the parent of 9913ef54b;
  `implGarbageCollect`, LedgerDB/V2.hs:353, `openStateRef`, V2.hs:614-619,
  `implForkerCommit`, V2/Forker.hs:161, and `copyToImmutableDB`,
  ChainDB/Impl/Background.hs:171, at 88ae3dbc). Only `atomically` cannot be cut. So:

  | Section | Kind | Why |
  |---|---|---|
  | Point reads, a scan's statements, loads, builds, the flush's writes, the maintenance step's checkpoints | `with lock:` (body unmasked) | Haskell's bodies are ordinary IO; each already undoes itself on an exception (`ROLLBACK`, the redo pattern) |
  | The flush's `COMMIT` and its move of the anchors | `with lock.masked():` | the in-memory switch is `atomically` in Haskell (the changelog's in `flushLedgerDB`, V1.hs:481-494 at 48e3c4c0d4^; the forker's in `implForkerCommit`). The store commits first, so the commit joins it |
  | A scan connection's lease-out (the pool's pop and its `ReaderLease`, `_lease`) and its hand-back (`_release`) | `with lock.masked():` | `bracket`'s acquire and release run masked (`withStateRef`, V2.hs:623-633) |
  | The maintenance step's re-arm and completion; one connection's close in `_close_readers` | `with lock.masked():` | several fields (and the automatic checkpoint) that must change together, as a `TVar` update does |

  A masked body holds only attribute and dict updates and C calls that cannot be
  interrupted anyway, so it adds only its few bytecodes to an exit. The longest is the
  anchors' move after a large flush: 0.006 ms after 20 keys, 22 ms after 200,000.

  *Re-entrancy.* `_lock` is re-entered throughout (a view's read takes it, then the
  lineage's lookup and the anchor read take it again), so it is `MaskedLock(reentrant=True)`
  (the store's `_StoreLock`). Scan locks too: a lease finalised on the thread that steps its
  scan releases at once. `_maint_lock` is never re-entered; it is a `_StoreLock` only for
  `run_maintenance`'s refusal to start under a store lock, which needs an owner probe.

  *Lock order, unchanged:* `_lock` -> `_maint_lock` (`_stop_maintenance`, from `close`
  and a fresh load's swap); `_lock` -> a scan lock (`_drain_released`, a scan's error path,
  `_close_readers`). `maintain` takes `_maint_lock` and `_lock` one at a time. `_fetch` and
  `_read_parallel`'s statements take a scan lock alone. A lease finaliser only tries a scan
  lock and then `_lock`, never waiting (`_release_nowait`). These are the store's only bare
  acquires: `MaskedLock` has no no-wait acquire, so they keep follow-up 5's count
  restoration. Masked sections nest only `_lock` inside `_lock`. `_Wake` keeps its bare
  `threading.Lock`: it is a flag with no body, released by any thread.

  *Interruptible waits.* A `MaskedLock` acquire that has to wait ends with the failure and
  without the lock. Three callers wait inside cleanup and were changed to cope. A scan's
  hand-back that is interrupted queues the connection in `_released`, and the next holder
  of `_lock` gives it back. A `close` interrupted while it waits for a step is finished by
  the next `close` (the registry's release of the store); before, the second returned at
  once and left the writer open. And `_close_readers` closes one connection per masked
  step. `_release_held` (follow-up 5's undo of a lock left held) is gone from the loop's
  exit and the step's unwind: nothing can leave one held now.

  *Tests* (`test_state_store_masked_locks.py`, failing first on bfd6004f):

  * The acceptance, `test_a_linked_failure_at_any_point_of_a_store_lock_never_strands_it`
    (seeds 1-3, 150 runs each, in a subprocess, `_store_lock_stress.py`). Each run is S6's
    recipe with a backlog pending behind a pinned scan, so the loop steps every few ms. A
    linked reader loops too, and the owner (main thread or worker) loops over tip-path
    work. Then a linked thread fails: at random points of every lock (`loop`), while the
    owner waits for a held `_lock` (`wait-lock`) or scan lock (`wait-scan`), while the loop
    waits for a held `_maint_lock` (`wait-maint`), and while the owner's `close` waits for
    a step (`close-waits`). Every run must end with `ExceptionInLinkedThread` within 2 s,
    with every lock free, no driver and the store closed; the last exits 1. Before, every
    seed and every phase run alone failed within its first two runs. The failures were
    hangs, a lock or a maintenance driver left behind (a worker stuck in a wait that
    could not be interrupted), the writer left open, or
    `OperationalError('cannot rollback - no transaction is active')` in place of the
    linked failure. After: 450 of 450, worst 0.004-0.064 s (`loop`), 0.05-0.11 s (waits
    on `_lock`, `_maint_lock`, `close`), 0.28 s (`wait-scan`, whose release waits out a
    0.3 s holder).
  * `test_a_linked_failure_during_a_flush_commit_arrives_after_the_anchors_move`: the
    failure is deferred, the anchors move, the new version reads. Before, it landed inside.
  * `test_a_scan_whose_hand_back_is_interrupted_queues_its_connection`: the owner exits in
    under 1 s, the connection is queued and then drained by `checkpoint`. Before, it stayed
    blocked for the holder's 5 s.
  * `test_a_close_interrupted_while_it_waits_for_a_step_is_finished_by_the_next`: before,
    5 s blocked.
  * `test_every_store_lock_is_a_reentrant_masked_lock` and
    `test_run_maintenance_refuses_to_start_under_a_store_lock` (both locks).
  * The cancellation suite's lock checks now take each lock from another thread (a
    `MaskedLock` has no `acquire`). It passes unchanged otherwise, including the
    injection sweeps and question 41's test (both parameters).

  *Overhead* (uncontended, one thread, a 10,000-key store, median of 7 at host load
  17-30). The table compares the bare `RLock` before with `MaskedLock` after:

  | Operation | Before | After |
  |---|---|---|
  | A `with` pair | 0.045 us | 0.42 us |
  | `next_serial` (one pair) | 0.11 us | 0.48 us |
  | Point read of the anchor (three nested pairs) | 2.95 us | 4.37 us |
  | Point read the diff answers (two pairs) | 0.51 us | 1.30 us |
  | Tip flush, 20 new keys | 250 us | 335 us |
  | Scan, 10,000 rows | 10.9 ms | 10.9 ms |

  Per pair, it costs 0.38 us more, under the few microseconds the card set as the limit.
  Nested pairs on the read path add up: the anchor read is 48% slower. Cutting the
  nesting (one hold per read) was open for Elder; *decided (2026-12-24): not now*, see
  the follow-ups below.

  *Review of part b (2026-12-24).* A masked section entered from unmasked code
  is not entered at once: a throw can land at the start of `masked()`, before the mask.
  Whatever must be undone if the section never runs therefore has to stay inside a `try`
  that undoes it. A new sweep, `_ThrowInjector`, throws at every eval-breaker point in
  turn, as `_throw_to` delivers it: deferred where the thread is masked, raised where it is
  not, with the registry's own points counted. It covers a tip flush, a scan, a group
  build, an in-place load and the maintenance loop. On 0baa3b39 it found four holes:

  | Where | What the throw left | Fix |
  |---|---|---|
  | Between the flush's `try` and its masked commit (`masked()`'s start); this hole is new in part b | The write transaction open. It holds SQLite's write lock, and every later `BEGIN IMMEDIATE` fails | The masked section moves into the `try`; the handler rolls back unless `committed` |
  | At the return of the flush's and a build's `BEGIN IMMEDIATE`, before the `try` (older than part b) | The same | `BEGIN` moves inside the `try`; the rollback runs only `if in_transaction` |
  | At the return of an in-place load's `BEGIN` (older than part b) | The same, and `_in_load` set, so every later flush raised "flush during a load" | The same |
  | At the start of `_release`, after `ReaderLease.release` had cleared the lease, and after `_drain_released` had popped the queue (older than part b) | The connection lost: leased, in its read transaction, pinning the WAL until close | The lease keeps the connection until the masked hand-back (or the queueing) clears it, so its finaliser is the backstop. A drained connection stays queued until the hand-back takes it out; every queued release runs under `_lock` |

  A group build's `COMMIT` raised "cannot rollback" from its handler when the throw landed
  at the commit's return, as the flush's did. It is now masked together with the group's
  registration. The finaliser's own start is still a landing point that loses the
  connection. That is question 41's accepted outcome, pinned by its test, and unchanged.
  The loop sweep passes on bfd6004f too, whose loop undid a lock left held on its way out;
  it guards part b's removal of that undo. The micro-benchmark reproduces (load 17-21): a
  `with` pair 0.068 us (`RLock`) against 0.43 us (`_StoreLock`); three nested pairs 0.15
  against 1.24 us.

  *Follow-ups to the review (Elder's decisions, 2026-12-24, inside VNODE-660).*

  1. *Fixed: a throw inside a rollback handler's own cleanup.* While an ordinary error was
     being handled, a throw landing in the handler (at the start of `_abort_flush` or
     `_forget_pool_names`, say) skipped the `ROLLBACK` and left the write transaction
     open. Haskell runs such cleanup as a `bracket`'s release: masked, so a `throwTo`
     during it is delivered when it ends, in place of the exception being handled
     (`withStateRef`, LedgerDB/V2.hs:629-633, and `withForkerByRollback`, V2.hs:693-697,
     at 88ae3dbc; `RAWLock.withWriteAccess`'s `generalBracket`, RAWLock.hs:189-198 at the
     parent of 9913ef54b). The store gets the same outcome with the module's redo pattern
     and no lock operation: the cleanup is redone if a throw lands in it, then the throw is
     raised (the ordinary error if none was delivered). It is used in the flush's,
     the build's and the in-place load's handlers, and in one handler that now covers a
     fresh load and its swap. The new sweeps (`_ErrorThenThrow`) fail each SQLite or
     file-system step in turn and, for each, throw at every point after it. On the merged
     head before the fix (3f635c2e) they found:

     | Where | What it left | Fix |
     |---|---|---|
     | Flush, any statement failing, then a throw at `_abort_flush`'s or `_forget_pool_names`'s start | The write transaction open | The rollback in the redo pattern |
     | Flush, a throw at the `ROLLBACK`'s return | The owner cache (`_owners`) kept the rolled-back owners | The same (the cache is cleared in the redone cleanup) |
     | Build and in-place load, any statement failing, then a throw at `_forget_pool_names`'s start | The write transaction open | The same |
     | In-place load, its `COMMIT` failing (no throw needed) | The transaction open: the `COMMIT` was in the `try`'s `else` | The `COMMIT` moves into the `try` |
     | Fresh load, the staging connect or `_init_schema` failing, with or without a throw in the handler | The staging file left behind (and the connection open) | The connect moves into the `try`; the cleanup in the redo pattern |
     | Fresh load whose swap fails before the rename ("WAL busy", or any error or throw there) | The new file generation on the old file, so the old file's groups raised `StaleVersionError` (older than part b) | The generation goes back to the old file before the swap and moves to the new one in the same masked section as the rename |
     | The swap, a throw at the writer's close or the rename's return | The handler cleaned up a store that had been swapped, or left the closed writer in place | The close with its flag, and the rename with the generation, are masked sections; the writer's reopen is redone |

     Each must also raise the throw when it was delivered, and leave no transaction, no
     load in progress, no staging file, the caches equal to the rows, and the next flush
     working. `test_a_wal_pinned_outside_the_store_keeps_the_old_store` now also checks the
     old file's generation and group (it failed before the fix: generation 1, not 0).
  2. *Fixed: `_read_parallel`'s readers came back mapped.* If one `lease.release()` in its
     `finally` was interrupted, the other leases went back through their finalisers
     without `PRAGMA mmap_size=0`. Now the hand-back itself unmaps a connection
     `_read_parallel` mapped (`StateStore._release`, the finaliser's and a queued one's
     path included; it stays in `_mapped` until the reset has run), and the `finally`
     releases every lease in the redo pattern. Question 41's finaliser outcome and its
     test are unchanged. The new sweep throws at every point of the `finally`; before the
     fix its first point left all three readers in the pool at `mmap_size` 2147418112.
  3. *Not now: one lock hold per read.* Cutting the read path's nested holds is not done and
     gets no card. Measured: 0.38 us more per pair, the anchor point read 2.95 -> 4.37 us.
     Revisit only if a store or sync benchmark shows lock overhead (Rigor Before Opinions).
  4. *Accepted: a delivered failure still waits for one fetch step.* A scan whose failure
     was already delivered waits for its scan lock's holder (one fetch step) before it
     releases, as a Haskell `bracket` release would.

  Overhead of 1 and 2: no lock operation on any normal path (the redo runs only in
  handlers). A fresh load's swap takes two short masked sections more, once per load. A
  scan's hand-back adds one set lookup (0.016 us); a 20-key scan measured 19.2 us before
  and 19.5-19.7 us after (noise level), `_read_parallel` with one reader 6.4-6.5 us
  either way.

  *Adversarial review of the follow-ups (2026-12-24).* With one ordinary error and one
  throw, the redo handlers held at every point in the store's own frames (flush, build,
  both loads with the swap, close). No `_read_parallel` point returned a reader mapped.
  Two throws broke the redo. One registry throws at most once to a thread: one
  `AsyncCancelled` to a worker (`cancel_thread`, `vibe/core/resource_registry.py:940-946`)
  and only the first linked failure to its owner (`_deliver` keeps `_first_failure`, and
  one arriving while the registry closes is kept, not thrown, `resource_registry.py:1098-1114`).
  A second throw still reaches a store thread from module-level `link()`, which throws once
  per linked thread that fails, with no dedup (`resource_registry.py:1351-1363`); as a
  worker's `AsyncCancelled` plus a failure from another registry or a `link()`; or from the
  redelivery helper, which throws again an exception a callback swallowed
  (`_redelivering_hook`, `resource_registry.py:505-550`). The first throw landed in the
  cleanup, and the second then landed at the redo's `continue`, a backward jump outside
  its `try`. That skipped the cleanup and left the write transaction open, or the staging
  file behind. `test_an_error_then_two_throws_never_leave_a_rollback_half_done` lands the
  second throw at each of the 12 points after the first. It failed on 25f0225d for every
  operation: a flush at step 4, a build and an in-place load at step 2, a fresh load at
  step 1, each with the first throw at the cleanup's start. Fixed: the four rollback
  cleanups now run as `with self._lock.masked():` inside the redo's `try`, as a
  `bracket` release runs masked (`withStateRef`, LedgerDB/V2.hs:629-633 at 88ae3dbc).
  That adds one re-entrant masked hold, on the error path only. A throw during the
  cleanup now waits for it to end, and each cleanup is attribute stores and C calls that
  never wait. Two residuals remain and are counted, not failed: a first throw in
  `MaskedLock.masked()` itself, before the mask holds (registry code), or in the writer's
  reopen after a swap, followed by a second throw at the jump. The reopen stays unmasked
  because it can wait in SQLite's busy handler for up to 5 s, past the 2 s exit bound.
  Each residual needs two throws within a few bytecodes. The sweep counted 95 of them in
  a flush (of 4,777 pairs), 35 each in a build and an in-place load (of 1,645 and 1,801)
  and 250 in a fresh load (of 16,491).

  *Decided (Elder, 2026-12-24): the residual is accepted and recorded* (the registry's
  owners agree), as the gap entry
  [the ledger store's rollback cleanup cannot run masked from the moment a throw lands](../../specs/gaps/storage.md#storage-the-ledger-stores-rollback-cleanup-cannot-run-masked-from-the-moment-a-throw-lands).
  Python cannot run an exception handler masked, as GHC runs `catch` handlers. Haskell's
  `mask $ \restore -> ...` only moves the window in Python, because `restore` has the same
  few bytecodes before its exit pushes the mask again. A mask pushed as the throw is
  delivered would have no owner to pop it, could leave the thread masked for good, and
  the registry's close would then hang. The worst case is no worse than a crash at that
  point, as long as nothing uses the store again in that process, to read or to write
  (the thread is ending, and its registry closes the store next):

  | Residual | What it leaves | Why that is safe |
  |---|---|---|
  | A flush, a build, an in-place load | The write transaction open, the caches possibly ahead of the rows | Every later `BEGIN IMMEDIATE` fails (reads through the writer still see the failed rows, the readers do not); SQLite rolls the transaction back on close or on the next open |
  | A fresh load before the rename | The staging file (215 of the 250; until the final follow-ups 65 of them also left the writer on the staging connection, below) | The next open removes the staging file (`StateStore.__init__`), as does the next fresh load (`_staged_load`); the old store's file is untouched, and the writer is on it |
  | The writer's reopen after the rename | The writer closed | Every later call raises `sqlite3.ProgrammingError`: the node fails stop, nothing is corrupt |

  A later way to close the reopen case, not done now: open the writer with
  `busy_timeout=0` and retry in short slices under the mask, checking for a deferred
  throw between slices, as `_acquire_interruptibly` waits for a lock
  (`resource_registry.py:633-650`).

  *The rename window (the registry owners' review of b1fb3ceb..8a49a681, 2026-12-24).*
  Their mutation M4 took `os.replace` and `self._file_gen = new_gen` out of `_swap_in`'s
  masked section, and it survived every test. A throw at the rename's return then left
  the generation on the old file: `_swap_in`'s `finally` reopened the writer on the new
  file, and `_staged_load`'s handler, seeing `_file_gen != new_gen`, took "not renamed"
  and kept the old generation, so the old file's groups read as valid on a file that no
  longer holds them.
  `test_a_throw_at_every_point_of_a_fresh_load_keeps_the_generation_on_its_file` throws
  once at every point of a fresh load (a table and a marked group), masks kept. After
  each point, the file at the store's path, `_file_gen`, the writer and a reader must all
  be the old store or all the new one. The anchor's group must pass its check, the
  writer and a reader must both read its marker row, the other file's group must be
  stale, and the next flush must work. With M4 applied it fails at point 333 of 363, the
  throw at `os.replace`'s return ("a new file under the old generation"). On the real
  code it passes.

  *Final follow-ups (Elder's decisions, 2026-12-24, inside VNODE-660).* The review left
  one hole open for Elder: `loading` and `building` were `@contextmanager` generators that
  held `_lock` and the write transaction across their `yield`. contextlib's `__enter__`
  and `__exit__` are Python frames, so a throw could land at `__exit__`'s start, or as
  `__enter__`'s `next(gen)` returned, before the generator was resumed or the `with`
  covered it. The generator then stayed suspended, holding `_lock` and the transaction (an
  in-place load also left `_in_load` set), for as long as the exception's traceback lived,
  and a registry thread's exception lives on in its `Thread`. `bulk_section` and
  `snapshots._mapped_reads` had the same window. Elder's decisions, all built here:

  1. *Fixed: the body is a function, Haskell's shape.* `store.loading(body, fresh=...)`,
     `store.building(kind, ddl, body)` (`body(group)`), `store.bulk_section(body)` and
     `_mapped_reads(store, body)` run the body and return its result, as `bracket` takes
     its body as a continuation (`withStateRef`, LedgerDB/V2.hs:623-633, and
     `withForkerByRollback`, V2.hs:693-697, at 88ae3dbc). `with self._lock:` takes the
     lock (its release is the lock's C `__exit__`), and every frame between it and the
     rollback handler is the store's own and on the stack, so a throw anywhere unwinds
     through the handler; no library frame and no suspended generator sit between the lock
     and the cleanup. `bulk_section` lowers its count, and `_mapped_reads` unmaps the
     writer, in the redo pattern, masked. A caller that needs the group after a build
     returns it from the body. Call sites changed: the store (`load_map`, `load_set`), the
     snapshot modules (`snap_shot_from_instant_stake`, `_materialize_snap_shot`,
     `dec_snap_shot_into_store` with `_joined`, `freeze_drep_pulser_inputs`,
     `dec_gov_state_into_store`), `load.py` (`load_new_epoch_state`, `dec_map_into_store`,
     `dec_set_into_store`), the ledger-state codec (`dec_new_epoch_state`,
     `decode_new_epoch_state`) and the snapshot codec (`decode_snapshot_state`'s store
     path), plus the tests and benchmarks. The strict `xfail`,
     `test_a_throw_in_contextlib_frames_of_a_store_section_leaves_nothing_held`, failed on
     78db443d as before (a build at point 6, `_lock` held; both loads at point 11, the
     transaction open). It is now a passing test over five sections (both loads, a build,
     a bulk section, mapped reads) with the throw at every point of the store's modules,
     the registry, `threading` and contextlib, the exception kept alive while the state is
     checked. Measured, median of three interleaved runs at host load 11-12, each a median
     of 7, a 200,000-row store: a fresh load of 200,000 rows 166.6 -> 154.3 ms, an
     in-place load of 20,000 rows 18.7 -> 15.1 ms, a build of 20,000 rows 18.8 -> 18.2 ms,
     a 20-key tip flush 239 -> 214 us, a 20,000-key flush 132.8 -> 129.9 ms. All within
     noise: no cost.
  2. *Fixed: a failed swap resumes the old store's maintenance.* `_swap_in` stops
     maintenance before it folds the old WAL back. Only "WAL busy" handed the backlog
     back; a throw or an error between `_stop_maintenance` and the busy check, or an
     `OSError` at the directory fsync before the rename, kept the old store with its
     backlog dropped (no step would fold it or drop its pages). Now `pending` is read
     before the stop, and `_swap_in`'s `finally`, after the writer's reopen, hands it back
     (`_begin_maintenance`, masked, idempotent) whenever the old store is kept.
     `test_a_failed_swap_that_keeps_the_old_store_resumes_its_maintenance` (an error
     closing the readers, a throw after the stop, the directory fsync) failed on 78db443d
     in all three cases.
  3. *Fixed: the writer is put back first.* `_staged_load`'s handler starts with
     `self._db, self._file_gen = live, live_gen` (when not swapping), plain attribute
     stores before any point a throw can land at. The two-throw residual of a fresh load
     no longer leaves the writer on the staging connection: of its 250 cases, 215 leave
     the staging file only and 35 the writer closed after the rename (on 78db443d: 150,
     65 with the writer on the staging connection, its reads disagreeing with every
     reader's, and 35). The sweep now records what each residual case left
     (`_residual_left`) and fails if any leaves the writer on the staging file. The flush,
     build and in-place load breakdowns are unchanged: 95 (90 the transaction open, 5 only
     the caches), 35 (30, 5) and 35 (30, 5).
  4. *Fixed in part, the rest accepted: traceback-held cursors.* A writer cursor a frame's
     local holds in a statement not run to its end (the build's `SELECT` of the next group
     id, `count_rows`, the swap's checkpoint, after an injected `fetchone` failure) lives
     as long as that frame, and a `DROP TABLE` (a flush's reap) then fails with "database
     table is locked", a checkpoint is partial. The redo pattern's `landed` local held the
     exception whose traceback holds its own frame: a cycle, so even after the caller
     dropped the exception the frames lived until a collection. Each redo now clears
     `landed` as it raises it (`try: raise landed` / `finally: landed = None`), which costs
     nothing on the normal path. `test_a_rollback_redone_after_a_throw_leaves_no_cursor_alive_once_dropped`
     (a build and an in-place load, an error at each step and a throw at each point after
     it, the collector off) failed on 78db443d at 8 pairs of each and passes now. Left, as
     measured with an injector that makes no cycle of its own: a throw deferred in a masked
     section is raised by the registry's `_MaskedSection.__exit__` from its own local
     (`deferred`), the same cycle outside the store (11 pairs of a build's 153, 14 of an
     in-place load's 166, 23 of a fresh load's 1,291 on this branch; 19, 22 and 31 on
     78db443d), and a caller that keeps the exception keeps the frames whatever the store
     does (22, 25 and 32 pairs; a registry `Thread` keeps its body's exception for
     `wait_thread`). Both are recorded in the gap entry, with their owners.

  *Adversarial review of the final follow-ups (2026-12-24).* Each fix was mutation-tested:
  putting the writer's restore back in the masked cleanup brings back 65 residual cases on
  the staging file (150, 65, 35, as on 78db443d); removing the hand-back in `_swap_in`'s
  `finally` fails the three swap cases; keeping the redo's `landed` local fails the cursor
  test at its first pair; a `@contextmanager` around `building`'s lock fails the contextlib
  sweep for a build, a bulk section and mapped reads. Nested sections (a bulk section
  around mapped reads and back, a fresh load with two builds or a bulk section), an
  ordinary error then a throw in a bulk section and in mapped reads, and the contextlib
  sweep on a plain worker thread leave nothing held. Found and fixed:

  - *The new mark's pools transaction.* `snap_shot_from_instant_stake` (SNAP's new mark,
    every epoch boundary) writes the per-pool snapshots in a transaction of its own after
    the build. Its `BEGIN IMMEDIATE` was before the `try` and its `COMMIT` after it, the
    shape the review of part b fixed in `building` and `_in_place_load`. A throw at the
    `BEGIN`'s return left the write transaction open, and the `finally`'s
    `_release_bulk_pages` then raised "database table is locked" in place of the throw, so
    the cancel was lost; a failed `COMMIT` left the transaction open too. Both are now
    inside the `try`, with the rollback in the redo pattern, masked.
    `test_a_throw_at_every_point_of_the_new_marks_pools_transaction_ends_it` and
    `test_an_error_then_a_throw_in_the_new_marks_pools_transaction_never_leaves_it_open`
    failed on f2d257f1 (the `BEGIN`'s return; the `COMMIT` failing).
  - *Decision 2's tests.* With the hand-back removed only the three targeted cases failed:
    the "WAL busy" path, whose hand-back decision 2 moved into the `finally`, was unpinned.
    `test_a_wal_busy_swap_resumes_the_old_stores_maintenance` pins it, and
    `test_an_error_then_a_throw_in_a_fresh_load_never_drops_the_old_stores_backlog` fails
    each step of a fresh load in turn with a throw at every point after it, on a store
    with a backlog and a driver (40 steps, 1,418 pairs): whenever the old store is kept,
    its backlog is pending and a step folds it.

  Two older cases the sweeps reached, not changed (both on 78db443d too): an ordinary error
  in `_mapped_reads`'s unmap (`PRAGMA mmap_size=0`) leaves the writer mapped, as a failed
  `ROLLBACK` leaves a transaction open (an error in the cleanup itself goes up); and a group
  built inside a top-level in-place load stays in `_groups` if the load rolls back. No
  caller builds inside an in-place load: `_joined` builds inside one only when it joins an
  enclosing fresh load, whose generation the rollback abandons.

  *Deferred, each with its owner* (Elder, 2026-12-24: every deferral names its owner):

  | Item | Owner | Where it stands |
  |---|---|---|
  | The two-throw residual (above) | The ledger store, `vibe.cardano.ledger.state_store.store` (lane S4); its first-throw window inside `MaskedLock.masked()` is the registry's, `vibe.core.resource_registry` (lane S8) | Kept by decision; the gap entry |
  | The writer's reopen after a swap, opened with `busy_timeout=0` and retried in short slices under the mask | The ledger store, `_swap_in` (lane S4) | Not done; the gap entry |
  | Traceback-held cursors: the registry's deferred raise (`_MaskedSection.__exit__`'s `deferred` local) | The registry, `vibe.core.resource_registry` (lane S8) | Asked of S8; the gap entry |
  | Traceback-held cursors: an exception the caller keeps | The ledger store (lane S4) | Accepted; the gap entry |
  | One lock hold per read (the read path's nested holds) | The ledger store, `store.py` and `views.py` (lane S4) | Not now, no card; revisit only if a store or sync benchmark shows lock overhead (follow-up 3 above) |
  | Question 44, `close` and leased connections | VNODE-597 (pinned, paged reads; M7.6.3) | Open; recorded under follow-up 7 below |
  | An ordinary error in `_mapped_reads`'s unmap leaves the writer mapped | The ledger store, `vibe.cardano.ledger.state_store.snapshots` (lane S4) | Recorded by decision, no card (Elder, 2026-12-25); the review above |
  | A group built inside a top-level in-place load stays registered after its rollback (no caller does this) | The ledger store, `StateStore.building` (lane S4) | Recorded by decision, no card (Elder, 2026-12-25); the review above |
* **40. The stale-driver bound grows with the flush rate.** It is the hand-over size,
  plus 256 MiB, plus 10 s of flushes. That is about one flush at one flush per block, but
  while syncing it could be a hundred or more of about 22 MiB each. A flush-count window
  (for example 10 flushes) would bound it tighter, but a healthy driver blocked behind a
  long flush could then look stale. Keep 10 s, or bound by flushes too? *Decided
  (follow-up 7): keep the 10 s time window.*
* **41. A cancel landing in a finaliser is swallowed.** CPython prints it and goes on, so
  the cancel is lost and the registry abandons the loop after the grace; the loop ends at
  `close`, which the registry calls next. A lease finaliser on the loop thread could also
  leave that lease's connection unreleased, pinning the WAL until `close` (it never leaves
  a lock held). Acceptable, or should the store run its own finalisers' releases on the tip
  path only? *Decided (follow-up 7): accepted. Measured, the pin outlives the `close`; see
  follow-up 7.*

No other Cardano node implementation was referenced or encountered.

**Review of follow-up 5: S6's driver API used hostilely** (2026-12-23). The review drove
the API through the real registry (`with_registry`, `fork_linked_thread`) as a careless or
hostile LedgerDB would (`test_state_store_driver_review.py`, failing tests first,
a2792aca; fixes b6f48043):

| Attack | Before | Fix |
|---|---|---|
| `stop_maintenance()` right after the fork, before the loop thread reached `run_maintenance` (a failed start) | The stop was a generation the loop read as it started, so the loop missed it and ran on: `stop_maintenance(); wait_thread()` hung until something closed the store. Measured: 2 of 200 forks with `sys.setswitchinterval(1e-6)` | The stop is sticky for the store's life (`_maint_stopped`) |
| Two loops on one store, one stop or close | `_Wake` wakes one waiter, so the second loop ended only at the end of its wait slice | A loop that returns on a stop or close passes the wake on |
| A slow but progressing driver: a checkpoint pass longer than `MAINTENANCE_LIVENESS_S` (a first pass copies the whole backlog, 906 MiB at 5.2 M accounts) with large tip flushes | Judged by its last *completed* pass, the driver looked stale mid-copy. A flush past the bound handed the backlog to the tip path for good (`_maint_overflow` stays set), and that flush folded it | A driver inside its step's checkpoint section (`_maint_in_step`) is live however long it has run. While a pass runs SQLite's checkpoint lock is held, so no other connection could fold anything anyway |

What held without a change (tests in the same file):

* two linked drivers, one cancelled through the registry: the other keeps the backlog
  (checkpoint still off) and folds it;
* `cancel_thread` timing out (the step inside a 1.5 s checkpoint), and a replacement driver
  forked in a new registry at once: the old loop's late exception unregisters only itself;
* the wrong order. A loop forked *before* the store is allocated in the registry still
  shuts down cleanly, because `_release_all_by` cancels every thread before it releases
  any resource (`resource_registry.py:733-752`). A store in an inner registry, closed
  under a loop of an outer one, ends the loop by itself, and nothing is delivered;
* the registry closing the store while a scan of the owner's pins a backlog: neither the
  cancel nor the close waits for the scan; the reopened store folds the WAL on its boot
  path;
* `stop_maintenance` hammered while another thread runs a fresh load and then `close`;
* a driver stuck *outside* a checkpoint (its thread parked on `_maint_lock`) still loses
  the backlog past the window and the bound;
* SIGKILL of a process with a real loop thread at its attach, re-arm, fold, page drop and
  detach. The reopened store is at its last commit: `integrity_check` ok, nothing
  pending, the automatic checkpoint on and the WAL folded by the open.

The injection sweep now also asserts that no step mark is left set. With both of the
mark's exception clears removed, it fails at point 33 (`PY_START` of
`_passive_until_short`). A one-off widening of the sweep to `contextlib`, `pathlib` and `os`
(the store calls them inside its sections) passed both paths.

```mermaid
flowchart TD
    F[Tip flush past MAINTENANCE_WAL_GROWTH with a driver attached] --> I{Driver inside its step's checkpoint section?}
    I -- yes --> W[Wake it; the backlog stays the driver's]
    I -- no --> P{A pass not refused as busy in the MAINTENANCE_LIVENESS_S before the flush?}
    P -- yes --> W
    P -- no: stuck outside a checkpoint --> T[Hand back: automatic checkpoint on, no-wait fold on the tip path]
    R[A reader that never ends: leaked lease, question 37] --> PIN[Every pass pinned, not busy: counts as progress, re-arms]
    PIN --> U[WAL unbounded until the lease goes or the store closes]
```

**S6 driver API (final, as ops should use it).**

```python
from vibe.cardano.ledger.state_store import StateStore

key, store = registry.allocate(lambda _rid: StateStore.open(state_dir), StateStore.close)
thread = registry.fork_linked_thread("ledgerdb-maintenance", store.run_maintenance)
# shutdown: leave the registry (with_registry) or registry.close_registry();
# to stop it without the registry: store.stop_maintenance(); thread.wait_thread()
```

* Allocate the store before forking the loop. The registry's close is order-safe either
  way, but forking first leaves a window in which a failed allocation must cancel the
  loop by hand.
* One loop per store. A second loop is harmless (the steps take turns on `_maint_lock`)
  but adds nothing.
* `stop_maintenance()` is final for that store. For a stop-and-restart, pass a `stop`
  event to `run_maintenance` instead.
* Never call `run_maintenance` or `maintain` under the store lock (`run_maintenance`
  refuses).
* Unbounded by design: a scan lease that is never released (question 37). VNODE-597
  removes long-lived reads.

Open questions (continuing from 41):

* **42. Is the sticky stop right for S6?** Nothing in S6's plan restarts the loop on the
  same store (a fresh load swaps the file under a running loop, which reconnects lazily).
  If S6 needs a restart, a `resume_maintenance()` or a per-loop `stop` event (already
  supported) covers it. *Decided (follow-up 7): keep it sticky.*
* **43. A driver parked in a hung checkpoint is live for ever.** A checkpoint call that never
  returns (an I/O hang) keeps `_maint_in_step` set, so the tip path never takes the backlog
  back. It could not fold it anyway (the hung call holds SQLite's checkpoint lock), and the
  tip's own writes would hang on the same disk. Accept, or add a separate long ceiling
  (for example 10 x the window) for a single section? *Decided (follow-up 7): accept, with
  a warning; no ceiling.*

**Elder's decisions on questions 22-24 and 39 (2026-12-24).**

| Question | Decision | Where it stands |
|---|---|---|
| 22, interning the DRep column (`drep BLOB`, about 30 bytes) like the pool ids | Not now. The pool-id measurements showed the lookups cost about as much time as they save, boundary time is the binding constraint, and the store is on disk, not in memory; revisit only if disk size becomes a problem | No code |
| 23, orphan instant stake (credentials with instant stake and no account, which mainnet has and the benchmark generator does not) | Add a realistic share of them to the generator at the next store benchmark run (A8); a measurement fix, not a code change | Open, owned by the benchmark lane |
| 24, `FrozenMap` / `FrozenSet` streams holding one read transaction per stream | Page frozen-snapshot reads by key only when a real long-reading consumer exists: M7.4.14, M7.4.16 or VNODE-597 | No code here |
| 39, an asynchronous exception landing just after a `with self._lock:` | Accepted and recorded for #208 (above); the registry-wide fix is VNODE-641 (M7.8.16b) | Superseded: the registry's mask (VNODE-641) and the store's locks on it (VNODE-660), question 39 above |

**Follow-up 6: pool ids in `active` only, and Elder's decisions on the open questions**
(2026-12-23). Elder Millenial decided PR #208's open questions on 2026-12-23:

| Question | Decision | Where it stands |
|---|---|---|
| 20, the 5 s boundary target | Option (d): accept the boundary pause for now | No code. Spreading the boundary's work across the epoch, as Haskell's pulsers do, is revisited inside M7.4.15 (RUPD) and M7.4.16 (the DRep pulser), not here |
| 21 and 25, pool ids | Keep the small-int ids only in the `active` stake snapshot tables; the pulser's accounts copy goes back to pool key hashes | Built in this follow-up |
| 29, tip flushes overlapping the step | Accepted | Unchanged |
| 33, `close()` waiting for a running copy | Accepted | Unchanged |
| 34, S6's wiring of `run_maintenance` | #208 may merge before S6 wires it | Unchanged |
| 35 and 36, the WAL bound | Keep 256 MiB, liveness-style | Already so since follow-up 5: `MAINTENANCE_WAL_GROWTH = 256 << 20` and `MAINTENANCE_LIVENESS_S = 10.0` (`store.py`), a liveness test as described above |
| 26, 27 and 37 | Tracked in this lane, not blockers | Open, owned by S4 |

*Which tables keep ids.* "Active only", as question 25 put it, means the pool column of
every `stake` group's `active` table: the mark when SNAP builds it, and so set and go, which
are earlier marks' groups (rotation renames nothing), plus the `active` tables a decoded
snapshot streams into. The `stake` group's `pools` table was always keyed by the pool key
hash. The `drep_pulser` group's `accounts` copy now stores the 28-byte hash, copied as the
account table stores it (`t.balance, t.pool, t.drep`, with no `LEFT JOIN pool_ids`), and
reads it back as a `KeyHash` without the dictionary. The read-side fixes of the follow-up 2
review (an id is read only through its own file generation; a rollback replaces the name
cache, never empties it) stay where the ids are. The store schema goes to 4: a schema-3
file's pulser groups hold ids that the new reader would misread, so it is refused rather
than reinterpreted.

*Fidelity, again* (failing test first, 2e4abf87; the change in 94d2a87e):

* `test_snapshot_tables_store_registered_pools_as_small_ids`: the pulser copy assigns no
  pool id, its pool column holds only 28-byte blobs or `NULL` (pools both inside and
  outside the dictionary), its reads never call `pool_name`, and it equals the reference's
  `dpAccounts` projection. The mark's `active` still holds ids, and hashes for pools the
  dictionary lacks.
* `test_pool_ids_and_pulser_follow_the_reference_through_pool_churn`, now on both 11.2.4
  devnet states (the V2 snapshot and `apply_tx`'s start state) with seeds 41 and 42: pools
  registered and retired between boundaries, accounts pointed at unregistered pools,
  rollbacks across boundaries and a restart. Every version's snapshots encode
  byte-identically to the in-memory reference, pool-keyed maps and key order included. Every
  pulser copy equals the reference's `dpAccounts` projection, `dpInstantStake` and
  `dpDRepState` (Governance.hs:500-507), with the accounts and instant-stake keys in
  Haskell's `Ord`. No pulser copy holds an id, and every mark's `active` does.
* The SIGKILL mode `pool-ids-pulser` is gone, because the pulser assigns no ids;
  `pulser-accounts` still kills the process after the hash-keyed copy. All goldens and
  both devnet states stay byte-identical.

*Numbers* (non-decisive; `benchmarks/state_store/results/linux_boundary_fu6.json`, from
`boundary_review.py run`). Before is d3fa2bd3 (follow-up 5 with its review), after is
94d2a87e. The setup: a fresh Linux container (6 GB cgroup, no swap) and a fresh copy of the
components per run, two boundaries per run, cold and warm, the two trees interleaved. Other
test suites ran during the series: host load was 26-41 and container load 17-21, recorded
per row.

| | 1.3M before → after | 2.6M before → after |
|---|---|---|
| DRep pulser copies, cold / warm | 3.03-5.40 / 3.16-3.39 → 3.26-3.47 / 2.60-2.67 s | 5.01-5.30 / 5.91-6.71 → 4.94-4.99 / 5.40-5.60 s |
| Their CPU time, cold / warm | 2.77-4.34 / 2.87-2.95 → 2.84-3.12 / 2.38-2.44 s | 4.54-4.76 / 5.24-5.64 → 4.25-4.26 / 4.66-4.70 s |
| Whole boundary, cold / warm | 8.21-10.92 / 7.00-7.41 → 7.92-8.49 / 6.12-6.96 s | 12.76-15.22 / 12.56-15.11 → 12.08-12.33 / 12.15-12.91 s |
| SNAP (unchanged code), cold / warm | 5.14-5.48 / 3.81-3.97 → 4.63-4.96 / 3.48-4.26 s | 7.40-10.15 / 6.54-8.32 → 7.07-7.28 / 6.66-7.21 s |
| Peak WAL during the pulser copies | 189 → 223 MiB | 376 → 445 MiB |
| Peak `memory.current` (page cache incl.), cold / warm | 1,041-1,044 / 1,043-1,293 → 1,107-1,110 / 1,115-1,401 MiB | 1,793-1,795 / 1,805-2,237 → 1,934-1,938 / 1,946-2,370 MiB |
| Peak `RssAnon` | 286-288 → 286-288 MiB | 286-288 → 286-288 MiB |
| `memory.current` right after the boundary | 259-281 → 255-284 MiB | 252-281 → 252-281 MiB |
| Store file after the first boundary | 562 → 595 MiB | 1,119 → 1,187 MiB |

The hash-keyed copy takes less CPU in three of the four cases (by the two runs'
midpoints 17% at 1.3M warm, 9% at 2.6M cold and 14% at 2.6M warm; at 1.3M cold the ranges
overlap), as the review's statement A/B predicted (narrow with hashes 0.83-0.85 s against
1.24-1.30 s with ids at 2.6M). It writes about 18% more WAL and 6% more store file, and the
boundary's page-cache peak is 60-140 MiB higher. Both are reclaimed by the boundary's page
drop: anon and `memory.current` after the boundary are unchanged. The whole boundary's
wall-clock ranges overlap at 1.3M cold and 2.6M warm; at 1.3M warm and 2.6M cold the after
runs were faster, but at host load 26-41 with two runs per cell that is not decisive. The
5 s target stays missed, as decided under question 20.

**Adversarial review of follow-up 6** (2026-12-23). No defect found. Probed: a pulser
copy built after a fresh load (its values come from the new file's account table, which
holds hashes; a copy of the replaced file raises `StaleVersionError` on a point read or
a new scan, and a scan already open fails with `sqlite3.ProgrammingError`, never mixing
files); rollbacks across the boundary and restarts (the churn test, re-run on both
devnet states with six more seeds, 1, 2, 3, 7, 99 and 1234: all pass); a pool with an id
that retires while accounts stay delegated to it, then re-registers with the same hash;
a delegation to a pool never registered. The pulser's pool column is written only by
`_copy_map` (the account table's `pool BLOB`, or `bytes(stake_pool_delegation)` from the
diff) and read only as `KeyHash(bytes)`, so no path puts an id into it. Two tests were
added for paths the churn test reaches only at random or not at all:
`test_a_retired_pools_delegators_keep_its_id_in_active_and_its_hash_in_the_pulser` (the
retired pool's delegators: id in the next mark's `active`, hash in the pulser, the same
pool read back, the id reused on re-registration, every version's `NewEpochState` CBOR
equal to the reference's, the anchor's snapshots the same after a restart) and
`test_a_schema_3_store_is_refused_not_reinterpreted`.

*Independent numbers* (non-decisive; `benchmarks/state_store/pulser_copy_statement.py`,
results in `benchmarks/state_store/results/pulser_copy_statement_fu6_review.json`). The
changed statement alone, outside a container, on one warm, mapped synthetic store per
size (3,000 pools), the two variants interleaved in shuffled order, 5 repetitions, at a
1-minute load average of 27.8-29.2:

| Accounts copy | 1.3M: hash / id join | 2.6M: hash / id join |
|---|---|---|
| Wall, median (min-max) | 0.67 (0.65-0.71) / 0.86 (0.83-0.93) s | 1.38 (1.36-1.43) / 1.82 (1.73-1.84) s |
| CPU, median | 0.62 / 0.80 s | 1.25 / 1.69 s |
| WAL of the copy | 159.3 / 132.7 MiB | 319.2 / 266.0 MiB |
| Table pages | 158.3 / 131.9 MiB | 317.3 / 264.4 MiB |

The hash-keyed copy costs 22-26% less time and CPU and writes 20% more pages, which
agrees with follow-up 6's boundary series (pulser CPU 9-17% lower over all three pulser
copies, about 18% more WAL) and the follow-up 2 review's statement A/B.

**Follow-up 7: Elder's decisions on questions 40-43** (2026-12-23). Questions 22-24 and 39
are still with Elder.

| Question | Decision | Where it stands |
|---|---|---|
| 40, the stale-driver bound grows with the flush rate | Keep the 10 s time window; no flush-count window | No behaviour change. `store.py` (at `MAINTENANCE_LIVENESS_S`) now records why |
| 41, a cancel landing in a finaliser is swallowed | Accepted | No behaviour change. The consequence is documented in `run_maintenance` and pinned by a new test |
| 42, the sticky stop | Keep it sticky, as built in the review of follow-up 5 | No behaviour change. `stop_maintenance` records why; a new test pins it |
| 43, a driver inside a hung checkpoint is live for ever | Accept, with a warning | Liveness unchanged. New: one warning per stalled section, after `MAINTENANCE_STALL_WARN_S` |

*Question 40.* A stale driver bounds the WAL at the hand-over size, plus
`MAINTENANCE_WAL_GROWTH` (256 MiB), plus 10 s of flushes. That is about one flush at one
flush per block, and possibly a hundred or more while syncing. A flush-count window (for
example 10 flushes) would bound it tighter while syncing. It was rejected because it could
judge a healthy driver stale while the driver is blocked behind one long flush: that flush
holds the store lock the step needs to finish, while the flushes queued behind it count up.

*Question 41, the consequence exactly.* The cyclic garbage collector runs finalisers on
whatever thread it collects on, the loop's included. CPython swallows an exception raised
in one ("Exception ignored in", `sys.unraisablehook`). Until m7.8.16b a registry cancel
that landed there was lost, as Elder accepted on 2026-12-23. **Superseded (m7.8.16b,
VNODE-641):** the registry now throws a swallowed throw to its target again, from a helper
thread, after the callback, as GHC never loses a `throwTo`. The loop ends with
`AsyncCancelled`: inside the grace before the registry would give up on it, or, if the
finaliser is still in a C call when the grace runs out, after the registry has abandoned
it and closed the store (the cancel arrived, so it is the thread's outcome even if the
loop returns first). Nothing is reported as ignored. What follows is the record before
m7.8.16b; the first two bullets no longer hold, the third does:

* the registry abandons the loop after `THREAD_CANCEL_GRACE_S` (1 s) and then releases the
  store (`close`);
* the loop returns at its next check, which sees the store closed. The thread ends
  normally, so `wait_thread` raises nothing. It holds no store lock and leaves no driver;
* if the finaliser was a scan lease's (`ReaderLease.__del__`) and the cancel landed before
  the release, the lease's connection is never released. It stays leased, in its read
  transaction, and pins the WAL.

`close` closes only idle connections, so that pin outlives the close. Measured in the test:
after the close a `TRUNCATE` checkpoint by another connection is refused as busy, and a
reopen of the file in the same process starts with a backlog pending. The connection
closes when the closed store object is collected, or earlier if a fresh load's swap closes
it (`_close_readers`). It never leaves a lock held. This is wider than question 41's
wording ("pinning the WAL until `close`"), which the decision accepted; whether `close`
should also close leased connections was question 44 in PR #208; Elder rolled it into
VNODE-597, whose pinned, paged reads replace the long-held leases (2026-12-24).

*Question 42, why sticky.* S6 never restarts a loop on the same store: the LedgerDB stops
it only to shut down. A loop that must be replaced takes its own `stop` event, which the
sticky stop leaves free. A stop that a starting loop cleared would bring back the race the
review of follow-up 5 fixed (a loop forked just before the call must still see it).

*Question 43, the warning.* A step inside its checkpoint section stays live however long
the call runs, so a call that never returns (an I/O hang) keeps the backlog with its
driver. No ceiling takes it away: the hung call holds SQLite's checkpoint lock, so nothing
could fold around it, and the tip's own writes would wait on the same disk.

* `MAINTENANCE_STALL_WARN_S = 10 * MAINTENANCE_LIVENESS_S` (100 s).
* `_maint_marks` is a progress mark, bumped when a step enters its checkpoint section and
  after each pass that was not refused as busy (`_note_progress`). A counter bump is not a
  point an asynchronous exception can land at, so the injection sweep's points are
  unchanged (108 on the fold path, before and after). A first version timed the section
  with a `time.monotonic()` call at its entry, which added one (2e03ef3c; replaced in
  6789606c).
* The stall watch (`_watch_for_stalls`) is a daemon thread of the store, started at its
  first hand-over. It ends within one slice of the store's close, or when the store is
  collected. Every slice (a tenth of the ceiling, at most 1 s) it reads `_maint_in_step` and
  `_maint_marks` without a lock. It times a stall from the slice that first saw the current
  mark, so a stall is never overstated, and the warning comes at most two slices after the
  stall passes the ceiling (one to see the mark, one to see it past the ceiling: 1 s each
  at the default ceiling, plus any scheduling delay). Past the ceiling it logs one warning
  (`logging.getLogger("vibe.cardano.ledger.state_store.store")`, the package's
  convention) for that mark. A section that progresses and then stalls again warns again.
* It never runs on the tip path and takes no lock; the hung thread could not run it. It
  writes nothing that `_tip_fold` reads.
* A single pass that takes longer than the ceiling and then returns is indistinguishable
  from a hang while it runs, so it warns once too. At 100 s that is far beyond the passes
  measured (0.3-2.0 s; 5.9 s at most in follow-up 4's slowed runs).

```mermaid
flowchart LR
    S["step enters its checkpoint section: _maint_marks += 1, _maint_in_step = thread"] --> P{"a pass returns, not busy?"}
    P -- yes --> N["_note_progress: _maint_progress_at = now, _maint_marks += 1"] --> P
    P -- "no: the call hangs" --> W["stall watch, every slice: in a section, and the same mark for over MAINTENANCE_STALL_WARN_S?"]
    W -- "yes, first time for this mark" --> L["one warning; nothing else changes"]
    W -- no --> W
    T["tip flush past the bound (_tip_fold)"] --> D{"_maint_in_step set?"}
    D -- yes --> K["live: wake the driver, keep the backlog"]
```

Tests (failing first, 09b51270; the change in 2e03ef3c):

* `test_a_hung_checkpoint_section_warns_once_per_stall_after_the_ceiling`: the driver's
  pass blocks (ceiling patched to 0.6 s). No warning at half the ceiling, exactly one
  after it however long the stall lasts, its reported stall at least the ceiling, the
  driver still in its section with the backlog. A second, separate stall gives exactly one
  more.
* `test_a_long_but_progressing_checkpoint_section_never_warns`: sections of eight 0.2 s
  passes (longer than the 0.6 s ceiling), each pass progress, give none.
* `test_the_stall_warning_never_changes_a_liveness_decision[on|off]`: the same hung section
  with the warning reached or not. Every input `_tip_fold` reads is the same before and after
  the warning, and three reward-sized plus tip flushes past the bound decide the same in
  both runs: backlog kept, no tip fold, bound not tripped, checkpoint off, driver woken.
  Three mutations of the warning path were each caught by the `on` run: clearing
  `_maint_in_step`, tripping `_maint_overflow`, or resetting `_maint_progress_at`. Setting
  the wake was not caught, and is not a decision.
* `test_the_stop_stays_sticky_and_a_restart_takes_per_loop_stop_events` (question 42): two
  loops in turn on one store, each stopped by its own event and each folding a backlog;
  then `stop_maintenance()` is final, a later loop returns at once with or without a fresh
  event, and the tip path folds again.
* `test_a_cancel_swallowed_by_a_lease_finaliser_ends_the_loop_at_close` (question 41): the
  consequence above, through the real registry; since m7.8.16b, with the finaliser inside
  and past the grace, the loop ends cancelled and the WAL pin is unchanged.
* The injection sweep's runaway budget went from 120 s to 600 s. In the first round of
  the three loaded runs (host load about 90) the re-arm sweep ran out of it at k = 248,
  past its last point, with every point's checks passed. Interleaved and run alone at
  host load 38-67, the sweep took the same time before and after this change
  (28.1-54.0 s before, 28.4-49.5 s after).
* CI: `tests.yml` runs every test with `--timeout=60`. On the runner the re-arm sweep has
  overrun it since 1c80175c (follow-up 6's merge of `origin/main`, before this follow-up).
  The timeout's exception, raised inside the sweep, then failed later tests on the same
  worker: a `ROLLBACK` with no transaction, a SIGKILL child that was not killed, and the
  stale-driver test. The sweep now carries `@pytest.mark.timeout(600)`, as
  `test_chaindb_sigkill.py` does; the workflow is unchanged.
* CI at 86219f51 then passed the sweep and failed only
  `test_sigkill_at_each_phase_of_the_loop_leaves_the_last_commit[drop]` ("not killed", as
  at 1c80175c). The child left the registry as soon as the pending flag cleared, but the
  step clears it before its `fold` and `drop` kill points, so the registry's cancel could
  end the loop first. With the page drop slowed by 0.3 s the old child fails every time
  and the fixed one passes: for those two points it now waits up to 5 s for the kill.
* After 6789606c, three more loaded rounds (host load 50-68, run with CI's `--timeout=60`)
  passed: 31/31 in this branch's two files, and 3/3 in #244's `test_state_store_driver.py`
  each time.

**Adversarial review of follow-up 7** (2026-12-23). One defect found and fixed; the rest
held. Questions 22-24 and 39 are untouched.

* *Defect: a stall watch that cannot start failed a hand-over.* The watch was started
  inside `_begin_maintenance`, on the writer (a boundary release, the open's fold of a
  crash-left WAL). `Thread.start` raises `RuntimeError` when the process cannot create a
  thread, so that error left a committed boundary's `bulk_section` as a failure: a
  diagnostics thread changed a commit path's outcome. `_start_stall_watch` now logs the
  failure once, keeps the thread object so no later hand-over retries, and the store runs
  without a watch, liveness unchanged
  (`test_a_stall_watch_that_cannot_start_never_fails_a_hand_over`, failing first).
* *Docs corrected.* The warning comes at most two slices after the stall passes the
  ceiling (one to see the mark, one to see it past the ceiling), not one.
* *Held: the warning.* Two stalls inside one checkpoint section (a pass hangs, returns,
  and the next pass of the same section hangs) warn twice, never three times
  (`test_a_section_that_progresses_then_stalls_again_warns_again`). A stall that ends just
  at the ceiling can still warn; the section had then made no progress for at least the
  ceiling, so the warning is true. The watch reads two attributes without a lock and the
  marks only grow, so a torn read only delays or restarts its timing. Nothing per flush:
  the tip path adds one attribute check per hand-over, and the thread start once per store.
* *Held: the decision.* `_tip_fold` is unchanged since follow-up 6. Five mutations were
  each caught by the follow-up's tests: the decision without its in-section clause, the
  watch moving `_maint_progress_at`, a warning on every slice, `_note_progress` without
  its mark, and a warning at a third of the ceiling.
* *Held: the sticky stop on every path.* Before the fork
  (`test_a_stop_that_races_the_fork_still_stops_the_loop`), between steps and then a new
  loop (`test_the_stop_stays_sticky_and_a_restart_takes_per_loop_stop_events`), and during
  a step: the step finishes its fold, the loop returns right after it, and later loops
  return at once (`test_a_stop_during_a_step_ends_the_loop_after_it_and_stays`, new).
* *Held: #244.* Its `test_state_store_driver.py`, run from a scratch merge of its branch
  with this head (nothing committed there), passes; `run_maintenance`, `stop_maintenance`
  and `close` are unchanged.
* *CI flake fixed (test only).* `test_a_stale_driver_past_the_bound_hands_the_backlog_back`
  recorded the driver's last pass and then built the 30,000 reward rows before its flush.
  On the loaded CI runner the build outlasted the test's 0.5 s window, so the flush found
  the driver stale and folded the backlog (CI at d5e81e1b). With the row builder slowed
  by 25 us per row the old test fails the same way; the rows are now built before the
  pass, so only the flush's start is judged, as the test intends.

### Epoch boundary rules: SNAP, POOLREAP and `nesPd` (m7.4.13)

The first STS rules ported onto `vibe.cardano.ledger.small_steps`, one module per Haskell
rule (closing EPOCH-04, EPOCH-12 and EPOCH-13). Line numbers are at cardano-ledger
8af7a3a9.

| Haskell | vibe | Notes |
|---|---|---|
| `Shelley.Rules.Snap.snapTransition` (`Snap.hs:75-104`) | `eras.shelley.rules.snap.snap_transition`, `SNAP` | New mark stamped with the epoch entered, size 0; `ssStakeMarkPoolDistr = calculatePoolDistr` of it; `mkSetSnapShot` of the old mark; `mkGoSnapShot` of the old set; `ssFee = utxosFees`. Emits `StakeDistEvent`. The initial rule is `emptySnapShots`. |
| `Shelley.Rules.PoolReap.poolReapTransition` (`PoolReap.hs:131-238`) | `eras.shelley.rules.pool_reap.pool_reap_transition`, `POOLREAP` | Future parameters merged into `psStakePools` with `mkStakePoolState` (deposit and delegators kept), future-only parameters dropped; dangling VRF key hashes (from the pre-promotion state) removed; refunds summed per account (`fromListWith (<>)`), registered accounts credited with one `with_delta`, the rest to the treasury; delegations to the retired pools cleared (`removeStakePoolDelegations`, `Account.hs:368-379`); each retired pool's VRF count decremented (`removeVRFKeyHashOccurrence`, `CertState.hs:513-519`). Emits `RetiredPools`. The two `PostCondition`s (pot equals obligation; account count unchanged) run under `ASSERTIONS_ALL`. |
| `SnapShots.hs:128-139, 217-258, 496-521, 578-667` | `core.state.snapshots` | `sumStakePerPool`, `mkStakePoolSnapShot`, `mkSetSnapShot`, `mkGoSnapShot`, `emptySnapShot(s)`, `resetStakePoolsSnapShot`, `snapShotFromInstantStake`, `calculatePoolStake` (Word64 sums), `calculatePoolDistr` (the `numDelegators > 0` guard; `IndividualPoolStake` with the snapshot's `Rational` ratio over `ssTotalActiveStake`). |
| `LeiosCommittee.selectLeiosCommittee` (`LeiosCommittee.hs:58-94`) | `core.state.leios_committee.select_leios_committee` | Size 0 only (`:67`). |
| Conway `NewEpoch.hs:178-188` | `eras.conway.rules.new_epoch.new_epoch_pool_distr`, `new_epoch_boundary_state` | `nesPd = ssStakeMarkPoolDistr (esSnapshots es0)` and the result record. The rest of NEWEPOCH is m7.4.23a's (rows below). |
| Conway `NewEpoch.hs:133-188` (`newEpochTransition`), the `STS` instance `:89-131` | `eras.conway.rules.new_epoch.new_epoch_transition`, `NEWEPOCH` | m7.4.23a. `eNo /= succ eL` (`:161`): one `pulseDRepPulsingState`, then `predictFuturePParams` (`:162-166`). Otherwise `nesRu`: `SNothing` gives `es0`, `Complete` gives `update_rewards`, `Pulsing` runs `completeRupd` first (M7.4.15b) then `update_rewards` (`:168-174`); then EPOCH (`:175`) and the result record. An undecoded or store-held gov state is typed first (`typed_conway_gov_state`, M7.4.3). `initialRules` (`:119-129`) not ported. |
| Conway `NewEpoch.hs:198-212` (`updateRewards`) | `eras.conway.rules.new_epoch.update_rewards` | m7.4.23a. `fst (applyRUpdFiltered ru es)`; the `assert` (compiled out of release builds) and the reward events are not state. |
| Shelley `IncrementalStake.hs:95-128` (`applyRUpdFiltered`), `:130-143` (`FilteredRewards`), `:154-169` (`filterAllRewards'`) | `eras.shelley.incremental_stake.apply_r_upd_filtered`, `FilteredRewards`, `filter_all_rewards` | m7.4.23a. Treasury `+ deltaT + frTotalUnregistered`, reserves `+ deltaR`, fees `+ deltaF` (`Integer` `Coin`s), registered balances `+ aggregateCompactRewards` (`Word64`, one `with_delta`), `esNonMyopic` replaced; the protocol version from the previous pparams of any era (`ppProtocolVersionL`, `Core/PParams.hs:495-497`). |
| Conway `Epoch.hs:248-376` (`epochTransition`), the `STS` instance `:146-181`, events `:112-126`, `Embed` `:378-421` | `eras.conway.rules.epoch.epoch_transition`, `epoch_transition_rule`, `EPOCH`, `SnapEvent`, `PoolReapEvent`, `GovInfoEvent`, `EpochBoundaryRatifyState` | m7.4.23a. Haskell's step order; `mkConwayCertState` (`Conway/State/CertState.hs:86-89`) is `ConwayCertState(v, p, d)`. HARDFORK (`:371-375`) runs at Haskell's place, after the rotation and before `setFreshDRepPulsingState`, when the new `cur` and `prev` versions differ (m7.4.23b; `HardForkEvent`). Store-backed accounts: one `bulk_section`. |
| Conway `HardFork.hs:66-118` (`hardforkTransition`, `updateDRepDelegations`, `oldPopulateVRFKeyHashes`), the `STS` instance `:53-64`, `ConwayHardForkEvent` `:47-49` | `eras.conway.rules.hard_fork.hardfork_transition`, `HARDFORK`, `update_drep_delegations`, `old_populate_vrf_key_hashes`, `ConwayHardForkEvent` | m7.4.23b. Selected by `eras.conway.era.hard_fork_state_update` (major 10, 11, else `id`). The DRep sets rebuilt from the accounts, a delegation to an unregistered DRep cleared; store-backed sets updated as deltas. The VRF counts added on top of the existing ones, future parameters counted even when equal (bug-compatible). |
| `CertState.hs:501-511` (`addVRFKeyHashOccurrence`) | `core.state.cert_state.add_vrf_key_hash_occurrence` | m7.4.23b. `Map.insertWith`, saturating at `maxBound :: Word64`. |
| Shelley `Tick.hs:244-278` (`bheadTransition`), `:158-181` (`validatingTickTransition`), the `STS` instance `:85-109`, events `:66-68`, `Embed` `:280-297` | `eras.shelley.rules.tick.TICK`, `bhead_transition`, `validating_tick_transition`, `TickNewEpochEvent`, `TickRupdEvent` | m7.4.24. Solidify, NEWEPOCH with `epochInfoEpoch` of the slot, `adoptGenesisDelegs`, then RUPD with `RupdEnv bprev es` of the *input* state. The sub-rules are class attributes (`newepoch`, Conway's NEWEPOCH by default; `rupd`), and `rupd` is the pulsing RUPD (M7.4.15b). Conway's `EraRule "TICK"` is this rule (`Conway/Era.hs:251`). |
| Shelley `Tick.hs:111-139` (`adoptGenesisDelegs`), `:141-156` (`solidifyNextEpochPParams`) | `eras.shelley.rules.tick.adopt_genesis_delegs`, `solidify_next_epoch_pparams` | m7.4.24. Due means `s <= slot`; the latest slot per genesis key wins; `Map.union` keeps the old pairs of other keys. `solidifyFuturePParams` at `slot >= slotOfNoReturn`; `No`/`Definite` are fixed points. |
| Shelley `Rupd.hs:65-152` (`RupdEnv`, `RupdEvent`, `determineRewardTiming`, `rupdTransition`) | `eras.shelley.rules.rupd.RUPD`, `rupd_transition`, `determine_reward_timing` (re-exported by `rules.tick`) | m7.4.24 then m7.4.15b: too early (`s <= first + 4k/f`) gives `SNothing` whatever was there; a `Complete` update is kept; otherwise `startStep`, `pulseStep` or `completeStep` (`eras.shelley.pulsing_reward`, section "The reward pulser" below). |
| `Slot.hs:63-64` (`*-`), `:102-114` (`getTheSlotOfNoReturn`) | `core.slot.slot_minus_duration`, `get_the_slot_of_no_return` | m7.4.24. `epochInfoFirst (succ e) *- 2 * stabilityWindow`, saturating at 0; through `Globals.epoch_info` only. |
| Conway `Tickf.hs:20-66` (`TICKF`) | `eras.conway.rules.tickf.TICKF`, `tickf_transition` | m7.4.24. Solidify; at `succ nesEL` only `nesPd = ssStakeMarkPoolDistr` and `cur = nextEpochPParams`, `prev = cur`, `future = NoPParamsUpdate`; `nesEL` unchanged. |
| `API/Forecast.hs:84-95` (`futureForecast`), `API/Validation.hs:55-86, 186-193` (`applyTick`, `applyTickNoEvents`) | `eras.shelley.api.forecast.future_forecast`, `eras.shelley.api.validation.apply_tick`, `apply_tick_no_events` | m7.4.24. `applySTS @TICKF` then `mkForecast`; TICK under `globalAssertionPolicy`, `ValidateNone` and the caller's event policy. `Globals.epoch_info` is typed as the `EpochInfo` protocol (`BaseTypes.hs:768-801`). |
| Conway `Epoch.hs:183-197` (`returnProposalDeposits`) | `eras.conway.rules.epoch.return_proposal_deposits` | m7.4.23a. `foldr'` in descending `GovActionId` order; a registered return account gets the deposit (`Word64`), otherwise it is unclaimed. |
| Conway `Epoch.hs:201-205` (`updateNumDormantEpochs`) | `eras.conway.rules.epoch.update_num_dormant_epochs` | m7.4.23a. `succ` unless some proposal left has `e <= gasExpiresAfter`. |
| Conway `Epoch.hs:213-246` (`applyEnactedWithdrawals`) | `eras.conway.rules.epoch.apply_enacted_withdrawals` | m7.4.23a. Registered credentials only; treasury minus their `Word64` sum; the enact state's withdrawals cleared and treasury 0. |
| Conway `Epoch.hs:423-427` (`updateCommitteeState`) | `eras.conway.rules.epoch.update_committee_state` | m7.4.23a. `Map.intersection` with the members, expired ones kept; no committee wipes every hot key. |
| Conway `Governance.hs:300-327` (`predictFuturePParams`) | `eras.conway.governance.state.predict_future_pparams` | m7.4.23a. `No`/`Definite` kept; otherwise a lazy `PotentialPParamsUpdate` whose thunk is `newFuturePParams` over `extractDRepPulsingState`. Also applied by `set_fresh_drep_pulsing_state` (`:496-497`). |
| Conway `Governance.hs:409-424` (`instance EraGov ConwayEra`) | `ConwayGovState.cur_pparams`, `prev_pparams`, `future_pparams`, `obligation_gov_state` | m7.4.23a. The three lenses (`:412-416`) and the proposal deposits as `oblProposal` (`:418-424`). |
| `State/Governance.hs:90-102` (`PotentialPParamsUpdate`, the lazy field) | `core.state.governance.PotentialPParamsUpdate` (`lazy`, `pparams`, `is_evaluated`) | m7.4.23a. A memoised thunk, forced by `solidify_future_pparams` (`:135-140`) and the encoder (`:150-155`); an erroring thunk raises on every read; `==` forces; unhashable. |
| Conway `Ratify.hs:309-361` (`ratifyTransition`), base case `:361` | `eras.conway.rules.ratify.ratify_transition` | m7.4.23a: the empty signal (`ensTreasury = Coin 0`); m7.4.17: the whole rule over proposals, with ENACT (13 ratify vectors byte for byte). |

```python
# vibe.cardano.ledger.core.state.snapshots
def calculate_pool_distr(snap_shot: SnapShot) -> PoolDistr: ...
# vibe.cardano.ledger.eras.conway.rules.new_epoch
def new_epoch_pool_distr(es0: EpochState) -> PoolDistr: ...
def new_epoch_boundary_state(
    nes: NewEpochState, e_no: int, es0: EpochState, es2: EpochState
) -> NewEpochState: ...
```

**One snapshot function, two backings.** `snap_shot_from_instant_stake` builds the
snapshot in memory, or, when the accounts map is a `StateStore`'s, hands it to the store
(`state_store.snapshots.snap_shot_from_instant_stake`), which aggregates in SQL into a
frozen group. Both give the same value at every oracle boundary (the store variant of
the conformance test). The store's tables and API are unchanged.

**Order.** EPOCH runs SNAP before POOLREAP (`Conway/Rules/Epoch.hs:289-294`), so the mark
taken at a boundary still holds a pool that retires there, with its old parameters if it
re-registered, and without the deposit refund. A reaped pool stays in `nesPd` for one
more epoch, and in the go snapshot for two more. The Imp `SnapSpec` checks the same.

**Wiring.** When this module merged, the live path called only `calculatePoolDistr` and
`mkStakePoolSnapShot`, from the kernel's snapshot ring (`node/kernel.py`,
`consensus/snap.py`, `snap.mark_pool_distr`). Since the M7.6.9d ChainDB cutover SNAP and
POOLREAP run live inside TICK, NEWEPOCH and EPOCH on every block ChainSel applies (the
Shelley ledger glue, M7.4.25, and the HFC ledger, M7.3.13), and the leader check reads the
forecast's `plvPoolDistr`; `node/kernel.py` went with the cutover. The legacy
`consensus/epoch_boundary.py` kept only `StakeSnapshot` for that ring after this module
deleted its boundary processing and tests; M7.4.26 deleted it with `consensus/snap.py` and
the ring's test (`test_snap_rotation.py`).

**Verification.**

* Unit and STS tests: `packages/vibe-cardano/tests/ledger/eras/shelley/` (`test_snap.py`,
  `test_pool_reap.py`), including a seeded Hypothesis property of the pool distribution
  with Word64 wrap-around.
* Haskell's own tests, transcribed: the SNAP and POOLREAP steps of the Shelley
  `PoolLifetime` example (`test_pool_lifetime_example.py`) and the Conway Imp
  `SnapSpec` reaped-pool cases (`tests/ledger/eras/conway/test_snap_spec_imp.py`).
* Genesis: `resetStakeDistribution` gives Haskell's `nesPd` and mark on all 17 succeeding
  genesis cases, including a per-pool Word64 wrap (`test_genesis_payload_goldens.py`).
* Oracle: five devnet epoch boundaries ticked by the 11.2.4 ledger oracle, three in a row on one
  chain forged by `db-synthesizer` from the devnet's `conway` profile
  (`infra/devnet/scripts/epoch_boundary_chain.py`,
  `python -m vibe.tools.oracle.epoch_boundary_vectors`). Snapshots, `nesPd`, the pool
  state, the deposit pot, the pots and the accounts are equal in value and in bytes
  (`tests/conformance/test_epoch_boundary_matches_haskell.py`). Each pre-boundary state is
  taken before its epoch's reward-update window. `applyRUpdFiltered` is ported in
  M7.4.23a; the boundaries with a reward update computed by Haskell's own pulser are
  M7.4.15b's `rupd` vectors (section "The reward pulser" below).
* Oracle, edited states: the devnet chains have no transactions, so at their boundaries
  POOLREAP changes nothing and every pool has one delegator. Four more cases edit the
  first boundary's pre-state inside its snapshot file
  (`vibe.tools.oracle.epoch_boundary_mutations`) and let the 11.2.4 ledger tick it:
  `reap` (three retirements, one through promoted parameters, two refunds into one
  account, one deposit into the treasury, a dangling VRF key hash), `promote`
  (re-registrations, an orphan future registration), `zero` (a pool without delegators
  and one whose delegator has no stake, in the ledger and in the old mark) and `wrap`
  (two 2^63 deposits, so the deposit pot drops by their `Word64` sum, 0). The `wrap`
  case found a real disagreement: vibe subtracted the unbounded sum; it now wraps as
  `fromCompact (unclaimed <> refunded)` does (PoolReap.hs:219).

**Wave F decisions (Elder, 2026-12-24).** M7.4.13, M7.4.14 and M7.4.16a, each at the lane's pick.

| Question | Decision |
|---|---|
| Is M7.4.13's evidence (11.2.4 ledger-oracle ticks of `db-synthesizer` chains and edited states, not `GetStakeDistribution2` on a live devnet) enough? | Yes, for the module. The live LSQ comparison belongs with the LSQ codec modules. |
| EPOCH-12 | Split. The ledger half (`calculatePoolDistr`, `nesPd`) closes here. The live sigma half, while consensus still reads `consensus/snap.py`, closes with M7.3.11b. (`consensus/snap.py` itself was deleted by M7.4.26.) |
| EPOCH-21 | Credited in part: this module deletes the dead boundary code in `consensus/epoch_boundary.py`. It closes when M7.4.26 deletes `StakeSnapshot`. *Closed in M7.4.26:* `consensus/epoch_boundary.py` (`StakeSnapshot`), `consensus/snap.py`, `ledger/shelley_delegation.py`, `ledger/delegation.py` and `ledger/stake_credential.py` are deleted, so one module per Haskell rule is left (SNAP, POOLREAP, DELEG, POOL). |
| Leios committee selection with a non-zero size (Dijkstra only, BLS proof-of-possession) | Rolled into the 11.3 watch-list card (VNODE-598), for the Dijkstra planning pass. |
| M7.4.14's pledge-influence term (a0 > 0), which has no Haskell-computed check yet | M7.4.15b's end-to-end balances have `a0 = 0` (the devnet's); waits for a reward update with `a0 > 0` and a pledge through the oracle (an edited pre-state or a preview epoch); no new oracle op. *Done for M7.4.14 in its verification (wave V):* preview epoch 1037, read from the `Pulsing` `nesRu` that Haskell 11.2.4 wrote into preview snapshot A (`a0 = 0.3`, 517 pools, most with pledges): every block producer's `PoolRewardInfo` equals Haskell's byte for byte (120 pools), the other 397 are `Left sigma`, the leader rewards equal `rewLeaders`, and both the pledge and `a0` move Haskell's pots (`test_reward_info_preview.py`, gated on `VIBE_PREVIEW_SNAPSHOT_A`); the 51,700 likelihood weights equal Haskell's bit for bit where the C library is glibc (`vectors/ledger/reward_info/preview-1038-likelihoods.json`, committed; ledger gaps, the pool-ranking likelihoods entry). `startStep` on the same state is M7.4.15's row. |
| PoolRank query-side ranking for `GetNonMyopicMemberRewards` | Rolled into M7.4.20 (VNODE-572). |
| The three functions in `ledger/api/state_query.py` (`_OWNER = "m7.4.20-api-state-query"`) | Kept unchanged as M7.4.20's contract; M7.4.20 (VNODE-572) replaces or verifies them. |
| `predictFuturePParams` (Conway `Governance.hs`), not ported in M7.4.16a | Moved to M7.4.23a (VNODE-688) with Elder's approval (2026-12-25), since NEWEPOCH calls it (NewEpoch.hs:166); first held for M7.4.24 (VNODE-581). *Done in M7.4.23a:* `predict_future_pparams`, lazy as in Haskell (`PotentialPParamsUpdate.lazy`), called by NEWEPOCH outside the boundary and by `set_fresh_drep_pulsing_state`. |
| The M7.4.17 stubs `default_stake_pool_vote` and `get_ratify_state` | Kept in M7.4.16a. *Done in M7.4.16b:* both were already the Haskell functions (Governance.hs:297-298, 564-581), checked again at the pins; the stub that was left, the pulser's default `dp_ratify = ratify_unavailable`, is gone (VNODE-662). |
| M7.4.16's split | M7.4.16a here; M7.4.16b (RATIFY inside `finishDRepPulser`, the `RatifyState` half of `DRComplete`, needs M7.4.17) is its own part card, VNODE-662. |
| Haskell's #5014 Imp specs (SPO voting stake lags DRep voting stake) | Added to M7.4.23's acceptance. *In part in M7.4.23a:* the reaped-pool case (`SnapSpec.hs:200-204`) is transcribed and passes; the cases built on an active, expired or enacted proposal (`:168-181`, `:188-198`, `:206-211`, `:213-220`) need RATIFY over proposals and wait on M7.4.17. |
| A deposit pot above 2^64 | A one-line note in gap entry 106. |
| Stale references to the deleted ppm-tolerance NES test in 4 legacy files | Cleaned in the S4 wave with M7.4.20 and M7.4.10: `stake_credential.py` now cites Conway's `StakeRefBase`-only instant stake for pointer addresses (the file itself was deleted by M7.4.26), the replay test and benchmark no longer name the deleted test, and `vnode-416-phase-2b.md` already recorded the deletion. `ledger_state.py`'s docstring no longer calls its annotation-only names "not on main yet": they are on main, and stay unimported because they are not contract modules (`Coin` and `BlocksMade`, which are, are imported for type checking). |
| A store-loaded `StoredPulserGovState` cannot feed `fresh_drep_pulser` | Done in M7.4.3 (wave X): the store-held form's typed view feeds EPOCH and its fresh pulser; TICK across every frozen tick, epoch-boundary and hard-fork case gives Haskell's post-state byte for byte on a store-loaded state (`test_stored_gov_state_view.py`). |

### The reward update in the state: `nesRu` codecs (m7.4.15a)

The data types of `Cardano.Ledger.Shelley.RewardUpdate` and their CBOR, so that `nesRu`
is a typed value read and written at the era's version (VNODE-678; the first part of
M7.4.15). Line numbers are at cardano-ledger 8af7a3a9,
`eras/shelley/impl/src/Cardano/Ledger/Shelley/RewardUpdate.hs`.

| Haskell | vibe (`ledger.eras.shelley.reward_update`) | Encoding |
|---|---|---|
| `RewardAns` (:89-102) | `RewardAns`, `enc/dec_reward_ans` | `encodeListLen 2`, `decodeRecordNamed`: the accumulated `Map Credential Reward` and the last pulse's `Map Credential (Set Reward)` |
| `RewardUpdate` (:111-142) | `RewardUpdate`, `enc/dec_reward_update` | `encodeListLen 5`; `deltaR` and `deltaF` written negated (`invert`); `NonMyopic` by `decNoShareCBOR` |
| `RewardSnapShot` (:161-203) | `RewardSnapShot`, `enc/dec_reward_snap_shot` | `Rec`/`RecD` of 8 fields; likelihoods a `VMap` of `StrictSeq Float` |
| `FreeVars` (:210-245) | `FreeVars`, `enc/dec_free_vars` | `Rec`/`RecD` of 4; `fvAddrsRew` an `encodeSet` (tag 258 from version 9) |
| `RewardPulser`'s `RSLP`, `Pulser` (:284-338) | `RewardPulser` (`Pulser`), `enc/dec_pulser` | `Rec`/`RecD` of 4: `Int` pulse size, `FreeVars`, the `VMap Credential StakeWithDelegation` still to reward, `RewardAns` |
| `PulsingRewUpdate` (:341-355) | `Pulsing` / `Complete`, `enc/dec_pulsing_rew_update` | `Sum`/`Summands`: tag 0 (3 terms), tag 1 (2 terms); another tag is `invalidKey` |
| `Set Reward` under `Ord Reward` (Rewards.hs:76-83) | `core.rewards.enc/dec_reward_set` | Two rewards of one type from one pool are one element: rejected from version 9, the later wins below |

`dec_new_epoch_state`/`enc_new_epoch_state` use them for `nesRu`
(`ledger_state_codec`). No input needs the undecoded form any more. The pulsing logic
(`startStep`, `pulseStep`, `completeStep`) is M7.4.15b (section "The reward pulser"
below); nothing on the live path builds a reward update yet.

**Verification.** `packages/vibe-cardano/tests/ledger/eras/shelley/test_reward_update_codec.py`:
the disk goldens `LedgerState_{Shelley..Conway}` (each a `Pulsing` update from
`startStep` over empty snapshots) and the 11.2.4 oracle's two ticked devnet states (a
`Pulsing` update with pools, likelihoods, leader rewards and delegators) decode into the
typed values and re-encode byte for byte; `Complete`, which no Haskell golden at the
pins holds, and the version-dependent forms are checked against bytes written out from
the Haskell encoders. `test_reward_info_devnet.py` (M7.4.14) now reads Haskell's
`PoolRewardInfo`, likelihoods and leader rewards from the typed update. The era
translation vectors are frozen from the pinned e3 image, and all eleven rows agree,
including `translate_era` of `LedgerState_Babbage` to Conway, which differed only by the
set tag before (`tests/conformance/test_era_translation_vectors.py`; the gap entry in
[ledger gaps](../../specs/gaps/ledger.md) is closed).

The adversarial review froze 41 probes through the same oracle op
(`tests/conformance/vectors/consensus/era-translation/nes_ru_probes.json`, written by
`python -m vibe.tools.oracle.nes_ru_probe_vectors`): the golden `LedgerState_Babbage`
with its `nesRu` replaced by `Complete` updates, non-empty maps and sets in either
credential order, duplicates in `Map`, `Set` and `VMap`, the amount-blind `Set Reward`,
definite and indefinite records, wrong record and sum sizes, an unknown tag, and
out-of-range `Coin` and `Int` values. Haskell accepts 23 and vibe writes the same
translated Conway state for each, which gives Haskell's own version 9 bytes of a
`Complete` update. Haskell refuses 18 and vibe refuses each at the same byte
(`tests/conformance/test_nes_ru_probe_vectors.py`). Weakening any of those decoders
(a `VMap` read as a `Map`, `RecD` read as `decodeRecordNamed` or back, the `Int` pulse
size read as an `Integer`, the `Set Reward` order) fails it; the earlier tests did not
notice those changes.

**Memory.** Decoded without a store, a `Pulsing` update holds the pulser's delegator map
in memory; credentials and pool ids share the state's interned objects. Decoded with a
store (Q38, M7.4.15b), the balance and `fvAddrsRew` go to a `rupd` group and stay there
(section "The reward pulser" below).

### The reward pulser (m7.4.15b)

The reward update's step logic on top of the m7.4.15a codecs (VNODE-692; closes
EPOCH-14 with M7.4.14 and M7.4.23). Line numbers are at cardano-ledger 8af7a3a9. The
plain-language timeline is in [how the ledger works](../../how-it-works/ledger.md#the-rewards-timeline-the-reward-pulser).

| Haskell | Python | Notes |
|---|---|---|
| `PulsingReward.hs:89-212` `startStep` | `eras.shelley.pulsing_reward.start_step` | `deltaR1 = floor (min 1 eta * rho * reserves)`, `eta = 1` from `d >= 0.8` (a zero `expectedBlocks` below it raises `ZeroDivisionError`, Haskell's "Ratio has zero denominator"); `rPot`, `deltaT1`, `_R`, `totalStake = circulation`; `mkPoolRewardInfo` per pool of the go snapshot; `collectLRs` with `Map.insertWith Set.union` and the pre-Babbage prefilter; `pulseSize = max 1 (ceiling (n %. 4k))`. The balance is the go snapshot's `ActiveStake` map itself (no copy). |
| `PulsingReward.hs:217-225` `pulseStep` | `pulse_step` | `done` gives `completeStep`; otherwise one `pulseM` and the pulse's `recentRewardAns` as the event |
| `PulsingReward.hs:229-235` `completeStep` | `complete_step` | `Complete` of `completeRupd`'s update |
| `PulsingReward.hs:242-280` `completeRupd` | `complete_rupd` | `completeM`, `rs'' = Map.unionWith Set.union` of members and leaders, `deltaR = -deltaR1 + (R - sumRewards)`, `deltaF = -fees`, `updateNonMyopic`; the event holds every reward only if the pulser never pulsed (`:266-270`) |
| `PulsingReward.hs:284-299, 304-329` `createRUpd`, `circulation`, `decayFactor`, `updateNonMyopic` | `create_rupd`, `circulation`, `DECAY_FACTOR`, `update_non_myopic` | `decayFactor = 0.9 :: Float`, a single-precision constant; unknown pools are dropped, new ones start from `mempty` |
| `RewardUpdate.hs:250-275` `rewardStakePoolMember` | `eras.shelley.reward_update.reward_stake_pool_member` | one delegator: `Map.insert` into the accumulator, `Set.singleton` into `recent` |
| `RewardUpdate.hs:300-311` `Pulsable Pulser`: `done`, `current`, `pulseM`, `completeM` | `pulser_done`, `pulser_current`, `pulser_pulse_m`, `pulser_complete_m` | `VMap.splitAt` of the balance (`FrozenMap.split_at` on the store, `AscendingBalance` in RAM, both sharing their source); `clearRecent` before the fold; an empty balance gives the pulser back unchanged (`pure p`) |
| `Rupd.hs:65-152` `RupdEnv`, `RupdEvent`, `tellRupd`, `determineRewardTiming`, `rupdTransition` | `eras.shelley.rules.rupd` | moved out of `rules/tick.py` (still re-exported); `RupdEnv` is TICK's input `nes0` (Tick.hs:260, :275) |
| Conway `NewEpoch.hs:170-173` | `eras.conway.rules.new_epoch.new_epoch_transition` | a `Pulsing` `nesRu` is completed (`completeRupd`), then `updateRewards` |

**Memory.** The pulser never holds the go snapshot's delegators. On the store, the
balance is the go snapshot's `FrozenMap` and each pulse reads its `pulseSize` rows by
key; `fvAddrsRew` is frozen into a `rupd` group by `INSERT ... SELECT` from the account
table (`state_store.snapshots.freeze_account_keys`). A `Pulsing` update decoded with a
store (a LedgerDB snapshot taken mid-epoch) streams its balance and `fvAddrsRew` into a
fresh `rupd` group (`dec_pulser_into_store`); `ledger_state_groups` keeps that group
alive while a version refers to it. The accumulated answer (`RewardAccum`) is
persistent and chunked, so a pulse appends its chunk without copying the earlier ones;
like Haskell's `Map`, it is in RAM, and so is a `Complete` update's `rs` (moving them to
the store is VNODE-699's, with the reward-balance apply; memory, not a verdict).
Measured (`tests/benchmark/test_bench_rupd_pulser.py`, `tracemalloc`: Python heap
retained while the decoded value is held, and its peak; SQLite's page cache is bounded
by the store's `cache_size` and not counted):

| Delegators | CBOR | In RAM: retained / peak | In the store: retained / peak | One pulse on the store: peak |
|---|---|---|---|---|
| 100,000 | 9.5 MiB | 34.7 / 73.1 MiB | 0.3 / 3.1 MiB | 0.7 MiB (12 delegators) |
| 400,000 | 38.1 MiB | 138.6 / 292.5 MiB | 0.3 / 3.1 MiB | 0.7 MiB (47 delegators) |

In RAM a delegator costs 364 bytes; in the store the retained memory does not grow with
the number of delegators.

**Checked.**

* Oracle, block by block: the e5 ledger oracle
  (`sha256:f75505101b61bb5812cc71b2eb3a2e532f8b89841119dee4d2adff782fbc3060`) loads the
  devnet chain's 1293 snapshot and applies each later block (`apply_block`, validating),
  freezing the `NewEpochState` after each one, plus six ticks without a block (start,
  pulse and complete in the window; from a started, a pulsed and a completed update to
  the boundary). Control: the state after the last block equals db-analyser's 1812
  snapshot, and the tip too. `python -m vibe.tools.oracle.rupd_vectors --check`: every
  vector agrees (`tests/conformance/vectors/ledger/rupd/`). Haskell starts at 1417
  (three delegators, pulse size 1), pulses at 1419, 1432 and 1451, completes at 1462 and
  pays out at 1519.
* `packages/vibe-cardano/tests/ledger/eras/shelley/test_rupd_vectors.py`: vibe's TICK on
  Haskell's state before each block, carrying vibe's own `nesRu` from block to block,
  gives Haskell's `nesRu` byte for byte after every block; after the boundary the
  accounts, the pots and `NonMyopic` equal Haskell's; Haskell's `Complete` at 1462
  re-encodes byte for byte; each tick gives Haskell's whole `NewEpochState`; a pulser
  decoded into the store pulses to Haskell's states; `start_step` on the store-loaded
  1399 state equals Haskell's 1417 update with the balance being the go snapshot's
  `FrozenMap`; and RUPD reads TICK's input state, not NEWEPOCH's (a NEWEPOCH stand-in
  that changes the blocks made and the reserves leaves the start equal to Haskell's).
* The tick vectors gained six reward-window ticks (devnet to 1401, 1450, 1499;
  `chain-e1` to 901, 950, 999, default e3 image), compared with `nesRu` byte for byte.
* `test_pulsing_reward.py`: PoolLifetime (`PoolLifetime.hs`) `rewardUpdateEx4`
  (:454-462), `rewardUpdateEx6` (:575-583) and `rewardUpdateEx8` (:684-722) from
  `makeCompletedPulser` (:316-331), exactly, `Ex8` also pulsed one delegator at a time;
  the prefilter, `pulseSize`, `eta`, `clearRecent`, the never-pulsed event, `createRUpd`,
  `updateNonMyopic`, the persistent accumulator, the shared reward account. Hand-made
  mutations (pulse size, decay factor, `deltaT1` rounding, `deltaF` sign, the prefilter,
  `eta`'s bound, `clearRecent`, the empty-balance case, the never-pulsed test, dropped
  recent rewards, no leader rewards, `insertWith` without `Set.union`) each fail a test.
  Dropping the never-pulsed union of the event is an equivalent mutant: a pulser that
  never pulsed folds every delegator in `completeM`, so its `recent` already holds them.
* Review additions (the adversarial review found these paths untested; the code was
  right): a credential with both a member and a leader reward keeps both in `rs`, and
  `deltaR2` counts only the least of them at protocol version 2 and both from 3
  (`filterRewards`); pulses take the balance in Haskell's `Ord (Credential kr)` (script
  hashes first), from memory and from the store; `reward_pparams_view` reads Alonzo's
  `d` and Babbage's `minBound`; and `freeze_account_keys` on a flushed store with a
  version diff that registers and deregisters accounts gives that version's keys, keeps
  them as the accounts move on, and its group is the anchor's once the holding state is
  flushed (`tests/ledger/test_stake_snapshot_tables.py`).
* Verification (wave V), the held `a0 > 0` row: `test_rupd_preview.py` runs `start_step`
  on preview snapshot A (db-analyser 11.2.4, slot 89,735,034, epoch 1038, `a0 = 0.3`,
  517 pools with real pledges, costs and margins), whose `nesRu` is Haskell's `Pulsing`
  part way through. `startStep`'s inputs do not change inside an epoch, so vibe's start
  must be Haskell's: the `RewardSnapShot` (`deltaR1`, `rewR`, `deltaT1`, the fee pot,
  `NonMyopic`, the leader rewards) and `FreeVars` (`fvTotalStake`, all 120
  `fvPoolRewardInfo`) equal it byte for byte, and the pulse size (6). The one input that
  moved is the account set behind `fvAddrsRew` (26 accounts registered since the start);
  with Haskell's set, 560 `pulseStep`s from vibe's start reach A's whole update, balance
  and 3,360 member rewards included, byte for byte. The likelihoods equal Haskell's
  where the C library is glibc (ledger gaps, the pool-ranking likelihoods entry; the
  test uses Haskell's elsewhere). Mutants (pulse size + 1, `eta = 1`, owners not
  excluded, the circulation + 1) each fail a test. The test is gated on
  `VIBE_PREVIEW_SNAPSHOT_A`, and checks its SHA-256 against the preview-replay meta.
* Previous against current parameters (M7.4.15b, the milestones S0/S4 held row):
  `startStep` reads `pr = es ^. prevPParamsEpochStateL` (`PulsingReward.hs:120`): `rho`
  (`:121-124`), `tau` (`:140`), `a0` and `nOpt` through `mkPoolRewardInfo pr`
  (`:144-151`, `Rewards.hs:382-384`) and the protocol version (`:180`, `:189`, `:203`). Until
  now every frozen Haskell state had equal `prevPParams` and `curPParams`, so reading the
  current ones passed every Haskell vector. Two tick mutations
  (`epoch_boundary_mutations`, `prev-pparams` and `cur-pparams`) put rho 1/5, tau 1/4,
  a0 3/10, nOpt 2 and protocol version 9.0 (the devnet has 1/10, 1/10, 0, 100, 10.0)
  into one of the two fields of `devnet-conway`'s state at 1349 (26 blocks made the
  epoch before). The e7 ledger oracle
  (`sha256:47a3d1a8243b86be85a667e4cd2ee9d50016db488ff852fb62c06473e1246b6c`) ticks
  them to 1401, where RUPD starts the pulser, and `prev-pparams` also to 1900, across the
  boundary, where EPOCH sets `prevPParams` to `curPParams` (Conway `Epoch.hs:328`).
  Haskell's own answers tell the readings apart: with the edit in `prevPParams`
  `deltaR1` doubles (1,976,883,598,132 against 988,441,799,066) and `deltaT1`, the
  pool reward info and `rewProtocolVersion` change; with it in `curPParams` the
  `Pulsing` update is the unedited state's, byte for byte. vibe's TICK gives Haskell's
  whole `NewEpochState` byte for byte on all three (`conway/test_tick_vectors.py`), and
  the mutants reading the current parameters, the whole record and `rho`, `tau`, `a0`,
  `nOpt` and the protocol version one at a time, each fail both 1401 cases (the whole
  one is pinned in the suite: `test_reading_the_current_parameters_misses_haskells_pulser`).
  Completing the update reads no parameters (`completeRupd`, `:242-280`).

**Wiring.** When this module merged nothing on the live path called RUPD, NEWEPOCH or
the pulser. Since the M7.6.9d ChainDB cutover they run live inside TICK and NEWEPOCH on
every block ChainSel applies. **Cleanup.** `apply_pending_rewards` (`ledger/shelley_delegation.py`) had no
caller and is deleted; `DelegationState.pending_rewards` was still written by the legacy
certificate path. M7.4.26 deleted both (`ledger/shelley_delegation.py`, `ledger/delegation.py`).

### Conway NEWEPOCH and EPOCH as a library (m7.4.23a)

The rest of the epoch boundary after M7.4.13: Conway's NEWEPOCH and EPOCH rules, the
reward payout and the pieces of governance they need (VNODE-688; the first part of
M7.4.23). Line numbers are at cardano-ledger 8af7a3a9; each function's Haskell
counterpart is a row of the table in the m7.4.13 section above. The plain-language
walk-through, with the step diagram, is in
[How it works: the epoch boundary](../../how-it-works/ledger.md#the-epoch-boundary).

**Ported.**

* `eras.conway.rules.new_epoch`: `new_epoch_transition` and `NEWEPOCH` (NewEpoch.hs:89-188),
  `update_rewards` (:198-212).
* `eras.shelley.incremental_stake`: `apply_r_upd_filtered`, `filter_all_rewards`,
  `FilteredRewards` (IncrementalStake.hs:95-169).
* `eras.conway.rules.epoch`: `epoch_transition` and `EPOCH` (Epoch.hs:146-181, 248-376),
  `return_proposal_deposits`, `update_num_dormant_epochs`, `apply_enacted_withdrawals`,
  `update_committee_state` and the four events.
* `eras.conway.rules.ratify.ratify_transition`: RATIFY's empty-signal base case only
  (Ratify.hs:361). EPOCH hands it to the fresh DRep pulser. (Since M7.4.17 it is the
  whole rule, and since M7.4.16b every pulser's default.)
* `eras.conway.governance.state`: `predict_future_pparams` (Governance.hs:300-327) and the
  `EraGov` properties of `ConwayGovState` (:409-424), so `next_epoch_pparams` and
  `total_obligation` take a typed Conway gov state.
* `core.state.governance.PotentialPParamsUpdate` is now a memoised thunk, as Haskell's
  lazy field is (State/Governance.hs:90-102). `set_fresh_drep_pulsing_state` now ends
  with `predict_future_pparams`, as `setFreshDRepPulsingState` does (Governance.hs:496-497).

Two choices are vibe's, none observable in the result (a third, checking for a hard
fork before SNAP, went with M7.4.23b, which runs HARDFORK at Haskell's place):
store-backed accounts run the whole rule in one `StateStore.bulk_section`; and the gov
state is read typed (NEWEPOCH first takes the typed view of an undecoded or store-held
one, M7.4.3's `typed_conway_gov_state`). Nothing on the node's live accept/reject
path calls this code before checkpoint C2.

**Checked so far.** All 123 collected tests pass:

* Unit tests: `tests/ledger/eras/conway/governance/test_predict_future_pparams.py` (13,
  including the laziness proof: a pulser whose RATIFY raises, and `predict` must not
  raise until `.pparams` is read), `conway/test_ratify_base_case.py` (4),
  `conway/test_epoch_rule.py` (50), `conway/test_new_epoch_rule.py` (18) and
  `shelley/test_apply_r_upd_filtered.py` (17), under `packages/vibe-cardano/`. They cover
  one test per helper, the step order, the non-boundary branch (`eNo` = `eL`, `eL + 2`,
  `eL + 7`, `eL - 1`), the `Pulsing` and protocol-version raises, the HARDFORK gate after a
  hard fork, `Word64` and `Integer` edges, and an unchanged pre-state.
* Oracle states: `test_epoch_rule.py` runs EPOCH on the nine frozen 11.2.4
  epoch-boundary pre-states (`tests/conformance/vectors/ledger/epoch-boundary/`), in
  memory and on the state store, with each vector's own gov state decoded typed, and
  matches Haskell's post-states: snapshots, pots, the recomputed deposit pot, accounts,
  pool state, VState and the gov state's bytes. NEWEPOCH on the same nine pre-states
  gives Haskell's whole post `NewEpochState` byte for byte. On the store, `bulk_section`
  is entered once per boundary, released after an injected raise, and not entered when
  the protocol version changes; the store tests run on the store-held gov state's typed
  view (M7.4.3, wave X).
* Haskell's Imp specs, transcribed: Conway `EpochSpec` :339-345, `DelegSpec` :473-539 and
  the boundary halves of seven Shelley `PoolSpec` cases run in Conway (9 Haskell cases in
  9 runs, `conway/test_epoch_spec_imp.py`, plus one check that the hand-written pool
  registration is not vacuous);
  Shelley `EpochSpec` "Runs basic transaction" (without its transaction) and "Crosses
  epoch boundaries" (2 cases, 8 runs, each with the real EPOCH and with a stand-in, ending
  in `passEpoch`'s ADA-preservation check, `shelley/test_epoch_spec_imp.py`); and
  `SnapSpec`, whose new #5014 reaped-pool case (:200-204) joins M7.4.13's two
  (`conway/test_snap_spec_imp.py`, 3).
* Mutations: 23 hand-made mutations of `epoch.py` and 16 of `new_epoch.py` and
  `incremental_stake.py` (filter inverted, unregistered rewards dropped, non-myopic
  merged, the current protocol version, `nesPd` from the wrong state, predict before
  pulse, and others) each fail at least one test. The adversarial reviews found one bug
  (a pre-Conway gov state raised `AttributeError` reading the previous protocol
  version; fixed with an era-generic `ppProtocolVersionL`, Core/PParams.hs:495-497) and
  a few test gaps, all closed with failing-first tests; the new HARDFORK gate test kills
  the "compare against `prev`" mutant.

**Still pending.**

* *Done 2026-12-29:* the NEWEPOCH oracle vectors beyond the nine devnet boundaries
  (`python -m vibe.tools.oracle.newepoch_vectors`, frozen by the pinned arm64 e7 oracle
  `sha256:47a3d1a8...` in `tests/conformance/vectors/ledger/newepoch/`, 36 cases). A
  donation and one reaped pool (`epoch_boundary_mutations.NEWEPOCH_MUTATIONS`); a
  `Complete` reward update (the oracle cannot tick a ticked state, so each ticked state
  is written back as a snapshot and re-loaded: RUPD starts at 901, pulses at 902 to 905
  until Haskell's `nesRu` is `Complete`, then the boundary takes NewEpoch.hs:174); the
  13 RATIFY states across their boundary into epoch 3 (the working proposals stay, so
  the dormant counter is not counted; the committee comes from the enact state) and,
  re-loaded from Haskell's own answer with the ledger tip moved to slot 1999 so the
  horizon covers epoch 4, across the next boundary (chained boundaries: the enacted
  withdrawals, the removed actions' deposits, a no-confidence motion wiping the hot
  keys, a new committee and constitution, parameter changes adopted as the definite
  update TICK solidified, the hard fork to 11.0). The withdrawal and return accounts of
  `ratify_vectors`' world are unregistered, so four cases are run again with them
  registered in Haskell's state first, and the payouts land (3,000,010 ada on `mixed`).
  Two genesis edits (`securityParam` in the copied `shelley-genesis.json`, its hash in
  `configuration.yaml`): with k = 1 the point of no return of epoch 1 is slot 880, so
  a tick to 874 runs the non-boundary branch on an unsolidified prediction and
  `predictFuturePParams` replaces it (the identity branch is all the devnet genesis
  shows), and with k = 20 a tick from epoch 1 to slot 1500 skips epoch 2 and stays in
  epoch 1. vibe's TICK gives Haskell's whole `NewEpochState` and pool distribution byte
  for byte on all 36 (`conway/test_newepoch_vectors.py`); a NEWEPOCH crossing on a
  skipped epoch and an identity prediction each fail. The whole-`NewEpochState`
  comparison on the nine frozen boundaries stays
  (`test_new_epoch_gives_haskells_whole_state`).
* The store-loaded gov state: done in M7.4.3 (VNODE-491, wave X). NEWEPOCH and TICK
  run on a state loaded into the store through the `StoredPulserGovState`'s typed view
  (`test_stored_gov_state_view.py`); the EPOCH store tests run on the view too.
* The reward-balance memory on the store (item 38 above): `apply_r_upd_filtered` adds
  every reward in one `with_delta`, faithful to Haskell, but at mainnet size that diff is
  large. A chunked or streamed apply is VNODE-699 (memory, not a verdict).
* *Done 2026-12-29:* the non-identity branch of `predictFuturePParams` against the
  oracle. On the devnet genesis TICK solidifies the prediction before NEWEPOCH runs
  (Tick.hs:149-156); the `newepoch` vectors' k = 1 genesis reaches it (above).
* A `Pulsing` `nesRu` at the boundary is completed first (`completeRupd`, M7.4.15b,
  NewEpoch.hs:170-173), then paid out by `updateRewards`. RATIFY and ENACT with proposals are M7.4.17's (ported;
  EPOCH runs them through `setFreshDRepPulsingState`), HARDFORK M7.4.23b's and TICK
  M7.4.24's (next sections).

**Verification (wave V).** Every Imp case of Conway `EpochSpec`, `SnapSpec` and
`HardForkSpec` at cardano-ledger 8af7a3a9 is now transcribed. The new ones run in the
Imp world of `test_ratify_active_voting_stake.py`, with `passEpoch` as one TICK inside the
epoch (solidify, then NEWEPOCH's `predictFuturePParams`, which `nextEpochPParams` reads
at the boundary) followed by the boundary, and with RATIFY and ENACT inside the pulsers
EPOCH builds:

* `conway/test_epoch_spec_imp_gov.py` (13): `EpochSpec` :63-84, :85-106, :108-140,
  :355-391, :402-403 (three amounts), :405-411, :412-414 with :451-486, :498-562
  (`GovInfoEvent`), and the three `disableInConformanceIt` DRep-expiry cases (:150-186,
  :189-239, :240-337), which are Haskell's behaviour where the formal spec disagrees
  (formal-ledger-specifications issues 923 and 926). The transactions' DRep-expiry
  steps run through vibe's own LEDGER helpers (`update_dormant_drep_expiries`,
  `update_voting_drep_expiries`, `compute_drep_expiry`).
* `conway/test_snap_spec_imp.py` (7): the four `SnapSpec` cases built on proposals
  (:168-181, :188-198, :206-211, :213-220) join the three that were already there.
* Mutations of `epoch.py` (made in a scratch script, not committed), each failing at
  least one of these tests: unclaimed deposits for every removed proposal, the current
  parameters kept instead of `nextEpochPParams`, enacted withdrawals not paid, the
  removed and expired fields of `GovInfoEvent` swapped, `updateNumDormantEpochs` with
  `<` and never counting, and the pulser ignoring the proposal deposits. The guard that
  keeps a bumped expiry when it would fall before the current epoch is not reached by
  these Imp cases; `test_govcert_rules.py` covers it.

M7.4.23 stays "merged" for now. Still held: the devnet PV 10 to 11 `HardForkInitiation`
scenario against the Haskell node's `DebugNewEpochState` (M7.0.12, which needs the devnet
host), and the NEWEPOCH oracle vectors with proposals, which need a gov-state mutation
in `epoch_boundary_mutations` (rows in the milestones held-off table).

### Conway HARDFORK (m7.4.23b)

`eras.conway.rules.hard_fork` ports `Cardano.Ledger.Conway.Rules.HardFork` (HardFork.hs:47-118)
and EPOCH runs it where Haskell does (Epoch.hs:371-375): after the parameter rotation,
signalled with the new `cur` protocol version when it differs from the new `prev`, and
before `setFreshDRepPulsingState`, which reads the DRep delegations it rebuilds. The
4.23a pre-check (`hard_fork_pending`, `NotImplementedError("m7.4.23b-hardfork")`) and its
gap entry are gone.

* Major 10, `updateDRepDelegations` (:80-103): every DRep's `drepDelegs` rebuilt from the
  accounts; an account delegating to an unregistered DRep credential has its DRep
  delegation cleared (`Map.updateLookupWithKey` finds nothing); `AlwaysAbstain` and
  `AlwaysNoConfidence` kept. On the store the changed DReps' sets are `with_delta`s of
  their old ones and the maps one `copy` + delta each, so nothing is rewritten whole.
* Major 11, `oldPopulateVRFKeyHashes` (:105-118): one occurrence per registered pool
  and per future pool parameters, added to the counts already in `psVRFKeyHashes`
  (`addVRFKeyHashOccurrence`, saturating). Bug-compatible on purpose: nothing is reset,
  and a future VRF key hash equal to the current one is counted again. At the EPOCH
  call POOLREAP has already promoted the future parameters, so only the existing counts
  make a difference there; a minor bump (11.0 -> 11.1) doubles every count, which the
  11.2.4 oracle confirms.
* Anything else is `id`, Dijkstra's major 12 included: the Conway rule does nothing, and
  the hard fork combinator's `Translate` into Dijkstra fails loudly
  (`consensus.hardfork.cardano.can_hard_fork`).

**Checked.** `packages/vibe-cardano/tests/ledger/eras/conway/test_hard_fork.py` (25) and
the updated HARDFORK tests in `conway/test_epoch_rule.py` (60 in all):

* Unit tests for each update (dangling, inconsistent and predefined delegations; existing
  counts, equal future VRF, `Word64` saturation), the version switch (9, 10.0, 10.3,
  11.0, 11.1, 12), the event and its EPOCH wrapper, the order inside EPOCH (HARDFORK after
  the rotation, before the fresh pulser), and the store path against memory.
* Haskell's `HardForkSpec.hs`, transcribed at the boundary: "VRF Keyhashes get populated
  at v11 HardFork" (:28-52) and "Retiring a stake pool with a duplicate VRF Keyhash
  after v11 HardFork" (:54-85), whose two registrations after the fork (refused with
  `VRFKeyHashAlreadyRegistered` while another pool holds the VRF, :73-78, then accepted,
  :84-85) go through M7.4.10's POOL rule. The other certificates and the
  `HardForkInitiation` vote are written directly as the PState they leave. With POOL's
  `VRFKeyHashAlreadyRegistered` check and `psVRFKeyHashes` upkeep (M7.4.10) and HARDFORK
  here, both sides of BHFC-8 are ported.
* The 11.2.4 ledger oracle (pinned image `sha256:04ad95cf...`): four edited `chain-e1`
  boundaries (`vibe.tools.oracle.hardfork_vectors`, mutations `hf10`, `hf10-minor`,
  `hf11`, `hf11-minor` in `epoch_boundary_mutations`), frozen in
  `tests/conformance/vectors/ledger/epoch-boundary-hardfork/`. vibe's EPOCH gives
  Haskell's whole cert state byte for byte, and its pots, snapshots, rotated versions and
  gov-state bytes, in memory and on the store, with each vector's own gov state decoded
  typed; NEWEPOCH across the four boundaries gives Haskell's whole post `NewEpochState`
  byte for byte (`test_hard_fork_boundaries_give_haskells_whole_state`). Two mutations of
  `hard_fork.py` (no reset of the DRep sets; starting the VRF counts from empty) each
  fail the oracle tests.

**A hard fork that RATIFY enacts** (with M7.4.17, on the S4b integration branch):
EnactSpec's `futurePParams` (EnactSpec.hs:271-291) is transcribed in
`test_ratify_imp_specs.py::test_enact_future_pparams`. It starts from the 11.2.4 ledger's
`hard_fork` ratify vector (its pulser ratified a 10 to 11 hard fork, byte for byte with
vibe's RATIFY). The vector's `DRComplete` and its forced prediction are Haskell's, so the
test replaces both with vibe's: a fresh `DRPulsing` over the same state with
`ratify_transition`, and the lazy `predictFuturePParams` over it. vibe's TICK then
solidifies that prediction, which must equal Haskell's (version 11), and the tick into
epoch 4 rotates it in and runs HARDFORK (the VRF key hash counts grow by one per pool).
A RATIFY that rejects the hard fork fails the test. That second tick has no Haskell twin: the
oracle ticks only an unticked snapshot, and the snapshot's horizon ends at slot 2000.

**The devnet hard fork (verified 2026-12-27).** M7.0.12's scenario
(`infra/devnet/scripts/hardfork_pv11.sh`) runs on two Haskell 11.2.4 nodes: a
three-member committee is elected by `UpdateCommittee` (the genesis committee would
pass a hard fork with no vote), its hot keys are authorised in the epoch after the
proposal (every boundary keeps only the members' authorisations,
`updateCommitteeState`, Rules/Epoch.hs:350, :426-430), the `HardForkInitiation` to 11.0
is voted Yes by the DReps, the pools and the committee, ratified at the boundary into
epoch 3 and enacted into epoch 4, where both nodes report 11.0. The run's chain,
db-analyser's snapshots around both boundaries and the nodes' answers are in
`tests/conformance/vectors/ledger/hardfork-pv11`. From those snapshots vibe replays the
chain (265 blocks, five governance transactions, every boundary) and each boundary
alone, in validate and reapply mode, and encodes db-analyser's `state` and `tables`
files byte for byte at each end: the whole `NewEpochState` after HARDFORK, the VRF key
hash counts of `oldPopulateVRFKeyHashes` included (`test_preview_replay.py`, "The PV 10
to 11 hard fork"). Mutants that skip HARDFORK's PV 11 update, never run HARDFORK, or
make ENACT ignore the hard fork each fail it. Haskell's state there is after the first
(empty) block of epoch 4. The tick alone is frozen too: the pinned amd64 e7 oracle ticked
each boundary's `before` snapshot to the boundary's first slot (`hardfork_pv11_vectors
--freeze`), and vibe's `applyTick` gives Haskell's whole post `NewEpochState` and pool
distribution on both (`test_hardfork_pv11_devnet.py`; the three mutants each fail one). A Mithril or preview replay across the PV 10 to 11
boundary is M7.4.22's and M7.4.19's (rows in the milestones held-off table).

### TICK, TICKF and the forecast (m7.4.24)

`eras.shelley.rules.tick` ports Shelley's TICK (Tick.hs:66-297) with RUPD's two
branches that do no reward work (Rupd.hs:101-152); `eras.conway.rules.tickf` ports
Conway's TICKF (Tickf.hs:20-66); `core.slot` ports `getTheSlotOfNoReturn` and `*-`
(Slot.hs:63-114). `future_forecast`, `apply_tick` and `apply_tick_no_events` fill the
contract stubs (closing EPOCH-03, EPOCH-15 and EPOCH-18).

* **Order.** Solidify (two stability windows, `3k/f`, before the next epoch's first
  slot, at 0 if that is before slot 0), NEWEPOCH with the slot's epoch, adopt the due
  genesis delegations on NEWEPOCH's result, then RUPD. RUPD's environment is the
  *input* state's `nesBprev` and `nesEs` (Tick.hs:260, :275), not NEWEPOCH's;
  the unit test checks it with stand-in sub-rules.
* **Epochs.** Every slot/epoch conversion goes through `Globals.epoch_info`, now typed
  as the HFC `EpochInfo` protocol; `test_no_epoch_arithmetic.py` keeps `// epoch_length`
  out of the ledger. On the devnet (epochs of 500, `3k/f = 300`) the point of no return
  is before the epoch's first slot, so every tick solidifies. Past the summary's horizon
  the `EpochInfo` raises `PastHorizonException`, as Haskell's tick does
  (`epochInfoPure`).
* **RUPD.** Too early (`s <= first + 4k/f`): `SNothing`, also over a `Complete` update.
  After that a `Complete` update is kept; otherwise RUPD starts, pulses or completes
  the reward pulser (M7.4.15b, section "The reward pulser" below).
* **TICKF.** At `succ nesEL` the mark's `PoolDistr` becomes `nesPd` and the parameters
  rotate; SNAP, POOLREAP, governance, HARDFORK, RUPD and the genesis delegations are
  skipped, and `nesEL` is not advanced. Solidifying looks at the signal's epoch, so a
  potential update that is not yet solid at that slot is dropped (Haskell's order; a
  unit test pins it).
* **Not wired.** No live call site. Consensus's `ledger_view_forecast_at` reaches
  `future_forecast` only from `forecast_across_shelley`, which nothing on the running
  node calls yet.

**Checked.** `packages/vibe-cardano/tests/ledger/eras/shelley/test_tick_rule.py` (35)
and `conway/test_tick_vectors.py` (29):

* Unit tests: `*-` and the slot of no return on fixed, devnet and preprod `EpochInfo`s
  (Byron epochs of 21600 slots, Shelley of 432000, the point of no return saturating
  in the last Byron epoch), the horizon; `adoptGenesisDelegs` (nothing due, latest per
  key, union); solidify before and at the point; `determineRewardTiming` and every RUPD
  branch; TICK's order, environment and event wrapping with stand-in sub-rules; TICKF
  inside the epoch, at the boundary, two epochs ahead, and with an unsolidified update.
* The 11.2.4 ledger oracle (pinned image `sha256:04ad95cf...`; the tick record
  re-frozen with `sha256:47a3d1a8...` in M7.4.15b, below), with the devnet's HFC
  `EpochInfo` built from the genesis files (`summarize` at the state's tip, as the
  oracle's is): nine ticks at chosen slots (`vibe.tools.oracle.tick_vectors`, frozen in
  `tests/conformance/vectors/ledger/tick/`: inside the epoch, the last slot before the
  reward window, across the boundary to the last too-early slot of the next epoch, and
  the `potential`, `potential-none` and `gendelegs` mutations of `chain-e1`); the nine
  epoch-boundary and four hard-fork boundaries through the whole TICK; and the frozen
  `ledger-view-forecast` vectors: every future slot (`futureForecast`, directly and
  through `ledger_view_forecast_at`) and the `protocolLedgerView` of Haskell's ticks at
  1350/1359, 1499 (where RUPD starts the reward pulser, M7.4.15b) and 1500 equal Haskell's. A tick to
  slot 2000 from the state at 1349 fails with `PastHorizon` in the oracle and in vibe.
  Mutations (no adoption; earliest instead of latest delegation; no solidify) each fail
  the oracle tests.
* Compared: `nesEL`, both `BlocksMade`, `nesRu`, `nesPd` (value and bytes), the
  snapshots, the pots, the whole cert state's bytes, the deposit pot, the fees and the
  `cur`/`prev`/`future` parameters, and then the whole `NewEpochState` byte for byte
  (each pre-state's own gov state is decoded typed, so the DRep pulser, the proposals
  and EPOCH's fresh prediction across a boundary are compared too). NEWEPOCH's events
  are not produced yet (it runs EPOCH as a function), so TICK's event list is empty.

Since M7.4.15b the pulsing RUPD is `TICK.rupd`, and six reward-window ticks (devnet to
1401, 1450 and 1499; `chain-e1` to 901, 950 and 999) compare `nesRu` byte for byte.
Three more (M7.4.15b) tick `devnet-conway` with previous and current parameters that
differ (`prev-pparams` to 1401 and 1900, `cur-pparams` to 1401; section "The reward
pulser"). With them the tick record was re-frozen with the e7 image
(`sha256:47a3d1a8...`); its `--check` first reproduced the 15 earlier cases of the e3
image byte for byte, so none of their files changed.

**Preview `EpochInfo` (wave V verification).** `test_epoch_info_preview.py` builds the
`EpochInfo` from `infra/preview-deploy/haskell-preview/config` with the era transitions of
the HFC telescope Haskell wrote into preview snapshot A (Byron to Mary end at slot 0,
Alonzo at epoch 3, Babbage at 646; checked against A's and B's `state` files where
`VIBE_PREVIEW_SNAPSHOT_A`/`_B` are set). It gives every telescope bound back, the epoch of
each of the 51 digested blocks of the frozen preview replay equals Haskell's (1038 to slot
89,769,383, 1039 from 89,769,610), and TICK keeps epoch 1038 at slot 89,769,599 and runs
NEWEPOCH into 1039 at 89,769,600. A Byron era of one epoch instead of none moves the
crossing (caught). On preview every Shelley-based era has 86,400-slot epochs and Byron
has none, so `slot // 86400` would agree here too: the `// epoch_length` guard, not this
test, keeps the division out.

**Preprod `EpochInfo` (wave V verification).** Haskell's answer is a ledger snapshot
cardano-node 11.2.4 wrote during a preprod sync from genesis (slot 79,315,141, block
3,018,265, Conway): its HFC telescope (every era's start and end bound, time included)
and `nesEL` (187), frozen in `tests/conformance/vectors/ledger/epoch-info-preprod/`
(`telescope.meta.json` names the release and the SHA-256s of the snapshot's `meta` and
`state` files). Byron ends at epoch 4 (slot 86,400, 1,728,000 s: four epochs of 21,600
slots of 20 s), Shelley at 5, Allegra at 6, Mary at 7, Alonzo at 12, Babbage at 163
(slot 68,774,400); Conway is current. `test_epoch_info_preprod.py` builds `summarize`
at the snapshot's tip over `tests/conformance/vectors/node/configs/preprod` with those
transitions and checks:

* the summary gives every bound back (slot, epoch and time), and each era's epoch size
  is its bounds' slots over epochs (21,600 for Byron, 432,000 after);
* its `EpochInfo` gives Haskell's epoch at each era's first and last slot, one slot
  either side of each bound, and 187 at the snapshot slot;
* TICK from `nesEL = e - 1` keeps it at the slot before `epochInfoFirst e` and runs
  NEWEPOCH into `e` there, for every era's first epoch (4, 5, 6, 7, 12, 163: each
  Haskell's bound) and for 187 (whose first slot is at or before the snapshot slot);
* the vector's protocol magic (1) is the committed config's `protocolMagic` and
  `networkMagic` (it is the network's, not in a ledger state);
* where `VIBE_PREPROD_SNAPSHOT` names the snapshot, decoding its `state` again gives
  the vector (inputs checked by SHA-256).

Mutants: Babbage ending one epoch late (163 to 164) keeps every epoch number, since
Babbage and Conway epochs are the same length, and fails only on the bounds; Shelley
starting at epoch 5, and Byron given Shelley's 432,000-slot epochs, fail on both.
`test_tick_rule.py`'s slot-of-no-return case now takes the preprod transitions from the
vector instead of typing them. Mainnet is covered by construction (below).

**The forecast inside the next epoch (wave V verification, the card's last item).** The
card asks that `futureForecast` at slots of epoch e+1, before e+1's first block, give the
pool distribution Haskell has after the boundary. Haskell's answer is the `nesPd` of the
11.2.4 oracle's tick from each devnet snapshot (1349 and 1358, epoch 2; the frozen chains
have no block of epoch 3) to slot 1500, the `epoch-boundary` cases' `post.pd.cbor`;
Haskell's frozen `protocolLedgerView` of that tick agrees. No block of e+1 changes it:
BBODY does not write `nesPd`, and only SNAP writes the snapshots NEWEPOCH took it from.
It is what `GetPoolDistr2` answers (`querySetSnapshotStakePoolDistr nes ∅ = nesPd`,
cardano-ledger-api `State/Query.hs:830-838`). The card's wording names
`GetStakeDistribution2`, but that is `poolsByTotalStakeFraction` (Shelley
`API/Wallet.hs:185-202`): the *instant* stake over the circulation, not a ledger-view
distribution, so Haskell's own `futureForecast` does not equal it either (the forecast's
sigmas sum to 1, and on these devnets the active stake is about half the circulation).
The item is read as the post-boundary pool distribution and checked as that.
`GetStakeDistribution2` itself is now checked against Haskell's `poolsByTotalStakeFraction`
by M7.4.20b (VNODE-695): see "GetStakeDistribution2 (M7.4.20b)" under
[Ledger state queries](#ledger-state-queries-m7420).

`test_kernel_ledger_view_vectors.py::test_future_forecast_in_the_next_epoch_is_haskells_post_boundary_pool_distr`
runs consensus's `ledgerViewForecastAt` under the HFC-completed Conway config
(`complete_ledger_config` with the summary's `EpochInfo`) at every slot from 1500 to
`maxFor - 1` (150 and 159 slots) and compares the view's `PoolDistr` with Haskell's pool by
pool (the exact sigma, the stake, the VRF key hash, the total) and as bytes. It does so on
two forms of the held state: the kernel's snapshot decode, whose gov state is typed at
load (M7.4.3b; undecoded when this was written), and a `StateStore` decode of the same `NewEpochState` (`StoredPulserGovState`); TICKF's
boundary branch reads both through M7.4.3's `typed_conway_gov_state`. The tip's `nesPd`
is checked to differ from the answer. Two TICKF mutants fail it
(`test_post_boundary_forecast_mutants_are_killed`): one keeps the tip's `nesPd`, the other
installs the `set` snapshot's distribution instead of the mark's.

**Not yet** (rows in the milestones held-off table): NEWEPOCH's and EPOCH's events
surfacing through TICK (M7.4.23); un-skipping the future-branch and boundary-tick rows of
`tests/conformance/consensus/test_ledger_view_forecast_vectors.py` and rewording the
consensus pages that still call `future_forecast` a stub (M7.3.11b: with the
HFC-completed ledger config in that test its future rows give Haskell's views, checked
in wave V); the Byron to Shelley forecast and TPraos
TICKF (M7.3.18); the live block-then-tick and `// epoch_length` sites (M7.4.25, M7.6,
M7.3.11b, M7.8). Mainnet's `EpochInfo` needs no mainnet run: it is covered by construction (the same HFC summary
code checked against Haskell's preview and preprod telescopes above), since D8 rules out
mainnet runs and data; the card's acceptance is amended to preview and preprod (2026-12-26).

### RATIFY inside the DRep pulser (m7.4.16b)

The second half of M7.4.16 (VNODE-662): the `RatifyState` half of `DRComplete`. Line
numbers are at cardano-ledger 8af7a3a9,
`eras/conway/impl/src/Cardano/Ledger/Conway/Governance/DRepPulser.hs` unless named.

| Haskell | vibe | Note |
|---|---|---|
| `RunConwayRatify era` (:365-386), the `DRepPulser` constructor's dictionary (:250-284) | `DRepPulser.dp_ratify`, default `rules.ratify.ratify_transition`; `RatifyRule` | The only Conway instance is `applySTS @(RATIFY ConwayEra)`. The raising default `ratify_unavailable` is deleted; `fresh_drep_pulser` and `set_fresh_drep_pulsing_state` default to the rule too. A test may still pass another rule. |
| `finishDRepPulser` (:388-430) | `finish_drep_pulser` | `RatifyEnv` from the final distributions, `RatifyState dpEnactState mempty mempty False`, signal `dpProposals` (reordered by `runConwayRatify`). Unchanged; now always runs the rule. |
| `DRComplete`'s `RatifyState` (:436-440) and `EncCBOR (DRepPulsingState era)` (:468-472) | `complete_drep_pulsing_state`, `pulse_drep_pulsing_state`, `encode_drep_pulsing_state` | A running pulser is finished and written as `DRComplete`, as Haskell writes it in the ledger state. |
| `getRatifyState` (Governance.hs:297-298), `defaultStakePoolVote` (Governance.hs:564-581) | `governance.state.get_ratify_state`, `default_stake_pool_vote` | Already the Haskell functions since M7.4.16a; re-checked. `default_stake_pool_vote` reads the pulser's `DRepPulserAccount` projection, in memory and over the store. |

No live-path caller: the pulser is built only by EPOCH, which nothing on the live path
runs before C2.

**Checked against Haskell.** All on the pinned 11.2.4 ledger oracle
(`vibe-node/ledger-oracle:11.2.4`, `sha256:04ad95cf9927c106081debb205aef13eafb5d07d161f9b4778f1af704d723f85`).

* `tests/conformance/test_ledger_drep_pulser_ratify.py`: every frozen state that holds a
  fresh pulser, the 3 DRep pulser vectors, the 13 RATIFY vectors and 5 new ones. vibe
  builds its own fresh pulser with its default rule and pulses it chunk by chunk. After
  every pulse, and once it completes, three things must be Haskell's bytes: the
  `RatifyState` of `finishDRepPulser`; the `ConwayGovState` holding the running pulser,
  with the future parameters re-predicted from it (`predict_future_pparams`, lazy until
  encoded); and the whole `NewEpochState`. This runs in memory and over the state store
  (the pulser and RATIFY's `reAccounts` page the frozen `drep_pulser` group).
* The 5 new vectors (`python -m vibe.tools.oracle.drep_pulser_ratify_vectors`, written to
  `tests/conformance/vectors/ledger/drep-pulser-ratify`). The first three put Imp's
  `Active voting stake` claims exactly on a threshold:
  * `drep_active_stake`: five treasury withdrawals, each voted yes by one DRep whose
    delegator holds 51M ada as UTxO stake only, as balance only, as returned deposits
    only, or a third of each. The fifth is one lovelace short. Haskell and vibe enact
    the first four.
  * `spo_active_stake` and `spo_active_stake_low`: a security-group parameter change
    at exactly 51% of pool stake, built from UTxO stake, a balance and a returned
    deposit (`addToPoolDistr`). It passes; one lovelace less of deposit fails.

  The other two check what RATIFY reads from the pulser:

  * `spo_default_abstain`: a pool that does not vote and whose reward account is
    delegated to `AlwaysAbstain` abstains (`defaultStakePoolVote`, read from the
    pulser's `reAccounts` and `reStakePools`), so a security-group change passes at
    about 57%. Counted as `no` it would fail at about 36%.
  * `ratify_priority_order`: four proposals that each pass alone, submitted in reverse
    priority. `runConwayRatify` sorts them (`reorderActions`, :375-386;
    Governance/Internal.hs:540-550), so the no-confidence motion is ratified first
    and delays the rest. Haskell and vibe enact only the motion. In submission
    order the first three would be enacted instead.

  Every new case has 40 more accounts, so the pulse size is 2 and the chunking runs.
  `ratify_vectors` gained two optional fields (`Case.edit`, `P.deposit`/`P.return_to`)
  and a `cases` argument. Its 13 frozen vectors still agree under `--check`.
* Mutations, each killed by that test: dropping deposits from a DRep's stake (alone or
  with UTxO stake), dropping balances, dropping deposits from a pool's individual or
  total stake, RATIFY seeing the initial pool distribution or the partial DRep
  distribution, `reAccounts` empty (default votes), and a prediction that never sees an
  enacted parameter change. The adversarial review added: RATIFY over the unsorted
  signal, and a pool's `AlwaysAbstain` default counted as `no`. Before it, only the
  Imp unit tests caught the second, and no test caught the first.
* `packages/vibe-cardano/tests/ledger/eras/conway/test_ratify_active_voting_stake.py`
  transcribes the 10 `Active voting stake` Imp cases (RatifySpec.hs:764-1283; the
  `Predefined DReps` cases are in `test_ratify_imp_specs.py`). They run through EPOCH
  and the pulser: not enacted after two boundaries, then the extra UTxO stake, balance,
  deposit or delegation switch, then enacted two boundaries later.

* The query side: the 24 cardano-ledger-api Conway query goldens
  (`packages/vibe-cardano/tests/ledger/api/test_state_query.py`) include the pulser's
  readers, `queryDRepStakeDistr`, `queryRegisteredDRepStakeDistr` (with proposal
  deposits), `querySPOStakeDistr`, `queryRatifyState` and `queryStakePoolDefaultVote`,
  all Haskell's bytes.

**The rest of RatifySpec (M7.4.17, wave V).** The three `Committee members can serve
full CommitteeMaxTermLength` cases (RatifySpec.hs:1852-2026) are transcribed in
`test_ratify_committee_max_term_imp.py` at PV 10 and 11, through a new Imp harness
(`tests/ledger/eras/conway/_imp_epoch.py`): the proposals and votes go through vibe's
GOV, the hot keys through GOVCERT, and each `passEpoch` is TICK's
`solidifyNextEpochPParams` and then EPOCH with the pulser's RATIFY and ENACT. A member
elected with expiry `e + 1 + maxTermLength` is enacted two boundaries later and its vote
counts only while the pulser's `reCurrentEpoch` is at most its expiry: with term 0 or 1
the hard fork is never enacted, with term 2 it is, and the protocol version moves. At
PV 11 the vote of the not-yet-elected member fails in GOV with
`UnelectedCommitteeVoters`, as the case expects. Three mutants are killed: `>=` for
`>` in the committee expiry test (Ratify.hs:138-165), `<` for `<=` in
`validCommitteeTerm` (:370-384), and the fresh pulser started at `eNo - 1`. With them,
the citation audit finds all 57 RatifySpec cases of cardano-ledger 8af7a3a9 (the card's
46 single-line `it` cases, 3 `disableInConformanceIt` and 8 whose name is on the next
line) and all 16 EnactSpec cases cited (eight were already transcribed under a bare
`:line` reference, now prefixed with the file; the review corrected eight ranges that
were a few lines off the vendored file).
The proposals and votes of `test_ratify_imp_specs.py` are written into the state
directly; the parts of a case that check GOV itself are GovSpec's (M7.4.12).

**Verified (wave V):** both parts are checked against Haskell item by item (the 21
frozen oracle states above, the query goldens, the Imp cases, twelve mutants), so the
module's status is verified. The RATIFY/ENACT Imp cases, the committee max-term-length
cases among them, are M7.4.17's (above). A Haskell pulser that has pulsed part way is
never observable: the encoder writes the finished form, and a loaded state holds
`DRComplete`, which a pulse leaves alone. So the partial pulses are checked against the
finished Haskell result, which is all Haskell itself exposes (`Eq`, `EncCBOR`, queries).

### Ledger state queries (m7.4.20)

Local state query answers most ledger queries with a pure function over the
`NewEpochState`: `Cardano.Ledger.Api.State.Query` and its `Account` and `Governance`
re-exports (Plane VNODE-572). M7.4.20 ports all of them into `ledger/api/state_query.py`,
their result codecs into `ledger/api/query_codec.py`, and the wallet's
`getNonMyopicMemberRewards`, with PoolRank's query-side ranking, into
`eras/shelley/api/wallet.py` and `eras/shelley/pool_rank.py`. The query GADT, the HFC
wrapping and the N2C codecs belong to the LSQ modules (S8a). Line numbers are at
cardano-ledger 8af7a3a9.

```mermaid
flowchart LR
    LSQ["LocalStateQuery<br/>(answerPureBlockQuery)"] --> Q["ledger.api.state_query<br/>query_*"]
    Q --> NES["NewEpochState"]
    Q --> W["eras.shelley.api.wallet<br/>get_non_myopic_member_rewards"]
    LSQ --> W2["eras.shelley.api.wallet<br/>pools_by_total_stake_fraction<br/>(GetStakeDistribution2, M7.4.20b)"]
    W2 --> NES
    W --> PR["eras.shelley.pool_rank<br/>percentile', getTopRankedPools,<br/>calcNonMyopicMemberReward"]
    Q --> C["ledger.api.query_codec<br/>QUERY_RESULT_CODECS"]
```

| Haskell (`Query.hs` unless named) | vibe `query_*` | Reads |
|---|---|---|
| `queryCurrentEpochNo` :713-714, `queryChainAccountState` :717-720 | `current_epoch_no`, `chain_account_state` | `nesEL`, `esChainAccountState` |
| `queryStakePoolDelegsAndRewards` :162-175 | `stake_pool_delegs_and_rewards` | accounts, restricted as given (no "empty means all") |
| `queryConstitution(Hash)` :177-185, `queryGovState` :187-189, `queryCurrentPParams`/`queryFuturePParams` :406-420 | `constitution(_hash)`, `gov_state`, `current_pparams`, `future_pparams` | the gov state; `PotentialPParamsUpdate Nothing` answers `Nothing` |
| `queryDRepState` :191-205 | `drep_state` | `vsDReps` after `updateDormantDRepExpiry` (Conway `Certs.hs:287-307`, `Word64` add) |
| `queryDRepDelegations` :207-244 | `drep_delegations` | `drepDelegs` of the registered DReps when only credentials are asked, else a fold over the accounts |
| `queryDRepStakeDistr` :246-259, `querySPOStakeDistr` :287-299, `queryRegisteredDRepStakeDistr` :261-285 | `drep_stake_distr`, `spo_stake_distr`, `registered_drep_stake_distr` | the finished pulser's snapshot (M7.4.16a) |
| `queryCommitteeMembersState` :301-395 | `committee_members_state` | committee, committee state, and the next epoch's committee from the ratify state |
| `queryProposals` :422-438, `queryRatifyState` :440-442 | `proposals`, `ratify_state` | the pulser's proposals, its ratify state |
| `queryStakePoolDefaultVote` :453-461 | `stake_pool_default_vote` | the pool's reward account's DRep |
| `mkQueryPoolStateResult`/`queryPoolState`/`queryPoolParameters` :496-535 | `pool_state`, `pool_parameters` | `PState`; deposits from the same pools as the parameters |
| `queryStakeSnapshots` :655-710 | `stake_snapshots` | mark/set/go; before PV 11 by delegator count, from 11 by stake |
| `queryStakePoolRelays` :730-746 | `stake_pool_relays` | `nesPd` pools, current then future relays |
| `querySetSnapshotStakePoolDistr` :830-838 | `set_snapshot_stake_pool_distr` | `nesPd`, no BLS key before Dijkstra |
| `queryNonMyopicMemberRewards` :854-861; `Wallet.hs:217-267` | `non_myopic_member_rewards` | the current snapshot from the instant stake, `NonMyopic`, `circulation` |
| `Query/Account.hs:20-51` | `accounts_deposits`, `drep_delegatees` | accounts |
| `Wallet.hs:185-202` (`poolsByTotalStakeFraction`), `:205-209` (`getTotalStake`); M7.4.20b | `wallet.pools_by_total_stake_fraction`, `wallet.get_total_stake` (not `query_*`: consensus calls the Wallet function directly, `Shelley/Ledger/Query.hs:448-449`) | the current snapshot from the instant stake, `circulation` at `maxLovelaceSupply` |

**Floating point.** The ranking keeps PoolRank's types: `LogWeight` is `Float`, rounded
after every operation (`_f32`), and the rest is `Double`. `sum` is a left fold from 0.
`percentile`'s CDF is `scanl (+) 0` of the weights, not scaled by the 0.01 width,
zipped with the 100 sample positions; when the likelihood is shorter, the
`zipWith` result has one more CDF entry than weights. The top pools are sorted with a
stable descending sort over ascending pool ids.

**Evidence.** The cardano-ledger-api Conway goldens are `serialize 11 [examples]`
(`QuerySpec.hs:92-151`). `tests/ledger/api/test_state_query.py` builds, for each
example, a `NewEpochState` that holds the transcribed values where the Haskell query
reads them, runs the query and encodes the answers. All 24 match byte for byte (wave V
re-check): `queryProposals` and `queryRatifyState`, once strict xfails, pass since
M7.1.4's real `serialise_account_address` landed, and no divergence entry is left. A
mutant that flips the account address's network bit fails eight of them; one that drops
the script bit survives, because every example reward account is a key hash (the
script bit is M7.1.4's address tests'). Two examples are values no state can produce through their query:

- `queryDRepDelegations` maps `DRepAlwaysNoConfidence` to an empty set, which the
  account fold never yields.
- `queryPoolState` keys the deposits by `mkKeyHash 1` while the registered pool is
  `sppId exampleStakePoolParams`.

For these two, the golden is checked against the transcribed value and the query
against the nearest reachable state. Every one of the 24 also decodes and re-encodes
(`test_query_result_decode_reencode`), `queryGovState`, `queryRatifyState` and
`queryProposals` included now that the M7.1.4 credential and M7.1.9 procedure decoders
have landed. The Dijkstra cases stay with the upgrade track. The non-myopic
result codec matches consensus's `Result_Conway_NonMyopicMemberRewards` golden.

**Haskell vectors (adversarial review).** The goldens fix one or two example states per
query, and a mutation run showed that they leave the boundaries unchecked: the PV 11
selection of `queryStakeSnapshots` and its `Word64` sum, `updateDormantDRepExpiry` at
`expiry + dormant == epoch`, the `Expired` boundary, the non-myopic pledge check, the
ranking's likelihood filter, and the proposal deposits of the registered-DRep stake all
survived as mutants. `query-vectors` (infra/ledger-oracle/README.md, "State-query
vectors") now runs Haskell's own query functions, the 11.2.4 build, on 67 states that
vibe builds and encodes: 7 aimed at those boundaries, 30 random, and 30 with delegating
pools for `getNonMyopicMemberRewards`. That is 1,392 queries over 19 functions and 163
`percentile'` likelihoods. `tests/ledger/api/test_query_vectors.py` requires every
answer byte for byte. The registered-DRep proposal deposits have a hand test, because no
state with proposals can be encoded before M7.1.4.

The review found and fixed:

| Hole | Haskell | Fix |
|---|---|---|
| `percentile'` of an empty likelihood raised `ValueError` | 1.0: `normalize` is an `fmap` over the empty sequence, so `maximum` is never evaluated (vector) | `normalize_histogram` returns `()` |
| `normalizeLikelihood` (M7.4.14) of an empty likelihood raised `ValueError` | empty, for the same reason; no live caller | `normalize_likelihood` returns `()` |
| The parameter queries crashed with `AttributeError` on a state decoded from a snapshot (`UndecodedGovState`) | `curPParamsEpochStateL` / `futurePParamsEpochStateL` | `queryCurrentPParams`, `queryFuturePParams`, `queryStakeSnapshots` and the wallet read through `cur_pparams_epoch_state` / `future_pparams_epoch_state`, so they answer on a loaded state |
| The other gov-state queries crashed with `AttributeError` on such a state | (typed state) | they read its typed view (`typed_conway_gov_state`, M7.4.3), so they answer on a loaded or store-loaded state as on the typed one |
| `queryCommitteeMembersState` always finished the pulser (ran RATIFY) | `nextComMembers` is lazy: forced only when a member is built or the `Unrecognized` branch reads its keys | `next_com_members()` is computed on first use |

Four mutants survive and are equivalent: `fTilde <= cost` read as `<` (both give 0),
dropping `expiringCurrent` from `nextEpochChange` (when it alone holds, the
`TermAdjusted` guard already fired), ignoring the status filter in the
`Unrecognized` branch (the per-member status filter drops the same members), and not
rounding `x - m` to `Float` in `normalize` (no vector moves the chosen sample
position). `percentile`'s `fx > p` against `>=` is untested: it needs a CDF partial sum
of exactly 0.5.

**GetStakeDistribution2 (M7.4.20b).** Consensus answers it with
`poolsByTotalStakeFraction globals st` (`Shelley/Ledger/Query.hs:448-449`), not a
`Query.hs` function. It is `calculatePoolDistr` of the current snapshot (the instant
stake resolved against the accounts and the registered pools), with each pool's
`individualPoolStake` multiplied by `stakeRatio = unCoin (unNonZero totalActiveStake) %?
totalStake`. `totalStake` is `getTotalStake`, the `circulation` at `maxLovelaceSupply`,
and `%?` is 0 when the denominator is 0 (`BaseTypes/NonZero.hs:150-153`).
`individualTotalPoolStake`, the VRF and BLS keys and `pdTotalActiveStake` keep their
active-stake values. `eras/shelley/api/wallet.py` ports both functions with exact
`Fraction` arithmetic. The query-vectors exporter calls
`Cardano.Ledger.Shelley.API.Wallet.poolsByTotalStakeFraction` (cardano-ledger-shelley
1.20.0.1) with `maxLovelaceSupply` as an argument. 201 more requests run on 70 states:
every state at the default supply, and the 30 non-myopic states plus three aimed ones at
supplies that put the total stake at 0, 1, the active stake and -1. The aimed states
are: no instant stake at all (the `nonZeroOr` 1 total); pools whose delegators have no
stake; stake delegated to an unregistered pool; and instant stake of an unregistered
credential. A negative total needs reserves above the supply, so no chain can reach it,
but Haskell answers it and vibe agrees. All 201 answers equal vibe's byte for byte.
`test_query_vectors.py` also compares them by value. Five answers carry a total active
stake above `2^64`, which `EncCBOR Coin` writes as a bignum and `DecCBOR Coin`
(`decodeWord64`, `Coin.hs:108-112`) refuses, in Haskell as in vibe; those are compared
by their bytes only. Four mutants fail: no rescaling, rescaling `individualTotalPoolStake`
too, the inverted ratio, and a zero total read as 1. The re-freeze ran in the same
`deps` image (the ID `query.meta.json` already recorded), and all 1,392 earlier
answers, the 67 earlier states and the 163 `percentile'` answers came back byte for
byte. The N2C side, the `GetStakeDistribution2` result codec at the era's
`eraProtVerLow`, is already in `consensus/shelley/query_result.py`. For Conway that
version is 9, where rationals are tag 30 as at 11, so the bytes are the same. Routing
the query to this function is the LSQ dispatch, M7.8.13: every Shelley-era block query
fails closed there until 8.13.

**Open.**

| Item | Owner |
|---|---|
| `queryGovState`, `queryConstitution(Hash)`, `queryDRepStakeDistr`, `querySPOStakeDistr`, `queryRegisteredDRepStakeDistr`, `queryCommitteeMembersState`, `queryProposals` and `queryRatifyState` need a typed gov state. A state decoded from a snapshot holds it undecoded, or with a store as a `StoredPulserGovState` (gap entry "the Shelley genesis keeps its own parameter record", item 2). *Done in M7.4.3 (wave X):* the queries read the typed view (`typed_conway_gov_state`) and answer on a decoded or store-loaded state as on the typed one (`test_query_vectors.py::test_queries_on_a_decoded_state`, `test_stored_gov_state_view.py::test_the_gov_queries_on_a_store_loaded_state`). | Done (M7.4.3, VNODE-491) |
| `GetNonMyopicMemberRewards` end to end over LSQ on the devnet. The function itself is checked against Haskell's (vectors above). | S8a (M7.8.12, M7.8.13) |
| ~~The 24 `itGoldenToJSON` query goldens (`ledger-api/conway/json`) have no vibe `ToJSON`~~ Done in m7.8.13b: `ledger.api.query_json` prints all 24 Conway files byte for byte (the Dijkstra ones stay on the upgrade track) | S8a (M7.8.13b) |
| Consensus also answers `GetStakePools`, `GetStakeDistribution2`, `GetRewardInfoPools` and `GetRewardProvenance` with `Wallet.hs` functions (`getPools`, `poolsByTotalStakeFraction`, `getRewardInfoPools`, `getRewardProvenance`; `Shelley/Ledger/Query.hs:388-397, 446`). These are outside `Query.hs`. *`GetStakeDistribution2` done in M7.4.20b* (above): `poolsByTotalStakeFraction` against Haskell's, byte for byte. `GetStakePools`, `GetRewardInfoPools` and `GetRewardProvenance` stay held. | M7.4.20b (VNODE-695; Elder, 2026-12-25) |
| `queryRatifyState`, and `queryCommitteeMembersState` whenever it needs the next committee, must finish a still-pulsing pulser, which runs RATIFY. *Done in M7.4.16b:* every pulser carries `rules.ratify.ratify_transition`, so both finish it as Haskell does; the stake queries still never force RATIFY. | Done (M7.4.16b, VNODE-662) |

### Genesis initial state (m7.4.18)

`createInitialState` and `injectIntoTestState` (cardano-ledger 8af7a3a9, Shelley and Conway `Transition.hs`) are ported in `vibe.cardano.ledger.eras.conway._transition`; the genesis payload types and their `FromJSON` texts in `ledger/core/_ledger_json.py`. The devnet path that uses them (the era translations, m7.3.15, and `protocolInfoCardano`, m7.3.16) is the [gap entry](../../specs/gap-analysis.md) "Genesis initial state — the devnet epoch-0 state comes from the era translations".

Verification (wave V), item by item:

* **The initial state against Haskell's, byte for byte.** `tests/conformance/test_genesis_block0_state.py` builds `pInfoInitLedger` from the 11.2.4 `conway` devnet's `env/`, applies the devnet's empty block 0 through the M7.4.25 glue (`tickThenApply` and `tickThenReapply`), and requires the snapshot `state` file (the `ExtLedgerState` with the whole `NewEpochState`) and the `tables` file to equal what db-analyser 11.2.4 wrote after block 0 (`vectors/block/devnet-conway-chain/snapshot/0_db-analyser`). Mutants killed: no `resetStakeDistribution`, no DRep and delegation injection, no `alonzoInjectCostModels`. This closes EPOCH-16.
* **Injection with content, both sources.** The wave V review held a row saying no genesis fixture had pools, stake, DReps or delegations. That was not quite so: create-env writes them into the genesis files' `extraConfig` (the `EmbeddedInjection` source), and `devnet-conway-chain` injects three pools, three stake credentials, three DReps and three delegations that way. What had no Haskell-state check was the legacy-field source (`resolveInjectionSource` with no `extraConfig` entry, Shelley Transition.hs:497-517). `vectors/block/devnet-conway-genesis-staking` checks it: `infra/devnet/scripts/genesis_staking_chain.py`, run in the devnet-init image on the devnet host, moves the content to Shelley `initialFunds` and `staking` and Conway `initialDReps` and `delegs`, adds two pools (the old `publicKey`/`rewardAccount` and the new `poolId`/`accountAddress` field names, owners, a script reward account, all three relay kinds, metadata), three staked credentials, a funded base address, a key DRep with an anchor and a script DRep, and delegations to a pool, to a DRep, to both, to `alwaysAbstain` and `alwaysNoConfidence`, and from an unregistered script credential; then 11.2.4's db-synthesizer forges the chain and `db-analyser --store-ledger 4` stores the state after its first block. The same test runs on both chains: vibe's `state` and `tables` after that block are db-analyser's byte for byte, in both modes. Haskell's state holds 5 pools and 5 DReps, and the unregistered credential sits in a pool's delegators and a DRep's delegations, as `processDelegation` puts it there without registering it (Conway Deleg.hs:308-375).
* **GenesisSpec.** The golden (`conway-genesis.json` equals `expectedConwayGenesis`) was already ported; `prop "Upgrades"` (`propConwayPParamsUpgrade`, GenesisSpec.hs:28, 43-60) is a Hypothesis property over random Babbage parameters and random `UpgradeConwayPParams` (`packages/vibe-cardano/tests/genesis/test_conway_pparams_upgrade.py`), which also checks the Babbage fields `upgradeConwayPParams` keeps (PParams.hs:1098-1140). Mutants killed: the DRep deposit taken from the action deposit, `tau` from `rho`, the Babbage cost models winning over the upgrade's PlutusV3 model.
* **DelegSpec "Transition creates the delegations correctly"** (DelegSpec.hs:595-612): `injectStakeCredentials` against three `DelegStake` certificates, PV 9 to 11 (`test_deleg_spec_imp.py`). Mutant killed: the pool's delegator set not updated.

Not in this module: the pre-Conway PParams JSON goldens (DEFER-LOW) and the genesis and topology syntax-error texts (M7.2.10c, M7.4.27) are held rows in the [milestones](../milestones.md#held-off-with-owner-and-tracking).

### Staking certificates: Conway DELEG and Shelley POOL (m7.4.10)

The two certificate rules below the Conway CERT rule, on `vibe.cardano.ledger.small_steps`,
over M7.4.4's `CertState`/`ConwayAccounts`, M7.4.1's protocol-version gates and M7.4.2's
`PParams`, judging the typed certificates of `eras/conway/tx_cert.py`. This closes EPOCH-20;
EPOCH-M1 is credited in part (below). Line numbers are at cardano-ledger 8af7a3a9.

| Haskell | vibe | Notes |
|---|---|---|
| Conway `Rules/Deleg.hs:182-304` `conwayDelegTransition` | `eras.conway.rules.deleg.conway_deleg_transition`, `DELEG` | `ConwayRegCert`, `ConwayUnRegCert`, `ConwayDelegCert`, `ConwayRegDelegCert`. Deposit and refund mismatches are `DepositIncorrectDELEG`/`RefundIncorrectDELEG` from PV 11 and `IncorrectDepositDELEG` before (`hardforkConwayDELEGIncorrectDepositsAndRefunds`, `:205-217, 253-262`); no refund check for an unregistered credential (`:247-248`); delegatee checked before the account (`:283, 299`); no DRep check in the bootstrap phase (`:228`). |
| `Deleg.hs:308-380` `processDelegation`, `processDelegationInternal` | `process_delegation`, `process_delegation_internal` | The PV 9 stale reverse DRep delegation kept (`pvMajor pv < 10`, `:291, 301`; ledger issue 4772). |
| `Deleg.hs:106-158` `ConwayDelegPredFailure` and its CBOR | the eight failure dataclasses, `enc_conway_deleg_pred_failure` | Constructor order and tags 1-8. |
| Shelley `Rules/Deleg.hs:84-109` `AccountAlreadyRegistered`, `checkAccountAlreadyRegistered` | `eras.shelley.rules.deleg` | The only part of Shelley DELEG that Conway uses; the rest is DEFER-LOW. |
| Shelley `Rules/Pool.hs:208-324` `poolTransition` | `eras.shelley.rules.pool.pool_transition`, `POOL` | Cost, reward-account network (`hardforkAlonzoValidatePoolAccountAddressNetID`), metadata-hash size (`restrictPoolMetadataHash`, `SoftForks.hs:11-14`, new gate `restrict_pool_metadata_hash` in `eras/conway/era.py`), VRF-key uniqueness from PV 11 (`hardforkConwayDisallowDuplicatedVRFKeys`, reference counts in `psVRFKeyHashes`), retirement bounds `cEpoch < e <= cEpoch + eMax`. Re-registration is staged in the future parameters and cancels a retirement. Emits `RegisterPool`/`ReregisterPool`. |
| `Pool.hs:91-114, 153-170` `ShelleyPoolPredFailure` and its CBOR | the six failure dataclasses, `enc_shelley_pool_pred_failure` | Tags 0, 1, 3-6 (tag 2 was removed). |

**Point updates.** Every change to the accounts, the pools and the DReps is one entry per
Haskell `Map.insert`/`Map.adjust`/`Map.delete`, and every delegator-set change is one
`set_with_delta` element per `Set.insert`/`Set.delete` (`Deleg.hs:346, 368`; the removals
through `unDelegReDelegStakePool`/`unDelegReDelegDRep`, `State/VState.hs:120`, at
`Deleg.hs:280-281, 347, 373`). Recording-map unit tests check the writes. The golden test
runs every accepted oracle case on a store-backed state and fails if a delegator set of an
existing pool or DRep stops being a store set, which is what a whole-set rewrite would do.

**Test tooling.** The certificate decoder is a stub until M7.1.9, so the vector generator
hand-encodes the Conway certificates (`vibe.tools.oracle.deleg_pool_vectors.enc_cert`).
The tests run the certificates through vibe's CERTS and CERT (M7.4.11, below) inside
test-only MEMPOOL > LEDGER stand-ins (`vibe.tools.oracle.certs_standin`; the real rules are
M7.4.21's). The `ApplyTxError` lists one certificate's failures newest first.

**Wiring.** When this module merged nothing on the live path called DELEG or POOL. Since
the M7.6.9d ChainDB cutover every block goes through them (ChainSel's `validateFork`,
BBODY > LEDGERS > LEDGER > CERTS > CERT). M7.4.26 deleted the lenient live certificate
path (`ledger/delegation.py`) and what was left of `ledger/shelley_delegation.py`
(`DelegationState` with its write-only `pending_rewards`, `promote_future_pools`, the hash
helpers), whose importers `consensus/snap.py` and `ledger/delegation.py` went with them
(`node/kernel.py` went at the cutover). M7.4.15b deleted `apply_pending_rewards`, which had
no caller.

**Cleanup.** Nothing on the live path (node/, consensus/, network/, mempool, forge)
imported any of these, which grep confirmed before each deletion. Deleted:

- the strict certificate path of `ledger/shelley_delegation.py` (`DelegationError`, the `_process_*` handlers, `process_certificate(s)`, `compute_certificate_deposits`);
- the flat DRep and vote-delegation handlers of `ledger/conway.py` (`process_drep_registration`, `process_drep_deregistration`, `process_drep_update`, `process_deleg_vote`, `process_conway_certificate`) and the certificate step of `apply_conway_tx`;
- `tests/unit/test_shelley_delegation.py`;
- the certificate tests of `test_shelley_pool_lifecycle.py`, `test_shelley_witness_gaps.py`, `test_shelley_rules.py`, `test_ledger_parity.py`, `test_conway.py`, `test_conway_enact_drep.py` and `test_conway_reorder_ledger.py`.

`ShelleyProtocolParams` (`ledger/shelley.py`) stays: the legacy validators (`allegra_mary.py`, `alonzo.py`, `babbage.py`) build on it, and they go with M7.4.21 (gone since; see "Conway LEDGER, MEMPOOL and the mempool API").

**Verification.**

* Oracle: 67 certificate transactions, each at PV 9, PV 10 and PV 11, applied with the
  11.2.4 ledger oracle's `applyTx` (the `apply_tx` op) to a devnet state with three pools,
  a DRep and accounts in every interesting state. All 201 cases agree with vibe: verdict,
  post-state `CertState` bytes and `ApplyTxError` bytes. The cases cover:
  - DELEG: wrong deposits, refund mismatches, a refund against an older deposit, non-zero balances, delegation to an unregistered pool or DRep, and the reg+deleg combinations;
  - POOL: every failure, alone and all at once, duplicate VRF keys within one transaction and across pools, re-registration and retirement;
  - from the adversarial review (10 cases): a failed certificate whose state change decides the next certificate's failures (a wrong-deposit registration then an unregistration; failures from DELEG and POOL in one transaction), the cost at exactly the minimum, a retirement epoch of `2^64 - 1`, a retiring pool re-registered with a cost too low or with another retiring pool's VRF key, and a fresh VRF key used twice in one transaction.

  At PV 9 39 are accepted and 28 rejected; at PV 10 35 and 32; at PV 11 29 and 38. PV 9 is the Conway bootstrap phase: no DRep check on a vote delegation (Deleg.hs:228), and a re-delegation keeps the old DRep's stale reverse delegation (Deleg.hs:291, 301; ledger issue 4772). The review first probed it without freezing (84 transactions, all agreeing); Elder had the PV 9 vectors frozen too (2026-12-25), with three bootstrap cases added (`b01`-`b03`: a re-delegation to an unregistered DRep, the same then an unregistration, and a vote delegation moved to abstain and back), which PV 9 accepts and PV 10 and 11 reject (`b01`, `b02`). Re-frozen with the pinned e3 image, the PV 10 and 11 rows of the first 64 cases are byte-identical to the earlier freeze. The vectors are frozen in
  `tests/conformance/vectors/ledger/deleg-pool`, compared offline by
  `tests/conformance/test_deleg_pool_matches_haskell.py` (in memory and on the store), and
  re-checked against the pinned image by `python -m vibe.tools.oracle.deleg_pool_vectors
  --check` (`tests/conformance/test_deleg_pool_oracle.py`, marked `oracle`).
* Haskell's Imp specs, transcribed, each case citing its `DelegSpec.hs`/`PoolSpec.hs` line:
  - Conway `DelegSpec`: 17 of 20 cases, 4 of them in part, each at PV 9, 10 and 11 (one, DelegSpec.hs:230-252, at PV 10 and 11 through GOV and EPOCH, wave V);
  - Shelley `DelegSpec`: 11 of 11, each at PV 9/10/11 with and without the deposit field;
  - Shelley `PoolSpec`: 23 of 25, plus its events test;
  - Babbage `PoolSpec`: 0 of 1.

  The untranscribed cases and their owners are listed below.
* Unit: the CBOR of all 14 failures, the gates, failure order, and the point updates
  (`tests/ledger/eras/conway/test_deleg_pool_rules.py`).

**Deferred, with owners.**

| What | Owner |
|---|---|
| CERTS/CERT dispatch, GOVCERT (DRep and committee certificates) | done in M7.4.11 |
| LEDGER/MEMPOOL failure nesting (the stand-in's other half) | M7.4.21 |
| The certificate decoder (the hand encoder in the test tooling) | M7.1.9 |
| ~~The live certificate path and the rest of `shelley_delegation.py`~~ | done in M7.4.26 (deleted; blocks go through the ported rules since M7.6.9d) |
| `ShelleyProtocolParams` and the legacy validators | M7.4.21 |
| Conway `DelegSpec` "Twice the same certificate" (`OSet` in the body). Through the oracle's `applyTx`, a body whose certificate set holds two byte-identical certificates fails at the decode stage at PV 9, 10 and 11; two different certificates with the same effect reach DELEG/POOL and agree with vibe. | M7.1.9 |
| *Done in wave V:* Conway `DelegSpec` "unregistered and reregistered DRep" (DelegSpec.hs:230-252, through GOV, GOVCERT and EPOCH at PV 10 and 11, `test_deleg_spec_imp.py`; a GOVCERT mutant that keeps the delegations fails it) | done |
| Conway `DelegSpec` "Delegate vote and unregister after hardfork" | M7.4.17, M7.4.23, M7.4.15 |
| Conway `DelegSpec` "Transition creates the delegations" (DelegSpec.hs:595-612) | done in M7.4.18 (wave V): `test_transition_creates_the_delegations_correctly`, PV 9 to 11 |
| Shelley `PoolSpec` "owner w/o a vkey witness" (UTXOW) | M7.4.8 |
| Shelley `PoolSpec` "Two Pools", Babbage `PoolSpec` "Pool to pool member rewards" (reward events) | M7.4.15 |
| Pre-Conway DELEGS/DELPL/Shelley DELEG | DEFER-LOW |
| EPOCH-M1's other half, split (Elder, 2026-12-25): its CERTS half (`Certs.hs:219-225`) | done in M7.4.11 |
| EPOCH-M1's live verdict | Split (Elder, 2026-12-29, ruling (a)). *Blocks: done in M7.4.26.* The node validates blocks only through ChainSel's `validateFork` over these rules (M7.6.9d), and Haskell 11.2.4's frozen verdict for a block with a `DelegFailure` (`tests/conformance/vectors/block/tx-chain-verdicts.jsonl` line 13, case `orphan/4`: `ConwayCertsFailure (CertFailure (DelegFailure (DelegateeDRepNotRegisteredDELEG ...)))`, then `StakeKeyNotRegisteredDELEG`) is reproduced, the error path and both DELEG failures in Haskell's order, through `ExtLedgerApplyBlock`, the entry point `validateFork` calls (`tests/conformance/differential/block/test_block_differential.py::test_ledger_sink_verdicts[devnet-conway-tx-chain-orphan]`). Transactions: M7.8.9 (an invalid-certificate transaction through LocalTxSubmission against Haskell's `ApplyTxErr` bytes) |

### Certificates: Conway CERTS, CERT and GOVCERT (m7.4.11)

The rules above DELEG and POOL, and the DRep and committee certificates, on
`vibe.cardano.ledger.small_steps`. They judge the typed certificates of
`eras/conway/tx_cert.py` in the body order that m7.1.9's decoder keeps (`ConwayTxBodyRaw.certs`,
an `OSet`). This closes EPOCH-05 and EPOCH-M3 at the library level and EPOCH-M1's CERTS
half. Line numbers are at cardano-ledger 8af7a3a9.

| Haskell | vibe | Notes |
|---|---|---|
| Conway `Rules/Certs.hs:177-225` `CERTS`, `conwayCertsTransition` | `eras.conway.rules.certs.CERTS`, `conway_certs_transition` | `trans @CERTS` of all but the last certificate, then `trans @CERT` of the last. The recursion runs as a loop (`Rule.trans_snoc_fold`, below). `CertsEnv` carries the parameters, the epoch, the committee and the committee proposals. |
| `Certs.hs:157-165, 274-284` `ConwayCertsPredFailure`, `CertEvent` | `CertFailure`, `CertEvent`, `enc_conway_certs_pred_failure` | `[1, cert failure]`. |
| `Certs.hs:227-307` `updateDormantDRepExpiries`, `updateVotingDRepExpiries`, `updateDormantDRepExpiry` | `update_dormant_drep_expiries`, `update_voting_drep_expiries`, `update_dormant_drep_expiry` | LEDGER calls these before CERTS (Ledger.hs:399-403). `Word64` expiry sums. The dormant bump runs only for a transaction with proposals, and an expiry is bumped only if the sum is at least the current epoch. `queryDRepState` uses the same function (the copy in the query module is gone). |
| Conway `Rules/Cert.hs:164-232` `CERT`, `certTransition` | `eras.conway.rules.cert.CERT`, `cert_transition` | DELEG gets `psStakePools` of the state CERT starts from. POOL runs on the `PState` and its result replaces it. GOVCERT gets `ConwayGovCertEnv`. POOL's events are wrapped in `PoolEvent`; DELEG and GOVCERT have none (`Void`). |
| `Cert.hs:118-150, 234-281` `ConwayCertPredFailure` | `DelegFailure`, `PoolFailure`, `GovCertFailure`, `enc_conway_cert_pred_failure` | Tags 1-3. |
| Conway `Rules/GovCert.hs:170-276` `conwayGovCertTransition` | `eras.conway.rules.govcert.GOVCERT`, `conway_gov_cert_transition` | Every check is `?!` or `failOnJust`, and the state is updated even when a check fails. **RegDRep**: not registered, deposit equals `ppDRepDeposit`; stores the parameter's deposit, an empty `drepDelegs` and `computeDRepExpiryVersioned` (dormant epochs counted from PV 10). **UnRegDRep**: registered, refund equals the paid deposit; `Map.delete`, then every account in its `drepDelegs` loses its DRep delegation, including a stale PV 9 entry. **UpdateDRep**: registered; renews the expiry (`computeDRepExpiry`) and the anchor. **Auth and Resign**: not resigned before (`failOnJust`), and a current member or one some `UpdateCommittee` proposal adds; then `Map.insert`. |
| `GovCert.hs:108-146` `ConwayGovCertPredFailure` | the six failure dataclasses, `enc_conway_gov_cert_pred_failure` | Tags 0-5; a `Mismatch` is `ToGroup` (supplied, expected inline). |
| `GovCert.hs:278-306` `computeDRepExpiryVersioned`, `computeDRepExpiry` | `compute_drep_expiry_versioned`, `compute_drep_expiry` | `Word64` subtraction. |
| Core `State/Account.hs:198-278, 312-331` `withdrawalsThatDoNotDrainAccounts`, `drainAccounts` | `core.state.account.withdrawals_that_do_not_drain_accounts`, `drain_accounts` | LEDGER's withdrawal checks and drain. A wrong network counts as a missing account; the drain skips unregistered credentials. |
| Conway `Governance/Proposals.hs:274-294` `proposalsWithPurpose` | `governance.proposals.proposals_with_purpose` | The committee proposals CERTS gets. |

**Withdrawals are LEDGER's.** In this Haskell version CERTS does no withdrawals. LEDGER
first checks `validateWithdrawalsDelegated` (from PV 10, on the accounts before the
certificates; `ConwayWdrlNotDelegatedToDRep`), then `ConwayWithdrawalsMissingAccounts` and
`ConwayIncompleteWithdrawals` (Shelley `testIncompleteAndMissingWithdrawals`). Next it
applies the two DRep-expiry updates and `drainAccounts`, and only then runs CERTS and GOV
(Ledger.hs:375-436, phase-2-valid transactions only). M7.4.11 ports the library pieces
(the account functions, the expiry updates). The composition lives in the test-only
LEDGER stand-in until M7.4.21 ports LEDGER. See gap entry 112.

**The fold.** Haskell's CERTS nests one interpreter level per certificate, and each level
prepends its sub-rule's failures one by one. With a few hundred certificates in one
transaction, the literal recursion would hit Python's recursion limit.
`Rule.trans_snoc_fold` (`small_steps.py`) computes the same failure list in a loop:
`F(k) = reverse (wrap G(k)) ++ reverse F(k-1)`, with a deque and an orientation flag. It
also passes on the same "already failing" flag at each step and appends events in
certificate order. A unit test checks it against the literal recursion on 40 seeded
certificate lists, with and without failures before CERTS, and runs 600 certificates.

**Verification.**

* Oracle: 65 transactions, each at PV 9, 10 and 11, applied with the 11.2.4 ledger
  oracle's `applyTx` (pinned image e5) to a devnet state. The state has three DReps, one
  with an old deposit and one with a stale delegator, seven accounts with balances and
  every kind of DRep delegation, three dormant epochs, and m7.4.12's committee and
  proposals. All 195 cases agree with vibe: verdict, `ApplyTxError` bytes, and the
  post-state `CertState` and `Proposals` bytes. vibe reads every transaction with its own
  decoder (`decode_conway_tx`), so the certificate order is the wire order. The cases cover:
  - DRep registration, unregistration and update, including a refund against an old deposit, an unregistration that clears stale delegations, and a failed certificate followed by another;
  - committee authorization and resignation for a member, a resigned member, a non-member holding a hot key, a member an `UpdateCommittee` proposal would add, and an unknown credential;
  - certificate order across DELEG and GOVCERT;
  - withdrawals: full, partial, unregistered, wrong network, every failure at once, a drain before an unregistration, and a delegation in the same transaction, which does not count;
  - the DRep-expiry updates: a vote, a proposal (the dormant bump), both, and with registration, update or unregistration.

  At PV 9 35 are accepted and 30 rejected; at PV 10 and 11, 32 and 33. The vectors are in
  `tests/conformance/vectors/ledger/govcert`, compared offline by
  `tests/conformance/test_govcert_matches_haskell.py` (in memory and on the store) and
  re-checked by `python -m vibe.tools.oracle.govcert_vectors --check`
  (`tests/conformance/test_govcert_oracle.py`, marked `oracle`). Removing any one of the
  dormant bump, the voting renewal, the drain, the delegation clean-up or the versioned
  expiry makes 8 to 17 cases fail.
* Oracle, the registration orderings (wave V): nine more transactions at PV 9, 10 and
  11, frozen with the same pinned e5 image as a separate set
  (`tests/conformance/vectors/ledger/govcert-order`, `python -m
  vibe.tools.oracle.govcert_vectors --set order --run`; frozen sets are never
  rewritten). Each puts an account's `UnRegDepositTxCert` and `RegDepositTxCert` in one
  transaction, in both orders: a registered account unregistered and registered again
  (twice, one of them delegated to the expired DRep), then also delegated; a new account
  registered and unregistered; an unregistered account unregistered first; a registered
  one registered first; an account with a balance; a wrong deposit or refund after the
  first certificate. Four are accepted and five rejected at each version, and all 27
  agree with vibe on the verdict, the failure bytes and the post-state bytes
  (`tests/conformance/test_govcert_order_matches_haskell.py`). Haskell's failed
  unregistration of an account with a balance still removes it, so the registration
  after it succeeds and only `StakeKeyHasNonZeroAccountBalanceDELEG` is reported; a
  mutant that keeps the account fails 3 cases, and one whose unregistration leaves the
  DRep's delegators fails 6. With the DRep orderings of the first set (`r14`, `r18`) this
  is the card's `[UnReg, Reg]` and `[Reg, UnReg]` differential.
* Preview: the 1,211 Conway blocks of the A to B window (epochs 1038 and 1039) hold 75
  certificates of six tags (3 pool registration, 7 and 9 account registration and vote
  delegation, 16 to 18 DRep registration, unregistration and update); M7.4.25's replay
  through the ledger glue ends on db-analyser's snapshot B byte for byte, with the
  `ExtLedgerState` digests every 25 blocks equal
  (`tests/conformance/differential/block/test_preview_replay.py`, gated on the private
  preview data). The other 13 tags are covered by the two oracle sets above and M7.4.10's
  deleg-pool vectors.
* Haskell's Imp specs, transcribed: Conway `GovCertSpec` (14 of 14) and `CertsSpec` (3 of
  3, 1 in part), each at PV 9, 10 and 11 (`tests/ledger/eras/conway/test_govcert_spec_imp.py`).
  The Imp harness (`_certs.py`) now registers and unregisters DReps with real
  certificates, and the DELEG and POOL transcriptions run through the real CERTS and CERT.
  The vote halves of "Potential future committee members" (GovCertSpec.hs:208-263) run
  through GOV, GOVCERT and EPOCH (`test_govcert_spec_votes_imp.py`, harness
  `_imp_epoch.py`, wave V): at PV 10 a proposed member's vote counts once the committee
  update is enacted and the withdrawal is paid, and is never counted when the update is
  rejected; at PV 11 it fails with `UnelectedCommitteeVoters`, and after one to five
  boundaries also with `VotersDoNotExist`, because EPOCH's `updateCommitteeState` drops a
  non-member's hot key. Mutants killed: EPOCH keeping non-members' hot keys (5 cases) and
  GOV's PV 11 check run at PV 10 (2).
* Unit: the CBOR of the six GOVCERT failures, of CERT and CERTS, the expiry arithmetic,
  the fold, the expiry updates, and the withdrawal functions
  (`tests/ledger/eras/conway/test_govcert_rules.py`).

**Wiring.** When this module merged nothing on the live path called CERTS, CERT or GOVCERT.
Since the M7.6.9d ChainDB cutover every block goes through them (ChainSel's
`validateFork`). M7.4.26 deleted the old lenient certificate path (`ledger/delegation.py`,
which dropped some tags and had no phase-2 filter).

**Cleanup.** Deleted `TestCommitteeMemberResignation` from
`tests/unit/test_conway_enact_drep.py`. It deleted a member from a dict, while Haskell
records a resignation in the committee state and keeps the committee.

**Deferred, with owners.**

| What | Owner |
|---|---|
| LEDGER itself: the withdrawal checks, the expiry updates, the drain, the `isValid` gate, the treasury and reference-script checks, CERTS then GOV then UTXOW (`Ledger.hs:365-451`; the stand-in has this composition) | M7.4.21 |
| *Done in wave V:* `GovCertSpec` "the vote is counted / discarded" at PV 10 and the vote half of "cannot vote until elected" (`test_govcert_spec_votes_imp.py`) | done |
| *Done in M7.4.6:* `CertsSpec` "wrong network" (`WrongNetworkWithdrawal` is UTXO's) | done |
| ~~The live certificate path~~ | done in M7.4.26 (deleted; blocks go through CERTS since M7.6.9d) |

### Fees and minimum UTxO (m7.4.5)

Pure arithmetic that the UTXO rule (m7.4.6), the mempool and the forge call. Each
function is a port of one Haskell function at the 11.2.4 pins:

| vibe | Haskell |
|---|---|
| `eras.alonzo.tx.size_alonzo_tx(body, wits, aux)`; `ConwayTx.size()`, `AlonzoTx.size()` | `sizeAlonzoTxF` / `toCBORForSizeComputation` (Alonzo/Tx.hs:377-385, 485-496); Conway `sizeTxF` (Conway/Tx.hs:88) |
| `eras.alonzo.tx.get_total_ex_units(wits)` | `getTotalExUnits` (Alonzo/Tx.hs:330-331) |
| `eras.alonzo.tx.alonzo_min_fee_tx(pp, size, ex_units)` | `alonzoMinFeeTx` (Alonzo/Tx.hs:498-508) |
| `eras.conway.tx.tier_ref_script_fee` | `tierRefScriptFee` (Conway/Tx.hs:126-145) |
| `eras.conway.tx.get_conway_min_fee_tx(pp, tx, ref_scripts_size)` | `getConwayMinFeeTx` (Conway/Tx.hs:105-122), Conway's `getMinFeeTx` (:94) |
| `eras.conway.tx.min_fee_of_size(pp, size, ex_units, ref_scripts_size)` | the same, for a caller with the numbers and no decoded transaction |
| `eras.conway.utxo.tx_non_distinct_ref_scripts_size` | `txNonDistinctRefScriptsSize` (Conway/UTxO.hs:160-170) |
| `eras.conway.utxo.get_conway_min_fee_tx_utxo(pp, tx, utxo)` | `getConwayMinFeeTxUtxo` (Conway/UTxO.hs:149-158) |
| `eras.babbage.tx_out.babbage_min_utxo_value(pp, size)` | `babbageMinUTxOValue` = `getMinCoinSizedTxOut` (Babbage/TxOut.hs:231, 678-701) |
| `eras.babbage.tx_out.get_min_coin_tx_out(pp, out)` | `getMinCoinTxOut` (cardano-ledger-core Core.hs:405-408): the above over `mkSized` at the parameters' major version |

```mermaid
flowchart LR
    S["original bytes:<br/>0x83 + body + wits + aux/null"] --> A["alonzoMinFeeTx:<br/>size x a + b + script fee (ceil)"]
    X["redeemers' budgets<br/>(getTotalExUnits)"] --> A
    R["reference inputs ∪ inputs:<br/>original script sizes"] --> T["tierRefScriptFee:<br/>x1.2 every 25,600 bytes,<br/>floor once"]
    A --> F["getConwayMinFeeTx"]
    T --> F
```

The size is always taken from the parts' original bytes, with the is-valid flag left
out; nothing is re-encoded. The reference-script fee keeps exact rationals across the
tiers and floors once. `getConwayMinFeeTxUtxo` reads the typed transaction's spending
and reference inputs and the in-state outputs' reference scripts
(`CompactTxOut.reference_script`, `originalBytesSize`). M7.4.5's second branch folded
the former `eras/conway/tx_fee.py` into `eras/conway/tx.py`, so `ConwayTx.size()` is
`size_alonzo_tx` and the UTXO rule's `fees_ok` passes the transaction itself.

There are two minimum-coin functions, and they differ only for an output whose wire
bytes are not Haskell's encoding: the UTXO rule's `getMinCoinSizedTxOut` sizes the
bytes the output arrived in, `getMinCoinTxOut` re-serialises it first (so an ada-only
output sent in the map form, or with an over-long integer head or indefinite-length
maps, gets a smaller `getMinCoinTxOut`).

**Evidence** (all Haskell, 11.2.4 pins; the oracle numbers come from `applyTx`'s
failures, since the 11.2.4 oracle has no minimum-fee op: `FeeTooSmallUTxO` carries
`getMinFeeTxUtxo`, `BabbageOutputTooSmallUTxO` each output as Haskell re-encodes it with
its minimum coin):

* `tests/conformance/test_min_fee_matches_haskell.py` over
  `tests/conformance/vectors/ledger/min-fee/` (frozen with the e5 image by
  `python -m vibe.tools.oracle.min_fee_vectors --run`; `--check` recomputes): 34
  transactions on the devnet state with outputs added to its table. Reference scripts of
  0 to 204,800 bytes, on both sides of every 25,600-byte tier and at the 200 KiB limit
  itself, native and PlutusV3; an input spent and referenced (counted once); two inputs
  holding the same script (counted twice); redeemers; cardano-ledger's Conway golden
  `tx.cbor` (8,845 lovelace, and with a 30,000-byte script at its input 25,600 × 15 +
  4,400 × 18 more); and multi-asset, inline-datum, datum-hash and reference-script
  outputs in both wire forms and non-canonical ones. vibe's minimum fee, its minimum coin
  of each output and its re-encoding of each output are Haskell's.
  The same 34 rows hold Haskell's whole `ApplyTxErr`, and
  `tests/conformance/differential/tx/test_min_fee_full_error.py` (M7.4.8d) compares all
  of it: through the node's mempool and through the library `applyTxWithFullValidation`,
  every case gives Haskell's error byte for byte (see "Conway UTXOW (m7.4.8)").
* the same test over `tests/conformance/vectors/ledger/min-fee-preview/`: all 908
  transactions of the 1,211 preview blocks between the two db-analyser snapshots (A at
  slot 89,735,034, B at 89,771,093; 651 with reference inputs, 10 of them above one
  tier), each with its fee rewritten to 65,536 in the same 4-byte head, applied with A's
  protocol parameters and the inputs vibe decodes from A's table and the earlier blocks.
  vibe's minimum fee equals Haskell's for every one. The freeze holds Haskell's answers
  and the inputs' SHA-256 only; the comparison runs where `VIBE_PREVIEW_DB` points at
  the same files.
* the same test over `tests/conformance/vectors/ledger/min-fee-preview-tiers/`
  (2026-12-29): the A to B window stops at tier 1, so this set reads the 1,103,746
  preview transactions from B to slot 124,917,052 of a later preview ChainDB written by
  an 11.2.4 node. By vibe's reading 11,971 reach tier 2, 10 tier 3, 3 tier 5 and one
  each tiers 6 and 7 (179,414 bytes); none reach 4 or 8, which stay on the devnet set.
  Every one of tier 3 and up and every tenth of tier 2 is frozen (912, with B's
  parameters; the 3,004 over B's `maxTxExUnits`, which preview raised later in the
  window, are left out, since Haskell's mempool refuses them in `txMeasure` before the
  fee) by the pinned arm64 e7 oracle (`sha256:47a3d1a8...`). vibe's minimum fee equals
  Haskell's on all 912 (1,074,824 to 5,166,630 lovelace).
* the Haskell test suites: `tierRefScriptFee`'s table and linearity property (Conway
  impl/test/Main.hs:57-63), the Conway Imp `Reference scripts` cases (Imp/UtxoSpec.hs:
  143-185), and the Alonzo `goldenMinFee` block of node issue 4228 (Alonzo/Golden.hs:
  230-268: `alonzoMinFeeTx` of its first transaction is 1006053, checked by the golden
  adapter);
* the 500 frozen apply_tx vectors: every `MaxTxSizeUTxO` size (10), every
  `FeeTooSmallUTxO` expected fee (25, through the typed transaction too), every
  `BabbageOutputTooSmallUTxO` minimum coin and re-encoded output (20 transactions), and
  the fee and outputs of every accepted transaction (218) clear vibe's minimums
  (`packages/vibe-cardano/tests/ledger/eras/conway/test_fees.py`).

The legacy flat-file fee and minimum-UTxO helpers (`shelley_min_fee`,
`mary_min_utxo_value`, `calculate_script_fee`, `alonzo_min_utxo_value`,
`babbage_min_utxo`, `estimate_output_size`) and their tests went with the legacy ledger
files in M7.4.21.

### Native scripts and scripts needed (m7.4.7)

| vibe | Haskell |
|---|---|
| `eras.allegra.scripts.eval_timelock(vhks, vi, timelock)` | `evalTimelock` (Allegra/Scripts.hs:501-521) |
| `eras.allegra.scripts.lte_neg_infty`, `lte_pos_infty` | `lteNegInfty`, `ltePosInfty` (Allegra/Scripts.hs:491-499) |
| `eras.allegra.scripts.in_interval(slot, vi)` | `inInterval` (Allegra/Scripts.hs:528-533) |
| `eras.allegra.tx.validate_timelock(addr_wits, vi, timelock)` | `validateTimelock` (Allegra/Tx.hs:108-114), Conway's `validateNativeScript` (Conway/Tx.hs:91) |
| `eras.conway.scripts.ConwayPurposeAsIxItem`, `AsIxItem` | `ConwayPlutusPurpose AsIxItem` (Conway/Scripts.hs:202-209), `AsIxItem` (Alonzo/Scripts.hs:301-305) |
| `eras.conway.utxo.get_script_witness_conway_tx_cert` | `getScriptWitnessConwayTxCert` (Conway/TxCert.hs:809-830) |
| `eras.conway.utxo.certifying_scripts_needed`, `proposing_scripts_needed` | the certifying and proposing parts of `getConwayScriptsNeeded` (Conway/UTxO.hs:75-105) |

`eval_timelock` judges the time locks against the transaction's validity interval only:
`RequireTimeStart s` holds when `s <= invalidBefore`, `RequireTimeExpire s` when
`invalidHereafter <= s`, and a missing bound fails the lock (finding LTX-11: the old
evaluator compared them with the current slot). `RequireMOf` stops as soon as `m`
scripts have held, and `m <= 0` holds at once. The walk uses an explicit stack, like
the decoder, so a deeply nested script costs no Python recursion. Tests: truth tables
from the Haskell source, and a differential against a line-by-line recursive
transcription of `go`/`isValidMOf` over every native script the frozen 11.2.4 oracle
table accepted and 500 generated scripts
(`packages/vibe-cardano/tests/ledger/eras/allegra/test_eval_timelock.py`). The e7
oracle image (m7.0.11c, VNODE-713; pinned) adds `scripts_needed`, Haskell's
`getScriptsNeeded` of a transaction over a given UTxO, and
`tests/conformance/differential/block/test_e7_ops_oracle_live.py` compares
`get_conway_scripts_needed` with it directly (a hand-built transaction that reaches every
purpose and index rule, and the 16 transactions of the frozen tx chain) against
`scripts_needed` from the e7 image, and agrees.

m7.4.8 adds the spending, withdrawing, minting and voting parts of
`getConwayScriptsNeeded` (Conway/UTxO.hs:62-105, Alonzo/UTxO.hs:364-411) over the wave I
types: each index follows the `Ord` of `TxIn`, `AccountAddress`, policy id and `Voter`
over the whole set, so a key-locked input still takes its index. The script credential
of a withdrawal or a voter is `credScriptHash` (Credential.hs:214-217), #265's
`cred_script_hash`; scripts provided are `getBabbageScriptsProvided` (witness scripts
and the reference scripts of `referenceInputs ∪ inputs`, Babbage/UTxO.hs:136-166).

**Checked against Haskell (m7.4.7, second and third passes).** No 11.2.4 oracle op
evaluates a timelock alone, so that evidence is Haskell's own verdicts; the scripts-needed
list is also compared directly with Haskell's `getScriptsNeeded`, the pinned e7 image's
`scripts_needed` op (third pass, wave T):

```mermaid
flowchart LR
    G["seeded mint, certificate<br/>and vote transactions<br/>(scripts_needed_cases)"] -->|"applyTx, pinned e5"| H["Haskell's verdict:<br/>ScriptWitnessNotValidating,<br/>Missing/Extra redeemers,<br/>Missing/Extraneous witnesses"]
    P["908 preview transactions<br/>(the M7.4.25 window)"] -->|"blocks Haskell validated"| A["accepted: UTXOW's<br/>babbageMissingScripts and<br/>hasExactSetOfRedeemers held"]
    H --> V["vibe: eval_timelock,<br/>get_conway_scripts_needed,<br/>MEMPOOL bytes"]
    A --> V
    G -->|"scripts_needed, pinned e7"| S["Haskell's getScriptsNeeded:<br/>(tag, index, hash) in order,<br/>getScriptsHashesNeeded"]
    P -->|"scripts_needed, pinned e7"| S
    S --> V
```

| Evidence | What it pins | Test |
|---|---|---|
| 840 transactions judged by the e5 oracle's `applyTx` on the M7.4.21 corpus's PV 10 state (`tests/conformance/vectors/ledger/scripts-needed`, `python -m vibe.tools.conformance.scripts_needed_cases --check`) | `evalTimelock`: the 48-row truth table of both time locks against every interval shape (a lock without its bound is false in Haskell), the empty `AllOf`/`AnyOf`, `MOf` with m = -1, 0, n, n + 1, and 480 seeded trees; vibe's `eval_timelock` agrees on every one of 1,098 scripts and vibe's `MEMPOOL` gives Haskell's bytes | `tests/conformance/differential/tx/test_scripts_needed_oracle.py` |
| the same freeze's 240 `purposes` cases: key, native and PlutusV3 DReps and script stake credentials register and vote in one transaction, the redeemers at Haskell's indices or moved | the certifying and voting indices (`OSet` order; `Ord Voter`, script credentials before key ones, which the wire order is not) and hash sets: vibe's needed set passes `hasExactSetOfRedeemers` and `babbageMissingScripts` exactly when Haskell reports neither failure | `test_vibe_scripts_needed_matches_haskell` |
| the 908 transactions of the M7.4.25 preview window (621 blocks; 659 with redeemers, 634 with reference scripts; spending, minting, withdrawing and proposing purposes), on vibe's decoding of snapshot A plus the window's outputs (gated on the preview inputs; `tests/conformance/vectors/ledger/scripts-needed-preview`) | `sNeeded \ sRefs == sReceived` and the Plutus purposes' `(tag, index)` equal to the redeemer keys, as Haskell's acceptance requires, on all 908 | `tests/conformance/differential/tx/test_scripts_needed_preview.py` |
| Haskell's `getScriptsNeeded` itself, from the pinned e7 oracle's `scripts_needed` (image `sha256:47a3d1a8243b`), on both sets: the 908 preview transactions each over its restricted UTxO (the entries for its inputs, reference inputs and collateral) and the 840 cases over the corpus's PV 10 pre-state UTxO (`haskell.jsonl.gz` beside each set's vectors, `python -m vibe.tools.conformance.scripts_needed_haskell {cases,preview} --check`) | the whole list in Haskell's order, purpose tag, `AsIx` index and script hash (2,289 preview entries: 2,125 spending, 153 minting, 10 withdrawing, 1 proposing; 2,095 case entries: 1,098 minting, 637 certifying, 360 voting), with the needed native scripts a reference input provides and the native purposes' indices that no verdict reaches; and the `getScriptsHashesNeeded` set: equal to vibe's on all 1,748 | `tests/conformance/differential/tx/test_scripts_needed_haskell.py` (always on; the preview recompute gated on the preview inputs) |
| the hand-built transaction of `test_e7_ops_oracle_live.py` (every purpose; four withdrawals, three of them script accounts written out of `Ord AccountAddress` order, one on mainnet) and the 16 tx-chain transactions | the withdrawing index over several script withdrawals (`Ord AccountAddress`, network then credential, `ScriptHashObj` first; Address.hs:183-191), and every other index rule | `tests/conformance/differential/block/test_e7_ops_oracle_live.py` (oracle) |

Mutants of the spending order, the index counting only scripts, the voter order, the
certificate order, the `ConwayRegCert` witness rule and each missing purpose are all
caught. Reversing the withdrawals' order survived the second pass, because no frozen
Haskell case has two withdrawals (the preview window's 12 withdrawing transactions have
one each); the e7 hand-built transaction now pins it: the reversed `Ord`, the wire order
and the reversed wire order of `withdrawing_scripts_needed` each fail
`test_scripts_needed_of_a_hand_built_transaction_is_haskells` (an oracle test, so not in
CI). The 48
`purposes` cases whose `CollectErrors` name a certificate or voter agree on the verdict
and the `NoRedeemer` order; their bytes wait on M7.8.10's purpose encoders (PLU-1,
strict xfail in `tests/conformance/divergences/ledger-tx.toml`).

### Conway UTXO (m7.4.6)

`vibe.cardano.ledger.eras.conway.rules.utxo` holds `ConwayUtxoPredFailure`
(Conway/Rules/Utxo.hs:77-140): one class per constructor, in constructor order, each
with its CBOR tag (`TAG`, 0-22) and Haskell's `EncCBOR` (Utxo.hs:322-348). `Sum C tag`
is `[tag, fields…]`; a `Mismatch` is two inline fields, written `expected` first for the
four constructors Haskell swaps (`FeeTooSmallUTxO`, `ExUnitsTooBigUTxO`,
`WrongNetworkInTxBody`, `TooManyCollateralInputs`). A `TxIn` is written by the shared
`core.tx_in.encode_tx_in` (`EncCBOR TxIn`, TxIn.hs:124-128), which UTXOW uses too.

`babbage_utxo_validation` runs the checks of `babbageUtxoValidation`
(Babbage/Rules/Utxo.hs:340-427) in Haskell's order, each one Haskell's `Test`
(an empty list, or the failures in order); `UTXO` (`conwayUtxoTransition`) runs it, then
UTXOS and `updateUTxOState` (next section).

```mermaid
flowchart TB
    A["disjointRefInputs<br/>(PV 9-10 only)"] --> B[validity interval] --> C[OutsideForecast] --> D[inputs not empty]
    D --> E["feesOK: min fee, then<br/>validateTotalCollateral"] --> F[bad inputs] --> G[value conserved]
    G --> H[output minimums] --> H2[output value size] --> H3[boot-address attributes]
    H3 --> I[address networks] --> I2[withdrawal networks] --> I3[body network id]
    I3 --> J[max tx size] --> K[ex units] --> L[collateral count]
```

Evidence, all against the Haskell node (cardano-node 11.2.4, cardano-ledger 8af7a3a9):

- **The gate corpus** (M7.4.21, `tests/conformance/differential/tx/`, `applyTx` on the
  devnet state at PV 10 and PV 11), read per constructor by
  `tests/conformance/test_conway_utxo_matches_haskell.py`. Haskell's rejections carry 19
  of the 23 constructors (PV 10: `ValueNotConservedUTxO` 313, `OutsideValidityIntervalUTxO`
  250, `FeeTooSmallUTxO` 246, `BadInputsUTxO` 180, `InsufficientCollateral` 170,
  `NoCollateralInputs` 140, `UtxosFailure` 111, `BabbageOutputTooSmallUTxO` 110,
  `WrongNetwork` 85, `BabbageNonDisjointRefInputs` 70, `MaxTxSizeUTxO` 40,
  `CollateralContainsNonADA`, `IncorrectTotalCollateralField`, `WrongNetworkInTxBody` and
  `WrongNetworkWithdrawal` 30 each, `ExUnitsTooBigUTxO`, `ScriptsNotPaidUTxO` and
  `TooManyCollateralInputs` 20 each, `OutputTooBigUTxO` 15). vibe's `applyTx` gives
  Haskell's verdict and `ApplyTxErr` bytes on every case of every kind that holds one
  (1,740 cases in 50 kinds at PV 10, 1,590 in 47 at PV 11; not `plutus_extra_redeemer`,
  whose `CollectErrors` bytes wait on M7.8.10), including the 11 `coll_return` cases with the
  collateral exactly at `collateralPercentage` (accepted) and `ref_overlap` (rejected at
  PV 10, accepted at PV 11). `MaxTxSizeUTxO` and `ExUnitsTooBigUTxO` reach Haskell's
  verdicts only through the mempool's `txMeasure`; where nothing else fails, vibe's
  `applyTx` gives those bytes.
- **The Imp `UtxoSpec`s that run at Conway**, transcribed in
  `packages/vibe-cardano/tests/ledger/eras/conway/rules/test_utxo_spec_imp.py` at PV 9,
  10 and 11 through the LEDGER rule (Imp's `submitFailingTx`), failures in Haskell's
  order with their CBOR: Shelley "ValueNotConservedUTxO" (Shelley Imp/UtxoSpec.hs:22-48);
  Allegra's validity-interval cases (:52-59); Mary "Mint a Token" and the burn
  (:26-77); Alonzo "Wrong network ID", the two collateral bad-input cases (:40-66), and
  "Too many execution units" and "Insufficient collateral" per Plutus language (:73-117,
  through the whole UTXO rule on the phase-2 fixture's UTxO); Babbage's large inline
  datum (:41-53); Conway "DRepNotRegistered" (:113-142) and both "Reg/UnReg collect and
  refund" cases (:46-112, :193-261), their `passEpoch` step included: Conway's EPOCH
  (M7.4.23a) reaps the pool and POOLREAP (M7.4.13) refunds the deposit it paid, not the
  changed `ppPoolDeposit`, to `cred0`. Conway's "Reference scripts" cases (:143-185) are
  M7.4.5's (`test_fees.py`). CertsSpec "Withdrawing with the wrong network"
  (CertsSpec.hs:91-105): `[WrongNetworkWithdrawal, ConwayWithdrawalsMissingAccounts]`,
  UTXO's failure first.
- **`InputSetEmptyUTxO`**: Shelley's unit test "Alice's transaction does not consume
  input" (eras/shelley/test-suite/test/Test/Cardano/Ledger/Shelley/UnitTests.hs:407-428,
  `testLEDGER ... (Left [UtxowFailure (UtxoFailure InputSetEmptyUTxO)])`), transcribed at
  Conway's LEDGER rule at PV 9, 10 and 11 (amounts lifted over Conway's minimums, no TTL,
  the account vote-delegated); through `applyTx` vibe's MEMPOOL refuses it first with
  "All inputs are spent", as Haskell's does (Conway/Rules/Mempool.hs:117-123).
- **The orders and paths no gate case pins** (`tests/conformance/vectors/ledger/utxo-order/`,
  23 signed transactions from `vibe.tools.conformance.utxo_order_cases` on the gate
  corpus's two pre-states, judged by the pinned e7 image's `applyTx` at PV 10 and 11):
  `feesOK` part 1 before part 2 (`FeeTooSmallUTxO` with `CollateralContainsNonADA`,
  `IncorrectTotalCollateralField`, `ScriptsNotPaidUTxO`, or `InsufficientCollateral` and
  `NoCollateralInputs`); `validateTotalCollateral` parts 3, 4, 5 and 6 in order; a
  collateral return below its minimum (ada-only and with tokens), at it (accepted), and
  after an output below its own (`allSizedOutputsTxBodyF`); two outputs over
  `maxValSize` listed in reverse (the `foldl'`); `WrongNetwork`, `WrongNetworkWithdrawal`,
  `WrongNetworkInTxBody` in order; Byron outputs with 64 bytes of attributes (accepted),
  65 (`OutputBootAddrAttrsTooBig`, derivation path alone or with an unparsed attribute),
  two too big, a mainnet Byron address (`WrongNetwork`), and the attribute check before
  the network checks. vibe gives Haskell's stage, TxId and `ApplyTxErr` bytes on 22 of
  the 23 at both versions; a mutant that reorders or drops each check fails them
  (`test_conway_utxo_matches_haskell.py`, `test_order_cases_*`). The 23rd is a PlutusV3
  spend whose upper bound is past the horizon: `validateOutsideForecast` passes
  (`unsafeLinearExtendEpochInfo`), but the script context's time translation asks the
  unextended epoch info, and Haskell rejects it with `CollectErrors [BadTranslation
  (TimeTranslationPastHorizon _)]`. vibe gives that failure when it is given the epoch
  info Haskell's ledger has (the devnet HFC `Summary`, horizon slot 2000); its bytes
  carry Haskell's `show` of the exception and wait on M7.8.10. Since M7.4.21 the byte
  test runs on all 23, and this case's two (PV 10 and 11) are strict xfails in the
  ledger-tx divergence registry on M7.8.10 (`encode_conway_context_error`), not an inline
  exclusion. The gate sink once had a
  fixed epoch info with no horizon and would have accepted this transaction (a harness
  gap, not a rule gap). *Fixed in wave V (M7.4.21):* `txdiff.devnet_globals` now builds
  the HFC summary's epoch info (`devnet_summary`, equal to Haskell's `devnet-1349`
  summary), so the gate sink itself refuses it, and a mutant that puts the fixed epoch
  info back accepts it (`test_tx_corpus.py`, `test_a_fixed_epoch_info_in_the_gate_sink_would_disagree`).
- **`OutsideForecast`** on the epoch info of Haskell's own devnet HFC `Summary`
  (the hfc-summary vectors, horizon slot 2000). It cannot be reached through `applyTx`
  or `applyBlock`: `unsafeLinearExtendEpochInfo slot` (cardano-slotting
  EpochInfo/Extend.hs) asks only for `min slot ifj`, and the ticked state's summary
  always covers the ticked slot.
- **The Alonzo JSON goldens** (`alonzo-suite/json`, Alonzo/Golden.hs:190-220):
  `ValidityInterval` and `IsPhase2Valid` (`ToJSON` and `FromJSON`),
  `FailureDescription` and `TagMismatchDescription` (`ToJSON`), each `encodePretty`
  equal to the file.

Not covered by a Haskell vector: `OutputTooSmallUTxO` (no Babbage or later rule raises
it), and the order of `babbageUtxoValidation`'s last four checks,
`WrongNetworkInTxBody`, `MaxTxSizeUTxO`, `ExUnitsTooBigUTxO`, `TooManyCollateralInputs`
(Babbage Rules/Utxo.hs:417-427): no gate or `utxo-order` case fails two of them, and the
wave V review's mutants moving `MaxTxSizeUTxO` before the network checks, after
`ExUnitsTooBigUTxO`, or `TooManyCollateralInputs` before `ExUnitsTooBigUTxO` pass every
UTXO test. vibe follows the Haskell code; no verdict depends on the order, only the
bytes of a transaction failing two of them. No `applyTx` case can pin the middle two:
the mempool's `txMeasurePhase1` refuses a transaction over `maxTxSize` or
`maxTxExUnits` before the ledger rules run (consensus Shelley/Ledger/Mempool.hs:426-439,
645-656), and the oracle's `apply_tx` runs it. The block path can: three block-path
cases (`utxo_order_cases.BLOCK_TAIL_CASES`, block 2 of the 11.2.4 transaction chain with
its PlutusV3 transaction failing two neighbouring checks; vibe reports both failures of
each pair, `test_block_tail_cases_fail_both_checks_of_their_pair`) are frozen through
`bbody_cases` with the pinned amd64 e7 image (2026-12-27). Haskell rejects each with both
failures of its pair, the later check listed first (on the block path UTXO's failures
come last check first: `BadInputsUTxO`, its first check, follows both in the
ex-units/collateral case); vibe gives the same list, text and payloads on all three, and
each of the three order mutants fails its case, so m7.4.6 is verified. `InputSetEmptyUTxO`'s evidence is the Shelley unit-test transcription; a
block-level oracle case (an input-less transaction through `applyBlock`) waits on the
signing path (M7.0.11 part b, VNODE-712). The `OutsideForecast` rows' expected values are
transcribed from `unsafeLinearExtendEpochInfo`, not oracle answers. Library only: the
live node does not run this rule before checkpoint C2.

### Conway UTXOS and the UTxO state update (m7.4.9a)

At the 11.2.4 pins Conway's UTXOS (Conway/Rules/Utxos.hs) only judges the scripts: its
environment and state are `()`, its signal the annotated transaction (`StAnnTx`), and the
UTxO, deposit pot, fee pot and donation are updated by UTXO after it
(`Babbage.updateUTxOState`). vibe follows that layout:

```mermaid
flowchart TB
    U["UTXO: conwayUtxoTransition<br/>(conway/rules/utxo.py)"] --> V["babbageUtxoValidation<br/>(m7.4.6)"]
    V --> S["UTXOS: utxosTransition<br/>(conway/rules/utxos.py)"]
    S -->|IsValid True| E["expectScriptsToPass<br/>collect ?!: CollectErrors<br/>when2Phase: scripts must pass"]
    S -->|IsValid False| I["babbageEvalScriptsTxInvalid<br/>collect ?!: CollectErrors<br/>when2Phase: scripts must fail"]
    E --> P{{"phase-2 seam<br/>alonzo/plutus/evaluate.py<br/>(m7.4.9b: the real evaluator)"}}
    I --> P
    S --> T["updateTreasuryDonation"] --> W["Babbage.updateUTxOState<br/>(babbage/rules/utxo.py)"]
    W -->|IsValid True| X["Shelley: deposits - refunds,<br/>inputs out, outputs in, fee"]
    W -->|IsValid False| Y["collateral out, collateral return in<br/>at TxIn txId (length outputs),<br/>fees += collateral balance"]
```

Built, each traced to its Haskell function in its docstring:

| vibe | Haskell |
|---|---|
| `eras/conway/rules/utxos.py`: `ConwayUtxosPredFailure` (`ValidationTagMismatch` 0, `CollectErrors` 1) with CBOR, `ConwayUtxosEvent`, the Alonzo injections, the `UTXOS` STS, `utxos_transition`, `conway_eval_scripts_tx_valid` | Conway/Rules/Utxos.hs:53-249 |
| `eras/alonzo/rules/utxos.py`: `FailureDescription` (`PlutusFailure`, tag 1), `TagMismatchDescription`, `AlonzoUtxosPredFailure`, `AlonzoUtxosEvent`, `when2Phase` and its labels, `scriptFailureToFailureDescription` | Alonzo/Rules/Utxos.hs:125-418 |
| `eras/babbage/rules/utxos.py`: `expectScriptsToPass`, `babbageEvalScriptsTxInvalid` | Babbage/Rules/Utxos.hs:130-222 |
| `eras/conway/rules/utxo.py`: the `UTXO` STS, `conwayUtxoTransition`, `updateTreasuryDonation`, the `Embed UTXOS UTXO` instance | Conway/Rules/Utxo.hs:216-310 |
| `eras/babbage/rules/utxo.py`, `eras/babbage/collateral.py`: `updateUTxOState`, `collOuts`, `mkCollateralTxIn` | Babbage/Rules/Utxo.hs:464-500, Babbage/Collateral.hs:43-60 |
| `eras/shelley/rules/utxo.py`: `UtxoEnv`, `updateUTxOState`, `updateUTxOStateDeposits`, `updateUTxOAndInstantStake` | Shelley/Rules/Utxo.hs:107-112, 591-656 |
| `eras/alonzo/rules/utxo.py`: `AlonzoUtxoEvent` | Alonzo/Rules/Utxo.hs:231-240 |
| `eras/alonzo/tx.py`: `AlonzoStAnnTx`, `mkAlonzoStAnnTx` | Alonzo/Tx.hs:607-617, Alonzo.hs:127-170 |
| `core/state/utxo.py`: `txouts` | State/UTxO.hs:146-158 |
| `eras/conway/tx_cert.py`, `tx_body.py`, `state/cert_state.py`: the deposit and refund folds (`conwayTotalDepositsTxCerts`, `conwayTotalRefundsTxCerts` over Shelley's, `conwayProposalsDeposits`, `certsTotalDepositsTxBody`, `certsTotalRefundsTxBody`) | Conway/TxCert.hs:863-904, Shelley/TxCert.hs:670-720, Conway/TxBody.hs:357-389, Conway/State/CertState.hs:117-136 |

**The phase-2 seam.** `vibe.cardano.ledger.eras.alonzo.plutus.evaluate.PHASE2` is the one
place the ledger reaches a Plutus evaluator (`collectPlutusScriptsWithContext`, which
`mkAlonzoStAnnTx` stores in the annotation, and `evalPlutusScripts`). m7.4.9a left a
pending stand-in there; m7.4.9b (next section) installs the real evaluator. Unit tests of
the rule's branches still substitute a fixed-answer evaluator; those tests never verify a
script verdict.

Evidence (Haskell, 11.2.4):

* `tests/conformance/vectors/ledger/utxos/`, frozen by
  `python -m vibe.tools.oracle.utxos_vectors --run` with the pinned oracle image
  `sha256:0d75268a21b0…`: ten transactions applied to module m7.4.10's PV 10 set-up
  state. For the nine Haskell accepts, the `UTxOState` vibe computes holds Haskell's bytes
  field by field (UTxO, deposit pot, fee pot, instant stake, donation): plain payments,
  a donation, key, pool, DRep and proposal deposits with stored and same-transaction
  refunds, and four `IsValid False` transactions with a failing Plutus V3 minting
  policy (collateral with and without a return, two collateral inputs, certificates
  and a donation left untouched). For the tenth, the same script under `IsValid True`,
  vibe's UTXOS builds Haskell's `ValidationTagMismatch Phase2Valid (FailedUnexpectedly
  [PlutusFailure …])`; since m7.4.9b the script really runs and the reconstruction blob
  is Haskell's byte for byte (only the message text is held, see m7.4.9b)
  (`tests/conformance/test_utxos_matches_haskell.py`; `--check` re-runs the oracle,
  `tests/conformance/test_utxos_oracle.py`). Every address in this set is enterprise, so
  its instant stake never moves.
* `tests/conformance/vectors/ledger/utxos-stake/` (`--run --set stake`, same image): three
  more accepted transactions whose input, outputs, collateral and collateral return carry
  stake credentials, so the instant stake moves in both branches of `updateUTxOState`, and
  whose certificates re-register a pool (no deposit), register a new pool twice (one
  deposit) and use `RegDepositDelegTxCert`. vibe's `UTxOState` holds Haskell's bytes in
  all six fields.
* The 12 `is_valid_false` mutations of the transaction differential: vibe's UTXOS gives
  `ValidationTagMismatch Phase2Invalid PassedUnexpectedly`, and its CBOR inside the
  `ApplyTxErr` envelope equals Haskell's `err_cbor`.
* The 218 accepted apply_tx transactions, applied in order from the mempool's start
  state: the resulting UTxO's SHA-256 and size equal Haskell's mempool digest.

Against the card (VNODE-487): the Conway and Babbage Imp `UtxosSpec`s are transcribed
whole (`packages/vibe-cardano/tests/plutus/ledger/test_{conway,babbage}_utxos_spec_imp.py`,
m7.4.9b; their one native-script case is govPolicySpec's `failing native script
govPolicy`, UtxosSpec.hs:411-441); the oracle differential on transactions without
scripts gives Haskell's verdicts and `UTxOState` bytes (UTxO, deposits, fees, instant
stake, donation; above); and the collateral branch, which the card asked for with a
stub evaluator, is checked with the real one against Haskell (the `IsValid False`
vectors above: collateral consumed, the return output at `TxIn txId (length outputs)`).
That makes the module verified.

Held off: the scripts-needed, scripts-provided and languages fields of `AlonzoStAnnTx`
(m7.4.7, m7.4.8: UTXOS does not read them); the size assertion
`validSizeComputationCheck` (assertions are off in the node, and vibe's size is the
bytes' length). Done since: `babbageUtxoValidation` (m7.4.6) runs before UTXOS in
Conway's UTXO, and the reference-script language of an in-state output is read by
`CompactTxOut.reference_script` (m7.4.4, wave V; "Ledger state: `NewEpochState`"). Nothing on the live path calls these
modules before checkpoint C2.

### Conway UTXOS phase 2 (m7.4.9b)

m7.4.9b replaces the m7.4.9a stand-in with the real evaluator: the UTXOS seam's `PHASE2`
is `ConwayPlutusEvaluator`, the M7.5.10 evaluator over the M7.5.9 translation. A Plutus
transaction is now collected, evaluated and judged as in Haskell, in the library only.
No live call site is added before C2.

```mermaid
flowchart LR
    A["mkAlonzoStAnnTx<br/>(alonzo/tx.py)"] -->|"lazy field<br/>asatPlutusScriptsWithContext"| C["collect_plutus_scripts_with_context<br/>(alonzo/plutus/collect.py)"]
    C --> N["getConwayScriptsNeeded<br/>(conway/utxo.py)"]
    C --> P["getBabbageScriptsProvided<br/>(babbage/utxo.py)"]
    C --> U["FacadeUTxO: in-state CompactTxOut<br/>written as EncCBOR (BabbageTxOut)<br/>(core/tx_out.py)"]
    U --> T["toPlutusTxInfo / toPlutusArgs<br/>(M7.5.9)"]
    C --> T
    S["UTXOS ?!: forces the field<br/>(babbage/rules/utxos.py)"] --> A
    S --> E["eval_plutus_scripts<br/>(M7.5.10)"]
```

| vibe | Haskell (cardano-ledger 8af7a3a9) |
|---|---|
| `eras/alonzo/plutus/evaluate.py`: `PHASE2 = ConwayPlutusEvaluator()` and the two dispatch functions | Alonzo/Plutus/Evaluate.hs:83-119, 187-206 |
| `eras/alonzo/plutus/collect.py`: `collect_plutus_scripts_with_context` over `ConwayTx` and the in-state `UTxO`; `get_scripts_needed`, `get_scripts_provided` (one copy, UTXOW's); `resolve_needed_plutus_scripts_with_purpose`; `FacadeUTxO` | Evaluate.hs:83-119; Conway/UTxO.hs `getConwayScriptsNeeded`; Babbage/UTxO.hs:136-166; Alonzo/UTxO.hs `resolveNeededPlutusScriptsWithPurpose` |
| `core/tx_out.py`: `enc_compact_tx_out`, `CompactTxOut.value`, `from_compact_multi_asset` | Babbage/TxOut.hs:514-519, 594-609; Mary/Value.hs:354-362, 763-830; Plutus/Data.hs:297-301; Alonzo/Scripts.hs:723-726 |
| `eras/alonzo/tx.py`: `AlonzoStAnnTx.plutus_scripts_with_context` is a memoised thunk | Alonzo/Tx.hs:607-617 (no bang on the field) |
| `small_steps.py`: `check_either` takes a thunk | small-steps Extended.hs:715-717 (`?!:` is not forced under `ValidateNone`) |
| `eras/alonzo/rules/utxos.py`: `PlutusFailure`'s text and reconstruction are lazy | Alonzo/Rules/Utxos.hs:259-261 (lazy fields) |

The two laziness ports matter for the verdict. A `ValidateNone` re-application builds no
TxInfo, as in Haskell. A failing script on an `IsValid True` transaction is rejected
with `ValidationTagMismatch` even though the message text (`show (pretty pwcArgs)`, the
arguments' printer) is still M7.8.10's. Only the `ApplyTxErr` encoder reads that text.

Evidence (Haskell 11.2.4 oracle, pinned image `sha256:0d75268a…`):

* `tests/conformance/vectors/ledger/utxos-phase2/`: 21 Plutus minting transactions at
  PV 10 and PV 11 (42 rows), covering V1, V2 and V3, passing and failing under both
  flags, every collateral shape, a mixed two-script case and three CollectErrors routes.
  vibe's UTXOW, UTXO and UTXOS give Haskell's bytes on 34 rows (every accepted
  `UTxOState` and every rejection whose text is not `PlutusFailure`). The 8
  `FailedUnexpectedly` rows are strict xfails owned by M7.8.10 (text only). For them,
  `test_vibe_failed_unexpectedly_is_haskells_but_the_text` checks every other byte: it
  swaps in Haskell's message where vibe's header lines match, then compares the whole
  `ApplyTxErr`. That covers the tag, the number and order of the failures and each
  base64 reconstruction.
* `tests/conformance/vectors/ledger/utxos-phase2-review/` (`--set review`, added by the
  adversarial review; 12 rows over the same set-up states). These are the cases the
  first set could not tell apart:
    * two failing scripts under `IsValid True`, where `FailedUnexpectedly` lists both in
      collection order;
    * a missing vkey witness (an earlier UTXOW failure) with a failing script under
      `IsValid True` or a passing one under `IsValid False`. Haskell reports only
      `MissingVKeyWitnessesUTXOW`, because `whenFailureFree` sees the parent's failures
      and skips the evaluation;
    * a missing vkey witness with a missing cost model. The collect check is a
      predicate, so `CollectErrors` is still reported, in front of the UTXOW failure;
    * two `merge` orders. After a `NoRedeemer`, nothing is computed for a later script,
      so no `NoCostModel` appears. A `NoRedeemer` after a `NoCostModel` is consed in
      front of it.

  All 12 rows agree. The two-failure rows' bytes are M7.8.10 xfails (text only), and
  their other bytes are checked as above.
* `tests/conformance/vectors/ledger/utxos/` r01: the failure, its 1174-byte base64
  reconstruction and the message's header lines are Haskell's; the envelope bytes are
  M7.8.10's xfail.
* The S5 phase-2 battery (`packages/vibe-cardano/tests/plutus/ledger/test_phase2_haskell.py`)
  runs unchanged through the in-state UTxO bridge.
* The Imp transcriptions: `tests/plutus/ledger/test_conway_utxos_spec_imp.py` (Conway
  `UtxosSpec.hs`) and `tests/plutus/ledger/test_babbage_utxos_spec_imp.py` (Babbage's, in its
  Conway instance). All 47 phase-2 cases pass, and so do the 10 cases another rule decides.
  UTXO's `BabbageNonDisjointRefInputs` at PV 10 (V1, V2, V3) and `IncorrectTotalCollateralField`
  run balanced transactions through Conway's whole UTXO rule (`babbageUtxoValidation`, then
  UTXOS) on the devnet mempool state, and each gives Haskell's one failure (typed and as
  CBOR). The six governance-policy and cost-model cases submit whole transactions through the
  Conway LEDGER rule by the mempool API: a native guardrail fails with
  `ScriptWitnessNotValidatingUTXOW`, an always-succeeding V3 guardrail accepts both proposals,
  an always-failing one is phase-2 invalid (`ValidationTagMismatch (IsValid True)
  (FailedUnexpectedly [one PlutusFailure])`, compared by constructor because its text is
  M7.8.10's, then accepted with `IsValid False`), and a missing V3 cost model gives
  `CollectErrors [NoCostModel PlutusV3]`. What the Imp tests reach by passing epochs
  (`enactConstitution`, `enactCostModels`) is written into the state: the constitution, the
  cost models and the purpose root that ENACT leaves. The committee and DRep votes that lead
  there, and `enactCostModels`'s final check of the enacted cost models, are RATIFY's and
  ENACT's (M7.4.17), not run here.
* `tests/ledger/core/test_compact_tx_out_cbor.py`: the 18 Haskell-written preview MemPack
  outputs and a property over every `mk_tx_out` constructor survive compact -> CBOR ->
  decode -> compact.
* Mutation checks: each of 13 mutations of the core decisions makes a test fail. They
  cover the `isValid` split, both tag mismatches, collateral removal, the collateral fee
  and the collateral return, the collect-error and context order, both collect checks,
  both laziness ports, and the datum hash of a compact output.
* The review ran 16 further mutations, and each makes a test fail. Nine of them failed
  only a unit test, or no test at all, before the review's tests. Each of the nine now
  fails a Haskell vector:
    * dropping `whenFailureFree` on either branch;
    * reversing or duplicating `FailedUnexpectedly`'s failures;
    * flipping its tag;
    * dropping the base64 step;
    * collecting after the first failure;
    * reversing the `NoRedeemer` accumulation;
    * stopping the evaluation at the first failure.

Cleanup: `validate_alonzo_tx` and `AlonzoValidationError` (the flat `ledger/alonzo.py`
validator's combined entry point) and their tests are deleted; no `src` module imported
them. The live `if not tx.valid: continue` sites (`node/ledger_updater.py`,
`sync/replay.py`) stay until the C2 cutover (M7.6.9).

### Conway UTXOW (m7.4.8)

`vibe.cardano.ledger.eras.conway.rules.utxow` is the UTXOW rule: `class UTXOW(STS)`,
whose one transition is `babbageUtxowTransition`
(vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/Utxow.hs:343-406),
and `ConwayUtxowPredFailure` (Conway/Rules/Utxow.hs:63-117): 19 classes in constructor
order, each with its CBOR tag (`TAG`, 0-18) and Haskell's `EncCBOR` (Utxow.hs:230-256).
The checks it composes live in the era that defines them, as in Haskell:

| Module | Haskell | What |
|---|---|---|
| `eras.shelley.rules.utxow` | Shelley/Rules/Utxow.hs:377-454 | failed native scripts, missing scripts, `validateVerifiedWits` (vkey and bootstrap signatures), `validateNeededWitnesses`, `validateMetadata` |
| `eras.alonzo.rules.utxow` | Alonzo/Rules/Utxow.hs:222-298 | `missingRequiredDatums`, `hasExactSetOfRedeemers`, `checkScriptIntegrityHash` |
| `eras.babbage.rules.utxow` | Babbage/Rules/Utxow.hs:208-406 | `babbageMissingScripts`, `validateFailedBabbageScripts`, well-formed scripts, the transition |
| `eras.alonzo.tx_wits` | WitVKey.hs:71-80, Bootstrap.hs:115-116 | the witness set's fields with Haskell's `Set` order; its records read as `decodeRecordNamed` reads them, definite or indefinite ([gap](../../specs/gaps/serialization.md#serialization-the-witness-records-vibe-re-reads-after-the-decoder-take-an-indefinite-array-as-haskells-record-decoders-do)) |
| `eras.alonzo.tx_aux_data` | Alonzo/TxAuxData.hs:362-515 | `validateAlonzoTxAuxData` |
| `eras.babbage.utxo` | Babbage/UTxO.hs:74-166 | scripts provided (reference scripts first), supplemental datums |
| `eras.conway.utxo` | Conway/UTxO.hs:62-194 | scripts needed, witnesses needed (inputs, collateral, certificates, pool owners, withdrawals, required signers, voters) |
| `core.rules.validation_mode` | ValidationMode.hs:71-104 | `runTest`, `runTestOnSignal` under the `static` label |

```mermaid
flowchart TB
    A[failed native scripts] --> B["missing / extraneous scripts<br/>(reference scripts count)"] --> C[required datums]
    C --> D[exact set of redeemers] --> E["vkey and bootstrap signatures<br/>(static)"]
    E --> F[needed witnesses] --> G["metadata<br/>(static)"] --> H["well-formed scripts<br/>(static)"]
    H --> I["script integrity hash<br/>(PV 11 informative)"] --> J["UTXO sub-rule<br/>(Conway UTXO)"]
```

Every check runs and its failures accumulate (`validateTrans`); the three marked static
run under `lblStatic`, so a validation policy that skips static checks (the mempool's
re-application) skips them. Each failure is lifted with `shelleyTo`/`alonzoTo`/
`babbageToConwayUtxowPredFailure` (Utxow.hs:289-327); the MIR failure has no Conway
constructor and raises, as Haskell's `error "Impossible"` does. The UTXO sub-rule is
Conway's UTXO (`utxo_rule()`, `trans @(EraRule "UTXO" era)` at Babbage/Rules/Utxow.hs:406),
found when called. Nothing on the live path calls the rule yet; the node's mempool still
fails closed until the C2 swap (M7.6.9), and the
library mempool of M7.8.9d refuses a Plutus transaction per tx (`MempoolFailClosed`).

Evidence (`packages/vibe-cardano/tests/ledger/eras/conway/test_conway_utxow.py`). UTXOW
runs as LEDGER runs it (Conway/Rules/Ledger.hs:439-451): `UtxoEnv slot pp certState` with
the certificate state before CERTS, the `UTxOState` (without the proposals GOV puts into
it, Ledger.hs:433-435, which no UTXOW, UTXO or UTXOS check reads), and the `AlonzoStAnnTx` of
`mkStAnnTx` (`conway_mk_st_ann_tx`, Alonzo.hs:127-170), with the devnet `Globals`, on the
library MEMPOOL's state threaded from the mempool start through the accepted
transactions. Every transaction of the frozen apply_tx corpus that the 11.2.4 ledger
judged (413 of 500) yields exactly the frozen `ConwayUtxowFailure` items in order and byte
for byte: the 70 rejections of `bad_signature`, `missing_witness` and `wrong_signer`, the
`UtxoFailure` items of 125 rows, and none for the rest. The frozen mutation corpus agrees
the same way for every mutant the ledger judged (`InvalidWitnessesUTXOW` of an altered
body, `MissingVKeyWitnessesUTXOW` of an added pool registration,
`MissingTxBodyMetadataHash`, `PPViewHashesDontMatch`, `ExtraRedeemers` of an out-of-range
redeemer, and the `UtxoFailure` items of 84 mutants). The other constructors are checked
against hand-built encodings, and the helpers against the cases of the Shelley, Alonzo,
Babbage and Conway Imp `UtxowSpec`s. Until M7.4.21 these tests ran UTXO through a
stand-in that returned the state and left the `UtxoFailure` items out; with the real UTXO
no expectation changed, and a stand-in UTXO, a mainnet `Globals` or a UTXOW that does not
wrap UTXO's failures each fails them.

Against the card (VNODE-478), each item checked against Haskell:

* **The Imp `UtxowSpec`s, whole transactions.**
  `packages/vibe-cardano/tests/ledger/eras/conway/rules/test_utxow_spec_imp.py`
  transcribes every case of the Shelley, Alonzo (`UtxowSpec/Valid.hs`, `Invalid.hs`),
  Babbage (`UtxowSpec/Valid.hs`, `Invalid.hs`) and Conway `UtxowSpec`s that runs at
  Conway, per language where Haskell loops over them, with Shelley `PoolSpec`'s owner
  witness case. That is 118 tests, each citing its file and line. Each submits a
  transaction to the Conway LEDGER rule on the devnet mempool state, as `trySubmitTx`
  does, and a failing case expects exactly Haskell's failures, in order, typed and as
  CBOR. The `BadTranslation` ones are compared typed only, because their encoder is
  held for m7.8.10.

  Three Imp cases submit values that the wire cannot carry: a metadatum over 64 bytes,
  and duplicate certificates, which an `OSet` drops. For these the test checks the
  rule's verdict on the value and also that the decoder rejects the bytes. Haskell's
  decoder rejects them too: `decodeMetadatum`, and `decodeOSet` =
  `decodeSetLikeEnforceNoDuplicates`.

  Seven more cases that run at Conway were first left out as `disableInConformanceIt`,
  which only turns off the post-submit conformance hook (Shelley/ImpTest.hs:836-842), so
  Haskell runs them (found in the wave V review). They are transcribed now, with
  Haskell's expectations (18 tests): Shelley `UtxowSpec.hs` :40 "Valid Witnesses"
  (accepted) and :47 "InvalidWitnessesUTXOW" (`InvalidWitnessesUTXOW [aliceVKey]`), with a
  Byron key, its bootstrap address and `makeBootstrapWitness`; Alonzo `Valid.hs` :102
  "Validating MINT script" (accepted) and :107 "Not validating MINT script"
  (`submitPhase2Invalid_`), V1 to V3; Babbage `Invalid.hs` :67 "MalformedScriptWitnesses"
  and :80 "MalformedReferenceScripts" (`malformedPlutus = PlutusBinary "invalid"`, each
  failure alone with its script hash) and :125 "Use a collateral output" (`IsValid
  False` accepted; the collateral consumed, its return at index `length outputs`), V2
  and V3. `submitPhase2Invalid_` is transcribed whole: the `IsValid True` transaction
  fails with one `ValidationTagMismatch Phase2Valid (FailedUnexpectedly _)`, compared by
  constructor because the description carries the script's own bytes, then the same
  transaction with `IsValid False` is accepted. One mutant per case is killed: bootstrap
  witnesses not counted as key hashes, bootstrap signatures not verified, minting
  scripts not needed, minting scripts not collected for phase 2, each malformed-script
  check dropped, and the collateral return not added.

  Seven mutants of the Alonzo and Babbage validators are all killed: redeemer order,
  supplemental datums, received datums, the PV 11 integrity gate, reference scripts in
  `babbageMissingScripts`, native script validation and `UnspendableUTxONoDatumHash`.
* **The short-signature class.** A signature or key one byte short or long goes through
  the oracle in the M7.4.21 gate corpus and the transaction mutation corpus. Haskell
  refuses these at decode, and so does vibe (`test_tx_corpus.py`,
  `test_tx_differential.py`). The N2C half waits on m7.8.10.
* **The integrity hash on preview.** For all 908 transactions of the M7.4.25 preview
  window, vibe's `mkScriptIntegrity` hash equals the on-chain one, which is Haskell's
  because `checkScriptIntegrityHash` passed. 659 of them are Plutus transactions: 582
  use V2, 77 use V3, all at PV 10, and the parameters are the same on both sides of the
  window's epoch boundary. The rows are frozen in
  `tests/conformance/vectors/ledger/integrity-preview/`, written by
  `vibe.tools.conformance.integrity_preview`, and
  `tests/conformance/differential/tx/test_integrity_preview.py` recomputes them when
  the preview inputs are set. When the preimage drops the datums, `--check` fails.
  The window holds no PlutusV1 spend; the devnet transaction chain's V1 spend covers it.

All three items are met against Haskell, so the module is verified (wave V; the held-off
row of the seven cases is done).

**Scripts provided by a spent output (LTX-10, the close-out).** `getBabbageScriptsProvided`
takes the reference scripts of `referenceInputs ∪ inputs`, and no frozen transaction took
a needed script from an output it *spends*. `vibe.tools.conformance.scripts_provided_cases`
builds four signed devnet transactions on the gate corpus's derived states, judged by the
pinned e7 ledger oracle at PV 10 and 11 and frozen in
`tests/conformance/vectors/ledger/scripts-provided/`: a PlutusV3 spend and a native mint
whose script sits only in a spent planted output's reference script (both accepted), the
mint with that output as a reference input (accepted), and the mint with the script
nowhere (`MissingScriptWitnessesUTXOW`). vibe's mempool gives Haskell's stage, TxId and
bytes on all eight (`test_scripts_provided_haskell.py`). A `get_babbage_scripts_provided`
that drops the spending inputs now fails the Plutus spend. On the native mint that mutant
is equivalent, in Haskell too: UTXOW's missing-script check reads its own
`getReferenceScripts` of the same union (`sRefs`, Babbage Rules/Utxow.hs:354-369), and a
native script outside `ScriptsProvided` is only not evaluated.

**The whole error of the min-fee cases (M7.4.8d, gap G2).** The min-fee freeze
(`tests/conformance/vectors/ledger/min-fee/`, e5 oracle) holds Haskell's whole
`ApplyTxErr` for each of its 34 cases, but its test read only `FeeTooSmallUTxO` and
`BabbageOutputTooSmallUTxO`. `tests/conformance/differential/tx/test_min_fee_full_error.py`
now runs every case through the node's mempool (`addTx` for a local client, the
`GateCorpusMempoolSink` path, the N2C encoder at `CardanoNodeToClientVersion19`) and
through the library `applyTxWithFullValidation` (the `CorpusLibrarySink` path), on
Haskell's own tick of the devnet-conway snapshot to slot 1350 (the corpus's
`mempool_start`, whose UTxO is the snapshot's table) with the case's outputs added. All
34 errors are Haskell's byte for byte on both paths, envelope included. The largest is
cardano-ledger's Conway golden `tx.cbor`: 61 failures (19 from CERTS, 23 from GOV, 15
from UTXOW and UTXO, three from LEDGER itself and the MEMPOOL rule's unelected-voter
text), among them `MissingVKeyWitnessesUTXOW` over 13 key hashes (`getConwayWitsVKeyNeeded`,
Conway/UTxO.hs:172-196). A failing case names each top-level constructor that differs.

What that one vector tells apart is pinned in the test: a needed-witness source is
told apart when it alone adds a key Haskell reports missing, and only five do (the
stake-pool voter, the required signer, the spent input, the tag-2 and tag-11
delegations). Dropping the stake-pool voter from `voterWitnesses` changes exactly the
`MissingVKeyWitnessesUTXOW` item on both paths. The tag-7 registration and the DRep
voter share their key with the tag-8 deregistration, the committee voter shares its key
with a delegation, and the pool owner is the pool's own key, which the transaction
signs. So G2's tag-7, committee-voter, DRep-voter and pool-owner sub-cases needed their
own Haskell answers.

**G2, G7 and C-04 in the gate corpus (M7.4.21d).** Generator version 3 of the gate corpus
(`tests/conformance/differential/tx/corpus/README.md`, "Generator version 3") gives each of
them transactions whose only fault is the sub-case: an unsigned tag-7 registration
(`getVKeyWitnessConwayTxCert`, Conway/TxCert.hs:836-837), unsigned committee, DRep and SPO
voters, alone and one or two of three (`voterWitnesses`, Conway/UTxO.hs:182-194), a pool
owner who does not sign (Shelley/UTxO.hs:237-244); a script-locked output spent without its
datum (`MissingRequiredDatums`, Alonzo/Rules/Utxow.hs:242) and a V1/V2 output without a datum
hash (`UnspendableUTxONoDatumHash`, :241; a V3 one is accepted, CIP-69); malformed, PV 11-only
and edge Plutus scripts in outputs and collateral returns (`MalformedReferenceScripts`,
Babbage/Rules/Utxow.hs:282) and in the auxiliary data (`InvalidMetadata`,
Shelley/Rules/Utxow.hs:453); the withdrawing purpose from a native and a PlutusV3 script
account (the redeemer at the `Ord AccountAddress` index, or at the wire position, which
Haskell refuses with `MissingRedeemers` and `ExtraRedeemers`) and the proposing purpose (a
guardrails policy without its script, `MissingScriptWitnessesUTXOW`). One freeze with the
pinned e7 image judged them: 811 rows (with the setup transaction that creates the
script-locked outputs and registers the script accounts) at PV 10 and PV 11. Each kind
reaches its rule in Haskell's answer (`test_the_version_3_kinds_reach_their_rules_in_haskells_answers`).
vibe gives Haskell's stage, TxId and `ApplyTxError` bytes on every one through the library
`MEMPOOL`, the consensus instance and the node's `MempoolImpl`, and Haskell's
`MsgAcceptTx`/`MsgRejectTx` bytes through the node's LocalTxSubmission server; the post-state
is Haskell's on the accepted kinds' first three cases. No finding. Dropping any one of the
G2 sources from vibe's `getConwayWitsVKeyNeeded` makes vibe differ from Haskell on every
case of its kind (`test_the_g2_kinds_kill_a_needed_witness_mutant`).

Held off, with owners: the `ConwayContextError` CBOR inside `BadTranslation`
(m7.8.10). Done since: the CBOR of `MissingRedeemers` for a certifying purpose (m7.1.9's
`ConwayTxCert` encoder; Haskell's `ApplyTxError` bytes on the 48 scripts-needed cases
that report one), the UTXO rule and the `UtxoEnv`/`AlonzoStAnnTx` types (m7.4.9a),
the Plutus scripts with context for phase 2 (m7.4.9b), the ledger-level differential
sink (m7.4.21).

### Block bodies: BBODY, the LEDGERS fold and `applyBlock` (m7.4.22)

Conway's BBODY is one STS transition, `bbodyTransition` (Conway/Rules/Bbody.hs:288-330)
followed by Alonzo's (Alonzo/Rules/Bbody.hs:177-217), which calls Shelley's two body
checks (Shelley/Rules/Bbody.hs:250-295). LEDGERS is an embedded sub-rule, injected
into the BBODY class: since m7.4.25 the default is Conway's, Shelley's LEDGERS fold
over M7.4.21's LEDGER (`conway_ledgers()`, Conway/Era.hs:243).

```mermaid
flowchart TB
    subgraph CB["Conway bbodyTransition"]
        A["HeaderProtVerTooHigh<br/>(Mainnet only)"] --> B["BodyRefScriptsSizeTooBig<br/>(totalRefScriptSizeInBlock, 1 MiB)"]
    end
    subgraph AB["Alonzo bbodyTransition"]
        C[WrongBlockBodySizeBBODY] --> D[InvalidBodyHashBBODY] --> E["LEDGERS fold<br/>LEDGER per tx, TxIx 0.."] --> F["TooManyExUnits<br/>(sum of getTotalExUnits)"] --> G["incrBlocks<br/>(issuer's key hash)"]
    end
    B --> C
```

| vibe | Haskell |
|---|---|
| `eras.conway.rules.bbody.BBODY`, `make_conway_bbody(ledgers, ref_script_size)` | `instance STS (BBODY ConwayEra)`, `Embed LEDGERS BBODY` (Conway/Rules/Bbody.hs:250-341) |
| `eras.conway.rules.bbody.ConwayBbodyPredFailure` (six classes, CBOR tags 0-5) | `ConwayBbodyPredFailure` and its `EncCBOR` (Conway/Rules/Bbody.hs:106-145) |
| `eras.conway.rules.bbody.total_ref_script_size_in_block` | `totalRefScriptSizeInBlock` (Conway/Rules/Bbody.hs:371-384) |
| `eras.conway.rules.bbody.tx_seq_block_body` | `txSeqBlockBodyL` of `AlonzoBlockBody` (Alonzo/BlockBody/Internal.hs) |
| `eras.alonzo.rules.bbody.bbody_transition`, `validate_ex_units`, `TooManyExUnits` | `bbodyTransition`, `validateExUnits`, `AlonzoBbodyPredFailure` (Alonzo/Rules/Bbody.hs:65-217) |
| `eras.shelley.rules.bbody.validate_block_body_size`, `validate_block_body_hash`, `BbodyEnv`, `ShelleyBbodyState` | Shelley/Rules/Bbody.hs:86-107, 250-295 |
| `eras.shelley.rules.ledgers.LEDGERS`, `make_ledgers(ledger, mk_st_ann_tx)` | `ledgersTransition` (Shelley/Rules/Ledgers.hs:203-232) |
| `eras.shelley.block_body.incr_blocks`, `core.slot.is_overlay_slot`, `slot_to_epoch_boundary` | `incrBlocks` (Shelley/BlockBody/Internal.hs:296-314), Slot.hs:93-130 |
| `eras.alonzo.tx.get_total_ex_units` | `getTotalExUnits` (Alonzo/Tx.hs:330-331) |
| `eras.shelley.api.validation.apply_block`, `apply_block_either`, `apply_block_either_no_events`, `apply_block_no_validation` | `applyBlock*`, `applyBlockNoValidaton` (Shelley/API/Validation.hs:88-183) |
| `eras.shelley.api.validation.mk_bbody_env`, `update_new_epoch_state` | `mkBbodyEnv`, `updateNewEpochState` / `updateNES` (Validation.hs:210-229) |
| `eras.shelley.api.validation.chain_checks`, `pparams_to_chain_checks_pparams` | `chainChecks`, `pparamsToChainChecksPParams` (Chain.hs:40-81) |

Every check accumulates; the interpreter prepends, so the failure list is newest first.
A sub-rule's failures are prepended one by one (small-steps Extended.hs:733), so the
LEDGERS failures of a block come out in transaction order, ahead of BBODY's own.
`BlockTransitionError` holds that `NonEmpty` list and has no CBOR (none in Haskell
11.2.4). The checks whose inputs cost something (the reference-script total, the
execution-unit sum) are computed only when the predicate runs, so `ValidateNone`
(`apply_block_no_validation`) skips them as Haskell's laziness does.

The block's transactions are decoded once per BBODY run, and only for a body that has
any: each one is put back together from its four segments' original bytes and decoded
with Conway's transaction decoder, so TxIds and sizes come from the original bytes
(EVID-MISS-3).

Evidence (`tests/conformance/differential/block/test_bbody_differential.py`, against
the frozen e5 `apply_block` verdicts):

- all 108 `body_indefinite` cases give Haskell's `BlockTransitionError`, compared as
  `Show` text (`InvalidBodyHashBBODY` then `WrongBlockBodySizeBBODY`);
- on all 12 `foreign_body` cases, with LEDGER stubbed out, BBODY's hash and size
  failures are the end of Haskell's list and every LEDGERS failure comes before them;
  with the default LEDGERS (since m7.4.25) the list has Haskell's length, BBODY's two
  closing it;
- BBODY accepts the valid blocks, and the `BlocksMade` it builds from each Haskell
  snapshot to the end of that epoch equals the `nesBprev` of the next snapshot (three
  epochs).

Intra-block double spends and excess execution units
(`tests/conformance/differential/block/test_bbody_cases.py`, frozen by
`python -m vibe.tools.conformance.bbody_cases --freeze` with the pinned e7 image in
`tests/conformance/vectors/block/bbody-cases`): blocks of the 11.2.4 transaction chain
with their header kept and their body edited, so only the ledger can reject them.
`double_spend` (blocks 1 to 5) repeats every transaction, as the Shelley Imp
`LedgersFailure` does; `ex_units_*` (block 2, the Plutus block) raises redeemer units to
`maxBlockExUnits` in memory, one over it, and over it in steps across two transactions.
On all 8 vibe gives Haskell's `BlockTransitionError`: the same failures in the same
order (20 to 30 LEDGERS failures on the repeated Plutus block, `TooManyExUnits` first
where the sum is over the limit and absent at it), BBODY's own failures as Haskell's
`Show` text, every `BadInputsUTxO` with Haskell's inputs, and every `FeeTooSmallUTxO`
with Haskell's required fee, which is computed over the transaction's real size on the
block path (EVID-MISS-3). Mutants killed: LEDGERS not threading the state (LTX-7), `<`
for `<=` in the ex-units check, the ex-units check moved before LEDGERS, a block-path
transaction size of 0. Haskell answers with `Show` text: `BlockTransitionError` itself
has no `EncCBOR` (Shelley/API/Validation.hs:231-252), though its failures have one
(Conway/Rules/Bbody.hs:132-145), and the oracle returns the text. So the comparison is
constructor by constructor, down to each leaf failure, plus every failure's payload
(the wave V review's `test_vibe_failure_payloads_are_haskells`): each hash and number of
Haskell's text, in order, LEDGERS's nested failures included (values, collateral deltas,
integrity hashes, redeemer purposes, credentials, ex-units, sizes), is vibe's. It kills a
fifth mutant the other block tests missed: `ValueNotConservedUTxO` with consumed and
produced swapped. Constructor names inside a payload were not compared at first; since
M7.0.11f a credential's constructor (`KeyHashObj` or `ScriptHashObj`) and a `Network`
(`Mainnet` or `Testnet`, as in `WrongNetworkInTxBody`'s supplied and expected) are, and
sets sort in Haskell's derived `Ord` (constructor order first). Since M7.0.11f the same argument comparison is part of
`compare_verdicts` itself (`haskell_atoms` / `vibe_atoms`, moved from this test into
`blockdiff.py` and widened to byte strings, byte arrays, bare hashes and rationals),
so every block-differential case, header errors included, compares its arguments, and
each failure's constructor spine must be Haskell's down to the leaf, not a prefix of it.

The preview replay of m7.4.25 (1,211 blocks from a db-analyser snapshot A to the next
one, B, across the epoch 1038/1039 boundary, every block through `tickThenApply` with
`ValidateAll`, vibe's end state byte-equal to B) is the card's no-false-reject replay;
it runs this BBODY and the LEDGERS fold on 621 blocks with transactions, intra-block
chains among them.

Unit tests (`packages/vibe-cardano/tests/ledger/eras/conway/test_bbody_rule.py`)
transcribe the Imp `BbodySpec`s with their file:line: Shelley `WrongBlockBodySizeBBODY`
(:28-41), `InvalidBodyHashBBODY` (:43-56) and `LedgersFailure` (:58-69, with a stub
LEDGER; with the real one in the oracle cases above), Alonzo `enforces
ppMaxBlockExUnits` (:94-122), Conway `BodyRefScriptsSizeTooBig` (:43-84), `... with
reference scripts in the same block` (:86-120, PV 11), `totalRefScriptSizeInBlock`
(:122-190, all six transactions) and the collateral-return case (:195-240), and the
CBOR of every constructor, and Alonzo's `succeeds with eight Plutus scripts` (:49-91,
transcribed in wave V). `disableInConformanceIt` only turns off the post-submit
conformance hook (Shelley/ImpTest.hs:836-842), and Conway runs that case for PlutusV1 to
V3 through `Babbage.spec` and `Alonzo.spec` (Conway/Imp.hs:55, Babbage/Imp.hs:36,
Alonzo/Imp.hs:32-34). The transcription registers an `evenRedeemerNoDatum` script
credential, then submits through LEDGER, as `withTxsInBlock_` does, the case's ten
transactions: an output to `alwaysFailsWithDatum` and its phase-2-invalid spend, the
same for `alwaysSucceedsWithDatum` and a valid spend, a failing and a passing mint, a
zero withdrawal with redeemer 1 (invalid) and 0, and the `UnRegTxCert` with redeemer 1
(invalid) and 0, the last four at `maxTxExUnits` (Imp's parameters, Alonzo/ImpTest.hs:435-444,
because the devnet's per-transaction memory limit is above its block limit). The ten go
into one block that the real Conway BBODY and LEDGERS apply on the state before them.
Haskell's answer is success, and vibe's BBODY accepts the block, its LEDGERS fold leaving
the UTxO the ten submissions left (V1, V2, V3). Four mutants are killed: the block path
ignoring the IsValid indices, and certifying, withdrawing or minting scripts not needed.

Held off, with owners: the TPraos BBODY of the Shelley to Alonzo eras (not in scope).
Done since: Conway's LEDGER (`conway_ledgers()`, M7.4.21's) is BBODY's default LEDGERS,
and the block's UTxO keys reach the state before BBODY through the glue's stowed
tables (both m7.4.25, below); the reference-script size of an in-state `CompactTxOut`
is handled since M7.4.21. Nothing on the live path calls BBODY before checkpoint C2.

### Conway LEDGER, MEMPOOL and the mempool API (m7.4.21)

`vibe.cardano.ledger.eras.conway.rules.ledger` is Conway's LEDGER and
`...rules.mempool` its MEMPOOL; `vibe.cardano.ledger.api.mempool` is the Shelley
`API.Mempool` the node's mempool will call. All at cardano-ledger 8af7a3a9.

```mermaid
flowchart TD
    A["apply_tx / reapply_tx<br/>(API/Mempool.hs:230-474)"] --> M["MEMPOOL<br/>(Mempool.hs:96-143)"]
    M -->|"inputs all spent: ConwayMempoolFailure"| X[reject]
    M --> L["LEDGER<br/>(Ledger.hs:335-451)"]
    L --> T["treasury value, ref-script size,<br/>withdrawals (PV 10+), accounts"]
    T --> C[CERTS] --> G[GOV] --> W["UTXOW (old CertState)"] --> U[UTXO] --> S[UTXOS]
```

| vibe | Haskell |
|---|---|
| `rules.ledger.ConwayLedgerPredFailure` (nine classes, tags 1-9), `enc_conway_ledger_pred_failure` | `ConwayLedgerPredFailure`, `EncCBOR` (Ledger.hs:121-131, 236-255) |
| `rules.ledger.validate_treasury_value`, `validate_ref_script_size`, `validate_withdrawals_delegated`, `test_incomplete_and_missing_withdrawals` | Ledger.hs:453-498; Shelley Ledger.hs:356-374 |
| `rules.ledger.LEDGER`, `conway_ledger_transition_trc`, `conway_mk_st_ann_tx`, `conway_ledgers` | `instance STS (LEDGER ConwayEra)`, `conwayLedgerTransitionTRC`, the `Embed`s (Ledger.hs:297-611); `mkAlonzoStAnnTx` (Alonzo.hs:127-170) |
| `rules.mempool.MEMPOOL`, `mempool_transition` | Mempool.hs:67-177 |
| `api.mempool.ApplyTxError.to_cbor`, `apply_tx`, `reapply_tx`, `apply_tx_with_full_validation`, `reapply_validated_tx`, `mk_mempool_env`, `mk_mempool_state` | Shelley API/Mempool.hs:169-474, Conway.hs:48-57 |
| `eras.mary.value.MaryValue` | `MaryValue` and its CBOR (Mary/Value.hs:354-362, 613-741) |

Evidence: the 500 frozen apply_tx vectors (cardano-node 11.2.4, oracle image
`sha256:cc147188...`) run through `apply_tx_with_full_validation` in order: 218
accepted, 275 rejected with byte-identical `ApplyTxError` CBOR, 7 refused by the
decoder first; no disagreement (`tests/conformance/test_ledger_apply_tx_vectors.py`,
`tests/conformance/differential/tx/test_tx_differential.py`). The Imp `LedgerSpec` and
`MempoolSpec` are transcribed on the real devnet state with signed transactions
(`packages/vibe-cardano/tests/ledger/eras/conway/rules/`). The consensus golden
`ApplyTxErr_Conway` is reproduced inside its era envelope. `tests/ledger/test_pv_gates.py`
audits every protocol-version gate of the rules against the Haskell sources.

The gate corpus (`tests/conformance/differential/tx/corpus/`, 11,916 transactions judged by
11.2.4's `applyTx` at a PV 10 and a PV 11 state; frozen first with oracle image
`sha256:f75505101b61…` at 11,105, and since M7.4.21d with the pinned e7 image
`sha256:b6c7702c…`, which gave the same answers on those 11,105) runs through the same entry
point in `test_tx_corpus.py`:

| | PV 10 | PV 11 |
|---|---|---|
| reach `applyTx`, judged by vibe | 8,607 (4,371 accepted, 4,236 rejected) | 8,607 (4,495 accepted, 4,112 rejected) |
| disagreements (stage, TxId or `ApplyTxError` bytes) | 0 | 0 |
| post-`applyTx` `NewEpochState` frozen and equal, byte for byte | 278 | 287 |
| undecodable (the decoder agrees on all) | 2,759 | 2,759 |
| refused by `txMeasure` (the node mempool's, M7.8.9) | 120 | 120 |
| PlutusV3 kinds, run with M7.4.9b's phase 2: agree, but `plutus_extra_redeemer`'s one `BadTranslation` payload encoder, a strict xfail on M7.8.10 (PLU-1, 20 cases) | 430 | 430 |

The adversarial review of m7.4.21 mutated the rules (25 mutants: the sub-rule order, the
environments of GOV and UTXOW, MEMPOOL's `whenFailureFree`, each LEDGER check and its
boundary, the failure tags and their order, the PV gates, the DRep-expiry updates, the
reapply version test) and added what it took for a test to fail on each: generator version 2
of the corpus (the reference-script limit to the byte, a DRep, a pool and a hot key that
register and vote in one transaction, an account registered or unregistered next to a
proposal returning to it, several LEDGER failures at once, `is_valid` false without a
script), Haskell's post-`applyTx` state for three accepted cases of every kind, and unit
tests for what the mempool cannot show. Consensus's `txMeasure` refuses a transaction over
the 200 KiB reference-script limit before `applyTx`, so LEDGER's own `<=` and its check
order (treasury before reference scripts) are pinned in
`packages/vibe-cardano/tests/ledger/eras/conway/rules/test_ledger.py`; the corpus's seeded
DRep already sits at `computeDRepExpiry`, so the voting-expiry update is pinned there too.

Every class of the corpus agrees, the 37 m7.0.9 mutation kinds and the short-signature
class among them. `reapplyValidatedTx` is checked against the same verdicts: at the same
version it gives `applyTx`'s state; a `ValidatedTx` made at one version and reapplied at the
other is validated in full and gets Haskell's verdict and error bytes at that version.
Measured locally (one process, the corpus mix of the 7,526 transactions judged before the
review added 270), one
`apply_tx_with_full_validation` takes 1.8 ms on average, 11.8 ms at p99 and 55 ms at worst
(a transaction with 110 KB of native reference scripts, decoded from the UTxO by `getReferenceScripts` in both the scripts-provided annotation and UTXOW, as in Haskell).

Removed with it: the flat legacy validators `ledger/{shelley,allegra_mary,alonzo,babbage,conway}.py`,
their `*_types.py` and their tests (no live caller).

Measured on the devnet host (M7.4.21, 2026-12-28, `infra/devnet/scripts/applytx_timing.sh`
through `devnet-run --exclusive`; results and every file in `infra/devnet/results/m7.4.21/`):
the 8,206 gate-corpus cases per protocol version that reach Haskell's `applyTx` (the Plutus
kinds included, `plutus_extra_redeemer`'s 20 left out for PLU-1), on the same states on both
sides. Haskell is the pinned e7 oracle (`sha256:b6c7702c…`), timed per `apply_tx` request
round trip (transport floor 0.08 ms median); vibe is the library `MEMPOOL` path at commit
`f9545681`, decode, `apply_tx_with_full_validation` and `ApplyTxError.to_cbor`. Both sides
gave the frozen verdict on every case. At PV 10, Haskell: median 0.329 ms, p90 0.498, p99
1.246, max 26.7; vibe: median 1.173 ms, p90 1.575, p99 32.8, max 121.1 (PV 11: Haskell
0.328/0.544/1.048/34.3, vibe 1.178/1.597/32.9/119.8). vibe is 3.6 times slower per case at
the median; its tail is the transactions near the 200 KiB reference-script limit (up to
121 ms, where Haskell averages 0.5 to 1.2 ms on those kinds and takes 1.7 ms at worst). This
is the gate corpus's mix, not the rework plan's timing gate (a worst-case transaction, and
the preview/preprod mix): that gate, in M7.4.21's acceptance, is not met by this run and is
still to be measured with full `applyTx` at M7.8.9 and at the C2 rehearsal.

Held off, with owners: `ApplyTxError.from_cbor` (m7.8.10, the only reader); the mempool state of
a node whose gov state is in the state store (m7.8.9); the Shelley-era
`ApplyTxErr` golden (pre-Conway rules are not ported). LEDGERS/BBODY's default LEDGER
is Conway's since m7.4.25. Nothing on the live path calls these rules before checkpoint C2
(M7.8.9).

### The Shelley ledger glue: how ChainSel and LedgerDB call the ledger (m7.4.25)

`vibe.cardano.consensus.shelley.ledger.ShelleyEraLedger` is the `IsLedger`, `ApplyBlock`
and `GetBlockKeySets` instance of `ShelleyBlock` (ouroboros-consensus-cardano
`Shelley/Ledger/Ledger.hs`, 11.2.4): the one place where consensus hands a block to the
ledger rules. Conway's (`CONWAY_LEDGER`) is registered in the hard fork combinator's
`_REAL_ERA_LEDGERS`; it replaces 3.13b's reapply-only placeholder as a whole (no
per-rule enablement). The placeholder survives only as a test fake,
`vibe.cardano.testing.fakes.era_ledger.EnvelopeOnlyEraLedger`, for tests whose blocks are
headers only.

ChainSel's `validateFork` and the LedgerDB's replay both go through the LedgerDB's
`ApplyBlock` dictionary (`storage.ledger_db.ext_ledger.ExtLedgerApplyBlock`), which reads
the block's keys from the tables first:

```mermaid
sequenceDiagram
    participant C as ChainSel validateFork / LedgerDB replay
    participant F as Forker (LedgerDB tables)
    participant X as ExtLedgerApplyBlock
    participant E as extended (ExtLedgerState)
    participant H as HFC ledger
    participant S as ShelleyEraLedger (Conway)
    participant L as TICK / BBODY / LEDGERS
    C->>X: get_block_key_sets(blk)
    X->>S: getBlockKeySets = neededTxInsForBlock
    C->>F: read the block's keys
    F-->>C: values (ValuesMK)
    C->>X: tick_then_apply / tick_then_reapply(blk, state, values)
    X->>E: apply_chain_tick (tables forgotten)
    E->>H: extendToSlot, tick the current era
    H->>S: applyChainTickLedgerResult
    S->>L: TICK (applyTickNoEvents)
    S-->>H: ticked state, emptyLedgerTables
    E-->>X: ticked ExtLedgerState + ledger view + ticked header state
    X->>X: applyDiffForKeys(values, keys, tick diffs)
    X->>E: apply_block / reapply_block
    E->>H: match the block's era (WrongEra)
    H->>S: applyBlockLedgerResultWithValidation(ValidateAll / ValidateNone)
    S->>L: stow values, BBODY (LEDGERS per tx), unstow
    L-->>S: NewEpochState' or BlockTransitionError
    S-->>H: new state (tip, shelleyAfterVoting, values after) or Left
    H-->>E: or HardForkLedgerErrorFromEra
    E->>E: then validateHeader (ledger first)
    E-->>X: ExtLedgerState' or ExtValidationErrorLedger / Header
    X-->>C: state without tables + diff (calculateDifference)
```

| vibe | Haskell (11.2.4 pins) |
|---|---|
| `consensus.shelley.ledger.ShelleyEraLedger.apply_chain_tick_ledger_result` | `applyChainTickLedgerResult` (Shelley/Ledger/Ledger.hs:541-577) |
| `...apply_block_ledger_result_with_validation`, `_apply_helper` | `applyBlockLedgerResultWithValidation` (:600-611), `applyHelper` (:639-721) |
| `...apply_block_ledger_result` | `applyBlockLedgerResult = defaultApplyBlockLedgerResult` (:613; Ledger/Abstract.hs:151-159) |
| `...reapply_block_ledger_result`, `ShelleyReapplyException` | `reapplyBlockLedgerResult` (:615-616; Ledger/Abstract.hs:161-171), `ShelleyReapplyException` (:629-637) |
| `...get_block_key_sets`, `ledger.eras.block.needed_tx_ins_for_block` | `getBlockKeySets` (:618-627), `neededTxInsForBlock` (cardano-ledger Block.hs:90-109) |
| `ledger.eras.conway.tx_body.all_inputs_tx_body` | `babbageAllInputsTxBodyF` (Babbage/TxBody.hs:228-236; Conway/Tx.hs:96) |
| `consensus.shelley.mempool.get_transaction_key_sets` | `getTransactionKeySets` (Shelley/Ledger/Mempool.hs:219-223) |
| `consensus.shelley.ledger.era_shelley_block` | `shelleyBlockRaw`, `mkShelleyBlock` (Shelley/Ledger/Block.hs:158-180) |
| `consensus.hardfork.combinator.ledger._REAL_ERA_LEDGERS`, `era_ledger` | the type-directed instance choice of `HardForkBlock` (`apply`, HardFork/Combinator/Ledger.hs:298-314) |
| `consensus.ledger.extended.tick_then_apply_ledger_result` / `_reapply_` (tables) | `tickThenApplyLedgerResult` / `tickThenReapplyLedgerResult` (Ledger/Abstract.hs:202-242) |

What each step does:

- **Tick.** `SL.applyTickNoEvents` (TICK, m7.4.24) on the `NewEpochState`, whose gov
  state is typed first when it is not already (the snapshot loader types a Conway one
  at load since M7.4.3b; a store-held one gets its typed view; Haskell's is always a
  `ConwayGovState`). The tip is kept; `shelleyAfterVoting` resets to 0 when the
  slot is in a later epoch than the tip (`isNewEpoch`); the ticked tables are
  `emptyLedgerTables`, because only blocks and era translations change the UTxO.
- **Apply.** `applyHelper`: the values handed in (the block's keys, as the LedgerDB read
  them) are stowed into `utxosUtxo`, BBODY runs under the caller's policy, and the
  UTxO after the block is unstowed as the new state's tables. The new tip is the
  block's; `shelleyAfterVoting` counts the block when its slot is at or after the voting
  deadline `subSlots (2 * stabilityWindow) startOfNextEpoch`, a `Word64` subtraction
  that wraps when the window is longer than the epoch (the devnet's 500-slot epochs and
  300-slot window: in epoch 0 the deadline wraps and no block counts; from epoch 1 it is
  before the epoch's first slot and every block counts, as Haskell's stored snapshots
  show, 13 blocks at slot 1812). A
  `BlockTransitionError` is the era's `Left`; the HFC wraps it as
  `HardForkLedgerErrorFromEra`, `applyHelper` as `ExtValidationErrorLedger`.
- **Reapply.** The HFC reapplies through the same function under `ValidateNone` (and
  raises its own `error` on a `Left`); the era's own `reapplyBlockLedgerResult` throws
  `ShelleyReapplyException`.
- **Keys.** `neededTxInsForBlock`: every transaction's spending, collateral and reference
  inputs, less those created by the block's own transactions. A raw `CardanoBlock` is
  decoded at the era's `eraProtVerLow`.
- **Events.** None: the glue always runs the no-events path (gap entry "the consensus
  ledger glue computes no ledger events", docs/specs/gaps/ledger.md).

Only Conway has rules. Shelley to Babbage raise `NotImplementedError` naming DEFER-LOW
(rework plan, "Pre-Conway full STS sets"); Byron is `ByronBlockNotSupported`.
`ShelleyLedgerError` and its codec, which the card names, do not exist at the pin: the
era's `LedgerErr` is `SL.BlockTransitionError`, which has no CBOR (the disk codec at
Shelley/Ledger/Ledger.hs:773-868 is the ledger *state*'s, ported by m7.3.12).

Evidence:

- `packages/vibe-cardano/tests/consensus/test_shelley_ledger_glue.py` (20 tests, on the
  frozen m7.0.11a Haskell devnet vectors): from Haskell's slot-0 snapshot, blocks 1 to 40
  (the first of epoch 1) end in Haskell's `ExtLedgerState`, byte for byte, through both
  `tick_then_apply` and `tick_then_reapply`; the tick, the tip, the deadline count and
  its wrap, stow and unstow, the `Left` on Haskell's `body_indefinite/1` verdict path,
  reapply under `ValidateNone`, the key sets of every block form. Eight source mutations
  of these decisions (TICK skipped, reapply validating, a swallowed `Left`, same-block
  outputs kept, reference inputs dropped, values not handed to the block, the transition
  never reset, `>` for `>=`) each fail a test.
- The Haskell `ExtLedgerState` differential over the whole frozen chain and every case
  is part B's (m7.4.25-apply-block-differential, `test_block_differential.py`). Run
  through the registered glue during the build: 108/108 blocks byte-equal in both modes
  across three epoch boundaries, and all 659 verdicts agree.
- `tests/conformance/differential/block/test_era_ledger_matches_haskell.py`: part B's
  per-block replay in both modes, the epoch-boundary blocks by name and db-analyser's
  stored snapshots, over both frozen chains (below).
- Acceptance (3), a devnet chain whose blocks carry transactions
  (`tests/conformance/vectors/block/devnet-conway-tx-chain/`, 504 KB, with
  `tx-chain-verdicts.jsonl`, 379 cases, 300 KB). `infra/devnet/scripts/tx_block_chain.py`
  runs, inside the pinned `vibe-devnet-init:11.2.4` image with no network, a peerless
  cardano-node 11.2.4 that forges with all three pools' credentials
  (`--bulk-credentials-file`) and sends it 16 transactions over node-to-client
  LocalTxSubmission, built with `cardano-cli conway transaction build-raw` and judged by
  the node's own mempool. Blocks 1 to 5 of its 63 carry them: two genesis payments, a
  payment and a mint spending outputs of the same block's first transaction, a
  native-script multi-asset mint and a later burn, a native-script spend, PlutusV1
  (datum hash), V2 and V3 (inline datum, validity intervals) spends with collateral, a V3
  spend through a reference script, two `IsValid = False` transactions whose collateral
  is taken (one with a collateral return and total collateral), stake and DRep
  registration, a stake-and-vote delegation, a zero withdrawal and metadata. The chain
  crosses two epoch boundaries (epochs 0 to 2); db-analyser stored the ledger after the
  first block, after the last transaction block (slot 171) and at slots 746, 1214 and
  1462. Frozen with e5 by `python -m vibe.tools.oracle.block_vectors --run <out> --chain
  devnet-conway-tx-chain` (the Haskell control: `apply_block` reaches all four later
  snapshots' tips and digests); `--check` recomputes it byte for byte. Through
  `ExtLedgerApplyBlock` every one of the 379 cases agrees with Haskell
  (`test_ledger_sink_verdicts[*-devnet-conway-tx-chain]`), all 63 blocks reach Haskell's
  six digests in `tick_then_apply` and `tick_then_reapply`, and vibe's `state` and
  `tables` files equal db-analyser's at all four slots in both modes. The tests also
  check that the chain is what it claims: the transactions are in the blocks' bodies, the
  Plutus witnesses, reference inputs and `IsValid = False` flags are there, every
  transaction block has a non-empty key set and UTxO diff (the empty ones have neither),
  block 1's key set leaves out the outputs of its own first transaction, and each
  `IsValid = False` transaction removes only its collateral and creates its collateral
  return at `TxIn txId 1`. The rejected duplicates and orphans of transaction blocks fail
  in LEDGERS first, as Haskell's `applyHelper` runs the ledger before the header envelope
  (Ledger/Extended.hs:288-301): `BadInputsUTxO`, `ValueNotConservedUTxO`,
  `ExtraneousScriptWitnessesUTXOW`, `DelegateeDRepNotRegisteredDELEG`,
  `ConwayWdrlNotDelegatedToDRep`, each failure list in Haskell's order.
- `tests/conformance/differential/block/test_preview_replay.py` (acceptance (1) and (2)):
  a snapshot-to-slot replay, frozen on the Haskell side by
  `python -m vibe.tools.oracle.replay_vectors` with the pinned e5 oracle (per block: slot,
  hash, block number, transaction count and, on the digested blocks, the `ExtLedgerState`
  and UTxO digests; the meta holds the SHA-256 of every input file and the control, the
  oracle's end state against db-analyser's own `--store-ledger` snapshot). vibe loads
  snapshot A (it re-encodes to A's files), runs every block through
  `ExtLedgerApplyBlock` in `tick_then_apply` and, separately from A, in
  `tick_then_reapply`, compares each block's tip and digests with Haskell's, and at the end
  compares its encoded `state` and `tables` files with db-analyser's snapshot B byte for
  byte. Three instances:
  - **devnet** (always on): the frozen m7.0.11a chain from its slot-0 snapshot to
    db-analyser's 1812 snapshot, 108 blocks over epochs 0 to 3, the `ExtLedgerState`, UTxO
    and whole `NewEpochState` digests after every block (`vectors/block/devnet-replay`).
    Both modes agree on every block and at B. A test checks that this freeze and the
    m7.0.11a one are the same Haskell states.
  - **tx-chain** (always on; acceptance (3) to the letter, "a devnet run with an NES digest
    after every block"): the transaction chain above from db-analyser's snapshot at its
    first block (slot 95) to its 1462 snapshot, 63 blocks over epochs 0 to 2 with the 16
    transactions in blocks 1 to 5, frozen with e5 and `--nes-every 1`
    (`vectors/block/tx-chain-replay`; the Haskell control, the oracle's `tickThenApply`
    from slot 95 against db-analyser's 1462 snapshot, agrees on all 11 fields, and
    `--check` reproduces the freeze). After every block vibe's `ExtLedgerState`, UTxO and
    whole `NewEpochState` (`EncCBOR (NewEpochState era)` with its UTxO) hash to Haskell's,
    in both modes, and at the end its `state` and `tables` files are the 1462 snapshot's.
    Haskell's UTxO digest changes on exactly blocks 1 to 5, so the incremental `UtxoDigest`
    follows real block diffs here; a changed frozen NES digest at block 2 (the Plutus and
    `IsValid = False` block) is reported at that block.
  - **preview** (gated on `VIBE_PREVIEW_DB`, `VIBE_PREVIEW_SNAPSHOT_A`,
    `VIBE_PREVIEW_SNAPSHOT_B`): db-analyser 11.2.4 `--in-mem` snapshots A = 89735034
    (replayed from genesis) and B = 89771093 (`--analyse-from A --store-ledger B`, which
    is `tickThenReapply`: `LedgerReapply` unless `--full-ledger-validation`,
    app/DBAnalyser/Parsers.hs:193-200), 1,211 Conway blocks across the epoch 1038 to 1039
    boundary at slot 89,769,600, 908 transactions in 621 blocks, 543 blocks with Plutus
    scripts (`vectors/block/preview-replay`, digests only: the blocks' slots, hashes and
    transaction counts, and the SHA-256 of every input file). The first freeze was
    e5's: the oracle replays A to B with `tickThenApply` and digests its state at 51
    blocks (every 25th, the epoch-1039 block at slot 89,769,600, the first and the last),
    and its end state equals db-analyser's B on all 11 control fields (tip, the six
    digests, NES, epoch, and the state file). *Re-frozen in M7.0.11c (2026-12-28)* with
    the pinned amd64 e7 image on the devnet host (`preview_replay_devnet.sh`:
    `replay_vectors --ext-digest --nes-every 25`, then `--check`): Haskell's
    `ExtLedgerState` digest after every one of the 1,211 blocks (`apply_block`'s
    `ext_digest`, equal to `digests`' on the 51 scheduled blocks), the whole
    `NewEpochState` digest at 49 blocks, and the same control, now with the end NES; it
    reproduces e5's freeze on every digest that one had. The freeze took 110 minutes. e5's `digests` op encodes the whole
    2.8-million-entry UTxO, measured at about 20 s and 6 GB a call (2.8 GB resident after
    `load_snapshot`), so the freeze runs with `--rts "-c -M5g"`, about 6 GB of container
    memory to itself and about 52 minutes; it digests every 25th block rather than every
    block for that reason (held off below).

Preview replay (acceptance (1) and (2)). From A, all 1,211 blocks are accepted in both
`tick_then_apply` and `tick_then_reapply`, every block's tip is the ImmutableDB's, and at
at each of the 51 blocks Haskell digested vibe's `ExtLedgerState` and UTxO digests are
Haskell's, and at the end vibe's `state` and `tables` files are db-analyser's B files byte for byte
(14,415,469 and 524,980,625 bytes) in both modes. So 1,211 blocks of `tick_then_reapply`
(more than the card's 1,000) end in exactly the state `db-analyser --store-ledger` wrote,
and `tick_then_apply`, which runs every Plutus script, ends there too. A scratch run that
digested vibe's state after every block found the two modes equal at every block.
Against the M7.0.11c e7 re-freeze the same test compares more (2026-12-28): vibe's
`ExtLedgerState` digest equals Haskell's after every one of the 1,211 blocks, and its
whole `NewEpochState` (the UTxO included) equals Haskell's at all 49 NES-digested blocks,
in both modes.

The acceptance evidence was reviewed by mutation: 29 one-line mutants of the key sets,
the glue's stow and unstow, the diff plumbing (`diff`, `_block_diffs`, the sink's
`apply_diff`, `UtxoDigest`), the `IsValid = False` collateral path (collateral removal,
the collateral return and its `TxIn` index, the collateral fee, the `IsValid` branch), the
system-start fix and the replay tool (block range, chunk selection, input checks, row
matching, digest schedule, end-file and digest comparisons). Every one fails a test except
three: `diff` dropping changed values (equivalent: a UTxO entry's value never changes
under its key), the `collect.py` system-start wrap removed (equivalent while
`system_start_posix_seconds` takes the bare `datetime` too), and `PassedUnexpectedly`
disabled, which the block evidence cannot see (above, held off) and the M7.4.9b UTXOS
vectors catch.

One disagreement surfaced on both acceptance runs, the tx chain and the preview
replay, and is fixed at both ends: vibe raised `AttributeError` (in `slotToPOSIXTime`)
on the first Plutus transaction with a validity interval, which Haskell accepts.
LEDGERS reads `systemStart` from `Globals` (Shelley/Rules/Ledgers.hs:211), a
`SystemStart` newtype over `UTCTime` in Haskell (BaseTypes.hs:793, cardano-slotting
Time.hs:61), but vibe's `Globals.system_start` is the bare `datetime` and the TxInfo's
slot-to-POSIX translation took only a `SystemStart`. M7.4.9b's evaluator seam
(`ledger.eras.alonzo.plutus.collect.ConwayPlutusEvaluator`) now wraps it, and
`system_start_posix_seconds` (ledger/core/plutus/tx_info.py) now takes either, so any
other consumer of the `Globals` value is covered too. The m7.4.9b vectors had no
validity interval, so nothing reached the translation before. LEDGERS and the mempool
both pass the `Globals` value, so the mempool path would have crashed the same way.
Regression tests:
`packages/vibe-cardano/tests/plutus/ledger/test_collect.py::test_evaluator_takes_the_globals_system_start`
and `packages/vibe-cardano/tests/plutus/ledger/test_tx_info_helpers.py`.

Cost, measured on the devnet and on preview (one process, pure Python):

| | devnet (108 blocks, 9 UTxO entries) | preview (1,211 blocks, 2.8 M UTxO entries) |
|---|---|---|
| load A (`state` + `tables`) | 0.2 s | 18 s, 2.9 GB |
| apply a block (`ExtLedgerApplyBlock`, incl. the table diff) | 1.7 ms validate, 0.6 ms reapply | 86 ms mean (p99 0.25 s, max 0.64 s) in either mode |
| `ExtLedgerState` digest | under 1 ms | 0.43 s |
| UTxO digest (incremental `UtxoDigest`) | under 1 ms | 20 s to build, 0.51 s per digest |
| whole replay with a digest after every block | 1.4 s, 125 MB peak | 21 min validate, 25 min reapply; 5.3 GB peak |

The gated test digests only the 51 blocks Haskell digested, so a preview run is mostly the
load and the block applications: about 3 minutes per mode, 4.3 GB peak.

The glue is checked against Haskell's own ledger states, not against our expectations.
The m7.0.11a block differential replays a real 11.2.4 devnet chain, forged by
db-synthesizer and frozen with the pinned e5 ledger oracle, through the exact entry point
ChainSel and the LedgerDB use: `ExtLedgerApplyBlock`, with the forker's restricted-table
contract (the block's keys read from the UTxO table, the diff written back), through the
hard fork combinator to the Conway era ledger and the real TICK, BBODY and LEDGERS rules.
Of 659 cases, all 659 agree with Haskell. All 108 blocks, with tickThenApply and with
tickThenReapply, reach Haskell's ExtLedgerState encoding and UTxO table byte for byte
after every block, across three epoch boundaries. At db-analyser's three stored
snapshots, vibe's state and tables files equal Haskell's byte for byte. Every rejection
matches down to the era error: a flipped KES signature, a duplicate, an orphan, an
indefinite-length body, and a swapped body with real preview Plutus transactions. For the
last two, Haskell's full list of failures matches in Haskell's order (for the swapped
body, the eight LEDGERS failures followed by BBODY's hash and size checks). The second
frozen chain, `devnet-conway-tx-chain`, covers blocks whose transactions change the UTxO,
and the preview replay adds a real network's blocks, Plutus scripts included, and an epoch
boundary (both above). The devnet hard-fork chain adds the PV 10 to 11 boundary
(M7.4.23, "The devnet hard fork"): there the Haskell side is db-analyser's snapshots,
not the oracle.

*Done in M7.0.11c:* Haskell's `ExtLedgerState` after *every* preview block and a preview
`NewEpochState` digest at every 25th block (the e7 re-freeze above); vibe's replay gives
both in `tick_then_apply` and in `tick_then_reapply` (`test_preview_replay.py`, gated on
the preview inputs; 14 minutes for both modes). Held off: a mempool vector with a Plutus
transaction that has a validity interval (the path the system-start fix also repairs);
ledger events. *Done in M7.0.11g:* a block that Haskell rejects because an
`IsValid = False` transaction's scripts pass (`PassedUnexpectedly` through BBODY). A
node's mempool never forwards such a transaction, so the block is hand-built:
`flag_invalid_script_passes` and `flag_invalid_no_scripts` of the block-only cases,
frozen from the pinned e7 `apply_block` at PV 10 and 11. vibe gives Haskell's
`ValidationTagMismatch Phase2Invalid PassedUnexpectedly` (testing guide, "Block-only
transaction outcomes"). Nothing on the live path calls the glue before checkpoint C2: wiring it
into ChainSel and the LedgerDB is M7.6.9d / M7.7.12c.

### Legacy ledger removal (m7.4.26)

The ledger's pre-rework code, deleted once nothing on the node's path imported it
(VNODE-538, finding EPOCH-21). Since the M7.6.9d ChainDB cutover the node validates blocks
only through ChainSel's `validateFork`, which runs the ported rules (BBODY > LEDGERS >
LEDGER > CERTS > CERT > DELEG, POOL and GOVCERT; TICK, NEWEPOCH, EPOCH, SNAP and POOLREAP at
the boundaries), and the LedgerDB `initialize` restores the ledger and header state from
the newest snapshot that loads. A walk of the static import graph from
`vibe.cardano.node.run`, function-local imports included, reached none of the files below,
and a grep found no importer in any `src` package.

```mermaid
flowchart LR
    subgraph deleted["Deleted by M7.4.26"]
        D1["ledger/delegation.py<br/>lenient certificate path"]
        D2["ledger/shelley_delegation.py<br/>DelegationState"]
        D3["ledger/stake_credential.py<br/>cred_stakes upkeep"]
        D4["consensus/snap.py<br/>legacy SnapShots ring"]
        D5["consensus/epoch_boundary.py<br/>StakeSnapshot"]
        D6["sync/mithril.py<br/>positional decoders, anchor marker"]
    end
    subgraph live["The live path since M7.6.9d"]
        L1["eras/conway/rules/certs, cert, deleg, govcert<br/>eras/shelley/rules/pool"]
        L2["eras/shelley/rules/snap, pool_reap<br/>core/state/snapshots, stake"]
        L3["LedgerDB initialize<br/>consensus/ledger/snapshot.py"]
    end
    D1 -.replaced by.-> L1
    D2 -.replaced by.-> L1
    D3 -.replaced by.-> L2
    D4 -.replaced by.-> L2
    D5 -.replaced by.-> L2
    D6 -.replaced by.-> L3
```

| Deleted | Haskell counterpart, as ported |
|---|---|
| `ledger/delegation.py` (`apply_block_certs`, `apply_certs_from_block_body`, `diff_states`, `compute_pool_stake_distribution`) | `conwayCertsTransition` (Conway/Rules/Certs.hs:200), `conwayDelegTransition` (Conway/Rules/Deleg.hs:182), `poolTransition` (Shelley/Rules/Pool.hs:209): `eras/conway/rules/{certs,cert,deleg,govcert}.py`, `eras/shelley/rules/pool.py` |
| `ledger/shelley_delegation.py` (`DelegationState`, `promote_future_pools`) | `DState`, `PState` (State/CertState.hs:163, :238) and the future-parameter promotion in `poolReapTransition` (Shelley/Rules/PoolReap.hs:131-166): `core/state/cert_state.py`, `eras/shelley/rules/pool_reap.py` |
| `ledger/stake_credential.py` (`extract_stake_credential`, `apply_utxo_deltas`) | `addInstantStake` (State/Stake.hs:195): `core/state/stake.py` |
| `consensus/snap.py` (`take_mark_snapshot`, `rotate_snapshots`, `mark_pool_distr`) | `snapTransition` (Shelley/Rules/Snap.hs:75-104), `calculatePoolDistr` (State/SnapShots.hs:647): `eras/shelley/rules/snap.py`, `core/state/snapshots.py` |
| `consensus/epoch_boundary.py` (`StakeSnapshot`) | `SnapShot` (State/SnapShots.hs:316): `core/state/snapshots.py` |
| `sync/mithril.py` `bootstrap_protocol_params`, `bootstrap_delegation_state` (positional `legacy_cbor` reads, pycardano `PoolParams`) and `write/read/ensure_mithril_anchor` | `readExtLedgerState` (Storage/LedgerDB/Snapshots.hs:383-414) and `initialize` (Storage/LedgerDB/API.hs:532-637): `consensus/ledger/snapshot.py`, `storage/ledger_db/api.py`; the anchor marker has no counterpart |

Their tests went with them: `tests/ledger/{test_conway_certs,test_delegation_state,
test_stake_credential}.py`, `tests/consensus/test_snap_rotation.py` and
`tests/sync/{test_mithril_pool_params,test_mithril_snapshot_marker}.py`.
`consensus/journal.py` and `consensus/rewards.py`, also named in the plan, were already
gone (M7.6.9d and M7.4.14).

**Kept.** `sync/mithril.py`'s `bootstrap_ext_ledger_state`, for the legacy tools and the
ledger-view vectors until M7.8.18 deletes it. The module's nonce bootstrap
(`bootstrap_praos_nonce`, `_extract_nonce_fields`, its last `legacy_cbor` use) was deleted
by M7.3.14b, so `sync/mithril.py` is off `legacy_cbor`. The pycardano dependency (Elder's fork) and the `vendor/pycardano`
submodule, which is the source of the frozen Haskell-oracle vectors
(`test/resources/haskell/ledger_oracle/`) and sits at the same commit as the dependency's
git rev (`tests/conformance/test_vendor_pins.py`, Elder's ruling of 2026-12-29).

**Guards.** The pycardano allowlist (`tests/contracts/test_core_types_facade.py`) lost its
nine m7.4.26 entries (ceiling 18 to 9). EVID-11's stake-total retirement now lists
`test_snap_rotation.py` and `consensus/snap.py` as deleted, and its strict xfail is gone.

**What is left in `ledger/` on pycardano or `cbor2`.** Only `ledger/byron.py` imports
pycardano (`pycardano.address.Address`; M7.4.27, DEFER-LOW). No file under `ledger/`
names `cbor2`. Twenty other files name pycardano only in docstrings and comments: they
describe the fork's wire types (`Tx`, `TxBody`, `TxOut`, `TxIn`, `Credential`, the
witness set), which they reach through the facade `vibe.cardano.core_types`.

**EPOCH-M1's live verdict.** Split by Elder's ruling (a) of 2026-12-29. Blocks: closed
here. A block with a certificate that DELEG refuses gets Haskell's answer: case `orphan/4`
of `tests/conformance/vectors/block/tx-chain-verdicts.jsonl` (line 13), which Haskell 11.2.4
rejects with `DelegateeDRepNotRegisteredDELEG` then `StakeKeyNotRegisteredDELEG` under
`ConwayCertsFailure (CertFailure (DelegFailure ...))`, gets the same error path and both
failures in order through `ExtLedgerApplyBlock`, the entry point ChainSel's `validateFork`
calls (`test_block_differential.py::test_ledger_sink_verdicts[devnet-conway-tx-chain-orphan]`).
Transactions: M7.8.9, where an invalid-certificate transaction through LocalTxSubmission is
compared with Haskell's `ApplyTxErr` bytes.

## Library Recommendations
*To be populated during Phase 1 analysis (M1.8)*

## Test Strategy
*To be populated during Phase 1 analysis (M1.8)*

## Phase Assignment
**Implementation Phase:** 3–5
