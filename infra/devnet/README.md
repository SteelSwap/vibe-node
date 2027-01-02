# Private devnet: two Haskell cardano-node 11.2.4 nodes plus vibe-node

This directory runs a private Cardano testnet that contains two Haskell
`cardano-node` 11.2.4 block producers and vibe-node. It is the testnet the
challenge asks for ("a private testnet including 2 other haskell nodes"). It is
also where the Haskell nodes act as the oracle for vibe-node's behaviour.

Nothing here is committed generated state. Every run generates a fresh
environment (genesis files, node configuration, every key and operational
certificate, topologies) with the release's own `cardano-testnet create-env`.

```mermaid
flowchart LR
    init["devnet-init<br/>cardano-testnet create-env<br/>+ profile patches"] -->|/env volume| h1
    init --> h2
    init --> v
    h1["haskell-node-1<br/>pool 1"] <-->|N2N| h2["haskell-node-2<br/>pool 2"]
    h1 <-->|N2N| v["vibe-node<br/>pool 3"]
    h2 <-->|N2N| v
```

## Quick start (any Docker host)

You need Docker with Compose v2 and BuildKit, plus network access to GitHub
(for the release tarballs) and Docker Hub.

```bash
git clone --recurse-submodules https://github.com/SteelSwap/vibe-node.git
cd vibe-node

# 1. The Haskell toolbox image: the official 11.2.4 release binaries, pinned
#    by sha256, built reproducibly. Compare its image ID with the pinned IDs
#    in infra/haskell-oracle/README.md (that README explains why the exit
#    status of this command is not used).
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
    --output type=image,name=vibe-node/haskell-oracle:11.2.4,rewrite-timestamp=true \
    infra/haskell-oracle

# 2. Generate the environment and start the two Haskell block producers.
docker compose -f infra/devnet/docker-compose.yml -p vibe-devnet up -d

# 3. Watch them agree on the tip.
docker compose -f infra/devnet/docker-compose.yml -p vibe-devnet exec haskell-node-1 \
    cardano-cli query tip --testnet-magic 42 --socket-path /data/node.socket

# 4. Stop and remove everything (containers, volumes, the generated keys).
docker compose -f infra/devnet/docker-compose.yml -p vibe-devnet down -v
```

To select another profile (see below), run `PROFILE=conway-experimental docker compose ...`.
vibe-node joins as pool 3 with `--profile vibe`. It starts with the same
`run` flags, `configuration.yaml`, `topology.json` and pool keys as the Haskell
nodes (`init_env.py` makes every key file 0600, which the node checks for its
VRF key as cardano-node does). It dials the local roots of its `--topology`
file (node 3's: `haskell-node-1` and `haskell-node-2`), as do the two relays below.
The `vibe-uv-standin` relay (profile `standin`) uses the same `run` flags
without keys, on its own `standin` volume. The `vibe-relay` service (profile
`vibe-relay`) is the keyless vibe-node for the kill cycles below: the vibe-node
image and entrypoint, the vibe-node service's `run` flags minus every
`--shelley-*` key flag, no key mount, both Haskell nodes as peers, its own
`relay` volume, and `VIBE_TRACE_ADD_BLOCK=1`. Like `vibe-uv-standin` it mounts
the shared `env` volume read-only for the config, genesis and topology, and
that volume also holds `pools-keys/` (the devnet's throwaway pool keys): the
relay can read them but never uses them, since no flag names a key and the
node loads keys only from the `--shelley-*` flags.

## Profiles

Every profile starts from `cardano-testnet create-env --num-pool-nodes 3
--testnet-magic 42`. The first three use the 11.2.4 defaults: epoch length 500 slots, slot length
0.1 s, active slot coefficient 0.05, and security parameter k = 5 in both the
Shelley and the Byron genesis (measured on the 11.2.4 binary; `init_env.py`
records it as `security_param` in `devnet.json`). Left as it is, that output is a Dijkstra
(protocol version 12) chain from epoch 0. Three of the profiles patch it back to
Conway, the era the node is being repaired to (`scripts/init_env.py`).
Select one with `devnet-run --profile P` (the `PROFILE` the scripts and
compose read; `devnet.json` records it).

| Profile | Patches | Header protocol version | Use |
|---|---|---|---|
| `conway` (default) | drop `TestDijkstraHardForkAtEpoch` and the Dijkstra genesis; `ExperimentalHardForksEnabled: false`; Shelley genesis `protocolVersion` 10.0 (hash recomputed) | 11.6, like preview and mainnet nodes | repair verification; the claim run |
| `conway-experimental` | drop `TestDijkstraHardForkAtEpoch` only (11.2.4 requires the Dijkstra genesis whenever experimental hard forks are on); `ExperimentalHardForksEnabled: true`; Shelley genesis `protocolVersion` 10.0 | 12.0 on a Conway ledger | vibe's handling of the experimental flag |
| `testnet-default` | none | 12.0 (Dijkstra) | informational: what the next upgrade needs |
| `conway-k10` (P2, M7.0.6d) | the `conway` patches, on create-env `--epoch-length 500 --slot-length 0.1 --active-slots-coeff 0.1` with k = 10 in both genesis files (both hashes recomputed, as `--security-param`) | 11.6 | long devnet runs that must not halt (see "Stall-rate soak") |

`conway` stays the default, and its genesis and configuration files are byte
for byte what they were (`devnet.json` only gains the `byron_security_param`
key): the frozen vectors (`tests/conformance/vectors/ledger/devnet-conway/`)
and every fixture built on it depend on them. `conway-k10` fixes its four
values: `DEVNET_INIT_ARGS` may repeat them but `init_env.py` refuses a
different k, f, epoch or slot length with it (use `conway` and the knobs for
another candidate).

With k = 5 the Praos windows fit inside the 500-slot epoch at every useful
active slot coefficient: the randomness stabilisation window is 4k/f slots in
Conway (400 at f = 0.05, 100 at 0.2, 40 at 0.5) and the stability window
(the forecast horizon and the HFC safe zone) is 3k/f (300, 75, 30). The
candidate nonce therefore freezes inside each epoch, as on mainnet. The
flip side is a short forecast horizon: if no block is forged for 3k/f slots,
every node stops forging (`TraceNoLedgerView`; vibe-node logs
`With label "Cardano", Could not obtain ledger view for slot N` at ERROR) and
the chain halts for good. With two of the three pools forging (one third of
the stake each, pool 3 offline) the model rate is p·q^L per slot, with p = 1 -
(1-f)^(2/3) and L = 3k/f: 0.042 halts an hour on `conway` (one per 24 h on
average), 0.071 at f = 0.2 and 0.013 at f = 0.5. A single pool alone halts
about 3.6 times an hour. "Stall-rate soak" below measures it: `conway`
halts about 0.03 times an hour, `conway-k10` about 1.4e-6 times, with the
same 300-slot horizon.

What is built for k = 5 and f = 0.05 refuses `conway-k10` instead of running
on it: the `smoke`, `n1` and `m789-submit` batteries `require` `profile =
"conway"` and `security_param = 5` (every step is void, `env mismatch: ...`),
`chaindb_capture.sh` needs `--profile conway` and checks k and f, and the
fixture generators that call `init_env.py --profile conway`
(`tx_block_chain.py`, `fork_chains.py`, `genesis_staking_chain.py`) check the
environment they made with `init_env.require_env`. A frozen fixture of
another profile needs its own generator run.

The header protocol version comes from the node, not the genesis.
`cardanoProtocolVersion` is 12.0 when `ExperimentalHardForksEnabled` is on and
11.6 otherwise (`cardano-node/src/Cardano/Node/Protocol/Cardano.hs:192-194`).

Every profile rewrites the topologies so that each node's local roots are the
other two compose services on port 3001.

### KES knobs

`--slots-per-kes-period N` and `--max-kes-evolutions N` (through
`DEVNET_INIT_ARGS`, on any profile) set the Shelley genesis
`slotsPerKESPeriod` and `maxKESEvolutions`, which create-env leaves at 129600
and 60. cardano-testnet 11.2.4 has no create-env flag for either, so
`init_env.py` patches them into the generated genesis and recomputes
`ShelleyGenesisHash`, as the profiles do for `protocolVersion`. A short period
and few evolutions let a run reach the end of a key's life (the KES-period run
of CPH-14 and FORGE-5):

```bash
DEVNET_INIT_ARGS='--slots-per-kes-period 20 --max-kes-evolutions 4' \
    docker compose -f infra/devnet/docker-compose.yml -p vibe-devnet up -d
```

Values the Haskell node refuses are refused before create-env runs: a
`maxKESEvolutions` above 64 (the node's start-up `validateGenesis`, with its
`describeValidationErr` text; `Sum6KES` has 64 periods) and a
`slotsPerKESPeriod` of 0 (header validation calls `error` on it). `devnet.json`
records the values the genesis carries as `slots_per_kes_period` and
`max_kes_evolutions`, the battery runner's `requires` key names. The opcerts
create-env issues start at KES period 0 whatever the period length.

### Security parameter (`--security-param K`)

cardano-testnet 11.2.4 hard-codes k = 5 (`Testnet/Components/Configuration.hs:138-142`)
and has no flag for it. `--security-param K` (through `DEVNET_INIT_ARGS`, any
profile) patches it into both genesis files and recomputes both hashes:
consensus takes k from the Byron genesis and only `assert`s that it equals the
Shelley one (`Ouroboros/Consensus/Cardano/Node.hs:790-791`), while the
stability window 3k/f and the randomness window 4k/f use the Shelley value.
`ShelleyGenesisHash` is Blake2b-256 of the file; `ByronGenesisHash` is
Blake2b-256 of the canonical JSON rendering (`readGenesisData`,
`Cardano/Chain/Genesis/Data.hs:165-181`), which `init_env.py` reproduces
(its test checks it against create-env's own hash). `devnet.json` records
`security_param` and `byron_security_param`.

It is a measurement knob for candidate profiles. `conway-k10` sets k = 10;
the other committed profiles keep k = 5, and so do the batteries and fixtures
that `require` it. Byron k also sets the ImmutableDB chunk size (10k slots:
100 on `conway-k10`, 50 at k = 5), so another k moves the chunk boundaries
too.

```bash
# A candidate beside conway-k10, as scratch parameters (3k/f = 300 again):
DEVNET_INIT_ARGS='--security-param 20 --active-slots-coeff 0.2'
```

### Era triggers (`--era-trigger ERA=EPOCH`)

`cardano-testnet` forks every era at epoch 0. `init_env.py --era-trigger
ERA=EPOCH` (repeatable; `conway`, `conway-experimental` and `conway-k10` only)
rewrites the `TestXHardForkAtEpoch` keys of the configuration's `Testing`
section for Shelley through Conway, so the devnet starts in an earlier era and
forks into each later one at the given epoch. Pass it through
`DEVNET_INIT_ARGS`:

```bash
# Babbage from slot 0, Conway from epoch 2 (slot 1000 at the default 500-slot epochs):
DEVNET_INIT_ARGS='--era-trigger conway=2'
# Allegra from slot 0, then Mary, Alonzo, Babbage and Conway at epochs 1-4:
DEVNET_INIT_ARGS='--era-trigger mary=1 --era-trigger alonzo=2 --era-trigger babbage=3 --era-trigger conway=4'
```

The rules (`scripts/init_env.py`, module docstring, with the Haskell
citations):

- Shelley stays at epoch 0; there is no Byron start. Eras not named fork at
  epoch 0 and must come before every named era with a non-zero epoch, so
  every era after the first staged one is named. Epochs never decrease, and
  two eras share an epoch only at 0, because the second would leave an empty
  era (the HFC's `invariantSummary` refuses one).
- **Protocol version.** The Shelley genesis keeps 10.0, cardano-testnet's
  Conway value, in every staging. An epoch trigger leaves the protocol
  version alone: Babbage to Conway copies it (`upgradeConwayPParams`), so the
  genesis value is the one the Conway ledger has after the fork. A
  starting-era value such as Babbage's 8.0 would put Conway below its lowest
  version, 9. Conway's `HeaderProtVerTooHigh` check (header major above the
  ledger major + 1, `bbodyTransition`) runs only when the network is Mainnet.
  The devnet's Shelley genesis says `Testnet`, so a lower PV would not halt
  the chain, but it would still be wrong. The rework plan's N4 note said
  otherwise; this rule corrects it. With 10.0 the earlier eras run above their own
  `eraProtVerHigh`, which the Cardano node never checks: only the single-era
  `createInitialState` calls `validateProtVerBounds`.
- The header protocol version does not change at a fork: every Shelley-based
  era's block config takes the node's `cardanoProtocolVersion` (11.6 on
  `conway`).
- Only the starting era gets the genesis injection (initial funds, staking)
  and the seeded stake snapshots. A Conway reached by a trigger gets the
  Conway genesis committee and constitution from the translation, but not
  the genesis DReps or their delegations. Those exist only when Conway starts
  at epoch 0.

`devnet.json` records `start_era`, `era_triggers` (every era's epoch) and
`era_fork_slots` (the first slot of each era entered after slot 0).
`scripts/era_trigger_smoke.sh` brings up the two Haskell nodes on a staged
environment (default `--era-trigger conway=2`). It checks that they start in
the staged era, cross into Conway, agree on a growing tip, keep the genesis
protocol version in the Conway ledger, put 11.6 in every header of both eras,
and log no invalid block.
First run, 2026-12-29 at `56ce3a80`, on a Linux runner (a Haskell-only
control): all seven checks passed. The last Babbage tip seen was block 27 at
slot 878 (epoch 1). Both nodes reported Conway from slot 1013 (epoch 2) and
agreed at block 38, slot 1194. The Conway ledger's protocol version was 10.0,
and the 38 headers from Origin were 28 Babbage (era index 5) and 10 Conway
(era index 6), all with protocol version 11.6. Neither node logged an invalid
block. This smoke shows the knob works. It is not a judged run.

## Project runs: `devnet-run` and the devnet lock

Inside the project, every devnet runs on one shared devnet host through
`infra/devnet/devnet-run`. It ships the committed tree of a git ref to the host
and runs a command there under a lock. The host has two lock slots (m7.0.6b):
the **long slot**, one devnet at a time with no time limit (the m7.0.6 lock,
and the default), and the **short slot**, one more devnet next to it for
checks of at most 15 minutes.

The console names neither the host nor its paths, so it can be pasted into a
results file or a PR as it is. Both ssh calls run at `LogLevel=ERROR`, which
drops the "Connection to <host> closed." line `ssh -tt` prints at INFO and
keeps real errors. The teardown names its log as
`$VIBE_DEVNET_DIR/logs/<project>.log` (or `.../short/logs/...`), not as the
expanded lock directory.

```bash
cp infra/devnet/devnet.local.env.example infra/devnet/devnet.local.env   # gitignored
$EDITOR infra/devnet/devnet.local.env        # VIBE_DEVNET_HOST, VIBE_DEVNET_SESSION

# The acceptance smoke check (the default command), on one profile: both Haskell
# nodes forge and agree, header PV per profile. It starts no vibe-node.
infra/devnet/devnet-run --purpose "smoke after #NNN" --duration 25m --profile conway

# The M7.0.6 smoke of a commit: the smoke battery, whose first step (vibe-follows)
# builds and starts vibe-relay and needs it to sync to a Haskell tip, failing at
# once on a block it cannot decode. The battery exits 1 by design (its
# deliberate-fail step); the smoke passes when every step's verdict is the one
# the header of batteries/smoke.toml lists, vibe-follows "pass" first of all.
infra/devnet/devnet-run --purpose "M7.0.6 smoke after #NNN" --duration 1h \
    -- infra/devnet/scripts/battery.sh infra/devnet/batteries/smoke.toml

# The same check in the short slot, next to a long run (images already on the host):
infra/devnet/devnet-run --slot short --purpose "quick smoke" --duration 10m \
    -- env TIMEOUT=420 infra/devnet/scripts/smoke.sh

# A short check of this commit's vibe-node and test images: first a long run of
# the same commit that builds them, then the short run that requires them.
infra/devnet/devnet-run --purpose "build images" --duration 30m \
    -- docker compose -f infra/devnet/docker-compose.yml --profile vibe --profile tests \
       build vibe-node devnet-tests
infra/devnet/devnet-run --slot short --require-image-commit --purpose "quick tests" \
    --duration 15m -- env MIN_BLOCKS=50 TIMEOUT=600 infra/devnet/scripts/run_devnet_tests.sh -k handshake

# The live N2N tests (tests/integration/devnet):
infra/devnet/devnet-run --purpose "devnet tests" --duration 45m \
    -- infra/devnet/scripts/run_devnet_tests.sh

# A memory soak with the m7.0.13 sampler, alone on the host (both slots):
infra/devnet/devnet-run --exclusive --purpose "memory soak" --duration 1h \
    -- env SOAK_SECONDS=2700 infra/devnet/scripts/memsoak.sh

# The M7.2.6 kill cycles (100 SIGKILLs of a keyless vibe-node relay):
infra/devnet/devnet-run --purpose "m7.2.6 kill cycles" --duration 4h \
    -- infra/devnet/scripts/killcycle.sh

# The M7.7.4b N2N handshake both ways, and the M7.7.4c / M7.7.5 keep-alive /
# M7.7.7d soak (a keyless vibe-node relay, aliased vibe-node by
# docker-compose.relay-alias.yml, that dials and is dialled by both Haskell
# nodes for DURATION=4500 s, after the raw handshake and mux-teardown captures
# against haskell-node-1). Both logs are judged over [SOAK_START, SOAK_END]:
# one dial per Haskell node (no redial), no handshake failure on either side
# (vibe outbound: "handshake outcome"; vibe inbound: "N2N inbound <peer>:
# handshake failed"; Haskell: a Handshake error or refusal trace), no StIdle
# time-out in vibe's log, no
# keep-alive StClient time-out or DecoderFailure on either side, the follower
# checks (a ChainSync.Server.RollBack per inbound connection, no
# FollowerNoLongerInMem, ImmutableTipNotOnMemChain or MsgNoBlocks), and no
# RolledBackPastIntersection, InvalidRollForward or StMustReply time-out in the
# Haskell logs. Output in $DEVNET_LOG_DIR/<project>.n2n/: the captures,
# vibe-relay.log and haskell-nodes.log (windowed), summary.txt, marks.json
# (SOAK_START, SOAK_END) and summary.json (verdict, reason, counts); exit 0
# pass, 1 fail, 2 void or setup error.
infra/devnet/devnet-run --purpose "m7.7.4b N2N both ways" --duration 95m \
    -- infra/devnet/scripts/n2n_both_ways.sh
# As battery steps (BATTERY_DIR set: plain `docker compose` over the runner's
# COMPOSE_FILE, which must hold docker-compose.relay-alias.yml; output straight
# into the step's DEVNET_LOG_DIR). SKIP_SETUP=1 skips the builds, devnet-init
# and the Haskell start; a battery implies it, and SKIP_SETUP=0 there is void
# (setup would run `up` on the running Haskell nodes); by hand it stays 0.
# SKIP_PRECAPTURE=1 skips the captures; PRECAPTURE_ONLY=1 runs only the
# captures. The soak always starts vibe-relay itself (up --no-deps) after
# marking SOAK_START, and is void if vibe-relay is already up. So the runner
# cannot group it with passive steps (a state-changing step runs alone, and a
# passive one that starts vibe-relay is voided by the runner's start-time
# check): until the runner or the N1 plan changes, the soak runs alone:
#   PRECAPTURE_ONLY=1 infra/devnet/scripts/n2n_both_ways.sh   # N1 step 1
#   SKIP_PRECAPTURE=1 infra/devnet/scripts/n2n_both_ways.sh   # N1 step 2

# The M7.8.1e C1 N2C cases (cardano-cli handshake, ping and query tip against a
# running vibe-relay's N2C socket, judged against the frozen Haskell half; a
# read-only battery step, or by hand next to a running relay; see "The C1 N2C
# cases" below):
COMPOSE_PROJECT_NAME=<project> DEVNET_LOG_DIR=<dir> infra/devnet/scripts/n2c_c1_cases.py

# The 5.10 live Plutus battery (VNODE-571): 37 phase-2 transactions to
# haskell-node-1 as raw N2C MsgSubmitTx, one BATTERY <json> console line per
# answer (no vibe-node). The raw console names the host: write it to a scratch
# directory outside the repository, never into the tree. Freeze it with
# `python -m tests.plutus.ledger.plutus_devnet freeze <scratch>/run.console` from
# packages/vibe-cardano, which refuses a console inside the repository, an
# incomplete or unpinned run and host-side text; run the privacy check on the
# two frozen files before committing them:
infra/devnet/devnet-run --purpose "5.10 Plutus devnet battery" --duration 30m \
    --profile conway --ref <commit> -- infra/devnet/scripts/plutus_battery.sh \
    2>&1 | tee <scratch>/run.console

# The m7.7.8 chain-sync client pcap (Haskell as the client; a tcpdump sidecar,
# vibe-devnet-tcpdump:local, in haskell-node-1's namespace; the raw pcap is
# deleted on the host and only the extracted payload hex is kept):
infra/devnet/devnet-run --purpose "m7.7.8 chain-sync client pcap" --duration 20m \
    -- infra/devnet/scripts/chainsync_pcap.sh

# The M7.7.2 part 1 (NET-2) SDU pcap: a passive battery step beside the N2N
# soak (see "SDU pcap"); it starts, stops or recreates no service.
# Re-judge a step folder's capture by hand (no docker):
DEVNET_LOG_DIR=<step folder> PROJECT=vibe-devnet-x infra/devnet/scripts/sdu_pcap.sh --judge
# The same capture beside N1's tx load, judged for M7.7.6 (NET-18): the
# mini-protocol 4 messages both ways (see "Mini-protocol 4 pcap"). Its
# re-judge runs the judge in the devnet-tests image (docker run, no network):
DEVNET_LOG_DIR=<step folder> PROJECT=vibe-devnet-x JUDGE=mp4 infra/devnet/scripts/sdu_pcap.sh --judge

# The M7.2.11b metrics scrape (PrometheusSimple on 127.0.0.1:12798 in every
# node's container; Mem.resident against the process's RSS around each scrape,
# for haskell-node-1 and vibe-node):
infra/devnet/devnet-run --purpose "M7.2.11b metrics scrape" --duration 20m \
    -- infra/devnet/scripts/metrics_scrape.sh

# The m7.5.8 cost-model governance run (PV 11 hard fork, then a costModels
# ParameterChange, with minting scripts before and after; vibe-node takes no part).
# Every result is a GOVREC line on the console: tee it, then freeze it with
# infra/devnet/scripts/freeze_cost_model_governance.py --log <console>:
infra/devnet/devnet-run --purpose "m7.5.8 cost-model governance" --duration 40m \
    -- infra/devnet/scripts/cost_model_governance.sh

# The m7.0.12 devnet scenarios: each one's Haskell control, then vibe, on fresh devnets:
infra/devnet/devnet-run --purpose "m7.0.12 scenarios" --duration 2h30m \
    -- infra/devnet/scripts/scenario.sh --all --seed 7

# The m7.0.14 power-loss cycles: the Haskell control first, then vibe (LazyFS):
infra/devnet/devnet-run --purpose "m7.0.14 power loss" --duration 4h \
    -- env MODE=power-loss SERVICE=haskell-relay CYCLES=50 infra/devnet/scripts/killcycle.sh

# The M7.0.12 hard fork from protocol version 10.0 to 11.0 (Haskell only),
# with the ledger stored around both boundaries:
infra/devnet/devnet-run --slot long --profile conway \
    --purpose 'M7.0.12 PV10-11 HardForkInitiation' --duration 2h \
    -- infra/devnet/scripts/hardfork_pv11.sh

# The M7.7.5 peer-sharing check (NET-16, LIVE-5): vibe-relay recreated with an
# IP-literal topology and a keyless PeerSharing: true Haskell relay warm to it
# (see "Peer sharing"):
infra/devnet/devnet-run --purpose "M7.7.5 peer sharing" --duration 30m \
    -- infra/devnet/scripts/peer_sharing_capture.sh

# The M7.4.21 applyTx timing: Haskell (the pinned ledger oracle) and vibe's
# library MEMPOOL on the gate corpus, alone on the host (both slots); results in
# infra/devnet/results/m7.4.21/:
infra/devnet/devnet-run --exclusive --purpose 'M7.4.21 applyTx timing' --duration 45m \
    -- infra/devnet/scripts/applytx_timing.sh
```

```mermaid
sequenceDiagram
    participant L as devnet-run (local)
    participant H as host-run.sh (devnet host)
    participant D as Docker
    L->>H: git archive REF | ssh (SD/runs/<project>/)
    L->>H: ssh -tt host-run.sh
    H->>H: short slot: refuse --duration over the limit
    H->>H: flock SD/LOCK (busy: print HOLDER, join QUEUE, wait); exclusive: DIR/LOCK, then DIR/short/LOCK
    H->>H: write HOLDER
    H->>D: remove the slot's stale containers, volumes, networks
    H->>H: VIBE_DEVNET_PREFLIGHT, if set (non-zero: refuse)
    H->>D: long: build vibe-node/haskell-oracle:11.2.4 if needed; short: never build. Refuse unless the image ID is pinned
    H->>D: print the revision of each repo-built image the run uses
    H->>D: COMMAND (long: vibe-devnet-<session>-<run-id>; short: vibe-devshort-<session>-<run-id>, under timeout)
    H->>D: trap EXIT/INT/TERM/HUP: save logs, compose down -v
    H->>D: sweep the slot's prefix, then the run's compose project label (containers, then networks and volumes)
    H->>D: long: tag each :local of the shipped commit <repo>:<commit12>, keep the 5 newest such tags
    H->>D: long: print the count of untagged vibe-devnet-* images (read-only, never pruned)
    H->>H: clear HOLDER, release the lock(s)
```

`SD` is the slot's lock directory: `$VIBE_DEVNET_DIR` itself for the long slot
(as before the short slot existed) and `$VIBE_DEVNET_DIR/short` for the short
slot.

| | Long slot (default) | Short slot (`--slot short`) |
|---|---|---|
| Lock, `HOLDER`, `QUEUE` | `DIR/LOCK`, `DIR/HOLDER`, `DIR/QUEUE` | `DIR/short/LOCK`, `DIR/short/HOLDER`, `DIR/short/QUEUE` |
| Run directories, logs | `DIR/runs/`, `DIR/logs/` | `DIR/short/runs/`, `DIR/short/logs/` |
| Compose project | `vibe-devnet-<session>-<run-id>` | `vibe-devshort-<session>-<run-id>` |
| Time limit | none (`--duration` is informational) | `VIBE_DEVNET_SHORT_MAX`, default and ceiling 900 s: a larger `--duration` is refused, and the command is stopped at the limit |
| Images | builds what it needs (the pinned oracle image, the compose images); tags the repo-built images of the shipped commit `<repo>:<commit12>` | only images already on the host; any build or pull fails fast; with `--require-image-commit`, only `<repo>:<commit12>` of the shipped commit |

The lock follows the rework plan §1, "Devnet host and lock", in each slot:

- The run holds `SD/LOCK` with `flock` on its own file descriptor, so a run
  that crashes releases it.
- `SD/HOLDER` names the current run: session, branch and commit, purpose,
  start time (UTC), expected duration and compose project (short and
  exclusive runs also show `slot=short` or `slot=exclusive`).
- A run that finds the lock held prints `HOLDER`, appends itself to
  `SD/QUEUE` and waits. `--no-wait` gives up instead (exit 75). A signal
  while it waits (Ctrl-C, a dropped connection, a `kill` of the run) removes
  its `QUEUE` line and ends it at once, not when the lock comes; only a
  `KILL`, which cannot be caught, leaves a stale `QUEUE` line.
- On acquiring the lock, the run removes the slot's leftover containers,
  volumes and networks (names starting with the slot's project prefix) and
  the slot's run directories of dead runs. On exit, whatever the cause, it
  saves the compose logs to `SD/logs/<project>.log`, tears down its compose
  project and removes the slot's remaining resources, and every container,
  network and volume labelled with the run's own compose project (see "The
  sweep by compose project label" below).
- It touches nothing else on the host: no prune, no sudo. The only images it
  removes are old per-commit tags of its own two repositories (see "Image
  tags" below).

**Slot-scoped sweeps, safe against older trees.** `devnet-run` ships the tree
of the caller's ref, so a branch made before the short slot still runs the
m7.0.6 `host-run.sh`. That script removes every container, volume and network
whose name matches `^vibe-devnet-` and every `DIR/runs/vibe-devnet-*` run
directory, and knows nothing of `DIR/short`. The short slot is built so that
none of that reaches it: its prefix `vibe-devshort-` does not match
`^vibe-devnet-` (neither prefix is a prefix of the other), and its lock,
`HOLDER`, `QUEUE`, run directories and logs are all under `DIR/short/`. The
long slot's sweep matches only `^vibe-devnet-` and `DIR/runs/`; the short
slot's only `^vibe-devshort-` and `DIR/short/runs/`. The Docker-free tests run
the m7.0.6 script (`tests/conformance/devnet_lock/recorded/`) against a short
devnet in progress to keep that true.

**The short slot's limit.** `--duration` must be at most
`VIBE_DEVNET_SHORT_MAX` seconds (default 900; a setting can only lower it,
which the tests use). The command runs under `timeout -k
VIBE_DEVNET_SHORT_GRACE VIBE_DEVNET_SHORT_MAX` (grace default and ceiling
30 s, so a command that ignores `TERM` is gone 930 s after it started): at
the limit its whole process group gets `TERM`, and `KILL` after the grace.
The normal teardown then runs. The limit counts from the start of the
command, so queueing does not use it up. Neither the command nor the
preflight inherits a lock descriptor (see "Which descriptors a child
inherits" below); the teardown's sweep removes the run's containers,
detached ones included (see below). Scripts with a wait of their own should
keep it inside the limit (`smoke.sh`'s `TIMEOUT` defaults to 900 s, hence
`TIMEOUT=420` above).

**No builds in the short slot.** The command sees `docker` through
`lib/short-slot-bin/docker`: `docker build`, `buildx`, `pull` and `compose
pull` are refused; `docker compose build SERVICE` only checks that the image
is on the host; `compose up`/`create`/`run` refuse `--build` and `--pull`,
check their services' images (dependencies included) and run with
`--no-build --pull never`; `compose watch` and `up --watch` are refused;
`docker run`/`create` get `--pull=never`. `docker tag`, `load`, `import` and
`commit` (and their `image`/`container` forms) are refused too: they make or
rename an image, such as a per-commit tag or `:local` that another run then
trusts. Removals, prunes and scaling are refused as well: `docker rmi`,
`image rm`/`image remove`/`image rmi` (docker's aliases of one command),
every prune (`image`, `system`, `container`,
`volume`, `network`, `builder` and `buildx prune`), `compose scale`,
`--scale` on `compose up`/`create`, and `compose down --rmi`. The message
names the subcommand and says the short slot cannot remove, prune or scale:
images and the build cache are shared by every run, and each service runs
once. The wrapper finds the subcommand past docker's and compose's own
options (`docker -D rmi ...`, `docker compose -f F -p P up --scale
x=2`, compose's hidden, deprecated `--workdir DIR` included, which also
counts for the build and project checks). `compose down` (`-v`, `--remove-orphans`) and `docker rm`/`container
rm` of the run's own containers still work, as do image reads. Compose runs only as the run's own
project (or a sub-project of it, below): a `-p` or `COMPOSE_PROJECT_NAME`
naming another is refused, so a short run cannot reach the long slot's
devnet. A `docker run`/`create`
container is named `<project>-run-...` (a `--name` must start with
`<project>-`) and labelled `com.docker.compose.project=<project>`, so even a
detached one is removed by the teardown's sweep instead of outliving the
limit, and the run can stop and remove it (below); a `--label` that puts it
in another project is refused. If the pinned oracle image is not on the
host, a short run stops at once with a message instead of building it. By
default the images the short slot uses are whatever the last long-slot build
left under their tags (`vibe-devnet-init:11.2.4`, `vibe-devnet-vibe-node:local`,
`vibe-devnet-tests:local`), possibly from another branch, and the run log
names each image's ID, creation time and revision. A short check of this
commit's vibe-node or test code needs `--require-image-commit` (next).

**Options before the subcommand: an allowlist** (follow-ups part 3). The
wrapper accepts, before docker's subcommand and before compose's, only the
options on two lists in `lib/short-slot-bin/docker`, and refuses any other
with a message that names it (fail closed: an option nobody listed is
refused, instead of an option somebody remembered to deny). Each entry
records whether the option takes a value, given as the next argument or as
`--opt=value` (short ones also `-oVALUE`, `-o=VALUE`), so the subcommand is
always found past it.

| Before | Option | Value | Why it is allowed |
|---|---|---|---|
| `docker` | `--version`, `-v`, `--help`, `-h` | no | print and exit |
| `docker` | `-D`, `--debug` | no | the client's own debug output |
| `docker` | `-l`, `--log-level` | yes | the client's own log level |
| `docker compose` | `-f`, `--file` | yes | used by `smoke.sh`, `run_devnet_tests.sh`, `killcycle.sh`, `memsoak.sh`, the teardown and every compose example here |
| `docker compose` | `-p`, `--project-name` | yes | used the same way; the project must still be the run's own |
| `docker compose` | `--profile` | yes | used by `run_devnet_tests.sh`, `killcycle.sh`, the teardown and the build example above |
| `docker compose` | `--project-directory`, `--workdir` (its hidden, deprecated alias) | yes | only where relative paths resolve |
| `docker compose` | `--ansi`, `--progress`, `--parallel` | yes | output and concurrency only |
| `docker compose` | `--dry-run` | no | runs nothing |

Not on the lists, so refused: docker's `--context`, `-c`, `-H`/`--host`,
`--config` and the `--tls*` options (another daemon, or another CLI
configuration with its own plugins), and compose's `--env-file`,
`--compatibility`, `--all-resources` and any other. Nothing in the repo uses
them in a short run; one that becomes needed is added to the list with its
reason. The Docker-free tests run every docker call of the scripts that the
short-run examples above and in `docs/reference/testing.md` start through
the wrapper and expect each to pass.

**Only the run's own project** (follow-ups part 3). A short run removes and
controls only its own compose project's containers, volumes and networks.
These commands pass only when every object they name carries docker
compose's own label `com.docker.compose.project=<the run's project>`
(`VIBE_SHORT_SLOT_PROJECT`, which `host-run.sh` gives the command,
`vibe-devshort-...`, or a sub-project of it; see "The run's project" below):

| Kind | Commands (and their `docker container ...` forms) | Why |
|---|---|---|
| container | `rm` (`container rm`/`remove`), `stop`, `kill`, `restart` | removes or stops another run's node |
| container | `pause`, `unpause`, `start` | freezes, or starts what another run stopped on purpose (a kill cycle's relay) |
| container | `update` | changes another run's memory, CPU or restart policy |
| container | `rename` (the old name; the new one must start with `<project>-`, as a `--name` must) | moves a container out of its slot's sweep |
| container | `exec`, `attach` (the container), `cp` (the `CONTAINER:PATH` side) | runs a process in, signals, or writes files into another run's container |
| volume | `volume rm`, `volume remove` | deletes another run's chain data or generated keys |
| network | `network rm`, `network remove` | removes another run's network |
| network | `network connect`, `network disconnect` (the network and the container) | joins two devnets, or cuts a node off |

The wrapper reads the label through the real docker
(`docker container|volume|network inspect -f ... -- REF`), so a name and an
ID prefix resolve exactly as the command would resolve them (volumes have
names only). It is never decided by a name prefix. An object of another
project, one with no compose project label, one that does not exist (or an
ambiguous ID prefix) is refused, and the message names each such object and
its project; one such object refuses the whole command. `compose
down`/`rm`/`stop`/`kill` of the run's own project work as before, and
compose with another project's `-p` stays refused. Read-only commands
(`ps`, `logs`, `inspect`, `volume ls`, `network ls`) are not restricted.
Because `docker rm -f` of a container that is already gone is now refused
(exit 3) instead of a silent success, a short script should remove only what
it knows exists. Elder, 2026-12-24: accepted as it is, failing closed.

The wrapper finds the objects as docker's own flag parser does: `--opt=V`
carries its value, and in a cluster of short options such as `-itu V` the
first letter that takes a value takes the rest of the cluster or the next
argument (so `exec -ie <own container> <other container> ...` is read as
an `exec` in the other one, and refused). Where one positional has a role
(`exec`'s container, `attach`'s, `rename`'s old name, `network connect` and
`disconnect`'s network and container), an option the wrapper does not know
for that command is refused, naming it: if it took a value, it would move
the role to the next argument. For the commands whose every positional is
an object, an unknown option is taken to take none, so its value is checked
as one more object.

Two more rules came from the adversarial review:

- `compose down -v` (`--volumes`) passes only if each volume of the compose
  file that exists on the host and is not `external` carries the run's
  project label. compose (v2.38, checked on the local machine) removes those
  by their name whatever their label, so a compose file whose volume says
  `name: <another run's volume>` would remove it; networks it removes only
  under the project's label. The names come from compose's normalised
  model (`docker compose config`, with the same `-f`/`-p`/`--profile`), and
  the wrapper refuses if it cannot read a name for every volume that
  `config --volumes` lists.
- `docker context create`, `rm`/`remove`, `update`, `use` and `import` are
  refused: the current context is docker's CLI configuration, shared by every
  run on the host and by the teardowns, so `context use` would be
  `--context` made lasting. `context ls`, `inspect`, `show` and `export`
  pass.

**What a short run creates** (follow-ups part 4). The teardown's sweep
removes the slot's containers, volumes and networks by name (`^vibe-devshort-`),
and those labelled with the run's compose project (the sweep by label,
below), so every object a short run creates must carry the run's prefix or
its project label, or it outlives the run. docker gives no label to what it
makes itself (a volume of `docker run -v NAME`, an anonymous volume), so the
wrapper holds names to the prefix. Containers already did (`<project>-run-...`, above);
compose names its own objects `<project>_<name>` and `<project>-<service>-N`.
The wrapper now holds the other ways to create one to the same rule:

| Command | Rule |
|---|---|
| `docker volume create NAME`, `network create NAME` | `NAME` (or a volume's hidden `--name`) starts with `<project>-` or `<project>_`; another is refused, naming it |
| `docker volume create` with no name | named `<project>-vol-<pid>-<n>` by the wrapper |
| `docker network create` with no name | refused (docker needs one too) |
| both | `--label com.docker.compose.project=<project>` stamped as the last option (before a `--` that ends them), so it wins over a `--label` of the command; a `--label` naming another project is refused |
| `docker run`/`create` `-v NAME:PATH`, `--volume`, `--mount type=volume,source=NAME` (type volume is docker's default) | if no volume `NAME` exists, docker would make it: `NAME` must start with `<project>-` or `<project>_`; an existing volume, a bind mount (a source with a `/`, or starting with `.`) and an anonymous volume (no source) pass |
| every new name above | only docker's name characters, `[A-Za-z0-9_.-]` (adversarial review: docker 28 accepts a network called `<project>-a b`, and the sweep read it as two names) |
| `docker run`/`create` `--mount` | read as docker reads it, one CSV record in which a quoted field keeps its commas (adversarial review: in `src=X,"dst=/x,type=bind"` the `type=bind` is part of the target, and docker makes the volume `X`); a stray quote, which docker rejects too, is refused |
| `docker compose run --name NAME` | `NAME` starts with `<project>-`, as `docker run --name` must (adversarial review: the one-off container left the sweep, and under a sub-project the teardown's `compose down` too) |
| `docker compose run -v NAME:PATH`, `--volume` | as `docker run -v`: a new named volume starts with `<project>-` or `<project>_` (follow-ups part 4, last item: docker makes it without compose's project label, so neither sweep would find it). In a cluster, `-T` (`--no-TTY`) takes no value, so `-Tv NAME:PATH` is checked too (adversarial review of the last item). A compose file's volume key (`env`) is not a volume's name to this check: give the full name, `<project>_env`, which carries the run's prefix and so passes (the refusal says so) |
| `docker compose run -l`/`--label` | a `com.docker.compose.project` label is the run's own project or a sub-project, as `docker run --label` must be (adversarial review of the last item: `compose run -l` adds or overrides a label of the one-off, which could then be another project's to that project's label sweep) |
| `docker rm`, `container rm`/`remove` of the run's own container | passed on with `-v`, so the container's anonymous volumes go with it (adversarial review: their random names leave every name sweep); named volumes stay, as without `-v` |

An unnamed volume is named rather than refused: docker gives it a random
64-hex name, which no name sweep can tell from another run's, while
`<project>-vol-...` is swept like every other object of the run, and a
script that reads the name `volume create` prints keeps working. The label
lets the run remove its volume or network again (the own-project rule
above). A volume that `docker
run` creates has no label (docker makes it), so the run cannot `volume rm`
it, but the sweep still removes it. `volume create` and `network create`
take docker 28's options; one positional is the name, so an unknown option
is refused (it might take the name as its value). The `-v` and `--mount`
check scans every argument, the container's own command included (as the
`--name` and `--label` checks do), so it errs on refusing: a command
argument after a `-v` that looks like `NAME:PATH` is checked too. The
Docker-free tests run a short run that creates one of each and check that
its teardown leaves no object behind.

The sweep itself (both slots) reads `ps -a`, `volume ls` and `network ls`
one name per line and passes each name whole, never split into words, and
removes containers with `rm -f -v`, so an anonymous volume of a container
the run left behind (a `docker run -d -v /data`, or an image's `VOLUME`)
goes with it (adversarial review). The review's live check is in
`results/m7.0.6b/` ("Follow-ups part 4: adversarial review").

**The sweep by compose project label** (follow-ups part 4, last item;
Elder, 2026-12-24). The name sweep misses an object a run makes under a
name without its prefix but with its compose project label: a compose
file's volume or network `name:`, a `container_name:`, and an object a
command stamped with the label through the real docker. So the teardown, in
both slots, also removes every container, network and volume whose
`com.docker.compose.project` label is the run's own project or a
sub-project `<project>-<suffix>` (as `tipmon-check.sh`'s `TIPMON_SUFFIX`
makes; the wrapper counts the same ones as the run's own):

- *How it reads the label.* docker's own filter and format, never a name:
  `docker ps -a --no-trunc`, `network ls --no-trunc` and `volume ls`, each
  with `--filter label=com.docker.compose.project` (so an object without
  the label is never listed) and `--format '<ID> {{json (.Label
  "com.docker.compose.project")}}'` (a volume's name for its ID: volumes
  have no ID, and docker allows no space in a volume's name). The label as
  JSON keeps a value with a newline or a space on its one line, and
  `host-run.sh` compares it whole: `"<project>"` or `"<project>-` and at
  least one more character. `<project>x` is another project, and
  `<project>-` alone is not a sub-project.
- *What it removes.* Containers with `rm -f -v` by ID (their anonymous
  volumes go with them), then networks with `network rm` by ID and volumes
  with `volume rm` by name. Never `--force` on a network or a volume, never
  a prune, never an image. Another project's object and one without the
  label are never listed, so never removed.
- *Order.* Containers first, by name and then by label, then volumes and
  networks, by name and then by label: a labelled container with a free
  name may use a volume named with the slot's prefix (a `docker run -v
  <project>-data:/x`, which docker makes without the label), and the name
  sweep can remove that volume only once the container is gone.
- *Gone or refused.* An object removed since the list (by another client)
  and one docker will not remove (a volume another project's container
  uses) are no error: docker removes the rest, the teardown keeps the
  command's exit code, and it prints counts only, never a name:
  `devnet-run: removed by the run's compose project label: N object(s)`,
  and `N object(s) with the run's compose project label ... left: docker
  would not remove ... (not forced)` when docker refused some.
- *Only the run's own project.* The long and short prefixes never match
  each other's projects, each slot runs one run at a time, and an exclusive
  run sweeps the label of its one project once. The start of a run does
  not sweep by label (nothing of its project exists yet); its name sweep is
  as before.
- *Both slots* (Elder, 2026-12-24: the sweep's changes apply to the long
  slot too). A long command has no wrapper, and the long teardown's
  `compose down` reads only the repo's compose file under the run's own
  `-p`, so an object a long command makes through another compose file or a
  sub-project's object with a free name outlived it; the label sweep is
  limited to objects that carry the long run's own project label, which no
  other run or workload carries (a long project is
  `vibe-devnet-<session>-<run-id>`), so it is strictly safer. Nothing in the repo labels an object
  with a long run's project to keep it past the run.

The Docker-free tests are in
`tests/conformance/devnet_lock/test_label_sweep.py`, and the live check on
the devnet host in `results/m7.0.6b/` ("Follow-ups part 4: the sweep by
compose project label").

**The run's project and the docker client settings** (follow-ups part 4).
The wrapper takes the run's project from `VIBE_SHORT_SLOT_PROJECT`, a
variable of its own that `host-run.sh` sets read-only and exports for the
short slot only, and that no script sets. It no longer reads `PROJECT` at
all: scripts change it (`tipmon-check.sh` with `TIPMON_SUFFIX` sets
`PROJECT=$PROJECT-<suffix>`), and a script that set it to another run's
project by mistake would have moved every check there. `COMPOSE_PROJECT_NAME`
is read only as compose reads it, as the project of a compose command with
no `-p`, and checked like a `-p`. A **sub-project**, `<project>-<suffix>`,
is the run's own: its names start with `<project>-`, so the sweep removes
them, and no other run's project starts so (one short run at a time; long
runs are `vibe-devnet-*`). That keeps `tipmon-check.sh`'s suffix working in
the short slot: compose runs as `<project>-p`, and the run can stop, pause
and disconnect that project's containers. Bash does not pass the read-only
mark to child processes, so a script could still assign the variable; none
does.

`host-run.sh` also records, as the slot starts, `DOCKER_HOST`,
`DOCKER_CONTEXT` and `DOCKER_CONFIG`, each as `set:<value>` or `unset`, in
`VIBE_SHORT_SLOT_DOCKER_HOST`, `..._CONTEXT` and `..._CONFIG`. These are the
environment forms of the refused `--host`, `--context` and `--config`.
Every wrapper call compares the three with the record and refuses (exit 3)
if any differs: set where it was unset, unset where it was set (an empty
value counts as set), or another value. The message names the variable and
says "is set, and was unset when the slot started", "is unset, and was set
when the slot started" or "differs from the slot's", never a value, which
could carry a host or a path. A missing record is refused too (the wrapper
runs only under `devnet-run`). Other variables docker and compose read
(`DOCKER_TLS_VERIFY`, `DOCKER_CERT_PATH`, `DOCKER_API_VERSION`,
`COMPOSE_FILE`, `COMPOSE_PROFILES` and the like) are not recorded.

**What the wrapper keeps, and its limits.** `compose down --rmi` stays
refused; scaling through a compose file's own `scale:`/`replicas:` is
accepted (only `compose scale` and `--scale` are refused). The wrapper stops
accidental builds and escapes; it is not a sandbox. Each limit it keeps is
below with its decision and its owner, so that a deferral names who would
pick it up. "Limit" means it stays out of the wrapper's scope and is
documented; "accepted" means the behaviour stays as it is by decision. The
owner of every row is m7.0.6b, lane S0b, Plane VNODE-642: for a limit, the
lane that would take it up; for an accepted one, the lane that would take
it up if it were reopened.

| Limit | Decision | Owner |
|---|---|---|
| *Direct paths to the real docker*: `VIBE_DEVNET_REAL_DOCKER` or an absolute path, anything that finds docker without the command's `PATH` (`command -p docker`, `env -i docker`, a `PATH` the script puts in front), a standalone `docker-compose` binary, and a script that assigns `VIBE_SHORT_SLOT_*` itself. What such a docker makes with the run's prefix or its project label is still swept (by name, or by label) | limit (Elder, 2026-12-24) | owner: m7.0.6b, lane S0b, VNODE-642 |
| *`HOME` and the other `DOCKER_*` and `COMPOSE_*` variables*: with `DOCKER_CONFIG` unset, docker reads its CLI configuration (contexts, the current context, CLI plugins) from `$HOME/.docker`, so a command run with another `HOME` reads another configuration; `HOME` is not recorded. Nor are `DOCKER_TLS_VERIFY`, `DOCKER_CERT_PATH`, `DOCKER_API_VERSION`, `COMPOSE_FILE`, `COMPOSE_PROFILES` and the like (only `DOCKER_HOST`, `DOCKER_CONTEXT` and `DOCKER_CONFIG` are held, above) | limit (Elder, 2026-12-24, pick 4) | owner: m7.0.6b, lane S0b, VNODE-642 |
| *Compose's anonymous volumes and `compose rm -v`*: when the run itself removes a compose container without `-v` (`compose down` or `compose rm` without `-v`), its anonymous volumes stay, under random names and without compose's project label (compose 2.35.1 on the devnet host, checked live), so neither sweep finds them; neither the repo's compose file nor its images make one | limit (Elder, 2026-12-24, pick 4) | owner: m7.0.6b, lane S0b, VNODE-642 |
| *Pre-created labelled run volumes*: the label sweep trusts docker's label. An object something outside the run labels with the run's project (or a sub-project) through the real docker, before or during the run, is taken as the run's own and removed by its teardown; and a volume that `docker run -v NAME` makes is unlabelled, so only its name, which carries the run's prefix, gets it swept | limit (Elder, 2026-12-24, pick 4) | owner: m7.0.6b, lane S0b, VNODE-642 |
| *Another run's objects reached through options*: a `docker run`/`create` option that names an existing object of another run (`-v OTHER:...`, `--mount source=OTHER`, `--network OTHER`, `--pid`/`--ipc`/`--network container:X`, `--volumes-from X`), `network create --config-from X`, and a compose file whose `up` names another run's object (a volume or network whose `name:` is another run's can be mounted or joined, though not removed, and neither sweep removes it: it carries the other run's label) | limit (Elder, 2026-12-24) | owner: m7.0.6b, lane S0b, VNODE-642 |
| *Daemon-wide commands*: plugin writes (`plugin install`, `enable`, `disable`, `rm`, `set`, `upgrade`, `push`), swarm, `service`, `node`, `secret`, `config` and `stack`, `system dial-stdio`, `checkpoint create`, and CLI plugins run as `docker <name>` | limit (Elder, 2026-12-24) | owner: m7.0.6b, lane S0b, VNODE-642 |
| *exec's option list*: the list of `exec`'s options is docker 28's, and an option not on it is refused (fail closed), so a newer docker's new `exec` option needs adding first | accepted (Elder, 2026-12-24) | accepted limit; owner if reopened: m7.0.6b, lane S0b, VNODE-642 |
| *`rm -f` of a missing container*: refused (exit 3) by the own-project rule instead of docker's silent success (see "Only the run's own project" above), so a short script removes only what it knows exists | accepted (Elder, 2026-12-24) | accepted limit; owner if reopened: m7.0.6b, lane S0b, VNODE-642 |
| *The inspect-to-command race*: between the wrapper's `inspect` and the command, an object of the same name or ID prefix may replace the one it checked; likewise a volume (known by name only) between the label sweep's list and its `volume rm` (containers and networks it removes by full ID) | limit (Elder, 2026-12-24) | owner: m7.0.6b, lane S0b, VNODE-642 |

Closed by the sweep by compose project label (follow-ups part 4, last
item), and so no longer limits: an object a compose file names itself (a
top-level volume or network `name:` outside `<project>_`, a
`container_name:`), compose's one-off containers, a sub-project's objects
with free names, and objects a command stamps with the run's label through
the real docker; and a named volume that `compose run -v NAME:PATH` would
create, which now keeps the run's prefix as `docker run -v` does.

A `docker run`/`create` cannot claim another project: the wrapper's own
`--label` comes last in docker's reading, after any `--label-file`, and a
`--label` naming another project is refused.

**Pinned `vibe-devnet-init` builds (frozen Haskell evidence).** A record frozen
from a devnet-init container names that image's ID, and the evidence gate
(m7.0.15, `tests/conformance/test_evidence_gate.py`) accepts it only when the
ID is pinned here. The build must come from the pinned haskell-oracle base
(`infra/haskell-oracle/README.md`); the capture scripts record both IDs and
check that the base's layers are a prefix of the build's (`images.json`).

| Arch | `vibe-devnet-init:11.2.4` image ID | haskell-oracle base | Built by | Records frozen from it |
|---|---|---|---|---|
| amd64 | `sha256:5136ef347798bee256e8ceb0bf2893556b02abc9e1f4f9e70045d815523c2fd9` | `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38` | the long slot, commit 645cd23c | `tests/conformance/vectors/network/n2c_cli.jsonl`, `n2c_cli.meta.json`, `n2c_cli_haskell.json`, `n2c-cli/` (m7.8.1c, m7.8.17a) |
| amd64 | `sha256:413cd90ec9a4846e0b331f2950fc1b2e017066522b5ef5f9d34b5a312f8b8f1a` | `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38` | the long slot, commit fbb0f581 | `tests/conformance/vectors/network/n2c_ltm_mempool.jsonl`, `n2c_ltm_mempool.meta.json` (m7.8.11a) |
| amd64 | `sha256:f699a2c105b8de77eb0788446536c65252250e1c5037773466cacab6254b265b` | `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38` | the long slot, commit da1ba95a (its five layers start with the base's three) | `tests/conformance/vectors/ledger/plutus-devnet/battery.jsonl`, `battery.meta.json` (M7.5.10, VNODE-571) |
| amd64 | `sha256:b43e91389f5cf0395b17bdb5bf95e4f0ae416eb8f48f6f5eebde830a51dd655a` | `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38` | the long slot, commit ee1eab9f (the same five layers as da1ba95a's build; only the revision label differs) | `tests/conformance/vectors/plutus/cost-model-governance/records.jsonl`, `cost_model_governance.meta.json` (M7.5.8 PLU-9, VNODE-498) |
| amd64 | `sha256:50c86098cc34622586669d7e8f3f7151f6e22b4105b6fd944250051038111143` | `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38` | the long slot, commit 49703f07 (the same five layers as da1ba95a's build; only the revision label differs) | `tests/conformance/vectors/ledger/v3_reject/cases.jsonl`, `run.json`, `meta.json` (M7.5.9b, VNODE-564) |
| amd64 | `sha256:74ecd8ebfc01544ac7e072d98f2a12b3ae51c33c0abffb15ba3a0c3b9546e22b` | `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38` | the long slot, commit a5ebddd9 (`scripts/chaindb_capture.sh`, 2026-12-28; `chain.meta.json`'s `devnet_init_built_from_node_image`, from the run's `facts.json`, records that the base's layers are a prefix of its own) | `tests/conformance/vectors/chaindb/devnet-live-forks/` (`capture.meta.json`), `tests/conformance/vectors/block/devnet-live-chain/` (`chain.meta.json`; its db-analyser snapshots and `env/`) (M7.0.11c) |
| amd64 | `sha256:a7d8d3ec3bdee020dab6c6d16961e45d9e23c55a4be687f4459282f968c9fd8a` | `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38` | the long slot, commit 10288666 (its revision label and per-commit tag; created 2026-12-31). Its five layers start with the base's three, its fourth (the release's `/opt/cardano-node`) is the same layer as the earlier 2026-12-30 build d48239d3's, and only its fifth (the image's own `/opt/devnet` scripts, unused by these runs, which mount the commit's `infra/devnet/scripts` and `packages/vibe-tools/src`) differs | `infra/devnet/results/m7.0.16b/` (`runs.json`, each scenario's `chains.json` and `run/result.json`; M7.0.16b, VNODE-802) |
| arm64 | `sha256:e68ae13fa31332b7762e58e9b003733bae8c0a0e977abed72c83cf1c9a6531f1` | `sha256:66690566d32fb64989f0a1747fa7db48222e9764daf6ff72b5bab7bd3a3c5496` (containerd store) | a local build outside the slots from the tree of commit c49011c6 (M7.0.6: its `/opt/devnet` scripts are that commit's, without the later `probe_tip.py`; containerd image store, created 2026-12-22T00:27Z); its five layers start with the base's three. It holds the release's `cardano-node` 11.2.4, `cardano-cli` 11.7.0.0 and `db-analyser` (git rev `206291115de9cc2c6661827e60748468062f421b`) | `tests/conformance/vectors/consensus/praos-header-replay-preview/` (`replay.meta.json`; m7.3.9b, VNODE-683), `praos-header-replay-preview-pv11-cut/`, `praos-header-replay-preview-pv11-tip/`, `praos-header-replay/chain.json` (m7.3.9b); `tests/conformance/vectors/network/n2c_cli_vibe.json` (m7.8.1c); `tests/conformance/vectors/node/genesis/errors.json` (m7.3.7); `tests/conformance/vectors/serialization/preview-history/summary.json`; the two db-analyser snapshots of `tests/conformance/vectors/ledger/preview-epoch-1519-script-data-hash/` (its README; m7.1.10b); `tests/conformance/vectors/block/devnet-resign-chain/` (`chain.meta.json`; M7.0.11c, `scripts/block_chain.py --keep-keys`: the chain, its snapshots and its three pools' throwaway keys); `tests/conformance/vectors/block/devnet-conway-chain/` (`chain.meta.json`) and `tests/conformance/vectors/chaindb/devnet-conway-forks/` (`capture.meta.json`; M7.0.11e); `tests/conformance/vectors/ledger/epoch-boundary/chain/` (`chain.meta.json`; M7.4.13c) |

**Image tags and `--require-image-commit`.** Three images are built from the
repo's own tree: `vibe-devnet-vibe-node` and `vibe-devnet-tests` (the compose
services `vibe-node`, `vibe-relay`, `devnet-tests` and `vibe-uv-standin`,
tag `:local`), and `vibe-devnet-init` (the service `devnet-init`, Dockerfile.init
and `scripts/init_env.py`, one tag `:11.2.4`, which `probe`, the tip monitor
and the ledger-oracle devnet scripts also use). The power-loss lane's
override (`chaos/docker-compose.chaos.yml`, m7.0.14) builds two more:
`vibe-devnet-chaos-vibe` (its `vibe-relay`, FROM the vibe-node image, tag
`:local` or `VIBE_DEVNET_IMAGE_TAG`) and `vibe-devnet-chaos-haskell` (its
`haskell-relay`, FROM the pinned oracle image, one tag `:11.2.4`). They are
labelled, tagged, trimmed and counted like the init image, and recorded as
below.

- *Labels.* `devnet-run` passes the full ID of the commit it ships to the host
  as `VIBE_DEVNET_REVISION`. The compose file labels every build of those
  three images `org.opencontainers.image.revision=$VIBE_DEVNET_REVISION`
  (empty outside `devnet-run`, shown as "unlabelled"), and so does the chaos
  override for its two. The chaos builds also carry
  `dev.vibe-node.devnet.repository=<repo>`, for the untagged count below.
- *Per-commit tags.* At the end of a long run (in its teardown, still under
  the long lock), each `<repo>:local`, `vibe-devnet-init:11.2.4`, and the
  two chaos images (`vibe-devnet-chaos-vibe:local`,
  `vibe-devnet-chaos-haskell:11.2.4`), whose label is the shipped commit is tagged `<repo>:<commit12>` as well (the
  first 12 digits of the commit). A long run that built nothing leaves the
  tags as they were. `:local` and `vibe-devnet-init:11.2.4` keep working as
  before for every caller, every compose file and the `host-run.sh` of older
  refs, which neither label nor tag the init image.
- *The printed line.* Every run, in both slots, prints after the pinned-image
  line the image ID and revision of each repo-built image it uses, and
  whether that is the shipped commit, or that the image is not on the host.
  In a long run that line is from before the run's own builds; the teardown
  then prints the tags it made.
- *The chaos-image record* (m7.0.14). Every run's teardown, in both slots,
  prints each chaos image on the host, under the tag its compose names
  (`vibe-devnet-chaos-vibe:<VIBE_DEVNET_IMAGE_TAG>`,
  `vibe-devnet-chaos-haskell:11.2.4`), with its full image ID and revision:
  `devnet-run: chaos image vibe-devnet-chaos-haskell:11.2.4 = sha256:...
  revision <commit> (the shipped commit)`. A power-loss run builds both
  before its first cut, so in a long run the line names the images it ran
  (what `results/m7.0.14/README.md` once copied by hand); a short run never
  builds, so it ran the ones named. A run with no chaos image on the host
  prints no such line. The line says what was on the host, not that the run
  used it: a smoke run after a power-loss run prints it too.
- *The opt-in.* `devnet-run --slot short --require-image-commit` (or
  `VIBE_DEVNET_REQUIRE_IMAGE_COMMIT=1`, which only short runs read) makes a
  short run use `<repo>:<commit12>` of the shipped commit instead of `:local`
  (compose reads the tag from `VIBE_DEVNET_IMAGE_TAG`), and refuse at once,
  before it takes or queues for the lock, unless both images are on the host
  under that tag with that label. The message names what is missing and
  tells the caller to run a long-slot build of that commit first. The check
  runs again once the run holds the lock, and the short-slot docker checks
  the label of every repo-built image compose resolves for `build`, `up`,
  `create` and `run`, and of every argument of a plain `docker run`/`create`
  that names one, so the image checked is the image that runs, whatever tag
  the command asks for and however it names the image (`docker.io/library/`,
  a digest after the tag). Without the opt-in a short run is unchanged apart
  from the printed line. An image named only by its ID is not checked: the
  wrapper is not a sandbox. The init image is not part of the check (it
  holds the toolbox and the environment generator, not vibe code); the
  short slot uses `vibe-devnet-init:11.2.4` as it is, and the run log names
  its image ID.
- *Why the per-commit tag, not `:local`.* `:local` is rebuilt by whichever
  long run builds next, including runs of branches that predate the labels,
  and the long slot runs beside the short one: a short run that checked
  `:local` could start one image and then use another. Only a long run of
  this code makes `<repo>:<commit12>`, always from an image labelled with
  that commit, so the tag the check reads is the image compose starts.
- *Retention.* After tagging, a long run keeps the 5 newest `<commit12>`
  tags of each of the five repositories (by exact repository name) and
  untags the older ones with a plain `docker image rm <repo>:<tag>` (the
  image goes when its last tag does). It never removes `:local`,
  `:11.2.4` or any tag that is not
  12 hex digits, never touches another repository, never uses `--force` and
  never prunes. It spares the tag it just made and every tag a queued or
  running short run uses: such a run records `image=<commit12>` in its
  `QUEUE` and `HOLDER` lines, written under the short slot's `QUEUE.lock`,
  which retention holds while it reads them and removes tags. A queued run
  leaves `QUEUE` and writes `HOLDER` in one edit under that lock, so
  retention never sees it in neither (it would otherwise untag the run's
  images in between, and the run's second check would refuse it after its
  wait). If an image's
  creation time cannot be read, retention leaves that repository alone. A
  `docker image rm` that docker refuses (an image a container still uses) is
  reported and the tag kept.
- *Untagged images* (follow-ups part 3). Each rebuild of `:local` or
  `:11.2.4` leaves the previous image untagged (dangling), and the slots
  never prune. Every long-slot teardown (plain or exclusive) prints how many
  such images are on the host, per repository, for example
  `devnet-run: 79 untagged vibe-devnet-* images on the host (not pruned):
  vibe-devnet-vibe-node 12, vibe-devnet-tests 23, vibe-devnet-init 44`
  (the live check, `results/m7.0.6b/`).
  It only reads (`docker image ls -q --filter dangling=true`, then one
  `docker image inspect`); it never removes or prunes. docker keeps no
  record of an untagged image's old name (no `RepoTags`, and a local build
  has no `RepoDigests`), so the count goes by the labels compose itself puts
  on every image it builds: `com.docker.compose.project` is a long run's
  `vibe-devnet-...` (only long runs build), and
  `com.docker.compose.service` is a service that builds one of the three
  repositories (`vibe-node` and `vibe-relay`: `vibe-devnet-vibe-node`;
  `devnet-tests` and `vibe-uv-standin`: `vibe-devnet-tests`; `devnet-init`:
  `vibe-devnet-init`; the chaos override's `haskell-relay`:
  `vibe-devnet-chaos-haskell`). A build whose
  `dev.vibe-node.devnet.repository` label names one of the five
  repositories is counted there instead: the chaos override's `vibe-relay`
  builds `vibe-devnet-chaos-vibe` under the base file's service name, which
  alone would count it as `vibe-devnet-vibe-node`. Chaos vibe builds from
  before the label (m7.0.14 run A and earlier) still count that way. The
  line lists all five repositories, the chaos two last. Not by the revision label: the init image inherits the
  toolbox image's (the cardano-node commit), and other images carry one too.
  An image built outside compose or by another project is not counted. A
  short teardown prints nothing: the short slot builds nothing.
- *Which tags are newest.* By each image's last tag time (docker's
  `Metadata.LastTagTime`: when its build tagged it `:local`, or the teardown
  tagged it), and by its creation time (`.Created`) where docker records no
  tag time. Times are read as instants, whether docker prints them in UTC or
  with the host's offset. Not by creation time alone: the live check showed
  two commits' `vibe-devnet-vibe-node` images with the same creation time,
  because the second build took every layer from the build cache (only the
  label differed), and BuildKit then keeps the cached build's time.

**Which descriptors a child inherits.** `host-run.sh` holds the long lock on
fd 9 and the short lock on fd 7, and, while it edits a queue, checks images
or trims tags, that slot's `QUEUE.lock` on fd 8. A lock lasts as long as any
process holds a descriptor of it. A child that outlives the run (a process
that left the command's process group, which the teardown's group kill does
not reach, or a client of a run that was killed) would keep the lock held
after the run ended. So only `host-run.sh`'s own shell keeps the lock
descriptors, and no program it starts inherits one:

| Child | fd 7 (short lock) | fd 8 (`QUEUE.lock`) | fd 9 (long lock) |
|---|---|---|---|
| a short-slot command (under `timeout`) | closed | closed | closed (not open in a short run) |
| a long run's command, plain or exclusive | closed | closed | closed |
| the preflight | closed | closed | closed |
| every `docker` client of `host-run.sh` (sweeps, image reads and tags, retention, teardown, the oracle build) | closed | closed | closed |
| every other program it starts (`sed`, `grep`, `cat`, `date`, `tee`, `mv`, `sort`, `cut`, `tr`, `find`, `rm`, `mkdir`, `head`: queue edits, `HOLDER` writes, sweeps, retention, tagging) | closed | closed | closed |
| a queue edit's subshell (a fork of the shell that takes `QUEUE.lock`) | closed | the `QUEUE.lock` it takes | closed |
| `flock`, the waiting one included | the descriptor it locks, else closed | the descriptor it locks, else closed | the descriptor it locks, else closed |

The script runs each program through `nofd` (fds 7, 8 and 9 closed on that
program), or closes them itself on the command, the preflight and `flock`.
The other forks of the shell (a command substitution, a pipeline stage) are
the shell itself and keep the descriptors only while they wait for the
program they started.

Measured with `lsof` on the two `LOCK` files against the stub host of
`tests/conformance/devnet_lock`, with a command that left a `sleep` behind
in a session of its own with every descriptor it had: during the command,
plain and exclusive, only `host-run.sh`'s shell held the locks (fd 9, and
fd 7 when exclusive); after the run nothing held either while the `sleep`
was still alive. The tests check each docker client for every lock file at
any descriptor number, and every other program for fds 7, 8 and 9.

Until part 2 of the m7.0.6b follow-ups a long-slot command inherited fd 9, as
in m7.0.6. `devnet-run` ships the `host-run.sh` of the ref it runs, so a run
of a branch that has not merged main since still passes fd 9 to its command,
and a process that command leaves in a session of its own (`setsid`, a
daemon) keeps the long slot locked until that process exits. That window
closes as each lane merges main; it is accepted.

**`--exclusive`.** A long run that also takes the short slot, so that nothing
else runs on the devnet host. It takes the long lock first, then the short
lock, always in that order, and holds both until its teardown. A short run
never waits for the long lock, so two runs never wait on each other. While an
exclusive run waits for a short run to finish, it already holds the long lock
(its `HOLDER` says `slot=exclusive`); short runs that arrive meanwhile queue
behind it. Use it for every run whose numbers must be quiet: memory soaks
(`memsoak.sh`, the 10-day criterion 6 runs), timing and throughput
benchmarks, and the tip-monitor control runs whose agreement ratio is
reported. Use the plain long slot for everything else over 15 minutes or
that needs a build: the kill cycles, `run_devnet_tests.sh`, `run_f_one.sh`
and the tip-monitor partition phases.

**Which slot.** Short: quick checks of at most 15 minutes on existing images,
such as a smoke on one profile, or `run_devnet_tests.sh -k ...` with a small
`MIN_BLOCKS` with `--require-image-commit` once a long run of the same commit
has built `devnet-tests`.
Long: everything else, including the ledger-oracle devnet runs
(`infra/ledger-oracle/scripts/*_devnet.sh`, 20 minutes). Exclusive: the quiet
runs above.

**The preflight hook.** `VIBE_DEVNET_PREFLIGHT` (unset by default) names a
command that `host-run.sh` runs on the host with `bash -c`, from the run
directory, once the lock is held and before the run starts
(`VIBE_DEVNET_SLOT` tells it the slot). It holds no lock descriptor, and in
the short slot it runs under the slot's limit. A non-zero exit (or, in the
short slot, no answer within the limit) refuses the run: its output is
printed, the teardown runs and the lock is released. When it passes, the
console says only `preflight ok`, never its output: results files are
excerpts of the console, and a host check may print host details. Do not
copy a refused run's preflight message into `results/`. `devnet-run`
refuses a `--ref` whose `host-run.sh` predates the hook while
`VIBE_DEVNET_PREFLIGHT` is set, rather than run without it; a branch still
on the m7.0.6 `devnet-run` does not pass the hook at all, so it gates every
run only once all branches carry m7.0.6b. The repo ships no preflight; any
real check is set only in the gitignored `devnet.local.env`.

Two devnets at once do not collide: the compose file publishes no host ports,
names no containers, sets no fixed subnet (each project gets its own default
network from Docker's address pool), and every volume, socket and container
name is under the compose project. Log files are named after the project and
kept under the slot's lock directory.

`VIBE_DEVNET_HOST` is the host's SSH target, and `VIBE_DEVNET_DIR` is the lock
directory there (default `$HOME/.vibe-devnet`). They, `VIBE_DEVNET_PREFLIGHT`,
`VIBE_DEVNET_REQUIRE_IMAGE_COMMIT` and the short-slot settings are read from the environment or from
`infra/devnet/devnet.local.env`, and the real values are never committed.

The Docker-free tests of both slots (`tests/conformance/devnet_lock/`, in the
default suite) run `host-run.sh` against a temporary lock directory with a
stub `docker` (and `flock` and `timeout` where the machine has none). The
live check on the devnet host is in `results/m7.0.6b/`.

## The N1 tx-load battery step (M7.8.7c)

`scripts/load_step.sh` is a battery step (the battery runner's step
interface: `COMPOSE_FILE`, a per-step `DEVNET_LOG_DIR` with `summary.json` and
`marks.json`, exit 0 pass, 1 fail, 2 void). It is passive in the runner's sense,
because it starts, stops and restarts no compose service, so the
mini-protocol 4 capture step can run beside it. From a helper container of the
devnet-init image (no network, haskell-node-1's socket read-only), it runs
`chaindb_capture.py load` with genesis keys `utxo2` and `utxo3` (`LOAD_PAYERS`;
`utxo1` stays free for the s2 cases), all against haskell-node-1. Haskell then
offers the transactions to vibe on the link the capture records. After
`LOAD_SECONDS` (3600) the load stops, and haskell-node-1's mempool drains for
up to `DRAIN_SECONDS` (300). `load_step_judge.py` reads both logs over
[`LOAD_START`, `DRAIN_END`]:

- **void:** no transaction was accepted.
- **fail:** vibe-relay stopped, a vibe-to-Haskell connection was set up again, or the log has a vibe
  Traceback or DecoderFailure, or a Haskell `MuxError`, `ExceededTimeLimit`,
  `ProtocolLimitFailure`, `DecoderFailure` or `TxSubmissionProtocolError`.
- `MempoolFailClosedNoReply` lines are counted and reported, never failed: vibe fails closed there before C2.

## The live tests and the dump volume

`scripts/run_devnet_tests.sh` generates the environment, starts the two
Haskell nodes, waits for block `MIN_BLOCKS` (default 1010, for the chain-sync
gate test) and runs `tests/integration/devnet` in the `devnet-tests`
container. That container sees three things:

- `haskell-node-1:3001` over node-to-node (`VIBE_DEVNET_N2N`);
- the generated environment at `/env` (read-only): `configuration.yaml`, the
  genesis files and `devnet.json`;
- the dump volume at `/dump` (read-only): haskell-node-1's own query answers.

While it waits, the script records a sample every 10 s
(`scripts/sample_haskell_queries.sh`, fed to `docker compose exec -T
haskell-node-1 sh -s`, so it runs the node container's own cardano-cli
11.2.4). Each sample is `query tip`, the query, then `query tip` again, kept
only when both tips name the same block:

| Directory | Query | Read by |
|---|---|---|
| `/dump/protocol-state/<n>/` | `query protocol-state --output-cbor-bin` (`answer.cbor`) | `test_praos_state_live.py` (M7.3.3) |
| `/dump/era-history/<n>/` | `query era-history` (`answer.json`, a text envelope) | `test_hfc_history_live.py` (M7.3.4) |

Each directory also holds `tip-before.json` and `tip-after.json`. The tests
need no node socket. They skip, with a reason, when `/env` or `/dump` is
missing, so they are inert in CI; under `--require-oracles` (always on in
`run_devnet_tests.sh`) a skip is a failure.

The bring-up is the long part. `DEVNET_INIT_ARGS` replaces the script's
default of `--active-slots-coeff 0.2` (about 12 minutes to block 1010);
`--active-slots-coeff 0.5` gets there in about 5 minutes and still crosses
five epoch boundaries. `MIN_BLOCKS` lowers the wait for a run that selects
only some tests with `-k`. The M7.3 acceptance runs (R1):

```bash
# 3.3 PraosState, 3.4 era history, 3.7 header PV (11.6) and the M7.0.6 regression:
infra/devnet/devnet-run --ref m7.3-devnet-acceptance --profile conway \
    --purpose "M7.3 acceptance 3.3/3.4/3.7 + regression (conway)" --duration 20m \
    -- env DEVNET_INIT_ARGS='--active-slots-coeff 0.5' infra/devnet/scripts/run_devnet_tests.sh

# 3.7 header PV (12.0) on the experimental profile:
infra/devnet/devnet-run --ref m7.3-devnet-acceptance --profile conway-experimental \
    --purpose "M7.3.7 header PV (conway-experimental)" --duration 10m \
    -- env MIN_BLOCKS=20 infra/devnet/scripts/run_devnet_tests.sh -k protocol_version
```

`run_devnet_tests.sh` leaves out `test_leader_f_one_live.py` (M7.3.6), which
needs its own genesis. `scripts/run_f_one.sh` generates the environment with
`--active-slots-coeff 1 --slot-length 1`, so every pool leads every slot and
1 s slots leave the Python forger a whole second per slot. It starts both
Haskell nodes and vibe-node as pool 3 (profile `vibe`) and waits for block
`MIN_BLOCKS` (default 180, about 3 minutes). Then it runs the test against
haskell-node-1, which checks a block in every slot of the whole chain and
counts the headers pool 3 issued (`VIBE_DEVNET_VIBE_ISSUER_VK`, read from
`/env/pools-keys/pool3/cold.vkey`). Adoption is reported, not enforced: it
also depends on the live node's interim nonce and stake sources. Last, it
checks vibe-node's own log and state: still running, at least one `Elected
leader` and one `Forged block` line, no traceback, no `Failed to forge`. The
log is saved as `<project>.vibe-node.log` and the summary as
`<project>.vibe-summary.txt` in the run's log directory.

```bash
# 3.6 leader check with f = 1 (R2, phase 1):
infra/devnet/devnet-run --ref m7.3-devnet-acceptance --profile conway \
    --purpose "M7.3.6 f=1 leader check" --duration 20m \
    -- infra/devnet/scripts/run_f_one.sh
```

## The smoke check

`scripts/smoke.sh` (the default `devnet-run` command) brings up the two
Haskell nodes. It then checks the following, using only the Haskell nodes' own answers:

1. Both nodes report the same tip hash (`cardano-cli query tip`) at block 20
   or later.
2. Both pools have forged (`blocksCurrent` + `blocksBefore` from
   `query ledger-state`).
3. `slot - slotInEpoch = epoch × epochLength`, and the era is Conway.
4. The headers carry the profile's protocol version, read over node-to-node
   chain-sync by `scripts/probe_header_pv.py`.

For `testnet-default`, only checks 1 and 2 are enforced; 3 and 4 are reported.
The result is written to `$VIBE_DEVNET_DIR/logs/<project>.result.json`. The
smoke check runs no vibe-node, so its result is labelled
`"run": "haskell-control"`: its `ok` is about the devnet, never about vibe.

## The tip monitor (m7.0.7, m7.0.7b)

`vibe.tools.oracle.tipmon` measures acceptance criterion 7 ("agrees on tip
selection to within a generous 2160 slots for the entirety of that 10 days")
on the devnet. It judges tip selection only: block and transaction validity
are judged by the 0.9 and 0.11 differentials against the Haskell oracle. It runs as the `tipmon`
service (profile `monitor`) on the toolbox image (`vibe-devnet-init`: python3
plus the 11.2.4 binaries), with `packages/vibe-tools/src` mounted read-only.
It needs only the Python standard library and imports no vibe-node code: it
judges vibe, so it must not share vibe's code.

Since m7.0.7b (VNODE-643) it follows every node's chain over node-to-node
chain-sync, Haskell and vibe alike, instead of sampling tips:

```mermaid
flowchart LR
    subgraph tm["tipmon (python3, stdlib)"]
        f1["follower"] --- ev["window + strict<br/>judgements, every 1 s"]
        f2["follower"] --- ev
        fv["follower"] --- ev
        ev --> out["samples.jsonl<br/>summary.json"]
    end
    f1 -->|"N2N chain-sync + keep-alive<br/>(tipmon-haskell-node-1 network)"| h1["haskell-node-1"]
    f2 -->|"N2N chain-sync + keep-alive<br/>(tipmon-haskell-node-2 network)"| h2["haskell-node-2"]
    fv -->|"N2N chain-sync + keep-alive<br/>(tipmon-vibe-uv-standin network)"| v["vibe-uv-standin<br/>keyless relay"]
    h1 <-->|"default network"| h2
    v <-->|"default network"| h1
```

```mermaid
stateDiagram-v2
    [*] --> Propose: connect (TCP, initiator)
    Propose --> Intersect: MsgAcceptVersion (V14/V15, our magic)
    Propose --> Failed: MsgRefuse / wrong magic / timeout
    Intersect --> Idle: MsgIntersectFound (a point we offered)
    Intersect --> Intersect: MsgIntersectNotFound (start again from Origin)
    Idle --> CanAwait: MsgRequestNext
    CanAwait --> Idle: MsgRollForward (header extends the chain)
    CanAwait --> Idle: MsgRollBackward (point on the chain)
    CanAwait --> MustReply: MsgAwaitReply (at the tip if the announced tip is on the chain)
    MustReply --> Idle: MsgRollForward / MsgRollBackward
    CanAwait --> Failed: anything else, bad header, rollback off the chain, 10 s
    Failed --> [*]: classified failure, reconnect after 1 s
```

- **Following** (`vibe.tools.oracle.tipmon_follow`). One follower per node,
  `NAME=KIND:n2n:HOST:PORT`. Handshake `MsgProposeVersions` with
  `NodeToNodeV_14` and `V_15`, the versions cardano-node 11.2.4 accepts
  without `ExperimentalProtocolsEnabled` (`supportedNodeToNodeVersions`,
  ouroboros-consensus-cardano `Cardano/Node.hs:322-327`;
  `latestReleasedNodeVersion = NodeToNodeV_15`, `:349`; cardano-node
  `Run.hs:580-590`), version data `[magic, True, 0, False]`: initiator-only
  diffusion mode, no peer sharing, no query (`NodeToNode/Version.hs:170-190`,
  `node-to-node-version-data-v14.cddl`). Then chain-sync as a Haskell client
  runs it: `MsgFindIntersect [Origin]`, `MsgRequestNext`, `MsgRollForward`,
  `MsgRollBackward`, `MsgAwaitReply` (`ChainSync/Type.hs:34-180`,
  `Codec.hs:106-178`, `chain-sync.cddl`), with the points of
  `MsgFindIntersect` in an indefinite-length array as the Haskell client's
  `encodeList` writes them (`Codec.hs:204-207`), and the keep-alive client
  (`KeepAlive/Codec.hs:37-116`), which a Haskell responder needs within 97 s.
  Mux SDU framing per `network-mux` `Codec.hs:17-99`. The module docstring
  cites every wire format.
- **The followed chain.** Each `MsgRollForward` header is `[era, #6.24(header
  bytes)]`; its hash is Blake2b-256 of those bytes, computed by the monitor
  (cardano-ledger `Praos/BlockHeader.hs:150-172`, `TPraos/BlockHeader.hs:
  256-284`, `Hashes.hs:121`). It must extend the chain as `validateEnvelope`
  requires (`HeaderValidation.hs:367-395`: prev hash, block number + 1, a
  later slot), and a `MsgRollBackward` must land on the chain. The chain keeps
  2160 slots of headers below its head. The follower is at the node's tip
  when the tip in the node's last message is on the followed chain; a
  `MsgAwaitReply` counts only on that condition, since a Haskell server
  answers it only after every header up to the tip it announced
  (`ChainSync/Server.hs:126-142`), and one with the announced tip off the
  chain is `syncing`, or `lagging` after 5 s. The tip is not the head: with diffusion
  pipelining a Haskell node serves its tentative chain
  (`ChainDB.TentativeChain`, ouroboros-consensus-diffusion
  `NodeToNode.hs:869`) but announces its selected tip
  (`ChainSync/Server.hs:75`), so on the devnet every new header arrived with
  the previous block as the tip. After a disconnect the follower
  reconnects and offers its head, points back at 1, 2, 4, 8 ... and its
  oldest point; if the node has none of them it follows from Origin again.
- **Agreement: the window judgement (criterion 7, `--rule window`, the
  default, confirmed by Elder 2026-12-29).** Every second a round snapshots
  every follower's head and the headers it added. For each pair the monitor
  walks both heads' prev hashes down to where the two followed chains meet,
  their common ancestor. The pair is within the window when both heads are
  at most 2160 slots above it (inclusive): one head a few blocks behind the
  other, a slot battle (two blocks at one height), or a partition whose two
  sides stay within 2160 slots of the fork point all agree; a side that
  grows past 2160 slots above the fork point is `outside_window`. Genesis is
  a common ancestor of everything, so a node still at genesis is outside
  the window once the other head is more than 2160 slots up. A walk that
  meets a header no follower delivered fails closed (`unknown_ancestry`).
  Each node is judged from its first reachable round, the first in which it
  has a head or fails with anything but not being up yet (`unreachable`,
  `timeout`, `syncing`; a node that answers wrongly, `invalid_header`,
  `protocol` and the rest, is judged from that round): earlier rounds of its
  pairs are `not_started` and not judged, until `--startup-timeout` (120 s)
  after the first round, when a node not yet reachable starts counting as a
  failure; a node never reachable, or first reachable after the timeout,
  fails the run. After the first reachable round, unreachability counts as
  before. This is the criterion's own wording ("to within a generous 2160
  slots"). A 15-minute devnet soak showed why the strict judgement below
  cannot be it: its Haskell-only control failed 14 of 990 rounds under it,
  including 10 start-up rounds before the nodes were listening and 3
  slot-battle forks. No honest devnet passes that.
- **Agreement: the strict judgement (`--rule strict`, a diagnostic).** Every
  round, start-up included. Two heads agree when they are
  the same block, one is genesis, or the one in the lower slot is an
  ancestor of the other (walk the higher head's prev hashes down to the lower
  slot), and their slots are at most 2160 apart. Two heads in one slot, or a
  walk that passes the lower slot without meeting the lower head, are
  `diverged`; on one chain but more than 2160 slots apart is
  `slot_distance`. Every `diverged` pair carries its proof (`evidence`:
  `same_slot`, `fork`, or `unknown` when a header on the walk never reached
  the monitor), counted per pair and class as `diverged_evidence`. Rounds
  see heads, so a fork that resolves between two rounds (a slot battle
  settled in under a second) diverges no round; the summary's `forks` lists
  every block number at which the monitor received two headers, seen by a
  round or not. A node a few blocks behind is on its peer's chain, so a
  burst of blocks is never a divergence (the m7.0.7 rule's one false
  divergence in run B), and a fork (two blocks at one height, a partition)
  is a divergence for as long as neither head is on the other's chain.
  vibe is the node under test, so a vibe head must also be on a Haskell
  node's followed chain within 10 s (`--grace`) of the round; until then the
  round is `unconfirmed`. That keeps a vibe chain that extends the Haskell
  tip with blocks no Haskell node adopts (a block they rejected, or garbage)
  from counting as agreement under strict, and gives a block vibe forged time
  to reach them. Under the window judgement `unconfirmed` is a diagnostic
  count (`window.classes.vibe.unconfirmed`): such a vibe head is within the
  window, and whether its block was valid is the differentials' question.
  A vibe tip no Haskell node adopts is still a tip disagreement, allowed at
  most the window: an unconfirmed episode (consecutive rounds of a vibe
  node with an unconfirmed head, ended only by a confirmed one) longer than
  2160 slots of Haskell tip growth fails that node's pairs as
  `unconfirmed_too_long`; `window.unconfirmed_episodes` has each vibe
  node's count, `max_slots` and `max_seconds`.
  Both judgements are always computed: `summary.json` keeps every strict
  count at the top level (`classes`, `pairs`, `spans`, `diverged_evidence`,
  `forks`), adds the window counts under `window` and the verdict under each
  rule under `verdicts`, and `verdict_rule` says which one decided `verdict`.
- **Fail closed.** A node the monitor cannot follow is a failure, never
  agreement. The follower's kinds: `unreachable` (connect refused, DNS,
  connection closed), `timeout` (no handshake, intersection or
  `MsgRequestNext` answer in 10 s, or no keep-alive answer in 5 s: a paused
  node), `handshake`, `protocol` (not CBOR, a message the state does not
  allow, an SDU in the wrong direction or for a mini-protocol it does not
  run, a message over 65535 bytes, a keep-alive cookie mismatch),
  `invalid_header` (a header that does not extend the followed chain: its
  prev hash, block number or slot, or an era index below its parent's, the
  part of the hard-fork combinator's wrong-era check the monitor can make
  without a ledger view), `rollback` (to a point not on the followed chain, or
  below its 2160-slot window), `no_intersection`, `syncing` (not yet at the
  node's tip) and `lagging` (behind the tip the node announced for more than
  5 s). A failure lasts until the follower is at the node's tip again; the
  monitor itself never stops. `missing` (the monitor fell behind) is kept.
- **CBOR.** All of it is in `vibe.tools.oracle.tipmon_cbor` (`dumps`,
  `loads`, `load_prefix`): a strict standard-library subset (no trailing
  bytes, no floats, no duplicate keys, indefinite lengths only inside header
  bytes). Elder chose it (2026-12-24) over the cbor2 fork's wheel in the
  tipmon container or running the monitor outside the container; either of
  those would be a swap of that one module, and its tests are written
  against the interface and cross-checked with cbor2.
- **The sampled rule (m7.0.7), for replay only.** The m7.0.7 monitor sampled
  tips with `cli` (`cardano-cli query tip` on the node's socket) and `ping`
  (`cardano-cli ping --mode tip`) and judged them by per-node tip histories
  bounded to 2160 slots, a 10 s lookahead, fork evidence (two blocks at one
  height void a match) and vibe tips vouched for by a Haskell node. Those two
  modes were removed after the M7.0.7b acceptance pass (VNODE-643,
  `results/m7.0.7b/`): `n2n` is the only node method, and a `cli` or `ping`
  node spec is refused. The rule stays so that `tipmon replay` still judges
  the stored m7.0.7 samples (`results/m7.0.7/` and the fixtures in
  `tests/conformance/tipmon/recorded/`, `samples.jsonl` lines without
  `"format"`); a replay names each node as `NAME=KIND:n2n:HOST:PORT`, and only
  the kind is read. Sampled rounds carry no headers, so there is no common
  ancestor to find: a sampled replay has only the strict judgement
  (`verdict_rule: strict`, `window: null`) whatever `--rule` says.
- **The verdict needs vibe.** A run in which vibe produced nothing is not
  agreement, even though nothing disagreed. The summary's `verdict` has
  `run` (`vibe`, or `haskell-control`), `vibe_observed` (every monitored vibe
  node reported a tip past genesis in a judged round), `vibe_agreed`,
  `control_agreed`, `watchdog_ok`, `ok`, and `reasons` (one line per failed
  condition, empty when `ok`). For a normal run, `ok` needs a monitored vibe
  node, a Haskell node to compare it with, `vibe_observed` and every judged
  vibe round agreed under the verdict rule, besides the control and the
  watchdog (and, under the window rule, every node reachable within the
  start-up timeout). A run with no vibe
  node in `TIPMON_NODES`, or one whose vibe only ever reported genesis
  (genesis is on every chain), fails closed. A Haskell-only run is judged
  without vibe only when it says so: `--haskell-control` (for the service,
  `TIPMON_ARGS=--haskell-control`; for a replay, the same flag). Its verdict
  is labelled `run: haskell-control`, its `vibe_*` fields are `null`, and it
  is ok when the two Haskell nodes agreed and no watchdog tripped. In both
  kinds of run every Haskell node must also report a tip past genesis (two
  nodes still at genesis agree with each other). A control run refuses a
  vibe node. The exit status of `tipmon run` and `tipmon replay` follows
  `ok`.
- **Stall watchdog.** Per node, a port of cardano-testnet's
  `chainStallWatchdog` (`vendor/cardano-node/cardano-testnet/src/Testnet/ChainWatchdog.hs:93-169`),
  fed by each round's followed head. The horizon is `chainForecastHorizon`:
  `ceiling (3k / f)` slots times the slot length (`:63-70`). The trip
  threshold is `chainStallTimeoutFromHorizon`, `max 60 (2 x horizon)` seconds
  (`:75-76`). The clock restarts only when the block number changes; failures
  keep it running. The genesis is read from `/env/shelley-genesis.json`.
  `create-env` sets k = 5
  (`cardano-testnet/src/Testnet/Components/Configuration.hs:138-142`). With
  f = 0.05 and 0.1 s slots the horizon is 300 slots, 30 s, so a trip needs
  60 s without a new block. `python -m vibe.tools.oracle.tipmon horizon
  --genesis ...` prints the numbers.
- **What the horizon means here.** A node that has seen no new block for
  longer than the horizon can never forge again: its leadership checks fail
  with `TraceNoLedgerView`. With k = 5, a node cut off with only its own third
  of the stake can go quiet for 30 s by chance and stop for good. That
  happened in the first partition shakedown, and the watchdog reported it.
  Freezing forging for longer than 30 s ends the devnet's chain, so `freeze`
  must be the last phase of a run.
- **Output.** The `tipmon` volume holds `samples.jsonl` (one line per round:
  each node's head or failure, and under the ancestry rule `"format": 2` and
  the round's new headers, so `tipmon replay` rebuilds the same chains) and
  `summary.json`, rewritten every minute. Per pair, per class (`vibe`,
  `control`) and per hour it gives rounds, agreed, ratio, max slot distance
  and failures by kind; it lists the divergence spans and the watchdog
  trips. Summary `format` 2 adds `rule` and each node's `head_moves`
  (rounds whose head advanced one block, several at once, or switched
  forks); `format` 3 adds `verdict_rule`, `verdicts` and `window` (its
  `startup`, and per class and pair the counts plus `not_started`,
  `unconfirmed` and `max_depth`, the deepest common ancestor in slots).
  `tipmon replay --samples ... --since T --until T [--rule window|strict]`
  recomputes it for any time range, with the rule of the samples. `tipmon follow --record DIR`
  follows nodes for a while and writes each one's SDU transcript (both
  directions, no addresses); the recorded-bytes tests replay such transcripts
  (`tests/conformance/tipmon/recorded/`, `scripts/tipmon-capture.sh`).

The monitor reaches each node it follows over a network of its own
(`tipmon-<service>` in `docker-compose.yml`), besides the default network
the nodes share. `scripts/tipmon-check.sh` runs the monitor through phases on
one devnet: `control`, `partition` (haskell-node-2 leaves the default
network for a while, an approximation of the m7.0.12 netem partition; the
monitor keeps following it on its own network and sees both sides' forks),
`stop-vibe` and `freeze` (both Haskell nodes paused until the watchdog must
trip). It ends with `acceptance.json`, the m7.0.7b checks of each phase that
ran:

- `control`: no false divergence. Every control round that did not agree is
  `diverged` with a proof of two chains (`same_slot` or `fork`, a real fork
  such as a slot battle; the recorded capture had one in 120 s), none is
  unproven or another failure, and no fork span lasts over
  `SHORT_FORK_SECONDS` (30). `strict` says whether every control round
  agreed. The head moves show the block bursts.
- `short-fork/<phase>` (control, partition): the forks the monitor received
  and whether a round reported one as proven divergence; "not observed" when
  no fork happened, since a slot battle cannot be forced.
- `partition`: diverged control rounds while haskell-node-2 was cut off, and
  whether it healed.
- `stop-vibe`: vibe agreed in some round before the stop, and from 10 s after
  it no vibe round agreed and its failures are `unreachable` or `timeout`.
- `freeze`: the watchdog tripped.

The M7.0.7b acceptance pass ran on 2026-12-28 at `main` 738b5770
(`results/m7.0.7b/`): a short-slot smoke with the vibe image a long-slot build
of that commit tagged (control and vibe 360/360 under both judgements,
stop-vibe ok), then the 2.5 h pass. Its 2 h control had no divergence at all
(7,199/7,199 rounds for the control and for vibe, under both judgements,
while each followed head advanced several blocks at once in about 300 rounds),
so it is inside the 30 s proven-fork bar; the
partition was proven divergence (322 rounds, 3 of them `same_slot`); stopping
vibe failed every round as `unreachable`; the freeze tripped the watchdog.
`short-fork/control` read `NOT ok`: its 24 slot battles each settled within
one round, so no round saw them, and each is listed in `forks`. Elder ruled
on 2026-12-28 that this meets the card's "a short fork ... reported as
divergence" (the gap, that no deeper-fork scenario was run, is in
`docs/specs/gap-analysis.md`, "the tip monitor's short fork"), so
`short-fork/control: NOT ok` in a control run is expected.
`tests/conformance/tipmon/test_tipmon_acceptance.py` replays the
frozen rounds to the committed summaries and runs the control check on
mutants of them (a seen fork passes under 30 s and fails over it, an unproven
one fails). The control's `ok` judges the Haskell pair only; vibe's
criterion-7 score is the `vibe` class beside it. A first
attempt was stopped after the devnet's chain halted 13 minutes into the
control (no block for the 300-slot horizon, then `TraceNoLedgerView` in both
Haskell nodes' logs): with k = 5 a 2 h control can end that way, and the
summary's watchdog trips show it. With vibe not forging, the two Haskell pools hold two thirds of the stake, which puts the odds of a 300-slot gap at about 8% over a 2 h control (about 3.5e-5 after each block, 0.966^300 at f = 0.05); a halted run is stopped and run again (the abort is held in the milestones table). `tipmon-check.sh` rebuilds `vibe-uv-standin` and
`devnet-init` at every invocation in the long slot, so a long run uses a
rebuild of its commit, not the image ID a smoke used (`meta.json` names
each).

```bash
infra/devnet/devnet-run --purpose "tipmon control, stop vibe, freeze" --duration 2h20m \
    -- infra/devnet/scripts/tipmon-check.sh control stop-vibe freeze
infra/devnet/devnet-run --purpose "tipmon partition" --duration 20m \
    -- env PARTITION_SECONDS=25 infra/devnet/scripts/tipmon-check.sh partition
```

To do both in one hold of the lock, each on a fresh devnet, give the first
invocation `TIPMON_SUFFIX`. It then runs on the compose project
`<project>-<suffix>` and takes that project down, volumes included, when it
ends, so the second starts from a new genesis:

```bash
infra/devnet/devnet-run --purpose "tipmon partition, then control, stop vibe, freeze" \
    --duration 2h40m -- sh -c 'TIPMON_SUFFIX=p PARTITION_SECONDS=25 \
        infra/devnet/scripts/tipmon-check.sh partition; \
        infra/devnet/scripts/tipmon-check.sh control stop-vibe freeze'
```

A partition longer than about k = 5 blocks on each side cannot heal, because
neither node may roll back more than k blocks. It then stays a divergence
for the rest of the run.

Each phase's summary (`phase-<name>.summary.json`), the whole run's summary,
the phase timestamps (`events.json`) and `acceptance.json` are written to
`$VIBE_DEVNET_DIR/logs/<project>.tipmon/`. During the run the script copies
`samples.jsonl` and `summary.json` there every minute and appends each phase
boundary to `events.tsv` as it happens. A run that is cut short (if the
connection to the devnet host drops, `devnet-run`'s teardown ends it) keeps
its data up to the last copy, and `tipmon replay` can still score the phases
it completed. `scripts/memsoak.sh` runs the monitor for the whole soak and
puts its result in the soak report (`tip_agreement`). The recorded results
of the sampled rule are in `results/m7.0.7/`; the follower's recorded node
exchanges are in `tests/conformance/tipmon/recorded/transcripts/`.

## Scenarios (`scenario.sh`, m7.0.12)

`vibe.tools.oracle.scenarios` runs named, seeded, reproducible scenarios on
the devnet. A scenario is a timeline of disruptions drawn from a seed. Each
scenario runs twice, each time on a fresh devnet: first with a keyless
Haskell 11.2.4 node in pool 3's place (the **control**), then with vibe-node's
keyless relay. Judges that share no code with vibe give each run its verdict.
A vibe result counts only next to a control of the same scenario and seed
that passed and whose disruptions had their effect (`vibe_counts`). That
shows the scenario is fair, as the power-loss lane's control does. The
runner's exit status (and so `scenario.sh --all`'s) follows the same rule
(`report_passes`): 0 only when every run passed, the control also exercised
its disruptions, and a vibe run has such a control beside it. A vibe run
alone (`--subject vibe`), or beside a control that did nothing, exits 1.

The Haskell counterpart is ouroboros-consensus's ThreadNet harness
(`ouroboros-consensus-diffusion/src/unstable-diffusion-testlib/Test/ThreadNet/`),
which runs several nodes over a simulated network under a plan:

| ThreadNet | Here |
|---|---|
| `NodeJoinPlan` (`Util/NodeJoinPlan.hs:35`): the slot each node joins | `relay-late-join` |
| `NodeRestarts` (`Util/NodeRestarts.hs:20-34`): which node restarts when | `relay-restart` |
| `Partition` (`ouroboros-consensus-cardano/src/unstable-cardano-testlib/Test/ThreadNet/Infra/TwoEras.hs:83-90`), as message delays (`mkMessageDelay`, `:465-477`) | `producer-partition`, `relay-isolate`, `relay-bridge`, as `docker network disconnect` of one link |
| `genPartition` (`TwoEras.hs:160-215`): one side forges fewer than k blocks | the partition heals once each side forged a block, within 15-25 s, and records the chance both sides forged more than k (`partition_risk`) |
| `prop_general` (`Test/ThreadNet/General.hs:426-520`): no block rejections, no invalid blocks, common prefix of the final chains (`prop_all_common_prefix`, `Test/ThreadNet/Util.hs:64-90`) | the judges below |

```mermaid
flowchart LR
    h1["haskell-node-1<br/>pool 1"] <-->|"default<br/>(link h1-h2)"| h2["haskell-node-2<br/>pool 2"]
    h1 <-->|"side-1<br/>(link h1-subject)"| s["subject: vibe-relay or haskell-subject<br/>pool 3's place, keyless"]
    h2 <-->|"side-2<br/>(link h2-subject)"| s
    tm["tipmon + probe"] -.->|"tipmon-* networks, never cut"| h1 & h2 & s
```

The override `scenarios/docker-compose.scenarios.yml` gives each link its own
Docker network. The subject is on `side-1` and `side-2` only, with the alias
`vibe-node` (the name the producers' topologies give pool 3), so both
producers dial it and it dials both of them. A cut is `docker network
disconnect` of one endpoint from one network. Docker's embedded DNS answers a
name only on a network both containers share, so a cut link stays cut until
the heal (`docker network connect` with the service's aliases). The control
subject `haskell-subject` is cardano-node 11.2.4 with `vibe-relay`'s flags,
node3's topology and no key flag. A forge guard refuses to start either
subject if its argv names a key, and an image pin check fails the run before
the timeline if either producer, or the control subject, runs an image that
is not a pinned Haskell 11.2.4 build (`unpinned_haskell`, against
`vibe.tools.oracle.toolbox.PINNED_IMAGES`; the pins are in
`infra/haskell-oracle/README.md`).

| Scenario | Timeline (seeded) | Evidence that it did something (`effects`) |
|---|---|---|
| `relay-steady` | the subject relays for `--duration` s (300; the C1 battery runs 21600) | |
| `relay-late-join` | the subject starts 60-180 s after the timeline | |
| `relay-restart` | three restarts, each SIGTERM (`docker stop -t 30`) or SIGKILL, 2-15 s down, 60-90 s apart | |
| `relay-isolate` | both subject links cut for 20-40 s, then healed | the subject fell behind (`subject_lag_blocks` at least 1) |
| `relay-bridge` | the producers' direct link cut for 120-180 s: every block between them crosses the subject | the chain grew by at least 2 blocks across the bridge |
| `producer-partition` | haskell-node-2 cut off from everyone, healed once each side has forged a block of its own (from 5 s, at most 15-25 s) | the producers were on two forks at the heal (`depth` per side) |

The judges (all must pass for `ok`):

- **tips**: the tip monitor's window rule (criterion 7) over each judged
  window. A judged window is the run minus each planned outage (the subject
  stopped, or not yet started), from the outage's start to the moment every
  node met again after it. Each window is a `tipmon replay` of the run's
  samples, `--haskell-control` for the control. The stall watchdog
  (`chainStallWatchdog`, ChainWatchdog.hs:93-169) is on, except from an
  isolation's cut to the moment every node met again: an isolated node sees
  no block by design (the seed-7 control's relay took 24.7 s to reconnect
  after a 31 s cut, past the 60 s stall timeout), so those rounds are judged
  by the window rule alone.
- **settle**: after each disruption (the start, each restart, each heal)
  every followed node reaches one head within 120 s.
- **converged**: at the end, `scripts/probe_tip.py` (a different N2N client
  from the monitor's) sees one tip on all three nodes within 120 s.
- **bridge**: while the subject bridges them, the producers' chains are
  never apart (strict ancestry, the two producers alone) for more than 30 s,
  the m7.0.7b short-fork bar.
- **logs**: the Haskell nodes' own traces (JSON on stdout) contain no
  `ChainSync.Client.Exception` (a `ChainSyncClientException` raised against
  the peer: `HeaderError`, `InvalidIntersection`, `InvalidBlock`, ...;
  ouroboros-consensus `MiniProtocol/ChainSync/Client.hs:906-909`,
  `:2158-2163`, `:2274`) and no
  `ChainDB.AddBlockEvent.AddBlockValidation.InvalidBlock`
  (`Tracing/ChainDB.hs:891`, `:1536`, severity Error `:1541`). Both pass the
  default trace configuration's filters (`ChainSync.Client` at Warning,
  `AddBlockValidation` unfiltered, cardano-node
  `Tracing/DefaultTraceConfig.hs:27-32`). Every other trace of severity
  Warning or above is counted per namespace, so the two runs compare. In the
  control the subject's traces are judged too. A node with no trace record
  fails closed.
- **subject_running**: the subject did not stop on its own.

Reported, not judged: each node's head moves (advances, multi-block advances,
fork switches), the forks the monitor saw, and for vibe its keyless start
line and Python tracebacks.

```bash
# One scenario's Haskell control, in the short slot (no image is built)
infra/devnet/devnet-run --slot short --purpose "m7.0.12 relay-bridge control" --duration 15m \
    -- infra/devnet/scripts/scenario.sh relay-bridge --seed 7 --subject haskell
# Control then vibe, the same seed (builds this commit's vibe image: long slot)
infra/devnet/devnet-run --purpose "m7.0.12 relay-bridge" --duration 40m \
    -- infra/devnet/scripts/scenario.sh relay-bridge --seed 7
# Every scenario, control then vibe each
infra/devnet/devnet-run --purpose "m7.0.12 scenarios" --duration 2h30m \
    -- infra/devnet/scripts/scenario.sh --all --seed 7
# The C1 battery's 6 h relay run
infra/devnet/devnet-run --purpose "C1 relay 6 h" --duration 13h \
    -- infra/devnet/scripts/scenario.sh relay-steady --seed 1 --duration 21600
# No docker: the scenarios, a plan, the commands a run would issue
PYTHONPATH=packages/vibe-tools/src python3 -m vibe.tools.oracle.scenarios list
PYTHONPATH=packages/vibe-tools/src python3 -m vibe.tools.oracle.scenarios plan relay-restart --seed 7
PYTHONPATH=packages/vibe-tools/src python3 -m vibe.tools.oracle.scenarios run relay-restart --seed 7 --dry-run
```

Each run writes `report.json`, and per subject `samples.jsonl`,
`summary.json`, `shelley-genesis.json` and `compose.log`, to
`$VIBE_DEVNET_DIR/logs/<project>.scenario-<name>-<seed>/` (or under
`short/`). The console's `SCENARIO-REPORT {...}` line is the compact report,
which is what `results/m7.0.12/` records. `python3 -m
vibe.tools.oracle.scenarios judge --report report.json --samples
haskell/samples.jsonl --genesis haskell/shelley-genesis.json --subject
haskell` judges a recorded run again; the judges that need the live devnet
(the final probe, the subject's state, the traces) keep their recorded
verdicts. The tests are `tests/conformance/scenarios/` (Docker-free), with
one recorded control run (`recorded/relay-isolate-7-haskell/`).

The seed-7 results (every control passing, vibe failing every scenario on
its chain-sync server) are in `results/m7.0.12/README.md`.

Not covered here yet (held off): vibe
forging as pool 3 with the Haskell nodes adopting its blocks, cardano-cli
against vibe's socket, the governance hard fork to PV 11, netem partitions,
a block over 64 KiB and the max-size Conway block, and tx-submission in both
directions.

## Kill cycles (`killcycle.sh`)

The M7.2.6 acceptance (Plane VNODE-470): with the two Haskell 11.2.4 nodes
producing blocks, a keyless vibe-node relay (`vibe-relay`) is killed with
`SIGKILL` 100 times while it syncs. After each kill every block vibe adopted
must be in `volatile/` or `immutable/`, and after each restart vibe must get
back to the tip both Haskell nodes report, with no intervention.

**Invariant: every adopted block survives a process kill.** The ChainDB writes
each block to the VolatileDB before chain selection can adopt it (as Haskell's
`chainSelSync`, ChainSel.hs:450-457), so data written before chain selection
stays in the page cache when the process dies. This is *not* the power-loss
invariant: a process kill keeps the page cache, a power cut does not. The
power cut is `MODE=power-loss` (m7.0.14), below.

```bash
infra/devnet/devnet-run --purpose "m7.2.6 kill cycles" --duration 4h \
    -- infra/devnet/scripts/killcycle.sh
# The same kill schedule again, or a shorter run:
infra/devnet/devnet-run --purpose "kill cycles" --duration 1h \
    -- env SEED=1234 CYCLES=20 infra/devnet/scripts/killcycle.sh
# The parameters, the schedule and the commands, without docker:
DRY_RUN=1 SEED=1234 infra/devnet/scripts/killcycle.sh
```

```mermaid
sequenceDiagram
    participant K as killcycle.sh (devnet host)
    participant H as haskell-node-1, -2
    participant V as vibe-relay
    participant C as killcheck (vibe image)
    K->>H: up; wait for block WARMUP_BLOCKS (probe_tip.py)
    K->>V: create, not started (VIBE_TRACE_ADD_BLOCK=1)
    K->>V: keyless? no key flag in its argv (else abort, never started)
    K->>V: docker start; keyless startup line, no forge thread (else abort)
    loop CYCLES times
        K->>K: sleep the seeded time (MIN_S..MAX_S)
        K->>V: still running? (else the cycle fails)
        K->>V: docker kill --signal=KILL (exit code must be 137)
        K->>K: append the run's TraceAddBlockEvent lines to adoptions.log
        K->>C: docker run --network none, /data volume read-only
        C->>C: copy, open with the node's storage code, look up every adopted block
        K->>V: docker start; poll tips until vibe passes max(trace tip, restored tip)
    end
    K->>H: final tips; wait until vibe's tip equals both (vibe still running)
```

How it works:

- **Keyless only.** vibe-node must never forge on the devnet, so `SERVICE`
  may only be `vibe-relay` or `vibe-uv-standin`; anything else (the keyed
  `vibe-node`, a Haskell node) exits 2 before any docker call, `DRY_RUN=1`
  included (and `DRY_RUN` itself must be `0` or `1`). The harness creates the
  container without starting it (`up --no-start`) and aborts, before vibe ever
  runs, if its argv (`Path`, `Args`, `Config.Entrypoint`, `Config.Cmd`) names
  `--shelley-*` or `--bulk-credentials-file` or cannot be read; vibe takes keys
  from its command line only, and every restart reuses that argv. After the
  start and before the first kill it aborts if vibe's startup line
  (`node/run.py` `_start_node_threads`) is
  `Node started: receive, serve, forge and chainsel threads`; it waits up to
  `STARTUP_TIMEOUT_S` for the keyless form of that line, as a whole message
  (text or JSON log format), and aborts without it.
  The compose commands name `--profile vibe-relay` (and `standin` for
  `vibe-uv-standin`) rather than relying on compose enabling the profile of a
  service named on the command line. Only `vibe-relay` completes a run today:
  `vibe-uv-standin` sets no `VIBE_TRACE_ADD_BLOCK=1` (and no `--port 3001`),
  so a run with it stops at the environment check, right after the guard.
- **Adopted blocks.** With `VIBE_TRACE_ADD_BLOCK=1` the ChainDB logs one
  `TraceAddBlockEvent.AddedToCurrentChain` or `TraceAddBlockEvent.SwitchedToAFork`
  line per change of the selected chain (Haskell's `TraceAddBlockEvent`,
  ChainSel.hs:967-976): the new tip, the blocks added and their predecessor.
  After each kill the lines that run wrote (all of them, since the process is
  dead) are appended to `adoptions.log`. The adopted blocks come from vibe's
  own trace, never from its database. The service must set
  `VIBE_TRACE_ADD_BLOCK=1` (the harness checks its environment before the
  first kill), an empty trace fails the check, a run that synced blocks but
  traced none fails its cycle, and a run where nothing was traced at all fails
  the report: a blind check never passes.
- **The check.** `vibe.tools.devnet.killcheck --mode process-kill` runs in the
  stopped container's image with no network and the `/data` volume mounted
  read-only. It copies the database to a temporary directory and opens the
  copy with the node's own code as the node's restart after a kill does
  (the ImmutableDB with `ValidateAllChunks` and the node's chunk size, the
  VolatileDB with `ValidateAll` and the node's arguments, both with the
  integrity check and the Byron settings of `/env/byron-genesis.json`, the
  ChainDB and its initial chain selection). Every adopted block
  must be in the VolatileDB or the ImmutableDB. The only absence allowed is a
  block the trace shows *leaving* the selected chain (a later event follows an
  older block, so it was cut off) whose slot is below the ImmutableDB tip,
  because those VolatileDB files are garbage-collected, as in Haskell. When a
  run's first event follows a block the trace never carried (a kill after that
  block was stored and before its line), the checker joins the runs through
  that block's predecessor hash in the copy's VolatileDB, or in its
  ImmutableDB when the restart already copied the block there and collected
  its VolatileDB file (`parent_links` in the output counts both); if it
  cannot join them, the earlier run's blocks stay required. The copy must also open
  without error through `open_chain_db_internal` (`openChainDB` with no
  background threads), and the report gives how its LedgerDB initialised
  (`ledger_init`: the snapshot it replayed from or genesis, the snapshots it
  skipped as invalid, the blocks it replayed). There is no nonce cache to
  load since the M7.6.9d cutover: the nonces are in the LedgerDB's ledger
  states. vibe's ImmutableDB is in Haskell's layout, so `db-analyser` could
  read the same copy, but the checker runs in the vibe image, which has no
  Haskell binaries.
  `CHECK` replaces the checker (see the script
  header). It is trusted operator code: it runs after the forge guard with
  full docker access, no guard covers it, and it must touch no container but
  its own.
- **Tips.** `scripts/probe_tip.py` asks each node for its tip over N2N
  (handshake, then chain-sync `FindIntersect [Origin]`, whose reply carries the
  server's tip). It asks the Haskell nodes and vibe the same question. When
  vibe does not answer, its tip is taken from its trace.
- **Crashes.** vibe must still be running when the signal is sent, and exit
  with the signal's code (137 for `KILL`). A node that died on its own fails
  the cycle: the harness restarting it would be the intervention the
  acceptance rules out.
- **Resync.** This is the time from `docker start` until vibe's tip has a
  higher block number than the bar, or equals a Haskell node's tip, bounded by
  `RESTART_TIMEOUT_S`. The bar is the higher of the trace's tip before the
  kill and the tip the checker restored from the stopped database (one block
  past the trace when the kill landed between storing a block and tracing it),
  so a restored block alone never counts as synced. Per cycle one Haskell tip
  is enough; the final comparison needs both.
- **Final.** After the last cycle the harness waits up to `FINAL_TIMEOUT_S`
  for vibe's tip to be the same block as both Haskell nodes' tips; vibe must
  still be running.
- **Aborts.** If the harness stops early (an error, a signal, a failed
  guard), its EXIT trap still writes `report.json`, marked with the exit code
  (and the guard's reason) and not `ok`. The
  checker container is named `<project>-killcheck-<cycle>` so the `devnet-run`
  sweep removes it. The harness removes the relay container itself on exit,
  after saving the end of its log to `vibe.log` (and its adoption lines to
  `adoptions.log`); the `devnet-run` teardown's `compose down` names the
  `vibe-relay` profile too, so it also takes down anything of the relay's that
  is left, its `relay` volume included.

Settings (environment): `SERVICE` (`vibe-relay`, or `vibe-uv-standin`), `CYCLES` (100), `MIN_S` and
`MAX_S` (10, 60: the sync time before each kill, uniform), `SEED` (random by
default; always printed and recorded, and the same seed gives the same
schedule), `SIGNAL` (`KILL`), `MODE` (`process-kill`), `CHECK`,
`RESTART_TIMEOUT_S` (600), `FINAL_TIMEOUT_S` (600), `WARMUP_BLOCKS` (20),
`STARTUP_TIMEOUT_S` (300), `POLL_S` (2), `DRY_RUN`, and
`KILLCYCLE_COMPOSE_FILE` (unset: `docker-compose.yml` alone; `:`-separated
compose files to use instead, which the battery step `killcycle_step.sh`
sets to the battery's own; the chaos override in it is used in power-loss
mode only).

Results go to `$VIBE_DEVNET_DIR/logs/<project>.killcycle/`:

| File | What it holds |
|---|---|
| `cycles.jsonl` | one line per cycle: `cycle`, `sleep_s`, `kill_at` (UTC), `running_at_kill`, `exit_code` and `exit_ok`, `run_events` (adoption lines of the run the kill ended), `tip_before_kill`, `check` (verdict and details), `resync_bar`, `restart_to_resync_s` (`null`: no resync in time), the tip after the resync, load averages |
| `report.json` | `ok`, counts (cycles run, checks passed, failed and errored, resync timeouts, deaths before the kill, untraced runs, traced events), failures, seed, parameters, restart-to-resync statistics, the final tip comparison; written, marked aborted, even when the harness stops early |
| `adoptions.log` | the adoption trace of every run of vibe |
| `checks/cycle-NNN.json` | the checker's full output for each cycle (and its stderr in `.err`) |
| `final.json` | the final tip comparison |
| `vibe.log` | the last 3000 lines of vibe's log, with IPv4 addresses masked |

Nothing written names the host; load averages are the only host figures. With
the defaults a cycle takes about 35 s of sync, plus the check and the restart
(about 30 to 60 s together), so 100 cycles take about 1.5 to 2.5 hours, plus
the image builds and the warm-up. Ask `devnet-run` for `--duration 4h`.

## Power-loss cycles (`killcycle.sh MODE=power-loss`, m7.0.14)

Acceptance criterion 8 is recovery from a power loss at any time, with no
intervention (Plane VNODE-482, finding EVID-10). With `MODE=power-loss`
the same harness cuts the power to a keyless relay whose database is on
LazyFS (`chaos/`, and `chaos/README.md` for what LazyFS keeps and drops): the
override `chaos/docker-compose.chaos.yml` puts `vibe-relay`, and the Haskell
control `haskell-relay` (cardano-node 11.2.4, keyless, the same flags and
node3's topology), on the chaos images, with the database at `/lazy/db` and
the volume at `/data`.

**Invariant: after a power cut at any moment the node opens its database
and re-converges on the Haskell tip with no intervention. Blocks may be
lost.** Neither Haskell nor vibe-node fsyncs block or snapshot data
(`LedgerDB/Snapshots.hs:548`), so a cut can take the last blocks. Haskell's
recovery is the clean-shutdown marker (`Ouroboros.Consensus.Node.Recovery`,
Recovery.hs:28-113). The marker is removed once the ChainDB is open, so a
cut leaves it missing, and the next start traces `TraceLastShutdownUnclean`
(Recovery.hs:82) and validates everything. The Haskell control must pass
every cycle under the same seeded schedule before any vibe result counts.
That is the evidence that the harness cuts fairly.

```bash
# The Haskell control, then vibe, with the same seed:
infra/devnet/devnet-run --purpose "m7.0.14 control" --duration 3h \
    -- env MODE=power-loss SERVICE=haskell-relay SEED=1414 CYCLES=50 infra/devnet/scripts/killcycle.sh
infra/devnet/devnet-run --purpose "m7.0.14 vibe" --duration 6h \
    -- env MODE=power-loss SERVICE=vibe-relay SEED=1414 CYCLES=50 infra/devnet/scripts/killcycle.sh
# The schedule and the commands, without docker:
DRY_RUN=1 MODE=power-loss SERVICE=haskell-relay SEED=1414 CYCLES=5 infra/devnet/scripts/killcycle.sh
# Both, the control first, as one pytest test (the wrapper; VIBE_POWER_LOSS=1 opts in):
VIBE_POWER_LOSS=1 .venv/bin/python -m pytest -p no:sugar -s --require-oracles \
    tests/integration/devnet/test_power_loss.py
```

The wrapper (`tests/integration/devnet/test_power_loss.py`) runs the two
`devnet-run` commands above from the operator's machine. It does not run
vibe after a failed control, and it fails on a non-zero exit, an abort, or a
console without the harness's seed and power-loss start lines. Its
settings (`VIBE_POWER_LOSS_SERVICES`, `_CYCLES`, `_SEED`, `_REF`,
`_DURATION`, `_KILLCYCLE_ENV`) are in its docstring. Without a configured
devnet host, or without `VIBE_POWER_LOSS=1`, it skips (a `devnet` test).
`run_devnet_tests.sh` leaves it out.

```mermaid
sequenceDiagram
    participant K as killcycle.sh MODE=power-loss
    participant R as relay (LazyFS at /lazy over /data)
    participant L as LazyFS (in R)
    participant C as checker (census; vibe: killcheck)
    loop CYCLES times
        K->>K: sleep the seeded time; draw the file class (seeded, weighted)
        K->>R: probe the tip before the cut; still running?
        alt immutable-chunk, volatile-block, ledger-snapshot
            K->>L: lazyfs-ctl crash write PATTERN
            L->>L: before the next matching write: un-fsynced report, SIGKILL itself
            K->>K: wait for "Killing LazyFS pid" (<= ARM_TIMEOUT_S, else by the clock)
        else timed
            K->>L: lazyfs-ctl report
        end
        K->>R: docker kill -s KILL (LazyFS's un-fsynced pages die with it)
        K->>C: read the volume: no clean marker; vibe: open a copy with the node's code
        K->>R: docker start (a fresh LazyFS over the volume)
        K->>R: LastShutdownUnclean traced? tip past the pre-cut tip or at a Haskell tip?
    end
    K->>R: final: the same tip as both Haskell nodes, still running
```

How it works, where it differs from the kill cycles:

- **Who may be cut.** `SERVICE` is `vibe-relay` or `haskell-relay`; anything
  else exits 2 before any docker call (and `haskell-relay` is refused in
  process-kill mode). Both relays are keyless. The argv guard runs on both,
  and the vibe startup-line guard and the `VIBE_TRACE_ADD_BLOCK=1` check run
  on vibe. Only `SIGNAL=KILL` is accepted.
- **The schedule.** `vibe.tools.oracle.chaos schedule` gives each cycle a sync
  time (`MIN_S`..`MAX_S`) and a file class drawn by `WEIGHTS` (default
  `immutable-chunk=3,volatile-block=3,ledger-snapshot=2,timed=2`), both from
  `random.Random(SEED)`. The control and vibe runs share the seed.
- **The cut.** A targeted class arms a LazyFS crash before the next write to
  that class (the patterns are in `chaos/README.md`, one per class for both
  layouts). LazyFS logs its un-fsynced data report and kills itself, so
  nothing written later lands. If the write does not come within
  `ARM_TIMEOUT_S` (60 s), the cut is made by the clock (`timed-fallback`). A
  timed cut asks for the report first. Then `docker kill -s KILL` ends the
  container. A node that stops before its cut is due, or during the arm
  window before the fault fires, fails the cycle (`died`). A node that stops
  after LazyFS fired lost its file system, so it was cut.
- **The check.** The checker reads the stopped container's volume read-only.
  For both nodes, `chaos census` lists files and bytes per class and empty
  files, and fails if the clean-shutdown marker survived the cut. For
  Haskell, the census runs in `vibe-devnet-init` with the tools tree mounted.
  For vibe it runs inside `killcheck --mode power-loss`, which also opens a
  copy with the node's storage code (an exception fails) and counts adopted
  blocks the copy no longer holds as `lost_adopted`, which does not fail.
- **Lost blocks, for both nodes** (VNODE-806). Each cycle records
  `restored_behind_cut_by`: how many blocks the chain the node reopened with
  is behind its tip at the cut. The tip at the cut is `tip_at_kill`, the one
  the node's adoption trace ends on when it is killed, so blocks adopted
  while an armed fault waits to fire (up to `ARM_TIMEOUT_S`) count. The probe
  taken before arming (`tip_before_cut`) stands in only for a run that traced
  no adoption; `behind_from` says which was used. vibe's reopened tip is the
  killcheck's `restored_tip`. Haskell's is its own
  `ChainDB.OpenEvent.OpenedDB` line, traced once `initialChainSelection` has
  run (ChainDB/Impl.hs:192, 311; `checks/cycle-NNN.opened.log`), numbered from
  its `AddedToCurrentChain`/`SwitchedToAFork` lines, which `adoptions.log` now
  keeps for Haskell too. A node catching up adds blocks in batches and names
  only each batch's last block as `newtip`, so a tip its own lines do not
  number is looked up in the two Haskell producers' lines (`chain.log`), which
  add blocks one at a time while in step. The report sums it as
  `counts.restored_behind_cut_blocks` (cycles without a number:
  `restored_behind_cut_unknown`) and gives its spread in
  `restored_behind_cut_by`. `lost_adopted_blocks` stays vibe's only (null
  for the Haskell control, which no killcheck opens): summed per cycle, it
  counts a block lost once and never fetched again in every later cycle, so
  `lost_adopted_unique` counts each lost hash once.
- **The restart.** It must trace `LastShutdownUnclean` (Haskell:
  `ChainDB.LastShutdownUnclean`; vibe: `TraceLastShutdownUnclean` in
  `node/recovery.py`), then resync past the higher of the pre-cut tip (the
  probe's, else vibe's trace) and the checker's restored tip, or onto a
  Haskell tip, within `RESTART_TIMEOUT_S`.
- **LazyFS write-back.** `LAZYFS_WRITEBACK_S` (30) is the checkpoint period
  in the relay. `0` means nothing is written back, so a cut loses everything
  since the container started.
- **Ledger snapshots.** With the default snapshot policy a `ledger-snapshot`
  cut never fires: a snapshot is written 5 minutes to 6 hours after it is
  due, longer than a cycle's arm window, so the class is always cut by the
  clock (`timed-fallback`), and both Haskell nodes trace
  `ImplausibleSnapshotPolicy`. Generate the env with
  `DEVNET_INIT_ARGS='--ledgerdb-snapshots 100,0'` (`init_env.py`: a snapshot
  every 100 slots, written at once, no rate limit; the C2 battery sets it in
  `init_args`) so the class can fire.

Results go to `$VIBE_DEVNET_DIR/logs/<project>.powerloss-<service>/`, with the
same files as the kill cycles (`<service>.log` for the node's log) plus
`checks/cycle-NNN.lazyfs.log` (LazyFS's lines of the run the cut ended). Each
`cycles.jsonl` line has `cut_class`, `cut` (`fault`, `timed`,
`timed-fallback` or `died`), `running_at_cut`, `tip_before_cut`, `lazyfs`
(armed, fired, un-fsynced bytes and files per class, checkpoints), `check`,
`unclean_traced` and `restart_to_resync_s`. `report.json` adds cuts by kind
and class, the un-fsynced bytes dropped, and lost adopted blocks. Recorded
runs are in `results/m7.0.14/`.

## The PV 10 to 11 hard fork (`hardfork_pv11.sh`, M7.0.12)

*Status: passed on the devnet host (2026-12-27): ratified into epoch 3,
enacted into epoch 4, protocol version 11.0 on both nodes; the run is in
`tests/conformance/vectors/ledger/hardfork-pv11`
(`python -m vibe.tools.oracle.hardfork_pv11_vectors --adopt DIR
--toolbox-image-id ID`, then `--replay`), and vibe's replay of it is checked
against db-analyser's snapshots in
`tests/conformance/differential/block/test_preview_replay.py`.* The Haskell-side evidence
for a hard fork that the ledger itself enacts (M7.4.23 HARDFORK, M7.4.17
RATIFY; Plane VNODE-689). On the `conway` profile the two Haskell 11.2.4 nodes
go through the whole Conway governance path from protocol version 10.0 to
11.0, with no vibe-node (the result is labelled `"run": "haskell-control"`).
`epoch_boundary_chain.py` cannot do this: `db-synthesizer` submits no
transactions.

The generated environment already has three DReps with the three stake
delegators' stake delegated to them, and the three pools (their cold keys in
`pools-keys/`). The thresholds are cardano-testnet's (1/2 for DReps and SPOs on
a hard fork, `committeeMinSize` 0, `govActionLifetime` 1 epoch). Its genesis
committee has no members and threshold 0, which passes any hard fork with no
vote (`Ratify.hs:132`). So the script first elects a three-member committee of
its own, so that the hard fork is ratified on real committee votes:

```mermaid
sequenceDiagram
    participant S as hardfork_pv11.sh
    participant N as haskell-node-1 (cardano-cli 11.7)
    Note over S,N: epoch a
    S->>N: UpdateCommittee proposal (3 new cold keys, threshold 0.6)
    S->>N: Yes votes: 3 DReps, 3 SPOs
    Note over S,N: epoch a+1 (proposal still pending)
    S->>N: 3 hot-key authorisation certificates
    Note over S,N: epoch a+2: committee enacted, all three Active and MemberAuthorized
    S->>N: HardForkInitiation to 11.0
    S->>N: Yes votes: 3 DReps, 3 SPOs, 3 committee members
    Note over S,N: epoch a+3 (ratify boundary)
    S->>N: query gov-state: the HF in nextRatifyState.enactedGovActions, PV still 10
    Note over S,N: epoch a+4 (enact boundary)
    S->>N: query protocol-parameters and gov-state on BOTH nodes: PV 11.0
    S->>S: stop the nodes; db-analyser --store-ledger (hardfork_pv11_store.py)
```

The hot keys are authorised in epoch a+1, not a: every epoch boundary keeps
only the committee state of the members it leaves in place
(`updateCommitteeState`, Rules/Epoch.hs:350, :426-430, after enactment), so an
authorisation made in epoch a is dropped at a's own boundary and the committee's
votes are then refused (`VotersDoNotExist`). The proposals' anchor
(`anchor.txt`) is served inside the run by a `python3 -m http.server` container
on the compose network, as cardano-testnet's governance tests serve theirs
(`serveFilesWhile`): cardano-cli 11.7's `transaction build` downloads every
proposal's anchor and checks its hash. The thresholds it relies on, with their
Haskell source, are in the script's header comment. Before any transaction the script saves the `--help` text of
every `cardano-cli` subcommand it uses (`cli-help/`) and stops if one lacks a
flag it passes; `cli-commands.txt` lists every command line it ran. All votes
of an action go in during the action's own epoch, so the boundaries are known
in advance; if a step spills into the next epoch the script fails and says to
raise the epoch length.

The epoch length is the one knob (`DEVNET_INIT_ARGS`, default
`--epoch-length 2000`: 200 s epochs at 0.1 s slots), so a run takes about five
epochs, under 20 minutes plus the image build; `--duration 2h` leaves room.

After the enacting boundary and `EXTRA_BLOCKS` (default 20) more blocks, both
nodes stop and `scripts/hardfork_pv11_store.py` runs in the `devnet-init`
image with no network. For each boundary it stores the ledger
(`db-analyser --store-ledger`) at three blocks: `early` (at or before 4k/f
slots into the epoch before the boundary, no reward update yet, the
epoch-boundary vectors' convention), `before` (the epoch's last block) and
`after` (the first block past the boundary), and once more at `start`, the last
block before the committee epoch, so one replay from `start` crosses every
governance transaction and all three boundaries. Everything lands in
`$DEVNET_LOG_DIR/<project>.hf-pv11/`:

| File | What it is |
|---|---|
| `result.json` | `ok`, the governance facts and the stored snapshots |
| `facts.json` | the epochs, action IDs, vote transactions and committee key hashes |
| `thresholds.json`, `gov-state.*.json`, `protocol-parameters.*.json`, `committee-state.*.json`, `drep-stake-distribution.*.json` | the nodes' own answers at each step |
| `cli-help/`, `cli-commands.txt` | the CLI's help for every subcommand used, and every command line |
| `env/`, `snapshot/<slot>_db-analyser`, `chain-db/`, `chain.json` | the genesis and configuration files (no keys), the stored ledgers, the ImmutableDB to replay them, and the cases in the layout `vibe.tools.oracle.epoch_boundary_vectors` adopts |
| `haskell-nodes.log` | both nodes' logs |

No key leaves the run: the environment's keys stay in its `env` volume and the
committee keys the script generates stay in `haskell-node-1`'s data volume
(`/data/hf`); the exit trap takes the project down with `down -v`.

## ChainDB capture (M7.0.11c)

`scripts/chaindb_capture.sh` records chains and forks as two live Haskell
nodes see them, for the ChainDB and block differentials. No vibe-node takes
part. Run it in the long slot:

```bash
infra/devnet/devnet-run --slot long --profile conway \
    --purpose 'M7.0.11c ChainDB capture' --duration 45m \
    -- infra/devnet/scripts/chaindb_capture.sh
```

Both nodes start on a fresh environment. A helper container from the
devnet-init image, with no network, reaches each node through its socket on
the node's data volume (read-only), and starts a transaction load against
each node (`chaindb_capture.py load`: `cardano-cli conway transaction build`,
`sign` and `submit`, node 1 paying from `utxo1`, node 2 from `utxo2`). Then
come `ROUNDS` (default 3) partitions: `haskell-node-2` leaves the compose
network for `PARTITION_SECONDS` (15), each node's selected chain is read
from Origin over node-to-client chain-sync (`snap`), and after the reconnect
the chains are read every second until both nodes select the same tip. At the
end the load stops, both nodes stop once they agree `FINAL_BLOCKS` (8) blocks
later, their ChainDBs are copied out, and `chaindb_capture.py store` stores
the ledger with db-analyser along node 1's ImmutableDB. The run takes about
4 minutes after the image build. The directory
(`$DEVNET_LOG_DIR/<project>.chaindb-capture/`, without the node log) is
printed as a base64 tar between `=== CAPTURE-TAR-BEGIN` and
`=== CAPTURE-TAR-END`; `python -m vibe.tools.oracle.chaindb_vectors
--capture DIR` adopts it. `facts.json` names the node image ID, `cardano-node
--version` and the devnet-init build, with whether the pinned base's layers
are a prefix of its own; `facts.json` itself is not frozen: the adopt copies
these into `capture.meta.json` and `chain.meta.json`. No key leaves the run.

## SDU pcap (`sdu_pcap.sh`, M7.7.2 part 1)

`scripts/sdu_pcap.sh` checks vibe-node's egress SDU framing to a Haskell
11.2.4 node (NET-2, part 1; the message over 65,535 bytes is part 2). It is a
passive battery step that runs in the same group as the N2N soak
(`n2n_both_ways.sh`). Its tcpdump sidecar is the one in `chainsync_pcap.sh`
(`vibe-devnet-tcpdump:local`, `--rm`, `NET_RAW` and `NET_ADMIN` only, in
`haskell-node-1`'s network namespace), but this step does not stop
`haskell-node-2`. It calls only `docker ps`, `inspect`, `image inspect`, a
`build` of the sidecar image if it is missing, and `run`/`stop` of its own
sidecar `<project>-sdupcap`.

| Switch | Default | What it does |
|---|---|---|
| (none) | | capture, then judge |
| `--capture-only` | | capture only; `pass` once `sdu.pcap` is written |
| `--judge` | | judge the `sdu.pcap` already in `DEVNET_LOG_DIR` again (no docker) |
| `--build-image` | | build the sidecar image if it is missing. Run this in a setup step, so the capture starts before `vibe-relay` dials |
| `CAPTURE_S` | 4800 | the longest capture: the soak's `DURATION` of 4500 plus its setup |
| `UNTIL_STEP` | | stop as soon as the battery step with this name has written its `summary.json` (`$BATTERY_DIR/NN-<name>/`) |
| `VIBE_SERVICE`, `HS_SERVICE`, `SKIP_SERVICE` | `vibe-relay`, `haskell-node-1`, `haskell-node-2` | the checked sender, the receiver whose namespace is captured, and the peer whose traffic is left out |
| `PEER_PORT` | 3001 | the receiver's N2N port |
| `REQUIRE_FULL_SDU` | 1 | with 0, a capture with no 12,288-byte SDU passes, and the count is still reported |
| `FROM_STEP` | | with `--judge`: judge the `sdu.pcap` of that earlier battery step's folder (`$BATTERY_DIR/NN-<name>/`) and write only this step's verdict; void if there is none |
| `JOIN_MID_STREAM` | 0 | with 1, also judge connections that were open before the capture started, each from the first offset at which 8 SDUs in a row have N2N headers. A connection longer than one SDU with no such start makes the step void |

In N1, M7.7.2 part 1 is judged on the tx-load capture, which has real
transaction traffic: the `JUDGE=mp4` step beside the load takes the capture,
and a later step runs `sdu_pcap.sh --judge` with `FROM_STEP=<that step>` and
`JOIN_MID_STREAM=1`, because vibe's connections have been up since the soak.
The judge is still void, not pass, when no SDU of 12,288 bytes appears.

The capture keeps `tcp port 3001 and not host <haskell-node-2>`. The judge is
`tests/conformance/network_oracle/pcap_sdus.py --src-host <vibe-relay>
--dst-host <haskell-node-1> --dst-port 3001 --summary`. It splits the
segments per TCP connection, and a SYN starts a new connection, so redials and
both dial directions are counted separately. It walks only the connections
whose SYN is in the capture, each up to its first missing segment, with
`decodeSDUHeader`'s rules (network-mux `Codec.hs`:70-99). The verdict:

- **fail**: any zero-length SDU, or any SDU over 12,288 bytes (`Bearer.hs`:86);
- **void**: no connection opened inside the capture, no SDU, the capture
  could not be read, or, with `REQUIRE_FULL_SDU=1`, no SDU of exactly 12,288
  bytes. Only a message over the SDU size produces one; the soak carries no
  transaction load, so its blocks may all be smaller;
- **pass**: otherwise.

Exit codes: 0 pass, 1 fail, 2 void. A run that ends before a verdict (a
failed image build or `docker run`, a judge crash, a signal) stops the sidecar
and writes a void summary, `setup error: exit N before a verdict`, with exit 2,
so the runner never sees a missing summary. Each run first removes the
folder's old `summary.json`, so a `--judge` re-run never leaves an earlier
verdict standing.

The step folder gets these files:

- `sdu.pcap`: the raw capture. It holds container addresses, so it never leaves the devnet host. tcpdump writes it as root.
- `sdu_hosts.env`: the two addresses.
- `sdus.json`: the per-connection report.
- `summary.json`: carries no addresses.
- `marks.json`: `CAPTURE_START` and `CAPTURE_END`.

`tests/conformance/network_oracle/test_pcap_sdus_filter.py` tests the
filter on synthetic pcaps, and tests the step against a fake `docker`.

### Mini-protocol 4 pcap (`JUDGE=mp4`, M7.7.6, NET-18)

NET-18: the preview host logged tx-submission decode failures on 44- and
84-byte messages from Haskell peers. Those are the sizes of a `MsgReplyTxIds`
with one or two Conway `GenTxId`s and a transaction size of 256 to 65,535
bytes. `sdu_pcap.sh` with `JUDGE=mp4` checks that on the wire. It runs as a
passive step beside N1's tx-load step, with `UNTIL_STEP` set to the load
step's name. The load submits to `haskell-node-1`, and its tx-submission
outbound offers the transactions to `vibe-relay`'s inbound. The capture is
the one above. The judge is
`tests/conformance/network_oracle/pcap_mp4.py --vibe-host <vibe-relay>
--haskell-host <haskell-node-1> --port 3001 --summary`, and it differs from
the SDU judge in four ways:

- It reads both directions of every connection between the two hosts that
  has one end on port 3001.
- It also reads the connections that were already open when the capture
  started, since they have been up since the soak. Such a stream starts at
  the first offset, within one SDU's length, from which every SDU header to
  the end has an N2N mini-protocol number (`NodeToNode.hs`:542-560) and a
  length of 1 to 12,288 bytes. A channel joined mid-stream starts at its first
  SDU from which a whole message decodes.
- It joins the mini-protocol 4 payloads per sender and mux direction (the
  header's mode bit) and splits them into CBOR items.
- It decodes each item with vibe's port of consensus's `cTxSubmission2Codec`
  (`cardano_codec_tx_submission2`).

The verdict:

- **fail**: a mini-protocol 4 item is not well-formed CBOR or does not
  decode, or a 44- or 84-byte message from `haskell-node-1` is not a
  `MsgReplyTxIds` with one or two Conway `GenTxId`s (NET-18's hypothesis
  is refuted);
- **void**: no mini-protocol 4 message between the two hosts, no
  `MsgReplyTxIds` with a txid from `haskell-node-1` (the load never reached
  vibe), no 44-byte message from `haskell-node-1`, an unreadable capture,
  or no `TESTS_IMAGE`;
- **pass**: otherwise. The reason counts each NET-18 shape seen.

| Switch | Default | What it does |
|---|---|---|
| `JUDGE` | `sdu` | `mp4` selects this judge |
| `TESTS_IMAGE` | `vibe-devnet-tests:${VIBE_DEVNET_IMAGE_TAG:-local}` | the image the judge runs in (`--network none`, as the calling user), because it needs vibe's codec. In this mode `--judge` also calls docker |

The step folder gets `sdu.pcap`, `sdu_hosts.env`, `summary.json` and
`marks.json` as above, and `mp4.json` in place of `sdus.json`. `mp4.json`
holds the per-channel message kinds, the NET-18 shapes, and the first 20
failures with their hex (no addresses). The judge walks each stream only up to
its first missing segment. `tests/conformance/network_oracle/test_pcap_mp4.py`
tests the judge on synthetic pcaps and the mode against a fake `docker`.

## The C1 N2C cases (`n2c_c1_cases.py`, M7.8.1e)

The C1 handshake gate of M7.8.1 (N2C-15) inside a running devnet. cardano-cli
11.7.0.0 runs seven of the eight M7.8.1c handshake cases (`CASES` in
`infra/ledger-oracle/scripts/n2c_cli_capture.py`: ping in query and handshake
mode, text and JSON, the wrong magics, `query tip`) against vibe-relay's N2C
socket. `submit-wrong-magic` is left out: it needs a transaction file in the cli
container, and `query-tip-wrong-magic` checks the same refusal. The expected
outcome is the frozen Haskell half, `tests/conformance/vectors/network/n2c_cli_haskell.json`,
not a live node: the wrong-magic cases against `haskell-node-1` would put
handshake refusals in the Haskell log that a concurrent soak counts. On vibe
they log `N2C handshake refused` (`inbound_server.py`), which no soak needle
matches. In N1 it runs beside the soak as a read-only step with
`START_ANCHOR=<soak step>:SOAK_START START_AFTER_S=600`, so the cases start at
SOAK_START + 10 min. It must not list `vibe-relay` in `needs_services`: the soak
starts vibe-relay after the group starts, and the driver waits for it itself.
(While the runner cannot group the soak with passive steps, see
`n2n_both_ways.sh`, the step runs after the soak has started vibe-relay, and
the delay switches can be left out.)

- **Delayed start:** `START_ANCHOR=<step>:<MARK>` reads the anchor from
  `$BATTERY_DIR/NN-<step>/marks.json`, polling until the mark appears; without it
  the anchor is the driver's own start. `START_AFTER_S` waits that many seconds
  past the anchor. With either switch set, the driver then polls every
  `READY_POLL_S` (10 s) until `haskell-node-1` and `vibe-relay` run and a
  right-magic `cardano-cli ping --mode query` on the relay's socket exits 0. It is
  void if that has not happened `READY_TIMEOUT_S` (900 s) after the start time, or
  if the mark is still missing `READY_TIMEOUT_S` after the driver started. With
  neither switch set (a hand run), a service not running is void at once, as
  before.

- **Pass, per case:** vibe's exit code, stdout and stderr equal the Haskell
  half's after scrubbing only round-trip times, GHC unit ids and the socket path
  (the scrub of `test_n2c_cli_handshake_vectors.py`), and vibe-relay's log over the
  case has the matching line (`N2C handshake refused`, `N2C handshake version query
  answered` or `N2C handshake accepted`). `query-tip` is handshake-only: on the legacy
  path LocalStateQuery fails closed (M7.6.9), so only a `HandshakeError` or a missing
  accept line fails it. If vibe does answer, the tip must match `haskell-node-1`'s
  live `query tip` (right magic, so an accepted handshake) in keys and era, within
  `TIP_SLACK_SLOTS` (2160) slots.
- **Void (exit 2):** `haskell-node-1` or `vibe-relay` not running, the devnet's magic
  not 42 (the frozen half's), a docker error, or `haskell-node-1`'s `query tip`
  failing. Any failed case is a fail (exit 1).
- **Read-only:** `docker compose ps`, `exec`, `logs` and `config`, and the cli in
  one throwaway container started detached (`sleep infinity`) and removed when the
  driver ends, a void included: `run -d --rm --no-deps` of the `vibe-cli` service when
  the compose set has it (the one `n2n_both_ways.sh`'s override defines, the relay
  volume at `/vibe`), else `docker run -d --rm --network none` of
  `vibe-devnet-init:11.2.4` with the relay volume (its name from `docker compose
  config`) mounted read-only. Every case runs in it by `docker exec`. It never runs
  `up` and never starts, stops or restarts a service.
- **Why `exec`, not a one-shot `compose run`:** `docker compose run` writes a newline
  of its own to stderr when the command exits non-zero, so through it every refused
  handshake's stderr had one more trailing newline than the frozen half (N1 step 06,
  2026-12-29: the three wrong-magic cases failed on that newline alone). Measured on
  the devnet host with a stub N2C server that answers 11.2.4's frozen `MsgRefuse`
  bytes and then closes, at once or after 1 s: the same cli image gives the frozen
  half's stderr byte for byte through `docker run -i` and `docker exec`, and the extra
  newline through `docker compose run --rm -T`. vibe's refusal bytes for these cases
  equal the frozen ones (`run_n2c_handshake_server` on the same proposals), and the
  stub's close timing made no difference.
- **Inputs:** `DEVNET_LOG_DIR` (required), `COMPOSE_FILE` (default
  `infra/devnet/docker-compose.yml`), `COMPOSE_PROJECT_NAME` (default `PROJECT`), and
  the switches `HASKELL_SERVICE` (`haskell-node-1`), `VIBE_SERVICE` (`vibe-relay`),
  `VIBE_PROFILE` (`vibe-relay`), `CLI_SERVICE` (`vibe-cli`), `CLI_IMAGE`,
  `CLI_SOCKET` (`/vibe/node.socket`), `CASE_TIMEOUT` (60 s, coreutils `timeout`
  around each cli), `TIP_SLACK_SLOTS` (2160), `LOG_SETTLE_S` (1 s before reading
  the relay's log), and the delayed-start switches `START_ANCHOR`, `START_AFTER_S`,
  `READY_POLL_S` and `READY_TIMEOUT_S` (with `BATTERY_DIR` for the anchor).
- **Outputs, in `DEVNET_LOG_DIR`:** `cases.json` (per case: argv, vibe's exit code,
  stdout and stderr, the expected log line, the relay's N2C log lines, the Haskell
  tip for `query-tip`, the verdict and why) and `summary.json` (`verdict`, `reason`,
  `magic`, and `cases`, label to verdict).

Checked without a devnet by `tests/conformance/network_oracle/test_n2c_c1_cases.py`
(a fake `docker` on `PATH`).

## The N2C bad-prefix differential (M7.8.2b, M7.8.10 protocol 6)

`scripts/n2c_bad_prefix.sh` checks that a malformed N2C message head closes
the connection at once, as Haskell's incremental `cborg` decoder does, and
that a lone `[]` leaves it open (the decoder waits for the key; N2C has no
time limit). `infra/ledger-oracle/scripts/n2c_bad_prefix.py` sends each of
16 cases on a fresh V23 connection (the `n2c_submit.py` framing) and waits
`WAIT_S` seconds for a reply, the close or nothing: the protocol-6 heads
`82 05`, `83 00`, `81 00`, `82 03` and the pre-M7 flat frame, then a wrong
key (`82 05`), a byte-string head (`58 20`) and `80` in LocalTxSubmission,
LocalTxMonitor and LocalStateQuery `StIdle` and LocalTxMonitor `StAcquired`
(after `MsgAcquire`). After each case a fresh handshake checks that the node
still serves. LocalStateQuery `StAcquired` waits for the M7.6.9 cutover.

Two halves:

```bash
# The Haskell half, the freeze (short slot; network-less: a forged chain and
# a peerless 11.2.4 node in one devnet-init container):
infra/devnet/devnet-run --purpose 'M7.8.2b bad-prefix, Haskell half' --duration 20m \
    -- env HALF=haskell infra/devnet/scripts/n2c_bad_prefix.sh
# The same against a running Haskell node's socket (a 2-node network):
#   HALF=haskell SERVICE=haskell-node-1 infra/devnet/scripts/n2c_bad_prefix.sh
# The vibe half (N1 step 6, or by hand with vibe-relay up):
#   infra/devnet/scripts/n2c_bad_prefix.sh            # HALF=vibe SERVICE=vibe-relay
```

In service mode a helper container of the devnet-init image, with no
network, takes the service's volumes read-only (`--volumes-from`: its
`/data/node.socket` and `/env/devnet.json` for the magic). Nothing is built
and nothing is started: `IMAGE` (default `vibe-devnet-init:11.2.4`) must be
on the host, and plain `docker compose` reads `COMPOSE_FILE` and
`COMPOSE_PROJECT_NAME` as a battery exports them. By hand they default to
`infra/devnet/docker-compose.yml` and `PROJECT`: devnet-run exports neither
file nor directory, and the repository root's `docker-compose.yml` has no
`vibe-relay`.

N1 step 6 (the vibe half in a battery) has three preconditions:

- **The frozen Haskell half.** `tests/conformance/vectors/network/n2c_bad_prefix.jsonl`
  is not committed yet, and without it the vibe half is void ("no frozen
  Haskell half"). Either freeze it into the shipped ref first (the Haskell
  half above, then copy its `n2c_bad_prefix.jsonl`), or run a
  `HALF=haskell SERVICE=haskell-node-1` step earlier in the battery and give
  this step `FROZEN_STEP=<that step's name>`. A manifest cannot name a path
  inside the battery's folder, so `FROZEN` itself cannot point there.
- **Kind `state-changing`.** A vibe crash is this module's finding, a fail.
  Declared `passive` or `read-only`, the runner's start-time check turns that
  fail into a void ("container restarted during a passive step").
- **Step 7 (peer sharing) must not list `vibe-relay` in `needs_services`.**
  A vibe-relay that is down after this step is recorded as broken by it, and
  a later step that needs vibe-relay is then voided without running. Step 7
  recreates vibe-relay itself.

| Switch | Default | Meaning |
|---|---|---|
| `HALF` | `vibe` | `haskell` (freeze) or `vibe` (compare) |
| `SERVICE` | `vibe-relay` for `vibe`; empty (network-less observer) for `haskell` | the running service whose socket is driven |
| `FROZEN` | `tests/conformance/vectors/network/n2c_bad_prefix.jsonl` | the Haskell half's rows the vibe half is compared with |
| `FROZEN_STEP` | empty | an earlier battery step's name: `FROZEN` becomes `$BATTERY_DIR/NN-<step>/n2c_bad_prefix.jsonl` (vibe half only) |
| `COMPOSE_FILE`, `COMPOSE_PROJECT_NAME` | `infra/devnet/docker-compose.yml`, `PROJECT` | when not exported (a battery exports both) |
| `WAIT_S` | `3` | seconds to wait for a close before a case is `open` |
| `SOCKET` | `/data/node.socket` | the socket inside the service's data volume |
| `IMAGE`, `PYTHON` | `vibe-devnet-init:11.2.4`, `python3` | the helper image; the host's python3 (3.11 or later) for the summary |

Outputs in `$DEVNET_LOG_DIR`: `n2c_bad_prefix.jsonl` (per case: bytes sent,
the documented outcome, `outcome` = `closed`, `open`, `reply`,
`connect_failed` or `setup_failed`, the time to it, `alive_after`),
`summary.json`, and in service mode `<service>.log` (from `STEP_START`) and
`<service>.state-before`/`.state-after` (running, start time, exit code).
To freeze the Haskell half, copy its `n2c_bad_prefix.jsonl` to
`tests/conformance/vectors/network/`.

Verdicts (exit 0 pass, 1 fail, 2 void):

- Haskell half: *pass* when every case ended `closed`, `open` or `reply` and
  the node served after each; the summary lists any case that differs from
  the Codec.hs outcome (`differs_from_documented`). Otherwise *void*.
- Vibe half: *pass* when every case's outcome (and any reply's bytes) equals
  the frozen Haskell row; *fail* on any difference, naming the cases, or when
  vibe stops serving a fresh handshake after a case (`crashed_after`), or when
  the container exits or restarts during the step (`crashed`). A vibe crash is
  this module's finding, never a driver error. *Void* when the image or the
  frozen half is missing, the frozen half has another case list, the service
  is not running, or it gives no handshake before the first case.

## Peer sharing (`peer_sharing_capture.sh`, M7.7.5)

The devnet check of NET-16 and LIVE-5: a Haskell 11.2.4 node with
`PeerSharing: true`, warm to vibe-node for more than 300 s, learns from vibe
the addresses vibe shares, with the right octets. It is the last step of the N1
battery (state-changing: it recreates vibe-relay) and also runs on its own in
the long slot (the command above).

It runs in two phases (M7.7.5f, after N1's first run, 2026-12-29, where vibe
had been given its roots with `"advertise": false` and rightly shared nothing):

- **Control** (`CONTROL=1`, the default; files in `control/`): vibe's local
  roots with `"advertise": false`. Haskell shares only `DoAdvertisePeer` peers,
  so vibe's own answers, read from the relay's `PeerShareResults` traces
  (`peer_sharing_devnet.py check-control`), must name neither Haskell node. An
  answer is a pass, no answer yet is void (retried as below), a Haskell node or
  the never-connected root in an answer is a fail. A control that does not pass
  is the step's verdict.
- **Main** (files in `ps/`, the marks keep their names): the same with
  `"advertise": true`, and the relay must learn both Haskell nodes from vibe, as
  in the diagram.

Both phases add one more local root, advertised, that vibe never connects to:
haskell-node-1's address at `NEVER_PORT` (default 3999, which refuses). Haskell
shares a peer only after a successful connection, so that root must never be in
vibe's answers or in what the relay shares (a fail in either phase). Each phase
recreates vibe-relay and haskell-psrelay and warms `WARM_S`, so the step takes
about twice as long.

```mermaid
sequenceDiagram
    participant D as peer_sharing_capture.sh
    participant V as vibe-relay
    participant R as haskell-psrelay
    participant H as haskell-node-1/2
    D->>D: docker inspect: H's addresses on <project>_default
    D->>D: peer_sharing_devnet.py prepare: PeerSharing true, node3's roots as IP literals
    D->>V: up -d --force-recreate --no-deps (override; alias vibe-node kept)
    V->>H: dial the IP-literal roots
    D->>R: up -d --no-deps (one local root: vibe-relay's IP, no ledger peers)
    R->>V: connect; warm for WARM_S (> 300 s activation delay)
    R->>V: MsgShareRequest
    V-->>R: MsgSharePeers [H1, H2] (little-endian IPv4 words)
    R->>H: connect to the learned peers
    D->>R: n2n_peer_sharing_capture.py (keep-alive, MsgShareRequest 10, raw rows)
    R-->>D: MsgSharePeers: the peers it connected to
    D->>D: peer_sharing_devnet.py check: the octet check, summary.json
```

Both nodes run a copy of the environment's configuration with
`PeerSharing: true` (cardano-testnet writes `false`, and the handshake agrees
`PeerSharingEnabled` only if both sides offer it) and the genesis files named
by `/env` paths, and with the governor's traces (`Net.PeerSelection.Selection`)
at `Debug`: the environment silences `Net.PeerSelection`, and
`PeerShareResults` is a `Debug` trace. The copies are mounted with the
topologies from `$DEVNET_LOG_DIR/ps` by
`peer-sharing/docker-compose.peer-sharing.yml`. That override is appended to
`COMPOSE_FILE` (the battery's pinned set, or by hand the base file), so
vibe-relay keeps its image, volume, environment, keyless flags and the
`vibe-node` alias. `haskell-psrelay` is keyless (no flag names a key), uses no
ledger peers and no bootstrap peers, and its one local root is vibe-relay,
not advertised. The Haskell nodes run with `PeerSharing: false` and do not
dial it, so vibe is its only source of new peers.

A Haskell node shares a peer only after connecting to it with no failure
(`getPeerSharingResponsePeers`, ouroboros-network
`PeerSelection/State/KnownPeers.hs:580-592`). So when the relay shares
haskell-node-1 or haskell-node-2, it got their right octets from vibe; a
byte-reversed address (`5.113.0.203` for `203.0.113.5`) cannot be dialled and is
never shared. The check decodes the relay's `MsgSharePeers` itself, reading
each IPv4 word as Haskell writes it on a little-endian host
(`encodeRemoteAddress`, `PeerSharing/Codec.hs:29-42`), and the verdict is:

| Verdict | When |
|---|---|
| pass | the relay shares at least one of the addresses vibe was given (`learned`), and nothing else is wrong |
| fail | vibe-relay stopped, logged a traceback or did not start keyless; the relay shares a byte-reversed address, or one of its peer-sharing trace lines names one; it shares an address vibe was not given; or it shares none of vibe's and its log shows why vibe is to blame: a `PeerShareResults` answer from vibe that names neither Haskell node, or a failed request to vibe (`Left`) |
| void | a setup error: the environment unreadable, a node without an address, a recreate or start failing, the relay stopped, the capture refused or closed before `MsgSharePeers`; or the relay shares none of vibe's addresses without blaming vibe: no `PeerShareResults` answer from vibe in its log (it has not asked yet, or only `PeerSharingNotRegisteredYet`), or vibe's answer names a Haskell node the relay has not connected to yet |

`summary.json` carries the relay's `PeerShareResults` entries for vibe
(`psrelay_results_from_vibe`) and its count of peer-sharing trace lines.

A failed attempt is retried (`TRIES`, `RETRY_S`). The `--raw-request-hex`
rows (`81000a`; `8002,82000a`) are recorded for the decoder-framing test and
reported in `summary.json` (`raw_requests`), not judged here. vibe has no
peer-sharing client (no governor), so only the direction vibe to Haskell is
checked.

| Variable | Default | Meaning |
|---|---|---|
| `WARM_S` | 420 | seconds between the relay's start and the first capture (`policyPeerShareActivationDelay` is 300 s, `Diffusion/Policies.hs:169`) |
| `TRIES`, `RETRY_S` | 3, 60 | capture attempts and the pause between them |
| `SKIP_SETUP` | unset | `1`: by hand, skip the build, `devnet-init` and the Haskell nodes' start (already up). Under the battery (`BATTERY_DIR` set) the setup is always skipped |

Outputs in `$DEVNET_LOG_DIR`:

| File | What it is |
|---|---|
| `summary.json` | `verdict`, `reason`, `shared`, `learned`, `reversed`, `unknown`, `expected`, `raw_requests`, `vibe` (running, keyless, tracebacks), `attempt` |
| `marks.json` | `VIBE_RECREATE`, `PSRELAY_START`, `CAPTURE_START` |
| `n2n_peer_sharing.jsonl` | the last attempt's capture: frozen into `tests/conformance/vectors/network/n2n_peer_sharing.jsonl`, it un-skips `tests/conformance/test_n2n_peer_sharing_devnet_vectors.py` |
| `n2n_peer_sharing.<k>.jsonl` | each attempt's capture |
| `vibe-relay.log`, `haskell-psrelay.log` | the two nodes' logs since the recreate |
| `ps/`, `env-configuration.yaml`, `env-node3-topology.json` | the generated configuration and topologies, and the environment's originals (no keys) |

Exit 0 pass, 1 fail, 2 void. The services stay up; the devnet-run teardown
(`down -v --remove-orphans` and the name sweep) removes them. As a battery step
it is `kind = "state-changing"` with `needs_services` haskell-node-1,
haskell-node-2 and vibe-relay, a `timeout_s` of at least 900 (`WARM_S` plus
up to three captures and two pauses), and runs last.

## Battery runner (`battery.sh`)

A battery is one TOML manifest of ordered steps that `scripts/battery.sh` runs
on ONE devnet inside one `devnet-run` slot (long, if anything must be built).
Batteries live in `batteries/`; their step drivers in `scripts/battery_steps/`.
The runner is `vibe.tools.devnet.battery` on the host's own python3.

```bash
infra/devnet/devnet-run --purpose "battery smoke" --duration 1h \
    -- infra/devnet/scripts/battery.sh infra/devnet/batteries/smoke.toml
# Check a manifest and print its plan, without docker:
CHECK_ONLY=1 infra/devnet/scripts/battery.sh infra/devnet/batteries/smoke.toml
```

**The manifest.** `[battery]` has `name`, `compose_files` (the one pinned
compose file set, exported to every step as `COMPOSE_FILE`; their sha256 go
into `battery.json`) and `requires` (network-wide). Four optional keys set up
the network: `build` (services built next to `devnet-init`, long slot only),
`up` (started with `up -d --no-deps`; default both Haskell nodes),
`init_args` (`DEVNET_INIT_ARGS` for `init_env.py`), `stall_s` (default 120)
and `stop_on_stall` (default true).
Each `[[step]]` has `name` (`[a-z0-9-]+`, unique; its directory is
`NN-<name>`), `run` (an executable under `infra/devnet/`, or an argv list),
`args`, `kind` (`passive`, `read-only`, `state-changing`, `destructive`),
`group`, `timeout_s` (default 600), `needs_services`, `requires`, `needles`
with `needle_services`, `wipe_volumes`, `env` and `starts` (interface v1.1).
Any other key, a bad name, a duplicate step, a group with a state-changing or
destructive step, a group whose steps are not consecutive, `wipe_volumes` on a
non-destructive step or naming `env` (the genesis env the guard reads once), an
`env` that sets a variable the runner sets (`COMPOSE_FILE`, `PROJECT`,
`DEVNET_LOG_DIR`, ...), a step that needs a service it `starts`, a step that
needs a service another step of its group `starts`, and an unknown `requires`
key are manifest errors: the battery stops with exit 2 before any docker call.

**Order and groups.** Steps run in order. Consecutive steps with the same
non-empty `group` run concurrently, and only passive and read-only steps may
be grouped, so a group is a barrier: no state-changing or destructive step runs
while one is running.

**The step interface.** A step runs from the tree's root with `COMPOSE_FILE`,
`COMPOSE_PROJECT_NAME`/`PROJECT`, `DEVNET_LOG_DIR` (its own directory),
`BATTERY_DIR`, `STEP_NAME`, `STEP_INDEX`, `STEP_START` and `BATTERY_START`
(RFC3339 UTC with milliseconds). It calls plain `docker compose`, never `up` on
a running service, writes `summary.json` (`{"verdict": "pass" | "fail" |
"void", "reason": ...}`) and optional `marks.json`, and exits 0 pass, 1 fail,
2 void. Any other exit, a timeout or a missing summary is an error (a fail).
When the exit code and the summary disagree, the worse wins (pass, void, fail,
error, in that order). Each step runs in its own process group: at its
`timeout_s` the group gets TERM, then KILL 10 s later, and when the step ends
whatever it left running in the group is killed. When the runner itself gets
TERM, INT or HUP (devnet-run's teardown, the short slot's limit), it kills
every running step's group, records the unfinished steps void ("battery
stopped: signal SIGTERM") and still writes `battery.json`.

**The env guard.** After `devnet-init`, the runner reads `/env/devnet.json` and
the KES knobs of `/env/shelley-genesis.json` and compares each step's
`requires` (merged over `[battery].requires`) with them: `profile`, `f`,
`slot_length`, `epoch_length`, `security_param`, `testnet_magic`,
`slots_per_kes_period`, `max_kes_evolutions`, `genesis_protocol_version`
(`"10.0"`). A mismatched step, or one whose knob is missing, is recorded void
("env mismatch: f wants 1, /env has 0.05") without running; the other steps
still run. `init_env.py` keeps an existing env without a word, which is why
the check exists.

**Voiding.** A step is void without running when a service it needs is not
running, or when an earlier step broke that service: then it is recorded
"voided by <step>". A service breaks when it was running before a step and is
not after it, or (haskell-node-1) when its tip stalls; a later step that starts
it again mends it. A passive or read-only step is void afterwards if a
container (re)started during it (a new container, or a new start time, even if
it stopped again) or a service it needs stopped. Any step is void if
haskell-node-1 ran but its tip did not advance for `stall_s` seconds (the
runner polls `cardano-cli query tip` every 10 s, each query bounded to 20 s;
one watch for the whole battery, so a stall across several short steps
counts). One-off containers (`docker compose run --rm`) are not counted.
A stall also ends the battery when `stop_on_stall` is true, which is the default: a devnet that halts never comes back.
With k = 5 and f = 0.05, a run of 300 slots with no block halts the
chain for good. The runner then stops every running step at once, with TERM and
then KILL after 10 s, the same path as a timeout, and records those steps void
"network stalled". Every later step is recorded void "battery stopped:
network stalled in <step>" (`voided_by` that step) without running, and the
battery exits 2, or 1 if an earlier step failed. A halt is seen within
`stall_s` plus one 10 s poll. A normal gap at f = 0.05 that long (1,200 slots
at 0.1 s with no block) has a probability of about e^-60.

**`starts`** (v1.1). A step may bring up the services it lists in `starts`,
on their first start only: if one runs when the step begins it is void
("would restart a running service"), and if one ran earlier in the battery it
is void ("starts is for a first start only"). The restart check ignores the
`starts` services of every step in the window (a group's steps share one
window), and checks every other service as usual. Once started, the service
is a normal running service for every later step.

**The volume wipe.** Before a destructive step, every volume in its
`wipe_volumes` (compose names, e.g. `relay`) is removed: the containers using
it are stopped and removed first. Only the run's own project volumes are
touched, and a name the pinned compose files do not declare (`docker compose
--profile '*' config --volumes`: `relay` belongs to a profiled service) voids
the step instead of wiping nothing. `killcycle.sh`'s exit removes only the
container, so the relay's named volume survives and the next `create_vibe`
reuses it; a kill battery that needs a fresh relay lists `wipe_volumes =
["relay"]` (a power-loss control, `["haskell-relay"]`, which needs the chaos
override in `compose_files`).

**The drivers** in `scripts/battery_steps/` (each sources `lib.sh`, whose
`finish` writes `summary.json`):

| Driver | Kind | What it does |
|---|---|---|
| `chain_agree.sh MIN [T]` | passive | both Haskell nodes at one tip, block >= MIN |
| `vibe_follows.sh MIN [T]` | destructive (`wipe_volumes = ["relay"]`) | builds and starts vibe-relay from the base compose file, passes once it reports a Haskell node's tip at block >= MIN, fails at once on `DeserialiseFailure` or `expected list len` in its log, and removes it at the end; with `VIBE_FOLLOWS_KEEP=1` it leaves the relay running after a pass, for later steps that need it (list it in `starts`). `RELAY_COMPOSE_FILE` (the M7.7.12c steps' variable) sets the relay's compose files instead of the base file; a chaos file there fails the step |
| `tip.sh SERVICE` | read-only | `cardano-cli query tip` on a Haskell node's socket |
| `start_service.sh`, `stop_service.sh` | state-changing, destructive | start a service that is not running; stop one |
| `deliberate_fail.sh` | any | always fails (the smoke battery) |
| `killcycle_step.sh` | destructive | `killcycle.sh` (kill or power-loss cycles) as a step, below |
| `tx_load.sh` | state-changing | a payment load on the running devnet, below |
| `script_step.sh SCRIPT [ARGS]` | the script's | a stand-alone script that brings up its own devnets (`scenario.sh`): pass on exit 0; with `REPORT_PREFIX` its report lines go into the summary. The battery's `init_args` (`DEVNET_INIT_ARGS`, in every step's env) are not passed on, so the script's devnets have its usual parameters; `SCRIPT_INIT_ARGS` sets them instead |

`killcycle_step.sh` runs `killcycle.sh` with the step's env (`SERVICE`,
`MODE`, `SEED`, `CYCLES`, ...: "Kill cycles") and the battery's compose files
(`KILLCYCLE_COMPOSE_FILE` = `COMPOSE_FILE`: killcycle drops the chaos override
in process-kill mode and adds it back in power-loss mode). killcycle's exit
removes the container it drove, so the step brings the service up again
(`up -d --no-deps`, the battery's files) when it ran before the step
(`RESTORE=auto`, or `1`/`0`), but not after a TERM or INT: the runner KILLs a
step 10 s after its TERM, too soon for killcycle's exit trap and an `up`, so
a stopped step leaves the service down and says so (`restore_skipped`). The summary is pass only when killcycle exits
0 and `report.json` says ok, and with `MAX_UNLINKED=N` when every cycle's
checker counted at most N unlinked adoptions (the M7.2.6c `parent_of`
re-check: `MAX_UNLINKED=0`); its detail holds the report's counts, first
failures and path. killcycle still builds its images and runs `up -d
--no-deps` of both Haskell nodes, a no-op on running nodes with the same
files. Needles on the driven service count nothing: its container is gone
when the runner reads the logs.

`tx_load.sh` runs `scripts/tx_load.py` in the `gov-runner` service (`docker
compose --profile governance run --rm -T --no-deps`): one chain of simple
Conway payments per target node (`TX_LOAD_NODES`, default `haskell-node-1`;
the i-th target pays from `utxo-keys/utxo<i>`), each spending the previous
one's change, which the node's mempool already holds, so no output is spent
twice and no confirmation is awaited. Payments are built with `build-raw`
and a fixed fee above the minimum, signed, and submitted over node-to-client
LocalTxSubmission (`n2c_submit.submit_one`), at `TX_LOAD_RATE` a second over
all targets for `TX_LOAD_DURATION` seconds (it stops then even when the
payments fall behind the rate). After anything but an accept the chain is
picked up where the node has it: a payment whose `#1` (never spent) is in
`query utxo` is in a block, `query tx-mempool tx-exists` says which of the
others are still in the mempool, and the chain goes on from the newest of
those, or, with none left, from the key's largest UTxO. A reject whose input
was the change of a payment that left the mempool without reaching the ledger
counts as `orphaned`, not `rejected`: a fork took the block that held it, and
the Haskell mempool does not re-add a rolled-back transaction (it revalidates
only what it holds: `implSyncWithLedger`), so its chained successors go too.
`tx_load.log` has a `TXLOAD` line per payment and a `TXLOAD-SUMMARY`; the
step passes with at least `TX_LOAD_MIN_ACCEPTED` (1) accepted and at most
`TX_LOAD_MAX_REJECTED` (0) rejected plus errors; orphaned rejects are shown,
not held against it. "Accepted" is `MsgAcceptTx`, into the node's mempool;
`confirmed` (accepted payments in a block when the run ends, from one last
`query utxo`) is information, not a pass rule. `TX_LOAD_DRY_RUN=1` prints
the command without docker. A step cannot run beside it (a group holds
passive and read-only steps only), so a node-to-client step that needs a
non-empty mempool follows it or drives its own load.

**The C2 rehearsal battery** (`batteries/c2.toml`, M7.0.6c) holds the C2
devnet checks whose drivers exist: `chain-at-20`, `tx-load` (both Haskell
nodes, 2 a second for 10 minutes; every payment into the node's mempool,
orphaned rejects aside), the seed-7 scenarios (`script_step.sh
scenario.sh --all --seed 7`, on scenario.sh's own devnets with its usual
parameters, not the battery's `init_args`), then the destructive steps last: the M7.2.6
kill re-run on #218's seed `2117046936` with `MAX_UNLINKED=0` (#218's
`MIN_S`/`MAX_S` were not recorded, so its kill points do not replay; the pass
is unlinked = 0, not its exact counts), and the M7.0.14 run A again
(`CYCLES=50 SEED=1414`), the `haskell-relay` control first, then vibe; a vibe
result counts only when the control passed. Its `init_args` turn on the
snapshot policy above. Commented placeholders name the owners of the steps
other lanes supply: submit-to-vibe over node-to-client (the coordinator,
M7.8.9), the block and header injector (the coordinator) and the fork switch
after a restart (S6). The steps take about 16 h; at f = 0.05 with vibe not
forging, a chain halt (which ends the battery) has about a 4% chance an hour.

```bash
infra/devnet/devnet-run --purpose "C2 rehearsal battery" --duration 20h \
    -- infra/devnet/scripts/battery.sh infra/devnet/batteries/c2.toml
```

**Records**, under `$DEVNET_LOG_DIR/$PROJECT.battery-<name>/`: `setup.log` and
`env.json` (the env the steps ran against), `images.json` (image IDs and
RepoDigests of the network's containers and the commit, at the start, and at
the end if they changed), `steps.json` (per step: name, kind, group,
start/end, exit, verdict, reason, needle counts per service, marks,
voided_by; rewritten after every step), `NN-<name>/record.json` (the summary
plus commit, image IDs, env, window and needles; its `output.log` and the
driver's files beside it) and `battery.json` (the table and the exit code: 0
every step pass, 1 any fail or error, 2 no fail but some void). The smoke
battery's records are in `results/battery-smoke/`.

**Image rebuild time.** A battery's first run at a new commit builds the
vibe-node image. `Dockerfile.vibe-node` installs the dependencies (from
`pyproject.toml`, `uv.lock`, the members' `pyproject.toml` files and
`vendor/uplc`, `uv sync --no-install-workspace`) before it copies `packages/`
and `src/`, so a commit that changes only Python sources reuses that layer.
Measured on the second devnet host, 2026-12-29, each build a long-slot
`devnet-run` of `docker compose build vibe-node`, first at a commit, then at
that commit plus one changed line in `packages/vibe-core/src/vibe/core/__init__.py` (a probe commit on no branch)
(BuildKit's plain progress, seconds):

| Step | Before (main `8d07d4ca`) | After (`3da2db14`) |
|---|---|---|
| first build (warms the cache) | 381 (cold host: apt 138, rustup 140, `uv sync` 63) | 239 (apt and rustup cached; dependency `uv sync` 183, workspace `uv sync` 28) |
| rebuild after a `.py` change | **80** | **58** |
| of which `uv sync` | 47 (every dependency) | 25 (the workspace only; the dependency layer is cached) |
| of which `COPY --from=builder /app` into the runtime stage | 13 | 14 |
| of which export | 6 | 5 |

The dependency install's time varies with the downloads (47 to 183 s in
these runs); after the reorder only a change to the lock, a member's
`pyproject.toml` or `vendor/uplc` pays it. The two images are the same to their users: entrypoint, command,
environment, working directory, exposed port, every installed distribution
and version, the `/app` listing and the node's `--help` were byte-identical
between `vibe-devnet-vibe-node:8d07d4ca36d8` and `:3da2db147fc6`.

What is left of the 58 s is mostly two steps, recorded as follow-ups in
VNODE-774 and not built (each saves at most about 20 s a build):

- 22.9 s of the workspace `uv sync` builds the vibe-cardano wheel, because
  scikit-build-core and CMake compile `_sodium` from `vendor/libsodium-iog`
  on every source change. The fix: build it in a layer keyed only on its
  inputs, or keep scikit-build-core's build directory in a BuildKit cache mount.
- The runtime stage copies all of `/app` (14 s); copying only the `.venv` would
  save part of that.

The preprod sync shared the host during these builds, so the absolute
times are that host's.

### The N1 battery (`batteries/n1.toml`)

The N1 network checks on one conway devnet, in one long slot (about 3 h when
every step ends on time, at most about 4 h 15 with every step at its timeout):

```bash
infra/devnet/devnet-run --purpose "N1 battery" --duration 4h30m \
    -- infra/devnet/scripts/battery.sh infra/devnet/batteries/n1.toml
```

| # | Step | Group | Kind | What it judges |
|---|---|---|---|---|
| 01 | `sdu-image` | | state-changing | builds the tcpdump sidecar image (`sdu_pcap.sh --build-image`), so the soak's capture is up before vibe-relay dials |
| 02 | `n2n-precapture` | | read-only | M7.7.4e: the handshake and mux-teardown captures against haskell-node-1 (`PRECAPTURE_ONLY=1`) |
| 03 | `bad-prefix-haskell` | | read-only | M7.8.2b: the Haskell half, frozen from haskell-node-1's socket (`HALF=haskell SERVICE=haskell-node-1`) |
| 04 | `n2n-soak` | soak | passive, `starts` vibe-relay | M7.7.4e (with M7.7.4c, M7.7.5 keep-alive, M7.7.7d): the 4500 s both-ways soak |
| 05 | `sdu-soak` | soak | passive | M7.7.2c: SDU framing on every connection of the soak, from its first whole SDU (`REQUIRE_FULL_SDU=0 JOIN_MID_STREAM=1`: vibe may dial before tcpdump is up) |
| 06 | `c1-cases` | soak | read-only | M7.8.1e: the C1 N2C cases from SOAK_START + 600 s (`START_ANCHOR=n2n-soak:SOAK_START`) |
| 07 | `tx-load` | load | passive | M7.8.7c: 3600 s of load on haskell-node-1 (utxo2, utxo3), then the drain |
| 08 | `mp4-capture` | load | passive | M7.7.6b: the capture over the load (`UNTIL_STEP=tx-load`), judged `JUDGE=mp4` (NET-18) |
| 09 | `sdu-judge-load` | | read-only | M7.7.2c: M7.7.2 part 1 (NET-2) on step 08's capture (`--judge FROM_STEP=mp4-capture JOIN_MID_STREAM=1`) |
| 10 | `bad-prefix-vibe` | | state-changing | M7.8.2b: vibe's half against step 03's rows (`FROZEN_STEP=bad-prefix-haskell`) |
| 11 | `peer-sharing` | | state-changing | M7.7.5e: vibe-relay recreated; a PeerSharing Haskell relay learns the Haskell nodes from vibe |

The order rules follow from the runner. vibe-relay's first start is the
soak's (`starts` is for a first start only), so no step before it starts
vibe-relay. No other step of the soak group lists vibe-relay in
`needs_services`: `sdu-soak` and `c1-cases` wait for it themselves. Only
passive and read-only steps are grouped. The bad-prefix vibe half is
state-changing, so a vibe crash there is a fail, not a void. `peer-sharing`
runs last and needs only the Haskell nodes, because a crash in step 10 marks
vibe-relay broken and `peer-sharing` brings it back itself. The pinned
compose set is `docker-compose.yml` plus `docker-compose.relay-alias.yml`.
`peer-sharing/docker-compose.peer-sharing.yml` is not pinned, because it
requires `PS_DIR`, which only `peer_sharing_capture.sh` sets, and it would
replace vibe-relay's `--config` and `--topology` for the soak. That driver
adds it to `COMPOSE_FILE` for its own calls. The M7.0.12b s2 cases are not
in the battery: they have no driver yet and stay a scenario hold.

## Prepared-chain injector (M7.3.8, M7.3.8c, M7.3.8h, M7.3.8i, M7.3.9b(b), M7.3.13c)

`vibe.tools.devnet.injector` is a test peer that serves a *prepared chain* to
a victim node over N2N chain-sync and block-fetch (VNODE-645, VNODE-646,
VNODE-683, VNODE-516; CPH-2, CPH-15, BHFC-M3). The same cases go to a fresh
Haskell 11.2.4 victim and to a fresh vibe-node victim, and the judge sets
vibe's outcome against Haskell's: Haskell is the oracle.

The cases are frozen in `tests/conformance/vectors/injector/cases.json` by
`python -m vibe.tools.conformance.injector_cases` (`--check` rebuilds and
compares). Their blocks are the first ten of the M7.0.11c re-signing chain
(`tests/conformance/vectors/block/devnet-resign-chain`, kept with its three
pools' throwaway keys), plus blocks forged again by
`vibe.tools.conformance.resign`, so their KES and VRF signatures hold and
only what is under test is wrong. The module docstring lists every case and
the Haskell check it is aimed at. There are 39:

| Kind | Cases | Haskell's answer |
|---|---|---|
| Tampered header fields (M7.3.8, M7.3.9b(b)) | the 21 of the first run: `control`, `rs_*`, `body_swap`, `kes_sig_truncated`, `ocert_counter_minus1` | the constructor of each case (`UnexpectedBlockNo`, `HeaderSizeTooLarge`, `CounterTooSmallOCERT`, ...) |
| Wrong era (M7.3.13c) | `wrong_era_header`: a Conway header in the Babbage envelope `[5, tag24(header)]`; `wrong_era_block`: the Conway block under disk tag 6 | `HardForkEnvelopeErrWrongEra` (HFC `additionalEnvelopeChecks`, Combinator/Ledger.hs:384-404); `BlockFetchProtocolFailureInvalidBody` (HFC `blockMatchesHeader`, Combinator/Block.hs:62-71) |
| Invalid blocks | `foreign_tx_ledger`: a body from another chain, with its hash and size in a re-signed header; `aligned_valid_flags_dup`: IsValid indices `[0, 0]` | `LedgersFailure`; the second is *observe*: Haskell's answer is recorded, not expected (VNODE-679) |
| Forks deeper than 1 | `fork_switch_depth3` (a longer fork from block 2), `fork_shorter_depth3` (a shorter one), `fork_beyond_k` (a longer fork from block 0, deeper than k = 5) | switch; keep; `NoMoreIntersection` (ChainSync client, Client.hs:1476-1515: the first fork header no longer intersects within k; measured, see `results/m7.3.8c-injector/`) |
| Duplicates | `dup_header_repeat` (block 5's header twice); `dup_rollback_reserve` (the chain, a rollback to block 3, then blocks 4 and 5 again) | `UnexpectedBlockNo` from the ChainSync client; keep the tip |
| The ChainSync client's checks (M7.3.8h, M7.7.13's acceptance) | `kes_sig_bitflip` (the KES signature whole, one bit flipped); `leader_value_too_big` (block 5 one slot later, its VRF evaluated for a slot its pool does not lead); `known_invalid_header` (`rs_body_size`'s ledger-invalid block 5, then block 6 on top of it, held until block 5 is fetched) | `InvalidKesSignatureOCERT`, `VRFLeaderValueTooBig` (Praos.hs:646, 600); the ChainSync client drops the peer with `InvalidBlock` (`checkKnownInvalid`, Client.hs:1652-1692, or `invalidBlockRejector`, 2103-2150; traced `"exception":"InvalidBlock ..."`). Not yet run live: VNODE-804 |
| Forks of equal length (M7.3.5) | `tie_vrf_switch_lower` and `tie_vrf_keep_lower` (one-block forks 4 slots apart, both orders); `tie_outside_window_keep_first` and `_rev` (22 slots apart, both orders); `tie_same_slot_higher_issue_no` and `tie_same_slot_lower_issue_no` (block 5 and block 5 with opcert issue number + 1, both orders) | the lower VRF wins inside the 5-slot window; outside it, the tip seen first stays; on the same slot and issuer, the higher issue number wins (`comparePraos`, Praos/Common.hs:125-168; `RestrictedVRFTiebreaker 5`, Shelley/Ledger/Config.hs:87-93) |

### Phases, holds and the gate

A case is a list of *phases*, each a whole chain from genesis over the case's
pool of blocks. Chain-sync serves the current phase. When a victim's
connection reaches the end of a phase, the injector waits until the phase's
tip has been fetched (plus `reveal_delay`, 2 s) or `phase_timeout` (20 s)
has passed, then moves to the next phase: each connection gets a
`MsgRollBackward` to the last block it shares with the new chain (genesis
`[]` when none) and the new blocks. Block-fetch serves a range from the
current phase first, then from any phase, and `MsgNoBlocks` otherwise.

A *hold* keeps a header back (`MsgAwaitReply`) until the block it names has
been fetched, plus `reveal_delay`; by default the first invalid block of each
phase is held until its parent is fetched, so a rejection leaves the victim's
tip exactly there. Each case has a fresh victim, so no case sees another's
chain, cold-peer backoff or time-wait.

### Outcome, check and comparison

Per victim and case `result.json` holds two things:

* **outcome**: what the victim did, read from its own log and tip. `adopted`
  (its tip is the served tip), `rejected` (it logged a rejection, or kept
  another tip without one; the reason is the log line), `stalled` (no tip),
  `exited` (the victim process ended by itself), or `void` (no handshake).
  Haskell's tip is `cardano-cli query tip`; vibe's is its ChainDB tracer's
  last `AddedToCurrentChain`/`SwitchedToAFork` line, and its rejections are
  the `AddBlockValidation.InvalidBlock` and `IgnoreInvalidBlock` lines
  (`VIBE_TRACE_ADD_BLOCK=1`, `vibe.cardano.node.chain_db_trace`) and any
  connection it closed on an error.
* **check**: the outcome against the frozen expectation (the tip and the
  case's constructor). For the Haskell victim this is the oracle's own
  check, and a `fail` there means the case or the tool is wrong.
* **disconnect** (M7.3.8h): a case whose `expect.disconnect` names one of
  its needles (only `known_invalid_header`) also needs the victim to close
  the injector's connection after the case's *trigger* went out on that
  connection: the header on top of the invalid block (`checkKnownInvalid`,
  ChainSync/Client.hs:1687-1692), or the invalid block itself when nothing
  is served on top of it. The injector counts those closes (`observed.drops`,
  read before the victim is stopped, since stopping it closes the connection
  too) apart from closes after an invalid header but before the trigger
  (`observed.early_drops`): Haskell's `invalidBlockRejector` forgives an
  invalid candidate tip (Client.hs:2145-2152), so a drop over block 5 itself
  is not Haskell's drop. The outcome records `disconnected` and
  `dropped_early`, and Haskell's check also needs the named needle in its log
  (vibe names its exceptions its own way) and no early drop.
* **every drop is compared** (M7.3.8h). A dropped connection is something a
  peer sees, so on every case the comparison needs vibe's three drop flags
  to be Haskell's, besides the verdict and tip: `disconnected` (after the
  trigger), `dropped_early` (over the invalid tip before it) and
  `dropped_other` (`observed.other_drops`: a case with no invalid block,
  such as an accept case, a deep fork or a repeated header, or a drop
  before any invalid header went out). vibe dropping where Haskell kept the
  connection fails, as on `known_invalid_header`'s block 5, which Haskell's
  pipelining forgives. vibe keeping what Haskell dropped is
  `expected-pending` on M7.7.13 at the header, fetch and ledger stages,
  where Haskell's ChainSync client is what drops (its header validation,
  `checkKnownInvalid` and `invalidBlockRejector`, Client.hs:1652-1692,
  2103-2150), and fails once M7.7.13 has landed. At the decode stage the
  codec drops, not the client, so it fails at once. With diffusion
  pipelining no ChainDB check drops a peer, so the tip alone cannot show
  any of this.

A run settles (`settle_s`, 3 s, then stops) only once the victim is on the
expected tip, with the case's constructor logged for a reject case, the last
phase is being served and nothing is held back; otherwise it stops when the
last phase is served and nothing has moved for `quiet_s` (8 s), or at the
timeout. (Until the 2026-12-29 smoke the run settled on the expected tip
whatever the phase, so a case whose expected tip is an earlier phase's could
stop before the victim weighed the later phase: see
`results/m7.3.8c-injector/README.md`.)

The judge then compares, per case:

| Status | When |
|---|---|
| `pass` | the Haskell check passed, and vibe's outcome is Haskell's: the same adopted or rejected, on the same tip, and for a rejection the same class: the case's constructors each victim's log named (`observed.needles`, the disconnect needle aside, which is Haskell's trace form) are equal. vibe's ChainDB errors carry Haskell's constructor names |
| `tip-only` | as `pass`, but vibe's log names none of the case's constructors (it dropped the peer at block-fetch, say, with no ChainDB line), so only the verdict and the tip agree. Recorded, not failed, and reported as such. One case maps vibe's own words to Haskell's needle (`NEEDLE_EQUIVALENTS`, coordinator ruling 2026-12-30): in `aligned_valid_flags_dup` Haskell's only trace is GHC's ErrorCall text, "replicate takes a nonnegative integer argument" (cardano-ledger's `alignedValidFlags`, Alonzo/BlockBody/Internal.hs:284-291, called from the decoder at :233, at the vendored pin 8af7a3a9), and vibe's port logs `alignedValidFlags: Seq.replicate -1`. The mapping counts only there, and only where the tip and the drops agree too; the gap entry is docs/specs/gaps/networking.md, "IsValid indices are not ascending". The judge rescans a kept victim.log for records that predate `observed.equivalents` |
| `expected-before-C2` | in a case of the `header` stage with no pending module, vibe adopted what Haskell rejected. vibe's live path validates headers only after the C2 train (PC-C), so this is recorded, not failed; `--after-c2` (`INJECTOR_AFTER_C2=1`) makes it a `fail` |
| `expected-pending` | in a case that names a `pending` module (`cases.json`), vibe adopted what Haskell rejected, and the judge was not told that module has landed. Recorded, not failed, with or without `--after-c2`; `--landed MODULE` (`INJECTOR_LANDED`) judges the case by the rows above and below. `dup_header_repeat` names `M7.7.13` (M7.3.8g): Haskell's ChainSync client refuses the repeated header (`checkValid`, `UnexpectedBlockNo`), which no ChainDB check can do, so C2 does not bring it to vibe; M7.7.13's chain-sync header validation does. `known_invalid_header` names it too (M7.3.8h). On every case, vibe keeping a connection Haskell's ChainSync client drops (header, fetch or ledger stage) is also `expected-pending` until `M7.7.13` has landed |
| `void` | a victim did not run, did not connect, or has no result; Haskell's run ended before the case's last phase was served; or vibe agreed with Haskell but its run ended before the last phase, or before the injector served it the crafted header Haskell was served (it kept the parent without being asked) |
| `fail` | anything else: vibe dropped a connection Haskell kept, or kept one Haskell dropped at the decode stage or with M7.7.13 landed; vibe rejected with another class than Haskell's, rejected what Haskell adopted, adopted what Haskell rejected at the fetch, decode or ledger stage, took another fork than Haskell in an accept case, kept a different tip, stalled or exited, or the Haskell check failed |

The reason text is informational: the comparison is the verdict and the
tip, not the wording of the error, because the two nodes log differently.

### Live cases (M7.3.8i)

A frozen chain's slots lie days in the past, so none of its headers can be
from the future. The live cases test the ChainSync client's in-future check
(`InFutureCheck`, VNODE-805, for M7.7.13's acceptance) on a chain Haskell
forges when the step starts (`INJECTOR_LIVE=1`, `batteries/injector-live.toml`):

1. `scripts/block_chain.py --no-snapshots --slots N` runs in the toolbox
   image. `cardano-testnet create-env` stamps a fresh `systemStart`, and
   `db-synthesizer` forges every slot a pool leads, N slots ahead
   (`INJECTOR_LIVE_SLOTS`, default 36000: an hour at 0.1 s). It keeps no keys.
2. `python3 -m vibe.tools.devnet.injector live-cases` splits the ImmutableDB
   chunks into blocks and writes `live/cases.json` with the two live cases.
3. Both victims boot on that chain's genesis, under `$DEVNET_LOG_DIR/live`.

When a live case starts, the injector picks its *target*: the first block
whose slot onset is more than `warmup_s` (30 s) plus `lead_s` away, with at
least `min_gap_s` after its parent's. It replays the chain live: every
earlier header goes out no sooner than its slot's onset, and the target's
`lead_s` seconds before it.

| Case | Lead | Haskell's answer |
|---|---|---|
| `far_future_header` | 5 s, past `defaultClockSkew` (2 s, InFutureCheck.hs:206-207) | `InFutureHeaderExceedsClockSkew (FarFutureHeaderException ...)` (InFutureCheck.hs:115, 168; ChainSync/Client.hs:1781): the connection is dropped and the tip stays at the parent. A reconnecting victim is not served the target again, because by then it would be on time |
| `near_future_header` | 1 s, inside the skew | adopted, but the client holds the header until its slot's onset (`handleHeaderArrival`), so the block is not fetched before then. The injector records the fetch time; `expect.wait` makes the judge compare it with Haskell's |

Both are pending M7.7.13. The lead must stay inside the hard-fork time
horizon. 11.2.4's `CardanoEras` ends with Dijkstra, so Conway's horizon is
its safe zone: 3k/f slots, rounded up to an epoch boundary
(Shelley/Ledger/Ledger.hs:173), about 30-80 s on this profile. Beyond the
horizon `checkTime` cannot translate the slot (`PastHorizon`): it waits in
`readLedgerState` without judging (ChainSync/Client.hs:1765-1771), until the
victim's selection advances far enough, and then judges with the header's
original arrival time. The horizon counts from the victim's ledger tip, not
the clock. With the injector as the only peer the selection never advances,
so a header 120 s ahead is waited on, never refused; and Haskell-forged
blocks have no slot gap that long.

Each victim's target is picked when its own run starts, so the two victims'
targets are different blocks of the same chain. Their tips therefore compare
by role (`outcome.tip_role`: `target`, `parent` or `other`), not by hash. The
injector records when each header went out (`observed.live.lead_s`): a victim
still catching up asks for the target only after its release, and gets it
later than the case meant. A run whose target went out more than 0.3 s short
of its lead, or not at all, is void (a far-future header arriving on time
would be adopted). The far case wants 6 s after the parent's onset, so the
parent goes out 1 s before the target. A longer gap is rarer on a f = 0.05
chain (an 8 s gap, 80 slots, comes once in about 60 blocks, two minutes,
with a long tail), and the first live run timed out waiting for one. A target
that would go out later than the case timeout less 30 s is refused at the
start, and the case is void, instead of running into the timeout.

### The KES-end case (M7.3.9d)

`KESAfterEndOCERT` needs a header in a KES period at or past its opcert's
start plus `maxKESEvolutions`. No frozen chain has one: on the re-signing
chain every slot is in KES period 0 (129,600 slots a period, 60 evolutions).
So `batteries/injector-live.toml` has a second step,
`injector-live-kes-after-end`, that forges its own short chain at the step's
start: `INJECTOR_LIVE_SLOTS=80` and `INJECTOR_LIVE_CHAIN_ARGS='--slots-per-kes-period 20
--max-kes-evolutions 4 --active-slots-coeff 0.5'`, which `block_chain.py`
passes to `init_env.py` (the KES knobs above, and create-env's `f`).
db-synthesizer forges slots 0-79, KES periods 0-3, the four an opcert
starting at period 0 allows, so it never forges past their end. The chain is
what db-synthesizer wrote to the ImmutableDB, and the last k = 5 blocks stay
in the VolatileDB: at the profile's f = 0.05, 80 slots hold about 4 blocks,
none of them immutable (the first live run voided on "db-analyser listed no
blocks"), so the step forges at f = 0.5, about 40 blocks.
`live-cases` then adds `kes_period_past_max` (`injector.kes_after_end_case`),
because the chain's `chain_slots` reaches the first slot past the opcert:

* the chain's last block is copied, its slot set to 80 (the first slot of KES
  period 4), its block number and previous hash set to follow that block, its
  body kept, so the envelope (`validateEnvelope`) and block-fetch's body check
  hold;
* its signatures are stale on purpose: `updateChainDepState` runs
  `doValidateKESSignature` first (Praos.hs:489-492), and that checks the window
  first, `kp < c0 + maxKESEvo` (Praos.hs:637), before the opcert or the KES
  signature;
* Haskell's answer is `KESAfterEndOCERT (KESPeriod 4) (KESPeriod 0) 4`: current
  period, opcert start, maximum evolutions (the constructor's field order,
  Praos.hs:360-363). Its ChainSync client drops the connection and keeps the
  parent;
* it is a plain case, not a timed one: the injector serves it at once, but no
  sooner than `not_before`, a second after slot 80's onset, so the header is
  not from the future.

The step requires the knobs (`requires = { slots_per_kes_period = 20,
max_kes_evolutions = 4 }`), and the battery's env carries them (`init_args`),
so in an env without them the step is void instead of running on knobs it
does not name. That env would stop a forging node at slot 80, and the
battery would halt on the stall, so the battery starts no devnet node: `up`
names only `devnet-init`, which finds the env generated and exits. Neither
step uses the devnet's nodes. The step judges with `INJECTOR_AFTER_C2=1`: the
C2 train has landed, so a vibe adoption is a fail; vibe keeping the
connection Haskell drops is `expected-pending` until the step is judged with
M7.7.13 landed (`INJECTOR_LANDED=M7.7.13`, M7.3.9g).

### Fresh chains and forks (M7.0.16b)

The live cases forge a chain whose slots lie ahead. The scheduled injector
(M7.0.16b, VNODE-802) needs the opposite: chains, and forks of them, whose
last slot ends just *before* the run starts serving. A victim in Genesis mode
then sees no header older than the ChainSync historicity cutoff (133,200 s,
`gcHistoricityCutoff`, ouroboros-consensus-diffusion
`Ouroboros/Consensus/Node/Genesis.hs:148-151`; it applies to a
`MsgAwaitReply` on an old candidate tip and to a `MsgRollBackward` past an old
header, `ChainSync/Client/HistoricityCheck.hs:46-89`) and none past the 2 s
clock skew (`defaultClockSkew`, `InFutureCheck.hs:203-207`).

**Why a chain cannot be moved in time.** Editing the `systemStart` of a frozen
chain does not shift it: the Praos initial nonce is the Shelley genesis
file's Blake2b-256 (`genesisHashToPraosNonce`, cardano-node
`cardano-node/src/Cardano/Node/Protocol/Cardano.hs:188-189` and
`Protocol/Shelley.hs:99-100`; db-synthesizer's `mkInitialNonce`,
`Cardano/Tools/Config.hs:154-158`), so a new start time is a new nonce and
every VRF leader check of the old blocks fails. So the script re-forges:

1. `cardano-testnet create-env` with the `conway` profile, as for every
   chain. It stamps now + 15 s (`startTimeOffsetSeconds`,
   `cardano-testnet/src/Testnet/Components/Configuration.hs:82-95,
   159-175`). The script first checks that the `ByronGenesisHash` and
   `ShelleyGenesisHash` create-env recorded equal its own hashes of the files.
2. Both start times move to `now - ago`, in whole seconds: the Byron
   `startTime` (canonical-JSON integer seconds, cardano-ledger
   `Cardano/Chain/Genesis/Data.hs:95`) and the Shelley `systemStart`. They
   must stay equal, because the hard-fork combinator takes one `SystemStart`
   for all eras (`getSameConfigValue`,
   `HardFork/Combinator/Node.hs:35-56`; Byron's `getSystemStart` is
   `gdStartTime`, `Byron/Node.hs:292-295`). `ShelleyGenesisHash` is
   recomputed over the file bytes and `ByronGenesisHash` over the canonical
   JSON rendering (`readGenesisData`, `Genesis/Data.hs:164-181`); the Alonzo
   and Conway genesis carry no time and keep theirs. `devnet.json`
   (`init_env.py`'s record of the env) has its `system_start` moved too, so
   no file names create-env's time any more. Nothing else in any file
   changes. With `--end-margin M`, `ago` is the longest chain's slot count
   times the slot length plus M, so the last slot ends at most M seconds
   before the stamp and less than one second earlier than that (the start is
   rounded down); `--system-start-ago S` sets `ago` directly. A chain whose
   last slot would start after the stamp, or whose slot 0 would already be
   past the cutoff (without `--allow-historic`), is refused.
3. `db-synthesizer` forges the honest chain with all three pools, in segments
   that stop at each fork slot. A fork `NAME:AT_SLOT:POOLS:SLOTS` is a copy
   of the honest ChainDB after slots `0 .. AT_SLOT-1`, appended to (`-a`,
   which resumes at the tip's slot + 1, `Cardano/Tools/DBSynthesizer/Run.hs:207-215`)
   for slots up to `AT_SLOT + SLOTS - 1` with the pools POOLS only. No
   ImmutableDB is truncated: each fork's prefix is the honest chain's own
   ChainDB at that point. `AT_SLOT` 0 forges from Origin. A sparse fork
   names fewer pools than the honest chain. Because a pool set leads its own
   slots, the fork can share blocks past `AT_SLOT` (where the first leader
   after it is one of its pools), so the manifest records the actual fork
   point, the last shared block.
4. Each chain's tip is read back from Haskell (an append of zero slots
   prints the next slot and forges nothing) and its ImmutableDB listing from
   `db-analyser --show-slot-block-no`; both must equal what the script reads
   from the files.

```bash
OUT=$(mktemp -d)
docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -v "$PWD/infra/devnet/scripts:/scripts:ro" -v "$OUT:/out" \
    vibe-devnet-init:11.2.4 python3 /scripts/block_chain.py --out /out \
    --slots 6000 --end-margin 10 \
    --fork sparse:3000:3:3000 \
    --fork rival:4500:1,2:1800 \
    --image-id "$(docker image inspect --format '{{.Id}}' vibe-devnet-init:11.2.4)"
```

That is three chains at 0.1 s slots: `honest` (slots 0-5999, all pools),
`sparse` (pool 3 alone from slot 3000 to 5999) and `rival` (pools 1 and 2
from slot 4500 to 6299, so it ends 30 s after the honest chain); the start is
moved so slot 6299 ends 10 s before the stamp. `--keep-keys` keeps the pools'
keys in `keys/` as in the other mode. No ledger snapshot is taken.

Output in `--out`: `env/` (the one genesis and configuration), and per chain
`<name>/env/` (a copy of it), `<name>/immutable/` and `<name>/volatile/`, as
db-synthesizer left them, so `injector.live_case_file` reads each chain
directory unchanged. The ChainDB copies a block to the ImmutableDB only once
k blocks follow it, in the background, so the last blocks of every chain are
in `volatile/`, which `live_case_file` does not read; a fork with no block of
its own in the ImmutableDB is reported on stderr.

`chains.json`, the manifest:

* `chains`: per chain its `name`, `parent` (`null` for `honest`), `pools`
  and `pool_ids`, `slots` (first and last asked), `tip` (slot, block number,
  hash) and `blocks` over the selected chain (ImmutableDB plus VolatileDB),
  `selected_sha256` (SHA-256 of the selected chain's blocks, each block's
  bytes as stored, in chain order, whichever database holds it),
  `immutable` (`blocks`, `tip` and `sha256` of the chunk files concatenated
  in chunk order) and `volatile_blocks`; a fork also has `fork`:
  `requested_slot`, `point` (the last block shared with the parent, `null`
  for Origin), `shared_blocks`, `diverges` and `immutable_diverges`.
* `system_start` (both genesis forms, and create-env's), `timing` (slot
  length, `chain_end_slot`, the margin or `ago`, `stamped_at`,
  `last_slot_onset`, `last_slot_end`, `historicity_budget_s`: the seconds
  from the stamp until slot 0 passes the cutoff), `genesis` (every genesis
  file's recorded and computed hash, now and as create-env wrote them, and
  the magic, epoch length, f and k).
* `stake`: the genesis pools as create-env wrote them (`staking` and
  `initialFunds`, and the embedded `extraConfig` injection,
  cardano-ledger `Shelley/Genesis.hs:213-260, 796-803`), each with its pool
  number (its cold key's Blake2b-224 is the pool ID), parameters, delegators
  and delegated lovelace.
* `steps`: every `db-synthesizer` run in order (chain, create or append,
  pools, first slot, slots, blocks forged).
* `argv`, `image_id` (from `--image-id`), and `binaries`: each tool's path,
  SHA-256 and version output (db-synthesizer and db-analyser have no version
  option, `app/DBSynthesizer/Parsers.hs:19-24` and `app/db-analyser.hs:29-40`,
  so only their hash).

**Rebuilding.** A fresh chain is defined by a public commit, the pinned
toolbox image and the manifest. Running the same commit's script in the image
with the manifest's `image_id` and the same `argv` gives an equivalent set of
chains (same profile, pools, slot ranges, fork structure and margin), not
the same bytes: create-env draws new keys and the stamp is a new time. For the
same bytes, keep the keys (`--keep-keys`) with `env/`, and replay the
manifest's `steps` with `db-synthesizer` in that image: build each
`--bulk-credentials-file` from `keys/pool<i>/{opcert.cert,vrf.skey,kes.skey}`,
copy the honest ChainDB after each segment that ends at a fork's
`requested_slot`, and compare each chain's `selected_sha256` with
`chains.json`. That is the comparison that counts: the ChainDB moves blocks
to the ImmutableDB in the background, `k` behind the tip
(`copyToImmutableDB`, `Storage/ChainDB/Impl/Background.hs:161-200`), so how
many of the last blocks are in `immutable/` rather than `volatile/` when
db-synthesizer closes the database is a race, and the ImmutableDB's
`immutable.sha256` can differ between two runs that forged the same chain.
Both databases store a block as the same `encodeDisk` bytes
(`Storage/ImmutableDB/Impl.hs:569`, `Storage/VolatileDB/Impl.hs:396`), so the
selected chain's hash does not depend on the split; `immutable.sha256` stays
in the manifest as a secondary fact (it is what `live_case_file` reads).

**Which tools made the chains.** create-env comes from the `cardano-testnet`
in the official 11.2.4 release tarballs (amd64 `sha256:fb69ec27…`, arm64
`sha256:f0bb8b86…`, per `infra/haskell-oracle/Dockerfile`). The amd64 one
reports itself as `cardano-node 11.4.0 … git rev 0000…` (`binaries` in a fresh
chain's manifest); the arm64 one's version string has not been checked yet
(VNODE-813). The frozen conway env (`tests/conformance/vectors/block/devnet-resign-chain`)
was made by the arm64 tarball's create-env. The `cardano-node`, `cardano-cli`,
`db-synthesizer` and `db-analyser` that forge and judge everything are 11.2.4
at `206291115de9cc2c6661827e60748468062f421b`.

### Running it

It is a battery step, under the step interface of the battery runner
(`scripts/battery.sh`). The manifest is `batteries/injector.toml`: the
injector override in `compose_files`, `build = ["vibe-node"]` (so it needs
the long slot), the default `up`, and one `passive` step:

```bash
infra/devnet/devnet-run --purpose 'M7.3.8c injector' --duration 2h --exclusive -- \
  env COMPOSE_PROFILES=vibe infra/devnet/scripts/battery.sh infra/devnet/batteries/injector.toml
```

The step can also run on its own (it refuses, exit 2, a `COMPOSE_FILE`
without the injector override):

```bash
infra/devnet/devnet-run --purpose 'M7.3.8 injector' --duration 30m -- bash -c '
  export COMPOSE_FILE=infra/devnet/docker-compose.yml:infra/devnet/injector/docker-compose.injector.yml
  DEVNET_LOG_DIR=$DEVNET_LOG_DIR/$PROJECT.injector infra/devnet/scripts/battery_steps/injector.sh [CASE ...]'
```

It starts no devnet service. Per victim it runs one one-off container with
`network_mode: none`, where every case runs on the container's loopback:

* `injector`: the toolbox image (`vibe-devnet-init:11.2.4`, the pinned
  Haskell image plus python3); per case a fresh `cardano-node run` on the
  re-signing chain's genesis with an empty database, the injector as its only
  local root, and the chain-sync, block-fetch and ChainDB traces at Info.
* `injector-vibe`: the vibe-node image of the tree
  (`vibe-devnet-vibe-node:${VIBE_DEVNET_IMAGE_TAG:-local}`); per case a fresh
  `python -m vibe.cardano.node` with the same genesis and topology. Without
  that image the vibe half is skipped and every case is `void`.

Environment: `INJECTOR_VICTIMS` (default `haskell vibe`), `INJECTOR_CASES`
or the step's arguments (default all), `INJECTOR_TIMEOUT` (seconds per case,
default 150), `INJECTOR_LIVE=1`, `INJECTOR_LIVE_SLOTS` and
`INJECTOR_LIVE_CHAIN_ARGS` (the live cases and the KES-end case, above),
`INJECTOR_AFTER_C2=1`, `INJECTOR_LANDED` (space-separated
module IDs whose pending cases are judged, e.g. `INJECTOR_LANDED=M7.7.13`;
passed as `--landed M7.7.13`; a value that is not a module ID, such as
`m7.7.13` or `M7.7.13,`, stops the judge with exit 2). The judge reads each case's pending module
from `tests/conformance/vectors/injector/cases.json` (`--cases`).

Records, in the step's `$DEVNET_LOG_DIR`: `summary.json` (`verdict`,
`reason`, `counts` per status, `victims`, `oracle`, `before_c2`, `landed`, and
per case `detail`: module, findings, what, expect, pending, status, reason and each victim's
outcome and check), `marks.json` (per case start, end and status),
`images.json` (both images by ID), `run.log`, and per victim and case
`<victim>/cases/<case>/result.json`, `events.jsonl` (each handshake,
intersection, header sent, rollback, range fetched, gate and phase) and
`victim.log`. Exit 0 when no case failed or is void, 1 when one failed, 2
when none failed but one is void.

Runs: `results/m7.3.8-injector/` (the first 21 cases against Haskell, all
pass) and `results/m7.3.8c-injector/` (the 36 cases, both victims, on the
second devnet host: 34 pass, 2 expected-before-C2, `fork_beyond_k`'s
expectation corrected to Haskell's measured `NoMoreIntersection`; the
corrected judge makes `dup_rollback_reserve` void, because its Haskell run
ended before the last phase: 33 pass, 2 expected-before-C2, 1 void; with
the case file's pending module, M7.3.8g, `dup_header_repeat` is
expected-pending: 33 pass, 1 expected-before-C2, 1 expected-pending, 1 void,
and under `--after-c2` 33 pass, 1 expected-pending, 1 void, 1 fail, the fail
being `wrong_era_header`, whose pre-C2 record the C2 battery supersedes).
`tests/integration/devnet/test_chain_order_devnet.py` (M7.3.5) reads that
summary for the tie and fork cases.

`KESAfterEndOCERT`, which the re-signing chain cannot carry (every slot is
in KES period 0), is the live `kes_period_past_max` (above):
`results/m7.3.9d-injector/` has Haskell's `KESAfterEndOCERT (KESPeriod 4)
(KESPeriod 0) 4`, the connection dropped and the tip kept, and vibe's same
constructor and tip from ChainDB after the fetch, with the peer kept, on a vibe without M7.7.13 (expected-pending until M7.3.9g
judges it with M7.7.13 landed).

## Scheduled injector peers (M7.0.16b)

`vibe.tools.devnet.scenario` (driven by `injector run-scenario`) serves
several time-scheduled peers at once, each on its own port with its own chain,
to one Haskell 11.2.4 victim booted in `ConsensusMode: GenesisMode`
(VNODE-802). It exercises what one peer cannot reach: the Limit on Eagerness
and the Genesis Density Disconnector, the Limit on Patience, ChainSync
Jumping, the historicity check and the GSM. The model is upstream's point
schedules (ouroboros-consensus 88ae3dbc, consensus-diffusion test
`Test/Consensus/PointSchedule.hs`): each peer moves its advertised *tip*, the
newest *header* and the newest *block* it may send at given seconds of a run
clock shared by all peers (from the first handshake), and the servers answer
as upstream's `PeerSimulator/Handlers.hs` do: a header point below the tip
point is silence, so the victim waits in `StNext CanAwait` (10 s limit); at
the tip, one `MsgAwaitReply`; on another branch, a rollback to where the
branches meet. The module docstring has the details and the Haskell lines.

One deliberate difference from upstream: after `MsgFindIntersect` the first
`MsgRequestNext` is answered `MsgRollBackward` to the intersection, as a
real node's follower answers (`chainSyncServerForFollower`,
`MiniProtocol/ChainSync/Server.hs:98-157`), where upstream's PeerSimulator
rolls forward at once (`handlerFindIntersection`,
`PeerSimulator/Handlers.hs:73-89`). The victim then does what it does with a
real peer: it sets that peer's `csLatestSlot`, which the GDD reads, to the
intersection's slot (`ChainSync/Client.hs:1620`), and calls the CSJ
`jgOnRollBackward` (`Client.hs:1622`), which disengages an objector rolled
back below its bad point or a dynamo rolled back below its last jump
(`onRollBackward`, `ChainSync/Client/Jumping.hs:527-539`). A jumper's
rollback after an accepted jump is to the jump point itself, so it is
untouched. No scenario here has an objector yet; one that does must expect
this.

Scenario files are TOML in `infra/devnet/scenarios/m7.0.16b/`. Each header
gives the `block_chain.py` arguments that forge its chains and the Haskell
source of every timing:

| Scenario | Chains (`block_chain.py --out OUT --slots 2000 ...`) | Haskell's expected answer |
|---|---|---|
| `staller` | `--fork branch:1000:1:1000 --end-margin 30` | the staller dropped with `ExceededTimeLimit` (10 s in `StNext CanAwait`); the honest tip selected |
| `slow_server` | `--end-margin 30` | the 1-header-per-8-s peer dropped with `EmptyBucket` about 200 s into Syncing (default bucket: 100 000 tokens, 500/s) |
| `slow_server_tuned` | `--end-margin 30` | `EmptyBucket` about 8 s into Syncing (`BucketCapacity` 40, `BucketRate` 5) |
| `sparse_fork` | `--fork sparse:1000:1:1000 --end-margin 30` | the sparse peer dropped with `DensityTooLow` (or `CandidateTooSparse`); the honest tip selected |
| `csj` | `--end-margin 30`, with `--slots 20000` (about 1000 headers, so the bound's 100 of slack is a tenth of the chain) | three honest peers: a dynamo, accepted jumps (`CSJJumpSize` 100), honest downloads within upstream's bound (`min_end_s` 240 is a guess until a run measures the victim's fetch speed) |
| `historicity` | `--system-start-ago 140000 --allow-historic` | the stale peer (blocks 0-5, inside the 300-slot forecast range from Origin, so its `MsgAwaitReply` is judged at once) dropped with `HistoricityError` |

Forge the chains, then run one scenario, both in the toolbox image with no
network (heavy jobs belong on the devnet host; take the devnet lock as for
any run):

```bash
OUT=$PWD/scn-chains RUNS=$PWD/scn-runs; mkdir -p "$OUT" "$RUNS"
docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$PWD/infra/devnet/scripts:/scripts:ro" -v "$OUT:/out" \
  vibe-devnet-init:11.2.4 python3 /scripts/block_chain.py --out /out \
  --slots 2000 --fork branch:1000:1:1000 --end-margin 30
docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp -e PYTHONPATH=/src \
  -v "$PWD/packages/vibe-tools/src:/src:ro" -v "$PWD/infra/devnet/scenarios:/scenarios:ro" \
  -v "$OUT:/chains:ro" -v "$RUNS:/runs" \
  vibe-devnet-init:11.2.4 python3 -m vibe.tools.devnet.injector run-scenario \
  --chains /chains --scenario /scenarios/m7.0.16b/staller.toml --out /runs
```

`check-scenario --scenario FILE --chains DIR` prints the resolved schedule
and the preflight (exit 2 when a premise fails, e.g. a fork that is not
sparse enough, a tip not yet past the historicity cutoff, a stale peer's
header past the forecast range from Origin, or chains already too old for a
scenario that is not about historicity) without starting anything. A
scenario with CSJ on is refused unless its jump (`CSJJumpSize`, default
4320 slots) fits in the chain's 3k/f forecast range
(`Node/Genesis.hs:177-182`). The peers listen on `--port` (default 3101) and up, the victim on
the next port; its topology is one local-root group naming every peer port,
`trustable`, with `hotValency` = `warmValency` = `valency` = the peer
count, no public roots and `useLedgerAfterSlot: -1`; its configuration adds
`ConsensusMode: GenesisMode`, the scenario's `LowLevelGenesisOptions`,
`PeerSharing: false` (so a node whose peers are all trustable local roots
counts as trusted) and Debug traces for `Consensus.GDD`, `Consensus.CSJ`,
`ChainSync.Client` and `ChainDB.AddBlockEvent.ChainSelectionLoEDebug`, in
the config file's own dialect.

Output in `RUNS/<scenario>/`: `run.json` (ports, the run clock's start,
the expected tip, the final `query tip`, each peer's counters and the
disconnects the victim made), `peers/<peer>.events.jsonl` (every handshake,
intersection, header, silence, `MsgAwaitReply`, rollback and fetch),
`victim/` (config, topology, database), `victim.log` and `result.json`
(per peer: expected and observed disconnect, the exception names the victim
traced for it and in which namespaces; the GSM transitions, GDD
disconnections, LoE debug count, CSJ checks and the final tip; `genesis`,
the GSM state at each adversary's drop and the LoE lines; `options`, per
`LowLevelGenesisOptions` switch, what was set and what the log shows).
Exit 0 pass, 1 fail, 2 void. Void means the run did not test its claim,
and it wins over any peer's fail:

* a failed preflight: a premise the chains do not meet, or chains so old
  that some tip a peer may idle at would pass the 133 200 s historicity
  cutoff before the run ends (every scenario but `historicity`), so an
  honest peer could be dropped over `HistoricityError`;
* the victim exited before the run stopped it, or wrote no trace line;
* Genesis was not judging: the GSM was not in Syncing at an adversary's
  drop (PreSyncing or Syncing for `HistoricityError`, which is judged in
  both, `HistoricityCheck.hs:153-160`), or never reached Syncing in a
  scenario without adversaries, or went CaughtUp before `judge_by_s`; or,
  with `EnableLoEAndGDD` on, no `ChainSelectionLoEDebug` line renders an
  LoE fragment (a PraosMode victim renders `"LoE is disabled"`,
  `Tracing/ChainDB.hs:795-808`);
* the log contradicts a switch: CSJ-only lines (`Consensus.CSJ`,
  `ChainSync.Client.OfferJump`/`JumpResult`, `Consensus.DevotedBlockFetch`)
  with `EnableCSJ = false`; `Consensus.GDD` lines or an LoE fragment with
  `EnableLoEAndGDD = false`; an `EmptyBucket` with `EnableLoP = false`.
  `GaveLoPToken` is traced whether the bucket is on or not
  (`ChainSync/Client.hs:1986-1994`), so the LoP has no other evidence. This
  record is how the first runs answer whether 11.2.4 honours the
  envelope's `Configuration.Consensus.LowLevelGenesisOptions` key (Q7);
* an adversary that was never asked for headers (a handshake, then no
  `MsgFindIntersect` or `MsgRequestNext`), or one dropped with no expected
  reason in the trace lines of its first drop (where 11.2.4 traces each
  reason is to be measured). A reason only counts for the first drop: an
  exception no later than 1 s after that close and before the peer's next
  connection. Adversaries are not reconnected by default (`reconnect`), as
  upstream's stay gone once killed. An expected `ExceededTimeLimit` may be
  pinned to a protocol and state (`protocol = "ChainSync"`, `state =
  "SingNext SingCanAwait"` for the staller, `TimeLimits.hs:63-64`): one in
  another protocol is another reason, a fail.

A tool error (a scenario or chain that does not load, a crash of the
runner) is void too, with the error in `run.json` and `result.json`.
`judge-scenario --run RUNS/<scenario> --scenario FILE` re-judges a saved
run offline.

## Node-to-client differential and sync measurement (M7.8.9)

Two battery steps of the M7.8.9 live check (Plane VNODE-573), both in the
`tx-submit` service (profile `submit`: the devnet-init image's python3 and
cardano-cli 11.2.4, every node's socket read-only at
`/sockets/<service>/node.socket`), driven by `scripts/submit_to_vibe.py`.

```bash
# The differential on a fresh devnet (builds this commit's vibe image: long slot):
infra/devnet/devnet-run --purpose "M7.8.9 submit to vibe" --duration 1h --exclusive \
    -- infra/devnet/scripts/battery.sh infra/devnet/batteries/m789-submit.toml
# The step's command and settings, without docker:
SUBMIT_DRY_RUN=1 infra/devnet/scripts/battery_steps/submit_to_vibe.sh
```

**`battery_steps/submit_to_vibe.sh`** (state-changing; a stable interface
other batteries call). It waits until the vibe service's tip is the Haskell
node's, builds the cases from one funded genesis key, and sends each
transaction as raw `MsgSubmitTx` bytes (`NodeToClientV_23`, one connection a
transaction, as `ledger-oracle/scripts/n2c_submit.py`) to the Haskell node and
then to vibe. Per transaction it records both verdicts (`MsgAcceptTx`,
`MsgRejectTx` with the `ApplyTxErr` hex, the connection closed, no answer),
and both mempools over LocalTxMonitor before and after (`MsgAcquired` slot,
`MsgReplyGetSizes`, `MsgReplyHasTx`). The Haskell node is the oracle, and
only an answer counts (`MsgAcceptTx`, `MsgRejectTx`, the connection closed):
a case where it gave no answer (`error`, `timeout`, `unexpected`,
`handshake_refused`) or its LocalTxMonitor failed after the submission is
**void** (`void_cases`), whatever vibe did, so the same transport failure on
both sides is never agreement. On every other case vibe must give the same
verdict, the same reject bytes and the same mempool after the submission
(capacity, size, count and `MsgReplyHasTx`); a vibe transport or
LocalTxMonitor failure is a mismatch (`verdict_mismatches`,
`mempool_mismatches`). A pair of rejects that differ while a mempool changed
slot is sent again (`SUBMIT_RETRIES`): a reject changes no mempool, and
`expired-ttl`'s error names the slot. Two mempool snapshots that differ and
name different slots (a block reached one node first) are asked again, up to
`SUBMIT_RETRIES` times, before they are compared.

| Setting | Default | Meaning |
|---|---|---|
| `SUBMIT_VIBE` | `vibe-relay` | the vibe service (`vibe-relay`, `vibe-node`, `vibe-uv-standin`); an earlier step starts it |
| `SUBMIT_HASKELL` | `haskell-node-1` | the Haskell node compared with |
| `SUBMIT_KEY` | `3` | pay from `utxo-keys/utxo<N>` (`tx_load.sh` pays from 1 and 2) |
| `SUBMIT_CASES` | `all` | or a comma-separated subset |
| `SUBMIT_RETRIES` | `5` | sends of a reject pair that raced a tip change |
| `SUBMIT_SYNC_TIMEOUT_S` | `600` | the wait for vibe to reach the Haskell tip |

The cases: `fanout`, `valid`, `valid-chained` (spends a mempool output),
`sig-63`, `sig-65`, `sig-flip`, `vkey-31`, `dup-witness`, `trailing-bytes`
(one byte after the transaction inside tag 24), `expired-ttl`,
`wrong-network`, `double-spend` (an input a mempool transaction spends),
`resubmit`, `unregistered-drep` (a stake registration and a vote delegation
to a DRep nobody registered: `DelegateeDRepNotRegisteredDELEG`,
cardano-ledger Conway/Rules/Deleg.hs:223-229) and `valid-after`. Output:
`submit.log` (`SUBMIT` lines), `submit.json` (the verdict table) and
`summary.json`. The exit rule, the worse wins: 1 fail if, on any case the
Haskell node answered, vibe's verdict, a reject's bytes or vibe's mempool
answer differs (or the transactions could not be built); else 2 void if any
case is void, a service is not running or vibe never reached the tip; else 0
pass.

**`battery_steps/sync_measure.sh`** (state-changing, `starts` the vibe
service; `vibe.tools.devnet.sync_measure` on the host). After a step that grew
the chain (`tx_load.sh`), it starts the vibe service on its empty volume,
polls both nodes' tips over N2N every second and vibe's mempool sizes every
fifth, runs the m7.0.13 sampler on both nodes (cgroup `memory.current`,
`VmRSS`), and sends a payment chain to the Haskell node with each payment's
bytes mirrored to vibe, so vibe's mempool holds what the next block takes.
Catch-up is the first poll with vibe at the Haskell tip; `MEASURE_STEADY_S`
more seconds follow. `measure.json` has blocks a second over the catch-up
(from the container start and from vibe's first block), the epochs crossed,
the steady window's lag, memory per window and vibe's largest mempool.
`batteries/m789-sync.toml` (on a tree with M7.0.6c's `tx_load.sh`) runs it
after 30 minutes of `tx_load.sh`. Results: `results/m7.8.9/`.

## Stall-rate soak (`stall_soak.sh`, M7.0.6d)

`scripts/stall_soak.sh` (VNODE-809) runs only the two Haskell producers, pool 3
offline, for `SOAK_SECONDS` and records every halt and stall from their own
traces (`vibe.tools.devnet.stall`, the host's python3). Each devnet is a
compose sub-project `$PROJECT-s<n>` with a fresh environment. After a halt the
soak records it, stops that devnet and starts the next one, so a hold keeps
measuring. Hold the long slot for at most 3 h a run and split longer
measurements:

```bash
infra/devnet/devnet-run --purpose "stall soak" --duration 3h \
    -- env SOAK_SECONDS=10500 infra/devnet/scripts/stall_soak.sh
# The named profile P2:
infra/devnet/devnet-run --purpose "stall soak P2" --duration 3h --profile conway-k10 \
    -- env SOAK_SECONDS=10500 infra/devnet/scripts/stall_soak.sh
# Another candidate, as scratch parameters only:
infra/devnet/devnet-run --purpose "stall soak" --duration 3h \
    -- env SOAK_SECONDS=10500 DEVNET_INIT_ARGS='--security-param 20 --active-slots-coeff 0.2' \
    infra/devnet/scripts/stall_soak.sh
# The deterministic check: pause both producers right after a shared block at
# t, unpause at t+D (one fresh devnet per D):
infra/devnet/devnet-run --purpose "stall pause check" --duration 1h \
    -- env SOAK_SECONDS=3300 STALL_ARGS='--pause 150,150,150,320,320,320' \
    infra/devnet/scripts/stall_soak.sh
```

What a halt looks like, at the pins (the module docstring has the citations):
the forecast reaches slots t+1 to t+L only, with L = ceiling(3k/f); from t+L+1
each producer traces `Forge.Loop.NoLedgerView` once per checked slot up to the
HFC horizon B, the first epoch boundary at or after t+L+1. That is at most
B - (t+L+1) lines, fewer if slots were skipped. After B comes
`BlockchainTime.CurrentSlotUnknown` every 60 s. The soak tells a halt from a
recovered stall by the producers' tips (equal and frozen, and the wall clock
past t+L+1), not by CurrentSlotUnknown alone: a partition side that outlasts
B logs it too and can still recover.

Per devnet the record has: check coverage per producer and the runs of slots
no producer checked (`StartLeadershipCheck`), the leader slots (`NodeIsLeader`)
against φ = 1 - (1-f)^(1/3) per producer and the fitted p over the slots both
evaluated, the leader-gap and chain-gap counts at 50 to 300 slots, orphaned
forges, every NoLedgerView burst (first and last slot, count, how it ended),
and the halt (tip slot, block, epoch, time since genesis, B, the NoLedgerView
count per producer, checks in (t, t+L]). `summary.json` combines the devnets:
halts per hour with an exact Poisson interval, the halt rate fitted from p̂
(Wilson interval), and the gap counts against the model at the nominal and
the fitted p. Output is under `$DEVNET_LOG_DIR/$PROJECT.stall/` (see the
script header). `python3 -m vibe.tools.devnet.stall analyze LOG...` runs the
same analysis over a kept compose log, with the `conway` values unless it is
given the run's `--devnet-json` (or `--k`, `--f`, `--slot-length`,
`--epoch-length`): a `conway-k10` log needs one or the other.

**Measured (2026-12-30, commit `d48239d3`; `results/m7.0.6d/`).** Two 2.83 h
holds per profile, the two Haskell producers only. The horizon comes from
`ledgerViewForecastAt` (ouroboros-consensus-cardano
`Shelley/Ledger/SupportsProtocol.hs:100-127`: the view is forecast to
`stabilityWindow` slots past the tip, an exclusive bound), and a slot past it
is skipped with `TraceNoLedgerView` (`getLedgerView`,
ouroboros-consensus-diffusion `NodeKernel/Forge.hs:327-356`).

| | `conway` (k = 5, f = 0.05) | `conway-k10` (k = 10, f = 0.1) |
|---|---|---|
| 3k/f, 4k/f, epoch | 300, 400, 500 slots (50 s) | 300, 400, 500 slots (50 s) |
| devnet hours, blocks | 5.66 h, 7,034 | 5.66 h, 13,958 |
| p (a slot has a leader), model | 0.0336 | 0.0678 |
| p measured (95 %) | 0.0345 (0.0337 to 0.0353) | 0.0685 (0.0674 to 0.0696) |
| halt rate, model | 4.2e-2 / h | 1.7e-6 / h |
| halt rate at the measured p (95 %) | 3.29e-2 / h (2.62e-2 to 4.10e-2) | 1.40e-6 / h (1.00e-6 to 1.95e-6) |
| halts seen | 0 (0 to 0.65 / h) | 0 (0 to 0.65 / h) |
| leader gaps of 200+ slots, seen vs model | 7 vs 6.2 | 0 vs 0.01 |

Coverage was 1.0 on every producer (no unchecked slot), and the gap counts
follow the model at every length. The pause check on `conway` (D = 150 three
times, D = 320 three times) recovered at D ≤ L and halted at D > L each time,
and the two kept-log halts of earlier runs traced exactly the predicted
`NoLedgerView` count. The halt-rate re-measure of the VNODE-806 baseline on
`conway-k10` is a separate follow-up.

## Files

| Path | What it is |
|---|---|
| `docker-compose.yml` | `devnet-init`, `haskell-node-1`, `haskell-node-2`, `vibe-node` (profile `vibe`), `devnet-tests` (profile `tests`), `vibe-uv-standin` (profile `standin`, the `uv run` wrapper shape for the memory sampler's proof; a keyless relay on port 3001), `tipmon` (profile `monitor`, the tip monitor), `vibe-relay` (profile `vibe-relay`, the keyless vibe-node for the kill cycles), `gov-runner` (profile `governance`, the m7.5.8 governance runner), `tx-submit` (profile `submit`, the M7.8.9 node-to-client runner), `probe` (profile `probe`) |
| `Dockerfile.init` | the toolbox image plus `python3`, for `init_env.py` and the probe |
| `Dockerfile.vibe-node` | the vibe-node image (pinned base images; the entrypoint runs the venv's python directly) and the `devnet-tests` stage |
| `devnet-run`, `lib/host-run.sh` | the lock wrapper (local half and host half) |
| `devnet.local.env.example` | template for the gitignored host settings |
| `scripts/init_env.py` | `create-env` plus the profile patches and topology rewrite; `--ledgerdb-snapshots INTERVAL[,RATE_LIMIT]` writes a LedgerDB snapshot policy |
| `scripts/smoke.sh` | the acceptance smoke check |
| `scripts/battery.sh`, `batteries/`, `scripts/battery_steps/` | the battery runner (`vibe.tools.devnet.battery` on the host), the battery manifests and the step drivers (see "Battery runner") |
| `results/battery-smoke/` | the smoke battery's records (no host details) |
| `batteries/c2.toml` | the C2 rehearsal battery (M7.0.6c) |
| `results/m7.0.6c/` | one devnet run of the kill-cycle adapter and the tx-load step (the rehearsal's `c2-rest` battery, 2026-12-30; no host details) |
| `scripts/tx_load.py` | the payment load `battery_steps/tx_load.sh` runs in `gov-runner` |
| `scripts/submit_to_vibe.py`, `battery_steps/submit_to_vibe.sh`, `battery_steps/sync_measure.sh`, `batteries/m789-submit.toml` | the M7.8.9 node-to-client differential and sync measurement (see "Node-to-client differential and sync measurement") |
| `scripts/era_trigger_smoke.sh` | the era-trigger smoke: the two Haskell nodes start in Babbage and cross a `TestConwayHardForkAtEpoch` trigger (see "Era triggers") |
| `scripts/chaindb_capture.sh`, `scripts/chaindb_capture.py` | the M7.0.11c capture: both Haskell nodes under a transaction load, three short partitions, each node's chain at each split and heal over node-to-client chain-sync, both stopped ChainDBs and db-analyser snapshots along node 1's ImmutableDB (see "ChainDB capture") |
| `injector/docker-compose.injector.yml`, `scripts/battery_steps/injector.sh` | the prepared-chain injector (M7.3.8, M7.3.8c, M7.3.8h, M7.3.8i, M7.3.9b(b), M7.3.13c; `vibe.tools.devnet.injector`): its one-off containers (Haskell and vibe victims) and its battery step (see "Prepared-chain injector"); `batteries/injector.toml`, `batteries/injector-m738h.toml` (M7.3.8h's three cases), `batteries/injector-live.toml` (the live cases) |
| `results/m7.3.8-injector/` | the injector's first run: summary, marks and per-case results (no host details) |
| `results/m7.3.8c-injector/` | the injector's two-victim smoke (36 cases): merged summary, marks, per-run record, image IDs and per-case results of both victims (no host details) |
| `scripts/sdu_pcap.sh` | the M7.7.2 part 1 SDU pcap: a passive tcpdump sidecar beside the N2N soak and its `pcap_sdus.py` judge (see "SDU pcap"); with `JUDGE=mp4`, the M7.7.6 NET-18 capture beside the tx load and its `pcap_mp4.py` judge |
| `scripts/n2c_bad_prefix.sh` | the M7.8.2b / M7.8.10 protocol-6 N2C bad-prefix differential, both halves (`infra/ledger-oracle/scripts/n2c_bad_prefix.py`; see "The N2C bad-prefix differential") |
| `scripts/peer_sharing_capture.sh`, `scripts/peer_sharing_devnet.py`, `peer-sharing/docker-compose.peer-sharing.yml` | the M7.7.5 peer-sharing check: vibe-relay recreated with IP-literal roots, the keyless `PeerSharing: true` relay `haskell-psrelay`, the capture and the octet check (see "Peer sharing") |
| `scripts/hardfork_pv11.sh`, `scripts/hardfork_pv11_store.py` | the M7.0.12 PV 10 to 11 `HardForkInitiation` scenario and its ledger store step |
| `scripts/probe_header_pv.py` | a stdlib N2N client that records header protocol versions |
| `scripts/n2c_c1_cases.py` | the M7.8.1e C1 N2C cases against a running vibe-relay (see "The C1 N2C cases") |
| `scripts/probe_tip.py` | a stdlib N2N client that prints each node's tip (chain-sync `FindIntersect`) |
| `scripts/killcycle.sh` | the M7.2.6 kill cycles (`vibe.tools.devnet.killcycle` on the host, `vibe.tools.devnet.killcheck` in the vibe image) and, with `MODE=power-loss`, the m7.0.14 power-loss cycles (`vibe.tools.oracle.chaos`) |
| `chaos/` | the power-loss lane: the LazyFS image (two targets), `lazyfs-run`, `lazyfs-ctl`, the compose override with `haskell-relay` (see `chaos/README.md`) |
| `results/m7.0.14/` | recorded power-loss runs (no host details) |
| `scripts/run_devnet_tests.sh` | runs `tests/integration/devnet` against `haskell-node-1`, sampling its query answers into the dump volume |
| `scripts/run_f_one.sh` | the M7.3.6 check on an `activeSlotsCoeff = 1` devnet with vibe-node as pool 3 |
| `scripts/run_tcp_tests.sh` | the `tcp`-marked tests (real localhost sockets, deselected everywhere else) in the `devnet-tests` image, in the short slot with `--require-image-commit`, after a long-slot build of the same commit (m7.0.15b; first run 2026-12-28 at `b2e2fc50`: 8 of 8 passed; see `docs/reference/testing.md`, "The tcp lane") |
| `scripts/sample_haskell_queries.sh` | one sample of `query tip`, `protocol-state` and `era-history`, run inside `haskell-node-1` |
| `scripts/stall_soak.sh` | the M7.0.6d stall-rate soak of the Haskell-only devnet (`vibe.tools.devnet.stall` on the host; see "Stall-rate soak") |
| `scripts/memsoak.sh` | memory soak with the m7.0.13 sampler (`vibe.tools.oracle.memsampler`, run on the host) and the tip monitor; see `docs/development/preview-sync-benchmark.md` |
| `scripts/tipmon-check.sh` | the tip monitor's verification phases (control, partition, stop-vibe, freeze) and the m7.0.7b acceptance checks |
| `scripts/scenario.sh`, `scenarios/docker-compose.scenarios.yml` | the m7.0.12 devnet scenarios (`vibe.tools.oracle.scenarios`, run on the host) and their per-link networks plus the Haskell control subject `haskell-subject` |
| `results/m7.0.12/` | recorded scenario reports (no host details) |
| `scripts/tipmon-capture.sh` | records the chain-sync follower's transcripts from the devnet's nodes and smokes the monitor (m7.0.7b) |
| `results/m7.0.7/` | recorded tip-monitor summaries from the devnet (no host details) |
| `scripts/cost_model_governance.{sh,py}`, `scripts/freeze_cost_model_governance.py` | the m7.5.8 (PLU-9) run: a PV 11 hard fork and a `costModels` `ParameterChange` through Conway governance, with minting scripts before and after, printed as `GOVREC` lines; the freezer writes them to `tests/conformance/vectors/plutus/cost-model-governance/` |

## Troubleshooting

- **A node exits at start-up.** Check `docker compose ... logs haskell-node-1`. A
  genesis hash mismatch means `configuration.yaml` and the genesis files come
  from different runs; run `down -v` and start again.
- **No blocks.** The genesis `systemStart` is a few seconds after generation,
  and nodes forge from then on. At the default active slot coefficient of 0.05,
  with two of three pools running, expect a block about every 3 s.
- **The chain stops at some slot and vibe-node's log shows `With label "Cardano", Could not obtain ledger view for slot N`** (`TraceNoLedgerView`, with Haskell's `forHuman` text).
  No block was forged for 3k/f slots (the forecast horizon); see Profiles.
  Start again (`down -v`).
- **`devnet-run` waits.** Another run holds the lock; its `HOLDER` line says
  whose run it is and how long it expects to take.
