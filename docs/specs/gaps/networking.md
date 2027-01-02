# Networking — Critical Gap Analysis

**67 critical gaps** where the spec and Haskell diverge in consensus-affecting ways.
Each gap must be matched to Haskell behavior exactly.

**Severity:** critical = must match Haskell behavior exactly (consensus-affecting)

---

## 1. 004772a1

**Era:** multi-era

**Spec says:** When any mini-protocol terminates, the inbound governor restarts the responder and updates internal state. Two cases: (1) clean termination → restart responder; (2) error → multiplexer closes, connection thread exits, inbound governor forgets connection (MuxTerminated). The inbound governor does not notify the connection manager about a terminating responder.

**Haskell does:** The provided `runResponder` function only shows how a single responder is run on the mux. It uses `tryJust` to catch synchronous exceptions (letting async exceptions propagate). It dispatches based on whether the mini-protocol is ResponderProtocolOnly or InitiatorAndResponderProtocol. However, the restart logic and the distinction between clean termination vs error (triggering MuxTerminated) is NO

**Delta:** The provided code only covers the invocation of a single responder run, not the restart-on-termination or forget-on-error logic described in the spec. The critical branching (clean termination → restart vs error → MuxTerminated/forget connection) is implemented elsewhere, likely in the main inbound governor event loop. The exception filtering (tryJust excluding async exceptions) is consistent with the spec's statement that errors in the multiplexer cause it to close, but the actual state transit

**Implications:** A Python implementation must: (1) implement a wrapper around responder execution that catches only synchronous/recoverable errors; (2) on clean termination, automatically restart the responder and update the STM-like tracking state; (3) on error, trigger a MuxTerminated-equivalent path that forgets the connection; (4) NOT notify the connection manager when a responder mini-protocol terminates. The restart loop and error-vs-termination branching must be implemented at a higher level than the sing

**Our status:** partly repaired in M7.7.4 (VNODE-460). The Haskell restart is at `InboundGovernor.hs:433-475` (ouroboros-network f4bf3dd0): `Right ()` runs the responder again (`TrResponderRestarted`), and `Left e` leaves the mux to stop. `launch_responder_bundle` (`node/miniprotocol_bundle.py`) now runs every responder again after a clean exit (the peer sent `MsgDone`), and chain-sync gets a fresh follower per run. This matters for real: on the f = 1 devnet run `20261224t023229-0a43` (2026-12-24) each Haskell node ended its chain-sync with vibe-node, promoted it again about two minutes later, and timed out after 10 s in `StIntersect` because the server was gone. Still open: an error in one responder ends only that responder instead of stopping the mux, a server that rejects an unexpected message returns as if it ended cleanly, and there is no inbound governor state (NET-15).

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 2. 0153ea6c

**Era:** multi-era

**Spec says:** When requestOutboundConnection is called and the connection is in TerminatingState, the call blocks until the connection reaches TerminatedState, then restarts the connection process from the initial state.

**Haskell does:** No implementing Haskell code was provided for analysis.

**Delta:** Cannot verify implementation correctness — no code available to compare against the spec rule.

**Implications:** The Python implementation must ensure that requestOutboundConnection correctly blocks (awaits) when the connection is in TerminatingState, waits for the transition to TerminatedState, and then re-initiates the connection from the initial state. Without reference implementation code, we must rely solely on the spec for correctness.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 3. 027fed42

**Era:** multi-era

**Spec says:** The Ledger kind defines two associated type families: AuxLedgerEvent l (auxiliary events produced during ledger state transitions) and LedgerErr l (the error type for ledger rule failures), both parameterized by a ledger type l.

**Haskell does:** No implementing Haskell code was found for analysis.

**Delta:** Cannot verify whether the Python implementation correctly defines and uses these associated type families since no Haskell reference implementation was provided. The spec requires that any Ledger instance must define both AuxLedgerEvent and LedgerErr as associated types.

**Implications:** The Python implementation must ensure that: (1) every concrete ledger type defines both an auxiliary event type and an error type, (2) the error type is used consistently in ledger rule failure paths, and (3) auxiliary events are emitted during state transitions. Without reference code, we must test against the spec directly.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 4. 02ca84cb

**Era:** multi-era

**Spec says:** The node-to-node protocol consists of exactly three mini-protocols: chain-sync, block-fetch, and tx-submission.

**Haskell does:** The NodeToNodeProtocols data type includes five mini-protocols: chain-sync, block-fetch, tx-submission, keep-alive, and peer-sharing.

**Delta:** The Haskell implementation includes two additional mini-protocols (keepAliveProtocol and peerSharingProtocol) beyond what the spec describes. The spec enumerates only three mini-protocols, but the implementation has evolved to include keep-alive (for connection liveness detection) and peer-sharing (for peer discovery) as mandatory fields in the protocol bundle.

**Implications:** A Python implementation that strictly follows the spec would only implement three mini-protocols and would fail to interoperate with real Cardano nodes that expect keep-alive and peer-sharing negotiation. The Python implementation must include keep-alive and peer-sharing mini-protocols to be compatible with the actual network. The spec appears to be outdated relative to the implementation.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 5. 06d60826

**Era:** shelley

**Spec says:** A stake pool retirement certificate contains (1) the public key hash H(vk_pool) of the pool, and (2) the epoch number starting from which the pool will cease to operate. It requires a witness for the pool key sk_pool only.

**Haskell does:** The RetirePoolTxCert pattern matches on KeyHash StakePool and EpochNo, which directly corresponds to the spec. The Haskell test poolRetirement checks a property poolRetirementProp that validates the retirement epoch is within bounds (currentEpoch to currentEpoch + maxEpoch as defined by the ppEMax protocol parameter). The spec does not explicitly mention the eMax bound in this section, but the led

**Delta:** The spec description does not mention the eMax protocol parameter constraint on the retirement epoch, but the Haskell implementation and tests enforce that the retirement epoch must satisfy: currentEpoch < retireEpoch <= currentEpoch + eMax. This is an implicit ledger rule not stated in the certificate description.

**Implications:** The Python implementation must enforce the eMax bound on the retirement epoch when validating retirement certificates in transaction processing. Simply storing the two fields is not sufficient for full validation; the retirement epoch range check must also be implemented.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 6. 07982393

**Era:** conway

**Spec says:** LEDGERS applies LEDGER repeatedly for each transaction in a list of transactions. No mention of transaction indices being passed to each LEDGER invocation.

**Haskell does:** The implementation zips the transaction list with [minBound..] to produce incrementing transaction indices (TxIx), starting from minBound (which is 0 for Word32/Word16). Each LEDGER call receives its positional index via LedgerEnv. It also passes 'Just epochNo' rather than a plain epochNo, and uses strict left fold (foldM with bang pattern on accumulator).

**Delta:** The spec describes simple repeated application of LEDGER, but the implementation adds: (1) transaction index tracking via zip [minBound..], where each transaction receives its sequential position index; (2) the epoch number is wrapped in Just (Maybe type) in the LedgerEnv; (3) strict evaluation via bang pattern on the accumulator state. The transaction index is an implementation detail not mentioned in the abstract spec rule.

**Implications:** Python implementation must: (1) zip transactions with indices starting from 0 (matching minBound for the TxIx type) and pass the index to each LEDGER call; (2) wrap epoch number in Optional/Maybe when constructing the ledger environment; (3) ensure sequential (left-fold) processing with each step's output feeding the next step's input. The strictness bang pattern is a Haskell-specific optimization and not relevant to Python.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 7. 07997f1d

**Era:** conway

**Spec says:** For CC voters: 'just c ∈ range (gState .ccHotKeys)' — the credential c must appear wrapped in 'just' (i.e., the Maybe/Optional value must be 'Just c', not 'Nothing') in the range of the ccHotKeys mapping. This distinguishes active committee hot keys from resigned ones (mapped to Nothing).

**Haskell does:** No implementing Haskell code was found to verify. The implementation may or may not correctly handle the 'just c' (Some vs None) distinction for CC hot keys.

**Delta:** Without implementation code, we cannot verify that the CC check properly requires 'Just c' in the range rather than merely checking that c appears anywhere in ccHotKeys (e.g., as a domain key, or ignoring the Just/Nothing distinction). The 'just c' wrapping is a subtle but critical detail — a resigned CC member (mapped to Nothing) should NOT count as registered.

**Implications:** The Python implementation must ensure: (1) CC registration checks that Just(credential) is in the VALUES of ccHotKeys, not the keys; (2) Nothing entries in ccHotKeys (resigned members) do not count as registered; (3) SPO registration only accepts KeyHashObj credentials, rejecting ScriptHashObj even if the hash matches; (4) DRep registration checks domain membership of the dreps map.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 8. 09983c54

**Era:** shelley

**Spec says:** The spec describes a hot/cold key delegation scheme where: (1) a pool is registered with cold key vk_pool, (2) sk_pool signs an operational certificate C delegating to hot key vk_hot, (3) blocks signed with sk_hot are valid if C is in the header, (4) key rotation is possible by issuing a new certificate C' to a new hot key.

**Haskell does:** The Haskell test code only creates a cold key pair (alicePoolColdKeys) from a deterministic seed (RawSeed 0 0 0 0 1) using mkKeyPair. No implementation of operational certificate creation, block header validation with opcert inclusion, or key rotation logic was provided.

**Delta:** No implementing code was found for the full hot/cold key lifecycle (opcert creation, block header validation requiring opcert, key rotation with counter monotonicity). Only the cold key pair generation helper exists in the test suite.

**Implications:** The Python implementation must implement the full hot/cold key delegation chain: (1) deterministic key pair generation compatible with Haskell's mkKeyPair/RawSeed, (2) operational certificate structure and signing, (3) block header validation that checks both the opcert and the hot key block signature, (4) key rotation with monotonically increasing counters. Without the Haskell implementation code, we must rely on the spec and the Shelley formal spec (especially the OCert data type with its kes_

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 9. 0a3df59a

**Era:** shelley

**Spec says:** An operational key certificate specifies a transfer of stake rights from a cold stake pool verification key vk_pool to a hot verification key vk_hot. The certificate is included in the message (e.g., block header), and the message itself is signed with the corresponding hot signing key sk_hot.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** No implementation exists to compare against. The spec defines the structure and usage of operational key certificates (OpCert) linking cold pool keys to hot keys, with the hot key used to sign messages (block headers).

**Implications:** The Python implementation must ensure: (1) the OpCert data structure contains both vk_pool and vk_hot, (2) the certificate is embedded in block headers, (3) block header signatures are verified against vk_hot (not vk_pool), and (4) the chain of trust from vk_pool -> OpCert -> vk_hot -> signature is correctly validated.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 10. 10b5da6b

**Era:** shelley

**Spec says:** If a stake pool's reward address (A_{s,reward}) is unregistered, the pool operator cannot receive rewards. Any rewards due to the operator are sent back to the reserves. However, stake pool members (delegators) still receive their usual rewards.

**Haskell does:** No implementing Haskell code was provided for analysis. The logic is likely embedded in the reward calculation/distribution functions (e.g., in Shelley.Spec.Ledger.Rewards or similar modules) but was not surfaced for this review.

**Delta:** Cannot confirm whether the Haskell implementation correctly handles the unregistered reward address case — specifically whether operator rewards are redirected to reserves and delegator rewards remain unaffected. No code was available to verify.

**Implications:** The Python implementation must explicitly check the registration status of the pool's reward address during reward distribution. If unregistered: (1) operator rewards (leader rewards) must be computed but redirected to reserves, (2) delegator (member) rewards must be distributed normally, (3) the total reward pot accounting must balance (delegator rewards + reserves increment = total pool reward).

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 11. 16548b5b

**Era:** conway

**Spec says:** refScriptsSize computes the total size of all reference scripts by collecting refScripts tx utxo (which may include duplicates), mapping scriptSize over each, and summing the results. The result is a natural number representing total byte size.

**Haskell does:** getReferenceScripts builds a Map (via Map.fromList) from a non-distinct list of reference scripts. Map.fromList deduplicates by key, so if multiple UTxO inputs reference the same script (by script hash), only one copy is retained. The total size computation downstream would therefore count each distinct script only once, whereas the spec's refScripts may include duplicates depending on how it is d

**Delta:** The Haskell implementation deduplicates reference scripts by converting to a Map (Map.fromList keeps the last value for duplicate keys), while the spec sums over the full list returned by refScripts. If refScripts in the spec can return duplicate scripts (e.g., when two inputs reference the same script), the spec would sum their sizes multiple times, but the Haskell code would count each script only once. Alternatively, if refScripts in the spec is also defined to deduplicate, there is no gap — 

**Implications:** For our Python implementation, we need to determine whether refScripts is meant to return a set (deduplicated) or a list (with possible duplicates). If we follow the Haskell implementation, we should deduplicate reference scripts by script hash before computing the total size. If we follow the spec literally (sum over all reference scripts), duplicates would be counted multiple times, leading to a larger refScriptsSize. This could affect transaction validation if refScriptsSize is compared again

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 12. 18cc2f3d

**Era:** shelley

**Spec says:** minfee pp tx = (a pp) · txSize tx + (b pp) — the minimum fee is a simple linear function of transaction size with two protocol parameters: a per-byte fee coefficient and a fixed constant.

**Haskell does:** The Haskell implementation adds two extra terms beyond the spec's linear formula: (1) txscriptfee (pp.prices) (totExUnits tx) — a fee for script execution units based on memory and step prices, and (2) scriptsCost pp (refScriptsSize utxo tx) — a cost for reference scripts based on their total size. The function also takes a UTxO parameter not present in the spec signature.

**Delta:** The spec defines minfee as a two-term linear function (a*txSize + b), but the Haskell implementation (post-Alonzo) adds script execution fee and reference script cost terms. The function signature also gains a 'utxo' parameter. This reflects the evolution from Shelley-era spec to Alonzo/Babbage eras where Plutus scripts introduce additional fee components.

**Implications:** The Python implementation must include all four fee components for Alonzo+ eras: (1) per-byte fee × tx size, (2) fixed fee, (3) script execution unit fee (prices · exunits), and (4) reference script size cost. The UTxO must be passed to compute reference script sizes. For pre-Alonzo eras, only the original two-term formula applies.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 13. 1984cfdc

**Era:** multi-era

**Spec says:** The inbound protocol governor always starts/restarts all mini-protocols using the StartOnDemand strategy. When the multiplexer detects ingress traffic on responder protocols, a PromotedToWarm^Duplex_Remote transition is triggered via promotedToWarmRemote. This describes a multi-step process: StartOnDemand configuration, traffic detection by the multiplexer, and then the state transition call.

**Haskell does:** The Haskell implementation of promotedToWarmRemote is a simple composition: icmPromotedToWarmRemote . withResponderMode . getConnectionManager. It delegates to the connection manager's internal implementation. The StartOnDemand strategy configuration and the multiplexer traffic detection logic are not visible in this code - they reside elsewhere (likely in the multiplexer and inbound governor setu

**Delta:** The implementing code shown is only the thin delegation layer for promotedToWarmRemote. The StartOnDemand strategy setup and the multiplexer ingress traffic detection that triggers this call are implemented in separate modules not shown here. A Python implementation must ensure all three components are implemented: (1) StartOnDemand strategy for mini-protocol lifecycle, (2) multiplexer ingress traffic detection, and (3) the promotedToWarmRemote state transition itself.

**Implications:** For the Python implementation, we need to ensure that: (1) the promotedToWarmRemote function correctly accesses the connection manager in responder mode (withResponderMode is a guard/accessor that ensures the connection supports responder functionality), (2) the multiplexer layer is wired to detect ingress traffic and trigger this transition, and (3) mini-protocols are configured with StartOnDemand rather than being eagerly started. Missing any of these pieces would break the cold-to-warm promot

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 14. 19cdb2b8

**Era:** conway

**Spec says:** CHAIN is the top-level transition that applies NEWEPOCH when crossing an epoch boundary, and LEDGERS on the list of transactions in the block body.

**Haskell does:** The provided code implements only the NEWEPOCH transition (newEpochTransition), not the full CHAIN rule. It handles epoch boundary crossing (eNo /= succ eL check), reward pulsing completion, EPOCH sub-transition, pool distribution updates, and DRep pulsingState advancement when NOT crossing an epoch boundary. The CHAIN rule itself (which orchestrates NEWEPOCH + LEDGERS) is not shown.

**Delta:** The code shown is the NEWEPOCH transition, which is a sub-component of CHAIN. The full CHAIN rule that sequences NEWEPOCH then LEDGERS on the block's transaction list is not provided. Additionally, when not crossing an epoch boundary, the code pulses DRep state and predicts future protocol parameters - behaviors that are part of the Conway-specific NEWEPOCH but not explicitly described in the high-level CHAIN spec text.

**Implications:** Python implementation must: (1) implement CHAIN as the top-level orchestrator that calls NEWEPOCH then LEDGERS; (2) in NEWEPOCH, when NOT at epoch boundary, pulse DRep state and predict future PParams; (3) when AT epoch boundary, complete reward pulsing if in progress, call EPOCH sub-transition, update pool distribution from stake mark snapshot, reset block counts, and clear reward update state.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 15. 202d64a8

**Era:** shelley

**Spec says:** The UTxO-inductive rule defines 11 preconditions for transaction validation in the Shelley era, plus state transition logic for utxo, deposits, fees, and protocol parameter updates.

**Haskell does:** No implementing Haskell code was provided for analysis.

**Delta:** Cannot verify implementation correctness without source code. The rule is complex with 11 preconditions and 4 state updates, so divergences in any of these are plausible.

**Implications:** Python implementation must faithfully implement all 11 preconditions and the exact state transition. Each precondition maps to a specific validation failure. The consumed/produced balance equation and deposit change calculation are particularly error-prone.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 16. 29e9438b

**Era:** conway

**Spec says:** txinsVKey filters a set of TxIn by intersecting it with the domain of the UTxO range-restricted to entries where the address (proj₁ of TxOut) satisfies isVKeyAddr. Formally: txinsVKey txins utxo = txins ∩ dom (utxo ∣^' (isVKeyAddr ∘ proj₁))

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** Implementation is missing entirely. Cannot verify correctness of the filtering logic, the range-restriction operation, or the isVKeyAddr predicate integration.

**Implications:** The Python implementation must be written from scratch based on the spec. Key concerns: (1) correctly implementing range-restriction (∣^') on UTxO by predicate on address, (2) correctly identifying VKey addresses vs script addresses, (3) correctly intersecting the filtered domain with the input txins set. Without a reference implementation, we must rely heavily on spec-based tests.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 17. 2c1377df

**Era:** conway

**Spec says:** addAction unconditionally inserts a new governance action into the GovState using insertGovAction, which maintains priority ordering. The function always succeeds - it constructs a GovStatePair via mkGovStatePair and inserts it.

**Haskell does:** runProposalsAddAction uses withGovActionParent to validate the parent lineage before inserting. It returns Maybe (Proposals era), returning Nothing when the parent reference is invalid (i.e., the parent is neither the current root nor a known node in the governance graph). It also maintains a tree/graph structure with parent-child edges (PEdges), root children tracking, and an ordered map (OMap) -

**Delta:** 1) The Haskell implementation can FAIL (return Nothing) when the governance action's parent reference is invalid, while the spec's addAction always succeeds unconditionally. 2) The Haskell implementation maintains a rich graph structure (PEdges with parent/children, roots with prRootL/prChildrenL, pGraphNodesL) that is not described in the spec's simple insertGovAction. 3) The Haskell implementation distinguishes between actions whose parent is the current root vs. actions whose parent is an exi

**Implications:** Python implementation must: 1) Handle the case where addAction can fail due to invalid parent references - this is a validation step not visible in the spec's addAction but enforced in Haskell. 2) Maintain a governance action graph/tree structure (not just a priority-ordered list) with parent-child relationships. 3) Implement the three-way branching: parent-is-root (insert as root child), parent-is-known-node (insert as that node's child), or parent-is-unknown (reject/fail). A naive implementati

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 18. 38a67f96

**Era:** shelley

**Spec says:** consumed(pp, utxo, txb) = produced(pp, poolParams, txb) where consumed = sum of input UTxOs + refunds + withdrawals, and produced = sum of output UTxOs + fees + deposits + donations. When equality holds, value is only moved between outputs, reward accounts, fee pot, and deposit pot.

**Haskell does:** The `produced` function includes txdonation (inject (txb .txdonation)) which is a Conway-era addition not mentioned in the original spec text. The test (`preserveBalance`) checks the property differently from the spec's consumed/produced functions: it computes created = sumCoinUTxO(u') + fee + totalDeposits and consumed = sumCoinUTxO(u) + totalRefunds + withdrawals, comparing post-state UTxO again

**Delta:** 1) The Haskell `produced` includes `txdonation` which is a Conway-era extension beyond the basic spec rule. 2) The test formulation uses a different but equivalent algebraic rearrangement: it compares (UTxO_after + fee + newDeposits) vs (UTxO_before + refunds + withdrawals) rather than the spec's consumed vs produced functions directly. 3) The test explicitly exempts transactions with failed scripts from the balance check.

**Implications:** Python implementation must: (1) include txdonation in the produced calculation for Conway era, (2) handle failed-script transactions separately (they don't preserve balance in the same way since collateral is consumed), (3) ensure the consumed/produced functions are algebraically consistent with the UTxO-diff formulation used in the test.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 19. 38c8bcc4

**Era:** shelley

**Spec says:** consumed pp utxo tx = ubalance(txins tx ◁ utxo) + wbalance(txwdrls tx) + keyRefunds pp tx. The function takes three arguments: PParams, UTxO, and TxBody. It sums: (1) the balance of inputs restricted from UTxO, (2) withdrawal balances, and (3) key deposit refunds (keyRefunds pp tx, which only depends on pp and tx).

**Haskell does:** consumed pp st txb = balance(st.utxo | txb.txins) + txb.mint + inject(depositRefunds pp st txb) + inject(getCoin(txb.txwdrls)). The function takes pp, st (full state, not just UTxO), and txb. It includes an additional term 'txb.mint' (minted value) not present in the spec rule. Also, depositRefunds takes the full state 'st' as an argument (not just pp and tx), suggesting it may consult additional 

**Delta:** Two key divergences: (1) The Haskell implementation adds 'txb.mint' (the value minted by the transaction) to the consumed calculation, which is entirely absent from the spec rule. (2) depositRefunds takes the full ledger state 'st' rather than just PParams and TxBody, indicating a richer refund calculation that may depend on current delegation state. The spec's keyRefunds only depends on pp and tx. This likely reflects a later era (e.g., Babbage/Conway) where the consumed function was extended t

**Implications:** For Python implementation: (1) If targeting a post-Shelley era, the consumed function MUST include the minted value (txb.mint) as a consumed term — omitting it will cause transaction validation failures for any tx that mints or burns tokens. (2) The deposit refund calculation may need access to the full ledger state (e.g., registered stake credentials and their deposits), not just protocol parameters and the transaction body. (3) The UTxO is accessed via a state object (st.utxo) rather than pass

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 20. 3e82905d

**Era:** conway

**Spec says:** POOL transition handles registering and retiring stake pools with basic validation (network ID, pool cost, metadata hash size).

**Haskell does:** The implementation adds several hardfork-gated checks beyond the basic spec: (1) Alonzo hardfork gates network ID validation via hardforkAlonzoValidatePoolAccountAddressNetID, (2) SoftForks.restrictPoolMetadataHash gates metadata hash size check, (3) Conway hardfork gates VRF key uniqueness via hardforkConwayDisallowDuplicatedVRFKeys with complex logic for new registration vs re-registration (chec

**Delta:** VRF key hash uniqueness enforcement (Conway-era), protocol-version-gated validation checks, and future stake pool parameter handling during re-registration are implementation additions beyond the simple spec description. The re-registration path has complex VRF key hash map maintenance involving psFutureStakePoolParams lookups.

**Implications:** Python implementation must: (1) gate network ID check on protocol version (Alonzo+), (2) gate metadata hash size check on protocol version, (3) gate VRF key uniqueness on Conway protocol version, (4) handle both new registration and re-registration paths differently for VRF keys, (5) maintain psVRFKeyHashes map with proper reference counting (knownNonZeroBounded), (6) clean up future VRF key hashes from psFutureStakePoolParams during re-registration.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 21. 4014aa33

**Era:** shelley

**Spec says:** The randomness factor r_e is defined as r_e = N / (σ_a · max(1, N̄)), where N is the number of slots in which the pool was elected as leader, σ_a is the relative active stake of the pool, and N̄ is the total number of blocks that were added to the chain during the epoch.

**Haskell does:** No implementing code was found for the direct r_e formula. The Haskell test (alicePerfEx8) computes pool performance via the 'likelihood' function which uses leader probability, active slot coefficient, relative stake, and the number of blocks produced. The likelihood function is a more general statistical computation that encompasses the r_e calculation but uses a different formulation (log-likel

**Delta:** The spec presents r_e as a simple ratio N / (σ_a · max(1, N̄)), but the Haskell implementation uses a likelihood-based approach that computes the probability of observing N blocks given the expected number of blocks (derived from leader probability, relative stake, and epoch size). The likelihood function is StakePoolPerformance = Likelihood [LogWeight], not a direct implementation of the r_e formula. The r_e formula may be a simplified/conceptual description while the actual implementation uses

**Implications:** For the Python implementation, we need to decide whether to implement the simple r_e formula from the spec or the likelihood-based approach from the Haskell code. If we implement the simple formula, our results will diverge from the Haskell reference implementation. The likelihood approach involves computing log-likelihoods for each slot and aggregating them, which is significantly more complex than the ratio formula.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 22. 43703206

**Era:** conway

**Spec says:** The ledger is modeled as a state machine s →[X]{b} s', where a state s transitions to s' given a signal (block) b under transition rule X. This is a general, abstract model.

**Haskell does:** The ledger transition implementation (1) passes the ORIGINAL certState (not the updated certState') to the UTXOW environment, meaning UTXOW does not see delegation changes from the same transaction, and (2) conditionally skips the DELEGS sub-rule entirely when IsValid=False, and (3) drains withdrawal accounts before passing them to DELEGS rather than having DELEGS handle the drainage itself.

**Delta:** Three implementation details diverge from or are not captured by the abstract spec description: (a) The ordering — UTXOW receives pre-DELEGS certState in its environment, not the post-transition certState'. This means script validation cannot depend on delegation changes from the same tx. (b) The conditional DELEGS skip for IsValid=False is an implementation-level optimization for Alonzo+ eras not present in the abstract model. (c) The drainAccounts pre-processing of withdrawals before DELEGS is

**Implications:** The Python implementation must (1) pass the original certState (not certState') to the UTXOW sub-rule environment, (2) conditionally skip DELEGS processing when the transaction's IsValid flag is False, and (3) apply drainAccounts to the reward accounts map before invoking the DELEGS equivalent. Getting any of these wrong would cause state divergence from the Haskell reference implementation.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 23. 44cff96a

**Era:** conway

**Spec says:** SNAP computes new stake distribution snapshots at the epoch boundary. The new mark snapshot is computed from the current UTxO, DState, and PState via stakeDistr.

**Haskell does:** The Haskell implementation uses `instantStake` (via `instantStakeG` lens on the LedgerState) rather than directly calling `stakeDistr utxo dstate pstate`. It converts this via `snapShotFromInstantStake` which uses an incremental/cached stake distribution. The comment in the code explicitly notes 'per the spec: stakeSnap = stakeDistr @era utxo dstate pstate' acknowledging the divergence is intentio

**Delta:** The spec defines snapshot computation as a pure function `stakeDistr(utxo, dstate, pstate)` but the implementation uses an incremental/cached instant stake representation (`instantStakeG`) and converts it via `snapShotFromInstantStake`. Also, `ssStakeMarkPoolDistr` is an extra field not in the spec, computed eagerly for performance.

**Implications:** Python implementation should follow the spec's `stakeDistr` approach directly (computing from UTxO, DState, PState) since we don't need the performance optimization of incremental stake. The `ssStakeMarkPoolDistr` field can be omitted or computed lazily. The rotation logic (mark->set->go) is faithfully implemented and should be replicated exactly.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 24. 4af147df

**Era:** conway

**Spec says:** LEDGER includes the UTXOW, GOV, and CERTS sub-rules as its components for processing a single transaction.

**Haskell does:** The Haskell implementation invokes DELEGS (not CERTS) and UTXOW, but does not explicitly invoke a GOV sub-rule. The DELEGS rule likely subsumes CERTS functionality, and GOV may be handled within UTXOW or DELEGS indirectly. Additionally, the code conditionally executes the DELEGS/CERTS path only when the transaction is valid (IsValid True), skipping certificate processing for invalid transactions. 

**Delta:** 1) The spec says CERTS and GOV, but the code invokes DELEGS (which may wrap CERTS). GOV is not explicitly invoked as a separate sub-rule. 2) Certificate/delegation processing is conditional on transaction validity (IsValid True), which is not explicitly stated in the spec description. 3) The order is DELEGS then UTXOW, meaning certState' is computed before utxoSt', but utxoSt' uses the original certState (not certState'). This ordering and data flow matters for correctness. 4) Withdrawal drainin

**Implications:** Python implementation must: (1) use DELEGS (or equivalent combined delegation rule) rather than separate CERTS and GOV invocations, matching the actual Haskell structure; (2) conditionally skip certificate processing for invalid (phase-2 failure) transactions; (3) pass the original certState to UTXOW, not the updated certState'; (4) implement withdrawal draining and incomplete withdrawal validation before delegation processing; (5) correctly handle the epoch number resolution from slot when mbCu

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 25. 4d9b4359

**Era:** conway

**Spec says:** GOV is a transition rule that handles voting and submitting governance proposals, as defined in the Conway-era governance section.

**Haskell does:** No implementing Haskell code was found for analysis.

**Delta:** Cannot verify implementation fidelity — no Haskell source was provided for the GOV transition rule.

**Implications:** The Python implementation must be built directly from the spec. Without a reference Haskell implementation to compare against, we need thorough spec-driven tests covering voting submission, proposal submission, and their interaction with the broader Conway governance framework.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 26. 5504d241

**Era:** multi-era

**Spec says:** ConnectionState has 10 constructors: ReservedOutboundState, UnnegotiatedState Provenance, OutboundStateᵗ DataFlow, OutboundState DataFlow, InboundIdleStateᵗ DataFlow, InboundState DataFlow, DuplexState, OutboundIdleStateᵗ, TerminatingState, TerminatedState. OutboundState variants carry a DataFlow parameter. InboundIdleState carries a timeout annotation (τ). OutboundIdleState has no DataFlow parame

**Haskell does:** AbstractState has 12 constructors including several divergences: (1) UnknownConnectionSt is added (not in spec). (2) OutboundStateᵗ DataFlow and OutboundState DataFlow are split into OutboundUniSt (no parameters) and OutboundDupSt TimeoutExpired (encodes DataFlow and timeout into separate constructors). (3) OutboundIdleSt carries a DataFlow parameter, unlike the spec's OutboundIdleStateᵗ which has

**Delta:** Multiple structural differences: (a) Spec's two OutboundState variants (with/without τ) parameterized by DataFlow become OutboundUniSt (always no-timeout unidirectional) and OutboundDupSt TimeoutExpired (duplex with explicit timeout flag). (b) OutboundIdleSt gains a DataFlow parameter not in spec. (c) UnknownConnectionSt and WaitRemoteIdleSt are extra states in implementation. (d) InboundIdleSt loses its τ annotation — timeout handling is implicit.

**Implications:** Python implementation must decide whether to follow the spec's parameterization (DataFlow on OutboundState variants, no DataFlow on OutboundIdleState) or the Haskell implementation's refactored constructors. The extra states (UnknownConnectionSt, WaitRemoteIdleSt) need to be accounted for in state machine transitions. The OutboundUniSt/OutboundDupSt split means DataFlow is baked into constructor choice rather than being a parameter — this affects pattern matching and state transition logic.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 27. 5a197260

**Era:** conway

**Spec says:** UTXOW is a transition rule that checks correct witnessing with appropriate signatures, datums, and scripts, and includes the UTXO transition rule as a sub-rule.

**Haskell does:** No implementing code was provided for analysis. However, the Haskell test suite includes a golden test (goldenDuplicateNativeScriptsDisallowed) that verifies CBOR decoding of TxWits rejects duplicate native scripts, which is part of the witnessing infrastructure.

**Delta:** No implementation code available to compare against spec. The existing Haskell test covers a CBOR-level constraint (no duplicate native scripts in witness set) that is an implicit requirement of the spec's 'appropriate scripts' witnessing check but is enforced at the deserialization layer rather than the transition rule itself.

**Implications:** Python implementation must: (1) enforce no-duplicate-native-scripts at the CBOR deserialization layer for TxWits, raising appropriate errors; (2) implement the full UTXOW transition rule checking VKey signatures cover all required signers, all required datums are present, all required scripts are present, and the UTXO sub-rule passes. Without reference Haskell implementation code, we must rely on the spec and test vectors to ensure correctness.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 28. 5da6bcc5

**Era:** shelley

**Spec says:** The second nibble (bits 0-3) of the header byte encodes the network identifier. Testnets = 0000 (0x0), Mainnet = 0001 (0x1), and future networks = 0010-0xF are reserved. Bootstrap addresses are excluded from this scheme.

**Haskell does:** The function headerNetworkId only checks bit 0 of the header. If bit 0 is set, it returns Mainnet; otherwise it returns Testnet. This means: (1) It collapses the entire 4-bit network nibble into a single-bit check. (2) Any value with bit 0 set (0x1, 0x3, 0x5, 0x7, 0x9, 0xB, 0xD, 0xF) is treated as Mainnet. (3) Any value with bit 0 unset (0x0, 0x2, 0x4, 0x6, 0x8, 0xA, 0xC, 0xE) is treated as Testne

**Delta:** The spec defines a 4-bit network discriminator with three categories (testnet=0, mainnet=1, future=2-15), but the Haskell implementation reduces this to a 1-bit check (bit 0 only), collapsing future network values into either Mainnet or Testnet based solely on the LSB. Future network nibble values 0x2-0xF are not rejected or handled separately.

**Implications:** For our Python implementation, we need to decide whether to (a) faithfully implement the spec's 3-category scheme (testnet=0, mainnet=1, future=2-15 as error/reserved), or (b) match the Haskell behavior of a simple bit-0 check. For conformance testing against the Cardano node, we should match the Haskell behavior. However, we should be aware that network nibble values >= 2 are technically 'future networks' per spec. We should also ensure bootstrap (Byron) addresses bypass this network nibble log

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 29. 62b945be

**Era:** shelley

**Spec says:** Pool retirement certificate validation requires a witness for the pool key (sk_pool) only; it does not need to be signed by any of the pool owners.

**Haskell does:** No implementing Haskell code was found for this rule. The witness-checking logic for pool retirement certificates could not be located for comparison.

**Delta:** Cannot confirm whether the Haskell implementation correctly restricts the required witness set to only the pool cold key for retirement certificates. There may be additional checks or the logic may be embedded in a generic certificate witness function that was not provided.

**Implications:** The Python implementation must ensure that the witness requirement computation for pool retirement certificates returns exactly {pool_cold_key_hash} and does NOT include any owner key hashes. This is a key distinction from pool registration certificates which require owner witnesses. Without the Haskell reference code, we must rely purely on the spec and validate thoroughly with tests.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 30. 698d245d

**Era:** shelley

**Spec says:** Each operational key certificate contains an additional integer field (counter). Certificates with a larger counter value take precedence, allowing invalidation of compromised hot keys.

**Haskell does:** The Haskell test helper setOCertCounter uses Map.insert to directly set the counter for a key hash in the chain state's chainOCertIssue map. No implementing validation code was provided to verify the precedence/rejection logic.

**Delta:** No implementing Haskell code was provided for the actual validation rule that enforces higher-counter-takes-precedence semantics (e.g., rejecting certificates with counter <= current). Only the test helper that sets counters in chain state was found. The Python implementation must ensure it implements both the state tracking (map of key hash to counter) AND the validation rule (reject certificates with counter not strictly greater than current).

**Implications:** The Python implementation must: (1) maintain a mapping from pool cold key hashes to their current OCert counter values, (2) when processing a new OCert, compare its counter against the stored value and only accept if strictly greater (or if no prior entry exists), (3) reject certificates with equal or lower counters. Without the Haskell validation code as reference, the Python implementation should be carefully tested against both the spec rule and edge cases (equal counters, lower counters, fir

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 31. 6b2cc242

**Era:** conway

**Spec says:** RATIFY is a transition rule that decides whether a pending governance action has reached the voting thresholds it needs to be ratified. It processes pending governance actions and determines if they meet the required thresholds defined in the ratification section.

**Haskell does:** No implementing Haskell code was provided for analysis.

**Delta:** Cannot verify implementation correctness without the Haskell source. The RATIFY rule likely involves checking DRep, SPO, and Constitutional Committee voting thresholds against governance action type-specific requirements.

**Implications:** The Python implementation must faithfully implement the RATIFY transition rule: iterating over pending governance actions, computing acceptance by each voting body (CC, DRep, SPO) against the required thresholds for each action type, and producing ratified vs. remaining actions. Without reference Haskell code, we must rely solely on the spec for correctness.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 32. 6f82b87e

**Era:** shelley

**Spec says:** The retirement certificate requires a witness for the pool key sk_pool. The spec also implicitly requires the retirement epoch to be bounded (this is enforced by protocol parameter eMax in the formal ledger rules, though not explicitly stated in this excerpt). After the retirement epoch, delegated stake is disregarded.

**Haskell does:** The Haskell pattern `RetirePoolTxCert` captures KeyHash StakePool and EpochNo. The Haskell test `poolRetirement` explicitly validates that the retirement epoch satisfies: currentEpoch < retirementEpoch <= currentEpoch + eMax (via ppEMaxL protocol parameter). This eMax bound is a critical validation rule enforced in the POOL transition but only implied in this spec excerpt.

**Delta:** The spec excerpt describes the certificate structure and witness requirements but does not explicitly mention the eMax bound on the retirement epoch. The Haskell implementation and tests enforce that the retirement epoch must be at most currentEpoch + eMax (the protocol parameter). This bound is part of the formal POOL STS rules but is absent from this particular spec text.

**Implications:** The Python implementation MUST enforce the eMax bound on retirement epoch (currentEpoch < retirementEpoch <= currentEpoch + eMax) during transaction validation, even though this spec excerpt doesn't mention it. Failing to enforce this would allow unbounded retirement epochs, which diverges from the Haskell ledger behavior. The witness check must verify only the pool key signature, not owner signatures.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 33. 7098fbe5

**Era:** multi-era

**Spec says:** After a connection is closed, it is kept in TerminatingState^τ for the duration of the wait time timeout. When the timeout expires, the connection entry is removed from the connection manager's state (the connection is forgotten).

**Haskell does:** No implementing code was found. The Haskell test `verifyTimeouts` traces state transitions and tracks when a connection enters TerminatingSt, recording the timestamp, but the test structure implies it verifies that the time spent in TerminatingSt does not exceed the configured wait time timeout before the connection is removed.

**Delta:** No implementation code is available to verify correctness against the spec. The test code shows TerminatingSt is one of the timed states (alongside InboundIdleSt, OutboundDupSt Ticking, OutboundIdleSt) whose duration is checked against configured timeouts, but the removal logic itself is not visible.

**Implications:** The Python implementation must: (1) keep a connection in TerminatingState for exactly the configured wait time timeout duration, (2) remove the connection entry from state after that timeout expires, (3) not allow the connection to linger beyond the timeout. Tests must verify both the timeout duration constraint and the actual removal of the connection entry.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 34. 71e736c5

**Era:** conway

**Spec says:** pparamThreshold maps each PParamGroup to a pair (Maybe ℚ × Maybe ℚ) representing (DRep threshold, SPO threshold). NetworkGroup=(P5a, ─), EconomicGroup=(P5b, ─), TechnicalGroup=(P5c, ─), GovernanceGroup=(P5d, ─), SecurityGroup=(─, Q5). The function returns a pair where either component can be Nothing (─), and SecurityGroup is the only group with an SPO threshold.

**Haskell does:** pparamsUpdateThreshold does NOT return a (Maybe ℚ, Maybe ℚ) pair per group. Instead, it takes a PPU (protocol parameter update), finds all modified parameter groups via modifiedPPGroups, maps each group to a single DRep voting threshold via a lens (dvtPPNetworkGroupL, dvtPPGovGroupL, dvtPPTechnicalGroupL, dvtPPEconomicGroupL), and then takes the maximum. SecurityGroup is completely absent from the

**Delta:** 1) The spec defines pparamThreshold as returning a pair (DRep, SPO) for each group, but the Haskell implementation only computes a single DRep threshold (no SPO threshold logic). 2) SecurityGroup is missing entirely from the Haskell thresholdLens — the case expression has no branch for it. 3) The Haskell code computes a single maximum across all modified groups rather than returning per-group pairs. The SPO threshold (Q5 for SecurityGroup) must be handled elsewhere in the Haskell codebase, meani

**Implications:** The Python implementation must handle both DRep AND SPO thresholds for protocol parameter updates. The spec clearly defines SecurityGroup → (─, Q5) meaning SPO votes are needed for security parameters. The Python pparamThreshold function should return the full (Maybe Rational, Maybe Rational) pair as specified. When computing the effective threshold for a PPU, the Python code needs to: (1) compute max DRep threshold across all non-Security groups the modified params belong to, AND (2) check if a

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 35. 7444be03

**Era:** conway

**Spec says:** CERTS-PoV theorem states that for any valid CERTS transition from s₁ to sₙ under environment Γ, getCoin(s₁) = getCoin(sₙ) + getCoin(wdrlsOf(Γ)). This is a universal conservation law: the coin difference between initial and final certificate states is exactly the withdrawals amount. This holds for any list of certificates l.

**Haskell does:** The conwayCertsTransition implementation processes certificates recursively (right-to-left via gamma :|> txCert pattern). On the Empty case (base case), it either just returns certState (post-hardfork) or validates withdrawals and drains accounts. The withdrawal draining (drainAccounts) happens only at the Empty/base case, not distributed across certificate processing. Additionally, post-hardfork 

**Delta:** 1) The PoV property as stated in the spec (getCoin s₁ = getCoin sₙ + getCoin(wdrlsOf Γ)) applies universally, but in the Haskell implementation there is a protocol-version-dependent hardfork flag that moves withdrawal processing out of CERTS to LEDGER. Post-hardfork, CERTS returns certState unchanged for the Empty case, so getCoin(s₁) = getCoin(sₙ) and the withdrawal component is zero from CERTS's perspective. 2) The spec treats wdrlsOf as coming from the CertEnv, but the Haskell code extracts w

**Implications:** Python implementation must: (1) account for the hardfork boundary where withdrawal processing moves from CERTS to LEDGER, (2) ensure that the PoV invariant is tested both pre- and post-hardfork, (3) correctly model where withdrawals are sourced from (tx body vs. environment field), and (4) verify that individual CERT transitions (DELEG, POOL, GOVCERT) preserve coin values independently (since only the base case touches withdrawals).

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 36. 76961c8a

**Era:** multi-era

**Spec says:** The multiplexer MUST use a fair scheduling policy (round-robin) for mini-protocols: each gets a turn in order, skipped if no data, at most one segment per turn, only rescheduled immediately if no other protocol is ready.

**Haskell does:** No implementing Haskell code was provided for the multiplexer scheduler itself. The test (prop_mux_starvation) validates the fairness property by setting up two mini-protocols with uneven payload sizes (both > 2*SDU size of 1280 bytes) and checking that headers from both protocols are interleaved in the trace, confirming neither protocol starves the other.

**Delta:** No implementation code available to compare against spec. The Haskell test uses specific infrastructure (TBQueue-based bearers, MiniProtocolInfo, TraceRecvHeaderEnd tracing) to validate fairness. A Python implementation must ensure the same round-robin fairness guarantees are met.

**Implications:** The Python multiplexer implementation must implement round-robin scheduling with the 4 specified properties. Tests must verify interleaving of segments from multiple mini-protocols, especially when payloads are uneven in size, to ensure no starvation occurs.

**Our status:** repaired in M7.7.2 (VNODE-446). The scheduler is in `network-mux/src/Network/Mux/Egress.hs` (ouroboros-network f4bf3dd0): `processSingleWanton` (:288-325) takes at most `sduSize` bytes of a protocol's Wanton per turn and puts the demand back at the end of the queue while bytes remain, and `muxChannel` (`Mux.hs`:868-890) queues a demand only when the Wanton was empty. `vibe.core.multiplexer.egress` ports both. `test_egress.py` transcribes `prop_mux_starvation` (`network-mux/test/Test/Mux.hs`:1102-1250) at an SDU size of 1,280 and checks the exact SDU order.

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 37. 79d94004

**Era:** shelley

**Spec says:** consumed(pp, utxo, txBody) = ubalance(txins(tx) ◁ utxo) + wbalance(txwdrls(tx)) + keyRefunds(pp, tx). The function takes PParams, UTxO, and TxBody as arguments. The result type is Coin. There are exactly three summands: (1) balance of restricted UTxO, (2) withdrawal balance, and (3) key refunds.

**Haskell does:** consumed(pp, st, txb) = balance(st.utxo | txb.txins) + txb.mint + inject(depositRefunds(pp, st, txb)) + inject(getCoin(txb.txwdrls)). The function takes a full state `st` (not just UTxO), uses multi-asset `balance` (not coin-only `ubalance`), includes a `txb.mint` term for minted tokens, uses `depositRefunds` (which may differ from `keyRefunds`), and has four summands instead of three. The result 

**Delta:** Three key divergences: (1) The Haskell code adds `txb.mint` (minted/burned tokens) as a fourth summand, which is absent from the spec rule. This reflects the Mary/Alonzo-era extension for multi-asset support. (2) The result type is multi-asset Value rather than Coin, and `balance` replaces `ubalance`. (3) The second argument is the full ledger state `st` rather than just the UTxO; `depositRefunds` takes the state (which may include DState information for computing refunds) rather than just PPara

**Implications:** For our Python implementation: (1) We must include the mint field in the consumed calculation if targeting Mary+ eras. Omitting it would break the preservation-of-value (POV) property for transactions that mint or burn tokens. (2) We should use multi-asset Value arithmetic, not just Coin. (3) We need to pass the full ledger state (or at least the DState) to compute deposit refunds, not just PParams and TxBody. (4) The `depositRefunds` function may need to account for governance-related deposits 

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 38. 7b24711f

**Era:** conway

**Spec says:** UTXOS checks that any relevant scripts needed by the transaction evaluate to true. This is a defined transition rule in the utxo section.

**Haskell does:** No implementing Haskell code was found or provided for analysis.

**Delta:** Cannot verify correctness of implementation against spec because no Haskell code was provided. The rule likely involves: (1) collecting all relevant scripts (spending, minting, rewarding, certifying), (2) evaluating each against its redeemer/datum/context, (3) ensuring all return true, and (4) handling phase-2 failure via collateral. Without code, we cannot confirm these behaviors are correctly implemented.

**Implications:** The Python implementation must ensure: (1) all relevant scripts are identified from the transaction (spending inputs, minting policies, reward withdrawals, certificate scripts), (2) each script is evaluated with the correct arguments, (3) all must pass for the transaction to succeed, (4) phase-2 failure handling (collateral consumption) is correctly implemented. Without a reference implementation to compare against, we must rely heavily on the formal spec and test vectors.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 39. 814eb961

**Era:** conway

**Spec says:** GOVCERT is a transition rule that handles registering and delegating to DReps (Delegated Representatives). It covers DRep registration, DRep deregistration, DRep update, and vote delegation certificates. The rule validates deposits, credential checks, and delegation targets.

**Haskell does:** No implementing Haskell code was provided for analysis.

**Delta:** Cannot verify implementation correctness without code. The GOVCERT rule in the Conway spec typically includes: (1) RegDRep — register a DRep with a deposit, (2) UnRegDRep — deregister a DRep and reclaim deposit, (3) UpdateDRep — update DRep metadata anchor, (4) DelegVote — delegate voting power to a DRep, Always-Abstain, or Always-NoConfidence. Each sub-rule has specific preconditions regarding deposits, credential existence, and state transitions.

**Implications:** Python implementation must faithfully implement all GOVCERT sub-rules with correct precondition checks, deposit handling, credential management, and delegation state updates. Without reference Haskell code, tests must be derived directly from the formal spec.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 40. 8d143428

**Era:** conway

**Spec says:** certRefund is a pure function mapping a single DCert to a set of DepositPurpose values: dereg yields {CredentialDeposit c}, deregdrep yields {DRepDeposit c}, all others yield ∅.

**Haskell does:** The Haskell implementation splits this into two separate functions with stateful fold logic: (1) conwayDRepRefundsTxCerts handles DRep deregistration refunds by tracking same-tx DRep registrations and using a lookupDRepDeposit callback for previously registered DReps, accumulating a total Coin refund rather than returning a set of DepositPurpose. (2) keyTxRefunds handles credential deregistration 

**Delta:** The spec defines certRefund as a simple per-certificate function returning DepositPurpose sets, but the Haskell implementation merges this with deposit lookup and aggregation into stateful folds over entire transaction certificate sequences. The Haskell code also handles the edge case of register-then-deregister within the same transaction (using the registration deposit amount directly), which is not explicitly mentioned in the spec's certRefund but is an implementation concern for correct refu

**Implications:** The Python implementation should implement certRefund as a pure per-certificate function matching the spec (returning sets of DepositPurpose), but must also implement the higher-level refund aggregation logic that folds over certificate lists, handles same-tx register/deregister patterns, and looks up deposit amounts from state. Tests must cover both the pure certRefund function and the stateful aggregation behavior.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 41. 8e29bae6

**Era:** conway

**Spec says:** TxBody contains fields: txouts as Ix ⇀ TxOut (partial map from index to TxOut), txcerts as List DCert, txvote as List GovVote, txprop as List GovProposal, txvldt as Maybe Slot × Maybe Slot, mint as Value, txsize as ℕ, txid as TxId, txup as Maybe Update. No collateral return or total collateral fields are specified.

**Haskell does:** ConwayTxBodyRaw has several structural differences: (1) txouts is StrictSeq (Sized (TxOut era)) — a strict sequence, not a partial map from Ix; (2) txcerts is OSet (TxCert era) — an ordered set, not a List; (3) txvote is VotingProcedures era — a nested map structure, not List GovVote; (4) txprop is OSet (ProposalProcedure era), not List GovProposal; (5) mint is MultiAsset, not full Value (no ADA c

**Delta:** Key structural divergences: (a) outputs represented as sequence vs partial map; (b) certs as ordered set vs list; (c) votes as VotingProcedures map vs list of GovVote; (d) proposals as ordered set vs list; (e) mint is MultiAsset not Value; (f) Haskell adds collateral return/total collateral fields not in spec; (g) txsize and txid are computed rather than stored; (h) txup field from spec is absent in Conway Haskell implementation; (i) StrictMaybe vs Maybe.

**Implications:** Python implementation must decide whether to follow the spec (partial map for outputs, lists for certs/votes/proposals) or the Haskell implementation (sequence for outputs, ordered set for certs/proposals, nested map for votes). For serialization/deserialization compatibility, Haskell's structure must be matched. The mint field should be MultiAsset (no ADA component). Collateral return and total collateral must be included for Conway era even though spec omits them. txsize and txid should be com

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 42. 8e61fd38

**Era:** multi-era

**Spec says:** DemotedToCold^Unidirectional_Remote and DemotedToCold^Duplex_Remote are edge-triggered transitions performed by `demotedToColdRemote`. The connection manager is notified by the inbound protocol governor once all responder mini-protocols become idle. Detection of idleness during the protocol idle timeout is done in a separate subsequent step (Commit^Remote) which is triggered immediately.

**Haskell does:** No implementing code was found for analysis.

**Delta:** Cannot verify whether the implementation correctly implements edge-triggered semantics, proper notification from inbound protocol governor, or immediate triggering of the Commit^Remote step. The function `demotedToColdRemote` was not located in the provided code.

**Implications:** The Python implementation must ensure: (1) DemotedToCold remote transitions are edge-triggered (fire only on state change, not level), (2) the connection manager is notified by the inbound protocol governor (not self-detected), (3) idleness detection and the Commit^Remote transition are separate steps but Commit^Remote fires immediately after, (4) both Unidirectional_Remote and Duplex_Remote variants are handled.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 43. 9032672a

**Era:** shelley

**Spec says:** UTxOEnv is a tuple of four fields: (1) slot : Slot, (2) pp : PParams, (3) poolParams : KeyHash_pool ↦ PoolParam (registered stake pools mapping), and (4) genDelegs : GenesisDelegation (genesis key delegation mapping).

**Haskell does:** The Agda/Haskell implementation defines UTxOEnv with only three fields: slot : Slot, pparams : PParams, and treasury : Coin. It omits poolParams and genDelegs entirely, and adds a treasury field not present in the spec.

**Delta:** Two spec fields (poolParams, genDelegs) are missing from the implementation, and one implementation field (treasury) is absent from the spec. This is a significant structural divergence — the implementation has a fundamentally different environment shape than the spec describes. The field 'pp'/'pparams' naming also differs but is cosmetic.

**Implications:** For a Python implementation: (1) We must decide whether to follow the spec (4 fields) or the Haskell implementation (3 fields). The Conway-era ledger spec may have evolved to remove poolParams/genDelegs and add treasury. (2) Any code that passes UTxOEnv to sub-rules expecting poolParams or genDelegs will fail if we follow the Haskell structure. (3) The treasury field suggests the implementation targets a newer era (Conway) where treasury is threaded through the UTxO rule for donation/treasury in

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 44. 939c8fb4

**Era:** shelley

**Spec says:** After the retirement epoch, any stake delegated to the retired stake pool is disregarded by the PoS protocol and does not participate in leader election (analogous to enterprise address stake exclusion).

**Haskell does:** The Haskell test (poolRetirementProp) only verifies the mechanics of the RetirePool signal processing: that the retirement epoch is well-formed (currentEpoch < e < currentEpoch + maxEpoch), that the pool hash remains in stPools in both source and target states, and that the pool hash appears in the retiring map of the target state. It does NOT test that stake delegated to a retired pool is actuall

**Delta:** The spec requires that post-retirement-epoch stake is disregarded for PoS leader election, but the existing Haskell test only validates the retirement certificate processing (epoch bounds, pool membership, retiring map update). The actual stake exclusion behavior during leader election is not covered by this test. No implementing code was found for the stake-disregard logic itself.

**Implications:** Our Python implementation must ensure two things: (1) RetirePool signal processing correctly validates epoch bounds and updates the retiring map (what the Haskell test covers), and (2) after the retirement epoch, the stake snapshot / leader election logic excludes stake delegated to the retired pool. The second aspect is the core spec requirement and needs dedicated testing beyond what the Haskell test provides.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 45. 96e886e8

**Era:** multi-era

**Spec says:** The node-to-client protocol is composed of three mini-protocols: chain-sync, local-tx-submission, and local-state-query.

**Haskell does:** The NodeToClientProtocols data type includes four mini-protocols: localChainSyncProtocol, localTxSubmissionProtocol, localStateQueryProtocol, and localTxMonitorProtocol.

**Delta:** The Haskell implementation includes an additional mini-protocol (local-tx-monitor) that is not mentioned in the spec. The spec lists only three mini-protocols while the code has four.

**Implications:** Our Python implementation must include all four mini-protocols (including local-tx-monitor) to be compatible with actual Cardano nodes. The spec appears to be outdated or incomplete — local-tx-monitor was added later to allow monitoring of the local mempool. If we only implement the three protocols from the spec, we will fail to interoperate with nodes that expect or offer the tx-monitor protocol.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 46. 9d0f1550

**Era:** conway

**Spec says:** P/Q5 returns a pair (Maybe ℚ × Maybe ℚ) representing (maxDRepThreshold, maxSPOThreshold) by projecting both proj₁ (DRep) and proj₂ (SPO) from pparamThreshold for each update group, then taking the max of each independently.

**Haskell does:** pparamsUpdateThreshold only computes a single threshold (the DRep voting threshold) by looking up dvtPP*GroupL lenses from DRepVotingThresholds. It does not compute the SPO threshold at all — it returns a single value, not a pair. The test also only checks membership in the set of DRep thresholds.

**Delta:** The spec defines P/Q5 as returning a pair of (Maybe DRepThreshold, Maybe SPOThreshold), but the Haskell implementation only computes the DRep threshold portion. The SPO threshold computation for ChangePParams is either handled elsewhere or is missing. This means the Haskell code implements only proj₁ of the spec's P/Q5.

**Implications:** The Python implementation should implement the full spec: P/Q5 must return a pair of (max_drep_threshold, max_spo_threshold). We need to ensure both DRep and SPO thresholds are computed for ChangePParams governance actions. The SPO threshold lookup will use a different set of thresholds (pool voting thresholds) mapped per parameter group. Do not follow the Haskell simplification of returning only a single value.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 47. a399f4f3

**Era:** shelley

**Spec says:** β = n / max(1, N̄), where n is the number of blocks the pool produced and N̄ is the total number of blocks added to the chain during the epoch. This is derived from β = σ_a · p · r_e where p = n/max(N,1) and r_e = N/(σ_a · max(1, N̄)). The apparent performance is then β/σ (i.e., n / (max(1, N̄) · σ)).

**Haskell does:** The Haskell code computes beta = blocksN / max(1, blocksTotal), which matches the spec's β = n / max(1, N̄). However, it also includes two additional branches not described in the spec formula: (1) if sigma == 0, return 0 (guard against division by zero since apparent performance = β/σ), and (2) if the decentralization parameter d >= 0.8, return 1 (apparent performance is fixed at 1, meaning all p

**Delta:** The Haskell implementation adds two behavioral branches beyond the spec formula: (1) a sigma==0 guard returning 0, which is a reasonable defensive check against division by zero not explicitly in the spec, and (2) a d >= 0.8 threshold that returns apparent performance of 1 regardless of actual block production. The d >= 0.8 behavior is specified elsewhere in the Shelley spec (Section 5.5.3) but is not part of the formula snippet provided. The core β computation itself matches the spec exactly.

**Implications:** Python implementation must: (1) handle sigma==0 by returning 0 to avoid ZeroDivisionError, (2) implement the d >= 0.8 threshold check returning 1.0 for apparent performance, (3) use integer/rational arithmetic for beta = n / max(1, N̄) to maintain precision, and (4) compute apparent performance as beta/sigma when d < 0.8. The comparison d < 0.8 uses unboundRational (converting from BoundedRatio), so Python must correctly compare the decentralization parameter.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 48. a4b3abc2

**Era:** multi-era

**Spec says:** When requestOutboundConnection is called and the connection is in any state not explicitly handled (e.g., UnnegotiatedState Outbound, OutboundState dataFlow, DuplexState), the connection manager signals the caller with a ConnectionExists error.

**Haskell does:** The Haskell implementation defines a comprehensive AbstractState ADT with states: UnknownConnectionSt, ReservedOutboundSt, UnnegotiatedSt Provenance, InboundIdleSt DataFlow, InboundSt DataFlow, OutboundUniSt, OutboundDupSt TimeoutExpired, OutboundIdleSt DataFlow, DuplexSt, WaitRemoteIdleSt, TerminatingSt, TerminatedSt. The requestOutboundConnection function has explicit handling for certain states

**Delta:** The spec uses informal examples ('e.g.') for which states trigger ConnectionExists, while the Haskell code has a precise exhaustive pattern match. The exact set of states that produce ConnectionExists vs. states that are explicitly handled (allowing reconnection or promotion) must be derived from the full requestOutboundConnection implementation, not just the AbstractState type. States like InboundIdleSt and InboundSt may be promotable to Duplex rather than erroring, which the spec's 'any other 

**Implications:** The Python implementation must replicate the exact pattern-match logic: certain states (ReservedOutboundSt, InboundIdleSt, InboundSt, TerminatedSt, TerminatingSt) have special handling in requestOutboundConnection, while all remaining states (UnnegotiatedSt Outbound, OutboundUniSt, OutboundDupSt, OutboundIdleSt, DuplexSt, WaitRemoteIdleSt) must raise ConnectionExists. Getting the exact partition wrong would either allow duplicate connections or block valid promotions.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 49. b5cff8f5

**Era:** shelley

**Spec says:** An operational key certificate has a lifetime of 90 days. The certificate specifies a starting slot from which it is considered valid; it becomes invalid 90 days after that slot.

**Haskell does:** The formal specification uses MaxKESEvo (a protocol parameter representing the maximum number of KES evolutions) rather than a literal 90-day count. The validity check is: c₀ ≤ kp < c₀ + MaxKESEvo, where c₀ is the certificate's starting KES period and kp is the current KES period. The '90 days' is an approximation based on typical protocol parameters (e.g., MaxKESEvo=62, slotsPerKESPeriod=129600, 

**Delta:** The spec text says '90 days' as a fixed lifetime, but the implementation parameterizes this via MaxKESEvo (max KES evolutions). The actual lifetime depends on MaxKESEvo × slotsPerKESPeriod × slotLength. With mainnet parameters this is approximately 90 days but not exactly 90 days. The validity window is expressed in KES periods, not calendar days.

**Implications:** Python implementation must use MaxKESEvo (protocol parameter) and KES period arithmetic, not a literal 90-day / slot calculation. The validity check must be: c₀ ≤ kesPeriod(currentSlot) < c₀ + MaxKESEvo. The kesPeriod function divides the slot number by slotsPerKESPeriod.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 50. b66ed888

**Era:** shelley

**Spec says:** The metadata schema defines metadata_key as uint and metadata_value as a recursive type with leaf constraints: bytes .size 64 and text .size 64 (at most 64 bytes). Nested maps within metadata_value use metadata_value as keys (not uint).

**Haskell does:** No implementing code was found to analyze.

**Delta:** Without implementation code, we cannot verify: (1) whether the 64-byte limit on text is enforced on UTF-8 byte length vs character count, (2) whether nested map keys correctly allow any metadata_value (not just uint), (3) whether the recursive structure has any depth limits not in the spec. These are common implementation pitfalls.

**Implications:** The Python implementation must carefully distinguish: top-level metadata map keys (uint only) vs nested metadata_value map keys (any metadata_value). The .size 64 constraint in CDDL means at most 64 bytes for the raw encoding, so text .size 64 means at most 64 UTF-8 bytes, not 64 characters. The recursive structure must be handled without artificial depth limits.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 51. bf48fa1a

**Era:** shelley

**Spec says:** After the retirement epoch, any stake delegated to the retired pool is completely disregarded for PoS leader election, analogous to enterprise address stake.

**Haskell does:** The Haskell test (poolRetirementProp) only verifies the mechanics of the RetirePool transition signal: that the retirement epoch is well-formed (currentEpoch < e < currentEpoch + maxEpoch), the pool key remains in stPools in both source and target states, and the pool key is added to the retiring map. It does NOT test the core spec behavior that stake delegated to a retired pool is actually exclud

**Delta:** The Haskell property test covers the retirement certificate processing (POOL rule transition) but not the downstream effect on stake distribution / leader election after the retirement epoch. The spec's central claim — that retired-pool stake is disregarded — is not directly tested by poolRetirementProp.

**Implications:** Our Python implementation must test both (a) the RetirePool signal processing (epoch bounds, pool presence, retiring map update) AND (b) the actual exclusion of retired-pool-delegated stake from the PoS stake snapshot after the retirement epoch. We should not assume the Haskell test fully covers the spec — we need additional integration-level tests for the stake-disregard behavior.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 52. c28cbba5

**Era:** conway

**Spec says:** Overlap is a type-level relation on pairs of GovActionType values. NoConfidence and UpdateCommittee overlap bidirectionally (both return ⊤), and otherwise two action types overlap only when they are identical (a ≡ a').

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** Missing implementation. The Overlap relation must be implemented as a function or predicate in Python to determine whether two governance actions conflict. Without it, the governance action enactment pipeline cannot correctly detect conflicting proposals.

**Implications:** Our Python implementation must encode this relation as a function `overlap(a, b) -> bool` that returns True for (NoConfidence, UpdateCommittee), (UpdateCommittee, NoConfidence), and any (x, x) pair where x == x, and False for all other distinct pairs. This is critical for governance action ordering and conflict detection in the RATIFY rule.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 53. c418526e

**Era:** multi-era

**Spec says:** When the p2p governor demotes a peer to cold state, three specific transitions are defined: (1) OutboundState dataFlow → OutboundIdleState dataFlow, (2) OutboundState Duplex → InboundIdleState Duplex, (3) DuplexState → InboundState Duplex. These are performed by calling unregisterOutboundConnection.

**Haskell does:** The Haskell implementation defines a DemoteToColdLocal ADT with four constructors: (1) DemotedToColdLocal for transitions that terminate the connection (any state → TerminatingState), (2) DemoteToColdLocalNoop for transitions that don't terminate (OutboundState Duplex → InboundIdleState, or already in Terminating/Terminated), (3) PruneConnections for duplex demotions that trigger connection prunin

**Delta:** The spec describes OutboundState dataFlow → OutboundIdleState dataFlow as a transition, but the Haskell code's DemotedToColdLocal constructor comment indicates it goes to TerminatingState (i.e., the connection is terminated). The OutboundIdleState appears to be an intermediate/transient state that quickly leads to termination in the unidirectional case. Additionally, the Haskell code adds PruneConnections and DemoteToColdLocalError cases not mentioned in the spec rule, and handles the case where

**Implications:** Python implementation must handle all four cases: (1) For unidirectional OutboundState, transition through OutboundIdleState to TerminatingState; (2) For duplex OutboundState, transition to InboundIdleState (noop from outbound perspective); (3) For DuplexState, transition to InboundState; (4) Handle pruning logic when duplex connections are demoted. Must also handle error cases and already-terminating/terminated connections gracefully.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 54. c5371085

**Era:** conway

**Spec says:** GovState is defined as a List of (GovActionID × GovActionState) pairs, behaving like a queue where new proposals are appended at the end, any proposal can be removed at epoch boundary, and earlier proposals take priority for enactment.

**Haskell does:** The Haskell implementation uses a Map (proposalsActionsMap) rather than a plain list for GovState. mkGovActionState initializes with empty vote maps (mempty) and computes gasExpiresAfter by adding expiryInterval to curEpoch. The proposalsActionsMap is accessed via Map.toList which returns keys in ascending order, not necessarily insertion order.

**Delta:** The spec defines GovState as an ordered List (queue semantics with insertion-order priority), but the Haskell implementation uses a Map keyed by GovActionID. Map.toList returns entries sorted by key, not by insertion order. This means enactment priority in the implementation is determined by GovActionID ordering rather than strict insertion order. The queue semantics (append at end, earlier = higher priority) may not be faithfully preserved if GovActionID ordering diverges from insertion order.

**Implications:** The Python implementation must decide whether to use an ordered list (matching the spec literally) or a dict/map (matching Haskell). If using a dict, the Python implementation should be aware that enactment priority should follow proposal ordering (insertion order or GovActionID order). Python's dict preserves insertion order since 3.7, which may actually be closer to the spec's queue semantics than Haskell's Map. However, for conformance with the Haskell implementation, tests should verify the 

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 55. c7b40bce

**Era:** conway

**Spec says:** The `threshold` function maps (PParams, Maybe ℚ, GovAction, GovRole) → Maybe ℚ, with a well-defined table of thresholds per governance action type and role. CC approval is indicated by ✓ (using ccThreshold), ─ means Nothing (role doesn't participate), ✓† means a special 'always exceeds' threshold for Info actions, and specific protocol parameters (P1-P6, Q1, Q4) are used for DRep/SPO thresholds.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** No implementation exists to compare against the spec. The full threshold lookup table, including the special handling of UpdateCommittee (P/Q2a/b depending on ccThreshold presence), ChangePParams (P/Q5 depending on parameter group), and Info (✓† never-enacted semantics), must be implemented from the spec alone.

**Implications:** The Python implementation must faithfully encode the entire threshold table. Key risks: (1) UpdateCommittee has conditional logic — if ccThreshold is Nothing (no-confidence state), use Q2a/P2a, otherwise Q2b/P2b; (2) ChangePParams thresholds depend on which parameter group is being changed (P/Q5 with sub-parameter x); (3) Info actions must return a special threshold that ensures the action is never enacted (e.g., Just (some value > 1) or a sentinel); (4) ─ must map to Nothing (role excluded from

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 56. c94cb84c

**Era:** conway

**Spec says:** EPOCH transition includes sub-rules ENACT, RATIFY, and SNAP as defined in the epoch boundary section of the Conway spec.

**Haskell does:** The Shelley-era epochTransition implements SNAP, POOLREAP, and UPEC sub-rules instead of ENACT, RATIFY, and SNAP. This is because the provided Haskell code is the Shelley-era EPOCH rule, not the Conway-era EPOCH rule. Conway's EPOCH rule would include SNAP, POOLREAP (or equivalent), and then RATIFY/ENACT for governance. The Shelley implementation uses UPEC (Update Proposal Election Check) for prot

**Delta:** The spec describes the Conway-era EPOCH rule with ENACT/RATIFY/SNAP sub-transitions for governance, but the provided Haskell code is the Shelley-era implementation using SNAP/POOLREAP/UPEC. The Conway-era implementation would replace UPEC with RATIFY and ENACT transitions and include governance-specific logic (DRep expiry, committee updates, treasury withdrawals, etc.).

**Implications:** For a Python implementation targeting Conway, we must NOT follow this Shelley-era code. We need to find and implement the Conway-era EPOCH rule which includes: (1) SNAP for snapshot rotation, (2) POOLREAP for pool retirement processing, (3) RATIFY for governance proposal ratification, (4) ENACT for enacting ratified governance actions, plus Conway-specific adjustments like DRep activity tracking, treasury donations, and updated deposit obligation calculations.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 57. cdbbcd1f

**Era:** shelley

**Spec says:** produced(pp, poolParams, tx) = ubalance(outs(tx)) + txfee(tx) + totalDeposits(pp, poolParams, txcerts(tx)). The function takes exactly three components: output balance, fee, and total deposits.

**Haskell does:** The Haskell implementation computes: balance(outs(txb)) + inject(txb.txfee) + inject(newDeposits(pp, st, txb)) + inject(txb.txdonation). It includes a fourth term: txdonation, which is not present in the spec rule. Additionally, 'st' appears to be a broader state type rather than just poolParams, and 'newDeposits' may differ from 'totalDeposits'.

**Delta:** The Haskell code adds a txdonation term that is absent from the spec rule. This means the produced value in the implementation is strictly greater than or equal to the spec's produced value whenever txdonation > 0. The naming also differs: totalDeposits vs newDeposits and poolParams vs st (broader state).

**Implications:** A Python implementation following only the spec rule would be missing the txdonation component, causing the produced value to be too low for any transaction that includes a treasury donation. This would cause the preservation-of-value (UTxO balance) check to fail for transactions with donations. The Python implementation must include txdonation in the produced calculation. Additionally, the state parameter may need to be broader than just poolParams depending on the era.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 58. d0f02111

**Era:** multi-era

**Spec says:** The 'promotedToWarmRemote' method notifies the ConnectionManager that the remote end promoted the local node to a warm peer. It requires HasInitiator muxMode ~ True, takes a ConnectionManager and peerAddr, returns m (OperationResult InState). It executes two transitions: (1) PromotedToWarm^{Duplex}_{Remote} and (2) Awake*_Remote.

**Haskell does:** No implementing Haskell code was found for analysis.

**Delta:** Cannot verify implementation correctness against spec — no Haskell source provided. The spec defines two specific state transitions that must occur, and the HasInitiator constraint restricts this to initiator-capable (duplex) connections only.

**Implications:** Python implementation must: (1) enforce that promotedToWarmRemote is only callable on connections where the local side is an initiator (duplex mode), (2) execute PromotedToWarm^{Duplex}_{Remote} transition moving the connection state appropriately, (3) execute Awake*_Remote transition to activate the remote mini-protocols, (4) return an OperationResult wrapping an InState value indicating the resulting connection state. Without reference implementation code, we must test strictly against the spe

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 59. da20d118

**Era:** shelley

**Spec says:** Validating a stake pool registration certificate requires witnesses (signatures) from ALL owner stake addresses listed in the certificate, as well as a witness for the pool key (vk_pool / sk_pool).

**Haskell does:** The poolCertKeyHashWitness function only extracts the pool key hash (sppId) for RegPool certificates, not the owner stake address key hashes. The owner witness requirement appears to be handled elsewhere (likely in the 'witness univ poolParams' constraint in the test, which generates valid witnesses for the full poolParams structure including owners). The production code snippet shown only covers 

**Delta:** The shown Haskell code (poolCertKeyHashWitness) only returns the pool operator key hash for RegPool, not the owner stake key hashes. The owner witness checking must be implemented in a separate code path (likely in the general witness validation or the 'witness' constraint solver). A Python implementation must ensure BOTH the pool key AND all owner stake key hashes are required as witnesses.

**Implications:** Python implementation must explicitly collect witnesses from two sources for RegPool: (1) the pool operator key (sppId/pool_id), and (2) ALL owner stake address key hashes from the pool parameters. Missing either source would be a spec violation. The poolCertKeyHashWitness function alone is insufficient - there must be additional witness collection logic for owners.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 60. db9f9937

**Era:** multi-era

**Spec says:** Three awake transitions exist: (1) Awake^Duplex_Local triggered by requestOutboundConnection from p2p governor, starting at InboundIdleState^τ dataFlow. (2) Awake^Duplex_Remote triggered by incoming traffic on responder mini-protocols, can start at InboundIdleState^τ dataFlow OR OutboundIdleState^τ Duplex. (3) Awake^Unidirectional_Remote triggered by incoming traffic on responder mini-protocols, s

**Haskell does:** The RemoteState type models the remote side of the state machine with RemoteIdle (corresponding to InboundIdleState), RemoteWarm (after PromotedToWarm), RemoteHot, and RemoteCold states. RemoteCold for Duplex connections supports on-demand responder startup so remote peers can awaken the connection. RemoteIdle includes an STM timeout check for protocol idle detection. However, the provided code is

**Delta:** The data type definition covers the remote states but does not directly encode: (1) the distinction between Awake^Duplex_Local (triggered by requestOutboundConnection) vs Awake^Duplex_Remote vs Awake^Unidirectional_Remote as separate transitions, (2) the fact that Awake^Duplex_Remote can start from OutboundIdleState^τ Duplex (not just InboundIdleState), and (3) the asynchronous detection mechanism for warm/hot transitions. These are handled by transition logic not present in the provided snippet

**Implications:** Python implementation must: (1) Model all three awake transitions distinctly, not just remote state changes. (2) Ensure Awake^Duplex_Remote can be triggered from both InboundIdleState and OutboundIdleState^Duplex — this dual-origin is easy to miss. (3) Implement asynchronous detection of warm/hot mini-protocol activity for remote awake transitions. (4) Distinguish between local-triggered (requestOutboundConnection) and remote-triggered (incoming traffic) awake paths.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 61. e6eaa7a0

**Era:** shelley

**Spec says:** The lower 4 bits (bits 3-0) of the address header byte encode the network id, supporting values 0-15. The spec defines specific network ids but does not restrict to a single bit.

**Haskell does:** The headerNetworkId function only tests bit 0 of the header to determine Mainnet vs Testnet, effectively treating the network id as a 1-bit field (0=Testnet, 1=Mainnet). However, the getAccountAddress test code correctly extracts the full 4-bit network id via (header .&. 0x0F) and uses word8ToNetwork to validate it, failing on unknown network ids.

**Delta:** There are two different implementations: headerNetworkId uses only bit 0 (a simplification), while the account address deserialization uses the full 4-bit network id and validates it. The simplified headerNetworkId would classify network ids 2,4,6,8,10,12,14 as Testnet and 1,3,5,7,9,11,13,15 as Mainnet, which is incorrect per the spec. The account address parser is more correct but still relies on word8ToNetwork for validation.

**Implications:** Python implementation should extract the full 4-bit network id (header & 0x0F) and validate it against known network ids (typically 0=Testnet, 1=Mainnet), rejecting unknown values. Do NOT use only bit 0 to determine the network.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 62. eaeac1ac

**Era:** multi-era

**Spec says:** PromotedToWarm^Duplex_Local transition: When the local p2p governor promotes a cold peer to warm state, the connection manager provides a handle to an existing connection so the p2p governor can drive the connection's state. This transition is performed by `requestOutboundConnection`. The connection transitions to Duplex state from a local perspective.

**Haskell does:** No implementing code was found for analysis.

**Delta:** Cannot verify implementation correctness since no Haskell code was provided. The transition PromotedToWarm^Duplex_Local should be triggered via requestOutboundConnection on an existing duplex connection, promoting it from cold to warm.

**Implications:** Python implementation must ensure that: (1) requestOutboundConnection on an already-established duplex connection returns a connection handle, (2) the connection state transitions to warm from cold in duplex mode, (3) the p2p governor can use the returned handle to further drive state changes. Without reference code, we must implement strictly from the spec.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 63. f09f2feb

**Era:** shelley

**Spec says:** The performance p of a pool is defined as p = n / max(N, 1), where n is the number of blocks the pool successfully added to the chain during the epoch, and N is the number of slots in which the pool was elected as a slot leader during that epoch.

**Haskell does:** The Haskell implementation uses a PerformanceEstimate newtype wrapping a Double, but the actual performance calculation is done through a 'likelihood' function that computes a log-likelihood over the epoch rather than a simple n/max(N,1) ratio. The likelihood function incorporates leader probability, active slot coefficient, relative stake, and decentralization parameter, and accumulates across ep

**Delta:** The spec describes a simple ratio p = n/max(N,1), but the Haskell code uses a likelihood-based performance estimation that incorporates Bayesian/statistical methods with exponential decay across epochs. The simple formula may be a high-level description of the concept, while the implementation uses a more nuanced approach involving the likelihood of observed block production given expected leader slots.

**Implications:** The Python implementation needs to decide whether to implement the simple spec formula or the more sophisticated likelihood-based approach from Haskell. For conformance with the Haskell node, the likelihood-based approach with decay should be used. The simple formula may still be useful as a per-epoch apparent performance metric, but reward calculations likely depend on the likelihood-based estimate.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 64. f5720856

**Era:** shelley

**Spec says:** Byron addresses have bits 7-4 = 1000 (header top nibble is exactly 0x8). The spec enumerates address types based on bit patterns: base (0b00xx), pointer (0b010x), enterprise (0b011x), reward (0b111x), and Byron (0b1000).

**Haskell does:** The Haskell implementation uses `testBit header byron` (testing bit 7) as the primary discriminator between Shelley and non-Shelley addresses. The constant `headerNonShelleyBits = headerByron .|. 0b00001100` suggests that non-Shelley detection may use an OR mask with 0x0C, which could match more header patterns than just 0x8x. The `getShortShortAddr` function only checks bit 7 (the byron bit) to d

**Delta:** The spec defines distinct header ranges (0x8x for Byron, 0xEx/0xFx for reward), but the Haskell deserialization shown only tests bit 7 as the primary branch. Headers with top nibbles 0x9-0xD (bits 7-4 values 1001-1101) are not explicitly handled — they would fall into the Byron branch despite not being valid Byron addresses. The headerNonShelleyBits constant (Byron | 0x0C) further suggests the implementation may have a broader non-Shelley detection than the spec's strict 1000 pattern.

**Implications:** Python implementation should be careful to either (1) match the Haskell behavior of routing all bit-7-set addresses to Byron (for compatibility) or (2) strictly validate the header type nibble per spec and reject invalid header patterns 0x9x-0xDx. If matching Haskell for interoperability, document that headers 0x9x-0xDx will attempt Byron decoding and likely fail at a later stage. Consider adding explicit validation for the header type nibble.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 65. f8688988

**Era:** conway

**Spec says:** getInputHashes returns a single set of DataHash values (ℙ DataHash). It filters UTxO outputs at two-phase script addresses and extracts their data hashes via getDataHashes. There is no special handling for different Plutus language versions or for inputs missing datums.

**Haskell does:** getInputDataHashesTxBody returns a PAIR (Set DataHash, Set TxIn) — the first set is data hashes found on Plutus script inputs, the second set is TxIns that are spending Plutus scripts (pre-V3) but have NoDatum. Additionally, PlutusV3 scripts no longer require spending datums (CIP-0069), so NoDatum with PlutusV3 is silently accepted (not added to either set). The function also uses a ScriptsProvide

**Delta:** 1) The Haskell implementation returns (Set DataHash, Set TxIn) — a pair — whereas the spec returns only ℙ DataHash. The second component tracks inputs that should have datums but don't (used for validation errors). 2) The Haskell code has PlutusV3-specific logic (CIP-0069) where spending datums are no longer required, which is absent from the spec. 3) The Haskell implementation takes a ScriptsProvided argument and uses lookupPlutusScript to determine two-phase script status, while the spec uses 

**Implications:** A Python implementation following only the spec would: (1) miss the second return component (set of TxIns missing datums), which is needed for proper validation error reporting; (2) not handle the PlutusV3 CIP-0069 exemption for spending datums; (3) need to decide how to resolve script lookup — either faithfully following the spec's isTwoPhaseScriptAddress′ or matching the Haskell approach with explicit script provision.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 66. fa14455f

**Era:** shelley

**Spec says:** In the Shelley era, protocol parameter updates can only be proposed and voted on by owners of genesis keys (KeyHashGen / VKeyGen). The update proposal mechanism remains federated throughout the Shelley era.

**Haskell does:** No implementing code was found for the authorization check itself, but the Haskell test (mkMASetDecentralizationParamTxs) constructs a valid update proposal transaction where every core node (genesis key holder) signs the transaction body, and the update is embedded in the transaction body via updateTxBodyL. The test assumes all core nodes must sign, and uses cnDelegateKey (genesis delegate keys) 

**Delta:** No authorization enforcement code was provided to verify that non-genesis-key proposals are rejected. The test only covers the happy path where all genesis key holders sign. There is no negative test showing that a proposal from a non-genesis key is rejected.

**Implications:** The Python implementation must enforce that only genesis key hash holders can propose/vote on parameter updates. We need both positive tests (valid genesis key proposals accepted) and negative tests (non-genesis key proposals rejected). The transaction structure with update field, validity interval, and multi-signature from all core nodes must be faithfully reproduced.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 67. fdb91377

**Era:** conway

**Spec says:** GOV-Propose requires 7 preconditions (actionWellFormed, actionValid, deposit match, validHFAction, hasParent, correct NetworkId, credential in rewardCreds) and transitions the state via addAction with govActionLifetime + epoch, (txid, k), addr, action, and prevAction.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** No implementation to compare against — the spec rule is unimplemented or the code was not located. This means we cannot verify whether any of the 7 preconditions are enforced or whether addAction correctly constructs the new governance state.

**Implications:** The Python implementation must faithfully implement all 7 preconditions and the addAction state transition. Without a reference Haskell implementation to cross-check, tests must be derived purely from the spec. Special attention needed for: (1) actionWellFormed semantics for each action type, (2) actionValid which checks policy and reward credentials, (3) deposit equality check, (4) validHFAction version chain logic, (5) hasParent lineage logic, (6) network ID matching, (7) credential membership

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## Networking — the live chain-sync and block-fetch message codecs accept points and tips that Haskell rejects

**Spec reference:** `point = [] / [ slotno, hash ]`, `hash = bstr .size 32` (`vendor/ouroboros-consensus/ouroboros-consensus-cardano/cddl/base.cddl`). Haskell: `encodeTip`/`decodeTip` and `encodePoint`/`decodePoint` (`vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Block.hs:302-325,408-427`) over `decodeRawHash` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Block/Abstract.hs:302-314`).

**Era:** all

**Spec says:** a point is an empty list or a two-element list of a `word64` slot and a 32-byte hash.

**Haskell does:** `decodeTip (decodeRawHash p)` takes definite lists only and checks the hash size, and `decodeTip` turns a genesis point into `TipGenesis` whatever the block number. `encodeTip TipGenesis` writes block number 0.

**Delta:** the message codecs in `vibe.cardano.network.chainsync` (`_decode_point`, `_decode_tip`, `_encode_tip`, which work on `cbor2`-decoded lists) and their callers `vibe.cardano.network.blockfetch.codec` and `vibe.cardano.network.local_chainsync` do not use the strict codecs of `vibe.cardano.network.block`:

- `82 06 82 9f 09 58 1f <31 bytes> ff 05` decodes as `MsgIntersectNotFound(Tip(Point(9, <31 bytes>), 5))`; Haskell rejects it twice, for the indefinite list and for the 31-byte hash;
- `82 06 82 80 07` decodes to `Tip(ORIGIN, 7)`, not `TIP_GENESIS`;
- `encode_intersect_not_found(Tip(ORIGIN, 7))` writes `82 06 82 80 07`; Haskell writes block number 0.

`vibe.cardano.network.local_statequery` had its own `Point` and point helpers with the same leniency (deleted in m7.8.12c).

**Implications:** a peer that sends malformed points or tips is accepted where a Haskell node disconnects it, and a genesis tip with a non-zero block number is not equal to `TIP_GENESIS`. Valid traffic is unaffected: every point and tip a Haskell node sends decodes the same.

**Status:** repaired on every node-to-node path. The node's servers use the ported codecs since M7.6.9d (step 3, `launch_responder_bundle` runs `run_chain_sync_headers_server` and `blockfetch_server.run_block_fetch_server`), and its clients since the M7.7.12c cutover (`chainsync_client` over `chainsync_codec`, `blockfetch_client` over `BlockFetchClientCodec`); the legacy client and server halves that read through the old codecs are deleted. The old `chainsync.py` codec is still read by the N2C `local_chainsync` until m7.8.14c. The history: chain-sync half repaired in M7.7.7b (VNODE-703). `network/chainsync_codec.py` ports `codecChainSync` by state token: points and tips go through `encode_point`/`encode_tip` and `read_point`/`read_tip`, the header is spliced as stored, and every other `(key, len, state)` fails with Haskell's `fmterr` text. Haskell's own server (`immdb-server`, recorded in the `n2n-server-traces` image) disconnects on the 31-byte hash and the indefinite outer list, and vibe's new server does too, failing at the same byte offset with cborg's message (`tests/conformance/network/test_chainsync_server_vectors.py`). The m7.7.8 client codec subclasses it. The old `chainsync.py` codec served the live node until M7.6.9d moved it to `run_chain_sync_headers_server`. Block-fetch half repaired in M7.7.7c (VNODE-704); the live server still uses the old codec. `network/blockfetch/server_codec.py` ports `codecBlockFetch` by state, reading points with `read_point`; the old codec accepted a 31-byte hash and decoded `[2]` (`MsgStartBatch`) in `BFIdle`. Haskell's `immdb-server` disconnects on both, as vibe's new server does (`tests/conformance/network/test_blockfetch_server_vectors.py`). M7.7.12c deleted the legacy server that read through the old `blockfetch/codec.py`. m7.8.14 (VNODE-562) deletes `local_chainsync` (m7.8.14c). The `local_statequery` copies are gone (m7.8.12c): the N2C listener's LocalStateQuery reads points with `read_point`.

**Discovered during:** M7.7.1 network API types (VNODE-441), review of the codecs left in place.

---

## Networking — peer sharing runs on every connection, even when the handshake negotiated `PeerSharingDisabled`

**Spec reference:** Haskell: `acceptableVersion` for `NodeToNodeVersionData` (ouroboros-network, `cardano-diffusion/api/lib/Cardano/Network/NodeToNode/Version.hs:129-148`) agrees on `peerSharing local <> peerSharing remote`, and the `Semigroup PeerSharing` instance (`ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/PeerSharing.hs:29-33`) makes `PeerSharingDisabled` win. `nodeToNodeProtocols` (`cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:315-334`) adds mini-protocol 10 to the bundle only when the agreed value is `PeerSharingEnabled`. A block producer's default is `PeerSharingDisabled` (cardano-node `Cardano/Node/Configuration/POM.hs`).

**Era:** all (N2N V14 onwards)

**Spec says:** peer sharing is an optional mini-protocol whose use is agreed in the handshake.

**Haskell does:** with `PeerSharingDisabled` agreed, mini-protocol 10 is not in the mux. If a peer sends on it, the mux fails with `UnknownMiniProtocol (MiniProtocolNum 10)` and the connection is torn down.

**Delta:** before M7.7.4, `network/handshake_protocol.py` merged `peer_sharing` by taking the server's value, not `local <> remote`. The node then started the peer-sharing client and server whatever was agreed (the legacy `node/peer_manager.py`, deleted at M7.7.12c, `node/inbound_server.py`, `node/miniprotocol_bundle.py`), and the client sent a request every 60 s (`network/peersharing_protocol.py`, `request_interval=60.0`). This is fidelity review NET-4.

**Implications:** this is reachable from a node path, so it is a **defect**. Measured in the M7.3 devnet runs of 2026-12-23: the two Haskell block producers tore down vibe-node's connections 8 times in run `20261223t211054-42ef` and 6 times in run `20261223t213008-5da2` (16 and 12 trace lines: each teardown logs one MuxErrored and one ConnectionHandler.Error line), each with `UnknownMiniProtocol (MiniProtocolNum 10)`. While a connection is down, vibe-node's blocks do not reach Haskell. At slots 68, 69 and 140 of the first run, vibe-node's selected tip differed from both Haskell nodes. vibe-node's own blocks had the lower VRF value and it chose correctly, but those blocks never reached the Haskell nodes. It does not change which blocks vibe-node accepts. It does decide whether vibe-node's blocks propagate at all, and so whether vibe-node and Haskell agree on the tip.

**Status:** repaired in M7.7.4 (VNODE-460); devnet verification pending. `accept_n2n_version_data` (`network/handshake_protocol.py`, the pre-M7.7.4b path; deleted at M7.7.12c with the module's other helpers, all but `peer_sharing_enabled`) ported `acceptableVersion`: `peerSharing local <> remote`, `query local || remote`, the initiator-only mode if either side asks for it, and a refusal on a magic mismatch. The server applies it to the client's proposal and the client applies it again to the server's accepted data (`Handshake/Client.hs:161-172`), rejecting a version it did not propose. Both ends offer the node's `PeerSharing` setting (`ncPeerSharing`) instead of a hard-coded `PeerSharingEnabled`. The peer-sharing responder starts only when the agreed value is `PeerSharingEnabled`. No peer-sharing client runs, because Haskell's client sends a request only when the peer-selection governor asks (`peerSharingClient`, `ouroboros-network/lib/Ouroboros/Network/PeerSharing.hs:112-133`) and vibe-node has no governor. On an agreed initiator-only connection, the inbound side starts no initiators and the outbound side starts no responders. Since M7.7.4a (VNODE-671) mini-protocol 10 is not even registered unless peer sharing was agreed: both N2N entry points register the protocol set of `node_to_node_protocols` (`network/node_to_node.py`) after the handshake, so a peer that sends on 10 gets `UnknownMiniProtocol 10` from vibe as from Haskell (`peer-sharing-not-negotiated` in `tests/conformance/network_oracle/mux_peer.py`). Since M7.7.4b (VNODE-691) the handshake itself is the M7.8.1 framework port: `acceptableVersion` lives in `network/handshake/node_to_node_version.py` and runs on the bearer at both entry points. The rest of M7.7.4 is done: since the M7.7.12c cutover every outbound connection runs its initiator apps (`node/n2n_apps.py`) under its own `InitiatorConnection` (`node/n2n_connection.py`), forked by `StaticPeerConnector` (`node/static_peers.py`).

**Discovered during:** fidelity review (NET-4); measured in the M7.3.6 devnet runs R2a (2026-12-23).

---

## Networking — the chain-sync server answers an unknown intersection with `IntersectFound(Origin)`

**Spec reference:** Haskell: `handleFindIntersect` (ouroboros-consensus 5.5.0.0, `Ouroboros/Consensus/MiniProtocol/ChainSync/Server.hs:160-166`) sends `MsgIntersectNotFound` when `followerForward` finds none of the client's points, and `MsgIntersectFound` only for a point on the server's chain. The Haskell chain-sync client rejects an `IntersectFound` point that is not on its own fragment with `InvalidIntersection`.

**Era:** all

**Spec says:** the server replies `MsgIntersectFound` with the first client point on its chain, else `MsgIntersectNotFound`.

**Haskell does:** as the spec.

**Delta:** `ChainFollower.find_intersect` (`storage/chain_follower.py`) falls back to `ORIGIN` when none of the points is on vibe-node's fragment, and the server sends `IntersectFound(Origin)`. Once a Haskell node's immutable tip has moved past genesis (k = 5 on the devnet), Origin is not on its fragment and its client raises `InvalidIntersection (Point Origin)`. This is fidelity review NET-9 / LIVE-6.

**Implications:** this is reachable from a node path, so it is a **defect**. Measured in the M7.3 devnet run `20261223t213008-5da2` (2026-12-23): the two Haskell nodes logged 20 `ChainSync.Client.Exception InvalidIntersection (Point Origin)` (10 each) against vibe-node's server, and each one tears down the connection. The Haskell nodes adopted 33 of vibe-node's blocks in that run, against 51 in run `20261223t211054-42ef`, which had none of these exceptions. Forged blocks stop propagating to Haskell, so the nodes can disagree on the tip. It does not change which blocks vibe-node accepts.

**Status:** interim repair in M7.7.7 (VNODE-484, LIVE-6); devnet verification pending. `ChainFollower.find_intersect` now does what Haskell's `forward` does (`ChainDB/Impl/Follower.hs:444-489`, `findM checkIfPointOnChain`). It answers with the first offered point that is on vibe-node's chain, where a point matches on both slot and hash, or with Origin when the client offered it. Otherwise it returns `MsgIntersectNotFound` and leaves the follower where it was. The interim follower saw only the in-memory fragment, so a point older than the fragment was not found, where Haskell finds it in the ImmutableDB; M7.7.7e (VNODE-735) repairs that on the legacy server (see the NET-M1 entry below). The M7.0.12 seed-7 battery re-run with it (2026-12-26, `infra/devnet/results/m7.0.12/vibe-7.7.7e/`) passed 5 of 6 scenarios, where every vibe-node run failed before: a Haskell node that follows vibe-node from Origin, or reconnects, now takes its tip. The sixth, `relay-bridge`, fails on the single chain-sync peer (NET-7, M7.7.12), not on the server. The `FollowerState` port (M7.6.5) and the new servers (rest of M7.7.7) replace it. The same branch cancels each inbound connection's waiter on the shutdown event, which used to leak one task per reconnect. M7.7.7b (VNODE-703) adds the new server, `chainsync_server.chain_sync_server_for_follower` over the ChainDB follower (`ChainDB/Impl/Follower.hs`), which looks in the ImmutableDB too. Its replies agree byte for byte with Haskell's own server (`immdb-server`) for the unknown, wrong-hash, first-of-several, Origin, mid-chain and tip intersections (`tests/conformance/network/test_chainsync_server_vectors.py`). The live node moves to it at the C2 cutover (M7.6.9, M7.7.12); devnet verification is pending. The "unconditional rollbacks; skipped headers" clause of NET-9 is repaired on the live server by M7.7.7d: see "the live (legacy) chain-sync server skipped a header or went silent in `StMustReply` after a fork switch" below. Superseded in M7.6.9d (step 3): the node's chain-sync responder is `run_chain_sync_headers_server` over the ported ChainDB's follower, which answers `MsgIntersectNotFound` as Haskell does; `storage/chain_follower.py` is deleted (step 4).

**Discovered during:** fidelity review (NET-9); measured in the M7.3.6 devnet re-run (2026-12-23).

---

## Networking — the live (legacy) chain-sync server skipped a header or went silent in `StMustReply` after a fork switch (NET-M1, interim M7.7.7d)

**Spec reference:** Haskell (ouroboros-consensus 88ae3dbc): `chainSyncServerForFollower` (`Ouroboros/Consensus/MiniProtocol/ChainSync/Server.hs:99-166`); `instructionSTM` and `switchFork` (`Storage/ChainDB/Impl/Follower.hs:418-442, 540-564`); `getBlockComponentFromHeader` (`Follower.hs:313-345`) and `getAnyKnownBlockComponent`/`getAnyBlockComponent` (`Storage/ChainDB/Impl/Query.hs:558-626`); `switchTo` (`Storage/ChainDB/Impl/ChainSel.hs:908-957`). `pointOnFragment` (ouroboros-network f4bf3dd0, `ouroboros-network/api/lib/Ouroboros/Network/AnchoredFragment.hs:428-432`).

**Era:** all

**Spec says:** the server answers each `MsgRequestNext` with `MsgRollForward` or `MsgRollBackward`, at once or after `MsgAwaitReply`.

**Haskell does:** `handleRequestNext` sends exactly one update per request: `followerInstruction` gives `Just update` (sent at once) or `Nothing` (`MsgAwaitReply`, then `followerInstructionBlocking` and exactly one update); `sendNext` is total over `AddBlock` and `RollBack`. The header is the stored one: from the in-memory chain, or read from the VolatileDB and then the ImmutableDB, and a block in neither is `ChainDbMissingBlock`, thrown. On a fork switch `switchTo` writes `cdbChain` and calls `fhSwitchFork` on every follower in one STM transaction, and `switchFork` sends back only a follower whose point (or pending `RollBackTo` target) is on the orphaned suffix, the anchor excluded. An exception in the server ends it, and the mux tears the connection down.

**Delta:** before M7.7.7d the live server (`chainsync_protocol.run_chain_sync_server` over `storage/chain_follower.ChainFollower`) had four faults. (1) A fragment entry with no header data (a fork-switch rebuild that could not read it, logged as `ChainDB.RebuildMissingHeader`, or a block added without one) was turned into `"await"` after the follower had already moved past the block, so the header was skipped and the client's next header did not fit. (2) The same case after `MsgAwaitReply` sent nothing, and the server then tried to receive in `StMustReply`. (3) Every exception, cancellation included, was swallowed into a clean return, so the bundle restarted the server in `StIdle` while the client still waited in `StMustReply`: a trustable local-root Haskell client then waits forever. (4) Every fork switch set a rollback to the intersection on every follower, before the fragment was rebuilt and from another thread. A follower behind the intersection was sent a point its client does not have (`RolledBackPastIntersection`, `ChainSync/Client.hs:1549-1582`), a second switch overwrote a pending rollback with a newer intersection, and a follower reading between the notify and the fragment write rolled forward onto a block that was about to be orphaned.

**Implications:** this is reachable from a node path: a Haskell node that follows vibe-node disconnects, or stays stuck, and vibe-node's blocks stop reaching it, so the nodes can disagree on the tip. It does not change which blocks vibe-node accepts.

**Status:** closed at M7.7.12c (VNODE-567): the legacy server (`chainsync_protocol.run_chain_sync_server`, `_send_update` and `ChainProvider`) is deleted. The node has served `run_chain_sync_headers_server` over the ported ChainDB follower since M7.6.9d (step 3), and that server closes NET-M1 (M7.7.7b). The history: interim repair in M7.7.7d, when the live node still ran the legacy server. `run_chain_sync_server` now sends exactly one update per request through `_send_update` (`sendNext`), which raises rather than skip; exceptions propagate. `ChainFollower._try_advance` reads a missing header with `ChainDB._stored_wrapped_header` (VolatileDB `GetNestedCtxt`/`GetRawHeader`, then the ImmutableDB at or below its tip slot, byte-exact, checked against the `disk/Block_*` and `CardanoNodeToNodeVersion2/Header_*` goldens) and raises `ChainDbMissingBlock` before it moves if neither has the block; the rebuild and the start-up volatile load use the same lookup. `ChainFollower.notify_fork_switch` is `switchFork`. `ChainDB._follower_view_lock` makes the tip and fragment write and the follower notification one step against the followers' reads, in `switchTo`'s order (chain, then followers). Tests: `packages/vibe-cardano/tests/node/test_chain_follower_net_m1.py`, with a client model on the `AnchoredFragment` port, `prop_switchFork` and `chainSyncForkExperiment` (ouroboros-network `protocols/tests-lib`). **Repaired by M7.7.7e (VNODE-735), verified by the seed-7 battery (`scenario.sh --all --seed 7`, 2026-12-26, 5 of 6 scenarios ok; `infra/devnet/results/m7.0.12/vibe-7.7.7e/`; `relay-bridge` fails on NET-7, M7.7.12):** the k-window fall-off and the missing initial rollbacks. Before, a follower at Origin was sent the fragment's oldest block, whose parent is not genesis, so a Haskell client syncing from vibe-node from scratch raised `UnexpectedPrevHash` and never took vibe's tip; a follower whose point had left the k-block fragment was rolled back to the fragment's oldest block, a point its client never had; and `find_intersect` did not find a point older than the fragment. The M7.0.12 battery measured it: vibe-node failed all 6 scenarios, and in the relay-bridge scenario the two Haskell producers, with vibe-node as their only path, stayed apart for 159 s of 180 s. `ChainFollower` now has Haskell's three states (`Types.hs:492-537`): `FollowerInit` (`Follower.hs:108`), whose first instruction is `RollBack GenesisPoint` (`:245-246`, `:286-289`); `FollowerInImmutableDB`, which streams the ImmutableDB from its point's successor in order (`rollForwardImmutableDB`, `:358-415`), reopens its iterator when the ImmutableDB has grown (`FollowerNewImmIterator`, `:406-415`) and switches to the in-memory chain at the ImmutableDB tip (`FollowerSwitchToMem`, `:385-396`); and `FollowerInMem`, which switches to the ImmutableDB when its point is no longer in memory (`FollowerNoLongerInMem`, `:249-285`). `find_intersect` is `checkIfPointOnChain` (`:460-525`): a point in memory or in the ImmutableDB (slot and hash) is found, and the next instruction is `RollBack` to it (`:471`, `:504`, `:521`). `switchFork` leaves `FollowerInit` and `FollowerInImmutableDB` alone (`:550-560`). The in-memory chain is the legacy fragment plus the selected chain's blocks below it that the ImmutableDB does not have yet, since the legacy fragment drops a block before it is copied while Haskell's `cdbChain` keeps it (`Follower.hs:462-465`, `Background.hs:171-205`). The headers are the stored bytes (`_stored_wrapped_header`). The legacy block-fetch server's `ChainDB.get_blocks` also served only the VolatileDB part of a range: its walk stopped at the first block the VolatileDB did not have and sent the rest, so a range starting in the ImmutableDB lost its first blocks and a range wholly in it got `MsgNoBlocks`. It now follows `ChainDB.stream` (`Iterator.hs:254-450`): the ImmutableDB for an end at or below its tip, else the VolatileDB path, switching over at the ImmutableDB tip (`streamFromBoth`); every unknown range is `MsgNoBlocks`. The range is checked first, and the blocks are then read and sent one at a time (`sendBlocks`, `MiniProtocol/BlockFetch/Server.hs:120-146`), so a request for the whole ImmutableDB never holds it in memory; a block gone mid-batch ends the connection, as Haskell's `BlockGCed` does. Tests: `packages/vibe-cardano/tests/node/test_chain_follower_immutable.py`. Differences that remain on the legacy path until M7.7.12: the ImmutableDB part runs under the ChainDB's follower view lock, where Haskell reads the ImmutableDB outside the STM transaction (`instructionHelper`, `Follower.hs:240-289`); an exhausted iterator at the ImmutableDB tip that is not on the in-memory chain waits, as `successorBlock`'s `Nothing` does, but logs `ChainFollower.ImmutableTipNotOnMemChain`; the legacy block-fetch server answers `MsgNoBlocks` where Haskell's throws (`NoGenesisBlock`, `InvalidIteratorRange`) before a batch starts; `get_blocks` reads the ImmutableDB tip's slot and hash in two calls, where Haskell reads them in one `getTip` transaction, and before the VolatileDB path is walked, where `streamFromBoth` reads it after (`Iterator.hs:390-433`), so a copy or a garbage collection between them can give a spurious `MsgNoBlocks` (the follower's spurious `MsgAwaitReply` recovers the same way); an end point whose hash is in the VolatileDB at a wrong slot above the ImmutableDB tip is `MsgNoBlocks`, where `computeReversePath` looks it up by hash only (`Paths.hs:320-325`); an end at the slot of an EBB ImmutableDB tip is read from the ImmutableDB, where `Iterator.hs:334-335` reads it from the VolatileDB (Byron only); a Byron header goes out as `[0, #6.24(header)]` without Byron's `[[0 | 1, size], ...]` context (not used on the Conway-from-genesis devnet); and `ChainDbMissingBlock` ends only the connection, not the node as a `ChainDbFailure` does in Haskell. An exception now closes the connection, so a peer that the old code kept connected in a wedged state reconnects instead. Superseded in M7.6.9d (step 3): the node serves `run_chain_sync_headers_server` over the ported follower; the legacy server's follower (`storage/chain_follower.py`) and `ChainDB._stored_wrapped_header` are deleted (step 4).

**Discovered during:** fidelity review (NET-M1, NET-9); M7.7.7d.

---

## Networking — the block-fetch client can request a range whose ends are on two forks

**Spec reference:** Haskell: `blockFetchClient` sends one `MsgRequestRange (ChainRange (blockPoint lower) (blockPoint upper))` per `AnchoredFragment` of the `FetchRequest`, with `lower` and `upper` the first and last block of that fragment of the peer's candidate (ouroboros-network f4bf3dd0, `Ouroboros/Network/BlockFetch/Client.hs:163-168`, `ClientState.hs:326-335`). A server whose `StreamTo` block is not a descendant of the `StreamFrom` block answers `InvalidIteratorRange`.

**Era:** all

**Spec says:** a range request names a contiguous chain segment.

**Haskell does:** as the spec: ranges come from fragments of one candidate, and adjacent fragments are merged.

**Delta:** `PeerManager`'s range builder (`node/peer_manager.py`) batched every header queued from chain-sync into one range `(first, last)` and ignored `MsgRollBackward`. Headers from a fork the peer had just rolled back stayed in the batch, so a range could start on the old fork and end on the new one. On the f = 1 devnet run `20261224t023229-0a43` (2026-12-24) a Haskell node received StreamFromInclusive (slot 70, `b23852c1…`) to StreamToInclusive (slot 70, `48612e8a…`), raised `InvalidIteratorRange` and closed the connection. Part of fidelity review NET-6.

**Implications:** a defect on a node path: fetches fail and connections close whenever a peer rolls back while headers are queued, which happens at every fork switch. It does not change which blocks vibe-node accepts.

**Status:** repaired in M7.7.9 (VNODE-536). The rollback is queued as a marker, and headers after its point are dropped from the batch, so every range lies on the peer's current candidate (`_fetch_ranges`). M7.7.9b (VNODE-705) ports Haskell's own client (`network/blockfetch_client.py`): one range per fragment of a `FetchRequest`, from `AF.last` to `AF.head` (Client.hs:159-166), with the point, `blockMatchesHeader`, too-few and too-many checks, replayed against Haskell's `blockFetchClient` in io-sim. The fetch decision is M7.7.10's. Both are the node's path since the M7.7.12c cutover (VNODE-567), which deleted `PeerManager` with its range builder and `_fetch_ranges`. **Closed at M7.7.12c:** every range the node requests is one fragment of a `FetchRequest` of the peer's current candidate.

**Discovered during:** M7.7 wave D devnet verification (2026-12-24).

---

## Networking — M7.7.2: mux pieces not yet ported

**Spec reference:** Haskell: `network-mux` at ouroboros-network f4bf3dd0. `Mux.hs` `miniProtocolJob` (:321-433), `monitor` (:490-700); `Bearer/Socket.hs` (:460-521); `Trace.hs` (:57-105). Fidelity review NET-2 and NET-12.

**Era:** all

**Spec says:** the network spec describes the mux framing, the per-protocol ingress limit and the fair egress, but not the job and monitor structure.

**Haskell does:** besides the egress and ingress that M7.7.2 ports, the mux:

- runs every mini-protocol as a job under a monitor. An eagerly started responder that ends with bytes still queued fails with `UnexpectedIngress`; bytes left over after a clean end are pushed back for the next run (`pushBackIngressQueue`, `Mux.hs`:370-393);
- fails the mux on a peer close (`BearerClosed`) read while any mini-protocol runs, and stops normally only when none runs (`Mux.hs`:637-660);
- reads and writes SDUs with timeouts and fails with `SDUReadTimeout` and `SDUWriteTimeout` (`Bearer/Socket.hs`:460-521);
- counts mini-protocol, muxer and demuxer failures.

**Delta:** `vibe.core.multiplexer` ports the egress (`Egress.hs`, `muxChannel` send), the demuxer (`Ingress.hs` `demuxer`, all its branches), the SDU codec and the socket bearer sizes. The rest is not ported:

- the on-demand start is ported since M7.7.4c: `MiniProtocolChannel.start` is `runMiniProtocolSTM` with the monitor's `EventStartOnDemand` and `EventStartOnDemandAny` (`Mux.hs`:581-606, 694-803). Since M7.7.4d the job and its pool are ported too: `MiniProtocolChannel.run_mini_protocol` is `runMiniProtocol` (`Mux.hs`:930-1060), and its job (`miniProtocolJob`, `Mux.hs`:321-396) runs in the mux's `JobPool` (`vibe.core.multiplexer.job_pool`, `withJobPool`/`closeJobPool`, `Control/Concurrent/JobPool.hs`:69-109). At a clean end the job makes the end-of-run `UnexpectedIngress` check for a `StartEagerly` direction, marks the direction idle and pushes the action's remainder back (`IngressQueue.push_back`, `pushBackIngressQueue`, `Types.hs`:400-405): the driver's trailing bytes (`ProtocolRunner.trailing`, `runPeerWithLimits`'s `Maybe bytes`) and any SDUs the run did not reach, in front of the queue and counted in its length. A run that throws fails the mux (`MiniProtocolException`, `Mux.hs`:614-621); when the mux stops or fails the runs still going are cancelled, oldest first and each waited for, before any channel closes, and their completions answer `MuxShutdown` (`Shutdown`). That includes a run cancelled before its first step, whose body and handlers never run: a done callback on the job's task answers its empty completion, as `completionAction` answers from the mux status rather than from the job (`Mux.hs`:992-1003). Every N2N responder (`launch_responder_bundle`) and every N2C responder (`_n2c_responder`) runs this way. Two parts of the job are not ported: it does not wait for its Wanton to drain before it marks the direction idle (`Mux.hs`:386), so a restart can begin while the last reply is still queued (the bytes keep their order on the wire); and a run cancelled from outside the mux kills its direction (`StatusKilled`, its ingress dropped) but does not end the mux (`CmdMiniProtocolKilled`, `Mux.hs`:397-436). Nothing outside the pool holds a run's task, so neither has an observed case. The initiators still run outside the job pool, each on an app thread of its connection's `InitiatorConnection` (`node/n2n_connection.py`, the node's only outbound runner since the M7.7.12c cutover, with its own `closeJobPool` order), and are registered `StartOnDemand`: their move to `StartEagerly` and the job pool is M7.7.3;
- a caller that still runs a mini-protocol in a task of its own (the initiators above) is not cancelled by the mux. For it, closing a channel (which `Multiplexer.run` and `Multiplexer.close` do to every channel, after the job pool) wakes a `send` blocked at the 0x3ffff soft limit, and it raises `MuxClosedError`, so the send never outlives the mux, as in Haskell, where the `retry` (`Mux.hs`:887-893) runs inside the cancelled job;
- `Multiplexer.close` cancels the muxer and the demuxer at once, before it closes the job pool. Haskell's monitor stops the mini-protocol jobs first, then waits up to 2 s for the egress queue to drain before the job pool stops the muxer, on `Mux.stop` and on a killed mini-protocol alike (`monitor`'s `CmdShutdown` branch and `miniProtocolKilled`, `network-mux/src/Network/Mux.hs`:547-556, 730-742). The initiator runner is not affected: it closes the mux on the mux loop after the muxer has taken what the apps sent, so keep-alive's last `MsgDone` reaches the peer (M7.7.12e). A muxer blocked in a socket `drain` when the close comes can still drop a demand queued behind it, where Haskell would let it drain;
- `recv` returns one SDU payload per call rather than all queued bytes at once. The byte count is Haskell's: the first read of a batch empties the counter, as `takeIngressQueue` does;
- a peer close or a socket error ends `Multiplexer.run` normally, whether or not a protocol runs;
- no SDU read or write timeouts, and no failure counters;
- the ingress limit is set per channel when it is registered. Since M7.7.4a the node-to-node registrations (`node/inbound_server.py`, and `node/static_peers.py` since M7.7.12c) set the `nodeToNodeProtocols` budgets (`cardano-diffusion/lib/Cardano/Network/NodeToNode.hs`:337-538) through `network/node_to_node.py`; since M7.7.12c the outbound block-fetch initiator has its budget too (see "the block-fetch client ran without Haskell's initiator budget"). A budget of 0 still means unlimited, the mux's default for a registration that names none (`ingress.py`, `mux.add_protocol`); the node-to-client registrations set none yet.

**Implications:** a node-to-node peer that floods a mini-protocol past its budget is disconnected, as by Haskell; the keep-alive flood's strict xfail was deleted by M7.7.4a. A stalled peer is not dropped. A peer that leaves mid-protocol is cleaned up like a normal close, so the connection still ends, but it is not counted as a failure. Valid traffic is unaffected: the bytes on the wire, the SDU order and the teardown on bad SDUs match Haskell.

**Status:** open. The on-demand start of responders is repaired in M7.7.4c (VNODE-460). The job pool (`withJobPool`), the end-of-run `UnexpectedIngress` check and the push-back of the remainder are repaired in M7.7.4d (VNODE-460) for every responder, N2N and N2C (`packages/vibe-core/tests/multiplexer/test_mini_protocol_job.py`, `packages/vibe-cardano/tests/node/test_responder_push_back.py`, and the N2C push-back cases of `packages/vibe-cardano/tests/network/n2c/test_n2c_server_cutover.py`); the initiators' `StartEagerly` and their move onto the job pool stay with M7.7.3 (VNODE-452); the M7.7.12c cutover did not change them. The node-to-node ingress budgets are set since M7.7.4a (VNODE-671). The SDU timeouts and the treatment of a peer close are for the connection-manager work (NET-15). Devnet verification of the M7.7.2 part is pending: the pcap check (`tests/conformance/network_oracle/pcap_sdus.py`), a message over 65,535 bytes to a Haskell 11.2.4 node, and the teardown vectors (`tests/conformance/network_oracle/capture_mux_teardown.py`).

**Discovered during:** M7.7.2 mux egress and ingress (VNODE-446).

## Networking — the block-fetch client drops a `MsgNoBlocks` range and an undecodable block (LIVE-1, LIVE-10)

**Spec reference:** Haskell: ouroboros-network f4bf3dd0. `MsgNoBlocks` runs `rejectedFetchBatch` (`ouroboros-network/lib/Ouroboros/Network/BlockFetch/Client.hs:210-215`, `BlockFetch/ClientState.hs:658-694`), which takes the range's headers out of the peer's in-flight set, so the fetch decision may ask for them again. `MsgBlock` is decoded with the block decoder in `BFStreaming` (`protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Codec.hs:122-123`). A failure is the driver's `DecoderFailure` (`framework/lib/Ouroboros/Network/Driver/Limits.hs:139`), which ends the client and the connection (network-mux `Mux.hs:607-621`), and `bracketFetchClient` drops the dead client's in-flight state (`BlockFetch/ClientRegistry.hs:155-201`).

**Era:** all

**Spec says:** the block-fetch spec defines `MsgNoBlocks` as the server's answer for a range it does not have; what the client does next is the fetch logic's choice.

**Haskell does:** a range answered with `MsgNoBlocks` is no longer in flight for that peer, and the decision logic fetches it again, from this or another peer. A block that does not decode fails the peer's connection, and its in-flight blocks are fetched again from elsewhere.

**Delta:** before M7.7.4a, `node/peer_manager.py` did not pass `on_no_blocks` to `run_block_fetch_pipelined`. The range stayed in the peer's in-flight list with nothing on the wire, so it was never fetched again (LIVE-1, the live stall). The shared processor decoded each block after it left the connection, so a block that failed to decode was logged and dropped. The peer kept the connection and its range was lost (LIVE-10). From M7.7.4a to M7.7.12c, `_RangeTracker.on_no_blocks` took the range out of the peer's in-flight list and put it back on the shared range queue, and `_DecodingBlockSink` decoded each block on the connection that fetched it and raised `DecoderFailure` on failure, so the connection failed and `on_peer_disconnect` put its in-flight ranges back. That path had no fetch decision: a range went back to a shared queue that any peer could take, not to a decision that knows which peers have the blocks, and a Byron or Dijkstra block was logged and dropped. Since M7.7.12c the ported client and decision do what Haskell does (Status).

**Implications:** the tip no longer freezes on a `MsgNoBlocks`, and an undecodable block costs its peer the connection. A range answered with `MsgNoBlocks` is asked again when the decision picks those blocks again, from this or another peer, as in Haskell.

**Status:** closed at M7.7.12c (VNODE-567) on the ported client. Devnet: LIVE-1 verified (C2 follow-up battery, re-cut b4331cfc: 200 bulk-sync ranges, no duplicate request, one peer fetching at a time). LIVE-10 not observed: no peer answered `MsgNoBlocks` during the run, so the step was void; a forcing injector case is a follow-up on VNODE-567 (M7.3.8). The node fetches through `network/blockfetch_client.py` under the M7.7.10 decision: `MsgNoBlocks` runs `rejected_fetch_batch` (`rejectedFetchBatch`), so the range leaves the peer's in-flight set and the decision may ask for it again from any peer whose candidate has it; a block that does not decode is the codec's `DecoderFailure`, which ends the client and its connection, and the fetch-client registry drops the dead client's in-flight state. `_RangeTracker`, `_DecodingBlockSink` and the shared queues are deleted with `PeerManager`. The history: interim repair in M7.7.4a (VNODE-671) on the legacy path. A Byron block is now checked as Haskell checks it, but Byron is not supported node-wide (see "Byron blocks" below).

**Discovered during:** live preview sync (LIVE-1); M7 card comments (LIVE-10).

---

## Networking — the block-fetch client ran without Haskell's initiator budget

**Spec reference:** Haskell: `blockFetchProtocolLimits` (ouroboros-network f4bf3dd0, `cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:383-405`) gives the block-fetch initiator 23,083,962 bytes at the default parameters. The fetch decision keeps a peer's bytes in flight between watermarks of at least 192 KiB and 384 KiB, scaled up by the peer's measured bandwidth (`calculatePeerFetchInFlightLimits`, `ouroboros-network/lib/Ouroboros/Network/BlockFetch/DeltaQ.hs:82-138`), and at most `blockFetchPipeliningMax` (100) requests.

**Era:** all

**Spec says:** nothing on ingress budgets; they are an implementation choice of the mux.

**Haskell does:** the block-fetch initiator budget is never reached by an honest peer, because the client never has more than a few MiB in flight. A responder that sends more than was asked is `IngressQueueOverRun`.

**Delta:** before M7.7.12c, vibe's interim fetch client (`run_block_fetch_pipelined` via `_run_peer_block_fetch`) kept up to 20 ranges of up to 500 blocks in flight, with no byte watermark. When the block processor fell behind, the requested blocks waited in the channel's ingress queue: 10,000 blocks of 2.3 KB on average already fill the 23 MB budget (an estimate from the client's limits, not a measurement). So `PeerManager._connect_peer` registered every budget of `node_to_node_protocols` except the outbound block-fetch initiator, which stayed unlimited (`max_ingress_size = 0`). Every other direction, including block-fetch on inbound connections, where vibe never requests blocks, had the Haskell budget. The chain-sync client's pipeline was cut to `chainSyncPipeliningHighMark` (300) so that its budget can apply.

**Implications:** until M7.7.12c, a malicious responder on an outbound connection could stream more block-fetch data than vibe asked for without the connection failing; its bytes stayed queued in memory until the connection ended. Since the cutover it gets `IngressQueueOverRun`, as from Haskell. Honest peers were never affected.

**Status:** closed at M7.7.12c (VNODE-567). The fetch decision (M7.7.10) bounds each peer's bytes in flight by the watermarks, and `StaticPeerConnector` registers every budget of `node_to_node_protocols` with no override, so the outbound block-fetch initiator has Haskell's 23,083,962 bytes (`test_outbound_n2n_connection.py`; the cutover gate `packages/vibe-cardano/tests/network/test_n2n_cutover_manifest.py` fails on any `max_ingress_size = 0` in product code). The history: kept by Elder (2026-12-24) until the decision was wired in. Devnet check: the bytes in flight stay within the watermarks with the budget on.

**Discovered during:** M7.7.4a (VNODE-671), while setting the budgets.

---

## Networking — the handshake channel stays registered, and initiators start on demand

**Spec reference:** Haskell: the connection handler runs the handshake on the bearer before the mux exists, then builds the mux from `mkMiniProtocolInfos` of the negotiated bundle only (ouroboros-network f4bf3dd0, `framework/lib/Ouroboros/Network/ConnectionHandler.hs:380-385, 455-458`). Initiators are `StartEagerly` (framework `Mux.hs:314-317`).

**Era:** all

**Spec says:** the handshake runs first, then the agreed mini-protocols.

**Haskell does:** after the handshake, mini-protocol 0 is not in the mux, so an SDU on it is `UnknownMiniProtocol 0`. An eagerly started initiator that receives data while it is not running is `UnexpectedIngress`.

**Delta:** vibe's runners do not mark a channel running, so the initiators are registered `StartOnDemand`, which queues their ingress. Until M7.7.4b vibe also ran the handshake on mux channel 0 and kept that channel registered, with no budget, after the handshake.

**Implications:** an unexpected reply to an idle initiator is queued, not `UnexpectedIngress`.

**Status:** since M7.7.4c (VNODE-460) the responders start by `miniProtocolStart` through `MiniProtocolChannel.start`; the initiators are still registered `StartOnDemand` and do not start through it (M7.7.3, VNODE-452). Since M7.7.4d the mux's job makes the end-of-run `UnexpectedIngress` check for a `StartEagerly` direction (`MiniProtocolChannel.run_mini_protocol`, `Mux.hs`:374-380), so it is in place for the initiators' move to `StartEagerly`, which is M7.7.3 with the m7.7.12c cutover. The handshake half is repaired in M7.7.4b (VNODE-691) and verified on the devnet (2026-12-25: the 31 raw proposals match a live 11.2.4 node byte for byte, `tests/conformance/vectors/network/n2n_handshake.json`; both N2N directions with two 11.2.4 nodes for an hour with no handshake error; the mux-teardown recapture, `tests/conformance/network_oracle/vectors/mux_teardown.json`). Both N2N entry points (`run_n2n_server` and, since M7.7.12c, `StaticPeerConnector`'s connect in `node/static_peers.py`) run the handshake on the bearer (`network/handshake/server.py` `run_n2n_handshake_server`, `network/handshake/client.py` `run_n2n_handshake_client_on_bearer`) and build the mux only after an agreed version, so an SDU on protocol 0 is `UnknownMiniProtocol 0` (`handshake-after-handshake` in `tests/conformance/network_oracle/mux_peer.py`; `packages/vibe-cardano/tests/network/n2n/test_n2n_handshake_on_bearer.py`). The start modes are still open; they come with the protocol runner, M7.7.3 (VNODE-452).

**Discovered during:** M7.7.4a (VNODE-671).

---

## Networking — peer-sharing IPv4 addresses were byte-reversed and the peer list framed definite-length

**Spec reference:** `peerAddress = [0, base.word32, portNumber] / [1, base.word32, base.word32, base.word32, base.word32, portNumber]`, `peerAddresses = [* peerAddress]` (ouroboros-network f4bf3dd0, `cardano-diffusion/protocols/cddl/specs/peer-sharing-v14.cddl`). Haskell: `encodeRemoteAddress`/`decodeRemoteAddress` (`ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/PeerSharing/Codec.hs:29-65`) and `codecPeerSharing` with `encodeListWith` (`ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/PeerSharing/Codec.hs:50-53, 81-84`).

**Era:** all (N2N V14 onwards)

**Spec says:** an IPv4 peer is a `word32` and a port; the list is any CBOR array. The CDDL does not fix a byte order, and both list encodings are valid.

**Haskell does:** writes the `HostAddress` of `SockAddrInet` with `encodeWord32`. `HostAddress` is the address bytes in network order read as a host-order `Word32`, so on the little-endian hosts the node runs on, 127.0.0.1 is `0x0100007f`. IPv6 writes the four `HostAddress6` words, each four address bytes big-endian. A non-empty list is written indefinite-length, an empty one as `80`. The decoders read with `decodeListLen`, `decodeWord32` and `decodeWord16`, so they reject an indefinite address list, a bignum and an out-of-range word.

**Delta:** `network/peersharing.py` packed IPv4 with `struct` `'!I'` both ways, so every IPv4 address was byte-reversed in both directions (LIVE-5, NET-16). It wrote the peer list definite-length, decoded `cbor2` objects (accepting bignums, an indefinite address list and ports above 65535), and its `inet_aton` encoder also accepted shorthand forms such as `127.1`. The client truncated a reply with more peers than requested; Haskell's `peerSharingClient` throws `PeerSharingProtocolViolation` (`ouroboros-network/lib/Ouroboros/Network/PeerSharing.hs:126-130`). A topology hostname in the peer registry made the encoder fail and stopped the peer-sharing responder.

**Implications:** a Haskell node asking vibe-node for peers got wrong addresses, and the addresses vibe-node learned were wrong too. It does not change block or transaction validity.

**Status:** repaired in M7.7.5a (VNODE-653); devnet verification pending. Both codecs are ported token by token onto `binary.Encoder`/`binary.CborReader`. vibe writes the little-endian word on every host. Haskell's own output depends on its host's byte order, so a Haskell node on a big-endian host would write network order; no supported platform is big-endian. The server leaves out entries that are not IP literals (Haskell's server can only hold `SockAddr`s). The 7 strict xfails in `tests/conformance/divergences/network.toml` pass against the sidecar's Haskell-encoded vectors and are deleted. Since M7.7.5f the responder shares only what Haskell's does (advertised, connected successfully, fail count 0; gap entry "the known peers are fed by the interim peer manager's connection events"), and inbound connections answer from the same node-wide state as outbound ones. Since M7.7.5b both protocols run on the shared driver, which enforces `byteLimitsKeepAlive` and `byteLimitsPeerSharing` and fails a wrong token as soon as it arrives; devnet verification is still pending.

**Discovered during:** fidelity review (NET-16), the preview deployment (LIVE-5), and the m7.0.5 CDDL lane.

---

## Networking — peer-sharing decoders and leftover bytes

**Spec reference:** Haskell: `codecPeerSharing.decodeMsg` (`ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/PeerSharing/Codec.hs:62-63`) and `decodeRemoteAddress` (`ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/PeerSharing/Codec.hs:51`) begin with `_ <- CBOR.decodeListLen`; the typed-protocols driver keeps what a decoder leaves unread as the start of the next message (`mkCodecCborLazyBS`).

**Era:** all (N2N V14 onwards)

**Spec says:** each message is one CBOR array of the listed shape.

**Haskell does:** reads the fields the key calls for, whatever list length was declared. `81 00 05` (a one-element list, then the amount) decodes as `MsgShareRequest 5`. In `83 00 05 81 02`, `MsgShareRequest 5` is followed by `MsgDone`, because the declared third element is left for the next decode.

**Delta:** `vibe.cardano.network.peersharing.decode_message` also ignored the declared lengths, so on a whole buffer `81 00 05` decoded as Haskell decodes it. But `ProtocolRunner` framed the stream by CBOR items, not by what the decoder consumed. It handed the codec `81 00` alone, which failed, and it treated `83 00 05 81 02` as one item, which `decode_message` rejected for its leftover bytes. `80 02` (`MsgDone`) failed too. Keep-alive is not affected: `codecKeepAlive_v2` checks the length (`Codec.hs:63-72`), so its decoder always ends where its item ends.

**Implications:** only a peer that sends malformed peer-sharing messages saw a difference: vibe disconnected where Haskell reads on. Haskell nodes never send such bytes.

**Status:** repaired in M7.7.5b. The driver frames peer sharing by decoder: `PeerSharingCodec.frames_by_decoder` makes `ChannelReader` end each message with `CborHeadStream` (`vibe.core.protocols.cbor_framing`) at the last head of `peer_sharing_prefix_check`, the head-by-head port of `decodeMsg` and `decodeListWith decodeRemoteAddress`. The bytes after it stay buffered as the start of the next message, as `DecodeDone x trailing` leaves them (`ouroboros-network/framework/lib/Ouroboros/Network/Driver/Limits.hs:325-328`). Every other protocol keeps item framing. The residual, trailing bytes left when a run ends (`82 02 00`: `MsgDone`, then `00`), is repaired in M7.7.4d: the run returns them, its mux job pushes them back (`pushBackIngressQueue`, network-mux `Network/Mux.hs:390-393`), and the restarted responder fails on `00` and closes the connection, as Haskell's does (`test_peer_sharing_done_then_garbage_fails_the_connection_as_haskell` in `packages/vibe-cardano/tests/node/test_responder_push_back.py`). The live check, the `--raw-request-hex` rows of `infra/ledger-oracle/scripts/n2n_peer_sharing_capture.py`, waits for a devnet run. Since M7.7.5d (NET-16) the prefix check also fails a list length above 2^63-1 at its head (the message's, the peer list's and each address's `decodeListLen`/`decodeListLenOrIndef`), as cborg does when it reads the length into an `Int` (oracle row `list-len-too-big`, `packages/vibe-cardano/tests/binary/golden/primitive_decoders.oracle.jsonl`). Before, `cbor_prefix.decode_list_len` took any `Word64`, so `9b 80 ..` in `StIdle` waited for more bytes where Haskell fails at once.

**Discovered during:** M7.7.5a (VNODE-653), porting `decodeMsg`.

---

## Networking — the keep-alive responder starts its StClient timer on demand

**Spec reference:** Haskell: `timeLimitsKeepAlive` (`ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/KeepAlive/Codec.hs:108-116`, StClient `Just 97`), applied by `runPeerWithLimits` inside the protocol thread; the keep-alive responder is `StartOnDemandAny` (`cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:318-321`, `ouroboros-network/framework/lib/Ouroboros/Network/Mux.hs:314-317`); the mux forks an on-demand thread only once ingress data arrives (`network-mux/src/Network/Mux.hs:592-605, 750-770`), and the inbound governor restarts a finished responder the same way (`ouroboros-network/framework/lib/Ouroboros/Network/InboundGovernor.hs:466`).

**Era:** all

**Spec says:** the keep-alive state machine and its per-state limits; the spec does not say when the responder's clock starts.

**Haskell does:** an inbound or duplex connection on which no responder data has arrived runs no keep-alive thread and so no 97 s timer. The thread, and its timer, start on the first ingress data for keep-alive or for any other `StartOnDemand` responder (chain-sync, block-fetch, tx-submission, peer-sharing). After `MsgDone` the responder is restarted on demand and is idle again.

**Delta:** the M7.7.5a runner first armed the 97 s limit on its very first wait and again on every restart, so an idle or restarted responder raised `ExceededTimeLimit` after 97 s and was gone while the connection stayed open. A Haskell peer that later promoted the connection to warm got no echo and timed out after 60 s. M7.7.5a made `run_keep_alive_server` wait for the first message of each run with no limit, a stand-in for the on-demand start that started the clock only on keep-alive's own first message. Since M7.7.4c the mux starts the keep-alive run `StartOnDemandAny` (`MiniProtocolChannel.start`): on its own first ping or when any `StartOnDemand` responder of the connection starts, and `run_keep_alive_server` applies StClient from its first wait, as `aKeepAliveServer` under `runPeerWithLimits` does (ouroboros-consensus 88ae3dbc, `Ouroboros/Consensus/Network/NodeToNode.hs:1113-1127`). vibe is no longer more lenient there.

**Implications:** without the fix, an idle duplex connection lost its keep-alive responder and Haskell then dropped the connection, which breaks the devnet criterion of zero keep-alive timeouts. A peer that sends other responder traffic but no keep-alive ping for 97 s is now disconnected, as by Haskell; Haskell's own keep-alive client pings as soon as it starts. One residual: a responder vibe does not run (no chain DB, or no mempool, as on the outbound duplex side) has no waiter, so its data does not start keep-alive, where Haskell's would.

**Status:** repaired in M7.7.5a (VNODE-653); the on-demand start, and with it the StClient clock on other responders' data, in M7.7.4c (VNODE-460). Devnet verification pending (no keep-alive `ExceededTimeLimit StClient` against two Haskell 11.2.4 nodes over a 70-minute `n2n_both_ways.sh` run). A responder timeout now fails the whole connection, as any mini-protocol failure does (`run_miniprotocol`, M7.7.3; network-mux `Mux.hs:607-621`).

**Discovered during:** M7.7.5a (VNODE-653) adversarial review.

---

## Networking — topology file: aeson's JSON syntax error texts

**Spec reference:** none. Haskell: `readTopologyFile` (`cardano-node/src/Cardano/Node/Configuration/TopologyP2P.hs:59-61`, `first handlerJSON (eitherDecode bs)`), whose syntax errors come from aeson's own parser.

**Era:** all (node start-up)

**Spec says:** nothing.

**Haskell does:** a `topology.json` that is not JSON is refused with `handlerJSON`'s text followed by aeson's parser message: measured on 11.2.4, `Unexpected end-of-input, expecting JSON value or ]`, `Unexpected ",}", expecting key literal`, `Unexpected "NaN}", expecting JSON value`, `Unexpected end-of-input, expecting JSON value`, `Trailing garbage`, and `Cannot decode input: Data.Text.Internal.Encoding.decodeUtf8: Invalid UTF-8 stream` (tests/conformance/vectors/node/topology/network_config.json).

**Delta:** `vibe.cardano.node.topology.read_topology_file` refuses the same files with the same `handlerJSON` text. It ports the empty-input, trailing-garbage and invalid-UTF-8 messages. Any other syntax error ends with Python's `json` message (`Expecting value: line 1 column 17 (char 16)`). A file with invalid UTF-8 always gets the UTF-8 message, even where aeson would first report a syntax error earlier in the file. Every error in a well-formed file that does not decode (missing key, wrong type, bad address, bad valency) matches aeson's text and path exactly: 47 of the 50 recorded refusals match character for character.

**Implications:** start-up only. The node refuses exactly the files Haskell refuses, and only the explanatory tail differs. The three cases are strict xfails (`tests/conformance/divergences/runtime.toml`, `test_refusal_matches_haskell[syntax-*]`). This is the same unported parser as [Genesis files: JSON syntax error messages](../gap-analysis.md#genesis-files-json-syntax-error-messages).

**Status:** kept. Porting aeson's parser messages in `vibe.cardano.ledger.core._aeson` is M7.2.10c (VNODE-677), which closes both entries.

**Discovered during:** M7.2.10a (VNODE-665).

---

## Networking — the chain-sync client finds its intersection with Fibonacci offsets in one message, not a binary search

**Spec reference:** Ouroboros network specification, Chain-Sync mini-protocol, "Consumer starts with an arbitrary fork" (ouroboros-network f4bf3dd0, `docs/network-spec/miniprotocols.tex:1060-1083`); Haskell: `findIntersection` and `mkOffsets` (ouroboros-consensus 88ae3dbc, `Ouroboros/Consensus/MiniProtocol/ChainSync/Client.hs:1050-1081`, `2025-2049`).

**Era:** all

**Spec says:** the consumer should use a binary search, and can start with the points ⟨b, b-1, b-2, b-4, b-8, …⟩.

**Haskell does:** it sends one `MsgFindIntersect` per connection with `AF.selectPoints (mkOffsets k (AF.length ourFrag))` over the current chain: offsets 0, then the Fibonacci numbers below l = min k (length of the fragment), then l itself. For k = 2160 that is `[0,1,2,3,5,8,…,1597,2160]`, and an empty fragment gives `[0,0]`. With no common point it stops following the peer (`ForkTooDeep`) and does not search further.

**Delta:** the offsets are Fibonacci numbers, not powers of two. There is no second, narrowing `MsgFindIntersect`. The search is bounded at k, because a fork deeper than k can never be adopted.

**Implications:** the points a client offers are visible on the wire, so a byte differential against a Haskell node only matches if the offsets are Haskell's. vibe-node's `chainsync_client.mk_offsets` follows Haskell (test: the haddock table at `Client.hs:2034-2044`). The legacy `run_chain_sync` loop, which sent points computed once at startup (NET-14, LIVE-11), is deleted since M7.7.12c: every connection's client computes its points from the current chain when it intersects.

**Status:** fixed in m7.7.8 (VNODE-496) for the new client. The Haskell half ran on the devnet on 2026-12-25: `tests/conformance/vectors/network/chainsync_client_haskell.jsonl` (105 messages of a Haskell 11.2.4 client reconnecting to another, from a pcap) passes `tests/conformance/test_chainsync_client_devnet_vectors.py`. Its `MsgFindIntersect` re-encodes byte for byte through vibe's encoder, its points are at most `mkOffsets k k`, and its pipelining stays within 200/300. The new client is on the live path since M7.7.12c; the vibe half's capture (the vibe side of `infra/devnet/scripts/chainsync_pcap.sh`) is pending.

**Discovered during:** m7.7.8 (VNODE-496)

---

## Networking — the chain-sync client pipelines its requests

**Spec reference:** Ouroboros network specification, "Pipelining of Mini Protocols" (ouroboros-network f4bf3dd0, `docs/network-spec/miniprotocols.tex:2143-2150`); Haskell: `requestNext` (ouroboros-consensus 88ae3dbc, `Client.hs:1386-1443`), `pipelineDecisionLowHighMark` (ouroboros-network `protocols/lib/Ouroboros/Network/Protocol/ChainSync/PipelineDecision.hs:171-227`), with the marks set in cardano-diffusion `lib/Cardano/Network/NodeToNode.hs:218-221`.

**Era:** all

**Spec says:** "pipelining is used by the clients of all mini-protocols except Chain-Sync".

**Haskell does:** the consensus chain-sync client is a `ChainSyncClientPipelined`. It sends `MsgRequestNext` pipelined under `pipelineDecisionLowHighMark 200 300`: at most 300 in flight, and after reaching 300 it collects down to 200 before pipelining again. Once its candidate has caught up with the peer's tip it asks one at a time.

**Delta:** the spec sentence is out of date. The node-to-node chain-sync client has pipelined since the low/high-mark decision was added.

**Implications:** a peer sees bursts of up to 300 requests. vibe-node's `pipeline_decision.py` ports the decision with every branch tested. The new client applies it, and the devnet check counts the requests in flight in a pcap. The legacy loop's fixed `250 × peers` depth (NET-13) went with it at M7.7.12c.

**Status:** fixed in m7.7.8 (VNODE-496) for the new client. Haskell's side of the bounds is verified on the devnet (the entry above). vibe's client is on the live path since M7.7.12c; its devnet count is pending.

**Discovered during:** m7.7.8 (VNODE-496)

---

## Networking — `MsgFindIntersect` wrote its point list definite-length

**Spec reference:** chain-sync CDDL (`cardano-diffusion/protocols/cddl/specs/chain-sync.cddl`, `points = [ *point ]`); Haskell: `encodeChainSync`, `encodeList` (ouroboros-network f4bf3dd0, `protocols/lib/Ouroboros/Network/Protocol/ChainSync/Codec.hs:124-125, 204-207`).

**Era:** all

**Spec says:** a CBOR array of points. Either length encoding satisfies the CDDL.

**Haskell does:** `encodeList` writes `encodeListLen 0` for an empty list and otherwise `encodeListLenIndef`, the points and `encodeBreak`. So `[Origin]` is `82 04 9f 80 ff`. Its decoder accepts both forms.

**Delta:** `chainsync.encode_find_intersect` wrote every list definite (`82 04 81 80`).

**Implications:** a Haskell server decodes either form, so nothing broke. But the bytes differ from a Haskell client's, and the byte differential of the devnet check could never match. Elder's roll-in on VNODE-496 asked for Haskell's form.

**Status:** fixed in m7.7.8 (VNODE-496). Checked by `packages/vibe-cardano/tests/network/test_chainsync_find_intersect_encoding.py` (3 of its 5 tests failed on the old encoder) and by the CDDL sidecar (`tests/conformance/cddl/test_encode_network.py`). The live byte differential is pending.

**Discovered during:** m7.7.8 (VNODE-496)

---

## Networking — the chain-sync client ends quietly on a fork it can never adopt

**Spec reference:** Ouroboros network specification, "Implementation of the Chain Consumer" (ouroboros-network f4bf3dd0, `docs/network-spec/miniprotocols.tex:1089-1110`); Haskell: `ChainSyncClientResult` and `ChainSyncClientException` (ouroboros-consensus 88ae3dbc, `Client.hs:2191-2232`, `2270-2327`), `intersectFound` (`Client.hs:1086-1158`), `rollBackward` (`Client.hs:1529-1625`).

**Era:** all

**Spec says:** the consumer can detect inconsistent behaviour during the intersection phase. It does not say what the client then does. The m7.7.8 work item said the client "disconnects" on an unknown intersection or a rollback past its anchor.

**Haskell does:** four cases end the client gracefully. It drains the pipe, sends `MsgDone` and returns a result: `ForkTooDeep` (no common point), `RolledBackPastIntersection` (a rollback before the candidate's anchor), `NoMoreIntersection` (our own chain moved off the candidate) and `AskedToTerminate`. The connection and its other mini-protocols stay up (the haddock at `Client.hs:2191-2201`). An intersection that is not on our fragment (`InvalidIntersection`), an invalid or known-invalid header, a header from the far future, and the Genesis-only cases raise a `ChainSyncClientException`, and that disconnects.

**Delta:** the work item's wording was wrong. vibe-node follows Haskell.

**Implications:** a peer on an old fork keeps its block-fetch and tx-submission with us, as with a Haskell node. Tearing the connection down instead would show up as different connection behaviour on the devnet.

**Status:** done in m7.7.8 (VNODE-496) as Haskell does it. The adversarial devnet check (an unknown intersection, and a rollback beyond k against both clients) is pending.

**Discovered during:** m7.7.8 (VNODE-496)

---

## Networking — the m7.7.8 chain-sync client validates no header (the node's client since M7.7.12c; resolved in M7.7.13)

**Spec reference:** Haskell: `chainSyncClient` and `bracketChainSyncClient` (ouroboros-consensus 88ae3dbc, `Client.hs:342-497`, `856-993`), `checkKnownInvalid`, `checkTime` and `checkValid` (`Client.hs:1646-1962`), `invalidBlockRejector` (`Client.hs:2103-2163`); Praos mode with Genesis off: `Ouroboros/Consensus/Node/Genesis.hs:116-119` and `Ouroboros/Consensus/Node.hs:576-579` (no chain-sync jumping, no limit-on-patience bucket, `HistoricityCheck.noCheck`).

**Era:** all

**Spec says:** the consumer verifies each header with the ledger layer.

**Haskell does:** each `MsgRollForward` is checked against the invalid-block set and the clock, then validated against the forecast ledger view (`validateHeader`). A watcher thread also disconnects a peer whose candidate holds a block the ChainDB has since found invalid.

**Delta:** the new client calls these checks through a `HeaderChecks` interface. Its stand-in (`UnvalidatedHeaderChecks`) rejects nothing. It appends each header's tip to the header-state history and carries the chain-dependent state forward unvalidated. The invalid-block watcher is not ported. Chain-sync jumping and the limit-on-patience bucket are present only as Haskell's disabled stubs (`noJumping`, `noLoPBucket`), as a Praos-mode Haskell node runs them. Since the M7.7.12c cutover the node runs this client on every outbound connection (`n2n_apps.a_chain_sync_client`), with m7.7.12d's slot-time checks (`cardano_slot_time_header_checks`, the entry below) as its `HeaderChecks`; the legacy `chainsync_protocol.run_chain_sync`, with its startup-time points (NET-14) and fixed depth (NET-13), is deleted. The strict block and header decoders are registered at start-up by `run_node`, beside the Byron codecs, and again by the initiator codecs (`_cardano_codecs`).

**Implications:** since M7.7.12c the client is live with no header validation beyond the slot time. A header the ledger would reject is not refused at chain-sync: its block is fetched and judged by ChainSel's block validation, which punishes the fetching peer, where Haskell disconnects at the header. The tip vibe selects is unchanged, since an invalid block is never adopted; the peer is dropped later than Haskell drops it. m7.7.13 supplies the real `HeaderChecks`.

**Status:** resolved in M7.7.13 (VNODE-574; findings NET-5 and CPH-19). The node's `HeaderChecks` are `network/chainsync_header_checks.py`'s `ChainSyncHeaderChecks`, built by `cardano_chain_sync_header_checks` in `kernel_fetch.init_cardano_block_fetch_kernel`: `checkKnownInvalid` (`Client.hs:1652-1691`), the whole `checkTime` (`Client.hs:1712-1888`: `realHeaderInFutureCheck defaultClockSkew systemTime`, `projectLedgerView` with its forecast wait and the `TraceWaitingBeyondForecastHorizon` / `TraceAccessingForecastHorizon` events) and `checkValid`'s `validateHeader` (`Client.hs:1900-1933`, `HeaderError point err ourTip theirTip`). `bracket_chain_sync_client` runs the `invalidBlockRejector` watcher (`Client.hs:2103-2163`) as `withWatcher` does (`Client.hs:381-384`), and its `cschGDDKill` is thread-safe. The stand-in `UnvalidatedHeaderChecks` is a test fake (`vibe.cardano.testing.fakes.chainsync_header_checks`), and `SlotTimeHeaderChecks` is deleted. Evidence: `packages/vibe-cardano/tests/network/test_chainsync_header_checks.py` and `tests/conformance/consensus/test_chainsync_header_checks_devnet.py` (the replay gate: the 161 Haskell-forged devnet headers, zero false rejections). The deviations that remain are the entries below. The history before M7.7.13: the wiring half is closed at M7.7.12c (VNODE-567): the node runs the client, the legacy loop and the peer-manager callbacks are deleted, and the strict decoders are registered in production. The history: m7.7.12b wires the client into the per-peer initiator app `aChainSyncClient` (`node/n2n_apps.py`), inside `bracketSyncWithFetchClient` and `bracketChainSyncClient` as Haskell runs it, tested end to end over the real ChainSel (`tests/node/test_n2n_apps.py`). That was a library until the m7.7.12c cutover. The stand-in `UnvalidatedHeaderChecks` gives no slot time, and the block-fetch client needs one for every block (`headerForgeUTCTime`, CI:295-298), so the cutover needs m7.7.13's checks or a slot-time stand-in. m7.7.12d builds that stand-in (`network/chainsync_slot_time.py`, `SlotTimeHeaderChecks`): `mkHeaderWithTime` over the hard fork summary of the intersection's ledger (`getPastLedger`), checked against the 3.17a era-history vectors (`tests/conformance/consensus/test_chainsync_slot_time_vectors.py`), and the end-to-end tests now use it over the harness's real `getPastLedger`.

**Discovered during:** m7.7.8 (VNODE-496)

---

## Networking — the chain-sync client's slot time does not wait past the horizon (resolved in M7.7.12c and M7.7.13)

**Spec reference:** Haskell: `checkTime`'s `readLedgerState` (ouroboros-consensus 88ae3dbc, `MiniProtocol/ChainSync/Client.hs:1786-1830`), `checkPreferTheirsOverOurs` (`:1840-1862`), `judgeHeaderArrival` (`Client/InFutureCheck.hs:147-153`), `mkHeaderWithTime` (`HeaderValidation.hs:649-668`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** the client reads the ledger state at the most recent intersection (`getPastLedger`), and judges the header's arrival against that state's hard fork summary. When the summary cannot place the header's slot (`PastHorizon`), it runs `checkPreferTheirsOverOurs` (`CandidateTooSparse` when our selection already beats their fragment) and `retry`s: it waits until the selection moves and the intersection's ledger can place the slot.

**Delta:** none left for the slot time. m7.7.12d's `SlotTimeHeaderChecks` computed the same slot time but did not wait: `PastHorizonException` ended the connection. With the M7.7.12c cutover that made the live node redial several times per catch-up. In the two-node loopback, the drops at slots 505, 1023 and 1519 turned a 109-block devnet sync into about a minute of redial waits. Since M7.7.12c, `check_time` (`network/chainsync_slot_time.py`) does what `readLedgerState` does on `PastHorizon`. It runs `checkPreferTheirsOverOurs` with `preferAnchoredCandidate` of the Cardano chain order (`node/kernel_fetch.py`, `_prefer_theirs_over_ours`), then blocks in a `vibe.core.stm` `retry` on `getCurrentChain`. That `retry` wakes when our selection changes, and a registry `throwTo` interrupts it (the chain-sync app's loop runs masked). It then re-runs `intersectsWithCurrentChain`. The two reads are plain calls rather than one transaction, and the missing-ledger case re-runs the intersection, as before. The in-future judgement and the ledger view's forecast wait (`projectLedgerView`, `TraceWaitingBeyondForecastHorizon`) are still M7.7.13's.

**Implications:** a peer whose headers run past the safe zone of our selection keeps its connection and is waited for, as by Haskell. `tests/node/test_two_node_loopback.py` checks that each server is dialled once and that no `PastHorizon` line appears; the 109-block sync takes about 6 s. `tests/conformance/consensus/test_chainsync_slot_time_vectors.py` checks the wait, the `CandidateTooSparse` disconnect and the `retry` on `getCurrentChain`.

**Status:** closed for the slot time (M7.7.12c, VNODE-567) and for the ledger view's forecast wait (M7.7.13, VNODE-574: `projectLedgerView`, `Client.hs:1867-1884`, waits in the same `readLedgerState` and traces `TraceWaitingBeyondForecastHorizon` and `TraceAccessingForecastHorizon`, `Client.hs:1726-1738`). The slot time is now the onset `judgeHeaderArrival` gives (`realHeaderInFutureCheck`), and the two reads are the entry below.

**Discovered during:** m7.7.12d (VNODE-756)

---

## Networking — `readLedgerState` reads the intersection and the past ledger in two steps

**Spec reference:** Haskell: `readLedgerStateHelper` (ouroboros-consensus 88ae3dbc, `MiniProtocol/ChainSync/Client.hs:1800-1825`), the `error` "intersection not within last k blocks" (`:1810-1819`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** one STM transaction runs `intersectsWithCurrentChain` and `getPastLedger mostRecentIntersection`. The ledger at the intersection it has just found is always in the LedgerDB's window, so a missing ledger is a bug, and the client calls `error`.

**Delta:** vibe's ChainDB state is not in STM `TVar`s, so the first read is two lock-free calls (`ChainSyncHeaderChecks._read_ledger_state`, `network/chainsync_header_checks.py`). They can straddle a selection change, and an unchanged chain proves nothing: `switch_to` publishes the new LedgerDB sequence before it writes `cdbChain` (`ledger_db/v2/publish.py`, then the on-commit `publish` in `chain_db/chain_sel.py`), and `getPastLedger` cuts that sequence by the length of the chain it reads. For a moment a lock-free reader sees the old chain with the new ledger, and the ledger at an intersection that is still on the old chain is gone. In Haskell `switchTo` writes `cdbChain` and commits the LedgerDB in one `atomically` (`Storage/ChainDB/Impl/ChainSel.hs:907-935`), so its client never sees that. When the lock-free read finds no ledger, vibe re-runs `intersectsWithCurrentChain` and `getPastLedger` under the ChainDB's `cdbChain` lock (`ChainDbRecord.chain_lock`), which `switch_to` holds across both writes. That re-read is one selection, as Haskell's transaction is: it goes on with `NoLongerIntersects` or with the intersection's ledger. Only a ledger missing there raises Haskell's error (`RuntimeError`).

**Implications:** no verdict changes. The client sees the state Haskell's transaction would have seen, one read later. Until the M7.7.13 review the re-read took no lock, and a fork switch, or an extension that moved our fragment's anchor past the intersection, could end the client with the `RuntimeError` where Haskell keeps the connection. `tests/conformance/consensus/test_chainsync_slot_time_vectors.py` checks the three cases, and `packages/vibe-cardano/tests/storage/chain_db/test_chain_var_stm.py` runs the read on another thread inside a real ChainDB's fork switch, with and without the lock.

**Discovered during:** m7.7.12d (VNODE-756); kept in M7.7.13 (VNODE-574); the lock-free re-read found by the M7.7.13 review

---

## Networking — the chain-sync client's `throwTo` is a task cancel, and the watcher wraps its exception under the thread's label

**Spec reference:** Haskell: `bracketChainSyncClient` (ouroboros-consensus 88ae3dbc, `MiniProtocol/ChainSync/Client.hs:342-497`): `withWatcher "ChainSync.Client.rejectInvalidBlocks"` (`:381-384`), `cschGDDKill = throwTo tid DensityTooLow` (`:418-435`); `withWatcher` and `link` (`Util/STM.hs`, io-classes `MonadAsync`); `consensusRethrowPolicy` (`Node/RethrowPolicy.hs:117-122`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** the client is a thread. The GDD kills it with `throwTo tid DensityTooLow`. The invalid-block watcher runs in an `async` linked to it, so the watcher's `InvalidBlock` arrives in the client as `ExceptionInLinkedThread (show threadId) (InvalidBlock ...)`. Both interrupt the client wherever it blocks, a `retry` included. The rethrow policy looks through `ExceptionInLinkedThread`, so either way the peer is shut down (`theyBuggyOrEvil`).

**Delta:** vibe's client is an asyncio coroutine on its own OS thread, so a foreign thread cannot raise inside it. `vibe.core.resource_registry.AsyncThrowTarget` records the exception and cancels the client's task, from any thread (`call_soon_threadsafe`). `bracket_chain_sync_client` then raises the recorded exception in place of the `CancelledError`. Every wait in the checks is an `await`, so the cancel lands there too: the `retry` on our chain runs in a helper thread that a stop `TVar` ends (`wait_for_our_chain_to_move`), and the Chronos delay is `asyncio.sleep`. The watcher is an OS thread (`with_watcher_async`) whose failure is thrown in the same way, as `ExceptionInLinkedThread("ChainSync.Client.rejectInvalidBlocks", InvalidBlock ...)`. The label is the thread's name, where Haskell shows the thread id. `ExceptionInLinkedThread` is a `SystemExit` in vibe, so asyncio re-raises it through the client's event loop (`asyncio_run`), not into an awaiting task. The client's thread ends with it, and `static_peers.shuts_down_node` and the connection runner unwrap it as Haskell's policy does.

**Implications:** the same peers are disconnected for the same reasons, and the traces show the same `TraceException (InvalidBlock ...)`. Only the label of the wrapper differs, which no verdict reads. `packages/vibe-cardano/tests/network/test_chainsync_header_checks.py` checks the watcher with and without pipelining, and `cschGDDKill` from another thread.

**Discovered during:** M7.7.13 (VNODE-574)

---

## Networking — `cdbInvalid` is not an STM variable, so adding an invalid block wakes the watchers by hand

**Spec reference:** Haskell: `cdbInvalid :: StrictTVar m (WithFingerprint (InvalidBlocks blk))` (ouroboros-consensus 88ae3dbc, `Storage/ChainDB/Impl/Types.hs`), `addInvalidBlock` in `ChainSel.hs:1365-1370`; `invalidBlockRejector`'s `wReader = getIsInvalidBlock` (`MiniProtocol/ChainSync/Client.hs:2120-2126`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** every chain-sync client's watcher blocks in `atomically` on `cdbInvalid`'s fingerprint. ChainSel's `modifyTVar` wakes them all at once.

**Delta:** vibe's `cdb_invalid` is a `chain_sel_types.Var`, a locked cell outside `vibe.core.stm`. A blocked `vibe.core.stm` transaction re-checks every second (`_retry_cond.wait(timeout=1.0)`), so on its own a watcher would see a new invalid block up to 1 s late. `chain_sel._add_invalid_block` calls `vibe.core.stm.wake_retrying()` after the change, which wakes them at once, as Haskell's commit does.

**Implications:** none on verdicts. Without the wake, a peer serving a chain through a block found invalid would be disconnected up to 1 s later than Haskell disconnects it. The 1 s re-check stays as the fallback.

**Discovered during:** M7.7.13 (VNODE-574)

---

## Networking — chain-sync headers of eras whose header checks are not ported end the connection

**Spec reference:** Haskell: `validateHeader` of the hard fork protocol (ouroboros-consensus 88ae3dbc, `HardFork/Combinator/Protocol.hs`), Byron's PBFT and Shelley-to-Alonzo's TPraos `updateChainDepState`; the cross-era forecast (`HardFork/Combinator/Ledger.hs:534-620`).

**Era:** Byron, Shelley, Allegra, Mary, Alonzo, and an era boundary inside a forecast

**Spec says:** each era's protocol validates its headers.

**Haskell does:** it validates every era's headers in the chain-sync client.

**Delta:** vibe ports the Praos header checks (Babbage, Conway) only. The generic envelope checks run first, as in Haskell's `validateHeader`, and every era's `getTipInfo` is ported (Byron's `TipInfoIsEBB`, `Byron/Ledger/HeaderValidation.hs:29-32`, since the M7.7.13 review). So a header of an older era after a tip of a later one gets the hard fork block's `succ` block number and slot (`HardFork/Combinator/Block.hs:246-278`), the previous-hash check, and then `HardForkEnvelopeErrWrongEra` against the ledger view (`HardFork/Combinator/Ledger.hs:392-440`): a `HeaderError` with Haskell's verdict, traced as `TraceException`. The unported rules are reached only when the header's era is the ledger view's era, or a Byron header follows a Byron tip. Then a Byron header raises `ByronBlockNotSupported`, and a TPraos one `NotImplementedError` naming plan module 3.18. A forecast across a known era end also raises `NotImplementedError` (3.18). These are not `ChainSyncClientException`s: they end the client's thread and the connection, without a verdict. Until M7.7.13 the stand-in accepted such headers, and ChainSel's block validation stopped at the same unported rules (DEFER-LOW).

**Implications:** a node syncing a chain with pre-Babbage history from a peer cannot follow those headers. That was already the case for their blocks. Any peer can send a Byron or TPraos header on a Conway chain; there it is rejected as Haskell rejects it (`tests/conformance/consensus/test_chainsync_header_checks_devnet.py` sends Haskell's golden Byron header after Conway headers, `packages/vibe-cardano/tests/consensus/test_hfc_ann_tip.py` the wrong-era case). Plan module 3.18 (TPraos validation) closes the rest.

**Discovered during:** M7.7.13 (VNODE-574)

---

## Networking — block-fetch plausibility is Praos chain preference, not "longer", and one peer fetches at a time

**Spec reference:** Ouroboros network design, "Initial selection of plausible chains" (`docs/specs/networking/network-design.md`, the consensus and network layers section) and "Block Fetch Component". Haskell: `fetchDecisions` and `filterPlausibleCandidates` (ouroboros-network f4bf3dd0, `ouroboros-network/lib/Ouroboros/Network/BlockFetch/Decision.hs:251-318`, `:405-417`), `plausibleCandidateChain` (ouroboros-consensus 88ae3dbc, `MiniProtocol/BlockFetch/ClientInterface.hs:258-286`), `defaultBlockFetchConfiguration` (cardano-diffusion `Configuration.hs:89-99`).

**Era:** all

**Spec says:** the block-fetch logic looks for candidate chains longer than the current chain and picks one or more to download, prioritising the longest chain, the available network resources and the expected ability to meet deadlines.

**Haskell does:** a candidate is plausible when it intersects our chain and `preferAnchoredCandidate` says to switch: longer, or as long and preferred by the Praos tiebreaker (VRF, restricted to 5 slots in Conway, and the opcert issue number). The 11.2.4 node fetches from one peer at a time in both Praos modes (`maxConcurrencyBulkSync = maxConcurrencyDeadline = 1`). The peers that have the best G (within 5%, a salted hash breaks the tie) may start a request even at that limit.

**Delta:** the design document's "longer" is a simplification. An equally long chain that wins the tiebreak is fetched too. "One or more chains" is one peer at a time at the node's default configuration.

**Implications:** `network/blockfetch_decision.py` follows Haskell, and `test_fetch_decision_vectors.py` checks it against Haskell's own `fetchDecisions` on 720 inputs. The node runs the decision since the M7.7.12c cutover.

**Status:** ported in m7.7.10 (VNODE-547). The loop that calls it with the registries' per-peer state is ported in m7.7.12a (VNODE-567, `test_blockfetch_logic.py` runs `blockFetchExample1` with real fetch clients). Wired in at M7.7.12c (VNODE-567). The live check against two Haskell nodes (one peer at a time, from the INFO fetch traces of `node/n2n_trace.py`) is pending on the devnet.

**Discovered during:** m7.7.10 (VNODE-547)

---

## Networking — the m7.7.10 fetch decision ports no Genesis or Peras branch (the node's decision since M7.7.12c)

**Spec reference:** Haskell: `fetchDecisionsForStateSnapshot` (ouroboros-network f4bf3dd0, `ouroboros-network/lib/Ouroboros/Network/BlockFetch/State.hs:204-280`, which calls the Genesis decision only in `GenesisFetchMode`), `compareAnchoredFragments` and `preferAnchoredCandidate` (ouroboros-consensus 88ae3dbc, `ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Util/AnchoredFragment.hs:101-149`, `:167-213`, which take a Peras weight snapshot).

**Era:** all

**Spec says:** nothing on Genesis fetch or Peras weights for the 11.2.4 node.

**Haskell does:** the fetch mode follows the LoE/GDD flag, not `ConsensusMode` (`toConsensusMode`, ouroboros-consensus 88ae3dbc `ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel.hs:511-517, :534-537`). With LoE/GDD enabled, `mkReadFetchMode` maps `TooOld` to `GenesisFetchMode` and `YoungEnough` to `PraosFetchMode FetchModeDeadline` (ouroboros-network f4bf3dd0 `cardano-diffusion/api/lib/Cardano/Network/FetchMode.hs:19-32`), and in `GenesisFetchMode` the Genesis decision (`Decision/Genesis.hs`) runs. LoE/GDD is enabled by default in GenesisMode (`mkGenesisConfig`, consensus `Ouroboros/Consensus/Node/Genesis.hs:108-190`), and the official 11.2.4 mainnet configuration sets `"ConsensusMode": "GenesisMode"` (cardano-node 20629111 `configuration/cardano/mainnet-config.json:4-6`), as the official preview and preprod configs do. Only a PraosMode node (the `cardano-testnet` template) always uses `praosFetchMode` and never calls the Genesis decision. *Corrected 2026-12-29:* this entry said "the 11.2.4 node runs in Praos mode", which is true only of PraosMode configurations. The block-fetch interface passes an empty Peras weight snapshot, so the comparisons always take their `isEmptyPerasWeightSnapshot` branch.

**Delta:** the Praos decision and the empty-snapshot branches are ported. Since M7.7.16a the Genesis decision is ported too, as a library: `network/blockfetch_decision_genesis.py`, which `fetch_decisions_for_state_snapshot` calls on a `GenesisFetchMode` snapshot. ~~`read_fetch_mode_default` still returns `GenesisFetchMode` in Genesis mode, as `mkReadFetchMode` does, but there is no decision for it: `fetch_decisions_for_state_snapshot` (m7.7.12a) raises `NotImplementedError` on a Genesis snapshot.~~ The node's kernel still selects the fetch mode from `ConsensusMode` rather than from the LoE/GDD flag (M7.7.16b), so no running node takes that branch. Two vibe-side constraints of the Genesis port: (1) ChainSel records the end of a starvation as `time.monotonic()` seconds in a float (`ChainSelStarvationEndedAt`), while the loop's `PeersOrder.start` and the grace period are integer picoseconds. The decision converts the float exactly (`Fraction`) and floors it, so its grace comparison can be off by the float's rounding, below a microsecond. Haskell's `Time` is one integer type. (2) `demoteCSJDynamo` must be synchronous, because the decision loop runs in its own thread. The node's hook today (`client_interface.demote_chain_sync_jumping_dynamo`) is `async`, and the Genesis decision raises `TypeError` rather than drop the coroutine. The decision loop (`blockfetch_state.py`, `blockfetch_logic.py`, m7.7.12a) calls the decision, and since M7.7.12c the node runs it in its `NodeKernel.blockFetchLogic` thread; `PeerManager`'s range queues (`_RangeTracker`) are deleted.

**Implications:** a node on the official configs runs the Genesis decision while it syncs, so vibe needs it for Genesis mode (M7.3.19). Today vibe refuses GenesisMode at start-up, so the missing branch cannot be reached. The Peras-weighted comparisons matter only once a release enables Peras. The block-fetch gaps above that came from the range queues and the unbounded initiator budget are closed at M7.7.12c.

**Status:** open, assigned: the loop is ported in m7.7.12a (VNODE-567). m7.7.12b builds the whole `mkBlockFetchConsensusInterface` (`consensus/miniprotocol/blockfetch/client_interface.py`) and the kernel's `NodeKernel.blockFetchLogic` thread (`node/kernel_fetch.py`), and runs the decision end to end over the real ChainSel with per-peer apps, as a library. The wiring half is closed at M7.7.12c (VNODE-567): `node/run.py` builds `init_cardano_block_fetch_kernel` and starts `start_block_fetch_logic` on the node's registry. Genesis: the decision is a library since M7.7.16a (VNODE-796). Its hand-traced tests are `test_blockfetch_decision_genesis.py`. Network's Genesis variants of the `blockFetchExample` properties (`prop_blockFetchStatic*Genesis`, `prop_terminateGenesis`) run in `test_blockfetch_logic.py`. Haskell's own decisions, the M7.0.16 T8 export (`fetch-genesis`), are replayed by `tests/conformance/network/test_fetch_decision_genesis_vectors.py` and agree on all 200 rows. The fetch-mode wiring is M7.7.16b (VNODE-797). It also binds a synchronous `rotateDynamo` (constraint 2), with M7.7.15b. Constraint 1 goes away when ChainSel records the starvation time in integer picoseconds. That is proposed for M7.7.16b, which wires the mode, and recorded on VNODE-796. See the [Genesis mode design](../../development/genesis-mode.md). Peras: not scheduled (weights are empty in 11.2.4).

**Discovered during:** m7.7.10 (VNODE-547)

---

## Networking — the initiator runner closed the mux before it cancelled its apps, so an app blocked in `recv` ended with `MuxClosedError`

**Spec reference:** Haskell: network-mux at ouroboros-network f4bf3dd0. `withJobPool` and `closeJobPool` (`network-mux/src/Control/Concurrent/JobPool.hs:69-73, 105-109`: `mapM_ uninterruptibleCancel` over the jobs, keyed `(group, ThreadId)` at :131); `run` (`Network/Mux.hs:280-290`); the channel's `recv` (`Network/Mux.hs:902-916`); the monitor's `MiniProtocolException` branch and `miniProtocolKilled` (`Network/Mux.hs:547-575`, :614-621).

**Era:** all

**Spec says:** nothing on the order of a connection's teardown.

**Haskell does:** when one mini-protocol thread throws, the monitor rethrows and `withJobPool`'s release cancels every job, the muxer and demuxer first (the `MuxJob` group sorts first), then the mini-protocol threads in the order they were forked, each waited for. A mini-protocol's channel never fails because the mux stops: `recv` retries while the ingress queue is empty, so a thread blocked there ends only with the cancel, `AsyncCancelled`.

**Delta:** `InitiatorConnection.run` (`node/n2n_connection.py`, m7.7.12d) closed the mux first and left the apps to the private registry's close. `Multiplexer.close` closes every channel, and a closed channel's `recv` raises `MuxClosedError`, so a fetch client waiting for a block in `recv` when its chain-sync client failed ended with `MuxClosedError('channel for protocol 3 is closed')` whenever its thread left its event loop before the registry's cancel reached it (CI on e9b7f709, `test_chain_sync_kills_block_fetch`). On a fast machine the cancel usually arrived while the thread was still inside `asyncio_run`'s mask, which raises the deferred cancel in place of the in-flight error, so the outcome looked right by accident. Reproduced 3 of 3 by holding the runner after the mux close until the fetch client recorded its outcome.

**Implications:** the connection's outcome named a channel error where Haskell's names the teardown's cancel. Since M7.7.12c the connector reads the runner's failure to choose between ending the node and redialling ("the connector's rethrow policy" below), and a non-cancel exception there is a different `MiniProtocolException`.

**Status:** repaired in m7.7.12d (VNODE-756, PR #292). The runner cancels the apps still running, oldest first and each waited for (`_cancel_apps`), and only then closes the mux. The muxer and demuxer are stopped after the apps, not before, so the difference is one of timing: until its own cancel lands, an app still running can receive what the demuxer delivers and send through the muxer, where Haskell has stopped both. Each wait is bounded by `THREAD_CANCEL_GRACE_S` (1 s), where `uninterruptibleCancel` waits without bound (the registry's bound: ["Kernel — cancelling a thread waits at most 1 s"](block_production.md#kernel-cancelling-a-thread-waits-at-most-1-s)). The same channel close still ends an app whose mux ended on its own (the peer closed the bearer), because `Multiplexer.run` closes its channels as it returns and vibe's mux has no job pool; that residual stays open with the job pool (the M7.7.2 entry above), and the runner then cancels what is left. The test's other CI failure, peer 1's connection still up after 10 s, was not a node difference: the stacks the m7.7.12d diagnostic captured (2026-12-28) showed the test's second, honest peer adopted three blocks (K = 2) before peer 1's client looked for an intersection, so Origin was no longer offered and the client ended with `ForkTooDeep GenesisPoint` (ChainSync/Client.hs:876), a clean result that demotes the peer and keeps its connection (`RepromoteDelay 120`, Node/ExitPolicy.hs:29), as in Haskell. Haskell's test has one peer; ours now gives the second peer K blocks, so the order cannot matter.

**Discovered during:** m7.7.12d, CI-only failures of `packages/vibe-cardano/tests/node/test_n2n_apps.py`.

---

## Deliberate deviations (vibe-node vs Haskell)

The entries below come from the kept-divergence review of 2026-12-21 and are updated for Elder Millenial's [technology decisions of 2026-12-22](../../development/rework-plan.md#technology-decisions-2026-12-22). The status values are defined in the [gap analysis](../gap-analysis.md#deliberate-deviations-found-in-the-2026-12-21-review). The thread and event-loop model is recorded in the [gap analysis](../gap-analysis.md#runtime-os-threads-with-asyncio-event-loops-instead-of-ghc-lightweight-threads).

## Networking — no peer-selection governor, connection manager or inbound governor: static peers only

**Spec reference:** Ouroboros network specification (peer selection, connection management); Haskell: ouroboros-network 2.1.1.0 and cardano-diffusion 1.4.1.0 (`PeerSelection.Governor`, the churn governor, ledger and big-ledger peers, local and public roots with valencies, bootstrap peers and `peerSnapshotFile`, `ConnectionManager.Core`, `InboundGovernor`, `AcceptedConnectionsLimit`, `RootPeersDNS`); cardano-node `TopologyP2P.hs`.

**Era:** all

**Spec says:** the governor maintains known, established and active peer targets and churns them.

**Haskell does:** discovers peers from the topology, the ledger and peer sharing; reuses one duplex connection per peer pair; applies idle and time-wait timeouts and accept limits (hard 512, soft 384, delay 5 s); resolves DNS names (A, AAAA and SRV) to one peer per address and re-resolves on TTL expiry. The 11.2.4 mainnet topology has empty roots and relies on `bootstrapPeers` plus ledger peers.

**Delta:** vibe-node connects to a static list of peers and never churns. The connector is `StaticPeerConnector` (`node/static_peers.py`; the legacy `PeerManager` until M7.7.12c). It dials every peer of `NodeConfig.peers`, which under D1 comes from `topology.json`, read by `readTopologyFileOrError` at start-up (M7.2.10b; `vibe.cardano.node.__main__.topology_peers`): every local-root group's access points, the public roots and, with `UseBootstrapPeers`, the bootstrap peers, each once under Haskell's `Eq RelayAccessPoint`. A peer is `IsTrustable` only when it is in a local-root group marked trustable, as Haskell's `isPeerTrustable` decides (cardano-diffusion `Cardano/Network/PeerSelection/State/LocalRootPeers.hs:46-54`); every other peer, public and bootstrap roots included, is `IsNotTrustable`, and the flag goes into each connection's initiator context. Valencies are kept on `NodeConfig.topology` but not acted on. The retry timing is the governor's, drawn from the node's peer-selection RNG. A failed connect or handshake (a failed cold to warm promotion) is retried after `5 · 2^min(n−1, 5)` seconds plus a fuzz drawn uniformly from (−2, 2), so 3 to 162 s, where n is the peer's fail count (`baseColdPeerRetryDiffTime` and `maxColdPeerRetryBackoff`, `ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/EstablishedPeers.hs:463-467`; the delay in `jobPromoteColdPeer`'s handler, :470-560, drawn at :521-530). An established connection that ends (Haskell's asynchronous demotion to cold) is redialled after its `RepromoteDelay` plus `rFuzz`, drawn uniformly from (0.1, 4): the largest delay over the connection's ended apps, `repromoteErrorDelay` (10 s, `ouroboros-network/lib/Ouroboros/Network/Diffusion/Policies.hs:82-83`) for an app that raised and `returnPolicy`'s value for one that returned (10, 120 or 180 s; see "a warm connection is re-promoted by the runner" below). That is the `connections` monitor's delay (`ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/Monitor.hs:114-190`), which it hands to `reportFailures` as the peer's next connect time. Both kinds of failure add one to the fail count. A successful connect does not reset it: as in Haskell, the count is cleared only once the connection has been hot for `policyClearFailCountDelay`, 120 s (`simplePeerSelectionPolicy`, `ouroboros-network/lib/Ouroboros/Network/Diffusion/Policies.hs:146-171`; armed by `jobPromoteWarmPeer`, `PeerSelection/Governor/ActivePeers.hs:427-580`, and fired by `setCurrentTime`, `PeerSelection/State/KnownPeers.hs:307-345`). Two parts of that timing are not ported. First, Haskell arms the clear at every promotion to hot; vibe's connector arms its own retry count's clear once, at the connection's first promotion, so a connection re-promoted after a warm spell counts its hot time from the first. (Since M7.7.17b the governor's known peers, which decide the share set, re-arm it at every re-promotion, as Haskell does: see "the known peers are fed by the interim peer manager's connection events".) Second, Haskell forgets a peer whose fail count passes `policyMaxConnectionRetries` (5, `Policies.hs:146-171`) in `reportFailures` (`PeerSelection/State/KnownPeers.hs:452-494`), unless it is a local root or one of the Cardano extra peers, a configured public root or a bootstrap peer (the `connections` monitor's predicate, Monitor.hs:114-190; `member`, cardano-diffusion `Cardano/Network/PeerSelection/ExtraRootPeers.hs:158-160`); vibe never forgets a static peer. Every peer vibe dials is of those kinds, so the two agree on vibe's peers; the rule would matter only for ledger and peer-sharing peers, which vibe does not have. Before M7.7.12c the backoff was 1 s doubling to 60 s. A chain-sync result that leaves a connection warm is followed by vibe's own re-promotion (see "a warm connection is re-promoted by the runner" below). Local roots with `behindFirewall` are dialled, where Haskell only reuses their inbound connection: `behindFirewall` gives the root `Provenance` `Inbound` (ouroboros-network `orphan-instances/Ouroboros/Network/OrphanInstances.hs:152-156`), the governor passes it to the connection manager (`localRootConnectionProvenance`, `PeerSelection/Governor/EstablishedPeers.hs:221-227`), and `acquireOutboundConnectionImpl` refuses to open a new connection for it (`InboundConnectionNotFound`, `ConnectionManager/Core.hs:1390-1397`). vibe has no duplex-connection reuse, so without the dial it could never run the initiator protocols with such a peer. Bootstrap peers are dialled for the whole run, where Haskell uses them only while the ledger is `TooOld` (`requiresBootstrapPeers`, cardano-diffusion `Cardano/Network/PeerSelection/Bootstrap.hs:44-46`). Ledger peers and `peerSnapshotFile` are parsed but not acted on. Since M7.7.17b `useLedgerAfterSlot` is used only as `readAssociationMode`'s `UseLedgerPeers` input for the trusted-state rule (see "the governor stand-in keeps the outbound-connections state from the connector's events"); it does not drive any ledger-peer selection. Each peer pair uses two TCP connections (one each way); inbound connections are not limited or idled out. Haskell, in `InitiatorAndResponderDiffusionMode`, binds an outbound socket to the node's own listen address before it connects (`ouroboros-network/framework/lib/Ouroboros/Network/ConnectionManager/Core.hs:1478-1491`), which is what lets its connection manager use one duplex connection both ways; vibe does not bind. That is NET-15a (VNODE-644), deferred at M7.7.12c; it also removes the forge loop's gate 1. Names are resolved by the OS resolver once per connect, where Haskell queries DNS itself with the `dns` library (ouroboros-network `RootPeersDNS/DNSActions.hs:237`, `:295`, `:564`) and so never reads `/etc/hosts`. vibe dials a domain without aeson's trailing `.`, because glibc's resolver does not match `/etc/hosts` names that end in one (measured in a Debian 12 container, glibc 2.36: `getent ahosts` finds an `extra_hosts` name only without the dot); a name without the dot may also go through the resolver's search list. There is no SRV (CIP-155) lookup: an SRV access point, which Haskell accepts, is skipped with a warning. The PeerSharing client sends no requests. Since M7.7.5f the server shares what Haskell's does, `computePeerSharingPeers` over `availableToShare` of a ported `KnownPeers` (advertised, connected successfully, fail count 0), from one node-wide state that both inbound and outbound connections use; the events that feed it are the static-peer connector's (gap entry "the known peers are fed by the interim peer manager's connection events").

**Implications:** block and transaction validity and tip selection are unaffected, and the devnet works with static roots. On public networks vibe-node never discovers or churns peers, which raises eclipse and isolation risk over 10 days; a stock Haskell topology gives few or no peers unless `bootstrapPeers` or explicit roots are set, so the run instructions must ship explicit roots. Unlimited, never-idled inbound connections expose RSS (criterion 6) to connection floods during adversarial testing.

**Status:** kept by decision (NEW item NET-15 in the rework plan); D1 adds `bootstrapPeers`. M7.7.12c (VNODE-567) renames the connector to `StaticPeerConnector` and gives it Haskell's retry delays and `isPeerTrustable`; the outbound bind (NET-15a, VNODE-644) is deferred.

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Networking — a warm connection is re-promoted by the runner after Haskell's `returnPolicy` delay, with no governor

**Spec reference:** Haskell: `returnPolicy` (ouroboros-consensus 88ae3dbc, `ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/ExitPolicy.hs:24-37`); `peerMonitoringLoop` (ouroboros-network f4bf3dd0, `ouroboros-network/lib/Ouroboros/Network/PeerSelection/PeerStateActions.hs:662-775`), which demotes a hot connection to warm when a hot protocol returns and hands the governor the delay.

**Era:** all

**Spec says:** nothing on when a demoted peer is used again.

**Haskell does:** when a hot peer's chain-sync client returns, the connection goes warm (keep-alive keeps running) and the result's `RepromoteDelay` is recorded: `NoInitiatorResult` 10 s, `ForkTooDeep` and `NoMoreIntersection` 120 s, `RolledBackPastIntersection` 180 s, `AskedToTerminate` 10 s. After that delay the peer-selection governor may promote the peer to hot again, if its targets ask for another hot peer (a hot-target local root always does).

**Delta:** vibe has no governor. `InitiatorConnection` takes a `return_policy`, and `StaticPeerConnector` passes it for every connection: `node_to_node_return_policy` (the same table, the largest delay over the ended apps, with `repromoteErrorDelay`, 10 s, for an app that raised) plus `aFuzz`, drawn uniformly from (0.1, 10) by the node's peer-selection RNG and never below 0, as the governor's `connections` monitor adds it to a demotion to warm (ouroboros-network f4bf3dd0, `ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/Monitor.hs:114-190`). When the connection goes warm the runner waits that delay and promotes it to hot itself, for every static peer, whatever the targets. Before M7.7.12c a warm connection was never promoted again.

**Implications:** a static peer on a fork vibe cannot follow is asked again after 120 or 180 s plus the fuzz, as a Haskell node asks a hot-target local root. For a public or bootstrap root, where Haskell's governor might pick another peer instead, vibe keeps the same one. Block, transaction and tip verdicts do not change.

**Status:** kept, documented here (the M7.7.12c build, VNODE-567); replaced when the governor is ported (NET-15).

**Discovered during:** M7.7.12c

---

## Networking — the connector's rethrow policy: an initiator app's `ShutdownNode` exception ends the node, every other failure only the connection

**Spec reference:** Haskell: `consensusRethrowPolicy` (ouroboros-consensus 88ae3dbc, `ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/RethrowPolicy.hs:50-144`); `mkRethrowPolicy`, whose default for an exception it does not match is `ShutdownPeer` (ouroboros-network f4bf3dd0, `ouroboros-network/framework/lib/Ouroboros/Network/RethrowPolicy.hs:95-103`); `classifyExceptions`, which runs the policy on whatever ends a connection's handler (`ouroboros-network/framework/lib/Ouroboros/Network/ConnectionHandler.hs:294-313`); the mux's `monitor`, which rethrows any mini-protocol's exception, initiator or responder (`network-mux/src/Network/Mux.hs:490-620`, the `MiniProtocolException` arm at :614-620).

**Era:** all

**Spec says:** nothing.

**Haskell does:** an exception that ends a connection, from any of its mini-protocols in either direction, is judged by the rethrow policy. The storage layer's failures (`DbMarkerError`, `DbLocked`, `ChainDbFailure`, the ImmutableDB's and VolatileDB's `UnexpectedFailure`, `FsError`, the ChainDB's `ClosedDBError`) and `SystemClockMovedBackException` are `ShutdownNode`: the connection handler throws the exception to the main thread and the node stops. Everything else, `PeerSentAnInvalidBlockException`, `ChainSyncClientException`, protocol limits and mux errors included, is `ShutdownPeer`: only that connection ends, and the governor reconnects later. The policy catches no `IOException` (RethrowPolicy.hs:62-66): storage I/O is meant to reach it as an `FsError`, so a plain I/O exception is a network failure, `ShutdownPeer`. `ExceptionInLinkedThread` is judged by the exception inside it.

**Delta:** `StaticPeerConnector` ports the table's `ShutdownNode` cases as `shuts_down_node` (`node/static_peers.py`): `DbMarkerError`, `DbLocked`, `ChainDbFailure`, the VolatileDB's and ImmutableDB's `UnexpectedFailure`, `FsError`, `SystemClockMovedBackException` and the ChainDB's `ClosedDBError`, also inside `ExceptionInLinkedThread`. Every other exception is `ShutdownPeer`, a plain `OSError` included, as in Haskell. When a connection's runner ends, the first of its apps' outcomes that `shuts_down_node` matches is raised again from the connection's linked `Connection <id>` thread, which ends the node, and the dial loop stops; any other outcome ends the connection, which is redialled after its delay (the static-peers entry above). It does not use `node/exit.py`'s `is_storage_failure`, the exit-status classifier, which also counts a raw `OSError` as a storage failure. Two parts differ from Haskell. First, only the initiator apps' outcomes are classified. A responder of the duplex connection that raises (`run_miniprotocol`, `node/miniprotocol_bundle.py`) ends only the connection, whatever it raised, and so does an exception while the connection's threads are being set up (`StaticPeerConnector._peer_loop`); Haskell's mux rethrows a responder's exception into the same handler, so a responder's `FsError` or `ClosedDBError` ends a Haskell node. Second, storage code that still raises a raw `OSError` instead of an `FsError` ends the node when the forge loop meets it (`is_storage_failure`) but only the connection when an app thread meets it, where Haskell's file-system layer would have wrapped it in an `FsError` and ended the node. Before M7.7.12c the runner turned every exception into an outcome, so a storage failure in an app thread (chain-sync reads `getPastLedger`) ended only the connection.

**Implications:** a storage fault met by a connection's chain-sync, block-fetch or keep-alive client now stops the node as in Haskell, and recovery is the restart's (criterion 8). The residual is the responders' side and the raw-`OSError` storage paths: a storage fault met only by a responder, or raised unwrapped, ends a connection where Haskell would restart the node. Neither changes a block, transaction or tip verdict; a persistent fault there shows as connections that keep failing instead of a restart.

**Status:** kept, documented here (the M7.7.12c build, VNODE-567).

**Discovered during:** M7.7.12c

---

## Networking — the fetch mode reads the wall-clock slot, not the hard fork blockchain time

**Spec reference:** Haskell: `readFetchModeDefault` (ouroboros-consensus 88ae3dbc, `ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/BlockFetch/ClientInterface.hs:86-130`), passed `btime` by `initNodeKernel` (`ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel.hs:510-516`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** the Praos fetch mode is `FetchModeDeadline` when the selected chain's head is fewer than 1000 slots behind the current slot, and `FetchModeBulkSync` otherwise, or when the current slot is unknown (`CurrentSlotUnknown`, past the hard-fork horizon) or bootstrap peers are required. The current slot comes from the hard-fork `BlockchainTime`, which converts the wall clock through the era history, so a change of slot length at an era boundary is respected.

**Delta:** ~~the kernel's `get_current_slot` is the node's `SlotClock.current_slot` (one slot length for the whole chain). It is never unknown.~~ None since M7.7.12c merged M7.3.17b, which deleted `SlotClock`: `_start_node_threads` (`node/run.py`) gives the kernel `getCurrentSlot btime` of the node's `hardForkBlockchainTime` (`_current_slot_or_none`: `CurrentSlotUnknown` is `None`) and the system start the node's `BlockchainTime` reads (`_system_start`), as `initNodeKernel` does.

**Implications:** on the devnet and preview, where every era since genesis has the same slot length, the current slot and so the fetch mode agree with Haskell's. Across Byron's 20-second slots they would not, but Byron is unsupported node-wide (DEFER-LOW). The mode changes only how eagerly blocks are fetched, never a verdict.

**Status:** fixed in M7.7.12c once merged with M7.3.17b (VNODE-684), first in the C2 rehearsal (2026-12-29): the kernel's clock is the node's hard-fork `BlockchainTime`, so this part of M7.8.18 is done. Found as a deviation in the M7.7.12c build (VNODE-567).

**Discovered during:** M7.7.12c

---

## Networking — the chain-sync client's chain and header-state reads are not one transaction

**Spec reference:** Haskell: `findIntersection` (ouroboros-consensus 88ae3dbc, `ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client.hs:1044-1056`), which reads `getCurrentChain` and `getHeaderStateHistory` in one `atomically`.

**Era:** all

**Spec says:** nothing.

**Haskell does:** the fragment the client intersects with and the header-state history it validates from are read in one STM transaction, so they always describe the same selection.

**Delta:** none left. The M7.7.12c build first read them one after the other, so a selection between the two reads could hand the client a history of another selection. Once the chain is `k` long, `withTime` then paired each header with the next block's header state and slot time; it did not fail, since there is no length check with assertions off. The node's ChainDB now reads both together (`get_current_chain_and_header_state_history`, `storage/chain_db/query.py`). `switchTo` commits the LedgerDB and writes `cdbChain` under the `cdbChain` lock, and the joint read takes the fragment and the LedgerDB's volatile sequence under that same lock. The history is built from that sequence after the lock is released. `defaultChainDbView` passes the joint read to the client, which `findIntersection` uses (`network/chainsync_client.py`).

**Implications:** none. `tests/node/test_kernel_cardano.py::test_find_intersection_reads_chain_and_history_of_one_selection` starts a selection between the two reads on the node's ChainDB over the devnet database. The selection waits until both reads are taken, and every header is paired with its own state. The same selection between the two plain reads pairs every header with another block's state, and the test fails without the lock.

**Status:** closed (the M7.7.12c build, VNODE-567).

**Discovered during:** M7.7.12c

---

## Networking — the node's N2N client traces are vibe's log lines

**Spec reference:** Haskell: the `MetaTrace` instances of the consensus tracers (ouroboros-consensus 88ae3dbc, `tracing/Ouroboros/Consensus/Tracing/Consensus.hs`): `severityFor` of the chain-sync client's events (:409-440, in the instance at :378), of the fetch decision's events (:704-706), of the fetch client's state events (:822-830) and of `ClientMetrics` (:601-603); the node writes them through trace-dispatcher.

**Era:** all

**Spec says:** nothing.

**Haskell does:** each event is traced under its namespace (`ChainSync.Client.*`, `BlockFetch.Decision.*`, `BlockFetch.Client.*`) at a fixed severity, and trace-dispatcher writes it in the node's own machine (JSON) or human format. The chain-sync client's `DownloadedHeader` and `FoundIntersection` are `Info`, `RolledBack` and `Termination` `Notice`, `Exception` `Warning`, the rest `Debug`. The decision's `PeersFetch` is `Debug` and `PeerStarvedUs` `Info`. Every fetch-client state event is `Info` (`AddedFetchRequest`, `AcknowledgedFetchRequest`, `SendFetchRequest`, `StartedFetchBatch`, `CompletedFetchBatch`, `CompletedBlockFetch`, `RejectedFetchBatch`) except `ClientTerminating`, which is `Notice`. `ClientMetrics` is `Debug`.

**Delta:** the node's tracers (`node/n2n_trace.py`: `chain_sync_tracer`, `decision_tracer`, `client_state_tracer`, `fetch_metrics_tracer`) write one Python `logging` line per event: the Haskell namespace, then a compact JSON body in vibe's own shape (points as `[slot, hash hex]`, peers as the `ConnectionId`). It is not trace-dispatcher's format. Haskell's `Notice` is `INFO` (Python logging has no notice level). Five `Info` events are demoted to `DEBUG`, because each is one line per header or per block during a sync: the chain-sync client's `DownloadedHeader` and the fetch client's `AcknowledgedFetchRequest`, `SendFetchRequest`, `StartedFetchBatch` and `CompletedBlockFetch`. Every other level is Haskell's. The fetch metrics (`reportFetch`) are `DEBUG`, as `ClientMetrics` is.

**Implications:** a tool that parses the Haskell node's trace output cannot read vibe's lines as they are, and at `INFO` a vibe log lacks the per-header and per-block lines a Haskell node at `Info` writes (raising the tracer loggers to `DEBUG` brings them back). At `INFO` vibe keeps, per peer, the fetch requests the decision adds and how each batch ended, which is what the devnet checks read (LIVE-1, LIVE-10). Traces change no block, transaction or tip verdict.

**Status:** kept, documented here (the M7.7.12c build, VNODE-567).

**Discovered during:** M7.7.12c

---

## Networking — topology: the start-up peer-snapshot checks and the `SIGHUP` re-read are not ported

**Spec reference:** none. Haskell: `runNode` (cardano-node 20629111, `cardano-node/src/Cardano/Node/Run.hs:388-395`) calls `updateLedgerPeerSnapshot` (`:742-790`) with `isStartup = True` after reading the topology; `installSigHUPHandler` re-reads it with `updateTopologyConfiguration` (`:436-444`, `:710-738`).

**Era:** all (node start-up)

**Spec says:** nothing.

**Haskell does:** with `useLedgerAfterSlot` set and a `peerSnapshotFile`, reads the snapshot at start-up. It stops the node (`error`, exit 1) when the snapshot's network magic differs from the node's, when its point is `GenesisPoint`, or, in Genesis mode, when the file cannot be read. It throws `LedgerPeerSnapshotTooOld` when the snapshot's slot is older than `useLedgerAfterSlot` (measured on 11.2.4: the stock mainnet topology in Genesis mode stops with `The ledger peer snapshot slot SlotNo 125714040 is older than the 'useLedgerAfterSlot' entry in the topology file: SlotNo 200620811.`, the `mainnet-genesis` case of `tests/conformance/vectors/node/topology/network_config.json`). In Praos mode an unreadable snapshot is only a `NetworkConfigUpdateError` trace. On `SIGHUP` it reads the topology again and replaces the roots, the ledger-peer setting and the bootstrap peers.

**Delta:** vibe-node reads the topology once (`read_topology_file_or_error`, M7.2.10b) and never opens the peer snapshot, so it starts where 11.2.4 refuses a stale or wrong-network snapshot. `SIGHUP` does not re-read the topology.

**Implications:** start-up and connectivity only: no block, transaction or tip verdict depends on them. Vibe does not use ledger peers, so the snapshot has nothing to feed. An operator whose snapshot 11.2.4 would refuse gets a running vibe-node. A topology change needs a restart.

**Status:** open, held off (start-up only). The snapshot belongs with ledger peers, under the static-peers entry above (NET-15). The `SIGHUP` re-read needs root-peer variables that a governor reads.

**Discovered during:** M7.2.10b (VNODE-588)

---

## Networking — socket setup sets only `TCP_NODELAY`

**Spec reference:** none. Haskell: ouroboros-network framework `Socket.hs` `configureSocket` (`ReuseAddr`, `ReusePort`, `NoDelay`, `SO_LINGER {1,0}`, `IPv6Only` on IPv6 sockets), separate IPv4 and IPv6 listeners, systemd socket activation, bearer SDU read and handshake timeouts.

**Era:** all

**Spec says:** nothing.

**Haskell does:** configures every socket as above and closes connections with a reset (linger 0).

**Delta:** `node/inbound_server.py` and `node/static_peers.py` set only `TCP_NODELAY`, listen on one IPv4 wildcard socket, close with a normal FIN, and the vibe-core bearer reads with no SDU timeout.

**Implications:** no effect on protocol bytes or validity. It changes restart and reconnect behaviour (`TIME_WAIT`), IPv6 reachability and dead-peer detection.

**Status:** kept, documented here; no decision yet.

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Networking — typed-protocol state machines are enforced at runtime, not by the type checker

**Spec reference:** the mini-protocol state machines in the network specification; Haskell: typed-protocols (`Network.TypedProtocol`, `Peer`, `PeerPipelined`).

**Era:** all

**Spec says:** each state has an agency and a set of legal messages.

**Haskell does:** encodes agency and message legality in types, so illegal transitions do not compile.

**Delta:** `vibe.core.protocols` (`agency`, `peer`, `runner`, `pipelining`) checks agency and state at runtime and raises `ProtocolError`.

**Implications:** the wire behaviour is the same. Protocol bugs surface at runtime, so coverage must come from CDDL, golden and adversarial-peer tests.

**Status:** kept by decision.

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Networking — `AnchoredFragment` sits on an AVL rope with chunked leaves, not a `StrictFingerTree`

**Spec reference:** none. Haskell: `Ouroboros.Network.AnchoredSeq` (`ouroboros-network/api/lib/Ouroboros/Network/AnchoredSeq.hs:93-160`): a `StrictFingerTree (Measure v)` with `Measure {measureMin, measureMax, measureSize}`.

**Era:** all

**Spec says:** nothing.

**Haskell does:** O(1) access to both ends and O(log(min(i, n-i))) splits and joins. Every operation is a finger-tree `split` or `search` driven by a predicate on the slot measure.

**Delta:** `vibe.cardano.network.anchored_fragment` keeps the same three measures on a persistent AVL tree whose leaves hold up to 64 blocks and an unboxed slot column. Every split point is computed from the same monotone predicates on the same measures, so every result equals Haskell's, including the edge cases: a block at slot 2^64 - 1 is invisible to `lookupByMeasure`, non-monotone `selectPoints` offsets give what `selectOffsets` gives, and `anchorNewest` wraps a `Word64` above 2^63 as GHC's `Int` does. The costs differ: `head` and `last` are O(log n), not O(1), and `intersect` is O(log² n). One loop differs on purpose: Haskell's `intersect` binary search tests `lb + 1 == ub`, which would loop forever on a case its own precondition rules out; ours tests `lb + 1 < ub`.

**Implications:** the same fragments, splits and intersections, at 21.4 to 21.5 bytes a block beyond the blocks themselves for k = 2160, whether the fragment is built at once, grown block by block, trimmed to k after every block or switched to a fork with `join` on every block (a `sys.getsizeof` walk of the tree in `packages/vibe-cardano/tests/network/test_anchored_fragment.py`; the test bound is 24). `join` carries a lone leaf down to the adjacent leaf of the other tree so that repeated fork switches do not leave part-filled leaves behind. A rollback followed by one new block allocates about 1.7 KB, because the old and new fragments share every subtree the operation does not touch.

**Status:** kept, documented here. The m7.7.1 brief asks for a finger-tree-like or other persistent O(log n) structure; there is no separate decision.

**Discovered during:** M7.7.1 network API types (VNODE-441)

---

## Networking — the fetch decision's peer tiebreak hashes through a hook, with hashable's `Int` instance as the default

**Spec reference:** none. Haskell: `comparePeerGSV` (ouroboros-network f4bf3dd0, `ouroboros-network/lib/Ouroboros/Network/BlockFetch/DeltaQ.hs:38-67`), `Salt` (`ouroboros-network/framework/lib/Ouroboros/Network/Hashable.hs`), hashable 1.5.1.0 `hashInt` and `mixHash` (`Data/Hashable/LowLevel.hs:63-64`, `Data/Hashable/Mix.hs`); the node's salt is drawn at startup (cardano-diffusion `Configuration.hs:89-99`, `defaultBlockFetchConfiguration salt`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** when two peers' G values are within 5%, `hashWithSalt salt peer` orders them. The node's peer type is its connection address, hashed by that type's `Hashable` instance, with a random salt per node.

**Delta:** `FetchDecisionPolicy.peer_hash` supplies the hash. The decision's own default, `hash_with_salt`, is hashable 1.5.1.0's `Int` instance, checked against Haskell's own `hashWithSalt` in the fetch-decision vectors. Since m7.7.12d the kernel passes `peer_hash_with_salt` (`network/connection_id.py`): Haskell's `Hashable (ConnectionId SockAddr)` (the generic instance: local address, then remote; `Hashable SockAddr`, `Socket.hs:219-222`) for a `ConnectionId`, and the `Int` instance for the test peers. Its hash and `Ord` (remote address first; network's derived `Ord SockAddr`) were checked against 420 cases exported from Haskell, 20 of them loopback IPv4 pairs that word order and octet order order oppositely (`vibe-node/peer-hash-traces:11.2.4-m77712d`, `tests/conformance/network/test_peer_hash_vectors.py`). The IPv4 host is network's `HostAddress`, `ntohl` of the octets read as a little-endian word, which holds on every host the node is built for; a big-endian host would hash IPv4 peers differently in Haskell too. The node's live peers are `ConnectionId`s since the M7.7.12c cutover, built from the connected socket (`connection_id_from_sockets`).

**Implications:** none that another node can see. Which of two tied peers is asked first depends on a salt that no other node knows, so no observer can tell one hash from another. The vectors pin the decision itself for every tie.

**Status:** kept for the decision's `Int` default; the node's peer type hashes as Haskell's since m7.7.12d, live since M7.7.12c.

**Discovered during:** m7.7.10 (VNODE-547)

---

## Networking — vibe starts N2N responders eagerly, so an idle duplex connection hits the chain-sync idle limit

**Spec reference:** The network spec's inbound governor chapter (responders restart with the `StartOnDemand` strategy); ouroboros-network f4bf3dd0 `cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:274-328` (every N2N responder is `StartOnDemand`, keep-alive `StartOnDemandAny`), `InboundGovernor.hs:882`.
**Era:** All (network layer).
**Spec says:** A responder mini-protocol starts when the multiplexer first sees ingress on it.
**Haskell does:** The same. The responder's driver, and so its `timeLimitsChainSync` clock (`defaultChainSyncIdleTimeout = 3373 s`, `Configuration.hs:81`), starts only with the peer's first message. A duplex connection whose far side never starts its chain-sync client never times out on it.
**Delta:** vibe starts its chain-sync responder when the connection comes up, so it waits in `StIdle` from the start. On the M7.7.4b devnet run (2026-12-25) both Haskell 11.2.4 nodes kept their own outbound connections to vibe for chain-sync and never ran a client on vibe's outbound connections. After 3373 s vibe closed both with `ExceededTimeLimit (StIdle)` and redialled one second later.
**Implications:** No verdict changes (vibe redials at once, and the Haskell side never used that direction), but vibe churns every outbound connection about once an hour.
**Status:** repaired in M7.7.4c (VNODE-460); devnet verification pending. `MiniProtocolChannel.start` (`vibe/core/multiplexer/mux.py`) ports `runMiniProtocolSTM` and the monitor's on-demand start (network-mux `Mux.hs:581-606, 694-803, 930-990`), and `launch_responder_bundle` (`node/miniprotocol_bundle.py`) runs every N2N responder through it, restarting it on demand after a clean end (`InboundGovernor.hs:433-475`). The chain-sync follower is opened only once the run starts (`aChainSyncServer`, consensus `NodeToNode.hs:858-880`). Tests: `packages/vibe-core/tests/multiplexer/test_on_demand_start.py` (with a port of `prop_mux_start`, `network-mux/test/Test/Mux.hs:1762-1810, 2040-2068`) and `packages/vibe-cardano/tests/node/test_responder_on_demand.py`. To verify: rerun `infra/devnet/scripts/n2n_both_ways.sh` for at least 70 minutes with two Haskell 11.2.4 nodes; vibe logs no `ExceededTimeLimit (StIdle)` and no redial on its outbound connections, and opens no chain-sync follower on them while Haskell runs no client there.
**Discovered during:** M7.7.4b devnet verification (wave G captures), `infra/devnet/scripts/n2n_both_ways.sh`.

## Networking — block-fetch client: Byron and Dijkstra pairs fail closed

**Spec reference:** Haskell: `blockMatchesHeader` of `instance CanHardFork xs => GetHeader (HardForkBlock xs)` (ouroboros-consensus 88ae3dbc, `ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Block.hs:62-71`); Byron's `blockMatchesHeader` (`ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Ledger/Block.hs:176-181`); `decodeDiskHfcBlock` (`ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:181-207`) under `decodeNodeToNode` (`HardFork/Combinator/Serialisation/SerialiseNodeToNode.hs:118-123`); the Cardano `estimateHfcBlockSize` (`Cardano/Node.hs:250-260`, which overrides the combinator's default at `HardFork/Combinator/Serialisation/Common.hs:313-319`) over Byron's `estimateBlockSize = byronHeaderBlockSizeHint` (`ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Node/Serialisation.hs:79-80`).

**Era:** Byron (closed at M7.7.9c), Dijkstra

**Spec says:** nothing on the fetch client's body check.

**Haskell does:** answers for every era. The `blockfetch-client-traces` exporter records `True` for the Byron regular and EBB goldens (`CardanoNodeToNodeVersion2`), `False` for a Byron header over a Shelley block and the other way round, and 869 and 94 bytes for the Byron goldens' `estimateBlockSize`. Those are the headers' `byronHeaderBlockSizeHint` with nothing added: the Cardano instance adds the 2 envelope bytes for the Shelley-based eras only.

**Delta:** none for Byron since M7.7.9c. `hard_fork_block` wraps the `ByronBlock` that Byron's registered decoders build, so `read_cardano_block` (the client's `MsgBlock` decoder) takes Byron blocks and EBBs, and the point check, the body check (Byron's `abobMatchesBody`, M7.3.8d) and `addFetchedBlock` see them. `estimate_block_size` of a Byron header is its size hint with no wrapper bytes. A cross-era pair still answers `False` first, as `matchNS` does. Dijkstra raises `UnsupportedEra` in `hard_fork_block`, `blockMatchesHeader` and `estimate_block_size`.

**Implications:** in the ported block-fetch client (m7.7.9b, the node's client since M7.7.12c), a Byron block fetched over block-fetch is received and checked as Haskell receives it. The legacy path logged and dropped Byron blocks (`node/peer_manager.py`, the block sink's `put`); it is deleted. Before a Byron block is fetched, its header reaches the fetch decision, whose HFC chain comparison asks `chain_sel._block_no`, which raises `ByronBlockNotSupported`: that ends the `NodeKernel.blockFetchLogic` thread and, as a linked thread, the node, where the legacy path only stalled. Left so by decision at M7.7.12c (Byron is DEFER-LOW node-wide, and neither the devnet nor preview has Byron blocks). What the ChainDB then does with it is not this entry: chain selection over Byron headers (their tiebreaker and select views) and the Byron ledger stay DEFER-LOW (`gaps/consensus.md`, "Byron headers have no tiebreaker view or tentative header view"; M7.4.27), so a sync from genesis through the ported ChainDB still stops at the first Byron block there. Dijkstra fails closed: no verdict is given that Haskell might not give.

**Status:** closed for Byron at M7.7.9c (VNODE-705, VNODE-590): `tests/conformance/network/test_blockfetch_client_vectors.py` replays every Byron pair through `read_cardano_block` and compares the header and block points, `blockMatchesHeader` and `estimateBlockSize` with Haskell's. Open for Dijkstra until the upgrade track.

**Discovered during:** M7.7.9b (VNODE-705)

---

## Networking — block-fetch client: a block whose IsValid indices are not ascending fails the decode

**Spec reference:** Haskell: `alignedValidFlags` and the Alonzo block-body decoder (cardano-ledger 8af7a3a9, `eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:222-291`); `decodeNodeToNode` of `CardanoBlock` at `CardanoNodeToNodeVersion2` (`HardFork/Combinator/Serialisation/SerialiseNodeToNode.hs:118-123`). The `gaps/serialization.md` IsValid entry and the milestones held-off row on `alignedValidFlags` name M7.7.9 as one of the modules that measure Haskell's reaction.

**Era:** Alonzo, Babbage, Conway

**Spec says:** the IsValid list holds the indices of the phase-2-invalid transactions; it says nothing about unsorted or repeated indices.

**Haskell does:** measured with the `blockfetch-client-traces` exporter on a Conway block of the preview fixture with two transactions, its IsValid list replaced by `[1, 0]` and by `[0, 0]`: `decodeNodeToNode` throws `ErrorCall` ("replicate takes a nonnegative integer argument") when its result is evaluated, before any `blockPoint` or `blockMatchesHeader`. The decoder builds the transactions with `StrictSeq.forceToStrict` inside the `Annotator` (Internal.hs:248-252), so the flags are forced by the decode. In the client this happens in the driver's decode of `MsgBlock`, so the connection ends with the `ErrorCall` and nothing is stored.

**Delta:** `read_cardano_block` builds the `HardForkBlock` at decode, and `mk_shelley_block` raises `AlignedValidFlagsError` there; the codec turns it into a `CodecError` and the driver into `DecoderFailure`. Same step, same outcome (the connection ends, no block is stored, the in-flight state is left to the registry); the exception type differs (`DecoderFailure` against `ErrorCall`).

**Implications:** none that a peer or the chain can see: in both nodes the peer's block-fetch client ends with an exception and the connection closes.

**Injector judge mapping:** the devnet injector (M7.3.8) judges a case by the rejection class each node logs. For this case the classes cannot match: Haskell logs GHC's `ErrorCall` text, "replicate takes a nonnegative integer argument", which is not a named rejection, and vibe's connection ends with `DecoderFailure (BFStreaming)`, whose message is the `AlignedValidFlagsError` text: "block-fetch: alignedValidFlags: Seq.replicate -1 (indices [0, 0])". The judge therefore treats one pair as equivalent, and no other: vibe's `alignedValidFlags: Seq.replicate` text (`AlignedValidFlagsError`) against that exact `ErrorCall` text, cited to `alignedValidFlags` and its negative `Seq.replicate` (cardano-ledger 8af7a3a9, `Alonzo/BlockBody/Internal.hs:284-291`, called from the block-body decoder at :233). It counts as a pass only when the drop, the tip and the verdict also match Haskell's. vibe does not copy GHC's text, because it comes from GHC's base library and can change with the compiler version. Measured on the devnet in the M7.7.13 pre-check (`aligned_valid_flags_dup`): one connection, the same tip, a redial after Haskell's 10 s `repromoteErrorDelay` plus jitter.

**Status:** measured; the M7.7.9 half of the held-off row is done. The vectors' `fixture/7/is-valid-unsorted` and `is-valid-duplicate` rows pin it. The judge mapping above is the coordinator's ruling of 2026-12-30 (M7.7.13 acceptance, VNODE-574).

**Discovered during:** M7.7.9b (VNODE-705)

---

## Networking — block-fetch client: the sender takes requests at once, and waits on the control message by polling

**Spec reference:** Haskell: `blockFetchClient` (ouroboros-network f4bf3dd0, `ouroboros-network/lib/Ouroboros/Network/BlockFetch/Client.hs:94-194`), `acknowledgeFetchRequest` over `timeoutWithControlMessage` (`BlockFetch/ClientState.hs:543-558`, `api/lib/Ouroboros/Network/ControlMessage.hs:43-55`); typed-protocols' pipelined driver (`runPipelinedPeerReceiverQueue`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** `senderIdle (Succ n)` is `Collect (Just (senderAwait …))`: the driver collects a reply when one has arrived, and otherwise blocks in one STM transaction on both the request variable and the control message. Which happens first is up to the scheduler. Under `connectPipelined []` (the exporter's runs) every reply is collected before the next request is taken.

**Delta:** vibe's sender is an asyncio task that takes a request as soon as one is posted, while its reader task collects the replies. With nothing to take it waits on the request variable's notification and, given a plain callable for the control message, re-reads it every 50 ms (`CONTROL_MESSAGE_POLL`). Given a `ControlMessageVar` (m7.7.12d; the initiator apps always pass one) it reads both variables in one transaction and either write wakes it, so there is no poll. With the callable a `Terminate` is seen up to 50 ms late, and the client may take a request, send its ranges and trace `AcknowledgedFetchRequest`, `SendFetchRequest` and `ClientTerminating` earlier than the exporter's runs do.

**Implications:** the bytes on the wire are a valid interleaving of Haskell's own (more requests may be in flight sooner), and the receive side, the stored blocks, the in-flight state and the outcome are Haskell's: the vectors compare those exactly, and the sender's events as a prefix (equal on every normal run). No validity verdict depends on it.

**Status:** kept (the sender's eagerness). The poll is gone on the M7 path since m7.7.12d: the initiator apps hand the client a `ControlMessageVar`; only a plain callable still polls, and since M7.7.12c the node passes none (the legacy path that did is deleted).

**Discovered during:** M7.7.9b (VNODE-705)

---

## Networking — the fetch-client registries' `throwTo` and `uninterruptibleMask` on OS threads

**Spec reference:** Haskell: `bracketFetchClient` and `bracketSyncWithFetchClient` (ouroboros-network f4bf3dd0, `ouroboros-network/lib/Ouroboros/Network/BlockFetch/ClientRegistry.hs:75-257`), `bracketKeepAliveClient` (`ouroboros-network/lib/Ouroboros/Network/KeepAlive/Registry.hs:43-96`); `throwTo` and `uninterruptibleMask` (io-classes `MonadThrow`, `MonadFork`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** the chain-sync side ends a peer's fetch client by setting its status to `Shutdown` and waiting at most 300 s (1 s after an exception) for it to finish; then it `throwTo`s it. The keep-alive side `throwTo`s the fetch client at once and marks it dying. Each unregister waits for the fetch client under `uninterruptibleMask_`, so no asynchronous exception can cut the wait short. GHC delivers a `throwTo` at the target's next safe point, including while it blocks in an STM `retry` or `threadDelay`.

**Delta:** vibe's registries run on OS threads with `vibe.core.stm`. `throwTo` is `PyThreadState_SetAsyncExc` (`resource_registry._throw_to`), which takes effect at the target's next bytecode: a thread inside a blocking C call (a long `time.sleep`, a socket read without a timeout) sees it only when the call returns. An STM retry wakes on every commit and at least once a second, so a thread blocked in `atomically` sees it within a second. `uninterruptibleMask_` is emulated: the unregister wait catches an asynchronous exception thrown at the waiting thread, keeps the first, waits again, and raises it after the cleanup. `timeout` and `registerDelay` are one timer thread that writes a `TVar` (`vibe.core.timer`).

**Implications:** the outcome of every step of `unit_bracketSyncWithFetchClient` is Haskell's (`test_blockfetch_client_registry.py`). A fetch client that blocks in C for longer than a timeout is stopped late, not never; the clients the cutover registers run on an asyncio loop whose waits are short. No verdict on blocks, transactions or the tip depends on it.

**Status:** kept. The node must run each registered client so its waits return within a second. m7.7.12b does that in library form: each initiator app runs in an OS thread of its own, its protocol on a private event loop under `resource_registry.asyncio_run`, which defers a `throwTo` while the loop runs and turns it into the cancellation of the loop's main task, so the loop shuts down cleanly and the exception is raised as the loop returns (`node/n2n_apps.py`; the punishment and keep-alive cases are `test_n2n_apps.py`'s tests 7 and 9). The node runs them so since the M7.7.12c cutover.

**Discovered during:** m7.7.12a (VNODE-567)

---

## Networking — the decision loop wakes only on a `TVar` commit

**Spec reference:** Haskell: `readStateVariables` and `fetchLogicIteration` (ouroboros-network f4bf3dd0, `ouroboros-network/lib/Ouroboros/Network/BlockFetch/State.hs:122-199`, `:385-441`), `BlockFetchConsensusInterface` (`ouroboros-network/api/lib/Ouroboros/Network/BlockFetch/ConsensusInterface.hs`), whose readers are `STM m` actions.

**Era:** all

**Spec says:** nothing.

**Haskell does:** the loop blocks in one `atomically` until the current chain's head, a candidate's head, a peer's status or the chain comparison's fingerprint changes. Every one of those is a `TVar` (ChainDB's `cdbChain`, chain-sync's candidate variables), so any change wakes it.

**Delta:** vibe's STM retry wakes on a commit through `vibe.core.stm` (and re-checks once a second). The interface's readers take the transaction (`read_current_chain(tx)` and the rest), so they are STM reads as in Haskell; a reader that returns state changed outside `vibe.core.stm`, such as the pre-M7.6.9d ChainDB's lock-guarded chain (deleted), is seen only at the next commit or the one-second re-check. Since m7.6.9c the ported ChainDB's `cdbChain` is a `vibe.core.stm` `TVar`. `switchTo` and `copyToImmutableDB` write it in one commit each, and `get_current_chain`, `get_current_chain_with_time`, `get_tip_point` and `get_max_slot_no` take the caller's transaction (`storage/chain_db/test_chain_var_stm.py`: a retrying reader wakes at the switch, well inside the one-second re-check). The handle's state is a `TVar` too (`getEnvSTM`), so `closeDB` invalidates and wakes such a transaction. The live node runs the ported ChainDB since M7.6.9d, and `default_chain_db_view` passes the transaction through.

**Implications:** a candidate or current chain that is not a `TVar` delays the next fetch decision by up to a second. That is a timing difference, not a different decision, but it slows sync and block propagation.

**Status:** open, assigned. The ChainDB half is a library since m7.6.9c (VNODE-757): `cdbChain` is a `vibe.core.stm` `TVar`, and `default_chain_db_view` (`client_interface.py`) passes the decision loop's transaction to its `cdbChain` readers (done when m7.6.9c merged after wave N-a), so on the ported ChainDB a new selection wakes the loop at its commit. The m7.6.9d cutover puts it on the live path. In m7.7.12b the chain-sync candidates are `TVar`s (`bracketChainSyncClient`'s `cschState`); the M7.7.12c cutover (VNODE-567) binds the rest of the interface on the live node (`init_cardano_block_fetch_kernel`). The end-to-end tests over the test harness's ChainDB still commit a `TVar` after each processed block.

**Discovered during:** m7.7.12a (VNODE-567)

---

## Networking — each initiator mini-protocol runs on its own thread and event loop, reaching the connection's mux through a cross-loop channel

**Spec reference:** Haskell: `mkApps`, `aChainSyncClient`, `aBlockFetchClient` and `aKeepAliveClient` (ouroboros-consensus 88ae3dbc, `ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToNode.hs:759-1112`); network-mux forks one thread per mini-protocol and hands it the mux's `Channel` (`network-mux/src/Network/Mux.hs`, `muxChannel`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** each mini-protocol of a connection runs in its own green thread, reading and writing the mux's `Channel` directly. The block-fetch registries block in STM, take `myThreadId` and are `throwTo` targets; `mkPunishThisThread` kills the fetch client's thread.

**Delta:** vibe runs each initiator app in an OS thread with its own asyncio loop (`node/n2n_apps.py`), because the registries block the calling thread and `throwTo` targets a whole thread. The connection's `Multiplexer` stays on its own loop; the app reaches its channel through `LoopChannel` (`vibe-core: multiplexer/thread_channel.py`): each `send` and `recv` is scheduled on the mux loop with `asyncio.run_coroutine_threadsafe`, and a call cancelled on the app's side cancels its task on the mux loop. Measured with the end-to-end harness (`tests/node/test_n2n_apps.py`, the local machine): five threads per peer there, three of them the apps (the other two are the harness's connection thread and its per-peer supervisor, which the node's connection layer replaces), and about 290 KiB of peak RSS per added peer from 1 to 10 peers. With M7.7.11b's tx-submission client (2026-12-29, the same harness, the median of 7 runs): four app threads and about 544 KiB per added peer, against 450 KiB with three apps the same day. A withholding first peer's competitor had its first block served 22-25 ms after it connected.

**Implications:** one extra cross-thread hop per message and four OS threads per upstream peer (three until M7.7.11b). No verdict on blocks, transactions or the tip depends on it; the memory per peer is the cost to watch against the memory gate.

**Status:** kept (library in m7.7.12b, VNODE-567); the thread per mini-protocol client was decided by Elder (2026-12-26), as built, over one shared receive loop with the punishment and the registries' `throwTo` retargeted to asyncio tasks. The node runs it since the M7.7.12c cutover: three app threads per hot peer (chain-sync, block-fetch, keep-alive), and since M7.7.11b four, the tx-submission client on a thread of its own (Elder, 2026-12-29), with each connection's runner on a linked `Connection <id>` thread. The RSS per peer is checked on the devnet by `battery_steps/rss_per_peer.sh` (limit 1952 KiB per peer); against the Haskell node it is `memsoak.sh`'s, pending.

**Discovered during:** m7.7.12b (VNODE-567)

---

## Networking — the known peers are fed by the interim peer manager's connection events

**Spec reference:** Haskell, ouroboros-network f4bf3dd0: `KnownPeers` (`ouroboros-network/lib/Ouroboros/Network/PeerSelection/State/KnownPeers.hs`); the governor's completions that change it: `jobPromoteColdPeer` (`ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/EstablishedPeers.hs:470-640`), `jobPromoteWarmPeer` (`Governor/ActivePeers.hs:427-620`), `connections` (`Governor/Monitor.hs:114-329`), `localRoots` (`cardano-diffusion/lib/Cardano/Network/PeerSelection/Governor/Monitor.hs`), `jobReqPublicRootPeers` (`Governor/RootPeers.hs:96-215`), the inbound-peer branch of `belowTarget` (`Governor/KnownPeers.hs:56-226`), and `aboveTarget` (`Governor/KnownPeers.hs:482-560`).

**Era:** all (N2N V14 onwards)

**Spec says:** the network spec describes the governor's targets and peer states, not these completions.

**Haskell does:** the governor's jobs and monitors change `KnownPeers`. A cold-to-warm promotion that succeeds sets the successful-connection flag and clears the tepid flag (a peer it does not know gets a fresh record, not shared); one that fails raises the fail count and sets the next connect time (`fuzz(-2, 2) + 5 · 2^min(fc - 1, 5)` s). A warm-to-hot promotion sets the fail count to clear 120 s later. An asynchronous demotion to cold raises the fail count with the peer's re-promote delay plus a fuzz of 0.1 to 4 s. Local roots override the advertise flag, public roots keep theirs, and bootstrap peers are `DoNotAdvertisePeer` (`toAdvertisePeersMap`, `cardano-diffusion/lib/Cardano/Network/PeerSelection/ExtraRootPeers.hs:184-188`). Below the known-peer target, with peer sharing enabled, the governor inserts up to `min(10, target - known)` mature inbound duplex peers, shareable at once, and retries 60 s later; it uses them when a coin flip says so or when no peer can be asked for peers. Above the target, `aboveTarget` forgets cold peers, and the Cardano monitors purge ledger, big-ledger and bootstrap peers that leave their sets.

**Delta:** vibe has no governor (NET-15), so its static-peer connector (`StaticPeerConnector`, `node/static_peers.py`; `PeerManager` until M7.7.12c) reports its own connection events to `PeerSelectionGovernor` (`network/peer_selection/governor/governor.py`), which applies the Haskell completions to a ported `KnownPeers`:

- a completed handshake is the cold-to-warm success **and** the warm-to-hot one, because vibe starts the hot protocols at once. A producer's keep-alive-only peer, which Haskell keeps warm, also gets its fail count cleared after 120 s;
- since M7.7.17b, a live connection whose hot protocols all returned (`PeerWarm`) is the asynchronous demotion to warm (the warm branch of `connections`, which removes the peer from `activePeers`), and the runner's re-promotion after its return policy's delay is the warm-to-hot completion again, which re-inserts it and re-arms the 120 s fail-count clear. `InitiatorConnection` calls the connector on each `PeerStatus` change, on the connection's thread; the governor's queue is thread-safe. A change while the node stops is not reported;
- a connect that fails before the handshake is the cold-to-warm failure, and any end of a connection vibe did not ask for is the asynchronous demotion, with the re-promote delay of how the connection ended (the largest over its ended apps, `node_to_node_return_policy`, as the `connections` monitor takes it; `REPROMOTE_ERROR_DELAY`, 10 s, when the connection's setup failed). Before M7.7.12c the interim peer manager always passed the 10 s error delay;
- `enableAction`, the bootstrap-sensitive mode and the churn and Genesis sync targets are not modelled. The known-peer target is fixed at the configuration's `DeadlineTargetNumberOfKnownPeers` (`NodeConfig.target_number_of_known_peers`);
- the coin flip is always bypassed, because no peer-sharing client runs, so no peer can be asked for peers. The inbound peers are picked from a seeded `random.Random` shuffle, not Haskell's `StdGen` stream;
- inbound-learned peers are never dialled, so the cold-to-warm and demotion events never fire for them; they stay shareable until they disconnect from the inbound side (and stay known after that);
- `aboveTarget`'s forgetting, the ledger and big-ledger purges and `monitorLedgerStateJudgement`'s bootstrap purge are not ported; since M7.7.17b `monitorBootstrapPeersFlag`'s purge of non-established bootstrap peers is (`use_bootstrap_peers`). vibe has no ledger or big-ledger peers, and its bootstrap peers are dialled for the whole run (NET-15).

**Implications:** for the peers vibe has, the share set is Haskell's: advertise flag, a successful connection and a zero fail count, with the same 120 s clear after a failure and the same one-iteration publication lag. It differs where vibe's connections differ from the governor's: a keep-alive-only producer peer can be shared 120 s after it connects, an inbound-learned peer stays shareable while known even after it has gone, and the inbound peers chosen when more than 10 are waiting are not the ones Haskell would pick. None of this changes block, transaction or tip validity.

**Status:** open, partly repaired in M7.7.5f: the share set, the node-wide state and the inbound-peer insertion are ported; the events go away when a ported governor drives the connections (NET-15).

**Discovered during:** M7.7.5f

---

## Networking — the governor stand-in keeps the outbound-connections state from the connector's events

**Spec reference:** Haskell: the Cardano governor's `updateWithState` (ouroboros-network f4bf3dd0, `cardano-diffusion/lib/Cardano/Network/PeerSelection/Governor/Types.hs:150-159`), run after every decision in the governor loop's transaction (`ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor.hs:618-631`); `readAssociationMode` (`Governor/Types.hs:179-203` in cardano-diffusion) and `outboundConnectionsState` (:59-118); `monitorBootstrapPeersFlag` (`cardano-diffusion/lib/Cardano/Network/PeerSelection/Governor/Monitor.hs:392-458`); the node kernel's variable (ouroboros-consensus 88ae3dbc, `ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel.hs:275`) and the node's `updateOutboundConnectionsState` (`Ouroboros/Consensus/Node.hs:621-625`).

**Era:** all

**Spec says:** nothing; the Honest Availability Assumption is a consensus-layer premise, and this is how the Haskell node decides it holds.

**Haskell does:** after each decision the Cardano governor classifies the node (`LocalRootsOnly` with no ledger peers, peer sharing off and no or empty bootstrap peers, else `Unrestricted`) and computes `TrustedStateWithExternalPeers` or `UntrustedState` from its own sets: the established and active peers (less the big ledger peers), the established and active bootstrap peers, the trustable local roots, its `bootstrapPeersFlag` (set from the topology by `monitorBootstrapPeersFlag` in PraosMode, left `DontUseBootstrapPeers` in GenesisMode) and its count of active big ledger peers against `MinBigLedgerPeersForTrustedState` (default 5). The node writes the kernel's `varOutboundConnectionsState` only when the value changes; the GSM reads it as `isHaaSatisfied`.

**Delta:** since M7.7.17b vibe computes the same rule (`network/peer_selection/governor/outbound_state.py`, M7.7.17a) in the same place: the governor stand-in runs an `updateWithState` hook after every decision, in one transaction with the new state, and `node/run.py` (`new_node_peer_selection`, `mk_update_outbound_connections_state`) builds it as the Cardano one and creates the variable (`NodePeerSelection.outbound_connections_state`, `UntrustedState` at start). The governor's established, active and bootstrap sets are fed by the static connector's events, so they are the connector's connections, not a governor's choices. Three differences follow:

- **Every static connection is reported hot at its handshake.** vibe starts the hot protocols at once, so an established peer is active until its hot protocols return (then warm, until the runner re-promotes it). Haskell's governor promotes only up to its active targets. For the bootstrap row this means an established bootstrap peer is almost always active; a block producer's keep-alive-only connection is active here too.
- **The big ledger peer count is 0 until M7.7.18.** vibe has no ledger or big ledger peers, so the view's big-ledger set is empty: the Genesis row (`Unrestricted`, `DontUseBootstrapPeers`, GenesisMode) is never trusted, and no established peer is left out of the established set as a big ledger peer.
- **The association mode reads the topology at start.** The topology's `useLedgerPeers` and its bootstrap setting are the start-up values; Haskell reads them from the `TVar`s a `SIGHUP` topology reload rewrites (cardano-node `Run.hs:386-387`, :718-738). vibe does not reload its topology, so a reload changes nothing. The node's `PeerSharing`, the consensus mode and `MinBigLedgerPeersForTrustedState` are fixed at start in Haskell too.

`monitorBootstrapPeersFlag` is the governor's first decision in PraosMode (`use_bootstrap_peers`): the flag write and the purge of non-established bootstrap peers, which at start finds none. Its other `ExtraState` writes (the ledger-state judgement, `hasOnlyBootstrapPeers`, the bootstrap timeout) have no counterpart. The counters Haskell updates in the same transaction as `updateWithState` are not kept.

**Implications:** for the peers vibe connects to, the signal is Haskell's rule over the same sets. It differs where vibe's connections differ from a governor's: a PraosMode node whose topology lists public roots next to bootstrap peers establishes them too, so it is untrusted where Haskell's governor, which holds back its progress-making actions while bootstrap peers are required (`enableProgressMakingActions`, CGT:170-171), would connect only to the bootstrap peers and be trusted. On the official preview topology (only a bootstrap peer) the two agree. Nothing reads the variable until M7.3.19c wires the GSM, so no validity or tip decision depends on it yet.

**Status:** open, built in M7.7.17b (VNODE-799); the big ledger peers come with M7.7.18 (VNODE-800); the connection choices go away when a ported governor drives the connections (NET-15).

**Discovered during:** M7.7.17b

---

## Networking — the peer-selection governor stand-in wakes for the share set

**Spec reference:** Haskell: `peerSelectionGovernorLoop` (ouroboros-network f4bf3dd0, `ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor.hs:542-641`) and `wakeupDecision` (`:731-738`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** each iteration publishes `toPublicState`, reads the clock, applies `KnownPeers.setCurrentTime` and then blocks until one guarded decision is ready. A running node's governor has many: job completions, connection monitoring, churn, root-peer refreshes, and a timeout wakeup with the earliest time of its many timers. A fail count that falls due is cleared at the next iteration after its time and published at the one after that.

**Delta:** the stand-in has only the completions vibe reports and the inbound-peer decision, so it adds its own wakeups to keep the same timing: at the earliest clear-fail-count time, immediately after `setCurrentTime` changed the share set (to publish it), at the inbound-peers retry time, and when a fresh inbound duplex peer matures. It also polls its shutdown flag every 0.5 s.

**Implications:** the clear lands at its time plus one iteration, as in Haskell. On a quiet node vibe's governor wakes less often than Haskell's, and on a busy one each wakeup is one extra iteration, which reads only the known peers. No validity or tip decision depends on it.

**Status:** kept until a ported governor (NET-15) has the other decisions.

**Discovered during:** M7.7.5f

---

## Networking — the inbound duplex peers mature when read

**Spec reference:** Haskell: `inboundGovernorStep` and `maturedPeers` (ouroboros-network f4bf3dd0, `ouroboros-network/framework/lib/Ouroboros/Network/InboundGovernor.hs`, `inboundMaturePeerDelay` = 15 minutes); the state's `freshDuplexPeers` and `matureDuplexPeers` (`framework/lib/Ouroboros/Network/InboundGovernor/State.hs:88-111`); `inactionTimeout` = 31.415927 s (`InboundGovernor.hs:92-93`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** the inbound governor moves a duplex peer from `freshDuplexPeers` to `matureDuplexPeers` when it wakes and the peer is 15 minutes old. It wakes on connection events and at the latest after `inactionTimeout` (31.4 s), so a peer matures between 15 min and about 15 min 31 s after its connection was registered.

**Delta:** vibe has no inbound governor (NET-15). `InboundDuplexPeersVar` (`network/inbound_governor_state.py`) is written by `run_n2n_server` (`node/inbound_server.py`) and matures a peer when the peer-selection governor reads it, so exactly 15 minutes after registration.

**Implications:** an inbound peer may enter the known peers, and the share set, up to 31.4 s earlier than on a Haskell node. No validity or tip decision depends on it.

**Status:** kept until the inbound governor is ported (NET-15).

**Discovered during:** M7.7.5f

---

## Networking — local roots given by domain are known peers only after their first connect

**Spec reference:** Haskell: `localRootPeersProvider` (ouroboros-network f4bf3dd0, `ouroboros-network/lib/Ouroboros/Network/PeerSelection/RootPeersDNS/LocalRootPeers.hs:63-200`), which resolves the local roots, and the `localRoots` monitor, which inserts the resolved addresses into the known peers.

**Era:** all

**Spec says:** nothing.

**Haskell does:** resolves each domain access point with its own DNS client and inserts every resolved address as a local root, with the group's advertise flag, before connecting to any of them; it re-resolves on TTL expiry.

**Delta:** vibe resolves at connect time with the OS resolver (NET-15). A domain root becomes a known peer only after its first successful connect, keyed by the address the socket reached and the configured port. A connect to a domain that has never resolved is not reported, so it has no fail count. If the name later resolves to another address, the new address replaces the old one in the local roots.

**Implications:** a domain local root is shareable only after vibe connected to it, which Haskell also requires (`knownSuccessfulConnection`), so the share set is the same once both are connected. Only one address per name is known, where Haskell knows all of them.

**Status:** kept until the DNS root-peer providers are ported (NET-15).

**Discovered during:** M7.7.5f

---

## Networking — vibe's outbound connections are not bound to its listening address

**Spec reference:** Haskell: `acquireOutboundConnectionImpl` (ouroboros-network f4bf3dd0, `ouroboros-network/framework/lib/Ouroboros/Network/ConnectionManager/Core.hs:1264-1490`) binds an outbound socket to the node's listening address (`ipv4Address`/`ipv6Address`, `bind snocket socket`, `:1471-1490`) when the node runs in `InitiatorAndResponderDiffusionMode`, so the remote sees the outbound connection come from the node's server port.

**Era:** all

**Spec says:** nothing.

**Haskell does:** after `configureSocket` (which sets the address-reuse options), an outbound connection uses the server's address and port, so the remote's inbound governor records the node's real listening address in its duplex peers, and the remote can later share it.

**Delta:** vibe's outbound sockets get an ephemeral port. A remote Haskell node that sees vibe only by its outbound connection records it at that ephemeral port, which nobody can dial. vibe keys its own inbound duplex peers by the remote's socket address in the same way, so a Haskell node's outbound connection to vibe is keyed by its listening address, as Haskell's would be.

**Implications:** Haskell nodes do not learn vibe-node from its outbound connections, and may share a useless address for it after 15 minutes. It changes no validity or tip decision, but limits how vibe-node is discovered on a public network.

**Status:** open, for the connection-manager work (NET-15).

**Discovered during:** M7.7.5f

---

## Networking — throw-safe codec registration, watcher locks, app outcomes and the mux close (M7.7.12f lane S7)

**Spec reference:** none (runtime supervision is not in the formal specs). Haskell: GHC base `mask`, `withMVar` and `throwTo` (not vendored); `defaultCodecs` (ouroboros-consensus 88ae3dbc, `Ouroboros/Consensus/Network/NodeToNode.hs:434-544`), pure codec values; the control message `StrictTVar`s (ouroboros-network f4bf3dd0, `ouroboros-network/api/lib/Ouroboros/Network/ControlMessage.hs:27-55`) and `TFetchRequestVar` (`BlockFetch/ClientState.hs:760-792`); `forkJob'` (`network-mux/src/Control/Concurrent/JobPool.hs:117-163`) and `miniProtocolJob`'s `handleAsyncException` (`network-mux/src/Network/Mux.hs:402-430`); `Mux.stop` (`Network/Mux.hs:195-197`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** an app's codecs are values, so building them takes no lock. The control message and the fetch request are `StrictTVar`s written with `atomically`, which a `throwTo` cannot cut in half. A mini-protocol job runs `restore action` inside a handler that runs masked, and writes its result with `atomically` while still masked, so no throw can skip the write. `Mux.stop` queues the shutdown with one `atomically` and shares no lock with the mux's threads.

**Delta:** CPython raises an asynchronous exception at the check that ends a call, so a throw pending while a thread blocks in a bare lock's C acquire lands right after the acquire, before the `with` body, and the lock stays held (the locks survey of 2026-12-30, the kernel entry in [block production](block_production.md)). Lane S7 of M7.7.12f closes the network sites:

- **Codec registration (survey row 3).** Every chain-sync and block-fetch app built its codecs under a bare global lock (`_CODEC_REGISTRATION_LOCK`, and `_HEADER_REGISTRATION_LOCK` inside it), before its bracket; a cancel there left the lock held (150 of 200 in the survey) and no later app on any connection started. `_cardano_codecs` now checks, with no lock, whether the strict decoders are all registered (`ledger.eras.block.decoders_registered`); the node registers them at start, so a live app never takes the lock. Otherwise it registers under a `MaskedLock` held masked (`withMVarMasked`), and the header registration lock is one too. The registration itself has no Haskell counterpart: Haskell's codecs need none.
- **Watcher locks (rows 7 and 17).** `ControlMessageVar` and `TFetchRequestVar` keep lists of asyncio waiters to wake after a write. Their bare locks were taken unmasked by the writer (the connection's thread, the decision thread), and a cancel left them held (4 of 200 for the control message): the apps then hung in a masked `watch` or `waiter`. Both are `MaskedLock`s now. The waits are the STM `retry` of the Haskell transaction (decision D3 (b)): the client runs the transaction over the `TVar` and awaits the wake-up only where it would `retry`. So there is no `Condition` here to make masked.
- **App outcomes (row 9).** `InitiatorConnection._record` wrote an app's outcome from an unmasked `except` clause, and a throw that landed between the clause and the transaction ended the thread with no outcome, so the monitor waited out its timeout. The write is now `general_bracket`'s release, masked, with the body's result or exception. The exception stays the outcome, not the thread's failure, as the job pool reports it.
- **The mux close (row 16).** `_close_mux` waited in `concurrent.futures.Future.result`, whose `Condition` (an `RLock`) is taken in Python code; a throw left it owned by the connection's thread and the loop's `set_result` blocked on it, and every mux on that loop with it (86 of 200 in the survey). The close coroutine now sets a `TVar` as it ends, and the connection's thread waits for it in STM against a `registerDelay` of `CLOSE_MUX_WAIT_S` (5 s, the old bound).

What is still not Haskell's:

1. **The wait for the close.** `Mux.stop` does not wait; `_close_mux` still waits up to 5 s for the close, so that the connection's registry ends after its mux. The wait can be interrupted and holds nothing.
2. **A cancel before an app's body starts.** A cancel that reaches an app's thread before its body runs (a registry close, or `_cancel_apps` once the monitor is over) records no outcome, as before this change; Haskell's `forkJob'` forks under `mask_`, so its handler always runs. No thrower reaches such a thread while the monitor still reads the outcomes, so the monitor's wait is unaffected.
3. **`_mux_ready` and `_run_mux`.** They run only when the connection owns its mux, which the node never does (the survey's unreachable list); they keep their `threading.Event`.

**Implications:** a connection's end, a punishment, a linked failure or a teardown can no longer leave the codec, control-message or fetch-request locks held, wedge a mux loop on a close's future, or leave an app's outcome unrecorded. Each fix has a test that fails on the code before it (`packages/vibe-cardano/tests/node/test_throw_safe_network.py`).

**Status:** built in M7.7.12f (lane S7).

**Discovered during:** the throw-safe locks survey (2026-12-30), after the M7.7.12c cutover.

---
