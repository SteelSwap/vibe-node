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


## Miniprotocols (N2C) — the LocalStateQuery `query` is `any` in the CDDL; Haskell's codec has three layers with exact failures

**Spec reference:** `vendor/ouroboros-network/cardano-diffusion/protocols/cddl/specs/local-state-query.cddl:21,29` (`query = any`, `msgQuery = [3, query]`). Haskell: `queryEncodeNodeToClient`/`queryDecodeNodeToClient` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Query.hs:408-499`), the hard fork `SomeBlockQuery` codec (`.../HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:394-488`), `encodeShelleyQuery`/`decodeShelleyQuery` (`vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Query.hs:721-889`).
**Era:** all (Shelley-based queries; Byron's `GetUpdateInterfaceState` is DEFER-LOW)
**Spec says:** the query inside `MsgQuery` is opaque (`any`); nothing says how it is laid out or which bytes a node must refuse.
**Haskell does:** three nested codecs. The top level is `[0, block query]` or `[1]`..`[4]` (`GetSystemStart`, `GetChainBlockNo`, `GetChainPoint`, `DebugLedgerConfig`), any other `(size, tag)` failing `Query: invalid size and tag(<size>,<tag>)`. The hard fork layer is `[0, [era, era query]]` (`QueryIfCurrent`), `[1, [0], era]` (`QueryAnytime GetEraStart`) or `[2, [0 | 1]]` (`QueryHardFork GetInterpreter | GetCurrentEra`), failing `HardForkQuery: invalid size and tag(...)`, `QueryAnytime: invalid tag n`, `QueryHardFork: invalid tag n`, `EraIndex: invalid index n` or `decodeNS: invalid index n`. The Shelley layer dispatches on `(len, tag)` over tags 0-39 (4, 5 and 21 unused) and fails `decodeShelleyQuery: <msg> (len, tag) = (<len>, <tag>)`. That covers an unknown pair (`invalid`), a Conway-only query in an earlier era (`that query is not supported before Conway,`, checked before the argument is read), `[34]` without a peer kind, and a peer kind other than 0 or 1. Which queries are Conway-only comes from the decoder's `requireCG`, not from the constructor's constraints: `GetFuturePParams` (33) has no `ConwayEraGov` constraint but is gated, and `GetGovState` (24) is accepted in every era. The vendored `Query_*` goldens are the hard fork (or bare Shelley) `SomeBlockQuery` without the top-level `[0, ...]` (`testQuery "Query"`, `Test/Util/Serialisation/Golden.hs:384`). `CardanoNodeToClientVersion19` enables every era, Dijkstra included (`Cardano/Node.hs:303-316`).
**Delta:** the CDDL cannot tell a valid query from an invalid one. Only the Haskell decoders define which bytes are accepted, which constructor they mean and where decoding fails.
**Implications:** vibe ports the three codecs (`vibe.cardano.consensus.ledger.query`, `vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client`, `vibe.cardano.consensus.shelley.query`, m7.8.6a), with the same branch order and failure texts, and checks them against the 59 decodable `Query_*` goldens and against the decoder table read from the Haskell source (`packages/vibe-cardano/tests/network/n2c/test_lsq_query_codec.py`). Three cases still differ. The 17 tags with a ledger-typed argument take Haskell's branch, `requireCG` gate included, and then raise `NotImplementedError` (part b, waiting for the M7.1.4 and M7.1.9 decoders). A Byron query raises `ByronBlockNotSupported` (DEFER-LOW). A Dijkstra `QueryIfCurrent` raises `UnsupportedEra` (upgrade track), although Haskell decodes it. `QueryAnytime` with era index 7 decodes as in Haskell, because it carries no Dijkstra data.
**Our status:** PARTIAL (m7.8.6a; arguments m7.8.6b; answering m7.8.12/m7.8.13)
**Discovered during:** M7.8.6a LSQ query codec (VNODE-656, part of VNODE-524)
