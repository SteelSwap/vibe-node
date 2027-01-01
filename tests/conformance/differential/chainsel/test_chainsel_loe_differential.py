"""Chain selection under the Limit on Eagerness: vibe against Haskell's ChainDB (M7.6.10, T3).

The design (docs/development/genesis-mode.md §5, row "LoE in ChainSel"): the
ledger oracle's ChainDB session gets a ``cdbsLoE`` TVar (as the q-s-m's
``varLoEFragment``, ouroboros-consensus
``test/storage-test/Test/Ouroboros/Storage/ChainDB/StateMachine.hs:441``,
:529-534) and the operations ``set_loe``, ``trigger_reprocess`` and ``restart``;
:func:`vibe.tools.conformance.chainsel_diff.build_loe_scenarios` crosses the
frozen chain-selection scenarios with four LoE values, and
:func:`~vibe.tools.conformance.chainsel_diff.run_vibe_loe` compares vibe's
ChainDB (:class:`~vibe.tools.conformance.blockdiff.ChainSelLoESink`, the
node's ``openChainDB`` with ``cdbsLoE`` set) after every operation: the tip,
the invalid set and the ``ChainSelectionLoEDebug`` events.

The Haskell answers are frozen. The ledger oracle's e8 image has the LoE
ChainDB session (M7.0.16c, VNODE-807 T3: ``chaindb_open`` with ``loe``,
``chaindb_set_loe``, ``chaindb_trigger_reprocess``, ``chaindb_restart``;
infra/ledger-oracle/README.md, "LoE sessions"), and
``vibe.tools.oracle.chaindb_loe_vectors --freeze`` recorded these scenarios
with it into ``tests/conformance/vectors/chaindb/loe-scenarios.jsonl``
(1,520 scenarios, 52,832 ops). e8 is pinned for amd64 only (there is no arm64
e8 pin), so the file was frozen on amd64; reading it needs no image. Two
behaviours these scenarios probably do not reach (``sanitizeLoEFrag``'s
fallback, an enabled LoE moving before a reprocess) are VNODE-812 (M7.0.16d).

Besides the comparison, vibe's sink is checked on a few scenarios against
hand-traced consequences of the Haskell code (cited at each check), which are
**not** Haskell answers.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from vibe.tools.conformance.blockdiff import ChainSelLoESink
from vibe.tools.conformance.chainsel_diff import (
    LOE_KINDS,
    LOE_SPEC_DISABLED,
    Codec,
    ForkBlock,
    HaskellLoEAnswer,
    LoECodec,
    LoEDebug,
    LoEOp,
    LoEScenarioOutcome,
    LoESpec,
    Scenario,
    ScenarioOutcome,
    build_loe_scenarios,
    build_scenarios,
    load_fixture,
    load_outcomes,
    loe_steps_sha256,
    run_vibe_loe,
)

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[4]
VECTORS = ROOT / "tests/conformance/vectors/chaindb"
FORKS = VECTORS / "devnet-conway-forks"
CONFIG = FORKS / "env/configuration.yaml"
LOE_VECTORS = VECTORS / "loe-scenarios.jsonl"
K = 5
"""``k`` of the frozen forks (``scenarios.meta.json``)."""


@pytest.fixture(scope="module")
def fixture() -> tuple[dict[str, ForkBlock], dict]:
    return load_fixture(FORKS)


@pytest.fixture(scope="module")
def chains(fixture: tuple[dict[str, ForkBlock], dict]) -> dict[str, list[str]]:
    _, c = fixture
    return {n: list(v["hashes"]) for n, v in c.items()}


@pytest.fixture(scope="module")
def base(
    fixture: tuple[dict[str, ForkBlock], dict], chains: dict[str, list[str]]
) -> list[Scenario]:
    blocks, _ = fixture
    return build_scenarios(chains, blocks)


@pytest.fixture(scope="module")
def codec(fixture: tuple[dict[str, ForkBlock], dict]) -> Codec:
    blocks, _ = fixture
    return Codec(list(blocks), blocks)


# ---------------------------------------------------------------------------
# The scenarios (vibe-only, deterministic)
# ---------------------------------------------------------------------------


def test_loe_scenarios_cross_every_base_scenario_with_every_loe(
    base: list[Scenario], chains: dict[str, list[str]]
) -> None:
    """Four LoE values per base scenario; ``set_loe``, the blocks, ``restart``, disable, ``trigger_reprocess``."""
    loe = build_loe_scenarios(base, chains)
    assert len(loe) == len(LOE_KINDS) * len(base) == 4 * 380
    assert loe == build_loe_scenarios(base, chains)  # deterministic
    by_base = {s.sid: s for s in base}
    for s in loe:
        b = by_base[s.base]
        assert s.sid == f"loe/{s.loe_kind}/{b.sid}" and s.kind == b.kind
        assert s.ops[0].op == "set_loe" and s.ops[0].loe is not None and s.ops[0].loe.enabled
        assert s.steps() == b.all_steps()
        assert [o.op for o in s.ops[-3:]] == ["restart", "set_loe", "trigger_reprocess"]
        assert s.ops[-2].loe == LOE_SPEC_DISABLED


def test_loe_values_of_a_pair(base: list[Scenario], chains: dict[str, list[str]]) -> None:
    """``pair/all/p1``: the fork point is the last block the two forks share."""
    sc = next(s for s in base if s.sid == "pair/all/p1")
    got = {s.loe_kind: s.ops[0].loe for s in build_loe_scenarios([sc], chains)}
    a, p1 = chains["all"], chains["p1"]
    fp = next(i for i, (x, y) in enumerate(zip(a, p1, strict=False)) if x != y)
    assert got["genesis"] == LoESpec(True)
    assert got["behind"] == LoESpec(True, None, tuple(a[: fp // 2]))
    assert got["common"] == LoESpec(True, None, tuple(a[:fp]))
    assert got["prefix"] == LoESpec(True, None, tuple(a[: fp + 1]))
    # A linear scenario's only leaf is its tip: common is the whole chain.
    lin = next(s for s in base if s.sid == "linear/p2")
    lg = {s.loe_kind: s.ops[0].loe for s in build_loe_scenarios([lin], chains)}
    assert lg["common"] == LoESpec(True, None, tuple(chains["p2"]))
    assert lg["behind"] == LoESpec(True, None, tuple(chains["p2"][: len(chains["p2"]) // 2]))


def test_loe_codec_round_trips(
    base: list[Scenario], chains: dict[str, list[str]], codec: Codec, fixture: tuple
) -> None:
    blocks, _ = fixture
    lc = LoECodec(codec)
    sc = build_loe_scenarios([next(s for s in base if s.kind == "invalid_kes")], chains)[2]
    h = chains["all"]
    flipped = next(o.step for o in sc.ops if o.step is not None and o.step.mutation is not None)
    answers = tuple(
        HaskellLoEAnswer(
            (blocks[h[1]].slot, h[1], 1),
            ((flipped.hash(blocks), ("ExtValidationErrorHeader", "a", "b")),),
            (
                LoEDebug((None, h[0]), LoESpec(True, None, (h[0],))),
                LoEDebug((h[0], h[1]), LOE_SPEC_DISABLED),
            ),
        )
        for _ in sc.ops
    )
    o = LoEScenarioOutcome(sc, answers, loe_steps_sha256(sc, blocks))
    base_sc = next(s for s in base if s.sid == sc.base)
    assert lc.outcome_of(lc.outcome(o, base_sc)) == o
    assert lc.op_of(lc.op(LoEOp("restart"))) == LoEOp("restart")


# ---------------------------------------------------------------------------
# vibe's LoE sink (vibe-only checks, hand-traced from the Haskell source)
# ---------------------------------------------------------------------------


def _vibe_only(sink: ChainSelLoESink, sc: object, blocks: dict[str, ForkBlock]) -> list[tuple]:
    """Run an LoE scenario with no Haskell answers; the tip block number after each op."""
    from vibe.tools.conformance.chainsel_diff import LoEScenario

    assert isinstance(sc, LoEScenario)
    out = []
    for op in sc.ops:
        if op.op == "add":
            sink.add_block(op.step.raw(blocks))  # type: ignore[union-attr]
        elif op.op == "set_loe":
            assert op.loe is not None
            if op.loe.enabled:
                sink.set_loe(
                    None if op.loe.anchor is None else blocks[op.loe.anchor].raw,
                    [blocks[x].raw for x in op.loe.blocks],
                )
            else:
                sink.set_loe_disabled()
        elif op.op == "trigger_reprocess":
            sink.reprocess()
        else:
            sink.restart()
        t = sink.tip()
        out.append((op.op, getattr(t, "block_number", None), sink.take_loe_debug()))
    return out


@pytest.mark.parametrize("name", ["p2", "all"])
def test_vibe_loe_sink_on_a_linear_fork(
    base: list[Scenario],
    chains: dict[str, list[str]],
    fixture: tuple[dict[str, ForkBlock], dict],
    name: str,
) -> None:
    """Hand-traced consequences of ChainSel.hs on one fork, every LoE value (not Haskell answers):

    * under the ``genesis`` LoE the selection never holds more than ``k``
      blocks (block numbers 0..k-1): ``trimToLoE`` keeps ``k`` blocks past
      the LoE tip (ChainSel.hs:845-848), and the sanitised LoE of
      ``Empty AnchorGenesis`` is the immutable tip, genesis here
      (:795-806); the restart's initial selection is capped at ``k`` too
      (:199-210);
    * under ``behind`` (the fork's first half) the selection stops ``k``
      blocks past the LoE tip, and after the restart's copy the initial
      selection stops there again (:199-210 from the new ImmutableDB tip);
    * under ``common`` (the whole fork) nothing is held back;
    * after ``set_loe`` disabled and ``trigger_reprocess`` the tip is the fork's tip,
      the one db-synthesizer's ChainDB recorded (``chains.json``), since the
      LoE no longer trims (:833) and the reprocess considers every
      successor of the selection (:390-399);
    * every ``ChainSelectionLoEDebug`` carries the sanitised value: under
      ``genesis`` the empty fragment at the current chain's anchor.
    """
    blocks, fx = fixture
    lin = next(s for s in base if s.sid == f"linear/{name}")
    tip_no = len(chains[name]) - 1
    for sc in build_loe_scenarios([lin], chains):
        sink = ChainSelLoESink(config=CONFIG)
        try:
            got = _vibe_only(sink, sc, blocks)
        finally:
            sink.close()
        adds = [b for op, b, _ in got if op == "add"]
        restart_no = next(b for op, b, _ in got if op == "restart")
        assert got[-1][1] == tip_no, sc.sid
        assert fx[name]["recorded_tip"][2] == tip_no
        if sc.loe_kind == "genesis":
            assert max(adds) == K - 1 and restart_no == K - 1, sc.sid
            for _op, _b, dbg in got[:-3]:
                for d in dbg:
                    assert d.loe.enabled and not d.loe.blocks and d.loe.anchor == d.cur[0]
        if sc.loe_kind == "behind":
            # The LoE tip is block ``h - 1`` (h = half the fork): k past it,
            # and the restart copies up to it, then caps k past it again.
            h = len(chains[name]) // 2
            assert max(adds) == h - 1 + K and restart_no == h - 1 + K, sc.sid
        if sc.loe_kind == "common":
            assert adds == list(range(len(adds))), sc.sid
        # The LoE is disabled before the last reprocess: its debug events say so.
        assert all(d.loe == LOE_SPEC_DISABLED for d in got[-1][2]), sc.sid


def test_vibe_loe_sink_restart_resets_an_enabled_loe(
    chains: dict[str, list[str]],
    fixture: tuple[dict[str, ForkBlock], dict],
) -> None:
    """The restart resets an enabled LoE to ``LoEEnabled (Empty AnchorGenesis)``, as the peer
    simulator's ``lifecycleStop`` does (NodeLifecycle.hs:266-268); a disabled one stays disabled.

    Hand-traced, not a Haskell answer, and outside the frozen scenarios (which
    disable the LoE right after the restart; VNODE-812): with the whole fork as
    the LoE, ``K + 3`` blocks added and a restart (the copy leaves the last
    ``k`` in the VolatileDB), the kept LoE would let the remaining blocks in;
    reset, the sanitised LoE is the empty fragment at the current chain's
    anchor (``sanitizeLoEFrag``'s fallback, ChainSel.hs:801-806), so
    ``trimToLoE`` keeps the selection at ``k`` past it (:845-848), where it was.
    """
    blocks, _ = fixture
    raws = [blocks[h].raw for h in chains["all"]]
    n = K + 3
    sink = ChainSelLoESink(config=CONFIG)
    try:
        sink.set_loe(None, raws)
        for raw in raws[:n]:
            sink.add_block(raw)
        assert sink.tip().block_number == n - 1
        sink.restart()
        assert sink.tip().block_number == n - 1
        sink.take_loe_debug()
        for raw in raws[n:]:
            sink.add_block(raw)
        assert sink.tip().block_number == n - 1
        dbg = sink.take_loe_debug()
        assert dbg and all(
            d.loe.enabled and not d.loe.blocks and d.loe.anchor == d.cur[0] for d in dbg
        )
        assert dbg[0].cur[0] == chains["all"][n - 1 - K]  # the copied immutable tip
        sink.set_loe_disabled()
        sink.restart()
        sink.reprocess()
        assert sink.tip().block_number == len(raws) - 1
        assert all(d.loe == LOE_SPEC_DISABLED for d in sink.take_loe_debug())
    finally:
        sink.close()


# ---------------------------------------------------------------------------
# vibe against Haskell (skipped until T3's loe-scenarios.jsonl exists)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def loe_outcomes(codec: Codec) -> list[LoEScenarioOutcome]:
    lc = LoECodec(codec)
    import json

    return [
        lc.outcome_of(json.loads(line)) for line in LOE_VECTORS.read_text().splitlines() if line
    ]


def test_loe_vectors_are_the_built_scenarios(
    loe_outcomes: list[LoEScenarioOutcome],
    base: list[Scenario],
    chains: dict[str, list[str]],
    fixture: tuple[dict[str, ForkBlock], dict],
) -> None:
    """The frozen LoE scenarios are exactly :func:`build_loe_scenarios`'s, with one answer per op."""
    blocks, _ = fixture
    assert [o.scenario for o in loe_outcomes] == build_loe_scenarios(base, chains)
    for o in loe_outcomes:
        assert len(o.answers) == len(o.scenario.ops)
        assert o.blocks_sha256 == loe_steps_sha256(o.scenario, blocks), o.scenario.sid


#: Scenarios per test. One scenario replays in about 0.16 s on our runner (at most
#: 1.4 s); measured, the slowest chunk of 40 took 8.7 s there, so about 17 s at
#: twice that on CI's slower runner, well inside its 60 s pytest-timeout. One test
#: per LoE kind (380 scenarios) took about 60 s on our runner and timed out on CI.
LOE_CHUNK = 40
#: The number of frozen LoE scenarios: one line each, counted at collection.
LOE_COUNT = sum(1 for line in LOE_VECTORS.read_text().splitlines() if line)


def test_loe_chunks_cover_every_scenario(loe_outcomes: list[LoEScenarioOutcome]) -> None:
    """The chunks of :func:`test_vibe_loe_sink_against_haskell` replay every frozen scenario."""
    assert len(loe_outcomes) == LOE_COUNT
    chunks = range(0, LOE_COUNT, LOE_CHUNK)
    assert sum(len(loe_outcomes[s : s + LOE_CHUNK]) for s in chunks) == LOE_COUNT


@pytest.mark.parametrize("start", range(0, LOE_COUNT, LOE_CHUNK))
def test_vibe_loe_sink_against_haskell(
    loe_outcomes: list[LoEScenarioOutcome],
    fixture: tuple[dict[str, ForkBlock], dict],
    start: int,
) -> None:
    """The node's ChainDB with ``cdbsLoE`` set agrees with Haskell's after every operation:
    the tip, the invalid set and the ``ChainSelectionLoEDebug`` events. Stops at the first
    difference. Each test replays one chunk of :data:`LOE_CHUNK` scenarios, in file order.
    """
    blocks, _ = fixture
    for o in loe_outcomes[start : start + LOE_CHUNK]:
        sink = ChainSelLoESink(config=CONFIG)
        try:
            diff = run_vibe_loe(sink, o, blocks)
        finally:
            sink.close()
        assert diff is None, diff


def test_base_scenarios_still_match_the_frozen_ones(base: list[Scenario], codec: Codec) -> None:
    """The LoE scenarios are built on the frozen base scenarios (``scenarios.jsonl``)."""
    frozen: list[ScenarioOutcome] = load_outcomes(VECTORS / "scenarios.jsonl", codec)
    assert [o.scenario for o in frozen] == base
