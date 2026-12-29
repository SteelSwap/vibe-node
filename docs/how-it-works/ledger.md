# Ledger Rules

Every time you send ADA or interact with a DeFi protocol, the ledger rules are the reason your transaction either succeeds or gets rejected. They're the rulebook of the Cardano blockchain — enforcing that no ADA is created from thin air and that every transaction plays fair.

## The UTxO Model

Cardano uses a model called **Extended UTxO** (Unspent Transaction Output). Instead of tracking account balances like a bank, Cardano tracks individual "coins" — each one is a UTxO with a specific value sitting at a specific address. When you "send" ADA, you're really consuming one or more UTxOs and creating new ones.

Think of it like paying with cash. You hand over a 10 ADA note and a 5 ADA note to pay for something that costs 12 ADA. The transaction consumes both inputs (15 ADA total), creates one output for the recipient (12 ADA), and creates another output back to you as change (3 ADA, minus the fee). The old notes are gone; new ones exist in their place.

This model has a powerful property: transactions can be validated independently. If two transactions spend different UTxOs, they can't conflict with each other. This makes parallel validation possible and eliminates entire classes of race conditions.

![Ledger Rules](../assets/how-it-works/ledger.svg)

## What Gets Checked

When a transaction arrives, the ledger runs it through a gauntlet of checks:

- **Do the inputs exist?** Every UTxO being consumed must actually exist and not have been spent already.
- **Are the signatures valid?** The owner of each input must have signed the transaction.
- **Does the balance add up?** Total inputs must equal total outputs plus the fee. No ADA can appear or vanish.
- **Is the fee sufficient?** The fee must meet the minimum required by the current protocol parameters: a fixed part, a price per byte of the transaction, the price of the script execution budgets it declares, and, since Conway, a fee for the reference scripts it uses. That last fee gets dearer by tiers: every 25,600 bytes of reference script the price per byte goes up by a factor of 1.2, and the total is rounded down only once, at the end. The size that counts is the size of the bytes the transaction arrived with (without its is-valid flag), never a re-encoding. Every output must also hold a minimum amount of ADA: 160 bytes of overhead plus the output's own size, times the per-byte price. vibe-node's fee, size and minimum-ADA arithmetic is checked against the numbers the Haskell ledger reported for 500 test transactions, for 908 real preview transactions (every one's minimum fee is the Haskell ledger's), for reference scripts on both sides of every 25,600-byte tier up to the 200 KiB limit, and for outputs with tokens, inline datums and reference scripts. One subtlety: the output check measures an output's bytes as they arrived, while the "minimum ADA of this output" helper wallets use (`getMinCoinTxOut`) re-encodes the output first, so an output written in an unusual but valid way can get two different answers.
- **Are native tokens balanced?** If the transaction involves tokens (NFTs, fungible tokens), those must balance too.
- **Do scripts pass?** If any input is locked by a smart contract, that contract must approve the spend (see [Script Evaluation](plutus.md)). The simplest scripts, native scripts, are just rules about signatures and time: "signed by this key", "all of", "any of", "at least m of" these rules, "not before slot s", "not after slot s". The time rules are judged against the transaction's own validity interval, not against the slot the node happens to be at: a "not before slot s" rule holds only if the transaction itself says it is invalid before some slot at or after s; a transaction with no such lower bound never satisfies it, however late it is submitted. Only ordinary key witnesses count as signatures. The scripts a transaction must run are found by position: each certificate, proposal, withdrawal, vote or input that needs a script gets the index it has among all items of its kind, and that index is how a redeemer points at it.
- **Is it on time?** A transaction may say "not valid before slot a" and "not valid from slot b on"; the slot it is applied in must fall inside that window.
- **Is it small enough?** The transaction must fit the maximum size, its scripts' declared budgets must fit the per-transaction limit (memory and steps each), and it may use only so many collateral inputs.
- **Does an input appear twice?** At protocol versions 9 and 10 an input may not be both spent and referenced; from version 11 that is allowed.

In the Haskell node, which vibe-node copies, the checks of one rule do not stop at the first problem: they all run, and the transaction is rejected with the list of everything that failed, in a fixed order. The error the node sends back is that list, encoded the same way every time, and vibe-node's encoding of these failures is checked byte for byte against the Haskell node's answers for 75 rejected test transactions.

The ledger also handles staking operations (delegation, pool registration), governance actions (votes, proposals), and protocol parameter updates — each with their own set of rules.

Staking certificates go through two of those rules, ported from the Haskell node. **DELEG**
covers stake keys:

- It registers a key, and the deposit must equal the current key deposit.
- It unregisters a key. The key must have a zero reward balance, and the refund must equal the deposit the key actually paid.
- It delegates a key's stake to a registered pool, its vote to a registered DRep (or "always abstain" / "always no confidence"), or both.
- It can do a registration and a delegation in one certificate.

**POOL** covers stake pools:

- It registers a pool. The cost must be at least the minimum, the reward account must be on the right network, and the metadata hash must be at most 32 bytes. From protocol version 11, the VRF key must not belong to another pool.
- It re-registers a pool. The new parameters wait for the next epoch, and a pending retirement is cancelled.
- It schedules a retirement for an epoch after the current one and at most `eMax` epochs ahead.

Every failure is reported exactly as the Haskell node reports it, in the same order and with
the same bytes. The Haskell ledger also keeps, for each pool and each DRep, the set of
accounts that delegate to it, and DELEG updates those sets one member at a time, as Haskell
does. When the sets live on disk, a delegation therefore writes one row, not a whole set.
201 certificate cases, at protocol versions 9, 10 and 11, give the same verdicts,
state and error bytes as the Haskell node's ledger.

Above them, **CERTS** takes a transaction's certificates in the order they appear in the
body. **CERT** sends each one to DELEG, POOL or **GOVCERT**, and each certificate is
judged against the state the earlier ones left. GOVCERT covers the governance
certificates:

- It registers a DRep. The deposit must equal the current DRep deposit, and the DRep's
  expiry is set `drepActivity` epochs ahead, less the dormant epochs from protocol
  version 10.
- It unregisters a DRep. The refund must equal the deposit the DRep paid, and every
  account that delegated its vote to the DRep loses that delegation.
- It updates a DRep's anchor, which also renews its expiry.
- It authorizes a committee member's hot key, or records the member's resignation. The
  member must be on the committee or be added by a pending `UpdateCommittee` proposal,
  and a member who resigned cannot do either again.

Before the certificates, the ledger checks the transaction's reward withdrawals. Each one
must name a registered account on the right network and take its whole balance. From
protocol version 10, a key-hash account must also have delegated its vote. The ledger
then renews the expiry of every DRep that votes in the transaction, adds the dormant
epochs to every DRep's expiry if the transaction has a proposal, and empties the
withdrawn accounts. 195 such transactions, at protocol versions 9, 10 and 11, give the
same verdicts, state and error bytes as the Haskell node's ledger.

These rules are on the node's live path for blocks since the ChainDB cutover (M7.6.9d):
every block goes through the transaction rule that wraps them (LEDGER, M7.4.21). The old
lenient certificate path was deleted by M7.4.26. Transactions submitted to the mempool
reach them with M7.8.9.

Proposals and votes go through the **GOV** rule, a port of the Haskell node's
`Conway.Rules.Gov`. Each proposal must pay exactly the governance-action deposit, return
it to a registered stake account on the right network, be well formed (no empty or
out-of-range parameter change, no zero treasury withdrawal), carry the constitution's
guardrails script hash when it changes parameters or withdraws from the treasury, and
point at the right parent: the last enacted action of its kind or a pending one of the
same kind. A hard fork must step to the next version (the next minor, or the next major
with minor 0). Each vote must come from a known voter (a committee hot key, a registered
DRep or a registered pool), name a live action, and be one that voter may cast: pools
do not vote on a new constitution or treasury withdrawals, the committee does not vote
on its own replacement or on no-confidence. In the bootstrap phase (protocol version 9)
only parameter changes, hard forks and info actions may be proposed, the committee and
pools vote only on those, and DReps only on info actions. The failures, their order and their bytes are checked against the Haskell node's
`applyTx` at protocol versions 9, 10 and 11 (59 transactions at each, frozen in
`tests/conformance/vectors/ledger/gov/`), and the Haskell node's own GOV tests are
transcribed.

```mermaid
flowchart TD
    T["transaction:<br/>proposals + votes"] --> U{"PV 11+:<br/>unelected committee voters?"}
    U --> P["each proposal in order:<br/>bootstrap, hard-fork step, well-formed,<br/>accounts, deposit, network,<br/>guardrails, parent"]
    P --> V["votes: voters exist?<br/>actions exist? bootstrap?<br/>expired? allowed?"]
    V --> A["add proposals and votes;<br/>drop votes of DReps<br/>unregistered by this tx"]
```

Governance votes are weighed by stake: a DRep's vote counts as much ADA as is delegated
to it. Adding that up for every stake account at once would make one block slow at the
epoch boundary, so the Haskell node, and vibe-node with it, spreads the work over the
epoch with the **DRep pulser**. At the boundary the pulser takes a frozen copy of the
accounts, the DReps and the open proposals; every following block adds up one fixed-size
chunk of accounts (about 1/(4k) of them, so the sum is done about 4k blocks into the
epoch, well before its end); the block that adds the last chunk runs ratification on
the total, and the next boundary enacts what was ratified. Anyone who needs the total
earlier (a query, a state snapshot) finishes the sum on the spot, so the answer is the
same whenever it is asked. Each account's stake is its reward balance plus the ADA it controls plus
the deposits of proposals it filed; a delegation to a DRep that is not registered counts
for nothing, and "always abstain" and "always no confidence" are totalled like DReps.
When the account maps live on disk, each chunk is one ordered read from the frozen copy.
Partial and final totals are checked byte for byte against the Haskell node's.

```mermaid
flowchart LR
    B0["epoch boundary:<br/>freeze accounts, DReps,<br/>proposals"] --> P1["block: add up<br/>chunk 1"]
    P1 --> P2["block: chunk 2"]
    P2 --> Pn["block: last chunk,<br/>ratify"]
    Pn --> B1["next boundary:<br/>enact the result"]
```

## How the Ledger Runs Smart Contracts

Scripts are checked in two phases. Phase 1 is everything above: signatures, balance,
fees, native scripts, and that every Plutus script the transaction needs is present with
a redeemer. Only a transaction that passes phase 1 gets phase 2, which runs its Plutus
scripts. This is the job of a rule called **UTXOS**, ported from the Haskell node
(Conway's `Rules/Utxos.hs`, Babbage's and Alonzo's beneath it):

```mermaid
flowchart TB
    T["transaction<br/>(passed phase 1)"] --> C["collect: for each script the transaction needs,<br/>its redeemer, cost model and the context the script sees"]
    C -->|a script cannot be prepared| CE["rejected: CollectErrors"]
    C --> F{"the transaction's own<br/>is-valid flag"}
    F -->|true| R1["run the scripts"]
    F -->|false| R2["run the scripts"]
    R1 -->|all pass| OK1["accepted: inputs spent,<br/>outputs created, fee paid"]
    R1 -->|one fails| X1["rejected: the flag said true<br/>(ValidationTagMismatch)"]
    R2 -->|one fails| OK2["accepted: only the collateral is spent<br/>(and its return output created)"]
    R2 -->|all pass| X2["rejected: the flag said false<br/>(ValidationTagMismatch)"]
```

Every transaction declares up front whether its scripts will pass. A transaction that
says "they fail", and whose scripts do fail, still goes on the chain, but all it does is
hand over its collateral: that is how the block producer gets paid for running scripts
that failed. A transaction whose flag is wrong either way is rejected.

The collect step can fail before any script runs. Examples: no cost model for the
script's language, or a transaction feature the script's language cannot see. A Plutus
V1 or V2 script cannot see an inline datum (V1), a vote, a proposal, a treasury donation
or a Conway-only certificate. Since protocol version 11 a V3 script also rejects an input
that is both spent and referenced. Each case gets its own error, and vibe-node gives the
same error as the Haskell node, in the same order, with the same bytes. The script context is built
lazily, as in the Haskell node: when a block's transactions are replayed without
validation, no context is built at all.

The evidence: 42 Plutus transactions, each judged at protocol versions 10 and 11 by the
pinned Haskell 11.2.4 ledger. 34 of them agree byte for byte with vibe-node, both the
accepted state and the rejection. In the other 8 a script fails although the transaction
said it would pass. There the verdict, the failing script and the full script context
are Haskell's too; only the human-readable text of the error is still being ported. The
Haskell ledger's own unit tests for this rule (its "Imp" `UtxosSpec` for Conway and
Babbage) are transcribed as well, and every case passes. The phase-2 cases run the
script rule alone. The collateral and input-overlap cases run the whole UTXO rule. The
guardrail-script cases run whole transactions through the ledger's transaction rule.

## The Ledger State

Everything the rules need to judge the next block lives in one structure, the
**ledger state** (Haskell calls it `NewEpochState`). It holds:

- the **UTxO**: every unspent output, keyed by the transaction and index that created
  it. Each output is stored in the compact binary form the Haskell node uses (MemPack),
  so its address, value, datum and reference script survive exactly;
- the **deposits, fees and donations** collected so far, and the treasury and reserves;
- the **certificate state**: registered stake accounts with their rewards and
  delegations, stake pools, DReps and the constitutional committee's hot keys;
- the **instant stake**: how much ADA each staking credential controls right now,
  updated as outputs are created and spent;
- three **stake snapshots** (mark, set, go) that decide who may produce blocks and who
  earns rewards in the coming epochs, plus the per-pool distribution consensus reads;
- the **governance state** and the **reward update** being computed for the epoch.

The UTxO is by far the biggest part (millions of entries), so, as in the Haskell node,
it is not kept inside the in-memory ledger state. The state's UTxO field stays empty and
the outputs live in a separate **UTxO table** that the rules read only the entries they
need from. When the state is written out, the table is streamed back into the UTxO field,
so a ledger snapshot on disk is byte for byte what the Haskell node writes.

The other large parts are the stake accounts, the instant stake, the DReps and the
lists of who delegates to each pool and each DRep. They live on disk in a small SQLite
database, not in RAM. The node keeps the last 2,160 versions of the state so it can roll
back a fork. For those versions it holds only the changes in memory, and it writes them
to the database once they can no longer be rolled back. At mainnet scale this keeps
about 1 GiB out of RAM, and the epoch-boundary stake calculation takes under a second
longer. The ledger state itself keeps exactly the Haskell node's shape and bytes. Only
where its big maps are stored differs.

## Rewards: how one epoch's pot is split

Every epoch, part of the reserves plus the fees becomes the **reward pot**; the treasury
takes its cut, and the rest is shared among the stake pools that made blocks, using the
**go** snapshot (the stake as it stood two epochs earlier). The reward formulas are the
Haskell ledger's `Cardano.Ledger.Shelley.Rewards`, ported in M7.4.14
(`ledger/eras/shelley/rewards.py`):

```mermaid
flowchart LR
    R["Reward pot R<br/>(after the treasury cut)"] --> M["maxPool': the most this pool can earn<br/>(stake share capped at 1/nOpt, pledge bonus a0)<br/>0 if the owners do not cover the pledge"]
    M --> A["x apparent performance<br/>(blocks made / expected)"]
    A --> P["Pool pot = floor(...)"]
    P --> L["Leader: cost + floor((pot - cost) x (margin + owners' share))"]
    P --> D["Each delegator: floor((pot - cost) x (1 - margin) x its share)"]
```

All of it is exact arithmetic: whole lovelace and fractions, never floating point, with
every rounding down exactly where Haskell rounds. The formulas work on one pool, or one
delegator of one pool, at a time, so the reward calculation can walk the go snapshot's
delegators from the database without holding them all in memory (about 2.6 µs per
delegator on the local machine: a few seconds of CPU for a mainnet-sized epoch, spread
over the epoch). A pool that made no blocks earns nothing, but its stake still feeds
the **pool-ranking likelihood** wallets use; those few numbers are floating point in
Haskell (single precision, stored in the ledger state), and vibe reproduces them bit for
bit.

Two checks against the Haskell node: the exact numbers of the Shelley test suite's
PoolLifetime example (Alice's leader reward of 11,654,787,878 lovelace and Bob's member
reward of 1,038,545,454), and, for six pools on two devnets, the per-pool reward
information and all 600 likelihood weights the 11.2.4 ledger oracle computed, byte for
byte. Paying a finished reward update out at the epoch boundary is ported (M7.4.23a,
below), and so is running the calculation across the epoch (M7.4.15b, next).

### The rewards timeline: the reward pulser

Computing every delegator's reward in one go would make one block pay for a few seconds
of work on mainnet. The Haskell node spreads it over the epoch instead, with a
**reward pulser** (`Cardano.Ledger.Shelley.LedgerState.PulsingReward` and the RUPD rule,
ported in M7.4.15b: `ledger/eras/shelley/pulsing_reward.py` and
`ledger/eras/shelley/rules/rupd.py`). The ledger state carries the calculation in its
`nesRu` field, and every tick moves it along:

```mermaid
timeline
    title One epoch of the reward calculation (devnet numbers in brackets)
    section Too early
        First 4k/f slots : nesRu is empty : the randomness is not settled yet [slots 1000-1400]
    section Just right
        First tick past 4k/f : startStep fixes the pots, every pool's reward and likelihood, the leader rewards [1417]
        Every later tick : pulseStep rewards the next ceil(delegators / 4k) delegators [1419, 1432, 1451]
        First tick after the last delegator : pulseStep completes the update [1462]
    section Too late
        Past 8k/f, if still pulsing : completeStep rewards everyone left at once [from 1800]
    section Epoch boundary
        First slot of the next epoch : NEWEPOCH completes a still-pulsing update, then pays it out [1500, 1519]
```

- **Too early.** For the first `4k/f` slots of an epoch nothing happens: the reward
  update depends on the epoch's randomness, and until then it is not stable.
- **Start** (`startStep`). On the first tick past that point the node fixes everything
  that does not depend on individual delegators: how much leaves the reserves (scaled by
  how many blocks the pools made against how many were expected), the treasury's cut,
  each pool's reward information and ranking likelihood, and each pool's leader reward.
  It also sets the **pulse size**: the number of delegators to reward per tick, chosen so
  that the whole go snapshot is done within `4k` ticks.
- **Pulse** (`pulseStep`). Each later tick takes the next pulse's worth of delegators
  from the go snapshot, in order, and adds their member rewards to the running answer.
  The answer is persistent: a new pulse adds to it without copying what is there.
- **Complete** (`completeStep`, `completeRupd`). When the pulser runs out of delegators,
  when the epoch is `8k/f` slots in, or at the boundary at the latest, the rest is done
  at once and the result becomes a finished **reward update**: the moves of the reserves,
  the treasury and the fee pot, each account's rewards, and the new pool rankings. At
  the boundary NEWEPOCH pays it out (below).

**Memory.** The delegators the pulser still has to reward are the go snapshot itself,
which lives in the node's state store (SQLite). A pulse reads its few rows and nothing
else, so the pulser never holds the whole delegator list. When a saved ledger state
with a running pulser is loaded, the pulser's own copy goes into the store too. Measured
with Python's `tracemalloc` on a synthetic update (`tests/benchmark/test_bench_rupd_pulser.py`):
decoding 400,000 delegators into ordinary Python objects keeps 139 MiB (364 bytes a
delegator, with a 293 MiB peak); decoding them into the store keeps 0.3 MiB (3.1 MiB
peak) at both 100,000 and 400,000 delegators, and one pulse peaks at 0.7 MiB.

**Checked against the Haskell node.** The 11.2.4 ledger oracle applied a real devnet
chain block by block and recorded the reward update after each block: started at 1417,
pulsed at 1419, 1432 and 1451, complete from 1462 and paid out at the boundary
(`tests/conformance/vectors/ledger/rupd/`). vibe's own pulser, carried from block to
block, matches Haskell's update byte for byte after every block, and after the boundary
every account balance, the pots and the pool rankings match too. A finished update
recorded from Haskell's pulser re-encodes byte for byte. The three reward updates of the
Shelley test suite's PoolLifetime example (`rewardUpdateEx4`, `Ex6`, `Ex8`) come out
exactly.

## The First Ledger State: Genesis

A chain starts from its **genesis files**: one each for Shelley, Alonzo and Conway
(plus Byron). They fix the network id, the maximum ADA supply, the starting protocol
parameters, the constitution and committee and, on a test network, the funds, stake
pools, stake keys, DReps and delegations that exist before the first block. The node
reads each file with a decoder that follows the Haskell node's JSON rules field by
field, so it accepts exactly the files Haskell accepts and refuses the others with the
same message. For three files the Haskell test suite has an expected value; vibe
decodes those files to exactly those values.

From those files the node builds the epoch-0 ledger state the way the Haskell ledger
does (`Cardano.Ledger.Shelley.Transition` and its Conway counterpart):

```mermaid
flowchart LR
    G["Shelley + Alonzo + Conway genesis"] --> P["Starting protocol parameters<br/>(Shelley's, upgraded era by era)"]
    P --> S["Empty state at epoch 0<br/>all ADA in the reserves"]
    S --> C["Alonzo extra cost models"]
    C --> F["Initial funds<br/>(UTxO, taken from the reserves)"]
    F --> K["Stake pools, then stake keys<br/>(registered and delegated)"]
    K --> D["DReps, then delegations"]
    D --> R["Stake distribution reset<br/>(the pools can make blocks)"]
```

Injected funds, pools and delegations are allowed only on a test network. On mainnet
each step stops with Haskell's error. The data can sit in the genesis file or in a
separate file named in it. A separate file is read in 64 KiB pieces, so it never has
to fit in memory, and its Blake2b-256 hash must match the one the genesis gives.

Both halves are checked against the Haskell ledger itself. The ledger packages the
11.2.4 node is built with were run on about 1,700 genesis payloads (pool parameters,
relay addresses, BLS keys, credentials, DReps, delegations) and on 39 genesis setups,
and vibe gives the same answer for each: the same value, the same state, or the same
error text ([genesis payload goldens](https://github.com/SteelSwap/vibe-node/tree/main/tests/conformance/vectors/node/genesis)).

The last step matters for a devnet: it gives the genesis pools their stake. Until it
runs, the pools have zero stake and no node elects them to make blocks. It uses the
same stake-snapshot code as the epoch boundary below, and on all 17 genesis setups that
succeed it gives Haskell's pool distribution and mark snapshot exactly.

## The Epoch Boundary

At the first block of a new epoch, the ledger closes the books on the old one. It pays
out the rewards, takes a new stake snapshot, retires the pools whose time is up, carries
out the governance decisions of the epoch that ended, and switches to the new protocol
parameters. Consensus decides who may make blocks from the result. vibe runs the same
rules as the Haskell ledger, in the same order. Each rule is a port of the Haskell rule,
with the same name.

The boundary starts in **TICK**, which runs before every block. Once the slot is within two
stability windows of the end of the epoch, TICK fixes ("solidifies") the parameters
the next epoch will use. Then it runs **NEWEPOCH** with the epoch of the block's slot.
NEWEPOCH does the boundary work only when that epoch is the one right after the last
epoch it saw. At every other tick it does one small step of the DRep pulser (the DRep
stake count that is spread over the epoch) and renews its prediction of the next
parameters. After NEWEPOCH, TICK adopts the genesis delegations whose slot has come
(the latest one per genesis key), and last it runs **RUPD**, the reward-update step.
RUPD waits until the randomness stabilisation window (4k/f slots) of the epoch has
passed, then spreads the reward calculation over the remaining blocks of the epoch.

"Two stability windows before the end of the epoch" is the *point of no return*:
the first slot of the next epoch less 2 × 3k/f slots, never below slot 0. The epoch
of a slot, and the first slot of an epoch, always come from the hard fork
combinator's era history (`EpochInfo`), never from dividing by one epoch length: on
preprod and mainnet the Byron epochs are a different size from the Shelley ones. On
a devnet with short epochs two stability windows can reach back before the start of
the epoch, so there every slot is past the point of no return. A tick further ahead
than the era history knows fails, in vibe as in Haskell, with a "past the horizon"
error.

```mermaid
flowchart TD
    T["TICK, before each block<br/>solidify next epoch's parameters<br/>once past the point of no return"] --> N{"NEWEPOCH<br/>is epoch e the last epoch + 1?"}
    N -- "no: same epoch, or a jump" --> NB["One pulse of the DRep pulser,<br/>then predictFuturePParams (lazy)"]
    N -- "yes" --> RU["Apply the reward update<br/>treasury, reserves, fees, registered balances;<br/>rewards of deregistered accounts to the treasury"]
    RU --> E1
    subgraph EPOCH["EPOCH, in Haskell order"]
        E1["1. SNAP: new mark from the instant stake;<br/>mark becomes set, set becomes go"] --> E2["2. POOLREAP: promote new pool parameters;<br/>retire the pools of epoch e, refund deposits"]
        E2 --> E3["3. Finish the DRep pulser started a boundary ago:<br/>RATIFY's result says what is enacted"]
        E3 --> E4["4. Pay enacted treasury withdrawals<br/>to registered accounts"]
        E4 --> E5["5. Remove enacted, expired<br/>and superseded proposals"]
        E5 --> E6["6. New committee and constitution;<br/>rotate the parameters: prev = cur, cur = next"]
        E6 --> E7["7. Refund the removed proposals' deposits<br/>(to the treasury if the account is gone)"]
        E7 --> E8["8. Dormant-epoch counter;<br/>hot keys kept for committee members only"]
        E8 --> E9["9. Donations and unclaimed deposits<br/>to the treasury"]
        E9 --> E10["10. Recompute the deposit pot;<br/>clear the donations"]
        E10 --> E11["11. HARDFORK if the protocol version changed:<br/>v10 rebuilds DRep delegations, v11 counts VRF keys"]
        E11 --> E12["12. Start a fresh DRep pulser,<br/>then predictFuturePParams (lazy)"]
    end
    E12 --> PD["nesPd = the previous mark's pool distribution<br/>(what consensus reads this epoch)"]
    PD --> AG["Adopt the genesis delegations that are due"]
    NB --> AG
    AG --> RP{"RUPD: past the first 4k/f slots of the epoch?"}
    RP -- "no" --> RN["No reward update yet"]
    RP -- "yes" --> RW["Start, step or complete the reward calculation<br/>(the reward pulser)"]
```

- **The reward update** (`updateRewards`, `applyRUpdFiltered`) is the one the reward
  calculation finished during the epoch. The treasury and reserves move by their
  deltas, the fee pot by its delta, and each registered account's rewards are added
  to its balance. Rewards of an account that was deregistered in the meantime go to the
  treasury. The update is either absent, finished, or still being computed
  ("pulsing"); a pulsing one is completed first (`completeRupd`), then paid out.
- **SNAP** (`snapTransition`) builds the new *mark* snapshot from every registered,
  delegating credential's stake: its ADA in outputs plus its reward balance. For each pool
  it records the pool's stake and its share of the total, as an exact fraction. The old
  mark becomes *set* and the old set becomes *go*. Rewards are paid from go.
- **POOLREAP** (`poolReapTransition`) runs after SNAP. That order matters. A pool that
  re-registered with new parameters gets them now, so the snapshot just taken still has
  the old ones. A pool whose retirement epoch has come is removed. Its deposit goes back
  to its reward account if that account is still registered, and to the treasury if not.
  Delegations to it are cleared. The snapshot just taken still holds the pool, so it
  keeps its place in the leader schedule for two more epochs. Haskell's tests check the
  same lag.
- **Governance.** The DRep pulser started at the previous boundary is finished, and
  its RATIFY result lists what is enacted and what expired. Enacted treasury
  withdrawals are paid, but only to registered accounts; the rest stays in the
  treasury. Enacted, expired and superseded proposals leave the proposal tree, and
  their deposits go back to the return account, or to the treasury if that account is
  gone. The committee and constitution come from the enacted state. If no proposal can
  still be voted on, the **dormant-epoch** counter goes up (those epochs are later
  added to the DReps' expiry, so DReps do not expire while there is nothing to vote on). Hot-key authorizations are kept only for committee
  members, expired members included; with no committee, all are dropped.
- **Parameters rotate.** The new current parameters are the solidified update if there
  is one, else the old current ones; the old current ones become the previous ones; the
  prediction is reset. The donations of the epoch move to the treasury, and the
  deposit pot is recomputed from what is owed (stake, pool, DRep and proposal
  deposits).
- **HARDFORK** runs when the rotation changed the protocol version, and only then.
  Entering version 10 (the end of the bootstrap phase) rebuilds every DRep's list of
  delegators from the accounts: an account delegating to a DRep that is not registered
  loses that delegation, and stale entries left by the bootstrap-phase delegation rule
  are dropped. Entering version 11 records each pool's VRF key in the table that, from
  then on, stops two pools from sharing one. Haskell 11.2.4 adds these counts on top
  of whatever the table already holds and counts a pool's pending re-registration key
  even when it is the same key, and vibe does exactly the same, rather than a
  "corrected" count that would make a block or transaction verdict differ later. A
  minor-version bump within 10 or 11 runs the step again. Any other version (the move
  to the next era, Dijkstra, included) changes nothing here; crossing into Dijkstra
  stops vibe loudly in the hard fork combinator instead.
- **A fresh DRep pulser** starts over the new state, to be pulsed one slice of accounts
  per block during the epoch and finished at the next boundary.
- **`nesPd`**, the pool distribution consensus uses for the leader check, is the pool
  distribution of the *previous* mark. Stake therefore counts for leader election two
  epochs after the snapshot. A pool appears in it only if someone delegates to it, even
  with zero stake. A pool with no delegators is left out, as in Haskell.

**Why `nesPd` lags one epoch.** NEWEPOCH reads `nesPd` from the state *before* EPOCH:
it is the mark SNAP built one boundary earlier, which this boundary's SNAP turns into the
set snapshot. The specification computes the pool distribution of the new set; Haskell
keeps the one it already computed for the mark (ADR-7), and its source records that
the two are equal. vibe takes the same value from the same place.

**The second lag (ledger issue 5014).** The fresh DRep pulser counts stake-pool votes
with the *new* mark's pool distribution, which SNAP took before POOLREAP refunded the
retired pools' deposits. Its DRep side reads the accounts after the refunds. So for one
epoch an account that just got a pool deposit back has it in its DRep voting stake but
not in its pool's voting stake. Haskell's own test suite reproduces this (the Conway `SnapSpec` cases
named "Reproduces #5014"), and vibe's transcription of that test gives the same
difference: exactly one pool deposit.

**The parameter prediction stays lazy.** Through the epoch the ledger holds a guess of
the next epoch's parameters (`predictFuturePParams`). The guess depends on RATIFY's
result, and that exists only once the DRep pulser is finished. Haskell stores the guess
as an unevaluated value: nothing computes it until TICK solidifies it, two stability
windows before the end of the epoch, or until the state is written to disk. Working it
out at once would finish the pulser (a walk over every account, then RATIFY) at every
block, millions of accounts per block on mainnet. vibe's `PotentialPParamsUpdate` is a
computed-once value in the same way, so the guess is worked out at the same moment as
in Haskell, and only once.

These rules are checked against the 11.2.4 Haskell ledger on nine boundaries: five real
devnet boundaries, three of them in a row on one chain, and four edited ones
(retirements, promotions and refunds, pools with no stake or no delegators, and a
64-bit wrap-around). Vibe's snapshots, pool distribution and pool state
match Haskell's value for value and byte for byte, with no tolerance
([epoch-boundary vectors](https://github.com/SteelSwap/vibe-node/tree/main/tests/conformance/vectors/ledger/epoch-boundary)).
The whole EPOCH rule reproduces Haskell's post-boundary state on the same nine
boundaries, in memory and on the state store: with the governance state decoded, the
whole post-boundary ledger state is Haskell's, byte for byte. Four more edited boundaries change the protocol
version (9 to 10 and 10 to 10.1 over inconsistent DRep delegations, 10 to 11 and 11 to
11.1 over existing VRF counts); there vibe's whole delegation and pool state equals
Haskell's byte for byte, the double counting included
([hard-fork vectors](https://github.com/SteelSwap/vibe-node/tree/main/tests/conformance/vectors/ledger/epoch-boundary-hardfork)).
Haskell's own epoch-boundary and hard-fork tests are transcribed too.

TICK as a whole is checked on all of those boundaries and on nine more ticks the
11.2.4 ledger made at chosen slots: inside an epoch, at the last slot before the
reward window, across a boundary deep into the next epoch, and on edited states where
a pending parameter update is solidified (to new parameters, or to none) and where
four future genesis delegations, two for one key, come due at three different slots
([tick vectors](https://github.com/SteelSwap/vibe-node/tree/main/tests/conformance/vectors/ledger/tick)).
A tick two epochs ahead of the devnet state at slot 1349 fails in Haskell's ledger
with "past the horizon", and in vibe's too.

**Forecasting the ledger view (TICKF).** To check the headers of blocks that are
ahead of its ledger, consensus needs the pool distribution and the protocol
parameters at a later slot. TICKF is a reduced tick for that: it solidifies the
parameters at the point of no return, and at the next epoch's boundary it only
installs the mark's pool distribution as `nesPd` and rotates the parameters. It skips
SNAP, POOLREAP, governance, HARDFORK, the reward update and the genesis delegations,
because the ledger view reads none of their results. A block that relied on a wrong
forecast would still fail in TICK when it is applied. vibe's forecast of the devnet
ledger view at every slot of the recorded range, before and after the boundary,
equals the Haskell node's `ledgerViewForecastAt`.

### Ratification: which proposals pass

When the DRep pulser finishes, it runs **RATIFY** over every live proposal, in a fixed
order: no-confidence motions first, then committee updates, new constitutions, hard
forks, parameter changes, treasury withdrawals and info actions last; proposals of the
same kind keep the order they were submitted in. RATIFY walks that list once, carrying
an *enact state* (the committee, constitution, parameters, treasury and the last
enacted proposal of each kind). Each proposal is checked against the enact state as it
stands at that point, so a parameter change enacted earlier in the list changes the
thresholds the later ones are measured against.

```mermaid
flowchart TD
    S["Next proposal in priority order"] --> P{"Does it build on the last<br/>enacted proposal of its kind?"}
    P -- no --> X
    P -- yes --> T{"New committee terms within<br/>committeeMaxTermLength?"}
    T -- no --> X
    T -- yes --> D{"Has a delaying action<br/>already been enacted?"}
    D -- yes --> X
    D -- no --> W{"Withdrawals fit<br/>in the treasury?"}
    W -- no --> X
    W -- yes --> V{"Committee, DReps and pools<br/>each meet their threshold?"}
    V -- no --> X
    V -- yes --> E["ENACT: apply it to the enact state<br/>(parameters, version, committee,<br/>constitution, withdrawals)"]
    E --> DL["Delaying action? (no-confidence, committee,<br/>constitution, hard fork): stop enacting this epoch"]
    DL --> S
    X{"Expired?<br/>gasExpiresAfter < current epoch"} -- yes --> EX["Record as expired"] --> S
    X -- no --> K["Keep for a later epoch"] --> S
```

- **The three voting bodies.** The committee counts members, not stake: a yes vote
  over the members that did not abstain, where a member with no hot key, a resigned
  member or one past its term counts as abstaining, and several members can share one
  hot key. The committee can approve only while enough members are active
  (`committeeMinSize`), except during the bootstrap phase (protocol version 9). DReps
  and pools count stake. A DRep whose activity has lapsed does not count;
  `AlwaysAbstain` stake abstains and `AlwaysNoConfidence` stake votes yes on a
  no-confidence motion and no on everything else. A pool that did not vote counts as
  no on a hard fork; otherwise it abstains during the bootstrap phase and, after it,
  follows the DRep its reward account delegates to (`AlwaysAbstain`: abstain,
  `AlwaysNoConfidence`: yes on a no-confidence motion), else no.
- **Who votes on what.** Each kind of proposal has its own threshold per body; some
  bodies cannot vote on some kinds (the committee on a committee change, the pools on
  a constitution), and a threshold of zero passes without any vote. A parameter change
  needs the highest threshold among the parameter groups it touches, and the pools
  only vote on it when it touches a security-relevant parameter. During the bootstrap
  phase every DRep threshold is zero.
- **Delaying actions.** Once a no-confidence motion, committee update, constitution or
  hard fork is enacted, nothing else is enacted at that boundary; the rest waits for
  the next one, and expires if its time runs out while it waits.
- **ENACT.** A parameter change updates the parameters, a hard fork the protocol
  version, a committee update adds and removes members and sets the new threshold, a
  no-confidence motion removes the committee, a constitution replaces it, and a
  treasury withdrawal takes its total from the treasury and adds it to the withdrawals
  EPOCH pays out. Each records itself as the last enacted proposal of its kind.
- **Exact arithmetic.** Ratios are exact fractions (`0` when nothing counts), and the
  DRep and pool sums wrap at 2^64 as Haskell's do.

vibe's RATIFY and ENACT (M7.4.17) are checked against the 11.2.4 Haskell ledger on
thirteen edited devnet states covering every kind of proposal, committees with
expired, resigned, key-less and key-sharing members, the bootstrap phase, zero
thresholds and the 2^64 wrap. In each, Haskell's ratification result, as it writes it
into the ledger state after a tick, is reproduced byte for byte
([ratify vectors](https://github.com/SteelSwap/vibe-node/tree/main/tests/conformance/vectors/ledger/ratify)).
Haskell's ratification property specs (committee, DRep and pool ratios) and all of its
RATIFY and ENACT scenario specs (46 and 16 cases) are transcribed too; the ones that
depend on epoch timing, such as how long a newly elected committee member's vote counts,
run through vibe's GOV and its epoch boundary.

**RATIFY inside the pulser (M7.4.16b).** Every DRep pulser carries vibe's RATIFY, so
whenever the pulser finishes (after its last chunk, at the next boundary, or early for
a query or a state snapshot) it ratifies over its own totals. A ledger state written
while the pulser is still running is written in its finished form, as Haskell writes
it. For every frozen Haskell state that holds a fresh pulser, sixteen earlier ones and
five new ones, vibe pulses its own pulser one chunk at a time and, after every chunk,
writes the ratification result, the governance state and the whole ledger state byte
for byte as Haskell did, both in memory and with the accounts on disk. Three of the new
states put each kind of stake exactly on a voting threshold: a delegator's UTxO stake,
its reward balance and the deposits of proposals paid back to it count for its DRep
and its pool, so a lovelace less fails and the exact amount passes, in Haskell and in
vibe ([pulser RATIFY vectors](https://github.com/SteelSwap/vibe-node/tree/main/tests/conformance/vectors/ledger/drep-pulser-ratify)).
The other two check that a pool which does not vote takes its default from its reward
account's delegation, and that the proposals are ratified in priority order (a
no-confidence motion before a withdrawal), not in the order they were submitted.
Haskell's own scenario tests for this ("Active voting stake") are transcribed and run
through vibe's epoch boundary.

**What is not done yet.** TICK, TICKF, NEWEPOCH, EPOCH, HARDFORK, RATIFY, ENACT and the
reward payout are a library (M7.4.23a, M7.4.23b, M7.4.24 and M7.4.17): nothing on the
node's live accept/reject path calls them yet; nor do the reward pulser (M7.4.15b)
or the DRep pulser's RATIFY (M7.4.16b). Still to come is the forecast out of Byron and
the TPraos eras (M7.3.18).

## How a Block Reaches the Ledger Rules

The ledger rules never fetch a block themselves. Consensus hands them one, in three steps,
through the hard fork combinator (the layer that knows which era a block belongs to):

```mermaid
flowchart LR
    B["a block"] --> K["1. which UTxO entries<br/>does it read?"]
    K --> T["2. tick the ledger<br/>to the block's slot<br/>(TICK: epoch boundary work)"]
    T --> M{"block's era =<br/>ledger's era?"}
    M -->|no| W["WrongEra"]
    M -->|yes| A["3. the era's rules<br/>(BBODY: body hash and size,<br/>then LEDGERS: every transaction)"]
    A -->|rejected| R["the era's error<br/>(BlockTransitionError)"]
    A -->|accepted| N["new ledger state:<br/>tip, counters, the UTxO entries after"]
```

1. **The keys.** The node does not keep the whole UTxO inside the ledger state; it keeps
   it in tables next to it. Before a block is applied, the node asks which entries it
   reads: every input of every transaction (spent, collateral and reference inputs),
   except outputs that a transaction of the same block creates (Haskell drops every
   input whose transaction is in the block, earlier or later). Only those entries are
   handed to the rules.
2. **The tick.** Time passes before the block: the ledger is moved to the block's slot.
   If that crosses an epoch boundary, the epoch work (rewards, snapshots, governance)
   happens here, before any transaction of the new block is looked at.
3. **The rules.** The block is checked by its own era's rules, and only if the block and
   the ledger are of the same era. A block the rules reject leaves an error naming the
   failures in the order Haskell lists them; an accepted one gives the next ledger state,
   with the block as its tip and the UTxO entries after the block.

The node also *re-applies* blocks it has validated before (when it restarts and replays
its database, or switches back to a fork it knew). Re-applying runs the same rules with
every check switched off, as the Haskell node does: a block valid once on a state is
valid again on the same state.

Only the header checks (signatures, the leader proof) are left after this; the node
runs them after the ledger rules, so a block that fails both is reported as a ledger
failure, again as in Haskell. Today only Conway's rules are wired in this way (as a
library: the live node does not call it until the chain-selection cutover). See
[the ledger subsystem record](../development/subsystems/ledger.md#the-shelley-ledger-glue-how-chainsel-and-ledgerdb-call-the-ledger-m7425)
for the code path.

## Rules Belong to an Era

The rules above are Conway's; every earlier era had its own. A block is always judged by
the rules of its own era, and only against a ledger state of that same era: a block from
another era is rejected as **WrongEra**, naming both eras, exactly as the Haskell node
reports it. Transactions get one more chance. When a transaction tagged with another era
arrives, the Haskell node 11.2.4 first tries to read its bytes as a transaction of the
ledger's current era (a Babbage-tagged transaction on a Conway chain is read as a Conway
one), and applies it with that era's rules if it reads cleanly. Only a transaction that
cannot be read that way, such as a Shelley-era transaction while the chain is still in
Byron, is **WrongEra**. See
[wrong-era blocks, headers and transactions](consensus.md#blocks-headers-and-transactions-from-the-wrong-era)
for how the hard fork combinator decides it.

## How It Connects

- The ledger validates transactions arriving from the [**mempool**](mempool.md) and blocks arriving from [**consensus**](consensus.md).
- When transactions include smart contracts, the ledger calls out to [**Plutus**](plutus.md) for script evaluation.
- Validated state changes are persisted by [**storage**](storage.md) as ledger snapshots.
- All transaction data is encoded and decoded by [**serialization**](serialization.md).
