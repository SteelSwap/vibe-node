# Node

Node orchestration: the run shell, the database checks around it, the node's threads, the forge loop and peer management.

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
    Main->>Main: open ChainDB (openChainDB: ImmutableDB, VolatileDB, LedgerDB)
    Main->>DB: remove clean (only if it was there)
    Main->>Reg: with_registry: fork NodeKernel.blockFetchLogic, receive, serve, forge as linked threads
    Note over Reg: the ChainDB's background threads (addBlockRunner, the copy, snapshotRunner) are linked threads since openChainDB; the receive thread's StaticPeerConnector forks one linked Connection thread per outbound connection, whose runner starts the peer's chain-sync, block-fetch and keep-alive app threads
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
| ChainDB background threads | `open_chain_db` forks `addBlockRunner`, the copy, GC and `snapshotRunner` as linked threads that catch nothing; blocks reach `addBlockAsync` from each peer's block-fetch client (since M7.7.12c) and from the forge loop | `launchBgTasks`: `addBlockRunner`, `snapshotRunner` and the copy runner as `forkLinkedThread`s that catch nothing (ChainDB/Impl/Background.hs:107-143) |
| Block-fetch decision | `kernel_fetch.start_block_fetch_logic` over `init_cardano_block_fetch_kernel`: the linked `NodeKernel.blockFetchLogic` thread | `initNodeKernel` forks `blockFetchLogic` (NodeKernel.hs:229-240, 375) |
| Outbound peers | `static_peers.StaticPeerConnector` on the receive thread: connect, handshake, mux, the duplex responder bundle, then a linked `Connection <id>` thread running `n2n_connection.InitiatorConnection` with `n2n_apps.mk_initiator_apps` | the governor's peer state actions (`withPeerStateActions`, PeerStateActions.hs:592-620) running `mkApps` (Network/NodeToNode.hs:759-793); vibe has no governor ([gap entry](../../../specs/gaps/networking.md#networking-no-peer-selection-governor-connection-manager-or-inbound-governor-static-peers-only)) |

The node ends only by an exception. `SIGTERM` exits with status 0, `SIGINT` with the default `SIGINT` action, and a crashed thread or linked task with status 1 (`ExceptionInLinkedThread`), as a Haskell node does. A storage failure while storing a block, copying blocks to the ImmutableDB, writing a ledger snapshot or storing a forged block is such a crash (VNODE-711): it is no longer logged and skipped ([gap entry](../../../specs/gaps/storage.md#storage-the-legacy-block-processor-catches-every-non-storage-exception)). Whether the `clean` marker is written depends only on whether the exception means database corruption: a `SIGTERM`, a `SIGINT` and an ordinary bug in a thread leave it; a `ChainDbFailure`, an ImmutableDB or VolatileDB `UnexpectedFailure` or a file-system error (other than a full disk or missing permissions) do not. After `kill -9` or a power loss there is no marker either, so the next start validates every ImmutableDB chunk and VolatileDB block.

The first exception decides both, as in Haskell, where the exit path runs in `catch` handlers with asynchronous exceptions masked. Once the main thread leaves its wait, a `SIGTERM` or `SIGINT` is logged and dropped (a second one kills the process), a thread that fails while it stops is logged instead of linked, and an error from closing the ChainDB is logged. So a corruption still ends with status 1 and no `clean` when `SIGTERM` arrives during the close, and `SIGTERM` still ends with status 0 and `clean` when a peer connection fails while it is torn down ([gap entry](../../../specs/gaps/block_production.md#kernel-node-threads-get-1-s-to-stop-on-the-shutdown-event-before-the-registry-cancels-them)).

`_open_node` opens the node's ChainDB as Haskell's `runWith` does before `continueWithCleanChainDB` (Node.hs:507-545): the random generators, the ChainDB through `node/chain_db_open.open_chain_db` (`openChainDB`, Node.hs:850-883, over `openDBInternal` with the LedgerDB `initialize`), then the node's threads. Since the M7.6.9d cutover there is no legacy start-up path: no nonce bootstrap or cache, no ledger snapshot restore of its own and no stake seeding. There is no Mithril import step: `--database-path` is a Haskell-layout database and `<db>/immutable` is opened where it is (M7.2.7). Both stores honour their validation policies: the ImmutableDB `ValidateAllChunks` and the VolatileDB `ValidateAll` after an unclean stop (M7.2.7b, m7.2.6b), each with the Cardano `nodeCheckIntegrity`; see the [gap entry](../../../specs/gaps/storage.md#storage-the-volatiledb-ignores-its-validation-policy-after-an-unclean-shutdown).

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

- **`vibe-receive`:** the outbound connector (`node/static_peers.py`) with every outbound connection's TCP connect, handshake and mux (one asyncio loop). Since the M7.7.12c cutover each connection gets a linked `Connection <id>` thread running its `InitiatorConnection`, and each upstream peer's chain-sync, block-fetch, keep-alive and tx-submission clients each get an OS thread and event loop of their own and reach the mux through `LoopChannel` (`node/n2n_apps.py`, decided by Elder 2026-12-26; the tx-submission client, the fourth, since M7.7.11b, Elder 2026-12-29; 4 app threads and about 544 KiB peak RSS per peer, measured locally);
- **`NodeKernel.blockFetchLogic`:** the fetch decision loop over every peer's candidate (`node/kernel_fetch.py`, since M7.7.12c);
- **`vibe-serve`:** inbound N2N and N2C servers (one asyncio loop);
- **`vibe-forge`** (block producers): slot-by-slot leadership check and block production;
- **ChainDB background threads** (`ChainDB.addBlockRunner` and the rest): forked on the registry by `open_chain_db` since the M7.6.9d ChainDB cutover;
- mempool sync: none yet; the mempool port forks it as a linked watcher.

Shared state (tip, nonce, stake distribution, chain fragment) is accessed via STM TVars. The forge loop uses `atomically()` to read consistent snapshots and detect conflicts.

## Contracts

The M7 node-runtime contracts, mirroring `cardano-node` and `ouroboros-consensus-diffusion`. `make_node_configuration`, `read_topology_file` and `read_leader_credentials` are filled in by their implementing modules. `read_topology_file`, `producer_addresses` and `is_valid_trusted_peer_configuration` are implemented (M7.2.10a) and checked against the 11.2.4 node's `NetworkConfig` trace ([networking subsystem](../../../development/subsystems/networking.md#topology-file-m7210a-vnode-665)); `read_topology_file_or_error` (M7.2.10b) is what the entry point calls before it dials the roots ([the node reads it](../../../development/subsystems/networking.md#the-node-reads-it-m7210b-vnode-588)).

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

The `NodeKernel` and `NodeKernelArgs` records copied field by field from `Ouroboros.Consensus.NodeKernel`, with `initNodeKernel` and the TxSubmission mempool reader/writer. The pre-M7 `vibe.cardano.node.kernel` was deleted at the M7.6.9d ChainDB cutover (its nonces, stake and delegation now come from the LedgerDB's ledger states); M7.8.18 builds the node kernel as this record.

::: vibe.cardano.node.kernel_api
    options:
      show_source: false
      members_order: source

### Forge Loop

Slot-by-slot leader check and block forging. Runs as the `vibe-forge` linked thread and wakes on slot boundaries. Its first gate reads `kernel_fetch.CandidatePeerTip` since M7.7.12c ([FORGE-6](../../../specs/gaps/block_production.md#forging-the-forge-loop-skips-slots-that-haskells-forge-loop-checks)).

::: vibe.cardano.node.forge_loop
    options:
      show_source: false
      members_order: source

### Static Peers

The outbound N2N connector (M7.7.12c; it replaced the legacy `PeerManager`): one connection per configured peer, Haskell's cold-peer retry delays, and each connection's initiator apps run by `InitiatorConnection`.

::: vibe.cardano.node.static_peers
    options:
      show_source: false
      members_order: source

### Configuration

How the node is started and configured: `python -m vibe.cardano.node run` takes
the `cardano-node run` flags, `--config` names a `config.json` in either of the
two dialects cardano-node 11.2.4 reads, and every genesis and checkpoints file
is hash-checked before the node opens a socket. User-facing reference:
[CLI Reference](../../../reference/cli-reference.md#running-the-node-run).

```mermaid
flowchart TD
    argv["run --config … --topology … --shelley-* …"] --> parse["parsers.parse_run_command<br/>(Parsers.hs nodeRunParser)"]
    parse --> load["cardano_config.load_configuration_file"]
    load --> classify{"top-level<br/>Configuration key?"}
    classify -- no --> legacy["pom.parse_partial<br/>defaults ⊕ file ⊕ CLI<br/>(POM.hs)"]
    classify -- yes --> envelope["cardano_config._build_from_envelope<br/>role defaults ⊕ file, CLI wins<br/>genesis hashes checked here<br/>(cardano-config + CardanoConfigAdapter)"]
    legacy --> make["pom.make_node_configuration<br/>(makeNodeConfiguration)"]
    envelope --> make
    make --> nc["NodeConfiguration"]
    nc --> vrf["__main__.check_vrf_file_permissions<br/>(checkVRFFilePermissions)"]
    vrf --> refuse["__main__.check_supported<br/>(GenesisMode, LSM, gRPC … refused)"]
    refuse --> read["protocol.cardano.read_genesis_files<br/>Byron · Byron creds · Shelley · Alonzo · Conway · Dijkstra<br/>Shelley leader creds · checkpoints<br/>(mkSomeConsensusProtocolCardano)"]
    read --> rt["__main__.runtime_config → NodeConfig<br/>magic and system start from Byron genesis<br/>initial nonce = Shelley genesis hash"]
    rt --> run["run.run_node"]
```

`make_node_configuration` raises `ValueError` with Haskell's message where
`makeNodeConfiguration` returns `Left` (for example "Mempool timeouts must be
either all set or all unset"). The genesis readers raise `GenesisHashMismatch`;
`read_genesis_files` wraps every error in `CardanoProtocolInstantiationError`
with the Haskell constructor name, as `mkSomeConsensusProtocolCardano` does.
The Byron genesis is parsed with a port of canonical-json's own grammar, not
Python's `json`, because the two accept different files and render them to
different bytes (and so different hashes).

#### Command line

::: vibe.cardano.node.parsers
    options:
      show_source: false
      members_order: source

#### Legacy `config.json` (POM)

::: vibe.cardano.node.pom
    options:
      show_source: false
      members_order: source

#### Envelope `config.json` (cardano-config)

::: vibe.cardano.node.cardano_config
    options:
      show_source: false
      members_order: source

#### Byron genesis and credentials

::: vibe.cardano.node.protocol.byron
    options:
      show_source: false
      members_order: source

#### Checkpoints

::: vibe.cardano.node.protocol.checkpoints
    options:
      show_source: false
      members_order: source

#### Reading the protocol files

::: vibe.cardano.node.protocol.cardano
    options:
      show_source: false
      members_order: source

#### Entry point

::: vibe.cardano.node.__main__
    options:
      show_source: false
      members_order: source

#### Runtime configuration

The runtime record `run_node` takes, built from the resolved configuration and
the checked genesis files.

::: vibe.cardano.node.config
    options:
      show_source: false
      members_order: source
