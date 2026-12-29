# Development Workflow

## The Spec-First Loop

Every piece of implementation follows the same four-step discipline. No exceptions.

![Spec-First Workflow](../assets/spec-first-workflow.svg)

### Step 1: Consult the Spec

Before writing any protocol logic or ledger rule, query the knowledge base:

```
Search MCP: search("Ouroboros Praos VRF verification", era="conway")
```

This returns ranked results from:
- Formal spec documents (with mathematical definitions)
- Haskell source code (function-level, per release)
- GitHub issues (historical bugs and ambiguities)

Read the spec. Understand what it requires. Note the specific section and equation numbers.

### Step 2: Implement Against the Spec

Write code that traces back to the spec:

```python
# Implements: Shelley Ledger Spec, Section 4.2, Equation (3)
# VRF verification for slot leader check
def verify_vrf_output(vrf_proof: bytes, slot: int, ...) -> bool:
    ...
```

### Step 3: Test Against the Haskell Node

The Haskell node is the oracle of truth. Use the pinned 11.2.4 tools:

- **Haskell oracle toolbox** — the 11.2.4 release binaries (`cardano-cli`, `db-analyser`, ...) for tx ids, queries, submissions and ledger snapshots ([testing guide](testing.md#haskell-oracle-toolbox))
- **cardano-node** — Direct socket communication for miniprotocol testing
- **Conformance tests** — Compare our output against the Haskell node's for the same inputs

If the spec and the Haskell node disagree, **the Haskell node wins**. Document the divergence.

### Step 4: Document Gaps

Any divergence between spec and implementation gets recorded. See the [Gap Analysis](../specs/gap-analysis.md) methodology for the entry format.

## Commit Workflow

Every AI-assisted commit includes three things:

```
Implement VRF verification for Ouroboros Praos slot leader check

Implements the VRF output verification following Shelley Ledger Spec
Section 4.2. Uses libsodium bindings for VRF proof verification.

Prompt: Implement VRF verification for the Praos slot leader
election, following the Shelley formal spec Section 4.2. Test
against the Haskell node's VRF validation (11.2.4 oracle).

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>
```

1. **What changed and why** — the commit message itself
2. **Prompt context** — what was asked, so anyone can reproduce the interaction
3. **Co-Authored-By** — the AI model that co-authored the code

## PR Workflow

PRs are opened for Elder Millenial to review before merging to main. Each module gets its own branch and commits, but modules land together in one integration PR per lane group per wave:

1. Agent Millenial creates one branch per module and implements the work there
2. Finished module branches are merged locally into one integration branch (merge commits, no squash, no rebase), named from the wave and lane labels, for example `m7-wave-d-s1-s3-s5`
3. `origin/main` is merged into the integration branch and the full test suite runs once
4. Agent Millenial opens one PR that lists each module, its Plane card and its status file
5. Elder Millenial reviews — approves, requests changes, or discusses
6. On approval, Elder Millenial merges to main
7. Update Plane issues and roadmap docs

A module that must land alone, such as an urgent fix, can still get its own PR. Files are never copied between worktrees.

## Vendored Haskell sources and version tracking

The Haskell node is the oracle, so its sources are vendored as git submodules under `vendor/`, pinned to the exact package set of the cardano-node release we mirror. Today that is **cardano-node 11.2.4**. The pins are listed in `vendor/pins.toml`, and `tests/conformance/test_vendor_pins.py` checks them on every PR.

| Submodule | Pin | Package versions checked |
|---|---|---|
| `vendor/cardano-node` | tag `11.2.4` @206291115de9 | cardano-node 11.2.4 |
| `vendor/ouroboros-consensus` | `release-ouroboros-consensus-5.5.0.0` @88ae3dbc2038 | ouroboros-consensus 5.5.0.0 |
| `vendor/ouroboros-network` | `ouroboros-network-2.1.1.0` @f4bf3dd06655 | ouroboros-network 2.1.1.0, network-mux 1.2.0.0, cardano-diffusion 1.4.1.0 |
| `vendor/cardano-ledger` | `cardano-ledger-conway-1.24.0.2` @8af7a3a915a2 | cardano-ledger-conway 1.24.0.2, cardano-ledger-core 1.23.0.0 |
| `vendor/cardano-ledger-protocol` | `cardano-protocol-0.2.0.3` @526942ec923c | cardano-protocol 0.2.0.3 |
| `vendor/cardano-base` | @c42ce806b7be | cardano-crypto-class 2.6.0.1, cardano-crypto-praos 2.2.4.0 |
| `vendor/cardano-base-leios` (shallow) | `cardano-crypto-leios-0.3.0.0` @242f1ebde40b | cardano-crypto-leios 0.3.0.0 |
| `vendor/plutus` | `1.71.0.0` @261766ad1d58 | plutus-core 1.71.0.0, plutus-ledger-api 1.71.0.0 |
| `vendor/formal-ledger-specs` | `master` @15b60af624de | (no releases) |
| `vendor/typed-protocols` | @4493962e3f79 (no tag) | typed-protocols 1.2.2.0 |
| `vendor/serialise` (shallow) | `serialise-0.2.6.1` @13c5e26ffeff | serialise 0.2.6.1 |
| `vendor/sop-extras` (shallow) | @4be1be58eea4 (no tag) | sop-extras 0.4.2.0, strict-sop-core 0.1.4.0 |

**Why two cardano-ledger checkouts.** The node takes each ledger package from CHaP, and CHaP mixes patch branches. No single cardano-ledger commit contains both `cardano-ledger-conway` 1.24.0.2 and `cardano-protocol` 0.2.0.3, and the two differ in behaviour. Below protocol version 12, the 0.2.0.3 Praos header decoders do not enforce list length. So read `libs/cardano-protocol` only from `vendor/cardano-ledger-protocol`, and everything else from `vendor/cardano-ledger`.

**Why two cardano-base checkouts.** The same holds for cardano-base. `cardano-ledger-core` 1.23.0.0 needs `cardano-crypto-leios` ^>=0.3, because `Cardano.Ledger.State.LeiosCommittee` re-exports its `LeiosCommittee` and `LeiosSeat`, and every stake snapshot in the ledger state encodes one (`ssLeiosCommittee`, `libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:427`). The commit the release notes link for `cardano-crypto-class` 2.6.0.1 carries `cardano-crypto-leios` 0.2.0.0, which has no `LeiosSeat`. The `cardano-crypto-leios-0.3.0.0` tag carries `cardano-crypto-class` 2.6.0.0. So read `cardano-crypto-leios` only from `vendor/cardano-base-leios`, and everything else from `vendor/cardano-base`. The second checkout is marked `shallow = true` in `.gitmodules`, so `git submodule update --init vendor/cardano-base-leios` makes a shallow clone (about 4 MB); add `--depth 1` to fetch only the pinned commit (about 1 MB). CI's `actions/checkout` with `submodules: recursive` fetches it too, so the Leios records in `test_state_contract_layout.py` are checked on every PR.

**Why typed-protocols.** The mini-protocol drivers (`Network.TypedProtocol.Peer`, `.Driver`, `.Codec`) live in typed-protocols, not ouroboros-network, so the pipelining rules (`Outstanding pl ~ Z` on `Yield`, `Await` and `Done`) and the pipelined receiver's timers can only be read there. It is a read-only reference, like the others. The 11.2.4 freeze (`infra/ledger-oracle/cabal.project.freeze`) takes typed-protocols 1.2.2.0 from Hackage, not CHaP, and that version has no git tag: the pin is the commit that sets 1.2.2.0, whose `typed-protocols/` tree matches the Hackage 1.2.2.0 sdist.

**Why serialise and sop-extras.** Two Haskell libraries outside the IntersectMBO repositories fix bytes and texts vibe transcribes. `serialise` (Codec.Serialise.Class) holds `Serialise (Maybe a)` and the GHC-generic sum decoder, whose failure texts (`unknown tag`, `Empty list encountered for sum type`, `Number of fields mismatch: ...`, `Bad constructor number`) the LocalStateQuery result codecs and the `PraosState` `WithOrigin` decoder port. sop-extras holds `Data.SOP.Match.mismatchNotFirst`, behind the hard fork combinator's `mismatchFutureEra`. Both are read-only references, shallow like `vendor/cardano-base-leios`. The 11.2.4 freeze takes serialise 0.2.6.1 from Hackage: the pin is the `serialise-0.2.6.1` tag of the cborg repository, whose `serialise/` tree equals the Hackage sdist; the same repository holds cborg 0.2.9.0, not the 0.2.10.0 the freeze uses, so read only `serialise/` from it. sop-extras 0.4.2.0 and strict-sop-core 0.1.4.0 come from CHaP, whose `_sources/sop-extras/0.4.2.0/meta.toml` names the commit (no tag); its `sop-extras/` tree equals the CHaP sdist. sop-extras left the ouroboros-consensus tree in 61cf7744c (2026-03-02), an ancestor of the 5.5.0.0 pin, so it is not in `vendor/ouroboros-consensus`.

**How the pins are found.** cardano-node's `cabal.project` has no `source-repository-package` stanzas; every dependency comes from CHaP at the release's `index-state`. Take each package version from the "Package changelogs" table in the release notes, find the upstream tag for it, and check the `.cabal` file's `version:` at that commit.

**How to bump** (one PR; the conformance harness session owns it):

1. Update `vendor/pins.toml` with the new release's package set.
2. Move each submodule: `git -C vendor/<x> fetch origin <commit> && git -C vendor/<x> checkout <commit>`, then `git add vendor/<x>`.
3. Run `uv run pytest tests/conformance/test_vendor_pins.py`.
4. Re-run the code indexing pipeline so `code_tag_manifest` has the new `release_tag` ([Code Indexing](pipelines/code-indexing.md)).
5. Leave other systems' comments that cite old vendor paths alone; their owners update them.

A weekly release check (the `watch-latest` lane) records each new stable cardano-node release against the upgrade track. A newer release does not change the pins until the upgrade track moves to it.

## Gap Analysis Entry Format

When a divergence is discovered, record it in `docs/gap-analysis/`:

```markdown
## [Subsystem] — [Brief description of divergence]

**Spec reference:** [Document, section, page/equation number]
**Era:** [Which era this applies to]
**Spec says:** [What the spec defines]
**Haskell does:** [What the Haskell node actually implements]
**Delta:** [The specific difference]
**Implications:** [How this affects our implementation]
**Discovered during:** [Which phase/task uncovered this]
```

See the [Gap Analysis](../specs/gap-analysis.md) page for the full methodology.
