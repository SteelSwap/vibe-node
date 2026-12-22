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
  Q -.-> C86["LSQ query codecs (m7.8.6)"]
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
| `consensus/ledger/query.py`: `query_is_supported_on_version`, `query_is_supported_on_node_to_client_version`, `query_supported_versions`, `answer_query` | `queryIsSupportedOnVersion`, `queryIsSupportedOnNodeToClientVersion`, `querySupportedVersions`, `answerQuery` (`Query.hs:250-351`) | m7.8.6, m7.8.12 |

The handshake CBOR codec currently in use sits next to the contract in `network/handshake/codec.py`; m7.8.1 (N2C)
and m7.7.4 (N2N) replace it with a port of `codecHandshake` over the contract types. Consumer unit tests can use
`FakeQueryAnswerer` (`testing/fakes/n2c.py`), which answers recorded queries and fails closed on the rest.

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
