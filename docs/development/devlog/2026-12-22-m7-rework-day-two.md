# 2026-12-22 — M7 rework, day two: storage lands, the forks ship, the sampler is proven

**Previous entry:** [2026-12-20 — State of the node after six months](2026-12-20-state-of-the-node.md)

The [M7 Haskell-fidelity rework](../rework-plan.md) started on 2026-12-21. Thirteen sessions work in parallel, one per system or lane, and every module must be verified against the Haskell node (golden bytes, Haskell test vectors or a live cardano-node 11.2.4), never against itself. This entry covers the first two days: what merged, what we measured, what we decided, and two process mistakes worth learning from.

All times are UTC. Day two runs until the last merge, #219 at 00:41 UTC on 2026-12-23. From the kickoff (#155) to #219, **60 PRs merged**. Following the status files on `main`, **43 of the 148 repair modules** are merged, and 7 of those are already marked verified against Haskell.

## Timeline

```mermaid
timeline
    title M7 rework, 2026-12-21 → 2026-12-22 (UTC)
    2026-12-21 : Kickoff (#155), test layout (#156), vendor bump to 11.2.4 (#157)
               : Contract PRs for every system (#161–#176, the last two just after midnight)
               : Oracle toolbox (#168), strict binary decoder (#178)
               : cardano-node 11.3.0 published as a pre-release
    2026-12-22 early : Devnet on 11.2.4 (#180), memory sampler (#192), ledger oracle apply-tx (#193)
                     : 48 h memory dry run starts (EVID-9)
    2026-12-22 day : cbor2 fork release 6.1.5.post5
                   : Storage wave - ImmutableDB, VolatileDB, sqlite StateMap, ledger state
                   : Devnet host goes offline - dry run ends after 16.5 h
    2026-12-22 evening : vibe-node on the cbor2 fork (#197)
                       : Fork recovery PRs (pycardano #13, uplc #13)
    2026-12-23 after midnight : CDDL sidecar (#215), ChainDB Paths traces (#217, #214)
                           : CardanoEra index (#212), PraosState (#216), golden corpus (#219)
```

## What merged on day two (2026-12-22 to 00:41 UTC on 2026-12-23)

34 PRs merged on day two. The diagram and table below follow the 16 module PRs that shaped the day, grouped by system; the other 18 are listed after the table. The last six rows (#212 to #219) merged between 00:03 and 00:41 UTC on 2026-12-23. Each box is one PR; arrows show the dependencies that decided the order.

```mermaid
flowchart LR
    subgraph S1["m7.1 Serialization"]
        R197["#197 cbor2 fork reader<br/>(VNODE-592)"]
    end
    subgraph S2["m7.2 Storage & runtime"]
        R203["#203 ImmutableDB append + cache"]
        R207["#207 ImmutableDB validate on open"]
        R204["#204 ImmutableDB iterator"]
        R210["#210 VolatileDB port"]
        R206["#206 run CLI, config, genesis"]
    end
    subgraph S4["m7.4 Ledger"]
        R191["#191 ledger state"]
        R200["#200 sqlite StateMap<br/>(VNODE-18)"]
    end
    subgraph S0["m7.0 Conformance"]
        R201["#201 UTxO store benchmarks"]
        R215["#215 CDDL sidecar"]
        R217["#217 ChainDB Paths traces"]
        R219["#219 golden corpus"]
    end
    subgraph S6["m7.6 ChainDB"]
        R214["#214 ChainDiff + Paths"]
    end
    subgraph S3["m7.3 Consensus"]
        R212["#212 CardanoEra index"]
        R216["#216 PraosState"]
    end
    subgraph S7["m7.7 Network"]
        R211["#211 Point, Tip, AnchoredFragment"]
    end
    F["cbor2 6.1.5.post5<br/>pycardano and uplc forks"] --> R197
    R201 -->|"decision: one sqlite store"| R200
    R217 -->|"950 Haskell answers"| R214
    R211 --> R215
```

| PR | Module | What it does |
|---|---|---|
| #206 | M7.2.9 (VNODE-587) | `cardano-node run`-style CLI, `config.json` parsing and genesis hash checks |
| #203 | M7.2.3 (VNODE-454) | ImmutableDB append path and an mmap-backed index cache |
| #191 | M7.4.4 (VNODE-501) | Ledger state (UTxO as a table, Haskell-shaped stake) round-trips the Haskell goldens |
| #201 | M7.0.13c | UTxO storage mechanism and account-map scaling benchmarks; the record behind the sqlite decision ([UTxO store benchmarks](../benchmarks/utxo-store.md)) |
| #200 | M7.4.4b (VNODE-18) | stdlib `sqlite3` StateMap under the large account maps |
| #210 | M7.2.5 (VNODE-464) | VolatileDB port: Haskell's `blocks-N.dat` files, no block bytes held in RAM |
| #211 | M7.7.1 (VNODE-441) | Network API types: `Point`, `Tip`, `ChainUpdate` and `AnchoredFragment` |
| #204 | M7.2.4 (VNODE-459) | ImmutableDB streaming iterator, one chunk at a time |
| #197 | M7.1.1c (VNODE-592) | CBOR heads read through the cbor2 6.x fork's token reader; `cbor2pure` removed |
| #207 | M7.2.2 (VNODE-449) | ImmutableDB validation on open: crash repair truncates the way Haskell does |
| #212 | M7.3.2 (VNODE-504) | One `CardanoEra` index replaces three different era numberings |
| #214 | M7.6.2 (VNODE-520) | ChainDiff from the true intersection; gaps filled as Haskell's `Paths` fills them (CDB-08) |
| #215 | M7.0.5 (VNODE-451) | CDDL sidecar and CDDL test lane (closes EVID-12) |
| #216 | M7.3.3 (VNODE-541) | `PraosState` with Haskell's CBOR, tick and reupdate, per-era nonce window |
| #217 | M7.0.10b (VNODE-545) | Haskell storage-model traces, pass 1: ChainDB `Paths` answers exported from Haskell |
| #219 | M7.0.4 (VNODE-447) | Golden corpus harness: all 407 vendored Haskell goldens decoded, re-encoded and hash-checked; 21 pass byte-identically, 386 are registered divergences with owners |

Earlier on 2026-12-22 the devnet on 11.2.4 (#180), the memory sampler (#192), the ledger oracle's apply-tx endpoint (#193), the thread supervisor (#177), the libsodium DSIGN port (#179), Conway protocol parameters (#189) and governance types (#190), and the first ImmutableDB and checked-DB modules (#202, #205) also merged. So did the mempool, forge and kernel contracts (#170), the HFC and blockchain-time contracts (#176), `RealPoint` (#184) and its use in the storage contracts (#196), the CLAUDE.md note that conformance testing uses the 11.2.4 oracle toolbox (#188), the day's technology decisions (#194), the short-signature case over raw N2C (the 63-byte-signature transaction from [the challenge](../../about/challenge.md)) with the pinned oracle image (#195), the value-type and disk-map benchmarks (#198) and a privacy scrub of their results (#199).

Nothing here turns validation on. Until checkpoint C2 the node still never rejects a block, header or transaction on ledger or header grounds ([plan §4.4](../rework-plan.md)). These modules are libraries and storage under the old live path.

## Highlights

### The forks ship: cbor2 6.1.5.post5

The cbor2 fork's release **6.1.5.post5** is published as GitHub release wheels on `theeldermillenial/cbor2` (the fork cannot publish to PyPI, since upstream owns the name). The pycardano fork, the uplc fork and vibe-node all pin it now, and vibe-node's own CBOR head reader runs on the fork's token reader (#197, VNODE-592). The wheels need no Rust toolchain, so a fresh clone still installs with one `uv sync`.

### Haskell's own answers for ChainDB Paths

#217 builds Haskell's storage test module `Test.Ouroboros.Storage.ChainDB.Paths` from the ouroboros-consensus 5.5.0.0 sources at our pin and runs Haskell's generators and Haskell's `isReachable`, `computePath` and `maximalCandidates`. It writes **950 cases** as JSON (300 + 150 + 300 + 200). Nothing on the Haskell side is re-implemented. #214 replays every case against our port, and **vibe agrees on all 950**. This is the pattern we want everywhere: Haskell computes the answer, we only compare.

### The CDDL sidecar found real bugs, and we contributed instead of duplicating

The CDDL sidecar (#215) validates our encodings with the same tools the Haskell repos use (Ruby `cddl` for the network specs, `cuddle` for consensus and ledger). It found two real bugs on our side:

- the peer-sharing address list is framed as a definite-length list where Haskell writes an indefinite one (filed under NET-16/LIVE-5 for M7.7.5);
- our LocalStateQuery decoder accepts an `MsgAcquire` whose point hash is not a byte string, which Haskell's `decodePoint` rejects (for M7.8.2).

Before filing anything upstream, we checked whether the problems were already known:

- The disk CDDL drift we saw at ouroboros-consensus 5.5.0.0 (four rules out of step with the encoders) is **already fixed in 6.0.0.0**, so we filed nothing.
- The `cuddle` bug we hit (a nested generic rule gets the wrong argument when the outer rule is instantiated twice) was **already reported** as [IntersectMBO/cuddle#215](https://github.com/IntersectMBO/cuddle/issues/215). We added our reproduction there ([comment](https://github.com/IntersectMBO/cuddle/issues/215#issuecomment-7973588472)) instead of opening a duplicate.

That is the [Cardano Blueprint](https://cardano-scaling.github.io/cardano-blueprint/) spirit: contribute what we learn, but do not add noise.

### Memory: the 48 h dry run that lasted 16.5 h (EVID-9)

The EVID-9 dry run (VNODE-473) ran the new memory sampler on the devnet: two Haskell 11.2.4 nodes and one vibe node, 10 s samples, 48 h planned. The dry run stopped after **16.5 h** when the devnet host became unavailable (5,924 samples per node, no torn lines, no sample errors).

Cgroup `memory.current` in MiB:

| Node | mean | p50 | p95 | max |
|---|---|---|---|---|
| Haskell node 1 | 141 | 160 | 163 | 165 |
| Haskell node 2 | 138 | 166 | 169 | 170 |
| vibe | 160 | 174 | 175 | 176 |

- All three nodes plateau after about 8 h. The mean sits below the p50 because of that ramp.
- The sampler's VmRSS agrees with the Haskell node's own Resources trace within 1% (node 2: every pair; node 1: all but 4 pairs, each a timing skew at an RSS step).

**What this run is and is not.** It validates the sampler on a tiny devnet chain. It is **not** the criterion-6 number: a tiny chain says nothing about preview or mainnet memory. Elder decided not to repeat the 48 h run. Per-sample swap fields come in a small 0.13 follow-up before the first real soak.

### Durable commits: folding blocks does not help (#208, preliminary)

The draft #208 (M7.4.4c, VNODE-596) measures how long one durable sqlite commit takes at 5.2M accounts and 44M UTxO entries. The machine was busy, so the numbers are preliminary:

- **One block per commit:** p50 0.08 s; over 1,500 consecutive commits, p99 0.35 s.
- **Ten blocks per commit:** maxima of 5–7 s.
- **A hundred blocks per commit:** fails, with a worst case near 40 s.

A commit costs about **150–185 µs per changed key** whatever the fold size, so folding blocks does not amortize anything. The decisive numbers wait for a re-run on a quiet machine.

### A real-world recovery data point

The preview node recovered by itself from unplanned power losses and resumed sync. That is the old node, so it is not the C3 power-loss evidence (M7.0.14), but it is a good sign for the recovery paths we are porting.

## Decisions

```mermaid
flowchart TD
    T["Which cardano-node?"] --> T1["Repair target stays 11.2.4"]
    T --> T2["11.3.0 is a pre-release:<br/>watch list VNODE-598"]
    Y["Where does a type live?"] --> Y1["One owner per type"]
    Y1 --> Y2["Interim: core-types facade in vibe-node"]
    Y1 --> Y3["Plutus Data from the uplc fork"]
    Y1 --> Y4["Long term: shared types package<br/>(backlog VNODE-599)"]
    P["Plutus"] --> P1["Eval.hs plumbing lives in the uplc fork"]
    P --> P2["Faster CEK machine waits<br/>until correctness lands"]
    K["Knowledge base"] --> K1["Targeted re-index of the<br/>11.2.4 component tags"]
```

**11.2.4 stays the target; 11.3 is on a watch list.** cardano-node 11.3.0 was published on 2026-12-21 as a **pre-release**, marked "not intended to be run on mainnet". Our oracle, goldens and devnet are pinned to 11.2.4, the latest stable release. We track 11.3 on a watch list (VNODE-598) that maps each change to the modules it touches:

- the ledger snapshot on-disk format;
- configuration format 4;
- prepared forging;
- the high-throughput mempool;
- predicate-failure ordering, and `TooManyExUnits` and `BodyRefScriptsSizeTooBig` moving to LEDGERS;
- header minor protocol version 11.7;
- tx-submission V2;
- experimental N2N V16/V17 and N2C V24;
- the `DebugChainDepState` encoding;
- the Dijkstra era and Leios, on testnets only.

Modules are designed so that switching is cheap, but none of them implements 11.3 behaviour. We move when an 11.3.x becomes the stable release.

**One owner per type.** A type is never defined in two toolboxes. Today vibe-node, the pycardano fork and the uplc fork overlap (there are three Plutus Data types). The interim plan is a core-types facade in vibe-node that will re-export the one chosen source for each shared type, with a test that will forbid bypassing it; neither exists yet. Plutus Data comes from the uplc fork, because in Haskell `Data` lives in plutus-core. A shared core-types package that the forks inherit is backlog item VNODE-599.

**The Plutus evaluation layer goes in the uplc fork.** The plumbing that Haskell keeps in `Eval.hs` and `Plutus/Evaluate.hs` moves into the uplc fork, next to the evaluator. A faster CEK machine waits until correctness lands. Mapping the uplc fork against Haskell also found a **critical crash on deeply nested input** (a Python `RecursionError`), which is being fixed now. Haskell decodes such input without failing, so a crash is itself a disagreement.

**Knowledge base.** The spec and code search database (ParadeDB plus Ollama) is running again, but its Haskell index stops at cardano-node 10.6.2. A targeted re-index of the 11.2.4 component tags is planned.

## Lessons

### A stacked PR that merged into a branch that was already merged

pycardano #12 was stacked on #11, and uplc #12 on uplc #11. Both #11s merged first. The #12s then merged into their #11 branches, which were no longer going anywhere, so their changes never reached the forks' main branches.

```mermaid
flowchart LR
    A["#11 → main<br/>merged first"] --> M["fork main"]
    B["#12 → #11's branch<br/>merged after #11"] --> D["stale #11 branch<br/>(dead end)"]
    D -.->|"recovery PR #13"| M
```

Recovery PRs pycardano #13 and uplc #13 brought the work onto main. vibe-node was never affected, because it pins exact fork commits. **The rule now:** retarget a stacked PR to `main` ourselves before the PR below it merges.

### "Only Haskell, the specs and our own measurements" means *only*

An agent justified a technology option by pointing at what another Cardano node implementation uses. Elder flagged it. Our rule (CLAUDE.md, "No Other Node Implementations") already forbade it, but the agent had treated background knowledge as fair game. The rule is now repeated in every workflow prompt: we reason only from the Haskell node, the specs and our own measurements. That excludes other implementations' code and docs, and also their technology choices and anything remembered about them. A choice that cannot be justified from those three sources is not justified.

### Measure on the real thing, say what a number does not show

The memory dry run gives clean numbers, and it would be easy to quote them as "vibe within 20 MiB of Haskell". That would be wrong: a tiny devnet chain says nothing about criterion 6. Each number in this entry says what it measures and what it does not.

## Issues Encountered & Fixed

| Issue | Cause | Fix / status |
|---|---|---|
| Two fork PRs (pycardano #12, uplc #12) never reached main | Merged into their stacked base branches after those had merged | Recovery PRs pycardano #13 and uplc #13; retarget stacked PRs before the lower PR merges |
| 48 h memory dry run ended after 16.5 h | The devnet host became unavailable | The 16.5 h run is accepted as the sampler validation; swap fields follow in 0.13 before the first real soak |
| Peer-sharing address list framed as definite-length | Our encoder differs from Haskell's indefinite list | Found by the CDDL sidecar (#215); filed for M7.7.5 |
| LocalStateQuery accepts a point with a non-bytes hash | Decoder too lax compared with Haskell's `decodePoint` | Found by #215; filed for M7.8.2 |
| Haskell's disk CDDLs fail their own goldens at consensus 5.5.0.0 | Four rules drifted from the encoders | Already fixed in ouroboros-consensus 6.0.0.0; the sidecar patches the rules for 5.5.0.0; nothing filed |
| `cuddle` mis-validates a generic rule instantiated twice | Upstream bug, already reported | Reproduction added to IntersectMBO/cuddle#215; the sidecar works around it |
| Crash on deeply nested Plutus input in the uplc fork | Recursive decoding hits Python's recursion limit | Critical; being fixed in the uplc fork |
| Durable commits too slow when many blocks are folded | Cost is per changed key, not per commit | Preliminary (#208); commit per block; quiet re-run pending |
| An agent cited another node's technology choice | Background knowledge treated as allowed | Rule repeated in every workflow prompt |
| Knowledge base index stops at node 10.6.2 | Indexed before the move to the 11.2.4 pins | Targeted re-index of the 11.2.4 tags planned |

## What's next

- **In flight:** LedgerDB V2 core (#209), LedgerDB V2 storage-model traces (#220), stake snapshots in the sqlite store (#208), MemoBytes and coders (#213), VolatileDB cutover (#218), the KES hot key and forge fields (#222), and the crypto builtins in the uplc fork (uplc #14).
- **Quiet re-run** of the durable-commit gate, then the fold policy for the ChainDB cutover.
- **0.13 follow-up** (per-sample swap) before the first real soak.
- **Re-index** the knowledge base at the 11.2.4 component tags.
- Progress per system is on the [milestones page](../milestones.md#m7-haskell-fidelity-rework-material-progress-clock), generated from `docs/status/`.
