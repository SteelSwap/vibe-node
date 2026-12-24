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
- **Is the fee sufficient?** The fee must meet the minimum required by the current protocol parameters.
- **Are native tokens balanced?** If the transaction involves tokens (NFTs, fungible tokens), those must balance too.
- **Do scripts pass?** If any input is locked by a smart contract, that contract must approve the spend (see [Script Evaluation](plutus.md)).

The ledger also handles staking operations (delegation, pool registration), governance actions (votes, proposals), and protocol parameter updates — each with their own set of rules.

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
runs, the pools have zero stake and no node elects them to make blocks. The last step
uses the stake-snapshot code, which is still being written (M7.4.13). Until that lands,
this step stops with an error that names the module.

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
