# Storage

The Cardano blockchain is about 120 GB of data and growing. Every block ever produced, every transaction ever confirmed — it all lives on disk. The storage layer is how the node remembers everything and how it gets back on its feet after a crash.

## Three Stores

The node organizes its data into three distinct stores, each with a different job:

**The Immutable Store** holds the permanent history — blocks that are deep enough in the chain that they'll never be rolled back. Once a block is buried under 2160 or more subsequent blocks (the security parameter *k*), it moves into the immutable store. This is an append-only structure on disk: data goes in and never changes. The entire history of Cardano, from genesis to about 20 minutes ago, lives here.

**The Volatile Store** holds the recent tip of the chain — the last *k* blocks that could still theoretically be rolled back in case of a fork. This is the "live" part of the chain where things are still settling. The volatile store needs to handle forks: it may temporarily track multiple competing chain branches until one wins out. When blocks age past the security window, they graduate to the immutable store.

**Ledger Snapshots** are periodic checkpoints of the full ledger state — the UTxO set, stake distribution, protocol parameters, and everything else the node needs to validate new blocks. Taking a snapshot is expensive (the UTxO set alone has millions of entries), so the node does it periodically rather than after every block. These snapshots are what make fast restarts possible.

![Storage](../assets/how-it-works/storage.svg)

## Crash Recovery

One of the acceptance criteria for this node is recovering from power loss without human intervention. The node does it the way the Haskell node does, with three small files in the database folder:

- **`protocolMagicId`** holds the network's number (`2` for preview). If the folder belongs to another network, or is not empty and has no such file, the node refuses to start instead of deleting someone else's data.
- **`lock`** is held while the node runs, so two nodes (vibe-node or Haskell) can never write to the same database at once.
- **`clean`** says "the last shutdown was orderly". The node deletes it as soon as the database is open and writes it back only when it stops on purpose (`SIGTERM`, Ctrl-C) or because of an ordinary error. A power cut, a `kill -9` or a sign of disk corruption leaves no `clean` file.

When the node starts and `clean` is missing, it does not trust what is on disk: it checks every immutable chunk and every recent block before using them, cutting off anything damaged at the point where the damage starts. Then it loads the most recent ledger snapshot and replays only the blocks after it. There is no need to resync from the network; recovery takes minutes, not hours.

```mermaid
graph LR
    STOP["Last stop"] --> Q{"clean file<br/>present?"}
    Q -- "yes (orderly stop)" --> FAST["Check only the newest chunk"]
    Q -- "no (power loss, kill -9, corruption)" --> FULL["Check every chunk and block"]
    FAST --> RUN["Run; delete clean"]
    FULL --> RUN
    RUN --> END{"How does it stop?"}
    END -- "SIGTERM, Ctrl-C, ordinary error" --> W["Write clean"]
    END -- "power loss, kill -9, disk corruption" --> N["No clean"]
```

The full check is switched on now; the new ImmutableDB and VolatileDB implementations, which are being ported from Haskell, are what carry it out.

## How It Connects

- [**Consensus**](consensus.md) writes validated blocks to the volatile store and promotes them to the immutable store.
- [**Ledger**](ledger.md) state is periodically checkpointed as ledger snapshots.
- All data is stored in CBOR format, handled by [**serialization**](serialization.md).
- The [**miniprotocols**](miniprotocols.md) read from storage to serve block data to peers and clients.
