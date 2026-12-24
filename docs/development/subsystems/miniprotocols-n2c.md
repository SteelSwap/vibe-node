# Miniprotocols (Node-to-Client)

## Overview
Local chain-sync, local tx-submission, local state-query, and local tx-monitor for wallet and tool communication via Unix sockets.

The target is the Haskell node 11.2.4: one node-to-client version, `NodeToClientV_23`
(encoded `23 | 0x8000 = 32791`), mapped by consensus to `CardanoNodeToClientVersion19`.

## Governing Specs
| Spec Source | Key Sections |
|-------------|-------------|
| ouroboros-network local protocol specs | See [specs index](../../specs/index.md) |
| N2C handshake CDDL | `vendor/ouroboros-network/cardano-diffusion/protocols/cddl/specs/handshake-node-to-client.cddl` |
| N2C golden corpus | `vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/QueryVersion3/CardanoNodeToClientVersion19/` (195 files) |

## Haskell Package Structure
ouroboros-network-protocols. Same typed-protocols state machine framework as N2N but over Unix sockets / named pipes.
The handshake framework lives in `ouroboros-network` (`Ouroboros.Network.Protocol.Handshake.*`), the N2C version in
`cardano-diffusion` (`Cardano.Network.NodeToClient.Version`), and the LocalStateQuery `Query` type in
`ouroboros-consensus` (`Ouroboros.Consensus.Ledger.Query` plus the hard-fork combinator's query layer).

## Contracts

The N2C contracts are the types and interfaces other systems code against. Each one mirrors a Haskell API
module field by field; functions that are not implemented yet raise `NotImplementedError` and are filled in
place by the module named in the table. Contract modules import only the standard library and other
contracts (`tests/contracts/test_api_layering.py`).

```mermaid
flowchart LR
  subgraph contracts[N2C contracts]
    HS["network/handshake/api.py<br/>Versions, RefuseReason, messages,<br/>Accept/Acceptable/Queryable, acceptOrRefuse"]
    V["network/node_to_client/version.py<br/>NodeToClientVersion (V23),<br/>NodeToClientVersionData"]
    Q["consensus/ledger/query.py<br/>Query, QueryIfCurrent/Anytime/HardFork,<br/>MismatchEraInfo, EraMismatch"]
  end
  V --> HS
  Q --> V
  HS -.-> N2N["N2N handshake (m7.7.4)"]
  HS -.-> H81["N2C handshake V23 (m7.8.1)"]
  Q -.-> C86["LSQ query codecs (m7.8.6a; arguments m7.8.6b)"]
  Q -.-> S812["LSQ server and answers (m7.8.12, m7.8.13)"]
```

| Contract (`packages/vibe-cardano/src/vibe/cardano/…`) | Haskell counterpart (11.2.4 pins) | Stubs filled by |
|---|---|---|
| `network/handshake/api.py`: `HandshakeState`, `MsgProposeVersions`/`MsgReplyVersions`/`MsgQueryReply`/`MsgAcceptVersion`/`MsgRefuse`, `RefuseReason` (`VersionMismatch`, `HandshakeDecodeError`, `Refused`), `HandshakeProtocolError`, `HandshakeResult` | `Ouroboros.Network.Protocol.Handshake.Type` (`framework/.../Handshake/Type.hs:43-171`) | — (types) |
| `network/handshake/api.py`: `Version`, `Versions`, `VersionTable`, `simple_singleton_versions`, `update_version_data`, `fold_map_versions`, `combine_versions` | `Ouroboros.Network.Protocol.Handshake.Version` (`Version.hs:51-113`) | — (implemented) |
| `network/handshake/api.py`: `accept_or_refuse`, `encode_versions`, `decode_query_result` | `Ouroboros.Network.Protocol.Handshake.Client` (`Client.hs:175-222`) | m7.8.1 |
| `network/handshake/api.py`: `Accept`, `Refuse`, `Acceptable`, `Queryable`, `HandshakeCallbacks`, `CodecCBORTerm`, `VersionDataCodec`, `MAX_TRANSMISSION_UNIT`, `SHORT_WAIT_S` | `Ouroboros.Network.Handshake.{Acceptable,Queryable}`, `Ouroboros.Network.Handshake`, `Ouroboros.Network.CodecCBORTerm`, `Handshake.Codec` limits | — (types) |
| `network/node_to_client/version.py`: `NodeToClientVersion`, `NODE_TO_CLIENT_VERSION_BIT`, `NodeToClientVersionData`, `node_to_client_version_codec`, `node_to_client_version_data_codec` | `Cardano.Network.NodeToClient.Version` (`cardano-diffusion/api/.../Version.hs:70-156`) | m7.8.1 |
| `consensus/ledger/query.py`: `Query` (`BlockQuery`, `GetSystemStart`, `GetChainBlockNo`, `GetChainPoint`, `DebugLedgerConfig`), `QueryFootprint` (reified as each block query's `footprint`), `BlockSupportsLedgerQuery`, `QueryEncoderUnsupportedQuery`, `query_name`, `QueryVersion` | `Ouroboros.Consensus.Ledger.Query` (`Query.hs:101-359`), `Ledger.Query.Version` | — (types) |
| `consensus/ledger/query.py`: `QueryIfCurrent`, `QueryAnytime` (`GetEraStart`), `QueryHardFork` (`GetInterpreter`, `GetCurrentEra`), `HardForkQueryResult`, `SingleEraInfo`, `MismatchEraInfo`, `EraMismatch` | `O.C.HardFork.Combinator.Ledger.Query`, `.Info`, `.AcrossEras` | — (types) |
| `consensus/ledger/query.py`: `query_is_supported_on_version`, `query_is_supported_on_node_to_client_version`, `query_supported_versions`, `query_encode_node_to_client`, `query_decode_node_to_client` | `queryIsSupportedOnVersion`, `queryIsSupportedOnNodeToClientVersion`, `querySupportedVersions` (`Query.hs:316-351`), `queryEncodeNodeToClient`, `queryDecodeNodeToClient` (`Query.hs:408-499`) | — (implemented, m7.8.6a) |
| `consensus/ledger/query.py`: `answer_query` | `answerQuery` (`Query.hs:250-276`) | m7.8.12 |

The handshake CBOR codec currently in use sits next to the contract in `network/handshake/codec.py`; m7.8.1 (N2C)
and m7.7.4 (N2N) replace it with a port of `codecHandshake` over the contract types. Consumer unit tests can use
`FakeQueryAnswerer` (`testing/fakes/n2c.py`), which answers recorded queries and fails closed on the rest.

## LocalStateQuery `Query` codec (m7.8.6a)

A query on the wire has three nested layers, each its own Haskell codec. vibe answers for the Cardano block,
so the block query is always the hard fork one, and each era's query inside it is that era's own codec.

```mermaid
flowchart TB
  Q["Query (top level)<br/>[0, block query] · [1] GetSystemStart · [2] GetChainBlockNo<br/>[3] GetChainPoint · [4] DebugLedgerConfig<br/><i>Ledger/Query.hs:408-499</i>"]
  H["Hard fork BlockQuery<br/>[0, NS] QueryIfCurrent · [3: 1, [0], era] QueryAnytime GetEraStart<br/>[2, [0|1]] QueryHardFork GetInterpreter/GetCurrentEra<br/><i>SerialiseNodeToClient.hs:394-488</i>"]
  NS["NS = [era index, era query]<br/><i>AcrossEras.hs:128-158</i>"]
  B["Byron (era 0)<br/>DEFER-LOW: ByronBlockNotSupported"]
  S["Shelley BlockQuery (eras 1-6)<br/>[tag] · [9, q] GetCBOR · [34, 0|1] GetLedgerPeerSnapshot<br/><i>Shelley/Ledger/Query.hs:721-889</i>"]
  D["Dijkstra (era 7)<br/>upgrade track: UnsupportedEra"]
  Q --> H --> NS
  NS --> B
  NS --> S
  NS --> D
```

| Module (`packages/vibe-cardano/src/vibe/cardano/…`) | Haskell counterpart (11.2.4 pins) |
|---|---|
| `consensus/ledger/query.py`: `query_encode_node_to_client`, `query_decode_node_to_client`, `query_is_supported_on_version`, `query_is_supported_on_node_to_client_version`, `query_supported_versions` | `Ouroboros.Consensus.Ledger.Query` (`Query.hs:316-351`, `408-499`) |
| `consensus/hardfork/combinator/serialise_node_to_client.py`: `encode_hard_fork_block_query`, `decode_hard_fork_block_query`, `block_query_is_supported_on_version`, `QueryAnytime`/`QueryHardFork`/`EraIndex` codecs, `HardForkEncoderException` | `SerialiseNodeToClient (HardForkBlock xs) (SomeBlockQuery …)` (`SerialiseNodeToClient.hs:394-488`), `Serialise (Some QueryAnytime)` (`HardFork/Combinator/Ledger/Query.hs:557-569`), `Serialise (EraIndex xs)` (`SingleEraBlock.hs:177-183`), HFC `blockQueryIsSupportedOnVersion` (`HardFork/Combinator/Ledger/Query.hs:250-266`), `HardForkEncoderException` (`Serialisation/Common.hs:326-361`) |
| `consensus/shelley/query.py`: the argument-free constructors, `GetCBOR`, `GetLedgerPeerSnapshot`, `encode_shelley_query`, `decode_shelley_query`, `ShelleyEncoderUnsupportedQuery` | `BlockQuery (ShelleyBlock proto era)` (`Shelley/Ledger/Query.hs:123-330`), `encodeShelleyQuery`/`decodeShelleyQuery` (`:721-889`), `blockQueryIsSupportedOnVersion` (`:476-513`), `Shelley/Node/Serialisation.hs:238-246, 407-417` |
| `consensus/hardfork/combinator/network_version.py`, `consensus/shelley/network_protocol_version.py`, `consensus/byron/network_protocol_version.py`, `consensus/hardfork/cardano/node_to_client_versions.py` | `HardFork.Combinator.NetworkVersion` (`NetworkVersion.hs:40-120`), `ShelleyNodeToClientVersion15`, `ByronNodeToClientVersion1`, `CardanoNodeToClientVersion19` and `supportedNodeToClientVersions` (`Cardano/Node.hs:303-347`) |

Shelley tags in part a: 0, 1, 3, 7, 8, 9 (`GetCBOR`, recursive), 11-14, 16, 18, 23, 24, 29, 32, 33, 34 (peer kind 0/1),
37 and 38. The decoder takes Haskell's branch for every `(len, tag)`, including the `requireCG` gate. The gate
fails the Conway-only tags 23, 25-28, 30-33, 35 and 39 before Conway with Haskell's text, before any argument is
read. The 17 tags with a ledger-typed argument (2, 6, 10, 15, 17, 19, 20, 22, 36 need the M7.1.4 address,
credential, `TxIn` and key-hash decoders; 25-28, 30, 31, 35, 39 need M7.1.9) raise `NotImplementedError` naming
m7.8.6b once they are past the gate. Every other `(len, tag)` fails exactly as `decodeShelleyQuery` does. The
spec-vs-Haskell gap is [N2C gap: the LocalStateQuery `query`](../../specs/gaps/miniprotocols_n2c.md).

**Evidence.** The vendored `Query_*` goldens are `encodeNodeToClient` of a `SomeBlockQuery`, the hard fork or
bare Shelley block query without the top-level `[0, …]` (`testQuery "Query"`, `Golden.hs:384`). 59 of them
decode to the Haskell example value and re-encode byte for byte, through the golden harness
(`tests/conformance/golden/golden_adapters/network.py`) and through
`packages/vibe-cardano/tests/network/n2c/test_lsq_query_codec.py`. That is 8 queries × 6 eras, `Query_HardFork`,
both `Query_Anytime*`, and the 8 `shelley/` files. The same test reads the per-constructor tag, length, footprint
and `requireCG` table from the vendored `Shelley/Ledger/Query.hs`. It also checks every negative branch against
Haskell's `fail` text. Still registered as strict xfails: the 7 `GetNonMyopicMemberRewards` goldens (m7.8.6b),
the 9 Dijkstra goldens (`UnsupportedEra`, upgrade track) and `Query_Byron` (DEFER-LOW). No live-socket check
is needed: the codec is pure, and the goldens are the Haskell encoder's own output.

## Module Decomposition
- Handshake (shared framework with N2N) and the N2C version
- Local chain-sync
- Local tx-submission
- Local state-query (`Query` type, HFC query layer, Shelley `BlockQuery` tags 0-39)
- Local tx-monitor

## Library Recommendations
*To be populated during Phase 1 analysis (M1.8)*

## Test Strategy
Contract types are checked field by field against the vendored Haskell definitions and the handshake CDDL
(`packages/vibe-cardano/tests/network/n2c/test_n2c_contracts.py`). Codec and server modules are verified on the
`CardanoNodeToClientVersion19` golden corpus, the CDDL specs and byte diffs against a live 11.2.4 socket.

## Phase Assignment
**Implementation Phase:** 5 (repair in M7, lane m7.8)
