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
VRF key as cardano-node does). Until m7.2.10 reads peers from `topology.json`,
the `VIBE_PEERS` variable in the compose file lists its outbound peers.
The `vibe-uv-standin` relay (profile `standin`) uses the same `run` flags
without keys, on its own `standin` volume.

## Profiles

All three profiles start from `cardano-testnet create-env --num-pool-nodes 3
--testnet-magic 42`, using the 11.2.4 defaults: epoch length 500 slots, slot length
0.1 s, active slot coefficient 0.05. Left as it is, that output is a Dijkstra
(protocol version 12) chain from epoch 0. Two of the profiles patch it back to
Conway, the era the node is being repaired to (`scripts/init_env.py`).

| Profile | Patches | Header protocol version | Use |
|---|---|---|---|
| `conway` (default) | drop `TestDijkstraHardForkAtEpoch` and the Dijkstra genesis; `ExperimentalHardForksEnabled: false`; Shelley genesis `protocolVersion` 10.0 (hash recomputed) | 11.6, like preview and mainnet nodes | repair verification; the claim run |
| `conway-experimental` | drop `TestDijkstraHardForkAtEpoch` only (11.2.4 requires the Dijkstra genesis whenever experimental hard forks are on); `ExperimentalHardForksEnabled: true`; Shelley genesis `protocolVersion` 10.0 | 12.0 on a Conway ledger | vibe's handling of the experimental flag |
| `testnet-default` | none | 12.0 (Dijkstra) | informational: what the next upgrade needs |

The header protocol version comes from the node, not the genesis.
`cardanoProtocolVersion` is 12.0 when `ExperimentalHardForksEnabled` is on and
11.6 otherwise (`cardano-node/src/Cardano/Node/Protocol/Cardano.hs:192-194`).

Every profile rewrites the topologies so that each node's local roots are the
other two compose services on port 3001.

## Project runs: `devnet-run` and the devnet lock

Inside the project, every devnet runs on one shared devnet host, one at a time,
through `infra/devnet/devnet-run`. It ships the committed tree of a git ref to
the host and runs a command there under an exclusive lock.

```bash
cp infra/devnet/devnet.local.env.example infra/devnet/devnet.local.env   # gitignored
$EDITOR infra/devnet/devnet.local.env        # VIBE_DEVNET_HOST, VIBE_DEVNET_SESSION

# The acceptance smoke check (the default command), on one profile:
infra/devnet/devnet-run --purpose "smoke after #NNN" --duration 25m --profile conway

# The live N2N tests (tests/integration/devnet):
infra/devnet/devnet-run --purpose "devnet tests" --duration 45m \
    -- infra/devnet/scripts/run_devnet_tests.sh

# A memory soak with the m7.0.13 sampler (current RSS, cgroup, docker stats):
infra/devnet/devnet-run --purpose "memory soak" --duration 1h \
    -- env SOAK_SECONDS=2700 infra/devnet/scripts/memsoak.sh
```

```mermaid
sequenceDiagram
    participant L as devnet-run (local)
    participant H as host-run.sh (devnet host)
    participant D as Docker
    L->>H: git archive REF | ssh (runs/<project>/)
    L->>H: ssh -tt host-run.sh
    H->>H: flock LOCK (busy: print HOLDER, join QUEUE, wait)
    H->>H: write HOLDER
    H->>D: remove stale vibe-devnet-* containers, volumes, networks
    H->>D: build vibe-node/haskell-oracle:11.2.4 (reproducible, cached); refuse unless the image ID is pinned
    H->>D: COMMAND (compose project vibe-devnet-<session>-<run-id>)
    H->>D: trap EXIT/INT/TERM/HUP: save logs, compose down -v
    H->>H: clear HOLDER, release LOCK
```

The lock follows the rework plan §1, "Devnet host and lock":

- The run holds `$VIBE_DEVNET_DIR/LOCK` with `flock` on its own file
  descriptor, so a run that crashes releases it.
- `HOLDER` names the current run: session, branch and commit, purpose, start
  time (UTC), expected duration and compose project.
- A run that finds the lock held prints `HOLDER`, appends itself to `QUEUE`
  and waits. `--no-wait` gives up instead (exit 75).
- On acquiring the lock, the run removes leftover `vibe-devnet-*` containers,
  volumes and networks. On exit, whatever the cause, it saves the compose logs
  to `$VIBE_DEVNET_DIR/logs/<project>.log`, tears down its compose project and
  removes any remaining `vibe-devnet-*` resources.
- It touches nothing else on the host: no prune, no sudo.

`VIBE_DEVNET_HOST` is the host's SSH target, and `VIBE_DEVNET_DIR` is the lock
directory there (default `$HOME/.vibe-devnet`). Both are read from the
environment or from `infra/devnet/devnet.local.env`, and neither is ever
committed.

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
The result is written to `$VIBE_DEVNET_DIR/logs/<project>.result.json`.

## The tip monitor (m7.0.7)

`vibe.tools.oracle.tipmon` measures acceptance criterion 7 ("agrees on tip
selection to within 2160 slots") on the devnet. It runs as the `tipmon`
service (profile `monitor`) on the toolbox image (`vibe-devnet-init`: python3
plus the 11.2.4 binaries), with `packages/vibe-tools/src` mounted read-only.
It needs only the Python standard library.

```mermaid
flowchart LR
    tm["tipmon<br/>every 1 s, all nodes at once"]
    tm -->|"cardano-cli query tip<br/>(N2C socket, node volume ro)"| h1["haskell-node-1"]
    tm -->|"cardano-cli query tip"| h2["haskell-node-2"]
    tm -->|"cardano-cli ping --mode tip<br/>(N2N chain-sync)"| v["vibe-uv-standin<br/>keyless relay"]
    tm --> out["samples.jsonl<br/>summary.json"]
```

- **Sampling.** Each Haskell node is read with `cardano-cli query tip` over
  its own socket. vibe-node is read with `cardano-cli ping --mode tip`, which
  sends chain-sync `MsgFindIntersect []` and reports the tip in the answer
  (`chainSyncClient`, `vendor/ouroboros-network/cardano-diffusion/ping/Cardano/Network/Ping.hs:790-826`).
  vibe is not read over N2C yet. Its handshake offers N2C versions 16-20
  (`vibe/cardano/network/handshake/codec.py:281-310`), and cardano-cli 11.2.4
  proposes only `NodeToClientV_23`. Once the N2C system lands V23 (m7.8.1),
  add `vibe-uv-standin=vibe:cli:<socket>` to `TIPMON_NODES`. Today ping gets
  no tip from vibe either: vibe's chain-sync server answers
  `MsgFindIntersect []` with `MsgIntersectFound` at Origin
  (`chain_follower.py:101-103`), where Haskell answers `MsgIntersectNotFound`,
  and ping then exits without printing (`Ping.hs:803-808`). Every vibe sample
  is therefore a `parse` failure until NET-9/LIVE-6 (m7.7.7) is fixed. Ping prints
  hashes without zero padding (`hexStr`, `Ping.hs:530-531`), so every tip is
  compared in that rendering, together with its slot and block number.
- **Agreement.** Each node keeps a history of the tips it reported, bounded to
  2160 slots below its own tip. In a round, two nodes agree when one's tip is
  in the other's history and their slots are at most 2160 apart. The history
  includes tips first seen up to 10 s after the round (`--grace`), so a node
  that is one block behind is not reported as diverging. A match is void
  when there is fork evidence: up to the round, the other node's latest
  report at the tip's block number is a different block (two blocks at one
  height are two chains). Without it, a short fork that resolves within the
  lookahead scores as agreement, because the losing node then reports the
  winner's tip; run B's partition had four such rounds. The rule sees sampled
  tips, not chains, so its error is one-sided: a burst of blocks that each
  node passes between samples can be a false divergence (one round in run B's
  2 h control). vibe is the node under test, so a vibe tip must also be
  vouched for: a Haskell node reported it (history or lookahead), or vibe is
  behind and reaches the Haskell tip after the round, within the lookahead.
  Without that, "the Haskell tip is in vibe's history" accepts any vibe tip,
  garbage included, ahead of the Haskell nodes or at an unseen old height
  (the m7.0.7 adversarial review). A ping tip with an empty hash but a
  non-zero slot or block, or a hash that cannot be 32 bytes, is a `parse`
  failure, not genesis. Round times come from a monotonic clock, so a
  wall-clock step cannot reorder the evidence. A false agreement still needs
  a fork the samples never show at one height: a node left on a tip its peer
  abandoned for a longer fork (the peer went X, then Y one block higher with
  a parent other than X), or a vibe block the Haskell nodes skipped between
  samples, on a short fork vibe leaves within the lookahead. Both are bounded
  by the 2160-slot window and the watchdog; exact ancestry needs a chain-sync
  follower (headers), not tips. The pairs are vibe against each
  Haskell node, and the two Haskell nodes against each other (the control). A
  round agrees for vibe only if vibe agrees with both Haskell nodes.
- **Fail closed.** A node that cannot be read is a failure, never agreement:
  `unreachable`, `timeout` (5 s, the watchdog's query timeout), `parse`, or
  `missing` (the monitor fell behind, or a node has no sample in a round).
  Tips that are both readable fail as `diverged` or `slot_distance`.
- **Stall watchdog.** Per node, a port of cardano-testnet's
  `chainStallWatchdog` (`vendor/cardano-node/cardano-testnet/src/Testnet/ChainWatchdog.hs:93-169`).
  The horizon is `chainForecastHorizon`: `ceiling (3k / f)` slots times the
  slot length (`:63-70`). The trip threshold is `chainStallTimeoutFromHorizon`,
  `max 60 (2 x horizon)` seconds (`:75-76`). The clock restarts only when the
  block number changes; failed queries keep it running. The genesis is read
  from `/env/shelley-genesis.json`. `create-env` sets k = 5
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
- **Output.** The `tipmon` volume holds `samples.jsonl` (one line per round,
  each node's tip or failure) and `summary.json`. The summary is rewritten
  every minute. Per pair, per class (`vibe`, `control`) and per hour it gives
  rounds, agreed, ratio, max slot distance and failures by kind. It also
  lists the divergence spans and the watchdog trips. `tipmon replay
  --samples ... --since T --until T` recomputes it for any time range.

`scripts/tipmon-check.sh` runs the monitor through phases on one devnet:
`control`, `partition` (haskell-node-2 leaves the compose network for a while,
an approximation of the m7.0.12 netem partition), `stop-vibe` and `freeze`
(both Haskell nodes paused until the watchdog must trip):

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

Each phase's summary (`phase-<name>.summary.json`), the whole run's summary
and the phase timestamps (`events.json`) are written to
`$VIBE_DEVNET_DIR/logs/<project>.tipmon/`. During the run the script copies
`samples.jsonl` and `summary.json` there every minute and appends each phase
boundary to `events.tsv` as it happens. A run that is cut short (a lost SSH
session ends it through `devnet-run`'s teardown) keeps its data up to the last
copy, and `tipmon replay` can still score the phases it completed. `scripts/memsoak.sh` runs the
monitor for the whole soak and puts its result in the soak report
(`tip_agreement`). The recorded results are in `results/m7.0.7/`.

## Files

| Path | What it is |
|---|---|
| `docker-compose.yml` | `devnet-init`, `haskell-node-1`, `haskell-node-2`, `vibe-node` (profile `vibe`), `devnet-tests` (profile `tests`), `vibe-uv-standin` (profile `standin`, the `uv run` wrapper shape for the memory sampler's proof; a keyless relay on port 3001), `tipmon` (profile `monitor`, the tip monitor), `probe` (profile `probe`) |
| `Dockerfile.init` | the toolbox image plus `python3`, for `init_env.py` and the probe |
| `Dockerfile.vibe-node` | the vibe-node image (pinned base images; the entrypoint runs the venv's python directly) and the `devnet-tests` stage |
| `devnet-run`, `lib/host-run.sh` | the lock wrapper (local half and host half) |
| `devnet.local.env.example` | template for the gitignored host settings |
| `scripts/init_env.py` | `create-env` plus the profile patches and topology rewrite |
| `scripts/smoke.sh` | the acceptance smoke check |
| `scripts/probe_header_pv.py` | a stdlib N2N client that records header protocol versions |
| `scripts/run_devnet_tests.sh` | runs `tests/integration/devnet` against `haskell-node-1` |
| `scripts/memsoak.sh` | memory soak with the m7.0.13 sampler (`vibe.tools.oracle.memsampler`, run on the host) and the tip monitor; see `docs/development/preview-sync-benchmark.md` |
| `scripts/tipmon-check.sh` | the tip monitor's verification phases (control, partition, stop-vibe, freeze) |
| `results/m7.0.7/` | recorded tip-monitor summaries from the devnet (no host details) |

## Troubleshooting

- **A node exits at start-up.** Check `docker compose ... logs haskell-node-1`. A
  genesis hash mismatch means `configuration.yaml` and the genesis files come
  from different runs; run `down -v` and start again.
- **No blocks.** The genesis `systemStart` is a few seconds after generation,
  and nodes forge from then on. At the default active slot coefficient of 0.05,
  with two of three pools running, expect a block about every 3 s.
- **`devnet-run` waits.** Another run holds the lock; its `HOLDER` line says
  whose run it is and how long it expects to take.
