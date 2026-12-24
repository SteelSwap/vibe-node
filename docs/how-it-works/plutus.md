# Script Evaluation (Plutus)

If you've ever used a DEX, minted an NFT, or interacted with any Cardano DApp, a Plutus script ran on-chain to make it happen. Plutus is Cardano's smart contract platform — the programmable logic that lets developers create complex conditions for spending funds.

## How Smart Contracts Work on Cardano

On Cardano, a smart contract isn't a long-running program. It's a **validator** — a function that runs once when someone tries to spend a UTxO that's locked by a script. The validator looks at the transaction and answers a simple question: "Is this spend allowed?" If the answer is yes, the transaction proceeds. If not, it fails.

Every validator receives three pieces of information:

- **The datum** — data attached to the UTxO when it was created. Think of it as the contract's state. For a DEX, this might include the exchange rate and available liquidity.
- **The redeemer** — data provided by whoever is trying to spend the UTxO. This is their "proof" or "argument" for why the spend should be allowed. For a DEX swap, this might specify the minimum tokens they expect to receive.
- **The script context** — the entire transaction being validated. The script can inspect all inputs, outputs, fees, signatures, and metadata to make its decision.

![Script Evaluation](../assets/how-it-works/plutus.svg)

### Datums and scripts are hashed from their original bytes

A transaction names a datum by its hash and a script by its script hash, so the node must compute those hashes exactly as the Haskell node does. Haskell never re-encodes a value to hash it: `hashData` (cardano-ledger-core `Cardano.Ledger.Plutus.Data`) hashes the bytes a datum was decoded from, and `hashScript` (`Cardano.Ledger.Core`) hashes a one-byte language tag followed by a native script's exact encoding (`Timelock`, a `MemoBytes`) or a Plutus script's byte content (`PlutusBinary`). Two encodings of the same datum therefore have two hashes. vibe keeps the original bytes in the same places: `Data`, `BinaryData` and `Timelock` carry them, and `hash_data`, `hash_binary_data` and `hash_script` hash them (`vibe.cardano.ledger.core.plutus.data`, `vibe.cardano.ledger.eras.allegra.scripts`, `vibe.cardano.ledger.eras.alonzo.scripts`). The checks are the 11.2.4 ledger oracle's verdicts on crafted datums and scripts, cardano-ledger's golden transactions, and preview chain data where every witness script hashes to a credential the transaction needs.

## Cost Budgets

Every Plutus script runs inside a sandbox with strict resource limits. Each script execution consumes **CPU steps** (computation) and **memory units** (data), and the transaction must declare its budget upfront. If a script exceeds its budget, it fails. If the budget was honest, the transaction fee covers the execution cost.

This design is intentional: it makes transaction costs predictable. You know before submitting whether your transaction will succeed and exactly what it will cost. There's no "out of gas" surprise halfway through execution.

## How It Connects

- Plutus scripts are called by the [**ledger rules**](ledger.md) during transaction validation when a script-locked UTxO is spent.
- Scripts and their data (datums, redeemers) are encoded using [**serialization**](serialization.md) in CBOR format.
- Transactions with scripts wait in the [**mempool**](mempool.md) like any other transaction until they're included in a block.
