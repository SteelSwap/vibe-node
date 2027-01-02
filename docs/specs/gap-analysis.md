# Gap Analysis

## The Spec Is the Ideal. The Code Is the Reality. The Gap Is the Delta.

Cardano has formal specifications — mathematical descriptions of how the system should work. The Haskell node is the implementation — how it actually works. These don't always agree.

This section documents every divergence we discover, published like errata in a scientific publication. Where the spec says one thing and the Haskell node does another, we record it: what, where, why it matters, and how it affects our implementation.

## Haskell-Fidelity Review (2026-12-20)

The gap documents below compare the specs with the Haskell node. A second, separate question is how far **vibe-node** is from the Haskell node. The [Haskell-fidelity review](../development/haskell-fidelity-review.md) answers it: 289 verified findings against cardano-node 11.2.4. The [M7 rework plan](../development/rework-plan.md) maps each finding to the module that repairs it. Spec-vs-Haskell divergences that turn up during the rework are still recorded here, in the format below.

## Per-Subsystem Gap Documents

The full gap analysis is split by subsystem — see [gaps/index.md](gaps/index.md) for the complete list of 376 critical gaps with per-gap status tracking.

## Data Sources

- **Knowledge base**: 1,493 spec-vs-Haskell gaps in the `gap_analysis` PostgreSQL table
- **Code audit**: M6.10 agents cross-referenced 376 critical gaps against our Python code
- **Devnet testing**: Block acceptance verification at 0.1s–1.0s slot times (M6.13)

## Aggregate Results

| Subsystem | Critical Gaps | MISSING | PARTIAL | ADDRESSED | WRONG | N/A |
|-----------|-------------|---------|---------|-----------|-------|-----|
| Ledger+Mempool | 114 | 68 | 34 | 6 | 0 | 6 |
| Consensus | 73 | 48 | 8 | 1 | 0 | 16 |
| Networking | 73 | 14 | 5 | 2 | 0 | 52† |
| Plutus | 34 | 17 | 8 | 9 | 0 | 0 |
| Storage | 28 | 17 | 7 | 0 | 1 | 3 |
| Serialization | 26 | 18 | 5 | 3 | 0 | 0 |
| **Total** | **348** | **182** | **67** | **21** | **1** | **77** |

†52 networking N/A = gaps miscategorized in DB (actually ledger/governance gaps)

**Of 348 critical gaps: 182 MISSING (52%), 67 PARTIAL (19%), 21 ADDRESSED (6%), 1 WRONG, 77 N/A (22%)**

---

## Priority 1: Block Production Correctness

These gaps cause our forged blocks to be structurally wrong. They work on devnet (empty blocks, same CBOR library) but will fail with real transactions.

### Body hash uses wrong algorithm
**Status:** FIXED (M7.1.12a for received and stored blocks; M7.8.8a for forged blocks)
**Was:** `forge/block.py` — `blake2b(body_cbor)` (simple hash of entire body)
**Haskell:** `hashShelleySegWits` — merkle bonsai: `hash(hash(tx_bodies) || hash(witnesses) || hash(aux_data))` (3 parts for Shelley-Mary, 4 for Alonzo+)
**Now:** `hash_shelley_seg_wits` / `hash_alonzo_seg_wits` (`ledger/eras/{shelley,alonzo}/block_body.py`) over the segments' original bytes; equal to the header's body hash on all 892 Haskell-adopted fixture blocks and the ledger goldens. From M7.1.12b (commit 96eebfed) the hash also holds on Conway bodies decoded with typed transaction parts (460 fixture blocks, the three `Block_Conway` goldens), and `AlonzoBlockBody.from_txs` over the typed `ConwayTx` values gives the same hash for the 434 bodies with definite segments. The M7.1.12 C2 gate (wave R) checks it on every block of the preview history: 3,558,963 Alonzo, Babbage and Conway blocks of a Haskell-written ImmutableDB, decoded with every era's typed transaction parts, all pass `verify_block_integrity` (`tests/conformance/vectors/serialization/preview-history/summary.json`). Since M7.8.8a the forge hashes the body `mk_alonzo_block_body` builds (`hashBlockBody`), and the hand-built body is gone.

### Re-serialized CBOR for hash computation
**Status:** FIXED for block bodies (M7.1.12a, commit 094fc668); the legacy decoder is deleted by M7.1.14
**Was:** `serialization/block.py` — re-encodes via `cbor2.dumps()` then hashes
**Haskell:** Preserves original bytes via `MemoBytes`/`Annotator` pattern
**Now:** the body decoders take each segment's bytes with `with_slice` and hash those; nothing is re-encoded. 26 of the 460 adopted Conway blocks in the fixture spell their segments with indefinite lengths, which a re-encoding would change. `serialization/block.py` has no remaining role in the body hash and goes with M7.1.14. M7.1.12b (commit 96eebfed) keeps it so with typed Conway parts: each part is decoded from its own slice and keeps its original bytes (`MemoBytes`), the TxId is the hash of the body's original bytes (418 fixture TxIds equal the 11.2.4 oracle's), and `from_txs` splices the parts' original bytes back in (`originalBytes . view bodyTxL`), never a re-encoding. Over the whole preview history (M7.1.12 C2 gate, wave R) every block re-encodes to the bytes Haskell wrote, and every one of the 5,889,774 transactions keeps its parts' original bytes; the TxId listing's normal form is frozen per era, and 7,434 sampled TxIds equal the 11.2.4 oracle's.

### Forged block body not segregated
**Status:** FIXED (M7.8.8a for the Praos eras; M7.8.8b for the TPraos eras)
**Was:** `forge/block.py` `_build_block_body` — built 4 arrays but tx_bodies held whole transactions instead of their bodies; witnesses always empty
**Haskell:** `forgeShelleyBlock` builds the body with `mkBasicBlockBody & txSeqBlockBodyL .~ txs`, the `AlonzoBlockBody` pattern (`[tx_bodies, witnesses, aux_data_map, invalid_txs]`, cardano-ledger `Alonzo/BlockBody/Internal.hs:126-160`)
**Now:** `forge.block.forge_shelley_block` builds it with `mk_alonzo_block_body` over `AlonzoSegWitTx.from_tx_bytes`; re-forging 434 Haskell-written preview Conway blocks from their own transactions gives their exact disk bytes (`tests/forge/test_forge_shelley_block_golden.py`). M7.1.12b (commit 96eebfed) adds `AlonzoBlockBody.from_txs` over typed `ConwayTx` values (`ConwayTx.seg_wit_tx`), which reproduces the Haskell-written fixture bodies the same way (the forge does not call it yet; it builds from the transactions' bytes). Since M7.8.8b the Shelley, Allegra and Mary forges build the three-segment `ShelleyBlockBody` (`mk_shelley_block_body` over `SegWitTx.from_tx_bytes`) and Alonzo the `AlonzoBlockBody`; the four consensus golden TPraos blocks' bodies and 432 Haskell-written preview Alonzo blocks come out byte for byte (`tests/forge/test_forge_tpraos_golden.py`).

### Era tag wrapper missing on forged blocks
**Status:** FIXED (M7.8.8a)
**Was:** `forge_block` spliced the Conway tag 7 in front of the block bytes by hand and the forge loop tagged every fragment entry Conway
**Haskell:** `hardForkForgeBlock` returns a `HardForkBlock` of the ticked ledger's era, written with `encodeDiskHfcBlock` (`prependTag`, `Cardano/Node.hs:159-180`)
**Now:** `consensus.hardfork.combinator.forging` dispatches to the current era's `BlockForging`; the disk block is `encode_disk_block` of the era's block, and the forge loop tags the entry with the forged block's era. The forge loop still reads the era from its tip (block-production gap "the interim forge adapter takes the era from the tip"), until M7.8.15.

---

## Priority 2: Chain Selection Correctness

### No candidate chain construction from successor map
**Status:** MISSING (Storage)
**Our code:** `chaindb.py` `add_block` — compares new block vs tip only
**Haskell:** `ChainSel.chainSelectionForBlock` constructs ALL maximal candidates from VolatileDB successor map
**Impact:** Multi-block forks arriving out of order are never re-evaluated.

### No ledger validation in chain selection
**Status:** MISSING (Storage)
**Our code:** Compares block numbers, then the Praos chain order (`comparePraos`, since m7.3.5); no ledger validation
**Haskell:** Validates candidate chains against ExtLedgerState before adoption
**Impact:** Can adopt chains containing invalid blocks.

### VolatileDB GC uses <= instead of <
**Status:** WRONG (Storage)
**Our code:** `volatile.py:314` — `slot <= immutable_tip_slot`
**Haskell:** `slot < gcSlot` (strict less-than, avoids EBB issues)
**Impact:** Could GC blocks still needed during immutable promotion.

---

## Priority 3: Ledger State (Epoch Boundary)

Entire epoch boundary subsystem is missing:

| Component | Status | Impact |
|-----------|--------|--------|
| NEWEPOCH transition | MISSING | No epoch boundary processing |
| TICK/RUPD transitions | MISSING | No reward calculation trigger |
| Reward pulsing | MISSING | No incremental reward computation |
| MIR transitions | MISSING | No reserves/treasury moves |
| POOLREAP | MISSING | No pool retirement at epoch boundary |
| NEWPP | MISSING | No protocol parameter updates |
| Eta/monetary expansion | MISSING | No inflation calculation |
| Stake snapshots (SNAP) | MISSING | No proper SnapShot type |

---

## Priority 4: Plutus Script Context

### PlutusV1/V2 TxInfo and ScriptContext
**Status:** ADDRESSED for Conway and Babbage (M7.5.9a, Plane VNODE-555)
**Our code:** the ledger translation ported from cardano-ledger: `ledger/core/plutus/tx_info.py` (`Cardano.Ledger.Plutus.TxInfo`), `ledger/eras/alonzo/plutus/{context,tx_info}.py`, `ledger/eras/babbage/tx_info.py`, `ledger/eras/conway/tx_info_v1v2.py`, over the facade's `ledger_api_v1`/`ledger_api_v2` types (the uplc fork's PlutusLedgerApi.V1/V2). The old `TxInfoBuilder.build_v1`/`build_v2` are deleted.
**Haskell:** `toPlutusTxInfo` of the V1/V2 instances (Babbage/TxInfo.hs:353-427, Conway/TxInfo.hs:419-494)
**Evidence:** all 74 Conway and the 10 decodable Babbage PlutusV1/V2 `translations.cbor` instances byte-identical to the 11.2.4 oracle's `toData`; the V1 restrictions (reference inputs, reference scripts, inline datums, Byron addresses, Conway-only fields) give Haskell's `ContextError` in Haskell's order on 665 cases; 924 vibe-built and mutated contexts get plutus-ledger-api's `fromData` verdict. Details: [Plutus gaps, script context](gaps/plutus.md#script-context-m759a-plutusv1v2-translation).
**Open:** the Alonzo/Babbage `EraPlutusContext` instances (M7.5.11), wiring into UTXOS (M7.4.9b), pre-Conway genesis-delegation and MIR certificates (M7.1.15).

### PlutusV3 TxInfo and ScriptContext
**Status:** ADDRESSED for Conway (M7.5.9b, Plane VNODE-564; closes PLU-11 and PLU-12 with M7.5.9a)
**Our code:** `ledger/eras/conway/tx_info_v3.py` (the V3 half of `Cardano.Ledger.Conway.TxInfo`) behind the contract `ledger/eras/conway/tx_info.py`, over the facade's `ledger_api_v3` types (the uplc fork's PlutusLedgerApi.V3, uplc#22). The old `plutus/context.py` (`build_v3`, `build_script_context_v3`, which used V1/V2's `ScriptPurpose`) is deleted.
**Haskell:** `toPlutusTxInfo` of the V3 instance (Conway/TxInfo.hs:497-543), `toPlutusV3Args` (:742-767), `scriptPurposeToScriptInfo` (:769-777): the `ScriptInfo` has 6 constructors and `SpendingScript` carries the datum
**Evidence:** all 26 PlutusV3 `translations.cbor` instances byte-identical to the 11.2.4 oracle's `toData`, so all 100 Conway instances now match; seven mutants fail goldens; 439 vibe-built and mutated V3 contexts get plutus-ledger-api's `fromData` verdict; the PV 11 disjointness rule is pinned against the Haskell source, and its verdict is checked live through `applyTx` (M7.5.10). Details: [Plutus gaps, script context](gaps/plutus.md#script-context-m759b-plutusv3-translation).
**Open:** the live `ContextError` check (an oracle operation, VNODE-564; M7.5.10's derived-snapshot fixture can now reach it through `applyTx`, as its `BadTranslation` case does) and the live devnet battery (M7.0.6 with M7.5.10); the `ContextError` CBOR encoder (M7.8.10).

### V2/V3 TxOut missing 4th field
**Status:** ADDRESSED (M7.5.9a: `transTxOutV2` gives the `OutputDatum` sum and the reference-script hash; M7.5.9b: V3 reuses it, `transTxInInfoV3`, Conway/TxInfo.hs:359-373)
**Haskell:** V2+ has 4 fields: Address, Value, OutputDatum (3-constructor sum), Maybe ScriptHash

### Reference script collection not implemented
**Status:** ADDRESSED for phase 2 (M7.5.10); phase 1 is S4's
**Our code:** `get_babbage_scripts_provided` in `ledger/eras/alonzo/plutus/collect.py`: the reference scripts of the spending and reference inputs' outputs, and the witness scripts (`getBabbageScriptsProvided`, Babbage/UTxO.hs). UTXOW's own use of the scripts provided (missing or extra scripts) is the ledger rules' (S4).

### Phase-2 evaluation (collect and evaluate)
**Status:** ADDRESSED for Conway, not wired (M7.5.10, Plane VNODE-571; closes CRYPTO-17 and PLU-15)
**Our code:** `ledger/eras/alonzo/plutus/collect.py` (`collectPlutusScriptsWithContext`, `getConwayScriptsNeeded`, `evalPlutusScripts`, `ConwayPlutusEvaluator`) over `ledger/core/plutus/evaluate.py` (`evaluatePlutusWithContext`, `runPlutusScript`, the `PlutusWithContext` CBOR, `CollectError`). The old `vibe.cardano.plutus` evaluator is deleted.
**Haskell:** Alonzo/Plutus/Evaluate.hs:83-206, Conway/UTxO.hs:62-105, cardano-ledger-core Plutus/Evaluate.hs
**Evidence:** 52 transactions through the 11.2.4 node's `applyTx` on a derived devnet snapshot (witness and reference scripts, spending, minting and certifying): every verdict, every `CollectErrors` list, every `PlutusFailure` blob (byte-equal) and its text header agree. 15 negative cost-model runs give Haskell's budgets. Details: [subsystem page](../development/subsystems/plutus.md#verification).
**Open:** wiring into UTXOS (M7.4.9b); the `pretty pwcArgs` text and the remaining `CollectError` payload encoders (M7.8.10); the live devnet battery (M7.0.6 with M7.5.10); a cost-model change through governance (oracle-op spec, VNODE-571).

---

## Priority 5: Networking

### Connection Manager / Peer Governor
**Status:** MISSING (14 gaps)
No formal ConnectionState machine (10 constructors), no inbound governor warm/hot/cold state management, no TerminatingState timeout handling, no per-protocol timeout enforcement.

### SDU Segmentation
**Status:** MISSING
Payloads > 12,288 bytes sent as single segments. Haskell splits at `sduSize`.

---

## Gaps Already Fixed (M6.13)

| Gap | Status |
|-----|--------|
| VRF leader value (blake2b_256("L" \|\| output)) | ADDRESSED (the threshold check is the exact `checkLeaderNatValue` since M7.3.6) |
| VRF nonce value (double-hashed "N" prefix) | ADDRESSED |
| 5-nonce model (evolving, candidate, lab, etc.) | ADDRESSED |
| Chain fragment (last k blocks in memory) | ADDRESSED |
| Follower state machine (fork switch rollback) | ADDRESSED |
| Nonce checkpoints (per-block snapshots) | ADDRESSED |
| STM consistency (atomic tip+nonce+stake reads) | **NOT ADDRESSED** (corrected 2026-12-21: `vibe.core.stm` allows torn reads; see [the runtime entry](#runtime-the-home-made-stm-vibecorestm-is-not-ghc-stm-and-is-being-replaced)) |

## Entries Found During the M7 Rework

### Serialization — Praos header lists must be definite-length below protocol version 12

**Spec reference:** Conway CDDL, `header = [header_body, body_signature]` and `header_body = [ ...10 fields ]` (`vendor/cardano-ledger/eras/conway/impl/cddl/data/conway.cddl:61-75`)
**Era:** Babbage, Conway (Praos headers decoded below protocol version 12); Dijkstra differs
**Spec says:** A CDDL array may be encoded with a definite or an indefinite length; nothing restricts header arrays to the definite form.
**Haskell does:** cardano-protocol 0.2.0.3 decodes `HeaderBody` and `HeaderRaw` with the `RecD` coder below version 12 (`vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs:207-248`). `decodeCount (RecD cn) n = decodeRecordNamed "RecD" (const n) (pure (n, cn))` (`vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Coders.hs:482`) runs the list-length check around a decoder that reads no fields, so an indefinite-length list fails with "Excess terms in array" and a wrong definite length fails with a size mismatch. From version 12 `decodeRecordNamed` wraps the field decoders, so indefinite-length lists are accepted; wrong lengths are still rejected. The node decodes every era's headers at that era's `eraProtVerLow` (`eraDecoder`, `vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:319-327`): 7 for Babbage, 9 for Conway, 12 for Dijkstra (`vendor/cardano-ledger/libs/cardano-ledger-core/internal/Cardano/Ledger/Internal/Definition/Era.hs:124,132,140`).
**Delta:** On Babbage and Conway chains Haskell rejects indefinite-length header and header-body lists that the CDDL allows; on Dijkstra it accepts them. Headers with 9 or 11 body fields, or 3 header elements, are rejected in every version.
**Implications:** vibe-node's header decoder must reject indefinite-length header lists at decoder versions below 12 and accept them from 12, and must pick the version from the era tag (`eraProtVerLow`), not from the protocol version in the header.
**Discovered during:** M7.0.8 (ledger oracle), verified with the oracle against the Conway example header at decoder versions 9 to 12 (`tests/conformance/test_ledger_oracle_decode.py::test_praos_header_list_length`). Confirmed for vibe's decoder in M7.1.5 (praos-headers): the 11.2.4 oracle's verdict and failure offset on 132 crafted rows at versions 7, 9 and 12 (`packages/vibe-cardano/tests/protocol/golden/praos_header.oracle.jsonl`) show that `RecD` matches the length at the list header, before any field, and that the OCert and the protocol version inside the body, being `CBORGroup`s (`groupRecord`), accept an indefinite list at every version. `vibe.cardano.protocol.praos.header` gives the same verdict and offset on every row.

### Serialization — a Praos header's VRF output length is not checked below version 12

**Spec reference:** Conway CDDL `vrf_cert = [bytes, bytes .size 80]` (`vendor/cardano-ledger/eras/conway/impl/cddl/data/conway.cddl:86`)
**Era:** Babbage, Conway (every `CertifiedVRF` decoded below version 12)
**Spec says:** the VRF output is `bytes` of any length; the proof is 80 bytes.
**Haskell does:** `DecCBOR (OutputVRF v)` reads a byte array and checks `sizeOutputVRF` (64 bytes for `PraosVRF`) only from version 12; below 12 `CertifiedVRF` is `enforceSize "CertifiedVRF" 2` (a definite list only) and the output may have any length. The proof is always `decodeFixedSized` (80 bytes) (`vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/DecCBOR.hs:627-652`).
**Delta:** the CDDL and Haskell agree below version 12; from 12 Haskell requires 64 bytes, which the CDDL does not say. The 11.2.4 oracle accepts a header with a 63- or 65-byte VRF output at versions 7 and 9 and rejects it at 12 (rows `preview/vrf_output_63`, `preview/vrf_output_65`). Such a header fails later, in header validation: its proof does not hash to that output.
**Implications:** `CertifiedVRF.decode` (`vibe.cardano.crypto.vrf`) copies the version gate. It must not reject a wrong-length output at decode time below 12, or vibe would close a connection where Haskell only rejects the header in validation (module m7.3.9).
**Discovered during:** M7.1.5 (praos-headers), oracle table above.

### Serialization — a header's protocol major version may be 13

**Spec reference:** Conway CDDL `protocol_version = [major_protocol_version, uint .size 4]`, `major_protocol_version = 0 .. 12` (`conway.cddl:103-105`)
**Era:** Babbage, Conway (Praos headers)
**Spec says:** the major version is at most 12.
**Haskell does:** the major is a `Version`, decoded by `decodeVersion = decodeWord32 >>= mkVersion32` (`vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:452-454`), which accepts `[MinVersion, MaxVersion]` = `[0, 13]` (`Version.hs:59-63`): 13 decodes, 14 fails with "Unsupported version value: 14".
**Delta:** one value the CDDL excludes and the decoder accepts (oracle rows `preview/protver_major_13`, `preview/protver_major_14`). Whether such a header is valid is decided later, by the `ObsoleteNode` envelope check against `MaxMajorProtVer` (module m7.3.8).
**Implications:** the header decoder uses `decode_version`, not the CDDL range.
**Discovered during:** M7.1.5 (praos-headers), oracle table above.

### Serialization — a header's hash and its KES message are different bytes

**Spec reference:** Shelley formal spec, `bhHash` and the `OCERT` rule (`V^KES_{vk_hot}(serialised{bhb})`); Babbage and Conway CDDL `header`
**Era:** Shelley onward (Praos and TPraos headers)
**Spec says:** the header hash is the hash of the serialised header and the KES signature is over the serialised header body, as if each value had one serialisation.
**Haskell does:** `Header` is a `MemoBytes` (`vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs:143-175`): `headerHash` is Blake2b-256 of the bytes the header was received in. The KES message is `getSignableRepresentation hb = serialize' (pvMajor (hbProtVer hb)) hb` (`:118-122`), a fresh, canonical encoding of the decoded body.
**Delta:** for a header written non-canonically (a wider integer head, an indefinite CBOR group) the two differ: the hash covers the bytes as written, the KES check covers the canonical body. The oracle accepts such headers and hashes their original bytes (rows `preview/*_wide`, `preview/ocert_indef`, `preview/protver_indef`); the pool's real KES signature still verifies over vibe's re-encoding of each (`packages/vibe-cardano/tests/protocol/praos/test_header_oracle.py::test_kes_message_is_the_canonical_body`).
**Implications:** never hash a re-encoded header (SER-1, SER-2) and never KES-verify the received body slice: `header_hash` reads the memoized bytes, `signable_representation` re-encodes.
**Discovered during:** M7.1.5 (praos-headers).

### Storage — the disk CDDLs have drifted from the Haskell encoders

**Spec reference:** `ouroboros-consensus-cardano/cddl/base.cddl:24` (`bound`), `cddl/disk/ledger/ledgerstate.cddl:15-18` (`shelleyLedgerState`), `cddl/disk/ledger/praos.cddl` (`praosState`), `cddl/disk/ledger/stateFile.cddl` (`extLedgerState`), all under `vendor/ouroboros-consensus/`
**Era:** all (Praos rule: Babbage onwards)
**Spec says:** `bound = [relativeTime, slotno, epochno]`; `shelleyLedgerState = [tip, state, transition, latestPerasCertRound]`; `praosState` starts with `withOrigin<slotno>` (`[] / [slot]`); `extLedgerState = [ledgerState, headerState]`.
**Haskell does:** `Serialise Bound` writes four fields, adding `boundNextPerasRound` (`ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/History/Summary.hs:573-581`; its decoder still accepts three). `encodeShelleyLedgerState` writes three fields (`ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Ledger.hs:829-845`). `PraosState` writes its last slot with the generic `Serialise (WithOrigin SlotNo)`, `[0]` / `[1, slot]` (`ouroboros-consensus-protocol/.../Protocol/Praos.hs:298-322`, `cardano-base/cardano-slotting/src/Cardano/Slotting/Slot.hs:54-63`). `encodeExtLedgerState` writes `[ledgerState, headerState, perasState]` (`Ledger/Extended.hs:411-433`, `Ledger/Peras.hs:76-88`). No Haskell test validates the disk CDDLs: `GenCDDLs` builds only the node-to-node specs.
**Delta:** The Haskell disk goldens (`golden/cardano/disk/{ChainDepState,LedgerState,ExtLedgerState}_*`) fail their own CDDL. In addition, cuddle 1.8.0.0 mis-validates the second instantiation of a generic rule in one spec: `stateFile.cddl` instantiates `telescope8` and `currentEra` for both the ledger state and the chain-dependent state, and cuddle then rejects `ChainDepState` goldens that it accepts in `headerstate.cddl` alone.
**Implications:** The CDDL sidecar (`infra/cddl/app.py`, `_DISK_FIXUPS` and `_split_generics`) patches the four rules to what the encoders write and gives the ledger state private copies of the generic rules, citing each; a fix-up that stops matching makes the sidecar refuse the spec. vibe's disk encoders must follow the Haskell encoders (four-field `Bound`, three-field Shelley ledger state, `PerasState` in the snapshot), not the CDDL.
**Discovered during:** M7.0.5 (CDDL sidecar), control 1 on the disk goldens.
**Upstream:** fixed in ouroboros-consensus 6.0.0.0 (`CDDLsForDisk`); 11.2.4 (consensus 5.5.0.0) keeps the sidecar fix-ups.

### Serialization — the CDDL cannot express chunked Plutus byte strings

**Spec reference:** `vendor/cardano-ledger/eras/conway/impl/cddl/data/conway.cddl:350-360` (`bounded_bytes = bytes .size (0 .. 64)` and its comment)
**Era:** Alonzo onwards (Plutus data)
**Spec says:** `bounded_bytes` is at most 64 bytes; the comment adds that the real limit, 64 bytes per chunk of an indefinite-length byte string, cannot be written in CDDL.
**Haskell does:** Writes and accepts Plutus byte strings longer than 64 bytes as indefinite-length strings of 64-byte chunks.
**Delta:** cuddle rejects real preview Conway blocks carrying such data (67 of 460 blocks in the three preview fixture chunks), although the Haskell node wrote them.
**Implications:** The CDDL lane cannot validate those blocks. Its chunk tests assert that the blocks cuddle rejects are exactly the blocks with a chunked byte string, and validate the rest.
**Discovered during:** M7.0.5 (CDDL sidecar), control 1 on the Haskell-written ImmutableDB chunks.

### Serialization — the Dijkstra ledger golden transaction does not satisfy dijkstra.cddl

**Spec reference:** `vendor/cardano-ledger/eras/dijkstra/impl/cddl/data/dijkstra.cddl:467-478` (`pool_params`)
**Era:** Dijkstra (unreleased)
**Spec says:** a pool registration certificate's `pool_params` with an optional `bls_key`.
**Haskell does:** `eras/dijkstra/impl/golden/tx.cbor` is checked by a round-trip golden test only (`libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Era.hs:164-169`), not against the CDDL, and cuddle rejects it at a `pool_registration_cert`.
**Delta:** golden and CDDL disagree in an era the 11.2.4 node does not run.
**Implications:** none for 11.2.4; the CDDL lane's ledger controls cover Shelley to Conway. Revisit when Dijkstra ships.
**Discovered during:** M7.0.5 (CDDL sidecar).

### Networking — the network CDDLs leave points, tips and payloads as `any`

**Spec reference:** `vendor/ouroboros-network/cardano-diffusion/protocols/cddl/specs/network.base.cddl` (`block`, `header`, `tip`, `point`, `tx`, `txId` = `any`); `peer-sharing-v14.cddl` (`[0, base.word32, portNumber]`)
**Era:** all
**Spec says:** the mini-protocol codecs are polymorphic, so these types are `any`; an IPv4 peer is any `word32`.
**Haskell does:** The `protocols-cddl` suite instantiates them with opaque `Any` terms (`ouroboros-network/protocols/tests-lib/.../ChainSync/Codec/CDDL.hs:19-26`). The Cardano node encodes points and tips with `encodePoint`/`encodeTip` (`ouroboros-network/api/lib/Ouroboros/Network/Block.hs:302-327, 408-427`) and an IPv4 `HostAddress` in host byte order (`ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/PeerSharing/Codec.hs:29-42`).
**Delta:** a CDDL-valid encoding can still disagree with the Cardano node: a malformed point or tip passes, and so does a byte-reversed IPv4 address (LIVE-5).
**Implications:** The CDDL lane substitutes the Cardano `point` and `tip` encodings (`tests/conformance/cddl/cddl_helpers.py`, `CARDANO_POINT_TIP`) and checks peer-sharing addresses byte for byte against vectors the unmodified Haskell encoder writes at image build time.
**Discovered during:** M7.0.5 (CDDL sidecar).

### Consensus — the candidate nonce freezes 3k/f slots before the epoch end in Babbage, 4k/f from Conway

**Spec reference:** Shelley ledger spec, `UPDN` rule (Figure "Update Nonce transition system rules", `vendor/cardano-ledger/eras/shelley/formal-spec/chain.tex`) and erratum "Stability windows" (`vendor/cardano-ledger/eras/shelley/formal-spec/errata.tex:36-54`)
**Era:** Babbage (3k/f); Conway and Dijkstra (4k/f). The TPraos eras use 3k/f in the ledger's `UPDN`.
**Spec says:** the candidate nonce is frozen `RandomnessStabilisationWindow` (4k/f) slots before the next epoch; the erratum records that the implementation used `StabilityWindow` (3k/f) for `UPDN` and that consensus switched to 4k/f from Conway.
**Haskell does:** `protocolInfoCardano` builds `praosParams` with `praosRandomnessStabilisationWindow = computeRandomnessStabilisationWindow k f` (`vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:627-641`), and `partialConsensusConfigBabbage` overrides it with `computeStabilityWindow k f` (`Node.hs:731-741`). `reupdateChainDepState` updates the candidate only while `slot + window < firstSlotNextEpoch` (`vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos.hs:506-538`). Both windows are `ceiling` of exact rationals.
**Delta:** the window is per era, not one protocol constant: 25 920 slots on preview Babbage, 34 560 on preview Conway (k = 432, f = 1/20).
**Implications:** `vibe.cardano.consensus.protocol.praos.mk_praos_params` takes the era. The preview vectors `babbage_window_3k_f` and `conway_window_4k_f` (`packages/vibe-cardano/tests/consensus/test_praos_chain_dep_state.py`) replay real headers across both cut-offs and give the db-analyser 11.2.4 state only with the era's own window.
**Discovered during:** M7.3.3 (PraosState), checked against preview `PraosState` values written by cardano-node 11.2.4 db-analyser.

### Consensus — PraosState gained an eighth field without a new serialisation version

**Spec reference:** none (consensus storage format). CDDL: `vendor/ouroboros-consensus/ouroboros-consensus-cardano/cddl/disk/ledger/praos.cddl`
**Era:** Babbage, Conway, Dijkstra (every Praos era)
**Spec says:** `versionedPraosState = [0, praosState]`, `praosState` = slot, opcert counters and six nonces.
**Haskell does:** ouroboros-consensus commit 5598d9fbbb ("Store previous epoch nonce in PraosState", for Peras certificates) added `praosStatePreviousEpochNonce` and changed `enforceSize "PraosState" 7` to `8`, keeping `encodeVersion 0` (`Praos.hs:298-337`). cardano-node 10.x writes the 7-field form; 11.x reads only the 8-field form. The decoder is cborg's: lengths and integers in non-shortest form are accepted (and re-encoded shortest), indefinite-length lists are rejected for the versioned wrapper, the state, `WithOrigin` and the counter map, but accepted for nonces; map keys must be strictly ascending 28-byte strings.
**Delta:** the same version number covers two layouts; 10.x snapshots (and `query protocol-state` output) cannot be read by 11.x.
**Implications:** vibe-node implements the 8-field form only, as 11.2.4 does. The acceptance and rejection of 44 mutated encodings, and Haskell's re-encoding of each accepted one, are frozen from the 11.2.4 ledger oracle (`packages/vibe-cardano/tests/consensus/golden/praos_state_decode.oracle.jsonl`, `vibe.tools.oracle.praos_state_vectors`). The preview test vectors are all db-analyser 11.2.4 states: the two a 10.x node had written were re-cut with 11.2.4 (M7.3.3a), and their other seven fields did not change.
**Discovered during:** M7.3.3 (PraosState), when db-analyser 11.2.4 could not open a 10.x preview snapshot.

### Crypto — BLS12-381 uncompressed point decoding had no binding

**Spec reference:** cardano-base `cardano-crypto-class/testlib/Test/Crypto/EllipticCurve.hs:312-364` (`testVectorSerDe`), reading `bls12-381-test-vectors/test_vectors/serde_test_vectors`; `cardano-crypto-class/src/Cardano/Crypto/EllipticCurve/BLS12_381/Internal.hs:949-979` (`blsUncompress`, `blsDeserialize`); CIP-0381.
**Era:** Conway onwards (Plutus V3 BLS builtins)
**Spec says:** the vector file holds eight invalid points: for G1 and G2, one compressed and one uncompressed (96 / 192-byte) encoding not on the curve, and one of each not in the prime-order subgroup.
**Haskell does:** `blsUncompress` and `blsDeserialize` (blst's `blst_p{1,2}_uncompress` / `_deserialize`) must return `BLST_POINT_NOT_ON_CURVE` and `BLST_POINT_NOT_IN_GROUP` for them. The 11.2.4 Plutus builtins only use the compressed form (`bls12_381_G{1,2}_uncompress`, plutus-core `PlutusCore/Crypto/BLS12_381/G{1,2}.hs`); nothing in the node decodes an uncompressed point.
**Delta:** none left. vibe's single BLS12-381 owner in 11.2.4 is the uplc fork, which binds pyblst. Upstream pyblst exposes `uncompress`, `compress`, `hash_to_group`, `scalar_mul`, `miller_loop` and `final_verify`, but no uncompressed decode, so until M7.5.5b the four `blsDeserialize` cases could not run. The uplc fork now pins the theeldermillenial/pyblst fork (uplc#24; pyblst fork PR #1), which binds `blst_p{1,2}_deserialize` as `BlstP1Element.deserialize` (96 bytes) and `BlstP2Element.deserialize` (192 bytes) with `blsDeserialize`'s steps: a wrong length is `BLST_BAD_ENCODING` without calling blst, a blst error is returned as is, and a point outside the subgroup is `BLST_POINT_NOT_IN_GROUP`. It is built against blst v0.3.15 (`6d960cd0`), the blst cardano-node 11.2.4 links. The four compressed cases, the pairing, operation, augmented-signature and large-DST vectors pass through the fork's builtin denotations, and the four uncompressed cases through `deserialize` (`tests/conformance/golden/test_crypto_vectors.py`).
**Implications:** no effect on validity: an uncompressed point never reaches a 11.2.4 builtin, so the test calls pyblst directly. All eight serde cases give `testVectorSerDe`'s verdicts, and the strict xfail is deleted from `tests/conformance/divergences/crypto.toml` (M7.5.5b, VNODE-467).
**Status:** FIXED (M7.5.5b: `vendor/uplc` at the uplc#24 merge `2e74e803`)
**Discovered during:** M7.0.4b (golden follow-up), re-pointing the BLS vectors at the uplc fork.

### Conformance — the Byron legacy genesis golden is decoded but not compared with the Haskell example

**Spec reference:** none (the genesis file is node configuration, outside the Byron formal specs). Haskell: cardano-ledger `eras/byron/ledger/impl/testlib/Test/Cardano/Chain/Genesis/Json.hs:63-71` (`golden_GenesisData0Dec`), `Test/Cardano/Chain/Genesis/Example.hs:85-96` (`exampleGenesisData0`).
**Era:** Byron
**Spec says:** nothing about the legacy canonical-JSON `GenesisData` format.
**Haskell does:** `goldenTestCanonicalJSONDec exampleGenesisData0 "golden/json/genesis/GenesisData0_Legacy_HasNetworkMagic"` decodes the file and compares the value with `exampleGenesisData0`. The comment at :63-65 gives the reason: on the legacy format the omitted `RequiresNetworkMagic` field must default to `RequiresMagic`. The helper is cardano-prelude-test's `Test.Cardano.Prelude` (not vendored).
**Delta:** vibe's case (`byron-ledger/json/genesis/GenesisData0_Legacy_HasNetworkMagic`, check mode `decode`) passes on a successful decode and never compares the decoded value, so a wrong default would pass.
**Implications:** none today: the case is a strict xfail (`MissingCodecError`, owner `m7.4.27-byron-ledger-pbft`, DEFER-LOW). Deepen later, per Elder's decision of 2026-12-23: when the Byron genesis adapter lands, port `exampleGenesisData0` and compare the decoded value with it, not just the decode.
**Discovered during:** M7.0.4b (golden follow-up), the review of the decode-only goldens.

### Conformance — the Byron legacy ProtocolMagic goldens are decoded but not compared with the Haskell examples

**Spec reference:** none (JSON configuration). Haskell: cardano-ledger `eras/byron/crypto/testlib/Test/Cardano/Crypto/Json.hs:20-33` (`goldenProtocolMagic3AesonDec_NMMustBeJust`, `goldenProtocolMagic4AesonDec_NMMustBeNothing`), `Test/Cardano/Crypto/Example.hs:53-59` (`exampleProtocolMagic3`, `exampleProtocolMagic4`).
**Era:** Byron
**Spec says:** nothing about the legacy `requiresNetworkMagic` encoding.
**Haskell does:** `goldenTestJSONDec` decodes each file and compares it with its example: `ProtocolMagic_Legacy_NMMustBeJust` must give `ProtocolMagicId 31337` with `RequiresMagic`, and `ProtocolMagic_Legacy_NMMustBeNothing` must give `ProtocolMagicId 500` with `RequiresNoMagic`. That is, the legacy `"NMMustBeJust"`/`"NMMustBeNothing"` strings map to the two `RequiresNetworkMagic` values. The helper is cardano-prelude-test's (not vendored).
**Delta:** vibe's two cases (`byron-crypto/json/ProtocolMagic_Legacy_NMMustBe{Just,Nothing}`, check mode `decode`) pass on a successful decode, so a swapped mapping would pass.
**Implications:** none today: both are strict xfails (`MissingCodecError`, owner `m7.4.27-byron-ledger-pbft`). Deepen later: compare the decoded magic and `RequiresNetworkMagic` with the two examples.
**Discovered during:** M7.0.4b (golden follow-up), comparing each decode-only golden with the Haskell test that reads it. Elder's list did not name these two.

### Conformance — the mainnet Alonzo genesis golden is decoded but not compared with expectedGenesis

**Spec reference:** none (genesis configuration). Haskell: cardano-ledger `eras/alonzo/test-suite/test/Test/Cardano/Ledger/Alonzo/Golden.hs:222-228` (`goldenGenesisSerialization`), `:325` (`expectedGenesis`).
**Era:** Alonzo
**Spec says:** the Alonzo genesis supplies the protocol parameters the Alonzo spec adds (`coinsPerUTxOWord`, `prices`, the cost models, ...); the specs define no file format.
**Haskell does:** `eitherDecodeFileStrict "golden/mainnet-alonzo-genesis.json"` as `AlonzoGenesis`, then `` deserialized `shouldBe` Right expectedGenesis ``: every field is compared, including `CoinPerWord 34482`, the prices 0.0577 / 0.0000721 and the full PlutusV1 cost model.
**Delta:** none since M7.4.18. vibe's adapter (`tests/conformance/golden/golden_adapters/genesis.py`) decodes the file and compares the value with `expectedGenesis`, ported field by field with the 166 `expectedPParams` (`tests/conformance/genesis_examples.py`). Before M7.4.18 the case (check mode `decode`) passed on a successful decode alone.
**Implications:** none: the case passes, and a misread cost model or price fails it.
**Status:** closed (M7.4.18); kept as the record of the deepened check.
**Discovered during:** M7.0.4b (golden follow-up), the review of the decode-only goldens.

### Conformance — the Alonzo node-issue-4228 block is decoded but its minimum fee is not checked

**Spec reference:** Alonzo ledger spec, "UTxO Transitions", Figure 1: `minfee n pp tx = a pp · txSize tx + b pp + txscrfee n (prices pp) (txexunits (txbody tx))` ([Alonzo UTxO](transactions/alonzo-utxo.md#utxo-transitions)).
**Era:** Alonzo
**Spec says:** the minimum fee is linear in the transaction size plus the script fee for its execution units.
**Haskell does:** cardano-ledger `eras/alonzo/test-suite/test/Test/Cardano/Ledger/Alonzo/Golden.hs:230-268` (`goldenMinFee`): decodes the hex block with `decodeFullAnnotator` at `eraProtVerHigh @AlonzoEra` (:249), takes its first transaction (:252-255), sets `txFeePerByte` 44, `txFeeFixed` 155381 and prices 0.0577 / 0.0000721 (:259-266), and asserts `` Coin 1006053 `shouldBe` alonzoMinFeeTx pp firstTx `` (:268). The comment at :237-242 says nodes with the bug computed 1001829.
**Delta:** none since M7.4.5. vibe's adapter (`tests/conformance/golden/golden_adapters/serialization.py`, `_min_fee_block`) decodes the block at `eraProtVerHigh` (6), takes its first transaction, and asserts that `alonzo_min_fee_tx` of its `sizeTxF` (5238 bytes) and `getTotalExUnits` (7,000,000 memory, 3,000,000,000 steps) with Haskell's parameters is 1006053. Before M7.4.5 the case (check mode `decode`) passed on a successful decode alone.
**Implications:** none: the case passes, and a size counted with the is-valid flag, a re-encoded part or a script fee rounded down fails it.
**Status:** closed (M7.4.5); kept as the record of the deepened check.
**Discovered during:** M7.0.4b (golden follow-up), the review of the decode-only goldens.

### Conformance — the Shelley genesis golden is decoded but not compared with exampleShelleyGenesis

**Spec reference:** none (genesis configuration). Haskell: cardano-ledger `eras/shelley/test-suite/test/Test/Cardano/Ledger/Shelley/Serialisation/Golden/Genesis.hs:51-64` (`goldenTestJSON`, `golden_json_ShelleyGenesis`), `:192` (`exampleShelleyGenesis`).
**Era:** Shelley
**Spec says:** the specs define no genesis file format.
**Haskell does:** `goldenTestJSON exampleShelleyGenesis "test/Golden/ShelleyGenesis"` encodes the example to JSON and decodes it back as `ShelleyGenesis` (:53-55), decodes the file (:56), and asserts the two values are equal (`val @?= expected`, :57). That checks the file's decode and the example's `ToJSON`.
**Delta:** since M7.4.18 vibe's adapter decodes the file and compares the value with `exampleShelleyGenesis`, ported in `tests/conformance/genesis_examples.py`. The values Haskell derives from key seeds (pool id, VRF hash, reward account, owner) are copied from the same module's `expectedTokens` (:79-175), not from the file under test. One difference remains. Haskell compares the file with the decoded `toJSON` of the example. vibe has no `ToJSON` for `ShelleyGenesis`, so it compares the file with the example itself. The two checks agree whenever `toJSON` then `parseJSON` gives back the example, which is what the Haskell golden asserts. The example's `ToJSON` is not checked.
**Implications:** none for decoding: the case passes, and any misread field fails it. Port `ToJSON` when vibe needs to write genesis files.
**Status:** closed for the decode (M7.4.18); `ToJSON` not ported.
**Discovered during:** M7.0.4b (golden follow-up), the review of the decode-only goldens.

### Conformance — the ledger translations goldens are round-tripped but the TxInfo is not recomputed

**Spec reference:** Alonzo ledger spec, "Plutus Script Validation" (Figure 5): `valContext` builds the context passed to a script and is kept abstract ([Alonzo transactions](transactions/alonzo-transactions.md)). Haskell: cardano-ledger `eras/alonzo/impl/testlib/Test/Cardano/Ledger/Alonzo/Translation/Golden.hs:46-81` (`assertTranslationResultsMatchGolden`, `assertTranslationComparison`), `Translation/TranslationInstance.hs:52-60` (`TranslationInstance`), called from `eras/{alonzo,babbage,conway}/impl/test/Test/Cardano/Ledger/*/GoldenTranslation.hs` (Alonzo :34-38, Babbage and Conway :32-36).
**Era:** Alonzo, Babbage, Conway
**Spec says:** the context is abstract; the Plutus ledger API fixes its shape per language.
**Haskell does:** decodes each `TranslationInstance` of `golden/translations.cbor` (protocol version, language, UTxO, transaction, Plutus purpose, and the expected `VersionedTxInfo`), recomputes the TxInfo with `mkPlutusTxInfo` (:69), and asserts it equals the stored one (`assertEqual errorMessage expected $ toVersionedTxInfo slang actual`, :70). The file is never re-encoded.
**Delta:** vibe's three cases (`ledger/{alonzo,babbage,conway}/impl/golden/translations.cbor`, check mode `round-trip`) would pass on a byte-identical decode and re-encode, without computing a TxInfo, the thing the golden exists to check.
**Implications:** since M7.5.9b the Conway case recomputes, as Haskell does: the `ledger/translations` adapter (`tests/conformance/golden/golden_adapters/plutus.py`) decodes all 100 instances, translates each with vibe's `toPlutusTxInfo` and compares its `toData` bytes with Haskell's `tiResult` (frozen from the pinned oracle in the uplc fork's golden), so it passes on the full check. The Alonzo and Babbage cases are still strict xfails (`MissingCodecError`; owner `m7.5.11-txinfo-alonzo-babbage-eras`), and the gap stays listed at kind level in `CHECK_GAPS` until they recompute too (a per-case `check_gap` is held, milestones.md wave K). The Dijkstra `translations.cbor` is read by no Haskell test at the pin, so it is skipped (`UNREAD`), not divergent.
**Discovered during:** M7.0.4b adversarial review, comparing each kind's check with the Haskell test that reads its files.

### Conformance — the gen-header vectors compare the PraosValidationErr constructor, not its fields

**Spec reference:** none (a test tool). Haskell: ouroboros-consensus 5.5.0.0 `ouroboros-consensus-cardano/src/unstable-cardano-tools/Cardano/Tools/Headers.hs:80-86` (`validate`), `ouroboros-consensus-protocol/src/unstable-protocol-testlib/Test/Ouroboros/Consensus/Protocol/Praos/Header.hs:240-260` (`expectedError`), `ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos.hs:345-383` (`PraosValidationErr`), all under `vendor/ouroboros-consensus` at 88ae3dbc.
**Era:** Babbage, Conway (Praos headers)
**Spec says:** nothing about these vectors.
**Haskell does:** each `PraosValidationErr` constructor carries the values that failed (`KESBeforeStartOCERT` the certificate's start period and the current one, `CounterTooSmallOCERT` the last and current counters, `InvalidKesSignatureOCERT` the periods, evolutions and the KES error text, ...). gen-header's `validate` runs `doValidateKESSignature` then `doValidateVRFSignature` and answers `Valid m` when the error matches `expectedError m`. Each case of `expectedError` is a record wildcard on one constructor (`KESBeforeStartOCERT{} -> True`), so any field values pass. Only an unexpected error prints its fields (`Invalid m (show err)`).
**Delta:** the m7.0.10c vectors record, per mutated header, the constructor Haskell rejected it with, never the error's fields. A vibe-node error with the right constructor but a wrong period, counter or message would match them.
**Implications:** module 3.9 (M7.3.9, Praos header validation) compares constructors only from these 7,000 vectors, and checks the fields with the crafted set (M7.3.9a, `vibe.tools.oracle.genheader_crafted`): 24,000 edits of the frozen samples, each labelled `NoMutation`, so the same pinned `gen-header validate` printed `show` of every rejection with all its fields (`Invalid NoMutation "<show err>"`, Headers.hs:84, since `expectedError NoMutation` is `const False`). vibe raises the same error, field for field, on every one (`tests/conformance/consensus/test_genheader_vectors.py`, `gen-header-crafted/`). Elder accepted the constructor-only vectors on 2026-12-23 and asked for no field exporter; the crafted set needed none.
**Discovered during:** M7.0.10c (Haskell's gen-header in the ledger oracle), the review of what `validate`'s `Valid` verdict proves.

### Conformance — round-trip goldens are re-encoded but the decoded value is not compared with the Haskell example

**Spec reference:** none (test methodology). Haskell, at the 11.2.4 pins: cardano-ledger (8af7a3a9) `libs/cardano-ledger-binary/testlib/Test/Cardano/Ledger/Binary/Golden.hs:179-200` (`cborGoldenSpec`) and `:204-225` (`cborAnnGoldenSpec`), `RoundTrip.hs:214-228` and `:254-264`; `libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Common.hs:224-257` (`aesonGoldenSpec`, `roundTripAesonProperty`); `libs/cardano-ledger-binary/testlib/Test/Cardano/Ledger/Binary/Vintage/Helpers/GoldenRoundTrip.hs:141-155` and cardano-base (c42ce806) `cardano-binary/testlib/Test/Cardano/Binary/Helpers/GoldenRoundTrip.hs:139-153` (`goldenTestExplicit`, behind the Byron `goldenTestCBOR`).
**Era:** all (Byron, Shelley to Conway, Dijkstra and Leios goldens)
**Spec says:** nothing: the specs define the encodings, not how a golden test checks them.
**Haskell does:** these helpers check two things. The file must equal the encoding of the Haskell example, and decoding must give the example back: `` tDecoded `shouldBe` t `` (RoundTrip.hs:228, :264, after the `Golden` check of `goldenForEncCBOR`/`goldenForToCBOR`), `` produced `shouldBeExpr` expected `` (Common.hs:257), `fmap decode target === Just (Right x)` (Vintage GoldenRoundTrip.hs:155, cardano-base :153). The CBOR ledger helpers decode the example's encoding, which the first check makes equal to the file, and `aesonGoldenSpec` parses the example's `toJSON` value, whose pretty-printed form the first check makes equal to the file (Common.hs:253-257); the Byron helper decodes the file itself (`goldenTestCBOR`, `goldenTestCBORExplicit` and the local `filledInGoldenTestCBOR`, eras/byron/ledger/impl `testlib/Test/Cardano/Chain/MempoolPayload/CBOR.hs:66-84`). Other helpers compare bytes or text only, and match vibe: the consensus `goldenTestCBOR` (ouroboros-consensus 88ae3dbc `ouroboros-consensus/src/unstable-consensus-testlib/Test/Util/Serialisation/Golden.hs:93-192`, no decoder; every `cardano/`, `shelley/`, `byron/` golden; its `cddlTestCase` on the `cardano` N2N `Block`, `Header`, `GenTx` and `GenTxId` goldens is mirrored by the CDDL lane), `itGoldenToJSON` (Common.hs:212-221) and `goldenJsonPParamsUpdateSpec` (`Core/JSON.hs:78-87`).
**Delta:** vibe's `round-trip` check decodes the golden, re-encodes the value and compares bytes. It has no Haskell example to compare the decoded value with, so a decoder that puts a field in the wrong place, and an encoder that puts it back, would pass. The round-trip cases of 15 kinds (`VALUE_GAP_KINDS` in `golden.py`; at the pins, <!-- m7:golden-totals value-gap -->, generated): the round-trip Byron CBOR goldens (74), `alonzo-suite/block`, the two `aesonGoldenSpec` files of `alonzo-suite/json`, `ledger/tx` (7), `ledger-api/cbor` (48) and the six Leios `ledger-binary` goldens. The `ledger/translations` goldens have their own gap (the TxInfo is not recomputed), not this one.
**Implications:** the affected cases that pass (counted above) pass on the weaker check; the others are strict xfails. Nothing changes which cases pass or fail. Deepen later, per Elder's decision of 2026-12-23: port each Haskell example the owning system needs, and compare the decoded value with it, not just the bytes. `test_check_modes.py` re-derives the affected cases from the vendored Haskell helpers.
**Discovered during:** M7.0.4b follow-up, comparing each round-trip kind's check with the Haskell helper that reads its files.

### Conformance — the tip monitor's "short fork reported as divergence" rests on one-round slot battles; no deeper short fork was run

**Spec reference:** the challenge's criterion 7 ("agrees on tip selection to within a generous 2160 slots for the entirety of that 10 days") and criterion 9 (agrees with the Haskell node on chain-tip selection; [the challenge](../about/challenge.md)). The acceptance of M7.0.7 (VNODE-462: a partitioned Haskell node is reported as divergence) and of M7.0.7b (VNODE-643: "a short fork (two blocks at one height) and a partition are reported as divergence"). Haskell: Praos chain selection breaks a tie between chains of one length by `comparePraos` (OCert issue number for one issuer in one slot, then the VRF tiebreaker; ouroboros-consensus 88ae3dbc `ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos/Common.hs:125-160`).
**Era:** all (a devnet test tool; the runs are Conway, PV 10)
**Spec says:** two nodes agree on tip selection when their tips are within 2160 slots; the acceptance asks that a short fork, two blocks at one height, be reported as divergence.
**Haskell does:** on the devnet two cardano-node 11.2.4 block producers (k = 5, f = 0.05, 0.1 s slots) fork briefly when both win one slot (a slot battle) and settle on one block by `comparePraos` once each has the other's header. In the M7.0.7b acceptance pass's 2 h control (`infra/devnet/results/m7.0.7b/`, `run2.summary.json`) the tip monitor received 24 such forks, each two headers at one block number, and every one settled before the next 1 s round: no round saw the two nodes on different blocks.
**Delta:** the harness proves that the monitor receives and lists every short fork (`forks` in the summary), that a short fork a round does see is reported as `same_slot` or `fork` divergence (the mutants of the run-2 control in `tests/conformance/tipmon/test_tipmon_acceptance.py`, a same-slot sibling held for 5 rounds among them), and that the forks a partition makes are reported as proven divergence (322 rounds of run 2's partition, 3 of them `same_slot`). It does not show a live short fork that lasts a round or more in normal running, because none happened: `short-fork/control` reads `NOT ok` (`proven_diverged_rounds: 0`). No deeper-fork scenario was run: no short fork was held open for several rounds without cutting a node off.
**Implications:** Elder ruled on 2026-12-28 (relayed by the coordinator) that the 24 one-round slot battles meet "a short fork is reported as divergence", so M7.0.7's and M7.0.7b's acceptance stand on the evidence above and `short-fork/control: NOT ok` in a control run is expected, not a failure. The monitor's verdict is unchanged: a fork no round sees diverges no round ("Rounds see heads", `vibe.tools.oracle.tipmon`). A deeper-fork scenario would be a new devnet scenario (M7.0.12's scenario lane), not tip-monitor work.
**Discovered during:** M7.0.7 close-out, reading the M7.0.7b acceptance pass against the two cards.

## Deliberate deviations found in the 2026-12-21 review

On 2026-12-21 we listed every place where vibe-node is built differently from the Haskell node *on purpose*: either Elder Millenial decided it, or it was kept without being written down. Elder's [technology decisions of 2026-12-22](../development/rework-plan.md#technology-decisions-2026-12-22) then changed some of them. Each deviation is recorded once, in the per-system gap document where one exists and here otherwise. Repeated items from the review are merged.

Status values:

- **Kept by decision:** an approved deviation; the entry is its documentation.
- **Kept, documented here:** it was kept without a record; this entry is the record, and there is no explicit decision yet.
- **Being replaced:** a 2026-12-22 decision changes it; the entry says to what.

| System | Entries |
|---|---|
| Storage | [UTxO tables in the single sqlite store](gaps/storage.md#ledgerdb-utxo-tables-in-the-nodes-single-sqlite-store-with-diff-layers-and-pinned-generations-v2-handle-semantics-kept); [in-memory reference backend as a version tree](gaps/storage.md#ledgerdb-the-in-memory-reference-backend-shares-state-through-a-version-tree-not-a-persistent-datamap-per-handle); [ledger store rollback cleanup not masked from the throw](gaps/storage.md#storage-the-ledger-stores-rollback-cleanup-cannot-run-masked-from-the-moment-a-throw-lands); [snapshot publication instead of STM](gaps/storage.md#storage-chaindb-and-ledgerdb-publish-state-through-one-immutable-snapshot-swap-not-stm); [database tools not ported](gaps/storage.md#storage-haskells-database-tools-are-not-ported); [snapshot encoding v2 refused](gaps/storage.md#storage-ledger-snapshot-encoding-v2-cardano-node-113-is-refused); [API shape of the storage contracts](gaps/storage.md#storage-api-shape-of-the-python-storage-contracts); [clean marker written after the ChainDB closes](gaps/storage.md#storage-the-clean-shutdown-marker-is-written-after-the-chaindb-closes); [sqlite maintenance loop as a ChainDB background thread](gaps/storage.md#storage-ledgerdb-the-sqlite-backends-maintenance-loop-is-a-chaindb-background-thread-found-by-name) |
| Serialization | [CBOR from Python libraries, not cborg](gaps/serialization.md#serialization-cbor-comes-from-python-libraries-elders-cbor2-fork-plus-a-ledger-binary-layer-not-cborg); [iterative where Haskell recurses](gaps/serialization.md#serialization-iterative-decoders-and-evaluators-where-haskell-recurses); [message framing scanner](gaps/serialization.md#serialization-network-messages-are-framed-by-a-separate-item-boundary-scanner); [`MemoBytes` without a stored hash](gaps/serialization.md#serialization-memobytes-stores-no-hash-and-safehash-has-no-phantom-index); [eager `with_slice`](gaps/serialization.md#serialization-annotator-decoding-is-replaced-by-an-eager-with_slice-over-a-fully-buffered-input); [`Term`-keyed map order](gaps/serialization.md#serialization-maps-keyed-by-a-cbor-term-kept-wire-order-not-ord-term-order) |
| Ledger | [ledger state containers](gaps/ledger.md#ledger-ledger-state-maps-are-python-containers-and-disk-backed-maps-not-persistent-datamaps-with-structural-sharing); [STS framework](gaps/ledger.md#ledger-the-sts-framework-is-python-callables-over-a-rule-handle-not-a-free-monad); [integer and rational arithmetic](gaps/ledger.md#ledger-fixed-width-integers-rational-and-fixedpoint-are-python-int-and-fraction); [eager evaluation](gaps/ledger.md#ledger-eager-evaluation-where-haskell-relies-on-lazy-fields); [genesis parameter record and pre-Conway gov state typed by the translations](gaps/ledger.md#ledger-the-shelley-genesis-keeps-its-own-parameter-record-and-the-pre-conway-gov-state-is-typed-only-by-the-era-translations) |
| Consensus | [Praos mode only](gaps/consensus.md#consensus-praos-mode-only-no-genesis-mode-gsm-peras-behaviour-block-diffusion-pipelining-or-checkpoint-enforcement); ~~[float slot arithmetic](gaps/consensus.md#consensus-slot-and-wall-clock-arithmetic-uses-floats-instead-of-fixed-point-time)~~ (closed by M7.3.17b, 2026-12-29); [Peras round queries not ported](gaps/consensus.md#consensus-the-hard-fork-history-ports-peras-bounds-and-round-lengths-not-the-peras-round-queries); [`PastHorizonException` and invariant messages print Python values](gaps/consensus.md#consensus-pasthorizonexception-and-invariantsummary-messages-print-python-values-not-haskell-show); [header validation: no Byron EBB rules](gaps/consensus.md#consensus-header-validation-has-no-byron-tipinfoisebb-rules); [Praos envelope reads the ledger PV, TPraos the header PV](gaps/consensus.md#consensus-the-praos-envelope-compares-the-ledgers-protocol-version-with-maxmajorprotver-tpraos-the-headers); [ledger view checked at the tip only, later-slot forecast and TPraos instance wait](gaps/consensus.md#consensus-the-praos-ledger-view-is-checked-at-the-ledger-tip-only-the-later-slot-forecast-and-the-tpraos-instance-wait); [HFC `WrongEra` ported, matched-era steps pending](gaps/consensus.md#consensus-the-hard-fork-era-match-wrongera-is-ported-the-matched-eras-own-steps-are-not-yet); [hard-fork clock is an asyncio task with float sleeps](gaps/consensus.md#consensus-the-hard-fork-clock-is-an-asyncio-task-with-a-non-stm-summary-cache-and-float-sleeps); [Byron to Shelley: genesis UTxO, no AVVM balances](gaps/consensus.md#consensus-the-byron-to-shelley-translation-handles-the-genesis-utxo-but-not-avvm-balances); [`protocolInfoCardano`: configs and initial state only](gaps/consensus.md#consensus-protocolinfocardano-builds-the-ledger-and-consensus-configs-and-the-initial-state-only); [`getHeader` takes raw bytes as well as decoded blocks](gaps/consensus.md#consensus-getheader-of-the-extended-ledgers-block-takes-raw-bytes-as-well-as-decoded-blocks-m738e); [cross-era forecasts wait for the TPraos and later-slot forecasts](gaps/consensus.md#consensus-the-cross-era-forecasts-wait-for-the-tpraos-forecast-the-later-slot-forecast-and-the-babbage-gov-state) |
| Plutus | [Python evaluator](gaps/plutus.md#plutus-the-evaluator-is-python-elders-uplc-fork-not-compiled-code); [integer builtins and budgets](gaps/plutus.md#plutus-integer-builtins-and-budgets-use-cpython-int-with-emulated-truncation-and-saturation); [crypto builtin bindings](gaps/plutus.md#plutus-crypto-builtins-go-through-python-bindings-python-secp256k1-pyblst-not-cardano-crypto-class-ffi); [shared types through one facade](gaps/plutus.md#plutus-shared-types-reach-vibe-through-one-facade-module-not-through-each-defining-package); [`PlutusFailure` text without the arguments](gaps/plutus.md#plutus-the-plutusfailure-text-stops-before-the-scripts-arguments) |
| Mempool | [validation speed under the timeouts](gaps/mempool.md#mempool-python-validation-speed-under-haskells-wall-clock-mempool-timeouts); [`TxSeq` structure](gaps/mempool.md#mempool-txseq-is-an-ordered-structure-with-cumulative-measures-not-a-finger-tree); [hard timeout checked after validation](gaps/mempool.md#mempool-the-hard-timeout-is-checked-after-validation-not-enforced-by-interruption); [masked lock brackets](gaps/mempool.md#mempool-the-state-and-fifo-locks-are-masked-brackets-that-survive-one-throw-not-two); [synchronous forker](gaps/mempool.md#mempool-the-mempools-forker-is-synchronous); [durations as numbers](gaps/mempool.md#mempool-durations-are-seconds-as-numbers-not-picosecond-difftime); [TxSubmission adds in a registry thread](gaps/mempool.md#mempool-txsubmission-adds-run-in-a-registry-thread-not-in-the-inbounds-own-thread); [waiting reads run off the event loop](gaps/mempool.md#mempool-a-mempool-read-that-must-wait-runs-in-a-registry-thread-off-the-event-loop); [refuses per tx where the ledger cannot judge](gaps/mempool.md#mempool-the-nodes-mempool-refuses-per-tx-where-the-ledger-cannot-judge); [a tip in an era vibe cannot tick](gaps/mempool.md#mempool-a-tip-in-an-era-vibe-cannot-tick); [sees a new LedgerDB tip at the watcher's next re-run](gaps/mempool.md#mempool-the-nodes-mempool-sees-a-new-ledgerdb-tip-at-the-watchers-next-re-run) |
| Networking | [static peers, no governors](gaps/networking.md#networking-no-peer-selection-governor-connection-manager-or-inbound-governor-static-peers-only); [socket options](gaps/networking.md#networking-socket-setup-sets-only-tcp_nodelay); [runtime-checked typed protocols](gaps/networking.md#networking-typed-protocol-state-machines-are-enforced-at-runtime-not-by-the-type-checker); [`AnchoredFragment` tree](gaps/networking.md#networking-anchoredfragment-sits-on-an-avl-rope-with-chunked-leaves-not-a-strictfingertree); [N2N versions and protocols not offered](gaps/miniprotocols_n2n.md#miniprotocols-n2n-v16-txsubmission-inbound-v2-peras-object-diffusion-and-leios-are-not-offered) |
| Block production and kernel | [linked asyncio tasks](gaps/block_production.md#kernel-asyncio-tasks-are-linked-like-forklinkedthread-threads); [1 s cancel limit](gaps/block_production.md#kernel-cancelling-a-thread-waits-at-most-1-s); [re-raise on close](gaps/block_production.md#kernel-a-swallowed-linked-failure-is-raised-again-when-the-registry-closes); [1 s orderly stop before cancel](gaps/block_production.md#kernel-node-threads-get-1-s-to-stop-on-the-shutdown-event-before-the-registry-cancels-them); [`SystemExit`-based cancellation, no masking](gaps/block_production.md#kernel-cancellation-exceptions-derive-from-systemexit-and-nothing-is-masked); [KES key memory, no kes-agent](gaps/block_production.md#forging-kes-secret-keys-live-in-ordinary-python-memory-with-no-kes-agent); [interim leader-check inputs](gaps/block_production.md#forging-the-forge-loops-leader-check-reads-sigma-and-f-from-interim-sources) |
| Runtime, crypto, eras, configuration, observability, packaging | Below |

### Runtime — a pure-CPython node with the GIL instead of a GHC binary

**Spec reference:** none. Haskell: `cardano-node/cardano-node.cabal:194-200` (11.2.4): `-threaded`, `-with-rtsopts=-T -I0 -A16m -qg1 -qb1 -N2 --disable-delayed-os-memory-return` (on ARM: `-N1`, without `-qg1 -qb1`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** a compiled binary with unboxed and compact data (`CompactForm`, MemPack `TxOut`s, `ShortByteString`), running on two cores (`-N2`) with a GC tuned for RSS.

**Delta:** vibe-node runs on CPython 3.14 with the GIL. Its threads (receive, serve, chain selection, forging) share one interpreter lock, every value is a boxed, reference-counted object, and the only first-party native code is the VRF extension. Free-threaded CPython is an option, not the plan.

**Implications:** validity is unaffected if every rule is ported exactly. CPU-heavy steps (block and script validation, CBOR decoding) delay header processing and forging where Haskell runs them in parallel, risking late forges and slower catch-up. Python's per-object overhead directly threatens criterion 6; this is why the storage design keeps the UTxO and the large ledger maps on disk in sqlite (A1, A3) and why the value types are benchmarked (A8).

**Status:** kept by decision (the project's Python-first rule).

**Discovered during:** M7 kept-divergence review (2026-12-21)

### Runtime — OS threads with asyncio event loops instead of GHC lightweight threads

**Spec reference:** none. Haskell: io-classes over the threaded RTS; every long-lived activity is its own `forkLinkedThread` (`NodeKernel.hs`), and each connection's muxer, demuxer and mini-protocols are separate threads (network-mux `Network/Mux.hs`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** runs thousands of preemptively scheduled green threads, coordinated by STM.

**Delta:** vibe-node's main thread owns the resource registry and only waits. Its linked threads are the forge loop (`vibe-forge`), the `vibe-receive` thread whose event loop runs the outbound connections' muxes, and one `vibe-serve` thread with one loop for all inbound N2N and N2C connections; the legacy ChainDB still starts its `vibe-chainsel` thread outside the registry. Per upstream peer, the chain-sync, block-fetch, keep-alive and (since M7.7.11b) tx-submission clients each get an OS thread and an event loop of their own (`node/n2n_apps.py`, m7.7.12b), as Haskell runs one thread per mini-protocol; each reaches the connection's mux on the receive loop through `LoopChannel` (`vibe-core: multiplexer/thread_channel.py`). The loops are bridged with `threading.Event`, `call_soon_threadsafe` and `run_coroutine_threadsafe`; the tasks on a shared loop are cooperative asyncio tasks, linked to the resource registry (`fork_linked_task`). Until the m7.7.12c cutover the running node still runs the legacy per-peer tasks on the receive loop.

**Implications:** no rule changes. The cost is 3 OS threads and about 290 KiB of peak RSS per upstream peer (measured locally with the m7.7.12b harness; 4 threads and about 544 KiB with M7.7.11b's tx-submission client, Elder 2026-12-29), plus one cross-thread hop per message. A CPU-heavy step on a shared loop (the receive loop's muxes, the serve loop) still stalls everything on that loop, so replies are late and time limits can fire. Cross-loop hand-offs have caused ordering races before (`UnexpectedBlockNo`).

**Status:** kept by decision (approved threading design; C1 keeps the supervisor). The thread per mini-protocol client was decided by Elder (2026-12-26): the block-fetch registries' `throwTo` and `mkPunishThisThread` target a whole thread (VNODE-701), so the clients cannot share a loop. The gate is the m7.7.12c devnet re-check of RSS per peer against the memory gate ([networking gap](gaps/networking.md), "each initiator mini-protocol runs on its own thread and event loop").

**Discovered during:** M7 kept-divergence review (2026-12-21)

### Runtime — the home-made STM (`vibe.core.stm`) is not GHC STM and is being replaced

**Spec reference:** none. Haskell: GHC STM through io-classes `MonadSTM`. Commits are atomic; `retry` blocks only the calling thread until its read set changes, without a limit; `orElse` composes. `ChainSel` publishes the chain, LedgerDB tip, invalid set and followers in one transaction; the mempool's `InternalState` is a `TVar`, and `addTx` blocks in STM until there is space (`Ouroboros/Consensus/Mempool/Update.hs`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** as above: no reader ever sees half of a commit.

**Delta:** `packages/vibe-core/src/vibe/core/stm.py` uses one process-wide commit lock and condition. Any commit wakes every waiting `retry`, which also polls every second; `atomically` gives up after 1000 retries; there is no `orElse`; a `retry` blocks its whole OS thread, which is a whole event loop on a network thread. `_commit` writes `TVar`s one at a time while `TVar.value` reads without the lock, so a bare reader can see a half-applied commit, and direct `TVar._write` calls bypass transactions and never wake waiters.

**Implications:** a reader that combines separately read `TVar`s can pair a tip with the wrong nonce or stake; a blocking mempool `addTx` built on `retry` would fail after 1000 unrelated wake-ups where Haskell blocks for ever; a `retry` on a loop thread freezes every peer on that loop. **This corrects the earlier "Gaps Already Fixed" table, which listed STM consistency as ADDRESSED.** Per C3, chain-selection state is published as one immutable snapshot swapped under the chain-selection lock (see [storage](gaps/storage.md#storage-chaindb-and-ledgerdb-publish-state-through-one-immutable-snapshot-swap-not-stm)), so readers take one consistent object instead of several `TVar`s. Any remaining user of `vibe.core.stm` (for example the mempool and kernel contracts) must not depend on the defects above.

**Status:** being replaced (C3). Previously undocumented.

**Discovered during:** M7 kept-divergence review (2026-12-21)

### Runtime — CPython's garbage collector runs with no memory policy

**Spec reference:** none. Haskell: the RTS flags above; the idle GC is off and `--disable-delayed-os-memory-return` makes RSS track the live heap.

**Era:** all

**Spec says:** nothing.

**Haskell does:** tunes its GC for a predictable RSS.

**Delta:** vibe-node does no `gc` tuning. `node/resource_limits.py`, a soft-limit `gc.collect()` monitor that production code never imported, was deleted in M7.2.11b, after `node/memory_tracker.py`, a peak-RSS ring buffer, in M7.2.11a. Only measurement is in place: the external sampler (M7.0.13), the node's own current-RSS tracer (`node/resources.py`, started by the run shell since M7.2.11b) and the C2 memory gate.

**Implications:** this bears directly on criterion 6. CPython object overhead and heap fragmentation are unmanaged until measurement shows what to tune.

**Status:** kept, documented here; no decision yet.

**Discovered during:** M7 kept-divergence review (2026-12-21)

### Runtime — no `SIGHUP` or `SIGUSR1` handlers

**Spec reference:** none. Haskell: `cardano-node/src/Cardano/Node/Run.hs` `installSigHUPHandler` (re-read the topology, update block forging, restart the RPC server); cardano-diffusion `Handlers.hs` `sigUSR1Handler` (dump peer state).

**Era:** all

**Spec says:** nothing.

**Haskell does:** reloads the topology and the forging credentials on `SIGHUP`, and logs peer state on `SIGUSR1`.

**Delta:** `node/run.py` installs only a `SIGTERM` handler (`SystemExit(0)`, as Haskell's `ExitSuccess`) and a `SIGINT` handler (`KeyboardInterrupt`, as GHC's `UserInterrupt`); both drop the signal once the node is already ending, as GHC's masking does. `SIGHUP`'s default action terminates vibe-node.

**Implications:** operational only: no effect on validity or tip. A KES rotation needs a restart, and an operator's `SIGHUP` stops the node instead of reloading it.

**Status:** kept, documented here; no decision yet.

**Discovered during:** M7 kept-divergence review (2026-12-21)

### Runtime — modules are imported on the main thread before worker threads start

**Spec reference:** none. Haskell: no counterpart (GHC binaries are statically linked).

**Era:** all

**Spec says:** nothing.

**Haskell does:** nothing comparable.

**Delta:** `node/run.py` `_preimport_modules()` imports the crypto, network, serialization and STM modules before any thread starts, to avoid CPython import-lock deadlocks. Lazy imports inside functions remain elsewhere.

**Implications:** no protocol effect. A new lazy import in a worker thread can still deadlock.

**Status:** kept, documented here.

**Discovered during:** M7 kept-divergence review (2026-12-21)

### Crypto — Ed25519 and KES through PyNaCl, VRF through our own libsodium extension

**Spec reference:** RFC 8032 (Ed25519), draft-irtf-cfrg-vrf-03 (Praos VRF); Haskell: cardano-crypto-class and cardano-crypto-praos call libsodium through `foreign import ccall`, linked to the IOG libsodium fork cardano-node 11.2.4 pins (`input-output-hk/libsodium` `dbb48cce`).

**Era:** Shelley onwards

**Spec says:** RFC 8032 leaves some verification edge cases to the implementation.

**Haskell does:** every Ed25519, KES and VRF verdict comes from libsodium (the IOG fork for VRF).

**Delta:** the VRF runs in `crypto/_vrf_native.cpp`, a pybind11 extension with the IOG libsodium (`vendor/libsodium-iog`, whose code matches `dbb48cce`) compiled in statically. On `main`, Ed25519 still goes through three backends (`cryptography`/OpenSSL, PyNaCl and pycardano). Per B4, Ed25519 and KES use **PyNaCl** (libsodium) after a differential test against Haskell's verdicts, and #179 narrows to the VRF-only extension.

**Implications:** the VRF runs the same C code as Haskell; only the binding differs. Ed25519 edge cases (non-canonical points and scalars, small-order keys) must give Haskell's verdicts; the differential test must show that PyNaCl's libsodium build agrees with the IOG build before the other backends are removed.

**Status:** being replaced (B4) for Ed25519; kept by decision for VRF.

**Discovered during:** M7 kept-divergence review (2026-12-21)

### Crypto — hash functions come from `hashlib` and pycryptodome

**Spec reference:** BLAKE2b (RFC 7693), SHA-256, SHA3-256, Keccak-256, RIPEMD-160; Haskell: cardano-crypto-class (BLAKE2b-224/256 and SHA-256 through libsodium; SHA3-256, Keccak-256 and RIPEMD-160 through crypton), reused by `PlutusCore.Crypto.Hash`.

**Era:** all

**Spec says:** standard digests.

**Haskell does:** as above.

**Delta:** CPython `hashlib` (`blake2b`, `sha256`, `sha3_256`) across the node, and pycryptodome for Keccak-256 and RIPEMD-160 in the Plutus builtins.

**Implications:** the digests are byte-identical. The only exposure is misuse (SHA3 versus Keccak, the wrong RIPEMD call), which the Plutus conformance cases cover.

**Status:** kept by decision.

**Discovered during:** M7 kept-divergence review (2026-12-21)

### Era coverage — pre-Conway validation is deferred (genesis sync only)

**Spec reference:** the Byron, Shelley, Allegra, Mary, Alonzo and Babbage formal ledger specs; the TPraos specification. Haskell: the full Cardano hard-fork combinator: Byron (PBFT, the Byron ledger, extended-Ed25519 and redeem witnesses, EBBs), TPraos for Shelley to Alonzo (`Cardano.Protocol.TPraos.Rules.Overlay`, two VRF certificates per header, the overlay schedule), every era's rules and decoders at its `eraProtVerLow`, and the Alonzo and Babbage `TxInfo` translations.

**Era:** Byron to Babbage

**Spec says:** each era's rules apply to its blocks.

**Haskell does:** validates every historical era during a genesis sync.

**Delta:** vibe-node targets Conway and starts from a Mithril snapshot or a Conway epoch-0 devnet. Byron blocks are decoded for storage only (module 2.13). Pre-Conway transaction decoders (1.15, VNODE-561), TPraos validation (3.18, VNODE-585), the Byron ledger and PBFT (4.27, VNODE-584) and Alonzo/Babbage `TxInfo` (5.11, VNODE-575) are DEFER-LOW and in the Backlog; until then, Praos nonce handling would be applied to TPraos-era headers. The pycardano fork's pre-Conway gaps (genesis delegation and MIR certificates, the `PParamsUpdate` inside `Update`) are not DEFER-LOW: VNODE-687 (M7.1.4e) owns them.

**Implications:** a genesis sync of preview or preprod would not validate pre-Conway blocks as Haskell does, so criterion 1 relies on the Mithril-snapshot route, which the challenge allows. Live Conway validity is unaffected.

**Status:** kept by decision (DEFER-LOW in the rework plan).

**Discovered during:** M7 kept-divergence review (2026-12-21)

### Era coverage — Dijkstra (protocol version 12), PlutusV4 and Leios BLS keys fail loudly until the upgrade track

**Spec reference:** the Dijkstra-era ledger; Haskell: cardano-node 11.2.4 includes Dijkstra (`eraProtVerLow` 12), plutus 1.71 PlutusV4, batch-7 builtins and Plutus Core 1.2.0 at protocol version 12, and cardano-crypto-leios 0.3.0.0 (`mkLeiosCommittee` checks each seat's BLS12-381 proof of possession; the Dijkstra POOL rule rejects invalid ones). `cardano-testnet`'s default devnet is Dijkstra from epoch 0 (`Testnet/Defaults.hs`, `ExperimentalHardForksEnabled`, `TestDijkstraHardForkAtEpoch 0`).

**Era:** Dijkstra

**Spec says:** defines the Dijkstra rules.

**Haskell does:** runs Dijkstra on the default `cardano-testnet` devnet.

**Delta:** vibe-node decodes the version-12 gates but has no Dijkstra block, transaction, header or rule types; era tag 8 or a protocol-version-12 ledger raises `UnsupportedEra`. PlutusV4 and batch 7 exist only in the availability tables. The Leios committee and pool BLS keys are held as raw bytes for the codecs; there is no proof-of-possession check.

**Implications:** no effect on the 11.2.4 Conway repair target. The default `cardano-testnet` devnet, which the claim targets (plan decision D1), cannot be joined until the upgrade track lands, so the upgrade track is mandatory before any claim.

**Status:** kept by decision until the upgrade track.

**Discovered during:** M7 kept-divergence review (2026-12-21)

### Node configuration — Haskell settings vibe-node refuses at startup

**Spec reference:** none. Haskell: cardano-node 11.2.4 `cardano-node/src/Cardano/Node/Configuration/POM.hs` and `Types.hs`: `ConsensusMode` (`GenesisMode`), `NodeDatabasePaths = OnePathForAllDbs | MultipleDbPaths` (the ImmutableDB on one path, the volatile, ledger and GSM data on another), `--validate-db`, `KESAgentSocketPath`, `ExperimentalHardForksEnabled` (Dijkstra), `LedgerDB.Backend: V2LSM` (`POM.hs:543-550`), `DiffusionMode: InitiatorOnly`, `--shutdown-ipc` and `--shutdown-on-*-synced`, the trace-forwarder socket, the cardano-rpc gRPC server, more than one leader credential (`--bulk-credentials-file`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** acts on each of these settings.

**Delta:** vibe-node parses all of them exactly as Haskell does (`vibe.cardano.node.parsers`, `pom`, `cardano_config`), then `vibe.cardano.node.__main__.check_supported` refuses every one it does not implement: the node prints the reason and exits with status 1 before it opens a socket or a database. `KESAgentSocketPath` is refused by `read_leader_credentials` (`KESAgentNotSupported`). The official mainnet and preview `config.json` files set `ConsensusMode: GenesisMode`, so they are refused as published; a copy with `PraosMode`, which changes no hash, runs. `CheckpointsFile` is read and checked against `CheckpointsFileHash` but the checkpoints are not enforced during chain selection (see [the consensus entry](gaps/consensus.md#consensus-praos-mode-only-no-genesis-mode-gsm-peras-behaviour-block-diffusion-pipelining-or-checkpoint-enforcement)). `--shelley-bls-key` is ignored, as in 11.2.4. Settings that change no behaviour of a Praos relay or producer (`TraceOptions`, `HermodTracing`, the EKG and Prometheus endpoints) are accepted and ignored. Until module 6.9 the node runs the pre-M7 LedgerDB (`storage/ledger.py`); 6.9 switches it to the V2 LedgerDB over the sqlite ledger store.

Every other setting is parsed and validated as Haskell does (a malformed value stops the node at the same JSON path as Haskell; for `ConsensusMode` and `LowLevelGenesisOptions` the message text is not yet aeson's, see [the consensus entry](gaps/consensus.md#consensus-genesis-configuration-aesons-decode-error-texts-are-not-ported)), but the runtime receives only the Shelley genesis values, the listening address and port, the socket path, the database path and the leader credentials. The settings below are therefore accepted and **not yet acted on**; each changes behaviour in Haskell, and each has an owner:

| Setting | Haskell effect | Wired by |
|---|---|---|
| `ExperimentalProtocolsEnabled` | offers the experimental N2N/N2C versions (`Run.hs:523, 560-586`) | handshake version tables (M7.8.1, M7.7.4) |
| `RequiresNetworkMagic` | Byron `configReqNetMagic` (`Protocol/Byron.hs:96`) | HFC protocol parameters (M7.3.7) |
| `Test*HardForkAtEpoch`, `Test*HardForkAtVersion` | `TriggerHardForkAt*` per era (`Protocol/Cardano.hs`) | HFC protocol parameters (M7.3.7) |
| `MempoolCapacityBytesOverride`, `--mempool-capacity-override`, `MempoolTimeoutSoft/Hard/Capacity` | mempool capacity and the per-tx validation timeouts (`Run.hs:411-414, 525`) | mempool (M7.8.3, M7.8.7) |
| `PeerSharing` | the peer-sharing protocol's mode | peer sharing (M7.7.5) |
| `TxSubmissionLogicVersion`, `TxSubmissionInitDelay` | tx-submission inbound logic and its start delay | tx-submission inbound (M7.7.6); the V2 logic is NEW |
| `LedgerDB.Snapshots`, `QueryBatchSize` (and the legacy `SnapshotInterval`, `NumOfDiskSnapshots`) | LedgerDB snapshot policy and range-query batch size | LedgerDB (M7.6) |
| `MaxConcurrencyBulkSync`, `MaxConcurrencyDeadline` | block-fetch concurrency | block-fetch decision (M7.7.10) |
| `ChainSyncIdleTimeout`, `ProtocolIdleTimeout`, `TimeWaitTimeout`, `EgressPollInterval`, `ResponderCoreAffinityPolicy` | protocol and connection timeouts, mux fork policy | driver limits and diffusion wiring (M7.7.3, M7.7.12) |
| `TargetNumberOf*`, `SyncTargetNumberOf*`, `MinBigLedgerPeersForTrustedState`, `AcceptedConnectionsLimit` | peer-selection governor and connection manager | the sync targets and `MinBigLedgerPeersForTrustedState`: M7.7.18 (Genesis mode, 2026-12-29); the rest NEW (NET-15), outside the repair |
| `CheckpointsFile` | checkpoints enforced in chain selection | none: enforcement is out of scope (consensus entry above) |

**Implications:** only the refused settings stop the node; the settings in the table are silently not acted on until their owner wires them, so a configuration that changes one of them from its default makes vibe-node behave differently from a Haskell node with the same file. Tracing settings are ignored by design. Every refusal is a feature still to build if the evaluator relies on it; `GenesisMode` is the one the official files use.

**Status:** kept by decision; D1 requires the loud refusal. *2026-12-29:* the `GenesisMode` refusal is being replaced: Elder chose to implement Genesis mode as 11.2.4 runs it (M7.3.19, VNODE-783, [design](../development/genesis-mode.md)). The refusal stays until M7.3.19e, which first accepts only `LocalRootsOnly` topologies and lifts it fully after M7.7.18. The other refusals are unchanged.

**Discovered during:** M7 kept-divergence review (2026-12-21); refusals implemented in M7.2.9.

### Node configuration — the envelope format is resolved by a port of the cardano-config subset the node uses

**Spec reference:** none. Haskell: `cardano-node/src/Cardano/Node/Configuration/CardanoConfigResolve.hs` (`classifyConfigurationFile`) and `CardanoConfigAdapter.hs` in cardano-node 11.2.4; the `cardano-config` package 2.2.3.0 (`Cardano.Configuration`, with `resolveConfiguration` and `defaultConfigChecks`; `Cardano.Configuration.CliArgs`; `Cardano.Configuration.File.*`; the `defaults/config.{relay,blockproducer}.json` role defaults), which is a dependency of the node but not one of our vendored submodules.

**Era:** all

**Spec says:** nothing.

**Haskell does:** reads both dialects. A file with a top-level `Configuration` key is an envelope: cardano-config merges it over the relay or block-producer defaults, reads every genesis file and checks its hash while parsing, runs `defaultConfigChecks`, and the adapter turns the result into a `PartialNodeConfiguration` that goes through `makeNodeConfiguration`. Any other file is read by `POM`. Its own test `cardano-config-compare` checks that the 11.2.4 legacy and envelope mainnet files give the same `NodeConfiguration` except the LedgerDB snapshot policy and the Byron protocol-version fields.

**Delta:** `vibe.cardano.node.cardano_config` ports the parts the node uses: classification, the format version (1 and 2; version 1 files are read as version 2 without cardano-config's migration step), role defaults, the deep merge, the hash-checked genesis reads, the CLI socket override, the refusal of node-only flags, the AcceptedConnections and genesis-hash checks of `defaultConfigChecks`, and the adapter. Not ported: the `HermodTracing` section (ignored), the configuration linter, and the version-1 migration. Our comparison test reproduces `cardano-config-compare` and finds the same three differing fields. The genesis files are decoded by the typed decoders of M7.3.7 and the genesis errors print as cardano-config prints them (goldens in `tests/conformance/vectors/node/genesis/errors.json`); the order hash-then-decode inside cardano-config is assumed from `readGenesisAny`, and a Dijkstra genesis error is reported under the `Protocol` section, both unverified because no recorded case exercises them. `Consensus.LowLevelGenesisOptions` is decoded with the legacy dialect's `FromJSON GenesisConfigFlags` (`Orphans.hs:49-59`); cardano-config's own decoder and its defaults for a GenesisMode envelope with no such object are unverified, and they are what the official files use (M7.3.19a; open question Q7 on the [Genesis mode page](../development/genesis-mode.md) measures the 11.2.4 binary).

**Implications:** the official 11.2.4 preview, preprod and mainnet files resolve to the same `NodeConfiguration` as in Haskell. A version-1 envelope that needs migration, or a field only the linter rejects, could still be read differently. `cardano-config` should be vendored at the commit cardano-node 11.2.4 pins (2.2.3.0) so the port can be checked line by line.

**Status:** implemented in M7.2.9; the vendoring of `cardano-config` is open.

**Discovered during:** M7 kept-divergence review (2026-12-21); implemented in M7.2.9.

### Node configuration — Byron leader credentials are read, not decoded

**Spec reference:** none. Haskell: `cardano-node/src/Cardano/Node/Protocol/Byron.hs:125-152` (`readLeaderCredentials`: reads the delegation certificate and the Byron signing key, and checks that the certificate delegates to that key).

**Era:** Byron

**Spec says:** nothing.

**Haskell does:** builds `ByronLeaderCredentials` and can forge Byron (PBFT) blocks with them.

**Delta:** `vibe.cardano.node.protocol.byron.read_leader_credentials` enforces the same pairing errors and reads both files, but does not decode them or check the delegation; vibe-node does not forge Byron blocks.

**Implications:** none on any network past Byron; a cardano-testnet devnet that passes the Byron flags starts, and the files are reported as unused.

**Status:** kept, documented here.

**Discovered during:** M7.2.9

### Genesis files — JSON syntax error messages

**Spec reference:** none. Haskell: aeson `eitherDecodeStrict'` (attoparsec parser) in `readGenesisAny`, cardano-node `Cardano/Node/Protocol/Shelley.hs:118-138`.

**Era:** Shelley, Alonzo, Conway (genesis files)

**Spec says:** nothing.

**Haskell does:** a file that is not JSON is a `GenesisDecodeError` with attoparsec's text, e.g. `Unexpected end-of-input, expecting JSON value`.

**Delta:** vibe-node refuses the same files with the same error constructor, but the text is Python's `json` message (`Expecting value: line 47 column 19 (char 1318)`). Every message of a *well-formed* file that does not decode (missing key, wrong type, out-of-range value, bad hash, bad date, cost-model size) is aeson's exact text and path, and a repeated key keeps its first value as in aeson: 256 of the 270 recorded cases match line for line (the other 14 are the strict xfails named in this and the next three entries).

**Implications:** start-up only; the node refuses exactly the files Haskell refuses. Registered as strict xfails (`tests/conformance/divergences/consensus.toml`, `*_bad_json`).

**Status:** kept; owner M7.2.10c (VNODE-677, lane S2), which ports aeson's syntax-error texts (the strict xfails' `owner_branch` is `m7.2.10c-aeson-error-texts` since the M7.4.18 verification, wave V). Held off under the scope rule ([milestones](../development/milestones.md#held-off-with-owner-and-tracking)).

**Discovered during:** M7.3.7

### Byron genesis — canonical-JSON parse error messages

**Spec reference:** none. Haskell: canonical-json `parseCanonicalJSON` (Parsec) in cardano-ledger `Cardano/Chain/Genesis/Data.hs:164-181`.

**Era:** Byron (genesis file)

**Spec says:** nothing.

**Haskell does:** reports `GenesisDataParseError "(line L, column C):\nunexpected …\nexpecting …"`, Parsec's merged expectations.

**Delta:** vibe's canonical-JSON parser accepts and rejects the same bytes (it is a port of the grammar) but reports `byte N: unexpected …; expecting …`. Schema errors (`GenesisDataSchemaError (SchemaError {seExpected = …, seActual = …})`) match exactly.

**Implications:** start-up only. Strict xfails `*/byron_bad_json`.

**Status:** kept; owner M7.4.27 (VNODE-584, DEFER-LOW), with the other Byron genesis divergences (moved from m7.4.18 in its wave V verification).

**Discovered during:** M7.3.7

### Byron genesis — only the fields the node uses are schema-checked

**Spec reference:** none. Haskell: `FromJSON m GenesisData` (cardano-ledger `Cardano/Chain/Genesis/Data.hs:85-102`) and `FromJSON m ProtocolParameters` (`Cardano/Chain/Update/ProtocolParameters.hs:144-160`).

**Era:** Byron

**Spec says:** nothing.

**Haskell does:** decodes the whole document: stakeholders, heavy delegation certificates, non-AVVM balances, the 14 protocol parameters and the AVVM distribution.

**Delta:** `vibe.cardano.node.protocol.byron.byron_genesis_data` checks every field is present in Haskell's order and types `startTime`, `protocolConsts.k`, `protocolConsts.protocolMagic` and `blockVersionData.slotDuration` (the values the node uses); the contents of the maps and the other protocol parameters are not type-checked. `slotDuration` is read as Haskell reads it, with GHC's `Read Natural` (cardano-prelude `parseJSString (readEither . Text.unpack)`, ported from base 4.18.3.0 in `vibe.cardano.node.protocol._ghc_read`: spaces, parentheses, `0x`/`0o` literals, `-0`; the same `seActual` text on failure; goldens `*/byron_sd_*` and `read_natural.json`). Byron `k = 0` is refused after every file is read (Haskell's `fromByronBlockCount` calls `error` lazily when the consensus config is first forced, after the database opens; the message is the same, GHC's `CallStack` lines are not printed).

**Implications:** a Byron genesis with a well-formed shape but a malformed delegation certificate or balance is accepted by vibe and refused by Haskell (`GenesisDataSchemaError (SchemaError {seExpected = "RedeemVerificationKey" | "Address" | "AbstractHash Blake2b_224 VerificationKey", …})`). No official network has one; vibe does not validate Byron blocks. Strict xfails `*/byron_avvm_bad`, `*/byron_nonavvm_bad`, `*/byron_heavy_bad` (owner m7.4.27, the Byron ledger).

**Status:** kept (Byron is deferred).

**Discovered during:** M7.3.7

### Genesis files — `initialFunds` coins are checked only at injection

**Spec reference:** none. Haskell: `FromJSONKey Addr` (cardano-ledger-core `Cardano/Ledger/Address.hs`, `decodeAddr`).

**Era:** Shelley (genesis file)

**Spec says:** nothing.

**Haskell does:** decodes each `initialFunds` key as an address and refuses a malformed one (`Decoding Hash: Not enough bytes supplied: 0. Expected: 28`). A negative `initialFunds` coin decodes, and the node dies when it builds the initial ledger state (`mkBasicTxOut`, Shelley `Transition.hs:654`): `Illegal value in TxOut: MaryValue (Coin (-1)) …` from the Alonzo `TxOut` (a Conway devnet) or `Illegal Value in TxOut: …` from the Babbage one (the legacy compare configuration), each with a `CallStack`.

**Delta:** since M7.1.4 vibe decodes each key with `decodeAddr` (`vibe.cardano.ledger.core.address.decode_addr`, through the pycardano fork's strict address parser) and refuses a malformed one with Haskell's text; the `*/shelley_initialfunds_badaddr` goldens pass. The funds are injected under `serialiseAddr` of the decoded address, as Haskell re-serialises it, so the pseudo input (`initialFundsPseudoTxIn`) is Haskell's for a non-minimal pointer too. Since M7.4.18 the `staking` pool parameters and Conway's `delegs`/`initialDReps` values are typed (`StakePoolParams`, `Delegatee`, `DRepState`). A coin outside `Word64` is refused when the funds are injected (`register_initial_funds`) with the Conway text `Illegal Value in TxOut: MaryValue (Coin (-1)) (MultiAsset (fromList []))`, measured with the 11.2.4 ledger (`tests/conformance/vectors/node/genesis/injection.json`). The node injects into whatever era the chain starts in, so a configuration that starts in Alonzo gets the Alonzo text (`Illegal value …`); vibe's injection is Conway's only. vibe's start-up does not build the initial ledger state yet (`protocol_info_cardano`, m7.3.16), so the node still starts.

**Implications:** a testnet genesis with a negative coin starts on vibe and not on Haskell. Strict xfail `*/shelley_initialfunds_neg_coin` (m7.3.16, which builds the initial state at start-up).

**Status:** open; owner m7.3.16 (start-up). The address part closed with M7.1.4.

**Discovered during:** M7.3.7

### Genesis files — injection payload errors are not all checked against the node

**Spec reference:** none. Haskell: the `FromJSON` instances of `StakePoolParams`, `StakePoolRelay`, `PoolMetadata`, `BlsKey` (cardano-ledger-core `Cardano/Ledger/State/StakePool.hs:345-394, 502-515, 589-604`), `Credential` (`Credential.hs:159-190`), `DRep` and `DRepState` (`DRep.hs:142-155, 213-221`), Conway `Delegatee` (`Conway/TxCert.hs:401-409`); cardano-base `Cardano.Base.IP` (`IP.hs:63-67, 96-100`), iproute 1.7.15 `Data.IP.Addr` (`Read IPv4`/`Read IPv6`), base16-bytestring 1.0.2.0 `decode`.

**Era:** Shelley, Conway (genesis files)

**Spec says:** nothing.

**Haskell does:** decodes each payload field by field. A relay or an object credential is an `asum` of alternatives, so when none parses the error is aeson's `empty`. An IP address is read with iproute's `Read` instance, an appar parser: `<|>` resumes where the left side failed, `many` succeeds at a failure point, only `' '` is skipped before an address, and trailing Haskell `isSpace` characters are allowed after an IPv6 address (`"::1:"` and `" ::1\n"` read; `"fe80::1%eth0"` and `"\t1.2.3.4"` do not). `parseJsonBase16` checks the byte length before the characters (`invalid bytestring size`). A BLS key goes through `rawDecodeFixedSized`, which uncompresses the point, checks the group and refuses infinity. A list's error names `[]`.

**Delta:** none left that was measured. The 1,712 vectors of `tests/conformance/vectors/node/genesis/payloads.json` (hand-picked boundaries for every payload type, 1,500 seeded IP strings, valid and invalid BLS points), recorded by `vibe.tools.oracle.genesis_payload_oracle` with the 11.2.4 ledger packages in GHCi, give the same acceptance, the same address and the same aeson text in vibe (`tests/conformance/test_genesis_payload_goldens.py`). vibe ports iproute's parser and appar's combinators exactly (`vibe.cardano.ledger.core._iproute`), base16-bytestring's decoder (`genesis_json.base16_decode`, also used for the `initialFunds` key errors), and checks BLS points with the same pyblst calls as the ledger-state CBOR decoder.

**Implications:** none known. The vectors are a sample: an input outside them could still differ.

**Status:** closed by measurement (M7.4.18 review).

**Discovered during:** M7.4.18

### Genesis files — injection file parse errors are not json-stream's

**Spec reference:** none. Haskell: `foldInjectionData` (cardano-ledger `eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs:874-937`), json-stream 0.4.6.1 `objectItems value`.

**Era:** Shelley, Conway (genesis files)

**Spec says:** nothing.

**Haskell does:** streams an `InjectionFromFile` source in 64 KiB chunks, hashes each chunk with Blake2b-256 and parses the object's items one at a time with json-stream. A bad key or value gets aeson's text (`Failed to parse key from text: …`, `Failed to parse value for key …`). The hash is compared after the fold, and only covers the chunks read before the parser finished. Measured with the 11.2.4 ledger (`tests/conformance/vectors/node/genesis/injection.json`): text after the closing `}` is never read, and neither is any chunk after the one holding it, so a file larger than 64 KiB whose object ends in its first chunk only matches the Blake2b-256 of that first chunk, not of the whole file; a file that is an array or a string (`[]`, `[1,}`, `"x"`) folds no items and succeeds; a repeated key inside an item keeps its first value; a key that is not UTF-8 is `JSON parse error: Cannot decode input: Data.Text.Internal.Encoding.decodeUtf8: Invalid UTF-8 stream`; other bad JSON is `JSON parse error: ` and json-stream's text (`aeValue - unexpected token: ObjectEnd ""`). A file that is empty, blank, unterminated, or a bare number or literal makes json-stream ask for more input after the end of the file, and the fold never returns (`go (cont BS.empty) (pure ())`, Genesis.hs:917-921): the node hangs at start-up.

**Delta:** vibe streams the same chunks, hashes the same bytes, folds the same pairs in file order and handles the framing above the same way (`vibe.cardano.ledger.eras.shelley._injection`). Two differences remain. For bad JSON other than invalid UTF-8, vibe prints its own text after `JSON parse error: `. For the inputs on which Haskell hangs, vibe stops with an `InjectionParseError`.

**Implications:** start-up only, test networks only. A broken injection file stops both nodes (or hangs Haskell's), with a different message.

**Status:** kept.

**Discovered during:** M7.4.18

### Genesis initial state — the devnet epoch-0 state comes from the era translations, not createInitialState alone

**Spec reference:** none. Haskell: ouroboros-consensus `Ouroboros/Consensus/Cardano/Node.hs:883-958` (`mkInitExtLedgerStateCardano`), `:398-411` (`seedInitialStakeSnapshots`); cardano-ledger `eras/conway/impl/src/Cardano/Ledger/Conway/Translation.hs:160-175` (`translateGovState`).

**Era:** Conway (devnet start-up)

**Spec says:** nothing about how a test network's first state is built.

**Haskell does:** a devnet node starts from the Byron genesis state, translates it through every era at epoch 0 (Conway's `translateGovState` sets the committee and the constitution), runs `injectIntoTestState` on the Conway state, and then seeds the set and go snapshots from the mark (`seedInitialStakeSnapshots`). The ledger's `createInitialState`, which the ledger's tests and benchmarks use, builds the state directly from the genesis and leaves the committee empty and the constitution at its default.

**Delta:** M7.4.18 ports `createInitialState` and the whole injection (`vibe.cardano.ledger.eras.conway._transition`). The translation chain is m7.3.15's and the start-up path m7.3.16's. Until they land, vibe can build the state Haskell's ledger tooling builds, but not yet the devnet node's: that state has the committee and constitution from the Conway genesis, the set and go snapshots, and the Byron-translated parts. M7.4.13 ported `emptySnapShots`, `snapShotFromInstantStake` and `calculatePoolDistr`, so the injection now runs to the end. The state is measured: for 39 genesis cases (the conway devnet, its legacy-field form, every `processDelegation` branch, file sources with repeated keys, and the error cases) the 11.2.4 ledger's `createInitialState` plus `injectIntoTestState`, run in GHCi, gives the same reserves, UTxO, instant stake, accounts, pools and delegators, DReps and their delegators, protocol parameters and governance defaults as vibe, or the same error text (`tests/conformance/vectors/node/genesis/injection.json`). The `PoolDistr` and mark snapshot `resetStakeDistribution` sets are equal too, on all 17 cases that succeed (m7.4.13).

**Implications:** the devnet's sigma = 0 at epoch 0 (EPOCH-16) was fixed once m7.3.15 and m7.3.16 landed on top of this module and m7.4.13. The oracle check is done (M7.4.18 verification, wave V): vibe's `pInfoInitLedger`, built from the 11.2.4 `conway` devnet's `env/` with block 0 (empty, slot 0) applied through the M7.4.25 ledger glue in both `tickThenApply` and `tickThenReapply`, writes the `state` file (the whole `ExtLedgerState`, `NewEpochState` included) and the `tables` file byte for byte as db-analyser 11.2.4 wrote them after block 0 (`tests/conformance/test_genesis_block0_state.py`, against `tests/conformance/vectors/block/devnet-conway-chain/snapshot/0_db-analyser`).

**Status:** closed (M7.4.18, EPOCH-16).

**Discovered during:** M7.4.18

### Genesis files — zero era parameters are refused at start-up, not lazily

**Spec reference:** none. Haskell: the hard-fork combinator's time and slot arithmetic (ouroboros-consensus `Ouroboros/Consensus/HardFork/History/Qry.hs`, `EraParams`), forced lazily once the node is running, not while the configuration and genesis files are read.

**Era:** Byron, Shelley (genesis files)

**Spec says:** nothing; the slot length and epoch length are assumed positive.

**Haskell does:** decodes a Byron `blockVersionData.slotDuration` of `"0"`, a Shelley `slotLength` that floors to 0 µs, and a Shelley `epochLength` of 0 without complaint, carries on starting, and dies when the values are first divided by: `cardano-node: Ratio has zero denominator` (the two slot lengths) or `cardano-node: divide by zero` (the epoch length), exit 1, in both configuration dialects.

**Delta:** `vibe.cardano.node.__main__.runtime_config` refuses the same three values with the same text while it builds the runtime configuration, before the database opens rather than after. When more than one is zero, 11.2.4 dies on the epoch length first (measured: Byron `slotDuration` `"0"` with `epochLength` 0, and `epochLength` 0 with `slotLength` 1e-7, both print `divide by zero` in both dialects), so vibe checks the epoch length first, then the two slot lengths (which print the same text in either order).

**Implications:** none for a valid configuration; a broken one stops on both nodes with the same message (goldens `*/byron_slot_duration_zero`, `*/byron_sd_neg_zero`, `*/shelley_slot_len_ns`, `*/shelley_epoch_length_zero`, `*/zero_byron_sd_and_epoch_len`, `*/zero_epoch_len_and_slot_ns`, `*/zero_byron_sd_and_slot_ns`).

**Status:** kept.

**Discovered during:** M7.3.7 (review round 1)

### Genesis files — `systemStart` below a microsecond, Dijkstra genesis not decoded

**Spec reference:** none. Haskell: aeson `FromJSON UTCTime` (picosecond `UTCTime`); `DijkstraGenesis` `FromJSON` (cardano-ledger `eras/dijkstra`).

**Era:** Shelley; Dijkstra

**Spec says:** nothing.

**Haskell does:** keeps a `systemStart` fraction to the picosecond; decodes a configured Dijkstra genesis.

**Delta:** vibe parses the same date grammar with the same messages (22 recorded date cases match) but keeps the fraction to the microsecond (Python `datetime`), and years outside 1..9999 are refused. A configured Dijkstra genesis is read and hash-checked but decoded only as a JSON object: vibe never enters Dijkstra.

**Implications:** none on any published network (whole-second start times, no Dijkstra genesis outside experimental devnets).

**Status:** kept.

**Discovered during:** M7.3.7

### Node configuration — start-up error output

**Spec reference:** none. Haskell: cardano-node `Cardano/Node/Run.hs` (`runNode`), `Cardano/Node/Protocol/Cardano.hs:276-317` (`prettyError`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** for a genesis error in the legacy dialect prints cardano-config's own attempt (`cardano-config: failed to parse the node configuration (ignored): …`), then the error's `Show`, then `cardano-node: <prettyError>`; an `error` call adds GHC's `CallStack`.

**Delta:** vibe prints the `Show` line and the `prettyError` line with `vibe-node:` as the program name; the ignored cardano-config line and the `CallStack` are not printed.

**Implications:** cosmetic.

**Status:** kept.

**Discovered during:** M7.3.7

### Node configuration — the node-to-node listener binds one address family

**Spec reference:** none. Haskell: `gatherConfiguredSockets` (`cardano-node/src/Cardano/Node/Configuration/Socket.hs:128-208`, called from `Cardano.Node.Run.handleSimpleNode`) uses each of `--host-addr` and `--host-ipv6-addr` that is given, and when neither is given resolves the wildcard address and listens on both the IPv4 and the IPv6 result.

**Era:** all

**Spec says:** nothing.

**Haskell does:** listens on IPv4 and IPv6.

**Delta:** vibe-node listens on one address: `--host-addr`, else `--host-ipv6-addr`, else `0.0.0.0`. Port 0 (the default when `--port` is absent) asks the operating system for a port, as in Haskell.

**Implications:** an IPv6-only peer cannot reach a vibe-node started without `--host-ipv6-addr`. The N2N diffusion wiring (M7.7.12) owns the listener.

**Status:** kept, documented here.

**Discovered during:** M7.2.9

### Observability — stdlib logging and a home-made metrics endpoint instead of trace-dispatcher

**Spec reference:** none. Haskell: cardano-node 11.2.4 trace-dispatcher (`cardano-node/src/Cardano/Node/Tracing/`): hierarchical namespaces with per-namespace severity, detail and frequency (`TraceOptions`); EKG, a forwarder to cardano-tracer, and `PrometheusSimple` on `127.0.0.1:12798` with `cardano.node.metrics.*` names (for example `Mem.resident`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** as above.

**Delta:** `node/logging_config.py` uses Python's `logging` with ad-hoc event keys and ignores the severities, detail levels, frequency limiters and backends of `TraceOptions`. Of trace-dispatcher, M7.2.11b ports only what the memory metric needs. `node/trace_config.py` reads the root namespace's `PrometheusSimple` backend, `TraceOptionMetricsPrefix` and `TraceOptionResourceFrequency` as 11.2.4 reads them, in both configuration dialects. It refuses these configurations, as 11.2.4 does: an invalid `PrometheusSimple` string in any namespace, a frequency that is not an integer, a tracing setting of the wrong type, a legacy file with neither `TraceOptions` nor `Options`, and an envelope `HermodTracing` with neither. trace-dispatcher 2.13.4, which 11.2.4 builds, also reads the newer keys its `ToJSON` renders (`Options`, `MetricsPrefix`, `Forwarder`, `PrometheusSimpleRun`), but only when the legacy-key parse fails: with both `TraceOptions` and `Options`, a `TraceOptions` set that parses wins and `Options` is not looked at; under `Options` the `TraceOption*` keys are not read, and no newer key sets the resource frequency, so it is the default 1000. vibe-node reads them the same way. These were measured on the 11.2.4 binary (`tests/conformance/vectors/node/resources/prometheus_simple.json`, recorded by `vibe.tools.oracle.metrics_exposition_oracle`). The run shell starts `node/metrics.py` at that backend's host and port, `127.0.0.1` when it names none. With no such backend, as in the devnet configuration, it starts no endpoint. `Mem.resident` is served as `cardano_node_metrics_Mem_resident_int`: `# TYPE … gauge`, no `# HELP` line, an integer sample, and `# EOF` at the end. The name follows the prefix and `nosuffix`, and the content type is `text/plain;version=0.0.4;charset=utf-8`. What still differs:

- vibe-node serves none of cardano-node's other metrics (`rts_gc_*`, the other `cardano_node_metrics_*` names). It serves its own `vibe_node_*` metrics there instead, and a vibe-only `/health` route, where 11.2.4 answers 404.
- vibe-node answers with HTTP/1.0 and closes the connection. 11.2.4 answers with HTTP/1.1, keeps the connection open, adds a `Date` header and offers OpenMetrics by `Accept`.
- vibe-node accepts a backend string it does not know, where 11.2.4 refuses it. trace-dispatcher 2.13.4's list of backends is not vendored, and a false refusal would stop the node.
- vibe-node refuses an envelope whose `HermodTracing` is a file path. That case is not measured.
- vibe-node checks only that the forwarder settings (`TraceOptionForwarder`, `Forwarder`) and the `PrometheusSimpleRun` settings (`TracePrometheusSimpleRun`, `PrometheusSimpleRun`) are objects or null, not their fields. 11.2.4 refuses a bad field there, or falls back to the newer keys when it is in the legacy set.
- vibe-node logs no `Resources` trace message. The official configurations silence it.

The source trace-dispatcher 2.11.1 (the last copy in the cardano-node tree) differs from the 11.2.4 binary in two places, and vibe-node follows the binary. A `PrometheusSimple` backend under the namespace `Cardano` starts nothing: 2.11.1 strips a leading `Cardano` and would treat it as the root. An envelope with no `TraceOptionMetricsPrefix` has no prefix: the legacy dialect takes `defaultCardanoConfig`'s `cardano.node.metrics.` there.

**Implications:** not visible to consensus. A scraper finds `Mem.resident` on both nodes, under the same name and at the same address. Dashboards that read cardano-node's other metrics find nothing on vibe-node. The devnet needs a `PrometheusSimple` backend in its configuration before both nodes can be scraped.

**Status:** kept by decision (trace-dispatcher alignment is a NEW item in the rework plan).

**Discovered during:** M7 kept-divergence review (2026-12-21)

### Observability — the Resources tracer reports RSS only, and nothing off Linux

**Spec reference:** none. Haskell: `startResourceTracer` (`cardano-node/src/Cardano/Node/Tracing/Tracers/Resources.hs:19-37` at the pin) and trace-resources 0.2.4 at cardano-node commit `ca412103` (`trace-resources/src/Cardano/Logging/Resources.hs:11-23`, `Resources/Linux.hs:105-153`, `Resources/Darwin.hsc:87-109`, `Resources/Types.hs:21-43,121-160`).

**Era:** all

**Spec says:** nothing.

**Haskell does:** every `tcResourceFrequency` ms (default 1000) it reads a fifteen-field `ResourceStats`: GHC runtime figures (GC and mutator time, collections, allocated, live and heap bytes) and kernel figures (CPU ticks, RSS, block-I/O ticks, file-system bytes, threads; network bytes only with the `with-netstat` flag). On Linux `rRSS` is word 24 of `/proc/self/stat` times a fixed 4096 (`Linux.hs:130`, marked `TODO: this is really PAGE_SIZE`); on macOS it is `task_info`'s `resident_size`; on Windows the process memory counters; elsewhere 0. Each field is a metric (`Mem.resident` for the RSS) and the record is the `Resources` trace message.

**Delta:** `node/resources.py` carries `rRSS` only. On Linux it reads it exactly as Haskell does, the fixed 4096 included, so on a host whose pages are not 4 KiB it under-reports as the Haskell node does. Off Linux `read_resource_stats` returns `None`, so nothing is traced (vibe-node has no `task_info` or Windows binding; psutil is not a dependency). The tracer thread is forked on a `ResourceRegistry` (`fork_linked_thread`): linked to the owner as Haskell's `async` + `link` is, and cancelled when the registry closes, where Haskell's runs until the process ends.

**Implications:** the RSS that criterion 6 compares is the same quantity on both nodes on the Linux evaluation host: vibe reads the same `/proc/self/stat` field as cardano-node, and a Linux check (`packages/vibe-cardano/tests/node/linux_rss_check.py`) finds vibe's figure within one page of that field read independently around it. `VmRSS` agrees with it to within the kernel's per-CPU counter error: newer kernels sum every CPU's part for `/proc/<pid>/status` (`get_mm_counter_sum`) but read only the global count for `/proc/<pid>/stat` (`get_mm_rss`), so the field can trail `VmRSS` by up to one batch (`max(32, 2 × CPUs)` pages) per CPU for each of the three RSS counters. A CI runner measured it 51 pages under `VmRSS` once. On the devnet host, M7.0.13 found `VmRSS` equal to cardano-node's own `Resources` RSS for 361 of 361 pairs. The other fourteen metrics are absent, and vibe-node on macOS or Windows reports no RSS.

**Status:** kept (Elder, 2026-12-24): RSS only, read on Linux as Haskell reads it. Since M7.2.11b (VNODE-589) the run shell starts the tracer, as `initTraceDispatcher` does (Run.hs:248-257). `run_node` forks it on a registry that the main thread owns around the whole run shell, at `TraceOptionResourceFrequency` (1000 when unset), so it runs while the ChainDB opens and its failure ends the node. A macOS or Windows reader, or Haskell's other fourteen fields, would be new work under VNODE-589.

**Discovered during:** M7.2.11a (VNODE-666)

### Packaging — development and research tooling ships with the node

**Spec reference:** none. Haskell: `cardano-node` is one executable with node commands only; development tools are separate packages.

**Era:** all

**Spec says:** nothing.

**Haskell does:** as above.

**Delta:** the root package depends at runtime on `vibe-tools` (the research stack) and `pytest-benchmark`; `src/vibe_node/cli.py` mixes `serve` with database, ingest and research commands and auto-loads a `.env` file through an undeclared `python-dotenv`; vibe-cardano ships `httpx`, `rich` and test fakes in its runtime package.

**Implications:** no consensus effect. It enlarges the image and the attack surface, and the `.env` auto-load lets a stray file change node behaviour. D1 replaces `serve` with `cardano-node run`-style flags but does not split the tooling out.

**Status:** kept, documented here; no decision yet.

**Discovered during:** M7 kept-divergence review (2026-12-21)

## Entry Format

```markdown
## [Subsystem] — [Brief description of divergence]

**Spec reference:** [Document, section, page/equation number]
**Era:** [Which era this applies to]
**Spec says:** [What the spec defines]
**Haskell does:** [What the Haskell node actually implements]
**Delta:** [The specific difference]
**Implications:** [How this affects our implementation]
**Discovered during:** [Which phase/task uncovered this]
```
