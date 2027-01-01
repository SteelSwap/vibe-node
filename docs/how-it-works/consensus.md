# Consensus

Every time you delegate your ADA to a stake pool, you're participating in consensus. Your delegation gives that pool a better chance of being selected to create the next block — and that selection process is at the heart of how Cardano agrees on a single version of history.

## How the Network Agrees

Cardano uses a consensus protocol called **Ouroboros Praos**. Its job is to answer two fundamental questions: *who gets to make the next block?* and *which chain is the real one when there's a disagreement?*

Time on Cardano is divided into **slots** and **epochs**. Today a slot is one second and an epoch is 432,000 slots, about 5 days, but it was not always so: in the Byron era a slot was 20 seconds and an epoch 21,600 slots (still 5 days). Every slot is an opportunity for a block to be created, but most slots are empty — only about 5% of slots actually produce a block. This is by design: spacing out blocks gives the network time to propagate each one before the next arrives. [Telling the time across eras](#telling-the-time-across-eras) explains how the node converts between slots, epochs and the clock when the rules change at a hard fork.

At each slot, every stake pool secretly runs a **VRF lottery** (Verifiable Random Function). The pool combines its private key with the slot number to produce a random output. If that output falls below a threshold determined by the pool's stake, the pool wins the right to produce a block. More stake means a lower threshold, which means a higher chance of winning — but it's still random. Small pools win too, just less often.

![Consensus](../assets/how-it-works/consensus.svg)

## Where the Randomness Comes From

The VRF lottery needs a random seed that nobody can choose: the **epoch nonce**. Every node computes it from the chain itself, so every node gets the same one.

Each block carries a VRF output from the pool that made it. The node folds every block's output into a running value, the **evolving nonce**. Near the end of each epoch the node stops copying the evolving nonce into the **candidate nonce**, so that the last blocks of an epoch cannot steer the next epoch's seed. At the epoch boundary the candidate is mixed with the hash of the last block of the previous epoch, and the result becomes the new epoch nonce.

```mermaid
flowchart LR
    B["each block's VRF output"] --> E["evolving nonce"]
    E -->|"until the cut-off before the epoch end"| C["candidate nonce"]
    C -->|"at the epoch boundary, mixed with<br/>the previous epoch's last block hash"| N["next epoch nonce"]
```

How long before the end the candidate freezes depends on the era. In Babbage it is 3k/f slots (25,920 on preview, 129,600 on mainnet); from Conway it is 4k/f slots (34,560 on preview, 172,800 on mainnet), which leaves room for Ouroboros Genesis. vibe-node takes the window from the era, as the Haskell node does, and checks its result against nonce states the Haskell node wrote.

## Telling the Time Across Eras

Because slot length and epoch size can change at every hard fork, "which epoch is slot 50,000,000?" has no single formula. The node keeps an **era history**: for each era, where it started (a time, a slot and an epoch), where it ends, and its slot length and epoch size. Converting a slot to an epoch or a clock time means finding the era that contains the slot and counting from that era's start.

The last era's end is the interesting part. Nobody knows when the next hard fork will happen until it is voted in, so the node only trusts the current rules for a **safe zone** past its ledger tip (on mainnet, 3k/f = 129,600 slots, a day and a half). Beyond that point, the **horizon**, a conversion has no answer: the node raises a "past horizon" error and waits, rather than guess. A header from beyond the horizon cannot be checked yet, so it is not judged until the node's ledger catches up.

```mermaid
flowchart LR
    B["Byron<br/>20 s slots<br/>21,600-slot epochs"] -->|"hard fork at epoch 208"| S["Shelley … Conway<br/>1 s slots<br/>432,000-slot epochs"]
    S -->|"ledger tip + safe zone"| H(["horizon:<br/>past here, no answer yet"])
```

vibe-node's era history is a port of the Haskell node's `Ouroboros.Consensus.HardFork.History`: the same era summaries, the same boundary rules down to the picosecond, and the same bytes on the wire when a wallet asks for the history (`GetInterpreter`). It is checked against answers computed by the Haskell code itself, for thousands of slots, epochs and times around every era boundary and the horizon. Since module 3.17b (built 2026-12-29, merging with the C2 cutover train) the running node uses it for its clock and the forge loop's epochs; the older single-era arithmetic is gone.

### The node's clock

The node needs one answer over and over: *which slot is it now?* The Haskell node's **blockchain time** answers it from the era history of its ledger tip. Once per slot it reads the wall clock, finds the slot that time falls in and how long is left until the next one, publishes the slot and sleeps until then. If the clock is past the horizon (the node is still syncing and its tip is days behind), the current slot is **unknown**: the node does not forge, waits a minute and asks again. The slot never goes backwards. If the system clock is set back a little (an NTP correction), the node keeps the slot it had and waits; if it is set back by more than 20 seconds, the node stops with an error rather than reuse slots.

### Headers from the future

A peer may send a header for a slot that has not started yet on our clock. Clocks are never perfectly in step, so the node tolerates a **clock skew** of 2 seconds: a header that arrived at most 2 seconds before its slot began is held until the slot begins and then processed. A header that arrived earlier than that is a protocol violation and the peer is disconnected. The judgement uses the time the header *arrived*, not the time the node got round to checking it, so a slow node does not excuse an early peer.

```mermaid
flowchart LR
    A["header arrives<br/>at time t"] --> O["onset of its slot<br/>(era history)"]
    O --> Q{"t earlier than<br/>onset − 2 s?"}
    Q -->|yes| R["reject: far-future header,<br/>disconnect the peer"]
    Q -->|no| W["wait until the onset,<br/>then process"]
```

Both are ports of the Haskell node (`hardForkBlockchainTime` and `realHeaderInFutureCheck`), with exact time: no floating-point rounding, so a 0.1 s devnet slot boundary falls exactly where the Haskell node puts it. They are checked against the same Haskell-computed era-history answers and against real devnet ledger states (module 3.17a). Module 3.17b made the clock the running node's: at start-up, right after it opens its database, the node builds the blockchain time from the era history of its current ledger, exactly as the Haskell node's `runWith` does, and waits there if the network's start time is still in the future. The forger runs on it (see [block production](block-production.md)). The ChainSync client runs the in-future check since the networking module 7.7.13 (see "Following a Peer's Chain" below).

```mermaid
sequenceDiagram
    participant N as node start-up
    participant DB as ChainDB
    participant T as blockchain time
    participant F as forge thread
    N->>DB: open (replay to the tip)
    N->>T: build from the tip's era history,<br/>wait for the system start
    T-->>N: current slot (or unknown)
    N->>F: start, on the known slots
    loop every slot
        T->>T: read clock, publish slot
        T-->>F: slot changed
    end
```

## Eras and the Hard Fork Combinator

Cardano has changed its rules seven times without restarting the chain: Byron, Shelley, Allegra, Mary, Alonzo, Babbage and Conway. The Haskell node handles this with the **hard fork combinator**, and vibe-node copies its shape. The node's ledger state is not "the Conway state"; it is a **telescope**: one small entry for every era the chain has already left (just where that era started and ended) and the full state of the era it is in now. The length of the telescope tells you the era: seven entries means Conway. The node's protocol state (the nonces and the counters Praos keeps) is a second telescope of the same shape.

```mermaid
flowchart LR
    subgraph T["ledger state on preview: a telescope of 7"]
        direction LR
        B["Byron<br/>past: epochs 0–0"] --> S["Shelley<br/>past: 0–0"] --> A["Allegra<br/>past: 0–0"] --> M["Mary<br/>past: 0–0"] --> AL["Alonzo<br/>past: 0–3"] --> BA["Babbage<br/>past: 3–646"] --> C["Conway<br/>current: full ledger state<br/>from epoch 646"]
    end
    C -.->|"next era voted in<br/>and k blocks deep"| D(["the era it would cross into"])
```

Two questions the telescope answers are where the era history comes from and when the next hard fork happens. The past entries give the history up to the current era. The current era ends either at a fixed epoch from the node's configuration (test networks start at epoch 0 this way) or when the ledger has *adopted* the next era's protocol version: next epoch's parameters carry the new major version, and at least k blocks were added after that epoch's voting deadline, so the vote cannot be rolled back. Until then the era's end is a safe zone past the ledger tip, which is the horizon described above. When a slot reaches a known boundary, the node closes the current era (it becomes a past entry) and translates its state into the next era.

vibe-node's telescope is a port of `Ouroboros.Consensus.HardFork.Combinator.State` and the Shelley era's `ShelleyHFC`. It reads and writes the ledger snapshots of the Haskell node byte for byte (checked against the Haskell node's own golden files and against snapshots a Haskell node wrote on a devnet). On preview only the past-era bounds are checked so far: cut from a snapshot a Haskell node wrote, they decode to the same era ends Haskell's era parameters give. That older snapshot writes each bound with 3 fields, so vibe's re-encoding is not the same bytes: like Haskell's `Serialise Bound` (`HardFork/History/Summary.hs:573-581`), vibe always writes 4. The era history it implies, the summary a wallet gets from the `GetInterpreter` query, is the same bytes the Haskell node computes for the same devnet snapshot, including with a hard fork to the next era scheduled. At each boundary the state is translated into the next era as Haskell's `CanHardFork` does it (module 3.15, `consensus.hardfork.cardano.can_hard_fork`):

- **The ledger state.** Byron → Shelley builds the first Shelley state from the Byron UTxO and the Shelley genesis. After that, each era's ledger `translateEra` runs. Allegra returns the redeem addresses' coin to the reserves. Alonzo takes the Alonzo genesis's script parameters, and Babbage turns coins per word into coins per byte. Conway takes the committee, the constitution and the governance parameters from the Conway genesis, adds the PlutusV3 cost model, gives every stake account an empty DRep delegation, and drops the pointer stake. Every unspent output keeps its exact bytes across a boundary, including inline datums and reference scripts written with non-canonical CBOR, because Haskell's `upgradeTxOut` keeps the memoised bytes (checked against the Haskell code on altered golden states).
- **The protocol state.** The PBFT state becomes the first TPraos state: its last signed slot, with the Shelley genesis hash as every nonce. At Alonzo → Babbage the TPraos state becomes a Praos state.

A node started from a Mithril snapshot is already in Conway and has no boundary left to cross.

### Starting a devnet from genesis

A node whose database is empty starts from the **genesis state**, built as the Haskell node's `protocolInfoCardano` builds it (`Ouroboros.Consensus.Cardano.Node`, module 3.16, `consensus.hardfork.cardano.node`). A test network names, in its configuration, the epoch at which each era starts (`TestShelleyHardForkAtEpoch: 0` and so on); a devnet usually starts every era at epoch 0, so it begins in Conway. The genesis state is made in four steps:

1. **Byron genesis.** The Byron ledger at slot 0: one UTxO entry per address in the Byron genesis's `nonAvvmBalances`, at the input `(blake2b-256 of the address, 0)`, exactly as Haskell's `genesisUtxo` names them.
2. **Cross every boundary at slot 0.** The state is ticked to slot 0 through every era that starts at epoch 0, with the translations of the previous section. The Byron balances become Shelley outputs with the same input and their Byron address, and leave the reserves.
3. **Inject the test data**, in the era the node ends up in only: the Shelley genesis's `initialFunds` become UTxO entries (and leave the reserves), its `staking` section registers the pools and the delegated stake keys, and (in Conway) the Conway genesis's DReps and delegations are registered too. The stake distribution is then computed from that UTxO.
4. **Seed the stake snapshots.** If the era started at epoch 0, the "set" and "go" snapshots are copies of the "mark" one, so the pools can lead from the first slot instead of waiting two epochs. At epoch 1 only "set" is copied.

```mermaid
flowchart LR
  G[Byron genesis<br/>nonAvvmBalances] -->|genesisUtxo| B[Byron state<br/>slot 0]
  B -->|extendToSlot 0<br/>every AtEpoch 0 era| C[current era<br/>e.g. Conway]
  C -->|injectIntoTestState<br/>initialFunds, staking,<br/>DReps| I[injected state]
  I -->|seedInitialStakeSnapshots| S[genesis ExtLedgerState]
  S -->|empty database| K[node kernel:<br/>ledger view, sigma]
```

Until vibe-node applies blocks to that state itself (modules 4.25 and 6.9), its leader check reads the genesis stake for epochs 0 and 1, and from epoch 2 the stake the node's epoch-boundary hook computes from its own legacy stake copy. On an empty database the node seeds that copy from the genesis state (module 3.16b, an interim Elder approved): each stake key's genesis UTxO stake, its registration and delegation, and the registered pools. Epoch 2's stake is then exactly the Haskell node's. The copy does not count rewards, so from epoch 3 each pool's share is a little off (1/3 where Haskell has 0.33325 on a three-pool devnet); that is held off until the ledger's own epoch boundary runs on applied blocks.

vibe's genesis state for the repo's Conway devnet is compared with a snapshot a Haskell 11.2.4 node wrote on that devnet at slot 1349. Nothing was spent by then, so the stake is still the genesis stake: the nine UTxO entries are the same bytes, the pool distribution is the one the Haskell node reports (three pools, one third each), and the pools, DReps, delegations, committee and constitution are equal. A second check goes one block further: the same devnet's first block is empty, and after vibe applies it to its genesis state, the ledger state file it writes (the whole `NewEpochState` included) and its UTxO table are byte for byte the files the Haskell `db-analyser` wrote after that block. A broken genesis is refused at start-up with the Haskell node's message (for example a negative `initialFunds` coin is `Illegal value in TxOut`). Mainnet and preprod start in Byron, so nothing is injected; their AVVM balances need Byron redeem addresses, which come with the Byron ledger (module 4.27).

```mermaid
flowchart LR
  B[Byron<br/>PBftState] -->|translateToShelleyLedgerState<br/>initial nonce| S[Shelley<br/>TPraosState]
  S -->|AVVM to reserves| A[Allegra]
  A -->|coerce| M[Mary]
  M -->|Alonzo genesis| AL[Alonzo]
  AL -->|coins per byte<br/>TPraos to Praos| BA[Babbage<br/>PraosState]
  BA -->|Conway genesis| C[Conway]
```

### Blocks, headers and transactions from the wrong era

Every block, header and transaction carries the index of its era. Before any of the era's own rules run, the combinator compares that index with the era of the state it is applied to (after ticking to the block's slot, so a block in the first slot of a new era meets a state that has already crossed into that era). If they differ, the answer is **WrongEra**, naming both eras: a Babbage-tagged block on a Conway ledger is `HardForkLedgerErrorWrongEra` and a Babbage header on a Conway protocol state is `HardForkValidationErrWrongEra`. A transaction from another era is first decoded again as a transaction of the ledger's era (`matchTx`, `HardFork/Combinator/InjectTxs.hs`); only if those bytes do not decode is it `HardForkApplyTxErrWrongEra`. A Shelley transaction submitted to a Byron ledger can never decode as a Byron one, so a wallet sees that rejection in LocalTxSubmission, encoded as the two era names: `[[1, "Shelley"], [0, "Byron"]]`. A Babbage-tagged transaction on a Conway ledger usually decodes as Conway and is then judged by Conway's rules. The same match runs first when the mempool measures a transaction, so a wrong-era transaction is turned away before any size check. vibe-node ports this over the real per-era transaction codecs (module 8.9c): the transaction is written back in its own era and read in the ledger's, and the e4 Haskell ledger oracle gives the same verdict on every era's `GenTx` golden at a Conway ledger. The mempool's revalidation after a chain switch does the same for transactions it had already validated (`rematchValidatedTxs`): one that still decodes is applied again in full as a transaction of the new era, one that does not is dropped as `WrongEra`. A block producer never meets either case, since its transactions were just revalidated against the very state it forges on; Haskell treats one as a bug and forges nothing, and so does vibe-node.

```mermaid
flowchart LR
  X["block / header / tx<br/>era index i"] --> M{"i = era of the<br/>ticked state?"}
  M -->|"no (block, header)"| W["WrongEra (era i, ledger era)"]
  M -->|"no (tx)"| D{"tx bytes decode as<br/>the ledger's era?"}
  D -->|no| W
  D -->|yes| R
  M -->|yes| R["that era's own rules<br/>(errors wrapped as FromEra)"]
```

Re-applying a block or header that was already validated cannot meet the wrong era, so there it is a bug, not a verdict (Haskell calls `error`). This is a port of `Ouroboros.Consensus.HardFork.Combinator.{Ledger,Protocol,Mempool}` (module 3.13a). The two rejection messages of the Haskell node's golden files (`ApplyTxErr_WrongEraByron`, `ApplyTxErr_WrongEraShelley`) come out byte for byte, and wrong-era blocks and headers built from the Haskell golden blocks and states give the same era pair as Haskell's `EraMismatch` goldens. The era's own rules behind the match are still to come: Conway's block rules (module 4.25), its mempool rules (module 8.9) and the Praos header checks (module 3.9). Re-applying headers already works: the combinator replays real preview headers to the Praos state a Haskell node wrote. Nothing in the running node calls this code yet.

The extended ledger state also has a third, **Peras** part, for a future protocol extension that no Cardano era enables in node 11.2.4. Only its placeholder and its bytes exist: vibe decodes and re-encodes it from every Haskell `ExtLedgerState` golden.

### Applying a whole block

What the node stores for every block is the **extended ledger state**: the ledger telescope, the header state (the tip and the protocol telescope) and the Peras part. Applying a block to it takes three steps, always in this order. First the state is **ticked** to the block's slot: the ledger crosses any era boundary and runs its start-of-slot (and start-of-epoch) work, the node reads the **ledger view** (stake distribution, size limits, protocol version) from that ticked ledger, and the protocol state is ticked with it, which is where the nonces rotate on a new epoch. Then the **ledger rules** judge the block body. Only if the ledger accepts the block is its **header** checked (the checks of the next section). So a block that breaks both a ledger rule and a header rule is reported as a ledger error, exactly as the Haskell node reports it.

This is a port of `Ouroboros.Consensus.Ledger.Extended` (`tickThenApply`, `tickThenReapply`) and the combinator's tick (module 3.13b). Replaying real preview headers through it, the protocol state comes out as the one a Haskell node wrote, also across an epoch boundary. The extended state's file format is the Haskell node's: its golden files decode and re-encode byte for byte, and an older two-part state (written before Peras existed) reads with the default Peras part. No era's ledger rules are plugged in yet (Conway's come with module 4.25), so the tests use a stand-in that applies blocks without rules, and nothing in the running node calls this code yet.

## Checking a Header

A node learns about a new block from its **header** first: a small record with the slot, the block number, the hash of the previous block and the pool's signatures. The node checks the header before it downloads the body, so a bad block costs almost nothing to reject.

For each chain it follows, the node keeps a **header state**: the tip it has accepted so far (its slot, block number and hash) and the protocol's own state (nonces, operational-certificate counters). A new header must fit on that tip. The checks run in a fixed order, and the first one that fails is the answer, because the Haskell node gives the same error names in the same order:

```mermaid
flowchart LR
  H[new header] --> A[block number:<br/>tip + 1] --> B[slot:<br/>after the tip] --> C[previous hash:<br/>the tip's] --> D[checkpoint,<br/>if configured] --> E[era checks:<br/>right era, version,<br/>header and body size] --> F[protocol checks:<br/>VRF, KES, OCert]
  F --> T[new tip]
```

The first four checks are the same for every era. Across a hard fork they still apply: the first block of a new era must still be the next block number in a later slot. The era checks come next. The header must belong to the era the node expects at that slot, and then that era's limits apply (at Shelley and later, the protocol version the node supports, and the header and body sizes). Last come the protocol checks of Praos.

The node also keeps a short **history** of header states, one per header back to the last k blocks. When a peer rolls back, the node rewinds to the state it had at the rollback point instead of recomputing it.

This is a port of the Haskell node's `Ouroboros.Consensus.HeaderValidation` and `HeaderStateHistory`, together with the hard fork combinator's versions for blocks of any era (module 3.8a). The header states it writes are byte-identical to the ones in the Haskell node's golden files and in a ledger snapshot a Haskell node wrote. It also accepts all 460 headers of three chunks of preview chain that a Haskell node stored. The era checks of Shelley and later (module 3.8b) are a port of the Haskell node's Praos `envelopeChecks`. One detail matters: the protocol version the node compares with the highest it supports is the **ledger's** version, not the one the header announces. A header that announces a newer version is still accepted while the ledger has not moved to it. Once the ledger itself moves past what the node supports, every new header fails with `ObsoleteNode`, and the operator has to upgrade. The header size is the length of the header's bytes as received, and the body size is the one the header claims, so both are checked before the body is downloaded. The same module checks the header's KES signature on its own (`verifyHeaderIntegrity`). Module 3.8c adds the body check, `blockMatchesHeader`: the hash of the body's bytes as received must be the one the header carries. Together they make `verifyBlockIntegrity`, which the storage layer uses to find corrupt blocks. All 892 Shelley-based blocks of the Haskell-written preview chunks pass it, and a header paired with another block's body fails. Module 3.8d does the same for Byron blocks: the signature of the block's delegate (over the genesis key, the network's protocol magic and the signed header fields), the header's protocol magic, and the body proof (a Merkle root over the transactions, a hash of their witnesses, and the delegation and update payload hashes). An epoch boundary block carries no signature, so it always passes. All 46 Byron blocks a Haskell node wrote for preprod pass it. Byron signatures turned out to follow slightly different Ed25519 rules from the ones the Shelley eras use: the Haskell node accepts a few unusual signature and key encodings there that the standard check rejects, and vibe-node was measured against the Haskell node on each of them. The Byron header-envelope rules for epoch boundary blocks are still to come, and nothing in the running node calls this code yet.

### What the Praos Checks Prove

The protocol checks answer two questions about the pool that signed the header. First, **is it really that pool?** Second, **did it win this slot?** Praos answers the first with the KES checks and the second with the VRF checks, in that order, and stops at the first failure:

```mermaid
flowchart LR
  H[header] --> P1["KES period:<br/>certificate started,<br/>not yet expired"] --> P2["cold key signed<br/>the certificate"] --> P3["hot key signed<br/>the header body"] --> P4["certificate counter:<br/>same or +1"] --> V1["pool registered<br/>with stake"] --> V2["VRF key is<br/>the registered one"] --> V3["VRF proof is valid<br/>for slot + epoch nonce"] --> V4["VRF value below<br/>the pool's threshold"] --> OK[update the<br/>nonces and counters]
```

- **The operational certificate.** A pool keeps its **cold key** offline. The cold key signs a certificate for a **hot key** (a KES key) that the node keeps online, valid from a start period for a limited number of periods. The header must fall inside that window, the cold signature must verify, and the hot key must have signed the header body. A KES key **evolves**: each period it signs with a new key derived from the old one and forgets the old one, so a key stolen later cannot sign for earlier slots.
- **The counter.** Each new certificate carries an issue number. The node remembers the last one it saw per pool; a header may use the same number or one more, never less (that would be an old, possibly leaked, key) and never more than one more. A pool the node has not seen yet starts at 0 if it is registered with stake; a pool that is neither counted nor staked is rejected.
- **The lottery ticket.** The header carries the pool's VRF output and its proof for this slot and the epoch nonce. The proof must verify with the VRF key the pool registered, and the output must fall below the threshold the pool's stake gives it.

When every check passes, the node folds the header into its protocol state: the new nonces and the pool's counter.

This is the Haskell node's `Ouroboros.Consensus.Protocol.Praos` (`updateChainDepState`, `doValidateKESSignature`, `doValidateVRFSignature`), ported in `vibe.cardano.consensus.protocol.praos` (module 3.9a). Each failure is one of Haskell's eleven error constructors with the same fields. They are checked against the Haskell node's own answers: 7,000 headers made by Haskell's header generator (1,000 valid, 1,000 for each of six ways of breaking one), and 24,000 edited copies of them that reach the checks the generator does not (an unknown pool, a wrong VRF key or nonce, a smaller active-slot coefficient, flipped signature bytes, KES limits and the certificate counter at their edges). On every one, vibe-node gives the same verdict, and for every rejection the same error with the same fields that Haskell printed. A whole chain checks out too (module 3.9b): six epochs of blocks forged by Haskell's own tools from the pinned 11.2.4 release, 161 headers, replayed from the start. vibe-node accepts every header, its protocol state after the first block of each epoch and after the last block is byte for byte the state Haskell's `db-analyser` stored there, and the stake distribution and limits it checked each header against are the ones Haskell computes for that slot. Breaking one input at a time (a nonce that never rotates, a missing pool, a foreign VRF key, a tiny stake, a flipped signature byte, a certificate that starts later or counts higher, a counter the state has already passed, the wrong nonce window) makes vibe-node reject the chain at the right header, with the error Haskell's code raises for that check. The same replay runs over the real preview chain too: 8,814 headers covering three whole epochs (1036 to 1038) and the start of the next, starting from a state Haskell's `db-analyser` stored. vibe-node accepts every one, and its protocol state at each of six later points, the last block included, is byte for byte the state `db-analyser` stored there. The newer preview blocks (protocol version 11) replay the same way: 22,439 more headers in two windows, 31,253 preview headers in all, none rejected. Edited headers sent to a live Haskell node and to a live vibe-node on a private devnet get the same verdict from both: seven of the error kinds, plus a truncated KES signature that both nodes refuse while decoding (Haskell the header, vibe-node the fetched block). A certificate whose KES periods have run out gets the same error from both too. The running node uses these checks: since M7.6.9d every block the ChainDB adopts passes them, and since M7.7.13 the chain-sync client checks each header before the block is fetched, as Haskell's does. Before M7.7.13, vibe-node fetched a bad header's block, rejected it in the ChainDB and kept the peer, where Haskell refuses the header and drops the peer; every live run above was on such a node. Still to come: the same replay on preprod, and every edited header sent again to a vibe-node with M7.7.13.

## How Far Ahead a Node Can Check

The protocol checks need a few facts from the ledger: which pools have stake and how much (the **pool distribution**), the largest header and body allowed, and the protocol version. Together they are the **ledger view**. A peer's headers usually run ahead of the node's own ledger, because the bodies arrive later. So the node asks the ledger for a **forecast**: the ledger view at a slot after its tip.

A forecast is safe only as far as no block the node has not seen yet can change the answer. Changes on Cardano take effect late on purpose: the stake a pool leads with is the stake of two epochs ago, and parameter changes start at an epoch boundary. A block in a slot after the tip can change the ledger view only from **3k/f slots** later on (the **stability window**: 300 slots on the devnet, 129,600 slots, 36 hours, on mainnet). So the forecast covers the tip and every slot before *tip + 1 + 3k/f*, and that bound is exclusive. A header in a slot past it gets "outside the forecast range" back, and the chain-sync client waits for the ledger to catch up instead of guessing.

```mermaid
flowchart LR
  T["ledger tip<br/>(slot t)"] --> C["slot t: the current view<br/>(pool distribution, sizes, version)"]
  T --> F["slots t+1 … t+3k/f: the view<br/>after ticking to that slot"]
  T --> O["slot t+1+3k/f and later:<br/>OutsideForecastRange"]
```

Sigma, a pool's share of the stake, stays an exact fraction from the ledger's pool distribution all the way into the leader check; it is never a floating-point number.

"Ticking" to a later slot is the ledger's own forecast rule (TICKF): inside the tip's epoch nothing changes, and at the next epoch boundary it installs the next epoch's pool distribution (the mark snapshot) and the next epoch's protocol parameters, the two things a boundary changes in the view. Everything else a real boundary does (rewards, pool retirements, governance) is skipped, because the view does not read it.

This is the Praos instance of the Haskell node's `LedgerSupportsProtocol` (`Ouroboros.Consensus.Shelley.Ledger.SupportsProtocol`) and `Ouroboros.Consensus.Forecast` (modules 3.11a and 3.11b), on the ledger's `futureForecast` (module 4.24). The ledger view it reads from a ledger snapshot a Haskell node wrote is the same as the pool distribution and parameters the Haskell node reports for that snapshot, at the tip, at every slot ahead of it inside the window (across the epoch boundary too) and after the ledger is ticked across that boundary; its stability window and its "outside the forecast range" answers are the Haskell node's.

### The stake a pool leads with

A pool's chance in an epoch comes from the stake it had **two epochs back**. At each epoch boundary the ledger takes a snapshot of who delegates how much to whom (the *mark*). That snapshot waits one epoch, and at the next boundary it becomes the **pool distribution** the lottery reads for the whole epoch that follows. So the stake you delegate during epoch 10 is counted at the end of epoch 10 and makes your pool win blocks in epoch 12. Each pool's share is its stake divided by all the stake that is delegated to a pool, as an exact fraction.

```mermaid
flowchart LR
  E10["epoch 10:<br/>you delegate"] --> B11["boundary 10/11:<br/>snapshot taken (mark)"]
  B11 --> B12["boundary 11/12:<br/>it becomes the pool distribution"]
  B12 --> E12["epoch 12:<br/>the lottery reads it"]
```

### The leader check in the running node

When vibe-node checks whether it may make a block in a slot, it does what the Haskell node's forge loop does (`getLedgerView`): it takes the ledger state at the block it would build on from its chain database, and forecasts the ledger view for the slot from that state. From it, the pool's share is read exactly as the Haskell node reads it, and the leader check compares the slot's lottery ticket against it. There is no separate stake file, no hand-copied stake from a Haskell node, and no floating-point share (module 3.11b; since module 6.9d the state comes from the chain database instead of one held snapshot).

The forecast answers for every slot up to 3k/f slots after that state's tip, across an epoch boundary too: there it already has the next epoch's pool distribution and parameters (at the devnet's hard fork to protocol version 11 its view of the new epoch already says 11.0, as the Haskell ledger does after the boundary; module 3.11). Past that window it answers "outside the forecast range" and the node makes no block in that slot, as the Haskell node does. What is not ported yet is recorded in the gap analysis: forecasting across a known era end, and the forecast of a state in a pre-Babbage era (module 3.18); in those cases the node logs it and makes no block in that slot.

## Following a Peer's Chain

A node learns other chains from its peers, one header at a time, over
chain-sync. For each peer it keeps a **candidate**: that peer's chain from
the point where it meets the node's own chain up to the peer's newest
header. Chain selection later compares the candidates with its own chain.

The candidate has to start somewhere both nodes agree on. On every connect
the client offers points from its own chain: its tip, the blocks 1, 2, 3, 5
and 8 behind it, and so on along the Fibonacci numbers, out to *k* blocks
back (2160 on mainnet). The peer answers with the newest point it also has.
A peer whose chain shares none of these points forked more than *k* blocks
ago, and the node could never switch to it, so the client stops following
that peer and leaves the rest of the connection up. The points come from the
node's chain at that moment, never from a list kept from an earlier
connection.

```mermaid
sequenceDiagram
    participant C as our client
    participant S as peer
    C->>S: MsgFindIntersect [tip, tip-1, tip-2, tip-3, tip-5, …, tip-k]
    S-->>C: MsgIntersectFound P
    Note over C: candidate = our chain cut back to P
    loop up to 300 requests in flight
        C->>S: MsgRequestNext
        S-->>C: MsgRollForward header (append) or MsgRollBackward Q (cut back to Q)
    end
    Note over C: a rollback past the candidate's start ends the client
```

The client does not wait for each answer before it asks again. It keeps up
to 300 requests in flight. After reaching 300 it waits until only 200 are
left before it asks again, so it sends in bursts instead of one request per
reply. These are the Haskell node's numbers. vibe-node's client is a port of
its `ChainSync.Client` module (rework module 7.7.8), and since module 7.7.12c
the node runs one for every peer it connects to, beside a block-fetch client
for the same peer. One decision thread looks at every peer's candidate and
asks one peer at a time for the blocks it wants, as the Haskell node does.

Since module 7.7.13 the client checks every header before it extends the
candidate, in the Haskell node's order:

1. **Known invalid?** If the header's parent is a block the node has already
   found invalid, the peer is disconnected. The header itself is let through,
   because with block diffusion pipelining a peer may announce a block before
   it has checked it.
2. **On time?** The header's slot has a start time. If that is more than 2 s
   after the moment the header arrived, the peer's clock (or the peer) is
   wrong, and the peer is disconnected. If the slot starts within 2 s, the node
   waits until it starts and then goes on. This is the simple part of
   Ouroboros Chronos.
3. **Can we judge it yet?** Validating a header needs the **ledger view** of
   its slot: the pools' stake distribution, the maximum header and block body
   sizes and the protocol version. (The epoch nonce is not in it; it is in the
   header state the client keeps for the peer's chain.) The node reads it from its
   ledger at the point where the two chains meet. That ledger can answer only
   up to 3k/f slots ahead (the forecast range above). For a header further
   out, the client waits until the node's own chain moves forward. While
   it waits it checks whether the peer's chain could ever win. If the node's
   chain is already better, the peer is disconnected: its chain is too sparse.
4. **Valid?** The header must follow its predecessor: the next block number,
   a later slot, and the right previous hash. Its Praos fields must also
   check out: the KES signature, the operational certificate, and the VRF
   proof and leader threshold.

Next to the client, a watcher waits for the node to find a block invalid.
When it does, every peer whose candidate holds that block is disconnected,
except where the block is the candidate's newest header: with pipelining a
peer may announce a block before it has checked it, so the tip is forgiven.
Each failure disconnects with the Haskell node's exception, so the peer
handling (the rethrow policy) is the same.

```mermaid
flowchart LR
    H[header from the peer] --> K{parent known invalid?}
    K -- yes --> X1[[disconnect: InvalidBlock]]
    K -- no --> T{slot starts within 2 s?}
    T -- no --> X2[[disconnect: InFutureHeaderExceedsClockSkew]]
    T -- yes, after waiting for it --> F{ledger view in range?}
    F -- no --> P{could their chain win?}
    P -- no --> X3[[disconnect: CandidateTooSparse]]
    P -- yes --> WAIT[wait for our chain to move] --> F
    F -- yes --> V{envelope and Praos checks}
    V -- fail --> X4[[disconnect: HeaderError]]
    V -- pass --> C[extend the candidate]
```

## Forks and Chain Selection

Sometimes two pools win the same slot and produce competing blocks. This creates a temporary **fork** — two versions of the chain that diverge at one point. The network resolves forks with a simple rule: **the longest chain wins**. Since each pool builds on the chain it knows about, the fork typically resolves within a few slots as one branch naturally gets more blocks added to it.

To compare a fork with its own chain, the node describes every candidate as a **chain diff**: "roll back *n* blocks of my chain, then add these blocks". The diff starts at the point where the fork and the current chain last agree, its **intersection**, however far back that is. Blocks do not always arrive in order. If B2 and B3 arrive before B1, they wait in the volatile store, connected to nothing. When B1 arrives, the node walks back from B1 to the current chain, then forward through every block already stored after it, so the candidate is B1, B2 and B3 together, not B1 alone. This is the Haskell node's `Ouroboros.Consensus.Fragment.Diff` and `ChainDB.Impl.Paths` (`isReachable`, `extendWithSuccessors`, `maximalCandidates`), ported in `vibe.cardano.storage.chain_db.{chain_diff,paths}` and checked with Haskell's own `prop_isReachable` property and the ChainDB reference model.

```mermaid
flowchart LR
  G((genesis)) --> A0[A0] --> A1[A1] --> A2[A2: current tip]
  A0 --> B1[B1 arrives last] --> B2[B2 arrived first] --> B3[B3 arrived second]
  B3 -.-> D["candidate diff: roll back 2 (A1, A2), add B1 B2 B3"]
```

The new chain selection that uses these diffs is ported (rework module 6.6a, `vibe.cardano.storage.chain_db.chain_sel`, a copy of the Haskell node's `ChainDB.Impl.ChainSel`). For each new block it runs the same steps in the same order as Haskell:

1. **Ignore what is already settled.** A block no newer than the immutable tip, a block already stored, or a block already known to be invalid is dropped. The peer that sent a known-invalid block is disconnected.
2. **Store it.** The block goes into the volatile store whether or not it changes the chain.
3. **Build the candidates.** The diffs above: extend the tip, or fork from the current chain, in both cases with every chain of stored successors.
4. **Keep only the better ones,** using the chain order below, and try the best first.
5. **Check the whole block.** Each candidate's blocks are applied to the ledger. An invalid block is remembered, the candidate is cut back to its valid part, and the next best is tried. The peer is disconnected if the invalid block is the one it sent, or one before it.
6. **Switch in one step.** The new chain, the ledger tip and what every chain-sync follower sees change together, and only the followers that were reading the abandoned blocks are told to roll back.

While a block is checked, its header can already be offered to downstream peers ("diffusion pipelining"); if the block turns out invalid, that header is withdrawn and no later header that is no better is pipelined again. The port is checked against the Haskell node's own ChainDB reference model on 882 recorded cases. The running node uses it since the ChainDB cutover (module 6.9d), and since module 7.7.12c every block it fetches from a peer goes through it.

### When Two Forks Are Equally Long

Forks of the same length are common: two pools win nearby slots and neither block has a child yet. Every node has to pick the same one, or the network stays split until the next block. The Haskell node settles it with **Praos chain order** (`Ouroboros.Consensus.Protocol.Praos.Common.comparePraos`), and vibe-node now uses the same rule (`vibe.cardano.consensus.protocol.praos_common.compare_praos`):

1. **Longer wins.** A candidate with a higher block number is always preferred; a shorter one never is.
2. **Same pool, same slot: the newer key wins.** If both tips were made by the same pool in the same slot, the one whose operational certificate has the higher issue number wins. A pool that rotated its hot key after a compromise keeps its new blocks, not the leaked key's.
3. **Otherwise, the lower VRF wins, if the tips are close.** Each block header carries a VRF output that nobody can choose. The lower one wins. From Conway the comparison only applies when the two tips are at most **5 slots** apart; further apart, the node keeps the chain it already has. Before Conway the distance did not matter. This rule is per era: the node asks the era of the newer tip.

```mermaid
flowchart TD
  S["candidate vs our tip"] --> L{"block numbers?"}
  L -->|"candidate higher"| Y["switch"]
  L -->|"candidate lower"| N["stay"]
  L -->|"equal"| I{"same pool<br/>and same slot?"}
  I -->|"yes, candidate issue no. higher"| Y
  I -->|"yes, candidate issue no. lower"| N
  I -->|"no, or issue no. equal"| W{"VRF compared?<br/>(before Conway: always;<br/>from Conway: slots at most 5 apart)"}
  W -->|"no"| N
  W -->|"yes"| V{"candidate VRF lower?"}
  V -->|"yes"| Y
  V -->|"no"| N
```

Two details matter for agreeing with the Haskell node:

- **Which VRF.** Shelley to Alonzo headers carry two VRF outputs, one for the epoch nonce and one for leader election. The tiebreak uses the **leader** one. From Babbage there is only one.
- **The rule is not transitive.** Take three tips of the same length at slots 0, 3 and 6, with VRFs 3, 2 and 1. From Conway, the tip at slot 3 beats the one at slot 0, the one at slot 6 beats the one at slot 3, but the one at slot 6 does not beat the one at slot 0: they are 6 slots apart, so their VRFs are never compared. So "pick the best of all candidates, then decide" can give a different answer from Haskell. The Haskell node first keeps only the candidates it prefers over its own tip, and only then sorts them; vibe-node's ChainDB does the same. The Haskell source spells this example out (`Praos/Common.hs`, lines 213 to 228).

The answers are checked against Haskell's own code, not a port of it: a small exporter built from ouroboros-consensus 5.5.0.0 (cardano-node 11.2.4) runs Haskell's chain-order test generator and writes 2,108 comparisons, including the non-transitive example above, and vibe-node gives the same answer on every one (`tests/conformance/consensus/test_chain_order_vectors.py`). The ported chain selection breaks ties from the header itself, every time it compares, so a node that restarts reads the same tiebreak from its stored headers and picks the tip Haskell would pick (rework module 6.6b; the same vectors check it across eras). The running ChainDB reads each tip's view through the older header decoder until chain selection moves to typed headers (rework modules 3.14 and 6.9).

The **security parameter k** (set to 2160 on mainnet) defines how deep a block needs to be before it's considered final. Once 2160 blocks have been built on top of your transaction's block, it's permanent. No amount of forking can undo it. This gives Cardano strong settlement guarantees — after about 20 minutes, your transaction is set in stone.

## How It Connects

- Consensus receives new blocks from [**miniprotocols**](miniprotocols.md) (chain-sync and block-fetch) and decides whether they extend the best chain.
- Valid blocks are passed to the [**ledger**](ledger.md) to apply their transactions and update the chain state.
- When the node's pool wins a slot, consensus triggers [**block production**](block-production.md).
- The chain state is persisted by [**storage**](storage.md), including both the immutable history and the volatile tip.
