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
| `protocols/cbor_prefix.py` | the `Codec.CBOR.Decoding` primitives (`decodeListLen`, `decodeWord`, ...) as head-by-head checks |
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
    E -- "prefix check rejects a head" --> DF
    D -- "timer fires" --> TL
```

### Failing on the first wrong token

Haskell's codec decoder runs on each chunk as it arrives and fails on the first
token that is wrong for the message, long before the item ends: a peer that sends
`[5, ` in chain-sync `StIdle`, where only keys 0, 4 and 7 exist, is disconnected
at once, also in a `waitForever` state. A codec that has a `prefix_check(token)`
method (the chain-sync, block-fetch and tx-submission codecs, and the N2C
LocalTxSubmission, LocalTxMonitor and LocalStateQuery codecs) gives the runner
its Haskell decoder in head-by-head form: a generator that `CborItemScanner` sends
every item head as soon as the head has arrived, and that raises where the
Haskell decoder calls `fail`. The checks are written with the `cborg` primitives
of `cbor_prefix.py` and follow each `Codec.hs` `case (key, len, stok)` and the
inner decoders (`decodePoint`, `decodeTip`, `decodeList`, the tx-submission
fields). The parts that consensus decodes (headers, blocks, hashes, transaction
ids, transactions) are passed over with `skip` and checked by the full decode when
the item ends.

Two `cborg` details are kept. A decoder does not stop at an array's declared end,
so after a top-level `[]` the check waits for the next head (the key `decodeWord`
reads) and fails on it. And a check that is still running when the item ends is
fed the heads that follow, under the same size and time limits, as the Haskell
decoder stays `DecodePartial` until that token arrives. What the check does not
cover is listed in the gap entry "what the head-by-head check leaves to the full
decode" (`docs/specs/gaps/miniprotocols_n2n.md`).

### Decoder framing

Item framing assumes the decoder ends where its item ends, which holds for every
codec whose decoder checks the declared lengths. Peer sharing's does not, so its
codec sets `frames_by_decoder = True` and `ChannelReader(decoder_framing=True)`
frames it with `CborHeadStream`: it sends each head to the prefix check and ends
the message at the check's last head, keeping the rest as trailing input
(`DecodeDone x trailing`, `Driver/Limits.hs:325-328`). The size accounting is the
same as for items. Decoder framing needs a prefix check; without one the reader
raises `TypeError`.

### A failure ends the connection

`DecoderFailure`, `ExceededSizeLimit` and `ExceededTimeLimit` propagate out of the
mini-protocol run. As in Haskell, where the mux's monitor turns a mini-protocol
exception into a failed mux (network-mux `Network/Mux.hs:614-621`), the whole
connection is then torn down: `node/miniprotocol_bundle.run_miniprotocol` sets the
connection's failure event, and `inbound_server` and `static_peers` stop waiting
on the mux and close everything; on an outbound connection the initiator apps'
runner (`n2n_connection.InitiatorConnection`) ends the same way when one of its
apps raises, and `StaticPeerConnector` then redials after its delay. A mini-protocol that returns is a clean exit and the connection carries
on (responders are restarted, as the inbound governor does).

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
