# Consensus

Ouroboros Praos consensus primitives — epoch nonce evolution, slot arithmetic, and the Hard Fork Combinator validation layer.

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
| `consensus/hardfork/history/` | `Ouroboros.Consensus.HardFork.History` (`EraParams`, `Summary`, `Qry`, `EpochInfo`) | `EraParams`, `SafeZone`, `Bound` (with the Peras round), `EraSummary`, `Summary`, `Qry`, `PastHorizonException`, `Interpreter`, `EpochInfo`; `fixed_epoch_info` is real | 3.4 |
| `consensus/hardfork/combinator/state.py` | `HardFork.Combinator.State(.Types)` | `HardForkState` telescope (`Past` bounds + `Current` state; era = number of past eras), `TransitionInfo`, `HardForkLedgerConfig` | 3.12 |
| `consensus/hardfork/combinator/ledger.py` | `HardFork.Combinator.Ledger` | `HardForkLedgerError` (`FromEra` / `WrongEra`), `HardForkEnvelopeErr`, `TickedHardForkLedgerState` | 3.13 |
| `consensus/hardfork/combinator/protocol.py` | `HardFork.Combinator.Protocol` | `HardForkValidationErr`, `HardForkLedgerView`, `HardForkConsensusConfig`, tick / update / reupdate | 3.13 |
| `consensus/hardfork/combinator/mempool.py` | `HardFork.Combinator.Mempool` | `HardForkApplyTxErr` (`FromEra` / `WrongEra`) | 3.13 |
| `consensus/ledger/extended.py` | `Ouroboros.Consensus.Ledger.Extended` | `ExtLedgerState` (ledger, header and Peras state), the four `ExtValidationError` constructors, `PerasState` placeholder, `TopLevelConfig`; codec encodes a list of 3 and decodes 2 or 3 | 3.13, 3.14 |
| `consensus/hardfork/cardano/protocol_params.py` | `Cardano.Node` (`CardanoProtocolParams`), cardano-node `Protocol/Cardano.hs` | hard fork triggers, `cardanoProtocolVersion` 11.6 (12.0 with experimental hard forks) | 3.7 |
| `consensus/hardfork/cardano/node.py` | `Node.ProtocolInfo`, `protocolInfoCardano` | `ProtocolInfo` (config + genesis `ExtLedgerState`) | 3.16 |
| `consensus/blockchain_time.py` | `Ouroboros.Consensus.BlockchainTime` | `SystemStart`, `RelativeTime`, `SlotLength`, `SystemTime`, `BlockchainTime`, `CurrentSlot` | 3.17 |
| `consensus/in_future_check.py` | `ChainSync.Client.InFutureCheck` | `ClockSkew` (default 2 s), `FarFutureHeaderException` | 3.17 |

```mermaid
flowchart LR
    BT[blockchain_time<br/>SystemTime, CurrentSlot] --> H[hardfork.history<br/>Summary, Qry, EpochInfo]
    H --> S[combinator.state<br/>HardForkState telescope]
    E[cardano.eras<br/>CardanoEra] --> S
    S --> L[combinator.ledger<br/>tick / apply, WrongEra]
    S --> P[combinator.protocol<br/>tick / update ChainDepState]
    L --> X[ledger.extended<br/>ExtLedgerState]
    P --> X
    L --> M[combinator.mempool<br/>applyTx, WrongEra]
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

## Modules

### Nonce Evolution

Epoch nonces are the source of per-slot leader-election randomness. Each epoch's nonce derives from the previous epoch's nonce combined with VRF outputs from the stability window (first 2/3 of the epoch).

::: vibe.cardano.consensus.nonce
    options:
      show_source: false
      members_order: source

### Slot Arithmetic

Wall-clock to slot conversion, epoch boundary detection, and slot timing for the forge loop.

::: vibe.cardano.consensus.slot_arithmetic
    options:
      show_source: false
      members_order: source

### Hard Fork Combinator

Legacy multi-era validation dispatch. Nothing on the node's path imports it; its `Era` enum and protocol-version transition detection were deleted in M7.3.2, and 3.4, 3.12 and 3.17 replace or delete the rest.

::: vibe.cardano.consensus.hfc
    options:
      show_source: false
      members_order: source

### Real Points

`RealPoint` is the point of an actual block: a slot and a header hash, never genesis. It ports `Ouroboros.Consensus.Block.RealPoint` and is its own type, not an alias of the network `Point`, because code that holds one (ImmutableDB and VolatileDB lookups, ChainDB iterators, LedgerDB snapshots) never has to handle genesis. `point_to_with_origin_real_point` and `with_origin_real_point_to_point` convert between the two, mapping genesis to `Origin`. Ordering is by slot, then hash, and the CBOR codec writes `[slot, hash]` byte for byte as `encodeRealPoint` does. `decode_real_point` is a decoder over the shared binary token reader (`vibe.cardano.binary`), like Haskell's `decodeRealPoint`: it reads one point from a `Decoder` and leaves the rest of the input to the caller, so it composes inside larger decoders, and `decode_full_decoder` runs it over a whole input. The genesis point (the empty list) fails to decode as a `RealPoint`.

::: vibe.cardano.consensus.block.real_point
    options:
      show_source: false
      members_order: source
