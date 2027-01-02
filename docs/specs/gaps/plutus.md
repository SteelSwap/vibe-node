# Plutus — Critical Gap Analysis

**39 critical gaps** where the spec and Haskell diverge in consensus-affecting ways.
Each gap must be matched to Haskell behavior exactly.

**Severity:** critical = must match Haskell behavior exactly (consensus-affecting)

---

## 1. 219ac8e1

**Era:** plutus

**Spec says:** A partial builtin application (pba) is well-formed if: (1) bare builtin is always well-formed, (2) value application [pba' V] requires pba' well-formed AND the current signature element ι is NOT a quantified type variable (ι ∉ QVar), (3) force application (force pba') requires pba' well-formed AND ι ∈ QVar. Additionally, |pba| < n must hold (builtin not fully applied).

**Haskell does:** No implementing Haskell code was provided for analysis.

**Delta:** Cannot verify implementation correctness without code. The spec defines a recursive well-formedness check on partial builtin applications that must be faithfully implemented, including correct indexing into the signature (ι = ι_{|pba|}), the distinction between value arguments and force arguments, and the not-fully-applied prerequisite.

**Implications:** The Python implementation must: (1) maintain a signature registry α mapping each builtin to its argument-kind list, (2) implement β to extract the builtin name from a partial application, (3) implement |·| to count the number of applied arguments/forces, (4) check |pba| < n before allowing further application, (5) correctly distinguish QVar (expecting force) from Uni#/★ (expecting value application) at each position in the signature.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 2. 333a5614

**Era:** plutus

**Spec says:** When the CEK machine is in a compute state with the term being (error), regardless of the current stack s and environment ρ, the machine immediately transitions to the error state ◆, halting execution.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** Cannot verify implementation correctness since no Haskell code was located. The rule may be implemented inline in a pattern match within the CEK machine stepper but was not provided for review.

**Implications:** The Python implementation must ensure that encountering an (error) term in compute mode immediately produces the error state ◆, regardless of what is on the stack or in the environment. No further reduction steps should occur — the error must not be caught, wrapped, or deferred.

**Our status:** Haskell 1.71: `computeCek _ _ (Error _)` throws `OperationalError CekEvaluationFailure` (`UntypedPlutusCore/Evaluation/Machine/Cek/Internal.hs`:874-875). The uplc fork's CEK machine at the `vendor/uplc` pin passes the whole plutus 1.71.0.0 conformance corpus under vibe's strict runner (`packages/vibe-cardano/tests/plutus/conformance/test_conformance_1_71.py`, m7.5.6: textual and flat, result and budget, variant G with cost model E, no skips and no expected failures). The iterative machine with typed evaluation errors (theeldermillenial/uplc#16) is in vibe's pin since module 5.7b (PR #256, `vendor/uplc` at b683ab15).

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 3. 392a5bf3

**Era:** alonzo

**Spec says:** allInsScrts collects, for each spending input in txinputs(txbody(tx)), the tuple (script_v, [d, r, valContext(utxo, tx, (txid,ix,hash_r))], cm) by: (1) finding the redeemer via findRdmr, (2) looking up the UTxO entry to get address a, value v, datum hash h_d, (3) resolving h_d to datum d via indexedDats(tx), (4) resolving validatorHash(a) to script_v via indexedScripts(tx), (5) resolving language(

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** Cannot verify correctness of implementation against spec since no Haskell code is available. Key concerns: (a) the set comprehension implicitly filters — inputs where any lookup fails (no redeemer, no UTxO entry, no datum, no script, no cost model) are silently excluded, (b) the validation context receives (txid, ix, hash_r) where hash_r appears to be the redeemer hash, (c) the data sequence for spending scripts is [datum, redeemer, valContext] — 3 elements, unlike minting/reward scripts which h

**Implications:** Python implementation must: (1) correctly iterate over txinputs only (not reference inputs or collateral), (2) silently skip inputs where any lookup fails (set comprehension semantics), (3) construct the 3-element data list [datum, redeemer, script_context] specifically for spending validators, (4) correctly resolve all five lookups in the correct order, (5) pair each script with its language-specific cost model from protocol parameters.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 4. 3cf0aff0

**Era:** alonzo

**Spec says:** feesOK checks four conjunctive conditions: (1) range of UTxO restricted to fee-marked inputs (txinputs_vf) is subset of TxOutND (non-Plutus-locked outputs), (2) ubalance of fee-marked UTxO is in Coin (Ada-only, no multi-asset), (3) ubalance of fee-marked UTxO >= txfee (fee-marked inputs cover stated fee), (4) minfee(n, pp, tx) <= txfee (minimum fee satisfied). The function takes a block number n a

**Haskell does:** The Haskell implementation restructures the logic significantly: (1) minfee check is always performed (minfee pp utxo tx ≤ txfee), but notably minfee takes utxo as an additional argument and does NOT take a block number n. (2) The remaining conditions (VKey-only collateral addresses, Ada-only balance, and sufficient collateral) are only checked conditionally — when txrdmrs (redeemers) is non-empty

**Delta:** Multiple divergences: (a) The spec's flat 4-condition conjunction becomes a conditional structure where collateral checks only apply when redeemers are present — this is a later era refinement (Alonzo+) vs the spec's Goguen-era definition. (b) The collateral sufficiency check uses a percentage formula (coin bal * 100 ≥ txfee * collateralPercentage) instead of the spec's simple ubalance ≥ txfee. (c) The spec takes a block number n; the implementation drops it but passes utxo to minfee. (d) An ext

**Implications:** For the Python implementation: (1) Must decide which era's feesOK to implement — the Haskell code reflects a more mature Alonzo/Babbage-era version with collateralPercentage and conditional checks. (2) The collateral percentage-based check is critical for Alonzo+ correctness. (3) The conditional logic (only check collateral when redeemers present) must be implemented. (4) The minfee function signature differs — Python must pass utxo to minfee. (5) The collateral non-emptiness check must be inclu

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 5. 3f509f39

**Era:** shelley

**Spec says:** A stake_credential is a two-element array that is either [0, addr_keyhash] (key-based credential) or [1, scripthash] (script-based credential). These are the only two variants.

**Haskell does:** The Haskell implementation defines StakingCredential with TWO constructors: (1) StakingHash Credential, which wraps a Credential type (covering both key hash and script hash variants, corresponding to tags 0 and 1), and (2) StakingPtr Integer Integer Integer, which represents a certificate pointer constructed from slot number, transaction index, and certificate index. The StakingPtr variant has no

**Delta:** The Haskell type includes an additional StakingPtr variant (certificate pointer with slot, tx index, cert index) that is not part of the CDDL stake_credential definition. The CDDL spec only defines key-hash (tag 0) and script-hash (tag 1) variants. Certificate pointers are a separate concept in the Cardano address encoding (used in pointer addresses) and should not be conflated with stake_credential as defined in the CDDL. Additionally, the Haskell type names it 'StakingCredential' rather than '

**Implications:** The Python implementation of stake_credential should strictly follow the CDDL spec with only two variants: tag 0 (addr_keyhash) and tag 1 (scripthash). It should NOT include a pointer variant. If interoperating with Plutus/Haskell code that uses StakingCredential, be aware that StakingPtr values cannot be represented as a stake_credential in CDDL serialization. The Python type should be a tagged union with exactly two cases, each serialized as a 2-element CBOR array.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 6. 43a57fdc

**Era:** plutus

**Spec says:** Compatibility of inputs V̄ with a reduced arity ᾱ via type assignment S requires: (1) n=m (lengths match), (2) for each index i where τᵢ ∈ Uni# there exists a monomorphic type Tᵢ such that Vᵢ is a constant of type Tᵢ and Tᵢ ⪯_{Sᵢ} τᵢ, (3) all Sᵢ are consistent (agree on shared type variables), (4) S is the union of all Sᵢ. Positions where τⱼ = ★ accept any term.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** No implementation found to compare against. This is a core definition that underpins built-in function application type checking. A Python implementation must be created from scratch.

**Implications:** The Python implementation must correctly implement: (a) length checking between args and arity, (b) type matching at Uni# positions via the ⪯ relation, (c) consistency checking of type assignments across all constrained positions, (d) merging of consistent type assignments into a single S, (e) accepting any value at ★ positions without contributing to S. Errors in any of these steps could cause built-in functions to accept ill-typed arguments or reject well-typed ones.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 7. 48bfce5b

**Era:** alonzo

**Spec says:** indexedScripts(tx) constructs a map from PolicyID to Script by taking all scripts s from txscripts(txwits(tx)) — i.e., only the scripts embedded in the transaction witnesses — and indexing each by hashScript(s).

**Haskell does:** The Haskell implementation of txscripts includes both the scripts from tx.wits (transaction witnesses) AND reference scripts resolved from the UTxO: `txscripts tx utxo = scripts (tx.wits) ∪ fromList (refScripts tx utxo)`. This means txscripts takes an additional utxo parameter and unions witness scripts with reference scripts.

**Delta:** The spec defines indexedScripts purely over txscripts(txwits(tx)) which is just witness scripts, but the Haskell txscripts function also includes reference scripts from the UTxO. This means the indexed script map in the implementation can contain scripts not present in the transaction witnesses themselves. The spec's indexedScripts is a simpler function of just the transaction, while the Haskell version effectively requires UTxO context.

**Implications:** Our Python implementation of indexedScripts must decide whether to follow the spec (witness scripts only) or the Haskell implementation (witness scripts + reference scripts). If we follow the spec literally, we may miss reference scripts needed for validation in Babbage+ eras. The safest approach is to follow the Haskell implementation and include reference scripts, but document the divergence from the Goguen-era spec. The function signature should accept both tx and utxo as parameters.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 8. 5466c016

**Era:** shelley

**Spec says:** Pool^Tot is calculated as Pool^Pledge + Pool^Deleg, and Pool^% is calculated as Pool^Tot / Ada^Circ, where Ada^Circ represents all ADA in circulation.

**Haskell does:** PoolDistr stores individualPoolStake as a Rational (fraction of active stake) and pdTotalActiveStake as the total stake delegated to registered pools (plus proposal deposits). The denominator is total *active* stake (delegated to registered pools), not total circulating ADA. Additionally, proposal deposits are added to pdTotalActiveStake but are not part of the spec's definition of Pool^Tot.

**Delta:** The spec defines Pool^% as Pool^Tot / Ada^Circ (fraction of ALL circulating ADA), but the Haskell implementation computes the pool's stake fraction as pool_stake / total_active_stake (fraction of only actively delegated stake). Furthermore, pdTotalActiveStake includes proposal deposits which are not mentioned in the spec's pool stake parameters. This means Pool^% in the implementation will be larger than the spec's definition whenever not all ADA is actively delegated.

**Implications:** Python implementation must use total active stake (not total circulating supply) as the denominator when computing individual pool stake fractions, matching the Haskell behavior rather than the literal spec. Must also account for proposal deposits being included in the total active stake denominator.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 9. 5b7bbb3c

**Era:** shelley

**Spec says:** On average, each stake pool obtains rewards proportional to the stake it holds. The spec describes a simplified scheme based on total blocks produced and a fixed ADA distribution per epoch, with treasury split T_E = Distr_E × T and R_E = Distr_E - T_E.

**Haskell does:** The Haskell implementation uses a more complex formula involving: (1) maxPool calculation gated by pledge satisfaction (pledge <= selfDelegatedOwnersStake), returning mempty if pledge is not met; (2) apparent performance (mkApparentPerformance) factoring in decentralization parameter d; (3) pool-specific parameters a0 (pledge influence), nOpt (desired number of pools), cost, and margin; (4) floor-

**Delta:** The spec describes a simplified proportional-to-stake model, while the implementation includes pledge influence (a0), saturation via nOpt, apparent performance based on actual blocks vs expected, pool cost/margin deductions, and a pledge-satisfaction gate. The proportionality holds only 'on average' and 'in the simplified scheme' — the actual implementation is significantly more nuanced with multiple multiplicative factors.

**Implications:** Python implementation must replicate the full formula including: (1) pledge satisfaction check (pledge <= owner_stake, else zero reward), (2) maxPool calculation with a0 and nOpt, (3) apparent performance with decentralization parameter, (4) floor-based rounding for rational-to-coin, (5) separate leader vs member reward calculation, (6) filtering of zero rewards. Simply implementing proportional rewards would be incorrect.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 10. 5eae0f0c

**Era:** plutus

**Spec says:** The CEK machine State Σ has four variants: (1) s;ρ ▷ M (compute), (2) s ◁ V (return), (3) ◆ (error), (4) □(V) (halt). The Compute state consists of stack s, environment ρ, and term M — three components.

**Haskell does:** The Haskell Compute constructor C__'894'_'9659'__222 takes four arguments: Integer, T_Stack_6, T_Env_16, and T__'8866'_14 (term). The first Integer field is not present in the spec's state grammar.

**Delta:** The Haskell implementation adds an Integer (step/budget counter) as the first field of the Compute state, which is not part of the formal spec grammar. The Return, Halt, and Error states match the spec (Return has stack + value, Halt has value, Error has no fields). This Integer likely represents the remaining execution budget or step counter for cost tracking.

**Implications:** The Python implementation must decide whether to include a step/budget counter in the Compute state. If the goal is conformance testing against the spec, the counter is an implementation detail. However, for faithful reimplementation of the Haskell CEK machine (which enforces budget limits), this counter must be included. The counter affects only the Compute state, not Return/Halt/Error states.

**Our status:** Haskell 1.71's CEK has no counter in its states: it counts steps per `StepKind` in a mutable step counter and spends them every `?cekSlippage` steps (`stepAndMaybeSpend`, `UntypedPlutusCore/Evaluation/Machine/Cek/Internal.hs`:1029-1042; Note [Cost slippage], :350-420). The uplc fork's CEK machine at the `vendor/uplc` pin passes the whole plutus 1.71.0.0 conformance corpus under vibe's strict runner (`packages/vibe-cardano/tests/plutus/conformance/test_conformance_1_71.py`, m7.5.6: textual and flat, result and budget, variant G with cost model E, no skips and no expected failures). The iterative machine with typed evaluation errors (theeldermillenial/uplc#16) is in vibe's pin since module 5.7b (PR #256, `vendor/uplc` at b683ab15).

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 11. 5f4d4316

**Era:** byron

**Spec says:** addrtype is a choice of PubKey=0, Script=1, Redeem=2, or any u64 value strictly greater than 2. All four categories are valid: 0, 1, 2, and any integer 3..2^64-1.

**Haskell does:** The Haskell implementation (1) uses decodeWord8Canonical, limiting to 0-255 instead of u64 (0 to 2^64-1); (2) only accepts values 0 (ATVerKey) and 2 (ATRedeem); (3) REJECTS value 1 (Script) by falling through to the error case; (4) REJECTS all values > 2 (including 3-255) with DecoderErrorUnknownTag.

**Delta:** Three divergences: (A) Script (value 1) is spec-valid but rejected by Haskell — this is the most surprising gap. (B) Values > 2 are spec-valid for future extension but rejected by Haskell. (C) The type is narrowed from u64 to Word8, so values 256-2^64-1 are also rejected. The Haskell implementation is strictly more restrictive than the spec.

**Implications:** Our Python implementation must match the Haskell behavior (accept only 0 and 2, reject everything else including 1) to maintain chain compatibility. If we implement the spec literally (accepting 1 and values > 2), we would accept addresses that the Haskell node rejects, causing consensus divergence. We should decode as a single byte (not u64) and only accept 0 and 2.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 12. 61ed2d96

**Era:** shelley

**Spec says:** Transaction metadata is a mapping from unsigned 64-bit integer keys to values. Values are simple structured terms consisting of integers, text strings, byte strings, lists, and maps.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** Cannot verify implementation conformance since no Haskell code was provided. The Python implementation must be validated directly against the spec.

**Implications:** The Python implementation must ensure: (1) metadata keys are unsigned integers in range [0, 2^64 - 1], (2) metadata values only contain the five allowed types (integers, text strings, byte strings, lists, maps), (3) maps within values may be nested/recursive, (4) the top-level structure is a map, not a list or other type.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 13. 64893bcd

**Era:** shelley

**Spec says:** There are no special fees for metadata. Metadata simply contributes to the transaction size and fees are calculated based on total transaction size. The ledger validation rules affected by metadata are limited to: metadata syntax validation, metadata size limits, and the effect of metadata on transaction size calculation and thus transaction fees.

**Haskell does:** The validateMetadata function performs hash consistency checks (auxDataHash in body must match hash of actual auxData), checks metadata value sizes via validateTxAuxData (gated by protocol version via SoftForks.validMetadata), and enforces presence consistency (both hash and data must be present or both absent). There is no special fee calculation for metadata — fees come from overall transaction 

**Delta:** The spec is high-level about 'no special fees' and 'metadata syntax validation / size limits', while the implementation additionally enforces: (1) hash consistency between tx body auxDataHash and the actual auxiliary data hash, (2) mutual presence — if one of hash or data is present, the other must be too, (3) protocol-version-gated metadata validation via validateTxAuxData. These are implicit in the spec's 'metadata syntax validation' but the hash consistency and mutual presence checks are not 

**Implications:** Python implementation must replicate all four validation paths: (SNothing, SNothing) → ok, (SJust mdh, SNothing) → MissingTxMetadata, (SNothing, SJust md') → MissingTxBodyMetadataHash, (SJust mdh, SJust md') → check hash match AND conditionally validate metadata content. Must also ensure no separate metadata fee is charged — metadata only affects fees through serialized transaction size.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 14. 6eb0f61b

**Era:** shelley

**Spec says:** Ada^Rsv = Ada^Tot - Ada^Circ where Ada^Tot = 45bn ADA and Ada^Circ = 31bn ADA, yielding Ada^Rsv = 14bn ADA. This is a constant defined at Shelley launch.

**Haskell does:** No direct implementation of the constant was found in the provided code. However, the Haskell test deltaR1Ex9 uses a 'reserves9' value in a reward expansion formula: floor((blocksMadeEpoch3 / expectedBlocks) * 0.0021 * reserves9), suggesting reserves are consumed downstream in reward calculations. The exact value of reserves9 and whether it starts at 14bn ADA is not visible from the snippet.

**Delta:** No implementing code was found for the initial reserves constant. The spec defines a precise genesis constant (14bn ADA = 14_000_000_000_000_000 lovelace) but we cannot confirm whether the Haskell codebase initializes reserves to exactly this value or derives it. The test snippet shows reserves being used but not initialized.

**Implications:** The Python implementation must hardcode or derive Ada^Rsv = 14_000_000_000_000_000 lovelace (14bn ADA) at Shelley genesis. The reward expansion formula deltaR1 = floor((blocks_made / expected_blocks) * rho * reserves) must use exact rational arithmetic with floor rounding (rationalToCoinViaFloor). Python's fractions.Fraction or similar exact arithmetic should be used to avoid floating-point errors on these large values.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 15. 7600d638

**Era:** shelley

**Spec says:** For multi-sig scripts, a witness consists of (1) the validator script matching the hash in the script credential, and (2) a set of witnesses for individual key credentials. The validator script determines whether the provided key credential witnesses are sufficient for the funds to be spent.

**Haskell does:** The implementation enforces three conditions: (a) the number of signatures equals requiredSigCount exactly, (b) all signatures are disjoint (no duplicates), and (c) every provided signature verifies against at least one of the listed public keys using SHA256. The test helper `makeWitnessesFromScriptKeys` restricts a key map to only keys matching script hashes and creates VKey witnesses from those,

**Delta:** The spec describes a general framework where 'the validator script determines sufficiency' without specifying the exact validation logic. The Haskell implementation locks down a specific m-of-n scheme with strict equality on signature count, a disjointness check (preventing duplicate signatures), and SHA256-based verification. The test helper only covers witness construction (filtering keys by script hashes and signing), not the actual multi-sig validation conditions (threshold, disjointness, ve

**Implications:** A Python implementation must replicate: (1) exact signature count matching (not >=, but ==), (2) disjointness of signatures (no duplicate sigs allowed), (3) each signature must verify against at least one pubkey in the authorized set using SHA256. The test coverage gap in Haskell means we should add tests for the validator logic itself, not just witness construction.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 16. 7e7d66c9

**Era:** plutus

**Spec says:** ecTag(i) handles three ranges: [0,6] maps to CBOR tag 121+i, [7,127] maps to CBOR tag 1280+(i-7), and all other values use tag 102 with a 2-element array encoding containing i.

**Haskell does:** No implementing Haskell code was found for this rule. Cannot verify implementation correctness.

**Delta:** Missing implementation reference — cannot confirm that the Haskell implementation correctly handles all three ranges, especially boundary values (i=6/7 and i=127/128), negative constructor indices, or very large constructor indices.

**Implications:** Python implementation must carefully implement the three-way branching with correct boundary conditions. Special attention needed for: (1) the boundary between compact ranges at i=6/7, (2) the boundary between medium and general encoding at i=127/128, (3) negative constructor indices falling into the 'otherwise' case, (4) correct CBOR major type 6 encoding for tag headers and major type 4 for the array head in the general case.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 17. 90c09f64

**Era:** alonzo

**Spec says:** runPLCScript returns a pair (IsValidating × ExUnits), meaning it returns both the validation result AND the remaining execution units after script execution. This allows tracking of remaining budget.

**Haskell does:** The Haskell/Agda implementation defines ⟦_⟧,_,_,_ as returning Bool (not a pair). It calls runPLCScript cm s eu d and returns only a Bool. The remaining ExUnits are not returned or tracked. Additionally, the argument order differs: the spec says (CostMod, ScriptPlutus, [Data], ExUnits) but the implementation passes (CostModel, Script, ExUnits, [Data]) - ExUnits and Data are swapped.

**Delta:** 1) Return type mismatch: spec returns (IsValidating × ExUnits) but implementation returns Bool only - remaining execution units are discarded. 2) Argument order: spec has [Data] before ExUnits, implementation has ExUnits before [Data].

**Implications:** For the Python implementation: (1) We need to decide whether runPLCScript should return remaining ExUnits or just a bool. The Agda formal spec simplifies this to Bool, suggesting the remaining-units tracking may be an implementation detail handled elsewhere (e.g., by the Plutus evaluator internally). (2) The argument order for runPLCScript should follow whichever convention we choose, but we must be consistent. (3) The collectPhaseTwoScriptInputs function assembles Data arguments as: getDatum ++

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 18. a8788209

**Era:** alonzo

**Spec says:** The `indexof` function is overloaded with four signatures that find the index of an item in the ordered representation of a collection: (1) DCert in a certificate sequence, (2) AddrRWD in a withdrawal map, (3) TxIn in a set of transaction inputs, (4) CurrencyId in a Value. The ordering of sets/maps is implementation-dependent, but list ordering is unambiguous.

**Haskell does:** No implementing Haskell code was found for `indexof`.

**Delta:** The function is specified in the formal spec but no Haskell implementation was located. This means we cannot verify implementation-specific ordering choices (e.g., how TxIn sets or Wdrl maps are sorted). The Python implementation must choose a canonical ordering for sets and maps that is consistent with whatever the ledger uses on-chain (likely lexicographic/CBOR-canonical ordering).

**Implications:** The Python implementation must define a deterministic ordering for each overload. For DCert lists, the index is simply the list position. For Wdrl (a map), AddrRWD keys must be sorted in some canonical order. For TxIn sets, (TxId, Ix) pairs must be sorted canonically. For Value, CurrencyId (PolicyId) keys must be sorted. The chosen ordering must match the Cardano node's CBOR canonical ordering to produce correct redeemer pointers/indices.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 19. abb7b18b

**Era:** plutus

**Spec says:** The CBOR encoder for Data objects is defined with five cases: Map uses definite-length head (major type 5), List uses indefinite-length array (major type 4) with break byte, Constr uses ecTag followed by indefinite-length array with break, I uses eZ integer encoding, B uses eBS bytestring encoding.

**Haskell does:** `PlutusCore.Data.encodeData` (plutus-core 1.71.0.0, `PlutusCore/Data.hs:145-198`): `Map` is a definite map; `List` and the `Constr` fields use Serialise's list encoding, which writes `[]` as the definite empty list `0x80` and every non-empty list as an indefinite array closed by a break; `Constr i` uses tag `121+i` (0-6), `1280+(i-7)` (7-127), otherwise tag 102 with the definite pair `[i, fields]`; `I` uses `encodeInteger` (major type 0/1 up to 64 bits, tag 2/3 bignum with a chunked payload above); `B` uses `encodeBs` (64-byte chunks above 64 bytes).

**Delta:** The spec's List/Constr rule says "indefinite-length array" for every list; Haskell writes the empty list definite (`0x80`). The spec does not say that a `Constr` tag outside `Word64` is still encoded (as a cborg bignum) but never decodes again ("soft failure", Data.hs:151-160).

**Implications:** Follow Haskell: empty lists encode as `0x80`; out-of-range `Constr` tags encode with cborg's unchunked bignum and are rejected on decode.

**Our status:** Ported (m7.5.2, `encode_data`/`decode_data`), now owned by the uplc fork (`uplc.data_codec`) and imported through `vibe.cardano.core_types` (m7.5.2b). Verified byte-for-byte through the facade against plutus-core `test/CBOR/DataStability.hs`, every datum and redeemer in cardano-ledger's Alonzo/Babbage/Conway `golden/tx.cbor` and `golden/translations.cbor` (about 6,900 values), and 106 boundary cases answered by the plutus 1.71.0.0 `uplc` oracle (`packages/vibe-cardano/tests/plutus/data/`).

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 20. abfa2cc8

**Era:** alonzo

**Spec says:** TxBody is a product of 12 fields: (1) ℙ(TxIn) inputs, (2) Ix→TxOut indexed outputs, (3) [DCert] certificates, (4) Value forge, (5) ExUnits txexunits, (6) Coin txfee, (7) Slot×Slot validity interval, (8) Wdrl withdrawals, (9) Update proposals, (10) PPHash? optional, (11) RdmrsHash? optional, (12) MetaDataHash? optional.

**Haskell does:** AlonzoTxBody pattern has 14 fields: (1) Set TxIn (inputs), (2) Set TxIn (collateral inputs - not in spec), (3) StrictSeq TxOut (outputs as sequence, not Ix→TxOut map), (4) StrictSeq TxCert (certificates), (5) Withdrawals, (6) Coin (fee), (7) ValidityInterval, (8) StrictMaybe Update, (9) Set (KeyHash Guard) (required signers - not in spec), (10) MultiAsset (mint/forge - MultiAsset not full Value), 

**Delta:** Major structural divergences: (A) Spec has ExUnits in TxBody; Haskell does not (ExUnits are per-redeemer in the witness set instead). (B) Spec has separate PPHash? and RdmrsHash?; Haskell merges them into single ScriptIntegrityHash. (C) Haskell adds collateral inputs (Set TxIn), required signers (Set KeyHash), and optional Network fields not in spec. (D) Outputs are StrictSeq (positional indexing) rather than explicit Ix→TxOut map. (E) Forge/mint field is MultiAsset (no Ada component) rather tha

**Implications:** Python implementation must follow the Haskell/on-chain reality rather than the spec for serialization and validation correctness: (1) No ExUnits field in TxBody - execution units are per-redeemer in witnesses. (2) Use ScriptIntegrityHash as a single optional hash covering both protocol params and redeemers. (3) Include collateral inputs, required signers, and optional network ID fields. (4) Outputs should be a sequence (index derived from position) not an explicit map. (5) Mint/forge field shoul

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 21. b45f716e

**Era:** plutus

**Spec says:** Bytestrings in Plutus Data CBOR encoding must be serialised as sequences of blocks, each block at most 64 bytes long. Not all valid CBOR bytestring encodings are accepted — only those conforming to this chunking restriction.

**Haskell does:** `encodeBs` writes up to 64 bytes as one definite bytestring and longer values as an indefinite bytestring of 64-byte chunks (Data.hs:185-198). `decodeBoundedBytes` rejects any definite bytestring over 64 bytes, whether a `B` leaf, a bignum payload or an indefinite-string chunk (Data.hs:232-266). Indefinite strings with empty chunks are accepted; a nested indefinite chunk or a text chunk is rejected by cborg's `decodeBytes`.

**Delta:** The spec states the 64-byte rule only for encoding. Haskell also applies it to bignum payloads (`decodeBoundedBigInteger`), and short values are always definite, never a single indefinite chunk.

**Implications:** Match Haskell on both sides; the decoder must check every definite bytestring, including bignum payloads.

**Our status:** Ported (m7.5.2, `encode_data`/`decode_data`), now owned by the uplc fork (`uplc.data_codec`) and imported through `vibe.cardano.core_types` (m7.5.2b). Verified byte-for-byte through the facade against plutus-core `test/CBOR/DataStability.hs`, every datum and redeemer in cardano-ledger's Alonzo/Babbage/Conway `golden/tx.cbor` and `golden/translations.cbor` (about 6,900 values), and 106 boundary cases answered by the plutus 1.71.0.0 `uplc` oracle (`packages/vibe-cardano/tests/plutus/data/`).

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 22. b5aed901

**Era:** shelley

**Spec says:** The hash of the transaction metadata is included in the transaction body. Because it is part of the body, it is covered by all transaction signatures, enabling integrity checking and authentication of the metadata.

**Haskell does:** The provided Haskell code snippet `transDataHash safe = PV1.DatumHash (transSafeHash safe)` translates a SafeHash into a PV1.DatumHash. This is a datum hash translation function, not a metadata hash inclusion function. The actual metadata hash inclusion in the transaction body is handled elsewhere in the codebase (likely in the TxBody data type definition where an optional metadata hash field is i

**Delta:** The provided Haskell code does not implement the spec rule about metadata hash inclusion in the transaction body. It implements datum hash translation for Plutus, which is a different concept. The actual metadata hash inclusion is likely in the TxBody type definition (e.g., `adHash` or `txMDHash` field) and the body hash computation that feeds into signature verification.

**Implications:** For the Python implementation: (1) The metadata hash field must be included in the transaction body serialization so that it is covered by signatures. (2) Do not confuse datum hashes (Plutus script data) with metadata/auxiliary data hashes. (3) The Python TxBody class must have an optional metadata hash field, and CBOR serialization of the body must include it when present. (4) Signature verification must implicitly cover the metadata hash since it covers the entire body hash.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 23. b7d0bb22

**Era:** alonzo

**Spec says:** The UTxO-inductive rule checks that all inputs exist in UTxO: txins(txb) ⊆ dom(utxo). The spec only checks transaction inputs against the UTxO domain.

**Haskell does:** The Haskell implementation computes inputsAndCollateral = txins(txb) ∪ collateral(txb) and checks (txins txb) ∪ (collateral txb) ⊆ dom utxo. This means collateral inputs are also validated to exist in the UTxO, which is stricter than the spec's stated precondition 4.

**Delta:** The Haskell code validates that both regular inputs AND collateral inputs exist in the UTxO, whereas the spec rule only explicitly requires txins(txb) ⊆ dom(utxo). Additionally, the Haskell code includes several checks not in the extracted spec: (1) validateOutsideForecast for epoch info slot-to-UTC conversion, (2) validateOutputTooBigUTxO (max value size per output), (3) validateOutputBootAddrAttrsTooBig (bootstrap address attribute size ≤ 64), (4) validateWrongNetwork / validateWrongNetworkWit

**Implications:** Python implementation must: (1) validate collateral inputs exist in UTxO in addition to regular inputs, (2) implement all the additional network/size/forecast validations the Haskell code performs, (3) can skip the adaID forge check if the MultiAsset type structurally excludes Ada, (4) handle the IsValid True vs False branching for phase-2 validation failure (collateral processing).

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 24. c5cc6323

**Era:** plutus

**Spec says:** When inputs [V_1, ..., V_n] are compatible with the type signature αbar(b) = [τ_1, ..., τ_n] of built-in function b under some type substitution S, each input V_i is denotated at type T_i = S*(τ_i), the denotation of b under S is applied, and the result is reified back into a syntactic value.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** Cannot verify whether the implementation correctly performs type-directed denotation of each argument, applies the built-in's semantic function under the inferred type substitution, and reifies the result. The entire Eval(b, [V_1,...,V_n]) pipeline is unverified.

**Implications:** The Python implementation must correctly implement: (1) type unification to find substitution S such that [V_1,...,V_n] ≈_S αbar(b), (2) extension of S to each τ_i to produce concrete types T_i, (3) denotation of each V_i at type T_i, (4) application of ⟦b⟧_S to the denotations, and (5) reification of the result. Without reference code, we must test against the spec directly.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 25. c6cc26ef

**Era:** plutus

**Spec says:** When returning value V to a right frame containing VBuiltin(b, V̄, [ι]) where ι ∈ Uni# ∪ * (indicating the last expected argument is a base/ground type or kind *), transition to EvalCEK(s, b, V̄ ⌢ V) to evaluate the fully-saturated builtin.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** The implementation for this CEK return rule (builtin final term argument via right frame) is missing. The rule requires: (1) pattern matching on the top continuation frame being a right frame with VBuiltin, (2) checking that the remaining expected argument type list is a singleton [ι] with ι ∈ Uni# ∪ *, (3) appending the returned value V to the accumulated args V̄, and (4) transitioning to builtin evaluation.

**Implications:** The Python implementation must correctly handle this specific transition: when the last expected argument for a builtin is delivered via the return path, the builtin must be immediately evaluated with all accumulated arguments. The condition ι ∈ Uni# ∪ * distinguishes this final-argument rule from the non-final-argument accumulation rule. Getting this wrong could cause builtins to never execute or to execute with incomplete arguments.

**Our status:** Haskell 1.71: `returnCek (FrameAwaitArg fun ctx)` then `applyEvaluate` of a `VBuiltin` (`UntypedPlutusCore/Evaluation/Machine/Cek/Internal.hs`:903, :995). The uplc fork's CEK machine at the `vendor/uplc` pin passes the whole plutus 1.71.0.0 conformance corpus under vibe's strict runner (`packages/vibe-cardano/tests/plutus/conformance/test_conformance_1_71.py`, m7.5.6: textual and flat, result and budget, variant G with cost model E, no skips and no expected failures). The iterative machine with typed evaluation errors (theeldermillenial/uplc#16) is in vibe's pin since module 5.7b (PR #256, `vendor/uplc` at b683ab15).

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 26. ca99a5bb

**Era:** plutus

**Spec says:** CEK stack frames are: (1) force frame, (2) left application to term [_ (M,ρ)], (3) left application to value [_ V], (4) right application of value [V _], (5) constructor frame (constr i V̄ (M̄, ρ)), (6) case scrutinee frame (case (M̄, ρ)). These are the frames for the CEK machine as specified in the Plutus Core specification.

**Haskell does:** The Haskell Frame type defines: FrameApplyFun (Environment, Value) corresponding to [V _], FrameApplyArg (Environment, Term) corresponding to [_ N], FrameTyInstArg (Type) corresponding to {_ A} type instantiation, FrameUnwrap corresponding to (unwrap _), and FrameWrap for wrapping. It lacks: force frame, constructor frame (constr i V̄ (M̄, ρ)), and case scrutinee frame (case (M̄, ρ)). It has extra

**Delta:** Major structural divergence: (1) The spec defines 6 frame types for a modern Plutus Core CEK machine (with force, constr, case), while the Haskell code defines 5 different frame types for an older/different variant (with type instantiation, unwrap, wrap). (2) The spec's force frame is absent; instead FrameTyInstArg handles type-level application. (3) The spec's constructor and case frames are entirely missing from the Haskell code, suggesting this implementation predates the addition of sums-of-

**Implications:** The Python implementation should follow the spec, not this Haskell code. The Haskell code appears to be from an older or simplified CEK machine variant (possibly the untyped or typed lambda calculus subset without sums-of-products). For our Python implementation: (1) We must implement all 6 spec frame types including force, constr, and case. (2) We should NOT implement FrameTyInstArg, FrameUnwrap, or FrameWrap unless required by a different spec rule for the typed variant. (3) The distinction be

**Our status:** Haskell 1.71's untyped `Context` has the spec's frames: `FrameAwaitArg`, `FrameAwaitFunTerm`, `FrameAwaitFunConN`, `FrameAwaitFunValueN`, `FrameForce`, `FrameConstr`, `FrameCases` and `NoFrame` (`UntypedPlutusCore/Evaluation/Machine/Cek/Internal.hs`:724-745); the Haskell column above was read from the typed machine. The uplc fork's CEK machine at the `vendor/uplc` pin passes the whole plutus 1.71.0.0 conformance corpus under vibe's strict runner (`packages/vibe-cardano/tests/plutus/conformance/test_conformance_1_71.py`, m7.5.6: textual and flat, result and budget, variant G with cost model E, no skips and no expected failures). The iterative machine with typed evaluation errors (theeldermillenial/uplc#16) is in vibe's pin since module 5.7b (PR #256, `vendor/uplc` at b683ab15).

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 27. cb8494a7

**Era:** shelley

**Spec says:** Perf_E is the ratio of actual blocks produced in Epoch E to the expected average number of blocks that should be produced in an Epoch, derived from the number of slots in the Epoch.

**Haskell does:** The Haskell test (alicePerfEx9) computes performance using the `likelihood` function which takes (blocks, leaderProbability, epochSize) — this is a log-likelihood computation, not a simple ratio. The leaderProbability itself factors in activeSlotCoeff, pool relative stake, and the decentralisation parameter d. This is more sophisticated than a simple ratio: it's a probabilistic model of expected b

**Delta:** The spec describes Perf_E as a simple ratio (actual/expected), but the implementation uses a likelihood-based probabilistic model that accounts for per-pool leader probability (which depends on stake, active slot coefficient, and decentralisation parameter). The 'expected average' in the spec is operationalized as a binomial likelihood rather than a simple division.

**Implications:** The Python implementation must use the likelihood function (essentially a binomial/Poisson log-likelihood over epoch slots) rather than implementing a naive ratio. The function signature is likelihood(blocks, leader_probability, epoch_size) where leader_probability = leaderProbability(activeSlotCoeff, poolRelativeStake, d). Getting the math wrong here would produce incorrect pool reward calculations.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 28. de4cb349

**Era:** plutus

**Spec says:** EvalCEK(s, b, [V_1,...,V_n]) evaluates a fully-saturated builtin by calling Eval(b, [V_1,...,V_n]). On error, the CEK machine transitions to the error state. On success with result (V' | V'_1,...,V'_m), it pushes AppLeftFrames for extra values V'_m...V'_1 onto the stack and returns V'.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** Cannot verify implementation correctness since no Haskell code was provided. The spec describes a specific stack manipulation pattern where extra result values are pushed as application frames in reverse order (V'_m outermost/top, V'_1 innermost/closest to original stack s).

**Implications:** Python implementation must: (1) correctly invoke the builtin evaluator, (2) handle error results by transitioning to the CekError state, (3) on success with extra values, push AppLeftFrames in the correct order (V'_m on top down to V'_1), and (4) transition to the Return state with the primary value V'. The frame ordering is critical — V'_1 is applied first to V', then V'_2 to that result, etc.

**Our status:** Haskell 1.71: `evalBuiltinApp` (`UntypedPlutusCore/Evaluation/Machine/Cek/Internal.hs`:1052). The uplc fork's CEK machine at the `vendor/uplc` pin passes the whole plutus 1.71.0.0 conformance corpus under vibe's strict runner (`packages/vibe-cardano/tests/plutus/conformance/test_conformance_1_71.py`, m7.5.6: textual and flat, result and budget, variant G with cost model E, no skips and no expected failures). The iterative machine with typed evaluation errors (theeldermillenial/uplc#16) is in vibe's pin since module 5.7b (PR #256, `vendor/uplc` at b683ab15).

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 29. e1c57fb3

**Era:** shelley

**Spec says:** T_E = Distr_E × T, where T is the Treasury Top Slice Percentage (10%), and T_E is expected to be ADA 384K. This amount is deducted from the total distribution before rewards are allocated to StakePools.

**Haskell does:** No implementing Haskell code was found for this specific treasury top slice calculation.

**Delta:** Cannot verify whether the implementation correctly applies the formula T_E = Distr_E × T, whether it uses integer arithmetic (floor/truncation) for the lovelace computation, or whether the deduction happens before stake pool reward distribution. The rounding behavior is particularly important since Distr_E × T may not yield an exact integer in lovelace.

**Implications:** The Python implementation must: (1) implement T_E = Distr_E × T with the correct rounding/truncation semantics (likely floor to lovelace), (2) ensure T_E is deducted from Distr_E before any stake pool reward calculation, (3) use T = 0.10 (or the protocol parameter tau) as the treasury fraction. Without reference Haskell code, the rounding behavior should be tested against known on-chain values or golden test vectors from the Cardano testnet.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 30. ebe8d68d

**Era:** plutus

**Spec says:** The extended universe of polymorphic types U# is defined inductively as U#_0 = Uni_0 ∪ Var_#, then closed under type operators, yielding U# = ⋃{U#_i : i ∈ N+}. This allows type variables from Var_# to appear anywhere ground types could appear in built-in type expressions.

**Haskell does:** No implementing Haskell code was found for this rule.

**Delta:** No implementation exists to compare against. The spec defines a fundamental type universe construction that must be faithfully represented in any implementation — ground built-in types and #-variables as the base, with recursive application of type operators to build polymorphic types.

**Implications:** The Python implementation must: (1) represent the base universe Uni_0 of ground built-in types, (2) represent Var_# (hash-variables / polymorphic type variables), (3) allow type operators to be applied to elements of U# recursively, (4) ensure that membership in U# is decidable (i.e., we can validate that a given type expression is well-formed in U#), and (5) clearly distinguish U# from the monomorphic universe Uni (which does not contain Var_# elements).

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 31. ef1e8117

**Era:** shelley

**Spec says:** Pool^% = Pool^Tot / Ada^Circ, where Ada^Circ is the total ADA in circulation. The denominator is all circulating ADA.

**Haskell does:** The PoolDistr type uses pdTotalActiveStake (total stake delegated to registered stake pools, plus proposal-deposits) as the denominator, not total circulating ADA. The individualPoolStake Rational is computed as pool's stake / pdTotalActiveStake. The existing test confirms this: bobPoolStake = bobInitCoin / activeStakeEx5, where activeStakeEx5 is the total active (delegated) stake, not total circu

**Delta:** The denominator differs: spec says Ada^Circ (all circulating ADA), but implementation uses total active delegated stake (which excludes undelegated ADA, ADA in the reserves, treasury, etc.). Additionally, pdTotalActiveStake includes proposal-deposits which are not mentioned in the spec formula.

**Implications:** Python implementation must use total active delegated stake as the denominator (not total circulating ADA) to match the Haskell implementation. The pool stake fraction is relative to delegated stake, not circulating supply. Proposal deposits are added to the total active stake denominator. This is a significant semantic difference from the spec that affects reward calculations.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 32. f74b4772

**Era:** plutus

**Spec says:** The Constr case of the Data type is encoded using CBOR tags based on an early version of a proposed CBOR extension for discriminated unions (CBOR alternatives). The encoding scheme maps constructor indices to specific CBOR tags: indices 0-6 map to tags 121-127, indices 7-127 map to tags 1280-1400, and all other indices use tag 102 with a general two-element list encoding.

**Haskell does:** `decodeConstr` (Data.hs:286-307) reads the tag with `decodeTag64`, so non-minimal tag heads are accepted; tags 121-127 map to 0-6 and 1280-1400 to 7-127; tag 102 needs a definite length-2 (or indefinite, then a break) outer list whose first element is a `Word64` (major type 0 only; bignums and negatives are rejected). Any other tag fails, including tag 2/3 written with a long head, because cborg classifies only the one-byte heads `0xc2`/`0xc3` as bignums.

**Delta:** The spec does not say how the decoder treats non-canonical forms: Haskell accepts non-minimal heads and tag-102 forms for small indices, and rejects out-of-`Word64` indices that the encoder can still produce.

**Implications:** Decode with cborg's lenient head rules; keep original bytes wherever a hash is taken (ledger `Data era`, module 1.6).

**Our status:** Ported (m7.5.2, `encode_data`/`decode_data`), now owned by the uplc fork (`uplc.data_codec`) and imported through `vibe.cardano.core_types` (m7.5.2b). Verified byte-for-byte through the facade against plutus-core `test/CBOR/DataStability.hs`, every datum and redeemer in cardano-ledger's Alonzo/Babbage/Conway `golden/tx.cbor` and `golden/translations.cbor` (about 6,900 values), and 106 boundary cases answered by the plutus 1.71.0.0 `uplc` oracle (`packages/vibe-cardano/tests/plutus/data/`).

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 33. f75021ca

**Era:** plutus

**Spec says:** Unload(ρ, M) performs iterated capture-avoiding substitution: for an environment ρ = [x₁ ↦ V₁, …, xₙ ↦ Vₙ], it substitutes unload(Vᵢ) for xᵢ in M, with the rightmost (most recent) bindings substituted first. Each Vᵢ is first recursively discharged from a CEK value to a Plutus Core term via unload before substitution.

**Haskell does:** No implementing Haskell code was found for this rule. The CEK machine in the Haskell reference implementation likely implements this as part of its discharge/readback mechanism, but the specific code was not provided for analysis.

**Delta:** Cannot confirm whether the Haskell implementation matches the spec regarding: (1) substitution order (rightmost-first), (2) capture-avoiding substitution correctness, (3) recursive discharge of nested CEK values before substitution. The absence of code means we must implement purely from the spec.

**Implications:** The Python implementation must: (1) implement Unload as iterated substitution over all environment bindings, (2) ensure rightmost-first substitution order (which matters if the environment has shadowed bindings or if substitution order affects capture-avoidance), (3) recursively call unload on each CEK value before substituting, (4) use proper capture-avoiding substitution (alpha-renaming bound variables as needed to avoid capture).

**Our status:** Haskell 1.71: `dischargeCekValue` (`UntypedPlutusCore/Evaluation/Machine/Cek/Internal.hs`:657). The uplc fork's CEK machine at the `vendor/uplc` pin passes the whole plutus 1.71.0.0 conformance corpus under vibe's strict runner (`packages/vibe-cardano/tests/plutus/conformance/test_conformance_1_71.py`, m7.5.6: textual and flat, result and budget, variant G with cost model E, no skips and no expected failures). The iterative machine with typed evaluation errors (theeldermillenial/uplc#16) is in vibe's pin since module 5.7b (PR #256, `vendor/uplc` at b683ab15).

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 34. f88285fa

**Era:** plutus

**Spec says:** When returning VBuiltin(b, V̄, (ι :: η)) into a force frame and ι ∈ QVar, transition to s ◁ VBuiltin(b, V̄, η), consuming the type argument by dropping ι from expected args while keeping accumulated values V̄ unchanged.

**Haskell does:** No implementing Haskell code was found for this rule. The implementation may exist in the CEK machine module but was not provided for analysis.

**Delta:** Cannot verify implementation correctness since no Haskell code was provided. Key concerns: (1) whether the QVar check is correctly implemented, (2) whether V̄ is truly left unchanged, (3) whether the distinction between this rule (non-final type arg) and a saturated builtin type arg rule is correctly handled.

**Implications:** The Python implementation must: (1) correctly distinguish QVar (type/polymorphic) arguments from term arguments in the expected args list of VBuiltin, (2) only drop the head of expected args without modifying accumulated values V̄, (3) transition to return state (not compute) after consuming the type arg, (4) handle the case where force is applied to a non-QVar head as an error rather than silently consuming it.

**Our status:** Haskell 1.71: `forceEvaluate` of a `VBuiltin` (`UntypedPlutusCore/Evaluation/Machine/Cek/Internal.hs`:963). The uplc fork's CEK machine at the `vendor/uplc` pin passes the whole plutus 1.71.0.0 conformance corpus under vibe's strict runner (`packages/vibe-cardano/tests/plutus/conformance/test_conformance_1_71.py`, m7.5.6: textual and flat, result and budget, variant G with cost model E, no skips and no expected failures). The iterative machine with typed evaluation errors (theeldermillenial/uplc#16) is in vibe's pin since module 5.7b (PR #256, `vendor/uplc` at b683ab15).

**Discovered during:** Phase 1 pipeline + M6.10 audit

---


## 35. Plutus availability by (ledger language, protocol version)

**Spec reference:** Plutus Core specification, chapter "Plutus Core on Cardano", sections "Protocol versions" and "Ledger languages" (tables "Introduction of Plutus Core language versions" and "Introduction of built-in functions and types"), `vendor/plutus/doc/plutus-core-spec/cardano/versions.tex`

**Era:** plutus (Alonzo through Conway; PV 5 to 11)

**Spec says:** Features are cumulative across ledger languages and protocol versions: "once we add a feature for any given protocol version/ledger language, we also make it available for all subsequent protocol versions/ledger languages". The tables stop at PV 10: Plutus Core 1.0.0 from PlutusV1 at 5.0 and 1.1.0 from PlutusV3 at 9.0; batch 1 (V1, 5.0), batch 2 (V2, 7.0), batch 3 (V2, 8.0), batch 4 (V3, 9.0), batch 5 (V3, 10.0). No constant bounds are tied to a protocol version.

**Haskell does:** plutus-ledger-api 1.71 `PlutusLedgerApi.Common.Versions` keeps one table per ledger language and drops the cross-language assumption (its Note "New builtins/language versions and protocol versions"). `builtinsIntroducedIn` (Versions.hs:320-351) gives PlutusV2 batch 4b (`IntegerToByteString`, `ByteStringToInteger`) at PV 10, PlutusV1 batches 2-6 and PlutusV2 batches 4a, 5 and 6 at PV 11 (van Rossem), PlutusV3 batch 6 at PV 11, and batch 7 only at `futurePV`. `plcVersionsIntroducedIn` (:362-385) gives Plutus Core 1.1.0 to PlutusV1 and V2 at PV 11 and 1.2.0 to every language at PV 12. `maxBoundsByPV` (:397-401) limits a constant's type tags to 32 and a `constr` tag to 1024 from PV 11.

**Delta:** The spec tables predate van Rossem and omit batch 4b for PlutusV2 at PV 10, batch 6, the retroactive PV 11 extension of PlutusV1/V2 (builtins and Plutus Core 1.1.0) and the PV 11 deserialisation bounds. Read literally, the spec would reject at PV 11 PlutusV1/V2 scripts that Haskell accepts.

**Implications:** Availability is decided by the per-language tables of plutus-ledger-api 1.71, ported table for table in `uplc.ledger_api.versions` (moved from vibe by m7.5.2b; vibe imports it through `vibe.cardano.core_types`) and checked against the Haskell `Versions.hs` and `Spec/Versions.hs` in the fork's suite; vibe's `tests/plutus/test_ledger_api_haskell_pin.py` checks that the fork's frozen sources equal vibe's `vendor/plutus` byte for byte and re-parses the enums and PV names from it. The major protocol version passed in must be the ledger's current `pvMajor`; a wrong PV flips availability of batch 4b-6, Plutus Core 1.1.0 and the bounds.

**Our status:** Tables ported (m7.5.3). They take effect when `deserialiseScript` (m7.5.7) uses them in `checkBuiltin`, `checkConstant` and `checkConstr`. Batch 6 (m7.5.5c): at the vendor/uplc pin the fork's `deserialiseScript` (then `unflatten(script, ledger_language=, protocol_version=)`, re-exported by `vibe.cardano.core_types`) rejects flat tags 87-100 for PlutusV1, V2 and V3 at protocol version 10 with `CBORDeserialiseError` and accepts them at 11 (the fork's `tests/test_batch6_builtins.py`); batch 7 (tags 101-105, `futurePV`) is rejected at each protocol version tested: 9, 10, 11, 12 and 1000. Since module 5.7b the facade's `deserialiseScript` is `deserialise_script` (`uplc.ledger_api.serialised_script`), and the PV 10 rejection is checked against the ledger oracle: in the uplc fork's `ledger_api_1.71.0.0.golden.json` corpus rows, the 528 PlutusV1-V3 cases of the batch-6 builtin files are rejected at protocol versions 9 and 10 and accepted at 11, and `packages/vibe-cardano/tests/plutus/test_ledger_api_eval_haskell.py` runs `decode_plutus_runnable` on every corpus row.

**Discovered during:** M7 rework, module 5.3 (versions and parameter names)

---


## 36. Language views: a language with no cost model, and where the evidence comes from

**Spec reference:** Conway CDDL, comment on `script_data_hash` (`vendor/cardano-ledger/eras/conway/impl/cddl/data/conway.cddl:550-613`, "language views CDDL"); Alonzo ledger spec, `hashScriptIntegrity`

**Era:** Alonzo through Conway

**Spec says:** The language views are `{ * language => script_integrity_data }`, canonically encoded with keys sorted shortest first and then bytewise. PlutusV1's tag is `4100` and its parameters are an indefinite list wrapped in a bytestring ("our apologies"); PlutusV2 and V3 use the plain tag and a definite list. "Each Plutus language represented inside a transaction must have a cost model in the cost_models protocol parameter in order to execute, regardless of what the script integrity data is."

**Haskell does:** `getLanguageView` (`Alonzo/PParams.hs:554-573`) encodes `maybe encodeNull encodeCostModel` of `costModelsValid`, so a language used by the transaction but absent from the protocol parameters gets the view `params = f6` (CBOR `null`; for PlutusV1 the bytestring `41f6`). `encodeLangViews` (`:575-585`) writes a definite map of the `Set`'s views, sorted with `shortLex` on the tag. `hashScriptIntegrity` (`Alonzo/Tx.hs:428-460`) hashes `originalBytes` of the redeemers, the datum bytes only if there are datums, and those views.

**Delta:** The CDDL does not say what the view of a language without a cost model is. Haskell hashes `null` for it, so the transaction fails `PPViewHashesDontMatch` (or, with a matching hash, fails later when the script has no cost model) instead of the view being undefined.

**Implications:** `get_language_view` encodes `null` for a missing cost model. The cardano-ledger `golden/tx.cbor` files cannot verify any of this: their `scriptIntegrityHash` is `mkDummySafeHash 42`, not a computed hash. The evidence is `Golden.hs` (`exampleLangDepViewPV1/PV2`) and the oracle's `PPViewHashesDontMatch` answers for crafted V1/V2/V3 transactions (`packages/vibe-cardano/tests/plutus/test_cost_models_haskell.py`).

**Our status:** Ported (m7.5.8); the Golden.hs vectors and seven oracle hashes match. `hashScriptIntegrity` over the transaction's original redeemer and datum bytes is ported too (m7.1.10a, SER-11): see the serialization gap "the script integrity hash is over the witness set's original redeemer and datum bytes".

**Discovered during:** M7 rework, module 5.8 (cost models and language views)

---

## 37. Cost-model parameter counts: plutus 1.71 warns, it does not reject

**Spec reference:** Alonzo ledger spec, `CostModel` (a total map from parameter names to integers); plutus-ledger-api 1.71 `PlutusLedgerApi.Common.ParamName.tagWithParamNames`

**Era:** Alonzo through Conway

**Spec says:** A cost model assigns a value to every parameter of its language.

**Haskell does:** `mkCostModel` (`CostModels.hs:344-359`, through `mkCostModelLazy`) calls `mkEvaluationContext`, whose `tagWithParamNames` (plutus 1.71, `ParamName.hs`) only records `CMTooFewParamsWarn` or `CMTooManyParamsWarn`: missing parameters are filled with `maxBound :: Int64` and extra ones are dropped. A `CostModelApplyError` can come only from `applyCostModelParams`. The counts are enforced elsewhere: `decodeCostModelLegacy` before protocol version 9 (exactly 166 for PlutusV1, 175 for PlutusV2, `CostModels.hs:391-409`), and `costModelFromMap`/`validateCostModel` for the JSON form.

**Delta:** The m7.5.8 brief said to validate a cost model "by its parameter count only". In 1.71 the count never fails the evaluation context. A 166-value PlutusV1 model (the on-chain size; 1.71 has 351 names) is valid and carries a warning.

**Implications:** `mk_cost_model` rejects values outside Int64 itself; everything else is plutus-ledger-api's `mkEvaluationContext`, the uplc fork's `mk_evaluation_context` (module 5.7b, through `vibe.cardano.core_types`), whose warnings the ledger drops (`fst <$> runWriterT`) and whose `CostModelApplyError` (the fork's class) is the only other rejection. The pre-9 exact counts are in `decode_cost_models_failing`, checked against the oracle's messages ("Expected array with 166 entries, but encoded array has 165 entries.").

**Our status:** Ported (m7.5.8); the evaluation context is plutus-ledger-api's since module 5.7b.

**Discovered during:** M7 rework, module 5.8 (cost models and language views)

---

## 38. Builtin semantics variants: the spec has two, plutus-core 1.71 has seven

**Spec reference:** Plutus Core specification (plutus 1.71.0.0, `doc/plutus-core-spec/cardano/cardano.tex` "Built-in semantics variants", table `bs-variants`; `versions.tex` table `bs-introduction`; `builtins1.tex` note `consbytestring`)

**Era:** Alonzo onwards (every Plutus ledger language)

**Spec says:** There are two variants. They differ only in `consByteString`: variant 1 reduces the first argument modulo 256, variant 2 fails unless it is in 0..255. PlutusV1 uses variant 1 and PlutusV3 variant 2. The table has no PlutusV2 row and no dependence on the protocol version.

**Haskell does:** `BuiltinSemanticsVariant DefaultFun` has seven variants, A to G (`PlutusCore/Default/Builtins.hs:1084-1091`):

- `consByteString` uses `consByteStringMeaning_V1` (modulo 256) under A, B, D and F, and `_V2` (`Word8`) under C, E and G (`Builtins.hs:1313-1320`).
- `appendString`, `equalsString` and `encodeUtf8` use `_V2` under D to G, which costs the text by its UTF-8 byte length (`TextCostedByByteLength`) instead of its character count (`Builtins.hs:1519-1605`).
- `ensurableInteger` (D and E, `Builtins.hs:2806-2811`) makes the arguments of the nine integer builtins, and the first argument of `consByteString` under D, `CInteger`. Unlifting one outside [-2^262143, 2^262143 - 1] fails (`PlutusCore/Default/Universe.hs:905-916`, bounds in `Universe/Cardano.hs:9-15`). The results stay `Integer`, so a sum can pass the bound; it fails only when it is passed to one of those nine builtins.
- `ensurableByteString` (D to G, `Builtins.hs:2813-2820`) makes most bytestring arguments `CByteString`, at most 65536 bytes (`Universe.hs:931-941`). It also narrows `constrData`'s tag to `Word64` and the shift and rotate amounts to `Int`, limits `writeBits`'s input to 4096 bytes, and makes the BLS12-381 `scalarMul` scalars bounded (`scalarMulE`).
- plutus-ledger-api's `mkEvaluationContext` selects the variant (`PlutusLedgerApi/V1..V4/EvaluationContext.hs`). PlutusV1 and PlutusV2 use A before protocol version 9, B before 11, D before 12 and F after. PlutusV3 uses C before 11, E before 12 and G after. PlutusV4 always uses G.
- The machine and builtin costs of F are those of D, and those of G are those of E (`ExBudgetingDefaults.hs:151-159`).

**Delta:** The spec describes only the A/B versus C split of `consByteString`. It says nothing about variants D to G, the integer and bytestring argument bounds, byte-length string costing, the PlutusV2 row, or the protocol-version boundaries.

**Implications:** Follow Haskell, not the spec. From protocol version 11, PlutusV1 and PlutusV2 scripts run under D and PlutusV3 scripts under E. Both bound integer arguments, so a script that computes an integer past 2^262143 and passes it to an integer builtin fails there, where the spec says it succeeds.

**Our status:** Ported in the uplc fork (m7.5.5a, theeldermillenial/uplc#12): `uplc.semantics`, `uplc.builtin_semantics`, and the variant selection in `uplc.ledger_api.machine_parameters`. It is checked against 213 builtin cases recorded from plutus 1.71.0.0 `uplc` under each of A to G, and against the 945 corpus cases under A to F. Since module 5.7b vibe reaches it through `vibe.cardano.core_types`: the facade's `mk_evaluation_context` builds the variant caches and `evaluate_script_restricting` / `evaluate_script_counting` pick the variant by protocol version.

**Discovered during:** M7 rework, module 5.5a review (builtins-core-variants)

---

## 39. Batch 6: operand bounds on expModInteger and the multi-scalar multiplications

**Spec reference:** Plutus Core specification (plutus 1.71.0.0, `doc/plutus-core-spec/cardano/builtins6.tex`, table "Built-in functions, Batch 6 (1)", notes "Modular Exponentiation" and "BLS12-381 multi-scalar multiplication")

**Era:** Conway from protocol version 11 (van Rossem), every Plutus ledger language that has batch 6

**Spec says:** `expMod(a, e, m)` is defined for all integers: `a^e mod m` if `m > 1` and `e >= 0`, the inverse power if `e < 0` and `gcd(a, m) = 1`, an error if `e < 0` and `gcd(a, m) != 1`, `0` if `m = 1`, and an error if `m <= 0`. `bls12_381_G1_multiScalarMul` and `bls12_381_G2_multiScalarMul` cannot fail: they return `n_1 a_1 + ... + n_r a_r` with `r = min(k, l)`, truncating the longer list.

**Haskell does:** `PlutusCore.Crypto.ExpMod.expMod` (plutus-core 1.71.0.0, `Crypto/ExpMod.hs`) fails with "invalid modulus" when `m > 2^8191 - 1`, returns `0` when `m == 1`, fails with "0 is not invertible" when `b == 0` and `e < 0` (before any bounds check, so an oversized negative exponent with a zero base gets this error), and then fails with "out of bounds" when the base or the exponent is outside `[-2^8191, 2^8191 - 1]` (`Crypto/ExpMod.hs:17-35`). The `ExpModInteger` meaning (`Default/Builtins.hs:2332-2345`) fails earlier on a negative modulus. `G1.multiScalarMul` and `G2.multiScalarMul` (`Crypto/BLS12_381/G1.hs:211-214`, `G2.hs:168-171`) fail when any scalar in the whole list is outside `[-2^4095, 2^4095 - 1]` (`msmScalarOutOfBounds`, `Crypto/BLS12_381/Bounds.hs:8-24`). That includes scalars past the end of the shorter list, before the lists are zipped.

**Delta:** The spec has no operand bounds for either builtin. Under the spec, `expModInteger` with a modulus, base or exponent past 8192 bits succeeds; Haskell fails it unless `m == 1`. Under the spec, a multi-scalar multiplication with a scalar past 4096 bits succeeds, even when that scalar is dropped by the truncation; Haskell fails it.

**Implications:** Follow Haskell: check in Haskell's guard order (modulus, `m == 1`, zero base with a negative exponent, then the base and exponent bounds), and check every scalar before zipping. A script that passes an oversized operand fails in Haskell where the spec says it succeeds.

**Our status:** Ported in the uplc fork (m7.5.5c, theeldermillenial/uplc#12, at the vendor/uplc pin). The Haskell answers are in the fork's `tests/golden/batch6_builtins.golden.json`, recorded from plutus 1.71.0.0 `uplc` (results and budgets), and `tests/test_batch6_builtins.py` checks them. The cases at and past the `expMod` bounds (`mod-at-bound`, `mod-oob`, `exp-oob`, `base-at-min-bound`, `base-past-min-bound`, `mod-one`) and the scalar bounds (`max-scalar`, `min-scalar`, `scalar-too-big`, `scalar-too-small`, `too-big-unzipped` for G1 and G2) agree.

**Discovered during:** M7 rework, module 5.5c (builtins batch 6, Value and Array)

---


## Deliberate deviations (vibe-node vs Haskell)

The entries below come from the kept-divergence review of 2026-12-21 and are updated for Elder Millenial's [technology decisions of 2026-12-22](../../development/rework-plan.md#technology-decisions-2026-12-22). The status values are defined in the [gap analysis](../gap-analysis.md#deliberate-deviations-found-in-the-2026-12-21-review). Iterative evaluation is recorded under [serialization](serialization.md#serialization-iterative-decoders-and-evaluators-where-haskell-recurses).

## Plutus — the evaluator is Python (Elder's uplc fork), not compiled code

**Spec reference:** Plutus Core specification (CEK machine); Haskell: plutus-core 1.71 `UntypedPlutusCore.Evaluation.Machine.Cek.Internal`, called through `evaluateScriptRestricting`.

**Era:** Alonzo onwards

**Spec says:** defines the CEK machine's results and costs, not its speed.

**Haskell does:** runs a GHC-compiled CEK machine with native bignum and `ByteString` builtins.

**Delta:** vibe-node evaluates scripts in Python. Under B5 the evaluator is Elder's uplc fork, fixed in the fork to match plutus 1.71 (the work of #181, #182 and #183 moves there). A native CEK (B6) is planned in the Backlog, in Rattle or Rust.

**Implications:** results and budgets must be identical, checked against the plutus-conformance corpus. Speed is a validity question because the 11.2.4 mempool has wall-clock timeouts (see [mempool](mempool.md#mempool-python-validation-speed-under-haskells-wall-clock-mempool-timeouts)): the worst measured script took 2.6 to 3.4 times the 250 ms timing gate.

**Status:** kept by decision (B5); native CEK in the Backlog (B6). Provenance (review finding PLU-15, closed by M7.5.10 under B5): the fork is Elder Millenial's, MIT-licensed (`vendor/uplc/LICENSE.txt`), its copied plutus sources listed in `vendor/uplc/NOTICE.md`; uplc#17 removed its legacy text dialect, and at the pin (c425ecff, the uplc#22 merge) no file of the fork cites another implementation. Its known differences from plutus 1.71, each with whether the ledger path reaches it, are in `vendor/uplc/docs/divergences.md`.

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Plutus — integer builtins and budgets use CPython `int` with emulated truncation and saturation

**Spec reference:** Plutus Core specification, built-in integer functions; Haskell: GHC `Integer` (GMP), `quot`/`rem` truncating and `div`/`mod` flooring; budgets in `CostingInteger` (`SatInt`, saturating `Int64`); `ExMemoryUsage` in machine words.

**Era:** Alonzo onwards

**Spec says:** integers are unbounded; budget arithmetic saturates.

**Haskell does:** as the spec, on GMP and a saturating 64-bit type.

**Delta:** Python `int` with explicit truncating `quot`/`rem` and explicit saturating budget arithmetic (modules 5.4 and 5.5a).

**Implications:** exact if ported faithfully; the corpus budgets catch mistakes. CPython bigints are slower than GMP on huge operands, which adds to the timing-gate risk.

**Status:** kept by decision. The integer builtins, with the `ensurableInteger` bounds of semantics variants D and E, are in the uplc fork since m7.5.5a (theeldermillenial/uplc#12): the plutus 1.71.0.0 conformance corpus passes eval 1009/0 and budget 1009/0 at variant G with cost model E, and the integer cases recorded from plutus 1.71.0.0 `uplc` under variants A-G match in result, and in budget where Haskell succeeds. The variant bounds are gap 38. The budget side (`SatInt` saturation in Haskell's order, the `ExMemoryUsage` size streams including `maxBound` for pairs and 100-character chunks for strings, element-wise `CostStream` spending, the 1.71 cost models A-E): ported in the uplc fork (m7.5.4, master 9f95730); in vibe's pin since module 5.7b moved it to the uplc#18 merge (b683ab15).

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Plutus — crypto builtins go through Python bindings (python-secp256k1, pyblst), not cardano-crypto-class FFI

**Spec reference:** Plutus Core specification, built-in functions `verifyEcdsaSecp256k1Signature`, `verifySchnorrSecp256k1Signature` and the BLS12-381 builtins; Haskell: `PlutusCore.Crypto.Secp256k1` and `PlutusCore.Crypto.BLS12_381.{G1,G2,Pairing}` through cardano-crypto-class FFI to libsecp256k1 v0.3.2 and blst (cardano-node pins v0.3.14 and v0.3.15).

**Era:** Babbage onwards (secp256k1), Conway onwards (BLS12-381)

**Spec says:** fixes the input sizes and the failure cases.

**Haskell does:** checks sizes first (33-byte ECDSA key, 32-byte message, 64-byte signature, 32-byte x-only Schnorr key) and calls the C libraries.

**Delta:** vibe-node calls the same C cores through Python bindings: python-secp256k1-cardano over a host libsecp256k1, pyblst (a Rust binding with blst compiled in) and PyNaCl (libsodium bundled) for Ed25519. They are dependencies of the uplc fork, which owns the Plutus evaluation layer, not direct vibe-node dependencies. B7 pins the binding and library versions.

**Implications:** the size checks come before the C call, as in Haskell: the commit vibe-node pins already rejects a 65-byte ECDSA key, and fork master (theeldermillenial/uplc#14) runs every check in Haskell's order with Haskell's messages, including the 48/96-byte BLS uncompress inputs and the 255-byte DST bound (`PlutusCore/Crypto/BLS12_381/G1.hs:177-179`). The remaining risks are a missing library at the current pin and a host library version that differs from the ones cardano-node pins; both are separate entries below. The pyblst pin is done (M7.5.5b, VNODE-467): PyPI's pyblst 0.3.15 compiles in blst 0.3.16, so the uplc fork pins the theeldermillenial/pyblst fork (uplc#24), which compiles blst v0.3.15 (`6d960cd0`, portable, as iohk-nix builds it) and reports it as `BLST_VERSION`. The Haskell-verdict differential for PyNaCl's Ed25519 (decision B4) is done: no disagreement (Status).

**Status:** kept by decision (B7). M7.5.5b: size checks and fail-fast in the uplc fork (#14, 458566f), in vibe-node since the pin moved to the uplc #18 merge (b683ab15, module 5.7b). Evidence: 49 secp256k1 and Ed25519 boundary programs (31/32/33/34-byte keys, 63/65-byte signatures, 31/33-byte messages, a 65-byte uncompressed ECDSA key, off-curve and x >= p keys, r or s = n, high s, Ed25519 small-order keys and s + L) agree with Haskell plutus 1.71.0.0 `uplc` under semantics variants E and G, budgets included (fork `tests/golden/crypto_boundaries.golden.json`). The earlier pin (f334fd9) already gave Haskell's answer on all 98 of them (49 programs, E and G) when libsecp256k1 0.3.2 was loaded; only the failure message could differ there (its ECDSA code checked all three sizes before it parsed the key, where Haskell parses the key first). The BLS12-381 boundaries (an empty, a 255-byte and a 256-byte DST; off-curve, out-of-group, too-short and too-long points) are plutus-conformance corpus cases: the fork's `tests/golden/corpus_variants.golden.json` (f334fd9) holds Haskell's answers for them under A to F, the corpus itself gives G, and vibe's corpus runner passed all 44 of their eval and budget tests at the pin (the old `tests/conformance/test_uplc_conformance.py`; m7.5.6's strict runner, `packages/vibe-cardano/tests/plutus/conformance/test_conformance_1_71.py`, passes the whole corpus). Ed25519 (decision B4, wave X): `verifyEd25519Signature` at the pin (a87125d1; passing again at 2e74e803, M7.5.5b) gives the verdict of the IOG libsodium `dbb48cce` (cardano-base `verifyDSIGN`, Cardano/Crypto/DSIGN/Ed25519.hs:198-210) on all 103,110 cases of M7.1.2's corpus: 222 Wycheproof and speccheck vectors (12 wrong-size signatures fail with "Ed25519 signature verification: Invalid signature."), 2,888 crafted edge cases (small-order and non-canonical A and R, S >= L, mixed-order points, messages up to 1 MiB) and 100,000 seeded mutations; the crafted and external cases agree as CEK programs under A to G too, where a message over 65,536 bytes fails at `CByteString` unlifting in D to G (`packages/vibe-cardano/tests/plutus/test_ed25519_builtin_haskell_corpus.py`).

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Plutus — the uplc pin before #14 turned a missing crypto library into a script failure

**Spec reference:** Plutus Core specification, built-in functions `verifyEcdsaSecp256k1Signature`, `verifySchnorrSecp256k1Signature` and the BLS12-381 builtins (each either returns a result or fails the script on bad input; a missing implementation is not a case). Haskell: plutus-core 1.71 `plutus-core.cabal` flag `with-crypto` (default on, as cardano-node builds it); `PlutusCore/Crypto/Secp256k1.hs:44-106` and `PlutusCore.Crypto.Utils.cryptoDisabled` for the flag-off build.

**Era:** Babbage onwards (secp256k1), Conway onwards (BLS12-381)

**Spec says:** a builtin call fails only for the input reasons the spec lists.

**Haskell does:** links libsecp256k1, blst and libsodium at build time. A node that cannot find them does not build or start, so a builtin call never fails for a missing library. In a build with the flag off (`-with-crypto`) the builtins call `cryptoDisabled`, which is `error`: it aborts the evaluation, not the script.

**Delta:** the uplc commit vibe-node pinned until module 5.7b (f334fd9) imported `pysecp256k1`, `pysecp256k1.schnorrsig` and `pyblst` inside `try`/`except ImportError` and continued without them. A secp256k1 or BLS12-381 builtin call then raised inside the CEK machine, which reported a script failure. Since theeldermillenial/uplc#14 (`uplc.crypto_libs`), which the pin (b683ab15) includes, `import uplc` fails with `CryptoLibraryError` instead, and the opt-out `UPLC_WITHOUT_CRYPTO=1` raises a `BaseException`, never a script failure.

**Implications:** at the old pin, on a host without the library, a transaction with a valid secp256k1 or BLS script would have looked invalid, where Haskell accepts it. No node path was affected: nothing in `packages/*/src` evaluated scripts. Now a missing library stops vibe-node at import, as a missing library stops a Haskell node from building or starting. In tests the failure shows as a failed test, not a skip. The vibe-side test setup no longer guesses install paths (the root `conftest.py` block is gone); `PYSECP_SO` or the default loader path decides.

**Status:** fixed (uplc #14, 458566f; in vibe-node since module 5.7b moved the pin to b683ab15).

**Discovered during:** M7 rework, module 5.5b (builtins-crypto)

---

## Plutus — CI and the node images use the distribution's libsecp256k1, not the pinned 0.3.2

**Spec reference:** none (build environment). Haskell: cardano-node 11.2.4 `flake.lock` pins iohk-nix, whose `overlays/crypto` builds bitcoin-core/secp256k1 `v0.3.2` (`acf5c55ae6a94e5ca847e07def40427547876101`) with `--enable-module-recovery` (also recorded for the ledger oracle, `infra/ledger-oracle/README.md`).

**Era:** Babbage onwards (secp256k1 builtins)

**Spec says:** nothing about library versions.

**Haskell does:** every 11.2.4 node links libsecp256k1 0.3.2.

**Delta:** the `tests` workflow installs the distribution package `libsecp256k1-dev` on `ubuntu-latest` (the Ubuntu 24.04 archive has 0.2.0) and points `PYSECP_SO` at it. The devnet and preview-sync images install the Debian package `libsecp256k1-2` from their `python:3.14-slim` base (Debian trixie, 0.5.0). Neither is 0.3.2. The uplc fork's `install_secp256k1.sh` builds 0.3.2 (fork master, #14), but nothing in vibe-node uses it.

**Implications:** the verdicts that matter (signature parsing, verification, the x-only key parse) are not expected to differ between these releases, and the fork's crypto corpus gives the same per-test results against 0.3.2 and 0.7.1. 0.2.0 and 0.5.0 have not been measured, so a CI pass is evidence for the distribution release, not for the one cardano-node links. This module may not edit workflow files or the images; the fix (build 0.3.2 in CI and in the images, then point `PYSECP_SO` at it) belongs to S0b's CI module (0.15) and the image owners.

**Status:** open; owned by the CI gate module M7.0.15 (VNODE-490) and the image owners. Devnet verification pending.

**Discovered during:** M7 rework, module 5.5b (builtins-crypto)

---

## Plutus — shared types reach vibe through one facade module, not through each defining package

**Spec reference:** none (packaging). Haskell: each type has one defining module that every user imports, for example `PlutusCore.Data` (plutus-core) for `Data`, `PlutusLedgerApi.Common.Versions` (plutus-ledger-api) for `PlutusLedgerLanguage`, and `Cardano.Ledger.Plutus.Language` (cardano-ledger-core) for the ledger's `Language`.

**Era:** all

**Spec says:** nothing.

**Haskell does:** has one definition per type, enforced by the module system: cardano-ledger imports `Data` from plutus-core and never defines its own.

**Delta:** vibe-node builds on Python forks (uplc, pycardano, cbor2) that grew some of the same types independently. Until a shared core-types package exists (Plane VNODE-599), `vibe.cardano.core_types` re-exports the one chosen source of each shared type, and `tests/contracts/test_core_types_facade.py` fails if vibe imports such a type from anywhere else or defines one with the same name. Plutus `Data`, its codec (`encodeData`/`decodeData`/`sizeData`) and the plutus-ledger-api version and parameter-name tables come from the uplc fork, which mirrors Haskell's split (Data in plutus-core, not in the ledger). The ledger's `Language` and plutus-ledger-api's `PlutusLedgerLanguage` stay two types, as in Haskell. Contracts, which otherwise import only the standard library and other contracts, may import the facade because it imports no vibe module.

**Implications:** none for behaviour: the facade adds no code, only names. Byte-for-byte evidence runs through it (`packages/vibe-cardano/tests/plutus/data/`: DataStability.hs, the cardano-ledger tx and translation goldens, and the plutus 1.71 `uplc` oracle). The types vibe shares with pycardano (34 class names) are still defined twice; the PR for m7.5.2b and VNODE-599 list which source each should come from and which module switches it. The last vibe-uplc duplicate, the legacy `PlutusVersion` of `vibe.cardano.plutus.cost_model`, was deleted by module 5.8 with the old evaluator bridge.

**Status:** kept by decision (Elder, 2026-12-22: "one owner per type"; interim facade).

**Discovered during:** M7 rework, module 5.2b (core-types facade and Plutus Data dedup)

---

## Evaluation layer (M7.5.7, uplc.ledger_api)

Module M7.5.7 (Plane VNODE-489) ports plutus-ledger-api 1.71.0.0's
evaluation entry points into the uplc fork
([theeldermillenial/uplc#18](https://github.com/theeldermillenial/uplc/pull/18)).
The fork's own page, `docs/divergences.md`, lists all 14 known behaviours of
the fork that differ from plutus 1.71.0.0, including those of its general
tooling. The entries below are the ones that matter to the node. Elder
Millenial's decision of 2026-12-23 applies: the fork's general tooling may
stay stricter or looser than Haskell, and the ledger path must be exact,
because "if something for some reason diverges from Haskell it could create
a chain fork."

**The ledger path** is `uplc.ledger_api.serialised_script.deserialise_script`
(`deserialiseScript`), `uplc.ledger_api.evaluation_context.mk_evaluation_context`
(`mkEvaluationContext`) and `uplc.ledger_api.eval.evaluate_script_restricting`
/ `evaluate_script_counting` (`evaluateScriptRestricting` / `Counting`), with
`show` of `EvaluationError`. vibe-node reaches them through the facade
`vibe.cardano.core_types`. A divergence that a node path can reach is a
defect, not a gap. `packages/vibe-cardano/tests/plutus/test_ledger_path_guard.py`
fails if a module under `packages/*/src` or the root `src/vibe_node` reaches the
tooling: `uplc.tools.eval`, `unflatten` or `compile`, `uplc.machine` (`Machine`,
`compile_term`), `uplc.flat_decoder` (also through its re-export
`uplc.ledger_api.serialised_script.decode_program`), `uplc.optimizer` or
`uplc.__main__`. A star import from any uplc module also fails it. The guard is
a static scan: it follows imports, aliases, local re-bindings, attribute access,
`importlib.import_module` and `getattr` with a constant name, not arbitrary
dynamic code. No use is allowed: since module 5.7b moved the uplc pin to
the #18 merge (b683ab15), the facade re-exports
`uplc.ledger_api.serialised_script.deserialise_script` (it used to re-export
`uplc.tools.unflatten` with a ledger language, which at the old pin was not
exact; see "the uplc pin before #18 accepted an indefinite-length outer
script bytestring" below), and the ledger's `CostModel` builds its evaluation
context with `mk_evaluation_context`.
`packages/vibe-cardano/tests/plutus/test_ledger_api_eval_haskell.py` checks
vibe's path (`decode_plutus_runnable`, `mk_cost_model_lazy` with
`get_cost_model_evaluation_context`, then `evaluate_script_restricting` /
`evaluate_script_counting`) against plutus-ledger-api 1.71.0.0: the PlutusV1-V3
rows of the fork's oracle golden (49 decode cases, 8163 corpus decodes, 11
cost-model cases, 37 evaluations) and the same cases on the live 11.2.4
ledger oracle, plus the V3-must-return-unit pair (PLU-8).

## Plutus — the fork's general scope check is stricter than the ledger's `checkScope`

**Spec reference:** Plutus Core specification: a program is a closed term. The specification does not define the ledger's scope check. Haskell: `UntypedPlutusCore.Check.Scope.checkScope` (untyped-plutus-core/src/UntypedPlutusCore/Check/Scope.hs), called by `mkTermToEvaluate` (plutus-ledger-api src/PlutusLedgerApi/Common/Eval.hs:131); `OpenTermEvaluatedMachineError` (untyped-plutus-core Cek/Internal.hs:1085).

**Era:** Alonzo onwards (all Plutus ledger languages)

**Spec says:** an open term has no meaning. The specification does not say when the check happens.

**Haskell does:** `checkScope` descends only into `Var`, `LamAbs`, `Apply`, `Force` and `Delay` (`_ -> pure ()` otherwise). A free variable it sees is `DeBruijnError (FreeIndex i)`, before the machine starts, with no logs. A free variable inside a `constr` field or a `case` branch passes the check. The machine fails on it only if evaluation reaches it, with `CekError` (`OpenTermEvaluatedMachineError`), so an untaken branch with a free variable evaluates successfully.

**Delta:** `uplc.tools.eval`, `Machine.eval` and `compile_term`, with their default `free_names="error"`, reject a free variable anywhere in the term before evaluation, with zero cost. That is `deBruijnTerm`'s behaviour for a named program in the `uplc` executable, not the ledger's. The fork's ledger path is exact: `mk_term_to_evaluate` ports `checkScope` constructor for constructor, then evaluates with `free_names="keep"`.

**Node-path reachability:** none. No module under `packages/*/src` imports `uplc.tools.eval`, `uplc.machine` or `compile_term` (the pre-rework bridge `vibe/cardano/plutus/evaluate.py` that did was deleted by #237), and the guard keeps it so. The fork's `tests/test_ledger_path_divergences.py` pins both sides: an untaken free branch evaluates, a free `constr` field is `OpenTermEvaluatedMachineError` after the machine's startup cost, and a free variable under `delay` is `DeBruijnError (FreeIndex 1)` before it. During the #18 review, the Haskell side of these cases was run against plutus-ledger-api 1.71.0.0 itself, with no mismatch.

**Implications:** a node that evaluated through the tooling would fail, with zero cost, scripts that Haskell runs successfully. That would be a block-validity disagreement. The guard exists to make this unreachable.

**Status:** tooling kept by decision (Elder, 2026-12-23); ledger path exact.

**Discovered during:** M7.5.7 review (uplc#18)

---

## Plutus — the fork's `unflatten` without a ledger language decodes differently from `deserialiseScript`

**Spec reference:** conway.cddl (cardano-ledger eras/conway/impl/cddl/data/conway.cddl:420-427): `plutus_v1_script = bytes`, and the same for V2 and V3. The CDDL does not describe the CBOR layer inside the script bytes, and RFC 8949 allows indefinite-length byte strings. Haskell: `PlutusLedgerApi.Common.SerialisedScript.deserialiseScript` (:254) and `scriptCBORDecoder` (:199), which use cborg's `decodeBytes`.

**Era:** Alonzo onwards

**Spec says:** a script is an opaque bytestring.

**Haskell does:** the CBOR layer accepts only one definite-length bytestring. An indefinite-length one (`5f ... ff`) is `CBORDeserialiseError (DeserialiseFailureInfo {dfOffset = 0, dfReason = ExpectedBytes})` in every language. The flat layer checks builtins, constant type sizes and `constr` arity by (language, protocol version). Bytes after the CBOR bytestring are a `RemainderError` from PlutusV3 on, and PlutusV1 and PlutusV2 allow them. An unbound de Bruijn index decodes; it fails later, in `checkScope` (phase 2).

**Delta:**

* `uplc.tools.unflatten(x)` (non-strict) unwraps with `cbor2.loads`. It accepts `5f ... ff`, ignores remainders after the CBOR item and after the flat filler, fails on unbound indices at decode time, checks no (language, protocol version) availability, and reports offset 0 with cbor2's message.
* `unflatten(x, strict=True)` shares the ledger's CBOR layer, but it rejects the PlutusV1/V2 remainders the ledger allows, fails on unbound indices at decode time, and checks builtins by program version only.
* `unflatten(x, ledger_language=..., protocol_version=...)` calls `deserialise_script` and is exact.

**Node-path reachability:** none. The pre-rework bridge `vibe/cardano/plutus/evaluate.py` that used the strict form was deleted by #237, and since module 5.7b the core-types facade re-exports `deserialise_script`, not `unflatten`; the guard fails any node use of `unflatten`. The fork's tests pin the ledger side: `test_ledger_api_eval.py::test_cbor_layer_matches_haskell` (31 rows, taken from plutus-ledger-api 1.71.0.0) and `test_ledger_path_divergences.py::test_indefinite_outer_bytestring_*`.

**Implications:** through the tooling, a node would accept a script with an indefinite-length wrapper that Haskell rejects in phase 1, and it would reject in phase 1 a script with a free index that Haskell fails in phase 2. Both change transaction and block validity (`is_valid` and collateral).

**Status:** tooling kept by decision (Elder, 2026-12-23); ledger path exact (the accept/reject split was fixed in uplc#18 review round 1).

**Discovered during:** M7.5.7 review (uplc#18)

---

## Plutus — the uplc pin before #18 accepted an indefinite-length outer script bytestring

**Spec reference:** conway.cddl (cardano-ledger eras/conway/impl/cddl/data/conway.cddl:420-427): `plutus_v1_script = bytes` (and V2, V3); RFC 8949 allows indefinite-length byte strings. Haskell: `PlutusLedgerApi.Common.SerialisedScript.deserialiseScript` (plutus-ledger-api 1.71.0.0, SerialisedScript.hs:244-278) through `scriptCBORDecoder` (:195-239) and `decodeViaFlatWith` (plutus-core Codec/Extras/SerialiseViaFlat.hs:28-32), which reads the script with cborg's `decodeBytes`, not `decodeBytesIndef`; cardano-ledger-core `decodePlutusRunnable` / `isValidPlutus` (Plutus/Language.hs:237-242, :474-478) and Babbage `validateScriptsWellFormed` (Babbage/Rules/Utxow.hs:249).

**Era:** Alonzo onwards (all Plutus ledger languages)

**Spec says:** a script is an opaque bytestring; the CDDL does not say whether its CBOR may be indefinite-length.

**Haskell does:** cborg's `decodeBytes` fails on the indefinite-length header `0x5f`, so every `5f ... ff` script is `CBORDeserialiseError (DeserialiseFailureInfo {dfOffset = 0, dfReason = ExpectedBytes})` in PlutusV1, V2 and V3, whatever its chunks hold. Measured against plutus-ledger-api 1.71.0.0: `5f450101004981ff` (one chunk holding the flat program `(program 1.1.0 (con unit ()))`), `5f41014401004981ff` (the same program in two chunks) and `5fff` are all rejected at offset 0 with `ExpectedBytes`; the definite form `450101004981` is accepted. This is the CBOR layer inside the script bytes (the `SerialisedScript`). The witness-set layer around them, `plutus_v1_script = bytes`, is a different decoder: `PlutusBinary`'s `DecCBOR` (cardano-ledger-core Plutus/Language.hs:251-256) is `ShortByteString`'s (cardano-ledger-binary Decoding/DecCBOR.hs:428-431), whose `decodeByteArray` (Decoding/Decoder.hs:1379-1384) takes only a definite-length bytestring below protocol version 12 and either form from 12 on. That layer belongs to the ledger codecs; this entry is only the inner one, which stays definite-only at every protocol version.

**Delta:** the uplc commit vibe-node pinned until module 5.7b (f334fd9) read the outer item in `tools._unwrap_script_bytes` with `cbor2.CBORTokenReader(allow_indefinite=True)` and joined the chunks, so `unflatten(x, ledger_language=..., protocol_version=...)`, which the core-types facade then exported as `deserialiseScript`, ACCEPTED the first two scripts above (PlutusV1, V2 and V3), and rejected `5fff` with a flat error instead of `ExpectedBytes`. The fork fixed this in uplc#18 review round 1 (`uplc.ledger_api.serialised_script.deserialise_script`). Module 5.7b moved the pin to the #18 merge (b683ab15) and the facade to `deserialise_script`; all eight rows now give Haskell's verdict and `show` text.

**Node-path reachability:** none now. It was latent: `vibe.cardano.ledger.core.plutus.language.decode_plutus_runnable` / `is_valid_plutus` (module 5.8) called the facade's form, but no node path called them. Had UTXOW's `MalformedScriptWitnesses` / `MalformedReferenceScripts` checks (4.9b, C2 gate) gone live first, a transaction carrying such a script would have been valid for vibe-node and invalid for Haskell. `packages/vibe-cardano/tests/plutus/test_script_cbor_layer_haskell.py` pins Haskell's verdicts and texts; its five strict xfails (PLU-6) in `tests/conformance/divergences/plutus.toml` were deleted with the pin move. The uplc fork's `ledger_api_1.71.0.0.golden.json` (`cbor_indefinite_*` cases) pins the decoder against the Haskell oracle.

**Implications:** an accept/reject split on transaction and block validity (phase 1), so a chain fork, had it reached UTXOW. The fixed pin is in place before 4.9b wires `is_valid_plutus` into UTXOW.

**Status:** fixed (uplc #18; in vibe-node since module 5.7b).

**Discovered during:** M7.5.7 (wave E survey of #241; verified against the 11.2.4 ledger oracle)

---

## Plutus — flat failure text inside `CBORDeserialiseError` is not reproducible

**Spec reference:** none. Haskell: `Codec.Extras.SerialiseViaFlat.decodeViaFlatWith` (plutus-core src/Codec/Extras/SerialiseViaFlat.hs:28-32), `fromRightM (fail . show)`.

**Era:** all

**Spec says:** nothing.

**Haskell does:** it embeds `show` of the flat `DecodeException` as cborg's failure message (`OtherReason`). That `show` includes the `Env`, which holds raw `Ptr Word8` addresses.

**Delta:** uplc's `OtherReason` carries only the decoder's message. The constructor, the offset and the message are exact, including the `BadEncoding` messages and dWord64's `wordErr`. Haskell's own text differs from one run of the node to the next.

**Node-path reachability:** the verdict and offset are exact. The text could reach a client only inside a `PlutusFailure`, through `CodecError` (`withRunnablePlutusWithContext`, cardano-ledger-core Plutus/Evaluate.hs:169-172). From Babbage on, a malformed script fails in phase 1 first, with `MalformedScriptWitnesses` or `MalformedReferenceScripts` (`validateScriptsWellFormed`, Babbage/Rules/Utxow.hs:249), which carry script hashes and no text.

**Implications:** none for consensus. Byte agreement on this text is impossible even between two Haskell nodes. The golden test compares Haskell's `show` with the `Env` normalised.

**Status:** accepted (text only).

**Discovered during:** M7.5.7 (uplc#18)

---

## Plutus — `Pretty EvaluationError` for `CekError` uses the readable view, not `prettyClassic`

**Spec reference:** none. Haskell: `instance Pretty EvaluationError` (plutus-ledger-api src/PlutusLedgerApi/Common/Eval.hs:78-79).

**Era:** all

**Spec says:** nothing.

**Haskell does:** `pretty (CekError e) = prettyClassic e`.

**Delta:** uplc's `EvaluationError.pretty()` renders the readable view. `show`, which the ledger uses, matches Haskell character for character on the 82 programs of the fork's `cek_error_show_1.71.0.0.golden.json`. That golden was recorded from textual programs (`uplc evaluate -i`), so its variables print as `Name`s with uniques (`f-0`); the ledger path's `NamedDeBruijn` form (`i!<index>`) is pinned by the fork's `ledger_api_1.71.0.0.golden.json` on three cases (see the printer entry below).

**Node-path reachability:** none. cardano-ledger quotes `show e` (`explainPlutusEvaluationError`, cardano-ledger-core Plutus/Evaluate.hs:406-419). Module 5.10's `PlutusFailure` must use `str()` / `.show()`, never `.pretty()`.

**Implications:** none.

**Status:** accepted.

**Discovered during:** M7.5.7 (uplc#18)

---

## Plutus — builtin failure logs are not emitted in `Verbose` mode

**Spec reference:** none. Haskell: untyped-plutus-core Cek/Internal.hs:1068-1072 (`BuiltinSuccessWithLogs logs y` and `BuiltinFailure logs err`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** before failing, it emits the logs that a failing builtin carries (its `fail` messages) through the emitter. It also emits the logs of a `BuiltinSuccessWithLogs` result, but no plutus-core 1.71.0.0 builtin returns one (only Ck.hs and the transforms construct it), so that half has no observable effect.

**Delta:** uplc's machine collects `trace` output only.

**Node-path reachability:** log output only. cardano-ledger validates with `P.Quiet` (`runPlutusScriptWithLogs`, cardano-ledger-core Plutus/Evaluate.hs:376-381), and uses `P.Verbose` only in its debugging entry points (:361, :369), which no ledger rule calls.

**Implications:** none for verdicts or budgets. Held for later: emitting these logs needs a follow-up card, which does not exist yet (see the S5 "Held for later" table on the [Plutus subsystem page](../../development/subsystems/plutus.md#held-for-later-s5)).

**Status:** open (log output only).

**Discovered during:** M7.5.7 (uplc#18)

---

## Plutus — a Python exception propagates where Haskell would report `PanicMachineError`

**Spec reference:** none. Haskell: the `catchError` of `CekM` (untyped-plutus-core Cek/Internal.hs:575-607).

**Era:** all

**Spec says:** nothing.

**Haskell does:** it turns an `IOError`, `ErrorCall`, `ArithException` or `ArrayException` raised inside the guarded computation into `StructuralError (PanicMachineError ...)`. Its comment calls this a debugging aid for bugs, not a safety measure.

**Delta:** in uplc only a `CekEvaluationException` becomes a failed result. Builtins signal failure with `BuiltinEvaluationFailure`, `ArithmeticError`, `ValueError` or `IndexError`, and those are mapped to `CekEvaluationFailure`. Any other Python exception is a uplc bug, and it propagates out of `evaluate_script_*`.

**Node-path reachability:** only through a bug, on either side. Module 5.10 (and 4.9b's UTXOS wiring) must treat such an exception as an internal error of the node, never as a failed script: no `is_valid = false` and no collateral taken.

**Implications:** catching it as a script failure would turn a uplc bug into a consensus disagreement.

**Status:** accepted (PLU-13 design). Module 5.10's evaluator catches nothing: `evaluate_plutus_with_context` and `run_plutus_script` turn only an `EvaluationError` into a `ScriptFailure`, and `tests/plutus/ledger/test_evaluate.py::test_a_python_exception_propagates` makes the machine return a `RuntimeError` and checks it reaches the caller. 4.9b's wiring must keep it that way.

**Discovered during:** M7.5.6 / M7.5.7

---

## Plutus — `PlutusFailure` text grows quadratically with the cause's depth, and must be rendered lazily

**Spec reference:** none. Haskell: `show` of `CekEvaluationException` (`render . prettyPlcReadable`, plutus-core PlutusCore/Evaluation/ErrorWithCause.hs). `ScriptFailure`'s `scriptFailureMessage` is a lazy `Text` field (cardano-ledger-core Plutus/Evaluate.hs:146-149).

**Era:** all

**Spec says:** nothing.

**Haskell does:** prettyprinter indents each nesting level, so the text of a deeply nested cause grows quadratically. The text is built only when something consumes it, such as the encoder of a rejected transaction's N2C `ApplyTxErr`. Block validation never forces it. The N2N transaction path forces it only at detailed tracing: `TraceMempoolRejectedTx` adds `err` at `DDetailed` and above (ouroboros-consensus tracing/Ouroboros/Consensus/Tracing/Consensus.hs:1197-1201); at the default detail it is never built.

**Delta:** the text is the same (the fork's `deep_*` goldens pin the layout of deep nesting). uplc computes it only when `show()` is called. Measured on the local machine for a PlutusV3 `force (\_ -> delay^n 1)`:

| depth n | script bytes | evaluate | `show()` | text length |
|---|---|---|---|---|
| 1,000 | 510 | 0.0005 s | 0.007 s | 1.5 M characters |
| 5,000 | 2,510 | 0.0022 s | 0.037 s | 37.6 M characters |
| 20,000 | 10,010 | 0.0075 s | 0.44 s | 600 M characters |

**Node-path reachability:** yes, once module 5.10 builds `PlutusFailure`. The text is the same as Haskell's, but the cost falls on the node.

**Implications:** 5.10's `ScriptFailure` must hold the `EvaluationError` and render it only when the N2C `ApplyTxErr` encoder (M7.8.10) needs it. It must never render on block validation, chain replay or N2N transaction submission (unless a detailed mempool trace is added, as in Haskell at `DDetailed`). Rendering it eagerly would cost the node memory and time that Haskell never spends, a risk for the memory criterion and for keeping up with the chain. How the Haskell node bounds the same text in an N2C reply is not measured yet; a card is proposed.

**Status:** met by 5.10 for its part: `ScriptFailure` keeps the `EvaluationError` and builds text only when its `message` is read (`vibe.cardano.ledger.core.plutus.evaluate`); evaluation, collection and the verdict never read it. Open for M7.8.10: render it only in the N2C `ApplyTxErr` encoder. The measurement of how the Haskell node bounds the text in an N2C reply has no card yet.

**Discovered during:** M7.5.7 review (uplc#18)

---

## Plutus — the ported printer is verified on a finite set of layouts

**Spec reference:** none. Haskell: prettyprinter 1.7.2 `Prettyprinter.Internal` (`layoutSmart`), prettyprinter-configurable 1.36.0.0, `PlutusCore.Pretty.Readable`.

**Era:** all

**Spec says:** nothing.

**Haskell does:** it renders `CekError` causes with `layoutSmart` at page width 80.

**Delta:** the fork's `uplc.pretty` ports the parts that Plutus error texts use. Annotations and `WithPageWidth` are not ported, because no Plutus error text uses them. The layout matches Haskell on 82 golden programs (every machine and user error, every constant type, escapes, Unicode, lines past 80 columns, deep nesting, `case` on builtins), on the 47 batch-6 builtin texts and on deep results up to depth 5,000. No difference is known. All of those goldens were recorded from textual programs, so their variables print as `Name`s with uniques (`f-0`). The ledger path decodes flat scripts, and its causes print variables as `NamedDeBruijn`s, `i!<index>`. That form follows Haskell's `PrettyBy config NamedDeBruijn` (plutus-core PlutusCore/DeBruijn/Internal.hs:162-165, `toPrintedName txt <> "!" <> ix`, with `fakeNameDeBruijn`'s name `i`), and the fork's `ledger_api_1.71.0.0.golden.json`, recorded from the 11.2.4 ledger oracle's `plutus.evaluate_script` (module 5.7), pins it on three evaluate cases (`v3_closure_cause`, `v3_force_lambda`, `v3_free_in_constr_reached`). Deeper `NamedDeBruijn` layouts are covered only through the `Name` goldens.

**Node-path reachability:** text only, through `PlutusFailure` in an N2C `ApplyTxErr`. It never affects a verdict or a budget.

**Implications:** a layout case outside the goldens could make our reject text differ from Haskell's for the same transaction (text only, M7.8.10). The 5.10 live battery extends the coverage.

**Status:** open (verification coverage). Module 5.10's `applyTx` battery (`tests/plutus/ledger/test_phase2_haskell.py`) compares the header of 13 real `PlutusFailure` texts with Haskell's, `show` of the `EvaluationError` included: explicit `error`, budget exhaustion in steps and in memory, `InvalidReturnValue`, the V3 `consByteString` range failure, the ECDSA and Ed25519 key-length failures. Their causes are shallow, so deep `NamedDeBruijn` layouts still rest on the `Name` goldens; the live devnet battery (M7.0.6 with M7.5.10, milestones.md wave K) is where deeper ones are added. Wave W built it (`infra/devnet/scripts/plutus_battery.{sh,py}`): six failing V3 scripts whose causes are deep `NamedDeBruijn` terms (12 nested binders, a cause past 80 columns, constants of five types substituted by discharge, `constr`/`case`, a builtin applied to a lambda, 16 nested applications), compared by their header lines only. It ran in devnet window 1 (2026-12-28, frozen in `tests/conformance/vectors/ledger/plutus-devnet/`): haskell-node-1's `PlutusFailure` header lines equal vibe's on all six, so these deep layouts are now Haskell's answers too. The entry stays open because the set of layouts is still finite.

**Discovered during:** M7.5.7 (uplc#18)

---

## Plutus — the `PlutusFailure` text stops before the script's arguments

**Spec reference:** none (the text is not in the formal spec). Haskell: `explainPlutusEvaluationError` (cardano-ledger-core Plutus/Evaluate.hs:402-420): `unlines` of an empty line, `The <lang> script failed:`, `Base64-encoded script bytes:`, the quoted base64, `The script hash is:` with `show` of the `ScriptHash`, `The plutus evaluation error is: ` with `show` of the `EvaluationError`, `The protocol version is: ` with `show` of the `Version`, then `show (pretty pwcArgs)`.

**Era:** Alonzo onwards

**Spec says:** nothing.

**Haskell does:** it prints the arguments with plutus-ledger-api's `Pretty` instances (`Pretty ScriptContext`, `Pretty TxInfo`, ...) and the ledger's `Pretty (LegacyPlutusArgs l)` (Language.hs:423-447).

**Delta:** vibe's `script_failure_header_lines` gives the seven header lines, equal to Haskell's on every failing case of the 5.10 battery; `script_failure_message`, which would add the arguments, raises `NotImplementedError` because those `Pretty` instances are not ported (the fork has none for its ledger-API types).

**Node-path reachability:** text only. The text is the first field of `PlutusFailure` inside a rejected transaction's `ApplyTxErr`, which only the N2C LocalTxSubmission reply carries. The base64 blob (the second field) is complete and byte-equal to Haskell's. No verdict, budget or block depends on the text. In a block the text sits inside the `BlockTransitionError`, which no protocol carries (it has no `EncCBOR`). M7.0.11g's `flag_valid_script_fails`, judged by the e7 `apply_block` at PV 10 and 11, agrees with Haskell on the verdict, the path, every failure and the base64 blob. Its full comparison is registered as PLU-1 in `divergences/conformance.toml`, waiting on the text.

**Implications:** until it is ported, M7.8.10 cannot send Haskell's reject bytes for a transaction whose script fails with `is_valid = true`.

**Status:** held, owner M7.8.10 (VNODE-531); the printer belongs in the uplc fork next to the ledger-API types.

**Discovered during:** M7.5.10

---

## Script context (M7.5.9a, PlutusV1/V2 translation)

Module M7.5.9a (Plane VNODE-555) ports cardano-ledger's PlutusV1/V2 translation
at the 11.2.4 pin (cardano-ledger 8af7a3a9): `Cardano.Ledger.Plutus.TxInfo` and
`ToPlutusData` (`vibe.cardano.ledger.core.plutus.tx_info`, `.to_plutus_data`),
`Cardano.Ledger.Alonzo.Plutus.{Context,TxInfo}` (`vibe.cardano.ledger.eras.alonzo.plutus`),
`Cardano.Ledger.Babbage.TxInfo` (`vibe.cardano.ledger.eras.babbage.tx_info`) and
the V1/V2 half of `Cardano.Ledger.Conway.TxInfo`
(`vibe.cardano.ledger.eras.conway.tx_info_v1v2`, behind the contract
`vibe.cardano.ledger.eras.conway.tx_info`). The values are plutus-ledger-api
1.71.0.0's `PlutusLedgerApi.V1`/`V2` types from the uplc fork (uplc#19), reached
through the facade as `ledger_api_v1`/`ledger_api_v2`; the ledger inputs are the
facade's `Tx`, `TxOut` and `TxIn` (decision 1).

Evidence (`packages/vibe-cardano/tests/plutus/ledger/`): every PlutusV1/V2
instance of the Conway `translations.cbor` (40 V1, 34 V2) and the 10 Babbage
instances the facade decodes give a `TxInfo` whose `toData` bytes are Haskell's
(`plutus.tx_info_to_data` on the pinned oracle, frozen in the fork's
`ledger_api_v1v2_1.71.0.0.golden.json` and re-asked live); 665 V1-restriction,
missing-input, Byron and Conway-field cases give the `ContextError` the Haskell
source gives, in its order, and four Conway V1 reference-input and inline-datum
transactions get Haskell's own answer through the pinned e4 oracle's `applyTx`
(`test_context_error_live`, frozen in `tests/conformance/vectors/ledger/context_error/`;
the route the coordinator chose on 2026-12-27); 924 vibe-built and mutated `ScriptContext`/`TxInfo`
values get plutus-ledger-api's `fromBuiltinData` verdict
(`script_context_from_data.golden.json`, `python -m vibe.tools.oracle.script_context_vectors`).
Mutating the implementation (Alonzo's closed `to` in Conway, no zero-ADA mint
entry, ADA after the policies) fails 10, 84 and 84 of the byte-identity cases;
the rules the goldens cannot reach (withdrawal re-keying, redeemer order and last
entry, set order, past-horizon injection) are pinned by unit tests.

---

## Plutus — Alonzo/Babbage and Conway translate an upper validity bound alone differently

**Spec reference:** Alonzo formal spec, `transVITime` (the validity interval in `txInfo`); Haskell: `transValidityInterval` in `Cardano.Ledger.Alonzo.Plutus.TxInfo` (Alonzo/Plutus/TxInfo.hs:302-324) and in `Cardano.Ledger.Conway.TxInfo` (Conway/TxInfo.hs:791-811).

**Era:** Alonzo, Babbage (closed); Conway (strict)

**Spec says:** the validity interval becomes a POSIX time range; the spec does not fix the closure of a lone upper bound.

**Haskell does:** Alonzo's function maps `(SNothing, SJust i)` to `PV1.to t`, `Interval (LowerBound NegInf True) (upperBound t)`: the upper bound is *closed*. Conway's own function, used by Conway's V1, V2 and V3 instances, maps it to `Interval (LowerBound NegInf True) (strictUpperBound t)`. With both bounds both eras give `[t1, t2)`.

**Delta:** none in vibe: `vibe.cardano.ledger.eras.alonzo.plutus.tx_info.trans_validity_interval` and `vibe.cardano.ledger.eras.conway.tx_info_v1v2.trans_validity_interval` port each. Using Alonzo's in Conway fails 10 of the 84 byte-identity cases (the instances with only `invalidHereafter`).

**Implications:** a script that compares the upper bound sees a different `Closure` in each era, so the same script can pass in one era and fail in the other: the era must pick its own function.

**Status:** ported (m7.5.9a).

**Discovered during:** M7.5.9a

---

## Plutus — the translation goldens' system start does not fit Python's `datetime`

**Spec reference:** none. Haskell: `TranslatableGen` (cardano-ledger eras/alonzo/impl/testlib Test/Cardano/Ledger/Alonzo/Translation/TranslatableGen.hs): `systemStart = SystemStart (posixSecondsToUTCTime 1684445839000)`.

**Era:** the goldens of Babbage and Conway

**Spec says:** nothing.

**Haskell does:** the generator passes 1684445839000 *seconds* (year 55348), which `UTCTime` holds.

**Delta:** `SystemStart` (`vibe.cardano.consensus.blockchain_time`) wraps a `datetime`, which stops at year 9999. `slot_to_posix_time` (`vibe.cardano.ledger.core.plutus.tx_info`) takes the system start as a `SystemStart` or as exact POSIX seconds (`int` or `Fraction`), and the golden tests pass the seconds. The arithmetic (`truncate . (* 1000)`) is exact either way.

**Node-path reachability:** none: every real network starts after 1970 and before 9999.

**Implications:** none for validity.

**Status:** accepted deviation (test input only).

**Discovered during:** M7.5.9a

---

## Plutus — `TimeTranslationPastHorizon` carries vibe's `PastHorizonException` text

**Spec reference:** none. Haskell: `slotToPOSIXTime` (cardano-ledger-core Plutus/TxInfo.hs:171-178) returns `epochInfoSlotToUTCTime`'s `Left Text`; the HFC's `EpochInfo` gives `show` of `PastHorizonException` (ouroboros-consensus `History.Qry`).

**Era:** Alonzo onwards

**Spec says:** nothing.

**Haskell does:** `TimeTranslationPastHorizon` holds the text of the `PastHorizonException`, its call stack, expression and the whole era summary.

**Delta:** vibe's error holds `str(PastHorizonException)` (`"PastHorizon <expression>"`). The constructor, and so the verdict, is Haskell's.

**Node-path reachability:** text only: a transaction whose validity bound is past the horizon fails phase 1 in both nodes; the text reaches a client only inside an N2C `ApplyTxErr` (M7.8.10).

**Implications:** the reject text differs, and so do that text's bytes inside the error's CBOR; every other byte is Haskell's since M7.8.10c ported the `ContextError` encoder (see "the `ConwayContextError` CBOR encoder is not ported" below).

**Status:** open, text only. Since M7.8.10c's `ContextError` encoder every other byte of the error is Haskell's; the two utxo-order strict xfails (`divergences/ledger-tx.toml`) now hold the text alone.

**Discovered during:** M7.5.9a

---

## Plutus — Babbage transactions with genesis-delegation or MIR certificates could not be translated (fixed)

**Spec reference:** Shelley CDDL `genesis_key_delegation`, `move_instantaneous_rewards_cert`; Haskell: `transTxCert` (Alonzo/Plutus/TxInfo.hs:429-438): `DCertGenesis`, `DCertMir`.

**Era:** Alonzo, Babbage

**Spec says:** both certificates exist up to Babbage.

**Haskell does:** `transTxCert` translates them to `DCertGenesis` and `DCertMir`.

**Delta:** none since the M7.1.4e repin onto the pycardano fork's main (PR #18 decodes both certificates). `certs_tx_body` keeps a tag 5 or 6 before version 9 as `GenesisDelegTxCert` / `MirTxCert` over its original bytes, and `trans_tx_cert` maps them to `DCertGenesis` / `DCertMir`, as `transTxCert` does without reading their fields. Before the repin the fork refused these transactions and vibe's translation raised `NotImplementedError` naming M7.1.15, so only 10 of the Babbage golden's 100 V1/V2 instances were compared byte for byte.

**Node-path reachability:** genesis sync of the Alonzo and Babbage eras only (the Babbage `EraPlutusContext` instance is M7.5.11's). No Conway transaction carries them.

**Implications:** none at tip. All 100 Babbage V1/V2 instances (47 V1, 53 V2) now give Haskell's `TxInfo` bytes, and their 990 more `ScriptContext` `fromData` cases have Haskell's verdict (frozen from the e4 oracle; the 924 earlier answers are unchanged). Re-validating a Babbage-era Plutus transaction still needs the Babbage `EraPlutusContext` instance (M7.5.11).

**Status:** fixed (M7.1.4e repin, 2026-12-26; folded in because the repin made the 90 instances decodable). The Babbage era context stays with M7.5.11.

**Discovered during:** M7.5.9a

---

## Plutus — the legacy `TxInfoBuilder` translated a Byron address to a `PubKeyCredential`

**Spec reference:** Alonzo formal spec, `txInfo` (the translation of a transaction for a script); Haskell: `transTxOut` (Alonzo/Plutus/TxInfo.hs:327-336) returns `Nothing` for a Byron address, and Babbage's and Conway's callers fail with `ByronTxOutInContext` (Babbage/TxInfo.hs:112-158, Conway/TxInfo.hs:326-357).

**Era:** Alonzo onwards

**Spec says:** a bootstrap address has no Plutus `Address`.

**Haskell does:** a Byron address in any spent, referenced or produced output stops the translation with `ByronTxOutInContext` (so the transaction fails phase 1).

**Delta:** the hand-written `TxInfoBuilder.build_v1`/`build_v2` of `vibe.cardano.plutus.context` (and its test `TestAlonzoByronAddress`) turned the address into a `PubKeyCredential`. Module 5.9a deleted both builders; the port gives `ByronTxOutInContext` in V1 and V2, Babbage and Conway (`test_byron_input_is_byron_tx_out_in_context`).

**Node-path reachability:** none: no node path called the builder.

**Implications:** a script would have run on a context Haskell never builds, so a transaction Haskell rejects in phase 1 could have been accepted.

**Status:** fixed (m7.5.9a).

**Discovered during:** M7.5.9a

---

## Script context (M7.5.9b, PlutusV3 translation)

Module M7.5.9b (Plane VNODE-564; the fork half is uplc#22) ports the PlutusV3
half of `Cardano.Ledger.Conway.TxInfo` at the 11.2.4 pin (cardano-ledger
8af7a3a9) as `vibe.cardano.ledger.eras.conway.tx_info_v3`, behind the contract
`vibe.cardano.ledger.eras.conway.tx_info`. The values are plutus-ledger-api
1.71.0.0's `PlutusLedgerApi.V3` types from the uplc fork (uplc#22, `vendor/uplc`
at the #22 merge c425ecff), reached through the facade as `ledger_api_v3`. With
5.9a's V1/V2 half it closes PLU-11 (the `TxInfo`/`ScriptContext` `Data` shapes)
and PLU-12 (the translation and its `ContextError` layer).

Evidence (`packages/vibe-cardano/tests/plutus/ledger/test_txinfo_v3.py`):

- all 26 PlutusV3 instances of the Conway `translations.cbor` give a `TxInfo`
  whose `toData` bytes are Haskell's (`plutus.tx_info_to_data` on the pinned
  oracle, frozen in the fork's `ledger_api_v1v2_1.71.0.0.golden.json` and re-asked
  live), so all 100 Conway instances (40 V1, 34 V2, 26 V3) now match, as the
  Haskell `GoldenTranslation` test requires. The corpus golden
  (`tests/conformance/golden`, adapter `golden_adapters/plutus.py`) runs the same
  recompute, and its PLU-11 strict xfail is gone;
- seven implementation mutants (V1/V2's zero-ADA mint, no PV 9 deposit rule, the
  PV 9 rule everywhere, V1/V2's withdrawal merge, V1's wrapped `TxId`, votes out of
  order, an empty `ChangedParameters`) fail 26, 5, 15, 20, 26, 26 and 22 of the 26;
- 439 vibe-built V3 `ScriptContext` values (one per purpose kind of each V3
  instance: 26 spending, 26 minting, 26 certifying, 24 rewarding, 26 voting,
  25 proposing) and eleven mutations of each spending one get plutus-ledger-api's
  `fromBuiltinData` verdict at `V3.ScriptContext`
  (`script_context_v3_from_data.golden.json`, `python -m
  vibe.tools.oracle.script_context_v3_vectors`, frozen and live). All of vibe's
  parse; the PLU-11 shapes (fee as a `Value`, a wrapped `TxId`, a `ScriptPurpose`
  where the `ScriptInfo` belongs, the V2 two-field context) do not;
- the rules the goldens cannot reach are pinned against the Haskell source: the
  PV 11 disjointness rule and its place in the order (below), every purpose and
  its `ScriptInfo`, `toPlutusV3Args` with and without a datum, `UpdateDRep`,
  duplicate-credential withdrawals, and the governance map and set orders.

---

## Plutus — the legacy V3 builder gave the wrong `TxInfo` and `ScriptContext` shapes (PLU-11)

**Spec reference:** CIP-0069 (the V3 script signature) and the Conway formal ledger spec's `txInfo`; Haskell: `toPlutusTxInfo` of `EraPlutusTxInfo 'PlutusV3 ConwayEra` (Conway/TxInfo.hs:497-543), `toPlutusV3Args` (:742-767), plutus-ledger-api 1.71.0.0 `PlutusLedgerApi/V3/Contexts.hs`.

**Era:** Conway

**Spec says:** a V3 script takes one argument, a `ScriptContext` of the `TxInfo`, the redeemer and a `ScriptInfo`.

**Haskell does:** `txInfoFee` is a `Lovelace` (`transCoinToLovelace`), `txInfoId` a bare `TxId` bytestring, `txInfoMint` a `MintValue` with no zero-ADA entry, the withdrawals a `Credential -> Lovelace` map with one entry per account address, the certificates the V3 `TxCert` (deposits dropped at protocol version 9), and the last argument a `ScriptInfo` (`SpendingScript` carries the datum).

**Delta:** the hand-written `build_v3`/`build_script_context_v3` of `vibe.cardano.plutus.context` built the fee as a `Value`, wrapped the `TxId`, put a `ScriptPurpose` where the `ScriptInfo` belongs (the review's PLU-11 cases); plutus-ledger-api's `fromBuiltinData` refuses three of those shapes (`test_v3_script_context_from_data_matches_haskell`). Module 5.9b deleted the file and its tests (`tests/plutus/test_context.py`, `tests/unit/test_txinfo_translation.py`); the port gives Haskell's bytes on all 26 V3 goldens.

**Node-path reachability:** none: phase 2 is not wired yet (M7.5.10), and no node path called the builder.

**Implications:** a V3 script would have run on a context Haskell never builds (and most would fail decoding it), so script verdicts could differ in both directions.

**Status:** fixed (m7.5.9b).

**Discovered during:** the Haskell fidelity review (PLU-11), M7.5.9b

---

## Plutus — PlutusV3 reference inputs must be disjoint from the inputs from protocol version 11

**Spec reference:** none in the Conway formal ledger spec; the rule is the ledger's (protocol version 11). Haskell: `toPlutusTxInfo` for PlutusV3 (Conway/TxInfo.hs:512: `when (pvMajor ltiProtVer >= natVersion @11) $ checkReferenceInputsNotDisjointFromInputs txBody`) and `checkReferenceInputsNotDisjointFromInputs` (:825-836).

**Era:** Conway, protocol version 11 onwards (van Rossem)

**Spec says:** nothing: the Conway formal spec has no disjointness rule.

**Haskell does:** from protocol version 11 a transaction run by a PlutusV3 script whose reference inputs overlap its inputs fails translation with `ReferenceInputsNotDisjointFromInputs (toList (inputs `Set.intersection` refInputs))` (all the shared inputs, ascending). The check comes after both input lists are resolved against the UTxO (so a missing reference input is `TranslationLogicMissingInput` first) and before the outputs (so a later Byron output does not hide it). Before version 11, and for V1 and V2 at every version, the shared input appears in both lists.

**Delta:** none. vibe's `check_reference_inputs_not_disjoint_from_inputs` and `conway_tx_info_v3` follow the same order; the tests build the overlap on every V3 golden at versions 9, 10 and 11 and on every V2 golden at 11.

**Node-path reachability:** phase 1 of every Plutus V3 transaction once M7.5.10 wires the translation in (a `CollectErrors` `BadTranslation`, so the transaction is rejected, not run).

**Implications:** without the rule vibe would accept, from version 11, a transaction Haskell rejects. The verdict is checked live through the 11.2.4 node's `applyTx` (M7.5.10's `test_phase2_haskell.py`): a PlutusV3 spend whose spent input is also a reference input is rejected at version 11 with `CollectErrors [BadTranslation (ReferenceInputsNotDisjointFromInputs ...)]` by both, and its PlutusV2 twin is accepted by both. Haskell's own `ContextError` is checked too (decided by the coordinator on 2026-12-27: the derived-snapshot route, no `plutus.tx_info` oracle op): `test_context_error_live` of `test_txinfo_v3.py` compares vibe's error with the payload decoded from the pinned e4 ledger oracle's `applyTx` answer, frozen in `tests/conformance/vectors/ledger/context_error/` (`ReferenceInputsNotDisjointFromInputs` with the shared input, and the V2 twin accepted); dropping the version-11 check in vibe fails it. Only the payload bytes stay held (vibe's `ContextError` encoder, M7.8.10); the cardano-cli reject battery (M7.5.9b's `test_v3_reject_battery.py`) ran on the live devnet in devnet window 1 (2026-12-28, frozen in `tests/conformance/vectors/ledger/v3_reject/`): haskell-node-1 rejects the V3 overlap with `ReferenceInputsNotDisjointFromInputs` and accepts the V2 twin, as vibe does.

**Status:** fixed (m7.5.9b); verdict checked live (m7.5.10); payload bytes held (milestones.md, wave K, M7.5.9b).

**Discovered during:** the Haskell fidelity review (PLU-12), M7.5.9b

---

## Plutus — the `ConwayContextError` CBOR encoder is not ported

**Resolved (M7.8.10c, 2027-01-02).** `encode_conway_context_error` writes Conway's, Babbage's and Alonzo's sums as Haskell does, and a `BadTranslation` rejection reaches an N2C client as `MsgRejectTx` with Haskell's bytes. The record below is kept as it was found.

**Spec reference:** none. Haskell: `EncCBOR (ConwayContextError era)` (Conway/TxInfo.hs:244-268): `[tag, payload]` with tags 8 to 15, the Babbage error under tag 8.

**Era:** Conway

**Spec says:** nothing.

**Haskell does:** encodes the error inside `CollectErrors` (`BadTranslation`) of the `UTXOW` failure, which an N2C client receives in `ApplyTxErr`.

**Delta:** `encode_conway_context_error` raises `NotImplementedError`. When the gap was recorded its payloads needed encoders for `TxCert`, `PlutusPurpose AsItem`/`AsIx` and `VotingProcedures` that vibe did not have. As of 2026-12-30 (M7.5.9d) those payload encoders exist: `encode_conway_tx_cert`, `enc_voter`, `enc_voting_procedures` and `enc_proposal_procedure` in `ledger/eras/conway/governance/_wire.py`, and the `PlutusPurpose AsItem` encoder of UTXOW's `MissingRedeemers` (`ledger/eras/conway/rules/utxow.py`, `_enc_purpose_item`). What is missing is the sum encoders themselves: Conway's tags 8 to 15, Babbage's `EncCBOR (BabbageContextError era)` with its tags 0 to 8 below version 12 (Babbage/TxInfo.hs:290-316), and Alonzo's `EncCBOR (AlonzoContextError era)` (Alonzo/Plutus/TxInfo.hs:250-264).

**Node-path reachability:** the verdict is not affected: the transaction is rejected by both nodes, with the same failures in the same order. The N2C session is affected. The node's LocalTxSubmission server encodes `MsgRejectTx` with `encode_node_apply_tx_err`, which reaches this encoder; its `NotImplementedError` is not a codec failure, so it propagates out of the run, and a throwing N2C responder fails the mux (`node/inbound_server.py`, `_n2c_responder`). An N2C client that submits such a transaction therefore loses its connection, where Haskell replies `MsgRejectTx` with the error and keeps the connection open. N2N tx-submission sends no error, so it is not affected.

**Evidence:** M7.5.9d's 49 V1/V2 context-error cases (`tests/conformance/vectors/ledger/v1v2-context/`, Haskell's `applyTx` frozen from the pinned e7 ledger oracle at PV 10 and PV 11; `tests/conformance/differential/tx/test_v1v2_context_haskell.py`). They run through the ledger library, the Conway mempool instance, and the node's `MempoolImpl` with the N2C encoder. vibe gives Haskell's verdict, TxId and mempool step on all 98 answers. On the 38 rejected cases, vibe also gives every byte of the `ApplyTxError` except the `BadTranslation` payload; the payload checked is the `EncCBOR` of the error vibe builds. The whole bytes are six strict xfails, one per path and version (`divergences/plutus.toml`, PLU-1): 38 of 38 rejections per path raise here. The gate corpus's `plutus_extra_redeemer` cases are held the same way (`divergences/ledger-tx.toml`).

**Implications:** until the encoder exists, an N2C client gets a closed connection instead of Haskell's `MsgRejectTx` for every Conway transaction whose rejection holds a `BadTranslation`. Two examples are a PlutusV1/V2 script next to a Conway-only body field, certificate, Byron output or unknown input, and a redeemer pointing at nothing.

**Status:** resolved in M7.8.10c (VNODE-819, 2027-01-02). The 38 V1/V2 rejections now agree on the whole `ApplyTxError` on all three paths, as do the gate corpus's `plutus_extra_redeemer`, M7.4.7's 48 certificate and voter `NoRedeemer` purposes and the v3-reject battery's three `BadTranslation` reasons; their 14 strict xfails are deleted. What is left is text only: the past-horizon case's `TimeTranslationPastHorizon` text, Haskell's `show` of `PastHorizonException` (the call stack names one build's GHC unit IDs), in `divergences/ledger-tx.toml`.

**Discovered during:** M7.5.9b
