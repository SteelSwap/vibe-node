# Power-loss chaos lane (m7.0.14)

Acceptance criterion 8 says the node must recover from a power loss at any
time, with no human intervention. A process kill (`killcycle.sh`, M7.2.6) does
not test that: the kernel keeps the page cache, so every write the node made
survives. A power cut loses every write that was not yet on the disk. This
directory puts a relay's database on **LazyFS**, a FUSE file system with its
own page cache, so the devnet can cut the power to one container and nothing
else. Plane: VNODE-482. Finding: EVID-10.

```mermaid
flowchart LR
    N[node process<br/>--database-path /lazy/db] -->|write, fsync| L[LazyFS<br/>own page cache]
    L -->|fsync, or the writeback checkpoint| V[(service volume /data)]
    K[killcycle.sh<br/>MODE=power-loss] -->|lazyfs-ctl crash OP REGEX| L
    K -->|docker kill -s KILL| N
    C[checker<br/>census, killcheck] -->|reads, read-only| V
```

## What LazyFS keeps and drops

LazyFS (dsrhaslab/lazyfs, commit `3edad01aa936b81fed9bd64e47e725fc5ef6c977`,
pinned in `Dockerfile`) caches **file data** in its own memory and writes it to
the backing directory only on `fsync`/`fdatasync`, or on a
`lazyfs::cache-checkpoint` command. Killing LazyFS loses every un-fsynced page:
that is the power cut. What it does at the pinned commit:

| Operation | Reaches the volume | After a cut |
|---|---|---|
| `write` | no, cached until `fsync` or a checkpoint | lost, unless written back |
| `fsync`, `fdatasync` | yes, the file's cached data | kept |
| `create`, `mkdir`, `rename`, `unlink`, `link`, `symlink` | yes, at once | kept |
| `truncate` | yes (the backing file is resized) | kept |
| `lazyfs::cache-checkpoint` | every cached page, without `fsync` | kept |

Metadata reaches the volume at once, so a cut leaves files with their names
but with the data the volume last got. A file created and never written back
is empty. A file renamed into place holds what was written back of it. This
is the "data lost, metadata kept" model of a journalling file system. It is
milder than a real disk, which can also lose metadata that was not
committed. Torn writes and reordering inside one write are not modelled
(LazyFS has `torn-op` and `torn-seq` faults for those, not used here).

Neither Haskell nor vibe-node fsyncs block or snapshot data. The ImmutableDB
and VolatileDB append with `hPutAll`, and `LedgerDB/Snapshots.hs:548` says
"we don't fsync". With no write-back, a cut would take everything the node
wrote since it started. A real kernel writes dirty pages back after
`dirty_expire_centisecs` (30 s by default). `lazyfs-run` copies that with a
checkpoint every `LAZYFS_WRITEBACK_S` seconds (default 30; 0 turns it off, so
nothing is written back between cuts).

## The cut

`killcycle.sh MODE=power-loss` (see `infra/devnet/README.md`, "Power-loss
cycles") draws one file class per cycle from the seeded schedule
(`vibe.tools.oracle.chaos`). Each class aims at the moment a write is due:

| Class | LazyFS crash, `timing=before op=write`, path pattern | Haskell | vibe-node |
|---|---|---|---|
| `immutable-chunk` | `/db/immutable/([0-9]+[.]chunk\|chunks/)` | `immutable/NNNNN.chunk` (`appendBlock`) | `immutable/chunks/` (the legacy layout until m7.2.7) |
| `volatile-block` | `/db/volatile/blocks-[0-9]+[.]dat` | `volatile/blocks-N.dat` (`putBlock`) | the same (the Haskell-format VolatileDB) |
| `ledger-snapshot` | `/db/ledger` | `ledger/<slot>/` | `ledger-snapshots/*.arrow` (legacy until M7.6.x) |
| `timed` | none: cut at the scheduled time | | |

On an armed fault, LazyFS logs its un-fsynced data report and kills itself
before the write lands, so nothing written after the cut reaches the volume.
Then `docker kill -s KILL` ends the container. A targeted write that does not
come within `ARM_TIMEOUT_S` is cut by the clock (`timed-fallback`). A timed cut
first asks LazyFS for its report (`lazyfs-ctl report`), then kills the
container, and LazyFS dies with it. The next `docker start` mounts a fresh
LazyFS, with an empty cache, over what the volume holds.

## Files

| File | What it is |
|---|---|
| `Dockerfile` | LazyFS built from pinned sources (toml11 and spdlog at their commits, fetched before configure so CMake downloads nothing), on the Haskell oracle's `debian:trixie-slim` digest; targets `haskell` (FROM the 11.2.4 oracle image) and `vibe` (FROM the devnet vibe-node image, built first) |
| `lazyfs.toml` | the LazyFS configuration: no eviction, a 1 GB cache allocated as it is used, the log on stdout |
| `lazyfs-run` | the entrypoint: mount LazyFS at `/lazy` over `/data`, start the writeback loop, exec the node (PID 1) |
| `lazyfs-ctl` | one command to LazyFS's fault FIFO: `crash OP REGEX`, `clear-cache`, `checkpoint`, `report`, `usage` |
| `apparmor/vibe-devnet-lazyfs` | the narrow AppArmor profile that replaces `apparmor=unconfined` once installed (see Privileges) |
| `docker-compose.chaos.yml` | the override: `vibe-relay` on the chaos vibe image, and `haskell-relay` (profile `chaos`), the keyless Haskell control with the same flags and node3's topology |

## Privileges

FUSE in a container needs `/dev/fuse`, `CAP_SYS_ADMIN` (for `mount(2)`), and,
on a host with AppArmor, `apparmor=unconfined`, because the docker-default
profile denies `mount`. The override sets all three on the two relays only.
Nothing else on the host changes: there is no host mount. The LazyFS mount
lives in the container's own mount namespace and goes away with it.

`apparmor=unconfined` is the interim (Elder, 2026-12-25), allowed for locked
devnet runs only. The target is `apparmor/vibe-devnet-lazyfs`: Docker's own
docker-default profile with its blanket `deny mount` replaced by one rule, a
FUSE mount (`fuse.lazyfs` or `fuse`, `nosuid,nodev`) on `/lazy`. Every other
mount and every `/proc` and `/sys` write docker-default denies stays denied.
It is installed once, by hand, as root on the devnet host (the harness never
uses sudo), from a checkout of this repository:

```sh
install -m 0644 infra/devnet/chaos/apparmor/vibe-devnet-lazyfs /etc/apparmor.d/vibe-devnet-lazyfs
apparmor_parser -r -W /etc/apparmor.d/vibe-devnet-lazyfs
aa-status | grep vibe-devnet-lazyfs
```

`apparmor_parser -r` loads it now and `/etc/apparmor.d/` loads it at boot.
Once it is installed, the override names it (`apparmor=vibe-devnet-lazyfs`)
instead of `unconfined`.

## Build by hand

```bash
docker build --target haskell -t vibe-devnet-chaos-haskell:11.2.4 infra/devnet/chaos
docker build --target vibe --build-arg VIBE_IMAGE=vibe-devnet-vibe-node:local \
    -t vibe-devnet-chaos-vibe:local infra/devnet/chaos
```

The harness builds both itself, through compose. `/usr/local/share/lazyfs/SOURCES`
in the image lists the three source commits.
