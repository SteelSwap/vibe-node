# Code Indexing Pipeline

The code indexing pipeline parses Haskell and Agda source code from the vendor submodules at every release tag, producing function-level chunks stored in ParadeDB's `code_chunks` table. This gives us searchable, era-tagged access to every function in the Cardano reference implementation across its entire release history.

## Pipeline Overview

```mermaid
flowchart TD
    A[Discover release tags] --> B[Filter by tag pattern]
    B --> C{Tag already\ningested?}
    C -->|Yes| D[Skip]
    C -->|No| E[git checkout tag]
    E --> F[Find all .hs files]
    F --> G[Parse with tree-sitter-haskell]
    G --> H[Extract declarations]
    H --> I[Infer era from module/path]
    I --> J[Build embed_text with context]
    J --> K[Embed via Ollama]
    K --> L[(ParadeDB\ncode_chunks)]
    L --> M[Restore original HEAD]
```

After processing all pending tags for a repo, the pipeline restores the submodule to its original HEAD commit. The working tree is always left clean.

## Tracked Repositories

| Repo Name | Submodule Path | Tag Pattern | Pinned release (11.2.4 set) |
|-----------|---------------|-------------|--------------|
| cardano-node | `vendor/cardano-node` | `^\d+\.\d+\.\d+$` | `11.2.4` |
| cardano-ledger | `vendor/cardano-ledger` | `^cardano-ledger-spec-\|^release/\|^cardano-ledger-<pkg>-\d\|^cardano-protocol-\d` | `cardano-ledger-conway-1.24.0.2` |
| ouroboros-network | `vendor/ouroboros-network` | `^ouroboros-network-\d` | `ouroboros-network-2.1.1.0` |
| ouroboros-consensus | `vendor/ouroboros-consensus` | `^ouroboros-consensus-\d\|^release-ouroboros-consensus` | `release-ouroboros-consensus-5.5.0.0` |
| plutus | `vendor/plutus` | `^\d+\.\d+\.\d+\.\d+$` | `1.71.0.0` |
| formal-ledger-specs | `vendor/formal-ledger-specs` | `^conway-v` | `master` @15b60af6 (no release) |
| cardano-base | `vendor/cardano-base` | `^cardano-crypto-(class\|praos)-\d` | @c42ce806 (crypto-class 2.6.0.1) |

`vendor/cardano-ledger-protocol` is a second checkout of cardano-ledger at `cardano-protocol-0.2.0.3`, the version the 11.2.4 node uses. It is not indexed separately, because its tags are indexed through `vendor/cardano-ledger`. `vendor/cardano-base-leios` is a shallow second checkout of cardano-base at `cardano-crypto-leios-0.3.0.0`; only the Leios committee types are read from it, and it is not indexed. `vendor/typed-protocols` (typed-protocols 1.2.2.0, the mini-protocol drivers) is read directly and not indexed yet. Nor are `vendor/serialise` (serialise 0.2.6.1) and `vendor/sop-extras` (sop-extras 0.4.2.0), two shallow read-only checkouts. The pins themselves live in `vendor/pins.toml`; see [Development Workflow](../workflow.md#vendored-haskell-sources-and-version-tracking).

The newest release the index must contain is `release_tag = '11.2.4'` for cardano-node; check it with `SELECT DISTINCT release_tag FROM code_tag_manifest WHERE repo = 'cardano-node'`.

### The index at the 11.2.4 pins (M7.0.1, checked 2026-12-28)

Every indexed pin in `vendor/pins.toml` is in `code_tag_manifest`. Each one is at exactly its pinned commit (`code_chunks.commit_hash`), and every chunk has its embedding. The check below was run read-only against the project's ParadeDB (`docker compose` service `paradedb`) on 2026-12-28:

| repo | release_tag (pin) | `code_tag_manifest` rows | `code_chunks` rows | commit | chunks without an embedding |
|---|---|---|---|---|---|
| cardano-node | `11.2.4` | 3,951 | 4,277 | `206291115de9` | 0 |
| ouroboros-consensus | `release-ouroboros-consensus-5.5.0.0` | 8,545 | 10,036 | `88ae3dbc2038` | 0 |
| ouroboros-network | `ouroboros-network-2.1.1.0` | 4,603 | 5,055 | `f4bf3dd06655` | 0 |
| cardano-ledger | `cardano-ledger-conway-1.24.0.2` | 12,235 | 15,829 | `8af7a3a915a2` | 0 |
| cardano-ledger | `cardano-protocol-0.2.0.3` | 12,234 | 15,828 | `526942ec923c` | 0 |
| cardano-base | `c42ce806…` (untagged pin) | 1,569 | 2,070 | `c42ce806b7be` | 0 |
| cardano-base | `cardano-crypto-leios-0.3.0.0` | 1,579 | 2,080 | `242f1ebde40b` | 0 |
| plutus | `1.71.0.0` | 43,656 | 44,934 | `261766ad1d58` | 0 |
| formal-ledger-specs | `15b60af6…` (no release) | 226 | 245 | `15b60af624de` | 0 |

```sql
SELECT repo, release_tag, count(*) FROM code_tag_manifest
WHERE release_tag IN ('11.2.4', 'release-ouroboros-consensus-5.5.0.0', 'ouroboros-network-2.1.1.0',
  'cardano-ledger-conway-1.24.0.2', 'cardano-protocol-0.2.0.3', '1.71.0.0',
  'cardano-crypto-leios-0.3.0.0', 'c42ce806b7be04108982de6b9cedbbd70caab6c2',
  '15b60af624de190ad6c27841377a31dd227d0ec6')
GROUP BY repo, release_tag ORDER BY repo;
-- and, per pin, the commit and the embeddings:
SELECT repo, release_tag, min(commit_hash), count(DISTINCT commit_hash), count(*),
       count(*) FILTER (WHERE embedding IS NULL)
FROM code_chunks WHERE release_tag IN (...) GROUP BY repo, release_tag;
```

So the re-run this page used to list as owed needs no new ingest: `ingest code` skips tags already in the manifest and reuses embeddings by `content_hash`, and nothing is missing. To check a database of your own, or after a pin bump, fetch each pinned tag into its indexed checkout first, because a fresh checkout has no tags: `git -C vendor/<repo> fetch --no-tags <pin repo URL> refs/tags/<tag>:refs/tags/<tag>`. Then run `docker compose up -d paradedb`, `uv run vibe-node ingest code --pinned` and the query above.

Tag patterns are compiled regex in `packages/vibe-tools/src/vibe/tools/ingest/config.py`. They filter out pre-release tags, component sub-tags, and other noise that would bloat the index without adding value.

## tree-sitter-haskell Parsing

The parser extracts top-level declarations from every `.hs` file using tree-sitter-haskell. These are the node types recognized:

| Node Type | What It Captures |
|-----------|-----------------|
| `function` | Top-level function definitions (multi-equation grouped) |
| `bind` | Pattern bindings at the top level |
| `data_type` | `data` declarations |
| `newtype` | `newtype` declarations |
| `type_synomym` | `type` aliases (note: typo is in the grammar) |
| `type_family` | Type family declarations |
| `data_family` | Data family declarations |
| `class` | Type class declarations |
| `instance` | Type class instance declarations |
| `deriving_instance` | Standalone deriving instances |
| `foreign_import` | FFI import declarations |
| `foreign_export` | FFI export declarations |
| `pattern_synonym` | Pattern synonym declarations |
| `kind_signature` | Kind signature declarations |

### Multi-Equation Grouping

Haskell functions defined by pattern matching produce multiple consecutive `function` nodes with the same name. The parser groups these into a single chunk spanning from the first equation to the last. The chunk content includes all equations.

### Signature Attachment

Type signatures (`name :: Type -> Type`) are collected in a first pass and attached to the corresponding function definition in the second pass. They are stored in the `signature` field rather than as separate chunks, keeping the function and its type together.

### Minimum Size Filter

Chunks smaller than 2 lines are skipped unless they have a type signature attached. This filters out trivial one-liner bindings that add noise without value.

## Agda Parsing

For the `formal-ledger-specs` repo, an Agda parser (`agda_parser.py`) handles `.agda` and `.lagda` (literate Agda) files using regex-based extraction:

- Extracts `data`, `record`, type signatures (`name : Type`), and function definitions
- Handles literate Agda code blocks (`\begin{code}` / `\end{code}`), skipping hidden blocks
- Dedents code blocks to normalize indentation
- Module name extracted from `module ... where` line

This runs alongside tree-sitter Haskell parsing — the code ingestor detects file extension and routes to the appropriate parser.

## Era Inference

Every chunk is tagged with a Cardano era based on its module name and file path. Module-name patterns are checked first, then file-path patterns as a fallback. If neither matches, the era defaults to `"generic"`.

### Module Name Patterns

| Pattern | Era |
|---------|-----|
| `Cardano.Ledger.Byron` or `.Byron` | byron |
| `Cardano.Ledger.Allegra` | allegra |
| `Cardano.Ledger.ShelleyMA` or `Cardano.Ledger.Mary` | mary |
| `Cardano.Ledger.Shelley` or `Shelley.Spec` | shelley |
| `Cardano.Ledger.Alonzo` | alonzo |
| `Cardano.Ledger.Babbage` | babbage |
| `Cardano.Ledger.Conway` | conway |
| `Ouroboros.Consensus` | consensus |
| `Ouroboros.Network` | network |
| `PlutusCore` or `UntypedPlutusCore` | plutus |

### File Path Patterns (Fallback)

Directory names like `/byron/`, `/shelley/`, `/alonzo/`, `/plutus-core/`, `/consensus/`, `/network/` are matched case-insensitively against the file path when no module-name pattern hits.

## Idempotency Strategy

Deduplication operates at the **tag level**: before processing any tag, the pipeline queries for all distinct `release_tag` values already stored for that repo. Tags that are already present are skipped entirely. This means:

- Re-running the pipeline is safe and picks up only new tags
- If a tag was partially ingested (crash mid-way), re-running will attempt it again since partial tags are committed in 100-chunk batches
- Individual chunks have a unique constraint on `(repo, release_tag, file_path, function_name, content_hash)` with `ON CONFLICT DO NOTHING`
- **Content-hash dedup**: before embedding, checks if identical content exists at any previous tag — if so, reuses the embedding (no Ollama call). Dramatically reduces embedding cost for stable functions across releases.
- **Code tag manifest**: a separate `code_tag_manifest` table records `(repo, tag, file, function, content_hash)` for every function at every tag, enabling versioned codebase queries ("what existed at version X", "when was function Y removed").

## embed_text Construction

Each chunk's embedding is generated from a structured text that includes context beyond the raw source code:

```
Codebase: cardano-ledger
File: eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Utxo.hs
Module: Cardano.Ledger.Shelley.Rules.Utxo
Function: validateUtxo
validateUtxo :: ... -> ... -> ...
<function body>
```

This contextual embedding allows vector search to distinguish between identically-named functions in different modules or codebases.

## CLI Usage

```bash
# Index all repos
vibe-node ingest code

# Single repo
vibe-node ingest code --repo cardano-ledger

# At most 3 not-yet-indexed tags per repo, oldest first (for testing)
vibe-node ingest code --limit 3

# Exactly the refs vendor/pins.toml pins for the node target
vibe-node ingest code --pinned

# Named tags or commits of one repo
vibe-node ingest code --repo cardano-node --ref 11.2.4
```

`--pinned` and `--ref` bypass the tag patterns and per-repo caps. A pin without
a tag (cardano-base, formal-ledger-specs) is indexed at its commit, and that
commit is its `release_tag`. The command checks out each ref inside the
submodule, so run it in a worktree of its own.

## Key Files

| File | Purpose |
|------|---------|
| `packages/vibe-tools/src/vibe/tools/ingest/code.py` | Pipeline orchestrator |
| `packages/vibe-tools/src/vibe/tools/ingest/haskell_parser.py` | tree-sitter-haskell parser |
| `packages/vibe-tools/src/vibe/tools/ingest/era_inference.py` | Module/path to era mapping |
| `packages/vibe-tools/src/vibe/tools/ingest/config.py` | Repo paths and tag patterns |
| `infra/db/init.sql` | Database schema (`code_chunks` table) |
