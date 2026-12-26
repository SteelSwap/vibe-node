# Miniprotocols (N2C) — Critical Gap Analysis

**2 critical gaps** where the spec and Haskell diverge in consensus-affecting ways (both now closed at the codec
layer, m7.8.2a), and two codec and limits entries found while porting the N2C protocol codecs.
Each gap must be matched to Haskell behavior exactly.

**Severity:** critical = must match Haskell behavior exactly (consensus-affecting)

---

## 1. abdee4b4

**Era:** multi-era

**Spec says:** The Local Tx-Monitor mini-protocol state machine has states with alternating agency between Client and Server. The spec lists states: idle, acquired, and busy (after acquire, next-tx, has-tx, get-sizes, or get-measures).

**Haskell does:** The Haskell ServerStAcquired type includes a recvMsgGetMeasures field corresponding to a GetMeasures busy state, and the busy state is parameterized by request type (NextTx, HasTx, GetSizes, GetMeasures). The recvMsgAwaitAcquire transitions to ServerStAcquiring (not ServerStBusy), indicating Acquiring is a distinct state from the generic Busy states.

**Delta:** The spec description mentions 'get-measures' as one of the request types but the Haskell implementation reveals finer structure: Acquiring is a separate state type (ServerStAcquiring) distinct from the parameterized ServerStBusy type. The Python implementation must model both ServerStAcquiring and ServerStBusy as distinct state constructors, not collapse them. Also, GetMeasures is a valid request type that must be supported alongside GetSizes.

**Implications:** The Python implementation must ensure: (1) GetMeasures is supported as a distinct request type in the Acquired state, (2) the Acquiring state (from MsgAcquire/MsgAwaitAcquire) is modeled separately from the Busy states (from NextTx/HasTx/GetSizes/GetMeasures), and (3) MsgAwaitAcquire is valid from the Acquired state (not just Idle).

**Our status:** closed at the protocol type and codec (m7.8.2a): `network/node_to_client/local_tx_monitor/type.py` has `StAcquiring` as its own state and `StBusy(StBusyKind)` with the four kinds, and the codec decodes `[1]` as `MsgAcquire` in `StIdle` and as `MsgAwaitAcquire` in `StAcquired` (`LocalTxMonitor/Type.hs:69-156`, `Codec.hs:124-141`). The server that uses it, consensus's `localTxMonitorServer` through `localTxMonitorServerPeer`, runs on mini-protocol 9 since m7.8.11a (closed, N2C-11).

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 2. c15dc484

**Era:** multi-era

**Spec says:** The Local Transaction Monitor mini-protocol includes messages: MsgGetSizes → MsgReplyGetSizes (Word32, Word32, Word32) and MsgGetMeasures → MsgReplyGetMeasures (Word32, Map Text (Integer, Integer)). These are two distinct query/response pairs for mempool metadata.

**Haskell does:** The Haskell implementation defines a state machine with states StIdle, StAcquiring, StAcquired, StBusy (parameterized by StBusyKind), and StDone. The provided code snippet only shows the state type definitions, not the message types. Based on the ouroboros-network codebase, the implemented messages include MsgGetSizes/MsgReplyGetSizes but MsgGetMeasures/MsgReplyGetMeasures may not yet be implement

**Delta:** The spec describes MsgGetMeasures/MsgReplyGetMeasures (Word32, Map Text (Integer, Integer)) which may not be present in the current Haskell implementation. The Haskell code shown only provides state machine types without the full message definitions, making it impossible to confirm full coverage. The MsgGetMeasures message appears to be a spec extension not yet reflected in the implementation.

**Implications:** The Python implementation should implement all messages from the spec including MsgGetMeasures/MsgReplyGetMeasures. However, if the Haskell node does not support MsgGetMeasures, attempting to send it will likely cause a protocol error. The Python implementation should be prepared to handle both cases - nodes that support MsgGetMeasures and those that don't. Version negotiation may determine which messages are available.

**Our status:** resolved (m7.8.2a); the delta above was wrong. Haskell does implement both messages: `MsgGetMeasures` is `[11]` and `MsgReplyGetMeasures` is `[12, txCount, {* text => [integer, integer]}]` (`LocalTxMonitor/Type.hs:265-273`, `Codec.hs:78-86, 102-113, 140-141, 165-169`). `LocalTxMonitor_V1` makes only the *encoder* fail for them (`canHandleMeasures`, `Codec.hs:57`); the decoder accepts them at any version. The node's wrapper `Cardano.Network.Protocol.LocalTxMonitor.Codec.codecLocalTxMonitor` ignores the negotiated version and always passes `LocalTxMonitor_V2` (`cardano-diffusion/protocols/lib/Cardano/Network/Protocol/LocalTxMonitor/Codec.hs:29-42`), and 11.2.4 offers only `NodeToClientV_23` anyway. vibe ports both layers (`codec_local_tx_monitor`, `cardano_codec_local_tx_monitor`).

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

---

## Miniprotocols (N2C) — the handshake server reads a proposal from any number of segments, of any mini-protocol number

**Spec reference:** `docs/specs/networking/miniprotocols.md`, "Handshake and the multiplexer" (the network spec, chapter Mini Protocols, section Handshake): "The handshake mini protocol runs before the multiplexer is initialised. Each message is transmitted within a single MUX segment ... the messages MUST not be split into multiple segments. The Handshake protocol uses the mini-protocol number 0."
**Era:** all
**Spec says:** each handshake message is one segment on mini-protocol 0.
**Haskell does:** `runHandshakeServer` runs the server peer with `runPeerWithLimits` over `bearerAsChannel bearer handshakeProtocolNum ResponderDir` (`vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/Protocol/Handshake.hs:256-277`). That channel's `recv` returns the payload of the next segment whatever its mini-protocol number and direction, and its `send` writes the whole message as one segment, whatever its length (`vendor/ouroboros-network/network-mux/src/Network/Mux/Types.hs:507-530`). The driver feeds payloads to the incremental decoder until the proposal is complete (`runDecoderWithLimit`, `.../Ouroboros/Network/Driver/Limits.hs:281-330`), with no time limit on the local server (`noTimeLimitsHandshake`, `vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/Diffusion.hs:92-100`). Bytes after the proposal in the same segment are dropped (`fst <$>`). One consequence is in the live capture: the refusal of the `data-deep` proposal is a 16,034-byte `MsgRefuse`, more than the 12,288-byte segment size of the socket bearer, and `send` writes it as one segment (the capture records the reply bytes, not the segment count).
**Delta:** the server accepts a proposal split over several segments, or sent on another mini-protocol number, which the spec forbids a client to send; it never splits its own reply, which the spec agrees with.
**Implications:** vibe's `run_handshake_server_on_bearer` (`packages/vibe-cardano/src/vibe/cardano/network/handshake/server.py`) does the same before the N2C mux exists: it concatenates segment payloads until the pure server stops asking for more, and writes the reply as one segment. Tests: `packages/vibe-cardano/tests/network/n2c/test_n2c_server_cutover.py` (`test_proposal_in_two_sdus_is_answered`, and the `data-deep` and `trailing-bytes` rows of `test_listener_answers_like_haskell`).
**Discovered during:** M7.8.1b (VNODE-668).

---

## Codec and limits

The two entries below come from porting `Ouroboros.Network.Protocol.{LocalTxSubmission,LocalTxMonitor,LocalStateQuery}.Codec` (m7.8.2a).

## Miniprotocols (N2C) — LocalTxMonitor ignores the inner list lengths of `MsgReplyGetSizes` and the measure pairs

**Spec reference:** `vendor/ouroboros-network/cardano-diffusion/protocols/cddl/specs/local-tx-monitor.cddl`: `msgReplyGetSizes = [10, [base.word32, base.word32, base.word32]]`, `msgReplyGetMeasures = [12, base.word32, {* text => [integer, integer]}]`

**Era:** all (N2C)

**Spec says:** the sizes are a 3-element array and each measure a 2-element array.

**Haskell does:** reads the inner array header with `decodeListLen` and drops it (`_len <- CBOR.decodeListLen`), then reads three `Word32`s, or two `Integer`s (`LocalTxMonitor/Codec.hs:157-163, 210-215`). A header of any definite length is accepted; a longer array leaves its extra items as leftover bytes for the next decode, a shorter one makes the decoder read past it. Duplicate measure names are accepted and the last one wins (`Map.fromList`, `Codec.hs:191-196`).

**Delta:** the decoder is more lenient than the CDDL, on bytes a server receives from the node (these are server-to-client replies).

**Implications:** vibe's decoder (`network/node_to_client/local_tx_monitor/codec.py`) does the same, so a vibe client reads a Haskell server's reply exactly as Haskell's client would. Tests: `test_ltm_haskell_leniencies`. One framing boundary remains (m7.8.2b): `ChannelReader` frames one CBOR item, so for a *shorter* inner array, where Haskell's decoder reads on into the next item, the prefix check reads past the item and fails, and a vibe client would close where Haskell's client succeeds; the node runs no LocalTxMonitor client and a Haskell server never sends a short array, so no verdict depends on it (`test_a_shorter_inner_array_reads_past_the_item`).

**Discovered during:** m7.8.2a (N2C protocol codecs)

---

## Miniprotocols (N2C) — no per-state byte or time limits on the local protocols

**Spec reference:** `Ouroboros.Network.Protocol.LocalTxSubmission.Type` (`Type.hs:44-51`: "There is a timeout in this state" for `StBusy`) and `Ouroboros.Network.Protocol.LocalStateQuery.Type` (`Type.hs:52-57`: "There is a timeout in this state" for `StAcquiring`).

**Era:** all (N2C)

**Spec says:** the server-agency states of LocalTxSubmission and LocalStateQuery have a timeout.

**Haskell does:** runs every N2C server with `runPeer` / `Stateful.runPeer`, never `runPeerWithLimits`, so no state has a byte limit or a time limit (`vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToClient.hs:435-492`). The only bound is the mux ingress queue, `maximumIngressQueue = 0xffffffff` bytes for each of the four protocols (`vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:147-200`).

**Delta:** the timeouts the type documentation mentions are not enforced by the node.

**Implications:** the N2C codecs carry no limits tables, unlike the N2N protocols (m7.7.3). The N2C servers (m7.8.10, m7.8.11, m7.8.12) must not add byte or time limits, and the N2C mux must use the 0xffffffff ingress limit.

**Discovered during:** m7.8.2a (N2C protocol codecs)

---

## Miniprotocols (N2C) — the LocalStateQuery `query` is `any` in the CDDL; Haskell's codec has three layers with exact failures

**Spec reference:** `vendor/ouroboros-network/cardano-diffusion/protocols/cddl/specs/local-state-query.cddl:21,29` (`query = any`, `msgQuery = [3, query]`). Haskell: `queryEncodeNodeToClient`/`queryDecodeNodeToClient` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Query.hs:408-499`), the hard fork `SomeBlockQuery` codec (`.../HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:394-488`), `encodeShelleyQuery`/`decodeShelleyQuery` (`vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Query.hs:721-889`).
**Era:** all (Shelley-based queries; Byron's `GetUpdateInterfaceState` is DEFER-LOW)
**Spec says:** the query inside `MsgQuery` is opaque (`any`); nothing says how it is laid out or which bytes a node must refuse.
**Haskell does:** three nested codecs. The top level is `[0, block query]` or `[1]`..`[4]` (`GetSystemStart`, `GetChainBlockNo`, `GetChainPoint`, `DebugLedgerConfig`), any other `(size, tag)` failing `Query: invalid size and tag(<size>,<tag>)`. The hard fork layer is `[0, [era, era query]]` (`QueryIfCurrent`), `[1, [0], era]` (`QueryAnytime GetEraStart`) or `[2, [0 | 1]]` (`QueryHardFork GetInterpreter | GetCurrentEra`), failing `HardForkQuery: invalid size and tag(...)`, `QueryAnytime: invalid tag n`, `QueryHardFork: invalid tag n`, `EraIndex: invalid index n` or `decodeNS: invalid index n`. The Shelley layer dispatches on `(len, tag)` over tags 0-39 (4, 5 and 21 unused) and fails `decodeShelleyQuery: <msg> (len, tag) = (<len>, <tag>)`. That covers an unknown pair (`invalid`), a Conway-only query in an earlier era (`that query is not supported before Conway,`, checked before the argument is read), `[34]` without a peer kind, and a peer kind other than 0 or 1. Which queries are Conway-only comes from the decoder's `requireCG`, not from the constructor's constraints: `GetFuturePParams` (33) has no `ConwayEraGov` constraint but is gated, and `GetGovState` (24) is accepted in every era. The vendored `Query_*` goldens are the hard fork (or bare Shelley) `SomeBlockQuery` without the top-level `[0, ...]` (`testQuery "Query"`, `Test/Util/Serialisation/Golden.hs:384`). `CardanoNodeToClientVersion19` enables every era, Dijkstra included (`Cardano/Node.hs:303-316`). The arguments are read two ways. Tags 2, 17, 19, 20, 22 and 36 use cardano-binary's plain `fromCBOR`: a `Set` must carry tag 258, be a definite array and be strictly ascending (`decodeSetSkel`, `cardano-binary/src/Cardano/Binary/FromCBOR.hs:546-578`), a `Maybe` is `[]`/`[x]` and an `Either` is `[0, a]`/`[1, b]`. Tags 6, 10, 15, 28, 30 and 35 use `LC.fromEraCBOR @era`, so a `Set` follows `decodeSet` at the era's `eraProtVerLow`: no tag, any order and duplicates collapsing through Babbage; tag optional and duplicates failing from Conway (`cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:942-965, 1057-1077`). The same `Set (Credential Staking)` is therefore strict in `GetStakeDelegDeposits` (22) and lenient in `GetFilteredDelegationsAndRewardAccounts` (10). The Conway governance queries split the same way: `GetDRepState` (25) reads `fromCBOR`, while `GetDRepStakeDistr` (26), `GetProposals` (31) and `GetDRepDelegations` (39) read `LC.fromEraCBOR @era`. `GetCommitteeMembersState` (27, `[4, 27, cold, hot, statuses]`) reads its three sets two different ways in one message: the cold and hot credential sets with `fromCBOR`, the statuses with `LC.fromEraCBOR @era` (`Shelley/Ledger/Query.hs:863-867`). So an untagged statuses set is accepted, but an untagged credential set is not.
**Delta:** the CDDL cannot tell a valid query from an invalid one. Only the Haskell decoders define which bytes are accepted, which constructor they mean and where decoding fails.
**Implications:** vibe ports the three codecs (`vibe.cardano.consensus.ledger.query`, `vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client`, `vibe.cardano.consensus.shelley.query`, m7.8.6a), with the same branch order and failure texts, and checks them against the 59 decodable `Query_*` goldens and against the decoder table read from the Haskell source (`packages/vibe-cardano/tests/network/n2c/test_lsq_query_codec.py`). m7.8.6b adds the 12 tags with an M7.1.4-typed argument, each with its own Haskell argument codec (`fromCBOR` or `LC.fromEraCBOR @era`), and checks them against the 7 `GetNonMyopicMemberRewards` goldens and vectors written from the cited instances. m7.8.6c adds the 5 Conway governance tags (25, 26, 27, 31, 39) with their argument codecs (`DRep`, `GovActionId` and `MemberStatus` sets and the governance-role credential sets), checked against vectors written from the cited instances, so all 37 Shelley `BlockQuery` constructors carry Haskell's tags (library form; the invented live codec in `network/local_statequery*.py` is deleted at the M7.8.12 wiring). Three cases still differ. `GetUTxOByTxIn` (15) and `GetUTxOByAddress` (6) take Haskell's branch and set rules but raise `NotImplementedError` at the first element, because m7.1.4's `decode_tx_in`, `from_cbor_both_addr` and `serialise_addr` are still stubs. A Byron query raises `ByronBlockNotSupported` (DEFER-LOW). A Dijkstra `QueryIfCurrent` raises `UnsupportedEra` (upgrade track), although Haskell decodes it. `QueryAnytime` with era index 7 decodes as in Haskell, because it carries no Dijkstra data.
**Our status:** PARTIAL (m7.8.6a; M7.1.4 arguments m7.8.6b, `TxIn`/`Addr` elements waiting for m7.1.4b (VNODE-492); governance arguments m7.8.6c (VNODE-675), `cardano-cli` byte captures pending (M7.8.17); answering m7.8.12/m7.8.13 (VNODE-546, VNODE-556))
**Discovered during:** M7.8.6a LSQ query codec (VNODE-656, part of VNODE-524)

---

## Miniprotocols (N2C) — the LocalStateQuery `result` is `any` in the CDDL; Haskell picks its codec from the query

**Spec reference:** `vendor/ouroboros-network/cardano-diffusion/protocols/cddl/specs/local-state-query.cddl:22,30` (`result = any`, `msgResult = [4, result]`). Haskell: `SerialiseResult blk Query` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Query.hs:511-538`), `SerialiseBlockQueryResult (HardForkBlock xs) BlockQuery` (`.../HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:494-560`), `encodeEitherMismatch`/`decodeEitherMismatch` (`.../HardFork/Combinator/Serialisation/Common.hs:534-584`), `encodeQueryAnytimeResult`/`encodeQueryHardForkResult` (`.../HardFork/Combinator/Ledger/Query.hs:571-590`), cardano-binary `ToCBOR`/`FromCBOR UTCTime` (`vendor/cardano-base/cardano-binary/src/Cardano/Binary/ToCBOR.hs:831-839`, `FromCBOR.hs:622-632`).
**Era:** all (the era results inside `QueryIfCurrent` are per era)
**Spec says:** the result inside `MsgResult` is opaque (`any`), with no tag that says what it is.
**Haskell does:** the result carries no tag, so the decoder must already know the query. `GetSystemStart` is `[year, dayOfYear, picoseconds]` (`encodeInteger`, `encodeInt`, `encodeInteger`). The decoder clips the day to the year with `fromOrdinalDate` and keeps every picosecond. `GetChainBlockNo` is the generic `Serialise` of `WithOrigin BlockNo` (`[0]`, `[1, n]`). `GetChainPoint` is `[]` or `[slot, hash]`, and the hash is `OneEraHash`, with no size check. A `QueryIfCurrent` result is wrapped by `encodeEitherMismatch`: `[result]`, or `[[i, "Era"], [j, "Era"]]` (query side, then ledger side) when the eras differ. The era encoder never runs for that `Left`, even for an era that is disabled at the version. `GetEraStart` is `Serialise (Maybe Bound)` (`[]` or `[bound]`, any other length fails `unknown tag`). `GetInterpreter` is the `Summary` list and `GetCurrentEra` a `Word8`. With the HFC disabled, the first era's result goes out unwrapped. A later era's query, or a mismatch, then throws `HardForkEncoderFutureEra`, for the later of the mismatch's two eras (`mismatchFutureEra`, `AcrossEras.hs:480-487`).
**Delta:** the CDDL cannot validate a result or tell which query it answers. Only the Haskell codecs fix the bytes. Two of the Haskell sources involved are not vendored at the pins: the `serialise` library (`Serialise (Maybe a)`, the GHC-generic sum decoder) and sop-extras (`Data.SOP.Match.mismatchNotFirst`).
**Implications:** vibe ports the top-level and hard fork layers (`vibe.cardano.consensus.ledger.query_result`, `vibe.cardano.consensus.hardfork.combinator.serialise_query_result`, m7.8.12a). It checks them against the five hard-fork-level `Result_*` goldens and the live 11.2.4 `GetSystemStart`/`GetChainPoint` replies (`packages/vibe-cardano/tests/network/n2c/test_lsq_result_codec.py`). Four cases still differ or are unverified. (1) The era results raise: `NotImplementedError` for Shelley to Conway until m7.8.13, `ByronBlockNotSupported` for Byron (DEFER-LOW), `UnsupportedEra` for Dijkstra (upgrade track). (2) `DebugLedgerConfig`'s result raises `NotImplementedError`; since m7.8.12b nothing reaches it, because the server answers `DebugLedgerConfig` with `UnsupportedQuery` (entry "LocalStateQuery fails closed on the queries vibe cannot answer yet"). (3) No vendored source backs the failure texts of the `serialise` decoders: `unknown tag` for `Maybe`, and `Empty list encountered for sum type`, `Number of fields mismatch: expected=<n> got=<len>` and the bad-constructor text for `WithOrigin`. The `WithOrigin` texts are the same as in the existing `WithOrigin SlotNo` port (`vibe.cardano.consensus.protocol.praos`). `mismatchNotFirst` was read from the ouroboros-consensus tree before commit 61cf7744c moved sop-extras out (`sop-extras/src/Data/SOP/Match.hs:240-247`). (4) `GetSystemStart` decodes to an exact `UTCTime`, not a `SystemStart`, because a `datetime` holds microseconds and no leap second. The conversion to `SystemStart` raises instead of rounding.
**Our status:** PARTIAL (m7.8.12a, VNODE-670). The texts transcribed from `serialise` and sop-extras are checked against source once both are vendored read-only (VNODE-437, comment of 2026-12-24); the LSQ server is m7.8.12b (VNODE-708) and the era results m7.8.13 (VNODE-546, VNODE-556).
**Discovered during:** M7.8.12a LSQ result codecs (VNODE-670, part of VNODE-546)

---

## Miniprotocols (N2C) — local chain-sync's `header` is `any` in the CDDL; Haskell sends `tag 24` of the stored block and starts every connection with a rollback

**Spec reference:** `vendor/ouroboros-network/cardano-diffusion/protocols/cddl/specs/chain-sync.cddl:13` (`msgRollForward = [2, base.header, base.tip]`) and `network.base.cddl:11` (`header = any`), shared by N2N and N2C. Haskell: `cChainSyncCodec` of `defaultCodecs` (`vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToClient.hs:199-208`), `SerialiseNodeToClient (HardForkBlock xs) (Serialised (HardForkBlock xs))` (`.../HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:351-356`), `Serialise (Serialised a)` (`vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Block.hs:495-504`), `chainSyncBlockServerFollower` (`.../MiniProtocol/ChainSync/Server.hs:54-59`), `FollowerInit` (`.../Storage/ChainDB/Impl/Follower.hs:105, 245-246, 482-486`).
**Era:** all
**Spec says:** the N2C `MsgRollForward` carries a `header`, typed `any`; nothing says it is a whole block, how it is wrapped, or what the first answer to a new client is.
**Haskell does:** the payload is the `Serialised` block the ChainDB returns (`GetRawBlock`), written as `tag 24` of exactly the stored bytes (`[era index, era block]`) and never decoded, Byron blocks included (NodeToClient.hs:178-181). The N2C `Block_*` goldens are exactly `tag 24` of the disk `Block_*` goldens in every era, so a client decodes the stored bytes as a block (`unwrapCBORinCBOR decodeDiskHfcBlock`, SerialiseNodeToClient.hs:340-345). Each connection gets its own `SelectedChain` follower, which starts as `FollowerInit` (`RollBackTo GenesisPoint`): a client that sends `MsgRequestNext` before any `MsgFindIntersect` is answered `MsgRollBackward Origin`. The follower is opened with `bracketWithPrivateRegistry` and closed with `followerClose` when the connection ends, however it ends (NodeToClient.hs:438-453).
**Delta:** the CDDL accepts any payload, including a bare block without `tag 24`, which no Haskell client decodes. The tag, the stored-bytes rule and the initial rollback are fixed only by the Haskell code.
**Implications:** `vibe.cardano.network.node_to_client.local_chain_sync.server` (m7.8.14a) opens the follower Haskell's way and writes the payload with `encode_serialised` over the stored bytes. `packages/vibe-cardano/tests/network/node_to_client/test_local_chain_sync_server.py` checks it against the 9 `SerialisedBlock_*` and the 8 N2C `Block_*` goldens, and runs the follower over the Haskell-written preview chunks and a real fork of the Haskell-written VolatileDB file. `tests/conformance/cddl/test_encode_network.py` validates the server's messages against chain-sync.cddl, which checks the point and tip but cannot check the payload. The running node still uses the pre-M7 `network/local_chainsync.py`, which sends the block without the tag and sends no initial rollback (N2C-13), and whose FindIntersect fails the connection (N2C-12), until m7.8.14b moves the N2C bundle to this module and m7.7.7's server.
**Our status:** PARTIAL (m7.8.14a: library, not wired; m7.8.14b: the cutover and the live session differential)
**Discovered during:** M7.8.14a local chain-sync server (part of VNODE-562)

## Miniprotocols (N2C) — LocalTxSubmission's `rejectReason` is `int` in the CDDL; Haskell sends the hard fork `ApplyTxErr`, and a tx that does not decode gets no reply

**Spec reference:** `vendor/ouroboros-network/cardano-diffusion/protocols/cddl/specs/local-tx-submission.cddl` (`msgSubmitTx = [0, base.tx]`, `msgRejectTx = [2, rejectReason]`, `rejectReason = int`). Haskell: `localTxSubmissionServer` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/LocalTxSubmission/Server.hs:21-38`), `localTxSubmissionServerPeer` (`vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalTxSubmission/Server.hs:56-70`), `cTxSubmissionCodec` (`.../ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToClient.hs:209-213`), the `HardForkApplyTxErr xs` instance and `dispatchEncoderErr`/`dispatchDecoderErr` (`.../HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:224-322, 380-388`), `encodeEitherMismatch`/`decodeEitherMismatch` (`.../HardFork/Combinator/Serialisation/Common.hs:534-584`).
**Era:** all (the era payload is per era)
**Spec says:** the reason in `MsgRejectTx` is an `int`, and every submitted transaction gets `MsgAcceptTx` or `MsgRejectTx`.
**Haskell does:** the reason is `encodeNodeToClient` of the block's `ApplyTxErr`. For the Cardano block at `CardanoNodeToClientVersion19` that is `[[era, era ApplyTxErr]]` (`HardForkApplyTxErrFromEra`, the era payload being `toEraCBOR @era` of the ledger's `ApplyTxError`) or `[[i, "TxEra"], [j, "LedgerEra"]]` (`HardForkApplyTxErrWrongEra`, the tx's era first). Decoding fails with `dispatchDecoderErr: invalid tag <n>` for an outer length other than 1 or 2, `dispatchDecoderErr: unexpected match` for a mismatch naming one era twice, `decodeNS: invalid index <i>` past the eras, and the `show` of `HardForkEncoderDisabledEra` for an era disabled at the version. A `GenTx` that does not decode is a codec failure inside `MsgSubmitTx`. `runPeer` throws `DecoderFailure`, the mux ends the connection and the client sees EOF, with no `MsgRejectTx`. The live 11.2.4 node does this for a 63-byte signature (`tests/conformance/vectors/ledger/n2c_submit.jsonl`). The server answers only after `addLocalTxs` returns, and `addTx` blocks while the mempool is full.
**Delta:** the CDDL's `int` is the type the CDDL suite instantiates the codec with. It is not the node's payload, and the CDDL has no "no reply" outcome.
**Implications:** vibe ports the server, the peer and the hard fork codec (m7.8.10a, library only). The CDDL lane validates the server's frames with the CDDL suite's `int` reason. The node's reason bytes are checked against the `ApplyTxErr_WrongEra*` goldens, the 275 ledger-oracle rejections (`apply_tx.jsonl`) and the live node's two `MsgRejectTx`. A decode failure ends the run with `DecoderFailure` and writes nothing. Five things are still open or differ. (1) The Shelley-to-Conway era payload is `ApplyTxError.to_cbor`/`from_cbor`, stubs until m7.4.21. Until then such a rejection cannot be encoded, and `to_cbor` takes no era version, so m7.4.21 must give each pre-Conway era its own `toEraCBOR` at that era's `eraProtVerLow`. Byron's payload is DEFER-LOW and Dijkstra's the upgrade track. (2) The `GenTx` decoder is m7.1.13's stub, and the 63-byte-signature failure needs m7.1.10's fixed 64-byte read. So the accept/close split of the frozen frames stays the strict xfail `test_vibe_n2c_codec_reads_the_frames_like_haskell` until then. (3) A `GenTx` of an era other than the ledger's (the pre-Conway indices and Dijkstra) keeps today's behaviour: `matchTx`'s re-decode in the ledger era waits on the M7.8.9 decision, and nothing here handles it. (4) The codecs check head by head (m7.8.2b: `prefix_check` on each N2C codec, passed to the peers' `ChannelReader`), so a wrong key, length or network-layer token fails at that head, as Haskell's `cborg` decoder does. What remains is the consensus-decoded parts (the `GenTx` envelope and body, the query, the result, the tx id, the slot). They are passed over and checked when the item ends, as on N2N, so a wrong token inside one of them followed by silence waits in vibe, with no time limit on N2C, while Haskell fails at once. The connection still ends with no reply either way, so no verdict changes. (5) `runPeer`'s `TraceSendRecv` tracer is not ported. The wiring (m7.8.10b) decides it with the other N2C servers.
**Our status:** PARTIAL (m7.8.10a: N2C-SUBMIT-CODEC, BHFC-M1, LTX-13 framing and envelope, N2C-08, MEMP-7, N2C-09, SER-6 N2C half, as a library). They go live at m7.8.10b, together with the devnet `cardano-cli transaction submit` differential and the short-signature probe.
**Discovered during:** M7.8.10a LocalTxSubmission server (part of VNODE-531)

## Miniprotocols (N2C) — LocalStateQuery fails closed on the queries vibe cannot answer yet

**Spec reference:** `vendor/ouroboros-network/cardano-diffusion/protocols/cddl/specs/local-state-query.cddl:30` (`msgResult = [4, result]`); the protocol has no message for a query the server will not answer (`data Message` of `Ouroboros.Network.Protocol.LocalStateQuery.Type`, `Type.hs:140-192`). Haskell: `answerQuery` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Query.hs:250-276`), `BlockSupportsLedgerQuery (HardForkBlock xs)` (`.../HardFork/Combinator/Ledger/Query.hs:211-456`), `localStateQueryServer` (`.../MiniProtocol/LocalStateQuery/Server.hs:25-81`).
**Era:** all (the era answers are Shelley to Conway; Byron is DEFER-LOW and Dijkstra the upgrade track)
**Spec says:** every query the codec accepts in `StAcquired` gets a `MsgResult`.
**Haskell does:** answers every query it decodes. `DebugLedgerConfig` returns `topLevelConfigLedger` (`Query.hs:275-276`), whose result is `encodeNodeToClient` of the `HardForkLedgerConfig`, including Byron's `PerEraLedgerConfig`. A `QueryIfCurrent` in the ledger's era runs that era's `answerPureBlockQuery`, and a lookup or traverse query for an era at or before the ledger's runs `answerBlockQueryHFLookup`/`answerBlockQueryHFTraverse` (`HardFork/Combinator/Ledger/Query.hs:398-399, 426-427, 451-452`). An exception from `answerQuery` ends the mini-protocol thread, and the mux closes the connection.
**Delta:** vibe cannot yet build those answers. The Byron ledger config encoder is DEFER-LOW (M7.4.27, VNODE-584), and the Shelley-era answers are plan module 8.13. Every one of these paths raises `vibe.cardano.consensus.ledger.query.UnsupportedQuery`, which nothing catches. The server sends no `MsgResult` and the connection closes, where Haskell would answer. The other answers are Haskell's: `GetSystemStart`, `GetChainBlockNo`, `GetChainPoint`, `QueryAnytime`, `QueryHardFork`, and every `Left` era mismatch.
**Implications:** a client's `DebugLedgerConfig` query, or any query that needs a Shelley-era answer (for example `cardano-cli query utxo` or `query protocol-parameters`), closes vibe's N2C connection until m7.8.13 replaces the era hooks in `vibe.cardano.consensus.hardfork.combinator.query_answer`. It never gets a wrong answer. `cardano-cli query tip` needs only `GetChainPoint`, `GetChainBlockNo`, `GetCurrentEra`, `GetEraStart` and `GetInterpreter`, plus the era's `GetEpochNo`, which is m7.8.13. The `LedgerConfig` golden xfails stay (`tests/conformance/divergences/n2c.toml`, finding N2C-07).
**Our status:** DIVERGENT, held off. `DebugLedgerConfig` waits for M7.4.27 (DEFER-LOW) and the era answers for m7.8.13 (VNODE-556).
**Discovered during:** M7.8.12b LSQ server (VNODE-708, part of VNODE-546)

---

## Miniprotocols (N2C) — the Cardano `GetSystemStart` is Byron's genesis `startTime`, unchecked against the Shelley eras

**Spec reference:** the Shelley genesis `systemStart` (`vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs`, `sgSystemStart`) and the Byron genesis `startTime` (`vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/Genesis/Data.hs:95`, `gdStartTime`). Haskell: `getSameConfigValue` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Node.hs:36-56`), the Byron and Shelley `ConfigSupportsNode` instances (`ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Node.hs:292-299`, `src/shelley/Ouroboros/Consensus/Shelley/Node/Common.hs:93-95`).
**Era:** all (the Cardano block)
**Spec says:** each genesis file states the chain's start. Nothing says which one a node reports when they differ.
**Haskell does:** the hard fork block's `getSystemStart` is `getSameConfigValue getSystemStart`. It takes every era's value and checks they are equal with `getSameValue` (`HardFork/Combinator/AcrossEras.hs:541-556`), but that check is `assertWithMsg`, which errors only under `ENABLE_ASSERTIONS` (`Util/Assert.hs:9-13`). The `asserts` flag that defines it defaults to off (`vendor/ouroboros-consensus/ouroboros-consensus.cabal:34-37, 63-65`), so the node returns the first era's value, Byron's `startTime` (POSIX seconds). The network magic works the same way.
**Delta:** none in behaviour. vibe returns the first era's value and also skips the check (`vibe.cardano.consensus.config.supports_node.get_system_start`). The gap is the spec's: two sources state one value.
**Implications:** a devnet whose Byron `startTime` and Shelley `systemStart` differ reports the Byron one in `GetSystemStart`, and so does vibe. The m7.8.12b session replay pins this with a block config whose Shelley entries hold a wrong start. The Byron block config keeps only the two fields this needs, `startTime` and the protocol magic. The rest of `ByronConfig` is DEFER-LOW (M7.4.27).
**Our status:** MATCHES (m7.8.12b).
**Discovered during:** M7.8.12b LSQ server (VNODE-708, part of VNODE-546)

---

## Miniprotocols (N2C) — LocalTxMonitor's `txId` and `tx` are `any` in the CDDL; Haskell sends the hard fork `GenTxId`/`GenTx` and a txid that does not decode gets no reply

**Spec reference:** `vendor/ouroboros-network/cardano-diffusion/protocols/cddl/specs/local-tx-monitor.cddl` (`msgHasTx = [7, base.txId]`, `msgReplyNextTx = [6] / [6, base.tx]`, `msgAcquired = [2, base.slotNo]`, `msgReplyGetMeasures = [12, word32, {* text => [integer, integer]}]`) and `network.base.cddl:16-17, 22-23` (`txId = any`, `tx = any`, `slotNo = word64`). Haskell: `localTxMonitorServer`, `isSameSnapshot`, `mkMeasuresMap` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/LocalTxMonitor/Server.hs:21-155`), `localTxMonitorServerPeer` (`vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalTxMonitor/Server.hs:37-191`), `cTxMonitorCodec` (`.../ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToClient.hs:183-213`), `SerialiseNodeToClient (HardForkBlock xs) SlotNo` (`.../HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:376-381`), `OneEraGenTxId`'s `Eq` (`.../HardFork/Combinator/AcrossEras.hs:449-463`).
**Era:** all (the Cardano block)
**Spec says:** a tx id and a tx are any term; the slot is a `word64`; `MsgReplyGetMeasures` carries a count and a map of measures. Nothing says which transactions the count and the measures cover, or when `MsgAwaitAcquire` answers.
**Haskell does:** at `CardanoNodeToClientVersion19` the tx id is the hard fork `GenTxId`, `[era, bytes .size 32]` (Byron `[0, [tag 0-3, h32]]`), and the tx the hard fork `GenTx`, `[era, #6.24(tx)]`; anything else fails `decodeNS`, the 32-byte guard or Byron's tag range, `runPeer` throws `DecoderFailure` and the connection closes with no reply. `MsgHasTx` compares the hash only, since `OneEraGenTxId`'s `Eq` ignores the era. The slot is the snapshot's `snapshotSlotNo` (the slot the mempool validates against), written with `Serialise.encode`. `MsgGetSizes` and `MsgHasTx` read the acquired snapshot; `MsgGetMeasures` sums the measures of the transactions the cursor has not yet given out, and its count is their number (`Server.hs:75-84`), so it changes as `MsgNextTx` runs while `MsgGetSizes` does not. `MsgAwaitAcquire` blocks until `not (isSameSnapshot old new)`: the snapshot's ticket numbers or its slot differ (`Server.hs:85-106`).
**Delta:** the CDDL accepts any tx id or tx, so a txid Haskell's codec rejects (and answers with a closed connection, not `MsgReplyHasTx`) is valid CDDL; it is also silent on the cursor and the wait. `slotNo = word64` is what Haskell sends. All the rest is fixed by the Haskell code only.
**Implications:** `vibe.cardano.consensus.miniprotocol.local_tx_monitor` (m7.8.11a) ports the server and the codec arguments, `vibe.cardano.network.node_to_client.local_tx_monitor.server` the peer, and the hard fork `SlotNo` codec is `encode_slot_no`/`decode_slot_no`. Three vibe-only details: (1) the `GenTx`/`GenTxId` codecs are the interim `WireGenTx`/`WireGenTxId` of `network/txsubmission/cardano_codec.py`, byte-identical to the N2C goldens, until m7.1.13's `serialization/gentx.py`; (2) the server is a coroutine, so its STM reads go through `atomically_off_loop` (a registry thread when the read must wait), cancelled with the connection; (3) a node without a mempool registers no tx-monitor responder, where Haskell always has one. `tests/conformance/cddl/test_n2c_local_tx_monitor.py` validates every frame the server writes against the CDDL; the byte checks against Haskell (the frozen live session, the six measure captures, the goldens, the cursor and wait rules, the malformed inputs) are in `packages/vibe-cardano/tests/network/n2c/test_local_tx_monitor_server.py`. Until m7.8.9 drives the mempool from the LedgerDB tip, `MsgAcquired` carries the interim ledger's slot (MEMP-3).
**Our status:** MATCHES (m7.8.11a) on the wire for what has been captured; the live session with transactions in the mempool and the `cardano-cli query tx-mempool` differential are devnet checks still pending.
**Discovered during:** M7.8.11a LocalTxMonitor server (N2C-11)
