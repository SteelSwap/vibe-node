# Block Production & Validation Pipeline

This document traces the complete lifecycle of a Cardano block — from VRF leader election through forging, diffusion to peers, validation, and chain adoption. All references point to the Haskell implementation in `ouroboros-consensus` and `cardano-ledger`.

---

## Overview

```mermaid
flowchart TB
    subgraph Production ["Block Production (Forge Node)"]
        A[Slot Clock Tick] --> AA{mkCurrentBlockContext}
        AA -->|"Chain empty or tip in future"| A
        AA -->|"Got prev point + block number"| AB[Get LedgerState at prev point]
        AB --> AC{Ledger View Forecast}
        AC -->|"Too far behind tip → SKIP"| A
        AC -->|"Within forecast window"| B{checkIsLeader}
        B -->|Not Leader| A
        B -->|Leader| C[Tick LedgerState to current slot]
        C --> CC[Get Mempool Snapshot]
        CC --> D[Build Block Body from Txs]
        D --> E[Build Header Body]
        E --> F[KES Sign Header]
        F --> G[Assemble Block]
        G --> H[verifyBlockIntegrity]
        H --> I[addBlock to ChainDB]
    end

    subgraph Diffusion ["Block Diffusion (Network)"]
        I --> J[ChainDB Follower Notified]
        J --> K[Chain-Sync Server: MsgRollForward header]
        K --> L[Peer: Block-Fetch Client requests range]
        L --> M[Block-Fetch Server: stream block body]
    end

    subgraph Adoption ["Block Adoption (Receiving Node)"]
        M --> N[addBlockAsync to ChainDB]
        N --> O[Store in VolatileDB]
        O --> P[Chain Selection]
        P --> Q{Better than current?}
        Q -->|No| R[Keep current chain]
        Q -->|Yes| S[Validate via Ledger]
        S --> T{Valid?}
        T -->|No| U[Mark Invalid]
        T -->|Yes| V[Switch to new chain]
        V --> W[Update LedgerDB]
        W --> X[Notify Followers]
    end
```

---

## 1. Sync Gate (Must Be Caught Up Before Forging)

The Haskell forge loop does **not** have an explicit "am I synced?" check. Instead, it uses an implicit gate via the ledger view forecast.

```mermaid
flowchart LR
    A[Current Slot] --> B[Read ChainDB tip]
    B --> C["gap = currentSlot - tipSlot"]
    C --> D{"gap < 3k/f slots?"}
    D -->|Yes: within forecast window| E[Proceed to leader check]
    D -->|"No: too far behind"| F["TraceNoLedgerView → skip slot"]
```

**Haskell source:** `Ouroboros.Consensus.NodeKernel.forkBlockForging` (line 608-627)

At each slot, the forge loop:

1. **`mkCurrentBlockContext`** (line 574) — reads `ChainDB.getCurrentChain` to find the tip. If the chain is empty or the tip's slot is >= currentSlot, the forge exits early (`TraceSlotIsImmutable` or `TraceBlockFromFuture`).

2. **`getReadOnlyForkerAtPoint`** (line 594) — gets a ledger state snapshot at the previous block's point. If the chain switched and that point is no longer on it, gives up (`TraceNoLedgerState`).

3. **`ledgerViewForecastAt`** (line 608-627) — computes the protocol-level ledger view for the current slot. The forecast has a limited window: at most `3k/f` slots from the tip. On mainnet (`k=2160, f=0.05`): ~129,600 slots (~36 hours). On our devnet (`k=10, f=0.1`): ~300 slots (~60 seconds). **If the node is further behind than this, the forecast fails and the forge loop skips the slot** with `TraceNoLedgerView`.

This means the node naturally stops forging when it's far behind the chain tip, and resumes when it catches up. There is no explicit GSM check in the forge path — the GSM (`PreSyncing` / `Syncing` / `CaughtUp`) is used by the diffusion layer for peer selection, not by the forge loop.

**Implication for vibe-node:** Our forge loop must read `prev_hash` and `block_number` from ChainDB's current chain — NOT from an isolated counter. And we must skip forging when ChainDB's tip is more than `3k/f` slots behind the current wall-clock slot.

---

## 2. Leader Election

At each slot, the node checks whether it is elected to produce a block. Since
Babbage the protocol is Praos, with **one** VRF evaluation per slot (TPraos
used two, `seedEta` and `seedL`; that path is only needed for Shelley to
Alonzo headers).

```mermaid
flowchart LR
    A[Current slot] --> B["input = mkInputVRF slot eta0<br/>blake2b_256(word64BE slot ‖ eta0)"]
    B --> C["rho = evalCertified input vrfSK<br/>(output 64 B, proof 80 B)"]
    C --> D["vrfLeaderValue rho<br/>nat(blake2b_256('L' ‖ output)) < 2^256"]
    D --> E{"checkLeaderNatValue<br/>sigma, f"}
    E -->|"f = 1"| G[ELECTED]
    E -->|"taylorExpCmp → BELOW"| G
    E -->|"ABOVE or MaxReached"| H[Not leader]
```

**Haskell source:** `checkIsLeader` and `meetsLeaderThreshold` in
`Ouroboros.Consensus.Protocol.Praos` (ouroboros-consensus 5.5.0.0,
`Praos.hs:408-430, 541-561`); `mkInputVRF` and `vrfLeaderValue` in
`Cardano.Protocol.Praos.VRF`; `checkLeaderNatValue` in
`Cardano.Protocol.TPraos.BlockHeader` (cardano-protocol 0.2.0.3, `:377-406`);
`taylorExpCmp` in `Cardano.Ledger.NonIntegral`.
**vibe-node:** `vibe.cardano.consensus.protocol.leader`.

**Inputs:**
- `slot` — current slot number
- `eta0` — the ticked `PraosState`'s epoch nonce
- `vrfSK` — the pool's VRF signing key
- `sigma` — `individualPoolStake` of the pool (`hashKey coldVK`) in the
  ledger view's `PoolDistr`, an exact rational; a pool that is not in the
  distribution has `sigma = 0`
- `f` — `praosLeaderF`, the genesis `activeSlotsCoeff` (1/20 on mainnet and preview)

**The threshold.** The pool leads when `p < 1 - (1 - f)^sigma` with
`p = certNat / 2^256`. Haskell never computes the power. With `q = 1 - p` and
`c = ln (1 - f)` it decides `1/q < exp(-sigma * c)` instead, in 34-digit
fixed point (`FixedPoint = Fixed E34`, every `*` and `/` floored):

1. `c = activeSlotLog f`, precomputed by `mkActiveSlotCoeff` with the
   continued-fraction `ln'`;
2. `recip_q = fromRational (2^256 % (2^256 - certNat))`;
3. `x = -(fromRational sigma * c)` (the unary minus applies to the product;
   negating first floors differently and flips real boundary cases);
4. `taylorExpCmp 3 recip_q x` sums the Taylor series of `exp x` and stops as
   soon as the Lagrange error bound (`3 * |next term|`) puts `recip_q`
   certainly above (`ABOVE`, not leader) or below (`BELOW`, leader) the sum,
   giving up after 1000 terms (`MaxReached`, not leader).

When `f = 1` the logarithm is undefined; Haskell skips the check and every
VRF value leads, even for a pool with no stake.

**Verification.** `tests/consensus/protocol/test_leader.py` replays 12,000
`checkLeaderNatValue` and 600 `checkIsLeader` answers of the 11.2.4 ledger
oracle, including nats on both sides of Haskell's own flip point. vibe agrees
on every verdict and on every intermediate value (`activeSlotLog`, `recip_q`,
`x`, and the `taylorExpCmp` constructor, sum and iteration count).

---

## 3. Block Forging

Once elected, the node constructs a block from the current ledger state and mempool.

```mermaid
flowchart TB
    subgraph Inputs
        A[Ticked LedgerState]
        B[Mempool Txs]
        C[IsLeader Proof]
        D[Hot KES Key]
        E[Operational Cert]
    end

    subgraph "Body Construction"
        B --> F[mkBasicBlockBody]
        F --> G[Set txSeq from mempool]
        G --> H["hashBlockBody → bodyHash"]
        G --> I["bBodySize → bodySize"]
    end

    subgraph "Header Construction"
        H --> J[BHBody]
        I --> J
        J --> K["Fields: prevHash, issuerVK, vrfVK,
                 slot, blockNo, vrfEta, vrfL,
                 bodySize, bodyHash, oCert, protVer"]
        K --> L["KES.sign hotKey headerBody"]
        L --> M["Header = (BHBody, KES Signature)"]
    end

    subgraph "Assembly"
        M --> N["Block = (Header, Body)"]
        N --> O["verifyBlockIntegrity"]
        O --> P["Return ForgedBlock"]
    end
```

**Haskell source:** `Ouroboros.Consensus.Shelley.Ledger.Forge.forgeShelleyBlock`

### Header Body Fields (BHBody)

The header body is a CBOR array with these fields in order:

| # | Field | Type | Source |
|---|-------|------|--------|
| 0 | `bheaderBlockNo` | `BlockNo` | Previous block number + 1 |
| 1 | `bheaderSlotNo` | `SlotNo` | Current slot |
| 2 | `bheaderPrev` | `PrevHash` | Hash of previous block header |
| 3 | `bheaderVk` | `VKey` | Pool cold verification key |
| 4 | `bheaderVrfVk` | `VerKeyVRF` | VRF verification key |
| 5 | `bheaderEta` / `vrfResult` | `CertifiedVRF` | VRF nonce + leader proof |
| 6 | `bsize` | `Word32` | Block body size in bytes |
| 7 | `bhash` | `Hash` | Blake2b-256 of block body |
| 8-11 | `bheaderOCert` | `OCert` | 4 inline fields: kes_vk, n, c0, sigma |
| 12-13 | `bprotver` | `ProtVer` | Major + minor protocol version |

**Note:** Babbage+ uses a single `vrfResult` field (index 5) instead of separate `bheaderEta` and `bheaderL` fields. The format changed at the Babbage hard fork.

### Block Hash Computation

The **block hash** (used for identification in Points and chain-sync) is:

```
blockHash = Blake2b-256(CBOR(header))
```

Where `header = [headerBody, kesSignature]` — the full header including the KES signature. This is the `ShelleyHash` type in Haskell, computed as `hashAnnotated` over the memoized CBOR bytes.

---

## 4. Block Diffusion

After forging, the block must reach other nodes via the network layer.

```mermaid
sequenceDiagram
    participant Forge as Forge Loop
    participant CDB as ChainDB
    participant Vol as VolatileDB
    participant Fol as Follower
    participant CSS as Chain-Sync Server
    participant Peer as Remote Peer
    participant BFS as Block-Fetch Server

    Forge->>CDB: addBlockAsync(block)
    CDB->>Vol: putBlock(block)
    CDB->>CDB: chainSelectionForBlock
    CDB->>Fol: notify tip change
    Fol->>CSS: AddBlock(header)
    CSS->>Peer: MsgRollForward(header, tip)
    Peer->>BFS: MsgRequestRange(from, to)
    BFS->>CDB: stream(from, to)
    CDB-->>BFS: Iterator[blocks]
    BFS->>Peer: MsgStartBatch
    BFS->>Peer: MsgBlock(block) × N
    BFS->>Peer: MsgBatchDone
```

**Key mechanism:** ChainDB maintains **Followers** — subscriber handles that receive chain updates. Each connected peer has a chain-sync server with its own follower. When ChainDB's selected chain changes (new block adopted), all followers are notified, and the chain-sync servers send `MsgRollForward` with the new header.

**Haskell source:**
- Chain-sync server: `Ouroboros.Consensus.MiniProtocol.ChainSync.Server`
- Block-fetch server: `Ouroboros.Consensus.MiniProtocol.BlockFetch.Server`
- ChainDB follower: `Ouroboros.Consensus.Storage.ChainDB.Impl.Follower`

---

## 5. Block Validation (Receiving Node)

When a block arrives from a peer, it goes through a multi-stage validation pipeline.

```mermaid
flowchart TB
    A[Block arrives via Block-Fetch] --> B[addBlockAsync]
    B --> C{Already in VolatileDB?}
    C -->|Yes| D[Skip - duplicate]
    C -->|No| E{Older than immutable tip?}
    E -->|Yes| F[Skip - too old]
    E -->|No| G{Known invalid?}
    G -->|Yes| H[Skip - previously rejected]
    G -->|No| I[Store in VolatileDB]

    I --> J[Chain Selection]
    J --> K[Construct candidate chains]
    K --> L{Any better than current?}
    L -->|No| M[Keep current chain]
    L -->|Yes| N[Validate candidate]

    subgraph Validation ["Full Validation"]
        N --> O["Tick: applyChainTickLedgerResult
              (advance slot, epoch boundary)"]
        O --> P["Header: validateHeader
              (envelope checks, slot/blockNo sequence)"]
        P --> Q["Protocol: updateChainDepState
              (VRF verify, KES verify, nonce update)"]
        Q --> R["Body: applyBlockEither
              (BBODY rule — all transactions)"]
    end

    R --> S{All valid?}
    S -->|No| T[Mark block + descendants invalid]
    S -->|Yes| U[Switch chain]
    U --> V[Commit new LedgerState]
    V --> W[GC old blocks from VolatileDB]
    W --> X[Advance ImmutableDB tip]
```

**Haskell source:** `Ouroboros.Consensus.Storage.ChainDB.Impl.ChainSel`

### 5a. Header Validation

`validateHeader` (`Ouroboros.Consensus.HeaderValidation`, ported in
`vibe.cardano.consensus.header_validation`, m7.3.8a) checks the header against
the tip of the `HeaderState` (an `AnnTip`: slot, block number, hash), before
the body is fetched. The checks run in this order, and the first failure is
the verdict:

1. **Block number** — `expectedNextBlockNo`: exactly the tip's + 1 (from
   `Origin`, `expectedFirstBlockNo`, which is 0); else `UnexpectedBlockNo`
2. **Slot** — `minimumNextSlotNo`: at least the tip's + 1, so never the same
   slot (from `Origin`, `minimumPossibleSlotNo`, 0); else `UnexpectedSlotNo`
3. **Previous hash** — the tip's hash, or `GenesisHash` from `Origin`; else
   `UnexpectedPrevHash`
4. **Checkpoint** — if the configuration has a checkpoint at this block
   number, the hash must match it; else `CheckpointMismatch`
5. **Block-specific envelope checks** (`additionalEnvelopeChecks`, wrapped as
   `OtherHeaderEnvelopeError`). For the hard fork block, the header's era must
   be the ledger view's era (`HardForkEnvelopeErrWrongEra`), then the era's own
   checks run (`HardForkEnvelopeErrFromEra`), with the era's `TopLevelConfig`
   from `distribTopLevelConfig`. For the Praos eras those are `envelopeChecks`
   (`Shelley/Protocol/Praos.hs:58-75`, `envelopeCheck` in
   `Shelley/Protocol/EnvelopeChecks.hs:77-91`), in this order: the **ledger
   view's** major protocol version within the node's `MaxMajorProtVer`
   (`ObsoleteNode ledgerMajor maxMajor`), the header's original byte length
   within `maxBHSize` (`HeaderSizeTooLarge size max`), the body size the
   header claims within `maxBBSize` (`BlockSizeTooLarge size max`). Ported in
   `consensus.shelley.block.envelope_check`/`envelope_checks` and
   `consensus.hardfork.combinator.basics.distrib_top_level_config` (m7.3.8b)
6. **Protocol** — `updateChainDepState` (section 5b), wrapped as
   `HeaderProtocolError`

Steps 1-4 always compare with the tip, across an era boundary too: between
eras the hard fork block expects `succ` of the tip's block number and slot.
Byron's EBB rules (an EBB shares its predecessor's block number and its
successor's slot) are not ported (DEFER-LOW). The header's own protocol
version (`HeaderProtVerTooHigh`, Conway's BBODY) is a ledger rule, checked with
the body (section 5c, module 4.22), not here.

```mermaid
flowchart TD
  H[header + ticked HeaderState] --> B{block number<br/>= tip + 1?}
  B -- no --> EB[UnexpectedBlockNo]
  B -- yes --> S{slot<br/>> tip slot?}
  S -- no --> ES[UnexpectedSlotNo]
  S -- yes --> P{prev hash<br/>= tip hash?}
  P -- no --> EP[UnexpectedPrevHash]
  P -- yes --> C{checkpoint at<br/>this block no?}
  C -- mismatch --> EC[CheckpointMismatch]
  C -- none / match --> O{era + envelopeChecks}
  O -- fail --> EO[OtherHeaderEnvelopeError]
  O -- ok --> U{updateChainDepState}
  U -- fail --> EU[HeaderProtocolError]
  U -- ok --> N[new HeaderState: AnnTip of header]
```

### 5b. Protocol State Transition (`updateChainDepState`)

From Babbage the protocol is Praos, and `updateChainDepState` checks the
consensus fields of the header in this order, stopping at the first failure
(each failure is the `PraosValidationErr` constructor named, with its fields):

1. **KES window** — `kp = slot div slotsPerKESPeriod`; `c0 <= kp`, else
   `KESBeforeStartOCERT c0 kp`; `kp < c0 + maxKESEvo` (a `Word` sum), else
   `KESAfterEndOCERT kp c0 maxKESEvo`
2. **Opcert signature** — the issuer's cold key signed `OCertSignable vkHot n c0`,
   else `InvalidSignatureOCERT n c0 msg`
3. **KES signature** — the hot key signed the header body at evolution
   `t = kp - c0`, else `InvalidKesSignatureOCERT kp c0 t maxKESEvo msg`
   (`msg` is `"Reject"` when a sum level's keys do not hash to the key,
   `"Verification failed"` when the leaf Ed25519 signature fails).
   The same `verifySignedKES` with no window or counter check is
   `verifyHeaderIntegrity` (`Shelley/Protocol/Praos.hs:80-96`; ported as
   `consensus.shelley.integrity.verify_header_integrity`, m7.3.8b): the body
   re-serialised at its own protocol major (`getSignableRepresentation`), at
   evolution `slot div slotsPerKESPeriod - ocertKESPeriod` (0 if negative).
   The ImmutableDB and VolatileDB use it, with `blockMatchesHeader`, as
   `verifyBlockIntegrity` (`Shelley/Ledger/Integrity.hs:15-22`; ported as
   `consensus.shelley.integrity.verify_block_integrity`, m7.3.8c): the KES
   check first, then the hash of the body's original segment bytes
   (`hashBlockBody`, m7.1.12a) against the header's `hbBodyHash`
   (`blockMatchesHeader`, `Shelley/Ledger/Block.hs:218-223`). The same KES
   check of a TPraos header (Shelley to Alonzo,
   `Shelley/Protocol/TPraos.hs:79-98`) signs the TPraos body. The node's
   stores call it when they validate on open (`node/chain_db_open.py`,
   through `consensus/hardfork/combinator/init_storage.node_check_integrity`
   since M7.6.9d; M7.2.7b and m7.2.6b before it). The block-fetch client calls `blockMatchesHeader` on every
   received block (m7.7.9b, CPH-M1), on the live path since the N2N
   diffusion cutover (M7.7.12c, PR #354; the ChainDB side, M7.6.9d, came
   first): the node's block-fetch kernel
   (`node/kernel_fetch.init_cardano_block_fetch_kernel`, through
   `init_block_fetch_kernel`) builds its consensus
   interface with the hard fork combinator's `block_matches_header` as the
   default (`mk_block_fetch_consensus_interface`,
   `consensus/miniprotocol/blockfetch/client_interface.py`), as
   `mkBlockFetchConsensusInterface` does.
4. **Opcert counter** — the last counter seen for the issuer, or 0 for a pool
   in the stake distribution, else `NoCounterForKeyHashOCERT`; then
   `m <= n` (`CounterTooSmallOCERT m n`) and `n <= m + 1`, a `Word64` sum
   that wraps (`CounterOverIncrementedOCERT m n`)
5. **Pool registered** — the issuer is in the pool distribution, else `VRFKeyUnknown`
6. **VRF key** — `hashVerKeyVRF vrfVK` is the pool's registered VRF key hash,
   else `VRFKeyWrongVRFKey`
7. **VRF proof** — the certified VRF result verifies for
   `mkInputVRF slot eta0` with the ticked state's epoch nonce, else `VRFKeyBadProof`
8. **VRF leader check** — `checkLeaderNatValue (vrfLeaderValue rho) sigma f`
   holds (section 2), else `VRFLeaderValueTooBig`
9. **State update** (`reupdateChainDepState`) — last slot, LAB nonce, the VRF
   output folded into the evolving (and, before the stabilisation window, the
   candidate) nonce, and the issuer's counter set to `n`

**Haskell source:** `Ouroboros.Consensus.Protocol.Praos`
(`Praos.hs:470-538, 563-671`, ouroboros-consensus 5.5.0.0). vibe-node:
`vibe.cardano.consensus.protocol.praos` (`update_chain_dep_state`,
`do_validate_kes_signature`, `do_validate_vrf_signature`; module 3.9a),
checked against Haskell's verdicts and printed errors on 31,000 gen-header
headers: the 7,000 samples Haskell's generator drew (the constructor) and
24,000 crafted edits of them (every field of the error;
`tests/conformance/consensus/test_genheader_vectors.py`). The checks are
live on the ChainDB/LedgerDB apply path since M7.6.9d (`validate_header` in
the `ExtLedgerState` apply, `consensus/ledger/extended.py`, as
`Ledger/Extended.hs` does), and since M7.7.13 (#360) the chain-sync client
runs them too, before the fetch (`network/chainsync_header_checks.py`,
`ChainSyncHeaderChecks`, replacing M7.7.12d's slot-time stand-in). Before
M7.7.13, a bad header's block was fetched and rejected in ChainDB, where
Haskell refuses the header and drops the peer in chain-sync. On a vibe
without M7.7.13, every live run of the crafted headers that recorded the
connection (M7.3.8h's record runs, and the M7.3.9d run on an image with the
M7.7.12c cutover) shows vibe keeping the peer after that rejection. At
M7.7.13's pre-merge head 73bc1465, vibe refused `kes_sig_bitflip` and
`leader_value_too_big` before the fetch and dropped the peer, as Haskell did
(`infra/devnet/results/m7.3.8h-8i-injector/`); M7.3.9g re-runs every case on
M7.7.13 as merged. Keeping the peer after the fetch
alone does not show a divergence: with diffusion pipelining on,
Haskell's block-fetch punishment forgives an invalid block itself when it is
better than the peer's previous invalid block, and disconnects only on an
invalid prefix or when pipelining is off (`MiniProtocol/BlockFetch/ClientInterface.hs:218-226 at ouroboros-consensus 88ae3dbc`). Shelley to
Alonzo headers use TPraos (`Cardano.Protocol.TPraos.Rules.Prtcl`), plan
module 3.18.

### 5c. Block Body Validation (BBODY Rule)

Conway's BBODY runs these checks, in this order, and keeps going after a failure
(every failure is reported; the list is newest first):

1. **Header protocol version** (`HeaderProtVerTooHigh`, Mainnet only): the header's
   major version is at most one above the current one.
2. **Reference scripts** (`BodyRefScriptsSizeTooBig`): the block's reference-script
   bytes are at most 1 MiB. From protocol version 11 a transaction also pays for the
   scripts of outputs that earlier transactions of the same block created.
3. **Body size** (`WrongBlockBodySizeBBODY`): the body's actual size equals the
   header's `hbBodySize`.
4. **Body hash** (`InvalidBodyHashBBODY`): the hash of the body's four segments equals
   the header's `hbBodyHash`.
5. **LEDGERS**: LEDGER for every transaction in turn (UTXO, UTXOW, scripts,
   certificates, governance), each against the state the previous one left, with its
   index in the block.
6. **Execution units** (`TooManyExUnits`): the sum of every transaction's redeemer
   budgets is within `maxBlockExUnits`, memory and steps.
7. **State**: LEDGERS' ledger state, and one more block for the issuer in
   `nesBcur` (`incrBlocks`).

**Haskell source:** `Cardano.Ledger.Shelley.API.Validation.applyBlockEither`
(BBODY), called from ChainSel through `tickThenApply`; the rule is
`Cardano.Ledger.Conway.Rules.Bbody` (`bbodyTransition`, then
`Cardano.Ledger.Alonzo.Rules.Bbody.bbodyTransition`, which calls Shelley's
`validateBlockBodySize` and `validateBlockBodyHash`).

vibe-node: `vibe.cardano.ledger.eras.conway.rules.bbody` and
`vibe.cardano.ledger.eras.shelley.api.validation` (module 4.22), as a library. All
seven steps are built; LEDGER itself is module 4.21, so a block with transactions
raises `NotImplementedError` at step 5 until then. Checked against the frozen 11.2.4
block verdicts: Haskell's exact failures on every indefinite-length and foreign body,
and Haskell's `BlocksMade` over three epochs
(`tests/conformance/differential/block/test_bbody_differential.py`). Details in
[Ledger Rules](../../development/subsystems/ledger.md#block-bodies-bbody-the-ledgers-fold-and-applyblock-m7422).

!!! warning "vibe-node today: no ledger validation runs"
    vibe-node does not apply BBODY or any other ledger rule to received blocks
    or to mempool transactions yet. The old `hfc.validate_block` hook never
    rejected anything in a real configuration (it returned "no errors"
    whenever the protocol parameters were missing or an untyped dictionary,
    which they always were), so m7.4.1 deleted it together with the
    `--permissive-validation` flag and `VIBE_PERMISSIVE_VALIDATION`; acceptance
    behaviour did not change.

    The ledger is being rebuilt as a port of cardano-ledger: the STS framework
    and base types (m7.4.1), the Conway rules (m7.4.2-m7.4.24), and the
    Shelley-based ledger glue (m7.4.25). Rules switch on only at the
    validation cutover (m7.6.9, checkpoint C2 in the
    [rework plan](../../development/rework-plan.md)); no partial rule set is
    ever enabled before then, so the node never rejects a block Haskell
    accepts because of a half-built ledger.

```mermaid
flowchart LR
    A["fetched block"] --> B["decode body"]
    B --> C["ChainDB.add_block"]
    C --> D["ledger apply (state only, no rules)"]
    B -. "m7.6.9 cutover" .-> E["tick → applyBlockEither (BBODY) → validateHeader"]
```

### 5d. The Whole Block: `tickThenApply`

ChainSel and the LedgerDB apply a block to an `ExtLedgerState` (the hard fork
ledger state, the `HeaderState` and the `PerasState`) in one call. The order
is Haskell's `applyHelper`, and it decides which error a doubly-bad block
reports:

1. **Tick** (`applyChainTickLedgerResult` of `ExtLedgerState`): the HFC ledger
   first crosses every era boundary at or before the block's slot
   (`extendToSlot`) and ticks the current era (`TICK`); the **ledger view** is
   `protocolLedgerView` of that *ticked* state; the `HeaderState` is ticked
   with it (the HFC `tick` aligns the protocol telescope with the view's,
   then Praos rotates the nonces on a new epoch). The Peras state is kept: the
   resolver tick is disabled in 11.2.4.
2. **Ledger rules** (`applyBlockLedgerResult`): a block from another era is
   `HardForkLedgerErrorWrongEra`; otherwise the era's `BBODY`. Any failure is
   `ExtValidationErrorLedger`, and **the header is not looked at**.
3. **Header** (`validateHeader`, sections 5a and 5b): only for a block the
   ledger accepts; a failure is `ExtValidationErrorHeader`.
4. **Peras** (`extractAndValidatePerasCertFromBlock`): no 11.2.4 block carries
   a certificate, so nothing changes.

`tickThenReapply` (a block already validated once, for example on a LedgerDB
replay) runs the same tick, then the ledger's reapply and `revalidateHeader`,
which never fail.

```mermaid
flowchart LR
    S[ExtLedgerState] --> T["tick: extendToSlot, TICK,<br/>ledger view, tick HeaderState"]
    T --> L{"ledger: era match,<br/>then BBODY"}
    L -- fail --> EL[ExtValidationErrorLedger]
    L -- ok --> H{"validateHeader:<br/>envelope, then Praos"}
    H -- fail --> EH[ExtValidationErrorHeader]
    H -- ok --> N[new ExtLedgerState]
```

**Haskell source:** `Ouroboros.Consensus.Ledger.Extended` (`Extended.hs:216-405`),
`tickThenApply`/`tickThenReapply` (`Ledger/Abstract.hs:202-262`), the HFC
`applyChainTickLedgerResult`/`protocolLedgerView` (`HardFork/Combinator/Ledger.hs:168-238, 448-473`)
and `tick` (`HardFork/Combinator/Protocol.hs:198-240`). vibe-node:
`vibe.cardano.consensus.ledger.extended` (`tick_then_apply`,
`tick_then_reapply`; module 3.13b) as a library: no call site uses it until
the m7.6.9 cutover, and no era ledger is registered until m7.4.25 (tests run
it with a reapply-only placeholder). Checked by replaying real preview
headers with `tick_then_reapply` to the `PraosState` a Haskell node wrote,
across an epoch boundary (`tests/consensus/test_ext_ledger_tick_apply.py`).

---

## 6. Chain Selection

When multiple valid chains exist (forks), the node selects the best one.

```mermaid
flowchart TB
    A[Candidate Chains from VolatileDB] --> B[Filter: only those extending immutable chain]
    B --> C[Filter: only those better than current]
    C --> D{How to compare?}

    D --> E["Standard Praos:
    1. Longer chain wins (more blocks)
    2. Equal length: higher slot tip wins
    3. Equal slot: lower VRF value wins"]

    D --> F["With Peras (experimental):
    Weighted chain comparison
    using certificate weights"]

    E --> G[Validate best candidate]
    F --> G
    G --> H{Valid?}
    H -->|Yes| I[Switch to candidate]
    H -->|No| J[Try next best]
```

**The SelectView for Praos includes:**
- Block number (higher = more blocks = better)
- Slot number (for tiebreaking)
- VRF tiebreaker value (lower = wins tie)

**Haskell source:** `Ouroboros.Consensus.Util.AnchoredFragment.preferAnchoredCandidate`

---

## Summary: What Must Be True for Block Acceptance

For a remote node to adopt a block we produce, ALL of these must hold:

1. **VRF proof verifies** — our VRF proof for the slot must verify against our registered VRF key with the correct epoch nonce
2. **Leader threshold met** — `checkLeaderNatValue` holds for our pool's stake (section 2)
3. **KES signature valid** — the header must be signed with a KES key matching the opcert
4. **OCert valid** — cert counter the same as or one more than the last one seen, KES period within range
5. **prev_hash correct** — must point to a block the receiving node knows about (on their current chain)
6. **block_number correct** — must be exactly prev_block_number + 1
7. **Body valid** — all transactions pass ledger rules
8. **Chain is preferred** — the chain including our block must be longer/better than their current chain

**If any of these fail, the block is rejected.**

---

## 7. Forge-to-Serve Pipeline: Preventing UnexpectedPrevHash

The most subtle block production bug is `UnexpectedPrevHash` — where the chain-sync server sends a block whose `prev_hash` doesn't match the hash of the previous block the client received. This happens when a fork switch removes a forged block from the served chain after the chain-sync server has already sent its header to a peer.

### The Haskell Architecture

The Haskell node prevents this with a **four-layer pipeline**:

```mermaid
sequenceDiagram
    participant FL as Forge Loop
    participant Q as ChainSel Queue
    participant CS as Chain Selection
    participant VDB as VolatileDB
    participant Chain as Selected Chain (TVar)
    participant Fol as Followers
    participant CSS as Chain-Sync Server

    FL->>Q: addBlockAsync(block) → returns Promise
    Q->>VDB: putBlock(block)
    Q->>CS: chainSelectionForBlock
    CS->>Chain: writeTVar cdbChain (atomic)

    alt Fork switch (rollback > 0)
        CS->>Fol: fhSwitchFork(oldSuffix)
        Note over Fol: State → RollBackTo(intersection)
    end

    CS->>Q: fill blockProcessed TMVar
    Q-->>FL: blockProcessed resolves → forge loop continues

    CSS->>Fol: followerInstruction
    alt Follower has RollBackTo
        Fol-->>CSS: RollBack(point)
        CSS->>CSS: Send MsgRollBackward(point, tip)
    else Follower has RollForwardFrom
        Fol-->>CSS: AddBlock(header)
        CSS->>CSS: Send MsgRollForward(header, tip)
    end
```

### Layer 1: Synchronous Block Processing

**Haskell ref:** `NodeKernel.hs:740-752`

```haskell
result <- ChainDB.addBlockAsync chainDB noPunish newBlock
mbCurTip <- atomically $ ChainDB.blockProcessed result
```

The forge loop calls `addBlockAsync` (enqueues the block) but **immediately blocks** on `blockProcessed`. This TMVar is only filled after:
1. The block is stored in VolatileDB
2. Chain selection has run
3. The selected chain has been updated

**Implication:** The forge loop **cannot** read `getCurrentChain` for the next slot until chain selection from the current block is complete. This prevents building on a stale tip.

### Layer 2: VolatileDB + Chain Selection Queue

**Haskell ref:** `ChainDB.Impl.Types.hs:579-608`, `ChainDB.Impl.ChainSel.hs:404-446`

Blocks enter a queue (`ChainSelQueue`) and are processed by a background thread:

1. Block stored in VolatileDB (all candidate blocks, not just selected chain)
2. `chainSelectionForBlock` runs — evaluates all candidate chains
3. If the new block produces a better chain, `switchTo` is called
4. `deliverProcessed(newTip)` fills the `blockProcessed` TMVar

**Key insight:** The VolatileDB holds ALL blocks (including from different forks). Chain selection picks the best valid chain from all available blocks. The "selected chain" is a separate data structure.

### Layer 3: Atomic Chain Update

**Haskell ref:** `ChainDB.Impl.ChainSel.hs:874-931`

```haskell
atomically $ do
    writeTVar cdbChain $ InternalChain newChain newChainWithTime
    -- When rolling back, notify all followers
    when (getRollback chainDiff > 0) $ do
        followerHandles <- Map.elems <$> readTVar cdbFollowers
        let oldSuffix = AF.anchorNewest (getRollback chainDiff) curChain
        forM_ followerHandles $ \hdl -> fhSwitchFork hdl oldSuffix
```

The chain update **and** follower notification happen **in the same STM transaction**. This means:
- No reader can see the new chain without the followers being updated
- No chain-sync server can serve a post-fork-switch block without first sending a rollback
- The invariant is: if a follower's position is on the orphaned suffix, it MUST roll back before rolling forward

### Layer 4: Follower State Machine

**Haskell ref:** `ChainDB.Impl.Follower.hs:418-565`

Each chain-sync server has a **Follower** — a per-client state machine with two states:

```
┌─────────────────────┐     fork switch       ┌──────────────────┐
│ RollForwardFrom(pt) │ ──────────────────────>│  RollBackTo(pt)  │
└─────────────────────┘                        └──────────────────┘
         ▲                                              │
         │              instruction consumed             │
         └──────────────────────────────────────────────┘
```

- **`RollForwardFrom(pt)`** — client is at `pt`, next instruction is `AddBlock(next_header)`
- **`RollBackTo(pt)`** — client needs to roll back to `pt` before any new blocks

When `fhSwitchFork` is called during a fork switch:
```haskell
switchFork oldSuffix = \case
    RollForwardFrom pt
      | isOnOldSuffix pt -> RollBackTo intersectionPoint
    followerState -> followerState  -- not affected
```

If the follower's current position is on the orphaned suffix, its state transitions to `RollBackTo(intersection)`. The next time the chain-sync server asks for an instruction, it gets a `RollBack` → sends `MsgRollBackward` to the peer → peer rolls back → then normal forwarding resumes from the intersection.

### What vibe-node Must Implement

Our `NodeKernel` currently has none of this. The minimum viable fix:

1. **Follower objects** — Each chain-sync server gets a Follower that tracks `client_point` and has a `pending_rollback: Point | None` field
2. **Fork switch notification** — When `add_block` removes blocks from the chain (fork switch), iterate all followers. If a follower's `client_point` is in the removed set, set `pending_rollback` to the fork point.
3. **Rollback-aware next_block** — Before returning `roll_forward`, check if the follower has a `pending_rollback`. If so, return `roll_backward` to the fork point first, then clear the rollback.
4. **Forge loop sync gate** — After adding a forged block to the kernel, verify it was actually adopted (not immediately orphaned by a received block). If orphaned, don't report it as forged.

### Why This Bug Is So Persistent

The `UnexpectedPrevHash` error only manifests when:
1. vibe-node forges a block AND
2. A Haskell block at the same or higher height arrives within the same slot AND
3. The chain-sync server has already sent the forged block's header to the Haskell client

On a fast devnet (0.2s slots, 10% active), blocks arrive rapidly and the race window is wide. On slower networks the bug would be rarer but still present.
