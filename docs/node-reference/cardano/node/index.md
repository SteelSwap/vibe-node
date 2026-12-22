# Node

Node orchestration — the 3-thread model, forge loop, peer management, and the NodeKernel consensus state.

## Architecture

The node runs as 3 OS threads coordinated via STM (Software Transactional Memory):

- **Thread 1 (main):** Forge loop — slot-by-slot leadership check and block production
- **Thread 2 (daemon):** Receive — peer connections, chain-sync/block-fetch clients
- **Thread 3 (daemon):** Serve — inbound connections, chain-sync/block-fetch servers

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

## Modules

### Node Kernel API (contract)

The `NodeKernel` and `NodeKernelArgs` records copied field by field from `Ouroboros.Consensus.NodeKernel`, with `initNodeKernel` and the TxSubmission mempool reader/writer. M7.8.18 rewrites `vibe.cardano.node.kernel` as this record.

::: vibe.cardano.node.kernel_api
    options:
      show_source: false
      members_order: source

### Forge Loop

Slot-by-slot leader check and block forging. Runs as a sync OS thread, wakes on slot boundaries or block arrival.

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
