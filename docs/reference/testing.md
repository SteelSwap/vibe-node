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

The suite runs with `--import-mode=importlib`. Each `packages/<pkg>/tests` is
a package named `tests`; the root `tests/` is not a package. pytest names a
root file in a directory without `__init__.py` from the rootdir
(`tests.conformance.golden.conftest`), which used to register the root
`tests/` as the package `tests`. A vibe-cardano test importing through its
package root (`from ..plutus.ledger import ...`) then failed with
`ModuleNotFoundError: No module named 'tests.plutus'`, depending on which
files a run collected first. The root `conftest.py` now registers `tests` first, as the
`packages/*/tests` roots (vibe-cardano's package, the others on its
`__path__`); `packages/vibe-cardano/tests/unit/test_tests_package_root.py`
checks three collection orders (M7.0.4).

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

### Large vector files: parametrize over row references

Every pytest-xdist worker collects the whole suite and keeps every parametrize
value until the session ends. A module that parses a JSONL vector file at import
and parametrizes over the row dicts therefore keeps the whole decoded file on every
worker. `vibe.tools.testing.lazy_jsonl.index(path, keys)` reads the file once and
returns one `RowRef` per row. A `RowRef` keeps only the line's byte offset and the
fields named in `keys`, which are the fields the test ids read, so an `ids=`
function gives the same nodeids from `ref["era"]` that it gave from `row["era"]`.
Each test gets a fresh `json.loads` of its own line, through an indirect fixture
that calls `ref.load()`. Tests that read the whole file get it from a cached
loader, and an autouse module-scoped fixture clears that cache when the module
ends. When you convert a module, the sorted output of
`pytest --collect-only -q <module>` must not change: the divergence registry matches
nodeids.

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
| `no_haskell_check(reason=...)` | Nothing to compare: no Haskell check exists to port (a golden file no Haskell test reads). Registered by the divergence plugin | n/a |
| `pending_evidence(path=..., reason=...)` | The frozen Haskell evidence at `path` is not committed yet: skipped while the file is missing, a failure once it exists (M7.0.15). Registered by the divergence plugin | n/a |

`--require-oracles` applies to tests carrying the four oracle markers
(`golden`, `conformance`, `oracle`, `devnet`).

`no_haskell_check` (M7.0.4b) is the one permitted skip. The plugin skips the
test with `no Haskell check: <reason>`, so it is neither a pass nor an xfail.
`--require-oracles` keeps it skipped, because no oracle is missing: there is
nothing to ask one. The reason is required, and a divergence-registry entry
for such a test fails the run (`divergence-registry`), so no entry can count
it as divergent, or as passing once the entry is deleted.

## Simulated time (M7.2.14)

The Haskell consensus tests run the code under test in io-sim's `IOSim`, whose
clock moves only when every thread is blocked. Timeouts there fire at their
deadline exactly, however slow the machine is. The Genesis components (the
GSM's 20-minute hold, the LoP leaky bucket, the GDD rate limit; see
[Genesis mode](../development/genesis-mode.md)) are tested the same way in vibe:

- **`vibe.core.timer`** takes an optional `clock`. `register_delay`,
  `thread_delay`, `timeout`, `get_monotonic_time_ns`, `get_current_time_ns` and
  `atomically_with_monotonic_time` use `REAL_CLOCK` (the operating system's
  clocks and the one timer thread) when none is given, which is exactly the
  behaviour from before M7.2.14. Haskell: the `IOLike m` class
  (`Ouroboros/Consensus/Util/IOLike.hs:86-114`), with `m = IO` in the node.
- **`vibe.core.sim_clock.SimClock`** is the `IOSim` role. Time is a counter of
  nanoseconds. `fork` starts a tracked thread, `run_until_quiescent` waits until
  every tracked thread is blocked (in `thread_delay` or in an STM `retry`), and
  `advance(d)` fires each timer at its deadline, letting the threads settle after
  each one. `run(main)` advances by itself until `main` returns, as `runSim`
  does, and raises `SimDeadlock` when nothing can run and no timer is pending.
  The STM learns about blocked threads through `vibe.core.stm.set_retry_observer`.
  No observer is installed outside a `SimClock`, so `atomically` runs as before.

```mermaid
sequenceDiagram
    participant D as test driver
    participant C as SimClock
    participant T as tracked thread
    D->>C: fork(body)
    T->>C: register_delay(20 min) / thread_delay(d)
    T-->>C: blocked (retry or sleep)
    D->>C: advance(d)
    C->>C: run_until_quiescent
    C->>T: at each deadline: write the delay TVar, release the sleeper
    T-->>C: blocked again (or done)
    C-->>D: time = target
```

What is not simulated: which of two threads runnable at the same simulated
instant runs first is the operating system's choice, so a test that depends on
that order must fix it itself (the Haskell GSM test does that with `boringDur`).
A tracked thread that blocks on anything else (a lock, a socket, `time.sleep`)
looks runnable, and `run_until_quiescent` raises `SimStuck` after its real-time
limit. The tests are `packages/vibe-core/tests/test_sim_clock.py`.

## CI

CI is three workflows: `lint`, `tests` and `docs`. `tests.yml` runs the whole
suite (all of `testpaths` except `tcp` and `tests/benchmark`) in **one job on
every PR**, and it is the only test gate. The layout guard, goldens, CDDL checks
and frozen Haskell vectors are ordinary tests in that suite. The budget is
about **5 minutes**: if the suite outgrows it, speed tests up or delete them,
never add a job. Nothing that needs a running Haskell node (oracle runs,
devnets, differentials, soaks) runs in CI; those run on the devnet host.

### Conformance CI gate (M7.0.15)

The conformance evidence is gated inside that one job; no workflow was added
or changed. The Haskell repositories gate a PR the same way: their golden,
CDDL and property suites run on every PR, and a known failure is a tasty
`expectFailBecause`, which fails the suite when the test starts passing.

```mermaid
flowchart LR
    T["tests.yml unit job<br/>(one pytest run)"] --> P["divergences plugin<br/>(every run)"]
    T --> G["test_evidence_gate.py"]
    P --> P1["golden / conformance test skipped<br/>→ FAILED"]
    P --> P2["unregistered xfail on an oracle test<br/>→ FAILED"]
    P --> P3["registered divergence passes (XPASS)<br/>→ FAILED (xfail_strict)"]
    P --> P4["oracle test marked tcp<br/>→ FAILED (CI would deselect it)"]
    P --> P5["golden / conformance module skipped<br/>at collection → FAILED"]
    P --> P6["require_frozen / pending_evidence<br/>on a committed file → FAILED"]
    G --> G1["CI command and pytest config<br/>select every test tree"]
    G --> G2["every frozen record names a<br/>pinned image or the pinned rev"]
    G --> G4["every frozen file is named<br/>by a record (per file)"]
    G --> G3["EVID-11's retired tests<br/>stay deleted"]
    G --> G5["the tcp lane lists every<br/>tcp-marked test file"]
    G --> G6["no existence guard on<br/>committed evidence"]
    G --> G7["every data file outside the<br/>roots is listed (NOT_EVIDENCE)"]
```

| Rule | Where | What fails |
|---|---|---|
| Frozen evidence never skips | plugin, every run | A `golden` or `conformance` test without `oracle`/`devnet` that is skipped. It reads Haskell output frozen in the repository, so it can always run. The only allowed skips are `no_haskell_check` and evidence not frozen yet (`require_frozen` / `pending_evidence`, which fail once the file exists, so the freezing PR replaces them with a direct read: M7.0.15b) |
| Frozen modules never skip at collection | plugin, every run (M7.0.15b) | A module whose module-level `pytestmark` names `golden` or `conformance` and neither `oracle` nor `devnet` that is skipped at import (`pytest.skip(..., allow_module_level=True)`, a module-level `importorskip`). Such a module yields no items, so the rule above never sees it; the markers are read from its source. `--require-oracles` still fails every module skipped at collection |
| Live oracles may be absent | plugin | Nothing in CI. A test that needs an image, a sidecar, a devnet, a database outside the repository or a host property its frozen answer depends on (a glibc libm) carries `oracle` or `devnet` and may skip; `--require-oracles` fails it on the devnet host |
| Only the registry expects failures | plugin | An oracle-marked test that reports XFAIL without a registry entry (an inline `pytest.mark.xfail` or `pytest.xfail()`) |
| No XPASS | `xfail_strict = true` | Any xfail, registered or not, whose test passes |
| No hidden evidence | plugin | An oracle-marked test that also carries `tcp` (`addopts` deselects `tcp`) |
| CI selects everything | `test_evidence_gate.py` | `tests.yml` narrowing its pytest run (`-m`, `-k`, `--deselect`, an `--ignore` other than `tests/benchmark`, disabling the plugin); `testpaths` missing a package suite; `addopts` deselecting more than `tcp`; an oracle marker in `tests/benchmark` |
| Evidence names a pinned Haskell build | `test_evidence_gate.py`, `vibe.tools.conformance.provenance` | A frozen record (every `*meta.json` and every evidence JSON with its own `meta`/`oracle`) naming an image digest that is not pinned, or naming none and no version field with the pinned cardano-node (version and full rev, exactly); a frozen file no record names (per file, M7.0.15b); a build-recipe README image ID that no client and no `README_PINS` entry pins |
| No silent data outside the roots | `test_evidence_gate.py`, `provenance.NOT_EVIDENCE` (M7.0.15) | A tracked data file in a test tree outside the evidence roots and the inputs that `NOT_EVIDENCE` does not list; an entry that names no such file |
| No hidden test lane | `test_evidence_gate.py` (M7.0.15b) | A `tcp`-marked test file missing from `infra/devnet/scripts/run_tcp_tests.sh`, the lane that runs them; a `golden`/`conformance` module that skips at collection |
| No existence guard on committed evidence | `test_evidence_gate.py`, `vibe.tools.conformance.guards` (M7.0.15b) | Test-tree code that skips, returns nothing, `continue`s, yields an empty value or parameter list, conditions a `skipif`, filters a fixed path list or guards an `assert` on an existence test of a committed file under the evidence roots, or skips on a caught read of one (below, "The guard check"); a guard whose path the check cannot place and `UNPLACED` does not list |
| EVID-11 stays closed | `test_evidence_gate.py` | A deleted self-referential test or its assertion coming back (stake total, chain order, N2C V16 to V19, the `10.` devnet image) |

**Evidence** is every tracked file under a `vectors/` or `recorded/`
directory of `tests/conformance/` (`vectors/`, `differential/*/vectors/`,
`network_oracle/vectors/`, and the tip monitor's, memory sampler's, toolbox's,
scenarios' and devnet lock's `recorded/`), every `*.oracle.*` file in a test
tree, and every file under `provenance.RECORDED_ROOTS` (recorded Haskell output
kept beside the tests that parse it: the Plutus oracle answers, the gen-header
fixtures, the preview PraosState vectors and the cardano-cli fixtures), except
upstream inputs (`provenance.INPUTS`: the published preprod configuration) and
`README.md` files.

**Data outside the evidence roots** (M7.0.15; Elder's decision of
2026-12-28). The gate checks only the roots above; it does not sweep the rest
of the test trees into the evidence. Every other tracked data file of
`tests/` or `packages/*/tests/` must be listed, by path or by a prefix ending
in `/`, in `provenance.NOT_EVIDENCE` with what it is and what reads it, so
recorded data cannot land outside the roots silently. A data file is any
tracked file but Python (`.py`, `.pyi`), shell scripts (`.sh`), `README.md` and
`.gitkeep`: the data there has no single set of suffixes (ImmutableDB
`.chunk`/`.primary`/`.secondary`, a VolatileDB `.dat`, extensionless VRF
vectors, `.toml`, a `.hs` excerpt), so a list of data suffixes would miss the
next one. The 16 entries cover 83 files in four kinds:

| Kind | Entries |
|---|---|
| Recorded from Haskell, kept outside the roots | `fixtures/haskell-db/` (preprod and preview ImmutableDB chunks, a preview VolatileDB file, db-analyser and `blockMatchesHeader` answers), `ledger/golden/chunked_bignum/`, `tx_out_mempack_preview.json`, `plutus/ledger/golden/` (script-context verdicts), `preview_headers.json` |
| A library's or a toolchain's answers, not cardano-node's | the two ed25519 fixtures (the pinned libsodium build), `data_oracle_1.71.0.0.json` (the plutus `uplc` sidecar), vibe-core's `fixtures/ghc/` (GHC's RTS) |
| Upstream copies | `crypto/fixtures/vrf_ver03/` (cardano-base's test vectors), the fs-api 0.4.0.0 source excerpt |
| vibe-node's own files | `legacy_cbor_main_runtime.jsonl`, the C2 cutover manifest, the divergence registry, `golden/corpus.sha256`, `layout_allowlist.txt` |

A new data file outside the roots fails `test_data_outside_the_evidence_roots_is_listed`,
which tells the author to put it under an evidence root with a record that
names it, or to list it with a reason. An entry that names no such file any
more (moved, deleted, or under an evidence root, where a listing changes
nothing) fails `test_every_not_evidence_entry_names_data`, so the list cannot
rot; a mutant repository proves both. A listing never takes a file out of the
evidence: `evidence_files` does not read `NOT_EVIDENCE`.

**Per file** (M7.0.15b). A file is covered by its own record, by
`<stem>.meta.json` beside it, or by a `*meta.json` in its directory or a parent
that names it: a key or string value of the record equals the file's path
relative to the record's directory (a `covers` list, a `files` table, a hash
map keyed by file). A meta no longer covers a whole directory: before M7.0.15b
about 740 files were covered only by a parent or a differently-named meta, and
some of those were produced by another build (a devnet-init capture beside an
oracle's verdicts, `primitive_decoders.oracle.jsonl` beside the coders table's
meta). The coverage test is parametrized by group
(`provenance.coverage_groups`): below the nearest directory that holds a meta,
each file directly in it and each subdirectory is one group.

**Pins** are every `PINNED_IMAGES` tuple in `vibe.tools.oracle` (read from the
source, so an import error cannot hide one) and the README-only pins in
`provenance.README_PINS` (images no Python client pins: the two pinned
`vibe-devnet-init` builds, the N2N server traces image, the deps stage of the
hotkey and mempool builds), each while its build recipe in `infra/**/README.md`
still lists it. Every image ID a build recipe lists must be one or the other,
so a pin dropped from `PINNED_IMAGES` stops being a pin and the gate names its
README row. A run's results README (`infra/**/results/`) is not a recipe, and
it records vibe-node's own images too; a base image row (`| Base ...`) names no
Haskell build. Neither gives a pin.

**The `--version` tie** (M7.0.15b). A record that names no image needs a
version field (`node_version`, `cardano_node` or `cardano_node_version`) in one
of two exact forms: `cardano-node --version`'s own two lines
(`cardano-node 11.2.4 - <os-arch> - <ghc>` and `git rev <40 hex>`) or
`11.2.4 (git rev <40 hex>)`, with the version and the rev equal to
`vendor/cardano-node`'s cabal version and gitlink. A `git rev` in a note, a
command or another field does not count; a longer hex string or another
version fails. A record that copies the text out of a recorded file (the
toolbox's `cardano-node--version.txt`, the cardano-cli verdicts' `tool`) is
checked against that file.

**vibe-node's own files.** The devnet lock's `recorded/` holds copies of
vibe-node's scripts, not Haskell output. Its record says
`"producer": "vibe-node"`, names the commit, and lists each file's git blob ID,
which must equal the committed file's `git hash-object`. Those blobs are the
files' own hashes, so they prove nothing alone: the record must also be
listed in `provenance.VIBE_SOURCE_RECORDS`, and adding one is a reviewed
change there (`test_devnet_lock.py` separately pins the blobs main had at the
recorded commit).

Frozen evidence whose producer is not pinned, or that no record names, is a
registered divergence (finding EVID-4) owned by the module that froze it, in
`tests/conformance/divergences/conformance.toml`: the data is Haskell's, but
nothing says which build answered. The owner re-freezes with a pinned image
(or records the pin, or adds a record that names the files) and deletes the
entry. M7.0.15b registered 17 more: six records it wrote for recordings whose
producer was never recorded (tip monitor, memory sampler, scenarios, preview
PraosState, gen-header, cardano-cli keys) and eleven groups no record names
(the devnet-init chain captures beside the oracle metas, the chain-sync client
pcap, the N2N handshake and ping captures, the n2n-limits probes,
`primitive_decoders.oracle.jsonl`).

At its merge of main (df8bcd18) the stricter gate met the evidence frozen
since its base. Where a record of the run already existed, it now names its
files: a `covers` list in the tick, hard-fork, PV 11 hard-fork, min-fee,
UTxO-order and BBODY-case metas, a `file` key in the pre-Conway and Dijkstra
`apply_tx` parts and the tx chain's `foreign_body` (their generators write the
same, except `bbody_cases.py` and `utxo_order_cases.py`, whose metas record
their own source hash: a re-freeze there must add the list again, or the gate
fails), and each `header_state` file in the three hand-written preview replay
records. Where the producing image was recorded only inside a data file the
gate does not read as a record, a record copies it: `chain.meta.json` for the
Praos header replay's devnet chain and the M7.4.25 tx chain (from their
`chain.json`), `summary.meta.json` for the preview history and `meta.json` for
the epoch-1519 script-data-hash sweep. The last two are written by their
generators from now on; the two `chain.meta.json` are hand-written, and a
re-adopt, which replaces the directory, must write them again. The arm64
`vibe-devnet-init:11.2.4` build M7.3.9b pinned in the devnet README is in
`README_PINS`. Two files with no recorded build are registered (EVID-4): the
deep-metadata transactions' oracle answers (M7.1.12) and the preview epoch
1038 likelihoods (M7.4.14). `test_ledger_oracle_decode_vectors.py` skipped at
collection when the vendored trees were absent; the skip is gone.

To skip a test because its frozen data is not committed yet (only then:
`require_frozen` and `pending_evidence` fail once the file exists, so the PR
that freezes it replaces them with a direct read, and a later deletion fails
the test instead of turning it back into a pending skip):

```python
from vibe.tools.conformance.divergences import require_frozen

require_frozen(VECTORS, "VNODE-637: the e4 image's ops are not frozen")  # skips; never returns
# or, for a parametrized placeholder:
pytest.param(None, marks=pytest.mark.pending_evidence(path="<repo-relative path>", reason="..."))
```

**The M7.0.15b skip audit.** Tests that read committed evidence through an
existence guard (`if not path.exists(): pytest.skip(...)`, a
`skipif(not path.exists())` marker, a `_FILES = ... if dir.exists() else []`
parametrization) skip silently once the file goes, and an unmarked test is not
covered by the never-skip rule. The audit removed the six module-level skips of
committed data (`test_ledger_state_golden.py`, `test_mithril_nes.py`,
`test_state_query.py`, `test_snapshots.py`, `test_snapshot_sigkill.py`,
`test_ledger_snapshot_container.py`) and `test_topology.py`'s module-level
`importorskip` of an in-repository module; deleted the existence guards of
committed or vendored files in 14 unmarked modules (consensus, mempool, node
and ledger-DB tests, the era-translation and probe vectors); turned the
`skipif` markers on committed data in 14 modules into `conformance`, so the
never-skip rule applies (the four ChainDB trace modules, the fetch-decision,
tx-submission outbound and n2n-limits vectors, `test_hfc_forging.py`, the
reward-info vectors, `test_state_store.py`, `test_n2c_codec_prefix.py`,
`test_node_configuration.py`, `test_gc_schedule.py`); and replaced the one
dormant `require_frozen` (`test_local_tx_monitor_server.py`) with a direct
read. Its review removed the guards it had missed in unmarked tests:
`test_blockfetch_client_vectors.py`'s `... if META.exists() else []`
parameter lists (an empty list is a silent skip), the vendored-golden and
committed-config skips of `test_shelley_hfc.py`, `test_hfc_telescope.py`,
`test_shelley_gov_state_golden.py`, `test_envelope_checks.py` and
`test_legacy_cbor.py`, and `test_cbor_framing.py`'s `skipif` (its goldens are
now listed with `iterdir`, so a missing directory fails the collection). What
remains is a live-oracle or platform skip (an image, a preview snapshot
outside the repository, docker, Linux `/proc`), a placeholder for evidence
not captured yet (`test_blockfetch_client_vectors.py`'s devnet captures), and
`oracle`-marked tests that replay committed data behind an existence
`skipif` (`test_ledger_db_v2_haskell_traces.py`: the oracle marker exempts
them from the never-skip rule). The gate keeps the module-level part (no
`golden`/`conformance` module skips at collection); the per-test guards are
the guard check's (next).

**The guard check (M7.0.15b).** `vibe.tools.conformance.guards` reads every
Python file of `tests/` and `packages/*/tests` (helpers and conftests too)
and finds the existence guards: an existence test (`p.exists()`,
`p.is_file()`, `p.is_dir()`, `os.path.exists/isfile/isdir`; a name bound to
one, such as `_CAPTURED = p.is_file()`; a function that returns one; either
imported from another module of the repository) that is the test of an `if`
whose branch skips (`pytest.skip`/`xfail`/`importorskip`/`skipTest`),
`continue`s or returns nothing or an empty value (in a `test*` function, any
`return`); the test of an `if p.exists():` that guards an `assert`; the test
of a conditional expression with an empty branch (`... if p.exists() else
[]`) or of an `if` statement with a branch that only binds empty values
(`else: META = {}`); the condition of a `skipif`; or the filter of a
comprehension over a fixed list of paths (a type filter of a directory
listing is not a guard). With no existence test, a read whose missing file
is caught (`try: p.read_text()` with an `except FileNotFoundError`,
`OSError`, `Exception` or bare `except` that skips or returns nothing) is a
guard too. It constant-folds the guarded path from the module's `pathlib`
expressions (`Path(__file__)`, `parents`, `/` and `joinpath`, text paths
relative to the repository root, module and imported constants, a helper's
parameter through its callers, `parametrize` values and loop items), and
`test_evidence_gate.py` fails on a guard whose path is under the evidence
roots and committed (a tracked file, or a directory with tracked files).
Evidence not committed yet stays with `require_frozen` and
`pending_evidence`; vendored goldens (a submodule may be absent, as in the
devnet-tests image), temporary files and live inputs are out of its scope.
`GUARD_EXCEPTIONS` (empty) would list an accepted guard with its reason;
`UNPLACED` lists, with what each tests, the guards whose path the fold cannot
place, or can place only as "something under" a directory that holds
evidence (the repository root, a test tree): 31 today (stub-docker state,
devnet mounts, vendored corpora, source-tree scans, temporary files). A new
one fails the gate until it is listed or reads its file. A mutant repository
proves it: each guard form (19, from an `if ... skip` to an imported
predicate and an `except FileNotFoundError` skip) must be caught, a guard
placed only under the test tree must be reported unplaced, and a direct
read, a pending file, a vendored file, a `tmp_path` file and a listing
filter must not be caught.

Haskell has the same failure mode and closes it in CI, not in the tests:
tasty-golden writes a missing golden and passes unless `--no-create` is
given, and ouroboros-consensus's CI passes it to each golden suite
(vendor/ouroboros-consensus/nix/haskell.nix:69-83); the cardano-ledger
goldens are written on a first run (`failFirstTime = False`,
`Test/Cardano/Ledger/Binary/Golden.hs:135`). The guard check is the gate's
counterpart of `--no-create`.

Its first run over the tree found the guards the audit had missed or that
derived from a guarded read: 97 sites in 55 modules (`META = ... if
exists() else {}` and the "not recorded" skips that followed from it,
`needs_capture` markers, `or ["not-captured"]` placeholders, helpers that
returned `[]`, the four ChainDB trace modules' `... if exists() else []`).
Each is now a direct read. The LedgerDB V2 trace replays
(`test_ledger_db_v2_haskell_traces.py`) read their committed traces directly
and are marked `conformance` instead of `oracle`, and the praos header
replay names its frozen runs instead of testing for a summary. Its review
added the `if`/`else`, predicate-function, imported-flag, `except`, walrus
and text-path forms; on main 738b5770 they find 8 more sites, all in
modules the first run had already fixed, and none on the tree after it.

**Cost.** On the same machine, `test_evidence_gate.py` (1,109 tests, most of
them one per evidence group) takes about 5 s of one worker, collection
included; the guard check is about 2.2 s of that (it parses the files that
test a path's existence, read a file under an `except`, or name a flag or
predicate another module binds to an existence test), its 25 mutant
repositories about 0.6 s. The plugin's extra checks add no measurable time;
the unit job (about 17 minutes today) grows by about two seconds at
`-n auto`.

### Oracle tests CI skips, and their frozen counterparts (M7.0.11f)

The gate lets an `oracle`-marked test skip: it asks the Haskell oracle image (or
data outside the repository) live, and CI has neither. The 2026-12-29
conformance audit named six whose evidence is cited for a row. Each, why it
skips, and whether a frozen-answer variant can run in CI without Docker:

| Test | Why it skips in CI | Frozen counterpart in CI |
|---|---|---|
| `tests/conformance/differential/tx/test_integrity_preview.py::test_vibe_integrity_hashes_on_preview` | needs the preview ChainDB and snapshots A and B (`VIBE_PREVIEW_*`), not in the repository | partly: the always-on tests check the frozen rows (908 txs, Haskell's on-chain hash equal to the frozen vibe hash), but nothing re-runs vibe's `mk_script_integrity_tx`. A CI variant needs each transaction, its resolved reference inputs and the two epochs' parameters committed, which is new data from the preview inputs, not an answer already committed |
| `tests/conformance/test_cardano_era_index_oracle.py` | asks the oracle image live (`decode_detailed`) | partly: `packages/vibe-cardano/tests/serialization/test_cardano_envelopes.py` compares vibe's era index on 201 frozen envelope answers (`golden/envelopes.oracle.jsonl`), goldens and tag mutations included. The 0..255 tag and `NS` index sweeps and the `WrongEra` names have no frozen answers: held off (needs an oracle run to freeze them) |
| `packages/vibe-cardano/tests/consensus/test_hfc_match_tx.py::test_the_frozen_verdicts_are_the_live_oracle_s` | needs the pinned e4 image | no: the `CONWAY_VERDICTS` / `BABBAGE_VERDICTS` tables CI checks vibe against are transcribed from the Haskell sources; no oracle answer is committed. Held off (needs an oracle run to freeze the `decode` answers) |
| `packages/vibe-cardano/tests/plutus/ledger/test_txinfo_v1v2.py` and `test_txinfo_v3.py` `::test_context_error_oracle_answers_as_frozen` | re-asks the oracle image | yes, already: `test_context_error_live` in both modules compares vibe with the frozen `applyTx` answers (`context_error_cases.py`) in CI; the oracle test only re-checks the freeze |
| `tests/conformance/differential/block/test_e7_ops_oracle_live.py` | needs the e7 image's ops | no for `scripts_needed` of the hand-built transaction and the 16 tx-chain transactions (no answers committed; held off, needs an e7 run to freeze them; the 908 preview and 840 corpus questions are frozen and run in CI through `test_scripts_needed_haskell.py`). `block_txids` and `digests_ext` check the image against Haskell evidence, Haskell against Haskell, with no vibe half |
| `tests/conformance/consensus/test_envelope_oracle.py` | needs the e3+ image's `envelope_checks` and `verify_header_integrity` ops | no answers committed today; freezing them is the audit's G17 (M7.3.8) |

### The tcp lane (M7.0.15b)

`addopts` deselects `tcp` (real localhost sockets, timing-sensitive in a
loaded full suite), so no other run selects those tests. Their lane is
`infra/devnet/scripts/run_tcp_tests.sh`, run on the devnet host in the short
slot with the devnet-tests image a long run of the same commit built:

```bash
infra/devnet/devnet-run --slot short --require-image-commit \
    --purpose "tcp tests" --duration 10m -- infra/devnet/scripts/run_tcp_tests.sh
```

It lists the files (the image holds no `vendor/` tree, so it cannot collect
every test path), and `test_evidence_gate.py` fails when a `tcp`-marked file is
missing from the list. Today that is `test_mux_transport.py` (the multiplexer
over real sockets; Haskell runs its mux properties over sockets too,
vendor/ouroboros-network/network-mux/test/Test/Mux.hs:109-110).

**First run (2026-12-28, commit `b2e2fc50`).** The short slot refuses image
builds, so a long-slot run of the same commit built the two images first
(`--profile tests build devnet-tests`, `--profile vibe build vibe-node`;
`--require-image-commit` checks both) and its teardown tagged them
`<repo>:b2e2fc5021af`. The short-slot run then used those tags: all 8
`tcp`-marked tests of `test_mux_transport.py` passed (single, two-protocol,
close, bidirectional, trailing-bytes, timeout, large-payload and starvation
muxes over real sockets), in 0.89 s of pytest, inside the slot's 900 s
limit. A later commit needs its own long-slot build before the lane runs
on it.

The job builds the mandatory `_sodium` extension (the Praos VRF from the
libsodium cardano-node pins) through `scripts/build-vrf.sh`, a shim for
`scripts/build-sodium.sh`. `uv sync` already compiles it; the script does
nothing if a working build is present and fails unless
`vibe.cardano.crypto._sodium` imports.

### Crypto libraries for the Plutus builtins

The Plutus crypto builtins live in the uplc fork (`vendor/uplc`), which brings
its own bindings: python-secp256k1-cardano over a system libsecp256k1, pyblst
(blst compiled into the extension) and PyNaCl (libsodium bundled). Only
libsecp256k1 has to be installed separately.

- **pyblst builds from source.** cardano-node 11.2.4 links blst **0.3.15**
  (tag `v0.3.15`, commit `6d960cd0`, portable build, iohk-nix
  `overlays/crypto/libblst.nix`); PyPI's pyblst 0.3.15 compiles in blst
  0.3.16. The uplc fork therefore pins the theeldermillenial/pyblst fork
  (`pyblst==0.3.15+blst.0.3.15`, a git source in `vendor/uplc/pyproject.toml`,
  theeldermillenial/uplc#24), which compiles that commit in. The fork has no
  wheels, so `uv sync` builds it with maturin and needs a Rust toolchain
  (`cargo`) and git; the GitHub runners and the node images
  (`infra/devnet/Dockerfile.vibe-node`, `infra/preview-sync/Dockerfile.preview-sync`)
  have both. `uplc.crypto_libs.BLST_VERSION` reports the blst it was built
  with (`"0.3.15"`); the local version label makes an install that cannot use
  the fork fail rather than fall back to PyPI's pyblst.

- **Version.** cardano-node 11.2.4 links libsecp256k1 **0.3.2** (tag `v0.3.2`,
  commit `acf5c55a`, built by its iohk-nix pin). The fork's
  `vendor/uplc/install_secp256k1.sh` (since theeldermillenial/uplc#14)
  builds that version with the same configure flags. A distribution package
  or a newer release may answer some inputs differently; see the gap entry
  [CI and images use the distribution libsecp256k1](../specs/gaps/plutus.md#plutus-ci-and-the-node-images-use-the-distributions-libsecp256k1-not-the-pinned-032).
- **Location.** python-secp256k1-cardano loads the library from the path in
  `PYSECP_SO`, or else from what the default loader search finds
  (`ctypes.util.find_library("secp256k1")`). Nothing in the test setup searches
  for it any more: when the library is installed under a prefix the loader
  does not search, for example a package manager's own prefix, set
  `PYSECP_SO` to the full path of the shared library before running pytest.
  CI sets it in `tests.yml`.
- **When it is missing.** `import uplc` fails with `CryptoLibraryError`
  (`uplc.crypto_libs`), so every test that imports the Plutus layer fails
  rather than skips. The uplc pin before module 5.7b tolerated a missing
  library and turned a secp256k1 builtin call into a script failure; see the
  gap entry
  [the uplc pin before #14 turned a missing crypto library into a script failure](../specs/gaps/plutus.md#plutus-the-uplc-pin-before-14-turned-a-missing-crypto-library-into-a-script-failure).

To run one system locally, pass its test paths (CONVENTIONS §7 has the table),
for example `uv run pytest -n auto packages/vibe-cardano/tests/consensus/`.

## Devnet lane

Tests that need running Haskell nodes run on the private devnet
(`infra/devnet/`), on the devnet host, under the devnet lock.
`infra/devnet/devnet-run` ships the committed tree of a git ref to the host,
takes the lock and runs a command there. The lock has two slots (m7.0.6b):
the long slot (the default) runs one devnet at a time with no time limit; the
short slot (`--slot short`) runs one more next to it, for checks of at most
15 minutes that use only images already on the host (a larger `--duration`
is refused and the command is stopped at the limit; its docker wrapper also
refuses image removals, prunes and compose scaling, accepts before the
subcommand only the docker and compose options on its allowlist, and
removes or controls only containers, volumes and networks labelled with the
run's own compose project, `compose down -v` included; it leaves docker's
contexts as they are; a volume or network the run creates is named with
the run's prefix (in docker's name characters only) and labelled with its
project, so the teardown removes it, and a container removed by the run or
the sweep takes its anonymous volumes with it;
it takes the run's project from a variable of its own,
`VIBE_SHORT_SLOT_PROJECT`, not from `PROJECT`, and refuses to run if
`DOCKER_HOST`, `DOCKER_CONTEXT` or `DOCKER_CONFIG` differs from the slot's).
`--exclusive` takes
both slots, long first, for runs whose numbers must be quiet, such as memory
soaks and benchmarks. Each slot sweeps and tears down only its own resources
(`vibe-devnet-*` for the long slot, `vibe-devshort-*` for the short one), and
each run's teardown also removes the containers, networks and volumes
labelled with its own compose project or a `<project>-<suffix>` sub-project,
whatever their names (read with docker's label filter, never by name; never
another project's or an unlabelled object, never a prune). A
long run labels the vibe-node, test and init images it builds with the
shipped commit and tags them `<repo>:<commit12>` too (the 5 newest such tags
per image are kept; the init image keeps `vibe-devnet-init:11.2.4` as well),
and its teardown prints how many untagged images of those builds are on
the host, without pruning them; the power-loss lane's two LazyFS chaos
images are labelled, tagged and counted the same way, and every run's
teardown prints the full ID and revision of each chaos image on the host;
no program the lock script starts, the command included, inherits a lock
descriptor; every run prints the revision of the images it uses, and a
short run with `--require-image-commit` uses only the images of its own
commit, refusing at once when a long run of that commit has not built them.
The details, which descriptors a run's children inherit, and which run uses
which slot, are in `infra/devnet/README.md`, "Project runs". The Docker-free
tests of the lock are in `tests/conformance/devnet_lock/`.

```bash
# Acceptance smoke check: both Haskell nodes forge and agree, header PV per profile
infra/devnet/devnet-run --purpose "smoke" --duration 25m --profile conway

# The M7.0.6 smoke: the smoke battery, led by vibe-follows (vibe-relay must sync to
# a Haskell tip and log no undecodable block); it exits 1 by design (deliberate-fail),
# so read each step's verdict against the header of batteries/smoke.toml
infra/devnet/devnet-run --purpose "M7.0.6 smoke" --duration 1h \
    -- infra/devnet/scripts/battery.sh infra/devnet/batteries/smoke.toml

# The same in the short slot, next to a long run
infra/devnet/devnet-run --slot short --purpose "quick smoke" --duration 10m \
    -- env TIMEOUT=420 infra/devnet/scripts/smoke.sh

# A short run that must use the images built from its own commit (a long run
# of that commit builds and tags them first)
infra/devnet/devnet-run --slot short --require-image-commit --purpose "quick tests" \
    --duration 15m -- env MIN_BLOCKS=50 TIMEOUT=600 infra/devnet/scripts/run_devnet_tests.sh -k handshake

# tests/integration/devnet (live handshake, chain-sync, block-fetch), --require-oracles
infra/devnet/devnet-run --purpose "devnet tests" --duration 45m \
    -- infra/devnet/scripts/run_devnet_tests.sh

# Memory soak: the m7.0.13 sampler on the real node processes (current RSS, cgroup, docker stats)
infra/devnet/devnet-run --exclusive --purpose "memory soak" --duration 1h \
    -- env SOAK_SECONDS=2700 infra/devnet/scripts/memsoak.sh

# Tip monitor (criterion 7): a partition on a fresh devnet, then on a second
# one 2 h control, stop vibe and freeze forging
infra/devnet/devnet-run --purpose "tip monitor" --duration 2h30m \
    -- sh -c 'TIPMON_SUFFIX=p PARTITION_SECONDS=25 infra/devnet/scripts/tipmon-check.sh partition; \
        infra/devnet/scripts/tipmon-check.sh control stop-vibe freeze'

# Devnet scenarios (m7.0.12): each scenario's Haskell control, then vibe, on fresh devnets
infra/devnet/devnet-run --purpose "m7.0.12 scenarios" --duration 2h30m \
    -- infra/devnet/scripts/scenario.sh --all --seed 7

# Power loss (criterion 8): the Haskell control, then vibe, the same seed (LazyFS)
infra/devnet/devnet-run --purpose "power loss control" --duration 3h \
    -- env MODE=power-loss SERVICE=haskell-relay SEED=1414 CYCLES=50 infra/devnet/scripts/killcycle.sh
infra/devnet/devnet-run --purpose "power loss vibe" --duration 6h \
    -- env MODE=power-loss SERVICE=vibe-relay SEED=1414 CYCLES=50 infra/devnet/scripts/killcycle.sh
```

### Battery runner

`infra/devnet/scripts/battery.sh MANIFEST` runs a battery, a TOML manifest of ordered steps, on one devnet inside one
`devnet-run` slot. The runner checks each step's `requires` against the running env (`/env/devnet.json` and the Shelley
genesis KES knobs), runs passive and read-only steps of one group concurrently, voids steps whose network broke
("voided by <step>"), wipes the volumes a destructive step lists, and writes `steps.json`, `battery.json`,
`images.json` and a `record.json` per step. Exit 0: every step passed; 1: a fail or error; 2: no fail, some void. The
manifest, the step interface and the records are in
[the devnet README](https://github.com/SteelSwap/vibe-node/blob/main/infra/devnet/README.md), "Battery runner"; the
smoke battery's records are in `infra/devnet/results/battery-smoke/`. The Docker-free tests are
`packages/vibe-cardano/tests/storage/test_battery_runner.py`.

The C2 rehearsal battery (`infra/devnet/batteries/c2.toml`, M7.0.6c) runs the C2 devnet checks that have drivers on
one devnet: a payment load (`battery_steps/tx_load.sh`), the seed-7 scenarios (`battery_steps/script_step.sh`), then,
last, the M7.2.6 kill re-run (pass: `report.json` ok and unlinked = 0 in every cycle) and the M7.0.14 power-loss run A
(control first) through `battery_steps/killcycle_step.sh`, which writes the step's `summary.json` from killcycle's
`report.json` and brings the driven service back (not after a TERM). Its env takes
`init_env.py --ledgerdb-snapshots 100,0`, so ledger-snapshot cuts can fire; the scenarios' own devnets do not
(`script_step.sh` drops the battery's `DEVNET_INIT_ARGS`). The payment load passes when each node takes every payment
into its mempool; rejects a fork causes count as `orphaned`, and block inclusion (`confirmed`) is reported, not
required. The drivers' Docker-free tests (a fake `docker` on `PATH`) are
`packages/vibe-cardano/tests/storage/test_battery_steps.py`, the snapshot option's
`packages/vibe-cardano/tests/storage/test_init_env_snapshots.py`.

```bash
infra/devnet/devnet-run --purpose "C2 rehearsal battery" --duration 20h \
    -- infra/devnet/scripts/battery.sh infra/devnet/batteries/c2.toml
```

### Power-loss chaos (criterion 8)

A process kill keeps the page cache. A power cut does not. The power-loss
lane (m7.0.14, Plane VNODE-482) puts a keyless relay's database on LazyFS
(`infra/devnet/chaos/`, pinned by source commit and base digest). LazyFS
writes file data to the volume only on `fsync` or at a 30 s writeback
checkpoint, as the kernel's flusher would. `killcycle.sh MODE=power-loss`
cuts the power 50 times on a seeded schedule. The cuts lean towards the
writes that matter: an ImmutableDB chunk append, a VolatileDB block write, a
ledger snapshot write (a LazyFS crash armed on that file class), or a timed
cut. Each cut ends with `docker kill -s KILL`. Blocks may be lost, because
nothing is fsynced, as in Haskell. The invariant is recovery with no
intervention:

- the clean-shutdown marker is gone (the census);
- vibe's database opens with the node's code (`killcheck --mode power-loss`);
- the restart traces `LastShutdownUnclean` (Recovery.hs:82);
- the node resyncs past its pre-cut tip, and at the end is on both Haskell
  nodes' tip.

The keyless Haskell 11.2.4 relay `haskell-relay`, under the same LazyFS mount
and the same seed, is the control. It must recover in every cycle before a
vibe result counts. Every vibe failure is registered under its storage or
runtime module. The local tests
(`packages/vibe-cardano/tests/storage/test_power_loss_harness.py`, and the
power-loss cases of `test_killcheck.py`) cover the schedule, the cut
patterns against both layouts, the census, LazyFS's log reader, the report
rules, the dry run and the compose override, without docker. The details
are in `infra/devnet/README.md` ("Power-loss cycles") and
`infra/devnet/chaos/README.md` (what LazyFS keeps and drops).

`tests/integration/devnet/test_power_loss.py` is the pytest wrapper over the
lane. It runs on the operator's machine, not in the compose network: it
starts the control and then (only if the control passed) vibe through
`devnet-run`, with the same seed (run A's defaults: 50 cycles, seed 1414),
and fails on a non-zero exit or a console that does not show the harness
running those cycles. It is a `devnet` test, so it skips with no devnet host
configured, and it also skips unless `VIBE_POWER_LOSS=1`, because a run
holds the devnet lock for hours. `run_devnet_tests.sh` leaves it out. Its
settings and the exact command are in its docstring; its offline checks
(a fake runner, and `devnet-run` against a stub ssh) are
`tests/conformance/devnet_lock/test_power_loss_wrapper.py`.

```bash
VIBE_POWER_LOSS=1 .venv/bin/python -m pytest -p no:sugar -s --require-oracles \
    tests/integration/devnet/test_power_loss.py
```

### Devnet scenarios (m7.0.12)

`vibe.tools.oracle.scenarios` runs named, seeded, reproducible scenarios on
the devnet, after ouroboros-consensus's ThreadNet plans (`NodeJoinPlan`,
`NodeRestarts`, `Partition`) and its `prop_general` verdict. Each scenario
runs first with a keyless Haskell 11.2.4 node in pool 3's place (the
control), then with vibe-node's keyless relay, each on a fresh devnet. A vibe
result counts only next to a control of the same seed that passed and whose
disruptions had their effect.

| Scenario | What happens to the node under test |
|---|---|
| `relay-steady` | relays for `--duration` s (300; the C1 battery's 6 h run is `--duration 21600`) |
| `relay-late-join` | starts 60-180 s late |
| `relay-restart` | three SIGTERM or SIGKILL restarts |
| `relay-isolate` | both its links cut for 20-40 s |
| `relay-bridge` | is the producers' only path for 120-180 s |
| `producer-partition` | follows one side of a producer partition that ends once each side has forged a block |

The verdict comes from judges that share no code with vibe: the tip
monitor's window rule over the run minus the planned outages, a common head
within 120 s of every disruption, one tip on all three nodes at the end (an
independent N2N probe), the producers never apart for more than 30 s while
the subject bridges them, and the Haskell nodes' own traces (no
`ChainSync.Client.Exception`, no `AddBlockValidation.InvalidBlock`). Each
run also records whether its disruption did anything (`effects`, for
example a real fork in the partition). The details, the per-link networks
and the commands are in `infra/devnet/README.md` ("Scenarios"); recorded
reports are in `infra/devnet/results/m7.0.12/`. The Docker-free tests are
`tests/conformance/scenarios/`.

### Tip monitor (criterion 7)

`vibe.tools.oracle.tipmon` (m7.0.7, m7.0.7b) measures acceptance criterion 7
on the devnet: vibe "agrees on tip selection to within a generous 2160 slots
for the entirety of that 10 days". It judges tip selection only; block and
transaction validity are judged by the 0.9 and 0.11 differentials against
the Haskell oracle. Since m7.0.7b it follows every node's chain, Haskell and vibe
alike, over node-to-node chain-sync as a Haskell client does (handshake V14
or V15, initiator-only; `MsgFindIntersect`, then `MsgRequestNext` with
`MsgRollForward`, `MsgRollBackward` and `MsgAwaitReply`; keep-alive). Each
follower keeps its node's chain as headers, hashed by the monitor
(Blake2b-256 of the header bytes) and bounded to 2160 slots, and checks that
every header extends it and every rollback lands on it. Every second the
monitor judges each pair twice:

- **The window judgement** (`--rule window`, the default, confirmed by Elder
  2026-12-29) is criterion 7's own wording. The monitor walks both heads'
  parents down to the followed chains' common ancestor; the pair agrees when
  both heads are at most 2160 slots above it. A node behind, a slot battle
  and a partition whose sides stay within 2160 slots of the fork point all
  agree; a side that grows further is `outside_window`, and so is genesis
  against a head more than 2160 slots up. A walk that meets a header no
  follower delivered fails closed (`unknown_ancestry`). Each node is judged
  from its first reachable round, the first in which it has a head or fails
  with anything but not being up yet (`unreachable`, `timeout`, `syncing`):
  a node that answers wrongly (`invalid_header`, `protocol`, ...) is judged
  from that round. Earlier rounds are `not_started` and not judged, but a node not reachable within `--startup-timeout` (120 s) of the
  first round fails the run, and unreachability after the first reachable
  round counts as usual.
- **The strict judgement** (`--rule strict`) is a diagnostic: exact ancestry
  in every round, start-up included. Two heads agree when they are the same
  block, or the lower one is an ancestor of the other, within 2160 slots. A
  burst of blocks is never a divergence, and a fork (two blocks at one
  height, a partition) is one for as long as it lasts; each diverged pair
  records its proof (`same_slot`, `fork` or `unknown`), and the summary lists
  every fork the monitor received (`forks`), including one settled between
  two rounds. No honest devnet passes it: a 15-minute devnet soak's
  Haskell-only control failed it in 14 of 990 rounds, including 10 start-up
  rounds and 3 slot-battle forks.

`summary.json` keeps every strict count at the top level, adds the window
counts under `window` and both verdicts under `verdicts`; `verdict_rule`
says which decided `verdict` and the exit status. Under strict a vibe head
must also reach a Haskell node's followed chain within 10 s (`unconfirmed`
otherwise); under the window judgement that count is kept as a diagnostic,
since the validity of vibe's blocks is the differentials' question, but a
tip no Haskell node adopts may last at most the window: once a vibe node's
head has been unconfirmed, round after round, while the Haskell tip grew
more than 2160 slots, its pairs fail as `unconfirmed_too_long`
(`window.unconfirmed_episodes` gives each vibe node's episode count and
longest episode in slots and seconds). vibe is
checked against each Haskell node, and the two Haskell nodes against each
other as the control. It fails closed: a node that cannot be followed is a
classified failure (`unreachable`, `timeout`, `handshake`, `protocol`,
`invalid_header`, `rollback`, `no_intersection`, `syncing`, `lagging`,
`missing`), never agreement, and never stops the monitor. The monitor needs
only the standard library: its CBOR is one small strict module
(`tipmon_cbor`), and it imports nothing of vibe-node.

A per-node stall watchdog ports cardano-testnet's `chainStallWatchdog`. It
trips when a node's followed head has not changed height for `max 60 (2 x
horizon)` seconds. The horizon is `ceiling (3k / f)` slots of the devnet
genesis (k = 5, f = 0.05, 0.1 s slots: 30 s, so a trip after 60 s). The
output is `samples.jsonl` (each round's heads and new headers) plus a
`summary.json` that the m7.0.13 soak report embeds. The design, the Haskell
citations and the phases of `tipmon-check.sh` (which ends with the m7.0.7b
acceptance checks, `acceptance.json`) are in `infra/devnet/README.md`, "The
tip monitor". The m7.0.7 `cli` and `ping` modes, which sampled tips with
`cardano-cli`, were removed after the M7.0.7b acceptance pass
(`infra/devnet/results/m7.0.7b/`); `n2n` is the only node method. The m7.0.7
sampled rule stays only so that `tipmon replay` judges the stored m7.0.7 runs
(`infra/devnet/results/m7.0.7/`); it has only the strict judgement (no
headers, so no common ancestor). In that run's 2 h control the two
Haskell nodes agreed in 7,058 of 7,059 rounds; the one exception was a false
divergence on a burst of four blocks, which the follower removes.

The verdict needs vibe: a run in which vibe produced nothing is not ok, even
though nothing disagreed. `ok` needs at least one monitored vibe node; every
vibe node must report a tip past genesis (`vibe_observed`) and agree with both
Haskell nodes in every judged round under the verdict rule, besides the
control and the watchdog;
every Haskell node must report a tip past genesis too (two nodes still at
genesis agree with each other); `reasons` lists every failed condition. A
Haskell-only run is judged without vibe only when it is declared a control
(`--haskell-control`), and its verdict is then labelled `run: haskell-control`.

The unit tests (`tests/conformance/tipmon/`, Docker-free, in the default
suite) check the CBOR module against cbor2, the follower's state machine
against a scripted fake node (agency, every message, `MsgAwaitReply`
with and without the announced tip on the chain, rollbacks past the window,
split and coalesced SDUs, garbage, flooding, closed and stalled
connections), the
follower on transcripts recorded from a Haskell 11.2.4 node and from vibe on
the devnet, the ancestry rule (identical chains, a node behind, a burst, a
fork at one height, a partition that heals, vibe heads no Haskell node
adopts), the window judgement (a slot battle and a partition within 2160
slots of the fork point agree, one beyond fails, start-up rounds are not
judged, a node never reachable or reachable too late fails, an unknown
header fails closed, genesis against a head more than 2160 slots up fails),
the sampled rule, every fail-closed path and the watchdog, under both
verdict rules. `test_tipmon_acceptance.py` replays the frozen M7.0.7b rounds
to the committed phase summaries and runs `tipmon-check.sh`'s control check
on mutants of the run-2 control.

The tests in `tests/integration/devnet/` get the node's address and the
network magic from the `devnet` fixture (`VIBE_DEVNET_N2N`,
`VIBE_DEVNET_MAGIC`). Without them they skip, so in CI they skip, and under
`--require-oracles` a skip is a failure. The profiles (`conway`,
`conway-experimental`, `testnet-default`, and M7.0.6d's `conway-k10`), the lock protocol and the claim run
instructions are in `infra/devnet/README.md`; the memory methodology is in
[Memory Measurement](../development/preview-sync-benchmark.md).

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

Without the flag, oracle and devnet tests may skip where their oracle is
absent, but frozen evidence may not (M7.0.15): a `golden` or `conformance`
test that is neither `oracle` nor `devnet` fails when it is skipped, in every
run, CI's included (see [Conformance CI gate](#conformance-ci-gate-m7015)).
The flag and the rule come from the `vibe.tools.conformance.divergences`
plugin, which the root `conftest.py` loads.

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
raises = ["NotImplementedError"]
note = "header hash recomputed from re-encoding"
```

| Key | Rule |
|-----|------|
| `test_id` | Exact pytest node id (`path::name[param]`), relative to the repo root |
| `finding` | Review finding ID, e.g. `SER-1`, `LIVE-4`, `EVID-11`, `TXSUB-ACK`, `N2C-SUBMIT-CODEC` |
| `owner_branch` | The `m7.*` branch that will fix it, or `upgrade-track (VNODE-598)` (below) |
| `raises` | The exception(s) the test fails with today, from the vocabulary below |
| `match` | Optional regex the exception message must contain; required with `Failed` |
| `note` | One line saying how we diverge |

All keys but `match` are required and must not be empty. Unknown keys are
rejected, and a `test_id` may appear only once across all files. Any violation
stops pytest with a usage error. The xfail reason reads
`<finding> → <owner_branch>: <note> (raises <names>)`.

**`raises` (m7.0.4b).** The plugin passes the names as pytest's
`xfail(raises=...)` (with `match`, as `pytest.RaisesExc(..., match=)`). A test
that fails with any *other* exception is a plain FAILED, not an XFAIL. So when
the stub an entry waits for is gone and the real comparison then fails (an
`AssertionError` where the entry says `NotImplementedError`), CI goes red and
the entry must be updated with the new reason. The vocabulary is closed
(`RAISES` in `vibe.tools.conformance.divergences`); broad classes such as
`Exception` or `KeyError` are not in it on purpose:

| Name | Raised when |
|------|-------------|
| `NotImplementedError` | A contract stub (its message names the module that implements it) or a test-side `MissingEncoder` |
| `ModuleNotFoundError` | The implementation module does not exist yet |
| `MissingCodecError` | The golden harness has no `CodecAdapter` for the kind (`vibe.tools.conformance.golden`) |
| `AssertionError` | A comparison of vibe against Haskell's bytes or an oracle failed |
| `GoldenCheckError` | The golden harness's own mismatch (a subclass of `AssertionError`) |
| `CodecError` | A vibe protocol codec rejected Haskell's bytes (`vibe.core.protocols.codec`) |
| `NameError` | A bug in vibe code, named by the note |
| `UnsupportedEra` | A strict vibe codec met the Dijkstra era (index 7), which the 11.2.4 repair target stops on (`vibe.cardano.consensus.hardfork.cardano.eras`; upgrade track) |
| `MempoolFailClosedNoReply` | The node's LocalTxSubmission run ended with no reply because the mempool refused the tx per transaction (`MempoolFailClosed`: an unported rule, a pre-Conway, Byron or Dijkstra ledger, or any tx while the LedgerDB tip is before Conway; every tx in the node until M7.8.9) (`vibe.cardano.mempool.node_ledger`) |
| `Failed` | `pytest.fail(...)`; needs `match` because the class alone says nothing |

To find what a registered test raises, run it with `--runxfail`, which ignores
xfail marks.

**Non-branch owner.** `upgrade-track (VNODE-598)` is the only accepted owner
that is not an `m7.*` branch. It stands for the cardano-node 11.3 watch list
(Plane VNODE-598): Dijkstra/PV12, Leios and the draft-13 batch VRF, which the
11.2.4 target does not use and which move when an 11.3.x becomes the stable
release. Any other non-`m7.` owner is rejected.

A `test_id` must name a test that exists. If its file is collected but the id
matches no test in it (the test was renamed or removed, the id has a typo, or
the data that parametrizes it is missing), the run fails with a
`divergence-registry` item that lists the stale ids. `-k`, `-m` and
`--deselect` do not hide it. A `path::name` argument does: it collects only the
tests it names, so the other ids in that file are not checked.

**To add an entry:** run the test with `--runxfail` to see what it raises,
append a `[[divergence]]` table with that `raises` to your system's file, then
run the test and check it reports `XFAIL`.

**To remove an entry:** fix the divergence. The test now reports
`XPASS(strict)` and fails. Delete the entry in the same PR.

To point the plugin at another directory, set `VIBE_DIVERGENCE_REGISTRY` or the
`divergence_registry` ini option. Relative paths resolve against the rootdir.

### Registered divergences

The table below is generated from the registry when the docs are built. The
golden-corpus entries (one per vendored golden file, `tests/conformance/golden/`)
are left out here; their per-kind summary is on the
[Test Matrix](../development/test-matrix.md#golden-corpus-status).

<!-- m7:divergence-registry -->

## Contract citation audit

The S0b ruling of 2026-12-26 (rework plan, Conventions) verifies a contract
module against the pinned Haskell source: its records' fields and
constructors, and every citation in its docstrings. The audit
(`packages/vibe-tools/src/vibe/tools/conformance/citations.py`) reads the
docstrings and `#:` attribute comments of the files it is given and checks,
against the `vendor/` checkouts at the commits in `vendor/pins.toml` (it stops
if one is not):

| Citation | Checked |
|---|---|
| `Coin.hs:93-112`, `Core/PParams.hs:204-219`, a full `vendor/` path, a `P:256` alias | the file exists (a short name resolves through the paths the docstring names, else must be unique), every range is inside it, and every range holds the declaration or instance head of a symbol the text names (written in double backticks in the sentence before it, else at the previous citation; when the file declares none of those, any name the docstring writes in double backticks, or the documented object's own name) |
| `Cardano.Ledger.Coin`, `O.C.Storage.ChainDB.API` | the module is a `.hs` file at the pins |
| `Cardano.Ledger.Coin.unCoin` | the module declares (or re-exports) the symbol |
| "there is no `Cardano.Ledger.Api.Mempool`" | the module really is absent |

A source outside `vendor/` (fs-api, resource-registry, io-classes, base) is
reported as unvendored, not checked. `test_contract_citations.py` runs the
audit over every contract module whose status file says `verified`, so a
contract module flips to `verified` only with a clean audit; M7.4.0b's card
also requires every public symbol to cite a line range.

**Declarations, not occurrences** (M7.0.0, 2026-12-28). A cited range passes
only when it holds the head of a declaration of the named symbol: its type
signature, an equation (top-level, method or local), its `data`, `newtype`,
`type`, `class` or `pattern` head, a data constructor or record field, the
`module` header, or an instance head naming it (`instance`, `deriving
instance`, a class in a `deriving` clause, a `type`/`data instance`). Names
match whole: `rationalToCoin` is not found in `rationalToCoinViaFloor`, and a
capitalised name never matches a lower-case one (`Inject` is not the method
`inject`). A class context, a `via` type, a use in a body, a comment or a
pragma declares nothing. When the sentence before a citation names a symbol
the cited file declares, that symbol is the cited definition: a range off its
head fails even if it holds another name the docstring mentions (the first
cut of the tightening let any docstring name rescue the range; the M7.0.0
review closed that, which cost M7.4.0a six rewordings and M7.5.0 one more
hold). Before this the check was name occurrence, and a
range that drifted onto lines merely using the name passed: shifted 30 lines,
300 of the 584 ranged citations of the verified ledger and Plutus contract
modules still passed; now 94 of 583 do (by 200 lines: 122 of 311, now 5). The
test file's mutants (a range one line off the head, a name found only as a
substring, an instance head outside the range, a function citation of a name
the module only uses) passed the old audit and fail this one.

Verified modules that carry citations the tightened audit fails list each one,
with the finding, under their module ID in `tests/contracts/citation_holds.py`.
The test fails on any other failing citation of a verified module and on a
held citation that now passes: the module's owner fixes the citation and
deletes its entry in the same change. Unverified contract modules have no
holds; each fixes its citations before it flips (the held-off row in the
milestones page lists the counts per module).

```bash
# Audit some files by hand (-v lists every citation and the symbol it matched)
uv run python -m vibe.tools.conformance.citations -v packages/vibe-cardano/src/vibe/cardano/ledger/core/coin.py
```

## Golden corpus lane

Every golden file the consensus, ledger and cardano-base repositories ship
(cardano-node 11.2.4 pins) runs through vibe-node in the default CI
selection, Haskell-free and Docker-free. The files are read where the
submodules put them; nothing is copied into the repo. Every other
golden-named file under the Haskell pins is accounted for outside the corpus
(below, "Outside the corpus").

| Piece | Where | What it does |
|-------|-------|--------------|
| Harness | `packages/vibe-tools/src/vibe/tools/conformance/golden.py` | The vendored roots (`CORPORA`), case ids and kinds (`describe`), the manifest, `iter_golden`/`golden_case` (the `GoldenCase` of `vibe.tools.oracle.types`), the per-case check (`check_codec_case`) and the per-kind table |
| Manifest | `tests/conformance/golden/corpus.sha256` | sha256 and case id of every golden file under m7.0.4's roots and m7.0.4b's extra roots; at the 11.2.4 pins: <!-- m7:golden-totals --> (generated) |
| Adapters | `tests/conformance/golden/golden_adapters/<system>.py` | One `CodecAdapter` per kind, wiring vibe's existing codecs (`register_codec`) |
| Codec test | `tests/conformance/golden/test_codec_goldens.py::test_golden[<case id>]` | Per the case's check mode (`check_mode`): decode and re-encode byte-identical (`round-trip`), decode only (`decode`), and for the hash goldens (Shelley-based `GenTxId_*`, Byron `HeaderHash`, `hashtx.hex`) the hash from the paired value's original bytes. `unread` files (no Haskell test reads them, `UNREAD`) are SKIPPED with the reason via `no_haskell_check`, never passing; `check_codec_case` raises `UnreadGoldenError` for them |
| Check modes | `tests/conformance/golden/test_check_modes.py` | Re-derives each extra-root file's check mode, the readers of the `ledger/` era goldens, and the unread files, from the Haskell test sources at the pins |
| Crypto test | `tests/conformance/golden/test_crypto_vectors.py` | cardano-base VRF (`Test.Crypto.VRF`) vectors against `vibe.cardano.crypto`, and the BLS12-381 (`Test.Crypto.EllipticCurve`) vectors through the uplc fork's Plutus BLS builtins (pyblst) |
| Hash pairs | `tests/conformance/golden/test_hash_pairs.py` | From the golden bytes alone: every hash golden that is a real hash is paired with the file it hashes and the Haskell hash of that file matches; the dummy ones (`mkDummyHash 0`, `serializeCborHash "golden"`) stay unpaired |
| Unread guard | `tests/conformance/golden/test_unread_goldens.py` | An unread file can never count as passing: its test carries `no_haskell_check` with the reason, `check_codec_case` refuses it, the table counts it as skipped (not pass, not divergent), and a registry entry for one fails `kind_table` and `golden_status --check` |
| Accounting | `tests/conformance/golden/test_corpus_accounting.py` | The manifest equals the checkout byte-for-byte, every case has exactly one test, every golden registry entry names a manifest case; prints the per-kind table. Outside the corpus: every golden-named file under the Haskell pins that is not in the manifest has an `OUTSIDE_CORPUS` entry, no entry is stale, each duplicate equals its primary pin's file and each `run` file is named by the test that reads it |

A case that vibe cannot pass yet is a registered divergence (strict xfail) in
its system's registry file, never a skip; each names the finding and owner
branch that fix it. The only skips are the unread files, which have no
Haskell check. The pass, skipped and divergent counts per kind are on the
[Test Matrix](../development/test-matrix.md#golden-corpus-status), generated
from the registry. Byron and TPraos
kinds are owned by the DEFER-LOW Byron and TPraos modules; Dijkstra and Leios
kinds, and the draft-13 VRF, by `upgrade-track (VNODE-598)`. A missing codec
raises `MissingCodecError` (not an `AssertionError`), so a golden entry's
`raises = ["MissingCodecError"]` turns into a real failure the day an adapter
lands and its bytes differ.

```bash
# The lane (734 tests: about 15 s serial, of it 6 s CPU; about 5 s with -n auto)
uv run pytest tests/conformance/golden
# The per-kind table in the terminal
uv run python -m vibe.tools.conformance.golden
# After a vendor bump: rewrite the manifest, then register or fix the new cases
uv run python -m vibe.tools.conformance.golden --write
```

The check is Haskell's golden check in reverse: Haskell compares `encode
example` with the file (ouroboros-consensus
`Test/Util/Serialisation/Golden.hs:93-192`, cardano-ledger
`Test/Cardano/Ledger/Binary/Golden.hs:179-225`), vibe-node decodes the file
and must re-encode the same bytes. Without the submodules the codec and crypto
tests skip locally and fail under `CI`; `--require-oracles` turns the skips
into failures too.

### Outside the corpus

The audit (M7.0.4, finding EVID-5) looks at every file under a `[[pin]]` of
`vendor/pins.toml` with a path component that says `golden` or
`test_vectors`, in any case (`GOLDEN_NAME`). A file not in the manifest must
match an entry of `OUTSIDE_CORPUS` in
`packages/vibe-tools/src/vibe/tools/conformance/golden.py`, the first that
matches. Each entry says how the files are accounted for:

- `run`: another vibe test reads them;
- `duplicate`: a second checkout's copy, byte-identical to the primary pin's file;
- `held`: an owner holds them off (a row of the S0/S4 held-off table in the
  [milestones](../development/milestones.md));
- `no-counterpart`: the node has nothing that could be compared;
- `not-golden`: not a golden file, such as a vector generator or a Haskell test
  source. Some of those sources hold their expected values inline (Shelley's
  `Serialisation/Golden/Encoding.hs`, the eras' `Binary/Golden.hs`); those inline
  cases are outside this audit, which covers golden files and vectors.

The table is generated from `OUTSIDE_CORPUS` when the docs are built:

<!-- m7:golden-outside -->

Other Haskell-shipped vectors are not golden-named and have their own lanes:
the CDDL schemas (CDDL lane, below) and the plutus-conformance corpus
(`packages/vibe-cardano/tests/plutus/conformance/test_conformance_1_71.py`, M7.5.6).

## Haskell oracle toolbox

The Haskell node decides what is correct, so the test oracle is the Haskell
node at the release the challenge targets: **cardano-node 11.2.4** (git rev
`206291115de9`). The toolbox is the image in `infra/haskell-oracle/`: the
official 11.2.4 linux release tarball (pinned by URL and sha256) on a slim
base. It holds every release binary: `cardano-node`, `cardano-cli` (11.7.0.0,
the CLI shipped with 11.2.4), `cardano-testnet`, `db-analyser`,
`db-synthesizer`, `db-truncater`, `snapshot-converter`, `cardano-submit-api`,
`cardano-tracer`, `tx-generator`, `bech32`, `kes-agent` and `dmq-node`.

**Get the image.** The build is reproducible, so build it or load a saved copy
and check the image ID against `infra/haskell-oracle/README.md` (there is no
registry push):

```bash
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  --output type=image,name=vibe-node/haskell-oracle:11.2.4,rewrite-timestamp=true \
  infra/haskell-oracle
docker image inspect --format '{{.Id}}' vibe-node/haskell-oracle:11.2.4
```

**Use it from Python.** `vibe.tools.oracle.toolbox.DockerOracleToolbox`
implements the `OracleToolbox` contract (`vibe.tools.oracle.types`) by running
one binary per call with `docker run --rm`. Host paths are bind-mounted for
the call. `VIBE_ORACLE_IMAGE` overrides the image reference.

| Method | Binary | Haskell answer |
|--------|--------|----------------|
| `version(tool)` | `<tool> --version` | release version and git rev |
| `txid(tx_cbor, era)` | `cardano-cli <era> transaction txid` | tx id from the body's original bytes, or the decoder error |
| `submit_tx(socket, magic, tx_cbor)` | `cardano-cli <era> transaction submit` | accept, or the ledger's rejection text |
| `query_tip(socket, magic)` / `query(...)` | `cardano-cli query tip` / `<era> query <what>` | N2C query results (JSON) |
| `ping_tip(host, port, magic)` | `cardano-cli ping --mode tip` | the N2N chain-sync tip (also reaches vibe); see the hash note below |
| `db_analyser(db, config, ...)` / `store_ledger(...)` | `db-analyser` | stdout plus the analysis trace (stderr); `--store-ledger` snapshots |
| `synthesize(config, creds, db, slots)` | `db-synthesizer` | a synthetic chain |

Three behaviours of the 11.2.4 binaries that the client handles, each checked
on recorded output:

- **`ping` hashes are not zero-padded.** `cardano-cli ping` prints a tip hash
  with `hexStr` (`Cardano.Network.Ping`, Ping.hs:530-531): `0x` followed by
  each byte in hex without padding, so byte `0x01` prints as `1`. The string
  usually cannot be decoded back to bytes. `PingTip.hash_hex` keeps it as
  printed; compare a known hash with `ping_hex_str(hash) == tip.hash_hex`.
- **db-analyser reports on stderr.** Its analysis tracer writes one line per
  event to stderr; stdout holds only `ImmutableDB tip: ...` and a few
  analyses' tables. `--store-ledger SLOT` snapshots at the first block at or
  after `SLOT`, in `<db>/ledger/<N>_db-analyser`, and `store_ledger` returns
  that directory.
- **Only the node's ledger verdict is a rejection.** `submit_tx` reports
  `accepted=False` only for `Error while submitting tx:
  ShelleyTxValidationError ...` (or the Byron and era-mismatch forms). A
  refused handshake, a missing socket or cardano-cli's own era check raise
  `ToolboxError`.

Every toolbox container gets `CARDANO_CLI` and `CARDANO_NODE` set, which
`cardano-testnet create-env` needs to find the binaries.

In pytest, the `oracle_toolbox` fixture (`tests/conformance/conftest.py`)
gives a toolbox and skips when docker or the image is missing. Tests that use
it are marked `oracle`; they never run in CI. Parsers of the binaries' output
are tested offline on output recorded from the 11.2.4 image
(`tests/conformance/toolbox/recorded/`).

```bash
uv run pytest tests/conformance/toolbox -m oracle
```

Both pinned builds pass these with `--require-oracles` (8 passed, no skips): the arm64 one in M7.0.2's PRs (#168, #186), and the amd64 one (`sha256:9ae7695cdc02…`, the classic-store ID) on the devnet host on 2026-12-28, in a short `devnet-run` slot inside the devnet test image with the tree of main at aed12879.

The ledger oracle (below) implements the `LedgerOracle` contract: strict
decode now, `applyTx`, `applyBlock` and digests in later conformance modules.
The CDDL validator implements `CddlValidator`. Conformance runs against the
Haskell 11.2.4 node and its own tools directly; Ogmios is not used (it compared
the Haskell node with itself through JSON).

## CDDL lane

The CDDL lane (`tests/conformance/cddl/`, module m7.0.5) checks vibe's bytes
against the Haskell CDDL specs with the tools and versions the Haskell suites
use. The tools run in a sidecar (`infra/cddl/`, see its README): Ruby `cddl`
0.12.9, `cbor-diag` 0.10.2 and `cddlc` 0.4.2 for the network specs, as
cardano-diffusion's `protocols-cddl` suite does, and `cuddle` 1.8.0.0 for the
consensus and ledger specs, as ouroboros-consensus's `cddlTestCase` does.

```mermaid
graph LR
    V["vibe codecs<br/>N2N, N2C, blocks,<br/>ImmutableDB"] -->|encode lane| S["CDDL sidecar<br/>cddl / cuddle"]
    S -->|decode lane:<br/>cddl generate, seeded| V
    H["Haskell bytes<br/>goldens, chunks,<br/>peer-sharing vectors"] -->|control 1: valid<br/>control 2: mutant invalid| S
    S --- SP["vendor/ specs<br/>network, consensus,<br/>ledger, disk"]
```

| File | What it checks | Haskell counterpart |
|---|---|---|
| `test_controls.py` | **Control 1:** every Haskell golden (`CardanoNodeToNodeVersion2/{Block,Header,GenTx,GenTxId}_*`, `disk/*`, the ledger `tx.cbor` of Shelley to Conway), the Haskell-written preview chunks, snapshot `state` files built from the `ExtLedgerState` goldens, and the Haskell-encoded peer-sharing vectors validate. **Control 2:** a known-bad mutation of each (first integer turned into a text string) does not, and fails with the schema verdict `invalid`. A check the tool could not run (unknown rule, unparsable spec) raises instead of counting as a rejection, and input that is not one CBOR item is `malformed`; tests pin both. | `goldenTestCBOR` + `cddlTestCase` (consensus `Golden.hs`, `CDDL.hs:29-64`) |
| `test_encode_network.py` | Each vibe-encoded N2N and N2C message validates against **its own message rule** (`msgAcquired`, not the protocol union, so a message under another message's tag fails). `point` and `tip` get their Cardano encodings. | the `encoding` group of `protocols-cddl` (`Main.hs:166-204`) |
| `test_decode_network.py` | 100 instances per spec from `cddl generate` with a fixed seed (in the test id) decode with some vibe decoder of the protocol, after Haskell's `handshakeFix` / `indefiniteListFix`. | the `decoding` group (`Main.hs:205-237`, `validateDecoder`) |
| `test_encode_ledger.py` | vibe's re-encoding of the node-to-node goldens satisfies the consensus N2N CDDLs; vibe's Conway tx satisfies `conway.cddl`; chunk files **written by vibe's ImmutableDB** are `chunkFile`s; vibe's `ExtLedgerState` and snapshot `state` file satisfy the disk CDDLs. | consensus N2N CDDL hooks (`Golden.hs:311-349`); none for disk |
| `test_peer_sharing.py` | LIVE-5: vibe's `MsgSharePeers` is byte-identical to the Haskell encoder's and decodes Haskell's bytes to the same addresses. The CDDL (`word32`) cannot tell byte orders apart; the Haskell vectors can. The runner-level counterparts, with no sidecar, are in `packages/vibe-cardano/tests/network/test_peersharing.py`: decoder framing (`81 00 05`, `80 02`, `83 00 05 81 02`, an address declared `82` with three fields), token-level failure (`82 04` fails at once in `StIdle`'s `waitForever`), the 5752-byte limit on both sides of the boundary, and the `prop_byteLimits` and `splits2`/`splits3` properties. | `encodeRemoteAddress` (`PeerSharing/Codec.hs:29-42`); `decodeMsg`, `byteLimitsPeerSharing` (`Protocol/PeerSharing/Codec.hs:62-93, 129-142`); `PeerSharing/Test.hs:177-195` |

Run it locally (never in CI; every test carries the `oracle` marker and skips
when `VIBE_CDDL_ORACLE_URL` is unset):

```bash
docker compose -f infra/cddl/compose.yml up -d --build   # first build ~10 min
export VIBE_CDDL_ORACLE_URL=http://127.0.0.1:8091
uv run pytest tests/conformance/cddl -q -n 8 --require-oracles
docker compose -f infra/cddl/compose.yml down
```

The M7.0.5 verification run (2026-12-28, main at aed12879, sidecar image `sha256:b17631c2ea52`): 385 passed, no skips, 4 strict xfails (Byron `GenTx`, `GenTxId` and `ExtLedgerState`, DEFER-LOW; `ExtLedgerState` Dijkstra, upgrade track).

Where vibe has no codec yet, or its bytes fail, the case is a strict xfail in
`tests/conformance/divergences/{network,n2c,serialization,consensus,storage}.toml`
with the owning module; it XPASSes, and the owner deletes the entry, when the
codec lands. Points to know when reading results:

- **The disk CDDLs are not checked by any Haskell test** and four rules have
  drifted from the encoders (`Bound` has four fields, `ShelleyLedgerState`
  three, `PraosState`'s last slot is a generic `WithOrigin`, `ExtLedgerState`
  carries a `PerasState`). The sidecar patches those rules to the encoders, and
  works around a cuddle bug with a generic rule instantiated twice; see
  [gap analysis](../specs/gap-analysis.md#entries-found-during-the-m7-rework).
  Without the patches the Haskell goldens themselves fail control 1.
- **Chunked Plutus bytes.** Real Conway blocks whose Plutus data holds a byte
  string longer than 64 bytes (written as 64-byte chunks) cannot satisfy
  `bounded_bytes` (conway.cddl:350-360 says so). The chunk tests assert that the
  blocks cuddle rejects are exactly those blocks.
- **Which pins.** The versions are those of the nix (Hydra) build of the
  Haskell CDDL tests. The GitHub Actions jobs differ: ouroboros-network's
  nightly installs `cddl` 0.8.27 on Ruby 2.7 (`.github/workflows/nightly.yml`)
  and ouroboros-consensus's CI an unpinned `cddlc` on Ruby 3.4
  (`.github/workflows/ci.yml`). The lane follows nix.
- **Verdicts.** Both tools exit 1 for a schema failure and for a check they
  could not run, so the sidecar reads their own output to tell them apart
  (`valid` / `invalid` / `malformed`, or HTTP 422 for a tool error).
- **Out of scope:** object-diffusion (Peras), N2N V16 version data and the
  Dijkstra ledger golden; the Haskell N2N handshake spec still generates V16
  proposals, which the decode lane counts against vibe's handshake decoder.

## Ledger oracle (Haskell 11.2.4 libraries)

The strongest offline oracle is the **ledger oracle** in `infra/ledger-oracle/`:
a small Haskell program built against the exact library set of cardano-node
11.2.4 (cardano-ledger-conway 1.24.0.2, cardano-protocol 0.2.0.3,
ouroboros-consensus 5.5.0.0, GHC 9.6.7, every other package frozen to the
node's own build plan). It answers "does Haskell accept these bytes, and which
hash does it compute from them?" for transactions, transaction parts, headers
and blocks, through the same decoders the node runs: `decodeFullAnnotator` for
the ledger types and the hard-fork-combinator disk and node-to-node codecs of
`CardanoBlock`.

| Tier | Oracle | Needs | Runs in CI |
|------|--------|-------|-----------|
| Goldens | Haskell golden files in `vendor/` | nothing | yes (`golden`) |
| Ledger oracle | `vibe-node/ledger-oracle:11.2.4` image | Docker, the image | no (`oracle`) |
| Live node | cardano-node 11.2.4 on the devnet | the devnet | no (`oracle`, `devnet`) |

```bash
# reproducible build (~30 min cold); the image ID must be a pin in infra/ledger-oracle/README.md
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  --output type=image,name=vibe-node/ledger-oracle:11.2.4,rewrite-timestamp=true infra/ledger-oracle
uv run pytest tests/conformance/test_ledger_oracle_decode.py -q -p no:cacheprovider
```

The image is pinned like the toolbox: `vibe.tools.oracle.ledger.PINNED_IMAGES`
holds the reproducible build's image IDs, the client refuses any other image,
and every frozen `*.meta.json` records the ID that produced it.

From Python, `vibe.tools.oracle.ledger.SubprocessLedgerOracle` runs the image
and implements `LedgerOracle.decode`. An answer with `ok: false` is Haskell
rejecting the bytes; a request the oracle cannot answer (unknown kind or era,
unsupported protocol version) raises `LedgerOracleError`, so a differential
test never counts it as agreement. The oracle's own verification (it decodes
every consensus and ledger golden, its GenTxId hashes equal the goldens, its
`--version` matches the 11.2.4 release notes, and its verdicts on 17
short-signature-class and 1,000 seeded byte mutations of the Conway golden transaction
equal `cardano-cli 11.2.4`) is
`tests/conformance/test_ledger_oracle_decode.py`. Its run on the pinned `e7`
image and the pinned toolbox is frozen (module m7.0.8, table below), so every
one of those claims is also checked offline. The decode questions cover every
golden of the decode kinds: the `Block`, `Header` and `GenTx` goldens, the
node-to-client `GenTx` and `ApplyTxErr` goldens, and each era's `tx.cbor`.
The `SerialisedBlock_*` and `SerialisedHeader_*` goldens wrap placeholder
strings (`Serialised "<CARDANO_BLOCK>"`, `"<HEADER>"`;
`Test/Consensus/Cardano/Examples.hs:190`, `Test/Consensus/Shelley/Examples.hs:124,282`),
not blocks. The disk-state goldens (`AnnTip`, `ChainDepState`,
`ExtLedgerState`, `LedgerState`) are ledger state, not decode kinds; state
belongs to `load_snapshot` (m7.0.10). Since m7.0.10 the oracle
also loads real ledger snapshots and applies transactions on the mempool's
path (`load_snapshot`, `tick`, `apply_tx`, `digests`) and runs single
cardano-ledger-binary decoders (`decode_primitive`). Since m7.0.10b it also
decodes what LocalTxSubmission carries (`n2c-gentx`, the `MsgSubmitTx`
GenTx at `NodeToClientV_23`; `n2c-apply-tx-err`, the `MsgRejectTx` reason)
and re-encodes values (`encode`: Haskell's `serialize' version` of
`BlocksMade`, `PParams`, `PParamsUpdate`, vote maps, `VotingProcedures`,
`CostModels`; `update_cost_models`: `updateCostModels` precedence).
`oracle`-marked checks of those are
`tests/conformance/test_ledger_oracle_state.py`. The wire protocol and the
pins are documented in `infra/ledger-oracle/README.md`.

### Frozen oracle output: the decoder corpus and ledger-rule vectors

CI never runs Docker or Haskell, so what the oracle says is frozen into the
repository as `golden` vectors, each with the command that regenerates it:

| Vectors | Produced by | Checked offline by | Regenerate |
|---|---|---|---|
| `packages/vibe-cardano/tests/binary/golden/primitive_decoders.oracle.jsonl`: the oracle's `decodeFullDecoder` verdict on every (case, version) row of the m7.1.1 primitive corpus (769 when m7.0.10 froze it, 904 now; re-checked on the pinned `e7` image) | `decode_primitive` | `packages/vibe-cardano/tests/binary/test_decoder_oracle.py`: the corpus's own expectations and vibe's decoder both equal it | `python -m vibe.tools.oracle.primitive_table` (`--check` to compare) |
| `tests/conformance/vectors/oracle-decode/` (`goldens.jsonl`, `cli_mutations.jsonl.gz`, `meta.json`): the oracle's own acceptance run (m7.0.8). Its answer to each of the 82 decode questions of `test_ledger_oracle_decode.py` (every consensus golden of the decode kinds, each era's `tx.cbor`, the Conway header list-length variants at decoder versions 9 to 12), and, on the Conway golden tx, its 17 short-signature-class and 1,000 seeded byte mutations, the oracle's `tx` decode next to `cardano-cli 11.7.0.0 conway transaction txid` (the CLI of the 11.2.4 release), equal on all 1,018. Each input has its SHA-256 | the pinned oracle image `11.2.4-e7` (`sha256:47a3d1a8…`) and the pinned toolbox (`sha256:66690566…`); nothing is frozen unless oracle and cardano-cli agree on every case | `tests/conformance/test_ledger_oracle_decode_vectors.py` (pins, the questions and their SHA-256s against `vendor/`, the mutation corpus from its seed, and every acceptance claim on the frozen answers; the era indices are vibe's `ERA_NAMES`) | `python -m vibe.tools.oracle.decode_vectors` (`--check` re-runs and compares) |
| `tests/conformance/vectors/oracle-decode/edges/` (`cases.jsonl.gz`, `manifest.json`, and Haskell's `answers.jsonl.gz` with its `meta.json`, and its node-to-node `n2n-answers.jsonl.gz` with `n2n-answers.meta.json`): the decode-edge probes (m7.0.8c, coverage-audit gap G3) in both directions. The redeemer record lengths in both encodings (wire-113), every address header byte in an output and a withdrawal and every network nibble in four other account fields (wire-104), duplicate metadata keys at the top level and nested at depths 1 to 8 in the three auxiliary-data forms (wire-109), the IsValid segment under tag 258, 259 and 30 (blocks-body-12), the generic structural edits of the audit's section 4.1 (delete, duplicate or swap a map entry or list element, definite/indefinite flip, widened head, byte string length +/-1, drop or swap tags 24/258/259/30, tag 258 added, record arity +1, an unknown map key) on one case of each of the 100 corpus kinds Haskell accepted (gate corpus v3), capped at 96 per kind and stratified by edit, and the body edits again re-signed (92 kinds whose keys are the generator's), and the `GenTx` envelope under every era index. 15,640 cases, 30,553 decode requests (every transaction as `tx` and as `n2c-gentx`). No answer is in the inputs | inputs: `vibe.tools.oracle.decode_edge_vectors` from the committed M7.4.21 corpus and the vendored goldens; answers: the pinned oracle image `11.2.4-e7`, op `decode`, frozen on the devnet host (2026-12-30, again over gate corpus v3; 8,323 accepted, 22,230 rejected, no exception), `meta.json` names the image ID | `tests/conformance/test_decode_edge_vectors.py` checks the inputs rebuild byte for byte, the manifest, the re-signing and each probe's shape. It then runs vibe's production decoders: the node's LocalTxSubmission codec on the `MsgSubmitTx` frame, Conway's registered `GenTx` payload decoder, and the strict block decoder that block-fetch and the ChainDB register. Against Haskell, per group and per kind, it compares the verdict both ways and the TxId on all 30,553 requests, the failure offset on every refused `GenTx`, and the whole text of every envelope or block refusal. vibe agrees on all of them. A transaction's own failure text is the pycardano fork's, so `test_transaction_failure_text_is_haskells` is 16 strict xfails (VNODE-686): 10,807 `tx` and 7,435 `n2c-gentx` rows differ, 3,876 agree. Over node-to-node the same `GenTx` bytes go through the node's TxSubmission2 codec against Haskell's `decodeNodeToNode` at `CardanoNodeToNodeVersion2` (15,558 answers, equal to the N2C ones): the verdict, the TxId, every offset and every envelope text agree | `python -m vibe.tools.oracle.decode_edge_vectors --write` (inputs), `--freeze` (answers; `--check` re-asks and compares), `--freeze-n2n` and `--check-n2n` (the N2N answers; on the devnet host, `EDGE_N2N_FREEZE=1` of `oracle_checks_devnet.sh`) |
| `tests/conformance/vectors/ledger/apply_tx.jsonl` + `apply_tx.meta.json` + `devnet-conway/`: 500 devnet transactions, each accepted (with its TxId) or rejected (with the `ApplyTxErr` text and N2C CBOR, or the decoder failure), from a real 11.2.4 ledger snapshot ticked to `S + 1` | `load_snapshot`, `tick`, `apply_tx` in order, and a live cardano-node 11.2.4 answering `cardano-cli transaction submit` at the same tip; nothing is frozen unless the two agree on every transaction | `tests/conformance/test_ledger_apply_tx_vectors.py` | `infra/ledger-oracle/README.md`, "Ledger-rule vectors" |
| `tests/conformance/vectors/ledger/n2c_submit.jsonl` + `n2c_submit.meta.json` + `devnet-conway-n2c/`: the short-signature case over raw N2C. The seven 63-byte-signature corpus transactions and five controls, sent as `MsgSubmitTx` to a live 11.2.4 node: its answer (connection closed by a codec failure, `MsgAcceptTx`, or `MsgRejectTx` with reason bytes), trace lines, mempool and tip | a live cardano-node 11.2.4 (`infra/ledger-oracle/scripts/n2c_submit.py`) and the oracle's `n2c-gentx`, `apply_tx` and `n2c-apply-tx-err`; frozen only because they agree on all 12 steps | `tests/conformance/test_ledger_n2c_submit_vectors.py` (the node's N2C codec, `node_codec_local_tx_submission`: strict xfail, N2C-SUBMIT-CODEC, until the m7.1.13 `GenTx` decoder); `packages/vibe-cardano/tests/network/n2c/test_n2c_server_cutover.py` sends all 12 frames to the running listener (no reply, EOF, nothing admitted) | `infra/ledger-oracle/README.md`, "Raw N2C submission" |
| `tests/conformance/differential/tx/vectors/mutations.jsonl.gz` + `mutations.meta.json`: the tx differential's mutation corpus, 444 seeded edits (37 kinds, 12 each) of the transactions Haskell accepted in the m7.0.10 corpus, each with Haskell's verdict (accepted with its TxId, rejected with the `ApplyTxErr` CBOR and constructor classes, or undecodable) and the N2C GenTx codec's answer | the pinned oracle image `11.2.4-e3` (`sha256:04ad95cf…`): `load_snapshot`, `tick`, the corpus threaded, then `apply_tx` of each mutation against the state before its base, `decode` (`tx`, `n2c-gentx`) | `tests/conformance/differential/tx/test_tx_differential.py` (pin, counts, seed reproducibility, the short-signature class; vibe's four sinks are strict xfails) | `python -m vibe.tools.conformance.txdiff --freeze` (`--check` replays and compares) |
| `packages/vibe-cardano/tests/ledger/golden/encode.oracle.jsonl` + meta: 86 Haskell encodings around the 23-entry threshold (`BlocksMade` at versions 1/2/9/10, `PParams`, `PParamsUpdate`, committee and DRep vote maps, `VotingProcedures`, `CostModels`, `updateCostModels` cases) | `encode`, `update_cost_models` | `packages/vibe-cardano/tests/ledger/core/test_encode_oracle.py` (`BlocksMade`; the rest wait for m7.4.2 and m7.4.3) | `python -m vibe.tools.oracle.encode_vectors` (`--check` to compare) |
| `packages/vibe-cardano/tests/ledger/golden/blocks_made_decode.oracle.jsonl` + meta: Haskell's `decodeFullDecoder version` of `decCBOR @BlocksMade` on the ten decode pins (duplicate pools from version 9 and below it, version 1's increasing definite keys, a short key hash, negative and bignum `Natural`; M7.4.1) | `encode` with `value_cbor` | `packages/vibe-cardano/tests/ledger/core/test_base_types_decoding.py` (`test_blocks_made_pins_agree_with_haskell_oracle`: verdict, value and failure text) | `python -m vibe.tools.oracle.blocks_made_decode_vectors` (`--check` to compare; `BM_FREEZE=1` of `oracle_checks_devnet.sh` on the devnet host) |
| `tests/conformance/vectors/consensus/gen-header/` (`contexts.jsonl`, `samples.jsonl.gz`, `invalid.jsonl`, each with a meta): 7,000 Praos headers, 1,000 per `Mutation`, drawn by Haskell's `genSample` from seeds 0 to 103 (104 batches of 100), with the context each was made in and Haskell's verdict: every `NoMutation` header accepted, every mutated one rejected with `expectedError`'s `PraosValidationErr` constructor, none `Invalid` | the pinned oracle image `11.2.4-m7010c` (`sha256:df7a7c36…`): `gen-header-seeded`, then Haskell's `gen-header validate` | `tests/conformance/consensus/test_genheader_vectors.py` (files, metas, pin, seeds and verdicts; vibe's header decode of all 7,000 passes; vibe's Praos checks (m7.3.9a) give all 7,000 Haskell's verdict through the product `validate_view` (m7.3.5)) | `python -m vibe.tools.oracle.genheader_vectors --run` (`--check` regenerates from the seeds and re-validates) |
| `tests/conformance/vectors/consensus/gen-header-crafted/` (`verdicts.jsonl.gz` + meta): 24,000 edits of the frozen gen-header samples, each labelled `NoMutation`, with Haskell's verdict and its `show` of every rejection (all eleven `PraosValidationErr` constructors with their fields) | the same pinned image: Haskell's `gen-header validate` on the samples `vibe.tools.oracle.genheader_crafted` builds | `tests/conformance/consensus/test_genheader_vectors.py` (meta, the SHA-256 of every rebuilt sample, and vibe's error rendered as Haskell's `show`, equal on every row) | `python -m vibe.tools.oracle.genheader_crafted --run` (`--check` rebuilds, re-validates, compares) |

The ledger-rule vectors follow the formal spec's shape: environment (the
snapshot, the slot), state (the ticked `NewEpochState` in
`apply_tx.meta.json`, then each accepted transaction's successor), signal (the
transaction), result (accept, or the predicate failure). The corpus mixes
valid spends, chained spends of mempool-only outputs, and rejections for a
low fee, unbalanced value, flipped, missing and wrong-key signatures,
validity intervals, unknown and double-spent inputs, outputs below the
minimum, the wrong network, oversized transactions, resubmissions, and
63-byte signatures (the short-signature case: Haskell fails the decode). vibe's
side of these checks is registered as strict-xfail entries in
`tests/conformance/divergences/ledger-tx.toml`, owned by the modules that
implement the Conway transaction decoder and the mempool rule.

### Tx differential (m7.0.9)

The same transaction bytes go to Haskell and to vibe, and the verdicts are
compared (`vibe.tools.conformance.txdiff`). A verdict has four outcomes, not
two: `accepted`, `ledger_reject` (`MsgRejectTx` with the `ApplyTxErr`),
`undecodable` and `timeout`. `undecodable` is what Haskell does with a GenTx
its codec cannot read: over N2C the codec failure ends the connection and the
client sees EOF, with no `MsgRejectTx` (the live run in `n2c_submit.jsonl`).

```mermaid
flowchart LR
    C["apply_tx.jsonl<br/>500 cardano-cli txs"] --> M["mutations.py<br/>37 kinds, seed 9"]
    M --> X["TxCase bytes"]
    C --> X
    X --> H["Haskell: OracleVerdicts<br/>(frozen: FrozenVerdicts)"]
    X --> V["vibe: decode / library /<br/>mempool / n2c sinks"]
    H --> K{"compare"}
    V --> K
    K --> R["stage, TxId,<br/>ApplyTxErr bytes or class"]
```

**Mutations** (`vibe.tools.conformance.mutations`) edit a byte-exact item
tree, so what a mutation does not touch keeps its bytes and its TxId. Nothing
is re-signed (the devnet keys never leave the devnet host): a mutation either
leaves the body alone or changes it, and then Haskell also reports the broken
witnesses. The short-signature class (signature 63/65 bytes, vkey 31/33)
comes first, then what the decoders check (duplicate keys, trailing bytes,
empty sets with and without tag 258, indefinite containers, non-minimal
integers, the is-valid flag, 3- and 5-element transactions, a 31-byte pool
metadata hash, a negative fee) and ledger cases that need no keys (wrong
network, a duplicated or missing input, TTL and validity-start edges, a
transaction of exactly `maxTxSize` and one byte over, an out-of-range
redeemer index). Haskell's answers, frozen from the pinned image:

| Haskell verdict | Kinds |
|---|---|
| undecodable | the short-signature class, duplicate body or witness keys, a trailing byte, empty certificates (tagged or not), an empty tagged vkey-witness set, a duplicated input, a negative fee, an integer is-valid flag, a 5-element transaction |
| accepted (the base's TxId) | an indefinite transaction array or witness set, a non-minimal witness-set key or length, the 3-element form without the flag |
| ledger_reject | everything else, including the 31-byte pool metadata hash (it decodes, and gets the same classes as the 32-byte control) and `maxTxSize + 1` (`MaxTxSizeUTxO` at `txMeasurePhase1`) |

**Sinks.** `decode` (the Conway `Tx` decoder; decodability and TxId),
`library` (the ledger's `MEMPOOL` entry point; only cases that reach
Haskell's `applyTx`), `mempool` and `n2c`.

- `mempool` is `MempoolImpl` over `CardanoMempoolInstances` (m7.8.9d) on the corpus's frozen ticked `NewEpochState`, with in-memory tables (`vibe.tools.conformance.cardano_mempool`). Each case is judged against the mempool state before its base.
- `n2c` is the node's wired LocalTxSubmission run, in process (`txdiff.in_process_n2c_transport`, m7.8.10b), over the same mempool: one channel per case, and the mempool state restored to before the case's base. A closed connection counts only when the run ended with `DecoderFailure`; every other exception is re-raised.

Since m7.8.9d every pair of both sinks passes. A transaction the ledger cannot judge yet (a Plutus script, m7.4.9b) would fail its pair with `NotImplementedError` naming `MempoolFailClosed`. Each `(sink, kind)` pair is one
test, `test_vibe_matches_haskell[<sink>-<kind>]`, registered as a strict xfail
in the owning system's file (serialization, ledger-tx, mempool-forge, n2c).
A decoder or rule module plugs in by deleting the entries its PR flips.

**Comparison.** The stage, then an accepted case's TxId and a rejection's
`ApplyTxErr`: byte-equal when both sides have the N2C bytes, else the
constructor classes parsed from Haskell's `show` text (until
`ApplyTxError.to_cbor` lands). An undecodable case compares the stage only.
Each vibe verdict carries `elapsed_ns`, the timing column; it is never
compared or frozen.

```bash
# Freeze (pinned image only), or replay and compare
python -m vibe.tools.conformance.txdiff --freeze
python -m vibe.tools.conformance.txdiff --check
```

### Haskell storage-model traces (m7.0.10b)

The ChainDB and LedgerDB are not verified against Python ports of Haskell's
test models. A Python port of a model only shows that our code agrees with our
reading of Haskell. Instead, the `storage-traces` image runs **Haskell's own**
storage-test generators and storage functions with fixed seeds, and freezes
every case with Haskell's answer. It is built from
`infra/ledger-oracle/Dockerfile` with `--target storage-traces`, on the
oracle's frozen 11.2.4 build plan. vibe must reproduce each answer exactly.

```mermaid
flowchart LR
  T["ouroboros-consensus 5.5.0.0<br/>storage-test Paths.hs<br/>(generators, unchanged)"] --> X["storage-traces<br/>(GHC 9.6.7, 11.2.4 freeze)"]
  L["Impl/Paths.hs<br/>isReachable, computePath,<br/>maximalCandidates"] --> X
  X -->|"fixed seeds, JSONL"| V["tests/conformance/vectors/<br/>storage/chaindb-paths/"]
  V --> C["loader test (CI):<br/>well-formed, self-consistent"]
  V --> R["replay against vibe's<br/>storage/chain_db/paths.py<br/>(module 6.2, PR #214)"]
```

| Vectors | What Haskell computed | Checked offline by | Replayed against vibe by |
|---|---|---|---|
| `chaindb-paths/is_reachable.jsonl` (300 cases) | `ReachableSetup` exactly as its `Arbitrary` instance makes it, and `isReachable`'s `ChainDiff` (`prop_isReachable` holds on every case) | `tests/conformance/storage/test_chaindb_paths_vectors.py` | module 6.2 (PR #214) |
| `chaindb-paths/is_reachable_extra.jsonl` (150 cases) | `isReachable` on the inputs `ReachableSetup` never makes (blocks missing from the VolatileDB, forks below the chain's anchor or from genesis), built from Haskell's generators, so that every branch of `isReachable` has cases | same | module 6.2 |
| `chaindb-paths/compute_path.jsonl` (300 cases) | `computePath` over a VolatileDB block-info map and stream bounds: `Nothing` or the `Path` constructor and its points | same | module 6.2 |
| `chaindb-paths/maximal_candidates.jsonl` (200 cases) | `maximalCandidates` over a chain with up to four forks, in Haskell's order, with and without a size limit | same | module 6.2 |

Each file has a `.meta.json`. It records:

- the exporter image ID;
- GHC and the linked versions;
- the seeds;
- the file's SHA-256;
- a coverage summary;
- the JSON form.

`infra/ledger-oracle/README.md`, "Storage-model traces", documents the
design, the pin and the JSON form. The loader test runs in default CI without
Docker. It checks only that the files load and agree with their metas, and
that Haskell's answers are consistent with their inputs. It never claims
agreement with vibe. The replay is the consumer module's test.
`python -m vibe.tools.oracle.storage_traces --check` reruns the pinned
`storage-traces` image on the recorded seeds and compares byte for byte; on
2026-12-26 (wave V) both passes, the ChainDB Paths cases and the LedgerDB V2
traces, came out identical.

The `chaindb-paths` replay is `tests/conformance/storage/test_chaindb_paths_replay.py`
(module 6.2, VNODE-520). It also runs in default CI without Docker. It runs vibe's
`is_reachable`, `compute_path` and `maximal_candidates` on all 950 cases and compares each
result with Haskell's in the same JSON form. It also checks each file's case count, so a
truncated file fails. vibe agrees on every case.

Regenerate:

```bash
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 --target storage-traces \
  --output type=image,name=vibe-node/storage-traces:11.2.4,rewrite-timestamp=true infra/ledger-oracle
python -m vibe.tools.oracle.storage_traces          # writes the files (pinned image only)
python -m vibe.tools.oracle.storage_traces --check  # byte-for-byte comparison
```

#### Pass 2: LedgerDB V2 state-machine traces

Pass 2 runs storage-test's `Test.Ouroboros.Storage.LedgerDB.StateMachine`, a
quickcheck-dynamic `StateModel`. It uses the in-memory V2 backend on fs-sim's
simulated file system, as Haskell's `InMemV2` property does; the LSM backend
is never run. The command lists come from quickcheck-dynamic's own generator
over Haskell's `Model`. Each command runs through Haskell's `perform`, and
Haskell's postconditions check every response. Haskell's property
`prop_sequential` runs on the same list and held on every case. The
exporter only logs: one JSON line per command, with Haskell's response.

```mermaid
sequenceDiagram
  participant G as quickcheck-dynamic generator<br/>(Haskell's Model)
  participant P as Haskell's perform<br/>(in-memory V2 LedgerDB)
  participant J as JSONL trace
  participant R as PR #209 replayer<br/>(vibe's V2 LedgerDB)
  G->>P: Init, ValidateAndCommit, GetState, DropAndRestore, ...
  P->>P: postcondition / postconditionOnFailure
  P->>J: command + response (+ handles, files)
  J->>R: same command, same response expected
```

| Vectors | What Haskell ran | Replayed against vibe by |
|---|---|---|
| `ledgerdb-v2/state_machine-*.jsonl` (186 traces of 200 cases; 14 cases generate no command) | Haskell's generator and property, unchanged | module 6.3 (PR #209) |
| `ledgerdb-v2/negative-*.jsonl` (97 of 100) | the same generator, with the rollbacks past the limit that Haskell's precondition drops run as negative actions: `ValidateExceededRollBack`, which Haskell's own runs never reach | module 6.3 |
| `ledgerdb-v2/forks-*.jsonl` (93 of 100) | `negative` plus forks to *different* blocks (Haskell's `genBlocks` only makes fork 0) | module 6.3 |
| `ledgerdb-v2-invalid/invalid-*.jsonl` (94 of 100) | `forks` plus blocks marked `Invalid`: the command is refused, and the model and the LedgerDB keep their state | module 6.3, once the replayer reads `valid` / `"invalid"` |

Each batch has one `.meta.json`. It records:

- Haskell's per-case verdicts (property, postconditions, handle balance);
- every file's SHA-256;
- the seeds and the image ID;
- the linked versions and the module hashes;
- a coverage summary that counts commands per LedgerDB branch (the kinds of
  rollback, exceeded and invalid commands, reopening with or without a
  snapshot, the snapshot commands).

The trace form extends the one the #209 replayer reads: it only adds fields.
`infra/ledger-oracle/README.md` ("Pass 2") documents the form, the batches
and the coverage. The offline loader test is
`tests/conformance/storage/test_ledger_db_v2_vectors.py`.

### Praos header generator: gen-header (m7.0.10c)

Praos header validation (module 3.9) is checked against headers that
**Haskell's own generator** made and **Haskell's own validator** judged.
The ledger-oracle image carries ouroboros-consensus 5.5.0.0's
`executable gen-header` (`ouroboros-consensus.cabal:2216`), compiled
unchanged against the oracle's frozen 11.2.4 build plan. It is run with
`--entrypoint gen-header`, and it has two commands:

| Command | Haskell code | Output |
|---|---|---|
| `generate --count N` | `generateSamples` (`Test/Ouroboros/Consensus/Protocol/Praos/Header.hs:127`): one `genContext`, `N` headers, each with a `Mutation` drawn by `genMutation` (weights 4 for `NoMutation`, 1 for each of the six mutations) | a JSON array of `[GeneratorContext, {header, mutation}]` |
| `validate` | `Cardano.Tools.Headers.validate` (`Headers.hs:80-112`): `doValidateKESSignature` then `doValidateVRFSignature` (`Praos.hs:576-668`) | one line per sample: `Valid m`, or `Invalid m "message"` |

`Valid m` means the header was accepted (`NoMutation`) or rejected with the
`PraosValidationErr` constructor that `expectedError m` (`Header.hs:240-260`)
requires:

| Mutation | Expected `PraosValidationErr` |
|---|---|
| `NoMutation` | none: accepted |
| `MutateKESKey` | `InvalidKesSignatureOCERT` |
| `MutateColdKey` | `InvalidSignatureOCERT` |
| `MutateKESPeriod` | `KESBeforeStartOCERT` |
| `MutateKESPeriodBefore` | `KESAfterEndOCERT` |
| `MutateCounterOver1` | `CounterOverIncrementedOCERT` |
| `MutateCounterUnder` | `CounterTooSmallOCERT` |

Haskell's names cross over here: `MutateKESPeriod` moves the certificate's
start period past the current one, and `MutateKESPeriodBefore` moves the slot
past the key's last period. gen-header has **no seed option and no mutation
option**. QuickCheck's `generate` draws a fresh seed on every call, and
`genMutation` picks the mutations. `Valid m` proves the constructor only: the
error's fields are not compared (a recorded gap, "Conformance — the gen-header
vectors compare the PraosValidationErr constructor, not its fields" in
`docs/specs/gap-analysis.md`).

So that vectors can be regenerated, the image also carries
`gen-header-seeded`, **ours** (`infra/ledger-oracle/gen-header/seeded/Main.hs`).
`--seed S --count N` evaluates Haskell's own generator as
`unGen (resize N genSample) (mkQCGen S) 30`: QuickCheck 2.18.0.0's `generate`
with its fresh seed replaced by `mkQCGen S` (`Test/QuickCheck/Gen.hs:233-239`,
`Test/QuickCheck/Random.hs:86-91`). It prints the result exactly as
`generate` does, and Haskell's unchanged `validate` judges it. The same seed
and count give the same bytes.

From Python, `vibe.tools.oracle.genheader.GenHeader` runs the pinned image by
its checked ID (`generate`, `generate_seeded`, `validate`, `version`). It
parses the JSON and `show` output strictly: an unknown field or constructor,
a wrong key size, a verdict for another mutation or a seed outside 0 to
2^63 - 1 raises `GenHeaderError`. `vibe.tools.oracle.genheader_vectors`
builds module 3.9's vectors. Batch `b` is `gen-header-seeded --seed b --count
100`, judged by `validate`; batches run until every mutation has 1,000
samples that `validate` calls `Valid`, and those are kept with their context
and expected error. The samples are written as `samples.jsonl.gz`, gzipped
reproducibly (level 9, mtime 0, no file name). Every meta records each
batch's seed, and the SHA-256 of the content (and, for the samples, of the
`.gz` too).

- `--run` writes `tests/conformance/vectors/consensus/gen-header/`. It works
  only with a pinned image.
- `--check` regenerates every batch from its recorded seed and re-runs
  `validate`. The files, the `.gz` included, must come out byte for byte. It
  then re-validates the frozen samples as read back, and holds every row to
  what `--run` writes, `expected_error` included.
- `--preview DIR` is for a dev build: it writes to a scratch directory
  outside `tests/`.

On 2026-12-26 (wave V) `--check --image vibe-node/ledger-oracle:11.2.4-e7` (the
pinned e7 image, which carries the same `gen-header`) regenerated all 104
batches byte for byte and re-validated the 7,000 samples with identical
verdicts.

The Docker-free tests are `tests/conformance/consensus/test_genheader_client.py`.
They cover the parsers on recorded dev-build output (Haskell's `generate` and
the seeded exporter's), the fail-closed paths, the seed and meta handling,
the gzip determinism, `--check`'s regeneration, and the refusal to write with
an unpinned image. The Docker test is `test_genheader_oracle.py` (marked
`oracle`).

The vectors are frozen from the pinned image `11.2.4-m7010c`
(`sha256:df7a7c36…`; "Frozen oracle output" above).
`tests/conformance/consensus/test_genheader_vectors.py` reads them without
Docker or Haskell. It checks every file against its meta (content and `.gz`
SHA-256 and size, and the `.gz` equal to `gzip_bytes` of the content), the
pin, the seeds and counts, a strict parse of every row, and Haskell's
verdict on every row. A single flipped byte in the `.gz`, in its header, in
the uncompressed text (re-gzipped) or in `contexts.jsonl` fails it. vibe's
side runs `Headers.hs`'s `validate` with vibe's functions and requires
Haskell's verdict on all 7,000 headers. vibe's header decoder (m7.1.5)
reads all of them and vibe's Praos checks (m7.3.9a) give every one Haskell's verdict, read through the product `validate_view` (m7.3.5's `validateView` / `protocolHeaderView`). The crafted set
(`gen-header-crafted/`) adds Haskell's errors with their fields, and vibe's
error, rendered as Haskell's `show`, equals each one. The tests call the
checks directly and change nothing on the live path.

## Block differential (m7.0.11a)

`tests/conformance/differential/block/` puts one question to vibe and to
Haskell: does this block extend this chain? Haskell's answers come from the
ledger oracle's `apply_block` op (the LedgerDB forker's `tickThenApply`,
`Storage/LedgerDB/Forker.hs:424-457`; "Block application endpoint" in
`infra/ledger-oracle/README.md`), frozen from the pinned e5 image by
`python -m vibe.tools.oracle.block_vectors` into
`tests/conformance/vectors/block/`.

```mermaid
flowchart LR
    S["db-synthesizer chain<br/>(devnet conway profile)<br/>ImmutableDB + snapshots"] --> M["blockdiff mutations<br/>kes_flip, body_indefinite,<br/>foreign_body, duplicate, orphan"]
    S --> H["apply_block (e5)<br/>tickThenApply / tickThenReapply"]
    M --> H
    H --> V["verdicts.jsonl<br/>+ control"]
    V --> T3["vibe chain sink<br/>(the node's ChainDB, ChainSelSink)"]
    V --> T2["vibe ledger sink<br/>(tick_then_apply)"]
```

* **The chain.** `infra/devnet/scripts/block_chain.py` runs the 11.2.4
  `db-synthesizer` offline in the devnet-init image over the devnet `conway`
  profile (k 5, epochs of 500 slots): 109 blocks across three epochs, with
  db-analyser snapshots after the first block and near slots 700, 1300 and
  the tip. The ImmutableDB, the snapshots and the genesis files are kept;
  the keys are not.
* **The transaction chain** (m7.4.25). `db-synthesizer` forges empty blocks
  only, so `infra/devnet/scripts/tx_block_chain.py` makes a second chain,
  `devnet-conway-tx-chain/`, with a live peerless 11.2.4 producer node
  (`--bulk-credentials-file`, the three pools) fed 16 transactions over
  node-to-client LocalTxSubmission: payments, a mint and a burn, native-script,
  PlutusV1/V2/V3 and reference-script spends, two `IsValid = False`
  transactions, certificates, a withdrawal and metadata, in blocks 1 to 5 of 64.
  chain.json lists which block carries which transaction, the devnet-init image
  ID and the node's version. `block_vectors --run <out> --chain
  devnet-conway-tx-chain` freezes its cases into `tx-chain-verdicts.jsonl`;
  the indefinite-length-body case is made only for blocks with no transactions.
* **The snapshot-to-slot replays** (m7.4.25). `python -m
  vibe.tools.oracle.replay_vectors` applies every block after a db-analyser
  snapshot A up to the first at or after an end slot through e5's
  `apply_block`, freezing each block's tip and its `ExtLedgerState`, UTxO and
  (with `--nes-every`) whole `NewEpochState` digests, the SHA-256 of every
  input file and a control against db-analyser's own snapshot B.
  `test_preview_replay.py` replays the same blocks through vibe's
  `ExtLedgerApplyBlock` in both modes and compares every row and, at the end,
  B's `state` and `tables` files byte for byte: `devnet-replay/` (the
  db-synthesizer chain, 0 to 1812) and `tx-chain-replay/` (the transaction
  chain, 95 to 1462) run offline; `preview-replay/` (1,211 preview blocks) is
  gated on `VIBE_PREVIEW_DB`, `VIBE_PREVIEW_SNAPSHOT_A` and `_B`.
* **The cases** (`vibe.tools.conformance.blockdiff`), each applied to its
  parent's state: every block (validated, and reapplied with the same
  digests), the block with one KES-signature byte flipped, the body re-encoded
  as an indefinite-length list (one byte longer, so BBODY's size and hash
  checks fail), a foreign Conway body (every ninth block), the parent block
  given again (a duplicate) and the next block (an orphan). A case stores its
  bytes' SHA-256, never the bytes; the test rebuilds them from the chain.
* **The control.** `apply_block` from the first snapshot reaches the tip and
  every digest (`ext_ledger_state`, UTxO, governance, protocol parameters,
  pool distribution, Praos state) db-analyser stored at each later snapshot,
  Haskell against Haskell.
* **The vibe side.** A `VibeLedgerSink` (`load`, `apply`) compares case by
  case and a `VibeChainSink` (`add_block`, `tip`) compares the tip after each
  step of a chain scenario. `chain_scenario` takes only cases whose hash
  differs from the valid block's or that repeat a stored one: a body
  mutation keeps its header's hash, and what a ChainDB does with a second
  block of a known hash is part b's question (ChainDB session ops on the
  oracle). Verdicts agree (`compare_verdicts`) when both accept, or both
  reject with the same error. Since M7.0.11f that comparison is strict: vibe's
  error path is Haskell's whole path down to its leaf (every wrapper, the era
  and the error constructor, no fewer and no more; `HASKELL_WRAPPERS` names the
  wrapper constructors with their Haskell sources), every
  `BlockTransitionError` failure is Haskell's down to its leaf, all of them in
  Haskell's order, and every error's arguments are Haskell's: the hashes, byte
  strings, numbers, redeemer purposes, `Network`s and credential constructors
  (`KeyHashObj`/`ScriptHashObj`) of the oracle's `Show` text, in order
  (`haskell_atoms`), against the same atoms of vibe's error (`vibe_atoms`). So
  a `Mismatch`'s supplied and expected values, `UnexpectedBlockNo`'s block
  numbers, `UnexpectedPrevHash`'s hashes, a Praos error's counters, KES periods,
  VRF output and proof are all compared. Before, a vibe failure spine that was
  a prefix of Haskell's (one constructor long, at worst) passed, and no
  argument was compared outside `test_bbody_cases.py`.
* **Today.** ~~The legacy ChainDB agrees on the valid chain and on duplicates
  and adopts every flipped-KES block (EVID-MISS-1, owned by m7.6.9).~~ The
  legacy ChainDB is deleted (M7.6.9d); `ChainSelSink`, the node's own
  ChainDB, rejects every flipped-KES block as Haskell does (EVID-MISS-1
  closed). The
  ledger sink (`ExtLedgerApplyBlock` through the Shelley ledger glue, m7.4.25)
  agrees on every case of both chains, 659 and 379, down to the era error and
  each failure in Haskell's order, and on every accepted block's digests.
* **The second chain sink (m7.6.9b).** `ChainSelSink` runs the code the C2
  cutover switches the node onto: the ported ChainSel (`addBlockAsync`, one
  `chainSelSync` round per block) over the V2 LedgerDB on `ExtLedgerState`
  and a VolatileDB with the `HardForkBlock` codec
  (`storage/volatile_db/hard_fork_codec.py`). Since m7.6.9c the ChainDB is
  opened by `node/chain_db_open.py` (`openChainDB`) over
  `protocol_info_cardano` of the chain's `env/`: an ImmutableDB holding
  block 0 and the LedgerDB on the chain's `snapshot/` directory, read-only,
  with only db-analyser's slot-0 snapshot visible (`snapshot/0_db-analyser`,
  the state after block 0, which is the ImmutableDB tip). It agrees on the tip after every block of the valid
  chain, the chain with duplicates and the chain with flipped-KES headers, and
  rejects each flip with Haskell's full constructor path and the `BlockItself`
  punishment. Its LedgerDB's `HeaderState` (tip and `PraosState`) equals
  db-analyser's byte for byte at slots 671, 1293 and 1812, and since M7.6.9d
  so does its whole `ExtLedgerState`: the sink applies the real Conway
  ledger (the placeholder `EnvelopeOnlyEraLedger` and its premise test are
  gone; `test_chain_sel_sink_ledger_state_matches_db_analyser`). `digests`
  still raises (the ledger digests are `LibraryExtLedgerSink`'s), and the body
  mutations stay out of its scenarios. Since M7.6.9d it is the only chain
  sink: the legacy ChainDB's sink was deleted with the legacy ChainDB.

`test_block_oracle_live.py` (marker `oracle`) recomputes every verdict and
the control with the local image and skips without one that has
`apply_block`.

`test_e7_ops_oracle_live.py` (marker `oracle`; m7.0.11c) checks the ops
from the e7 image against Haskell output frozen before e7: `block_txids` of every
tx-chain block against the TxIds and `IsValid` flags of the 11.2.4
producer's blocks recorded in `devnet-conway-tx-chain/chain.json` (the TxIds
are the generator's blake2b-256 of the blocks' body bytes, `txIdTx`'s
definition, not a `cardano-cli` answer), and
`digests_ext` and `apply_block`'s `ext_digest` against e5's per-block
`ext_ledger_state_sha256` in `tx-chain-replay` and the db-analyser
snapshots' `state` files. It also compares vibe's `get_conway_scripts_needed`
with Haskell's `getScriptsNeeded` (the e7 `scripts_needed` op, VNODE-713, for
M7.4.7) on the same questions: a hand-built Conway transaction that reaches
every purpose (withdrawals out of `Ord AccountAddress` order, every kind of
voter, script and key certificates, two policies, guardrails proposals) and
the tx chain's 16 transactions over the UTxO they spend (the slot-95
snapshot's table and the chain's own outputs). The vibe half runs before the
oracle is asked. It runs against the ops from the e7 image (pinned; its 9
tests pass) and skips, naming e7, on an image without them.

`tests/conformance/differential/tx/test_scripts_needed_haskell.py` (marker
`conformance`; M7.4.7) holds the same comparison without Docker: e7's
`scripts_needed` answers for the 908 preview-window transactions (each over its
restricted UTxO) and the 840 M7.4.7 cases (over the corpus PV 10 pre-state UTxO)
are frozen as `haskell.jsonl.gz` beside each set's vectors by
`python -m vibe.tools.conformance.scripts_needed_haskell {cases,preview} --freeze`
(`--check` re-asks the oracle), and vibe's ordered list and hash set must equal
them. The cases are recomputed on every run; the preview transactions through
vibe's frozen rows, and directly when the preview inputs are set.

## Chain-selection differential (m7.0.11 part b)

`tests/conformance/differential/chainsel/` asks vibe and Haskell the
question of chain selection: given these blocks in this order, which chain
is selected after each one? Haskell's answers come from a real 11.2.4
ChainDB held open by the ledger oracle ("ChainDB session endpoints" in
`infra/ledger-oracle/README.md`: `openDB`, `addBlockAsync`, `getTipPoint`,
`getCurrentChain`, `getIsInvalidBlock`, and a restart), frozen from the
pinned e6 image by `python -m vibe.tools.oracle.chaindb_vectors` into
`tests/conformance/vectors/chaindb/`.

```mermaid
flowchart LR
    F["fork_chains.py<br/>db-synthesizer: one prefix,<br/>7 pool sets, 7 ChainDBs"] --> X["chaindb_open from=<br/>chaindb_blocks<br/>(recorded tip, blocks)"]
    X --> B["blocks.bin + chains.json"]
    B --> S["scenarios<br/>linear, reverse, duplicate, pair,<br/>tie, interleaved, invalid_*"]
    S --> H["fresh ChainDB session (e6)<br/>chaindb_add_block per block,<br/>chaindb_tip, chaindb_reopen"]
    H --> O["scenarios.jsonl<br/>+ control"]
    O --> V["vibe chain sink<br/>(ChainDB tip per block,<br/>then closeDB/openDB)"]
```

* **The forks.** `infra/devnet/scripts/fork_chains.py` runs the 11.2.4
  `db-synthesizer` offline in the devnet-init image over the `conway`
  profile (k 5): a 300-slot prefix forged by all three pools, then 300 more
  slots on a copy of that ChainDB for each pool set (all, each pool alone,
  each pair). Each set leads different slots, so the seven ChainDBs fork at
  the prefix's end or later, with 20 to 33 blocks. The oracle opens each one
  (`chaindb_open` with `from`: Haskell's verdict on what db-synthesizer's
  ChainDB recorded) and streams its chain (`chaindb_blocks`); 55 distinct
  blocks are frozen once, with their SHA-256 and header hash.
* **The scenarios** (`vibe.tools.conformance.chainsel_diff.build_scenarios`,
  380 of them): each fork in order, newest first and twice; one fork then
  the rest of another (longer, shorter, or forking more than `k` back); two
  forks cut to the same length after their fork point, in both orders; every
  block of every fork by slot and in reverse; the better fork with one block
  made invalid, keeping its hash (an indefinite-length body) or not (a
  flipped KES signature), then the genuine block; and a fork whose block `i`
  arrives body-mutated before the genuine one. Each runs on a fresh ChainDB.
* **What is recorded.** After every block: the tip, whether the block was
  written, `getIsValid`, its invalid-set entry and the chain-selection trace
  events. After the last: the fragment, its anchor and every invalid block;
  the same after `closeDB` and `openDB` (initial chain selection).
* **What is compared** (`run_vibe`). The tip after the setup and after every
  block, and the final invalid set. Since M7.0.11f also, after every block, the
  chain-selection trace events, in order, and the `written` flag
  (`step_trace_difference`): vibe's `TraceAddBlockEvent` payloads named as the
  oracle's `eventJson` names Haskell's (`vibe_event_names`: the `Ignore...`
  events, `TryAddToCurrentChain`, `TrySwitchToAFork`, `StoreButDontChange`,
  `AddedToCurrentChain`, `SwitchedToAFork`, and `InvalidBlock` with its error's
  first three constructors and `ValidCandidate` from `AddBlockValidation`), and
  `blockWrittenToDisk` against Haskell's `written`. The tip alone cannot tell
  an ignored block from a re-processed one, so this is what pins
  `IgnoreBlockOlderThanImmTip` (`written` false) and
  `IgnoreBlockAlreadyInVolatileDB`. Both sinks, every kind of all three
  scenario sets (`scenarios`, `live-scenarios`, `resign-scenarios`) agree.
  `IgnoreInvalidBlock` appears in no frozen scenario (a known-invalid block is
  still in the VolatileDB when it is re-sent, so Haskell answers
  `IgnoreBlockAlreadyInVolatileDB`); freezing one that reaches it needs an
  oracle run (a re-send after the invalid block's VolatileDB GC).
* **The control** (Haskell against Haskell). Each fork given block by block
  ends at the tip and fragment db-synthesizer's ChainDB recorded. A restart
  selects the incremental tip except in 73 scenarios, all with two
  candidates of the same length (72 ties and one invalid-body case): the
  restart compares the candidates from the ImmutableDB tip at once, while
  incremental selection keeps the incumbent.
* **Haskell behaviour the tests pin.** A longer fork wins only within `k`
  blocks of rollback; an equal-length fork wins only by the Praos tiebreaker
  (2 of 176 ties); a block whose predecessor is missing is stored and nothing
  is selected until the chain connects; a same-hash invalid block
  (`ExtValidationErrorLedger`, BBODY) blocks the genuine block of that hash
  for good, as `chainSelSync` ignores a known-invalid hash
  (`ChainSel.hs:433-447`). (Over N2N such a block never reaches the ChainDB:
  BlockFetch first checks the body against its header's body hash,
  `blockMatchesHeader` in `MiniProtocol/BlockFetch/ClientInterface.hs:161-164`
  and `Shelley/Ledger/Block.hs:218`; the scenario is what the ChainDB itself
  does.) A flipped KES signature
  (`ExtValidationErrorHeader`) has a new hash, so the genuine block wins.
* **Today.** Since M7.6.9d the chain sink is `ChainSelSink`, the ChainDB the
  node opens (`node/chain_db_open.open_chain_db` over the real ledgers). It
  agrees with Haskell's tip and invalid set on every kind, one test per kind
  (the ties one per first fork), with no xfail: the legacy ChainDB's
  disconnected selections (`reverse`, `interleaved_reverse`: CDB-08) and
  invalid adoptions (`invalid_body`, `invalid_kes`, `invalid_first`: CDB-01)
  went with it, and their strict xfails left
  `tests/conformance/divergences/conformance.toml`.
* **The restart (M7.6.6d).** After each scenario the same test restarts the
  chain sink (`ChainSelSink.reopen`: `closeDB`, then `openDB` on the same
  in-memory file systems, after the one `copyToImmutableDB` that Haskell's
  background copy runner does in the oracle session) and compares it with
  Haskell's `chaindb_reopen` answer (`chainsel_diff.reopen_vibe`): the tip,
  the current chain's anchor and headers, and the invalid set (empty again
  unless initial chain selection meets the invalid block). All 380 agree,
  including the 73 where Haskell's restart leaves the incremental tip for
  the other candidate of the same length, because `initialChainSelection`
  ranks candidates by the unrestricted `Ord` (`ChainSel.hs:115-290`,
  `Praos/Common.hs:181-185`). The copy does not change any answer in this
  set: a block more than `k` behind the tip is already refused by
  `olderThanImmTip` (`ChainSel.hs:428-433`), so it never reaches the
  VolatileDB. `test_reopen_vibe_catches_a_kept_incumbent` is the control: a
  restart that keeps the incumbent fails all 73.
* **After the cutover.** A second sink, `ChainSelLibrarySink`
  (`vibe.tools.conformance.chainsel_library`, a test adapter), drives module
  6.6a's ChainSel port (`chain_sel.py`, what m7.6.9 wires in) over vibe's
  real ImmutableDB and VolatileDB on disk, a V2 LedgerDB on the Cardano
  `ExtLedgerState` from `protocolInfoCardano`'s genesis, and the Cardano
  Praos chain order (`selectView` of the Conway header, `RestrictedVRFTiebreaker 5`).
  Behind the forker run the real HFC tick and `applyHelper`, so headers get
  the envelope and Praos KES, opcert and VRF checks, and the era ledger is
  the real Conway one the node applies: the HFC's registered `CONWAY_LEDGER`
  of M7.4.25, TICK, then BBODY of M7.4.22 with its body-size and body-hash
  checks, then LEDGERS over each transaction, the block's
  `neededTxInsForBlock` read from the UTxO table as the forker does
  (M7.0.11d installed it in the library sink; since M7.6.9d the node's
  ChainDB runs it too, over the `HardForkBlock` disk decode). Before that it
  was an envelope-only placeholder with `blockMatchesHeader` in front, which
  could not apply a block with transactions.
  `test_vibe_chainsel_library_sink[kind]` passes for every kind and scenario:
  the same tip as Haskell after every block and the same invalid set (hashes
  and error constructors). The control `..._needs_its_validators` shows the
  invalid kinds differ once every block is accepted (`tick_then_reapply`), so
  the agreement there is the validators' (CDB-08 and CDB-01 closed in
  M7.6.9d). The library sink is not restarted: it has no `reopen`, and the
  node's ChainDB above runs the same `initial_chain_selection` on its
  restarts.

`test_chainsel_oracle_live.py` (marker `oracle`) replays every scenario on
the local image and skips without one that has the ChainDB session ops.

### Forks two live nodes made (M7.0.11c)

The forks above come from `db-synthesizer`, offline. M7.0.11c adds forks two
live 11.2.4 nodes made on the devnet, so the control runs on a real devnet
chain and the forks are ones Haskell's own nodes resolved.

```mermaid
sequenceDiagram
    participant L as tx load (cardano-cli)
    participant N1 as haskell-node-1 (pool 1)
    participant N2 as haskell-node-2 (pool 2)
    participant C as chain-sync reader
    L->>N1: payments (utxo1)
    L->>N2: payments (utxo2)
    Note over N1,N2: 3 rounds
    N2--xN1: partition, 15 s: each forges its own fork
    C->>N1: chain from Origin (rN-n1)
    C->>N2: chain from Origin (rN-n2)
    N2->>N1: reconnect: both select one tip (healed)
    Note over N1,N2: stop both; copy both ChainDBs; db-analyser on node 1's ImmutableDB
```

* **The capture.** `infra/devnet/scripts/chaindb_capture.sh`, through
  `devnet-run`'s long slot, on the `conway` profile (k 5): both Haskell nodes
  under a transaction load, three 15 s partitions, each node's selected chain
  read over node-to-client chain-sync at each split and until both select one
  tip, then both nodes stop and their ChainDBs are copied out.
  `python -m vibe.tools.oracle.chaindb_vectors --capture DIR` adopts it into
  `tests/conformance/vectors/chaindb/devnet-live-forks/` (chains `r1-n1` to
  `r3-n2` as the nodes served them, and `final`, the chain Haskell's
  `chaindb_open` selects over node 1's stopped ChainDB) and node 1's
  ImmutableDB with three db-analyser snapshots into
  `tests/conformance/vectors/block/devnet-live-chain/`.
* **The run of 2026-12-28.** All three rounds forked: node 1 forged 1, 1
  and 3 blocks of its own, node 2 5, 3 and 2; each round healed to the
  longer fork (`forks.json`: split tips, heal tips). The final chain has 50
  blocks, 20 of them with a transaction. (The heal times and the count of
  payments the mempools accepted are in the run's console log only, not in
  a frozen record.)
* **The scenarios** are `build_scenarios` over the seven chains with
  `body_swaps`: 252 of them (3,931 steps), the kinds above (the
  indefinite-length body now also re-encodes a non-empty transaction list)
  plus `body_swap`: a block carrying the body of another block of its fork,
  both with transactions, then the genuine block. Frozen with the pinned e6
  image in `live-scenarios.jsonl` and `live-scenarios.meta.json`.
* **The controls** (Haskell against Haskell), all of which hold: each chain
  given block by block ends at the tip and fragment the live node selected;
  node 2's stopped ChainDB selects node 1's chain; all 50 blocks chain-sync
  served have the bytes the ChainDB exports; and in each round, where the two
  forks differ in length (all three), the oracle's ChainDB given both, in
  either order, selects the longer one, and both live nodes healed to it.
  The test recomputes the live controls offline from the frozen files (not
  only the meta's booleans), and checks that they fail on mutants: a heal to
  the shorter fork, swapped split lengths, node 2's ChainDB on another tip,
  and a served block with other bytes.
* **Today.** Since M7.6.9d `ChainSelSink` (the node's ChainDB) and
  `ChainSelLibrarySink` both run these chains over the real Conway ledger and
  agree with Haskell on every kind, `body_swap` included; the legacy
  ChainDB's failures and the library sink's envelope-only stand-in are gone,
  and so are their entries in `tests/conformance/divergences/conformance.toml`.
  The library's ledger half is checked too
  (`test_vibe_chainsel_library_ledger_is_haskells`, M7.0.11d): node 1's final
  chain given block by block from genesis, the LedgerDB tip after each of the
  44 blocks node 1's ImmutableDB holds (20 with a transaction) has the
  `ExtLedgerState` and UTxO digests the e5 oracle froze for that block
  (`live-chain-verdicts.jsonl`, `valid/N`).
* **The block differential** gets the same run's ImmutableDB as a third
  chain, `devnet-live-chain` (45 blocks, 267 cases with `body_swap`: each of
  the 20 transaction-bearing blocks with the next such block's body, the
  last one with the previous one's).
  Haskell rejects every body swap with `LedgersFailure` (the donor's
  payment spends outputs the parent state does not hold) and then
  `InvalidBodyHashBBODY` (the bodies have the same size, so no
  `WrongBlockBodySizeBBODY`); vibe's ledger sink gives the same failures in
  the same order on all 20, and agrees on all 267 cases. The control:
  `apply_block` from the first snapshot reaches db-analyser's tip and digests
  at slots 839 and 1564.
* **db-analyser `validate-all-blocks` on the same ImmutableDB.** The preprod
  Byron corpus (`test_byron_chunks.py`) on Conway blocks with transactions:
  `packages/vibe-cardano/tests/storage/immutable_db/conway_live_corpus.py`
  makes 2,105 damaged copies (every byte of the first block with a
  transaction, sampled bytes of the other 44 blocks, every block cut in its
  middle, bumped, cut and deleted primary and secondary indexes, a deleted
  chunk), and `capture_conway_live_db_analyser.py` runs the pinned toolbox's
  `db-analyser --db-validation validate-all-blocks --verbose` on each (2
  containers, about 8 minutes) into
  `tests/conformance/vectors/block/devnet-live-validate-all/`, with a record
  naming the image and every input's SHA-256. vibe's `ValidateAllChunks`
  open gives db-analyser's trace, tip and files on 2,061 cases; it differs on
  the 45 bumps that turn the era tag 7 into 8 (Haskell's Dijkstra decoder
  refuses the block and truncates the chunk, vibe's storage adapter keeps
  it: `gaps/storage.md`, "ImmutableDB block codec is a temporary adapter").
  Reported verdict-level, so `test_conway_live_chunks.py` holds the per-case
  replay until that divergence has its registry entry; it checks the
  untouched chain's rows, tip and files and the corpus today.

## Re-signed header mutations (M7.0.11c)

The block and chain-selection differentials above mutate headers byte by
byte, and a changed byte breaks the KES signature: Haskell then says
`InvalidKesSignatureOCERT` whatever the field (EVID-MISS-1).
`tests/conformance/differential/block/test_resigned_headers.py` asks the
question about the field itself. `vibe.tools.conformance.resign` re-signs a
mutated header with the pool's own keys, through vibe's port of the forge
(`forgePraosFields`, the KES `HotKey`, `evalCertified` of `mkInputVRF`, an
opcert re-issued by the cold key), so the mutant carries a valid signature
and only the mutated field is wrong (or not). The API and the mutation table
are in `infra/ledger-oracle/README.md`, "Re-signed header mutations".

```mermaid
flowchart LR
    C["block_chain.py --keep-keys<br/>db-synthesizer chain + pool keys"] --> R["resign: forge_header<br/>(HotKey, VRF, opcert)"]
    R --> K{"re-signed unchanged<br/>= original bytes?"}
    K -->|"every block (strict control)"| M["15 mutations x 103 blocks"]
    M --> A["apply_block (e7)<br/>resign-verdicts.jsonl"]
    M --> S["ChainDB sessions (e7)<br/>resign-scenarios.jsonl"]
    A --> L["vibe ledger sink"]
    S --> CS["vibe ChainSel library sink"]
```

* **The chain and its keys.** `infra/devnet/scripts/block_chain.py
  --keep-keys`, run in the pinned arm64 devnet-init image, forged a
  104-block Conway chain over 2,000 slots (four epochs) and kept the three
  pools' keys and opcerts as cardano-cli wrote them: throwaway test keys,
  `tests/conformance/vectors/block/devnet-resign-chain/keys/`. Each epoch's
  nonce is the `praosStateEpochNonce` of db-analyser's snapshot in it.
* **Why signing keys are committed (Elder's ruling, 2026-12-28).** The
  repository commits no keys, credentials or node signing keys. These nine
  `.skey` files are the one exception besides the crypto tests' throwaway KES
  fixture: they belong to a private test chain no network runs and control
  nothing (the folder's `README.md` says so), and the re-signing path needs
  them as inputs. `create-env` makes random keys, so without them the strict
  control and the mutants Haskell's verdicts are recorded against could not be
  rebuilt from a clone. `tests/conformance/test_signing_keys.py` scans every
  tracked file (by name, `*.skey`, and by content, a cardano-cli text envelope
  whose `type` names a signing key) and fails on any signing key outside its
  allowlist of those ten files, so a real key committed anywhere else fails
  the suite.
* **The strict control.** Every block, re-signed with no mutation, is its
  own bytes (104 of 104), and so are the 5,000 frozen `gen-header` samples
  whose header the context's key signed in its period (M7.0.10c's
  `samples.jsonl.gz`: other keys, KES parameters, nonces and protocol version
  0). Every mutant's KES signature verifies at its period, but
  `rs_ocert_period`'s, whose opcert starts after the slot (Haskell refuses it
  with `KESBeforeStartOCERT` before the signature).
* **Block verdicts.** Fifteen mutations (slot, block number, previous hash,
  body hash and size, protocol version, opcert counter and period, the
  opcert's cold signature, the issuing pool, the VRF key) of each of blocks 1
  to 103, plus the chain's own blocks: 1,648 `apply_block` verdicts with
  state digests for the accepted ones, and the Haskell-vs-Haskell control at
  the snapshots. Haskell's classes are pinned in the test; none is a KES
  failure. What they show: Haskell 11.2.4 accepts a Conway header with
  protocol version 12.6 or 11.7, an opcert counter one higher (and updates the
  counter), and a slot or another pool when that pool leads it; a pool with
  no counter fails with `NoCounterForKeyHashOCERT` before any VRF check.
* **Chain selection.** For the 13 header-level mutations (the two BBODY ones
  were left out when the vibe ChainSel library sink ran a stand-in era
  ledger; it runs the real Conway one since M7.0.11d) of block 1
  and every 20th block, a fresh ChainDB holds the blocks before it and is
  given the mutant and the genuine block in both orders, then the next block:
  156 scenarios. An accepted mutant ties with the genuine block; the incumbent
  stays unless the mutant has the same issuer and a higher opcert counter
  (Praos's tiebreak). A rejected mutant is never selected, and the next block
  always wins.
* **Today.** vibe's ledger sink (`ExtLedgerApplyBlock` through the Shelley
  ledger glue) agrees on all 1,648 verdicts, error paths and digests. Module
  6.6a's ChainSel library (the C2 cutover's) agrees on every tip and invalid
  set of the 156 scenarios. Its error-path helper now names vibe's
  `HeaderEnvelopeFailure` class by Haskell's constructor, `HeaderEnvelopeError`,
  as the block harness does: these are the first scenarios whose invalid
  block fails the envelope. The legacy ChainDB (the live path until the
  cutover) adopts blocks Haskell rejects: it differs on 90 of the 156
  scenarios (60 `rs_first`, 30 `rs_second`), registered as strict xfails in
  `tests/conformance/divergences/chaindb.toml` whose `match` pins those counts
  (`test_vibe_legacy_chain_sink`; EVID-MISS-1, CDB-01, owned by the M7.6.9
  cutover).

`python -m vibe.tools.oracle.resign_vectors --check` re-asks the oracle
(Docker; the pinned e5, e6 and e7 images all give the frozen bytes).

## Block-only transaction outcomes (M7.0.11g)

Some transaction outcomes exist only inside a block: the mempool never sees
them, or judges them another way. The conformance audit lists them as gaps
G13 and G18 and the blocks-body "cheap list".
`vibe.tools.conformance.block_only_cases` builds one block per outcome:

* it builds and signs the transactions itself, with the tx corpus's builder
  (`tx_corpus_gen.Draft`, `finish`);
* it puts them in the body of block 68 of the re-signing chain;
* it re-signs the header over the new body (`resign`: same pool, slot, VRF
  proof and opcert; a new body size and body hash).

Header checks therefore pass, and the ledger decides.

```mermaid
flowchart LR
    S["re-signing chain snapshot 1285<br/>+ gov set-up + planted outputs"] --> P10["state at PV 10"]
    S --> P11["state at PV 11"]
    T["case transactions<br/>(built, signed)"] --> B["block 68 body<br/>header re-signed"]
    B --> O["apply_block (e7)<br/>verdicts.jsonl"]
    P10 --> O
    P11 --> O
    B --> V["vibe ledger sink"]
    P10 --> V
    P11 --> V
    O --> C{"same verdict,<br/>failures, digests?"}
    V --> C
```

Every case is judged at protocol version 10 and 11. The cases:

| Cases | Outcome | Haskell (cardano-ledger 8af7a3a9) |
|---|---|---|
| `refs_block_*` | `BodyRefScriptsSizeTooBig`: at 1 MiB and one byte over; an output created earlier in the block; a collateral return created earlier in the block; a spent output referenced again (the block-start UTxO up to PV 10, a running union from PV 11) | Conway `Rules/Bbody.hs:343-384` |
| `tx_refs_*` | `ConwayTxRefScriptsSizeTooBig` on the block path: at 200 KiB, one byte over, and over only once an earlier transaction's output is counted | Conway `Rules/Ledger.hs:467-481` |
| `x2_*` | an IsValid=False transaction whose withdrawal, treasury value, certificate, vote, proposal or reference-script size would fail, one at a time and all together, plus the same body flagged valid | Conway `Rules/Ledger.hs:375-437` |
| `mempool_only_*` | an unelected committee member's vote (a MEMPOOL check before PV 11, a GOV check from PV 11), and a transaction whose inputs are all spent | Conway `Rules/Mempool.hs:113-140` |
| `input_set_empty` | no spend inputs; the outputs and fee are paid by a reward withdrawal | Shelley `Rules/Utxo.hs:440` |
| `same_block_*` | after an IsValid=False transaction, a later transaction in the same block spends its collateral return, its regular output, its collateral input or its regular input | Babbage `Rules/Utxo.hs:477-502`, `Collateral.hs:43-60` |
| `flag_*` | mis-flagged transactions in both directions, a flagged-invalid transaction without scripts, and a correctly flagged failing script | Babbage `Rules/Utxos.hs:139-155, 201-222` |
| `control_*` | block 68 unchanged, and one plain payment | |

The derived states are not committed: `derive_snapshot` rebuilds them, and
`manifest.json` records their SHA-256. The inputs are committed:

* `tests/conformance/vectors/block/block-only-cases/blocks/*.cbor`;
* `manifest.json`, which holds no expected answer. Both paths are listed in
  `provenance.INPUTS`.

`python -m vibe.tools.conformance.block_only_cases --freeze` asks the pinned
e7 image and writes `verdicts.jsonl` and `meta.json`. It ran once on the
devnet host (2026-12-30, image ID `sha256:b6c7702c35b4...`, which `meta.json`
records); `--check` asked again and got the same 58 verdicts.
`test_block_only_cases.py` compares vibe with them. vibe answers through the
LedgerDB's `ExtLedgerApplyBlock` (`tickThenApply`), the path ChainSel's
`validateFork` takes (`LibraryExtLedgerSink`). The comparison is the strict
`compare_verdicts` of conformance batch A, plus the stage and the tip:

* for a rejection: the stage (`tickThenApply`), the whole error path down to its
  leaf, every failure in Haskell's order down to its leaf, and every argument of
  every failure (`haskell_atoms` and `vibe_atoms`: sizes, coins, hashes, inputs,
  networks, credential kinds, `IsPhase2Valid` flags and voter kinds);
* for an acceptance: the new tip (slot, hash, block number) and every post-state
  digest.

The oracle's `apply_block` gives the error as `Show` text only, because
`ExtValidationError` has no `EncCBOR`, so there are no error bytes to compare.

vibe gives Haskell's answer on 56 of the 58 in full. The other two are
`flag_valid_script_fails` at PV 10 and PV 11, and both differ only in
`PlutusFailure`'s message. vibe holds that text (`show (pretty pwcArgs)`) for
M7.8.10, so these two are registered divergences PLU-1 in
`divergences/conformance.toml`. `test_vibe_gives_haskells_plutus_failure_but_its_message`
compares everything else on them: the verdict, the stage, the path, the spines,
the `Phase2Valid` flag and the base64 `PlutusWithContext`, byte for byte, and the
first seven lines of the message, the part vibe writes
(`script_failure_header_lines`).

Wiring the strict comparison exposed two gaps in the comparator; both are fixed in
`blockdiff`:

* The oracle's `err_path` stops before a bare nullary argument, for example at
  `UtxoFailure` before `InputSetEmptyUTxO`. The comparator now reads the leaf from
  the first failure's text.
* A `Text` literal with a character past U+00FF, such as the `\8734` (∞) in a
  validity range, decodes to UTF-8.

The adversarial review found three more places where the comparison was looser
than it claimed, and fixed them (vibe already agreed on all three):

* `ValidationTagMismatch`'s `IsPhase2Valid` (`Phase2Invalid` or `Phase2Valid`,
  Alonzo `Tx.hs:159-161`) is now an argument. Before this fix, a vibe failure
  with the flag flipped compared equal.
* A `Voter`'s constructor (`CommitteeVoter`, `DRepVoter` or `StakePoolVoter`,
  Conway `Governance/Procedures.hs:351-354`) is now an argument. Before this
  fix, a committee voter over the same credential passed for a DRep voter.
* When the leaf is read from the first failure's text, Haskell's `err_path`
  must lead to that failure. Before this fix, the path's wrappers after
  `BlockTransitionErrorInternal` were replaced without being checked.

Haskell's answers settle two PV splits:
`refs_block_created_in_block` and `refs_block_collateral_return` pass at PV 10
(the block-start UTxO) and fail with `BodyRefScriptsSizeTooBig` at PV 11 (the
running union), and `mempool_only_unelected_cc_vote` is accepted in a block at
PV 10 and refused at PV 11.

The first run found a crash. vibe raised `NotImplementedError` for
`flag_valid_script_fails`: Haskell rejects that block with
`ValidationTagMismatch`, but the block path formats the whole failure, and
`PlutusFailure`'s `repr` forced the held script-failure text (M7.8.10). The
`repr` no longer forces it.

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

### Long sweeps under xdist

CI runs the suite with `-n auto`, and xdist's default `load` scheduling hands
each test (each parametrized case) to one worker. Two rules keep a long sweep
from becoming the job's tail:

* **Shard it.** Parametrize the sweep over shards, where shard *s* of *n* takes
  every *n*-th landing point. Together the shards cover every point, and they
  run on different workers. The ledger store's injection sweeps do this
  (`_SHARDS` in `packages/vibe-cardano/tests/ledger/test_state_store_masked_locks.py`),
  and every shard still returns the sweep's full totals, so the count
  assertions do not change.
* **Give a sweep that collects garbage its own process.** `gc.collect()` costs
  as much as the heap, and an xdist worker's heap holds every test it ran
  before. A sweep that collects after every run took about 45 minutes on one
  CI worker, against 7 minutes for its whole file run alone. Mark such a test
  `@pytest.mark.fresh_heap` (`packages/vibe-cardano/tests/ledger/conftest.py`):
  it then runs as `python -m pytest <node id>` in a child process, with the
  same parameters and timeout marker, and the child's failure or skip is the
  test's.
