# Multiplexer

Ouroboros multiplexer: TCP bearer management, SDU framing, and per-protocol channel routing.

One TCP connection carries every mini-protocol. The multiplexer is a port of
Haskell's `network-mux` (ouroboros-network f4bf3dd0, M7.7.2). Each send is
split into SDUs of at most 12,288 bytes, and the protocols take turns one SDU
at a time, so a 2 MB block never holds up a keep-alive. On the way in, every
SDU lands in a byte queue for its (protocol, direction). A bad SDU fails the
whole connection, as it does on a Haskell node.

A send waits while its protocol already has 0x3ffff bytes waiting. When the
connection ends, every channel is closed and such a waiting send raises
`MuxClosedError`, so a protocol task never hangs on a dead connection
(Haskell cancels the protocol's job instead, `Mux.hs`:280-290).

```mermaid
flowchart LR
    subgraph egress["Egress (Egress.hs)"]
        S1["channel.send(msg)"] --> W1["Wanton: protocol bytes<br/>(soft limit 0x3ffff)"]
        W1 -- "demand, only when it was empty" --> Q["egress queue"]
        Q --> P["processSingleWanton:<br/>take 12,288 bytes,<br/>re-queue the rest at the back"]
        P --> B["buildBatch:<br/>at most 100 SDUs or 131,072 bytes"]
        B --> WR["bearer.write_many<br/>(one timestamp per batch)"]
    end
    subgraph ingress["Ingress (Ingress.hs demuxer)"]
        RD["bearer.read_segment"] --> D{"lookup (num, flipped dir)"}
        D -- "absent" --> E1["UnknownMiniProtocol"]
        D -- "initiator-only" --> E2["InitiatorOnly"]
        D -- "eager, not running" --> E3["UnexpectedIngress"]
        D -- "length + 8 + payload > limit" --> E4["IngressQueueOverRun"]
        D -- "killed" --> K["discard, still counted"]
        D -- "fits" --> IQ["byte queue, read by channel.recv()"]
    end
    E1 & E2 & E3 & E4 --> F["the mux fails: every channel<br/>closed, the bearer closed"]
```

| Part | Haskell |
|------|---------|
| `egress.channel_send`, `process_single_wanton`, `build_batch`, `muxer` | `Mux.hs` `muxChannel` (:847-916), `Egress.hs` (:177-325) |
| `ingress.dispatch_sdu`, `demuxer`, `IngressQueue` | `Ingress.hs` `demuxer` (:104-161), `Types.hs` `IngressQueueState` (:229-259, 376-408) |
| `segment.decode_sdu_header`, `encode_segment` | `Codec.hs` (:39-99) |
| `Bearer` (SDU 12,288, batch 131,072) | `Bearer.hs` `makeSocketBearer` (:79-87), `Bearer/Socket.hs` |
| `errors` | `Trace.hs` `Error` (:57-91) |

The pieces not ported yet are listed in the
[gap entry](../../specs/gaps/networking.md#networking-m772-mux-pieces-not-yet-ported):
the parts of the job and monitor M7.7.4d left out (the wait for the egress
to drain at the end of a run, the mux ending on a run killed from outside),
the SDU timeouts and the counters. Since M7.7.4d each mini-protocol run is a
job of the mux (`MiniProtocolChannel.run_mini_protocol`, the `JobPool` of
`vibe.core.multiplexer.job_pool`) with the end-of-run `UnexpectedIngress`
check and the push-back of the run's trailing bytes.

::: vibe.core.multiplexer
    options:
      show_source: false
      members_order: source
