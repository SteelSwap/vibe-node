# Consensus

Ouroboros Praos consensus primitives — epoch nonce evolution, the hard-fork blockchain time and era history, and the Hard Fork Combinator validation layer.

The `vibe.cardano.consensus` package `__init__` re-exports nothing: import each symbol from the module that defines it, as Haskell code imports from the defining `Ouroboros.Consensus.*` module. This keeps the consensus contract modules importable without dragging in implementation code (contract-layering guard, `tests/contracts/test_api_layering.py`). Chain order has one home, `comparePraos` (`Ouroboros.Consensus.Protocol.Praos.Common`), which the rework ports in M7.3.5.

## Contracts (m7.3.0a)

The Praos and header-validation contracts: Haskell records and functions at
their final paths, with stubs until their plan modules land. The module map is
in [Consensus subsystem](../../../development/subsystems/consensus.md#contracts).

`PraosState`, its CBOR codec, `tick_chain_dep_state`, `reupdate_chain_dep_state`,
`is_new_epoch` and `mk_praos_params` are implemented (m7.3.3); see
[PraosState](../../../development/subsystems/consensus.md#praosstate-m733).

::: vibe.cardano.consensus.protocol.abstract
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.protocol.praos_common
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.protocol.praos
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.protocol.leader
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.protocol.hotkey
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.header_validation
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.shelley.block
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.shelley.integrity
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.forecast
    options:
      show_source: false
      members_order: source

## Hard fork and time contracts (M7.3.0b)

The hard fork combinator (HFC), the era index, the extended ledger state and the blockchain clock have contract modules at their final paths. A contract holds the types, the error constructors and the function signatures that every other system codes against; the function bodies land in the S3b implementation modules named in each stub (`m7.3.2` … `m7.3.17`). Contract modules import only the standard library and other contracts.

| Module | Haskell counterpart | What the contract fixes | Implemented in |
|--------|--------------------|-------------------------|----------------|
| `consensus/hardfork/cardano/eras.py` | `Ouroboros.Consensus.Cardano.Block` (`CardanoEras`), disk tags in `Cardano/Node.hs` | `CardanoEra` 0 (Byron) … 6 (Conway); block tags 0 = Byron EBB, 1 = Byron, 2 … 7 = Shelley … Conway; Dijkstra (index 7, tag 8) raises `UnsupportedEra` | 3.2 (implemented, see below) |
| `consensus/hardfork/history/` | `Ouroboros.Consensus.HardFork.History` (`EraParams`, `Summary`, `Qry`, `EpochInfo`) | `EraParams`, `SafeZone`, `Bound` (with the Peras round), `EraSummary`, `Summary`, `Qry`, `PastHorizonException`, `Interpreter`, `EpochInfo`; `fixed_epoch_info` is real | 3.4 (implemented, see below) |
| `consensus/hardfork/combinator/state.py` | `HardFork.Combinator.State(.Types)` | `HardForkState` telescope (`Past` bounds + `Current` state; era = number of past eras), `TransitionInfo`, `HardForkLedgerConfig` | 3.12 (implemented, see below); era translations 3.15 |
| `consensus/hardfork/combinator/ledger.py` | `HardFork.Combinator.Ledger` | `HardForkLedgerError` (`FromEra` / `WrongEra`), `HardForkEnvelopeErr`, `TickedHardForkLedgerState` | 3.13; `hard_fork_summary` 3.12 |
| `consensus/hardfork/combinator/protocol.py` | `HardFork.Combinator.Protocol` | `HardForkValidationErr`, `HardForkLedgerView`, `HardForkConsensusConfig`, tick / update / reupdate | 3.13 |
| `consensus/hardfork/combinator/mempool.py` | `HardFork.Combinator.Mempool` | `HardForkApplyTxErr` (`FromEra` / `WrongEra`); the hard fork `LedgerSupportsMempool`, `TxLimits` and `HasTxId` (`HardForkLedgerSupportsMempool`, `HardForkValidatedGenTx`) over a per-era instance table (`era_ledger_supports_mempool`) | 3.13; 8.9a measures; 8.9c the rest |
| `consensus/hardfork/combinator/inject_txs.py` | `HardFork.Combinator.InjectTxs` | `matchTx` (`match_tx`) and `rematchValidatedTxs` (`rematch_validated_txs`, `ReapplyTxs`/`ApplyTxs`), both decoding through the real `GenTx` codecs (`serialization.gentx.rematch_gentx`; an implementation module, not a contract) | 8.9a; codecs and `rematchValidatedTxs` 8.9c |
| `consensus/ledger/extended.py` | `Ouroboros.Consensus.Ledger.Extended` | `ExtLedgerState` (ledger, header and Peras state), the four `ExtValidationError` constructors, `PerasState` placeholder, `TopLevelConfig`; codec encodes a list of 3 and decodes 2 or 3 | 3.13, 3.14 |
| `consensus/hardfork/cardano/protocol_params.py` | `Cardano.Node` (`CardanoProtocolParams`), cardano-node `Protocol/Cardano.hs` | hard fork triggers, `cardanoProtocolVersion` 11.6 (12.0 with experimental hard forks) | 3.7 |
| `consensus/hardfork/cardano/node.py` | `Node.ProtocolInfo`, `protocolInfoCardano` | `ProtocolInfo` (config + genesis `ExtLedgerState`) | 3.16; `cardano_ledger_config` 3.12 |
| `consensus/blockchain_time.py` | `Ouroboros.Consensus.BlockchainTime` | `SystemStart`, `RelativeTime`, `SlotLength`, `SystemTime`, `BlockchainTime`, `CurrentSlot` | 3.17a (implemented, see below); node wiring 3.17b |
| `consensus/in_future_check.py` | `ChainSync.Client.InFutureCheck` | `ClockSkew` (default 2 s), `FarFutureHeaderException` | 3.17a (implemented, see below); ChainSync wiring in system 7 |

```mermaid
flowchart LR
    BT[blockchain_time<br/>SystemTime, CurrentSlot] --> H[hardfork.history<br/>Summary, Qry, EpochInfo]
    H --> S[combinator.state<br/>HardForkState telescope]
    E[cardano.eras<br/>CardanoEra] --> S
    S --> L[combinator.ledger<br/>tick / apply, WrongEra]
    S --> P[combinator.protocol<br/>tick / update ChainDepState]
    L --> X[ledger.extended<br/>ExtLedgerState]
    P --> X
    S --> I[combinator.inject_txs<br/>matchTx, rematchValidatedTxs]
    I --> M[combinator.mempool<br/>applyTx, txMeasurePhase1/2, WrongEra]
    L --> M
    PP[cardano.protocol_params] --> N[cardano.node<br/>ProtocolInfo]
    X --> N
    H --> F[in_future_check<br/>ClockSkew]
```

On disk an `ExtLedgerState` is `[telescope, headerState, perasState]`. The telescope has one entry per era reached so far, so its length minus one is the `CardanoEra` index. The Peras state is always the default `82 83 01 80 80 80`, because Peras is not enabled in any Cardano era of node 11.2.4. `tests/consensus/test_hfc_contracts.py` checks these facts against the ouroboros-consensus `ExtLedgerState_*` and `Block_*` disk goldens.

## The one era index (M7.3.2)

Every era number in the node goes through `vibe.cardano.consensus.hardfork.cardano.eras`. There are two numberings on the wire and on disk (the table is in [How it works: serialization](../../../how-it-works/serialization.md#which-era-is-this-two-numbers-for-one-era)), and before M7.3.2 vibe had three: `serialization.block.Era` used the block tags with Byron's EBB and main tags swapped, `consensus.hfc.Era` used the era index, and the local state query codec defaulted to index 5, labelled Conway (5 is Babbage). Chain-sync looked a header's NS era index up in the block-tag enum, one era too early: a Conway header (index 6) was decoded as Babbage, which has the same header layout, so the bug was masked on today's Conway chains, while a Babbage header (index 5) was decoded with Alonzo's two-VRF layout.

| Converter | Haskell | Where it is used |
|---|---|---|
| `era_of_block_tag(tag)` → `(CardanoEra, is_ebb)` | `decodeDiskHfcBlock` (`Cardano/Node.hs:186-207`) | the legacy header and body decoders, block-fetch, nonce replay, Mithril import, ledger replay |
| `era_index_of_block_tag(tag)` → `(index, is_ebb)` | the same, total over Dijkstra | the ChainDB chain-sync header wrapper, the ImmutableDB / VolatileDB disk adapter |
| `block_tag_of_era(era, is_ebb=False)` | `encodeDiskHfcBlock` (`Cardano/Node.hs:159-184`) | the forge's block envelope, Mithril nonce bootstrap |
| `era_of_index(index)` | `eraIndexToInt` over `CardanoEras` | chain-sync headers (`[index, tag24 header]`) |
| `era_name(index)` / `ERA_NAMES` | `singleEraName` (`ByronHFC.hs:254-257`, `ShelleyHFC.hs:252-255`) | era-mismatch errors (`encodeEitherMismatch`, `Serialisation/Common.hs:534-563`) |

A tag above 8 raises `UnknownBlockTag` (Haskell's `DecoderErrorUnknownTag "CardanoBlock"`), an index above 7 raises `ValueError` (Haskell's `decodeNS: invalid index`), and Dijkstra (tag 8, index 7) raises `UnsupportedEra` (plan decision D1). Byron headers and blocks raise the typed `ByronBlockNotSupported` (a `NotImplementedError` subclass, so existing `except NotImplementedError` paths are unchanged) at the decode boundary (Byron decoding is M7.2.13) and are dropped, as they already were when the old fallbacks misread them and died on a `TypeError`. The chain-sync header path still passes Dijkstra headers through its structural fallback: M7.3.2 adds no rejection. The forge writes `block_tag_of_era(CONWAY)` and the forged header's `[CONWAY, tag24 header]`, and the tx monitor returns the era index (6) as `MsgReplyNextTx`'s era, where it used to send the transaction's size.

Evidence: `packages/vibe-cardano/tests/consensus/test_cardano_era_index.py` reads every ouroboros-consensus Cardano golden that carries an era number (disk `Block_*`; N2N `Block_*`, `Header_*`, `SerialisedHeader_*`, `GenTx_*`, `GenTxId_*`; N2C `Block_*`, `GenTx*`, `Query_<Era>_*`, `Query_Anytime*`, `ApplyTxErr_*`, `Result_EraMismatch*`) and checks that the number is the era Haskell named the file after, and that the converters round-trip. `tests/conformance/test_cardano_era_index_oracle.py` runs the live 11.2.4 decoders through the ledger oracle: each golden decodes to vibe's era index, and on every era's golden block and header the tags 0 … 255 and NS indices 0 … 255 are rejected by Haskell exactly where vibe raises.

::: vibe.cardano.consensus.hardfork.cardano.eras
    options:
      show_source: false
      members_order: source

For consumer unit tests, `vibe.cardano.testing.fakes.hardfork` re-exports `fixed_epoch_info`, and `vibe.cardano.testing.fakes.clock` provides `FakeClock` (a settable `SystemTime`) and `FakeBlockchainTime`.

## The hard fork history (M7.3.4)

`vibe.cardano.consensus.hardfork.history` ports `Ouroboros.Consensus.HardFork.History` from ouroboros-consensus 5.5.0.0: `EraParams` and `SafeZone`, the `Summary` of `EraSummary` values (`Bound` start, `EraEnd` end, parameters), `summarize` and `mkUpperBound`, `invariantSummary`, the queries (`slotToEpoch`, `slotToEpoch'`, `epochToSlot`, `epochToSlot'`, `epochToSize`, `slotToWallclock`, `wallclockToSlot`, `slotToSlotLength`, `slotToGenesisWindow`) with `runQueryEraIndexed`, `runQuery` and `interpretQuery`, `unsafeExtendSafeZone`, `summaryToEpochInfo`, and the `Serialise` codecs. Time is exact: `RelativeTime` and `SlotLength` are `Fraction` seconds, encoded as integer picoseconds and milliseconds as Haskell does.

| Haskell | vibe | Notes |
|---|---|---|
| `EraParams.hs` (`EraParams`, `SafeZone`, `Serialise`) | `history/era_params.py` | 4 fields, or 5 with a Peras round length; the obsolete `safeBeforeEpoch` `[1, e]` still decodes |
| `Summary.hs` (`Bound`, `EraEnd`, `EraSummary`, `Summary`, `summarize`, `mkUpperBound`, `invariantSummary`) | `history/summary.py` | `Bound` encodes 4 fields and decodes 3 or 4; a `Summary` encodes as an indefinite-length list and decodes keeping the first `n_eras` |
| `Qry.hs` (`evalExprInEra`, `runQueryEraIndexed`, the queries, `Interpreter`) | `history/qry.py` | one private function per `Expr` constructor, with the same era-end guards; oldest era that answers wins |
| `EpochInfo.hs` (`summaryToEpochInfo`, `interpreterToEpochInfo`, `dummyEpochInfo`) | `history/epoch_info.py` | every method raises `PastHorizonException` past the horizon |

```mermaid
flowchart LR
    SH[Shape<br/>EraParams per era] --> SU[summarize<br/>tip + transitions]
    TR[Transitions] --> SU
    SU --> SM[Summary<br/>EraSummary per era]
    SM --> Q[runQueryEraIndexed<br/>oldest era that answers]
    Q -->|answer| A[slot / epoch / time]
    Q -->|no era| PH[PastHorizonException]
    SM --> EI[summaryToEpochInfo]
    SM --> C[CBOR<br/>GetInterpreter]
```

Evidence, all computed by Haskell:

- `packages/vibe-cardano/tests/consensus/test_hfc_history_golden.py`: the N2C `Result_HardFork` golden (the `GetInterpreter` result) and the eight `EraParams` of the `LedgerConfig` golden decode and re-encode byte for byte, and `summarize` of the example shape gives the golden summary.
- `tests/conformance/consensus/test_hfc_history_replay.py` replays the `hfc-history` exporter's vectors (`tests/conformance/vectors/consensus/hfc-history/`, built by `infra/ledger-oracle`, README "HFC history vectors"): 300 summaries from Haskell's own `genSummary`, 200 `summarize` cases from `genShape`, 6 mainnet-, preprod- and devnet-shaped summaries, every slot and epoch up to two past the horizon and times around every bound (picosecond neighbours included), with each answer's era index and `PastHorizonException` at exactly the same arguments; 600 mutated summaries for `invariantSummary`; and 77 CBOR inputs with Haskell's decoder verdict, re-encoding, trailing bytes and `deserialiseOrFail` verdict.

Since part 3.17b the node's path calls the history: the node's clock (`hardForkBlockchainTime`) and the forge loop's epochs (`epochInfoLedger`) go through it, and the single-era `slot_arithmetic.py` is deleted (the library is part 3.17a, below; the wiring is part 3.17b). The Peras round queries are not ported ([gap entry](../../../specs/gaps/consensus.md#consensus-the-hard-fork-history-ports-peras-bounds-and-round-lengths-not-the-peras-round-queries)).

::: vibe.cardano.consensus.hardfork.history.era_params
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.hardfork.history.summary
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.hardfork.history.qry
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.hardfork.history.epoch_info
    options:
      show_source: false
      members_order: source

### The hard-fork clock and the header-in-future check (M7.3.17a)

Module 3.17 is split into two parts. Part 3.17a (this section) is the
library: `hard_fork_blockchain_time` in `consensus/blockchain_time.py`,
`real_header_in_future_check` in `consensus/in_future_check.py`, and
`RunWithCachedSummary` in `consensus/hardfork/history/caching.py`. Part 3.17b
(M7.3.17b, VNODE-684) wires the clock into the node: `node/run.py`
(`_start_blockchain_time`) builds `hardForkBlockchainTime` over the ChainDB's
current ledger in `runWith`'s order (`Node.hs:503-510, 547-563`), replacing
`SlotClock`; the forge loop runs `forge` under `known_slot_watcher(btime, ...)`
and takes the FORGE-6 gates' epochs from `epochInfoLedger`
(`node/forge_loop.py` `tip_and_slot_epochs`); `consensus/slot_arithmetic.py`
and `NodeConfig.slot_length`/`epoch_length` are deleted. The preprod and
preview epoch checks and the preprod Mithril `PraosState` tick are owed
(`docs/status/m7.3.17.toml`); the devnet in-future check moved to 7.13.

| Haskell (ouroboros-consensus 5.5.0.0) | vibe | Notes |
|---|---|---|
| `BlockchainTime/WallClock/HardFork.hs` `hardForkBlockchainTime` (:68-151) | `blockchain_time.hard_fork_blockchain_time` | caches `hardForkSummary cfg <$> getLedgerState`, waits for the system start, forks the slot loop as a linked task on the running event loop |
| `getCurrentSlot'` (:158-176) | `blockchain_time.get_current_slot_` | `CurrentSlotUnknown` and the backoff delay past the horizon, else the slot and the time left in it |
| `checkValidClockChange` (:121-151, a `where` binding) | `blockchain_time.check_valid_clock_change` | the slot never decreases; a rewind within `max_clock_rewind` is traced, a larger one raises `SystemClockMovedBackException` |
| `BlockchainTime/WallClock/Util.hs` `TraceBlockchainTimeEvent` | `TraceStartTimeInTheFuture`, `TraceCurrentSlotUnknown`, `TraceSystemClockMovedBack` | |
| `BlockchainTime/WallClock/Default.hs` `defaultSystemTime`, `waitForSystemStart` (:12-33) | `blockchain_time.default_system_time` | the OS clock minus the system start; the wait traces `TraceStartTimeInTheFuture` (3.17b) |
| `BlockchainTime/API.hs` `knownSlotWatcher` (:57-77) | `blockchain_time.known_slot_watcher` | fingerprint `id`, no initial value, the reader retries on `CurrentSlotUnknown` (3.17b) |
| `getCurrentSlot = readTVar slotVar` (HardFork.hs:89-92) | `BlockchainTime.get_current_slot(tx=None)` | an STM read inside the caller's transaction when given one (3.17b) |
| `HardFork/History/Caching.hs` `runWithCachedSummary` | `history.caching.run_with_cached_summary` | a past-horizon query refreshes the summary once and retries |
| `MiniProtocol/ChainSync/Client/InFutureCheck.hs` `realHeaderInFutureCheck` (:134-176) | `in_future_check.real_header_in_future_check` | onset from `slotToWallclock`; too early when `skew < -(arrival - onset)`, judged on the arrival time; otherwise sleep until the onset |

```mermaid
sequenceDiagram
    participant L as ledger tip
    participant C as RunWithCachedSummary
    participant T as clock loop
    participant B as BlockchainTime
    T->>C: wallclockToSlot(now)
    C-->>T: slot, time left
    Note over C: past the horizon: refresh from L, retry once
    T->>T: checkValidClockChange(prev, new)
    T->>B: publish slot
    T->>T: sleep time left (or the backoff delay)
```

Evidence, all against Haskell's data:

- `tests/conformance/consensus/test_hard_fork_time_vectors.py` runs every
  time of the 300 `hfc-history` summaries (13,317 instants) through
  `get_current_slot_` and every slot (11,872) through the in-future
  judgement: slot, time left and onset equal Haskell's `wallclockToSlot` and
  `slotToWallclock`, and `CurrentSlotUnknown` / `PastHorizonException` come
  exactly where Haskell's query was past the horizon. A stale one-era cache
  gives the same answers after refreshing. On the six Conway devnet
  snapshots of the `hfc-summary` vectors it runs `hard_fork_blockchain_time`
  and the judgement end to end from vibe's decoded ledger state, at every era
  boundary ±1 ps, at the horizon and at sub-slot instants of the 0.1 s slots
  (0.3 s is slot 3; `int(0.3 / 0.1)` is 2), and the epoch and first slot of
  the current slot equal Haskell's.
- `packages/vibe-cardano/tests/consensus/test_hard_fork_blockchain_time.py`
  covers the loop's control flow with a fake clock: new slots are published,
  a rewind within the limit keeps the slot, past the horizon the slot is
  unknown until the ledger moves on, a rewind beyond the limit ends the
  process through the registry, and the in-future check sleeps until the
  onset, rejects without waiting, and uses the arrival time.

Devnet verification pending (3.17b): a header for slot now+1 s is accepted
after waiting and one for now+120 s is rejected, as by the Haskell nodes.

::: vibe.cardano.consensus.blockchain_time
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.hardfork.history.caching
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.in_future_check
    options:
      show_source: false
      members_order: source

### The hard fork telescope (M7.3.12)

The ledger state and the protocol state of the whole chain are each one
`HardForkState`: a telescope with one `Past` entry (start and end `Bound`) per
era already left, and the `Current` era's start and state. Its length is the
era: 7 entries is Conway. This ports `HardFork.Combinator.State` from
ouroboros-consensus 5.5.0.0 (cardano-node 11.2.4):

* `encode_telescope` / `decode_telescope` (`encodeTelescope` /
  `decodeTelescope`, Serialisation/Common.hs:375-411), with `Past` and
  `Current` as `[start, end]` and `[start, state]` (State/Instances.hs:126-154).
  Bounds are written with 4 fields and read with 3 or 4; an empty telescope,
  a ninth entry or a wrong entry size fails as in Haskell, and a Dijkstra
  telescope (8 entries) raises `UnsupportedEra`.
* `most_recent_transition_info`, `reconstruct_summary` and
  `reconstruct_summary_ledger` (`hardForkSummary`), `epoch_info_ledger`:
  the era history a ledger state implies (State.hs:119-168,
  State/Infra.hs:194-300).
* `extend_to_slot`: cross every boundary the current era knows of, at or
  before the slot (State.hs:187-337). The translations are Cardano's
  `CanHardFork` table (`consensus/hardfork/cardano/can_hard_fork.py`, see
  below). A Mithril-started Conway node never crosses one.
* `match_era`: the `WrongEra` check, giving the N2C `MismatchEraInfo`.

`serialise_disk` holds the Cardano disk codecs of the two telescopes
(SerialiseDisk.hs:111-160): `ShelleyLedgerState` for Shelley..Conway, and
for the protocol state `PBftState` (Byron, `consensus/protocol/pbft_state.py`),
`TPraosState` (Shelley..Alonzo, `consensus/protocol/tpraos_state.py`) and
`PraosState` (Babbage, Conway). A current Byron ledger state is kept as one
undecoded term (DEFER-LOW).

`hard_fork_summary` is checked against Haskell on real ledger snapshots:
the ledger oracle's `summary` op (`infra/ledger-oracle`, README "HFC summary
vectors") answers `encode (mkInterpreter (hardForkSummary (configLedger cfg)
st))`, the bytes of a `GetInterpreter` answer, for the two db-analyser 11.2.4
snapshots of the Conway devnet, with their own configuration and with a
`TestDijkstraHardForkAtEpoch` of 2, 3, 5 or 1000 (a known transition, so the
summary gains a Dijkstra era). `tests/conformance/consensus/test_hfc_summary_vectors.py`
decodes the same `state` file with `serialise_disk`, builds the config from
the same file, and requires `encode_interpreter` of vibe's summary to be the
same bytes. The preview snapshot on the local machine was written before
cardano-node 10.7; 11.2.4 cannot read it, and vibe rejects it at the same
byte for the same reason (the pool state's layout changed in ledger-core
1.23), so a preview summary comparison waits for a snapshot an 11.2.4 node
wrote.

::: vibe.cardano.consensus.hardfork.combinator.state
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.hardfork.combinator.serialise_disk
    options:
      show_source: false
      members_order: source

### Shelley and Byron in the hard fork combinator (M7.3.12)

`vibe.cardano.consensus.shelley.ledger` is
`Ouroboros.Consensus.Shelley.Ledger.Ledger` and `ShelleyHFC`:
`ShelleyLedgerState` (tip, the ledger's `NewEpochState`, the blocks counted
after the voting deadline, and the UTxO table handle) with its disk codec
`[2, [tip, NewEpochState, afterVoting]]`; `shelley_era_params` (epoch length
and slot length from the genesis, safe zone ⌈3k/f⌉, Peras only in Dijkstra);
and `shelley_transition`: a protocol-version hard fork is known once next
epoch's adopted parameters carry the next era's major version and `k` blocks
followed the voting deadline. Conway's adopted parameters are read from the
ledger's `ConwayGovState`. The HFC does not read the pre-Conway
`ShelleyGovState` yet (the era translations do, M7.3.15), so a
Shelley..Babbage ledger with a version trigger raises `GovStateNotDecoded`
(docs/specs/gaps/consensus.md).
`vibe.cardano.consensus.byron.ledger` has `byron_era_params` (10k-slot
epochs, safe zone 2k) and the trigger out of Byron. `cardano_ledger_config`
in `hardfork.cardano.node` builds the eight-era `HardForkLedgerConfig` as
`protocolInfoCardano` does.

::: vibe.cardano.consensus.shelley.ledger
    options:
      show_source: false
      members_order: source

::: vibe.cardano.consensus.byron.ledger
    options:
      show_source: false
      members_order: source

### The Byron block and header (M7.2.13a)

`vibe.cardano.consensus.byron.serialisation` is `Ouroboros.Consensus.Byron.Ledger.Block`
and the block and header codecs of `Byron.Ledger.Serialisation` and `Byron.Node.Serialisation`:
`ByronBlock` (the annotated block, its slot and its header hash, `mkByronBlock`),
`ByronHeader` (`getHeader`: the size hint is the block's length plus 9),
`decode_byron_block`/`decode_byron_regular_block`/`decode_byron_boundary_block`,
`byron_binary_block_info` (offset 3, the header annotation's length), the nested-context
codecs (`decodeDiskDepIx`, `decodeDiskDep`, the `GenDepPair`) and the N2N block and header
codecs. Every decoder takes a `ByronCodecConfig(epoch_slots)` (`CodecConfig ByronBlock`).
`register_byron_codecs(cfg)` installs the decoders for disk tags 0 and 1 and the Byron
header in the HFC's strict codecs (`serialization.cardano_block`); `run_node` does that once at
boot with its Byron genesis's epoch size (`kEpochSlots`, M7.2.13b), and registers the same
config with the storage adapter (`storage.cardano_disk.register_byron_codec_config`).
The ledger-side decoders are `vibe.cardano.ledger.eras.byron.chain` (`Cardano.Chain.Block`,
`.Common`, `.Delegation`, `.Slotting`, `.Ssc`, `.Update`, `.UTxO`).

::: vibe.cardano.consensus.byron.serialisation
    options:
      show_source: false
      members_order: source

### The era translations (M7.3.15)

`vibe.cardano.consensus.hardfork.cardano.can_hard_fork` is
`Ouroboros.Consensus.Cardano.CanHardFork`'s `hardForkEraTranslation`, plus
`translateChainDepStateAcrossShelley` and `forecastAcrossShelley` from
`ShelleyHFC`:

- `cardano_ledger_translations(cfg)`: one `Translate` per boundary, the table
  `extend_to_slot` reads. Byron → Shelley is `translateToShelleyLedgerState`
  (`ledger.eras.shelley.api.byron_translation`). The other boundaries are the
  ledger's `translateEra` of the `NewEpochState`
  (`ledger.eras.{allegra,mary,alonzo,babbage,conway}.translation`), with the
  Alonzo and Conway genesis as translation contexts.
- `cardano_chain_dep_state_translations(nonce)`: PBFT → TPraos
  (`translateChainDepStateByronToShelley`). After that it is the identity
  within TPraos and within Praos, and `TranslateProto TPraos Praos` at
  Alonzo → Babbage (`consensus.protocol.praos`).
- `forecast_byron_to_shelley`, `forecast_across_shelley`: the cross-era
  forecast bounds and `OutsideForecastRange`. Inside the bound
  `forecast_across_shelley` runs the Praos `ledgerViewForecastAt` (m7.3.11a);
  out of a TPraos era it waits for m7.3.18, a later slot for m7.4.24's TICKF,
  and the Byron forecast for m7.4.24 (docs/specs/gaps/consensus.md).

The pre-Conway parameter records (`ShelleyPParams`, `AlonzoPParams`,
`BabbagePParams`) and `ShelleyGovState` live in the ledger
(`ledger.eras.{shelley,alonzo,babbage}.pparams`,
`ledger.eras.shelley.governance`). Haskell's own translation is
checked by the ledger oracle's `translate_era` and `translate_chain_dep_state`
ops (infra/ledger-oracle/README.md, "Era translation") of the pinned e3
oracle image. Their vectors are frozen
(`tests/conformance/vectors/consensus/era-translation/vectors.json`) and vibe
agrees on all eleven rows (`tests/conformance/test_era_translation_vectors.py`).
The Babbage to Conway row agrees since M7.4.15a's typed `nesRu` codecs, which
write the pulsing reward update at Conway's encoding as Haskell does.

Three more checks run on every `translate_era` answer (VNODE-530):

- **The table diff.** Haskell's translation returns a UTxO table diff: Byron →
  Shelley inserts the translated UTxO, Shelley → Allegra deletes the AVVM
  stash, every other boundary has none (`noNewTickingDiffs`). vibe's
  translations carry no diff (the LedgerDB, module 6.3, owns the tables), so
  `vibe.tools.oracle.era_translation_vectors.vibe_translation_diff` derives
  vibe's counts from its input and output states. They equal the answer's
  `diff_inserts` / `diff_deletes` on all five rows.
- **No undecoded passthrough.** `undecoded_terms` walks every translated
  ledger and protocol state: none holds an `UndecodedTerm`, which would be
  written back at the source era's version. The inputs hold five (the gov
  state of each ledger golden, which the translations type first; the
  Shelley AVVM stash is a typed `UTxO` since M7.1.8).
- **Memoised datum and script bytes.**
  `tests/conformance/vectors/consensus/era-translation/datum_memo_probes.json`
  (`python -m vibe.tools.oracle.datum_memo_probe_vectors`) holds 18 probes:
  the golden `LedgerState_Alonzo` and `LedgerState_Babbage` with their UTxO
  replaced by outputs carrying datum hashes, inline datums with non-canonical
  CBOR, an inline datum that is not `Data`, and native and Plutus reference
  scripts. Haskell's `upgradeTxOut` keeps the memoised bytes, and vibe writes
  the same translated state for all 11 accepted probes. Haskell refuses the
  other 7 (unknown `Datum`, script and `TxOut` tags, Plutus V3 in Babbage, an
  undecodable native script, Babbage's inline-datum and reference-script
  outputs in an Alonzo state), and vibe refuses each at the same byte
  (`tests/conformance/test_datum_memo_probe_vectors.py`).

::: vibe.cardano.consensus.hardfork.cardano.can_hard_fork
    options:
      show_source: false
      members_order: source

## Modules

### Nonce Evolution

Epoch nonces are the source of per-slot leader-election randomness. Each epoch's nonce derives from the previous epoch's nonce combined with VRF outputs from the stability window (first 2/3 of the epoch).

::: vibe.cardano.consensus.nonce
    options:
      show_source: false
      members_order: source

### Real Points

`RealPoint` is the point of an actual block: a slot and a header hash, never genesis. It ports `Ouroboros.Consensus.Block.RealPoint` and is its own type, not an alias of the network `Point`, because code that holds one (ImmutableDB and VolatileDB lookups, ChainDB iterators, LedgerDB snapshots) never has to handle genesis. `point_to_with_origin_real_point` and `with_origin_real_point_to_point` convert between the two, mapping genesis to `Origin`. Ordering is by slot, then hash, and the CBOR codec writes `[slot, hash]` byte for byte as `encodeRealPoint` does. `decode_real_point` is a decoder over the shared binary token reader (`vibe.cardano.binary`), like Haskell's `decodeRealPoint`: it reads one point from a `Decoder` and leaves the rest of the input to the caller, so it composes inside larger decoders, and `decode_full_decoder` runs it over a whole input. The genesis point (the empty list) fails to decode as a `RealPoint`.

::: vibe.cardano.consensus.block.real_point
    options:
      show_source: false
      members_order: source
