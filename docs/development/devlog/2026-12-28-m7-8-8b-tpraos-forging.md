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

## What is left

- The TPraos leader check (`checkIsLeader` with the overlay schedule) and the TPraos consensus configs of `protocol_info_cardano` are M7.3.18 (DEFER-LOW). Until then nothing in the running node makes a `TPraosIsLeader`. No target network is in a TPraos era, and preview forging stays off. The gap entry is now ["the TPraos eras forge as Haskell does, but no TPraos leader check feeds them yet"](../../specs/gaps/block_production.md).
- There is no devnet run here. A devnet that starts in a TPraos era needs the leader check first.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The first counts in the preview test were guesses (10 blocks with transactions, one protocol version). | Measured and pinned: 2 blocks with transactions; versions 6.0 and 7.2. |
| `test_chunked_bignum_slices.py` called the private `_extract_tx(tx)`, which now takes the era (Shelley-family and Alonzo-family transactions split differently). | The test passes `CardanoEra.CONWAY`. |
