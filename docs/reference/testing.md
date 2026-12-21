# Testing Guide

The Haskell node is the only oracle. A test that does not compare against the
Haskell node, either directly or through vectors it produced, checks internal
consistency only. It does not show that we agree with the Haskell node. See
[Test Strategy](../development/test-strategy.md) for the oracle tiers.

## Quick Start

```bash
# Everything except real-socket (tcp) tests: same as CI's unit job
uv run pytest

# Parallel, as in CI
uv run pytest -n auto -p no:sugar -p no:benchmark --ignore=tests/benchmark

# Oracle lane: an oracle test that would skip fails instead
uv run pytest tests/conformance --require-oracles

# Layout guard (also runs as tests/conformance/test_layout_guard.py)
uv run python -m vibe.tools.conformance.layout_guard
```

## Test Layout

Tests sit next to the code they test, as in the Haskell node: each package has
its own suites (`ouroboros-consensus/test/{consensus-test,storage-test}`,
`cardano-ledger/eras/*/impl/test` plus its `testlib`).

```mermaid
graph TD
    subgraph pkg["packages/PKG/tests/SUBSYSTEM/"]
        U["Unit + property tests<br/>one package, one subsystem"]
    end
    subgraph root["tests/ (repo root)"]
        C["conformance/AREA/<br/>golden, CDDL, oracle"]
        D["integration/devnet/<br/>devnet differential"]
        B["benchmark/"]
        K["contracts/, docs/"]
        F["unit/, property/, sync/, perf/,<br/>flat integration/, tests/test_*.py<br/><b>FROZEN</b>"]
    end
    style F fill:#555,color:#fff,stroke:none
```

| Location | What goes there |
|----------|-----------------|
| `packages/<pkg>/tests/<subsystem>/` | Unit and property tests for one package and subsystem (e.g. `packages/vibe-cardano/tests/consensus/`) |
| `tests/conformance/<area>/` | Cross-package oracle tests: golden vectors, CDDL, oracle-decode, oracle-apply |
| `tests/integration/devnet/` | Devnet differential tests against Haskell nodes |
| `tests/benchmark/` | Benchmarks (`--benchmark-enable`) |
| `tests/contracts/`, `tests/docs/` | Cross-package contract and docs checks |

### Frozen legacy directories

The repo-root `tests/unit/`, `tests/property/`, `tests/sync/`, `tests/perf/`,
the flat `tests/integration/*.py` files and stray `tests/test_*.py` are
**frozen**. Each file there must be listed in
`tests/conformance/layout_allowlist.txt`. A new file in a frozen location fails
`vibe.tools.conformance.layout_guard` (CI and
`tests/conformance/test_layout_guard.py`). Moving or deleting a frozen file is
always allowed. During the M7 rework each system moves its tests into
`packages/<pkg>/tests/<subsystem>/` or deletes them, then prunes the allowlist:

```bash
uv run python -m vibe.tools.conformance.layout_guard --prune
```

`--prune` only drops lines for files that no longer exist. It never adds lines.
Do not edit the allowlist by hand to add a file.

## Markers

| Marker | Meaning | Oracle? |
|--------|---------|---------|
| `golden` | Byte-exact against vectors produced by the Haskell node | yes |
| `conformance` | Agreement with the Haskell node (CDDL, recorded outputs) | yes |
| `oracle` | Differential against a live or recorded Haskell oracle | yes |
| `devnet` | Private devnet alongside Haskell nodes | yes |
| `chaos` | Fault injection: power loss, partitions, peer churn | no |
| `unit` | Isolated function/module correctness | no |
| `property` | Hypothesis invariants | no |
| `integration` | Multi-component, Docker Compose | no |
| `slow` | Large data sets, statistical tests | no |
| `tcp` | Real localhost sockets; excluded by default (`addopts = -m 'not tcp'`) | no |
| `requires_immutabledb` | Needs a production ImmutableDB on disk | no |
| `fixture_only` | Legacy Ogmios-fixture tests; removed by m7.0.2 | no |

`--require-oracles` applies to tests carrying the four oracle markers
(`golden`, `conformance`, `oracle`, `devnet`).

## CI

CI is three workflows: `lint`, `tests` and `docs`. `tests.yml` runs the whole
suite (all of `testpaths` except `tcp` and `tests/benchmark`) in **one job on
every PR**, and it is the only test gate. The layout guard, goldens, CDDL checks
and frozen Haskell vectors are ordinary tests in that suite. The budget is
about **5 minutes**: if the suite outgrows it, speed tests up or delete them,
never add a job. Nothing that needs a running Haskell node (oracle runs,
devnets, differentials, soaks) runs in CI; those run on the devnet host.

The job builds the VRF extension with `scripts/build-vrf.sh`. The script does
nothing if a working build is already present, pins CMake to the project
interpreter and its pybind11, and fails unless `HAS_VRF_NATIVE` is true.

To run one system locally, pass its test paths (CONVENTIONS §7 has the table),
for example `uv run pytest -n auto packages/vibe-cardano/tests/consensus/`.

## No Silent Skips: `--require-oracles`

If an oracle test skips, CI still reports green but nothing was checked. With
`--require-oracles`:

- A test marked `golden`, `conformance`, `oracle` or `devnet` that ends up
  **skipped** in setup or call fails, and the report says its oracle is missing.
  This covers `pytest.skip`, `skipif`, `importorskip` and fixture skips.
- A module **skipped at collection time** (e.g. a module-level
  `pytest.importorskip`) is a collection error. Its markers cannot be read, so
  it might be hiding oracle tests.
- Registered divergences (strict xfails, below) are not affected.

Without the flag nothing changes. The flag comes from the
`vibe.tools.conformance.divergences` plugin, which the root `conftest.py`
loads.

## Divergence registry

A known disagreement with the Haskell node is recorded in the registry and not
skipped. The Haskell test suites do the same with tasty's
`expectFailBecause`. Here it becomes `pytest.mark.xfail(strict=True)`: the test
still runs, and if it starts **passing** (XPASS) the suite fails. So the PR
that fixes a divergence must delete the entry in the same change.

Entries live in `tests/conformance/divergences/<system>.toml`. There is one
file per system, so parallel systems never edit the same file:

```toml
[[divergence]]
test_id = "tests/conformance/golden/test_consensus_golden.py::test_decode[disk/Block_Conway]"
finding = "SER-1"
owner_branch = "m7.1.1-binary-decoder"
note = "header hash recomputed from re-encoding"
```

| Key | Rule |
|-----|------|
| `test_id` | Exact pytest node id (`path::name[param]`), relative to the repo root |
| `finding` | Review finding ID, e.g. `SER-1`, `LIVE-4`, `EVID-11`, `TXSUB-ACK`, `N2C-SUBMIT-CODEC` |
| `owner_branch` | The `m7.*` branch that will fix it |
| `note` | One line saying how we diverge |

All four keys are required and must not be empty. Unknown keys are rejected,
and a `test_id` may appear only once across all files. Any violation stops
pytest with a usage error. The xfail reason reads
`<finding> → <owner_branch>: <note>`.

**To add an entry:** append a `[[divergence]]` table to your system's file,
then run the test and check it reports `XFAIL`.

**To remove an entry:** fix the divergence. The test now reports
`XPASS(strict)` and fails. Delete the entry in the same PR.

To point the plugin at another directory, set `VIBE_DIVERGENCE_REGISTRY` or the
`divergence_registry` ini option. Relative paths resolve against the rootdir.

### Registered divergences

The table below is generated from the registry when the docs are built.

<!-- m7:divergence-registry -->

## Running Subsets

```bash
# One package subsystem
uv run pytest packages/vibe-cardano/tests/consensus/

# By marker
uv run pytest -m golden
uv run pytest -m "not slow"

# By keyword / node id
uv run pytest -k vrf
uv run pytest "packages/vibe-cardano/tests/consensus/test_praos_contracts.py::test_record_fields_match_haskell[PraosState]"
```

## Plugins

| Plugin | What it does | Usage |
|--------|-------------|-------|
| **divergences** (in-repo) | Divergence registry and `--require-oracles` | Loaded from the root `conftest.py` |
| **pytest-asyncio** | Async test support | `asyncio_mode = "auto"` |
| **hypothesis** | Property-based testing | `@given(...)` |
| **pytest-xdist** | Parallel execution | `-n auto` |
| **pytest-cov** | Coverage | `--cov=...` |
| **pytest-benchmark** | Benchmarks | `--benchmark-enable` (off by default) |
| **pytest-sugar** | Pretty output | disabled in CI with `-p no:sugar` |
| **pytest-timeout** | Prevent hangs | 300 s default, 60 s in CI |
