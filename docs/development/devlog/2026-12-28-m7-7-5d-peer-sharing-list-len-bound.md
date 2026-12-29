# 2026-12-28 — Peer sharing refuses a 2^63 list length at its head (M7.7.5d, NET-16, VNODE-653)

**Previous entry:** [2026-12-27 — The mux tests wait in turns, not seconds](2026-12-27-m7-7-2b-mux-test-turns.md)

## The problem

M7.7.5b made the driver frame peer sharing by its decoder. `codecPeerSharing` ignores the list lengths it reads (`_ <- decodeListLen`, `PeerSharing/Codec.hs:62-63` and `PeerSelection/PeerSharing/Codec.hs:51`), so the prefix check, not the CBOR item, decides where a message ends. The m7.7.5b review left one nit (milestones row, VNODE-653): the check took its lengths from `cbor_prefix.decode_list_len`, which accepts any `Word64`.

cborg does not. It reads a list length into an `Int`, so on the 64-bit hosts the Haskell node runs on a `9b` head above 2^63-1 fails at once with `DeserialiseFailure 0 "expected list len"`. The 11.2.4 oracle froze that verdict for `decodeListLen` on `9b 80 00 00 00 00 00 00 00` (row `list-len-too-big` in `packages/vibe-cardano/tests/binary/golden/primitive_decoders.oracle.jsonl`), and our full decoder (`CborReader.decode_list_len` and `decode_list_len_or_indef`) already matched it.

So a peer that sent those nine bytes in `StIdle` got two different answers. Haskell's server fails the decode and drops the connection. vibe's server took the length, then waited for the message key under `StIdle`'s `waitForever`. In `StBusy` the same length as the peer list or as an address made the client wait until `longWait`.

This is a peer-sharing codec robustness fault, the class of NET-16 ("PeerSharing IPv4 byte order reversed; hostnames crash the server").

## What changed

```mermaid
flowchart LR
    H["9b head<br/>(8-byte length)"] --> B{"length > 2^63-1?"}
    B -- "yes" --> F["PrefixDecodeFailure:<br/>DecoderFailure at once"]
    B -- "no" --> C["length taken, not checked<br/>(_ <- decodeListLen)"]
    C --> N["next head"]
```

- `network/peersharing.py` gains `_list_len` and `_list_len_or_indef`: `cbor_prefix`'s primitives plus cborg's `Int` bound. The message's own `decodeListLen`, `decodeListWith`'s `decodeListLenOrIndef` and each address's `decodeListLen` use them, in `peer_sharing_prefix_check` and `_address_decode`.
- `cbor_prefix.py` is unchanged. Every other codec frames by CBOR item, and their full decoders already refuse the length; the bound in the shared primitives is reported to the coordinator as a separate question.
- Docs: the subsystem page's decoder-framing section and the gap entry "peer-sharing decoders and leftover bytes" record the bound; the milestones row is struck through.

## Verification

- `test_oracle_refuses_a_list_len_above_int_max` reads the frozen Haskell rows and checks that `CborReader` refuses 2^63 and takes 2^63-1 in both primitives.
- `test_prefix_check_fails_a_list_len_above_int_max` (5 cases) feeds the heads to the check: 2^63 fails on its own head in `StIdle`, in `StBusy`, as the peer list and as an address in an indefinite and a definite list; 2^63-1 passes the head, as cborg takes it.
- On the driver: the server fails a bare `9b 80 ..` at once in `StIdle`, and the client fails a too-long peer list or address at once in `StBusy`.
- Mutant: with the bound removed, all 8 new behaviour tests fail and the other 72 pass.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| cborg is a Hackage dependency and is not vendored, so `tryConsumeListLen` cannot be cited by line. | The test checks against the frozen 11.2.4 oracle row instead, which is Haskell's own verdict on the same bytes. |
| The other held-off row for this wave, offering N2N V16 when `ExperimentalProtocolsEnabled` is set, has no finding in M7.7.4 (NET-1, NET-4, LIVE-1). | Left open in the milestones table. |
