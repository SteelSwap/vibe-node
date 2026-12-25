# Memory Measurement (criterion 6)

Acceptance criterion 6 says vibe-node must **match or beat the Haskell node in average memory usage across 10 days**. This page describes how we measure that: one external sampler, `vibe.tools.oracle.memsampler` (module m7.0.13), that reads the memory of the real node processes from the outside, the same way for vibe-node and for cardano-node, on the devnet and on the preview deployment.

!!! note "The measure (decided 2026-12-22)"
    Criterion 6 is judged on the **node container's total cgroup v2 `memory.current`, page cache included** (`cgroup_current_bytes` below), averaged over the 10 days and compared with the Haskell node's container. It is the strictest of the figures Pi might use: sqlite's page cache, any `mmap_size` mapping, and the page cache of the ledger store and of the snapshot files all count. `VmRSS`, `anon` and `file` are recorded as breakdowns, to explain the number, not to replace it.

## What is measured

Every 10 seconds, for each node, the sampler writes one JSON line:

| Field | Source | Notes |
|---|---|---|
| `vmrss_kb` | `VmRSS` in `/proc/<pid>/status` | **Current** resident set size of the node process. A breakdown, and the figure the node's own `Resources` trace reports. |
| `stat_rss_bytes` | field 24 (`rss`) of `/proc/<pid>/stat` × page size | How cardano-node computes the RSS it reports about itself (see the control below). Equal to `vmrss_kb × 1024`. cardano-node multiplies by a fixed 4096, not the page size, so its figure matches only on a 4 KiB-page host; `page_size` is recorded in every row. |
| `vmhwm_kb` | `VmHWM` in `/proc/<pid>/status` | Peak RSS. Recorded for information only: the criterion is about average usage, so a peak is never the comparison. |
| `cgroup_current_bytes` | cgroup v2 `memory.current` (v1 `memory.usage_in_bytes`) | The container's whole memory charge, page cache included. **The criterion-6 measure.** |
| `cgroup_anon_bytes` | `anon` in v2 `memory.stat` (v1 `total_rss`) | Anonymous memory: heap, stacks, arenas. |
| `cgroup_file_bytes`, `cgroup_inactive_file_bytes` | `file`, `inactive_file` (v1 `total_cache`, `total_inactive_file`) | Page cache. |
| `docker_mem_bytes` | usage minus inactive page cache | What `docker stats` shows as memory usage (the Docker CLI subtracts `inactive_file`). |
| `docker_stats_mem` | `docker stats --no-stream` | The text `docker stats` itself prints, recorded next to the computed value as a cross-check. |

Criterion 6 is judged on `cgroup_current_bytes`. Pi may also look at RSS or `docker stats`, so all three are recorded and summarised. `memsampler report` gives the mean, p50, p95 and max of `vmrss_kb`, `cgroup_current_bytes`, `cgroup_anon_bytes` and `docker_mem_bytes` per node, over the whole file or any `--since`/`--until` window. Percentiles are nearest-rank.

## Which process: the node, never a wrapper (LIVE-7)

The old metrics sidecar (`scripts/capture-metrics.py`, removed in m7.0.13) looked for a process whose command line contained `vibe.cardano.node`. The images started vibe-node with `uv run python -m vibe.cardano.node`, so the container's main process was the `uv` wrapper, whose command line also contains `vibe.cardano.node`, and the sidecar sampled the wrapper. The Haskell sampler (`haskell-metrics-loop.sh`, also removed) could not see the node's PID across containers at all.

```mermaid
flowchart LR
    subgraph container["container (vibe-uv-standin)"]
        uv["PID 1: uv run --frozen --no-sync<br/>python -m vibe.cardano.node<br/><i>wrapper: never sampled</i>"]
        py["python -m vibe.cardano.node<br/><b>the node: sampled</b>"]
        uv --> py
    end
    S["memsampler (host)"] -->|docker inspect: State.Pid| uv
    S -->|/proc scan: descendants,<br/>python + -m vibe.cardano.node| py
    S -->|/proc/pid/status, stat, cgroup| py
```

The sampler runs on the Docker host, outside the containers. For each node it takes the container's main process (`docker inspect`, `State.Pid`) and all its descendants, and picks:

- for cardano-node, the process whose executable is `cardano-node` and whose first argument is `run`;
- for vibe-node, a **Python interpreter** running `-m vibe.cardano.node` or the `vibe-node` console script. A `uv`, `sh` or other wrapper is never selected, whatever its command line says.

If two processes match, the topmost one is the node; two unrelated matches are an error rather than a guess. The PID is resolved again at every sample, so a restarted node is followed.

The images now start the node without a wrapper: `infra/devnet/Dockerfile.vibe-node` (m7.0.6) and `infra/preview-sync/Dockerfile.preview-sync` (m7.0.13) exec the venv's python directly, as `python -m vibe.cardano.node run …` with the `cardano-node run` flags (m7.2.9). The preview-sync container gets `--config`, `--topology` and the genesis files from its `genesis-init` service, which downloads the official preview files and writes `config-praos.json` with `jq`: the official `config.json` with `ConsensusMode` set to `PraosMode` and the Genesis-only `LowLevelGenesisOptions` removed (vibe-node refuses Genesis mode). The key flags are dropped by the sync-only override; when they are used, the VRF key in `./keys` must not be readable by "other" (mode `0600`), or the node refuses to start, as cardano-node does. The sampler does not rely on any of that: the devnet proof below runs vibe-node under `uv run` on purpose. Since m7.2.9 the node reads no configuration from the environment, so the `vibe-uv-standin` service must pass a `run` command line too before the next stand-in run.

## The Haskell control

cardano-node 11.2.4 reports its own RSS: `startResourceTracer` (`cardano-node/src/Cardano/Node/Tracing/Tracers/Resources.hs:19-38`) traces `readResourceStats` every second (`tcResourceFrequency`, default 1000 ms, `Cardano/Node/Tracing/API.hs:107-109`). On Linux, `readResourceStatsInternal` (trace-resources 0.2.4, `Cardano/Logging/Resources/Linux.hs:105-130`) reads `/proc/self/stat` and sets `RSS = rss × 4096` (a fixed 4096, marked `TODO: this is really PAGE_SIZE` at `Linux.hs:130`; the devnet host has 4 KiB pages). It appears as the `Resources` trace (`"kind": "ResourceStats"`, `"RSS"` in bytes) and as the `Mem.resident` metric.

The node's default trace configuration silences `Resources` (`DefaultTraceConfig.hs:53-54`), so the devnet soak turns it on at `Info` (`RESOURCES_TRACE=1`). `memsampler report --resources NODE=LOG` pairs every sample with the node's nearest `Resources` trace (at most 0.5 s apart) and checks that the two agree within 1%. For vibe-node, the check is against `ps -o rss= -p <python pid>`, read just before and just after the sampler's own read (`memsampler snapshot`).

## Running it

On the devnet, through the devnet lock (two Haskell nodes, plus vibe-node under `uv run` until it joins as pool 3):

```bash
infra/devnet/devnet-run --purpose "memory soak" --duration 1h \
    -- env SOAK_SECONDS=2700 infra/devnet/scripts/memsoak.sh
```

The results land in `$VIBE_DEVNET_DIR/logs/<project>.mem/` on the devnet host: `samples.jsonl`, the `snapshot-start/` and `snapshot-end/` recordings of every node's `/proc` and cgroup files, the Haskell nodes' `Resources` traces and `report.json`. Runs longer than 2 hours (the 48-hour dry run, the 10-day soak) are announced to Elder first, as the devnet lock rules require.

On the preview deployment, on its host, next to the running nodes (no restart needed):

```bash
infra/preview-deploy/run.sh memsample                     # until interrupted
infra/preview-deploy/run.sh memsample --duration 259200   # 72 hours
PYTHONPATH=packages/vibe-tools/src python3 -m vibe.tools.oracle.memsampler report \
    --samples infra/preview-sync/results/memsamples.jsonl
```

The sampler needs only the Python standard library (3.10 or later), read access to `/proc` and `/sys/fs/cgroup`, and the Docker CLI.

## Results

### Devnet proof (m7.0.13, 2026-12-22)

One `memsoak.sh` run on the devnet host under the devnet lock, `conway` profile: the two Haskell 11.2.4 block producers and `vibe-uv-standin`, which runs vibe-node the old way, `uv run --frozen --no-sync python -m vibe.cardano.node`, as a relay following `haskell-node-1` (it synced the devnet chain from Origin during the run). 30 minutes, one sample every 10 s, 181 samples per node, no sample errors. The host is cgroup v2.

**Process selection (LIVE-7).** In the stand-in container the main process is `uv` and the node is its child `/app/.venv/bin/python -m vibe.cardano.node`; the sampler picked the child both times. The `uv` wrapper's own VmRSS was 23,856 kB, the node's 133,032 kB: the old sidecar would have reported about a sixth of the real figure.

**Checks against the oracles.**

| Check | Result |
|---|---|
| vibe-node: sampler VmRSS = `ps -o rss= -p <python pid>` (start and end snapshots) | equal, both times (130,008 kB and 133,032 kB) |
| cardano-node: sampler VmRSS = the node's own `Resources` RSS (nearest trace, at most 0.5 s apart), within 1% | `haskell-node-1`: 181 of 181 pairs equal (difference 0); `haskell-node-2`: 180 of 180 equal |
| cardano-node: sampler VmRSS = `ps -o rss=` | equal for both nodes, both snapshots |
| `docker stats` text vs the sampler's computed `docker_mem_bytes` | within 1.3% (they are read about a second apart) |

**What was measured** (kB for VmRSS, KiB for the rest):

| Node | VmRSS mean | VmRSS p95 | VmRSS max | cgroup `memory.current` mean | cgroup `anon` mean | `docker stats` mean |
|---|---|---|---|---|---|---|
| haskell-node-1 | 126,129 | 130,820 | 130,988 | 65,466 | 60,909 | 62,925 |
| haskell-node-2 | 122,759 | 123,168 | 123,336 | 62,381 | 57,862 | 59,834 |
| vibe-uv-standin | 131,951 | 133,032 | 133,032 | 110,769 | 87,960 | 95,339 |

These numbers prove the instrument, not criterion 6: a 30-minute devnet with a few hundred blocks, and vibe-node as a non-forging relay on its legacy configuration path. They also show why all three measures are recorded. A cardano-node's RSS includes about 66 MB of file-backed pages (`RssFile`, mostly the mapped executable), and the page cache for a file is charged to the cgroup that first read it. Both Haskell containers map the same image file, so their cgroup charge is about half their RSS, while vibe-node's is closer to its RSS. The comparison over the C1/C2 soaks and the 10-day soak is judged on `memory.current` and reports all three. Because of the shared-image effect, a Haskell container's `memory.current` can sit well below its RSS, and that is the figure vibe-node's container is compared with.

The 48-hour dry run and the 10-day soak profile with light `cardano-cli` load are still to be scheduled with Elder (long devnet holds are announced first).

## What is not measured here

- vibe-node's own in-process RSS metric (the runtime system, RUN-15, module m7.2.11). Part a ported the reader and the tracer: `vibe.cardano.node.resources` reads `/proc/self/stat` word 24 × 4096 exactly as `readResourceStatsInternal` does and traces it every 1000 ms on a registry-linked thread (`startResourceTracer`); a Linux check (`packages/vibe-cardano/tests/node/linux_rss_check.py`) finds it within one page of field 24 read independently just before and after, and within the kernel's per-CPU counter error of `VmRSS`, while the process allocates and frees 50 MB. On newer kernels `VmRSS` sums every CPU's part and field 24 reads only the global count, so the two can differ by a few hundred pages, for cardano-node's `Resources` RSS as much as for vibe's: a CI runner measured 51 pages once. Since part b (VNODE-589) the run shell starts it, and the node serves it as cardano-node does: `cardano_node_metrics_Mem_resident_int` on the configuration's `PrometheusSimple` backend (`127.0.0.1:12798` in the official configurations; no endpoint when the configuration names none, as in the devnet's). The sampler's `vmrss_kb` stays the figure for criterion 6. The node's metric is checked against it: scraped at the same moment, vibe's `Mem.resident` must equal the Python process's `VmRSS` within the kernel's per-CPU error, and its name and unit must match an 11.2.4 node's. That devnet comparison (`vibe.tools.oracle.metrics_devnet_scrape`) is still pending.
- Tip agreement over the same window (module m7.0.7): the report has a `tip_agreement` slot for it.
- Reducing vibe-node's memory: that belongs to the systems that own the memory (for example m7.4.4 and m7.6.3).
