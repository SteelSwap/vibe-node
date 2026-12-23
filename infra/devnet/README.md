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
0.1 s, active slot coefficient 0.05, and security parameter k = 5 in both the
Shelley and the Byron genesis (measured on the 11.2.4 binary; `init_env.py`
records it as `security_param` in `devnet.json`). Left as it is, that output is a Dijkstra
(protocol version 12) chain from epoch 0. Two of the profiles patch it back to
Conway, the era the node is being repaired to (`scripts/init_env.py`).

| Profile | Patches | Header protocol version | Use |
|---|---|---|---|
| `conway` (default) | drop `TestDijkstraHardForkAtEpoch` and the Dijkstra genesis; `ExperimentalHardForksEnabled: false`; Shelley genesis `protocolVersion` 10.0 (hash recomputed) | 11.6, like preview and mainnet nodes | repair verification; the claim run |
| `conway-experimental` | drop `TestDijkstraHardForkAtEpoch` only (11.2.4 requires the Dijkstra genesis whenever experimental hard forks are on); `ExperimentalHardForksEnabled: true`; Shelley genesis `protocolVersion` 10.0 | 12.0 on a Conway ledger | vibe's handling of the experimental flag |
| `testnet-default` | none | 12.0 (Dijkstra) | informational: what the next upgrade needs |

With k = 5 the Praos windows fit inside the 500-slot epoch at every useful
active slot coefficient: the randomness stabilisation window is 4k/f slots in
Conway (400 at f = 0.05, 100 at 0.2, 40 at 0.5) and the stability window
(the forecast horizon and the HFC safe zone) is 3k/f (300, 75, 30). The
candidate nonce therefore freezes inside each epoch, as on mainnet. The
flip side is a short forecast horizon: if no block is forged for 3k/f slots,
every node stops forging (`Forge.Loop.NoLedgerView`) and the chain halts for
good. With two of the three pools forging that is about a 1 in 300 chance over
a 5-minute run at f = 0.5, and negligible at 0.2; a single pool alone halts
within minutes.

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

## Files

| Path | What it is |
|---|---|
| `docker-compose.yml` | `devnet-init`, `haskell-node-1`, `haskell-node-2`, `vibe-node` (profile `vibe`), `devnet-tests` (profile `tests`), `vibe-uv-standin` (profile `standin`, the `uv run` wrapper shape for the memory sampler's proof), `probe` (profile `probe`) |
| `Dockerfile.init` | the toolbox image plus `python3`, for `init_env.py` and the probe |
| `Dockerfile.vibe-node` | the vibe-node image (pinned base images; the entrypoint runs the venv's python directly) and the `devnet-tests` stage |
| `devnet-run`, `lib/host-run.sh` | the lock wrapper (local half and host half) |
| `devnet.local.env.example` | template for the gitignored host settings |
| `scripts/init_env.py` | `create-env` plus the profile patches and topology rewrite |
| `scripts/smoke.sh` | the acceptance smoke check |
| `scripts/probe_header_pv.py` | a stdlib N2N client that records header protocol versions |
| `scripts/run_devnet_tests.sh` | runs `tests/integration/devnet` against `haskell-node-1`, sampling its query answers into the dump volume |
| `scripts/sample_haskell_queries.sh` | one sample of `query tip`, `protocol-state` and `era-history`, run inside `haskell-node-1` |
| `scripts/memsoak.sh` | memory soak with the m7.0.13 sampler (`vibe.tools.oracle.memsampler`, run on the host); see `docs/development/preview-sync-benchmark.md` |
| `scripts/monitor-tips.py` | the old tip monitor; replaced by the oracle tip monitor (m7.0.7) |

## Troubleshooting

- **A node exits at start-up.** Check `docker compose ... logs haskell-node-1`. A
  genesis hash mismatch means `configuration.yaml` and the genesis files come
  from different runs; run `down -v` and start again.
- **No blocks.** The genesis `systemStart` is a few seconds after generation,
  and nodes forge from then on. At the default active slot coefficient of 0.05,
  with two of three pools running, expect a block about every 3 s.
- **The chain stops at some slot and the logs show `Forge.Loop.NoLedgerView`.**
  No block was forged for 3k/f slots (the forecast horizon); see Profiles.
  Start again (`down -v`).
- **`devnet-run` waits.** Another run holds the lock; its `HOLDER` line says
  whose run it is and how long it expects to take.
