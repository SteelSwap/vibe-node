# Block Production — Critical Gap Analysis

**28 critical gaps** where the spec and Haskell diverge in consensus-affecting ways.
Each gap must be matched to Haskell behavior exactly.

**Severity:** critical = must match Haskell behavior exactly (consensus-affecting)

---

## 1. 00388d12

**Era:** multi-era

**Spec says:** Block production MUST be disabled while the node is not up to date (syncing/catching up to chain tip). It should only be enabled once the node considers itself caught up.

**Haskell does:** Three independent layers prevent forging while syncing:

**Layer 1 — `CurrentSlotUnknown` (Hard Block):** The forge loop runs via `knownSlotWatcher` (NodeKernel.hs:548) which reads `getCurrentSlot` from a TVar. If the ledger tip is beyond the **safe zone** (`3k/f` slots = ~36 hours on mainnet), `wallclockToSlot` throws `PastHorizonException` → `CurrentSlotUnknown` → the STM transaction `retry`s and the forge loop cannot fire. Backoff: 60 seconds. Files: `BlockchainTime/API.hs`, `BlockchainTime/WallClock/HardFork.hs:166`.

**Layer 2 — `OutsideForecastRange` (Soft Block):** Even if the slot IS known, `forecastFor` (NodeKernel.hs:608-625) gets a `LedgerView` for the current slot. If `currentSlot` exceeds `stabilityWindow` slots ahead of the ledger tip → `OutsideForecastRange` → `exitEarly`. Comment: "we probably don't /want/ to produce a block; we are most likely missing blocks."

**Layer 3 — GSM (Indirect):** The Genesis State Machine (GSM.hs) does NOT directly gate forging but controls peer selection. States: PreSyncing → Syncing → CaughtUp. CaughtUp when all ChainSync peers idle AND no better candidate. `maxCaughtUpAge` = 20 minutes (Node.hs:1101).

**Delta:** The Phase 1 pipeline reported "no implementing code found" — this was a false negative. The code exists across 3 layers in 3 different files. The safe zone threshold (`3k/f`) is the primary gate, not a simple slot-distance check.

**Implications:** Our forge loop uses `if slot - tip_val.slot > 10: return None` — a hardcoded 10-slot threshold that doesn't match any Haskell mechanism. We need: (1) safe zone / horizon concept for `CurrentSlotUnknown`, (2) `forecastFor` range check, (3) the 10-slot threshold should be replaced with a proper stability-window-based check.

**Our status:** PARTIAL — we have a sync gate (10-slot threshold) but it doesn't match Haskell's 3-layer architecture

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 2. 06eb85d9

**Era:** shelley-ma

**Spec says:** evalMPSScript takes 6 inputs: (1) the script being evaluated, (2) the PolicyID of the asset being forged, (3) the current slot number, (4) a set of key hashes for MSig compatibility, (5) the transaction body, and (6) the inputs of the transaction as a UTxO finite map (TxIn → UTxOOut with addresses and values).

**Haskell does:** No implementing Haskell code was found for evalMPSScript.

**Delta:** The function evalMPSScript is specified but has no corresponding Haskell implementation provided. This means we cannot verify whether the implementation matches the spec's 6-argument signature, nor confirm the behavior of script evaluation against monetary policies.

**Implications:** The Python implementation must faithfully implement the 6-argument interface as described in the spec. Without a reference Haskell implementation to compare against, we must derive all behavior from the spec alone. Special attention is needed for: (a) ensuring the UTxO map correctly resolves TxIn to (address, value) pairs, (b) the interaction between MSig key hash sets and MPS script evaluation, and (c) correct threading of the current slot number for time-locked policies.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 3. 0e2f1955

**Era:** shelley

**Spec says:** The actual reward for a stake pool is calculated by poolReward, where p̄ = n / max(1, N̄) is the ratio of blocks produced by the pool to total blocks, and the result satisfies 0 ≤ ⌊p̄ · maxP⌋ ≤ maxP for all γ ∈ [0,1]. The reward is non-negative and bounded by maxPool.

**Haskell does:** The Haskell implementation computes maxP via maxPool (which uses a0, nopt, sigma, pledge ratio), then computes appPerf = mkApparentPerformance(decentralization, sigmaA, blocksN, blocksTotal), and finally poolR = floor(appPerf * maxP). If pledge > ostake (owner stake), maxP is set to 0 (mempty). The apparent performance calculation incorporates the decentralization parameter (ppDG), which modulates

**Delta:** The spec describes p̄ as simply n/max(1,N̄), but the Haskell code uses mkApparentPerformance which factors in the decentralization parameter (ppDG) and sigmaA (active stake fraction). The apparent performance may differ from the simple block ratio. Also, the pledge-exceeds-owner-stake check (pledge <= ostake guard) is an implementation detail not explicitly described in this particular spec excerpt.

**Implications:** Python implementation must: (1) use mkApparentPerformance with decentralization parameter rather than naive n/max(1,N̄), (2) implement the pledge <= ostake guard that zeroes maxP when pledge is not met, (3) ensure floor rounding matches rationalToCoinViaFloor semantics.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 4. 15c317bf

**Era:** shelley

**Spec says:** The slot leader schedule for an upcoming epoch is computed using a past snapshot from slot s_stakedist. The process: (1) compute stake distribution (amount of stake per pool), (2) create leader schedule by sampling pools weighted by their delegated stake, (3) retain the snapshot for reward calculation. Delegation must be accounted for: stake used is delegated stake held by pools, not individual ke

**Haskell does:** mkStakeDistrs aggregates stake by delegations, combining the snapshot stake with governance deposit stake (gaDepositStake govSt ds). The formula is: aggregateBy |delegations| (Snapshot.stake ss ∪⁺ gaDepositStake govSt ds). This means the stake distribution includes not just the delegated snapshot stake but also governance-related deposit stake (e.g., DRep deposits, proposal deposits). The test cod

**Delta:** The spec describes stake distribution as simply 'the amount of stake per stake pool' from the snapshot. The Haskell implementation additionally includes governance deposit stake (gaDepositStake) via a union-plus (∪⁺) operation with the snapshot stake before aggregation. This means pools' effective stake includes governance-related deposits that are not mentioned in the original Shelley spec text. This is likely a Conway-era enhancement.

**Implications:** The Python implementation must include governance deposit stake when computing the stake distribution for leader scheduling. Simply aggregating snapshot stake by delegations is insufficient in Conway era - governance deposits (from DReps, proposals, etc.) must be unioned into the stake before aggregation. The ∪⁺ operator (union-plus, which sums values for overlapping keys) must be correctly implemented.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 5. 247ef0b5

**Era:** shelley

**Spec says:** Six abstract functions are declared for block processing: bhHash (header hashing), bHeaderSize (header serialized size), bBodySize (body serialized size), slotToSeed (slot to seed conversion), prevHashToNonce (optional header hash to nonce), and bbodyhash (body hashing). These are abstract — their implementations are not specified in the ledger spec, only their type signatures.

**Haskell does:** No implementing Haskell code was found for these abstract functions in the provided codebase. In practice, these are implemented in the concrete Shelley/cardano-ledger modules (e.g., using CBOR serialization for sizes, Blake2b for hashes, and specific nonce construction logic), but the formal spec leaves them abstract.

**Delta:** These functions are left abstract in the spec and no single canonical Haskell implementation was provided for review. The concrete implementations live in downstream modules (e.g., cardano-ledger-shelley) and involve specific serialization formats (CBOR), hash algorithms (Blake2b-256), and nonce derivation logic. A Python implementation must choose concrete algorithms consistent with the Cardano chain.

**Implications:** Our Python implementation must provide concrete implementations for all six functions. Key risks: (1) bhHash and bbodyhash must use the exact same hash algorithm and serialization as the Haskell node (Blake2b-256 over CBOR-encoded data); (2) bHeaderSize and bBodySize must match CBOR serialized byte lengths; (3) slotToSeed and prevHashToNonce must match the specific Shelley-era nonce derivation (slotToSeed converts slot to big-endian bytes then wraps as Nonce, prevHashToNonce maps Nothing to Neut

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 6. 2c6f7e02

**Era:** multi-era

**Spec says:** A candidate chain is preferred over our current chain if (1) it is strictly longer than our current chain, AND (2) the intersection point is no more than k blocks away from the tip of our current chain. This is a binary comparison: one candidate chain vs. our current chain, checking fork depth from OUR tip only.

**Haskell does:** The Haskell implementation checks a consensus condition across ALL pairs of chains (not just candidate vs. current). It declares a consensus failure only when BOTH forks from the intersection exceed k (maxRollbacks), i.e., forkLen(tip1) > k AND forkLen(tip2) > k. This means if only one side of the fork exceeds k, it is still considered acceptable (the comment says 'that node can still recover by r

**Delta:** Three key divergences: (1) The spec checks candidate length > current length as the first condition; the Haskell code does not check relative chain length at all — it only checks fork depth. (2) The spec checks intersection distance from OUR tip only (one-sided); the Haskell code requires BOTH sides of the fork to exceed k before declaring failure (two-sided check). (3) The spec describes a pairwise candidate-vs-current comparison; the Haskell code checks all pairs of chains in a multi-chain set

**Implications:** A Python implementation following the spec literally would: (a) reject a candidate chain that is not strictly longer even if the fork is within k blocks, (b) reject a candidate if the fork from our tip exceeds k blocks regardless of the candidate's fork length, and (c) only compare candidate chains against our current chain, not all pairs against each other. The Haskell implementation is a monitoring/consensus-health check rather than a chain selection preference function. Our Python implementat

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 7. 2f962769

**Era:** multi-era

**Spec says:** Block production MUST be disabled while the node is not up to date (i.e., not fully synchronized with the network). Two rationales: (1) produced blocks would be discarded immediately as the node prefers the existing honest chain, and (2) such blocks may help an adversary.

**Haskell does:** See gap #1 (00388d12) above — 3-layer forge gate: `CurrentSlotUnknown` (safe zone `3k/f`), `OutsideForecastRange` (ledger view), GSM state machine (peer selection). Duplicate of gap #1 with different spec phrasing.

**Delta:** Phase 1 pipeline false negative — code exists. See gap #1 for full analysis.

**Implications:** See gap #1. Our 10-slot hardcoded threshold doesn't match any Haskell mechanism.

**Our code (`forge_loop.py:224`):**
```python
if slot - tip_val.slot > 10:
    return None  # Still syncing
```

**Haskell equivalent (`NodeKernel.hs:548-625`):**
- Layer 1: `knownSlotWatcher` + `getCurrentSlot'` — STM retry if `CurrentSlotUnknown`
- Layer 2: `forecastFor` — exitEarly if `OutsideForecastRange`
- Layer 3: `mkCurrentBlockContext` — exitEarly if tip in future or slot is immutable

**Our status:** PARTIAL — 10-slot threshold exists but doesn't match Haskell's safe-zone/forecast architecture

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 8. 3839214a

**Era:** alonzo

**Spec says:** produced slot pp stpools txb = ubalance(outs(slot, txb)) + coinToValue(txfee(txb) + deposits pp stpools (txcerts(txb))). The function takes a Slot parameter and uses it in computing outs. There is no donation term.

**Haskell does:** produced pp st txb = balance (outs txb) + inject (txb .txfee) + inject (newDeposits pp st txb) + inject (txb .txdonation). The function does NOT take a Slot parameter, does NOT pass slot to outs, and includes an additional txdonation term not present in the spec.

**Delta:** Two divergences: (1) The Haskell implementation includes a txdonation term (inject (txb .txdonation)) that is not in the spec rule. This reflects a later Conway-era addition for treasury donations. (2) The Haskell implementation drops the Slot parameter entirely — the spec passes slot to outs(slot, txb) but the Haskell code calls outs txb without a slot. The Slot parameter in the spec may have been used for time-locked output filtering in an earlier era and was later removed.

**Implications:** Python implementation must include the txdonation term to match the actual ledger behavior (Conway era). The Slot parameter can be omitted from the produced function signature, matching the Haskell implementation. When computing produced value, ensure txdonation (which defaults to Coin 0 for pre-Conway transactions) is added. The deposits computation uses newDeposits which may differ from the spec's deposits function in how it handles certificate deposit calculations.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 9. 48d03a9e

**Era:** shelley

**Spec says:** Three abstract VRF functions are defined: seedOp (Seed → Seed → Seed) for combining two seeds, vrf_T (SKey → Seed → T × Proof) for producing a VRF output and proof, and verifyVrf_T (VKey → Seed → Proof × T → Bool) for verifying a VRF proof. These are parameterized over an arbitrary type T.

**Haskell does:** No implementing code was found in the provided Haskell codebase for these abstract functions.

**Delta:** These are abstract/axiomatic functions in the spec (type-class style interface). The Haskell implementation likely delegates to a concrete VRF crypto class (e.g., Cardano.Crypto.VRF). Without seeing the concrete instantiation, we cannot verify alignment. The Python implementation must provide concrete implementations of all three functions.

**Implications:** The Python implementation must: (1) implement seedOp as a binary operation on seeds (likely XOR of 32-byte values based on Shelley conventions), (2) implement vrf_T using a concrete VRF scheme (likely ECVRF/Praos VRF) that produces both output and proof, (3) implement verifyVrf_T that validates a proof against a verification key and seed. The relationship vrf/verifyVrf must satisfy the correctness property: for any (sk, vk) key pair and seed s, verifyVrf_T(vk, s, vrf_T(sk, s)) == True.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 10. 4cdaab8c

**Era:** shelley

**Spec says:** f(s, σ) := (R / (1 + a₀)) · (σ' + s' · a₀ · (σ' - s' · (z₀ - σ') / z₀) / z₀) computes optimal pool rewards. If pledge is not honoured, f = 0. The formula uses σ (relative stake including owner pledge) and s (relative owner pledge stake), both clamped to z₀ = 1/k.

**Haskell does:** rewardOnePool checks pledge ≤ ownerStake (sum of all owner-delegated stake, not just pledge), computes maxPool (the spec formula) if pledge is honoured, then multiplies by apparentPerformance (based on blocks produced vs expected), floors the result, and distributes between owners (via rewardOwners) and members (via rewardMember). The test implementation mirrors this: it computes maxP via maxPool,

**Delta:** 1) The spec formula f(s,σ) gives the *optimal* (maximum possible) pool reward. The implementation multiplies this by apparentPerformance (n/N ratio adjusted by decentralization parameter d), which is not in the core formula but is part of the broader rewards calculation. 2) The spec uses s as relative pledge stake, but the implementation uses the actual owner-delegated stake (ownerStake) for pledge-honour checking and for the operator reward share calculation — owner stake can exceed pledge. 3) 

**Implications:** Python implementation must: (1) incorporate apparentPerformance multiplication on top of maxPool, (2) use ownerStake (total delegated by owners) for pledge check but pledge for the s parameter in maxPool, (3) floor the final pool reward after multiplication, (4) handle era-specific reward aggregation if targeting multiple eras, (5) filter zero rewards from final output.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 11. 4edb1d19

**Era:** alonzo

**Spec says:** minfee n pp tx = (a pp) · txSize(tx) + (b pp) + txscrfee n (prices pp) (txexunits (txbody tx)). The function takes three arguments: a natural number n (script count), protocol parameters pp, and a transaction tx. The fee is the sum of the size-based linear fee and the script execution fee (txscrfee). There is no reference-script cost component.

**Haskell does:** minfee pp utxo tx = pp.a * tx.body.txsize + pp.b + txscriptfee (pp.prices) (totExUnits tx) + scriptsCost pp (refScriptsSize utxo tx). The function takes three arguments: protocol parameters pp, a UTxO set utxo, and a transaction tx. It adds a fourth term 'scriptsCost pp (refScriptsSize utxo tx)' that accounts for reference script sizes. It also takes a UTxO parameter instead of a natural number n,

**Delta:** Two divergences: (1) The Haskell implementation adds an extra fee component 'scriptsCost pp (refScriptsSize utxo tx)' for reference scripts that is not present in the spec. This is a post-Alonzo addition (likely Conway era). (2) The function signature differs: spec takes a natural number n and passes it to txscrfee, while Haskell takes a UTxO set and does not pass n to txscriptfee. The txscriptfee in Haskell only takes prices and total execution units, not a script count.

**Implications:** For Python implementation: (1) If targeting the Alonzo-era spec exactly, do NOT include the scriptsCost/refScriptsSize term. If targeting a later era (Babbage/Conway), this additional term must be included. (2) The txscriptfee function signature should match whichever era is being implemented. The spec's 'n' parameter for txscrfee may relate to an earlier version where script count affected fee calculation. The Haskell code uses totExUnits which sums all execution units from the transaction, whi

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 12. 5bf61257

**Era:** shelley

**Spec says:** Every registered stake address has an associated account using account-style book-keeping. Rewards from multiple epochs accumulate in these accounts. The filtering partitions rewards into registered (account-based) and unregistered, with only registered credentials receiving reward updates.

**Haskell does:** filterAllRewards' partitions the rewards map by checking isAccountRegistered against the DState's unified account map. It also applies a secondary filter (filterRewards) based on protocol version to the registered partition, producing a 'shelleyIgnored' set. The function uses aggregateRewards which behaves differently depending on protocol version (pre/post Shelley treats duplicate reward types di

**Delta:** The spec describes simple accumulation into registered accounts, but the implementation has additional complexity: (1) a protocol-version-dependent filterRewards step that can ignore some rewards even for registered credentials (shelleyIgnored), and (2) aggregateRewards behaves differently across protocol versions. The spec does not mention era-specific reward filtering or the concept of ignored rewards for registered accounts.

**Implications:** Python implementation must replicate: (1) the partition by registration status using account membership check, (2) the protocol-version-dependent aggregateRewards logic, (3) the secondary filterRewards step that produces shelleyIgnored for registered credentials. Simply accumulating all rewards for registered accounts without era-aware filtering would diverge from the Haskell behavior in Shelley-era scenarios.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 13. 6d03e3b3

**Era:** shelley-ma

**Spec says:** Binary relations on Coin are extended pointwise to Value: v R w ⟺ ∀ pid aid, (v pid aid) R (w pid aid), where looking up an undefined (pid, aid) defaults to zero.

**Haskell does:** No implementing code was found for this rule.

**Delta:** No implementation to compare against. The key semantic requirement is that Value lookup defaults to 0 for undefined (pid, aid) pairs, meaning the relation must be checked over the union of all keys from both values (not just the intersection or keys present in one value). Any implementation must handle: (1) canonical treatment of zero entries vs missing entries, (2) checking all (pid, aid) pairs from both values.

**Implications:** Python implementation must ensure: (1) Value comparison methods (==, ≤, etc.) treat missing keys as having quantity 0; (2) the union of all (pid, aid) keys from both Values is checked, not just the intersection; (3) Values with explicit zero entries are considered equal to Values with those entries absent. This is critical for transaction validation where Value comparisons determine whether outputs cover inputs.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 14. 77b47fc8

**Era:** shelley

**Spec says:** The spec computes mRewards by iterating over all stake entries where hk ≠ poolHK (the pool's key hash), meaning it excludes only the pool operator's key hash from member rewards. The leader reward is computed via r_operator and assigned to poolRAcnt pool. The final result is filtered by addrs_rew (active reward accounts) via domain restriction (addrs_rew ◁ potentialRewards). The spec passes the po

**Haskell does:** The Haskell code computes memberRewards by excluding ALL pool owners (stakeDistr ∣ owners ᶜ), not just the single poolHK. It uses rewardOwners (not r_operator) for the combined owner reward assigned to pool.rewardAccount. It uses ∪⁺ (union with addition) to combine memberRewards and ownersRewards, rather than simple map union. Crucially, there is NO final domain restriction by addrs_rew — the Hask

**Delta:** 1) Member exclusion: Spec excludes only the single pool operator key (hk ≠ poolHK); Haskell excludes ALL pool owners from member rewards. 2) Owner reward: Spec uses r_operator for the leader; Haskell uses rewardOwners which aggregates all owner stakes. 3) Domain restriction: Spec filters final rewards by addrs_rew (active reward accounts); Haskell omits this filtering entirely (no addrs_rew parameter). 4) Reward combination: Spec uses simple map union (∪); Haskell uses ∪⁺ (additive union). 5) σ 

**Implications:** For Python implementation: (1) Need to decide whether to follow spec (exclude only operator) or Haskell (exclude all owners) for member rewards — the Haskell approach is likely the intended on-chain behavior. (2) The addrs_rew filtering may happen at a higher level in Haskell but must be implemented somewhere. (3) Use additive union (∪⁺) when combining member and owner rewards to handle the case where an owner might also appear in member rewards. (4) Apply clamping to relative stake values to en

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 15. 89a73a8e

**Era:** shelley

**Spec says:** The apparent performance uses the total number of blocks produced in non-OBFT slots as the denominator (\overline{N}). During the transition phase, OBFT blocks are excluded from the total block count to avoid diluting pool performance metrics.

**Haskell does:** The implementation uses a threshold on the decentralization parameter d: when d >= 0.8 (meaning 80%+ federated), it returns a flat performance of 1 for all pools (with non-zero stake), bypassing the block-counting formula entirely. When d < 0.8, it computes beta/sigma where beta = blocksN / max(1, blocksTotal). The filtering of OBFT blocks from blocksTotal is assumed to happen upstream (in the cal

**Delta:** The spec describes conceptually filtering out OBFT blocks from the total count. The Haskell implementation takes a two-pronged approach: (1) when d >= 0.8, it entirely skips the calculation and returns 1 (generous to all pools during heavy federation), and (2) when d < 0.8, it trusts that the caller already passed in a blocksTotal that excludes OBFT blocks. The d >= 0.8 threshold and the flat return of 1 are implementation details not explicitly stated in the spec excerpt. The Python implementat

**Implications:** Python implementation must: (1) implement the d < 0.8 threshold check, (2) return 1 when d >= 0.8 and sigma > 0, (3) return 0 when sigma == 0, (4) use max(1, blocksTotal) to guard against division by zero, and (5) ensure the blocksTotal passed to this function already excludes OBFT blocks (matching whatever upstream filtering Cardano does). The Rational arithmetic (exact fractions) should be preserved to avoid floating-point divergence.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 16. 8b8b5ad2

**Era:** shelley

**Spec says:** The reward function computes `results` as a map from pool KeyHash to per-pool reward maps (AddrRWD ↦ Coin), then unions all per-pool reward maps together with ⋃. The pdata is constructed by joining poolParams and blocks on the same key (hk). rewardOnePool receives parameters: pp, R, n, N̄, hk, p, s, tot, addrs_rew.

**Haskell does:** The Haskell implementation (1) computes both `Σ_/total` (sigma = pool_stake/total) and `Σ_/active` (sigmaA = pool_stake/active_stake) and passes both to rewardOnePool, whereas the spec only passes `s` (the stake distribution) and `tot`. (2) The results map is keyed by (KeyHash × Credential) pairs rather than just KeyHash, and uses `uncurryᵐ` to flatten the per-pool reward maps into a single flat m

**Delta:** Multiple divergences: (a) sigma and sigmaA are computed and passed separately in Haskell but spec only shows stake distribution s and tot; (b) reward aggregation uses aggregateBy (summation) rather than simple union, which matters when the same credential appears in multiple pool reward maps; (c) hardfork-conditional logic for Allegra (aggregated vs last-writer-wins) and Babbage (forgo reward prefilter) is not in the spec; (d) clamping of ratios not in spec.

**Implications:** Python implementation must: (1) compute both sigma (pool_stake/total_stake) and sigmaA (pool_stake/active_stake) and pass both to rewardOnePool; (2) use summation-based aggregation (not simple dict merge) when combining per-pool reward maps, to correctly handle credentials delegating to or receiving rewards from multiple pools; (3) implement era-dependent behavior for Allegra and Babbage hardforks; (4) clamp sigma/sigmaA ratios to [0,1] range.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 17. 97d1f510

**Era:** shelley

**Spec says:** The URL field in a stake pool registration certificate must be at most 64 bytes in length.

**Haskell does:** The PoolMetadata type holds a Url (pmUrl) and a ByteArray (pmHash), but the shown code does not include an explicit length validation check on the URL. The Url type or its deserialization/construction elsewhere may enforce the 64-byte limit, but it is not visible in this snippet.

**Delta:** The 64-byte URL length constraint is not visible in the PoolMetadata data type definition itself. It is likely enforced either in the Url newtype's smart constructor, its CBOR deserialization instance, or in the ledger validation rules — but this is not confirmed from the provided code alone.

**Implications:** The Python implementation must explicitly enforce the 64-byte maximum length on the pool metadata URL at both construction time (validation) and deserialization time. The byte-length check must measure raw bytes (not Unicode characters). Without explicit enforcement, oversized URLs could slip through and produce invalid transactions.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 18. 9826a26c

**Era:** alonzo

**Spec says:** Addition on the Value type is defined pointwise over PolicyID and AssetID: (m1 + m2) pid aid := (m1 pid aid) + (m2 pid aid), where missing entries default to 0. Two Values that differ only by zero-quantity tokens are considered equal.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** No implementation to compare against — the spec rule for Value addition is unimplemented or the code was not located.

**Implications:** The Python implementation must define Value addition as pointwise integer addition over the (PolicyID, AssetID) key space, treating absent keys as 0, and must treat Values that differ only in zero-quantity entries as equal. Without a reference implementation, we must test purely against the spec semantics.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 19. bbd1518b

**Era:** shelley

**Spec says:** When multiple blocks exist for the same slot from the same stake pool, each signed with a valid operational key certificate, the block whose operational key certificate has the highest counter value takes precedence. This is a tie-breaking mechanism among competing blocks from the same pool in the same slot.

**Haskell does:** The SelectView Ord instance compares first by svBlockNo (block number), then falls back to svTiebreakerView for tie-breaking. The actual tiebreaker logic is delegated to the Ord instance of TiebreakerView for the specific protocol 'p'. The operational certificate counter comparison is not directly visible in this code snippet — it depends on how TiebreakerView is defined for the concrete protocol 

**Delta:** The spec describes a narrow rule: same slot, same pool, highest operational cert counter wins. The Haskell implementation abstracts this into a generic two-level comparison (block number, then tiebreaker view). The operational cert counter logic is hidden inside the protocol-specific TiebreakerView type. Without seeing the Praos-specific TiebreakerView definition, we cannot confirm the cert counter is the actual tiebreaker criterion. Additionally, the same-slot and same-pool preconditions from t

**Implications:** For the Python implementation: (1) We need to ensure chain selection first compares by block number, then uses a protocol-specific tiebreaker. (2) For Praos, the tiebreaker must compare operational certificate counters (higher wins). (3) The same-slot, same-pool preconditions may be implicitly satisfied by the context in which this comparison is invoked, but we should verify this. (4) We must find and replicate the Praos-specific TiebreakerView to confirm the cert counter is used.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 20. bdce7c03

**Era:** shelley

**Spec says:** For each registered stake address, the rewards calculated are added to the balance of the associated reward account.

**Haskell does:** The implementation uses applyRUpdFiltered which partitions rewards into registered, unregistered, and 'shelley-ignored' (frShelleyIgnored) categories. Only registered rewards are applied. Unregistered and shelley-ignored rewards are filtered out and reported via events but not credited to any account.

**Delta:** The spec describes a simple addition of rewards to registered accounts. The Haskell implementation has additional complexity: (1) it filters rewards through applyRUpdFiltered which distinguishes between registered, unregistered, and shelley-ignored credentials, (2) it enforces a conservation invariant (dt + dr + totalRewards + df == 0) via assertion, and (3) rewards can come from multiple sources per address and must be aggregated via sumRewards which is protocol-version-aware. The shelley-ignor

**Implications:** Python implementation must: (1) correctly filter rewards to only apply to currently-registered stake addresses at the time of the reward update, (2) handle the case where credentials were deregistered between reward calculation and application, (3) aggregate multiple reward entries per credential (member + leader rewards) using protocol-version-aware summing, (4) maintain the conservation invariant across treasury delta, reserves delta, rewards, and fee delta.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 21. c0ca6957

**Era:** shelley-ma

**Spec says:** evalMPSScript takes six specific inputs: (1) the script, (2) PolicyID of the asset being forged, (3) current slot number, (4) a set of key hashes for MSig-as-MPS usage, (5) the transaction body, and (6) the transaction inputs as a UTxO finite map (TxIn → UTxOOut with addresses and values).

**Haskell does:** No implementing Haskell code was found for evalMPSScript.

**Delta:** The implementation of evalMPSScript is missing entirely. Without code, we cannot verify that all six inputs are used correctly, that MSig scripts properly consult the key hash set, that the slot number is used for timelock evaluation, or that the UTxO map is threaded through to the script evaluation context.

**Implications:** The Python implementation must ensure evalMPSScript accepts exactly these six inputs with the correct types. Special attention is needed for: (1) the key hash set being used when MSig scripts serve as MPS scripts, (2) the UTxO map type being TxIn → (Addr, Value) not just TxIn → TxOut, and (3) the slot number being available for time-based script conditions. Without a reference implementation, the Python code must be built directly from the spec, increasing the risk of misinterpretation.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 22. cbac7bea

**Era:** shelley

**Spec says:** r_member(f̂, pool, t, σ) = floor((f̂ - c) · (1 - m) · t / σ) when f̂ > c, else 0. The computation is straightforward: subtract cost, multiply by (1-margin), multiply by member's relative stake fraction (t/σ).

**Haskell does:** The Haskell implementation computes (fromℕ rewards - fromℕ cost) * ((1 - margin) * ratioStake) where ratioStake = memberStake ÷₀ stake, then applies floor and posPart. Two differences: (1) It groups the multiplication as (rewards - cost) * ((1 - margin) * ratioStake) rather than (rewards - cost) * (1 - margin) * (t / σ), which due to floating-point/rational arithmetic ordering could yield differen

**Delta:** The Haskell code applies posPart (clamp to non-negative) after floor, which is defensive but not in the spec. The multiplication grouping ((1-m) * (t/σ)) vs spec's ((1-m) * t / σ) could cause subtle rounding differences in rational arithmetic. The ÷₀ operator handles division by zero gracefully (returns 0) whereas the spec constrains σ to UnitIntervalNonNull (non-zero).

**Implications:** Python implementation should: (1) apply the same defensive posPart/max(0, ...) after floor, (2) ensure multiplication ordering matches Haskell for consistency, (3) handle the σ=0 edge case gracefully even though the spec says σ is non-zero. When using Python's Fraction or Decimal, verify rounding matches Haskell's floor behavior.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 23. ce28e7c9

**Era:** shelley

**Spec says:** Active stake is stake correctly delegated to a non-retired pool. The normalization base must be explicitly chosen between active and total stake when computing stake fractions.

**Haskell does:** sumAllActiveStake folds over the ActiveStake map summing all entries, but applies a `nonZeroOr knownNonZeroCoin @1` fallback that clamps the result to a minimum of 1 lovelace when the map is empty. Additionally, entries in the ActiveStake map are NonZero values (enforced by the swdStake type), meaning zero-stake entries are structurally excluded.

**Delta:** The spec does not mention a minimum floor of 1 lovelace for active stake; this is an implementation guard to prevent division-by-zero when active stake is used as a denominator in stake fraction calculations. The NonZero constraint on individual stake entries is also an implementation-level invariant not explicitly stated in the spec. A Python implementation that allows zero active stake without the floor would cause division-by-zero errors in leader election and reward calculations.

**Implications:** The Python implementation must (1) ensure sumAllActiveStake returns at least 1 lovelace (Coin) even when no stake is delegated, to prevent division by zero, and (2) ensure individual stake entries in the active stake distribution are always positive (non-zero). Failing to replicate the floor guard would cause runtime errors in downstream stake fraction computations.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 24. d8185e8b

**Era:** multi-era

**Spec says:** Blocks cannot influence the active stake distribution until some time in the future, ensuring fork resistance by preventing attackers from manipulating the leadership schedule near a fork intersection point.

**Haskell does:** No implementing code was provided for analysis. The Cardano Haskell implementation is expected to enforce a two-epoch lag via the mark/set/go snapshot rotation mechanism in the ledger state, but this could not be verified.

**Delta:** Cannot confirm implementation matches spec due to missing code. The spec describes a critical security invariant (stake distribution lag for fork resistance) but no corresponding implementation code was provided for review.

**Implications:** The Python implementation MUST enforce the same snapshot lag mechanism (typically two epochs in Praos). If the lag is incorrect (too short or absent), an attacker could manipulate their stake to gain disproportionate leader election probability on a private fork, breaking the chain density argument that underpins Ouroboros Praos security. The mark/set/go snapshot rotation must be faithfully replicated.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 25. e5addf0b

**Era:** shelley

**Spec says:** The probability P(X >= k) is computed where X ~ BetaBinomial(2k, a+1, b+1), using Bayes' Prior B(1,1) as a uniform prior. The parameters a (faithfully created slots) and b (missed slots) are shifted by +1 to incorporate the prior.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** No implementation exists to verify against. Key areas of potential divergence include: (1) whether the +1 prior shift is correctly applied to both a and b, (2) whether the number of trials is correctly set to 2k rather than k, (3) the correct computation of the survival function P(X >= k) rather than the CDF P(X <= k), and (4) the sufficiency threshold comparison (e.g., > 1 - 1e-10).

**Implications:** The Python implementation must carefully match the parameterization: n=2k trials, alpha=a+1, beta=b+1. scipy.stats.betabinom can be used with sf(k-1) to compute P(X >= k). The +1 shift from the uniform prior and the 2k trial count are the most likely sources of off-by-one bugs.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 26. e95c89ae

**Era:** multi-era

**Spec says:** A node will refuse to produce a new block if the slot distance between the new block and the previous block on the chain exceeds the stability window (3k/f slots). If all nodes are unable to produce blocks for a period exceeding the stability window, the system halts and cannot resume.

**Haskell does:** No implementing production code was found. The Haskell test suite has a property test (prop_downtime) that simulates downtime using genesis test infrastructure with 1-4 chains, LoE/LoP/CSJ enabled, a downtime of 11 slots, and a DowntimeWithSecurityParam points generator. The test verifies behavior when a node is shut down and restarted, checking that the chain selection and peer scheduling handle 

**Delta:** No production implementation code was provided to compare against the spec. The Haskell test uses a specific downtime value of 11 slots and DowntimeWithSecurityParam to generate point schedules that create gaps around the security parameter boundary. The test infrastructure (genChains, uniformPoints, ensureScheduleDuration, theProperty) is opaque — the exact assertions in theProperty are not visible but likely verify that the node either correctly resumes or correctly halts depending on whether 

**Implications:** Python implementation must enforce the stability window check: refuse block production when slot gap > 3k/f. The test must verify both the rejection case (gap exceeds window) and the acceptance case (gap within window). The Haskell test's DowntimeWithSecurityParam generator creates downtime scenarios calibrated to the security parameter, which we need to replicate.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 27. eba3463e

**Era:** shelley-ma

**Spec says:** The transaction body contains a 'forge' field of type Value for minting/burning tokens. Ada cannot be forged. Administrative fields are unaffected by forging.

**Haskell does:** No implementing Haskell code was found for the forge field validation logic itself. The test (testMint) only constructs a MultiAsset with a single policy and asset with quantity 2, but does not test negative quantities (burning), Ada exclusion from minting, or administrative field isolation.

**Delta:** The spec defines several constraints (Ada cannot be forged, admin fields unaffected, positive = mint, negative = burn) but no implementation code was provided to verify these constraints are enforced. The existing Haskell test only covers the positive minting case with a trivial script.

**Implications:** Python implementation must enforce: (1) Ada (empty policy ID) cannot appear in the mint/forge field, (2) the mint field uses Value/MultiAsset type supporting both positive and negative quantities, (3) administrative fields (fee, deposits, etc.) remain Ada-only and unaffected by the mint field. Without reference implementation code, we must rely on spec-driven testing to ensure correctness.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 28. fe11bfd3

**Era:** shelley

**Spec says:** The content hash ensures metadata integrity: metadata retrieved from a URL or proxy must match the on-chain content hash. This prevents forged metadata from being displayed. The spec implies an active verification step where retrieved metadata is checked against the hash.

**Haskell does:** The PoolMetadata data type stores pmUrl and pmHash as fields but the shown code is purely a data declaration. It does not contain any verification logic that computes a hash of retrieved metadata and compares it to pmHash. The actual verification must happen elsewhere (likely in the chain validation or client-side code), but it is not present in this snippet.

**Delta:** The data type definition alone does not enforce the integrity invariant described in the spec. The hash is stored but no verification function is shown. A Python implementation must ensure there is an explicit verification step that computes SHA256 of fetched metadata and compares it against the stored hash — this cannot be left as just a stored field.

**Implications:** In our Python implementation, we must: (1) store the metadata hash alongside the URL in the PoolMetadata equivalent, (2) implement an explicit verification function that fetches metadata and checks SHA256(content) == stored_hash, and (3) ensure this check is invoked at the appropriate point (e.g., when displaying pool info or during off-chain metadata aggregation). Without seeing the Haskell verification call site, we should look for it in the ledger validation or node client code to ensure we r

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---


## Deliberate deviations (vibe-node vs Haskell)

## Kernel — asyncio tasks are linked like `forkLinkedThread` threads

**Spec reference:** none (runtime supervision is not in the formal specs). Haskell: `Control.ResourceRegistry.forkLinkedThread` (resource-registry package, a dependency of ouroboros-consensus 5.5.0.0; not vendored), used for every long-running node thread, e.g. `Ouroboros/Consensus/Util/STM.hs:71` (`runWhenJust`, the linked watchers) and `Ouroboros/Consensus/BlockchainTime/WallClock/HardFork.hs:83`.
**Era:** all
**Spec says:** nothing.
**Haskell does:** every long-running thread is forked with `forkLinkedThread`, so its exception is re-raised (as `ExceptionInLinkedThread`) in the thread that owns the registry. The node shuts down, and on restart the ChainDB recovers from disk.
**Delta:** Haskell has only threads. vibe-node also runs asyncio event loops (one per network thread), so `ResourceRegistry.fork_linked_task` (`packages/vibe-core/src/vibe/core/resource_registry.py`) links an asyncio task to the registry with the same semantics as `fork_linked_thread`: a crash in the task propagates to the registry's owner, the node exits non-zero, and it recovers on restart. Only the implementation mechanism differs; the observable behaviour does not.
**Implications:** every long-running asyncio task (mini-protocol clients and servers, the block processor) must be started through `fork_linked_task`, never as a bare `asyncio.create_task`, so that no task can die silently while the node keeps running. m7.8.16 implements it. Approved by Elder Millenial on 2026-12-21 (VNODE-475). Users so far (M7.2.8b, VNODE-711), through `NodeThreads.fork_linked_task` on the receive thread's loop: the block processors, under Haskell's `ChainDB.addBlockRunner` label (one shared processor, or `ChainDB.addBlockRunner.inline-<peer>` per producer connection), and the ledger snapshot loop, under `ChainDB.snapshotRunner` (Background.hs:107-143). The serve thread's server tasks and the legacy ChainSel runner thread (M7.6.9) are not linked yet.
**Discovered during:** M7.8.0b contract review (VNODE-475)

**Status:** kept by decision (C1, 2026-12-22).

## Kernel — cancelling a thread waits at most 1 s

**Spec reference:** none (runtime supervision is not in the formal specs). Haskell: `Control.ResourceRegistry.cancelThread` = `uninterruptibleCancel` (resource-registry 0.4.0.0, `src/Control/ResourceRegistry.hs:1278-1279`; not vendored) and `closeRegistry` (`:648-701`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** cancelling a thread throws it `AsyncCancelled` and waits, without a time limit, until it has ended. GHC can interrupt a thread anywhere, even when it is blocked, so in practice the wait is short. `closeRegistry` cancels each thread in turn this way and then frees the resources.
**Delta:** CPython raises an asynchronous exception only when the target thread next runs Python code, so a thread blocked in a C call (a socket read, `Event.wait()` without a timeout) cannot be interrupted. `vibe.core.resource_registry` therefore waits at most `THREAD_CANCEL_GRACE_S` (1 s) for one cancelled thread, or for all the threads of a registry being closed. A thread still running after that is abandoned. Registry threads are daemon threads, so the process does not wait for it, just as GHC ends all threads when `main` returns. Threads waiting in STM `retry` are woken (`vibe.core.stm.wake_retrying`), and the main thread is woken with a no-op `SIGUSR2`, so neither of them hits the limit.
**Implications:** a node whose linked thread crashed exits within about 1 s even if another thread is stuck. An abandoned thread may still be running while the registry frees older resources. That only happens while the process is exiting, and the ChainDB recovers on restart. Long-running vibe threads should block with timeouts, or in STM, so that they end promptly when cancelled.
**Discovered during:** M7.8.16 thread supervisor (VNODE-582)
**Status:** kept by decision (C1, 2026-12-22).

## Kernel — node threads get 1 s to stop on the shutdown event before the registry cancels them

**Spec reference:** none (runtime supervision is not in the formal specs). Haskell: `withRegistry` around the node in `runWith` (`vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs:483`); `closeRegistry` cancels every thread (resource-registry 0.4.0.0, `src/Control/ResourceRegistry.hs:648-701`; not vendored); `onExceptionIf` (`.../Ouroboros/Consensus/Node/Recovery.hs:149-160`) and cardano-node's `toplevelExceptionHandler` (`vendor/cardano-node/cardano-node/src/Cardano/Node/Handlers/TopLevel.hs:135-160`) are `catch` handlers.
**Era:** all
**Spec says:** nothing.
**Haskell does:** when the node ends (signal or a linked thread's failure), leaving `withRegistry` cancels the remaining threads with asynchronous exceptions; there is no separate stop request. The exception that ended the node then propagates through `catch` handlers, which GHC runs with asynchronous exceptions masked, up to the top-level handler. A later `SIGTERM` (`throwTo ExitSuccess`, TopLevel.hs:101-105) or `SIGINT` (`UserInterrupt`) is never delivered on that path, and the link ignores a cancelled thread's `AsyncCancelled`, so the first exception decides the `clean` marker and the exit status.
**Delta:** vibe-node's receive and serve threads run asyncio loops that end on a `threading.Event`, and an asynchronous exception reaches a loop only between callbacks. The run shell (`run.NodeThreads.stop`) therefore sets the shutdown event and waits up to 1 s (`_ORDERLY_STOP_GRACE_S`) for the linked threads to return, then leaves the registry, which cancels whatever is still running within its own 1 s limit. To keep Haskell's outcome:

- a thread that raises after the shutdown event is set is logged, not linked (`NodeThreads.fork_linked_thread`);
- from the moment the main thread leaves its wait, `SIGTERM` and `SIGINT` are logged and dropped, and their handler reset to the default action so that a second one kills the process (`run._ShutdownMask`). CPython runs signal handlers in the main thread whichever thread received the signal, so `pthread_sigmask` on the main thread cannot hold them back; the handlers check a flag instead;
- the main thread waits for the node's end in 0.5 s slices (`run._MAIN_WAIT_SLICE_S`), not in one untimed `Event.wait()`. CPython runs a Python signal handler only in the main thread, at its next bytecode; when the kernel hands a process-directed `SIGTERM` to another thread, a main thread parked without a timeout (a `pthread_cond_wait` in CPython 3.14 on macOS) never got there, and the node hung (once in 150 loaded runs of the run-shell stub; every time with `SIGTERM` blocked in the main thread, `test_run_shell.py::test_sigterm_taken_by_another_thread_still_stops_the_node`). GHC's RTS throws to the main thread whichever OS thread received the signal (TopLevel.hs:101-105). A signal is now handled at most one slice late; linked failures still wake the main thread at once (`SIGUSR2`);
- an error from stopping ChainSel or closing the ChainDB is logged, and the first exception is raised (`run._close_chain_db`). Haskell decides the marker before the close (entry "the clean-shutdown marker is written after the ChainDB closes" in [storage](storage.md)), so a close error cannot change it there either.

**Implications:** a node stops at most about 2 s after `SIGTERM` or a thread crash (measured: 0.03 s for the stub node), and peer connections are closed by their loops instead of being cut. `SIGTERM` ends with status 0 and `clean` even if a thread fails while it stops; a corruption in a linked thread ends with status 1 and no `clean` even if `SIGTERM` arrives during the ChainDB close (`test_run_shell.py`). A failure detected only while stopping, corruption included, is logged and does not change the marker, as in Haskell, where it would have surfaced only after the thread's cancel.
**Discovered during:** M7.2.8 run-shell wiring of the linked threads (VNODE-493, VNODE-582)
**Status:** kept, documented here.

## Kernel — a swallowed linked failure is raised again when the registry closes

**Spec reference:** none (runtime supervision is not in the formal specs). Haskell: `linkTo`/`linkToOnly` and `forkRepeat` (resource-registry 0.4.0.0, `src/Control/ResourceRegistry.hs:1538-1582`; not vendored) and `withRegistry` (`:733-737`).
**Era:** all
**Spec says:** nothing.
**Haskell does:** when a linked thread dies, a helper thread throws `ExceptionInLinkedThread` to the registry's owner once. If the owner catches it and carries on, nothing throws it again; `withRegistry` closes the registry and returns normally when the block ends. cardano-node's owner (`runWith`, `Ouroboros/Consensus/Node.hs:481-499`) never swallows it: it traces the exception and rethrows it.
**Delta:** `vibe.core.resource_registry.with_registry` remembers the registry's first linked failure and raises it when the `with` block exits, unless that exception is already propagating. In Python a bare `except:` or `except BaseException:` swallows it far more easily than a Haskell `catch` does, and the node must never run on with a dead thread.
**Implications:** none for an owner that, like `runWith`, lets the exception propagate: the exit status and the exception are the same as Haskell's. An owner that swallows it still ends the block with the failure instead of returning normally.
**Discovered during:** M7.8.16 adversarial review (VNODE-582)
**Status:** kept by decision (C1, 2026-12-22).

## Kernel — cancellation exceptions derive from `SystemExit`, and only the registry's locks are masked

**Spec reference:** none. Haskell: io-classes `AsyncCancelled` and `ExceptionInLinkedThread` (asynchronous exceptions that ordinary handlers do not catch); resource-registry 0.4.0.0 runs allocation and `closeRegistry` with asynchronous exceptions masked; GHC base `mask`, `bracket`, `withMVar` and `withMVarMasked` (not vendored), and `RAWLock.withWriteAccess` (a `generalBracket`; in-tree `Ouroboros/Consensus/Util/MonadSTM/RAWLock.hs:185-198` at the parent of vendored ouroboros-consensus commit `9913ef54b`), used for example by `copyToImmutableDB` (`Storage/ChainDB/Impl/Background.hs:171`) and `implGarbageCollect` (`Storage/LedgerDB/V2.hs:353`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** delivers cancellation as an asynchronous exception. While the registry allocates or closes resources, and while a `bracket` (`withMVar`, `withWriteAccess`) acquires or releases its lock, the exception is masked. GHC delivers a `throwTo` to a masked thread once it unmasks, or while it blocks in an interruptible operation, such as a `takeMVar` or STM `retry` that has to wait.

**Delta:** `vibe.core.resource_registry` injects the exception with `PyThreadState_SetAsyncExc`. `AsyncCancelled` and `ExceptionInLinkedThread` subclass `SystemExit`, the only Python exception family that `except Exception` does not catch. Since m7.8.16b (VNODE-641), the module keeps a per-thread mask depth that its own `throwTo` honours. A throw to a masked thread is deferred, and the thread raises the exception itself at its next unmasked point. `MaskedLock` gives `withMVar` semantics (`with lock:`) and `withMVarMasked` semantics (`with lock.masked():`), and the registry's own locks use the masked form. Several things are still not masked as in Haskell:

- STM commits (`vibe.core.stm.atomically`);
- code that raises from a signal handler (the node's own `SIGTERM` and `SIGINT` handlers no longer raise since M7.7.12f core-B; see the entry below);
- any lock that is not a `MaskedLock` (M7.7.12f fixes the registry's and the timer's own, and adds `MaskedCondition`; see the entry below). The ledger store's locks (`_lock`, `_maint_lock`, the scan locks) are `MaskedLock`s since M7.8.16b part b (VNODE-660): their acquire and release are masked, and the store's loads and builds take their body as a function, as Haskell's `bracket` does, so no `@contextmanager` frame sits between a store lock and its cleanup (see [the ledger store's rollback cleanup cannot run masked from the moment a throw lands](storage.md#storage-the-ledger-stores-rollback-cleanup-cannot-run-masked-from-the-moment-a-throw-lands)).

Closing is masked, as `closeRegistry` is (`mask_`). Since m7.2.11c, a throw to the owner while it closes (a `link` delivery, another registry's failure) is raised once every thread has been cancelled and waited for and every resource freed. Before, it could land after a thread was taken out of the registry and before its cancel, and that thread was never cancelled. A close step that a waiting `MaskedLock` acquire lets the throw interrupt is retried, so cancelling stays uninterruptible, as `uninterruptibleCancel` is. Failures of the registry's own linked threads are not thrown at all once its owner starts closing it: they are recorded, and `with_registry` raises the first one after closing (see the two entries above for the 1 s cancel limit and the re-raise on close). Inside a masked section only a `MaskedLock` acquire that has to wait is interruptible. It waits in 50 ms slices (`_ACQUIRE_POLL_S`), so the failure arrives up to 50 ms later than in GHC. The bookkeeping relies on the GIL, so it needs a GIL build of CPython.

A throw that lands in a callback is not lost. CPython does not propagate an exception raised in a weakref callback (`threading` runs them as its Thread objects are freed), a `__del__` or a garbage-collector finaliser: it hands it to `sys.unraisablehook` ("Exception ignored in") and carries on, so an injected exception landing there was dropped; GHC never loses a `throwTo`. `_throw_to` marks each exception with its target, and a chained `sys.unraisablehook` throws a marked exception swallowed in its own target thread to that thread again from a short-lived helper thread, about 1 ms later, after the callback (a throw from the target itself would land inside the hook: CPython checks for a pending exception as soon as a C call returns). If it lands in another callback it is thrown again. A linked thread whose body returns before it lands again still ends with it, since it did arrive; `with_registry`'s exit drops a pending rethrow to the owner, which it raises itself. Found when the wave E full suite hung in `WeakSet._remove`; it supersedes the lost cancel of PR #208's question 41.

A throw that lands inside asyncio is not lost either. asyncio is not safe against an exception raised at an arbitrary bytecode. A cancel that landed in `call_soon`, while a future was scheduling the wake-up of the task waiting on it, left the future done and the task never woken. `asyncio.run`'s shut-down then waited for that task forever, in a `select` without a timeout, and the thread outlived its registry. The `PrometheusSimple` endpoint's thread did this in CI, and a later test saw the thread still running. A thread whose body runs an event loop now runs it with `resource_registry.asyncio_run` (m7.2.11c). The loop runs masked and is the thread's interruptible wait: a throw cancels the loop's main task through `call_soon_threadsafe`, and it is raised once the loop has shut down. Measured with the endpoint: a real cancel thrown while the loop was held at each of 400 points of a busy loop wedged the thread at 59 of them under `asyncio.run`, and at none under `asyncio_run`. The node's receive and serve threads still run their loops unmasked; they end on the shutdown event first (the entry above).

Two throws racing to one thread brought a stray exception. The second throw put its exception in flight before the first throw's carrier landed, and called `PyThreadState_SetAsyncExc` after it. The carrier took the second exception, and the second call left a carrier with nothing in flight. That became a `RuntimeError`, which an `except Exception` handler swallows. Since m7.2.11c, the carrier and `_clear_async_exc` take their exceptions masked, as `_mask_push` does, so that cannot happen. A carrier that still finds nothing in flight raises a `SystemExit` subclass.

Since m7.8.16b part c (VNODE-663), `allocate` runs `alloc` and the registration under the mask, as resource-registry's `allocateEither` does (`mask_`, `src/Control/ResourceRegistry.hs:1127`), so a throw can no longer land after a resource is made and before it is registered.

**An exception that is being handled keeps a throw waiting (m7.8.16c, VNODE-660).** GHC runs every `catch` handler masked. `generalBracket`'s handler runs the release and then `throwIO e`, and the next handler up is masked too. So a `throwTo` that arrives while a release cleans up after `e` waits until the handler that catches `e` returns, and is never delivered if the thread finishes masked, as an `async` thread does (`mask $ \restore -> fork $ try (restore action) >>= putTMVar var`). network-mux keeps the first synchronous `MiniProtocolException` for the layer above (`network-mux/src/Network/Mux.hs:1036-1047`, `:536-546`), and block-fetch's `bracketFetchClient` relies on that to report `PeerSentAnInvalidBlockException` when keep-alive kills it as it cleans up (`ClientRegistry.hs:157-207`). Before m7.8.16c, vibe raised such a throw in place of `e` at two sites: `general_bracket`'s unmask, and the `uninterruptibleMask` wait of the keep-alive and block-fetch registries (`_Uninterruptible.reraise`). Now:

- When an exception leaves a `general_bracket` with a throw deferred, the throw is held for that exception (`_pop_mask_holding`). It is taken at the first unmasked point of this module once `sys.exception()` no longer leads back to the exception through `__context__`, or at an interruptible wait before that. Further throws to a thread that holds one are deferred too. An exception the release raises itself still replaces `e`, as in GHC.
- `_Uninterruptible.hand_back` gives a held throw back to the enclosing mask (`_hand_back_to_mask`) and raises it only when no mask encloses the wait.
- `general_bracket`'s handler and the linked-thread runner's outcome recording (`_OSThread._run`) mask themselves with a plain dict store as their first statement. `_throw_to` reads the target's state right before `PyThreadState_SetAsyncExc` with no eval-breaker point in between (CPython 3.14 checks for a pending exception only at the call opcodes, `JUMP_BACKWARD` and `RESUME`). A carrier already pending when the handler starts is cleared before the next such point. So a throw can no longer land in either handler, and a second throw can no longer skip a release (the sweep `test_a_second_throw_at_any_delivery_point_cannot_skip_the_release` throws at each of the 10 delivery points that follow the first throw on CPython 3.14.9, at the opcode event of each call, backward jump and function entry; it does not model the check that follows a call that unmasks, see residual 1). From `_DONE` on, the runner drops throws, as `throwTo` to a finished thread returns, and its outcome is `e`.
- A held-throw watcher thread (`vibe-held-throws`, started on demand, gone after 1 s idle) throws a held exception again once its thread has left the handler and reached none of the module's unmasked points. It looks every 0.5 to 20 ms. It lists the holds before it reads the threads' handled exceptions (`sys._current_exceptions`), so a hold made in between is never judged by a snapshot from before its thread raised (wave 8.16c review F1).
- A plain `threading.Thread` can end while it still handles the exception that holds a throw. Its first hold puts a `_HoldEnds` object in a `threading.local`; CPython clears that as the thread state is cleared, in the ending thread and before `join` returns, so the hold and its throw are dropped before the thread's ident can be reused (wave 8.16c review F2). GHC never reuses a `ThreadId`, and a `throwTo` to a finished thread returns.

What is still not GHC's, in order of size:

1. **Propagation and a Python handler are not masked unless a throw is held.** A held throw waits for the handler. But when `e` leaves a `general_bracket` with nothing deferred, no hold is kept: `_pop_mask_holding` drops the depth and the hold it recorded, and from the eval-breaker check after its `_held.pop` call returns, through the check after `_pop_mask_holding`'s own call and every caller frame (`finally` blocks, `with` exits) up to and including the `except` clause that catches `e`, the thread is unmasked. A *new* throw that arrives there lands at the next such point and replaces `e` (the catcher sees the throw, with `e` as its `__context__`; measured by the wave 8.16c review's injection right after `_held.pop` returns). In GHC the exception propagates from the masked handler's `throwIO e` to the next `catch` without unmasking, and that handler runs masked, so the throw waits. While the release's `hand_back` runs and up to `general_bracket`'s re-raise, the thread is still masked, so there is no window there. Keeping the hold for `e` even with nothing deferred would close this window; it was not done in m7.8.16c because it would make every exception out of a bracket keep its traceback (and frames) referenced from `_held` until the watcher's next look, and defer every later throw to such a thread through the watcher.
2. **Delivery after the handler is late.** GHC delivers the held throw as the handler returns. vibe delivers it at the next unmasked point of this module, or through the watcher up to about 20 ms later. A handler that unmasks inside (an interruptible wait, `MaskedLock`'s waiting acquire) takes the held throw there, as GHC's interruptible operations would.
3. **`masked()` and `MaskedLock.masked()` still replace.** A throw *deferred* inside one of these blocks while `e` propagates out of it is raised in place of `e`, as before m7.8.16c (`_Mask.__exit__`, `_MaskedSection.__exit__`). `asyncio_run` and the ledger store's redo pattern depend on it. A throw *held* for a handled exception is not raised there.
4. The last bytecodes of `_OSThread._run`, after the thread leaves `_ending`, take a throw as before; the thread's outcome is already recorded.

**Implications:** a linked failure or a cancel can no longer leave a `MaskedLock` held, or the registry's own lock. Nor can it leak a resource that `allocate` made: unmasked, a tight allocate loop leaked 27 resources in 150 runs. Before this change, a failure landing just after the registry lock's acquire left that lock held and hung the close (two of three 150-run stress seeds on the old code). With a bare lock, the owner's lock was left held in 8 of 200 tight-loop runs. Outside these locks an exception can still land in Python code that Haskell would run masked, for example between two `TVar` writes of an `atomically` commit, so state left by an interrupted owner must not be persisted on the way out. Power-loss recovery depends on the ChainDB reopening correctly, not on clean cancellation.

**Status:** kept by decision (C1: keep #177 as it is); narrowed by m7.8.16b (VNODE-641), its part b (VNODE-660, the ledger store's locks), its part c (VNODE-663), m7.2.11c (`asyncio_run`, the masked close, the carrier) and m7.8.16c (VNODE-660, the in-flight exception). The GHC program `packages/vibe-core/tests/fixtures/ghc/masked_handler_order.hs` and its capture script record GHC's order for the m7.8.16c scenarios; the vector (`masked_handler_order.json`, GHC 9.6.7) is captured, and vibe matches it in all 11.

**Discovered during:** M7 kept-divergence review (2026-12-21); narrowed during M7.8.16b (VNODE-641); the in-flight swap found in the review of PR #289

## Kernel — throw-safe thread handles, signals and registry internals (M7.7.12f core pieces)

**Spec reference:** none (runtime supervision is not in the formal specs). Haskell: GHC base `mask`, `bracket`, `withMVar`, `throwTo` and `forkIO` (not vendored); cardano-node's signal handlers (`vendor/cardano-node/cardano-node/src/Cardano/Node/Handlers/TopLevel.hs:101-121`, a handler runs as its own thread and `throwTo`s the main thread); `mkPunishThisThread` (`Ouroboros/Consensus/Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:48-53`, ouroboros-consensus 88ae3dbc); the keep-alive and fetch-client registries (ouroboros-network f4bf3dd0); resource-registry 0.4.0.0 (`src/Control/ResourceRegistry.hs`, not vendored): `forkThread` under `mask_` (:1312-1359), `cancelThread` = `uninterruptibleCancel` (:1278-1279), `withRegistry` = `bracket newRegistry closeRegistry` (:733-737); `RAWLock` (`Ouroboros/Consensus/Util/MonadSTM/RAWLock.hs:185-198` at the parent of vendored `9913ef54b`); io-classes `registerDelay`.

**Era:** all

**Spec says:** nothing.

**Haskell does:** a `ThreadId` names one thread forever, and `throwTo` to a finished thread does nothing. A signal handler is a fresh thread that `throwTo`s the main thread, so the exception waits while the main thread is masked. Every lock is an `MVar` taken with `withMVar` (masked acquire and release, interruptible while it waits), and every wait is an STM `retry` or an `MVar` take; a fork, a cancel's wait and a `bracket` release run masked, so no lock can be left held by a thrown exception.

**Delta:** CPython raises an asynchronous exception at the eval-breaker check that ends a call, so a throw pending while a thread blocks in a bare lock's C acquire lands right after the acquire, before the `with` body, and the lock stays held (the locks survey of 2026-12-30). The M7.7.12f core pieces close the sites in the registry, the timer, the thread handles and the node's signal handlers:

- **Thread handles (core-A, survey rows 1 and 24).** `mk_punish_this_thread`, the keep-alive registry's `ThreadHandle`/`my_thread_id` and the fetch-client registry's cancels captured `threading.get_ident()`, which the OS reuses as soon as a thread ends: an invalid block's punishment, thrown after its peer's thread had ended, hit a new thread with the reused ident every time (200 of 200 in the survey). They now hold a `resource_registry.ThreadId`, which pins the registry thread itself and throws only while that thread is in its body, under the thread's own lock, as `cancel_thread` does; a throw to a thread that has ended does nothing. `my_thread_id()` refuses a thread the registry did not fork.
- **Signals (core-B, survey row 2, decision D1 (b)).** The node's `SIGTERM`/`SIGINT` handlers raised in the main thread at any bytecode, bypassing every mask: across 300 seeded trials a lock was left held by `atomically` or a `MaskedLock` dozens of times, and the main thread was left masked for good in 32 to 45. They now put the exception on a queue that a relay thread (`vibe-signals`) delivers with the registry's `throwTo`, as GHC's handler thread does: a masked main thread gets it when it unmasks. `_SHUTDOWN_MASK` and the second-signal default action are unchanged.
- **Registry and timer internals (core-C, survey rows 4, 8, 18, 19 and 20).** `timer._lock` (process-wide) is a `MaskedCondition`; `_OSThread._done` is a masked event and `cancel_thread` waits for it uninterruptibly; `_fork` and `_with_async` start their threads masked, so a throw cannot land inside `Thread.start` and leave `threading._active_limbo_lock` held for the whole process; the redelivery-hook and main-wake installs take their locks masked; `with_registry`'s `__exit__` masks itself with plain stores before any eval-breaker point, and a throw that is already pending as `__exit__` is called (it lands at the function's entry, `RESUME`, before its first statement) is caught by the carrier, which runs the masked exit itself, so the registry is always closed. The exit raises, in order: the first linked failure (unless already propagating), else a throw that arrived meanwhile, else the close's failure.
- **`MaskedCondition` (decision D3 (a)).** A condition variable on a `MaskedLock`: `with` and `masked()` as for the lock; `wait` runs masked from the release to the re-take, interruptible by default (in `_ACQUIRE_POLL_S` slices; a throw is raised with the lock held again), or `interruptible=False`. It may wake spuriously: a notify that races a slice's end goes, in CPython, to the waiter that has just timed out, so the wait reports a wake-up there and the caller rechecks its predicate (`wait_for` does). Only the `RAWLock` internals and the timer use it; a site where Haskell has a `TVar` (`cdbChain`, the followers, the chain-sel queue, `ControlMessageVar`'s `watch`) waits with STM `retry` instead (D3 (b)).

What is still not GHC's:

1. **asyncio's own internals (D5).** A throw that lands inside an event loop's bookkeeping is handled by `asyncio_run` (the entry above), not by these pieces; asyncio's internal locks and futures are out of scope.
2. **Signal handlers other than the node's.** A handler installed by a library or a test that raises still raises in the main thread at any bytecode.
3. **The other sites of the survey** belong to the lanes: the codec registration locks, `ControlMessageVar`, `TFetchRequestVar`, `_record` and `_close_mux` (S7, built: [networking](networking.md#networking-throw-safe-codec-registration-watcher-locks-app-outcomes-and-the-mux-close-m7712f-lane-s7)), the storage locks and the ledger store's pool (S6, built: storage entry "throw-safe storage locks"). The S2 and S8 sites (the logging handler locks, the lazy imports, the run shell's waits and `legacy_cbor`'s stack-size lock) are closed: see the next entry.
4. **The leaky bucket (D6).** The Genesis leaky bucket (VNODE-783) must throw to its peer through a core-A `ThreadId`, not an ident, once it is wired. The sqlite ledger store flavor gets this audit before it is selectable.
5. **One pending throw per thread.** GHC queues the `throwTo`s to a masked thread and delivers the first when it unmasks; the later ones wait in the queue while the handler that catches the first runs masked. `_throw_to` keeps one pending throw per thread, and a second replaces the first. With signals now going through `_throw_to`, a linked failure thrown while a masked main thread still holds a `SIGTERM`'s `SystemExit(0)` replaces it, and the node ends with status 1 where Haskell ends with `ExitSuccess`. Also, the relay delivers a moment after the handler returns: if another exception makes the main thread leave its wait in that moment, the `SystemExit(0)` lands while the shell stops the node threads (logged as a failure of that step; the first exception still decides the exit). Both need a signal and a linked failure within a few milliseconds of each other; neither leaves a lock held.
6. **Start-up `SIGTERM`.** At the cardano-node pin a `SIGTERM` during start-up throws `SigTermException` and one at runtime `ExitSuccess` (`throwSigTerm`, `TopLevel.hs:101-105`). vibe throws `SystemExit(0)` in both phases, as it did before M7.7.12f.

**Implications:** a punishment, a fetch-client or keep-alive cancel, a registry cancel, a linked failure or a `SIGTERM` can no longer leave the registry's locks, the timer lock, a thread's `_done` or `Thread.start`'s process-wide lock held, nor hit a thread other than its target, nor leave a `with_registry` open. Each fix has a test that fails on the code before it (`packages/vibe-cardano/tests/node/test_throw_safe_handles.py`, `test_signal_relay.py`, `packages/vibe-core/tests/test_throw_safe_core.py`, `test_masked_condition.py`).

**Discovered during:** the throw-safe locks survey (2026-12-30), after the M7.7.12c cutover.

**Status:** core pieces built in M7.7.12f; the lane pieces are built too: S2 and S8 (next entry), S6 (storage) and S7 (networking).

## Kernel — throw-safe runtime: logging, the deep-stack encode, lazy imports and the run shell's waits (M7.7.12f S2 and S8)

**Spec reference:** none (runtime supervision is not in the formal specs). Haskell: GHC base `mask`, `withMVar`, `withMVarMasked`, `throwTo` and the `Handle` lock's `withHandle_` (`GHC.IO.Handle.Internals`, not vendored); io-classes `MonadAsync` (an `Async`'s result `TMVar`, `waitCatch`) and `MonadTimer.timeout`; `runWith`, which runs `hardForkBlockchainTime` in the main thread (`Ouroboros/Consensus/Node.hs:547-563`, ouroboros-consensus 88ae3dbc).

**Era:** all

**Spec says:** nothing.

**Haskell does:** writes trace output through `Handle` operations whose lock is an `MVar` taken and put under `mask`; grows thread stacks on the heap, so it has no process-wide stack setting; links and initialises every module before `main` runs; and runs `hardForkBlockchainTime` in the main thread, so the node's start has no hand-over between threads. A thread's end is its `Async`'s result `TMVar`, filled under `mask` and read with STM.

**Delta:** four sites of the locks survey (2026-12-30), on the node's runtime paths, left a lock held when an asynchronous throw (a cancel, a linked failure, the relayed `SIGTERM`) landed right after a bare acquire. They are closed:

- **Logging (survey row 5, decision D4 (a)).** `logging.Handler` serialises output with a bare `RLock`. A cancelled thread that logged (`addBlockRunner` logs `AddedToCurrentChain` and is cancelled at every shutdown) could leave it owned by a dead thread, and every later log line through the handler, `logging.shutdown()` at exit included, blocked. `configure_logging`'s stderr and error-file handlers (`MaskedStreamHandler`, `MaskedFileHandler`) now get a `MaskedHandlerLock` from `createLock`: a re-entrant `MaskedLock` with the `acquire`/`release` and `_at_fork_reinit` that `logging` calls. The acquire and release are masked; `emit` runs in the caller's masking state, so a cancel still interrupts a write to a stalled pipe.
- **The deep-stack encode (row 21).** `legacy_cbor._dumps_on_deep_stack` took a bare `Lock` and set the process-wide `threading.stack_size` to 256 MB before its `try`. A worker's cancel that landed after the acquire left the lock held, so every later deep encode blocked; one that landed after the set left every thread started from then on with a 256 MB stack. The lock is a `MaskedLock`, and the acquire, the set and the restore run in `masked()` (`withMVarMasked`).
- **Lazy imports (row 22).** A first import on a worker thread takes the import system's per-module lock and runs the module's top level under it; a cancel there can leave the lock held, and the next importer deadlocks. `_preimport_modules` now also imports `_WORKER_LAZY_MODULES`: every module that an `import` reaches, transitively, from the mempool, the LSQ, local tx-submission and local tx-monitor servers, the N2N inbound server's mini-protocol bundle, the ledger rules and the Plutus evaluation, following top-level and function-local imports alike (159 modules at this ref). Following the top-level imports matters: the LSQ codec loads `consensus.ledger.query` at its top level, and its `answer_query` imports `query_answer` (and through it `query_hf` and `query_tables`) inside the function, on the N2C worker; the first version of the closure followed function-local imports only and missed those 31 modules. A test recomputes that closure from the sources and fails if one is not loaded after `_preimport_modules`.
- **The run shell's waits (row 23).** The `BlockchainTime` hand-over was a `concurrent.futures.Future`, and `NodeThreads.stop` waited on one `threading.Event` per thread. A throw to the main thread that landed in `Future.result`'s or `Event.wait`'s `with` entry left the `Condition`'s lock held by the main thread, and the other thread's `set_result` or `set` then blocked for good, past the registry's cancel. Both are STM now (D3 (b), an `Async`'s result `TMVar`): the hand-over is a `TMVar` filled by the slot loop's thread and read by the main thread in `timeout` slices of `_MAIN_WAIT_SLICE_S`, and each node thread's end is a `TVar` its registry thread writes in its done callback (which runs masked, after the outcome is recorded), which `stop` waits for in one `timeout(grace, ...)`.

What is still not GHC's:

1. **The hand-over itself.** vibe runs `hard_fork_blockchain_time` on a thread of its own with an event loop and hands the `BlockchainTime` to the main thread; Haskell calls it in the main thread. The wait is now throw-safe, but it is still a vibe-only step.
2. **Handlers that are not ours.** A handler added by a library or a test keeps `logging`'s bare `RLock`, and `logging`'s module lock stays bare (taken mostly at import time).
3. **Lazy imports outside the listed paths.** The closure test does not follow imports on other paths (the chain-sync and block-fetch apps, whose modules the older list imports), and it skips `if TYPE_CHECKING:` blocks; it leaves out the sqlite LedgerDB flavor (not selectable, D6), the test helpers and Mithril; and it does not follow a third-party package's own lazy imports.
4. **`shutdown`.** `NodeThreads.shutdown` is still a `threading.Event`; only the main thread sets it and the node's threads only read `is_set()`, which takes no lock.
5. **Memory.** The pre-import loads the 159 modules at start rather than on first use (measured at this ref in a bare interpreter: about 18 MB more peak resident memory and 0.15 s more start-up; the 31 modules the top-level-following closure added are about 3 MB of that, and most of them, the node configuration, protocol and topology modules, a real start loads anyway); a running node imports them anyway (the ledger rules on the first block, Plutus on the first script, the LSQ server on the first N2C client).

**Implications:** a log line, a deep encode, a first import or the main thread's waits at start-up and at shutdown can no longer be left holding a lock that another thread then waits for without end, so a cancel or a `SIGTERM` cannot turn a clean shutdown into an exit hang through them. Each fix has a test that fails on the code before it (`packages/vibe-cardano/tests/node/test_throw_safe_runtime.py`).

**Discovered during:** the throw-safe locks survey (2026-12-30), after the M7.7.12c cutover.

**Status:** built in M7.7.12f (lane S2/S8, rows 5, 21, 22 and 23).

## Forging — KES secret keys live in ordinary Python memory, with no kes-agent

**Spec reference:** none. Haskell: cardano-crypto-class keeps KES sign keys in mlocked libsodium memory (`MLockedSeed`, `MLockedSizedBytes`) and erases them with `forgetSignKeyKES` as the hot key evolves; cardano-node `Types.hs` `KESSource = KESKeyFilePath | KESAgentSocketPath`, `Protocol/Shelley.hs` reads a key from a kes-agent socket; `HotKey.mkDynamicHotKey`; `readLeaderCredentialsBulk`.

**Era:** Shelley onwards

**Spec says:** KES gives forward security: old-period keys must be unrecoverable.

**Haskell does:** locks KES secrets in memory, erases each old period's key, and can take keys from a kes-agent or a bulk credentials file.

**Delta:** `crypto/kes.py` and `consensus/protocol/hotkey.py` keep the KES secret as Python `bytes`; evolving drops the reference, and garbage-collected copies may linger. Keys come from a key file only (`--shelley-kes-key` after module 2.9). There is no kes-agent client, no bulk credentials and no mlocking. Evolution and poisoning semantics are ported and checked against the 11.2.4 `HotKey` call by call (`tests/conformance/vectors/consensus/hotkey/hotkey.json`, M7.3.10). One knock-on difference: when `updateKES` fails inside `evolveKey` (only if `maxKESEvolutions` exceeds Sum6KES's 64 periods), Haskell's `modifyMVar` puts back a state whose key was already erased, while vibe's state keeps the unevolved key; both raise `"Could not update KES key"` first.

**Implications:** no effect on validity or bytes. Forward security is weaker (old-period keys may be recoverable from swap or a memory dump). It matters for configuration if the evaluator sets a kes-agent socket instead of a KES key file.

Since M7.8.15a the live forge loop holds its KES key only in this `HotKey` (`instantiatePraosCredentials maxKESEvo`, built at start-up from the key file): `updateForgeState` evolves it slot by slot and the header is signed with `HotKey.sign`. The loop's own copy of the key, its `kes_update` loop and its exit on expiry are gone.

**Status:** kept by decision (kes-agent is a NEW item in the rework plan).

**Discovered during:** M7 kept-divergence review (2026-12-21)

## Forging — the forge loop's leader check reads sigma and f from interim sources

**Spec reference:** Ouroboros Praos (leader election, `φ_f(σ) = 1 - (1 - f)^σ`). Haskell: `checkIsLeader` (ouroboros-consensus 5.5.0.0, `Ouroboros/Consensus/Protocol/Praos.hs:408-430`) takes `sigma` from the ticked ledger view's `PoolDistr` (`individualPoolStake`, an exact `Rational`) and `f` from `praosLeaderF`, the genesis `activeSlotsCoeff` parsed as a `PositiveUnitInterval`.

**Era:** Babbage onwards (Praos)

**Spec says:** `σ` is the pool's exact share of the active stake; `f` is the genesis active slot coefficient.

**Haskell does:** decides `checkLeaderNatValue (vrfLeaderValue rho) sigma f` on exact rationals, with the `FixedPoint` Taylor comparison of `Cardano.Ledger.NonIntegral`.

**Delta:** the decision itself is the exact port (`vibe.cardano.consensus.protocol.leader`, checked against the 11.2.4 ledger oracle). `f` in `node/forge_loop.py` is interim until plan module 3.7: it is rebuilt from the float in `NodeConfig.active_slot_coeff` through its shortest decimal form (`0.05` becomes exactly `1/20`, so the published genesis values give Haskell's `f`). Until part 3.11b, `sigma` did not come from Haskell's `PoolDistr` (`calculatePoolDistr'`, cardano-ledger-core `Cardano/Ledger/State/SnapShots.hs:650-667`, which keeps every pool with `spssNumDelegators > 0` at its exact `spssStakeRatio`). It came from `stake_tvar` (`Fraction(PoolInfo.relative_stake)`, the exact binary value of a float computed by a division; or a legacy integer map), or, while that was empty, from `NodeKernel.stake_distribution`. Since part 3.11b both are deleted, and sigma is `meetsLeaderThreshold`'s `maybe 0 individualPoolStake` (`Praos.hs:551-554`) of the slot's `NodeKernel.ledger_view(slot)`, with no other source (see Status). Since M7.8.15a (EPOCH-M4) that view is read afresh in every slot. Before, the loop read `stake_distribution` once at start and kept its last sigma when a `stake_tvar` snapshot no longer held the pool, so a retired pool kept forging blocks that Haskell rejects with `VRFKeyUnknown`. The decision now runs where Haskell's does, inside `checkShouldForge` (`vibe.cardano.forge.forging`), through an interim protocol object (`INTERIM_PRAOS_LEADER_PROTOCOL`) on an `InterimTickedLeaderView` (the epoch nonce and the slot's ledger view, whose `plvPoolDistr` `meets_leader_threshold` reads); all 600 `checkIsLeader` oracle answers go through that path unchanged (`packages/vibe-cardano/tests/node/test_forge_leader_oracle.py`), including the 79 absent-pool cases with `f < 1` (never elected) and the 30 with `f = 1` (always elected, as Haskell's short-circuit does). Before part 3.11b the divergence was not limited to float precision. On the M7.3 devnet genesis (cardano-testnet `create-testnet-data`, which delegates stake to every pool), vibe-node's sigma for pool 3 was exactly `0` for the whole of runs `20261223t211054-42ef` and `20261223t213008-5da2`. The loop logged `stake=0.00%` at start and `stake=0.0000%` on all 359 elections. Haskell's `PoolDistr` holds pool 3 with non-zero stake, because the Haskell nodes adopted pool 3's blocks, and a pool missing from `PoolDistr` fails header validation with `VRFKeyUnknown`. The known causes are fidelity review CPH-7, EPOCH-12 and EPOCH-16: the genesis path never seeds the instant stake, and the PoolDistr derivation is not `calculatePoolDistr`. No file on disk can override sigma: part 3.11b deleted `NodeKernel.bootstrap_snapshots_from_mithril` and its hand-seeded stake-file read, and since M7.8.18a (RUN-14) the boot path no longer loads a legacy Praos nonce file under an env flag (`packages/vibe-cardano/tests/node/test_no_oracle_files.py`).

**Implications:** this is reachable from a node path, so it is a **defect**, not a kept gap. Every running vibe-node forger takes this path. With `f = 1`, `checkLeaderNatValue` leads without reading sigma, so the 3.6 devnet run exercises only that short-circuit. With any `f < 1` on this genesis, vibe-node is never elected, where Haskell would elect pool 3 in proportion to its stake. On a chain where the interim source does hold the pool, the float sigma can still flip a slot within about 10^-16 of the boundary. The divergence affects only whether vibe-node forges. It never accepts or rejects another node's block, because that goes through header validation. It cannot fork the chain, but a pool that never forges loses its rewards, and the forging criterion (devnet blocks accepted by Haskell at `f < 1`) cannot be met. Module 3.11 replaces the loop's call with `leader.check_is_leader` on the forecast ledger view's `PoolDistr`; the contract function is already implemented and checked against Haskell `checkIsLeader`. The PoolDistr itself must come from a `calculatePoolDistr` port (CPH-7, EPOCH-12) and genesis stake seeding (EPOCH-16).

**Status:** sigma repaired by part 3.11b (VNODE-709; CPH-7, closed on `docs/status/m7.3.11.toml`): the loop calls `meetsLeaderThreshold` (`leader.meets_leader_threshold`) on `NodeKernel.ledger_view(slot)`, so sigma is `individualPoolStake` of the held `ExtLedgerState`'s `PoolDistr`, an exact `Fraction` (0 for a pool not in it). `NodeKernel.stake_distribution`, `stake_tvar`, `PoolInfo.relative_stake`, the `stake_oracle.json` read and the `initial_pool_stakes` seeding are deleted. Where that view comes from, and how far it is exact, is the [consensus entry on the held ledger state](consensus.md#consensus-the-forge-loops-ledger-view-is-the-forecast-from-the-ledger-state-at-bcprevpoint) (decision D-I2). The genesis stake seeding of an empty-DB start is built by M7.3.16 (VNODE-540): `run.py` feeds the kernel `protocol_info_cardano`'s `pInfoInitLedger`, so on the Conway devnet each pool's sigma in epochs 0 and 1 is Haskell's 1/3 (from epoch 2 the view comes from the legacy stake copy the interim M7.3.16b seeds from `pInfoInitLedger`, and the forge fails closed there, M7.3.16c, the consensus entry "the forge fails closed when its leader-check stake is not the ledger's") (`test_forge_loop_sigma_is_the_snapshots`, against the 11.2.4 slot-1349 snapshot), and the `initial_pool_stakes` parser is deleted. The stale sigma (EPOCH-M4) is closed by M7.8.15a: the view is read in every slot, and the check runs inside `checkShouldForge`. Still open: `f` from the float (plan module 3.7), and the f < 1 devnet election-rate run (devnet lane, VNODE-540).

**Discovered during:** M7.3.6 (leader value check); sigma 0 measured in the M7.3 devnet run R2a (2026-12-23)

## Forging — the forge loop skips slots that Haskell's forge loop checks

**Spec reference:** none (node behaviour). Haskell: `forkBlockForging` (ouroboros-consensus 5.5.0.0, diffusion library, `Ouroboros/Consensus/NodeKernel.hs:539-564`) runs `forge` on `knownSlotWatcher` once for every slot. `forge` (`Ouroboros/Consensus/NodeKernel/Forge.hs:72-149`) exits early only for the reasons it traces: `getBlockContext` (`TraceSlotIsImmutable`, `TraceBlockFromFuture`), `TraceNoLedgerState`, `TraceNoLedgerView` (the slot is outside the ledger view's forecast range), `TraceForgeStateUpdateError`, `TraceNodeCannotForge` and `TraceNodeNotLeader`.

**Era:** Shelley onwards

**Spec says:** a slot leader may forge in every slot it leads.

**Haskell does:** checks leadership in every slot from the first known slot. Nothing in `forge` reads a peer's tip or an epoch boundary.

**Delta:** `node/forge_loop.py` adds five skips that are not in `forge`. This is fidelity review FORGE-6.

1. **Initial peer-sync gate** (`forge_loop.py`, before the main loop). No leadership check runs until a peer's announced block number is above 0 and ours has reached it. The code comment says Haskell blocks "in an STM retry on CurrentSlotUnknown until the node is synced". That is wrong: `knownSlotWatcher` waits only for the wall clock to be known, and has no peer or sync condition. In both M7.3 devnet runs, vibe-node was up about 10 s before slot 0 but first checked leadership at slot 6 (run `20261223t211054-42ef`) and slot 7 (run `20261223t213008-5da2`).
2. **`slot - tip.slot > 3k/f`** `continue`, and `slot > 10` with no tip. These approximate `TraceNoLedgerView`, but they measure from the selected tip's slot instead of using the HFC forecast horizon of the tip's ledger state.
3. **`Forge.Loop.EpochBoundarySkip`**: the forge slot is more than one epoch after the tip.
4. **`Forge.Loop.EpochBoundaryWait`**: the forge slot is exactly one epoch after the tip. Haskell ticks the chain-dependent state across the boundary instead (`tickChainDepState`).
5. **Peer-ahead skip** ("Skipping forge at slot"): a peer's announced block number is more than one above our tip.

**Implications:** all five are on the running node's forge path, so they are **defects**, not gaps. They only stop vibe-node from forging; they never change which blocks it accepts. A vibe-node that is the only producer on a chain never forges, because gate 1 waits for a peer. Gate 4 drops the first slots of every epoch that starts after the tip. Gate 5 trusts an unvalidated, monotonic peer tip, so a peer that announces an inflated tip stops forging. The f = 1 devnet check (M7.3.6) stays inside epoch 0, so it exercises only gate 1. Plan module M7.8.15 replaces `forge_loop.py` with a port of `forkBlockForging` and `forge`, which deletes all five.

**Status:** partly repaired in M7.8.15 (VNODE-579).

- Gate 5 is deleted: the loop no longer reads a peer's tip to skip a slot.
- Gate 1 stays for now, as a recorded interim deviation (Elder's call, 2026-12-24). With it deleted, the f = 1 devnet run `20261224t023229-0a43` (2026-12-24, k = 5) forged alone from slot 1. The Haskell nodes had connected inbound at the start, but vibe-node syncs only over its own outbound connections, and its reconnect backoff delayed those by 6 s. By then its own fork was 6 blocks deep, more than k, so neither side could switch, and Haskell adopted none of vibe-node's 184 blocks. Haskell does not fork here because its connection manager reuses a peer's inbound duplex connection for the outbound peer (`OutboundDupSt`), so it syncs as soon as a peer connects. The gate goes once vibe-node does the same: NET-15a, VNODE-644, whose acceptance includes removing gate 1 and re-running the f = 1 devnet check. Since the M7.7.12c cutover (VNODE-567) the gate's feed is `CandidatePeerTip` (`node/kernel_fetch.py`), read from the kernel's chain-sync handles in place of the legacy `peer_tip_block_no_tvar`. Its value is 0, which keeps the gate shut, until at least one peer's chain-sync client is idling (`cs_idling`: the peer has answered `MsgAwaitReply`, so it has sent every header it has), and then the highest block number among the peers' candidate heads. Without the idling condition the gate could open right after a producer restart, when each candidate has just been rolled back to the intersection near our own tip and before the peer's remaining headers arrive, and vibe-node would forge on a stale tip. The legacy feed read the peer's announced `Tip` and could not open early. The gate's condition itself (`peer_bn > 0 and our_bn >= peer_bn`, polled every 0.2 s) is unchanged. Haskell has no such gate: `forkBlockForging` (`NodeKernel.hs:539-564`) runs `forge` on every slot without looking at any peer, so gate 1 is vibe's alone; M7.8.15's port of `forkBlockForging` must justify keeping it or remove it (held item in the milestones, owner M7.8.15).
- Gate 2 is now exactly Shelley's forecast bound, and that includes a chain at Origin, which used to skip every slot above 10. Since M7.8.15a it traces `TraceNoLedgerView` with the `OutsideForecastRange` (`at`, `maxFor`, the slot) at Error, as `getLedgerView` does (`NodeKernel/Forge.hs:327-356`), and `TraceLedgerView` when the slot is in range. Gates 1, 3 and 4 are unchanged. A slot is skipped only when `slot >= swindow + succWithOrigin(tip slot)` (`ouroboros-consensus-cardano` `Shelley/Ledger/SupportsProtocol.hs:76-77`), with `swindow = ceiling(3k/f)` (`computeStabilityWindow`, cardano-ledger `Shelley/StabilityWindow.hs:18-21`). Since M7.8.5b the tip slot is that of `bcPrevPoint`, the tip of the ledger state Haskell forecasts from (`getLedgerView` on the forker at `bcPrevPoint`, `NodeKernel/Forge.hs:91-100`); it differs from the selected tip's only when the forge builds a sibling.
- ~~A sixth skip, found in the M7.8.5c review (2026-12-27) and not yet repaired: the loop never decides the slot it starts in. On its first pass it computes the next slot boundary (`wall_clock_to_slot(now) + 1`) and waits for it, so the start-up slot is decided only if `block_received_event` is set before that boundary, which depends on scheduling; the first slot after gate 1 opens is skipped the same way. Haskell's `knownSlotWatcher` has `wInitial = Nothing` (`Ouroboros/Consensus/BlockchainTime/API.hs:67`), so `runWatcher` reads the current slot and runs `forge` on it at once (`Ouroboros/Consensus/Util/STM.hs:135-137`). It costs at most one slot per start (or per gate-1 opening), only for whether vibe-node forges. The port of `forkBlockForging` in M7.8.15 (VNODE-579) removes it; the forge-loop tests do not pin it, because their slot ticker starts deciding at the slot after the start.~~ Repaired in M7.3.17b (VNODE-684, 2026-12-29, branch `m7.3.17b-hardfork-time-wiring`): the loop no longer reads the wall clock. It runs `forge` under `knownSlotWatcher btime` (`known_slot_watcher`, `Ouroboros/Consensus/BlockchainTime/API.hs:57-77`) over the node's `hardForkBlockchainTime`, so the first known slot is decided at once (`wInitial = Nothing`), then each change of the slot once; nothing runs while the slot is `CurrentSlotUnknown`, a slot the clock skipped is never checked, and a block arrival no longer wakes the loop. Tests: `packages/vibe-cardano/tests/node/test_forge_loop_known_slot.py`. One vibe-only difference stays until M7.8.15: the watcher runs in the forge thread itself (`_run_watcher_until`: the one `runWatcher` port, `vibe.core.resource_registry._run_watcher`, on the watcher wrapped so that its reader also ends the thread when the node's shutdown event is set; `NodeThreads.stop` wakes blocked transactions), instead of a `forkLinkedWatcherAllocate` thread that is only cancelled; this changes nothing a peer can see.
- Gates 3 and 4 remain, as a deliberate interim deviation. ~~Past an epoch boundary the loop has no forecast of the next epoch's ledger view, and its stake snapshot is still the tip epoch's. Its next-epoch nonce is ticked from the ChainDB's published `PraosState`, not from the chain-dependent state at `bcPrevPoint`.~~ Since M7.6.9d step 2 the loop reads the ledger view as Haskell's `getLedgerView` does (the hard fork `ledgerViewForecastAt` of the ledger state at `bcPrevPoint`, across a boundary within the era included) and ticks the `headerStateChainDep` of that state (`getTickedChainDepState`, `NodeKernel/Forge.hs:327-375`), so the next-epoch nonce is `tickChainDepState`'s `praosStateCandidateNonce ⭒ praosStateLastEpochBlockNonce` (`Praos.hs:447-462`) of the chain-dependent state at the predecessor (`packages/vibe-cardano/tests/node/test_forge_loop_nonce.py`). The gates stay only because the loop's era is still read off that state's era, not ticked across an era boundary, and they keep the change for the merge with M7.8.15 small. ~~Both gates compute epochs as `slot // epochLength` of the Shelley genesis (single-era: on preprod and mainnet four Byron epochs of 21600 slots precede Shelley, so the epoch numbers were wrong there).~~ Since M7.3.17b (2026-12-29) both epochs come from the hard fork `EpochInfo` of the ChainDB's current ledger (`tip_and_slot_epochs`: `epochInfoLedger`, `HardFork/Combinator/State.hs:161-168`), so they are per era; a slot past that summary's horizon (`PastHorizonException`) is skipped (`Forge.Loop.EpochPastHorizon`), never guessed. Tests pin both gates (`test_gate_3_skips_two_epochs_past_the_tip`, `test_gate_4_waits_in_the_epoch_after_the_tip` in `packages/vibe-cardano/tests/node/test_forge_loop_gates.py`). Those stand in single-era epochs; `packages/vibe-cardano/tests/node/test_forge_loop_epochs.py` runs the real `tip_and_slot_epochs` over the preprod genesis ledger (`pInfoInitLedger`: Byron epoch 1 starts at slot 21600, and slot 21601 is past the summary's horizon), through the loop there (the boundary wait at 21600, `EpochPastHorizon` after it, the loop still running) and over the node's ChainDB on Haskell's devnet database. The rest of M7.8.15 (VNODE-579) replaces the loop with a port of `forkBlockForging`; removing gates 3 and 4 is one of that card's acceptance items.

**Discovered during:** M7.3.6 devnet run R2a (2026-12-23), review of the run's forge-loop log

## Forging — the block context comes from `mkCurrentBlockContext` over an adapter of the pre-port ChainDB fragment

**Spec reference:** none (node behaviour). Haskell: `getBlockContext`, `blockContextFromPrevHeader` and `mkCurrentBlockContext` (ouroboros-consensus 5.5.0.0, diffusion library, `Ouroboros/Consensus/NodeKernel/Forge.hs:162-261`); `expectedFirstBlockNo` (`HeaderValidation.hs:311-313`; for Cardano the first era's, `HardFork/Combinator/Block.hs:237-240`, Byron's `BlockNo 0`); `headerIsEBB` (`Block/Abstract.hs:173`); `ChainDB.getCurrentChain` (`Storage/ChainDB/API.hs:207-240`); `forgeShelleyBlock`'s `prevHash` (ouroboros-consensus-cardano `Shelley/Ledger/Forge.hs:81-86`).

**Era:** all

**Spec says:** a slot leader extends its selected chain; when another leader's block is already in the slot, the new block competes with it.

**Haskell does:** reads `ChainDB.getCurrentChain` and, by the five branches of `mkCurrentBlockContext`, forges `expectedFirstBlockNo` on genesis, builds on the anchor of an empty fragment unless the anchor's slot is not before the current slot (`TraceSlotIsImmutable`), builds on a tip before the slot, refuses a tip after the slot (`TraceBlockFromFuture`), and for a tip in the current slot forges a sibling: the tip's own block number on the tip's predecessor (or the successor of the tip, if it is an EBB). The forged header takes `bcBlockNo` and the tip hash of the ledger state at `bcPrevPoint`.

**Delta:** M7.8.5a ported all five branches as `vibe.cardano.forge.block_context.mk_current_block_context`; M7.8.5b wires them in. `node/forge_loop.py` calls `get_block_context` once per slot before the leadership check, skips the slot on either trace, and passes the `BlockContext` to `forge/block.py`, which writes `bcBlockNo` and `bcPrevPoint`'s hash (null for `GenesisPoint`) into the header; the loop's own `prev_block_number + 1` bookkeeping is deleted. Two narrower points remain. (1) The node's ChainDB is still the pre-port one: its fragment is a list of entries with no anchor, which keeps the ImmutableDB tip as an entry. `current_chain` adapts it to `AF.anchorNewest 1` of the current chain (the newest entry anchored at the one before it, the ImmutableDB tip entry as an anchor, a lone entry anchored at its predecessor from the ImmutableDB tip or the VolatileDB). `mkCurrentBlockContext` reads only the head and the point before it, so the answer is Haskell's, except when a lone entry's predecessor is in neither store, where Haskell always has the anchor; the adapter then takes the entry as the anchor and forges nothing in its slot. ~~(1)~~ Done in M7.6.9d (step 2): `get_block_context` is `mkCurrentBlockContext` over the ported ChainDB's `getCurrentChain`, Haskell's `AnchoredFragment` anchored at the ImmutableDB tip, and the adapter is deleted. (2) `headerIsEBB` of a Byron-era header raises `ByronBlockNotSupported` instead of answering, as every Byron header does in vibe-node (DEFER-LOW; see the consensus gap on `TipInfoIsEBB`).

**Implications:** a same-slot election after another leader's block now gives a sibling, as Haskell's does, instead of a child in its parent's slot that Haskell's `validateEnvelope` rejects as `UnexpectedSlotNo` (`minimumNextSlotNo` is `succ`, `HeaderValidation.hs:333-342`). Point (1) can only cost a slot on a ChainDB whose selected chain has lost its predecessor; point (2) matters only when the tip is a Byron header in the current slot, which no target network has.

**Status:** closed for FORGE-3 by M7.8.5b (offline: the 460 Haskell-forged preview blocks replayed through the node's ChainDB, `packages/vibe-cardano/tests/node/test_forge_loop_block_context.py`); ~~residual (1) goes with the ChainDB cutover, M7.6.9 (VNODE-566), when the node's current chain becomes Haskell's `AnchoredFragment`~~ residual (1) closed by M7.6.9d (the devnet ImmutableDB tip, a fresh empty database's genesis, and the sibling, less-than and greater-than branches over the ported ChainDB, same test file); residual (2) with Byron, M7.4.27 (VNODE-584, DEFER-LOW). The devnet same-slot check (no `UnexpectedBlockNo` or `UnexpectedSlotNo` in the Haskell logs) is M7.8.15's.

**Discovered during:** M7.8.5a (block context port, 2026-12-24); updated by M7.8.5b (call sites, 2026-12-24)

## Forging — the TPraos eras (Shelley to Alonzo) forge as Haskell does, but the TPraos leader check is not wired into the hard fork yet

**Spec reference:** none (node behaviour). Haskell: `shelleySharedBlockForging` (ouroboros-consensus-cardano `Shelley/Node/TPraos.hs:102-137`), TPraos `mkHeader` (`Shelley/Protocol/TPraos.hs:99-125`), `forgeTPraosFields` and `tpraosCheckCanForge` (ouroboros-consensus-protocol `Protocol/TPraos.hs:132-160`, `:484-509`), the TPraos `completeConsensusConfig` (`Shelley/ShelleyHFC.hs:265-270`), and their use in `blockForgingShelleyBased` (`Cardano/Node.hs:1005-1050`). The TPraos `checkIsLeader` (`Protocol/TPraos.hs:318-370`) and `meetsLeaderThreshold` (`:432-453`), with the overlay schedule (`classifyOverlaySlot`, `lookupInOverlaySchedule`, cardano-protocol-tpraos `Rules/Overlay.hs:314-344`).

**Era:** Shelley, Allegra, Mary, Alonzo

**Spec says:** a slot leader of a TPraos era forges a block with a TPraos header (separate nonce and leader VRF certificates).

**Haskell does:** builds one `BlockForging` record for every Shelley-based era over one shared HotKey: TPraos records for Shelley..Alonzo and Praos records for Babbage, Conway and Dijkstra. Each record's `forgeBlock` is `forgeShelleyBlock` with its protocol's `mkHeader`; a TPraos record's `checkCanForge` is `tpraosCheckCanForge` with the hash of its own VRF key. The leader proof a TPraos record gets comes from the TPraos `checkIsLeader`.

**Delta:** M7.8.8a ported forging for the Praos eras; M7.8.8b ports it for the TPraos eras (`vibe.cardano.consensus.protocol.tpraos`: `TPraosParams`, `mk_tpraos_params`, `TPraosConfig`, `TPraosIsLeader`, `forge_tpraos_fields`, `tpraos_check_can_forge`; `forge.block`: the TPraos `mkHeader`, the Shelley-family body for Shelley, Allegra and Mary) and the TPraos leader check as a library function (`tpraos_check_is_leader` over a `TickedTPraosState`, with `meets_leader_threshold` and the overlay schedule in `vibe.cardano.protocol.tpraos.overlay`). Forged TPraos headers and blocks are Haskell's bytes (the four consensus golden TPraos blocks re-signed from their seeds; 432 Haskell-written preview Alonzo blocks re-forged). What is not ported is what feeds the leader check in a running node: the TPraos `tickChainDepState` and the `TPraosLedgerView` forecast (the hard fork's TPraos `tick` and `check` still raise, `hardfork/combinator/protocol.py`), the hard fork `check`'s dispatch of a TPraos era to `tpraos_check_is_leader` (it calls the Praos `check_is_leader` for every era it reaches), and the TPraos partial consensus configs in `protocol_info_cardano` (`cardano_consensus_config` keeps `None` for Shelley..Alonzo; filling it with `mkTPraosParams` also turns on the Byron-to-Shelley `tpraosInitialNonce` translation, a behaviour change for replays from Byron). All four are TPraos validation, M7.3.18 (VNODE-585). `completeConsensusConfig` has two ports meanwhile: `hardfork/combinator/basics.complete_consensus_config` builds the `TPraosConfig` (`ShelleyHFC.hs:265-270`; `distrib_top_level_config`, so forging and queries), while `protocol._complete_consensus_config`, which `tick`, `check`, `update` and `reupdate` use, still raises `NotImplementedError` for a TPraos era on purpose, as the guard for those unwired steps; M7.3.18 replaces it with the `basics` one. So nothing in the running node produces a `TPraosIsLeader`, and the node's leadership step is Praos's. Dijkstra's record is not built: Dijkstra is `UnsupportedEra` on the 11.2.4 repair target.

**Implications:** the library forges any Shelley-based era as Haskell does, and decides TPraos leadership as Haskell does given a ticked TPraos state. The running node still forges only in Babbage and Conway. Every target network (preview, preprod, mainnet, the devnet) is in Conway, so no running node is affected. A devnet started in a TPraos era would forge nothing until the chain reaches Babbage: in every slot the forge loop's hard fork ledger view and tick raise `NotImplementedError` for the pre-Babbage state (`hardfork/combinator/ledger.py`, `protocol._complete_consensus_config`) before any leader check, and `node/forge_loop.py` logs "No leadership check at slot N (not ported)" and skips the slot. The interim adapter `forge_block`'s refusal of a non-`TPraosIsLeader` proof in a TPraos era is a guard for direct callers only; the loop never reaches it.

**Status:** forging and the leader check closed by M7.8.8b (FORGE-8 for the TPraos eras); the TPraos tick, ledger view forecast and the TPraos configs of `protocol_info_cardano` stay with M7.3.18 (DEFER-LOW).

**Discovered during:** M7.8.8a (Praos block forging, 2026-12-25); narrowed by M7.8.8b (TPraos block forging and the TPraos leader check, 2026-12-28 and 2026-12-29)

## Forging — the forge's validated transactions: `rematchValidatedTxs` is ported, the typed `ShelleyValidatedTx` is not yet

**Spec reference:** none (node behaviour). Haskell: `hardForkForgeBlock`'s `injectValidatedTxs` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Forging.hs:341-366`), `rematchValidatedTxs` (`HardFork/Combinator/InjectTxs.hs:75-213`), `extractTx (ShelleyValidatedTx _txid vtx) = SL.extractValidatedTx vtx` (ouroboros-consensus-cardano `Shelley/Ledger/Forge.hs:78-79`).

**Era:** all (Shelley-based forging; Byron as the other side)

**Spec says:** nothing.

**Haskell does:** re-matches the forge's validated transactions to the ticked ledger's era. They come from a mempool snapshot revalidated against that very state, so anything but "all already in the era" is a bug: an untranslatable transaction is `error "Impossible! some transactions were rejected as untranslatable ..."`, a batch that decodes again in the ledger's era (`ApplyTxs`) is `error "Impossible! we have translated the txs to the current era ..."`, and a batch mixing both kinds is `rematchValidatedTxs`'s own `error`. No block is forged in any of these cases. A transaction of another era is not re-wrapped as validated: it is serialised after `txForgetValidated` and decoded as a plain `GenTx`.

**Delta:** M7.8.9c ports this exactly (`consensus.hardfork.combinator.forging._inject_validated_txs` over `inject_txs.rematch_validated_txs`, each `error` a `RuntimeError` with Haskell's text): another Shelley-based era is forgotten by its era instance and re-decoded with the real `GenTx` codecs, and across the Byron boundary nothing is decoded or forgotten. Until m7.8.9b the validated transaction the forge gets is not the typed `ShelleyValidatedTx`: `forge.block._extract_tx` takes an `AlonzoSegWitTx` or a transaction's original bytes, and an era with no registered instance raises `NotImplementedError` naming m7.8.9b when a transaction of it must be forgotten (still no block, as in Haskell).

Since M7.8.8b, `_extract_tx` also forges Shelley, Allegra and Mary bodies, and there it differs from Haskell: a typed `ShelleyValidatedTx` in a Shelley-family era raises `TypeError` ("a validated Alonzo-family transaction in ..."). In Haskell every Shelley-based era's mempool holds `ShelleyValidatedTx` and `extractTx` always succeeds (`Shelley/Ledger/Forge.hs:78-79`). vibe's only mempool instance is Conway's, so a `ShelleyValidatedTx` here always wraps a `ConwayTx`, and splitting it into a Shelley-family body would be wrong; the refusal stands until a Shelley-family mempool instance exists. A Shelley-family transaction reaches the forge as a `SegWitTx` or as its bytes.

**Implications:** none on verdicts: Haskell forges nothing in every cross-era case, and neither does vibe. The forge golden tests (`packages/vibe-cardano/tests/forge/test_forge_shelley_block_golden.py`) are unchanged. The Shelley-family `TypeError` cannot fire on a target network (all are in Conway) or in a running node (a TPraos-era forge loop skips every slot before forging, see the TPraos entry above).

**Status:** the `rematchValidatedTxs` half resolved (M7.8.9c, VNODE-573); the typed `ShelleyValidatedTx` half is m7.8.9b's; the milestones row closes in m7.8.9d. The Shelley-family refusal goes when a Shelley, Allegra or Mary mempool instance is ported (DEFER-LOW: no target network is in those eras).

**Discovered during:** M7.8.8a (Praos block forging); updated in M7.8.9c and M7.8.8b (2026-12-29).

## Forging — the interim forge adapter takes the era from the tip and a ticked state holding only the tip

**Spec reference:** none (node behaviour). Haskell: `forge` (ouroboros-consensus-diffusion `NodeKernel/Forge.hs:91-127`) ticks the ledger state at `bcPrevPoint` to the current slot and calls `forgeBlock` of the hard fork record; `hardForkForgeBlock` (ouroboros-consensus `HardFork/Combinator/Forging.hs:302-431`) picks the era of that ticked ledger state.

**Era:** all

**Spec says:** the block is forged in the era of the current slot.

**Haskell does:** the hard fork record's `forgeBlock` reads the era off `TickedHardForkLedgerState` and calls that era's `forgeShelleyBlock` with the era's `TopLevelConfig` (`distribTopLevelConfig`) and ticked state. `forgeShelleyBlock` reads only `getTipHash` of the ticked state.

**Delta:** the hard fork record is ported (`consensus.hardfork.combinator.forging`) and tested on its own, but `node/forge_loop.py` still holds no ticked ledger state, so it drives the Conway Praos record of `consensus.shelley.node_praos` (M7.8.15a), whose `forgeBlock` calls `forge.block.forge_block`, an interim adapter, in the era the loop's interim ticked ledger state carries. The adapter builds the era's `TopLevelConfig` from the Shelley genesis and the node's `cardanoProtocolVersion`, signs through the HotKey that the leadership step's `updateForgeState` evolved (M7.8.15a), builds a `TickedShelleyLedgerState` whose only field is the tip at `bcPrevPoint`, then calls `forge_shelley_block`. ~~The era comes from `forge_loop.forge_era`: the era tag of the newest fragment entry, or, on an empty chain, the era the `TestXHardForkAtEpoch 0` triggers reach at genesis. On an empty chain whose triggers stop before Conway, the era is known only inside epoch 0 of a Shelley-based era; elsewhere the loop forges nothing and logs `Forge.Loop.NoForgeEra`.~~ Since M7.6.9d step 2 the era is that of the ledger state the forker gives at `bcPrevPoint` (`forge_era` and `NoForgeEra` are deleted). That equals Haskell's era because eras change only at epoch boundaries and the loop's FORGE-6 gates 3 and 4 skip every slot outside the tip's epoch. The forge's transactions are the loop's `mempool_txs` (still always empty).

**Implications:** the header bytes and body are Haskell's (byte-identical on 1,125 db-synthesizer blocks and 434 preview blocks). The era cannot differ from Haskell's: the gates skip the slots where the ticked era could be a later one.

**Status:** interim; deleted with `forge_loop.py` by M7.8.15 (VNODE-579), whose port of `forkBlockForging` and `forge` drives the hard fork record from the ticked ledger and chain-dependent states.

**Discovered during:** M7.8.8a (Praos block forging, 2026-12-25)

## Forging — `assert (verifyBlockIntegrity ...)` runs on every forged block

**Spec reference:** none (node behaviour). Haskell: `forgeShelleyBlock` returns `assert (verifyBlockIntegrity (configSlotsPerKESPeriod (configConsensus fbConfig)) blk) blk` (ouroboros-consensus-cardano `Shelley/Ledger/Forge.hs:64-67`); `verifyBlockIntegrity` (`Shelley/Ledger/Integrity.hs:15-22`).

**Era:** Shelley onward (the TPraos eras since M7.8.8b)

**Spec says:** nothing about self-checks.

**Haskell does:** GHC's `assert` is compiled in only without `-fignore-asserts` (implied by `-O`). Release builds of cardano-node are optimised, so the check is normally off there.

**Delta:** `forge.block.forge_shelley_block` uses a Python `assert` statement, which runs unless Python is started with `-O`. vibe-node runs without `-O`, so every forged block costs one extra KES verification and a body-hash comparison (measured by `tests/benchmark/test_bench_forge.py`, still well under the 200 ms forge budget). A block that fails the check raises `AssertionError`, which the forge loop logs as a failed forge, and nothing is stored or announced.

**Implications:** none for agreement with Haskell. A block that would fail the check is one Haskell's peers reject (`verifyBlockIntegrity` is part of block-fetch's `blockMatchesHeader` and of header validation), so not sending it changes no verdict.

**Status:** deliberate deviation, kept.

**Discovered during:** M7.8.8a (Praos block forging, 2026-12-25)

## Forging — `TraceForgeEvent` is logged through stdlib logging, with transcribed reason texts and six constructors not emitted

**Spec reference:** none (node tracing). Haskell: `data TraceForgeEvent` and `TraceLabelCreds` (ouroboros-consensus 5.5.0.0, diffusion library, `Ouroboros/Consensus/Node/Tracers.hs:291-454`); `forHuman`, `namespaceFor`, `severityFor`, `privacyFor` and the `TraceLabelCreds` instance (`tracing/Ouroboros/Consensus/Tracing/Consensus.hs:116-136, 1560-1761`); `renderPointAsPhrase` (`Tracing/Render.hs:119-126`); `forge`, `getLedgerView` and `getIsLeaderProof` (`NodeKernel/Forge.hs:72-149, 327-413`); `hardForkBlockForging (const "Cardano")` (ouroboros-consensus-cardano `Cardano/Node.hs:996`).

**Era:** Shelley onwards

**Spec says:** nothing; tracing is node behaviour.

**Haskell does:** traces every step of the forge through the `trace-dispatcher` framework: `TraceLabelCreds "Cardano" ev` for each event, with its namespace, severity, privacy (`ForgeStateUpdateError` is `Confidential`), a machine form and a human form (`With label "Cardano", <forHuman ev>`). The reasons of `TraceForgeStateUpdateError` and `TraceNodeCannotForge` are shown with GHC's derived `Show` of the hard fork values (`OneEraForgeStateUpdateError`, `OneEraCannotForge`). The forge-state info (the HotKey's `KESInfo`) goes to its own tracer, which cardano-node turns into the `Forge.StateInfo` trace and KES metrics.

**Delta:** since M7.8.15a, `vibe.cardano.forge.trace` has the constructors the loop can emit (`TraceStartLeadershipCheck`, `TraceSlotIsImmutable`, `TraceBlockFromFuture`, `TraceBlockContext`, `TraceNoLedgerView`, `TraceLedgerView`, `TraceForgeStateUpdateError`, `TraceNodeCannotForge`, `TraceNodeNotLeader`, `TraceNodeIsLeader`, `TraceForgedBlock`, `TraceDidntAdoptBlock`, `TraceAdoptedBlock`), Haskell's human texts, namespaces, severities and privacy, and logs each one through Python `logging` at the mapped level (Debug, Info, Error, Critical), with the `TraceLabelCreds` human prefix, the namespace (`event`), the slot and the label (`creds`) in the record. The differences:

1. The `show` texts of the reasons (for example `S (S (S (S (S (S (Z (WrapCannotForge {unwrapCannotForge = PraosCannotForgeKeyNotUsableYet (KESPeriod 8) (KESPeriod 9)})))))))`) are transcribed by hand from the derived instances (Conway is `CardanoEras` index 6), not produced by an oracle.
2. ~~`TraceNoLedgerState`, `TraceLedgerState`, `TraceForgeTickedLedgerState` and `TraceForgingMempoolSnapshot` are not emitted: there is no forker at `bcPrevPoint` (FORGE-1) and no mempool snapshot (MEMP-5). `TraceForgedInvalidBlock` is not emitted, because the forged block is adopted without validation (FORGE-4). `TraceAdoptionThreadDied` is not emitted, because the loop adds the block inline.~~ Since M7.6.9d step 2 the loop takes a read-only forker at `bcPrevPoint` and emits `TraceNoLedgerState` (Error) and `TraceLedgerState` (Debug) as `forge` does (`NodeKernel/Forge.hs:91-98`; texts `Consensus.hs:1584-1593`), and `addBlockToChainDB` (`Forge.hs:274-323`) adds the block with `addBlockAsync` and emits `TraceForgedInvalidBlock` (Error, `Consensus.hs:1630-1634`) when ChainSel marks it invalid. The reason in its text is Python's `repr` of the ChainDB's `ExtValidationError`, not GHC's `show`. Still not emitted: `TraceForgeTickedLedgerState` and `TraceForgingMempoolSnapshot` (no mempool snapshot, MEMP-5), and `TraceAdoptionThreadDied` (the forge thread waits for `blockProcessed` itself, with no adoption thread).
3. `TraceForgedBlock` carries no mempool size or measure (MEMP-5); `forHuman` does not show them.
4. The node uses the Conway era's `BlockForging` (`praosSharedBlockForging`, label `Shelley_Conway`) directly, not the hard fork record, so the trace label `"Cardano"` is a constant of the loop.
5. The forge-state info is a DEBUG line, not cardano-node's `Forge.StateInfo` trace or its KES metrics.
6. There is no machine (JSON) form, no `forMachine` detail levels and no privacy filtering; the trace-dispatcher configuration does not apply to these events.

**Implications:** log text and severity only, never block, transaction or tip validity. Scripts that read the forge's log lines must use Haskell's texts (`Leading slot N`, `Forged block in slot N`, `Didn't adopt forged block in slot N`); the loop's own texts (`Elected leader for slot`, `Forged block #n at slot`, `Forge.Loop.ForgedBlock`, `Forge.Loop.Timing`, `orphaned (tip changed)`) are gone. `infra/devnet/scripts/run_f_one.sh` and `infra/preview-sync/scripts/forge_watcher.sh` read the new texts (elected is `Leading slot N` or `We are the leader in slot N, but we cannot forge`; orphaned is `Didn't adopt forged block in slot N`; the watcher takes each forge's hash from `Adopted block forged in slot N: <hash>`), checked against lines the real tracer writes by `packages/vibe-cardano/tests/forge/test_forge_log_readers.py`. A mistake in a transcribed `show` text changes a log line only.

**Status:** open (TRACE-1, `TraceForgeEvent` half, partly closed by M7.8.15a and M7.6.9d). An oracle check of the reason texts is a held-off item of M7.8.15 (the `TraceForgedInvalidBlock` reason's `show` text with it); items 2 and 3 close with MEMP-5 and the `forkBlockForging` port (M7.8.15); item 4 with the hard fork forging port.

**Discovered during:** M7.8.15a (forge leadership step, 2026-12-25)
