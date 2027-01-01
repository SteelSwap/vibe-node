# Serialization — Critical Gap Analysis

**26 critical gaps** where the spec and Haskell diverge in consensus-affecting ways.
Each gap must be matched to Haskell behavior exactly.

**Severity:** critical = must match Haskell behavior exactly (consensus-affecting)

---

## 1. 03388217

**Era:** multi-era

**Spec says:** A canonical encoding must conform to CBOR's defined canonical format, meaning each logical value maps to exactly one byte sequence. Non-canonical encodings (e.g., encoding 0 in four bytes instead of one) are valid CBOR but not canonical.

**Haskell does:** The `toCanonicalCBOR` implementation uses `assumeCanonicalEncoding` which wraps the result of `toEraCBOR` and simply *asserts/assumes* the encoding is canonical without performing any validation or canonicalization. The `isCanonical` property test checks this assumption holds for arbitrary values.

**Delta:** The Haskell code relies on `assumeCanonicalEncoding` as a trust boundary — it assumes the underlying `EncCBOR` instances always produce canonical output, and validates this assumption only through property tests (propTypeIsCanonical). There is no runtime enforcement or canonicalization step. A Python implementation must either (1) ensure its CBOR encoder always produces canonical output by construction, or (2) add a canonicalization/validation pass.

**Implications:** Our Python implementation must guarantee canonical CBOR output. We cannot simply trust an off-the-shelf CBOR library (e.g., cbor2) to produce canonical encodings by default — we need to verify or enforce minimal-length integer encoding, sorted map keys (by raw encoded bytes, length-first), definite-length containers, and no unnecessary tags. Property tests equivalent to propTypeIsCanonical are essential to catch regressions.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 2. 062b1808

**Era:** shelley-ma

**Spec says:** produced(pp, stpools, txb) = ubalance(outs(txb)) + coinToValue(txfee(txb) + totalDeposits(pp, stpools, txcerts(txb))). The function sums only three components: (1) balance of outputs, (2) transaction fee, and (3) total new deposits.

**Haskell does:** The Haskell implementation computes: balance(outs(txb)) + inject(txb.txfee) + inject(newDeposits pp st txb) + inject(txb.txdonation). It includes a fourth component: txdonation, which represents treasury donations from Conway era onwards.

**Delta:** The Haskell code includes an additional `txdonation` term not present in the spec rule provided. This reflects a Conway-era extension where transactions can donate to the treasury. The spec rule shown appears to be from the Shelley/Mary/Alonzo era before treasury donations were introduced. Additionally, the Haskell code uses `newDeposits` (which may have different semantics than `totalDeposits` depending on era) and `inject` instead of `coinToValue`, though these are likely equivalent.

**Implications:** A Python implementation following only the provided spec rule would fail the preservation-of-value check for any transaction that includes a non-zero treasury donation (Conway era). The Python implementation must include txdonation in the produced calculation to be compatible with the current Haskell implementation. Additionally, care must be taken that `newDeposits` matches `totalDeposits` semantics for the target era.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 3. 112280c8

**Era:** multi-era

**Spec says:** CodecConfig blk is a data family indexed by block type that defines extra configuration needed for (de)serialisation, such as slots per epoch for EBB deserialisation. The configuration is kept as small as possible and ideally empty.

**Haskell does:** The provided code only shows the EncodeDisk typeclass with a default implementation that ignores CodecConfig entirely when a Serialise instance exists. The data family declaration for CodecConfig itself is not shown, nor are any concrete instances for specific block types (e.g., EBB blocks that require epoch size).

**Delta:** The code snippet is only the EncodeDisk class with its default method. It does not show the CodecConfig data family declaration or any instance that actually uses the CodecConfig parameter (such as EBB encoding requiring slots-per-epoch). The default implementation explicitly discards the config (_ccfg), which is only valid for the trivial case where no extra config is needed.

**Implications:** For the Python implementation: (1) We must define CodecConfig as a per-block-type configuration container, potentially as a generic/parameterized class. (2) The default encode path should ignore the config and delegate to a standard serialization method. (3) For block types like EBBs that need slots-per-epoch, we must implement custom encode_disk that actually reads from the CodecConfig. (4) We need to ensure the data family pattern is correctly translated—likely via a registry or type-dispatch 

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 4. 16aaa0d8

**Era:** shelley-ma

**Spec says:** produced(pp, stpools, txb) = ubalance(outs(txb)) + coinToValue(txfee(txb) + totalDeposits(pp, stpools, txcerts(txb))). The function sums the unspent balance of outputs, the fee, and total deposits from certificates. There is no donation term.

**Haskell does:** The Haskell implementation computes: balance(outs(txb)) + inject(txb.txfee) + inject(newDeposits pp st txb) + inject(txb.txdonation). It includes an additional 'txdonation' term that is not present in the MA-era spec rule. Additionally, it uses 'newDeposits' rather than 'totalDeposits', and 'balance' rather than 'ubalance'.

**Delta:** 1) The Haskell code includes a 'txdonation' term (inject(txb.txdonation)) which is absent from the MA-era spec formula. This was likely added in the Conway era. 2) The function name 'newDeposits' is used instead of 'totalDeposits' — this may be a renaming or a semantic change in how deposits are computed across eras. 3) 'balance' vs 'ubalance' naming difference (likely cosmetic — both compute the sum of values in a UTxO set).

**Implications:** For a Python implementation targeting the MA (Mary/Allegra) era spec: (1) Do NOT include txdonation in the produced calculation — it does not exist in the MA spec. (2) Use totalDeposits as specified. (3) If implementing for Conway era, the txdonation term must be added. The discrepancy means era-conditional logic may be needed. The 'newDeposits' vs 'totalDeposits' difference should be investigated to ensure deposit calculation semantics match.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 5. 45b9a051

**Era:** multi-era

**Spec says:** When deserialising a block, the original byte-level encoding (possibly non-canonical) must be retained and used to annotate the block. Hashing must be performed on the original annotated serialisation, not a re-serialised canonical encoding.

**Haskell does:** The BlockBody implementation shown is a trivial encode/decode of raw bytes. The actual annotation-preserving logic lives in the 'Annotated' infrastructure (e.g., decodeAnnotator, Annotator types) used by higher-level types like Data, TxDats, Redeemers etc. The roundTripAnnEraTypeSpec test specifically tests that annotated types survive a roundtrip with their original encoding preserved. The BlockB

**Delta:** The provided Haskell code snippet (BlockBody Serialise instance) does not show the annotation-preservation mechanism. The real implementation uses Annotator-based decoding for types like Data, TxDats, and Redeemers. The test suite uses roundTripAnnEraTypeSpec (annotated roundtrip) alongside roundTripEraTypeSpec (plain roundtrip) to verify both paths. A Python implementation must separately handle the annotated decode path to preserve original bytes.

**Implications:** Python implementation must: (1) implement an annotation mechanism that captures original bytes during CBOR decoding, (2) ensure hash computation uses the captured original bytes rather than re-encoded bytes, (3) handle the known Datum non-roundtrip issue (NoDatum is not encoded/decoded), (4) ensure types like Data, BinaryData, TxDats, Redeemers all roundtrip correctly through both annotated and plain paths.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 6. 57a18e8e

**Era:** multi-era

**Spec says:** The storage decoder for annotated types has type `forall s. Decoder s (ByteString -> blk)` — it returns a function that must be applied to the original encoding bytes to produce the fully annotated block. This asymmetry between encoder (blk -> Encoding) and decoder (Decoder s (ByteString -> blk)) is the reason for splitting serialisation classes for storage. Network serialisation handles this diff

**Haskell does:** No implementing code was found to verify the pattern is correctly implemented.

**Delta:** Cannot verify that the annotated decoder pattern (returning ByteString -> blk function) is implemented, nor that the serialisation class split (EncodeDisk/DecodeDisk vs EncodeNodeToNode/DecodeNodeToNode) is properly maintained. Without code, we cannot confirm the asymmetry is handled correctly.

**Implications:** The Python implementation must replicate this asymmetry: the storage decoder must return a callable that accepts the original bytes and produces an annotated block. If this pattern is not followed, annotated blocks will lose their original byte representation, which is needed for hashing and integrity checks. The Python implementation should also maintain separate serialisation interfaces for storage vs network, with the network path using CBOR-in-CBOR instead of the function-returning decoder p

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 7. 61d6bbdb

**Era:** multi-era

**Spec says:** The SerialiseNodeToNode class requires explicit implementations of encodeNodeToNode and decodeNodeToNode parameterised by CodecConfig and BlockNodeToNodeVersion.

**Haskell does:** The Haskell implementation provides default method implementations via the Serialise class that completely ignore both the CodecConfig and the BlockNodeToNodeVersion arguments, falling back to unversioned encode/decode.

**Delta:** The spec describes a versioned, config-aware serialisation interface, but the Haskell code provides a convenience default that silently discards version and config information. Any type that relies on the default implementation will not support version-differentiated wire formats, which may be intentional for simple types but could mask missing version-aware implementations for types that need them.

**Implications:** In a Python implementation: (1) We must be aware that some types may use a trivial CBOR Serialise encoding that ignores config and version — our Python equivalent should handle this case. (2) We should not assume all types use versioned encoding; we need to determine per-type whether the default or a custom implementation is used. (3) For types that do override with version-aware logic, our Python code must faithfully replicate that version-dependent encoding to maintain wire compatibility.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 8. 63479c53

**Era:** multi-era

**Spec says:** Tx is a record with four fields: body (TxBody), wits (TxWitnesses), txsize (N), and txid (TxId). txsize and txid are derived from the serialized form and must be preserved since Cardano serialization is not canonical.

**Haskell does:** AlonzoTx has four fields: atBody (TxBody), atWits (TxWits), atIsValid (IsValid), and atAuxData (StrictMaybe TxAuxData). It does NOT store txsize or txid as explicit fields. Instead, txsize is computed on-the-fly from the serialized bytes (via the Sized wrapper or during validation), and txid is computed by hashing the body. Additionally, AlonzoTx includes atIsValid (a phase-2 validation flag) and 

**Delta:** 1) The spec's txsize and txid fields are not stored in AlonzoTx; they are computed lazily/on-demand. 2) AlonzoTx adds atIsValid and atAuxData fields not present in the spec's Tx record. 3) The spec treats txsize/txid as first-class preserved data from deserialization, while Haskell recomputes them. This works because Haskell preserves the original serialized bytes via 'Memo' pattern for non-canonical serialization support.

**Implications:** Python implementation must decide whether to store txsize and txid explicitly (matching the spec) or compute them on demand (matching Haskell). If storing explicitly, deserialization must capture the original bytes to derive both values. The Python Tx type should also account for IsValid and AuxData fields present in Haskell but absent from the formal spec, as they are needed for real transaction processing.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 9. 6d82dc73

**Era:** byron

**Spec says:** A Byron public key ('pubkey') is defined as raw bytes ('bytes') with no specific length constraint in the CDDL specification.

**Haskell does:** The Haskell implementation serializes/deserializes Byron verification keys as XPub (extended public key) raw bytes via Crypto.HD.xpub/unXPub. The Crypto.HD.xpub function enforces that the input must be exactly 64 bytes (32-byte Ed25519 public key + 32-byte chain code), returning an error for any other length.

**Delta:** The spec says 'bytes' (unbounded), but the implementation constrains this to exactly 64 bytes representing a cardano-crypto XPub (extended verification key). The deserialisation rejects any byte string that is not a valid 64-byte XPub.

**Implications:** Our Python implementation must enforce the 64-byte XPub constraint when deserializing Byron public keys. Simply accepting arbitrary bytes would diverge from the Haskell behavior. We need to use an equivalent Ed25519 extended public key library (e.g., emip3 or PyNaCl with chain code handling) that validates the 64-byte format.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 10. 77805015

**Era:** plutus

**Spec says:** dHead decodes the first byte of a CBOR-encoded bytestring into (remaining bytes, major type 0-7, argument 0 to 2^64-1). The first byte n is split: major_type = div(n,32), additional_info = mod(n,32). If additional_info ≤ 23, argument = additional_info directly. If 24, read 1 byte. If 25, read 2 bytes. If 26, read 4 bytes. If 27, read 8 bytes. Undefined for empty input, too-short input, or addition

**Haskell does:** No implementing Haskell code was found for dHead.

**Delta:** No implementation exists to compare against. The spec defines a partial function (undefined for empty input, too-short input, and additional info values 28-31) that must be faithfully implemented.

**Implications:** The Python implementation must handle all cases: (1) direct argument for additional_info 0-23, (2) multi-byte argument reads for 24-27, (3) raise appropriate errors for additional_info 28-31, empty input, and insufficient bytes. Care must be taken with big-endian byte interpretation for bsToInt_k and ensuring the argument fits in a 64-bit unsigned integer.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 11. 87bb4dba

**Era:** shelley-ma

**Spec says:** The UTxO-inductive rule for MA includes precondition 8: adaID ∉ dom(forge(tx)) — no Ada forging allowed, and precondition 9: for all txout in txouts(txb), getValue(txout) ≥ 0 (all multi-asset output quantities must be non-negative). The min UTxO check is: getCoin(txout) ≥ valueSize(getValue(txout)) * minUTxOValue(pp), scaling by output size.

**Haskell does:** The Haskell implementation does NOT check adaID ∉ dom(forge(tx)) (no Ada forging check) and does NOT explicitly check getValue(txout) ≥ 0 (non-negative multi-asset quantities). The min UTxO check is delegated to validateOutputTooSmallUTxO which may use a simpler check (c ≥ minUTxOValue pp) rather than the size-scaled version. Additionally, the Haskell code includes two extra network ID validation 

**Delta:** Three spec preconditions (no-Ada-forge, non-negative multi-asset quantities, size-scaled minUTxO) appear absent or simplified in the Haskell code. Two network ID checks are present in Haskell but not in the spec excerpt. The fee validation function (validateFeeTooSmallUTxO) takes utxo as an extra parameter beyond what the spec's minfee(pp, tx) suggests, possibly for reference script size calculations in later eras.

**Implications:** Python implementation should: (1) implement the adaID forge check if targeting the MA era spec, (2) implement non-negative multi-asset quantity checks on outputs, (3) implement size-scaled minUTxO checks for MA outputs, (4) include network ID validation checks matching Haskell behavior even though they aren't in this spec excerpt, (5) be aware that validateFeeTooSmallUTxO may need access to the UTxO for reference script fee calculations.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 12. 8a1184b6

**Era:** shelley-ma

**Spec says:** valueSize(v) = k + k' * |{ (pid, aid) : v pid aid ≠ 0 ∧ (pid, aid) ≠ (adaID, adaToken) }|, where k and k' are constants and the set counts the number of distinct non-zero non-Ada (PolicyID, AssetID) pairs in the Value.

**Haskell does:** The Haskell implementation uses utxoEntrySize which computes utxoEntrySizeWithoutVal (=27) + size(v) + dataHashSize(dh). The 'size' function on MaryValue accounts for the serialized size of the entire Value including policy IDs, asset names, and their byte lengths — not just the count of distinct non-zero non-Ada pairs. The spec formula uses only the count of (pid, aid) pairs multiplied by a const

**Delta:** The spec's valueSize formula is a simplified abstraction: k + k' * numAssets. The Haskell implementation computes a more granular size that accounts for (1) the number of distinct policy IDs, (2) the number of assets per policy, and (3) the byte lengths of asset names. This is why outputs with the same number of assets but different name sizes (e.g., smallestName vs largestName 65) yield different min UTxO values in the golden tests. The spec formula would produce the same result for both since 

**Implications:** A Python implementation that literally follows the spec formula (k + k' * numAssets) will NOT match the golden test vectors. The Python implementation must replicate the actual Haskell size calculation for MaryValue, which sums up: (1) a base overhead, (2) per-policy overhead (28 bytes for each policy ID), (3) per-asset overhead, and (4) the actual byte length of each asset name. The coinsPerUTxOWord (or coinsPerUTxOByte in Babbage+) parameter is then applied to this size.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 13. 8b36783b

**Era:** plutus

**Spec says:** An encoder e_X : X → B* is a total function from a set X to a finite bytestring. It is a pure mathematical function with no additional parameters.

**Haskell does:** The Haskell Encoding type is defined as `newtype Encoding = Encoding (Version -> C.Encoding)`, meaning the encoder is parameterized by a Version. The actual CBOR output depends on which protocol version is supplied, making it a family of encoders indexed by Version rather than a single pure function.

**Delta:** The spec defines a single encoder per type, but the Haskell implementation makes encoding version-dependent. The same value can produce different CBOR bytes depending on the Version parameter. This is not captured in the abstract spec.

**Implications:** The Python implementation must account for version-dependent encoding. When translating golden tests, the version/era context (e.g., Alonzo) must be matched exactly. The Python CBOR serialization layer should either accept a version parameter or be configured per-era to match the Haskell behavior. Golden test vectors are only valid for the specific era/version they were generated with.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 14. 8c9d3cea

**Era:** multi-era

**Spec says:** The in-memory representation of blocks, headers, transactions etc. must carry the original serialisation bytes (annotation) alongside the logical fields, because non-canonical CBOR encodings mean multiple distinct byte representations can decode to the same logical value, and the hash must be computed over the original bytes.

**Haskell does:** The Haskell implementation uses the Annotator pattern and roundTripAnnEraTypeSpec to verify that annotated types preserve byte-level identity through serialization round-trips. Types like Data have both annotated (Ann) and non-annotated round-trip tests. The Datum type is known NOT to round-trip (NoDatum is not encoded), which is acknowledged via xdescribe.

**Delta:** No implementing Python code was found. The annotation pattern (carrying original bytes alongside decoded values) needs to be implemented in the Python codebase. Without it, hashing of deserialized-then-reserialized values may produce different hashes than the original, which is a correctness-critical issue for block/transaction validation.

**Implications:** The Python implementation must: (1) implement an annotation mechanism that stores original CBOR bytes alongside decoded values, (2) ensure hash computation uses the original bytes not re-serialized bytes, (3) handle the Datum/NoDatum edge case explicitly, (4) ensure all annotated types (Data, block headers, transactions, etc.) preserve byte-level identity through deserialization.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 15. 9ac64613

**Era:** shelley-ma

**Spec says:** ubalance : UTxO → Value computes the total balance by summing getValue(u) for all entries, returning a Value (multi-asset type encompassing Coin and native tokens with PolicyID/AssetID quantities).

**Haskell does:** The `balance` function sums only Lovelace (Coin) via `sumLovelace . fmap compactTxOutValue`, where compactTxOutValue extracts only the Lovelace component via `txOutValue . fromCompactTxOut`. The existing test `txInBalance` also uses `sumCoinUTxO` which sums only Coin. Multi-asset token quantities are ignored.

**Delta:** The spec defines ubalance as returning a full multi-asset Value (summing all PolicyID/AssetID quantities), but the Haskell implementation only sums the Lovelace/Coin component, discarding native token balances. This is a deliberate simplification in the Shelley-era implementation where multi-asset was not yet supported, but it diverges from the general Babbage/Conway-era spec.

**Implications:** The Python implementation must decide which era to target. For Babbage/Conway conformance, ubalance MUST sum full multi-asset Values (Coin + native tokens). If we only sum Lovelace, we will fail multi-asset balance checks in UTXOW and UTXO rules. The Python implementation should sum the complete Value type to be spec-compliant. Test coverage must verify both the Coin-only path (for Shelley compatibility) and the full multi-asset path.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 16. 9d9e96de

**Era:** shelley-ma

**Spec says:** scriptsNeeded is the union of four sets: (1) validator hashes from script-locked inputs, (2) script credential hashes from script-based reward withdrawals, (3) script addresses intersected with certWitsNeeded, and (4) dom(forge(txb)) — the policy IDs of all tokens being forged/burned. The fourth component is the MA-era addition.

**Haskell does:** The getShelleyScriptsNeeded function computes only three of the four sets: (1) script hashes from script-locked inputs via txinsScriptHashes, (2) script hashes from withdrawal credentials, and (3) script hashes from certificates via getScriptWitnessTxCert. It does NOT include dom(forge(txb)) — the minting/forging policy IDs. This is the Shelley-era implementation; the MA-era must override or exten

**Delta:** The provided Haskell code (getShelleyScriptsNeeded) is the Shelley-era base implementation and is missing the fourth union component: dom(forge(txb)). The MA (Mary) era must add this component, likely via an era-specific override or extension. The spec rule shown is the MA-era version of scriptsNeeded, but the Haskell code shown is the Shelley base. A Python implementation targeting the MA era must include all four components, including minting policy IDs.

**Implications:** A Python implementation must: (1) ensure the MA-era scriptsNeeded includes dom(mint(txBody)) as the fourth component, (2) be aware that the Shelley base only has three components, and (3) correctly layer the MA extension on top of the Shelley base. If we only translate the shown Haskell code, we will miss minting policy script requirements, leading to transactions that forge tokens without requiring the corresponding policy scripts — a critical validation gap.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 17. 9de0dee9

**Era:** byron

**Spec says:** addressid is defined as blake2b-224 hash, implying a single Blake2b-224 hash of the address data.

**Haskell does:** The Haskell implementation uses a two-step hashing process: first it CBOR-serializes the input and hashes it with SHA3-256, then it hashes the resulting SHA3-256 digest with Blake2b-224. The final output is indeed a Blake2b-224 digest, but the input to Blake2b-224 is not the raw address data — it is the SHA3-256 hash of the CBOR-serialized address data.

**Delta:** The spec's CDDL definition only states the output type (blake2b-224), but the Haskell code reveals a double-hashing scheme: CBOR-serialize → SHA3-256 → Blake2b-224. A naive implementation that applies Blake2b-224 directly to the address data (or even to CBOR-serialized data without the intermediate SHA3-256 step) would produce incorrect address identifiers.

**Implications:** The Python implementation MUST replicate the exact two-step process: (1) CBOR-serialize the input using Byron-era protocol version encoding, (2) compute SHA3-256 of the serialized bytes, (3) compute Blake2b-224 of the SHA3-256 digest. Missing either the CBOR serialization step or the intermediate SHA3-256 hash will produce completely wrong address IDs that won't match any Byron-era addresses on-chain.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 18. a8c6d74d

**Era:** shelley-ma

**Spec says:** getOut transforms a TxOut into a UTxOOut by extracting the address and value: getOut(txout) = (getAddr(txout), getValue(txout)). This implies UTxO outputs are (Address, Value) pairs, a projection from TxOut.

**Haskell does:** The Haskell implementation (txouts) does NOT apply a getOut projection. It builds a UTxO map from TxIn to the full TxOut (called 'out') without stripping any fields. The TxOut is used as-is as the UTxO entry value. In later eras (Mary, Alonzo, Babbage), TxOut carries additional fields (e.g., datum hashes, reference scripts, inline datums) that are all preserved in the UTxO.

**Delta:** The spec defines getOut as a projection that extracts only (address, value) from a TxOut, but the Haskell code retains the full TxOut in the UTxO without any projection. In the Shelley era this is effectively equivalent since TxOut is essentially (Address, Value), but in later eras the distinction matters because TxOut contains additional fields (datum hash, inline datum, reference script) that the spec's getOut would discard.

**Implications:** For a Python implementation: (1) In Shelley era, UTxO entries can be modeled as (Address, Value) pairs matching the spec literally. (2) In later eras, we need to decide whether to follow the spec's getOut projection or the Haskell approach of keeping full TxOut. The Haskell approach is the pragmatic one since later specs update getOut to include additional fields. (3) The txouts function also handles the construction of TxIn keys (pairing txId with output indices starting from minBound/0), which

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 19. b0a8e8a3

**Era:** multi-era

**Spec says:** Ix is an abstract type representing an index used to identify a specific output within a transaction. The spec treats Ix as an abstract type without specifying its concrete representation or range.

**Haskell does:** TxIx is implemented as a newtype wrapper around Word16, giving it a concrete range of 0 to 65535. It derives Enum and Bounded, meaning minBound = TxIx 0 and maxBound = TxIx 65535.

**Delta:** The spec leaves Ix abstract, but the Haskell implementation concretizes it as Word16 (unsigned 16-bit integer). This constrains the maximum number of outputs per transaction to 65536 (indices 0-65535). Any Python implementation must match this Word16 representation to ensure serialization compatibility and proper bounds checking.

**Implications:** The Python implementation must: (1) use a 16-bit unsigned integer for TxIx (range 0-65535), (2) ensure CBOR encoding/decoding matches Word16 semantics, (3) reject values outside the 0-65535 range, (4) maintain the same Eq/Ord behavior as unsigned integer comparison.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 20. c06bf8f1

**Era:** plutus

**Spec says:** Extra padding bits are appended at the end of the encoding to ensure the total number of bits is a multiple of 8, allowing the serialised output to be treated as a bytestring.

**Haskell does:** No implementing code was found in the provided sources. The actual implementation likely lives in the 'flat' serialisation library used by plutus-core (the 'flat' Haskell package), which uses a specific padding convention: padding bits are all 1-bits followed by enough bits to reach a byte boundary, with a minimum of 1 padding bit.

**Delta:** The spec describes the padding requirement abstractly without specifying the exact padding bit values or the minimum padding. The actual 'flat' encoding convention uses a specific scheme (a 0 bit to mark end-of-content, then 1-bits to fill the byte) or similar. Without the implementing code, the exact padding convention cannot be verified against the spec text alone.

**Implications:** The Python implementation must match the exact padding convention used by the Haskell 'flat' library (not just any padding to a byte boundary). If the padding scheme differs, serialised programs will not be interoperable. The Python implementation should be tested against Haskell-produced reference bytestrings to ensure byte-level compatibility.

**Our status:** Ported (m7.5.1) in the uplc fork (`uplc.flat_decoder`, `uplc.flat_encoder`, from vibe #183), imported through `vibe.cardano.core_types` (`deserialise_script`). The Haskell convention is the `Filler` of plutus-core's `PlutusCore.Flat.Filler` (zero bits, then a final one bit, ending on a byte boundary; the Haskell does/Delta lines above have it backwards). The ledger decodes with `PlutusCore.Flat.Run.unflatWith`, which wraps `UntypedPlutusCore.Core.Instance.Flat.decodeProgram` in `postAlignedDecoder` and runs it with `PlutusCore.Flat.Decoder.Run.strictDecoder`; that fails with `tooMuchSpace` unless decoding ends exactly at the last byte with bit offset 0, so no trailing bits or bytes are accepted. Verified against 1087 programs answered by plutus 1.71.0.0's `uplc` (every padding bit flipped, appended bytes, truncations) and the plutus-conformance 1.71 `.flat` files, which re-encode byte-identically (fork `tests/test_flat_mutations.py`, `tests/test_plutus_conformance.py`).

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 21. d70b1ed3

**Era:** shelley

**Spec says:** address_id = blake2b44(sha3_256(b)) where b = 0x830082005840 | pubkey_bytes | chain_code_bytes | attributes_bytes. The blake2b output is 224 bits (28 bytes).

**Haskell does:** The implementation constructs `bytes = prefix <> keyBytes <> cc <> attributes` where prefix is the literal bytestring '\131\00\130\00\88\64' (which is 0x830082005840 in hex). It then applies SHA3-256 via `hash_SHA3_256`, followed by `hash_crypto` which uses ADDRHASH (Blake2b_224) to produce the final KeyHash. The two-step hash matches the spec. However, the hash_crypto function uses `hashWith @ADD

**Delta:** The Haskell `Hash.hashWith @ADDRHASH id` applies Blake2b_224 directly to the raw SHA3-256 output bytes without any additional CBOR tag wrapping. However, the cardano-ledger Hash module's `hashWith` may include a CBOR tag prefix depending on the version. A Python implementation must ensure it applies plain Blake2b-224 to the raw SHA3-256 digest bytes, matching the exact behavior of `Hash.hashWith @ADDRHASH id` (which passes bytes through `id` — i.e., no additional serialization).

**Implications:** Python implementation must: (1) construct the prefix as exactly bytes 0x830082005840, (2) concatenate pubkey (32 bytes) + chaincode (32 bytes) + attributes (CBOR-encoded), (3) apply SHA3-256, (4) apply Blake2b-224 (28-byte output) to the SHA3-256 digest. The `id` in `hashWith @ADDRHASH id` means no extra wrapping — just raw Blake2b-224 on raw bytes. Must verify against golden vectors from the Haskell test.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 22. db403a6b

**Era:** byron

**Spec says:** A Byron main block ('mainblock') is serialized as a 3-element CBOR structure containing [header (blockhead), body (blockbody), extra (attributes array)]. This is the top-level wire format.

**Haskell does:** The Haskell implementation wraps Byron blocks in a 2-element discriminated union: [tag, pre-encoded-block-bytes]. Tag 0 = boundary block (EBB), tag 1 = main block. The inner pre-encoded bytes for a main block (tag=1) presumably contain the 3-element [header, body, extra] structure from the spec, but the top-level encoding is NOT the 3-element mainblock directly — it is a 2-element [discriminator, 

**Delta:** The spec defines 'mainblock' as the 3-element [header, body, extra] structure, but the actual on-wire format has an additional outer layer: a 2-element CBOR list [Word tag, pre-encoded block bytes]. The spec's 'mainblock' structure corresponds to the inner payload when tag=1, not to the outermost serialization. The Haskell code uses CBOR.encodePreEncoded to embed already-serialized block bytes, meaning the 3-element structure exists within the annotation bytes but is not directly constructed by 

**Implications:** Our Python implementation must NOT serialize a Byron main block as just the 3-element [header, body, extra]. Instead, it must wrap all Byron blocks in a 2-element list [tag, block_bytes] where tag distinguishes main (1) from boundary (0) blocks. The 3-element mainblock structure from the spec applies only to the inner block payload. Failing to include the outer discriminated union wrapper will produce wire-incompatible serialization that Cardano nodes will reject.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 23. dc03f986

**Era:** multi-era

**Spec says:** TxOut is a triple of (Addr, Value, Maybe DataHash) — three fields where the third is an optional data hash.

**Haskell does:** TxOut has four fields: Address, Value, OutputDatum (which generalizes Maybe DataHash to include inline datums), and Maybe ScriptHash (reference script). This reflects the Babbage-era evolution beyond the Alonzo spec.

**Delta:** The Haskell implementation extends the spec's 3-tuple to a 4-tuple, replacing Maybe DataHash with the richer OutputDatum type (which can be NoOutputDatum, OutputDatumHash, or OutputDatum with inline datum) and adding an optional reference script field. The Alonzo-era AlonzoTxOut used in tests matches the spec more closely with (Addr, Value, StrictMaybe DataHash).

**Implications:** Our Python implementation must support both the Alonzo-era 3-field TxOut (Addr, Value, Maybe DataHash) for Alonzo-era validation and the Babbage+ 4-field TxOut for later eras. The min UTxO calculation depends on the serialized size of TxOut, so the field structure directly impacts correctness. We need to ensure AlonzoTxOut and BabbageTxOut are both modeled correctly.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 24. e7a21c6a

**Era:** multi-era

**Spec says:** TxBody is a record with exactly 5 fields: txins (P TxIn), txouts (Ix ⇀ TxOut), txfee (Coin), txvote (List GovVote), and txprop (List GovProposal). The txouts field is an indexed finite map (Ix ⇀ TxOut), and the spec includes governance fields (txvote, txprop) suggesting Conway-era modeling.

**Haskell does:** BabbageTxBodyRaw has 16 fields including txins, outputs (as StrictSeq of Sized TxOut, not an Ix-keyed map), fee, plus many additional fields not in the spec: collateralInputs, referenceInputs, collateralReturn, totalCollateral, certs, withdrawals, validityInterval, update, reqSignerHashes, mint, scriptIntegrityHash, auxDataHash, networkId. Notably, governance fields txvote and txprop are entirely 

**Delta:** 1) The spec's txouts is modeled as Ix ⇀ TxOut (explicit finite map), while Haskell uses StrictSeq (Sized (TxOut era)) where the index is implicit from position. 2) The spec includes txvote and txprop (Conway governance), but the Babbage implementation has neither — these would appear in ConwayTxBody instead. 3) Haskell has 11 additional fields (collateral inputs, reference inputs, collateral return, total collateral, certs, withdrawals, validity interval, update, required signer hashes, mint, sc

**Implications:** For a Python implementation: (1) If targeting the spec literally, txouts should be a dict-like mapping from Ix to TxOut, but the Haskell approach of using a sequence with implicit indexing is equivalent and may be simpler. (2) Governance fields (txvote, txprop) are Conway-era and should not be included in Babbage-era TxBody — the Python implementation must be era-aware. (3) Many Haskell fields (collateral, reference inputs, mint, validity interval, etc.) are needed for real transaction processin

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 25. f6751015

**Era:** byron

**Spec says:** vsssec is encoded as raw bytes using the Binary instance for Scrape.Secret, a type from the SCRAPE Verifiable Secret Sharing scheme.

**Haskell does:** No implementing Haskell code was found for this rule. The Binary instance for Scrape.Secret (from the pvss-haskell / cardano-crypto package) determines the exact byte layout, but this implementation was not provided for review.

**Delta:** Without the Haskell implementation of the Binary instance for Scrape.Secret, we cannot verify the exact byte-level encoding format (e.g., compressed vs uncompressed point, endianness, length prefixing). The spec only says 'bytes' which is maximally permissive in CDDL, but the actual encoding is determined entirely by the Binary instance which is opaque from the spec alone.

**Implications:** The Python implementation must exactly match the Binary instance serialization format for Scrape.Secret from the pvss-haskell / cardano-crypto library. Without the reference implementation, we risk encoding mismatches. We should extract test vectors from real Byron-era blocks or the Haskell test suite to validate our encoding. Key unknowns: (1) exact byte length of the encoded secret, (2) whether it uses compressed or uncompressed curve point representation, (3) any length prefix or framing with

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 26. f7671b7b

**Era:** plutus

**Spec says:** stoi(l) is defined as big-endian: for l = l' · n (where n is the LAST byte), stoi(l) = 256 × stoi(l') + n. This means the leftmost byte is the most significant.

**Haskell does:** byteStringToNum uses BS.foldr with (\w i -> i `shiftL` 8 + fromIntegral w) 0, which processes bytes from right to left, accumulating by shifting left. For a ByteString [b0, b1, b2], foldr processes b0 first (outermost), then b1, then b2 (innermost). The innermost (b2) gets shifted the most. However, BS.foldr iterates from index 0 (leftmost) outward, so the final result is: b2 is processed first as

**Delta:** The spec defines stoi as big-endian (leftmost byte is most significant), but the Haskell implementation computes a little-endian interpretation (rightmost byte is most significant). For bytestring [0x01, 0x02], the spec gives 258 (1*256+2), but the Haskell code gives 513 (2*256+1).

**Implications:** The Python implementation MUST follow the spec (big-endian), i.e., equivalent to int.from_bytes(bs, 'big'). If we naively translated the Haskell foldr pattern, we would get little-endian which is wrong per the spec. However, the Haskell code may be correct in context if ByteStrings in the Cardano codebase are stored in reversed/little-endian order internally, or if itos also uses the matching little-endian convention, making roundtrips consistent. The Python implementation should use big-endian 

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---


## Deliberate deviations (vibe-node vs Haskell)

The entries below come from the kept-divergence review of 2026-12-21 and are updated for Elder Millenial's [technology decisions of 2026-12-22](../../development/rework-plan.md#technology-decisions-2026-12-22). The status values are defined in the [gap analysis](../gap-analysis.md#deliberate-deviations-found-in-the-2026-12-21-review).

## Serialization — CBOR comes from Python libraries (Elder's cbor2 fork plus a ledger-binary layer), not cborg

**Spec reference:** RFC 8949 (CBOR); Haskell: cborg 0.2.10.0 wrapped by cardano-ledger-binary (`Cardano.Ledger.Binary.Decoding`, `Cardano.Ledger.Binary.Encoding`); typed-protocols codecs over cborg (`Network.TypedProtocol.Codec.CBOR`, `vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/*/Codec.hs`).

**Era:** all

**Spec says:** RFC 8949 allows several encodings of one value and leaves duplicate-key handling to the application.

**Haskell does:** one compiled CBOR library, cborg, sits under everything: ledger decoders (through cardano-ledger-binary's version-gated combinators), Plutus `Data` and every mini-protocol codec. Its exact primitives (`decodeListLen`, `decodeWord16` and so on) decide which bytes are accepted.

**Delta:** vibe-node runs CBOR in Python, in three places today: the strict, version-gated decoder of module 1.1 (`vibe.cardano.binary`, merged in #178); the Plutus `Data` codec of the uplc fork (`uplc.data_codec`), which vibe imports only through `vibe.cardano.core_types`; and `legacy_cbor` under the N2N and N2C message codecs and the other legacy modules, which keeps the behaviour of `cbor2pure` (a fork of cbor2's pure-Python codec they used until module 1.1c) on the cbor2 fork. Decisions B1 and B2 consolidate this: the generic, spec-level pieces (a token-level reader with byte offsets, iterative decoding, a duplicate-key policy and reporting, well-formedness and preferred-serialization checks, and the encoder with pre-encoded splicing) move into Elder's cbor2 fork, branch `cardano/6.1.5`, written so they can go upstream. vibe-node keeps only the cardano-ledger-binary layer: version gates and named records.

**Implications:** accept/reject verdicts must equal cborg's for every input, including malformed ones, and are checked against the Haskell goldens and the ledger oracle (the oracle table matched all 769 decoder rows). The network codecs must stop using the lax semantic decoding they inherited from `cbor2pure` (now `legacy_cbor`) (indefinite lengths where definite ones are required, any integer width, tag decoding), which can keep peers that Haskell drops and can emit different bytes. Duplicate cborg readers can drift apart; after the move there must be one reader. Decode speed (about 23 MB/s for the current pure-Python reader) feeds the mempool timing gate.

**Status:** being replaced (B1, B2). The network codecs' `cbor2pure` and the duplicate readers were previously undocumented. Module 1.1c puts the token layer of `vibe.cardano.binary` on the fork's `CBORTokenReader` (35 MB/s on a 70 KB mainnet block, up from 30 MB/s) and makes the fork the only CBOR library: `cbor2pure` is removed, the legacy modules use `legacy_cbor` (checked against the deployed node's runtime behaviour, `cbor2pure` as patched by pycardano, with each behaviour change listed in the audit), and pycardano and uplc come from forks on cbor2 6. The duplicate readers are gone: the Plutus `Data` reader is the uplc fork's `uplc.data_codec` (m7.5.2b), imported only through `vibe.cardano.core_types`, and the interim `ledger/core/_cbor.py` reader and byte encoders, the last duplicate reader, were deleted (VNODE-625). The base types, `Coin`, `ExUnits`/`Prices`, the Conway `PParams`, the governance leaf codecs and the hard-fork history, telescope and Praos state encoders now read through `vibe.cardano.binary`'s `VersionedDecoder` and write through its `Encoder`, with every golden unchanged; `tests/binary/test_forbidden_imports.py` keeps the file deleted and unimported. The last duplicate encoder, the ledger-state `Enc` in `ledger/core/_encoder.py`, is deleted as well (M7.4.1b): its 81 user files write through `binary/encoder.py`, whose `encode_map` and `encode_set` stream a store-held `StateMap`/`StateSet` in `Ord` (`encode_map_ascending` streams the UTxO table), with every golden unchanged; the guard keeps it deleted. Its one rule that differed from Haskell, a definite-length `encodeSeq` of more than 23 elements below version 2 (Haskell's `encodeSeq` is the variable rule at every version, Encoder.hs:512-514), went with it; no converted encoder writes a sequence below version 2 (the Byron address encoder at version 1 and the reference-script bytes at version 0 write only primitives). See the [dependency audit](../../reference/dependency-audit.md#cbor2-6x-fork).

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Serialization — credentials are pycardano's role-blind records, Haskell's roles are phantoms

**Spec reference:** none (a representation choice). Haskell: `data Credential (kr :: KeyRole) = ScriptHashObj !ScriptHash | KeyHashObj !(KeyHash kr)` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Credential.hs:84-101), `newtype KeyHash (r :: KeyRole)` (Keys/Internal.hs:135-137), `coerceKeyRole = coerce` (:84-96).

**Era:** all

**Spec says:** nothing.

**Haskell does:** one `Credential` type whose key role (`Payment`, `Staking`, `DRepRole`, `ColdCommitteeRole`, `HotCommitteeRole`, ...) is a phantom type parameter: two credentials with the same constructor and hash are the same value whatever their role, `Ord` is derived (`ScriptHashObj` first, then the hash bytes), and `KeyHash` is its raw hash.

**Delta:** vibe uses the pycardano fork's `StakeCredential` (`vibe.cardano.core_types.Credential`) for every role, built with `key_hash_obj`/`script_hash_obj`. The fork's other role classes (`DRepCredential`, `CommitteeColdCredential`, `CommitteeHotCredential`) also compare role-blind, by tag and bytes (decision E2), so a committee cold credential finds its committee entry and a DRep delegation target finds its `DRepState`, as in Haskell. Hashes compare equal to their bytes (decision E3), which Haskell's types forbid at compile time but which changes no lookup result. vibe's `VKey` stays raw bytes (a `NewType`), not pycardano's `VerificationKey`; the witnesses hold pycardano's `VerificationKey` only on the wire. `bootstrap_wit_key_hash` and `verify_bootstrap_wit` stay vibe's (Keys/Bootstrap.hs:158-216), checked against the Alonzo golden block's Byron address root. Byron addresses are parsed by the fork's port of the Byron `Address` decoder that Haskell's `decodeBootstrapAddress` runs (Address.hs:695-704; the Byron ledger's `decodeCrcProtected`, attributes and `AddrType`), with its acceptance rules and error texts. `serialise_addr` returns a Byron address's bytes as given, where Haskell's `putAddr` re-encodes the decoded `Address` (Address.hs:278-280); the two can differ only for a Byron address that is not encoded canonically (it matters for `initialFunds` keys only: `from_cbor_both_addr` keeps the wire bytes as Haskell does). The address error texts are Haskell's: a header byte shows without leading zeros (`0b10`, `Show Header`, Address.hs:543-544), and a lone `0x82` byte fails in the Byron decoder (`DecoderErrorDeserialiseFailure "Address" (DeserialiseFailure 1 "end of input")`), as `decodeAddrStateLenientT` selects it (Address.hs:659-660). These two divergences were fixed in the fork at f532f620 (PR #15); before, the fork padded the binary (`0b00000010`) and failed a lone `0x82` with the Shelley header text. On the fork's CBOR path an address or account address must be a definite-length byte string, as `decCBOR @ShortByteString` (cborg's `decodeByteArray`, definite below version 12) requires; anything else fails with `expected string`. vibe's own `from_cbor_both_addr` and `from_cbor_account_address` read the bytes with `Decoder.decode_byte_array`, a sibling of `decode_bytes` with cborg's `decodeByteArray` text (`expected string`, also for an indefinite-length string and a length above `maxBound :: Int`) and ledger-binary's version gate (definite below 12, either form from 12; Decoder.hs:1376-1384, 1614-1630). Before the M7.1.4b repin they read with `decode_bytes` and failed with `expected bytes`. A malformed address or account address is `fail` inside the CBOR decoder, as in Haskell (`decodeAddrStateLenientT` and `decodeAccountAddress` run in the `Decoder`), so vibe's error is `DeserialiseFailure` with Haskell's text at Haskell's offset, just after the bytes; the ledger-state codec's `dec_account_address` is this same port (it was a second decoder with its own texts and `decode_bytes`). Fork PR #16 (merged as fork `main` 91a27fc) decodes every record on the transaction, certificate and governance path as Haskell's three record decoders do (`decodeRecordSum`, `decodeRecordNamed`, `RecD`: definite or indefinite, the size check before or after the fields), with `invalidKey`'s texts for unknown tags, Haskell's legacy-output rules per era, and `Map.fromList`'s last-entry-wins for repeated map keys (a malformed entry that a later one replaces is still an error). vibe's own `decode_credential` and `decode_tx_in` already decode as `decodeRecordSum "Credential"` and `decodeRecordNamed "TxIn"`. One text differs: an unknown credential tag fails in `decode_credential` with its own text, where Haskell's `invalidKey` names the credential's role (`(Int,(Credential Staking)) not a valid key:`), which the role-blind decoder does not know; the verdict is the same.

**Implications:** none for validity on the measured inputs: the fork's 1500 frozen tx-decode verdicts of the 11.2.4 ledger (148 added for addresses by PR #15 and 862 for records, Byron addresses in more positions and eras, legacy outputs and repeated map keys by PR #16; every address error text there equals Haskell's), run through the facade's `Tx`, the mempool admission path that N2C local tx submission feeds, vibe's own `decode_credential`/`decode_tx_in` on the 50 stage-6 record forms and vibe's `from_cbor_both_addr`/`from_cbor_account_address` on the 408 refused address rows and the Byron addresses of the 94 accepted Byron rows (`tests/ledger/core/test_fork_record_differential.py`), the CIP-19 test vectors, the preview chunks 30380-30382 (418 txs, tx ids and bytes), the ledger-state and governance goldens and Haskell's address goldens all agree. Before f532f620 the fork accepted 27 malformed Byron addresses that Haskell refuses (bad attribute values, attribute keys out of order, indefinite-length maps and byte strings, a non-minimal address type) and refused one Haskell accepts; those rows are now in the frozen set. Before 3076dc27 it also accepted an address or account address written as an indefinite-length byte string (outputs and collateral returns in every era, withdrawals, pool reward accounts, proposal return accounts, treasury withdrawals), which Haskell refuses; those rows are in the set too.

Held for later, each with its owner:

* **M7.1.4d (VNODE-686), refuse what Haskell refuses.** Fork PR #19 refuses indefinite-length byte strings in every bytes field below version 12 and the malformed tag-30 rationals (`30([1, null])` and the rest), as Haskell does; vibe runs it since the M7.1.4e repin onto fork main (049db84, 2026-12-26). Still open there: the cbor2 fork's own tag-30 fix and the repin onto fork PRs #20 and #21 (entries below).
* **M7.1.4e (VNODE-687), pre-Conway decode coverage.** Fixed: fork PR #18 decodes genesis delegation (tag 5) and MIR (tag 6) certificates and the `Update` of body key 6 with each era's `PParamsUpdate`, and vibe repinned onto it (fork main 049db84). The six Babbage rows decode with Haskell's TxId (`test_pre_conway_certificate_rows_decode_as_haskell`) and are no longer set aside in `test_core_types_swap.py`.
* **Texts the fork does not match** (verdicts agree; recorded in fork PR #16): short arrays (Haskell names the next item of the enclosing structure), credential unknown keys (the role), nested script-ref and tag-30 texts, and legacy outputs with a short indefinite array. vibe's `decode_credential` has the same credential-role text gap (above).
* **Outside this entry's code, found by the differential run:** the legacy block-body decoder (`serialization/transaction.py`: `decode_block_body_from_array` through `_tx_hash`; the bytes-level `decode_block_body` the run used was deleted in M7.1.14a, and its live twin hashes the same way) hashes a re-encoding of the body, so a body written with indefinite-length records gets a wrong tx id there (the whole-transaction row: `7c7c3692...` against Haskell's `0db4ee70...`); replay and the ledger updater key UTxO entries with it. It is the legacy path M7.1.14 (legacy-serialization-removal) deletes, with the block body moving to M7.1.12. The mempool's `tx_id` is a hash of the whole transaction, not `txIdTx` (M7.8.7, mempool-impl); the differential tests compare the mempool's verdicts only.

**Status:** kept (decisions E1-E6, 2026-12-23); the Byron attribute check and the address error texts are fixed (fork f532f620, 2026-12-24), indefinite-length address bytes are refused (fork 3076dc27, 2026-12-24), Haskell's record decoders are ported (fork PR #16, fork `main` 91a27fc, 2026-12-24), and vibe's address decoders give cborg's `decodeByteArray` text (M7.1.4b). M7.1.4e is fixed and the fork's PR #19 share of M7.1.4d is in (repin onto fork main 049db84, 2026-12-26). Open: the rest of M7.1.4d (above).

**Discovered during:** M7.1.4 (VNODE-492)

---

## Serialization — iterative decoders and evaluators where Haskell recurses

**Spec reference:** none. Haskell: cborg `decodeTerm`, plutus-core `PlutusCore.Data` (`decodeData`, `encodeData`, `Eq`, `memoryUsage`), the Flat decoders and the CEK machine (`UntypedPlutusCore.Evaluation.Machine.Cek.Internal`).

**Era:** all (Plutus: Alonzo onwards)

**Spec says:** nothing about evaluation strategy.

**Haskell does:** these functions recurse on GHC's growable stack, so nesting depth has no practical limit.

**Delta:** these are implemented with explicit stacks: in vibe-node, `binary/term.py` (`decode_term`, `skip_term`) and `binary/reader.py`; in the uplc fork, the `Data` codec (`uplc.data_codec`), the Flat decoder and encoder (`uplc.flat_decoder`, `uplc.flat_encoder`, m7.5.1) and the CEK machine (`uplc.machine`).

**Implications:** this is what makes vibe-node *match* Haskell: a Python `RecursionError` on deep, attacker-chosen input would itself be a divergence. Any recursive path left behind is a bug. With B1 and B5, the generic CBOR reader and the evaluator live in Elder's cbor2 and uplc forks; the iterative requirement goes with them.

**Status:** kept by decision.

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Serialization — network messages are framed by a separate item-boundary scanner

**Spec reference:** none. Haskell: typed-protocols runs cborg's incremental decoder over SDU chunks, bounded by per-state byte limits (`Ouroboros.Network.Driver.Limits`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** framing and decoding are one step: the incremental decoder either completes a message or asks for more input.

**Delta:** module 7.3 plans a structural scanner (`vibe.core.protocols.cbor_framing`) that finds the end of one CBOR item without decoding it and returns "need more", followed by a separate codec decode. If the cbor2 fork's token-level reader (B1) can stream, it replaces the scanner.

**Implications:** the scanner must agree with cborg on well-formedness (reserved additional-information values 28 to 30, break placement, nesting); otherwise malformed input is torn down at a different point than in Haskell. Chain validity is not affected.

**Status:** kept by decision.

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Serialization — `MemoBytes` stores no hash, and `SafeHash` has no phantom index

**Spec reference:** none. Haskell: cardano-ledger-core `MemoBytes {mbRawType, mbBytes, mbHash}` with a lazily memoised hash; `SafeHash i` with a phantom index.

**Era:** all

**Spec says:** hashes are computed over the original serialized bytes.

**Haskell does:** memoises the hash next to the original bytes, and the phantom index stops one kind of hash being used as another at compile time.

**Delta:** `vibe.cardano.binary.memo_bytes.MemoBytes` keeps the raw type and the original bytes and computes `safe_hash()` on each call; `SafeHash` is a `NewType` over bytes. Module 1.3 filled the contract: the bytes are always a `bytes` copy (as `mkMemoBytesForce` copies into a `ShortByteString`), `Eq` compares bytes and value and `Ord` bytes first, as Haskell's instances do, and the hashes of 15 non-canonically written Conway transactions and bodies equal the `TxId`s the 11.2.4 ledger oracle computes over the same bytes.

**Implications:** bytes and hashes are identical; the cost is repeated BLAKE2b work and weaker type safety. Under B3 the types come from Elder's pycardano fork, whose original-bytes hashing must give the same result.

**Status:** kept by decision.

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Serialization — `Annotator` decoding is replaced by an eager `with_slice` over a fully buffered input

**Spec reference:** none. Haskell: cardano-ledger-binary `Decoding/Annotated.hs` (`withSlice`, `decodeFullAnnotator`); cborg decodes incrementally over lazy chunks.

**Era:** all

**Spec says:** nothing.

**Haskell does:** `withSlice` returns an `Annotator` that is applied to the full input later, so the original bytes of each part are recovered after decoding.

**Delta:** `Decoder.with_slice` (`binary/decoding.py`) returns the value and its bytes at once; the `Annotator` type remains only for `decode_full_annotator`. The whole message must be in memory.

**Implications:** the slices and hashes are the same (goldens confirm that GenTx slices hash to Haskell's TxIds). Full buffering is already bounded by the per-state byte limits.

**Status:** kept by decision.

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Serialization — maps keyed by a CBOR `Term` kept wire order, not `Ord Term` order

**Spec reference:** none. Haskell: `Data.Map` ordered by the key type's derived `Ord` instance, including cborg's `Term` (cborg-0.2.10.0 `src/Codec/CBOR/Term.hs:64-82`, `deriving (Eq, Ord, Show, Read)`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** a decoded map always iterates in key order. For `Term` the order is the derived one: constructors by declaration order (`TInt` first, `TDouble` last), then the fields left to right, lists and maps lexicographically, lazy strings by content. GHC derives only `compare` for a type of more than three constructors (`GHC.Tc.Deriv.Generate.gen_Ord_binds`), so `<` and `>` are the class defaults over `compare`, and a NaN float compares `GT` to everything.

**Delta:** until VNODE-624, `binary/decoder.py` `_map_from_list` kept first-occurrence order for `Term` keys, because `Term` had no ordering. Every other key type iterated in ascending order, as `Data.Map` does.

**Implications:** no ledger decoder uses `Term` keys. A codec that re-encodes or folds over such a map needed the order first.

**Status:** repaired in M7.1.1 (VNODE-624). `Term` carries the derived `Eq` and `Ord` (`binary/term.py`: `compare_term`, `_term_eq`, and the rich comparisons built on them), and `_map_from_list` no longer falls back to wire order. `tests/binary/term_ord_corpus.py` holds 25 cases (`map_term`, `set_term`) whose expectations come from the cborg and ledger-binary source; vibe passes all of them (`test_term_ord.py`). The ledger-oracle op that answers them (`decode_primitive` decoders `map_term`, `set_term` in `LedgerOracle.Primitive`) is in the pinned e4 image; recording its table is held off (`docs/development/milestones.md`, "Held off, with owner and tracking", S0/S4), so the oracle half of `test_term_ord.py` skips. A NaN key at version 2 or later is a separate entry below.

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Serialization — a `Term`-keyed map with a NaN key: order and duplicates differ from `Data.Map`'s tree

**Spec reference:** none. Haskell: `Data.Map.Strict.fromList` and `Data.Set.fromList` (containers 0.6.7) over cborg's `Ord Term`.

**Era:** all

**Spec says:** nothing.

**Haskell does:** `compare` answers `GT` whenever either side holds a NaN float (GHC.Classes `instance Ord Double`/`Float`), so `Ord Term` is not a total order. `Map.fromList` then places a NaN key wherever the comparisons along its insertion path send it, which depends on the balanced tree's shape and on whether `fromList` takes its ascending fast path. A NaN node also sends every later key to its right (`insert`, Data/Map/Strict/Internal.hs:516-525), so once a rotation (`balanceR`, Data/Map/Internal.hs:4105-4114) has put an earlier key in a NaN node's left subtree, a later equal key no longer meets it and is inserted a second time. Traced by hand from the containers-0.6.7 source: the map `{1.0: 0, NaN: 1, 5.0: 2, 1.0: 3}` (`TDouble` keys, in that wire order) builds `NaN` as the root with the first `1.0` on its left, so the second `1.0` lands under `5.0`. The `Map` then has 4 entries (`1.0`, `NaN`, `1.0`, `5.0` in `toAscList`), and at version 9 the size check passes.

**Delta:** `_map_from_list` (and `_set_from_list`) sort the keys with Python's stable sort over the same `compare`. Without a NaN key the result is the `Data.Map` order. With one, the order can differ, and so can the duplicate collapse: vibe's `dict` and `frozenset` always merge equal non-NaN keys, while `Data.Map` and `Data.Set` can keep both, as in the example above. So the size can differ at versions 2 to 8, and the verdict can differ from version 9: vibe fails the example with "Final number of elements: 3 does not match the total count that was decoded: 4", where Haskell accepts it. Below version 2 there is no difference: `decodeMapSkel` keeps the wire order and its `>` test accepts a NaN, and vibe does the same (corpus cases `nan-after-one-v1`, `one-after-nan-v1`, `nan-after-nan-v1`).

**Implications:** none today: no ledger decoder uses `Term` keys, and a NaN map key in CBOR is legal but has no ledger use. The Haskell trace above has not been run through the oracle: the corpus leaves NaN keys out at version 2 and later. Matching it exactly would mean porting `Data.Map`'s `insert`, `link` and `fromList` balancing.

**Status:** kept, documented here (VNODE-624 found it). Owner: VNODE-685 (M7.1.1 follow-up, low priority). It is held until a codec folds over or re-encodes a `Term`-keyed map, or until S1 has a free slot. Its oracle half needs the `map_term`/`set_term` decoders in a rebuilt ledger-oracle image.

**Discovered during:** M7.1.1 (VNODE-624), porting `Ord Term`

---

## Serialization — `Term` kept an indefinite-length string as one chunk

**Spec reference:** RFC 8949 §3.2.3 (indefinite-length strings); Haskell: cborg `Codec.CBOR.Term` (`TBytesI`, `TStringI` hold lazy strings; `encodeTerm` writes each chunk), cborg-0.2.10.0 `src/Codec/CBOR/Term.hs:95-102, 203-217`.

**Era:** all

**Spec says:** an indefinite-length string is a sequence of definite chunks; the chunking carries no meaning.

**Haskell does:** `decodeTerm` builds `TBytesI`/`TStringI` from the chunks as a lazy string (`LBS.fromChunks`, `LT.fromChunks`), which keeps the chunk boundaries and drops empty chunks, and `encodeTerm` writes the same chunks back. `decodeTerm` then `encodeTerm` of `5f 41 01 41 02 ff` gives back `5f 41 01 41 02 ff`, and of `5f 41 01 40 ff` gives `5f 41 01 ff`.

**Delta:** until VNODE-624, `vibe.cardano.binary.term` concatenated the chunks, and `encoder.encode_term` wrote one chunk: `5f 42 01 02 ff`. The m7.1.3 encoder table had the case as a strict xfail (`term-8-5f41014102ff`).

**Implications:** none for the ledger: no ledger hash is taken over a re-encoded `Term`, and `MemoBytes` keeps the original bytes in any case. A codec that re-encodes a generic `Term` needed the chunk list.

**Status:** repaired in M7.1.1 (VNODE-624). A `TBytesI`/`TStringI` `Term` holds the tuple of its non-empty chunks, `encode_term` writes them one by one, and equality, hashing and order use the content, as a lazy string's do. The xfail is gone. The encoder table (`golden/coders.oracle.jsonl`) gained six `term` cases (empty chunks, empty strings, nested chunked strings), recorded with the pinned ledger-oracle image, and vibe writes the same bytes for all 519 `encode_primitive` rows.

**Discovered during:** M7.1.3 (memobytes-coders), encoder oracle table

---

## Serialization — `skip_term` accepted an indefinite map that ends after a key

**Spec reference:** RFC 8949 §3.2.2 (an indefinite map holds pairs; a break after a key is not well-formed); Haskell: cborg `decodeTerm` and `decodeMapIndefLen`, cborg-0.2.10.0 `src/Codec/CBOR/Term.hs:197, 244-250`.

**Era:** all

**Spec says:** a map's items come in key-value pairs, so a break where a value is due makes the item malformed.

**Haskell does:** `decodeMapIndefLen` checks for the break with `decodeBreakOr`, then reads a key and a value with `decodeTerm`. When the break follows a key, the value's `decodeTerm` peeks it and fails `unexpected break` without consuming it. So the failure offset is the break's: the pinned 11.2.4 ledger oracle answers `DeserialiseFailure 2 "unexpected break"` for `bf 00 ff`, 4 for `bf 00 01 02 ff`, 3 for `82 bf 00 ff 00` and 3 for `9f bf 00 ff ff`.

**Delta:** vibe's `decode_term` gave that verdict, but `skip_term` (`decode_term(build=False)`) did not. The parity check counted the items that build mode collects, and skip mode collects none, so it accepted all four inputs. Every `skip_term` caller took such bytes as one item. Where vibe keeps the item opaque (the undecoded `Term` fields of the snapshot and HFC disk codecs, `binary_block_info`, the Byron transaction id), it accepted bytes Haskell's decoder refuses. Where vibe decodes the slice again, the second decoder still refused them: a Conway transaction output that is an indefinite map ending after a key (`bf 00 ff`, or after the coin, `... 01 <coin> 02 ff`) was refused by the pycardano fork at the output's own offset, while the pinned oracle puts Haskell's `TxBody` failure at the break (`expected string`, `expected list len or indef`, `MaryValue: expected array or int, got TypeBreak`, by key).

**Implications:** a malformed opaque field went through vibe's skip, where Haskell's decoder fails on it. After the repair, a transaction output with a dangling key fails at Haskell's offset (the break) with `unexpected break`; the typed decoder's message there is the fork's held message gap, not this one.

**Status:** repaired in M7.1.1 (found in the M7.1.12c review). Each indefinite list or map frame keeps the parity of its item count in one int, flipped as each item ends, in both modes, and a break at odd parity in a map fails `unexpected break` at the break. `packages/vibe-cardano/tests/binary/test_skip_term_parity.py` freezes the oracle's `decodeTerm` verdict on 411 inputs (the four above, seven controls and 400 generated small terms with indefinite maps of even and odd length, lists and tags nested in each other; `golden/skip_term_parity.oracle.jsonl`, e4 image `0d75268a`). Both modes give every verdict, offset and message. `test_decode_term_oracle_fuzz.py` now checks `skip_term`'s verdict on each fuzz input too. Three planted mutants (the check dropped in skip mode, the offset one byte late, the count kept only when building) are caught.

**Discovered during:** M7.1.12c, review of the `decodeTerm` sweep

---

## Serialization — Coders apply constructors to all fields at once, and the `Annotator` coders are not ported

**Spec reference:** none. Haskell: cardano-ledger-binary `Cardano.Ledger.Binary.Decoding.Coders` and `Encoding.Coders` (`Decode`/`Encode` GADTs, `<!`, `!>`, `Ann`, `ApplyAnn`, `fieldA`, `fieldAA`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** the coders are typed GADTs: a constructor is curried and each `<!`/`!>` applies one field, and the `Annotator` variants thread the full input to decoders that need original bytes.

**Delta:** `vibe.cardano.binary.coders` has one class per constructor and Python operators for the application (`<<` for `<!`, `>>` for `!>`, `ApplyErr` for `<?`). The constructor is called once with every field, and the field count comes from the same chain, so the length rules (`hsize`, `gsize`, `decodeCount`, `encodeCountPrefix`) are the Haskell ones. There are no `Annotator` coders, since `with_slice` gives a decoder the original bytes directly (see the `Annotator` entry above). The type names in `invalidKey` errors (`(Int,Three) not a valid key:`) come from Haskell's `typeRep`, so a vibe coder passes the name to `Invalid` itself. `field`, `ofield` and `invalidField` are untyped: `ofield` stores the plain value where Haskell wraps it in `SJust`.

**Implications:** verdicts, failure offsets and the `DecoderErrorCustom` and size-mismatch texts equal Haskell's on the Coders decoder table (61 cases, 63 rows) (`golden/coders.oracle.jsonl`). The Coders encoders give Haskell's bytes for the ledger-binary test types.

**Status:** kept by decision (Python has no GADTs).

**Discovered during:** M7.1.3 (memobytes-coders)

---

## Serialization — the float encoders take a Python `float` (a double)

**Spec reference:** RFC 8949 §3.3; Haskell: cardano-ledger-binary `encodeFloat16 :: Float -> Encoding`, `encodeFloat :: Float -> Encoding` (cborg `halfMP`, `floatMP`, `Numeric.Half.toHalf`).

**Era:** all

**Spec says:** nothing about the source width.

**Haskell does:** the half-float and single-float encoders take a `Float`; a `Double` reaches them through GHC's `double2Float` (the oracle calls it directly; `realToFrac` is the same only when GHC's rewrite rule fires), which rounds to single precision (nearest, ties to even) and gives ±Infinity beyond its range. A half float is therefore rounded twice: to `Float`, then by `Half.toHalf`.

**Delta:** only the argument type. `Encoder.encode_float16` and `Encoder.encode_float` take a Python double and first round it to float32 as `double2Float` does (`_double2float`: `struct` round-trip, overflow to ±Infinity); `encode_float16` then rounds that float32 to half, so both round twice, as Haskell does. Checked against the oracle for 14 values at each width (NaN and the signed zeros included) and 5 `half-dr-*` doubles where rounding straight to half would give the other neighbour (the oracle answers the float32 route; an earlier vibe draft rounded straight to half and would have differed on all 5).

**Implications:** no ledger type encodes a float. Plutus `Data` and the ledger have no floats; only generic `Term` re-encoding writes them, and it keeps the width it read.

**Status:** kept (argument type only; the bytes match), documented here.

**Discovered during:** M7.1.3 (memobytes-coders), encoder oracle table; the double rounding from the S0a review of #213

## Serialization — the HFC envelope is decoded separately from the era block, which stays as its original bytes

**Spec reference:** Haskell: ouroboros-consensus-cardano `Ouroboros.Consensus.Cardano.Node` (`encodeDiskHfcBlock`, `decodeDiskHfcBlock`, `getHfcBinaryBlockInfo`, `reconstructHfcNestedCtxt`), HFC `Serialisation.SerialiseNodeToNode` (`dispatchEncoder`, `dispatchDecoder`), `Serialisation.Common` (`encodeNS`, `decodeNS`, `distribSerialisedHeader`); ouroboros-network `Ouroboros.Network.Block` (`wrapCBORinCBOR`, `unwrapCBORinCBOR`, `Serialised`).

**Era:** all (Byron to Dijkstra)

**Spec says:** the consensus CDDL (`serialisedCardanoBlock`, `header`) gives the envelope shapes only.

**Haskell does:** one decoder per envelope: `decodeDiskHfcBlock` reads the list head and the block tag, then runs the era's `decodeDisk` on the rest in the same decoder, so an error in the era block is reported at its offset in the whole input. Inside tag 24 (`unwrapCBORinCBOR` / `fromSerialised`, and Byron's `decodeDepPair`) the era decoder runs over the tag-24 contents, and its failure, or bytes it leaves ("trailing bytes in CBOR-in-CBOR"), fails the outer decoder just past the tag-24 item. When writing, Haskell does not keep the era block's own bytes: `Block h era` is plain data, and `encCBOR` writes a canonical `encodeListLen n` before the memoised header and body parts. Byron writes the block's annotation, the bytes it read.

**Delta:** `vibe.cardano.serialization.cardano_block` decodes the envelope with the same acceptance rules, labels and errors (`CardanoBlock`, `decodeNS`, `DecodeDisk GenDepPair`, `decodeDiskDepIx ByronBlock`, "trailing bytes in CBOR-in-CBOR", "expected tag 24 (CBOR-in-CBOR)"), and keeps the era block or header as a slice of the original bytes. Next to these envelope-only codecs, the `*_strict` codecs (`decode_disk_block_strict`, `decode_n2n_block_strict`, `decode_n2c_block_strict`, `decode_n2n_header_strict`) are Haskell's decoders in full: they run the era decoder from a per-era registry filled by the era modules, at the era's `eraProtVerLow`, where Haskell runs it (in place on disk, inside `fromSerialised` for tag 24), so error offsets and the "trailing bytes in CBOR-in-CBOR" check are Haskell's. Two things follow: (1) until an era's decoder is registered, the envelope-only codecs accept an envelope with a broken era payload, and the strict codecs raise an error that names the owning module; (2) once an era module registers a decoder, the strict codecs give Haskell's verdict without changes to this module (a test registers one-item header decoders and the 4 era-layer header rows then pass). `encode_disk_block` writes what Haskell writes: a Shelley-based era block gets a canonical list head over its original items, so a block received with a non-shortest or indefinite era list head (accepted by Haskell's `decodeRecordNamed "Block"`) is stored and sent on as Haskell would, and `binary_block_info` gives the header offset 3 in those bytes. Neither the envelope-only decode nor that re-encode judges the era block's items with `decodeTerm` rules (m7.1.12c): both walk them with `skip_well_formed`, because Haskell only ever runs the era's typed decoder on them, and that decoder accepts plutus-core's bignum over indefinite byte chunks, which `decodeTerm` refuses. A truncated era block still fails at cborg's offset, because the walk reports the token the input ends in. The same walk lets the envelope-only decode pass an era block with invalid UTF-8 text, which every Haskell era decoder refuses (cborg `decodeString`), as point (1) allows; the strict codecs refuse it. The brief's separate `header_envelope.py` is not created: the header envelope lives in `cardano_block.py`, the contract module every consumer already imports, and the contract field `CardanoBlock.block` became `raw: bytes`.

**Implications:** nothing calls these codecs yet (network, mempool and storage keep their current paths). Consumers that need Haskell's verdict (the block-fetch and chain-sync clients, ChainDB adding a block) use the strict codecs; the envelope-only codecs serve the places where Haskell itself handles `Serialised` bytes without decoding the era value (the block-fetch and chain-sync servers reading from disk). Haskell's block-fetch client does decode the block, and ChainDB writes `encodeDisk` of the decoded block, which `encode_disk_block` reproduces. 201 frozen 11.2.4 oracle vectors check the envelope and the era-list-head re-encode now (the re-encode against the oracle's ledger `block` kind), and the 4 era-layer header rows are strict xfails owned by the era header modules (m7.1.5, m7.2.13), which flip when those modules register their decoders.

**Status:** kept, documented here.

**Discovered during:** M7.1.7 (cardano-envelope-codecs)

## Serialization — datum and script byte strings are definite-length below version 12, though the CDDL says `bytes`

**Spec reference:** Conway CDDL (`vendor/cardano-ledger/eras/conway/impl/cddl/data/conway.cddl`): `data = #6.24(bytes .cbor plutus_data)` (line 206), `script_ref = #6.24(bytes .cbor script)` (line 364), `script_pubkey = (0, addr_keyhash)` (line 394), and the `plutus_v1_script` .. `plutus_v3_script` byte strings; the same rules in the Alonzo and Babbage CDDL.

**Era:** Alonzo to Conway (protocol versions below 12); Allegra and Mary for `script_pubkey`

**Spec says:** each is a CBOR `bytes`, which RFC 8949 lets a writer spell as a definite string or as indefinite-length chunks. The CDDL says nothing about hashing; the formal specification hashes datums and scripts as values (`hash`, `hashScript`).

**Haskell does:** `decodeNestedCborBytes` (tag 24, then `decodeBytes`; Decoding.hs:238-240) reads an inline datum's payload (`BinaryData`'s `DecCBOR`, Data.hs:219-225) and a reference script's (`decodeCIC`, Babbage/TxOut.hs:778-785), and the Plutus script bytes are `decodeByteArray` (`PlutusBinary`'s `DecCBOR` via `ShortByteString`, DecCBOR.hs:428-431): below version 12 both take a definite string only, from 12 either form. A native script's key hash (`decodeFixedSized`) is definite too at version 9 (the oracle's row). The value is then hashed over the bytes it came from: `hashData` over the datum's encoding (`Data` and `BinaryData` keep their bytes), `hashScript` over `scriptPrefixTag` and a native script's exact encoding or a Plutus script's byte-string content. Two encodings of one datum or native script have two hashes; two heads over one Plutus script's content have one.

**Delta:** an indefinite byte string that the CDDL admits is rejected below 12 (11.2.4 oracle rows `body/datum/inline_indef_outer_bytes`, `wits/plutus_v*/indef_bytes`, `wits/timelock/sig_hash_indef_bytes`, `body/*/script_ref/v1_indef_bytes`), and hashes are over bytes, not values (rows `wits/dup/*`: a non-canonical native script or datum is a second witness at version 12, a non-shortest head over the same Plutus script content is a duplicate).

**Implications:** vibe follows Haskell. `ledger/core/plutus/data.py` (`BinaryData`, `dec_binary_data`), `ledger/eras/allegra/scripts.py` (`Timelock`) and `ledger/eras/alonzo/scripts.py` (`dec_plutus_binary`, `hash_script`) decode through the version-gated byte-string readers of `binary/decoder.py` and hash `original_bytes`, never a re-encoding. The frozen rows are `packages/vibe-cardano/tests/ledger/golden/plutus_data_scripts.oracle.jsonl`.

**Status:** kept (Haskell's behaviour), documented here.

**Discovered during:** M7.1.6 (plutus-data-scripts), the 11.2.4 ledger-oracle table

## Serialization — TPraos header lists may be indefinite at every version, and their length is checked after the fields

**Spec reference:** Shelley to Alonzo CDDL, `header = [header_body, body_signature : kes_signature]` and `header_body = [ ...nine fields, operational_cert, protocol_version ]`, where `operational_cert` and `protocol_version` are groups written inline (`vendor/cardano-ledger/eras/shelley/impl/cddl/data/shelley.cddl:10-53`, `vendor/cardano-ledger/eras/alonzo/impl/cddl/data/alonzo.cddl:16-61`).

**Era:** Shelley, Allegra, Mary, Alonzo (TPraos headers, decoder versions 2 to 6)

**Spec says:** an array may be definite or indefinite; the header body has 15 items once the two groups are spread.

**Haskell does:** cardano-protocol 0.2.0.3 decodes `BHBody` and `BHeaderRaw` with `decodeRecordNamed` at every version (`vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/TPraos/BlockHeader.hs:197-245`): an indefinite list is accepted when a break follows the last field, and a definite list's length is matched against `9 + listLen ocert + listLen protver` = 15 only after the fields are read. The two groups are `decCBORGroup`, their fields inline, so an OCert or protocol version written as a nested list is rejected. This is unlike the Praos header below version 12, whose `RecD` records reject an indefinite list before any field (see the entry "Praos header lists must be definite-length below protocol version 12" in the [gap analysis](../gap-analysis.md)).

**Delta:** none on what is accepted: Haskell and the CDDL agree. The delta is where a wrong length fails: a definite body one item short fails on the item after it (the 11.2.4 oracle's row `preview/body_14_fields`: "expected word32" at the offset of the signature), not with a size mismatch, and a body one item long fails with the size mismatch after the fifteenth field (`preview/body_16_fields`). The same answers at versions 2, 3, 4, 5 and 6 (310 rows, `packages/vibe-cardano/tests/protocol/golden/tpraos_header.oracle.jsonl`).

**Implications:** `vibe.cardano.protocol.tpraos.header` uses `decode_record_named` for both records at every version and must not share the Praos `RecD` path; the failure offsets are compared with the oracle's row by row.

**Status:** kept (Haskell's behaviour), documented here.

**Discovered during:** M7.1.5b (tpraos-headers), the 11.2.4 ledger-oracle table

## Serialization — a TPraos header's protocol major version may be above the era's CDDL range

**Spec reference:** `major_protocol_version = 0 .. 3` in the Shelley CDDL (`vendor/cardano-ledger/eras/shelley/impl/cddl/data/shelley.cddl:53-55`) and `0 .. 7` in the Alonzo CDDL (`vendor/cardano-ledger/eras/alonzo/impl/cddl/data/alonzo.cddl:59-61`)

**Era:** Shelley to Alonzo (TPraos headers)

**Spec says:** the header's major protocol version is in the era's range.

**Haskell does:** the major is a `Version` decoded by `decodeVersion = decodeWord32 >>= mkVersion32` (`vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:452-454`), which accepts `[0, 13]` whatever the era. The 11.2.4 oracle accepts 13 and rejects 14 at every version 2 to 6 (rows `preview/protver_major_13`, `preview/protver_major_14`). Real Alonzo-era preview headers carry 6 and 7 (chunk 00000 of the fixture ImmutableDB has both), inside the Alonzo range; the decoder would accept them in a Shelley header too.

**Delta:** the decoder accepts versions the era's CDDL excludes. Whether a header's version is acceptable is decided later, by the envelope check against `MaxMajorProtVer` (module m7.3.8).

**Implications:** the TPraos header decoder uses `decode_version`, not the CDDL range, and takes the decoder version from the era (`eraProtVerLow`), never from the version in the header.

**Status:** kept (Haskell's behaviour), documented here.

**Discovered during:** M7.1.5b (tpraos-headers), the 11.2.4 ledger-oracle table

## Serialization — block-body transactions are kept as their parts' original bytes until the era's transaction decoders register

**Spec reference:** Haskell: cardano-ledger `Cardano.Ledger.Shelley.BlockBody.Internal` (`ShelleyBlockBody`, its `DecCBOR (Annotator ...)`, `vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/BlockBody/Internal.hs:254-291`) and `Cardano.Ledger.Alonzo.BlockBody.Internal` (`AlonzoBlockBody`, `vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:212-255`); the per-era `Block` codecs (`decodeRecordNamed "Block" (const 4|5)`).

**Era:** Shelley to Conway

**Spec says:** the CDDL `block` rule lists the segments as `[* transaction_body]`, `[* transaction_witness_set]`, `{* transaction_index => auxiliary_data}` and, from Alonzo, `invalid_transactions = [* transaction_index]`.

**Haskell does:** decodes every element with the era's typed decoder (`TxBody`, `TxWits`, `TxAuxData`) inside a `withSlice` per segment, keeps each element's original bytes in its `MemoBytes`, and hashes the segments' slices.

**Delta:** `vibe.cardano.ledger.eras.{shelley,alonzo}.block_body` decode the segments, the aux-data and IsValid index checks and the body/witness count with Haskell's acceptance, order, offsets and texts (202 frozen 11.2.4 oracle rows), but each transaction part is only checked to be one well-formed CBOR item and kept as its slice (`SegWitTx`, `AlonzoSegWitTx`). The strict codec registration (`vibe.cardano.ledger.eras.block.register_block_decoders`) passes each part to the era's `TxPartDecoders`. Shelley to Babbage are registered (m7.1.15a): each part goes through the era's own decoder at its `eraProtVerLow` (`vibe.cardano.ledger.eras.shelley.tx.era_tx_part_decoders`), and the 432 Alonzo blocks of the preview fixture decode that way with the oracle's TxIds. Until the Conway decoders (m7.1.12b) are registered, the first Conway part raises `NotImplementedError` naming that module, so the strict codec never accepts a transaction Haskell would reject. A body with no transactions decodes in full. The parts are still kept as their slices; the typed values are checked and dropped.

**Implications:** the body hash and size, which storage (M7.2.2, M7.2.7) and `blockMatchesHeader` (M7.3.8c) need, are exact today for every Shelley-based era: they are computed from the original segment bytes and equal the header's on all 892 Haskell-adopted fixture blocks. The typed transactions come from m7.1.15a (Shelley to Babbage) and m7.1.12b (Conway). Nothing calls these decoders on a live path.

**Conway (closed by m7.1.12b, commit 96eebfed, VNODE-719):** `register_block_decoders` installs Conway's `TX_PARTS` (`vibe.cardano.ledger.eras.conway.block_body`): `decode_conway_tx_body`, `decode_conway_tx_wits` and `decode_conway_tx_aux_data` at `eraProtVerLow` 9, the decoders the whole transaction runs on its parts. The Alonzo-family body keeps each part's decoded value next to its bytes (`abb_tx_values`), so `conway_block_txs` gives the typed `ConwayTx` list (`abbTxs`, built by `alonzoSegwitTx`, I:294-309). Evidence (`conway_block.oracle.jsonl`, image 11.2.4-e4): all 460 Conway blocks of the preview chunks 30380-30382 decode, with Haskell's header hash and its TxId for all 418 transactions; the `Block_Conway` goldens (disk, N2N, N2C) decode and their three strict xfails are gone; 80 tx-part mutations inside three real blocks (63- and 65-byte signatures, a `WitVKey` with a trailing item, duplicate and unknown keys, body key 6, empty certificates, a missing or non-minimal fee, an indefinite body, empty or repeated vkey witnesses, aux-data forms) give Haskell's block verdict, 20 accepted and 60 refused. Failure offsets and texts inside a part are the fork's (the "Conway transaction decode failures" entry; text only).

**The part checks inside a block (M7.1.10c, VNODE-715; LTX-3's block-body half):** the group `part-mutation` of `conway_block.oracle.jsonl` (148 rows, image 11.2.4-e4, `python -m vibe.tools.oracle.conway_block_vectors`) places M7.1.10b's mutation classes inside the same four real transactions (37 classes each): a native script with a `RequireMOf` count at and past `Int`, a bignum count, a slot at `Word64` max, a negative start or a bignum expiry, and 2000 or 15,000 deep, at witness key 1, in the auxiliary data (the Alonzo map's key 1, or the Allegra pair for a transaction without) and in the reference script of an added output; a `WitVKey` key or signature and each `BootstrapWitness` field as indefinite-length bytes (and a well-formed bootstrap witness); the auxiliary data under tags 259, 258, 260 and 55799; tag 55799 around the witness set. Haskell's block decoder accepts 56 and refuses 92. `test_conway_block.py::test_part_check_verdict_is_haskells` gives Haskell's verdict on 124 of them through `decode_disk_block_strict`, with its header hash on the accepted ones; the 24 deep-script rows are strict xfails on the fork (vibe refuses, Haskell accepts; VNODE-686, as the transaction-level rows of the witness-set entry). Two mutants are caught: the witness-set and auxiliary-data part decoders without vibe's second decode accept the 8 classes of out-of-range scripts at witness key 1 and in the auxiliary data, which Haskell refuses (at the fork pin before M7.1.4e they also accepted the chunked `WitVKey` and `BootstrapWitness` fields and tag 55799 around the auxiliary data or the witness set, 17 classes; the repinned fork refuses those 9 itself, so there vibe's checks are a second layer), and the body's part decoder without `check_native_script_ref` accepts the 4 refused reference-script classes.

**The slice rule (M7.1.12c):** "one well-formed CBOR item" is RFC 8949 well-formedness (`Decoder.skip_well_formed`), not cborg `decodeTerm`. The raw slicer (`block_body.raw_item`, `null_or_raw_item`, `RAW_TX_PARTS`, so `SegWitTx.from_tx_bytes`, `AlonzoSegWitTx.from_tx_bytes`, the default `decode_block`, `consensus.ledger.extended._get_header` of a raw `CardanoBlock` and the forge's `_extract_tx`) used `decodeTerm`'s rules until then. Haskell has no such check: each part is a `withSlice` over the era's typed decoder (Shelley I:258-265, Alonzo I:222-232), the witness set's Plutus `Data` is read by plutus-core `decodeData`, whose `decodeBoundedBigInteger` takes a bignum over an indefinite byte string (plutus 261766ad `PlutusCore/Data.hs:232-246`), and `extractTx` reads no CBOR (`Shelley/Ledger/Forge.hs:78-79`). plutus-core's `encodeInteger` writes every integer above 64 bytes that way (`c2 5f 58 40 ... ff`), and `decodeTerm` refuses it ("expected integer"). Evidence (`tests/ledger/eras/test_chunked_bignum_slices.py`): the public preview Babbage block at slot 7995211 (header hash `89340fd7...a416`, chunk 01850), whose second transaction's redeemer carries `c2 5f 58 40`, now slices with the header's body hash and size, its header hash and Haskell's TxIds; a crafted Conway transaction with a chunked bignum in a datum and in a redeemer (`c2 5f 41 05 ff`, and 66 bytes) is accepted by the pinned 11.2.4 oracle and by the raw and the Conway `TX_PARTS` paths alike. A cut item still fails with `end of input` at the cut, and the 202 frozen block-body rows are unchanged. Content is judged only by the era decoders, as in Haskell.

**Status:** closed for Shelley to Babbage (m7.1.15a, VNODE-721) and for Conway (m7.1.12b, VNODE-719).

**Discovered during:** M7.1.12a (block-body-segments)

## Serialization — an IsValid list that is in range but unsorted or repeated decodes, and Haskell throws only when it builds the transactions

**Spec reference:** Haskell: `alignedValidFlags` (`vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:277-291`) and the decoder's range check (I:233-238); containers `Data.Sequence.replicate`.

**Era:** Alonzo to Conway

**Spec says:** `invalid_transactions = [* transaction_index]`, with no order or uniqueness rule.

**Haskell does:** the decoder checks only that every index is in `0 .. n - 1`. The validity flags are built lazily by `alignedValidFlags`, which replicates `x - prev - 1` valid flags before each index; for an index list that is not strictly ascending that count is negative and `Seq.replicate` calls `error "replicate takes a nonnegative integer argument"`. The 11.2.4 oracle shows it: rows `*/is_valid_duplicate` (`[0, 0]`) and `*/is_valid_unsorted` (`[1, 0]`) come back as that exception, not as a decoder failure (`packages/vibe-cardano/tests/ledger/eras/golden/block_body.oracle.jsonl`).

**Delta:** none in behaviour: `decode_alonzo_block_body` accepts the block and keeps the indices; `AlonzoBlockBody.txs()` (the transactions with their flags) raises `AlignedValidFlagsError` where Haskell's `error` is thrown. The body hash and size do not depend on it. Haskell's consensus block is strict all the way down (`ShelleyBlock`'s fields, `vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:158-161`; `SL.Block`'s, `vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Block.hs:51-54`; `abbTxs`, I:80), so a block value with such a body never exists and no check on it (`getHeader`, `blockMatchesHeader`, `verifyBlockIntegrity`) answers. The 11.2.4 oracle's `disk-block` decode (`decodeDisk`, as the ChainDB decodes) throws the same exception for these rows. M7.3.8c's `mk_shelley_block` therefore builds the flags too and raises `AlignedValidFlagsError`, instead of letting `block_matches_header` and `verify_block_integrity` return a verdict Haskell never gives.

**Implications:** wherever Haskell would force such a block (opening the ImmutableDB or VolatileDB with block validation, M7.2.2 and M7.2.7; applying it in BBODY, M7.4.22; the receive path, M7.7.9), vibe must reproduce what that exception does to the Haskell node at that point, not invent a validation failure. That is for those modules to measure against the oracle or the devnet.

**Status:** kept (Haskell's behaviour), documented here; the downstream effect is owned by M7.2.2, M7.2.7, M7.4.22 and M7.7.9. M7.4.22: BBODY builds the block's transactions (`tx_seq_block_body`) before its first check, so such a body raises `AlignedValidFlagsError` and BBODY reports no failure; by the strictness above a Haskell block value with that body never reaches BBODY.

**Discovered during:** M7.1.12a (block-body-segments), the 11.2.4 ledger-oracle table

---

## Serialization — cardano-ledger-binary failure messages are worded differently from Haskell's (closed)

**Spec reference:** none (failure text is not specified). Haskell: cardano-binary `Cardano.Binary.FromCBOR` (`DecoderError`, its `Buildable` instance at FromCBOR.hs:131-183, `cborError` at FromCBOR.hs:639-640), which most cardano-ledger-binary 1.10.1.0 checks fail through; the checks that `fail` with their own text: cardano-binary `Cardano.Binary.FixedSizeCodec.guardFixedSized` (FixedSizeCodec.hs:31-49, behind cardano-ledger-binary's `decodeFixedSized`, which decodes keys, signatures and hashes) and cardano-ledger-binary `decodeSparseKeyed` (Decoder.hs:1236-1250).

**Era:** all

**Spec says:** nothing. RFC 8949 and the CDDL say which bytes are valid, not how a decoder reports invalid ones.

**Haskell does:** most cardano-ledger-binary checks that fail (a negative `Natural`, a zero denominator, a record or sum of the wrong size, an unknown `Either` tag, an unsorted set or map at version 1, bytes left inside nested CBOR) call `cborError`, which renders the `DecoderError` with `Buildable` and fails cborg with that text; a few `fail` with their own text: a fixed-size byte string of the wrong length (`<type>: wrong length, expected N bytes but got M`, the type being, for example, a verification key or signature) and a missing sparse field. The 11.2.4 ledger oracle (`decode_primitive`) answers, for example, `DeserialiseFailure 1 "An error occured while decoding Natural.\nError: got a negative number"`, `DeserialiseFailure 3 "Size mismatch when decoding Record R.\nExpected 3, but found 2."`, `DeserialiseFailure 6 "Canonicity violation while decoding Set"` and `DeserialiseFailure 2 "Fixed2: wrong length, expected 2 bytes but got 1"`. The leftover message keeps Haskell's literal `./n` (FromCBOR.hs:161).

**Delta:** closed by m7.1.1b (branch `m7.1.1b-decoder-error-texts`, wave X). Before it, vibe's `vibe.cardano.binary` decoders gave the same verdict and offset on every row of the frozen oracle table but worded their own failures differently (`Natural: got a negative number`, `Record R: expected size 3, got 2`, `Set`): of the 141 `DeserialiseFailure` rows from decoders other than the cborg primitives, 81 (23 cases, 11 decoders) had another text (measured 2026-12-24). m7.1.1b ports the texts:

- `build_decoder_error` in `binary/decoding.py` is the `Buildable DecoderError` instance, every constructor (the `./n` typo and `occured` kept), and `str()` of every `DecoderError` is that text. A typed error raised inside a decoder reaches the `DeserialiseFailure` of `decode_full` with it, as `cborError = fail . formatToString build` does. `show_decoder_error` is the derived `Show` that the oracles print.
- `decode_fixed_sized(size, type_name)` fails with the type's `rawDecodeFixedSized` text (`fixed_size_failure`): a hash's `packedBytesSizeGuard` text (`Number of bytes mismatch. Expected N number of bytes, but got M`, cardano-crypto-class PackedBytes/Internal.hs:391-405) by default, or `guardFixedSized`'s for the named type. The Ed25519 key and signature (`PinnedSizedBytes 32`/`64`), the Praos VRF key and proof (`VerKey`, `Proof`) and the Sum6 KES signature are named at their decode sites.
- `decode_sparse_keyed` shows its type name bare and the missing field names as string literals (`show (TypeNameString n) = n`, cardano-base Typeable.hs:20-23).
- `decode_nested_cbor` fails the outer decoder at its offset with the inner error's text and takes the inner `decodeFull'`'s label (`label (Proxy @a)`).
- the cborg indefinite-start primitives say `expected list start`, `expected map start`, `expected bytes start` and `expected string start` (cborg-0.2.10.0 `Codec.CBOR.Read`, Read.hs:1172-1190).

`test_decoder_oracle.py::test_failure_offset_and_message_match_oracle` now compares the whole text on all 466 `DeserialiseFailure` rows of `primitive_decoders.oracle.jsonl`, and `test_leftover_bytes_match_oracle` the bytes of the 14 `Leftover` rows. The Praos header oracle rows (85 refused) and the TPraos ones (185 refused; 5 text-only, the next entry's, which is not this layer's) now compare Haskell's whole `Show DecoderError` too.

**Implications:** none left for this layer. Texts that other decoders write themselves stay with their owners (the S1/S3/S5 held rows in the [M7 milestones](../../development/milestones.md#s1s3s5)).

**Status:** closed (m7.1.1b, VNODE-465).

**Discovered during:** M7 docs bookkeeping, the review of m7.1.1's verification evidence (2026-12-24)

---

## Serialization — a VRF output in indefinite-length chunks: vibe says `expected bytes`, Haskell `expected string`

**Spec reference:** none (failure text is not specified). Haskell: `DecCBOR (OutputVRF v)` (`vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/DecCBOR.hs:627-637`) reads its bytes as a `ByteArray` (`decCBOR` = `decodeByteArray`, Decoder.hs:1379-1384), whose cborg primitive fails with `expected string`.

**Era:** Shelley to Alonzo headers (TPraos, versions 2 to 6); Praos headers below version 12 alike.

**Spec says:** nothing.

**Haskell does:** refuses a VRF output given as indefinite-length chunks below version 12 with `DeserialiseFailure <offset> "expected string"` (TPraos oracle row `preview/eta_output_chunked`, versions 2 to 6).

**Delta:** vibe's `CertifiedVRF.decode` (`crypto/vrf.py`) reads the output with `decode_bytes`, so it refuses at the same offset with `expected bytes`. The verdicts agree (`decode_byte_array` and `decode_bytes` take the same forms at every version).

**Implications:** text only; header decode failures reach traces only.

**Status:** held (`TEXT_ONLY` in `tpraos/test_header_oracle.py`; the S1/S3/S5 held rows of the [M7 milestones](../../development/milestones.md#s1s3s5), owner M7.1.5).

**Discovered during:** m7.1.1b decoder-error texts (VNODE-465), comparing the whole header oracle texts (2026-12-26)

---

## Serialization — Byron block decoders need the epoch size, which the HFC codec registry takes once per process

**Spec reference:** byron.cddl (`block`, `mainblock`, `ebblock`) gives the shapes only. Haskell: ouroboros-consensus-cardano `Ouroboros.Consensus.Byron.Ledger.Config` (`CodecConfig ByronBlock = ByronCodecConfig { getByronEpochSlots }`, Config.hs:72-81), `Ouroboros.Consensus.Byron.Ledger.Serialisation` (`decodeByronRegularBlock`/`decodeByronBoundaryBlock epochSlots`, Serialisation.hs:209-242), `Ouroboros.Consensus.Cardano.Node` (`decodeDiskHfcBlock`, Node.hs:181-207).

**Era:** byron

**Spec says:** nothing about the slot of a block; a main block carries `[epoch, slot in epoch]` and an EBB only its epoch.

**Haskell does:** every Byron block and header decoder takes the epoch size from the `CodecConfig` passed to each call (`CardanoCodecConfig` holds Byron's), and turns the encoded `EpochAndSlotCount` into a flat `SlotNumber` (`toSlotNumber`) and an EBB's epoch into its slot (`boundaryBlockSlot`) as it decodes.

**Delta:** `vibe.cardano.consensus.byron.serialisation` takes a `ByronCodecConfig(epoch_slots)` on every decoder, as Haskell does, but the HFC's strict codecs (`vibe.cardano.serialization.cardano_block`) dispatch through a process-wide registry with no codec config, so `register_byron_codecs(cfg)` installs the Byron decoders bound to one epoch size, once. The storage adapter (`storage/cardano_disk.py`) does the same with `register_byron_codec_config(cfg)`; a caller may still pass `byron_epoch_slots` (the ImmutableDB and VolatileDB codecs take it as their codec config, Haskell's `immCodecConfig`/`volCodecConfig`), and with neither the adapter raises `ByronBlockNotSupported`. Since m7.2.13b, `node/run.py` `run_node` makes both registrations once at boot with `kEpochSlots` of the node's Byron genesis (`mkByronCodecConfig`'s `configEpochSlots`), before the ChainDB opens, so every node path decodes Byron blocks with it. It is in `run_node`, not the storage opener, because Haskell's `CodecConfig` is built once from `protocolInfo` and shared by the ChainDB and the network codecs, and the storage opener does not see the genesis.

**Implications:** a process that served two networks with different Byron epoch sizes would need two registries; the node serves one. The golden adapter and tests register the goldens' epoch size (100, `dummyK = 10`) or reset the registries with `monkeypatch`. A node configuration built without genesis files (`NodeConfig(cardano_protocol_params=None)`, tests only) registers nothing and keeps refusing Byron blocks. Evidence: after `run_node` with the preprod genesis (`kEpochSlots` 21,600), all 46 preprod Byron blocks decode through the adapter and the strict HFC codec, with no epoch size passed, to the block number, slot and hash db-analyser 11.2.4 shows (`packages/vibe-cardano/tests/node/test_byron_codec_boot.py`).

**Status:** kept (the process-wide registration), documented here; the node call site landed in m7.2.13b (VNODE-690).

**Discovered during:** M7.2.13a (byron-block-decode)

---

## Serialization — Byron's header offset is 3 even when the block's list head is not one byte

**Spec reference:** none (the ImmutableDB's secondary index is not specified). Haskell: `byronBinaryBlockInfo` (ouroboros-consensus-cardano `Byron/Ledger/Serialisation.hs:280-291`), `getHfcBinaryBlockInfo` (`Cardano/Node.hs:224-248`, no shift for Byron).

**Era:** byron

**Spec says:** nothing.

**Haskell does:** `headerOffset = 1 + 1 + 1` (the envelope's list head, the tag, the block's list head), computed, not measured, and `headerSize` is the length of the header's annotation. Byron writes the block's annotation, the bytes it read, so a block received with a non-shortest list head (`0x98 0x03`, which `enforceSize` accepts at `byronProtVer`; the 11.2.4 oracle accepts `disk/Byron_*/era_list_len_nonshortest`) keeps that head when stored, and its header starts at byte 4, not 3.

**Delta:** none: vibe's `byron_binary_block_info` and the storage adapter give 3 and the annotation's length, as Haskell does.

**Implications:** for such a block the ImmutableDB's header slice is off by one byte in Haskell and in vibe alike; a Haskell-written chain never has one (every Byron block on mainnet was written by a canonical encoder). The secondary index must keep Haskell's value to stay byte-compatible.

**Status:** matches Haskell; documented here.

**Discovered during:** M7.2.13a (byron-block-decode)

---

## Serialization — Byron failure texts from cardano-crypto and cborg are partly verified

**Spec reference:** none. Haskell: cardano-ledger `Cardano.Crypto.Signing.VerificationKey`/`Signature` (`fromCBORXPub`, `CC.xpub`, `CC.xsignature` from cardano-crypto's `Cardano.Crypto.Wallet`, not vendored), cborg `Codec.CBOR.Read` (`decodeWord8Canonical`, `decodeWord32Canonical`, `decodeBytesCanonical`, not vendored), cardano-ledger `Cardano.Chain.Common.CBOR.decodeCrcProtected` (the `typeOf (Proxy :: Proxy a)` label, CBOR.hs:120-140).

**Era:** byron

**Spec says:** nothing.

**Haskell does:** a verification key or signature that is not 64 bytes fails with cardano-crypto's error text; a non-canonical `Word8`/`Word32`/byte string where Byron asks for the canonical form fails with cborg's text; a nested-CBOR failure inside `decodeCrcProtected` is labelled with GHC's `typeOf` rendering of the payload type. Measured on the 11.2.4 node (db-analyser `--verbose` on corrupted preprod Byron chunks, m7.2.13b): a key of the wrong length fails with `error: xprv needs to be 64 bytes: got 65 bytes` (cardano-crypto's `xpub` says `xprv`), a signature with `error: xsignature needs to be 64 bytes: got 65 bytes`.

**Delta:** vibe gives the same verdict (the length and canonicity checks are ported). Since m7.2.13b the key and signature texts are the measured ones (they were `error: xpub need to be 64 bytes: got N bytes` and `error: xsignature need to be 64 bytes`, written from memory); the 12 corpus cases that reach those checks give Haskell's text and offset (`test_byron_chunks.py::test_key_and_signature_failure_texts_are_haskells`). The canonical-primitive messages and the `decodeCrcProtected` label (`decodeCrcProtected: Proxy * (AbstractHash Blake2b_224 Address',Attributes AddrAttributes,AddrType)`) are still unverified: no corrupted preprod block reached them.

**Implications:** no verdict or offset depends on it; the text matters only where a Byron decoder error is shown or compared. The remaining texts need an oracle case each (a non-canonical address type, a nested-CBOR failure inside an address) before Byron decoding is marked Haskell-verified. The other Byron decoder texts (`Size mismatch when decoding Block.\nExpected 3, but found 4.` and the like) are the `Buildable DecoderError` rendering of the gap "cardano-ledger-binary failure messages are worded differently from Haskell's" above, and the storage path frames a block as one CBOR item before decoding it, so a bumped length head fails there with the framing walker's text (gap "ImmutableDB block codec is a temporary adapter", docs/specs/gaps/storage.md).

**Status:** partly closed by m7.2.13b (key and signature texts); the canonical-primitive and `decodeCrcProtected` texts stay open, owned by m7.2.13 (VNODE-590) in a follow-up.

**Discovered during:** M7.2.13a (byron-block-decode)

---

## Serialization — the text-envelope bridge's decoder version is inferred, not read

**Spec reference:** none (cardano-api file formats). Haskell: cardano-ledger-binary `decodeBytes` (`vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:358-363`: definite only below version 12, `decodeBytesDefOrIndef` from 12) and `decodeFixedSized` (Decoder.hs:365-366), which the `OCert` fields use (`decodeOCertFields`, `vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/TPraos/OCert.hs:122-127`). The bridge that runs this ledger-binary `DecCBOR` as a plain cardano-binary decoder for a `NodeOperationalCertificate` text envelope is in cardano-api, which is not vendored.

**Era:** none (node credential files)

**Spec says:** nothing. The `cborHex` payload is CBOR, and RFC 8949 lets a writer spell a byte string as indefinite-length chunks.

**Haskell does:** cardano-cli 11.2.4 (`cardano-cli 11.7.0.0`) rejects an opcert whose OCert KES verification key or cold-key signature is a chunked byte string, with `DecoderErrorDeserialiseFailure "OperationalCertificate" (DeserialiseFailure <offset of the string's head> "expected bytes")`, the same as for the cold verification key outside the OCert and for a chunked key file (fixture `packages/vibe-cardano/tests/crypto/fixtures/cardano-cli/opcert-indefinite-bytes.verdicts.json`, recorded from the pinned oracle toolbox image). That is `decodeBytes` below version 12. No other version gate in cardano-ledger-binary is reached by these decoders (`decodeWord64` at Decoder.hs:1680-1681, `decodeWord` at :1660-1661, `decodeListLenOf` at :1491-1492 and `decodeRecordNamed` at :644-698 are not gated), so the files show only that the bridge's version is below 12, not which version it is.

**Delta:** vibe decodes every text-envelope payload at `_DECODE_VERSION` = 2 (Shelley's `eraProtVerLow`). The version cardano-api passes is not visible to us; any version from 0 to 11 gives the same verdict on every input these decoders read.

**Implications:** no verdict differs today: vibe gives cardano-cli's verdict, constructor, label, offset and message on all seven recorded cases (`test_text_envelope.py::test_opcert_indefinite_byte_strings_match_cardano_cli`), and the `oracle` test `test_opcert_indefinite_verdicts_rerun_on_cardano_cli` re-runs them against the pinned image. If a later cardano-api passes version 12 or more, chunked byte strings in an opcert become valid, and that test fails when the toolbox moves to that release.

**Status:** kept (Haskell's behaviour as observed), documented here.

**Discovered during:** VNODE-628 (m7.1.2 follow-up), the cardano-cli 11.2.4 opcert verdicts (2026-12-24)

---

## Serialization — the pycardano fork accepts indefinite-length byte strings in hash and bytes fields

**Spec reference:** RFC 8949 §3.2.3 (indefinite-length byte strings); Conway CDDL `hash28 = bytes .size 28` and `hash32 = bytes .size 32` (`vendor/cardano-ledger/eras/conway/impl/cddl/data/conway.cddl:191, 80`). Haskell: `decodeBytes`, `decodeBytesDefinite` and `decodeFixedSized` in cardano-ledger-binary (`vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:353-366`), and cborg's `decodeBytes`.

**Era:** Shelley to Conway (every transaction decoded below protocol version 12)

**Spec says:** a CDDL `bytes` may be written as a definite string or as indefinite-length chunks.

**Haskell does:** below version 12, `decodeBytes` is `decodeBytesDefinite`, which is cborg's definite-only `decodeBytes`. So every hash, key hash and fixed-size field (`decodeFixedSized` reads through `decodeBytes`) refuses an indefinite-length string with `expected bytes`. `decodeBytesDefOrIndef` is used only from `natVersion @12`.

**Delta:** the pycardano fork, which decodes transactions for vibe (`vibe.cardano.core_types`), refused indefinite-length address bytes from fork PR #15 (3076dc27) and accepted them in the other byte fields until fork PR #19 (M7.1.4d), which reads every bytes field definite below version 12 (`_strict.DEFINITE_BYTES_UNTIL`), and also refuses indefinite text strings and tag 55799 under `from_cbor`. vibe runs it since the M7.1.4e repin onto fork main (049db84).

**Implications:** none left on the measured rows. Before the repin this was a validity disagreement (vibe would accept a transaction, and a block that carries it, that the Haskell node refuses). After it, 28 strict xfails XPASSed and were deleted (indefinite-length asset names in outputs and the pre-Conway eras, tag 24 over indefinite bytes in inline datums and reference scripts, indefinite Plutus script and datum bytes, tag 55799 around the inputs and the fee), the fork's 1571 Conway and 1207 pre-Conway frozen verdicts all agree through vibe's decoders, and with vibe's own checks switched off the indefinite vkey, bootstrap chain code and reference-script bytes are still refused (`test_the_fork_now_refuses_indefinite_bytes_too`). vibe's own definite-bytes checks in those walkers are a second layer now (held cleanup row, milestones.md S1/S3/S5). Version 12 and later, where Haskell accepts either form, stay the upgrade track's.

**Status:** fixed in vibe by the M7.1.4e repin onto fork main (pycardano PR #19, 2026-12-26). Fork PRs #20 and #21 are in vibe too since the repin onto fork main 796d8a8 (2026-12-26); the rest of VNODE-686 (the cbor2 tag-30 fix and its release) is open.

**Discovered during:** M7.1.4b review (pycardano fork PR #15), sweeping 7,186 crafted transactions through the 11.2.4 ledger oracle.

---

## Serialization — the cbor2 fork decodes a tag-30 rational with a null denominator

**Spec reference:** RFC 8949 tag 30 (rational number, IANA CBOR tag registry); Conway CDDL `unit_interval = #6.30([uint, uint])` and `nonnegative_interval = #6.30([uint, positive_int])` (`conway.cddl:472, 696`). Haskell: `decodeRational` and `decodeRationalWithoutTag` in cardano-ledger-binary (`Decoder.hs:464-526` at the pin).

**Era:** Conway (tag 30 is accepted from protocol version 9)

**Spec says:** both elements of a tag-30 rational are integers.

**Haskell does:** from version 9, `decodeRational` is `allowTag 30 >> decodeRationalWithoutTag`. That decodes the list's elements with `decodeInteger` and refuses a zero denominator. `30([n, null])` fails in cborg with `expected integer`.

**Delta:** the cbor2 fork's Rust decoder turns `30([n, null])` into `Fraction(n, None)`, which reads as `n`, so the value is accepted. It was the only verdict disagreement left in about 20,000 fuzzed transactions sent to the oracle during the M7.1.4c review, apart from the genesis delegation and MIR rows below.

**Implications:** this was a validity disagreement wherever a rational is decoded through the fork: pool margins, voting thresholds and protocol-parameter ratios. Fork PR #19 refuses the malformed rationals in pycardano's own rational decoder (the fork's stage-7 rows: `[1, null]`, `[null, 2]`, floats, wrong lengths, zero denominators and bad bignums in a pool margin, a pledge influence and a committee quorum, all agreeing with the oracle through vibe since the M7.1.4e repin). The cbor2 fork's own fix (Rust and Python paths) is still owed, and then all three forks are bumped together, because they share the cbor2 release index.

**Status:** the verdict is Haskell's in vibe since the M7.1.4e repin onto fork main (pycardano PR #19, 2026-12-26); the cbor2 fix and its repin stay with VNODE-686 (M7.1.4d), In Progress.

**Discovered during:** M7.1.4c review (pycardano fork PR #16), fuzzing against the 11.2.4 ledger oracle.

---

## Serialization — tag-30 rationals on the cbor2 fork's 6.3.0.post1 release (M7.1.4d)

**Spec reference:** RFC 8949 tag 30 (rational number, IANA CBOR tag registry); Conway CDDL `unit_interval = #6.30([uint, uint])` and `nonnegative_interval = #6.30([uint, positive_int])` (`vendor/cardano-ledger/eras/conway/impl/cddl/data/conway.cddl`). Haskell: `decodeRationalWithTag` and `decodeRationalWithoutTag` (`vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:464-525`), cborg's `decodeInteger`, and `BoundedRatio`'s bounds (`vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:394-428`).

**Era:** Conway (the six places measured); every era for cbor2 itself

**Spec says:** a tag-30 rational is an array of two integers, the second non-zero. The registration also allows a bignum element in any tag-head form and says nothing about indefinite arrays.

**Haskell does:** `assertTag 30`, then `decodeListLenOrIndef` (a definite or indefinite array), both elements through cborg's `decodeInteger` (an integer head, or a bignum whose tag head is the single byte `0xc2`/`0xc3` around a definite byte string; anything else is "expected integer"), exactly two elements ("Size mismatch when decoding Rational"), a denominator other than zero ("Denominator cannot be zero"), then the `BoundedRatio` bounds.

**Delta:** none in vibe's Conway verdict. `conway_rationals.oracle.jsonl` (`python -m vibe.tools.oracle.rational_vectors`, image 11.2.4-e4) puts 46 rational forms (the card's `30([n, null])`, `30([null, d])`, `30([n, 0])`, float elements and lengths 0, 1 and 3, and the forms around them: indefinite arrays, every bignum head, a missing, longer or different tag, other element types, the bounds) and a fixed-seed sweep of 1200 rationals (`SEED = 74686`) into a whole Conway transaction, in a pool margin, a committee threshold, the first pool and DRep voting thresholds, and the `ParameterChange` ratios rho and a0. Haskell accepts 174 of the 1476 rows. `decode_conway_tx` gives Haskell's verdict and error class (`DecoderErrorDeserialiseFailure`) on every row and Haskell's TxId on every accepted one (`test_conway_rationals.py`). It did so on main's pins too, because vibe's own certificate, proposal and `PParamsUpdate` decoders (m7.1.9) read the rationals with `decodeRationalWithTag`'s rules. What the release changes is each fork on its own:

- cbor2 6.3.0.post1 (theeldermillenial/cbor2#4 and #7) reads tag 30 as `decodeRationalWithoutTag` does: on the 1102 rows whose rational starts with the one-byte tag-30 head, `cbor2.loads` gives Haskell's verdict and its text after `error decoding rational: ` on every row. 6.1.5.post5 disagreed in verdict on 178 of them (`30([1, null])` read as `1`, floats, wrong lengths, longer bignum heads).
- The pycardano fork kept its own tag-30 decoder in its `semantic_decoders` (`_strict.decode_rational`, fork PR #19), which sees the elements after cbor2 has resolved their tags. Since fork PR #19 it refuses null, float and wrong-length elements and zero denominators. On main's pins (fork PR #16, cbor2 6.1.5.post5) `Tx.from_cbor` alone accepted 128 of the rows Haskell refuses; at fork `main` through PR #23 it accepted 26, all of them a bignum element with a longer tag head (`d8 02`, `d9 00 02`, `da 00 00 00 02`). Fork PR #25 (M7.1.4d) leaves tag 30 to cbor2 when cbor2 reads rationals itself (6.3.0.post1) and maps cbor2's `error decoding rational:` texts to Haskell's. At vibe's pin (fork `main` at the #25 merge, `4781d47a`) `Tx.from_cbor` alone gives Haskell's verdict on all 1476 rows (`test_the_pycardano_fork_alone_gives_haskells_verdict`). With stock cbor2 the fork still falls back to `_strict.decode_rational` (held off, stock cbor2 only: milestones S1).

**Implications:** no verdict change for Conway transactions. Until fork PR #25 the fork-only gap mattered where vibe takes the fork's rationals without a second decode: pre-Conway pool margins (Haskell refuses a longer bignum head in a Babbage pool margin at version 7 too) and the pre-Conway update proposals, which `check_update_integers` (fork PR #18) re-reads over the original bytes. With tag 30 left to cbor2 its check runs there too; `check_update_integers` can now go (held off: milestones S1/S3/S5, owner the pycardano fork lane).

**Status:** fixed and pinned. The cbor2 half: `6.3.0.post1`, with uplc#23 (`a87125d1`); this closes the "null denominator" entry above. The pycardano half: fork `main` at the #25 merge (`4781d47a`, after #24 at `38b8049c`), VNODE-686 (M7.1.4d). Held off: the fallback with stock cbor2, and a tag 55799 around a rational, where the fork reports the inner error and Haskell says `Expecteg tag 30 but got tag 55799` (text only; milestones S1).

**Discovered during:** M7.1.4d vibe repin (VNODE-686), the oracle differential of `test_conway_rationals.py`.

---

## Serialization — the pycardano fork does not decode genesis delegation or MIR certificates

**Spec reference:** Shelley ledger spec, delegation certificates (`DCert`: `DCertGen`, `DCertMir`); Babbage CDDL `genesis_delegation_cert = (5, genesis_hash, genesis_delegate_hash, vrf_keyhash)` and `move_instantaneous_rewards_cert = (6, move_instantaneous_reward)` (`vendor/cardano-ledger/eras/babbage/impl/cddl/data/babbage.cddl:454-460`). Haskell: `GenesisDelegCert` and `MIRCert` (`vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/TxCert.hs:294, 396`) and the tag 5 and tag 6 branches of `DecCBOR (ShelleyTxCert era)` (:529-537).

**Era:** Shelley to Babbage (protocol versions 2 to 8; Conway refuses both tags)

**Spec says:** tags 5 and 6 are valid certificates before Conway.

**Haskell does:** decodes both certificates, with their fields, before version 9.

**Delta:** none since fork PR #18 (M7.1.4e) and vibe's repin onto fork main (049db84). Before it the fork had no class for either certificate and refused a pre-Conway transaction carrying one. The fork's `certificate.py` now has `GenesisKeyDelegation` (three `decodeHash` fields of 28, 28 and 32 bytes) and `MoveInstantaneousRewardsCert` (`decodeRecordNamed "MIRCert"`, the `MIRPot` word, and `MIRTarget` as a credential map of `DeltaCoin` integers or a `Coin`), and refuses both tags from version 9 with Conway's texts. vibe's era decoders (`ledger/eras/shelley/tx.py`) no longer raise `NotImplementedError` for them.

**Implications:** none left on the measured rows. Through vibe's era decoders, at each era's `eraProtVerLow`: the fork's 222 frozen genesis-delegation and MIR rows (66 and 156, both verdicts, versions 2 to 8) agree with the 11.2.4 oracle, the 5 probe rows "certificate genesis delegation (5)" agree as `tx` and as `gentx`, and cardano-ledger's Shelley to Babbage `tx.cbor` goldens (each with one genesis delegation, three MIR certificates in both target forms and an update) decode, with the 15 `Block_*` consensus goldens and the Alonzo `block.cbor` that carry them. The fixtures hold no real preview or preprod transaction with either certificate (the preview chunks 00000-00001 carry certificates 0, 2 and 3 only; the preprod chunks are Byron). A mutation check decodes the rows at the wrong version and gets wrong verdicts (`test_the_era_version_gates_its_update_and_certificates`).

**Status:** fixed (M7.1.4e repin, 2026-12-26). The ledger rules for these certificates are S4's; the pre-Babbage `TxOut` in ledger state stays with M7.1.15.

**Discovered during:** M7.1.4c (pycardano fork PR #16)

---

## Serialization — the pycardano fork does not decode the `PParamsUpdate` inside a pre-Conway `Update`

**Spec reference:** Shelley ledger spec, the `PPUP` rule and the update proposal field; Babbage CDDL `update = [proposed_protocol_parameter_updates, epoch]` (`babbage.cddl:476-478`). Haskell: `Update` and `ProposedPPUpdates` (`vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/PParams.hs:250-251, 292-293`) and each era's `PParamsUpdate` decoder.

**Era:** Shelley to Babbage (body key 6, protocol versions 2 to 8)

**Spec says:** the field holds a map from genesis key hashes to parameter updates, and an epoch.

**Haskell does:** decodes the whole `Update`, including every `PParamsUpdate` with that era's decoder, and refuses a malformed one.

**Delta:** none since fork PR #18 (M7.1.4e) and vibe's repin onto fork main (049db84). Before it the fork checked only the `RecD Update` shape (from PR #16) and kept the proposed updates undecoded. The fork's `update.py` decodes `ProposedPPUpdates` (`decodeMap`, last entry wins below version 9) and each era's `PParamsUpdate` as `SparseKeyed` over that era's `eraPParams` (Shelley, Allegra and Mary; Alonzo; Babbage), chosen by the decoding version, with `decodeProtVer`'s bound per era. Its `check_update_integers` re-reads the rationals' integers as `decodeInteger` does; it stays until the cbor2 tag-30 fix lands (held row, VNODE-686).

**Implications:** none left on the measured rows: the fork's 481 frozen update-proposal rows (183 accepted, 298 refused) agree with the oracle through vibe's era decoders, and the 5 "body key 6" probe rows agree as `tx` and as `gentx`. Decoding them at the neighbouring era's version gets wrong verdicts (the mutation check above), so the era gate is load-bearing.

**Status:** fixed (M7.1.4e repin, 2026-12-26).

**Discovered during:** M7.1.4c review (pycardano fork PR #16)

---

## Serialization — some pycardano fork decode failures are worded differently from Haskell's (the verdicts agree)

**Spec reference:** none (failure text is not specified). Haskell: the cardano-ledger-binary `DecoderError` texts and cborg's messages, as returned by the 11.2.4 ledger oracle's `decode` op.

**Era:** all

**Spec says:** nothing.

**Haskell does:** names the decoder and the failing token in each refusal. Examples: `expected word` for a bad withdrawal amount, a credential's role (`(Int,(Credential Staking))`) in an unknown-key text, and the next item of the enclosing structure when an array is short.

**Delta:** after fork PRs #15 and #16 these texts still differ, with the same verdict and the same refusal: a bad withdrawal amount reads `Withdrawal amount: expected an unsigned integer...` (the open `<what>:` prefix); credential unknown keys do not name the role; texts nested inside script refs and tag-30 rationals; short arrays; and legacy outputs with an extra item. On the vibe side, `from_cbor_both_addr` and `from_cbor_account_address` read with `Decoder.decode_bytes`, so they say `expected bytes` where Haskell says `expected string`.

**Implications:** no verdict depends on these texts. A decode failure on N2C local tx-submission closes the connection with a codec `DeserialiseFailure` and sends no `MsgRejectTx` (VNODE-545), so these texts reach traces only. They matter if a test compares whole texts, or if a later N2C reply carries one.

**Status:** kept, documented here. Held for later. No card owns it yet; see the S1 "Held for later" table on the [serialization subsystem page](../../development/subsystems/serialization.md#held-for-later-s1).

**Discovered during:** M7.1.4b and M7.1.4c reviews (pycardano fork PRs #15 and #16)

---

## Serialization — the pycardano fork has no MultiAsset size bound and takes PlutusV3 reference scripts in Babbage

**Spec reference:** Mary CDDL `multiasset<a> = {+ policy_id => {+ asset_name => a}}` (`vendor/cardano-ledger/eras/conway/impl/cddl/data/conway.cddl`); Haskell: `decodeMultiAsset` and `isMultiAssetSmallEnough` (`vendor/cardano-ledger/eras/mary/impl/src/Cardano/Ledger/Mary/Value.hs:331-341, 743-745`); Babbage `mkPlutusScript` (`vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/Scripts.hs:65-69`), reached from `decodePlutusScript` (`vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Scripts.hs:728-756`).

**Era:** Mary to Conway (the bound); Babbage (the reference script)

**Spec says:** a multi-asset map has any number of policies and assets. A `script_ref` holds any `script`, which includes `[3, plutus_v3_script]`.

**Haskell does:**

- `decodeMultiAsset` fails with "MultiAsset is too big to compact" when `44 * assets + 28 * policies > 65535`. The compact representation keeps 16-bit offsets. The check runs at every version, after zeros and empty maps are pruned, for output values and for the mint field.
- Babbage's `mkPlutusScript` refuses PlutusV3 with "PlutusV3 isn't supported in the Babbage era". The check runs after the script bytes are decoded.

**Delta:**

- Fork main before PR #20 (049db84, pinned until 2026-12-26) had no size bound. The 11.2.4 oracle accepts 1488 assets under one policy and refuses 1489, at versions 7 and 9, in an output and in the mint. The fork accepts both. A 1489-asset mint is about 6 KB, so it fits in a 16 KiB transaction.
- The fork's `_Script` accepted `[3, bytes]` at version 7.

**Implications:** both are validity disagreements. vibe would accept a transaction that Haskell refuses at decode, and so would forge or accept a block that the Haskell node refuses. Fork branch `m7.1.8-multiasset-compact-bound` (fac103f) adds the bound and the version-7 refusal, with 11 fork tests, and the full fork suite passes. With that branch the 253-row differential agrees on every row. Until the repin, the 9 rows are strict xfails in `tests/conformance/divergences/serialization.toml`.

**Status:** fixed in vibe by the repin onto pycardano fork main 796d8a8 (fork PR #20, 2026-12-26). The strict xfails of `test_tx_out.py` and the pre-Conway probes XPASSed and were deleted.

**Discovered during:** M7.1.8 (value-txout), the 11.2.4 oracle differential over outputs and mint maps.

---

## Serialization — the pycardano fork read a null under an optional map key as an absent field

**Spec reference:** Conway CDDL `transaction_output` / `post_alonzo_transaction_output`, `transaction_body` and `auxiliary_data` (`vendor/cardano-ledger/eras/conway/impl/cddl/data/conway.cddl`): an optional field is an optional key (`? 2 : datum_option`), never `null`. Haskell: `decodeSparse` / `applyField` (`vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Coders.hs:545-592`), the map form of `decodeBabbageTxOut` (`vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs:618-676`), `ConwayTxBodyRaw`'s `DecCBOR` (`vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxBody.hs:182-291`).

**Era:** Babbage and Conway (the outputs); Conway (the body and auxiliary data rows)

**Spec says:** an absent optional field is an absent key.

**Haskell does:** runs the field's own decoder on whatever follows the key. No field decoder of these records accepts `null`. The 11.2.4 oracle refuses output key 2 = null ("expected list len or indef"), output key 3 = null ("expected tag"), body key 7 or 11 = null ("expected bytes"), body key 15 = null ("expected word8"), body key 16 = null ("expected list len or indef"), and Alonzo auxiliary-data keys 2, 3, 4 = null ("expected list len or indef").

**Delta:** the pinned fork's `MapCBORSerializable.from_primitive` handed `None` to an `Optional` field, so all of these decoded. Fork branch `m7.1.8-multiasset-compact-bound` (c277475) refuses a null under a key marked optional on the CBOR decode path; Python construction still reads `None` as absent.

**Implications:** a validity disagreement: vibe would accept a transaction, or a block carrying one, that the Haskell node refuses at decode. The output rows are strict xfails in `tests/conformance/divergences/serialization.toml` (wave I review block of m7.1.8); M7.1.11 holds the body and auxiliary-data rows. They XPASS against fork main plus c277475.

Shelley to Babbage (m7.1.15a) do not depend on the fork here: their era rules refuse a null under any body key (Allegra's `()` mint aside), witness key or tag-259 auxiliary-data key before the fork runs, and the 11.2.4 oracle agrees on all 95 "body key k null" and 45 "witness key k null" probe rows.

**Status:** fixed in vibe by the repin onto pycardano fork main 796d8a8 (fork PR #20, 2026-12-26). The output, body and auxiliary-data rows XPASSed and were deleted.

**Discovered during:** wave I adversarial review of M7.1.8 and M7.1.11 (oracle probes).

---

## Serialization — a TxOut decode failure is reported at the output's start, not where Haskell stopped

**Spec reference:** none (failure offsets are not specified). Haskell: cborg's `DeserialiseFailure offset`, as cardano-ledger-binary wraps it.

**Era:** Shelley to Conway

**Spec says:** nothing.

**Haskell does:** reports the byte offset at which its decoder stopped, inside the output. For example, offset 116 for a zero quantity in an output that starts at 41.

**Delta:** vibe decodes an output with the pycardano fork (design D-I1), and the fork tracks no offsets. `decode_babbage_tx_out` raises `DecoderErrorDeserialiseFailure` at the output's own start offset, with the fork's message. The test checks that every refused oracle row has Haskell's offset inside the output, so the verdict is the output's.

**Implications:** this is text only. The verdict agrees on every row the fork decodes as Haskell does. A decode failure on N2C local tx-submission closes the connection without a `MsgRejectTx`, so the offset reaches traces only.

**Status:** kept and documented here. Held for the pycardano fork lane (VNODE-686 comment): the fork's decoders would have to carry offsets.

**Discovered during:** M7.1.8 (value-txout)

---

## Serialization — a ledger state's CBOR TxOut reads its address leniently at every version

**Spec reference:** none (ledger-state serialisation is not in the CDDL). Haskell: `DecShareCBOR (BabbageTxOut era)` = `decodeBabbageTxOut fromCborBackwardsBothAddr` (`vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs:526-541`), and `fromCborBackwardsBothAddr` (`vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Address.hs:495-503`).

**Era:** Babbage, Conway (ledger states and snapshot tables only)

**Spec says:** nothing.

**Haskell does:** inside a ledger state, a `TxOut` that is not MemPack bytes is decoded with the backwards-compatible address decoder at every version. A pointer is not range-checked, bytes after the address are dropped, and the `CompactAddr` is the consumed prefix as it is, not re-serialised. A transaction's outputs use the version-gated `fromCborBothAddr`.

**Delta:** none in behaviour. vibe reads the address with `from_cbor_backwards_both_addr` and keeps its cropped bytes. It then lets the fork decode the rest of the output, giving it the address's canonical serialisation where the two differ (only to skip the fork's strict address check). The tests check that an output with a trailing address byte and one with a 2^33 pointer slot decode in a state with the consumed bytes as `CompactAddr`, and that both are refused in a transaction.

**Implications:** a pre-UTxO-HD snapshot, or a Haskell table entry in CBOR form, loads the way Haskell loads it. Allegra, Mary and Alonzo states with a CBOR `TxOut` raise `NotImplementedError` (M7.1.15, DEFER-LOW).

**Status:** done (M7.1.8).

**Discovered during:** M7.1.8 (value-txout)

---

## Serialization — an empty `PParamsUpdate` in a `ParameterChange` decodes, and GOV refuses it

**Spec reference:** Conway CDDL `parameter_change_action = (0, gov_action_id/ nil, protocol_param_update, policy_hash/ nil)` and `protocol_param_update = { ? 0 : coin, ... }` (`vendor/cardano-ledger/eras/conway/impl/cddl/data/conway.cddl:661`, every key optional). Haskell: `DecCBOR (GovAction era)` (`Conway/Governance/Procedures.hs:935`), the `PParamsUpdate` `decodeSparseKeyed` decoder, `ppuWellFormed` (`Conway/PParams.hs:936-954`, the `ppu /= emptyPParamsUpdate` clause) and `actionWellFormed` in the GOV rule (`Conway/Rules/Gov.hs:393-398`, `MalformedProposal`).

**Era:** Conway (protocol versions 9 to 11)

**Spec says:** the update map may be empty: every key is optional.

**Haskell does:** decodes `[0, null, {}, null]` as a `ParameterChange` with an empty update. The verdict comes from the GOV rule, which refuses the proposal with `MalformedProposal` because `ppuWellFormed` requires a non-empty update (and non-zero sizes, deposits and, from version 11, `nOpt`).

**Delta:** none in vibe. m7.1.9's `decode_gov_action` accepts the empty update, as Haskell does; the oracle rows `proposal parameter change empty update` (versions 9, 10 and 11, both the `txbody` and `tx` kinds) say so. The M7.1.9 brief had listed it as a decode refusal; the oracle says otherwise, so the decoder follows the oracle.

**Implications:** a decoder that refused it would reject the transaction at decode time, where Haskell accepts the bytes and refuses the proposal in GOV with a predicate failure. Over N2C local tx-submission those two outcomes differ: a decode failure closes the connection (VNODE-545), while a GOV failure returns `MsgRejectTx`. The ported GOV rule refuses the proposal as Haskell does: `rules/gov.py` `action_well_formed` calls `pp_u_well_formed` (M7.4.2) where `Gov.hs` runs `actionWellFormed`, and PR #281 adds the per-field vectors. Until C2 the live node validates with the legacy flat ledger (`ledger/{shelley,allegra_mary,alonzo,babbage,conway}.py`), which runs no GOV check (M7.4.12 removed its `validate_proposal` stand-in, which had no `ppuWellFormed` either), so a malformed `ParameterChange` is accepted live. By the live-path rule nothing is patched there; the ported rules go live at the cutover (M7.4.25 glue and M7.6.9 ChainSel; the tx path in M7.8.9), and the flat files are deleted at M7.4.21/M7.4.26.

**Status:** the decode is matched, checked by `packages/vibe-cardano/tests/ledger/eras/conway/test_certs_governance.py`; the GOV verdict is ported but not live until C2 (owner M7.6.9 with M7.4.25; held in `development/milestones.md` "Held off" > S1/S3/S5).

**Discovered during:** M7.1.9 certs-governance (VNODE-514), the oracle differential

---

## Serialization — Conway certificate, vote and proposal decode failures: same verdict and offset, some texts differ

**Spec reference:** none (failure text is not specified). Haskell: `DecCBOR (ConwayTxCert era)` (`Conway/TxCert.hs:720-778`), `DecCBOR Voter`, `VotingProcedures`, `VotingProcedure`, `ProposalProcedure`, `GovAction` (`Conway/Governance/Procedures.hs:384, 447, 495, 567, 935`), `decodeStakePoolParamsFlat` (`cardano-ledger-core` `State/StakePool.hs:731`), as answered by the 11.2.4 ledger oracle's `decode` op.

**Era:** Conway (protocol versions 9 to 11)

**Spec says:** nothing.

**Haskell does:** names each failure: `Genesis delegation certificates are no longer supported`, `Script objects are not allowed for StakePool votes`, `VotingProcedures require votes, but Voter: ... didn't have any`, `invalidKey`'s `(Int,(ConwayTxCert ConwayEra))` / `(Int,Voter)` / `(Int,(GovAction ConwayEra))` / `(Int,DRep)`, `decodeRecordSum`'s size text, and `decodeHash`'s `Number of bytes mismatch. Expected N number of bytes, but got M`.

**Delta:** m7.1.9's decoders give Haskell's verdict and failure offset on all 363 decode rows of `packages/vibe-cardano/tests/ledger/golden/certs_governance.oracle.jsonl` (121 cases at versions 9, 10 and 11; 64 cases accepted, 57 refused; each answered through both the `txbody` and `tx` kinds), and Haskell's whole text on all but the rows in the test's `TEXT_ONLY` table. The one text left comes from a leaf decoder another module owns: a credential's role-named unknown-key text (m7.1.4). M7.4.1 ported the `Url`/`DnsName` size text (`textSizeN`'s `show t` and byte count), the `BoundedRatio` text (`show` of the normalised rational) and the `ProtVer` bound text (`Version 13`): those seven rows now compare whole, and the fork's bignum-margin row fails at Haskell's `assertTag` offset with its text. M7.4.2 ported the `PParamsUpdate` texts (`duplicateKey`'s and `invalidField`'s `(Int,Void) not a valid key:`): those three rows now compare whole. A fixed-size hash of the wrong length had vibe's own text (`expected N bytes, got M`) until m7.1.1b gave `decode_fixed_sized` the `decodeHash` text: its three rows now compare whole.

**Implications:** no verdict and no offset depends on them. A decode failure on N2C local tx-submission closes the connection and sends no `MsgRejectTx` (VNODE-545), so these texts reach traces only.

**Status:** kept, documented here; the S1/S3/S5 table in the [M7 milestones](../../development/milestones.md#s1s3s5) holds each text with its owner.

**Discovered during:** M7.1.9 certs-governance (VNODE-514)

---

## Serialization — the pycardano fork refuses deep Plutus data and takes tags cbor2 resolves itself

**Spec reference:** plutus-core `decodeData` (`PlutusCore/Data.hs`), reached from cardano-ledger-core `makeBinaryData` and the `Data` decoder (`vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/Data.hs:99-103, 220-239`); cardano-ledger-binary `decodeSetLikeEnforceNoDuplicates` and `allowTag setTag` (`Decoding/Decoder.hs`); RFC 8949 section 3.4 (tags 25, 28, 29, 256 and 55799 are registered extensions, not core CBOR).

**Era:** Alonzo to Conway (data); every era (tags)

**Spec says:** the CDDL `plutus_data` has no depth bound. A tag is part of the value it wraps: a field that expects a set takes `258(...)` or a plain array.

**Haskell does:**

- Decodes Plutus data at any depth. cborg has no nesting limit. The 11.2.4 oracle accepts a Conway transaction whose inline datum, witness datum or redeemer (list or map form) is a list, a constructor, a map or an extended constructor nested 1000 deep, and a list nested 15,000 deep.
- Knows no meaning for tags 25, 28, 29, 256 or 55799. No ledger decoder skips a tag, so each one is refused where a ledger value starts. For example, `256(258([...]))` as the inputs gives `Expecteg tag 258 but got tag 256`, and `28(1)` as the fee gives `expected word`. The oracle refuses all 30 probe rows: five tags around the inputs, fee, body, witnesses, auxiliary data and the whole transaction.

**Delta:**

- Fork main before PR #21 (049db84, pinned until 2026-12-26) stopped at cbor2's default `max_depth` of 400. Past that, `check_plutus_data` and `RawPlutusData.from_primitive` recurse past Python's limit.
- cbor2 resolves 28/29 (shared values) and 256/25 (string references) itself and hands back the value without its tag, so the fork takes `256(258([...]))` for a set. The fork dropped 55799 too until PR #19, which vibe runs since the M7.1.4e repin.

**Implications:** both are validity disagreements. With the deep datum, vibe would refuse a transaction Haskell accepts, and so would refuse a block the Haskell node adopts. With the tags, vibe would accept a transaction Haskell refuses at decode. Fork branch `m7.1.11-data-nesting-depth` (3bc13de) bounds `max_depth` by the input length (every level takes a byte). It makes `check_plutus_data` and `_normalize` iterative: the verdicts, offsets and texts are unchanged on 14,591 generated items checked against the recursive version. It keeps the four reference tags as plain `CBORTag` values on both decode routes. With that branch all 1730 rows of `conway_tx.oracle.jsonl` agree. Until the repin, 32 rows of `test_conway_tx.py` are strict xfails in `tests/conformance/divergences/serialization.toml`. The branch fixes 25 of them: 21 deep-data rows and 4 reference-tag rows. The other 7 (2 tag-55799 rows and 5 indefinite-bytes rows) XPASSed with the M7.1.4e repin onto fork main (PR #19) and were deleted. Seven more (tags 28, 256 and 55799 around the witness set and the auxiliary data, and a native script's key hash in indefinite chunks) were deleted by M7.1.10b: vibe's witness and auxiliary-data walkers read those heads as Haskell does and refuse them. Re-encoding very deep data still recurses (cbor2's encoder). vibe never re-encodes: it hashes and sends the original bytes.

**Status:** fixed in vibe by the repin onto pycardano fork main 796d8a8 (fork PR #21, 2026-12-26). The deep-data and reference-tag strict xfails, and the 50 Dijkstra corpus rows that inherited them, now agree with Haskell; the entries were deleted.

**Discovered during:** M7.1.11 conway-tx (VNODE-526), the PLU-M3 check of the fork's `check_plutus_data` against the 11.2.4 oracle, and its seeded mutation corpus.

---

## Serialization — the pycardano fork's `NativeScript` takes out-of-range integers and stops at deep nesting

**Spec reference:** Allegra CDDL `native_script` (`int` for `script_n_of_k`, `slot_no = uint .size 8`); Haskell: `Timelock` `DecCBOR` (`vendor/cardano-ledger/eras/allegra/impl/src/Cardano/Ledger/Allegra/Scripts.hs:246-287`), with `decodeInt` and `SlotNo`'s `decodeWord64`.

**Era:** Allegra to Conway

**Spec says:** the `n` of `RequireMOf` is an `int`, and a validity-interval slot is a 64-bit unsigned integer.

**Haskell does:** refuses an `n` outside the `Int` range (2^63, -2^63-1 or any bignum: `expected int`) and a slot that is negative or a bignum (`expected word`), and accepts `-2^63`, `2^63-1` and the slot `2^64-1`. It decodes a script nested 2000 or 15,000 deep. This holds wherever a native script appears: in the witness set (key 1), in the Allegra and Alonzo auxiliary-data forms, and in a reference script (`script_ref`, wrapped as `Script: DecoderErrorDeserialiseFailure ...`), the collateral return's included. The 11.2.4 oracle gives the same verdict in all five places on each of the 13 scripts of the `witness` group of `conway_tx.oracle.jsonl`.

**Delta:** `decode_conway_tx` takes the witness set, the auxiliary data and the outputs from the pycardano fork (design D-I1). The fork's `NativeScript` accepts the out-of-range counts and slots. Since M7.1.10b, vibe decodes every native script the transaction carries a second time, over its original bytes, with its own `dec_timelock` (M7.1.6): witness key 1 (`tx_wits.check_tx_wits`), the auxiliary data (`tx._check_aux_native_scripts`) and every output's reference script, standalone outputs (`decode_tx_out_bytes`) included (`tx_out.check_native_script_ref`). This follows the body's precedent (keys 4, 19 and 20 are vibe's own decoders). The deep scripts are still refused at the pinned fork: it stops at cbor2's `max_depth` of 400 before any vibe code runs, and its `NativeScript.from_primitive` recurses, so a script past Python's recursion limit fails even once the depth bound is lifted (fork branch `m7.1.11-data-nesting-depth` lifts it for Plutus data only).

The fix is on pycardano fork branch `m7.1.10b-native-script-depth` (commits fee502c and 9e38dc7, stacked on `m7.1.11-data-nesting-depth` at cd57300, PR not opened yet). `NativeScript.from_primitive` walks the scripts on an explicit stack in Haskell's order: the tag, the size, the fields depth first, then the size check that `decodeRecordSum` makes after the fields (`Decoder.hs:660-665`). On the CBOR path a `RequireMOf` count goes through cborg's `decodeInt` bounds (`expected int`, which also refuses a bool and any bignum) and a slot through `decodeWord64` (`expected word`). The sub-script list goes through `decodeListLenOrIndef` (`expected list len or indef`); the pinned fork read a map's keys as the scripts there, which vibe's `dec_timelock` already refuses. `NativeScript._to_primitive` and the witness set's de-duplication key are built without recursion too, and so is the pure-Python span reader the fork uses with a stock cbor2. Re-encoding a decoded deep script in the fork (`to_cbor`, `hash`, `Transaction.id`) still recurses; vibe hashes and writes the original bytes.

**Implications:** the out-of-range rows now agree with Haskell: the 5 strict xfails of `test_conway_tx.py` are deleted, and 55 of the 65 native-script rows of the `witness` group agree. The deep scripts remain a validity disagreement at the pinned fork (vibe would refuse a transaction Haskell accepts): 10 strict xfails in `test_tx_wits.py` and 1 in `test_conway_tx.py`, and the same scripts inside a real Conway block (Haskell's block decoder accepts them too) 24 in `test_conway_block.py` (M7.1.10c), owned by the fork repin (VNODE-686).

On the fork branch, the fork alone gives Haskell's verdict on all 119 rows of the `witness` group and on the 97 rows of `pre_conway_native_script.oracle.jsonl`, on both of its decode routes. The fork's `test_haskell_native_script.py` freezes 198 rows of the pinned image (`sha256:0d75268a...`): those 168 native-script rows and 30 new probes (the sub-script list as a map, under tag 258 or as bytes; a bool or a small bignum as a count; a bool slot; non-minimal integers; indefinite-length arrays). The fork at the branch base (cd57300) disagrees with Haskell on 126 of them, the branch on none. With vibe's `pycardano` pointed at the branch head in a throwaway environment (the committed lock unchanged), the 11 strict xfails XPASS and every verdict test of `test_tx_wits.py`, `test_conway_tx.py` and `test_pre_conway_native_scripts.py` still agrees. Over all of `packages/vibe-cardano/tests/ledger` and `tests/serialization` (18,313 tests), the run against the branch differs from the run against its base (cd57300) by exactly 26 tests, none of them a verdict test that agreed before: the 11 XPASSes; 12 mutant checks that no longer catch anything (dropping vibe's second decode of a native script changes no verdict once the fork refuses the same scripts); `test_a_standalone_output_checks_its_reference_script`, which now meets the fork's text first (text only); and in `test_conway_block.py` the floor of 75 refused witness rows (69 now: the 10 deep rows are accepted) and the mutant that drops vibe's checks from the block parts (nothing differs without them). M7.1.10c's block-level rows came after that measurement; the wave O review measured them the same way, with M7.1.4e's repin merged and vibe's `pycardano` at 9e38dc7: their 24 strict xfails XPASS, and its two block-level mutants (`test_part_checks_switched_off_are_caught`, `test_body_reference_script_check_switched_off_is_caught`) catch nothing more, since the fork refuses the out-of-range scripts itself. Those 17 tests go with the cleanup after the repin.

**Status:** fixed. The integer bounds vibe-side (M7.1.10b, VNODE-715) and in the fork; the deep scripts by the repin onto pycardano fork main 796d8a8 (fork PR #22, 2026-12-26). The 35 strict xfails (10 in `test_tx_wits.py`, 1 in `test_conway_tx.py`, 24 in `test_conway_block.py`) XPASSed and were deleted. The 17 tests named above were retargeted, none of them a verdict: the mutants that drop vibe's second decode now assert that the fork alone keeps Haskell's verdict (`test_the_fork_now_refuses_these_too`, `test_the_fork_now_refuses_native_scripts_too`, `test_part_checks_switched_off_change_no_verdict`, `test_body_reference_script_check_switched_off_changes_no_verdict`, `test_block_parts_without_vibes_checks_give_the_same_verdict`), the floor of refused witness rows is 65 (69 measured), and the standalone reference-script test matches the fork's `expected int` (Haskell's text adds the `Script: ` wrapper; text only). Dropping vibe's second decode is the held cleanup row (S1/S3/S5).

**Discovered during:** M7.1.11 conway-tx (VNODE-526), m7.1.6's rows wrapped in a transaction; extended to all five places in M7.1.10b.

---

## Serialization — the pycardano fork's metadata decode stops at Python's recursion limit; Haskell's has no depth bound

**Spec reference:** Shelley CDDL `transaction_metadatum` (a recursive list or map of metadata, no depth bound); Haskell: `decodeMetadatum` (`vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Metadata.hs:154-260`), reached from every era's `TxAuxData` decoder (`DecCBOR (Annotator (AlonzoTxAuxData era))`, `vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxAuxData.hs:215-340`).

**Era:** Shelley to Conway (every era with metadata)

**Spec says:** a metadatum is an integer, a byte or text string of at most 64 bytes, or a list or map of metadata. Nothing bounds the nesting.

**Haskell does:** `decodeMetadatum` recurses on GHC's growable stack, so a metadatum nests as deep as the transaction's size allows. Preview has two such transactions in blocks the 11.2.4 node adopted: `ede279c9cf7f9d4bb909f03ae06af5afedada6aaa9ca305c2cd6df3a4fd179e5` (block 4,821,137, a 16,384-byte transaction whose auxiliary data nests lists about 16,050 deep) and `bf46b72495aeaa95cfaf93714d8818527ce018baaa2789b16f1b0990a6ca15b9` (block 4,821,415, about 4,000 deep). The e4 oracle decodes both (`decode` kind `tx`) with those TxIds and re-encodes each to its bytes.

**Delta:** vibe takes the auxiliary data from the pycardano fork (`decode_conway_tx_aux_data`, and the whole transaction's `decode_conway_tx`). At fork main 796d8a8 the fork's `serialization._normalize_immutable` (cbor2's tuples and frozen maps back to lists and dicts) and `metadata._check_metadatum` (Haskell's metadatum rules over the original bytes) each recurse once per nesting level, so a metadatum past about 989 levels raises `RecursionError`. The fork's cbor2 decode itself is not the limit. Synthetic Shelley-form metadata `{1: [[...[0]...]]}` decodes at 989 levels and is refused at 990; the Alonzo tag-259 form decodes at 500 and is refused at 1,000.

**Implications:** a validity disagreement until the repin. vibe refused both preview blocks (its walk recorded them as `tx-part-Conway` failures), and would have refused either transaction at mempool admission, though Haskell accepts both. Only the preview deployment's workaround hides it: its shim (`infra/preview-deploy/shim/sitecustomize.py`, a known issue in [Preview deployment](../../reference/preview-deployment.md#known-issues) since 2026-12-21, when the synced node froze behind deeply nested blocks, these two among them) raises the recursion limit to 100,000, and at that limit both transactions decode with Haskell's TxIds and bytes (measured). The node as it shipped, without the shim, refused them. A local fork patch makes both helpers walk an explicit stack in the recursive order. The fork's own 8,945 tests pass on it, and its results equal the recursive helpers' on 40,000 generated metadata items (verdicts, offsets and texts) and on 20,000 nested values. With vibe's `pycardano` pointed at the patch, the whole preview walk agrees with db-analyser 11.2.4 (4,998,033 blocks, 0 refusals, every per-era and per-major counter and digest equal), and both transactions decode with Haskell's TxIds and bytes. The patch merged as theeldermillenial/pycardano#24 (M7.1.12; it also encodes, validates and re-decodes metadata nested to any depth), and vibe pins fork `main` at the #25 merge (`4781d47a`). The three strict xfails that held the gap in `tests/conformance/divergences/serialization.toml` XPASSed and were deleted: the C2 gate (`test_preview_history_gate_holds`, with the preview-history summary frozen again: 4,998,033 blocks, 0 refusals) and the two transactions (`test_deep_metadata_transaction_decodes_as_haskells`). Other code that walks a decoded metadatum must not recurse either: vibe hashes and sends the original bytes.

**Status:** fixed in vibe by the repin onto pycardano fork main `4781d47a` (fork PRs #24 and #25, 2026-12-27). Held off, no verdict (milestones S1, the pycardano fork lane): repeated-key metadata maps decode quadratically at depth, and deep-value refusal texts can print huge values or hit the recursion limit.

**Discovered during:** M7.1.12 block-body-integrity-forge (VNODE-534), the C2 gate over the PV 11 preview tail (wave R2).

---

## Serialization — Conway transaction decode failures: same verdict, the offset and text are the fork's

**Spec reference:** none (failure offsets and texts are not specified). Haskell: `DecoderErrorDeserialiseFailure "Tx" (DeserialiseFailure offset text)` from `decodeFullAnnotator`.

**Era:** Conway

**Spec says:** nothing.

**Haskell does:** reports the offset at which cborg stopped inside the transaction, with the failing decoder's text (`Size mismatch when decoding Record AlonzoTx.`, `field outputs with key 1, not decoded.`, ...).

**Delta:** `decode_conway_tx` decodes with the pycardano fork (D-I1), which tracks no offsets. A fork refusal is a `DecoderErrorDeserialiseFailure` at the transaction's start, with the fork's text. Failures in vibe's own body decoders (keys 4, 19 and 20, from m7.1.9) carry their absolute offsets.

**Implications:** text only. The verdict agrees on every row the fork decodes as Haskell does: 1730 oracle rows and the fork's 1323 Conway verdicts. A decode failure on N2C local tx-submission closes the connection with no `MsgRejectTx`, so the offset reaches traces only. The M7.0.8c decode-edge probes (2026-12-30) add 10,807 Conway `tx` refusals from the pinned `11.2.4-e7` oracle (re-frozen over gate corpus v3). The verdict and the TxId agree on all 14,913 `tx` requests. No refusal agrees in its whole text: each carries offset 0, and most carry the fork's wording. They are pinned as strict xfails (`tests/conformance/test_decode_edge_vectors.py::test_transaction_failure_text_is_haskells[tx-*]`, VNODE-686).

**Status:** kept, documented here. Held for the pycardano fork lane (VNODE-686 comment), as for the TxOut entry above.

**Discovered during:** M7.1.11 conway-tx (VNODE-526)

---

## Serialization — a Conway transaction with no inputs or no outputs decodes

**Spec reference:** Conway CDDL `transaction_body` (`0 : set<transaction_input>`, `1 : [* transaction_output]`); Haskell `ConwayTxBodyRaw` `DecCBOR` (`vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxBody.hs:182-291`).

**Era:** Conway

**Spec says:** the body has inputs and outputs (`set` may be empty in the CDDL).

**Haskell does:** decodes an empty input set and an empty output list (keys 0 and 1 are required, not `fieldGuarded`). The UTXO rule refuses the transaction later (`InputSetEmptyUTxO`). The 11.2.4 oracle accepts both probes at decode.

**Delta:** none. vibe decodes them too, and the rules (not the decoder) must refuse them.

**Implications:** no verdict change. The empty-input refusal is the UTXO rule's.

**Status:** matches Haskell, recorded because the M7.1.11 brief's probe list expected a decode refusal.

**Discovered during:** M7.1.11 conway-tx (VNODE-526)

---

## Serialization — the script integrity hash is over the witness set's original redeemer and datum bytes

**Spec reference:** Alonzo ledger specification, `hashScriptIntegrity` (the hash of the redeemers, the datums and the language views); Conway CDDL, the comment on `script_data_hash` (`vendor/cardano-ledger/eras/conway/impl/cddl/data/conway.cddl:550-613`).

**Era:** Alonzo, Babbage and Conway

**Spec says:** the script integrity hash is the hash of the redeemer map, the datums and the language views, as values. The CDDL comment says the preimage is `redeemer_bytes || datum_bytes || language_views`, with the datum part left out when there are no datums, and does not say which encoding of the redeemers and datums is hashed.

**Haskell does:** `hashScriptIntegrity = hashAnnotated` (`eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs:454-455`) of `ScriptIntegrity redeemers datums langViews` (`:430-436`), whose `SafeToHash` instance (`:444-448`) concatenates `originalBytes` of the `Redeemers` and of the `TxDats` (both `MemoBytes`, `eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxWits.hs:183-189` and `:369-379`), the latter only when its map is non-empty, and `serialize' (eraProtVerLow @era) (encodeLangViews l)`. So the hash is over the exact bytes at witness keys 5 and 4. Every spelling the decoders accept is a different hash: the map form and the list form of the redeemers (the list until protocol version 12, without the set tag), indefinite lengths, non-minimal heads, unsorted entries, a repeated redeemer pointer (`Map.fromList`, the last one wins) and repeated datums (until 12). A witness set with no key 5 has `emptyRedeemers` (`TxWits.hs:234-235`), built by `mkMemoizedEra`, so its bytes depend on the era: `80` (an empty list) in Alonzo and Babbage, `a0` (an empty map) in Conway. `mkScriptIntegrity` (`Tx.hs:457-476`) is `SNothing` when the redeemer map, the language views and the datum map are all empty.

**Delta:** the old `compute_script_integrity_hash` (`ledger/alonzo_types.py`) re-encoded the decoded redeemers (always the sorted list form) and datums. Every Plutus transaction written another way (the map form, or any non-canonical spelling) would have failed `PPViewHashesDontMatch` in vibe and passed in Haskell (SER-11). vibe now follows Haskell: `vibe.cardano.ledger.eras.alonzo.script_integrity` takes the two byte spans out of the witness set's bytes with the vibe decoder (`witness_script_data`, which also refuses a repeated or unknown witness key, as Haskell's `duplicateKey` and `invalidField` do) and hashes them with module 5.8's language views (`hash_script_integrity`, `mk_script_integrity`, `empty_redeemers_bytes`). The redeemer and datum decoders and their version gates stay the pycardano fork's (`witness.py` `_decode_redeemers`, `_memoized_datums`).

**Implications:** the evidence is the 11.2.4 ledger oracle (`packages/vibe-cardano/tests/ledger/golden/script_integrity.oracle.jsonl`, written by `python -m vibe.tools.oracle.script_integrity_vectors`; tests in `packages/vibe-cardano/tests/ledger/eras/alonzo/test_script_integrity.py`). 52 witness sets (40 Conway and 9 Babbage crafted ones, and the whole witness sets of cardano-ledger's Alonzo, Babbage and Conway `golden/tx.cbor` in a Conway transaction): vibe's decode verdict equals Haskell's on all 52 (14 refused: empty redeemers or datums from version 9, the tagged list form, the two forms mixed, a repeated witness key, indefinite `ExUnits`, the map form and the set tag before 9). For the 31 Conway transactions Haskell decodes, the hash `ppViewHashesMatch` expected (from `PPViewHashesDontMatch` on a zero hash) equals vibe's, including `SNothing` and the empty-redeemers case, and 28 of them carrying vibe's hash pass the check. The seven m7.5.8 rows still match. The byte spans equal the ones the pycardano fork memoizes on every accepted row. Five mutations (re-encoding the spans, the wrong empty redeemers, dropping the datums, dropping the language views, never `SNothing`) each break agreement. Not checked against Haskell: the hash in an Alonzo or Babbage ledger (there is no pre-Conway snapshot for the oracle, so the empty-redeemers `80` and the empty-datum-list omission are tested against the source only), and, until wave R2, Plutus transactions from a real chain (`apply_tx.jsonl` holds none; the devnet check is M7.0.6's with M7.5.10).

The real-chain sweep (wave R2, M7.1.10b, VNODE-715): there are 184 Plutus transactions in 138 blocks of the preview chunks 30380-30382 (epoch 1519). Every header is PV 11 (major 11: 184, major 10: 0), and the ledger protocol version is 11.0. The Haskell node accepted all of them. For all 184, the hash `mk_script_integrity_tx` computes equals the body's key 11, and `checkScriptIntegrityHash` passes. The languages are `st_ann_tx_fields`' (PlutusV2 alone 69, V3 alone 104, both 11). They are computed over Haskell's UTxO: 228 outputs read with `decode_snapshot_tables` from the `tables` of a db-analyser 11.2.4 snapshot at slot 131,241,582, the last block before the chunks. All 3,205,905 entries of that read, encoded as `EncCBOR (UTxO ConwayEra)`, hash to the e4 oracle's `utxo_sha256` of the same snapshot. The cost models are the e4 oracle's `pparams_cbor` of epoch 1519. Two mutants show the inputs matter: without the frozen UTxO, 113 transactions disagree; without PlutusV3's cost model, 115 do. Evidence: `tests/conformance/vectors/ledger/preview-epoch-1519-script-data-hash/`, written by `python -m vibe.tools.oracle.script_data_hash_sweep`, and `test_preview_plutus_script_data_hash` in `packages/vibe-cardano/tests/ledger/eras/conway/test_tx_wits.py`.

**Status:** ported (m7.1.10a, VNODE-682); closes SER-11. The witness-set differential, `WitVKey` and bootstrap witnesses are M7.1.10b's (next entry). The real-chain sweep is done (wave R2, M7.1.10b, VNODE-715): it agrees with Haskell on 184 of 184 transactions.

**Discovered during:** M7 rework, module 1.10a (script integrity over original bytes)

---

## Serialization — the script integrity spans and the TxInfo read a chunked-bignum `Data` as Haskell's typed decoders do

**Spec reference:** none for the framing. Haskell: plutus-core `PlutusCore.Data` (`encodeInteger`, `decodeData`); cborg `decodeTerm`; cardano-ledger `eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxWits.hs` (`TxDats` 344-379, `Redeemers`/`RedeemersRaw` 566-615, `DecCBOR (Annotator (AlonzoTxWitsRaw era))` 620-721), `Alonzo/Tx.hs:430-476` (`ScriptIntegrity`, `hashScriptIntegrity`, `mkScriptIntegrity`), `Alonzo/Plutus/TxInfo.hs:368-372` (`transTxWitsDatums`), `Babbage/TxInfo.hs:192-225` (`transTxRedeemers`).

**Era:** Alonzo, Babbage and Conway

**Spec says:** nothing about how a node steps over a witness-set value; the CDDL's `big_uint` is `#6.2(bounded_bytes)`, and `bounded_bytes` allows the chunked form for strings above 64 bytes.

**Haskell does:** plutus-core's `encodeInteger` writes an integer whose magnitude needs more than 64 bytes as tag 2 (or 3) over an indefinite byte string of 64-byte chunks (`c2 5f 58 40 … ff`), and `decodeData` reads it back. The witness set is decoded with its typed decoders, never with `decodeTerm`, which refuses a bignum whose content is not a definite byte string. `hashScriptIntegrity` concatenates the `originalBytes` that the `Annotator` slices of `TxDats` and `Redeemers` kept, and `null` is taken over the decoded maps. The `TxInfo` is built from the typed `TxWits`. The pinned 11.2.4 ledger oracle accepts preview block `89340fd7…` (Babbage, slot 7995211, ImmutableDB chunk 01850, its file bytes in `packages/vibe-cardano/tests/ledger/golden/chunked_bignum/`): its `disk-block`, `block`, Babbage `tx` and `witnesses` decoders all take it. Its second transaction's redeemer holds two 256-byte integers. The oracle also accepts 12 crafted Conway transactions (PV 10 devnet state) whose redeemer and witness datum are chunked bignums: one chunk (`c2 5f 41 05 ff`, `c3 5f 41 01 ff`), the `encodeInteger` form of 65-byte integers, and the one-chunk form inside an indefinite redeemer map and datum list, under PlutusV2 and PlutusV3. On a zero `script_data_hash` it reports `PPViewHashesDontMatch` and nothing else. With vibe's hash it accepts the transaction, phase 2 included.

**Delta:** `script_integrity.py` (`witness_script_data`, `_skip_entries`, `tx_witness_set_bytes`) and `plutus/tx_info.py` (`_map_spans`, `dats_tx_wits`, `rdmrs_tx_wits`) stepped over witness-set values with `skip_term`, which applies `decodeTerm`'s rules. So vibe's UTXOW (`conway/rules/utxow.py` `mk_script_integrity_tx`, reached from `babbage/rules/utxow.py`) raised on every Conway transaction whose redeemer or datum holds a chunked bignum, in the mempool and in block application, and the phase-2 `TxInfo` could not be built for it. Haskell hashes and runs such a transaction. Measured on preview tx `2977beac…`: `witness_script_data` and `_map_spans` refused its witness set at byte 112 (`expected integer`), while `decode_data_at` read the same redeemer from 109 to 647. vibe now steps over these values with `CborReader.skip_well_formed`, which checks RFC 8949 well-formedness only. The verdict on each value is still its own decoder's: the pycardano fork's witness-set decoder, and uplc's `decode_data_at` for the `Data`. After a datum or a redeemer `Data`, `dats_tx_wits` and `rdmrs_tx_wits` move to the end `decode_data_at` returns (the extent `decodeData` read, which the `Annotator` slice keeps). The byte spans are unchanged for every input that decoded before, so no frozen hash moved.

**Implications:** evidence in `packages/vibe-cardano/tests/ledger/eras/alonzo/test_chunked_bignum.py`, frozen by `python -m vibe.tools.oracle.chunked_bignum_vectors --run` (e4 image; `--check` regenerates identically). On the preview block, the header hash, the body hash (`hashAlonzoSegWits`) and both transaction ids are what the block's own bytes commit to. `hash_script_integrity` over the key-5 bytes and preview's PlutusV2 cost model gives the `script_data_hash` in the body (key 11). That cost model comes from the chain's own update proposal in chunk 00411, kept as `preview-plutusv2-cost-model.json`. `rdmrs_tx_wits` gives the two integers and the ex units. On the 12 crafted transactions, vibe's hash is the one Haskell expected, `witness_script_data` returns the exact key 4 and 5 bytes, and `rdmrs_tx_wits` and `dats_tx_wits` give the integers (the datum keyed by `hashData` of its bytes). The V2 and V3 `toPlutusTxInfo` carry them, and `applyTxWithFullValidation` on the frozen state gives Haskell's `ApplyTxError` bytes on the zero-hash transactions and accepts the others. Phase 2 is replayed from Haskell's verdict through `FakePlutusEvaluator` until M7.4.9b fills the seam. Seven planted mutants, each restoring `skip_term` at one site, are caught. The eighth, the skip of the witness keys other than 4 and 5, changes no verdict: no value there can hold a `Data`. The existing `script_integrity.oracle.jsonl` (52 rows) still regenerates identically, and every TxInfo golden stays green. `certs_tx_body`'s genesis-delegation and MIR skip moved to `skip_well_formed` too, for uniformity (a certificate holds no `Data`).

**Status:** repaired (m7.1.10 script integrity, m7.5.9a TxInfo; M7.1.12c G3). The other `skip_term` sites the S2 sweep listed are repaired in the same M7.1.12c change: the block framing (m7.1.7, `serialization/cardano_block.py`), `RAW_TX_PARTS` (m7.1.12, `shelley/block_body.py`) and the N2N transaction codec (m7.7.6, `txsubmission/cardano_codec.py`). The datum outputs keep `skip_term` (inline datums are tag-24 wrapped, so `decodeTerm` sees only bytes), and the storage paths are PR #291's.

**Discovered during:** M7 rework, the ops S2 sweep after preview block `89340fd7…` was refused

---

## Serialization — the witness records vibe re-reads after the decoder take an indefinite array, as Haskell's record decoders do

**Spec reference:** none (the CDDL writes these records as definite arrays; CBOR allows either length form). Haskell: `decodeRecordNamed` / `decodeListLikeT` (`vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:644-698`); `DecCBOR (WitVKey kr)` (`libs/cardano-ledger-core/src/Cardano/Ledger/Keys/WitVKey.hs:106-110`), `DecCBOR BootstrapWitness` (`Keys/Bootstrap.hs:110-113`); the redeemer-map key `PlutusPurpose AsIx` through `CBORGroup`'s `groupRecord` (`libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Group.hs:27-35`, `eras/conway/impl/src/Cardano/Ledger/Conway/Scripts.hs:236-246`) and the list-form entry `decodeRecordNamed "Redeemer"` (`eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxWits.hs:604-612`); below version 12 the map value `(Data, ExUnits)` is `decodeListLenOf 2` (`decodeTuple`, `Binary/Decoding/DecCBOR.hs:297-303`) and the ex units are `RecD` (`decodeCount (RecD cn) n`, `Binary/Decoding/Coders.hs:482`; `Plutus/ExUnits.hs:208-216`), both definite only.

**Era:** Alonzo, Babbage and Conway

**Spec says:** nothing about the length form of these arrays.

**Haskell does:** accepts a `WitVKey`, a `BootstrapWitness`, a redeemer-map key and a list-form redeemer entry written as indefinite arrays, and refuses, below version 12, an indefinite `(Data, ExUnits)` map value (`expected list len`) and indefinite ex units (`An error occured while decoding RecD. Error: Excess terms in array`, the `RecD` quirk). Measured with the e4 image on the chunked-bignum transaction shape (PV 10 devnet state, `framing.jsonl`): `vkey_indef`, `rdmr_key_indef` (also inside an indefinite map), `rdmr_list_entry_indef` (also inside an indefinite list) are accepted, phase 2 included, and on a zero `script_data_hash` fail with `PPViewHashesDontMatch` alone, naming vibe's hash; `ex_units_indef` and `rdmr_value_indef` fail to decode.

**Delta:** the pycardano fork's decoder already gave Haskell's verdict on all seven, but two vibe readers that re-read the accepted witness set did not read the break: `alonzo_tx_wits_fields` (`eras/alonzo/tx_wits.py`, UTXOW's witness fields, m7.4.8) ran `decode_full` over each `WitVKey`, `BootstrapWitness` and list-form redeemer entry and left the break as leftover bytes, and read a redeemer-map key's break as the next item; `rdmrs_tx_wits` (`eras/alonzo/plutus/tx_info.py`, the `TxInfo` redeemers and the phase-2 script collection, m7.5.9a) read the map key's break as the value's array head. So `applyTxWithFullValidation` raised a `DecoderError` on the five transactions Haskell accepts, on the zero-hash ones too. `_wit_vkey`, `_bootstrap_wit` and `_redeemer_keys` now go through `decode_record_named` (the port of `decodeRecordNamed`), and `rdmrs_tx_wits` reads the break of an indefinite key, entry, and (for version 12) value and ex units.

**Implications:** evidence in `packages/vibe-cardano/tests/ledger/eras/alonzo/test_chunked_bignum.py` (the `framing` tests), frozen by `python -m vibe.tools.oracle.chunked_bignum_vectors --run --framing` (e4 image; `--check --framing` regenerates identically; the existing `--check` still agrees). On the ten accepted rows vibe's mempool gives Haskell's verdict and `ApplyTxError` bytes, `alonzo_tx_wits_fields` finds the one `WitVKey` and the purpose `(1, 0)`, and `rdmrs_tx_wits` gives the integer and ex units; vibe's transaction decoder refuses the four others. A two-entry unit test covers an indefinite entry or key followed by another (a single entry hid the missing break in `rdmrs_tx_wits`'s list form). Six planted mutants (each dropping one break) are caught; the two that drop the version 12 value and ex-units breaks survive, since no Plutus era decodes at version 12 yet.

**Status:** repaired (m7.4.8 `alonzo/tx_wits.py`, m7.5.9a `plutus/tx_info.py`; M7.1.12c G3 review).

**Discovered during:** M7 rework, the adversarial review of M7.1.12c G3

---

## Serialization — a GenTx decode failure has Haskell's verdict and offset; the text inside tag 24 is the fork's

**Spec reference:** none (the `GenTx` wire format is the consensus layer's, not the ledger specs'). Haskell: `fromCBOR` of `GenTx (ShelleyBlock proto era)` = `mkShelleyTx <$> unwrapCBORinCBOR (eraDecoder @era decCBOR)` (`vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Mempool.hs:285-290`), `fromSerialised` (`vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Block.hs:475-504`), `decodeNS` (`.../HardFork/Combinator/AcrossEras.hs:140-158`).

**Era:** all Shelley-based eras (Conway and, decode-only, Dijkstra registered; Shelley to Babbage wait on their codecs)

**Spec says:** nothing.

**Haskell does:** decodes `[era index, tag 24(bytes)]`: the list must be a definite 2 (`decodeNS`), the index a `Word8` below 8 (non-minimal encodings accepted), the tag any encoding of 24, the bytes a definite byte string (any head width). The bytes are decoded as the era's transaction at its `eraProtVerLow`. A failure inside is reported by `fail` in the outer decoder, so its offset is the end of the tag-24 item, and its text is the inner failure's text (or `trailing bytes in CBOR-in-CBOR` when the transaction does not use up the bytes). The transaction id is `txIdTx`, the hash of the body's original bytes. N2N (`CardanoNodeToNodeVersion2`) and N2C (`CardanoNodeToClientVersion19`) decode identically, all eight eras enabled (`.../Cardano/Node.hs:288-316`).

**Delta:** none in verdicts or offsets. On the 11.2.4 ledger oracle's 1179 rows (79 probes, including the 12 frames a live node answered, and 1100 seeded mutations of Haskell-written Conway transactions: shortened and lengthened signatures and keys, shortened and lengthened byte strings, truncations, trailing bytes, flips, wrong and non-minimal tags, no tag, indefinite and non-minimal byte strings, the `NS` list head, indices 8 to 65535), vibe's `decode_gentx` accepts the same 134 Conway GenTxs with the same era index and TxId, refuses 1002 at Haskell's byte offset and 21 more where Haskell also left input after the value, and raises `NotImplementedError` naming the owner on the 18 rows whose index names an era with no registered codec (Haskell refuses them all). The 4 rows of a Conway transaction under the Dijkstra index, which Haskell accepts, decode with Haskell's era index and TxId since m7.1.13b registered Dijkstra. The text differs inside tag 24: the transaction's own failure carries the pycardano fork's text (see "Conway transaction decode failures" above), not cardano-ledger's.

**Implications:** text only. A decode failure closes the N2C connection with no `MsgRejectTx` and disconnects an N2N peer, so the text reaches traces only. Evidence: `packages/vibe-cardano/tests/serialization/golden/gentx.oracle.jsonl` (`python -m vibe.tools.oracle.gentx_vectors`, image `11.2.4-e4`), `packages/vibe-cardano/tests/serialization/test_gentx.py`.

*M7.0.8c decode-edge probes (2026-12-30, audit gap G3).* The pinned `11.2.4-e7` oracle answered 15,558 `n2c-gentx` requests (11,347 refused; re-frozen over gate corpus v3) (`tests/conformance/vectors/oracle-decode/edges/`), and CI now runs each through the node's own LocalTxSubmission codec (`node_codec_local_tx_submission`) on the `MsgSubmitTx` frame. The verdict, the TxId and the offset agree on every row. The 36 refusals of the envelope itself (`decodeNS`, tag 24, the byte string) agree in their whole text. Of the 11,311 refusals inside tag 24, 3,876 agree in their whole text and 7,435 carry the fork's wording. 504 of those 11,311 come from the era-index edits, which put a Conway transaction under a pre-Conway index, so the pre-Conway decoders (vibe's era rules over the fork's parts) refuse it; 202 of the 504 differ, for example the fork's `inputs: the set tag 258 is not allowed before protocol version 9` where Haskell says `expected list len or indef`. Those 7,435 are pinned as strict xfails (`test_transaction_failure_text_is_haskells[n2c-gentx-*]`, VNODE-686). Before this, the codec's `run_decoder` (`network/node_to_client/_cbor_codec.py`) differed from Haskell in two places, both now fixed:
- It wrote the message without `show`'s escapes: a raw newline where cborg's derived `Show DeserialiseFailure` writes `\n`.
- It reported a `DecoderError` raised inside a decoder by its bare text, with no offset. That covers `enforceSize "decodeNS" 2`'s size mismatch on an `NS` of 1 or 3 items, 6 rows. Haskell's `cborError = fail . formatToString build` makes it `DeserialiseFailure <offset> "Size mismatch when decoding decodeNS.\nExpected 2, but found 3."` (cardano-base `cardano-binary/src/Cardano/Binary/FromCBOR.hs:191-201, 639-640` at `c42ce806`, imported by ouroboros-consensus `HardFork/Combinator/AcrossEras.hs:80, 145-150`).

Neither changed a verdict. The same driver serves N2N TxSubmission2.

**Status:** ported (m7.1.13a, VNODE-718). The live paths switch in M7.6 (N2N), M7.8.7 and M7.8.9 (mempool), M7.8.10 (N2C).

**Discovered during:** M7.1.13a gentx-codecs

---

## Serialization — a GenTx is written back re-encoded, not as it arrived

**Spec reference:** none. Haskell: `toCBOR (ShelleyTx _txid tx) = wrapCBORinCBOR toCBOR tx` (`.../Shelley/Ledger/Mempool.hs:280-283`); `toCBORForMempoolSubmission` (`vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs:540-564`); `txWireSize = wrapCBORinCBOROverhead (tx ^. wireSizeTxF)` (`Mempool.hs:549`) with `wireSizeTxF` the length of `serialize (eraProtVerLow @era) (encCBOR tx)` (`vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:677-690`).

**Era:** Conway (Alonzo onwards share the encoder)

**Spec says:** nothing about re-encoding.

**Haskell does:** `GenTx` keeps no received bytes (`ShelleyTx !TxId !(Tx TopTx era)`). It writes the transaction back from its parts: always four items `[body, witnesses, is-valid flag, auxiliary data or null]` under a one-byte list head, each memoized part as its original bytes. A three-item transaction (no flag) comes back with `true`; a non-minimal or indefinite list head comes back minimal; a non-minimal tag 24 or byte-string head comes back minimal. The TxId does not change, and the wire size is that of the re-encoding.

**Delta:** none. `encode_gentx` writes `[6, tag24(ConwayTx.to_cbor())]`. On the 134 accepted Conway rows the re-encoded transaction is the oracle's own re-encoding (kind `tx`, `serialize' 9`); 70 of them differ from the bytes received, the goldens (`GenTx_Conway`, N2N and N2C) do not.

**Implications:** relaying and `MsgReplyTxs` send Haskell's bytes; a size computed from the received bytes would differ from Haskell's `txWireSize` by the re-encoding's difference. The mempool's wire size switches with M7.8.7.

**Status:** ported (m7.1.13a, VNODE-718).

**Discovered during:** M7.1.13a gentx-codecs

---

## Serialization — matchTx decodes another era's GenTx again as a transaction of the ledger's era

**Spec reference:** none. Haskell: `matchTx` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/InjectTxs.hs:216-246`), called from `HardFork/Combinator/Mempool.hs:361, 401, 496`; `rematchValidatedTxs` (`InjectTxs.hs:75-213`), called from `Mempool.hs:170` and `Forging.hs:354`.

**Era:** every pair of eras

**Spec says:** nothing.

**Haskell does:** a `GenTx` whose era is not the ledger's is re-serialised with its own era's `toCBOR` and decoded with the ledger era's `fromCBOR`, all bytes consumed. If that succeeds, the transaction is validated as the ledger era's; only if it fails is the answer `ApplyTxErrWrongEra` (`MismatchEraInfo`). A Byron `GenTx` is `[kind, payload]` (`vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/MempoolPayload.hs:71-93`) and a Shelley-based one tag 24, so the two never decode each other. The oracle also shows that a Conway transaction sent under the Dijkstra index (7) decodes: the 4 such rows are accepted, while under the Shelley and Babbage indices they are refused.

**Delta:** vibe has `decode_gentx_in_era`, `encode_gentx_payload` (`ser`) and `rematch_gentx` (`de`; the same era returns the transaction itself; across the Byron boundary `crosses_byron_boundary` answers without a codec). The HFC's `matchTx` and `rematchValidatedTxs` (`consensus/hardfork/combinator/inject_txs.py`, M7.8.9c) decode through `rematch_gentx` for every pair of Shelley-based eras; the stub codec registry of M7.8.9a is gone. Shelley to Babbage are registered by M7.1.15a; a pre-Conway transaction the pinned fork cannot judge (VNODE-687) raises `NotImplementedError` naming the owner, never a verdict. Dijkstra (7) is registered by M7.1.13b, decode-only ([next entry](#serialization-a-dijkstra-gentx-is-refused-where-conways-decoder-accepts-and-dijkstra-only-content-is-a-decode-failure)).

**Implications:** a transaction sent under another era's index is taken by the HFC as the ledger era's when its bytes decode there, as in Haskell: the 14 `GenTx`-golden and mutant verdicts at a Conway and a Babbage ledger are the e4 oracle's (`packages/vibe-cardano/tests/consensus/test_hfc_match_tx.py`). The mempool reaches it through the HFC instance at the M7.8.9 cutover (8.9d).

**Status:** API ported (m7.1.13a, VNODE-718); Dijkstra registered (m7.1.13b, VNODE-720); Shelley to Babbage registered (m7.1.15a); wired into the HFC `matchTx` and `rematchValidatedTxs` (m7.8.9c, BHFC-M2/LTX-2). Open only for the mempool cutover (m7.8.9d).

**Discovered during:** M7.1.13a gentx-codecs

---

## Serialization — Shelley to Babbage transactions: the fork's shared part decoders, with each era's own rules checked first

**Spec reference:** Haskell: `DecCBOR (Annotator (ShelleyTx l era))` (`vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Tx.hs:185-197`), `DecCBOR (Annotator (AlonzoTx l era))` (`vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs:577-604`), the eras' `TxBody`, `TxWits` and `TxAuxData` decoders (`Shelley/TxBody.hs`, `Allegra/TxBody.hs`, `Mary/TxBody.hs`, `Alonzo/TxBody.hs:472-498`, `Babbage/TxBody.hs`, `Alonzo/TxWits.hs:668-781`, `Alonzo/TxAuxData.hs:261-300`), `decodeSparse` (`libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Coders.hs:545-654`); `eraProtVerLow` (`libs/cardano-ledger-core/internal/Cardano/Ledger/Internal/Definition/Era.hs:87-141`).

**Era:** Shelley, Allegra, Mary, Alonzo, Babbage

**Spec says:** each era's CDDL lists its own `transaction_body` keys, witness keys and `auxiliary_data` forms.

**Haskell does:** each era has its own decoder. Shelley requires the ttl and has keys 0-7. Allegra has keys 0-9, where key 9 is `()` (decoded by `decodeNull`). Mary's key 9 is the mint. Alonzo adds 11, 13, 14 and 15, and Babbage adds 16, 17 and 18. Shelley and Allegra values are `Coin`. Alonzo's witness set refuses PlutusV2 and V3 scripts element by element (`mkPlutusScript`), and Babbage's refuses V3. Tag-259 auxiliary data checks each Plutus key's version before its value (`guardPlutus`). Every part decodes at the era's `eraProtVerLow`.

**Delta:** the pycardano fork has one `TransactionBody`, one witness set and one auxiliary-data decoder for every era, gated by version. They accept the union. `vibe.cardano.ledger.eras.shelley.tx.EraTxRules` and its walks check each era's table over the raw map first: keys, required keys, duplicates, the null rule, Allegra's unit mint, coin-only outputs, witness keys, Plutus languages, aux forms and `guardPlutus`. Then the fork decodes the same bytes (for Allegra, without a null key 9). A refusal in the walk carries a Haskell offset. A refusal in the fork carries the fork's offset and text (text-only, held off). Genesis delegation and MIR certificates and protocol-parameter updates are the fork's decoders since the M7.1.4e repin onto fork main (pycardano PR #18); before it they raised `NotImplementedError` (no verdict).

**Implications:** the verdict is Haskell's on 5799 of the 5805 oracle rows, as `tx` and as `gentx`. The other 6 rows (12 strict xfails) are known fork defects (VNODE-686): the 1489-asset compact bound (Mary, Alonzo, Babbage), Plutus data nested 450 deep (Alonzo, Babbage) and a PlutusV3 reference script in Babbage. The M7.1.4e repin deleted 26 strict xfails: the 20 that had no verdict (a genesis delegation and a protocol-parameter update probe in each of the 5 eras, as `tx` and as `gentx`) and the 6 on the indefinite-length asset-name rows. The fork's own 1207 frozen pre-Conway verdicts (536 accepted, 671 refused, versions 2 to 8) agree through the same decoders. It also agrees on 2398 `matchTx` rows (a Babbage `GenTx` on the Conway ledger). An exploratory 20,000-row run with other seeds found no other disagreement. The wave K review then found one class those rows missed: the fork's `NativeScript` takes a `RequireMOf` count outside `Int` and a slot outside `Word64` (and, in a Babbage reference script, tag 24 at an 8-byte head is not read and indefinite-length script bytes are taken), all refused by Haskell's `Timelock` / `MultiSig` and `decodeNestedCborBytes`. The walks now run vibe's `dec_timelock` (M7.1.6) over witness key 1, both list-shaped auxiliary-data forms and Babbage's reference scripts, as M7.1.10b does for Conway: 97 more oracle rows (`pre_conway_native_script.oracle.jsonl`, `test_pre_conway_native_scripts.py`; 71 of them disagreed before), each check pinned by a mutant. A structural fuzz of 1500 mutations also showed the indefinite-bytes fork class (VNODE-686) in hash and key fields of every era (held off, milestones). When the fork's own era gating changes (a repin), the 19 rule mutants in `test_pre_conway_tx.py` show which rule became redundant.

**Status:** open (by design while D-I1 holds). The VNODE-687 rows closed with the M7.1.4e repin (2026-12-26).

**Discovered during:** M7.1.15a (pre-conway-tx-decoders)

---

## Serialization — a Dijkstra GenTx is refused where Conway's decoder accepts, and Dijkstra-only content is a decode failure

**Spec reference:** none. Haskell: `decodeDijkstraTopTx` and `toCBORForMempoolSubmission` (`vendor/cardano-ledger/eras/dijkstra/impl/src/Cardano/Ledger/Dijkstra/Tx.hs:152-175, 500-514`), decoded at `eraProtVerLow @DijkstraEra` = 12; `matchTx` (`vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/InjectTxs.hs:216-246`). Dijkstra is enabled at `CardanoNodeToNodeVersion2` and `CardanoNodeToClientVersion19` (`.../Ouroboros/Consensus/Cardano/Node.hs:288-316`).

**Era:** Dijkstra transactions over a Conway ledger (era index 7 at protocol version 10/11)

**Spec says:** nothing about a transaction of a later era sent before the fork.

**Haskell does:** a `GenTx` under index 7 is decoded by Dijkstra's decoder at version 12. `matchTx` then writes it back with Dijkstra's `toCBOR`, always `[body, wits, aux / null]` (the flag is `OmitC`), and decodes those bytes with Conway's `fromCBOR` at version 9. The transaction reaches the Conway ledger when both decodes succeed; when the second fails the mempool answers `HardForkApplyTxErrWrongEra` (the oracle's `err_cbor` is `8282076844696a6b73747261820666436f6e776179`, stage `txMeasurePhase1`). At version 12 Dijkstra's decoder refuses some transactions Conway's accepts, and accepts some Conway's refuses:

| Rule | Where | Dijkstra (version 12) | Conway (version 9) | Haskell | Failure (the oracle's offset) |
|---|---|---|---|---|---|
| D1 | the legacy fourth item | only `true` | `true` or `false` | Dijkstra Tx.hs:152-175 | `` Value `false` not allowed for `isPhase2Valid` ``, after the flag; reported after the body's and the witnesses' failures |
| D2 | witness key 5 | the map form only | map or array | Alonzo TxWits.hs:566-576 | `List encoding of redeemers not supported starting with PV 12`, at the array's head |
| D3 | witness key 0 | no duplicate `WitVKey` (key hash, then signature hash) | duplicates merged | Alonzo TxWits.hs:630-640; WitVKey.hs:71-81 | `Final number of elements: N does not match the total count that was decoded: M`, after the list |
| D4 | witness key 2 | no duplicate by `bootstrapWitKeyHash` (key, chain code, attributes: a different signature is still a duplicate) | merged | Bootstrap.hs:115-116, 158-191 | as D3 |
| D5 | witness key 1 | no duplicate native script (hash of the original bytes) | merged | Alonzo TxWits.hs:700-702; Annotated.hs:249-275 | `DecoderErrorCustom "Annotator" "Duplicates found, expected no duplicates"`, after the whole decode |
| D6 | witness key 4 | no duplicate datum (`hashData` of the original bytes) | merged | Alonzo TxWits.hs:343-362 | as D5 |
| D7 | a bootstrap witness's chain code | 32 bytes | any length | Bootstrap.hs:79-85 | `ChainCode is expected to be 32 bytes in size`, after the chain code |
| D8 | certificate tags 0 and 1 | refused | accepted | Dijkstra TxCert.hs:239-241 | `Certificates without deposits are no longer supported`, after the tag |
| D9 | a `[coin, multi-asset]` value (outputs, collateral return) | the multi-asset map non-empty | may be empty | Mary Value.hs:331-348 | `Empty Assets are not allowed`, after the map |
| D10 | every `BoundedRatio`: pool margin, `PParamsUpdate` keys 9, 10, 11, 19, 25, 26, 33, the committee threshold | `decodeIntegralRational @Word64`: each component a `Word64` | `decodeRationalWithTag`: any `Integer` (negative, bignum), then reduced and bounded | BaseTypes.hs:417-428; DecCBOR.hs:271-280 | `expected word`, at the component |
| A1, A2 | body key 14 | may be empty; guards may be credentials | non-empty key hashes | Dijkstra TxBody.hs | none in Dijkstra (Conway: `'Required Signer Hashes' must be non-empty`, `expected bytes`) |
| A3-A9 | body keys 23-27, witness key 8 and auxiliary-data key 5 (PlutusV4), native-script tag 6, reference-script tag 4, redeemer purpose 6, `PParamsUpdate` keys 34-56 | decoded | refused | the Dijkstra decoders | none in Dijkstra |
| A10-A13 | hard-fork major version 13, indefinite-length byte and text strings, indefinite tuples, a pool BLS key or null after the VRF key | decoded | refused | DecCBOR.hs:295-310; StakePool.hs:731-757 | none in Dijkstra |

The rest is the same at both versions (checked in the sources): outputs, datums, scripts, auxiliary-data forms, governance records, certificates 2-4 and 7 onwards, the set and `OSet` duplicate rules, body sparse-keyed semantics and the mint (an empty mint is refused by both, with different texts).

**Delta:** vibe's codec (`vibe.cardano.ledger.eras.dijkstra.tx`, registered at index 7) reads the envelope as `decodeDijkstraTopTx` does at version 12, decodes Dijkstra's re-encoding with Conway's decoder (`matchTx`'s `de`), then checks D1 to D10 over the original bytes in Haskell's order (the body and the witnesses in byte order, then D1, then D5 and D6). Where Conway's decoder accepts, vibe gives Haskell's verdict, TxId, re-encoding and offset (or the annotator's text). Where it refuses, vibe refuses at decode, including the A rules that Dijkstra decodes: Haskell decodes the `GenTx` and answers `WrongEra` from the mempool instead (`matchTx` fails in `txMeasurePhase1`, `vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Mempool.hs:357-362`). This residual is a different outcome with the same verdict on the transaction: a decode failure where Haskell replies. Blocks and headers of the era stay `UnsupportedEra`.

**Implications:** a transaction under index 7 has Haskell's fate on a Conway ledger: accepted, refused by the ledger with the same `err_cbor`, or refused. For a residual transaction the session differs, though the transaction is refused either way. vibe's decode failure is a codec error, which ends the connection, where Haskell decodes it and its mempool refuses it: N2C local tx-submission answers `MsgRejectTx` with `WrongEra`, and N2N tx-submission drops it. This applies once those paths decode with `decode_gentx` (M7.6, M7.8.7, M7.8.10). Evidence, all from the 11.2.4 ledger oracle (`python -m vibe.tools.oracle.dijkstra_gentx_vectors`, tests in `packages/vibe-cardano/tests/serialization/test_dijkstra_gentx.py`):

- 2525 transactions, each decoded as kind `tx` at version 12, as N2N and N2C `GenTx` at index 7, and as Conway (version 9) after Dijkstra's re-encoding. They are 139 probes (each rule and its control in both forms, several rules at once, the version-12 envelope), the 953 transactions Haskell's Conway decoder accepts in `conway_tx.oracle.jsonl` in the four-item and the three-item form (1906 rows), and 480 rules planted in them.
- vibe agrees on 2480 of them: 1543 accepted with Haskell's TxId and re-encoding, 926 refused at Haskell's offset, and 11 refused by Conway's decoder in both. No row inherits a Conway-decoder disagreement any more: the 50 rows of Plutus data nested past 400 levels agree since the repin onto pycardano fork main 796d8a8 (VNODE-686), and the 2 indefinite-length vkey rows since M7.1.4e. The other 45 rows are the residual: on each Haskell's Dijkstra decoder accepts, Conway's refuses the re-encoding, and Haskell answers `WrongEra`, where vibe refuses at decode. They are 8 probes (empty guards, a credential guard, an indefinite-length vkey, native-script tag 6, each in both forms) and 37 planted empty guards sets.
- The devnet's 500 transactions were applied under index 7 to the Conway devnet snapshot, with 50 `WrongEra` and 50 decode-refused variants (600 rows). Each answer equals the one for Haskell's re-encoding applied as Conway (218 accepted, 275 refused by the ledger with the same `err_cbor`), and the final states have equal digests. 49 of the 50 `WrongEra` variants (an empty guards set) are residual: Haskell answers `WrongEra` in `txMeasurePhase1` and vibe refuses at decode. The 50th is refused by Haskell's own Dijkstra decode, as by vibe's.
- **Compared case by case since M7.1.13c** (gap G5 of the 2026-12-29 conformance audit). Until then `test_dijkstra_gentx.py` counted the residual (at least 30 planted rows and 40 `apply_tx` rows) and passed. Now each of the 45 decode rows and 49 `apply_tx` rows is its own case asserting Haskell's outcome: the `GenTx` decodes with Haskell's TxId and re-encoding, and `rematch_gentx` to Conway fails, which is `WrongEra`. The rows are chosen from Haskell's answers alone, and each is a registered strict xfail in `tests/conformance/divergences/serialization.toml` (BHFC-13, upgrade track VNODE-598) that fails only with "vibe refuses at decode where Haskell decodes and answers WrongEra". So a row that vibe starts decoding XPASSes and fails the run, and any other change in vibe's answer is a plain failure.
- 11 planted bugs are each caught: one for each of D1, D2, D3-D4, D5-D6, D7, D8, D9 and D10, Conway's decode skipped, the flag written back, and the witnesses checked before the body.

The cardano-ledger Dijkstra `golden/tx.cbor` holds Dijkstra-only content (23 body keys, a PlutusV4 script), so it is in the residual, and its golden stays an upgrade-track xfail.

**Status:** decode-only port (m7.1.13b, VNODE-720). The full Dijkstra decoder, and the residual with it, is the upgrade track's (VNODE-598).

**Discovered during:** M7.1.13b dijkstra-gentx

---

## Serialization — witness sets: `WitVKey`, `BootstrapWitness` and the native scripts decode as Haskell decodes them (LTX-3, CRYPTO-14)

**Spec reference:** Conway CDDL `transaction_witness_set`, `vkeywitness = [vkey, signature]` (`vkey = bytes .size 32`, `signature = bytes .size 64`), `bootstrap_witness = [public_key, signature, chain_code, attributes]` (`chain_code = bytes .size 32`) (`vendor/cardano-ledger/eras/conway/impl/cddl/data/conway.cddl`). Haskell: `DecCBOR (Annotator (AlonzoTxWitsRaw era))` (`eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxWits.hs:619-721`), `DecCBOR (WitVKey kr)` (`libs/cardano-ledger-core/src/Cardano/Ledger/Keys/WitVKey.hs:106-110`), `DecCBOR BootstrapWitness` and `DecCBOR ChainCode` (`Keys/Bootstrap.hs:79-113`), `decodeFixedSized` for Ed25519 keys and signatures (cardano-base c42ce806, `cardano-crypto-class/src/Cardano/Crypto/DSIGN/Ed25519.hs:356-375`), `decodeByteArray` (`libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:1379-1385`).

**Era:** Conway (decoded at protocol versions 9 to 11)

**Spec says:** a vkey is 32 bytes, a signature 64, a chain code 32.

**Haskell does:**

- `WitVKey` is a 2-field record (definite or indefinite) of two `decodeFixedSized` byte strings: any other length is `PinnedSizedBytes N: wrong length`, a 3-element or 1-element record is refused, and an indefinite-length byte string is refused (`expected bytes`).
- `BootstrapWitness` is a 4-field record: the key and signature as above, then the chain code and the attributes as `ByteArray`s (`decodeByteArray`: definite only below version 12). The chain code's 32-byte check starts at version 12, so at 9 to 11 a 31-, 33- or 0-byte chain code is accepted. The attributes are never decoded: bytes that are not CBOR are accepted.
- The vkey and bootstrap sets are `addrWitsSetDecoder`: an optional tag 258, non-empty from version 9, duplicates collapsed until 12. The redeemers refuse an empty map or list from 9 and a mix of the list and map forms; repeated datums and repeated redeemer pointers are accepted until 12.
- One Ed25519 implementation, libsodium's, behind `Ed25519DSIGN`. A wrong-length key or signature never reaches verification: it is a decode failure.

**Delta:** the pycardano fork decodes the witness set (design D-I3) and already has the fixed sizes: `decode_conway_tx` refuses the 63- and 65-byte signatures, the 31- and 33-byte keys and the 3-element `WitVKey` as Haskell does. The pinned fork takes the fixed-size fields as indefinite-length byte strings (fixed on fork main by PR #19, not yet repinned) and the native scripts' out-of-range integers (previous entry). M7.1.10b adds vibe's own decoders over the original bytes for witness keys 0, 1 and 2 (`tx_wits.check_tx_wits`: `WitVKey` and `BootstrapWitness` records with `decode_fixed_sized` and `decode_byte_array`, the native scripts with `dec_timelock`), the auxiliary data's scripts and the reference scripts. The heads those walkers read are read as Haskell reads them, so a tag 28, 256 or 55799 around the witness set or the auxiliary data (which cbor2 resolves or drops) is now refused too.

LTX-3 accounting (the review probed a 63-byte signature, a 31-byte vkey, a 3-element `WitVKey`, empty certificates and withdrawals, donation 0, duplicate inputs, a missing fee and a 5-element transaction, all accepted at commit `20f9a80`):

| Probe | Haskell | Closed by |
|---|---|---|
| 63-byte signature, 31-byte vkey, empty vkey set | refuse | M7.1.11 (`decode_conway_tx` through the fork's `WitVKey`) |
| empty certificates, empty withdrawals, donation 0, duplicate input, missing fee, 5-element tx | refuse | M7.1.11 (the body and tx records) |
| 3-element and 1-element `WitVKey`, 33-byte vkey, 65-byte signature, empty key or signature | refuse | M7.1.10b oracle rows (the fork already agreed) |
| key, signature, chain code or attributes in indefinite chunks (`WitVKey`, `BootstrapWitness`) | refuse | M7.1.10b (`check_tx_wits`) |
| bootstrap: key or signature of the wrong size, 3 or 5 fields, chain code or attributes not bytes, empty set | refuse | M7.1.10b oracle rows (the fork already agreed) |
| bootstrap: chain code of 0, 31 or 33 bytes, attributes not CBOR | accept | M7.1.10b oracle rows (the fork already agreed) |
| native script `RequireMOf` outside `Int`, slot negative or a bignum, in all five places | refuse | M7.1.10b (`dec_timelock` wired in) |
| native script nested 2000 or 15,000 deep, in all five places | accept | held off: the pycardano fork (previous entry) |
| empty redeemer map or list, list holding a map entry, map holding a list entry, empty datum set | refuse | M7.1.10b oracle rows and M7.1.10a's 43 Conway rows, through `decode_conway_tx` |
| duplicate datum, duplicate redeemer pointer, duplicate vkey or bootstrap witness | accept | same |
| reference script under tag 24 with an 8-byte head (`db 00…18`): an out-of-range native script inside | refuse | wave K review of M7.1.10b: cborg's `decodeTag` reads any head width (`TypeTag64`); the walker skipped it, so vibe accepted |
| reference script whose tag 24 wraps indefinite-length bytes | refuse | wave K review of M7.1.10b: `decodeNestedCborBytes` = `decodeNestedCborTag >> decodeBytes`, definite below 12 (`libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding.hs:238-239`); the walker now reads the bytes with `decode_bytes`, so it no longer waits on the fork repin |

CRYPTO-14 accounting (the review found three Ed25519 backends and no fixed-size decode): every source file signs and verifies through `vibe.cardano.crypto.dsign` (PyNaCl on libsodium, held to the pinned IOG libsodium build by `tests/crypto/test_ed25519_differential.py`). `tests/crypto/test_single_ed25519_backend.py` scans every `packages/*/src` file: only `crypto/dsign.py` imports `nacl`, no file imports `cryptography`, `pysodium` or another Ed25519 library or pycardano's signing keys, and nothing else calls a `.sign` or `.verify` method; seven planted imports and calls are each caught. The fixed-size decode is the decoder's (the fork's `WitVKey` and `BootstrapWitness`, and `check_tx_wits`), so a wrong-length key or signature is a decode failure, as in Haskell.

**Implications:** the evidence is the `witness` group of `packages/vibe-cardano/tests/ledger/golden/conway_tx.oracle.jsonl` (113 rows asked of the pinned 11.2.4 oracle, image e4; the e3 image gives the same 1851 answers on the whole file; the wave K review added 6 reference-script head rows, 119 in all), `packages/vibe-cardano/tests/ledger/eras/conway/test_tx_wits.py`: 109 of the 119 rows agree in verdict, and on the accepted ones in TxId, re-encoding, size and auxiliary-data hash; the 10 deep-script rows are strict xfails. M7.1.10a's 43 Conway rows give the same tx verdict through `decode_conway_tx`. Ten mutants (each vibe-side check removed in turn: witness keys 0, 1 and 2, the auxiliary data, its Allegra form, its tag check, the reference scripts, the collateral return, the 8-byte tag head, the definite-bytes read) are each caught by a row. Offsets and texts of vibe's refusals are vibe's (`expected 32 bytes, got N` where Haskell says `PinnedSizedBytes 32: wrong length`): text only, held off with the other decoder texts.

**Status:** LTX-3 and CRYPTO-14 closed for Conway transactions by M7.1.10b (VNODE-715). The deep native scripts were fixed by the repin onto pycardano fork main 796d8a8 (fork PR #22; the entry "the pycardano fork's `NativeScript` takes out-of-range integers and stops at deep nesting"), and the real-chain `script_data_hash` sweep agrees on 184 of 184 preview transactions (wave R2; the script integrity entry above), so module M7.1.10 is complete (`docs/status/m7.1.10.toml`). The same checks run inside a block: the wave K integration wired `check_tx_wits` and the auxiliary-data walk into m7.1.12b's part decoders `decode_conway_tx_wits` and `decode_conway_tx_aux_data`, and `test_conway_block.py::test_block_parts_give_the_whole_transactions_verdict` holds the three parts to the whole transaction's verdict on every well-formed row of `conway_tx.oracle.jsonl`. M7.1.10c adds Haskell's own block-level verdicts: 148 `part-mutation` rows of `conway_block.oracle.jsonl` (these classes inside four real preview transactions), 124 agreeing and the 24 deep-script rows, strict xfails until that repin, agree too (the block-body entry, "The part checks inside a block"). Pre-Conway witness sets are M7.1.15a's (its native scripts: the wave K review).

**Discovered during:** M7.1.10b txwits (VNODE-715), the witness-set differential against the 11.2.4 ledger oracle.
