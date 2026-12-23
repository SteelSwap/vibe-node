# Storage

The Cardano blockchain is about 120 GB of data and growing. Every block ever produced, every transaction ever confirmed — it all lives on disk. The storage layer is how the node remembers everything and how it gets back on its feet after a crash.

## Three Stores

The node organizes its data into three distinct stores, each with a different job:

**The Immutable Store** holds the permanent history — blocks that are deep enough in the chain that they'll never be rolled back. Once a block is buried under 2160 or more subsequent blocks (the security parameter *k*), it moves into the immutable store. This is an append-only structure on disk: data goes in and never changes. The entire history of Cardano, from genesis to about 20 minutes ago, lives here.

The immutable store uses the Haskell node's file layout too, byte for byte: `immutable/00000.chunk`, `00000.primary`, `00000.secondary` and so on. Each *chunk* file holds the blocks of 10·*k* slots, one after the other, exactly as they came over the wire; the *primary index* says where in the secondary index each slot's entry is, and the *secondary index* gives each block's offset, header position, hash, slot and checksum. The node reads the indexes from disk and keeps only the current chunk's and a few recent chunks' in memory, so its memory does not grow with the length of the chain. Because the format is the Haskell node's, a database the Haskell node wrote, or a [Mithril](https://mithril.network/) snapshot download, is the node's own database: `--database-path` points at it, and the node opens it where it is, with no copying or converting. The Haskell `db-analyser` tool reads the node's database the same way.

**The Volatile Store** holds the recent tip of the chain — the last *k* blocks that could still theoretically be rolled back in case of a fork. This is the "live" part of the chain where things are still settling. The volatile store needs to handle forks: it may temporarily track multiple competing chain branches until one wins out. When blocks age past the security window, they graduate to the immutable store.

The volatile store uses the Haskell node's file layout: `volatile/blocks-0.dat`, `blocks-1.dat` and so on, up to 1000 blocks per file, written one after the other. Only a small index (hash, slot, block number, predecessor, where the header sits) is kept in memory; the block bytes stay on disk. The node writes every new block to its file *before* it decides whether the block extends the chain, exactly as the Haskell ChainDB does. So once the node has accepted a block, the block survives the node process being killed (`kill -9`), and on the next start the node rebuilds its recent chain from these files. Like the Haskell node, it does not force each block to the disk (no `fsync`), so a power cut can lose the most recent writes; the node fetches those blocks again from its peers. Old files are deleted whole, once every block in them is older than the immutable tip.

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

The full check is switched on now. The VolatileDB the node runs is the Haskell-format store: on every start it reads all of its files, and it cuts a file off at a block that was only half written when the power went or that it cannot decode. The extra per-block integrity check the Haskell node adds after an unclean stop (its `ValidateAll` policy) needs the header signature checks, which are not ported yet, so for now the node logs the policy and opens the VolatileDB without it.

The ImmutableDB check is the Haskell node's: after an orderly stop the node checks only the newest chunk; after an unclean one it checks every chunk, against the checksums in the secondary indexes, and cuts the database off at the first block that does not match, together with every chunk after it. One gap remains: the node cannot read Byron blocks yet, so it cannot check the Byron chunks at the start of a mainnet database (preview has no Byron blocks). When the full check reaches one, it stops before changing anything, logs an error and checks only the newest chunk instead, which on any live network is a Conway chunk.

## Upgrading a Database From an Older vibe-node

Before M7.2.7 the node kept its blocks in a store of its own design and, on its first start, copied a Mithril download into it. Such a database cannot be opened by the current node: its immutable store is not in the Haskell format. The node does not convert it, and it refuses to start on it (an `immutable/chunks/` directory) rather than ignore the old store and sync from genesis next to it. Instead the database is made again from the Mithril download, which already is a database in the right format: the preview deployment does this once with a migration script that copies the download (as a copy-on-write clone where the file system allows it) into a new, empty directory and never deletes the old one ([Preview deployment](../reference/preview-deployment.md#database)). The node then starts at the download's tip and fetches the newer blocks again from its peers.

The nonce cache, `praos_state.cache.json`, holds the nonce state after the last block the node applied. On start the node checks it against the chain it restored: the cache records the predecessor of the last block it applied, and that must be the restored tip's predecessor. When it is not, and the database is a Mithril-restored one (its `ledger/` directory holds a ledger snapshot, a directory named after its slot), the node renames the file to `praos_state.cache.json.stale`, logs a warning, and rebuilds the nonce from the immutable store. Without one there is nothing to rebuild from, so the node keeps the cache and logs an error.

The same check covers a kill between a block's write and the cache write, the one moment the cache can fall behind the blocks on disk: the cache then matches an earlier block of the restored chain, and the node applies the newer blocks to it from the volatile store. The cache itself is written to a temporary file and renamed into place, so a kill never leaves half a file. (The cache and this check go away when the ledger database is ported, because the Haskell node keeps the nonces with its ledger states.)

## How It Connects

- [**Consensus**](consensus.md) writes validated blocks to the volatile store and promotes them to the immutable store.
- [**Ledger**](ledger.md) state is periodically checkpointed as ledger snapshots.
- All data is stored in CBOR format, handled by [**serialization**](serialization.md).
- The [**miniprotocols**](miniprotocols.md) read from storage to serve block data to peers and clients.
