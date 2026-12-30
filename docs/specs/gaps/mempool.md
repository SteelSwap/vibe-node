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

## Mempool — the state and FIFO locks are masked brackets that survive one throw, not two

**Spec reference:** none. Haskell: `Ouroboros/Consensus/Util/STM.hs:236-264` (`withTMVarAnd` is a `generalBracket`); `Mempool/Update.hs:98-110` (`withMVar` on the two FIFOs); io-classes `generalBracket` and GHC base `mask`/`throwTo` (a throw to a masked thread waits until it unmasks or blocks interruptibly; a blocking `retry` or `takeMVar` is interruptible).

**Era:** all

**Spec says:** nothing.

**Haskell does:** the take and the release run masked, the body in the caller's masking state, so an asynchronous exception (a cancel, a linked thread's failure) can never leave the state `TMVar` empty or a FIFO held. A thread blocked in the take is still interruptible.

**Delta:** since M7.8.7c, `vibe.core.resource_registry` has a public masked-section API: `masked()` (`mask_`) and `general_bracket` (`generalBracket`, with `ExitCaseSuccess`/`ExitCaseException`; there is no `ExitCaseAbort`). A throw to a masked thread is deferred and raised when it unmasks; a masked thread blocked in an STM `retry` raises it at once, with nothing taken (`vibe.core.stm.atomically` checks for it before it waits, and the thrower wakes the waiting transactions). `vibe.core.stm.with_tmvar_and`, `vibe.cardano.mempool.update.FifoMVar.with_mvar` and the forker variable (now a `TMVar`) are brackets on it. CPython cannot unmask and enter a `try` in one step, so the bracket records the body's result before it masks again and releases with `ExitCaseSuccess` of it if a throw lands in between. Until m7.8.16c, a *second* throw that landed in the few bytecodes of the handler before it masked again could skip the release. Since m7.8.16c (VNODE-660), the handler masks itself with a plain dict store before any point at which CPython delivers an asynchronous exception, and `_throw_to` decides between deferring and injecting with no such point in between, so no throw can land in the handler and the release always runs (`packages/vibe-core/tests/test_inflight_exception.py::test_a_second_throw_at_any_delivery_point_cannot_skip_the_release`; on the old handler the second delivery point skipped it). A throw deferred during the release is held until the exception being handled is done with, as GHC's masked handlers make it, instead of replacing it ([the kernel's masking entry](block_production.md#kernel-cancellation-exceptions-derive-from-systemexit-and-only-the-registrys-locks-are-masked)). What is left is the body's side: a second throw that lands in a `finally` or `with` exit *inside* the body, between the first throw and the body's return to the bracket, replaces the first, since Python runs that code unmasked.

**Implications:** a single cancel (the TxSubmission bridge's, a connection teardown's, a linked failure's) cannot deadlock the mempool. `packages/vibe-core/tests/test_masked_sections.py` and `packages/vibe-cardano/tests/mempool/test_mempool_masked_locks.py` throw `AsyncCancelled` at every bytecode of `with_tmvar_and`, `with_mvar` and a whole remote and local `addTx` (`sys.settrace` with opcode events) and check that the `TMVar` is full and both FIFOs free after every run; on the M7.8.7b code the `TMVar` was left empty at the 47th bytecode. The injection skips the STM's own commit code (`atomically`, the `TVar` and `Transaction` methods), whose `with lock:` blocks are safe only at the points CPython actually delivers an asynchronous exception (calls, backward jumps, function entry), not at every bytecode; Haskell's `atomically` is atomic by construction. A second throw within microseconds of the first is not a pattern any vibe thread produces: the registry throws `AsyncCancelled` once per cancel.

**Status:** fixed in M7.8.7c (VNODE-551) except the two-throw residual, which is kept and documented here; the release-skipping half of it closed in M7.8.16c (VNODE-660). The title is kept for its links.

**Discovered during:** M7.8.7a (generic mempool)

---

## Mempool — the mempool's forker is synchronous

**Spec reference:** none. Haskell: `Ouroboros/Consensus/Mempool/Impl/Common.hs:235-245` (`MempoolLedgerDBView`), `Storage/LedgerDB/Forker.hs:238-250` (`ReadOnlyForker m`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** the mempool reads tables through the LedgerDB's `ReadOnlyForker` in the same monad as everything else.

**Delta:** the mempool runs on plain threads (N2N, N2C and forge threads call it), and types its forker as `vibe.cardano.mempool.internal_state.MempoolForker`, a synchronous protocol with the two fields it uses (`roforker_close`, `roforker_read_tables`); `LedgerInterface.get_current_ledger_state` is an STM read like Haskell's. When M7.8.7a was written the LedgerDB contract was going to be `async`; since decision C2 (2026-12-22) vibe's LedgerDB (`vibe.cardano.storage.ledger_db.api.ReadOnlyForker`) is synchronous and thread-safe, so a LedgerDB read-only forker is a `MempoolForker` as it is.

**Implications:** no bridge is needed. `chain_db_ledger_interface` (M7.8.7e, `chainDBLedgerInterface`, `Mempool/Impl/Common.hs:247-263`) hands the mempool the ChainDB's read-only forker at the exact tip read, seen through `ledger_state_read_only_forker`, or the `GetForkerError`. Since the C2 cutover (M7.8.9) the node opens its mempool over that interface on the M7 ChainDB (`run.py`); from M7.8.7c until then it ran over an interim interface whose state had no tables and whose forker read nothing (`InterimNodeLedger`, deleted in M7.8.9). M7.8.7b and M7.8.7c bridge the other direction (TxSubmission's and the N2C servers' coroutines onto the mempool's threads).

**Status:** kept, documented here: the mempool is synchronous like the LedgerDB; the forker bridge it once needed went away with decision C2 (checked in M7.8.7e over a real V2 LedgerDB).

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

**Delta:** vibe's inbound is an asyncio coroutine and the mempool blocks its thread. `vibe.cardano.mempool.tx_submission.MempoolWriter.mempool_add_txs` runs each batch's `add_txs` in a thread forked (not linked) in a `ResourceRegistry` and awaits it. Cancelling the coroutine cancels the thread through the registry and waits for it to end, even if it is cancelled again. Closing the registry cancels the thread too and then cancels the coroutine, which ends with `asyncio.CancelledError`, also when the thread was cancelled before its body ran. The worker's `AsyncCancelled` (a `SystemExit`) is never handed to the coroutine, because asyncio would re-raise it out of the event loop and end every coroutine on it; as with `closeRegistry` (resource-registry `forkThread`/`closeRegistry`, RR:1312-1359), only the one inbound ends. The thread's other exceptions, `ExnMempoolTimeout` included, are raised in the coroutine and end the inbound. An empty batch forks no thread (`mapM` over `[]` does nothing). The coroutine gets the outcome as a `waitThread` would (RR:1289): only once the thread has ended in the registry's sense, its resource removed by `body'`'s `finally unregisterThread` (RR:1333-1337), through the vibe-only `Thread.add_done_callback` (M7.8.11b). Until M7.8.11b the thread posted its result from inside its body, so the coroutine could run on while the registry still counted the thread.

**Implications:** the same adds in the same order, the same results and the same disconnect. A cancel interrupts the thread at its next Python bytecode, so a long call into C code finishes first. One OS thread is started per non-empty `MsgReplyTxs` batch (at most `maxTxToRequest = 2` txs, V1.hs:150). The registry passed in must allow forks from the event loop's thread.

In the node (M7.8.7c) the registry is the connection's own: the responder bundle opens one for its tx-submission server and closes it when the server ends, and the N2C LocalTxSubmission server runs each local `addTx` the same way.

**Status:** kept, documented here (M7.8.7b, VNODE-693; wired in M7.8.7c, VNODE-551; outcome ordering M7.8.11b).

**Discovered during:** M7.8.7b (TxSubmission reader and writer)

---

## Mempool — a mempool read that must wait runs in a registry thread, off the event loop

**Spec reference:** none. Haskell: `NodeKernel.hs:584-588` (`mempoolGetSnapshot = convertSnapshot <$> getSnapshot mempool`), `Mempool/Init.hs:116` (`getSnapshot = snapshotFromIS <$> readTMVar istate`); ouroboros-network `TxSubmission/Inbound/V1.hs:250` (`atomically mempoolGetSnapshot` for each `MsgReplyTxIds`); ouroboros-consensus `MiniProtocol/LocalTxMonitor/Server.hs:36-43, 86-92` (`recvMsgAcquire`, `recvMsgAwaitAcquire`: `atomically` of capacity and snapshot).

**Era:** all

**Spec says:** nothing.

**Haskell does:** `atomically mempoolGetSnapshot` is a `readTMVar` of the state. It waits while an add validates or a sync revalidates, and only the thread that reads it waits.

**Delta:** since M7.8.7c, `TxSubmissionMempoolReader.mempool_get_snapshot` (m7.7.0's contract) is a coroutine, and the V1 inbound awaits it. `vibe.cardano.mempool.tx_submission.atomically_off_loop` first runs the read on the event loop as `stm` or-else "would wait": with the state free (the common case) that is the whole read, with no thread. If the read would `retry`, it runs the waiting `atomically` (no retry limit) in an unlinked thread of the connection's registry (`call_in_registry_thread`), which a cancel of the coroutine or a close of the registry ends. The node's LocalTxMonitor server (M7.8.11a, `vibe.cardano.consensus.miniprotocol.local_tx_monitor.server`) runs its `MsgAcquire` read of capacity and snapshot, and its `MsgAwaitAcquire` wait (a `check (not isSameSnapshot …)` that retries until the snapshot changes), the same way.

**Implications:** the snapshot is Haskell's and the wait is the one reader's: the keep-alive, chain-sync and block-fetch of the other peers on the loop keep running (`test_reader_waits_for_a_writer_holding_the_state`, `test_tx_monitor_acquire_waits_off_the_loop_while_the_state_is_held`; for `MsgAwaitAcquire`, `test_await_acquire_waits_until_an_add` and `test_closing_while_await_acquire_waits_leaves_no_thread` in `packages/vibe-cardano/tests/network/n2c/test_local_tx_monitor_server.py`). A read that must wait starts one OS thread. The first attempt is `orElse`-like but cannot roll back writes, which is safe because the mempool's reads write nothing.

**Status:** fixed in M7.8.7c (VNODE-551; Elder's decision of 2026-12-25 to make the reader awaitable); the thread hop is kept, documented here.

**Discovered during:** M7.8.7b (TxSubmission reader and writer)

---

## Mempool — the node's mempool refuses per tx where the ledger cannot judge

**Spec reference:** none. Haskell: `Ouroboros/Consensus/Mempool/Update.hs:322-454` (`pureTryAddTx` validates every tx with the block's `applyTx`); `NodeKernel.hs:499-506` (`initNodeKernel` opens the mempool over `chainDBLedgerInterface` and `configLedger`).

**Era:** all

**Spec says:** a tx enters the mempool if and only if the ledger rules accept it.

**Haskell does:** every tx is validated by the Cardano `LedgerSupportsMempool` instance: the HFC over the Shelley-based eras.

**Delta:** since M7.8.9 (the mempool cutover) the node opens its mempool as `initNodeKernel` does: `open_node_mempool(registry, chain_db_ledger_interface(CARDANO_MEMPOOL_INSTANCES, <ChainDB>), <HFC LedgerConfig>)` in `vibe.cardano.node.run`. `CardanoMempoolInstances` (M7.8.9d) runs the HFC instance (8.9c) and the Conway era entry (8.9b) with the HFC tick and the UTxO tables, so a Conway transaction gets Haskell's verdict.

A transaction is still refused with the vibe-only `MempoolFailClosed` when the ledger cannot judge it:

- a rule that is not ported (the arm stays for any; Plutus scripts were one until M7.4.9b);
- a pre-Conway Shelley-based era (DEFER-LOW);
- Byron (`ByronBlockNotSupported`);
- Dijkstra (`UnsupportedEra`, the upgrade track);
- any transaction while the LedgerDB tip is in an era vibe cannot tick (the next entry).

How the refusal stays a refusal:

- The HFC wraps an era's refusal as `HardForkApplyTxErrFromEra(era, MempoolFailClosed)`. The Cardano instance unwraps it, so the mempool's error is the refusal itself.
- An era dispatch that raises `NotImplementedError` becomes a `MempoolFailClosed` naming the owner.
- None of these is accepted, and none gets a made-up ledger error.

*History.* From M7.8.7c (VNODE-551, Elder's decision of 2026-12-25) to M7.8.9 the node opened the M7 mempool over an interim ledger with `FailClosedCardanoMempool`, which refused every tx in `txMeasurePhase1`: the node accepted no transaction over N2N or N2C, where Haskell accepts the valid ones. M7.8.9 deleted that arm (`NodeMempoolLedgerState`, `InterimNodeLedger`, `FailClosedCardanoMempool`, `interim_capacity_unit`) and the pre-M7 `mempool/validator.py`. Tests that need a mempool at a fixed tip with no ledger state use the stand-in in `vibe.cardano.testing.fakes.mempool_ledger`, never the node.

**Implications:**

- N2N peers are not disconnected for a refusal: the V1 inbound only traces rejections (`Inbound/V1.hs:314-329`).
- Over N2C the refusal is never put on the wire (m7.8.10b). The node cannot state Haskell's answer for a tx it has not validated. So the LocalTxSubmission reject encoder raises `MempoolFailClosedNoReply` for `MempoolFailClosed`, wrapped or not. The run ends with no reply, and the mux closes the connection, as for a `GenTx` that does not decode. Elder decided this (2026-12-26), per transaction, over a vibe-only `MsgRejectTx` reason.
- Every other transaction gets `MsgAcceptTx`, or `MsgRejectTx` with Haskell's bytes, encoded at the agreed block version (`NodeToClient.hs:209-213, 242`).

*Evidence:*

- `packages/vibe-cardano/tests/network/n2c/test_local_tx_submission_live.py`: the node's ChainDB, with its LedgerDB at the state a live 11.2.4 node held (slot 1358), and the node's `open_node_mempool` call. All 12 frames that node received (`n2c_submit.jsonl`) get its answers byte for byte, in its order: `MsgAcceptTx` for `control_valid`, its two `MsgRejectTx` and its nine closes; the mempool after each is the node's (1 tx, 204 bytes, slot 1359 at the end). The same over the N2C socket on V23 connections (`test_n2c_server_cutover.py`).
- The gate corpus through `MempoolImpl` at PV 10 and PV 11 (`tests/conformance/differential/tx/test_cardano_mempool.py`): all 8727 decodable non-Plutus cases per PV give Haskell's stage, TxId and bytes (7916 when this entry was written; M7.4.21d added 811). Its 811 version-3 rows also give Haskell's `MsgAcceptTx`/`MsgRejectTx` bytes through the LocalTxSubmission server. The 430 Plutus cases per PV failed closed before M7.4.9b (below).
- The tx differential's mempool and N2C sinks agree on all 39 kinds (`test_tx_differential.py`): 278 accepted and 491 rejected byte for byte, plus 175 connection closes.
- Revalidation through the node's wiring keeps and drops the same transactions as Haskell (203 and 15), with the same bytes (`test_node_wiring_revalidates_on_a_new_tip`).

No block or tip behaviour changes.

**Status:** the node's run is swapped in M7.8.9 (VNODE-573, branch `m7.8.9-mempool-cutover`, C2 train). The per-tx refusal ends per owner: DEFER-LOW for pre-Conway; the upgrade track for Dijkstra; any newly found unported rule names its own owner.

**Discovered during:** M7.8.7b (TxSubmission reader and writer)

---

## Mempool — a tip in an era vibe cannot tick

**Spec reference:** none. Haskell: `Ouroboros/Consensus/Mempool/Impl/Common.hs:338-357` (`tickLedgerState`: the HFC `applyChainTick` of the LedgerDB tip to the next slot); `Mempool/Capacity.hs:64-90` (`computeMempoolCapacity` from `blockCapacityTxMeasure` of the ticked state); `Mempool/Init.hs:54-82` (`forkSyncStateOnTipPointChange`, a linked thread that syncs on every tip change); `Mempool/Update.hs:530-692` (`implSyncWithLedger`).

**Era:** Byron, Shelley to Babbage

**Spec says:** nothing.

**Haskell does:** the mempool opens, ticks and syncs at a tip in any era, and validates each transaction with that era's rules (or `matchTx` rejects it with the era mismatch).

**Delta:** vibe's Byron and Shelley-to-Babbage era ledgers are DEFER-LOW: their tick raises (`NotImplementedError`, Byron `ByronBlockNotSupported`), and so does their `blockCapacityTxMeasure`. Without a guard, opening the node's mempool at a fresh database's genesis on preview, preprod or mainnet (an Alonzo, Shelley or Byron tip) would raise, and so would the linked sync watcher at every tip until Conway, taking the node down. Since M7.8.9 `CardanoMempoolInstances.apply_chain_tick` catches a tick that raises `NotImplementedError` or `UnsupportedEra` when the era the tick lands in (that of `extendToSlot`, `HardFork/Combinator/State.hs:187-337`) is before Conway, and returns the vibe-only `UnjudgedEraTickedState` instead:

- its tip is the unticked state's, its slot the next one, so the mempool's `snapshotSlotNo` is Haskell's;
- every transaction is refused per tx with `MempoolFailClosed` (so no N2C reply, above); `reapplyTxs` drops every held tx with the same refusal (a rollback or a devnet hard fork that moves the tip from Conway back before it; `test_a_sync_onto_a_pre_conway_tip_drops_the_held_conway_tx` checks the sync's `TraceMempoolRemoveTxs`);
- its capacity is one byte in the first dimension (two with `NoMempoolCapacityBytesOverride`), so `computeMempoolCapacity` with an override does not divide by zero, and nothing in vibe's protocol parameters is read where the era is not ported;
- a tick that lands in Conway and raises still raises, as Haskell's would fail its watcher: a Conway tip's, and a Babbage tip's whose next slot is past the Babbage/Conway boundary, the Babbage-to-Conway translation included (`test_the_tick_into_conway_is_not_guarded`). Only a pre-Conway era's own transition, translation or tick is covered.

**Implications:** while the node's LedgerDB tip is before Conway, it accepts no transaction where Haskell judges every one: every LocalTxSubmission run ends with the connection closed and no reply, where Haskell answers `MsgAcceptTx` or `MsgRejectTx`. The mempool is empty then, so no block vibe forges, and no tip choice, depends on it. `MsgReplyGetSizes` reports a capacity of 2 bytes where Haskell reports twice the era's block size. A known, temporary tx-validity disagreement, chosen over a crash or a wrong verdict; Elder's ruling on the guard is pending (milestones, M7.8.9 cutover table). Evidence: `packages/vibe-cardano/tests/mempool/test_mempool_unjudged_era.py` (the official preview configuration's genesis tip through the node's `openChainDB`).

**Status:** guard implemented in M7.8.9 (VNODE-573). Ends when the pre-Conway ticks and capacities are ported (DEFER-LOW, S4).

**Discovered during:** M7.8.9 (mempool cutover; the M7.8.9d wave Q review named the risk)

---

## Mempool — the node's mempool sees a new LedgerDB tip at the watcher's next re-run

**Spec reference:** none. Haskell: `Ouroboros/Consensus/Mempool/Init.hs:52-82` (`forkSyncStateOnTipPointChange` watches `ledgerTipPoint . mldViewState` of `getCurrentLedgerState`); `Mempool/Impl/Common.hs:247-263` (`chainDBLedgerInterface`: `ChainDB.getCurrentLedger`, the LedgerDB tip, and a forker at `SpecificPoint` of its tip); `Common.hs:338-357` (the slot is `succ` of the tip slot); `NodeKernel.hs:499-506` (`initNodeKernel` opens the mempool with it).

**Era:** all

**Spec says:** nothing.

**Haskell does:** the mempool syncs on every LedgerDB tip change; its slot, the one LocalTxMonitor's `MsgAcquired` reports, is the tip's slot plus one (1359 for a tip at 1358 in the m7.0.10b run).

**Delta:** since M7.8.9 the node's mempool runs over `chain_db_ledger_interface` (M7.8.7e, `chainDBLedgerInterface`) on the M7 ChainDB: it ticks to the tip's slot plus one, takes its capacity from the ticked tip, and its linked sync watcher revalidates on a tip change (`test_node_wiring_revalidates_on_a_new_tip`; over a real M7 ChainDB, `packages/vibe-cardano/tests/mempool/test_mempool_chain_db_ledger.py`). From M7.8.7c to M7.8.9 the node ran it over an interim `TVar` that nothing wrote, so its slot stayed 0 and its capacity came from the configured protocol parameters.

One difference remains: Haskell's `getCurrentLedger` is a `TVar` read, so the watcher's `getCurrentTip` (`Mempool/Init.hs:79-82`) is in its transaction's read set and its `retry` wakes when chain selection switches the tip. vibe's LedgerDB publishes its tip in a lock-guarded cell outside `vibe.core.stm`, so that read is not in the watcher's read set. In practice the watcher still wakes at once: ChainSel's `switch_to` sets the LedgerDB cell and, in the same publish, runs the `cdbChain` commit as an `on_commit` action (`storage/ledger_db/v2/publish.py`, `storage/chain_db/chain_sel.py`; Haskell writes `cdbChain` and commits the forker in one `atomically`, `Storage/ChainDB/Impl/ChainSel.hs:908-933`). `cdbChain` is a `vibe.core.stm` `TVar`, and its commit notifies every `retry` waiter, so the watcher re-runs and reads the new tip. Measured over a real M7 ChainDB through `add_block_async` (`test_watcher_follows_the_chain_db_tip_and_drops_what_a_block_invalidates`): every adoption and its sync together in 0.01 to 0.07 s.

The only delay left is a lost-wakeup race. If the watcher reads the old tip and raises `Retry`, and the `cdbChain` commit and its notify happen before the watcher takes the retry condition, its read set shows no change, it validates, and it waits up to `atomically`'s 1 s re-check.

**Implications:** no block, tx or tip verdict depends on it: Haskell's watcher runs asynchronously too, so a mempool lags the tip by one sync there as well, and an add is validated against the mempool's own state either way. In the race, for up to a second after a block, `MsgAcquired` may report the previous tip's slot plus one, and a tx the block spent can still be listed. A `vibe.core.stm.wake_retrying` call after the switch would not close the race (the notify can still come before the wait). Reading `cdbChain`'s `TVar` in the watcher's transaction (in `chain_db_ledger_interface`'s `getCurrentLedgerState`) would, as it puts the switch into the read set; it is held in the milestones (owner M7.6.9).

**Status:** live since M7.8.9 (VNODE-573); the race is open.

**Discovered during:** M7.8.7c (node wiring)

---

## Mempool — the Conway instance fails closed where the ledger is not ported

**Spec reference:** none. Haskell: `Ouroboros/Consensus/Shelley/Ledger/Mempool.hs:305-372` (`applyShelleyTx`, `reapplyShelleyTx`); `Ouroboros/Consensus/Shelley/Eras.hs:154-275` (`applyShelleyBasedTx` per era); `Mempool/Update.hs:322-454` (`pureTryAddTx`).

**Era:** Shelley to Conway

**Spec says:** a transaction enters the mempool if and only if the ledger rules accept it.

**Haskell does:** every Shelley-based era's instance validates every transaction with that era's full ledger rules, Plutus scripts included.

**Delta:** `vibe.cardano.consensus.shelley.mempool.ConwayLedgerSupportsMempool` (M7.8.9b) runs the Conway rules of M7.4.21. Where the ledger stops at an unported rule, it raises `NotImplementedError`. Until M7.4.9b that was every transaction that provides a Plutus script; since M7.4.9b's phase-2 rules no corpus case stops there. The instance then raises `ApplyTxErrException(MempoolFailClosed(reason))`, and the reason names the owner. The transaction is not accepted, it gets no made-up ledger error, and the add thread does not crash. The pre-Conway Shelley-based eras (`PreConwayLedgerSupportsMempool`) fail closed on every transaction and every measure (DEFER-LOW). Their `mkMempoolApplyTxError` is `None`, Haskell's `Nothing`.

**Implications:** before M7.4.9b a Plutus transaction that Haskell accepts was refused, and one that Haskell rejects was refused without Haskell's error: known, temporary disagreements on transaction validity, chosen over a wrong verdict. The arm stays for any rule still unported. Over N2C the node already answers `MempoolFailClosed` with no reply (`MempoolFailClosedNoReply`, above). The HFC instance (M7.8.9c) must pass `MempoolFailClosed` through unwrapped so that this encoder still sees it. On the gate corpus every decodable case now gets Haskell's exact verdict and bytes through the instance and through `MempoolImpl`, the 430 Plutus cases per PV included (`tests/conformance/differential/tx/test_tx_corpus_consensus.py`, `test_cardano_mempool.py`); only `plutus_extra_redeemer`'s `BadTranslation` bytes are held with M7.8.10's context-error encoder (PLU-1). The fail-closed unwrap is checked by making the ledger stop (`test_a_fail_closed_tx_is_refused_without_a_reply`). Block validation is not affected.

**Status:** implemented in M7.8.9b (VNODE-753). The Plutus arm ended with M7.4.9b (VNODE-497), merged into this branch with the M7.4 stack. The pre-Conway arm is DEFER-LOW.

**Discovered during:** M7.8.9b (Conway `LedgerSupportsMempool`)

---

## Mempool — `txWireSize` is the re-encoding's size; the interim node instance uses the bytes

**Spec reference:** none. Haskell: `Ouroboros/Consensus/Shelley/Ledger/Mempool.hs:531-549, 893` (`wrapCBORinCBOROverhead`, `txWireSize = wrapCBORinCBOROverhead (tx ^. wireSizeTxF)`); cardano-ledger-core `Cardano/Ledger/Core.hs` (`wireSizeTxF`: the length of `serialize (eraProtVerLow @era) (encCBOR tx)`).

**Era:** Conway

**Spec says:** nothing.

**Haskell does:** it measures the length of the transaction's encoding. For Conway, that is the four-item record over the parts' original bytes.

**Delta:** `consensus.shelley.mempool.tx_wire_size` (M7.8.9b) measures `ConwayTx.to_cbor()`, as Haskell does. The interim node instance of M7.8.7c (`mempool.node_ledger.tx_wire_size`) measures the bytes as received. The two differ only for a transaction whose outer record is not the canonical four-item definite list. `wrapCBORinCBOROverhead` now has one definition, in the shelley module, and `node_ledger` imports it.

**Implications:** none for validity. The size that TxSubmission advertises for such a transaction would differ from Haskell's until M7.8.7d (VNODE-751) switches the node to the shelley module's `tx_wire_size`.

*Resolved in m7.8.9d (wave Q review).* m7.8.7d measures the re-encoding (`gentx.wire_size_tx`), and since m7.8.9d `node_ledger.tx_wire_size` is the HFC's `tx_wire_size`: the era's `encode_gentx_payload` (tag 24 around the era's `toCBOR`, the same length as `wrapCBORinCBOROverhead (wireSizeTxF)`) plus the `NS` overhead. A three-item Conway tx is the received length plus one (`tests/mempool/test_mempool_gentx.py`). The interim instance no longer uses the received bytes.

**Status:** resolved in m7.8.9d (M7.8.7d's re-encoding, one definition in the HFC instance).

**Discovered during:** M7.8.9b (Conway `LedgerSupportsMempool`)
