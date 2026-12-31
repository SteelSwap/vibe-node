# Miniprotocols (Node-to-Node)

## Overview
Chain-sync, block-fetch, tx-submission, and keep-alive state machines for inter-node communication.

## Governing Specs
| Spec Source | Key Sections |
|-------------|-------------|
| ouroboros-network miniprotocol specs | See [specs index](../../specs/index.md) |

## Haskell Package Structure
ouroboros-network-protocols (518 functions), ouroboros-network (877 functions). Key namespace: `Ouroboros.Network.Protocol` (399 functions).

## Module Decomposition
- Chain-sync client/server
- Block-fetch client/server
- Tx-submission client/server
- Keep-alive
- Peer sharing

## Contracts

Every N2N component is built against five contract modules (m7.7.0). They copy
the Haskell API records field by field, so a consumer in another subsystem can
code against them before the implementation lands. A test
(`packages/vibe-cardano/tests/network/test_network_contracts.py`) reads the
vendored Haskell sources and fails if a field, constructor or export drifts.

```mermaid
flowchart LR
    subgraph contracts["network contracts (m7.7.0)"]
        B["block<br/>Point, Tip, ChainHash"]
        AF["anchored_fragment<br/>AnchoredFragment"]
        MUX["mux.api<br/>MiniProtocolLimits, ProtocolRunner"]
        BFI["blockfetch.consensus_interface<br/>BlockFetchConsensusInterface"]
        TXM["txsubmission.mempool<br/>TxSubmissionMempoolReader/Writer"]
    end
    AF --> B
    BFI --> AF
    ChainDB["ChainDB / Follower"] --> AF
    ChainDB --> BFI
    Mempool["Mempool (getMempoolReader/Writer)"] -. implements .-> TXM
    Consensus["mkBlockFetchConsensusInterface"] -. implements .-> BFI
    N2C["N2C protocols"] --> MUX
    N2C --> B
```

| Contract | Haskell | Implemented by |
|---|---|---|
| `network/block.py` | `Ouroboros.Network.Block` | value types here; codecs m7.7.1 |
| `network/anchored_fragment.py` | `Ouroboros.Network.AnchoredFragment` / `AnchoredSeq` | m7.7.1 |
| `network/mux/api.py` | `Network.Mux.Types`, `Network.Mux`, `Protocol.Limits`, `Driver.Limits` | m7.7.2 (mux), m7.7.3 (driver) |
| `network/blockfetch/consensus_interface.py` | `Ouroboros.Network.BlockFetch.ConsensusInterface` | consensus side; read by the fetch logic (m7.7.12a), on the live node since m7.7.12c |
| `network/txsubmission/mempool.py` | `TxSubmission.Mempool.Reader`, `TxSubmissionMempoolWriter` | mempool (m7.8.7) |

`Tip` keeps the wire layout of `encodeTip` (`[point, blockNo]`, with Haskell's
`TipGenesis` as `Tip(ORIGIN, 0)`); `Point` is Haskell's `BlockPoint` and
`ORIGIN` its `GenesisPoint`. The codecs for block-fetch and tx-submission live
in `network/blockfetch/codec.py` and `network/txsubmission/codec.py`.

## Driver limits (m7.7.3)

Every N2N mini-protocol runs under per-state byte and time limits, as consensus
runs them with `runPeerWithLimits` and its pipelined and `Rnd` variants
(ouroboros-consensus `Network/NodeToNode.hs:835-971`). A peer that grows a
message past its state's byte limit, or stays silent past its time limit, is
disconnected with `ExceededSizeLimit` or `ExceededTimeLimit`. Malformed CBOR, and
any token the state's Haskell decoder rejects (a wrong key, a wrong field type),
is a `DecoderFailure` as soon as that token arrives, as `cborg`'s incremental
decoder fails it: the codecs' prefix checks follow the `case (key, len, stok)` of
each `Codec.hs`. Any of these failures ends the whole connection, not just the
mini-protocol, as Haskell's mux does (network-mux `Network/Mux.hs:614-621`), and
the outbound connector (`StaticPeerConnector`, since m7.7.12c) redials after its delay. The driver itself (framing, prefix checks,
accounting, pipelining and teardown) is described in
[Protocols](../../node-reference/core/protocols.md).

```mermaid
sequenceDiagram
    participant P as peer
    participant R as ChannelReader
    participant C as prefix check (Codec.hs decode)
    participant M as connection
    P->>R: 82 05 (then silence)
    R->>C: head: array, length 2
    R->>C: head: uint 5
    C-->>R: fail: unexpected key (5, 2)
    R-->>M: DecoderFailure (state token)
    M->>M: failure event: tear down bearer, mux, every mini-protocol
```

| Protocol | State token | Byte limit | Time limit | Haskell |
|---|---|---|---|---|
| chain-sync | `StIdle` | 65535 | idle timeout (3373 s; none if configured 0) | ChainSync/Codec.hs:39-51, TimeLimits.hs:43-87 |
| | `StIntersect` | 65535 | 10 s | |
| | `StNext StCanAwait` | 65535 | 10 s | |
| | `StNext StMustReply` | 65535 | untrusted: uniform 601-911 s; trusted: none | |
| block-fetch | `BFIdle` | 65535 | none | BlockFetch/Codec.hs:34-68 |
| | `BFBusy` | 65535 | 60 s | |
| | `BFStreaming` | 2500000 | 60 s | |
| tx-submission | `StInit` | 65535 | none | TxSubmission2/Codec.hs:46-88 |
| | `StIdle` | 65535 | none | |
| | `StTxIds StBlocking` | 2500000 | none | |
| | `StTxIds StNonBlocking` | 2500000 | 10 s | |
| | `StTxs` | 2500000 | 10 s | |

Messages of the 65535-byte states that cannot grow (block-fetch `BFBusy`'s
`[2]` and `[3]`, tx-submission `StInit`'s `[6]`) can never reach the size limit:
anything longer fails to decode first, in Haskell and in vibe.

The tx-submission encoders write the lists of `MsgReplyTxIds`, `MsgRequestTxs`
and `MsgReplyTxs` with indefinite length, as Haskell's `encodeTxSubmission2` does
(`TxSubmission2/Codec.hs:329-356`). They used to write definite-length lists,
which Haskell's `decodeListLenIndef` rejects.

Keep-alive and peer sharing have their own tables (m7.7.5a, below) and, since
m7.7.5b, run on this driver too; peer sharing is framed by decoder (below).
Node-to-client protocols
run without limits, as Haskell runs them with `runPeer`
(ouroboros-consensus `Network/NodeToClient.hs:448-487`).

The chain-sync server always treats its peer as untrusted (`IsNotTrustable`,
NodeToNode.hs:875-880). The client takes its time limits from its caller
(m7.7.8b): `chain_sync_client(..., time_limits=...)` is handed
`chainSyncTimeouts peerTrustable` by the initiator app (NodeToNode.hs:840), where
`chainSyncTimeouts` is the `mkApps` argument (NodeToNode.hs:785-787) and the
node's is `timeLimitsChainSync llrnChainSyncIdleTimeout` (ouroboros-consensus
`Ouroboros/Consensus/Node.hs:700`). Since m7.7.12c `StaticPeerConnector` sets
`PeerTrustable` from the topology: a peer in a local-root group marked trustable is `IsTrustable` (Haskell's `isPeerTrustable`), every other peer `IsNotTrustable`. The tables are checked against the vendored Haskell sources line by line in
`packages/vibe-cardano/tests/network/test_n2n_driver_limits.py`, which also ports
the five chain-sync time-limit properties of
`Cardano.Network.Protocol.ChainSync.Codec.TimeLimits.Test`.

## The protocol set of a connection (M7.7.4a, VNODE-671)

`network/node_to_node.py` ports `Cardano.Network.NodeToNode` (cardano-diffusion,
ouroboros-network f4bf3dd0): `MiniProtocolParameters` with Haskell's defaults,
`nodeToNodeProtocols`, and every `*ProtocolLimits` budget with `framedSize` and
`ingressLimitWithMargin`. `register_node_to_node_protocols` puts the set on a
connection's mux the way `mkMiniProtocolInfo` does (framework `Mux.hs:288-327`).
Both N2N entry points use it: `run_n2n_server` (inbound) and
`StaticPeerConnector`'s connect (outbound, `node/static_peers.py`, since m7.7.12c; the legacy `PeerManager._connect_peer` before it).

```mermaid
sequenceDiagram
    participant R as remote node
    participant M as vibe mux
    participant T as node_to_node
    Note over M: the handshake runs on the bearer first (M7.7.4b)
    R->>M: MsgProposeVersions
    M->>R: MsgAcceptVersion (agreed version data)
    M->>T: node_to_node_protocols(agreed peerSharing, perasSupport)
    T->>M: register each protocol and direction with its budget
    Note over M: 2, 3, 4, 8 (+ 10 only if PeerSharingEnabled)
    R->>M: SDU for an unregistered number
    M-->>R: UnknownMiniProtocol, connection torn down
```

The table is checked value by value against Haskell's own unit tests
(`cardano-diffusion/tests/sim/Test/Cardano/Network/NodeToNode.hs`) in
`packages/vibe-cardano/tests/network/test_node_to_node_limits.py`:

| Protocol | Num | Initiator budget (bytes) | Responder budget (bytes) | Responder start |
|---|---|---|---|---|
| chain-sync | 2 | 464,640 | 72,141 | on demand |
| block-fetch | 3 | 23,083,962 | 78,586 | on demand |
| tx-submission | 4 | 101,926 | 722,084 | on demand |
| keep-alive | 8 | 1,416 | 1,416 | on demand (any) |
| peer sharing | 10, only when agreed | 5,760 | 1,584 | on demand |
| Peras cert / vote | 16 / 17, only when `PerasSupported` | 220,451 / 57,035 | same | on demand |

What changes on the wire:

- The protocols are registered after the handshake, from what it agreed. An SDU on
  protocol 10 when peer sharing was not agreed is now `UnknownMiniProtocol`, and on an
  initiator-only connection the inbound side registers only responder directions, so a
  responder-direction SDU from the peer is `InitiatorOnly`. Both used to be queued.
- Each direction has its own `maximumIngressQueue`, so a flood past the budget is
  `IngressQueueOverRun` and tears the connection down, as in Haskell. The keep-alive
  flood of the adversarial harness now fails the mux, like a Haskell node's.
- The outbound chain-sync client pipelines at most `chainSyncPipeliningHighMark` (300)
  requests, the depth the chain-sync initiator budget is sized for. It used to scale
  with the number of peers (250 per peer).
- One deviation until m7.7.12c: the outbound block-fetch initiator queue stayed unlimited,
  because the legacy fetch client had no in-flight byte watermark (gap entry "the
  block-fetch client ran without Haskell's initiator budget", closed). Since the cutover
  the fetch decision bounds the bytes in flight and the initiator has its budget.

Two interim repairs of the live sync rode on the same branch, in the legacy
`node/peer_manager.py`. Both are gone with it since the m7.7.12c cutover, where the
ported block-fetch client and the M7.7.10 fetch decision do what Haskell does:

- **LIVE-1.** A `MsgNoBlocks` used to leave the range in flight for that peer with
  nothing on the wire, and the tip froze. The interim `_RangeTracker.on_no_blocks`
  put it back on a shared range queue. Now the ported client runs
  `rejected_fetch_batch` (Haskell's `rejectedFetchBatch`,
  `BlockFetch/ClientState.hs:658-694`), and the decision may ask any peer whose
  candidate has the blocks for them again.
- **LIVE-10.** A block is decoded on the connection that fetched it, as Haskell's
  codec decodes `MsgBlock` in `BFStreaming` (the interim did it in
  `_DecodingBlockSink`; now `BlockFetchClientCodec` does). A block that does not
  decode is a `DecoderFailure` of that peer: it fails the connection, and the
  fetch-client registry drops the peer's in-flight blocks, so the decision fetches
  them from another peer.

## The handshake on the bearer (M7.7.4b, VNODE-691)

Both N2N entry points now run the handshake the way the Haskell connection
handler does (ouroboros-network f4bf3dd0, framework `ConnectionHandler.hs`):
straight on the socket bearer, before any mux exists, on the M7.8.1 handshake
framework that the N2C listener already uses. The mux is built only after an
agreed version, from the negotiated protocol set, so mini-protocol 0 is not in
it.

```mermaid
sequenceDiagram
    participant C as initiator
    participant B as bearer (no mux yet)
    participant S as responder
    C->>B: MsgProposeVersions {14, 15[, 16]} (one SDU on 0)
    B->>S: SDU payloads until the proposal decodes (10 s limit)
    alt agreed, query = False
        S->>C: MsgAcceptVersion v agreed
        Note over C,S: both build the mux from node_to_node_protocols(agreed)
        C->>S: SDU on 0 again
        S-->>C: UnknownMiniProtocol 0, connection torn down
    else agreed, query = True
        S->>C: MsgQueryReply (the responder's own table)
        Note over S: no mux; waits 20 s, then closes
    else magic differs / no common version / bad data
        S->>C: MsgRefuse (Refused / VersionMismatch / HandshakeDecodeError)
        Note over S: closes
    end
```

| vibe module | Haskell |
|---|---|
| `network/handshake/node_to_node_version.py` | `Cardano.Network.NodeToNode.Version`: `NodeToNodeV_14`/`_15`/`_16`, `nodeToNodeVersionCodec`, the 4- and 5-field `nodeToNodeCodecCBORTerm`, `acceptableVersion`, `queryVersion`, `isValidNtnVersionDataForVersion`, `getLocalPerasSupport`; `DiffusionMode`, `PerasSupport`, the `PeerSharing` semigroup |
| `network/handshake/node_to_node_versions.py` | `supportedNodeToNodeVersions` (14, 15, 16), `latestReleasedNodeVersion` (15), `limitToLatestReleasedVersion`, `stdVersionDataNTN`, `daApplicationInitiatorResponderMode` (`Ouroboros.Consensus.Cardano.Node`, `Ouroboros.Consensus.Node`) |
| `network/handshake/server.py` `run_n2n_handshake_server` | `runHandshakeServer` with `daNtnHandshakeArguments` (`cardano-diffusion/lib/Cardano/Network/Diffusion.hs:82-91`) |
| `network/handshake/client.py` | `handshakeClientPeer` (`Handshake/Client.hs:118-172`) and `runHandshakeClient` (`Protocol/Handshake.hs:158-176`) |

What changed on the wire:

- **V16 decodes.** A proposal with a 5-field V16 entry, as `cardano-cli ping`
  and a Haskell node with in-development versions send, decodes. The node still
  offers V14 and V15 only, as an 11.2.4 node does without in-development
  versions (gap entry "V16, TxSubmission inbound V2, Peras object diffusion and
  Leios are not offered").
- **Version queries.** A proposal whose agreed data have `query` set gets
  `MsgQueryReply` with the node's own table. The node then runs no mux, waits
  20 s and closes. It used to answer `MsgAcceptVersion` and start the mux.
- **Refusals carry Haskell's text.** A magic mismatch is
  `Refused v "version data mismatch: <show local> /= <show remote>"`. It used to
  be a `VersionMismatch` listing the local versions. A version-data entry that
  does not decode is `HandshakeDecodeError v "<Haskell's message>"`. A proposal
  that does not decode at all gets no reply.
- **Limits.** The proposal may arrive in several SDUs. More than 5,760 bytes,
  or no complete message within 10 s, closes the connection with no reply.
- **No handshake channel after the handshake.** An SDU on mini-protocol 0 after the accept
  is `UnknownMiniProtocol`, as in Haskell (`handshake-after-handshake` in
  `tests/conformance/network_oracle/mux_peer.py`).
- **Outbound.** The client applies `acceptableVersion` again to the accepted
  data, so an accept for a version it did not propose is `NotRecognisedVersion`,
  and an accept with another magic is `InvalidServerSelection`. A query reply
  ends the connection too.

The tests are `packages/vibe-cardano/tests/network/n2n/test_n2n_handshake_golden.py`
(every branch of the ported functions, and Haskell's three `Version` properties
from `cardano-diffusion/api/tests/Test/Cardano/Network/NodeToNode/Version.hs`)
and `test_n2n_handshake_on_bearer.py` (both entry points over a socket). The
CDDL lane checks the encoders and decoders against `handshake-node-to-node-v14.cddl`,
`node-to-node-version-data-v14.cddl` and `-v16.cddl`.

`cardano-cli` 11.2.4 `ping` was run against vibe's listener, and its exchanges
are frozen in `tests/conformance/vectors/network/n2n_ping.json` by
`tests/conformance/network_oracle/capture_n2n_ping.py`. The proposals in that file are Haskell-written bytes,
a 5-field V16 entry included. The printed tables and errors show that Haskell
decodes vibe's query reply, accept and refusal. `tests/conformance/test_n2n_ping_vectors.py`
checks the file. What a Haskell server answers to the same and to malformed
proposals is the devnet capture `capture_n2n_handshake.py`, frozen as
`tests/conformance/vectors/network/n2n_handshake.json` (31 proposals, a live
cardano-node 11.2.4, 2026-12-25). `tests/conformance/test_n2n_handshake_vectors.py`
compares vibe's pure N2N server with it byte for byte, and every proposal
matches: wrong magic, V16-only, malformed version data, the size limit and the
10 s time limit included. On the same devnet run (`infra/devnet/scripts/n2n_both_ways.sh`)
a keyless vibe-node dialled both Haskell nodes and was dialled by both, and both
directions agreed V15 with no handshake error on either side over the hour.

Not in this part, and still on VNODE-460 at the time: the port of `mkApps` (`n2n_apps.py`)
and the per-connection runner. Both came with M7.7.12 (m7.7.12b and m7.7.12d) and run in
the node since m7.7.12c.

## Responders start on demand (M7.7.4c, VNODE-460)

A Haskell node does not start a connection's responders when the connection
comes up. The inbound governor puts each one in its on-demand state, and the
mux's monitor forks the responder thread only when the peer's first SDU for
that protocol is queued. Keep-alive, which is `StartOnDemandAny`, also starts
when any `StartOnDemand` responder of the connection starts. The thread is what
runs `runPeerWithLimits`, so an idle responder runs no time limit, and what
opens the chain-sync follower, so an idle connection holds none.

vibe used to start every responder at once. On the M7.7.4b devnet run each
Haskell node kept its own connection to vibe for chain-sync and ran no
chain-sync client on vibe's outbound connections, so after 3373 s vibe's
chain-sync responder hit `ExceededTimeLimit (StIdle)`, closed the connection
and redialled. Every responder now starts through the mux:

| vibe | Haskell (ouroboros-network f4bf3dd0 unless noted) |
|---|---|
| `MiniProtocolChannel.start` (`vibe/core/multiplexer/mux.py`) | `runMiniProtocolSTM` (`network-mux/src/Network/Mux.hs:930-990`): `StatusIdle` required, else `ProtocolAlreadyRunning` |
| its `StartOnDemand` wait, then `OnDemandStart.start_all` | the monitor's `checkNonEmptyQueue` wait and `EventStartOnDemand` (`Mux.hs:581-606, 747-765`) |
| its `StartOnDemandAny` wait | `EventStartOnDemandAny` (`Mux.hs:767-770`) |
| `OnDemandStart` | `MonitorCtx`'s `mcOnDemandAnyProtocols` (`Mux.hs:472-482`) |
| `ProtocolAlreadyRunning` (`vibe/core/multiplexer/errors.py`) | `RuntimeError` `ProtocolAlreadyRunning` (`network-mux/src/Network/Mux/Types.hs:540-543`) |
| `launch_responder_bundle`'s `_restarting` (`node/miniprotocol_bundle.py`) | the inbound governor's start and restart through `runResponder` (`framework/lib/Ouroboros/Network/InboundGovernor.hs:338-370, 433-475, 793-827`) |
| the chain-sync follower opened inside the run | `aChainSyncServer`'s `bracketWithPrivateRegistry` (ouroboros-consensus 88ae3dbc, `Ouroboros/Consensus/Network/NodeToNode.hs:858-880`) |
| `run_keep_alive_server`, StClient limited from the first wait | `aKeepAliveServer` under `runPeerWithLimits ... timeLimitsKeepAlive` (consensus `NodeToNode.hs:1113-1127`) |

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> START_ON_DEMAND: start(), StartOnDemand
    IDLE --> START_ON_DEMAND_ANY: start(), StartOnDemandAny
    START_ON_DEMAND --> RUNNING: own SDU queued (EventStartOnDemand)
    START_ON_DEMAND_ANY --> RUNNING: own SDU queued (EventStartOnDemandAny)
    START_ON_DEMAND_ANY --> RUNNING: a StartOnDemand responder starts
    RUNNING --> IDLE: clean end (mark_idle), started on demand again
    START_ON_DEMAND --> KILLED: connection closed (MuxClosedError)
    START_ON_DEMAND_ANY --> KILLED: connection closed (MuxClosedError)
    RUNNING --> KILLED: failure or close
```

Tests: `packages/vibe-core/tests/multiplexer/test_on_demand_start.py`,
including a port of `prop_mux_start` (`network-mux/test/Test/Mux.hs:1762-1810,
2040-2068`), and `packages/vibe-cardano/tests/node/test_responder_on_demand.py`.
Still open: the initiators' `StartEagerly` (M7.7.3, VNODE-452). Devnet verification is pending:
a 70-minute `n2n_both_ways.sh` run with two Haskell 11.2.4 nodes, with no
`ExceededTimeLimit` and no redial on vibe's outbound connections.

## Responder runs are jobs of the mux, with push-back (M7.7.4d, VNODE-460)

Haskell's inbound governor runs a responder with `runResponder`
(`InboundGovernor.hs:793-827`), which is `runMiniProtocol` on the connection's
mux; the mux's monitor forks the run, `miniProtocolJob` (network-mux
`Network/Mux.hs:321-396`), into the job pool the mux holds for its whole life
(`withJobPool`, :280-290). The run returns `runPeerWithLimits`'s result and the
bytes its driver read past the last message, `(a, Maybe trailing)`. Since
M7.7.4d `launch_responder_bundle` does the same through
`MiniProtocolChannel.run_mini_protocol`, and each N2N server returns
`ProtocolRunner.trailing`:

```mermaid
sequenceDiagram
    participant P as peer
    participant D as demuxer
    participant J as mux job (run_mini_protocol)
    participant R as restart loop (_restarting)
    P->>D: one SDU: 82 02 | 00
    D->>J: queued; the on-demand start runs the job
    J->>J: peer sharing reads MsgDone (82 02); trailing = 00
    J->>D: clean end: StatusIdle, push 00 back to the ingress queue
    J-->>R: completion: Right ()
    R->>J: run_mini_protocol again (Right () restarts)
    J->>J: starts at once on 00: DecoderFailure
    J-->>D: MiniProtocolException: the mux fails, the connection closes
```

A run that throws fails the mux (`MiniProtocolException`, Mux.hs:614-621), so
the connection ends even if nothing else watches the run; when the mux stops or
fails, the runs still going are cancelled, oldest first and each waited for,
before any channel closes (`closeJobPool`), and their completions answer
`MuxShutdown`. A `StartEagerly` direction that ends with bytes left is
`UnexpectedIngress` (Mux.hs:374-380); no N2N direction is registered
`StartEagerly` yet (the initiators' start mode is M7.7.3). The N2C responders
run the same way (`_n2c_responder`, M7.8.1's push-back row): they now start on
demand, as their `StartOnDemand` registrations say
(`cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:147-189`), and
`81 03 ff ff` on local tx-submission closes the connection, as on a Haskell
node. Tests:
`packages/vibe-core/tests/multiplexer/test_mini_protocol_job.py` and
`packages/vibe-cardano/tests/node/test_responder_push_back.py`.

## Keep-alive and peer sharing (M7.7.5a, VNODE-653; M7.7.5b)

Each protocol is one type-and-codec module plus a runners module, so the
import paths stay as they were:

| vibe module | Haskell |
|---|---|
| `network/keepalive.py` | `Protocol.KeepAlive.Type`, `Protocol.KeepAlive.Codec` (`codecKeepAlive_v2`, `byteLimitsKeepAlive`, `timeLimitsKeepAlive`) |
| `network/keepalive_protocol.py` | `Protocol.KeepAlive.Client` (`keepAliveClientPeer`), `Network.KeepAlive` (`keepAliveClient`, `keepAliveServer`) |
| `network/peersharing.py` | `Protocol.PeerSharing.Type`, `Protocol.PeerSharing.Codec` (`codecPeerSharing`, limits), `PeerSelection.PeerSharing.Codec` (`encodeRemoteAddress`, `decodeRemoteAddress`) |
| `network/peersharing_protocol.py` | `Network.PeerSharing` (`peerSharingClient`, `peerSharingServer`, `PeerSharingProtocolViolation`) |
| `network/peer_gsv.py` | `Network.DeltaQ` (`GSV`, `PeerGSV`, `defaultGSV`, `fromSample`, `gsvRequestResponseDuration`), `Network.KeepAlive.Registry` (`dqRegistry` half) |

What the build changed:

- **Bytes.** Both codecs write and read cborg tokens (`binary.Encoder`,
  `binary.CborReader`), not `cbor2` objects. An IPv4 peer is the
  `HostAddress` word as the Haskell node holds it: 127.0.0.1 goes on the wire
  as `0x0100007f`. A non-empty peer list is indefinite-length (`encodeListWith`),
  the empty one `80`. The decoders follow Haskell case by case: keep-alive
  checks the list length and reads the cookie with `decodeWord16`, peer sharing
  ignores the declared lengths. So a bignum cookie, an indefinite address
  list or a port above 65535 now fail, as they do in Haskell. The encoder takes IP
  literals only: the old `inet_aton` path also accepted forms such as `127.1`.
  The server leaves out a peer that is not an IP literal, such as a topology
  hostname, so a hostname can no longer stop the responder (NET-16).
- **Limits.** `KEEP_ALIVE_TIME_LIMITS` (StClient 97 s, StServer 60 s),
  `KEEP_ALIVE_BYTE_LIMITS` (65535), `PEER_SHARING_TIME_LIMITS` (StIdle
  forever, StBusy 60 s) and `PEER_SHARING_BYTE_LIMITS` (5752) satisfy the
  `mux.api` `ProtocolTimeLimits`/`ProtocolSizeLimits` protocols. Since
  M7.7.5b the four runners pass them to the m7.7.3 driver, as
  `aKeepAliveClient`, `aKeepAliveServer`, `aPeerSharingClient` and
  `aPeerSharingServer` pass them to `runPeerWithLimits` (ouroboros-consensus
  `Network/NodeToNode.hs:1086-1169`): a silent peer is `ExceededTimeLimit`, a
  peer-sharing reply over 5752 bytes `ExceededSizeLimit`, and a wrong token a
  `DecoderFailure` as soon as it arrives (`keep_alive_prefix_check`,
  `peer_sharing_prefix_check`). The private receive-with-timeout helpers are
  gone. The keep-alive server's run starts on demand: Haskell
  starts the responder `StartOnDemandAny` (cardano-diffusion
  `NodeToNode.hs:318-321`), so its thread and `runPeerWithLimits` timer exist
  only once ingress data arrives for it or for another on-demand responder
  (network-mux `Mux.hs:592-605, 750-770`), and the inbound governor restarts it
  the same way after `MsgDone`. Since M7.7.4c the mux does that start
  (`MiniProtocolChannel.start`, see
  [responders start on demand](#responders-start-on-demand-m774c-vnode-460)), and
  StClient limits the server's first wait too; M7.7.5a's unlimited first wait,
  which stood in for it, is gone. A
  timeout fails the whole connection, as any mini-protocol failure does
  (`run_miniprotocol`, m7.7.3; network-mux `Mux.hs:607-621`).
- **Client.** The keep-alive interval defaults to Haskell's 10 s and the pong
  wait to 60 s. The first ping goes out even when the stop event is already
  set, as `keepAliveClient` opens with `SendMsgKeepAlive` and reads
  `Terminate` only after a pong (`KeepAlive.hs:55-59, 94-103`). A peer-sharing reply with more peers than requested is
  `PeerSharingProtocolViolation`, where it used to be truncated silently.
- **PeerGSV.** Each keep-alive round trip can feed the `dqRegistry` of a
  `KeepAliveRegistry` (`dq_registry=`, `gsv_peer=`; `keepalive_registry.add_sample`,
  `KeepAlive.hs:111-133`). The arithmetic is Haskell's `Pico` arithmetic in
  whole picoseconds, with the 1000 s EWMA. The registry and its bracket are
  m7.7.12a (below); nothing in the node passes one yet.

```mermaid
sequenceDiagram
    participant C as keep-alive client
    participant S as keep-alive server
    participant R as KeepAliveRegistry (dqRegistry)
    C->>S: MsgKeepAlive cookie (StClient to StServer)
    Note over C: waits at most 60 s (StServer)
    S->>C: MsgKeepAliveResponse cookie
    C->>R: add_sample(start, end): G = rtt / 2, EWMA over 1000 s
    Note over C: sleeps 10 s (KeepAliveInterval)
    Note over S: no timer before the first ping (StartOnDemandAny), then at most 97 s for the next (StClient)
    C->>S: MsgDone on stop
```

### Decoder framing for peer sharing (M7.7.5b)

Haskell's driver ends a message where the codec's decoder returns, and keeps
the bytes after it for the next message (`DecodeDone x trailing`,
`Driver/Limits.hs:325-328`). For most codecs that is the end of a CBOR item,
because their decoders check the declared array length. `codecPeerSharing`
does not (`_ <- decodeListLen`, `PeerSharing/Codec.hs:62-63`), so `81 00 05` is
`MsgShareRequest 5`, `80 02` is `MsgDone`, and in `83 00 05 81 02` the request
ends after three bytes and `81 02` is the next message. `PeerSharingCodec`
sets `frames_by_decoder`, and the driver then frames it with `CborHeadStream`:
heads with no item structure, each sent once to the prefix check, the message
ending at the check's last head. Keep-alive and every other protocol keep item
framing, which is the same thing for a decoder that checks its lengths.

The check holds every list length to cborg's `Int` bound, as the full decoder
does (M7.7.5d, NET-16): cborg reads a length into an `Int`, so a `9b` head above
2^63-1 is `DeserialiseFailure "expected list len"` at the head (the 11.2.4
oracle row `list-len-too-big`). Because the check decides where a message ends,
a bare `9b 80 00 00 00 00 00 00 00` in `StIdle`, or a peer list or address of
that length in `StBusy`, is a `DecoderFailure` as soon as it arrives instead of
a wait for the rest of a message Haskell has already refused.

```mermaid
flowchart LR
    A["chunk from the mux"] --> B["CborHeadStream:<br/>next head"]
    B --> C{"prefix_check<br/>(decodeMsg head by head)"}
    C -- "rejects" --> DF["DecoderFailure"]
    C -- "wants more" --> B
    C -- "returns" --> E["message ends past this head"]
    E --> F["codec.decode(message bytes)"]
    E --> G["trailing bytes stay buffered:<br/>start of the next message"]
```

Trailing bytes left when a run ends (`82 02 00`) are pushed back to the mux
ingress queue since M7.7.4d (`pushBackIngressQueue`, network-mux
`Network/Mux.hs:392`), so the restarted responder fails on `00`, as Haskell's
does; see [responder runs are jobs of the mux](#responder-runs-are-jobs-of-the-mux-with-push-back-m774d-vnode-460). The live oracle for these
inputs is the `--raw-request-hex` option of
`infra/ledger-oracle/scripts/n2n_peer_sharing_capture.py`, checked by
`tests/conformance/test_n2n_peer_sharing_devnet_vectors.py` once a devnet run
captures it.

The gap entries "peer-sharing IPv4 addresses were byte-reversed" and
"peer-sharing decoders and leftover bytes" in
[the networking gaps](../../specs/gaps/networking.md) record what is fixed and
what is still open.

## The peer-sharing server: what is shared (M7.7.5f)

A Haskell node answers a peer-sharing request from one node-wide set, and only
with peers it is sure of. Before M7.7.5f vibe got both halves wrong: a
connection the remote opened (inbound) had no peer source at all and answered
`[]`, and a connection vibe opened (outbound) shared every peer it was
connected to, including local roots configured `advertise: false` and
bootstrap peers. Both differences can be seen on the wire.

### What Haskell shares

`peerSharingServer` answers each `MsgShareRequest amount` with
`computePeerSharingPeers` (`Ouroboros.Network.PeerSharing`, ouroboros-network
f4bf3dd0 `lib/Ouroboros/Network/PeerSharing.hs:135-237`). That reads the
governor's public state, `availableToShare`, which is
`getPeerSharingResponsePeers` of the governor's `KnownPeers`
(`PeerSelection/State/KnownPeers.hs:580-592`). An address is in the set only
when all three hold:

- it is known with advertise `DoAdvertisePeer`;
- the node connected to it successfully at least once;
- its fail count is 0.

The reply is the first `min 10 amount` of that set, ordered by a salted hash.
The salt changes lazily: the first request at or after the re-salt time draws
a new one and sets the next re-salt 823 s later
(`ps_POLICY_PEER_SHARE_STICKY_TIME`). There is one `PeerSharingAPI` per node
kernel, so every connection, inbound or outbound, gets the same answer.

Where the three fields come from:

| Haskell event | effect on the share set | vibe's stand-in |
|---|---|---|
| local roots (`localRoots` monitor) | the groups as `LocalRootPeers.fromGroups` keeps them (a peer in two groups belongs to the first; a group whose valency comes out 0 is dropped), inserted with their `advertise` flag, which overrides; they leave the public roots and bootstrap peers | `StaticPeerConnector._report_roots` at start, and at a domain root's first connect (`PeerManager` until M7.7.12c) |
| public roots, bootstrap peers (`jobReqPublicRootPeers`) | the local roots left out, so a local root keeps its own flag; public roots with their flag; bootstrap peers `DoNotAdvertisePeer`, also when they are listed as public roots | the same |
| cold to warm success (`jobPromoteColdPeer`) | successful connection; the fail count is **not** reset | `_report_connection_success` after the handshake |
| cold to warm failure | fail count +1 | `_report_connection_failure`, before the handshake completed |
| asynchronous demotion to cold (`Monitor.connections`) | fail count +1 | `_report_connection_failure`, after it completed (any drop vibe did not ask for), with the connection's re-promote delay |
| warm to hot success (`jobPromoteWarmPeer`) | the fail count clears 120 s later | at connect: vibe starts the hot protocols at once |
| `setCurrentTime` at each governor iteration | applies due clears | the governor loop |
| mature inbound duplex peers (`KnownPeers.belowTarget`) | inserted shareable at once: `DoAdvertisePeer`, successful | the inbound server registers duplex connections; the loop inserts them after 15 min |

So a peer that fails once is not shared again until it has stayed connected
for 120 s, and a known peer that has never been connected to, such as a ledger
peer or a peer learned by peer sharing, is never shared.

### The node-wide state in vibe

```mermaid
flowchart LR
    subgraph receive["receive thread"]
        PM[StaticPeerConnector<br/>outbound connections]
        OB[outbound peer-sharing servers]
    end
    subgraph serve["serve thread"]
        IS[run_n2n_server<br/>inbound connections]
        IB[inbound peer-sharing servers]
    end
    subgraph gov["Peer selection governor thread"]
        G[PeerSelectionGovernor<br/>KnownPeers]
    end
    IDP[(InboundDuplexPeersVar)]
    PUB[(public state TVar<br/>availableToShare)]
    API[PeerSharingAPI<br/>salt, re-salt time]
    PM -- "roots, connect, failure" --> G
    IS -- "register / unregister duplex" --> IDP
    IDP -- "read each iteration" --> G
    G -- "toPublicState, each iteration" --> PUB
    PUB --> API
    API --> OB
    API --> IB
```

- `network/peer_selection/state/known_peers.py` ports `KnownPeers`:
  `KnownPeerInfo`, the two priority queues (`next_connect_times`,
  `clear_fail_count_times`), `insert` with `alterKnownPeerInfo`'s "pick first
  known value" rule, `alter`, `delete`, `set_current_time`,
  `report_failures` (which reads the count *before* the failure, so a
  forgettable peer is forgotten on its sixth failure), the flags and the two
  peer-sharing filters. Every function is pure, as in Haskell.
- `network/peer_selection/governor/governor.py` is the loop, reduced to the
  known peers: each iteration publishes `toPublicState`, applies
  `setCurrentTime`, then takes one decision (a completion queued by the peer
  manager, the inbound-peer branch, or a wakeup). It runs on its own thread,
  "Peer selection governor", as Haskell's does.
- `network/inbound_governor_state.py` holds the inbound governor's fresh and
  mature duplex peers, written by the inbound server's connections.
- `network/peersharing_protocol.py` has `PeerSharingAPI`,
  `new_peer_sharing_api` and `compute_peer_sharing_peers`, and the server now
  takes the API, as `peerSharingServer` does.
- `node/run.py` creates all of it once (`new_node_peer_selection`) and gives the
  same objects to the receive thread's `StaticPeerConnector` and the serve thread's
  `run_n2n_server`. `node/peer_registry.py`, the per-connection stand-in, is
  deleted.

The tests are `tests/network/peer_selection/test_known_peers.py` (every
transition and the invariant), `test_governor_share_set.py` (when a peer
enters and leaves the share set, the one-iteration publication lag, inbound
peers) and `test_peer_sharing_api.py` (the cap, the empty case, the sticky
salt and the first-request quirk), plus
`tests/node/test_peer_sharing_node_wide.py`, where an inbound and an outbound
connection ask the node and get the same answer.

Where vibe's interim peer manager has no Haskell event, the gap entries in
[the networking gaps](../../specs/gaps/networking.md) say what it does instead:
"the known peers are fed by the interim peer manager's connection events",
"the peer-selection governor stand-in wakes for the share set", "the inbound
duplex peers mature when read" and "vibe's outbound connections are not bound
to its listening address".

## Tx-submission inbound and codec (M7.7.6a, VNODE-672)

Tx-submission is pull-based: the side with transactions (the outbound,
the protocol's client) only answers, and the inbound (the server) asks.
The inbound keeps a window of txids the peer has announced and it has not
acknowledged. Haskell's outbound side checks every request against that
window and throws at an inbound that breaks the rules
(`TxSubmission/Outbound.hs:112-194`). Any such error tears down the whole
connection, chain-sync and block-fetch included. vibe's old server always
sent `ack = 0` and asked for 10 more txids. So its second request already
broke the window (`ProtocolErrorRequestedTooManyTxids 10 10 10` against a
port of the outbound checks), and any tx load would have cost the
connection to a Haskell peer (findings NET-3, TXSUB-ACK).

| vibe module | Haskell |
|---|---|
| `network/txsubmission/codec.py` | `Protocol.TxSubmission2.Type` and `.Codec`: states, state tokens, messages, `byteLimitsTxSubmission2`, `timeLimitsTxSubmission2`, `codecTxSubmission2` (`encodeTxSubmission2`, `decodeTxSubmission2`) and the prefix check |
| `network/txsubmission/cardano_codec.py` | `cTxSubmission2Codec`: the hard-fork `GenTxId`/`GenTx` `encodeNodeToNode`/`decodeNodeToNode` at `CardanoNodeToNodeVersion2`, over `serialization/gentx.py` since M7.8.7d (the Byron `GenTx` envelope decoded here until M7.4.27) |
| `network/txsubmission/inbound_v1.py` | `TxSubmission.Inbound.V1.txSubmissionInbound` under `txSubmissionServerPeerPipelined` |
| `network/txsubmission/null_mempool.py` | an empty reader and a discarding writer, for tests of the inbound alone |

What the build changed:

- **One codec, Haskell's bytes.** The old `MsgX` dataclasses, the `TsMsgX`
  wrappers and the server-then-client guessing decoder are gone. The codec
  is generic in `txid` and `tx` like `codecTxSubmission2`. It decodes by
  state token, case by case as in `decodeTxSubmission2`. The empty blocking
  reply, a definite list, an indefinite message array and a count that is
  not a `Word16` all fail, and so does every other `(state, len, key)`. A
  message that fails to decode is logged in hex (NET-18).
- **Era-wrapped ids and transactions.** A txid is the hard-fork `GenTxId`
  `[era, hash]` (Byron `[0, [tag, hash]]`) and a transaction is `GenTx`
  `[era, #6.24(tx)]`, through the NS envelope of `serialization/ns.py`. The
  old codec carried bare 32-byte hashes and wrapped a transaction in a byte
  string. Every `GenTxId_*`/`GenTx_*` golden of the consensus suite
  decodes and re-encodes byte for byte, alone and inside the messages. Ids
  compare by hash only, ignoring the era, as `OneEraGenTxId` does.
- **The production `GenTx` (M7.8.7d).** The values are `gentx.GenTx` and
  `gentx.GenTxId`, the types the node's mempool holds: a Shelley-based
  transaction is decoded in full by its era's ledger decoder at
  `eraProtVerLow`. One that does not decode (a 63-byte signature, a
  duplicate map key, trailing bytes in the CBOR-in-CBOR) fails
  `MsgReplyTxs`'s decode, so the inbound ends in `DecoderFailure` and the
  connection closes, as `runPeerWithLimits` and the mux do in Haskell. A
  Byron `GenTx` is decoded as far as its `MempoolPayload` envelope (the
  Byron ledger codecs are M7.4.27) and the mempool rejects it, as Haskell's
  Conway mempool does (`HardForkApplyTxErrWrongEra`). The interim
  `WireGenTx`/`WireGenTxId`, which read only the envelope and the body
  hash, are deleted. `cardano_codec_tx_submission2()` and the mempool
  reader/writer interface keep their names and shapes; only the element
  types changed (see the [mempool page](mempool.md#the-hard-fork-gentx-in-the-mempool-and-n2n-txsubmission-m787d)).
- **Inbound V1.** This is the 11.2.4 default (`TxSubmissionLogicV1`). After
  `MsgInit` the inbound waits `TxSubmissionInitDelay` (60 s, NET-19). It
  then runs `serverIdle`/`handleReply`/`acknowledgeTxIds`/`serverReqTxs`/
  `serverReqTxIds` with `maxUnacknowledgedTxIds = 10`, at most 3 txids and
  2 transactions per request. It blocks only when nothing is outstanding and
  nothing can be requested. Otherwise it pipelines non-blocking requests,
  each carrying the acknowledgements it owes. `ProtocolRunner.try_collect`
  is typed-protocols' `Collect (Just k)`: it collects a reply if one is
  there, and otherwise requests more.
- **No more `mempool.add_tx` of raw bytes.** The responder bundle runs the
  inbound with consensus's reader and writer over the node's mempool
  (`getMempoolReader`/`getMempoolWriter`, M7.8.7c; LTX-MISS-2). Until M7.8.9
  the mempool rejected every transaction; since M7.8.9 it runs over the
  ChainDB's ledger with the block's instances (`NodeToNode.hs:345, 373-374`),
  so a pulled transaction gets the ledger's verdict. The inbound only traces
  rejections, so the connection carries on.

```mermaid
sequenceDiagram
    participant O as outbound (peer, has txs)
    participant I as inbound V1 (vibe)
    O->>I: MsgInit
    Note over I: threadDelay 60 s (TxSubmissionInitDelay)
    I->>O: MsgRequestTxIds blocking ack 0 req 3
    O->>I: MsgReplyTxIds [a, b, c]
    I-->>O: MsgRequestTxs [a, b] (pipelined)
    I-->>O: MsgRequestTxIds non-blocking ack 0 req 3 (pipelined)
    I-->>O: MsgRequestTxs [c] (pipelined)
    I-->>O: MsgRequestTxIds non-blocking ack 0 req 3 (pipelined)
    O->>I: MsgReplyTxs [a, b]
    O->>I: MsgReplyTxIds []
    O->>I: MsgReplyTxs [c]
    O->>I: MsgReplyTxIds []
    Note over I: a, b, c acknowledged, window empty
    I->>O: MsgRequestTxIds blocking ack 3 req 3
```

The tests are `packages/vibe-cardano/tests/network/test_txsubmission.py`
(goldens, the decode table, `encodeTxSubmission2` bytes, the 44- and
84-byte NET-18 shapes), `test_txsubmission_bignum_data.py` (transactions
whose plutus `Data` holds a bignum over indefinite byte chunks, as
plutus-core writes integers above 64 bytes: a preview Babbage block's
transactions, kept in `tests/fixtures/preview/`, and Conway and Dijkstra
ones, each with the 11.2.4 ledger oracle's verdict and TxId) and
`test_txsubmission_inbound.py`. The last runs
the inbound against `network/txsubmission/outbound.py` (the next section)
over a `Mempool.Simple` mempool and Haskell's `prop_txSubmission`
(`AppV1.hs:146-205`), and walks the V1 scenarios above.
The CDDL lanes validate the messages against `tx-submission2.cddl`. The
gaps still open are in
[the N2N mini-protocol gaps](../../specs/gaps/miniprotocols_n2n.md).

## Tx-submission outbound (M7.7.11a, live since M7.7.11b)

The outbound side is the one that offers our mempool's transactions to a
peer. It only answers: the peer's inbound asks for txids, then for the
transactions it wants. M7.7.11a ports Haskell's
`TxSubmission.Outbound.txSubmissionOutbound` and its driver
`TxSubmission2.Client.txSubmissionClientPeer` (ouroboros-network f4bf3dd0 =
2.1.1.0) as a library. M7.7.11b makes it the node's: every outbound
connection runs `aTxSubmission2Client` (`N2NInitiatorApps.a_tx_submission_client`,
`node/n2n_apps.py`) as its fourth initiator thread (Elder, 2026-12-29), hot
beside chain-sync and block-fetch. It runs `tx_submission_outbound` with
`maxUnacknowledgedTxIds = 10` over `node_tx_submission_reader`, Haskell's
`mapTxSubmissionMempoolReader txForgetValidated $ getMempoolReader getMempool`
(`NodeToNode.hs:336-347`) of the M7.8.9 mempool, so the node relays only
transactions its ledger accepted (finding NET-11). The stub loop
`network/txsubmission_protocol.py` is deleted, and the inbound side's
initiator bundle runs no tx-submission client: Haskell runs initiators on an
inbound connection only once its governor promotes the peer, and vibe dials
its peers on connections of its own (gap entry "vibe relays transactions only
on the connections it dials").

The client waits for a blocking `MsgRequestTxIds` in its own thread, in one
STM transaction over the mempool and the connection's hot `ControlMessageVar`
(read in the transaction, so a `Terminate` wakes it at once and it answers
`MsgDone`, as `timeoutWithControlMessage` does). The connection's teardown
cancels it like the other apps.

```mermaid
sequenceDiagram
    participant H as Haskell inbound (peer)
    participant C as aTxSubmission2Client (vibe thread)
    participant M as vibe mempool (M7.8.9)
    C->>H: MsgInit
    H->>C: MsgRequestTxIds blocking ack=0 req=n
    C->>M: wait in STM: txs after lastIdx, or Terminate
    M-->>C: (txid, ticket, size) after a tx is added
    C->>H: MsgReplyTxIds
    H->>C: MsgRequestTxs [txid]
    C->>M: mempoolLookupTx
    C->>H: MsgReplyTxs [GenTx]
    Note over C,H: Terminate on the hot variable: MsgDone after the next blocking request
```

| vibe module | Haskell |
|---|---|
| `network/txsubmission/outbound.py` | `TxSubmission.Outbound.txSubmissionOutbound` (`Outbound.hs:85-255`), `TraceTxSubmissionOutbound`, `TxSubmissionProtocolError` with its `displayException` texts, and `TxSubmission2.Client.txSubmissionClientPeer` (`Client.hs:85-109`) |
| `network/txsubmission/simple_mempool.py` | `TxSubmission.Mempool.Simple` (`MempoolSeq`, `new`, `empty`, `read`, `getReader`), for tests and the vector replay |
| `network/txsubmission/mempool.py` `TxSubmissionMempoolReaderSTM` | vibe-only: `mempoolGetSnapshot` as an STM action inside the caller's transaction (the record keeps it as a coroutine) |

Why it matters for the verdict: every request a Haskell inbound sends is
checked by this code once vibe relays transactions. A request the Haskell
outbound would reject must be rejected here with the same error, and a
valid one must be answered with the same txids and transactions.

- **The window.** The client keeps the unacknowledged `(txid, idx)`
  entries (oldest first), the indices of those the peer already requested,
  and `lastIdx`, the last mempool index it announced. A `MsgRequestTxIds
  blocking ack req` must not acknowledge more than the window holds
  (`ProtocolErrorAckedTooManyTxids`). It must not ask for more than
  `maxUnacked - (window - ack)` (`ProtocolErrorRequestedTooManyTxids`). A
  blocking request must ask for at least one txid
  (`ProtocolErrorRequestedNothing`) and must leave the window empty
  (`ProtocolErrorRequestBlocking`). A non-blocking one must acknowledge or
  ask for something (`ProtocolErrorRequestedNothing`) and must leave an entry
  (`ProtocolErrorRequestNonBlocking`). The checks run in that order, and the
  state changes only after all of them pass.
- **The requested-index rule (2.1.1.0).** A requested txid is served from
  its oldest window entry that was not requested yet. A tx that left the
  mempool and came back is announced again under a new index, so its txid
  can be requested once per entry. A txid twice in one request, or a txid
  all of whose entries were requested, is `ProtocolErrorDuplicateTxIds`. A
  txid not in the window is `ProtocolErrorRequestedUnavailableTx`. An
  acknowledgement frees the indices it drops.
- **Right to left.** Haskell checks a `MsgRequestTxs` with a `foldr`, so
  the last txid is looked at first and the first fault from the right is
  the error. For a window `[x]` the request `[y, x, x]` is
  `ProtocolErrorDuplicateTxIds x`, not `ProtocolErrorRequestedUnavailableTx`.
  The reply keeps the request's order.
- **Removed transactions.** A requested tx that has left the mempool is left
  out of `MsgReplyTxs` (`mapMaybe mempoolLookupTx`), and its index still
  counts as requested.
- **The blocking wait.** A blocking request waits in one STM transaction,
  as `timeoutWithControlMessage`: `Terminate` answers `MsgDone` and wins over
  available transactions. `Continue` and `Quiesce` wait until the mempool
  has a tx after `lastIdx`. vibe runs it with `atomically_off_loop`: one try
  on the event loop, then a waiting `atomically` in a thread of the caller's
  registry, which a cancel ends. vibe's control message is a callable, so a
  `Terminate` set during the wait is seen at the transaction's next re-run
  (the gap entry below).

```mermaid
stateDiagram-v2
    [*] --> Idle: MsgInit, window empty, lastIdx = mempoolZeroIdx
    Idle --> Idle: MsgRequestTxIds non-blocking ack req, drop ack entries, append new txids after lastIdx
    Idle --> Waiting: MsgRequestTxIds blocking ack req, window empty after the ack
    Waiting --> Idle: mempool has txs after lastIdx, append up to req
    Waiting --> Done: control message is Terminate, MsgDone
    Idle --> Idle: MsgRequestTxs txids, mark the served entries requested
    Idle --> Error: a check fails, TxSubmissionProtocolError
    Error --> [*]: the mux takes the connection down
    Done --> [*]
```

The evidence:

- `packages/vibe-cardano/tests/network/test_txsubmission_outbound.py`
  transcribes Haskell's six outbound properties
  (`Test/Ouroboros/Network/TxSubmission/Outbound.hs`), with Hypothesis and
  fixed seeds. They are the window properties, the scripted-inbound
  properties with `reAddAnnounced` over the real codec and runner, and
  `prop_ackOlderEntry`. Unit cases cover every error with its
  `displayException` text, the check order, the right-to-left lookup,
  removed transactions, the wait (woken by a commit, ended by `Terminate`,
  cancelled), the driver, and the node's own mempool reader.
- `tests/conformance/network/test_txsubmission_outbound_vectors.py` replays
  643 cases that Haskell's own `txSubmissionOutbound` answered over
  `Mempool.Simple` in io-sim (`vibe-node/txsubmission-outbound-traces:11.2.4-m7711a`,
  infra/ledger-oracle/README.md "Tx-submission outbound traces"). Every
  answer matches, including the error, its `show` arguments, its text, and
  whether a blocking request waited. A left-to-right lookup fails 2 of the
  hand-written cases and dozens of the random ones.
- `test_txsubmission_inbound.py` now runs the V1 inbound against this port.

## Chain-sync server (M7.7.7b, VNODE-703)

The node-to-node chain-sync server is a port of consensus's
`Ouroboros.Consensus.MiniProtocol.ChainSync.Server` (pin 88ae3dbc), run on
the wire as ouroboros-network's `chainSyncServerPeer` (pin f4bf3dd0), with a
state-directed port of `codecChainSync`:

| vibe | Haskell |
|---|---|
| `network/chainsync_codec.py` `ChainSyncCodec`, `codec_chain_sync_serialised` | `codecChainSync` (`ChainSync/Codec.hs:79-214`), `cChainSyncCodecSerialised` (`NodeToNode.hs:468-475`) |
| `network/chainsync_server.py` `chain_sync_server_for_follower` | `chainSyncServerForFollower` (`ChainSync/Server.hs:99-166`) under `chainSyncServerPeer` (`Server.hs:97-147`) |
| `chain_sync_header_server_follower`, `chain_sync_headers_server` | `chainSyncHeaderServerFollower`, `chainSyncHeadersServer` (`ChainSync/Server.hs:46-75`) |
| `run_chain_sync_headers_server` | `aChainSyncServer` (`NodeToNode.hs:858-883`) |
| `serialised_header_with_point` | `getSerialisedHeaderWithPoint` (`ChainDB/API.hs:773-782`) |
| `storage/chain_db/api.py` `get_current_tip` | `getCurrentTip = anchorToTip . headAnchor <$> getCurrentChain` (`ChainDB/API.hs:528-531`) |

```mermaid
sequenceDiagram
    participant C as client
    participant S as chain_sync_server_for_follower
    participant F as ChainDB follower
    C->>S: MsgFindIntersect points
    S->>F: follower_forward(points)
    F-->>S: first point on the chain, or None
    S->>C: MsgIntersectFound pt tip / MsgIntersectNotFound tip
    C->>S: MsgRequestNext
    S->>F: follower_instruction()
    alt an update is ready
        F-->>S: AddBlock / RollBack
        S->>C: MsgRollForward header tip / MsgRollBackward pt tip
    else at the head
        F-->>S: None
        S->>C: MsgAwaitReply
        S->>F: follower_instruction_blocking()
        F-->>S: AddBlock / RollBack
        S->>C: exactly one MsgRollForward / MsgRollBackward
    end
    C->>S: MsgDone
    S->>F: follower_close() (however the server ends)
```

- **The server only maps.** Every answer comes from the M7.6.5 follower
  (`ChainDB.Impl.Follower`): it starts at genesis (so the first
  `MsgRequestNext` is `MsgRollBackward Origin`), finds intersections in the
  ImmutableDB as well as in the in-memory chain, and never answers a point
  that is not on the chain. That closes NET-9/LIVE-6 for the new server:
  an unknown point gives `MsgIntersectNotFound`, never
  `MsgIntersectFound Origin`. After `MsgAwaitReply` exactly one update is
  sent (NET-M1), and `MsgRollForward` carries the stored
  `SerialisedHeader` (`[era, tag24(raw header)]`, Byron with its context)
  spliced as stored, never a placeholder (NET-M2). The tip is read after the
  follower answers.
- **The codec decodes by state.** `decode stok` is ported case by case:
  definite outer lists only, any width of head, `decodeList` for the points,
  32-byte hashes, and every other `(key, len, state)` fails with Haskell's
  own `fmterr` text (`codecChainSync (ClientHasAgency, SingIdle) unexpected
  key (1, 1)`). The M7.7.3 prefix check runs the same decoder head by head,
  so a bad message fails as its first wrong token arrives. The consensus
  client codec (`ChainSyncClientCodec`) now subclasses this codec.
- **Limits.** `byteLimitsChainSync` and `timeLimitsChainSync idle
  IsNotTrustable` (3373 s idle by default), as `aChainSyncServer` runs it.
- **Chain type.** A parameter. Haskell 11.2.4 serves `TentativeChain` with
  diffusion pipelining on; vibe has no tentative header yet (block-diffusion
  pipelining, [consensus gaps](../../specs/gaps/consensus.md)), so the
  default is `SelectedChain`, which serves the same chain while no
  tentative header is set.
- **Live since M7.6.9d.** `launch_responder_bundle` runs
  `run_chain_sync_headers_server` over the ported ChainDB's follower (step 3 of
  the ChainDB cutover); the legacy `chainsync_protocol.run_chain_sync_server`
  and its lenient codec path are deleted (M7.7.12c).

  Before that, the legacy server kept Haskell's reply guarantees as an interim
  repair (M7.7.7d, NET-M1), deleted with it at M7.7.12c. Every `MsgRequestNext` gets
  exactly one `MsgRollForward` or `MsgRollBackward`, at once or after exactly
  one `MsgAwaitReply` (`Server.hs:126-155`). A roll-forward carries the
  block's stored header; a fragment entry without one is read from the
  VolatileDB, then the ImmutableDB (`ChainDB._stored_wrapped_header`,
  `Query.hs:558-626`), and a block in neither raises `ChainDbMissingBlock`
  before the follower moves. On a fork switch only followers on the orphaned
  suffix go back to the intersection (`switchFork`, `Follower.hs:540-564`),
  and the fragment write and the follower update happen under one lock
  (`ChainDB._follower_view_lock`, standing in for `switchTo`'s transaction,
  `ChainSel.hs:908-957`). Exceptions end the server and so the connection.
  Its follower also streams the ImmutableDB, as Haskell's does (M7.7.7e,
  below). Devnet verification is pending.

Haskell's own bytes. `immdb-server` (ouroboros-consensus-cardano) runs
`chainSyncServerForFollower` and `blockFetchServer'` with consensus's codecs
over an ImmutableDB. The `n2n-server-traces` image
(infra/ledger-oracle/README.md, "N2N server traces") builds it, with
`db-synthesizer` and `db-immutaliser`, from the 11.2.4 libraries. A
1125-block Conway ImmutableDB synthesized from the vendored tools-test
configuration (`bulk-creds-k2.json`, two chunks) is committed as
`tests/conformance/vectors/network/n2n-servers/immutable/`.
`capture_n2n_servers.py` records 20 chain-sync scripts: every
FindIntersect case (empty list on an empty database, Origin, mid-chain,
first match of several, right slot with the wrong hash, unknown, the tip,
twice), RequestNext from genesis and across the chunk boundary, MsgDone,
and five malformed messages. `test_chainsync_server_vectors.py` replays each
script on vibe's server over the same blocks and checks the bytes sent
after every message, how the connection ended, and, for the malformed
ones, cborg's failure offset and message.

Tests: `packages/vibe-cardano/tests/network/test_chainsync_codec.py`
(Haskell's encodings, the `decode stok` table in every state, the
`SerialisedHeader_*` goldens as `MsgRollForward` payloads, and
`prop_codec`/`splits2`/`splits3`/`valid cbor` through the driver),
`test_chainsync_server.py` (each arm of `chainSyncServerForFollower`, the
trace edges, the follower's lifetime, the disk-tag contexts),
`tests/conformance/network/test_chainsync_server_vectors.py`, and the CDDL
lane's `test_chain_sync_codec_encoding_validates`.

### The legacy follower streams the ImmutableDB (M7.7.7e, VNODE-735)

The live server's follower (`storage/chain_follower.ChainFollower`) used to
serve only the legacy ChainDB's fragment, the last k blocks (k = 5 on the
devnet). A follower at Origin was sent the fragment's oldest block, whose
parent is not genesis, so a Haskell node syncing from vibe-node from scratch
raised `UnexpectedPrevHash` and never took vibe's tip; a follower that fell
more than k behind was "rolled back" to the fragment's oldest block, a point
its client never had. The M7.0.12 devnet battery caught it: vibe-node failed
all 6 scenarios, and in the relay-bridge scenario the two Haskell producers,
with vibe-node as their only path, stayed apart for 159 s of 180 s.

M7.7.7e was an interim port; it went with the legacy follower (M7.6.9d, step 4)
and the legacy server (M7.7.12c), as M7.7.7d did. This section is its record. The follower now has the three states of Haskell's
`FollowerState` (ouroboros-consensus 88ae3dbc, `Storage/ChainDB/Impl/Types.hs:492-537`,
`Storage/ChainDB/Impl/Follower.hs`, cited by line below): `newFollower`
(`:105-114`); `Init`'s first instruction (`:245-246`, `:286-289`);
`instructionSTM` (`:418-442`); `FollowerNoLongerInMem` (`:249-285`);
`rollForwardImmutableDB` with `FollowerNewImmIterator` and
`FollowerSwitchToMem` (`:358-415`); `checkIfPointOnChain` (`:460-525`);
`switchFork` (`:540-564`).

```mermaid
stateDiagram-v2
    [*] --> Init: newFollower
    Init --> InImmutableDB: next instruction, sends RollBack Origin
    Init --> InMem: FindIntersect pt in memory
    Init --> InImmutableDB: FindIntersect pt in the ImmutableDB
    InImmutableDB --> InImmutableDB: RollBack pt, or the next stored header
    InImmutableDB --> InImmutableDB: exhausted below the new ImmutableDB tip, reopened
    InImmutableDB --> InMem: exhausted at the ImmutableDB tip, successor in memory
    InImmutableDB --> InMem: FindIntersect pt in memory
    InImmutableDB --> Init: FindIntersect Origin
    InMem --> InMem: instructionSTM, switchFork
    InMem --> InImmutableDB: point no longer in memory, or FindIntersect pt in the ImmutableDB
    InMem --> Init: FindIntersect Origin, ImmutableDB not empty
```

- **A new follower** is `Init`, so its first instruction is `RollBackward
  Origin`. It then streams the ImmutableDB from genesis, in order, and at the
  ImmutableDB tip goes on with the in-memory chain.
- **After `FindIntersect` to `pt`** the next instruction is `RollBackward
  pt`. A point is on our chain if it is in memory or in the ImmutableDB, at
  its slot with its hash (`checkIfPointOnChain`, `:460-525`).
- **The ImmutableDB never rolls back**, so `switchFork` leaves `Init` and
  `InImmutableDB` alone (`:550-560`); a fork switch only moves followers in
  memory whose point is on the orphaned suffix (M7.7.7d).
- **The in-memory chain.** Haskell's `cdbChain` keeps every block after the
  ImmutableDB tip until it is copied (`Follower.hs:462-465`,
  `Background.hs:171-205`). The legacy fragment drops a block before the
  copy, so the follower's in-memory chain is the fragment plus the selected
  chain's VolatileDB blocks below it that the ImmutableDB does not have yet,
  normally none.
- **Headers** are the stored bytes (`ChainDB._stored_wrapped_header`), never
  re-encoded; a block in neither database is `ChainDbMissingBlock`.
- **Block-fetch.** The legacy block-fetch server now reads its range with
  `ChainDB.stream_blocks`, which serves a range that starts, or lies wholly,
  in the ImmutableDB, as `ChainDB.stream` does (`Iterator.hs:254-450`), so
  a producer syncing through vibe-node gets the bodies too.
  - **The range is checked first.** An unknown range is `MsgNoBlocks`
    before any block is read.
  - **One block at a time.** Each block is read and sent before the next
    one, as `sendBlocks` does after each `iteratorNext`
    (`BlockFetch/Server.hs:120-146`).
  - **A block gone mid-batch** ends the connection (`BlockGCed`).

Tests: `packages/vibe-cardano/tests/node/test_chain_follower_immutable.py`.

**On the Haskell-format ImmutableDB** (since the M7.2.7b cutover). The
follower and `stream_blocks` read the ImmutableDB through its own API, which
ports Haskell's: `stream_after_point` with the `(GetSlot, GetHash)`
component (`streamAfterPoint`, ImmutableDB/API.hs:542-576), `stream` with
`GetRawBlock` between inclusive bounds (`streamImpl`,
ImmutableDB/Impl/Iterator.hs:119-279), `has_block` (API.hs:600-605) and
`get_tip_point` (API.hs:607-610). These replace the interim
`entries_between` and `has_point` helpers of the deleted legacy store. The
VolatileDB part of a block-fetch range is read by point, so a block copied and
garbage-collected since the walk is still found. The seed-7 battery below ran
on the legacy store.

**On the devnet** (2026-12-26) the seed-7 battery was run again with
M7.7.7e: vibe-node passed 5 of the 6 scenarios, where it failed all six
before. The results are in `infra/devnet/results/m7.0.12/vibe-7.7.7e/`.
`relay-bridge` still failed, for a different reason: vibe-node is the
producers' only path there, and the legacy peer manager ran chain-sync
against the first peer that connected only (NET-7). Since the m7.7.12c
cutover every dialled peer runs its own chain-sync client; the re-run is
pending. The legacy path's remaining differences are listed in the
[networking gaps](../../specs/gaps/networking.md) M7.7.7d entry, closed at
M7.7.12c.

## Block-fetch server (M7.7.7c, VNODE-704)

The node-to-node block-fetch server is a port of consensus's
`Ouroboros.Consensus.MiniProtocol.BlockFetch.Server` (pin 88ae3dbc), run on
the wire as ouroboros-network's `blockFetchServerPeer`, with a
state-directed port of `codecBlockFetch`:

| vibe | Haskell |
|---|---|
| `network/blockfetch/server_codec.py` `codec_block_fetch_serialised` | `codecBlockFetch` (`BlockFetch/Codec.hs:74-145`), `cBlockFetchCodecSerialised` (`NodeToNode.hs:482-487`) |
| `network/blockfetch_server.py` `block_fetch_server` | `blockFetchServer'` (`BlockFetch/Server.hs:87-146`) under `blockFetchServerPeer` (`Server.hs:52-89`) |
| `block_fetch_server_for_chain_db` | `blockFetchServer` over `ChainDB.stream` (`BlockFetch/Server.hs:72-85`) |
| `run_block_fetch_server` | `aBlockFetchServer` (`NodeToNode.hs:918-933`) |
| `BlockGCed`, `NoGenesisBlock` | `BlockFetchServerException` (`BlockFetch/Server.hs:42-67`) |
| `serialised_block_with_point` | `getSerialisedBlockWithPoint` (`ChainDB/API.hs:768-771`) |

```mermaid
stateDiagram-v2
    [*] --> BFIdle
    BFIdle --> [*]: MsgClientDone
    BFIdle --> Failed: a bound is Origin (NoGenesisBlock)
    BFIdle --> Failed: start after end (InvalidIteratorRange)
    BFIdle --> BFBusy: MsgRequestRange start end
    BFBusy --> BFIdle: unknown range, MsgNoBlocks
    BFBusy --> BFStreaming: an iterator, MsgStartBatch
    BFStreaming --> BFStreaming: MsgBlock tag24(raw block)
    BFStreaming --> BFIdle: exhausted, iteratorClose, MsgBatchDone
    BFStreaming --> Failed: IteratorBlockGCed (BlockGCed)
```

- **The ChainDB does the work.** `ChainDB.stream` (M7.6.5,
  `ChainDB.Impl.Iterator`) opens the inclusive range across the
  ImmutableDB and the VolatileDB and checks both ends, hashes included. An
  unknown end or a wrong hash is `MissingBlock`, so `MsgNoBlocks`, never a
  truncated batch (NET-10). Each `MsgBlock` carries the stored block bytes
  inside `tag24`.
- **Exceptions end the connection.** `NoGenesisBlock`, `BlockGCed` and
  `InvalidIteratorRange` propagate out of the server, as in Haskell. The
  iterator is closed on every path (`withRegistry`).
- **The codec decodes by state.** `decode stok` case by case, with
  Haskell's `fmterr` text (`codecBlockFetch (ClientHasAgency, SingBFIdle)
  unexpected key (2, 1)`), 32-byte hashes, and the M7.7.3 prefix check.
- **Limits.** `byteLimitsBlockFetch` and `timeLimitsBlockFetch` (idle
  forever, 60 s busy and streaming), as `aBlockFetchServer` runs it.
- **Live since M7.6.9d.** `launch_responder_bundle` runs
  `run_block_fetch_server` over the ported ChainDB; the legacy
  `blockfetch_protocol` server and `BlockProvider` are deleted (M7.7.12c).

Haskell's own bytes come from the same `immdb-server` capture as the
chain-sync server (above): 16 block-fetch scripts over the fixture (one
block, many, across the chunk boundary, two requests, unknown and wrong-hash
starts and ends, Origin bounds, start after end, `MsgClientDone`, four
malformed messages). `test_blockfetch_server_vectors.py` replays them on
vibe's server over `ChainDB.stream` and checks the bytes, the outcome and
cborg's failure offsets. On start after end, Haskell's ImmutableDB raises
`ApiMisuse InvalidIteratorRangeError`; vibe's ChainDB raises
`InvalidIteratorRange`, the same check one layer up, as a node's ChainDB
does.

Tests: `packages/vibe-cardano/tests/network/test_blockfetch_server_codec.py`
(encodings, the decode table in every state with Haskell's messages, the
`SerialisedBlock_*` goldens, the codec properties through the driver),
`test_blockfetch_server.py` (each arm of `blockFetchServer'`, the iterator's
lifetime, the limits), `tests/conformance/network/test_blockfetch_server_vectors.py`
and the CDDL lane's `test_block_fetch_codec_encoding_validates`.

## Chain-sync client (m7.7.8, VNODE-496)

The consensus side of chain-sync, one client per upstream peer, is a port of
ouroboros-consensus `Ouroboros.Consensus.MiniProtocol.ChainSync.Client` and
`Client.State` (pin 88ae3dbc), with the pipelining decision of
ouroboros-network `Protocol.ChainSync.PipelineDecision`:

| vibe module | Haskell |
|---|---|
| `network/chainsync_client.py` | `chainSyncClient`, `bracketChainSyncClient`, `invalidBlockRejector`, `mkOffsets`, `ChainSyncClientResult`, `ChainSyncClientException`, `TraceChainSyncClientEvent` |
| `network/chainsync_header_checks.py` (M7.7.13) | `checkKnownInvalid`, `checkTime` (`checkArrivalTime`, `readLedgerState`, `checkPreferTheirsOverOurs`, `projectLedgerView`) and `checkValid`'s `validateHeader`; the node's `ConfigEnv` checks (`mkHandlers`) |
| `network/chainsync_client_state.py` | `ChainSyncState`, `ChainSyncClientHandle`, `ChainSyncClientHandleCollection` |
| `network/pipeline_decision.py` | `pipelineDecisionLowHighMark`, `pipelineDecisionMax`/`Min`, `constantPipelineDecision` |

```mermaid
stateDiagram-v2
    [*] --> FindIntersection: connect
    FindIntersection --> Known: MsgIntersectFound (candidate = our fragment rolled back to it)
    FindIntersection --> Done: MsgIntersectNotFound / ForkTooDeep
    Known --> Known: MsgRollForward (append, setCandidate)
    Known --> Known: MsgRollBackward within the candidate
    Known --> Drain: MsgRollBackward past the anchor
    Known --> Drain: control message Terminate
    Known --> FindIntersection: our chain no longer intersects (after draining)
    Drain --> Done: RolledBackPastIntersection / AskedToTerminate
    Done --> [*]: MsgDone
```

- **Points at every connect.** `findIntersection` reads `getCurrentChain` and
  `getHeaderStateHistory` each time it runs and sends
  `AF.selectPoints (mkOffsets k (AF.length ourFrag))`. For k = 2160 the
  offsets are `[0,1,2,3,5,…,1597,2160]`. An empty chain gives `[0,0]`, so it
  sends Origin twice. Nothing is cached between connections, which is the fix
  for the frozen points of LIVE-11/NET-14.
- **Wire bytes.** `MsgFindIntersect` carries its points as Haskell's
  `encodeList` writes them: `80` when empty, otherwise `9f … ff`
  (ChainSync/Codec.hs:124-125, 204-207). The shared encoder
  `chainsync.encode_find_intersect` changed for every caller, the server
  tests included.
- **Headers.** `ChainSyncClientCodec` decodes `MsgRollForward` with the strict
  `NS` header codec (`cardano_block.decode_n2n_header_strict`). The header
  keeps its original bytes, and its hash is the hash of those bytes (SER-M1).
  A header that does not decode is a `DecoderFailure`, which closes the
  connection.
- **Pipelining.** `pipelineDecisionLowHighMark 200 300` is the node's default
  (cardano-diffusion `NodeToNode.hs:218-221`). At most 300 `MsgRequestNext`
  are in flight. Once 300 are out, the client collects back down to 200
  before it pipelines again (NET-13). `CollectOrPipeline` polls with the
  runner's new `try_collect()`, Haskell's `Collect (Just k')`
  (typed-protocols `Driver.hs:315-322`).
- **Ends.** As in Haskell, an unknown intersection, a rollback past the
  candidate's anchor, losing the intersection with our own chain, and a
  `Terminate` control message all end the client cleanly, with `MsgDone`
  and a `ChainSyncClientResult`. An invalid intersection or an invalid header
  raises a `ChainSyncClientException` and disconnects.
- **Header validation (M7.7.13).** Every rolled-forward header goes through
  the checks below, as `rollForward` runs them. A failure disconnects the peer
  with Haskell's exception class. Chain-sync jumping, the limit-on-patience
  bucket and the historicity check run as Haskell runs them in Praos mode:
  disabled, and `noCheck` (Genesis.hs:116-119, Node.hs:576-579).
  In GenesisMode, which the
  official 11.2.4 mainnet, preview and preprod configs set, Haskell enables
  all three by default (`mkGenesisConfig`, Genesis.hs:108-190: a 4320-slot
  jump, a 100 000-token bucket leaking 500 tokens/s, a 133 200 s historicity
  cutoff). vibe refuses GenesisMode at start-up until M7.3.19e; the three are
  M7.7.14 and M7.7.15 ([Genesis mode](../genesis-mode.md)). The jumping
  governor is a library already (M7.7.15a,
  [Chain-sync jumping](#chain-sync-jumping-m7715a-vnode-794)).
- **Live since m7.7.12c, validating since M7.7.13.** Every outbound connection
  runs `chain_sync_client` inside `bracket_chain_sync_client` (the initiator app
  `a_chain_sync_client`), with `cardano_chain_sync_header_checks` as its
  `HeaderChecks`. The legacy `chainsync_protocol.run_chain_sync`, with its
  startup-time points and fixed `250 × peers` depth, is deleted, and `run_node`
  registers the strict block and header decoders at start-up.

### The header checks (M7.7.13, VNODE-574)

`rollForward` (ouroboros-consensus 88ae3dbc, `MiniProtocol/ChainSync/Client.hs`,
C below, C:1483-1530) runs, for each header:

```mermaid
flowchart TD
    RF[MsgRollForward hdr] --> REC["recordHeaderArrival: (point, now)<br/>InFutureCheck.hs:134-176"]
    REC --> KI{"checkKnownInvalid C:1652-1691<br/>pipelining on: the parent's hash<br/>off: the header's own hash"}
    KI -- in the invalid set --> IB[[InvalidBlock point hash reason]]
    KI -- not invalid --> LS[setLatestSlot]
    LS --> AT{"checkArrivalTime C:1765-1786<br/>onset = slotToWallclock under the<br/>intersection ledger's hardForkSummary"}
    AT -- PastHorizon --> W1
    AT -- "onset - arrival > 2 s" --> FF[[InFutureHeaderExceedsClockSkew]]
    AT -- "0 < onset - now <= 2 s" --> SLEEP[threadDelay until the onset] --> PV
    AT -- onset passed --> PV{"projectLedgerView C:1867-1884<br/>forecastFor (ledgerViewForecastAt lst) slot"}
    PV -- OutsideForecastRange --> TW[TraceWaitingBeyondForecastHorizon] --> W2
    W1{"checkPreferTheirsOverOurs C:1840-1862"} -- ours is better --> CTS[[CandidateTooSparse]]
    W1 -- theirs preferable --> RETRY["retry: wait for our selection to move,<br/>then intersectsWithCurrentChain again"]
    RETRY -- NoLongerIntersects --> FI[drain, find a new intersection]
    RETRY -- still intersects --> AT
    W2{"readLedgerState with projectLedgerView only C:1728-1736<br/>(no second arrival check or delay)"} -- "no view: checkPreferTheirsOverOurs" --> CTS
    W2 -- "no view, theirs preferable: retry" --> W2
    W2 -- NoLongerIntersects --> FI
    W2 -- ledger view --> TA[TraceAccessingForecastHorizon] --> VH
    PV -- ledger view --> VH{"validateHeader cfg C:1900-1933<br/>envelope, then Praos updateChainDepState"}
    VH -- failure --> HE[[HeaderError point err ourTip theirTip]]
    VH -- ok --> LOP[checkLoP, setCandidate, TraceValidatedHeader]
```

Next to the client, `bracketChainSyncClient` (C:342-497) runs the
`rejectInvalidBlocks` watcher (`invalidBlockRejector`, C:2103-2163; `withWatcher`,
C:381-384). Each time the ChainDB's invalid set changes (its fingerprint), it
scans the candidate newest first, skipping the tip under pipelining. A known-invalid
header there ends the client with `InvalidBlock`, wrapped in
`ExceptionInLinkedThread "ChainSync.Client.rejectInvalidBlocks"`. The GDD's
`cschGDDKill` (`throwTo tid DensityTooLow`, C:418-435) can be called from any thread.

| Check | vibe | Haskell |
|---|---|---|
| arrival and in-future | `ChainSyncHeaderChecks.record_header_arrival`, `_check_arrival_time`; `consensus/in_future_check.py` | `recordHeaderArrival`, `checkArrivalTime`; `realHeaderInFutureCheck defaultClockSkew systemTime` (Node.hs:591, 1143-1144) |
| known invalid | `ChainSyncHeaderChecks.check_known_invalid` | `checkKnownInvalid` |
| forecast and the wait | `_project_ledger_view`, `_read_ledger_state`, `_check_prefer_theirs_over_ours`, `wait_for_our_chain_to_move` | `projectLedgerView`, `readLedgerState`, `checkPreferTheirsOverOurs`, the `retry` |
| header validation | `ChainSyncHeaderChecks.validate_header` → `consensus/header_validation.validate_header_history` | `HeaderStateHistory.validateHeader` |
| invalid-block watcher | `chainsync_client.invalid_block_rejector`, run by `vibe.core.resource_registry.with_watcher_async` | `invalidBlockRejector`, `withWatcher` |
| GDD kill | `AsyncThrowTarget.throw_to(DensityTooLow())` | `throwTo tid DensityTooLow` |

The node builds the checks in `kernel_fetch.init_cardano_block_fetch_kernel` with
`cardano_chain_sync_header_checks` over the ChainDB's `getPastLedger`,
`getIsInvalidBlock` and `getCurrentChain` and the node's `systemTime`
(`node/run.py`, the same clock its `BlockchainTime` reads). The test stand-in
`UnvalidatedHeaderChecks` now lives in `vibe.cardano.testing.fakes`, for the
state-machine tests over hand-made headers; no node path can reach it, since
`ConfigEnv` and the kernel have no default checks. m7.7.12d's slot-time stand-in
(`chainsync_slot_time.py`, `SlotTimeHeaderChecks`) is deleted.

The deviations are recorded in [the networking gaps](../../specs/gaps/networking.md):
the two reads of `readLedgerState` (re-read under the ChainDB's `cdbChain` lock when
the ledger is missing, so one selection, as Haskell's single transaction), the
task-level `throwTo`, the watcher's wake on `cdbInvalid`, and the headers of eras
whose checks are not ported yet (Byron and TPraos, plan module 3.18), which end the
connection without a verdict when the ledger view is in their era. On a Conway chain
such a header is rejected as Haskell rejects it (Byron's `getTipInfo` is ported). Tests:

- `packages/vibe-cardano/tests/network/test_chainsync_header_checks.py`: the real
  client with the TestBlock's instances: `UnexpectedBlockNo` for a repeated header,
  `UnexpectedSlotNo`, `UnexpectedPrevHash`, a known-invalid parent (and the tip
  forgiven), the far-future and near-future headers on a fake clock, the wait beyond
  the forecast horizon resuming when our chain moves, `CandidateTooSparse`, the
  watcher with and without pipelining, and `cschGDDKill` from another thread.
- `tests/conformance/consensus/test_chainsync_header_checks_devnet.py`: the replay
  gate over the 161 Haskell-forged Conway headers of the devnet corpus (zero false
  rejections, every epoch boundary included: all 161 through the full hooks and
  through `validateHeader`. 107 come from the corpus's eight ledgers, Origin and the
  seven snapshots; the rest from the ledger after each block, replayed with
  `tickThenReapply`, at all five epoch boundaries, so `ledgerViewForecastAt`
  forecasts across each one, 81 headers of a new epoch among them),
  `dup_header_repeat` with real headers, a flipped KES signature byte
  (`HeaderProtocolError` of `InvalidKesSignatureOCERT`), and Haskell's golden Byron
  header after Conway headers (`HeaderError` of `UnexpectedBlockNo`).
- `tests/conformance/consensus/test_chainsync_slot_time_vectors.py`: the slot time
  against the 3.17a Haskell era-history vectors, now through `judgeHeaderArrival`.

Tests: `packages/vibe-cardano/tests/network/test_chainsync_client.py` (the
client against an in-memory server with Haskell's replies, `prop_chainSync`'s
outcome checks, and the vendored `Header_*` goldens through the codec),
`test_pipeline_decision.py` (every branch, the haddock example of
`pipelineDecisionMax`) and `test_chainsync_find_intersect_encoding.py`. The
devnet checks are `tests/conformance/test_chainsync_client_devnet_vectors.py`,
fed by `tests/conformance/network_oracle/capture_chainsync_client.py`. They
skip until a run captures their vectors.

## The leaky bucket for the limit on patience (M7.7.14a, VNODE-792)

In GenesisMode every chain-sync client races a leaky bucket: the Limit on
Patience (LoP). A peer that does not send us useful headers fast enough
lets the bucket run dry and is disconnected with `EmptyBucket`. Part a is the
bucket itself, a library; part b (M7.7.14b) puts it into the chain-sync
client. Nothing in the running node uses it yet. The whole plan is on the
[Genesis mode](../genesis-mode.md) page.

```mermaid
sequenceDiagram
  participant A as Action thread (the chain-sync client)
  participant B as Bucket TVar
  participant L as Leaker thread
  A->>B: run_against_bucket: bucket starts full
  A->>L: maybeStartThread: version 0 (rate > 0)
  L->>B: snapshot: level, rate
  L->>L: register_delay(level / rate)
  A->>B: fill 1 token (validated header, new best block number)
  Note over L: the timer fires
  L->>B: snapshot: level > 0, so wait again
  A->>B: update_config (GSM change: refill, new rate)
  B-->>L: new version: wake now, recompute
  Note over L: level reaches 0
  L->>A: throwTo: on_empty's exception (EmptyBucket)
```

Haskell: `Ouroboros.Consensus.Util.LeakyBucket` (ouroboros-consensus
88ae3dbc, `Util/LeakyBucket.hs`). The port is
`packages/vibe-cardano/src/vibe/cardano/consensus/util/leaky_bucket.py`:

| Haskell (LeakyBucket.hs) | vibe |
|---|---|
| `Config`, `dummyConfig`, `State`, `FillResult`, `Handlers` (:60-131) | `Config`, `dummy_config`, `State`, `FillResult`, `Handlers` |
| `fill'`, `setPaused'`, `updateConfig'` (:134-161) | `fill_`, `set_paused_`, `update_config_` |
| `execAgainstBucket`, `execAgainstBucket'`, `evalAgainstBucket`, `runAgainstBucket` (:167-285) | `exec_against_bucket`, `exec_against_bucket_`, `eval_against_bucket`, `run_against_bucket` |
| `init`, `leak`, `snapshot`, `snapshotFill` (:289-419) | `_init`, `_leak`, `snapshot`, `snapshot_fill` |
| `diffTimeToSecondsRational`, `secondsRationalToDiffTime`, `atomicallyWithMonotonicTime` (:423-438) | same names in snake case |

How it carries Haskell's types:

- **Exact arithmetic.** Levels, capacities and rates are `Fraction`s, as
  Haskell's are `Rational`s. Times are integers of picoseconds, as GHC's
  `DiffTime` is. `secondsRationalToDiffTime` rounds down to the picosecond,
  and `diffTimeToMicrosecondsAsInt` (io-classes) rounds down to the
  microsecond. So a bucket with a tiny positive level whose wait rounds to
  0 µs runs `on_empty` at once, as Haskell's does (LeakyBucket.hs:371-373).
- **Two threads.** The action runs in the calling thread and the leaker runs
  beside it through `with_async`. What `on_empty` raises reaches the action's
  thread through the resource registry's `throwTo`, so the action can catch
  `EmptyBucket` itself (`prop_catchException`).
- **The version `TMVar`, quirks included.** A configuration with rate 0
  empties the leaker's version `TMVar` and puts nothing back. The next
  positive rate puts version 0 again. A leaker still waiting on version 0 is
  then not woken, and it wakes only at its old deadline. The tests pin this
  down.
- **One STM body for the `orElse`.** `vibe.core.stm` has no `orElse`. The
  leaker's wait ("the timer fired, or else the version changed") is one
  transaction body. Neither branch writes, so the transaction is the same.
- **The clock is a seam.** Every time reading and every timer goes through a
  `BucketClock` (`get_monotonic_time` in picoseconds, `register_delay` in
  microseconds). `TimerClock` adapts M7.2.14's `vibe.core.timer.Clock` to it,
  converting the units exactly. The default, `SYSTEM_CLOCK`, is
  `TimerClock(REAL_CLOCK)`, the real monotonic clock and timer thread; a
  `TimerClock` over a `SimClock` gives the bucket simulated time.
- **One edge differs.** If the leaker is cancelled while `on_empty` runs,
  the cancel is not forwarded to the action. Haskell's `on_empty` is
  `throwIO` or `pure ()` in every caller, so a cancel cannot land inside it
  there.

Tests (`packages/vibe-cardano/tests/consensus/test_leaky_bucket.py`):

- **Haskell's own tests, ported.** These are the play tests, `prop_noRefill`
  (with the LoP's 100 000 tokens at 500/s among the cases), the exception
  tests, and `prop_random` against Haskell's model `modelActions` (Tests.hs).
  The expected values are the ones written in those Haskell tests.
- **The runner.** They run under a test-only manual clock
  (`leaky_bucket_sim.py`). It moves time only when the action waits, and it
  waits for the leaker at each instant, as IOSim does. Sometimes the action's
  wait ends at the very instant a leaker timer fires (a tie). io-sim 1.8.0.1
  queues the leaker first, but every committed transaction yields, so the two
  threads alternate one transaction each and the leaker reads the bucket only
  in its third. It therefore sees the action's first two transactions at that
  instant, or fewer if the action waits again first. If the action ends with
  no transaction, the leaker is cancelled before it reads the bucket. The
  manual clock lets the leaker react at the action's next wait instead. That
  gives the same answer when the action makes at most two transactions before
  waiting, or ends after at most two with a bucket the leaker would not find
  empty. The clock records any other tie, and the replay fails on it. The
  frozen answers below showed the rule: before it, the clock fired the timer
  first and threw `EmptyBucket` where Haskell returns level 0. Only hand cases
  0, 5, 6, 10, 11, 12 and 13 have a tie. M7.2.14's `SimClock` is not used
  here. It counts nanoseconds, and the vectors' delays are picoseconds.
- **Hand traces.** These cover lines no Haskell test asserts: the version
  `TMVar` protocol, the early wake-up on a new rate, the zero-rate quirk,
  `fillOnOverflow = False` and the strict overflow test. They are vibe's
  reading of the code, not Haskell answers.
- **The frozen Haskell answers.** IOSim runs from the M7.0.16
  `genesis-traces` image are frozen as
  `tests/conformance/vectors/genesis/leaky-bucket-run.jsonl` (15 hand cases)
  and `leaky-bucket-gen.jsonl` (200 draws of `prop_random`'s generator).
  `tests/conformance/consensus/test_leaky_bucket_vectors.py` replays every row
  through `run_against_bucket`. All 215 match exactly: the state after each
  prefix of the actions (level, time, paused, configuration generation, or
  `EmptyBucket`), the final state, and the instants at which `onEmpty` ran.
  vibe's port of the test model `modelActions` also gives Haskell's `model` on
  every row.

## Chain-sync jumping (M7.7.15a, VNODE-794)

Chain-sync jumping (CSJ) is how a Genesis-mode Haskell node avoids
downloading the same headers from every peer while it syncs. One peer, the
*dynamo*, serves headers as usual. Every `jumpSize` slots (4320 by default)
the other peers, the *jumpers*, are asked with one `MsgFindIntersect`
whether they have the dynamo's chain up to that point. A jumper that says no
bisects the disagreement with more one-point jumps. The jumper with the
oldest disagreement becomes the *objector*, which syncs normally so that the
density disconnector (GDD) can choose between it and the dynamo. CSJ is a
Haskell engineering component, not part of the Genesis paper, and it runs
only in GenesisMode ([Genesis mode](../genesis-mode.md)).

M7.7.15a ports the governor as a library. Nothing in the node calls it yet:
the chain-sync client keeps Haskell's CSJ-disabled hooks (`noJumping`) until
M7.7.15b, which needs the C2 train, M7.7.13's header validation and
M7.7.14b's patience bucket.

| vibe module | Haskell (ouroboros-consensus 88ae3dbc) |
|---|---|
| `network/chainsync_client_state.py` | the CSJ states: `ChainSyncJumpingState` (`Dynamo`, `Objector`, `Disengaged`, `Jumper`), `DynamoInitState`, `ObjectorInitState`, `JumperInitState`, `ChainSyncJumpingJumperState` (`Happy`, `LookingForIntersection`, `FoundIntersection`) and `JumpInfo`, whose equality is its fragment's head point (`ChainSync/Client/State.hs:176-313`) |
| `network/chainsync_jumping.py` | `Ouroboros.Consensus.MiniProtocol.ChainSync.Client.Jumping` (`Jumping.hs:238-1103`): the `Jumping` hooks, `noJumping`, `mkJumping`, `nextInstruction`, `onRollForward`, `onRollBackward`, `onAwaitReply`, `processJumpResult`, `updateJumpInfo`, `registerClient`, `unregisterClient`, `rotateDynamo`, `backfillDynamo`, `promoteToDynamo`, `electNewObjector` and the traces |

```mermaid
stateDiagram-v2
    [*] --> Dynamo: registered, no dynamo yet (PreSyncing or Syncing)
    [*] --> Jumper: registered, a dynamo exists
    [*] --> Disengaged: registered while CaughtUp
    Jumper --> Jumper: accepted jump / bisecting a rejected one
    Jumper --> Objector: intersection found, oldest disagreement
    Jumper --> Disengaged: MsgAwaitReply
    Objector --> Jumper: a jumper disagrees earlier, or a new dynamo is promoted
    Objector --> Dynamo: dynamo lost, objector Started
    Objector --> Disengaged: MsgAwaitReply, rollback before its bad point, its bad point arrives, rejected good point
    Jumper --> Dynamo: dynamo lost or rotated (first engaged peer)
    Dynamo --> Jumper: rotated by block-fetch (starvation), another dynamo promoted
    Dynamo --> Disengaged: MsgAwaitReply, rollback before its last jump, rejected good point
```

- **One transaction per Haskell transaction.** Every governor function
  takes the running `vibe.core.stm` transaction, so a caller runs exactly
  the STM block Haskell runs. A jumper with nothing to do waits in a
  blocking transaction (`BLOCKING`), as Haskell's `retry` does.
- **Boundaries are Haskell's.** The dynamo triggers jumps when
  `succWithOrigin slot > jumpSize + succWithOrigin lastJumpSlot`, before
  the triggering header is validated, so the jump target is the candidate
  without it. An objector is replaced only by a jumper whose disagreement
  is strictly older; `sortOn` is stable, so ties go to the earlier peer in
  the handle sequence (registration order, with a rotated dynamo moved to
  the end). A fresh jumper that accepts a jump made before it was reset
  still takes the jump as its candidate and jump info (J:618-619), but its
  jumper state does not change; a rejection leaves it untouched.
- **The GSM is read once.** A peer that registers while the GSM is
  `CaughtUp` stays disengaged for the life of its connection
  (`Jumping.hs:795-841`).
- **Haskell `error`s are `CsjInvariantViolation`.** For example, a dynamo
  that must trigger jumps but has no jump info.

Tests: `packages/vibe-cardano/tests/network/test_chainsync_jumping.py`
traces each function's branches by hand against the cited Haskell lines.
`tests/conformance/network/test_csj_governor_vectors.py` replays scripted
governor runs exported from Haskell's own `Jumping` functions under IOSim.
It stays pending: the pinned M7.0.16 `genesis-traces` image has no `Jumping`
operation-sequence subcommand (T1(e)). The same file checks that each of the
1396 CSJ events in the frozen `peer-sim` records reads into
`chainsync_jumping`'s event types and writes back as Haskell's `show`. The
whole-client evidence, the upstream CSJ tests in the peer simulator, comes
with M7.7.15b.

## Block-fetch client (m7.7.9b, VNODE-705)

The per-peer block-fetch client is a port of ouroboros-network
`Ouroboros.Network.BlockFetch.Client` and the state-changing half of
`BlockFetch.ClientState` (pin f4bf3dd0), with the consensus checks it calls
from ouroboros-consensus (pin 88ae3dbc):

| vibe module | Haskell |
|---|---|
| `network/blockfetch_client.py` | `blockFetchClient` (`senderIdle`, `senderAwait`, `senderActive`, `senderTerminate`, `receiverBusy`, `receiverStreaming`), `BlockFetchProtocolFailure`, the client half of `codecBlockFetch` |
| `network/blockfetch_client_state.py` | `FetchClientStateVars`, `TFetchRequestVar` (a `TMergeVar`), `addNewFetchRequest`, `acknowledgeFetchRequest`, `startedFetchBatch`, `completeBlockDownload`, `completeFetchBatch`, `rejectedFetchBatch`, `addHeadersInFlight`, the watermark rules, `FetchClientPolicy`, `FetchClientContext`, `TraceFetchClientState` |
| `consensus/miniprotocol/blockfetch/client_interface.py` | `blockMatchesHeader` over `HeaderWithTime`, `blockFetchSize` (`estimateBlockSize`), the `addFetchedBlock` signature, `HardForkBlock` |
| `consensus/hardfork/combinator/block.py` | the hard fork combinator's `blockMatchesHeader` (`HardFork/Combinator/Block.hs:62-71`) |

```mermaid
sequenceDiagram
    participant D as fetch logic (m7.7.12a)
    participant V as FetchClientStateVars
    participant S as client sender
    participant R as client receiver
    participant P as peer (server)
    participant C as ChainDB
    D->>V: addNewFetchRequest (merge into TMergeVar, add to in flight, busy at the high mark)
    S->>V: acknowledgeFetchRequest (Terminate first, else take the request)
    loop one per fragment
        S->>P: MsgRequestRange (AF.last, AF.head), pipelined
    end
    alt the peer has none
        P->>R: MsgNoBlocks
        R->>V: rejectedFetchBatch (range leaves in flight)
    else a batch
        P->>R: MsgStartBatch
        R->>V: startedFetchBatch
        loop each header of the fragment, oldest first
            P->>R: MsgBlock
            R->>R: point = header's point? else WrongBlock
            R->>R: blockMatchesHeader? else InvalidBody
            R->>C: addFetchedBlock
            R->>V: completeBlockDownload (ready at the low mark)
        end
        P->>R: MsgBatchDone (headers left: TooFew; a block too many: TooMany)
        R->>V: completeFetchBatch (idle when no request is left)
    end
    S->>S: control message Terminate: collect every outstanding reply
    S->>P: MsgClientDone
```

- **Order of the checks is Haskell's.** The point first
  (`BlockFetchProtocolFailureWrongBlock`), then the body
  (`BlockFetchProtocolFailureInvalidBody`), then `addFetchedBlock`, then the
  in-flight update, so the decision never sees a block in neither set
  (Client.hs:255-282). A failure is raised out of the client, which ends
  the connection; nothing after the failing block is stored.
- **The body check.** For Cardano, `blockMatchesHeader` is the hard fork
  combinator's: `False` across eras, otherwise the era's check, which for
  the Shelley-based eras compares the body hash only. The body size is the
  BBODY rule's (M7.4.22). Byron blocks and EBBs are checked with Byron's
  own `abobMatchesBody` since M7.7.9c (below); Dijkstra fails closed (vibe
  raises rather than answers, because it has no consensus block yet).
- **Decoding.** `MsgBlock` goes through `decode_n2n_block_strict` inside the
  codec, and the `HardForkBlock` is built there. An Alonzo-family body whose
  IsValid indices are not strictly ascending fails that decode, as Haskell's
  decode is bottom there (measured, below).
- **Pipelining.** One `MsgRequestRange` per fragment, sent before any reply is
  read; a reader task collects the replies in order, as typed-protocols'
  receiver thread does. Haskell's sender only takes the next request after
  the replies it is waiting for; vibe's takes it as soon as it is posted.
  What the peer sees and what is stored is the same; the order of the
  client's own trace events differs (see the gaps page).
- **Live since m7.7.12c.** Every outbound connection runs this client in the
  initiator app `a_block_fetch_client`, under the fetch logic that registers a
  client per peer and posts the decision's requests (`blockFetchLogic`,
  `FetchClientRegistry`, the m7.7.12a library below), with `addFetchedBlock`
  bound to `ChainDB.addBlockAsync` by `init_cardano_block_fetch_kernel`. The
  legacy `blockfetch_protocol.run_block_fetch_pipelined` is deleted.

Tests: `packages/vibe-cardano/tests/network/test_blockfetch_client.py` (the
codec bytes, every sender and receiver branch, the `FetchRequest`
semigroup, `addHeadersInFlight`, the watermark rules, and the vendored
`CardanoNodeToNodeVersion2` goldens through the HFC check and
`estimateBlockSize`), `test_blockfetch_consensus.py` (the client half of
consensus's `prop_blockFetch`) and the block-fetch cases of
`test_n2n_driver_limits.py`. `tests/conformance/network/test_blockfetch_client_vectors.py`
replays 323 runs of Haskell's own `blockFetchClient` in io-sim against
scripted servers (honest, `MsgNoBlocks`, wrong order, wrong block, too few,
too many, swapped body, merged and late requests, watermark crossings), and
Haskell's `blockMatchesHeader` and `estimateBlockSize` on 114 Cardano pairs
(the goldens, every cross-era pair, preview fixture pairs with swapped
bodies, and IsValid lists made non-ascending), all from the
`blockfetch-client-traces` image (`infra/ledger-oracle/blockfetch-client-traces/`).
The devnet checks (an adversarial server against both clients, and the
client against two Haskell peers) read files written by
`tests/conformance/network_oracle/capture_blockfetch_client.py`; they skip
until a run captures them.

### Byron blocks in `HardForkBlock` (m7.7.9c, VNODE-705 / VNODE-590)

Until this part, `hard_fork_block` raised `ByronBlockNotSupported` for era 0,
so a Byron block fetched by the ported client ended the connection where
Haskell stores it, and `estimate_block_size` of a Byron header raised too. The Byron
consensus block already existed (`consensus/byron/serialisation.py`,
M7.2.13a; its `blockMatchesHeader`, M7.3.8d); M7.7.9c puts it inside the hard
fork block, as Haskell's `OneEraBlock` does, and reuses Byron's decoders
rather than writing new ones.

This changes the ported client (m7.7.9b) and the ported ChainDB codecs only.
The legacy block-fetch client, which logged and dropped a Byron block
(`node/peer_manager.py`, the block sink's `put`), is deleted at m7.7.12c. On
the live node a Byron candidate header now reaches the fetch decision, whose
HFC chain comparison raises `ByronBlockNotSupported` and so ends the
`NodeKernel.blockFetchLogic` thread and the node; Byron is DEFER-LOW and no
target network has Byron blocks (networking gaps, "Byron and Dijkstra pairs
fail closed").

| vibe | Haskell (ouroboros-consensus 88ae3dbc) |
|---|---|
| `client_interface.hard_fork_block` (era 0) | `decodeDiskHfcBlock` tags 0 and 1: `BlockByron <$> decodeByronBoundaryBlock` / `decodeByronRegularBlock epochSlots` (`Cardano/Node.hs:181-207`, `Byron/Ledger/Serialisation.hs:209-242`) |
| `HardForkBlock.get_header_fields` | `getBlockHeaderFields` over Byron's `HasHeader (Header ByronBlock)` (`Byron/Ledger/Block.hs:232-238`) |
| `chain_sel.get_header`, `HardForkHeader.header_prev_hash` / `header_is_ebb`, `header_to_is_ebb` | `GetHeader (HardForkBlock xs)` (`HardFork/Combinator/Block.hs:58-77`) over Byron's `getHeader`, `headerIsEBB` (`Byron/Ledger/Block.hs:154-189`) and `headerPrevHash` (`:240-246`) |
| `estimate_block_size` (era 0) | the Cardano `estimateHfcBlockSize` (`Cardano/Node.hs:250-260`): `byronHeaderBlockSizeHint` with **no** wrapper bytes (`Byron/Node/Serialisation.hs:79-80`); the Shelley-based eras add 2 |
| `HardForkVolatileCodec` / `HardForkImmutableCodec`, `unnest_header` | `encodeDiskHfcBlock`, `getHfcBinaryBlockInfo` (Byron's `byronBinaryBlockInfo` unshifted), `decodeNested` (Byron's `decodeDiskDep` then `nest`), `unnest` (`Cardano/Node.hs:159-248`, `SerialiseDisk.hs:83-91`, `Byron/Node/Serialisation.hs:206-276`, `Byron/Ledger/Serialisation.hs:112-124`) |

One detail is easy to get wrong: the combinator's default
`estimateHfcBlockSize` (`Serialisation/Common.hs:313-319`) adds 2 bytes for
every era, but the Cardano instance overrides it and adds them only after
Byron, because a Byron block is stored and sent as Byron's own `[0|1, block]`
with no extra envelope. The measured Haskell sizes of the Byron goldens, 869
and 94 bytes, are exactly the headers' size hints.

The Byron decoders need the epoch size, which Haskell takes from the Byron
entry of `CardanoCodecConfig`; vibe's strict HFC registry holds it once
`register_byron_codecs` has run (the node does it at boot). Before that a Byron
block still raises `ByronBlockNotSupported`, which stops a database open
rather than truncating a file.

Tests: `tests/conformance/network/test_blockfetch_client_vectors.py` now
replays every Byron pair through `read_cardano_block` and compares both
points, `blockMatchesHeader` and `estimateBlockSize` with Haskell's;
`test_blockfetch_client.py::test_byron_*` checks the vendored `exampleBlock`
and `exampleEBB` against Haskell's `Examples.hs` (slots, block numbers,
previous hashes, `HeaderHash_Byron`); `storage/immutable_db/test_byron_hard_fork_codec.py`
takes all 46 Haskell-written preprod Byron blocks through both codecs: fields
equal to the secondary index and db-analyser's rows, the files `appendBlock`
writes equal to cardano-node's, `ValidateAllChunks` to db-analyser's rows,
and a sample of 276 of db-analyser's 3,599 corrupted copies repaired as db-analyser
repaired them. Still outside this part: Byron's tiebreaker and select views
(chain selection, `gaps/consensus.md`), the Byron integrity check in
`hard_fork_check_integrity`, and the Byron ledger (M7.4.27).

## Block-fetch decision (m7.7.10, VNODE-547)

The decision of which blocks to request from which peer is a pure port of
the Praos branch of ouroboros-network `Ouroboros.Network.BlockFetch.Decision`
and `BlockFetch.DeltaQ` (pin f4bf3dd0, the 2.1.1.0 that cardano-node 11.2.4
links). The loop that calls it every 10 ms (`fetchLogicIterations`) is
m7.7.12a, below; the node runs both since the m7.7.12c cutover.

| vibe module | Haskell |
|---|---|
| `network/blockfetch_decision.py` | `fetchDecisions` and its stages (`Decision.hs:251-1186`), `FetchDecline`, `FetchDecisionPolicy`; `comparePeerGSV`, `comparePeerGSV'`, `calculatePeerFetchInFlightLimits`, `estimateResponseDeadlineProbability`, `estimateExpectedResponseDuration` (`DeltaQ.hs`); `defaultBlockFetchConfiguration` (cardano-diffusion `Configuration.hs:89-99`) |
| `network/blockfetch_client_state.py` | the pure records of `BlockFetch.ClientState`: `PeerFetchStatus`, `IsIdle`, `PeerFetchInFlight`, `PeerFetchInFlightLimits`, `FetchRequest` |
| `consensus/miniprotocol/blockfetch/client_interface.py` | `readChainComparison` (`PraosChainComparison`) and `readFetchModeDefault`, from `mkBlockFetchConsensusInterface` (consensus `MiniProtocol/BlockFetch/ClientInterface.hs`) |
| `network/blockfetch/consensus_interface.py` (a contract) | `mkReadFetchMode`, `LedgerStateJudgement`, `requiresBootstrapPeers` (cardano-diffusion api) |
| `consensus/util/anchored_fragment.py` | `compareAnchoredFragments`, `preferAnchoredCandidate` (consensus `Util/AnchoredFragment.hs`) |

```mermaid
flowchart TD
    A["candidate chain per peer"] --> B{"plausibleCandidateChain?<br/>(intersects and preferAnchoredCandidate says switch)"}
    B -- no --> X1["ChainNotPlausible"]
    B -- yes --> C{"chainForkSuffix:<br/>intersects our fragment?"}
    C -- no --> X2["ChainIntersectionTooDeep"]
    C -- yes --> D{"blocks not yet fetched<br/>(filterWithMaxSlotNo)"}
    D -- none --> X3["AlreadyFetched"]
    D -- some --> E{"not in flight with this peer"}
    E -- none --> X4["InFlightThisPeer"]
    E -- some --> F["prioritisePeerChains<br/>deadline: GSV, then (band, chain) desc, then interleave peers per head<br/>bulk sync: GSV, then (chain, expected duration)"]
    F --> G{"bulk sync only:<br/>not in flight with other live peers"}
    G -- none --> X5["InFlightOtherPeer"]
    G -- some --> H["fetchRequestDecisions, in priority order:<br/>status, request limit, byte watermarks, busy, concurrency"]
    H --> I["FetchRequest: one fragment per request,<br/>up to the request and byte limits"]
```

- **Order matters, so the sorts are GHC's.** `comparePeerGSV` treats two
  peers whose G is within 5% as tied and breaks the tie with
  `hashWithSalt salt peer`, so it is not transitive. The decision sorts with
  GHC base's `sortBy` merge sort, step for step, and groups and transposes as
  `Data.List` does, so the same peers come out in the same order.
- **Numbers are Haskell's.** Times are `DiffTime` (`Pico`) held as integer
  picoseconds, with `Pico`'s flooring `*` and `/`. Byte counts are
  `SizeInBytes`, a `Word32`, so sums wrap modulo 2^32. The salt hash is
  hashable 1.5.1.0's `Int` instance (`hashInt`, `mixHash`).
- **Policy.** One peer at a time in both Praos modes, 100 requests in flight
  per peer (`blockFetchPipeliningMax`), the byte watermarks from
  `calculatePeerFetchInFlightLimits` (at least 192 KiB and 384 KiB). The
  fetch mode is deadline while the chain is fewer than 1000 slots behind the
  wall clock and bootstrap peers are not required, and bulk sync otherwise.
- **Genesis.** The Genesis decision (`Decision/Genesis.hs`), which
  11.2.4's Praos mode never calls but GenesisMode (the official configs)
  calls while the node is `TooOld` with LoE/GDD on (`FetchMode.hs:19-32`),
  is a library since M7.7.16a; see
  [the Genesis block-fetch decision](#the-genesis-block-fetch-decision-m7716a-vnode-796)
  below.
- **Not ported.** The Peras branches of the fragment comparisons, which an
  empty Peras weight snapshot never takes.

Tests: `packages/vibe-cardano/tests/network/test_blockfetch_decision.py`
(`prop_comparePeerGSV` and `prop_comparePeerGSVEq` with Haskell's
`PeerGSVT` generator, every guard of `fetchRequestDecision`, the stage
filters, `readFetchModeDefault` and the fragment comparisons) and
`tests/conformance/network/test_fetch_decision_vectors.py`. The second
replays 720 decision inputs through Haskell's own `fetchDecisions` and
each stage, run by the `fetch-decision-traces` image
(`infra/ledger-oracle/fetch-decision-traces/`). Every stage, every decline
and every helper agree. The live check, the same decisions on a devnet with
two Haskell nodes, has no harness yet (the cutover's devnet checks cover one
peer at a time and no duplicate requests from the INFO fetch traces).

## The Genesis block-fetch decision (M7.7.16a, VNODE-796)

While a Genesis-mode node syncs, it fetches blocks from **one peer at a
time**. The decision loop runs every 40 ms instead of 10 ms. It picks the best
candidate and asks the first peer in its `PeersOrder` that can serve the
oldest missing block. If ChainSel then goes hungry for longer than the grace
period (10 s), that peer is moved to the back of the order and demoted from
the CSJ dynamo role. This is a port of `Decision/Genesis.hs` at
ouroboros-network f4bf3dd0. The loop dispatches to it for a
`GenesisFetchMode` snapshot. Nothing in vibe's node selects that mode yet:
M7.7.16b keys the fetch mode on the LoE/GDD flag, and M7.3.19e lifts the
start-up refusal ([Genesis mode](../genesis-mode.md)).

| vibe module | Haskell (ouroboros-network f4bf3dd0, `Decision/Genesis.hs` = DG) |
|---|---|
| `network/blockfetch_decision_genesis.py` | `fetchDecisionsGenesisM` (DG:162-233) with `checkLastChainSelStarvation`, `alignPeersOrderWithActualPeers` and `setCurrentPeer`; the pure `fetchDecisionsGenesis` (DG:315-398), `selectTheCandidate`, `dropAlreadyFetched`, `selectThePeer`, `makeFetchRequest`, `dropAlreadyInFlightWithPeer` (DG:400-619) |
| `network/blockfetch_state.py` | the `GenesisFetchMode` branch of `fetchDecisionsForStateSnapshot` (`State.hs:254-263`); `getMonotonicTime` is the loop's `clock` |
| `network/blockfetch_decision.py` | `FetchDeclineConcurrencyLimit` carries a `FetchMode`, so it can carry `GenesisFetchMode` (D:219-227) |

```mermaid
flowchart TD
    S{"ChainSel starved at or after<br/>start + grace (10 s)?"} -- yes --> D["trace PeerStarvedUs, demote the CSJ dynamo,<br/>current peer to the back"]
    S -- no --> A
    D --> A["align PeersOrder with the live peers"]
    A --> C["selectTheCandidate: plausible, intersecting,<br/>the best one (the first on ties)"]
    C --> F{"blocks left to fetch?"}
    F -- no --> X1["AlreadyFetched to every peer in the race"]
    F -- yes --> P["selectThePeer: the first peer, in order,<br/>whose candidate holds the oldest missing block"]
    P --> X2["earlier peers: AlreadyFetched<br/>later peers: ConcurrencyLimit GenesisFetchMode 1"]
    P --> R["makeFetchRequest: drop in-flight blocks, trim to its candidate,<br/>fetchRequestDecision BulkSync with 0 concurrent peers"]
    R --> W["write PeersOrder: a new start time if nothing was in flight"]
```

- **Effects in Haskell's order.** With ChainSel starvation ongoing, the
  clock is read even when there is no current peer (DG:284-286). The
  `PeersOrder` is written only when there is a decision (DG:215-229). A
  starvation demotion with no request after it is therefore not kept, and
  the next iteration demotes the same peer again. vibe does the same.
- **Declines in `tell` order.** The result is the request first, then the
  declines in the order the `Writer` collected them. The peers after the
  chosen one are declined before any decline of the chosen peer itself.
- **The concurrency bypass is Haskell's.** `fetchRequestDecision` gets 0
  concurrent peers, which bypasses the limit only while
  `maxConcurrencyBulkSync` is at least 1, as in Haskell.
- **Two vibe-side constraints.** ChainSel's starvation time is a float of
  `time.monotonic()` seconds, while the loop's times are integer
  picoseconds. The decision converts the float exactly and floors it
  ([networking gaps](../../specs/gaps/networking.md)). `demoteCSJDynamo`
  must be synchronous, because the loop runs in its own thread. The node's
  current hook (`client_interface.demote_chain_sync_jumping_dynamo`) is
  `async`, so the decision refuses it with a `TypeError`. M7.7.15b and
  M7.7.16b bind the real synchronous `rotateDynamo`.

Tests:

- `packages/vibe-cardano/tests/network/test_blockfetch_decision_genesis.py`
  traces every function's branches by hand against the cited DG lines.
- `test_blockfetch_logic.py` runs network's own Genesis example properties
  (`prop_blockFetchStatic*Genesis` and `prop_terminateGenesis`, network
  `Test/Ouroboros/Network/BlockFetch.hs:78-87`) with the real fetch clients.
  It uses the Genesis variants of the trace properties, which accept only
  the longest candidate's blocks.
- `test_blockfetch_state.py` checks the dispatch and the 40 ms interval.
- `tests/conformance/network/test_fetch_decision_genesis_vectors.py`
  replays Haskell's own `fetchDecisionsGenesisM` from M7.0.16's
  `fetch-genesis` vectors: the decisions, traces, demotions and
  `PeersOrder` writes equal Haskell's on all 200 rows.

## Block-fetch logic and the client registries (m7.7.12a, VNODE-567)

The loop that runs the decision, and the registries that tie each peer's
fetch client to its chain-sync client and keep-alive client, are ports of
ouroboros-network (pin f4bf3dd0) `Ouroboros.Network.BlockFetch`,
`BlockFetch.State`, `BlockFetch.ClientRegistry` and `KeepAlive.Registry`.
They were a library until the m7.7.12c cutover, which starts them per
connection and deleted the legacy range tracker. This closes NET-7 (per-peer
candidates feed the decision loop and the registries), in library form since
m7.7.12a and on the running node since m7.7.12c; its devnet re-run is pending.

| vibe module | Haskell |
|---|---|
| `network/blockfetch_logic.py` | `BlockFetchConfiguration`, `GenesisBlockFetchConfiguration`, `blockFetchLogic` and its `fetchDecisionPolicy` projection (`BlockFetch.hs:136-252`); `defaultBlockFetchConfiguration` (cardano-diffusion `Configuration.hs:89-99`) |
| `network/blockfetch_state.py` | `fetchLogicIterations`, `fetchLogicIteration`, `fetchDecisionsForStateSnapshot`, `fetchLogicIterationAct`, `readStateVariables`, `FetchStateFingerprint`, `FetchStateSnapshot`, `PeersOrder`, `TraceDecisionEvent` (`BlockFetch/State.hs`) |
| `network/blockfetch_client_registry.py` | `FetchClientRegistry`, `bracketFetchClient`, `bracketSyncWithFetchClient`, `setFetchClientContext`, `readFetchClientsStatus`, `readFetchClientsStateVars` (`BlockFetch/ClientRegistry.hs`) |
| `network/keepalive_registry.py` | `KeepAliveRegistry` (`dqRegistry`, `keepRegistry`, `dyingRegistry`), `bracketKeepAliveClient`, `readPeerGSVs` (`KeepAlive/Registry.hs`); the GSV update of `keepAliveClient` (`KeepAlive.hs:111-133`) |
| `vibe-core: core/timer.py` | `registerDelay` and `timeout` (io-classes `MonadTimer.SI`); since M7.2.14 each takes an optional clock, `REAL_CLOCK` by default ([Simulated time](../../reference/testing.md#simulated-time-m7214)) |

```mermaid
sequenceDiagram
    participant L as fetchLogicIterations
    participant T as trigger TVars
    participant N as non-trigger TVars
    participant D as fetchDecisions (m7.7.10)
    participant V as per-peer FetchClientStateVars
    loop every iteration
        L->>L: registerDelay bulkSyncGracePeriod
        L->>T: atomically: current head, candidate heads, peer statuses, comparison fingerprint
        Note over L,T: check (fingerprint changed or grace expired), else retry until a trigger commits
        L->>N: fetched blocks, state vars, GSVs, fetch mode, max slot, starvation
        L->>D: peers in all three maps, in ascending peer order
        D-->>L: one decision per peer
        L->>V: addNewFetchRequest for each FetchRequest (declines are only traced)
        L->>L: fold the posted statuses into the fingerprint
        L->>L: sleep loopInterval - elapsed (10 ms Praos), never a negative amount
    end
```

```mermaid
sequenceDiagram
    participant K as keep-alive client
    participant S as chain-sync client
    participant F as fetch client
    participant R as FetchClientRegistry
    participant Q as KeepAliveRegistry
    K->>Q: bracketKeepAliveClient: wait until the old entry is gone, dq := defaultGSV
    F->>R: bracketFetchClient: wait for the context, the sync side, and Q
    F->>R: register state vars and status; put the start TMVar
    S->>R: bracketSyncWithFetchClient: take the start TMVar
    F->>F: run the block-fetch client
    S->>R: on exit: Shutdown to the fetch client, wait at most 300 s (1 s on an exception)
    F->>R: unregister (uninterruptible)
    K->>Q: on exit with a fetch client: mark dying, throwTo it, wait, then drop dq
```

- **The STM is real.** The loop and the brackets run on `vibe.core.stm`
  in OS threads, as Haskell's do in `IO`. `readStateVariables` retries
  until a trigger variable's fingerprint changes or the grace period ends,
  and reads the other variables after the `check`, so their writes do not
  wake it.
- **Peer order is `Map.toList`.** The snapshot hands the decision the peers
  present in the candidate, state and GSV maps in ascending `Ord` order,
  not insertion order. That order matters: `comparePeerGSV` is a stable sort
  over ties.
- **`uninterruptibleMask` waits.** The unregister waits (Haskell under
  `uninterruptibleMask_`) hold off an asynchronous exception until the wait
  ends and the cleanup has run, then raise it.
- **`throwTo` lands at the next bytecode.** A thread blocked in a C call
  sees the exception only when the call returns; the fetch and keep-alive
  threads sleep and wait in short slices (see the gaps page).
- **Genesis is not ported.** A Genesis fetch mode raises
  `NotImplementedError`; 11.2.4's Praos run never reaches it.

Tests: `packages/vibe-cardano/tests/network/test_blockfetch_logic.py`
transcribes `blockFetchExample1` and `blockFetchExample0`
(`tests/lib/Ouroboros/Network/BlockFetch/Examples.hs`): two real fetch
clients against `mockBlockFetchServer1`, a keep-alive and a chain-sync
stand-in per peer, and `blockFetchLogic` in its own thread, over Haskell's
`TestChainFork` generator. It checks `prop_blockFetchStaticNoOverlap`,
`prop_blockFetchStaticWithOverlap` (both Praos modes), the client-state and
in-flight trace properties, and `prop_terminate`
(`Test/Ouroboros/Network/BlockFetch.hs`). Because the threads are real,
the events are put in commit order before the in-flight property is
checked. `test_blockfetch_client_registry.py` transcribes
`unit_bracketSyncWithFetchClient` (all eleven steps and both deadlocks).
`test_blockfetch_state.py` covers each branch of `readStateVariables`,
the snapshot, the act, the loop's sleep and the timer.
`test_keepalive_registry.py` covers the keep-alive bracket and `readPeerGSVs`.
On the local machine one decision over a 30-block fork costs about 0.13 ms
for 2 peers and 0.8 ms for 10 (a measurement, not a gate). The live checks
(one peer at a time, no duplicate requests, a `MsgNoBlocks` range refetched
from the other peer, bytes in flight within the limits) are the cutover's
devnet checks against two Haskell nodes, pending.

## N2N initiator apps and the node kernel's fetch wiring (m7.7.12b, VNODE-567)

The second part of m7.7.12 puts the pieces of m7.7.8 (the chain-sync
client), m7.7.10 (the fetch decision) and m7.7.12a (the loop and the
registries) together the way the Haskell node does. It ports the client
half of consensus `mkApps`, the whole `mkBlockFetchConsensusInterface`, and
the block-fetch part of the node kernel. It was a library until the
m7.7.12c cutover, which runs it in the node. This closes CDB-12 (every peer's candidate is fetched from, not only the first
peer's) and NET-7 (per-peer candidates feed the decision and the
registries), both tested end to end over the real ChainSel, in library form
here and on the running node since m7.7.12c.

| vibe module | Haskell (ouroboros-consensus 88ae3dbc unless noted) |
|---|---|
| `node/n2n_apps.py` | `mkApps`, client half: `aChainSyncClient`, `aBlockFetchClient`, `aKeepAliveClient` (`Network/NodeToNode.hs:759-1112`); `ExpandedInitiatorContext` (ouroboros-network `Context.hs:22-28`) |
| `node/kernel_fetch.py` | the block-fetch part of `initInternalState` (`NodeKernel.hs:463-532`); the `NodeKernel.blockFetchLogic` thread (`NodeKernel.hs:372-381`); `stdBfcSaltIO` (`Node.hs:1042-1043`) |
| `consensus/miniprotocol/blockfetch/client_interface.py` | `ChainDbView`, `defaultChainDbView`, `mkBlockFetchConsensusInterface` (`MiniProtocol/BlockFetch/ClientInterface.hs:63-303`); `rotateDynamo`'s CSJ-disabled branches (`ChainSync/Client/Jumping.hs:908-947`) |
| `network/chainsync_client_state.py` | `viewChainSyncState` (`ChainSync/Client.hs:255-263`) |
| `vibe-core: multiplexer/thread_channel.py` | none (a runtime gap): network-mux hands each mini-protocol thread the mux's `Channel` (`Network/Mux.hs:850-917`) |

```mermaid
sequenceDiagram
    participant KA as keep-alive thread
    participant CS as chain-sync thread
    participant BF as fetch-client thread
    participant MX as connection mux loop
    participant BL as NodeKernel.blockFetchLogic
    participant DB as ChainSel (addBlockRunner)
    KA->>KA: bracketKeepAliveClient: dq := defaultGSV
    BF->>BF: bracketFetchClient: wait for the context, the keep-alive entry
    CS->>CS: bracketSyncWithFetchClient: wait to be started
    BF->>CS: start (registered state vars)
    CS->>CS: bracketChainSyncClient: handle in the collection
    CS->>MX: LoopChannel: FindIntersect, RequestNext
    MX-->>CS: RollForward: the candidate TVar grows
    KA->>MX: ping, pong: GSV sample into dqRegistry
    BL->>BL: readCandidateChains = viewChainSyncState csCandidate
    BL->>BF: addNewFetchRequest (one peer at a time)
    BF->>MX: RequestRange; blocks arrive
    BF->>DB: addFetchedBlock = addBlockAsync (punishment = mkPunishThisThread)
    DB-->>BF: invalid block: throwTo the fetch-client thread
    DB-->>BL: new selection (read through the ChainDB view)
```

- **One OS thread per app.** Each of a peer's initiator apps (three, four
  since M7.7.11b's tx-submission client) runs in
  an OS thread of its own, its protocol on a private asyncio loop under
  `resource_registry.asyncio_run`. The registries' brackets block the
  calling thread in STM and `throwTo` it, and `mkPunishThisThread` kills
  the thread that fetched an invalid block, so the clients cannot share a
  loop (VNODE-701). `asyncio_run` defers a `throwTo` while the loop runs and
  cancels the loop's main task instead, so the loop shuts down cleanly and
  the exception is raised when it returns. This thread model was decided
  by Elder (2026-12-26), as built, over one shared receive loop with the
  punishment and `throwTo` retargeted to asyncio tasks. It costs 3 threads
  and about 290 KiB of peak RSS per peer (measured locally at m7.7.12b; 4
  threads and about 544 KiB with M7.7.11b, below) plus one cross-thread hop
  per message; the devnet battery's `rss_per_peer.sh` re-checks the RSS per
  peer against its limit.
- **The mux stays where it is.** The connection's `Multiplexer` keeps its
  own loop; an app reaches its channel through `LoopChannel`, which runs
  each `send` and `recv` on the mux loop (`run_coroutine_threadsafe`) and
  cancels the mux-side task when the app's call is cancelled.
- **The order of the brackets is Haskell's.** `bracketSyncWithFetchClient`
  is outside `bracketChainSyncClient` (`NodeToNode.hs:813-818`), so every
  candidate has a fetch client; the fetch client registers only once the
  peer's keep-alive client has.
- **The interface is the whole `mkBlockFetchConsensusInterface`.** The
  candidates are each handle's `csCandidate`, the current chain is the one
  with slot times, `mkAddFetchedBlock` allocates the pipelining punishment
  per fetch client and hands each block to `addBlockAsync` without waiting
  for either promise. An invalid prefix always disconnects; an invalid
  block itself disconnects with pipelining off and is left to
  `mkForDiffusionPipelining` with it on. That function is a parameter: its
  Cardano instance is M7.4.25/M7.6.9's.
- **No CSJ.** `demoteChainSyncJumpingDynamo` is `rotateDynamo`. Its
  missing-peer and non-dynamo branches are no-ops; the dynamo branch exists
  only with CSJ on and raises.
- **Every block needs a slot time.** The fetch client calls
  `headerForgeUTCTime` on every block it receives. The stand-in
  chain-sync header checks (`UnvalidatedHeaderChecks`) give none, so the
  cutover needed a slot-time stand-in (built in m7.7.12d). Since M7.7.13
  the node's checks give every header its slot onset, and the stand-in is a
  test fake (`vibe.cardano.testing.fakes`).

Tests:

- `packages/vibe-cardano/tests/node/test_n2n_apps.py` runs the node under
  test of `tests/node/n2n_harness.py`: the real ChainSel over the storage
  TestBlock with its add-block runner, the kernel with its decision loop,
  and per peer the three apps on their threads over a real mux pair, whose
  other end serves a scheduled `NodeState` with the handlers of Haskell's
  peer simulator (`Test/Consensus/PeerSimulator/`). The tests are `can
  rollback` and `cannot rollback` (`Tests/Rollback.hs`), `ChainSync kills
  BlockFetch` (`Tests/LinkedThreads.hs`), a withholding first peer and an
  adversarial first peer on a shorter fork (CDB-12), no block requested
  from two peers and the in-flight accounting over both, an invalid block
  punishing the fetching thread only (pipelining off and on), keep-alive
  gating the fetch client, and teardown on `Terminate` leaving no thread
  and no pending channel call.
- `packages/vibe-cardano/tests/network/test_blockfetch_client_interface.py`
  covers each reader of the interface, the `mkAddFetchedBlock_` branches on
  a real fetching thread, `rotateDynamo`'s branches, the Cardano
  `getHeader` against Haskell's `Block_<Era>` and `Header_<Era>` goldens,
  and the kernel's `readFetchMode`.
- `packages/vibe-core/tests/multiplexer/test_thread_channel.py` covers
  `LoopChannel` over a real mux pair: order both ways, a cancelled `recv`
  and a closed client loop leaving no task on the mux loop, and a closed mux
  or mux loop ending a call with `MuxClosedError`.

Measurement (the local machine, the end-to-end harness, not a gate): five
threads per connected peer there, three of them the apps (the harness's
connection thread and per-peer supervisor are what the node's connection
layer replaces), and about 290 KiB of peak RSS per added peer from 1 to 10
peers. With a withholding first peer, the second peer's first block was
served 22-25 ms after it connected, which includes the registration
handshake, the intersection, the header and one 10 ms decision interval.

The cutover's deletions and its live checks are in
[the m7.7.12c section](#the-n2n-diffusion-cutover-m7712c-vnode-567) below.

## N2N initiator-side prerequisites (m7.7.12d, VNODE-756)

The third part of m7.7.12 builds, as a library, what the m7.7.12c cutover
needs on the initiator side beyond m7.7.12b, so that the cutover only
wires. It moves CDB-12 and NET-7 forward; they close on the running node at
m7.7.12c (next section). When this part merged, the running node was
unchanged: `node/peer_manager.py`'s legacy path and the C2 gates were untouched.

| vibe module | Haskell (ouroboros-network f4bf3dd0, ouroboros-consensus 88ae3dbc) |
|---|---|
| `node/n2n_connection.py` | `startProtocols` (`PeerSelection/PeerStateActions.hs:1149-1196`), `mkInitiatorContext` (:452-470), `peerMonitoringLoop` (:662-770), `deactivatePeerConnection` (:985-1033), `closePeerConnection` (:1048-1110); the `controlMessageBundle` (`ConnectionHandler.hs:364-368`); `runMiniProtocol` and the mux `monitor` (network-mux `Network/Mux.hs:600-660`, `:1003-1060`) |
| `network/control_message.py` | `ControlMessage`, `ControlMessageSTM`, `timeoutWithControlMessage` (`ControlMessage.hs:10-55`) |
| `network/connection_id.py` | `ConnectionId` and its `Ord` and `Hashable` (`ConnectionId.hs:22-46`); `Hashable SockAddr` (`Socket.hs:219-222`); hashable 1.5.1.0's `Word16`, `Word32`, tuple and generic-product instances; network 3.2.9.0's `HostAddress` and derived `Ord SockAddr` |
| `network/chainsync_slot_time.py` (replaced by `network/chainsync_header_checks.py` in M7.7.13) | `checkTime`'s `readLedgerState` (`ChainSync/Client.hs:1786-1830`) and `mkHeaderWithTime` (`HeaderValidation.hs:649-668`) |
| `ledger/eras/block.py` `register_header_decoders` | the Shelley-based `decodeNodeToNode` of `Header` (`Shelley/Ledger/Block.hs:347-357`, `Shelley/Node/Serialisation.hs:206-212`) |
| `node/kernel_fetch.py` `max_candidate_head_block_no` | none (vibe-only, forge gate 1; see below) |

```mermaid
stateDiagram-v2
    [*] --> Established: startProtocols Established (keep-alive)
    Established --> Hot: startProtocols Hot (chain-sync, block-fetch)
    Hot --> Deactivating: a hot app returns / write Terminate to hot
    Deactivating --> Warm: every hot app returned (PeerWarm)
    Warm --> Hot: start_protocols Hot (activatePeerConnection)
    Warm --> Closing: an established app returns / Terminate to all
    Deactivating --> Closed: spsDeactivateTimeout (300 s)
    Hot --> Closing: an established app returns / Terminate to all
    Established --> Closing: an established app returns / Terminate to all
    Closing --> Closed: every app returned, or spsCloseConnectionTimeout (120 s)
    Hot --> Closed: an app raises, or the mux ends
    Established --> Closed: an app raises, or the mux ends
    Closed --> [*]: cancel the apps still running, oldest first, then close the mux
```

- **The connection runner.** `InitiatorConnection` starts each app of
  `mk_initiator_apps` on a linked thread of a registry private to the
  connection, over a `LoopChannel` to its mux channel, with the context of
  its temperature. It runs the mux on its own thread when it is given an
  idle one, or takes the channels and the loop of a mux that runs
  elsewhere (the shape `StaticPeerConnector` uses since m7.7.12c). One STM wait watches the apps'
  outcomes and start requests, with no polling. Its outcomes are those of
  `peerMonitoringLoop` and the mux's `monitor`: an exception or the mux's
  end tears the connection down; a hot app's return deactivates; an
  established app's return closes; once every started app has returned, the
  connection ends. Ending it, the runner cancels the apps still running,
  oldest first and each waited for (at most 1 s, the registry's bound), and closes the mux after them, as
  `closeJobPool` cancels the mux's jobs (network-mux
  `Control/Concurrent/JobPool.hs:105-109`): an app blocked in `recv` ends
  with `AsyncCancelled`, never with the channel's `MuxClosedError`, since a
  network-mux channel does not fail when the mux stops (`Network/Mux.hs:902-916`;
  the order was the other way round until a CI run caught a fetch client
  ending with `MuxClosedError`). A finished deactivation leaves the connection warm, with
  no deactivate timeout left, and a later hot start request re-activates it
  on the same mux (`activatePeerConnection`, `PeerStateActions.hs:952-979`:
  `Continue` to the hot variable, the hot apps forked again). In Haskell the
  governor asks for that; vibe has none, so since m7.7.12c the runner asks
  itself after `returnPolicy`'s delay (`return_policy`, next section). The
  rest of peer selection's side (`PeerCooling`, the connection manager) is not
  ported. In the 7.7.12b harness this replaces
  the connection thread and the per-peer supervisor; the harness keeps only
  the peer's side (its mux and servers, on a loop of its own over an
  in-memory bearer that crosses the two loops).
- **The context.** `mk_initiator_context` gives `eicConnectionId` (a real
  `ConnectionId`, built from the socket since m7.7.12c), `eicControlMessage` (the temperature's
  `ControlMessageVar`), `eicIsBigLedgerPeer` and `PeerTrustable`.
  `ControlMessageBundle.terminate` writes the three variables in one
  transaction, as `closePeerConnection` does.
- **No 50 ms poll.** A `ControlMessageVar` is a `TVar` plus wake-ups for
  asyncio waiters. The block-fetch client's wait for a request registers
  the same event on the request variable and on the control message, and
  reads both in one transaction (`timeoutWithControlMessage`). The
  keep-alive app awaits `Terminate` on the variable. A plain callable still
  works, re-read every `CONTROL_MESSAGE_POLL`; nothing in the node passes
  one since m7.7.12c deleted the legacy path.
- **Throw-safe (M7.7.12f, lane S7).** The waiter lists of the control
  message and request variables are guarded by `MaskedLock`s; an app's
  codecs take no lock once the decoders are registered; an app's outcome
  is written in a masked `general_bracket` release (`forkJob'`'s masked
  handler); and `_close_mux` waits for the close on a `TVar` in STM, not on
  the close's future. A cancel, a punishment or a teardown can leave none
  of them held or skipped (`tests/node/test_throw_safe_network.py`).
- **The peer hash.** The fetch decision's tiebreak hashes the peer with
  `hashWithSalt`. `peer_hash_with_salt` (the kernel's default since this
  part) gives Haskell's hash of a `ConnectionId SockAddr`, and `Int` for
  the test peers. The IPv4 host is network's `HostAddress`, `ntohl` of the
  octets read as a little-endian word, as on every host the node is built
  for. The hash and the order were checked against 420 cases exported from
  Haskell by a new image, `vibe-node/peer-hash-traces:11.2.4-m77712d`
  (`infra/ledger-oracle/peer-hash-traces/`; IPv4, IPv6, Unix, edge salts
  and ports). In the 400 seeded cases the IPv4 addresses are in
  `192.0.2.0/24`, where only the last octet varies, so word order and octet
  order agree. The other 20 are loopback pairs in `127.0.0.0/8` that vary
  the second, third and fourth octets, so that the two orders disagree
  (`127.0.1.0` against `127.0.0.2`, `127.1.0.0` against `127.0.255.255`,
  and so on, at equal and different ports). Haskell orders all of them by
  the port, then the word, and an `Ord` over the octets fails the replay.
- **Slot times.** `SlotTimeHeaderChecks` keeps the stand-in's
  no-validation behaviour and gives each header its slot time: the
  intersection's ledger from `getPastLedger` (an error if the ChainDB has
  none, as in Haskell), then `mkHeaderWithTime` over its hard fork summary.
  Haskell reads the intersection and the ledger in one STM transaction;
  here they are two reads, so a missing ledger first re-runs the
  intersection, and only an unchanged chain is the error (a selection
  switch in between gives `NoLongerIntersects` or the new intersection's
  ledger, what the single transaction would have seen).
  The fetch client reads it as `headerForgeUTCTime`, so it no longer gets
  `None`. When the intersection's ledger cannot place the slot, the client
  runs `checkPreferTheirsOverOurs` and waits for our selection to move, as
  `readLedgerState` does (since m7.7.12c; before it `PastHorizonException`
  ended the peer's client). The in-future judgement and the ledger view
  with its forecast wait came with M7.7.13, which replaced
  `SlotTimeHeaderChecks` by the full checks
  (`network/chainsync_header_checks.py`, the chain-sync client section above):
  the slot time is now `judgeHeaderArrival`'s onset.
- **Strict headers.** The initiator codecs (`_cardano_codecs`) register the
  strict Shelley-era header decoders (TPraos `BHeader` for Shelley to
  Alonzo, Praos `Header` for Babbage and Conway). Registering again is a
  no-op, and one lock covers the check and the registration, since the
  runner forks chain-sync and block fetch at once and each builds its codecs
  (Haskell's codecs are pure values, with nothing to race). Byron's stays with `register_byron_codecs`. Since m7.7.12c `run_node`
  registers the block and header decoders at start-up, beside the Byron
  codecs, and `_cardano_codecs` registers the block decoders as well.
- **`chainSyncRng`.** `mk_initiator_apps` splits its generator once into a
  seed, and every peer's chain-sync client starts its time-limit draws from
  that seed, so every peer draws the same sequence, as Haskell's
  `chainSyncRng` (`NodeToNode.hs:796`, `:835-837`).
- **`chainSyncTimeouts` (m7.7.8b).** `mk_initiator_apps` takes
  `chain_sync_timeouts`, a function from `PeerTrustable` to the chain-sync
  time limits, as Haskell's `mkApps` takes `chainSyncTimeouts`
  (`NodeToNode.hs:785-787`). `a_chain_sync_client` applies it to the
  context's `eic_extra_flags` and hands the result to `chain_sync_client`
  (`NodeToNode.hs:840`). Without one it is
  `functools.partial(time_limits_chain_sync, 3373)`, the node's
  `timeLimitsChainSync llrnChainSyncIdleTimeout` (`Node.hs:700`); tests pass
  scaled limits there instead of monkeypatching the module, as Haskell's
  ThreadNet passes `waitForever` limits (`Test/ThreadNet/Network.hs:1118-1119`).
- **Forge gate 1's feed (Q5(b)).** `max_candidate_head_block_no` reads the
  largest head block number of the current chain-sync candidates, and
  `CandidatePeerTip` gives it in the gate's encoding (`0` for none). Since
  m7.7.12c the forge loop reads it, and it reads 0 until a peer's client is
  idling (next section). Unlike the legacy
  `peer_tip_block_no_tvar` it is not monotonic. It reads the headers
  peers have sent, not the `Tip` they announced. It stays unauthenticated
  until M7.7.13 or NET-15a (VNODE-644).

Tests:

- `packages/vibe-cardano/tests/node/test_n2n_apps.py`: the 7.7.12b
  scenarios, now through the runner, with `SlotTimeHeaderChecks` over the
  harness's real `getPastLedger` (since M7.7.13 the node's full header checks
  over the TestBlock's instances, `test_block_chain_sync_header_checks`). Teardown is two tests: a hot `Terminate`
  then a close (chain-sync ends with `AskedToTerminate`, block fetch with
  `MsgClientDone`, keep-alive running on until the close), and a close
  alone. In both the block-fetch fallback poll is set to an hour, and the
  peer's side checks that keep-alive sent `MsgDone`. The peer keeps its end
  open once its servers have returned, as a Haskell node's inbound governor
  keeps an idle connection for `protocolIdleTimeout` (5 s,
  `InboundGovernor.hs:479-498`, `:977-989`), so the runner closes the
  connection; a peer that closed at once raced keep-alive's last record. In
  the close alone, keep-alive's unregister kills a fetch client still
  registered, the mux's teardown follows, and keep-alive may be cancelled
  before its return is recorded, in Haskell too (`miniProtocolKilled`'s
  `cancelGroup`, `network-mux/src/Network/Mux.hs:547-579`); the test accepts that only
  after the fetch client's end. `MsgDone` reaches the peer in every
  branch: keep-alive's `send` has queued it before its `unregister` can
  start the kill, and the kill leaves the muxer to drain the egress queue
  (up to 2 s, `Mux.hs:547-556`). Once the runner returns, the harness waits
  for the peer's side to read the close and end by itself, as a remote node
  reads every byte ahead of the close; it used to cancel it, which lost an
  already written `MsgDone` on a loaded CI runner (M7.7.12e).
- `packages/vibe-cardano/tests/node/test_n2n_connection.py`: the runner's
  outcomes (contexts and channels, deactivate, close, an exception, the
  teardown's order (every app still running cancelled, oldest first,
  before the mux is closed, read at a fake mux's close), the mux's end, the deactivate timeout and its end once the hot apps are done,
  the close timeout, re-activating a warm connection, a held temperature
  started from another thread, a mux that runs elsewhere),
  `mkInitiatorContext`, the one-transaction `terminate`, the control-message
  wake-ups (one per write, no sleep), the `chainSyncRng` split, the six
  Shelley-based `CardanoNodeToNodeVersion2` header goldens through the
  initiator codecs, a header with junk inside its tag-24 payload, the
  codecs built from four threads at once, the kernel's default peer hash,
  and the Q5 read.
- `tests/conformance/network/test_peer_hash_vectors.py`: the ConnectionId
  hashes and order against the Haskell export, and the fetch decision's
  tiebreak through them.
- `tests/conformance/consensus/test_chainsync_slot_time_vectors.py`: the
  slot time against the 3.17a era-history vectors: the 300 generator
  summaries (11,872 slots, `PastHorizonException` exactly where Haskell's
  query was past the horizon), and the six devnet ledger snapshots end to
  end through `cardano_slot_time_header_checks` (since M7.7.13 the node's
  `ChainSyncHeaderChecks`); and the intersection
  re-read when the ledger is missing (unchanged chain, no longer
  intersecting, a moved intersection).

Measurement (the local machine, the end-to-end harness, not a gate): six
threads per connected peer in the harness: the three apps, the
connection's thread, the node's mux thread, and the peer simulator's
thread. About 340 KiB of peak RSS per added peer from 1 to 10 peers.
In the node, the connection thread is the one that runs the connection
today, and the mux thread is needed only when the runner owns the mux.

With M7.7.11b's tx-submission client (2026-12-29, the same harness, the
median of 7 runs each): seven threads per connected peer (the four apps plus
the same three), against six with the three apps of M7.7.12c the same day,
and about 544 KiB of peak RSS per added peer against 450 KiB: the fourth
thread costs about 94 KiB per upstream peer here. In the node a peer costs
its four app threads and its `Connection` thread; the devnet battery's
`rss_per_peer.sh` measures the live node against a limit of 1952 KiB per
peer (544 KiB, plus the 384 KiB minimum in-flight high watermark, plus one
1 MiB pymalloc arena).

On the devnet the live node measured well under the harness figure: the C2
follow-up battery's `rss_per_peer.sh` step (2026-12-30, vibe at 5e0d886d,
two Haskell 11.2.4 upstream peers) found 303 ± 149 KiB of VmRSS per
upstream peer and 6 threads per peer, of them the 4 app threads, against
the harness's 544 KiB and the 1952 KiB limit.

## The N2N diffusion cutover (m7.7.12c, VNODE-567)

The fourth part of m7.7.12 makes the three libraries above the running node's
outbound path and deletes the legacy one. It is a C2-train cutover: after the
ChainDB (M7.6.9) and the mempool (M7.8.9), before the tx-submission outbound
(M7.7.11b), which runs on the same per-connection runner.

```mermaid
sequenceDiagram
    participant Run as run.py (_start_node_threads)
    participant K as NodeKernel.blockFetchLogic
    participant SP as StaticPeerConnector (vibe-receive loop)
    participant C as Connection thread
    participant A as app threads (chain-sync, block-fetch, keep-alive)
    participant Peer as remote node
    Run->>K: init_cardano_block_fetch_kernel, start_block_fetch_logic
    Run->>SP: static_peers(config), mk_initiator_apps(kernel, rng)
    SP->>Peer: TCP connect, handshake on the bearer
    SP->>SP: ConnectionId from the socket, mux, nodeToNodeProtocols budgets
    SP->>SP: duplex: launch_responder_bundle (servers, tx-submission inbound)
    SP->>C: fork_linked_thread (one per connection)
    C->>A: InitiatorConnection.run: established, then hot apps
    A->>Peer: FindIntersect, RequestNext (pipelined), keep-alive
    K->>A: fetch requests (one peer at a time)
    A->>Peer: RequestRange
    A->>A: addBlockAsync (ChainSel on its own thread)
    A-->>C: a chain-sync result: warm, re-promoted after returnPolicy's delay
    A-->>C: an exception: the connection ends
    C-->>SP: a ShutdownNode outcome: re-raised (the node ends); else: redial after the delay
```

| vibe | Haskell (ouroboros-network f4bf3dd0, ouroboros-consensus 88ae3dbc) |
|---|---|
| `node/run.py` `_start_node_threads`: the kernel, `start_block_fetch_logic`, `mk_initiator_apps`, the receive thread | `initNodeKernel` (`NodeKernel.hs:229-240`, the `blockFetchLogic` thread at :372-381) and the diffusion layer running `mkApps` (`Network/NodeToNode.hs:759-793`) |
| `node/kernel_fetch.py` `init_cardano_block_fetch_kernel`, `cardano_chain_comparison` | `mkBlockFetchConsensusInterface` with the Cardano block's `SelectView` and `ChainOrderConfig` (`MiniProtocol/BlockFetch/ClientInterface.hs`), `mkPunishThisThread` (`InvalidBlockPunishment.hs:49-53`) |
| `node/static_peers.py` `StaticPeerConnector`, `static_peers` | the governor's local and public roots with the peer state actions (`withPeerStateActions`, `PeerStateActions.hs:592-620`); `isPeerTrustable` (`LocalRootPeers.hs:46-54`); the cold-peer retry (`EstablishedPeers.hs:463-467, 521-530`), the `connections` monitor's re-promotion and redial delays with `aFuzz` and `rFuzz` (`Governor/Monitor.hs:114-190`), `repromoteErrorDelay` and `policyClearFailCountDelay` (`Diffusion/Policies.hs:82-83, 146-171`) |
| `node/n2n_connection.py` `node_to_node_return_policy`, `return_policy` | `returnPolicy` (`Node/ExitPolicy.hs:24-37`) |
| `node/static_peers.py` `shuts_down_node` | `consensusRethrowPolicy`'s `ShutdownNode` cases (`Node/RethrowPolicy.hs:50-144`); every other exception `ShutdownPeer` |
| `node/n2n_trace.py` | the `BlockFetch` decision and client-state tracers and the chain-sync client tracer |
| `kernel_fetch.CandidatePeerTip`, gated on `cs_idling` | none (forge gate 1, vibe-only; [FORGE-6](../../specs/gaps/block_production.md#forging-the-forge-loop-skips-slots-that-haskells-forge-loop-checks)) |

What changes on the running node:

- **Every peer is followed.** Each dialled peer runs its own chain-sync,
  block-fetch and keep-alive clients on their own threads, and one decision
  thread fetches from one peer at a time (CDB-12, NET-7). The legacy path ran
  chain-sync against the first peer only.
- **The peers.** `static_peers(config)` is every peer of `NodeConfig.peers`
  (local roots, public roots, bootstrap peers), trustable only for a local
  root marked trustable. The retry timing is the governor's, with its fuzz
  drawn from the node's peer-selection RNG (`Governor/Monitor.hs:114-190`,
  `EstablishedPeers.hs:463-467, 521-530`, `Diffusion/Policies.hs:146-171`).
  A failed connect waits `5 · 2^min(n−1, 5)` s ± 2 s. An established
  connection that ends waits its `RepromoteDelay` (10 s when an app raised,
  `returnPolicy`'s value when chain-sync returned) plus 0.1 to 4 s. A
  connection gone warm is re-promoted after `returnPolicy`'s delay plus 0.1
  to 10 s. The fail count clears once a connection has been hot for 120 s.
  The log lines `Peer <host:port> connecting` and
  `Peer <host:port> connected (v<n>, magic <m>)`, which the devnet scripts
  read, are unchanged.
- **The budgets.** Every direction has the `nodeToNodeProtocols` ingress
  budget, the block-fetch initiator's 23,083,962 bytes included.
- **Punishment.** An invalid block ends the sender's fetch-client thread, and
  so its connection, by `mkPunishThisThread`.
- **Failures.** An initiator app's exception that `consensusRethrowPolicy`
  calls `ShutdownNode` (a storage failure, a closed ChainDB, the clock moving
  back) ends the node; any other failure, a plain `OSError` included, ends
  only the connection. A responder's exception is not classified yet: it
  ends only the connection (the rethrow-policy gap entry).
- **Duplex responders.** An outbound connection that agreed duplex runs the
  responder bundle with the node's mempool, so the tx-submission inbound runs
  on it, as Haskell runs it on every duplex connection.
- **Forge gate 1** reads `CandidatePeerTip`: 0 until a peer's chain-sync
  client is idling, then the highest candidate head. The forge loop's
  `block_received_event` is kept but nothing sets it any more.
- **No outbound tx-submission initiator** until M7.7.11b; Haskell's responder
  starts on demand, so a Haskell peer saw no error. Since M7.7.11b each
  outbound connection runs it as its fourth app thread.

Recorded in the gap documents: no governor and no outbound bind (the
[static-peers entry](../../specs/gaps/networking.md#networking-no-peer-selection-governor-connection-manager-or-inbound-governor-static-peers-only)),
the runner's re-promotion, the rethrow policy on the initiator apps only, the
wall-clock slot for the fetch mode (fixed once M7.3.17b merged: the kernel
reads the hard-fork `BlockchainTime`), and vibe's log lines for the client
traces (the networking gaps' deliberate deviations), gate 1's feed
(FORGE-6), and Byron candidates now ending the node where the legacy path
dropped their blocks (the Byron entry).

Deleted, the checklist of the 7.7.12b and 7.7.12d parts ticked off:

- `node/peer_manager.py`: `_fetch_ranges`, `_run_range_builder`,
  `_RolledBack`, `_RangeTracker`, the shared range and block queues, the
  shared and inline block processors, `_DecodingBlockSink`,
  `_CloseConnectionPunishment`, `_nonce_worker`, `_chain_sync_peer`, the
  `run_chain_sync` callbacks, `peer_tip_block_no_tvar` and its `near_tip`
  reads, and the `max_ingress_size = 0` override; its connect, handshake,
  backoff and teardown moved to `node/static_peers.py`.
- `node/run.py`: `known_points`, the peer-tip `TVar` and the `PeerManager`
  plumbing.
- `network/chainsync_protocol.py` and `network/blockfetch_protocol.py`: the
  legacy clients (`ChainSyncClient`, `run_chain_sync`, `BlockFetchClient`,
  `run_block_fetch_pipelined`) and servers (`run_chain_sync_server`,
  `ChainProvider`, `run_block_fetch_server`, `BlockProvider`); the states,
  limits, messages and codecs stay.
- `network/handshake_protocol.py`: every helper except `peer_sharing_enabled`.
- `VIBE_STRICT_SYNC` in the preview compose files (nothing read it).
- The tests that tested only these; their other coverage moved to the M7
  clients and servers.

The cutover gate, `packages/vibe-cardano/tests/network/test_n2n_cutover_manifest.py`,
scans the product code with the ChainDB cutover's scanner and fails if any of
these comes back. Since M7.7.11b it also fails if the legacy tx-submission
client (`network/txsubmission_protocol.py`) comes back, and checks that the
runner starts the tx-submission client with the hot protocols.

Tests: `packages/vibe-cardano/tests/node/test_kernel_cardano.py` (the Cardano
kernel over Haskell's devnet ImmutableDB, the HFC chain comparison against the
Haskell-exported fetch-decision vectors, the consistent chain-sync view, the
idling gate), the rewritten `test_resilience.py` and
`test_outbound_n2n_connection.py` (the retry delays against Haskell's formula,
the rethrow split, the budgets and the socket `ConnectionId` over a real
socket), `test_n2n_connection.py` (re-promotion per result), `test_node_boot.py`
(the `NodeKernel.blockFetchLogic` thread) and `test_two_node_loopback.py` (two
node processes over TCP: the second syncs to the first's tip, and with two
upstream peers no block is requested from both).

Pending, the devnet checks against two Haskell 11.2.4 nodes (under the devnet
lock): one peer fetching at a time with no duplicate requests (LIVE-1, from the
INFO fetch traces of `node/n2n_trace.py`); a `MsgNoBlocks` range refetched from
the other peer (LIVE-10); bytes in flight within the watermarks with the
budget on; `scenario.sh relay-bridge` passing and `--all` at 6 of 6;
`killcycle.sh` and `n2n_both_ways.sh` within their budgets under the new retry
delays; `tipmon-check.sh` agreement; RSS per upstream peer against the memory
gate (`memsoak.sh`); `run_f_one.sh` with a producer restart; no
`ExceededTimeLimit` or mux errors in the Haskell logs; two
`capture_blockfetch_client.py --client vibe` captures; and the vibe side of
`chainsync_pcap.sh`. No driver exists yet for CDB-12 with a withholding or
forked first peer on the devnet (`producer-partition` is the live proxy and
the n2n_harness test the withholding proof) or for a live fetch-decision
differential.

## Library Recommendations
*To be populated during Phase 1 analysis (M1.8)*

## Test Strategy
*To be populated during Phase 1 analysis (M1.8)*

## Phase Assignment
**Implementation Phase:** 2
