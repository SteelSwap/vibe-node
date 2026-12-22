# Node

Node orchestration: the run shell, the database checks around it, the node's threads, the forge loop, peer management and the NodeKernel consensus state.

## Run shell

`python -m vibe.cardano.node` calls `run_node`, which follows Haskell's `Ouroboros.Consensus.Node.runWith` inside `stdWithCheckedDB`:

```mermaid
sequenceDiagram
    participant Main as main thread
    participant DB as database root
    participant Reg as resource registry
    Main->>Main: install SIGTERM handler (raises SystemExit(0))
    Main->>DB: check protocolMagicId (create it if the dir is empty)
    Main->>DB: flock lock (DbLocked after 2 s)
    Main->>DB: clean present?
    alt no clean: last shutdown unclean
        Main->>Main: TraceLastShutdownUnclean, ChainDbArgs.ensure_validate_all()
    end
    Main->>Main: open ChainDB and ledger (legacy seam)
    Main->>DB: remove clean (only if it was there)
    Main->>Reg: with_registry: fork receive, serve, forge as linked threads
    Note over Main: blocks until an exception
    Note over Main: from here on signals are dropped (GHC masks this path)
    alt SIGTERM / SIGINT / ordinary thread crash
        Main->>Reg: set shutdown, wait up to 1 s, cancel the rest
        Main->>Main: close ChainDB
        Main->>DB: write clean
    else database corruption (ChainDbFailure, corrupt file, FsError)
        Main->>Reg: stop threads
        Main->>Main: close ChainDB, no clean
    end
    Main->>DB: release lock
```

| Step | vibe-node | Haskell |
|---|---|---|
| Entry point | `run.run_node` → `run.run_shell` | `Cardano.Node.Run.runNode` → `Ouroboros.Consensus.Node.runWith` (Node.hs:467-547) |
| SIGTERM | `run.install_sig_term_handler`: `SystemExit(0)` in the main thread, once | `installSigTermHandler`/`throwSigTerm` (Handlers/TopLevel.hs:100-121): `ExitSuccess`, `CatchOnce` |
| DB checks | `run.std_with_checked_db` | `stdWithCheckedDB` (Node.hs:822-848) |
| Marker | `db_marker.check_db_marker` | `checkDbMarker` (Node/DbMarker.hs:65-110) |
| Lock | `db_lock.with_lock_db` | `withLockDB` (Node/DbLock.hs:28-91) over `ioFileLock` (Util/FileLock.hs:27-32) |
| Clean marker | `recovery.run_with_checked_db` | `runWithCheckedDB` (Node/Recovery.hs:93-143) |
| Full validation after an unclean stop | `ChainDbArgs.ensure_validate_all` | `maybeValidateAll` (Node.hs:516-522), `ensureValidateAll` (ChainDB/Impl/Args.hs:162-175) |
| Which exceptions are corruption | `exit.to_exit_reason` | `toExitReason` (Node/Exit.hs:96-144) |
| Threads | `NodeThreads.fork_linked_thread` on a `vibe.core.resource_registry` registry | `forkLinkedThread` in `initNodeKernel` and the diffusion layer |

The node ends only by an exception. `SIGTERM` exits with status 0, `SIGINT` with the default `SIGINT` action, and a crashed thread with status 1 (`ExceptionInLinkedThread`), as a Haskell node does. Whether the `clean` marker is written depends only on whether the exception means database corruption: a `SIGTERM`, a `SIGINT` and an ordinary bug in a thread leave it; a `ChainDbFailure`, an ImmutableDB or VolatileDB `UnexpectedFailure` or a file-system error (other than a full disk or missing permissions) do not. After `kill -9` or a power loss there is no marker either, so the next start validates every ImmutableDB chunk and VolatileDB block.

The first exception decides both, as in Haskell, where the exit path runs in `catch` handlers with asynchronous exceptions masked. Once the main thread leaves its wait, a `SIGTERM` or `SIGINT` is logged and dropped (a second one kills the process), a thread that fails while it stops is logged instead of linked, and an error from closing the ChainDB is logged. So a corruption still ends with status 1 and no `clean` when `SIGTERM` arrives during the close, and `SIGTERM` still ends with status 0 and `clean` when a peer connection fails while it is torn down ([gap entry](../../../specs/gaps/block_production.md#kernel-node-threads-get-1-s-to-stop-on-the-shutdown-event-before-the-registry-cancels-them)).

`_legacy_open_chain_db_and_ledger` holds the pre-rework start-up (storage construction, Mithril import, nonce bootstrap and oracle, ledger snapshot restore, stake seeding, mempool and kernel construction) unchanged in one function. Its docstring lists which module replaces each part. The legacy stores do not yet honour the validation policies; see the [gap entry](../../../specs/gaps/storage.md#storage-the-legacy-stores-ignore-the-validation-policies-after-an-unclean-shutdown).

### Database root files

| File | Contents | Written | Haskell |
|---|---|---|---|
| `protocolMagicId` | The network magic in decimal ASCII, no newline (`2` for preview, `764824073` for mainnet) | When the node first starts on an empty directory | `dbMarkerFile`, `dbMarkerContents` (DbMarker.hs:159-173) |
| `lock` | Empty; an exclusive BSD `flock` is held on it while the node runs | Created if missing at every start | `dbLockFsPath` (DbLock.hs:36-38) |
| `clean` | Empty | On shutdown by any non-corruption exception; removed once the ChainDB is open | `cleanShutdownMarkerFile` (Recovery.hs:27-29) |

A directory with no `protocolMagicId` must be empty, so a vibe-node data directory created before M7.2.8 is refused with `NoDbMarkerAndNotEmpty`. Write the marker once (`printf 2 > <db>/protocolMagicId` for preview) to keep it, exactly as for a Haskell database that lost its marker. The preview deployment does this in `infra/preview-deploy/run.sh up` ([Preview Deployment](../../../reference/preview-deployment.md)).

The lock is BSD `flock(LOCK_EX)` on `<db>/lock`, the same call the Haskell node makes through the `filelock` package (`System/FileLock/Internal/Flock.hsc` uses `flock` on every non-Windows system), so a Haskell node and vibe-node cannot open one directory at the same time. The second one waits 2 s and stops with `The db is used by another process. File "<db>/lock" is locked`.

The checks against cardano-node 11.2.4 itself (the marker bytes it writes, lock exclusion in both directions, and the `clean` marker handed back and forth across `SIGTERM` and `SIGKILL`) run the node from the oracle image on the same directory (`vibe.tools.oracle.haskell_node`). They are marked `oracle` and need a Linux host with the image; elsewhere they skip with that reason.

### Threads

The main thread owns the registry and only waits. Its linked threads:

- **`vibe-receive`:** peer connections, chain-sync and block-fetch clients (one asyncio loop);
- **`vibe-serve`:** inbound N2N and N2C servers (one asyncio loop);
- **`vibe-forge`** (block producers): slot-by-slot leadership check and block production;
- **`vibe-chainsel`:** started by the legacy ChainDB itself, not yet on the registry (the ChainDB cutover moves it);
- mempool sync: none yet; the mempool port forks it as a linked watcher.

Shared state (tip, nonce, stake distribution, chain fragment) is accessed via STM TVars. The forge loop uses `atomically()` to read consistent snapshots and detect conflicts.

## Contracts

The M7 node-runtime contracts, mirroring `cardano-node` and `ouroboros-consensus-diffusion`. `make_node_configuration`, `read_topology_file` and `read_leader_credentials` are filled in by their implementing modules.

### Node configuration contract

Every field of `Cardano.Node.Configuration.POM.NodeConfiguration`, in Haskell order.

::: vibe.cardano.node.configuration
    options:
      show_source: false
      members_order: source

### Topology contract

The P2P topology file (`Cardano.Node.Configuration.TopologyP2P`).

::: vibe.cardano.node.topology
    options:
      show_source: false
      members_order: source

### Leader credentials and genesis contract

::: vibe.cardano.node.protocol.shelley
    options:
      show_source: false
      members_order: source

### Database lock, marker and clean-shutdown marker

`db_root_fs` is the interim real-disk `HasFS` subset the shell uses for the database root until the full `io_has_fs` lands.

::: vibe.cardano.node.db_lock
    options:
      show_source: false
      members_order: source

::: vibe.cardano.node.db_marker
    options:
      show_source: false
      members_order: source

::: vibe.cardano.node.recovery
    options:
      show_source: false
      members_order: source

::: vibe.cardano.node.exit
    options:
      show_source: false
      members_order: source

## Modules

### Run Shell

The shell, the ChainDB arguments it sets and the `NodeThreads` scope handed to `start_threads`.

::: vibe.cardano.node.run
    options:
      show_source: false
      members_order: source
      members:
        - run_node
        - run_shell
        - std_with_checked_db
        - install_sig_term_handler
        - NodeThreads
        - ChainDbArgs
        - ValidationPolicy
        - BlockValidationPolicy

### Node Kernel API (contract)

The `NodeKernel` and `NodeKernelArgs` records copied field by field from `Ouroboros.Consensus.NodeKernel`, with `initNodeKernel` and the TxSubmission mempool reader/writer. M7.8.18 rewrites `vibe.cardano.node.kernel` as this record.

::: vibe.cardano.node.kernel_api
    options:
      show_source: false
      members_order: source

### Forge Loop

Slot-by-slot leader check and block forging. Runs as the `vibe-forge` linked thread and wakes on slot boundaries or block arrival.

::: vibe.cardano.node.forge_loop
    options:
      show_source: false
      members_order: source

### Node Kernel

Praos chain-dependent state — epoch nonces, delegation, stake distribution, protocol parameters. Nonce checkpoints for fork switch rollback.

::: vibe.cardano.node.kernel
    options:
      show_source: false
      members_order: source

### Peer Manager

Outbound N2N peer connections with automatic reconnect and exponential backoff.

::: vibe.cardano.node.peer_manager
    options:
      show_source: false
      members_order: source

### Configuration

Node configuration — network magic, peers, pool keys, genesis parameters.

::: vibe.cardano.node.config
    options:
      show_source: false
      members_order: source
