# Test Strategy

The challenge is lost on one disagreement with the Haskell node, whether over a
transaction, a block or a tip. So vibe-node is **verified only against the
Haskell node**. Our own reading of the spec is not a test oracle, and neither
are hand-written expected values or round trips through our own codec. The spec
explains why the Haskell node behaves as it does. The Haskell node decides what
is correct.

Tests are grouped by **oracle tier**: how directly the expected answer comes
from the Haskell node, and how much of the system the comparison covers.

## Oracle Tiers

```mermaid
graph TB
    G["1 Golden<br/><i>Haskell-produced vectors, byte-exact</i>"]
    CD["2 CDDL<br/><i>ledger CDDL schemas</i>"]
    OD["3 Oracle-decode<br/><i>real chain bytes, Haskell decode</i>"]
    OA["4 Oracle-apply<br/><i>ledger state + verdicts vs Haskell</i>"]
    DV["5 Devnet differential<br/><i>us + 2 Haskell nodes</i>"]
    SC["6 Soak and chaos<br/><i>10 days, power loss, partitions</i>"]
    G --> CD --> OD --> OA --> DV --> SC
    style G fill:#f4a010,color:#000,stroke:none
    style CD fill:#f08820,color:#fff,stroke:none
    style OD fill:#e87030,color:#fff,stroke:none
    style OA fill:#e05a40,color:#fff,stroke:none
    style DV fill:#d94080,color:#fff,stroke:none
    style SC fill:#a02060,color:#fff,stroke:none
```

| Tier | Oracle | What it proves | Marker | Where | Cadence |
|------|--------|----------------|--------|-------|---------|
| **1 Golden** | Vectors from the Haskell repos' own golden tests | Byte-exact encodings and hashes | `golden` | `tests/conformance/<area>/` | every PR, offline |
| **2 CDDL** | The ledger's per-era CDDL schemas | Every encoding we accept or emit fits the schema | `golden` | `tests/conformance/<area>/` | every PR, offline |
| **3 Oracle-decode** | Real chain bytes plus the Haskell node's decoding of them | We decode, hash and re-serialise real blocks and transactions as Haskell does | `oracle` | `tests/conformance/<area>/` | every PR (frozen vectors, `golden`), nightly on the devnet host (fresh, `oracle`) |
| **4 Oracle-apply** | Ledger state, validity verdicts and errors recorded from the Haskell node | Applying blocks and transactions gives the same state and the same accept/reject | `oracle` | `tests/conformance/<area>/` | every PR (frozen vectors, `golden`), nightly on the devnet host (fresh, `oracle`) |
| **5 Devnet differential** | Two Haskell nodes on a private devnet with ours | Same tip, same block and transaction acceptance, interoperable miniprotocols | `devnet` | `tests/integration/devnet/` | pre-release, nightly |
| **6 Soak and chaos** | The Haskell nodes over days, under faults | Tip agreement within 2160 slots for 10 days, memory at or below Haskell (the container's cgroup `memory.current`, page cache included), recovery from power loss | `chaos` | devnet harness | release gate |

Offline tiers come first. Goldens (m7.0.4), CDDL checks (m7.0.5) and frozen
Haskell vectors (m7.0.10) are ordinary tests marked `golden` in the one CI job.
The plutus 1.71.0.0 conformance corpus is tier 1 for Plutus: every `.uplc` and
`.flat` case, its result and its budget at semantics variant G with cost model
E, with no skips and no expected failures, as in plutus-conformance's own
Haskell runner (see the [Test Matrix](test-matrix.md#plutus-conformance-corpus)).
The tx differential (m7.0.9) is tier 4 for transactions: seeded mutations of
real cardano-cli transactions judged by the oracle and by four vibe sinks
(decoder, ledger `MEMPOOL` rule, mempool, N2C), compared on the stage, the
TxId and the `ApplyTxErr` (see the
[Testing Guide](../reference/testing.md#tx-differential-m709)).
Tiers that need a running Haskell node (fresh oracle runs, devnets, soaks)
run only on the devnet host, where `--require-oracles` makes a missing oracle
fail instead of skip.

### Unit and property tests

Unit and Hypothesis property tests still exist. They live with their package in
`packages/<pkg>/tests/<subsystem>/`, as the Haskell node keeps its tests in
per-package suites, and they guard internal invariants: state-machine
transitions, round trips, conservation laws. They are **not verification**.
They catch regressions fast, but passing them shows nothing about agreement
with the Haskell node. A behaviour counts as verified only when a tier 1-6 test
covers it.

### Known divergences are strict xfails

When an oracle test exposes a disagreement that is not fixed yet, we record it
in the [divergence registry](../reference/testing.md#divergence-registry) and
do not skip it. It runs as a strict xfail with its finding ID and owning
branch, which is the pytest version of tasty's `expectFailBecause` in the
Haskell suites. When the fix lands, the test passes, the strict xfail fails the
build, and the fixing PR deletes the entry.

### No silent skips

With `--require-oracles`, an oracle-tier test that skips is a failure. A
missing Haskell vector, a missing devnet or an import that fails all show up
as red CI. See the [Testing Guide](../reference/testing.md#no-silent-skips-require-oracles).

## Known Consensus-Critical Issues

| Issue | Subsystem | Description |
|-------|-----------|-------------|
| [uplc#35](https://github.com/SteelSwap/uplc/issues/35) | Plutus | PlutusMap allows duplicate keys. The Haskell lookup behaviour on duplicates is the de facto standard, so a tier 1 or 4 test must pin it |

Spec-vs-Haskell gaps are recorded in the
[gap analysis](../specs/gap-analysis.md). Each one that affects observable
behaviour needs an oracle-tier test.

## Antithesis Integration

[Antithesis](https://antithesis.com/) explores program state spaces far beyond
conventional tests. The
[Leios project](https://github.com/input-output-hk/ouroboros-leios/tree/main/antithesis)
shows how Cardano protocol implementations are tested there. Tier 5 and 6
devnet tests are the natural fit: the Haskell nodes on the same devnet remain
the oracle, and Antithesis supplies the faults and schedules.

Property tests stay Antithesis-friendly:

1. **Deterministic given a seed.** No wall-clock or unseeded randomness in
   assertions.
2. **Stateful properties** use Hypothesis `RuleBasedStateMachine`, which maps
   onto Antithesis state exploration.
3. **Invariants as assertions.** Examples: total ADA conserved, chain selection
   agrees with the Haskell nodes, miniprotocol state machines never reach
   invalid states, the tip converges within k slots after a partition heals.

## Where Each Tier Runs

```mermaid
flowchart LR
    subgraph ci["CI: tests.yml, one job, every PR (~5 min)"]
        U["unit + property<br/>goldens, CDDL, frozen vectors"]
    end
    subgraph host["Devnet host, under the devnet lock"]
        FR["Fresh oracle-decode / apply"]
        DN["Devnet differential"]
        SK["Soak + chaos"]
    end
    ci --> host
```

| Where | Trigger | Failure action |
|-------|---------|----------------|
| CI (`tests.yml`) | every push / PR | block merge |
| Fresh oracle + devnet differential | nightly on the devnet host | alert, open a finding |
| Soak + chaos | checkpoints and release | block the checkpoint |
