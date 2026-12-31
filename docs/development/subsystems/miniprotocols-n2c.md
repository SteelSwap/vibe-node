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
  Q -.-> C86["LSQ query codecs (m7.8.6a; arguments m7.8.6b, m7.8.6c)"]
  Q --> S812["LSQ server and answers (m7.8.12, live on the listener; era answers m7.8.13)"]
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
| `consensus/ledger/query.py`: `query_is_supported_on_version`, `query_is_supported_on_node_to_client_version`, `query_supported_versions`, `query_encode_node_to_client`, `query_decode_node_to_client` | `queryIsSupportedOnVersion`, `queryIsSupportedOnNodeToClientVersion`, `querySupportedVersions` (`Query.hs:316-351`), `queryEncodeNodeToClient`, `queryDecodeNodeToClient` (`Query.hs:408-499`) | — (implemented, m7.8.6a) |
| `consensus/ledger/query.py`: `answer_query` | `answerQuery` (`Query.hs:250-276`) | m7.8.12 |

Consumer unit tests can use `FakeQueryAnswerer` (`testing/fakes/n2c.py`), which answers recorded queries and fails
closed on the rest.

## Handshake V23 (m7.8.1)

Part a (VNODE-654) ports the N2C handshake as pure functions. Part b (VNODE-668) runs the node's N2C Unix-socket
listener on it: the pre-M7 V16-V20 table, its encoders and the version fallback in
`network/handshake_protocol.py` are deleted, and each connection is supervised so that one protocol error closes the
socket. cardano-cli 11.2.4 now gets past the handshake (`NodeToClientV_23`). Part c freezes that as evidence:
the same cardano-cli commands, run against vibe's listener and against an 11.2.4 node, must print the same thing and
put the same bytes on the wire (see [cardano-cli differential](#the-cardano-cli-differential-part-c)).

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
| `network/handshake/server.py`: `run_handshake_server_on_bearer`, `HANDSHAKE_QUERY_SHUTDOWN_DELAY_S` (part b) | `runHandshakeServer` over `bearerAsChannel` (`Handshake.hs:256-283`, network-mux `Types.hs:507-530`) |
| `node/inbound_server.py`: `run_n2c_server`, `setup_n2c_mux`, the per-connection `TaskGroup` (part b) | `makeConnectionHandler` (`framework/.../ConnectionHandler.hs:415-479`), `nodeToClientProtocols` (`cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:147-200`), the mux monitor (network-mux `Mux.hs:607-660`) |

### The running listener (part b)

Each N2C connection follows the Haskell connection handler:

```mermaid
sequenceDiagram
  participant C as client (cardano-cli)
  participant H as handle_connection
  participant M as N2C mux (TaskGroup)
  C->>H: MsgProposeVersions (SDUs, any number)
  Note over H: run_handshake_server_on_bearer:<br/>bytes until the proposal is whole,<br/>no time limit, before any mux exists
  alt decoder failure or over 5760 bytes
    H-->>C: (nothing) socket closed
  else refused
    H->>C: MsgRefuse, then socket closed
  else version query
    H->>C: MsgQueryReply, then socket closed
  else agreed (NodeToClientV_23)
    H->>C: MsgAcceptVersion
    H->>M: mux + local chain-sync, tx-submission, state-query, tx-monitor (5, 6, 7, 9)
    Note over M: a responder that throws, or a mux error,<br/>fails the group: everything is cancelled
    M-->>C: socket closed
  end
```

- The handshake reads SDU payloads whatever their mini-protocol number, as `bearerAsChannel` does, and writes the
  reply as one SDU (a refusal text can exceed the 12,288-byte SDU size; Haskell does not split it either).
- After the handshake the mux runs only 5, 6, 7 and 9: an SDU for mini-protocol 0 is `UnknownMiniProtocol` and
  closes the connection.
- The mux and the four responders of a connection run in one `asyncio.TaskGroup`: a responder that throws (a
  decoder failure included) is Haskell's `MiniProtocolException` (`Mux.hs:614-621`) and takes the mux and the socket
  down with it. A responder that returns is a clean exit: the connection stays and the responder is started again,
  as the local inbound governor restarts it (`InboundGovernor.hs:458-470`), so a client can run a protocol again
  after its `MsgDone`.
- Every connection is one task the listener tracks; on shutdown it cancels them.
- Local tx-submission (6) and local tx-monitor (9) run the M7 ports (m7.8.10b,
  [below](#localtxsubmission-server-and-the-applytxerr-codec-m7810ab); m7.8.11a,
  [below](#localtxmonitor-server-m7811a)); both are registered only when the listener has a mempool, which the node
  always passes. Local state-query (7) runs the M7 port when the listener has the node's `TopLevelConfig` and an M7
  ChainDB (m7.8.12c, [below](#localstatequery-on-the-listener-m7812c)), and fails closed until then. The local
  chain-sync server body is still the pre-M7 one until its port (m7.8.14) is wired.

Three behaviours no spec states, all followed from Haskell and recorded in the
[gap analysis](../../specs/gaps/miniprotocols_n2c.md): the magic is a `Word32` although the CDDL says `uint`; version
numbers the codec cannot decode are dropped from a proposal, while a repeated one ends the connection; and the
refusal texts are GHC `show` output. The local server runs with `noTimeLimitsHandshake`
(`cardano-diffusion/lib/Cardano/Network/Diffusion.hs:92-100`): a proposal cut short is never answered. After
`MsgQueryReply` the connection handler sleeps `handshake_QUERY_SHUTDOWN_DELAY` (20 s), but the socket does not wait
for it: the connection manager removes a query connection (`ConnectionManager/Core.hs:903-905`) and the server closes
the socket of a `Disconnected` one (`Server.hs:241-248`), which the m7.8.17a capture measured. Since M7.8.1d the
listener closes the socket right after the reply too (see the [gap analysis](../../specs/gaps/miniprotocols_n2c.md));
until then it held it 20 s.

Verification:

- `packages/vibe-cardano/tests/network/n2c/test_handshake_golden.py`: every branch of the ported functions, with
  expected values and bytes transcribed from the Haskell sources (cited per case), and a derived-`Show` line written
  by cardano-node itself;
- `tests/conformance/cddl/test_n2c_handshake.py` (CDDL sidecar): every message the new codec writes, and the
  server's replies, validate against `handshake-node-to-client.cddl`; 200 generated instances decode
  (Haskell's `prop_encodeHandshakeNodeToClient` and `unit_decodeHandshakeNodeToClient`);
- `tests/conformance/test_n2c_handshake_vectors.py`: byte-for-byte comparison of the pure server with a live
  11.2.4 node on 38 proposals (valid, old versions, wrong magic, query, malformed data, decoder failures, the size
  limit), recorded by `infra/ledger-oracle/scripts/n2c_handshake_devnet.sh` in
  `tests/conformance/vectors/network/n2c_handshake.jsonl`;
- `packages/vibe-cardano/tests/network/n2c/test_n2c_server_cutover.py` (part b): the same 38 proposals sent to the
  running listener over its Unix socket give the same bytes, the same closes and the same silence; then what
  follows each outcome (refusal closes, agreement keeps, query closes right after the reply), a proposal split over two SDUs,
  an SDU on mini-protocol 0 after the handshake, and a decoder failure and an injected exception in one
  mini-protocol, each of which must close the socket within a second, and a responder restarted after `MsgDone`;
- `tests/conformance/cddl/test_n2c_handshake.py::test_running_listener_replies_validate` (part b, CDDL sidecar):
  every message the running listener writes to the 38 proposals is a `handshakeMessage`; the encode and decode
  lanes (`test_encode_network.py`, `test_decode_network.py`) check the ported codec, so their seven N2C handshake
  divergences are closed;
- `tests/conformance/test_n2c_cli_vectors.py` (m7.8.17a, tests 5-6) replaces the earlier check by hand: both
  proposals cardano-cli 11.7.0.0 sends (`8200a119801782182af4` for queries, `8200a119801782182af5` for
  `ping --mode query`), as recorded from the 11.2.4 node, get the node's reply bytes from the pure server and
  from the running listener. The same capture shows the node closing a version-query connection at once, and
  so does the listener since M7.8.1d (`test_version_query_connection_closes_like_haskell`; see
  [cardano-cli conformance](#cardano-cli-conformance-m7817a)).
- `tests/conformance/test_n2c_cli_handshake_vectors.py` (part c): cardano-cli 11.2.4 itself against the running
  listener, below.

### The cardano-cli differential (part c)

Every check above drives vibe with proposals written by us or recorded by our scripts. Part c runs **Haskell's own
client**, cardano-cli 11.7.0.0 from the 11.2.4 release (the tool the evaluator uses), against vibe's real listener
and, with the same commands and binary, against a live 11.2.4 node. The client side matters on its own: cardano-cli
re-checks an accept (`Client.hs:144-170`: an unknown version is `NotRecognisedVersion`, data that do not decode
`HandshakeDecodeError`, data its own `acceptableVersion` refuses `InvalidServerSelection`), and it adds the socket,
SDU framing, the direction bit and close timing, which the pure-server comparison does not see.

```mermaid
sequenceDiagram
  participant CV as cardano-cli (devnet-init image)
  participant RV as relay /ipc/node.socket
  participant P as recording relay (this side)
  participant V as run_n2c_server (magic 42)
  participant CH as cardano-cli (same image)
  participant RH as RecordingProxy /ipc/node.socket
  participant N as cardano-node 11.2.4 (magic 42)
  Note over CV,V: vibe half (docker lock): capture_n2c_cli.py
  CV->>RV: AF_UNIX, so N2C (Ping.hs:1161)
  RV->>P: TCP host.docker.internal
  P->>V: AF_UNIX
  Note over CH,N: Haskell half (devnet lock): n2c_cli_capture_devnet.sh, one network-less container
  CH->>RH: AF_UNIX
  RH->>N: AF_UNIX (the node's socket)
```

Both halves take one case list and one row format from `infra/ledger-oracle/scripts/n2c_cli_capture.py` (`CASES`,
`handshake_connection`), and give cardano-cli the same socket path, so `WithHost`'s `show host` is the same text.
The Haskell half is part of m7.8.17a's capture run ([cardano-cli conformance](#cardano-cli-conformance-m7817a)):
after its commands, the same node gets the eight cases through a second `RecordingProxy` on `/ipc/node.socket`.
The vibe half's listener is on the host, and a host Unix socket does not cross into a container on every Docker
host, so it runs `tests/conformance/network_oracle/unix_tcp_relay.py` (standard library, byte-transparent,
half-closes passed on) in the container and on the host; the capture script's own SDU parser splits the host
relay's record (`relay_connection`). The eight cases: `ping --mode query`
in JSON and text, `ping --mode query` and `--mode ping` at a wrong magic, `ping --mode ping`, `query tip` at a wrong
magic, `conway transaction submit` at a wrong magic, and `query tip` (handshake only: what follows is
LocalStateQuery, m7.8.12/13, and the vibe half runs with no ledger).

What the vibe half (`tests/conformance/vectors/network/n2c_cli_vibe.json`) already shows against Haskell bytes:

- cardano-cli proposes `NodeToClientV_23` only (`8200a1198017` + `[magic, query]`), and these proposals equal
  rows of the raw 11.2.4 capture (`query`, `v23`, `wrong-magic`, `wrong-magic-query`); vibe's wire replies to them
  equal the node's bytes, as one responder-direction SDU on mini-protocol 0;
- cardano-cli decodes vibe's `MsgQueryReply` (`NodeToClientV_23 NetworkMagic 42 False`), accepts vibe's
  `MsgAcceptVersion` (`negotiated_versions: 23`, exit 0) and reads vibe's refusals as `HandshakeException`s;
- `conway transaction submit` at magic 43 prints, byte for byte, the toolbox's recording of the same command
  against an 11.2.4 node (`tests/conformance/toolbox/recorded/submit-handshake-refused.stderr.txt`), and the toolbox
  does not take it for a ledger rejection; the refusal shows the node's data (`NetworkMagic 42`) before `/=`;
- the pure server, fed each recorded proposal, writes the recorded reply; three mutants (the arguments of
  `acceptable_version` swapped, a fictitious V22 written back, the reply on the initiator direction) each make a
  comparison with the node's bytes fail.

With the Haskell half (`n2c_cli_haskell.json`, from `infra/ledger-oracle/scripts/n2c_cli_capture_devnet.sh` through
`infra/devnet/devnet-run`) the tests also compare, case by case, exit code, stdout and stderr (scrubbing only RTT
values and GHC unit-id hashes, on both halves), the proposal and reply SDUs, and who closed first where Haskell fixes
the order. An accepted ping leaves the server's mux running, so the client ends first. After `MsgQueryReply` the
node ends the connection at once (measured in m7.8.17a's capture). The Haskell half was frozen from the pinned
devnet-init build (commit 1f36cd35), so these comparisons run. vibe's listener has closed a version-query connection
right after the reply since M7.8.1d, but the frozen vibe half was captured while it still held the connection 20 s:
the two version-query cases stay strict xfails in `tests/conformance/divergences/n2c.toml` (see the
[gap entry](../../specs/gaps/miniprotocols_n2c.md)) until the vibe half is re-captured, a devnet-window job (window 3).

## Protocol types and codecs (m7.8.2a, b)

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
  LTS --> S10["LTS server (m7.8.10b, live)"]
  LTM --> S11["LTM server (m7.8.11a, live)"]
  LSQ --> S12["LSQ server (m7.8.12, live)"]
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

### Prefix checks (m7.8.2b)

Haskell's driver feeds every chunk to the codec's `cborg` decoder as it arrives (`runDecoderWithChannel`,
`Driver/Simple.hs:322-336` and `Driver/Stateful.hs:166-180`), so a token that is wrong for the state fails the decoder
at once, long before the item ends. N2C has no time limit, so a peer that waited for the item to end could wait
forever. Each N2C codec therefore has a `prefix_check(token)`: `local_tx_submission_prefix_check`,
`local_tx_monitor_prefix_check` and `local_state_query_prefix_check`, each a head-by-head transcription of the
codec's `decode` `case` (`LocalTxSubmission/Codec.hs:150-169`, `LocalTxMonitor/Codec.hs:120-172`,
`LocalStateQuery/Codec.hs:148-206`), written with the `cborg` primitives of `vibe.core.protocols.cbor_prefix` (this
part adds `decode_word8`, `decode_map_len`, `decode_string` and `decode_integer`) and `decodePoint` from
`network/block_prefix.py`. The LocalTxSubmission and LocalStateQuery server peers frame with
`ChannelReader(channel, prefix_check=codec.prefix_check)`, and `ProtocolRunner` picks the method up as the N2N
runners do. The check covers the key and length per state, points, `decodeFailure`, `decodeBool`, the
`MsgReplyGetSizes` words and the measure map. What consensus decodes (the `GenTx`, `GenTxId`, `ApplyTxErr`, `SlotNo`,
query and result) is passed over and checked by the full decode when the item ends. A top-level `[]` waits for the
key that `decodeWord` reads past the array, then fails on it, as in Haskell. The LocalStateQuery peer now raises
`DecoderFailure` for every decoder failure, a bad query payload included (`Stateful.hs:127-128`).

A check may be weaker than the full decoder but never stricter: a stricter check would drop a `MsgSubmitTx` that
Haskell accepts. Every Haskell-produced N2C byte string in the repo passes whole and stays open at every proper
prefix: the frozen 11.2.4 sessions, the live `MsgSubmitTx` frames and answers, and every
`CardanoNodeToClientVersion19` golden in its message
(`packages/vibe-cardano/tests/network/node_to_client/test_n2c_codec_prefix.py`).

```mermaid
sequenceDiagram
    participant C as N2C client
    participant R as ChannelReader
    participant P as prefix check (Codec.hs decode)
    participant M as connection
    C->>R: 82 05 (then silence)
    R->>P: head: array, length 2
    R->>P: head: uint 5
    P-->>R: fail: unexpected key (5, 2)
    R-->>M: DecoderFailure (state token)
    M->>M: connection closed, no reply
```

No flat pre-M7 module backs an N2C state-query, tx-submission or tx-monitor server any more:
`local_txmonitor*.py` was deleted by m7.8.11a, `local_statequery*.py` by m7.8.12c and `local_txsubmission*.py` by
m7.8.10b.

## LocalTxSubmission server and the `ApplyTxErr` codec (m7.8.10a/b)

Part a ports the server and the reply payload; part b wires them into mini-protocol 6 of the running listener. A client sends
`MsgSubmitTx [0, gentx]`. The server adds the transaction to the mempool on behalf of a local client and answers
`MsgAcceptTx [1]` or `MsgRejectTx [2, ApplyTxErr]`. The rejection is the structured hard fork `ApplyTxErr`, never an
exception text. A transaction that does not decode is not a rejection: the codec fails, the run ends with
`DecoderFailure`, the mux closes the connection and no reply is sent. A live 11.2.4 node does exactly this with a
63-byte signature (`tests/conformance/vectors/ledger/n2c_submit.jsonl`).

```mermaid
sequenceDiagram
  participant C as N2C client
  participant P as local_tx_submission_server_peer<br/>(runPeer + localTxSubmissionServerPeer)
  participant S as local_tx_submission_server<br/>(consensus)
  participant T as registry thread<br/>(call_in_registry_thread)
  participant M as Mempool
  C->>P: MsgSubmitTx [0, [era, tag 24 (tx)]]
  Note over P: GenTx decode fails → DecoderFailure,<br/>connection closed, no reply
  P->>S: recvMsgSubmitTx tx
  S->>S: trace TraceReceivedTx tx
  S->>T: addLocalTxs mempool [tx]
  T->>M: addTx AddTxForLocalClient tx (blocks while full)
  M-->>T: MempoolTxAdded | MempoolTxRejected tx err
  T-->>S: result (event loop kept running)
  S-->>P: SubmitSuccess | SubmitFail err
  P->>C: MsgAcceptTx [1] | MsgRejectTx [2, [[era, err]] or [[i, name], [j, name]]]
```

| Module (`packages/vibe-cardano/src/vibe/cardano/…`) | Haskell counterpart (11.2.4 pins) |
|---|---|
| `network/node_to_client/local_tx_submission/server.py`: `LocalTxSubmissionServer`, `local_tx_submission_server_peer` | `Ouroboros.Network.Protocol.LocalTxSubmission.Server` (`Server.hs:36-70`) run by `Ouroboros.Network.Driver.Simple.runPeer` (no limits, `DecoderFailure` on a decode failure) |
| `consensus/miniprotocol/local_tx_submission/server.py`: `local_tx_submission_server`, `TraceReceivedTx` | `Ouroboros.Consensus.MiniProtocol.LocalTxSubmission.Server` (`Server.hs:21-54`), `addLocalTxs` (`Mempool/API.hs:362-375`) |
| `consensus/miniprotocol/local_tx_submission/codec.py`: `default_codec_local_tx_submission` | `cTxSubmissionCodec` of `defaultCodecs` (`Ouroboros/Consensus/Network/NodeToClient.hs:183-213`) |
| `consensus/hardfork/combinator/serialise_node_to_client.py`: `dispatch_encoder`/`dispatch_decoder`, `dispatch_encoder_err`/`dispatch_decoder_err`, `encode_hard_fork_apply_tx_err`/`decode_hard_fork_apply_tx_err`, the era hooks | `dispatchEncoder`/`dispatchDecoder`/`dispatchEncoderErr`/`dispatchDecoderErr` and the `HardForkApplyTxErr xs` instance (`SerialiseNodeToClient.hs:224-322, 380-388`), `encodeEitherMismatch`/`decodeEitherMismatch` (`Serialisation/Common.hs:534-584`) |

The `ApplyTxErr` on the wire, at `CardanoNodeToClientVersion19`: `HardForkApplyTxErrFromEra` is `[[era, payload]]`,
and `HardForkApplyTxErrWrongEra` is `[[i, "TxEra"], [j, "LedgerEra"]]`. The `Left` never runs an era encoder, so it
is written even for an era disabled at the version. Every version branch is ported, including a disabled era
(`HardForkEncoderDisabledEra`, and its `show` as the decoder failure) and the HFC-disabled forms
(`HardForkEncoderFutureEra`, for the later era of a mismatch). The era payload is a hook. Shelley through Conway
call the ledger's `ApplyTxError.to_cbor`/`from_cbor` at the era's `eraProtVerLow`. Both are stubs until m7.4.21
and raise `NotImplementedError`. Byron raises `ByronBlockNotSupported` (DEFER-LOW) and Dijkstra `UnsupportedEra`.
The `GenTx` codec is m7.1.13a's (`serialization/gentx.py`: Conway registered, the other Shelley-based eras raise `NotImplementedError` naming their owner) and is injected into the codec.

**The thread bridge.** `addTx` blocks its thread while the mempool is full. So each submission's add runs in a
thread of the caller's `ResourceRegistry` through m7.8.7b's `call_in_registry_thread`. The reply waits until the
add returns, and the event loop keeps serving everything else. Cancelling the server (the connection going down)
cancels the add and frees the mempool's FIFOs.

**Evidence.** All of it is in `packages/vibe-cardano/tests/network/node_to_client/test_local_tx_submission_server.py`,
plus the golden harness and the CDDL lane:

* `ApplyTxErr_WrongEraByron` and `ApplyTxErr_WrongEraShelley` decode to `exampleApplyTxErrWrongEra{Byron,Shelley}`
  (`Cardano/Examples.hs:439-454`) and re-encode byte for byte, here and in the golden harness. Their strict xfails
  are gone. The six Shelley-to-Conway goldens read the envelope and stop at the 4.21 hook (`NotImplementedError`).
  Byron stops at `ByronBlockNotSupported`, Dijkstra at `UnsupportedEra`.
* All 275 ledger rejections of `apply_tx.jsonl` and both `reason_hex` of the live node decode to `Right`, era 6 and
  the ledger's bytes, and re-encode identically.
* Through the consensus server, the three frames the live node answered produce its exact `answer_hex`
  (`8101`, `8202…`).
* All 12 frozen `MsgSubmitTx` frames decode to era 6, tag 24 and the row's tx bytes with the envelope decoder.
  With m7.1.13a's `decode_gentx` (the default codec's) they split as the live node split them: the nine it closed
  on fail at the oracle's offset, the three it answered decode with its TxId.
* `prop_channel` (ouroboros-network `LocalTxSubmission/Test.hs:153-176`) passes, as do the decoder-failure,
  end-of-input and `MsgDone`-with-trailing-bytes cases.
* Every local `addTx` in the 60 Haskell mempool scripts (8.7a's vectors) goes through the server: 94 accepted,
  216 rejected with Haskell's error, and 2 still blocked when the connection ends. A full mempool holds the reply
  while other coroutines run, until a sync frees room.
* The CDDL lane validates every frame the server writes against `local-tx-submission.cddl`.

### Wired into the node (m7.8.10b)

Mini-protocol 6 of every N2C connection runs Haskell's `aTxSubmissionServer`
(`Ouroboros/Consensus/Network/NodeToClient.hs:455-465`): `runPeer cTxSubmissionCodec channel
(localTxSubmissionServerPeer (pure (localTxSubmissionServer tracer mempool)))` over the node's M7 mempool. The function
is `vibe.cardano.node.inbound_server.run_local_tx_submission_server`; `_n2c_responders` registers it, and each run has
its own `ResourceRegistry` for the thread a blocking add runs in. The pre-M7 body (`network/local_txsubmission.py`,
`local_txsubmission_protocol.py`, a flat `[0, era, bytes]` codec) and its CBOR text reasons
(`node_ledger.submit_local_tx`, `"mempool not available"`) are deleted. The constant `LOCAL_TX_SUBMISSION_ID = 6`
(`localTxSubmissionMiniProtocolNum`, cardano-diffusion `NodeToClient.hs:127`) now lives in
`network/node_to_client/local_tx_submission/server.py`. `runPeer`'s `TraceSendRecv` is not ported, as for
LocalTxMonitor; `TraceReceivedTx` goes to the node's debug log.

```mermaid
flowchart LR
  R["_n2c_responders<br/>(mempool given)"] --> W["run_local_tx_submission_server<br/>(aTxSubmissionServer)"]
  W --> C["node_codec_local_tx_submission<br/>(cTxSubmissionCodec, production GenTx)"]
  W --> P["local_tx_submission_server_peer<br/>(runPeer + localTxSubmissionServerPeer)"]
  P --> S["local_tx_submission_server<br/>(consensus) → addLocalTxs"]
  C -. "MempoolFailClosed" .-> X["MempoolFailClosedNoReply:<br/>run ends, mux closes, no reply"]
```

On the wire:

* a frame whose head is wrong for `StIdle` closes the connection at once (the prefix check);
* a `GenTx` that does not decode closes the connection with no reply (`DecoderFailure`). On this base the m7.1.13
  `GenTx` decoder is still a stub, whose `NotImplementedError` also closes the connection with no reply; the
  production decoder takes over with no change here;
* the only `MsgRejectTx` payload the node can send is `encodeNodeToClient` of a `HardForkApplyTxErr`;
* **the per-tx refusal.** Until M7.8.9 the node's mempool refused every transaction with the vibe-only
  `MempoolFailClosed`. Since M7.8.9 the node's mempool runs over `CardanoMempoolInstances` and the ChainDB's
  ledger, and refuses that way only per tx: an unported rule, a pre-Conway, Byron or Dijkstra ledger, or any tx
  while the LedgerDB tip is before Conway (`UnjudgedEraTickedState`). The node cannot state Haskell's answer for such a tx, so the node's reject encoder
  (`node_ledger.encode_node_apply_tx_err`) raises `MempoolFailClosedNoReply` instead, whether or not the refusal is
  wrapped in `HardForkApplyTxErrFromEra`. The run ends with nothing written, and the mux closes the connection.
  No non-Haskell reject bytes exist anywhere. Elder decided on no reply (2026-12-26), as built. The alternative,
  a vibe-only `MsgRejectTx` reason, would give cardano-cli an error message but would put bytes on the wire that
  Haskell never sends;
* `MsgAcceptTx [1]` as soon as the mempool admits a tx. Over `CardanoMempoolInstances` the tx differential's N2C
  sink (m7.8.9d) gets Haskell's `MsgAcceptTx` and Haskell's `MsgRejectTx` bytes on every corpus and mutation kind.
  The node's run gets the same since M7.8.9: `_n2c_responders` passes `node_codec_local_tx_submission` at the agreed
  block version (`cTxSubmissionCodec`, NodeToClient.hs:209-213, 242), and over the node's ChainDB at the state a
  live 11.2.4 node held, all 12 frames that node received get its answers byte for byte
  (`test_local_tx_submission_live.py`).

**The short-signature guard.** The node's codec is the production `GenTx` codec (`serialization.gentx`).
`test_no_n2c_path_accepts_a_short_signature` runs the nine frames a live 11.2.4 node closed on through the node's
codec over a mempool that admits everything: none decodes, so none gets a reply. The interim envelope decoder
`decode_wire_gentx`, which read only the envelope and the body hash and so let a 63-byte signature through, is deleted
since M7.8.7d (the mempool and N2N TxSubmission use `serialization.gentx` too).

**Evidence (b).** `packages/vibe-cardano/tests/network/n2c/test_local_tx_submission_wiring.py` (the live node's
`8101` for `control_valid` through an accepting test mempool; `82 02 ‖ ApplyTxErr_WrongEraShelley` for a golden
rejection; no reply from a refusing mempool (the stand-in of `testing.fakes.mempool_ledger`); a full mempool holding the reply while the loop runs until a removal
frees room; indefinite arrays; the short-signature guard) and
`packages/vibe-cardano/tests/network/n2c/test_n2c_server_cutover.py` over the running listener's socket (wrong heads
`82 05`, `83 00`, `81 00`, `82 03` close at once; the pre-M7 flat frame is a codec failure, not a text reject; since
M7.8.9 all 12 frozen frames, over the node's ChainDB and mempool, get the live node's answers on a V23 connection
each (`MsgAcceptTx`, its two `MsgRejectTx`, nine EOFs), and the listener serves the next connection; `MsgDone`
restarts the responder). The
tx differential's `n2c` sink now runs this function in process (`txdiff.in_process_n2c_transport`).

Still open, in other modules: the `GenTx` payload (m7.1.13; its merge flips the `n2c_submit` codec xfail and the
undecodable `n2c-*` differential kinds), the era `ApplyTxError` payloads (m7.4.21), and the devnet runs: the `cardano-cli transaction
submit` differential (M7.8.17), the short-signature probe `infra/ledger-oracle/scripts/n2c_submit.py` pointed at
the vibe socket, full-mempool blocking and the `MempoolTxTooSlow` soft timeout against a live node, and the live
protocol-6 bad-prefix differential (VNODE-729).

## LocalTxMonitor server (m7.8.11a)

Mini-protocol 9 now runs the M7 port: consensus's `localTxMonitorServer` over the node's mempool, driven by
ouroboros-network's `localTxMonitorServerPeer` under `runPeer`, with Cardano's `cTxMonitorCodec`. The pre-M7
`network/local_txmonitor.py` (its own tag numbering, never Haskell's), `local_txmonitor_protocol.py` and
`TxMonitorSession` are deleted. A node without a mempool registers no tx-monitor responder.

```mermaid
stateDiagram-v2
  [*] --> StIdle
  StIdle --> StAcquiring: MsgAcquire [1]
  StIdle --> StDone: MsgDone [0]
  StAcquiring --> StAcquired: MsgAcquired [2, slot]
  StAcquired --> StBusy_NextTx: MsgNextTx [5]
  StBusy_NextTx --> StAcquired: MsgReplyNextTx [6] / [6, gentx]
  StAcquired --> StBusy_HasTx: MsgHasTx [7, txid]
  StBusy_HasTx --> StAcquired: MsgReplyHasTx [8, bool]
  StAcquired --> StBusy_GetSizes: MsgGetSizes [9]
  StBusy_GetSizes --> StAcquired: MsgReplyGetSizes [10, [cap, size, n]]
  StAcquired --> StBusy_GetMeasures: MsgGetMeasures [11]
  StBusy_GetMeasures --> StAcquired: MsgReplyGetMeasures [12, n, map]
  StAcquired --> StAcquiring: MsgAwaitAcquire [1] (blocks until the snapshot changes)
  StAcquired --> StIdle: MsgRelease [3]
  StDone --> [*]
```

| vibe (`packages/vibe-cardano/src/vibe/cardano/…`) | Haskell counterpart (11.2.4 pins) |
|---|---|
| `network/node_to_client/local_tx_monitor/server.py`: `ServerStIdle`, `ServerStAcquired`, the `SendMsg*` replies, `local_tx_monitor_server_peer`, `LOCAL_TX_MONITOR_ID` | `Ouroboros.Network.Protocol.LocalTxMonitor.Server` (`Server.hs:37-191`) run by `Driver.Simple.runPeer` (`Simple.hs:158-170`: no limits, `DecoderFailure` on a decode failure); `localTxMonitorMiniProtocolNum = 9` (`cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:133`) |
| `consensus/miniprotocol/local_tx_monitor/server.py`: `local_tx_monitor_server`, `is_same_snapshot`, `mk_measures_map`, the four measure names | `Ouroboros.Consensus.MiniProtocol.LocalTxMonitor.Server` (`Server.hs:21-155`) |
| `consensus/miniprotocol/local_tx_monitor/codec.py`: `default_codec_local_tx_monitor` | `cTxMonitorCodec` of `defaultCodecs` (`Network/NodeToClient.hs:183-213`) over `Cardano.Network.Protocol.LocalTxMonitor.Codec` (always `LocalTxMonitor_V2`) |
| `consensus/hardfork/combinator/serialise_node_to_client.py`: `encode_slot_no`, `decode_slot_no` | `SerialiseNodeToClient (HardForkBlock xs) SlotNo` (`SerialiseNodeToClient.hs:376-381`), the era instances (`Byron/Node/Serialisation.hs:185-187`, `Shelley/Node/Serialisation.hs:423-425`): `Serialise.encode`/`decode`, a `Word64` |
| `node/inbound_server.py` `_n2c_responders`: mini-protocol 9 | `aTxMonitorServer` (`Network/NodeToClient.hs:481-491`), `hTxMonitorServer = localTxMonitorServer getMempool` (`:145-147`) |

Payloads at `CardanoNodeToClientVersion19`:

| Payload | Wire | Codec today |
|---|---|---|
| `SlotNo` | a `Word64` (golden `SlotNo` = `182a`) | `encode_slot_no`/`decode_slot_no` |
| `GenTxId` | `[era, bytes .size 32]` (Byron `[0, [tag, h32]]`) | `serialization.gentx.encode_gentxid`/`decode_gentxid` (since M7.8.7d; Byron's `decodeByronGenTxId` ported) |
| `GenTx` | `[era, #6.24(tx)]` | `serialization.gentx.encode_gentx`/`decode_gentx` (since M7.8.7d; Byron's is M7.4.27) |
| sizes | `[capacity, bytes, count]`, each a `Word32` | `MempoolSizeAndCapacity` |
| measures | `[count, {name: [used, capacity]}]` | `mk_measures_map` |

The N2C and N2N `GenTx`/`GenTxId` goldens are byte-identical, so the same codecs read and write both forms.
`HasTx` compares the hash only, as `OneEraGenTxId`'s `Eq` ignores the era (`AcrossEras.hs:449-463`).

**What the server reads.** `MsgAcquire` is one STM read of `(getCapacity, getSnapshot)`; `MsgAcquired` carries
`snapshotSlotNo`, the slot the mempool validates against (tip + 1). `MsgNextTx` pops a cursor over `snapshotTxs`.
`MsgHasTx` and `MsgGetSizes` read the acquired snapshot whatever the cursor. `MsgGetMeasures` sums the measures of
the remaining cursor only, and its count is the cursor's length (`Server.hs:75-84`). `MsgAwaitAcquire` blocks until
`not (isSameSnapshot old new)`: other tickets or another slot (`Server.hs:85-106`).

**The thread bridge.** Both reads go through m7.8.7c's `atomically_off_loop`: on the event loop when the
transaction needs no wait, else in a thread of the connection's `ResourceRegistry` (the state is held by a writer,
or `AwaitAcquire`'s `check` retries). Cancelling the connection ends that thread.

**Verified against Haskell** (`packages/vibe-cardano/tests/network/n2c/test_local_tx_monitor_server.py` unless named):

1. The frozen live 11.2.4 session (`n2c_sessions.jsonl`, `local-tx-monitor`) through the server on a mempool at
   the session's tip and parameters gives every reply byte for byte: `MsgAcquired 1327`, the sizes, the measures,
   `8106`, `8208f4`.
2. The same session over the running listener's Unix socket, twice on one connection (the restart after `MsgDone`),
   in `test_n2c_server_cutover.py`.
3. Every GetSizes/GetMeasures session of m7.8.3b's six live captures with capacity overrides
   (`measures_devnet.json`), byte for byte.
4. `NextTx` gives each era's `GenTx` golden back, and `HasTx` finds each Shelley-based era's `GenTxId` golden. Byron's
   golden id is `CC.exampleTxId`, not the example tx's hash (`Byron/Examples.hs:262-266`), so it is absent.
5. GetMeasures sums the remaining cursor; `mkMeasuresMap` names and reads every metric.
6. Acquire pins the snapshot; AwaitAcquire waits until an add or a slot change, waits off the loop, and leaves no
   thread when the connection closes.
7. Ten malformed inputs (31-byte hash, era 8, Byron tag 4, a message in the wrong state, a server message, an
   indefinite array, end of input) are a `DecoderFailure` with no reply, and over the socket close the connection
   within a second.
8. The 10 `SlotNo` goldens decode and re-encode in the golden harness; their divergences are deleted.
9. `prop_channel` (ouroboros-network `LocalTxMonitor/Test.hs`) over random splits, and the example server's exact
   bytes.
10. `tests/conformance/cddl/test_n2c_local_tx_monitor.py` (CDDL sidecar): every frame the server writes in the frozen
    session, the six measure sessions and a session over every era's golden is a `localTxMonitorMessage`.

11. A live 11.2.4 session with transactions in the mempool (`n2c_ltm_mempool.jsonl`, captured by
    `n2c_session_capture.py --ltm-mempool` from the pinned devnet-init build) replays through the server byte for
    byte in `test_ltm_mempool_live_session_replays`.

**Not verified here (devnet).** The `cardano-cli query tx-mempool` differential against an 11.2.4 node. Since M7.8.9 the node's mempool
follows the LedgerDB tip, so `MsgAcquired` carries the tip's slot plus one. See the
[gap entries](../../specs/gaps/miniprotocols_n2c.md).

## LocalStateQuery `Query` codec (m7.8.6a, m7.8.6b, m7.8.6c)

A query on the wire has three nested layers, each its own Haskell codec. vibe answers for the Cardano block,
so the block query is always the hard fork one, and each era's query inside it is that era's own codec.

```mermaid
flowchart TB
  Q["Query (top level)<br/>[0, block query] · [1] GetSystemStart · [2] GetChainBlockNo<br/>[3] GetChainPoint · [4] DebugLedgerConfig<br/><i>Ledger/Query.hs:408-499</i>"]
  H["Hard fork BlockQuery<br/>[0, NS] QueryIfCurrent · [3: 1, [0], era] QueryAnytime GetEraStart<br/>[2, [0|1]] QueryHardFork GetInterpreter/GetCurrentEra<br/><i>SerialiseNodeToClient.hs:394-488</i>"]
  NS["NS = [era index, era query]<br/><i>AcrossEras.hs:128-158</i>"]
  B["Byron (era 0)<br/>DEFER-LOW: ByronBlockNotSupported"]
  S["Shelley BlockQuery (eras 1-6)<br/>[tag] · [9, q] GetCBOR · [34, 0|1] GetLedgerPeerSnapshot<br/>[tag, argument]: fromCBOR or LC.fromEraCBOR @era<br/><i>Shelley/Ledger/Query.hs:721-889</i>"]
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
| `consensus/shelley/query.py`: the argument-free constructors, `GetCBOR`, `GetLedgerPeerSnapshot`, the M7.1.4-argument constructors (part b), the governance-argument constructors (part c), `encode_shelley_query`, `decode_shelley_query`, `ShelleyEncoderUnsupportedQuery` | `BlockQuery (ShelleyBlock proto era)` (`Shelley/Ledger/Query.hs:123-330`), `encodeShelleyQuery`/`decodeShelleyQuery` (`:721-889`), `blockQueryIsSupportedOnVersion` (`:476-513`), `Shelley/Node/Serialisation.hs:238-246, 407-417`; the argument codecs are cardano-binary's `FromCBOR`/`ToCBOR` (`Set`, `Maybe`, `Either`; cardano-base `cardano-binary/src/Cardano/Binary/FromCBOR.hs:418-578`, `ToCBOR.hs:688-808`) and `LC.fromEraCBOR`/`LC.toEraCBOR` (`cardano-ledger-core/src/Cardano/Ledger/Core/Era.hs:232-260`) |
| `consensus/hardfork/combinator/network_version.py`, `consensus/shelley/network_protocol_version.py`, `consensus/byron/network_protocol_version.py`, `consensus/hardfork/cardano/node_to_client_versions.py` | `HardFork.Combinator.NetworkVersion` (`NetworkVersion.hs:40-120`), `ShelleyNodeToClientVersion15`, `ByronNodeToClientVersion1`, `CardanoNodeToClientVersion19` and `supportedNodeToClientVersions` (`Cardano/Node.hs:303-347`) |

Shelley tags in part a: 0, 1, 3, 7, 8, 9 (`GetCBOR`, recursive), 11-14, 16, 18, 23, 24, 29, 32, 33, 34 (peer kind 0/1),
37 and 38. Part b adds the 12 tags whose argument is an M7.1.4 type: 2, 6, 10, 15, 17, 19, 20, 22, 28, 30, 35 and
36. Part c adds the 5 Conway governance tags: 25 `GetDRepState`, 26 `GetDRepStakeDistr`, 27
`GetCommitteeMembersState`, 31 `GetProposals` and 39 `GetDRepDelegations`. All 37 constructors of
`BlockQuery (ShelleyBlock proto era)` now carry Haskell's tags. The decoder takes Haskell's branch for every `(len, tag)`, including the `requireCG` gate. The gate fails the
Conway-only tags 23, 25-28, 30-33, 35 and 39 before Conway with Haskell's text, before any argument is read.
Every other `(len, tag)` fails exactly as `decodeShelleyQuery` does.

Haskell reads the arguments in two different ways, and vibe follows each tag:

| Tags | Argument | Haskell codec | What it accepts |
|---|---|---|---|
| 2 | `Set (Either Coin (Credential Staking))` | `fromCBOR`/`toCBOR` (cardano-binary) | tag 258 required, a definite array, strictly ascending `Ord` (so no duplicates); `Either` is `[0, coin]`/`[1, cred]`, the coin a `Word64` |
| 17, 22 | `Set (KeyHash StakePool)`, `Set (Credential Staking)` | `fromCBOR`/`toCBOR` | as above |
| 25; 27 (cold, hot) | `Set (Credential DRepRole)`; `Set (Credential ColdCommitteeRole)`, `Set (Credential HotCommitteeRole)` | `fromCBOR`/`toCBOR` | as above |
| 19, 20, 36 | `Maybe (Set (KeyHash StakePool))` | `fromCBOR`/`toCBOR` | `[]` (all pools) or `[set]`; any other length fails `Maybe` |
| 6, 10, 15, 28, 30 | `Set Addr`, `Set (Credential Staking)`, `Set TxIn`, `Set (KeyHash StakePool)` | `LC.fromEraCBOR @era`/`LC.toEraCBOR @era` (`decodeSet`/`encodeSet` at `eraProtVerLow`) | Shelley to Babbage (versions 2-7): no tag, definite or indefinite, any order, duplicates collapse. Conway (9): tag 258 optional, duplicates fail. Encoded ascending, tagged from 9, indefinite past 23 elements |
| 35 | `KeyHash StakePool` | `LC.fromEraCBOR @era` | exactly 28 bytes |
| 26, 39 | `Set DRep` | `LC.fromEraCBOR @era` at 9 | Conway set rules as above; each `DRep` is `Summands "DRep"`: `[0, keyhash]`, `[1, scripthash]`, `[2]`, `[3]`, the list length checked against the arity; encoded ascending in `Ord DRep` (key hash, script hash, abstain, no confidence) |
| 27 (statuses) | `Set MemberStatus` | `LC.fromEraCBOR @era` at 9 | Conway set rules; each status is `decodeEnumBounded`: an `Int` 0 (`Active`), 1 (`Expired`) or 2 (`Unrecognized`), else `Failed to decode an Enum: n for TypeRep: MemberStatus` |
| 31 | `Set GovActionId` | `LC.fromEraCBOR @era` at 9 | Conway set rules; each id is `RecD` of exactly 2: a 32-byte `TxId` and a `Word16` index; encoded ascending by transaction id, then index |

So `GetStakeDelegDeposits` (22) and `GetFilteredDelegationsAndRewardAccounts` (10) take the same `Set (Credential
Staking)` but accept different bytes. `GetCommitteeMembersState` (27, the only `[4, …]` query) mixes both inside one
message: its two credential sets must carry tag 258 and be strictly ascending, while its statuses set may be
untagged, unordered or indefinite. The encoder therefore takes the era as well (`encode_shelley_query(e, query,
era)`), as Haskell's `encodeShelleyQuery` does through its `era` type index. Credentials go through the ledger-state
codec's `dec_credential`/`enc_credential` (`ledger/core/state_codec.py`), which call m7.1.4's `decode_credential`.
`TxIn` (15) and `Addr` (6) go through m7.1.4's `decode_tx_in`, `from_cbor_both_addr` and `serialise_addr`; their
argument tests pass since the M7.1.4b repin (wave G, PR #265; VNODE-492). Encoding a `GetUTxOByAddress` set with two Byron addresses also raises,
because their order is `Ord Byron.Address` (Byron ledger, DEFER-LOW). `DRep` and `GovActionId` (26, 31, 39) go
through the governance leaf codecs in `ledger/eras/conway/governance/_wire.py` (`dec_drep`, `enc_drep`,
`drep_key`, `dec_gov_action_id`, `enc_gov_action_id`). The governance-state codecs use the same functions, so
M7.1.9 and m7.1.0b swap their own codecs in there, in one place, for both. `MemberStatus` (27) is read by a
local `decodeEnumBounded` with Haskell's exact text. The spec-vs-Haskell gap is
[N2C gap: the LocalStateQuery `query`](../../specs/gaps/miniprotocols_n2c.md).

**Evidence.** The vendored `Query_*` goldens are `encodeNodeToClient` of a `SomeBlockQuery`, the hard fork or
bare Shelley block query without the top-level `[0, …]` (`testQuery "Query"`, `Golden.hs:384`). 66 of them
decode to the Haskell example value and re-encode byte for byte, through the golden harness
(`tests/conformance/golden/golden_adapters/network.py`) and through
`packages/vibe-cardano/tests/network/n2c/test_lsq_query_codec.py`. That is 9 queries × 6 eras, `Query_HardFork`,
both `Query_Anytime*`, and the 9 `shelley/` files. The 7 `GetNonMyopicMemberRewards` goldens (part b) decode to
`leRewardsCredentials`, `{Left (Coin 100), Right (ScriptHashObj (mkScriptHash 1)), Right (KeyHashObj (mkKeyHash
2))}` (cardano-ledger `Shelley/Examples.hs:189-194`), with the hashes rebuilt from `mkDummyHash`
(`Test/Cardano/Ledger/Binary/Random.hs:49-50`). The same test reads the per-constructor tag, length, footprint
and `requireCG` table from the vendored `Shelley/Ledger/Query.hs`. It also checks every negative branch against
Haskell's `fail` text. The part-b tags without a golden are checked against vectors written from the Haskell
instances cited on each case: set order and duplicates, the tag-258 and indefinite-length rules per era, `Maybe`
and `Either` lengths and tags, coin and hash sizes, and the gate before a well-formed argument. The part-c tags
have no golden either (`Query_Conway_*` covers 9 queries), so their vectors are also written from the cited
instances: the `fromCBOR` credential sets (tag required, definite, `Ord Credential`), the Conway `Set DRep`,
`Set GovActionId` and `Set MemberStatus` (untagged, reversed and indefinite accepted and re-encoded canonically,
duplicates failing with the count text, more than 23 DReps encoded indefinite), malformed `DRep`s, `GovActionId`s
(`Word16` index, 32-byte id, `RecD` of 2) and statuses (the `decodeEnumBounded` text), tag 27's read order,
`(len, 27)` for every length but 4 failing `invalid`, the `requireCG` gate in Shelley to Babbage before each
well-formed argument, and the queries inside `QueryIfCurrent` era 6 and `GetCBOR`. The bytes `cardano-cli` 11.2.4
sends for these queries are a devnet capture (M7.8.17): `test_cardano_cli_governance_queries_round_trip` decodes
every captured Conway governance `MsgQuery` and re-encodes it byte for byte, and skips until the capture exists. The LSQ CDDL has
`query = any`, so a CDDL round trip says nothing about the arguments and none is run. Still registered as strict
xfails: the 9 Dijkstra goldens (`UnsupportedEra`, upgrade track) and `Query_Byron` (DEFER-LOW). No live-socket check is needed: the codec is pure, and the goldens are the
Haskell encoder's own output.

## LocalStateQuery `Result` codecs (m7.8.12a)

A result has no tag of its own: its codec is chosen by the query it answers (`encodeResult query result`), so
every result function takes the query. Part a (VNODE-670) ports the top-level and hard-fork layers. The era results
inside a `QueryIfCurrent` go to the era's own codec: Shelley to Conway to `encodeShelleyResult` (m7.8.13a, next
section), Byron's raises `ByronBlockNotSupported` (DEFER-LOW) and Dijkstra's `UnsupportedEra`.
Part b (below) is the LSQ server over a read-only forker. The `DebugLedgerConfig` result encoder still raises
`NotImplementedError`, but nothing reaches it: part b answers `DebugLedgerConfig` with `UnsupportedQuery`
(DEFER-LOW, M7.4.27).

```mermaid
flowchart TB
  R["Result of a top-level Query<br/>GetSystemStart: [year, dayOfYear, picoseconds] (UTCTime)<br/>GetChainBlockNo: [0] · [1, blockNo] · GetChainPoint: [] · [slot, hash]<br/><i>Ledger/Query.hs:511-538</i>"]
  H["Result of a hard fork BlockQuery<br/><i>SerialiseNodeToClient.hs:494-560</i>"]
  E["QueryIfCurrent: encodeEitherMismatch<br/>[result] · [[era, name] query side, [era, name] ledger side]<br/><i>Serialisation/Common.hs:534-584</i>"]
  A["QueryAnytime GetEraStart: Maybe Bound<br/>[] · [[time, slot, epoch, perasRound]]"]
  F["QueryHardFork: GetInterpreter → Summary list<br/>GetCurrentEra → EraIndex (Word8)<br/><i>HardFork/Combinator/Ledger/Query.hs:571-590</i>"]
  S["era result hook<br/>Shelley-Conway: all 37 constructors (m7.8.13a, b)<br/>Byron: DEFER-LOW · Dijkstra: UnsupportedEra"]
  R -->|"BlockQuery"| H
  H --> E --> S
  H --> A
  H --> F
```

| Module (`packages/vibe-cardano/src/vibe/cardano/…`) | Haskell counterpart (11.2.4 pins) |
|---|---|
| `consensus/ledger/query_result.py`: `encode_result`, `decode_result`, `UTCTime`, `from_ordinal_date`, `utc_time_of_system_start`/`system_start_of_utc_time`, the `WithOrigin BlockNo` codec | `SerialiseResult blk Query` (`Query.hs:511-538`); cardano-binary `ToCBOR`/`FromCBOR UTCTime` (`ToCBOR.hs:831-839`, `FromCBOR.hs:622-632`); `SystemStart` (`Cardano/Slotting/Time.hs:61-66`); generic `Serialise (WithOrigin t)` (`Cardano/Slotting/Slot.hs:53-71`); `encodePoint`/`decodePoint` (`Ouroboros/Network/Block.hs:408-427`) |
| `consensus/hardfork/combinator/serialise_query_result.py`: `encode_block_query_result`, `decode_block_query_result`, the `QueryAnytime`/`QueryHardFork` result codecs, `mismatch_future_era`, the era result hook | `SerialiseBlockQueryResult (HardForkBlock xs) BlockQuery` and `encode`/`decodeQueryIfCurrentResult` (`SerialiseNodeToClient.hs:494-560`), `encodeEitherMismatch`/`decodeEitherMismatch` (`Serialisation/Common.hs:534-584`), `encodeQueryAnytimeResult`/`encodeQueryHardForkResult` (`HardFork/Combinator/Ledger/Query.hs:571-590`), `mismatchFutureEra` (`AcrossEras.hs:480-487`) |

Every version branch is ported. With the HFC enabled, an era disabled at the version throws
`HardForkEncoderDisabledEra` on encode and fails with its `show` on decode, while a `Left` mismatch is still
written, because Haskell never runs the era encoder for it. With the HFC disabled, the first era's result goes
unwrapped. A later era's query throws `HardForkEncoderFutureEra`, and so does a mismatch, for the later of its two
eras (`mismatchFutureEra`). `GetSystemStart` decodes to an exact `UTCTime`, not a `datetime`, because a
`DiffTime` holds picoseconds and the decoder clips the day of the year as `fromOrdinalDate` does. Converting it
to a `SystemStart` refuses any value a `datetime` cannot hold, and never rounds.

**Evidence.** The five hard-fork-level goldens (`Result_EraMismatchByron`, `Result_EraMismatchShelley`,
`Result_AnytimeByron`, `Result_AnytimeShelley`, `Result_HardFork`) decode to the `Cardano/Examples.hs:280-500`
values and re-encode byte for byte, through the golden harness and through
`packages/vibe-cardano/tests/network/n2c/test_lsq_result_codec.py`. The test rebuilds those values from the
example era parameters (the dummy Byron genesis and `testShelleyGenesis`), never from the goldens. The two
`MsgResult` payloads of the live 11.2.4 capture, `GetSystemStart` (step 1) and `GetChainPoint` (step 2), decode
and re-encode exactly, alone and through the LocalStateQuery codec. The per-era `Result_<Era>_*` goldens of
Shelley to Conway pass since m7.8.13a (next section). Still strict xfails: `UnsupportedEra` for Dijkstra, and a
missing codec for `Result_Byron` (DEFER-LOW, M7.4.27, VNODE-584).

## Shelley `BlockQuery` results (m7.8.13a, m7.8.13b)

`encodeShelleyResult`/`decodeShelleyResult` (`Shelley/Ledger/Query.hs:891-981`) choose a result codec by the
query constructor, with the era as a type index. Part a ports the dispatcher over every constructor vibe has a type
for, in Haskell's order, and the results of the nine queries the vendored goldens cover (eight constructors:
`GetLedgerPeerSnapshot` counts once per peer kind). Part b (VNODE-556) ports the other 29: the 24 part a left
and the five Conway governance constructors of m7.8.6c. Every constructor now has its own case, as Haskell's
functions are total over the GADT; only a value outside the union is a `TypeError`, and so is a Conway-only
constructor at an earlier era, which Haskell's `CG.ConwayEraGov era` constraint makes unrepresentable. No result is
version-gated: `blockQueryIsSupportedOnVersion` is `const True` and `ShelleyNodeToClientVersion15` is the only
version (`Query.hs:474-513`). The era answers (`answerPureBlockQuery`, the lookup and traversing queries) are not
part of this module's two parts; until they land the LSQ server still answers every Shelley-era query with
`UnsupportedQuery`, so no live behaviour changes.

```mermaid
flowchart LR
  Q["QueryIfCurrent era q<br/>[result]"] --> D["encodeShelleyResult v q<br/><i>Query.hs:891-935</i>"]
  D -->|"GetLedgerTip"| P["encodePoint: [] · [slot, 32-byte hash]"]
  D -->|"GetEpochNo"| W["Word64"]
  D -->|"GetNonMyopicMemberRewards"| M["plain Map (Either Coin Credential) (Map pool Coin)<br/>definite, ascending"]
  D -->|"GetCurrentPParams"| PP["PParams era at eraProtVerLow"]
  D -->|"GetGenesisConfig"| G["15-field ShelleyGenesis at version 2<br/><i>LegacyShelleyGenesis.hs</i>"]
  D -->|"GetLedgerPeerSnapshot 0/1"| L["[2 or 3, [point, magic, pools]]<br/><i>LedgerPeers/Type.hs</i>"]
  D -->|"GetStakeDistribution2"| SD["PoolDistr at eraProtVerLow<br/>Shelley: [n, d] · Conway: tag 30"]
  D -->|"GetMaxMajorProtocolVersion"| V["Version: Word32 in [0, 13]"]
  D -->|"part b: toEraCBOR at eraProtVerLow"| B["UTxO (3) · EpochState · NewEpochState · PoolParams · PoolState<br/>StakeSnapshots · deposits · gov state · Conway governance (10)<br/>future PParams · PoolDistr2 · ChainAccountState<br/>RewardProvenance · RewardInfoPools · delegations and rewards"]
  D -->|"part b: plain toCBOR (version 0)"| C["GetStakePools: tag 258 Set"]
  D -->|"part b: Serialise"| Z["GetCBOR: tag 24 bytes<br/>DebugChainDepState: PraosState / TPraosState"]
```

| Module (`packages/vibe-cardano/src/vibe/cardano/…`) | Haskell counterpart (11.2.4 pins) |
|---|---|
| `consensus/shelley/query_result.py`: `encode_shelley_result_into`, `decode_shelley_result`, `NonMyopicMemberRewards`, the cardano-binary `Map` codec | `encodeShelleyResult`/`decodeShelleyResult`, `genesisConfigEnDecoding`, `NonMyopicMemberRewards` (`Shelley/Ledger/Query.hs:110-117, 891-999`); `decodeMapSkel`/`encodeMapSkel` (cardano-binary `FromCBOR.hs:503-538`, `ToCBOR.hs:751-777`); `MaxMajorProtVer` (`Praos/Common.hs:72-76`); `mkVersion32` (`Version.hs:82-127`) |
| `consensus/shelley/legacy_shelley_genesis.py`: `CompactGenesis`, `compact_genesis`, `encode_`/`decode_shelley_genesis_no_extra_config` | `CompactGenesis`/`compactGenesis` (`Shelley/Ledger/Config.hs:119-147`); `encodeShelleyGenesisNoExtraConfig`/`decodeShelleyGenesisNoExtraConfig`, `activeSlotsCoeff{En,De}cCBOR` (`Shelley/Ledger/Query/LegacyShelleyGenesis.hs:23-95`) |
| `network/peer_selection/relay_access_point.py`: `LedgerRelayAccessPoint` and its codec | `LedgerRelayAccessPoint`, `ToCBOR`/`FromCBOR` (`Ouroboros/Network/PeerSelection/RelayAccessPoint.hs:182-295`) |
| `network/peer_selection/ledger_peers/type.py`: `LedgerBigPeerSnapshotV23`, `LedgerAllPeerSnapshotV23`, `PoolStake`, `AccPoolStake`, the snapshot, point and pool-list codecs | `LedgerPeerSnapshot`, `encode`/`decodeLedgerPeerSnapshot`, `…Point`, `…BigStakePools`, `…AllStakePools`, `PoolStake`/`AccPoolStake` (`Ouroboros/Network/PeerSelection/LedgerPeers/Type.hs:108-415`) |

The era plays Haskell's `era` index. `toEraCBOR`/`fromEraCBOR` results (`PParams era`, `PoolDistr`) run at the
era's `eraProtVerLow` (Shelley 2, Allegra 3, Mary 4, Alonzo 5, Babbage 7, Conway 9), so a `PoolDistr` stake is an
untagged `[n, d]` before Conway and tag 30 from it. Plain `toCBOR` results run at version 0, cborg's own codec,
with the credential under `Either` at `shelleyProtVer`. `GetGenesisConfig` is the 15-field record of
cardano-ledger-shelley 1.18 (no `sgExtraConfig`), always at version 2. The relay port decodes as an `Int` and
wraps modulo 2^16, as `fromIntegral` does. CDDL does not apply: `result = any` (`local-state-query.cddl:22,30`).

**Evidence.** All 70 Shelley-era `Result_*` goldens pass, the 60 `cardano/…/CardanoNodeToClientVersion19` ones
inside the hard fork envelope and the 10 bare `shelley/…/ShelleyNodeToClientVersion15` ones (a new
`shelley/n2c/Result` golden adapter). `packages/vibe-cardano/tests/network/n2c/test_shelley_query_result_codec.py`
rebuilds every example of `Test.Consensus.Shelley.Examples` (`Examples.hs:137-191`) from the Haskell sources
(`mkDummyHash`, `examplePoolDistr`, `exampleNonMyopicRewards`, `testShelleyGenesis`, `emptyPParams`), never from a
golden. The `LedgerTip` hash is vibe's header hash of the header inside each era's `cardano/disk/Block_<Era>`
golden (`blockPoint blk`): `eba08022…3af8` for Shelley, `348cb9e6…7aa2` for Conway. The same test checks the
Shelley/Conway rational contrast (`820101` against `d81e820101`) and the negative cases with Haskell's texts:
`Version` 14, a 16-field genesis, an active-slot coefficient of `0 % 1`, `3 % 2` or `(-1) % 2`, a zero `k`, and
non-canonical `NonMyopicMemberRewards` maps. `packages/vibe-cardano/tests/network/peer_selection/test_ledger_peer_snapshot_codec.py`
covers every snapshot and relay branch: the kind/version mismatch, the three point failures, the indefinite-only
lists, the empty `NonEmpty`, the relay length check with its missing space, the length-3 SRV that reads one
field, tag 4, and port 65537 → 1. Still deferred to the devnet: a live 11.2.4 capture of these results
(`infra/ledger-oracle/scripts/n2c_session_capture.py`), the only check of real genesis delegates and domain or SRV
relays.

**Evidence, part b.** `packages/vibe-cardano/tests/network/n2c/test_shelley_ledger_query_results.py` (61 tests)
and the frozen cardano-cli transcripts. Haskell-written bytes, decoded and re-encoded exactly: every element of
the 21 Conway cardano-ledger-api `cbor/query*.cbor` goldens (written at 11, read at Conway's 9); the
`ChainDepState_<Era>` and `LedgerState_<Era>` disk goldens of all six eras and `shelley/disk/{ChainDepState,
LedgerState}` (`DebugChainDepState`, `DebugNewEpochState`, `DebugEpochState`, `GetAccountState`, `GetGovState`);
every output of the six `eras/<era>/impl/golden/tx.cbor` goldens, put in its compact form and written back by the
new compact-to-CBOR `TxOut` encoder (`ledger.core.tx_out.enc_tx_out_cbor`); and the node's own replies in
`n2c_cli.jsonl`, 22 of which now round-trip (the strict xfails are deleted), with `GetCBOR`'s payload opened and
decoded by the wrapped query (`test_get_cbor_inner_results_round_trip`: the node's 13 KB `DebugNewEpochState`,
`DebugChainDepState`, `GetPoolState`, `GetStakeSnapshots`, `GetPoolDistr2`). Structure only, from the cited
instances: `GetRewardProvenance`, `GetRewardInfoPools` (cborg's `encodeDouble`, not vendored), `GetStakePools`'
canonical-set refusals, the `TxOut` compact tags 3 and 4 and the pre-Conway `GetFuturePParams`. Open:
`query-gov-state`'s reply holds a pulsing snapshot whose `psDRepState` is the m7.1.0b stub; Allegra, Mary and
Alonzo `UTxO` results with CBOR `TxOut`s do not decode (M7.1.15). See the gap entry "the m7.8.13b Shelley results:
what is checked against what". The 24 `itGoldenToJSON` goldens of the same examples
(`ledger-api/conway/json`) print byte for byte through `ledger.api.query_json` (a `ledger-api/json` golden
adapter that decodes the sibling CBOR golden).

## Local chain-sync server (m7.8.14a, m7.8.14b)

N2C chain-sync is the node-to-node protocol with whole blocks instead of headers. Haskell has one chain-sync
server, `chainSyncServerForFollower`, over a ChainDB follower; the N2C side only chooses the follower, the codec
arguments and the per-connection bracket. Part a ports that N2C side as a library in
`packages/vibe-cardano/src/vibe/cardano/network/node_to_client/local_chain_sync/server.py`. The generic server,
`chainSyncServerPeer` and the state-directed `codecChainSync` belong to m7.7.7, and this module does not copy them.
Part b (m7.8.14b) composes them into the whole responder, `run_local_chain_sync_server`, which is Haskell's
`aChainSyncServer`: `chainSyncBlocksServer` over the follower, run by `runPeer` with `cChainSyncCodec`. `runPeer`
has **no byte limit and no time limit**, unlike the node-to-node `runPeerWithLimits` (`NodeToNode.hs:858-883`). It
is mini-protocol 5 of the running node's N2C listener since the ChainDB cutover (M7.6.9d,
`inbound_server._n2c_responders` over the ported ChainDB), in place of the pre-M7 `network/local_chainsync.py` and
`local_chainsync_protocol.py`. Part c (m7.8.14c) deletes those and re-runs the differential over the socket.

```mermaid
sequenceDiagram
  participant C as N2C client
  participant S as chain-sync server (m7.7.7, composed by m7.8.14b)
  participant F as follower (m7.6.5)
  participant DB as ImmutableDB / VolatileDB
  Note over S,F: aChainSyncServer: private registry,<br/>SelectedChain follower of getSerialisedBlockWithPoint
  C->>S: MsgRequestNext
  S->>F: followerInstruction
  F-->>S: RollBack Origin (FollowerInit)
  S-->>C: MsgRollBackward Origin tip
  C->>S: MsgFindIntersect [p, q, ...]
  S->>F: followerForward
  F-->>S: first point on the chain, or Nothing
  S-->>C: MsgIntersectFound p tip / MsgIntersectNotFound tip
  C->>S: MsgRequestNext
  S->>F: followerInstruction
  F->>DB: GetRawBlock
  F-->>S: AddBlock (WithPoint bytes point)
  S-->>C: MsgRollForward #6.24(bytes) tip
  Note over S,F: at the tip: Nothing, MsgAwaitReply,<br/>then followerInstructionBlocking
  Note over S,F: connection ends (any way): followerClose
```

| Piece (`network/node_to_client/local_chain_sync/server.py`) | Haskell counterpart (11.2.4 pins) |
|---|---|
| `chain_sync_block_server_follower(chain_db, registry)` | `chainSyncBlockServerFollower` (`MiniProtocol/ChainSync/Server.hs:54-59`): `newFollower chainDB registry SelectedChain getSerialisedBlockWithPoint` |
| `encode_serialised_block`, `decode_serialised_block` | `encodeNodeToClient`/`decodeNodeToClient` at `Serialised (HardForkBlock xs)` = `Serialise.encode`/`decode` (`SerialiseNodeToClient.hs:351-356`; `Ouroboros/Network/Block.hs:495-504`) |
| `N2C_CHAIN_SYNC_CODEC_ARGS` (`ChainSyncCodecArgs`, in `codecChainSync`'s argument order) | `cChainSyncCodec` of `defaultCodecs` (`Network/NodeToClient.hs:199-208`): the block, then `encodePoint`/`decodePoint` and `encodeTip`/`decodeTip` over the raw hash |
| `a_chain_sync_server(chain_db, run_peer)` | `aChainSyncServer` (`Network/NodeToClient.hs:438-453`): `bracketWithPrivateRegistry` around the follower, `followerClose` on every exit |
| `c_chain_sync_codec(role)` (m7.8.14b) | `cChainSyncCodec` (`Network/NodeToClient.hs:199-208`): m7.7.7's `codec_chain_sync` given `N2C_CHAIN_SYNC_CODEC_ARGS`, no new codec class |
| `chain_sync_blocks_server(runner, chain_db, flr, tracer)` (m7.8.14b) | `chainSyncBlocksServer` (`MiniProtocol/ChainSync/Server.hs:77-89`): `chainSyncServerForFollower tracer (getCurrentTip chainDB) flr` |
| `local_chain_sync_runner(channel)` (m7.8.14b) | `runPeer tracer cChainSyncCodec channel` (`Network/NodeToClient.hs:448-453`; `Driver/Simple.hs:209-228`): a responder `ProtocolRunner` with `size_limits=None`, `time_limits=None` |
| `run_local_chain_sync_server(chain_db, channel, tracer=...)` (m7.8.14b) | all of `aChainSyncServer them channel` (`Network/NodeToClient.hs:442-453`): `labelThisThread "LocalChainSyncServer"`, the bracket, `runPeer ... chainSyncServerPeer (hChainSyncServer flr)` |
| `LOCAL_CHAIN_SYNC_ID = 5` (m7.8.14b) | `localChainSyncMiniProtocolNum` (`cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:123-124`); registered since M7.6.9d |
| `storage/chain_db/api.py` `get_serialised_block_with_point` (stub filled here) | `getSerialisedBlockWithPoint = WithPoint <$> (Serialised <$> GetRawBlock) <*> getPoint` (`ChainDB/API.hs:765-771`) |

The block is never decoded: the payload is `tag 24` of the bytes the ChainDB holds, Byron blocks included (the note at
`NodeToClient.hs:178-181`). These are the follower answers a session gets, as Haskell's server maps them to
messages (`Server.hs:99-166`): the first `MsgRequestNext` of a connection is `MsgRollBackward Origin`, because a new
follower is `FollowerInit`. An unknown intersection leaves the follower where it was. A known one makes the
rollback to it the next instruction. At the tip, `MsgAwaitReply` is followed by the blocking update, and a fork
switch gives one rollback and then the new blocks.

**Evidence.** `packages/vibe-cardano/tests/network/node_to_client/test_local_chain_sync_server.py`:

- The follower runs over the Haskell-written preview ImmutableDB chunks and a VolatileDB and in-memory chain made
  of the next Haskell-written blocks. Every block arrives as exactly the bytes the 11.2.4 node wrote, read
  independently from the secondary indexes.
- A real fork of the Haskell-written VolatileDB file `blocks-6.dat` gives one rollback to the fork block, and then
  the other branch.
- The `SerialisedBlock_*` goldens (9 eras) are the payload for the example bytes. The N2C `Block_*` goldens
  (8 eras) are the payload of the disk `Block_*` goldens.
- The follower is closed when the peer returns, raises or is cancelled, and none is left after many connections.

`tests/conformance/cddl/test_encode_network.py` validates each server message against `chain-sync.cddl`, with the
`tag 24` disk-golden payloads. The live session runs on the devnet: `n2c_session_capture.py` now also records
the `local-chain-sync` and `local-chain-sync-await` sessions (mini-protocol 5).
`tests/conformance/test_n2c_session_vectors.py` replays them. It checks that every reply decodes with the N2C
codec arguments and re-encodes exactly, that Haskell answers as above, and that the capture plan's bytes are what
a Haskell client writes. The sessions were captured on the devnet on 2026-12-25 (11.2.4, `NodeToClientV_23`, tip
slot 1326, block 70) and all nine tests pass on them.

**The byte differential (m7.8.14b).** `tests/conformance/network/test_local_chain_sync_session_differential.py`
feeds the captured client bytes, one message at a time, to `run_local_chain_sync_server` over a ChainDB rebuilt from
the capture alone. Every block a session streamed goes, as the node sent it inside `tag 24`, into a real M7
VolatileDB; every other block of the 71 is a `HeaderFields` stand-in in the in-memory fragment that no store holds,
so a server that tried to send one would fail the test. Results:

- `local-chain-sync`: **17 of 17 replies byte-identical** to the 11.2.4 node's; `MsgDone` gets no reply, the server
  returns, and its follower is closed. Every reply's tip is `getCurrentTip`.
- `local-chain-sync-await`: **3 of 3** (`IntersectFound`, `RollBackward`, `MsgAwaitReply`). The server then waits in
  `followerInstructionBlocking`; cancelled there it closes the follower, and a new block on the chain is sent as
  `MsgRollForward #6.24(bytes) tip'`.
- **Malformed client messages:** the five failing chain-sync scripts of the Haskell `immdb-server` capture (a server
  key or unknown key in `StIdle`, a wrong list length, an indefinite outer list, a 31-byte hash). vibe sends nothing,
  raises `DecoderFailure`, closes the follower, and the codec fails at cborg's byte offset with cborg's message. The
  N2N capture is evidence for N2C because the client's `StIdle` messages carry no header, so both instantiations
  decode them with the same `decodePoint (decodeRawHash p)`.
- **No limits:** a 3000-point `MsgFindIntersect` (over N2N's 65535-byte `smallByteLimit`) is answered; the N2N runner
  fails the same bytes with `ExceededSizeLimit`.
- The 17 frames are valid against `chain-sync.cddl` (`tests/conformance/cddl/test_encode_network.py`).

The message-level tests in `test_local_chain_sync_server.py` run the whole responder over the Haskell-written preview
chain (the ImmutableDB-to-memory crossing, ending in `MsgAwaitReply`) and the `blocks-6.dat` fork (one
`MsgRollBackward fork_point tip'`, then the other branch), and check the task name and the follower closing on
`MsgDone`, a decode failure and cancellation.

**Caveat: in-memory only.** At capture time the 11.2.4 node very likely held most of the 71 blocks in its
ImmutableDB, so its follower answered the deep points from `FollowerInImmutableDB`. The differential's fixture keeps
the whole chain in the in-memory fragment. `Follower.hs` answers both the same, and the follower-level preview tests
cover the ImmutableDB path, but this differential does not. A re-capture that records every block's bytes lets
m7.8.14c split the chain at the devnet's `k` and run the same session over both paths, and then over the running
node's socket. Until M7.6.9d the live node served the pre-M7 module, whose `MsgRollForward` has no `tag 24` (N2C-13); since then
it serves this one. N2C-13's strict xfail in `tests/conformance/divergences/n2c.toml` calls the pre-M7 encoder
directly and goes with it at m7.8.14c. See the
[gap entry](../../specs/gaps/miniprotocols_n2c.md).

## LocalStateQuery server (m7.8.12b)

Part b (VNODE-708) ports the node's LocalStateQuery server and the answers that need no era code. The server is
one loop over the m7.8.2a type and codec, in the style of the M7 node-to-node servers: in each state it awaits
the client's message, runs the handler and sends the reply. As in Haskell (`Stateful.runPeer`, no
`runPeerWithLimits`), there are no byte or time limits. The handlers come from the consensus
`localStateQueryServer`, whose `getView` is `ChainDB.allocInRegistryReadOnlyForkerAtPoint` in the registry of the
connection's thread.

```mermaid
stateDiagram-v2
  [*] --> StIdle
  StIdle --> StAcquiring: MsgAcquire target<br/>getView target
  StAcquiring --> StAcquired: MsgAcquired<br/>(registry key, read-only forker)
  StAcquiring --> StIdle: MsgFailure [2,0] PointTooOld<br/>MsgFailure [2,1] PointNotOnChain
  StAcquired --> StQuerying: MsgQuery q
  StQuerying --> StAcquired: MsgResult (answerQuery cfg forker q)
  StAcquired --> StAcquiring: MsgReAcquire target<br/>release key, then getView
  StAcquired --> StIdle: MsgRelease<br/>release key
  StIdle --> StDone: MsgDone
  StDone --> [*]
  note right of StQuerying
    UnsupportedQuery (DebugLedgerConfig, an era's own answer)
    ends the server: the connection closes, no reply
  end note
```

`answerQuery` dispatches on the query. A `BlockQuery` goes to the hard fork `BlockSupportsLedgerQuery` instance,
which splits again:

- `QueryHardFork`: `GetInterpreter` is `mkInterpreter (hardForkSummary cfg st)`, and `GetCurrentEra` is the
  telescope's era.
- `QueryAnytime GetEraStart`: `situate` places the era against the telescope. A past era returns its start, the
  current era its start, and the next era the current era's `mkUpperBound` at `singleEraTransition`, if known. A
  later era returns `Nothing`.
- `QueryIfCurrent`: a pure query from another era than the ledger's returns the `Left` mismatch. A lookup or
  traverse query returns it only when its era is later than the ledger's; for an earlier era Haskell still runs
  that era's table answer. A traverse query reaches the Cardano `answerBlockQueryHFTraverse` since m7.8.13c
  ([below](#the-traversing-queries-on-a-worker-thread-m7813c)). A pure or lookup query reaches an era hook that
  raises `UnsupportedQuery` until the Shelley `answerPureBlockQuery` and `answerBlockQueryHFLookup` are ported.
  The result codecs those answers will go out through exist for every constructor since m7.8.13b.

`distribExtLedgerState`'s `mustMatchNS` checks run exactly where Haskell's pattern matches force them, with
Haskell's `"HeaderState from wrong era"` and `"AnnTip from wrong era"` errors, and the per-era configs are built
only for an era that answers. `GetSystemStart` is `getSystemStart` of the block config: for the Cardano block the
first era's, Byron's genesis `startTime` (`getSameConfigValue`, whose equality check is compiled out of a release
build). The node's block config is `cardano_block_config` of `protocol_info_cardano` (`CardanoBlockConfig`, `Node.hs:845-854`, M7.8.12e). `GetChainBlockNo` and `GetChainPoint` read the forker's header state.

| Module (`packages/vibe-cardano/src/vibe/cardano/…`) | Haskell counterpart (11.2.4 pins) |
|---|---|
| `network/node_to_client/local_state_query/server.py`: `ServerStIdle`, `SendMsgAcquired`/`SendMsgFailure`, `ServerStAcquired`, `SendMsgResult`, `LocalStateQueryServer`, `run_local_state_query_server_peer` | `Ouroboros.Network.Protocol.LocalStateQuery.Server` (`Server.hs:26-146`), run as `Stateful.runPeer` (`ouroboros-consensus-diffusion/.../Network/NodeToClient.hs:471-481`) |
| `consensus/miniprotocol/local_state_query/server.py`: `local_state_query_server`, `chain_db_get_view`, `ledger_db_target` | `Ouroboros.Consensus.MiniProtocol.LocalStateQuery.Server.localStateQueryServer` (`Server.hs:25-81`); `hStateQueryServer` (`NodeToClient.hs:142-144`) |
| `consensus/ledger/query.py`: `answer_query`, `UnsupportedQuery` | `answerQuery` (`Ledger/Query.hs:250-276`); `UnsupportedQuery` has no counterpart (gap entry) |
| `consensus/hardfork/combinator/query_answer.py`: `answer_pure_block_query`, `answer_block_query_lookup`/`_traverse`, `distrib_ext_ledger_state`, `distrib_header_state`, `interpret_query_if_current*`, `interpret_query_anytime`, `answer_query_anytime`, `interpret_query_hard_fork` | `BlockSupportsLedgerQuery (HardForkBlock xs)` and its helpers (`HardFork/Combinator/Ledger/Query.hs:211-551`) |
| `consensus/hardfork/combinator/state.py`: `Situated*`, `situate` | `Situated`, `situate` (`HardFork/Combinator/State/Infra.hs:109-127`) |
| `consensus/config/supports_node.py`: `ConfigSupportsNode`, `ByronBlockConfig`, `ShelleyBlockConfig`, `get_system_start`, `get_network_magic` | `ConfigSupportsNode` (`Config/SupportsNode.hs`), the Byron and Shelley instances (`Byron/Node.hs:292-299`, `Shelley/Node/Common.hs:93-95`), `getSameConfigValue` (`HardFork/Combinator/Node.hs:36-56`) |

The N2C listener runs this server since m7.8.12c, and the old `local_statequery*` modules are deleted
([next section](#localstatequery-on-the-listener-m7812c)).

**Evidence.**

- `packages/vibe-cardano/tests/network/n2c/test_lsq_server.py` transcribes `prop_localStateQueryServer`
  (`Test/Consensus/MiniProtocol/LocalStateQuery/Server.hs:97-185`). A random `BlockTree` (`mkTree 0.2`) has its
  preferred chain pushed into the real V2 LedgerDB with `k` from 1 to 100. The Examples client acquires and queries
  a permutation of `VolatileTip`, `ImmutableTip` and every block's `SpecificPoint`, and `checkOutcome` is applied
  verbatim. The ouroboros-network `prop_connect` (`LocalStateQuery/Test.hs:193-224`) runs the Examples client and
  server through vibe's loop and codec.
- The same file replays rows 0-10 of the live 11.2.4 session (`n2c_sessions.jsonl`: tip slot 1326, block 70,
  `k = 5`), and every reply is the Haskell node's byte for byte: `8101` for each acquire, the `GetSystemStart` and
  `GetChainPoint` results, `820201` for the bogus point and `820200` for Origin. It also checks that every forker
  is closed after a re-acquire, a release, or a failed query.
- `packages/vibe-cardano/tests/network/n2c/test_lsq_answer_hfc.py` answers on the Haskell-written devnet
  snapshots. `GetInterpreter` gives the ledger oracle's `hardForkSummary` bytes for all six configurations,
  including the four with a Dijkstra epoch. `GetEraStart` for every era index matches that summary's era starts,
  with `Nothing` past its last era. `GetChainPoint` matches `chain.json`, and `GetCurrentEra` is Conway. A
  `QueryIfCurrent` of every other era gives the `Left` mismatch in the `Result_EraMismatch*` golden layout.
- The deferred devnet check runs `cardano-cli query tip` and `query era-history` against vibe and a Haskell node,
  and expects identical results once the node passes its ChainDB to the listener (M7.6.9).

## LocalStateQuery on the listener (m7.8.12c)

Part c (VNODE-546) puts the part-b server on the N2C listener. It ports the protocol-7 slice of Haskell's
node-to-client application: `mkHandlers.hStateQueryServer`, `defaultCodecs.cStateQueryCodec`,
`mkApps.aStateQueryServer` and `responder.localStateQueryProtocol`. The handshake's application is now the agreed
`(NodeToClientVersion, block version)` pair, as `ntcApps blockVersion version` takes it, and the pair picks the
codec. Each run of the responder gets its own resource registry. The registry holds the read-only forker the
client acquires, so a run that ends in any way (`MsgDone`, a failed query, a closed socket) closes it.

```mermaid
sequenceDiagram
  participant C as client (cardano-cli)
  participant H as run_n2c_server
  participant R as protocol-7 responder
  participant DB as ChainDB
  C->>H: MsgProposeVersions
  H->>C: MsgAcceptVersion (NodeToClientV_23)
  Note over H: application = (V23, CardanoNodeToClientVersion19)<br/>default_codec_local_state_query(block, version)
  H->>R: _n2c_responder: run once
  Note over R: with_registry() as rr (withRegistry)
  C->>R: MsgAcquire VolatileTip [8]
  R->>DB: alloc_in_registry_read_only_forker_at_point(target, rr)
  DB-->>R: (key, forker)
  R->>C: MsgAcquired [1]
  C->>R: MsgQuery q [3, q]
  R->>C: MsgResult (answer_query cfg forker q) [4, r]
  C->>R: MsgRelease [5]
  R->>DB: rr.release(key): forker closed
  C->>R: MsgDone [7]
  Note over R: clean exit: the registry closes
  H->>R: restart (InboundGovernor.hs:458-470): fresh run, fresh registry
```

| vibe (`packages/vibe-cardano/src/vibe/cardano/…`) | Haskell counterpart (11.2.4 pins) |
|---|---|
| `node/inbound_server.py` `_n2c_responders`: protocol 7's `_local_state_query`, `local_state_query_server(ExtLedgerCfg(cfg), chain_db_get_view(chain_db, rr), rr)` | `mkHandlers NodeKernelArgs{cfg} NodeKernel{getChainDB}`, `hStateQueryServer = \reg -> localStateQueryServer (ExtLedgerCfg cfg) $ \target -> ChainDB.allocInRegistryReadOnlyForkerAtPoint getChainDB target reg` (`ouroboros-consensus-diffusion/.../Network/NodeToClient.hs:132-148`) |
| `consensus/miniprotocol/local_state_query/codec.py`: `default_codec_local_state_query(block_version, network_version)` | `defaultCodecs ccfg version networkVersion`, `cStateQueryCodec` with `queryVersion = nodeToClientVersionToQueryVersion networkVersion` (`NodeToClient.hs:186-245`, field at :215-223) |
| `_local_state_query`: `with with_registry() as rr: await run_local_state_query_server_peer(server, codec, channel)` | `aStateQueryServer`: `withRegistry $ \rr -> Stateful.runPeer ... cStateQueryCodec channel StateIdle (localStateQueryServerPeer (hStateQueryServer rr))` (`NodeToClient.hs:467-479`) |
| the protocol-7 entry of `_n2c_responders` under `_n2c_responder` | `localStateQueryProtocol = ResponderProtocolOnly $ MiniProtocolCb $ \ctx -> aStateQueryServer ...` (`NodeToClient.hs:513-515`); `localStateQueryMiniProtocolNum = 7` (`cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:129-130`) |
| `run_n2c_server`: `agreed_application` returns `(version, block_version)`, passed to `_run_n2c_mux` | `NTC.responder version versionData $ ntcApps blockVersion version` (`Ouroboros/Consensus/Node.hs:795-802`); `NTC.mkApps ... (NTC.defaultCodecs codecConfig blockVersion networkVersion) (NTC.mkHandlers nodeKernelArgs nodeKernel)` (`Node.hs:713-717`) |

`run_n2c_server` lost its `ledger_db` argument, which had no Haskell counterpart, and gained the keyword
`top_level_config` (`pInfoConfig`).

**Fail closed until M7.6.9d.** Until the ChainDB cutover the running node could not give the listener a
`TopLevelConfig` or an M7 ChainDB, so m7.8.12c ran a shim on protocol 7 that closed the connection on the
client's first LocalStateQuery bytes with no reply. Since M7.6.9d the serve thread (`node/run.py`
`_run_serve_thread`) passes `pInfoConfig` of `protocol_info_cardano` and the ported ChainDB, as
`mkNodeToClientApps nodeKernelArgs nodeKernel` does (`Node.hs:713-717`), and the shim is deleted (the C2
manifest's boot gate keeps it out). A listener started without them (listener tests only) runs no protocol-7
responder. See the [gap entry](../../specs/gaps/miniprotocols_n2c.md).

Two things are left to other modules. A client that pipelines a new `MsgAcquire` in the same SDU as `MsgDone`
loses it: Haskell's mux pushes a finished run's trailing bytes back into the ingress queue (`Mux.hs:390-393`), and
`_n2c_responder` drops them (as for local tx-monitor; cardano-cli never pipelines that way). `answer_query`
runs on the listener's event loop for every query but the traversing ones, which m7.8.13c moved, with the
encoding of their results, to worker threads of the run's registry ([next section](#the-traversing-queries-on-a-worker-thread-m7813c)).

**Evidence.**

- `tests/conformance/test_n2c_cli_vectors.py::test_lsq_session_through_vibe_server` replays each cardano-cli
  11.7.0.0 LocalStateQuery connection into the server and then through `run_n2c_server` over its Unix socket, with
  the capture's `TopLevelConfig` and a ChainDB over the capture's snapshot. The four connections whose answers vibe
  has (`query-tip/1`, `query-era-history/1`, `query-protocol-parameters/1`, `query-slot-number/1`) get the 11.2.4
  node's bytes on both paths, and the forkers balance. Since m7.8.13c the test's LedgerDB also holds the
  snapshot's UTxO table, and `query-utxo-whole/1` and `query-utxo-address/1` pass too. The other 25 stay strict
  xfails, all owned by m7.8.13.
  This replaces `test_running_listener_query_tip`: `query-tip/1` now passes through the listener, and `query-tip/0`
  (the era probe's `GetGenesisConfig`) is m7.8.13's.
- `packages/vibe-cardano/tests/network/n2c/test_lsq_server.py::test_live_session_over_the_running_listener` sends
  rows 0-10 of the frozen live 11.2.4 session over the socket after a V23 handshake. It gets the node's replies
  byte for byte (`820201` PointNotOnChain, `820200` PointTooOld, no reply to the releases and `MsgDone`), and then
  `8101` again from the restarted run.
- `test_unanswered_query_on_the_listener_closes_and_releases`: `MsgQuery DebugLedgerConfig` closes the connection
  with no `MsgResult`, and the registry closes the forker. `test_client_closing_while_acquired_releases_the_forker`:
  a client that closes in `StAcquired` leaves no forker, and the listener serves the next connection.
- `test_default_codec_round_trips_the_live_session`: the node codec reads and rewrites every message of the live
  session. Tests 7-8 of `test_n2c_cli_vectors.py` use it for every cardano-cli server reply.
- `packages/vibe-cardano/tests/network/n2c/test_n2c_server_cutover.py`: without a config the connection stays
  open while nothing is sent on 7, `8108` then closes it with no protocol-7 bytes, and local tx-monitor is
  answered first on the same connection.

## The traversing queries on a worker thread (m7.8.13c)

Part c of M7.8.13 (VNODE-556, finding N2C-06) answers the two `QFTraverseTables` queries, `GetUTxOWhole` and
`GetUTxOByAddress` (and `GetCBOR` of either), and moves their reads and the encoding of their results off
the listener's event loop.

**The answer.** The Cardano `answerBlockQueryHFTraverse` (`Cardano/QueryHF.hs:93-100`) calls the Shelley
`answerShelleyTraversingQueries` (`Shelley/Ledger/Query.hs:1078-1139`) with the era's `ejectHardForkTxOut` and
`shelleyCardanoFilter`. Its `loop` reads the forker's UTxO table one `roforkerRangeReadTables` chunk at a time.
A chunk holds at most `QueryBatchSize` entries (100 000 by default). The first read starts from
`NoPreviousQuery`; each next one starts after the previous chunk's last key (`PreviousQueryWasUpTo`). The loop
ends at the first empty chunk. Each chunk is filtered by the query's predicate: every output for
`GetUTxOWhole`, or the outputs whose serialised address is one of the queried addresses for `GetUTxOByAddress`.
The kept outputs are ejected to the query's era and unioned into the result. `GetCBOR q` is the bytes of
`encodeShelleyResult maxBound q`.

The table's outputs are always in the forker's ledger era, because the V2 handle upgrades the whole table at an
era boundary. So a query of an earlier era than the ledger's fails with Haskell's `error "anachrony"` on the first
output it keeps, and the connection closes. Byron has no traversing query.

**The worker threads.** Haskell answers every query, and encodes its `MsgResult`, in the connection's own
mini-protocol thread. vibe's server runs on the listener's event loop, the one `vibe-serve` loop of every inbound
N2N and N2C connection, and a whole-table read would stall them all. So the server answers a query whose footprint
is `QFTraverseTables` in a thread of the run's own registry (`LocalStateQueryServer.answerQuery`), through
m7.8.7b's `call_in_registry_thread`. Encoding the answer is O(UTxO) too: about 2.9 µs per entry in our
measurement (200 000 Conway outputs of the devnet snapshot in 0.58 s), tens of seconds for a mainnet-sized table.
So its `SendMsgResult` carries `encode_in`, and the peer runs the codec's `encode f (MsgResult r)` through it, in a
second thread of the registry (`LocalStateQueryServer.encodeResult`). The peer then queues the bytes on the loop,
the same bytes the loop would have written, and the muxer cuts SDUs from them. Every other query, and its
encoding, stays on the loop: they are O(1), or O(keys) for the lookups.

```mermaid
sequenceDiagram
  participant C as client
  participant S as LSQ server (event loop)
  participant W as answerQuery worker (thread of rr)
  participant E as encodeResult worker (thread of rr)
  participant F as read-only forker (in rr)
  C->>S: MsgQuery GetUTxOWhole [3, q]
  S->>W: call_in_registry_thread(rr, answer_query)
  loop until an empty chunk
    W->>F: roforker_range_read_tables(prev)
    F-->>W: chunk, last key
  end
  W-->>S: UTxO
  S->>E: encode_in(encode f (MsgResult r))
  E-->>S: bytes [4, r]
  Note over S: the loop served other connections during both threads
  S->>C: MsgResult [4, r]
  Note over S,W: connection closed mid-query or mid-encode: the server is cancelled,<br/>cancels that thread and waits for it, then the registry closes the forker
```

The worker's exception is re-raised in the server coroutine that awaits it. That ends this run and closes this
connection, as an exception in Haskell's mini-protocol thread does (`handleQuery` runs `answerQuery` in the
connection's thread, `LocalStateQuery/Server.hs:74-80`; the connection's mux monitor ends that connection on it,
`Network/Mux.hs:614-621`). The worker is not linked to the registry with
`fork_linked_thread`: that would throw the exception into the event loop's thread and end every connection on the
loop. When the connection goes down mid-query, the cancelled server cancels the worker and waits for it, up to
the registry's cancel grace (`THREAD_CANCEL_GRACE_S`), before the registry closes the forker; a read still running
past the grace is the case the gap entry records. A connection
that goes down mid-encode cancels the encoding thread the same way. The deviation
is recorded in the [N2C gap file](../../specs/gaps/miniprotocols_n2c.md), "LocalStateQuery answers the traversing
queries on a worker thread".

| vibe (`packages/vibe-cardano/src/vibe/cardano/…`) | Haskell counterpart (11.2.4 pins) |
|---|---|
| `consensus/shelley/query_tables.py`: `answer_shelley_traversing_queries`, `shelley_qf_traverse_tables_predicate` | `answerShelleyTraversingQueries`, `shelleyQFTraverseTablesPredicate` (`Shelley/Ledger/Query.hs:1053-1139`) |
| `consensus/hardfork/cardano/query_hf.py`: `answer_block_query_hf_traverse`, `query_ledger_get_traversing_filter`, `eject_hard_fork_tx_out`, `Anachrony` | `answerBlockQueryHFTraverse`, `answerCardanoQueryHF`, `queryLedgerGetTraversingFilter`, `shelleyCardanoFilter` (`Cardano/QueryHF.hs:40-119`); `ejectHardForkTxOut` (`Cardano/Ledger.hs:149-162`) |
| `consensus/hardfork/combinator/query_answer.py`: `answer_block_query_hf_traverse` | the `BlockSupportsHFLedgerQuery` method the walk calls (`HardFork/Combinator/Ledger/Query.hs:451-452`) |
| `consensus/miniprotocol/local_state_query/server.py`: `traverses_tables`, `QUERY_THREAD_LABEL`, `ENCODE_THREAD_LABEL` | none: `handleQuery` runs `answerQuery` in the server's thread (`MiniProtocol/LocalStateQuery/Server.hs:73-81`); gap entry |
| `network/node_to_client/local_state_query/server.py`: `SendMsgResult.encode_in` | none: the driver encodes each `Yield` in the connection's thread (`Stateful.runPeer`, `NodeToClient.hs:471-481`); gap entry |

The lookup query `GetUTxOByTxIn` (`answerShelleyLookupQueries`) and the pure Shelley queries are still other
parts of M7.8.13 and fail closed.

**Evidence.**

- `packages/vibe-cardano/tests/network/n2c/test_lsq_traversing_queries.py` reads the Haskell-written devnet
  snapshot `1349_db-analyser` through a real V2 LedgerDB, two entries per chunk. The encoded `GetUTxOWhole` result
  has the ledger oracle's `utxo_sha256` and `utxo_size` for that snapshot. The reads are `NoPreviousQuery`, five
  `PreviousQueryWasUpTo`, then the empty chunk. `GetUTxOByAddress` keeps exactly the outputs at each queried
  address, `GetCBOR` wraps the encoded whole result, and a Babbage query of the Conway table raises `anachrony`.
  The same file checks the worker: the loop keeps running while a gated read waits, the read runs in the worker
  thread, an O(1) query stays on the loop, the worker's exception ends the run with that exception, and a
  cancelled query ends the worker before the forker closes. Over the peer and a channel, the `GetUTxOWhole`
  result is encoded in the encoding thread while the loop runs, the bytes sent are the ones the codec writes on
  the loop, an O(1) result is encoded on the loop, and a connection cancelled mid-encode ends that thread before
  the forker closes. Running every query on the loop fails the worker tests, and encoding every result on the loop
  fails the two encoding tests at once; stopping the loop after one chunk fails the digest.
- `tests/conformance/test_n2c_cli_vectors.py::test_lsq_session_through_vibe_server[query-utxo-whole/1]` and
  `[query-utxo-address/1]` replay cardano-cli's sessions into the server and over the listener's Unix socket, with
  the capture's snapshot table in the LedgerDB, read two entries per chunk. Every reply is the 11.2.4 node's,
  byte for byte, and the forkers balance. Their strict xfails are deleted.

## cardano-cli conformance (m7.8.17a)

The evaluator drives vibe with `cardano-cli`, so the N2C bytes `cardano-cli` 11.7.0.0 (the 11.2.4 release)
exchanges with an 11.2.4 node are frozen and replayed through vibe (finding N2C-16, part a). Nothing here is
from a spec: the oracle is the node's own replies.

```mermaid
sequenceDiagram
  participant CLI as cardano-cli 11.7.0.0
  participant P as RecordingProxy
  participant N as cardano-node 11.2.4
  participant T as n2c_cli.jsonl
  participant V as vibe codecs and servers
  Note over CLI,N: capture (n2c_cli_capture.py, one docker run, no network)
  CLI->>P: SDUs (handshake, LSQ 7, LTS 6, LTM 9, chain-sync 5)
  P->>N: the same bytes, verbatim
  N->>P: replies
  P->>CLI: the same bytes, verbatim
  P->>T: every SDU per direction, with its time and who closed first
  Note over T,V: offline replay (test_n2c_cli_vectors.py, every CI run)
  T->>V: each message: decode, re-encode, compare bytes
  T->>V: each LSQ connection: client messages into the m7.8.12b server
  V-->>T: replies compared with the node's, byte for byte
  Note over CLI,V: deferred two-socket differential (n2c_cli --diff, Linux, C3)
  CLI->>N: each command against the Haskell node, then vibe, then Haskell again
  CLI->>V: exit code, stdout, stderr and messages compared
```

`infra/ledger-oracle/scripts/n2c_cli_capture.py` builds the m7.0.10 apply-tx corpus chain (a one-pool Conway
devnet, magic 42), boots a peerless 11.2.4 node on it, and runs 38 commands in the order of Haskell's
`hprop_cli_queries` (`cardano-testnet/test/cardano-testnet-test/Cardano/Testnet/Test/Cli/Query.hs:80-541`),
each through a fresh `RecordingProxy`. The proxy is two threads per connection that copy bytes unchanged and
split them into SDUs (`Network/Mux/Codec.hs:39-90`) for the record only. It writes
`tests/conformance/vectors/network/n2c_cli.jsonl` (one row per command: argv with the socket, key and work paths
as placeholders, exit code, stdout, stderr, every connection's SDUs), `n2c_cli.meta.json` (node and cli versions,
image ids, tip, chain, the context values) and `n2c-cli/` (the chain, the genesis files without keys, and the
ledger snapshot at the capture's tip). `n2c_cli_capture_devnet.sh` runs it in one `docker run --network none`.
The same run then sends m7.8.1c's eight handshake cases to the same node and writes `n2c_cli_haskell.json`, the
Haskell half of the [cardano-cli differential](#the-cardano-cli-differential-part-c); that file is not captured yet.

What the capture shows about the client:

- Every query opens an era probe first: `MsgAcquire VolatileTip` `[8]`, `GetCurrentEra`, the Shelley
  `GetGenesisConfig` of that era, `MsgRelease`, `MsgDone`. Then one or more query connections, each with the
  same acquire, the queries, `MsgRelease` before `MsgDone`. `query kes-period-info` also follows the chain with
  local chain-sync (5).
- `query tx-mempool` is the era probe plus one LocalTxMonitor connection; `tx-exists` opens one more
  LocalStateQuery connection before it. `transaction submit` opens a single LocalTxSubmission connection, with no
  probe.
- `transaction submit` of a valid tx gets `MsgAcceptTx` `[1]`. A double spend gets `MsgRejectTx` whose reason is
  `[[6, ApplyTxError]]` (`encodeEitherMismatch`'s `Right`, `Serialisation/Common.hs:540-550`), with one
  `ConwayMempoolFailure` "All inputs are spent...". cardano-cli exits 1 for it.
- A tx whose vkey witness signature is one byte short never reaches the node: cardano-cli refuses to read the
  file ("PinnedSizedBytes 64: wrong length, expected 64 bytes but got 63") and opens no connection. So this
  capture cannot test the node's answer to it; the raw-bytes probe is `n2c_submit.jsonl` (m7.8.10a), and the
  differential runs the same command against both nodes.
- `ping --mode query`: the node closes its end in the same millisecond as `MsgQueryReply`, before cardano-cli
  closes its own ([gap analysis](../../specs/gaps/miniprotocols_n2c.md)).

Two commands are not run: `query ref-script-size` (the capture chain holds no reference-script output;
`Query.hs:332-350` builds one first) and `query stake-pool-default-vote` (Haskell's own test skips it,
`Query.hs:306`).

### State per command

Each command's connections are replayed three ways: the client's messages through vibe's codecs (test 7), the
node's replies through vibe's codecs (test 8), and the LocalStateQuery connections into the m7.8.12b server
over the capture's snapshot (test 9). The era probe (connection 0) is the same for every query and is checked
once. "pass" is green today; a module name is a strict xfail in `tests/conformance/divergences/n2c.toml`
(finding N2C-16) that the owner's PR turns into an XPASS and deletes.

| Command | Connections (after the probe) | Exit | Codecs (tests 7-8) | LSQ server (test 9) |
|---|---|---|---|---|
| `ping-query` | handshake only | 0 | pass | — |
| `query-tip` | the era probe itself, then LSQ | 0 | pass | m7.8.13 (the probe); the LSQ connection passes |
| `query-era-history` | LSQ | 0 | pass | pass |
| `query-protocol-parameters` | LSQ, LSQ | 0 | pass | m7.8.13 |
| `query-utxo-whole` | LSQ | 0 | pass | pass (m7.8.13c) |
| `query-utxo-address` | LSQ | 0 | pass | pass (m7.8.13c) |
| `query-utxo-txin` | LSQ | 0 | pass | m7.8.13 |
| `query-stake-pools` | LSQ | 0 | pass | m7.8.13 |
| `query-pool-state` | LSQ | 0 | pass | m7.8.13 |
| `query-stake-distribution` | LSQ | 0 | pass | m7.8.13 |
| `query-spo-stake-distribution-all` | LSQ ×3 | 0 | pass | m7.8.13 |
| `query-stake-address-info` | LSQ | 0 | pass | m7.8.13 |
| `query-ledger-state` | LSQ | 0 | pass | m7.8.13 |
| `query-protocol-state` | LSQ | 0 | pass | m7.8.13 |
| `query-stake-snapshot-all` | LSQ | 0 | pass | m7.8.13 |
| `query-gov-state` | LSQ | 0 | m7.1.0b (the pulsing snapshot's `DRepState`) | m7.8.13 |
| `query-constitution` | LSQ | 0 | pass | m7.8.13 |
| `query-drep-state-all` | LSQ, LSQ | 0 | pass | m7.8.13 |
| `query-drep-stake-distribution-all` | LSQ (the same bytes as `drep-state-all`'s second) | 0 | pass | m7.8.13 (as `drep-state-all`'s second) |
| `query-committee-state` | LSQ | 0 | pass | m7.8.13 |
| `query-treasury` | LSQ | 0 | pass | m7.8.13 |
| `query-proposals-all` | LSQ | 0 | pass | m7.8.13 |
| `query-ratify-state` | LSQ | 0 | pass | m7.8.13 |
| `query-future-pparams` | LSQ | 0 | pass | m7.8.13 |
| `query-ledger-peer-snapshot` | LSQ | 0 | pass | m7.8.13 |
| `query-slot-number` | LSQ | 0 | pass | pass |
| `query-leadership-schedule-current` | LSQ | 0 | pass | m7.8.13 |
| `query-kes-period-info` | LSQ, chain-sync | 0 | pass | m7.8.13 |
| `query-tx-mempool-info-empty` | LTM | 0 | pass | — |
| `query-tx-mempool-next-tx-empty` | LTM | 0 | pass | — |
| `submit-valid` | LTS (no probe) | 0 | m7.1.13 | — |
| `query-tx-mempool-info-one` | LTM | 0 | pass | — |
| `query-tx-mempool-next-tx-one` | LTM | 0 | m7.1.13 | — |
| `query-tx-mempool-tx-exists` | LSQ, LTM | 0 | m7.1.13 | pass |
| `submit-double-spend` | LTS (no probe) | 1 | m7.1.13, m7.4.21 | — |
| `submit-short-signature` | none: refused by cardano-cli | 1 | — | — |

Owners: m7.1.13 (the `GenTx`/`GenTxId` payloads), m7.4.21 (the Conway `ApplyTxError` of `MsgRejectTx`), and
m7.8.13 (the Conway era results and the server's answers to them). The argument decoders are merged: the `TxIn`
and `Addr` elements of `GetUTxOByTxIn` and `GetUTxOByAddress` since m7.1.4b, and the `GetDRepState`,
`GetDRepStakeDistr`, `GetCommitteeMembersState` and `GetProposals` arguments since m7.8.6c (VNODE-675); those
queries now fail on m7.8.13's result codec (`NotImplementedError`) and the server's `UnsupportedQuery`. The
probe's `GetGenesisConfig` answer is m7.8.13's, so the probe's server session (`query-tip/0`, test 9) waits for
it; `query tip`'s own connection (`GetChainPoint`, `GetChainBlockNo`, the HFC queries) already gets Haskell's
bytes from the server.

Two checks that failed on the running listener have since passed: `query tip`'s connections through
`run_n2c_server` (m7.8.12c, test 9 above), and `test_version_query_connection_closes_like_haskell`, the
listener closing a version-query connection right after `MsgQueryReply` as the node does (M7.8.1d; it held the
connection 20 s before).

### The differential (deferred to C3)

`python -m vibe.tools.oracle.n2c_cli --diff --haskell-socket A --vibe-socket B --magic M --out report.json` runs
every command against both sockets through a recording proxy on each side, with the pinned toolbox image. Each
query runs Haskell, vibe, Haskell: a field that differs between the two Haskell runs is reported as unstable,
not as a vibe difference. The stateful commands (submit, then the mempool queries) run once per side, so both
nodes must be peerless on the same ImmutableDB. It compares the exit code, stdout (as JSON, with `syncProgress`
allowed to differ by the measured spread of the two Haskell runs), stderr, and every message per protocol and
direction, and reports the first differing message. It refuses to run on macOS (Unix sockets do not cross the
Docker Desktop VM) and needs the servers wired: LTS 8.10b, LSQ 8.12, era answers 8.13, local chain-sync 8.14b.
`--check` validates the frozen transcript only.

Evidence:

- `tests/conformance/test_n2c_cli_vectors.py`: the proxy forwards bytes unchanged and keeps a partial SDU
  (tests 1-2); messages split on CBOR term boundaries, not SDUs; the differential's comparison on synthetic
  rows (including the Haskell-vibe-Haskell order and the unstable flag); the capture's meta is the 11.2.4 node
  at cardano-node `20629111`; `query tip` stdout agrees with the capture's `chain.json`; the handshake replies
  (pure server and running listener); tests 7-9 above; and the submit rows.
- `tests/conformance/vectors/network/n2c_cli.jsonl`, `n2c_cli.meta.json` and `n2c-cli/`: the capture.
- `python -m vibe.tools.oracle.n2c_cli --check`: the transcript is well formed.
- `tests/conformance/test_n2c_cli_handshake_vectors.py`: m7.8.1c's handshake cases, from the same capture script
  ([part c](#the-cardano-cli-differential-part-c)).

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
replayed by `tests/conformance/test_n2c_session_vectors.py` (skips until the vectors are captured on the devnet). The
fourth leg is `cardano-cli` itself: every N2C message `cardano-cli` 11.7.0.0 exchanged with an 11.2.4 node on 38
commands, frozen in `tests/conformance/vectors/network/n2c_cli.jsonl` and replayed through vibe's codecs and
LocalStateQuery server by `tests/conformance/test_n2c_cli_vectors.py`, with a two-socket differential for C3
([cardano-cli conformance](#cardano-cli-conformance-m7817a)), and its handshake cases against vibe's listener,
frozen in `n2c_cli_vibe.json` and compared by `tests/conformance/test_n2c_cli_handshake_vectors.py`
([part c](#the-cardano-cli-differential-part-c)). The LocalTxSubmission server (8.10) plugs into the tx differential (m7.0.9) as its `n2c` sink: one `MsgSubmitTx` per mutation or corpus case, compared with Haskell's accept, `MsgRejectTx` bytes, or closed connection for an undecodable GenTx (strict xfails owned by M7.8.10 in `tests/conformance/divergences/n2c.toml`; see the [Testing Guide](../../reference/testing.md#tx-differential-m709)). Codec and server modules are verified on the
`CardanoNodeToClientVersion19` golden corpus, the CDDL specs and byte diffs against a live 11.2.4 socket.

## Phase Assignment
**Implementation Phase:** 5 (repair in M7, lane m7.8)
