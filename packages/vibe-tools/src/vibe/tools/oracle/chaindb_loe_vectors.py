"""Haskell chain selection under the Limit on Eagerness, and its controls (M7.0.16c, VNODE-807 T3).

The scenarios are the consumer's: :func:`~vibe.tools.conformance.chainsel_diff.build_loe_scenarios`
over the 380 base scenarios of the frozen ``devnet-conway-forks`` fixture
(:mod:`vibe.tools.oracle.chaindb_vectors`), each under four LoE values
(``genesis``, ``behind``, ``prefix``, ``common``): ``set_loe``, every block,
``restart``, ``set_loe`` disabled, ``trigger_reprocess``. Each runs on a fresh
LoE session of the ledger oracle's ChainDB (``chaindb_open`` with ``loe``:
``openDBInternal`` without background threads, a forked
``intAddBlockRunner`` and a ``cdbsLoE`` TVar; infra/ledger-oracle/README.md,
"ChainDB session endpoints"), one oracle op per scenario op. After every op
the answer gives the tip, the invalid blocks given so far (hash and the
error's first three constructors) and the ``ChainSelectionLoEDebug`` events
the op traced, in order; the hashes become fixture block indices through
:class:`~vibe.tools.conformance.chainsel_diff.LoECodec`. Frozen under
``tests/conformance/vectors/chaindb/``:

* ``loe-scenarios.jsonl``: one line per scenario
  (:class:`~vibe.tools.conformance.chainsel_diff.LoEScenarioOutcome`), read by
  ``tests/conformance/differential/chainsel/test_chainsel_loe_differential.py``;
* ``loe-scenarios.meta.json``: the image ID, the fixture's hashes, ``k``, the
  counts per LoE value and per base kind, the hash of the scenarios file and
  the controls.

**The controls** (Haskell against Haskell, recorded as counts):

* ``common_linear_adds``: under ``common`` a linear fork's LoE is the whole
  fork, so nothing is held back, and the tip after each block must be the
  tip the frozen base scenario (``scenarios.jsonl``, Haskell without an LoE)
  recorded after the same block;
* ``genesis_before_restart``: under ``genesis`` (``Empty AnchorGenesis``,
  sanitised to the empty fragment at the immutable tip, ChainSel.hs:795-806)
  no tip before the restart passes block ``k - 1``: ``trimToLoE`` keeps at
  most ``k`` blocks past the LoE tip (ChainSel.hs:845-848), and nothing is
  copied to the ImmutableDB before the restart;
* ``final_vs_base`` (no expectation, as ``chaindb_vectors``' ``restart_tip``):
  whether the tip after the last ``trigger_reprocess`` is the base
  scenario's final tip.

A scenario whose session fails (an error object, such as a chain-selection
runner that died) is reported, the oracle process is restarted and the run
goes on; nothing is frozen while any scenario failed, nor while a control
with an expectation (``common_linear_adds``, ``genesis_before_restart``) fails.

Usage (needs the e8 oracle image, pinned for amd64 only; see
infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.chaindb_loe_vectors --freeze   # write the vectors
    python -m vibe.tools.oracle.chaindb_loe_vectors --check    # recompute, compare bytes
    python -m vibe.tools.oracle.chaindb_loe_vectors --only loe/genesis/linear/   # dry run
    python -m vibe.tools.oracle.chaindb_loe_vectors --probe    # exit 0 iff the image has the ops
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vibe.tools.conformance.chainsel_diff import (
    LOE_SPEC_DISABLED,
    Codec,
    ForkBlock,
    HaskellLoEAnswer,
    LoECodec,
    LoEDebug,
    LoEScenario,
    LoEScenarioOutcome,
    LoESpec,
    Scenario,
    ScenarioOutcome,
    build_loe_scenarios,
    build_scenarios,
    load_fixture,
    load_outcomes,
    loe_steps_sha256,
    tip_of,
)
from vibe.tools.oracle.chaindb_vectors import FORKS, REPO, SCENARIOS, VECTORS, fixture_hashes
from vibe.tools.oracle.ledger import (
    LOE_SESSION_BASE_DEPS_IMAGE_ID,
    LOE_SESSION_PIN_ARCHES,
    LedgerOracleError,
    SubprocessLedgerOracle,
    require_freezable,
)

LOE_SCENARIOS = VECTORS / "loe-scenarios.jsonl"
LOE_META = VECTORS / "loe-scenarios.meta.json"
LOE_OPS = ("chaindb_set_loe", "chaindb_trigger_reprocess", "chaindb_restart")
"""The ops an LoE session needs beyond the e6 ones (first in the e8 image)."""

NO_LOE_OPS = (
    "the image has no LoE session ops ({ops}; the e8 image has them). e8 is pinned for "
    "{arches} only: there is no arm64 e8 pin"
).format(ops=", ".join(LOE_OPS), arches=", ".join(LOE_SESSION_PIN_ARCHES))
"""Why an LoE run cannot start on an image without the ops (an arm64 machine's pins end at e7)."""


# ---------------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------------


def spec_of(v: Any) -> LoESpec:
    """An LoE value of a ``loe_debug`` event: ``null`` or ``{anchor, blocks}`` by hash."""
    if v is None:
        return LOE_SPEC_DISABLED
    return LoESpec(True, v["anchor"], tuple(str(h) for h in v["blocks"]))


def debug_of(d: Mapping[str, Any]) -> LoEDebug:
    """One ``loe_debug`` event: ``cur`` (anchor and head hash) and the sanitised LoE."""
    cur = d["cur"]
    return LoEDebug((cur[0], cur[1]), spec_of(d["loe"]))


def answer_of(a: Mapping[str, Any]) -> HaskellLoEAnswer:
    """A :class:`HaskellLoEAnswer` from an LoE session's answer to any op."""
    if "loe_debug" not in a:
        raise LedgerOracleError(f"the answer has no loe_debug (not an LoE session?): {a}")
    return HaskellLoEAnswer(
        tip_of(a),
        tuple((str(i["hash"]), tuple(i["err_path"])[:3]) for i in a["invalid"]),
        tuple(debug_of(d) for d in a["loe_debug"]),
    )


def run_scenario(
    o: Any, sc: LoEScenario, blocks: Mapping[str, ForkBlock], config: str
) -> tuple[tuple[HaskellLoEAnswer, ...], int]:
    """One LoE scenario on a fresh LoE session: Haskell's answer after every op, and ``k``."""
    opened = o.chaindb_open(config, loe=True)
    sid = int(opened["session"])
    try:
        answers = []
        for op in sc.ops:
            if op.op == "add":
                assert op.step is not None
                a = o.chaindb_add_block(sid, op.step.raw(blocks))
                if not a.get("given"):
                    raise LedgerOracleError(f"a block does not decode: {a.get('err_text')}")
            elif op.op == "set_loe":
                assert op.loe is not None
                a = o.chaindb_set_loe(
                    sid,
                    enabled=op.loe.enabled,
                    anchor=None if op.loe.anchor is None else blocks[op.loe.anchor].raw,
                    blocks=[blocks[h].raw for h in op.loe.blocks],
                )
            elif op.op == "trigger_reprocess":
                a = o.chaindb_trigger_reprocess(sid)
            elif op.op == "restart":
                a = o.chaindb_restart(sid)
            else:
                raise ValueError(f"{sc.sid}: unknown operation {op.op!r}")
            answers.append(answer_of(a))
    except BaseException:
        # Report the op's failure, not a failing close after it.
        with contextlib.suppress(LedgerOracleError):
            o.chaindb_close(sid)
        raise
    o.chaindb_close(sid)
    return tuple(answers), int(opened["k"])


@dataclass
class Run:
    """A recorder run: the outcomes, the scenarios whose session failed, and the image."""

    outcomes: list[LoEScenarioOutcome] = field(default_factory=list)
    crashes: dict[str, str] = field(default_factory=dict)
    k: int | None = None
    image_id: str | None = None
    target: str | None = None
    seconds: float = 0.0


def scenarios(fixture: Path = FORKS) -> tuple[list[Scenario], list[LoEScenario]]:
    """The base scenarios and the LoE scenarios over them (the consumer's builders)."""
    blocks, chains = load_fixture(fixture)
    hashes = {n: c["hashes"] for n, c in chains.items()}
    base = build_scenarios(hashes, blocks)
    return base, build_loe_scenarios(base, hashes)


def has_loe_ops(version: Mapping[str, Any]) -> bool:
    """Whether an oracle's ``version`` answer lists every op of :data:`LOE_OPS`."""
    ops = version.get("ops", [])
    return all(op in ops for op in LOE_OPS)


PROBE_LACKS_OPS = 3
"""``--probe``'s exit status for an image without the LoE ops (0: it has them)."""


def probe(oracle_factory: Callable[[], Any] | None = None) -> int:
    """``--probe``: 0 when the oracle image has the LoE ops, :data:`PROBE_LACKS_OPS` if not.

    For scripts that must skip, not fail, on an image without them
    (``oracle_checks_devnet.sh``); an image the client refuses raises.
    """
    o = (oracle_factory or SubprocessLedgerOracle)()
    try:
        if has_loe_ops(o.version()):
            print(f"{o.image_id} has the LoE session ops")
            return 0
        print(f"{o.image_id}: {NO_LOE_OPS}")
        return PROBE_LACKS_OPS
    finally:
        o.close()


def _selects(entry: str, sid: str) -> bool:
    return sid.startswith(entry) if entry.endswith("/") else sid == entry


def compute(
    fixture: Path = FORKS,
    *,
    only: Sequence[str] = (),
    oracle_factory: Callable[[], Any] | None = None,
) -> Run:
    """Every LoE scenario's Haskell answers (only those ``only`` selects, if given).

    An entry of ``only`` selects the scenario of that id, or, ending in
    ``/``, every scenario whose id starts with it.

    ``oracle_factory`` makes an oracle (default: the pinned image, with the
    fixture mounted); it is called again after a scenario fails.
    """
    blocks, _ = load_fixture(fixture)
    _, loe = scenarios(fixture)
    if only:
        loe = [s for s in loe if any(_selects(p, s.sid) for p in only)]
    config = str((fixture / "env/configuration.yaml").resolve())

    def default() -> SubprocessLedgerOracle:
        return SubprocessLedgerOracle(mounts=[str(fixture.resolve())])

    factory = oracle_factory or default
    run = Run()
    start = time.monotonic()
    o = factory()
    try:
        version = o.version()
        if not has_loe_ops(version):
            raise LedgerOracleError(NO_LOE_OPS)
        run.image_id = o.image_id
        run.target = version.get("target")
        for sc in loe:
            try:
                answers, run.k = run_scenario(o, sc, blocks, config)
            except LedgerOracleError as e:
                run.crashes[sc.sid] = str(e)
                o.close()
                o = factory()
                continue
            run.outcomes.append(LoEScenarioOutcome(sc, answers, loe_steps_sha256(sc, blocks)))
    finally:
        o.close()
    run.seconds = time.monotonic() - start
    return run


# ---------------------------------------------------------------------------
# Rendering, controls, meta
# ---------------------------------------------------------------------------


def render(outcomes: Iterable[LoEScenarioOutcome], fixture: Path = FORKS) -> str:
    """The ``loe-scenarios.jsonl`` text: :meth:`LoECodec.outcome` of each, one per line."""
    blocks, _ = load_fixture(fixture)
    base, _ = scenarios(fixture)
    by_sid = {s.sid: s for s in base}
    lc = LoECodec(Codec(list(blocks), blocks))
    return "".join(
        json.dumps(lc.outcome(o, by_sid[o.scenario.base]), sort_keys=True) + "\n" for o in outcomes
    )


def _block_no(answer: HaskellLoEAnswer) -> int:
    return -1 if answer.tip[2] is None else int(answer.tip[2])


def control(
    outcomes: Sequence[LoEScenarioOutcome], base: Mapping[str, ScenarioOutcome], k: int
) -> dict[str, Any]:
    """The Haskell-vs-Haskell controls (see the module docstring); ``base`` by scenario id."""
    linear: Counter[str] = Counter()
    linear_differs = []
    genesis: Counter[str] = Counter()
    genesis_exceeds = []
    final: Counter[str] = Counter()
    for o in outcomes:
        sc = o.scenario
        b = base[sc.base]
        adds = [a for op, a in zip(sc.ops, o.answers, strict=True) if op.op == "add"]
        if sc.loe_kind == "common" and sc.kind == "linear":
            same = [a.tip for a in adds] == [h.tip for h in b.steps]
            linear["equal" if same else "differs"] += 1
            if not same:
                linear_differs.append(sc.sid)
        if sc.loe_kind == "genesis":
            cut = next(i for i, op in enumerate(sc.ops) if op.op == "restart")
            ok = all(_block_no(a) <= k - 1 for a in o.answers[:cut])
            genesis["within_k" if ok else "exceeds"] += 1
            if not ok:
                genesis_exceeds.append(sc.sid)
        final["same_tip" if o.answers[-1].tip == b.final.tip else "other_tip"] += 1
    return {
        "common_linear_adds": dict(sorted(linear.items())),
        "common_linear_adds_differ": sorted(linear_differs),
        "genesis_before_restart": dict(sorted(genesis.items())),
        "genesis_before_restart_exceeds": sorted(genesis_exceeds),
        "final_vs_base": dict(sorted(final.items())),
    }


def base_outcomes(fixture: Path = FORKS, path: Path = SCENARIOS) -> dict[str, ScenarioOutcome]:
    """The frozen base outcomes (``scenarios.jsonl``), by scenario id."""
    blocks, _ = load_fixture(fixture)
    return {o.scenario.sid: o for o in load_outcomes(path, Codec(list(blocks), blocks))}


def counts(outcomes: Sequence[LoEScenarioOutcome]) -> dict[str, dict[str, int]]:
    """Scenarios per LoE value and per base kind."""
    return {
        "loe_kind": dict(sorted(Counter(o.scenario.loe_kind for o in outcomes).items())),
        "kind": dict(sorted(Counter(o.scenario.kind for o in outcomes).items())),
    }


def meta(run: Run, text: str, ctl: Mapping[str, Any], fixture: Path = FORKS) -> dict[str, Any]:
    """The ``loe-scenarios.meta.json`` record of a complete run (``require_freezable``)."""
    iid = require_freezable(run.image_id)
    hashes = fixture_hashes(fixture)
    return {
        # The pinned image's ID, never a tag (a tag can name any build), and the
        # deps image e8 is built on (build_e8.sh; its reproducibility is shown on
        # top of that base, VNODE-813).
        "oracle": {
            "image_id": iid,
            "target": run.target,
            "base_deps_image_id": LOE_SESSION_BASE_DEPS_IMAGE_ID,
        },
        "fixture": fixture.name,
        "fixture_sha256": hashes,
        "k": run.k,
        "scenarios": len(run.outcomes),
        "ops": sum(len(o.answers) for o in run.outcomes),
        "loe_debug_events": sum(len(a.loe_debug) for o in run.outcomes for a in o.answers),
        "counts": counts(run.outcomes),
        "scenarios_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "control": dict(ctl),
        # The files this record vouches for, by path (the evidence gate, m7.0.15b).
        "covers": sorted(f"{fixture.name}/{n}" for n in hashes),
    }


def control_failures(ctl: Mapping[str, Any]) -> list[str]:
    """The controls that do not hold (``final_vs_base`` has no expectation)."""
    bad = []
    if ctl["common_linear_adds_differ"]:
        bad.append("common_linear_adds")
    if ctl["genesis_before_restart_exceeds"]:
        bad.append("genesis_before_restart")
    return bad


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--freeze", action="store_true", help="write the vectors and their meta")
    g.add_argument("--check", action="store_true", help="recompute and compare with the vectors")
    g.add_argument(
        "--only",
        nargs="+",
        metavar="ID",
        help="dry run: these scenario ids (or id prefixes ending in /), printed, nothing written",
    )
    g.add_argument(
        "--probe",
        action="store_true",
        help=f"exit 0 if the image has the LoE ops, {PROBE_LACKS_OPS} if not; nothing else runs",
    )
    args = p.parse_args(argv)
    if args.probe:
        return probe()
    run = compute(only=args.only or ())
    print(
        f"{len(run.outcomes)} scenarios answered, {len(run.crashes)} failed, "
        f"in {run.seconds:.0f} s; image {run.image_id}"
    )
    if run.crashes:
        print("FAILED SESSIONS (nothing is frozen while any scenario fails):")
        for sid, err in run.crashes.items():
            print(f"  {sid}: {err}")
    text = render(run.outcomes)
    if args.only:
        sys.stdout.write(text)
        return 1 if run.crashes else 0
    if run.crashes:
        return 1
    assert run.k is not None
    ctl = control(run.outcomes, base_outcomes(), run.k)
    if args.check:
        frozen = json.loads(LOE_META.read_text())
        print(f"frozen with {frozen['oracle']['image_id']}")
        bad = []
        if LOE_SCENARIOS.read_text() != text:
            bad.append(LOE_SCENARIOS.name)
        if ctl != frozen["control"]:
            bad.append("control")
        if fixture_hashes() != frozen["fixture_sha256"]:
            bad.append("fixture")
        if bad:
            print("differ:", *bad)
            return 1
        print("every answer and the controls agree")
        return 0
    failing = control_failures(ctl)
    if failing:
        # As for a failed session: nothing that looks freezable is written.
        print("CONTROL DISAGREES (nothing is frozen):", failing, json.dumps(ctl, indent=2))
        return 1
    record = meta(run, text, ctl)
    VECTORS.mkdir(parents=True, exist_ok=True)
    LOE_SCENARIOS.write_text(text)
    LOE_META.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    print(f"froze {len(run.outcomes)} scenarios into {LOE_SCENARIOS.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
