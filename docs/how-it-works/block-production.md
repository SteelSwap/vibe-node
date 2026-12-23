# Block Production

If you run a stake pool, block production is where it all comes together. This is the moment your node creates a new block, adds it to the chain, and earns rewards for you and your delegators.

## Winning the Slot

Block production starts with the VRF lottery (see [Consensus](consensus.md)). At each slot, your node checks whether your pool has been elected leader. This happens privately — nobody else can tell whether you won until you publish your block, and even then, the VRF proof demonstrates you won fair and square.

The probability of winning depends on your pool's active stake relative to the total staked ADA. A pool with 1% of total stake will produce roughly 1% of all blocks over an epoch. The randomness ensures that no one can predict which pools will produce which blocks, preventing targeted attacks.

### The lottery, exactly

Every node must agree on who won each slot, to the last bit. Your node computes a VRF output from the slot number and the epoch nonce, hashes it into a number `p` between 0 and 1, and you win when

`p < 1 - (1 - f)^σ`

where `σ` is your pool's share of the stake and `f` is the active slot coefficient (1/20 on mainnet and preview: about one slot in twenty has a block).

The Haskell node never computes that power. It rewrites the test as `1 / (1 - p) < exp(-σ · ln(1 - f))` and sums the Taylor series of `exp` in 34-digit fixed-point arithmetic, stopping as soon as an error bound shows which side of the line the sum is on. Floating point, or even 40-digit decimals, give a different answer for VRF values close to the line, and one such slot is enough for vibe-node and Haskell to disagree about whether a block is valid. So vibe-node ports that arithmetic exactly, rounding included (`vibe.cardano.consensus.protocol.leader`). It is checked against 12,000 verdicts of Haskell's own `checkLeaderNatValue`, many of them one step either side of Haskell's boundary.

One special case: with `f = 1` (used on some test networks) the logarithm is undefined, and Haskell lets every VRF value win, so every pool leads every slot. vibe-node does the same.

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
