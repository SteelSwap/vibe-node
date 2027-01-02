# Consensus — Critical Gap Analysis

**73 critical gaps** where the spec and Haskell diverge in consensus-affecting ways.
Each gap must be matched to Haskell behavior exactly.

**Severity:** critical = must match Haskell behavior exactly (consensus-affecting)

---

## 1. 01772673

**Era:** shelley

**Spec says:** Active stake is stake correctly delegated to an existing (non-retired) pool. The slot leader schedule only considers active stake, excluding unregistered or undelegated stake.

**Haskell does:** The activeDelegs filter requires BOTH that the credential is present in the rewards map (Map.member k rewards') AND that the delegation target pool is present in psStakePools (Map.member v psStakePools). The rewards map presence acts as a proxy for 'registered stake credential'. This is a conjunction of two conditions.

**Delta:** The spec describes the concept at a high level ('correctly delegated to an existing pool'), while the Haskell implementation makes the registration check explicit via rewards map membership. A Python implementation must replicate both conditions: (1) credential must be registered (present in rewards/accounts), AND (2) delegation target must be an active (non-retired) pool in the stake pool registry. Missing either condition would be a divergence.

**Implications:** The Python implementation must ensure that the active stake filtering applies both the registration check and the pool-existence check as a conjunction. If only the pool-existence check is applied (a natural reading of 'delegated to an existing pool'), unregistered credentials could leak into the active stake, leading to incorrect leader schedules and reward calculations.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 2. 04d2e1b2

**Era:** multi-era

**Spec says:** The type family 'LedgerState :: B→L' defines a mapping from a block type (kind B) to its associated ledger state type (kind L). This is the primary structural link from the Block domain to the Ledger domain.

**Haskell does:** No implementing Haskell code was found for this type family mapping. It is likely defined as an associated type family in a type class (e.g., class HasLedgerState b where type LedgerState b :: Type) but the specific code was not provided for analysis.

**Delta:** Cannot verify whether the Haskell implementation faithfully implements the spec's B→L type family, nor confirm which concrete block/ledger type pairs are instantiated. The Python implementation must define this mapping explicitly (e.g., via a dictionary or class registry) since Python lacks type families.

**Implications:** The Python implementation needs an explicit registry or mapping mechanism to associate block types with ledger state types. Without seeing the Haskell instances, we must infer the correct pairings from era-specific knowledge. Risk of missing or incorrect pairings if the Haskell code defines additional or different instances than expected.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 3. 0ee85534

**Era:** multi-era

**Spec says:** BlockSupportsProtocol has two methods: validateView (for header validation) and selectView (for chain selection, using Ord on SelectView). The superclass constraints are GetPrevHash b and ConsensusProtocol p. The first argument 'bc' to both methods is a generic block config type.

**Haskell does:** The actual implementation differs in several ways: (1) The superclass constraints are much richer: GetHeader blk, GetPrevHash blk, ConsensusProtocol (BlockProtocol blk), plus NoThunks constraints on Header, BlockConfig, CodecConfig, and StorageConfig. (2) There is no 'selectView' method at all. Instead, chain selection is decomposed into two separate mechanisms: 'tiebreakerView' (projecting a Tieb

**Delta:** The spec's 'selectView' method does not exist in the implementation. Chain selection in the implementation is handled by a separate 'ChainOrder' class and the 'SelectView' is derived elsewhere (likely from ConsensusProtocol), while BlockSupportsProtocol only contributes a 'tiebreakerView' and 'projectChainOrderConfig'. Additionally, the implementation has many more superclass constraints (GetHeader, multiple NoThunks), and uses an associated type 'BlockProtocol blk' instead of a separate type pa

**Implications:** For the Python implementation: (1) Do NOT implement a 'selectView' method on BlockSupportsProtocol — it doesn't exist in the real code. (2) Instead implement 'tiebreakerView' (with a default returning NoTiebreaker) and 'projectChainOrderConfig' (with a default returning unit/None). (3) The superclass requirements are more extensive than the spec suggests — include GetHeader, GetPrevHash, and ensure the block protocol satisfies ConsensusProtocol. (4) Chain selection ordering (SelectView compariso

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 4. 153a83a3

**Era:** multi-era

**Spec says:** When a fragment is empty, the consensus protocol's chain selection cannot be used because there is no header available to extract a view from. It is possible that a non-empty fragment should not be preferred over an empty one, or that an empty fragment should be preferred over a non-empty one.

**Haskell does:** When both fragments are empty, returns ShouldNotSwitch EQ. When ours is non-empty and candidate is empty, returns ShouldNotSwitch GT (never switch to empty candidate). When ours is empty and candidate is non-empty, it does NOT use the consensus protocol's chain selection (no selectView call); instead it compares the candidate's tip blockPoint against our anchor point - if they differ, it returns S

**Delta:** The spec describes a general principle about empty fragments and chain selection limitations. The implementation makes specific choices: (1) An empty candidate is NEVER preferred (ShouldNotSwitch GT), contradicting the spec's statement that 'an empty fragment should be preferred over a non-empty one' is possible in principle. (2) When ours is empty and candidate is non-empty, the decision is based on blockPoint equality with our anchor rather than any chain quality metric. (3) The entire empty-f

**Implications:** Python implementation must replicate the exact branching logic: (1) Empty vs Empty -> no switch, (2) Non-empty vs Empty -> no switch, (3) Empty vs Non-empty -> switch only if candidate tip differs from our anchor point (using Longer comparison with anchor's block number vs tip's block number), (4) Non-empty vs Non-empty -> delegate to consensus preferCandidate. Must also implement the Peras weight bifurcation where non-empty weights use intersection-based weighted comparison instead.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 5. 1598d63f

**Era:** multi-era

**Spec says:** When comparing two non-empty chain fragments for chain selection, the procedure is: (1) take the most recent header (tip) of each fragment, (2) extract the protocol-specific view on that header as defined by BlockSupportsProtocol, and (3) use the consensus protocol's chain selection interface to compare the two views.

**Haskell does:** The Haskell implementation handles multiple cases beyond the spec's 'non-empty fragments' scenario: (1) Both empty fragments → EQ, (2) One empty fragment → checks if the non-empty fragment's tip equals the empty fragment's anchor (EQ if same point, otherwise the non-empty side wins), (3) Both non-empty → uses selectView on tips and compares (matching the spec), (4) When Peras weights are enabled, 

**Delta:** Three divergences: (A) The Haskell code handles empty fragment cases not described by the spec rule (which explicitly says 'non-empty'). (B) When Peras weights are active (isEmptyPerasWeightSnapshot is false), the comparison uses weightedSelectView on intersection suffixes rather than just tip selectView, which is a fundamentally different comparison strategy. (C) There is a precondition assertion that fragments must intersect, which is implicit in the spec.

**Implications:** For a Python implementation: (1) The non-empty/non-empty case (Case 4) is the core spec logic and must use selectView on tips with standard compare. (2) Empty fragment cases must also be implemented for completeness. (3) The Peras weighted selection path is an extension that may or may not need implementation depending on scope. (4) A precondition check that fragments intersect should be enforced.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 6. 1b5fc37f

**Era:** multi-era

**Spec says:** When a follower's ImmutableDB iterator reaches its end, the implementation must: (1) check whether more blocks have been appended to the Immutable DB, (2) if yes, open a new iterator to stream the newly appended blocks, (3) if no, switch the follower over to the in-memory fragment.

**Haskell does:** The provided code shows the `instructionHelper` function which handles follower state transitions. It handles three states: FollowerInit (rollback to genesis), FollowerInImmutableDB (return rollState and iterator), and FollowerInMem (either serve from in-memory fragment if point is within fragment bounds, or switch back to ImmutableDB state by calling streamAfterKnownPoint). The critical logic for

**Delta:** The code snippet is truncated and does not include `rollForwardImmutableDB`, which is the function that implements the core spec logic of checking for newly appended immutable blocks and opening new iterators or switching to in-memory. The visible code primarily handles state dispatch and the FollowerInMem-to-ImmutableDB transition. Without `rollForwardImmutableDB`, we cannot fully verify spec compliance for the iterator-end behavior.

**Implications:** The Python implementation must implement the full state machine: (1) When streaming from ImmutableDB and the iterator is exhausted, check the current ImmutableDB tip to see if new blocks were appended. (2) If new blocks exist, open a fresh iterator from the last-streamed point. (3) If no new blocks, transition to FollowerInMem state. Additionally, the FollowerInMem state must handle the case where the follower's point has fallen off the in-memory fragment (due to GC moving blocks to immutable), 

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 7. 1bd10ca1

**Era:** multi-era

**Spec says:** The type family 'ConsensusConfig :: P→*' maps a protocol type 'p' to a single static consensus configuration type 'cc'. This is abstract static configuration data for the consensus protocol.

**Haskell does:** The CardanoConsensusConfig pattern synonym decomposes the consensus config into a product of 8 PartialConsensusConfig values — one per era: Byron, Shelley (TPraos), Allegra (TPraos), Mary (TPraos), Alonzo (TPraos), Babbage (Praos), Conway (Praos), and Dijkstra (Praos). Each era's partial config is parameterized by its specific block protocol. The Cardano consensus config is thus an HardForkConsens

**Delta:** The spec presents ConsensusConfig as a single opaque type-level mapping (P → *), but the Haskell implementation for Cardano concretizes it as a product of 8 era-specific partial consensus configs. The pattern synonym provides convenient access to each era's partial config. Notably, the implementation includes DijkstraEra (8 eras total) and distinguishes between TPraos (Shelley through Alonzo) and Praos (Babbage through Dijkstra) protocol families. A Python implementation must model this composit

**Implications:** A Python implementation must: (1) represent ConsensusConfig for Cardano as a composite of 8 per-era partial configs; (2) correctly distinguish TPraos vs Praos protocol variants for different eras; (3) include DijkstraEra as the 8th era; (4) support construction and pattern-matching equivalent to the pattern synonym; (5) the 'Partial' nature of each config means these are incomplete configs that get completed by combining with additional data (e.g., from the ledger state) at runtime.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 8. 1d2b9027

**Era:** multi-era

**Spec says:** Chain selection chooses between competing chains by preferring longer chains (higher block number at the tip) in the simplest case. The spec describes comparing entire chains conceptually, but in practice compares information at the tips.

**Haskell does:** The Haskell implementation uses a sophisticated chain selection algorithm that: (1) sorts candidates using compareChainDiffs with a configurable bcfg and weights, not just chain length; (2) validates candidates iteratively - if only a prefix is valid, it truncates rejected blocks and re-sorts; (3) uses preferAnchoredCandidate with weights to determine if a candidate should be preferred; (4) suppor

**Delta:** The spec describes chain selection as primarily length-based ('longer chains preferred'), but the implementation uses compareChainDiffs with configurable weights (bcfg, weights parameters), iterative validation with truncation of invalid block suffixes, tentative header management, and re-sorting after truncation. The comparison function is protocol-specific and not purely length-based.

**Implications:** A Python implementation must: (1) implement compareChainDiffs as the core comparison, not just chain length; (2) handle the iterative validation loop where invalid candidates get truncated to valid prefixes and re-sorted; (3) implement preferAnchoredCandidate with weights support; (4) handle the ShouldSwitch/ShouldNotSwitch logic for truncated candidates; (5) consider tentative header state management. Simply comparing chain lengths would be insufficient.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 9. 1fcf9a26

**Era:** byron

**Spec says:** Cardano's evolution is split into three protocol eras: Byron/Ouroboros, Handover (Ouroboros BFT), and Shelley/Praos. The spec describes exactly three eras with distinct consensus protocols.

**Haskell does:** The ProtocolCardano type defines seven eras via HardForkProtocol: ByronBlock, then six Shelley-based eras (Shelley, Allegra, Mary, Alonzo, Babbage, Conway). The Shelley-era blocks use TPraos for Shelley through Alonzo, and Praos for Babbage and Conway. There is no explicit 'Handover/BFT' era in the type-level list; the Byron-to-Shelley transition implicitly covers it.

**Delta:** The spec describes 3 conceptual protocol eras, but the implementation has 7 hard-fork eras. The 'Handover' (Ouroboros BFT) era is not represented as a distinct era in the HardForkProtocol type — it was a transient phase within Byron. Additionally, post-Shelley eras (Allegra, Mary, Alonzo, Babbage, Conway) are not mentioned in the spec at all. The consensus protocol also evolved from TPraos to Praos (starting at Babbage), which the spec does not distinguish.

**Implications:** A Python implementation must model all 7 hard-fork eras, not just the 3 conceptual eras described in the spec. The Handover/BFT phase is folded into the Byron era's block validation logic rather than being a separate era. The distinction between TPraos (Shelley-Alonzo) and Praos (Babbage-Conway) must be handled. Relying solely on the spec's 3-era model would miss the Allegra, Mary, Alonzo, Babbage, and Conway eras entirely.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 10. 26aa30e4

**Era:** shelley

**Spec says:** The stake distribution automatically excludes (1) addresses with no UTxO entries, and (2) addresses that have stake rights but have not correctly registered their stake address or delegation certificate. Only properly delegated stake should appear in the distribution.

**Haskell does:** The totalStakes function maps over TxOut entries. If an address is found in addrDist and maps to a CoreId, the stake is assigned to StakeCore. For ALL other cases (address not in addrDist, address not delegated, or address delegated to a non-CoreId), the stake is lumped into a single StakeEverybodyElse bucket rather than being excluded.

**Delta:** The spec says unregistered/undelegated stake is excluded from the distribution. The Haskell implementation does NOT exclude it — instead it aggregates all non-core-delegated stake (including unregistered and improperly delegated addresses) into a catch-all StakeEverybodyElse bucket. This means stake from unregistered addresses still influences the distribution rather than being dropped entirely.

**Implications:** A Python implementation must decide whether to follow the spec (exclude unregistered/undelegated stake entirely) or the Haskell implementation (bucket it into StakeEverybodyElse). The StakeEverybodyElse bucket is likely used downstream for protocol-level calculations (e.g., distributing rewards or voting weight). If our Python implementation strictly follows the spec and drops this stake, it will produce different total stake sums and potentially different reward/voting calculations compared to 

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 11. 2c35b5ba

**Era:** multi-era

**Spec says:** CanBeLeader is a type family indexed by protocol type 'p', where a value indicates the node has required configuration (keys and other data) to produce blocks under that protocol, but does NOT indicate slot-level leadership rights.

**Haskell does:** No implementing Haskell code was provided for analysis. The type family declaration `type family CanBeLeader p :: Type` should have instances for each concrete protocol (Praos, TPraos, etc.) mapping to their respective credential/configuration types.

**Delta:** Cannot verify the actual type family instances and their associated data types without the implementing code. The gap is that we have the abstract specification but no concrete implementation to validate against.

**Implications:** The Python implementation must define a protocol-indexed mapping from protocol type to credential/configuration class. Each protocol variant (Praos, TPraos, etc.) needs its own CanBeLeader dataclass containing the appropriate signing keys and certificates. Care must be taken to ensure CanBeLeader is purely about block-production capability (having the right keys) and is strictly separated from per-slot leadership election (IsLeader).

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 12. 3044f972

**Era:** shelley

**Spec says:** Any block purportedly produced in a non-active OBFT slot shall be considered invalid by all nodes. Non-active OBFT slots are those OBFT slots (from the d * n_s randomly selected slots) that were not chosen as active OBFT slots (the fraction f of OBFT slots). Nodes must reject blocks with timestamps corresponding to non-active OBFT slots.

**Haskell does:** No implementing code was found for this validation rule.

**Delta:** The spec explicitly requires that blocks in non-active OBFT slots be rejected, but no Haskell implementation was located. This could mean the validation is embedded in a different module, handled implicitly by the slot leader schedule, or is genuinely missing.

**Implications:** For the Python implementation, we must ensure that the slot classification logic (active vs non-active OBFT slots) is correctly implemented and that block validation rejects any block whose slot is classified as a non-active OBFT slot. Without a reference implementation, we must derive the validation purely from the spec, paying careful attention to: (1) how d * n_s OBFT slots are randomly selected from all slots in an epoch, (2) how the fraction f of those are marked active, and (3) that the re

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 13. 34a09442

**Era:** multi-era

**Spec says:** tickChainDepState takes a ConsensusConfig p, a Ticked (LedgerView p), a SlotNo, and a ChainDepState p, and produces a Ticked (ChainDepState p). It is a straightforward per-protocol operation that advances the chain-dependent state to a target slot.

**Haskell does:** The HardFork combinator implementation wraps this in a multi-era alignment step using State.align. It (1) computes epoch info from the hard fork shape, transition info, and ledger view, (2) uses translateConsensus for cross-era translation when needed, (3) completes each era's partial consensus config with the computed epoch info before delegating to the per-era tickChainDepState, and (4) stores t

**Delta:** The spec describes a simple per-protocol tick function, but the HardFork combinator adds significant machinery: epoch info precomputation, per-era config completion via completeConsensusConfig', era alignment via State.align, and potential cross-era translation via translateConsensus. A Python implementation must replicate all of these HardFork combinator layers, not just the per-era tick logic. Additionally, the same slot is passed to all eras (no per-era slot adjustment), and the epoch info is

**Implications:** A Python implementation must: (1) correctly implement State.align to pair per-era configs, ledger views, and chain dep states (handling the telescope structure), (2) implement epochInfoPrecomputedTransitionInfo for epoch boundary calculations, (3) implement completeConsensusConfig' for each era to turn partial configs into full configs using the epoch info, (4) implement translateConsensus for cross-era chain dep state translation, and (5) ensure the epoch info is stored in the ticked result for

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 14. 3754c069

**Era:** shelley

**Spec says:** praosVrfChecks checks three conjunctive conditions: (1) the block issuer's cold key hash maps to (σ, hk_vrf) in pool distribution where hk_vrf matches the VRF key hash from the header, (2) vrfChecks on the epoch nonce and header body passes, and (3) checkLeaderVal on the leader VRF output, relative stake σ, and active slot coefficient f passes.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** Cannot verify implementation correctness — no code to compare against. The spec requires all three conditions to be checked conjunctively, including the VRF key hash lookup match from the pool distribution.

**Implications:** Python implementation must faithfully implement all three checks. Key risks: (1) forgetting to verify the VRF key hash match (hk_vrf) against the pool distribution entry, (2) incorrectly computing hk from bvkcold vs bvkvrf, (3) short-circuiting in a way that changes observable behavior in error reporting.

**Our status:** Ported for Praos (Babbage onward) in m7.3.9a: `vibe.cardano.consensus.protocol.praos.do_validate_vrf_signature` looks the issuer up by `hashKey hvVK`, compares the registered VRF key hash, verifies the certified VRF result and checks the leader value, raising Haskell's four constructors in Haskell's order. Checked on Haskell's verdicts and printed errors (`tests/conformance/consensus/test_genheader_vectors.py`). The TPraos `praosVrfChecks` (Shelley to Alonzo) is plan module 3.18.

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 15. 3e33d374

**Era:** multi-era

**Spec says:** The server replaces its local chain with an alternative blockchain B_0 B_1' ... B'_s if and only if s > l (strictly longer than local chain) AND the chain is valid. Validity requires: (1) proper signatures for time slot and entire block by the correct round-robin server, (2) hash linkage to previous block, (3) valid transaction sequences w.r.t. ledger state from previous blocks.

**Haskell does:** The Haskell implementation in validateCandidate performs ledger validation via LedgerDB.validateFork but does not explicitly check the BFT-specific signature or round-robin leader schedule constraints at this level. Those checks are delegated to the block validation rules within the ledger layer. Additionally, the implementation supports partial validation: when a ledger error is encountered, it t

**Delta:** Three key divergences: (1) The spec describes a simple binary accept/reject for chain replacement, while Haskell supports a ValidPrefix result that truncates to the last valid block. (2) The spec requires strict length comparison (s > l), but this check happens elsewhere in chain selection (not in validateCandidate). (3) The spec's BFT-specific signature and round-robin leader checks (i - 1 = (j - 1) mod n) are not visible at this level — they are embedded in the ledger validation rules called b

**Implications:** For the Python implementation: (1) We must ensure BFT signature verification and round-robin leader assignment are checked during block validation, even if at a different layer. (2) We need to decide whether to support ValidPrefix (partial chain adoption) or follow the spec's all-or-nothing approach. (3) Chain length comparison (s > l) must be implemented as part of chain selection, separate from validation. (4) We do not need to handle EBBs or peer punishment in a spec-conformant implementation

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 16. 3e5c530e

**Era:** shelley

**Spec says:** The EPOCH transition system covers epoch boundary operations: (A) taking a stake distribution snapshot at epoch beginning, (C) epoch beginning, (D) taking snapshots of stake pool performance/fee pot/decayed deposits at epoch end, and (G) distributing rewards.

**Haskell does:** The Conway-era epochTransition implementation goes significantly beyond the spec's listed items. It also: (1) runs POOLREAP to retire pools and return deposits, (2) extracts DRep pulsing state for governance ratification, (3) applies enacted governance withdrawals via applyEnactedWithdrawals, (4) applies proposal enactment/expiration via proposalsApplyEnactment removing enacted/expired actions and

**Delta:** The spec description covers only the classic Shelley-era epoch boundary concerns (snapshots, rewards). The Conway implementation adds substantial governance-related processing (DRep pulsing, proposal enactment/expiration, committee/constitution updates, PParams rotation, proposal deposit returns) that is not mentioned in the high-level spec description provided. This means the EPOCH rule in Conway is a superset of what the spec excerpt describes.

**Implications:** A Python implementation must handle all Conway governance epoch boundary logic, not just the four items (A,C,D,G) listed in the spec excerpt. Missing governance proposal enactment, DRep pulsing extraction, committee/constitution updates, or PParams rotation at epoch boundaries would be a critical conformance gap.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 17. 3ebe0c99

**Era:** multi-era

**Spec says:** A strict extension of a chain (the same chain with one or more additional valid blocks appended) is always preferred over that chain in chain selection.

**Haskell does:** The chain selection code asserts (via `shouldSwitch . preferAnchoredCandidate`) that all candidates presented to it are already preferred over the current chain. The preference logic itself is in `preferAnchoredCandidate` and `compareChainDiffs`, not directly in this function. The function also handles the case where a candidate is only partially valid (ValidPrefix), in which case the truncated pr

**Delta:** The spec rule about strict extensions being preferred is treated as an axiomatic precondition (assertion) in the Haskell code rather than being explicitly enforced or computed here. The actual preference comparison logic (preferAnchoredCandidate, compareChainDiffs) must ensure this property holds. If a strict extension were somehow not preferred by the comparison function, the assertion would fire at runtime in debug builds but would be silently ignored in production builds.

**Implications:** In the Python implementation, we must ensure that the chain comparison/preference function always returns 'prefer' when comparing a strict extension against its base chain. This is a fundamental invariant of the chain selection algorithm. We should both (1) implement this correctly in the comparison function and (2) add explicit checks/assertions for this property.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 18. 44185158

**Era:** multi-era

**Spec says:** The oldest ledger state that may need to be reconstructed is at most k blocks behind the current tip. The Ledger Database exploits the k bound to efficiently reconstruct any of the k most recent historical ledger states. Rollbacks beyond k are not permitted.

**Haskell does:** The ExceededRollback data type captures when a rollback is requested that exceeds the maximum allowed (rollbackMaximum vs rollbackRequested, both Word64). The mockMaxRollback test function computes rollback distance by counting blocks from the tip back to a restore point in a mock ledger, returning 0 when the restore point is found or when the list is exhausted.

**Delta:** The implementation is minimal — ExceededRollback is just a data type recording the violation, and mockMaxRollback is a test helper that counts distance to a restore point. The actual enforcement logic (rejecting rollbacks > k) and the efficient reconstruction mechanism are elsewhere in the codebase. The test helper returns 0 if the restore point is not found (list exhausted), which could mask errors where the restore point doesn't exist in the ledger at all.

**Implications:** Python implementation must: (1) track a security parameter k and reject rollback requests exceeding it, (2) maintain enough ledger state history to reconstruct any of the k most recent states, (3) raise an equivalent ExceededRollback error when rollback distance > k. The mockMaxRollback returning 0 on empty list means our equivalent should also handle the edge case where the restore point is not found.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 19. 4592482b

**Era:** shelley

**Spec says:** The RUPD transition covers the reward calculation between step (E) (snapshots stable) and step (F) (reward calculation finished). The applyRUpd function applies the reward update to the epoch state: treasury gets posPart(pos treasury + Δt + pos unregRU'), reserves gets posPart(pos reserves + Δr), fees gets posPart(pos fees + Δf), and rewards map is updated via rewards ∪⁺ regRU, where regRU = rs re

**Haskell does:** The Haskell test (createRUpdOld_) focuses on the *creation* of the RewardUpdate (computing Δt, Δr, rs, Δf) rather than testing applyRUpd itself. It computes deltaR1 from reserves × ρ × min(1, η), rPot from fees + deltaR1, deltaT1 from rPot × τ, _R = rPot - deltaT1, then calls rewardOld to distribute _R among stake pools. The η calculation has a special case: η=1 when d ≥ 0.8, otherwise η = blocksM

**Delta:** The spec rule describes applyRUpd (applying a computed reward update to the epoch state), but the Haskell test covers createRUpd (computing the reward update parameters). These are complementary but distinct operations. The applyRUpd logic of partitioning rewards into registered/unregistered credentials, sending unclaimed rewards to treasury, and using posPart for safety, is not directly tested by the existing Haskell test. The createRUpd logic (ρ, τ, η calculations, reward pot splitting) is wha

**Implications:** Python implementation must cover both: (1) createRUpd - computing Δt, Δr, Δf, rs from protocol parameters, block production, snapshots, and stake distribution; and (2) applyRUpd - applying the computed update to epoch state with the regRU/unregRU partitioning logic. The η special case (d ≥ 0.8 → η=1) is a critical branching point. The posPart safety on treasury, reserves, and fees in applyRUpd must be preserved.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 20. 469fe091

**Era:** multi-era

**Spec says:** Lemma [adversarial-within-s] guarantees the adversary cannot construct a chain forking off more than k blocks from an alert node's chain that is also longer. However, the adversarial chain CAN contain more than k blocks after the fork intersection. Therefore, dropping the Genesis requirement (density rule, N_rs peer connectivity) prematurely — merely upon being within s slots of the wall clock — c

**Haskell does:** The Haskell test prop_longRangeAttack explicitly tests under Praos (not Genesis) that the honest chain is NOT selected when a long-range attack is performed. It generates a block tree with 1 alternative adversarial chain, creates a longRangeAttack schedule, and asserts `not . selectedHonestChain` — confirming that under Praos without Genesis, the node adopts the adversarial chain and cannot roll b

**Delta:** The Haskell test explicitly encodes the vulnerability described in the spec: under Praos (without Genesis), a long-range attack succeeds and the node gets stuck on the adversarial chain. The test is a negative test (asserting the honest chain is NOT selected) and is annotated as needing reversal when Genesis is fully implemented. No implementing defense code was found, which is consistent with the spec describing a caveat/requirement rather than a concrete algorithm.

**Implications:** For the Python implementation: (1) We must ensure that the Genesis density rule and peer connectivity requirements (N_rs) are maintained until the node is fully synced, not dropped prematurely when within s slots of the wall clock. (2) We need both a negative test (Praos-only behavior where long-range attack succeeds) and a positive test (Genesis behavior where long-range attack is defeated). (3) The rollback limit k must be enforced and tested — if a node has adopted an adversarial chain with >

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 21. 4855a2b5

**Era:** shelley

**Spec says:** The duration between step D (epoch end/snapshot taking) and step E (snapshots becoming stable) is 2k blocks. The duration between F (reward calculation finished) and G (rewards distributed) is also 2k blocks. Between E and F, a single honest block is sufficient for a random nonce.

**Haskell does:** The implementation uses a pulsing mechanism where the reward calculation is spread across blocks. The pulse size is ceil(numStakeCreds / (4*k)). The comment states the calculation begins (4k/f) slots into the epoch and must end (2k/f) slots before epoch end. The 2k block constraint from the spec is translated to slot-based timing using the active slot coefficient f, and the calculation window is d

**Delta:** The spec describes timing constraints in terms of blocks (2k blocks between D-E, 2k blocks between F-G, and a single block between E-F), but the implementation converts these to slot-based timing (4k/f and 2k/f slots) and uses a pulsing mechanism with forced completion fallback. The spec's 'single honest block between E and F' constraint becomes an implicit assumption in the pulsing design. The pulse size formula (numStakeCreds / 4k) is an implementation optimization not described in the spec.

**Implications:** Python implementation must: (1) correctly compute pulseSize as max(1, ceil(numStakeCreds / (4*k))), (2) implement the forced completion semantics if pulsing doesn't finish in time, (3) handle the eta calculation with the d >= 0.8 threshold correctly, (4) use floor rounding for deltaR1 (rationalToCoinViaFloor) and deltaT1 (floor). The pulsing mechanism is an implementation detail that may or may not need to be replicated depending on whether conformance testing requires step-by-step matching or o

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 22. 5161c583

**Era:** multi-era

**Spec says:** The Genesis chain selection rule defines two cases: (1) Short-range fork (intersection ≤ k blocks back): prefer the candidate if it is strictly longer. (2) Long-range fork (intersection > k blocks back): prefer the candidate if it is denser in a window of s slots from the intersection. The rule is about selecting/preferring one chain over another.

**Haskell does:** The Haskell code implements a 'consensusCondition' function that checks whether ANY pair of chains has BOTH fork lengths exceeding k (the security parameter). If so, it reports a ConsensusFailure. If no such pair exists, it reports ConsensusSuccess. It does NOT implement chain selection/preference at all — it implements a consensus safety check (detecting when two chains have diverged beyond the s

**Delta:** The spec describes a chain SELECTION rule (which chain to prefer), while the Haskell code implements a consensus SAFETY CHECK (detecting dangerous fork situations). Specifically: (1) The spec's short-range case says 'prefer longer chain' — the code doesn't select chains at all, it only checks if forks are too long. (2) The spec's long-range case requires density comparison in an s-slot window — the code has no density/slot-based logic whatsoever, only block-number-based fork length checks. (3) T

**Implications:** The Python implementation should NOT use this Haskell code as a reference for implementing the Genesis chain selection rule. This code implements a different concern (consensus failure detection). For the actual Genesis chain selection rule, the Python implementation needs: (1) a longest-chain comparison for short-range forks, (2) a density comparison over an s-slot window for long-range forks, and (3) proper parameterization with both k and s. The Haskell consensus failure detection logic could

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 23. 56cdc4c0

**Era:** multi-era

**Spec says:** After full block validation, verify that the block's slot number is not ahead of wallclock time. If the block is far ahead (beyond permissible clock skew), mark the block as invalid (treated as a validation error).

**Haskell does:** The implementation has a nuanced two-phase approach: (1) It records arrival time, then uses the ledger's HardForkSummary to translate the block's slot to a wall clock onset time. (2) It computes ageUponArrival = arrivalTime - onset. If negate(ageUponArrival) > clockSkew, the block is 'tooEarly' and a FarFutureHeaderException is thrown. (3) If the block is NOT too early (i.e., within skew or in the

**Delta:** The spec describes a simple binary check (invalid if far ahead), but the implementation also includes a synthetic delay mechanism for blocks that are slightly in the future (within clock skew tolerance). Additionally, the check is based on arrival time rather than current wallclock time at the moment of judgment, which is a subtle but important distinction. The slot-to-wallclock translation depends on the HardForkSummary derived from the ledger state, which can fail (liftEither on runQuery).

**Implications:** Python implementation must: (1) Use arrival time (not judgment time) for the too-early check. (2) Implement the clock skew tolerance correctly: ageUponArrival = arrivalTime - slotOnset, then tooEarly = clockSkew < negate(ageUponArrival), meaning the block's slot onset is more than clockSkew seconds after arrival. (3) Handle the case where slot-to-wallclock translation fails (e.g., slot beyond the safe zone of the HardForkSummary). (4) Optionally implement the synthetic delay for near-future bloc

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 24. 604982c2

**Era:** shelley

**Spec says:** For a given decentralization parameter d and epoch with n_s slots, randomly select d * n_s slots as OBFT slots. For OBFT slots, the Praos leader schedule is overridden and core nodes create blocks. A fraction f (active slots coefficient) of OBFT slots become 'active OBFT slots' to maintain constant block frequency.

**Haskell does:** The getLeaderSchedule function filters epoch slots using `not (isOverlaySlot a (pp ^. ppDG) slotNo)` — a pool is only a leader if the slot is NOT an overlay (OBFT) slot AND the VRF check passes. The overlay slot determination uses `isOverlaySlot` which takes the epoch start slot and the decentralization parameter d. The test `secondEraOverlaySlots` validates overlay slot computation across era bou

**Delta:** The spec says OBFT slots are 'randomly selected', but the implementation uses a deterministic function `overlaySlots`/`isOverlaySlot` that evenly distributes d*n_s overlay slots across the epoch (round-robin style placement). This is a deliberate design choice where 'randomly' in the spec is implemented as deterministic even spacing. The test confirms this by checking overlay slots across multiple epochs in a second era with era-boundary shifting.

**Implications:** Python implementation must use the same deterministic overlay slot placement algorithm (evenly spaced slots based on d and epoch size), NOT truly random selection. The `overlaySlots` function must be replicated exactly. Additionally, the era-boundary offset (numFirstEraSlots shift) must be handled correctly when computing overlay slots in multi-era scenarios.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 25. 6238c3b6

**Era:** multi-era

**Spec says:** When a node is catching up (syncing), even a one-minute eclipse attack is critical because an attacker can feed k blocks in that period, after which the node cannot switch to the honest chain. Eclipse resistance requirements are significantly stricter during the syncing phase.

**Haskell does:** No implementing code was found for this rule. There is no identified Haskell code that enforces stricter eclipse resistance during the syncing phase versus the fully-synced phase.

**Delta:** The spec describes a critical security property that distinguishes syncing-phase vs synced-phase eclipse vulnerability, but no corresponding implementation was provided. It is unclear whether the Haskell codebase enforces differentiated eclipse resistance based on sync state, or whether this is handled implicitly through other mechanisms (e.g., Genesis, Limit on Patience, peer selection).

**Implications:** For the Python implementation, we must be aware that syncing nodes need stricter eclipse protection. If we implement chain sync without distinguishing sync phase from steady state, a brief eclipse during catch-up could permanently lock the node onto an attacker's fork. The Python implementation should either (1) implement explicit stricter peer diversification during sync, (2) implement the Ouroboros Genesis protocol which addresses this, or (3) at minimum detect and flag when the node may be vu

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 26. 6d3476e6

**Era:** multi-era

**Spec says:** A preferred prefix is a prefix Π of one of the fragments in S, such that Π is guaranteed to be a prefix of a preferred fragment in the lookahead-closure of S. The definition requires that the prefix will definitely be part of the eventually-preferred chain even before the full lookahead closure is available.

**Haskell does:** The implementation uses an iterative approach: it sorts candidates by chain comparison, validates the top candidate, and if only a valid prefix remains (due to rejected/invalid blocks), it truncates that candidate and other candidates containing rejected blocks, re-sorts, and repeats. The 'preferred prefix' concept is realized through the ValidPrefix case where a truncated candidate is only re-add

**Delta:** The spec defines preferred prefix abstractly via lookahead-closure of the candidate set, guaranteeing the prefix is part of the eventually-preferred chain. The implementation approximates this by: (1) sorting candidates using compareChainDiffs rather than computing an explicit lookahead-closure, (2) handling invalid blocks by truncation and re-insertion rather than recomputing candidates from scratch (as the spec suggests), and (3) checking preference of truncated prefixes only against the curre

**Implications:** Python implementation should: (1) understand that the iterative sort-validate-truncate loop is the concrete algorithm for preferred prefix selection, (2) replicate the truncation-based approach rather than the spec's recomputation approach for handling rejected blocks, (3) ensure compareChainDiffs ordering is consistent with the Haskell implementation, (4) handle the edge case where a truncated prefix is no longer preferred over the current chain (should be dropped).

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 27. 6da13b01

**Era:** multi-era

**Spec says:** A candidate chain is preferred over the current chain if it is denser (contains more blocks) in a window of s slots anchored at the intersection between the two chains. The Density Rule always considers density at the intersection point and can roll back more than k blocks if necessary.

**Haskell does:** The implementation adds several practical refinements: (1) It requires a peer to offer more than k blocks total after the intersection before it can compete by density (offersMoreThanK guard). (2) It computes density bounds (lowerBound/upperBound) using clipped fragments within the genesis window, accounting for potential unseen slots. (3) It uses hasBlockAfter to determine if potential trailing s

**Delta:** The spec describes a simple density comparison (more blocks in s-slot window = preferred), but the implementation uses density bounds (lower/upper) to handle incomplete information, requires offersMoreThanK before density comparison applies, and disconnects losers rather than simply selecting winners. The implementation is a practical refinement of the abstract spec rule with uncertainty handling.

**Implications:** Python implementation must: (1) Track density bounds (lower/upper) not just exact counts. (2) Implement the offersMoreThanK guard using SecurityParam k. (3) Clip candidate suffixes to the genesis window for density calculation. (4) Handle the hasBlockAfter optimization for potentialSlots. (5) Handle idling peers and peers without headers. (6) Implement the pairwise comparison logic for determining losing peers.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 28. 777b2746

**Era:** multi-era

**Spec says:** Nodes will prefer longer chains over their own, provided that the fork point is no more than k blocks away from the node's tip. The spec describes a per-node check: the fork point must be within k of the node's own tip.

**Haskell does:** The implementation checks all pairs of chains and declares a consensus failure only when BOTH chains in a pair have fork lengths exceeding k (i.e., forkLen tip1 > k AND forkLen tip2 > k). A single chain exceeding k from the fork point is considered recoverable. Additionally, the check is pairwise across all chains, not just between a candidate and the node's own chain.

**Delta:** The spec says the fork point must be no more than k blocks from the node's tip (a unilateral constraint), but the implementation requires BOTH sides of the fork to exceed k before declaring failure. A fork where one side is k+1 and the other is 1 would be acceptable in the implementation but arguably violates the spec's constraint. The implementation is more permissive than the spec describes.

**Implications:** Python implementation must replicate the bilateral check (both fork lengths > k) rather than a unilateral check (either fork length > k). If we implement the spec literally, we would reject forks that the Haskell node accepts, causing divergence. The pairwise nature of the check (all pairs of chains, not just candidate vs own) must also be preserved.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 29. 7953c499

**Era:** multi-era

**Spec says:** The two fragments must either both be non-empty, or they must intersect. The comparison is only definable under this precondition.

**Haskell does:** The implementation has two distinct code paths: (1) When Peras weights are empty (disabled), it asserts the precondition and then handles four cases (both empty, first empty, second empty, both non-empty) using anchor/tip comparisons and selectView. (2) When Peras weights are non-empty, it computes the intersection of the two fragments and errors if they don't intersect, then compares weighted sel

**Delta:** The Peras-enabled code path enforces the intersection precondition at runtime via a hard error rather than an assertion, and lacks the special-case optimizations for empty fragments. The precondition assertion (assertWithMsg) is only applied in the Peras-disabled path. Additionally, the Peras-enabled path uses weightedSelectView on suffixes (a different comparison mechanism than the tip-based selectView in the disabled path).

**Implications:** Python implementation must handle both paths: (1) standard comparison using tip-based selectView when no Peras weights, with the four cases for empty/non-empty combinations, and (2) intersection-based weighted comparison when Peras weights are present. The precondition must be enforced in both paths. The Python implementation should also replicate the optimization where empty-anchor comparisons check if the anchor equals the tip to determine EQ vs LT/GT.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 30. 79af2ab0

**Era:** multi-era

**Spec says:** A node will refuse to produce a new block if the slot distance between the new block and the previous block on the chain exceeds the stability window (3k/f slots). This creates a liveness problem where the system halts and cannot resume.

**Haskell does:** No implementing code was found for the block production refusal logic itself. However, the Haskell test suite has a prop_downtime test that simulates downtime with security parameter awareness (DowntimeWithSecurityParam), uses 1-4 chain generators, enables LoE (Limit on Eagerness), LoP (Limit on Patience), and CSJ (ChainSync Jumping), sets scDowntime=11, and verifies the node can recover from down

**Delta:** The spec describes a fundamental constraint (block gap > stability window => refusal to produce) but no implementing code was provided. The test exercises the Genesis consensus layer's behavior during downtime with specific configuration (LoE, LoP, CSJ enabled) rather than directly testing the block production refusal at the stability window boundary. The test uses DowntimeWithSecurityParam which ties downtime generation to k, suggesting the test exercises downtime scenarios that are bounded rel

**Implications:** The Python implementation must: (1) enforce that block production is refused when slot gap exceeds 3k/f, (2) correctly compute the stability window as 3k/f slots, (3) handle the chain validation constraint that ledger views cannot be obtained beyond the stability window, and (4) the Genesis protocol extensions (LoE, LoP, CSJ) should enable recovery from downtime scenarios that would otherwise halt the chain.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 31. 7b23cbbf

**Era:** shelley

**Spec says:** The EPOCH transition has no environment (unit type). It is a relation that is a subset of the powerset of (EpochState × Epoch × EpochState). The signal is an Epoch value, and the transition maps one EpochState to another EpochState.

**Haskell does:** The Haskell implementation uses `()` as the environment (matching spec), takes an EpochState and Epoch signal, and produces a new EpochState. However, it performs a complex sequence of sub-transitions and state manipulations: SNAP transition, POOLREAP transition, DRep pulser extraction, enactment of governance actions (applying enacted withdrawals, processing proposals via proposalsApplyEnactment)

**Delta:** The spec rule shown is just the type signature of the EPOCH transition. The Haskell implementation reveals the full internal logic which includes: (1) SNAP sub-transition for snapshots, (2) POOLREAP sub-transition for pool retirement, (3) DRep pulsing state extraction and ratification result application, (4) Governance proposal enactment including removal of enacted/expired actions and their subtree siblings, (5) Protocol parameter rotation (cur->prev, future->cur), (6) Return of proposal deposi

**Implications:** The Python implementation must faithfully replicate all sub-steps: snapshot transitions, pool reaping, DRep pulser extraction, governance enactment pipeline (proposalsApplyEnactment), protocol parameter rotation (nextEpochPParams -> curPParams, curPParams -> prevPParams, future reset to Nothing), proposal deposit returns, and cert state updates including dormant epoch counter. The ordering matters - SNAP before POOLREAP, then governance processing. The proposal processing must handle enactment, 

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 32. 7d1d0d52

**Era:** multi-era

**Spec says:** A node is considered 'up to date' (alert) when prefix selection can see all available chains to their tips and the node has selected and adopted the best one. When NOT up to date: must insist on a quota of peers before chain selection, must not produce blocks. Transition back to 'not up to date' is an open question (proposal: stay up to date as long as connected to current peers).

**Haskell does:** The Haskell implementation uses a LedgerStateJudgement (TooOld vs YoungEnough) combined with UseBootstrapPeers flag to determine caught-up state. When not caught up (TooOld), the governor restricts known peers to only 'trustable' peers (local root peers clamped to trustable + bootstrap peers from public root peers). Non-trustable peers must not be present in the known peer set before the node reac

**Delta:** The spec describes 'up to date' in terms of prefix selection seeing all chains to their tips. The implementation operationalizes this as LedgerStateJudgement (TooOld/YoungEnough) and enforces the 'quota of peers' requirement by restricting to trustable peers (bootstrap peers + trustable local root peers) when not caught up, rather than requiring a numeric quorum. The spec's open question about transitioning back to 'not up to date' is resolved in implementation via the ledger state judgement mec

**Implications:** Python implementation must: (1) model LedgerStateJudgement with TooOld/YoungEnough states, (2) implement UseBootstrapPeers flag, (3) when LedgerStateJudgement is TooOld and bootstrap peers are in use, restrict the known peer set to only trustable peers (trustable local roots + bootstrap peers), (4) ensure no non-trustable peers appear in the known set before caught-up state is reached.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 33. 858f4e16

**Era:** shelley

**Spec says:** The EPOCH transition is a relation over (EpochState × Epoch × EpochState) with no environment (unit environment). It maps an input EpochState and an Epoch signal to a new EpochState.

**Haskell does:** The Haskell implementation uses unit `()` as the environment and destructures the EpochState into components (snapshots, ledger state, chain account state, gov state, etc.), then sequences sub-transitions (SNAP, POOLREAP) and applies ratification/enactment results (DRep pulsing state extraction, proposal enactment, withdrawal application, deposit returns, gov state updates including committee/cons

**Delta:** The spec gives a high-level type signature only (EpochState × Epoch → EpochState), while the Haskell implementation reveals extensive Conway-era logic: (1) SNAP sub-transition for snapshots, (2) POOLREAP sub-transition for pool retirement, (3) DRep pulsing state extraction and ratification application, (4) proposalsApplyEnactment to remove enacted/expired governance actions and their subtrees, (5) returnProposalDeposits for removed governance actions, (6) gov state field updates (committee, cons

**Implications:** A Python implementation must replicate all sub-transitions and side-effects: SNAP snapshot rotation, POOLREAP pool retirement processing, DRep pulser extraction, governance proposal enactment/expiry with subtree removal, proposal deposit returns, pparams rotation (cur→prev, future→cur), committee/constitution updates from enact state, and treasury withdrawal application. Missing any of these steps would cause epoch boundary divergence.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 34. 89c2c62f

**Era:** multi-era

**Spec says:** The type family 'Ticked :: *→*' maps a state type 's' to its ticked version 's'', representing time-related changes applied to ledger state ('l'), ledger view ('ledvw'), and chain-dependent state ('cds').

**Haskell does:** No implementing code was found for the Ticked type family or its instances for the three specified state types.

**Delta:** The Ticked type family and its instances for 'l', 'ledvw', and 'cds' are not present in the provided codebase. This is a fundamental type-level construct that the spec relies upon for representing slot/epoch progression effects on state.

**Implications:** The Python implementation must define a Ticked wrapper or equivalent mechanism (e.g., a generic class Ticked[S] or separate TickedLedgerState, TickedLedgerView, TickedChainDepState types) that clearly distinguishes between pre-tick and post-tick states. Without the Haskell reference implementation, the Python code must be derived directly from the spec, increasing the risk of misinterpretation of what 'time-related changes' entail for each state type.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 35. 8d5b3117

**Era:** multi-era

**Spec says:** The upper bound of a ValidityInterval with both bounds present uses PV1.to semantics (inclusive) in general Plutus interval construction, consistent with the other single-bound cases.

**Haskell does:** When both bounds are present (SJust i, SJust j), the code uses PV1.strictUpperBound for the upper bound (open/exclusive), whereas the single upper-bound case (SNothing, SJust i) uses PV1.to which creates a closed/inclusive upper bound. This means the interval semantics differ depending on whether a lower bound is also present.

**Delta:** Asymmetric upper bound treatment: with only an upper bound, PV1.to gives an inclusive upper bound; with both bounds, strictUpperBound gives an exclusive upper bound. The single-bound 'to' case includes the endpoint, while the dual-bound case excludes it. This is intentional Plutus V1 design but could be surprising.

**Implications:** Python implementation must replicate this exact asymmetry: when constructing a POSIXTimeRange from a ValidityInterval with both bounds, the upper bound must be strict (open/exclusive, Closure=False), but when only an upper bound is present, use PV1.to which is inclusive (Closure=True). Getting this wrong would cause Plutus script validation mismatches.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 36. 902785a9

**Era:** multi-era

**Spec says:** A genuinely empty candidate fragment (representing an empty candidate chain) is never preferred over our chain. The candidate fragment can become temporarily empty during switch-to-fork operations (rollback + roll forward).

**Haskell does:** The empty-candidate check (_, Empty _) -> ShouldNotSwitch GT is only performed when isEmptyPerasWeightSnapshot is true. When Peras weights are active (the 'otherwise' branch), the function computes AF.intersect and uses weightedSelectView on the suffixes. If the candidate is empty in the Peras-weights-active branch, the behavior depends on AF.intersect and weightedSelectView rather than the explic

**Delta:** The explicit 'empty candidate is never preferred' guard is only in the non-Peras branch. In the Peras-weighted branch, an empty candidate fragment might be handled differently — it would go through intersection logic. If the empty candidate's anchor intersects with our chain, the candidate suffix would be empty, and the comparison would depend on weightedSelectView behavior with an empty suffix. This could potentially allow different behavior than the spec's categorical 'never preferred' rule if

**Implications:** In the Python implementation, we should ensure that the 'empty candidate is never preferred' rule is enforced unconditionally, as the spec states, regardless of whether Peras weights are active. Either add an explicit empty-candidate check before the Peras weight branch, or verify that the Peras-weighted path correctly handles empty candidates to produce ShouldNotSwitch.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 37. 945b465a

**Era:** multi-era

**Spec says:** The chain is divided into two parts based on the security parameter k: (1) the immutable chain consisting of all blocks more than k blocks from the tip, which are known to be stable and will never be rolled back; and (2) the volatile chain consisting of the most recent blocks near the tip that are still subject to rollback.

**Haskell does:** The Haskell implementation uses a weight-based rollback calculation rather than a simple block-count-based one. The `immutableChain` function uses `dropAtMostWeight (maxRollbackWeight k)` which accounts for Peras weight boosts on individual blocks. This means the immutable/volatile boundary is determined by cumulative weight (including per-block Peras weight boosts) rather than by a simple count o

**Delta:** The spec describes the immutable/volatile split as purely count-based (blocks more than k from the tip), but the implementation uses a weight-based budget (maxRollbackWeight k) that incorporates Peras weight boosts per block. With weight boosts, fewer than k blocks may constitute the volatile portion (since boosted blocks consume more of the rollback weight budget). Additionally, the immutable chain is the longer of the weight-trimmed chain and the existing immutable DB chain, providing a monoto

**Implications:** The Python implementation must use weight-based rollback depth calculation (not simple block counting) when determining the immutable/volatile boundary. It must account for Peras weight boosts on individual blocks, compute maxRollbackWeight from k, and implement the monotonicity invariant (immutable chain never shrinks) by taking the max-by-length of the computed immutable prefix and the existing immutable DB chain.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 38. 96e39ee5

**Era:** multi-era

**Spec says:** When a node is syncing/catching up, it MUST connect to a representative sample of N_rs upstream peers such that the probability that none of them serve the honest chain is negligible. The node MUST avoid performing prefix selection (chain selection) until it has connected to at least N_rs peers meeting this threshold.

**Haskell does:** The Haskell code defines `defaultSyncTargets` as a `PeerSelectionTargets` record with specific numeric targets for different peer categories during syncing. Key values: 30 active big ledger peers, 40 established big ledger peers, 5 active peers, 10 established peers. This structure parameterizes the peer selection governor during the CatchingUp/Syncing state, but the code shown does not directly e

**Delta:** The spec defines N_rs as a single conceptual threshold of representative peers before chain selection can proceed. The Haskell implementation decomposes this into multiple granular peer category targets (root, known, established, active × normal and big-ledger). The mapping from the spec's N_rs to these concrete targets is implicit — it is not clear which specific target(s) correspond to the N_rs threshold. The big-ledger-peer targets (30 active, 40 established) appear to be the primary mechanis

**Implications:** A Python implementation must: (1) define equivalent peer selection targets with the same default values during sync mode, (2) implement the gating mechanism that prevents chain/prefix selection until sufficient peers (especially big ledger peers) are connected, and (3) understand that the N_rs concept maps primarily to the big-ledger-peer targets. The exact numeric values (30 active big ledger peers, etc.) should be replicated as defaults. Missing the gating logic would be a critical safety viol

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 39. 970f0fc0

**Era:** multi-era

**Spec says:** LedgerSupportsMempool requires only UpdateLedger b as a superclass constraint, and provides methods: txInvariant, applyTx, reapplyTx, txsMaxBytes, txInBlockSize, txForgetValidated. reapplyTx takes (lc, SlotNo, Validated tx, tls) and returns Except txerr tls. applyTx takes (lc, WhetherToIntervene, SlotNo, tx, tls) returning Except txerr (tls, Validated tx).

**Haskell does:** LedgerSupportsMempool has additional superclass constraints: TxLimits blk, NoThunks (GenTx blk), NoThunks (Validated (GenTx blk)), Show instances for GenTx, Validated GenTx, and ApplyTxErr. txInvariant has a default implementation of 'const True'. applyTx takes TickedLedgerState blk ValuesMK and returns TickedLedgerState blk DiffMK (not the same MK). reapplyTx has an extra HasCallStack constraint 

**Delta:** 1) Additional superclass constraints (TxLimits, NoThunks, Show) beyond UpdateLedger. 2) txInvariant defaults to 'const True' (always passes). 3) applyTx input uses ValuesMK and output uses DiffMK (map-kind-indexed ledger states), differing from the spec's generic tls. 4) reapplyTx has extra ComputeDiffs parameter and HasCallStack constraint, returns TrackingMK instead of same tls. 5) New batch method reapplyTxs not in spec. 6) txsMaxBytes, txInBlockSize, txForgetValidated appear to have been fac

**Implications:** Python implementation must account for: (1) the MapKind distinctions (ValuesMK input, DiffMK/TrackingMK output) which affect how ledger state diffs are tracked and composed; (2) the ComputeDiffs parameter in reapplyTx which controls whether diffs are computed; (3) the batch reapplyTxs method for efficient reapplication; (4) txInvariant defaulting to True; (5) txsMaxBytes/txInBlockSize/txForgetValidated may need to be sourced from TxLimits rather than this class.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 40. 986ff07a

**Era:** shelley

**Spec says:** PRTCL is a transition relation: a subset of P(PrtclEnv × PrtclState × BHeader × PrtclState). It takes a protocol environment, current protocol state, and block header signal, producing a new protocol state.

**Haskell does:** No implementing Haskell code was found for the PRTCL transition rule.

**Delta:** The PRTCL transition rule has no corresponding implementation discovered in the codebase scan. This means we cannot verify whether the implementation matches the spec's type signature or its sub-rule invocations (OVERLAY, UPDN).

**Implications:** The Python implementation must be built directly from the spec. Key risks: (1) the type signature (PrtclEnv, PrtclState, BHeader) → PrtclState must be faithfully represented, (2) sub-rule composition (OVERLAY for slot leader validation, UPDN for nonce evolution) must be correctly integrated, (3) without a reference Haskell implementation to compare against, conformance testing must rely on hand-computed golden vectors derived from the spec's mathematical definitions.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 41. 99b28fae

**Era:** shelley

**Spec says:** The stake distribution is computed by composing the address delegation relation (payment addresses → stake credentials) with the stake pool delegation relation (stake credentials → stake pools), then aggregating all UTxO coins for each stake pool. The spec treats this as a straightforward relational composition followed by aggregation.

**Haskell does:** The Haskell implementation adds several refinements not explicit in the spec: (1) It filters 'activeDelegs' to only include credentials that exist in both the rewards map AND whose target pool exists in psStakePools (registered pools). (2) It aggregates UTxO coins by credential using pointer addresses (ptrs') in addition to direct stake credentials. (3) It unions the UTxO-derived stake with the re

**Delta:** Four key differences: (a) Active delegation filtering requires credential to be registered (in rewards map) AND pool to be registered (in psStakePools) - spec doesn't explicitly mention these filters. (b) Pointer address resolution is used alongside direct credential extraction. (c) Reward account balances are added to UTxO-derived stake per credential. (d) Registered pools with zero delegated stake still appear in the distribution. The Agda formal spec partially captures these with 'm ∪ |reward

**Implications:** Python implementation must: (1) Filter delegations to only registered credentials with registered target pools. (2) Resolve pointer addresses when extracting stake credentials from UTxO outputs. (3) Include reward balances in stake aggregation per credential. (4) Ensure all registered stake pools appear in the final distribution even with zero stake.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 42. a04df8bd

**Era:** multi-era

**Spec says:** The chain preference relation (⊑) is lifted to sets of fragments: S ⊑ F iff there does not exist F' ∈ S such that F ⊏ F'. F must be at least as preferred as every fragment in S. If F ∈ S, then F is a maximal element. All fragments in S must intersect with F (inherited precondition).

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** The set-level chain preference relation (S ⊑ F) has no known Haskell implementation to compare against. This is a specification-only rule that needs to be implemented and tested in Python.

**Implications:** The Python implementation must correctly implement the lifting of the pairwise fragment preference (⊑) to sets. Key concerns: (1) the quantifier is universal-via-negation — no F' in S strictly dominates F; (2) the precondition that all fragments in S must intersect with F must be enforced or checked; (3) when F ∈ S, F should be maximal in S under ⊑.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 43. a245f86f

**Era:** multi-era

**Spec says:** The consensus layer must never switch to a chain that is shorter than the currently selected chain. This is a hard invariant.

**Haskell does:** The chainSelection function uses preferAnchoredCandidate and compareChainDiffs to compare candidates against the current chain. It asserts that all candidates should be switched to (shouldSwitch check) before processing. The candidate selection sorts by compareChainDiffs and only includes truncated prefixes if they are still preferred (ShouldSwitch). The immutableChain test uses maxBy Chain.length

**Delta:** The spec states 'never switch to a shorter chain' as a simple length comparison, but the implementation uses a more nuanced weight-based comparison (compareChainDiffs, preferAnchoredCandidate) that incorporates Peras weight boosts. A chain could theoretically be shorter in block count but preferred due to higher weight. The invariant in practice is 'never switch to a less-preferred chain' where preference is determined by weight, not purely length. The immutableChain function also uses weight-ba

**Implications:** Python implementation must use weight-based chain comparison (not just length) when determining whether to switch chains. The 'shorter chain' invariant from the spec should be interpreted as 'less preferred chain' in weight-aware contexts. The immutable chain computation must account for Peras weight boosts when calculating the rollback budget. A pure block-count implementation would diverge from the Haskell behavior when Peras weights are non-trivial.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 44. ad04678a

**Era:** multi-era

**Spec says:** SelectView has an Ord instance and one chain is strictly preferred over another if its SelectView is greater (via Ord comparison). If two chains have the same SelectView, neither is preferred. The comparison is a simple Ord-based total order.

**Haskell does:** The Haskell implementation does NOT use a simple Ord comparison on SelectView. Instead, it implements a ChainOrder instance that first compares by block number (svBlockNo), and only when block numbers are equal does it delegate to a tiebreaker mechanism (svTiebreakerView via preferCandidate). When the candidate's block number is less than ours (GT case), it returns ShouldNotSwitch without consulti

**Delta:** The spec describes a straightforward Ord-based comparison on SelectView where greater means preferred. The implementation uses a two-phase comparison: (1) compare block numbers, and (2) only on equality, delegate to a TiebreakerView's ChainOrder. This means the SelectView comparison is not a simple Ord but a composite chain ordering with block number as primary key and a pluggable tiebreaker as secondary key. Additionally, the tiebreaker itself uses preferCandidate (ChainOrder) rather than Ord's

**Implications:** A Python implementation must NOT implement SelectView comparison as a simple __lt__/__gt__ on a single comparable value. Instead it must: (1) compare block numbers first, (2) only on block number equality, invoke a protocol-specific tiebreaker mechanism. The tiebreaker mechanism is itself pluggable via the ChainOrder typeclass. The return type carries a reason for switching (Longer vs SelectViewTiebreak) which may need to be modeled. Simply implementing Ord on SelectView would miss the tiebreake

**Our status:** Matches Haskell (m7.3.5): `vibe.cardano.consensus.protocol.abstract.prefer_candidate_select_view` compares block numbers, then defers to `praos_common.compare_praos`, and returns `Longer` or `SelectViewTiebreak`; the total `Ord` is a separate `compare_select_view`. Checked on 2,108 Haskell-computed cases (`tests/conformance/consensus/test_chain_order_vectors.py`).

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 45. adc42bb3

**Era:** multi-era

**Spec says:** The consensus design insists on a maximum rollback length of K blocks. Any fork that exceeds K blocks must be rejected, choosing consistency over liveness.

**Haskell does:** The forkTooLong predicate only declares a consensus failure when BOTH branches of a fork exceed K blocks (forkLen tip1 > K AND forkLen tip2 > K). If only one branch is longer than K, it is considered recoverable via a rollback instruction and is NOT a failure.

**Delta:** The spec says there is a hard maximum rollback limit of K blocks, implying any rollback beyond K is disallowed. The implementation is more permissive: it only flags a consensus failure when both sides of a fork exceed K. A single chain diverging more than K from the intersection while the other stays within K is still considered acceptable (the longer chain node can recover via rollback). This is a meaningful relaxation of the strict 'max-K rollback' rule.

**Implications:** A Python implementation must replicate the two-sided check: consensus failure occurs only when BOTH fork branches exceed K, not when just one does. Implementing a naive single-sided check (any fork > K is failure) would be stricter than the Haskell implementation and would produce false consensus failures.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 46. b1b77d93

**Era:** multi-era

**Spec says:** During catch-up/syncing phase, a node MUST NOT perform prefix selection until it has connected to the required representative sample N_rs of upstream peers. This prevents premature adoption of an adversarial chain that would later require rolling back more than k blocks.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** Implementation status unknown — no Haskell code located that enforces the N_rs threshold gate before prefix selection during syncing.

**Implications:** The Python implementation must explicitly gate prefix selection on having connected to at least N_rs upstream peers during the catch-up phase. Without this guard, a syncing node could adopt an adversarial chain and later need to roll back beyond k blocks when the honest chain arrives, violating the security model.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 47. b381679e

**Era:** multi-era

**Spec says:** The density of the upstream peer's chain is 'known' when n = m (the downstream peer has validated all headers up to the upstream peer's tip). When n ≠ m, the density is 'unknown'.

**Haskell does:** The implementation uses a more nuanced model: it computes density bounds (lowerBound, upperBound) within a Genesis window, where 'known' density corresponds to upperBound == lowerBound (potentialSlots == 0), which happens when hasBlockAfter is True (i.e., the latest known slot >= firstSlotAfterGenesisWindow) OR the peer is idling with no trailing unknown slots. When the peer hasn't caught up, unkn

**Delta:** The spec describes a simple binary known/unknown based on n=m equality. The implementation uses a continuous density bounds model (lower/upper) clipped to a Genesis window, with special handling for: (1) peers with blocks after the Genesis window (potentialSlots=0, effectively 'known'), (2) the offersMoreThanK qualification threshold, (3) skipping peers with no headers at all, and (4) idling state. The 'known' condition is effectively potentialSlots == 0 rather than a direct tip comparison.

**Implications:** Python implementation must replicate the full density bounds computation including: Genesis window clipping via splitAtSlot, the hasBlockAfter check, potentialSlots/unknownTrailingSlots calculation, the offersMoreThanK guard using SecurityParam k, and the idling flag. A naive n==m check would be insufficient.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 48. b6bf60a2

**Era:** shelley

**Spec says:** The stake distribution is computed by composing the address delegation relation (payment addresses → stake addresses) and the stake pool delegation relation (stake addresses → stake pools), then aggregating all coins from UTxO outputs whose payment addresses map to each stake pool via this composed relation. The result includes ALL registered stake pools and their aggregate stake.

**Haskell does:** The Haskell implementation filters active delegations to only include credentials that (1) exist in the rewards map AND (2) delegate to a pool that exists in psStakePools. It also incorporates reward account balances into the stake computation (stakeRelation = aggregateUtxoCoinByCredential which merges UTxO-derived stake with reward balances), and includes pointer address resolution via ptrs'. The

**Delta:** Three divergences: (1) The spec does not mention filtering delegations by whether the credential is in the rewards map or the pool is registered — the Haskell impl requires both conditions (activeDelegs filter). (2) The spec mentions only UTxO coin aggregation, but the implementation also adds reward account balances to the stake relation. (3) The spec does not mention pointer address resolution, but the implementation resolves pointer addresses via ptrs' when aggregating UTxO coins by credentia

**Implications:** A Python implementation must: (1) filter active delegations to only credentials present in the rewards map delegating to registered pools, (2) include reward balances in the stake computation alongside UTxO-derived stake, (3) resolve pointer addresses when mapping UTxO outputs to stake credentials, and (4) ensure all registered stake pools appear in the output (even with zero stake). Omitting any of these will produce incorrect stake distributions.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 49. be4a8635

**Era:** shelley

**Spec says:** The EPOCH transition covers four distinct events: (A) taking a stake distribution snapshot at epoch beginning, (C) starting a new epoch, (D) taking snapshots of stake pool performance, fee pot, and decayed deposit values at epoch end, and (G) distributing rewards.

**Haskell does:** The Haskell implementation combines all these events into a single epochTransition function that additionally handles Conway-era governance: extracting DRep pulsing state, applying ratification results (enactment and expiration of governance actions), returning proposal deposits, updating committee/constitution/protocol parameters from EnactState, and incrementing the dormant epoch counter. The go

**Delta:** The spec description of EPOCH lists four high-level events (A, C, D, G), but the Conway-era Haskell implementation adds significant governance processing: DRep pulser extraction, ratification state application (rsEnacted/rsExpired), proposal deposit returns, GovState updates (committee, constitution, pparams rotation, future pparams reset), and dormant epoch counter updates. These are Conway-specific extensions not captured in the original EPOCH spec description.

**Implications:** A Python implementation must handle not only the four classical epoch boundary events but also the full Conway governance epoch processing. Missing the governance enactment/expiration logic, proposal deposit returns, or pparams rotation would produce incorrect epoch transitions in the Conway era. The applyEnactedWithdrawals and proposalsApplyEnactment functions are critical and need faithful reimplementation.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 50. bfe0c113

**Era:** multi-era

**Spec says:** If the slot is in the next era, the HFC calls a user-provided CrossEraForecaster function. The HFC fully offloads the task of determining safe cross-era forecast ranges to the user.

**Haskell does:** In forecastAcrossShelley, when the slot is in the next era but within maxFor, it calls the current era's ledgerViewForecastAt (Shelley's own forecaster) and then translates the result via translateLedgerView. If the underlying Shelley forecaster fails, it calls 'error' (a partial function causing a crash) rather than returning a proper error. The comment notes that SL.futureLedgerView imposes its 

**Delta:** The spec says the HFC delegates cross-era forecasting to a user-provided function, but the implementation actually reuses the current era's own forecaster and translates the result, with a partial 'error' call if the inner forecaster fails. This means: (1) the cross-era forecast is not truly an independent user-provided function but a composition of within-era forecast + translation, and (2) there is no graceful error handling if the inner forecast's bounds are violated — it crashes with 'error'

**Implications:** The Python implementation must: (1) replicate the composition pattern of calling the current era's forecaster then translating, rather than expecting a standalone cross-era forecast function. (2) Be aware that the maxFor bound computed by crossEraForecastBound gates access, so the inner forecaster 'should' never fail — but if it does, behavior diverges from clean error handling. (3) The crossEraForecastBound function combines ledger tip, era boundary, and both eras' stability windows to compute 

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 51. c0146bb5

**Era:** shelley

**Spec says:** The EPOCH rule decomposes pstate into (poolParams, fPoolParams, retiring) and constructs pstate' = (poolParams ∪override fPoolParams, ∅, retiring) before passing to POOLREAP. Future pool parameters are adopted explicitly before the POOLREAP transition. The NEWPP transition is used with signal pp_new = votedValue(pup, pp, Quorum) to update protocol parameters.

**Haskell does:** The Haskell implementation does NOT perform the explicit future pool parameter adoption step (poolParams ∪override fPoolParams, ∅, retiring) before calling POOLREAP. Instead, it passes the certState directly to POOLREAP and relies on the POOLREAP rule itself (or a sub-rule) to handle future parameter adoption internally. Additionally, the Haskell code uses UPEC (Update Proposal Evaluation and Conf

**Delta:** Three divergences: (1) Future pool parameter adoption (poolParams ∪override fPoolParams) is NOT done as a separate step before POOLREAP in the implementation - it's either folded into POOLREAP or handled differently. (2) NEWPP is replaced by UPEC for protocol parameter updates. (3) An additional deposit obligation recomputation step (utxosDeposited = totalObligation) is performed after UPEC that is not in the spec. The PoolreapState wrapper bundles utxoSt, chainAccountState, and full certState r

**Implications:** For the Python implementation: (1) We need to decide whether to follow the spec (explicit future pool param adoption before POOLREAP) or the implementation (let POOLREAP handle it). Following the spec is safer for conformance testing. (2) We must implement UPEC rather than NEWPP if targeting the actual ledger behavior. (3) The deposit recomputation step (totalObligation) must be included to maintain the invariant utxosDeposited == obligationCertState. (4) The construction of ls' happens at a dif

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 52. c1b72f07

**Era:** shelley

**Spec says:** T is the total amount of ada in circulation at the beginning of the epoch. It is used in the monetary expansion equation min(η, 1) · ρ · (T∞ − T), where T∞ − T represents remaining ada for future distribution, ensuring exponentially decreasing rewards over time.

**Haskell does:** No implementing code was found for the definition of T itself. However, the Haskell test 'rewardsBoundedByPot' generates totalLovelace = undelegatedLovelace + fold(stake) and passes it to mkRewardAns, which uses it as the circulation parameter. The test verifies that total distributed rewards never exceed the rewardPot.

**Delta:** The spec defines T as ada in circulation at epoch start used in the monetary expansion formula min(η,1)·ρ·(T∞−T). The Haskell test does not directly test the monetary expansion formula or the T parameter's role in computing the rewards pot; instead it tests a downstream invariant that total rewards distributed ≤ rewardPot. The computation of rewardPot from T via the expansion formula is not tested here.

**Implications:** The Python implementation must: (1) correctly compute T as the sum of all ada in circulation (delegated + undelegated) at epoch boundary, (2) use T in the expansion formula to derive the rewards pot, and (3) ensure that the sum of all individual rewards never exceeds the computed rewards pot. We need tests for both the pot computation from T and the bounded-rewards invariant.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 53. c3f7ac46

**Era:** shelley

**Spec says:** Shelley defines exactly six certificate types: (1) Stake address registration, (2) Stake address de-registration, (3) Delegation, (4) Stake pool registration, (5) Stake pool retirement, and (6) Operational key certificate. The first five are posted to the blockchain; the sixth is presented when used.

**Haskell does:** The ConwayDelegCert type defines four constructors: ConwayRegCert (registration with optional deposit), ConwayUnRegCert (de-registration with optional deposit), ConwayDelegCert (delegation to a Delegatee which can be a pool, DRep, or both), and ConwayRegDelegCert (combined registration and delegation with required deposit). Pool registration, pool retirement, and operational key certificates are h

**Delta:** Three key divergences: (1) Conway adds ConwayRegDelegCert (combined register+delegate) which does not exist in Shelley. (2) Registration and de-registration certificates carry an optional Coin deposit field (StrictMaybe Coin) not mentioned in the Shelley spec. (3) Delegation targets a 'Delegatee' type that can represent delegation to a DRep or combined pool+DRep delegation, reflecting Conway governance features beyond Shelley's pool-only delegation. Pool registration, pool retirement, and operat

**Implications:** Our Python implementation must: (1) Model both Shelley-era and Conway-era certificate types, understanding that ConwayDelegCert is an evolution of Shelley's simpler model. (2) Handle the optional deposit field on registration/de-registration certificates. (3) Support the Delegatee type with its multiple delegation targets (pool, DRep, pool+DRep). (4) Implement ConwayRegDelegCert as a Conway-specific addition. (5) Ensure pool registration, pool retirement, and operational key certificates are mod

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 54. c40872be

**Era:** multi-era

**Spec says:** The decentralization parameter `d` cannot change within the stability window. If it did, honest overlay headers could become invalid because the overlay schedule computed with the reduced `d` might differ from the schedule computed with the unreduced `d`, leading to false negatives for honest headers. The influence of `d` on overlay slot determination is non-monotonic, so even restricting `d` to o

**Haskell does:** The OVERLAY transition rule implementation takes `dval` (the decentralization parameter) as an input from the environment (`OverlayEnv`) and uses it directly in `lookupInOverlaySchedule` to determine whether a slot is an overlay slot, an active genesis key slot, or a free PRAOS slot. The code itself does not enforce the invariant that `d` cannot change within the stability window — this constraint

**Delta:** The spec describes a critical invariant about `d` stability that is enforced by the protocol's parameter update mechanism (PPUP/NEWPP rules and the epoch boundary), not by the OVERLAY transition rule directly. The Haskell OVERLAY code consumes `d` but does not validate that `d` has not changed within the stability window. This is a design-level constraint enforced elsewhere, not a gap in the OVERLAY rule per se, but it means the OVERLAY rule is correct only under the assumption that the caller p

**Implications:** For a Python implementation: (1) The OVERLAY equivalent must accept `d` from the environment and use it in overlay schedule lookup, matching the Haskell code. (2) The invariant that `d` does not change within the stability window must be enforced at the epoch boundary / parameter update level, not inside the overlay transition. (3) Tests should verify that the overlay schedule classification is consistent when `d` is held constant, and that changing `d` can indeed cause slot classification to fl

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 55. c4f1343a

**Era:** shelley

**Spec says:** The monetary expansion contribution is min(η, 1) · ρ · (T∞ − T), where η is the ratio of blocks produced to expected blocks. For Ouroboros Praos, expected blocks = slots_per_epoch × active_slot_coefficient f. T∞ is the max supply (45×10^9 ada) and T is current circulation.

**Haskell does:** The implementation computes deltaR1 = floor(min(1, eta) * ρ * reserves), where reserves = T∞ − T (i.e., it uses reserves directly, not T∞ − T explicitly). Critically, when the decentralization parameter d ≥ 0.8, eta is hardcoded to 1 regardless of actual block production. Also, expectedBlocks = floor((1 - d) * activeSlotVal(asc) * slotsPerEpoch), which factors in the decentralization parameter d —

**Delta:** Two deviations: (1) When d ≥ 0.8 (highly centralized), eta is forced to 1 regardless of actual block production ratio, meaning monetary expansion always proceeds at full rate. (2) The expected blocks formula includes a (1-d) factor, so only non-federated slots contribute to the expected block count. The spec's description of expected blocks as 'slots_per_epoch × f' omits the (1-d) factor. Additionally, the result is floored via rationalToCoinViaFloor (truncation toward zero).

**Implications:** Python implementation must: (1) apply the d ≥ 0.8 override setting eta=1, (2) compute expectedBlocks as floor((1-d) * activeSlotVal(asc) * slotsPerEpoch), (3) use floor (truncation) when converting the rational monetary expansion to Coin, (4) compute reserves as maxSupply - circulation (the 'circulation' function in Haskell accounts for treasury, reserves, fees, deposits, and rewards).

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 56. c6d5c866

**Era:** shelley

**Spec says:** Every epoch, monetary expansion contribution = min(η, 1) · ρ · (T∞ − T), where η = blocks_made / expected_blocks. Expected blocks for Praos = slots_per_epoch × active_slot_coefficient f. T∞ is the max supply (45×10⁹ ada), and T is current circulation.

**Haskell does:** The implementation computes deltaR1 = floor(min(1, η) · ρ · reserves), where reserves = T∞ − T (reserves, not maxSupply directly). Expected blocks = floor((1 - d) · activeSlotVal(asc) · slotsPerEpoch), which factors in the decentralization parameter d. When d >= 0.8, η is forced to 1 (bypassing the ratio entirely). The monetary expansion is applied to reserves (not maxSupply minus circulation comp

**Delta:** Three differences: (1) The spec says expected_blocks = slots_per_epoch × f, but the implementation multiplies by (1-d) to account for decentralization, so expected_blocks = floor((1-d) · f · slotsPerEpoch). (2) When d >= 0.8, η is hardcoded to 1, which the spec does not mention. (3) The spec describes the formula in terms of T∞ − T, while the code uses reserves directly from the accounting state (which should equal T∞ − T but is tracked as a separate ledger field).

**Implications:** Python implementation must: (1) include the (1-d) factor in expected blocks calculation, (2) implement the d >= 0.8 → η=1 override, (3) use reserves from ledger state directly rather than computing T∞ − T, and (4) use floor rounding (rationalToCoinViaFloor) for deltaR1.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 57. c843241b

**Era:** multi-era

**Spec says:** Under Ouroboros Genesis, a syncing node must connect to a sufficiently large number of upstream peers and must refuse to make chain selection decisions if that peer quota is not reached. When syncing, prefix selection will always pick the honest chain at every intersection provided it can see it. The key risk is eclipse attacks during syncing where an adversary feeds k blocks from an adversarial c

**Haskell does:** The Haskell test prop_longRangeAttack explicitly tests Praos behavior (not Genesis) and asserts that the honest chain is NOT selected (i.e., the long-range attack succeeds under Praos). The test comment says 'This is the expected behaviour of Praos to be reversed with Genesis. But we are testing Praos for the moment.' The negation `not . selectedHonestChain` confirms this is testing the vulnerabil

**Delta:** The Haskell test verifies that Praos is VULNERABLE to long-range attacks (honest chain is not selected), serving as a baseline/regression test. Genesis mitigation (peer quota enforcement, refusing chain selection without sufficient peers) is not yet implemented or tested. The spec describes the Genesis solution but the test only validates the Praos failure mode.

**Implications:** Our Python implementation should test both: (1) that without Genesis protections (Praos mode), a long-range attack succeeds (adversary chain adopted), matching the Haskell test; and (2) that with Genesis protections enabled (peer quota enforcement), the honest chain is selected and the attack fails. We must be careful to model both the block tree with an alternative adversarial chain and the peer schedule that simulates a long-range attack pattern.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 58. c9c58838

**Era:** multi-era

**Spec says:** The Follower type provides four operations: followerInstruction (non-blocking, Maybe), followerInstructionBlocking (blocking), followerForward (list of points, returns Maybe Point), and followerClose. The spec description does not mention specific behavioral details beyond the basic API.

**Haskell does:** The Haskell implementation adds several important behavioral semantics beyond the basic API: (1) followerClose is idempotent - after closing, all other operations throw ClosedFollowerError; (2) followerForward must be given points in order of preference and moves to the first point on the current chain; (3) after a successful followerForward, the first followerInstruction will be a RollBack to tha

**Delta:** The Haskell implementation specifies critical behavioral invariants not captured in the extracted spec: (a) idempotent close with ClosedFollowerError on subsequent operations, (b) followerForward uses preference ordering and the next instruction after forward is always a RollBack, (c) immutable-part followers never see rollbacks, (d) Functor instance is derived allowing mapping over the block component type 'a'.

**Implications:** Python implementation must: (1) implement idempotent close() that raises ClosedFollowerError on subsequent calls to any method, (2) ensure followerForward processes points in order and returns the first match on the current chain, (3) guarantee the RollBack-after-forward invariant, (4) implement the Functor-like fmap capability over the block component type, (5) ensure followers in the immutable portion never receive rollback instructions.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 59. cdd4df15

**Era:** byron

**Spec says:** The EBB header is a 5-element CDDL array with fields: protocolMagic (u32), prevBlock (blockid), bodyProof (hash), consensusData (ebbcons), extraData ([attributes]). The bodyProof is described generically as 'a hash serving as proof of the block body contents'. The extraData is '[attributes]' — an array of attributes. The consensusData is 'ebbcons' without further detail on its internal structure i

**Haskell does:** The implementation encodes the 5-element structure but with several notable specifics: (1) bodyProof is always hardcoded as the CBOR-serialized hash of an empty list `([] :: [()])`, meaning the body is always assumed to be an empty slot leader schedule. (2) consensusData is encoded as a 2-element list containing epoch number and chain difficulty. (3) extraData is a 1-element list containing a 'gen

**Delta:** Three divergences: (a) The bodyProof is not computed from actual body contents but is always the hash of an empty list — this is a semantic simplification/assumption not visible in the spec. (b) The extraData genesisTag logic (key 255 -> 'Genesis' string for non-zero epoch genesis blocks, empty map otherwise) is an implementation-specific convention not described in the CDDL spec rule. (c) The prevBlock field uses an Either type to distinguish genesis hash from regular block hash, which is an im

**Implications:** For Python implementation: (1) The bodyProof must be computed as the CBOR hash of an empty list serialized as CBOR — not from any actual body data. Use `hash(cbor_encode([]))`. (2) The extraData encoding must replicate the genesisTag logic: if the previous block is a genesis hash and epoch > 0, include `{255: b'Genesis'}` in the attributes map; otherwise use an empty map. (3) The prevBlock field must handle the genesis block case where the previous hash comes from the genesis block hash rather t

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 60. ced253d3

**Era:** multi-era

**Spec says:** When the clock moves backward, the node must rollback (potentially to a strictly smaller chain) by re-initialising the chain DB from scratch, because the ledger DB does not support such rollback directly. Blocks previously marked immutable may no longer be truly immutable.

**Haskell does:** No implementing code was found. The spec describes a complex recovery mechanism involving chain DB re-initialization on clock regression, but no corresponding Haskell implementation was provided for analysis.

**Delta:** Cannot verify whether the described re-initialization logic, immutability reconsideration, and backward-clock rollback are actually implemented. The spec outlines a critical safety requirement with no visible implementation.

**Implications:** For the Python implementation: (1) We must implement a mechanism to detect backward clock movement and trigger chain DB re-initialization rather than relying on standard ledger rollback. (2) We must handle the case where previously immutable blocks become mutable again. (3) This is a critical security concern -- without proper handling, an attacker could exploit clock skew to get future blocks accepted permanently. (4) The absence of reference implementation code means we must rely solely on the

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 61. d0062b37

**Era:** shelley

**Spec says:** For non-active OBFT slots (the (1-f) fraction where f is the active slots coefficient), no node shall produce a block — neither old core nodes nor stake pool nodes.

**Haskell does:** The Haskell test expectedCannotForge checks that the CannotForge reason is specifically PBftCannotForgeThresholdExceeded, returning True only for that variant and False for all others. No implementing production code was provided to verify the slot-level enforcement logic itself.

**Delta:** No implementing code was found for the slot-level active/non-active determination and enforcement. The Haskell test only checks the CannotForge error variant (PBftCannotForgeThresholdExceeded) but does not directly test the (1-f) slot fraction logic or explicitly distinguish between core nodes and stake pool nodes as the spec requires.

**Implications:** The Python implementation must: (1) implement the active slot coefficient-based slot selection that determines which OBFT slots are active vs non-active, (2) enforce that no block is produced in non-active slots regardless of node type, and (3) produce a specific CannotForge error (equivalent to PBftCannotForgeThresholdExceeded) when forging is attempted in such slots. Without the production code, we must derive the slot selection logic from the spec and ensure both core nodes and stake pool nod

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 62. dd982c2b

**Era:** shelley

**Spec says:** During the decentralization transition, for any slot designated as an OBFT slot (one of the d * n_s randomly selected slots in the epoch), no stake pool node shall create a block, even if it was elected as a Praos slot leader for that slot. The Praos leader schedule is overridden for OBFT slots.

**Haskell does:** The Haskell code defines an OBftSlot data type with two constructors: NonActiveSlot (no one leads) and ActiveSlot (a specific genesis key holder leads). The type only models which genesis key is active or whether the slot is non-active — it does not explicitly encode the enforcement logic that prevents stake pool nodes from creating blocks in OBFT slots. The actual enforcement (checking whether a 

**Delta:** The provided code is only the data type definition for OBftSlot. It distinguishes between NonActiveSlot and ActiveSlot (with a genesis key hash), but the critical enforcement rule — that stake pool nodes must NOT forge blocks for OBFT slots — is not visible in this snippet. The spec rule is about enforcement behavior, while the code shown is only the classification data type. The actual filtering/rejection logic is missing from the provided code.

**Implications:** In the Python implementation, we need to: (1) Define an equivalent OBftSlot type with NonActiveSlot and ActiveSlot variants, (2) Critically, implement the enforcement logic that checks whether a given slot is an OBFT slot and, if so, rejects any block produced by a stake pool (non-genesis) node. We must not rely solely on the data type — we must also implement the slot overlay schedule computation (selecting d * n_s slots per epoch) and the block validation check that a Praos leader cannot forge

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 63. e01bc5ee

**Era:** shelley

**Spec says:** The leader eligibility check is ℓ < 1 - (1-f)^σ, equivalently (1/(1-ℓ)) < exp(-σ · ln(1-f)). The leader value ℓ is derived from the VRF output, f is the active slot coefficient, and σ is relative stake.

**Haskell does:** The implementation has two special cases diverging from the pure mathematical formula: (1) When activeSlotVal f == maxBound (i.e., f=1), it always returns True since ln(1-f) is undefined. (2) It uses taylorExpCmp with only 3 iterations to approximate the exponential comparison, and when MaxReached (i.e., the Taylor expansion is inconclusive after 3 terms), it returns False (conservative: node does

**Delta:** Three divergences: (1) f=1 degenerate case always succeeds - not in spec. (2) Taylor approximation with only 3 terms plus conservative MaxReached→False policy means some borderline-eligible leaders will be incorrectly rejected. (3) When certNat == certNatMax, the code clamps 1/(1-ℓ) to certNatMax instead of infinity, which could theoretically cause a false negative for a node that should always lead (ℓ=1 means the VRF output is maximal).

**Implications:** Python implementation must replicate: (1) the f=1 special case returning True, (2) the Taylor expansion comparison with exactly 3 iterations and the same conservative tie-breaking (MaxReached→False, ABOVE→False, BELOW→True), (3) the same fixed-point arithmetic precision (FixedPoint type), and (4) the certNat==certNatMax clamping behavior. Using arbitrary-precision or floating-point math instead of matching the Taylor/fixed-point approach will produce different results on boundary cases.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 64. e4c8f8da

**Era:** multi-era

**Spec says:** The type family SelectView maps a protocol type p to hdrVwCS, used for chain selection via Ord. This is often BlockNo.

**Haskell does:** No implementing code was found to analyze.

**Delta:** Cannot verify that the Haskell implementation correctly defines SelectView as a type family mapping to BlockNo for the concrete protocol instantiations, nor that Ord on the resulting type is used consistently for chain selection.

**Implications:** The Python implementation must define a SelectView equivalent (likely a function or type alias) that projects headers to a comparable chain-selection view (typically BlockNo). The Ord-based comparison must be the sole mechanism for chain selection preference. Without reference Haskell code, we must rely on the spec to ensure our implementation uses BlockNo comparison for standard protocols and supports alternative SelectView types for custom protocols.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 65. e8017b77

**Era:** shelley

**Spec says:** The EPOCH rule decomposes pstate into (poolParams, fPoolParams, retiring), computes pstate' = (poolParams ∪override fPoolParams, ∅, retiring) to adopt future pool parameters before POOLREAP, then passes pstate' into the POOLREAP transition. The spec has explicit pool parameter adoption (merging future pool params and clearing fPoolParams) as a distinct step within the EPOCH rule itself.

**Haskell does:** The Haskell implementation does NOT perform the explicit pstate' = (poolParams ∪override fPoolParams, ∅, retiring) computation within the epochTransition function. Instead, it passes the certState directly to POOLREAP without this intermediate step. The pool parameter adoption (merging fPoolParams into poolParams) is presumably handled inside the POOLREAP sub-rule or elsewhere in the era-specific 

**Delta:** 1) Pool parameter adoption (fPoolParams merge): The spec performs this explicitly between SNAP and POOLREAP in the EPOCH rule. The Haskell code delegates this to the POOLREAP sub-rule or handles it implicitly. 2) Protocol parameter updates: The spec uses votedValue(pup, pp, Quorum) followed by NEWPP. The Haskell code uses a single UPEC rule that consolidates both steps. 3) Deposit recalculation: The Haskell code explicitly recomputes utxosDeposited = totalObligation after all transitions, which 

**Implications:** For the Python implementation: (1) We must decide whether to follow the spec's explicit fPoolParams adoption step or the Haskell approach of delegating it. Following the spec is cleaner and more auditable. (2) We need to understand whether UPEC is equivalent to votedValue+NEWPP or if behavior differs. (3) The deposit recomputation at the end of the epoch transition is a defensive measure in Haskell; we should decide whether to replicate it or trust the sub-rules. (4) NonMyopic field needs to be 

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 66. ea8687ac

**Era:** multi-era

**Spec says:** Comparing two anchored fragments proceeds by four cases based on emptiness, with the precondition that fragments must intersect. Case 4 (both non-empty) compares the two most recent headers using the consensus protocol chain selection API.

**Haskell does:** The Haskell implementation adds an optimization branch: when 'Peras weights' are non-empty (isEmptyPerasWeightSnapshot returns false), it bypasses the four-case analysis entirely and instead computes the intersection of the two fragments, extracts suffixes, and compares using a weightedSelectView that incorporates Peras weights. The spec's four-case logic only runs when Peras is disabled. Addition

**Delta:** The implementation has a secondary code path (Peras-weighted comparison) not described in the spec. When Peras weights are active: (1) the four-case analysis is skipped, (2) comparison uses weighted select views over suffixes from the intersection point rather than comparing tips, and (3) the precondition is enforced via a runtime error ('error') rather than assertWithMsg. This means the spec's 'prefer extension' rule (cases 2/3) is not applied when Peras weights are active — instead, weighted s

**Implications:** A Python implementation following only the spec will not handle the Peras-weighted case. If Peras weights are irrelevant (e.g., always empty/disabled), the four-case spec logic suffices. For Case 4 (both non-empty), the Python implementation must use selectView on the tip headers and compare them using the consensus protocol's ordering. The precondition (fragments must intersect) must be validated. The Peras branch can be deferred unless Peras protocol support is needed.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 67. ec776307

**Era:** multi-era

**Spec says:** A candidate chain is preferred over the current chain if (1) it is longer than the current chain, and (2) the intersection point is no more than k blocks away from the tip of the current chain. This is a pairwise comparison: candidate vs. current chain.

**Haskell does:** The implementation checks ALL pairs of chains (not just candidate vs current), and declares a consensus failure only when BOTH forks from the intersection exceed k blocks (i.e., forkLen tip1 > k AND forkLen tip2 > k). This is a multi-chain consensus condition check rather than a simple binary chain-preference rule. A single chain exceeding k from the intersection is considered recoverable.

**Delta:** Three divergences: (1) The spec describes a binary preference rule (candidate vs current), but the Haskell code checks all pairwise combinations of chains, acting as a global consensus health monitor. (2) The spec says the intersection must be no more than k blocks from 'our tip' (one chain), but the code requires BOTH chains to exceed k from the intersection before declaring failure - meaning a fork where only one side exceeds k is tolerated. (3) The spec uses chain length comparison for prefer

**Implications:** The Python implementation must decide whether to implement: (a) the spec's simple binary chain preference rule, or (b) the Haskell's multi-chain consensus monitoring approach. If implementing the spec, chain selection should compare lengths and check rollback depth from our tip only. If matching Haskell behavior, both fork lengths from the intersection must exceed k for a failure. The asymmetry in the Haskell code (tolerating one-sided long forks) is a deliberate design choice not captured in th

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 68. ec841801

**Era:** multi-era

**Spec says:** The type family 'CodecConfig :: B→*' maps a block type 'b' to its codec configuration type 'codecc', used for serialisation and deserialisation. This ensures each block type has an associated codec configuration that governs how data is serialised/deserialised.

**Haskell does:** No implementing Haskell code was provided for the CodecConfig type family mapping itself. However, the Haskell test suite exercises this via roundTripAlonzoCommonSpec which calls roundTripAlonzoEraTypesSpec and roundTripShelleyCommonSpec to verify round-trip serialisation/deserialisation for all era-specific types.

**Delta:** No implementation code available for direct comparison. The spec defines a type-level mapping (CodecConfig :: B→*) while the Haskell tests validate the contract indirectly through round-trip serialisation tests for Alonzo and Shelley era types. Without the Python codec implementation, we cannot verify structural alignment.

**Implications:** The Python implementation must: (1) define a codec configuration type/class for each block type (era), (2) ensure that every serialisable type can round-trip through CBOR encode/decode using the appropriate codec config, (3) cover both Shelley-common types and Alonzo-era-specific types.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 69. f017d404

**Era:** multi-era

**Spec says:** The Forecast type has a `forecastAt :: WithOrigin SlotNo` anchor and a `forecastFor :: SlotNo -> Except OutsideForecastRange (Ticked a)` function with the precondition that `At s >= forecastAt`.

**Haskell does:** No implementing Haskell code was found for analysis.

**Delta:** No implementation to compare against; the spec defines a data type with a precondition that must be enforced by any implementation.

**Implications:** The Python implementation must: (1) represent the Forecast type with an anchor slot (WithOrigin SlotNo) and a forecast function, (2) enforce or document the precondition that the queried slot is >= forecastAt, (3) return either a Ticked value or an OutsideForecastRange error, (4) handle the WithOrigin type (which can be Origin or At slot).

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 70. f289e74c

**Era:** shelley

**Spec says:** The hash of the VRF verification key H(vk_VRF) is included in the stake pool registration certificate. During leader election, the VRF key pair is used to prove a pool won its private lottery for a given slot.

**Haskell does:** The doValidateVRFSignature function performs a multi-step validation: (1) looks up the pool's registered VRF key hash from the pool distribution, (2) compares the registered VRF key hash (vrfHKStake) against the hash of the VRF verification key presented in the block header (vrfHKBlock), (3) verifies the VRF certificate against the slot and epoch nonce, (4) checks the VRF leader value against the 

**Delta:** The implementation enforces four distinct failure modes (VRFKeyUnknown, VRFKeyWrongVRFKey, VRFKeyBadProof, VRFLeaderValueTooBig) that are not explicitly described in the spec. The spec also does not mention the inputs to the VRF (slot + eta0 epoch nonce) or the leader nat value comparison against stake fraction and active slot coefficient f.

**Implications:** The Python implementation must replicate all four validation checks in sequence: (1) pool lookup in distribution, (2) VRF key hash comparison, (3) VRF certificate verification with mkInputVRF(slot, eta0), (4) leader nat value check against sigma and f. Each must produce the corresponding error type on failure.

**Our status:** Matches Haskell (m7.3.9a): `do_validate_vrf_signature` (Praos.hs:576-606) raises `VRFKeyUnknown`, `VRFKeyWrongVRFKey`, `VRFKeyBadProof` and `VRFLeaderValueTooBig` in that order, with Haskell's fields; each of the four is compared with the error Haskell printed on 1,000 gen-header samples (`gen-header-crafted`, edits `cold_key_other_counter_kept`, `vrf_key_other`, `nonce_other`, `active_slot_coeff_1_100`). Evidence on a real chain (m7.3.9b): all 161 headers of a six-epoch Conway chain Haskell's `db-synthesizer` forged pass these checks against the per-epoch `PoolDistr` (equal to the oracle's `protocolLedgerView` at every header's slot), and the replay's mutation checks (pool removed, foreign VRF key hash, relative stake 10^-12, no nonce rotation) reject with `VRFKeyUnknown`, `VRFKeyWrongVRFKey`, `VRFLeaderValueTooBig` and `VRFKeyBadProof` (`tests/conformance/consensus/test_praos_header_replay.py`). On preview (wave R and R2) the replay of 31,253 real Conway headers rejects none. Live (M7.3.8c), a re-signed devnet header with a foreign VRF key or VRF output gets `VRFKeyWrongVRFKey` or `VRFKeyBadProof` from a Haskell 11.2.4 victim and from vibe; `VRFLeaderValueTooBig` (M7.3.8h) is live for Haskell, with vibe judged only at M7.7.13's pre-merge head 73bc1465; `VRFKeyUnknown` has no live case (its evidence is the crafted `cold_key_other_counter_kept` rows). Preprod (M7.3.9e) is held (VNODE-683). The checks are live on the ChainDB/LedgerDB apply path since M7.6.9d, and since M7.7.13 (VNODE-574, #360) the chain-sync client runs them too, before the fetch.

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 71. f3890042

**Era:** shelley

**Spec says:** T is the amount of ada in circulation at the beginning of the epoch for which rewards are being calculated, used in the formula min(η, 1) · ρ · (T∞ − T).

**Haskell does:** No implementing code was found for review.

**Delta:** Cannot verify whether the Haskell implementation correctly computes T as the total ada in circulation at epoch boundary, or whether it correctly uses T in the monetary expansion formula. The definition of 'ada in circulation' (whether it includes reserves, treasury, deposits, etc.) cannot be verified without code.

**Implications:** The Python implementation must carefully define T as total lovelace in circulation at the epoch boundary snapshot. This likely equals T∞ minus the reserves. The precise components (UTxO + rewards + treasury + deposits + fees) must be validated against the Shelley spec Section 5.5.3 and the actual ledger implementation to ensure T is computed consistently.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 72. fba4de28

**Era:** multi-era

**Spec says:** A shorter chain is never preferred over a longer chain. This is a stronger requirement than prefer-extension. It says nothing about chains of equal length (allowing tie-breaking rules like in Praos). Ouroboros Genesis violates this assumption but not prefer-extension.

**Haskell does:** The implementation in preferAnchoredCandidate has two branches: (1) when Peras weights are empty (standard mode), it delegates to preferCandidate which compares SelectView (block number-based chain ordering) - this respects never-shrink because SelectView comparison is based on block number which correlates with chain length. However, when comparing tip-to-tip via preferCandidate/selectView, the c

**Delta:** The Peras-weighted branch (otherwise clause) can prefer a shorter chain over a longer chain based on accumulated Peras voting weight on the suffix after the intersection point. This is an intentional violation of the never-shrink assumption, analogous to the Genesis rule mentioned in the spec. The standard (non-weighted) branch respects never-shrink because preferCandidate on SelectView respects block number ordering, but the comparison is technically on block number of the tip rather than chain

**Implications:** Python implementation must: (1) When Peras weights are empty/absent, ensure that chain selection never prefers a shorter chain - the standard SelectView comparison by BlockNo achieves this. (2) When Peras weights are present, correctly compute weighted views and allow shorter chains to win if they have sufficient weight. (3) Handle the edge cases: Empty vs Empty (EQ, no switch), non-empty vs Empty (no switch), Empty anchor vs candidate tip (switch only if tip differs from anchor point). (4) Equa

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 73. fbd956ab

**Era:** shelley

**Spec says:** For non-active OBFT slots, no block shall be considered valid by any node. Even if a block were produced for a non-active OBFT slot, all nodes must reject it as invalid. Non-active OBFT slots are OBFT slots not selected as active OBFT slots.

**Haskell does:** No implementing code was found for this rule.

**Delta:** The rule requiring rejection of blocks from non-active OBFT slots has no identified Haskell implementation to compare against. This could mean the logic is embedded in a broader block validation pipeline not yet located, or it is enforced implicitly through slot leader schedule filtering.

**Implications:** The Python implementation must explicitly validate that blocks produced in non-active OBFT slots are rejected during block validation. Without a reference implementation, the Python code must be built directly from the spec. Care must be taken to correctly classify OBFT slots as active vs non-active and to reject blocks from the latter category at the appropriate point in the validation pipeline.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## Consensus — Praos checks the KES signature before the VRF, though its own comment says the reverse

**Spec reference:** Babbage ledger formal spec, "Removal of the Overlay Schedule", the PRTCL rule (`vendor/cardano-ledger/eras/babbage/formal-spec/remove-overlay.tex`, `eq:prtcl`): the OCERT transition and `praosVrfChecks` are both premises. Shelley ledger formal spec, Overlay section (`vendor/cardano-ledger/eras/shelley/formal-spec/chain.tex`, the walk-through before `fig:ts-types:overlay`): "First we check the operational certificate with OCERT. Next, in the vrfChecks predicate, ..."

**Era:** Babbage, Conway (Praos)

**Spec says:** a header is valid when every premise holds. The premises of an inference rule have no order, so the spec does not say which failure is reported when several premises fail; the Shelley prose describes OCERT first.

**Haskell does:** `updateChainDepState` (`Ouroboros.Consensus.Protocol.Praos`, Praos.hs:470-497) runs `validateKESSignature` first (the KES window, the opcert's cold signature, the KES signature, the counter) and `validateVRFSignature` second, and reports the first failure. The comment above it lists "Validate the VRF checks" first. The TPraos eras (Shelley to Alonzo) do the opposite: `OVERLAY` runs `praosVrfChecks` (`Cardano/Protocol/TPraos/Rules/Overlay.hs:265`) before the `OCERT` sub-transition (`:282`).

**Delta:** the error priority. A Praos header with both a bad KES signature and a bad VRF proof is rejected with the KES error; a TPraos header with both is rejected with the VRF error.

**Implications:** vibe-node follows the code: `vibe.cardano.consensus.protocol.praos.update_chain_dep_state` runs the KES checks first. Haskell's verdicts on the 7,000 gen-header samples, whose `validate` also runs the KES check first (`Cardano/Tools/Headers.hs:85`), agree. Plan module 3.18 (TPraos headers) must use the VRF-first order.

**Our status:** Matches Haskell (m7.3.9a). On a Haskell-forged chain (m7.3.9b) the order is visible: with the issuer missing from the `PoolDistr`, its first header is rejected by the KES step's counter lookup (`NoCounterForKeyHashOCERT`), and only a later header, once its counter is in the state, by `VRFKeyUnknown` (`test_mutation_unregistered_pool`). The checks are live on the ChainDB/LedgerDB apply path since M7.6.9d, and since M7.7.13 (VNODE-574, #360) the chain-sync client runs them too, before the fetch.

**Discovered during:** M7.3.9a (VNODE-647)

---

## Consensus — Praos rejects an opcert counter more than one above the last one seen

**Spec reference:** Shelley ledger formal spec, the OCERT rule (`vendor/cardano-ledger/eras/shelley/formal-spec/chain.tex`, `eq:ocert` and its six predicate failures); unchanged by the Babbage spec.

**Era:** Babbage, Conway (Praos)

**Spec says:** `currentIssueNo oce cs hk = m` and `m <= n`; the failures are KESBeforeStart, KESAfterEnd, CounterTooSmall, InvalidSignature, InvalideKesSignature and NoCounterForKeyHash. A counter may jump by any amount. `currentIssueNo (stpools, genDelegs) cs hk` (`fig:ts-types:ocert`) falls back to 0 for a key in `stpools` or `genDelegs`.

**Haskell does:** `doValidateKESSignature` (Praos.hs:626-671) also requires `n <= m + 1` (`CounterOverIncrementedOCERT m n`), and its counter lookup falls back to 0 for a pool in the ledger view's `PoolDistr` (the pools in the epoch's stake distribution), with no genesis-delegate case. The check order is the KES window, the opcert signature, the KES signature, then the counter.

**Delta:** a header whose opcert counter is two or more above the last one seen is valid in the spec and invalid in Haskell. Haskell's `m + 1` is a `Word64` sum, so a last counter of `2^64 - 1` rejects even `n = 2^64 - 1`; the spec's naturals have no such case. A first header from a key in `stpools` or `genDelegs` but not in `PoolDistr` gets `NoCounterForKeyHashOCERT` in Haskell (the VRF check would reject it anyway, with `VRFKeyUnknown`, but the KES check runs first).

**Implications:** vibe-node implements Haskell's rule and lookup (`do_validate_kes_signature`). Haskell's `CounterOverIncrementedOCERT` verdicts on 2,000 gen-header samples (the `MutateCounterOver1` mutation and the `counters_empty` edit, where the pool starts at 0 and the certificate's counter is at least 10) agree, field for field, and so do its verdicts on 2,000 re-issued headers with counter `2^64 - 1` (`counter_word_max`: rejected; `counter_word_max_minus_1`: accepted).

**Our status:** Matches Haskell (m7.3.9a). m7.3.9b: the replay of a Haskell-forged six-epoch chain from `Origin` ends with the OCert counters db-analyser stored (the `PraosState` is equal byte for byte), and a state whose counter is one above the header's is rejected with `CounterTooSmallOCERT 1 0`. `CounterOverIncrementedOCERT` cannot be provoked on that chain without breaking the cold signature (every certificate there has issue number 0), so its evidence stays the gen-header vectors above. On preview (m7.3.9b, wave R) the same replay over 8,814 real Conway headers of epochs 1036-1039 rejects none, and the OCert counters (in the `PraosState`) at each of six later db-analyser snapshots are equal byte for byte. The spec-shaped `crypto/ocert.validate_ocert`, which had no `n <= m + 1` check (CRYPTO-10), is deleted, and its names are retired in `packages/vibe-cardano/tests/binary/test_forbidden_imports.py`. Live (M7.3.8c), re-signed devnet headers with the counter one below the last seen (`ocert_counter_minus1`) and two above it (`rs_ocert_n2`) get `CounterTooSmallOCERT` and `CounterOverIncrementedOCERT` from a Haskell 11.2.4 victim and from vibe. The checks are live on the ChainDB/LedgerDB apply path since M7.6.9d, and since M7.7.13 (VNODE-574, #360) the chain-sync client runs them too, before the fetch.

**Discovered during:** M7.3.9a (VNODE-647)

---


## Deliberate deviations (vibe-node vs Haskell)

The entries below come from the kept-divergence review of 2026-12-21 and are updated for Elder Millenial's [technology decisions of 2026-12-22](../../development/rework-plan.md#technology-decisions-2026-12-22). The status values are defined in the [gap analysis](../gap-analysis.md#deliberate-deviations-found-in-the-2026-12-21-review).

## Consensus — the forge fails closed when its leader-check stake is not the ledger's

**Spec reference:** Ouroboros Praos (the leader's relative stake from the stake distribution two epochs back); Shelley ledger spec, NEWEPOCH, SNAP and the reward update. Haskell (ouroboros-consensus 88ae3dbc): the forge's `getLedgerView` on the forker at `bcPrevPoint` (`ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel/Forge.hs:91-100`, `:325-352`), `checkIsLeader` and `meetsLeaderThreshold` reading `plvPoolDistr` (`ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos.hs:408-430`, `:541-561`). cardano-ledger 8af7a3a9: Conway `newEpochTransition` (`updateRewards` of `nesRu`, then EPOCH, `nesPd = ssStakeMarkPoolDistr (esSnapshots es0)`, `nesBprev = bcur`; `eras/conway/impl/src/Cardano/Ledger/Conway/Rules/NewEpoch.hs:168-187`); Conway `epochTransition` (SNAP at `Rules/Epoch.hs:289`, then POOLREAP `:292`, `applyEnactedWithdrawals` `:304`, `returnProposalDeposits` `:333`); the RUPD environment `RupdEnv bprev es` (`eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Tick.hs:260-275`, `Rules/Rupd.hs:109-143`); `startStep` (`Shelley/LedgerState/PulsingReward.hs:99-160`) and `mkPoolRewardInfo` (`Shelley/Rewards.hs:331-356`: a pool with no block made is `Left`, no reward); the genesis `nesBprev = BlocksMade mempty`, `nesRu = SNothing` (`Shelley/Transition.hs:429-449`); Shelley `newEpochTransition`, MIR before EPOCH (`Shelley/Rules/NewEpoch.hs:158-169`), which Babbage uses (`eras/babbage/impl/src/Cardano/Ledger/Babbage/Era.hs:96-98`).

**Era:** Babbage, Conway (Praos)

**Spec says:** a slot leader is elected with its relative stake in the distribution the ledger fixed for the epoch.

**Haskell does:** every slot, the forge reads `plvPoolDistr` of the ledger view forecast from the ledger state at `bcPrevPoint`, which is the ledger's own `nesPd` (or, across a boundary, the `ssStakeMarkPoolDistr` TICKF installs), and leads whenever `checkIsLeader` says so. There is no other source and no refusal.

**Delta:** none since M7.6.9d step 2. The forge's leader-check stake is `plvPoolDistr` of the hard fork forecast from the ledger state the ChainDB's forker gives at `bcPrevPoint`, as Haskell's (entry "the forge loop's ledger view is the forecast from the ledger state at bcPrevPoint"), so there is no other source to refuse. ~~From M7.3.16c (Elder Millenial's decision of 2026-12-26: skip a slot whenever its stake cannot come straight from the ledger state the node holds) until then, one gate, `NodeKernel.leader_stake_unproven(slot)`, let the forge lead only on the pool distribution of the one held `ExtLedgerState` (its epoch and the next one); every other slot ran `checkShouldForge` with a `checkIsLeader` that answered `Nothing` (`FailClosedLeaderProtocol`), traced `TraceNodeNotLeader` and warned once per epoch (`forge.FailClosed`). The reason was the legacy stake copy the kernel read from the second epoch after the held state: it had no reward accounting, the Arrow LedgerDB of an empty start held no genesis UTxO, and its boundary hook ran after the new epoch's first block, so even epoch 2 of a genesis start could differ from Haskell's `nesPd` once a transaction reached the chain before the first boundary.~~ The gate, `FailClosedLeaderProtocol`, the interim Praos leader protocol, the kernel's ledger view and the genesis seed are deleted.

**Implications:** none left. vibe-node leads in exactly the slots Haskell's `checkIsLeader` would let it, in every epoch of the forecast range, and still cannot forge with a stale stake: the stake is the ledger's own, as ChainSel applied the blocks (the epoch boundary's rewards included).

**Evidence:** `tests/conformance/consensus/test_cardano_initial_state_vectors.py` sections (4) and (5): the forecast from `pInfoInitLedger` gives each devnet pool Haskell's 1/3 below `maxFor = 3k/f` (300) and `OutsideForecastRange Origin 300 slot` from there; on the genesis-started `epoch-boundary/chain` the forecasts from Haskell's states at slots 1348 and 1898 give Haskell's whole `nesPd` of epochs 2, 3 and 4 (the oracle's `post.pd.cbor` for epoch 4), rewards included, so `test_sigma_at_epochs_3_and_4_of_a_genesis_start_is_haskells` passes and its registry entry (BHFC-7) is dropped. `packages/vibe-cardano/tests/node/test_kernel_ledger_view.py`: the forge's forecast over the node's own ChainDB, whose LedgerDB vibe replays from db-analyser's state at slot 0 across three epoch boundaries, equals Haskell's `nesPd` at the tip and Haskell's mark distribution in the next epoch.

**Status:** closed in M7.6.9d (step 2), with the seed (entry "an empty-DB start seeds the legacy stake copy from pInfoInitLedger") and the M7.3.16 milestone rows. The forecast's own residuals (one era at a time, no pre-Babbage era ledger) are the entry it now reads from.

**Discovered during:** M7.3.16b review (PR #282); built as M7.3.16c (VNODE-746)

---

## Consensus — Praos mode only: no Genesis mode, GSM, Peras behaviour, block-diffusion pipelining or checkpoint enforcement

**Spec reference:** Ouroboros Genesis paper; Haskell: ouroboros-consensus 5.5.0.0 Genesis components (ChainSync Jumping, Limit on Patience, the Genesis Density Disconnector, Limit on Eagerness), the GSM (`NodeKernel.hs:331-333`, `forkLinkedThread "NodeKernel.GSM"`, with `gsm/CaughtUpMarker` and `LedgerStateJudgement`), Peras cert and vote databases (`ChainDB/API.hs`, `ChainSel.hs`), `cdbTentativeHeader` pipelining (`ChainDB/Impl.hs`) and `CheckpointsMap`. `Cardano/Network/ConsensusMode.hs:29` makes `PraosMode` the default.

**Era:** all

**Spec says:** Genesis chain selection is a separate rule set for syncing nodes.

**Haskell does:** runs the GSM in every mode, and Genesis components when `ConsensusMode: GenesisMode`. The official mainnet configuration sets `GenesisMode`; the `cardano-testnet` template keeps `PraosMode`. Peras weights are empty in 11.2.4.

**Delta:** vibe-node implements Praos mode only. Since M7.3.19c the node runs the GSM as Haskell's Praos-mode node does (the `NodeKernel.GSM` thread, the `gsm/CaughtUpMarker`, the `LedgerStateJudgement` feeding the fetch mode, the snapshot delay and the chain-sync handles), and, since M7.7.17b, its peer selection writes the trusted-state signal the GSM waits for (entry "The GSM cannot reach CaughtUp before the trusted-state signal"). There is no LoE, no tentative headers and no checkpoint enforcement in the running node: the checkpoints file is read into `TopLevelConfig.checkpoints`, and `header_validation.validate_envelope` checks it (`validateIfCheckpoint`, m7.3.8a), but no live call site validates headers before m7.3.8b and the ChainDB cutover. Only the `PerasState` placeholder of `ExtLedgerState` and its CBOR exist.

**Implications:** steady-state Praos chain selection, which is what a Praos-mode devnet tests, is unchanged. Catch-up behaviour next to Genesis-mode peers differs (LoE, GDD/LoP disconnections). Per D1, a configuration that asks for `GenesisMode` is **refused loudly**, never silently run as Praos. Recheck if a release flips a default before the claim.

**Status:** *Genesis mode: in progress* (2026-12-29, M7.3.19, VNODE-783; the GSM runs in the node since M7.3.19c, VNODE-786). History: from 2026-12-21 this entry was kept by decision (NEW items in the rework plan), with the loud refusal required by D1. On 2026-12-29 Elder chose to implement `GenesisMode` as 11.2.4 runs it, because the official mainnet, preview and preprod configurations set it. The modules, the order and the evidence plan are on the [Genesis mode design](../../development/genesis-mode.md) page: the GSM (M7.3.19b/c), LoE in ChainSel (M7.6.10), the GDD (M7.3.20), LoP and the historicity check (M7.7.14), CSJ (M7.7.15), Devoted BlockFetch (M7.7.16), the trusted-state signal (M7.7.17) and big ledger peers (M7.7.18). **The loud refusal stays until M7.3.19e**, which first accepts GenesisMode only for `LocalRootsOnly` topologies (Elder's interim gate) and lifts it fully once M7.7.18 lands. Still kept by decision: Peras behaviour (weights are empty in 11.2.4), block-diffusion pipelining and checkpoint enforcement (NEW), and the rest of NET-15 (churn, the judgement monitors, the hot-peer demotion policy), which M7.3.19 records as a gap.

**Discovered during:** M7 kept-divergence review (2026-12-21)

## Consensus — The GSM cannot reach CaughtUp before the trusted-state signal

**Spec reference:** none. Haskell: the GSM's `isHaaSatisfied` is the kernel's `varOutboundConnectionsState` being `TrustedStateWithExternalPeers` (`vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel.hs:275`, :324-330), which diffusion writes through `updateOutboundConnectionsState` (`.../Ouroboros/Consensus/Node.hs:621-625`) from the outbound governor's association mode. `enterPreSyncing` waits for it (`.../Node/GSM.hs:281-288`). The snapshot delay reads the `HasBeenCaughtUp` the kernel records (`Node.hs:514`, :896-907; `NodeKernel.hs:318-323`, :488-496; `GSM.hs:575-605`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** a Praos-mode node whose established peers are all trusted (a LocalRootsOnly topology, or only bootstrap peers and trustable local roots while `TooOld`) gets `TrustedStateWithExternalPeers`, leaves `PreSyncing` for `Syncing` and reaches `CaughtUp` once its peers idle with no better candidate. It then writes the marker, delays its snapshots in the configured range (sticky) and judges `YoungEnough`. An Unrestricted node with no bootstrap peers is never trusted and stays in `PreSyncing`.
**Delta:** none in the GSM since M7.3.19c with M7.7.17b. vibe runs the same GSM thread over the same view (`node/kernel_gsm.py`: the initial state, the marker, `writeGsmState` and its record, the fetch mode's judgement, the chain-sync handles' callback). The kernel creates `var_outbound_connections_state` at `UntrustedState` and hands it to peer selection (`node/run.py` `_kernel_peer_selection`), whose governor writes it after every decision by Haskell's rule (M7.7.17b). What still differs is which peers are established, not the GSM: vibe's static connector dials every root, public roots included, where Haskell's governor holds off everything but bootstrap peers and trustable local roots while `TooOld`. That is the networking entry "the governor stand-in keeps the outbound-connections state from the connector's events".
**Implications:** none for the GSM. A LocalRootsOnly or all-trusted topology leaves `PreSyncing`, reaches `CaughtUp`, writes the marker and delays its snapshots as Haskell's does; an Unrestricted one without bootstrap peers stays in `PreSyncing` as Haskell's does. A topology that lists public roots beside bootstrap peers stays untrusted in vibe (the networking entry).
**Status:** closed for the GSM in M7.3.19c (VNODE-786) with M7.7.17b (VNODE-799, #369). Narrowed in M7.3.19c, when the GSM ran but nothing wrote its signal. Evidence: `packages/vibe-cardano/tests/node/test_kernel_gsm.py` (the stay in `PreSyncing` while untrusted, `Syncing` once the variable says `TrustedStateWithExternalPeers`, and `test_the_node_hands_the_kernels_outbound_state_to_the_governor`), `tests/node/test_haa_producer.py` (the governor's rule), `tests/node/test_chain_db_open.py::test_the_first_snapshot_delay_is_0_before_caught_up_and_drawn_after`. The live check, the `Consensus.GSM` event order beside a Haskell node on a LocalRootsOnly devnet, is still owed (VNODE-786).
**Discovered during:** M7.6.9d (VNODE-566), the boot through `open_chain_db` (first recorded as "The ChainDB never delays its snapshots: no GSM records CaughtUp"); renamed in M7.3.19c when the GSM was wired

---

## Consensus — header validation has no Byron `TipInfoIsEBB` rules

**Spec reference:** none (consensus). Haskell: `validateEnvelope` and `validateHeader` (ouroboros-consensus `HeaderValidation.hs:368-429`, `:514-542`), `BasicEnvelopeValidation (HardForkBlock xs)` (`HardFork/Combinator/Block.hs:237-279`), `ValidateEnvelope (HardForkBlock xs)` (`HardFork/Combinator/Ledger.hs:392-440`), Byron's `BasicEnvelopeValidation ByronBlock` (ouroboros-consensus-cardano `Byron/Ledger/HeaderValidation.hs:38-52`) and the Shelley `envelopeChecks` (`Shelley/Protocol/Praos.hs`, `Shelley/Ledger/Protocol.hs`).

**Era:** Byron (EBB rules)

**Spec says:** nothing; the envelope is a consensus construction.

**Haskell does:** within Byron, an EBB shares its block number with its predecessor and its slot with its successor (`TipInfoIsEBB`). Within every era, `additionalEnvelopeChecks` runs the era's own checks after the generic block-number, slot, previous-hash and checkpoint checks: for the Shelley-based eras, the major protocol version against `MaxMajorProtVer`, the header size and the block body size.

**Delta:** `consensus.header_validation` ports the generic checks, `validateHeader`/`revalidateHeader` and `HeaderStateHistory` in full, and the hard fork block's instances (`OneEraTipInfo`, `distribAnnTip`, the cross-era `succ` rule, `HardForkEnvelopeErrWrongEra`/`FromEra`, m7.3.8a). The per-era hook (`distribTopLevelConfig` and the Shelley `envelopeChecks`) landed with m7.3.8b; see the next entry. One piece is not there: the Byron `TipInfoIsEBB` rules. A Byron tip followed by a Byron header raises `ByronBlockNotSupported` instead of a verdict, and the Byron `AnnTip` disk codec is refused. A Byron tip followed by a Shelley header needs no Byron code, because Haskell expects `succ` across an era boundary. The crafted-mutation tests of the generic checks are supporting evidence only (the golden bytes and the real Haskell-adopted chain are not) until a Haskell header-validation oracle op runs (oracle image queue).

**Implications:** none for a node started from a Conway Mithril snapshot. Syncing Byron from genesis needs the Byron block (m7.4.27). No live call site validates headers with this code before the ChainDB cutover.

**Status:** Byron EBB paths kept (DEFER-LOW, m7.4.27, VNODE-584). Which part of M7.3.8 covers what: 3.8a the generic `HeaderValidation` and the HFC header instances; 3.8b (VNODE-645) the Praos envelope checks, the per-era hook and `verifyHeaderIntegrity`; 3.8c (VNODE-646) the block wrappers, `blockMatchesHeader`, the TPraos `verifyHeaderIntegrity` and `verifyBlockIntegrity`, over the body hash of M7.1.12a (VNODE-679); 3.8d (VNODE-747) Byron's `verifyHeaderSignature`, `verifyHeaderIntegrity`, `verifyBlockIntegrity` and `blockMatchesHeader` (`abobMatchesBody`, the body proof and its Merkle root), and the combinator's `blockMatchesHeader` for a Byron pair (next entry: "Byron block integrity"). All four parts are on main; `docs/status/m7.3.8.toml` records the module as merged (wave X) until the crafted headers are checked against a live 11.2.4 node. CPH-M1 (no body check on the receive path) stays open: the m7.7.9b block-fetch client calls `blockMatchesHeader` before `addFetchedBlock` and M7.4.22's BBODY runs the body size and hash checks, but neither is on the live path before the C2 cutover, so the finding closes when M7.6.9d merges, not in library form.

**Discovered during:** M7.3.8a (VNODE-570)

---

## Consensus — Byron block integrity: cardano-crypto's `CC.verify` is not libsodium's Ed25519, and the check leaves some fields unchecked

**Spec reference:** Byron blockchain spec, "Permissive BFT Header Processing" (step 4: the header signature verifies the signed content, `verify vk_d ⟦bhToSign bh⟧ (bhSig bh)`, with `verify` an abstract relation) and "Block body processing" (the UTxO, delegation and update payloads are checked against their hashes in the header; the VSS payload is not) ([Byron blockchain spec](../ledger/byron-blockchain-spec.md)). Haskell: `verifyHeaderSignature`, `verifyHeaderIntegrity`, `verifyBlockIntegrity` (ouroboros-consensus 88ae3dbc, `ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Ledger/Integrity.hs:22-68`), `validateView` (`Byron/Ledger/PBFT.hs:42-76`), `verifyDSIGN` of `ByronDSIGN` (`Byron/Crypto/DSIGN.hs:108-111`), `abobMatchesBody` (cardano-ledger 8af7a3a9, `eras/byron/ledger/impl/src/Cardano/Chain/Byron/API/Common.hs:145-160`), `validateHeaderMatchesBody` (`Cardano/Chain/Block/Validation.hs:307-327`), `recoverSignedBytes` (`Block/Header.hs:707-720`), `verifySignatureRaw = CC.verify` (`eras/byron/crypto/src/Cardano/Crypto/Signing/Signature.hs:228-233`; `CC` is cardano-crypto's `Cardano.Crypto.Wallet`, not vendored at the pins).

**Era:** Byron

**Spec says:** the header signature must verify under the delegate's key; each signed payload's hash in the header must match the body; the VSS payload is not verified. `verify` is left abstract.

**Haskell does:** `verifyBlockIntegrity` is the PBFT signature (over `"01" <> genesis XPub <> "\x09" <> CBOR(config magic)` followed by the header's signed annotations), the header's protocol magic against the config's, and `blockMatchesHeader` (the transaction Merkle root and witness hash, the delegation and update payload hashes; EBBs always pass). The signature is cardano-crypto's `CC.verify`, measured with db-analyser 11.2.4's full ledger validation (whose PBFT header check runs the same `verifyDSIGN` before the delegation lookup, `Protocol/PBFT.hs:338-363`) on 19 crafted signatures over preprod block 1 (`tests/fixtures/haskell-db/preprod/byron-dsign-db-analyser.json`): it accepts `S + L` (also under a key whose `x` is the `sqrt(-1)` root; rejects `S + 2L`, whose bit 253 is set), small-order, mixed-order and non-canonical public keys (the identity as `y = 1`, `y = 1 + p` and with the sign bit set, points of order 2, 4 and 8, the order-4 point as `y = p`, whose hash is over the bytes as given, and `a·B + T8` with `S` and with `S + L`), and is cofactorless and byte-exact on `R` (a non-canonical or sign-flipped identity `R`, and an `R` that only the cofactored equation accepts, are rejected); a key with no `x` is rejected. Not checked anywhere in the integrity check: the chain code half of the delegate key, the delegation certificate's issuer, epoch and signature (the Byron ledger's job), and the SSC payload.

**Delta:** `consensus.byron.integrity` ports the four functions with Haskell's structure (`ByronBlockConfig` carries the protocol magic and `10 k` epoch slots). `ledger.eras.byron.signing.verify_signature_raw` asks libsodium (`crypto.dsign.ed25519_verify`, the one Ed25519 backend) first and, when it rejects, decides the measured rules with plain Edwards arithmetic: whatever libsodium accepts the rules accept too, and all eleven measured cases where they differ (`S + L` under two keys, and nine small-order, mixed-order or non-canonical keys) take Haskell's side. The rules are a model of the measured verdicts, not a transcription of cardano-crypto's code. The signatures for keys with a torsion part are found by choosing `R = r·B + T` until `T` cancels `h` times the key's torsion part (`capture_byron_dsign_db_analyser.py`).

**Implications:** a Byron block whose signature uses one of these encodings gets Haskell's integrity verdict, where a libsodium-only check would truncate a block Haskell keeps on an ImmutableDB or VolatileDB open after a crash. The Byron PBFT header check (M7.4.27) must use `verify_signature_raw`, not `ed25519_verify`, or it would reject blocks Haskell adopts. Evidence: all 46 Haskell-written preprod Byron blocks (45 regular, 1 EBB) and the Byron consensus goldens (disk, N2N, N2C, headers) pass; 53 rows (those blocks and their mutations, including Merkle roots of 2 to 17 distinct transactions and a root with the children swapped) get the verdict that follows from Haskell's code for each of `matches_header`, `header_signature`, `header_integrity` and `integrity`, and each row's `matches_header` is the one ouroboros-consensus's own `blockMatchesHeader` gives (the pinned `blockfetch-client-traces` image, `tests/fixtures/haskell-db/byron-matches-header-blockfetch.json`); the ledger's `block/Header`/`block/Body` goldens match (`mkProof`); `detectCorruption` (every one-byte change) is ported; 11 planted mutants are each caught (`packages/vibe-cardano/tests/consensus/test_byron_integrity.py`).

**Status:** the library is done (M7.3.8d, VNODE-747); the live rows of all four outputs wait for the oracle's Byron `block_integrity` branch (oracle lane, milestones.md S1/S3/S5 wave O held row). Both storage call sites call it since M7.2.7b (wave S2b; `node_check_integrity`, compared against cardano-node 11.2.4 in `test_byron_node_integrity.py`).

**Discovered during:** M7.3.8d (VNODE-747)

---

## Consensus — the Praos envelope compares the ledger's protocol version with `MaxMajorProtVer`, TPraos the header's

**Spec reference:** Shelley ledger spec, CHAIN rule, `chainChecks` and its predicate failures `HeaderSizeTooLarge`, `BlockSizeTooLarge`, `ObsoleteNode` ([Shelley chain](../ledger/shelley-chain.md#chain-transition)). Haskell: `envelopeCheck` and `EnvelopeError` (ouroboros-consensus-cardano `Shelley/Protocol/EnvelopeChecks.hs:19-91`), the Praos `envelopeChecks` (`Shelley/Protocol/Praos.hs:58-75`), the Shelley `additionalEnvelopeChecks` (`Shelley/Ledger/Ledger.hs:746-752`); the ledger's `chainChecks` (cardano-ledger `eras/shelley/impl/src/Cardano/Ledger/Chain.hs:65-81`).

**Era:** Shelley … Conway (Praos from Babbage)

**Spec says:** the CHAIN rule fails a block whose header or body exceeds the protocol parameters' limits, or whose major protocol version, read from the protocol parameters, exceeds `MaxMajorPV`.

**Haskell does:** the same three checks run in consensus, as the header envelope, before the block body is fetched: `envelopeCheck maxpv ccd EnvelopeHeaderView{ehvProtVer, ehvHeaderSize, ehvBodySize}` in that order, raising `ObsoleteNode ehvProtVer maxpv`, `HeaderSizeTooLarge size ccMaxBHSize` or `BlockSizeTooLarge hbBodySize ccMaxBBSize`. The header size is the length of the header's original bytes and the body size is the one the header claims. For Praos, `ehvProtVer` is the major of the **ledger view's** `plvProtocolVersion` and the limits are the ledger view's; for TPraos, `ehvProtVer` is the header's declared `bprotver` (the comment on `envelopeCheck` says so). `MaxMajorProtVer` is the node's (11 for cardano-node 11.2.4, 12 with `ExperimentalHardForksEnabled`).

**Delta:** none for Praos: `consensus.shelley.block.envelope_check`/`envelope_checks` port the order, the constructors and their fields, and read the protocol version from the ledger view, so a header that announces PV 12 is accepted on a PV 11 ledger by an 11.2.4 node, and every header is `ObsoleteNode` once the ledger itself passes the node's max. The hard fork block runs them in the header's era with the era's `TopLevelConfig` from `distribTopLevelConfig` (`consensus.hardfork.combinator.basics`). TPraos headers (Shelley to Alonzo) are not validated by vibe at all (M7.3.18, DEFER-LOW), so the header-PV variant is not ported. The old `HeaderValidationParams` path that compared the header's PV (finding BHFC-M3) was removed with m7.3.8a.

**Implications:** a node whose ledger reaches a protocol version above its max rejects every following header until the operator upgrades, as Haskell does. Haskell-computed verdicts for crafted limits and versions are the ledger oracle's `envelope_checks` op (`infra/ledger-oracle/src/LedgerOracle/Envelope.hs`), first in the pinned e3 oracle image: `tests/conformance/consensus/test_envelope_oracle.py` (marker `oracle`, never in CI) asks it live for the crafted limits and versions of the first 20 Conway headers of the preview ImmutableDB fixture, and `verify_header_integrity` for those headers and every gen-header frozen sample, and vibe gives the same verdict, constructor and fields on each. Those oracle answers are not committed, so CI does not compare them (`ObsoleteNode` and the limits' fields have no Haskell answer in CI; freezing them needs one oracle run, held in the milestones). The Haskell-adopted ImmutableDB chain passing the whole `validateEnvelope` stays the direct evidence that needs no Docker. Crafted oversize headers against a live 11.2.4 node: the crafted-header injector's smoke run (`infra/devnet/results/m7.3.8-injector/`) has the Haskell victim's answer, `HeaderSizeTooLarge` for a header one past 1100 bytes and `BlockSizeTooLarge` for a claimed body of 65,537 bytes, both at chain-sync before the block is fetched; since M7.3.8f vibe's chain-sync-order library checks give the same verdict, stage, constructor and tip on those bytes in CI (`tests/conformance/differential/block/test_injector_vibe_offline.py`).

**Status:** ported (M7.3.8b, VNODE-645). Oracle verdicts agree on the pinned e3 image (live, not in CI); the injector's Haskell answers for both limits agree with vibe in CI (M7.3.8f); vibe's live verdict waits for a vibe victim after C2.

**Discovered during:** M7.3.8b (VNODE-645)

---

## Consensus — slot and wall-clock arithmetic uses floats instead of fixed-point time

**Spec reference:** none. Haskell: `SlotLength` and `RelativeTime` are `NominalDiffTime` (picosecond fixed point); `Ouroboros.Consensus.BlockchainTime.WallClock` and `HardFork.History.Qry` convert exactly; before system start the slot is `CurrentSlotUnknown` and the node waits.

**Era:** all

**Spec says:** slots have a fixed length per era.

**Haskell does:** exact fixed-point conversion between wall-clock time and slots.

**Delta:** none since M7.3.17b. ~~`consensus/slot_arithmetic.py` holds the slot length as a `float` (the float era history in `consensus/hfc.py` was deleted by M7.3.4; its replacement, `consensus/hardfork/history/`, computes with exact `Fraction` picoseconds as Haskell does, but nothing calls it until module 3.17); `wall_clock_to_slot` returns `int(delta.total_seconds() / slot_length)` and clamps pre-start times to slot 0. With a 0.2 s devnet slot, 0.6 / 0.2 = 2.9999999999999996 gives slot 2 instead of 3.~~

**Implications:** off-by-one slots at exact sub-slot boundaries on fractional-slot devnets, which can misplace a forge or a future-block check by one slot. Mainnet's 1 s slots are exact. Module 3.17 reroutes conversions through the HFC summary and deletes `slot_arithmetic.py`; it should use exact (fixed-point or `Fraction`) time.

**Status:** closed by M7.3.17b (VNODE-684, 2026-12-29; branch `m7.3.17b-hardfork-time-wiring`, in the C2 cutover train, closed once it merges). `consensus/slot_arithmetic.py`, the node's `SlotClock` and `NodeConfig.slot_length`/`epoch_length` are deleted. The node creates `hardForkBlockchainTime` over the ChainDB's current ledger as `runWith` does (`node/run.py` `_start_blockchain_time`, `Node.hs:503-510, 547-563`), the forge loop runs on `knownSlotWatcher btime`, and the FORGE-6 gates 3 and 4 take their epochs from `epochInfoLedger` of the current ledger: every slot, epoch and time on the node's path is exact `Fraction` time over the HFC `Summary`, with `CurrentSlotUnknown`/`PastHorizonException` past the horizon. The C2 cutover gate `test_gate_hard_fork_time` (`packages/vibe-cardano/tests/storage/chain_db/test_c2_cutover_manifest.py`) fails if the module or the names come back. ~~kept, documented here, until part 3.17b. Part 3.17a (VNODE-650) added the exact replacement: `blockchain_time.hard_fork_blockchain_time` and `in_future_check.real_header_in_future_check` compute with `Fraction` time over the HFC `Summary` and are checked against Haskell's `wallclockToSlot`/`slotToWallclock` answers, including 0.1 s devnet slots (0.3 s is slot 3). Part 3.17b (VNODE-684, Backlog until M7.3.14 and M7.3.16 merge) replaces `SlotClock` with them and deletes `slot_arithmetic.py`, which closes this entry.~~

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Consensus — the legacy decoders cannot decode Byron or Dijkstra, and still pass Dijkstra headers through unchecked

**Spec reference:** none. Haskell: `decodeDiskHfcBlock` and the HFC `SerialiseNodeToNode` `NS` decoders (`Ouroboros.Consensus.Cardano.Node`, `HardFork.Combinator.Serialisation.SerialiseNodeToNode`) decode every era of `CardanoEras`, Byron and Dijkstra included.

**Era:** Byron, Dijkstra

**Spec says:** nothing about era tags.

**Haskell does:** decodes a Byron or Dijkstra header and block with that era's codec, and rejects only an unknown tag (`DecoderErrorUnknownTag "CardanoBlock"`, tag 9 and above) or an invalid `NS` index (8 and above).

**Delta:** since M7.3.2 every era number goes through `consensus/hardfork/cardano/eras.py`, checked against the goldens and the live 11.2.4 decoders, and vibe calls exactly the same tags and indices unknown. But vibe has no Byron or Dijkstra codec: the chain-sync header callback in `node/peer_manager.py` keeps its old structural fallback for Dijkstra headers (now on `UnsupportedEra`) and drops a Byron header with a logged `ByronBlockNotSupported` (a `NotImplementedError` subclass defined in `eras.py`; it was dropped before too, through a `TypeError`), the disk adapter `storage/cardano_disk.py` raises `ByronBlockNotSupported` for a 3-item list behind tag 0 or 1 and still decodes tag 8 with the Conway layout at decoder version 12, and block-fetch drops Byron and Dijkstra blocks after logging the error. `ChainDB._extract_header_from_block` wraps a stored Byron block's header as `[0, tag24 header]`, where Haskell's N2N Byron header is `[0, [[0|1, size], tag24 header]]` (the `CardanoNodeToNodeVersion2/Header_Byron_*` goldens); it serves no Byron chain today.

**Implications:** no effect on the Conway repair target. M7.3.2 keeps these paths so it adds no rejection before checkpoint C2 (plan §4.4). Byron decoding is module 2.13; Dijkstra is the upgrade track (see the era coverage entry in `docs/specs/gap-analysis.md`).

**Status:** kept until 2.13 and the upgrade track.

**Discovered during:** M7.3.2 (VNODE-504)

---

## Consensus — the hard fork history ports Peras bounds and round lengths, not the Peras round queries

**Spec reference:** none (Peras is not in the formal specs of the deployed eras). Haskell: ouroboros-consensus 5.5.0.0 `HardFork.History.EraParams` (`eraPerasRoundLength :: PerasEnabled PerasRoundLength`, encoded as a fifth `EraParams` field only when enabled, EraParams.hs:253-279), `HardFork.History.Summary` (`boundNextPerasRound`, advanced by `mkUpperBound` only in Peras-enabled eras, Summary.hs:126-162) and the Peras queries of `HardFork.History.Qry` (`perasRoundNoToSlot`, `slotToPerasRoundNo`, `slotToPerasRoundNo'`, `epochToPerasRoundInfo`, `perasRoundNoToPerasRoundLength`, Qry.hs:671-765).

**Era:** all (Peras is enabled only in Dijkstra in node 11.2.4; the N2C `LedgerConfig` golden gives Dijkstra a round length of 90)

**Spec says:** nothing.

**Haskell does:** carries the Peras round length and the next Peras round in every `EraParams` and `Bound`, encodes `Bound` as 4 fields (decoding 3 or 4) and `EraParams` as 4 fields without Peras and 5 with it, checks in `invariantSummary` that a round length divides the epoch size, and answers the Peras round queries.

**Delta:** `vibe.cardano.consensus.hardfork.history` ports the fields, the codecs, `mkUpperBound`'s round counting and the invariant: the hfc-history vectors (Haskell's own `genSummary` makes Peras-enabled eras) replay byte for byte. The Peras round queries are not ported. vibe never builds a Peras-enabled era itself: the Cardano eras it runs (Byron … Conway) have Peras disabled, so its own summaries encode 4-field `EraParams` and next round 0, as Haskell's do for those eras.

**Implications:** none for Praos-mode chains of node 11.2.4. A Dijkstra or Peras-enabled chain needs the round queries (NEW item, with Peras itself).

**Status:** kept; Peras round queries are a NEW item.

**Discovered during:** M7.3.4 (VNODE-507)

---

## Consensus — `PastHorizonException` and `invariantSummary` messages print Python values, not Haskell `show`

**Spec reference:** none. Haskell: `PastHorizonException` (`pastHorizonCallStack`, `pastHorizonExpression :: Some ClosedExpr`, `pastHorizonSummary :: [EraSummary]`, Qry.hs:456-466) and the `Except String` messages of `invariantSummary` (Summary.hs:487-567).

**Era:** all

**Spec says:** nothing.

**Haskell does:** raises `PastHorizon` with a call stack, the query expression and the summary, and fails `invariantSummary` with messages such as `Invalid final boundSlot in EraSummary {eraStart = Bound {...}, ...} (INV-1b)`, built from the derived `Show` instances.

**Delta:** vibe raises `PastHorizonException` at exactly the arguments where Haskell does (every exported slot, epoch and time in the hfc-history vectors), with the summary and a text label of the expression but no Haskell call stack; `invariant_summary` fails on exactly the summaries Haskell rejects, with the same message text, but the values in the message are Python `repr`s (`EraSummary(era_start=Bound(...), ...)`).

**Implications:** none on the wire: neither text is ever serialised (an N2C `GetInterpreter` reply carries the summary, not an exception). Only log lines differ.

**Status:** kept.

**Discovered during:** M7.3.4 (VNODE-507)

---

## Consensus — ChainDB reads the chain-order view through the legacy header decoder

**Spec reference:** none. Haskell: `selectView` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Block/SupportsProtocol.hs:53-62`) on the typed `ShelleyHeader`, `tiebreakerView` (`vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Protocol.hs:32-41`).

**Era:** Shelley to Conway

**Spec says:** nothing about the tiebreak inputs.

**Haskell does:** reads block number, slot, issuer, opcert issue number and the tiebreak VRF (`pTieBreakVRFValue`: the leader VRF `bheaderL` for TPraos, `hbVrfRes` for Praos) from the decoded header; across Shelley-based eras it uses the later era's `ChainOrderConfig` (`SameTiebreakerAcrossEras`, `CanHardFork.hs:176-184`, `HardFork/Combinator/Protocol/ChainSel.hs:152-166`), and no tiebreaker between Byron and Shelley.

**Delta:** the chain order is the Haskell one (`compare_praos`, checked case by case against Haskell), and `consensus/shelley/block.py` builds the view from a typed `ShelleyHeader`. ChainDB does not hold typed headers yet (ChainSel's move to them is module 6.9), so its two tiebreak sites read the view through `consensus/shelley/select_view_bridge.py`: ChainDB asks the VolatileDB for `(,) <$> GetNestedCtxt <*> GetRawHeader`, takes the era from the nested context, decodes the raw header with the legacy `serialization.block.decode_block_header_raw` and reads the TPraos leader VRF from header field 6 itself (the legacy `vrf_output` is the nonce VRF before Babbage). A tip whose header does not decode (Byron, Dijkstra, malformed) gets no view, so an equal-height tie with it keeps the current chain. Between two Byron tips that is not Haskell's answer: Byron's own tiebreaker, `PBftTiebreakerView` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Protocol/PBFT.hs:136-167`), prefers a tip that is an EBB over a regular block with the same block number, so Haskell adopts an EBB that extends its chain and vibe does not. It stays with the Byron ledger and PBFT (module 4.27, DEFER-LOW); the old inline tiebreak did not have it either. The cross-era "later era" rule is implemented from the source; the Haskell vectors cover the per-era flavor (`era_flavors`) and single-era comparisons, not an HFC cross-era comparison. ChainDB's startup initial selection (`initial_chain_selection`) still picks among equal-length chains by `(block_number, slot)` and is not changed here.

**Implications:** selection only, so no new rejection before checkpoint C2. The bridge goes when ChainSel moves to typed headers, which should also take the initial selection through `prefer_candidate_select_view` and add an HFC cross-era vector. The decision of 2026-12-23 folded its deletion into modules 3.14 and 6.9; M7.3.14b revises it to module 6.9 alone, since 3.14b changes the boot's nonce source and not ChainSel's header type, so the bridge's two call sites stay until ChainSel reads typed headers.

**Status:** ~~interim, until part 3.14b (no card yet; the work stays on VNODE-523) and module 6.9 (VNODE-566).~~ The ChainDB half is closed in M7.6.9d (step 4): the legacy ChainDB and `select_view_bridge.py` are deleted, and the node's ChainSel reads the select view from the typed `HardForkHeader` (6.6b's hard fork chain order, `packages/vibe-cardano/tests/storage/chain_db/test_chain_sel_cardano.py`, `tests/conformance/consensus/test_hfc_chain_order_vectors.py`). The initial selection runs the ported `initialChainSelection`.

**Discovered during:** M7.3.5 (VNODE-554)

---

## Consensus — the HFC reads Conway's next-epoch parameters by projection, and has no pre-Conway `ShelleyGovState` or Byron update state

**Spec reference:** none (consensus). Haskell: `shelleyTransition` (ouroboros-consensus-cardano `Shelley/ShelleyHFC.hs:193-228`), `pparamsUpdate` (`Shelley/Ledger/Inspect.hs:51-60`), `nextEpochUpdatedPParams` (cardano-ledger-core `State/Governance.hs:125-133`), `byronTransition` (`Byron/ByronHFC.hs:161-208`).

**Era:** Byron … Conway

**Spec says:** nothing; the HFC is a consensus construction.

**Haskell does:** decodes the whole ledger state, so `shelleyTransition` reads `nextEpochUpdatedPParams` from the typed gov state of every Shelley-based era (`ShelleyGovState` before Conway, `ConwayGovState` from Conway), and Byron's `byronTransition` reads the Byron update state's adopted protocol version.

**Delta:** since M7.4.3b the ledger's `NewEpochState` codec decodes a Conway gov state into `ConwayGovState` at load (decoded in place, Shelley `LedgerState/Types.hs:268-284`), and the ledger accessors read its `cgsCurPParams` and `cgsFuturePParams` directly; a pre-Conway gov state is still one undecoded term (held, below). The projection that follows is what was used for Conway before M7.4.3b, and is still used for a store-held `StoredPulserGovState` and an explicitly built `UndecodedGovState`: the ledger accessors `cur_pparams_epoch_state` and `future_pparams_epoch_state` (`ledger.eras.shelley.ledger_state`, Haskell `curPParamsEpochStateL`/`futurePParamsEpochStateL`, `LedgerState/Types.hs:613-620`; moved there from `consensus.shelley.ledger` by m7.3.11a, which also reads the current parameters) read that term read-only: they check the 7-field `ConwayGovState` record, decode the fourth (`curPParams`) and sixth (`FuturePParams`) fields with the ledger's own decoders and skip the other fields whole. A gov state whose pulser went to the state store (`StoredPulserGovState`) is read the same way from the bytes it keeps before the pulser (decision of 2026-12-23, route (b); a full decode also needs the credential decoder, m7.1.4). Before Conway the HFC does not read the pre-Conway gov state yet, so a protocol-version trigger out of Shelley … Babbage raises `GovStateNotDecoded`, and one out of Byron raises `ByronLedgerNotDecoded` (Byron is DEFER-LOW). Since M7.3.15 the ledger has a `ShelleyGovState` codec (`ledger.eras.shelley.governance`, byte-exact on the five pre-Conway golden ledger states), which the era translations use and the HFC's `pparamsUpdate` can read next. Both are raised only when the answer would be needed; `k` blocks after the voting deadline is tested first, as Haskell's guards are pure.

**Implications:** none for a node started from a Conway Mithril snapshot, which only ever asks the Conway question. Replaying pre-Conway history with protocol-version triggers (mainnet and preprod from genesis) stops with a typed error instead of guessing an era boundary. The projection reads the same parameters Haskell reads; the skipped fields are validated at load, since M7.4.3b decodes every field of the record on both the in-memory and the store path.

**Status:** the Conway half is closed by M7.4.3b (VNODE-777): the codec types the Conway gov state at load. Kept for the pre-Conway `ShelleyGovState` hook (milestones, S0/S4 held row): the codec still holds a Shelley … Babbage gov state undecoded and the HFC raises `GovStateNotDecoded` where it would read it (Delta above); typing it needs `dec_shelley_gov_state` in the codec and the `ShelleyGovState` accessors in `ledger_state._gov_state_pparams`. The same projection feeds the ledger view (`getPParams`, `mkBabbageForecast`) for a store-held state: see the m7.3.11a entry below.

**Evidence (preview, run 2026-12-23):** a preview relay snapshot at slot 131397079, written after cardano-node 10.7 (`meta`: backend `utxohd-mem`, `tablesCodecVersion` 1; `state` 50,420,608 bytes, SHA-256 `84ae9b59…9f5529`; `tables` 673,564,115 bytes). The pinned ledger oracle (`sha256:e3949e62817bb893123dc6d908d567ddceb18f27827cf80e5bf0f7bfe4f5d9ae`, cardano-node 11.2.4 code) loaded it twice with the preview `config.json`: once with the real `tables` (V2 `loadSnapshot`, which checks `crcOfConcat` of the two files against `meta`, ouroboros-consensus 5.5.0.0 `Storage/LedgerDB/V2/InMemory.hs:231-275`), once with the `state` alone beside an empty table (the `hfc_summary_vectors --preview-state` layout). vibe decoded the same `state` through `serialise_disk.decode_disk_ledger_state_from` and `decode_disk_chain_dep_state_from` and computed `encode_interpreter(mk_interpreter(hard_fork_summary(cfg, st)))` with the `HardForkLedgerConfig` built from the same file. Every field agrees:

| Field | Haskell 11.2.4 | vibe |
|---|---|---|
| `summary` op bytes (`GetInterpreter` answer) | 282 B, SHA-256 `af445fcc…47d6b6` (both loads) | the same 282 bytes |
| Era summaries | 7: Byron, Shelley, Allegra, Mary end at slot 0; Alonzo ends at slot 259,200 (epoch 3); Babbage at 55,814,400 (epoch 646); Conway starts there and ends at the safe-zone horizon, slot 131,500,800 (epoch 1522) | equal field for field (start, end, epoch size, slot length, safe zone, genesis window) |
| Current era | Conway | Conway (ledger and ChainDepState telescopes) |
| Tip | slot 131,397,079, hash `41116eba…632bc8` | the same; block 4,987,892 |
| Epoch | `nesEL` 1520; the summary puts the tip in 1520 | `nes_el` 1520; `epoch_info_ledger` 1520 |
| Protocol version | 11.0 (current `PParams`) | 11.0; the current `PParams` term is Haskell's 2,993 bytes and `ConwayPParams` re-encodes to them |
| Transition | none known (the summary ends at the safe zone) | `TransitionUnknown`, `nextEpochUpdatedPParams` = `None` by the projection above |
| `GovState`, `PraosState`, `NewEpochState` | digests of the loaded state | equal (SHA-256, bytes, all 50,403,793 bytes; the UTxO lives in `tables`, so it is empty in both `NewEpochState`s) |
| Re-encoding | the `ExtLedgerState` written back is the `state` file (SHA-256 equal) | the ledger and ChainDepState telescopes re-encode to their spans of the file |

The `tables` file is read by Haskell's loader under the checksum, so 11.2.4 accepts it. vibe has no V2 `tables` loader yet (the LedgerDB snapshot path is M7.6.3); a probe with vibe's CBOR decoder and its MemPack `TxIn`/`TxOut` unpackers reads the whole file, `[ {_ TxIn => TxOut} ]` (`valuesMKDecoder`, `Ledger/Tables.hs:286-292`; `encodeMap encodeMemPack` of the Conway outputs, ouroboros-consensus-cardano `Cardano/Ledger.hs:187-211`), 3,205,496 entries with keys in ascending order and no unpack error, so vibe rejects nothing that Haskell accepts here. Haskell's UTxO count was not taken: its `digests` op stows the whole UTxO and was killed for memory (exit 137) in the local Docker VM.

**Discovered during:** M7.3.12 (VNODE-512)

---

## Consensus — the disk telescopes keep a current Byron ledger state undecoded

**Spec reference:** none. Haskell: `EncodeDisk`/`DecodeDisk (HardForkBlock xs)` for `LedgerState` and `HardForkChainDepState` (`HardFork/Combinator/Serialisation/SerialiseDisk.hs:111-160`) with Byron's `encodeByronLedgerState`, `PBftState` and the Shelley `TPraosState` codecs.

**Era:** Byron (ledger state)

**Spec says:** nothing.

**Haskell does:** decodes the current era's state in full in every era.

**Delta:** `consensus.hardfork.combinator.serialise_disk` decodes the telescope itself in every era. It decodes a current `ShelleyLedgerState` (Shelley … Conway) in full, and the current protocol state in every era: `PBftState` for Byron (`consensus.protocol.pbft_state`), `TPraosState` for Shelley … Alonzo (`consensus.protocol.tpraos_state`, since M7.3.15) and `PraosState` for Babbage and Conway. A current Byron ledger state is still one undecoded term, written back unchanged. Past eras hold only bounds, so this affects only a chain whose tip is in Byron. The golden tests refuse that case rather than count a byte copy as a codec (`tests/conformance/divergences/byron-deferred.toml`). The `ChainDepState_{Byron,Shelley,Allegra,Mary,Alonzo}` goldens and `byron/disk/ChainDepState` and `shelley/disk/ChainDepState` now round-trip byte for byte.

**Implications:** none for a Conway chain. Syncing from genesis through Byron needs the Byron ledger (m7.4.27).

**Status:** kept (DEFER-LOW, m7.4.27, VNODE-584) for the Byron ledger state; the protocol-state part is closed by M7.3.15 (VNODE-530).

**Discovered during:** M7.3.12 (VNODE-512)

---

## Consensus — the Praos ledger view is checked at the ledger tip only; the later-slot forecast and the TPraos instance wait

**Spec reference:** none (consensus); Ouroboros Praos (the stability window of 3k/f slots). Haskell: `LedgerSupportsProtocol (ShelleyBlock (Praos c) era)` (ouroboros-consensus-cardano `Shelley/Ledger/SupportsProtocol.hs:79-127`), `Ouroboros.Consensus.Forecast` (`Forecast.hs:24-200`), `forecastToPraosLedgerView` (`Protocol/Praos/Views.hs:59-72`), `TranslateProto (TPraos c) (Praos c)` (`Protocol/Praos.hs:760-767`); cardano-ledger `currentForecast`/`futureForecast` (`Shelley/API/Forecast.hs:80-95`), `mkBabbageForecast` (`Babbage/Forecast.hs:54-64`).

**Era:** Babbage, Conway (Praos); Shelley … Alonzo (TPraos)

**Spec says:** a node can validate headers up to the stability window ahead of its ledger, because no block can change the stake distribution or the protocol parameters sooner.

**Haskell does:** `protocolLedgerView` reads `nesPd` and `getPParams` of the ticked state; `ledgerViewForecastAt` gives the current view at the tip, `futureForecast` (TICKF to the slot, then `mkForecast`) for every slot before `succWithOrigin at + stabilityWindow`, and `OutsideForecastRange` from there. The TPraos instance (Shelley … Alonzo) builds a `TPraosLedgerView` with the decentralisation parameter, extra entropy and genesis delegates as well. The HFC instance combines the per-era forecasts and translates across an era boundary (`mkHardForkForecast`).

**Delta:** m7.3.11a ports the `Forecast` type and its helpers, `crossEraForecastBound`, `protocolLedgerView`, the Praos `ledgerViewForecastAt` with its bound, `forecastToPraosLedgerView`, the ledger's `mkForecast`/`currentForecast`/`forecastChainChecks`, the `TPraosLedgerView` record and the TPraos → Praos `translateLedgerView`. The future branch runs the ledger's `futureForecast` (TICKF, m7.4.24) under the era config completed with the HFC summary's `EpochInfo` (`completeLedgerConfig'`, as the hard-fork `ledgerViewForecastAt` does, HardFork/Combinator/Ledger.hs:475-520); with the partial config (`dummyEpochInfo`) it raises. Not ported yet: (1) the TPraos instance and `forecastToTPraosLedgerView` (with TPraos validation, plan module 3.18, DEFER-LOW); (2) the HFC instance (plan module 3.13). Babbage's gov state (`ShelleyGovState`) has no decoder (entry above), so `protocol_ledger_view` of a Babbage state fails to decode rather than answer; the Python `NewEpochState` carries no era tag, so the Conway record layout is assumed and a Babbage term is rejected by its record length.

**Implications:** the forge loop's leader check reads the view through `NodeKernel.ledger_view` (part 3.11b, entry below); since M7.7.13 chain-sync's header validation reads it too, as Haskell's `projectLedgerView` does: the hard fork `ledgerViewForecastAt` of the ledger at the intersection (`network/chainsync_header_checks.py`). On a Haskell-written Conway devnet snapshot the view at the tip matches Haskell's `nesPd` and current parameters exactly, and the stability window matches Haskell's era history.

**Status:** open for the HFC forecast (module 3.13) and the TPraos instance (3.18). The future branch is closed (M7.3.11b on M7.4.24's TICKF): Haskell's own `forecastFor` verdicts (`OutsideForecastRange` fields, the view at the tip, the future slots inside the epoch and across the boundary) and `protocolLedgerView` of Haskell's ticks (within the epoch and across the boundary, vibe's state ticked by its own hard-fork `applyChainTick`) come from the ledger oracle's `ledger_view_forecast` / `protocol_ledger_view` ops in the pinned e3 image, frozen in `tests/conformance/vectors/consensus/ledger-view-forecast/forecast.oracle.jsonl`; `tests/conformance/consensus/test_ledger_view_forecast_vectors.py` compares vibe with every row offline, with a mutant (the partial config) failing the future rows. Part 3.11b (VNODE-709) also did the float-sigma cleanup and the kernel's view (entry below).

**Discovered during:** M7.3.11a (VNODE-648)

---

## Consensus — the hard fork era match (`WrongEra`) is ported, the matched eras' own steps are not yet

**Spec reference:** none (the hard fork combinator is a consensus construction). Haskell: `applyBlockLedgerResultWithValidation`, `apply` and `reapplyBlockLedgerResult` (`HardFork/Combinator/Ledger.hs:251-314`), `update`/`updateEra` and `reupdate`/`reupdateEra` (`HardFork/Combinator/Protocol.hs:319-413`), `applyTx = applyHelper`, `reapplyTx` and `reapplyTxs` (`HardFork/Combinator/Mempool.hs:127-225, 477-557`), `matchTx` (`HardFork/Combinator/InjectTxs.hs:215-247`), `encodeEitherMismatch`/`decodeEitherMismatch` (`HardFork/Combinator/Serialisation/Common.hs:534-584`), `encodePerasState`/`decodePerasState` (`Ledger/Peras.hs:76-101`) and the `PerasEpochContextResolver` CBOR (`Peras/Context.hs:264-301`).

**Era:** all (Byron … Conway; Dijkstra only as the other side of a mismatch)

**Spec says:** nothing.

**Haskell does:** matches the era of a block or header against the era of the ticked state and fails with `WrongEra` (both eras' `singleEraInfo`) on a mismatch. A transaction of another era goes through `matchTx`: its `toCBOR` bytes are decoded again with the ledger era's `GenTx` `fromCBOR`, and only if that fails or leaves bytes over is it `WrongEra`; if it decodes, the ledger era's `GenTx` is applied (so a Babbage-tagged transaction on a Conway ledger is normally judged by Conway's rules, and its errors are Conway's). On a match the combinator runs the era's own `applyBlockLedgerResultWithValidation`, `updateChainDepState`/`reupdateChainDepState` or `applyTx` with the era's config completed by `epochInfoPrecomputedTransitionInfo`, and injects the era's error as `FromEra`. `reapplyBlockLedgerResult` and `reupdate` call `error` on any failure; the hard fork `reapplyTx` is `error "This method is unreachable"` and `reapplyTxs` rematches each validated tx. On the N2C wire a `WrongEra` is `encodeEitherMismatch`'s `[NS other, NS ledger]` of the two era names. `PerasState` is `[resolver, StrictMaybe round]`.

**Delta:** `consensus.hardfork.combinator.{ledger,protocol,mempool}` port the match, the `WrongEra`/`FromEra` wrapping, `error` as `RuntimeError`, and the Praos eras' `reupdate` (checked by replaying real preview headers through the HFC to the `PraosState` a Haskell node wrote). `matchTx` is `combinator.inject_txs.match_tx` (M7.8.9a), and HFC `apply_tx`, `tx_measure_phase1` and `tx_measure_phase2` all start with it, as `applyHelper` and the HFC `txMeasurePhase1`/`txMeasurePhase2` do (`Mempool.hs:357-435, 490-557`). Across the Byron/Shelley boundary the re-decode always fails (a Byron `GenTx` is a two-element `MempoolPayload` list, a Shelley-based one is CBOR tag 24, and each decoder rejects the other's first token), so those mismatches are `WrongEra` with no codec, as in Haskell and as the `ApplyTxErr_WrongEra*` goldens show. Between two Shelley-based eras (Dijkstra included as the tx's side) `match_tx` goes through the real per-era `GenTx` codecs (`serialization.gentx.rematch_gentx`; M7.8.9c replaced M7.8.9a's stub `GenTxEraCodec` registry, which is deleted): `ser` is the source era's `toCBOR`, which is not the wire bytes but a re-encoding of the outer list from the memoised components (`[body, wits, aux / null]` for Shelley, Allegra and Mary; a definite 4-element `[body, wits, isValid, aux / null]` for Alonzo, Babbage and Conway even when the wire form had 3 elements or an indefinite list; `[body, wits, aux / null]` for Dijkstra, which omits `isValid`), and it is decoded by the ledger era's `fromCBOR`. Only a `DecoderError`, or bytes left over, gives `WrongEra`; any other exception, or a decode that yields another era, is a codec bug and propagates. Pre-Conway genesis delegation and MIR certificates and protocol-parameter updates decode through the pycardano fork since M7.1.4e. The HFC tx measures inject the matched era's measure with the Cardano `hardForkInjTxMeasurePhase1/2` (`fromByteSize` for Byron..Mary, `fromTrivial` for Byron..Babbage, `Cardano/CanHardFork.hs:185-231, 295-299`; `can_hard_fork.hard_fork_inj_tx_measure_phase1/2`). The evidence for the dispatch is the Haskell rules transcribed with file:line, the Haskell `LedgerState_*` telescopes and `LedgerConfig` shape, and the golden-proven `encodeEitherMismatch` layout; the cross-era verdicts are the vendored `GenTx_*` goldens of all seven Shelley-based eras plus four one-field mutants Conway's body decoder refuses (empty withdrawals, mint or required signers, `Conway/TxBody.hs:205-234`) at a Conway ledger, and three cases at a Babbage ledger (the Conway golden's tag-258 inputs, refused below version 9), 14 verdicts that the e4 ledger oracle's `decode` op confirms (`packages/vibe-cardano/tests/consensus/test_hfc_match_tx.py`, `test_the_frozen_verdicts_are_the_live_oracle_s`). The devnet N2C/N2N check is at the m7.8.9 cutover (8.9d). The Shelley-based ledger step (`ApplyBlock (ShelleyBlock …)`) is Conway's since m7.4.25 (`consensus.shelley.ledger.ShelleyEraLedger`; the other Shelley-based eras raise `NotImplementedError` naming DEFER-LOW). Not yet there: the Shelley-based `applyTx`, `reapplyTxs` and `txMeasurePhase1`/`txMeasurePhase2` (m7.8.9b's era instances; the HFC finds them in the `combinator.mempool.era_ledger_supports_mempool` table, M7.8.9c), the Praos header checks behind `update` (m7.3.9), the TPraos eras (m7.3.18) and Byron (DEFER-LOW): each raises `NotImplementedError` or `ByronBlockNotSupported` naming its owner, never a verdict. 3.13a added no placeholder era ledger; 3.13b added one for tests only, and m7.4.25 moved it to the test fakes (next entry). The hard fork `reapplyTx` (Haskell's `error`) is not ported; `reapplyTxs` with `rematchValidatedTxs` is (M7.8.9c, `Mempool.hs:132-222`, `InjectTxs.hs:75-213`). `state.encode_either_mismatch` ports only the `HardForkNodeToClientEnabled` branches, because the only Cardano N2C version of node 11.2.4 is `CardanoNodeToClientVersion19` (ouroboros-consensus-cardano `Cardano/Node.hs:303-317`). The whole N2C `ApplyTxErr` codec (`dispatchEncoderErr`, with each era's `ApplyTxErr` for `FromEra`) is m7.8.10's; until it lands the `ApplyTxErr_*` golden-harness rows stay registered to m7.8.10 (LTX-13), and the `ApplyTxErr_WrongEraByron`/`Shelley` bytes are checked in `packages/vibe-cardano/tests/consensus/test_hfc_wrong_era.py` instead. A `PerasEnabled` epoch context raises `PerasEnabledNotSupported` (Peras is NEW; every 11.2.4 `ExtLedgerState` golden holds `NoPerasEnabled`). Two Python conventions differ from the Haskell types: the era ledger step returns its `Except` as a value (a `LedgerResult` is the `Right`), as the ledger's `apply_block_either` does, and HFC `apply_tx` raises the `HardForkApplyTxErr` subclasses themselves, as its contract says, while the generic `LedgerSupportsMempool` contract expects `ApplyTxErrException` around the error.

**Implications:** a wrong-era block or header, and a transaction across the Byron/Shelley boundary, gets Haskell's verdict and error value now; a transaction tagged with another Shelley-based era gets Haskell's re-decode (M7.8.9c) and a verdict once m7.8.9b's era steps land; a matched one gets a verdict only when its era's step lands. m7.8.9 must reconcile the two `Except` conventions when it wires the HFC instance into the mempool. Nothing in the running node calls this code before the ChainDB cutover (6.9), chain-sync header validation (7.13) and the mempool cutover (8.9).

**Status:** open; closes with the rest of M7.3.13: 3.13c (the devnet wrong-era block check; no card yet, the work stays on VNODE-516) and the era steps' owners. 3.13b (VNODE-680, the tick-then-apply library) merged in wave H (PR #266), and `docs/status/m7.3.13.toml` records the module as merged (wave X). `matchTx` re-decode ported (M7.8.9a) and moved onto the real `GenTx` codecs, the stub resolved (M7.8.9c, BHFC-M2/LTX-2); `rematchValidatedTxs`/`reapplyTxs` ported (M7.8.9c); the era instances M7.8.9b; end to end M7.8.9d.

**Discovered during:** M7.3.13a (VNODE-649)

---

## Consensus — `ExtLedgerState` tick-then-apply is a library; Conway is its only registered era ledger

**Spec reference:** none (consensus construction). Haskell: `ExtLedgerState` (`Ledger/Extended.hs:120-124`), its `IsLedger` tick (`:216-264`), `applyHelper` (`:266-333`), the `ApplyBlock` instance (`:371-405`), the codec (`:411-505`); `tickThenApply`/`tickThenReapply` (`Ledger/Abstract.hs:202-262`); the HFC `applyChainTickLedgerResult`, `tickOne` and `protocolLedgerView` (`HardFork/Combinator/Ledger.hs:168-238, 448-473`); the HFC `tick` and `translateConsensus` (`HardFork/Combinator/Protocol.hs:198-240, 425-436`); `align` (`HardFork/Combinator/State/Infra.hs:133-188`).

**Era:** all (Babbage and Conway end to end; the others stop at their owners)

**Spec says:** nothing.

**Haskell does:** ticks the ledger (after `extendToSlot`, with the era config completed by the `EpochInfo` of the *unextended* state), takes `protocolLedgerView` of the ticked ledger, ticks the header state with it (aligning the protocol telescope with the view's, translating across boundaries), and keeps the Peras state (its resolver tick is disabled, "HOTFIX"). Applying a block runs the ledger rules first, then `validateHeader`, then the Peras certificate step (a no-op: `getPerasCertInBlock _ = Right Nothing` for every 11.2.4 era). Each era's `IsLedger`/`ApplyBlock` instance is chosen by type. The codec writes 3 fields and reads 2 or 3, checking the length after the ledger and header state.

**Delta:** `consensus.ledger.extended` (`apply_chain_tick`, `apply_block`, `reapply_block`, `tick_then_apply`, `tick_then_reapply` and their `*_ledger_result` forms, `encode_ext_ledger_state`, `read_ext_ledger_state`/`decode_ext_ledger_state`) and the HFC `apply_chain_tick`, `protocol_ledger_view`, `tick`, `align` and `consensus_translations` port this. Python has no type-directed dispatch, so each era's ledger is looked up with `hardfork.combinator.ledger.era_ledger`: a registry that holds Conway's `ShelleyBlock` instance since m7.4.25 (`consensus.shelley.ledger.CONWAY_LEDGER`; Shelley to Babbage raise `NotImplementedError` naming DEFER-LOW, Byron `ByronBlockNotSupported`). Tests whose blocks are headers only install the fake `testing.fakes.era_ledger.EnvelopeOnlyEraLedger` with `with_era_ledgers` (a `ContextVar`, so the override is scoped to the test): it keeps the Shelley consensus envelope (tip, `shelleyAfterVoting`, its reset on a new epoch) and leaves the `NewEpochState` untouched (no `TICK`, no `BBODY`, never a `LedgerErr`). A test checks that no module under `src` outside the fakes reaches it. The tables follow `tickThenApplyLedgerResult` (`Ledger/Abstract.hs:202-242`): the tick runs on a state without tables and returns none (`emptyLedgerTables`), and the values handed in for the block's keys, with the tick's diffs, are given to the block. Ledger events are wrapped as `OneEraLedgerEvent(era, event)` (`injectLedgerEvent`), the tick's first. The functions take a raw `CardanoBlock`, a decoded block-fetch `HardForkBlock` or any block with `get_header()`; `getHeader` of each is m7.3.8e's (next entry). Haskell evaluates the ledger view lazily; vibe computes it in every tick, so a state whose `protocolLedgerView` cannot be computed (Babbage, whose gov state the ledger codec reads only in Conway's layout; the TPraos eras, m7.3.18) fails at the tick even on a reapply that would never read the view. `align` keeps the chain-dependent state's own bounds for eras both telescopes have finished (they agree for any state Haskell writes). The Byron-to-Shelley protocol translation reads `tpraosInitialNonce` from the Shelley partial consensus config, which vibe does not model yet (m7.3.18): that crossing raises `NotImplementedError`; crossing into Dijkstra raises `UnsupportedEra` (D1). Checked: the `ExtLedgerState_{Shelley..Conway}` goldens round-trip; a 2-field state reads with the default Peras state; other lengths fail with Haskell's text after the header state; `tick_then_reapply` replays real preview headers to the `PraosState` a Haskell node wrote, inside Conway epoch 1038 and across the 1038/1039 boundary; the nonces rotate at the first slot of epoch 1039 and not at the last slot of 1038; the HFC `tick` aligns a protocol telescope still in Babbage with a Conway ledger view; a non-default `PerasState` is carried through. Not checked yet: a ledger tick that crosses an era boundary (the era config completed with the `EpochInfo` of the *unextended* state, and the `TransitionInfo` of the *extended* one). The only crossing within reach, Babbage to Conway, needs Babbage's `singleEraTransition`, which reads the pre-Conway protocol parameters that the ledger codec does not decode yet (owner: the ledger lane's pre-Conway `PParams`/governance-state work); the check is added when that decodes.

**Implications:** the block path exists as a library and matches Haskell's order (a block failing both the ledger and the header is a ledger error). With Conway's ledger registered (m7.4.25) it gives Haskell's `ExtLedgerState` byte for byte over the frozen devnet chain; it decides nothing until m7.6.9 calls it at C2. The devnet wrong-era block check is M7.3.13c.

**Status:** open; the Conway era ledger is registered (m7.4.25) and `getHeader` is done (m7.3.8e, next entry); closes with M7.3.13c (devnet evidence) and m7.6.9 (live). Module status: `docs/status/m7.3.13.toml`, merged.

**Discovered during:** M7.3.13b (VNODE-680)

---

## Consensus — `getHeader` of the extended ledger's block takes raw bytes as well as decoded blocks (m7.3.8e)

**Spec reference:** none (consensus implementation detail). Haskell: `getHeader = HardForkHeader . oneEraBlockHeader . getHardForkBlock` (`Ouroboros.Consensus.HardFork.Combinator.Block`, Block.hs:58-60; `oneEraBlockHeader`, AcrossEras.hs:535-538); `getHeader` of `ShelleyBlock` (ouroboros-consensus-cardano `Shelley/Ledger/Block.hs:211-216`); `decodeShelleyBlock` and `mkShelleyBlock` (Block.hs:172-180, 320-327); `decodeDiskHfcBlock` (`Cardano/Node.hs:181-207`).

**Era:** Shelley to Conway (Byron raw blocks DEFER-LOW; Dijkstra `UnsupportedEra`)

**Spec says:** nothing.

**Haskell does:** has one block type, `HardForkBlock (CardanoEras c)`, always a decoded value: the disk and wire codecs decode the era block in full (header and body, transactions included) before anything reads it, and `getHeader` projects the era block's header with the block's cached `pHeaderHash`. For a Shelley-based era that header is `SL.blockHeader` of the decoded block, which the block decoder decoded with the same `DecCBOR (Annotator h)` that `decodeShelleyHeader` uses for a lone header, at the same `eraProtVerLow`, so its bytes and hash are the header slice's.

**Delta:** vibe's extended ledger (`consensus.ledger.extended._get_header`) is handed three shapes: a block with its own `get_header()` (ChainSel's `HardForkDbBlock`, the ChainDB test blocks), a decoded block-fetch `HardForkBlock` (no method; it goes through the new `hardfork.combinator.block.get_header`, Block.hs:58-60, for Byron too), and a raw `CardanoBlock` (the era block's bytes, what `decode_disk_block_bytes` and the library ledger sink give). For the raw shape `_get_header` first makes the value Haskell's decoder makes: the era's ledger `Block` decoded strictly at `eraProtVerLow` (list length, header, body segments), then `mk_shelley_block` (which raises `AlignedValidFlagsError` where Haskell's block value is bottom). The transactions are kept as raw slices in that decode (`RAW_TX_PARTS`): `getHeader` reads none of them, and the strict transaction decode is the block codec's (`register_block_decoders`) and the era ledger's. A raw Byron `CardanoBlock` raises `ByronBlockNotSupported`: its decode needs the Byron codec config's epoch slots, which `_get_header` is not given.

**Implications:** the header the ledger validates is Haskell's for every Shelley-based block: on the Shelley-based blocks of the Haskell-written preview ImmutableDB fixture (Alonzo and Conway) and of the devnet Conway chain its bytes are the secondary index's header slice, it equals `decodeDiskDep` of those bytes, and its hash is the index's `headerHash`; the three shapes give one header (`packages/vibe-cardano/tests/consensus/test_ext_ledger_get_header.py`). A raw block whose transactions would fail Haskell's strict decode still has a header here; no verdict follows from that, because the ledger rules run before `validateHeader` (`applyHelper`) and the era ledger decodes the block itself. The raw path decodes the block's structure once per call (`_block_slot` and `validateHeader` each call it); the ChainDB hands decoded blocks, so this cost is the library sink's only. With it the library sink's `test_ledger_sink_verdicts` cases get past `getHeader` and stop at the HFC tick's Conway era ledger (m7.4.25), still registered divergences.

**Status:** done for the Shelley-based eras (m7.3.8e, VNODE-646; prepared CPH-M1, with VNODE-680; CPH-M1 stays open on `docs/status/m7.3.8.toml` until M7.6.9d, the C2 cutover, merges). Held: raw Byron blocks (M7.4.27, VNODE-584).

**Discovered during:** M7.3.8e (wave X, C2 prep)

---

## Consensus — the snapshot `ExtLedgerState` codec takes no `CodecConfig` and reads the state file in memory

**Spec reference:** none (storage format). Haskell: `encodeDiskExtLedgerState`/`decodeDiskExtLedgerState` (`Ledger/Extended.hs:440-453, 507-520`), `encodeHeaderState`/`decodeHeaderState` (`HeaderValidation.hs:728-750`), `readExtLedgerState`/`writeExtLedgerState` and `decodeLBackwardsCompatible` (`Storage/LedgerDB/Snapshots.hs:383-414, 461-512`), `readIncremental` (`Util/CBOR.hs:198-232`).

**Era:** Shelley to Conway (Byron's `AnnTip` and ledger state are DEFER-LOW; Dijkstra is `UnsupportedEra`)

**Spec says:** nothing.

**Haskell does:** decodes the `state` file incrementally from disk with `decodeDiskExtLedgerState ccfg`, the Cardano `CodecConfig` passed down to every era's disk decoder (only Byron's ledger decoder reads it, for the epoch slots). A decoder failure is `ReadFailed` with the file offset; unconsumed bytes are `TrailingBytes`; an envelope of another version is `UnknownVersion`.

**Delta:** `consensus.ledger.snapshot` reads the whole file from a `bytes` or `mmap` (the LedgerDB's reader maps the file; the large `NewEpochState` maps can stream into the `StateStore`), and takes no `CodecConfig`: no Shelley-based disk decoder reads it and Byron's ledger state is kept undecoded. The contract functions `extended.decode_disk_ext_ledger_state(codec_cfg, data)` and `encode_disk_ext_ledger_state(codec_cfg, st)` accept it and ignore it. The failures map onto Haskell's: `DecoderErrorDeserialiseFailure` with the empty label and the offset (`ReadFailed`), `DecoderErrorLeftover` (`TrailingBytes`), `UnknownSnapshotEncodingVersion` (`UnknownVersion`), `InvalidSnapshotStart` (a file that starts with neither envelope). The ledger lane's `shelley/snapshot_codec.py` (M7.4.19) still has its own `ExtLedgerState` strip that keeps the `AnnTip` and `PerasState` as opaque terms (the two `test_mithril_nes.py` divergences in `ledger-state.toml`); it becomes a consumer of this module in that lane.

**Implications:** a byte-level match with Haskell on every Shelley-based golden and on a db-analyser 11.2.4 devnet snapshot. Since M7.6.9d the node's LedgerDB loads every snapshot through it (`cardano_snapshot_codec`), so a Mithril boot starts from its `ExtLedgerState` and `HeaderState` (M7.3.14b, see "a Mithril boot replays the snapshot's header state" below), reading the whole `state` file in memory as before.

**Status:** open; closes with the ledger lane's switch of `snapshot_codec` to this module (M7.4.19).

**Discovered during:** M7.3.14a (VNODE-681)

---

## Consensus — a Mithril boot replays the snapshot's header state over the ImmutableDB headers only, then holds its nonces in the legacy `PraosState`

**Spec reference:** none (storage and start-up). Haskell: `initialize` and `replayStartingWith` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:532-707`), `loadSnapshot` (`.../Storage/LedgerDB/V2/InMemory.hs:227-275`), `reapplyBlockLedgerResult` (`.../Ouroboros/Consensus/Ledger/Extended.hs:386-400`), `tickHeaderState`/`revalidateHeader` (`.../HeaderValidation.hs:232-245, 544-560`).

**Era:** Conway (the replay); all (the snapshot choice)

**Spec says:** nothing about start-up.

**Haskell does:** loads the newest usable snapshot, ledger tables included, and reapplies every ImmutableDB block after its point, ledger rules and header together. The node then holds that `ExtLedgerState`, whose `headerStateChainDep` is the `PraosState` its ChainDB and forge read.

**Delta:** none since M7.6.9d. M7.3.14b first built an interim header-only replay (`consensus/ledger/header_replay.py`) for the legacy boot, converted to the legacy `PraosState`. The ChainDB cutover (M7.6.9d) landed first and boots through `open_chain_db`, whose LedgerDB `initialize` does what Haskell does, so the interim module and its legacy conversion were deleted when M7.3.14b merged main, unused. M7.3.14b's checks now run on that path (`packages/vibe-cardano/tests/node/test_boot_snapshot_header_state.py`): booting from db-analyser's snapshots 0, 671, 1293 and 1812 of the devnet chain replays 108, 57, 24 and 0 blocks and reaches the `PraosState` and `AnnTip` db-analyser wrote at slot 1812, byte for byte, with the snapshot ledger's protocol version (LIVE-8); a skipped epoch tick, a 400-slot `EpochInfo` and a start one block off the snapshot's tip miss those bytes; `tryNewestFirst` skips a v2 envelope, a missing `meta`, a bad checksum and a too-recent snapshot; a missing `state` or `tables` file stops the boot (`FsError`); a snapshot point the ImmutableDB lacks is `replayStartingWith`'s critical invariant violation. With a Byron-offset telescope (preprod's shape, synthetic) the nonces rotate at the HFC's epoch boundaries, and a header two epochs after the last rotates them once (CPH-10).

**Implications:** the nonces after a Mithril boot are Haskell's on the devnet chain and, through the env-gated preview A-to-B replay, on preview. The live check against a Haskell node on a fresh Mithril copy stays held (milestones.md).

**Status:** closed by M7.6.9d's boot; M7.3.14b's tests moved onto it.

**Discovered during:** M7.3.14b (VNODE-523)

---

## Consensus — with no usable ledger snapshot, a Mithril boot replays from genesis and stops at the first block of an era vibe-node cannot reapply

**Spec reference:** none. Haskell: `tryNewestFirst acc []` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:590-606`): `initFromGenesis`, then `replayStartingWith` from `Origin`.

**Era:** all

**Spec says:** nothing.

**Haskell does:** when every snapshot in `ledger/` is too recent, unreadable or of another encoding version (a v2 snapshot under 11.2.4 is `ReadSnapshotFailed`), starts from the genesis ledger state and replays the whole ImmutableDB, Byron included.

**Delta:** since M7.6.9d vibe-node does the same (`ledger_db/api.py` `initialize`). On the devnet chain (Conway from epoch 0) that replay reaches db-analyser's header state at the tip (`test_no_usable_snapshot_replays_from_genesis_to_haskells_tip`). On a chain with Byron or TPraos-era blocks (preview, preprod, mainnet) it stops at the first such block: only Conway has a ported era ledger, and the others raise `NotImplementedError` (DEFER-LOW, M7.4.27 / M7.3.18), so the node does not start. Before the cutover M7.3.14b's legacy boot raised `NoUsableLedgerSnapshot` here instead, naming each snapshot tried (Elder's decision of 2026-12-26, option (a)); that exception went with the legacy boot. The skipped snapshots are still traced, each as `InvalidSnapshot` with its failure.

**Implications:** a node pointed at a database whose snapshots Haskell would skip does not start, where Haskell would start after a full replay, and no wrong nonce reaches the forge or the header checks. The error names the era that cannot be reapplied, not the skipped snapshots (those are in the `InvalidSnapshot` traces before it).

**Status:** open until vibe-node replays Byron and TPraos (M7.4.27, M7.3.18). Elder confirmed on 2026-12-29 that the Haskell path (`tryNewestFirst []` -> `initFromGenesis` -> `replayStartingWith`) replaces the 2026-12-26 `NoUsableLedgerSnapshot` decision.

**Discovered during:** M7.3.14b (VNODE-523)

---

## Consensus — the hard-fork clock is an asyncio task with a non-STM summary cache and float sleeps

**Spec reference:** none. Haskell: `hardForkBlockchainTime` (`Ouroboros/Consensus/BlockchainTime/WallClock/HardFork.hs:68-176`), `runWithCachedSummary` (`HardFork/History/Caching.hs:37-58`) and `realHeaderInFutureCheck` (`MiniProtocol/ChainSync/Client/InFutureCheck.hs:134-176`) at ouroboros-consensus 5.5.0.0.

**Era:** all

**Spec says:** nothing about how the clock is scheduled.

**Haskell does:** forks the slot loop with `forkLinkedThread`, keeps the cached `Summary` in a `TVar` updated inside the `STM` query, and sleeps with `threadDelay (nominalDelay d)` (whole microseconds). `hardForkSummary` comes from the block type's `HasHardForkHistory` instance.

**Delta:** vibe's `SystemTime` is asynchronous, so the loop is a `ResourceRegistry.fork_linked_task` on the running event loop (its exception reaches the registry's owner, as a linked thread's does). `RunWithCachedSummary.cached_run_query` is a plain method: the cached summary is one attribute replaced by a single assignment, and a past-horizon answer is an exception, not `Left`. Sleeps are `asyncio.sleep` of the delay as a float number of seconds; every slot, onset and age computation stays an exact `Fraction`. `hardForkSummary` is always the hard fork block's (`combinator.ledger.hard_fork_summary`), the only `HasHardForkHistory` instance vibe has. The trace events are dataclasses passed to the tracer callable; there are no trace namespaces yet (EVID-14).

**Implications:** none observable: the slot, the time left, the in-future verdict and the slot-never-decreases rule are Haskell's, and they are checked against Haskell's `wallclockToSlot`/`slotToWallclock` answers (`tests/conformance/consensus/test_hard_fork_time_vectors.py`). A sleep can differ from Haskell's by less than a microsecond, and the loop reads the clock again after every sleep, so this cannot move a slot.

**In the node (M7.3.17b):** `runWith` calls `hardForkBlockchainTime` in its main thread, which blocks in `systemTimeWait` until the system start and then forks the slot loop with `forkLinkedThread registry "hardForkBlockchainTime"` (`Node.hs:547-563`, `HardFork.hs:68-92`). vibe's constructor is a coroutine whose loop is a task of the running event loop, so `node/run.py` (`_start_blockchain_time`) runs it in a linked thread labelled `hardForkBlockchainTime` with its own event loop (`resource_registry.asyncio_run`); the thread hands the `BlockchainTime` back through a `concurrent.futures.Future` and keeps its loop alive until shutdown, and the node's start-up blocks on the hand-over, as `runWith` blocks before the kernel and the network start. An exception before the hand-over is raised in the main thread (as Haskell's would be), one after it (`SystemClockMovedBack`) is linked and ends the node. The constants are Haskell's: `BackoffDelay 60`, `hfbtMaxClockRewind` 20 s, `hfbtGetLedgerState = ledgerState <$> ChainDB.getCurrentLedger`, `hfbtLedgerConfig = configLedger cfg`. `getSystemStart (configBlock cfg)` reads the Byron genesis start time, because `protocolInfoCardano`'s `TopLevelConfig` has no block config yet (entry "`protocolInfoCardano` builds the ledger and consensus configs and the initial state only"); it is the value Haskell's Byron block config gives (`byron/Ouroboros/Consensus/Byron/Node.hs:292-296`). The `TraceBlockchainTimeEvent` s are logged at warning, Haskell's severity for all three (`Ouroboros/Consensus/Tracing/Consensus.hs:2036-2044`), with the `forHuman` texts (`:2020-2034`) and UTC times: the hard fork clock's events are mapped with `fromRelativeTime systemStart` first, as Haskell's `hfbtTracer = contramap (fmap (fromRelativeTime systemStart)) (blockchainTimeTracer ...)` does (`Node.hs:558-561`; vibe's `map_trace_blockchain_time_event` is the derived `Functor`, `BlockchainTime/WallClock/Util.hs:59`), so `CurrentSlotUnknown` and `SystemClockMovedBack` name wall-clock times, not seconds since the system start. The namespace prefix `BlockchainTime.` and the Python log line are vibe's (EVID-14: trace namespaces are new); the times and texts are Haskell's. `packages/vibe-cardano/tests/node/test_blockchain_time_wiring.py` pins the arguments the node hands `hardForkBlockchainTime` (the constants, `getCurrentLedger`, the registry, the genesis system start), the exception before the hand-over reaching the main thread, a `SIGTERM` during the wait, and the tracer's UTC texts. None of this is visible to a peer: the node opens no connection before the hand-over, as Haskell opens none before `hardForkBlockchainTime` returns.

**Status:** kept, documented here.

**Discovered during:** M7.3.17a (VNODE-650); the node wiring in M7.3.17b (VNODE-684)

---

## Consensus — the Byron to Shelley translation handles the genesis UTxO but not AVVM balances

**Spec reference:** none (consensus). Haskell: `translateLedgerStateByronToShelleyWrapper` (ouroboros-consensus-cardano `Cardano/CanHardFork.hs:342-367`), `translateToShelleyLedgerState` and `translateUTxOByronToShelley` (cardano-ledger `Shelley/API/ByronTranslation.hs`), `genesisUtxo` (cardano-ledger `byron/ledger/impl/src/Cardano/Chain/UTxO/GenesisUTxO.hs`), `translateLedgerStateShelleyToAllegraWrapper` (`CanHardFork.hs:481-545`), `returnRedeemAddrsToReserves` (`Shelley/LedgerState/NewEpochState.hs:126-145`).

**Era:** Byron → Shelley, Shelley → Allegra

**Spec says:** the Shelley ledger spec's Byron translation turns every Byron UTxO entry into a Shelley one and stashes the redeem (AVVM) addresses. The Allegra translation returns their coin to the reserves.

**Haskell does:** the genesis Byron UTxO is `genesisUtxo`: one entry `TxInUtxo (hash addr) 0` per `nonAvvmBalances` address and one per AVVM key (`makeRedeemAddress`). The translation carries every entry over (the Byron `TxId` bytes become the Shelley `TxId`, the address becomes a bootstrap `TxOutCompact`; a zero-value output is dropped), takes `maxLovelaceSupply - sumCoinUTxO` as the reserves, stashes the redeem entries in `stashedAVVMAddresses`, and at the Allegra boundary deletes them from the UTxO table (`isBootstrapRedeemer`) and adds their coin to the reserves.

**Delta:** since M7.3.16 (VNODE-540) vibe builds `genesisUtxo` for `nonAvvmBalances` (`ledger.eras.byron.chain.genesis_utxo`: base58 address decode, the `Address` re-encoding, `blake2b-256` of the serialized address) and translates it as Haskell does (`translate_utxo_byron_to_shelley`; the reserves from the UTxO; the stash from `isBootstrapRedeemer`, `is_redeem_address`). Under LedgerDB V2 (decision A2) the translated UTxO lands in the Shelley state's `UTxOTables`, not in the NES, so that the Allegra translation (which stows only the stash) keeps it. AVVM balances need `makeRedeemAddress` and the redeem verification key type, which are not ported: a genesis with a non-empty `avvmDistr` builds a lazy UTxO that raises `AvvmBalancesNotBuilt` (m7.4.27) when first read, as Haskell's lazy `genesisUtxo` is only forced by the translation. A Byron start (mainnet, preprod) never reads it at start-up. Tested: `tests/conformance/consensus/test_cardano_initial_state_vectors.py` (the Conway devnet's three Byron balances equal Haskell's UTxO table entries byte for byte) and `packages/vibe-cardano/tests/consensus/test_cardano_initial_state.py` (base58 round trips for the devnet and preview genesis, zero-value drop, reserves, the lazy AVVM refusal).

**Implications:** a test network forked to a Shelley-based era at epoch 0 with Byron `nonAvvmBalances` now starts with Haskell's UTxO. A chain with AVVM balances (mainnet) can only cross into Shelley after m7.4.27, and needs the Byron ledger for replay anyway (DEFER-LOW). A Mithril-started node never crosses.

**Status:** narrowed by M7.3.16; AVVM kept (m7.4.27, VNODE-584). The empty-snapshot step is closed by m7.4.13. Since the M7.3.15 checks (VNODE-530) the table diff these two boundaries produce is compared with Haskell's: the Shelley → Allegra row of `translate_era` reports `diff_deletes` 0 for the golden `LedgerState_Shelley` (an empty stash), and vibe's count, the outputs of the input state's `stashedAVVMAddresses`, is the same (`test_translation_diff_counts_match_haskell` in `tests/conformance/test_era_translation_vectors.py`; a mutation with a two-output stash gives 2). The Byron → Shelley inserts (the translated UTxO) have no Haskell row: the golden `LedgerState_Byron` holds a non-empty Byron UTxO, which needs the Byron ledger codec (m7.4.27), so that row is held off in `docs/development/milestones.md` (S1/S3/S5).

**Discovered during:** M7.3.15 (VNODE-530); narrowed in M7.3.16 (VNODE-540)

---

## Consensus — `protocolInfoCardano` builds the ledger and consensus configs and the initial state only

**Spec reference:** none (consensus). Haskell: `protocolInfoCardano` and `mkInitExtLedgerStateCardano` (ouroboros-consensus 88ae3dbc `ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:495-530, 880-960`), `seedInitialStakeSnapshots` (`Node.hs:378-411`), `injectInitialExtLedgerState` (`ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Embed/Nary.hs:290-360`), cardano-ledger 8af7a3a9 `initialLeiosMaxKeyAge` (`libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:137-146`).

**Era:** every era (start-up)

**Spec says:** nothing.

**Haskell does:** returns `ProtocolInfo { pInfoConfig, pInfoInitLedger }` and the block forgings. `pInfoConfig` is the full `TopLevelConfig`: the HFC consensus, ledger, block, codec and storage configs and the checkpoints. `pInfoInitLedger` is the Byron genesis `ExtLedgerState` injected at slot 0 into the first era (`extendToSlot 0` through every `AtEpoch 0` boundary, the chain-dependent state aligned with `translateChainDepState`), then, in the current era only, `injectIntoTestState` and `seedInitialStakeSnapshots` (go and set from mark for `AtEpoch 0`, set only for `AtEpoch 1`). `initialLeiosMaxKeyAge` is a lazy field of the seeded `mkSetSnapShot`.

**Delta:** `consensus.hardfork.cardano.node.protocol_info_cardano` builds the ledger config, the consensus config (the Praos partial configs; the PBft and TPraos partial configs are `None` until their protocols are built, M7.3.18 and the Byron ledger), the checkpoints and `pInfoInitLedger` as Haskell does. The codec and storage configs are `None` (their owners build them where they are used). The block config is `CardanoBlockConfig` of the eight eras since M7.8.12e (`cardano_block_config`); before that it was `None` too, and LocalStateQuery's `GetSystemStart` failed on it. Since M7.3.17b the node's `getSystemStart` reads it too (`node/run.py` `_system_start`), falling back to the Byron genesis start time only for a config built without a block config. The block forgings are built by the node's credentials path, not here. `initialLeiosMaxKeyAge` is computed only when the mark snapshot has a non-zero Leios committee size (no era before Dijkstra has one), because 11.2.4 accepts an epoch length of 0 at this point and fails later with `divide by zero` (the start-up goldens `shelley_epoch_length_zero`). The Peras state is `NoPerasEnabled` as at `Origin`. The pre-Conway `injectIntoTestState` (`shelleyRegisterInitialFundsThenStaking`, Alonzo and Babbage after `alonzoInjectCostModels`) is `ledger.eras.shelley.pre_conway_transition`; the Conway one is m7.4.18's.

**Implications:** an empty-database start feeds the LedgerDB this state through `open_chain_db`'s `lgrGenesis` (since M7.6.9d; before, `node/run.py` fed the kernel directly), as Haskell's `initFromGenesis` does, so the forge loop's sigma on a devnet is the genesis `nesPd` from slot 0. The `None` configs are not read on that path.

**Evidence:** `tests/conformance/consensus/test_cardano_initial_state_vectors.py` against the 11.2.4 Conway devnet db-analyser snapshot at slot 1349 (no transaction before it, so its stake is the genesis stake): the nine UTxO table entries byte for byte, `nesPd` equal to the snapshot's and to the pinned oracle's `protocol_ledger_view` and `ledgerViewForecastAt` (3 pools, sigma 1/3 each), the 3 pools, 3 DReps, 3 delegations, committee state, committee, constitution and current parameters equal, the forge loop's sigma at slots 1, 499, 500 and 999; the 270 start-up goldens (both dialects) including `shelley_initialfunds_neg_coin`, which needed the injection. `pInfoInitLedger` itself is checked through M7.4.18's oracle item: with the devnet's empty block 0 applied (`tickThenApply` and `tickThenReapply`), vibe writes the snapshot `state` and `tables` files byte for byte as db-analyser 11.2.4 wrote them after block 0 (`tests/conformance/test_genesis_block0_state.py`). A direct `init_ext_ledger_state` oracle op is not needed for that (its test stays skipped).

**Status:** open for the `None` configs (their owners) and the 48 h devnet sync from slot 0 (devnet window 8; `docs/status/m7.3.16.toml` is `merged` until then). The `pInfoInitLedger` check is closed by M7.4.18's byte-equal evidence (C1 close-out).

**Discovered during:** M7.3.16 (VNODE-540)

---

## Consensus — the cross-era forecasts wait for the TPraos forecast, the later-slot forecast and the Babbage gov state

**Spec reference:** none (consensus). Haskell: `crossEraForecastByronToShelleyWrapper` (`Cardano/CanHardFork.hs:419-475`), `forecastAcrossShelley` (`Shelley/ShelleyHFC.hs:300-345`), `crossEraForecastBound` (`HardFork/Combinator/Forecast.hs`).

**Era:** every boundary

**Spec says:** nothing.

**Haskell does:** forecasts a ledger view across a boundary. Inside the bound (`boundSlot + stabilityWindow` from Byron, `crossEraForecastBound` otherwise) it takes the source era's forecast, translated (TPraos → Praos at Alonzo → Babbage). At or past the bound it returns `OutsideForecastRange`.

**Delta:** `consensus.hardfork.cardano.can_hard_fork.forecast_byron_to_shelley` and `forecast_across_shelley` port the bounds, the error and the translation. `crossEraForecastBound` and the Praos `ledgerViewForecastAt` are ported (m7.3.11a, `consensus.forecast`), so `forecast_across_shelley` now runs the source era's forecast inside the bound, with three limits: (1) out of Shelley … Alonzo `ledgerViewForecastAt` is the TPraos instance (`forecastToTPraosLedgerView`, plan module 3.18), so those eras raise `NotImplementedError` naming m7.3.18 rather than answer with a Praos-shaped view; (2) a slot after the tip takes the ledger's `futureForecast` (TICKF, m7.4.24), which needs the era config completed with the HFC summary's `EpochInfo`; (3) out of Babbage the forecast reads the gov state through the Conway record layout (the 3.11a entry above), so the Babbage golden ledger state fails to decode. From Byron the forecast is `mkInitialShelleyForecast` (m7.4.24), so inside the bound it raises `NotImplementedError`. Haskell turns a failure of the inner forecast into `error`; vibe lets the inner `OutsideForecastRange` through, which Haskell says cannot happen (`futureLedgerView`'s bounds are never below `maxFor`). Tested: `OutsideForecastRange` from Byron and across Shelley-based eras, and the 3.18 refusal out of the Shelley, Mary and Alonzo golden ledger states.

**Implications:** header validation across an era boundary from a node in the earlier era cannot use a forecast yet. A Conway node has no later era to forecast into.

**Status:** open; closes with m7.3.18 (TPraos forecast, VNODE-585, DEFER-LOW), m7.4.24 (TICKF, VNODE-581), and the typed pre-Conway gov state in the ledger view. Part 3.11b (VNODE-709) added nothing across eras: the kernel's ledger view refuses a non-Praos held state and assumes no era transition after the held one.

**Discovered during:** M7.3.15 (VNODE-530)

---

## Consensus — Byron headers have no tiebreaker view or tentative header view (DEFER-LOW)

**Spec reference:** none (consensus). Haskell: `mkPBftTiebreakerView` and the `ConsensusProtocol (PBft c)` instance (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Protocol/PBFT.hs:144-170`), Byron's `BlockSupportsProtocol` (`vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Ledger/Block.hs`), `instance BlockSupportsDiffusionPipelining ByronBlock via SelectViewDiffusionPipelining` (`.../Byron/Node.hs:345-347`), `hardForkChainSel` (`vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/CanHardFork.hs:178-183`).

**Era:** Byron

**Spec says:** nothing.

**Haskell does:** a Byron header has the PBFT tiebreaker view (`PBftTiebreakerView (headerToIsEBB hdr)`, `score IsEBB = 1`), its select view is `SelectView (blockNo hdr) view` and its tentative header view is that select view. Byron against a Shelley-based era is `NoTiebreakerAcrossEras`.

**Delta:** the PBFT view, its order and `SimpleChainOrder` are ported (`consensus/protocol/pbft.py`), and so are `SelectViewDiffusionPipelining` for Byron's slot of the HFC pipelining dictionary and the Byron/Shelley `NoTiebreakerAcrossEras` rule (`consensus/hardfork/cardano/chain_sel.py`). Reading the view from a Byron header is not: `tiebreaker_view`, `select_view` and `tentative_header_view` raise `ByronBlockNotSupported` for era 0. Since M7.7.9c the hard fork block carries the typed Byron block and header (`consensus/byron/serialisation.py`, M7.2.13a), and `get_header` and `header_to_is_ebb` answer for them as Haskell's `GetHeader` does (`HardFork/Combinator/Block.hs:58-76`, `Byron/Ledger/Block.hs:154-189`); the views were left to the Byron chain-selection work. The Dijkstra slot (era 7) raises `UnsupportedEra`.

**Implications:** none on preview, preprod or mainnet today: their volatile chains are Conway, and the ChainDB never compares a Byron header. A node syncing Byron from genesis through the ported ChainSel needs the Byron views; the typed Byron header they read exists since M7.7.9c.

**Status:** DEFER-LOW; closes when the Byron views are read from the typed header (`tiebreakerView _ = mkPBftTiebreakerView`, `Byron/Ledger/PBFT.hs:76`; `mkPBftTiebreakerView`, PBFT.hs:151-153).

**Discovered during:** M7.6.6b, ChainSel's Cardano instances

---

## Consensus — vibe's era translations return no table diff; the diff is derived and checked against Haskell's

**Spec reference:** none (consensus, UTxO-HD). Haskell: `translateLedgerStateWith` of `TranslateLedgerState` returns `LedgerState blk' DiffMK` (`HardFork/Combinator/State/Types.hs`); `translateLS` in `extendToSlot` (`HardFork/Combinator/State.hs:327-330`); `translateLedgerStateByronToShelleyWrapper` (`valuesAsDiffs . unstowLedgerTables`, `Cardano/CanHardFork.hs:342-367`), `translateLedgerStateShelleyToAllegraWrapper` (`avvmsAsDeletions`, :481-545), the Allegra … Conway wrappers (`noNewTickingDiffs`, :560-711).

**Era:** every boundary

**Spec says:** nothing (the ledger specs have no tables).

**Haskell does:** each translation returns the new era's state with a UTxO table diff: inserts for every output of the translated Byron UTxO, deletes for every stashed AVVM output at Shelley → Allegra, and an empty diff at every other boundary. `upgradeTxOut` keeps every output's compact constructor and memoised bytes (`upgradeAlonzoTxOut`, `upgradeBabbageTxOut`, `translateDatum`, `translateTimelock`).

**Delta:** `consensus.hardfork.cardano.can_hard_fork` returns the translated `ShelleyLedgerState` alone; the table diff is the LedgerDB's to apply (plan module 6.3), and `upgradeTxOut` is the identity on vibe's `CompactTxOut` (its MemPack bytes). The diff is checked rather than carried: `vibe.tools.oracle.era_translation_vectors.vibe_translation_diff` derives vibe's counts from the input and output states (Byron → Shelley: the output's UTxO, counted in its `NewEpochState` and in its `shelley_ledger_tables`, where M7.3.16's Byron → Shelley translation unstows the genesis UTxO; Shelley → Allegra: the input's stash; otherwise none, and the state's tables must be unchanged). Evidence on the pinned e3 image: the counts equal `diff_inserts` / `diff_deletes` on all five `translate_era` rows of `vectors.json` and on the 11 accepted rows of `datum_memo_probes.json`; no translated state of the 11 rows of `vectors.json` or the 11 accepted probes holds an `UndecodedTerm` (`undecoded_terms`, which walks every `Mapping`, including the `MappingProxyType` maps the states are built from); and the 18 probes (inline datums with non-canonical CBOR, a datum that is not `Data`, datum hashes, native and Plutus reference scripts, and 7 refused inputs) give Haskell's translated bytes or Haskell's refusal offset (`tests/conformance/test_datum_memo_probe_vectors.py`). Mutations: a two-output AVVM stash gives 2 deletes, a translation that touches the tables is refused, an `UndecodedTerm` put back into a translated state, as a field or inside a read-only map, is found at its path, the translated UTxO moved into the tables still counts as inserts, and a canonically re-encoded inline datum no longer equals Haskell's bytes.

**Implications:** none for verdicts while the derived counts agree. When the LedgerDB applies a Byron → Shelley or Shelley → Allegra translation with a non-empty UTxO or stash (m7.4.27, DEFER-LOW), it has to produce these diffs itself; the check above then compares them.

**Status:** kept (structural: vibe's LedgerDB, not the translation, owns the tables). Checked since M7.3.15 (VNODE-530; closes BHFC-5 and BHFC-9 together with the devnet items held off in `docs/development/milestones.md`).

**Discovered during:** M7.3.15 (VNODE-530)

---

## Consensus — the forge loop's ledger view is the forecast from the ledger state at bcPrevPoint

**Spec reference:** none (consensus); Ouroboros Praos (the stability window of 3k/f slots). Haskell (ouroboros-consensus 88ae3dbc): `forge` (`ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel/Forge.hs:72-149`): `withReadOnlyForkerAtPoint chainDB (SpecificPoint bcPrevPoint)` (`:91-98`), `getLedgerView` (`:327-356`) and `getTickedChainDepState` (`:358-375`); the hard fork `ledgerViewForecastAt`, `mkHardForkForecast` and `oneForecast` (`ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Ledger.hs:475-620`); the hard fork `tickChainDepState` and `checkIsLeader` (`HardFork/Combinator/Protocol.hs:198-306`); the Praos instance of `ledgerViewForecastAt` (`ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/SupportsProtocol.hs:55-127`); `meetsLeaderThreshold` (`ouroboros-consensus-protocol/.../Protocol/Praos.hs:541-561`).

**Era:** all (the residuals below: Byron, Shelley to Alonzo, and every era boundary)

**Spec says:** the slot leader's stake is its share of the stake distribution two epochs back; a view is only safe up to the stability window past the ledger tip.

**Haskell does:** for every slot, the forge takes the ledger state at `bcPrevPoint` from a read-only forker (`TraceNoLedgerState` when the point is gone, `TraceLedgerState` otherwise), forecasts the ledger view to the slot with the hard fork `ledgerViewForecastAt` (`OutsideForecastRange` traces `TraceNoLedgerView`; the current era's forecast, and across a known era end the next era's through `crossEraForecastWith`), ticks that state's `headerStateChainDep` with the view, and runs `checkShouldForge` with the hard fork `checkIsLeader`.

**Delta:** since M7.6.9d step 2 the forge loop does the same over the ported ChainDB (`node/forge_loop.py`: `get_block_context`, the forker at `bcPrevPoint`, `get_ledger_view`, `get_ticked_chain_dep_state`; `node/forge.py` `HardForkLeaderCheck` over `consensus/hardfork/combinator/protocol.check`). The kernel's one held `ExtLedgerState`, its interim views (decision D-I2), the legacy-copy pool distributions and the separate range bound against `bcPrevPoint` are deleted. What is left: (1) the hard fork forecast is the current era's only (`consensus/hardfork/combinator/ledger.ledger_view_forecast_at`): a slot past a known era end raises `NotImplementedError` (the cross-era forecast, M7.3.18, VNODE-585), where Haskell forecasts into the next era; past the last era's known end it is `OutsideForecastRange`, as Haskell's. (2) The era's own forecast exists for Babbage and Conway only: a ledger state in Shelley to Alonzo raises `NotImplementedError` (the TPraos forecast, M7.3.18) and a Byron one `ByronBlockNotSupported` (DEFER-LOW). In both cases the forge loop catches the `NotImplementedError` around `get_ledger_view`, `get_ticked_chain_dep_state` and `get_is_leader_proof`, logs it and forges nothing in the slot, with no trace event; the linked forge thread does not end (any other exception still does). (3) The chain-sync client still reads no ledger view (M7.7.13).

**Implications:** within an era the forge's stake and nonce are Haskell's, every epoch of the forecast range included, so vibe-node leads in exactly Haskell's slots. Residual (1) costs only the slots between a known era end and the stability window, on a chain whose next era is already scheduled; residual (2) only a chain whose tip is in a pre-Babbage era. No target network (preview, preprod, mainnet, the devnet, all in Conway) reaches either today. Neither changes which blocks vibe-node accepts.

**Evidence:** `packages/vibe-cardano/tests/node/test_kernel_ledger_view.py` over the node's own ChainDB on the frozen 11.2.4 devnet database (the forecast at the tip equals Haskell's `nesPd`, past the boundary Haskell's mark distribution, `OutsideForecastRange (1812, 2113, slot)` past `maxFor`, `PointNotOnChain` for a point the forker does not have, and the real loop's trace order: `TraceStartLeadershipCheck`, `TraceBlockContext`, `TraceLedgerState`, `TraceLedgerView`, then the leadership verdict); `tests/conformance/consensus/test_kernel_ledger_view_vectors.py` (the forge's view from vibe's decode of the db-analyser snapshots at slots 1349 and 1358, against the 3.11a vectors, and Haskell's `OutsideForecastRange` past `maxFor`; on the M7.0.12 PV 10 to 11 devnet boundaries, `hardfork-pv11`, the next epoch's view at its first slot and at `maxFor - 1` has the size limits, protocol version and pool distribution of Haskell's ledger after the boundary: 11.0 after the enacting boundary while the state says 10.0, and 10.0 kept at the ratifying one, `test_forge_next_epoch_view_has_haskells_post_boundary_pparams`, M7.3.11); `tests/conformance/consensus/test_cardano_initial_state_vectors.py` sections (4) and (5) (an empty database, and epochs 2 to 4 of a genesis start); `packages/vibe-cardano/tests/node/test_forge_leader_oracle.py` (all 600 `checkIsLeader` oracle answers through `HardForkLeaderCheck`); `test_a_forecast_not_ported_logs_and_skips_the_slot` in `test_kernel_ledger_view.py` (a `NotImplementedError` and a `ByronBlockNotSupported` from the forecast: the loop forges nothing and keeps running).

**Status:** closed for the range exit (M7.6.9d, milestones row "the kernel's range exit") and for stake exactness (the row "exactness of the leader-check stake from the second epoch after the held state"). Residual (1) and the TPraos half of (2) are M7.3.18 (VNODE-585); the Byron half of (2) is DEFER-LOW; (3) is M7.7.13. The TICKF pparams half of the next-epoch view is M7.4.24's library, used as it is, and checked on a real PV 10 to 11 boundary by M7.3.11.

**Discovered during:** M7.3.11b (VNODE-709); rewritten by M7.6.9d step 2

## Consensus — an empty-DB start seeds the legacy stake copy from pInfoInitLedger (interim)

**Spec reference:** Shelley ledger spec, SNAP (stake distribution snapshots) and NEWEPOCH. Haskell: cardano-ledger 8af7a3a9 `snapTransition` (`eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Snap.hs:77-102`), `snapShotFromInstantStake` (`libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:619-631`), `resolveActiveInstantStakeCredentials` (`libs/cardano-ledger-core/src/Cardano/Ledger/State/Stake.hs:220-246`), Conway `newEpochTransition` (`updateRewards` before EPOCH, `eras/conway/impl/src/Cardano/Ledger/Conway/Rules/NewEpoch.hs:168-175`; `pd' = ssStakeMarkPoolDistr`, `:178`); ouroboros-consensus 88ae3dbc `protocolInfoCardano`'s `pInfoInitLedger` (`ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:880-960`).

**Era:** Babbage, Conway (Praos); a Byron-start state is left alone.

**Spec says:** at each epoch boundary SNAP takes the mark snapshot of the current stake (UTxO stake per credential plus the account balance of each registered, delegating account), and NEWEPOCH installs the previous mark's pool distribution as `nesPd`.

**Haskell does:** the LedgerDB of an empty database starts from `pInfoInitLedger`, and every boundary runs NEWEPOCH on the ledger state the applied blocks produced: `applyRUpd` credits the rewards, then EPOCH's SNAP takes the mark from the instant stake and the accounts.

**Delta:** vibe-node does not apply blocks to its held ledger state yet (M7.4.25, M7.6.9); from the second epoch after the held state its ledger view reads the epoch-boundary hook's pool distribution, computed from the kernel's legacy stake copy. On an empty database `node/run.py` seeded that copy from `pInfoInitLedger` until M7.6.9d (`seed_legacy_stake_copy_from_genesis`, since then a test-only helper in `test_cardano_initial_state_vectors.py`): per credential the instant stake plus the registered account's balance, the accounts as the registration index, their pool delegations, and the `PState` pools rebuilt with `stakePoolStateToStakePoolParams`. The copy has no reward accounting, so from epoch 3 of a genesis start its stake lacks the reward balances Haskell's mark includes. The seed is a no-op on a non-empty database and on a copy a Mithril bootstrap or a replay already wrote.

**Implications:** forge-side only (chain-sync does not read this view, so no inbound verdict changes). Epoch 2 of a genesis start is exactly Haskell's (the whole `PoolDistr`) on a chain with no transaction before the first boundary's first block (the measured devnet chains); a transaction there moves it off Haskell's (the genesis UTxO is not in the Arrow LedgerDB, and the boundary hook runs after the new epoch's first block; M7.3.16c review). From epoch 3 each pool's sigma is the genesis share where Haskell's includes the rewards; on the epoch-boundary devnet chain one pool's sigma is 1/3 where Haskell's is 0.333185 in epoch 4, so in a slot whose VRF value falls between the two thresholds vibe-node would forge a block the Haskell nodes reject (`VRFLeaderValueTooBig`), and the gap grows as rewards accrue. Since M7.3.16c the forge does not lead on the copy at all: it fails closed from epoch 2 of a genesis start (deliberate deviation "the forge fails closed when its leader-check stake is not the ledger's"), so the residual is the view's value only. Held off with the legacy copy (milestones S1/S3/S5, the M7.3.16b rows).

**Evidence:** `tests/conformance/consensus/test_cardano_initial_state_vectors.py`: on the Conway devnet (slot 1349) sigma in epoch 2 equals Haskell's `nesPd`, and the unseeded run gives 0 (mutation); the seed's `mark_pool_distr` equals vibe's SNAP of `pInfoInitLedger` and its `ssStakeMarkPoolDistr`, and, seeded from Haskell's slot-1348 state whose accounts hold rewards, vibe's SNAP of that state (mutation: dropping the balances fails); on the `epoch-boundary/chain` devnet (Haskell states at slots 1348, 1898 and the oracle's tick to 2000) epoch 2's `PoolDistr` is Haskell's exactly, and in epochs 3 and 4 vibe's per-pool stake plus the delegator's credited reward balance is Haskell's, with equal VRF keys (the strict xfail `test_sigma_at_epochs_3_and_4_of_a_genesis_start_is_haskells` pins the residual). ~~`run.py`'s boot seeds an empty database and leaves a non-empty one alone.~~ Since M7.6.9d the boot does not seed (it opens through `open_chain_db`); `seed_legacy_stake_copy_from_genesis` is a test-only helper in that test file.

**Status:** closed in M7.6.9d (step 2): the forge reads the forecast of the ledger state at `bcPrevPoint` (entry "the forge loop's ledger view is the forecast from the ledger state at bcPrevPoint"), so nothing reads the legacy copy's pool distribution; `seed_legacy_stake_copy_from_genesis`, the kernel's pool distributions and the fail-closed gate are deleted, and the epoch-3 and epoch-4 sigma test passes. ~~interim (M7.3.16b, VNODE-746, Elder-approved 2026-12-26). The seed and the forge's fail-closed gate (M7.3.16c) go together. Deleted when the ledger's own boundary (M7.4.23a, M7.4.15b) runs on applied blocks and the M7.4.25 / M7.6.9 cutover lands (owner m7.6.9 / S6 with m7.4.23a / S4b; gate C2)~~; M7.8.18 deletes the rest of the legacy copy (`_cred_stakes`, the delegation state, the journal) with `sync.replay`.

**Discovered during:** M7.3.16 review (PR #274)

## Consensus — ChainSync jumping: the dynamo is replaced only for a rollback past its last jump

**Spec reference:** none in the Ouroboros Genesis paper (CSJ is an engineering component of the Haskell node). Consensus's own Genesis design document, at ouroboros-consensus 88ae3dbc `docs/website/contents/references/miscellaneous/genesis_design.md:337-338` ("The {Dynamo} is a peer chosen to run full ChainSync. It has never sent MsgAwaitReply or MsgRollBack."). Haskell: `onRollBackward` and `onAwaitReply` (`ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client/Jumping.hs:513-566`).

**Era:** all (Genesis mode only; CSJ is off in Praos mode)

**Spec says:** the design document describes the dynamo as a peer that has never sent `MsgAwaitReply` or `MsgRollBack`.

**Haskell does:** `MsgAwaitReply` disengages the dynamo (J:555-557), but a rollback disengages it only when the rollback slot is before the slot of its last jump instruction (`slot < lastJumpSlot`, J:536-540). A dynamo that rolls back within the headers it served since its last jump stays the dynamo. Two more places in the same document differ from the code: its suggested bucket capacity of 5000 tokens (`genesis_design.md:603`; the code's default is 100 000, `Node/Genesis.hs:174`) and its statement that jumpers earn tokens for an accepted jump (`genesis_design.md:380`; only `checkLoP` grants tokens, `MiniProtocol/ChainSync/Client.hs:1976-1994`); both are M7.7.14's.

**Delta:** vibe follows the code. `on_roll_backward` (`network/chainsync_jumping.py`, M7.7.15a) disengages the dynamo only when `slot < last_jump_slot`, with `Origin` before every slot.

**Implications:** none against Haskell; the delta is between the design document and the Haskell code. A port written from the document would replace honest dynamos on short rollbacks, change which peer serves headers, and so change the LoE fragment and the GDD's comparisons while syncing.

**Evidence:** `packages/vibe-cardano/tests/network/test_chainsync_jumping.py` (`test_dynamo_rolling_back_before_its_last_jump_is_replaced`, `test_dynamo_at_origin_never_rolls_back_before_its_last_jump`); Haskell's own governor runs, to be replayed by `tests/conformance/network/test_csj_governor_vectors.py` (pending: the pinned M7.0.16 `genesis-traces` image has no `Jumping` operation-sequence subcommand, T1(e)).

**Status:** recorded; vibe matches the Haskell code. [Genesis mode](../../development/genesis-mode.md), M7.7.15 (VNODE-794).

**Discovered during:** M7.7.15a (VNODE-794)

## Consensus — Genesis configuration: aeson's decode-error texts are not ported

**Spec reference:** none (configuration parsing). Haskell, cardano-node 11.2.4 (20629111): `pncConsensusMode <- Last <$> v .:? "ConsensusMode"` and `pncGenesisConfigFlags <- Last <$> v .:? "LowLevelGenesisOptions"` (`cardano-node/src/Cardano/Node/Configuration/POM.hs:398, 410`), `instance FromJSON GenesisConfigFlags` (`cardano-node/src/Cardano/Node/Orphans.hs:49-59`), the file read with `decodeFileThrow` (`POM.hs:1067`); the messages are aeson 2.2.5.1's own `FromJSON` instances (`Integer`, `Word64`, `DiffTime`, `Bool`, `withObject`, the generic sum-type tag parser), a dependency pinned by the 11.2.4 freeze and not vendored.

**Era:** all (node start-up, Genesis mode configuration)

**Spec says:** nothing.

**Haskell does:** refuses a malformed `ConsensusMode` or `LowLevelGenesisOptions` with aeson's path and message. Measured by the M7.0.16 `genesis-traces` image (`tests/conformance/vectors/genesis/config.jsonl`, the 8 refused rows), for example `Error in $.LowLevelGenesisOptions.BucketRate: parsing Integer failed, unexpected floating number 1.5`, `Error in $.LowLevelGenesisOptions.CSJJumpSize: parsing Word64 failed, value is either floating or will cause over or underflow -1.0` and `Error in $.ConsensusMode: parsing Cardano.Network.ConsensusMode.ConsensusMode failed, expected one of the tags ["GenesisMode","PraosMode"], but found tag "Genesis"`. On the legacy path the node raises this as the YAML reader's `ParseException`, not as a `NodeConfigurationError` (`CardanoConfigResolve.hs:167-175`).

**Delta:** `vibe.cardano.node.pom` refuses exactly the same 8 rows, at the same JSON path, and accepts the other 33 with every resolved field equal (`consensus_mode`, the `GenesisConfigFlags`, every field of the `GenesisConfig`). Its messages are its own readers' (`unknown value 'Genesis'`, `expected an integer, but encountered 1.5`, `-1 is out of range`, `expected Bool, but encountered str`, Python type names where aeson writes `String`, `Array`), and `build_node_configuration` wraps them as `Error in creating the NodeConfiguration: <file>: <key>: <message>`.

**Implications:** start-up only. The node refuses exactly the configurations Haskell refuses and runs the same Genesis configuration for every accepted one; only the explanatory text differs. No block, header or transaction is judged differently. The comparison is `test_vibe_rejection_texts_match_haskell`, one strict xfail per refused row (`tests/conformance/divergences/consensus.toml`); the verdicts, paths and fields are `test_vibe_matches_haskell_genesis_config`, which passes on all 41 rows.

**Status:** kept. Porting aeson's messages to the node configuration readers belongs with M7.2.10c (VNODE-677), which ports aeson's error texts through `vibe.cardano.ledger.core._aeson`.

**Discovered during:** M7.3.19a (VNODE-784), replaying the frozen M7.0.16 config vectors.
