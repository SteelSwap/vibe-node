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
  responder-direction SDU on an initiator-only connection, and a valid
  keep-alive control) against
  vibe-node's listener, against vectors recorded from a Haskell 11.2.4 node by
  `capture_mux_teardown.py`, and against a live Haskell node given by
  `VIBE_HASKELL_N2N`.
- `pcap_sdus.py` reads a capture SDU by SDU with Haskell's codec rules;
  `test_pcap_sdus.py` checks vibe-node's egress through it.

Later network modules (7.7.3, 7.7.4, 7.7.7, 7.7.9, 7.7.13) add their scripts
to `mux_peer.SCRIPTS`.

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
