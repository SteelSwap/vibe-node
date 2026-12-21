# Preview Deployment (pop-os)

Since 2026-12-20 the preview deployment runs on **pop-os**, a single Linux host on our Tailscale network. It replaced the offline "obelisk" relay host and the dead VPS behind `preview.steelswap.net`. It runs two things side by side:

- a **Haskell cardano-node 11.2.4 relay** on preview: the oracle we compare against, and the trusted peer we sync from;
- **vibe-node in sync-only mode**: no keys mounted and no forging, so it only follows the chain.

The deploy files live in [`infra/pop-os/`](https://github.com/SteelSwap/vibe-node/tree/main/infra/pop-os). vibe-node reuses the [`infra/preview-sync/`](https://github.com/SteelSwap/vibe-node/tree/main/infra/preview-sync) base compose file and Dockerfile, with a pop-os override layered on top.

## Topology

```mermaid
flowchart LR
    subgraph net["Preview network"]
        IOG["IOG preview relays<br/>preview-node.play.dev.cardano.org"]
    end

    subgraph popos["pop-os (Docker)"]
        subgraph ph["compose project: preview-haskell"]
            HR["preview-haskell-relay<br/>cardano-node 11.2.4<br/>host :3002 → :3001"]
            HDB[("~/cardano-data/preview/db<br/>Mithril v2 bootstrap")]
        end
        subgraph ps["compose project: preview-sync"]
            VN["vibe-node (sync-only)<br/>host :30010 → :3001"]
            MC["metrics-capture"]
            V1[("preview-sync_vibe-preview-data")]
            V2[("preview-sync_mithril-snapshot")]
            V3[("preview-sync_preview-genesis")]
        end
    end

    IOG <-->|N2N| HR
    HR --- HDB
    VN -->|"VIBE_PEERS: host.docker.internal:3002<br/>(only peer)"| HR
    HR -->|"localRoot 100.92.47.47:30010<br/>(trustable)"| VN
    VN --- V1
    VN --- V2
    VN --- V3
    MC -.->|samples| VN
```

vibe-node makes one outbound connection, to the relay, and the relay connects back to it as a trusted `localRoot`. Only the relay talks to the wider preview network.

## Ground rules

!!! danger "pop-os is shared"
    pop-os also runs unrelated production containers. Only touch the `preview-haskell` and `preview-sync` compose projects, and devnets under the `vibe-devnet-` prefix (at most one at a time, guarded by `~/vibe-devnet/LOCK`). Never run `docker system prune` or `docker volume prune` on this host.

- **No key material.** The override blanks all six `VIBE_*KEY` / `VIBE_OPCERT` / `VIBE_COLD_*` variables and drops the `./keys` mount. Startup must log `producer=False`; `./run.sh forge-check` checks this.
- **Never `down -v`.** The three `preview-sync_*` volumes (about 45 GB) are expensive to rebuild. `run.sh down` deliberately omits `-v`.
- **No mainnet.** This host never runs a vibe-node mainnet deployment or rehearsal.

## Files

| File | Purpose |
|---|---|
| `infra/pop-os/run.sh` | `config\|build\|up\|logs\|ps\|down\|forge-check` wrapper for the `preview-sync` project. `VIBE_REPO` selects the checkout providing `infra/preview-sync/`; it defaults to the checkout containing the script. |
| `infra/pop-os/docker-compose.pop-os.override.yml` | Sync-only override: blanks the keys, removes the key mount, restricts `VIBE_PEERS` to the local relay, adds `host.docker.internal`, sets memory caps (vibe-node 16g, metrics 512m). |
| `infra/pop-os/haskell-preview/docker-compose.yml` | The Haskell relay (`preview-haskell` project, `mem_limit` 12g, `restart: unless-stopped`). The DB directory is `${PREVIEW_DATA_DIR:-$HOME/cardano-data/preview}/db`. |
| `infra/pop-os/haskell-preview/mithril-bootstrap.sh` | One-time Mithril v2 `cardano-db` download, with ancillary files, into the relay's DB directory. Refuses to overwrite an existing DB. |
| `infra/pop-os/haskell-preview/config/` | Preview config from [book.play.dev.cardano.org](https://book.play.dev.cardano.org/environments/preview/), byte-for-byte (`SHA256SUMS`, last checked against the book on 2026-12-21). `topology.json` is the book topology (kept as `topology.book.json`) plus the vibe-node `localRoot`. |
| `infra/pop-os/xfer.sh` | Streams a Docker volume from the Mac to an identically named, new volume on pop-os (`tar \| zstd` over ssh). Aborts if the volume already exists. |
| `infra/pop-os/quarantine-volatile.py` | Ops workaround for the volatile-reload bug below: moves VolatileDB files past the tip aside, without deleting anything. |

## Bring-up

```bash
# 1. Haskell relay (once): bootstrap its DB from Mithril, then start it
cd infra/pop-os/haskell-preview
./mithril-bootstrap.sh
docker compose -p preview-haskell up -d

# 2. vibe-node data volumes: copy from an existing deployment (run on the source host)
infra/pop-os/xfer.sh preview-sync_vibe-preview-data
infra/pop-os/xfer.sh preview-sync_mithril-snapshot
infra/pop-os/xfer.sh preview-sync_preview-genesis

# 3. vibe-node, sync-only
infra/pop-os/run.sh build
infra/pop-os/run.sh up
infra/pop-os/run.sh forge-check   # expect producer=False
```

## Watching it

Judge progress by **ChainDB** lines, not the block-fetch counter:

- `chaindb … Syncing, block_no=… slot=…` and `immutable promotion … tip=#…` show the adopted tip.
- `Block-fetch: N blocks stored` counts every block received, adopted or not, so it keeps climbing even when the tip is stuck.

A boot takes about 8–9 minutes: the ledger snapshot restore, then a full replay of the ImmutableDB (421k blocks, about 6 minutes, on 2026-12-21).

## Known issues

These are open defects in the node, seen on this deployment. They are being fixed in the M7 structural rework, not patched here.

| Symptom | Cause | Mitigation in this deployment |
|---|---|---|
| ChainDB tip stops advancing after an outbound peer disconnects, while "blocks stored" keeps rising (2026-12-21 00:19Z, at #4,578,387). | Sync-only mode fetches ranges from all peers through a shared queue. `run_block_fetch_pipelined` is not given `on_no_blocks`, so a `MsgNoBlocks` drops the range, and the range tracker re-enqueues it only if that peer disconnects. The gap is never filled. | `VIBE_PEERS` holds only the local relay, so blocks arrive in order from a single peer. |
| After a restart, the node adopts one block, logs `LedgerSeq: candidate at slot … has no VRF output`, and stops (the block-processor task exits). | `ChainDB._parse_header` rebuilds VolatileDB `BlockInfo` without `vrf_output`. Unadopted blocks ahead of the tip reload with an empty VRF, and chain selection walks into them. This breaks unattended restart (acceptance criterion 8). | Stop vibe-node, run `quarantine-volatile.py` with the tip slot, then start it again. On 2026-12-21 this moved 66,150 files to `/data/volatile.quarantine-2026-12-21`. |
| Every boot restores `ledgerdb-snapshot-93.arrow` from June. | Boot restore picks `sorted(glob("*.arrow"), reverse=True)[0]` (lexicographic), snapshot ids restart at 0 each boot, and snapshots are stamped with the wall-clock slot, not the ledger tip. | None needed for now: the startup replay rebuilds the UTxO set (342,616 UTxOs on 2026-12-21). |
| The relay drops its inbound connection to vibe-node every 11–13 s with `InvalidIntersection (Point Origin)`. | vibe-node's chain-sync server answers `FindIntersect` with Origin. | None; it does not affect vibe-node's own sync. |
| Peer-sharing addresses look like reserved or odd IPs (for example `243.214.138.195`). | `network/peersharing.py` packs IPv4 big-endian. Haskell's codec sends `HostAddress` as a host-endian `Word32` (little-endian on x86), so every IPv4 address is byte-reversed, both ways. | None; sync-only does not use discovered peers. |

## Memory baseline (criterion 6)

The first data point, taken 2026-12-21 at ~01:05Z: Haskell relay RSS **3.76 GiB** (at tip, about 5 hours up) and vibe-node RSS **2.75 GiB**. These are **not comparable yet**: vibe-node was stalled, far from tip, and validates almost nothing. The `metrics-capture` sidecar currently samples the `uv run` wrapper process instead of the Python node, so it does not record usable memory numbers yet.
