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
- Hard fork combinator (multi-era): era index, history (`Summary`/`Qry`/`EpochInfo`), the `HardForkState` telescope, `ExtLedgerState`, protocol parameters and the blockchain clock. Contracts at their final paths since M7.3.0b; see the [consensus reference](../../node-reference/cardano/consensus/index.md#hard-fork-and-time-contracts-m730b). The `HardForkState` telescope (disk codecs, `reconstructSummary`, `extendToSlot`, `WrongEra`), `ShelleyLedgerState` and the Shelley/Byron transition rules are implemented since M7.3.12 ([reference](../../node-reference/cardano/consensus/index.md#the-hard-fork-telescope-m7312)); the era translations (`CanHardFork`: ledger states, PBFT/TPraos/Praos protocol states, cross-era forecast bounds) since M7.3.15 ([reference](../../node-reference/cardano/consensus/index.md#the-era-translations-m7315)). The blockchain clock (`hardForkBlockchainTime`) and the header-in-future check are implemented as a library since M7.3.17a ([reference](../../node-reference/cardano/consensus/index.md#the-hard-fork-clock-and-the-header-in-future-check-m7317a)); since M7.3.17b (built 2026-12-29, C2 cutover train) the node runs on the clock (`hardForkBlockchainTime` built in `runWith`'s order, the forge loop on `knownSlotWatcher`) and `slot_arithmetic.py` is deleted; the ChainSync in-future check is wired by M7.13.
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
        BI["byron/integrity<br/>verifyBlockIntegrity (Byron)"]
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
| `consensus/protocol/praos.py` | `Ouroboros.Consensus.Protocol.Praos`, `Ouroboros.Consensus.Protocol.Praos.Views` | m7.3.3 (state, tick, reupdate), m7.3.9 (KES/VRF checks), m7.3.10 (forging fields), m7.3.11a (`forecastToPraosLedgerView`, TPraos → Praos `translateLedgerView`), m7.3.15 (TPraos `translateChainDepState`) |
| `consensus/protocol/praos_common.py` | `Ouroboros.Consensus.Protocol.Praos.Common` | m7.3.5 (chain order), m7.3.10 (credentials) |
| `consensus/protocol/leader.py` | `checkIsLeader`/`meetsLeaderThreshold` (`…Protocol.Praos`), `Cardano.Protocol.TPraos.BlockHeader` (`checkLeaderNatValue`), `Cardano.Ledger.NonIntegral` (`taylorExpCmp`) | m7.3.6 |
| `consensus/protocol/hotkey.py` | `Ouroboros.Consensus.Protocol.Ledger.HotKey` | m7.3.10 |
| `consensus/header_validation.py` | `Ouroboros.Consensus.HeaderValidation`, `Ouroboros.Consensus.HeaderStateHistory` | m7.3.8a |
| `consensus/hardfork/combinator/block.py` | `Ouroboros.Consensus.HardFork.Combinator.Block` (`OneEraTipInfo`, `distribAnnTip`, `BasicEnvelopeValidation (HardForkBlock xs)`, `GetHeader (HardForkBlock xs)`) | m7.3.8a, m7.3.8d (`blockMatchesHeader` for Byron), m7.3.8e (`getHeader`) |
| `consensus/shelley/block.py` | `Ouroboros.Consensus.Shelley.Ledger.Block` (+ `.Ledger.Protocol`, `.Protocol.Praos`, `.Protocol.EnvelopeChecks`) | m7.3.5 (views), m7.3.8a (header accessors and fields), m7.3.8b (`EnvelopeError`, `envelopeCheck`, `envelopeChecks`, `additionalEnvelopeChecks`), m7.3.8c (block wrappers, `pHeaderHash`, `pHeaderBodyHash`, `blockMatchesHeader`) |
| `consensus/shelley/integrity.py` | `Ouroboros.Consensus.Shelley.Ledger.Integrity` (+ `verifyHeaderIntegrity` of `.Protocol.Praos`) | m7.3.8b (`verifyHeaderIntegrity`, Praos), m7.3.8c (`verifyBlockIntegrity`, the TPraos `verifyHeaderIntegrity`) |
| `consensus/byron/integrity.py` | `Ouroboros.Consensus.Byron.Ledger.Integrity` (+ `validateView` of `.Ledger.PBFT`, `verifyDSIGN` of `.Crypto.DSIGN`, `ByronConfig` of `.Ledger.Config`) | m7.3.8d (`verifyHeaderSignature`, `verifyHeaderIntegrity`, `verifyBlockIntegrity`) |
| `consensus/byron/serialisation.py` (`block_matches_header`), `ledger/eras/byron/chain/block/validation.py`, `ledger/eras/byron/chain/merkle.py`, `ledger/eras/byron/signing.py` | `Byron.Ledger.Block` (`blockMatchesHeader`); cardano-ledger `Cardano.Chain.Block.Validation` (`validateHeaderMatchesBody`), `.Block.Proof`, `.UTxO.TxProof`, `.Common.Merkle`, `Cardano.Crypto.Signing.Tag`/`.Signature` (`verifySignatureRaw`) | m7.3.8d (`abobMatchesBody`, `recoverTxProof`, `recoverHashedBytes`, the Merkle root, sign tags, the measured `CC.verify` rules) |
| `consensus/hardfork/combinator/basics.py` | `Ouroboros.Consensus.HardFork.Combinator.Basics` (`completeConsensusConfig'`, `completeLedgerConfig'`, `distribTopLevelConfig`) | m7.3.8b |
| `consensus/forecast.py` | `Ouroboros.Consensus.Forecast`, `LedgerSupportsProtocol` (Praos instance) | m7.3.11a (`Forecast` and its bounds, `crossEraForecastBound`, `protocolLedgerView`, the view at the tip) |
| ~~`node/kernel.py` (`NodeKernel.ledger_view`, `set_ext_ledger_state`)~~ `node/forge_loop.py` (`get_ledger_view`, `get_ticked_chain_dep_state`), `consensus/hardfork/combinator/ledger.py` (`ledger_view_forecast_at`) | `Ouroboros.Consensus.NodeKernel.Forge.getLedgerView`, `getTickedChainDepState`; the hard fork `ledgerViewForecastAt` | m7.3.11b (the live ledger view, on one held `ExtLedgerState`); since M7.6.9d the forecast of the forker's ledger state at `bcPrevPoint` ([gap](../../specs/gaps/consensus.md#consensus-the-forge-loops-ledger-view-is-the-forecast-from-the-ledger-state-at-bcprevpoint)) |
| ~~`node/kernel.py` (`NodeKernel.leader_stake_unproven`), its call in `node/forge_loop.py`~~ | ~~none: a deliberate divergence from `getLedgerView` / `checkIsLeader`~~ | m7.3.16c; deleted in M7.6.9d with the genesis seed ([gap](../../specs/gaps/consensus.md#consensus-the-forge-fails-closed-when-its-leader-check-stake-is-not-the-ledgers), closed) |
| `protocol/tpraos/api.py` | `Cardano.Protocol.TPraos.API` (`TPraosLedgerView`) | m7.3.11a |
| `consensus/hardfork/cardano/node.py` (`protocol_info_cardano`, `mk_init_ext_ledger_state_cardano`, `seed_initial_stake_snapshots`) | `Ouroboros.Consensus.Cardano.Node` (`protocolInfoCardano`, `mkInitExtLedgerStateCardano`, `seedInitialStakeSnapshots`), `HardFork.Combinator.Embed.Nary.injectInitialExtLedgerState` | m7.3.16 (the genesis `ExtLedgerState` of an empty-DB start) |

Consumers unit-test against `FakeHeaderValidator`
(`vibe.cardano.testing.fakes.header_validation`): it replays verdicts recorded
from golden headers and refuses any header it has no verdict for. A test that
uses it never counts as verified against Haskell.

`consensus/block/real_point.py` holds `RealPoint` (`Ouroboros.Consensus.Block.RealPoint`,
m7.3.0a): the point of a real block, never genesis, with its CBOR codec. Its
goldens in `packages/vibe-cardano/tests/consensus/test_real_point.py` are derived
by hand from the Haskell encoder, so they are supporting tests only. The
Haskell artifact is VNODE-637's oracle table: the `encode_real_point`,
`decode_real_point` and `decode_snapshot_envelope` ledger-oracle ops
(`infra/ledger-oracle/src/LedgerOracle/RealPoint.hs`) answer `encodeRealPoint`,
`decodeRealPoint`, `encodeWithOrigin` of it, and the LedgerDB snapshot
envelope whose old format reads the tip with `decodeWithOrigin
(decodeRealPoint decodeHash)`. The ops are first in the pinned e4 image. The
table was frozen on 2026-12-28 from the pinned amd64 e7 build on the devnet
host (198 rows, `golden/real_point.oracle.jsonl`), and vibe agrees on every row.

`block_matches_header`, `verify_block_integrity` and `verify_header_integrity`
belong to plan module 3.8 (rework plan §2.3 #9), because the storage modules
that check block integrity on open wait on them. Elder split 3.8 into three
parts (2026-12-24): 3.8a (generic `HeaderValidation`, VNODE-570), 3.8b (the
Praos envelope checks, the per-era hook and `verify_header_integrity`,
VNODE-645) and 3.8c (`block_matches_header` and `verify_block_integrity`,
after the body hash of plan module 1.12, VNODE-646). Wave O added 3.8d
(Byron's `verifyBlockIntegrity` and `blockMatchesHeader`, VNODE-747), so
that the storage modules' `nodeCheckIntegrity` covers Byron blocks and EBBs
too. All four parts are on main (PRs #248, #253, #266 and #286), and
`docs/status/m7.3.8.toml` records the module as merged (wave X). It moves to
verified once the crafted headers have been checked against a live 11.2.4
node (held below and in the milestones "Held off" table).

M7.3.1 deleted the dead duplicates this lane started from (the second
`PraosState` in `consensus/praos.py`, `chain_selection.py`, the invented
slot-keyed checkpoints, and the re-exports of `consensus/__init__.py`). The
card's literal grep gate cannot stay empty, because `chain_selection` is also
the name of the real `ChainSel` ports, so the gate is a test that checks the
deleted modules and names themselves:
`packages/vibe-cardano/tests/consensus/test_dead_code_gate.py` (wave X;
`docs/status/m7.3.1.toml`, verified).

Chain order has two parts, as in Haskell. `prefer_candidate` (`preferCandidate`)
decides whether to switch, and it is not transitive in Conway (restricted VRF
tiebreaker). The total order (`compare_select_view`, `compare_tiebreaker_views`)
only sorts candidates for prioritisation, as ChainSel and BlockFetch do.

Python names differ from Haskell in two places. `HeaderError`'s constructor
`HeaderEnvelopeError` is `HeaderEnvelopeFailure` in Python, because the name
`HeaderEnvelopeError` is the envelope-error type. `ShouldSwitch` the type is
`ShouldSwitchOutcome`, and `ShouldSwitch` the constructor keeps its name. The
KES agent (`PraosCredentialsAgent`, `mkDynamicHotKey`) is NEW and not mirrored.

The leader check reads the ledger's `PoolDistr` through the ledger view
(`getLedgerView` of `Ouroboros.Consensus.NodeKernel.Forge`, m7.3.11b). The float
`PoolInfo` map, `stake_tvar`, `NodeKernel.stake_distribution` and the
`stake_oracle.json` read are deleted. Since the M7.6.9d ChainDB cutover the stake is
the forecast's `plvPoolDistr` of the ledger state ChainSel built, so the legacy
epoch-boundary hook (`NodeKernel.rotate_snapshots` over the legacy stake copy) went
with `node/kernel.py`; its snapshot ring (`consensus/snap.py`, `mark_pool_distr`) and
`consensus/epoch_boundary.py` (`StakeSnapshot`) were deleted by M7.4.26.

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

This was first a library, beside the node's legacy nonce state in
`consensus/praos_state.py` and its JSON cache. Since the M7.6.9d ChainDB
cutover the running node keeps this `PraosState` as the `headerStateChainDep`
of the LedgerDB's `ExtLedgerState` (`HeaderValidation.hs:185-187`), and since
M7.3.14b a Mithril boot decodes it from the snapshot's `HeaderState`. The
cutover deleted the cache, and M7.3.14c deleted `consensus/praos_state.py`
once its last reader, the Mithril nonce bootstrap, was gone;
`test_dead_code_gate.py` keeps it deleted and allows no second `PraosState`.

## Header validation (m7.3.8a)

`consensus/header_validation.py` ports `Ouroboros.Consensus.HeaderValidation`
and `HeaderStateHistory`. Each Haskell type class is a protocol on the header
object, so a header carries its block type's dictionary:

| Haskell class | Python |
|---|---|
| `HasAnnTip` (`getTipInfo`, `tipInfoHash`) | `ValidateEnvelope.get_tip_info`; `ann_tip_hash` |
| `BasicEnvelopeValidation` (defaults) | `BasicEnvelopeValidationDefaults` mixin |
| `ValidateEnvelope` (`additionalEnvelopeChecks`, `OtherHeaderEnvelopeError`) | `ValidateEnvelope.additional_envelope_checks`, `other_header_envelope_error()` |
| `BlockSupportsProtocol` (`validateView`, `BlockProtocol`) | `BlockSupportsProtocol.validate_view`, `block_protocol()`, `protocol_validation_err()` |

`validate_envelope` runs Haskell's checks in Haskell's order: block number,
slot, previous hash (`GenesisHash` from `Origin`), checkpoint, then
`additionalEnvelopeChecks`. Only the associated error types become verdicts
(`OtherHeaderEnvelopeError`, `HeaderProtocolError`): any other exception, such
as a `NotImplementedError` from a stub, propagates instead of turning into a
rejection. `revalidate_header` uses `reupdateChainDepState` and skips the
envelope, as a release build of Haskell does (`assertWithMsg` is compiled out).
`HeaderStateHistory` is a tuple with an anchor, with `trim` as `anchorNewest`
and `rewind` as `splitAfterMeasure` on the slot, newest first.

The hard fork block's instances live in `consensus/hardfork/combinator/block.py`
(`OneEraTipInfo`, `distrib_ann_tip`/`undistrib_ann_tip`, `HardForkHeader`) and
`ledger.py` (`additional_envelope_checks`: `HardForkEnvelopeErrWrongEra`, then
the era's checks as `HardForkEnvelopeErrFromEra`). The NS `AnnTip` disk codec
is `serialise_disk.encode_disk_ann_tip`/`decode_disk_ann_tip`. The Shelley
header (`consensus/shelley/block.py`) has `mk_shelley_header` and the header
field accessors.

Evidence:

- `cardano/disk/AnnTip_{Shelley..Conway}` and `shelley/disk/AnnTip` decode and
  re-encode byte for byte (golden adapter), as does the `HeaderState` slice of
  `cardano/disk/ExtLedgerState_{Shelley..Conway}` and of an 11.2.4 devnet
  snapshot (`tests/consensus/test_header_validation.py`);
- the 460 headers of three Haskell-written preview ImmutableDB chunks hash to
  their secondary-index hashes and pass the generic envelope one after another;
- supporting only: crafted mutations of those headers, a port of
  `Test/Consensus/HeaderValidation.hs`'s `validateIfCheckpoint` properties,
  `HeaderStateHistory` cases and the hard fork rules
  (`test_header_state_history.py`, `test_hfc_ann_tip.py`). The Haskell verdicts
  for the mutations (a `validate_header` ledger-oracle op) are pending the
  oracle image queue;
- Haskell-answered, in CI (m7.3.8f): the block number, slot and previous-hash
  mutants of the crafted-header injector. A live 11.2.4 victim rejected them
  with `UnexpectedBlockNo (BlockNo 5) (BlockNo 1005)`, `UnexpectedSlotNo` and
  `UnexpectedPrevHash` (`infra/devnet/results/m7.3.8-injector/`), and vibe's
  `validate_header` gives the same constructor (and, for the block number, the
  same fields) on the same bytes
  (`tests/conformance/differential/block/test_injector_vibe_offline.py`; see
  the 3.8b evidence below). The checkpoint mutation has no Haskell answer.

m7.3.8b fills the per-era step: `_era_envelope_checks` builds the
`EpochInfo` the ledger view implies (`state.epoch_info_precomputed_transition_info`,
`epochInfoPrecomputedTransitionInfo`), distributes the hard fork
`TopLevelConfig` (`basics.distrib_top_level_config`: Praos `PraosParams`
completed into a `PraosConfig`, Shelley ledger `Globals` given the
`EpochInfo`, checkpoints emptied) and calls the era header's
`additional_envelope_checks`. For a Shelley-based header that is
`envelope_checks(cfg.protocol, ledger_view, raw)`: `envelopeCheck` on the
ledger view's protocol-version major, the header's original byte length and
its claimed body size. `verify_header_integrity` is the KES signature over the
re-serialised header body. Evidence for 3.8b
(`tests/consensus/test_envelope_checks.py`,
`tests/conformance/consensus/test_header_integrity_vectors.py`):

- the 460 Haskell-adopted Conway headers pass `verify_header_integrity` and
  the whole `validate_envelope` with the Praos checks plugged in;
- on the 7,000 gen-header frozen samples, `verify_header_integrity` gives the
  answer Haskell's verdicts imply for the four mutations whose verdict comes at
  or after the KES check (`NoMutation`, the two counter mutations: true;
  `MutateKESKey`: false);
- Haskell-computed, live: crafted limits and protocol versions (constructor
  and fields) and `verify_header_integrity` against the
  `envelope_checks` and `verify_header_integrity` ledger-oracle ops
  (`infra/ledger-oracle/src/LedgerOracle/Envelope.hs`) of the pinned e3 image,
  in `tests/conformance/consensus/test_envelope_oracle.py` (marker `oracle`,
  never in CI). Its answers are not committed, so CI does not compare them:
  `ObsoleteNode`, the limits' fields and the non-minimal `hbBlockNo` twin
  (KES over the re-encoded body) have no Haskell answer in CI until one
  oracle run freezes them (held, see the table below);
- Haskell-answered, in CI (m7.3.8f, audit gap G17):
  `tests/conformance/differential/block/test_injector_vibe_offline.py` runs
  vibe over the 21 cases the crafted-header injector served to a live 11.2.4
  victim and compares each with the victim's recorded answer
  (`infra/devnet/results/m7.3.8-injector/cases/*/result.json`): the verdict,
  the block rejected, the stage (decode, header, fetch or ledger, so also
  whether the block was fetched), the error constructor and the tip. The stages
  are vibe's library checks in Haskell's order
  (`vibe.tools.conformance.injector_offline`): the chain-sync client codec;
  `validateHeader` on the ledger view forecast from the parent's state, as the
  chain-sync client's `checkValid` does (`ChainSync/Client.hs:1866-1932`); the
  block-fetch client's point and `blockMatchesHeader` checks
  (`BlockFetch/Client.hs:252-261`); ChainSel's `tickThenApply`. All 21 agree:
  `HeaderSizeTooLarge` and `BlockSizeTooLarge` at the header stage, before the
  block is fetched, the swapped body and the flipped body hash as
  `BlockFetchProtocolFailureInvalidBody`, the body size + 1 as
  `WrongBlockBodySizeBBODY`, the truncated KES signature as the codec's
  `DeserialiseFailure` at byte 856, and the nine Praos constructors of the 3.9b
  cases. The same test compares vibe with the Haskell victim of the M7.3.8c
  two-victim run (`infra/devnet/results/m7.3.8c-injector/cases/haskell/`) on
  every plain-chain case with a frozen verdict: a second Haskell answer for
  the 21, and the first for `wrong_era_header` (`HardForkEnvelopeErrWrongEra`,
  the header served in Babbage's envelope), `wrong_era_block`
  (`BlockFetchProtocolFailureInvalidBody`) and `foreign_tx_ledger`
  (`LedgersFailure`, the BBODY-level constructor the run's needle names; the
  innermost ledger failure Haskell logged was not recorded). All 24 agree. The
  phased cases (forks, ties, the duplicate and rollback chains) need chain-sync
  client state and chain selection the offline judge does not model, and are
  refused by it (M7.7.13, VNODE-574). The hard fork per-era wrapping stays
  supporting only. vibe's live verdict (a vibe victim) waits for the C2
  cutover.

m7.3.8c (VNODE-646) adds the block wrappers (`mk_shelley_block`,
`get_header`, with `pHeaderHash` and `pHeaderBodyHash` for both protocol
headers), `blockMatchesHeader` over m7.1.12a's body hash, the TPraos instance
of `verifyHeaderIntegrity`, and `verify_block_integrity`. Evidence:

- primary: the 892 Shelley-based blocks of the Haskell-written preview
  ImmutableDB fixture (432 Alonzo, 460 Conway): `getHeader`'s hash is the
  secondary index's, and `blockMatchesHeader` and `verify_block_integrity`
  (129600 slots per KES period) are true on every one, as they were for the
  Haskell node that adopted them;
- the `disk/Block_*` and Alonzo `block.cbor` goldens: `blockMatchesHeader`
  true; `verify_block_integrity` true for the TPraos examples (test globals'
  20 slots per KES period) and false for Babbage and Conway, whose example
  header carries the TPraos signature over a different body
  (`translateHeader`, `Test/Consensus/Shelley/Examples.hs:258-276`); an 11.2.4
  dev build of the `verify_header_integrity` op answered false for both;
- swapped bodies (header N, body N+1): false whenever the two bodies' hashes
  differ, true when they are equal (empty bodies), which is all Haskell's
  `blockMatchesHeader` compares. The Haskell verdict on them comes from the
  `block_integrity` oracle op (`infra/ledger-oracle/src/LedgerOracle/BlockIntegrity.hs`,
  `tests/conformance/consensus/test_block_integrity_oracle.py`), first in the
  pinned e4 ledger-oracle image: vibe gives Haskell's `matches_header` and
  `integrity` on all 319 requests (the six `disk/Block_*` goldens, 105 preview
  fixture blocks, the same 105 with a KES-signature byte flipped, 103 swapped
  bodies). Devnet verification is pending;
- the m7.1.12a oracle rows whose IsValid indices are unsorted or repeated:
  Haskell throws when it forces the block (its `ShelleyBlock`, `SL.Block` and
  `abbTxs` are strict), so `mk_shelley_block` raises `AlignedValidFlagsError`
  there instead of letting the checks answer (gap entry in
  `docs/specs/gaps/serialization.md`).

m7.3.8d (VNODE-747) ports Byron's block integrity as a library:
`verify_header_signature`, `verify_header_integrity` and
`verify_block_integrity` over a `ByronBlockConfig` (protocol magic, `10 k`
epoch slots; `byron_block_config` of the Byron genesis), Byron's
`block_matches_header` (`abobMatchesBody`: the transaction Merkle root and
witness hash, the delegation and update payload hashes; EBBs always match),
and the combinator's `block_matches_header` for a Byron pair. Evidence
(`packages/vibe-cardano/tests/consensus/test_byron_integrity.py`):

- primary: the 46 Byron blocks cardano-node 11.2.4 wrote for preprod (45
  regular, 1 EBB) pass under the preprod genesis (magic 1, 21,600 epoch
  slots), and the Byron consensus goldens (disk, N2N, N2C blocks and
  headers) pass under `CC.dummyConfig` (magic 55550001, 100 epoch slots);
- 19 crafted delegate keys and signatures over preprod block 1, judged by
  db-analyser 11.2.4's full ledger validation
  (`capture_byron_dsign_db_analyser.py`,
  `tests/fixtures/haskell-db/preprod/byron-dsign-db-analyser.json`): our
  `header_signature` is Haskell's on all 19, including the eleven where
  cardano-crypto's `CC.verify` accepts what libsodium rejects (`S + L`,
  keys of order 1, 2, 4 and 8, non-canonical and mixed-order keys; gap
  entry "Byron block integrity");
- 53 rows (Haskell-written blocks, their mutations, and blocks of 2 to 17
  distinct transactions whose header proof carries our Merkle root, or a
  root with the children swapped) with the verdict that follows from
  Haskell's code for each of `matches_header`, `header_signature`,
  `header_integrity` and `integrity`; every row's `matches_header` is
  measured with ouroboros-consensus's own `blockMatchesHeader` (the pinned
  `blockfetch-client-traces` image, `capture_byron_matches_header.py`,
  `tests/fixtures/haskell-db/byron-matches-header-blockfetch.json`). Also
  the ledger's `block/Header` and `block/Body` goldens (`mkProof`), the
  exhaustive one-byte `detectCorruption` port, and the Byron pairs of the
  blockfetch-client vectors (Haskell's `blockMatchesHeader` and block
  point); 11 planted mutants are each caught;
- supporting: the live rows of the other three outputs wait for the
  oracle's Byron `block_integrity` branch (VNODE-747, oracle lane); until
  then the oracle test skips naming the card.

Byron's `TipInfoIsEBB` rules are DEFER-LOW (gap entry in
`docs/specs/gaps/consensus.md`).

## The extended ledger state (m7.3.13b, m7.3.14a)

`consensus/ledger/extended.py` ports `Ouroboros.Consensus.Ledger.Extended`:
`apply_chain_tick` (the hard fork ledger tick after `extendToSlot`, the
`protocolLedgerView` of the ticked ledger, the hard fork protocol tick with
`align`), `apply_block`/`reapply_block` (`applyHelper`: ledger rules, then
`validateHeader`, then the Peras certificate step, a no-op in 11.2.4),
`tick_then_apply`/`tick_then_reapply` and their `LedgerResult` forms, and the
generic `ExtLedgerState` codec (three fields written, two or three read).
Each era's ledger comes from the `era_ledger` registry of
`hardfork/combinator/ledger.py`: since m7.4.25 it holds Conway's
`ShelleyEraLedger` (the `ShelleyBlock` instances, see
[the ledger glue](ledger.md#the-shelley-ledger-glue-how-chainsel-and-ledgerdb-call-the-ledger-m7425));
tests whose blocks carry no real body install the test fake
`testing.fakes.era_ledger.EnvelopeOnlyEraLedger` with `with_era_ledgers`. Nothing
on a live path calls any of it before m7.6.9.

m7.3.8e (VNODE-646, CPH-M1 prep for C2) gives the extended ledger Haskell's
`getHeader` for every block shape it is handed. Haskell has one block type,
a decoded `HardForkBlock`; vibe has three, and `_get_header` maps each to the
same `HardForkHeader`:

```mermaid
flowchart LR
    R[raw CardanoBlock<br/>era block bytes] -->|decode_block at eraProtVerLow,<br/>mk_shelley_block| F
    F[HardForkBlock<br/>era_index + ShelleyBlock] -->|combinator get_header<br/>Block.hs:58-60| H[HardForkHeader<br/>ShelleyHeader + cached hash]
    D[HardForkDbBlock<br/>ChainSel] -->|get_header| H
```

The new `hardfork/combinator/block.py` `get_header` is
`HardForkHeader . oneEraBlockHeader . getHardForkBlock` (Byron's
`getHeader` for a `ByronBlock`, Shelley's for a `ShelleyBlock`). On the
Shelley-based blocks of the Haskell-written preview ImmutableDB fixture and
of the devnet Conway chain, the header's bytes are the secondary index's
header slice, it equals `decodeDiskDep` of that slice, and its hash is the
index's `headerHash` (`tests/consensus/test_ext_ledger_get_header.py`). A
raw Byron block stays DEFER-LOW (its decode needs the Byron codec config);
gap entry "`getHeader` of the extended ledger's block takes raw bytes as
well as decoded blocks".

`consensus/ledger/snapshot.py` (m7.3.14a) is the Cardano disk codec of it:
`decode_header_state`/`encode_header_state` (`[WithOrigin AnnTip,
ChainDepState]` with the hard fork `AnnTip` and `ChainDepState` disk codecs),
`decode_disk_ext_ledger_state`/`encode_disk_ext_ledger_state`, and
`decode_ext_ledger_state` for a whole LedgerDB snapshot `state` file
(`readExtLedgerState`: the `[1, ext]` envelope or the pre-versioned
`[tip, chainLength, ext]`, any other version an explicit
`UnknownSnapshotEncodingVersion`, the envelope code reused from
`storage/ledger_db/snapshots.py`). It can stream the `NewEpochState` into a
`StateStore`. The contract functions in `extended.py` delegate to it.

Evidence:

- `cardano/disk/ExtLedgerState_{Shelley..Conway}` and
  `shelley/disk/ExtLedgerState` decode and re-encode byte for byte (golden
  adapter), and each one's header state is the `ChainDepState_<era>` golden
  with an `Origin` tip; a header state with the `AnnTip_Conway` golden as its
  tip round-trips;
- the encoded `ExtLedgerState_{Shelley..Conway}` validate against the
  ouroboros-consensus disk CDDL (CDDL lane, `test_vibe_ext_ledger_state_validates`);
- the `state` file `db-analyser` 11.2.4 wrote on the Conway devnet decodes to
  the snapshot's tip (ledger tip, `AnnTip` and `PraosState` last slot all slot
  1349 and its hash) and re-encodes byte for byte; the ledger lane's reader
  (`shelley/snapshot_codec.py`) reads the same ledger and `ChainDepState`
  values from it;
- `tick_then_reapply` replays real preview Conway headers to the
  `PraosState` a Haskell node wrote, inside epoch 1038 and across the
  1038/1039 boundary (`tests/consensus/test_ext_ledger_tick_apply.py`).

Left: the devnet wrong-era block check (M7.3.13c). Both parts of M7.3.13 are
on main (PRs #253 and #266), and `docs/status/m7.3.13.toml` records the module
as merged (wave X) until M7.3.13c runs. The M7.3.8c smoke has Haskell's answer
for both wrong-era cases, and vibe's library checks give the same verdict,
stage, constructor and tip on those bytes in CI since m7.3.8f
(`test_injector_vibe_offline.py`, the 3.8b evidence above).

## The Mithril boot from the snapshot's header state (m7.3.14b)

A Mithril-restored database starts from the ledger snapshot's own
`HeaderState`, not from a fold over every ImmutableDB header (CPH-10). The
fold, `bootstrap_praos_nonce`, is deleted with its tests
(`tests/test_mithril_nonce.py`, `test_bootstrap_era_handling.py`) and the
`diagnose_freeze.py` script.

M7.3.14b was first built as an interim header-only replay for the legacy boot
(`consensus/ledger/header_replay.py`, converted to the legacy `PraosState`).
The ChainDB cutover (M7.6.9d) reached main first: the node now boots through
`open_chain_db`, whose LedgerDB `initialize` loads the newest usable snapshot's
`ExtLedgerState`, `HeaderState` included, and replays the ImmutableDB blocks
after it, as Haskell's `openDB` does (Storage/LedgerDB/API.hs:532-707). So the
interim module was deleted when M7.3.14b merged main, and its checks moved onto
the node's ChainDB path:

- **Which snapshot.** `tryNewestFirst` (API.hs:586-639): highest number first;
  a snapshot past the ImmutableDB tip (`InitFailureTooRecent`), with no or a
  foreign `meta`, whose `state` does not decode (a v2 snapshot of 11.3:
  `UnknownVersion 2`) or whose checksum is wrong is traced as
  `InvalidSnapshot` and the next is tried. A missing `state` or `tables` file
  stops the boot (`FsError`, as Haskell's `withFile` throws).
- **No usable snapshot.** As in Haskell, `initFromGenesis` and a replay from
  `Origin`. On a chain with Byron or TPraos-era blocks that replay stops at the
  first one (no ported era ledger), so the node does not start; on the devnet
  chain it reaches Haskell's tip. M7.3.14b's legacy `NoUsableLedgerSnapshot`
  (Elder's decision of 2026-12-26) went with the legacy boot, and Elder
  confirmed on 2026-12-29 that Haskell's `initFromGenesis` path replaces it;
  see the gap entry
  "with no usable ledger snapshot" in `docs/specs/gaps/consensus.md`.
- **LIVE-8.** The protocol version is the loaded ledger's
  `cppProtocolVersion`; there is no positional parse.

Evidence (`packages/vibe-cardano/tests/node/test_boot_snapshot_header_state.py`,
all offline Haskell data, through the node's `open_chain_db_internal`
arguments): booting from the devnet chain's db-analyser snapshots 0, 671, 1293
and 1812 replays 108, 57, 24 and 0 blocks and reaches the `PraosState`
db-analyser wrote at slot 1812, byte for byte, and its `AnnTip`. Three mutants
miss those bytes: a tick that skips the rotation, a 400-slot `EpochInfo`, and
a start one block before or after the snapshot's tip. Two synthetic checks
cover what no Haskell vector here exercises: with a Byron-offset telescope
(preprod's shape) the nonces rotate at the HFC's epoch boundaries (slots 1105
and 1604), where a 500-slot arithmetic `EpochInfo` rotates at 1023 and 1519;
and a header two epochs after the last one rotates the nonces once, not once
per epoch crossed (CPH-10). The failure cases are tested too: a v2 envelope, a
missing `meta`, a bad checksum, a too-recent snapshot, only unusable snapshots
(a replay from genesis), a point the ImmutableDB lacks, and a missing `state`
or `tables` file. On preview, an env-gated test (`VIBE_PREVIEW_AB_DIR`) boots
from a Haskell 11.2.4 snapshot and checks the header state of a second Haskell
snapshot at the ImmutableDB tip.

## The Genesis configuration (M7.3.19a, VNODE-784)

The first part of [Genesis mode](../genesis-mode.md): the configuration every
Genesis component reads, built as cardano-node 11.2.4 builds it. Nothing reads
it yet, and the start-up refusal of `GenesisMode` stays until M7.3.19e.

```mermaid
flowchart LR
  L["legacy config.json<br/>LowLevelGenesisOptions"] -->|"FromJSON GenesisConfigFlags<br/>Orphans.hs:49-59"| F["GenesisConfigFlags"]
  E["envelope config.json<br/>Consensus.LowLevelGenesisOptions"] -->|"same parse (Q7)<br/>CardanoConfigAdapter.hs:282-295"| F
  F --> M{"ConsensusMode<br/>POM.hs:957-963"}
  M -->|GenesisMode| G["mkGenesisConfig (Just flags)"]
  M -->|PraosMode| P["mkGenesisConfig Nothing<br/>(everything off)"]
  G --> NC["NodeConfiguration.genesis_config"]
  P --> NC
```

| Haskell | vibe |
|---|---|
| `GenesisConfigFlags`, `defaultGenesisConfigFlags` (consensus `Node/Genesis.hs:76-99`) | `node/genesis_config.py`: `GenesisConfigFlags`, `DEFAULT_GENESIS_CONFIG_FLAGS` |
| `mkGenesisConfig`, `enableGenesisConfigDefault`, `disableGenesisConfig` (`Genesis.hs:101-190`) | `mk_genesis_config`, `ENABLE_GENESIS_CONFIG_DEFAULT`, `DISABLE_GENESIS_CONFIG` |
| `GenesisConfig`, `LoEAndGDDConfig`, `LoEAndGDDParams` (`Genesis.hs:55-73, 192-198`) | `GenesisConfig`, `LoEAndGDDEnabled`/`LoEAndGDDDisabled`, `LoEAndGDDParams` |
| `ChainSyncLoPBucketConfig`, `CSJConfig` (`ChainSync/Client.hs:187-233`), `HistoricityCutoff` (`Client/HistoricityCheck.hs:117-120`) | the same names in `node/genesis_config.py`, which the LoP, CSJ and historicity modules (M7.7.14, M7.7.15) import |
| `FromJSON GenesisConfigFlags` (cardano-node `Orphans.hs:49-59`) | `pom.genesis_config_flags` |
| `makeNodeConfiguration`'s `mGenesisConfigFlags` (`POM.hs:957-963`) | `pom.make_node_configuration`: `NodeConfiguration.genesis_config` is always a `GenesisConfig`, disabled in Praos mode |

What `GenesisMode` with no `LowLevelGenesisOptions` gives, which is what the
official mainnet, preview and preprod files give: LoE and GDD on with a 1 s GDD
rate limit, CSJ on with jumps of 4320 slots, the LoP bucket on with 100 000
tokens leaking at 500 per second, and a historicity cutoff of 133 200 s. The
last two values and the jump size are the same on every network.

Behaviour copied as Haskell has it:

- **The options are parsed in every mode.** POM decodes `LowLevelGenesisOptions`
  even in Praos mode (`POM.hs:409-410`), so a malformed object stops a Praos
  configuration too; only `makeNodeConfiguration` drops the flags. Before this
  part vibe kept the object as an unchecked dict.
- **`BlockFetchGracePeriod` is dead.** It reaches `gcBlockFetchConfig` and
  nothing else: the node runs `defaultBlockFetchConfiguration`'s constant 10 s
  in both modes (consensus `Node.hs:981`).
- **Times are exact.** `DiffTime` values are picoseconds, floored as `Pico`'s
  `fromRational` floors, and `BucketRate` is an exact `Fraction`.

The envelope dialect gets its flags from cardano-config, which is not vendored.
vibe applies the legacy parse there too; open question Q7 on the design page
measures the 11.2.4 binary to confirm the envelope's defaults.

Evidence: `packages/vibe-cardano/tests/node/test_genesis_config.py`, hand-traced
from the lines above (not Haskell answers). The Haskell answers are M7.0.16's T9
vectors (`tests/conformance/vectors/genesis/config.jsonl`, frozen);
`tests/conformance/genesis/test_genesis_config_vectors.py` replays all 41 rows
through `build_node_configuration` and vibe agrees on every one: it accepts and
refuses the same files, refuses at the same JSON path, and resolves the same
mode, flags and `GenesisConfig`. Only the refusal texts differ (aeson's messages
are not ported), a registered strict xfail; see the gap entry
[Genesis configuration: aeson's decode-error texts are not ported](../../specs/gaps/consensus.md#consensus-genesis-configuration-aesons-decode-error-texts-are-not-ported).

## The Genesis State Machine library (m7.3.19b)

The GSM decides whether the node counts as caught up. That answer feeds the
ledger-state judgement the peer governor and block-fetch read, the snapshot
delay, and (in Genesis mode) the Limit on Eagerness. M7.3.19b ports Haskell's
`Ouroboros.Consensus.Node.GSM` (ouroboros-consensus `88ae3dbc`, GSM.hs:86-605)
into `vibe.cardano.node.gsm` as a library. M7.3.19c runs it in the node
([The GSM in the node](#the-gsm-in-the-node-m7319c)). The design and the rest
of Genesis mode are in [Genesis mode](../genesis-mode.md#23-gsm-gsm181-437).

```mermaid
stateDiagram-v2
  [*] --> PreSyncing: no marker, or the marker's tip is too old
  [*] --> CaughtUp: marker present and the tip young enough
  PreSyncing --> Syncing: isHaaSatisfied
  Syncing --> PreSyncing: HAA lost (checked first, same transaction)
  Syncing --> CaughtUp: some peer, every peer idle, no better candidate
  CaughtUp --> PreSyncing: after the 20 min hold, tip older than 20 min + bonus
```

| Haskell (GSM.hs) | vibe (`node/gsm.py`) | Notes |
|---|---|---|
| `DurationFromNow`, `CandidateVersusSelection`, `GsmView`, `GsmEntryPoints` (:86-179) | the same names | `After` carries exact `Fraction` seconds |
| `initializationGsmState` (:181-207) | `initialization_gsm_state` | a too-old marker is removed |
| `gsmStateToLedgerJudgement` (:211-215) | `gsm_state_to_ledger_judgement` | |
| `realGsmEntryPoints` (:231-437) | `real_gsm_entry_points` | the mutual recursion is a loop; the `orElse` is one STM body (Q9) |
| `blockWhileCaughtUp` bonus (:320-342) | one `randint(0, 300)` per CaughtUp stay | Python's `random.Random`, not `StdGen`: the bonus *values* differ |
| `realDurationUntilTooOld` (:467-502) | `real_duration_until_too_old` | takes a synchronous `system_time_current`; `clock_system_time_current` builds one on the clock |
| `realMarkerFileView`, `markerFile` (:514-556) | `real_marker_file_view`, `MARKER_FILE` | `CaughtUpMarker` on the `gsm` mount |
| `TraceGsmEvent` and its tracing (consensus `Tracing/Consensus.hs:2097-2167`) | `GsmEvent*`, `gsm_event_namespace`/`_severity`/`_for_machine`/`_metric` | `Consensus.GSM.*` namespaces, `LeaveCaughtUp` at Warning |

**Timing.** Every wait (the `minCaughtUpDuration` hold, the age timeout, the
`threadDelay maxBound` of a node with no age limit) goes through
`vibe.core.timer` with an optional clock, so the tests drive it with the
simulated clock of M7.2.14 ([Simulated time](../../reference/testing.md#simulated-time-m7214)).
In production the clock argument is left out and the real clock is used.

**Evidence.** `packages/vibe-cardano/tests/node/test_gsm_state_machine.py`
runs the GSM in a port of the Haskell test's rig (`setupGsm` and `perform`,
`Test/Consensus/GSM.hs:160-185`, :445-490; now
`vibe.cardano.testing.gsm_harness`). Its expected states are traced by hand
through GSM.hs, and each test cites the lines: the `prop_yield_regression`
flicker, the write-then-mark and unmark-then-write order, the 8 s hold to the
millisecond, the bonus drawn once per stay and reused on a re-arm, HAA loss
winning over caught-up in one transaction, a non-intersecting candidate
blocking, and the marker file on disk. A Hypothesis test runs a port of the
Haskell test's model (`Model`, `transition`, `fixupModelState`) against the
GSM. These are a second opinion, not Haskell answers. The Haskell answers come
from M7.0.16 (VNODE-801): `realGsmEntryPoints` under IOSim, frozen as
`tests/conformance/vectors/genesis/gsm-run.jsonl` (7 hand cases) and
`gsm-gen.jsonl` (300 draws of the test's generator).
`tests/conformance/genesis/test_gsm_vectors.py` replays every row through the
same rig under `SimClock`. On all 307 rows it matches Haskell exactly: the
state and marker after each of the 2239 actions, what each read returned, the
clock, the final state, and the whole event log (5779 entries). The log holds
each `TraceGsmEvent` as Haskell's `show`, with its time and its place between
the rig's begin and end markers.

## The GSM in the node (M7.3.19c)

M7.3.19c (VNODE-786) runs the GSM library in the node as Haskell's Praos-mode
node runs it: `initNodeKernel`'s `GsmView` and its `NodeKernel.GSM` thread
(`NodeKernel.hs:270-334`, ouroboros-consensus `88ae3dbc`), the initial state
(:488-496) and `runWith`'s arguments (`Node.hs:514`, :565-574, :896-907,
:987, :1142). The code is `vibe.cardano.node.kernel_gsm`.

```mermaid
flowchart LR
  M["gsm/CaughtUpMarker<br/>+ ledger tip age (20 min)"] --> I["init_gsm_state<br/>(initializationGsmState)"]
  I --> V["varGsmState"]
  V --> T["NodeKernel.GSM thread<br/>(realGsmEntryPoints)"]
  O["varOutboundConnectionsState<br/>(written by the governor, M7.7.17b)"] -->|isHaaSatisfied| T
  H["chain-sync handles<br/>(csCandidate, csIdling)"] --> T
  S["ChainDB selection<br/>(headers + ledger, under cdbChain lock)"] --> T
  T -->|writeGsmState: one transaction| V
  T --> HB["HasBeenCaughtUp<br/>(snapshot delay)"]
  T --> CB["each handle's<br/>cschOnGsmStateChanged"]
  V -->|gsmStateToLedgerJudgement| F["fetch mode<br/>(readFetchModeDefault)"]
  V -->|getGsmState at handle insert| B["bracketChainSyncClient"]
```

| Haskell | vibe | Notes |
|---|---|---|
| `GsmNodeKernelArgs` of `runWith` (`Node.hs:565-574`, :982-989, :1142) | `node_gsm_kernel_args`; `run._node_gsm_kernel_args` | 20 min `maxCaughtUpAge`, the marker on the ChainDB's `gsm` mount, the split generator's anti-thundering-herd part |
| `varGsmState` (`NodeKernel.hs:488-496`) | `init_gsm_state`, `BlockFetchKernel.var_gsm_state` | the initial state is recorded in `HasBeenCaughtUp`, so the snapshot runner stops waiting |
| the `GsmView` (:284-330) | `node_gsm_view` | the candidate comparison is the weight-free `preferAnchoredCandidate` after an explicit intersection check |
| `writeGsmState` (:318-323) | `mk_write_gsm_state` | one `atomicallyWithMonotonicTime`: the write, the record and every handle's callback, with one time |
| `getCurrentSelection` (:310-313) | `chain_db_current_selection` | read under the `cdbChain` lock (below) |
| the tracer's `Tip` (:279-282) and `LogFormatting (Tip blk)` (`Tracing/Consensus.hs:2336-2350`) | `selection_tip`, `gsm.tip_for_machine`, `gsm_tracer` | `Consensus.GSM.<event>` with the `forMachine` JSON |
| `forkLinkedThread registry "NodeKernel.GSM"` (:331-334) | `fork_gsm`, `start_cardano_gsm` | forked after the mempool and before the block-fetch logic |
| `varOutboundConnectionsState` (:275), `getOutboundConnectionsState` (:407) | `BlockFetchKernel.get_outbound_connections_state` | `UntrustedState` at start; handed to peer selection (`run._kernel_peer_selection`), whose governor writes it (M7.7.17b) |
| `readFetchMode` (:511-517), `getFetchMode` (:400), `toConsensusMode` (:534-537) | `init_block_fetch_kernel`, `BlockFetchKernel.get_fetch_mode`, `kernel_api.to_consensus_mode` | the judgement is read from `varGsmState`; `getUseBootstrapPeers` from the topology (cardano-node `Run.hs:387`) |
| `insertHandle` (`ChainSync/Client.hs:430-433`) | `bracket_chain_sync_client(get_gsm_state=...)` | the LoP update is a no-op while the bucket is disabled (C:495) |

**The selection is read under the chain lock.** Haskell reads the current
chain and the current ledger in one `STM` transaction. vibe's
`getCurrentLedger` is not an `STM` read, and a selection change publishes
the LedgerDB before it writes `cdbChain`, so a reader without the lock could
pair the new ledger with the old headers. `switchTo` holds the `cdbChain`
lock across both writes, so the GSM reads both under it, the headers through
its transaction: a selection change wakes a GSM waiting in `retry`, as the
`TVar` read does in Haskell.

**Waits a shutdown can interrupt.** GHC's `threadDelay` is interruptible.
Python's `time.sleep` is not interrupted by the registry's cancel, so the
GSM's clock (`InterruptibleClock`) waits its delays (the 20 min
`minCaughtUpDuration` hold, the age timeout) as a `registerDelay` variable in
an STM `retry`, which the cancel wakes.

**The trusted-state signal.** `isHaaSatisfied` reads the kernel's variable,
which `run._kernel_peer_selection` hands to peer selection; M7.7.17b's governor
writes it after every decision. An Unrestricted topology without bootstrap
peers stays in `PreSyncing`, as Haskell's node does. What stays open is the
connector, not the GSM: vibe's static connector dials every root, so a node
that also dials a public root while `TooOld` stays untrusted where Haskell's
governor would have held off (networking gap entry "the governor stand-in
keeps the outbound-connections state from the connector's events").

**Evidence.** `packages/vibe-cardano/tests/node/test_kernel_gsm.py` covers the
initial state with no marker, a young one and a stale one (removed), the atomic
write (every handle sees one state and time; a failing callback rolls it all
back), the selection read, the tracer, a shutdown during the 20 min hold on
the simulated clock, the stay in `PreSyncing` without a writer, and a missing
marker failing the linked thread as in Haskell.
`tests/network/test_blockfetch_client_interface.py` checks that the judgement
reaches the fetch mode. `tests/node/test_chain_db_open.py` checks that the
first snapshot delay is 0 before `CaughtUp` and drawn from the range after.
`tests/network/test_chainsync_client.py` checks that the bracket reads the GSM
state once, in the insert transaction. The GSM library's Haskell vectors
(`tests/conformance/genesis/test_gsm_vectors.py`) still pass unchanged. The
live check, the order of vibe's `Consensus.GSM` events next to a Haskell
node's on the devnet, runs with a LocalRootsOnly topology now that M7.7.17b
makes the state move.

## The Genesis density disconnector, pure part (M7.3.20a, VNODE-790)

In GenesisMode the node does not select past k blocks beyond the youngest
header that every peer's candidate agrees on. That limit is the Limit on
Eagerness (LoE). The Genesis density disconnector (GDD) moves it. It computes
the LoE fragment from the candidates, then disconnects the peers whose
chains are sparser than another peer's in the Genesis window after the LoE
tip. Once a sparse peer is gone, the candidates agree further, and the LoE
and the selection move on. Part a is the pure core. Part b (M7.3.20b) adds
the watcher thread, its traces and a thread-safe kill. Nothing in the running
node calls it yet. The whole plan is on the [Genesis mode](../genesis-mode.md)
page.

```mermaid
flowchart LR
  C["candidates, one per peer<br/>(csCandidate)"] --> S["shared_candidate_prefix<br/>cut after the immutable tip,<br/>strip the common prefix"]
  S --> L["LoE fragment<br/>(immutable tip .. youngest shared header)"]
  S --> X["each peer's suffix after it"]
  L --> W["Genesis window:<br/>succ(LoE tip slot) .. + sgen"]
  X --> D["density_disconnect<br/>DensityBounds per peer"]
  W --> D
  ST["ChainSync states<br/>(csLatestSlot, csIdling)"] --> D
  D --> K["losing peers"]
```

Haskell: `Ouroboros.Consensus.Genesis.Governor` (ouroboros-consensus 88ae3dbc,
`Genesis/Governor.hs`) and `stripCommonPrefix` from
`Ouroboros.Consensus.Util.AnchoredFragment`.

| Haskell | vibe |
|---|---|
| `stripCommonPrefix` (Util/AnchoredFragment.hs:250-282) | `consensus/util/anchored_fragment.py` `strip_common_prefix` |
| `sharedCandidatePrefix` (Governor.hs:294-315) | `consensus/genesis/governor.py` `shared_candidate_prefix` |
| `DensityBounds` (Governor.hs:343-352) | `DensityBounds` |
| `densityDisconnect` (Governor.hs:377-501) | `density_disconnect` |

`strip_common_prefix` sits in the consensus utility module, as Haskell's
does. The design table named `network/anchored_fragment.py`, but that is the
port of ouroboros-network's `AnchoredFragment`, which has no such function.

The rules, each pinned by a test (`packages/vibe-cardano/tests/consensus/test_genesis_governor.py`):

- **The LoE fragment** is the common prefix of the candidates' suffixes after
  the immutable tip, and it is anchored there. If a candidate does not reach
  the immutable tip, such as a new peer's `Empty AnchorGenesis`, it counts as
  empty at the immutable tip. That pins the LoE.
- **The window** runs from `succWithOrigin (headSlot loe)`, for `sgen` slots.
  A peer's bounds count the headers of its suffix inside the window. A header
  past the window, in the suffix or only in `csLatestSlot` (a header beyond
  the forecast horizon), closes the window.
- **A peer is skipped** when it has no ChainSync state, or when
  `csLatestSlot` is `SNothing`. Its candidate still shapes the LoE.
- **Four guards, in Haskell's order**, decide if `peer0` loses to `peer1`:
  1. `peer0` idles, or has sent a header past the LoE, or has one past the
     window.
  2. The two clipped fragments differ in their **oldest** point.
  3. `peer1` offers strictly more than k headers, or `peer0` is complete
     (`lb0 == ub0`).
  4. `lb1 >= (lb0 if idling0 else ub0)`. Equal density is enough to lose, so
     two disagreeing peers with equal, complete density both lose.
- **Who is safe.** One peer alone is never disconnected. A lagging peer on
  the same chain as another has an empty suffix, whose oldest point is the
  LoE tip. Guard 1 keeps it only while it is not idling. This corrects an
  earlier line on the Genesis mode page.
- **Order.** The losing peers come in the order of the suffixes, without
  duplicates (`nubOrd`).

Tests:

- **Hand traces.** These are vibe's reading of each cited line, plus the
  worked example of Note [Chain disagreement]. They are not Haskell answers.
- **A property.** `prop_densityDisconnectStatic`'s statement: some peer
  goes, never the honest one. It runs on a simpler generator than Haskell's
  `genChains`: a full-density honest chain and strictly sparser forks.
- **The frozen Haskell answers.** `tests/conformance/consensus/test_gdd_vectors.py`
  replays the `sharedCandidatePrefix` and `densityDisconnect` runs of the
  M7.0.16 `genesis-traces` image (VNODE-801): the 150 `gdd-static` cases
  drawn by `prop_densityDisconnectStatic`'s own generator and the 15
  hand-picked `gdd-run` inputs. The LoE fragment, every suffix, the losing
  peers in order, every peer's `DensityBounds` and the property's verdict
  equal Haskell's on all 165 rows.

## Genesis evidence: the genesis-traces oracle (M7.0.16)

The Genesis components ([Genesis mode](../genesis-mode.md): the GSM, the GDD,
LoE, LoP, CSJ, Genesis block fetch, the trusted-state rule and the
configuration) are checked against Haskell's own answers. Those answers come
from one oracle image, `genesis-traces`
(`infra/ledger-oracle/genesis-traces/`, `infra/ledger-oracle/README.md`
"Genesis traces"). It was Elder's Q6 decision. The image links the
cardano-node 11.2.4 build plan and compiles Haskell's own Genesis test
modules next to an exporter. The exporter runs the library code on JSON
inputs, or on inputs drawn by Haskell's test generators from fixed seeds:

```mermaid
flowchart LR
  subgraph image["genesis-traces image (11.2.4 build plan)"]
    lib["linked libraries<br/>GSM.hs, Genesis/Governor.hs,<br/>LeakyBucket.hs, Decision/Genesis.hs,<br/>cardano-diffusion Governor/Types.hs,<br/>Node/Genesis.hs"]
    tests["Haskell's own tests<br/>consensus-diffusion-test (50 modules),<br/>LeakyBucket/Tests.hs"]
    exp["exporter subcommands<br/>config, leaky-bucket, gsm, gdd,<br/>outbound-state, fetch-genesis, peer-sim"]
    tests --> exp
    lib --> exp
  end
  py["vibe.tools.oracle.genesis_traces<br/>(inputs, pinned image only)"] -->|JSON lines| exp
  exp -->|answers| vec["tests/conformance/vectors/genesis/*.jsonl<br/>+ .meta.json"]
  vec --> consumer["tests/conformance/genesis/<br/>test_genesis_traces_vectors.py"]
  vec --> lanes["the Genesis library lanes' replays<br/>(19a, 19b, 20a, 14a, 15a, 16a, 17a)"]
```

| Family | Haskell code | Feeds |
| --- | --- | --- |
| `config` | `mkGenesisConfig` after cardano-node's `FromJSON GenesisConfigFlags` (Orphans.hs:49-59, copied verbatim) and POM.hs's Genesis steps | M7.3.19a |
| `leaky-bucket-*` | `LeakyBucket` under IOSim, the bucket test's actions and model | M7.7.14a |
| `gsm-*` | `realGsmEntryPoints` under IOSim, the GSM test's `GsmView`, model and generator | M7.3.19b |
| `gdd-*` | `sharedCandidatePrefix`, `densityDisconnect` | M7.3.20a |
| `outbound-state` | `readAssociationMode`, `outboundConnectionsState` | M7.7.17a |
| `fetch-genesis` | `fetchDecisionsGenesisM` in IOSim | M7.7.16a |
| `peer-sim` | every Genesis `TestSuite` scenario through the peer simulator, with the CSJ events and client terminations (not the roles, which never reach `svTrace`) | M7.7.15a (event vocabulary only), and later the whole-node runs |

**Status (2026-12-30): built, pinned and frozen.** The image was built on the
devnet host (`infra/ledger-oracle/scripts/build_genesis_traces.sh`, through
`infra/devnet/devnet-run`) twice with the same ID, and its ID is pinned in
`genesis_traces.PINNED_IMAGES` (amd64, classic store only, so it has no
containerd manifest digest). Haskell's own Genesis, GSM and LeakyBucket tasty
trees pass inside it (43 tests). Every family above is frozen under
`tests/conformance/vectors/genesis/` (41 files); a second run with `--check`
gave identical bytes for every file and meta. The consumer
(`test_genesis_traces_vectors.py`) reads the files directly and checks each
meta, the image pin, the source hashes, the inputs and the exact key sets.

The lane replays agree with Haskell on every computed field of every row:
config 41, GSM 307, GDD 165, leaky bucket 215, Genesis fetch decision 200,
outbound state 1200. The one difference is the text of the 8 configuration
refusals (aeson's messages; one strict xfail per row, owned by M7.2.10c).
Two Haskell answers are not in this image: the CSJ governor's operation
sequences (T1(e), M7.7.15a) and the ChainDB LoE session (T3, M7.6.10); both
replays stay pending. `packages/vibe-tools/tests/oracle/test_genesis_traces.py`
still checks offline what the image compiles:

- the source manifests and every cited line equal `vendor/` at the pins;
- the five export-list edits are the only edits;
- the copied cardano-node instance is verbatim;
- the input generators are deterministic and meet the Haskell
  preconditions.

## Library Recommendations
*To be populated during Phase 1 analysis (M1.8)*

## Test Strategy
*To be populated during Phase 1 analysis (M1.8)*

## Phase Assignment
**Implementation Phase:** 4

## Held for later (S3a and S3b)

Work in the two consensus lanes that is known but held, as of 2026-12-24. Every row names the Plane card that owns it, or says it has none. A part named "no card yet" stays on its parent module's card. The [M7 milestones](../milestones.md#split-parts-and-held-work-2026-12-24) list the part cards across all lanes.

**S3a: Praos and headers**

| Held item | Why it is held | Owner | Unblocked when |
|---|---|---|---|
| 3.8b: the devnet check (crafted headers against a live 11.2.4 node: `UnexpectedBlockNo`, `UnexpectedSlotNo`, `UnexpectedPrevHash`, `HeaderSizeTooLarge`, `BlockSizeTooLarge`, the swapped body). Haskell's verdicts for crafted envelopes (`envelope_checks`, `verify_header_integrity`) agree on the e3 image pinned by PR #263 (live, not in CI). The injector serves them to a live node (M7.3.8, first run `infra/devnet/results/m7.3.8-injector/`, Haskell's class for every case); M7.3.8c adds the vibe victim, prepared chains (deep forks, duplicates, invalid blocks) and the two-victim judge. Since m7.3.8f vibe's library checks give the first run's Haskell verdict, stage, constructor and tip on all 21 of its cases in CI (`test_injector_vibe_offline.py`). Also held: freezing the `envelope_checks` and `verify_header_integrity` answers of `test_envelope_oracle.py` into a committed file, so CI compares `ObsoleteNode`, the limits' fields and the non-minimal `hbBlockNo` twin; it needs one run of the pinned e3-or-later ledger-oracle image (Docker, the devnet host) | the judged N5 run; vibe's verdicts are final only after C2; the oracle freeze needs an oracle run | VNODE-645 (M7.3.8b), In Progress | the N5 run under the lock; one ledger-oracle run with a freeze option for `test_envelope_oracle.py` |
| ~~3.8c: `block_matches_header` and `verify_block_integrity`~~ Done: merged in wave H (PR #266) | | VNODE-646 (M7.3.8c) | done |
| 3.9b, the live-chain half: (a) every header of the last 3 or more preview and preprod epochs against `db-analyser --store-ledger` at the final slot (**preview done in wave R and the PV 11 preview tail in wave R2**, see below; preprod held); (b) the crafted mutations (truncated KES signature, foreign VRF output, OCert counter +2 and −1, KES period past `maxKESEvo`, unregistered VRF key) against a live 11.2.4 node, with the same `PraosValidationErr` constructor; (c) ~~`docs/status/m7.3.9.toml`~~ written in M7.3.9c, state `merged`. Built on branch `m7.3.9b-praos-header-evidence` with Haskell-forged data that needs no ops: the replay harness (`vibe.tools.oracle.praos_header_replay`), run on a six-epoch Conway chain `db-synthesizer` forged from the pinned 11.2.4 binaries (`infra/devnet/scripts/praos_header_chain.py`). All 161 headers validate from `Origin` through the hard fork `tick`/`update`, every one of the seven db-analyser `HeaderState`s (one per epoch plus the final slot) is equal byte for byte, every ledger view equals the e4 oracle's `protocolLedgerView`, and ten mutation checks get their own constructor (`tests/conformance/consensus/test_praos_header_replay.py`). The 3.9 cleanup is done (`validate_ocert`, `OCertFailure`, `OCertError` deleted and retired; `test_praos_prtcl_forecast.py` deleted, its cases covered by `test_nonce.py` and the 3.3 preview replay; `slot_to_kes_period` and `test_header_mutation.py` were already gone) | (a) preview and its post-May-2026 (PV 11 / van Rossem) tail are done (31,253 headers, 0 rejections); preprod is 3.9e, from our own from-genesis preprod sync once it is at tip; the harness takes it unchanged (`test_live_chain_last_epochs_replay_equals_db_analyser[preprod]` skips naming VNODE-683 until `VIBE_PREPROD_HEADER_REPLAY` names one). (b) live on a re-signed devnet chain (M7.3.8c): seven constructors from a Haskell 11.2.4 victim and from vibe (`KESBeforeStartOCERT`, `InvalidSignatureOCERT`, `CounterTooSmallOCERT`, `CounterOverIncrementedOCERT`, `NoCounterForKeyHashOCERT`, `VRFKeyWrongVRFKey`, `VRFKeyBadProof`), and the truncated KES signature a decode-stage `DeserialiseFailure` on both sides; in those runs, all before M7.7.13, vibe rejected in ChainDB after the fetch and kept the peer, where Haskell refuses the header in chain-sync and drops it; M7.7.13 (#360) has since put the header checks in vibe's chain-sync client, and 3.9g re-judged every case on it on main: all pass, the peer dropped wherever Haskell drops it (`infra/devnet/results/m7.7.13-injector/`, #367). `InvalidKesSignatureOCERT` and `VRFLeaderValueTooBig` (M7.3.8h) are live for Haskell, and on main vibe matches both (#367). `KESAfterEndOCERT` is live since M7.3.9d (`infra/devnet/results/m7.3.9d-injector/`: Haskell 11.2.4 `KESAfterEndOCERT (KESPeriod 4) (KESPeriod 0) 4` at the header, vibe the same constructor from ChainDB after the fetch, peer kept, on an image with the M7.7.12c cutover; on main, in 3.9g, vibe's chain-sync client refuses the header before the fetch and drops the peer, as Haskell does: `infra/devnet/results/m7.3.9g-injector/`), and `VRFKeyUnknown` has none at all (offline only, the crafted `cold_key_other_counter_kept` rows). (c) goes to `verified` after 3.9e (3.9d and 3.9g are done) | VNODE-683 (M7.3.9b), In Progress; (b) with the devnet lane M7.0.6 | (a) 3.9e; (b) done (3.9d, 3.9g); (c) after 3.9e |
| 3.11b's held remainder. Built (branch `m7.3.11b-ledger-view-live`, VNODE-709): the kernel's `ledger_view` on one held `ExtLedgerState`, the Mithril boot feeding it, the exact `PoolDistr` of epoch e+1 (compared with Haskell's `ledgerViewForecastAt` and `protocolLedgerView` on the devnet snapshots) and the float-sigma cleanup. Held: (1) ~~the future-branch slots of `test_ledger_view_forecast_vectors.py` (TICKF)~~ done in M7.3.11: every row of that test runs under the HFC-completed config, `protocolLedgerView` across the boundary on vibe's own hard-fork tick, and the forge's next-epoch view has TICKF's parameters on the PV 10 to 11 devnet boundaries; (2) exactness from the second epoch after the held state (the boundary hook's input is the legacy stake copy); (3) the range exit of a ledger state that block application advances (decision D-I2, [gap](../../specs/gaps/consensus.md#consensus-the-forge-loops-ledger-view-is-the-forecast-from-the-ledger-state-at-bcprevpoint)); (4) the chain-sync client's ledger view; (5) cross-era forecasts (the empty-DB feed is built by 3.16) | (1) done; (2) M7.4.23a, M7.4.15b, per-block application; (3) M7.4.25 / M7.6.9; (4) M7.7.13; (5) M7.3.18 | (1) M7.4.24 (VNODE-581); (2) M7.4.23a, M7.4.15b, M7.4.25, M7.6.9 (VNODE-566); (3) M7.4.25, M7.6.9 (VNODE-566); (4) M7.7.13; (5) VNODE-585 | each owner lands |
| The KES agent client (`PraosCredentialsAgent`, `mkDynamicHotKey`), mlocked and explicitly erased KES key memory, and the erased key Haskell keeps when `updateKES` fails | NEW items, not part of the M7 repair; kept as gaps | VNODE-639, Backlog (low) | the planning pass for NEW items, or earlier if the Haskell node at claim time needs the agent |
| CPH-14 and FORGE-5: the forge loop's KES-expiry exit and early forging | the hot key (3.10) is a library until the forge port calls it | VNODE-580 (M7.3.10) with M7.8.15 (VNODE-579) | 8.15 calls the hot key, and a devnet KES-period run |
| The live node's switch to the new `PraosState`, and deleting the legacy nonce code (with `test_preview_epoch_1318_nonce_matches_haskell`, skipped) | after checkpoint C2 | VNODE-638, Backlog | C2 |
| ~~Haskell-produced `RealPoint` vectors~~ Done: frozen 2026-12-28 (198 rows from the pinned amd64 e7 build) | | VNODE-637 | done |
| TPraos header validation (Shelley to Alonzo) | DEFER-LOW: Mithril start, no genesis sync | VNODE-585 (M7.3.18), Backlog | Elder's go-ahead, after all of 3.9 and 3.15 |
| Byron `TipInfoIsEBB` header rules and PBFT | DEFER-LOW | VNODE-584 (M7.4.27), Backlog | Elder's go-ahead |

**3.9b (a) on preview (wave R, VNODE-683).** The Conway tail of a preview ImmutableDB (tip slot 89,771,093, block 3,558,962) replayed through vibe's hard fork header protocol from a db-analyser 11.2.4 snapshot. It starts at the first block of epoch 1036, not at `Origin`: the Alonzo-era headers are TPraos (M7.3.18) and a Babbage ledger view needs the pre-Conway governance-state decode.

```mermaid
flowchart LR
    IDB[preview ImmutableDB<br/>chunks 20720-20780] --> H[8,814 Conway headers]
    DBA[db-analyser 11.2.4<br/>--store-ledger, chained] --> SN[7 snapshots<br/>epochs 1036-1039]
    SN -->|HeaderState at 89,510,405| R[vibe replay<br/>HFC tick + update]
    SN -->|ledger view per epoch<br/>3.11b kernel| R
    H --> R
    R -->|HeaderState at each snapshot| EQ{byte for byte}
    SN --> EQ
    OR[ledger oracle e4<br/>protocolLedgerView] -->|8,814 views| V{field for field}
    R --> V
```

| Measure | Result |
|---|---|
| Headers replayed | 8,814 (slots 89,510,414 to 89,771,093; blocks 3,550,149 to 3,558,962), all Conway, protocol version 10.0 |
| Epochs | 1036, 1037 and 1038 whole, and 1039 up to its slot 1,493 (three epoch-boundary nonce rotations) |
| Rejections | 0 |
| `HeaderState` checkpoints | 6 replayed states (the first block of epochs 1037, 1038 and 1039, slots 89,735,034 and 89,743,744, and the final slot 89,771,093) equal db-analyser's bytes; the start state re-encodes to its own bytes |
| Provenance | at 89,735,034, 89,743,744 and 89,771,093 the `PraosState` equals M7.3.3's preview fixtures byte for byte; another lane's db-analyser snapshots at 89,735,034 and 89,771,093 (built with the haskell-oracle 11.2.4 image, not devnet-init) are byte-identical to these |
| Ledger views | every header's view (pool distribution pool by pool, header and body limits, protocol version) equals the e4 oracle's `protocolLedgerView` of the same snapshot ticked to its slot; 4 distinct pool distributions, 491 pools in epoch 1038 |
| Mutation checks on preview headers | flipped KES byte `InvalidKesSignatureOCERT`; tiny stake `VRFLeaderValueTooBig`; no nonce rotation `VRFKeyBadProof` at the first header of epoch 1037 |
| Times | db-analyser genesis to 89,510,405: 825 s; each chained run 18-19 s; vibe decode of the 7 snapshots 10 s; the replay 10 s; the oracle views 329 s |

Frozen evidence (no chunks, no ledger state): `tests/conformance/vectors/consensus/praos-header-replay-preview/` (`summary.json`, Haskell's `HeaderState` at each snapshot, `views.oracle.json`). The offline tests check them; `VIBE_PREVIEW_HEADER_REPLAY` re-runs the replay against them. The regeneration recipe is in the docstring of `vibe.tools.oracle.praos_header_replay`.

**3.9b (a) on the PV 11 preview tail (wave R2, VNODE-683).** A later preview ImmutableDB, written by a Haskell 11.2.4 node to tip slot 131,648,911 (block 4,998,032), carries the van Rossem hard fork (the first major-11 header is at slot 109,853,590 in epoch 1271, block 4,200,964, hash `4c7dd0a5b34c250a0fd7f9f5354dca2315ff1d8d8127e244292145cc0da9c4ae`; the last major-10 one, a 10.0 header, at slot 114,562,573 in epoch 1325, block 4,372,303; the last 10.69 header at slot 111,620,199). The ledger protocol version is 11.0 in both windows. Two windows, both after the last major-10 header, replay from db-analyser 11.2.4 snapshots chained from the node's own V2 snapshot at slot 129,202,559 (`--analyse-from 129202559`), each run in its own work directory holding only its start snapshot. `pv11-cut` is picked because a header sits exactly on epoch 1500's candidate-nonce cut-off slot (129,651,840 = 1501 × 86,400 − 34,560): the replay passes through the strict `<` of `reupdateChainDepState` (Praos.hs:519) on real data, and epoch 1501's nonces come out equal to Haskell's. The data point is load-bearing: a `<=` mutant of the cut-off is rejected at the first header of epoch 1501 (`VRFKeyBadProof`, `test_live_pv11_cut_nonce_cutoff_le_mutant_is_rejected`). `pv11-tip` runs to the tip and holds the 11.7 and 12.786448 headers.

```mermaid
flowchart LR
    V2[node V2 snapshot<br/>slot 129,202,559] --> DBA[db-analyser 11.2.4<br/>10 chained --store-ledger runs]
    DBA --> SC[4 snapshots<br/>epochs 1500-1503]
    DBA --> ST[5 snapshots<br/>epochs 1520-1523, tip]
    IDB[preview ImmutableDB<br/>to slot 131,648,911] --> HC[9,728 headers<br/>chunks 30000-30060]
    IDB --> HT[12,711 headers<br/>chunks 30400-30474]
    SC --> RC[vibe replay pv11-cut<br/>header on the nonce cut-off]
    HC --> RC
    ST --> RT[vibe replay pv11-tip<br/>11.7 and 12.786448 headers]
    HT --> RT
    RC -->|4 HeaderStates| EQ{byte for byte<br/>with db-analyser}
    RT -->|5 HeaderStates| EQ
    OR[ledger oracle e4<br/>protocolLedgerView] -->|22,439 views| VW{field for field}
    RC --> VW
    RT --> VW
```

| Measure | `pv11-cut` | `pv11-tip` |
|---|---|---|
| Headers replayed | 9,728 (slots 129,600,038 to 129,859,219; blocks 4,921,567 to 4,931,294), all Conway | 12,711 (slots 131,328,041 to 131,648,911; blocks 4,985,322 to 4,998,032, the ImmutableDB tip), all Conway |
| Epochs | 1500, 1501 and 1502 whole, and the first block of 1503 | 1520, 1521 and 1522 whole, and 1523 up to the tip |
| Header major 10 / 11 / 12 | 0 / 9,723 / 5 | 0 / 8,908 / 3,803 |
| Header minors | 11.0: 847, 11.1: 896, 11.2: 3,228, 11.3: 192, 11.5: 2,585, 11.65: 278, 11.67: 169, 11.69: 623, 11.5275713: 531, 11.5406785: 374; 12.0: 5 | 11.0: 950, 11.1: 196, 11.2: 1,659, 11.6: 4,074, 11.7: 634, 11.65: 8, 11.67: 152, 11.69: 522, 11.264514: 47, 11.5521473: 21, 11.5619777: 30, 11.5734465: 427, 11.5849153: 188; 12.0: 11, 12.786448: 3,792 |
| Rejections | 0 | 0 |
| `HeaderState` checkpoints | 3 replayed states (the first block of epochs 1501, 1502 and 1503) equal db-analyser's bytes; the start state re-encodes to its own bytes | 4 replayed states (the first block of epochs 1521, 1522 and 1523, and the tip) equal db-analyser's bytes; the start state re-encodes to its own bytes |
| Candidate-nonce cut-off (window 34,560) | epoch 1500: a header on it (distance 0, slot 129,651,840, hash `d23af031…72c1`); 1501: +1; 1502: −4 | the nearest are −6, +12, +6 and −8 slots away |
| Ledger views | every header's view equals the e4 oracle's `protocolLedgerView`; 4 distinct pool distributions; ledger protocol version 11.0 throughout | the same; 4 distinct pool distributions; 11.0 throughout |
| Header identity | every replayed (block number, slot, hash) equals db-analyser's `--show-slot-block-no` row | the same |
| Times | db-analyser chain: 10 runs of 32-42 s; vibe decode of the snapshots 15 s; the replay 12 s; the oracle views 578 s | vibe decode 20 s; the replay 14 s; the oracle views 848 s |

PV sub-totals of the 3.9b preview evidence: PV 10, wave R's 8,814 headers of epochs 1036-1039 (10.1: 134, 10.2: 3,833, 10.3: 4,847); PV 11 (majors 11 and 12), these 22,439 headers. Neither window holds a major-10 header. The replay across the PV 10 to PV 11 enactment (header majors interleave from epoch 1271 to epoch 1325) is held: it needs a ledger run of about 21M to 25M slots from the 89,771,093 snapshot, and changes no verdict, because the harness has no protocol-version-dependent check (the envelope's `ObsoleteNode` is M7.3.8's). Frozen evidence: `tests/conformance/vectors/consensus/praos-header-replay-preview-pv11-cut/` and `-pv11-tip/`; `VIBE_PREVIEW_PV11_CUT_HEADER_REPLAY` and `VIBE_PREVIEW_PV11_TIP_HEADER_REPLAY` re-run the replays against them.

**S3b: hard fork combinator and time**

| Held item | Why it is held | Owner | Unblocked when |
|---|---|---|---|
| ~~3.13b: `ExtLedgerState` tick-then-apply and its codec, as a library~~ Done: merged in wave H (PR #266) | | VNODE-680 (M7.3.13b) | done |
| 3.13c: the devnet wrong-era block check. The cases are in the M7.3.8c injector (`wrong_era_header`, `wrong_era_block`; `infra/devnet/README.md`, "Prepared-chain injector") | the judged run | no card yet (on VNODE-516) | the `m7.int.c2` rehearsal |
| 3.14b's held remainder: the live comparison of a Mithril start with a Haskell 11.2.4 node's `query protocol-state` and `protocolVersion` on a fresh preview (and preprod) Mithril copy with no `volatile/` blocks. Built (branch `m7.3.14b-snapshot-header-state`): the fold's deletion; since the M7.6.9d cutover the boot from the snapshot `HeaderState` is the LedgerDB's `initialize`, and 3.14b's checks (LIVE-8 included) run on it against Haskell snapshots offline and on preview. The two EPOCH-10 xfails in `test_mithril_nes.py` are not 3.14's: they are to be re-owned to M7.4.19 with the `snapshot_codec` switch (milestones.md held row; `divergences/ledger-state.toml` still names the m7.3.14 branch until the ledger lane moves them). A preprod Haskell A/B snapshot pair for the env-gated replay test belongs to the same check (the Byron offset on real data) | needs the preview host's sync to finish, a fresh Mithril copy and a preprod download | VNODE-523 (M7.3.14) | the preview host's sync finishes |
| 3.15: the devnet checks (the `PraosState` at slot 0 against `cardano-cli query protocol-state`, the Babbage-to-Conway `NewEpochState` against the oracle dump after the devnet fork epoch), the golden `LedgerState_Byron` row, and the module's status file. Done offline: all 11 `translate_era` / `translate_chain_dep_state` rows agree byte for byte (frozen since M7.4.15a), the 5 `translate_era` diff counts agree, no translated state keeps an `UndecodedTerm`, and the 18 datum and script probes (`datum_memo_probes.json`) give Haskell's bytes or refusal offset | no devnet; the Byron row needs the Byron ledger codec (M7.4.27, DEFER-LOW) | VNODE-530 (M7.3.15), In Progress; devnet lane M7.0.6 with 3.16's capture | a devnet run with 3.16's capture; M7.4.27 for the Byron row |
| 3.16's held remainder. Built (branch `m7.3.16-cardano-initial-state`, VNODE-540, closes BHFC-7): `protocol_info_cardano` and the genesis `ExtLedgerState` (Byron `genesisUtxo` for `nonAvvmBalances`, `injectInitialExtLedgerState`, the current era's `injectIntoTestState` including the pre-Conway ones, `seedInitialStakeSnapshots`), fed to the kernel on an empty database; the two `shelley_initialfunds_neg_coin` start-up xfails pass; equal to the Haskell devnet snapshot at slot 1349. 3.16b (VNODE-746, interim, Elder-approved): `run.py` seeds the legacy stake copy from `pInfoInitLedger` on an empty database, so epoch 2's sigma is Haskell's (rewards from epoch 3 held off with M7.4.23a / M7.4.15b / M7.4.25 / M7.6.9). 3.16c (VNODE-746, Elder's decision of 2026-12-26, deliberate divergence): the forge fails closed where its stake is not provably Haskell's (`NodeKernel.leader_stake_unproven`): it leads only in the held state's epoch and the next one (epochs 0 and 1 of a genesis start, the snapshot's two after a Mithril start), never on the legacy copy, and treats every other slot as not its own (one `forge.FailClosed` warning per epoch); the gate and the seed go together at C2. Held: (1) the 48 h devnet sync from slot 0 next to both Haskell nodes; (2) the `init_ext_ledger_state` oracle op (direct `pInfoInitLedger` check, skipped test); (3) AVVM balances (`makeRedeemAddress`); (4) Byron-from-genesis replay; (5) the `run.py` file order with 3.14b and 3.17b | (1) the devnet lane; (2) Elder's image order; (3) M7.4.27; (4) DEFER-LOW; (5) 3.14b and 3.17b merge main after 3.16 | (1) VNODE-540; (2) VNODE-540; (3) VNODE-584; (4) VNODE-584; (5) VNODE-523, VNODE-684 | each owner lands |
| ~~3.17b: `SlotClock` and `SlotConfig` replaced by the HFC `BlockchainTime`, the epoch call sites swapped, `slot_arithmetic.py` deleted; moving `byronEraParams`/`shelleyEraParams` out of the live HFC test (VNODE-550 follow-up)~~ Built 2026-12-29 on `m7.3.17b-hardfork-time-wiring` (C2 cutover train, after 6.9d): the node creates `hardForkBlockchainTime` in `runWith`'s order, the forge loop runs on `knownSlotWatcher btime`, FORGE-6 gates 3/4 read epochs from `epochInfoLedger`; `slot_arithmetic.py`, `SlotClock`, `NodeConfig.slot_length`/`epoch_length` deleted; the live HFC test uses the node's era params. Held: the preprod/preview epoch and `wallclockToSlot` checks and the preprod Mithril `PraosState` tick (ops data), and the devnet InFutureCheck (moved to 7.13) | the `m7.int.c2` rehearsal, then merge; the 3.14b dependency (PR #307) | VNODE-684 (M7.3.17b), In Progress | the rehearsal passes and Elder merges |
| M7.3.12's devnet era-transition check (R3) | no devnet; 3.12 stays *merged* | VNODE-512 (M7.3.12) | a devnet run |
| The chain-order view read through the legacy header decoder | interim | M7.6.9 (VNODE-566) | the ChainDB cutover |
| ~~Conway's next-epoch parameters read by projection from the undecoded gov state~~ Done in M7.4.3b: the codec types a Conway gov state at load, so the accessors read the typed record; the projection is left only for a store-held `StoredPulserGovState` (every field decoded at load) and an explicitly built `UndecodedGovState`. The pre-Conway `ShelleyGovState` read stays held (milestones, S0/S4) | ~~the gov state is not typed in the `NewEpochState` codec~~ | M7.4.3b (VNODE-777) | done |
| The cross-era forecasts | need the TPraos forecast (3.11b and TICKF are done) | VNODE-585, VNODE-583, M7.4.24 (VNODE-581) | those land |
| Genesis start-up error texts (JSON syntax errors, the hash/decode order, the Dijkstra section) | needs an Elder decision: port them or approve the gap | VNODE-632, Backlog; aeson texts VNODE-677 (M7.2.10c) | Elder's call |
| Dijkstra, Peras round queries, Genesis mode | not in the 11.2.4 target (NEW items) | upgrade track, VNODE-598 | an 11.3.x becomes the stable release |

**Both lanes:** the 70 numbered critical gaps at the top of the [consensus gap page](../../specs/gaps/consensus.md) that still say `Our status: TODO` (Phase 1 pipeline, M6.10 audit) were never triaged against the M7 modules. No card owns them yet; each needs closing, an owner, or a not-applicable note.
