# CLI Reference

The `vibe-node` CLI is built on [Typer](https://typer.tiangolo.com/) and provides a unified interface for infrastructure management, data ingestion, and database operations.

## Top Level

```
vibe-node [OPTIONS]
```

| Option | Description |
|--------|-------------|
| `--version`, `-v` | Show version and exit |
| `--help` | Show help and exit |

## Running the node: `run`

The node is started exactly as `cardano-node run` (cardano-node 11.2.4) is started:
the same flags, the same `config.json`, the same `topology.json`. A command line
that works for a Haskell node works for vibe-node.

```bash
# The entry point (Docker images and devnets use this form)
.venv/bin/python -m vibe.cardano.node run --config config.json --topology topology.json \
    --database-path db --socket-path node.socket --host-addr 0.0.0.0 --port 3001

# The same, through the vibe-node CLI
vibe-node run --config config.json --topology topology.json --database-path db

# The version, as `cardano-node version` / `cardano-node --version` print it
.venv/bin/python -m vibe.cardano.node version
```

The command line is parsed in `vibe.cardano.node.parsers` (Haskell:
`Cardano.Node.Parsers.nodeRunParser` over cardano-config's option parsers), the
configuration resolved in `vibe.cardano.node.pom` and
`vibe.cardano.node.cardano_config` (Haskell: `Cardano.Node.Configuration.POM`,
`CardanoConfigResolve`, `CardanoConfigAdapter`).

### Flags

Options may come in any order, as `--flag VALUE` or `--flag=VALUE`. Giving an
option twice, two alternatives of one choice, or anything that is not an option
is an error (exit status 1), as with optparse-applicative.

| Flag | Default | Meaning | vibe-node |
|------|---------|---------|-----------|
| `--config FILEPATH` | `configuration/cardano/mainnet-config.json` | The node configuration, either dialect (below) | supported |
| `--topology FILEPATH` | `configuration/cardano/mainnet-topology.json` | The peer topology | supported: read at start-up as `readTopologyFileOrError` does, after the genesis files and before the database opens (a refused file exits 1 with Haskell's text); the node dials its local roots, public roots and `bootstrapPeers` (SRV entries are skipped with a warning). See the [networking subsystem](../development/subsystems/networking.md#the-node-reads-it-m7210b-vnode-588) |
| `--database-path FILEPATH` | `mainnet/db/` (or the config's `DatabasePath`) | One directory for all databases, in the Haskell layout (`immutable/`, `volatile/`, `ledger/`, `protocolMagicId`): a Haskell node's database or a Mithril download is opened in place | supported |
| `--immutable-database-path FILEPATH` + `--volatile-database-path FILEPATH` | | Split database directories | refused |
| `--validate-db` | off | Validate every on-disk block at startup | refused |
| `--socket-path FILEPATH` | none | The node-to-client socket | supported |
| `--host-addr IPV4` | all addresses | Node-to-node listening address | supported |
| `--host-ipv6-addr IPV6` | all addresses | Node-to-node IPv6 listening address | supported (one address family at a time) |
| `--port PORT` | `0` (an ephemeral port) | Node-to-node listening port; decimal, 0 to 65535 | supported |
| `--shelley-kes-key FILEPATH` | | KES signing key (text envelope) | supported |
| `--shelley-kes-agent-socket SOCKET_FILEPATH` | | Take the KES key from a KES agent | refused (no KES-agent client) |
| `--shelley-vrf-key FILEPATH` | | VRF signing key | supported; as in Haskell (`checkVRFFilePermissions`), any "other" permission bit on the file refuses the start and a "group" bit prints a warning, so keep it at mode `0600` |
| `--shelley-operational-certificate FILEPATH` | | Operational certificate | supported |
| `--bulk-credentials-file FILEPATH` | | JSON list of `[opcert, vrf, kes]` envelopes | read; more than one credential is refused |
| `--byron-delegation-certificate FILEPATH`, `--byron-signing-key FILEPATH` | | Byron (PBFT) credentials | read and checked as a pair, not used (no Byron forging) |
| `--shelley-bls-key FILEPATH` | | BLS key | ignored, as cardano-node 11.2.4 ignores it (it only selects the block-producer defaults of an envelope configuration) |
| `--start-as-non-producing-node` | off | Read the credentials but do not forge | supported |
| `--tracer-socket-network-accept/-connect HOST:PORT`, `--tracer-socket-path-accept/-connect FILEPATH` | | Trace forwarding | refused |
| `--shutdown-ipc FD`, `--shutdown-on-slot-synced SLOT`, `--shutdown-on-block-synced BLOCK` | | Shutdown triggers | refused |
| `--grpc-enable`, `--grpc-socket-path`, `--grpc-listen-address`, `--grpc-listen-port`, `--grpc-tls-*` | | The gRPC server | parsed; enabling it is refused |
| `--mempool-capacity-override BYTES`, `--no-mempool-capacity-override` | | Deprecated; set `MempoolCapacityBytesOverride` instead | legacy configuration only, as in Haskell, which also prints a deprecation warning; `BYTES` is read with Haskell's `Read` (hexadecimal and octal accepted, out-of-range values wrap) |
| `--delegation-certificate`, `--signing-key`, `--non-producing-node` | | Deprecated aliases | legacy configuration only, as in Haskell |

"Refused" means the node prints why and exits with status 1 before opening a
socket, instead of running without the requested behaviour. The full list is
the gap entry *Node configuration: Haskell settings vibe-node refuses at
startup*, which also lists the settings that are parsed and checked but not yet
acted on, with the module that will wire each.

### `config.json`: two dialects

As cardano-node 11.2.4 does, vibe-node reads two dialects and tells them apart by
the top-level `Configuration` key:

- **Envelope** (`{"$schema", "Version", "MinNodeVersion", "Configuration": {...}}`,
  the format of the official 11.2.x files): sections `Protocol`, `Storage`,
  `Network`, `LocalConnections`, `Mempool`, `Consensus`, `Testing`, laid over the
  relay or block-producer defaults (any credential flag selects the latter).
  Every genesis file must come with its hash, and every file is read and checked
  while the configuration is parsed. The deprecated flags above are an error with
  an envelope, as in Haskell.
- **Legacy** (flat keys such as `ShelleyGenesisFile`, `TargetNumberOfRootPeers`,
  `LastKnownBlockVersion-Major`): defaults, then the file, then the command line.
  The file's paths are relative to the file's directory. The genesis hashes are
  checked when the protocol is instantiated.

Checks done exactly as in Haskell include: the three `MempoolTimeout*` keys are
all set or all unset (all unset gives soft 1 s, hard 1.5 s, capacity 5 s); the
peer-selection targets must satisfy `sanePeerSelectionTargets`;
`ExperimentalHardForksEnabled` gates the Dijkstra genesis and the
`TestDijkstraHardForkAt*` keys; `CheckpointsFile` is read and checked against
`CheckpointsFileHash` (vibe-node does not enforce the checkpoints).
`RequiresNetworkMagic`, the `Test<Era>HardForkAtEpoch`/`AtVersion` keys, the
mempool, LedgerDB and network settings are parsed and checked but not yet acted
on; the gap entry names the module that wires each.

`ConsensusMode: GenesisMode` parses (the official mainnet and preview files use
it) and is then refused: vibe-node implements Praos mode only, until Genesis
mode lands ([M7.3.19](../development/genesis-mode.md)). Use a copy of the
file with `"ConsensusMode": "PraosMode"` and without `LowLevelGenesisOptions`
(valid only in Genesis mode); nothing else changes, so every hash still holds.
The preview compose file's `genesis-init` service makes that copy with `jq`.
`LowLevelGenesisOptions` is already parsed and checked as cardano-node does,
in every mode, and resolved with `mkGenesisConfig` (M7.3.19a; see
[the Genesis configuration](../development/subsystems/consensus.md#the-genesis-configuration-m7319a-vnode-784)).

### Genesis hashes

| File | Hash checked |
|------|--------------|
| Byron genesis | blake2b-256 of the canonical-JSON rendering (keys sorted, no whitespace), parsed with canonical-json's own grammar: bytes read as Latin-1, only `\"` and `\\` escapes, integers of at most 15 digits, duplicate keys kept |
| Shelley, Alonzo, Conway, Dijkstra genesis | blake2b-256 of the file bytes |
| Checkpoints file | blake2b-256 of the file bytes |

The node then decodes each file with a typed decoder that follows the Haskell
`FromJSON` instance field by field, in the same order and with aeson's error
paths (`Error in $.protocolParams.rho: Value is outside of bounds: 2 % 1`).
JSON is read as aeson reads it: every number is an exact `Scientific`, and a key
repeated in one object keeps its *first* value (Python's `json` would keep the
last; cardano-node 11.2.4 refuses a Shelley genesis whose first `securityParam`
is 0 and starts one whose last is 0). The node then
builds `CardanoProtocolParams` from them as `mkSomeConsensusProtocolCardano`
does (`vibe.cardano.consensus.hardfork.cardano.protocol_params`):

| Piece | Value |
|-------|-------|
| Network magic, system start | the Byron genesis's `protocolConsts.protocolMagic` and `startTime` (the hard-fork combinator takes both from its first era) |
| Praos parameters | the Shelley genesis: `securityParam` (a `NonZero`: 0 is refused), `activeSlotsCoeff`, `epochLength`, `slotLength` (floored to the microsecond), `slotsPerKESPeriod` |
| Initial Praos nonce | the Shelley genesis hash |
| Hard-fork triggers | `Test<Era>HardForkAtEpoch` when set, else the era's first protocol version (Shelley 2, Allegra 3, Mary 4, Alonzo 5, Babbage 7, Conway 9) |
| Declared protocol version | 11.6, or 12.0 with `ExperimentalHardForksEnabled`; headers above its major are `ObsoleteNode` |
| Ledger transition config | the Shelley, Alonzo and Conway genesis records |

A bad file stops the node with the lines cardano-node 11.2.4 prints, with
`vibe-node:` for `cardano-node:`. In the legacy dialect that is the error's
`Show` and its `prettyError`:

```text
CardanoProtocolInstantiationError (CardanoProtocolInstantiationShelleyGenesisReadError (GenesisHashMismatch "<actual>" "<expected>"))
vibe-node: Shelley related: Wrong genesis file: the actual hash is "<actual>", but the expected genesis hash given in the node configuration file is "<expected>"
```

In the envelope dialect cardano-config reports it while parsing the configuration:

```text
vibe-node: Error parsing the cardano-node configuration (section "Protocol") in <dir>/shelley-genesis.json:
  Error in $.ShelleyGenesisFile: GenesisHashMismatch "<dir>/shelley-genesis.json" Mismatch (RelEQ) {supplied: "<actual>", expected: "<expected>"}
```

The Byron `blockVersionData.slotDuration` is a canonical-JSON string read
with GHC's `Read Natural` (cardano-prelude's `FromJSON m Natural` is
`parseJSString (readEither . Text.unpack)`), ported from base 4.18.3.0 in
`vibe.cardano.node.protocol._ghc_read`. So `" 20000 "`, `"(20000)"`,
`"0x4e20"`, `"0o47040"` and `"-0"` are read (the last as 0); `"0b…"`, `"+20000"`,
`"-1"`, `"2e4"`, `"20000.0"` and `""` are refused with
`seActual = Just "Failed to parse value from JSString <s>\nParser failed with error: Prelude.read: no parse"`.
`tests/conformance/vectors/node/genesis/read_natural.json` holds GHC 9.6.7's
answer for 3000 further strings (`genesis_oracle read-natural`).

Zero era parameters that Haskell only divides by once its database is open
(a Byron `slotDuration` of `"0"`, a Shelley `slotLength` below a microsecond,
a Shelley `epochLength` of 0) stop vibe at start-up with the same text:
`vibe-node: Ratio has zero denominator` or `vibe-node: divide by zero`. When
the epoch length and a slot length are both zero, 11.2.4 prints
`divide by zero`, and so does vibe.

The goldens of every case (hash mismatch, missing file, `k = 0`, malformed
fields, malformed dates, repeated keys, zero era parameters, Byron
`slotDuration` strings, both dialects) are in
`tests/conformance/vectors/node/genesis/errors.json`, recorded with
`python -m vibe.tools.oracle.genesis_oracle errors` (its `meta` names the
image and image ID); the cases whose text still
differs (JSON syntax errors, malformed `initialFunds` addresses and values,
malformed Byron balances and delegations) are listed in the gap analysis. The reader keeps the configuration dialects behind
`build_node_configuration`, so cardano-config's format 4 (cardano-node 11.3)
can be added there without touching the genesis readers.

### Environment variables

Configuration does not come from the environment. These variables are still
read, each by the module that owns it, until that module replaces it.
`VIBE_MITHRIL_SNAPSHOT_PATH` is gone since M7.2.7: `--database-path` is the
Mithril download (a Haskell-layout database), opened in place. `VIBE_STRICT_SYNC`
is gone since M7.7.12c: nothing read it after the legacy block processor was
deleted.

| Variable | Read by | Until |
|----------|---------|-------|
| `VIBE_LEDGER_ORACLE_CONFIG`, `VIBE_ERROR_LOG` | run loop and sync | their owners' rework |
| `VIBE_LOG_FORMAT` | logging | |
| `VIBE_TRACE_ADD_BLOCK` | the ChainDB (`1`: log every change of the selected chain, Haskell's `TraceAddBlockEvent` `AddedToCurrentChain` / `SwitchedToAFork`; read by the devnet kill-cycle harness) | the tracing port reads `TraceOptions` |

---

## vibe-node infra

Docker Compose infrastructure management.

### infra up

```
vibe-node infra up [OPTIONS]
```

Start the full Docker Compose stack (ParadeDB, Ollama, PaddleOCR, Mithril, cardano-node 11.2.4).

| Option | Default | Description |
|--------|---------|-------------|
| `--detach / --no-detach`, `-d` | `--detach` | Run in background |

```bash
# Start everything in background
vibe-node infra up

# Start in foreground (see all logs)
vibe-node infra up --no-detach
```

### infra down

```
vibe-node infra down [OPTIONS]
```

Stop the Docker Compose stack.

| Option | Default | Description |
|--------|---------|-------------|
| `--volumes`, `-v` | `false` | Also remove Docker volumes (destroys all data) |

```bash
# Stop services, keep data
vibe-node infra down

# Stop services and destroy all volumes
vibe-node infra down --volumes
```

### infra status

```
vibe-node infra status
```

Show status of all Docker services. Equivalent to `docker compose ps`.

### infra logs

```
vibe-node infra logs [SERVICE] [OPTIONS]
```

View logs from Docker services.

| Argument/Option | Default | Description |
|----------------|---------|-------------|
| `SERVICE` | all | Service name (e.g. `paradedb`, `ollama`). Omit for all services |
| `--follow`, `-f` | `false` | Follow log output |
| `--tail`, `-n` | `50` | Number of lines to show |

```bash
# Last 50 lines from all services
vibe-node infra logs

# Follow ParadeDB logs
vibe-node infra logs paradedb --follow

# Last 200 lines from Ollama
vibe-node infra logs ollama --tail 200
```

---

## vibe-node ingest

Data ingestion commands. All ingest commands require the Docker infrastructure to be running (`vibe-node infra up`).

### ingest issues

```
vibe-node ingest issues [OPTIONS]
```

Ingest GitHub issues and PRs with full discussion threads via GraphQL.

**Requires** `GITHUB_TOKEN` environment variable (or in `.env` file).

| Option | Default | Description |
|--------|---------|-------------|
| `--repo`, `-r` | all 7 repos | Single repo to ingest (e.g. `IntersectMBO/cardano-node`) |
| `--limit`, `-n` | unlimited | Max issues/PRs per repo |
| `--rescan` | off | Re-fetch all items to check for new comments (skips re-embedding if comment count unchanged) |

```bash
# Ingest everything
vibe-node ingest issues

# Test with 10 items from one repo
vibe-node ingest issues --repo IntersectMBO/cardano-node --limit 10

# Update existing items with new comments
vibe-node ingest issues --rescan
```

### ingest specs

```
vibe-node ingest specs [OPTIONS]
```

Ingest spec documents from vendor submodules.

| Option | Default | Description |
|--------|---------|-------------|
| `--format`, `-f` | all formats | Only ingest this format: `markdown`, `cddl`, `latex`, `agda`, `pdf` |
| `--source`, `-s` | all sources | Only ingest sources matching this substring (checks repo, era, glob) |
| `--limit`, `-n` | unlimited | Max files per source |
| `--history` | off | Walk git commit history for versioned spec tracking (slow) |

```bash
# Ingest everything
vibe-node ingest specs

# Only markdown specs
vibe-node ingest specs --format markdown

# Only Ouroboros consensus specs
vibe-node ingest specs --source consensus

# Test LaTeX conversion with 2 files from ledger
vibe-node ingest specs --format latex --source ledger --limit 2
```

### ingest code

```
vibe-node ingest code [OPTIONS]
```

Index Haskell and Agda source code from vendor submodules by release tag.

By default each repo is indexed at its most recent release tags (the tag
patterns and per-repo caps in `vibe.tools.ingest.config`). `--pinned` indexes
exactly the refs that `vendor/pins.toml` pins for the node target: each pin's
tag, or its commit when it has no tag. A second checkout of the same upstream
repo, such as `vendor/cardano-ledger-protocol`, is indexed through that repo.
`--ref` indexes named tags or commits of one repo. A ref the submodule does not
have is an error; fetch it first. Indexed refs are skipped on a re-run.

| Option | Default | Description |
|--------|---------|-------------|
| `--repo`, `-r` | all 7 repos | Single repo to ingest (e.g. `cardano-ledger`); an unknown name is an error |
| `--limit`, `-n` | unlimited | Max not-yet-indexed tags per repo, oldest first |
| `--pinned` | off | Index exactly the `vendor/pins.toml` refs |
| `--ref` | none | Index exactly this tag or commit; repeatable, needs `--repo` |

```bash
# Index every repo at its recent release tags
vibe-node ingest code

# Index the node target's pinned refs only
vibe-node ingest code --pinned

# Two named tags of one repo
vibe-node ingest code --repo cardano-node --ref 11.2.4 --ref 11.3.0
```

The command checks out each ref inside the submodule, so run it in a worktree
of its own, not in a checkout other work is using.

---

## vibe-node db

Database management commands.

### db status

```
vibe-node db status
```

Show row counts for all 6 tables. Useful for verifying ingestion progress.

```bash
$ vibe-node db status
  table_name          | count
 ---------------------+-------
  code_chunks         | 45230
  github_issue_comments | 12841
  github_issues       |  3206
  github_pr_comments  | 28412
  github_pull_requests |  4105
  spec_documents      |  2847
```

### db reset

```
vibe-node db reset [OPTIONS]
```

Drop all tables and recreate the database schema. **This is destructive.** Requires double confirmation unless `--force` is used.

| Option | Default | Description |
|--------|---------|-------------|
| `--yes`, `-y` | `false` | Skip first confirmation prompt |
| `--force`, `-f` | `false` | Skip ALL confirmations (for scripts) |

```bash
# Interactive (two confirmations)
vibe-node db reset

# Skip first confirmation
vibe-node db reset --yes

# No confirmations (CI/scripts)
vibe-node db reset --force
```

### db snapshot

```
vibe-node db snapshot
```

Create a `pg_dump` snapshot of the ParadeDB database. Snapshots are saved to `snapshots/` with a timestamp filename and zstd compression.

```bash
$ vibe-node db snapshot
Creating snapshot: snapshots/vibenode_20260315_143022.dump
Snapshot saved: snapshots/vibenode_20260315_143022.dump (127.3 MB)
```

### db restore

```
vibe-node db restore SNAPSHOT_FILE [OPTIONS]
```

Restore the database from a `pg_dump` snapshot. **This replaces all existing data.**

| Argument/Option | Description |
|----------------|-------------|
| `SNAPSHOT_FILE` | Path to `.dump` file (required) |
| `--force`, `-f` | Skip confirmation |

```bash
# Interactive
vibe-node db restore snapshots/vibenode_20260315_143022.dump

# Non-interactive
vibe-node db restore snapshots/vibenode_20260315_143022.dump --force
```

### db search

```
vibe-node db search QUERY [OPTIONS]
```

Search the knowledge base using BM25 + vector fusion (Reciprocal Rank Fusion). Embeds the query via Ollama, runs a BM25 full-text search and an HNSW approximate nearest-neighbor search in parallel, then merges results with RRF for the final ranked list. Upgraded from ILIKE in M0.6.

| Argument/Option | Default | Description |
|----------------|---------|-------------|
| `QUERY` | required | Search query text |
| `--table`, `-t` | `all` | Table to search: `spec_doc`, `code`, `issue`, `issue_comment`, `pr`, `pr_comment`, or `all` |
| `--limit`, `-n` | `10` | Max results |

```bash
# Search everything
vibe-node db search "UTxO validation"

# Search only specs
vibe-node db search "block header" --table spec_doc

# Search code with more results
vibe-node db search "applyBlock" --table code --limit 20
```

### db create-indexes

```
vibe-node db create-indexes
```

Create BM25 (pg_search) and HNSW (pgvector) indexes on all 6 knowledge base tables. Run once after initial data ingestion. Safe to re-run: BM25 indexes are dropped and recreated, HNSW indexes use `IF NOT EXISTS`.

```bash
vibe-node db create-indexes
```

### db xref add

```
vibe-node db xref add SOURCE_TYPE SOURCE_ID TARGET_TYPE TARGET_ID RELATIONSHIP [OPTIONS]
```

Add a cross-reference between two entities in the knowledge base.

| Option | Description |
|--------|-------------|
| `--confidence`, `-c` | Confidence score 0.0-1.0 (default: 1.0) |
| `--notes` | Optional notes about the relationship |
| `--by` | Who created the reference (default: "manual") |

Relationship types: `implements`, `tests`, `discusses`, `references`, `contradicts`, `extends`, `derivedFrom`, `supersedes`, `requires`, `trackedBy`

### db xref query

```
vibe-node db xref query ENTITY_TYPE ENTITY_ID [OPTIONS]
```

Query all cross-references involving an entity (as source or target). Shows both outgoing relationships and incoming (inverse) relationships.

| Option | Description |
|--------|-------------|
| `--rel`, `-r` | Filter by relationship type |
| `--target`, `-t` | Filter by target entity type |

### db xref coverage

```
vibe-node db xref coverage [OPTIONS]
```

Show spec coverage report — which spec rules have implementations, tests, gaps documented, and which are uncovered.

| Option | Description |
|--------|-------------|
| `--subsystem`, `-s` | Filter by subsystem |
| `--era`, `-e` | Filter by era |

### db test-specs list

```
vibe-node db test-specs list [OPTIONS]
```

List planned test specifications from the knowledge base.

| Option | Description |
|--------|-------------|
| `--subsystem`, `-s` | Filter by subsystem |
| `--phase`, `-p` | Filter by implementation phase |
| `--type`, `-t` | Filter by test type (unit, property, replay, conformance, integration) |
| `--priority` | Filter by priority (critical, high, medium, low) |
| `--limit`, `-n` | Max results (default: 50) |

---

## vibe-node research

Research and analysis commands for the PydanticAI rule extraction pipeline.

### research reset

```
vibe-node research reset [OPTIONS]
```

Clear all research pipeline output for a clean re-extraction. Deletes from: `spec_sections`, `cross_references`, `gap_analysis`, `test_specifications`. Also resets `extraction_processed` markers on `spec_documents`.

| Option | Description |
|--------|-------------|
| `--yes`, `-y` | Skip first confirmation |
| `--force`, `-f` | Skip ALL confirmations (for scripts) |

### research extract-rules

```
vibe-node research extract-rules SUBSYSTEM [OPTIONS]
```

Run the 4-stage agentic pipeline for a subsystem. Use `all` to run all 10 subsystems sequentially.

1. **Rule Extraction** (Opus 4.6) — LLM reads spec chunks, extracts structured rules
2. **Semantic Search** (Ollama) — Vector search for candidate production code AND test code separately
3. **Link Evaluation** (Sonnet 4.5) — LLM evaluates each candidate; continuation search if >60% link
4. **Gap Detection + Test Proposals** (Opus 4.6) — Compares spec vs code, includes existing Haskell tests as context

| Option | Description |
|--------|-------------|
| `--limit`, `-n` | Max spec chunks to process per subsystem |
| `--concurrency`, `-c` | Chunks to process in parallel (default: 3) |

Valid subsystems: `all`, `networking`, `miniprotocols-n2n`, `miniprotocols-n2c`, `consensus`, `ledger`, `plutus`, `serialization`, `mempool`, `storage`, `block-production`

Requires AWS credentials (Bedrock) or `ANTHROPIC_API_KEY`. Override models via `EXTRACTION_MODEL` and `LINKING_MODEL` env vars.

```bash
# Run all subsystems
vibe-node research extract-rules all -c 5

# Run one subsystem
vibe-node research extract-rules serialization

# Clean re-extraction
vibe-node research reset --force
vibe-node research extract-rules all -c 5
vibe-node research qa-validate all -c 10
```

### research qa-validate

```
vibe-node research qa-validate SUBSYSTEM [OPTIONS]
```

QA validation of extracted rules, gaps, and cross-references. Use `all` to validate all subsystems.

| Option | Description |
|--------|-------------|
| `--limit`, `-n` | Max entries to validate per subsystem |
| `--concurrency`, `-c` | Parallel validations (default: 5) |
| `--gaps-only` | Only validate gaps, skip xref checks |
| `--xrefs-only` | Only validate cross-references, skip gaps |

---

## Key Files

| File | Purpose |
|------|---------|
| `src/vibe_node/cli.py` | Main CLI app, db, ingest, and research commands |
| `src/vibe_node/cli_infra.py` | Infra commands, db snapshot/restore/search |
| `src/vibe_node/cli_xref.py` | Cross-reference and test-specs CLI commands |
| `packages/vibe-tools/src/vibe/tools/db/pool.py` | Shared asyncpg connection pool (CLI + MCP) |
| `packages/vibe-tools/src/vibe/tools/db/spec_sections.py` | Spec sections CRUD |
| `packages/vibe-tools/src/vibe/tools/db/xref.py` | Cross-references CRUD + coverage analysis |
| `packages/vibe-tools/src/vibe/tools/db/test_specs.py` | Test specifications CRUD |
| `packages/vibe-tools/src/vibe/tools/research/pipeline.py` | PydanticAI 4-stage extraction pipeline |
| `packages/vibe-tools/src/vibe/tools/research/models.py` | Pydantic models for pipeline I/O |
| `packages/vibe-tools/src/vibe/tools/mcp/search_server.py` | FastMCP search server (6 read-only tools) |
