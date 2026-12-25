# Mempool — Critical Gap Analysis

**11 critical gaps** where the spec and Haskell diverge in consensus-affecting ways.
Each gap must be matched to Haskell behavior exactly.

**Severity:** critical = must match Haskell behavior exactly (consensus-affecting)

---

## 1. 2ea7c965

**Era:** multi-era

**Spec says:** The SnapshotInterval defaults to 2*k slots when not explicitly configured.

**Haskell does:** The default snapshot interval is 2*k seconds (not slots), as shown by `secondsToDiffTime (fromIntegral $ unNonZero k * 2)`. The comment in the code says 'k * 2 seconds'.

**Delta:** The spec says the default is '2*k slots' but the implementation uses '2*k seconds'. Slots and seconds are not the same unit — slot duration varies by era (e.g., 1 second in Shelley, 20 seconds in Byron). The implementation explicitly converts to seconds via secondsToDiffTime.

**Implications:** Python implementation must use 2*k seconds (matching the Haskell code), not 2*k slots. If implemented as slots, the snapshot interval would be wrong for any era where slot duration != 1 second. The time-based comparison uses wall-clock DiffTime, not slot counts.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 2. 323fd92b

**Era:** multi-era

**Spec says:** Chain selection rule: When a server becomes aware of an alternative blockchain B0 B'1...B's where s > l (the alternative chain is strictly longer), it replaces its local chain with the new chain provided the new chain is valid. Validity requires: (a) proper slot leader signatures, (b) hash chain integrity, and (c) ledger-consistent transactions. The rule is simple longest-chain-wins with full vali

**Haskell does:** The Ouroboros Consensus implementation uses a ChainDiff-based approach with rollback and suffix. Validation is delegated to LedgerDB.validateFork which validates the suffix against the ledger state. On validation failure, the chain is truncated to the last valid block (ValidPrefix), rather than fully rejecting the candidate. Invalid blocks are recorded and the offending peer may be punished. The c

**Delta:** 1) The spec says the entire alternative chain is rejected if any block is invalid; the Haskell code truncates to the last valid prefix (ValidPrefix) and may still adopt that prefix if it's longer. 2) The spec uses a simple 'longer chain wins' rule (s > l); the actual Ouroboros consensus uses a more sophisticated chain selection (e.g., preferCandidate based on block number, chain density in Praos, etc.) not visible in this snippet. 3) The spec describes validation of individual block fields (sign

**Implications:** For the Python implementation: (1) Decide whether to implement truncation-to-valid-prefix semantics or strict reject-entire-chain semantics — the spec suggests rejection but the production code does truncation. (2) Chain comparison should be carefully implemented; simple length comparison may suffice for the basic protocol but won't match production behavior. (3) Block validation must cover all three spec requirements (signatures, hash linkage, ledger consistency) even though the Haskell code bu

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 3. 341797f0

**Era:** multi-era

**Spec says:** Each block in Ouroboros-BFT is a 5-tuple (h, d, slj, σ_sl, σ_block) where h is the hash of the previous block, d is a sequence of transactions, slj is the time slot identifier, σ_sl is a signature for the time slot, and σ_block is a signature over the entire block.

**Haskell does:** No implementing Haskell code was found for this block structure definition.

**Delta:** No implementation exists to compare against. The spec requires a precise 5-field block structure with two distinct signatures (slot signature and block signature) plus a previous-block hash, transaction payload, and slot identifier.

**Implications:** The Python implementation must ensure the Block dataclass/namedtuple contains exactly these 5 fields with correct types. Missing either signature field (σ_sl or σ_block) or conflating them would violate the spec. The previous block hash field must reference the hash of the predecessor block (genesis for the first block). The slot identifier must be a valid slot number.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 4. 4bd26e32

**Era:** multi-era

**Spec says:** The chain selection rule for Permissive BFT prefers longer chains only if the intersection (fork point) between the candidate chain and the node's own chain is no more than k blocks away from the node's tip. This constrains rollback to at most k blocks.

**Haskell does:** The forkTooLong predicate checks whether BOTH fork lengths (from intersection to tip1 AND from intersection to tip2) exceed k. A consensus failure is only declared when both sides of the fork exceed k, not when just one side does. This means a node can still prefer a longer chain even if the fork point is more than k blocks from the node's tip, as long as the OTHER chain's fork length is within k.

**Delta:** The spec description says the intersection must be 'no more than k blocks away from the node's tip' (single-chain constraint), but the implementation uses a bilateral check: consensus failure requires BOTH chains to have fork lengths exceeding k. A single chain exceeding k from the fork point is tolerated. This is a meaningful difference: the implementation is more permissive than the spec text suggests.

**Implications:** Python implementation must replicate the bilateral fork-length check (both sides > k), not a unilateral check (one side > k). If we implement the spec text literally (reject candidate chains whose fork point is > k from our tip), we will be too restrictive and reject chains that the Haskell implementation would accept.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 5. 57aef4f4

**Era:** multi-era

**Spec says:** A proposal is 'stably confirmed' when the threshold-satisfying vote's containing block is at least 2k slots deep. The stability check uses 2k slots.

**Haskell does:** The stability check uses `kSlotSecurityParam k` which equals k (not 2k). The code checks `addSlotCount (kSlotSecurityParam k) x <= currentSlot`, meaning it only requires k slots of depth, not 2k as the spec states.

**Delta:** The spec says '2k slots deep' for stability, but the Haskell implementation uses `kSlotSecurityParam k` which is just k. This is a factor-of-2 discrepancy. Note: There may be a convention where `k` in the environment already represents 2k, or `kSlotSecurityParam` may double the value internally, but on face value the code uses k not 2k.

**Implications:** The Python implementation must carefully determine whether kSlotSecurityParam already accounts for the 2k factor. If it does not, there is a genuine divergence. Our Python implementation should match the Haskell behavior (using kSlotSecurityParam) for conformance, but we should document this discrepancy with the spec.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 6. 6bb02fd7

**Era:** multi-era

**Spec says:** The mempool maintains transactions as a list ordered by arrival time. The longest possible prefix of valid transactions that fits in a block is taken from this list.

**Haskell does:** Uses a `Seq (WithIndex tx)` (finger tree sequence) with a `Set txid` for fast membership lookup and an auto-incrementing `nextIdx` for arrival ordering. The `foldTxs` function iterates through transactions in order, skipping invalid ones and ones that would exceed capacity, but does NOT stop at the first invalid/non-fitting transaction — it continues scanning subsequent transactions.

**Delta:** The spec says 'the longest possible prefix' is taken, implying the process stops at the first transaction that doesn't fit or is invalid. However, `foldTxs` in the Haskell implementation skips invalid transactions and transactions that exceed capacity, continuing to process remaining transactions. This means it does NOT strictly take a prefix — it can include transactions from later in the sequence while skipping earlier ones.

**Implications:** A Python implementation must replicate the skip-invalid-continue behavior rather than the strict prefix semantics described in the spec. If our Python code stops at the first invalid or non-fitting transaction, it will produce different block contents than the Haskell node. This is a significant behavioral difference between spec and implementation.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 7. 6d4361ff

**Era:** multi-era

**Spec says:** The mempool is a buffer that holds transactions until the node is able to mint a block containing those transactions. Transactions enter via local or node-to-node submission protocols.

**Haskell does:** The Mempool type provides an addTx function that validates transactions against the current ledger state (obtained by applying all already-in-mempool transactions), blocks until there is capacity, returns MempoolTxAdded or MempoolTxRejected, and includes a background revalidation mechanism that can drop transactions that become invalid due to ledger state changes. It also distinguishes AddTxOnBeha

**Delta:** The Haskell implementation adds significant behavioral details beyond the spec's simple 'buffer' description: (1) blocking semantics when mempool is full, (2) ordered validation against cumulative ledger state, (3) background revalidation that can evict previously-valid transactions, (4) distinction between local and remote submission origins (AddTxOnBehalfOf), (5) already-on-chain transactions are treated as invalid. The spec does not describe any of these behaviors.

**Implications:** A Python implementation must account for: blocking/capacity behavior, validation ordering, the AddTxOnBehalfOf discriminator for fairness between local and remote submissions, background revalidation against evolving ledger state, and the postcondition that the returned transaction (whether accepted or rejected) is the same as the one submitted.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 8. 917d84e2

**Era:** multi-era

**Spec says:** Once a transaction is added to the mempool, it is maintained there for exactly u rounds, where u is a configurable protocol parameter. After u rounds the transaction is removed from the mempool if it has not been included in a block.

**Haskell does:** The provided function `implRemoveTxsEvenIfValid` removes transactions from the mempool based on an explicit list of transaction IDs (`toRemove`), not based on a TTL/age counter or round tracking. There is no visible mechanism in this code that tracks how many rounds a transaction has been in the mempool or automatically evicts transactions after u rounds. The removal is imperative and list-driven 

**Delta:** The spec describes an automatic time-to-live (TTL) expiry mechanism parameterized by u rounds, but the implementing code shows a manual removal function that filters transactions by explicit ID lists. The TTL-based eviction logic is either implemented elsewhere (e.g., during slot ticking or block adoption) or is not directly represented in this code path. The function name 'RemoveTxsEvenIfValid' suggests this is a forced-removal path rather than the TTL expiry path.

**Implications:** For the Python implementation: (1) We need to identify where TTL-based expiry actually occurs — it is likely in a separate code path triggered on each new slot/round rather than in this removal function. (2) This function represents a different concern (forced removal, e.g., when transactions conflict with a newly adopted block). (3) We must implement both mechanisms: forced removal by ID and automatic TTL-based expiry after u rounds. (4) The parameter u must be configurable and the round counte

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 9. 99b70e8b

**Era:** multi-era

**Spec says:** The Byron update proposal lifecycle uses slot-based stability: a proposal becomes 'stably confirmed' 2k slots after confirmation, and a 'stable candidate' 2k slots after becoming a candidate. The stability window is measured in slots.

**Haskell does:** The Haskell implementation (ByronTransition) tracks candidate proposals by BlockNo (block number) rather than SlotNo (slot number). The code comment explicitly explains this divergence: using SlotNo would mean that switching to a denser fork could cause something previously deemed stable to suddenly appear unstable. Therefore stability is determined by BlockNo instead. The Byron ledger itself does

**Delta:** Stability window for candidate proposals is measured in block numbers (BlockNo) in the implementation, not in slot numbers as the spec's '2k slots later' language suggests. This is a deliberate design choice to handle fork-density variations correctly. Additionally, the ByronTransitionInfo only tracks candidate proposals (the later stage), not the 'confirmed → stably confirmed' transition, suggesting that earlier stability tracking may be handled differently (possibly within the Byron ledger its

**Implications:** A Python implementation must: (1) track candidate proposal stability using block numbers, not slot numbers, to match the Haskell behavior and avoid instability on fork switches; (2) maintain a Map from ProtocolVersion to BlockNo for candidate proposals; (3) ensure the domain of this map is kept in sync with the set of current candidate proposals (as stated in the invariant); (4) understand that the spec's '2k slots' language is an approximation — the real security parameter k is applied to block

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 10. eaffb8af

**Era:** multi-era

**Spec says:** A transaction tx is added to the mempool if and only if it is consistent with (i) existing mempool transactions and (ii) the local blockchain contents. Both conditions must hold. No distinction is made based on transaction origin.

**Haskell does:** The implementation adds fairness/priority mechanisms not mentioned in the spec: (1) a dual-MVar FIFO queuing system where remote peers must acquire two locks (remoteFifo then allFifo) while local clients only acquire one (allFifo), giving local clients priority; (2) a WhetherToIntervene flag (Intervene for local, DoNotIntervene for remote) that is passed downstream to doAddTx, potentially affectin

**Delta:** The spec describes a simple consistency check (mempool + blockchain), but the implementation introduces: (a) origin-based priority queuing (local vs remote), (b) a WhetherToIntervene mechanism that may alter transaction processing semantics, and (c) a testing-specific code path where transactions can silently not be added (returning Nothing). The core validation logic is delegated to doAddTx which is not shown, so the actual consistency checks are not visible in this code.

**Implications:** Python implementation must: (1) decide whether to implement the local/remote priority distinction — it is not required by the spec but is part of the production behavior; (2) ensure the core validation in the equivalent of doAddTx checks both mempool consistency and blockchain consistency; (3) be aware that WhetherToIntervene may affect transaction ordering or capacity management in ways not visible here; (4) the testing path (returning None/Nothing for unprocessed txs) may need to be replicated

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---


## 11. Capacity: twice a block body less the overhead, in every dimension

**Spec reference:** *The Cardano Consensus and Storage Layer* (consensus report), §13.4 "Capacity" (a TODO: "dynamic capacity, based on twice the max block (body?) size in the protocol parameters"); `docs/specs/consensus/mempool.md`, section "Capacity". Haskell: ouroboros-consensus `Mempool/Capacity.hs:56-90` (`computeMempoolCapacity`), `Shelley/Ledger/Mempool.hs:183-205, 414-439, 593-617, 622-633, 732-753, 887-903` (`fixedBlockBodyOverhead`, `perTxOverhead`, `txsMaxBytes`, `txInBlockSize`, `AlonzoMeasure`, `RefScriptSize`, the Conway `TxLimits`), cardano-ledger `Conway/PParams.hs:982-983`.

**Era:** Conway (the same shape from Alonzo, with a trivial phase-2 measure before Conway)

**Spec says:** the capacity is about twice the maximum block (body) size from the protocol parameters, in bytes; the report leaves the details open.

**Haskell does:** the unit is `blockCapacityTxMeasure` of the ticked ledger state: `maxBlockBodySize - 1024` bytes (a `Word32` subtraction), `maxBlockExUnits`, and 1 MiB of reference scripts (`ppMaxRefScriptSizePerBlockG`, a constant). Each tx counts as its size plus 4 bytes. Without an override the capacity is 2 units in every dimension. `MempoolCapacityBytesOverride x` gives `max 1 (ceiling (x / unit bytes))` units, computed at `Word32`: when `x + unit bytes` overflows it rounds down instead. Byte sizes add modulo 2^32. A live 11.2.4 node reports `capacityInBytes = 2 × (maxBlockBodySize − 1024)`: 178176 at preview's 90112, 129024 at the devnet profile's 65536.

**Delta:** the spec's "twice the max block size" leaves out the 1024-byte reservation, the per-tx 4 bytes, the ExUnits and reference-script dimensions, the override's rounding to whole units and its overflow case. The pre-M7 vibe mempool used a flat `2 × 90112 = 180224` bytes (finding MEMP-6).

**Implications:** `vibe.cardano.mempool.capacity` and `vibe.cardano.consensus.shelley.mempool` follow Haskell, and the byte capacity is checked against a live node (`tests/conformance/vectors/mempool/capacity.json`). The ExUnits and reference-script components are checked against the bytes of a live node's LocalTxMonitor `MsgReplyGetMeasures` (M7.8.3b): without an override against the frozen devnet session, `2 × (62000000, 20000000000)` ExUnits and `2 × 1 MiB` of reference scripts; the override cases wait for the devnet capture `tests/conformance/mempool_oracle/capture_mempool_measures.py`. No divergence was found. The running node keeps the flat 180224 bytes until M7.8.7 replaces the pre-M7 mempool.

**Our status:** library done and every component checked against a live node without an override (M7.8.3); override measures pending the devnet capture; live in the node with M7.8.7.

**Discovered during:** M7.8.3 (TxSeq and capacity)

---

## Deliberate deviations (vibe-node vs Haskell)

The entries below come from the kept-divergence review of 2026-12-21 and are updated for Elder Millenial's [technology decisions of 2026-12-22](../../development/rework-plan.md#technology-decisions-2026-12-22). The status values are defined in the [gap analysis](../gap-analysis.md#deliberate-deviations-found-in-the-2026-12-21-review).

## Mempool — Python validation speed under Haskell's wall-clock mempool timeouts

**Spec reference:** none (timeouts are a node feature). Haskell: cardano-node 11.2.4 `cardano-node/src/Cardano/Node/Configuration/POM.hs:943-947` (mempool timeouts default to soft 1 s, hard 1.5 s, capacity 5 s); `Ouroboros.Consensus.Mempool.API` and `.Update`.

**Era:** all

**Spec says:** a transaction's validity does not depend on time taken.

**Haskell does:** the timeouts are on by default. A transaction whose validation takes longer than the soft timeout is discarded; past the hard timeout the node also disconnects from the peer that sent it; and when the cumulative validation time of the mempool's transactions exceeds the capacity timeout, the mempool counts as full. Validation speed therefore decides what enters the mempool.

**Delta:** vibe-node ports the same timeout semantics (module 8.7) but runs the ledger rules, CBOR decoding and the Plutus evaluator in Python.

**Implications:** a heavy script transaction that Haskell validates in under 1 s can time out in vibe-node: a transaction-validity disagreement. Slow replay also lengthens power-loss recovery. The timing gate in the rework plan measures this; a native CEK (B6) is the planned remedy if needed.

**Status:** kept by decision, guarded by the timing gate.

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Mempool — `TxSeq` is an ordered structure with cumulative measures, not a finger tree

**Spec reference:** none. Haskell: `Ouroboros/Consensus/Mempool/TxSeq.hs` (`StrictFingerTree` of `TxTicket`s with a `TxSeqMeasure`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** O(log n) splits and lookups by ticket number and by cumulative size.

**Delta:** module 8.3 keeps the tickets in an immutable tuple with the cached `TxSeqMeasure` of the whole sequence (`vibe.cardano.mempool.txseq`). Each operation evaluates the finger tree's `split` or `search` definition left to right, including its checks on the whole sequence first.

**Implications:** the same order, the same splits and the same lookups whenever the split predicate is monotone along the sequence, which holds for ascending tickets (the mempool's invariant; Haskell does not check it either, `TxSeq.hs:166`) and for sizes whose running sum does not wrap at `Word32`. For a non-monotone predicate the finger tree's answer depends on its shape, and vibe's is the first match from the left. Appends, views and splits cost O(n) instead of O(1) and O(log n), which only matters over about two blocks of transactions.

**Status:** kept by decision.

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Mempool — the hard timeout is checked after validation, not enforced by interruption

**Spec reference:** none (timeouts are a node feature). Haskell: ouroboros-consensus 5.5.0.0 `Ouroboros/Consensus/Mempool/Update.hs:240-297` (`doAddTx` runs `pureTryAddTx` under `timeout (mempoolTimeoutHard toCfg)`).

**Era:** all (the soft rejection needs `mkMempoolApplyTxError`, which only Conway provides)

**Spec says:** nothing.

**Haskell does:** `timeout` interrupts a validation at the hard limit. The measured duration is then the limit itself (plus scheduling noise): `ExnMempoolTimeout` carries it, and a local client's soft rejection text reads `MempoolTxTooSlow (<limit>s) <txid>`.

**Delta:** Python cannot interrupt a running computation. `vibe.cardano.mempool.update` lets the validation finish and treats it as timed out if it took longer than the limit; the duration it reports is the whole validation time. For `testTryAddTx`'s injected duration the simulated delay stops at the limit, as Haskell's `timeout` cuts its `threadDelay`, so the test path reports exactly Haskell's duration (the conformance replay checks it).

**Implications:** the verdict is the same: a remote peer is disconnected, a local client gets the soft rejection, nothing is added. A validation that never returns would hang the add instead of failing it, and the duration in the exception and in the rejection text is longer than Haskell's. A `MempoolTxTooSlow` text is not compared byte for byte by anything downstream (LocalTxSubmission sends the error, whose text a client only prints).

**Status:** kept (Elder, 2026-12-24), documented here. Reviewed in M7.8.7b (VNODE-693, part of VNODE-551): unchanged. The TxSubmission bridge now runs each remote add in a registry thread that could be interrupted from outside, but Haskell's `timeout` covers only `pureTryAddTx`'s evaluation inside the state lock (Update.hs:240-247), and a timer outside `doAddTx` cannot target that section; it would need a hook in `vibe.cardano.mempool.update`, which this part does not change. The verdict is still Haskell's: past the hard limit a remote add raises `ExnMempoolTimeout`, and the bridge hands it to the inbound, which ends (`packages/vibe-cardano/tests/mempool/test_mempool_reader_writer.py`).

**Discovered during:** M7.8.7a (generic mempool)

---

## Mempool — the state and FIFO locks have an unmasked window

**Spec reference:** none. Haskell: `Ouroboros/Consensus/Util/STM.hs:236-264` (`withTMVarAnd` is a `generalBracket`); `Mempool/Update.hs:98-110` (`withMVar` on the two FIFOs).

**Era:** all

**Spec says:** nothing.

**Haskell does:** the take and the release run masked, so an asynchronous exception (a cancel, a linked thread's failure) can never leave the state `TMVar` empty or a FIFO held.

**Delta:** `vibe.core.stm.with_tmvar_and` and `vibe.cardano.mempool.update.FifoMVar` restore on any exception raised after the take, but an exception thrown into the thread between the committed take and the start of the `try` (a few bytecodes) would leave the lock taken. A waiter interrupted while it waits leaves the FIFO queue cleanly, which is the common case (a cancelled TxSubmission thread blocked on a full mempool).

**Implications:** only a cancel that lands exactly in that window can deadlock the mempool. `vibe.core.resource_registry` offers a masked lock (`MaskedLock`) built on `threading.Lock`; the mempool's locks are STM-based so that a blocked add can be interrupted, and a masked STM take is not available yet.

**Status:** kept, documented here. Reviewed in M7.8.7b (VNODE-693): the window is now reachable from TxSubmission. When a peer's inbound is cancelled, the bridge cancels its add through the registry (`AsyncCancelled` thrown into the add's thread), so a cancel that lands in those few bytecodes leaves the lock taken. A cancel that lands while the add waits in a FIFO or on a full mempool, or while it validates, is cleaned up (tested). `vibe.core.resource_registry` still offers no masked STM section through its API; to revisit with the node wiring (M7.8.7c, VNODE-551) if it gains one.

**Discovered during:** M7.8.7a (generic mempool)

---

## Mempool — the mempool's forker is synchronous

**Spec reference:** none. Haskell: `Ouroboros/Consensus/Mempool/Impl/Common.hs:235-245` (`MempoolLedgerDBView`), `Storage/LedgerDB/Forker.hs:238-250` (`ReadOnlyForker m`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** the mempool reads tables through the LedgerDB's `ReadOnlyForker` in the same monad as everything else.

**Delta:** vibe's LedgerDB contract (`vibe.cardano.storage.ledger_db.api.ReadOnlyForker`) is `async`, while the mempool runs on plain threads (N2N, N2C and forge threads call it). `vibe.cardano.mempool.internal_state.MempoolForker` is a synchronous protocol with the two fields the mempool uses (`roforker_close`, `roforker_read_tables`); `LedgerInterface.get_current_ledger_state` is an STM read like Haskell's.

**Implications:** the node wiring (M7.8.7c) must bridge the async forker onto the mempool's threads (and keep `chainDBLedgerInterface`'s semantics: a forker at the exact tip read, or `GetForkerError`). Until then the library is exercised over the mock LedgerDB only. M7.8.7b bridges the other direction only (TxSubmission's coroutines onto the mempool's threads).

**Status:** kept, documented here; the forker bridge is M7.8.7c (VNODE-551).

**Discovered during:** M7.8.7a (generic mempool)

---

## Mempool — durations are seconds as numbers, not picosecond `DiffTime`

**Spec reference:** none. Haskell: `Ouroboros/Consensus/Mempool/API.hs:251-304, 531-562` (`MempoolTimeoutConfig`, `DiffTimeMeasure` over `DiffTime`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** `DiffTime` is an exact count of picoseconds; sums and comparisons against the timeout capacity are exact.

**Delta:** the mempool takes durations as Python numbers. On the wall clock they are `float` seconds (`time.monotonic`), so a cumulative validation time can differ from an exact sum in the last bits; on the simulated clock of the tests (`vibe.cardano.testing.mock_ledger.SimClock`) they are exact `Fraction`s and the replay against Haskell compares them exactly. `show_diff_time` rounds a `float` to the nearest picosecond before printing it as Haskell's `show`.

**Implications:** with wall-clock timings the soft, hard and capacity checks are already non-deterministic in Haskell too; a sub-nanosecond rounding difference at a threshold changes nothing observable. Configuration values should be passed as `Fraction`s or decimal-exact floats.

**Status:** kept, documented here.

**Discovered during:** M7.8.7a (generic mempool)

---

## Mempool — TxSubmission adds run in a registry thread, not in the inbound's own thread

**Spec reference:** none. Haskell: ouroboros-consensus 5.5.0.0 `ouroboros-consensus-diffusion/.../Ouroboros/Consensus/NodeKernel.hs:611-634` (`getMempoolWriter`: `mempoolAddTxs = partitionTxIds <$> addTxs mempool txs`); `Ouroboros/Consensus/Mempool/API.hs:354-360` (`addTxs = mapM (addTx mempool AddTxForRemotePeer)`); `Mempool/Update.hs:81-110` (the FIFOs, `withMVar`); ouroboros-network `TxSubmission/Inbound/V1.hs:314-329` (the inbound calls `mempoolAddTxs`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** the TxSubmission inbound thread calls `mempoolAddTxs` and runs every `addTx` itself: it queues in the FIFOs, waits on a full mempool and validates. When the peer's connection goes down, the mux kills that thread and `withMVar` frees the FIFOs. An `ExnMempoolTimeout` leaves the same thread, the mini-protocol exits with an exception and the mux takes the connection down (ouroboros-network `tracing/Network/Mux/Tracing.hs:356-369` counts such exits as `txsMempoolTimeoutHard`).

**Delta:** vibe's inbound is an asyncio coroutine and the mempool blocks its thread. `vibe.cardano.mempool.tx_submission.MempoolWriter.mempool_add_txs` runs each batch's `add_txs` in a thread forked (not linked) in a `ResourceRegistry` and awaits it. Cancelling the coroutine cancels the thread through the registry and waits for it to end, even if it is cancelled again. Closing the registry cancels the thread too and then cancels the coroutine, which ends with `asyncio.CancelledError`, also when the thread was cancelled before its body ran. The worker's `AsyncCancelled` (a `SystemExit`) is never handed to the coroutine, because asyncio would re-raise it out of the event loop and end every coroutine on it; as with `closeRegistry` (resource-registry `forkThread`/`closeRegistry`, RR:1312-1359), only the one inbound ends. The thread's other exceptions, `ExnMempoolTimeout` included, are raised in the coroutine and end the inbound. An empty batch forks no thread (`mapM` over `[]` does nothing).

**Implications:** the same adds in the same order, the same results and the same disconnect. A cancel interrupts the thread at its next Python bytecode, so a long call into C code finishes first. One OS thread is started per non-empty `MsgReplyTxs` batch (at most `maxTxToRequest = 2` txs, V1.hs:150). The registry passed in must allow forks from the event loop's thread.

**Status:** kept, documented here (M7.8.7b, VNODE-693).

**Discovered during:** M7.8.7b (TxSubmission reader and writer)

---

## Mempool — the TxSubmission reader waits on the event loop

**Spec reference:** none. Haskell: `NodeKernel.hs:584-588` (`mempoolGetSnapshot = convertSnapshot <$> getSnapshot mempool`), `Mempool/Init.hs:116` (`getSnapshot = snapshotFromIS <$> readTMVar istate`); ouroboros-network `TxSubmission/Inbound/V1.hs:226-260` (the inbound reads a snapshot for each `MsgReplyTxIds`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** `atomically mempoolGetSnapshot` is a `readTMVar` of the state. It waits while an add validates or a sync revalidates, and only the inbound thread that reads it waits.

**Delta:** m7.7.0's `TxSubmissionMempoolReader.mempool_get_snapshot` is synchronous and the inbound calls it from a coroutine. `vibe.cardano.mempool.tx_submission.MempoolReader` reads the state in its own `atomically` with no retry limit, so the read waits as Haskell's does. While it waits, the whole event loop waits with it ([STM gap](../gap-analysis.md#runtime-the-home-made-stm-vibecorestm-is-not-ghc-stm-and-is-being-replaced): "a `retry` on a loop thread freezes every peer on that loop").

**Implications:** the snapshot itself is Haskell's. Each wait lasts as long as one validation (bounded by the hard timeout once that is enforced) or one sync's locked reapplication (at most `syncDeltaCap` = 256 txs). During that time no other coroutine on that loop runs: the keep-alive, chain-sync and block-fetch of every peer on the loop wait too. Making the read awaitable (for example, running it on a worker thread) changes m7.7.0's contract and the inbound (m7.7.6a), so this part leaves it.

**Status:** open; to decide before the node wiring (M7.8.7c, VNODE-551) turns the M7 mempool on.

**Discovered during:** M7.8.7b (TxSubmission reader and writer)

---

## Mempool — the M7 mempool fails closed in the node until the Cardano instance lands

**Spec reference:** none. Haskell: `Ouroboros/Consensus/Mempool/Update.hs:322-454` (`pureTryAddTx` validates every tx with the block's `applyTx`).

**Era:** all

**Spec says:** a tx enters the mempool iff the ledger rules accept it.

**Haskell does:** every tx is validated by the Cardano `LedgerSupportsMempool` instance (the HFC over the Shelley-based eras).

**Delta:** Elder Millenial decided (2026-12-25) that when the node wiring, M7.8.7c, opens the M7 mempool in the node, it **fails closed**: it rejects every transaction until the Cardano instance, M7.8.9 (VNODE-573), lands. This replaces the rework plan's rule that the node rejects nothing before the validation cutover (rework plan, "Until the validation cutover, `main` keeps today's behaviour"). The GenTxId goldens that VNODE-551 named as its acceptance move to M7.8.7c or M7.8.9, once the GenTx codecs (M7.1.13) land; M7.8.7b's adapters are generic over the instance's `txId` and `txWireSize` and use no `GenTxId`.

**Implications:** between M7.8.7c and M7.8.9 the node accepts no transaction over N2N or N2C, where Haskell would accept the valid ones. That is a known and temporary tx-validity disagreement, chosen over accepting txs Haskell rejects. No block or tip behaviour changes.

**Status:** decided (Elder, 2026-12-25); owner M7.8.7c, VNODE-551. Ends with M7.8.9 (VNODE-573).

**Discovered during:** M7.8.7b (TxSubmission reader and writer)
