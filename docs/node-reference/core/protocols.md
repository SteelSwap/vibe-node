# Protocols

Protocol framework: the typed agency model, the codec interface, the protocol
runner (the driver), per-state size and time limits, and CBOR message framing.

## The driver and its Haskell counterpart

`ProtocolRunner` is the Python form of the driver that
`Ouroboros.Network.Driver.Limits` builds (`driverWithLimits`,
`mkDriverWithLimits`) and runs (`runPeerWithLimits`,
`runPipelinedPeerWithLimits`). Haskell interprets a `Peer` value step by step.
Our callers call the steps directly:

| typed-protocols step | `ProtocolRunner` | Haskell (Driver/Limits.hs) |
|---|---|---|
| `Yield` | `send_message` | `sendMessage` (109-117) |
| `Await` | `recv_message` | `recvMessage` (120-141) |
| `YieldPipelined` | `send_pipelined` | `runPipelinedPeerWithLimits` (497-522) |
| `Collect` | `collect` | (same) |

The modules map one to one onto Haskell:

| Module | Haskell |
|---|---|
| `protocols/agency.py` | `Network.TypedProtocol.Core` (agency, `StateToken`) |
| `protocols/codec.py` | `Network.TypedProtocol.Codec` |
| `protocols/limits.py` | `Ouroboros.Network.Protocol.Limits`, plus `DecoderFailure` from `Driver.Simple` |
| `protocols/cbor_framing.py` | the framing that `cborg`'s incremental decoder does inside `runDecoderWithLimit` |
| `protocols/runner.py` | `Ouroboros.Network.Driver.Limits` |

## Receiving one message

A mini-protocol message is one CBOR item. `ChannelReader` frames it from the
bytes left over from the previous message (Haskell's trailing input) plus as many
channel chunks as it takes. `CborItemScanner` walks the item heads and skips
string payloads by length, so it reads each byte once, however many SDUs a 2.5 MB
block arrives in. The old runner decoded the whole buffer again after every SDU
and gave up after 50 SDUs (about 600 KB).

```mermaid
flowchart TD
    A["recv_message() in state token t"] --> B["limits for t:<br/>size_limit_for_state(t), time_limit_for_state(t)"]
    B --> C{"time limit"}
    C -- "None or < 0" --> D
    C -- "0" --> TL["ExceededTimeLimit t"]
    C -- "> 0" --> D["frame under asyncio.timeout"]
    D --> E{"scan trailing + chunks"}
    E -- "item complete" --> F{"item size > limit?"}
    F -- yes --> SL["ExceededSizeLimit t"]
    F -- no --> G["codec.decode"]
    G -- fails --> DF["DecoderFailure t"]
    G -- ok --> H["validate against the state, advance"]
    E -- "incomplete" --> I{"buffered > limit?"}
    I -- yes --> SL
    I -- no --> J["channel.recv()"] --> E
    E -- "not well-formed CBOR" --> DF
    D -- "timer fires" --> TL
```

The size accounting copies `runDecoderWithLimit` (Driver/Limits.hs:281-331).
While the item is incomplete and the bytes fed so far exceed the limit, the
message has failed, and the runner does not wait for the rest. The last chunk may
pass the limit if the item ends inside it, but the item itself, which is the bytes
fed less the new trailing bytes, must fit. The time limit covers the whole receive,
not each chunk. A missing limit (`waitForever`) never times out. A zero limit times
out at once (`System.Timeout.timeout`).

Limits are keyed by the Haskell **state token**, which `Protocol.state_token`
returns. Where Python collapses two Haskell states into one, the token keeps them
apart: chain-sync's `StNext` is `SingNext SingCanAwait` after `MsgRequestNext` and
`SingNext SingMustReply` after `MsgAwaitReply`. Tx-submission's `StTxIds` follows
the `blocking` flag of the `MsgRequestTxIds` that led to it.

Limits are optional. Without them nothing is limited, which matches
`Driver.Simple.runPeer`, the driver the Haskell node uses for the node-to-client
protocols.

## Pipelining

`send_pipelined` sends a request and records the state its reply is awaited in. A
background task reads the replies in send order, each under the limits of the
states it passes through, as soon as the previous reply is complete. Haskell's
receiver also runs on a thread of its own, so a time limit runs whether or not the
caller is collecting. `collect` returns one message at a time. A reply can be
several messages, for example `MsgAwaitReply` then `MsgRollForward`, or
`MsgStartBatch`, the blocks, then `MsgBatchDone`. `outstanding` drops by one when
a message brings the protocol back to a state where we have agency. Non-pipelined
`send_message` and `recv_message` are refused while replies are outstanding, as
typed-protocols' `Yield` and `Await` require `Outstanding pl ~ Z`. `aclose` stops
the receiver.

```mermaid
sequenceDiagram
    participant C as caller
    participant R as ProtocolRunner
    participant T as receiver task
    participant P as peer
    C->>R: send_pipelined(MsgRequestNext) x N
    R->>P: N requests
    R->>T: start (FIFO of awaited states)
    P-->>T: MsgAwaitReply (StNext, CanAwait limits)
    P-->>T: MsgRollForward (StNext, MustReply limits)
    T-->>R: queued messages
    C->>R: collect()
    R-->>C: MsgAwaitReply (outstanding unchanged)
    C->>R: collect()
    R-->>C: MsgRollForward (outstanding - 1)
```

`PipelinedRunner` (`protocols/pipelining.py`) and `Peer` (`protocols/peer.py`)
were deleted in m7.7.3. The first decoded raw SDUs with no framing and no limits.
The second was an in-memory queue peer with no Haskell counterpart.

::: vibe.core.protocols
    options:
      show_source: false
      members_order: source
