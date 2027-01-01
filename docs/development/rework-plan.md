# M7 Rework Plan: mirroring cardano-node 11.2.4

!!! note "What this page is"
    This is the public version of the M7 rework plan (plan v3, 2026-12-21). It explains how vibe-node is being restructured so that every system mirrors the Haskell cardano-node. The status columns on this page are generated from per-module status files when the site is built; nothing here is hand-maintained progress.

## Why a rework

On 2026-12-20 we reviewed vibe-node system by system against the Haskell node (see the [Haskell-fidelity review](haskell-fidelity-review.md)). The review found 289 places where vibe-node does not do what the Haskell node does, plus eight problems seen on our live preview sync (LIVE-1 to LIVE-8). Pi's challenge is pass/fail on disagreement with the Haskell node, so these gaps have to be closed by copying the Haskell node's structure and behaviour, not by patching symptoms.

The plan has two targets:

- **Repair target: cardano-node 11.2.4, Conway behaviour.** Waves 0 to E bring every system up to 11.2.4 (ouroboros-consensus 5.5.0.0, ouroboros-network 2.1.1.0, cardano-ledger-conway 1.24.0.2 plus cardano-protocol 0.2.0.3, plutus 1.71.0.0, cardano-base @c42ce806). This is verified on a Conway devnet.
- **Claim target: the latest stable cardano-node at claim time and its `cardano-testnet` defaults** (plan decision D1). Getting there is the *upgrade track*, planned separately once the repair nears completion. For 11.2.4 the `cardano-testnet` default is a Dijkstra-era (protocol version 12) chain from epoch 0, so the upgrade track is real work, not a flag flip.

### The six rules

Elder Millenial's rules bind every session:

1. **Repair, don't extend.** Restructuring into Haskell's design is repair. Capabilities the node never had come after the rework: the upgrade track to the latest release first, then NEW items.
2. **Clean up as you go.** Each module deletes the dead code, duplicates, crutches and obsolete tests named for it (see [Cleanup ledger](#cleanup-ledger)).
3. **Docs updated in place, in the same PR.** No per-revision narratives.
4. **One session per system, one branch per module.** Lanes run as separate sessions (D6). Branches are named `m7.<sys>.<k>-<slug>`; each module gets its own worktree; files are never copied between worktrees. Module branches are merged locally (merge commits, no squash, no rebase) into one integration branch per lane group per wave, named from the wave and lane labels (for example `m7-wave-d-s1-s3-s5`). `origin/main` is merged into it, the full suite runs once, and one PR lists each module with its Plane card and status file. A module that must land alone, such as an urgent fix, can still get its own PR. Elder Millenial merges. **Module splits** (2026-12-24): a module may be split into parts (`a`, `b`, ...), each checkable against Haskell on its own and each with its own Plane card. The module is done only when every part is. Parts get no `registry.toml` row and no status file; the parent's status file and docs are written when its last part lands, and the parent's gap or docs notes record which part covers what.
5. **Maximize parallelism.**
6. **Done = verified against Haskell** (golden bytes, Haskell test vectors or a live 11.2.4 oracle). Self round-trips, and Python ports of Haskell test models, never count.

Questions from any session go to Elder Millenial.

## Progress at a glance

<!-- m7:summary-table -->

## Source pins and path legend

Haskell sources are cited by upstream repository path at these pins:

| Upstream repository | Tag or branch | Commit | Link |
|---|---|---|---|
| cardano-node | `11.2.4` | `206291115de9` | [IntersectMBO/cardano-node@11.2.4](https://github.com/IntersectMBO/cardano-node/tree/11.2.4) |
| ouroboros-consensus | `release-ouroboros-consensus-5.5.0.0` | `88ae3dbc2038` | [IntersectMBO/ouroboros-consensus@release-ouroboros-consensus-5.5.0.0](https://github.com/IntersectMBO/ouroboros-consensus/tree/release-ouroboros-consensus-5.5.0.0) |
| ouroboros-network | `ouroboros-network-2.1.1.0` | `f4bf3dd06655` | [IntersectMBO/ouroboros-network@ouroboros-network-2.1.1.0](https://github.com/IntersectMBO/ouroboros-network/tree/ouroboros-network-2.1.1.0) |
| cardano-ledger | `cardano-ledger-conway-1.24.0.2` | `8af7a3a915a2` | [IntersectMBO/cardano-ledger@cardano-ledger-conway-1.24.0.2](https://github.com/IntersectMBO/cardano-ledger/tree/cardano-ledger-conway-1.24.0.2) |
| cardano-ledger, `libs/cardano-protocol` only | `cardano-protocol-0.2.0.3` | `526942ec923c` | [IntersectMBO/cardano-ledger@cardano-protocol-0.2.0.3](https://github.com/IntersectMBO/cardano-ledger/tree/cardano-protocol-0.2.0.3) |
| cardano-base | (commit) | `c42ce806b7be` | [IntersectMBO/cardano-base@c42ce806b7be](https://github.com/IntersectMBO/cardano-base/tree/c42ce806b7be04108982de6b9cedbbd70caab6c2) |
| plutus | `1.71.0.0` | `261766ad1d58` | [IntersectMBO/plutus@1.71.0.0](https://github.com/IntersectMBO/plutus/tree/1.71.0.0) |
| formal-ledger-specifications | `master` | `15b60af624de` | [IntersectMBO/formal-ledger-specifications@15b60af624de](https://github.com/IntersectMBO/formal-ledger-specifications/tree/15b60af624de190ad6c27841377a31dd227d0ec6) |

After the vendor bump (module m7.0.1) the same files are available in the vibe-node repo under `vendor/<repo>/`.

**Path prefixes used on this page**

| Prefix | Meaning |
|---|---|
| `C/` | ouroboros-consensus: `ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus` |
| `CN/` | cardano-node: `cardano-node/src/Cardano/Node` |
| `O.C.` | Haskell module namespace `Ouroboros.Consensus` (module names, not paths) |
| `VC/` | vibe-node: `packages/vibe-cardano/src/vibe/cardano` |
| `VCore/` | vibe-node: `packages/vibe-core/src/vibe/core` |

Line numbers in Haskell citations refer to the pinned tags above. Line numbers in vibe-node citations refer to vibe-node commit `20f9a80`, the commit the review and this plan were written against.

## Systems and sessions

Thirteen sessions run in parallel. Nine systems are numbered `m7.0` to `m7.8`. Four of them run as two lanes each, and each lane is its own session (D6): conformance (oracle vs devnet/harness), consensus (Praos and headers vs HFC and time), ledger (tx rules vs state and epoch) and m7.8 (node-to-client vs mempool, forge and kernel). Lanes keep the system number, so module numbers stay stable.

The devnet/harness session **S0b** runs the kickoff, the vendor bump, the devnet, CI and every checkpoint. A separate **ops session** owns the deployments (the running preview deployment now, preprod later) and does not write rework code. There is **no mainnet rehearsal and no mainnet deployment** (D8): mainnet is not part of the challenge.

| Session | System / lane | Modules (branch `m7.<sys>.<k>-<slug>`) | Findings closed |
|---|---|---|---|
| **S0a** | m7.0 conformance: oracle lane | 2 haskell-oracle-toolbox, 8 ledger-oracle-decode, 10 ledger-oracle-apply-tx, **10b oracle-extras (new)**, 9 tx-differential, 11 block-differential | 2 |
| **S0b** | m7.0 conformance: devnet, harness, CI, checkpoint rehearsals, devnet lock | 0 rework-kickoff, 1 vendor-bump-11.2.4, 3 test-layout-and-registry, 4 golden-corpus, 5 cddl-sidecar, 6 devnet-11.2.4, 7 tip-monitor, 12 devnet-scenarios, 13 soak-memory, 14 power-loss-chaos, 15 conformance-ci-gate; all `m7.int.c*` rehearsals and checkpoint batteries | 12 |
| **S1** | m7.1 serialization + crypto | 0 contracts, 1 binary-decoder, 2 dsign-libsodium, 3 memobytes-coders, 4 ledger-core-types, 5 shelley-headers, 6 plutus-data-scripts, 7 cardano-envelope-codecs, 8 value-txout, 9 certs-governance, 10 txwits-script-integrity, 11 conway-tx, 12 block-body-integrity-forge, **13 gentx-codecs (renamed)**, **14 legacy-serialization-removal (renamed, Wave E)**; **15 pre-conway-tx-decoders (DEFER-LOW → repair, 2026-12-25)** | 25 |
| **S2** | m7.2 storage (ImmutableDB/VolatileDB) + node runtime | 0 contracts, 1 imm-chunks-index, 2 imm-validate-open, 3 imm-append-cache, 4 imm-iterator, 5 voldb-port, 6 voldb-cutover, 7 imm-cutover-mithril-inplace, 8 node-checked-db, 9 node-config, 10 node-topology, 11 node-resources-rss, **13 byron-block-decode (new, promoted from 1.15)**; ~~12 trace-namespace~~ (retired: EVID-14 is NEW) | 26 |
| **S3a** | m7.3 consensus: Praos + header lane | 0a contracts-praos, 1 consensus-dead-code, 3 praos-state, 5 praos-chain-order, 6 leader-value-check, 8 header-envelope, 9 praos-header-checks, 10 hotkey, 11 ledger-view-forecast; *18 tpraos-validation (DEFER-LOW)* | 28 |
| **S3b** | m7.3 consensus: HFC + time lane | 0b contracts-hfc, 2 cardano-era-index, 4 hfc-history, 7 protocol-config-genesis, 12 hfc-telescope, 13 hfc-apply-ext-ledger, 14 snapshot-header-state, 15 hfc-era-translations, 16 cardano-initial-state, 17 hardfork-time-wiring | 20 |
| **S4a** | m7.4 ledger: tx rules lane | 0a contracts-tx, 1 sts-basetypes, 2 conway-pparams, 5 fees-minutxo, 6 conway-utxo, 7 scripts-needed-timelock, 8 conway-utxow, **9a conway-utxos-structure, 9b utxos-phase2 (split)**, 21 conway-ledger-mempool, 22 bbody-ledgers-api, 25 shelley-ledger-glue, 26 ledger-legacy-removal | 23 |
| **S4b** | m7.4 ledger: state, certs, governance, epoch lane | 0b contracts-state, 3 conway-gov-types, 4 ledger-state, 10 deleg-pool, 11 certs-govcert, 12 conway-gov-rule, 13 snap-poolreap, 14 reward-calc, 15 rupd-pulser, 16 drep-pulser, 17 ratify-enact, 18 genesis-initial-state, 19 nes-mithril-decode, 20 api-state-query, 23 epoch-newepoch-hardfork, 24 tick-tickf-forecast; *27 byron-ledger-pbft (DEFER-LOW)* | 20 |
| **S5** | m7.5 plutus | 0 contracts-oracle-sidecar, 1 core-ast-flat, 2 plutus-data, 3 versions-paramnames, 4 costing, 5a builtins-core-variants, 5b builtins-crypto, 5c builtins-batch6, 6 cek, 7 ledger-api-eval, 8 ledger-language-costmodels, 9a txinfo-common-v1v2, 9b txinfo-conway-v3, 10 ledger-evaluate; *12 cek-native (only if D4 and the timing gate demand it)*; *11 txinfo-alonzo-babbage-eras (DEFER-LOW)* | 18 |
| **S6** | m7.6 ChainDB + LedgerDB V2 | 1 chaindb-ledgerdb-contracts, 2 fragment-diff-paths, 3 ledgerdb-v2-core, 4 ledgerdb-snapshots-replay, 5 follower-iterator, 6 chainsel, 7 chaindb-open-background-query, ~~8 extledgerstate~~ (retired, moved to 3.13/3.14), 9 chaindb-cutover | 36 |
| **S7** | m7.7 network N2N | 0 contracts, 1 network-api-types, 2 mux-egress-ingress, 3 driver-limits, 4 handshake-n2n-bundle, 5 peersharing-keepalive, 6 txsubmission-inbound, 7 chainsync-blockfetch-servers, 8 chainsync-client, 9 blockfetch-client, 10 blockfetch-decision, 11 txsubmission-outbound, 12 n2n-diffusion-wiring, 13 chainsync-client-validation | 27 |
| **S8a** | m7.8 node-to-client | 0a contracts-n2c, 1 n2c-handshake-v23, 2 n2c-protocol-codecs, 6 lsq-query-codecs, 10 local-txsubmission, 11 local-txmonitor, 12 lsq-server-forker, 13 lsq-shelley-results, 14 local-chainsync, 17 n2c-cli-conformance | 26 |
| **S8b** | m7.8 mempool + forge + kernel | 0b contracts-mempool-forge, 3 mempool-txseq-capacity, ~~4 hotkey~~ (retired, moved to 3.10 and 2.9), 5 block-context, 7 mempool-impl, 8 shelley-block-forging, 9 ledger-supports-mempool, 15 forge, 16 thread-supervisor, 18 node-kernel-record | 27 |

Three findings belong to the upgrade track (no session yet), four are NEW (no session) and four are DEFER-LOW. Total: 297.

### Module status (generated)

<!-- m7:modules-table -->

### Capacity and review policy

These apply to every session:

- **Agent cap.** 2 worktree agents per session (D7), about 26 in total. Heavy jobs are shared: S0a builds the 11.2.4 oracle/toolbox image once and every session uses that one image.
- **WIP limit.** At most 3 open PRs per session. A session at the limit works on its next module locally but does not open a PR.
- **Every PR** carries: CI green; an automated code-review pass; the PR-template **Haskell-evidence checklist** (the Haskell module/function and 11.2.4 line range for each ported piece; the verification artifact, such as golden names, oracle run IDs, devnet logs or trace files; the cleanup items done; the docs pages updated; the commit format of CLAUDE.md).
- **Merge priority.** PRs labelled `critical-path` and `cutover` go first. Elder merges in two daily windows. Non-cutover PRs may be merged on green evidence after reading the summary; cutover PRs need their `m7.int.*` rehearsal.
- **Tracking.** M7 is tracked in the Plane project VNODE (D9): one Plane module per session or lane, one work item per plan module. Each module has one status file, `docs/status/m7.<sys>.<k>.toml`: its first PR adds it, and later PRs of the same module update it (`pr = [first, second]`). The tables on this page are generated from those files.
- **Starter prompts.** Each session gets a starter prompt derived from this plan.

## Devnet host and lock rules

Devnets are where vibe-node runs next to real Haskell nodes, so they are the main verification tool. They are also expensive, so they are strictly rationed (D7). Every devnet (smoke runs, the tip monitor, scenarios, soaks, chaos cycles, the nightly devnet run, module verifications that need live Haskell peers, and the checkpoint batteries) follows these rules:

- **Devnet host only, one at a time.** Devnets run on one dedicated devnet host, never on developer machines and never in CI, and **at most one devnet runs at a time across all sessions**. CI runs one full pytest job (unit, golden, CDDL and frozen-vector tests) in about 5 minutes; oracle runs, devnets, differentials and soaks never run in CI.
- **The lock.** Every run goes through `infra/devnet/devnet-run` (shipped by module 0.6; until then S0b follows the same protocol by hand), which reads the host and the lock directory from `VIBE_DEVNET_HOST` and `VIBE_DEVNET_DIR` (default `$HOME/.vibe-devnet`), set in the environment or a gitignored local config and never hard-coded, and takes an exclusive `flock` on `$VIBE_DEVNET_DIR/LOCK`. While it holds the lock it writes `$VIBE_DEVNET_DIR/HOLDER` (session name, branch, purpose, start time UTC, expected duration). If the lock is held, the run prints the current holder and **waits** after appending itself to `$VIBE_DEVNET_DIR/QUEUE`; `flock -n` is available for callers that would rather give up and retry later. The lock belongs to the wrapper's own file descriptor, so a crashed wrapper releases it automatically.
- **Release and teardown, always.** A `trap` on `EXIT`, `INT` and `TERM` tears the devnet down and releases the lock, on success and on failure. Each devnet uses a compose project named `vibe-devnet-<session>-<run-id>`; teardown runs `docker compose -p <project> down -v --remove-orphans` and then removes only leftover containers, volumes and networks whose names start with `vibe-devnet-`. On acquiring the lock, the wrapper sweeps stale `vibe-devnet-*` resources (safe, because nobody else can be running one).
- **Long holds.** Runs over 2 hours (the 6 h C1 devnet, the 48 h C3 devnet, soaks, long chaos runs) are announced to Elder before they start, with their expected duration in `HOLDER`. Checkpoint batteries take priority; S0b schedules them with Elder, and other sessions queue behind them.
- **Host rules.** Never touch compose projects, containers or volumes the devnet did not create; only `vibe-devnet-*` resources are ever removed. Never run any `docker … prune`. No `sudo`. Do not disturb the preview deployment owned by the ops session: no restarts, no shared volumes, no port clashes.

### Devnet profiles

Module 0.6 ships three devnet profiles, all generated with the pinned release's `cardano-testnet`:

| Profile | What it is | Role |
|---|---|---|
| `conway` | `cardano-testnet create-env` output with four patches: drop `TestDijkstraHardForkAtEpoch` and `DijkstraGenesisFile`; set `ExperimentalHardForksEnabled: false`; set the shelley-genesis `protocolVersion` to `{major: 10, minor: 0}`. Header protocol version 11.6, like preview nodes. Module 0.12 adds a scenario that enacts a governance `HardForkInitiation` to PV 11 so the devnet reaches PV 11 like preview. | The repair verification target |
| `conway-experimental` | Drop only `TestDijkstraHardForkAtEpoch`; keep `ExperimentalHardForksEnabled: true` and the Dijkstra genesis; set the shelley-genesis `protocolVersion` to `{major: 10, minor: 0}` (header PV 12.0, ledger still Conway). 11.2.4 refuses a configuration that enables experimental hard forks without `DijkstraGenesisFile` and `DijkstraGenesisHash` ("The configuration is inconsistent"); without the test hard-fork epoch, Dijkstra would start only on a protocol-version-12 update, so the chain stays Conway (verified on the devnet by 0.6) | Verifies 3.7's handling of the experimental-hard-forks flag |
| `testnet-default` | The unpatched `cardano-testnet` default output of the pinned release (today a Dijkstra chain from epoch 0) | **Expected to fail until the upgrade track.** Run once per checkpoint as an informational gap report; it gates nothing in Waves 0 to E |
| `conway-k10` | Added by M7.0.6d (VNODE-809, approved 2026-12-30): the `conway` patches on an environment with k = 10 (Shelley `securityParam` and Byron `protocolConsts.k`, both genesis hashes recomputed) and f = 0.1, 500-slot epochs of 0.1 s. 3k/f and 4k/f stay 300 and 400; the measured halt rate of the two-producer devnet falls from 0.033/h to 1.4e-6/h (`infra/devnet/results/m7.0.6d/`) | Long devnet runs that must not halt. `conway` stays unchanged for the frozen vectors; the k = 5 batteries and fixture generators refuse `conway-k10` |

Acceptance of 0.6: both Haskell nodes forge on every profile, including `testnet-default`, before any vibe work counts. Why there is no shortcut to the claim target: 11.2.4's `cardano-testnet` hard-codes `defaultEra = ShelleyBasedEraDijkstra` (`cardano-testnet/src/Testnet/Defaults.hs:222-226` and `cardano-testnet/src/Parsers/Cardano.hs:71` in cardano-node) and writes `ExperimentalHardForksEnabled: true`, `TestDijkstraHardForkAtEpoch: 0` and genesis `protocolVersion` 12.0. Flipping only the flag on that output gives a PV 12 ledger with nodes capped at PV 11 (`ObsoleteNode` on every header).

Module 3.7 still **accepts** `ExperimentalHardForksEnabled` on a Conway chain and mirrors Haskell: header PV 12.0 and `MaxMajorProtVer` 12 from `cardanoProtocolVersion` (`CN/Protocol/Cardano.hs:192-194`). It fails loudly only when a Dijkstra transition actually happens (block tag 8, or a PV 12 ledger), never at startup.

## Wave schedule

Working days (WD) count **weekdays only**, with no holiday gaps (D5: work straight through the holidays). WD1 is Monday 2026-12-21; WD48 is 2027-02-24. Dates are planning aids, not deadlines (D11: no claim-date pressure).

```mermaid
gantt
  title M7 rework waves (weekdays only, WD1 = 2026-12-21)
  dateFormat YYYY-MM-DD
  axisFormat %m-%d
  excludes weekends
  section Waves
    Wave 0 contracts (WD1-3)               :w0, 2026-12-21, 3d
    Wave A foundations (WD1-11)            :wa, 2026-12-21, 11d
    Wave B libraries (WD9-21)              :wb, 2026-12-31, 13d
    Wave C completion (WD19-31)            :wc, 2027-01-14, 13d
    Wave D validation cutover (WD29-38)    :wd, 2027-01-28, 10d
    Wave E forge N2C cleanup (WD37-47)     :we, 2027-02-09, 11d
    Wave F repair soak (10 calendar days)  :wf, 2027-02-25, 2027-03-07
  section Checkpoints
    C0 (about WD11)                        :milestone, c0, 2027-01-04, 0d
    C1 checkpoint (WD22-24)                :crit, c1, 2027-01-19, 3d
    C2 tag m7-c2 (about WD37)              :milestone, c2, 2027-02-09, 0d
    C3 tag m7-c3 (WD48)                    :milestone, c3, 2027-02-24, 0d
  section Wave D detail
    6.9 integration (WD29-33)              :d1, 2027-01-28, 5d
    m7.int.c2 rehearsal (WD33-35)          :d2, 2027-02-03, 3d
    C2 train and freeze (WD36-37)          :crit, d3, 2027-02-08, 2d
    7.13 chain-sync validation (WD38)      :d4, 2027-02-10, 1d
  section Wave E detail
    8.15 forge (final WD37-41, merge WD42) :e1, 2027-02-09, 6d
    8.18 kernel record (WD42-44)           :e2, 2027-02-16, 3d
    C3 rehearsal and freeze (WD45-47)      :crit, e3, 2027-02-19, 3d
```

| Wave | WD (dates) | Work | Concurrent sessions |
|---|---|---|---|
| **-1: preconditions** | before WD1 | P1 to P6 (see below); P1 and P5 done | 0 (Elder, ops) |
| **0: contracts** | WD1-3 (12-21 to 12-23) | 0.0, then 0.1 immediately; 3.1; 4.1; every contract PR; 0.3; 0.2 and the 0.8 oracle build start (longest pole); 8.16 starts | **13** |
| **A: foundations** | WD1-11 (to 01-04) | S0a: 2, 8, 10 (merge WD11). S0b: 6 (Haskell nodes, the three profiles and the devnet lock; vibe joins after 2.9), 13 sampler. S1: 1, 2, 3, then 4-10 in parallel from contract stubs. S2: 1, 5, 8, 9, 11, then 13. S3a: 3, 5, 6, 10. S3b: 2, 4, 7. S4a: 1, 2. S4b: 3, 4 (critical). S5: 0-4, then 5a/b/c. S6: 2, 3, 4, 5 (code against TestBlock and model traces). S7: 1-5. S8a: 1, 6, then 2. S8b: 3, 5, 16. | **13** |
| **B: libraries** | WD9-21 (12-31 to 01-18) | S0a: 10b (WD12), 9. S0b: 4, 5, 7, 12, 14. S1: 11 (merge WD15), 12, 13. S2: 2, 3, 4, 6, 10, 13, then 7. S3a: 8, 9, 11. S3b: 12. S4a: 5-8, 9a. S4b: 10-20. S5: 5a/b/c, 6 (+ timing benchmark), 8, 9a. S6: 6 (code). S7: 6 (after 8.3), 7 (+ LIVE-6 interim), 8, 9, 10. S8a: 2. S8b: 7, 8. | **13** |
| **C1 checkpoint** | WD22-24 (01-19 to 01-21) | [Checkpoints](#integration-checkpoints-and-the-repair-soak) | 13 (S0b runs it) |
| **C: completion** | WD19-31 (01-14 to 02-01) | S0a: 11. S1: (12, 13 finish); 15; prepares 14. S2: finishes, then idles or takes DEFER-LOW prep. S3a: fixes. S3b: 13, 14, 15, 16, 17. S4a: 21, 22, 9b, 25. S4b: 23, 24. S5: 7, 9b, 10 (merge WD21), 12 if needed. S6: 6, 7 merge; 9 integration starts. S7: 11 (draft, stacked), 12 (draft). S8a: 12, 13 (draft, gated), 14. S8b: 9 (draft), 15 (code against fakes). | 11-12 |
| **D: validation cutover** | WD29-38 (01-28 to 02-10) | 6.9 integration (WD29-33); `m7.int.c2` rehearsal (WD33-35); **C2 train** 6.9d, 3.17b, 8.9, 7.7.12c, 7.11b (WD36); freeze and tag `m7-c2` (WD36-37); 7.13 (WD38) | 7 (S0a, S0b, S6, S7, S8b, S4a and S3b on fixes) |
| **E: forge, N2C, cleanup** | WD37-47 (02-09 to 02-23) | 8.15 (merge WD42), 8.18 (WD44); 8.10, 8.11, 8.12, 8.13, 8.14, 8.17; 1.14; 4.26; 0.15; C3 rehearsal (WD45-47). **Upgrade-track planning pass** starts as Wave E begins. | 6 (S0b, S1, S4a, S7, S8a, S8b) |
| **C3 checkpoint** | WD48 (02-24) | tag `m7-c3`; preprod deployment (ops) | - |
| **F: repair soak** | 10 calendar days from 02-25 (to 03-06) | 10-day preview soak on the tagged C3 commit (ops). Soak fixes go to `main` and are re-tagged; a re-tag restarts the affected measurement. | ops + fixers |
| **Upgrade track** | after C3, per its own plan | To the latest stable release and its `cardano-testnet`-default devnet; then the claim-grade soak on the claim commit | per its plan |
| **Later** | when Elder decides | DEFER-LOW and NEW | - |

### Preconditions (Wave -1)

| # | Precondition | Check |
|---|---|---|
| P1 | **Done (2026-12-21).** PR #150 (`m6.10-stake-recompute`) is merged to `main` as merge commit `7d1840d`; `20f9a80` (the commit every file and line reference in the review and this plan points at) is an ancestor of `origin/main`. | S0b re-runs `git merge-base --is-ancestor 20f9a80 origin/main` before cutting `m7.0.0-rework-kickoff`. |
| P2 | Every worktree branches from `origin/main` at or after `7d1840d`. | Starter prompts say so. |
| P3 | Preview-host data inventory: do the raw Mithril ImmutableDB chunk files still exist (2.7 opens them **in place**; the preview database was copy-converted into vibe's invented format)? What is the June ledger snapshot's on-disk format (6.4 reads only V2 snapshot encoding v1)? | Answered by the ops session before Wave A ends. If the raw files are gone, ops downloads one fresh preview Mithril snapshot (D10). |
| P4 | Worktree hygiene: one `git worktree add` per module; submodules use the superproject's object store (`submodule.alternateLocation superproject`, `submodule.alternateErrorStrategy info`) so the multi-GB vendored submodules are not cloned per worktree. | 0.0's `CONVENTIONS.md` documents the commands. |
| P5 | **Done (2026-12-21).** Elder answered D0 to D11. | - |
| P6 | The devnet lock exists before the first devnet run. | 0.6 ships it; until then S0b creates the lock directory by hand and uses the same `flock` protocol. |

## Dependency graph

Cross-system edges between modules. The order inside each system follows that system's brief.

```mermaid
flowchart LR
  subgraph sg0[m7.0 conformance]
    c0[0 kickoff]-->c1[1 vendor]-->c4[4 golden]
    c2[2 toolbox]-->c6[6 devnet]-->c7[7 tipmon]
    c3[3 registry]
    c2-->c8[8 oracle-decode]-->c10[10 oracle-applyTx]-->c9[9 tx-diff]
    c8-->c10b[10b oracle-extras]
    c10-->c11[11 block-diff]-->c15[15 CI gate]
    c6-->c12[12 scenarios] & c13[13 soak] & c14[14 power-loss]
  end
  subgraph sg1[m7.1 serialization-crypto]
    s1[1 decoder]-->s3[3 memobytes]-->s4[4 core types]
    s2[2 libsodium]
    s3-->s5[5 headers] & s6[6 data/scripts] & s7[7 envelopes]
    s4-->s8[8 value/txout] & s9[9 certs/gov] & s10[10 wits/integrity]
    s8 & s9 & s10-->s11[11 conway tx]-->s13[13 gentx codecs]
    s5 & s11-->s12[12 body bytes]
    s14[14 legacy removal]
  end
  subgraph sg2[m7.2 storage+runtime]
    t1[1 chunks]-->t2[2 validate-open] & t3[3 append] & t4[4 iterator]-->t7[7 imm cutover]
    t5[5 voldb]-->t6[6 voldb cutover]
    t13[13 byron decode]-->t7
    t8[8 checked-db] ; t9[9 config]-->t10[10 topology] ; t11[11 rss]
  end
  subgraph sg3[m7.3 consensus-hfc]
    k3[3 praos-state] & k4[4 history] & k2[2 era] --> k12[12 telescope]
    k3-->k8[8 envelope+integrity]-->k9[9 praos checks]
    k6[6 leader]-->k11[11 forecast]
    k8 & k9 & k11 & k12 --> k13[13 ext-ledger]-->k14[14 snapshot hdr]-->k17[17 time wiring]
    k12-->k15[15 translations]-->k16[16 initial state]
    k7[7 protocol config]-->k16 ; k10[10 hotkey] ; k5[5 chain order] ; k1[1 dead code]
  end
  subgraph sg4[m7.4 ledger]
    l1[1 sts/basetypes]-->l4[4 ledger-state]-->l6[6 utxo] & l8[8 utxow] & l9a[9a utxos struct] & l11[11 certs] & l13[13..17 epoch/gov]
    l3[3 gov types]-->l12[12 gov rule]
    l6 & l8 & l9a & l11 & l12-->l21[21 ledger/mempool]-->l22[22 bbody]
    l9a-->l9b[9b phase2]
    l13-->l23[23 epoch/hardfork]-->l24[24 tick/forecast]
    l4-->l19[19 NES decode] ; l18[18 genesis]
    l22 & l24 & l19-->l25[25 glue + 1k-block replay]-->l26[26 legacy removal]
  end
  subgraph sg5[m7.5 plutus]
    p1[1 AST/flat]-->p5[5a/b/c builtins]-->p6[6 CEK]-->p7[7 api eval]-->p10[10 ledger evaluate]
    p2[2 data]-->p9a[9a txinfo v1v2]-->p9b[9b txinfo v3]-->p10 ; p3[3 versions]-->p8[8 costmodels]-->p10
  end
  subgraph sg6[m7.6 chaindb-ledgerdb]
    d1[1 contracts]-->d2[2 diff/paths] & d3[3 ledgerdb v2] & d4[4 snapshots] & d5[5 follower]
    d2 & d3-->d6[6 chainsel]-->d7[7 open/background]-->d9[9 CUTOVER]
  end
  subgraph sg7[m7.7 network]
    n1[1 api types]-->n8[8 cs client] & n9[9 bf client] & n10[10 bf decision]
    n2[2 mux]-->n3[3 limits] & n4[4 handshake]
    n5[5 peershare] ; n6[6 txsub in]-->n11[11 txsub out]
    n7[7 servers] ; n8 & n9 & n10 & n4-->n12[12 diffusion wiring]-->n13[13 cs validation]
  end
  subgraph sg8[m7.8 n2c / mempool / forge]
    m1[1 handshake v23]-->m2[2 codecs] ; m6[6 lsq codecs]-->m12[12 lsq server]-->m13[13 lsq results]
    m3[3 txseq]-->m7[7 mempool]-->m9[9 SupportsMempool]-->m10[10 local txsub] & m11[11 txmonitor]
    m5[5 block ctx] ; m8[8 block forging]-->m15[15 FORGE]-->m18[18 kernel record]
    m14[14 local chainsync] ; m16[16 supervisor] ; m10 & m11 & m13 & m14-->m17[17 cli conformance]
  end
  l1-->s4 ; s1-->l4 & t13 ; s5 & s12-->k8 ; s2-->k9 ; s7-->t2 & t7 & n6 ; k8-->t2 & t7 ; k2-->s7 & t13
  s11-->l6 & l8 & l9a & l21 ; s12-->m8 & l22 ; s13-->m7 ; s11 & l3-->p9b ; p8-->s10
  p10-->l9b ; l1-->k3 ; l4 & l19-->k12 ; l13-->k11 ; k13-->l25
  k13-->d3 ; k14 & l19-->d4 ; k5 & k8-->d6 ; t7 & t6 & t8-->d7 ; c10b-->d2 & d3 & d5 & d6
  d5-->n7 & m14 ; k17 & d6-->n13 ; k10 & s2-->m15 ; m3-->n6
  l25 & k14 & k15 & k16 & k17 & l9b & s13-->d9 ; l21 & d7-->m9 ; m9-->n11
  d9-->n12 ; d9 & k17 & n12-->m15 ; d7 & k17-->m12 ; l20[20 api query]-->m13 ; m1-->n4
  d9 & n12 & m9-->s14 ; c10-->l21 ; c11-->d9 ; c9-->m9 ; c10b-->k6 & k9 & l7 & l14 & k15
```

## Critical path and estimate

Sizes: S is about 1 WD, M about 3 WD, L about 5 WD. Every merge on the path adds a 1 WD review hop; checkpoint rehearsals and freezes are counted.

| Step | WD | Notes |
|---|---|---|
| 0.0, 0.1, 3.1 | 1-2 | P1 holds (`7d1840d`) |
| 4.1 sts-basetypes (S/M) | 2-3, merge 4 | base types and their codecs |
| 4.4 ledger-state (L) | 4-8, merge 9 | map representation decided 2026-12-22 (A3: the large maps in the stdlib `sqlite3` store, 4.4b; the mark/set/go snapshots and the DRep pulser's delegator sets as tables of the same store, 4.4c); memory benchmark at preprod scale and k = 2160 (D8: no mainnet) |
| *feeder* S1: 1.1, 1.3, then 1.4-1.10 in parallel from stubs, then 1.11 | 1.11 merges **WD15** | 1.4-1.10 merge in order 1.4, 1.6, then 1.8/1.9/1.10 |
| *feeder* S0a: 0.8, 0.10, 0.10b | 0.10 merges WD11, 0.10b WD12 | no ledger module is "done" without 0.10 |
| 4.5-4.8 and **4.9a** | code from WD9 against 1.11 sketches; verified and merged **WD16-18** | real Conway txs via 1.11 and the oracle |
| *feeder* S4b: 4.11, 4.12 | merge by WD18 | 4.12 needs 1.9 and 4.3 |
| 4.21 conway-ledger-mempool | 19-21, merge **22** | at least 10k non-script txs at PV10/11; full corpus re-run after 4.9b |
| 4.22 bbody | 22-24, merge **25** | |
| *feeder* S3: 3.8 (WD15), 3.9 (WD18); 3.12 (WD16); 3.11 (WD17); **3.13 (WD22)**, 3.14 (WD25), 3.17 (WD28) | | 3.15/3.16 merge by WD28 |
| *feeder* S5: 5.1, 5.5a, 5.6, 5.7, **5.10 (WD21)**; 5.9b needs 1.11 and 4.3 (merge WD18) | 4.9b merges WD25 | joins at the gate |
| 4.25 glue + 1,000-block preview replay | 25-28, merge **29** | |
| **6.9 cutover (L)** | integration 29-33 | developed against fakes since week 3 |
| `m7.int.c2` rehearsal | 33-35 | 0.9, 0.11, 0.12, model traces, timing gate |
| **C2 train + freeze** | 36-37 (02-08 to 02-09) | tag `m7-c2` |
| 8.15 forge (L) | final 37-41, merge **42** | coded against fakes on top of `m7.int.c2` |
| 8.18 kernel record | 42-43, merge **44** | |
| C3 rehearsal + freeze | 45-47, tag **WD48 = 2027-02-24** | |
| 10-day repair soak | 02-25 to 03-06 | preview, ops; then the upgrade track |

**Estimate.** The zero-slack plan puts C3 at **WD48 (2027-02-24)**. It assumes the S1 parallel-stub schedule, the 4.9 split, one-day review hops, no checkpoint failure and weekdays only. **Realistic range: C3 at WD53-63 (2027-03-03 to 03-17).** The risk is mostly review throughput (about 150 PRs, 8 a day at the week 2 to week 4 peak) and fix loops at C2. The claim follows the upgrade track, which gets its own estimate; there is no claim date to hit (D11).

**Near-critical feeders and their slack:** S1 1.11 (WD15; about 1 WD against 4.5-4.8 verification); S0a 0.10 (WD11; about 4 WD); S3b 3.13 to 3.17 (WD28 vs 6.9 at WD29; about 1 WD); S5 5.10 to 4.9b (WD25 vs the gate at WD33; about 8 WD); S2 2.7 (WD20 vs C1 at WD22; about 2 WD).

**Optional fallback scope cuts.** Nothing triggers these automatically; Elder may invoke them if the repair stalls (a useful signal: 6.9 is not on a green `m7.int.c2` by about WD33):

- Freeze Plutus at variant E (V3) / variant D (V1/V2), PV 11 only.
- Cut 8.13 to the `cardano-cli` differential query set.
- Shorten 0.12 to the scenarios Pi's tests touch.
- Never shorten a 10-day soak; a slipped soak moves its end, not its length.

## The validation gate: no half-enabled validation

Until the validation cutover, `main` keeps today's behaviour: the node never rejects a block or header on ledger or header grounds, and no partial rule set is turned on. Transactions are the exception (Elder, 2026-12-25): until M7.8.9, the live M7 mempool fails closed and rejects every transaction (VNODE-551), so vibe never accepts or relays a tx it has not validated. Module 4.1 removes the old validation hook and the permissive flag, which changes nothing because the hook never rejected.

**Validation goes live in one checkpoint (C2), through the C2 train:** 6.9d (block path: ChainSel, LedgerDB, header validation), 3.17b (its own step right after 6.9d), 8.9 (tx path: mempool `applyTx`), 7.7.12c (network wiring), 7.11b (outbound relay), then 7.13 (client header validation). Elder set this order on 2026-12-26. Their prerequisites must all be merged *and verified*.

**Before the C2 train can merge:**

| System | Modules | What must be true |
|---|---|---|
| Serialization | 1.1-1.13 | Strict decoders, original-bytes hashing; 1.12's full-preview-history check: 0 decode failures, every header hash equals Haskell's ImmutableDB index hash, every block passes `verify_block_integrity`, every TxId equals Haskell's |
| Ledger | 4.1-4.25 incl. 4.9b | Every rule on the path (UTXO, UTXOW, UTXOS, CERTS, GOV, LEDGER, LEDGERS, BBODY, TICK, EPOCH/NEWEPOCH/HARDFORK) has passed its oracle differential. 4.21 green on at least 10k txs at PV10 and PV11 **including script txs** (identical verdicts and `ApplyTxError` bytes). 4.25 Mithril A-to-B replay gives byte-equal NES and tables, and its 1,000-block `tick_then_reapply` replay equals `db-analyser --store-ledger`. |
| Plutus | 5.10 | 1.71 conformance corpus passes with zero skips; the Conway `translations.cbor` goldens match |
| Consensus | 3.8, 3.9, 3.11, 3.13, 3.14, **3.15, 3.16**, 3.17 | gen-header vectors 100%; zero rejections replaying at least 3 recent preview epochs and preprod; ExtLedgerState goldens (3-field) byte-identical |
| Storage | 2.6, 2.7, 2.13 | Cutovers in; Byron goldens decode |
| ChainDB | 6.2-6.7 | Haskell storage-model traces replay identically |
| Mempool | 8.7 | `MempoolTimeoutConfig` semantics match; capacity by bytes and by time |
| Network | 7.8, 7.9, 7.10 | Standalone modules verified against Haskell peers on the devnet |
| Conformance | 0.9, 0.10b, 0.11, 0.12 | Green on `m7.int.c2` |
| Timing | timing gate | Gate met on the devnet host |

**Before 7.13 (chain-sync client header validation):** 3.9 and 3.17 are verified, and the client accepts 100% of Haskell-accepted headers on replay. 3.17b's `InFutureCheck` acceptance moved to 7.13 (Elder, 2026-12-26): 7.13 is where the chain-sync client runs the check, so it is verified there.

**Before 8.15 (forging):** 6.6 `validateFork` is live, so an invalid own block is never served. The forging leadership schedule must equal `cardano-cli query leadership-schedule` over at least 2 epochs before forging keys go into any deploy config.

**Allowed early rejections:** a decode-time rejection (for example, 1.13's strict N2C decode turning a malformed tx into a codec error that closes the connection) may land before C2 only if the same PR shows, with a golden or oracle case, that Haskell 11.2.4 rejects the same bytes at decode time in the same way.

## The timing gate: mempool timeouts make speed a validity question

Mempool timeouts are **on by default** in 11.2.4. `CN/Configuration/POM.hs:943-947` resolves all-unset to soft 1 s, hard 1.5 s, capacity 5 s; a partial set is a config error; and `CN/Run.hs:411-414` always passes `Just MempoolTimeoutConfig`. The semantics (`C/Mempool/API.hs:272-300`): past the soft limit the tx is discarded instead of added; past the hard limit the peer is disconnected; the capacity limit makes the mempool full once the cumulative validation time of its txs exceeds it (one tx may overshoot). Module 2.9 parses the three keys exactly as POM does and 8.7 ports the semantics exactly.

So Haskell 11.2.4 discards a tx whose validation takes longer than 1 s and treats the mempool as full once its txs' cumulative validation time exceeds 5 s. If vibe is much slower, it rejects txs Haskell accepts, or fills earlier. The gate, measured on the devnet host (the Haskell comparison nodes run there too):

1. **Worst-case tx:** a Conway tx with maximum ex-units, maximum size, maximum inputs and maximum reference-script bytes validates (full `applyTx`, phase 1 + phase 2) in **at most 250 ms p99** (25% of the soft timeout).
2. **Typical load:** the mean validation time over the preview/preprod tx mix is **at most 10 ms**, so the 5 s capacity term does not bind before the byte capacity (2 times the max block body, about 360 typical txs).
3. **Blocks:** the largest preview and preprod blocks (by size and by ex-units, taken from the replay corpus) and a **full Conway max-size block** forged on the `conway` devnet (maximum body size and maximum block ex-units, built by 0.12) each apply within the slot budget, and vibe keeps up with preview tip during the C2 soak. No mainnet data is used (D8).

Measurement points: a feasibility benchmark by S5 in Wave A (today's evaluator on a max-budget script, to size the risk early); 5.6 (CEK); 4.21 and 8.9 (full `applyTx`); 0.9 (a timing column on every differential tx). If item 1 or 2 fails at 5.6, module 5.12 (a faster implementation of the same CEK machine) starts the same day (D4).

## Integration checkpoints and the repair soak

**Standing rules**

- `main` is always CI-green. CI is the existing `lint`, `tests` and `docs` workflows; `tests.yml` runs the whole suite, including goldens, CDDL checks and frozen Haskell vectors, in one job of about 5 minutes. Nothing that needs a Haskell node runs in CI. The 0.6 devnet smoke runs on the devnet host under the devnet lock: S0b runs it after each cutover merge and at least daily while `main` is moving, and reports a red smoke to Elder. Stacked trains (C2) merge back to back with no other merge in between.
- Cutover PRs (2.6, 2.7, 6.9, 8.9, 7.12, 7.11, 8.15, 1.14) merge only after their `m7.int.*` rehearsal passes. The rehearsal branches `m7.int.c1`, `m7.int.c2` and `m7.int.c3` are throw-away merges of the candidate PR branches; they are never merged to `main`.
- At each checkpoint, Elder tags `main` (`m7-c1`, `m7-c2`, `m7-c3`) and freezes it for about 48 h while S0b runs the battery. Checkpoint devnet runs hold the devnet lock and are scheduled with Elder in advance; at each checkpoint S0b also runs the `testnet-default` profile once and files its informational gap report.

**Merge order inside Wave 0:** 0.0, 0.1, 3.1, 4.1, the contract PRs (any order), 0.3, 2.8 (`run.py` sections), 8.1 (handshake framework).

| Checkpoint | Target | Merged set | End-to-end Haskell checks (S0b runs them on `m7.int.cN`, then on the tag) | Deployment (ops session) |
|---|---|---|---|---|
| **C0** | about WD11 (2027-01-04) | 0.0-0.3, 0.6 (Haskell nodes, all three profiles, the devnet lock), 0.8 build, 0.10; every contract PR; 3.1, 4.1, 2.8 | Both Haskell nodes forge on `conway`, `conway-experimental` and `testnet-default`. The devnet lock works: a second concurrent run waits, a killed run releases the lock and leaves no `vibe-devnet-*` resources. Oracle decode answers on goldens. The divergence registry runs in strict-xfail mode. The 0.13 sampler measures the Python child process (LIVE-7). | None (preview keeps running as is) |
| **C1** | about WD24 (2027-01-21) | Live: storage 2.1-2.11, 2.13 (incl. the 2.6/2.7 cutovers); 7.2-7.6 (mux, limits, handshake, peersharing/keepalive, txsubmission inbound) with the LIVE-1 interim; 7.7's LIVE-6 interim; 8.1 (N2C V23 handshake). Libraries merged, not live: 1.1-1.13, 3.1-3.12, 4.1-4.20 except 4.9b, 5.1-5.8, 6.2, 6.5, 8.2, 8.3, 8.6 (6.3a, VNODE-696, leaves draft with its acceptance cut to the 0.10b trace replay, the diff algebra, the k=432 memory test and the backends; the ExtLedgerState verification, the TxOut/GetUTxOWhole goldens and the C2 RSS gate move to 6.3b, VNODE-697, which starts after 3.13b; 6.4 stays in draft until 3.14 verifies it). 0.12, 0.13, 0.14 merged. | Devnet (`conway`) with 2 Haskell 11.2.4 nodes + vibe as relay, 6 h: tip-monitor agreement. Both Haskell nodes pull headers and blocks from vibe with no `InvalidIntersection` and no mux/protocol errors (LIVE-5, LIVE-6, TXSUB-ACK regressions). `cardano-cli` 11.2.4 completes the **N2C V23 handshake** with vibe (EVID-1; queries fail closed until C3). 20 times kill -9 **and** LazyFS power-loss (0.14) on the ImmutableDB/VolatileDB recover without intervention. | **Sync-only soak, 72 h** on the preview host, from the existing Mithril data (P3). Memory with the 0.13 sampler (the container's cgroup `memory.current` as the headline, VmRSS and anon/file as breakdowns). **Expected and accepted:** ledger state wrong (LIVE-2, fixed by 6.9), no validation, a full never-pruned mempool (MEMP-3, fixed at C2). **Measured:** tip agreement, no stalls (LIVE-1), memory trend, no task leak (LIVE-6). Public-relay path once the public preview relay infrastructure is back. |
| **C2** | about WD37 (2027-02-09) | The validation-gate set + the C2 train (6.9d, 3.17b, 8.9, 7.7.12c, 7.11b); 7.13 right after | 0.9 tx differential: at least 10k txs plus the short-signature-class mutations (a shortened vkey signature, truncated fields; see [The Challenge](../about/challenge.md)) give identical verdicts, and identical `ApplyTxErr` bytes for every rejection that has one, with a timing column. A mutation that does not decode has no `ApplyTxErr`: the Haskell node ends the LocalTxSubmission connection with a codec `DeserialiseFailure` and sends no `MsgRejectTx` ([N2C gaps](../specs/gaps/miniprotocols_n2c.md), "a tx that does not decode gets no reply"; the live 11.2.4 node does this for a 63-byte signature, m7.0.10b), so its verdict is the stage alone (`undecodable`). 0.11 block differential: Mithril A-to-B, NES and tables byte-equal; forks deeper than 1, duplicates, invalid blocks. 0.12 scenarios s1-s6 + the PV 11 governance hard fork + the max-size Conway block. Haskell storage-model traces replay identically. LIVE-1 to LIVE-4 and LIVE-6 regressions on the new code. Timing gate (preview/preprod and devnet max-size blocks). | **Validation-on soak, at least 5 days** on the preview host. Zero rejections of Haskell-accepted blocks, tip never more than 2160 slots behind, restart and power-loss injections. **Memory gate for 4.4/6.3:** at k = 2160, the mean cgroup v2 `memory.current` of vibe's container at most that of the Haskell 11.2.4 preview node's container on the same host (InMemory backend), sampled by 0.13 over the whole soak. `memory.current` includes the page cache, so sqlite's page cache, any `mmap_size` mapping and the cache of the store and snapshot files all count; VmRSS, `anon` and `file` are recorded as breakdowns (see [Memory Measurement](preview-sync-benchmark.md)). |
| **C3** | about WD48 (2027-02-24) | 8.10-8.18, 1.14, 4.26 (merged ahead of C3: no live-node change), 0.15 | 48 h devnet with 2 Haskell 11.2.4 nodes, vibe forging, on **both** `conway` and `conway-experimental` profiles (one at a time under the devnet lock): every vibe block adopted, zero `InvalidBlock`/`UnexpectedBlockNo`. Leadership schedule equals `query leadership-schedule` over at least 2 epochs. 8.17 `cardano-cli` N2C differential green, including `query tip`. The short-signature probe over N2C gets Haskell's answer: no `MsgRejectTx`, the codec failure ends the connection and nothing reaches the mempool (the live 11.2.4 run in `tests/conformance/vectors/ledger/n2c_submit.jsonl`); decodable probes are rejected with byte-identical `ApplyTxErr`. 0.14 adds **preprod `ValidateAllChunks` power-loss cases** (Byron chunks via 2.13). `testnet-default` gap report (informational; it feeds the upgrade-track plan). | **The 10-day repair soak on preview, starting the day after the C3 tag,** on the tagged C3 commit. Needs a fresh KES key and operational certificate for preview forging (the old KES key has expired). Measures memory against the Haskell preview node (cgroup `memory.current`, as at C2), tip agreement and power-loss recovery. **Preprod deployment:** vibe joins preprod next to a Haskell 11.2.4 preprod node on the preview host, sync-and-validate first, forging once the preview soak is clean; around C3, or earlier or later when Elder says. |
| **Repair soak** | 10 days after the C3 tag | Fix-only on the soaked tag; `main` may take upgrade-track merges meanwhile | Daily: tip monitor, memory comparison, chaos log | A fix is merged to `main`, re-tagged and redeployed; the re-tag restarts the affected measurement. The claim-grade 10-day soak is re-run later on the claim commit, after the upgrade track. |

## Contract-first approach

Wave 0 is about interfaces. Before anyone writes an implementation, each session publishes the *contract* of its system: the types and protocols other systems will call, copied from the matching Haskell `*.API` module. With contracts and fakes merged on day 1 to 3, all thirteen sessions can build in parallel without waiting for each other.

### Kickoff PR and conventions

The kickoff PR (`m7.0.0-rework-kickoff`, S0b, day 1) merges first. It adds `packages/vibe-cardano/CONVENTIONS.md`, a fakes skeleton under `VC/testing/fakes/`, a layering CI test (contract modules import only the stdlib, `typing` and other contract modules), the generated status pages (a mkdocs hook plus one TOML per module under `docs/status/`), a PR template with the Haskell-evidence checklist, and this page together with the [Haskell-fidelity review](haskell-fidelity-review.md). The vendor bump `m7.0.1-vendor-bump-11.2.4` merges **immediately after** it, before any contract PR, so citations in contracts can use `vendor/` paths.

Conventions:

- Contracts follow Haskell's `*.API` modules. **Each type and each Protocol is defined once, in the package that owns it.** There is no separate `interfaces/` package and no second copy of a value type anywhere.
- A contract PR creates the real module at its final path with `typing.Protocol` classes, the real frozen-dataclass value types, and function stubs that raise `NotImplementedError`. Implementing modules fill the stubs in place. Consumers import from the final path from day 1.
- Names are the Haskell names in snake_case. Every symbol's docstring cites its Haskell module, function and line range at the 11.2.4 pins.
- Changing a merged contract takes a PR that updates every consumer at once, or Elder's approval.
- Each owner ships a fake with its contract. Fakes are for consumer unit tests only. A test that uses a fake never counts as "verified against Haskell".
- **When a contract module is verified** (S0b ruling, 2026-12-26). A contract module claims the shape of Haskell's API, not its behaviour, so its verification checks that shape against the pinned Haskell source: every record's fields, in order, and every constructor are Haskell's; every cited module, function and line range exists at the 11.2.4 pins and names that symbol (a citation audit over `vendor/`); any codec it defines matches the goldens; the layering test passes; and its fake exists. Stubs that still raise `NotImplementedError` do not hold it back: filling them, and checking their behaviour against Haskell, is the implementing module's acceptance. A contract module whose card asks for behaviour of its own stays `merged` until that behaviour is checked.

### Contract owners

| Owner (contract, then implementing modules) | Contract modules (final paths) | Haskell API mirrored | Main consumers |
|---|---|---|---|
| S1 (1.0, then 1.1-1.13) | `VC/binary/{decoding,memo_bytes}.py`; `VC/crypto/{dsign,kes,vrf}.py`; `VC/ledger/core/{credential,address,tx_in,keys}.py`; `VC/ledger/eras/conway/{tx,tx_body,tx_out,tx_cert,tx_wits}.py`; `VC/ledger/eras/conway/governance/procedures.py`; `VC/protocol/praos/header.py`; `VC/serialization/{ns,cardano_block,gentx}.py` | Cardano.Ledger.Binary.Decoding, Cardano.Ledger.MemoBytes, Cardano.Crypto.{DSIGN,KES,VRF}.Class, Cardano.Ledger.{Credential,Address,TxIn,Keys}, Cardano.Ledger.Conway.{Tx,TxBody,TxCert,TxWits,Governance.Procedures}, Cardano.Protocol.Praos.BlockHeader, O.C.HardFork.Combinator.Serialisation / O.C.Cardano.Node | everyone |
| S2 (2.0, then 2.1-2.11, 2.13) | `VC/storage/immutable_db/api.py`; `VC/storage/volatile_db/api.py`; `VC/storage/fs/api.py`; `VC/node/configuration.py`; `VC/node/topology.py`; `VC/node/protocol/shelley.py` | O.C.Storage.{ImmutableDB,VolatileDB}.API, System.FS.API, Cardano.Node.Configuration.{POM,Topology}, Cardano.Node.Protocol.Shelley | S6, S3b (3.7), S7 (7.12), S8b, S0b |
| S3a (3.0a, then 3.3, 3.5, 3.6, 3.8-3.11) | `VC/consensus/protocol/{abstract,praos,praos_common,leader,hotkey}.py`; `VC/consensus/header_validation.py`; `VC/consensus/shelley/{block,integrity}.py`; `VC/consensus/forecast.py` | O.C.Protocol.Abstract, O.C.Protocol.Praos(.Common), O.C.Protocol.Ledger.HotKey, O.C.HeaderValidation, O.C.Shelley.Ledger.{Block,Integrity}, O.C.Forecast | S2 (2.2, 2.7), S6, S7, S8b |
| S3b (3.0b, then 3.2, 3.4, 3.7, 3.12-3.17) | `VC/consensus/hardfork/cardano/{eras,protocol_params,node}.py`; `VC/consensus/hardfork/history/*`; `VC/consensus/hardfork/combinator/{state,ledger,protocol,mempool}.py`; `VC/consensus/ledger/extended.py`; `VC/consensus/{blockchain_time,in_future_check}.py` | O.C.Cardano.Block, O.C.HardFork.History, O.C.HardFork.Combinator.{State,Ledger,Protocol,Mempool}, O.C.Ledger.Extended, Cardano.Node.Protocol.Cardano, O.C.BlockchainTime.WallClock.HardFork, ChainSync.Client.InFutureCheck | everyone |
| S4a (4.0a, then 4.1, 4.2, 4.21, 4.22, 4.25) | `VC/ledger/core/{base_types,coin}.py`; `VC/ledger/small_steps.py`; `VC/ledger/eras/conway/pparams.py`; `VC/ledger/api/mempool.py`; `VC/ledger/eras/shelley/api/validation.py` | Cardano.Ledger.{BaseTypes,Coin}, Control.State.Transition.Extended, Cardano.Ledger.Conway.PParams, Cardano.Ledger.Api.Mempool / Shelley.API.Mempool, Shelley.API.Validation | S1, S3a/b, S5, S6, S8a, S8b |
| S4b (4.0b, then 4.3, 4.4, 4.18-4.20, 4.24) | `VC/ledger/core/state/*.py`; `VC/ledger/eras/shelley/ledger_state.py`; `VC/ledger/eras/conway/governance/{state,proposals,enact}.py`; `VC/ledger/eras/{shelley,conway}/{transition,genesis}.py`; `VC/ledger/eras/shelley/api/forecast.py`; `VC/ledger/api/state_query.py` | Cardano.Ledger.Shelley.LedgerState, Cardano.Ledger.State.*, Conway.Governance.{,Proposals,Internal}, Shelley/Conway Transition + Genesis, Shelley.API.Forecast, Cardano.Ledger.Api.State.Query | S3a/b, S6, S8a |
| S5 (5.0, then 5.2, 5.8, 5.9a/b, 5.10) | `VC/plutus/core/data.py`; `VC/ledger/core/plutus/{language,cost_models,evaluate}.py`; `VC/ledger/eras/conway/tx_info.py` | PlutusCore.Data, Cardano.Ledger.Plutus.{Language,CostModels,Evaluate}, Cardano.Ledger.Conway.TxInfo | S1 (1.6, 1.9, 1.10), S4a (4.8, 4.9b) |
| S6 (6.1, then 6.2-6.7, 6.9) | `VC/storage/chain_db/api.py`; `VC/storage/ledger_db/api.py`; `VC/storage/chain_db/{follower,iterator}.py` types; `VC/storage/chain_db/chain_diff.py` | O.C.Storage.ChainDB.API (the record at `C/Storage/ChainDB/API.hs:180-522`, copied field by field; the Peras fields are NEW and absent), O.C.Storage.LedgerDB.API (`C/Storage/LedgerDB/API.hs:291-382`, `:495-504`) | S7, S8a, S8b |
| S7 (7.0, then 7.1-7.13) | `VC/network/block.py`; `VC/network/anchored_fragment.py`; `VC/network/mux/api.py`; `VC/network/blockfetch/consensus_interface.py`; `VC/network/txsubmission/mempool.py` | ouroboros-network-api Ouroboros.Network.{Block,AnchoredFragment}, Network.Mux, Ouroboros.Network.BlockFetch.ConsensusInterface, Ouroboros.Network.TxSubmission.Mempool.Reader / Inbound writer | everyone |
| S8a (8.0a, then 8.1, 8.6) | `VC/network/handshake/api.py`; `VC/network/node_to_client/version.py`; `VC/consensus/ledger/query.py` (types only) | Ouroboros.Network.Protocol.Handshake, Ouroboros.Network.NodeToClient.Version, O.C.Ledger.Query + HFC.Query | S7 (7.4), S0b |
| S8b (8.0b, then 8.3, 8.5, 8.7-8.9, 8.15, 8.16, 8.18) | `VC/mempool/api.py`; `VC/consensus/ledger/supports_mempool.py`; `VC/forge/api.py`; `VC/node/kernel_api.py`; `VCore/resource_registry.py` | O.C.Mempool.API (the record at `C/Mempool/API.hs:114-231`, copied field by field, with `MempoolTimeoutConfig(soft, hard, capacity)`), O.C.Ledger.SupportsMempool, O.C.Shelley.Node.Forging / Block.Forging, O.C.NodeKernel, Control.ResourceRegistry | S7 (7.6, 7.11), S8a (8.10, 8.11), S2 |
| S0a (0.2) | `vibe/tools/oracle/types.py` (vibe-tools) | none (test tooling: oracle toolbox, ledger oracle, CDDL validator, golden-case registry, devnet handles, tip monitor, memory sampler) | every session's verification step |

Fakes (one file per owner, in `testing/fakes/`): `FakeImmutableDB`, `FakeVolatileDB`, `SimHasFS` (a port of `simHasFS` for fault injection), `FakeChainDB` (backed by an `AnchoredFragment`), `FakeLedgerDB` (golden `ExtLedgerState` bytes), `FakeMempool` (allow-list), `FakePlutusEvaluator` (golden verdict table), `fixed_epoch_info` (a real implementation), `FakeHeaderValidator` (golden headers only), `FakeLedgerOracle` (recorded oracle answers), `FakeClock`.

### Naming and layout conflicts (one canonical owner each)

Package layout mirrors cardano-ledger: one core package and one package per era holding types *and* rules, at `VC/ledger/core/**` (cardano-ledger-core) and `VC/ledger/eras/<era>/**` (cardano-ledger-<era>). No other ledger package roots exist. Within a package, S1 owns wire types and codecs; S4a/S4b own rules, state and the in-state compact forms.

| # | Concept | Canonical owner and location | Former duplicate, now dropped |
|---|---|---|---|
| 1 | Era index (`CardanoEra`, block tags 0=EBB 1=Byron ... 7=Conway, 8=Dijkstra mapped to `UnsupportedEra`) | **3.2**, `VC/consensus/hardfork/cardano/eras.py` | serialization 1.7 `VC/serialization/era.py`; 1.7 imports `CardanoEra` |
| 2 | Plutus `Data` | **5.2** `VC/plutus/core/data.py`; the ledger MemoBytes wrapper (`Data era`, `BinaryData`, `Datum`) is **1.6** `VC/ledger/core/plutus/data.py` | plutus `plutus/ledger/data.py` |
| 3 | `CostModels`, `Language`, `get_language_view` | **5.8** at `VC/ledger/core/plutus/{language,cost_models,language_view}.py` | serialization 1.9/1.10 copies |
| 4 | `HotKey` | **3.10** `VC/consensus/protocol/hotkey.py` | mempool-forge module 4 (retired) |
| 5 | Leader credentials (KES/VRF/opcert loading; no fabrication on failure) | **2.9** `VC/node/protocol/shelley.py` `read_leader_credentials` (Cardano.Node.Protocol.Shelley, with the Haskell `--shelley-*` flags), using **1.2**'s decoders | `forge/credentials.py` (retired with 8.4) |
| 6 | `AnchoredFragment`, `Point`, `Tip` | **7.0/7.1** `VC/network/anchored_fragment.py`, `VC/network/block.py` | chaindb 6.2 copy; any `Point`/`ORIGIN` elsewhere (8.2 deletes the N2C copies) |
| 7 | `ExtLedgerState` (+ apply, + CBOR, + `PerasState`) | **3.13** type/apply, **3.14** disk codec, at `VC/consensus/ledger/extended.py` | chaindb 6.8 (retired); LedgerDB V2 (6.3) is generic over the ledger type |
| 8 | `VC/consensus/shelley/ledger.py` (Shelley ledger glue) | **3.12** creates it; **4.25** owns it afterwards and adds apply/reapply | - |
| 9 | Block body bytes vs header match | **1.12** owns body bytes (`hash_alonzo_seg_wits`, body size, the `AlonzoBlockBody` forge constructor); **3.8** owns `block_matches_header`, `verify_block_integrity`, `verify_header_integrity`; **8.8** owns `VC/forge/block.py` and calls both | 1.12's `VC/eras/integrity.py` |
| 10 | Config and genesis | **2.9** parses `config.json` and owns credential loading; **3.7** reads the genesis files, checks their hashes, builds `CardanoProtocolParams` and writes the typed genesis parsers; **4.18** owns those afterwards and adds `inject_into_test_state` | duplicate genesis parsing in 2.9 and 4.18 |
| 11 | `Nonce`, `ActiveSlotCoeff`, `ProtVer`, `UnitInterval`, `BoundedRational`, `Url`, `Network`, `Globals`, `Coin`, `CompactForm Coin` (types **and** CBOR) | **4.1** `VC/ledger/core/{base_types,coin}.py`; **3.6** owns only `FixedPoint`/`taylorExpCmp` and the leader check | 3.3's `Nonce`, 3.6's `ActiveSlotCoeff`, 1.4's `base_types`/`coin` |
| 12 | Handshake framework | **8.1** (merges first); **7.4** rebases and adds the N2N table and bundle | network 7.4 framework claim |
| 13 | Linked-thread supervisor | **8.16** at `VCore/resource_registry.py` (Control.ResourceRegistry analogue) | storage 2.8 keeps only the call site |
| 14 | Snapshot decode layering | **6.4** container (directory, meta, CRC, tables, naming by tip slot, newest-valid restore, pruning); **3.14** HFC telescope + `HeaderState` (+ `PerasState`) into `ExtLedgerState`; **4.19** `NewEpochState` codec | - |
| 15 | Plutus oracle | **0.2** toolbox framework; **5.0** adds the `uplc` 1.71 sidecar as a plug-in | separate harnesses |
| 16 | Credentials, addresses, `TxIn`, keys | **1.4** `VC/ledger/core/{credential,address,tx_in,keys}.py` | S4b's in-state forms convert from these, never redefine them |
| 17 | Conway governance types | **1.9** owns the wire types (`GovAction`, `ProposalProcedure`, `VotingProcedures`, `Voter`, `GovActionId`, `Anchor`); **4.3** adds only `GovActionState`, `Proposals`, `EnactState`, `RatifyState` | 4.3's copies of the procedure types |
| 18 | `PParamsUpdate` and its CBOR | **4.2** `VC/ledger/eras/conway/pparams.py`; 1.9 consumes it inside `ParameterChange` | 1.9's `pparams_update.py` |
| 19 | `TxOut` | **1.8** wire `BabbageTxOut` and decoder; **4.4** the compact/MemPack in-state form, converting from 1.8's type | - |
| 20 | Mempool reader/writer for TxSubmission | **7.0** types (ouroboros-network); **8.7** the consensus-side adapters | the mempool-contract placement of the types |

### Key rulings that override the system briefs

- **Retired modules.** 6.8 extledgerstate (moved to 3.13/3.14); 8.4 hotkey (moved to 3.10 and 2.9); 2.12 trace-namespace (EVID-14 is NEW).
- **New, split and renamed modules.** 0.10b oracle-extras (every extra oracle endpoint the "done" criteria need, a `gen-header` tool built from `ouroboros-consensus-cardano/app/GenHeader/` in ouroboros-consensus, and Haskell storage-model traces; due WD12). 1.13 gentx-codecs ships codecs only and edits no protocol, mempool or node file; on N2C a decode failure is a codec error that terminates the connection, never `MsgRejectTx`. 1.15 pre-conway-tx-decoders moved from DEFER-LOW to repair (Elder, 2026-12-25): decode-only `GenTx` decoders for Shelley, Allegra, Mary, Alonzo, Babbage and Dijkstra, each at its own `eraProtVerLow`, plus the HFC's `matchTx`, so an other-era tx in the N2C/N2N envelope gets Haskell's era-mismatch answer instead of a different decode verdict. Decode only: Dijkstra validation still fails loudly until the upgrade track. 1.14 legacy-serialization-removal (Wave E) deletes the legacy serializers after 6.9, 7.12 and 8.9 merge. 2.13 byron-block-decode adds Byron main-block, header and EBB decode so `ValidateAllChunks` (`C/Storage/ImmutableDB/Impl/Parser.hs:95-175`) can parse preprod's Byron-era chunks after an unclean shutdown. 4.9 is split into 4.9a (UTXOS structure, critical path) and 4.9b (phase-2 wiring). 5.12 cek-native exists only if the timing gate fails. 8.16 is the thread supervisor (starts day 1); 8.18 is the node-kernel record (lands last).
- **Genesis mode (Elder, 2026-12-29).** Decision D1's `GenesisMode` refusal is reversed: Genesis mode is repair, as 11.2.4 runs it, under the M7.3.19 umbrella (VNODE-783). New modules: 3.19 genesis-mode (parts a-e: config, GSM library, GSM wiring, Genesis node kernel, acceptance), 3.20 genesis-density-disconnector, 6.10 chainsel-loe, 7.14 chainsync-lop-historicity, 7.15 chainsync-jumping, 7.16 genesis-blockfetch, 7.17 outbound-connections-state, 7.18 big-ledger-peers, 0.16 genesis-oracle (a new `genesis-traces` image) and 2.14 deterministic-clock. The pure libraries start now; nothing is wired into the running node until the C2 train and 7.13 merge. The modules, the order and the evidence plan are on the [Genesis mode design](genesis-mode.md) page.
- **Gate statements.** 3.13 makes no call-site edits; header validation goes live only through 6.9 (block path) and 7.13 (chain-sync client); the `ReapplyOnlyEraLedger` placeholder never reaches a live path on `main`; `hfc.validate_block` and its call sites are deleted by 4.1 only; 3.13's 1,000-block preview replay moves to 4.25.
- **ExtLedgerState has three fields in 11.2.4** (`C/Ledger/Extended.hs:120-124`): ledger state, header state and Peras state. The codec encodes a length-3 list and decodes length 2 or 3 (`C/Ledger/Extended.hs:425-490`). Peras *behaviour* stays NEW; only the placeholder state and its CBOR exist.
- **Haskell model traces, not Python model ports, for ChainDB/LedgerDB.** 0.10b runs Haskell's own storage-test reference models and state machines (fixed seeds) in the oracle image and exports command/response traces; vibe must replay every trace with identical responses. 6.6 and 6.9 are also not done until the 0.11 block differential passes with forks deeper than 1, duplicate blocks and invalid blocks.
- **Interim live repairs** (deleted again by the C2 cutovers), so the C1 soak measures something: LIVE-1 (7.4 releases a block-fetch range on `MsgNoBlocks`) LIVE-6 (7.7 answers `FindIntersect` only with a point the client offered, else `IntersectNotFound`, and cancels the per-connection task on demotion), and 7.7.7d (NET-M1: after a fork switch the legacy chain-sync server no longer stalls in `MustReply` with no header and then crashes; added 2026-12-25 by Elder, deleted with the legacy server at 7.7.12). NET-M1 still closes with 7.7.7.
- **Tx relay ordering.** 7.6 (inbound tx submission) merges after 8.3 and must wait on a full mempool as Haskell's `addTx` does. 7.11 (outbound relay) merges inside the C2 train, after 8.9, so vibe never relays txs it has not validated.
- **C2 cutover train.** 6.9d, 3.17b, 8.9, 7.7.12c and 7.11b are stacked PRs, merged back to back in that order (Elder, 2026-12-26) from a green `m7.int.c2`, with no other merge in between. 6.9 owns the minimal `peer_manager.py` swap so `main` stays importable after 6.9 alone. 7.13 follows once its replay gate passes.
- **Epoch-0 devnet initialisation (D3, in scope).** 6.4/6.9 boot from 3.16's initial `ExtLedgerState` when no snapshot exists. Byron-from-genesis replay stays DEFER-LOW.
- **One defect, one code owner.** A defect is owned by the module that deletes the wrong code and makes the right code live. Library modules that provide the replacement are cited in that PR's evidence but do not edit the consumer's files.
- **One owner per shared file per wave.** Anyone else makes only call-site swaps or deletions, lands them early and merges `origin/main` in. After each cutover merge (2.6, 2.7, 6.9, 8.9, 7.12, 8.15, 1.14) the other sessions merge `origin/main` into their branches.

## Cleanup ledger

Each item is deleted by exactly one module.

| Item (dead code, duplicate, crutch or obsolete test) | Deleting module |
|---|---|
| `VC/consensus/{praos.py,chain_selection.py}`, `__init__` re-exports, `validate_checkpoint`/`Checkpoints`, chain-selection/apply_header tests and benchmark | 3.1 |
| `hfc.Era`, `PROTOCOL_VERSION_ERA`, `ERA_MIN_PROTOCOL_VERSION`, `detect_era_transition`, `serialization/block.Era`, `max(0, era_tag-1)` arithmetic, LSQ ad-hoc era numbering | 3.2 |
| `VC/consensus/{praos_state,nonce}.py`, `praos_state.json` legacy oracle, `VIBE_USE_LEGACY_PRAOS_ORACLE`, `run.py` oracle branch, 7 nonce/praos test files | 3.3 |
| The praos nonce cache: `praos_state.cache.json`, the praos cache save in `chaindb.py`, the cache constants in `VC/consensus/praos_state.py`, and the diagnostics that name it (`infra/preview-sync/diagnostics/{diagnose_inspect_tvar,diagnose_live}.py`) (moved from 3.3 and 3.14 on 2026-12-25: 3.3 is library-only and left them live; VNODE-710, gate `test_gate_no_nonce_cache`) | 6.9 |
| `hfc.EraParams`, `MAINNET_TRANSITIONS`, `HFCState`, `slot_to_epoch_hfc`, `PastHorizonError`, `invariant_check` | 3.4 |
| Inline VRF tiebreak in `chaindb.py`, persisted `vrf_output` plumbing | 3.5 |
| `crypto/vrf.certified_nat_max_check`, `forge/leader.py`, Decimal/float leader tests | 3.6 |
| Hard-coded mainnet defaults and the Shelley-only genesis reader in `node/__main__.py` | 3.7 |
| Old `validate_header`, `HeaderValidationParams` mainnet defaults, `_blake2b_256` header hashing, `StakeDistribution` | 3.8 |
| `crypto/ocert.validate_ocert` duplicate, duplicate `slot_to_kes_period` | 3.9 |
| Mithril block-replay nonce bootstrap (`bootstrap_praos_nonce*`, `_extract_nonce_fields`), praos diagnostics scripts (`infra/preview-sync/diagnostics/{simulate_praos,diagnose_praos_divergence,diagnose_freeze}.py`, with `VIBE_IMMUTABLE_DIR`) | 3.14 |
| `NodeConfig.initial_pool_stakes` heuristic | 3.16 |
| `slot_arithmetic.py`, `SlotClock`, every `slot // epoch_length`, `VC/consensus/hfc.py` (file) | 3.17 (4.1 adds the CI grep guard) |
| `hfc.validate_block` and its call sites, `VIBE_PERMISSIVE_VALIDATION`, `permissive_validation` | 4.1 |
| Flat pycardano validators `VC/ledger/{shelley,allegra_mary,alonzo,alonzo_types,babbage,babbage_types,conway,conway_types}.py` | 4.2-4.12 by function; files gone by 4.21 |
| Dead strict cert path `ledger/shelley_delegation.py:202-609` | 4.10 |
| Dead `epoch_boundary.py` parts; `consensus/rewards.py` | 4.13; 4.14 |
| `ledger/{delegation,shelley_delegation,stake_credential}.py`, `consensus/{snap,epoch_boundary,journal}.py`, Mithril positional ledger decoders, the pycardano and cbor2 submodules once nothing imports them (D2; 0.1 removes cbor2 earlier if it is already unused). The pycardano *dependency* stays: vibe-node builds on Elder's pycardano fork (B3). *Done in 4.26:* the three ledger files, `consensus/{snap,epoch_boundary}.py` and the Mithril positional decoders and anchor marker are deleted (`consensus/journal.py` went with 6.9d, `consensus/rewards.py` with 4.14). `vendor/cbor2` was removed by 0.1. `vendor/pycardano` **stays** (Elder, 2026-12-29): no Python imports it, but it is the source of the frozen Haskell-oracle vectors (`test/resources/haskell/ledger_oracle/`, e.g. `conway_tx_decode.json`) the ledger tests and `vibe.tools.oracle.conway_tx_vectors` read, pinned to the same commit as `pyproject.toml`'s pycardano git rev (`tests/conformance/test_vendor_pins.py::test_pycardano_gitlink_is_the_pyproject_rev`) | 4.26 |
| `plutus/evaluate.py` glue, uplc#35 property test. (`vendor/uplc` stays: decision B5 made it Elder's uplc fork, the evaluator, and dropped its removal; VNODE-571 comment of 2026-12-22) | 5.10 |
| `plutus/cost_model.py` (5.3 tables, 5.8 types), `plutus/context.py` (5.9a/5.9b), duplicate Plutus types in `alonzo_types.py` (5.8 shim), `PYSECP_SO` crutch in `conftest.py` (5.5b), `VIBE_NODE_ROOT` hack (5.6) | as listed |
| `VC/security.py`, `test_cardano_type_roundtrips` | 1.1 |
| Three Ed25519 backends collapsed to one: PyNaCl (libsodium) for Ed25519 and KES after a differential test against Haskell; the native extension is VRF-only (B4) | 1.2 (1.10 drops its last caller) |
| `VC/serialization/{block,transaction}.py`, `_normalize_cbor_types`, `_cbor_dumps`, `_tx_hash`, their tests and cbor benchmarks; any remaining re-encode hash path | 1.14 |
| Invented ImmutableDB format, in-memory hash index | 2.1-2.4 |
| The Mithril copy-and-convert import, `VIBE_MITHRIL_SNAPSHOT`, `VIBE_MITHRIL_SNAPSHOT_PATH` | 2.7 |
| Old VolatileDB | 2.6 |
| `recovery.py` | 2.8 |
| `VIBE_COLD_SKEY`/`VIBE_COLD_VKEY` (a hot node must never hold the cold signing key; Haskell never reads it) in `node/__main__.py:111`, `cli.py:111` and the preview-sync compose mount; every env var that has a Haskell CLI flag (`--database-path`, `--socket-path`, `--port`, `--host-addr`, `--topology`, `--config`, `--shelley-kes-key`, `--shelley-vrf-key`, `--shelley-operational-certificate`) is replaced by that flag; `VIBE_STRICT_SYNC` in the compose file | 2.9 (the devnet compose's copy goes with 0.6's regeneration) |
| Peak-RSS metric | 2.11 |
| `chaindb.py` (old), `ledger_seq.py`, `chain_follower.py`, the lossy in-RAM Arrow `storage/ledger.py` and the rest of the Arrow storage code (the UTxO tables are sqlite tables since A1 was revised on 2026-12-22; VNODE-566), `node/ledger_updater.py`, `sync/replay.py`, `replay.checkpoint.json` + CBOR companions, `add_block_inline`, `_legacy_open_chain_db_and_ledger` seam, `_snapshot_loop`, `VCore/storage/{interfaces,memory}.py`, `run.py` boot crutches | 6.9 |
| `_maybe_advance_immutable`, dead `advance_immutable`, `set_immutable_tip` empty-header entry, 2k-capped `get_blocks` | 6.7 |
| `chain_follower.find_intersect` ORIGIN fallback and the per-connection task leak (interim) | 7.7 (file deleted by 6.9) |
| `peer_manager.py` live paths (single chain-sync peer, shared range queue, `VIBE_STRICT_SYNC`), client halves of `chainsync_protocol.py`/`blockfetch_protocol.py`, `peer_tip_tvar` | 7.12 |
| N2C V16-V20 table and non-bit-15 encoders, `RefuseReasonDecodeError` NameError, fire-and-forget N2C tasks | 8.1 |
| Duplicate `local_X.py`/`local_X_protocol.py` codecs, invented `MSG_*`/`QueryType` constants, duplicate `Point`/`ORIGIN` | 8.2, 8.6 |
| Flat `TxMeasure`, `capacity_bytes=2*90112`, `split_by_size`, `available_bytes` | 8.3 |
| `evict_expired`, the cross-loop `asyncio.Lock`, `MempoolEvent` callbacks, no-op `TxValidator` snapshot/restore, `_compute_tx_id` | 8.7 |
| `forge/block.py` defaults `(11,0)`/90112, `_build_block_body`, hard-coded `\x82\x07\x85` | 8.8 |
| `mempool/validator.py`, `LedgerTxValidator`, `current_slot=0` in `run.py` | 8.9 |
| LTS/LTM/LSQ server classes; `local_chainsync*.py`; the flat `[0, era, bytes]` framing | 8.10-8.14 |
| `node/forge_loop.py` (whole file), `is_forge_ready`, `_replay_complete`, `crypto/kes.kes_update` duplicate, KES/opcert fabrication fallbacks, `docs/specs/gaps/vnode-416-phase-2b.md`, `infra/preview-sync/scripts/forge_watcher.sh` (`VIBE_CONTAINER`) | 8.15 |
| `daemon=True` threads | 8.16 |
| `kernel.py` ledger copies (`_cred_stakes`, `_delegation_state`, snapshot ring, `rotate_snapshots`, `unwind_journal`, `bootstrap_snapshots_from_mithril`), the `stake_oracle.json` read and mount | 8.18 |
| Ogmios tests, `eval_pycardano` + CLI | 0.2 |
| `test_power_loss.py`, `test_crash_recovery.py`, `test_golden_vectors.py`, test `diagnostics/`, `docs/reference/test-inventory.md` and `test-parity-matrix.md` (replaced by a page generated from the divergence registry) | 0.3 |
| `test_cddl_conformance.py` | 0.5 |
| Unpinned or stale oracle images, devnet on 10.4.1, hand-written devnet genesis/config, `uv run` entrypoint, any devnet step in CI workflows | 0.1, 0.6 |
| Self-referential tests | Each owning module deletes its own; **0.15** gates that none remain (EVID-11) |

EPOCH-08 and EPOCH-09 close with 6.9 (registry), not with the deletions above: 6.9 is the swap that stops the live path from mutating the kernel's epoch, stake and cert globals per received block, and from gating SNAP on being near the tip. The kernel copies (8.18) and `forge_loop.py`'s copies (8.15) are deleted after C2 as dead code. Until they are, no reader of them may decide a verdict: from 6.9 on, the forge's leader check reads stake and nonces from the LedgerDB tip's ledger view (or the copies are fed from it), never a copy that 6.9 stopped updating. 6.9's acceptance shows this. (Settled between the lanes, 2026-12-25.)

## After the repair: upgrade track, NEW and DEFER-LOW

### Upgrade track

**Goal (D1):** vibe runs on whatever the **latest stable cardano-node release** is at claim time, on that release's **`cardano-testnet`-default devnet**, next to two Haskell nodes of that release; that devnet and release are what the claim instructions use. Today that means 11.2.4's Dijkstra-from-epoch-0 devnet; it will likely mean 11.3 or later by the time the repair lands. Repair-first still holds: none of this enters a Wave 0 to E module.

**Planning.** The upgrade track gets its own planning pass as Wave E begins, with its own modules, estimate and checkpoints. Inputs: S0b's weekly release watch (release notes, version pins, N2N/N2C version tables, era and protocol-version changes), the `testnet-default` gap reports from each checkpoint, and the known items below. If a newer stable release ships before the claim, the claim targets that release and its `cardano-testnet` defaults.

| Area | Items |
|---|---|
| New era | Dijkstra / PV 12 era rules, translations and forging (CPH-20, BHFC-13); PlutusV4 and batch-7 builtins as far as Dijkstra needs them; the `cardano-testnet`-default devnet (Dijkstra from epoch 0, `ExperimentalHardForksEnabled: true`, `TestDijkstraHardForkAtEpoch: 0`) as the verification target |
| Headers and protocol | The Praos2/Leios header format (CPH-20), header protocol version 11.7 (11.3), and whatever header and protocol changes the latest release brings |
| cardano-node 11.3 behaviour | Ledger snapshot encoding v2; N2N V17; N2C V24 (N2C-17); config format 4; Conway 1.25 LEDGERS/TICKF changes; anything else in the 11.3 release notes |
| Later releases | Every change in a newer stable release that its default devnet or the Haskell node's protocol set (N2N and N2C versions, miniprotocols such as Leios) requires, per the challenge rule that protocol scope follows the Haskell node at claim time |
| Re-verification | Vendor bump to the target release; oracle image rebuild; re-run of the conformance batteries; the claim-grade 10-day soak on the claim commit |

### NEW: post-rework, do not build now

| Area | Items |
|---|---|
| Eras, protocols, node versions | Leios EB mempool measures and other Leios behaviour not required by the upgrade track's target release; Peras (cert/vote DBs, object diffusion, ChainDB Peras fields; only the `PerasState` placeholder and CBOR stay) |
| Peer selection beyond Genesis | Churn, `monitorLedgerStateJudgement` and `jobVerifyPeerSnapshot`, the hot-peer demotion policy, the bootstrap monitors, the connection manager and accept limits (the rest of NET-15). **Genesis mode itself moved to repair on 2026-12-29** (Elder, VNODE-783): GSM, LoE, GDD, LoP, CSJ, the historicity check, Devoted BlockFetch, the trusted-state signal and big ledger peers are modules M7.3.19, M7.3.20, M7.6.10, M7.7.14 to M7.7.18, M7.0.16 and M7.2.14; see [Genesis mode design](genesis-mode.md). RUN-19 closes with M7.3.19, NET-15 with M7.7.18 (the Genesis slice; the rest above is recorded as a gap against M7.3.19) |
| Protocol versions and APIs | N2N V16, TxSubmission inbound V2 (unless the upgrade track's target release needs them); cardano-rpc / gRPC (N2C-18); LSQ BlockQuery tags vibe never answered (decode only, fail closed) |
| Ledger extras | The `V2LSM` ledger tables backend (11.2.4 has no V1/LMDB backend), snapshot-converter; block-diffusion pipelining (tentative headers); ledger events, `evalTxExUnits`, canonical ledger state, Agda conformance |
| Node features | Checkpoint *enforcement*, `MultipleDbPaths`, kes-agent, dmq-node |
| Tracing | Trace-dispatcher namespace alignment (EVID-14) |
| Tooling | Antithesis/Moog onboarding (tests stay seed-deterministic) |

Until the upgrade track lands, the repair code **fails loudly** on Dijkstra, snapshot encoding v2 and unknown versions instead of guessing. A faster CEK (5.12) is **not** NEW: if the timing gate needs it, it is repair of an existing capability (D4).

### DEFER-LOW: genesis-only repair, after the repair waves

| Item | Module |
|---|---|
| TPraos validation (CPH-9, CRYPTO-M1) | 3.18 |
| Byron ledger, PBFT, Byron witnesses (BHFC-2, CRYPTO-16) | 4.27 |
| Alonzo/Babbage TxInfo | 5.11 |
| Pre-Conway full STS sets, PPUP/MIR/genesis delegations; mid-chain era translations of a non-empty Byron UTxO | - |
| LedgerDB `initFromGenesis` from Byron (the epoch-0 devnet case is in scope, D3); EBB-specific ChainSel paths; Byron N2N payloads; pre-Conway LSQ/`ApplyTxErr` era arms; Byron GenTx forging | - |
| A Byron-start devnet profile; a preprod genesis-sync differential | - |

Byron block, header and EBB decoding for the ImmutableDB/VolatileDB parsers is **no longer deferred** (module 2.13).

## Coverage

All **298 IDs** (the review's 289 findings, 269 in its system sections and 20 in its conformance-evidence section, plus the eight live-sync findings LIVE-1 to LIVE-8, plus NET-19, found after the review by the M7.7.3 limits differential) are mapped to exactly one owner. The mapping was machine-checked at the plan: 297 mapped, 0 unmapped, 0 double-mapped; NET-19 was added to M7.7.6 on 2026-12-24.

| Bucket | Count | IDs |
|---|---|---|
| Rework modules | 289 | see the generated module table |
| Upgrade track | 3 | CPH-20, BHFC-13, N2C-17 |
| DEFER-LOW | 4 | CPH-9, CRYPTO-M1 (3.18); CRYPTO-16, BHFC-2 (4.27) |
| NEW | 2 | N2C-18, EVID-14 |

| Session | Findings closed |
|---|---|
| S0a | 2 |
| S0b | 12 |
| S1 | 26 |
| S2 | 25 |
| S3a | 28 |
| S3b | 21 |
| S4a | 23 |
| S4b | 20 |
| S5 | 17 |
| S6 | 36 |
| S7 | 28 |
| S8a | 26 |
| S8b | 29 |

Reconciled 2026-12-24: CRYPTO-15 closes with m7.8.15 (S8b), not m7.1.2 (S1); PLU-M3 with m7.1.11 (S1), not m7.5.2 (S5); NET-19 (found after the review) with m7.7.6 (S7). Reconciled 2026-12-25: BHFC-1 closes with m7.1.14 (S1), the network path; m7.2.13 (S2) closed its decode and storage half. Reconciled 2026-12-25 (later): LTX-MISS-2 closes with m7.8.7 (S8b), whose 8.7c swaps the bundle from null_mempool to the 8.7b reader/writer, not m7.7.6 (S7). Reconciled 2026-12-29: Genesis mode moved from NEW to repair (Elder, VNODE-783), so RUN-19 closes with m7.3.19 (S3b) and NET-15 with m7.7.18 (S7, the big-ledger-peer slice Genesis needs; the rest of NET-15 stays NEW, recorded as a gap against m7.3.19).

**Residual risk:** library work and the module that makes a fix live are different PRs. The closing PR must cite the library modules' Haskell evidence; the library PR must not claim the finding.

## Decisions

Elder Millenial decided D0 to D11 on 2026-12-21.

| # | Question | Decision |
|---|---|---|
| D0 | Merge PR #150 first | **Done.** Merged to `main` as merge commit `7d1840d`; `20f9a80` is an ancestor of `origin/main`. Every module branches from `origin/main` at or after `7d1840d`. |
| D1 | Devnet and claim target | **"Whatever the latest is":** the latest stable cardano-node at claim time and its `cardano-testnet` defaults (today 11.2.4, a Dijkstra/PV 12 chain from epoch 0). The repair (Waves 0 to E) still targets 11.2.4 Conway behaviour, verified on the `conway` profile. Getting to the latest release's default devnet is the upgrade track, planned separately and fed by S0b's weekly release watch. 0.6 keeps `conway` and `conway-experimental` and adds `testnet-default` (expected to fail until the upgrade track; checkpoint-only gap report). |
| D2 | Remove the pycardano/cbor2 submodules | **Approved** once nothing imports them (0.1 / 4.26). `vendor/cbor2` was removed by 0.1. **Amended 2026-12-29 (Elder): `vendor/pycardano` stays** as the source of the frozen Haskell-oracle vectors (`test/resources/haskell/ledger_oracle/`), pinned to the same commit as `pyproject.toml`'s pycardano git rev; `tests/conformance/test_vendor_pins.py` checks both and that the vectors exist. |
| D3 | Epoch-0 devnet initialisation | **In scope** (6.4/6.9 + 3.16). |
| D4 | Faster CEK if the timing gate fails | **Approved:** S5 may start 5.12 the same day the timing gate fails at 5.6. |
| D5 | Holidays | **No holidays; work straight through.** The WD calendar is weekdays only with no holiday gaps (WD1 = Monday 2026-12-21). |
| D6 | Lanes as sessions | **Yes:** S0a/S0b, S3a/S3b, S4a/S4b and S8a/S8b run as separate sessions. |
| D7 | Machine and devnet cap | **Devnets on the devnet host only, never on developer machines or in CI, at most one at a time across all sessions,** through the `flock` lock with a `HOLDER` sidecar; teardown removes only `vibe-devnet-*` resources; host rules (other workloads untouched, no prune, no sudo, preview deployment undisturbed). **2 worktree agents per session.** CI runs unit, golden and offline tests only. |
| D8 | Mainnet rehearsal | **None, and no mainnet deployment:** mainnet is not part of the challenge. Deployments are preview now and preprod later (the ops session, around C3 or when Elder says). Mainnet measurements are replaced by preview/preprod and devnet ones; mainnet configs may still appear in pure unit/HFC tests. |
| D9 | Plane | **Use Plane:** project "vibe-node" (VNODE); one Plane module per system or lane, one work item per plan module. |
| D10 | Fresh preview Mithril download | **Approved once,** if the preview-host inventory (P3) finds the raw preview files gone. |
| D11 | Claim date | **Dropped** ("Let's not worry about that. Let's just grind."). Dates are planning aids; the fallback scope cuts remain an option Elder may invoke. |

### Open questions

- **Q1: How is the oracle image distributed? Resolved 2026-12-21.** Elder is not concerned about CI using the oracle for now, so there is no registry push and the default stands: S0a distributes the 11.2.4 oracle/toolbox image with `docker save` / `docker load` and pins the image ID; offline oracle checks run locally and on the devnet host, and CI runs goldens, CDDL and frozen vectors only. (Without a registry, CI's offline-conformance lane cannot use the oracle unless CI builds the image itself, which is slow, or the lane runs on the devnet host.)
- **Q2: Keep the `conway-experimental` profile?** The plan keeps it, because it verifies 3.7's handling of `ExperimentalHardForksEnabled` (a repair item), alongside `conway` and `testnet-default`. Elder may drop it to save devnet time; C3 would then run `conway` only.

## Technology decisions (2026-12-22)

!!! warning "Technology replacements now need Elder's explicit approval"
    Plan v1 to v3 replaced technologies Elder had already chosen without asking him first. Examples: deleting the Arrow UTxO store (Elder later chose sqlite for the UTxO himself, on benchmark evidence: row A1), porting cbor2 and pycardano in-house instead of fixing Elder's forks, replacing the uplc evaluator, and cancelling the VNODE-17, VNODE-18 and VNODE-20 memory plans. From now on, **any replacement of a library, storage engine or runtime model needs Elder's explicit approval** before a module starts it. Each change in the technology inventory stays blocked until Elder marks it approve, reject or modify. Where these decisions conflict with an earlier row on this page, the decision here wins.

The guiding rule is **prefer existing tools and Elder's forks over in-house ports.** Elder's forks are [cbor2](https://github.com/theeldermillenial/cbor2) (maintained branch `cardano/6.1.5`), [pycardano](https://github.com/theeldermillenial/pycardano) and [uplc](https://github.com/theeldermillenial/uplc). Behaviour must still match Haskell byte for byte, and memory is pass/fail: match or beat the Haskell node's average memory over 10 days, measured as the node container's total cgroup v2 `memory.current`, page cache included (decided 2026-12-22; VmRSS and anon/file are breakdowns; see [Memory Measurement](preview-sync-benchmark.md)). "Forced?" is **yes** only when the current technology gives different bytes, validity or protocol behaviour than Haskell. Row IDs (A1 to D4) are the technology inventory's IDs. They are separate from the plan decisions D0 to D11 above.

### A. Memory and storage

| # | Thing | Before | Plan wanted | Forced? | Elder's decision |
|---|---|---|---|---|---|
| A1 | UTxO store | Arrow table with a lossy schema (coin only), read fully into RAM, plus a Python dict TxIn→row index | Python dict of TxIn→TxOut bytes plus per-state diff dicts; delete Arrow | No (only the lossy schema and the k-state structure are) | **One sqlite ledger store (decided 2026-12-22, decision 1).** The UTxO tables are a stdlib `sqlite3` table keyed by `TxIn` (tx id + index big-endian, Haskell's `Ord TxIn`) holding the full `TxOut` bytes, in the node's single sqlite store under `<db>/ledger/` with the account maps (A3), the stake snapshots and the DRep pulser sets, all covered by one version label. The V2 LedgerDB keeps per-state diff layers for the last k states above the tables at its anchor. Elder first kept Arrow (a memory-mapped file sorted by TxIn, a compact NumPy index, VNODE-19) and then chose sqlite on the evidence of the [UTxO store benchmarks](benchmarks/utxo-store.md): committed memory is a wash, but a mapped file refills RSS to the whole file between flushes at mainnet-like rates while sqlite stays at its page cache, and sqlite brings in-place updates and a crash-safe WAL we would otherwise write. The store follows Haskell's V2 handle design (each forker pins its version, as V2 duplicates a `LedgerTablesHandle`), and each ledger snapshot carries its own copy of the tables. Built by 6.3 (VNODE-528, the table-group and backend seam) and 6.4 (VNODE-535, importing Haskell's tables file); 6.9 (VNODE-566) deletes the Arrow storage code. See [Data Architecture](data-architecture.md). |
| A2 | UTxO inside `NewEpochState` (#191) | UTxO only in Arrow | UTxO also in NES as an `immutables.Map` HAMT (~311 B/entry) | No: Haskell V2 leaves the NES UTxO field empty | **Rejected.** The UTxO stays out of NES and is read through the tables (A1). |
| A3 | Accounts, delegation and stake maps | Python dicts in RAM | HAMT maps in an in-RAM NES; VNODE-18 parked | No | **Restore VNODE-18:** keep the NES shape and CBOR, but back the big maps (accounts, instant stake, DReps, delegations) with disk-backed storage loaded at epoch boundaries: a stdlib `sqlite3` store (decided 2026-12-22, 4.4b). **Decided 2026-12-22:** the mark, set and go stake snapshots become tables of the same store, built by SQL aggregation from the account and instant-stake tables and rotated mark to set to go by renaming the tables; only `PoolDistr` and the per-pool aggregates stay in RAM. The DRep pulser's per-DRep delegator sets go in the store too (both 4.4c). Small maps (pools, protocol parameters) are plain containers: no `immutables` anywhere (decided 2026-12-22). |
| A4 | ImmutableDB hash index | Global in-RAM dict, one entry per block | Haskell's in-RAM LRU of 250 chunk indexes; VNODE-20 cancelled | No (the cache size is a Haskell config parameter) | **Restore VNODE-20's intent:** Haskell's index files, read through mmap, with a small cache. |
| A5 | VolatileDB | Every volatile block's bytes in RAM, one file per block | Haskell's `blocks-N.dat` files, no block bytes in RAM; VNODE-17 cancelled | No | **Approved,** optionally with VNODE-17's small LRU on top. |
| A6 | ImmutableDB on-disk format | Our own format; Mithril DB copied and converted | Haskell's chunk/primary/secondary format; Mithril DB opened in place | No | **Approved.** |
| A7 | Ledger snapshot files | Arrow IPC, per-boot counter names, no chain point | Haskell's snapshot format (state file plus tables) | Reading Haskell's: yes. Writing our own: no | **Read Haskell's snapshots** for the Mithril boot; **write** the state in Haskell's format, with the UTxO tables as a copy of the sqlite ledger store's tables (A1): each snapshot carries its own tables. |
| A8 | Value-object technology | Mixed | Frozen `slots` dataclasses for every Haskell record; the M6.3 benchmarks (VNODE-95 to 99, 15) parked | No | **Run the VNODE-96 to 98 benchmarks now** on the hot types (TxIn, TxOut, accounts, header entries); packed bytes are allowed behind the same names (msgspec was rejected on 2026-12-22: frozen `slots` dataclasses stay; see [Value-Type Benchmarks](benchmarks/value-types.md)). |
| A9 | vibe-core generic layer (VNODE-101) | Generic storage, mux and STM protocols in vibe-core | Delete the vibe-core storage interfaces | No | **Keep vibe-core.** Haskell-shaped classes can satisfy thin generic Protocols at no runtime cost. |

### B. Libraries

| # | Thing | Before | Plan wanted | Forced? | Elder's decision |
|---|---|---|---|---|---|
| B1 | CBOR decoder (#178, merged) | cbor2pure and pycardano | Own port of cardano-ledger-binary | **Yes:** cbor2 accepts and rejects different bytes; Haskell rejects duplicates by version | **Approved, built on the cbor2 fork.** The generic, spec-level CBOR pieces go into the cbor2 fork (`cardano/6.1.5`), written so they can go upstream: a token-level reader with byte offsets, iterative (non-recursive) decoding, a duplicate-key policy and reporting, and well-formedness and preferred-serialization checks. vibe-node keeps only the cardano-ledger-binary layer: version gates and named records. |
| B2 | CBOR encoder | `cbor2pure.dumps` | Own port of the ledger-binary encoder | No: what is forced is hashing original bytes and byte-identical output | **Approved as recommended.** The cbor2 fork does the encoding (pre-encoded splicing is added there if it is missing); the Cardano helpers in vibe-node stay thin and are checked by golden bytes. |
| B3 | pycardano in node paths | Decoding, hashing, validators | Own ledger types | **Yes:** re-encoded hashes, wrong decoding | **Build on pycardano (Elder's fork); do not replace it.** pycardano supplies the types. vibe-node adds what pycardano lacks: ledger state storage, the rules, the Haskell-structured LedgerDB and ChainDB, and pparams storage. Fixes go into the fork: original-bytes hashing, strict decoding, Conway gaps. The merged and open type PRs (#164, #172, #189, #190, #191) are audited against pycardano. |
| B4 | Ed25519 (#179) | Three backends: OpenSSL (`cryptography`), PyNaCl, pycardano | libsodium through our own extension | **Yes:** edge-case signature verdicts must match libsodium | **Approved with PyNaCl** for Ed25519 and KES, after a differential test against Haskell's verdicts. #179 narrows to a VRF-only extension. |
| B5 | Plutus evaluator | Vendored `uplc` | Own port of plutus 1.71 | **Yes:** wrong results, missing PV 11 builtins | **Fork uplc and fix it there.** The work in #181, #182 and #183 moves into the fork. |
| B6 | Native CEK | None | A C or Rust CEK only if the timing gate fails (plan decision D4) | No | **Backlog.** Plan a native CEK in Rattle (Anthropic's verified, Rust-like language, a research preview) or in Rust. Open questions: whether Rattle can build a library Python can call; Rattle targets x86-64 Linux only, so it would not build on non-x86-64 development machines; and its research-preview status. |
| B7 | Plutus crypto bindings | python-secp256k1 over a host library, pyblst | The same bindings, pinned | No | **Approved** (pin the binding versions). |

### C. Runtime model

| # | Thing | Before | Plan wanted | Forced? | Elder's decision |
|---|---|---|---|---|---|
| C1 | Thread supervision (#177) | Unlinked daemon threads, 5 s joins | Haskell-style linked threads, through CPython async-exception injection and SIGUSR2 | Partly: a dead thread must take the node down | **Keep #177 as it is:** `ResourceRegistry` with linked threads through async-exception injection, plus `fork_linked_task`. |
| C2 | Storage API style (#171, #174) | Async methods doing blocking I/O | Synchronous, thread-safe methods under an RWLock; the LedgerDB handles async | No | **Approved.** One style is picked for the LedgerDB handles before 6.3, so the backend is not written twice. |
| C3 | Atomic state publication (6.6) | Home-made STM with torn reads | One immutable snapshot swapped under the chain-selection lock | **Yes:** readers must never see a torn tip or ledger | **Approved.** |
| C4 | Rollback model | Undo journals (inverse deltas, `maxlen` 2160) | Keep k states with shared structure | No | **Approved,** with A1's design keeping memory low. |
| C5 | Reward and DRep calculation | Computed at once at the epoch boundary | Chunked "pulsing" across the epoch, as Haskell does | No (results are identical) | **Approved** (chunked pulsing). |
| C6 | Leader check | Decimal/float | Port of Haskell's FixedPoint `taylorExpCmp` | **Yes:** boundary cases decide leadership differently | **Approved.** |
| C7 | Side files | JSON nonce cache, `stake_oracle.json` taken from a Haskell node, replay checkpoint | All state in the LedgerDB | **Yes:** the oracle files make vibe-node depend on a Haskell node | **Approved.** The oracle and side files were only ever a temporary testing fix. |

### D. Operator surface

| # | Thing | Before | Plan wanted | Forced? | Elder's decision |
|---|---|---|---|---|---|
| D1 | Config and CLI | `VIBE_*` env vars, `VIBE_PEERS` | `cardano-node run` flags, `config.json` and `topology.json` | No, but the evaluator will run Haskell-style configs | **Approved.** This includes the official 11.2.4 envelope config format, `bootstrapPeers` and a loud refusal of `GenesisMode`. The `VIBE_*` env vars are dropped. *2026-12-29:* the `GenesisMode` refusal is reversed: Elder chose to implement Genesis mode as 11.2.4 runs it (M7.3.19, VNODE-783, [design](genesis-mode.md)). The refusal stays until M7.3.19e, which first accepts only `LocalRootsOnly` topologies and lifts it fully after M7.7.18. |
| D2 | Container process | `uv run` wrapper as PID 1 | The venv's python directly | No | **Approved** (one process fewer; RSS is measured on the real process). |
| D3 | Package layout | Mixed | Paths mirroring the Haskell modules | No | **Approved** (in progress). |
| D4 | Test oracle (#168, merged) | Ogmios | The Haskell 11.2.4 tool binaries | No | **Approved.** Ogmios is no longer required: conformance runs against the Haskell node and its tools directly. |

Elder approved D1 to D5 as recommended. The technology inventory has only four operator-surface rows, so there is no separate D5 row.

The deviations these decisions keep are recorded in the [gap analysis](../specs/gap-analysis.md#deliberate-deviations-found-in-the-2026-12-21-review) and the per-system [gap documents](../specs/gaps/index.md).

## How this plan was reviewed

An internal critique of plan v1 raised 31 items (blockers, majors and minors); all 31 were accepted, and v2 and v3 of the plan incorporate them.
