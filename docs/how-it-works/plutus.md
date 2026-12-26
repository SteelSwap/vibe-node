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

### The script integrity hash binds the redeemers, the datums and the cost models

The redeemers and datums sit in the witness set, outside the transaction body that the signatures cover. To stop anyone swapping them (or the cost models a script runs under) after signing, a Plutus transaction puts one hash of all three in its body: the `script_data_hash` (field 11). The Haskell node rebuilds that hash for every transaction and refuses it on a mismatch (`PPViewHashesDontMatch`).

The hash is Blake2b-256 of three byte strings, one after the other (`hashScriptIntegrity`, cardano-ledger `Cardano.Ledger.Alonzo.Tx`):

```mermaid
flowchart LR
    W["witness set bytes"] --> R["key 5: the redeemers,<br/>exactly as written<br/>(absent: the era's empty<br/>encoding, 80 or a0)"]
    W --> D["key 4: the datums,<br/>exactly as written<br/>(left out when there are none)"]
    PP["protocol parameters:<br/>cost models, major version"] --> L["language views of the<br/>languages the tx uses<br/>(encodeLangViews)"]
    R --> C["redeemers ‖ datums ‖ views"]
    D --> C
    L --> C
    C --> H["Blake2b-256 =<br/>script_data_hash"]
```

The first two are the bytes the transaction carried, not a re-encoding of the values. A transaction may write its redeemers as a map or (until protocol version 12) as a list, with indefinite lengths, widened integer heads, unsorted or even repeated entries, and datums with repeats; every one of those spellings is accepted and gives a different hash. A node that re-encoded the redeemers before hashing would refuse such a transaction that the Haskell node accepts. vibe takes the two byte spans straight out of the witness set's bytes and hashes them (`vibe.cardano.ledger.eras.alonzo.script_integrity`, module 1.10a). The evidence is the 11.2.4 ledger oracle: 52 crafted witness sets (canonical, list form, empty, repeated, mixed, indefinite, widened, and the whole witness sets of cardano-ledger's Alonzo, Babbage and Conway golden transactions), where vibe's accept or reject matches Haskell's on all 52, and on the 31 Conway ones Haskell decodes, vibe's hash (or, once, no hash) is the one Haskell expected. Put into the body of 28 of those transactions, vibe's hash passes Haskell's check.

### A PlutusV3 script gets one argument: the `ScriptContext`

PlutusV1 and V2 scripts are called with up to three arguments (datum, redeemer, context). PlutusV3, the Conway-era language, takes exactly **one**: a `ScriptContext` that holds everything (CIP-0069). The node builds it from the transaction and the UTxO it spends, and the script decodes it with plutus-ledger-api's `fromBuiltinData`. So the node must build exactly the bytes the Haskell node builds: if one field has a different shape, a script that succeeds on the Haskell node can fail on ours, or the other way round.

```mermaid
flowchart TD
    TX["transaction body<br/>+ witnesses"] --> TI
    UTXO["spent and referenced<br/>UTxO entries"] --> TI
    PV["protocol version"] --> TI
    TI["TxInfo (16 fields)<br/>inputs, reference inputs, outputs,<br/>fee (Lovelace), mint (no zero-ADA entry),<br/>certificates, withdrawals, validity range,<br/>signatories, redeemers, datums, TxId,<br/>votes, proposals, treasury, donation"]
    RED["redeemer<br/>(from the witness set)"] --> SC
    P["what the script is for:<br/>spending, minting, certifying,<br/>rewarding, voting, proposing"] --> SI["ScriptInfo<br/>(spending also carries<br/>the input's datum, if any)"]
    TI --> SC["ScriptContext<br/>= TxInfo, Redeemer, ScriptInfo"]
    SI --> SC
    SC --> S["the V3 script:<br/>one argument, must return unit"]
```

A few rules decide the bytes, and each one is ported from cardano-ledger's `Cardano.Ledger.Conway.TxInfo` (`vibe.cardano.ledger.eras.conway.tx_info_v3`):

- **The fee is a plain Lovelace amount**, not a multi-asset `Value` as in V1/V2, and the `TxId` is the bare 32-byte hash, not wrapped in a constructor.
- **The mint field has no zero-ADA entry** (V1/V2 add one), and the withdrawals map credential to Lovelace, one entry per reward account.
- **The certificates depend on the protocol version.** At version 9 (the Conway bootstrap phase) a stake registration or deregistration shows no deposit; from version 10 it does.
- **Governance shows up.** Votes, proposals, the current treasury amount and a donation (absent when it is zero) are visible only to V3; a V1 or V2 script on a transaction that has any of them makes the transaction fail.
- **From protocol version 11, a V3 transaction may not use the same input both as an input and as a reference input.** The ledger refuses it before the script runs (`ReferenceInputsNotDisjointFromInputs`).

The check is cardano-ledger's own golden file of 100 Conway transactions (`translations.cbor`): for every one of them, vibe's `TxInfo` gives the same bytes as the Haskell node's, and plutus-ledger-api (through the 11.2.4 oracle) decodes every V3 `ScriptContext` vibe builds.

## Cost Budgets

Every Plutus script runs inside a sandbox with strict resource limits. Each script execution consumes **CPU steps** (computation) and **memory units** (data), and the transaction must declare its budget upfront. If a script exceeds its budget, it fails. If the budget was honest, the transaction fee covers the execution cost.

This design is intentional: it makes transaction costs predictable. You know before submitting whether your transaction will succeed and exactly what it will cost. There's no "out of gas" surprise halfway through execution.

## Two phases, and the `is_valid` flag

A Plutus transaction is checked in two phases, and they fail differently.

- **Phase 1** is everything except running the scripts: signatures, fees, balance, the collateral, the script integrity hash, that every script has a redeemer and every datum is present. A transaction that fails phase 1 is simply refused. It never reaches a block and costs its author nothing.
- **Phase 2** runs the scripts. Running them costs the network real work, so a transaction whose scripts fail cannot be waved away for free: it can go on chain, and then it pays with its **collateral** (a pure-ADA input set aside for this) instead of doing what it said.

The transaction carries a flag, `is_valid`, that says which outcome its author expects. The node runs every script and compares:

```mermaid
flowchart LR
    P1{"phase 1<br/>passes?"} -- no --> R1["refused<br/>(free)"]
    P1 -- yes --> P2{"every script<br/>passes?"}
    P2 -- yes --> V{"is_valid?"}
    P2 -- no --> I{"is_valid?"}
    V -- true --> A["applied normally"]
    V -- false --> M1["refused:<br/>ValidationTagMismatch<br/>PassedUnexpectedly"]
    I -- false --> C["applied as a failure:<br/>collateral taken,<br/>outputs ignored"]
    I -- true --> M2["refused:<br/>ValidationTagMismatch<br/>FailedUnexpectedly<br/>(every failing script listed)"]
```

A block producer that includes a transaction sets the flag to what it saw, so a block with a wrong flag is invalid. The node's answer for every one of these paths has to be the Haskell node's: the scripts it runs (in order: spending, withdrawing, certifying, minting, voting, proposing), the budget each gets (the redeemer's, never a default), the cost model it is priced with (from the protocol parameters, per language) and the verdict. vibe's version (`vibe.cardano.ledger.eras.alonzo.plutus.collect`, module 5.10) is checked by sending 52 transactions to the Haskell node's own ledger code and to vibe, and comparing the answers, the failure lists and the error bytes. The transactions cover passing and failing scripts of every language, scripts carried in the transaction and scripts taken from a reference input, spending, minting and certifying scripts, both flag values, budgets one unit short, the PV 11 builtins and rule changes, and a cost-model change. Each failure message carries a base64 blob of everything the script was given, so the bytes can be compared exactly.

## How It Connects

- Plutus scripts are called by the [**ledger rules**](ledger.md) during transaction validation when a script-locked UTxO is spent.
- Scripts and their data (datums, redeemers) are encoded using [**serialization**](serialization.md) in CBOR format.
- Transactions with scripts wait in the [**mempool**](mempool.md) like any other transaction until they're included in a block.
