# 2026-12-28 — Shelley to Alonzo blocks are forged as Haskell forges them (M7.8.8b, VNODE-723)

**Previous entry:** [2026-12-27 — The forge-loop tests tick their own slots](2026-12-27-m7-8-5c-forge-loop-slot-ticks.md)

## The problem

M7.8.8a ported `forgeShelleyBlock` for the Praos eras, Babbage and Conway (FORGE-8). The four eras before them run the transitional Praos protocol (TPraos). Their records were in the hard fork assembly, so the dispatch never reported a missing forging where Haskell has one. But their `check_can_forge` and `forge_block` raised `NotImplementedError` naming M7.8.8b. Two rows in the milestones' held-off table were open:

1. TPraos-era forging: `forgeTPraosFields` and `tpraosCheckCanForge`;
2. "`forge/block.py` builds and hashes its own block body", to be closed when the forge switches to `mk_alonzo_block_body`.

## Row 2 was already done

The VNODE-723 card says the live forge already builds its body with `mk_alonzo_block_body`. Checked on main (738b5770): `forge/block.py:222-226` builds the body with `mk_alonzo_block_body` and takes its size and hash from `ledger/eras/block.py` (`block_body_size`, `hash_block_body`, which read the M7.1.12a body's own fields). No hand-built body or hash is left in `forge/`. M7.8.8a did this in commit 019b3165 (PR #277). The row is struck with that evidence; no code changed for it.

## What changed

`forgeShelleyBlock` is one era-polymorphic function in Haskell. vibe's port now is too. The era picks the body pattern and the protocol's `mkHeader`:

| Era | Body | Header | Signed by |
|---|---|---|---|
| Shelley, Allegra, Mary | `ShelleyBlockBody` (3 segments) | TPraos `BHeader` (15 fields, two VRF certificates) | `forgeTPraosFields` |
| Alonzo | `AlonzoBlockBody` (4 segments) | TPraos `BHeader` | `forgeTPraosFields` |
| Babbage, Conway | `AlonzoBlockBody` | Praos `Header` (one VRF certificate) | `forgePraosFields` |

```mermaid
flowchart TD
  HF["hardForkForgeBlock<br/>(era of the ticked ledger)"] --> E{era}
  E -- "Shelley / Allegra / Mary" --> SB["mk_shelley_block_body"]
  E -- "Alonzo" --> AB1["mk_alonzo_block_body"]
  E -- "Babbage / Conway" --> AB2["mk_alonzo_block_body"]
  SB --> TH["TPraos mkHeader:<br/>forgeTPraosFields, BHeader"]
  AB1 --> TH
  AB2 --> PH["Praos mkHeader:<br/>forgePraosFields, Header"]
  TH --> V["mkShelleyBlock + assert verifyBlockIntegrity<br/>(tpraosSlotsPerKESPeriod)"]
  PH --> V2["mkShelleyBlock + assert verifyBlockIntegrity<br/>(praosSlotsPerKESPeriod)"]
```

- New module `vibe.cardano.consensus.protocol.tpraos`, the forging half of `Ouroboros.Consensus.Protocol.TPraos`: `TPraosParams` and `mk_tpraos_params` (`mkTPraosParams`), `TPraosConfig`, `TPraosIsLeader`, `TPraosToSign`, `TPraosFields`, `forge_tpraos_fields` (`forgeTPraosFields`), the two `TPraosCannotForge` constructors and `tpraos_check_can_forge`. The rest of the protocol (`checkIsLeader` with the overlay schedule, the state updates) is TPraos validation, M7.3.18.
- `complete_consensus_config` completes `TPraosParams` to `TPraosConfig` with the hard fork's `EpochInfo`, as `ShelleyHFC.hs:265-270` does.
- `forge.block`: the TPraos `mkHeader`; the era's body; `_extract_tx` splits a transaction into `SegWitTx` parts for the Shelley family; a TPraos record's `check_can_forge` is `tpraosCheckCanForge` with `forgingVRFHash` (the hash of the record's own VRF key); `shelley_block_forging` (`shelleyBlockForging`). The interim forge-loop adapter `forge_block` builds a `TPraosConfig` for a TPraos era, and refuses a `PraosIsLeader` there by name. The forge loop's leader check is Praos's only, so it cannot make a TPraos proof yet.

`tpraosCheckCanForge` has two guards, run in Haskell's order:

1. the KES key's start period is after the wall-clock period (`slot div tpraosSlotsPerKESPeriod`): `TPraosCannotForgeKeyNotUsableYet`;
2. in the overlay schedule, the genesis delegate's registered VRF key hash is not ours: `TPraosCannotForgeWrongVRF`.

## How the bytes were checked

No signing key exists for any real TPraos block, but the ledger's example TPraos blocks were made with keys derived from fixed seeds. The consensus goldens `golden/cardano/disk/Block_{Shelley,Allegra,Mary,Alonzo}` are those blocks (`ledgerExamplesTPraos`, cardano-ledger `Test/Cardano/Protocol/TPraos/Examples.hs`). From the seeds alone:

- the cold key is Ed25519 of 32 bytes of `0x01`, and the VRF key is `genKeyVRF` of the same bytes;
- the KES key is Sum6KES of Blake2b-256 of the CBOR `[1, 0, 0, 0, 3]` (`seedFromWords (RawSeed 1 0 0 0 3)`);
- the two VRF certificates are `evalCertified` over Blake2b-256 of CBOR `0` and `1`.

With a real HotKey over that KES key, `forge_tpraos_fields` gives each golden header byte for byte: the KES signature, both certificates, the opcert, and the body hash of the era's own body constructor over the golden's transaction.

`forge_shelley_block` over the same transaction gives the golden disk block with one exception. The example header claims a body size of 2345, a placeholder, and the forge writes the body's actual size (`actualBodySize`, `Forge.hs:76`). With that field set to the real size, and the signature over it, the bytes are equal.

The 432 Alonzo blocks of the preview ImmutableDB fixture (chunks 00000 and 00001, written by the Haskell node) re-forge byte for byte from their own transactions. The HotKey stand-in checks that it is asked to sign exactly the producer's header body. Their headers carry `ProtVer 6 0` and `7 2`, both sides of preview's upgrade within Alonzo.

Mutants, each caught by the new tests: swapping the nonce and leader certificates in the header (13 failures), building every era's body with the Alonzo pattern (9), dropping the wrong-VRF guard (2), moving the KES guard by one period (3), and writing the body size off by one (9).

## 2026-12-29: the leader check, and the C2 cutover branch

The branch above waited unmerged while main moved on (the M7.8.9b typed `ShelleyValidatedTx`, the M7.6.9c envelope bytes on forged blocks, the M7.6.9d ChainDB cutover). It is merged, not rebuilt, into the C2 cutover branch `m7.8.8b-tpraos-forging-c2`, made from the current main. Two of the six conflicts needed thought:

- `_extract_tx(vtx, era)`: main's path for the mempool's typed `ShelleyValidatedTx` stays first. That type holds a `ConwayTx` (the mempool instance is Conway's only), so in Shelley, Allegra or Mary it is now a `TypeError` naming the era, never an Alonzo body. Then the era family's `SegWitTx` or `AlonzoSegWitTx`.
- main's ChainDB codec round trip for forged blocks now runs over Shelley to Conway, not only Babbage and Conway: the VolatileDB's hard fork codec takes the forged TPraos blocks too.

The task also named the TPraos `checkIsLeader` with the overlay schedule. It is now ported as a library function:

- `vibe.cardano.protocol.tpraos.overlay`: `OBftSlot`, `classify_overlay_slot` and `lookup_in_overlay_schedule` (cardano-protocol-tpraos `Rules/Overlay.hs:293-344`). All arithmetic is exact (`Fraction`), and the genesis key of an active slot is `Set.elemAt` over the keys in byte order.
- `vibe.cardano.consensus.protocol.tpraos`: `TickedTPraosState`, `meets_leader_threshold` (the raw 64-byte leader output through `checkLeaderValue`, not Praos's `"L"` hash) and `tpraos_check_is_leader`.

The overlay rows are worked by hand from Haskell's formulas. One row needs exact arithmetic: with d = 11/20 and slot 100, a float gives position 56 (`55.00000000000001`) where Haskell gives 55, and with f = 1/5 that is the difference between an active slot and a non-active one. The 600 rows of the 11.2.4 leader oracle run as Praos slots: their `mkInputVRF` hash XOR `seedL` is our `mkSeed`, and a leader's two certificates verify against their seeds. A `checkIsLeader` proof forged into a block in each TPraos era gives a header whose certificates verify under its own VRF key.

Mutants, each caught: float `d` (1 failure), unsorted genesis keys (10), the nonce seed swapped for the leader seed (2), and the threshold checked on `rho` instead of `y` (1).

## What is left

- What feeds the leader check in a running node: the TPraos `tickChainDepState` and the `TPraosLedgerView` forecast (the hard fork's TPraos `tick` and `check` still raise), and the TPraos consensus configs of `protocol_info_cardano`. Filling those configs also turns on the Byron-to-Shelley `tpraosInitialNonce` translation, which changes replays from Byron, so it stays with M7.3.18 (DEFER-LOW). Until then nothing in the running node makes a `TPraosIsLeader`. No target network is in a TPraos era, and preview forging stays off. The gap entry is now ["the TPraos eras forge as Haskell does, but the TPraos leader check is not wired into the hard fork yet"](../../specs/gaps/block_production.md).
- There is no devnet run here. A devnet that starts in a TPraos era needs the wiring above first.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The first counts in the preview test were guesses (10 blocks with transactions, one protocol version). | Measured and pinned: 2 blocks with transactions; versions 6.0 and 7.2. |
| `test_chunked_bignum_slices.py` called the private `_extract_tx(tx)`, which now takes the era (Shelley-family and Alonzo-family transactions split differently). | The test passes `CardanoEra.CONWAY`. |
| The float counterexample first picked for the exact-rational overlay row (`30 * 0.1`) is exactly 3.0 in IEEE doubles, so the test meant to show a float would disagree failed. | Searched for a real one: `100 * (11/20)` is `55.00000000000001` as a float. |
