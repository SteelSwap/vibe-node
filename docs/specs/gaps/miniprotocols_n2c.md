# Miniprotocols (N2C) — Critical Gap Analysis

**2 critical gaps** where the spec and Haskell diverge in consensus-affecting ways.
Each gap must be matched to Haskell behavior exactly.

**Severity:** critical = must match Haskell behavior exactly (consensus-affecting)

---

## 1. abdee4b4

**Era:** multi-era

**Spec says:** The Local Tx-Monitor mini-protocol state machine has states with alternating agency between Client and Server. The spec lists states: idle, acquired, and busy (after acquire, next-tx, has-tx, get-sizes, or get-measures).

**Haskell does:** The Haskell ServerStAcquired type includes a recvMsgGetMeasures field corresponding to a GetMeasures busy state, and the busy state is parameterized by request type (NextTx, HasTx, GetSizes, GetMeasures). The recvMsgAwaitAcquire transitions to ServerStAcquiring (not ServerStBusy), indicating Acquiring is a distinct state from the generic Busy states.

**Delta:** The spec description mentions 'get-measures' as one of the request types but the Haskell implementation reveals finer structure: Acquiring is a separate state type (ServerStAcquiring) distinct from the parameterized ServerStBusy type. The Python implementation must model both ServerStAcquiring and ServerStBusy as distinct state constructors, not collapse them. Also, GetMeasures is a valid request type that must be supported alongside GetSizes.

**Implications:** The Python implementation must ensure: (1) GetMeasures is supported as a distinct request type in the Acquired state, (2) the Acquiring state (from MsgAcquire/MsgAwaitAcquire) is modeled separately from the Busy states (from NextTx/HasTx/GetSizes/GetMeasures), and (3) MsgAwaitAcquire is valid from the Acquired state (not just Idle).

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 2. c15dc484

**Era:** multi-era

**Spec says:** The Local Transaction Monitor mini-protocol includes messages: MsgGetSizes → MsgReplyGetSizes (Word32, Word32, Word32) and MsgGetMeasures → MsgReplyGetMeasures (Word32, Map Text (Integer, Integer)). These are two distinct query/response pairs for mempool metadata.

**Haskell does:** The Haskell implementation defines a state machine with states StIdle, StAcquiring, StAcquired, StBusy (parameterized by StBusyKind), and StDone. The provided code snippet only shows the state type definitions, not the message types. Based on the ouroboros-network codebase, the implemented messages include MsgGetSizes/MsgReplyGetSizes but MsgGetMeasures/MsgReplyGetMeasures may not yet be implement

**Delta:** The spec describes MsgGetMeasures/MsgReplyGetMeasures (Word32, Map Text (Integer, Integer)) which may not be present in the current Haskell implementation. The Haskell code shown only provides state machine types without the full message definitions, making it impossible to confirm full coverage. The MsgGetMeasures message appears to be a spec extension not yet reflected in the implementation.

**Implications:** The Python implementation should implement all messages from the spec including MsgGetMeasures/MsgReplyGetMeasures. However, if the Haskell node does not support MsgGetMeasures, attempting to send it will likely cause a protocol error. The Python implementation should be prepared to handle both cases - nodes that support MsgGetMeasures and those that don't. Version negotiation may determine which messages are available.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## Miniprotocols (N2C) — handshake `networkMagic` is a `Word32`, the CDDL says `uint`

**Spec reference:** `vendor/ouroboros-network/cardano-diffusion/protocols/cddl/specs/handshake-node-to-client.cddl:26-28` (`nodeToClientVersionData = [networkMagic, query]`, `networkMagic = uint`)
**Era:** all (node-to-client `NodeToClientV_23`)
**Spec says:** the magic is any unsigned integer.
**Haskell does:** `nodeToClientCodecCBORTerm` matches only `TList [TInt x, TBool q]` and then requires `0 <= x <= 0xffffffff` (`cardano-diffusion/api/lib/Cardano/Network/NodeToClient/Version.hs:144-152`). A magic of 2^32 or more that still fits an `Int` gives `Left "networkMagic out of bound: <x>"`; one beyond `Int` is a cborg `TInteger` and gives `Left ("unknown encoding: " ++ show t)`; a negative magic is out of bound too. The server answers either with `MsgRefuse (HandshakeDecodeError 32791 text)`.
**Delta:** the spec accepts version data that the node refuses, and the refusal text depends on cborg's `Int`/`Integer` split.
**Implications:** vibe follows Haskell: `NodeToClientVersionData` decoding in `network/node_to_client/version.py` checks the same bound on the same term shapes, and the text goes through `binary/term_show.py`. Tests: `packages/vibe-cardano/tests/network/n2c/test_handshake_golden.py::test_version_data_decode`.
**Discovered during:** M7.8.1a (VNODE-654), porting the N2C version codecs.

---

## Miniprotocols (N2C) — a proposal may carry version numbers the CDDL forbids; the server drops them

**Spec reference:** `handshake-node-to-client.cddl:16-23` (`versionTable = { * versionNumber => nodeToClientVersionData }`, `versionNumber = 32791`)
**Era:** all
**Spec says:** the only key is 32791 (V23 with bit 15) and entries are sorted.
**Haskell does:** `decodeVersions` reads every key as a term and runs the version codec on it; a key it cannot decode (bit 15 clear, another version, a non-integer, a bignum) is skipped with its value, and only the decodable keys must be strictly ascending, so a repeated 32791 fails the decoder with `codecHandshake.Propose: unordered version` and the connection ends with no reply (`ouroboros-network/framework/lib/Ouroboros/Network/Protocol/Handshake/Codec.hs:217-241`). When no key is left, the server refuses with `VersionMismatch [32791] []`: the unknown tags the type can carry are never filled on this path (`Client.hs:204-205`) and never encoded (`Codec.hs:247-251`). `testBit` acts on the 64-bit `Int`, so a key of `-1` has bit 15 set and is dropped as "unknown tag: -32769".
**Delta:** proposals outside the spec are answered, not rejected: older clients offering V16-V22, or tables mixing future versions, still negotiate V23.
**Implications:** vibe's `decode_handshake_message` (`network/handshake/codec.py`) and `accept_or_refuse` (`network/handshake/api.py`) do the same. Tests: `test_decode_propose_drops_undecodable_keys`, `test_decode_propose_unordered_or_duplicate`, `test_run_n2c_handshake_server`.
**Discovered during:** M7.8.1a (VNODE-654).

---

## Miniprotocols (N2C) — refusal texts are Haskell `show` output

**Spec reference:** `handshake-node-to-client.cddl:37-38` (`refuseReasonHandshakeDecodeError = [1, versionNumber, tstr]`, `refuseReasonRefused = [2, versionNumber, tstr]`)
**Era:** all
**Spec says:** the reason is some text.
**Haskell does:** the text is `"version data mismatch: " ++ show local ++ " /= " ++ show remote` for a magic mismatch (`Version.hs:123-132`; `NodeToClientVersionData` derives `Show` with record syntax and `NetworkMagic` shows via `Quiet` as `NetworkMagic 42`, `ouroboros-network/api/lib/Ouroboros/Network/Magic.hs:16-18`), and `"unknown encoding: " ++ show t` of the cborg `Term` for malformed version data (`Version.hs:147-148`). Both go on the wire in `MsgRefuse`.
**Delta:** a byte-identical reply needs GHC's `Show` rules, which no spec states: derived `Show Term` (`TList [TInt 42,TBool False]`, arguments at precedence 11), `showLitString` escapes (`\NUL`, `\DEL`, decimal escapes above 127 with `\&`, `\SO\&H`), negative numbers in parentheses, and `showFloat` (shortest digits by `floatToDigits` with exclusive bounds, so `1e23 :: Double` shows as `9.999999999999999e22`).
**Implications:** vibe ports these rules in `packages/vibe-cardano/src/vibe/cardano/binary/term_show.py`. One derived-`Show` output written by Haskell is checked (`vendor/cardano-node/bench/locli/test/data/logobject-roundtrip-fixture.jsonl:16`); the escape and float cases are transcribed from GHC's rules and wait for the devnet capture (`infra/ledger-oracle/scripts/n2c_handshake_capture.py`, rows `data-*`) to be confirmed byte for byte.
**Discovered during:** M7.8.1a (VNODE-654).

