# Preview Deployment

Since 2026-12-20 the preview deployment runs on a single Linux host with Docker. It runs two things side by side:

- a **Haskell cardano-node 11.2.4 relay** on preview: the oracle we compare against, and the trusted peer we sync from;
- **vibe-node in sync-only mode**: no keys mounted and no forging, so it only follows the chain.

The deploy files live in [`infra/preview-deploy/`](https://github.com/SteelSwap/vibe-node/tree/main/infra/preview-deploy). vibe-node reuses the [`infra/preview-sync/`](https://github.com/SteelSwap/vibe-node/tree/main/infra/preview-sync) base compose file and Dockerfile, with a sync-only override layered on top.

## Topology

```mermaid
flowchart LR
    subgraph net["Preview network"]
        IOG["IOG preview relays<br/>preview-node.play.dev.cardano.org"]
    end

    subgraph host["Preview host (Docker)"]
        subgraph ph["compose project: preview-haskell"]
            HR["preview-haskell-relay<br/>cardano-node 11.2.4<br/>host :3002 → :3001"]
            HDB[("~/cardano-data/preview/db<br/>Mithril v2 bootstrap")]
        end
        subgraph ps["compose project: preview-sync"]
            VN["vibe-node (sync-only)<br/>host :30010 → :3001"]
            V1[("preview-sync_vibe-preview-data")]
            V2[("preview-sync_mithril-snapshot")]
            V3[("preview-sync_preview-genesis")]
        end
    end

    IOG <-->|N2N| HR
    HR --- HDB
    VN -->|"topology localRoot host.docker.internal:3002<br/>(only peer)"| HR
    HR -->|"localRoot host.docker.internal:30010<br/>(trustable)"| VN
    VN --- V1
    VN --- V2
    VN --- V3
    MS["memsampler (host)<br/>run.sh memsample"] -.->|/proc, cgroup| VN
    MS -.->|/proc, cgroup| HR
```

vibe-node makes one outbound connection, to the relay, and the relay connects back to it as a trusted `localRoot`. Only the relay talks to the wider preview network.

## Ground rules

- **No key material.** The override replaces the base `run` command with one that has no `--shelley-*` key flags and drops the `./keys` mount. Startup must log `producer=False`; `./run.sh forge-check` checks this.
- **Never `down -v`.** The three `preview-sync_*` volumes (about 45 GB) are expensive to rebuild. `run.sh down` deliberately omits `-v`.
- **Preview only.** This deployment is for preview; there is no vibe-node mainnet deployment.

## Files

| File | Purpose |
|---|---|
| `infra/preview-deploy/run.sh` | `config\|build\|up\|logs\|ps\|down\|forge-check\|migrate-db-marker\|memsample` wrapper for the `preview-sync` project; `up` runs `migrate-db-marker` first (see below), `memsample` runs the memory sampler on the host (see below). `VIBE_REPO` selects the checkout providing `infra/preview-sync/`; it defaults to the checkout containing the script. |
| `infra/preview-deploy/docker-compose.sync-only.override.yml` | Sync-only override: drops the key flags from the `run` command, removes the key mount, replaces `--topology` with the `sync-only-topology` config it defines (one trustable local root, the local relay at `host.docker.internal:3002`, which vibe-node dials without aeson's trailing dot so the `extra_hosts` entry resolves it), adds `host.docker.internal`, sets `VIBE_STRICT_SYNC=false`, mounts the recursion-limit shim, sets the vibe-node memory cap (16g). |
| `infra/preview-deploy/shim/sitecustomize.py` | **Workaround**, mounted at `/opt/vibe-shim` and put on `PYTHONPATH`: raises Python's recursion limit to 100,000 so deeply nested blocks decode (see Known issues). Logs `vibe deployment shim: recursion limit 100000` at startup. |
| `infra/preview-deploy/haskell-preview/docker-compose.yml` | The Haskell relay (`preview-haskell` project, `mem_limit` 12g, `restart: unless-stopped`). The DB directory is `${PREVIEW_DATA_DIR:-$HOME/cardano-data/preview}/db`. |
| `infra/preview-deploy/haskell-preview/mithril-bootstrap.sh` | One-time Mithril v2 `cardano-db` download, with ancillary files, into the relay's DB directory. Refuses to overwrite an existing DB. |
| `infra/preview-deploy/haskell-preview/config/` | Preview config from [book.play.dev.cardano.org](https://book.play.dev.cardano.org/environments/preview/), byte-for-byte (`SHA256SUMS`, last checked against the book on 2026-12-21). `topology.json` is the book topology (kept as `topology.book.json`) plus a vibe-node `localRoot` at `host.docker.internal:30010`. |
| `infra/preview-deploy/xfer.sh` | `xfer.sh <volume> <ssh-host>` streams a local Docker volume to an identically named, new volume on another host (`tar \| zstd` over ssh). Aborts if the volume already exists there. |

## Bring-up

```bash
# 1. Haskell relay (once): bootstrap its DB from Mithril, then start it
cd infra/preview-deploy/haskell-preview
./mithril-bootstrap.sh
docker compose -p preview-haskell up -d

# 2. vibe-node data volumes: copy from an existing deployment (run on the source host)
infra/preview-deploy/xfer.sh preview-sync_vibe-preview-data <ssh-host>
infra/preview-deploy/xfer.sh preview-sync_mithril-snapshot <ssh-host>
infra/preview-deploy/xfer.sh preview-sync_preview-genesis <ssh-host>

# 3. vibe-node, sync-only
infra/preview-deploy/run.sh build
infra/preview-deploy/run.sh up            # writes /data/protocolMagicId first if it is missing
infra/preview-deploy/run.sh forge-check   # expect producer=False
```

### VolatileDB layout

The node keeps its recent blocks in Haskell's layout, `/data/volatile/blocks-N.dat`. A volume from an older vibe-node also holds one `/data/volatile/<hash>.block` file per block (and maybe `/data/volatile.quarantine-*` directories from the old reload workaround). The node does not read the `.block` files: it logs `VolatileDB: ignoring N files without a file id`, starts at the ImmutableDB tip and fetches the newer blocks again. Before the first start on such a volume, delete `/data/praos_state.cache.json`: it holds the nonces at the old tip, and keeping it would evolve them a second time over the re-fetched blocks. The `.block` files and the quarantine directories can be deleted once the node has caught up. See [Storage](../how-it-works/storage.md#upgrading-a-database-from-an-older-vibe-node).

### Database marker

vibe-node checks its database directory as the Haskell node does: a directory without a `protocolMagicId` file must be empty, or the node stops with `Missing "/data/protocolMagicId" but the folder was not empty` (`NoDbMarkerAndNotEmpty`, see [the run shell](../node-reference/cardano/node/index.md#database-root-files)). With `restart: unless-stopped` that would be a restart loop. The `vibe-preview-data` volume was created before the check and holds a database without the file, so `run.sh up` first runs `run.sh migrate-db-marker`: a one-off container on the same volume writes `2`, the preview magic, to `/data/protocolMagicId` only if the file is absent. An existing marker is never changed, so a volume from another network is still refused.

## Watching it

Judge progress by the **ChainDB** tip, not the block-fetch counter:

- `chaindb … Syncing, block_no=… slot=…` and `Chain extended, new tip: …` show adopted blocks, but ChainDB logs an adoption at INFO at most once every 10 s (the rest go to DEBUG). The last such line can be hundreds of blocks behind the real tip, and a stall can look as if it started earlier than it did.
- The exact tip: `/data/praos_state.cache.json` is rewritten on every adoption, and its `lab_nonce` is the tip block's `prev_hash`. Its modification time is the last adoption.
- `Block-fetch: N blocks stored` counts every block received, adopted or not, so it keeps climbing even when the tip is stuck.
- `Ledger snapshot at slot … (N UTxOs)` lines are stamped with the wall-clock slot, not the tip, so they are not progress either.

A boot takes about 8–9 minutes: the ledger snapshot restore, then a full replay of the ImmutableDB (421k blocks, about 6 minutes, on 2026-12-21).

## Known issues

These are open defects in the node, seen on this deployment. They are being fixed in the M7 structural rework, not patched here.

| Symptom | Cause | Mitigation in this deployment |
|---|---|---|
| ChainDB tip freezes behind a valid block whose Plutus Data or tx metadata is deeply nested; "blocks stored" keeps rising (2026-12-21 03:42Z, at #4,661,679: block #4,661,680 nests a redeemer datum 500 levels deep; metadata 16,053 and 4,000 levels deep follows at slots 127,055,999 and 127,062,625). | Block decoding is recursive (cbor2pure plus pycardano, about 3 Python frames per level), so the default recursion limit of 1000 overflows at about 330 levels with `RecursionError`. Haskell decodes these without a depth limit. The block processor logs `Block process error: maximum recursion depth exceeded` and drops the block, nothing fetches it again, and every later block is stored but unreachable: `ChainDB._process_block` returns not-adopted without logging. The processor still calls `apply_adopted_block` on those unadopted blocks, so the in-memory ledger drifts from the tip. | `shim/sitecustomize.py` raises the recursion limit to 100,000. To recover a frozen node: restart it with the shim. It selects its chain again from the VolatileDB files and fetches the dropped block again. |
| One block-processing error stops all adoption until the peer reconnects (2026-12-21 03:42Z). | With `VIBE_STRICT_SYNC=true` the shared block processor re-raises any per-block error and its task exits. Since M7.2.8b (VNODE-711) the processor is a linked task, so that error now ends the node with exit status 1 instead of only stopping the task; the restart policy brings it back. With `VIBE_STRICT_SYNC=false` other per-block errors are still logged and the block dropped, but a storage failure (an `FsError`, a VolatileDB or ImmutableDB failure, a raw `OSError`) always ends the node, as in Haskell. A persistent storage fault (full disk, a lost volume) therefore gives a restart loop, each start after a corruption validating everything. | `VIBE_STRICT_SYNC=false`. |
| ChainDB tip stops advancing after an outbound peer disconnects, while "blocks stored" keeps rising (2026-12-21 00:19Z, at #4,578,387). | Sync-only mode fetches ranges from all peers through a shared queue. `run_block_fetch_pipelined` is not given `on_no_blocks`, so a `MsgNoBlocks` drops the range, and the range tracker re-enqueues it only if that peer disconnects. The gap is never filled. The override's topology holds only the local relay, so blocks arrive in order from a single peer. |
| Every boot restores `ledgerdb-snapshot-93.arrow` from June. | Boot restore picks `sorted(glob("*.arrow"), reverse=True)[0]` (lexicographic), snapshot ids restart at 0 each boot, and snapshots are stamped with the wall-clock slot, not the ledger tip. | None needed for now: the startup replay rebuilds the UTxO set (342,616 UTxOs on 2026-12-21). |
| The relay drops its inbound connection to vibe-node every 11–13 s with `InvalidIntersection (Point Origin)`. | vibe-node's chain-sync server answers `FindIntersect` with Origin. | None; it does not affect vibe-node's own sync. |
| Peer-sharing addresses look like reserved or odd IPs (for example `243.214.138.195`). | `network/peersharing.py` packs IPv4 big-endian. Haskell's codec sends `HostAddress` as a host-endian `Word32` (little-endian on x86), so every IPv4 address is byte-reversed, both ways. | Fixed in M7.7.5a (VNODE-653): vibe writes the Haskell word; takes effect on the next image rebuild. |

## Memory baseline (criterion 6)

The first data point, taken 2026-12-21 at ~01:05Z: Haskell relay RSS **3.76 GiB** (at tip, about 5 hours up) and vibe-node RSS **2.75 GiB**. These are **not comparable yet**: vibe-node was stalled, far from tip, and validates almost nothing. That data point predates the m7.0.13 sampler. From now on memory is measured with `run.sh memsample`: the host-side `vibe.tools.oracle.memsampler` samples the current RSS, the cgroup memory and `docker stats` of the vibe-node python process and of the relay's `cardano-node` every 10 s into `infra/preview-sync/results/memsamples.jsonl` (methodology: [Memory Measurement](../development/preview-sync-benchmark.md)). Criterion 6 is judged on each container's cgroup `memory.current`, page cache included (decided 2026-12-22); the 2.75 GiB and 3.76 GiB above are RSS, a breakdown. The `metrics-capture` sidecar, which sampled the `uv run` wrapper instead of the node, is gone. The running vibe-node container still has the old `uv run` entrypoint until its next rebuild; the sampler picks the python child either way.
