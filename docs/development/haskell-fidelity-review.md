# Haskell-Fidelity Review (2026-12-20)

On 2026-12-20 we reviewed the whole vibe-node codebase, at commit `20f9a80`, against the Haskell cardano-node **11.2.4** (the latest stable release, published 2026-12-14). The question was simple: does vibe-node do what the Haskell node does, with the same structures, byte for byte? Pi's challenge is decided by disagreement with the Haskell node, so this is the only question that matters.

The short answer: **no, not yet.** vibe-node mirrors the Haskell node in names, not in structure. This page is the public record of what we found. The repair is planned in the [rework plan](rework-plan.md), and genuine spec-vs-Haskell differences are recorded in the [gap analysis](../specs/gap-analysis.md).

!!! warning "The headline finding"
    At commit `20f9a80` vibe-node validates almost nothing on its live paths. The short-signature transaction (a vkey witness signature shortened by one byte, the transaction that disqualified another entry; see [The Challenge](../about/challenge.md)) is **accepted end to end**. Probes confirmed this in four independent findings (LTX-3, SER-4, CRYPTO-1, EVID-MISS-1).

## What was reviewed

| | |
|---|---|
| **vibe-node** | commit `20f9a80` |
| **Haskell target** | cardano-node 11.2.4 and the library versions it ships with (pins below). cardano-node 11.3.0 was tagged on 2026-12-20 but is not a stable release; it was tracked as a risk only. |
| **Method** | 14 subsystem reviews. Every finding was then checked adversarially by a separate verifier, and the verified severity replaces the reviewer's original one. Verifiers could also add findings of their own. |
| **Findings** | **289** survived verification; **0** were refuted. |
| **By severity** | **112 critical · 103 high · 53 medium · 21 low** |
| **By verdict** | 215 confirmed · 33 partially confirmed (the claim held after a correction) · 40 found by the verifiers · 1 unverifiable |

Eight more findings (LIVE-1 to LIVE-8) came from our live preview sync. They are not part of the 289, but they are tracked with them (297 IDs in total) and listed at the end of [Full findings](#full-findings).

### Source pins

All Haskell line references on this page point at these tags.

| Upstream repository | Tag | Commit | Link |
|---|---|---|---|
| cardano-node | `11.2.4` | `206291115de9` | [IntersectMBO/cardano-node@11.2.4](https://github.com/IntersectMBO/cardano-node/tree/11.2.4) |
| ouroboros-consensus | `release-ouroboros-consensus-5.5.0.0` | `88ae3dbc2038` | [IntersectMBO/ouroboros-consensus@release-ouroboros-consensus-5.5.0.0](https://github.com/IntersectMBO/ouroboros-consensus/tree/release-ouroboros-consensus-5.5.0.0) |
| ouroboros-network (also network-mux 1.2.0.0, cardano-diffusion 1.4.1.0) | `ouroboros-network-2.1.1.0` | `f4bf3dd06655` | [IntersectMBO/ouroboros-network@ouroboros-network-2.1.1.0](https://github.com/IntersectMBO/ouroboros-network/tree/ouroboros-network-2.1.1.0) |
| cardano-ledger | `cardano-ledger-conway-1.24.0.2` | `8af7a3a915a2` | [IntersectMBO/cardano-ledger@cardano-ledger-conway-1.24.0.2](https://github.com/IntersectMBO/cardano-ledger/tree/cardano-ledger-conway-1.24.0.2) |
| cardano-ledger, `libs/cardano-protocol` only | `cardano-protocol-0.2.0.3` | `526942ec923c` | [IntersectMBO/cardano-ledger@cardano-protocol-0.2.0.3](https://github.com/IntersectMBO/cardano-ledger/tree/cardano-protocol-0.2.0.3) |
| cardano-base | — | `c42ce806b7be` | [IntersectMBO/cardano-base@c42ce806b7be](https://github.com/IntersectMBO/cardano-base/tree/c42ce806b7be) |
| plutus | `1.71.0.0` | `261766ad1d58` | [IntersectMBO/plutus@1.71.0.0](https://github.com/IntersectMBO/plutus/tree/1.71.0.0) |
| formal-ledger-specifications | `master` (2026-12-18) | `15b60af624de` | [IntersectMBO/formal-ledger-specifications@15b60af624de](https://github.com/IntersectMBO/formal-ledger-specifications/tree/15b60af624de) |
| cardano-node (risk check only) | `11.3.0` | `7dbbe7a9217b` | [IntersectMBO/cardano-node@11.3.0](https://github.com/IntersectMBO/cardano-node/tree/11.3.0) |

cardano-ledger has no single commit that holds both the Conway 1.24.0.2 code and the cardano-protocol 0.2.0.3 code the node uses, so `libs/cardano-protocol` was read at its own tag. After the vendor bump (module m7.0.1) the same files are available in this repository under `vendor/<repo>/`.

??? note "Key facts about the 11.2.4 target"
    - Node-to-node versions V14–V16. V16 is experimental; V15 is the latest released one.
    - Node-to-client: **V23 only**. GetStakeDistribution, GetPoolDistr and GetProposedPParamsUpdates are removed.
    - Header protocol version 11.6, or 12.0 with experimental hard forks enabled.
    - LedgerDB V2 only (InMemory or LSM backend); ledger snapshot encoding v1; snapshot interval 40·k.
    - Mux ingress limits include SDU headers. Re-requesting txids is a protocol error.
    - Eras Byron to Conway, plus Dijkstra (protocol version 12) behind experimental hard forks.
    - The Conway 1.24.0.2 HARDFORK rule uses `oldPopulateVRFKeyHashes` (L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/HardFork.hs:76,105).
    - 11.3.0 risks: ledger snapshot v2; N2N V17 for Peras, with V16 redefined; N2C V24; Dijkstra on Praos2 with a Leios header and header protocol version 11.7; Conway ledger 1.25 changes to LEDGERS, BBODY and TICKF; config format 4.

### How to read the references

Findings cite code with short prefixes. Haskell prefixes expand to **upstream-repository-relative** paths at the pins above; vibe-node prefixes expand to paths in this repository.

| Prefix | Repository | Expands to |
|---|---|---|
| `C/` | ouroboros-consensus | `ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus` |
| `CS/` | ouroboros-consensus | `C/Storage` |
| `Prot/` | ouroboros-consensus | `ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol` |
| `DIFF/` | ouroboros-consensus | `ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus` |
| `CC/` | ouroboros-consensus | `ouroboros-consensus-cardano/src` (with `ouroboros-consensus-cardano/`, `shelley/` and `byron/` subtrees). `CC/../golden/` is `ouroboros-consensus-cardano/golden/`. |
| `L/` | cardano-ledger | repository root (`L/libs/cardano-protocol` at `cardano-protocol-0.2.0.3`) |
| `N/` | ouroboros-network | repository root |
| `P/` | plutus | repository root |
| `B/` | cardano-base | repository root |
| `CN/` | cardano-node | repository root at `11.2.4` |
| `CN@11.3.0/` | cardano-node | repository root at `11.3.0` (risk check only) |
| `VC/` | vibe-node | `packages/vibe-cardano/src/vibe/cardano` |
| `VCore/` | vibe-node | `packages/vibe-core/src/vibe/core` |

Other vibe-node paths (`infra/`, `tests/`, `vendor/`, `packages/…/tests/`) are relative to the repository root. A few Haskell references use no prefix: `(ouroboros-consensus) …` is a path from the ouroboros-consensus repository root, and "11.3.0 consensus change notes (review notes)" and "review's Haskell reference manifest" are the reviewers' own working notes, which are not published. **Line numbers** refer to the pinned tags for Haskell code and to vibe-node commit `20f9a80` for vibe code; they will drift as the rework lands.

## The verdict in plain language

**vibe-node mirrors the Haskell node in names only.** Most modules carry Haskell names: ChainDB, LedgerSeq, VolatileDB, ImmutableDB, NodeKernel, Mempool, BlockInfo, followers, the chain-selection queue. Almost none of them has the Haskell structure behind the name, and many of the validation modules are dead code. What the running node actually does:

- **It validates almost nothing.** Every ledger-rule entry point goes through one function (`hfc.validate_block`) that returns "no errors" whenever the protocol parameters are missing or a plain dictionary (VC/consensus/hfc.py:529-530). In production they are always one or the other: the mempool passes none (VC/node/run.py:505) and the block path passes the raw genesis dictionary (VC/node/\_\_main\_\_.py:71, VC/node/config.py:114). The Praos header checks have no live caller. There is no block-body hash or size check. Chain selection validates nothing.
- **There is no single ledger state.** Haskell keeps one `ExtLedgerState` per recent block. vibe-node splits ledger state across five sources at five different chain points: a UTxO-only Arrow table that records no chain point; a nonce-only LedgerSeq; a stake, delegation, opcert and protocol-parameter copy in NodeKernel that changes per *received* block, not per adopted block; Mithril positional CBOR parses; and JSON side files and oracle files.
- **Chain storage is invented, not ported.** The on-disk format is our own and nothing is validated on open. Blocks are promoted to the ImmutableDB by block number across forks, so fork blocks can reach it and garbage collection can delete canonical blocks. The VolatileDB holds block bytes in RAM and writes them asynchronously in batches. Followers and iterators serve only the in-memory fragment.
- **There is no Hard Fork Combinator.** The era comes from the wire tag. Every epoch calculation is `slot // epoch_length`, which is only correct on preview. Byron blocks cannot be decoded. Era translations are pass-through stubs.
- **Node-to-client cannot talk to any Haskell client.** The handshake lacks the bit-15 version encoding and offers V16–V20, while 11.2.4 accepts only V23. The LocalStateQuery query tags were invented. LocalTxSubmission framing, every LocalTxMonitor tag and the N2C RollForward tag-24 wrapper are wrong. `cardano-cli` cannot be used against vibe-node, so acceptance criterion 4 fails outright.
- **Hashes come from re-encoded bytes.** Header hashes, TxIds, signed body hashes, auxiliary-data hashes and script-integrity hashes are all computed over a re-encoding, never over the bytes that arrived. Haskell's MemoBytes/Annotator layer, which keeps the original bytes, has no counterpart.
- **The evidence was self-referential.** Six of the seven conformance files never import vibe code. CI skips every live test. None of the roughly 360 consensus golden files, the ledger golden transactions, the network CDDL or the cardano-base test vectors is used. The devnet pins cardano-node 10.4.1, and its tip monitor reports "AGREED" by construction.

**What already matches Haskell:**

- the VRF primitive (vendored IOG libsodium, identical to the 11.2.4 pin);
- the Sum6KES tree, the OCert signable bytes, `mkInputVRF` and the vrfLeader/NonceValue derivations;
- the Praos nonce algebra (tick and reupdate) on the live path;
- the mux SDU header codec;
- the N2N handshake version table (V14/V15) and the N2N mini-protocol message tags;
- the empty-block forge encoding and `hashAlonzoSegWits`;
- the BLS12-381 and Schnorr builtins;
- the KES compatibility test against `cardano-cli` keys.

**How far off is it?** Far. Of the roughly 230 structure-map rows the reviewers produced, only about 20 are rated "equivalent", and those are crypto primitives, wire tags and the nonce algebra. The review estimates a structural rewrite of roughly 70–80% of the consensus, storage, ledger and N2C code, not a set of patches.

## Where we are vs Haskell

The Haskell node is a pipeline in which every step checks the step before it. Peers' headers are validated as they arrive, block bodies are checked against their headers, chain selection validates each candidate fork against the ledger state at the fork point, and everything that answers questions (mempool, local queries) reads from the same ledger-state history. vibe-node has the same boxes with the same names, but the checks between them are missing and the state behind them is scattered.

```mermaid
flowchart LR
  subgraph HS["Haskell cardano-node 11.2.4"]
    direction TB
    H1["ChainSync client per hot peer<br/>validates every header"]
    H2["BlockFetch decision over all peers<br/>body must match header"]
    H3["ChainSel<br/>validates each candidate fork"]
    H4["LedgerDB V2<br/>one ExtLedgerState per recent block"]
    H5["ImmutableDB + VolatileDB<br/>Haskell format, validated on open"]
    H6["Mempool, forge, N2C queries<br/>read the same ledger history"]
    H1 --> H2 --> H3 --> H4
    H3 --> H5
    H4 --> H6
  end
  subgraph VN["vibe-node at 20f9a80"]
    direction TB
    V1["Chain-sync on the first peer only<br/>no header validation"]
    V2["Shared range queue, any peer fetches<br/>no header/body match"]
    V3["ChainDB picks best tip by blockNo and raw VRF<br/>no validation"]
    V4["Ledger state split over five sources<br/>at five chain points"]
    V5["Own storage format<br/>no validation on open"]
    V6["Mempool validator gets no params<br/>accepts anything that decodes"]
    V1 --> V2 --> V3 --> V4
    V3 --> V5
    V4 -.-> V6
  end
```

The detailed diagrams from the review:

=== "Haskell cardano-node 11.2.4 (target)"

    ```mermaid
    flowchart TB
      subgraph NET["Diffusion (ouroboros-network / cardano-diffusion)"]
        MUX["Mux: SDU split 12288, byte-bounded ingress, per-state size/time limits"]
        GOV["Peer-selection governor + ConnectionManager + InboundGovernor"]
        CSC["ChainSync client per hot peer: candidate AnchoredFragment, HeaderStateHistory, InFutureCheck, validateHeader vs forecast LedgerView"]
        BFD["BlockFetch decision loop (fetchDecisions over all candidates)"]
        BFC["BlockFetch clients (blockMatchesHeader)"]
        TXS["TxSubmission2 inbound V2 / outbound (unacked window)"]
        SRV["ChainSync / BlockFetch servers (ChainDB Follower / Iterator)"]
      end
      subgraph NK["NodeKernel"]
        FORGE["forkBlockForging: Forge.forge (BlockContext, read-only forker at bcPrevPoint, ledger-view forecast, ticked ChainDepState, HotKey)"]
        MP["Mempool: TxSeq + InternalState (ticked ledger state), sync-with-ledger watcher"]
        BT["hardForkBlockchainTime (HFC Summary)"]
        GSM["GSM"]
      end
      subgraph CDB["ChainDB"]
        Q["addBlockAsync: ChainSelQueue (single runner)"]
        CS["ChainSel: ChainDiff candidates, validateFork via LedgerDB forker, atomic switchTo"]
        INV["InvalidBlocks"]
        FOL["Followers / Iterators (Immutable + Volatile)"]
        BG["Background: copyToImmutableDB from cdbChain, delayed GC, snapshot runner"]
        IMM["ImmutableDB: NNNNN.chunk/.primary/.secondary, CRC, validateAndReopen, index cache"]
        VOL["VolatileDB: blocks-N.dat, synchronous putBlock, file-granular GC"]
        LDB["LedgerDB V2: LedgerSeq of ExtLedgerState (NewEpochState + HeaderState/PraosState + UTxO tables), forkers, slot-named snapshots, replay"]
      end
      subgraph LEDGER["cardano-ledger STS (HFC per era)"]
        BB["BBODY → LEDGERS → LEDGER → UTXOW/UTXO/UTXOS, CERTS, GOV"]
        EP["TICK → NEWEPOCH → EPOCH (SNAP, POOLREAP, RATIFY/ENACT, HARDFORK)"]
      end
      N2C["N2C servers: LSQ (read-only forker), LocalTxSubmission (ApplyTxErr), LocalTxMonitor (snapshot), local ChainSync (Follower)"]
      GOV --> CSC & BFC & TXS
      MUX --- CSC & BFC & TXS & SRV & N2C
      CSC --> BFD --> BFC --> Q --> CS
      FORGE --> Q
      CS --> LDB
      CS --> INV
      LDB --> BB & EP
      CS --> FOL --> SRV
      BG --> IMM & VOL & LDB
      CS --> VOL
      TXS --> MP
      N2C --> MP
      N2C --> LDB
      MP --> LDB
      FORGE --> MP
      BT --> FORGE & CSC
    ```

=== "vibe-node at 20f9a80"

    ```mermaid
    flowchart TB
      subgraph NETV["Networking"]
        MUXV["Multiplexer: whole message = one segment (no SDU split), unbounded item-count ingress"]
        PM["PeerManager: static peer list, chain-sync on FIRST peer only, shared range_queue"]
        RB["_range_builder: (first,last) of queued points, any peer fetches"]
        BFV["block-fetch pipelined: no header/body match"]
        TXV["tx-submission: inbound ack=0; outbound stub"]
        SRVV["ChainSync server over fragment-only ChainFollower; duplicate servers on CS peer"]
      end
      subgraph CDBV["ChainDB (storage/chaindb.py)"]
        PBV["_process_block: VolatileDB put → blockNo/raw-VRF best tip → switch (no validation)"]
        LSV["LedgerSeq: PraosState nonces only"]
        PROMO["_maybe_advance_immutable: blockNo scan across forks"]
        IMMV["ImmutableDB: own format, global hash index, no CRC/validation"]
        VOLV["VolatileDB: block bytes in RAM, 50-block async writer"]
      end
      LDBV["LedgerDB: Arrow UTxO (address, coin, datum hash), counter-named snapshots, no replay"]
      NKV["NodeKernel: cred_stakes, DelegationState, snapshot ring, stake_tvar, opcert counters, pparams, undo journal"]
      LU["ledger_updater.apply_adopted_block: per RECEIVED block, arrival order"]
      HFCV["hfc.validate_block: returns [] for dict/None params"]
      MPV["Mempool + LedgerTxValidator(params=None): accepts anything pycardano decodes"]
      FL["forge_loop: reads tip/praos/stake TVars separately, empty blocks, peer-tip gate"]
      N2CV["N2C: invented handshake/LSQ/LTS/LTM codecs; local ChainSync calls non-existent ChainDB API"]
      SIDE["Side state: praos_state.cache.json, stake_oracle.json, replay.checkpoint.json, mithril_anchor.json, ledgerdb-snapshot-N.arrow"]
      DEAD["Dead code: header_validation, praos.apply_header, chain_selection, HFC translations, storage/recovery.py, plutus evaluator, conway governance rules"]
      PM --> RB --> BFV --> PBV
      PM --> HFCV
      PBV --> LSV
      PBV --> VOLV
      PROMO --> IMMV
      PM --> LU --> LDBV
      LU --> NKV
      FL --> PBV
      FL --> NKV
      MPV --> HFCV
      N2CV --> MPV
      N2CV --> LDBV
      SRVV --> PBV
      SIDE -.-> LSV & NKV & LDBV
    ```

??? note "Component mapping: Haskell component to vibe-node component (34 rows)"

    | Haskell component | Haskell ref | vibe component | vibe ref | Match |
    |---|---|---|---|---|
    | ChainDbEnv (cdbChain, LedgerDB, Invalid, Followers, ChainSelQueue, GC delay) | CS/ChainDB/Impl/Types.hs:295-375 | ChainDB.\_\_init\_\_ (_chain_fragment, separate TVars) | VC/storage/chaindb.py:143-222 | partial |
    | openDBInternal (Imm → Vol → LedgerDB replay → initialChainSelection) | CS/ChainDB/Impl.hs:158-246 | run.py ad-hoc init (chain sel before ledger) | VC/node/run.py:360-380,476-493,514-670 | divergent |
    | ChainSel candidates / chainSelection / validateCandidate | CS/ChainDB/Impl/ChainSel.hs:618-785,1115-1345 | DFS best tip, no validation | VC/storage/chaindb.py:723-766,1281-1367 | missing |
    | switchTo (atomic STM) | CS/ChainDB/Impl/ChainSel.hs:884-1000 | _process_block steps 4-6 | VC/storage/chaindb.py:780-975 | divergent |
    | comparePraos / PraosTiebreakerView | Prot/Praos/Common.hs:83-168 | inline raw-VRF compare | VC/storage/chaindb.py:744-759,1317-1325 | divergent |
    | copyToImmutableDB / GC schedule | CS/ChainDB/Impl/Background.hs:161-300 | _maybe_advance_immutable, immediate gc(<=) | VC/storage/chaindb.py:1508-1626 | divergent |
    | Follower / Iterator | CS/ChainDB/Impl/Follower.hs:444-565; Iterator.hs:192-330 | ChainFollower (fragment only), get_blocks (Volatile walk) | VC/storage/chain_follower.py:60-160; VC/storage/chaindb.py:1209-1275 | divergent |
    | ImmutableDB format + Validation + Cache | CS/ImmutableDB/Impl.hs:59-83; Impl/Validation.hs:137-470; Impl/Index/Cache.hs:104-112 | own chunks/primary/secondary, _recover, global _hash_index | VC/storage/immutable.py:139-274,825-883 | divergent/missing |
    | VolatileDB (blocks-N.dat, putBlock, GC) | CS/VolatileDB/Impl.hs:186,376-545 | per-block files, RAM bytes, async writer | VC/storage/volatile.py:80-140,229-383 | divergent |
    | LedgerDB V2 LedgerSeq + Forker + snapshots | CS/LedgerDB/V2/LedgerSeq.hs:161-500; Forker.hs:84-474; Snapshots.hs:166-694 | ledger.py Arrow UTxO + ledger_seq.py nonces | VC/storage/ledger.py:120-560; VC/storage/ledger_seq.py:101-292 | divergent |
    | HeaderState / PraosState (8 fields) | C/HeaderValidation.hs:185-188; Prot/Praos.hs:270-287 | PraosState (nonces + epoch) + kernel opcert dict | VC/consensus/praos_state.py:87-126; VC/node/kernel.py:133 | partial |
    | validateEnvelope / updateChainDepState | C/HeaderValidation.hs:377-534; Prot/Praos.hs:479-671 | header_validation (dead) | VC/consensus/header_validation.py:178-414 | missing |
    | Praos nonce algebra (tick/reupdate) | Prot/Praos.hs:442-538 | tick_/reupdate_praos_state | VC/consensus/praos_state.py:366-536 | partial (algebra ok) |
    | TPraos | L/libs/cardano-protocol-tpraos/src/Cardano/Protocol/TPraos/Rules/ | none | — | missing |
    | HFC History Summary / EpochInfo | C/HardFork/History/{Summary,Qry,EraParams}.hs | slot // epoch_length; hfc.py dead | VC/consensus/hfc.py:134-445; VC/consensus/slot_arithmetic.py:113-216 | missing |
    | HFC Combinator (WrongEra, translations) | C/HardFork/Combinator/Ledger.hs:250-404; CC/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/CanHardFork.hs:139-745 | Era(era_tag), pass-through stubs | VC/node/peer_manager.py:1024,1196; VC/consensus/hfc.py:683-953 | missing |
    | Ledger STS pipeline (MEMPOOL/LEDGER/UTXOW/UTXO/UTXOS/LEDGERS/BBODY) | L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/*; L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Ledgers.hs:209-221 | per-era helper functions, never called live | VC/ledger/*; VC/consensus/hfc.py:498-655 | missing |
    | Epoch rules (NEWEPOCH/EPOCH/SNAP/POOLREAP/RUPD/HARDFORK) | L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/{NewEpoch,Epoch,HardFork}.hs | NodeKernel.rotate_snapshots fragment | VC/node/kernel.py:378-484; VC/node/ledger_updater.py:684-716 | divergent/missing |
    | cardano-ledger-binary + MemoBytes | L/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:800-952; L/libs/cardano-ledger-core/src/Cardano/Ledger/MemoBytes/Internal.hs:176-222 | cbor2pure semantic decode + pycardano, re-encode to hash | VC/serialization/transaction.py:124-465; VC/serialization/block.py:401-467 | missing |
    | Mempool (InternalState, applyTx, sync) | C/Mempool/{Impl/Common,Update,Init}.hs | Mempool + no-op validator | VC/mempool/mempool.py:139-722; VC/mempool/validator.py:51-172 | divergent |
    | Forge.forge / HotKey | DIFF/NodeKernel/Forge.hs:72-323; Prot/Ledger/HotKey.hs | forge_loop | VC/node/forge_loop.py:78-571 | divergent |
    | NodeKernel record / linked threads | DIFF/NodeKernel.hs:155-193,539-570 | NodeKernel = stake copy; daemon threads | VC/node/kernel.py:74-150; VC/node/run.py:234-240,996-1060 | divergent |
    | Mux egress/ingress | N/network-mux/src/Network/Mux/{Egress,Ingress}.hs | Multiplexer | VCore/multiplexer/mux.py:66-528 | divergent (header codec equivalent) |
    | ChainSync client (consensus) | C/MiniProtocol/ChainSync/Client.hs | run_chain_sync + _on_roll_forward | VC/network/chainsync_protocol.py:577-753; VC/node/peer_manager.py:480-621 | divergent |
    | BlockFetch decision + client | N/ouroboros-network/lib/Ouroboros/Network/BlockFetch/{Decision,Client}.hs | _range_builder + shared queue | VC/node/peer_manager.py:58-82,722-901 | missing |
    | TxSubmission2 inbound/outbound | N/ouroboros-network/lib/Ouroboros/Network/TxSubmission/ | ack=0 server; stub client | VC/network/txsubmission_protocol.py:610-709; VC/node/miniprotocol_bundle.py:241-252 | divergent/missing |
    | Handshake N2N | N/cardano-diffusion/api/lib/Cardano/Network/NodeToNode/Version.hs:85-148 | handshake.py | VC/network/handshake.py:44-286 | version table equivalent; acceptance divergent |
    | N2C version / LSQ / LTS / LTM / local ChainSync | N/cardano-diffusion/api/lib/Cardano/Network/NodeToClient/Version.hs:70-111; C/Ledger/Query.hs; Shelley Ledger/Query.hs | invented codecs | VC/network/{handshake,local_statequery,local_txsubmission,local_txmonitor,local_chainsync}.py | divergent |
    | Plutus (deserialiseScript, EvaluationContext, CEK, variants A-G) | P/plutus-ledger-api/src/PlutusLedgerApi/Common/{SerialisedScript,Eval,Versions}.hs; P/plutus-core/plutus-core/src/PlutusCore/Default/Builtins.hs | vendor/uplc (OpShin 1.3.2 fork), not wired | VC/plutus/evaluate.py; vendor/uplc/uplc/ | divergent/missing |
    | Ed25519 DSIGN (libsodium) | B/cardano-crypto-class/src/Cardano/Crypto/DSIGN/Ed25519.hs:198-209 | PyNaCl / OpenSSL / pycardano | VC/ledger/shelley.py:365-385; VC/crypto/kes.py:73-80; VC/crypto/ocert.py:198-204 | divergent |
    | VRF draft-03 primitive | B/cardano-crypto-praos/src/Cardano/Crypto/VRF/Praos.hs:514-558 | _vrf_native (IOG libsodium) | VC/crypto/_vrf_native.cpp:145-182 | **equivalent** |
    | Node startup: DbMarker / DbLock / clean marker | DIFF/Node.hs:482-545,822-848 | none | VC/node/run.py:353-379 | missing |
    | Config + genesis hash checks + topology | CN/cardano-node/src/Cardano/Node/Protocol/Cardano.hs:112-205 | env vars + shelley-genesis only | VC/node/\_\_main\_\_.py:26-185 | missing |
    | Golden corpus / CDDL / ThreadNet / storage SM tests | CC/../golden/; N/cardano-diffusion/protocols/cddl/ | self-referential tests | tests/conformance/ | missing |

## The 10 root causes

Almost all 289 findings trace back to ten structural absences. Fixing a root cause the Haskell way closes its findings as a group; patching findings one by one will not converge. The full list of findings each root cause explains is in the table at the end of this section.

**RC1 — No single ledger state (ExtLedgerState / LedgerDB V2).** Haskell keeps one ledger state per recent block: the UTxO, stake, protocol parameters and the Praos consensus state together, with forkers, slot-named snapshots and replay from the ImmutableDB. That lets it roll back to any of the last k blocks and judge a fork against the right state. vibe-node spreads this over a UTxO-only Arrow table, a nonce-only LedgerSeq, NodeKernel globals, oracle files and JSON caches, which disagree after a fork or a restart.

**RC2 — No validation pipeline.** Haskell validates every block inside chain selection (tick, header validation, then the BBODY and LEDGERS rules) and every transaction in the mempool. vibe-node validates only in `hfc.validate_block`, which short-circuits to "no errors" in production. Header validation is dead code and there is no BBODY rule, so the node accepts what Haskell rejects.

**RC3 — No strict binary layer and no original-bytes hashing.** Haskell (cardano-ledger-binary plus MemoBytes) decodes CBOR strictly, with rules that depend on the era's protocol version, keeps the original bytes and computes every hash from them. vibe-node decodes with cbor2pure in semantic mode and pycardano, re-encodes before hashing and sometimes falls back to raw dictionaries. Non-canonical bytes get different hashes, and malformed encodings Haskell rejects get through.

**RC4 — No Hard Fork Combinator.** Haskell tracks the current era in a HardForkState, knows where each era begins (History.Summary/EpochInfo), translates state between eras, rejects blocks from the wrong era and picks the right protocol per era (PBFT, TPraos or Praos). vibe-node takes the era from the wire tag and computes epochs as `slot // epoch_length`. That is only correct on preview and breaks preprod and mainnet arithmetic.

**RC5 — Storage invented, not ported.** Haskell's ImmutableDB and VolatileDB have a defined on-disk format, validate and repair themselves on open, promote only blocks of the selected chain (`copyToImmutableDB`), delay garbage collection and protect the database with a lock and markers. None of this has a counterpart in vibe-node. A crash or an ordinary slot battle can corrupt or lose blocks.

**RC6 — Chain selection and diffusion are not Haskell-shaped.** Haskell keeps a ChainSync candidate per peer, decides what to fetch across all peers, compares chains with `comparePraos`, computes a ChainDiff, rejects headers from the future and switches chains atomically. vibe-node follows one peer and uses an incomplete tiebreak, so given the same blocks it can choose a different tip.

**RC7 — Wire codecs written without Haskell bytes.** The whole node-to-client stack, the mux egress and ingress, the tx-submission windows and the handshake acceptance were never checked against Haskell golden bytes or CDDL. That is why `cardano-cli` cannot talk to vibe-node, and why some Haskell peers tear down their connections.

**RC8 — Non-Haskell libraries decide acceptance.** OpenSSL Ed25519 and PyNaCl stand in for libsodium, pycardano stands in for the ledger decoders, and `vendor/uplc` (an OpShin fork) stands in for plutus 1.71. Each has edge cases where it accepts or rejects differently from Haskell.

**RC9 — Mempool, forge and kernel not ported.** Haskell's mempool keeps its own ticked ledger state and re-syncs whenever the chain moves; `Forge.hs` builds each block from one consistent ledger state; HotKey manages KES evolution; the NodeKernel links its threads. vibe-node has none of these, and its ledger-rule semantics come from model-written helpers rather than ports of the Haskell rules.

**RC10 — No Haskell oracle in the evidence chain.** There were no golden-file, CDDL, conformance-vector, ThreadNet-style or storage-state-machine tests. The devnet ran an old Haskell node, and there was no soak, memory or power-loss harness. Tests compared vibe-node with itself, so they passed while the node diverged.

**The meta-cause.** Earlier work wrote Python *about* Haskell concepts. It reproduced names and individual formulas without the data structures and control flow that connect them, so many correct-looking modules are never on the live path: `header_validation`, `praos.apply_header`, `chain_selection`, the Conway governance rules, the Plutus evaluator and `recovery.py`. Their tests pass, and no Haskell-produced oracle was in the loop to catch the disconnect.

??? note "Root causes: Haskell anchors and the findings each one explains"

    | ID | Haskell anchor | Findings it explains |
    |---|---|---|
    | RC1 | CS/LedgerDB/V2/LedgerSeq.hs:161-500; Forker.hs:84-474; Snapshots.hs:166-694; LedgerDB/API.hs:532-711; C/Ledger/Extended.hs:120-124 | CDB-03, CDB-07, CDB-15, CDB-16, CDB-17, CDB-M2, RUN-2, RUN-3, RUN-5, RUN-10, RUN-11, RUN-14, RUN-M1, EPOCH-08, EPOCH-09, EPOCH-10, EPOCH-17, EPOCH-18, EPOCH-19, CPH-8, CPH-10, CPH-12, FORGE-1, MEMP-2, N2C-07, LTX-4, LTX-MISS-4, EVID-13 |
    | RC2 | CS/ChainDB/Impl/ChainSel.hs:1115-1345; C/HeaderValidation.hs:514-534; L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Bbody.hs:260-294 | CDB-01, CDB-02, CPH-1, CPH-2, CPH-4, CPH-15, CPH-M1, LTX-1, LTX-2, LTX-MISS-1, RUN-1, MEMP-1, SER-3, SER-4, SER-8, CRYPTO-1, CRYPTO-2, CRYPTO-7, BHFC-12, BHFC-M2, EPOCH-M1, EPOCH-M2, PLU-1, PLU-M2, NET-5, NET-6, FORGE-4, EVID-MISS-1, EVID-MISS-3 |
    | RC3 | L/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/{Decoder.hs:800-1076,Coders.hs:545-654}; L/libs/cardano-ledger-core/src/Cardano/Ledger/MemoBytes/Internal.hs:176-222 | SER-1, SER-2, SER-5, SER-6, SER-9, SER-10, SER-11, SER-12, SER-13, SER-14, SER-16, SER-M1, SER-M2, LTX-3, LTX-6, LTX-16, LTX-MISS-2, LTX-MISS-3, CRYPTO-5, CRYPTO-6, CRYPTO-12, CRYPTO-M2, CPH-17, CPH-18, STOR-IV-5, EPOCH-06, EPOCH-07, EPOCH-M3, MEMP-4, PLU-6, PLU-7, PLU-M3, EVID-3, EVID-MISS-2 |
    | RC4 | C/HardFork/History/*; C/HardFork/Combinator/{Ledger,Protocol,State}.hs; CC/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/CanHardFork.hs | CPH-5, CPH-6, CPH-9, CPH-11, CPH-20, CPH-M2, BHFC-1 … BHFC-15, BHFC-M3, EPOCH-15, RUN-6, RUN-12, FORGE-7, FORGE-8, SER-7, STOR-IV-4, STOR-IV-M2, CRYPTO-M1 |
    | RC5 | CS/ImmutableDB/\*; CS/VolatileDB/\*; CS/ChainDB/Impl/{Background,Follower,Iterator}.hs; DIFF/Node/{DbLock,DbMarker,Recovery}.hs | STOR-IV-1 … STOR-IV-16, STOR-IV-M1, STOR-IV-M3, STOR-IV-M4, CDB-04, CDB-09, CDB-10, CDB-13, CDB-18, CDB-M1, CDB-M3, RUN-4, RUN-7, RUN-8, RUN-9, RUN-13, RUN-16, RUN-17, BHFC-10, BHFC-14, NET-10, NET-M2 |
    | RC6 | C/MiniProtocol/ChainSync/Client.hs; N/ouroboros-network/lib/Ouroboros/Network/BlockFetch/Decision.hs; Prot/Praos/Common.hs:83-168; CS/ChainDB/Impl/ChainSel.hs:618-1000 | CDB-05, CDB-06, CDB-08, CDB-11, CDB-12, CDB-14, CDB-19, CPH-3, CPH-19, CPH-21, NET-1, NET-7, NET-8, NET-9, NET-13, NET-14, NET-M1, NET-M3, FORGE-6, EVID-11 |
    | RC7 | N/network-mux/src/Network/Mux/{Egress,Ingress}.hs; N/cardano-diffusion/protocols/cddl/specs/; CC/../golden/cardano/QueryVersion3/CardanoNodeToClientVersion19/ | N2C-01 … N2C-18, N2C-M1, NET-2, NET-3, NET-4, NET-11, NET-12, NET-15, NET-16, NET-17, NET-18, LTM-CODEC, N2C-SUBMIT-CODEC, TXSUB-ACK, MEMP-7, LTX-13, LTX-17, BHFC-M1, EVID-1, EVID-2 |
    | RC8 | B/cardano-crypto-class/src/Cardano/Crypto/DSIGN/Ed25519.hs:198-209; P/plutus-core; P/plutus-ledger-api | CRYPTO-3, CRYPTO-8, CRYPTO-9, CRYPTO-10, CRYPTO-11, CRYPTO-13, CRYPTO-14, CRYPTO-16, CRYPTO-17, CRYPTO-M3, CPH-16, FORGE-9, PLU-2 … PLU-5, PLU-8 … PLU-16, LTX-12 |
    | RC9 | C/Mempool/\*; DIFF/NodeKernel{,/Forge}.hs; Prot/Ledger/HotKey.hs; L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/\* | MEMP-3, MEMP-5, MEMP-6, FORGE-2, FORGE-3, FORGE-5, KERN-1, RUN-M2, TRACE-1; and, because the ledger-rule semantics come only from model-written helpers: LTX-5, LTX-7, LTX-8, LTX-9, LTX-10, LTX-11, LTX-14, LTX-15, EPOCH-01 … EPOCH-05, EPOCH-11 … EPOCH-14, EPOCH-16, EPOCH-20, EPOCH-21, EPOCH-M4, PLU-M1, CPH-7, CPH-13, CPH-14, CPH-22 |
    | RC10 | CC/../golden/; L/libs/cardano-ledger-conformance; (ouroboros-consensus) ouroboros-consensus/test/storage-test/; CN/cardano-testnet | EVID-4 … EVID-17, N2C-16, PLU-14, RUN-15, RUN-18, RUN-19 |

## The 10 most dangerous divergences

Each of these is a way an adversarial tester could make vibe-node and the Haskell node disagree, which is exactly how the challenge is judged.

| # | Divergence | What it looks like from outside | Findings |
|---|---|---|---|
| 1 | **No ledger validation on any live path.** The validation entry point short-circuits, and chain selection validates nothing. | Submit the short-signature transaction (a 63-byte signature), a double spend, an underpaid fee or a missing input: vibe-node accepts it and Haskell rejects it. Put it in a block and vibe-node adopts the block while Haskell rejects it. | LTX-1, LTX-2, RUN-1, MEMP-1, SER-4, CRYPTO-1, BHFC-12, BHFC-M2, EVID-MISS-1, CDB-01 |
| 2 | **No Praos header validation** (VRF proof, VRF key hash, leader threshold, KES signature, opcert counters). | A block with a garbage KES signature, a fake VRF output or an opcert counter jump of +2 is adopted, and its VRF output poisons the epoch nonce. | CPH-1, CRYPTO-2, CRYPTO-4, NET-5, EPOCH-M2, CPH-8 |
| 3 | **Chain order trusts the block number in the header** (no `validateEnvelope`). | One block claiming blockNo = tip + 1000 freezes vibe-node's tip for days. | CDB-02, CPH-2 |
| 4 | **No body-hash or body-size check** (no BBODY, no `blockMatchesHeader`). | A peer serves a valid header with a swapped body. vibe-node stores it under the legitimate hash and never fetches the real body. | SER-3, CPH-M1, CRYPTO-7, NET-6, LTX-MISS-1 |
| 5 | **Hashes over re-encoded bytes** (header hash, TxId, signed message). | A header with a non-minimal integer encoding (the KES signature covers the canonical form) gets a different hash in vibe-node, so its successors don't link. A non-canonical transaction body gets a different TxId. | SER-1, SER-2, CPH-17, CRYPTO-5, CRYPTO-6, LTX-6, EPOCH-07, STOR-IV-5 |
| 6 | **Decoders too lenient, and sometimes too strict** (pycardano, cbor2pure semantic mode). | Trailing bytes, duplicate map keys, empty sets, a 5-element transaction, header bodies with 11 or more fields or indefinite length, and out-of-range IsValid indices are accepted. Haskell-valid transactions with a short pool-metadata hash are rejected. | LTX-3, SER-5, SER-9, SER-12, CPH-18, LTX-16, EVID-3 |
| 7 | **Chain selection is not Haskell's** (no restricted VRF tiebreak, no opcert issue-number tiebreak, no in-future check, one chain-sync peer). | Same-height blocks 10 slots apart, a same-slot re-issued opcert, a block for slot now + 120, or a peer that withholds a fork: vibe-node and Haskell pick different tips. | CDB-05, CPH-3, CDB-06, CPH-19, CDB-12, NET-7 |
| 8 | **ImmutableDB promotion by block number across forks; no validation on open.** | An ordinary slot battle writes an orphan block into the ImmutableDB and garbage collection deletes the canonical one. A `kill -9` between the chunk write and the index write corrupts every later block in that chunk. | STOR-IV-1, CDB-04, RUN-8, STOR-IV-2, RUN-4 |
| 9 | **The node-to-client stack is wire-incompatible.** | `cardano-cli query tip` and `cardano-cli transaction submit` fail at the handshake, and would fail at the framing if the handshake were fixed. Criterion 4 fails, and transaction validity cannot be compared over N2C. | N2C-01 … N2C-13, LTM-CODEC, N2C-SUBMIT-CODEC, EVID-1, EVID-2 |
| 10 | **Plutus phase 2 absent** (not wired; `is_valid = false` skips collateral; PV11 builtins missing; wrong semantics variants). | A failing script marked `is_valid = true` is accepted. A transaction marked `is_valid = false` leaves its collateral unspent, so later spends split the ledgers. A V3 script that returns something other than unit is accepted. | PLU-1, PLU-M1, LTX-5, PLU-M2, PLU-2 … PLU-11 |

Close behind, and also critical:

- single-era time and epoch arithmetic, which breaks preprod and mainnet (CPH-6, BHFC-3, RUN-6);
- a Conway devnet started from genesis uses a 3k/f nonce window where Haskell uses 4k/f (CPH-11);
- the mux never splits messages into SDUs, so any message over 65,535 bytes kills the connection (NET-2);
- inbound tx-submission never acknowledges txids, which makes Haskell tear down the connection (NET-3);
- duplicate protocol servers on the chain-sync peer's connection (NET-1);
- OpenSSL Ed25519 accepts small-order keys and points that libsodium rejects (CRYPTO-3);
- no withdrawal, balance or treasury checks (EPOCH-02);
- protocol parameters and governance are frozen (EPOCH-01).

## Findings by subsystem

The 289 findings, grouped by the 14 subsystem reviews. Counts are by verified severity. Every row is listed in [Full findings](#full-findings).

| § | Subsystem | Findings | Critical | High | Medium | Low |
|---|---|---|---|---|---|---|
| 3.1 | storage-immutable-volatile | 20 | 4 | 7 | 7 | 2 |
| 3.2 | chaindb-chainsel-ledgerdb | 22 | 7 | 10 | 3 | 2 |
| 3.3 | consensus-praos-hfc | 24 | 11 | 7 | 4 | 2 |
| 3.4 | ledger-tx-rules | 21 | 8 | 10 | 3 | 0 |
| 3.5 | ledger-epoch-rules | 25 | 6 | 13 | 5 | 1 |
| 3.6 | serialization-hashing | 18 | 8 | 5 | 3 | 2 |
| 3.7 | network-n2n | 21 | 8 | 6 | 4 | 3 |
| 3.8 | network-n2c | 19 | 11 | 3 | 2 | 3 |
| 3.9 | mempool-forging-kernel | 21 | 7 | 10 | 3 | 1 |
| 3.10 | node-runtime-recovery | 21 | 6 | 10 | 4 | 1 |
| 3.11 | crypto-primitives | 20 | 9 | 6 | 3 | 2 |
| 3.12 | plutus-evaluation | 19 | 14 | 1 | 4 | 0 |
| 3.13 | byron-genesis-era-transitions | 18 | 8 | 6 | 3 | 1 |
| 3.14 | conformance-evidence-devnet | 20 | 5 | 9 | 5 | 1 |
| | **Total** | **289** | **112** | **103** | **53** | **21** |

### Repair status

The repair is organised by system, not by review subsystem. Every finding, including the LIVE live-sync findings, is mapped to exactly one owner in the rework plan: a rework module, or the upgrade-track, NEW or DEFER-LOW lists. The table below is generated from the per-module status files at site build time. The per-module view, with the findings each module closes, is in the [rework plan](rework-plan.md).

<!-- m7:summary-table -->

## Don't half-enable validation

Disagreement with Haskell runs in both directions. Today vibe-node *accepts* what Haskell rejects. If we switched on the existing rule helpers before the strict decoders and the ported Conway rules are in place, it would start *rejecting* what Haskell accepts (for example, EVID-3 shows pycardano rejecting Haskell-valid transactions). Both are failures, and a half-validating node is harder to reason about than one that validates nothing.

So the rework follows one rule:

- **Until checkpoint C2, the node never rejects a block, header or transaction on ledger or header grounds**, and no partial rule set is turned on. Removing the old validation hook and the permissive flag early changes nothing, because that hook never rejected anything.
- **Validation goes live all at once, at checkpoint C2**, through one train of cutover PRs merged back to back: the block path (ChainSel, LedgerDB and header validation), the transaction path (mempool `applyTx`), the network wiring, the outbound relay, and then chain-sync client header validation.
- **The train merges only after its prerequisites are merged and verified against Haskell**: strict decoders and original-bytes hashing checked over the full preview history; every ledger rule on the path passing its oracle differential, including at least 10,000 transactions at protocol versions 10 and 11 with script transactions and byte-identical `ApplyTxError`s; the Plutus 1.71 conformance corpus with zero skips; header validation replaying at least three recent preview epochs and preprod with zero rejections; Haskell storage-model traces replaying identically through the new ChainDB; mempool timeout semantics; the network modules verified against Haskell peers; and the timing gate (validation must be fast enough that the mempool's time limits don't turn speed into a validity difference).
- **Forging waits for validation.** No forging until `validateFork` is live, so an invalid own block is never served, and the forging leadership schedule must equal `cardano-cli query leadership-schedule` over at least two epochs.
- **The only allowed early rejections are at decode time**, and only when the same PR shows, with a golden or oracle case, that Haskell 11.2.4 rejects the same bytes at decode time in the same way.

```mermaid
flowchart LR
  A["Today<br/>accepts almost everything"] --> B["Wave work<br/>strict decoders, ledger rules, header validation,<br/>storage, Plutus built and verified offline<br/>(node still never rejects)"]
  B --> C["Checkpoint C2<br/>all validation goes live in one train"]
  C --> D["Validation-on soak"]
```

The full gate, module by module, is in the [rework plan](rework-plan.md).

## Remediation summary

The review proposed a remediation order. The [rework plan](rework-plan.md) turned it into per-system modules, waves and checkpoints, and supersedes the review's proposed branch names and week-by-week schedule. What carried over:

**Ground rules.**

- One branch per module. Modules land through one integration PR per lane group per wave (see the [rework plan](rework-plan.md), rule 4).
- Every module ends with a test against Haskell (golden bytes, Haskell vectors or a live 11.2.4 oracle), never a self round-trip.
- Port small leaf functions verbatim first: `comparePraos`, `validateEnvelope`, `checkLeaderNatValue`, the BBODY body hash, `InFutureCheck`, `evalTimelock`. They mirror Haskell exactly and carry over unchanged into the restructured code.
- Don't half-enable validation (above).

**Rewrite, patch or keep.**

| Component | Decision | Why |
|---|---|---|
| ImmutableDB | Rewrite, mirroring the Haskell format, chunk layout, indices, validation, parser and iterator | Format, chunk size, index semantics and validation all differ. The Haskell format also lets a Mithril snapshot be opened in place. |
| VolatileDB | Rewrite (`blocks-N.dat`, synchronous `putBlock`, file-granular GC) | The durability model is inverted and block bytes live in RAM. |
| LedgerDB | Rewrite as V2 InMemory: LedgerSeq of ExtLedgerState with tables, forkers, slot-named snapshots, replay | Three disjoint states can't be patched into a forker model. |
| ChainDB / ChainSel | Rewrite (queue runner, candidates, Paths, Diff, `validateCandidate`, `switchTo`, InvalidBlocks, initial chain selection) | Validation, ChainDiff and atomic switching are missing. |
| Background, Follower, Iterator | Rewrite (port) | Promotion works on the wrong object; the fragment-only design can't serve ImmutableDB ranges. |
| Praos nonce algebra | Patch | Matches Haskell; add the missing PraosState fields, the per-era window, EpochInfo, and move it into HeaderState. |
| Header validation, chain order, `checkLeaderNatValue` | Rewrite (ports) | The existing module is dead and wrong. |
| VRF primitive, Sum6KES, OCert signable bytes | Keep; move KES-leaf and OCert verification onto libsodium | Equivalent; CRYPTO-3 is the only defect. |
| HFC History/Summary and era index | Rewrite (new) | Needed on every network except preview, and for the N2C GetInterpreter query. |
| Mux | Patch (egress SDU splitting, byte-bounded ingress, per-state limits) | The header codec is already equivalent. |
| N2N codecs | Keep/patch; rewrite the client and server logic | Tags are equivalent; the protocol logic is not. |
| N2C codecs | Rewrite from the CDDL and golden files | Wire-incompatible. |
| Mempool, forge | Rewrite (port `Mempool.Impl`, `Forge.hs`, HotKey) | Not ported. |
| Plutus evaluator | Rewrite: replace `vendor/uplc` with a plutus-1.71-structured evaluator | Needed for the semantics variants and costing. |
| TPraos, PBFT, Byron ledger, era translations | Defer | Needed only for sync from genesis; a Mithril start is allowed by criterion 1. |

**Order and scope.** The Haskell oracle harness comes first, because it is the verification layer for everything else. Then the strict binary layer, crypto, HFC time, the first half of chain storage (ImmutableDB/VolatileDB), the ledger state and Conway rules, and Praos header validation. The keystone is the **second half of chain storage** (LedgerDB V2 plus ChainDB/ChainSel): Haskell's ChainSel is defined in terms of `validateFork` over ExtLedgerState, so porting it before the ledger state and header validation exist would rebuild today's unvalidated selection. Mempool, forge, network clients and N2C all depend on it. Scope cuts, each justified by Haskell's own behaviour or by the acceptance criteria: start from a Mithril snapshot; replay historical blocks with reapply-only semantics, as Haskell does; keep EBB storage semantics (the mainnet ImmutableDB contains EBBs) but defer Byron ledger validation; and start test devnets directly in Conway.

## Version tracking

The repair targets cardano-node 11.2.4. The rework plan then follows an upgrade track to the latest stable cardano-node before the claim, because Pi tests against whatever Haskell node is current at claim time.

| Item | At `20f9a80` | Repair target |
|---|---|---|
| Vendored submodules | cardano-node 10.6.2, ouroboros-consensus peras-staging-2025-11, plutus 1.58.0.0+78, formal-ledger-specs conway-v1.0 | The 11.2.4 pins above (vendor bump, module m7.0.1), and the spec-consultation database re-ingested at `release_tag = 11.2.4` |
| N2N versions | V14/V15 (equivalent) | V14, V15. **V16 is not offered**: it is experimental in 11.2 and means something different in 11.3. |
| N2C versions | V16–V20, no bit 15 | **V23 only** (bit 15 set, so 32791 on the wire), mapped to CardanoNodeToClientVersion19 |
| Header protocol version | (11,0) | (11,6); (12,0) only with experimental hard forks |
| Ledger snapshot | ad-hoc positional decode | Encoding v1 (V2 LedgerDB: state + tables + meta); v2 (11.3) fails loudly until supported |
| Conway ledger | none live | conway 1.24.0.2 semantics, including `oldPopulateVRFKeyHashes` at PV11 |
| Plutus | uplc, roughly variant C; plutus 1.58 test corpus | plutus 1.71 (variants A–G, batch 6 builtins at PV11) |
| PV12 / Dijkstra | absent (crashes on era 8) | Era slot and tag exist; a PV12 transition stops the node with a clear error |
| Devnet images | cardano-node 10.4.1, `:latest` | 11.2.4 pinned by digest, experimental hard forks off |
| 11.3.0 | — | Watch list. Main risks: snapshot format v2, Conway 1.25 rule changes, N2C V24, header protocol version 11.7, config format 4. |

## Full findings

Every finding from the review, grouped by subsystem. Expand a section to see its rows.

- **Sev** is the *verified* severity: crit, high, med or low. An arrow marks a severity the verifier raised (↑) or lowered (↓).
- **Verdict**: conf = confirmed; part = partially confirmed (the claim held after a correction); vfy = found by the verifier; unv = unverifiable.
- **Kind**: behavioral, structural, missing, extra (code that should not exist) or outdated (behind the 11.2.4 target).
- **Fix (size)** is the review's proposed remediation, sized S, M, L or XL. The module that actually closes each finding is listed in the [rework plan](rework-plan.md).
- Two subsystems both numbered some findings `MISS-n`. They are renamed **LTX-MISS-n** (ledger-tx-rules) and **EVID-MISS-n** (conformance-evidence-devnet).
- References use the prefixes defined in [How to read the references](#how-to-read-the-references). Haskell line numbers are at the pinned tags; vibe-node line numbers are at commit `20f9a80`.

??? note "3.1 storage-immutable-volatile (20: 4 crit · 7 high · 7 med · 2 low)"

    | ID | Sev | Verdict | Kind | Finding | How it shows | Haskell 11.2.4 | vibe-node (20f9a80) | Fix (size) |
    |---|---|---|---|---|---|---|---|---|
    | STOR-IV-1 | crit | conf | behavioral | copyToImmutableDB replaced by a blockNo scan of VolatileDB; fork blocks reach ImmutableDB, errors swallowed, promotion can stall | A height battle k blocks deep appends the losing-fork block, or AppendBlockNotNewerThanTip is swallowed and the immutable tip freezes. advance_immutable is dead code. | CS/ChainDB/Impl/Background.hs:161-230 | VC/storage/chaindb.py:1582-1622; VC/storage/immutable.py:432-434 | Port copyToImmutableDB from cdbChain; let exceptions propagate (M) |
    | STOR-IV-2 | crit | conf | missing | ImmutableDB never validated on open; a crash between chunk and index writes desyncs the append offset | kill -9 between the chunk write and the secondary-index write → every later block in that chunk is indexed at the wrong bytes → corrupt blocks served | CS/ImmutableDB/Impl/Validation.hs:137-180,271-312,395-470; Impl.hs:178,272 | VC/storage/immutable.py:181,220-271,441-475,825-883 | Port Validation.hs and Parser.hs (CRC, truncate, rebuild indices) (L) |
    | STOR-IV-4 | crit↑ | part | missing | EBBs and Byron not modelled (CompareTip, reserved relative slot, BlockOrEBB, Byron hash) | Mithril mainnet import stores an EBB's EpochNo as a slot and corrupts chunk 0. The blockNo estimate counts EBBs, so mainnet Mithril sync ignores real blocks (by code reading, not run). | CS/ImmutableDB/API.hs:318-334; Chunks/Layout.hs:193-214; Block/EBB.hs:28 | VC/sync/mithril.py:207-231,1624-1663; VC/storage/chaindb.py:1670-1673,686-690 | BlockOrEBB throughout; EBB at relative slot 0; Byron wrapped hash (M) |
    | STOR-IV-5 | crit | conf | behavioral | Header hash and served header bytes come from a cbor2 re-encoding, not sliced original bytes | A non-canonically encoded header (e.g. a non-minimal int) gets a different vibe hash; successors don't link. Remains PLAUSIBLE until a crafted-header test is run. | L/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs:144,172-175,207-243; CS/Common.hs:77-89 | VC/node/peer_manager.py:1197-1201; VC/serialization/block.py:401-403,458-467; VC/storage/chaindb.py:1374-1402 | BinaryBlockInfo slicing; hash the original slice (M) |
    | STOR-IV-3 | high | conf | structural | ImmutableDB on-disk format, chunking and indices invented | Haskell tools and Mithril DBs can't be opened in place; ~25 GB copied on every bootstrap | CS/ImmutableDB/Impl.hs:59-83; CC/shelley/Ouroboros/Consensus/Shelley/Node/Common.hs:100-110; Index/Secondary.hs:97-104 | VC/storage/immutable.py:89-99,139-214; VC/node/run.py:361-364 | Adopt the exact Haskell format, chunk = 10k (L) |
    | STOR-IV-6 | high | conf | structural | Unbounded in-memory hash→entry index for every immutable block | RSS grows linearly; estimated ~1 GB preview / ~3 GB mainnet (not measured) | CS/ImmutableDB/Impl.hs:180-193; Impl/Index/Cache.hs:104-112 | VC/storage/immutable.py:164-165,241-260 | RealPoint API + LRU chunk-index cache (M) |
    | STOR-IV-7 | high | part | structural | VolatileDB keeps block bytes in RAM; writes are async in batches of 50 | SIGKILL loses up to 49 adopted blocks. ~190 MB of RAM on mainnet. (Haskell doesn't fsync either; the gap is the bytes held only in process memory.) | CS/VolatileDB/Impl.hs:47-58,376-437 | VC/storage/volatile.py:85-86,102-133,278-288,513-517 | Synchronous putBlock before ChainSel; index only in RAM (M) |
    | STOR-IV-8 | high | conf | behavioral | Initial chain selection doesn't anchor at the ImmutableDB tip when VolatileDB is empty | Restart with an empty VolatileDB → tip None → Mithril re-import raises → node runs from Origin | CS/ChainDB/Impl/ChainSel.hs:155-175; CS/ImmutableDB/API.hs:276-282 | VC/storage/chaindb.py:364-379; VC/node/run.py:391-414 | Tip with blockNo; always anchor at getTipAnchor (M) |
    | STOR-IV-10 | high | conf | missing | ChainDB can't stream from ImmutableDB (follower and block-fetch stop at the boundary) | A fresh Haskell peer can't sync from vibe. An unknown intersection gets IntersectFound(Origin) instead of IntersectNotFound. | CS/ChainDB/Impl/Follower.hs:197-287; C/MiniProtocol/ChainSync/Server.hs:162-166 | VC/storage/chain_follower.py:82-160; VC/storage/chaindb.py:1243-1275 | ImmutableDB stream + FollowerInImmutableDB + Iterator (L) |
    | STOR-IV-11 | high | conf | behavioral | ImmutableDB iterators load the whole range into memory | Nonce bootstrap with no *.chunk files materialises every block (~25 GB on preview); the replay list grows over the soak | CS/ImmutableDB/Impl/Iterator.hs:119-134,281-334 | VC/storage/immutable.py:617-673,902-923; VC/sync/mithril.py:926-931 | Lazy per-chunk streaming iterator (S-M) |
    | STOR-IV-M1 | high | vfy | behavioral | Initial chain selection is a greedy successor-by-slot walk | Restart with a fork in VolatileDB → vibe picks the later-slot sibling and lands on a shorter tip than Haskell | CS/ChainDB/Impl/ChainSel.hs:155-175 | VC/storage/chaindb.py:376-486 | Port maximalCandidates + chainSelection' (M) |
    | STOR-IV-9 | med | conf | structural | VolatileDB file structure and GC semantics diverge (per-block files, <=, no delay, no truncation) | Blocks vanish right at promotion; corrupt files are re-parsed on every start | CS/VolatileDB/Impl.hs:186,440-545; Impl/FileInfo.hs:89-102; ChainDB/Impl/Args.hs:130-131 | VC/storage/volatile.py:359-383,405-460 | blocks-N.dat, file GC with <, 60 s delay (M) |
    | STOR-IV-12 | med | conf | missing | No DB lock, protocolMagicId marker or clean-shutdown marker | Two processes or a wrong-network DB go undetected; no ValidateAll after power loss | DIFF/Node.hs:482,516-522,822-848; DIFF/Node/DbLock.hs:24-38 | VC/node/run.py:354-379,1027-1059 | Port DbLock, DbMarker, clean marker (S) |
    | STOR-IV-13 | med | part | behavioral | Mithril import copies and re-encodes without CRC or hash checks; state kept in function attributes | A corrupt snapshot chunk is imported silently. (The hard-coded 21600 is in dead code.) | CS/ImmutableDB/Impl/Validation.hs:395-470 | VC/sync/mithril.py:211-215,1800-1840 | Open the snapshot in place (STOR-IV-3) or CRC-check (S) |
    | STOR-IV-14 | med | conf | behavioral | Append and lookup re-read whole primary-index files | Sync throughput degrades as a chunk fills | CS/ImmutableDB/Impl.hs:557-603 | VC/storage/immutable.py:290-342,457-458,510-549 | OpenState handles + seek (S) |
    | STOR-IV-M2 | med | vfy | behavioral | Byron era tags swapped (0=main/1=EBB vs Haskell 0=EBB/1=main) | Every Byron block is classified as the wrong kind | CC/byron/Ouroboros/Consensus/Byron/Ledger/Serialisation.hs:172-187 | VC/serialization/block.py:32-33 | Swap the tags; port Byron serialisation (S) |
    | STOR-IV-M3 | med | vfy | behavioral | VolatileDB GC races the background writer; deleted blocks reappear | Stale or fork blocks reload on restart | CS/VolatileDB/Impl.hs:395-437,500-505 | VC/storage/volatile.py:278-288,466-526 | Synchronous writes (S) |
    | STOR-IV-M4 | med | vfy | behavioral | set_immutable_tip adds a fragment entry with empty header_cbor, which gets served | After Mithril import a client receives MsgRollForward with an empty header → Haskell disconnects | C/MiniProtocol/ChainSync/Server.hs:162-166 | VC/storage/chaindb.py:1686-1697; VC/network/chainsync_protocol.py:874 | Make the immutable tip the fragment anchor (S) |
    | STOR-IV-15 | low | conf | extra | Dead or misleading storage code (recovery.py, validate_and_recover, delete_after, advance_immutable, VolatilePruner) | Not observable; misleads reviewers | CS/LedgerDB/Snapshots.hs:463-496 | VC/storage/recovery.py:1-405; VC/node/resource_limits.py:226-249 | Delete (S) |
    | STOR-IV-16 | low | conf | structural | API surface differs (no BlockComponent, Genesis = 32 zero bytes, put() bypasses indices) | get(key) silently falls back to slot lookup when the hash is unknown | CS/ImmutableDB/API.hs:134-140,435-456; CS/VolatileDB/Impl.hs:286-312 | VC/storage/immutable.py:477-496; VC/storage/volatile.py:189-202 | ChainHash type + getBlockComponent (S-M) |

??? note "3.2 chaindb-chainsel-ledgerdb (22: 7 crit · 10 high · 3 med · 2 low)"

    | ID | Sev | Verdict | Kind | Finding | How it shows | Haskell 11.2.4 | vibe-node (20f9a80) | Fix (size) |
    |---|---|---|---|---|---|---|---|---|
    | CDB-01 | crit | conf | missing | ChainSel never validates candidates (no ExtLedgerState apply, header checks or tx checks) | Bad KES, bad VRF, body-hash mismatch or a short-signature tx → vibe adopts and serves the block; Haskell rejects. No body-hash check anywhere. | CS/ChainDB/Impl/ChainSel.hs:1115-1188,1292-1345; CS/LedgerDB/Forker.hs:299-341,424-474 | VC/storage/chaindb.py:658-1042; VC/consensus/hfc.py:529-530 | ExtLedgerState + validateFork + chainSelection loop (XL) |
    | CDB-02 | crit | conf | missing | Chain order trusts the header-claimed blockNo; no envelope checks | One header with blockNo = tip+1000 → vibe stuck on it; Haskell: UnexpectedBlockNo | C/HeaderValidation.hs:368-397 | VC/storage/chaindb.py:735-766,1301-1320 | Envelope guard now (S); validateEnvelope port |
    | CDB-03 | crit | conf | structural | Three disjoint ledger states updated in arrival order; UTxO never rolled back | After a fork switch, orphan outputs remain → mempool, LSQ and validity diverge | CS/LedgerDB/V2/LedgerSeq.hs:161-186,469-500; ChainSel.hs:921-933 | VC/node/ledger_updater.py:24-44,499-607; VC/storage/ledger.py:343-372 | Single ExtLedgerState LedgerSeq (XL) |
    | CDB-04 | crit | conf | behavioral | copyToImmutableDB picks blocks by blockNo across forks; GC deletes canonical blocks | A slot battle puts an orphan in ImmutableDB → permanent divergence or a disconnected immutable chain | CS/ChainDB/Impl/Background.hs:161-235 | VC/storage/chaindb.py:1584-1622; VC/storage/volatile.py:374 | Promote from the fragment; delayed GC with < (M) |
    | CDB-05 | crit | conf | behavioral | Praos chain order incomplete: no restricted VRF (5 slots), no issueNo, wrong TPraos VRF | Same-height blocks 10 slots apart, or a same-slot re-issued opcert → different tip | Prot/Praos/Common.hs:83-168; CC/shelley/Ouroboros/Consensus/Shelley/Ledger/Config.hs:87-93 | VC/storage/chaindb.py:744-759,1317-1325; VC/serialization/block.py:205-212 | Port comparePraos verbatim (S/M) |
    | CDB-06 | crit | conf | missing | No InFutureCheck / clock skew | A block for slot now+120 is adopted immediately | C/MiniProtocol/ChainSync/Client/InFutureCheck.hs:79-207 | VC/node/peer_manager.py:975-1281 | Port InFutureCheck (M) |
    | CDB-07 | crit | conf | structural | LedgerDB persistence not anchored to a chain point; no replay | After a crash the restored UTxO is stale or the wrong file (lexicographic pick); rollback after boot fails | CS/LedgerDB/Snapshots.hs:166-184,420-436,532-566; LedgerDB/API.hs:532-707 | VC/node/run.py:96-123,482-493,553-670; VC/storage/ledger.py:482-549 | V2 InMemory snapshots + initialize/replay (L) |
    | CDB-08 | high | conf | structural | ChainDiff construction deviates (gap-fill extends only the tip; anchor intersection ignored) | B2, B3 arrive before B1 → the nonce misses B1/B2 VRF → epoch nonce diverges | CS/ChainDB/Impl/ChainSel.hs:707-785,884-960; Paths.hs:73-120 | VC/storage/chaindb.py:868-887,1470-1503 | Port Diff + Paths (L; S stopgap) |
    | CDB-09 | high | conf | behavioral | Startup selection: no tip when empty/disconnected, greedy, no validation | Restart lands on a shorter tip than Haskell, or no tip | CS/ChainDB/Impl/ChainSel.hs:146-207 | VC/storage/chaindb.py:364-370,416-486 | Port initialChainSelection (M) |
    | CDB-10 | high | conf | structural | Followers and iterators serve only the k-block fragment | IntersectFound(Origin) then a non-genesis header → Haskell disconnects. Ranges are truncated. | CS/ChainDB/Impl/Follower.hs:444-565; Iterator.hs:192-330 | VC/storage/chain_follower.py:82-145; VC/storage/chaindb.py:1246-1275 | Port Follower + Iterator (M) |
    | CDB-11 | high | part | missing | No InvalidBlocks, isMember short-circuit or punishment; duplicates re-applied | A re-queued range re-applies the block → double-counted UTxO and stake (duplicates come from range re-queue, not from multiple chain-sync peers) | CS/ChainDB/Impl/ChainSel.hs:433-447,1321-1338 | VC/storage/chaindb.py:686-712; VC/node/ledger_updater.py:398-400 | InvalidBlocks + filters (M) |
    | CDB-12 | high | conf | structural | ChainSel fed by a single chain-sync peer | A first peer on a shorter or withholding fork → vibe never sees the longer chain | DIFF/NodeKernel.hs:309-364; N/ouroboros-network/lib/Ouroboros/Network/BlockFetch/Decision.hs:251-311 | VC/node/peer_manager.py:466-483,840-860 | Per-peer ChainSync + fetch decision (L) |
    | CDB-13 | high | conf | behavioral | VolatileDB durability lags ChainSel; full bytes held in RAM | Power loss drops up to 49 adopted (even self-forged) blocks | CS/ChainDB/Impl/ChainSel.hs:450-457; CS/VolatileDB/Impl.hs:376-397 | VC/storage/volatile.py:86,102-140,265-290 | Synchronous putBlock (M) |
    | CDB-15 | high↑ | conf | structural | ChainDepState incomplete (no lastSlot, OCertCounters, previousEpochNonce); epoch = slot//len | Wrong epoch boundaries on mainnet/preprod; counters not rolled back | Prot/Praos.hs:270-287,442-523 | VC/consensus/praos_state.py:87-126,436-447; VC/storage/ledger_seq.py:203-214 | Full PraosState in HeaderState + EpochInfo (M) |
    | CDB-16 | high | conf | outdated | Mithril ledger-snapshot ingestion is positional, v1-only, ignores `tables` | Pre-anchor UTxO never loaded; 11.3 v2 snapshots break silently | CS/LedgerDB/Snapshots.hs:463-496; CS/LedgerDB/V2/InMemory.hs:162-163; 11.3.0 consensus change notes (review notes) | VC/sync/mithril.py:1298-1324,1402-1420,1485-1497 | Typed ExtLedgerState + tables decoder (L) |
    | CDB-M1 | high | vfy | behavioral | VRF tiebreak data lost on restart (restored BlockInfo has no vrf_output) | After restart vibe skips the VRF tiebreak, and any fork through a restored block aborts | CC/shelley/Ouroboros/Consensus/Shelley/Ledger/Protocol.hs:34-41 | VC/storage/chaindb.py:325-336,511-515,749,811-834 | Derive chain-order view from the header (S) |
    | CDB-M2 | high | vfy | behavioral | A fork switch past the LedgerSeq window still adopts the tip using the old fork's PraosState | Nonce poisoning persisted to cache; Haskell ValidateExceededRollBack | CS/LedgerDB/Forker.hs:178-188,341; ChainSel.hs:1313 | VC/storage/chaindb.py:807-866,910-929 | Treat as ExceededRollback (S) |
    | CDB-14 | med | conf | behavioral | Selection switch not atomic; every follower rolled back | Spurious MsgRollBackward to peers | CS/ChainDB/Impl/ChainSel.hs:921-960; Follower.hs:543-565 | VC/storage/chaindb.py:789-834,910-975; VC/storage/chain_follower.py:60-80 | Atomic publish; isOnOldSuffix (M) |
    | CDB-17 | med | conf | behavioral | LSQ acquires only the tip, using the live mutable LedgerDB | SpecificPoint inside k → PointNotOnChain; inconsistent results across queries | C/MiniProtocol/LocalStateQuery/Server.hs:47-71 | VC/network/local_statequery_protocol.py:546-579 | Read-only forker (M) |
    | CDB-18 | med | part | behavioral | Immutable-tip blockNo estimated from index count | Wrong olderThanImmTip filter on EBB chains (magnitude unverified) | CS/ChainDB/Impl.hs:167-170; ChainSel.hs:572-584 | VC/storage/chaindb.py:1667-1680,686-702 | Read from the tip header (S) |
    | CDB-19 | low | conf | extra | Duplicate dead chain_selection.py gives false assurance | Tests pass on unused code | Prot/Praos/Common.hs:266-269 | VC/consensus/chain_selection.py:96-228 | Delete; use one comparePraos (S) |
    | CDB-M3 | low | vfy | behavioral | VolatileDB GC can resurrect stale blocks | Orphan files reload on restart | CS/VolatileDB/Impl.hs:453-488 | VC/storage/volatile.py:258-268,474-512 | Synchronous writes (S) |

??? note "3.3 consensus-praos-hfc (24: 11 crit · 7 high · 4 med · 2 low)"

    | ID | Sev | Verdict | Kind | Finding | How it shows | Haskell 11.2.4 | vibe-node (20f9a80) | Fix (size) |
    |---|---|---|---|---|---|---|---|---|
    | CPH-1 | crit | conf | missing | No Praos header validation on the live path (VRF proof/key hash, leader, KES, cold sig, counters) | Truncated KES sig, fake VRF output or counter +2 → adopted, and the nonce is poisoned | Prot/Praos.hs:479-494,584-671; C/HeaderValidation.hs:514-534 | VC/node/peer_manager.py:1024-1048,1196-1283; VC/consensus/praos.py:159-204; VC/consensus/header_validation.py:286-319 | Haskell-shaped validate_header wired into ChainSync and ChainSel (XL) |
    | CPH-2 | crit | conf | missing | No envelope validation; ChainDB trusts header blockNo and slot | blockNo = tip+500 → tip switch | C/HeaderValidation.hs:377-441 | VC/storage/chaindb.py:740-742,1281-1329,1452-1464 | Port validateEnvelope (M) |
    | CPH-3 | crit | conf | behavioral | Tiebreak diverges from comparePraos (restricted VRF, issueNo) | See CDB-05 | Prot/Praos/Common.hs:126-165; CC/shelley/Ouroboros/Consensus/Shelley/Ledger/Config.hs:87-93 | VC/storage/chaindb.py:741-760,1318-1325 | Port compare_praos (S-M) |
    | CPH-4 | crit | part | behavioral | HFC block-validation dispatch is a no-op; Era enums disagree (CONWAY 6 vs 7) | A short-signature tx in a block is adopted; with typed params Conway would raise 'Unrecognized era' | C/HardFork/Combinator/Ledger.hs:250-266 | VC/consensus/hfc.py:529-530,81-87,634-655; VC/serialization/block.py:34-41 | HFC applyBlock by ledger era (M/L+) |
    | CPH-5 | crit | conf | structural | No HFC state: era from the wire tag, no WrongEra, translations are stubs | A Babbage-tagged block during Conway is adopted; Haskell: WrongEra | C/HardFork/Combinator/Ledger.hs:258-263,385-404; Protocol.hs:316-335 | VC/node/peer_manager.py:1024,1196; VC/consensus/hfc.py:453-476,802-953 | HardForkState telescope (L) |
    | CPH-6 | crit | conf | structural | No HFC Summary/EpochInfo; uniform epoch and slot length | Mainnet/preprod epoch boundaries off by 172800/86400 slots; wall-clock slot wrong | C/HardFork/History/Qry.hs:606-660; Summary.hs:90-226 | VC/storage/ledger_seq.py:203; VC/consensus/praos_state.py:439; VC/node/run.py:848-854 | History.Summary + EpochInfo (M) |
    | CPH-11 | crit | conf | behavioral | Genesis/devnet path uses a 3k/f candidate window in Conway (Haskell 4k/f) | Conway-from-genesis devnet: nonce diverges from epoch 2 → VRFKeyBadProof | CC/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:635-640,739-745; L/eras/shelley/impl/src/Cardano/Ledger/Shelley/StabilityWindow.hs:14-32 | VC/storage/chaindb.py:228-250; VC/consensus/praos_state.py:296-320 | Per-era window via Fraction (S) |
    | CPH-15 | crit↑ | conf | behavioral | PV semantics: no ObsoleteNode on ledger PV, no HeaderProtVerTooHigh, no header/body size checks; forge PV 11.0 | A block over maxBlockBodySize (consistent header) → vibe adopts, Haskell rejects in the envelope | CC/shelley/Ouroboros/Consensus/Shelley/Protocol/EnvelopeChecks.hs:77-91; L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Bbody.hs:310-329 | VC/consensus/header_validation.py:127-128,344-353; VC/forge/block.py:53-57 | envelopeCheck per protocol + sizes (S) |
    | CPH-17 | crit↑ | conf | behavioral | Block hash and prev-hash linkage from a re-encoded header | Non-minimal int header (KES signs the canonical body) → vibe hash differs → persistent tip split | L/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs:120-122,170-173,255-258 | VC/serialization/block.py:457-467; VC/node/peer_manager.py:1027,1201 | Hash the sliced original bytes (S-M) |
    | CPH-18 | crit↑ | conf | behavioral | Header decoders looser (≥10, 14-field inline layout, indefinite lists) | Extra field, inline layout or indefinite-length Conway header body → vibe accepts; Haskell RecD (matchSize) rejects | L/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs:206-245; L/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Coders.hs:482; Decoder.hs:655-698 | VC/serialization/block.py:183-184,262-321 | Exact per-era decoders (S-M) |
    | CPH-M1 | crit | vfy | missing | No blockMatchesHeader / BBODY body hash and size | Valid header + substituted body → stored under the legitimate hash | N/ouroboros-network/lib/Ouroboros/Network/BlockFetch/Client.hs:252-261; L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Bbody.hs:255-292 | VC/node/peer_manager.py:1024-1048,1196-1271 | Body hash and size check (S-M) |
    | CPH-7 | high | conf | behavioral | Sigma diverges from PoolDistr (denominator, float, zero-delegator pools, oracle, kept sigma) | Understated or inflated sigma → missed slots or VRFLeaderValueTooBig | L/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:224-228,316-322,647-667; Prot/Praos.hs:558-561 | VC/consensus/snap.py:149-155,231-242; VC/node/kernel.py:306-338; VC/node/forge_loop.py:340-342 | Port calculatePoolDistr with Fraction (M) |
    | CPH-8 | high | conf | structural | OCert counters not part of ChainDepState; n ≤ m+1 missing | Counter jump +2 or regression → accepted | Prot/Praos.hs:272,522-523,648-671 | VC/consensus/praos_state.py:87-134; VC/node/ledger_updater.py:265-345,476-486; VC/crypto/ocert.py:269-286 | ocert_counters in PraosState (M) |
    | CPH-9 | high | conf | missing | TPraos not implemented (nonce derivation, extraEntropy, overlay, leader VRF) | Genesis sync: wrong epoch nonces from the first Shelley block | L/libs/cardano-protocol/src/Cardano/Protocol/TPraos/BlockHeader.hs:341-406,468-469; L/libs/cardano-protocol-tpraos/src/Cardano/Protocol/TPraos/Rules/{Overlay.hs:177-267,Tickn.hs:73-80} | VC/consensus/praos_state.py:426; VC/storage/ledger_seq.py:214 | TPraos protocol module (L) |
    | CPH-10 | high | conf | structural | Mithril bootstrap recomputes ChainDepState instead of reading HeaderState | Nonce correct only if the heuristics match; decode-skip path; no extraEntropy | C/Ledger/Extended.hs:120-122,411-470; Prot/Praos.hs:298-337 | VC/sync/mithril.py:613-876,879-1150; VC/node/run.py:420-455,536-592 | Decode HeaderState from the snapshot (M) |
    | CPH-12 | high | conf | structural | No ledger-view forecasting; global TVars | Fork across an epoch is validated or forged with the wrong stake and nonce | C/MiniProtocol/ChainSync/Client.hs:1733-1737,1872-1876; DIFF/NodeKernel/Forge.hs:327-352 | VC/node/kernel.py:378-470; VC/node/forge_loop.py:323-353 | PraosLedgerView + forecast (L) |
    | CPH-19 | high | conf | missing | No header in-future check | Far-future block adopted; Haskell FarFutureHeaderException | C/MiniProtocol/ChainSync/Client/InFutureCheck.hs:115-168 | VC/node/peer_manager.py:1196-1283 | HeaderInFutureCheck (S) |
    | CPH-M2 | high | vfy | missing | No Byron/PBFT; Byron fallback misreads header fields | Genesis sync: block_number = protocol magic | C/Protocol/PBFT.hs:359-388 | VC/serialization/block.py:365-382; VC/node/peer_manager.py:1206-1217 | Reject loudly now; PBFT later (L) |
    | CPH-13 | med | conf | behavioral | Forge loop doesn't tick ChainDepState; skips new-epoch slots | No forging until another block lands in the new epoch | DIFF/NodeKernel/Forge.hs:358-400; Prot/Praos.hs:458-468 | VC/node/forge_loop.py:289-337 | tick_praos_state in the forge (S) |
    | CPH-14 | med | conf | behavioral | HotKey: forges before KES start and past maxKESEvo; exits on expiry | Blocks at KES periods 62–63 rejected by Haskell (KESAfterEnd) | Prot/Praos.hs:636-637,697-717; Prot/Ledger/HotKey.hs:61-117 | VC/node/forge_loop.py:150-167,252-270; VC/crypto/kes.py:472-494 | HotKey port (S) |
    | CPH-16 | med | conf | behavioral | Leader arithmetic: Decimal + float vs FixedPoint/Rational; f=1 raises | activeSlotsCoeff=1 devnet crashes the forge and validation paths | L/libs/cardano-protocol/src/Cardano/Protocol/TPraos/BlockHeader.hs:377-406; L/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:266-276,742-755 | VC/crypto/vrf.py:283-383 | Port checkLeaderNatValue (S-M) |
    | CPH-20 | med↓ | part | outdated | Not ready for Dijkstra/PV12 or 11.3 Praos2 | Era tag 8 → ValueError → sync stops (speculative during the test window) | CC/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Block.hs:31,44; CN@11.3.0/cardano-node/ChangeLog.md:3-95 | VC/serialization/block.py:27-41; VC/consensus/hfc.py:71-112 | Dijkstra era slot after the HFC (L) |
    | CPH-21 | low | conf | extra | Dead or duplicate consensus modules (second PraosState, wrong evolve_nonce, slot-keyed checkpoints) | Tests pass on dead code | Prot/Praos.hs:442-469; C/HeaderValidation.hs:429-441 | VC/consensus/praos.py:125-228; VC/consensus/nonce.py:207-244; VC/consensus/header_validation.py:366-414 | Delete; keep StakeSnapshot (S) |
    | CPH-22 | low | conf | structural | PraosState shape (no LastSlot/PreviousEpochNonce; NeutralNonce = zeros) | Mostly not observable | Prot/Praos.hs:270-287; L/libs/cardano-protocol/src/Cardano/Protocol/Praos/VRF.hs:64-78 | VC/consensus/praos_state.py:49-134; VC/forge/leader.py:109-130 | Exact 8 fields + CBOR layout (S) |

??? note "3.4 ledger-tx-rules (21: 8 crit · 10 high · 3 med)"

    | ID | Sev | Verdict | Kind | Finding | How it shows | Haskell 11.2.4 | vibe-node (20f9a80) | Fix (size) |
    |---|---|---|---|---|---|---|---|---|
    | LTX-1 | crit | conf | missing | Block tx validity never checked (validate_block returns []; inline path skips; ChainDB has none) | Block containing an invalid tx → vibe adopts, Haskell rejects → tip split | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Ledgers.hs:209-221; L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Ledger.hs:365-443 | VC/consensus/hfc.py:526-530; VC/node/peer_manager.py:975-1050,1218-1254 | Ledger application inside ChainSel (XL) |
    | LTX-3 | crit | conf | behavioral | Short-signature-class malformed witnesses and fields accepted at decode | Probed: 63-byte sig, 31-byte vkey, 3-elem WitVKey, empty certs/withdrawals, donation 0, dup inputs, no fee, 5-elem tx all accepted | L/libs/cardano-ledger-core/src/Cardano/Ledger/Keys/WitVKey.hs:106-110; B/cardano-binary/src/Cardano/Binary/FixedSizeCodec.hs:51-52; L/eras/conway/impl/src/Cardano/Ledger/Conway/TxBody.hs:183-269 | VC/mempool/validator.py:117; VC/serialization/transaction.py:162-201 | Era-indexed strict decoders (L) |
    | LTX-4 | crit | conf | structural | UTxO stores coin only (no multi-asset, datum, script ref or bytes) | LSQ GetUTxO answers differ for any multi-asset or inline-datum output | L/eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs:678-702 | VC/storage/ledger.py:61-70,555-557; VC/node/ledger_updater.py:551-556 | Full TxOut (compact bytes) keyed by TxIn (L) |
    | LTX-5 | crit | conf | behavioral | isValid=false txs skipped instead of consuming collateral; no ValidationTagMismatch | Collateral inputs left unspent and collateral return never created → UTxO splits | L/eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/Utxo.hs:477-502; Utxos.hs:192-222 | VC/node/ledger_updater.py:513-515 | Phase2Invalid branch (M) |
    | LTX-6 | crit | conf | behavioral | Block-path TxId from a re-encoded body | Probed: indefinite-length or non-minimal-int body → wrong TxId → UTxO keyed wrong | L/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:674-675 | VC/serialization/transaction.py:132-140,288-289 | Byte-span decoder; hash the original (M) |
    | LTX-13 | crit | conf | behavioral | N2C LocalTxSubmission framing and reject encoding incompatible | cardano-cli submit [0,[era,tag24]] → vibe raises; reject reason = str(exc) | N/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalTxSubmission/Codec.hs:148-165; C/HardFork/Combinator/AcrossEras.hs:133-150 | VC/network/local_txsubmission.py:133-178,222-232; VC/node/inbound_server.py:353-360 | HFC GenTx/ApplyTxErr (M) |
    | LTX-16 | crit↑ | conf | behavioral | Block-body decoding lenient (no IsValid/aux index range; raw-dict fallback) | Out-of-range IsValid index → Haskell can't decode the block; vibe adopts it | L/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:221-247 | VC/serialization/transaction.py:268-309; VC/node/peer_manager.py:1222-1230 | Strict AlonzoBlockBody decoder (S-M) |
    | LTX-MISS-1 | crit | vfy | missing | BBODY missing: body hash/size, block ExUnits, ref-script size | Tampered body or excess ExUnits → vibe adopts | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Bbody.hs:260-294; L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Bbody.hs:107-112,330,344-360 | VC/serialization/block.py:203-204,269-270 | Port BBODY (S-M) |
    | LTX-2 | high↓ | part | behavioral | Mempool validator never gets params → no-op | Latent today, because N2C/N2N framing blocks real txs (and N2N add_tx raises TypeError); critical once those are fixed | L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Mempool.hs:106-139; C/Mempool/Update.hs:209-284 | VC/node/run.py:503-509; VC/mempool/validator.py:120-145 | Mempool InternalState + MEMPOOL→LEDGER (L) |
    | LTX-7 | high | conf | structural | No LEDGERS fold; each tx validated against the pre-block state | Intra-block spend rejected; intra-block double-spend accepted | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Ledgers.hs:209-221 | VC/consensus/hfc.py:620-653 | LEDGERS fold (M) |
    | LTX-8 | high | conf | missing | Conway LEDGER/CERTS/GOV absent; Conway validated with Babbage rules | Treasury mismatch, missing withdrawals, CERTS/GOV failures accepted | L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Ledger.hs:365-443; Gov.hs:177-230 | VC/consensus/hfc.py:634-653; VC/ledger/conway.py:1129-1215 | Conway LEDGER STS (XL) |
    | LTX-9 | high | conf | behavioral | UTXO semantics diverge (size 0, fee, min-UTxO, conservation, network, collateral) | Underpaid, oversized, wrong-network or unpaid-deposit txs accepted | L/eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/Utxo.hs:195-229,357-427; L/eras/conway/impl/src/Cardano/Ledger/Conway/UTxO.hs:107-124 | VC/consensus/hfc.py:649; VC/ledger/babbage.py:480-566 | Port babbageUtxoValidation (L) |
    | LTX-10 | high | conf | behavioral | UTXOW divergences (needed witnesses/scripts, bootstrap, metadata, integrity hash) | Cert or vote without witness accepted; valid metadata tx rejected | L/eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/Utxow.hs:352-406; L/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs:445-455 | VC/ledger/shelley.py:440-539; VC/ledger/alonzo.py:1027-1042; VC/ledger/alonzo_types.py:437-459 | Port UTXOW (L) |
    | LTX-11 | high | part | behavioral | Timelocks evaluated against the current slot, not the validity interval | RequireTimeStart with no validity_start → Haskell rejects, vibe passes | L/eras/allegra/impl/src/Cardano/Ledger/Allegra/Scripts.hs:492-521 | VC/ledger/allegra_mary.py:199-209 | Port evalTimelock (S) |
    | LTX-12 | high | conf | missing | Plutus phase-2 not wired; third-party CEK | Failing scripts treated as valid | P/plutus-ledger-api/src/PlutusLedgerApi/Common/{SerialisedScript.hs:235-278,Eval.hs:306-323} | VC/plutus/evaluate.py:140-493; VC/plutus/cost_model.py:61-81 | See §3.12 (XL) |
    | LTX-MISS-2 | high | vfy | behavioral | N2N inbound tx-submission passes decoded CBOR objects to the mempool | Every relayed tx rejected (TypeError) | C/HardFork/Combinator/AcrossEras.hs:133-150 | VC/network/txsubmission.py:370-377; VC/node/miniprotocol_bundle.py:135-145 | HFC GenTx decode (S) |
    | LTX-MISS-3 | high | vfy | behavioral | Mempool TxId = hash of the full tx | MsgHasTx(real txid) → false | L/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:671-675 | VC/mempool/mempool.py:287,707-722 | Body-slice TxId (S) |
    | LTX-MISS-4 | high | vfy | behavioral | UTxO after Mithril bootstrap may be incomplete (per in-code comment; unverified end to end) | Spends of pre-snapshot UTxOs → BadInputs | CS/LedgerDB/Snapshots.hs:463-496 | VC/node/ledger_updater.py:527-536; VC/sync/mithril.py:1858-1882 | Restore UTxO tables (L) |
    | LTX-14 | med | conf | structural | Mempool has no ledger-state threading, revalidation or slot | Conflicting txs both admitted; slot always 0; no relay | C/Mempool/Update.hs:209,347-422 | VC/mempool/validator.py:147-172; VC/node/run.py:505-509 | See §3.9 (L) |
    | LTX-15 | med | conf | outdated | PV11/HARDFORK gating absent or wrong (disjoint ref inputs, nOpt, pvCanFollow) | HardForkInitiation (M, m+1) rejected by vibe; (M+1, 5) accepted | L/eras/conway/impl/src/Cardano/Ledger/Conway/PParams.hs:945-955; L/eras/shelley/impl/src/Cardano/Ledger/Shelley/PParams.hs:338-340 | VC/ledger/babbage.py:163-196; VC/ledger/conway.py:822-836 | Thread ProtVer; port PV gates (M) |
    | LTX-17 | med | conf | structural | Failures are free-form strings, not typed predicate failures | MsgRejectTx is not comparable with Haskell | L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Utxo.hs:316-366; Utxow.hs:63-110 | VC/ledger/babbage.py:470-588 | Predicate-failure ADTs + STS runner (M) |

??? note "3.5 ledger-epoch-rules (25: 6 crit · 13 high · 5 med · 1 low)"

    | ID | Sev | Verdict | Kind | Finding | How it shows | Haskell 11.2.4 | vibe-node (20f9a80) | Fix (size) |
    |---|---|---|---|---|---|---|---|---|
    | EPOCH-01 | crit | conf | missing | No pparams or governance evolution; PV frozen; block validation uses config params | A ratified ParameterChange or HardForkInitiation is never applied (PV10 after PV11) | L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Epoch.hs:297-376; Enact.hs:89-97 | VC/node/kernel.py:356-372; VC/node/run.py:836-840; VC/sync/mithril.py:1272-1345 | EpochState + EPOCH/RATIFY/ENACT/HARDFORK (XL) |
    | EPOCH-02 | crit | conf | missing | Reward balances, withdrawals and treasury value not validated | Withdrawing 1M ADA from a zero balance is accepted | L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Ledger.hs:375-404 | VC/ledger/babbage.py:521-526; VC/consensus/hfc.py:498-528 | CertState + ChainAccountState in LedgerState (L) |
    | EPOCH-06 | crit | conf | behavioral | Replay never consumes tag-258 inputs or certs (_unwrap_cbor_set returns [] for a Python set) | Replay adds outputs and spends nothing → cred_stakes inflation (likely cause of the ~470× over-attribution) | L/eras/conway/impl/cddl/data/conway.cddl:130 | VC/sync/replay.py:131-145,188,251 | Ordered tag-258 decode; typed bodies (S/L). **See the §7 conflict note** |
    | EPOCH-07 | crit | conf | behavioral | TxId from a re-encoded body (non-deterministic for sets) | Wrong TxIns; the probe gave a different hash per process | L/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:674-675 | VC/serialization/transaction.py:132-140,289,425-436 | Byte-span hashing (M) |
    | EPOCH-M1 | crit | vfy | missing | Certificate predicate failures never checked; dict-pparams skip | Delegation to an unregistered pool or a wrong deposit → accepted | L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/{Deleg.hs:217-271,Certs.hs:219-225} | VC/ledger/delegation.py:318-331; VC/consensus/hfc.py:527-528 | Port CERTS/DELEG/POOL/GOVCERT (L) |
    | EPOCH-M2 | crit | vfy | missing | Epoch-derived PoolDistr and counters never used to validate inbound headers | Wrong VRF key or over-incremented counter → adopted | Prot/Praos.hs:585-600,648-668 | VC/consensus/header_validation.py:178; VC/consensus/praos.py:191 | See CPH-1 |
    | EPOCH-03 | high↓ | part | behavioral | SNAP taken after the first block of the new epoch (block-then-tick) | Wrong sigma for e+2 in the forger (no inbound consumer) | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Tick.hs:259-278; C/Ledger/Abstract.hs:202-211 | VC/node/ledger_updater.py:500-702; VC/sync/replay.py:420-479 | tickThenApply (M) |
    | EPOCH-05 | high↓ | part | missing | Live cert path drops tag 3 and tags 9/10/12/13/14-18; no is_valid filter (live path) | New pools never enter vibe's distribution → wrong forger eligibility | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Pool.hs:262-305; L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Deleg.hs:231-300 | VC/ledger/delegation.py:306-400 | Port the cert rules (L) |
    | EPOCH-08 | high | conf | structural | Epoch, stake and cert state are kernel globals mutated per received block, with an undo journal | Losing-fork blocks mutate stake; rollbacks drift | CS/LedgerDB/V2/LedgerSeq.hs:161-190,316-357 | VC/node/ledger_updater.py:25-44; VC/node/kernel.py:145,474-558 | NewEpochState in LedgerSeq (XL) |
    | EPOCH-09 | high | conf | behavioral | Producer path never applies UTxO; SNAP skipped when not near tip | After downtime the stake distribution is stale | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/NewEpoch.hs:155-195 | VC/node/peer_manager.py:1093-1095; VC/node/ledger_updater.py:684-692 | Remove the near-tip gating (M) |
    | EPOCH-10 | high | conf | outdated | Mithril ledger decode is positional and obsolete (misreads ssStake, drops nesPd sigma) | 11.x snapshot → delegations and pools decode empty | L/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:332-411,559-569; L/libs/cardano-ledger-core/CHANGELOG.md:89-94 | VC/sync/mithril.py:1418-1503,1590-1594; VC/node/kernel.py:340-350 | Version-aware NewEpochState decoder (L) |
    | EPOCH-11 | high | conf | behavioral | IncrementalStake/Accounts not Haskell-shaped (seed, collateral path, key/script conflation) | Per-pool stake drifts | L/eras/conway/impl/src/Cardano/Ledger/Conway/State/Stake.hs:113-130; L/eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/Utxo.hs:489-502 | VC/ledger/stake_credential.py:74-120; VC/node/ledger_updater.py:513-545 | InstantStake inside UTxOState (L) |
    | EPOCH-12 | high | conf | behavioral | PoolDistr derivation diverges (denominator, float, zero-delegator pools) | Forger sigma differs from Haskell | L/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:228,589-596,650-667 | VC/consensus/snap.py:155,231-242 | Port calculatePoolDistr (M) |
    | EPOCH-13 | high | conf | missing | POOLREAP never runs | Retired pools keep stake | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/PoolReap.hs:131-229 | VC/ledger/delegation.py:395-400 | Port POOLREAP (M) |
    | EPOCH-14 | high | conf | missing | RUPD, BlocksMade, reserves/treasury, ssFee, MIR absent; rewards.py diverges | No reward ever credited → balances diverge | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/PulsingReward.hs:99-306; Rewards.hs:86-400 | VC/consensus/rewards.py:118-363 | Port RUPD + rewards (XL) |
    | EPOCH-15 | high | conf | behavioral | Epoch = slot // epoch_length | Mainnet/preprod boundaries misplaced | C/HardFork/History/EpochInfo.hs:22-33 | VC/node/ledger_updater.py:410; VC/sync/replay.py:333,460 | EpochInfo (M) |
    | EPOCH-16 | high | conf | missing | Genesis path never seeds InstantStake or DState/PState | First rotation publishes {}; forger keeps stale sigma | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/IncrementalStake.hs:70-76 | VC/node/run.py:830-835; VC/node/kernel.py:340-350 | Genesis ledger construction (M) |
    | EPOCH-17 | high | conf | structural | Kernel epoch and stake state not persisted; replay restarts from the Mithril anchor | Interrupted replay resumes on wrong seeded state | CS/LedgerDB/Snapshots.hs:35,56-57,283 | VC/sync/replay.py:93-128,311-321; VC/node/run.py:770-802 | Full-state snapshots (L) |
    | EPOCH-M4 | high | vfy | behavioral | Forger keeps a stale relative_stake when its pool is absent | Haskell sigma = 0 → vibe blocks rejected | Prot/Praos.hs:550-561 | VC/node/forge_loop.py:133-145,338-342 | sigma = 0 when the pool is missing (S) |
    | EPOCH-04 | med↓ | part | behavioral | Future pool params promoted before SNAP (Haskell: after, in POOLREAP) | Latent (tag 3 never applied) | L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Epoch.hs:289-294; PoolReap.hs:150-167 | VC/node/kernel.py:401-412 | SNAP then POOLREAP (S) |
    | EPOCH-18 | med | conf | behavioral | No per-slot ledger-view forecast | Forging in epoch e+1 before the first e+1 block uses old stake | CC/shelley/Ouroboros/Consensus/Shelley/Ledger/SupportsProtocol.hs:100-130 | VC/node/kernel.py:441-448; VC/node/forge_loop.py:338-353 | ledgerViewForecastAt (M) |
    | EPOCH-19 | med | part | structural | OCert counters held as a global max, near-tip only, not rolled back | No inbound check exists, so vibe accepts counters Haskell rejects | Prot/Praos.hs:272,522-523,648-665 | VC/node/ledger_updater.py:265-344,479-492 | Counters in PraosState (S) |
    | EPOCH-20 | med | conf | structural | Accounts/cert model gaps (refund, deposits, DRep deleg, VRF uniqueness not gated) | Strict path is dead; no predicate checks live | L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Deleg.hs:204-275; L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Pool.hs:262-305 | VC/ledger/delegation.py:437-450; VC/ledger/shelley_delegation.py:72-124,379-393 | Accounts/PState/VState types (M) |
    | EPOCH-M3 | med | vfy | behavioral | Live Conway cert lists decoded as Python sets (order lost) | [UnReg, Reg] folded in random order (decoder unverified; see §7) | L/eras/conway/impl/cddl/data/conway.cddl:429-431; Certs.hs:219-225 | VC/ledger/delegation.py:309-313 | Ordered tag-258 decode (S) |
    | EPOCH-21 | low | conf | structural | Multiple inconsistent, partly dead implementations with wrong Haskell attributions | Tests pass on dead code | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/{Snap.hs:75-104,PoolReap.hs:150-167} | VC/consensus/epoch_boundary.py:103-399; VC/ledger/shelley_delegation.py:141-144 | One module per Haskell rule (S) |

??? note "3.6 serialization-hashing (18: 8 crit · 5 high · 3 med · 2 low)"

    | ID | Sev | Verdict | Kind | Finding | How it shows | Haskell 11.2.4 | vibe-node (20f9a80) | Fix (size) |
    |---|---|---|---|---|---|---|---|---|
    | SER-1 | crit | conf | structural | Block hash from a cbor2 re-encoding in block-fetch, ChainDB reload and Mithril paths | Non-minimal-int header: chain-sync hash ≠ block-fetch hash ≠ Haskell hash. (The cbor2pure fork preserves indefinite lengths and key order; it normalises integer widths.) | L/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs:144-147,172-175; L/libs/cardano-ledger-core/src/Cardano/Ledger/MemoBytes/Internal.hs:176-180 | VC/serialization/block.py:401-403,457-467; VC/node/peer_manager.py:1027,1197-1201; VC/storage/chaindb.py:328 | Span-tracking decoder + MemoBytes Header (M) |
    | SER-2 | crit | part | behavioral | TxId from re-encoding (non-canonical bodies) | Non-minimal fee → wrong TxId (probe). Canonical tag-258 bodies are correct in the live process (pycardano pops decoder 258) | L/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:674-675; L/eras/conway/impl/src/Cardano/Ledger/Conway/TxBody.hs:278-291 | VC/serialization/transaction.py:288-289,411-437 | MemoBytes TxBody (L) |
    | SER-3 | crit | conf | missing | No body-hash or body-size check on receive | Altered body → vibe adopts | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Bbody.hs:260-294; L/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:189-255; C/MiniProtocol/BlockFetch/ClientInterface.hs:161-163 | VC/node/peer_manager.py:1024-1048,1196-1275 | blockMatchesHeader + BBODY (S-M) |
    | SER-4 | crit | conf | behavioral | Mempool and block validation short-circuited; era namespace mismatch | Probed: 63-byte sig or 31-byte vkey → validate_tx returns [] | L/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/DecCBOR.hs:535-548; L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Utxow.hs:402-417 | VC/node/run.py:503-508; VC/consensus/hfc.py:526-530,80-86; VC/serialization/block.py:34-41 | Fail closed; typed PParams; era mapping (M) |
    | SER-5 | crit | conf | structural | No strict, PV-versioned decoder layer | 15 encodings Haskell rejects (trailing bytes, dup keys, key 6, empty sets, donation 0, missing fee, …) are accepted | L/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding.hs:109-127; Decoding/Coders.hs:545-571,634-654; Decoding/Decoder.hs:800-816,932-952,1055-1076 | VC/serialization/transaction.py:162-226,279-300; VC/mempool/validator.py:113-121 | vibe.cardano.binary mirror of cardano-ledger-binary (XL) |
    | SER-6 | crit | conf | behavioral | HFC GenTx envelopes wrong (N2C 3-element; N2N lists into the mempool) | cardano-cli submit fails; N2N txs never admitted | C/HardFork/Combinator/AcrossEras.hs:128-150; CC/shelley/Ouroboros/Consensus/Shelley/Ledger/Mempool.hs:280-290 | VC/network/local_txsubmission.py:133-148,222-234; VC/node/miniprotocol_bundle.py:133-145; VC/network/txsubmission.py:350-377 | hfc_codec encode/decode_ns + CBOR-in-CBOR (M) |
    | SER-8 | crit | conf | structural | BlockHeader discards vrf_vkey, proofs and KES sig; header_validation reads missing attrs | No KES/VRF verification possible | L/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs:95-122; Prot/Praos.hs:563-646 | VC/serialization/block.py:106-120,200-202,267-268; VC/consensus/header_validation.py:283-322 | Full typed header (M) |
    | SER-12 | crit↑ | conf | behavioral | Block-body structural checks missing (aux/IsValid index range, array length) | Out-of-range index → Haskell decode failure; vibe adopts | L/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:222-255 | VC/serialization/transaction.py:257-309,442-478 | Port Shelley/Alonzo BlockBody decoders (S) |
    | SER-7 | high↓ | part | behavioral | Byron: tags swapped, hashes without wrap prefix, definite-length tx lists | Wrong Byron hashes on genesis sync | CC/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:192-205; L/eras/byron/ledger/impl/src/Cardano/Chain/Block/Header.hs:489-500,633-634; L/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding/Encoder.hs:499-508 | VC/serialization/block.py:34-35; VC/sync/mithril.py:308-327; VC/ledger/byron.py:262-268 | Byron codec with annotations (L) |
    | SER-9 | high | part | behavioral | Header decoders accept wrong lengths; indefinite-length accepted | 11–13 items are rejected (correction); ≥14 items reinterpreted; indefinite accepted where Haskell RecD rejects | L/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs:207-248; L/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Coders.hs:451-487 | VC/serialization/block.py:193-194,260-308 | Exact decoders (S-M) |
    | SER-10 | high | conf | behavioral | Tx-level hashes (witness message, aux-data, script hashes) from re-encodings | Valid non-canonical tx rejected (latent) | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Utxow.hs:402-452; L/libs/cardano-ledger-core/src/Cardano/Ledger/Hashes.hs:347-380 | VC/ledger/shelley.py:419,529; VC/ledger/alonzo.py:1024-1047 | safe_hash over raw bytes (M) |
    | SER-11 | high | conf | behavioral | Script integrity hash from re-encoded redeemers/datums, wrong language views | Every Plutus tx would fail PPViewHashesDontMatch | L/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs:430-471; PParams.hs:538-585 | VC/ledger/alonzo_types.py:377-459; VC/plutus/cost_model.py:494-553 | Port ScriptIntegrity + getLanguageView (M) |
    | SER-13 | high | conf | behavioral | Mempool GenTxId = hash of the whole tx | MsgHasTx false; included txs never removed | CC/shelley/Ouroboros/Consensus/Shelley/Ledger/Mempool.hs:228-230 | VC/mempool/mempool.py:287-292,705-722 | Body-slice TxId (S) |
    | SER-14 | med | conf | missing | Tx size passed as 0 | Underpaid or oversized txs pass (latent) | L/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs:377-385 | VC/consensus/hfc.py:558,575,610,628,647 | Track original size (S) |
    | SER-15 | med | conf | behavioral | Forge body builder wrong for non-empty blocks (latent: always empty) | Every vibe block is empty; with txs, blocks would be undecodable | L/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:136-155 | VC/forge/block.py:136-185; VC/node/forge_loop.py:392-397 | Build segments from raw slices (S) |
    | SER-M1 | med | vfy | behavioral | Chain-sync confuses the NS era index with the disk tag; raw-hash fallback | Malformed header kept instead of disconnecting the peer | C/HardFork/Combinator/AcrossEras.hs:133-150 | VC/node/peer_manager.py:501-523 | decode_ns_header strict (S) |
    | SER-16 | low | part | structural | HFC envelope parsed loosely in five duplicated places | CBORTag(era, block) accepted; no tag 8 | CC/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:159-205 | VC/serialization/block.py:128-157,325-353; VC/node/peer_manager.py:999-1022,1174-1191 | One CardanoBlock codec (S) |
    | SER-M2 | low | vfy | structural | Correct tag-258 handling depends on pycardano's import side effect | Import order changes TxIds | L/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:1066-1072 | pycardano (installed package) serialization.py:37-39; VC/sync/replay.py:356 | Explicit CBORDecoder (S) |

??? note "3.7 network-n2n (21: 8 crit · 6 high · 4 med · 3 low)"

    | ID | Sev | Verdict | Kind | Finding | How it shows | Haskell 11.2.4 | vibe-node (20f9a80) | Fix (size) |
    |---|---|---|---|---|---|---|---|---|
    | NET-1 | crit | conf | behavioral | Chain-sync peer connection runs 2× ChainSync, BlockFetch and PeerSharing servers on the same channels | Alternating readers → second follower at Origin → Haskell InvalidIntersection/UnexpectedBlockNo | N/network-mux/src/Network/Mux/Ingress.hs:126-133; N/cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:259-336 | VC/node/peer_manager.py:484,633-697,959-967; VC/node/miniprotocol_bundle.py:89-180 | Single protocol-set builder (S) |
    | NET-2 | crit | conf | structural | Mux never splits SDUs; >65535-byte message kills the connection | Peers can't fetch large blocks from us | N/network-mux/src/Network/Mux/Bearer.hs:83-87; Egress.hs:196-304 | VCore/multiplexer/mux.py:100-110,415-440; VCore/multiplexer/segment.py:83-85 | Haskell egress (12288 SDU, round-robin) (M) |
    | NET-3 | crit | conf | behavioral | TxSubmission inbound never acks → Haskell ProtocolErrorRequestBlocking | First non-empty reply → Haskell tears down the inbound connection | N/ouroboros-network/lib/Ouroboros/Network/TxSubmission/Outbound.hs:113-162 | VC/network/txsubmission_protocol.py:661-703 | Port inbound ack window (M/L) |
    | NET-4 | crit | conf | behavioral | Handshake peerSharing merge wrong; PeerSharing runs regardless | Haskell BP (PeerSharing disabled by default) → UnknownMiniProtocol 10 → teardown | N/cardano-diffusion/api/lib/Cardano/Network/NodeToNode/Version.hs:129-148; CN/cardano-node/src/Cardano/Node/Configuration/POM.hs:949-955 | VC/network/handshake_protocol.py:255-273; VC/node/miniprotocol_bundle.py:273 | acceptableVersion + negotiated protocol set (S) |
    | NET-5 | crit | conf | missing | ChainSync client does no header validation, in-future check or invalid rejection | Bad header → fetched and adopted | C/MiniProtocol/ChainSync/Client.hs:1781,1872-1932 | VC/node/peer_manager.py:488-591 | Per-peer ChainSync client (L) |
    | NET-6 | crit | conf | missing | BlockFetch client accepts any bytes (no blockMatchesHeader, order or count checks) | Body swap accepted | N/ouroboros-network/lib/Ouroboros/Network/BlockFetch/Client.hs:252-296 | VC/network/blockfetch_protocol.py:786-831 | Expected-header requests + checks (M) |
    | NET-7 | crit | conf | structural | Single chain-sync peer; no candidates; no BlockFetch decision; shared range queue | Adversarial first peer → different tip; NoBlocks ranges silently dropped | N/ouroboros-network/lib/Ouroboros/Network/BlockFetch/Decision.hs:251-1090; C/MiniProtocol/ChainSync/Client.hs:321-330 | VC/node/peer_manager.py:466-484,722-901,58-82 | Candidates + fetch decision (XL) |
    | NET-9 | crit | conf | behavioral | ChainSync server: unknown intersection → IntersectFound(Origin); unconditional rollbacks; skipped headers | Haskell InvalidIntersection / RolledBackPastIntersection → forged blocks don't propagate | C/MiniProtocol/ChainSync/Server.hs:160-166; CS/ChainDB/Impl/Follower.hs:543-564 | VC/storage/chain_follower.py:60-156; VC/network/chainsync_protocol.py:858-882 | FollowerState port (M) |
    | NET-8 | high | conf | behavioral | Peer MsgRollBackward ignored; ranges span forks | Stale-fork fetches; range NoBlocks → stall | C/MiniProtocol/ChainSync/Client.hs:1540-1625 | VC/node/peer_manager.py:595-608,722-737 | Candidate rollback (M; S stopgap) |
    | NET-10 | high | conf | behavioral | BlockFetch server truncates at the ImmutableDB boundary; start not verified | Haskell WrongBlock → disconnect | C/MiniProtocol/BlockFetch/Server.hs:85-150 | VC/storage/chaindb.py:1243-1267 | ChainDB.stream semantics (M) |
    | NET-11 | high | conf | missing | Tx relay missing (outbound stub; inbound passes HFC objects) | Submitted txs never relayed | N/ouroboros-network/lib/Ouroboros/Network/TxSubmission/Outbound.hs:94-190 | VC/node/miniprotocol_bundle.py:130-143,237-253 | MempoolReader + outbound (M) |
    | NET-12 | high | conf | structural | Ingress unbounded; no size or time limits; malformed CBOR buffered forever | Flood → memory growth; stalled peers never dropped | N/network-mux/src/Network/Mux/Ingress.hs:143-161; N/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/ChainSync/Codec.hs:57,63 | VCore/multiplexer/mux.py:84-98,516-528; VC/network/blockfetch_protocol.py:760-771 | Byte ingress + limits (M) |
    | NET-M1 | high | vfy | behavioral | ChainSync server sends nothing in MustReply when the header is None, then crashes | Trustable-local-root Haskell client stuck forever | C/MiniProtocol/ChainSync/Server.hs:155-166 | VC/network/chainsync_protocol.py:925-933; VC/storage/chain_follower.py:145-157 | Always reply; read header from DB (S) |
    | NET-M3 | high | vfy | behavioral | Unauthenticated, monotonic peer tip gates forging and validation mode | One inflated Tip → vibe never forges | DIFF/NodeKernel/Forge.hs:200-260 | VC/node/peer_manager.py:543-546,1221-1229; VC/node/forge_loop.py:204-215,378-387 | Remove the peer-tip gates (S) |
    | NET-14 | med | conf | behavioral | Known points computed once at startup | Reconnect re-downloads everything since boot | C/MiniProtocol/ChainSync/Client.hs:611-628 | VC/node/run.py:190-212; VC/node/peer_manager.py:615-618 | Points from the current chain each start (S) |
    | NET-15 | med | conf | missing | No governor, connection manager or accept limits | Static peers only; unlimited accepts | N/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/Types.hs:207-223; Diffusion/Configuration.hs:64-84 | VC/node/peer_manager.py:84-310; VC/node/inbound_server.py:113-245 | Local roots + CM (L/XL) |
    | NET-16 | med | part | behavioral | PeerSharing IPv4 byte order reversed; hostnames crash the server | Reversed IPs; hostname → server task dies → Haskell timeout teardown | N/ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/PeerSharing/Codec.hs:28-58 | VC/network/peersharing.py:153-193; VC/node/peer_manager.py:404 | Little-endian word; resolved IPs only (S) |
    | NET-M2 | med | vfy | behavioral | Mithril placeholder entry served as RollForward with an empty header | Haskell decode failure → disconnect | CS/ChainDB/Impl/Follower.hs:543-564 | VC/storage/chaindb.py:1655-1694; VC/network/chainsync_protocol.py:875-886 | FollowerInImmutableDB (S) |
    | NET-13 | low↓ | part | behavioral | Pipelining 250×len(peers), not low/high mark 200/300 | Overrun only with ≥29 peers | N/cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:160-175,218-221 | VC/node/peer_manager.py:610 | Port PipelineDecision (S) |
    | NET-17 | low | conf | behavioral | Handshake edge cases (MsgQueryReply, refuse reasons, encode_refuse NameError) | Query clients mis-served | N/ouroboros-network/framework/lib/Ouroboros/Network/Protocol/Handshake/Codec.hs:124-190 | VC/network/handshake.py:418-433,483-524 | Port acceptOrRefuse (S) |
    | NET-18 | low | unv | behavioral | 52 tx-submission decode failures on 44-byte messages | Root cause not reproducible from code | N/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/TxSubmission2/Codec.hs | VC/network/txsubmission_protocol.py:370-383 | Log hex; state-directed codec (S) |

??? note "3.8 network-n2c (19: 11 crit · 3 high · 2 med · 3 low)"

    | ID | Sev | Verdict | Kind | Finding | How it shows | Haskell 11.2.4 | vibe-node (20f9a80) | Fix (size) |
    |---|---|---|---|---|---|---|---|---|
    | N2C-01 | crit | conf | behavioral | Version numbers without bit 15 | Every cardano-cli/ogmios/db-sync handshake refused | N/cardano-diffusion/api/lib/Cardano/Network/NodeToClient/Version.hs:84-111 | VC/network/handshake.py:55-59,312-318,365,376; VC/network/handshake_protocol.py:496-509 | Bit-15 codec (S) |
    | N2C-02 | crit | conf | outdated | Offers V16–V20; 11.2.4 supports V23 only | No common version | N/cardano-diffusion/api/lib/Cardano/Network/NodeToClient/Version.hs:70-73; CC/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:302-347 | VC/network/handshake.py:51-59,289-318 | {V23} + block N2C version record (S/M) |
    | N2C-03 | crit | conf | behavioral | LSQ: Acquired/Failure tags swapped; no VolatileTip/ImmutableTip | MsgAcquire [8] → LSQ task dies, client hangs | N/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalStateQuery/Codec.hs:80-191 | VC/network/local_statequery.py:60-67,475-555 | Transcribe codecLocalStateQuery (S) |
    | N2C-04 | crit | conf | missing | Query envelope invented; top-level and hard-fork queries missing | GetCurrentEra/GetChainPoint/GetSystemStart undecodable | C/Ledger/Query.hs:222-247,408-490; C/HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:392-484 | VC/network/local_statequery.py:159-170,295-325,434-475 | Query GADT layers (L) |
    | N2C-05 | crit | conf | structural | Shelley BlockQuery tags invented and colliding (10 of 39) | `query utxo --address` answered with the stake distribution | CC/shelley/Ouroboros/Consensus/Shelley/Ledger/Query.hs:124-325,721-888 | VC/network/local_statequery.py:27-37,69-117 | Transcribe the 39-constructor table (XL) |
    | N2C-06 | crit | conf | behavioral | Results not Haskell-encoded (no Either-mismatch, Python dicts) | Every result undecodable | C/HardFork/Combinator/Serialisation/Common.hs:534-560; CC/shelley/Ouroboros/Consensus/Shelley/Ledger/Query.hs:891-990 | VC/network/local_statequery_protocol.py:610-781; VC/network/local_statequery.py:378-405 | Result codec per query (L) |
    | N2C-08 | crit | conf | behavioral | MsgSubmitTx shape wrong; era ignored; no WrongEra | Every `transaction submit` fails | N/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalTxSubmission/Codec.hs:113-128; C/HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:362-367 | VC/network/local_txsubmission.py:212-235; VC/node/inbound_server.py:353-361 | GenTx NS decode (S+S) |
    | N2C-09 | crit | conf | missing | Reject reason not ApplyTxErr; full mempool rejects instead of blocking | Reject bytes undecodable; accept/reject differs under load | C/MiniProtocol/LocalTxSubmission/Server.hs:21-38; C/Mempool/API.hs:142-145; L/eras/conway/impl/src/Cardano/Ledger/Conway.hs:49 | VC/node/inbound_server.py:353-361; VC/network/local_txsubmission.py:163-178; VC/mempool/mempool.py:290-318 | Predicate-failure ADTs + HFC encode (XL; N2C side S) |
    | N2C-10 | crit | conf | behavioral | LocalTxMonitor tags all wrong; sizes flattened; no GetMeasures | `query tx-mempool` fails | N/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalTxMonitor/Codec.hs:63-165 | VC/network/local_txmonitor.py:45-55,280-318 | Transcribe codec (S) |
    | N2C-12 | crit | conf | structural | Local chain-sync calls a ChainDB interface that doesn't exist | AttributeError on FindIntersect (code reading) | C/MiniProtocol/ChainSync/Server.hs:59,81-90; DIFF/Network/NodeToClient.hs:134-137 | VC/network/local_chainsync_protocol.py:425-620; VC/storage/chaindb.py:576,1189 | One chain-sync server over the Follower (M) |
    | N2C-13 | crit↑ | conf | behavioral | N2C RollForward lacks tag-24; no initial RollBackward | Block undecodable by every Haskell client | C/HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:340-345; CS/ChainDB/Impl/Follower.hs:245-246,437-503 | VC/network/local_chainsync.py:148-155 | CBORTag(24, block) (S) |
    | N2C-07 | high | conf | structural | LSQ acquisition not via a forker; server wired with only ledgerdb | SpecificPoint → PointNotOnChain; empty pparams/stake answers | C/MiniProtocol/LocalStateQuery/Server.hs:36-91 | VC/network/local_statequery_protocol.py:445-579; VC/node/inbound_server.py:371-378 | Read-only forker (L) |
    | N2C-11 | high | conf | behavioral | LocalTxMonitor semantics (unpinned, NextTx payload era = tx size, txid wrapping, AwaitAcquire) | NextTx payload broken; HasTx never matches | C/MiniProtocol/LocalTxMonitor/Server.hs:28-93 | VC/node/inbound_server.py:381-421; VC/mempool/mempool.py:707-719 | Pinned snapshot + HFC GenTx (M) |
    | N2C-16 | high | conf | missing | N2C tests self-referential; 195 golden files unused | Everything above passes CI | CC/../golden/cardano/QueryVersion3/CardanoNodeToClientVersion19/; CN/cardano-testnet/test/cardano-testnet-test/Cardano/Testnet/Test/Cli/Query.hs:146-324 | packages/vibe-cardano/tests/network/test_n2c_version.py:43-47 | Golden + CDDL + cardano-cli tests (M) |
    | N2C-14 | med | conf | behavioral | Handshake: no MsgQueryReply, wrong refuse reason, version fallback | `ping --query-versions` gets Accept | N/ouroboros-network/framework/lib/Ouroboros/Network/Protocol/Handshake/{Server.hs:34-45,Client.hs:191-222} | VC/network/handshake_protocol.py:496-539 | Port acceptOrRefuse (S) |
    | N2C-15 | med | part | structural | Mini-protocols are fire-and-forget tasks; an error leaves the connection up | Client hangs on a protocol error (the leak claim is refuted) | N/network-mux/src/Network/Mux.hs:608-620 | VC/node/inbound_server.py:333-441 | TaskGroup per connection (S) |
    | N2C-17 | low | conf | outdated | No plan for 11.3 V24 | V24-only queries unavailable | 11.3.0 consensus change notes (review notes) | VC/network/handshake.py:289-318 | Version map rows (S) |
    | N2C-18 | low | conf | missing | cardano-rpc not provided | Optional, config-gated | CN/cardano-node/src/Cardano/Node/Run.hs:54-56,397-403 | VC/node/run.py:292-306 | Defer (L) |
    | N2C-M1 | low | vfy | behavioral | encode_refuse NameError (RefuseReasonDecodeError) | Latent; drops the connection without MsgRefuse | N/ouroboros-network/framework/lib/Ouroboros/Network/Protocol/Handshake/Client.hs:204-216 | VC/network/handshake.py:424-430 | Fix the name + golden tests (S) |

??? note "3.9 mempool-forging-kernel (21: 7 crit · 10 high · 3 med · 1 low)"

    | ID | Sev | Verdict | Kind | Finding | How it shows | Haskell 11.2.4 | vibe-node (20f9a80) | Fix (size) |
    |---|---|---|---|---|---|---|---|---|
    | MEMP-1 | crit | conf | behavioral | LocalTxSubmission accepts every decodable tx (validator gets no params) | The short-signature tx gets MsgAcceptTx, for clients that use vibe's framing (real cardano-cli fails at the codec) | C/MiniProtocol/LocalTxSubmission/Server.hs:31-36; CC/shelley/Ouroboros/Consensus/Shelley/Ledger/Mempool.hs:312-347 | VC/node/run.py:505-510; VC/consensus/hfc.py:526-530,634-652 | Era MEMPOOL→LEDGER applyTx (XL) |
    | MEMP-2 | crit | conf | structural | No mempool ledger state; no MEMPOOL rule; identity = full-tx hash | Two txs spending one input are both admitted | C/Mempool/Impl/Common.hs:105-160,383-420; L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Mempool.hs:116-124 | VC/mempool/validator.py:147-172; VC/mempool/mempool.py:286-292 | InternalState with ticked state (L) |
    | MEMP-3 | crit | part | missing | No sync with the ledger: slot stays 0, never pruned, fills up | MsgAcquired slot 0; junk fills 180,224 bytes → valid txs rejected | C/Mempool/Init.hs:47-80; Impl/Common.hs:314,338-357 | VC/mempool/mempool.py:179-183,433-504; VC/node/run.py:506-510 | Sync watcher thread (M) |
    | MEMP-5 | crit | conf | missing | Mempool txs never forged or relayed; body builder wrong | Accepted tx silently lost | DIFF/NodeKernel/Forge.hs:113-130,462-495; DIFF/NodeKernel.hs:576-608 | VC/node/forge_loop.py:392-402; VC/forge/block.py:136-186 | getSnapshotFor + segment builder + MempoolReader (L) |
    | FORGE-1 | crit | part | structural | Forge inputs not from one ledger state at bcPrevPoint | VRFLeaderValueTooBig / VRFKeyBadProof forges; stake oracle overrides | DIFF/NodeKernel/Forge.hs:72-149,327-373; Prot/Praos.hs:541-561 | VC/node/forge_loop.py:276-353; VC/node/kernel.py:156-167,306-350 | Forker-based forge (XL) |
    | LTM-CODEC | crit | vfy | behavioral | LocalTxMonitor codec incompatible (tags, ReplyNextTx, ReplyGetSizes) | cardano-cli `query tx-mempool` fails | N/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalTxMonitor/Codec.hs:65-165 | VC/network/local_txmonitor.py:9-55,297-318 | Port the codec (S) |
    | N2C-SUBMIT-CODEC | crit | vfy | behavioral | MsgSubmitTx framing [0, era, bytes] vs [0, [era, tag24]] | Every cardano-cli submit fails | N/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalTxSubmission/Codec.hs:113-128 | VC/network/local_txsubmission.py:42-45,148 | HFC NS decode (S) |
    | MEMP-4 | high | conf | behavioral | TxId = hash of full tx CBOR | MsgHasTx(real txid) false | CC/shelley/Ouroboros/Consensus/Shelley/Ledger/Mempool.hs:135,237-256 | VC/mempool/mempool.py:286-292,707-722 | Body-hash TxId (S) |
    | MEMP-7 | high | conf | behavioral | Reject reason = Python exception string run through cbor2.loads | Undecodable or garbage rejection | C/MiniProtocol/LocalTxSubmission/Server.hs:33-36 | VC/node/inbound_server.py:353-361; VC/network/local_txsubmission.py:162-177 | Structured ApplyTxErr (M) |
    | FORGE-2 | high | conf | behavioral | Skips every slot of a new epoch until another block lands | Never forges first-epoch slots; sole-producer devnet stalls | DIFF/NodeKernel/Forge.hs:327-373; Prot/Praos.hs:442-466 | VC/node/forge_loop.py:283-337 | tickChainDepState + forecast (M) |
    | FORGE-3 | high | conf | missing | No mkCurrentBlockContext (sibling, future, immutable, first blockNo) | Same-slot block forged as blockNo+1 → rejected | DIFF/NodeKernel/Forge.hs:166-261; C/HeaderValidation.hs:312-313 | VC/node/forge_loop.py:170-177,276-314; VC/forge/block.py:316 | Port mkCurrentBlockContext (S-M) |
    | FORGE-4 | high | conf | structural | Forged blocks adopted and served before validation | Own invalid block served to Haskell | DIFF/NodeKernel/Forge.hs:265-323 | VC/node/forge_loop.py:410-539; VC/storage/chaindb.py:658-800,1136-1175 | addBlockAsync + getIsInvalidBlock (M) |
    | FORGE-5 | high | conf | behavioral | KES ≠ HotKey (end at 2^depth, start clamped, expiry exits the process) | Periods 62–63 forged and rejected; node exits on expiry | Prot/Ledger/HotKey.hs:109-118,248-263,385-440 | VC/node/forge_loop.py:52-53,81-168,254-269; VC/crypto/kes.py:472-494 | Port HotKey (M) |
    | FORGE-6 | high | conf | extra | Forging gated on an unvalidated, monotonic peer tip | Inflated tip stops forging; near_tip flips validation | DIFF/NodeKernel/Forge.hs:72-149 | VC/node/forge_loop.py:204-225,374-387; VC/node/peer_manager.py:543-546,1222-1228 | Delete the gates (S) |
    | FORGE-7 | high | conf | structural | BlockchainTime single-era | Preprod slot off by ~1.64M | C/BlockchainTime/WallClock/HardFork.hs:68-150 | VC/consensus/slot_arithmetic.py:62-90,170-216; VC/node/run.py:848-853 | HFC BlockchainTime (M) |
    | KERN-1 | high | conf | structural | Unlinked daemon threads (zombie process); STM unused | Dead receive thread → process lingers without recovery | DIFF/NodeKernel.hs:539-570; C/Mempool/Init.hs:46-80 | VC/node/run.py:234-241,315-321,996-1060; VCore/stm.py:71-75 | Linked supervisor + NodeKernel record (L) |
    | TXSUB-ACK | high | vfy | behavioral | N2N tx-submission inbound never acks → peer protocol error | Connection to Haskell peers torn down (inferred) | N/ouroboros-network/lib/Ouroboros/Network/TxSubmission/Outbound.hs:46-53,113-122 | VC/network/txsubmission_protocol.py:664-690 | Port inbound state (M) |
    | MEMP-6 | med | conf | behavioral | Capacity and admission semantics differ (fixed bytes, no blocking/fairness) | GetSizes capacity 180224 vs 178176; full mempool rejects | C/Mempool/Capacity.hs:64-89; Update.hs:81-320 | VC/mempool/types.py:105-129; VC/mempool/mempool.py:294-309 | TxMeasure + blocking FIFOs (M) |
    | FORGE-8 | med | conf | outdated | Era, ProtVer (11,0), size and HFC wrapper hard-coded | Header PV 11.0 vs 11.6; wrong era after a fork | CN/cardano-node/src/Cardano/Node/Protocol/Cardano.hs:192-194; CC/shelley/Ouroboros/Consensus/Shelley/Ledger/Forge.hs:41-86 | VC/forge/block.py:51-57,383-385; VC/node/forge_loop.py:411-419 | HFC forging dispatch (S-M) |
    | FORGE-9 | med | conf | behavioral | Leader arithmetic and edge cases differ (f=1 raises outside try) | activeSlotsCoeff=1 devnet crashes the node | L/libs/cardano-protocol/src/Cardano/Protocol/TPraos/BlockHeader.hs:377-406 | VC/crypto/vrf.py:283-381; VC/node/forge_loop.py:362-369 | Port checkLeaderNatValue (S) |
    | TRACE-1 | low | conf | missing | TraceForgeEvent / TraceEventMempool not mirrored | Logs not diffable | DIFF/NodeKernel/Forge.hs:79-323 | VC/node/forge_loop.py:293-311,422-436 | Aligned trace events (S) |

??? note "3.10 node-runtime-recovery (21: 6 crit · 10 high · 4 med · 1 low)"

    | ID | Sev | Verdict | Kind | Finding | How it shows | Haskell 11.2.4 | vibe-node (20f9a80) | Fix (size) |
    |---|---|---|---|---|---|---|---|---|
    | RUN-1 | crit | conf | behavioral | Runtime wiring disables all tx validation | The short-signature tx is accepted (VIBE_PERMISSIVE_VALIDATION is also set in deploy); Mithril params are dicts too | C/Mempool/Update.hs; CS/ChainDB/Impl/ChainSel.hs:236-245 | VC/node/run.py:505-510,836-845; VC/consensus/hfc.py:525-529; infra/preview-sync/docker-compose.preview-sync.yml:55 | Validate against the forker's PParams; fail closed (M) |
    | RUN-2 | crit | conf | structural | No single persisted ExtLedgerState; five sources at five points | After restart, txs spending fragment outputs are judged wrong | CS/ChainDB/Impl.hs:196-226; CS/LedgerDB/API.hs:550-653; C/Ledger/Extended.hs:120-124 | VC/node/run.py:380-494,535-845,944-988 | ExtLedgerState LedgerSeq (XL) |
    | RUN-3 | crit | conf | behavioral | Mithril import ignores the ledger snapshot (tables never read, positional, dir read as file) | UTxO empty except post-anchor outputs | CS/LedgerDB/Snapshots.hs:446-466; CS/LedgerDB/V2/InMemory.hs:199-278 | VC/sync/mithril.py:450-479,1305-1324,1880-1889 | Real ExtLedgerState decoder; open in place (L) |
    | RUN-4 | crit | conf | behavioral | ImmutableDB open without validation; crash desyncs offsets | Corrupt blocks served after a crash | CS/ImmutableDB/Impl/Validation.hs:150-170,320-483; DIFF/Node.hs:516-522 | VC/storage/immutable.py:220-274,437-475 | Port Validation.hs (M) |
    | RUN-5 | crit | conf | missing | Persisted ChainDepState omits OCert counters/lastSlot/previousEpochNonce; no over-increment check | Counter +2 accepted; counters reset to 0 after restart; in-epoch increases not enforced | Prot/Praos.hs:270-287,648-671 | VC/consensus/praos_state.py:155-187; VC/node/kernel.py:133; VC/crypto/ocert.py:274-289 | Full PraosState in the snapshot (M) |
    | RUN-6 | crit | conf | behavioral | Slot and epoch arithmetic single-era | Mainnet nonce boundaries off by 172800 slots | DIFF/Node.hs:547-563; C/HardFork/History/Qry.hs | VC/node/run.py:848-853; VC/storage/ledger_seq.py:203; VC/storage/immutable.py:200-206 | EraHistory/Summary everywhere (M) |
    | RUN-7 | high | conf | structural | Initial chain selection greedy, unvalidated, truncated, no anchor | Restart picks a shorter branch (first-block slot wins) | CS/ChainDB/Impl/ChainSel.hs:158-210 | VC/storage/chaindb.py:366-490,1655-1700 | Port initialChainSelection (L) |
    | RUN-8 | high | conf | behavioral | Copy-to-immutable by blockNo from any fork | Orphan in ImmutableDB | CS/ChainDB/Impl/Background.hs:171-205 | VC/storage/chaindb.py:1509-1593 | takeOldest from the fragment (S-M) |
    | RUN-9 | high | conf | behavioral | VolatileDB 50-block buffer; VRF lost on reload; praos cache written ahead of disk | After kill -9 the nonce evolves twice over re-fetched blocks | CS/VolatileDB/Impl.hs:186,376-397 | VC/storage/volatile.py:278-292,405-460,513-517; VC/storage/chaindb.py:812-835,913-923 | Synchronous writes; delete the cache (M) |
    | RUN-10 | high | conf | structural | Snapshots counter-named, restored lexicographically, UTxO-only, no checksum | 'snapshot-9' beats 'snapshot-12'; truncated file → empty UTxO | CS/LedgerDB/Snapshots.hs:166-184,536-560,647-684; CS/LedgerDB/API.hs:578-653 | VC/storage/ledger.py:482-548; VC/node/run.py:96-124,478-494 | Haskell snapshot manager (M) |
    | RUN-11 | high | conf | behavioral | Replay checkpoint resumes without state; restarts from the Mithril anchor every boot | Interrupted replay → wrong stake | CS/LedgerDB/API.hs:578-653 | VC/sync/replay.py:21-24,308-352; VC/node/run.py:792-802 | Replace with snapshots (S after RUN-2) |
    | RUN-12 | high | conf | missing | Config: env vars, shelley-genesis only, no hash checks, no topology | Can't start from Pi's config files; bad genesis accepted | CN/cardano-node/src/Cardano/Node/Protocol/{Shelley.hs:118-148,Cardano.hs:112-200}; CN/cardano-node/src/Cardano/Node/Configuration/TopologyP2P.hs:82-130 | VC/node/\_\_main\_\_.py:32-95; src/vibe_node/cli.py:117-121,191-197 | Config + genesis loader (L) |
    | RUN-13 | high | conf | structural | Memory dominated by in-RAM copies; full-chain pre-collection at boot | RSS grows with chain length (unmeasured) | CS/ImmutableDB/Impl.hs:191-192; CS/VolatileDB/Impl.hs:186 | VC/storage/immutable.py:165,617-674; VC/sync/mithril.py:925-931 | Bounded caches, streaming (L) |
    | RUN-14 | high | part | extra | Oracle files override consensus state | stake_oracle.json read unconditionally (STRICT_SYNC is only a debug flag) | CS/LedgerDB/API.hs:550-653 | VC/node/kernel.py:306-321; VC/node/run.py:539-584 | Remove (S) |
    | RUN-M1 | high | vfy | behavioral | After restart LedgerSeq has no fragment checkpoints; fork switch keeps the old nonce | Nonce from the abandoned fork after a short fork | CS/LedgerDB/API.hs:545-611 | VC/node/run.py:637-650; VC/storage/ledger_seq.py:268-283; VC/storage/chaindb.py:806-923 | Part of RUN-2 |
    | RUN-M2 | high | vfy | missing | Mempool never synced with the ledger | Included or invalid txs stay; slot 0 | C/Mempool/Init.hs:49-77; Update.hs:530-545 | VC/mempool/mempool.py:433-458; VC/node/run.py:505-510 | Port forkSyncStateOnTipPointChange (S) |
    | RUN-15 | med | conf | missing | Memory metrics read peak RSS and aren't wired | No memory-parity measurement | CN/cardano-node/src/Cardano/Node/Tracing/ | VC/node/memory_tracker.py:46-55; VC/node/resource_limits.py:71-90 | Current RSS, wired (S) |
    | RUN-16 | med | conf | missing | No clean-shutdown marker, DB marker or lock | No ValidateAll after an unclean stop | DIFF/Node/Recovery.hs:27-143; DIFF/Node/DbMarker.hs:65-95; DIFF/Node/DbLock.hs:28-41 | VC/node/run.py:353-376,1027-1060 | Port (S) |
    | RUN-17 | med | conf | structural | ImmutableDB format/chunking ≠ Haskell; can't open a Mithril DB in place | Full copy on bootstrap | CS/ImmutableDB/Impl/Index/Secondary.hs:97-104; CC/byron/Ouroboros/Consensus/Byron/Node.hs:314-320 | VC/storage/immutable.py:94-206 | Adopt the format (M) |
    | RUN-18 | med | conf | outdated | Devnet pins cardano-node 10.4.1; vibe ignores config and topology | 11.2.4 behaviours untested; ExperimentalHardForksEnabled → PV 12.0 if bumped | CN/cardano-node/src/Cardano/Node/Protocol/Cardano.hs:192-194 | infra/devnet/docker-compose.devnet.yml:52,92,131-157; infra/devnet/config/config.json:11-14 | Pin 11.2.4; shared config (S-M) |
    | RUN-19 | low | conf | missing | No GSM CaughtUp marker or LoE limit | Only relevant in Genesis mode | DIFF/Node/GSM.hs:193-206,539-544 | VC/node/run.py:898-1060 | GSM state (S-M) |

??? note "3.11 crypto-primitives (20: 9 crit · 6 high · 3 med · 2 low)"

    | ID | Sev | Verdict | Kind | Finding | How it shows | Haskell 11.2.4 | vibe-node (20f9a80) | Fix (size) |
    |---|---|---|---|---|---|---|---|---|
    | CRYPTO-1 | crit | conf | behavioral | Tx witness signatures never checked in production (the short-signature tx is accepted) | 63-byte / garbage sig → [] on mempool and block paths (no relay: tx-sub outbound is a stub) | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Utxow.hs:401-418; B/cardano-crypto-class/src/Cardano/Crypto/DSIGN/Ed25519.hs:374-375 | VC/consensus/hfc.py:526-527; VC/node/run.py:505 | Fixed-size WitVKey decode + wired UTXOW (S + L) |
    | CRYPTO-2 | crit | conf | missing | Headers never cryptographically validated | Garbage KES or VRF header adopted | C/MiniProtocol/ChainSync/Client.hs:1928; Prot/Praos.hs:478-494 | VC/consensus/praos.py:159-197; VC/node/peer_manager.py:1195-1270 | HeaderValidation module (L) |
    | CRYPTO-3 | crit | conf | behavioral | KES leaf and OCert use OpenSSL Ed25519, which accepts small-order and non-canonical keys | Identity-point KES leaf verifies any header (latent until CRYPTO-2 is wired) | B/cardano-crypto-class/src/Cardano/Crypto/DSIGN/Ed25519.hs:198-209; vendor/libsodium-iog/src/libsodium/crypto_sign/ed25519/ref10/open.c:26-54 | VC/crypto/kes.py:36-80,441-445; VC/crypto/ocert.py:32,198-204 | Single libsodium DSIGN module (S-M) |
    | CRYPTO-4 | crit | conf | missing | VRF proof never verified; no VRF key-hash check; no TPraos double VRF | Fabricated winning VRF output accepted | Prot/Praos.hs:584-600; B/cardano-crypto-class/src/Cardano/Crypto/VRF/Class.hs:366-369; L/libs/cardano-protocol-tpraos/src/Cardano/Protocol/TPraos/Rules/Overlay.hs:164-190 | VC/consensus/header_validation.py:274-300; VC/serialization/block.py:200-265 | doValidateVRFSignature port (M) |
    | CRYPTO-5 | crit | conf | behavioral | TxId and signed hash over re-encodings | Probe: set-decoded inputs re-emitted in hash-seed order (contested, see §7); non-minimal ints | L/libs/cardano-ledger-core/src/Cardano/Ledger/Hashes.hs:379-381; L/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding/Encoder.hs:479-490 | VC/serialization/transaction.py:428-465; VC/ledger/shelley.py:419 | MemoBytes (M) |
    | CRYPTO-6 | crit | conf | behavioral | Header hash over a re-encoding (also chaindb.py:355-356) | Crafted header → chain split | L/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs:118-176 | VC/serialization/block.py:400-403,457-467; VC/storage/chaindb.py:355-356 | Original-slice hash; canonical re-encode for KES (S-M) |
    | CRYPTO-7 | crit | conf | missing | Block body hash and size never checked | Swapped body adopted | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Bbody.hs:230-292 | VC/serialization/block.py:110,246-247 | BBODY prelude (S) |
    | CRYPTO-8 | crit | conf | missing | Bootstrap witnesses not modelled; Byron-address UTxOs spendable without a witness | Latent behind CRYPTO-1; critical once UTXOW is wired | L/libs/cardano-ledger-core/src/Cardano/Ledger/Keys/Bootstrap.hs:158-216; L/eras/shelley/impl/src/Cardano/Ledger/Shelley/UTxO.hs:217-226 | VC/ledger/shelley.py:424-466 | BootstrapWitness port (M) |
    | CRYPTO-M3 | crit | vfy | missing | witsVKeyNeeded misses cert authors, pool owners and voters | Deregister someone else's stake key without their witness | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/UTxO.hs:205-245; L/eras/conway/impl/src/Cardano/Ledger/Conway/UTxO.hs:172-190 | VC/ledger/shelley.py:447-494 | getConwayWitsVKeyNeeded (M) |
    | CRYPTO-9 | high↓ | conf | behavioral | Plutus ECDSA builtin accepts 65-byte keys | Script verdict flips (latent) | P/plutus-core/plutus-core/src/PlutusCore/Crypto/Secp256k1.hs:52-63; B/cardano-crypto-class/src/Cardano/Crypto/SECP256K1/Constants.hsc:25 | vendor/uplc/uplc/ast.py:1035-1047 | Fixed-size checks (S) |
    | CRYPTO-10 | high | part | behavioral | validate_ocert lacks n ≤ m+1 (the t ≥ 2^depth part is refuted by genesis validation) | Counter +2 accepted once wired | Prot/Praos.hs:636-653; L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs:751-756 | VC/crypto/ocert.py:272-313 | Mirror doValidateKESSignature (S) |
    | CRYPTO-11 | high | conf | behavioral | KES message empty (header_body_cbor attr missing) | Once wired, every real header fails | L/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs:118-122,179-206 | VC/consensus/header_validation.py:319-330 | Typed signable body (S) |
    | CRYPTO-12 | high | conf | behavioral | Aux-data hash reads a non-existent field; re-encodes | Every metadata tx rejected once wired | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Utxow.hs:438-456 | VC/ledger/alonzo.py:1024-1047 | validateMetadata port (S) |
    | CRYPTO-M1 | high | vfy | behavioral | Live path applies the Praos 'N' nonce to TPraos headers | Genesis sync: all epoch nonces wrong | L/libs/cardano-protocol/src/Cardano/Protocol/TPraos/BlockHeader.hs:469; L/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:615-619 | VC/consensus/praos_state.py:426; VC/storage/ledger_seq.py:222 | TPraos ChainDepState (S-M) |
    | CRYPTO-M2 | high | vfy | behavioral | Mempool TxId = blake2b(full tx) | MsgHasTx false | L/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:671-675 | VC/mempool/mempool.py:287,705-722 | Body-slice id (S) |
    | CRYPTO-13 | med | conf | behavioral | Leader arithmetic (float, Decimal, f=1 raises) | f=1 devnet → crash | L/libs/cardano-protocol/src/Cardano/Protocol/TPraos/BlockHeader.hs:377-395 | VC/crypto/vrf.py:338-383 | Port (S) |
    | CRYPTO-14 | med | conf | structural | Three Ed25519 backends; no fixed-size decode | Different failure class (decode vs witness) | B/cardano-crypto-class/src/Cardano/Crypto/DSIGN/Ed25519.hs:361-375 | VC/ledger/shelley.py:40,365-385; VC/crypto/kes.py:36-39 | dsign module (M) |
    | CRYPTO-15 | med | conf | behavioral | Forge silently fabricates KES key or OCert on load failure | All forged blocks rejected, silently | CN/cardano-node/src/Cardano/Node/Protocol/Shelley.hs:190,210-226 | VC/node/forge_loop.py:80-121 | Fail fast (S) |
    | CRYPTO-16 | low | conf | missing | Byron tx witnesses never verified | Byron-start testnet only | L/eras/byron/ledger/impl/src/Cardano/Chain/UTxO/Validation.hs:298-310 | VC/ledger/byron_rules.py:141-247 | Port validateWitness (M) |
    | CRYPTO-17 | low | conf | behavioral | uplc Ed25519 length checks are `assert` statements | Only under python -O | P/plutus-core/plutus-core/src/PlutusCore/Crypto/Ed25519.hs:32-44 | vendor/uplc/uplc/ast.py:1023-1032 | Explicit checks (S) |

??? note "3.12 plutus-evaluation (19: 14 crit · 1 high · 4 med)"

    | ID | Sev | Verdict | Kind | Finding | How it shows | Haskell 11.2.4 | vibe-node (20f9a80) | Fix (size) |
    |---|---|---|---|---|---|---|---|---|
    | PLU-1 | crit | part | missing | Phase-2 not wired; is_valid never reconciled | Failing script with is_valid=true accepted via N2C and forged (is_valid is read, but only to skip) | L/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Rules/Utxos.hs:170-240; L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Utxos.hs:214-231 | VC/consensus/hfc.py:599-650; VC/ledger/babbage.py:655-675; VC/plutus/evaluate.py:359 | UTXOS port (XL) |
    | PLU-2 | crit | conf | behavioral | No builtin semantics variants (A–G) | consByteString 256 in V1/V2; PV11 size bounds; shift by 2^63 | P/plutus-core/plutus-core/src/PlutusCore/Default/Builtins.hs:1081-1320,2255-2284,2804-2818; P/plutus-ledger-api/src/PlutusLedgerApi/V1/EvaluationContext.hs:49-64 | vendor/uplc/uplc/ast.py:1241-1243,1354-1360; VC/plutus/evaluate.py:428-435 | Variant-indexed meanings (L) |
    | PLU-3 | crit | conf | behavioral | Cost-model shapes frozen at one variant | V1/V2 divideInteger costs 8.1e11 CPU vs 228,953 | P/plutus-core/plutus-core/src/PlutusCore/Evaluation/Machine/ExBudgetingDefaults.hs:150-258; P/plutus-core/cost-model/data/builtinCostModel{B,E}.json | vendor/uplc/uplc/cost_model.py:16,499-575 | Ship A–E JSON + forms (L) |
    | PLU-4 | crit | conf | missing | PV11 batch6 builtins and Value/Array types missing | Tags 87–100 undecodable (236 flat cases) | P/plutus-ledger-api/src/PlutusLedgerApi/Common/Versions.hs:291-343; P/plutus-core/plutus-core/src/PlutusCore/Default/Builtins.hs:2783-2797 | vendor/uplc/uplc/ast.py:837-938 | Implement batch6 (L) |
    | PLU-5 | crit | conf | behavioral | Availability not gated by (language, PV) | 1.1.0 V1 at PV10; case-on-builtin before PV11 | P/plutus-ledger-api/src/PlutusLedgerApi/Common/{Versions.hs:320-401,SerialisedScript.hs:194-239,Eval.hs:118-148} | VC/plutus/cost_model.py:124-249; vendor/uplc/uplc/transformer/builtin_version_enforcer.py:38-46 | Port Versions.hs (M) |
    | PLU-6 | crit | part | behavioral | Script deserialisation differs (layering, trailing data, constr tag, recursion) | V1 trailing flat bytes accepted; 2^64 constr tag; RecursionError | P/plutus-ledger-api/src/PlutusLedgerApi/Common/SerialisedScript.hs:253-278; P/plutus-core/flat/src/PlutusCore/Flat/Decoder/Run.hs:19-24 | VC/plutus/evaluate.py:166-182; vendor/uplc/uplc/{tools.py:42-74,flat_decoder.py:93-120,307-316} | Strict iterative decoder (M) |
    | PLU-7 | crit | conf | behavioral | PlutusData CBOR encode/decode ≠ PlutusCore.Data | serialiseData differs at 64 bytes and ±2^64 | P/plutus-core/plutus-core/src/PlutusCore/Data.hs:146-330 | vendor/uplc/uplc/ast.py:703,715,734-766 | Port Data.hs (M) |
    | PLU-8 | crit | conf | missing | V3 not required to return unit | V3 returning an integer accepted | P/plutus-ledger-api/src/PlutusLedgerApi/Common/Eval.hs:306-320 | VC/plutus/evaluate.py:449-493 | processLogsAndErrors (S) |
    | PLU-9 | crit | conf | behavioral | On-chain cost models never applied; wrong counts and names | Governance cost changes ignored; V3 count 233 vs 251 | P/plutus-ledger-api/src/PlutusLedgerApi/Common/ParamName.hs:66-112; L/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/CostModels.hs:299-359 | VC/plutus/evaluate.py:89-131; VC/plutus/cost_model.py:61-65,291-445 | EvaluationContext from ledger (M) |
    | PLU-10 | crit | conf | behavioral | Crypto builtins accept 65-byte ECDSA keys; optional libs; asserts | Script passes only on vibe | P/plutus-core/plutus-core/src/PlutusCore/Crypto/Secp256k1.hs:44-61 | vendor/uplc/uplc/ast.py:26-35,1024-1046 | Port fixed-size decoding (S) |
    | PLU-11 | crit | conf | behavioral | TxInfo/ScriptContext Data shapes wrong (V1/V2/V3) | V3 fee as Value, TxId wrapped, ScriptPurpose instead of ScriptInfo | L/eras/conway/impl/src/Cardano/Ledger/Conway/TxInfo.hs:520-559,772; P/plutus-ledger-api/src/PlutusLedgerApi/V3/Contexts.hs:486-490,715-736 | VC/plutus/context.py:141-632 | Port TxInfo per era (L) |
    | PLU-M1 | crit | vfy | behavioral | is_valid=false txs skip collateral consumption | Collateral re-spendable in vibe only | L/eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/Utxo.hs:477-501; Collateral.hs:43-58 | VC/node/ledger_updater.py:513-515 | Phase2Invalid branch (S) |
    | PLU-M2 | crit | vfy | missing | Plutus phase-1 checks inert (integrity hash, redeemers, datums, collateral) | Arbitrary script_data_hash with no scripts accepted | L/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Rules/Utxow.hs:222-298 | VC/consensus/hfc.py:617-650; VC/ledger/alonzo.py:297-303 | Derive inputs from Tx + UTxO (M) |
    | PLU-M3 | crit | vfy | behavioral | Datums/redeemers not decoded with PlutusCore.Data rules at tx decode | 65-byte bytestring inline datum accepted | L/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/Data.hs:99-103,220-239 | VC/ledger/babbage.py:306-343 | Strict Data decode at decode time (M) |
    | PLU-12 | high | conf | missing | No ledger→Plutus translation or ContextError layer | V1 with ref inputs, V1/V2 with votes, PV11 disjointness not rejected | L/eras/{alonzo,babbage,conway}/impl/src/Cardano/Ledger/*/TxInfo.hs | VC/plutus/context.py:296-586 | EraPlutusContext port (L) |
    | PLU-13 | med | conf | structural | Blanket exception capture; no EvaluationError taxonomy | Internal bug becomes 'script failed' | P/plutus-ledger-api/src/PlutusLedgerApi/Common/Eval.hs:59-71 | vendor/uplc/uplc/machine.py:119-140 | Typed errors (S) |
    | PLU-14 | med↓ | conf | outdated | Conformance tests lenient and outdated (1.58 corpus) | CI green with splits present | P/plutus-conformance/haskell/Spec.hs:19-38 | tests/conformance/test_uplc_conformance.py:53-55,316-326,439-441 | Strict 1.71 corpus, all variants (S/M) |
    | PLU-15 | med↓ | part | extra | vendor/uplc is third-party and cites/uses Aiken | Provenance or disclosure risk (pycardano and cbor2 are also non-Haskell sources) | P/plutus-core/untyped-plutus-core/src/UntypedPlutusCore/Evaluation/Machine/Cek.hs:1 | vendor/uplc/uplc/ast.py:211; vendor/uplc/uplc/cost_model.py:15 | Replace with a plutus-1.71 port (XL) |
    | PLU-16 | med | part | structural | Duplicate cost-model types; wrong language views (order, V1, null) | PPViewHashesDontMatch on every Plutus tx once enabled | L/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/PParams.hs:554-582 | VC/ledger/alonzo_types.py:377-406 | Single CostModel + getLanguageView (S) |

??? note "3.13 byron-genesis-era-transitions (18: 8 crit · 6 high · 3 med · 1 low)"

    | ID | Sev | Verdict | Kind | Finding | How it shows | Haskell 11.2.4 | vibe-node (20f9a80) | Fix (size) |
    |---|---|---|---|---|---|---|---|---|
    | BHFC-1 | crit | conf | missing | Byron blocks and EBBs undecodable; tags swapped; hashes wrong | Genesis sync can't pass block 0 (Mithril start unaffected) | CC/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:172,194-195; L/eras/byron/ledger/impl/src/Cardano/Chain/Block/Header.hs:489-500,633-634 | VC/serialization/block.py:34-35,381-382; VC/node/peer_manager.py:1204-1215 | vibe.cardano.byron package (L) |
    | BHFC-2 | crit | conf | missing | No Byron CHAIN or PBFT; byron_rules diverges (dup inputs, zero outputs, redeem fee) | Genesis sync can't validate Byron | L/eras/byron/ledger/impl/src/Cardano/Chain/{Block/Validation.hs:138-575,UTxO/Validation.hs:184-404}; C/Protocol/PBFT.hs:331-422 | VC/ledger/byron_rules.py:82-359 | Port Byron ledger + PBFT (XL) |
    | BHFC-3 | crit | conf | structural | No HFC Summary/EpochInfo at runtime | Preprod epochs early by 86400 slots, numbers off by 4; no GetInterpreter | C/HardFork/History/{Qry.hs:606-661,Summary.hs:247,400-406}; CC/byron/Ouroboros/Consensus/Byron/Ledger/Ledger.hs:326-336 | VC/node/ledger_updater.py:410; VC/node/run.py:846-853 | History port (L) |
    | BHFC-4 | crit | conf | structural | Era from the wire tag; no singleEraTransition or WrongEra | Tag-6 block in Conway adopted | CC/byron/Ouroboros/Consensus/Byron/ByronHFC.hs:161-252; CC/shelley/Ouroboros/Consensus/Shelley/ShelleyHFC.hs:193-228; C/HardFork/Combinator/State.hs:219-310 | VC/node/peer_manager.py:1024,1185-1196; VC/consensus/hfc.py:100-126,453-476 | HardForkState + transitions (L) |
    | BHFC-8 | crit | conf | missing | Conway HARDFORK rule (PV10/PV11) and psVRFKeyHashes missing | Duplicate VRF pool registration at PV11 accepted | L/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/HardFork.hs:65-118; L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Pool.hs:265-306; L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Era.hs:259-262 | VC/ledger/shelley_delegation.py:378-394; VC/ledger/delegation.py:140-178 | HARDFORK + VRF occurrence map (M) |
    | BHFC-12 | crit↑ | conf | behavioral | HFC block dispatch is a no-op; Conway uses Babbage rules | A short-signature tx in a block is adopted on both paths | C/HardFork/Combinator/Ledger.hs:250-269 | VC/consensus/hfc.py:526-530,634-653; VC/node/peer_manager.py:975-1060,1233-1258 | HFC applyBlock (L) |
    | BHFC-M1 | crit | vfy | behavioral | N2C LocalTxSubmission flat envelope | cardano-cli submit fails | C/HardFork/Combinator/AcrossEras.hs:128-138 | VC/network/local_txsubmission.py:133-148,224-234 | NS decode (S) |
    | BHFC-M2 | crit | vfy | behavioral | Mempool validation no-op (params None) | Every decodable tx accepted | CC/../HardFork/Combinator/Mempool.hs | VC/node/run.py:505; VC/mempool/validator.py:51-58,125-139 | HFC applyTx (L) |
    | BHFC-5 | high↓ | part | missing | Era translations are stubs; pointer stake dropped in every era | Only for multi-era genesis sync (pointer drop matches Haskell in Conway) | CC/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/CanHardFork.hs:139-745; L/eras/conway/impl/src/Cardano/Ledger/Conway/Translation.hs:70-189 | VC/consensus/hfc.py:683-948; VC/ledger/stake_credential.py:36-43 | translateEra ports (XL) |
    | BHFC-6 | high↓ | part | missing | Genesis loading incomplete (no Byron/Alonzo/Conway, no hash check, fabricated nonce) | Misconfiguration hazard; correct genesis gives the same nonce | CN/cardano-node/src/Cardano/Node/Protocol/Cardano.hs:184-205; L/eras/byron/ledger/impl/src/Cardano/Chain/Genesis/Config.hs:137-151 | VC/node/\_\_main\_\_.py:47-75; VC/node/run.py:424-431,513-522 | Genesis loader (M) |
    | BHFC-7 | high↓ | part | behavioral | Testnet genesis injection (initialFunds, staking) not mirrored | Genesis UTxO empty → GetUTxO differs (stake heuristic matches the shipped devnet) | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs:239-305,596-700; CC/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:378-409 | VC/node/\_\_main\_\_.py:76-94; VC/node/run.py:830-835 | injectIntoTestState port (M) |
    | BHFC-9 | high | conf | behavioral | Byron→Shelley ChainDepState not translated | Shelley-era nonce boundaries wrong on preprod/mainnet | CC/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/CanHardFork.hs:379-481 | VC/consensus/praos_state.py:328-358; VC/sync/mithril.py:960-1028 | HFC-indexed ChainDepState (M) |
    | BHFC-10 | high | conf | behavioral | EBBs missing from storage; Mithril stores an EBB at slot = epoch | Byron range corrupt in the imported DB | CS/ImmutableDB/API.hs:323-334; CS/ImmutableDB/Impl/Index/Secondary.hs:84-86 | VC/sync/mithril.py:206-224,1620-1646; VC/storage/immutable.py:433-435 | IsEBB + CompareTip (M) |
    | BHFC-11 | high | conf | structural | Three inconsistent era numberings | Off-by-one dispatch (masked today) | CC/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:172-195 | VC/serialization/block.py:27-41; VC/consensus/hfc.py:71-87; VC/network/local_statequery.py:169-170 | One CardanoEra index + converters (S) |
    | BHFC-13 | med | conf | missing | Dijkstra (PV12) absent | Experimental-HF testnet → blocks dropped | CC/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:180 | VC/serialization/block.py:27-41 | Era slot; fail loudly (S) |
    | BHFC-14 | med | conf | structural | ImmutableDB chunk = Shelley epoch, not 10k | Haskell tools can't read the DB | CC/shelley/Ouroboros/Consensus/Shelley/Node/Common.hs:100-111 | VC/node/run.py:363 | simpleChunkInfo (10*k) (S) |
    | BHFC-M3 | med | vfy | behavioral | ObsoleteNode check on header PV (should be ledger PV); dead code | Once wired, would reject PV12 testnet headers Haskell accepts | CC/shelley/Ouroboros/Consensus/Shelley/Protocol/Praos.hs:62-69; EnvelopeChecks.hs:71-86 | VC/consensus/header_validation.py:344-352 | envelopeCheck on ledger PV (S) |
    | BHFC-15 | low | part | outdated | Forged header ProtVer 11.0 vs 11.6 | Visible, but validity unaffected | CN/cardano-node/src/Cardano/Node/Protocol/Cardano.hs:192-194 | VC/forge/block.py:57 | Config value, default (11,6) (S) |

??? note "3.14 conformance-evidence-devnet (20: 5 crit · 9 high · 5 med · 1 low)"

    | ID | Sev | Verdict | Kind | Finding | How it shows | Haskell 11.2.4 | vibe-node (20f9a80) | Fix (size) |
    |---|---|---|---|---|---|---|---|---|
    | EVID-1 | crit | conf | behavioral | N2C handshake can't talk to 11.2.4 clients; tests use their own encoder | `cardano-cli query tip` refused | N/cardano-diffusion/protocols/cddl/specs/handshake-node-to-client.cddl:20-22; N/cardano-diffusion/api/lib/Cardano/Network/NodeToClient/Version.hs:70-100 | VC/network/handshake.py:55-59,289-318; packages/vibe-cardano/tests/network/test_n2c_version.py:44-77 | V23 codec + CDDL + cardano-cli test (S/M) |
    | EVID-2 | crit | conf | behavioral | LSQ decoder rejects all golden queries; 105 LSQ tests self-referential | Any Haskell query rejected (the golden files are BlockQuery-layer; the conclusion stands) | C/Ledger/Query.hs:420-446; C/HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:433-452; CC/shelley/Ouroboros/Consensus/Shelley/Ledger/Query.hs:725-745 | VC/network/local_statequery.py:70-79,434-483 | Query GADT + golden tests (L) |
    | EVID-3 | crit | conf | behavioral | pycardano rejects Haskell-valid txs (short pool metadata hash) | Haskell-valid tx → mempool 'CBOR decode error' | L/eras/conway/impl/cddl/data/conway.cddl:494; L/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:330-333; L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Pool.hs:245-250 | VC/mempool/validator.py:112-121; VC/serialization/transaction.py:162-182 | Era decoders + golden tx tests (L) |
    | EVID-MISS-1 | crit | vfy | behavioral | Production never runs tx or block-body validation | The short-signature probe is accepted | C/Mempool/Impl/Common.hs:384; CS/ChainDB/Impl/ChainSel.hs:1305-1318 | VC/consensus/hfc.py:529-530; VC/node/run.py:505 | Feed typed params; end-to-end tests (M) |
    | EVID-MISS-2 | crit | vfy | behavioral | TxId and signed hash from re-serialisation | Valid non-canonical tx rejected; UTxO miskeyed | L/libs/cardano-ledger-core/src/Cardano/Ledger/{Core.hs:672-675,Hashes.hs:349-361} | VC/ledger/shelley.py:419; VC/serialization/transaction.py:288,425-437 | Original-byte hashing (M) |
    | EVID-4 | high | conf | structural | Conformance suite not differential; CI skips live tests | CI green whatever the agreement | (unused oracles: CC/../golden/, L/eras/*/impl/golden/, N/cardano-diffusion/protocols/cddl/specs/) | tests/conformance/*; .github/workflows/tests.yml:65; tests/conformance/conftest.py:88-107 | Golden/CDDL/vector suites in CI (L) |
    | EVID-5 | high | conf | missing | Consensus golden corpus unused (Byron decode gaps, framing) | Byron goldens raise NotImplementedError | CC/../golden/cardano/{disk,CardanoNodeToNodeVersion2}/ | VC/serialization/block.py:325-418; VC/serialization/transaction.py:248,330,371 | Golden round-trip tests (M) |
    | EVID-6 | high | conf | missing | No Haskell-generated ledger-rule vectors | No test of a truncated vkey signature | L/libs/cardano-ledger-conformance/src/Test/Cardano/Ledger/Conformance/ExecSpecRule/Core.hs:198-286; L/eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/*.hs | packages/vibe-cardano/tests/ledger/test_ledger_parity.py; packages/vibe-cardano/tests/crypto/test_kes.py:536-544 | Haskell oracle sidecar + differential fuzz (XL) |
    | EVID-7 | high | conf | outdated | Devnet: cardano-node 10.4.1, experimental HFs on, Conway PV10 from genesis | Criterion 5 not exercised against 11.2.4 | CN/cardano-node/src/Cardano/Node/Protocol/Cardano.hs:192-194; CN/configuration/cardano/testnet-template-config.json | infra/devnet/docker-compose.devnet.yml:52,92,158-163; infra/devnet/config/config.json:11-31 | Regenerate with 11.2.4 cardano-testnet + fault phase (M) |
    | EVID-8 | high | conf | behavioral | Tip monitor reads no tips and reports AGREED by construction | Criterion 7 unmeasured | CN/cardano-testnet/src/Testnet/ChainWatchdog.hs:4-16 | infra/devnet/scripts/monitor-tips.py:78-181 | N2C follower per node; hash agreement (M) |
    | EVID-9 | high | conf | behavioral | Memory parity unmeasured (peak RSS, unwired; Haskell sampler can't see PID) | Criterion 6 unmeasured | CN/cardano-node/src/Cardano/Node/Tracing/Tracers/Resources.hs:19-37 | VC/node/memory_tracker.py:46-55; infra/preview-sync/scripts/haskell-metrics-loop.sh:27-43,104-110 | VmRSS series + 10-day report (S-M) |
    | EVID-10 | high | conf | missing | No real power-loss test; tests exercise dead recovery.py | Criterion 8 unproven | DIFF/Node/Recovery.hs:28-113; (ouroboros-consensus) ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ChainDB/StateMachine.hs:246-267 | packages/vibe-cardano/tests/node/test_power_loss.py; VC/storage/recovery.py | ChainDB state machine + SIGKILL chaos (L) |
    | EVID-11 | high | part | behavioral | Tests encode non-Haskell behaviour (stake total, chain order, V16–V19, '10.' image) | Fixes would be reverted to keep tests green; chaindb inlines the unrestricted VRF | L/libs/cardano-ledger-core/src/Cardano/Ledger/State/Stake.hs:217-246; Prot/Praos/Common.hs:125-165 | VC/consensus/snap.py:155; VC/storage/chaindb.py:744-760; packages/vibe-cardano/tests/consensus/test_consensus_parity.py:101-200 | Rewrite against Haskell expectations (S-M) |
    | EVID-MISS-3 | high | vfy | behavioral | Block-path tx size = 0 (MaxTxSize and fee checks off) | Latent until validation is enabled | L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Utxo.hs:461,570-584 | VC/consensus/hfc.py:558,575,610,628,649 | Original size (S) |
    | EVID-12 | med | conf | missing | CDDL validation dismissed (Haskell uses CLI tools) | Wire bugs undetected | N/cardano-diffusion/protocols/cddl/Main.hs:134-142,165-210 | tests/conformance/test_cddl_conformance.py:45-46,106-200 | cddl sidecar (M) |
    | EVID-13 | med | part | missing | Snapshot decoding tested on self-made CBOR; V2 dir ignored on the UTxO path | 11.3 v2 snapshots would break silently | CS/LedgerDB/Snapshots.hs:450-496; 11.3.0 consensus change notes (review notes) | VC/sync/mithril.py:430-480,1304-1310,1555-1575 | Structured decoder on goldens (M) |
    | EVID-14 | med | conf | structural | No trace namespace alignment | Divergences can't be diffed | CN/cardano-node/src/Cardano/Node/Tracing/DefaultTraceConfig.hs:29-60 | VC/node/logging_config.py:1-60 | Tracer layer mirroring Haskell (M) |
    | EVID-15 | med | conf | outdated | Oracle images unpinned or stale; Ogmios tests compare Haskell with itself | Results not reproducible | review's Haskell reference manifest §1, §4 (see Source pins) | docker-compose.yml:106-107,131-132; infra/preview-sync/docker-compose.haskell-sync.yml:19,58 | Pin 11.2.4 by digest (S-M) |
    | EVID-16 | med | conf | missing | cardano-base VRF and BLS vectors unused | Edge cases untested (14 VRF files) | B/cardano-crypto-praos/test_vectors/; B/cardano-crypto-class/bls12-381-test-vectors/test_vectors/ | packages/vibe-cardano/tests/crypto/test_vrf.py:296-500 | Parametrised vector tests (S) |
    | EVID-17 | low | conf | outdated | Placeholder 'Haskell conformance' tests; plutus 1.58 corpus | Inflated evidence | P/plutus-conformance/test-cases | tests/conformance/test_nespd_matches_haskell.py:23-31; tests/diagnostics/test_pool_distr_xref.py:28 | Delete or xfail; 1.71 corpus (S) |

??? note "Live-sync findings LIVE-1 to LIVE-8 (8)"

    Found on our live preview sync, not by the code review. They carry no review severity ("live") and are tracked alongside the 289 review findings.

    | ID | Finding |
    |---|---|
    | LIVE-1 | Live stall: the shared range queue silently drops MsgNoBlocks ranges, and the tip freezes |
    | LIVE-2 | Bulk sync never mutates the UTxO (body is None under `skip_pycardano`) |
    | LIVE-3 | Snapshot restore picks the lexicographically largest `.arrow` file |
    | LIVE-4 | Snapshots are stamped with the wall-clock slot, not the ledger tip slot |
    | LIVE-5 | Peer-sharing IPv4 addresses are byte-reversed |
    | LIVE-6 | The chain-sync server answers FindIntersect with IntersectFound(Origin); Haskell raises InvalidIntersection |
    | LIVE-7 | The metrics sidecar samples the uv wrapper process, not Python |
    | LIVE-8 | Resumed state reports protocol version 10.0 although preview is at PV11 |

??? note "Findings found after the review (1)"

    Found by the M7 conformance differentials against a live 11.2.4 node, after the review. They are tracked alongside the 289 review findings, with their owner in `docs/status/registry.toml`.

    | ID | Sev | Finding | How it shows | Haskell 11.2.4 | Found by |
    |---|---|---|---|---|---|
    | NET-19 | low | TxSubmissionInitDelay not applied: the inbound tx-submission asks for tx ids at once | vibe sends its first MsgRequestTxIds 0.05 s after MsgInit; Haskell waits 60 s (measured 60.04 s) | N/ouroboros-network/lib/Ouroboros/Network/TxSubmission/Inbound/V2/Types.hs:856-857; V2.hs:160 | M7.7.3 limits differential (`tests/conformance/test_n2n_limits_differential.py`) |

## Appendix: verification outcome and notable corrections

### Verification outcome

- **Refuted: 0.** All 289 findings survived: 215 confirmed, 33 partially confirmed, 40 found by the verifiers, 1 unverifiable (NET-18).
- **Severity raised on verification:** STOR-IV-4 (the EBB blockNo overcount stalls mainnet Mithril sync, by code reading), CDB-15 (wrong mainnet/preprod epoch boundaries), CPH-15 (no body or header size checks), CPH-17 (cborg's Word64 decoder accepts non-minimal integers), CPH-18 (indefinite-length header bodies), LTX-16 and SER-12 (out-of-range IsValid index), N2C-13 (tag 24), BHFC-12 (the short-signature transaction on both paths).
- **Severity lowered:** LTX-2 (latent, because N2C and N2N framing already block real transactions); EPOCH-03, EPOCH-04, EPOCH-05 (no inbound consumer); SER-7, BHFC-5, BHFC-6, BHFC-7 (genesis-only, or matching the shipped devnet); CPH-20 (an 11.3/PV12 fork during the test window is speculative); CRYPTO-9 (latent); PLU-14, PLU-15 (test and provenance issues); NET-13 (needs 29 or more peers).
- The per-row verdict tags in [Full findings](#full-findings) add up to 214 confirmed and 34 partially confirmed, one different from the review's summary of 215 and 33. The rows are reproduced exactly as the review wrote them.

### Notable corrections and open questions

- **Open question: tag-258 decoding.** EPOCH-06, EPOCH-07, CRYPTO-5 and EPOCH-M3 reproduced cbor2pure decoding CBOR tag 258 into a Python `set`, which loses order and makes TxIds depend on the hash seed. The SER-2 verifier showed that importing pycardano removes the tag-258 semantic decoder globally (pycardano's `serialization.py:37-39`). In the live node pycardano is always imported, so canonical tag-258 bodies hash correctly there (SER-M2). It is unresolved whether every live path (replay, `peer_manager.py:1152,1175`) runs after that import. Either way the behaviour depends on import order, and the strict binary layer removes the dependency. Until a probe inside the running node settles it, "replay drops tag-258 inputs" (EPOCH-06) is treated as plausible but import-order-dependent.
- **A reference claim corrected (CPH-18, SER-9).** The reference notes said the pre-PV12 `HeaderBody`/`HeaderRaw` decoders "do not enforce list length". The verifiers traced `RecD` → `decodeRecordNamed` → `matchSize` (L/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Coders.hs:482,487; Decoder.hs:655-698,1358-1366): it *does* require exactly 10 or 2 fields for definite-length lists, and it *rejects* non-empty indefinite-length lists. This must be confirmed with a Haskell round-trip test before the header decoder is finalised.
- **ID collision.** `MISS-1…4` (ledger-tx-rules) and `MISS-1…3` (conformance-evidence-devnet) are renamed LTX-MISS-n and EVID-MISS-n.
- **Other corrections that change the impact:**
    - STOR-IV-1 / CDB-04: `advance_immutable` is dead code; the live path is `_maybe_advance_immutable`.
    - STOR-IV-7: Haskell does not fsync either. The gap is block bytes that exist only in process memory.
    - STOR-IV-13 / STOR-IV-4: the hard-coded 21600 sits in the dead `_extract_slot_and_hash`.
    - CDB-11: duplicate blocks come from range re-queueing, not from multiple chain-sync peers.
    - CPH-4: `validate_block` runs whenever transactions are present, not only near tip. The inline path never validates.
    - CRYPTO-1: the short-signature transaction is not relayed, because outbound tx-submission is a stub.
    - CRYPTO-10 (part a): refuted, because Haskell's `validateGenesis` caps maxKESEvolutions at 64 (L/eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs:751-756).
    - EVID-2: the golden `Query_*` files are encoded at the BlockQuery layer, so the "0/67" probe tested the wrong layer. vibe-node still rejects both shapes.
    - EVID-11 (part a): the cited test happens to match Haskell. The real divergence, registered but undelegated stake, is untested.
    - N2C-15: the "task leak" part is refuted, because `mux.close()` sentinels end pending receives.
    - RUN-14: `VIBE_STRICT_SYNC` is a debug flag, not state injection.
    - MEMP-3: inbound Haskell peers can't fill the mempool quickly, because of TXSUB-ACK.
    - PLU-15: Pi's challenge text does not ban libraries. The project's stricter Haskell-only rule makes `vendor/uplc` a disclosure and provenance issue, as it already does for pycardano and cbor2.
    - BHFC-7: the forge readiness gate (`is_forge_ready`) is never read.
