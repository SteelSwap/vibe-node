# Scheduled-injector scenarios: Haskell 11.2.4's answers (M7.0.16b, T10)

The six scenarios of `infra/devnet/scenarios/m7.0.16b/` (VNODE-802), each
forged and run once against a fresh Haskell 11.2.4 victim in GenesisMode on the
devnet host, on 2026-12-31. The runs were made at commit `b56124969416`, in two
short-slot jobs. They are Haskell's answers only, frozen as T10. Running the
same scenarios against a vibe victim is T11, a follow-up on VNODE-783.

| Directory | What it tests | Haskell's answer, measured | Expected (cited in the scenario file) |
|---|---|---|---|
| `staller` | an adversary that serves headers to its fork point, then stalls | dropped at 10.01 s: `ExceededTimeLimit (ChainSync) ServerHasAgency (SingNext SingCanAwait)`; honest tip #107 selected | the 10 s CanAwait `shortWait` (Limits.hs:111-112, TimeLimits.hs:63-64) |
| `sparse_fork` | a fork forged by one pool of three, shown past the Genesis window | dropped at 5.01 s: `DensityTooLow`; honest tip #88 selected | the GDD (Genesis/Governor.hs:377-500) |
| `historicity` | a peer whose tip is 139 990 s old | dropped at 0.011 s: `HistoricityError` | the 133 200 s cutoff (Node/Genesis.hs:148-151, HistoricityCheck.hs:153-180) |
| `slow_server_tuned` | one header every 6 s against a 40-token bucket leaking 5/s | dropped at 8.01 s into Syncing: `EmptyBucket`; honest tip #100 selected | 40 / 5 = 8 s (ChainSync/Client.hs:489) |
| `slow_server` | one header every 8 s against the LoP defaults (100 000 tokens, 500/s) | dropped at 200.06 s: `EmptyBucket`, after 25 headers; honest tip #91 selected | about 200 s, before the 26th header (Node/Genesis.hs:174-175; the LoP test's formula) |
| `csj` | three honest peers with `CSJJumpSize = 100` | one dynamo, 236 jump instructions, 420 accepted jumps; 1 055 headers downloaded, 1 055 distinct; honest tip #1061 selected | CSJ.hs:135-241 |

Every run's verdict is `pass`. Each peer was dropped, or kept, as its scenario
expects, for one of the expected reasons, while the GSM was Syncing (or
PreSyncing, for `HistoricityError`). The expected tip was selected.

In the smoke an hour earlier, `sparse_fork` was dropped at 3.0 s with
`CandidateTooSparse` rather than `DensityTooLow`. Both are expected reasons for
that scenario, and both drop the sparse peer and select the honest chain. Which
of the two fires first depends on timing.

**The low-level Genesis options are honoured.** 11.2.4 reads
`LowLevelGenesisOptions` from this configuration envelope; measured from these
traces:
- `EnableCSJ = false` gives no `Consensus.CSJ` line;
- `EnableLoP = false` gives no `EmptyBucket`;
- the tuned bucket empties at 40 / 5 = 8 s, where the defaults would take 200 s;
- the jump targets are about 100 slots apart (slots 98, 196, 287, ...).

Each run's `result.json` records this as `observed.options`.

## Layout

Each directory holds one scenario:

| File | Contents |
|---|---|
| `chains.json` | the forge's record (`infra/devnet/scripts/block_chain.py`, fresh-chain mode): its arguments, each chain's pools, tip, fork point and hashes, the restamped start times, the genesis hashes, the stake distribution and the tool binaries' SHA-256s and versions |
| `env/` | the forged chains' genesis files and node configuration |
| `forge.log`, `run.log` | the forge's and the injector's output |
| `run/run.json` | the run: the clock, ports, peers and schedule |
| `run/peers/*.events.jsonl` | each injector peer's events as served |
| `run/victim/` | the victim's configuration and topology (every peer a trustable local root) |
| `run/victim.log.gz` | the victim's trace log, gzipped |
| `run/result.json` | the judge's verdict |

The chain databases and the pools' keys are not committed. `runs.json` lists
each run's forge arguments, times and drops, and the images.

## Images

- **Victim:** `vibe-node/haskell-oracle:11.2.4`,
  `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38`,
  the pinned oracle.
- **Forge and injector:** `vibe-devnet-init:11.2.4`,
  `sha256:a7d8d3ec3bdee020dab6c6d16961e45d9e23c55a4be687f4459282f968c9fd8a` (amd64).
  - Its first three layers are the oracle's.
  - Its fourth is the release's `/opt/cardano-node`:
    - `cardano-node` 11.2.4 and `cardano-cli` 11.7.0.0, both at git rev `206291115de9cc2c6661827e60748468062f421b`;
    - `db-synthesizer` and `db-analyser`, with SHA-256s in `chains.json`;
    - a `cardano-testnet` that reports `cardano-node 11.4.0` with git rev `0000…`.
  - Its fifth holds the image's own `/opt/devnet` scripts, unused here: both the
    forge and the injector ran this commit's `infra/devnet/scripts` and
    `packages/vibe-tools/src`, mounted read-only.

  It is pinned in the table in `infra/devnet/README.md`.

## The evidence gate

`packages/vibe-tools/tests/devnet/test_scenario_results.py` reads these files,
not a fresh run. It checks three things:
- every scenario file has a frozen run;
- each run re-judges, with the judge at the test's commit, to exactly its
  committed `result.json`, whose verdict is `pass`;
- the committed genesis files hash to what `chains.json` and the configuration
  record, and their start times agree.

## Reproduce

```bash
# on the devnet host, from a checkout of the commit, for each scenario <n> with its forge arguments (runs.json):
docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$PWD/infra/devnet/scripts:/scripts:ro" -v "$OUT/<n>/chains:/out" vibe-devnet-init:11.2.4 \
  python3 /scripts/block_chain.py --out /out <forge arguments>
docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp -e PYTHONPATH=/src \
  -v "$PWD/packages/vibe-tools/src:/src:ro" -v "$PWD/infra/devnet/scenarios:/scenarios:ro" \
  -v "$OUT/<n>/chains:/chains:ro" -v "$OUT/<n>/runs:/runs" vibe-devnet-init:11.2.4 \
  python3 -m vibe.tools.devnet.injector run-scenario \
  --chains /chains --scenario /scenarios/m7.0.16b/<n>.toml --out /runs
```

Run them through `infra/devnet/devnet-run --slot short`. A fresh run forges
fresh chains with a new `systemStart`, so the hashes and times differ.
Haskell's answers (the drops, their reasons and the selected tips) are what
must reproduce.
