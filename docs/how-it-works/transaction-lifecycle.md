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

#### The rules a transaction goes through

The checks are the Haskell ledger's transition rules, nested inside each other. vibe-node ports them one to one from cardano-ledger (at the cardano-node 11.2.4 pins), so it rejects the same transactions, for the same reasons, and reports the same error bytes.

```mermaid
flowchart TD
    M["MEMPOOL<br/>duplicate check; before protocol version 11, votes by unelected committee members"]
    L["LEDGER<br/>treasury value, reference-script size, withdrawals delegated, accounts and amounts"]
    C["CERTS<br/>each certificate: DELEG, POOL, GOVCERT"]
    G["GOV<br/>proposals and votes"]
    W["UTXOW<br/>witnesses, scripts needed, metadata, integrity hash"]
    U["UTXO<br/>inputs, fee, value, sizes, network, collateral"]
    S["UTXOS<br/>Plutus scripts, then the UTxO update"]
    M --> L
    L --> C
    L --> G
    L --> W
    W --> U
    U --> S
```

- **MEMPOOL** runs only for a transaction entering the mempool. If none of its inputs is still unspent, it fails with "All inputs are spent. Transaction has probably already been included", and no other rule runs. Before protocol version 11 it also refuses votes by committee members who were not elected. A block can still carry such a vote; from version 11 GOV refuses it everywhere.
- **LEDGER** checks the `currentTreasuryValue` the transaction states and the total size of the reference scripts it uses (at most 200 KiB; a script used twice counts twice). From protocol version 10 it checks that every key-hash withdrawal account has a DRep delegation, and every withdrawal must empty a registered account. Then it runs CERTS, GOV and UTXOW in that order. UTXOW sees the certificate state from before the certificates, because it computes the deposits and refunds from it.
- A transaction marked phase-2 invalid (`is_valid = false`) skips CERTS and GOV and only loses its collateral.
- Failures accumulate. The error your wallet gets is the list of every failure, each wrapped in the rule it came from. The node-to-client protocol wraps that list in the era tag of its hard-fork envelope.

The rules are in `vibe.cardano.ledger.eras.conway.rules` (`mempool.py`, `ledger.py`, `certs.py`, `gov.py`, `utxow.py`, `utxo.py`, `utxos.py`). The ledger API (`apply_tx`, `reapply_tx`) is in `vibe.cardano.ledger.api.mempool`. Against the 500 transactions the Haskell 11.2.4 node judged on our devnet, vibe gives the same verdict for all 493 transactions that decode, and the same rejection bytes for all 275 rejections.

A larger corpus of 11,916 transactions tries every field of a transaction: inputs, outputs, fees, validity intervals, certificates, withdrawals, votes and proposals, the treasury, reference inputs, collateral, metadata, witnesses, and signatures and hashes of the wrong length. Since M7.4.21d it also holds transactions whose only fault is one missing signature (a stake registration with a deposit, a committee member, DRep or pool that votes, a pool owner), Plutus-locked outputs spent with and without their datum, malformed scripts in outputs and in metadata, and script withdrawals and proposals without their script or with the redeemer at the wrong index. Haskell 11.2.4 judged each one at protocol version 10 and at version 11. vibe reaches the same verdict, with the same error bytes, on all 8,607 transactions per version that reach the ledger, and on the newest 811 vibe's local transaction-submission server, run in a test over the mempool the node switches to at C2, sends the same reply bytes as Haskell's. For three accepted transactions of every kind, the ledger state vibe ends with is byte-identical to Haskell's. The 2,759 that Haskell cannot decode, vibe cannot decode either. The 430 transactions that spend a Plutus script also get Haskell's verdict; for 20 of them one part of the error bytes waits on an encoder (module M7.8.10).

Before the ledger runs, the mempool measures the transaction. It refuses one larger than the maximum transaction size, one that asks for more execution units than a transaction may use, and one whose reference scripts total more than 200 KiB. If both of the first two checks fail, it reports both failures. Then it applies the transaction to a copy of the ledger state that holds only the outputs the transaction reads. A transaction that arrives from a peer is first marked as claiming its scripts succeed. If that claim turns out wrong, it is applied again as phase-2 invalid, so a peer cannot get a node to collect collateral by sending the wrong flag. vibe's version of this layer, the Conway mempool instance (module m7.8.9b), gives the corpus's verdicts and bytes at every step, the 120 size and execution-unit refusals per version included. Where the ledger is not ported yet (a Plutus script), it refuses the transaction without a verdict. It never accepts one it cannot check.

The node's live mempool switches to these rules at checkpoint C2.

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
