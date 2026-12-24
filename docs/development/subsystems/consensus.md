# Consensus / Ouroboros Praos

## Overview
Leader election via VRF, KES key evolution, tip selection, chain growth. The consensus layer ensures everyone agrees on the chain. Separates block *selection* (consensus) from block *contents* (ledger).

## Governing Specs
| Spec Source | Key Sections |
|-------------|-------------|
| Ouroboros Praos/Genesis papers, ouroboros-consensus report | See [specs index](../../specs/index.md) |

## Haskell Package Structure
ouroboros-consensus (1,973 src functions), ouroboros-consensus-protocol (73 functions), ouroboros-consensus-cardano (852 functions). Key namespaces: `Ouroboros.Consensus.Protocol` (129), `Ouroboros.Consensus.HardFork` (369).

## Module Decomposition
- Protocol state machine (Praos, Genesis)
- Chain selection (SelectView, LedgerView)
- Leader check (VRF)
- KES key evolution
- Hard fork combinator (multi-era): era index, history (`Summary`/`Qry`/`EpochInfo`), the `HardForkState` telescope, `ExtLedgerState`, protocol parameters and the blockchain clock. Contracts at their final paths since M7.3.0b; see the [consensus reference](../../node-reference/cardano/consensus/index.md#hard-fork-and-time-contracts-m730b). The `HardForkState` telescope (disk codecs, `reconstructSummary`, `extendToSlot`, `WrongEra`), `ShelleyLedgerState` and the Shelley/Byron transition rules are implemented since M7.3.12 ([reference](../../node-reference/cardano/consensus/index.md#the-hard-fork-telescope-m7312)); era translations follow in M7.3.15
- Forecasting (ledger views for header validation)

## Contracts

The Praos and header-validation side of consensus is built against nine
contract modules (m7.3.0a). Each copies its Haskell module's records,
constructors and functions under the same names in snake_case, with
`NotImplementedError` stubs that name the plan module that fills them in. A
test (`packages/vibe-cardano/tests/consensus/test_praos_contracts.py`) reads
the vendored 11.2.4 Haskell sources and fails if a field, constructor or export
drifts, or if a docstring's line citation stops pointing at the Haskell name
it quotes.

```mermaid
flowchart LR
    subgraph contracts["Praos and header contracts (m7.3.0a)"]
        ABS["protocol/abstract<br/>ConsensusProtocol, ChainOrder, SelectView"]
        COM["protocol/praos_common<br/>comparePraos, PraosCanBeLeader"]
        PR["protocol/praos<br/>PraosState, PraosValidationErr, views"]
        LD["protocol/leader<br/>checkIsLeader, checkLeaderNatValue"]
        HK["protocol/hotkey<br/>HotKey, KESInfo"]
        HV["header_validation<br/>HeaderState, validateHeader, HeaderStateHistory"]
        SB["shelley/block<br/>ShelleyHeader, envelopeChecks"]
        SI["shelley/integrity<br/>verifyBlockIntegrity"]
        FC["forecast<br/>Forecast, ledgerViewForecastAt"]
    end
    COM --> ABS
    PR --> COM
    LD --> PR
    SB --> PR
    SI --> SB
    FC --> PR
    ChainSync["ChainSync client"] --> HV
    ChainSync --> FC
    ChainSel["ChainDB / ChainSel"] --> HV
    ChainSel --> SB
    Forge["forge loop"] --> LD
    Forge --> HK
    Forge --> SI
```

| vibe module | Haskell module | Filled in by |
|---|---|---|
| `consensus/protocol/abstract.py` | `Ouroboros.Consensus.Protocol.Abstract` (+ `Config.SecurityParam`) | m7.3.5 |
| `consensus/protocol/praos.py` | `Ouroboros.Consensus.Protocol.Praos`, `Ouroboros.Consensus.Protocol.Praos.Views` | m7.3.3 (state, tick, reupdate), m7.3.9 (KES/VRF checks), m7.3.10 (forging fields), m7.3.11 (views), m7.3.15 (TPraos translation) |
| `consensus/protocol/praos_common.py` | `Ouroboros.Consensus.Protocol.Praos.Common` | m7.3.5 (chain order), m7.3.10 (credentials) |
| `consensus/protocol/leader.py` | `checkIsLeader`/`meetsLeaderThreshold` (`…Protocol.Praos`), `Cardano.Protocol.TPraos.BlockHeader` (`checkLeaderNatValue`), `Cardano.Ledger.NonIntegral` (`taylorExpCmp`) | m7.3.6 |
| `consensus/protocol/hotkey.py` | `Ouroboros.Consensus.Protocol.Ledger.HotKey` | m7.3.10 |
| `consensus/header_validation.py` | `Ouroboros.Consensus.HeaderValidation`, `Ouroboros.Consensus.HeaderStateHistory` | m7.3.8 |
| `consensus/shelley/block.py` | `Ouroboros.Consensus.Shelley.Ledger.Block` (+ `.Ledger.Protocol`, `.Protocol.Praos`, `.Protocol.EnvelopeChecks`) | m7.3.5 (views), m7.3.8 (wrappers, envelope, `blockMatchesHeader`) |
| `consensus/shelley/integrity.py` | `Ouroboros.Consensus.Shelley.Ledger.Integrity` | m7.3.8 |
| `consensus/forecast.py` | `Ouroboros.Consensus.Forecast`, `LedgerSupportsProtocol` (Praos instance) | m7.3.11 |

Consumers unit-test against `FakeHeaderValidator`
(`vibe.cardano.testing.fakes.header_validation`): it replays verdicts recorded
from golden headers and refuses any header it has no verdict for. A test that
uses it never counts as verified against Haskell.

`block_matches_header`, `verify_block_integrity` and `verify_header_integrity`
belong to m7.3.8 (rework plan §2.3 #9), because the storage modules that check
block integrity on open wait on them.

Chain order has two parts, as in Haskell. `prefer_candidate` (`preferCandidate`)
decides whether to switch, and it is not transitive in Conway (restricted VRF
tiebreaker). The total order (`compare_select_view`, `compare_tiebreaker_views`)
only sorts candidates for prioritisation, as ChainSel and BlockFetch do.

Python names differ from Haskell in two places. `HeaderError`'s constructor
`HeaderEnvelopeError` is `HeaderEnvelopeFailure` in Python, because the name
`HeaderEnvelopeError` is the envelope-error type. `ShouldSwitch` the type is
`ShouldSwitchOutcome`, and `ShouldSwitch` the constructor keeps its name. The
KES agent (`PraosCredentialsAgent`, `mkDynamicHotKey`) is NEW and not mirrored.

`PoolInfo`, the interim stake entry the node publishes to `stake_tvar`, now
lives in `consensus/snap.py`; the ledger's `PoolDistr` replaces it when
m7.3.8 wires header validation.

## PraosState (m7.3.3)

`consensus/protocol/praos.py` holds the chain-dependent state of Praos as one
record, `PraosState`, with Haskell's eight fields and its CBOR
(`instance Serialise PraosState`, Praos.hs:298-337):

| Field | Set by |
|---|---|
| `praos_state_last_slot` | `reupdate_chain_dep_state`: the slot of the last header |
| `praos_state_ocert_counters` | `reupdate_chain_dep_state`: `hashKey` of the issuer's cold key to its opcert number |
| `praos_state_evolving_nonce` | `reupdate_chain_dep_state`: `evolving ⭒ vrfNonceValue` of every header |
| `praos_state_candidate_nonce` | `reupdate_chain_dep_state`: the evolving nonce, until the randomness stabilisation window before the epoch end |
| `praos_state_epoch_nonce` | `tick_chain_dep_state` at an epoch boundary: `candidate ⭒ lastEpochBlock` |
| `praos_state_previous_epoch_nonce` | `tick_chain_dep_state` at an epoch boundary: the old epoch nonce |
| `praos_state_lab_nonce` | `reupdate_chain_dep_state`: the previous header hash |
| `praos_state_last_epoch_block_nonce` | `tick_chain_dep_state` at an epoch boundary: the LAB nonce |

```mermaid
flowchart LR
    S0["PraosState"] -->|"tick_chain_dep_state(slot)<br/>is_new_epoch: rotate epoch nonces"| T["TickedPraosState"]
    T -->|"reupdate_chain_dep_state(header view)<br/>evolve, maybe candidate, LAB, counter"| S1["PraosState"]
```

The randomness stabilisation window comes from `mk_praos_params(era, ...)`:
`ceiling (3k/f)` for Babbage and `ceiling (4k/f)` for Conway and Dijkstra, as
`protocolInfoCardano` sets it (Cardano/Node.hs:627-641, 731-741; see the
[gap entry](../../specs/gap-analysis.md#consensus-the-candidate-nonce-freezes-3kf-slots-before-the-epoch-end-in-babbage-4kf-from-conway)).

Evidence (`packages/vibe-cardano/tests/consensus/test_praos_chain_dep_state.py`):

- the `PraosState` in the vendored `ChainDepState_*` and `ExtLedgerState_*`
  goldens and in the two devnet db-analyser 11.2.4 snapshots decodes and
  re-encodes byte for byte;
- 44 mutated encodings get the verdict, and the re-encoding, that the 11.2.4
  ledger oracle gives (`vibe.tools.oracle.praos_state_vectors`);
- preview `PraosState` values written by Haskell nodes, with the original
  headers between them (`tests/fixtures/praos/preview`), are reproduced byte
  for byte: inside an epoch, across an epoch boundary, and across the Babbage
  and the Conway window cut-offs.

This is a library: the running node still keeps its nonces in
`consensus/praos_state.py` and `consensus/nonce.py` until the module that
wires `PraosState` into the ChainDB and LedgerDB (after checkpoint C2)
replaces them and their JSON cache.

## Library Recommendations
*To be populated during Phase 1 analysis (M1.8)*

## Test Strategy
*To be populated during Phase 1 analysis (M1.8)*

## Phase Assignment
**Implementation Phase:** 4
