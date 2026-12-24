# Consensus

Every time you delegate your ADA to a stake pool, you're participating in consensus. Your delegation gives that pool a better chance of being selected to create the next block — and that selection process is at the heart of how Cardano agrees on a single version of history.

## How the Network Agrees

Cardano uses a consensus protocol called **Ouroboros Praos**. Its job is to answer two fundamental questions: *who gets to make the next block?* and *which chain is the real one when there's a disagreement?*

Time on Cardano is divided into **slots** and **epochs**. Today a slot is one second and an epoch is 432,000 slots, about 5 days, but it was not always so: in the Byron era a slot was 20 seconds and an epoch 21,600 slots (still 5 days). Every slot is an opportunity for a block to be created, but most slots are empty — only about 5% of slots actually produce a block. This is by design: spacing out blocks gives the network time to propagate each one before the next arrives. [Telling the time across eras](#telling-the-time-across-eras) explains how the node converts between slots, epochs and the clock when the rules change at a hard fork.

At each slot, every stake pool secretly runs a **VRF lottery** (Verifiable Random Function). The pool combines its private key with the slot number to produce a random output. If that output falls below a threshold determined by the pool's stake, the pool wins the right to produce a block. More stake means a lower threshold, which means a higher chance of winning — but it's still random. Small pools win too, just less often.

![Consensus](../assets/how-it-works/consensus.svg)

## Where the Randomness Comes From

The VRF lottery needs a random seed that nobody can choose: the **epoch nonce**. Every node computes it from the chain itself, so every node gets the same one.

Each block carries a VRF output from the pool that made it. The node folds every block's output into a running value, the **evolving nonce**. Near the end of each epoch the node stops copying the evolving nonce into the **candidate nonce**, so that the last blocks of an epoch cannot steer the next epoch's seed. At the epoch boundary the candidate is mixed with the hash of the last block of the previous epoch, and the result becomes the new epoch nonce.

```mermaid
flowchart LR
    B["each block's VRF output"] --> E["evolving nonce"]
    E -->|"until the cut-off before the epoch end"| C["candidate nonce"]
    C -->|"at the epoch boundary, mixed with<br/>the previous epoch's last block hash"| N["next epoch nonce"]
```

How long before the end the candidate freezes depends on the era. In Babbage it is 3k/f slots (25,920 on preview, 129,600 on mainnet); from Conway it is 4k/f slots (34,560 on preview, 172,800 on mainnet), which leaves room for Ouroboros Genesis. vibe-node takes the window from the era, as the Haskell node does, and checks its result against nonce states the Haskell node wrote.

## Telling the Time Across Eras

Because slot length and epoch size can change at every hard fork, "which epoch is slot 50,000,000?" has no single formula. The node keeps an **era history**: for each era, where it started (a time, a slot and an epoch), where it ends, and its slot length and epoch size. Converting a slot to an epoch or a clock time means finding the era that contains the slot and counting from that era's start.

The last era's end is the interesting part. Nobody knows when the next hard fork will happen until it is voted in, so the node only trusts the current rules for a **safe zone** past its ledger tip (on mainnet, 3k/f = 129,600 slots, a day and a half). Beyond that point, the **horizon**, a conversion has no answer: the node raises a "past horizon" error and waits, rather than guess. A header from beyond the horizon cannot be checked yet, so it is not judged until the node's ledger catches up.

```mermaid
flowchart LR
    B["Byron<br/>20 s slots<br/>21,600-slot epochs"] -->|"hard fork at epoch 208"| S["Shelley … Conway<br/>1 s slots<br/>432,000-slot epochs"]
    S -->|"ledger tip + safe zone"| H(["horizon:<br/>past here, no answer yet"])
```

vibe-node's era history is a port of the Haskell node's `Ouroboros.Consensus.HardFork.History`: the same era summaries, the same boundary rules down to the picosecond, and the same bytes on the wire when a wallet asks for the history (`GetInterpreter`). It is checked against answers computed by the Haskell code itself, for thousands of slots, epochs and times around every era boundary and the horizon. Until module 3.17 wires it in, the running node still uses the older single-era arithmetic.

## Eras and the Hard Fork Combinator

Cardano has changed its rules seven times without restarting the chain: Byron, Shelley, Allegra, Mary, Alonzo, Babbage and Conway. The Haskell node handles this with the **hard fork combinator**, and vibe-node copies its shape. The node's ledger state is not "the Conway state"; it is a **telescope**: one small entry for every era the chain has already left (just where that era started and ended) and the full state of the era it is in now. The length of the telescope tells you the era: seven entries means Conway. The node's protocol state (the nonces and the counters Praos keeps) is a second telescope of the same shape.

```mermaid
flowchart LR
    subgraph T["ledger state on preview: a telescope of 7"]
        direction LR
        B["Byron<br/>past: epochs 0–0"] --> S["Shelley<br/>past: 0–0"] --> A["Allegra<br/>past: 0–0"] --> M["Mary<br/>past: 0–0"] --> AL["Alonzo<br/>past: 0–3"] --> BA["Babbage<br/>past: 3–646"] --> C["Conway<br/>current: full ledger state<br/>from epoch 646"]
    end
    C -.->|"next era voted in<br/>and k blocks deep"| D(["the era it would cross into"])
```

Two questions the telescope answers are where the era history comes from and when the next hard fork happens. The past entries give the history up to the current era. The current era ends either at a fixed epoch from the node's configuration (test networks start at epoch 0 this way) or when the ledger has *adopted* the next era's protocol version: next epoch's parameters carry the new major version, and at least k blocks were added after that epoch's voting deadline, so the vote cannot be rolled back. Until then the era's end is a safe zone past the ledger tip, which is the horizon described above. When a slot reaches a known boundary, the node closes the current era (it becomes a past entry) and translates its state into the next era.

vibe-node's telescope is a port of `Ouroboros.Consensus.HardFork.Combinator.State` and the Shelley era's `ShelleyHFC`. It reads and writes the ledger snapshots of the Haskell node byte for byte (checked against the Haskell node's own golden files and against snapshots a Haskell node wrote on a devnet). On preview only the past-era bounds are checked so far: cut from a snapshot a Haskell node wrote, they decode to the same era ends Haskell's era parameters give. That older snapshot writes each bound with 3 fields, so vibe's re-encoding is not the same bytes: like Haskell's `Serialise Bound` (`HardFork/History/Summary.hs:573-581`), vibe always writes 4. The era history it implies, the summary a wallet gets from the `GetInterpreter` query, is the same bytes the Haskell node computes for the same devnet snapshot, including with a hard fork to the next era scheduled. The translations from one era's state to the next are module 3.15; a node started from a Mithril snapshot is already in Conway and has no boundary left to cross.

## Checking a Header

A node learns about a new block from its **header** first: a small record with the slot, the block number, the hash of the previous block and the pool's signatures. The node checks the header before it downloads the body, so a bad block costs almost nothing to reject.

For each chain it follows, the node keeps a **header state**: the tip it has accepted so far (its slot, block number and hash) and the protocol's own state (nonces, operational-certificate counters). A new header must fit on that tip. The checks run in a fixed order, and the first one that fails is the answer, because the Haskell node gives the same error names in the same order:

```mermaid
flowchart LR
  H[new header] --> A[block number:<br/>tip + 1] --> B[slot:<br/>after the tip] --> C[previous hash:<br/>the tip's] --> D[checkpoint,<br/>if configured] --> E[era checks:<br/>right era, version,<br/>header and body size] --> F[protocol checks:<br/>VRF, KES, OCert]
  F --> T[new tip]
```

The first four checks are the same for every era. Across a hard fork they still apply: the first block of a new era must still be the next block number in a later slot. The era checks come next. The header must belong to the era the node expects at that slot, and then that era's limits apply (at Shelley and later, the protocol version the node supports, and the header and body sizes). Last come the protocol checks of Praos.

The node also keeps a short **history** of header states, one per header back to the last k blocks. When a peer rolls back, the node rewinds to the state it had at the rollback point instead of recomputing it.

This is a port of the Haskell node's `Ouroboros.Consensus.HeaderValidation` and `HeaderStateHistory`, together with the hard fork combinator's versions for blocks of any era (module 3.8a). The header states it writes are byte-identical to the ones in the Haskell node's golden files and in a ledger snapshot a Haskell node wrote. It also accepts all 460 headers of three chunks of preview chain that a Haskell node stored. The era-specific checks (module 3.8b) and the Byron "epoch boundary block" rules are still to come, and nothing in the running node calls this code yet.

## Forks and Chain Selection

Sometimes two pools win the same slot and produce competing blocks. This creates a temporary **fork** — two versions of the chain that diverge at one point. The network resolves forks with a simple rule: **the longest chain wins**. Since each pool builds on the chain it knows about, the fork typically resolves within a few slots as one branch naturally gets more blocks added to it.

To compare a fork with its own chain, the node describes every candidate as a **chain diff**: "roll back *n* blocks of my chain, then add these blocks". The diff starts at the point where the fork and the current chain last agree, its **intersection**, however far back that is. Blocks do not always arrive in order. If B2 and B3 arrive before B1, they wait in the volatile store, connected to nothing. When B1 arrives, the node walks back from B1 to the current chain, then forward through every block already stored after it, so the candidate is B1, B2 and B3 together, not B1 alone. This is the Haskell node's `Ouroboros.Consensus.Fragment.Diff` and `ChainDB.Impl.Paths` (`isReachable`, `extendWithSuccessors`, `maximalCandidates`), ported in `vibe.cardano.storage.chain_db.{chain_diff,paths}` and checked with Haskell's own `prop_isReachable` property and the ChainDB reference model.

```mermaid
flowchart LR
  G((genesis)) --> A0[A0] --> A1[A1] --> A2[A2: current tip]
  A0 --> B1[B1 arrives last] --> B2[B2 arrived first] --> B3[B3 arrived second]
  B3 -.-> D["candidate diff: roll back 2 (A1, A2), add B1 B2 B3"]
```

The new chain selection that uses these diffs replaces the current one in the ChainDB cutover (rework module 6.9). Until then the running node still walks fork candidates with its older code, although the equal-length tiebreak below is already Haskell's.

### When Two Forks Are Equally Long

Forks of the same length are common: two pools win nearby slots and neither block has a child yet. Every node has to pick the same one, or the network stays split until the next block. The Haskell node settles it with **Praos chain order** (`Ouroboros.Consensus.Protocol.Praos.Common.comparePraos`), and vibe-node now uses the same rule (`vibe.cardano.consensus.protocol.praos_common.compare_praos`):

1. **Longer wins.** A candidate with a higher block number is always preferred; a shorter one never is.
2. **Same pool, same slot: the newer key wins.** If both tips were made by the same pool in the same slot, the one whose operational certificate has the higher issue number wins. A pool that rotated its hot key after a compromise keeps its new blocks, not the leaked key's.
3. **Otherwise, the lower VRF wins, if the tips are close.** Each block header carries a VRF output that nobody can choose. The lower one wins. From Conway the comparison only applies when the two tips are at most **5 slots** apart; further apart, the node keeps the chain it already has. Before Conway the distance did not matter. This rule is per era: the node asks the era of the newer tip.

```mermaid
flowchart TD
  S["candidate vs our tip"] --> L{"block numbers?"}
  L -->|"candidate higher"| Y["switch"]
  L -->|"candidate lower"| N["stay"]
  L -->|"equal"| I{"same pool<br/>and same slot?"}
  I -->|"yes, candidate issue no. higher"| Y
  I -->|"yes, candidate issue no. lower"| N
  I -->|"no, or issue no. equal"| W{"VRF compared?<br/>(before Conway: always;<br/>from Conway: slots at most 5 apart)"}
  W -->|"no"| N
  W -->|"yes"| V{"candidate VRF lower?"}
  V -->|"yes"| Y
  V -->|"no"| N
```

Two details matter for agreeing with the Haskell node:

- **Which VRF.** Shelley to Alonzo headers carry two VRF outputs, one for the epoch nonce and one for leader election. The tiebreak uses the **leader** one. From Babbage there is only one.
- **The rule is not transitive.** Take three tips of the same length at slots 0, 3 and 6, with VRFs 3, 2 and 1. From Conway, the tip at slot 3 beats the one at slot 0, the one at slot 6 beats the one at slot 3, but the one at slot 6 does not beat the one at slot 0: they are 6 slots apart, so their VRFs are never compared. So "pick the best of all candidates, then decide" can give a different answer from Haskell. The Haskell node first keeps only the candidates it prefers over its own tip, and only then sorts them; vibe-node's ChainDB does the same. The Haskell source spells this example out (`Praos/Common.hs`, lines 213 to 228).

The answers are checked against Haskell's own code, not a port of it: a small exporter built from ouroboros-consensus 5.5.0.0 (cardano-node 11.2.4) runs Haskell's chain-order test generator and writes 2,108 comparisons, including the non-transitive example above, and vibe-node gives the same answer on every one (`tests/conformance/consensus/test_chain_order_vectors.py`). The running ChainDB reads each tip's view through the older header decoder until chain selection moves to typed headers (rework modules 3.14 and 6.9).

The **security parameter k** (set to 2160 on mainnet) defines how deep a block needs to be before it's considered final. Once 2160 blocks have been built on top of your transaction's block, it's permanent. No amount of forking can undo it. This gives Cardano strong settlement guarantees — after about 20 minutes, your transaction is set in stone.

## How It Connects

- Consensus receives new blocks from [**miniprotocols**](miniprotocols.md) (chain-sync and block-fetch) and decides whether they extend the best chain.
- Valid blocks are passed to the [**ledger**](ledger.md) to apply their transactions and update the chain state.
- When the node's pool wins a slot, consensus triggers [**block production**](block-production.md).
- The chain state is persisted by [**storage**](storage.md), including both the immutable history and the volatile tip.
