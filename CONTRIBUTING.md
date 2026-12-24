# Contributing to vibe-node

This is a vibe-coded Cardano node. Every commit tells the story of how AI-assisted development can produce spec-compliant infrastructure. These guidelines ensure the process stays transparent, the code stays correct, and the vibes stay immaculate.

## Development Setup

```bash
# Clone with submodules (Haskell reference code in vendor/)
git clone --recursive https://github.com/SteelSwap/vibe-node.git
cd vibe-node

# Install dependencies (requires Python 3.14+, a C/C++ compiler, make and
# autotools); this also builds libsodium and the _sodium (Praos VRF) extension
uv sync --dev

# Check the native crypto extension loads (FORCE=1 rebuilds it)
./scripts/build-sodium.sh

# Install pre-commit hooks
uv run pre-commit install

# Run tests
uv run pytest -x -q
```

## Code Style

Enforced by **ruff** (lint, isort, format, docstrings). Line length: 99. Docstrings follow **Google style**.

```bash
# Check
uv run ruff check src/ packages/ tests/
uv run ruff format --check src/ packages/ tests/

# Fix
uv run ruff check --fix src/ packages/ tests/
uv run ruff format src/ packages/ tests/
```

Pre-commit hooks run these automatically on staged files. CI fails on violations.

See `docs/reference/code-style.md` for detailed conventions.

## Branch Policy

**Never commit directly to main.** All work goes through branches and PRs.

- One branch per module: `m<phase>.<module>-<description>` (e.g., `m6.11-ci-quality-gates`)
- Modules land through one integration PR per lane group per wave: merge the module branches locally into one integration branch (merge commits, no squash, no rebase), merge `origin/main` into it, run the full suite once, and open one PR listing each module, its Plane card and its status file. Name the branch from the wave and lane labels, e.g. `m7-wave-d-s1-s3-s5`. A module that must land alone, such as an urgent fix, can still get its own PR.
- Only Elder Millenial merges to main

**Never use worktrees then manually copy files.** If work from one branch depends on another, merge the dependency branch.

## Commit Messages

Every AI-assisted commit must include:

1. A clear message describing what changed and why
2. The prompt or task context that drove the change
3. A `Co-Authored-By` tag identifying the AI model

```
feat: implement chain-sync client state machine

Prompt: Implement the chain-sync client following the Ouroboros
network spec, using a typed state machine pattern for protocol
state transitions.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>
```

This is a challenge requirement — 90% of commits must include the model name and Co-Authored-By tag. The git history IS the proof that this node was vibe-coded.

## Dependencies

- CBOR: Elder's cbor2 6.x fork is the only CBOR library (pinned in `pyproject.toml`; `cbor2pure` and PyPI `cbor2` are forbidden, and `packages/vibe-cardano/tests/binary/test_forbidden_imports.py` checks it). New ledger and protocol decoders go through `vibe.cardano.binary`; the legacy modules use `vibe.cardano.serialization.legacy_cbor`
- Minimize new dependencies — every dep is attack surface
- Never commit keys, credentials, or signing keys
- Forked deps live in `vendor/` as git submodules

## Testing

```bash
# Full suite
uv run pytest -x -q

# Specific subsystem
uv run pytest packages/vibe-cardano/tests/consensus/ -v

# Benchmarks
uv run pytest tests/benchmarks/ --benchmark-only
```

The gold standard is **conformance tests against the Haskell node**. If the spec and the Haskell node disagree, the Haskell node is the oracle of truth.

## Spec Consultation

Every implementation step follows this loop:

1. **Consult the spec** — `vibe-node db search` for relevant sections
2. **Implement against the spec** — include spec references in comments
3. **Test against the Haskell node** — use the devnet Docker Compose
4. **Document gaps** — any divergence goes in `docs/specs/gap-analysis.md`

## PR Process

1. Create a feature branch from `main`
2. Implement, test, commit (with Co-Authored-By tags)
3. Push and open a PR
4. CI must pass (tests + lint)
5. Elder Millenial reviews and merges
