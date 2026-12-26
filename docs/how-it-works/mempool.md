# Mempool

Every transaction you submit goes through a waiting room before it makes it into a block. That waiting room is the mempool — and it's where your transaction sits between "submitted" and "confirmed."

## The Waiting Room

When you send a transaction from your wallet, it doesn't go directly into a block. First, your local node validates it against the current [ledger rules](ledger.md). If it passes, it enters the mempool — a holding area for valid-but-unconfirmed transactions. From there, the transaction is shared with other nodes via the [tx-submission miniprotocol](miniprotocols.md), and their mempools fill up too.

The mempool is an ordered list, first come first served. Each new transaction is checked against the ledger state *after* every transaction already waiting, so a wallet can submit a chain of transactions where each spends the previous one's outputs.

The mempool has a size limit: twice what fits in one block (by bytes, script execution units and reference-script size), plus a limit on the total time spent validating the waiting transactions. "What fits in one block" is a little less than the protocol's block size: the node keeps 1024 bytes of every block body in reserve and counts every transaction as 4 bytes larger than it is, so its size estimate never overfills a block. On preview, where blocks can hold 90112 bytes, the mempool holds 2 × 89088 = 178176 bytes. Operators can change this with `MempoolCapacityBytesOverride`, which the node rounds up to a whole number of blocks. Nothing is ever evicted to make room. When the mempool is full, a new transaction simply waits until space frees up, and fees play no part in the order.

When a block producer wins a slot, it takes the longest run of transactions from the front of the list that fits in a block, in the order they arrived.

![Mempool](../assets/how-it-works/mempool.svg)

## Staying Fresh

The mempool isn't just a passive queue — it actively maintains its state. When a new block arrives from the network, the mempool removes every transaction that was included in that block. It also removes transactions that would now be invalid because a block consumed the same UTxO they were trying to spend (conflicting transactions).

This "scrubbing" happens every time the chain tip changes, including when the node switches to a fork: every waiting transaction is re-validated against the new tip, and the ones that are no longer valid are dropped. The mempool does not pick up transactions from blocks on an abandoned branch; those have to be resubmitted or relayed again.

## Which Transaction Is It?

A transaction in the mempool is known by its **id**: the hash of the bytes of its body exactly as they were sent, not of the whole transaction and not of a re-encoding. Two copies of the same transaction with different signatures, or written with a different CBOR layout around the body, have the same id. This is the id that tx-submission peers announce, that `MsgHasTx` asks about and that a block's transactions are removed by.

A transaction whose bytes do not decode never reaches the mempool at all. Decoding happens in the network codec, so a broken transaction (a signature a byte too short, a wrong tag, an unknown era) is a protocol failure that ends the connection; it is not a mempool rejection, and the wallet gets no `MsgRejectTx`. Only a transaction that decodes is checked against the ledger rules and, if it fails them, rejected with a reason. A transaction sent with another era's index than the ledger's is decoded again as a transaction of the ledger's era before it is checked; only if that fails is it rejected as from the wrong era. (vibe-node's codecs for this are in `serialization/gentx.py`, m7.1.13a; the mempool and the protocols switch to them in M7.6, M7.8.7, M7.8.9 and M7.8.10.)

## How It Connects

- Transactions enter the mempool from [**miniprotocols**](miniprotocols.md) — tx-submission (from peers) and local tx-submission (from wallets). In vibe-node today, only local tx-submission feeds the mempool. Transactions from peers are pulled and acknowledged as the Haskell node does, but they are dropped until the validating mempool and its tx-submission writer land.
- Each incoming transaction is validated by the [**ledger rules**](ledger.md) before being accepted.
- [**Block production**](block-production.md) selects transactions from the mempool when forging a new block.
- The mempool is synchronized with [**consensus**](consensus.md) — it knows which chain tip is current and scrubs accordingly.
