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
**Status:** MISSING
**Our code:** `forge/block.py` — `blake2b(body_cbor)` (simple hash of entire body)
**Haskell:** `hashShelleySegWits` — merkle bonsai: `hash(hash(tx_bodies) || hash(witnesses) || hash(aux_data))` (3 parts for Shelley-Mary, 4 for Alonzo+)
**Impact:** Every forged block has wrong body_hash in header.

### Re-serialized CBOR for hash computation
**Status:** MISSING
**Our code:** `serialization/block.py` — re-encodes via `cbor2.dumps()` then hashes
**Haskell:** Preserves original bytes via `MemoBytes`/`Annotator` pattern
**Impact:** CBOR has multiple valid encodings. Re-serialization changes bytes, changing hashes. Works now because cbor2pure happens to produce compatible output for our simple blocks.

### Forged block body not segregated
**Status:** PARTIAL
**Our code:** `forge/block.py` `_build_block_body` — builds 4 arrays but tx_bodies contains raw CBOR blobs instead of extracted body maps; witnesses always empty
**Haskell:** Block body = `[tx_bodies, witnesses, aux_data_map, invalid_txs]` (parallel arrays)

### Era tag wrapper missing on forged blocks
**Status:** MISSING
**Our code:** `forge_block` outputs raw block array; no HFC era tag wrapping
**Impact:** Peers using HFC-aware decoding would reject our blocks.

---

## Priority 2: Chain Selection Correctness

### No candidate chain construction from successor map
**Status:** MISSING (Storage)
**Our code:** `chaindb.py` `add_block` — compares new block vs tip only
**Haskell:** `ChainSel.chainSelectionForBlock` constructs ALL maximal candidates from VolatileDB successor map
**Impact:** Multi-block forks arriving out of order are never re-evaluated.

### No ledger validation in chain selection
**Status:** MISSING (Storage)
**Our code:** Purely compares block numbers and VRF tiebreakers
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

### V3 ScriptContext uses ScriptPurpose not ScriptInfo
**Status:** MISSING (from earlier agent audit)
**Our code:** `plutus/context.py` `build_script_context_v3` uses V1/V2 ScriptPurpose
**Haskell:** V3 uses ScriptInfo (6 constructors, SpendingScript carries datum inline)

### V2/V3 TxOut missing 4th field
**Status:** PARTIAL
**Our code:** Always 3-field PlutusConstr (Address, Value, MaybeDatum)
**Haskell:** V2+ has 4 fields: Address, Value, OutputDatum (3-constructor sum), Maybe ScriptHash

### Reference script collection not implemented
**Status:** MISSING
**Our code:** No `indexedScripts` or `allInsScrts` that merges witness + reference scripts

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
| VRF leader value (blake2b_256("L" \|\| output)) | ADDRESSED |
| VRF nonce value (double-hashed "N" prefix) | ADDRESSED |
| 5-nonce model (evolving, candidate, lab, etc.) | ADDRESSED |
| Chain fragment (last k blocks in memory) | ADDRESSED |
| Follower state machine (fork switch rollback) | ADDRESSED |
| Nonce checkpoints (per-block snapshots) | ADDRESSED |
| STM consistency (atomic tip+nonce+stake reads) | ADDRESSED |

## Entries Found During the M7 Rework

### Serialization — Praos header lists must be definite-length below protocol version 12

**Spec reference:** Conway CDDL, `header = [header_body, body_signature]` and `header_body = [ ...10 fields ]` (`vendor/cardano-ledger/eras/conway/impl/cddl/data/conway.cddl:61-75`)
**Era:** Babbage, Conway (Praos headers decoded below protocol version 12); Dijkstra differs
**Spec says:** A CDDL array may be encoded with a definite or an indefinite length; nothing restricts header arrays to the definite form.
**Haskell does:** cardano-protocol 0.2.0.3 decodes `HeaderBody` and `HeaderRaw` with the `RecD` coder below version 12 (`vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs:207-248`). `decodeCount (RecD cn) n = decodeRecordNamed "RecD" (const n) (pure (n, cn))` (`vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Coders.hs:482`) runs the list-length check around a decoder that reads no fields, so an indefinite-length list fails with "Excess terms in array" and a wrong definite length fails with a size mismatch. From version 12 `decodeRecordNamed` wraps the field decoders, so indefinite-length lists are accepted; wrong lengths are still rejected. The node decodes every era's headers at that era's `eraProtVerLow` (`eraDecoder`, `vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:319-327`): 7 for Babbage, 9 for Conway, 12 for Dijkstra (`vendor/cardano-ledger/libs/cardano-ledger-core/internal/Cardano/Ledger/Internal/Definition/Era.hs:124,132,140`).
**Delta:** On Babbage and Conway chains Haskell rejects indefinite-length header and header-body lists that the CDDL allows; on Dijkstra it accepts them. Headers with 9 or 11 body fields, or 3 header elements, are rejected in every version.
**Implications:** vibe-node's header decoder must reject indefinite-length header lists at decoder versions below 12 and accept them from 12, and must pick the version from the era tag (`eraProtVerLow`), not from the protocol version in the header.
**Discovered during:** M7.0.8 (ledger oracle), verified with the oracle against the Conway example header at decoder versions 9 to 12 (`tests/conformance/test_ledger_oracle_decode.py::test_praos_header_list_length`).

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
