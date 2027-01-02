# Storage — Critical Gap Analysis

**28 critical gaps** where the spec and Haskell diverge in consensus-affecting ways.
Each gap must be matched to Haskell behavior exactly.

**Severity:** critical = must match Haskell behavior exactly (consensus-affecting)

---

## 1. 060aa08f

**Era:** multi-era

**Spec says:** The intersection between the upstream chain and our chain must lie on our fragment, which is anchored k blocks back from our tip. The fragment length dictates the maximum rollback, so the suffix from intersection to our tip must be at most k blocks (or the fragment length if shorter than k).

**Haskell does:** forksAtMostKWeight uses a weight-based comparison rather than a block-count comparison. It computes totalWeightOfFragment on the suffix from the intersection to our tip and checks that this is <= maxWeight. The intersection is found via AF.intersect. If no intersection exists, it returns False.

**Delta:** The spec describes the invariant in terms of block count (at most k blocks of rollback), but the Haskell implementation generalizes this to a weight-based metric (totalWeightOfFragment <= maxWeight). This means the rollback limit is not strictly 'k blocks' but rather 'maxWeight units of weight', which could diverge from a naive block-counting implementation. Additionally, the spec mentions edge cases (volatile DB corruption, near genesis) where the fragment may be shorter than k, but the code do

**Implications:** A Python implementation must decide whether to use block-count-based rollback limits (as the spec literally says) or weight-based limits (as the Haskell code does). If using weight-based, the weight function and maxWeight parameter must be correctly configured. A block-count-only implementation would be spec-compliant but diverge from the Haskell behavior when block weights are non-uniform.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 2. 099ed598

**Era:** shelley

**Spec says:** The fee formula is fee = a + b * x, where 'a' is the fixed per-transaction overhead constant and 'b * x' is the linear component (b = per-byte cost, x = transaction size in bytes). The fixed component 'a' covers per-transaction overheads; the linear component 'b * x' reflects processing/storage cost scaling with transaction size.

**Haskell does:** The Haskell implementation computes: minfee = pp.a * tx.body.txsize + pp.b + txscriptfee(pp.prices, totExUnits tx) + scriptsCost pp (refScriptsSize utxo tx). Here 'a' is the per-byte multiplier (linear coefficient) and 'b' is the fixed constant, which is the OPPOSITE naming convention from the spec description. Additionally, two extra terms are added: txscriptfee for script execution units and scr

**Delta:** 1) Parameter naming inversion: In the spec, 'a' is the fixed constant and 'b' is the per-byte rate. In the Haskell code, 'a' is the per-byte rate (multiplied by txsize) and 'b' is the fixed constant. This is a naming/convention swap. 2) The Haskell implementation includes two additional fee components not mentioned in the basic spec formula: a script execution fee (txscriptfee based on ExUnits and prices) and a reference scripts cost (scriptsCost based on reference script sizes in the UTxO).

**Implications:** For the Python implementation: (1) The protocol parameter mapping must use the Haskell convention where 'a' (often called 'minFeeA' or 'txFeePerByte') is the per-byte coefficient and 'b' (often called 'minFeeB' or 'txFeeFixed') is the fixed fee, NOT the spec document's naming. Getting this backwards would produce wildly incorrect fee calculations. (2) The Python minfee function must also include the txscriptfee and scriptsCost components to match the actual ledger behavior in Alonzo+ eras. Omitt

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 3. 0bc3be72

**Era:** multi-era

**Spec says:** The type is called `ChainHash b` and is parameterized by a block type `b`, with constructor `BlockHash !(HeaderHash b)` where `HeaderHash` is a type family indexed by the block type.

**Haskell does:** The implementing code uses a concrete (non-parameterized) type called `PrevHash` with constructor `BlockHash !HashHeader`, where `HashHeader` is a concrete type rather than a type family application.

**Delta:** The spec describes a polymorphic type `ChainHash b` parameterized over a block type, while the implementation uses a monomorphic type `PrevHash` specialized to a single concrete hash type `HashHeader`. The naming also differs: `ChainHash` vs `PrevHash`.

**Implications:** For the Python implementation, we should use the concrete approach (`PrevHash` with a fixed hash type) since this is what the actual implementation does. The polymorphic `ChainHash b` from the spec is a generalization from the Consensus layer; the concrete `PrevHash` is sufficient for our purposes. We should name it `PrevHash` to match the implementation rather than `ChainHash`.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 4. 221e1d79

**Era:** multi-era

**Spec says:** Headers with slot numbers past the wallclock time should be considered invalid if the distance from the immutable tip exceeds s slots, even if the header's slot would otherwise fall within the permissible clock skew allowance. This is a two-condition check: (1) header is in the future past wallclock, AND (2) distance from immutable tip exceeds s slots.

**Haskell does:** The realHeaderInFutureCheck function only checks whether the header's onset time is more than clockSkew seconds before the arrival time (i.e., the header is too far in the future relative to the clock skew). It does NOT check the distance from the immutable tip. The check is purely time-based: if negate(ageUponArrival) > clockSkew, it throws FarFutureHeaderException. There is no parameter 's' (sta

**Delta:** The spec describes a compound condition involving both clock skew AND distance from the immutable tip (exceeding s slots), but the Haskell implementation only checks clock skew. The immutable-tip-distance check for the Genesis-related constraint described in the spec is either implemented elsewhere (likely in the chain sync client's intersection/rollback logic or Genesis-specific code, e.g., section 21.5.3) or is not yet implemented in this code path. This function handles the simpler 'header in

**Implications:** For the Python implementation: (1) The basic future header check (clock skew only) should match this Haskell code. (2) The additional Genesis-related constraint about immutable tip distance needs to be identified in other parts of the codebase or treated as a separate rule. Our Python implementation should implement both checks but should be aware they may live in different modules. The basic check rejects headers whose slot onset is more than clockSkew seconds before the current time.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 5. 309a05d6

**Era:** multi-era

**Spec says:** To append a block: (1) Lock state, (2) Append serialised block to chunk file, (3) Append info to primary and secondary indices, (4) Unlock state with updated info. Writes are not flushed to disk.

**Haskell does:** The implementation does all of the above but also: (a) validates that the block is newer than the current tip (throws AppendBlockNotNewerThanTipError if not), (b) handles chunk boundaries by finalising the current chunk and starting new chunks (possibly skipping chunks), (c) computes backfill offsets for gaps between slots, (d) writes a CRC checksum alongside the block data. The ordering is also s

**Delta:** The spec omits several important implementation details: (1) the monotonicity check that rejects blocks not newer than current tip, (2) chunk boundary handling and chunk skipping logic, (3) backfill slot computation for sparse slots, (4) CRC checksum computation and storage. The write order is chunk file -> secondary index -> primary index, which matters for crash recovery.

**Implications:** Python implementation must: (1) enforce monotonicity of appended blocks (reject blocks <= current tip), (2) handle chunk transitions including skipping multiple chunks, (3) compute and write backfill entries for gaps in relative slots, (4) compute CRC checksums for block data, (5) write in the correct order (chunk, secondary, primary) for crash consistency.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 6. 31d9ffc4

**Era:** multi-era

**Spec says:** When truncating the chain, the resulting chain must always end with a block (filled slot), never an empty slot. If necessary, truncation extends back to the previous chunk.

**Haskell does:** No implementing Haskell production code was provided for analysis. The Haskell test (rollbackToLastFilledSlotBefore) validates that: (1) if no blocks exist before the chunk boundary, the result is Origin, and (2) otherwise the result is the tip of the last block before the chunk boundary. The test uses blocksBeforeInAfterChunk to partition the DB model.

**Delta:** Cannot confirm implementation correctness since no production code was provided. The Haskell test covers the two main cases (Origin vs NotOrigin) but the test appears to be a model-based property test that relies on a blocksBeforeInAfterChunk helper to partition blocks. Our Python implementation must ensure equivalent logic exists.

**Implications:** The Python implementation must: (1) implement a function equivalent to rollbackToLastFilledSlotBefore that scans backwards from a chunk boundary to find the last filled slot, (2) return Origin when no filled slots exist before the given point, (3) correctly cross chunk boundaries when the current chunk has no filled slots, and (4) the tip returned must reference an actual block (not just a slot number).

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 7. 3804d1b5

**Era:** multi-era

**Spec says:** Any upstream node whose chain forks from our chain more than k blocks ago should cause disconnection. This includes nodes on the same chain but more than k blocks behind our tip.

**Haskell does:** The Haskell implementation defines four distinct result variants for chain sync client termination: ForkTooDeep (initial intersection too deep), NoMoreIntersection (chain changed and no new intersection found), RolledBackPastIntersection (server asked rollback past candidate anchor), and AskedToTerminate (explicit control message). The spec's single rule about 'fork more than k blocks ago' is enfo

**Delta:** The spec describes a single disconnection rule, but the Haskell code implements it as three distinct result types that each handle a different scenario where the k-block fork invariant is violated (at initial intersection, after our chain changes, or after a server-requested rollback). A Python implementation must handle all three cases to be spec-compliant, not just the obvious 'initial fork too deep' case.

**Implications:** Our Python implementation must define all four ChainSyncClientResult variants and ensure that the k-block fork depth check is applied in all three relevant scenarios: (1) during initial intersection finding, (2) when re-intersecting after our chain changes, and (3) when processing rollback requests from the server. Missing any of these three code paths would leave a gap where a too-deep fork could go undetected.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 8. 3d2c1d14

**Era:** multi-era

**Spec says:** A node becomes alert (caught up) when BOTH conditions hold: (1) We see every peer up to its tip, AND (2) None of the peers' chains is binary-preferable to our current chain. When alert, valency lower-bound is removed and the Network Layer may reduce valency.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** Missing implementation — the alert/caught-up predicate and its downstream effects (valency relaxation, prefix selection without valency constraint) have no corresponding code to verify against.

**Implications:** The Python implementation must encode the alert predicate as a conjunction of two conditions. Without a reference implementation, we must rely solely on the spec to define correct behavior. Risk of misinterpreting 'see every peer to its tip' (does it mean we have fetched all headers, or that our local view of each peer's chain extends to the peer's announced tip?) and 'binary-preferable' (which specific comparison function?).

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 9. 57b98106

**Era:** multi-era

**Spec says:** DecodeDiskDep is a type class with method decodeDiskDep :: CodecConfig blk -> f blk a -> forall s. Decoder s (ByteString -> a). The context value (f blk a) determines how raw bytes are interpreted, and the decoder produces a function from ByteString to the final decoded value 'a'.

**Haskell does:** No implementing Haskell code was found for analysis.

**Delta:** Cannot verify whether the Python implementation (if any) correctly mirrors the two-phase decoding pattern: first running a CBOR decoder to obtain a function, then applying that function to a raw ByteString slice. Without the Haskell implementation, we cannot confirm the concrete instances (e.g., for Header, AnnTip, etc.) or their encoding formats.

**Implications:** The Python implementation must faithfully reproduce the two-stage decode pattern: (1) decode metadata/context from CBOR to obtain a closure/function, (2) apply that function to the raw byte slice to produce the final value. If this is flattened into a single-step decode, it will diverge from the spec's design and may break compatibility with on-disk formats written by Haskell nodes. Particular attention is needed for the forall s quantification (rank-2 type) which in Python translates to ensurin

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 10. 5989eb49

**Era:** multi-era

**Spec says:** A block is considered stable if it is more than k blocks away from the tip of the chain. Stable blocks are immutable and not subject to rollback.

**Haskell does:** No implementing Haskell code was found for the stability rule itself. The Haskell test (calculateStability) computes a stability window by finding the first active slot in a chain schema, adding 1 for the block itself, plus s (the stability/security parameter), all within a window of size winA. This uses the Ouroboros consensus chain growth window abstraction.

**Delta:** No implementation code to compare against spec. The Haskell test reveals that stability calculation involves: (1) finding the first active (block-producing) slot in a chain schema window, (2) adding 1 for the block itself, (3) adding the security parameter s (SCG parameter), and (4) evaluating this within a consensus window. This is more nuanced than the simple 'more than k blocks from tip' description in the spec.

**Implications:** The Python implementation must correctly model the stability window calculation. The simple 'k blocks from tip' rule from the spec is a simplification; the actual calculation involves chain growth windows and active slot finding. Python tests should verify both the simple conceptual rule and the more detailed window-based calculation.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 11. 5f80d4e2

**Era:** multi-era

**Spec says:** After any truncation during recovery, the resulting chain must end with a block occupying a filled slot. It must not end at an empty slot. If the last filled slot in the current chunk has been removed, truncation continues backward into the previous chunk until a filled slot is found.

**Haskell does:** No implementing Haskell code was provided for the core truncation logic. However, the test code shows that corruption handling (DeleteFile, DropLastBytes, Corrupt) delegates to rollbackToLastFilledSlotBefore and findRollBackPointForOffsetInChunk, which implement the spec invariant by finding the last valid block position.

**Delta:** No implementation code available to compare against the spec. The test code reveals three corruption modes (DeleteFile, DropLastBytes, Corrupt) and two rollback strategies (rollbackToLastFilledSlotBefore for full file deletion, findRollBackPointForOffsetInChunk for partial corruption). The exact algorithm for cross-chunk rollback is not visible.

**Implications:** Python implementation must: (1) handle all three corruption types, (2) ensure rollback always lands on a filled slot, (3) correctly handle cross-chunk rollback when all blocks in current chunk are invalidated, (4) correctly compute valid bytes remaining after partial corruption using the same arithmetic (totalBytes - n for DropLastBytes, n mod totalBytes for Corrupt).

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 12. 64013e90

**Era:** multi-era

**Spec says:** garbageCollect removes all blocks with a slot number strictly less than the given SlotNo (not less than or equal to). This ensures EBBs (which share a slot number with their successor) don't cause the successor to be garbage collected before it is copied to the Immutable DB. The block just copied to the Immutable DB is not itself GC'd until its successor triggers GC.

**Haskell does:** No implementing Haskell code was provided for analysis.

**Delta:** Cannot verify implementation correctness without code. The critical invariant is the strict less-than comparison in the garbage collection predicate.

**Implications:** The Python implementation must use strict less-than (slot < gcSlot) not less-than-or-equal (slot <= gcSlot) when garbage collecting from the Volatile DB. This is a subtle but critical correctness requirement: using <= would cause data loss when EBBs are present, since an EBB and its successor share the same slot number.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 13. 65246dd6

**Era:** multi-era

**Spec says:** The spec defines a clear mapping of VolatileDB operations to RAW lock access levels: getBlockComponent→read, putBlock→append, garbageCollect→write, with specific concurrency semantics (multiple concurrent reads allowed, append concurrent with reads but serialized with other appends, GC requires exclusive lock).

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** Cannot verify whether the implementation correctly maps operations to RAW lock access levels or enforces the specified concurrency constraints, since no code was provided.

**Implications:** The Python implementation must ensure: (1) getBlockComponent uses read-level access allowing full concurrency, (2) putBlock uses append-level access that is concurrent with reads but serialized among appends, (3) garbageCollect uses write-level (exclusive) access blocking all other operations. Without reference implementation code, we must test these properties directly against the spec.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 14. 66d627ee

**Era:** multi-era

**Spec says:** When adding a new block B, the block should be ignored if it is already recorded as known invalid in the invalid blocks cache. Any block in this set is discarded without further processing.

**Haskell does:** The implementation has a nuance based on diffusion pipelining support: when pipelining is OFF, it checks whether the block itself (headerHash hdr) is in the invalid block set. When pipelining is ON, it only checks whether the block's PARENT (headerPrevHash hdr) is in the invalid block set — meaning the tip of the candidate fragment is forgiven for being invalid, but not if it extends an invalid bl

**Delta:** 1) The spec describes a simple 'block is known invalid → discard it' rule, but the implementation conditionally checks either the block itself or its parent depending on diffusion pipelining mode. When pipelining is ON, a block that is itself known invalid will NOT be rejected — only blocks whose parent is invalid are rejected. 2) GenesisHash parent is never checked (vacuously passes). 3) The action on detection is peer disconnection with an InvalidBlock reason, not silent discarding.

**Implications:** A Python implementation must: (1) account for diffusion pipelining support as a configuration parameter that changes which hash is looked up in the invalid blocks set; (2) handle GenesisHash as a no-op (no parent to check); (3) implement the disconnect/rejection semantics rather than simple silent discard. Implementing only the spec's simple 'discard if invalid' logic would be incorrect when pipelining is enabled, as it would reject blocks that Haskell would accept (the tip itself being invalid 

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 15. 6f86559d

**Era:** multi-era

**Spec says:** When recovering from a backward clock change, the system should reach a state equivalent to one where the clock was never wrong. This may require moving blocks from the immutable DB back to the volatile DB, depending on how far back the clock moved and the overlap between immutable and volatile DBs.

**Haskell does:** No implementing code was found for this rule. The Haskell consensus layer likely handles this in the ChainDB initialization/recovery logic, but the specific code was not provided for analysis.

**Delta:** Cannot verify whether the Haskell implementation faithfully moves blocks from immutable DB back to volatile DB on backward clock change recovery, or whether it correctly accounts for the two key factors (clock offset magnitude and DB overlap size).

**Implications:** The Python implementation must handle backward clock changes by: (1) detecting that the system clock has moved backward, (2) determining which blocks in the immutable DB were prematurely immutabilized due to the incorrect clock, (3) moving those blocks back to the volatile DB if the overlap is sufficient, and (4) re-running chain selection. Without reference Haskell code, we must design this from the spec description and test thoroughly against edge cases.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 16. 7a7cf51d

**Era:** multi-era

**Spec says:** selectPrefix takes a NonEmpty list of (AnchoredFragment x, IsPeerTip) pairs and returns an AnchoredFragment x that is a prefix of one of the given fragments. PRECONDITION: all fragments are anchored at the same point. The algorithm finds the common prefix P of all fragments, anchors the lookahead window there, applies Steps 1 & 2 from the Report, and prepends P to the result.

**Haskell does:** The provided code is sharedCandidatePrefix (a helper/wrapper), not selectPrefix itself. sharedCandidatePrefix takes curChain and candidates, splits each candidate after the immutable tip, and when there is no intersection with the immutable tip, it assumes the candidate fragment is empty and anchored at the immutable tip (see Note [CSJ truncates the candidate fragments]). It then calls stripCommon

**Delta:** 1) The implementing code shown is sharedCandidatePrefix, a preprocessing step that normalizes candidate fragments relative to the immutable tip before common-prefix extraction — it is not the full selectPrefix algorithm. 2) The fallback behavior when a candidate doesn't intersect the immutable tip (returning an empty fragment anchored at the immutable tip) is an implementation detail not described in the spec's selectPrefix contract. 3) The spec's precondition that all fragments are anchored at 

**Implications:** Python implementation must: (1) handle the case where a candidate fragment does not intersect the immutable tip by treating it as an empty fragment anchored at that tip; (2) split candidate fragments after the immutable tip before computing the common prefix; (3) use stripCommonPrefix (or equivalent) to factor out the shared prefix from the suffixes; (4) ensure the full selectPrefix pipeline (Steps 0-3) is implemented, not just this preprocessing step.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 17. 8d81c0ba

**Era:** shelley

**Spec says:** Reward accounts are account-style (not UTxO), can only receive funds via the reward payout mechanism (never via normal transactions), and can only be withdrawn from by normal transactions that include a witness for the stake address.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** Cannot verify implementation correctness without code. The rule defines fundamental invariants about reward accounts that must be enforced across transaction validation, reward distribution, and withdrawal processing.

**Implications:** The Python implementation must enforce three key invariants: (1) reward accounts use account-style balance tracking (a single running balance, not individual UTxOs), (2) no transaction output can target a reward account address — only the epoch reward payout mechanism can credit them, (3) withdrawals from reward accounts require a valid witness (signature or script) for the corresponding stake credential.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 18. 8e68d7e6

**Era:** multi-era

**Spec says:** The chain database effectively performs longest-chain selection (rather than density-based prefix selection), so the existing chain selection lemma and implementation can be reused without modification. This avoids needing to implement a full prefix selection mechanism that examines the entire volatile database on every new block.

**Haskell does:** The implementation in chainSelectionForBlock constructs preferable candidates via constructPreferableCandidates (which takes a 'weights' parameter from getPerasWeightSnapshot), then selects the best valid candidate via chainSelection with a chainSelEnv that includes those weights. This suggests the implementation does NOT purely use longest-chain selection — it incorporates Peras weight/boosting i

**Delta:** The spec rule states that longest-chain selection is sufficient and the existing lemma/implementation can be used 'as-is'. However, the Haskell code integrates a Peras weight snapshot (via getPerasWeightSnapshot) into both candidate construction (constructPreferableCandidates) and the chain selection environment (mkChainSelEnv). This means chain selection is not purely length-based but also considers protocol-specific weights, which is a modification beyond the 'existing implementation used as-i

**Implications:** For the Python implementation: (1) We need to decide whether to implement pure longest-chain selection or also incorporate weight-based selection as the Haskell code does. (2) If we follow the Haskell implementation, we need to implement weight snapshot retrieval and integrate it into candidate construction and selection. (3) The spec's claim that no modification is needed appears to be aspirational or outdated — the actual implementation has been extended with weight-based selection. (4) Our Py

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 19. 92489dcf

**Era:** multi-era

**Spec says:** When garbage collection is triggered for slot s, all blocks with a slot number strictly less than s must be removed from the Volatile DB.

**Haskell does:** The implementation delegates to VolatileDB.garbageCollect which operates at the file level, not individual block level. The model test (garbageCollectModel) removes entire files where: (1) the file is NOT the current file, AND (2) the maximum slot number in the file is strictly less than the GC slot. This means blocks with slot < s that reside in the current file or in a file containing any block 

**Delta:** The spec says ALL blocks with slot < s are removed. The Haskell implementation removes blocks at file granularity: only entire files whose maximum slot is < s (and which are not the current file) are removed. Blocks with slot < s that share a file with blocks having slot >= s, or that are in the current file, survive garbage collection. This is a deliberate implementation trade-off (coarser granularity) that is weaker than the spec guarantee.

**Implications:** A Python implementation could either: (1) faithfully implement the spec and remove all individual blocks with slot < s (stricter, simpler), or (2) mirror the Haskell file-based approach. If we implement the spec literally, our GC will be more aggressive than Haskell's. Tests should verify the core invariant (blocks with slot < s are eligible for removal) but also account for which granularity model we choose. The invalid blocks cache filtering (slot >= slotNo) should also be replicated.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 20. 941f5231

**Era:** shelley

**Spec says:** At the end of each epoch, the system identifies all stake addresses contributing to each pool and computes rewards per stake address. Rewards are paid out to reward accounts and accumulate if not withdrawn.

**Haskell does:** mkPoolRewardInfo computes per-pool reward info including: (1) If a pool made no blocks, returns Left with relative stake (StakeShare sigma) for ranking purposes only. (2) If pool made blocks, computes maxPool reward (set to zero if pledge > selfDelegatedOwnersStake), apparent performance, pool reward pot (floor of appPerf * maxP), and operator reward. The rewardOld test function aggregates rewards

**Delta:** Two notable implementation details beyond the spec: (1) Pledge checking: if pledge exceeds self-delegated owner stake, maxPool is set to mempty (zero), effectively punishing pools that don't meet their pledge. (2) Post-Allegra hardfork changes reward aggregation from Map.unions (first-writer-wins for duplicate keys) to Map.unionsWith (<>) (additive aggregation for stake addresses delegating to multiple pools or appearing in multiple reward maps). The spec doesn't mention these mechanics explicit

**Implications:** Python implementation must: (1) Handle the pledge vs self-delegated-owners-stake comparison correctly (zero reward if pledge not met). (2) Use floor (not round/ceiling) when converting rational pool reward to Coin (rationalToCoinViaFloor). (3) Implement the correct reward aggregation strategy based on protocol version (unions vs unionsWith for Allegra hardfork). (4) Return only relative stake (not rewards) for pools that produced no blocks. (5) Handle potential division-by-zero for totalStake us

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 21. a41bd8e3

**Era:** shelley

**Spec says:** The transaction fee is calculated as: fee = a + b * x, where 'a' is a fixed constant (per-transaction overhead), 'b' is a per-byte cost constant, and 'x' is the transaction size in bytes. The formula is strictly: a + b * x.

**Haskell does:** The Haskell implementation computes: minfee = a * txsize + b + txscriptfee(prices, totExUnits) + scriptsCost(pp, refScriptsSize). Note two divergences: (1) the roles of 'a' and 'b' are swapped — 'a' is used as the per-byte multiplier (a * txsize) and 'b' is the fixed constant, whereas the spec says 'a' is the fixed constant and 'b' is the per-byte cost; (2) two additional additive terms are includ

**Delta:** 1) Parameter naming is swapped: in the spec fee = a + b*x (a=fixed, b=per-byte), but in Haskell it is a*txsize + b (a=per-byte, b=fixed). This is a naming/convention difference — the underlying linear formula is the same, just with swapped parameter names. 2) The Haskell implementation adds two extra fee components not mentioned in the basic spec formula: (a) txscriptfee covering Plutus script execution costs based on execution units and prices, and (b) scriptsCost covering reference script size

**Implications:** For the Python implementation: (1) Be very careful about parameter naming — if following the spec literally, 'a' is the fixed fee and 'b' is per-byte, but if following the Haskell code, the convention is reversed. The protocol parameter fields in the Haskell codebase use 'a' as per-byte and 'b' as fixed. Our Python implementation must match the actual on-chain protocol parameter semantics (a=per-byte, b=fixed) rather than the spec's stated convention. (2) The minimum fee calculation must also in

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 22. abbd8f72

**Era:** multi-era

**Spec says:** Algorithm maxvalid-bg iterates over candidates sequentially, comparing each Ci against the current Cmax. For each candidate within k blocks of the fork point: Condition A checks if |Ci| > |Cmax| (longer chain wins), and Condition B checks density in a window of s slots after the last common block. The comparison is always between the current candidate and the running Cmax.

**Haskell does:** The Haskell implementation sorts all candidates by compareChainDiffs (which incorporates both chain length preference and density-based comparison via ChainOrderConfig/weights), then processes them in sorted order via a 'go' loop. It validates candidates (checking block validity), handles truncation of rejected blocks, and re-sorts remaining candidates when a prefix is valid. The comparison uses p

**Delta:** 1) The spec iterates sequentially updating Cmax; Haskell sorts candidates best-first and takes the first fully valid one. This is semantically different when candidates have invalid blocks: Haskell can fall back to the next-best candidate, while the spec assumes all candidates are valid. 2) The spec's Condition B uses a fixed density window parameter 's'; Haskell uses SelectionWeights and compareChainDiffs which encapsulates this logic but may parameterize it differently. 3) The Haskell implemen

**Implications:** Python implementation must: (1) Decide whether to follow spec's sequential Cmax update or Haskell's sort-then-validate approach — for pure chain selection without validation, they should yield the same result. (2) Correctly implement both Condition A (length comparison) and Condition B (density in s-slot window). (3) Ensure the fork-distance check (at most k blocks) is applied correctly. (4) If implementing LoE trimming, follow Haskell's trimToLoE logic which is not in the spec. (5) The density 

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 23. b52d5391

**Era:** multi-era

**Spec says:** The closeDB operation closes the Volatile DB and releases all opened resources (including open file handles). After closeDB has been called, invoking any other operation on the database must result in an exception.

**Haskell does:** No implementing code was provided for analysis.

**Delta:** Cannot verify whether the Haskell implementation correctly guards all API operations against use after close, whether closeDB is idempotent, or whether resource release is complete. Without code, we cannot confirm the exception type used or whether edge cases (double close, concurrent close) are handled.

**Implications:** The Python implementation must: (1) track an 'is_closed' state and check it at the entry point of every public API method, raising a specific ClosedDBError; (2) ensure all file handles and resources are released on close; (3) decide on idempotency semantics for double-close. Without reference Haskell code, we rely solely on the spec and should test all API surface methods for post-close behavior.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 24. bb1435ff

**Era:** shelley

**Spec says:** Reward accounts are account-style (not UTxO), paid into only by the reward payout mechanism (never by normal transactions), and withdrawn from only by normal transactions that include a witness for the corresponding stake address.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** Cannot verify implementation conformance since no Haskell code was provided. The Python implementation must be built directly from the spec.

**Implications:** The Python implementation must enforce three invariants: (1) reward accounts use account-style balance tracking (a single running balance, not a set of UTxOs), (2) only the reward payout mechanism can credit reward accounts, (3) withdrawals require a valid witness for the stake address. Any deviation from these invariants is a spec violation.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 25. c2de547c

**Era:** multi-era

**Spec says:** During Volatile DB recovery, when a block fails to deserialise or is detected as corrupt (with full validation enabled), the file is truncated to the last valid block before the corrupt one. No attempt is made to recover blocks after the corrupt block in the same file.

**Haskell does:** No implementing code was found. The Haskell test `fileTruncateTo` implements a pure function that, given a codec config, a `validUntil` byte offset, and a list of blocks in a file, returns only those blocks whose cumulative serialised size fits within `validUntil`. It walks the block list accumulating offsets and stops (drops all remaining blocks) as soon as the next block would exceed the `validU

**Delta:** No production implementation was provided to compare against. The Haskell test helper `fileTruncateTo` serves as a reference/oracle for the truncation logic: it is a pure fold that accumulates block sizes and truncates at the first block whose end offset exceeds `validUntil`. This implicitly confirms the spec rule that no blocks after the corrupt point are recovered.

**Implications:** The Python implementation must replicate this truncation semantics exactly: (1) walk blocks in order accumulating byte offsets, (2) stop including blocks as soon as any block's end offset exceeds the valid-until boundary, (3) never attempt to recover subsequent blocks even if they might individually be valid. The `validUntil` offset must be computed as the byte offset of the last successfully validated block's end.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 26. c4d8e69f

**Era:** multi-era

**Spec says:** Corrupted blocks must be detected and deleted from the Volatile DB. Full recoverability is not paramount due to small size and ability to re-download.

**Haskell does:** The Haskell model test simulates three corruption modes: (1) DeleteFile - removes the file entirely from the index, (2) DropLastBytes n - truncates the file by removing the last n bytes (clamped to 0), (3) Corrupt offset - simulates a bitflip by truncating to (offset mod size) bytes. In all cases, the model adjusts the fileIndex to reflect the expected post-recovery state, where corruption is dete

**Delta:** No implementing Python code exists yet. The Haskell test uses a model-based approach where corruption in the real filesystem (bitflip) is modeled as truncation in the model, because the implementation detects corruption via integrity checks and truncates to the last known-good boundary. This implies the Volatile DB must have integrity checking (e.g., checksums) that detects mid-block corruption and truncates accordingly.

**Implications:** The Python implementation must: (1) detect corrupted blocks via integrity checks (checksums/hashing), (2) delete or truncate corrupted data rather than serving bad blocks, (3) handle file deletion gracefully during recovery, (4) handle partial file truncation, and (5) model corruption-as-truncation behavior where a bitflip at offset X causes data from X onward to be discarded.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 27. d9973ace

**Era:** shelley

**Spec says:** The transaction fee is calculated as: fee = a + b * x, where 'a' is a fixed constant (per-transaction overhead), 'b' is a per-byte cost, and 'x' is the transaction size in bytes. The formula is a + b * x.

**Haskell does:** The Haskell implementation computes minfee as: pp.a * tx.body.txsize + pp.b + txscriptfee(pp.prices)(totExUnits tx) + scriptsCost pp (refScriptsSize utxo tx). This means: (1) the roles of 'a' and 'b' are swapped compared to the spec — 'a' is used as the per-byte multiplier and 'b' is used as the fixed constant, and (2) there are two additional additive terms: a script execution fee based on ExUnit

**Delta:** Two divergences: (1) The parameter naming is swapped — in the spec 'a' is the fixed constant and 'b' is the per-byte rate, but in Haskell 'a' is the per-byte rate (multiplied by txsize) and 'b' is the fixed constant. This is effectively a notational swap: spec says a + b*x, code computes a*x + b. (2) The Haskell code adds two extra fee components not mentioned in the basic spec formula: txscriptfee (for Plutus script execution units) and scriptsCost (for reference script sizes). These reflect la

**Implications:** For a Python implementation: (1) Be very careful about which protocol parameter is the fixed fee and which is the per-byte fee — the Haskell code uses 'a' as per-byte and 'b' as fixed, opposite to the spec's naming convention. (2) The basic fee formula from the Shelley spec is necessary but not sufficient for post-Alonzo eras. The Python implementation must also add the script execution fee (based on ExUnit prices) and the reference scripts cost to compute the correct minimum fee. If only the ba

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 28. fd1d2386

**Era:** multi-era

**Spec says:** When the chain sync client looks for an intersection, it sends points from the current volatile chain fragment. The offsets used to select points should be computed based on the security parameter k and the actual length of the volatile fragment (maxOffset). If the volatile fragment is shorter than k, fewer points are sent. If the volatile DB is entirely erased, only the immutable tip (the anchor 

**Haskell does:** The implementation computes maxOffset = AF.length ourFrag (the length of the volatile/current chain fragment), then calls mkOffsets k maxOffset to generate offset indices, and selects points from ourFrag at those offsets via AF.selectPoints. When ourFrag is empty (volatile DB erased), maxOffset=0, offsets will be minimal/empty, and the only point available would be the anchor point of ourFrag (the

**Delta:** The spec states that in the extreme case (empty volatile DB), 'only a single point is available (the tip of the immutable database I)'. The code relies on AF.selectPoints on an empty fragment returning an empty list, and then SendMsgFindIntersect with an empty points list. The immutable tip (anchor) is NOT explicitly added to the points list. This means with a completely empty volatile fragment, the node sends zero intersection points rather than the single immutable tip point. The upstream peer

**Implications:** In Python implementation, we need to decide: (1) Follow the Haskell code literally — send only points from AF.selectPoints on the volatile fragment (empty list when volatile DB is erased), OR (2) Follow the spec — explicitly include the immutable tip/anchor as a fallback intersection point when the volatile fragment is empty. The Haskell behavior may be intentional (the anchor is genesis when immutable chain is empty) or may be a subtle divergence. Our Python implementation should document this 

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---


## Storage — API shape of the Python storage contracts

**Spec reference:** none (implementation shape); Haskell `Ouroboros.Consensus.Storage.ImmutableDB.API`, `Ouroboros.Consensus.Storage.VolatileDB.API`, `System.FS.API` (fs-api 0.4.0.0)
**Era:** all
**Spec says:** nothing; the storage databases are an implementation concern of ouroboros-consensus.
**Haskell does:** each database is a record of `m`-polymorphic actions; queries are `STM` transactions (`getTip`, `getBlockInfo`, `filterByPredecessor`, `getMaxSlotNo`), `stream` allocates its iterator in a `ResourceRegistry`, errors carry a `PrettyCallStack`, `MaxSlotNo` and `WithOrigin` are their own types, and fallible lookups return `Either`.
**Delta:** the Python contracts (`vibe.cardano.storage.{immutable_db,volatile_db,fs}.api`) keep every record field, type and constructor in Haskell order, but: `STM` getters are synchronous methods returning a consistent snapshot (`get_block_info()` and `filter_by_predecessor()` return a function over that snapshot, as the Haskell `STM (a -> b)` does); iterators are closed by their owner (no `ResourceRegistry` argument; an ImmutableDB iterator dropped without being closed releases its chunk handle when garbage-collected, as the registry would when it closes); `PrettyCallStack` fields are dropped; `Either e a` is returned as `a | e`. `WithOrigin`, `Point`, `ChainHash`, `MaxSlotNo` and the fragment `Anchor` are the network contract's types, and `RealPoint` is `vibe.cardano.consensus.block.real_point.RealPoint`, its own type as in Haskell, with `real_point_to_point` and `point_to_with_origin_real_point` as the conversions. fs-api `HasFS` is mirrored from fs-api 0.4.0.0 (the version cardano-node 11.2.4 builds against), frozen as a golden excerpt because fs-api is not vendored.
**Implications:** observable behaviour is unchanged: which blocks are returned, which lookups miss, which misuses raise and the on-disk files are the Haskell ones. Implementations must take the snapshot atomically under the database lock so a snapshot never mixes two states, which is what the `STM` read guarantees in Haskell. The contract test (`tests/conformance/storage/test_storage_runtime_contracts.py`) fails if a future Haskell pin adds or reorders a field or constructor.
**Discovered during:** M7.2.0 (VNODE-440), storage and runtime contracts


## Storage — the VolatileDB ignores its validation policy after an unclean shutdown

**Spec reference:** none (storage is an implementation concern). Haskell: `maybeValidateAll` (`vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs:516-522`), `ensureValidateAll` (`.../ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Args.hs:162-175`), `ValidationPolicy` (`.../Storage/ImmutableDB/Impl/Types.hs:66-85`), `BlockValidationPolicy` (`.../Storage/VolatileDB/Impl/Types.hs:63-66`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** when the `clean` marker is missing at start-up, the ChainDB opens with `ValidateAllChunks` (every chunk and index file checked, truncated at the first invalid block) and `ValidateAll` (every VolatileDB block checked).
**Delta:** none since M7.2.7b and m7.2.6b. Since M7.6.9d the boot passes `maybe_validate_all` (`node/chain_db_open.py`, over `ensure_validate_all` in `storage/chain_db/args.py`) to `open_chain_db` as Haskell's `runWith` does (`Node.hs:516-522`), and both stores open with the policies `complete_chain_db_args` gives: the ImmutableDB in place with `ValidateAllChunks` and the VolatileDB with `ValidateAll`, each with the one `nodeCheckIntegrity` (`consensus/hardfork/combinator/init_storage.py` `node_check_integrity` of the decoded `HardForkBlock`, which calls `verify_block_integrity`; `tests/node/test_node_boot.py` boots through it). From M7.2.7b to M7.6.9d the run shell built the same policies itself (`run.ChainDbArgs.ensure_validate_all`, `_open_immutable_db`, `_open_volatile_db`, deleted). The remaining differences of that check are the entry "VolatileDB `ValidateAll`: two cases where the check differs from Haskell's" below. History: until M7.2.7b the VolatileDB always opened with `NoValidation` and the policy was only logged, because its integrity check failed closed (entry "VolatileDB `ValidateAll` fails closed", resolved by m7.2.6b and M7.2.7b and now the "two cases" entry).
**Implications:** after an unclean shutdown every volatile block's KES signature and body hash are checked, as in Haskell, and a file is cut at the first block that fails (`Truncate (BlockCorruptedErr hash)`), measured at about 0.6 ms per block on the 774-block preview fixture. A Byron block is checked with Byron's own check since M7.2.7b (entry "the Byron integrity check fails closed", now closed). The marker protocol itself (`protocolMagicId`, `lock`, `clean`, `TraceLastShutdownUnclean`) already matches Haskell, except that vibe fsyncs a new `protocolMagicId` and writes again a cut one that is alone in the root (entry "the DB marker is fsynced when it is created").
**Status:** closed at M7.2.7b (VNODE-480) and m7.2.6b (VNODE-698).
**Discovered during:** M7.2.8 node checked DB (VNODE-493)

## Storage — `ExitReason` classifies only the contract storage errors

**Spec reference:** none. Haskell: `toExitReason` (`vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/Exit.hs:96-144`), `exceptionRequiresRecovery` (`.../Node/Recovery.hs:64-74`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** every file-system `IOException` reaches `toExitReason` wrapped as an `FsError` by `ioHasFS`, and every ImmutableDB, VolatileDB and ChainDB failure has its own type, so a corrupt chunk is always `DatabaseCorruption` and the `clean` marker is not written.
**Delta:** `vibe.cardano.node.exit.to_exit_reason` is the same function over the storage contract classes (`FsError`, `ImmutableDBError`, `VolatileDBError`, `ChainDbFailure`). The ImmutableDB and VolatileDB the node runs are the ports (since M7.2.7 and M7.2.6) and raise those classes; ~~the pre-M7.6 ChainDB and LedgerDB still raise plain Python exceptions (`OSError`, `ValueError`, `struct.error`), which it classifies as `Other`, as Haskell would classify an unknown exception~~ (deleted in M7.6.9d: the ported ChainDB and LedgerDB raise the contract classes; the ledger store's own `sqlite3` errors remain unclassified, see the next entry).
**Implications:** a crash caused by a corrupt ledger snapshot, or by an error the legacy ChainDB raises itself, writes `clean`, so the next start skips the full validation that Haskell would run. The M7.2.8b (VNODE-711) interim for the ImmutableDB is closed at M7.2.7b: a failed chunk append raised a raw `OSError` from the legacy store, which ended the node but as `Other`, so `clean` was written. The ported ImmutableDB wraps its I/O in `FileSystemError` (`FsError`), which `to_exit_reason` classifies by its `fs_error` (disk full, permissions or `DatabaseCorruption`): no `clean` marker, and the next start runs `ValidateAllChunks`/`ValidateAll`, as Haskell's `copyToImmutableDB` (Background.hs:196-202) intends (the exit reasons in `test_storage_failure_exit.py::test_is_storage_failure_table`; the ported copy runner's failure reaching the registry owner in `chain_db/test_impl.py::test_a_failing_background_thread_reaches_the_registry_owner`; the legacy ChainDB's inline-copy test went with it in M7.6.9d). The VolatileDB the node runs is the port as well, so a failed block write (the M7.0.14 cut) is `DatabaseCorruption` with no `clean`, as in Haskell.
**Discovered during:** M7.2.8 node checked DB (VNODE-493)

## Storage — the legacy block processor catches every non-storage exception

**Spec reference:** none (runtime supervision is not in the formal specs). Haskell: `launchBgTasks`, `addBlockRunner`, `copyToImmutableDB` and `snapshotRunner` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Background.hs:107-143`, `:670-719`, `:161-210`, `:365-394`); the forger's `addBlockAsync` (`vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel/Forge.hs:279-300`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** the ChainDB's runners are `forkLinkedThread`s of its registry and catch nothing. `addBlockRunner`'s `bracketOnError` only fails the waiting caller with `FailedToAddBlock` and closes the queue, then rethrows; `copyToImmutableDB` lets the `appendBlock` failure out ("This exception will make sure that we shut down the node and that the next time we start, validation will be enabled", Background.hs:196-198); `snapshotRunner` copies to the ImmutableDB and writes the snapshots with no handler. Any exception in a runner ends the node with exit status 1, and `toExitReason` decides the `clean` marker.
**Delta:** until the ChainDB cutover the node runs legacy stand-ins: ~~the shared and inline block processors (`node/peer_manager.py`)~~ (deleted with `PeerManager` at M7.7.12c: the per-peer block-fetch client hands each block to `addBlockAsync` itself, and nothing catches), the ChainDB's inline copy (`ChainDB._maybe_advance_immutable`, `advance_immutable`), ~~the snapshot loop (`node/run.py` `_snapshot_loop`)~~ (deleted in M7.6.9d: the ported ChainDB's `snapshotRunner` writes the snapshots) and the forge loop's store (`node/forge_loop.py`). Since M7.6.9d the boot opens the ported ChainDB through `open_chain_db`, whose background threads (`addBlockRunner`, the copy, GC, the snapshot runner, the LedgerDB task watcher) are linked threads of the node's registry, which runs `closeDB` after the node's threads; the block processors, the copy and the forge loop listed here move onto it in the cutover's step 2. Since M7.6.9d step 2 the block processors and the forge loop hand their blocks to the ported ChainDB (`addBlockAsync`), and the processors' catch-all is deleted: any exception ends them, and so the node. Since M7.2.8b the block processors and the snapshot loop are linked tasks of the node's registry (labels `ChainDB.addBlockRunner`, `ChainDB.addBlockRunner.inline-<peer>` and `ChainDB.snapshotRunner`), and each catch-all re-raises a storage failure (`node/exit.py` `is_storage_failure`: anything `toExitReason` classifies as `DatabaseCorruption`, `DiskFull` or `InsufficientPermissions`, and any raw `OSError`), so a storage failure ends the node as in Haskell. Every other exception is still caught: ~~the processors log `Block process error` and drop the block (unless `VIBE_STRICT_SYNC` is set, which re-raises it and now ends the node),~~ the copy skips the block at debug level (STOR-IV-1), ~~the snapshot loop logs `Snapshot failed`,~~ and the forge loop logs `Failed to forge block`. The legacy ChainSel runner thread (`ChainDB.start_chain_sel_runner`) is still the ChainDB's own unlinked thread; it hands each block's exception back to the `add_block` caller, so only a failure of its loop machinery itself would go unseen.
**Implications:** a bug on the legacy path (a `ValueError`, a `RecursionError`) can still be swallowed and the block dropped, where Haskell would stop the node and revalidate. A ledger state-store error that is not an `OSError` (`sqlite3.OperationalError` from the StateStore) is not classified either; the store raises `FsError` on its own directory-fsync failure. A persistent storage fault (a full disk, a dead volume) now gives an exit-1 restart loop, each start validating everything after a corruption, which is what Haskell does. The block processors' catch-all went with `PeerManager` (M7.7.12c) and the copy's with the legacy ChainDB (M7.6.9d step 4), whose ported runners are forked on the registry. The forge loop's catch-all, the predicate's last caller (the connector classifies with its own `shuts_down_node`, gap entry "the connector's rethrow policy" in `networking.md`), goes with `forge_loop.py` (M7.8.15), and with it `test_the_forge_loop_legacy_catch_all_still_logs_other_errors` (`packages/vibe-cardano/tests/node/test_storage_failure_exit.py`).
**Status:** temporary; the block processors' half closed in M7.6.9d step 2, and the processors themselves, with their tests, are deleted at M7.7.12c (VNODE-567) with `PeerManager`; nothing of them is left to test. ~~Left: the legacy copy and ChainSel runner (removed with the legacy ChainDB in the later M7.6.9d steps)~~ (deleted with the legacy ChainDB in M7.6.9d step 4: the copy and `addBlockRunner` are the ported ChainDB's linked threads). Left: the forge loop's `Failed to forge block` log of a non-storage error (the loop re-raises storage failures: `test_the_forge_loop_lets_a_storage_failure_out` and `test_the_forge_loop_legacy_catch_all_still_logs_other_errors` in `packages/vibe-cardano/tests/node/test_storage_failure_exit.py`; deleted with `forge_loop.py` by M7.8.15).
**Discovered during:** M7.0.14 power-loss run A, caveat 2 (VNODE-711): under LazyFS faults the Haskell 11.2.4 control exited 1 in 28 of 36 ImmutableDB-append and VolatileDB-write cuts, while vibe logged `Block process error: FsError ...` and ran on until killed.

## Storage — the ChainDB's VRF tiebreak value is the legacy header decoder's `vrf_output`

**Spec reference:** Ouroboros Praos chain selection (lower VRF output wins a tie); Haskell: `tiebreakerView` (`vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Protocol.hs:32-41`), `pTieBreakVRFValue` (`.../Shelley/Protocol/TPraos.hs:139`, `.../Shelley/Protocol/Praos.hs:142`), `comparePraos` (`vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos/Common.hs:125-168`).
**Era:** Shelley and later
**Spec says:** of two chains of equal length, the one whose tip has the lower VRF output is preferred.
**Haskell does:** the tiebreaker view is a function of the header: `PraosTiebreakerView` with the slot, issuer, issue number and `pTieBreakVRFValue`, which is the leader VRF output (`bheaderL`) under TPraos (Shelley to Alonzo) and the single VRF result (`hbVrfRes`) under Praos (Babbage, Conway). `comparePraos` compares the VRF outputs, restricted by slot distance from Conway on (`shelleyVRFTiebreakerFlavor`), and breaks a tie of the same issuer and slot by issue number.
**Delta:** `ChainDB` reads the VRF output from the block's stored header too (`chaindb.header_vrf_output` over `GetNestedCtxt` and `GetRawHeader`), so a block restored from the VolatileDB after a restart carries the same value as before it. The value is the legacy header decoder's `vrf_output`: Babbage and Conway `vrf_result[0]`, which is Haskell's; Shelley to Alonzo `nonce_vrf[0]`, where Haskell uses the leader VRF. The comparison is the raw output bytes (lower wins, equal keeps the tip), without the issuer and issue-number rule or the Conway slot restriction. A test checks the value against the old stored one on all 1,666 Alonzo and Conway fixture blocks after a reload (`tests/storage/test_chaindb_volatile_cutover.py`).
**Implications:** on preview and mainnet today (Conway) the value is Haskell's; a tie between Shelley-to-Alonzo blocks, and the issue-number and slot-distance rules, can still pick a different tip. M7.3.5 replaces the value with `PraosTiebreakerView`, and the chain selection module M7.6.6 ports `comparePraos`.
**Status:** ~~temporary; removed by M7.3.5 and M7.6.6.~~ Closed in M7.6.9d (step 4): `storage/chaindb.py`, `select_view_bridge.py` and `test_chaindb_volatile_cutover.py` are deleted; the node orders chains with the ported ChainSel's hard fork chain order.
**Library port (M7.6.6b):** `vibe.cardano.consensus.hardfork.cardano.chain_sel` is Haskell's tiebreaker over typed headers: `PraosTiebreakerView` with the leader VRF under TPraos and `hbVrfRes` under Praos (`consensus/shelley/block.py` `p_tie_break_vrf_value`), `comparePraos` with each era's flavor and the across-era rule. The ported ChainSel uses it (`packages/vibe-cardano/tests/storage/chain_db/test_chain_sel_cardano.py`); the node keeps this legacy value until the 6.9 cutover deletes `storage/chaindb.py` and `select_view_bridge.py`.
**Discovered during:** M7.2.6 (VNODE-470), VolatileDB cutover

## Storage — `HardForkTiebreakerView` lives in `protocol_chain_sel.py`, not the HFC protocol module

**Spec reference:** none. Haskell: `HardForkTiebreakerView`, its `Ord` and `ChainOrder` instances, `tiebreakerView` and `projectChainOrderConfig` of the `ConsensusProtocol (HardForkProtocol xs)` instance (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Protocol.hs:74-106`, `:161-183`); `acrossEraSelection` (`.../HardFork/Combinator/Protocol/ChainSel.hs:124-215`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** the view type and its instances sit next to the HFC `ConsensusProtocol` instance in `Protocol.hs`, which imports `acrossEraSelection` from `Protocol/ChainSel.hs`.
**Delta:** vibe keeps the view, its `compare` and `preferCandidate`, `tiebreaker_view` and `project_chain_order_config` in `consensus/hardfork/combinator/protocol_chain_sel.py` with `across_era_selection`, and leaves `consensus/hardfork/combinator/protocol.py` (the header-validation half of the instance, owned by another module) untouched. The functions are the same and take the per-era instances explicitly (`SingleEraChainSel`), as Haskell's `hcmap` over the `SingleEraBlock` dictionaries does.
**Implications:** none for behaviour; a reader looking for the select view of the HFC protocol finds it one module over.
**Status:** permanent (module layout).
**Discovered during:** M7.6.6b, ChainSel's Cardano instances

## Storage — a pre-cutover `volatile/` is ignored and the Praos nonce cache is not part of the ChainDB

**Spec reference:** none. Haskell: `mkOpenState` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/VolatileDB/Impl/State.hs:303-343`), `initialChainSelection` (`.../Storage/ChainDB/Impl/ChainSel.hs:130-180`), `chainSelSync` (`.../ChainSel.hs:450-457`), LedgerDB `initialize` and `replayStartingWith` (`.../Storage/LedgerDB/API.hs:532-550`, `:664-678`), `reupdateChainDepState` (`vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos.hs:505-516`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** the VolatileDB opens only `blocks-N.dat` files and traces any other name as `InvalidFileNames`; an empty VolatileDB starts the chain at the ImmutableDB tip anchor, which carries the tip's block number. The `ChainDepState` (the nonces) lives in the LedgerDB's ledger states and is rebuilt on start from a snapshot and the stored blocks, so it always matches the selected chain.
**Delta:** a database written before M7.2.6 has one `<hash>.block` file per volatile block. The node does the same as Haskell with them: they are traced, logged once as a warning, and never read or deleted; the chain starts at the ImmutableDB tip, with the block number from the tip block's header (`node/run.py` `_restore_selected_chain`), and the newer blocks are fetched again. The nonces live in `praos_state.cache.json`, which the ChainDB writes after each adoption, after the block's `put_block` (so never ahead of the blocks on disk, unlike the buffered pre-port store), to a temporary file renamed into place. The cache names no block, so the boot matches its `lab_nonce` (the last applied block's predecessor) against the restored chain (`node/run.py` `_reconcile_praos_cache`): kept at the tip; caught up from the VolatileDB when it matches an earlier block (a kill between the write and the cache write); otherwise renamed to `.stale` so the Mithril bootstrap rebuilds the nonce from the ImmutableDB, or kept with an error when the database is not Mithril-restored (no Haskell snapshot in `ledger/`, since M7.2.7).
**Implications:** on a pre-cutover database the cache describes the old tip, ahead of the ImmutableDB tip, and is set aside. A predecessor names a block only up to its siblings: a cache written at a sibling of a block on the restored chain (a fork that the restart, which breaks equal-length ties by slot and hash, selects differently) is taken for that block. A database that is not Mithril-restored has nothing to rebuild a mismatched cache from. The cache is the legacy `consensus.praos_state.PraosState`, the state the live ChainDB path applies blocks to, so the catch-up computes what an uninterrupted run would have; it stays the legacy PraosState until the S3a post-C2 wiring module moves the ChainDB to `consensus.protocol.praos.PraosState` (see M7.3.3 remaining). All of this goes away when LedgerDB V2 (M7.6.x) keeps the nonces with the ledger states and the cache is removed. The temporary file is renamed into place without an fsync of the file or of its directory (`storage/chaindb.py`, the cache write after each adoption), so a power cut can leave the cache empty: in the M7.0.14 LazyFS power-loss runs it was empty after 19 of 20 cuts, and a fork switch after the restart could not compute the nonce (VNODE-710). Haskell has no such file: the `ChainDepState` is written only inside the LedgerDB snapshot, by `encodeExtLedgerState` (`.../Ouroboros/Consensus/Ledger/Extended.hs:411-433`) -> `encodeHeaderState` (`.../Ouroboros/Consensus/HeaderValidation.hs:728-739`).
**Status:** the nonce-cache half is closed in M7.6.9d (step 4): the cache, its writers and readers (`_reconcile_praos_cache`, `PraosState.save`/`load`, `PERSIST_FILENAME`) are deleted, and the nonces are the `ChainDepState` of the LedgerDB's ledger states, rebuilt on start from the snapshot and the stored blocks as in Haskell. Its C2 entry gate, `test_gate_no_nonce_cache` in `packages/vibe-cardano/tests/storage/chain_db/test_c2_cutover_manifest.py`, passes with no xfail marker: it fails if any product file names `praos_state.cache.json` or `praos_state.json` or uses the cache constants or the nonce TVars. The pre-cutover `volatile/` half stays: the boot ignores the legacy files, as Haskell ignores unknown names (`tests/node/test_node_boot.py`). The live check of a post-restart fork switch's nonce (RUN-M1) is the M7.0.14 rerun's. The legacy `consensus.praos_state.PraosState` named above is deleted in M7.3.14c, after M7.3.14b removed its last reader (the Mithril nonce bootstrap); the only `PraosState` is the port of `Ouroboros.Consensus.Protocol.Praos` (`consensus/protocol/praos.py`).
**Discovered during:** M7.2.6 (VNODE-470), VolatileDB cutover

## Storage — the pre-M7.6 ChainDB copies to the ImmutableDB inline and stores no Byron block

**Spec reference:** none. Haskell: `copyToImmutableDB` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Background.hs:171-205`), `garbageCollectBlocks` (`.../Background.hs:453-460`), `cdbsGcDelay` (`.../ChainDB/Impl/Args.hs:76`, 60 s at `:130`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** a background thread copies the oldest blocks of the selected chain (`cdbChain`) to the ImmutableDB, then schedules the VolatileDB garbage collection `gcDelay` (60 s) later. The HFC disk codec stores Byron blocks too.
**Delta:** since M7.2.6 `chaindb.py` copies the selected chain's oldest blocks too, where it used to take any VolatileDB block with the next block number from whichever fork (part of finding CDB-04); the copy and the garbage collection still run inline after each block's chain selection, the collection at once, with no `gcDelay`. `ChainDB` decodes each block with the disk adapter (`cardano_disk.decode_cardano_disk_block`), which since M7.2.13b decodes a Byron block with the epoch size the node registers at boot, so the ChainDB and the VolatileDB would store one; the block-fetch path still rejects Byron headers before that (`serialization/block.py` `decode_block_header_from_array`).
**Implications:** with no `gcDelay`, a block copied and collected at once is no longer in the VolatileDB for a reader that started before the copy (Haskell keeps it for 60 s). Syncing through the Byron era also needs the network path to take Byron headers and blocks (the legacy `serialization/block.py` is removed by module 1.14).
**Library port (M7.6.7a, VNODE-702):** the background copy, the GC schedule with its 60 s `gcDelay` and 10 s `gcInterval`, and the queries are ported (`storage/chain_db/background.py`, `query.py`, `types.py`, `args.py`): the copy follows `cdbChain` and reads each block by hash, and `cdbChain` is anchored at `ImmutableDB.getTipAnchor` (findings STOR-IV-1, CDB-04, RUN-8, STOR-IV-M4, CDB-18). They are checked against Haskell's own `GcSchedule` test run in io-sim and against the pass-3 ChainDB q-s-m traces, but the running node does not call them yet: `chaindb.py`'s `_maybe_advance_immutable`, `advance_immutable`, the header-less `set_immutable_tip` entry and the 2k-capped `get_blocks` stay on the live path until the cutover.
**Library port (M7.6.7b, VNODE-558):** `storage/chain_db/impl.py` opens the ChainDB as `openDBInternal` does (ImmutableDB, VolatileDB, LedgerDB `initialize`, `initialChainSelection`, one `ChainDbEnv`, the `ChainDB` and `Internal` records) and `launchBgTasks` starts the chain-selection runner, the LedgerDB task watcher, the GC schedule and the copy runner as linked threads, so the copy, the GC and the queries now run over chain selection's own `cdbChain`; the pass-3 q-s-m traces are replayed through these records (`ChainDbReplay`). The node still boots through `chaindb.py` until module 6.9 calls `open_db`.
**Status:** ~~temporary; the node path is removed by the ChainDB cutover (module 6.9) and module 1.14.~~ Closed in M7.6.9d: the node copies and collects through the ported background threads (step 1) and `chaindb.py` is deleted (step 4).
**Discovered during:** M7.2.6 (VNODE-470), VolatileDB cutover

## Storage — a Byron chunk makes `ValidateAllChunks` fall back to `ValidateMostRecentChunk`

**Spec reference:** none. Haskell: `validateAllChunks` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ImmutableDB/Impl/Validation.hs:188-265`), `parseChunkFile` (`.../ImmutableDB/Impl/Parser.hs`), the HFC disk codec (`ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs`).
**Era:** Byron
**Spec says:** nothing.
**Haskell does:** after an unclean shutdown every chunk is parsed with the era decoder, Byron chunks (and EBBs) included, and the database is truncated at the first invalid block.
**Delta:** none since M7.2.7b. M7.2.13b decodes Byron blocks and EBBs with the epoch size the node registers at boot, so the node's ImmutableDB open (through `open_chain_db` since M7.6.9d; `node/run.py` `_open_immutable_db` from M7.2.7b) no longer falls back: every chunk is parsed under `VALIDATE_ALL_CHUNKS`, and any exception from the open propagates as `openDB` would raise it (`immutable_db/test_node_integrity.py` `test_node_path_streams_preprod_byron_chunks`: the preprod Byron chunks give db-analyser 11.2.4's 46 rows under both policies). History: from M7.2.7 to M7.2.7b a Byron block raised `NotImplementedError` and the open fell back to `VALIDATE_MOST_RECENT_CHUNK`. The integrity check of a Byron block without a matching CRC is wired too (entry "the Byron integrity check fails closed", closed at M7.2.7b).
**Implications:** none for blocks with their CRC, which is every block of an undamaged chunk.
**Status:** closed at M7.2.7b (VNODE-480).
**Discovered during:** M7.2.7 (VNODE-480), ImmutableDB cutover

## Storage — the pre-M7.6 ChainDB looks ImmutableDB blocks up by hash and slot

**Spec reference:** none. Haskell: `getBlockComponent` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs`), `getAnyBlockComponent` (`.../ChainDB/Impl/Query.hs`), ImmutableDB `getBlockComponent` (`.../ImmutableDB/API.hs`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** every ChainDB block lookup takes a `RealPoint` (slot and hash): the VolatileDB is asked by hash, the ImmutableDB by point. The ImmutableDB has no hash index.
**Delta:** the legacy `ChainDB.get_block(hash)` takes a hash. Since M7.2.7 it takes an optional slot too (`get_block(hash, slot=None)`): the VolatileDB is asked first, then the ImmutableDB at the given slot, or at the slot the chain fragment or the ImmutableDB tip gives for that hash. `get_blocks` (block-fetch) passes the slots of the VolatileDB path it walked. The legacy store's in-RAM hash index (one entry per immutable block, about 262 B each, linear in the chain length) is gone with it.
**Implications:** a caller that knows only a hash cannot read an ImmutableDB block that is neither on the fragment nor the tip; block-fetch already stops its walk at the first block not in the VolatileDB, so what it serves is unchanged (a range wholly in the ImmutableDB gets no blocks from the legacy `get_blocks`, before and after the cutover). Since M7.2.7b the chain-sync header lookup (`_stored_wrapped_header`) reads the ImmutableDB by `RealPoint` with `getBlockComponent` (ImmutableDB/Impl.hs:447-496), `NewerThanTip`, `EmptySlot` and `WrongHash` meaning no header, and has no hash index left to read. The ChainDB port (M7.6.x) takes `RealPoint`s throughout.
**Status:** ~~temporary; removed by the ChainDB port (M7.6.x).~~ Closed in M7.6.9d (step 4): the legacy ChainDB is deleted; the servers read blocks by point through the ported ChainDB's iterators and `getBlockComponent` (step 3).
**Discovered during:** M7.2.7 (VNODE-480), ImmutableDB cutover

## Storage — the legacy Mithril bootstraps run on the database opened in place

**Spec reference:** none. Haskell: `ChainDbArgs` paths (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Args.hs:214-244`), `openChainDB` (`vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs:869-879`), LedgerDB snapshot names (`.../Storage/LedgerDB/Snapshots.hs:305-323`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** a Mithril download is the node's database: the node opens `immutable/`, `volatile/` and `ledger/` where they are, and the nonces, stake and delegation come from the LedgerDB snapshot and replay.
**Delta:** the node opens the download in place too (M7.2.7, on main since M7.2.7b: the copy-and-convert import `import_mithril_snapshot`, `VIBE_MITHRIL_SNAPSHOT_PATH`, `NodeConfig.mithril_snapshot_path` and the vibe-format ImmutableDB are deleted; no code imports `vibe.cardano.storage.immutable`). Since M7.6.9d none of the legacy steps below runs at boot: the node opens the download through `open_chain_db`, whose LedgerDB `initialize` loads the newest `ledger/` snapshot that reads (`tryNewestFirst`) and replays from it, and the header state, stake and delegation come from that one state. ~~Until their owners replace them, legacy steps still run on a database that has a `ledger/` directory: the Praos nonce bootstrap (`sync/mithril.py` `bootstrap_praos_nonce`, one `stream_all` pass over the ImmutableDB, M7.3.14), the stake, delegation and protocol-parameter reads from the lexicographically last `ledger/` snapshot (M7.4.26, M7.6.4), and the replay anchor `mithril_anchor.json`, the ImmutableDB tip of the first boot, written only if absent (`ensure_mithril_anchor`, deleted with `replay.py`). The one nonce bootstrap replaces the two earlier variants with their result unchanged on the fixture chunks; a Shelley-based header without a 64-byte VRF output now aborts it (`RuntimeError`, as the ImmutableDB variant did, VNODE-416 Step 3), where the chunk-walking variant the preview deployment ran skipped and counted it. The UTxO import the old import also did read only a single-file ledger snapshot, which current snapshots are not, so it is not replaced.~~ M7.3.14b deleted the nonce fold `bootstrap_praos_nonce` from `sync/mithril.py`, and M7.4.26 deleted the positional stake, delegation and protocol-parameter reads and the anchor marker; the rest of the module (`bootstrap_ext_ledger_state`) stays for the legacy tools until M7.8.18 deletes it.
**Implications:** ~~the anchor is the tip the node first saw, not the `ledger/` snapshot's slot, as before. A nonce bootstrap failure on a healthy database now stops the nonce bootstrap (logged as an error, the node continues without the Mithril nonce state) instead of producing a drifted nonce; the stake, delegation and protocol-parameter seeding has its own handler and still runs; an ImmutableDB failure (`UnexpectedFailure`, which closes the ImmutableDB) stops the boot.~~ None since M7.6.9d for the boot (`tests/node/test_node_boot.py`: the boot's header state over Haskell's database is db-analyser's, with the legacy files planted and left alone).
**Status:** closed for the node by M7.6.9d; M7.3.14b deleted the nonce fold, and M7.8.18 deletes the rest of the module.
**Discovered during:** M7.2.7 (VNODE-480), ImmutableDB cutover

## Storage — the ChainDB adoption trace is switched by an environment variable, not `TraceOptions`

**Spec reference:** none. Haskell: `TraceAddBlockEvent` `AddedToCurrentChain` and `SwitchedToAFork` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:945-962`), traced by `switchTo` (`.../ChainDB/Impl/ChainSel.hs:967-976`), rendered with `newtip` and the added `headers` and given severity `Notice` (`vendor/ouroboros-consensus/tracing/Ouroboros/Consensus/Tracing/ChainDB.hs:700-722`, `:913-922`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** every change of the selected chain is traced at `Notice`, which the node's default trace configuration prints, and the configuration file's `TraceOptions` can change its severity or silence it (`ChainDB.AddBlockEvent.AddedToCurrentChain`).
**Delta:** ~~`chaindb.py` builds the same two events and hands them to the ChainDB's `add_block_tracer`.~~ Done in M7.6.9d: the node boots through `open_chain_db`, and the ported ChainSel traces Haskell's own `AddBlockTraceEvent` constructors (`storage/chain_db/chain_sel_types.py`) to the ChainDB tracer. The node's tracer (`node/chain_db_trace.py` `node_chain_db_tracer`) logs one `TraceAddBlockEvent.<kind> {json}` line per event at INFO on the `vibe.cardano.node.chain_db_trace.add_block` logger, only with `VIBE_TRACE_ADD_BLOCK=1`; the line's fields are the next entry. vibe-node does not read `TraceOptions`. The legacy `chaindb.py` keeps its own renderer for the legacy-storage tools that still open it (the kill checker, the SIGKILL child), with the variable now defined in `node/chain_db_trace.py`.
**Implications:** by default vibe-node prints fewer chain-extension lines than Haskell during a sync. The devnet kill-cycle harness (`infra/devnet/scripts/killcycle.sh`, M7.2.6) sets the variable on its `vibe-relay` service and reads the lines as the blocks vibe adopted. The tracing system port maps the events to `TraceOptions` namespaces.
**Status:** temporary; removed by the tracing port.
**Discovered during:** M7.2.6 (VNODE-470), devnet kill-cycle harness

## Storage — The add-block trace line is vibe's format

**Spec reference:** none. Haskell: `forMachine` of `TraceAddBlockEvent` (`vendor/ouroboros-consensus/ouroboros-consensus/tracing/Ouroboros/Consensus/Tracing/ChainDB.hs:699-775`), its severity (`:911-922`) and `addedHdrsNewChain` (`:1183-1192`); the events are `switchTo`'s (`.../Storage/ChainDB/Impl/ChainSel.hs:968-981`, constructors `.../Storage/ChainDB/Impl/Types.hs:948-964`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** renders `AddedToCurrentChain` and `SwitchedToAFork` as JSON objects with `kind` (`"AddedToCurrentChain"`, `"TraceAddBlockEvent.SwitchedToAFork"`), `newtip` (the new chain's head point) and `headers` (the new chain after the most recent intersection with the old one, oldest first), each point an object with `slot` and `hash` fields, at `Notice` or the highest severity of the events' ledger events.
**Delta:** `node/chain_db_trace.py` `render_add_block_event` keeps Haskell's `kind`, `newtip` and `headers` (computed as `addedHdrsNewChain` does, from `AF.intersect` of the two fragments), writes points as `[slot, hash hex, block number]`, names the switch `"SwitchedToAFork"`, and adds three vibe-only fields: `prev` (the hash the first header follows, 32 zero bytes at genesis), `rollback` (how many blocks of the old chain left it) and `intersection` (the shared point, `null` for an extension). It logs at INFO, and only with `VIBE_TRACE_ADD_BLOCK=1` (previous entry).
**Implications:** none for verdicts: the line is read only by the devnet kill-cycle harness (`vibe.tools.devnet.killcycle`), which rebuilds the adopted chain from `prev` and `headers`. A tool that parses Haskell's trace objects cannot read vibe's lines unchanged.
**Status:** temporary; replaced by the tracing system port.
**Discovered during:** M7.6.9d (VNODE-566), the boot through `open_chain_db`

## Storage — No splitGen in Python

**Spec reference:** none. Haskell: `runWith`'s `where` clause splits the node's generator four times (`vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs:661-664`: `gsmAntiThunderingHerd`, `peerSelectionRng`, `keepAliveRng`, then `ntnAppsRng` and `snapshotDelayRng`), from `newStdGen` (`:1101`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** `StdGen` is SplitMix; `splitGen` gives two statistically independent streams, so the snapshot runner's delays (`cdbsSnapshotDelayRNG`, `ChainDB/Impl/Args.hs:137`) are independent of the other consumers.
**Delta:** `random.Random` has no split. `node/chain_db_open.py` `split_gen` returns `Random(rng.getrandbits(64))` as the left half and the advanced `rng` as the right half. `_open_node` (`node/run.py`) splits a fresh `Random()` in Haskell's order and passes the last right half as `snapshot_delay_rng`; the other three halves have no consumer yet (the GSM, peer selection and keep-alive jitter take their own generators).
**Implications:** the drawn delays differ from Haskell's for the same seed, which no verdict reads: the delay only times a snapshot write inside the configured range. Deterministic for a seeded root (`tests/node/test_gsm.py`).
**Status:** kept by decision.
**Discovered during:** M7.6.9d (VNODE-566), the boot through `open_chain_db`

## Storage — the running node still builds fork candidates with the pre-port ChainDB

**Spec reference:** none (chain selection's candidate construction is an implementation concern). Haskell: `constructPreferableCandidates` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/ChainSel.hs:707-871`), `isReachable`, `maximalCandidates` and `extendWithSuccessors` (`.../Storage/ChainDB/Impl/Paths.hs:73-134, 393-482`), `diff` and `rollbackExceedsSuffix` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:77-129`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** a block that does not fit the tip is connected to the current chain by `isReachable`, which walks its predecessors through the VolatileDB and returns a `ChainDiff` from the most recent intersection, at any depth. `extendWithSuccessors` then appends every maximal chain of successors already in the VolatileDB, so blocks that arrived before their predecessor join the candidate. Candidates whose rollback outweighs their suffix are dropped.
**Delta:** `vibe.cardano.storage.chain_db.chain_diff` and `vibe.cardano.storage.chain_db.paths` implement these functions (M7.6.2), and `vibe.cardano.storage.chain_db.chain_sel` calls them from its port of `constructPreferableCandidates` (M7.6.6a), checked against Haskell's ChainDB q-s-m traces; but the node does not run the ported ChainSel yet. The running node's `vibe.cardano.storage.chaindb` still uses `ChainDB._is_reachable_from_chain`, `ChainDB._best_candidate_from`, `ChainDB._compute_chain_diff` and `ChainDB._walk_chain`, whose gap-fill extends only the tip and which ignore the anchor intersection (review finding CDB-08).
**Implications:** until the ChainDB is opened over the ported ChainSel (6.7) and the cutover (6.9) goes live, a fork whose blocks arrive out of order can still be selected without the blocks that arrived first, so the nonce misses their VRF outputs. The fork diff itself (B2 and B3 before B1 gives B1–B3) is verified in `packages/vibe-cardano/tests/storage/chain_db/test_paths.py`.
**Status:** ~~temporary; module 6.9 deletes the four legacy methods when the node switches to the ported ChainSel (built in 6.6a).~~ Closed in M7.6.9d: every block goes through the ported ChainSel (step 2) and the legacy methods are deleted with `chaindb.py` (step 4); the chain-selection differential gives Haskell's tip and invalid set on every forks and live kind through the node's ChainDB (`ChainSelSink`).
**Discovered during:** M7.6.2 (VNODE-520), fragment diff and paths; updated in M7.6.6a (VNODE-701)

## Storage — ChainSel runs one block at a time under the LedgerDB's `chain_sel_lock`, with Python queue and promise types

**Spec reference:** none (chain selection's scheduling is an implementation concern). Haskell: `addBlockAsync` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/ChainSel.hs:292-300`), `chainSelSync` (`.../ChainDB/Impl/ChainSel.hs:419-485`), `switchTo` (`.../ChainDB/Impl/ChainSel.hs:884-1028`), `ChainSelQueue`, `addBlockToAdd`, `getChainSelMessage` (`.../ChainDB/Impl/Types.hs:590-745`), `addBlockRunner` (`.../ChainDB/Impl/Background.hs:682-720`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** one `addBlockRunner` thread takes blocks from a bounded `TBQueue` and runs `chainSelSync` for each; `switchTo` writes `cdbChain`, commits the forker and updates the tentative header and the followers in one STM transaction; the two promises of a block are `TMVar`s.
**Delta:** `chain_sel_sync` holds the LedgerDB's L0 `chain_sel_lock` (`ledger_db/v2/locks.py`, decision C3) for the whole block, so it never overlaps another selection or a LedgerDB `try_flush`; the copy and the GC do not take it, as in Haskell. `switch_to` reads `cdbChain`, stages the forker commit in a LedgerDB `PublishTxn` and publishes `cdbChain`, the tentative header and the follower switches in its `on_commit` hook, all in one section under the followers' lock (the `cdbChain` lock), which is the atomic step the STM transaction is: a `copyToImmutableDB` on its own thread lands wholly before or after it. The queue is a deque with a count of the queued points under one lock (`memberChainSelQueue` and `getMaxSlotNoChainSelQueue` read it; a `MaskedLock` whose transaction-like sections run masked since M7.7.12f); `getChainSelMessage` waits in a `vibe.core.stm` `retry` on a counter every write bumps, which stays interruptible while `addBlockRunner` takes the message masked, as `readTBQueue` under `mask` is in GHC. The promises are `PromiseVar`s that wake asyncio waiters across threads. `addBlockRunner` (M7.6.7b) is a thread that owns one `asyncio.Runner` and runs each block's `chainSelSync` coroutine on it.
**Implications:** none observable: the same blocks are written, selected and traced in the same order (the q-s-m trace replay through the opened ChainDB). Until M7.6.7b `switch_to` read `cdbChain` before the followers' lock, so a copy between the read and the publish would have been undone and `cdbChain` left anchored behind the ImmutableDB tip; nothing ran the copy concurrently with chain selection before 6.7b, and `test_impl.py` now forces that interleaving.
**Status:** kept (decision C3).
**Discovered during:** M7.6.6a (VNODE-701), ChainSel core; updated in M7.6.7b (VNODE-558)

## Storage — the storage TestBlock makes every block with a Peras certificate invalid

**Spec reference:** none (Peras is not in the Conway ledger specs). Haskell: `applyHelper` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Extended.hs:288-333`), the never-ticked Peras resolver (`.../Ledger/Extended.hs:247-258`, marked HOTFIX), `resolveRoundNo` (`.../Peras/Context.hs:382-420`).
**Era:** all (test block only)
**Spec says:** nothing.
**Haskell does:** in 5.5.0.0 the Peras epoch-context resolver starts as `NoPerasEnabled` and is never ticked, so a block carrying a Peras certificate fails with `ExtValidationErrorPerasEpochContextResolver` ("no current epoch context available because Peras isn't enabled; no previous epoch context available because Peras isn't enabled"), after the ledger and header checks.
**Delta:** none: `vibe.cardano.testing.chain_db_test_block.TestExtLedger` follows the same order and fails the same blocks. The entry records that the q-s-m traces' certified blocks are invalid for this reason, not for a certificate check.
**Implications:** the trace replay agrees on 485 cases only with this rule. No Cardano block carries a Peras certificate in 11.2.4.
**Status:** follows Haskell.
**Discovered during:** M7.6.6a (VNODE-701), ChainSel core

## Storage — `mkPunishThisThread` targets the whole calling thread

**Spec reference:** none. Haskell: `mkPunishThisThread` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:48-53`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** `myThreadId` when the punishment is made, `throwTo tid PeerSentAnInvalidBlockException` when it is enacted; every peer's block-fetch client is its own green thread.
**Delta:** `mk_punish_this_thread` takes `threading.get_ident()` and enacts through the resource registry's `_throw_to` (m7.8.16), so masks and dead threads behave as in GHC. An asyncio task is not a thread: a punishment made on an event loop that runs several peers would hit all of them.
**Implications:** the block-fetch client that adds blocks must run each peer in its own thread (as the m7.8 thread model does) or wrap the punishment. The punishment is made by the thread that calls `addBlockAsync` and enacted by chain selection on the `addBlockRunner` thread (M7.6.7b), so it is thrown across threads, as in Haskell; since M7.7.12c every peer's block-fetch client makes one per block.
**Status:** kept (the per-thread target is what Haskell's punishment needs; vibe runs each peer's fetch client on a thread of its own since M7.7.12c). m7.7.12b (VNODE-567) runs each peer's block-fetch client in an OS thread of its own (`node/n2n_apps.py`, `aBlockFetchClient`), with its loop under `resource_registry.asyncio_run`, so the punishment kills that peer's fetch client only: `tests/node/test_n2n_apps.py` (test 7) checks that an invalid block from one peer ends that peer's fetch client with `PeerSentAnInvalidBlockException` while the other peer's apps keep running. Since the M7.7.12c cutover (VNODE-567) the node runs it: `init_cardano_block_fetch_kernel` keeps the default `mk_disconnect` (`punish_this_thread`), so a punishment ends the sender's fetch-client thread, and with it that peer's connection only. The legacy `PeerManager`'s connection-closing punishment (next entry) is deleted.
**Discovered during:** M7.6.6a (VNODE-701), ChainSel core; updated in M7.6.7b (VNODE-558)

## Storage — the legacy `PeerManager` punished an invalid block by closing the peer's connection

**Spec reference:** none. Haskell (ouroboros-consensus 88ae3dbc): `mkAddFetchedBlock_` takes `disconnect = mkPunishThisThread` in the fetch client's thread (`ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/BlockFetch/ClientInterface.hs:184-230`); `mkPunishThisThread` (`Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:48-53`); `mkForDiffusionPipelining` (`:64-87`); the per-peer policy allocation (ouroboros-network `ouroboros-network/lib/Ouroboros/Network/BlockFetch/ClientRegistry.hs:116-117`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** when ChainSel finds a fetched block invalid it enacts the block's punishment: always for an invalid prefix, and for the block itself unless the peer's pipelining state forgives it (`DiffusionPipeliningOn`, `Node.hs:601`). `disconnect` throws `PeerSentAnInvalidBlockException` to that peer's block-fetch client thread; the exception ends the peer's mini-protocols, so its connection closes, and nothing else is touched.
**Delta:** since M7.6.9d step 2 the legacy `PeerManager` hands each fetched `HardForkBlock` to the ported ChainDB through the block-fetch interface's `mkAddFetchedBlock` (one allocation per connection, so each peer has its own pipelining state), with Haskell's `branch` and `mkForDiffusionPipelining`. Its peers' block-fetch clients share the receive thread's event loop, so `mkPunishThisThread` would end every peer and the receive thread. The interface takes a vibe-only `mk_disconnect` (default `mkPunishThisThread`), and the `PeerManager` passes `_CloseConnectionPunishment` (`node/peer_manager.py`): it logs the invalid block (`blockfetch.peer_sent_invalid_block`, Warning, with the peer, the `Invalidity`, the slot and the hash) and sets the connection's `failed` event on the connection's own loop with `call_soon_threadsafe` (ChainSel enacts on its thread). `_peer_loop` then closes that connection, its in-flight ranges go back on the shared queue, and it reconnects with backoff. A punishment whose loop has closed does nothing, as a throw to a finished thread does nothing.
**Implications:** the peer that sent an invalid block loses its connection, as in Haskell; no other peer and no thread is affected. The differences are the means (an event, not an asynchronous exception, so a mini-protocol in the middle of a message finishes its step first), the trace (Haskell traces the exception through the peer's thread; vibe logs one Warning line), and the reconnect, which `_peer_loop`'s backoff makes and Haskell's peer selection governor would decide.
**Status:** closed at M7.7.12c (VNODE-567): the node's punishment is `mkPunishThisThread` on each peer's block-fetch client thread (`node/n2n_apps.py`, the previous entry), and `_CloseConnectionPunishment` is deleted with the legacy `PeerManager`. The Delta and Implications above describe the interim path from M7.6.9d step 2 to M7.7.12c.
**Discovered during:** M7.6.9d step 2 (the fetch half of the ChainDB cutover)

## Deliberate deviations (vibe-node vs Haskell)

The entries below come from the kept-divergence review of 2026-12-21 and are updated for Elder Millenial's [technology decisions of 2026-12-22](../../development/rework-plan.md#technology-decisions-2026-12-22). The status values are defined in the [gap analysis](../gap-analysis.md#deliberate-deviations-found-in-the-2026-12-21-review). The entry above, on the API shape of the storage contracts, is also a deliberate deviation.

## LedgerDB — UTxO tables in the node's single sqlite store, with diff layers and pinned generations (V2 handle semantics kept)

**Spec reference:** none (storage is an implementation concern). Haskell, ouroboros-consensus 5.5.0.0: `LedgerTablesHandle` (`Storage/LedgerDB/V2/LedgerSeq.hs:88-137`), `StateRef` (:161-164), the `Backend` class (`V2/Backend.hs:37-86`), `ldbOpenHandlesLock` (`V2.hs:489`), `openStateRefAtTarget` (`V2.hs:635-665`), `implGarbageCollect` (`V2.hs:348-355`), the InMemory backend (`V2/InMemory.hs:75-167`; `newInMemoryLedgerTablesHandle` over a `Data.Map.Strict`, :75-103), the LSM backend (`ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs:214-237`, `newLSMLedgerTablesHandle`, in the package's public `lsm` sub-library); cardano-node 11.2.4 `cardano-node/src/Cardano/Node/Configuration/LedgerDB.hs:39-41` (`data LedgerDbSelectorFlag = V2InMemory | V2LSM ...`) and the default backend `V2InMemory` (`cardano-node/src/Cardano/Node/Configuration/POM.hs:543`, `o .:? "Backend" .!= "V2InMemory"`).

**Era:** Shelley onward. Byron has no ledger tables (`type instance TxIn ByronBlock = Void`, `ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Ledger/Ledger.hs:202-203`).

**Spec says:** nothing normative. The Haskell API defines a handle as a self-contained, independently closable view of the UTxO table: `duplicate` is O(1) and keeps all of the original's data, `duplicateWithDiffs` returns a new handle and leaves the source unchanged, reads and range reads act on one handle (a range read starts after the given key and returns the largest key read, `Nothing` only when empty), forkers own duplicated handles and are never invalidated, and a snapshot carries its own tables (`takeHandleSnapshot`).

**Haskell does:** the default backend is `V2InMemory`. The LedgerDB is a `LedgerSeq` of `StateRef`s over the last *k* blocks, anchored at the immutable tip, and each `StateRef` owns a `LedgerTablesHandle`. The InMemory handle keeps a complete persistent `Data.Map TxIn TxOut` in the heap (compact `TxOut`s; duplicating shares structure, `duplicateWithDiffs` derives the next table by applying a block's diff, closing does nothing), so the whole UTxO is resident in RAM, and every snapshot's `tables` file holds the whole table. `V2LSM` (opt-in) keeps a copy-on-write `lsm-tree` table per handle on disk. **There is no V1 or LMDB backend in 11.2.4:** the V1 LMDB backing store is gone from ouroboros-consensus 5.5.0.0. Snapshots are `<slot>/state`, `<slot>/tables` and `<slot>/meta`.

**Delta:** vibe-node implements the same handle, `StateRef`, `LedgerSeq` and forker API, ownership rules and lock discipline (`vibe.cardano.storage.ledger_db.v2`, module 6.3) over a different store. The node's backend (`v2/sqlite_backend.py`, on PR #200's `StateStore`) keeps one stdlib-sqlite3 table `utxo (txin BLOB PRIMARY KEY, txout BLOB) WITHOUT ROWID` (34-byte `TxIn` keys, tx id + index big-endian, so the B-tree's byte order is `Ord TxIn`; values are the raw MemPack `CompactTxOut` bytes exactly as `ledger.core.mempack` writes them, without the CBOR bytestring wrapper `encodeMemPack` adds in the snapshot `tables` file and in `UTxOState`'s map, stored in the writing state's era form (`to_tx_out_bytes`, LSM's `toTxOutBytes`) and decoded for the reading state's era (`from_tx_out_bytes`, LSM's `fromTxOutBytes`, through the Cardano `IndexedMemPack` in `storage/ledger_db/ext_ledger.py`), as Haskell's LSM backend does: it has no `upgradeTables` (LSM.hs:262-302), the read-era decode is the upgrade, and a value the reading era cannot unpack is Haskell's `error` (`TxOutBytesDecodeError`); M7.6.3b checks both against Haskell, see the in-memory entry) in the node's single store under `<db>/ledger/`, shared with the account maps, the stake snapshots and the DRep pulser's delegator sets under one version label (Elder's decision 1, 2026-12-22; see the [ledger entry](ledger.md#ledger-ledger-state-maps-are-python-containers-and-disk-backed-maps-not-persistent-datamaps-with-structural-sharing)). The last *k* states' changes are per-block diff layers. A backend-internal compactor folds the diffs below the `LedgerSeq` anchor into the store. **One commit, one label:** that commit is PR #200's `StateStore.flush` extended with the UTxO overlay, one `BEGIN IMMEDIATE` transaction (WAL, `synchronous=FULL`) that writes the UTxO overlay, the anchor state's account maps, the stake-snapshot and DRep-pulser groups the anchor names (retiring the groups nothing names, as M7.4.4c's flush does, so the LedgerDB queues no table drops) and the label. So `Resources.compact_to` and `TableBackend.commit` take the anchor's whole `StateRef` (state and tables), and the backend may defer a fold (every N blocks, or once the overlay passes a size), because a fold never changes an answer. The commit checks that its base is the newest version before #200's flush writes anything (the label read under the store lock, which every writer takes) and again inside the write transaction (the label read after `BEGIN IMMEDIATE`), so two commits on one base cannot both succeed, and the loser raises the seam's `BaseSupersededError` even when both carry #200 map versions forked from that base (without the first check #200's `StaleVersionError` would fire in the map writes first). **Pin by pre-images, through one registry:** a base a held state still reads after a newer commit is pinned by keeping in RAM, keyed by generation, the old values of the rows each later commit overwrote, deleted or inserted. The bookkeeping is one `PinRegistry` (`capture`, `pin`, `pre_images`, `merge_range`, `release`, in the shape of VNODE-597's shared pin module, VNODE-597), shared by the UTxO, the account maps and the delegator sets; the sqlite UTxO backend implements none of its own (it takes the registry from a factory, the reference registry until VNODE-597's shared module exists). Its commit reads the old rows of the keys it touches (`SELECT` in chunks of 500 keys), hands them to the registry, and then writes `DELETE` by key for spent inputs, `UPDATE` for keys on disk and `INSERT` for fresh ones (never `INSERT OR REPLACE`), each one chunked `executemany`, and the row count, inside #200's `flush` transaction through a callback that runs after the maps and sets and before the label (the only change to #200's `store.py`: a keyword-only `in_txn` callback that runs once under the store lock, inside the commit transaction, immediately before the label write, and must not open other connections; an exception from it takes `flush`'s existing rollback path). A commit hands the registry the old rows of the keys it touches, per table, inside its transaction, whether or not anything is pinned, and the registry never drops the newest captured generation until a newer one is captured, so a pin admitted on the base while the commit is in flight is served; `pin`, `release` and the reads take only the registry's own lock and never wait for a commit or for the store lock, which M7.4.4c's epoch-boundary SNAP holds for seconds. A pinned read runs in short pooled read transactions on the current version, reads the label *C* together with its rows, and then applies the registry's pre-images for (pin, *C*], the oldest winning; range reads merge them through a sorted index of the pre-image keys, so a batch costs its rows plus the pre-images inside its key range. Set rows use composite `owner || member` keys whose owner part is fixed-length or length-prefixed. No `TableBase` read transaction outlives one call, so a long-held LSQ acquire never holds the WAL open. #200's `StateStore.scan()` holds one read transaction across its generator, and every full iteration of a #200 map view runs through it today (snapshot state encoding, whole-state LSQ answers), so VNODE-597 pages it by key the same way; the stated exception left is the epoch-boundary active-stake pass (bounded, internal, once per boundary). #200's map views, whose point reads use the writer connection, move onto the registry in VNODE-597; until then #200's `StaleVersionError` remains reachable there. The frozen epoch groups never change and are never pinned, and neither are versions newer than the anchor (the in-memory diffs serve those). `compact_to` may also skip a fold while the store is busy (`try_commit` takes the store lock without waiting; M7.4.4c's epoch-boundary SNAP holds it for seconds) and catch up on the next call: the `LedgerSeq` still prunes to *k* in memory, so this is invisible above the seam, and a crash after skipped folds recovers to the last committed label. Rollback drops states (no undo journals), and the UTxO is not copied into `NewEpochState`, as in Haskell V2. Each ledger snapshot writes the state in Haskell's format and carries its own copy of the tables; Haskell's snapshots are read for the Mithril boot, and their `tables` file is imported once into the store (module 6.4, VNODE-535). vibe-node has no LSM backend, and module 6.9 (VNODE-566) deletes the Arrow storage code. Module 6.3 ships the seam this backend implements (`TableBase`, `PinnedBase`, `TableBackend`, `PinRegistry` in `v2/backend.py`), the in-memory reference backend (next entry), an in-memory reference store and reference registry for the seam (`v2/reference_store.py`), and a conformance kit every store and registry must pass (`vibe.cardano.testing.table_backend_kit`), generic over table groups so that VNODE-597 runs it unchanged over the account-map and delegator-set tables. For stores it checks one-label atomicity under a crash after each write of a commit, one winner of two commits on one base, pinned reads unchanged by later and concurrent commits, a pin taken mid-commit reading the base as committed, reads that do not tear when a commit lands between their row read and their pre-image lookup, no read transaction outliving one call, and skipped folds that change no answer and, after a crash on the catch-up fold, recover to the last label and replay to the anchor's version. For registries it checks the three outcomes per key (missing, `ABSENT`, the value at the pin), the oldest pre-image winning, answers that a commit after `seen_gen` does not change, a commit in flight keeping its pre-images for a pin that arrives late, and a set-owner prefix collision. Its account-map checks model the map views' rule; they do not test #200's views. The sqlite UTxO backend passes the kit over the ledger table group (the UTxO through the backend, the account and delegator tables as stand-in blob tables written in the same transaction) and the registry checks on its own registry; its own tests add a crash after every write of a commit that also writes #200's `instant_stake` map, a child process `SIGKILL`ed at random points and inside a commit's transaction (six seeds, several kills each: the reopened label is a committed version and the `utxo` table is exactly that version), reads and pins that answer while the store lock is held or a commit sleeps inside its transaction, and mutants the kit must fail (no capture, conditional capture, a commit split into two transactions, reads outside a read transaction, a `try_commit` that ignores a busy store). The LedgerDB V2 state-machine tests mirror every fold into the backend and check its tables at each one. The backend refuses a labelled store that holds none of its UTxO rows (a #200 `flush` or `flush_ledger_state` with a label, a fresh load then a flush), so such a store is never read as an empty UTxO, and it records the store file's device and inode: once #200's fresh load (`loading(fresh=True)`) renames a new file over the store, every read and commit raises `StoreMismatchError` and the backend closes its readers on the replaced file, which #200's swap does not close. The layered handle that reads the LedgerDB's answers through the store is built since M7.6.9d (`v2/sqlite_handle.py`, entry "the sqlite (store) backend restores a snapshot into the store on every open"), selectable with `NodeConfig.ledger_db_backend = "sqlite"`; the node's default stays the in-memory backend. Still open: the account maps' and delegator sets' pre-images, paging `StateStore.scan` and moving #200's map views off the writer connection are VNODE-597's; a snapshot restore that rebuilds the account tables and the UTxO together is M7.6.4e's (`v2/sqlite_snapshot.py`: one fresh load, the backend opened after it), and a way for #200's fresh-load swap to tell an open backend (or reopen its readers) rather than the backend failing closed is still module 6.4's (VNODE-535), together with the owner of VNODE-597; the commit-latency gate at mainnet rates waits for VNODE-597's account pre-images in the same commit.

**Implications:** no observable difference is allowed: lookups, rollbacks and snapshot points match, acquisition errors are exactly `PointNotOnChain` / `PointTooOld`, acquired forkers never fail later, `tablesSize` is exact, range-read cursors follow `readRange`'s contract, LocalStateQuery returns the `TxOut` bytes Haskell returns, and the result is encoded in `Ord TxIn` order. Memory (criterion 6) is the reason for the store: Haskell `V2InMemory` keeps the whole UTxO resident, and a Python dict of the whole UTxO would cost about 200 to 250 bytes per entry, all resident, and lose. The [UTxO store benchmarks](../../development/benchmarks/utxo-store.md) found committed memory a wash between sqlite and a memory-mapped Arrow file, but a mapped file refills the process's RSS to the whole file between flushes at mainnet-like rates, while sqlite's resident memory stays at its page cache; sqlite also gives in-place updates and a crash-safe WAL we would otherwise write. The criterion-6 measure is the node container's cgroup v2 `memory.current`, page cache included, so sqlite's page cache, any `mmap_size` and the page cache of the store and snapshot files all count against vibe-node and must be sized and measured; the C2 memory gate measures the result against a Haskell `V2InMemory` node. A forker held after the anchor passes its state keeps, until it is released, the diff layers since its generation plus the pre-images of the rows changed since it, in RAM. That is the kind of cost a held Haskell InMemory handle has: its closure keeps its own `Data.Map` alive (`newInMemoryLedgerTablesHandle`, `V2/InMemory.hs:90-103`; `close` frees nothing, :94), and each newer map, built by `applyDiff` (:131-152), shares only the untouched nodes. A held sqlite read transaction would instead have grown the WAL (charged to cgroup `memory.current` through the page cache) and stalled the writer's `wal_checkpoint(TRUNCATE)` in the busy handler for up to the busy timeout, so the seam rules it out. The costs: lookups are slower than Haskell's in-heap `Map` and than a mapped file (on a 1M-entry table, warm: about 9 µs for one key and 0.8 ms for a block's 300 inputs, through a pin or not; [measurements](../../development/data-architecture.md#sqlite-utxo-backend-measurements)), which shows in validation throughput, not in any verdict; a commit of a mainnet-sized block (300 spent, 600 created, `synchronous=FULL`) takes 3.7 ms p50 and 29 ms p99 on the development machine, about 1 ms of it the pre-image `SELECT` (sqlite's automatic WAL checkpoints are about half of the mean; the p99 varies widely from run to run); each ledger snapshot writes a full copy of the tables (what Haskell's default backend also writes); and the store takes somewhat more disk. Residual items: `Backend: V2LSM` in `config.json` is refused at start-up (`check_supported`), never run silently on sqlite; a `db/` written by an LSM node cannot be opened. On `main` the running node still uses the pre-M7 `storage/ledger.py` (lossy coin-only schema, read fully into RAM, `ledgerdb-snapshot-N.arrow` snapshots) until module 6.9. See [Data Architecture](../../development/data-architecture.md).

**Status:** kept by decision (A1 and decision 1, A2, A7, C4). The V2 core is merged behind the contracts (module 6.3a, VNODE-696), and the sqlite UTxO backend on PR #200's `StateStore` is built and tested (M7.6.3a); M7.6.3b (VNODE-697) verified the core on `ExtLedgerState` (Haskell-written preview headers replayed through `validateFork`, forkers at every window point, `ValidateExceededRollBack` past *k*), the era-boundary `TxOut` golden on this backend and the in-memory one, and the `GetUTxOWhole` content: the whole `utxo` table of an 11.2.4 devnet snapshot, read in `Ord TxIn` order and encoded as the ledger's `UTxO` map, has the oracle's `utxo_sha256` and size. The k=2160 RSS gate runs in the C2 soak (pending). Since M7.6.9d the layered table handle puts the backend under the LedgerDB and `initialize` restores through M7.6.4e's store restore when the sqlite backend is selected (next-but-one entry). Still to come: VNODE-597's shared `PinRegistry` with the account maps' pre-images, paged `scan` and views on the registry, and the account maps in the fold's commit.

**Discovered during:** M7 kept-divergence review (2026-12-21); module 6.3 design (LedgerDB handle style), 2026-12-22

---

## LedgerDB — the in-memory reference backend shares state through a version tree, not a persistent `Data.Map` per handle

**Spec reference:** none. Haskell: `Ouroboros.Consensus.Storage.LedgerDB.V2.InMemory` (`newInMemoryLedgerTablesHandle` :75-103, `implRead` :110-119, `implReadRange` :121-129, `implDuplicateWithDiffs` :131-152), `LedgerSeq.close` (`V2/LedgerSeq.hs:89-90`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** each handle is a closure over one immutable `Data.Map`; `duplicate` returns the same handle and traces a create; `close` only traces; reads on a closed handle still answer; `duplicateWithDiffs` applies `upgradeTables` (`CanUpgradeLedgerTables`) and then `applyDiff`.

**Delta:** `vibe.cardano.storage.ledger_db.v2.in_memory` keeps one *version tree* per table: the root version holds a full dict (the base, at the `LedgerSeq` anchor after garbage collection), every other version holds only its diff against its parent, and a handle points at a version. `duplicate` makes a new handle on the same version; `duplicate_with_diffs` adds a child version; `compact_to` (given the anchor `StateRef`, of which this backend uses only the table handle) moves the base to the anchor eagerly by rerooting (the diffs between the old and the new root are applied to the base and inverted onto the old root, which is freed once nothing references it). Values are stored as given and never copied per state. Four tightenings: a read that starts on a closed handle raises `HandleClosedError` (a programming error, never sent on the wire); a second `close` is a no-op traced as `HandleAlreadyClosed`, so create and close traces always balance; `tables_size` is fixed when the version is made; and `upgradeTables` is an `upgrade(st0, st1)` hook (M7.6.3b): `None` is `orig`, otherwise a per-value map that `duplicate_with_diffs` applies to every value of the parent version, writing the changed ones into the child under the diffs (Haskell's `Map.map` over the whole table before `applyDiff`); the Cardano hook is the HFC instance (`ext_ledger.upgrade_tables`: a map only when the telescopes' tip eras differ, `extendTables`), and a `decode(state, value)` hook (`SerializeTablesWithHint`; identity for the TestBlock ledger) decodes stored values for the read state's era. A Haskell `CardanoTxOut` is tagged with its era and `extendTables` re-tags it; vibe's `CompactTxOut` is the MemPack bytes alone, which every era's `upgradeTxOut` keeps, so the Cardano map is the identity and an era boundary writes nothing (the walk over the table is the cost, as in Haskell). The `ExtLedgerState` `ApplyBlock` dictionary (`ext_ledger.ExtLedgerApplyBlock`) also takes the block's table difference itself: Haskell's Shelley `applyHelper` returns `DiffMK` tables (`calculateDifference`, Shelley/Ledger/Ledger.hs:661-722), vibe's era ledger returns the values after the block, and the dictionary takes `Diff.diff` of the values it handed in and those (the same map), then `prependDiffs` the tick's. The resources hold handles weakly, so a handle dropped without `close` pins nothing; its finalizer queues a vibe-only `TraceLedgerTablesHandleLeaked`.

**Implications:** every open handle answers exactly as its own full dict would (property test against full dicts, and the LedgerDB state machine ported from `Test.Ouroboros.Storage.LedgerDB.StateMachine`). Memory is one base plus one diff per state: the 1 000 000-entry, k = 432 test bounds it at 1.1× one plain base dict plus one plain diff dict per state (measured 1.001×). Reads walk from the handle's version to the root, so a read at the tip costs up to k dict lookups per key, and a range read merges under the table's leaf lock with a cached sorted key list of the base (a whole-table sort on the first range read; the cache is outside the memory bound above); this backend is the model and test backend, not the node's (previous entry). M7.6.3b checks the upgrade against Haskell: the UTxO of each golden `LedgerState_{Shelley..Babbage}`, held in its era's MemPack bytes, read with the next era's state through this backend's `duplicate_with_diffs` and through the sqlite backend's read-era decode, equals the UTxO of the 11.2.4 oracle's `translate_era` of that state (for Shelley to Allegra, whose translated ledger state holds the stowed AVVM stash instead, the `LedgerState_Allegra` golden), byte for byte (`tests/conformance/storage/test_ledger_db_v2_txout_upgrade.py`). The `GetUTxOWhole` content check is on the sqlite backend (previous entry); the answer's full `EncCBOR TxOut` is plan module 1.8's and the live LocalStateQuery answer M7.8.12b's.

**Status:** kept by decision (A1, C4); landed in module 6.3 (6.3a; `upgradeTables` and the `ExtLedgerState` dictionary in 6.3b).

**Discovered during:** M7 rework, module 6.3a (m7.6.3a, VNODE-696); the `upgradeTables` hook and the dictionary's table difference, module 6.3b (m7.6.3b, VNODE-697)

---

## Storage — the ledger store's rollback cleanup cannot run masked from the moment a throw lands

**Spec reference:** none (asynchronous exceptions are a runtime concern). Haskell: GHC base `Control.Exception` (`catch` runs its handler with asynchronous exceptions masked; `mask`, `bracket`; not vendored); ouroboros-consensus `withStateRef` (`LedgerDB/V2.hs:629-633`) and `withForkerByRollback` (`V2.hs:693-697`) at 88ae3dbc, whose releases run masked; `RAWLock.withWriteAccess` (a `generalBracket`, `RAWLock.hs:189-198` at the parent of 9913ef54b). vibe: `vibe.cardano.ledger.state_store.store` (the redo pattern, in the module comment above `_Wake`; `_staged_load`, `_swap_in`) and `vibe.core.resource_registry` (`_MaskedSection.__enter__`, `_mask_push`, `_acquire_interruptibly`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** a LedgerDB cleanup is a `bracket` release or a `catch` handler, and GHC runs both with asynchronous exceptions masked from their first instruction. A `throwTo` that arrives while one runs waits until it ends. A release's handler then rethrows the exception being handled (`generalBracket`'s `throwIO e`), and the throw keeps waiting until the handler that catches that exception returns, or until it blocks interruptibly. It replaces the exception only if it interrupts such a wait; a thread that finishes masked never receives it. However many arrive, none cuts a cleanup short.

**Delta:** this is a vibe-only deviation: Python cannot run an exception handler masked. An exception thrown with `PyThreadState_SetAsyncExc` lands at the handler's first eval-breaker point like anywhere else. The store's rollback handlers (a flush, a group build, an in-place load, and a fresh load with its swap) run their cleanup in the redo pattern, as `with self._lock.masked(): cleanup()` inside the `try`. A throw during the cleanup waits for it to end, and a throw before the mask holds makes the loop redo the cleanup. Two windows are left. Each needs two throws within a few bytecodes, the second at the redo's `continue` (a backward jump, outside its `try`):

1. a first throw inside `MaskedLock.masked()`, before its mask takes effect (`_MaskedSection.__enter__`, or `_mask_push` before it raises the depth);
2. a first throw in the writer's reopen after a swap (`_connect`, in `_swap_in`'s `finally`). The reopen stays unmasked because it can wait in SQLite's busy handler for up to its 5 s timeout, past the 2 s exit bound.

One registry throws at most once to a thread: one `AsyncCancelled` to a worker (`cancel_thread`, `vibe/core/resource_registry.py:940-946`) and only the first linked failure to its owner (`_deliver`'s `_first_failure`; one arriving while the registry closes is kept, not thrown, `resource_registry.py:1098-1114`). A second throw can still reach a store thread in three ways. Module-level `link()` throws once per linked thread that fails, with no dedup (`resource_registry.py:1351-1363`). A worker can get its registry's `AsyncCancelled` plus a failure from another registry or a `link()`. And the redelivery helper throws again an exception that a callback swallowed (`_redelivering_hook`, `resource_registry.py:505-550`).

Porting Haskell's shape does not close the windows. `mask $ \restore -> ...` only moves them: in Python `restore` is a call with the same few bytecodes before its exit pushes the mask again. A mask pushed as the throw is delivered (by `_throw_to`, or as the exception is raised) would have no owner to pop it. If the exception's handler never reached the matching pop, the thread would stay masked for good, every later throw to it would be deferred, and the registry's close would hang.

The store's redo pattern relies on `MaskedLock.masked()` raising a throw deferred during the cleanup as the block ends, in place of the handled exception: the redo loop catches it and the cleanup is not repeated. m7.8.16c (VNODE-660) kept that for `masked()` and `MaskedLock.masked()`, and made only `general_bracket` and the registries' `uninterruptibleMask` waits hold a deferred throw for the handled exception, as GHC does ([the kernel's masking entry](block_production.md#kernel-cancellation-exceptions-derive-from-systemexit-and-only-the-registrys-locks-are-masked)). The store's outcome after a throw during a rollback is still the throw, not the error being rolled back. In Haskell it would be the error, with the throw delivered after the handler. Both end the thread and close the store, so the store's state is the same.

**Implications:** the worst case is no worse than a crash at that point, provided nothing uses the store again in that process, to read or to write. A thread that took two throws is ending, and its registry closes the store next.

- A flush, a build or an in-place load: the write transaction is left open on the writer, and the owner and pool-name caches may be ahead of the rows. Every later `BEGIN IMMEDIATE` on the writer fails, so nothing is written on top of it, but reads through the writer still see the failed operation's rows, which the readers do not. SQLite rolls the transaction back when the writer is closed, or when the file is next opened after a crash.
- A fresh load before the rename: the staging file is left behind, with the staging connection open. The next open removes it (`StateStore.__init__`), and so does the next fresh load (`_staged_load`). The writer is back on the store's file and its generation: since the VNODE-660 final follow-ups (Elder's decision 3, 2026-12-24) the handler's first statement puts them back, with plain attribute stores, before any point a throw can land at. Before, that was part of the cleanup, and in 65 of the fresh load's 250 residual cases the writer was left on the staging connection, under the new generation, its transaction open: reads through the writer saw the half-loaded staging file while the readers, open on the store's file, saw the old store. The old store's file is untouched, and the next open reads it.
- After the rename: the writer is left closed. Every later call raises `sqlite3.ProgrammingError`, so the node fails stop. The new file is in place and nothing is corrupt.

`test_an_error_then_two_throws_never_leave_a_rollback_half_done` counts these cases without failing on them (`_RESIDUAL`). `_repair` undoes what they leave, as the next open would: it reopens the store's file, under a generation of its own if the writer was left on the staging file, and the sweep then checks that the writer is on the store's file and a reader reads what it reads. Measured on the VNODE-660 branch:

| Operation | Two-throw pairs checked | Residual | What the residual left |
|---|---|---|---|
| Flush | 4,777 | 95 | 90 the transaction open, 5 only the caches |
| Group build | 1,645 | 35 | 30 the transaction open, 5 only the caches |
| In-place load | 1,801 | 35 | 30 the transaction open, 5 only the caches |
| Fresh load | 16,491 | 250 | 215 the staging file only; 35 the writer closed after the rename (on 78db443d, before decision 3: 150 the staging file only, 65 the staging file and the writer on the staging connection with its transaction open, 35 the writer closed) |

The sweep records what each residual case left (`_residual_left`) and fails if one leaves the writer on the staging file.

A later way to close the reopen window, not done now: open the writer with `busy_timeout=0` and retry in short slices under the mask, checking for a deferred throw between slices, as `_acquire_interruptibly` waits for a lock (`resource_registry.py:633-650`). Owner: the ledger store's `_swap_in` (`vibe.cardano.ledger.state_store.store`, lane S4).

*Traceback-held cursors* (Elder's decision 4, 2026-12-24: fix the store's cycle if cheap, else record). A writer cursor that a frame's local holds in a statement not run to its end (after a `fetchone` that failed: the build's `SELECT` of the next group id, `count_rows`, the swap's checkpoint) lives as long as that frame, and a frame lives as long as a traceback that holds it. Meanwhile a `DROP TABLE` on the writer (a flush's reap of retired tables) fails with "database table is locked", and a `TRUNCATE` checkpoint is partial. Haskell has no counterpart: its handles are released by the `bracket`, not by the collector.

- *Fixed:* the redo's `landed` local held the exception whose traceback holds the redo's own frame, a cycle, so the frames outlived the exception until a collection even after the caller dropped it. Each redo now clears the local as it raises (`try: raise landed` / `finally: landed = None`; the module comment above `_Wake`). `test_a_rollback_redone_after_a_throw_leaves_no_cursor_alive_once_dropped` failed on 78db443d at 8 pairs of a build and 8 of an in-place load, and passes.
- *Fixed in the M7.8.16b roll-in (#268): the registry's deferred raise.* A throw deferred in a masked section was raised by `_MaskedSection.__exit__` (and `MaskedLock.__enter__`, `_Mask.__exit__`) from a local of its own frame (`deferred`), the same cycle. Measured with an injector that makes no cycle of its own, after the caller dropped the exception: 11 of a build's 153 pairs, 14 of an in-place load's 166, 23 of a fresh load's 1,291, none of a flush's 427 (on 78db443d: 19, 22, 31 and 0). The roll-in (c316a1b8) raises every deferred throw, and every other exception the registry holds in a local, as `try: raise deferred` / `finally: deferred = None` (`_take_deferred`'s docstring); `node/test_resource_registry_deferred_cycle.py` runs each site with the collector off and checks that what the caller's frame held is freed once the exception is dropped (all 14 tests failed on the old code).
- *Accepted: an exception the caller keeps.* It keeps its frames, and their cursors, whatever the store does (22, 25, 32 and 1 of those pairs). A registry `Thread` keeps its body's exception for `wait_thread`, but its registry closes the store next, and closing the writer finalises the cursors. Owner: the ledger store (lane S4); no change planned.

**Owners of what is held off** (Elder, 2026-12-24): the residual itself, the ledger store (`vibe.cardano.ledger.state_store.store`, lane S4), with its first-throw window inside `MaskedLock.masked()` the registry's (lane S8); the reopen's sliced retry, the ledger store (lane S4); the registry's deferred-raise cycle, the registry (lane S8; fixed in the M7.8.16b roll-in); a kept exception's cursors, the ledger store (lane S4).

**Status:** kept by decision (Elder Millenial, 2026-12-24: accept and record; the registry's owners agree). Narrowed by the VNODE-660 final follow-ups (2026-12-24): the writer is put back first, and the redo's own cycle is gone.

**Discovered during:** M7.8.16b part b (VNODE-660), the adversarial review of the follow-ups and its review (2026-12-24)

---

## Storage — ChainDB and LedgerDB publish state through one immutable snapshot swap, not STM

**Spec reference:** none. Haskell: `Ouroboros.Consensus.Storage.ChainDB.API` (`getCurrentChain`, `getTipPoint` are `STM`), `Ouroboros.Consensus.Storage.LedgerDB.API` (`forkerCommit :: STM m (m ())`), `ChainSel` (`switchTo`), the `StrictSVar` around the ImmutableDB open state and the `RAWLock` around the VolatileDB's.

**Era:** all

**Spec says:** nothing.

**Haskell does:** chain selection publishes the current chain, the LedgerDB tip, the invalid-block set and the follower updates in one STM transaction, so no reader can see half of a switch. The VolatileDB guards its state with a `RAWLock` (many readers plus one appender at once; a writer is exclusive). The ImmutableDB keeps its state in a `StrictSVar` (`ImmutableDB/Impl/State.hs:56`): `modifyOpenState` takes it exclusively for appends and closing, and `withOpenState` reads the last state put without waiting.

**Delta:** the vibe-node contracts (`vibe.cardano.storage.chain_db.api`, `vibe.cardano.storage.ledger_db.api`, module 6.1) turn the `STM` reads into synchronous methods that read one published immutable value. The LedgerDB is **synchronous and thread-safe** throughout (C2): its `m` actions, its forkers' and table handles' operations, and the ChainDB fields that only open or read LedgerDB forkers (`allocInRegistryReadOnlyForkerAtPoint`, `openReadOnlyForkerAtPoint`, `withReadOnlyForkerAtPoint`, `getStatistics`) are plain methods, and async callers use `asyncio.to_thread`; the other ChainDB `m` actions stay coroutines. `forkerCommit :: STM m (m ())` becomes `forker_commit(txn) -> Callable[[], None]`: it stages the new `LedgerSeq` in the caller's publish transaction (`PublishTxn`: one lock and one reference swap; an exception discards everything staged, as an aborted STM transaction does) and returns the cleanup, which the caller runs after the transaction. `ldbOpenHandlesLock` is `vibe.core.rwlock.RWLock` (read side: opening a state reference; write side: the garbage-collection prune, commit cleanup, `close_db`). The locks are taken in one order, L0 `chain_sel_lock` → L1 `open_handles_lock` → L2 publish lock → L3 leaf locks, checked at run time (`v2/locks.py`). Chain selection (module 6.6) publishes the chain, the ledger sequence, the invalid set and the follower updates through one such transaction under the chain-selection lock. The pre-M7 databases use the same `RWLock`, which has no append mode, so readers wait during appends. The Haskell-format ImmutableDB (`vibe.cardano.storage.immutable_db.state`) mirrors the `StrictSVar` instead: appends hold a lock, readers take the last state put without the lock and never wait. The Haskell-format VolatileDB (`vibe.cardano.storage.volatile_db.state`) has a read-append-write lock with Haskell's append mode instead (see the VolatileDB state entry below).

**Implications:** results match Haskell as long as every reader takes the published object once and never combines separately read pieces of state. That is the C3 rule, and it is what replaces the home-made STM (see the [runtime entry](../gap-analysis.md#runtime-the-home-made-stm-vibecorestm-is-not-ghc-stm-and-is-being-replaced)). Two separate reads (`get_immutable_tip()` then `get_volatile_tip()`) are two transactions, as two `atomically` blocks are in Haskell. There is no `retry`: nothing in the LedgerDB blocks waiting for a value to change. The RWLock only adds latency. One ChainDB field is a real STM variable since m7.6.9c: `cdbChain` is a `vibe.core.stm` `TVar` (`ChainVar.tvar`). Each write is one commit under `FollowerEnv.lock`, in the same section as the followers' copy, and the chain readers take an optional transaction. A caller's `STM` block that reads the chain (block fetch's decision loop) is invalidated by a switch and wakes at it, as in Haskell. The other fields stay published values.

**Status:** kept by decision (C2, C3); the LedgerDB side landed in module 6.3.

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Storage — ImmutableDB index cache maps past chunks and keeps 16 of them, not 250 decoded ones

**Spec reference:** none (storage is an implementation concern). Haskell: ouroboros-consensus 5.5.0.0 `Ouroboros/Consensus/Storage/ImmutableDB/Impl/Index/Cache.hs` (`CacheConfig`, `PastChunkInfo`, `getChunkInfo`, `evictIfNecessary`, `expireUnusedChunks`, lines 104-161, 281-316, 442-506, 614-672) and `Ouroboros/Consensus/Storage/ImmutableDB/Impl.hs:168-193` (`defaultArgs`: `pastChunksToCache = 250`, `expireUnusedAfter = 5 * 60`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** the cached index keeps the current chunk's primary offsets and secondary entries in memory, and up to `pastChunksToCache` past chunks, each decoded in full onto the heap (a `PrimaryIndex` and a `Vector (WithBlockSize Entry)`), in an LRU (`IntPSQ` by last use). A miss reads and parses both index files. The background thread `expireUnusedChunks` drops past chunks unused for `expireUnusedAfter`. The default of 250 past chunks is documented as "roughly 250 MB of RAM".

**Delta:** vibe-node keeps the `CacheConfig` shape, the current-chunk cache, the LRU with Haskell's eviction order and trace events, `openChunk` caching the previous chunk as the most recent past chunk, and the expiry loop (the caller runs it in a thread; `close` stops it, `restart` requires that). But a past chunk is its two index files `mmap`ped read-only (`trackfd=False`, so no descriptor is held), decoded entry by entry on each lookup. The default is `CacheConfig(past_chunks_to_cache=16, expire_unused_after=300)`. The mappings are closed when a chunk is evicted, expired or the cache is closed, because a mapping must not outlive a truncation of its file. Off the real file system (the in-memory `HasFS` of the tests) a past chunk is held as bytes.

**Implications:** this is the technology decision A4 (criterion 6, memory). A miss costs two `open`/`mmap` calls instead of a parse, so a small cache only has to cover the chunks read at the same time (the chunk before the tip for peers in sync, one chunk per peer streaming old blocks). Heap use per cached chunk is a few hundred bytes, and the mapped index pages are bounded by 16 chunks' files: about 2.3 MB for Shelley-era mainnet chunks, at most about 21 MB for full Byron chunks. Reading one block from each of 1,000 chunks leaves about 6 KB on the Python heap, and 5,000 seeded random lookups mixing hits and evictions about 9 KB (`tests/storage/immutable_db/test_cache_bound.py`). Observable behaviour (which blocks are found, the errors, the files) is unchanged; a `.secondary` file ending in a partial entry still raises `InvalidFileError` when its chunk is loaded. Reading a mapped page past the end of a truncated file raises `SIGBUS`, where Haskell's decoded copies can at worst be stale. Closing the index first, as Haskell's truncating paths (validation, `deleteAfter`) already do, is necessary but not enough on its own, because readers do not take the DB lock (`withOpenState`) and can be loading a chunk while it is truncated. So `close` also bumps a generation counter and waits for the loads in flight, which then drop their mappings instead of caching them, and until `restart` a miss reads the index files into bytes and caches nothing. Once `close` returns no index file is mapped, and the only trace difference is that misses in that window emit no eviction events.

**Status:** kept by decision (A4).

**Discovered during:** M7.2.3 (VNODE-454), ImmutableDB append and index cache

---

## Storage — ImmutableDB block codec is a temporary adapter until the Cardano codecs land

**Spec reference:** CDDL of each era's block; Haskell: ouroboros-consensus-cardano 5.5.0.0 `Ouroboros/Consensus/Cardano/Node.hs:159-248` (`encodeDiskHfcBlock`, `decodeDiskHfcBlock`, `reconstructHfcPrefixLen`, `reconstructHfcNestedCtxt`, `getHfcBinaryBlockInfo`).

**Era:** Shelley-based (Byron: decoded in full since M7.2.13b)

**Spec says:** a Cardano block on disk is `[era tag, era block]`; the header is the era block's first item.

**Haskell does:** decodes the whole block with the era's decoder and finds the header from it, for every era including Byron (whose header hash covers the `[tag, header]` envelope).

**Delta:** until the serialization module M7.1.7 implements `decode_disk_block` and `binary_block_info`, the ImmutableDB and the VolatileDB share the adapter `vibe.cardano.storage.cardano_disk` (wrapped by each database's `cardano_codec`) for appends, point lookups and streams alike (the iterators decode through the DB's codec, as `extractBlockComponent` does): it reads the envelope and the header with the token-level CBOR reader, keeps the block bytes as they are, and reads only the header's block number, slot and previous hash. Since VNODE-763 a Shelley-based block (tags 2-7) is first decoded in full by Haskell's decoder, the M7.1.7 strict codec (`decode_disk_block_strict`, each era's decoder at its `eraProtVerLow`), as `decodeDisk` does; the adapter then reads the header fields it needs and steps over the body items as well-formed CBOR (RFC 8949). Before, the body items were skipped by cborg `decodeTerm`'s rules, and `decodeTerm` refuses a Plutus bignum over a chunked byte string, which plutus-core's `encodeInteger` writes for any integer longer than 64 bytes and the era decoder reads: the m7.int.c1 check's `ValidateAllChunks` truncated preview at chunk 01850 (block 126, slot 7995211), which db-analyser 11.2.4 `validate-all-blocks` accepts (fixture `tests/fixtures/haskell-db/preview/immutable-01850/`, `tests/storage/test_chunked_bignum_block.py`). Dijkstra (tag 8) keeps the envelope-and-header reading until its decoders land. When validation parses a chunk file, each block is first framed as one well-formed CBOR item (`disk_block_size`) and then decoded, where Haskell runs the block decoder on the stream; a cut or ill-formed block fails at its first byte either way, so the truncation offset is the same. A Byron block (tag 0 or 1) is decoded in full by Byron's own decoders (m7.2.13a) with the codec config's epoch size (`CardanoImmutableCodec(byron_epoch_slots)`, else the one the node registers at boot, m7.2.13b), so it fails where Haskell's decoder fails; with no epoch size at all, a 3-item list behind a Byron tag raises `ByronBlockNotSupported` (a `NotImplementedError`) and any other item fails to decode, as `enforceSize` does. A Shelley-based block the era decoder rejects is therefore refused here too, with Haskell's decoder error (`ParseError` on reads, `Impl/Iterator.hs:736-757`; `ChunkErrRead` when a chunk is parsed). Framing before decoding changes the failure *text* (not the block or the truncation offset) where a bumped length head makes the block ill-formed CBOR further on: Haskell's decoder fails first (`Size mismatch when decoding Block`, `error: xprv needs to be 64 bytes`), vibe's framing walker first (`end of input`, `reserved additional information 30`).

**Implications:** appending and reading Shelley-based blocks gives Haskell's files byte for byte (checked on the preview fixtures). The parse-error difference is only observable for a block that was appended with malformed bytes, which chain selection never does (blocks reach the ImmutableDB after validation). The stored CRC still catches corruption on disk for whole-block reads (`GET_BLOCK`, `GET_RAW_BLOCK`, `GET_VERIFIED_BLOCK`); header reads (`GET_HEADER`, `GET_RAW_HEADER`, `GET_NESTED_CTXT`) read only part of the block and check no CRC, as in Haskell (`readHeader`, `Impl/Iterator.hs:694-705`), so corrupted header bytes are caught only if the adapter's lenient header reader fails on them. Byron chunks validate as Haskell's do (M7.2.13b): on preprod chunks `00000`-`00003` as cardano-node 11.2.4 wrote them (all 46 Byron blocks, the genesis EBB included), every parsed entry equals Haskell's secondary entry and streaming gives db-analyser's block numbers, slots and hashes; on 3,598 corrupted copies (every byte of the EBB, of a block with transactions and of an empty main block bumped by one, sampled bytes of the other 43 blocks, every block cut in its middle) `ValidateAllChunks` leaves the tip, the trace (with a read error's payload compared as "a read error at this block") and the files byte for byte that `db-analyser --db-validation validate-all-blocks` 11.2.4 leaves (`packages/vibe-cardano/tests/storage/immutable_db/test_byron_chunks.py`, 701 read errors and 1,470 hash mismatches among them). Two of those cases bump a main block's epoch, so its slot falls in chunk 1 while it stays in chunk 0's file: the release build has its chunk assertions off and keeps the block, and the replay matches it with `ENABLE_ASSERTIONS` off (with them on, vibe raises `NotSameChunk`, as a Haskell build with `asserts` would). Raw-bytes components (`GET_RAW_BLOCK`, `GET_RAW_HEADER`, `GET_HASH`, ...) do not decode and work for any era.

**Measured (M7.0.11c, 2026-12-28):** the Dijkstra part is observable. On the live devnet chain's ImmutableDB (45 Conway blocks), db-analyser 11.2.4 `validate-all-blocks` and vibe's `ValidateAllChunks` open agree on 2,061 of 2,106 damaged copies and differ on the 45 where a bumped byte turns a block's era tag 7 into 8: Haskell's `decodeDisk` runs the Dijkstra block decoder, which fails at the end of the header ("expected list len or indef"), so the chunk is truncated before that block (`InvalidChunkFile ... ChunkErrRead`); vibe reads the tag-8 block by its envelope and header and keeps it (`RewriteSecondaryIndex`, the block stays). Only disk corruption reaches it (no Dijkstra block exists on any chain we run), but the store keeps a block Haskell's store drops. Vectors: `tests/conformance/vectors/block/devnet-live-validate-all`; reported verdict-level and registered (2026-12-29) as one divergence owned by M7.1.7 (`test_era_tag_bumps_to_dijkstra_as_db_analyser`, `divergences/serialization.toml`): its removal of this adapter must turn all 45 into agreements.

**Status:** temporary for the Shelley-based eras; removed by M7.1.7. The Byron part is closed by M7.2.13b (VNODE-690).

**Discovered during:** M7.2.3 (VNODE-454), ImmutableDB append and index cache

---

## Storage — ImmutableDB validation fails closed until the block integrity check lands

**Spec reference:** none (storage is an implementation concern). Haskell: ouroboros-consensus 5.5.0.0 `Ouroboros/Consensus/Storage/ImmutableDB/Impl/Parser.hs:123-157` (`checkEntries`/`updateAcc`: CRC from the secondary entry, else `checkIntegrity`), `Impl/Validation.hs:385-405` (an unreadable secondary index gives no entries), `Impl.hs:168-193` (`immCheckIntegrity`), `Ouroboros/Consensus/Storage/ChainDB/Impl/Args.hs:177-211` (`completeChainDbArgs`: `immCheckIntegrity = checkIntegrity`), ouroboros-consensus-diffusion `Ouroboros/Consensus/Node.hs:872-877` (`nodeCheckIntegrity (configStorage cfg)`), `Ouroboros/Consensus/Shelley/Node/Common.hs:113-114` (`nodeCheckIntegrity = verifyBlockIntegrity`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** when a block's CRC does not match its secondary entry, or the entry is missing (the secondary index was lost, cut or corrupted, or the node crashed after writing the block and before writing its entry), `parseChunkFile` calls the block's integrity check (body hash and KES signature). A block that passes is kept and its entry rewritten; one that fails truncates the chunk. `GET_VERIFIED_BLOCK` runs the same check.

**Delta:** closed for the node at M7.2.7b: the node passes its `nodeCheckIntegrity` to the ImmutableDB (since M7.6.9d `open_chain_db` passes `init_storage.node_check_integrity` of the decoded `HardForkBlock`; from M7.2.7b `node/run.py` `_open_immutable_db` passed `cardano_check_integrity(slotsPerKESPeriod)`), which calls `consensus.shelley.integrity.verify_block_integrity` (ported by M7.3.8c, checked against the ledger oracle on the preview fixture blocks; the 10,731-case validation corpus gives Haskell's tip and files with it on every case, exactly as with the oracle check, m7.2.6b), so a Shelley-based block without a matching CRC is kept when it verifies and truncates the chunk when it does not, as in Haskell (`immutable_db/test_node_integrity.py`: a deleted `.secondary` is rebuilt byte-equal to Haskell's; a flipped KES-signature byte truncates there). `ImmutableDbArgs.check_integrity` keeps `integrity_unavailable` as the library default for library tests only; Haskell has no default (`immCheckIntegrity = noDefault`). Byron blocks and EBBs get Byron's check through the same predicate since M7.2.7b (entry "the Byron integrity check fails closed", closed). History, until M7.2.7b: nothing passed the check to the ImmutableDB; `ImmutableDbArgs.check_integrity` defaulted to `integrity_unavailable`, which rejects every block. A block whose CRC matches its entry is kept as in Haskell; a block without a matching entry is dropped with everything after it in the chunk, and `GET_VERIFIED_BLOCK` raises `CorruptBlockError`. The callable is injected, so M7.3.8 replaces the default without touching the ImmutableDB. Byron blocks were parsed in full from M7.2.13b, but their check (`verifyBlockIntegrity`, ouroboros-consensus-cardano `Byron/Ledger/Integrity.hs:63-68`, wired at `Byron/Node.hs:333`) was not ported until M7.3.8d, so a Byron block without a matching CRC failed closed like any other; the Byron db-analyser corpus is replayed with db-analyser's own `const True` (`Cardano/Tools/DBAnalyser/Run.hs:195-201`).

**Implications:** never keeps a block Haskell would reject, but after a power loss it can destroy on disk blocks Haskell keeps. A crash before the indices of block `i` leaves `i` blocks in the chunk where Haskell leaves `i + 1`. A crash during a `.secondary` append is worse: the torn last entry makes `readAllEntries` fail with `InvalidFileError`, validation treats the chunk as having no entries (`InvalidSecondaryIndex`), no block has a CRC to match, and the fail-closed check truncates the whole most recent chunk file to 0 bytes (the corpus's `drop-1-byte-secondary` case keeps 0 blocks); a deleted secondary index does the same, and a corrupted CRC field truncates the chunk at that entry's block. Under `VALIDATE_ALL_CHUNKS`, which the node uses after an unclean shutdown, losing or tearing chunk `k`'s secondary index empties chunk `k`, and validation then removes chunk `k` and every later chunk, because chunk `k + 1`'s first block does not follow the last block of chunk `k - 1` (`ChunkFileDoesntFit`, `Validation.hs:214-224, 420-431`). Haskell's real integrity check would have kept all of these blocks. The lost blocks are fetched again from peers, so the chain tip, not the block validity, is what differs, and only until resync, which after a `VALIDATE_ALL_CHUNKS` open can mean re-fetching everything after chunk `k`. The corpus checks the Haskell outcome with an oracle integrity check and the fail-closed outcome with the default.

**Status:** closed at M7.2.7b (VNODE-480) for Shelley-based blocks, and for Byron blocks and EBBs in wave S2b (entry "the Byron integrity check fails closed", closed); the implications above describe the pre-M7.2.7b node.

**Discovered during:** M7.2.2 (VNODE-449), ImmutableDB validate on open

---

## Storage — Haskell's database tools are not ported

**Spec reference:** none. Haskell: the `db-analyser`, `db-truncater`, `db-synthesizer` and `snapshot-converter` executables of ouroboros-consensus-cardano, shipped with cardano-node 11.2.4.

**Era:** all

**Spec says:** nothing.

**Haskell does:** ships four standalone database tools next to the node.

**Delta:** vibe-node has no equivalents. The Haskell binaries are used as test oracles instead (for example `db-analyser --store-ledger` in the ledger differential).

**Implications:** none for node behaviour, since these are separate programs. Once the ImmutableDB, VolatileDB and snapshot formats are Haskell's (A6, A7), the Haskell tools work on a vibe-node database, apart from the UTxO tables in the sqlite ledger store.

**Status:** kept by decision (NEW item in the rework plan).

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Storage — ledger snapshot encoding v2 (cardano-node 11.3) is refused

**Spec reference:** none. Haskell: ouroboros-consensus 5.5.0.0 `Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs` (encoding v1, written by 11.2.4); cardano-node 11.3 introduces encoding v2.

**Era:** all

**Spec says:** nothing.

**Haskell does:** 11.2.4 reads and writes snapshot encoding v1. 11.3 writes v2.

**Delta:** the snapshot reader (module 6.4) reads v1 only and fails loudly on v2. The `state` codec it calls (m7.4.19, `vibe.cardano.consensus.shelley.snapshot_codec`) checks the envelope first, as 11.2.4's `decodeLBackwardsCompatible` does (`Snapshots.hs:461-512`), and raises `UnknownSnapshotEncodingVersion` with Haskell's `UnknownVersion <n>` text for any version but 1, before reading anything else.

**Implications:** a Mithril snapshot taken by an 11.3 or later node cannot be restored; vibe-node would have to replay. The upgrade track must add v2 before the claim if the claim targets 11.3 or later.

**Status:** kept by decision until the upgrade track. The typed refusal is tested (`packages/vibe-cardano/tests/ledger/test_mithril_nes.py`).

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Storage — a ledger snapshot written before ledger-core 1.23 cannot be read by 11.2.4

**Spec reference:** none (the ledger specs define the ledger state abstractly, with no on-disk form). Haskell: cardano-ledger-core `CHANGELOG.md:89-94` at 8af7a3a9 (`SnapShots` now holds `MarkSnapShot`, `SetSnapShot` with the Leios committee, and `GoSnapShot`: "The on-disk ledger state format changes and requires replay"); ouroboros-consensus 88ae3dbc `Storage/LedgerDB/Snapshots.hs:461-512` (encoding v1 has no version for the ledger layout inside it).

**Era:** all (the layout of the current era's `NewEpochState`)

**Spec says:** nothing.

**Haskell does:** 11.2.4 reads a snapshot `state` file whose `NewEpochState` has the ledger-core 1.23 layout. A file written by an older node has the same envelope (`[1, ExtLedgerState]`) and fails inside the ledger state with a `DeserialiseFailure` (`InitFailureRead (ReadSnapshotFailed …)`), so the LedgerDB does not restore from it. Its `meta` can also lack `tablesCodecVersion`, which 11.2.4 requires.

**Delta:** none in behaviour: vibe-node's codec (m7.4.19) reads the same layout and fails on the same byte. The local preview snapshot, written before cardano-node 10.7, is rejected by 11.2.4 and by vibe at byte 1026645 (`Number of bytes mismatch. Expected 32 number of bytes, but got 28`; m7.3.12's check, infra/ledger-oracle/README.md).

**Implications:** the Mithril boot and the 4.19 acceptance on preview need a snapshot with the ledger-core 1.23 layout, written by an 11.2.4 node or by any node 11.2.4 can read (the preview snapshot used for 4.19 was written after cardano-node 10.7, and 11.2.4 loads it); a snapshot from an older node cannot seed vibe-node, exactly as it cannot seed 11.2.4. Nothing in the envelope says which layout the ledger state has, so this is detected only by the decode failing.

**Status:** matches Haskell.

**Discovered during:** M7.4.19 (VNODE-568)

---

## Storage — the UTxO table key is a big-endian `TxIn`, not the ledger's `MemPack TxIn`

**Spec reference:** none (the ledger specs define `TxIn` abstractly; the CDDL `transaction_input` is `[txid, uint .size 2]`). Haskell: ouroboros-consensus-cardano 88ae3dbc `src/shelley/Ouroboros/Consensus/Shelley/Ledger/Ledger.hs:329-356` (`BigEndianTxIn`, `BigEndianTxIx`; `type instance TxIn (ShelleyBlock proto era) = BigEndianTxIn`), `src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Ledger.hs:65-101` (`CanonicalTxIn` wraps it); cardano-ledger 8af7a3a9 `libs/cardano-ledger-core/src/Cardano/Ledger/TxIn.hs:73-80` (the ledger's `MemPack TxIn`).

**Era:** Shelley onwards (the LedgerDB UTxO table of any Shelley-based era)

**Spec says:** nothing about the table's bytes.

**Haskell does:** Haskell has two MemPack layouts for a `TxIn`. The ledger's packs the 32-byte `TxId` and then the `Word16` index in host (little-endian) order. Consensus keys its UTxO table with `BigEndianTxIn`, whose index goes through `byteSwap16`, so that the packed keys sort as `Ord TxIn` does (the Haskell comment says so and points at cardano-ledger#5336). Both the snapshot `tables` file and the on-disk backends use the consensus layout.

**Delta:** none now. m7.4.19's table codec packs and unpacks `BigEndianTxIn`. Its first draft used the ledger's `pack_tx_in`/`unpack_tx_in`, which read index 1 as 256. The devnet snapshots only hold index 0, so their round trip passed. The preview snapshot's re-encode differed at byte 1,711,571, the first index above 0, and that found it.

**Implications:** any code that writes or reads LedgerDB table keys (the V2 `tables` file, a future on-disk backend, the Mithril boot) must use the big-endian layout, not `tx_out.pack_tx_in`. `consensus.ledger.tables.iter_tables` already notes the sort-order trap. `test_tables_key_index_is_big_endian` pins the bytes, and the preview round trip checks a real file.

**Status:** matches Haskell (m7.4.19).

**Discovered during:** M7.4.19 (VNODE-568), the preview round trip

---

## Storage — the snapshot `state` codec reads the AnnTip, the PerasState and the default GovState as opaque terms

**Spec reference:** none (the specs define no on-disk ledger snapshot). Haskell: ouroboros-consensus 88ae3dbc `ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HeaderValidation.hs:684-750` (`defaultDecodeAnnTip`, `decodeAnnTipIsEBB`, `decodeHeaderState` with `decodeWithOrigin`), `Ouroboros/Consensus/Ledger/Peras.hs:90-101` (`decodePerasState`); cardano-ledger 8af7a3a9 `eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:341-356` (`DecShareCBOR (ConwayGovState era)`).

**Era:** all (Conway for the GovState)

**Spec says:** nothing.

**Haskell does:** `readExtLedgerState` decodes every part of the `state` file with its typed decoder. A `WithOrigin AnnTip` that is not `[]` or `[x]`, an `AnnTip` of the wrong length, a `PerasState` that is not a 2-list, or a `GovState` that is not the 7-field `ConwayGovState` record fails the read (`ReadSnapshotFailed`), and the LedgerDB does not restore from that snapshot.

**Delta:** until the ledger lane switches it to 3.14a's typed `decode_ext_ledger_state` (M7.4.19, milestones.md), m7.4.19's `vibe.cardano.consensus.shelley.snapshot_codec` keeps the `WithOrigin AnnTip` and the `PerasState` as their exact bytes. It accepts any well-formed CBOR term in those two places. The re-encoding writes those bytes back unchanged. ~~By default the `GovState` is also one undecoded term (m7.4.4's `ledger_state_codec`); with `typed_gov=True` the Conway `GovState` is decoded with m7.4.3's types, a failure's offset within the `GovState` term, not the file.~~ Closed for Conway in M7.4.3b: `ledger_state_codec` decodes a Conway `GovState` in place on the file's decoder at load (Haskell's `decShareCBOR` of `UTxOState`, Shelley `LedgerState/Types.hs:268-284`), so a malformed record is refused by default, at its file offset, as Haskell refuses it; `typed_gov=True` changes nothing for an in-memory Conway state. A pre-Conway `GovState` (Shelley to Babbage) is still one undecoded term, held to the pre-Conway `ShelleyGovState` hook (milestones, S0/S4 held row).

**Implications:** a `state` file that is malformed in exactly those positions decodes here and fails in 11.2.4. Haskell writes only well-formed files, so such a file comes only from damage on disk or a hand-made snapshot, and the codec is not on the live accept/reject path. 3.14a's typed `HeaderState` and `PerasState` decoders (already what the Mithril boot reads, M7.3.14b) replace the strip when M7.4.19 switches `snapshot_codec` to them. `test_a_malformed_ann_tip_is_refused` and `test_a_malformed_peras_state_is_refused` are strict xfails registered in `tests/conformance/divergences/ledger-state.toml` (to be re-owned to the ledger lane, M7.4.19: milestones.md held row; the toml still names the m7.3.14 branch until then), and `test_a_malformed_gov_state_is_refused_at_its_file_offset` pins the default refusal of a malformed Conway gov state and its file offset (M7.4.3b).

**Status:** open until M7.4.19's `snapshot_codec` switch (AnnTip, PerasState) and, for a pre-Conway `GovState`, the pre-Conway `ShelleyGovState` hook. The Conway typed-gov default is done in M7.4.3b.

**Discovered during:** M7.4.19 (VNODE-568), adversarial review

---

## Storage — the clean-shutdown marker is written after the ChainDB closes

**Spec reference:** none. Haskell: `runWith` (`vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs:481-547`), `runWithCheckedDB` (`.../Node/Recovery.hs:93-143`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** `continueWithCleanChainDB`'s exception handler writes `clean` while the exception is still inside `withRegistry`; the ChainDB, allocated in that registry, is closed afterwards when the registry closes.
**Delta:** vibe-node's shell (`run._run_threads_until_exception`) stops the threads and closes the ChainDB before the exception reaches the handler, so `clean` is written after the close. The handler, its condition and the marker file are Haskell's.
**Implications:** none observable in a clean run. A power cut between Haskell's marker write and its close leaves `clean` on an unclosed database; vibe-node never does. The order matters for vibe-node because the legacy VolatileDB buffers block writes until `close()`; writes are synchronous in Haskell.
**Discovered during:** M7.2.8 node checked DB (VNODE-493)
**Status:** kept, documented here.

---

## Storage — the DB marker is fsynced when it is created

**Spec reference:** none (storage is an implementation concern). Haskell: `checkDbMarker` (`vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/DbMarker.hs:65-110`): `createNetworkMagicFile` (:104-110), `readNetworkMagicFile` (:98-102), `dbMarkerParse` (:178-186); called first by `stdWithCheckedDB` (`.../Ouroboros/Consensus/Node.hs:835-848`), at 88ae3dbc. The `fsync` primitives are blockio 0.2.1.0's (`System.FS.BlockIO.API.HasBlockIO`: `hSynchronise`, `synchroniseDirectory`; `ioHasBlockIO` in `System/FS/BlockIO/Internal.hs`), the version 11.2.4 builds against (`infra/ledger-oracle/cabal.project.freeze`); fs-api 0.4.0.0's `HasFS` has none.
**Era:** all
**Spec says:** nothing.
**Haskell does:** on an empty database root, `createNetworkMagicFile` writes the magic with `withFile hasFS pFile (AppendMode MustBeNew)` and `hPutAll`, and closes the file. Nothing is flushed or fsynced, neither the file nor the root directory. On every later start `readNetworkMagicFile` reads the whole file and parses it with `readMaybe`; an empty or cut file is `CorruptDbMarker` (:186), and a root with no marker but other entries is `NoDbMarkerAndNotEmpty` (:85-92). `stdWithCheckedDB` throws either, and the node exits.
**Delta:** two vibe-only steps, both in `check_db_marker` (`vibe.cardano.node.db_marker`).

1. After writing a new marker, vibe synchronises its handle (`fsync`) before closing it, then synchronises the root directory, before `check_db_marker` returns and before the ChainDB creates anything.
2. At start-up, a `protocolMagicId` that is the root's only entry and whose bytes are a proper prefix of `dbMarkerContents` (the empty file included) is treated as absent: vibe removes it, synchronises the root, and creates it again as in step 1. Haskell returns `CorruptDbMarker` for such a file when it does not parse (the empty file, :186), and `NetworkMagicMismatch` when it does (a cut mainnet marker `7648` parses as magic 7648). Every other case is Haskell's: a full other magic is `NetworkMagicMismatch`, contents that are not a prefix of the expected ones are parsed as Haskell parses them (`CorruptDbMarker` or `NetworkMagicMismatch`), and a cut marker with any other entry beside it (`lock`, `clean`, a directory, any file) gets Haskell's error. A warning is logged when a marker is written again; Haskell has no such trace, since it never takes this path.

 `check_db_marker` takes a fourth argument for this, a `HasBlockIO` (`vibe.cardano.storage.fs.api`: blockio's two synchronisation fields, with blockio's names). The run shell passes its `DbRootFS`, which implements them with `os.fsync` on the file descriptor and on the directory opened read-only, as `ioHasBlockIO` does. `io_has_block_io` gives the same fields over the full `IoHasFS`. The read, the parse, the contents and the three errors are Haskell's, unchanged.
**Implications:** a power cut in the seconds after a node's first start, before the kernel writes the marker back, could leave `protocolMagicId` empty (as LazyFS does: it keeps the entry and drops the un-fsynced bytes), or lose the entry while a later one survives. POSIX does not order directory updates. Either way the Haskell node and vibe-node before this change refused the database on every restart until someone deleted it. VNODE-806's power-loss rerun found this at seed 2718, cycle 1: the relay was cut 20.9 s after its first start, before LazyFS's 30 s write-back, and both nodes then exited with `CorruptDbMarker` on every restart. Criterion 8 of the challenge (recover from a power loss at any time without human intervention) rules that out for vibe-node, so vibe departs from Haskell here. No peer can observe the marker: it never crosses the network and does not take part in block, transaction or tip validity. The costs are two `fsync` calls on a database's first start only; an existing marker is read and never synchronised. A Haskell node opens a directory vibe created, and vibe one a Haskell node created, as before, since the bytes are the same. `test_checked_db.py`, `TestDbMarkerPowerCut`: with `SimBlockIO`'s power-cut model the marker survives a cut right after creation, whether the cut keeps unsynchronised entries (LazyFS) or drops them, and without the two synchronisations the same cut gives `CorruptDbMarker` (Haskell's behaviour).

**Why step 2 is narrow, and why it is still criterion 8.** Step 1 leaves a window of a few milliseconds per database, on its first start: from `os.open(O_CREAT | O_EXCL)` until the file's `fsync` returns. A cut inside it leaves `protocolMagicId` with fewer bytes than `dbMarkerContents` on a file system that keeps the new entry (LazyFS does), which both nodes would refuse on every restart. Step 2 closes it. It can only fire on what that cut leaves, because nothing else exists in the root until the marker is complete. The run shell's order guarantees this: `std_with_checked_db` (`node/run.py`) calls `check_db_marker` first, then `with_lock_db` creates `lock`, then `run_with_checked_db` reads and removes `clean`, and only then does the ChainDB create its directories (Haskell's order, Node.hs:835-848). `__main__` and `run_node` create nothing in the database root before the shell: the socket path, the configuration and the trace endpoints live elsewhere. So the rule needs no exception for `lock`: the lock file is created after the marker has been fsynced, and a cut marker beside `lock` is never the remains of a vibe start. A database a Haskell node created (no fsync) and cut after its first start has `lock` and the ChainDB's directories beside the empty marker, so vibe answers `CorruptDbMarker` there, as Haskell does. The removal is fsynced before the new creation, so a cut during the recovery leaves the cut marker, an empty root (a first start) or the new marker's own creation window, each of which the next start handles. Writing to a temporary name and renaming it would not do: a leftover temporary file makes the root non-empty without a marker (`NoDbMarkerAndNotEmpty`, fatal in both nodes). Linux's `O_TMPFILE` and `linkat` would, but are not available on macOS or every FUSE file system. What step 2 gives up from Haskell: a root holding nothing but a marker that is a proper prefix of this network's (for example `7` when starting with mainnet's `764824073`) is taken over instead of refused. Such a root holds no chain data, and the operator's only remedy in Haskell would be to delete the file, which is what vibe does. Two processes started on one empty root at the same moment race. In Haskell the second is refused in every interleaving: its `MustBeNew` open fails, or it reads the first's marker empty or cut (`CorruptDbMarker`, or `NetworkMagicMismatch` when the cut parses), or whole (`NetworkMagicMismatch` for another magic; for the same magic it waits on `lock` and gets `DbLocked`). With step 2 the second may instead remove the first's marker, if it reads it while it is still a proper prefix of its own expected contents and before `lock` exists, and write its own; the first then writes into the removed file and carries on. With the same magic nothing changes: the marker left holds the same bytes, and `lock` lets only one of them run. With two different magics (two nodes of different networks started on one directory within milliseconds of each other, an operator error) the marker left is the second's, and a complete marker can be taken too when it is a proper prefix of the other magic (`2` before `22`). If the first then takes `lock`, it runs its own network in a directory marked with the other one, and its next start fails with `NetworkMagicMismatch`, where Haskell would have refused the second process at once. This is not closed: only a lock taken before the marker check would close it, and that changes the order (the marker before `lock`) that step 2 rests on. No peer can observe any of this. `TestDbMarkerPowerCut::test_a_cut_inside_the_creation_is_recovered_on_restart` (the cut during the write and during the `fsync`), `TestDbMarkerCutCreation` (lone empty or prefix markers written again; lone non-prefix contents, a cut marker beside `lock`, `clean`, a directory or another file, and a full other magic all get Haskell's error) and `TestCheckedDbOrder` (the root holds only the complete marker when `with_lock_db` is called).

**Audit: every database file read at start-up, before and during the ChainDB open, and what damage does to it.** Read-only inputs (the configuration, genesis files, topology, keys) are left out. "Fatal" means the node exits on every restart until someone repairs the directory by hand.

| File | Haskell 11.2.4 (88ae3dbc) on damage | vibe-node on damage | Can a power cut make it fatal? |
|---|---|---|---|
| `protocolMagicId` | Empty, cut or unparsable: `CorruptDbMarker`; missing in a non-empty root: `NoDbMarkerAndNotEmpty`; the node exits (DbMarker.hs:85-102, :186; Node.hs:838-842). Never fsynced (:104-110). | The same checks and errors (`node/db_marker.py`), except that a cut marker alone in the root is written again (step 2). | Haskell: yes, on a first start (the finding above). vibe: no. The file and then the root are fsynced before anything else is created in the root, so a cut after `check_db_marker` returns leaves the full marker; a cut inside the creation leaves a cut marker alone in the root, which the next start writes again (step 2). |
| `lock` | `withLockDB` opens it with `O_CREAT` and takes a `flock`. Its contents are never read, and a missing file is created (DbLock.hs:28-38; `filelock`'s `Flock.hsc`). | The same calls (`node/db_lock.py`, `os.open(O_WRONLY \| O_CREAT)` + `fcntl.flock`). | No. Nothing in it is read. |
| `clean` | Only its existence is read (`hasCleanShutdownMarker`, Recovery.hs:35-40); it is empty by design. Missing means an unclean shutdown, so the next start validates everything (`ensureValidateAll`). It is removed only after a start that found it (:55-62, :113-118). | The same (`node/recovery.py`). | No. A lost `clean` means a full validation, which is the safe direction. A cut just after a clean stop can keep `clean` while dropping un-fsynced block writes. Both nodes then open with `ValidateMostRecentChunk` and the VolatileDB parser, which still cut damaged files. This is the same in both nodes and is not changed here. |
| `gsm/CaughtUpMarker` | Only its existence is read; it is empty (`realMarkerFileView`, GSM.hs:530-556). | Not created or read: the GSM starts as Haskell does without the marker (`node/gsm.py`). | No. |
| `immutable/NNNNN.{chunk,primary,secondary}` | `validateAndReopen` (ImmutableDB/Impl/Validation.hs:80-159): a chunk is truncated at its first bad block (:442), its secondary index rewritten (:455) and its primary index rebuilt (:463), and later chunks are removed (`removeFilesStartingFrom`, :159, :261-263, :297, :305). Never fatal. | The port (`storage/immutable_db/validation.py`, `validate_and_reopen` and the functions it calls). It gives Haskell's tip and files on all 10,731 cases of the validation corpus (m7.2.6b), with the real integrity check (entry "ImmutableDB validation fails closed", closed). | No. Blocks lost to a cut are fetched again. |
| `volatile/blocks-N.dat` | `mkOpenStateHelper` (VolatileDB/Impl/State.hs:355-450): a file is truncated at the first block that does not parse, or that fails the integrity check under `ValidateAll` (`truncateError`, :438-450). | The port (`storage/volatile_db/state.py`, `mk_open_state_helper`, `truncate_error`). | No. |
| `ledger/<slot>[_<suffix>]/{meta,state,tables}` | `initialize`'s `tryNewestFirst` (LedgerDB/API.hs:586-653). A snapshot that is too recent is deleted if temporary. A missing or foreign `meta`, or a legacy snapshot, is skipped. Any other read failure (a cut `state`, a bad CRC) is deleted if temporary and skipped. With none left the node replays from genesis. Snapshots are not fsynced (Snapshots.hs:548). | The port (`storage/ledger_db/api.py`, `initialize`). | No. The worst case is a replay from an older snapshot or from genesis. |
| `ledger/ledger-state-maps.sqlite` (with `-wal`, `-shm`, `.loading`), vibe-only | No counterpart. The LSM backend keeps its own session; this store replaces it (entries "UTxO tables in the node's single sqlite store" and "the sqlite (store) backend restores a snapshot into the store on every open"). | SQLite in WAL mode with `synchronous=FULL` (`ledger/state_store/store.py`, `_connect`): a commit is durable when it returns, and SQLite rolls the WAL forward or back after a cut. The staging file of an interrupted fresh load is deleted when the store opens (`StateStore.__init__`, `_remove_db_files`). The store is rebuilt from a snapshot on every open. | No. It relies on SQLite's crash safety, which needs `fsync` to be honoured. |
| `immutable/`, `volatile/`, `ledger/`, `gsm/` | Created if missing when each database opens (`createDirectoryIfMissing hasFS True`, ImmutableDB/Impl.hs:264, VolatileDB/Impl.hs:210). | The same (`immutable_db/impl.py`, `volatile_db/impl.py`, `std_mk_chain_db_has_fs`). | No. |

The Praos nonce cache, the one other file vibe used to read at start-up, was deleted in M7.6.9d (step 4). The nonces are now the LedgerDB's `ChainDepState`. So `protocolMagicId` is the only file in the database whose damage after a power cut stopped vibe-node from restarting. Only the evidence above was checked: the model tests and the code paths. VNODE-806's seed-2718 battery on the devnet host, cycles 1-50, is the card's live acceptance and has not been run on this change yet.

**Residual window: closed by step 2.** The first version of this change (commit `d2f2ca10`) left the creation window open and pinned it with a strict `xfail`; step 2 closes it, and that test now checks that the restart succeeds.

**Discovered during:** M7.0.14 power-loss reruns (VNODE-806), seed 2718, cycle 1; fixed in M7.2.8c (VNODE-808).
**Status:** permanent deliberate deviation (criterion 8).

---

## Storage — VolatileDB state: a read-append-write lock and copy-on-write maps instead of a persistent value

**Spec reference:** none. Haskell: ouroboros-consensus 5.5.0.0 `Ouroboros/Consensus/Storage/VolatileDB/Impl/State.hs:73-301` (`VolatileDBEnv`, `OpenState`, `modifyOpenState`, `withOpenState`), `Impl.hs:605-616` (`getterSTM`); `Control.RAWLock` (package `rawlock`, not vendored; its in-tree predecessor `Ouroboros/Consensus/Util/MonadSTM/RAWLock.hs` is in the vendored ouroboros-consensus history at the parent of commit `9913ef54b`, "Use hackage `rawlock`": `read` at lines 213-224, the state transitions at 387-483).

**Era:** all

**Spec says:** nothing.

**Haskell does:** the open state is an immutable value (`Map`s and `Set`s) inside a `RAWLock`: readers run concurrently with one appender, a writer is exclusive. An append builds a new state value and puts it back when it ends; the `STM` getters `getBlockInfo`, `filterByPredecessor` and `getMaxSlotNo` read the value with `RAWLock.read`, which retries while a writer (garbage collection) holds the lock, and return a function over the value they read. The lock is writer-biased: once a writer waits, new readers and appenders wait behind it. An exception while appending or writing, or an `UnexpectedFailure` while reading, poisons the lock, so every later access throws `ClosedDBError` carrying it.

**Delta:** `vibe.cardano.storage.volatile_db.state` keeps the same structure (the three indices, the write handle and offset, `DbClosed` carrying the poisoning exception) and a `RAWLock` with the read, append and write modes over a `MaskedCondition`, each access a `general_bracket` (M7.7.12f, the entry "throw-safe storage locks"), writer-biased as in Haskell. The reverse and successor maps are `dict`s updated in place under a mutex; a getter marks them shared and the next update copies them first (copy-on-write), so a returned function never sees a later state. Garbage collection holds the mutex for its whole body (the file removals, the index updates and the `MaxSlotNo` recompute), so a getter that arrives during it waits, as Haskell's `RAWLock.read` retries. The per-file `FileInfo` hash set is updated in place, because only the appender and the writer read it.

**Implications:** none observable: a getter sees the state before or after a garbage collection, never part of one (`test_gc.py::test_getters_never_see_a_collection_half_done`), a file is never removed under a reader, and the close-on-error behaviour and its `ClosedDBError` causes are Haskell's (`test_units.py`). A block becomes visible to the getters once its bytes are written, a moment before its append releases the lock (Haskell publishes it on release); no caller can tell the two apart, because the bytes are already readable. Python's per-block index cost (about 870 bytes) is higher than GHC's, and still far below the block bytes the pre-M7 store keeps (`test_memory.py`).

**Status:** kept, documented here.

**Discovered during:** M7.2.5 (VNODE-464), VolatileDB port

---

## Storage — VolatileDB block codec is a temporary adapter until the Cardano codecs land

**Spec reference:** CDDL of each era's block; Haskell: ouroboros-consensus-cardano 5.5.0.0 `Ouroboros/Consensus/Cardano/Node.hs:159-248` (`encodeDiskHfcBlock`, `decodeDiskHfcBlock`, `getHfcBinaryBlockInfo`), ouroboros-consensus 5.5.0.0 `Ouroboros/Consensus/Storage/VolatileDB/Impl/Parser.hs:48-107` and `Ouroboros/Consensus/Util/CBOR.hs:245-308`.

**Era:** Shelley-based (Byron: decoded in full since M7.2.13b)

**Spec says:** a Cardano block on disk is `[era tag, era block]`; the header is the era block's first item.

**Haskell does:** `parseBlockFile` runs the full era decoder (`decodeDisk`) incrementally over the file and truncates at the first block it fails on; reads decode with the same decoder.

**Delta:** until the serialization module M7.1.7 implements `decode_disk_block` and `binary_block_info`, the VolatileDB uses the disk-block adapter `vibe.cardano.storage.cardano_disk` it shares with the ImmutableDB, wrapped by `vibe.cardano.storage.volatile_db.cardano_codec`. The parser finds each block's extent as one well-formed CBOR item (RFC 8949, `skip_well_formed`), then the adapter decodes a Shelley-based block (tags 2-7) in full with Haskell's decoder (the M7.1.7 strict codec, as `decodeDisk` does) and reads the header's block number, slot and previous hash. Before VNODE-763 both steps used cborg `decodeTerm`'s rules, which refuse a Plutus bignum over a chunked byte string: a block a peer sent with such a datum could be put but was truncated away at the next open (`tests/storage/test_chunked_bignum_block.py::test_a_received_block_is_put_and_read_back`). Behind a Byron tag (0 or 1) the adapter runs Byron's own decoders (m7.2.13a) with the codec config's epoch size (`CardanoVolatileCodec(byron_epoch_slots)`, else the one the node registers at boot, m7.2.13b). With no epoch size at all it applies only the Byron decoder's first check, a list of exactly 3 items (`enforceSize "BoundaryBlock" 3` and `enforceSize "Block" 3`, cardano-ledger `eras/byron/ledger/impl/src/Cardano/Chain/Block/Block.hs:486` and `:329`), and a 3-item list raises `ByronBlockNotSupported` (a `NotImplementedError`), which stops the open instead of truncating. Writing re-emits the block's original bytes (`encode_disk` returns them), and the header offset is the measured position of the header in those bytes, where Haskell's `getHfcBinaryBlockInfo` gives the constant 3 for every Shelley-based block (`shelleyBinaryBlockInfo`'s offset 1 plus the 2-byte envelope).

**Implications:** blocks that Haskell's decoder accepts are parsed, indexed and re-written byte for byte (checked on the Haskell-written preview file), and every torn, ill-formed or non-block item truncates where Haskell truncates, a Byron tag on a Shelley-based block included (`test_crash_cut.py`). The byte-identical re-put checks framing, file numbering and splitting, not an encoder, since the bytes written are the bytes read; a golden over blocks built independently of the fixture follows with M7.1.7. The measured header offset equals Haskell's 3 for every minimally framed block (all 774 in the fixture) and could differ only for a block whose envelope or list head uses a longer CBOR length encoding than needed. A file of Byron blocks parses as Haskell's would (M7.2.13b): all 46 preprod Byron blocks give Haskell's hash, slot, block number, previous hash, EBB flag, header offset and size, and the nested context Haskell keeps (`unnest (getHeader blk)`: `byronHeaderBlockSizeHint`, the block annotation plus 9 bytes, not the stored size the ImmutableDB's `reconstructNestedCtxt` gives); and each of the 3,598 corrupted copies of the preprod chunks stops at the block where db-analyser 11.2.4's decoder failed on the same bytes, or keeps every block where it decoded them all (701 and 2,897 cases; `packages/vibe-cardano/tests/storage/volatile_db/test_byron_blocks.py`). Both parsers run the same `decodeDisk ccfg` over the same `withStreamIncrementalOffsets` in Haskell, so the ImmutableDB's verdict is the VolatileDB's. A block whose bytes are well-formed CBOR with the right envelope and header prefix, but which the era decoder would reject, is kept on open here where Haskell truncates its file at it. Only damage on disk can produce such a block (blocks are put after their header was validated), and the integrity check before the copy to the ImmutableDB still rejects it.

**Status:** temporary for the Shelley-based eras until the C2 cutover (plan module 6.9). M7.1.7 landed the strict HFC codec, and since m7.6.9b the ported ChainDB has its own VolatileDB codec over it: `vibe.cardano.storage.volatile_db.hard_fork_codec.HardForkVolatileCodec`, whose blocks are `HardForkBlock`s decoded by the era decoders. On the frozen 11.2.4 devnet chain it re-writes all 109 blocks byte for byte, and gives Haskell's `headerOffset`/`headerSize` (the constant 3) and header hash for each. The live VolatileDB keeps this adapter until 6.9 switches it. The new codec refuses Byron blocks with `ByronBlockNotSupported`, as the ported ChainSel does (Byron headers are DEFER-LOW; see the consensus gap entry), and that stops an open rather than truncating the file. The Byron part of this adapter is closed by M7.2.13b (VNODE-690).

**Discovered during:** M7.2.5 (VNODE-464), VolatileDB port

---

## Storage — a Byron block's nested context carries a different size in the ImmutableDB and the VolatileDB

**Spec reference:** none (the nested context is an implementation concern). Haskell: ouroboros-consensus `Storage/VolatileDB/Impl/Parser.hs:98` (`pbiNestedCtxt = case unnest (getHeader blk)`), ouroboros-consensus-cardano `Byron/Ledger/Block.hs:154-174` (`mkByronHeader`: `byronHeaderBlockSizeHint` is the block annotation's length plus `overhead = 7 + 2`), `Storage/ImmutableDB/Impl/Iterator.hs:706-716` (`reconstructNestedCtxt p bytes (SizeInBytes blockSize)`), `Byron/Node/Serialisation.hs:206-214` (`CtxtByronBoundary size` / `CtxtByronRegular size`).

**Era:** byron

**Spec says:** nothing.

**Haskell does:** the VolatileDB keeps the nested context of the decoded header, whose size is `byronHeaderBlockSizeHint`: the Byron block's own annotation plus 9 bytes (a stored block is its annotation plus the 2-byte `[tag,` envelope, so the hint is the stored size plus 7). The ImmutableDB has no decoded header when it serves `GetNestedCtxt` and rebuilds the context from the first bytes and the stored block size from the secondary index. The same block therefore reports two different sizes, which only matter as a size hint for the header's `SizeInBytes`.

**Delta:** none: `CardanoVolatileCodec.get_nested_ctxt` returns the decoded header's hint (`CardanoDiskBlock.byron_size_hint`), and the ImmutableDB's `reconstruct_nested_ctxt` keeps the stored size, as Haskell does (checked for all 46 preprod Byron blocks in each database, `packages/vibe-cardano/tests/storage/{volatile_db/test_byron_blocks.py,immutable_db/test_byron_chunks.py}`). The ported ChainDB's codecs do the same since M7.7.9c: `HardForkVolatileCodec.get_nested_ctxt` is `unnest (getHeader blk)` with Byron's hint, and `HardForkImmutableCodec.reconstruct_nested_ctxt` keeps the stored size, which `decode_disk_dep` then carries as the header's hint (`immutable_db/test_byron_hard_fork_codec.py`).

**Implications:** a reader must not expect the two databases to agree on a Byron block's nested-context size; the Shelley-based eras carry no size and agree.

**Status:** matches Haskell; documented here.

**Discovered during:** M7.2.13b (VNODE-690), Byron chunk validation

---

## Storage — VolatileDB `ValidateAll`: two cases where the check differs from Haskell's

**Spec reference:** none. Haskell: `nodeCheckIntegrity` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Node/InitStorage.hs:32-41`; Shelley `vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Node/Common.hs:113-114`, `.../Shelley/Ledger/Integrity.hs:15-22`; Byron `.../src/byron/Ouroboros/Consensus/Byron/Node.hs:333`, `.../Byron/Ledger/Integrity.hs:63-67`), passed to both block stores by `openChainDB` (`vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs:869-879`); `parseBlockFile` (`.../Storage/VolatileDB/Impl/Parser.hs:68-107`), `withStreamIncrementalOffsets` (`.../Util/CBOR.hs:245-308`), `alignedValidFlags` (`vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:233, 248-251, 284-291`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** `decodeDisk` decodes the whole era block, transactions included, before `parseBlockFile` sees it. A block it cannot decode stops the parse as `BlockReadErr (ReadFailed err)` at the block's offset under either policy; under `ValidateAll` a decoded block whose `verifyBlockIntegrity` is false stops it as `BlockCorruptedErr hash` at its offset. An Alonzo-family body whose IsValid indices are in range but not strictly ascending makes `runAnnotator` call `Seq.replicate` with a negative count, so `decodeDisk` throws `ErrorCall` out of the open under either policy. Byron blocks are checked with Byron's `verifyBlockIntegrity`, Dijkstra blocks with Shelley's.

**Delta:** the node opens the VolatileDB with `ValidateAll` after an unclean shutdown (through `open_chain_db`'s `maybe_validate_all` since M7.6.9d, `node/run.py` `_open_volatile_db` from M7.2.7b and m7.2.6b; `volatile_db/test_fixture.py::test_maybe_validate_all_picks_the_volatile_validation_policy`: the Haskell-written `blocks-6.dat` keeps all 774 blocks after a clean stop, and after an unclean one a flipped KES-signature byte truncates the file at that block with `BlockCorruptedErr`). Since M7.6.9d the VolatileDB decodes with the HFC codec (`HardForkVolatileCodec`), whose `decode_disk` decodes the whole era block as Haskell's `decodeDisk` does, and the check is `node_check_integrity` of that `HardForkBlock` (`consensus/hardfork/combinator/init_storage.py`). The legacy adapter `cardano_check_integrity` (`storage/volatile_db/cardano_codec.py`) is kept for the legacy-storage tools only; it decodes into the same block and gives the same verdicts. Until M7.6.9d the check ran on the disk-block adapter's block (`storage/cardano_disk.py`, M7.1.7), which since VNODE-763 (PR #291) decodes every Shelley-based block in full with Haskell's decoder (`decode_disk_block_strict`, every era's transaction part decoders registered: Conway by M7.1.12b, Shelley to Babbage by m7.1.15a) before it locates the header, under every policy. Byron blocks and EBBs (disk tags 0 and 1) are checked with Byron's `verify_block_integrity` (`consensus.byron.integrity`, M7.3.8d) and the Byron `BlockConfig` of the node's genesis since M7.2.7b, as Haskell checks them: `storage/immutable_db/test_byron_node_integrity.py` opens four VolatileDBs of preprod Byron blocks (the genesis EBB first; a bumped signature byte; a bumped protocol magic) as cardano-node 11.2.4 opened them and leaves its files, its `Truncate (BlockCorruptedErr hash)` at the same offset and the blocks up to its selected tip. One difference remains (the former Byron difference, a Byron block raising `ByronBlockNotSupported`, is gone):

1. ~~A block the era decoder rejects (`DecoderError`) answers `False`, so under `ValidateAll` the trace says `BlockCorruptedErr hash` where Haskell says `BlockReadErr`; under `NoValidation` the adapter keeps such a block, and a block with IsValid indices out of order.~~ Done in M7.6.9d: the HFC codec's decode fails first, so the file is cut at the block's offset with Haskell's `BlockReadErr (ReadFailed ...)` under either policy, and IsValid indices out of order raise `AlignedValidFlagsError` out of the open under either policy, as Haskell's open throws (`volatile_db/test_integrity.py`).
2. A Dijkstra block (tag 8) raises `UnsupportedEra` out of the open under either policy (upgrade track).

**Implications:** for the Byron and Shelley-based eras the files, the kept blocks and the index after an unclean stop are Haskell's; since M7.6.9d the trace constructors are too. Difference 2 fails closed: a block that was not checked is never kept as checked. It stops the node only if an unclean stop leaves Dijkstra blocks in the VolatileDB. The check costs about 0.6 ms per block (774-block preview fixture, `packages/vibe-cardano/tests/storage/volatile_db/test_integrity.py::test_measure_validate_all`), so a full VolatileDB of 2,160 blocks adds about 1.3 s to a start after an unclean stop; Haskell does the same work on this path.

**Status:** difference 1 closed: its `DecoderError` half by VNODE-763 (PR #291, the M7.1.7 Held-off row) in the disk-block codec, the rest by M7.6.9d (the boot's HFC codec); difference 2 is retained until the upgrade track (Dijkstra); the Byron difference was closed by M7.2.7b (wave S2b, VNODE-480, with M7.3.8d, VNODE-747). The former entry "VolatileDB `ValidateAll` fails closed until the block integrity check lands" is resolved by m7.2.6b.

**Discovered during:** M7.2.5 (VNODE-464), VolatileDB port; revised in m7.2.6b (VNODE-698)

---

## Storage — the Byron integrity check fails closed

**Spec reference:** none (storage is an implementation concern). Haskell: Byron `nodeCheckIntegrity = verifyBlockIntegrity . getByronBlockConfig` (`vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Node.hs:333`; `.../Byron/Ledger/Integrity.hs:22-68`), its config `ByronStorageConfig (mkByronConfig compactedGenesisConfig ...)` (`.../Byron/Node.hs:236, 255-257`; `.../Byron/Ledger/Config.hs:59-66, 87-88`), reached through the HFC dispatch (`.../HardFork/Combinator/Node/InitStorage.hs:31-41`) from `checkEntries` (`.../Storage/ImmutableDB/Impl/Parser.hs:118-157`) and `parseBlockFile` (`.../Storage/VolatileDB/Impl/Parser.hs:96-107`).
**Era:** Byron
**Spec says:** nothing.
**Haskell does:** a Byron block or EBB whose secondary entry is missing or has another CRC, or any Byron block of the VolatileDB under `ValidateAll`, is checked with `verifyBlockIntegrity`: a main block's block signature (the delegate key over the signed header fields, tagged with the genesis protocol magic), its header's protocol magic against the genesis's, and its body against the header's proof; an EBB has nothing to check and always passes. A block that passes is kept (its secondary entry rewritten); one that fails truncates the chunk (`ChunkErrCorrupt`) or the file (`BlockCorruptedErr`) at the block.
**Delta:** none since M7.2.7b (wave S2b). Since M7.6.9d `cardano_storage_config` (`node/chain_db_open.py`) builds the Byron `BlockConfig` once from the Byron genesis (`gdProtocolMagicId` and `kEpochSlots` = `10 k`, `consensus.byron.integrity.byron_block_config`; until then `node/run.py` `node_byron_block_config`), and `open_chain_db` passes the one `node_check_integrity` (`consensus/hardfork/combinator/init_storage.py`) to both stores; for a Byron `HardForkBlock` it answers `consensus.byron.integrity.verify_block_integrity` (M7.3.8d, VNODE-747). The oracle is cardano-node 11.2.4 itself: `capture_byron_node_integrity.py` (`packages/vibe-cardano/tests/storage/immutable_db/`) had it open 14 preprod Byron databases after an unclean stop (`ValidateAllChunks` and `ValidateAll`, the real check; db-analyser cannot decide these, it opens with `const True`) and froze its trace, tips and files (`tests/fixtures/haskell-db/preprod/node-integrity.json`). `test_byron_node_integrity.py` opens the same databases through the node's openers and gets the same files byte for byte, the same ImmutableDB tip, the same VolatileDB blocks and the same validation events on all 14: every `.secondary` removed (all 46 blocks checked and kept, the indexes rebuilt byte-equal); a changed CRC on the EBB, a main block and the last block (kept, index rewritten); a bumped block-signature byte in chunks 0 and 2 and a bumped protocol magic (`ChunkErrCorrupt` there, later chunks removed); a bumped body byte, the header intact (`ChunkErrCorrupt` there: `blockMatchesHeader` fails on the update proof); a corrupted EBB (kept, then `ChunkErrHashMismatch` at the next block); and four VolatileDBs (all kept; a bumped signature or magic truncates the file at that block). Four planted mutants of the wiring (always `True`, always `False`, the wrong protocol magic, an EBB that fails) each fail between 5 and 13 of those comparisons. History: from M7.2.7b's first merge until wave S2b the check raised `ByronBlockNotSupported` for a Byron block, so such an open stopped before it truncated anything (decided by Elder, 2026-12-26, as an interim).
**Implications:** none: after an unclean stop a damaged or missing Byron secondary index, or a Byron block in the VolatileDB, is repaired as Haskell repairs it. A storage config built without a Byron genesis (tests, tools for Shelley-only stores) raises `NoByronStorageConfig` on a Byron block; the node always has the genesis.
**Status:** closed at M7.2.7b (wave S2b, VNODE-480; the library is M7.3.8d, VNODE-747).
**Discovered during:** M7.2.7b (VNODE-480), ImmutableDB cutover onto main

---

## Storage — ChainDB `Paths`: a memoised lazy reverse path, explicit lookups and EBB test, loops instead of recursion

**Spec reference:** none. Haskell: `vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:8-482` (`LookupBlockInfo`, `maximalCandidates`, `extendWithSuccessors`, `Path`, `computePath`, `ReversePath`, `computeReversePath`, `isReachable`), `vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:52-218`; `instance HasHeader (HeaderFields b)` (`vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Block.hs:140-141`); `OneEraHash` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/AcrossEras.hs:436-437`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** `ReversePath` is a snoc list with a lazy spine, so a walk looks up only the predecessors it reaches. `isReachable` gets `headerToIsEBB` from the `GetHeader blk` class; `filterByPredecessor` and `getBlockInfo` are passed as functions over one `STM` snapshot of the VolatileDB. The functions recurse; a broken precondition or invariant calls `error`. `rollbackExceedsSuffix` takes a `PerasWeightSnapshot`. Successors come out of a `Set` in `Ord` order, and for Cardano the hash is `OneEraHash`, a `ShortByteString` ordered byte by byte.

**Delta:** `ReversePathSnoc.prefix` performs the predecessor lookup on first access and keeps the result, so the walk forces the same lookups as Haskell's lazy spine. `StoppedAt` keeps the oldest block's number and `IsEBB` and computes `block_no` (`prevBlockNo`) when it is read, so, as with Haskell's lazy field, `computePath` and `isReachable` against a genesis anchor never trip `prevBlockNo`'s precondition. `is_reachable` takes `header_to_is_ebb` as a keyword argument; `succs_of` and `lookup_block_info` are plain callables (the VolatileDB's `filter_by_predecessor()` and `get_block_info()` snapshots). The recursions are loops, so a path of k = 2160 blocks or more needs no Python recursion. `error` raises `ValueError` for a violated argument precondition (`diff`, `truncate`) and `RuntimeError` for a broken internal invariant (`extend_with_successors`'s missing successor, `prevBlockNo`), with Haskell's message text; `truncate` appends the point's Python `repr` where Haskell appends `show pt`. `Path` lists are tuples. The `PerasWeightSnapshot` parameter is left out: it is empty in 11.2.4, so a fragment's weight is its length. `HeaderFields` gains the `get_header_fields` method of its Haskell `HasHeader` instance, so fragments of `HeaderFields` work. Successors are visited in `sorted` order of their `bytes` hashes, which is `ShortByteString`'s order.

**Implications:** none observable: the same candidates in the same order, the same diffs and the same paths. Checked against Haskell itself: `tests/conformance/storage/test_chaindb_paths_replay.py` replays all 950 cases of the m7.0.10b vectors (`tests/conformance/vectors/storage/chaindb-paths/`). Haskell's `ReachableSetup` generator and the exporter's generators built from Haskell's storage-test helpers (`genChainHelper`, `generateChain`, `generateFork`) made the cases, and ouroboros-consensus 5.5.0.0's `Impl/Paths.hs` computed every answer: 300 `isReachable` cases from the `ReachableSetup` generator of `prop_isReachable`, 150 `isReachable` cases on the inputs that generator never makes (blocks missing from the VolatileDB, forks below the chain's anchor or from genesis), 300 `computePath` cases and 200 `maximalCandidates` cases. vibe gives Haskell's answer on every case. The hashes there are `TestHeaderHash` `Int`s compared as Python `int`s, so the successor order checked is `Ord Int`; the `bytes` order of real hashes is the `ShortByteString` argument above. The self-modelled tests remain: the port of `prop_isReachable` and the ChainDB reference model's `chains` and `getFragmentBetween` (`packages/vibe-cardano/tests/storage/chain_db/`), which also cover `extend_with_successors`, which the vectors do not.

**Status:** kept, documented here.

**Discovered during:** M7.6.2 (VNODE-520), fragment diff and paths

---

## Storage — ChainDB iterators: one shared `IteratorEnv` with a lock instead of `StrictTVar`s, and no `ResourceRegistry`

**Spec reference:** none. Haskell: `vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Iterator.hs:192-839` (`stream`, `IteratorEnv`, `fromChainDbEnv`, `newIterator`, `computePathVolatileDB`, `implIteratorClose`, `IteratorState`, `implIteratorNext`, `closeAllIterators`), `.../ChainDB/Impl/Types.hs:436-447, 1090-1122` (`IteratorKey`, `TraceIteratorEvent`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** `IteratorEnv` is a record of the two DBs, two `StrictTVar`s shared with the `ChainDbEnv` (`cdbIterators`, the closers of the open iterators by `IteratorKey`; `cdbNextIteratorKey`) and a tracer; `fromChainDbEnv` builds a new record around the same `TVar`s on every call, and `getItEnv` is a continuation that throws `ClosedDBError` once the ChainDB is closed. Each iterator keeps its `IteratorState` in a `StrictTVar`. `ImmutableDB.stream` takes the caller's `ResourceRegistry`, which closes the iterator's handles if the caller dies. `newIterator` runs in `ExceptT (UnknownRange blk)`; the `InImmutableDBEnd` constructor holding an upper bound is called `StreamTo`, like the bound's type.

**Delta:** `vibe.cardano.storage.chain_db.iterator_impl.IteratorEnv` holds the map and the next key itself and carries a `threading.Lock` for the `atomically` sections over them, so plan module 6.7 builds one environment when the ChainDB opens and shares it instead of rebuilding it; `get_it_env` is a function that returns it (or raises). An iterator's state is an attribute holding an immutable state value, written whole. The `registry` argument is accepted and unused, because the M7.2 ImmutableDB `stream` takes none (its iterators release their handle when closed, exhausted or garbage-collected; see the entry "API shape of the Python storage contracts"). `UnknownRange` is a returned value (`MissingBlock | ForkTooOld`), not an `ExceptT` error. `close_all_iterators` takes the `IteratorEnv`, not the `ChainDbEnv`. The `StreamTo` end constructor is `StreamToBound`. The ImmutableDB and VolatileDB calls are synchronous, so `iterator_next` reads in the coroutine that calls it. The implementation is `chain_db/iterator_impl.py`, not `chain_db/impl/`, so it never clashes with 6.7's `chain_db/impl.py`.

**Implications:** none observable in what a stream yields: the same plan for each range, the same `UnknownRange`, the same switches between the DBs and the same trace events, checked on Haskell's eight iterator unit cases over the real DBs and on Haskell-written preview blocks (`packages/vibe-cardano/tests/storage/chain_db/test_iterator.py`). As in Haskell, a `next` racing a `close` of the same iterator is not serialised. A coroutine that reads a block blocks its event loop for the read; whether 6.7 moves reads to a thread is its call. The copy and garbage-collection branches (`InImmutableDBRetry`, `IteratorBlockGCed`) have no Haskell unit case; since M7.6.5c they are checked against Haskell's own ChainDB q-s-m model: `tests/conformance/storage/test_chaindb_iterator_traces.py` replays 386 cases of the pass-3 traces (image `vibe-node/chaindb-sm-traces:11.2.4-m765b`; the new `iterators` batch is drawn from the same image with different generator arguments) over the real DBs, and every one of 645 `Stream`, 71 `IteratorNext`, 302 `IteratorNextGCed` and 20 `IteratorClose` answers equals Haskell's under Haskell's own `postcondition` comparison, block bytes included. No difference from Haskell was found, so `iterator_impl.py` is unchanged. The replay takes the plan through the ImmutableDB, the VolatileDB and both, a VolatileDB miss retried from the ImmutableDB 20 times (18 copied blocks found), and one switch back to the VolatileDB after a mismatch. Two branches stay code-checked only. Where vibe answers `IteratorBlockGCed`, the model answered it too, and Haskell's `Eq (IteratorResultGCed blk)` (StateMachine.hs:640-656) accepts any real answer there (the model forgets a dead-fork block at once, the real VolatileDB deletes whole files), so those answers are compared only loosely. And `nextInImmutableDBRetry` reaching the ImmutableDB tip with points left (Iterator.hs:766-778) occurs in no trace (600,000 generated cases searched). Their unit tests in `test_iterator.py` remain.

**Status:** kept, documented here. Haskell's real ChainDB answers for the loosely compared `IteratorBlockGCed` cases are not in the traces (the exporter records the model's); recording them needs a new exporter image.

**Discovered during:** M7.6.5a (VNODE-652), ChainDB iterator port; checked against the ChainDB model traces in M7.6.5c (VNODE-676)

---

## Storage — ChainDB followers: one shared `FollowerEnv` with a lock instead of `StrictTVar`s, no `ResourceRegistry`, and Peras-free model traces

**Spec reference:** none. Haskell: `vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Follower.hs:58-576` (`getFollower`, `newFollower`, `makeNewFollower`, `close`, `closeFollowerState`, `instructionHelper`, `rollForwardImmutableDB`, `instructionSTM`, `forward`, `switchFork`, `closeAllFollowers`), `.../ChainDB/Impl/Types.hs:465-537, 1051-1073` (`FollowerKey`, `FollowerHandle`, `FollowerState`, `FollowerRollState`, `TraceFollowerEvent`), `.../ChainDB/Impl/Query.hs:555-626` (`getAnyKnownBlockComponent`, `getAnyBlockComponent`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** a follower's state is a `StrictTVar (FollowerState m blk b)`; `cdbChain`, `cdbTentativeHeader`, `cdbFollowers` and `cdbNextFollowerKey` are `StrictTVar`s of the `ChainDbEnv`, read and written in `atomically` blocks. `followerInstructionBlocking` is `blockUntilJust` (an STM `retry` until `cdbChain` or the tentative header changes). `ImmutableDB.streamAfterKnownPoint` and `streamAfterPoint` take the caller's `ResourceRegistry`. `fhSwitchFork` runs inside `switchTo`'s transaction. Haskell's own ChainDB q-s-m test (`Test.Ouroboros.Storage.ChainDB.StateMachine`) generates Peras commands (`AddPerasCert`, `AddPerasVote`) and can run with LoE enabled.

**Delta:** `vibe.cardano.storage.chain_db.follower_impl.FollowerEnv` holds `cdbChain` (only `icWithoutTime`: followers never read the fragment with times), the tentative header, the follower map, the next key, the two DBs, the tracer and `unnest` (`unnest` followed by `encodeDiskDep`) itself, with a re-entrant `threading.RLock` for the `atomically` sections; plan module 6.7 builds one when the ChainDB opens. A follower's state is an attribute holding an immutable state value, written whole. `follower_instruction_blocking` registers an `asyncio.Event` under the lock and waits; `FollowerEnv.write_chain` and `write_tentative_header`, the only writers of what it reads, set the events (through `call_soon_threadsafe`). The `registry` argument is accepted and unused, as for the iterators (the M7.2 ImmutableDB `stream` takes none). `switchTo`'s follower update is `notify_switch_fork(env, old_suffix)`, called under the same lock as `write_chain`. Haskell's `error "follower streamed beyond tip of the ImmutableDB"` is `RuntimeError` with that text. `getAnyBlockComponent` is ported next to the followers (6.7 can move it to its `Query` module). The pass-3 model traces that check the port run Haskell's generator with LoE disabled and with the Peras commands removed by `suchThat` (block bodies can still carry a mock Peras certificate), because 11.2.4 runs neither.

**Implications:** none observable in what a follower answers. Checked against Haskell: Haskell's follower unit cases (`followerInstructionOnEmptyChain`, `followerSwitchesToNewChain`, issue 4183; every tie-break outcome) and issue 3999 over the real DBs (`packages/vibe-cardano/tests/storage/chain_db/test_follower.py`, which also reaches every branch of `follower_impl.py`), and 718 cases of Haskell's ChainDB q-s-m model whose every follower answer, components and raw header bytes included, vibe gives (`tests/conformance/storage/test_chaindb_follower_traces.py`, vectors in `tests/conformance/vectors/storage/chaindb-sm/`, image `vibe-node/chaindb-sm-traces:11.2.4-m765b`). The traces do not cover Peras weight in chain selection or LoE; both are off in 11.2.4 and need new traces when Peras ships. As in Haskell, a follower used from two threads at once is not serialised beyond the lock's sections.

**Status:** kept, documented here.

**Discovered during:** M7.6.5b (VNODE-667), ChainDB follower port

## Storage — the ported ChainDB background tasks take explicit effects, codecs and a lock-based `cdbChain`

**Spec reference:** none. Haskell: `Ouroboros.Consensus.Storage.ChainDB.Impl.Types.ChainDbEnv` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:295-389`), `.Background` (`.../Impl/Background.hs:96-143`, `:161-319`, `:453-662`), `.Args.completeChainDbArgs` (`.../Impl/Args.hs:177-247`), `Peras.Weight.takeVolatileSuffix` (`.../Ouroboros/Consensus/Peras/Weight.hs:361-377`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** the ChainDB's state is a record of `StrictTVar`s updated in `atomically` blocks, its runners are polymorphic in `IOLike m` (so the GC schedule's test runs the real code in io-sim), `Time`/`DiffTime` are picoseconds, `completeChainDbArgs` takes the codecs and the LedgerDB configuration from the `TopLevelConfig`, `launchBgTasks` starts five threads, and `getCurrentChain` takes the volatile suffix by Peras weight.
**Delta:** in M7.6.7a and M7.6.7b (`storage/chain_db/types.py`, `background.py`, `args.py`, `query.py`): `cdbChain` is a `ChainVar` (`chain_sel_types.py`): a published `InternalChain` read without a lock and written under the followers' re-entrant lock, with the follower map; `cdbInvalid`, `cdbTentativeState`, `cdbChainSelStarvation` and `cdbKillBgThreads` are `Var`s; the copy runner's `check` is an STM `retry` on the `cdbChain` `TVar` (`ChainVar.wait`, since M7.7.12f) and `waitForImmutableBlock`'s `retry` a wait on the followers' waiters, re-checked every second (`wait_async`, for a coroutine); the GC queue and the LedgerDB trigger are `vibe.core.stm` `TVar`s. `getCurrentChain` takes no lock, since it is the LedgerDB's volatile-suffix criterion and runs inside the LedgerDB's publish lock. The GC schedule takes its three effects as an `IOLike` value (`REAL_IO`: the monotonic clock in picoseconds and a sleep in 0.1 s slices, so a cancel lands; the tests pass a simulated clock). `complete_chain_db_args` takes the ImmutableDB and VolatileDB codec objects and the `LedgerDbCfg` as arguments (vibe's databases take codecs, and `configLedgerDb` waits for the `TopLevelConfig` contract). `launch_bg_tasks` starts Haskell's five threads under Haskell's labels and order (`ChainDB.addBlockRunner`, `ChainDB.ledgerDbTaskWatcher`, `ChainDB.gcBlocksAndPerasScheduleRunner`, `ChainDB.copyToImmutableDBRunner`, and since M7.6.7c `ChainDB.snapshotRunner`, which takes the same `IOLike` for its `threadDelay`). The LedgerDB task watcher starts with `wInitial = Nothing`, as Haskell's (Background.hs:334): since M7.8.16e the registry's first read waits without bound (`max_retries=BLOCKING`), so the fingerprint no slot equals that stood in for `Nothing` is gone. `getCurrentChain` is `anchorNewest k`: the Peras branch is never taken, as 11.2.4 adds no certificate. `garbageCollectPeras` is absent. `copyToImmutableDB`'s `assert` on the tip slot (`Control.Exception.assert`, `Background.hs:195`) is not checked: GHC drops it under `-O`, so the release build does not check it either, and `appendBlock` refuses a block not newer than the tip anyway.
**Implications:** the observable behaviour (what is copied, when a GC runs and for which slot, every query answer) is Haskell's; the GC times and slots are checked to the picosecond against Haskell's real schedule in io-sim. `cdbChain` and the GC queue are updated in separate critical sections, as in Haskell (two `atomically` blocks).
**Status:** permanent (structure).
**Discovered during:** M7.6.7a (VNODE-702), ChainDB background and queries; updated in M7.6.7b and M7.6.7c (VNODE-558)

## Storage — the opened ChainDB takes `unnest` explicitly, tracks only the LedgerDB while opening, and has no Peras fields

**Spec reference:** none. Haskell: `openDBInternal` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl.hs:141-390`), `mkLedgerDbGetVolatileSuffix` (`.../Impl.hs:392-422`), `closeDB` (`.../Impl.hs:430-466`), `waitForImmutableBlock` (`.../Impl/Query.hs:502-534`), `triggerChainSelectionAsync` (`.../Impl/ChainSel.hs:334-340`), `Electric`, `newFuse` and `withFuse` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Util.hs:456-509`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** `openDBInternal` runs in `runWithTempRegistry`, which tracks the LedgerDB's backend handle until the ChainDB is allocated in `cdbsRegistry`; the followers encode headers with `configCodec`'s `unnest`; the record has the Peras fields (`addPerasCertAsync`, `getPerasWeightSnapshot`, ...) and `chainSelAsync` (`ChainSelReprocessLoEBlocks`, for the Limit on Eagerness); `waitForImmutableBlock` `retry`s on the ImmutableDB's STM tip; `withFuse` comes with an `Electric` wrapper.
**Delta:** `storage/chain_db/impl.py` `open_db_internal` takes `unnest` as an argument next to `ChainDbArgs` (the codec config is not part of vibe's `TopLevelConfig` yet); a failure after the LedgerDB opened closes it (the one resource the temporary registry holds), and the ChainDB is then allocated in `cdbsRegistry`, as in Haskell. `initialChainSelection` is a coroutine only because a punishment may be enacted; it has none and is run to completion in the opening thread. The record has no Peras fields (11.2.4 runs no Peras, plan §7.2). Its `chain_sel_async` is Haskell's `triggerChainSelectionAsync` since M7.6.10 (VNODE-789), which ported the LoE; nothing in the node calls it until M7.3.19d. `wait_for_immutable_block` waits on `cdbChain` (every copy writes it) and re-checks every second, since the ImmutableDB has no STM tip. `consensus/util/fuse.py` ports `Fuse`, `newFuse` and `withFuse`, not `Electric`, which nothing in the ChainDB uses. `Internal.int_try_take_snapshot` is Haskell's since M7.6.7c (the LedgerDB's `tryTakeSnapshot`, then `tryServeSnapshotRequestNow`).
**Implications:** none on what is opened, selected, copied or traced (the open trace order is Haskell's, and the q-s-m traces are replayed through the records). A caller that needs Peras finds it missing, as plan §7.2 intends.
**Status:** kept (Peras by plan §7.2; the LoE part closed by M7.6.10).
**Discovered during:** M7.6.7b (VNODE-558), ChainDB open; updated in M7.6.7c and M7.6.10 (VNODE-789)

## Storage — LedgerDB: the V2 snapshot policy, `tryTakeSnapshot` and the request queue are not ported yet (closed by M7.6.4d and M7.6.7c)

**Spec reference:** none (the consensus report's "Disk policy" section describes when to snapshot, not the V2 queue). Haskell: `Ouroboros.Consensus.Storage.LedgerDB.Snapshots` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:535-1000`: `SnapshotPolicy`, `defaultSnapshotPolicy`, `SnapshotRequestQueue`, `ConfiguredSnapshotPolicy`, `SnapshotRequestDelayed`, `SnapshotRequestCompleted`) and `.V2.implTryTakeSnapshot` (`.../LedgerDB/V2.hs:365-441`), at 88ae3dbc (cardano-node 11.2.4).
**Era:** all
**Spec says:** a snapshot is taken periodically and the oldest are trimmed.
**Haskell does:** `mkLedgerDb` traces `ConfiguredSnapshotPolicy` and makes a delayed snapshot request queue; `tryTakeSnapshot` (called by the ChainDB after each copy to the ImmutableDB) enqueues a request when the policy says so, and a background thread serves it, writes the snapshot and trims the old temporary ones.
**Delta:** none in the library. M7.6.4b ported `initialize`, the `SnapshotManager` and the test internals; M7.6.4d the policy, `ConfiguredSnapshotPolicy`, `try_take_snapshot` and the queue; M7.6.7c the ChainDB's `snapshotRunner` that serves the queue (`chain_db/background.py`), so the watcher -> queue -> runner path writes the snapshots of Haskell's `LedgerSnapshots` model over the devnet chain (`tests/node/test_chain_db_open.py`).
**Implications:** the node keeps its legacy snapshot loop until the 6.9d cutover. No block, transaction or tip verdict depends on when a snapshot is taken; the cadence and the trim against an 11.2.4 node's `ledger/` directory stay a devnet check after 6.9.
**Status:** closed in library form (M7.6.4d, M7.6.7c); live at 6.9d.
**Discovered during:** M7.6.4b, LedgerDB initialize and replay

## Storage — LedgerDB: a CBOR-encoded `TxOut` in a snapshot's `tables` file (closed by M7.1.8)

**Spec reference:** none. Haskell: `decodeTablesWithHint` of `SerializeTablesWithHint LedgerState (HardForkBlock (CardanoEras c))` (`vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Ledger.hs:213-255`, the value decoder `decShareCBOR certInterns` at :244-255) and `DecShareCBOR (BabbageTxOut era)` (`vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs:531-541`), at 88ae3dbc / 8af7a3a9.
**Era:** Shelley to Conway (every Shelley-based era's table)
**Spec says:** nothing.
**Haskell does:** each table value is read by `decShareCBOR`, which takes MemPack bytes (a CBOR byte string) or, for any other token, the era's CBOR `TxOut` (`decodeBabbageTxOut`); the pinned ledger oracle loads a snapshot whose first value is the CBOR `[address, coin]` with the same UTxO.
**Delta:** none since M7.1.8. M7.6.4c's `_dec_tx_out` (`consensus/shelley/snapshot_codec.py`) read MemPack only and raised `NotImplementedError` for the CBOR form; M7.1.8 made it `ledger_state_codec.dec_share_tx_out`, the same decoder as inside `UTxOState`, so the CBOR form loads with the same UTxO.
**Implications:** cardano-node 11.2.4 writes MemPack only (`encodeMemPack`, Cardano/Ledger.hs:191-211), so no snapshot a node or Mithril produces has the CBOR form; only a hand-made one does. `test_cardano_codec.py::test_a_cbor_tx_out_in_the_tables_is_accepted_by_haskell` passes (finding CDB-16). A table value that is neither MemPack bytes nor a `TxOut` (damage L12: a non-list token, a list of 0, 1 or 4 items, a bad address or value, a map without key 1 or with key 7) is refused by `decodeBabbageTxOut`, so it is `ReadFailed`; vibe's decoder raises `DecoderError` for each, the only exception `read_incremental` maps to `ReadFailed`, and `initialize` deletes the temporary snapshot and uses the next one (API.hs:634-639; `test_cardano_codec.py::test_a_corrupted_table_value_is_read_failed`, `test_open_in_place.py::test_a_corrupted_table_value_deletes_the_snapshot_and_the_next_one_is_used`).
**Status:** closed by M7.1.8 (found when M7.6.4c merged onto a main that has M7.1.8).
**Discovered during:** M7.6.4c, the Cardano snapshot codec (ledger damage case L11)

## Storage — LedgerDB: the sqlite (store) backend restores a snapshot into the store on every open

**Spec reference:** none. Haskell: `Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.openStateRefFromSnapshot` and `snapshotManager` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:67-86`), with the in-memory instance (`.../V2/InMemory.hs:282-305`) and its `loadSnapshot` (`.../V2/InMemory.hs:227-275`); the streaming of an in-memory `tables` file into an on-disk table, `yieldInMemoryS` (`.../V2/InMemory.hs:349-413`) and `sinkLsmS` (`ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs:831-876`), at 88ae3dbc.
**Era:** all
**Spec says:** nothing.
**Haskell does:** every V2 backend restores a `StateRef` from a snapshot and has a `SnapshotManager`; the in-memory one reads the `tables` file into a fresh table. The LSM backend restores its own snapshot format; cardano-node's snapshot conversion streams an in-memory `tables` file into an LSM table entry by entry (`toTxInBytes`/`toTxOutBytes`, chunks of inserts).
**Delta:** M7.6.4e (`v2/sqlite_snapshot.py`) restores an in-memory (`utxohd-mem`) snapshot, the format 11.2.4 and Mithril write, into the node's single ledger store: `restore_snapshot_into_store` runs `loadSnapshot`'s checks in its order and answers with its `SnapshotFailure`s, inside one `StateStore.loading(body, fresh=True)` that decodes the `state` with the store (its large maps stream in), streams the `tables` file into the `utxo` table and writes the backend's `utxo_schema`, `rows:utxo` and the label; only a snapshot that passes every check, the CRC included (known only after the last row), replaces the store, and the `SqliteTableBackend` is opened after the swap. `sqlite_take_snapshot` writes a store version as an in-memory snapshot (`implTakeHandleSnapshot`'s bytes). There is no Haskell function that restores an in-memory snapshot into an on-disk table and opens it; the shape is `loadSnapshot` with `yieldInMemoryS` into `sinkLsmS`. Since M7.6.9d the store backend has its `Resources` (`v2/sqlite_handle.py`, `SqliteArgs`/`SqliteResources`, LSM.hs:664-742's shape): `open_state_ref_from_snapshot` is `restore_snapshot_into_store` with its `SnapshotFailure` returned unchanged, then a `SqliteHandle` on the restored version; `create_and_populate_state_ref_from_genesis` empties the store with a fresh load and writes the genesis UTxO; `snapshot_manager` is the in-memory manager with the tables written from the handle (`sqlite_take_handle_snapshot` over the handle's layers merged with its version); `compact_to` folds the LedgerSeq anchor's layers with `try_commit`; `release_resources` closes the backend's readers and the store. Three differences from Haskell's LSM backend remain, by design: (1) **every open restores**: the store's own label is never trusted on open, so each start is a full O(UTxO) restore from the newest usable snapshot (or genesis), where LSM opens its own session snapshot; the store is a cache of the LedgerDB's oldest state, not a recovery point; (2) **snapshots stay in the in-memory format** (`utxohd-mem`, `<slot>/tables`), where LSM saves its table into the session directory (LSM.hs:381-500), so either node restores the other's snapshots; (3) **the fold commits the UTxO and the label only**: the anchor's account maps, delegator sets and groups are not flushed (`state_parts` is `_no_parts`), so #200's map anchors stay at the restored snapshot and the states' map diffs grow in memory until VNODE-597 puts them in the same commit. The selection is `NodeConfig.ledger_db_backend` (`"in-memory"`, the default, or `"sqlite"`); no configuration-file key sets it, and `Backend: V2LSM` is still refused at start-up. `MirrorResources` (`testing/store_mirror.py`) keeps the in-memory snapshot methods (a restore through it does not seed its mirror store); it is the LedgerDB tests' check of the fold, not a node backend.
The two restores decode the Conway gov state the same way since M7.4.3b, in place on the file's decoder as Haskell's `decShareCBOR` of `UTxOState` does (Shelley `LedgerState/Types.hs:268-284`; `ConwayGovState`, Governance.hs:341-358): `load_snapshot` decodes it into a typed `ConwayGovState` (`decode_conway_gov_state`), and with a store the Cardano codec decodes every field with the same typed decoders and streams its pulser's `psDRepState` into the store (`dec_gov_state_into_store`, `ledger/state_store/snapshots.py`), keeping the other fields as their bytes. Before M7.4.3b `load_snapshot` kept the gov state as one undecoded term, and the store path read the fields around `psDRepState` as bare terms.
**Implications:** the restored table equals the in-memory restore's for the ten db-analyser 11.2.4 snapshots, written back byte for byte, and every damage case outside the Conway gov state answers as `load_snapshot` with the store untouched (`test_sqlite_restore.py`). Inside the gov state the two restores now answer the same, and as Haskell does: every set tag there (the three `drepDelegs` sets of `psDRepState` at file offsets 5466, 5544 and 5622 of the 1349 snapshot, and the `RatifyState`'s `rsExpired` set at 9424) tagged 259 instead of 258 (well-formed CBOR) is `ReadSnapshotFailed` from both restores, with Haskell's `allowTag 258` text and the file offset just past the tag (the `allowTag` source fails after `decodeTagMaybe` has consumed the 3-byte tag, and 11.2.4 does so: the pinned e7 ledger oracle's `load_snapshot` refuses all 52 set-tag mutants of two committed snapshots at the tag offset + 3 with this text, `vectors/ledger/set-tag-mutants`; `DeserialiseFailure 5547 "Expecteg tag 258 but got tag 259"` for 5544; cardano-ledger-binary `Decoding/Decoder.hs:1338-1345`, `RecD RatifyState` Governance/Internal.hs:686-687), the store untouched (`test_a_bad_set_tag_in_the_gov_state_fails_both_restores`). Until M7.4.3b `load_snapshot` loaded all four (the strict-xfail divergence EPOCH-10 in `chaindb.toml`, now deleted) and the store restore loaded the `rsExpired` one (unregistered, found by the M7.4.3 survey). A seeded byte-flip fuzz of the 1349 snapshot's gov state (1500 flips over bytes 1648-9429, 579 refused) gives the same answer, the same text and the same offset from both decodes in every case; before M7.4.3b a fuzz of the same size found 20 offset or text differences. `initialize` treats every `ReadSnapshotFailed` alike (it deletes the snapshot if temporary and tries the next, API.hs:634-639). A pre-Conway gov state (Shelley to Babbage) is still kept as one undecoded term by both restores (held to the pre-Conway `ShelleyGovState` hook, [M7 milestones](../../development/milestones.md#s0s4)); the live node and the devnet are Conway-only. The store restore never builds the UTxO `dict` (memory criterion 6); both paths still hold the `tables` file's bytes once while decoding, because cbor2's `CBORTokenReader` copies a mapped input. Through `SqliteArgs` over the 11.2.4 devnet chain, `initialize` picks the same snapshot as the in-memory backend, reaches db-analyser's header state at 1812 byte for byte (from the 1812 snapshot, and replaying from 1293), answers `GetUTxOWhole` with the same digest, skips and deletes a damaged temporary snapshot as the in-memory backend does, and a snapshot taken from a restored handle is db-analyser's `state` and `tables` byte for byte (`tests/storage/ledger_db_v2/test_sqlite_handle.py`); the whole node boots on it, serves a local chain-sync client and stops cleanly (`tests/node/test_node_boot.py`).
**Status:** closed for the restore, the write and the `Resources` wiring (M7.6.4e, M7.6.9d). Open by design: the full restore on every open, the in-memory snapshot format, the account maps outside the fold (VNODE-597). The sqlite backend becomes the preview boot's default at m7.int.c2.
**Discovered during:** M7.6.4b, LedgerDB initialize and replay; wired by M7.6.9d (VNODE-566)

## Storage — LedgerDB: the sqlite backend's maintenance loop is a ChainDB background thread, found by name

**Spec reference:** none (storage is an implementation concern). Haskell, ouroboros-consensus at 88ae3dbc: `launchBgTasks` forks `ChainDB.ledgerDbTaskWatcher` in `cdbRegistry` (`Storage/ChainDB/Impl/Background.hs:107-115`), whose notification calls `tryTakeSnapshot` and `garbageCollect` (:337-342); `implGarbageCollect` prunes the `LedgerSeq` under the open-handles lock and closes the pruned handles after it (`Storage/LedgerDB/V2.hs:348-355`); `closeDB` runs `cdbKillBgThreads` before it closes the LedgerDB (`Storage/ChainDB/Impl.hs:430-466`). The `LedgerDB` record (`Storage/LedgerDB/API.hs:290-353`) and the `Backend` class (`Storage/LedgerDB/V2/Backend.hs:36-86`) have no background job of their own.
**Era:** all
**Spec says:** nothing.
**Haskell does:** the in-memory and LSM backends need no background work of their own; releasing the pruned handles frees their memory, and the LedgerDB's only background work runs in the ChainDB's `ledgerDbTaskWatcher`.
**Delta:** the sqlite store (`ledger/state_store/store.py`) has work Haskell's backends do not: folding the WAL into the database and deleting the rows of retired stake-snapshot table groups (`reap_step`). M7.4.4d (VNODE-780) runs it off the commit as `StateStore.run_maintenance`, a linked thread of `cdbRegistry` with `ledgerDbTaskWatcher`'s lifecycle. `Resources.maintenance()` (`storage/ledger_db/v2/backend.py`; the sqlite backend returns `run_maintenance`, in memory `None`) is passed on by the V2 LedgerDB's `backend_maintenance()`. `launch_bg_tasks` forks it as `LedgerDB.storeMaintenance` right after the watcher, and `cdbKillBgThreads` cancels it right after the watcher, so `closeDB` ends the loop before `release_resources` closes the store. `backend_maintenance` is not a field of Haskell's `LedgerDB` record, so the contract type `ledger_db.api.LedgerDB` (held to Haskell's fields by `test_chain_db_ledger_db_contract.py`) leaves it out; `launch_bg_tasks` looks it up by name, and a LedgerDB without it (the fakes) has no job. A store with no loop attached reaps and folds in its own flush.
**Implications:** no observable difference: the thread stands in for work Haskell has no counterpart for, and its lifecycle is the watcher's (one more linked thread; a failure in it takes the node down as the watcher's would). The by-name lookup is the one place the contract does not name: a LedgerDB that should run the store's loop must have `backend_maintenance`, as the V2 LedgerDB does (`test_impl.py::test_a_backend_job_is_a_linked_thread_that_ends_before_the_store_closes`).
**Status:** built in M7.4.4d (VNODE-780). The card's two timing gates (a wired commit that does not wait on `maintain()`'s checkpoint; the no-reap and reap-pending gates at host load at most 1) wait with the held speed work.
**Discovered during:** M7.4.4d (VNODE-780), the reap's move off the commit (coordinator's ruling, option (a), 2027-01-02)

## Storage — LedgerDB: a backend gets the LedgerDB's directory, not its file system

**Spec reference:** none. Haskell: `openDB` passes `lgrHasFS args` to `mkResources` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB.hs:90-95`; the class method, `.../V2/Backend.hs:48-55`); the LSM instance builds its own file system and block I/O from its arguments (`mkResources`, `ouroboros-consensus-lsm/.../V2/LSM.hs:701-720`), at 88ae3dbc.
**Era:** all
**Spec says:** nothing.
**Haskell does:** every backend's `mkResources` receives the LedgerDB's `SomeHasFS`, mounted at `<db>/ledger`.
**Delta:** vibe's `BackendArgs.mk_resources(tracer, ledger_dir)` takes a directory path (`v2/backend.py`), because the sqlite store is a file sqlite opens itself, not a `HasFS` handle. `ChainDB.openDB` (`storage/chain_db/impl.py`, `_ledger_dir`) passes the path the LedgerDB's file system is mounted at (`unsafe_to_file_path` of its root), or `None` for a simulated file system, which has no path and where only the in-memory backend runs (`SqliteArgs.mk_resources` refuses `None`).
**Implications:** none observable: both backends live in `<db>/ledger/`, the store as `ledger-state-maps.sqlite` (with its `-wal`, `-shm` and `.loading` siblings), names that never parse as a snapshot (`snapshotFromPath`, Snapshots.hs:305-315), so snapshot listing, trimming and deletion never see it.
**Status:** permanent (the argument's type).
**Discovered during:** M7.6.9d step 3 (VNODE-566)

## Storage — ChainDB: the snapshot delay is drawn with Python's `random.Random`, not `StdGen`

**Spec reference:** none. Haskell: `mkRandomSnapshotDelay` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Background.hs:422-435`), `cdbsSnapshotDelayRNG` (`.../Impl/Args.hs:94-95`, `noDefault` at :137), the node's split of `llrnRng` (`vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs:661-664`), `SnapshotDelayRangeInverted`'s text (`.../Ouroboros/Consensus/Block/SupportsSanityCheck.hs:81-89`), at 88ae3dbc.
**Era:** all
**Spec says:** nothing.
**Haskell does:** the snapshot runner draws each delay with `uniformR (floor minimumDelay, floor maximumDelay)` from a `StdGen` in a `TVar` (`stateTVar`), a whole number of seconds; the node's generator is a split of a fresh `newStdGen`, so the delays differ from node to node and run to run. An inverted range is "sampled from an inverted range" (the sanity check's text; the `random` package's `uniformR` is not vendored here).
**Delta:** `chain_db/background.py` `mk_random_snapshot_delay` draws with `random.Random.randint` over the floored bounds, both ends included, from the `random.Random` in `cdbSnapshotDelayRNG`, without a transaction (the snapshot runner is its only user); an inverted range is sampled between its two ends. `ChainDbSpecificArgs.snapshot_delay_rng` defaults to `None` (Haskell's `noDefault` is a type error); `open_db_internal` with the background threads on, and `launch_bg_tasks`, raise `ValueError` without one, before anything is opened or forked, the closest a run-time check gets to the type error (a draw without one also raises).
**Implications:** a different random sequence than Haskell's for the same seed, which no other node can observe: the delay only spreads the snapshot writes over time (Haskell's own `LedgerSnapshots` test checks that each delay is in the range and is waited exactly, which `test_snapshot_runner.py` and `test_chain_db_open.py` check here). The 6.9d boot must pass a `random.Random` (the node's split of its generator).
**Status:** permanent (the generator); the boot's RNG is 6.9d's.
**Discovered during:** M7.6.7c (VNODE-558), the snapshot runner

## Storage — LedgerDB lock sections run masked

**Spec reference:** none. Haskell: the `LedgerDBEnv` record (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2.hs:466-511`): `ldbSeq`, `ldbPrevApplied` and `ldbNextForkerKey` are `StrictTVar`s, updated with `atomically`; `ldbOpenHandlesLock` is a `RAWLock`, whose `withReadAccess` and `withWriteAccess` take and release it under `mask` (`generalBracket`; the `RAWLock` package is not vendored). The in-memory tables are immutable values the handle closes over (`newInMemoryLedgerTablesHandle`, `.../LedgerDB/V2/InMemory.hs:75-103`), at 88ae3dbc.
**Era:** all
**Spec says:** nothing.
**Haskell does:** no asynchronous exception can land inside an STM transaction, or between a `RAWLock`'s acquire and the start of its body, or between the end of its body and its release. So `uninterruptibleCancel` of a thread never leaves the lock held, and leaves no state half updated. An acquire that has to wait under `mask` stays interruptible, because GHC's blocking operations are.
**Delta:** Python has no STM, so the LedgerDB guards the same state with four lock levels (L0 to L3, `ledger_db/v2/locks.py`). `ordered` now runs each L1, L2 and L3 section masked (the resource registry's `masked`, `mask_`): the order check, the acquire, the bookkeeping of held levels, the body and the release. A throw from the registry that arrives meanwhile is raised once the lock is released. Before this, about one cancel in six landed in a window that left the thread's level recorded as held, and one in thirty left the lock itself held (3,000 trials through the registry's `throwTo`). The test `test_a_cancel_never_leaves_a_lock_or_its_level_held` now passes on all three levels. What still differs from Haskell:
- A wait for a contended L1 to L3 lock is not interruptible: a cancel waits until the lock is free. The holder's section is masked too, short and free of I/O, so the wait is bounded by it.
- L0 (`cdb_chain_sel_lock`) is not masked. ChainSel's body awaits, and a mask held across an `await` would mask every task on the event loop's thread. Only `add_block_runner` takes L0, inside the `asyncio.Runner` it owns, and it closes that runner masked on the way out (`chain_db/background.py`). A cancel can land in the event loop's own code, leaving the ChainSel task suspended inside its L0 section; the close then cancels that task, and its `with` releases L0 and pops the level. Measured in that shape (a registry-cancelled thread running ChainSel-like L0 sections that await, with an L3 section inside, then the masked close), over 6,000 cancels in two runs: L0 was still held when the exception arrived in 2,951 of them, and in none once the runner had closed (no level, no lock). Without the close about half stay held, so the masked close is what L0 relies on.
- Each masked section costs about 0.8 µs more (1.4 µs instead of 0.6 µs, measured on the local machine).

pytest-timeout raises from a signal handler, which no mask defers. The storage tests' conftest therefore clears the held levels after each test, and reports any it found as an error of that test.
**Implications:** none observable on the wire. A cancelled or failed linked thread can no longer wedge the LedgerDB for the threads that close it.
**Status:** permanent (no STM, and L0 across awaits).
**Discovered during:** M7.6.9d, CI run of PR #332 (a timed-out kit test left `L3_LEAF` held for the next tests on its worker)

## Storage — throw-safe storage locks (M7.7.12f lane S6)

**Spec reference:** none (asynchronous exceptions are a runtime concern). Haskell: GHC base `withMVar`, `modifyMVar`, `bracket` and `mask` (not vendored); `Control.RAWLock`'s `withReadAccess` (a `bracket`), `withAppendAccess` and `withWriteAccess` (`generalBracket`s), in-tree `Ouroboros/Consensus/Util/MonadSTM/RAWLock.hs:158-334` at the parent of vendored ouroboros-consensus `9913ef54b`; the ChainDB iterators' `itIterators` and `itNextIteratorKey` (`ChainDB/Impl/Iterator.hs:214-225`, 506-520, 833-839); the ImmutableDB's `StrictSVar` (`ImmutableDB/Impl/State.hs:53-62`) and its iterators' `StrictTVar`s (`Impl/Iterator.hs:430-515`); `cdbChain`, `cdbFollowers`, the `ChainSelQueue` (`TBQueue` and `StrictTVar`) and the `StrictTMVar` promises (`ChainDB/Impl/Types.hs:255-300`, 576-797), `copyToImmutableDBRunner`'s wait (`ChainDB/Impl/Background.hs:270-279`); the in-memory LedgerDB handle (`LedgerDB/V2/InMemory.hs:75-103`, `V2/LedgerSeq.hs:89-90`); fs-api 0.4.0.0 `withOpenHandle` (`System/FS/IO/Handle.hs:52-62`, not vendored); ouroboros-consensus at 88ae3dbc.

**Era:** all

**Spec says:** nothing.

**Haskell does:** every storage lock is an `MVar`/`SVar` taken and put back under `mask`, a `RAWLock` access, or an STM transaction; waits are STM `retry`s or `MVar` takes, interruptible under `mask`; a commit is never interrupted. A `throwTo` (a teardown cancel, a linked failure, the signal handler's `throwTo` to the main thread) cannot leave a lock taken, a count raised or a transaction half done.

**Delta:** CPython raises a throw at the check that ends a call, so a throw pending while a thread blocks in a bare lock's C acquire lands right after the acquire, before the `with` body, and the lock stays held (the locks survey of 2026-12-30). `close_db` on the main thread then waits for it for ever: an exit hang. Lane S6 closes the storage sites of the survey (rows 6a-6e and 10-15):

- **VolatileDB `RAWLock` (6a).** Each access is a `general_bracket` (`with_read_access`, `with_append_access`, `with_write_access`, taking the action as a function), its internal lock and wait a `MaskedCondition` (decision D3 (a)). The acquire is masked and waits interruptibly; the release, one `atomically` with no `retry` in Haskell, takes the lock uninterruptibly (it polls `try_acquire`; the holders run a few bytecodes). The `@contextmanager` accesses are gone: a throw that landed in contextlib's frames left the generator suspended with the lock counted. An interrupted writer wait withdraws its `WaitingToWrite` announcement and wakes the readers queued behind it (vibe-only: Haskell's `TVar` keeps the announcement; the DB is being closed or poisoned whenever that happens).
- **VolatileDB `mutex` (6d), ImmutableDB `env.lock` (6e), the ImmutableDB iterator's lock (10), the in-memory LedgerDB's `_open_lock` (6c), `Var`'s lock (13):** `MaskedLock` (`withMVar`). `InMemoryHandle.close` runs its leaf section, the finaliser's detach and the unregister in one masked section, so a throw that arrives meanwhile (one deferred while it waits for the leaf lock included) cannot leave a closed handle registered.
- **The followers' lock (6b).** `FollowerEnv.lock` (the ChainDB's `cdbChain` sections, and `_NoFollowers`') is a re-entrant `MaskedLock`. Haskell has no lock here (`StrictTVar`s); the sections stand for its transactions. The ChainDB iterators' `IteratorEnv.lock` (`cdbIterators` and `cdbNextIteratorKey`, whose sections row 6b lists; found in review) is a `MaskedLock` too, and `implIteratorClose`'s section (the map removal, the state read and the `Closed` write, one `atomically` at `ChainDB/Impl/Iterator.hs:506-520`) runs masked.
- **`ChainVar.wait` (6b, 14).** `copyToImmutableDB`'s wait is an STM `retry` on the `cdbChain` `TVar` (decision D3 (b)), no longer a `threading.Condition` over the followers' lock; `ready` runs inside the transaction, and a chain it reads again outside it is checked at the commit. `wait_async` (`waitForImmutableBlock`, asyncio) is unchanged.
- **`ChainSelQueue` and `PromiseVar` (13).** Their locks are `MaskedLock`s; the sections that stand for one transaction (a write with its point insertion and the reader's wake, a read, a flush, a point removal, a put with its wake-ups) run masked. `PromiseVar.read_blocking` is an STM `retry` on a filled `TVar` (`timer.timeout` for a bound), interruptible as `readTMVar` is; the `threading.Event` it replaces ignored a throw until the put.
- **The ImmutableDB index cache (11).** A miss is counted in `_loading`, now a `TVar` that `close` waits on with an STM `retry`, from a masked acquire to a masked release (`general_bracket`); before, the miss trace ran between the count and the `try` that lowered it, and a throw there left `close` waiting with no timeout.
- **fs-api handles (12).** `HandleOS` holds a `MaskedLock` (the `MVar (Maybe Fd)`); each operation holds it in a `with` and reads the descriptor with `open_fd` inside. The `fd()` `@contextmanager` is gone.
- **The ledger store's parallel readers (15).** `_read_parallel`'s `ThreadPoolExecutor` runs masked from its first `submit` to its shutdown: a throw that landed in `submit` left `concurrent.futures`' process-wide `_global_shutdown_lock` held (every later `submit`, so every `asyncio.to_thread`, blocked), and one in a `result` wait left the future's condition owned by this thread, deadlocking the worker's `set_result` against the pool's join. The mask costs no cancel latency: the statements cannot be interrupted and the shutdown joins the workers either way.

What is still not GHC's:

1. **Interruptible acquires can skip their section.** Under `mask` a `MaskedLock` acquire that has to wait raises a deferred throw instead of taking the lock, as a blocked `takeMVar` does in GHC; `InMemoryHandle.close`'s unregister can therefore be skipped by a throw that arrives while another thread holds `_open_lock` (the handle is then dropped from the weak registry when it is collected).
2. **Section bodies run unmasked.** `modify_open_state`'s and the VolatileDB's poisoning handlers run in the caller's masking state, as `withMVar`'s body does, but Haskell does the clean-up in `generalBracket`'s masked release; a throw that lands inside such a handler can skip the rest of it. Not changed here.
3. **The cache's expiry `Event` and the asyncio waiters.** `CacheEnv._stop` is a `threading.Event` set at teardown (masked) and waited on by the cache's own daemon thread, which nothing throws to; `PromiseVar.read`, `ChainVar.wait_async` and the queue's space waiters are asyncio (D5, out of scope).
4. **The sqlite LedgerDB flavor (D6).** Its `_pool` condition, reader checkout and the reference store are unreachable at this ref and get this audit before the flavor is selectable.

**Implications:** a teardown cancel or a relayed signal can no longer leave a storage lock held, a load counted or a promise or queue half updated, so `close_db` cannot hang on one. Each fix has a test that fails on the code before it (`packages/vibe-cardano/tests/storage/test_throw_safe_storage.py`, P1 of the survey through the real code path).

**Status:** built in M7.7.12f (lane S6).

**Discovered during:** the throw-safe locks survey (2026-12-30), after the M7.7.12c cutover.
