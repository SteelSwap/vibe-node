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
| `network/handshake/api.py`: `accept_or_refuse`, `encode_versions`, `decode_query_result` | `Ouroboros.Network.Protocol.Handshake.Client` (`Client.hs:175-222`) | — (implemented, m7.8.1a) |
| `network/handshake/api.py`: `Accept`, `Refuse`, `Acceptable`, `Queryable`, `HandshakeCallbacks`, `CodecCBORTerm`, `VersionDataCodec`, `MAX_TRANSMISSION_UNIT`, `SHORT_WAIT_S` | `Ouroboros.Network.Handshake.{Acceptable,Queryable}`, `Ouroboros.Network.Handshake`, `Ouroboros.Network.CodecCBORTerm`, `Handshake.Codec` limits | — (types) |
| `network/node_to_client/version.py`: `NodeToClientVersion`, `NODE_TO_CLIENT_VERSION_BIT`, `NodeToClientVersionData` (with `acceptable_version`), `node_to_client_version_codec`, `node_to_client_version_data_codec` | `Cardano.Network.NodeToClient.Version` (`cardano-diffusion/api/.../Version.hs:70-156`) | — (implemented, m7.8.1a) |
| `consensus/ledger/query.py`: `Query` (`BlockQuery`, `GetSystemStart`, `GetChainBlockNo`, `GetChainPoint`, `DebugLedgerConfig`), `QueryFootprint` (reified as each block query's `footprint`), `BlockSupportsLedgerQuery`, `QueryEncoderUnsupportedQuery`, `query_name`, `QueryVersion` | `Ouroboros.Consensus.Ledger.Query` (`Query.hs:101-359`), `Ledger.Query.Version` | — (types) |
| `consensus/ledger/query.py`: `QueryIfCurrent`, `QueryAnytime` (`GetEraStart`), `QueryHardFork` (`GetInterpreter`, `GetCurrentEra`), `HardForkQueryResult`, `SingleEraInfo`, `MismatchEraInfo`, `EraMismatch` | `O.C.HardFork.Combinator.Ledger.Query`, `.Info`, `.AcrossEras` | — (types) |
| `consensus/ledger/query.py`: `query_is_supported_on_version`, `query_is_supported_on_node_to_client_version`, `query_supported_versions`, `answer_query` | `queryIsSupportedOnVersion`, `queryIsSupportedOnNodeToClientVersion`, `querySupportedVersions`, `answerQuery` (`Query.hs:250-351`) | m7.8.6, m7.8.12 |

Consumer unit tests can use `FakeQueryAnswerer` (`testing/fakes/n2c.py`), which answers recorded queries and fails
closed on the rest.

## Handshake V23 (m7.8.1)

Part a (VNODE-654) ports the N2C handshake as pure functions; nothing is wired into the running node yet. Part b
(after the wave D networking PR) moves the N2C server onto it, deletes the pre-M7 V16-V20 table and the version
fallback in `network/handshake_protocol.py`, and supervises each N2C connection so one protocol error closes the
socket.

```mermaid
flowchart LR
  B["proposal bytes"] --> D["decode_handshake_message<br/>(codecHandshake, StPropose)"]
  D -->|"decoder failure / over 5760 bytes"| X["no reply,<br/>connection ends"]
  D --> P["handshake_server_peer<br/>(handshakeServerPeer)"]
  P --> A["accept_or_refuse<br/>(greatest common version)"]
  A -->|"none in common"| R1["MsgRefuse VersionMismatch [32791]"]
  A -->|"data do not decode"| R2["MsgRefuse HandshakeDecodeError<br/>'unknown encoding: ' ++ show t"]
  A -->|"magic differs"| R3["MsgRefuse Refused<br/>'version data mismatch: ...'"]
  A -->|"agreed, query"| Q["MsgQueryReply (local table)"]
  A -->|"agreed"| OK["MsgAcceptVersion 32791 [magic, query]"]
```

| vibe (`packages/vibe-cardano/src/vibe/cardano/…`) | Haskell counterpart (11.2.4 pins) |
|---|---|
| `network/node_to_client/version.py`: bit-15 version codec, `[magic, query]` data codec, `acceptable_version` | `Cardano.Network.NodeToClient.Version` (`Version.hs:84-156`) |
| `network/node_to_client/versions.py`: `supported_node_to_client_versions` (`{V23: CardanoNodeToClientVersion19}`), `limit_to_latest_released_version`, `std_version_data_ntc`, `local_responder_versions` | `Ouroboros.Consensus.Cardano.Node` (`Node.hs:303-349`), `Ouroboros.Consensus.Node` (`Node.hs:795-802`, `1060-1065`, `1188-1199`) |
| `network/handshake/api.py`: `accept_or_refuse`, `encode_versions`, `decode_query_result` | `Handshake.Client` (`Client.hs:175-222`) |
| `network/handshake/server.py`: `handshake_server_peer`, `run_handshake_server`, `run_n2c_handshake_server` | `Handshake.Server` (`Server.hs:23-48`), `runHandshakeServer` (`Handshake.hs:238-277`), `runDecoderWithLimit` (`Driver/Limits.hs:281-330`) |
| `network/handshake/codec.py`: `encode_handshake_message`, `decode_handshake_message` | `codecHandshake`, `encodeVersions`, `decodeVersions`, `encodeRefuseReason`, `decodeRefuseReason` (`Codec.hs:108-288`) |
| `binary/term_show.py`: `show_term`, `show_string`, `show_float`, `show_double` | cborg's derived `Show Term`, GHC `showLitString`, `showSignedInt`, `showFloat`/`floatToDigits` |

The pre-M7 helpers in `network/handshake/codec.py` (`build_n2c_version_table`, `encode_n2c_accept_version`,
`_decode_n2c_version_data`) still serve the running server until part b deletes them; m7.8.1a fixed their
`encode_refuse` (N2C-M1: a `NameError` for `HandshakeDecodeError` and `Refused`).

Three behaviours no spec states, all followed from Haskell and recorded in the
[gap analysis](../../specs/gaps/miniprotocols_n2c.md): the magic is a `Word32` although the CDDL says `uint`; version
numbers the codec cannot decode are dropped from a proposal, while a repeated one ends the connection; and the
refusal texts are GHC `show` output. The local server runs with `noTimeLimitsHandshake`
(`cardano-diffusion/lib/Cardano/Network/Diffusion.hs:92-100`): a proposal cut short is never answered, and after
`MsgQueryReply` the node keeps the connection for `handshake_QUERY_SHUTDOWN_DELAY` (20 s).

Verification:

- `packages/vibe-cardano/tests/network/n2c/test_handshake_golden.py`: every branch of the ported functions, with
  expected values and bytes transcribed from the Haskell sources (cited per case), and a derived-`Show` line written
  by cardano-node itself;
- `tests/conformance/cddl/test_n2c_handshake.py` (CDDL sidecar): every message the new codec writes, and the
  server's replies, validate against `handshake-node-to-client.cddl`; 200 generated instances decode
  (Haskell's `prop_encodeHandshakeNodeToClient` and `unit_decodeHandshakeNodeToClient`);
- `tests/conformance/test_n2c_handshake_vectors.py`: byte-for-byte comparison with a live 11.2.4 node on 38
  proposals (valid, old versions, wrong magic, query, malformed data, decoder failures, the size limit). It skips
  until `infra/ledger-oracle/scripts/n2c_handshake_devnet.sh` has been run under the devnet lock and its output
  copied to `tests/conformance/vectors/network/`.

## Protocol types and codecs (m7.8.2a)

LocalTxSubmission, LocalTxMonitor and LocalStateQuery each have a `type` module (states, agency, messages) and a
`codec` module, ported from `Ouroboros.Network.Protocol.<Name>.{Type,Codec}` at the 11.2.4 pins. As in Haskell the
codecs are parametric: the transaction, tx id, slot, rejection, point, query and result payloads are encoder and
decoder parameters, so no ledger or HFC code is involved. The consensus layer fills them in (`GenTx`, `ApplyTxErr`,
`GenTxId`, `SlotNo`, the HFC query codecs of m7.8.6) when the servers of m7.8.10-12 are built.

```mermaid
flowchart LR
  subgraph pkg["network/node_to_client/"]
    LTS["local_tx_submission/<br/>type.py, codec.py"]
    LTM["local_tx_monitor/<br/>type.py, codec.py"]
    LSQ["local_state_query/<br/>type.py, codec.py"]
    DRV["_cbor_codec.py<br/>mkCodecCborLazyBS"]
  end
  PT["network/block.py<br/>encode_point / read_point"] --> LSQ
  BIN["binary/ reader + encoder<br/>(cborg rules)"] --> DRV
  DRV --> LTS & LTM & LSQ
  LTS -.-> S10["LTS server (m7.8.10)"]
  LTM -.-> S11["LTM server (m7.8.11)"]
  LSQ -.-> S12["LSQ server (m7.8.12)"]
  Q86["HFC query codecs (m7.8.6)"] -.-> LSQ
```

| Module (`packages/vibe-cardano/src/vibe/cardano/network/node_to_client/…`) | Haskell counterpart (11.2.4 pins) | Wire format |
|---|---|---|
| `local_tx_submission/type.py`, `codec.py` (`codec_local_tx_submission`) | `Ouroboros.Network.Protocol.LocalTxSubmission.{Type,Codec}` (`Codec.hs:101-175, 241-292`) | `[0, tx]`, `[1]`, `[2, reject]`, `[3]` |
| `local_tx_monitor/type.py`, `codec.py` (`codec_local_tx_monitor`, `cardano_codec_local_tx_monitor`) | `Ouroboros.Network.Protocol.LocalTxMonitor.{Type,Codec}` (`Codec.hs:37-215`); `Cardano.Network.Protocol.LocalTxMonitor.Codec` (always `LocalTxMonitor_V2`) | tags 0-12; `MsgAcquire`/`MsgAwaitAcquire` share `[1]`; `MsgReplyGetSizes` is `[10, [w32, w32, w32]]`; `MsgGetMeasures`/`MsgReplyGetMeasures` `[11]`/`[12, w32, map]` |
| `local_state_query/type.py`, `codec.py` (`codec_local_state_query`, `cardano_codec_local_state_query`) | `Ouroboros.Network.Protocol.LocalStateQuery.{Type,Codec}` (`Codec.hs:41-213`, a stateful codec); `Cardano.Network.Protocol.LocalStateQuery.Codec` (always `LocalStateQuery_V2`) | Acquire `[0, pt]`/`[8]`/`[10]`, Acquired `[1]`, Failure `[2, 0\|1]`, Query `[3, q]`, Result `[4, r]`, Release `[5]`, ReAcquire `[6, pt]`/`[9]`/`[11]`, Done `[7]` |
| `_cbor_codec.py` | `Network.TypedProtocol.Codec.CBOR.mkCodecCborLazyBS` (typed-protocols) | decodes one message, returns it with the bytes after it |

Each codec's `decode(state, data)` (LocalStateQuery: `decode(state, protocol_state, data)`) mirrors Haskell's
state-indexed decoder: the list length and the key are read first, then matched against the state, and a message
decodes only in the state Haskell's `case` gives it. Decoding uses the cborg-rules reader, so non-canonical heads are
accepted and indefinite lengths rejected exactly as cborg does. The LocalTxMonitor version gates only the encoder.

N2C has no per-state byte or time limits in Haskell (the servers run under `runPeer`, not `runPeerWithLimits`), and
the mux ingress limit is `0xffffffff` bytes per protocol; see the [N2C gap entries](../../specs/gaps/miniprotocols_n2c.md).

The flat pre-M7 modules `network/local_txsubmission*.py`, `local_txmonitor*.py` and `local_statequery*.py` still back
the running servers; the server modules m7.8.10-12 switch to the new codecs and delete them.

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
(`packages/vibe-cardano/tests/network/n2c/test_n2c_contracts.py`). The protocol codecs are checked three ways:
every constructor's bytes and the full state-by-message decode table transcribed from each `Codec.hs`, with the
consensus N2C goldens (`GenTx`, `GenTxId`, `ApplyTxErr`, `SlotNo`, `Query`, `Result`) as payloads
(`packages/vibe-cardano/tests/network/node_to_client/test_n2c_protocol_codecs.py`); the CDDL lane, which validates
every vibe-encoded message against the Haskell CDDL and decodes seeded generated instances at every agency
(`tests/conformance/cddl/test_{encode,decode}_network.py`); and raw sessions against a live 11.2.4 node, frozen in
`tests/conformance/vectors/network/n2c_sessions.jsonl` by `infra/ledger-oracle/scripts/n2c_session_capture.py` and
replayed by `tests/conformance/test_n2c_session_vectors.py` (skips until the vectors are captured on the devnet). Codec and server modules are verified on the
`CardanoNodeToClientVersion19` golden corpus, the CDDL specs and byte diffs against a live 11.2.4 socket.

## Phase Assignment
**Implementation Phase:** 5 (repair in M7, lane m7.8)
