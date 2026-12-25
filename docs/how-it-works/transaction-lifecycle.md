# The Journey of a Transaction

What happens when you hit "send" in your wallet? Here's the complete path your transaction takes, from your screen to the permanent blockchain.

## The Full Journey

![Transaction Lifecycle](../assets/how-it-works/transaction-lifecycle.svg)

### 1. Build and Sign

It starts in your wallet. You specify the recipient, the amount, and any other details (native tokens, metadata, smart contract interactions). Your wallet software assembles a transaction: it finds UTxOs in your address that cover the amount plus fees, constructs the outputs, calculates the fee, and signs the whole thing with your private key.

At this point, the transaction exists only on your device. Nobody else knows about it yet.

!!! note "What an output looks like on the wire"
    Each output is an address, a value (ada plus any native tokens), and optionally a datum and a reference script. It is written in one of two CBOR shapes: the older array `[address, value, datum hash?]`, or the map `{0: address, 1: value, 2: datum, 3: script}` used since Babbage. The node decodes each output exactly as the Haskell node does, and that decode is already part of validity. In Conway, a token quantity of zero or an empty token map makes the whole transaction undecodable. In every era, so does a 33-byte token name or a token map too large for the ledger's compact form (more than 1488 tokens under a single policy). Such a transaction is rejected before any ledger rule runs. vibe-node's check for the size limit arrives with its next pycardano fork pin. vibe-node keeps the output's original bytes, so its size and hash are those of the bytes you signed. In the UTxO set the output is stored in Haskell's compact form instead (see [the ledger](ledger.md)).

!!! note "Which bytes the transaction id is a hash of"
    The transaction id is the Blake2b-256 hash of the **body's bytes exactly as your wallet wrote them**, not of a cleaned-up re-encoding. CBOR can write the same number or map in more than one way: a fee as a 1-byte or a 5-byte integer, a map with a known length or an open-ended one. The Haskell node accepts all of these forms and keeps the bytes it received, so two wallets that write the same transaction differently get different transaction ids, and the signatures cover those exact bytes. vibe-node does the same. It keeps the original bytes of the body, the witnesses and the metadata. The transaction id, the metadata hash, the script hashes and the transaction's size (the one the fee is charged on) all come from those bytes. When the node passes the transaction on, it sends those same bytes. There is one exception: a transaction sent without the `is_valid` flag (an older 3-item form) is passed on with the flag added, as the Haskell node does. The size charged for in fees never counts the flag.

    The node also decodes the transaction as strictly as the Haskell node. A transaction with a byte left over, a repeated or unknown body key, an empty certificate or proposal list, a 63-byte signature or a datum byte string longer than 64 bytes cannot be decoded, so it is rejected before any ledger rule runs. A deeply nested datum is accepted: the Haskell node accepted a datum nested 15,000 levels deep in our tests.

### 2. Submit to Your Node

Your wallet sends the signed transaction to your local Cardano node using the **local tx-submission** [miniprotocol](miniprotocols.md). This is a local connection — it doesn't go over the internet. If you use a light wallet, the wallet service submits on your behalf.

### 3. Validate

Your node runs the transaction through the full [ledger rules](ledger.md) gauntlet:

- Do the input UTxOs exist and haven't been spent?
- Is the signature valid?
- Do inputs and outputs balance (accounting for fees)?
- If smart contracts are involved, do the [Plutus scripts](plutus.md) approve?

If any check fails, the transaction is rejected and your wallet gets an error. Nothing was spent.

### 4. Enter the Mempool

Validation passes. The transaction enters the [mempool](mempool.md) — the node's local holding area for valid-but-unconfirmed transactions. Your wallet can now show the transaction as "pending."

### 5. Propagate Across the Network

Your node shares the transaction with its peers using the **tx-submission** [miniprotocol](miniprotocols.md). Those peers validate it and add it to their own mempools, then share it with their peers, and so on. Within seconds, the transaction has spread across the entire network.

Tx-submission is *pulled*, not pushed. The node that wants transactions asks its peer for transaction ids, a few at a time, then asks for the transactions it does not have yet. Each request also *acknowledges* the ids the asker has finished with, so the peer can forget them. A peer never keeps more than 10 unacknowledged ids for one connection. A node that asks for more, or that waits on a blocking request while ids are still unacknowledged, breaks the protocol, and the Haskell node drops the whole connection. When a connection opens, the Haskell node also waits 60 seconds before its first request.

vibe-node follows the same rules (see [the N2N subsystem page](../development/subsystems/miniprotocols-n2n.md#tx-submission-inbound-and-codec-m776a-vnode-672)). For now, the transactions it pulls from peers are acknowledged but not kept, because its validating mempool is still being built. Transactions submitted to it from a wallet are not affected.

### 6. Included in a Block

Somewhere in the world, a stake pool wins the VRF lottery for a slot. The [block producer](block-production.md) reaches into its mempool, selects your transaction (along with others), and forges a new block. Your transaction is now part of a block.

### 7. Block Propagates

The new block is broadcast to the network. Every node receives it via **chain-sync** and **block-fetch**, validates the block and all its transactions, and adds it to their chain. [Consensus](consensus.md) agrees this block extends the best chain.

### 8. Confirmed

Your transaction is now on the blockchain. Your wallet's node sees the new block, finds your transaction in it, and updates your balance. The transaction moves from "pending" to "confirmed."

## How Long Does It Take?

| Stage | Typical Time |
|-------|-------------|
| Submit to mempool | Under 1 second |
| Propagate to peers | 1-2 seconds |
| Included in a block | ~20 seconds (average) |
| Considered final (k=2160) | ~20 minutes |

The time to inclusion depends on slot occupancy — blocks appear roughly every 20 seconds on average (5% of 1-second slots). During high-demand periods, the mempool may be more competitive, but Cardano's deterministic fee model means your transaction won't be outbid after submission.

## When Things Go Wrong

A few things can prevent your transaction from landing:

- **Insufficient funds** — Your UTxOs don't cover the outputs plus fee. Rejected at validation.
- **UTxO already spent** — Someone else (or you, in another transaction) spent the same UTxO. Rejected at validation, or evicted from the mempool when a conflicting block arrives.
- **Script failure** — A Plutus validator returned false. Rejected at validation.
- **Mempool full** — During extreme congestion, older transactions may be evicted before inclusion. Re-submit to try again.

In all cases, your ADA is safe. Failed transactions don't spend anything. This is a fundamental property of the UTxO model: either the entire transaction succeeds, or nothing happens.
