# vibe-cardano conventions (M7 rework)

These rules bind every M7 module and the PR that lands it. They come from the M7 rework plan
(public version: [`docs/development/rework-plan.md`](../../docs/development/rework-plan.md),
§2.1–§2.3). Where this file and the plan disagree, the plan wins; fix this file.

## 1. Contracts mirror Haskell's `*.API` modules

- **One definition per type.** Each type and each `typing.Protocol` is defined
  once, in the package that owns it (plan §2.2). There is no separate
  `interfaces/` package and no second copy of a value type anywhere. `Point`,
  `Tip` and `AnchoredFragment`, for example, live only in
  `vibe.cardano.network.{block,anchored_fragment}`.
- **A contract PR creates the real module at its final path** with:
  - `typing.Protocol` classes for the Haskell records/classes (for example
    `ChainDB` copies the record in `Ouroboros.Consensus.Storage.ChainDB.API`);
  - the real frozen dataclass value types;
  - function stubs that raise `NotImplementedError`;
  - a module-level marker naming the Haskell module it mirrors:

    ```python
    __haskell_api__ = "Ouroboros.Consensus.Storage.ChainDB.API"
    ```

  Implementing modules fill the stubs in place. Consumers import from the
  final path from day 1.
- **Layering.** A contract module imports only the standard library and other
  contract modules at import time (module level, class bodies and
  `if TYPE_CHECKING:` blocks). Implementation modules may import contracts,
  never the reverse. A filled-in stub may import its implementation lazily
  inside the function body. `tests/contracts/test_api_layering.py` enforces
  this for every module carrying `__haskell_api__`, and lists every planned
  contract path from plan §2.2 (adding a contract path takes a PR to that
  file). Keep the `__init__.py` of a package that holds contracts free of
  implementation imports, because importing a contract runs its parents'
  `__init__.py`.
- **Package/module clashes.** Some planned contract packages share a name
  with an existing module (`network/blockfetch.py` vs `network/blockfetch/`,
  `network/txsubmission.py` vs `network/txsubmission/`, `network/handshake.py`
  vs `network/handshake/`). Python imports the package and silently shadows
  the module, so the contract PR that creates the package moves the module's
  contents into it in the same PR. The layering test fails on a clash.
- **Names.** Haskell names in `snake_case` (`addBlockAsync` → `add_block_async`,
  `ExtLedgerState` stays `ExtLedgerState`). Every public symbol's docstring
  cites its Haskell module, function and line range at the 11.2.4 pins, using
  `vendor/<repo>/...` paths once `m7.0.1-vendor-bump-11.2.4` has merged:

  ```python
  def add_block_async(self, block: Block) -> AddBlockPromise:
      """Add a block to the ChainDB without waiting for chain selection.

      Haskell: Ouroboros.Consensus.Storage.ChainDB.API.addBlockAsync
      (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
      Ouroboros/Consensus/Storage/ChainDB/API.hs:180-522).
      """
  ```

  The citation audit (`vibe.tools.conformance.citations`, run by
  `tests/contracts/test_contract_citations.py`) resolves every such citation
  against `vendor/` at the pins: the file exists, the range is inside it and
  names the symbol the sentence is about, a dotted module exists, a dotted
  function is in its module. Short names work as in Haskell prose: a full
  path first, then ``` ``Coin.hs`` below ``` or ``` ``P`` = vendor/.../Praos.hs ```.
  A contract module is `verified` only when the audit passes for it (S0b
  ruling, rework plan Conventions).

- **Changing a merged contract** takes a PR that updates every consumer at
  once, or Elder Millenial's approval.

## 2. Fakes

Each contract owner ships a fake with its contract, in
`src/vibe/cardano/testing/fakes/` (one file per owner; the package docstring
lists them). Fakes import only contract modules. Fakes are for consumer unit
tests only: **a test that uses a fake never counts as verified against
Haskell.**

## 3. Package layout

The layout mirrors cardano-ledger: one core package and one package per era,
each holding types and rules.

- `vibe/cardano/ledger/core/**` ≈ cardano-ledger-core.
- `vibe/cardano/ledger/eras/<era>/**` ≈ cardano-ledger-`<era>`.
- Within a package, the serialization session (m7.1) owns wire types and
  codecs; the ledger sessions (m7.4) own rules, state and the in-state compact
  forms.

Plan §2.3 lists every naming conflict and its single canonical owner. Check it
before creating a type that sounds shared.

## 4. Done means verified against Haskell

A module is done when golden bytes, Haskell test vectors or the live 11.2.4
oracle agree with it. Self round-trips and Python ports of Haskell test
models never count. A test that vibe fails because it disagrees with Haskell
becomes a strict xfail in the divergence registry
(`tests/conformance/divergences/<system>.toml`, from `m7.0.3`). Never weaken
the assertion.

**No half-enabled validation (plan §4.4).** Nothing merged before checkpoint
C2 may make vibe reject a block, header or transaction, except a decode-time
rejection that the same PR proves identical to Haskell 11.2.4 with a golden or
oracle case.

## 5. Branches, worktrees and submodules

- One branch per module, `m7.<sys>.<k>-<slug>`, cut from `origin/main` at or
  after `7d1840d`. One git worktree per module. Never commit to `main`, never
  switch branches in the shared checkout, and never copy files between
  worktrees (merge instead). Elder Millenial merges.
- The vendored submodules are several GB. Share the superproject's object
  store instead of cloning them per worktree:

  ```bash
  git fetch origin
  git worktree add -b m7.<sys>.<k>-<slug> ../vibe-node-m7.<sys>.<k> origin/main
  cd ../vibe-node-m7.<sys>.<k>
  git config submodule.alternateLocation superproject
  git config submodule.alternateErrorStrategy info
  git submodule update --init vendor/uplc vendor/libsodium-iog   # plus any you need
  uv sync --dev
  ```

  If `uv sync` cannot find a `lancedb` wheel for uv's managed interpreter,
  point it at a system Python 3.14 instead: `uv sync --dev --python python3.14`.
- Remove a finished worktree with `git worktree remove ../vibe-node-m7.<sys>.<k>`.
- Modules land in **one integration PR per lane group per wave**. Merge each
  finished module branch locally into the integration branch (merge commits, no
  squash, no rebase), merge `origin/main` into it, run the full suite once, and
  open one PR listing each module, its Plane card and its status file. Name the
  branch from the wave and lane labels, e.g. `m7-wave-d-s1-s3-s5`, never from
  session or host names. Elder Millenial merges.
- A module that depends on another module of the same wave is merged into the
  integration branch after its dependency. A module that must land alone, such
  as an urgent fix, can still get its own PR.
- **Module splits** (Elder Millenial, 2026-12-24). A module may be split into
  parts (`m7.<sys>.<k>a`, `m7.<sys>.<k>b`, ...), each one checkable against
  Haskell on its own and each with its own Plane card. The module is done only
  when every part is. Parts get no `docs/status/registry.toml` row and no status
  file: the parent module's status file and docs are written when its last part
  lands. The parent's gap entries or docs notes record which part covers what.

## 6. Commits and PRs

- Commit messages follow `CLAUDE.md`: what changed and why, a `Prompt:` line
  with the task context, the model name, and the `Co-Authored-By` trailer. The
  challenge needs ≥90% of commits to carry them.
- The PR template (`.github/pull_request_template.md`) carries the
  Haskell-evidence checklist. Fill every item.
- PR titles carry the Plane id: `M7.6.6 (VNODE-512): ChainSel …`. An
  integration PR's title names the wave and lanes; its body gives each
  module's id and Plane id.
- Every module adds exactly one status file, `docs/status/m7.<sys>.<k>.toml`
  (format in `docs/hooks/m7_status.py`), and nothing else in the status
  plumbing. A split module adds it with its last part (section 5). The docs site generates the M7 tables from these files.
- Update the docs pages your system owns in the same PR, in place. Do not add
  per-revision narratives.
- At most 3 open PRs per session.

## 7. CI

CI is three workflows: `lint`, `tests` and `docs`. **`tests.yml` runs the whole
pytest suite in one job on every PR and is the only test gate.** Never add a
job or a workflow:

- Goldens, CDDL checks and frozen Haskell vectors are ordinary pytest tests in
  that suite, marked `golden`.
- Nothing that needs a running Haskell node runs in CI: oracle runs, devnets,
  differentials and soaks run only on the devnet host, through the devnet lock
  (`infra/devnet/devnet-run`, from `m7.0.6`).
- The CI budget is about **5 minutes** in total. If the suite outgrows it, speed
  tests up or delete them.
- The test count should go down. Each module deletes the obsolete and
  self-referential tests it replaces; skipped tests are fixed or deleted as
  their owners touch them.

Per-system separation is by test directory. Run your system locally by path:

| System | Test paths |
|---|---|
| m7.0 Conformance | `tests/conformance/`, `tests/integration/devnet/`, `tests/contracts/`, `tests/docs/` |
| m7.1 Serialization & Crypto | `packages/vibe-cardano/tests/{serialization,crypto}/` |
| m7.2 Storage & Node Runtime | `packages/vibe-cardano/tests/{storage,node,sync}/` |
| m7.3 Consensus & HFC | `packages/vibe-cardano/tests/consensus/` |
| m7.4 Ledger | `packages/vibe-cardano/tests/ledger/` |
| m7.5 Plutus | `packages/vibe-cardano/tests/plutus/` |
| m7.6 ChainDB & LedgerDB | `packages/vibe-cardano/tests/storage/` |
| m7.7 Network (N2N) | `packages/vibe-cardano/tests/network/`, `packages/vibe-core/tests/` |
| m7.8 N2C, Mempool, Forge & Kernel | `packages/vibe-cardano/tests/{mempool,forge,node}/` |

For example: `uv run pytest -n auto packages/vibe-cardano/tests/consensus/`.
