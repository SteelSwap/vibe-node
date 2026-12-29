# Block Production

If you run a stake pool, block production is where it all comes together. This is the moment your node creates a new block, adds it to the chain, and earns rewards for you and your delegators.

## Winning the Slot

Block production starts with the VRF lottery (see [Consensus](consensus.md)). At each slot, your node checks whether your pool has been elected leader. This happens privately — nobody else can tell whether you won until you publish your block, and even then, the VRF proof demonstrates you won fair and square.

The probability of winning depends on your pool's active stake relative to the total staked ADA. A pool with 1% of total stake will produce roughly 1% of all blocks over an epoch. The randomness ensures that no one can predict which pools will produce which blocks, preventing targeted attacks.

### When the forger wakes

The forger does not watch the wall clock itself. It waits on the node's **blockchain time** (see [the node's clock](consensus.md#the-nodes-clock)), which publishes the current slot from the era history of the node's ledger, and it runs the leadership check once each time that slot changes: exactly the Haskell node's `knownSlotWatcher`. Three things follow, all as in the Haskell node:

- While the current slot is **unknown** (the node's tip is so far behind that the clock is past its era history's horizon, as during a long sync), the forger does nothing at all, not even the "start leadership check" trace. It starts again on its own once the tip catches up.
- If the forger falls behind (a loaded machine), it checks the latest slot and never the ones it missed.
- A block arriving in the middle of a slot does not make it check that slot again.

```mermaid
flowchart LR
    T[blockchain time<br/>current slot] -->|unknown| W[wait]
    T -->|slot changed| C[leadership check<br/>for that slot]
    C --> W
    W -->|slot changed| T
```

vibe-node runs this since module 3.17b (December 2026). Before, the forger read the wall clock with a single-era formula and woke on every block arrival; on networks that started in Byron (preprod, mainnet) its epoch numbers were wrong. Two interim skips of its own remain until the forge port (module 8.15): it waits for its first sync with a peer, and it skips slots in a later epoch than its tip. Those epochs now come from the era history too.

### The lottery, exactly

Every node must agree on who won each slot, to the last bit. Your node computes a VRF output from the slot number and the epoch nonce, hashes it into a number `p` between 0 and 1, and you win when

`p < 1 - (1 - f)^σ`

where `σ` is your pool's share of the stake and `f` is the active slot coefficient (1/20 on mainnet and preview: about one slot in twenty has a block).

The Haskell node never computes that power. It rewrites the test as `1 / (1 - p) < exp(-σ · ln(1 - f))` and sums the Taylor series of `exp` in 34-digit fixed-point arithmetic, stopping as soon as an error bound shows which side of the line the sum is on. Floating point, or even 40-digit decimals, give a different answer for VRF values close to the line, and one such slot is enough for vibe-node and Haskell to disagree about whether a block is valid. So vibe-node ports that arithmetic exactly, rounding included (`vibe.cardano.consensus.protocol.leader`). It is checked against 12,000 verdicts of Haskell's own `checkLeaderNatValue`, many of them one step either side of Haskell's boundary.

One special case: with `f = 1` (used on some test networks) the logarithm is undefined, and Haskell lets every VRF value win, so every pool leads every slot. vibe-node does the same.

### Where σ comes from

The arithmetic is only half of the lottery. The other half is `σ`, and Haskell reads it from the ledger: its pool distribution `nesPd`, which the ledger rebuilds at every epoch boundary after paying that epoch's rewards. For every slot, Haskell's forge takes the ledger state of the block it is about to build on, and *forecasts* the ledger view from it to the slot: inside the epoch nothing changes, and across an epoch boundary the forecast installs the distribution the boundary will install. The forecast reaches only `3k/f` slots past that block (the stability window), and beyond it the forge skips the slot.

vibe-node does exactly this. Its chain database applies every block to the ledger (rewards and epoch boundaries included), and the forge asks it for the ledger state at the block it builds on, forecasts from it, and ticks that state's nonces to the slot.

```mermaid
flowchart LR
    T["block the forge builds on"] --> L["ledger state there<br/>(from the chain database)"]
    L --> F["forecast to the slot<br/>(σ from nesPd)"]
    L --> N["nonces ticked to the slot"]
    F --> C["leader check"]
    N --> C
```

Two limits remain, and neither affects any network vibe-node runs on today (all are in the Conway era): the forecast does not yet cross from one era into the next (a slot past a scheduled era change is skipped), and eras before Babbage have no forecast yet. Until December 2026 vibe-node's σ came from a separate stake copy that missed rewards, and the forge refused to lead wherever that copy was the only source; that copy is no longer read. The gap entry has the Haskell references: [the forge loop's ledger view is the forecast from the ledger state at bcPrevPoint](../specs/gaps/consensus.md#consensus-the-forge-loops-ledger-view-is-the-forecast-from-the-ledger-state-at-bcprevpoint).

## Forging a Block

When your pool wins a slot, the node has about one second to forge the block and get it out to the network. Here's what happens:

1. **Collect transactions** from the [mempool](mempool.md), selecting those that fit within the maximum block size and maximize fee revenue.
2. **Build the block body** containing the selected transactions.
3. **Create the block header** with the slot number, the VRF proof (proving you won the lottery), the hash of the previous block, and other metadata.
4. **Sign everything** with the node's KES (Key Evolving Signature) key. KES keys evolve over time — each signing period uses a different key, so compromising a key only affects a limited time window.

The header also carries a **protocol version**. It is not the chain's current
version: it is the version the producing node says it is ready for. The Haskell
node writes its declared version there, 11.6 (12.0 with
`ExperimentalHardForksEnabled`), and refuses headers from others whose major
version is above its own (`ObsoleteNode`). vibe-node computes the same value from
its configuration (`CardanoProtocolParams.cardano_protocol_version`); the forge
still writes 11.0 until the forging module switches to it.

The finished block is then broadcast to all connected peers through the [miniprotocols](miniprotocols.md). Other nodes verify the VRF proof and KES signature before accepting it.

![Block Production](../assets/how-it-works/block-production.svg)

## Body and Header Bytes

A block body is not one list of transactions. Since Shelley, Cardano
*segregates* the witnesses: each part of every transaction goes into its own
sequence, and the sequences sit side by side inside the block's list. A
Shelley, Allegra or Mary block has three segments; from Alonzo a fourth lists
the transactions whose scripts failed (they are kept in the chain so their
collateral can be taken):

```mermaid
flowchart LR
    subgraph Block["block = [header, segments...]"]
        H["header<br/>(carries body_hash, body_size)"]
        S1["1. tx bodies<br/>[body₀, body₁, ...]"]
        S2["2. witness sets<br/>[wits₀, wits₁, ...]"]
        S3["3. auxiliary data<br/>{index: aux}"]
        S4["4. invalid tx indices<br/>[i, ...] (Alonzo on)"]
    end
    S1 --> h1["blake2b-256"]
    S2 --> h2["blake2b-256"]
    S3 --> h3["blake2b-256"]
    S4 --> h4["blake2b-256"]
    h1 & h2 & h3 & h4 --> cat["h₁ ‖ h₂ ‖ h₃ ‖ h₄"] --> bh["blake2b-256 = body_hash"]
    bh -. "must equal" .-> H
```

The **body hash** is a hash of hashes: each segment's bytes are hashed, the
32-byte results are concatenated, and that is hashed again (Haskell's
`hashShelleySegWits` and `hashAlonzoSegWits`). The **body size** is the number
of bytes in the segments. Both are taken over the bytes exactly as they
arrived. CBOR allows several spellings of one value (a list can be written
with its length up front or as an open-ended list closed by a break byte), so
re-encoding a body and hashing the result can give a different hash. On the
preview chain this is not hypothetical: 26 of 460 recent Conway blocks in our
Haskell-written test fixture spell every segment open-ended, and the Haskell
node adopted them all.

The decoder also checks what the bytes cannot say on their own, with the
Haskell node's own failure texts: there are as many witness sets as bodies,
every auxiliary-data index names a transaction, and every invalid-transaction
index is in range. An invalid-transaction list that is in range but out of
order still decodes, as in Haskell, whose node throws an exception only
later, when it builds the transactions.

Inside a Conway block every transaction part is decoded too, with the same
decoders a lone transaction gets: the body, the witness set and the auxiliary
data, each at Conway's decoder version. So a block that carries one bad part
(a 63-byte signature, a duplicate map key, an empty certificate list, a
witness with a trailing item) cannot be decoded at all, exactly as the Haskell
node refuses it, while spellings Haskell accepts (a non-minimal fee, an
open-ended body map, a repeated key witness) decode. The decoded parts are
kept, so the block's transactions come out typed, with the TxIds Haskell
computes from the original body bytes.

```mermaid
flowchart LR
    B["Conway block bytes"] --> D["strict block codec<br/>(eraProtVerLow 9)"]
    D --> P1["each body:<br/>ConwayTxBody"]
    D --> P2["each witness set:<br/>TxWits"]
    D --> P3["each aux data:<br/>TxAuxData"]
    P1 & P2 & P3 -- "alonzoSegwitTx + IsValid flags" --> T["typed ConwayTx list (abbTxs)"]
    T -- "from_txs: original part bytes" --> R["rebuilt body = same bytes, same hash"]
    P1 -. "any part refused" .-> X["block undecodable"]
```

For forging, vibe-node ports the constructor Haskell uses. It builds the
segments from each transaction's original part bytes, with definite lengths
up to 23 items and open-ended lists above that, so a body built with it has
the body hash every Haskell node computes. Rebuilt from their transactions,
the 866 fixture bodies with definite-length segments come out byte for byte.
`AlonzoBlockBody.from_txs` takes typed transactions (a decoded block's
`ConwayTx` values, or the mempool's) and does the same: over the typed
transactions of the 460 fixture Conway blocks it gives the exact bytes and
hash of the 434 with definite segments, and the same parts under Haskell's
own heads for the other 26.

vibe-node ports both bodies (`vibe.cardano.ledger.eras.shelley.block_body`,
`vibe.cardano.ledger.eras.alonzo.block_body`) and the per-era block codec
(`vibe.cardano.ledger.eras.block`). They are checked against 892 blocks an
11.2.4 Haskell node wrote and adopted, the ledger's Alonzo goldens and 202
Haskell verdicts on deliberately malformed bodies. The Conway transaction
parts (`vibe.cardano.ledger.eras.conway.block_body`, `TX_PARTS`) are checked against
the TxIds the Haskell oracle gives for all 418 fixture transactions and its
verdicts on 80 blocks with one mutated part. Pre-Conway transactions inside a
body still stop the strict codec with an error naming their module (M7.1.15).
Since M7.8.8a the forge builds its body with this constructor too, stamps the
header with the node's protocol version (11.6 for cardano-node 11.2.4) and
writes the block with the era tag of the era it was forged in. Re-forged from
their own transactions, 1,125 blocks Haskell's `db-synthesizer` made and 434
preview blocks come out byte for byte.
Since M7.8.8b the earlier Shelley-based eras forge too: Shelley, Allegra and
Mary with the three-segment Shelley body, Alonzo with the Alonzo body, all
under a TPraos header, which carries two VRF certificates (one for the nonce,
one for the leader value) where a Praos header has one. Signed with keys
derived from the ledger's fixed test seeds, vibe-node writes Haskell's golden
TPraos headers byte for byte, and 432 preview Alonzo blocks re-forge exactly.

## The Operational Certificate

Stake pool operators don't use their cold keys directly. Instead, they create an **operational certificate** (opcert) that delegates block-signing authority to a hot KES key. The cold key stays offline and safe. If the KES key is compromised, the operator generates a new opcert with a new KES key — the pool's pledge and delegation are unaffected.

This layered key scheme is one of the reasons Cardano stake pools are considered safe for delegators. The keys that sign blocks are different from the keys that control the pool's registration and pledge.

## The Life of a KES Key

Time is cut into **KES periods** of `slotsPerKESPeriod` slots (129,600 slots, 36 hours, on mainnet), and the current period is simply `slot div slotsPerKESPeriod`. An opcert names the period its KES key starts in, `c0`, and the key may be used for `maxKESEvolutions` periods (62 on mainnet), so it is valid in `[c0, c0 + maxKESEvolutions)`. The end is exclusive. The key itself (`Sum6KES`) could last 64 periods, but genesis cuts that short.

vibe-node manages the key exactly as Haskell's `HotKey` does (`Ouroboros.Consensus.Protocol.Ledger.HotKey`, ported in `vibe.cardano.consensus.protocol.hotkey`). The key from the key file counts as evolution 0. Before each slot's leadership check the forge asks the hot key to **evolve** to the wall-clock period:

```mermaid
stateDiagram-v2
    [*] --> Usable: mkHotKey (opcert, key at evolution 0)
    Usable --> Usable: evolve(p), p before c0 — nothing changes (Updated)
    Usable --> Usable: evolve(p), p in range — key evolves forward, old keys forgotten (Updated)
    Usable --> Poisoned: evolve(p), p at or past c0 + maxKESEvolutions — KESCouldNotEvolve
    Poisoned --> Poisoned: evolve(p) — KESKeyAlreadyPoisoned
    Poisoned --> [*]: finalize
```

- **Before the start period** the key does not change, and `praosCheckCanForge` answers `PraosCannotForgeKeyNotUsableYet`: the node skips the slot instead of forging a block every Haskell node would reject (`KESBeforeStartOCERT`).
- **Inside the range** the key evolves forward one period at a time and each old key is forgotten, which is what gives KES its forward security. Moving backwards does nothing.
- **At the end period** the key is *poisoned*: it is erased and `evolve` reports `KESCouldNotEvolve`. The node keeps running and following the chain; it just cannot forge until the operator installs a new opcert and KES key. Signing with, or reading the opcert of, a poisoned key is a programming error, exactly as in Haskell.

These rules are checked against Haskell itself: `tests/conformance/vectors/consensus/hotkey/hotkey.json` records what the 11.2.4 `HotKey`, `praosCheckCanForge` and `forgePraosFields` return on a cardano-cli KES key (periods before the start, every tree boundary, the last period, past the end, a poisoned key, `maxKESEvolutions` of 0, 2, 62, 64 and 65), and `packages/vibe-cardano/tests/consensus/test_hotkey.py` replays every call. The forge loop that will call the hot key once per slot is the Forge.hs port (M7.8.15).

## How It Connects

- Block production is triggered by [**consensus**](consensus.md) when the node's pool wins the VRF lottery.
- Transactions come from the [**mempool**](mempool.md), pre-validated by the [**ledger**](ledger.md).
- The new block is serialized to CBOR by [**serialization**](serialization.md) and sent to peers via [**networking**](networking.md).
- The block immediately enters [**storage**](storage.md) in the volatile store.
