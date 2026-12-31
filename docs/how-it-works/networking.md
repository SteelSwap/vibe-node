# Networking

If you've ever noticed that your wallet takes a moment to sync when you open it, that's the networking layer at work — your wallet's node is catching up with the rest of the world.

## What It Does

A Cardano node doesn't exist in isolation. It maintains connections to dozens of other nodes spread across the globe, forming a peer-to-peer network. When a new block is forged in Tokyo, the networking layer is what carries it to nodes in New York, London, and everywhere else within seconds.

Each connection uses TCP — the same reliable transport protocol that powers web browsing. But Cardano adds a twist: **multiplexing**. A single TCP connection between two nodes carries multiple independent conversations simultaneously. One conversation might be syncing block headers while another is sharing a new transaction. This is efficient — fewer connections means less overhead, and the conversations don't interfere with each other.

To keep one conversation from hogging the line, every message is cut into pieces of at most 12,288 bytes, and the conversations take turns sending one piece each. A 2 MB block going out never delays a keep-alive ping. A peer that writes to a conversation that does not exist has its connection closed, as a Haskell node would close it. Each incoming conversation can also have a size budget, and a peer that sends more than the budget is disconnected too. vibe-node uses the Haskell node's budgets for every node-to-node conversation (module M7.7.4, and for block downloads since M7.7.12c).

The networking layer also handles peer discovery and management. It decides which nodes to connect to, monitors connection health, and gracefully handles peers that go offline. A well-connected node is a healthy node — it hears about new blocks quickly and can share transactions with the network efficiently.

vibe-node does less here than the Haskell node, which discovers new peers and rotates them. vibe-node opens one connection to each peer named in its topology file, and when a connection fails it waits a few seconds (longer after each failure) and dials again. Over each connection it follows the peer's chain, downloads the blocks it decides to take from that peer, and checks the peer is still alive, each conversation in its own thread.

![Networking](../assets/how-it-works/networking.svg)

## How It Connects

- The conversations that travel over these connections are defined by the [**miniprotocols**](miniprotocols.md) — structured message exchanges for syncing chains, fetching blocks, and sharing transactions.
- All data sent over the wire is packed into compact binary format by the [**serialization**](serialization.md) layer.
- Incoming blocks flow into [**consensus**](consensus.md) for chain selection and the [**ledger**](ledger.md) for validation.
