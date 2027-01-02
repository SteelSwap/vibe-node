# Networking / Multiplexer

## Overview
TCP connections, Ouroboros multiplexer, bearer abstraction. The networking layer provides the transport that all miniprotocols ride on.

## Governing Specs
| Spec Source | Key Sections |
|-------------|-------------|
| ouroboros-network design docs, network spec | See [specs index](../../specs/index.md) |

## Haskell Package Structure
network-mux (248 functions), ouroboros-network-framework (671 functions), ouroboros-network-api (189 functions). Key namespaces: `Network.Mux`, `Ouroboros.Network.Socket`, `Ouroboros.Network.ConnectionManager`.

## Module Decomposition
- TCP bearer
- Multiplexer (ingress/egress)
- Connection manager
- Peer discovery
- Handshake negotiation

## Multiplexer (M7.7.2, VNODE-446)

`vibe.core.multiplexer` is a port of `network-mux` at the ouroboros-network
pin (f4bf3dd0). Each part maps to a Haskell function:

| vibe-node | Haskell (`network-mux/src/Network/Mux/`) | Behaviour |
|-----------|------------------------------------------|-----------|
| `egress.channel_send` | `Mux.hs` `muxChannel` send (:868-890) | append to the protocol's Wanton while it holds less than 0x3ffff bytes; queue one demand only when the Wanton was empty |
| `egress.process_single_wanton` | `Egress.hs` (:288-325) | one SDU of at most `sduSize` per demand, the rest re-queued at the back: round-robin across protocols |
| `egress.build_batch` / `muxer` | `Egress.hs` (:177-286) | batches of at most 100 SDUs or 131,072 bytes, one bearer write per batch |
| `ingress.dispatch_sdu` / `demuxer` | `Ingress.hs` `demuxer` (:104-161) | a byte queue per (protocol, direction) counting the 8-byte header; unknown protocol, initiator-only, unexpected ingress and queue overrun fail the whole mux |
| `segment.decode_sdu_header` | `Codec.hs` `decodeSDUHeader` (:70-99) | fewer than 8 bytes and a zero length are `SDUDecodeError` |
| `Bearer` | `Bearer.hs` `makeSocketBearer` (:79-87) | SDU size 12,288, batch size 131,072 for both node-to-node and node-to-client |
| `Multiplexer.run` | `Mux.hs` (:637-660) | a demuxer or muxer failure closes every channel and the bearer |
| `MiniProtocolChannel.close` | `Mux.hs` `withJobPool` (:280-290) | closing a channel wakes a `send` blocked at the soft limit, which raises `MuxClosedError`: Haskell cancels the job that holds it when the mux ends |
| `MiniProtocolChannel.run_mini_protocol`, `JobPool`, `MiniProtocolCompletion` | `Mux.hs` `runMiniProtocol` (:930-1060), `miniProtocolJob` (:321-396), `withJobPool` (:280-290), `Control/Concurrent/JobPool.hs` (:69-109) | each run is a job of the mux: it starts by its start mode, and at a clean end a `StartEagerly` direction with bytes left is `UnexpectedIngress`, the direction goes idle and the run's remainder is pushed back to the front of its ingress queue (`IngressQueue.push_back`, `pushBackIngressQueue`); a run that throws fails the mux; when the mux ends the runs still going are cancelled, oldest first, before the channels close, and their completions answer `MuxShutdown`, also for a run cancelled before its first step (`completionAction`, :992-1003) (M7.7.4d) |
| `MiniProtocolChannel.start`, `OnDemandStart` | `Mux.hs` `runMiniProtocolSTM` (:930-990), the monitor's `EventStartOnDemand` / `EventStartOnDemandAny` (:581-606, 694-803) | a responder run starts on its first SDU; a `StartOnDemandAny` one (keep-alive) also when any `StartOnDemand` one of the mux starts; a start of a direction that is not idle is `ProtocolAlreadyRunning` (M7.7.4c, see [responders start on demand](miniprotocols-n2n.md#responders-start-on-demand-m774c-vnode-460)) |

What is not ported yet is listed in the gap entry
[M7.7.2: mux pieces not yet ported](../../specs/gaps/networking.md#networking-m772-mux-pieces-not-yet-ported).
The ingress limits are per channel. Since M7.7.4a every node-to-node connection
registers the `nodeToNodeProtocols` budgets after the handshake
(`network/node_to_node.py`, see
[the protocol set of a connection](miniprotocols-n2n.md#the-protocol-set-of-a-connection-m774a-vnode-671));
the node-to-client registrations still set none.

### Adversarial-peer harness

`tests/conformance/network_oracle/` holds a raw N2N peer (`mux_peer.py`, standard library
only) that handshakes and then writes any SDU bytes. The same scripts run
against vibe-node's real listener and against a Haskell node:

- `test_mux_teardown.py` runs the scripts (unknown mini-protocol, a keep-alive
  ingress flood, a zero-length SDU, peer sharing that was not agreed, a
  responder-direction SDU on an initiator-only connection, a second handshake
  after the handshake, and a valid keep-alive control) against
  vibe-node's listener, against vectors recorded from a Haskell 11.2.4 node by
  `capture_mux_teardown.py`, and against a live Haskell node given by
  `VIBE_HASKELL_N2N`.
- `pcap_sdus.py` reads a capture SDU by SDU with Haskell's codec rules;
  `test_pcap_sdus.py` checks vibe-node's egress through it.

Later network modules (7.7.3, 7.7.4, 7.7.7, 7.7.9, 7.7.13) add their scripts
to `mux_peer.SCRIPTS`.

## Topology file (M7.2.10a, VNODE-665)

`vibe.cardano.node.topology` reads `topology.json` as cardano-node 11.2.4
does. `read_topology_file` ports `readTopologyFile`
(`cardano-node/src/Cardano/Node/Configuration/TopologyP2P.hs:52-143`) with the
aeson instances it uses (`FromJSON NetworkTopology`, `LocalRootPeersGroup`,
`RootConfig`, `RelayAccessPoint`, `PeerAdvertise`, `PeerTrustable`,
`UseLedgerPeers` and `UseBootstrapPeers`). The instances sit in the
implementation module `vibe.cardano.node.topology_json`, which the contract
imports lazily, as Haskell keeps them in its orphan-instances modules. `producer_addresses` ports
`producerAddresses` (`ouroboros-network/lib/Ouroboros/Network/Diffusion/Topology.hs:94-125`),
and `is_valid_trusted_peer_configuration` ports
`isValidTrustedPeerConfiguration`
(`cardano-diffusion/lib/Cardano/Network/Diffusion/Topology.hs:19-40`).

```mermaid
flowchart LR
    file["topology.json"] --> read["read the file<br/>(IOException text)"]
    read --> decode["eitherDecode<br/>(handlerJSON + aeson error)"]
    decode --> trusted{"bootstrapPeers: []<br/>and no trustable root?"}
    trusted -- yes --> refuse["handlerBootstrap"]
    trusted -- no --> warn["BP and Genesis advice traces"]
    warn --> adjust["peerSnapshotFile relative<br/>to the topology file"]
    adjust --> genesis{"Genesis mode and<br/>bootstrap peers?"}
    genesis -- yes --> drop["warn, DontUseBootstrapPeers"]
    genesis -- no --> nt["NetworkTopology"]
    drop --> nt
    nt --> pa["producer_addresses:<br/>local groups + public roots"]
```

The 11.2.4 binary shows how it reads a file. Its `NetworkConfig` startup
trace (`Run.hs:366-376`) is `producerAddresses` of what `readTopologyFile`
returned. `python -m vibe.tools.oracle.topology_oracle` starts the release
binary from the `infra/haskell-oracle` image once for each of 89 topologies:
the mainnet, empty-P2P, preview and devnet files, every field and default,
and 50 refusals. It freezes the traces and the refusal texts in
`tests/conformance/vectors/node/topology/network_config.json`.
`packages/vibe-cardano/tests/node/test_topology.py` rebuilds each file, renders
vibe's result with the trace's `ToJSON` instances and compares the two field
for field. The measured behaviour that is easy to get wrong:

- A `port` that is missing, `null`, a string, fractional or outside `Int`
  does not refuse the file: the access point becomes an SRV domain
  (`parseMaybe`, `RelayAccessPoint.hs:69-73`). Ports wrap modulo 65536
  (70000 is 4464, -1 is 65535).
- Domains get a trailing `.`. An address is read with iproute's `Read IP` on
  its UTF-8 bytes taken as Latin-1, so `"192.0.2.4 "` is an address, while
  `"::2"` followed by U+00A0 is a domain.
- `0.0.0.0` and `::` refuse the file (`is not a valid destination address`).
- The `localRoots` errors carry no `.localRoots` in their aeson path
  (`Error in $[0]: ...`). A bad `valency` with no `hotValency` reports
  `key "hotValency" not found` (`<|>`).
- The maps follow Haskell's `Ord RelayAccessPoint`: domains, then SRV
  domains, then addresses. An IPv4 address equals its IPv4-mapped IPv6 form.
  Within one root, a repeated access point keeps its last spelling. Across
  public roots the first root wins (`Map` union is left-biased).
- `useLedgerAfterSlot` 0.25 is `After 0` and 2^64 + 5 is `After 5`. A
  repeated JSON key keeps its first value.
- In Genesis mode any `bootstrapPeers` value is dropped with a warning,
  but only after an empty list with no trustable local root has been refused.

The block-producer advice (`TopologyP2P.hs:66-87`) is checked against
transcribed expectations only, because the node reads its keys before the
topology. Three JSON syntax-error texts are strict xfails (gap
[topology file: aeson's JSON syntax error texts](../../specs/gaps/networking.md#networking-topology-file-aesons-json-syntax-error-texts)).
Their port is M7.2.10c (VNODE-677), held off: it changes error text only.

### The node reads it (M7.2.10b, VNODE-588)

`python -m vibe.cardano.node run` reads `--topology` where `runNode` does
(`cardano-node/src/Cardano/Node/Run.hs:366-382`): after the genesis files and
the leader credentials (`mkConsensusProtocol`, `:208-214`) and before
`Node.run` opens the database (`:496`). The `VIBE_PEERS` variable is gone.

```mermaid
sequenceDiagram
    participant M as __main__.main
    participant T as topology.read_topology_file_or_error
    participant R as run_node
    M->>M: configuration, VRF key check, genesis files, credentials
    M->>T: readTopologyFileOrError (Run.hs:370)
    alt Left text
        T-->>M: TopologyFileError
        M-->>M: "vibe-node: ...TopologyP2P.readTopologyFile: ...", exit 1, no database
    else NetworkTopology
        T-->>M: NetworkConfigUpdate* traces, topology
        M->>M: NetworkConfig trace (Run.hs:371-376), peer-sharing BP warning (:377-382)
        M->>M: topology_peers: local roots, public roots, bootstrap peers
        M->>R: NodeConfig(peers, topology)
    end
```

- `read_topology_file_or_error` ports `readTopologyFileOrError`
  (`TopologyP2P.hs:145-150`). A refused file stops the node with exit status 1,
  and the line printed is 11.2.4's with `cardano-node: ` read as `vibe-node: `
  (GHC's `CallStack` lines are not printed). Checked for all 50 recorded
  refusals through `main`; the three JSON syntax-error texts stay strict xfails
  (M7.2.10c). The `--database-path` directory is never created.
- `read_network_topology` emits the `NetworkConfigUpdateWarning`/`Info` traces
  of `readTopologyFile` at their severities, then `NetworkConfig` in its
  `forMachine` form, then the peer-sharing block-producer warning when
  `PeerSharing` is enabled on a node with a protocol file. For every Praos
  topology 11.2.4 accepted, the traces equal the recorded ones.
- `topology_peers` is the static peer list that stands in for the
  peer-selection governor (gap
  [static peers only](../../specs/gaps/networking.md#networking-no-peer-selection-governor-connection-manager-or-inbound-governor-static-peers-only)).
  It takes each local-root group's access points in `Map` order, then the
  public roots, then the `bootstrapPeers` when `UseBootstrapPeers`. Each peer
  is dialled once under Haskell's `Eq RelayAccessPoint`, so `192.0.2.1` and
  `::ffff:192.0.2.1` are one peer. An address is dialled as `show ip`. A
  domain is dialled without aeson's trailing `.`, because glibc's resolver does
  not match `/etc/hosts` names (Docker `extra_hosts`) that end in one
  (measured in a Debian 12 container, glibc 2.36). SRV access points are
  skipped with a warning. Local roots with `behindFirewall` are dialled, where
  Haskell only reuses their inbound connection (`InboundConnectionNotFound`,
  ouroboros-network `ConnectionManager/Core.hs:1390-1397`); vibe has no
  duplex-connection reuse (same gap). A stock preview or mainnet topology has
  empty roots, so its bootstrap peers are the only peers.
- `NodeConfig.topology` keeps the `NetworkTopology` (valencies, trustable
  flags, ledger-peer setting, snapshot path) for the diffusion and peer
  modules.

The devnet's vibe services (`vibe-node`, `vibe-uv-standin`, `vibe-relay`) all
pass `--topology /env/node-data/node3/topology.json`, whose two local roots are
`haskell-node-1:3001` and `haskell-node-2:3001`. The devnet runs of
2026-12-25 checked it:

- **Pool 3** (`run_f_one.sh`): vibe dialled only those two roots and
  connected once to each. It retried with backoff while the Haskell nodes
  came up. `test_devnet_topology_dial.py` passes on its log, and both
  Haskell nodes adopted pool 3's blocks as their tip (73 and 76 times).
- **The stand-in** (`memsoak.sh STANDIN=1`, 15 minutes): it connected to
  both roots, and tipmon saw it agree with them as often as they agree with
  each other: 974 of 990 rounds against the control's 976. The only rounds
  not shared with the control are two at start-up. Both classes miss
  tipmon's strict all-rounds rule, for the same reasons: start-up rounds
  past its 10 s grace, and three fork races.

Not ported, all start-up or connectivity only:

- the start-up peer-snapshot read and its fatal refusals
  (`updateLedgerPeerSnapshot`, `Run.hs:388-395`, `:742-790`), which stop 11.2.4
  on the stock mainnet topology in Genesis mode (the `mainnet-genesis` golden);
- the `SIGHUP` topology re-read (`updateTopologyConfiguration`,
  `Run.hs:436-444`, `:710-738`);
- SRV lookups (`RelayAccessSRVDomain`).

## Ledger peer snapshot codec (M7.8.13a)

`network/peer_selection/ledger_peers/type.py` mirrors
`Ouroboros.Network.PeerSelection.LedgerPeers.Type` and
`network/peer_selection/relay_access_point.py` mirrors the `LedgerRelayAccessPoint` part of
`Ouroboros.Network.PeerSelection.RelayAccessPoint` (ouroboros-network f4bf3dd0). They hold the
CBOR only: `LedgerBigPeerSnapshotV23`/`LedgerAllPeerSnapshotV23` with `encodeLedgerPeerSnapshot`/
`decodeLedgerPeerSnapshot` (`Type.hs:252-381`) and the relay codec (`RelayAccessPoint.hs:245-295`),
which the `GetLedgerPeerSnapshot` LocalStateQuery result needs
([miniprotocols-n2c](miniprotocols-n2c.md#shelley-blockquery-results-m7813a)). Ledger peer
selection itself, and reading a peer snapshot file at start-up, are not ported here.

## The trusted-state rule (M7.7.17a, VNODE-798)

Part of [Genesis mode](../genesis-mode.md). The Genesis State Machine leaves
PreSyncing only while the node is in a *trusted state*, the Honest Availability
Assumption signal (consensus `NodeKernel.hs:324-330`). In Haskell the Cardano
peer-selection governor computes it on every iteration and writes it to the node
kernel's `varOutboundConnectionsState` when it changes. vibe has no
target-driven governor yet, so this part ports the rule and the write as a
library, `network/peer_selection/governor/outbound_state.py`; M7.7.17b feeds it
from vibe's peer connector, and M7.7.18 supplies the big ledger peers its
Genesis row counts. The running node does not call it yet.

```mermaid
flowchart TD
  A["readAssociationMode<br/>CGT:179-203"] -->|"no ledger peers, no peer sharing,<br/>no or empty bootstrap list"| LRO["LocalRootsOnly"]
  A -->|otherwise| UNR["Unrestricted"]
  LRO --> R1{"established ⊆<br/>trustable local roots?"}
  UNR -->|"UseBootstrapPeers"| R2{"established ⊆ bootstrap ∪ trustable,<br/>and an active bootstrap peer?"}
  UNR -->|"no bootstrap, PraosMode"| U["UntrustedState"]
  UNR -->|"no bootstrap, GenesisMode"| R3{"active big ledger peers<br/>≥ MinBigLedgerPeersForTrustedState?"}
  R1 -->|yes| T["TrustedStateWithExternalPeers"]
  R2 -->|yes| T
  R3 -->|yes| T
  R1 -->|no| U
  R2 -->|no| U
  R3 -->|no| U
```

| Haskell (ouroboros-network f4bf3dd0) | vibe |
|---|---|
| `OutboundConnectionsState` (cardano-diffusion `api/lib/Cardano/Network/PeerSelection/LocalRootPeers.hs:8-20`) | `OutboundConnectionsState` |
| `AssociationMode` (`Ouroboros/Network/PeerSelection/Governor/Types.hs:725-744`) | `governor/types.py`: `AssociationMode` |
| `readAssociationMode` (cardano-diffusion `PeerSelection/Governor/Types.hs:179-203`) | `read_association_mode`, an STM action over the topology's `useLedgerPeers` |
| `outboundConnectionsState` (`PeerSelection/Governor/Types.hs:59-118`) | `outbound_connections_state` |
| `trustableKeysSet` (`PeerSelection/State/LocalRootPeers.hs:56-64`) | `trustable_keys_set` |
| the view's sets (`peerSelectionStateToView`, `Governor/Types.hs:1300-1320`; `mkViewExtraPeers`, `ExtraRootPeers.hs:83-104`) | `outbound_state_view` |
| the node's `updateOutboundConnectionsState` (consensus `Node.hs:621-625`) | `update_outbound_connections_state`: writes only on change |

Details that are easy to get wrong:

- **"Established" excludes big ledger peers.** The subset checks read
  `viewEstablishedPeers`, which is the established set minus the established big
  ledger peers (`Governor/Types.hs:1315, 1319`). An established big ledger peer
  never makes a LocalRootsOnly or bootstrap node untrusted.
- **Any `UseLedgerPeers` is Unrestricted**, even one whose `useLedgerAfterSlot`
  is not reached yet, and a relay has peer sharing on by default (cardano-node
  `POM.hs:949-955`). So a LocalRootsOnly node needs both off explicitly.
- **The bootstrap row is Praos-only in practice.** It applies in every mode, but
  cardano-node's topology parse drops `bootstrapPeers` in Genesis mode
  (`TopologyP2P.hs:104-108`).
- **An Unrestricted Praos node with no bootstrap peers is never trusted**
  (`Governor/Types.hs:107-108`), so its GSM never leaves PreSyncing. M7.3.19c must
  reproduce that, not fix it, and does: the GSM waits for the kernel's outbound
  connections state, which the governor keeps `UntrustedState` for such a topology (M7.7.17b).

Evidence: `packages/vibe-cardano/tests/network/peer_selection/test_outbound_state.py`,
hand-traced from the lines above (not Haskell answers). The Haskell answers are
M7.0.16's T1(d) vectors (`tests/conformance/vectors/genesis/outbound-state.jsonl`,
frozen); `tests/conformance/genesis/test_outbound_connections_state_vectors.py`
replays all 1200 rows and vibe agrees on every one: the association mode, the
outbound connections state and the trustable local roots. No group in the vectors
is reshaped by `LocalRootPeers.fromGroups`, which this library does not port.

## Library Recommendations
*To be populated during Phase 1 analysis (M1.8)*

## Test Strategy
The multiplexer tests transcribe Haskell's `network-mux` tests
(`network-mux/test/Test/Mux.hs`: `prop_mux_starvation`, `prop_sdu_codec`,
`unit_demux_ingress_limit`, the 16 KiB `tooLargeSdu` limit, and the
`IngressCase` cases) in `packages/vibe-core/tests/multiplexer/`. The
adversarial-peer harness above compares vibe-node with a Haskell node.

## Phase Assignment
**Implementation Phase:** 2
