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
- **Is the fee sufficient?** The fee must meet the minimum required by the current protocol parameters: a fixed part, a price per byte of the transaction, the price of the script execution budgets it declares, and, since Conway, a fee for the reference scripts it uses. That last fee gets dearer by tiers: every 25,600 bytes of reference script the price per byte goes up by a factor of 1.2, and the total is rounded down only once, at the end. The size that counts is the size of the bytes the transaction arrived with (without its is-valid flag), never a re-encoding. Every output must also hold a minimum amount of ADA: 160 bytes of overhead plus the output's own size, times the per-byte price. vibe-node's fee, size and minimum-ADA arithmetic is checked against the numbers the Haskell node reported for 500 test transactions.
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

None of these rules is on the node's live path yet. The transaction rule that wraps them
(LEDGER, M7.4.21) and the live certificate path (M7.4.26) come next.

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
Babbage) are transcribed as well. Every phase-2 case passes. The cases that depend on
other rules (UTXO's collateral and overlap checks, the governance set-up) are tracked
against the modules that port those rules.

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
byte. Running the calculation across the epoch and paying the rewards out are the next
modules (M7.4.15 and M7.4.23).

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

At the first block of a new epoch, the ledger takes a new stake snapshot, retires the
pools whose time is up, and carries out governance. Consensus decides who may make blocks
from the result. vibe runs the same rules as the Haskell ledger, in the same order. Each
rule is a port of the Haskell rule, with the same name:

```mermaid
flowchart TD
    T["First block of epoch e"] --> N["NEWEPOCH"]
    N --> RU["Apply the reward update<br/>(rewards of epoch e-2)"]
    RU --> E["EPOCH"]
    E --> S["SNAP<br/>new mark from the instant stake;<br/>mark becomes set, set becomes go"]
    S --> P["POOLREAP<br/>promote re-registered pool parameters;<br/>retire the pools of epoch e"]
    P --> G["RATIFY / ENACT results<br/>(governance)"]
    G --> PD["nesPd = the old mark's pool distribution<br/>(what consensus reads this epoch)"]
```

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
- **`nesPd`**, the pool distribution consensus uses for the leader check, is the pool
  distribution of the *previous* mark. Stake therefore counts for leader election two
  epochs after the snapshot. A pool appears in it only if someone delegates to it, even
  with zero stake. A pool with no delegators is left out, as in Haskell.

These rules are checked against the 11.2.4 Haskell ledger on five real devnet
boundaries, three of them in a row on one chain. Vibe's snapshots, pool distribution and
pool state match Haskell's value for value and byte for byte, with no tolerance
([epoch-boundary vectors](https://github.com/SteelSwap/vibe-node/tree/main/tests/conformance/vectors/ledger/epoch-boundary)).
The reward update, governance and the rest of NEWEPOCH are separate modules (M7.4.14 to
M7.4.23).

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
