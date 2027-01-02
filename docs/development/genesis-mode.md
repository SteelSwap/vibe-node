# Genesis mode (M7.3.19): design

**Status: decided, in progress** (2026-12-29). Elder Millenial chose to implement
`ConsensusMode: GenesisMode` as cardano-node 11.2.4 runs it, reversing the kept divergence D1
([rework plan](rework-plan.md), decisions). Umbrella: M7.3.19, Plane VNODE-783. The pure libraries
start now; nothing is wired into the running node until the C2 train and M7.7.13 merge, and the
loud start-up refusal of `GenesisMode` stays until M7.3.19e. Decisions are in §7.

**Sources.** Only the Haskell cardano-node 11.2.4 ecosystem, at the pins `main` records:
ouroboros-consensus `88ae3dbc`, ouroboros-network `f4bf3dd0`, cardano-node `20629111` (tag 11.2.4).
Every Haskell line below was read at those pins with `git show <pin>:<path>`. Other sources: the
Ouroboros Genesis paper and consensus's vendored Genesis design doc, and vibe-node's own code on
`main` and on the unmerged C2 train (`m7.7.11b-txsubmission-outbound-swap`). No other node
implementation was consulted.

## At a glance

A syncing node does not trust the longest chain it happens to see. Genesis mode makes it compare
peers by chain *density* in a window after their fork point, and holds chain selection back
until every peer has had its say. The Genesis State Machine (GSM) decides when that caution
applies:

```mermaid
stateDiagram-v2
  [*] --> PreSyncing: no young CaughtUp marker
  [*] --> CaughtUp: marker younger than 20 min
  PreSyncing --> Syncing: trusted peers (HAA) hold
  Syncing --> PreSyncing: HAA lost
  Syncing --> CaughtUp: every peer idle, no better candidate
  CaughtUp --> PreSyncing: tip older than 20 min + 0-300 s
  note right of PreSyncing
    LoE = the immutable tip:
    selection stops k blocks ahead
  end note
  note right of Syncing
    LoE = GDD's shared prefix;
    GDD, LoP, CSJ, historicity check
    and Devoted BlockFetch run
  end note
  note right of CaughtUp
    LoE off, GDD/LoP/CSJ idle,
    fetch mode Deadline;
    marker written, snapshots no longer delayed
  end note
```

| Piece | What it does | vibe module |
|---|---|---|
| GSM | PreSyncing / Syncing / CaughtUp, the `gsm/CaughtUpMarker`, the ledger-state judgement | M7.3.19b, 19c |
| LoE (Limit on Eagerness) | ChainSel never selects more than k blocks past the peers' common prefix | M7.6.10, 19d |
| GDD (Genesis Density Disconnector) | disconnects peers whose chain is sparser after the fork point | M7.3.20 |
| LoP (Limit on Patience) | a leaky bucket per peer: a peer that stops delivering new valid headers is dropped | M7.7.14 |
| Historicity check | drops a peer that serves a chain tip older than 37 h while not CaughtUp | M7.7.14 |
| CSJ (ChainSync Jumping) | one dynamo downloads headers; the other peers only confirm jump points | M7.7.15 |
| Devoted BlockFetch | fetches from one peer at a time, rotating on starvation | M7.7.16 |
| Trusted state (HAA) | when the outbound peer set counts as trustworthy | M7.7.17, M7.7.18 |
| Configuration | `ConsensusMode` and `LowLevelGenesisOptions` with 11.2.4's defaults | M7.3.19a |
| Evidence | Haskell's own Genesis tests run in a new oracle image; a deterministic clock | M7.0.16, M7.2.14 |

## Citations

Citation abbreviations (all at the pins above):

| Tag | File |
|---|---|
| GSM | consensus `ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/GSM.hs` |
| NG | consensus `.../ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/Genesis.hs` |
| NK | consensus `.../ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel.hs` |
| NODE | consensus `.../ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs` |
| RP | consensus `.../ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/RethrowPolicy.hs` |
| GOV | consensus `ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Genesis/Governor.hs` |
| CSC | consensus `.../Ouroboros/Consensus/MiniProtocol/ChainSync/Client.hs` |
| ST / J / HC | consensus `.../MiniProtocol/ChainSync/Client/{State,Jumping,HistoricityCheck}.hs` |
| LB / UAF | consensus `.../Ouroboros/Consensus/Util/{LeakyBucket,AnchoredFragment}.hs` |
| CI | consensus `.../MiniProtocol/BlockFetch/ClientInterface.hs` |
| CS / CDBT / ARGS / IMPL / BG / API / PATHS | consensus `.../Storage/ChainDB/Impl/ChainSel.hs`, `Impl/Types.hs`, `Impl/Args.hs`, `Impl.hs`, `Impl/Background.hs`, `API.hs`, `Impl/Paths.hs` |
| CM / FM | network `cardano-diffusion/api/lib/Cardano/Network/{ConsensusMode,FetchMode}.hs` |
| CGT / CMO / CCH / CPS | network `cardano-diffusion/lib/Cardano/Network/PeerSelection/{Governor/Types,Governor/Monitor,Churn,Governor/PeerSelectionState}.hs` |
| CDC / CPOL | network `cardano-diffusion/lib/Cardano/Network/Diffusion/{Configuration,Policies}.hs` |
| DG / BST / BCS | network `ouroboros-network/lib/Ouroboros/Network/BlockFetch/{Decision/Genesis,State,ClientState}.hs` |
| LP / LPU / GBL | network `ouroboros-network/.../PeerSelection/LedgerPeers.hs`, `.../LedgerPeers/Utils.hs`, `.../Governor/BigLedgerPeers.hs` |
| POM / ORPH / TOP / RUN / CCA | cardano-node `cardano-node/src/Cardano/Node/{Configuration/POM,Orphans,Configuration/TopologyP2P,Run,Configuration/CardanoConfigAdapter}.hs` |

vibe paths are under `packages/vibe-cardano/src/vibe/cardano/` unless stated.

---

## 1. Intent

1. **GenesisMode runs as it does in cardano-node 11.2.4.** That means every component the official
   configuration turns on, with Haskell's defaults, its thread structure and its transaction
   boundaries. GSM, LoE, GDD, LoP, CSJ, the historicity check, Devoted BlockFetch and the
   trusted-state (Honest Availability) signal from peer selection all run as Haskell runs them.
2. **The official configurations start unmodified.** The 11.2.4 mainnet config is
   `"Consensus": {"ConsensusMode": "GenesisMode"}` with no `LowLevelGenesisOptions`
   (cardano-node `configuration/cardano/mainnet-config.json:4-6`). vibe's byte-for-byte copies of the
   official preview and preprod configs say the same
   (`infra/preview-deploy/haskell-preview/config/config.json:4-5`,
   `tests/conformance/vectors/node/configs/preprod/config.json:4-5`). Only
   `testnet-template-config.json:4` is `PraosMode`. vibe refuses GenesisMode at start-up today
   (`node/__main__.py:93-98`, decision D1 in `docs/development/rework-plan.md:636`), and the
   preview-sync compose rewrites the official config to PraosMode
   (`infra/preview-sync/docker-compose.preview-sync.yml:28-53`). Criterion 1 (a mainnet sync from
   Mithril or genesis) and criterion 2 (forging on preview/preprod) are run with these configs.
3. **Default flags follow 11.2.4 exactly, including its quirks.** These are in §2.1: the era- and
   k-independent 4320-slot default CSJ jump, the fixed 133 200 s historicity cutoff, the dead `BlockFetchGracePeriod`
   flag, and the BlockFetch Genesis switch keyed on LoE/GDD rather than on `ConsensusMode`.
4. **Earlier debugging "in genesis mode".** In the repo, that can only have been the **Haskell**
   preview relay. Its config is the book config byte for byte, so it runs GenesisMode
   (commit 15e1c199, `infra/preview-deploy/haskell-preview/config/config.json:5`). vibe has never
   run GenesisMode. Before M7.2.9 (e60fffa7) vibe read no `ConsensusMode` at all (its
   configuration was `VIBE_*` env vars), so it ran Praos-only logic whatever the official config
   said. The preview-sync override forces PraosMode. That Haskell relay is useful as a live GenesisMode oracle (§5).

Out of scope for M7.3.19: Peras (weights are empty in 11.2.4), the full NET-15 governor beyond the
slice Genesis needs (§3, M7.7.18), and Dijkstra.

---

## 2. The Haskell architecture

### 2.1 What is on by default

**Config parsing (cardano-node 11.2.4).**
- `ConsensusMode` key (POM:398), default `PraosMode` (POM:835, CM:28-29).
- `LowLevelGenesisOptions` key (POM:410), default `defaultGenesisConfigFlags` (POM:839,
  NG:88-99). JSON parser ORPH:49-59: `EnableCSJ`, `EnableLoEAndGDD` and `EnableLoP` each default
  `True` (ORPH:52-54). `BlockFetchGracePeriod`, `BucketCapacity` (Integer), `BucketRate` (Integer,
  then `fromInteger @Rational`, NG:188), `CSJJumpSize` (SlotNo) and `GDDRateLimit` (DiffTime) are
  optional (ORPH:55-59).
- `makeNodeConfiguration`: `PraosMode -> Nothing`, `GenesisMode -> Just flags`, then
  `ncGenesisConfig = mkGenesisConfig mGenesisConfigFlags` (POM:957-963). In PraosMode every flag is
  ignored.
- The envelope dialect goes through cardano-config and the adapter (CCA:162, :180-186,
  :228-232, :282-295) and maps the same fields. cardano-config itself is not vendored, so its own
  defaults for an envelope with no low-level object are unverified (Q7: to be measured on the 11.2.4 binary).
  **This is the path every official config takes**: the 11.2.4 mainnet config and vibe's copies of
  the preview and preprod configs are all envelopes (`"$schema"` + `"Configuration"`), so for the
  official configs the effective `EnableCSJ`/`EnableLoEAndGDD`/`EnableLoP` values come from
  cardano-config's decoder of `Cfg.GenesisMode flags` (CCA:184-186), not from ORPH:49-59. vibe's
  envelope port passes `LowLevelGenesisOptions or {}` on to the ORPH-style parse
  (`node/cardano_config.py:739`), which assumes the two agree. ORPH:49-59 is verified only for the
  legacy flat dialect.

**`mkGenesisConfig`** (NG:108-190):

| Field | `GenesisMode`, no low-level options | `PraosMode` (`mkGenesisConfig Nothing`, NG:109-120) |
|---|---|---|
| LoE + GDD | `LoEAndGDDEnabled`, GDD rate limit 1.0 s (NG:144-147, :185, :190) | disabled |
| CSJ | enabled, jump size `2 * 2160` = 4320 slots, era- and k-independent (NG:136-143, :182, :189) | disabled |
| LoP | enabled, capacity 100 000 tokens, rate 500 tokens/s (NG:127-135, :174-175, :187-188) | disabled |
| Historicity cutoff | `3*2160*20 + 3600` = 133 200 s, always set and not configurable (NG:148-151) | `Nothing` (no check) |
| `gcBlockFetchConfig` grace | 10 s (NG:168, :186) | 0 |

**Quirks to copy, not fix:**
- **`BlockFetchGracePeriod` has no effect.** Nothing outside NG reads `gcBlockFetchConfig` at the pin.
  The node installs `defaultBlockFetchConfiguration` (NODE:981), whose Genesis grace period is a
  constant 10 s (CDC:89-99), in both modes.
- **BlockFetch's Genesis switch follows the LoE/GDD flag, not `ConsensusMode`.**
  `toConsensusMode LoEAndGDDDisabled = PraosMode` (NK:534-537), and that feeds
  `readFetchModeDefault` (NK:511-517). Peer selection uses `ncConsensusMode` (RUN:466, CGT:84-116).
  So `GenesisMode` with `EnableLoEAndGDD: false` fetches the Praos way but uses Genesis peer
  targets and the Genesis trusted-state rule.
- **The Genesis fetch mode has no 1000-slot rule.** With LoE/GDD on, `mkReadFetchMode` maps
  `TooOld -> GenesisFetchMode` and `YoungEnough -> PraosFetchMode FetchModeDeadline`
  unconditionally (FM:27-31). Neither the bootstrap flag nor the slot distance is read; those
  belong to `praosFetchMode` only (CI:102-129).
- **The decision loop runs every 40 ms in `GenesisFetchMode`, 10 ms in Praos fetch modes**
  (`bfcDecisionLoopIntervalGenesis = 0.04`, `bfcDecisionLoopIntervalPraos = 0.01`, CDC:95-96;
  chosen per iteration, BST:102-106). The upstream peer simulator sets both to 0
  (consensus-test `Test/Consensus/PeerSimulator/BlockFetch.hs:155-156`).
- **Topology in GenesisMode** (TOP:90-108, :139-140):
  - `bootstrapPeers` are dropped, with a warning: the topology's `extraConfig` becomes
    `DontUseBootstrapPeers` (TOP:104-108). The trustable-peer validity check runs first, on the
    original topology (TOP:63). The same parse runs on a topology reload (RUN:721), and
    `rnGetUseBootstrapPeers` and the governor's bootstrap flag both read the parsed value
    (RUN:387, :430). **Consequence: in GenesisMode the bootstrap row of the trusted-state table in
    §2.2 is unreachable.** Only `LocalRootsOnly` or the big-ledger-peer row can make the HAA hold.
  - A relay (no protocol file) with no ledger peers, or with ledger peers but no
    `peerSnapshotFile`, gets a warning.
  - An unreadable peer snapshot is fatal in GenesisMode **at start-up only**. `oops` is `error`
    when `isStartup` and a traced error on reload, and PraosMode only traces it (RUN:757-773).
    Independently of the mode, a wrong network magic or a `GenesisPoint` snapshot is fatal at
    start-up (RUN:776-781), and a snapshot older than `useLedgerAfterSlot` throws
    `LedgerPeerSnapshotTooOld` (RUN:786-791).
- **Sync targets while TooOld** (CDC:55-64): root 0, known 150, established 10, active 5; big ledger
  peers known 100, established 40, active 30. `MinBigLedgerPeersForTrustedState` = 5 (CDC:77-78,
  POM:833).

### 2.2 What runs in PraosMode too

| Component | PraosMode behaviour | Where |
|---|---|---|
| GSM thread `"NodeKernel.GSM"` | forked unconditionally; PreSyncing/Syncing/CaughtUp, marker file, `HasBeenCaughtUp` | NK:331-334 |
| `writeGsmState` | one transaction: state TVar, `recordGsmState`, and every chain-sync handle's `cschOnGsmStateChanged` | NK:318-323 |
| Snapshot delay | no delay until the first CaughtUp, sticky afterwards | NODE:896-907, BG:375-394 |
| `varOutboundConnectionsState` | starts as `UntrustedState`; diffusion writes it whenever it changes | NK:275, CGT:150-159 |
| Fetch mode | Praos `praosFetchMode`: BulkSync while bootstrap peers are configured and the judgement is TooOld, else the 1000-slot rule | CI:102-129 |
| LoP machinery | the bucket wraps every client with `dummyConfig`; the leak thread never starts; `TraceGaveLoPToken` is still emitted | CSC:377, LB:248-251, CSC:1976-1994 |
| CSJ hooks | `noJumping`: every handle is `Disengaged DisengagedDone`; `rotateDynamo` is wired and does nothing | J:275-284, CSC:418-435, CI:302-303 |
| BlockFetch grace timer | `registerDelay 10 s` re-runs the decision in every mode | BST:150 |
| Churn mode, hot-peer demotion, bootstrap monitors | run | CCH:217-221, CPOL:18-50, CMO:392-683 |

In PraosMode the GSM never changes the selected chain. LoE stays `LoEDisabled` (ARGS:136), no GDD
thread runs, and LoP, CSJ and the historicity check are off (NG:108-120, NODE:575-579).

**Trusted state (the HAA signal), every mode** (CGT:59-118, `readAssociationMode` CGT:184-203):

| Association mode | Bootstrap | Mode | Trusted iff |
|---|---|---|---|
| `LocalRootsOnly` (no ledger peers, peer sharing off, no or empty bootstrap peers) | any | any | every established peer is a trustable local root (the empty set counts) |
| `Unrestricted` | `UseBootstrapPeers` | Praos in practice (GenesisMode's topology parse drops bootstrap peers, TOP:104-108) | established ⊆ bootstrap ∪ trustable local roots, and at least one active bootstrap peer |
| `Unrestricted` | none | Praos | **never** (CGT:107-108) |
| `Unrestricted` | none | Genesis | active big ledger peers ≥ `MinBigLedgerPeersForTrustedState` (5) (CGT:111-116) |

Two consequences for vibe:
- A PraosMode node on the official preview topology (ledger peers on, `bootstrapPeers` listed) is
  in the bootstrap row. It is trusted only while **every** established peer is a bootstrap peer or
  a trustable local root. Haskell's governor keeps it so: while `requiresBootstrapPeers` it turns
  off the progress-making actions (CGT:170-171). vibe's static connector has no such governor
  (NET-15). If it establishes any other peer, such as a public root, a faithful GSM stays in
  PreSyncing, never writes the marker and never delays snapshots, while Haskell reaches CaughtUp.
  17b computes the rule faithfully over what the connector establishes, and records the
  difference as a gap ([networking](../specs/gaps/networking.md#networking-the-governor-stand-in-keeps-the-outbound-connections-state-from-the-connectors-events)).
  19c hands the kernel's variable to 17b's governor (`run._kernel_peer_selection`), so the GSM
  reads what the governor writes; a node that also dials a public root while `TooOld` stays
  untrusted, which is the networking gap, not a GSM one.
- An Unrestricted PraosMode node with no bootstrap peers is never trusted, so its GSM stays in
  PreSyncing for good: no marker, no snapshot delay, LSJ `TooOld` for ever. 19c must reproduce
  that too, not "fix" it. It does (`test_without_an_haa_writer_the_gsm_stays_in_pre_syncing`).

### 2.3 GSM (GSM:181-437)

- **Initial state** (GSM:181-207): no `gsm/CaughtUpMarker` gives PreSyncing. A marker whose ledger
  tip is younger than 20 min (`llrnMaxCaughtUpAge`, NODE:1142) gives CaughtUp. A marker that is too
  old is removed, then PreSyncing.
  - "Ledger tip" is the ChainDB's current ledger (NK:490-494), so it is the selection **after**
    initial chain selection. In GenesisMode that selection is k-capped (§2.4), because the GSM
    state is not known yet when the ChainDB opens.
  - A tip slot past the ledger's translation horizon counts as too old (`PastHorizon -> Already`,
    GSM:494-497).
  - The `gsm/` directory is mounted on the **volatile** DB's file system
    (`cdbsHasFSGsmDB = mkVolFS (RelativeMountPoint "gsm")`, ARGS:244). With split DB paths it is
    under the volatile path.
  - `HasBeenCaughtUp` starts `Nothing`, and `awaitHasBeenCaughtUp` retries until the kernel
    records the first state (GSM:588-605, NK:495). Snapshot requests made while the ChainDB opens
    wait for that record (ARGS:96-102).
- **PreSyncing → Syncing** when `isHaaSatisfied` (GSM:281-288).
- **Syncing**, in one transaction: the HAA is lost, so go to PreSyncing, `orElse`
  `blockUntilCaughtUp` (GSM:290-304). `blockUntilCaughtUp` needs a non-empty handle map, **every**
  peer `csIdling`, and every candidate to intersect the selection and not be preferred over it
  (GSM:377-407; the comparison is `shouldSwitch . preferAnchoredCandidate`, NK:289-302).
- **Entering CaughtUp**: `writeGsmState CaughtUp`, then touch the marker, then sleep 20 min
  unconditionally (GSM:305-315).
- **Leaving CaughtUp**: when the ledger tip's slot onset plus 20 min plus a 0-300 s bonus is past,
  re-armed whenever the header-fragment head changes (GSM:317-375, bonus GSM:330-338). The bonus is
  drawn once per `blockWhileCaughtUp` call and reused across re-arms (GSM:333-340). The order is
  remove the marker, then `writeGsmState PreSyncing` (GSM:271-279). CaughtUp **always exits to
  PreSyncing**.
- **vibe.** The library port is M7.3.19b:
  [the Genesis State Machine library](subsystems/consensus.md#the-genesis-state-machine-library-m7319b).
  Its tests run under the M7.2.14 simulated clock.

### 2.4 The Genesis components (GenesisMode)

- **LoE** (NG:200-278, CS:707-850):
  - Before the kernel installs the real action, the ChainDB opens with `LoEEnabled (Empty AnchorGenesis)`
    (NG:226-247). So initial chain selection on every Genesis start is capped at k blocks past the
    ImmutableDB tip (CS:199-210, IMPL:219-230).
  - The LoE fragment follows the GSM: PreSyncing gives `Empty AnchorGenesis`, Syncing gives the GDD's
    fragment, CaughtUp gives `LoEDisabled` (NG:260-278).
  - ChainSel trims every diff with `trimToLoE` **before** the preference filter (CS:772-782). A
    candidate keeps at most k blocks past the LoE tip, or is cut to its shared prefix (CS:828-850).
  - `ChainSelReprocessLoEBlocks` goes through the same FIFO as blocks and selects postponed blocks
    with no punishment and no trigger point (CS:333-418, CDBT:610-705).
  - **LoE and the immutable tip.** The selection holds at most k blocks past the LoE tip, and the
    ImmutableDB tip is the selection's anchor. So, in Syncing, nothing becomes immutable unless
    every candidate agrees on it. In PreSyncing the sanitised LoE is the immutable tip itself (CS:795-806), so the
    selection stops k blocks ahead and the immutable tip cannot move until the GSM reaches Syncing.
  - **Restart with a young CaughtUp marker.** The node opens in CaughtUp, so:
    - LoE is `LoEDisabled` from the kernel on. The initial chain selection is still k-capped,
      because it ran on the placeholder action (NG:226-247);
    - every peer registers CSJ-disengaged (J:855-856);
    - the LoP is the dummy (CSC:497), the historicity check is off (HC:159), and the fetch mode is
      `FetchModeDeadline` (FM:30).

    If the GSM then leaves CaughtUp (stale tip after 20 min + bonus), LoE, GDD, LoP and the
    historicity check re-engage for every peer. The peers already connected **stay** disengaged
    from CSJ for the life of their connection (J:813-841). Entering CaughtUp makes the GDD watcher
    trigger one `ChainSelReprocessLoEBlocks` (GOV:173-174), so blocks the LoE postponed get
    selected.
- **GDD** (GOV:94-501):
  - A watcher on per-peer `(csLatestSlot, csIdling)` plus the peer key set, rate-limited to 1 s.
    It does nothing in PreSyncing (GOV:171) and reads its snapshot in one transaction
    (GOV:136-148).
  - The LoE fragment is the common prefix of the candidates' suffixes after the immutable tip (the
    selection's anchor), anchored there (`sharedCandidatePrefix`, GOV:294-315). A candidate that
    does not contain the immutable tip counts as empty at the immutable tip (GOV:306-312; this
    includes a CSJ jumper whose candidate lags behind).
  - `densityDisconnect` compares peers over the Genesis window `succ(LoE tip slot) + sgen`, with `sgen`
    taken from the immutable ledger's era summary. Equal density loses (`>=`).
  - It kills by `throwTo DensityTooLow` (CSC:422-456, RP:117/139), and re-triggers ChainSel only when
    the LoE head hash changes.
  - **One peer is never killed.** A kill needs a second peer whose clipped fragment has a
    different oldest point (`lastPoint frag0 /= lastPoint frag1`, GOV:470). With one peer, the
    LoE is that peer's candidate.
  - **A peer on the same chain is not always safe.** Its suffix after the LoE is empty when it lags
    behind the others. The oldest point of an empty fragment is its anchor, the LoE tip, so it
    differs from the other peer's first header and GOV:470 does not protect it. While it is
    not idling and has no header past the window, GOV:467 protects it. Once it idles, it loses
    to a peer that offers more than k headers (GOV:476-486). (Corrected by M7.3.20a; its tests
    trace both cases.)
  - Both GDD traces, including `TraceGDDDisconnected`, are `Debug` severity in 11.2.4 (consensus
    `tracing/Ouroboros/Consensus/Tracing/Consensus.hs:1046`).
- **LoP** (CSC:474-497, :1976-1994, LB):
  - A leaky bucket that is live only in Syncing, refilled to full on every GSM transition.
  - Tokens are granted only for a validated header with a new best block number.
  - The bucket is paused around CSJ instructions, `MsgAwaitReply` and `checkTime`, but **not** during
    header validation. Pausing `checkTime` (CSC:1886-1895) covers the wait at the forecast horizon.
    That wait is how a stalled LoE shows up to a client, so a stalled LoE does not drain buckets.
  - An empty bucket throws `EmptyBucket`.
- **CSJ** (J:239-1103):
  - The roles are a dynamo, an objector and jumpers. Jumps are `CSJJumpSize` slots apart, 4320 by
    default. The bisecting intersection search is one `MsgFindIntersect` with one point per step.
  - **With one engaged peer** there is only a dynamo, which runs ordinary ChainSync
    (`engageClient`, J:875-879). There are no jumpers and no objector, so no jump code runs.
    The jump, objector and bisection paths need at least two engaged peers. BlockFetch's
    `rotateDynamo` does nothing when the dynamo is the only engaged peer (J:906-907, :935-937). A
    dynamo or objector that receives `MsgAwaitReply` disengages, and a new one is elected
    (J:553-566). Once every peer reaches the tip, all of them are disengaged.
  - Engagement is decided once, from the GSM state at registration: a peer that registers while
    CaughtUp stays disengaged (J:842-863).
  - BlockFetch rotates the dynamo on ChainSel starvation.
- **Historicity check** (HC:138-180): on `MsgAwaitReply` and rollbacks, only in PreSyncing and
  Syncing. It fails when `arrival - slotTime > 133 200 s`, strictly, and throws `HistoricityError`
  (CSC:1402-1407, :1585-1590). The check is on wall-clock age, so a peer serving a chain whose tip
  is older than 37 h (a stopped testnet, or a frozen devnet chain, §5) is disconnected the first
  time it answers `MsgAwaitReply` while the node is not CaughtUp.
- **Devoted BlockFetch** (DG:162-619):
  - Used when the fetch mode is `GenesisFetchMode` (LoE/GDD enabled and TooOld, FM:19-32). With
    LoE/GDD enabled and YoungEnough, the mode is plain `FetchModeDeadline` (FM:30).
  - The decision loop runs every 40 ms (CDC:95, BST:102-106).
  - Requests go to one peer at a time, chosen in `PeersOrder`. The best candidate is picked first-wins
    on ties.
  - A starvation demotion fires at `lastStarvation >= start + 10 s`, then `rotateDynamo`.
  - The request goes through `fetchRequestDecision` in BulkSync with concurrency `0`, which bypasses
    every concurrency limit (DG:576-579).
  - The starvation "demotion" only reorders `PeersOrder` (the peer goes to the back) and calls
    `rotateDynamo` (DG:281-298). It is not a peer-selection demotion.
- **Peer selection**:
  - `(GenesisMode, TooOld)` switches to the sync targets (CCH:98-107, CMO:134-142), and Genesis churn
    always uses the long interval (CCH:661-668).
  - `monitorLedgerStateJudgement` starts `jobVerifyPeerSnapshot` on a change to TooOld
    (CMO:517-535, :691-710).

### 2.5 How they connect

```mermaid
flowchart TB
  subgraph DIFF["Diffusion (cardano-diffusion)"]
    GOVN["Peer-selection governor<br/>targets: deadline vs sync (CCH:98-107)<br/>big ledger peers (GBL, LPU)"]
    OCS["outboundConnectionsState<br/>CGT:59-118"]
    GOVN --> OCS
  end

  subgraph KER["NodeKernel"]
    HAA[("varOutboundConnectionsState<br/>NK:275")]
    GSMT["GSM thread NodeKernel.GSM<br/>PreSyncing → Syncing → CaughtUp → PreSyncing<br/>GSM:231-437"]
    MARK[/"gsm/CaughtUpMarker<br/>GSM:514-556"/]
    HBC["HasBeenCaughtUp<br/>snapshot delay NODE:896-907"]
    LOEF[("varLoEFragment<br/>NK:350")]
    GETLOE["getLoEFragment<br/>Pre: Empty Genesis · Sync: varLoEFragment · CaughtUp: off<br/>NG:252-278"]
    GDD["GDD watcher NodeKernel.GDD<br/>sharedCandidatePrefix + densityDisconnect<br/>GOV:94-501"]
    RFM["readFetchMode<br/>toConsensusMode(LoE/GDD flag) NK:511-537"]
  end

  subgraph CSY["ChainSync clients (one per peer)"]
    HND[("handles: csCandidate,<br/>csLatestSlot, csIdling<br/>ST:57-174")]
    LOP["LoP leaky bucket<br/>CSC:474-497"]
    CSJ["CSJ dynamo/objector/jumpers<br/>J:239-1103"]
    HIST["Historicity check<br/>HC:138-180"]
  end

  subgraph CDB["ChainDB"]
    CSEL["ChainSel<br/>trimToLoE before preference<br/>CS:707-850"]
    REP["ChainSelReprocessLoEBlocks<br/>CS:333-418"]
    STV["ChainSel starvation<br/>CDBT:710-742"]
  end

  BF["Devoted BlockFetch<br/>DG:162-619"]

  OCS -- "write on change<br/>NODE:621-625" --> HAA
  HAA -- isHaaSatisfied --> GSMT
  GSMT --> MARK
  GSMT --> HBC
  GSMT -- "cschOnGsmStateChanged<br/>(refill/disable)" --> LOP
  GSMT -- "state at registration" --> CSJ
  GSMT -- "state per message" --> HIST
  GSMT --> GETLOE
  LOEF --> GETLOE
  GETLOE -- cdbsLoE --> CSEL
  HND --> GDD
  HND -- "all idle, no better candidate" --> GSMT
  GDD -- swapTVar --> LOEF
  GDD -- "chainSelAsync if head hash changed;<br/>on CaughtUp" --> REP
  REP --> CSEL
  GDD -- "cschGDDKill: DensityTooLow" --> HND
  GSMT -- "LedgerStateJudgement" --> RFM
  RFM -- GenesisFetchMode --> BF
  HND --> BF
  STV --> BF
  BF -- "rotateDynamo (starvation)" --> CSJ
  GSMT -- LSJ --> GOVN
  RFM -- "churn mode" --> GOVN
```

---

## 3. Module breakdown

The rework plan files Genesis under **NEW: post-rework** (`rework-plan.md:505-510`, findings RUN-19
and NET-15) and the D1 decision requires a loud refusal (`rework-plan.md:636`). Pulling it in needs
new registry rows. The proposal below splits the work across the systems where the Haskell code
lives, with **M7.3.19 as the umbrella**. The umbrella owns the configuration, the GSM, the Genesis
node-kernel wiring, the refusal, and the end-to-end evidence.

Every module below has a row in `docs/status/registry.toml` with `kind = "repair"` and
`labels = ["genesis"]`. RUN-19 closes with M7.3.19 and NET-15 with M7.7.18, the slice of NET-15
Genesis needs; the rest of NET-15 stays NEW (see below). Letter parts follow the module-split rule
([rework plan](rework-plan.md), rule 4): each part has its own Plane card but no registry row and
no status file. The parent's status file is written when its last part lands.

| Module (session) | Haskell counterpart | vibe files changed | Depends on | Size | Evidence |
|---|---|---|---|---|---|
| **M7.3.19 genesis-mode** (S3b, umbrella; findings RUN-19) | see parts | see parts | see parts | L overall | see parts |
| 19a genesis-config | NG:57-198; ORPH:49-59; POM:398-410, :957-963; CCA:180-186, :282-295 | `node/pom.py`, `node/cardano_config.py`, `node/configuration.py`; new `node/genesis_config.py` (`GenesisConfigFlags`, `mk_genesis_config`, `LoEAndGDDConfig`, `CSJConfig`, `ChainSyncLoPBucketConfig`, `HistoricityCutoff`). Correct the false "11.2.4 runs Praos mode" text: `docs/specs/gaps/networking.md:1633-1647`, `blockfetch_state.py`'s `NotImplementedError` text (`:381`, `:422`), milestones.md:612 ("not in 11.2.4"); add the GenesisMode case to `miniprotocols-n2n.md:1130-1133` (accurate for Praos mode, silent on GenesisMode) | none | S | T9 config vectors (§5) |
| 19b gsm-library | GSM:86-605, GsmState.hs:13-21 | `node/gsm.py` (already holds `GsmState` and the `HasBeenCaughtUp` record, GSM:575-605; extend it): `DurationFromNow`, `CandidateVersusSelection`, `GsmView`, `real_gsm_entry_points`, `initialization_gsm_state`, `real_duration_until_too_old`, `MarkerFileView`/`real_marker_file_view`, `TraceGsmEvent`; the Syncing transaction as one STM body (Q9) | M7.2.14 (clock) for its tests only | M | T1(c) frozen GSM runs |
| 19c gsm-wiring (Praos-faithful) | NK:270-334, :488-496, :505-537; NODE:572-580, :896-907, :987, :1142 | `node/run.py` (replace the fixed `PRE_SYNCING` record), `node/kernel_api.py` (`get_gsm_state`, `var_gsm_state`, `get_outbound_connections_state`, `to_consensus_mode`), `node/kernel_fetch.py` (pass the live judgement and `UseBootstrapPeers`), `node/chain_db_open.py`; the chain-sync bracket's `csch_on_gsm_state_changed` signature `(state, time)` | **C2 train merged**; 19b; M7.7.17b | M | T1(c) replay; Praos devnet run comparing `Consensus.GSM` event order with a Haskell node in the same topology; closes the gap "ChainDB never delays its snapshots". **Built 2027-01-01** ([The GSM in the node](subsystems/consensus.md#the-gsm-in-the-node-m7319c)): the GSM runs, but nothing writes the trusted-state signal before M7.7.17b, so the gap is narrowed and renamed "The GSM cannot reach CaughtUp before the trusted-state signal"; the devnet comparison waits for 17b |
| 19d genesis-node-kernel | NG:200-278; NODE:512-513, :541, :575-579; NK:347-365; NTN `mkApps` plumbing of the LoP and CSJ configs (NODE:690-703) | `node/chain_db_open.py` (`set_loe_in_chain_db_args`), `node/run.py`, `node/kernel_api.py` (`var_loe_fragment`, fork `"NodeKernel.GDD"`), `node/n2n_apps.py` (pass the LoP/CSJ configs and the historicity check into `bracket_chain_sync_client`) | M7.6.10, M7.3.20b, M7.7.14b, M7.7.15b, M7.7.16b, 19c | M | T7 node-level replays; T11 |
| 19e genesis-mode-acceptance | node behaviour | `node/__main__.py:check_supported` (first narrowed, then lifted: Q2); `infra/preview-sync/docker-compose.preview-sync.yml` stops rewriting; the D1 gap entry in `docs/specs/gaps/consensus.md:1391-1407` rewritten; devnet GenesisMode profile | 19a-d, M7.7.17b (narrow lift), M7.7.18 (full lift) | L (mostly evidence) | T10/T11 devnet differential; a preview GenesisMode sync next to the Haskell relay |
| **M7.6.10 chainsel-loe** (S6) | API:1122-1152, :616-633; ARGS:91-93, :136; IMPL:219-230, :282, :296; CS:115-266, :333-418, :707-850; CDBT:610-705, :744, :756, :772, :944; BG:682-720; PATHS:73-98 | `storage/chain_db/{args,types,chain_sel,chain_sel_types,background,impl,api}.py`: `LoE` type replacing the `"LoEDisabled"` string; `sanitize_loe_frag` and `trim_to_loe` before the preference filter; k-cap in `initial_chain_selection`; `ChainSelReprocessLoEBlocks` + `ChainSelectionPromise`, a point-less queue write, the reprocess arm of `chain_sel_sync`, `chain_sel_async` | none (Praos-neutral: `LoEDisabled` keeps today's behaviour) | M | T3 (M7.0.16c, VNODE-807): the ledger oracle's e8 LoE ChainDB session and `chainsel_diff`'s LoE extension; vectors from the ChainDB model's `trimToLoE` (`storage-test/.../ChainDB/Model.hs:599-640`) |
| **M7.3.20 genesis-density-disconnector** (S3a) | UAF:253-282; GOV:94-547; CSC:422-456 | new `consensus/genesis/governor.py`; `consensus/util/anchored_fragment.py` (`strip_common_prefix`, beside the other ports of consensus `Util/AnchoredFragment.hs`); the train's `network/chainsync_client.py` `gdd_kill` | 20a pure: none. 20b watcher: train, M7.7.13, M7.6.10, 19c | M | T1(a) pure vectors; T2/T7 `GDD.TriggersChainSelection`, LoE x2, LoE.CaughtUp #1503 |
| 20a | `stripCommonPrefix`, `sharedCandidatePrefix`, `densityDisconnect`, `DensityBounds` (GOV:294-501) | `consensus/genesis/governor.py`, `consensus/util/anchored_fragment.py` | none | S | T1(a) |
| 20b | `evaluateGDD`, `gddWatcher`, `TraceGDDEvent` (GOV:94-285, :526-547); a thread-safe `cschGDDKill` | `governor.py`; `chainsync_client.py:936-939` (`task.cancel()` replaced by the registry's `_throw_to`) | as above | M | T2/T7 |
| **M7.7.14 chainsync-lop-historicity** (S7) | LB (whole module); CSC:342-497, :1269-1282, :1401-1411, :1455-1464, :1584-1591, :1726, :1891-1895, :1976-1994; HC:48-180 | new `consensus/util/leaky_bucket.py` (14a); `network/chainsync_client.py` (real `LoPBucket` handlers, `update_lop_bucket_config`, the pause around `check_time` that the train lacks, `mk_check` for historicity) (14b) | 14a: none. 14b: train, **M7.7.13**, 19c, M7.2.14 | M | T1(b) LeakyBucket under IOSim; T2/T7 LoP x8; **a measurement gate** on per-header validation cost against the 2 ms budget (Q4) |
| **M7.7.15 chainsync-jumping** (S7) | ST:176-313; J:239-1103; CSC:412-462, :1153-1156, :1258-1384, :1502-1522, :1617-1640; CI:302-303 | `network/chainsync_client_state.py` (Dynamo/Objector/Jumper/JumpInfo); new `network/chainsync_jumping.py` (15a); `chainsync_client.py` jump path, `Restart`, `InvalidJumpResponse`, `update_jump_info` in the same transaction as `set_candidate`; `client_interface.py`'s `demote_chain_sync_jumping_dynamo` (15b) | 15a: none. 15b: train, **M7.7.13**, 14b, 19c | L | T2/T7 CSJ x4 (honest-header download bound), CSJ invariants watcher, narrow CSJ test; T11 |
| **M7.7.16 genesis-blockfetch** (S7) | DG:157-619; BCS:795-804; BST:243-263; FM:19-32; NK:511-517, :534-537 | new `network/blockfetch_decision_genesis.py` and the `GenesisFetchMode` dispatch in `network/blockfetch_state.py` (16a); `node/kernel_fetch.py`, `kernel_api.to_consensus_mode` keyed on the LoE/GDD flag, `client_interface.read_fetch_mode_default` docstring (16b) | 16a: none. 16b: train, 19c; the `rotateDynamo` call is a no-op until 15b | M | T8: `fetchDecisionsGenesisM` vectors, the `fetch-genesis` family of the `genesis-traces` image (M7.0.16; built there rather than by extending `fetch-decision-traces`, so the frozen M7.7.10 image keeps its pin); network's Genesis BlockFetch test cases (`tests/lib/Test/Ouroboros/Network/BlockFetch.hs:78-87`) |
| **M7.7.17 outbound-connections-state** (S7; part of NET-15) | CGT:59-118, :150-159, :184-203; NK:275, :324-329; NODE:621-625 | new `network/peer_selection/governor/outbound_state.py` (17a: pure `read_association_mode`, `outbound_connections_state`); 17b: the governor's `updateWithState` hook (`network/peer_selection/governor/governor.py`, run after every decision, GOV:618-631) writes the kernel TVar on change, built in `node/run.py` (`new_node_peer_selection`, `mk_update_outbound_connections_state`) as the Cardano governor's (CGT:150-159); the governor gains the active set, the local roots' trustable flags and `bootstrapPeersFlag`, and `node/static_peers.py` reports hot-warm changes and the local-root configs. This covers the LocalRootsOnly and bootstrap rows; the Genesis row counts active big ledger peers once M7.7.18 lands | 17a: none. 17b: train | S | T1(d) vectors of the pure function; a devnet LocalRootsOnly run |
| **M7.7.18 big-ledger-peers** (S7; the NET-15 slice Genesis needs) | LP:97-115, :403-445; LPU:27-28; GBL:34-158; RUN:742-790; CDC:55-64; TOP:90-108 | `network/peer_selection/ledger_peers/*` (stake map from the ledger and the snapshot file, `accumulateBigLedgerStake` with quota 0.9, `pickPeers`); the start-up snapshot checks (fatal in GenesisMode); enough of the target-driven governor to bring big ledger peers to the sync targets and keep the active count | train, M7.7.17 | L-XL | Big-ledger sets against Haskell's own `GetLedgerPeerSnapshot` answers (N2C) on preview/mainnet stake; a preview GenesisMode sync |
| **M7.0.16 genesis-oracle** (S0a) | consensus-diffusion-test modules at the pin (`Test/Consensus/Genesis/*`, `PeerSimulator/*`, `PointSchedule*`, `GSM.hs`), LB tests | new `infra/ledger-oracle/genesis-traces/` exporter image on the pinned deps image (adds `quickcheck-dynamic`); frozen vectors under `tests/conformance/vectors/genesis/`. Built, pinned and frozen 2026-12-30 (T1(a)-(d), T2, T8, T9; not T1(e) or T3; T3 is M7.0.16c, VNODE-807, in the ledger oracle's e8 source, not this image): see [the consensus page](subsystems/consensus.md#genesis-evidence-the-genesis-traces-oracle-m7016) and the vectors README | image decision (Q6) | M-L | it *is* the evidence source |
| **M7.2.14 deterministic-clock** (S2) | io-sim's role in `runSimStrictShutdown` | `vibe-core` `vibe/core/timer.py` and the `register_delay`/`timeout`/`monotonic` call sites the Genesis code uses: one injectable clock and a "run until quiescent, then advance" driver | none | M | existing IOSim-derived replays (e.g. `tests/network/test_blockfetch_logic.py`) run deterministically under it |

**The rest of NET-15** stays NEW: churn, `targetPeers`, `monitorLedgerStateJudgement`,
`jobVerifyPeerSnapshot`, the hot-peer demotion policy, and the bootstrap monitors. It changes which
peers vibe keeps, not block or tx verdicts. Elder kept it out of M7.3.19 (Q1), so it is recorded
as a gap against M7.3.19.

**Plane.** VNODE-783 is the umbrella card. Every part and every module without parts has its own
card, a child of VNODE-783:

| Module or part | Lane | Plane | State (2026-12-29) |
|---|---|---|---|
| M7.3.19a genesis-config | S3b | VNODE-784 | In Progress |
| M7.3.19b gsm-library | S3b | VNODE-785 | In Progress |
| M7.3.19c gsm-wiring | S3b | VNODE-786 | In Progress (built on `m7.3.19c-gsm-wiring`, with 17b) |
| M7.3.19d genesis-node-kernel | S3b | VNODE-787 | Backlog |
| M7.3.19e genesis-mode-acceptance | S3b | VNODE-788 | Backlog |
| M7.6.10 chainsel-loe | S6 | VNODE-789 | In Progress |
| M7.3.20a gdd-pure | S3a | VNODE-790 | In Progress |
| M7.3.20b gdd-watcher | S3a | VNODE-791 | Backlog |
| M7.7.14a leaky-bucket | S7 | VNODE-792 | In Progress |
| M7.7.14b chainsync-lop-historicity | S7 | VNODE-793 | Backlog |
| M7.7.15a csj-library | S7 | VNODE-794 | In Progress |
| M7.7.15b csj-in-client | S7 | VNODE-795 | Backlog |
| M7.7.16a genesis-fetch-decision | S7 | VNODE-796 | In Progress |
| M7.7.16b genesis-fetch-mode-wiring | S7 | VNODE-797 | Backlog |
| M7.7.17a outbound-connections-state | S7 | VNODE-798 | In Progress |
| M7.7.17b haa-producer | S7 | VNODE-799 | In Progress (built on `m7.7.17b-haa-producer`) |
| M7.7.18 big-ledger-peers | S7 | VNODE-800 | Backlog |
| M7.0.16 genesis-oracle (part a: the `genesis-traces` image) | S0a | VNODE-801 | In Progress |
| M7.0.16b scheduled-injector (T10, §5) | S0a | VNODE-802 | Done |
| M7.2.14 deterministic-clock | S2 | VNODE-803 | In Progress |

VNODE-644 (NET-15a) is a separate item, inbound duplex sync; M7.7.17/18 reference it, not absorb it.

---

## 4. Sequencing

### 4.1 Now, before the C2 train merges (pure ports, no wiring)

Elder chose to start these now (Q3). They are libraries, their tests and docs only: nothing is
wired into the running node, and its behaviour does not change.

These change no live path. Each lands with frozen Haskell vectors:

| Item | Why it can start now |
|---|---|
| 19a genesis-config | Typed parse of a dict vibe already keeps; the refusal stays in place |
| 19b gsm-library | The state machine against an abstract `GsmView`; the train is not needed until 19c |
| M7.6.10 chainsel-loe (all of it) | Praos-neutral: the node's LoE stays `LoEDisabled`. Only T3 exercises `LoEEnabled` |
| 20a GDD pure | Pure functions over fragments and `ChainSyncState` values |
| 14a LeakyBucket | Library; its leak thread uses the registry's `throwTo`, which exists |
| 15a CSJ state and governor library | The state types and the STM governor over a handle collection (identical on main and the train). Its strongest evidence (T2/T7) only exists later |
| 16a Genesis fetch decision | Pure over the decision-loop snapshot; the dispatch point exists on main |
| 17a outbound-connections state | A pure function |
| M7.0.16 genesis-oracle, M7.2.14 clock | Infrastructure every later item needs |

### 4.2 After the C2 train merges

The train is `m7.3.17b`, `m7.8.9`, `m7.8.8b`, `m7.7.12c` and `m7.7.11b`, which make the ported
chain-sync client, the handle collection, `kernel_fetch` and `StaticPeerConnector` live.

1. 17b HAA producer: the governor's `updateWithState` over `StaticPeerConnector`'s events
   (LocalRootsOnly and bootstrap rows; built, `docs/status/m7.7.17.toml`).
2. 19c GSM wiring. This makes **Praos mode** faithful:
   - real snapshot delays;
   - the marker file;
   - the bootstrap fetch mode (the official preview topology lists `bootstrapPeers`; the train passes
     `bootstrap=False`);
   - the LSJ for peer selection.
3. 16b fetch-mode wiring (`to_consensus_mode` keyed on LoE/GDD).
4. The thread-safe `gdd_kill` (20b's first commit). It is a latent bug on the train
   (`chainsync_client.py:936-939`) and on main (`:920`), whether or not Genesis lands.

### 4.3 After M7.7.13 (chain-sync header validation, VNODE-574)

M7.7.13 must come first for three reasons:
- LoP tokens are meaningful only for validated headers (CSC:1972-1990).
- CSJ hands one peer's validated `HeaderStateHistory` to other peers' clients (CSC:1351-1384).
- The GDD's densities count validated candidates.

The order after it:
1. 14b LoP and historicity in the client, with the per-header cost measurement gate first.
2. 15b CSJ in the client, plus the `rotateDynamo` hook.
3. 20b GDD watcher.
4. 19d Genesis node kernel: the LoE TVar, `setGetLoEFragment`, the GDD fork, and the plumbing.
5. 19e step 1: a **narrowed** acceptance. GenesisMode starts only when `readAssociationMode` is
   `LocalRootsOnly`. The Unrestricted Genesis row still refuses. The bootstrap row is not an
   option in GenesisMode, because the topology parse drops `bootstrapPeers` (TOP:104-108). This
   is Q2's interim, and it opens the devnet differential (T7, T10, T11).

### 4.4 Last

1. M7.7.18 big ledger peers.
2. 19e step 2: lift the refusal fully, stop the preview-sync rewrite, then run a preview
   GenesisMode sync next to the Haskell relay and a Mithril-mainnet GenesisMode sync.

```mermaid
flowchart LR
  subgraph NOW["Now (libraries)"]
    A19a[19a config] --- A19b[19b GSM lib] --- A610[6.10 ChainSel LoE] --- A20a[20a GDD pure]
    A14a[14a LeakyBucket] --- A15a[15a CSJ lib] --- A16a[16a Genesis BF decision] --- A17a[17a outbound state]
    O[0.16 oracle] --- CLK[2.14 clock]
  end
  TRAIN((C2 train merged)) --> A17b[17b HAA producer] --> A19c[19c GSM wiring]
  TRAIN --> A16b[16b fetch-mode wiring]
  A19c --> A16b
  M713((M7.7.13)) --> A14b[14b LoP + historicity]
  A19c --> A14b
  A14b --> A15b[15b CSJ in client]
  M713 --> A20b[20b GDD watcher]
  A610 --> A20b
  A19c --> A20b
  A15b --> A19d[19d Genesis kernel]
  A20b --> A19d
  A16b --> A19d
  A19d --> E1[19e narrowed accept + devnet differential]
  A17b --> E1
  E1 --> A718[7.18 big ledger peers] --> E2[19e full lift + preview/mainnet GenesisMode sync]
```

**Critical path:** C2 train → M7.7.13 → 14b → 15b → 19d → 19e(1) → M7.7.18 → 19e(2). The T10
scheduled injector (M7.0.16b, §5) and fresh-`systemStart` devnet chains had to be ready
before 19e(1). Without them the devnet differential has no adversaries and hits the
historicity trap. Both are built: M7.0.16b re-forges fresh chains per run and froze
Haskell's answers to six scenarios on 2026-12-31 (§5).
Everything in §4.1 runs in parallel ahead of it.

---

## 5. Conformance evidence plan

**Rule.** Every expected value comes from Haskell code at the pins: the library function run by an
exporter, the upstream test harness run by an exporter, or an 11.2.4 node's own traces. None is
hand-written. Vectors are frozen with their generator seed, image digest and pin (the provenance
rule of `docs/development/milestones.md:488`).

| Component | Haskell answer comes from | vibe side | Pass |
|---|---|---|---|
| Config (19a) | T9: a tiny exporter of `mkGenesisConfig . parseJSON` with ORPH:49-59 copied in (cardano-node is not on CHaP). Plus the 11.2.4 binary's start-up configuration trace for the envelope dialect (Q7) | `mk_genesis_config` over the same JSON | every field equal, including `BucketRate` as a Rational and the dead grace flag |
| GSM (19b/c) | T1(c): `realGsmEntryPoints` under IOSim on sequences from the `Test/Consensus/GSM.hs` action generator (Model :276, actions :313-340), seeded, recording state and marker after each action; plus `prop_yield_regression`/`prop_hasBeenCaughtUp` cases | vibe's GSM under the M7.2.14 clock, the same actions | the same state and marker sequence. Live: in a Praos devnet, the order of vibe's GSM events equals the Haskell node's `Consensus.GSM` events |
| LoE in ChainSel (6.10) | T3 (M7.0.16c, VNODE-807): an LoE session of the ledger-oracle ChainDB (`infra/ledger-oracle/src/LedgerOracle/ChainDB.hs`, from the e8 image, amd64 only). `chaindb_open` with `loe` opens with `openDBInternal args False` and a forked `intAddBlockRunner`, its `cdbsLoE` reading a TVar, as the ChainDB q-s-m (`StateMachine.hs:441-451`) and the peer simulator's `mkChainDb` (`NodeLifecycle.hs:135-185`) do; ops `chaindb_set_loe` (writes the TVar), `chaindb_trigger_reprocess` (`triggerChainSelection`, API.hs:631-633, waited for) and `chaindb_restart` (`intCopyToImmutableDB`, close, an enabled LoE reset to `Empty AnchorGenesis`, reopen with the same TVar, as `lifecycleStop`, `NodeLifecycle.hs:248-270`, the reset at :266-268); every answer carries its `ChainSelectionLoEDebug` events (infra/ledger-oracle/README.md, "LoE sessions") | `chainsel_diff` replays the same ops | tip, `ChainSelectionLoEDebug` and the invalid set equal after every op. The scenarios: the existing 380 forks × LoE ∈ {genesis, behind, prefix, common} (as built in M7.6.10; `genesis` also covers the immutable tip, since `sanitizeLoEFrag`, ChainSel.hs:795-806, turns an LoE that lacks the immutable tip into the empty fragment there), plus a restart with the k-cap. Two behaviours they probably do not reach, `sanitizeLoEFrag`'s fallback and an enabled LoE moving before a reprocess, are VNODE-812 (M7.0.16d) |
| GDD pure (20a) | T1(a): `sharedCandidatePrefix` + `densityDisconnect` on `staticCandidates` (DensityDisconnect.hs:178-210) with fixed seeds, plus hand-picked **inputs**: idling peers, `SNothing` latest slot, ties, a non-intersecting candidate. The first M7.0.16 image leaves out `evolveBranches` (DensityDisconnect.hs:454-513) and the Byron→Shelley window (TestBlock has no eras) | vibe's pure functions | LoE fragment, suffixes, losing set and every `DensityBounds` field equal |
| LeakyBucket (14a) | T1(b): `execAgainstBucket` under IOSim on `prop_random`-style action lists (`LeakyBucket/Tests.hs:357-430`) | `leaky_bucket.py` under the clock | the same level, pause and generation trace, and the same moment `onEmpty` fires |
| Outbound state (17a) | T1(d): `outboundConnectionsState` + `readAssociationMode` on enumerated peer-set inputs | vibe's functions | equal for every input |
| CSJ governor (15a) | proposed T1(e), requested of M7.0.16 by M7.7.15a: the `Jumping` functions (J:239-1103) over a `ChainSyncClientHandleCollection` under IOSim on scripted operation sequences (register, candidate updates, next instruction, roll forward and back, await reply, jump results, rotate, unregister), recording every peer's state, next jump and the traces after each operation. The format is in the consumer's docstring, `tests/conformance/network/test_csj_governor_vectors.py`, and in the vectors README ("csj-governor") | `chainsync_jumping.py` | the same instruction, traces and per-peer states after every operation. T2/T7 below remain the whole-client evidence |
| Genesis BlockFetch (16a) | T8: `fetchDecisionsGenesisM` (grace, starvation, current peer, `PeersOrder`), the `fetch-genesis` family of `genesis-traces` (M7.0.16) on the M7.7.10 case form | `blockfetch_decision_genesis.py` | the same decision, declines and new `PeersOrder` per step |
| Components together (14b, 15b, 20b, 19d) | T2: the upstream peer simulator (`PeerSimulator/Run.hs`), vendored verbatim. For every `TestKey` (LoE, LoP x8, GDD, CSJ x4, Uniform x6, LoE.CaughtUp, `TriggersChainSelection`; check `LongRangeAttack.hs` too, which the list omits) it draws N seeded cases and freezes the `GenesisTest`, the `PointSchedule` and a `StateView` summary | T7: a vibe peer simulator with vibe's real client, block fetch, ChainDB, GDD and CSJ on a TestBlock adapter, configured as upstream (GSM pinned to Syncing, GDD rate 0, bulk-sync concurrency 50) | the same final selection, `svTipBlock`, killed-peer set and **exception constructor** per peer (`EmptyBucket`, `DensityTooLow`, `CandidateTooSparse`, `ExceededTimeLimit`, and `AsyncCancelled`, `Setup.hs:282-300`), and each test's own property |
| Whole node (19e) | T11: a Haskell 11.2.4 victim in GenesisMode | the vibe victim in GenesisMode, same topology. Peers: honest Haskell relays plus T10 injector adversaries (sparse fork, leashing staller, slow server) on re-signed Cardano forks. The injector on main (#342) serves **one** case to a victim whose only local root it is, with `MsgAwaitReply` holds and phase rollbacks (`vibe/tools/devnet/injector.py:1-75`); T10's N scheduled peers are new work (see the T10 note below) | the same final tip, the same disconnected peers and reasons (Haskell `ChainSync.Client` exceptions, `Consensus.GDD`, `Consensus.GSM`, `Consensus.CSJ` and `ChainSelectionLoEDebug` traces; GDD is Debug severity, so the victim's trace config must enable it), and the same GSM transition order |
| Live (19e) | the Haskell preview relay, which already runs GenesisMode (Unrestricted: ledger peers after slot 125712163 and a peer snapshot; its `bootstrapPeers` are dropped; `infra/preview-deploy/haskell-preview/config/topology.json`). In steady state it is **CaughtUp**, where LoE, GDD, LoP, CSJ and the historicity check are all inactive. It answers Genesis-*sync* questions only when it syncs from an empty DB, or restarts more than 20 min stale, next to the vibe run | a vibe preview sync on the unmodified official config (needs M7.7.18: the same topology is Unrestricted) | tip within the claim tolerance; both GSMs reach CaughtUp; no honest-peer disconnects that Haskell does not make. Then a Mithril-mainnet GenesisMode sync |

**Results so far (2026-12-30, M7.0.16's frozen vectors).** Every family was exported from the
pinned `genesis-traces` image and checked byte for byte by a second `--check` run. Each replay
compares every row on every computed field:

| Component | Frozen family (rows) | Replay | Result |
|---|---|---|---|
| Config (19a) | `config` (41) | `test_genesis_config_vectors.py` | agree on accept/refuse, the refusal's JSON path, the mode, the flags and every `GenesisConfig` field. The 8 refusal texts differ (aeson's messages are not ported): one strict xfail per row, owned by M7.2.10c ([gap](../specs/gaps/consensus.md#consensus-genesis-configuration-aesons-decode-error-texts-are-not-ported)) |
| GSM (19b) | `gsm-run` (7), `gsm-gen` (300) | `test_gsm_vectors.py` | agree: state, marker, read results and clock after all 2239 actions, and all 5779 events |
| GDD pure (20a) | `gdd-run` (15), `gdd-static` (150) | `test_gdd_vectors.py` | agree: LoE fragment, suffixes, losing peers in order, every `DensityBounds` field. The hand-picked `gdd-run` inputs do not yet include a non-intersecting candidate |
| LeakyBucket (14a) | `leaky-bucket-run` (15), `leaky-bucket-gen` (200) | `test_leaky_bucket_vectors.py` | agree on every state, exception and `onEmpty` time. Three rows end a wait exactly as the bucket empties; the test clock now orders that tie as io-sim 1.8.0.1 does and fails on a tie it cannot model |
| Outbound state (17a) | `outbound-state` (1200) | `test_outbound_connections_state_vectors.py` | agree |
| Genesis BlockFetch (16a) | `fetch-genesis` (200) | `test_fetch_decision_genesis_vectors.py` | agree: 704 decisions, the written `PeersOrder`, demoted dynamos and `PeerStarvedUs` traces |
| CSJ governor (15a) | `csj-governor` (T1(e), M7.0.16c): the `genesis-traces csj-governor` subcommand and its 17 scripts (`vibe.tools.oracle.csj_governor_cases`, driving `Jumping.hs` at its hook level; every branch but its `error` calls, checked by a replay against `COVERAGE`), frozen from the M7.0.16c build `11.2.4-m7016c` | `test_csj_governor_vectors.py` | agree: every step of all 17 scripts; no script reaches an `error` path; the 1396 CSJ events in `peer-sim` match the library's event types and Haskell's `show` |
| LoE in ChainSel (6.10) | none: T3 is the ledger oracle's e8 LoE session (M7.0.16c), not this image; `vibe.tools.oracle.chaindb_loe_vectors --freeze` froze `tests/conformance/vectors/chaindb/loe-scenarios.jsonl` (1,520 scenarios) with the amd64 e8 pin (there is no arm64 e8 pin) | `test_chainsel_loe_differential.py` | agree: tip, invalid set and `ChainSelectionLoEDebug` events after every operation, all four LoE values. Coverage gaps: VNODE-812 (M7.0.16d) |
| Components together (T2) | `peer-sim` (21 scenario keys, 210 cases, all `holds`) | the consumer only | T7 (M7.7.15b and later) compares them. The records carry only CSJ and client-termination events: GDD disconnections, dynamo rotations and per-tick CSJ roles never reach `svTrace` (`PeerSimulator/Run.hs:484-505`, :530-536, :646-669 at the pin) |

**The T10/T11 setup must avoid three traps** (all checked against the code at the pins):
- **The frozen re-signing chain is too old for Genesis.** `devnet-resign-chain` has
  `systemStart 2026-12-28T18:22:41Z`
  (`tests/conformance/vectors/block/devnet-resign-chain/env/shelley-genesis.json:128`). From
  2026-12-30T07:22:41Z (systemStart + 133 200 s) its first headers are past the historicity
  cutoff. Later headers follow by their slot offset, so within days every header in it is. A GenesisMode
  victim, Haskell or vibe, that is not CaughtUp then throws `HistoricityError` the first time an
  injector answers `MsgAwaitReply` (a hold) or rolls back (a phase change) (HC:153-180).
  And its GSM leaves CaughtUp 20 min after entering it, because the tip is already too old
  (GSM:313, :355-357). Both nodes would agree, so the differential still "passes", but the
  scenario under test (GDD, LoP, CSJ) would be masked by historicity kills. T10 needs chains
  forged with a fresh `systemStart` per run, or a recorded decision to test the historicity check
  on purpose. M7.0.16b does both. `block_chain.py`'s fresh-chain mode re-forges each run's chains:
  create-env, then both start times restamped and the genesis files rehashed, then
  db-synthesizer, then forks forged with a pool subset. Time-shifting a frozen chain cannot work,
  because the Praos initial nonce is the Shelley genesis hash (cardano-node
  `Protocol/Cardano.hs:188-189`). The `historicity` scenario ages a chain past the cutoff on purpose.
- **Every local root of a LocalRootsOnly victim must be `trustable: true`, adversaries included.**
  The HAA holds only if every established peer is a trustable local root (CGT:85-92). A victim
  with one untrusted adversary stays in PreSyncing, with LoE at the immutable tip, so nothing past
  k blocks is ever selected. The injector's victim topology
  (`vibe.tools.devnet.injector.victim_topology`) has written `trustable: true` since M7.3.8, and
  M7.0.16b's scheduled scenarios put every peer, adversaries included, in one trustable group.
  Only `peer_sharing_devnet.py:125, :138` write `trustable: false`. That script's devnet cannot
  host a LocalRootsOnly GenesisMode victim.
- **A single adversary exercises no GDD kill and no CSJ jump.** GDD needs two peers with
  disagreeing fragments (GOV:467-486). CSJ needs two engaged peers for jumps and an objector
  (J:875-882). Each T11 case needs at least one honest peer plus the adversaries, and the CSJ cases
  need three or more peers.

**T10 is M7.0.16b.** Extending the injector to N time-scheduled peers is real work, and the
whole-node evidence depends on it. It is part b of M7.0.16 (S0a, VNODE-802), "scheduled
injector", on the critical path in front of 19e(1).

It is built, and Haskell's answers are frozen (2026-12-31, `infra/devnet/results/m7.0.16b/`).
Six scenarios each ran against a Haskell 11.2.4 victim in GenesisMode, and every one gives the
expected answer:

| Scenario | Haskell's answer |
|---|---|
| staller | `ExceededTimeLimit` in ChainSync StNext CanAwait at 10.0 s |
| sparse fork | `DensityTooLow` at 5.0 s (`CandidateTooSparse` in the smoke) |
| historicity | `HistoricityError` |
| slow server, tuned bucket of 40 at 5/s | `EmptyBucket` at 8.0 s |
| slow server, LoP defaults | `EmptyBucket` at 200.1 s |
| CSJ, three honest peers | one dynamo, 236 jump instructions, every header downloaded once |

In every scenario that expects one, the honest tip is selected. The same traces show
that 11.2.4 honours `LowLevelGenesisOptions` in the configuration envelope.

LongRangeAttack is not built: Haskell's test asserts Praos behaviour at the pin, and the sparse
fork covers the density defence. The vibe side is T11, a follow-up on VNODE-783.

**Limits of the evidence:**
- T2 and T7 run on TestBlock/BFT, so they prove the algorithms, not the node defaults.
- T11 and the live runs carry the node-level claim.
- Upstream's own conformance `testgen` executable is referenced (`Test/Consensus/Genesis/Setup.hs:91-109`)
  but not released at the pin. Re-check when the pins move.

---

## 6. Risks, ranked

1. **The HAA is unreachable, so the node stalls in PreSyncing** (critical).
   - In GenesisMode the LoE in PreSyncing is `Empty AnchorGenesis`, sanitised to the immutable tip.
     The selection stops k blocks ahead and the ImmutableDB tip never moves (NG:271-272, CS:795-806,
     BG:171-181).
   - With the official topologies (ledger peers on; relays have peer sharing on by default,
     POM:949-955), the Unrestricted Genesis row needs ≥ 5 active big ledger peers (CGT:111-116).
     vibe has no big ledger peers (NET-15).
   - Lifting the refusal before M7.7.18 therefore makes vibe *worse* than refusing.
   - Mitigation: the narrowed acceptance (Q2, LocalRootsOnly only) and M7.7.18 before the full
     lift. Bootstrap peers are no way out in GenesisMode, because the topology parse drops them
     (TOP:104-108).
2. **LoP against Python's header-validation speed.**
   - Validation time is not paused (CSC:1726 pauses only `checkTime`). At 500 tokens/s a client
     adding r improving headers/s empties in `100000/(500-r)` s (200 s at r = 0).
   - Above about 2 ms per header (VRF + KES + OCert under the GIL), vibe disconnects honest dynamos
     that Haskell keeps. That changes peer sets and, through LoE/GDD, the sync path.
   - The 2 ms is per client, but vibe's clients share one interpreter. Every client that validates
     at once draws on the same budget: the dynamo, the objector, every disengaged peer, and every
     peer when CSJ is off or before it engages. The gate has to be measured with that many
     clients validating together, not with one.
   - Measure after M7.7.13, before building 14b (Q4).
3. **ChainSel exactness under LoE** (verdict level):
   - trimming before the preference filter;
   - `takeOldest k` and the *most recent* intersection;
   - the k-cap on every Genesis restart (CS:199-210);
   - the reprocess order (chain oldest-first, successors by ascending hash), through the same FIFO
     under the chain-sel lock, with no punishment and no trigger point.
   
   Any slip changes the selected chain. T3 is the gate.
4. **GDD guard exactness.** These change which peers die, and a wrongly kept adversary pins the LoE:
   - `lastPoint` is the oldest point;
   - `offersMoreThanK` is strict `> k` over the whole suffix;
   - `lb1 >= (if idling0 then lb0 else ub0)`, so equal density loses;
   - `SNothing` peers are skipped but still shape the LoE;
   - "past the horizon" means no kills, but the LoE still moves (GOV:238-285, :448-501).
5. **Transaction and thread boundaries.** Haskell does each of these in one STM transaction:
   - `writeGsmState` with every handle's LoP update (NK:318-323);
   - the jump info with the candidate (CSC:1520-1522);
   - CSJ registration with the GSM read (CSC:443-458);
   - the GDD's snapshot (GOV:136-148).
   
   On top of that:
   - vibe's `get_immutable_ledger` is not transactional, which needs a gap entry.
   - The train's `gdd_kill` uses `task.cancel()` across OS threads (unsafe).
   - Jumpers that block in `nextInstruction` need `BLOCKING` retries, and each commit wakes every
     waiter (CPU under the GIL).
6. **Timing and clocks.** All of these use one monotonic clock and are covered by M7.2.14:
   - the GDD fingerprint and its 1 s cadence;
   - the GSM's 20-min hold and 0-300 s bonus;
   - the BlockFetch 10 s grace and the starvation times;
   - LoP borderline cases that sit 5% from the threshold (`LoP.hs:241-250`).
   
   Wall-clock replays will flake or pass for the wrong reason.
7. **CSJ ordering and boundaries.** Each of these changes the dynamo or objector and the jump targets:
   - hook order: `onRollForward` before validation and `setLatestSlot`; `onRollBackward` after the
     rollback;
   - the `succWithOrigin` jump trigger;
   - stable objector ties;
   - ignoring stale results for `Happy FreshJumper`.
8. **Fixed constants on devnets.** The 4320-slot jump can exceed a small devnet's forecast range, so
   the dynamo blocks before a jump boundary. The 133 200 s cutoff is mainnet's on every network.
   Haskell behaves the same, so the devnet must set `CSJJumpSize` identically on every node (Q8).
9. **Mode keying.** Fetch mode follows the LoE/GDD flag (NK:534-537) and peer selection follows
   `ConsensusMode`. vibe's `read_fetch_mode_default` docstring names the wrong input.
10. **Restart state.** The marker path (`<db>/gsm/CaughtUpMarker`) and write order (GSM:271-279,
    :305-307) must match. A `removeFile` on a missing marker throws `FsResourceDoesNotExist`
    (GSM:517-519) in the GSM thread. That thread is a `forkLinkedThread` (NK:332), so the node
    goes down. A
    Haskell `gsm/` directory copied into a vibe DB would start vibe in CaughtUp: Mithril DBs carry
    none, but harnesses must not copy one.
11. **Config dialect.** cardano-config (the envelope parser) is not vendored. Its defaults for a
    missing low-level object are unverified (Q7). This is the **official** path: the mainnet,
    preview and preprod configs are all envelopes (§2.1), so the defaults that actually apply to
    Pi's run are the unverified ones.
12. **Memory and CPU.** The GDD intersects every k-long candidate once a second. The reprocess arm
    walks all successors. CSJ wakes jumpers. All of it counts against the memory gate.
13. **Docs that are wrong today.**
    - `gaps/networking.md:1633-1647` ("the 11.2.4 node runs in Praos mode") and
      `blockfetch_state.py:381, :422` say that 11.2.4 runs Praos mode.
    - milestones.md:612 says the Genesis fetch decision is "not in 11.2.4".

    Both are wrong for the official configs. `miniprotocols-n2n.md:1130-1133` is correct ("as
    Haskell runs them in Praos mode") but leaves out GenesisMode. The train's
    `read_fetch_mode_default` docstring says "the node runs Praos mode". The plan PR corrected the
    docs pages (2026-12-29); 19a fixes the code text and 16b the train's docstring.

---

---

## 7. Decisions and open items

### Decided (2026-12-29)

| # | Question | Decision | By |
|---|---|---|---|
| Q1 | Bring the NET-15 big-ledger-peer slice (M7.7.18) into scope? | **Yes, full scope.** M7.7.18 is built so the official configs reach Syncing on preview, preprod and mainnet. Churn, the judgement monitors and the hot-peer demotion policy stay NEW, recorded as a gap against M7.3.19 | Elder |
| Q2 | Interim acceptance | **LocalRootsOnly only** (part of Elder's Q1 answer): once 19d lands, GenesisMode starts only when `readAssociationMode` is `LocalRootsOnly` (no ledger peers, peer sharing off, no or empty bootstrap peers). Every other GenesisMode configuration still refuses loudly until M7.7.18. Relays with no protocol file default to peer sharing on (POM:949-955), so they need an explicit `PeerSharing: false` | Elder |
| Q3 | Placement and ordering | **Start the §4.1 pure libraries now** in S0a, S2, S3a, S3b, S6 and S7; no wiring into the running node until the C2 train and M7.7.13 merge | Elder |
| Q4 | The LoP speed gate | **Measure first**, after M7.7.13 and before 14b, with every concurrently validating client. If over the ~2 ms per-header budget, a native header verifier before 14b. The bucket is **never** paused during validation | coordinator |
| Q5 | A deterministic clock in production code | **One injectable clock** in `vibe.core.timer` (M7.2.14), used by every Genesis timer; the default behaves exactly as today | Elder |
| Q6 | A new oracle image | **Build `genesis-traces`** (M7.0.16) on the pinned deps image, one image for T1, T2 and T9; `quickcheck-dynamic` goes in that image only | Elder |
| Q7 | Envelope-dialect defaults | **Measure the 11.2.4 binary's** start-up configuration trace for each envelope variant; vendor cardano-config only if the measurements disagree with POM | coordinator |
| Q8 | The devnet GenesisMode profile | **Local roots only, all `trustable: true`, peer sharing and ledger peers off.** Haskell's own HAA rule then holds with no Haskell parameter changed. `CSJJumpSize` at most the devnet's forecast range, the same on every node; LoP defaults plus one tuned-bucket run. The injector's victim topology is all trustable (since M7.3.8); only `infra/devnet/scripts/peer_sharing_devnet.py:125, :138` write `trustable: false`, so the peer-sharing devnet cannot serve as this profile | coordinator |
| Q9 | `orElse` in the GSM's Syncing transaction | **One STM body** ("if not HAA then the PreSyncing event; elif caught up then the CaughtUp event; else retry") with a comment citing GSM:294-297. Both branches are read-only, so it is equivalent. No STM change | coordinator |

### Open

- **Forge gate 1 (FORGE-6)** stays out of M7.3.19. Haskell's forging reads no GSM state
  (NK:539-564), so whether gate 1 survives is a FORGE-6 decision. Two interactions to record
  there: under CSJ a jumper's candidate moves only at jumps, so gate 1's "peer tip" lags behind
  it; and a GenesisMode block producer in PreSyncing forges on a selection capped at k blocks past
  its immutable tip, as Haskell does.
- **The claim-time devnet** stays on the PraosMode template unless Elder wants the run
  instructions to use GenesisMode.
- **To confirm on the 11.2.4 oracle** while M7.0.16 is built:
  - an Unrestricted PraosMode relay with no bootstrap peers never leaves PreSyncing (CGT:107-108),
    while a LocalRootsOnly one with trustable roots does;
  - a configured `BlockFetchGracePeriod` changes nothing;
  - whether the cardano-testnet topology's local roots are trustable, which decides whether a
    Haskell devnet node in PraosMode ever leaves PreSyncing.
- **The envelope defaults (Q7)** are unmeasured until the binary run. They are the defaults that
  apply to the official configs. One part is measured (M7.0.16b, 2026-12-31): 11.2.4 reads
  `LowLevelGenesisOptions` from the envelope. `EnableCSJ`, `EnableLoP`, the bucket's capacity and
  rate, and `CSJJumpSize` each change the traced behaviour as configured.
- **Whether a PraosMode vibe on the official preview topology reaches CaughtUp.** It depends on
  which peers the C2 train's `StaticPeerConnector` establishes while `TooOld` (17b, 19c).
  17b settles the HAA half: that topology lists only the bootstrap peer, so the connector
  establishes nothing else and the state is `TrustedStateWithExternalPeers` once that peer is hot
  (`packages/vibe-cardano/tests/node/test_haa_producer.py`). Whether the GSM then reaches CaughtUp is 19c's question.
- **Sizes not yet re-derived:** the ChainSel fork count for T3, the TestKey counts (LoP x8,
  CSJ x4, Uniform x6) and the line spans of the upstream test files.
- **A fresh-`systemStart` devnet chain.** Settled (M7.0.16b): re-forging. Time-shifting cannot
  work, because the Praos initial nonce is the Shelley genesis hash.
- **Line numbers on the C2 train** may shift when it merges.
- **The 2 ms LoP budget** is consensus's own estimate (NG:170-175); vibe's per-header cost and
  the number of concurrently validating clients under CSJ are unmeasured (Q4).

### Review

The design was reviewed adversarially on 2026-12-29: every Haskell file:line was re-opened at the
pins and every vibe citation re-read on `main` and on the C2 train. The corrections are folded into
the sections above. The main ones: in GenesisMode the topology parse drops `bootstrapPeers`
(TOP:104-108), so LocalRootsOnly is the only interim gate; the Genesis fetch mode has no 1000-slot
rule and a 40 ms decision loop; a peer-snapshot failure is fatal only at start-up; the frozen
`devnet-resign-chain` crosses the historicity cutoff on 2026-12-30T07:22:41Z; and a single
adversary exercises neither a GDD kill nor CSJ.
