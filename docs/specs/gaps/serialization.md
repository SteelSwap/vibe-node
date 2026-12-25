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

**Status:** being replaced (B1, B2). The network codecs' `cbor2pure` and the duplicate readers were previously undocumented. Module 1.1c puts the token layer of `vibe.cardano.binary` on the fork's `CBORTokenReader` (35 MB/s on a 70 KB mainnet block, up from 30 MB/s) and makes the fork the only CBOR library: `cbor2pure` is removed, the legacy modules use `legacy_cbor` (checked against the deployed node's runtime behaviour, `cbor2pure` as patched by pycardano, with each behaviour change listed in the audit), and pycardano and uplc come from forks on cbor2 6. The duplicate readers are gone: the Plutus `Data` reader is the uplc fork's `uplc.data_codec` (m7.5.2b), imported only through `vibe.cardano.core_types`, and the interim `ledger/core/_cbor.py` reader and byte encoders, the last duplicate reader, were deleted (VNODE-625). The base types, `Coin`, `ExUnits`/`Prices`, the Conway `PParams`, the governance leaf codecs and the hard-fork history, telescope and Praos state encoders now read through `vibe.cardano.binary`'s `VersionedDecoder` and write through its `Encoder`, with every golden unchanged; `tests/binary/test_forbidden_imports.py` keeps the file deleted and unimported. One duplicate encoder remains: the ledger-state `Enc` in `ledger/core/_encoder.py`, which moves onto `binary/encoder.py` once #208 (which adds more `Enc` users) merges. See the [dependency audit](../../reference/dependency-audit.md#cbor2-6x-fork).

**Discovered during:** M7 kept-divergence review (2026-12-21)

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

**Status:** kept, documented here (VNODE-624 found it).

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

**Delta:** `vibe.cardano.serialization.cardano_block` decodes the envelope with the same acceptance rules, labels and errors (`CardanoBlock`, `decodeNS`, `DecodeDisk GenDepPair`, `decodeDiskDepIx ByronBlock`, "trailing bytes in CBOR-in-CBOR", "expected tag 24 (CBOR-in-CBOR)"), and keeps the era block or header as a slice of the original bytes. Next to these envelope-only codecs, the `*_strict` codecs (`decode_disk_block_strict`, `decode_n2n_block_strict`, `decode_n2c_block_strict`, `decode_n2n_header_strict`) are Haskell's decoders in full: they run the era decoder from a per-era registry filled by the era modules, at the era's `eraProtVerLow`, where Haskell runs it (in place on disk, inside `fromSerialised` for tag 24), so error offsets and the "trailing bytes in CBOR-in-CBOR" check are Haskell's. Two things follow: (1) until an era's decoder is registered, the envelope-only codecs accept an envelope with a broken era payload, and the strict codecs raise an error that names the owning module; (2) once an era module registers a decoder, the strict codecs give Haskell's verdict without changes to this module (a test registers one-item header decoders and the 4 era-layer header rows then pass). `encode_disk_block` writes what Haskell writes: a Shelley-based era block gets a canonical list head over its original items, so a block received with a non-shortest or indefinite era list head (accepted by Haskell's `decodeRecordNamed "Block"`) is stored and sent on as Haskell would, and `binary_block_info` gives the header offset 3 in those bytes. The brief's separate `header_envelope.py` is not created: the header envelope lives in `cardano_block.py`, the contract module every consumer already imports, and the contract field `CardanoBlock.block` became `raw: bytes`.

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

**Delta:** `vibe.cardano.ledger.eras.{shelley,alonzo}.block_body` decode the segments, the aux-data and IsValid index checks and the body/witness count with Haskell's acceptance, order, offsets and texts (202 frozen 11.2.4 oracle rows), but each transaction part is only checked to be one well-formed CBOR item and kept as its slice (`SegWitTx`, `AlonzoSegWitTx`). The strict codec registration (`vibe.cardano.ledger.eras.block.register_block_decoders`) passes each part to the era's `TxPartDecoders`; until the Conway decoders (m7.1.12b) and the Shelley to Babbage ones (m7.1.15) are registered there, the first part raises `NotImplementedError` naming that module, so the strict codec never accepts a transaction Haskell would reject. A body with no transactions decodes in full.

**Implications:** the body hash and size, which storage (M7.2.2, M7.2.7) and `blockMatchesHeader` (M7.3.8c) need, are exact today for every Shelley-based era: they are computed from the original segment bytes and equal the header's on all 892 Haskell-adopted fixture blocks. Anything that needs the typed transactions waits on 1.12b and 1.15. Nothing calls these decoders on a live path.

**Status:** open; the Conway half is owned by m7.1.12b (VNODE-534), the Shelley to Babbage half by m7.1.15.

**Discovered during:** M7.1.12a (block-body-segments)

## Serialization — an IsValid list that is in range but unsorted or repeated decodes, and Haskell throws only when it builds the transactions

**Spec reference:** Haskell: `alignedValidFlags` (`vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:277-291`) and the decoder's range check (I:233-238); containers `Data.Sequence.replicate`.

**Era:** Alonzo to Conway

**Spec says:** `invalid_transactions = [* transaction_index]`, with no order or uniqueness rule.

**Haskell does:** the decoder checks only that every index is in `0 .. n - 1`. The validity flags are built lazily by `alignedValidFlags`, which replicates `x - prev - 1` valid flags before each index; for an index list that is not strictly ascending that count is negative and `Seq.replicate` calls `error "replicate takes a nonnegative integer argument"`. The 11.2.4 oracle shows it: rows `*/is_valid_duplicate` (`[0, 0]`) and `*/is_valid_unsorted` (`[1, 0]`) come back as that exception, not as a decoder failure (`packages/vibe-cardano/tests/ledger/eras/golden/block_body.oracle.jsonl`).

**Delta:** none in behaviour: `decode_alonzo_block_body` accepts the block and keeps the indices; `AlonzoBlockBody.txs()` (the transactions with their flags) raises `AlignedValidFlagsError` where Haskell's `error` is thrown. The body hash and size do not depend on it. Haskell's consensus block is strict all the way down (`ShelleyBlock`'s fields, `vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:158-161`; `SL.Block`'s, `vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Block.hs:51-54`; `abbTxs`, I:80), so a block value with such a body never exists and no check on it (`getHeader`, `blockMatchesHeader`, `verifyBlockIntegrity`) answers. The 11.2.4 oracle's `disk-block` decode (`decodeDisk`, as the ChainDB decodes) throws the same exception for these rows. M7.3.8c's `mk_shelley_block` therefore builds the flags too and raises `AlignedValidFlagsError`, instead of letting `block_matches_header` and `verify_block_integrity` return a verdict Haskell never gives.

**Implications:** wherever Haskell would force such a block (opening the ImmutableDB or VolatileDB with block validation, M7.2.2 and M7.2.7; applying it in BBODY, M7.4.22; the receive path, M7.7.9), vibe must reproduce what that exception does to the Haskell node at that point, not invent a validation failure. That is for those modules to measure against the oracle or the devnet.

**Status:** kept (Haskell's behaviour), documented here; the downstream effect is owned by M7.2.2, M7.2.7, M7.4.22 and M7.7.9.

**Discovered during:** M7.1.12a (block-body-segments), the 11.2.4 ledger-oracle table

---

## Serialization — cardano-ledger-binary failure messages are worded differently from Haskell's

**Spec reference:** none (failure text is not specified). Haskell: cardano-binary `Cardano.Binary.FromCBOR` (`DecoderError`, its `Buildable` instance at FromCBOR.hs:131-183, `cborError` at FromCBOR.hs:639-640), which most cardano-ledger-binary 1.10.1.0 checks fail through; the checks that `fail` with their own text: cardano-binary `Cardano.Binary.FixedSizeCodec.guardFixedSized` (FixedSizeCodec.hs:31-49, behind cardano-ledger-binary's `decodeFixedSized`, which decodes keys, signatures and hashes) and cardano-ledger-binary `decodeSparseKeyed` (Decoder.hs:1236-1250).

**Era:** all

**Spec says:** nothing. RFC 8949 and the CDDL say which bytes are valid, not how a decoder reports invalid ones.

**Haskell does:** most cardano-ledger-binary checks that fail (a negative `Natural`, a zero denominator, a record or sum of the wrong size, an unknown `Either` tag, an unsorted set or map at version 1, bytes left inside nested CBOR) call `cborError`, which renders the `DecoderError` with `Buildable` and fails cborg with that text; a few `fail` with their own text: a fixed-size byte string of the wrong length (`<type>: wrong length, expected N bytes but got M`, the type being, for example, a verification key or signature) and a missing sparse field. The 11.2.4 ledger oracle (`decode_primitive`) answers, for example, `DeserialiseFailure 1 "An error occured while decoding Natural.\nError: got a negative number"`, `DeserialiseFailure 3 "Size mismatch when decoding Record R.\nExpected 3, but found 2."`, `DeserialiseFailure 6 "Canonicity violation while decoding Set"` and `DeserialiseFailure 2 "Fixed2: wrong length, expected 2 bytes but got 1"`. The leftover message keeps Haskell's literal `./n` (FromCBOR.hs:161).

**Delta:** vibe's `vibe.cardano.binary` decoders give the same verdict and fail at the same byte offset on every row of the frozen oracle table, but word their own failures differently: `Natural: got a negative number`, `Record R: expected size 3, got 2`, `Set`. Measured on `packages/vibe-cardano/tests/binary/golden/primitive_decoders.oracle.jsonl` (2026-12-24): of the 141 `DeserialiseFailure` rows that come from decoders other than the cborg primitives, 60 have Haskell's text and 81 (23 cases, 11 decoders) do not. `test_decoder_oracle.py::test_failure_offset_and_message_match_oracle` compares the whole text only for the cborg primitives and the offset alone for the rest, so these rows pass and have no divergence-registry entry.

**Implications:** no accept or reject verdict and no offset depends on it. It matters wherever the text of a decoder error leaves the node or is compared with Haskell's. The fix is to port the `Buildable DecoderError` rendering and compare the whole text for every decoder in that test. Until then the binary decoder (m7.1.1) stays *merged*, not *Haskell-verified*.

**Status:** open; owned by the binary decoder (module 1.1, `binary/decoding.py`).

**Discovered during:** M7 docs bookkeeping, the review of m7.1.1's verification evidence (2026-12-24)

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
