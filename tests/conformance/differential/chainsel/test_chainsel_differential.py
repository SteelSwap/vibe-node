"""Chain-selection differential (m7.0.11 part b, VNODE-712): vibe against Haskell's ChainDB.

The Haskell side is frozen by ``python -m vibe.tools.oracle.chaindb_vectors``
from the pinned e6 ledger-oracle image: seven forks of one 11.2.4 chain
(db-synthesizer ChainDBs forged from one prefix by different pool sets,
``infra/devnet/scripts/fork_chains.py``) and, for every scenario
:func:`vibe.tools.conformance.chainsel_diff.build_scenarios` builds from
them, what a real ChainDB (``openDB``, ``addBlockAsync``, ``getTipPoint``,
``getIsInvalidBlock``) did after every block and after a restart. These tests
run offline:

* the frozen side is self-consistent: every block's SHA-256 and header hash,
  the scenarios rebuilt from the chains, every scenario's block bytes, the
  meta's counts and hash;
* the Haskell-vs-Haskell control: each fork given block by block ends at the
  tip and fragment db-synthesizer's own ChainDB recorded (``openDB`` over its
  directories), and a restart selects the tip incremental chain selection
  selected wherever no tie decides;
* the Haskell behaviour each kind pins down (a longer fork wins unless it
  forks more than ``k`` back; an equal-length fork wins only by the
  tiebreaker; a block whose predecessor is missing waits; a same-hash invalid
  block makes Haskell ignore the genuine block of that hash; a flipped KES
  signature is ``InvalidKesSignatureOCERT``-class and the genuine block wins);
* vibe's chain sink (the node's ChainDB since the M7.6.9d cutover:
  ``openChainDB`` with the real Conway era ledger) is compared tip by tip,
  kind by kind, and on the final invalid set; then it is restarted on the
  same files and compared with Haskell's restart (tip, current chain,
  invalid set), the 73 scenarios where Haskell's restart picks the other
  equal-length tip included;
* module 6.6a's ChainSel library (``ChainSelLibrarySink``) is compared the
  same way, with a control that its invalid kinds need the validators behind
  the forker.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from vibe.tools.conformance.blockdiff import ChainSelSink
from vibe.tools.conformance.chainsel_diff import (
    Codec,
    ForkBlock,
    HaskellStep,
    ReopenableChainSelSink,
    ScenarioOutcome,
    Step,
    build_scenarios,
    cbor_item_end,
    load_fixture,
    load_outcomes,
    render_outcomes,
    reopen_vibe,
    run_vibe,
    steps_sha256,
    vibe_event_names,
)
from vibe.tools.conformance.chainsel_library import ChainSelLibrarySink
from vibe.tools.oracle.ledger import is_pinned

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[4]
VECTORS = ROOT / "tests/conformance/vectors/chaindb"
FORKS = VECTORS / "devnet-conway-forks"
KINDS = (
    "linear",
    "reverse",
    "duplicate",
    "pair",
    "tie",
    "interleaved",
    "interleaved_reverse",
    "invalid_body",
    "invalid_kes",
    "invalid_first",
)
LEDGER_ERR = ("ExtValidationErrorLedger", "HardForkLedgerErrorFromEra", "conway")
HEADER_ERR = ("ExtValidationErrorHeader", "HeaderProtocolError", "HardForkValidationErrFromEra")
GENESIS = (None, None, None)


@pytest.fixture(scope="module")
def fixture() -> tuple[dict[str, ForkBlock], dict]:
    return load_fixture(FORKS)


@pytest.fixture(scope="module")
def codec(fixture: tuple[dict[str, ForkBlock], dict]) -> Codec:
    blocks, _ = fixture
    return Codec(list(blocks), blocks)


@pytest.fixture(scope="module")
def outcomes(codec: Codec) -> list[ScenarioOutcome]:
    return load_outcomes(VECTORS / "scenarios.jsonl", codec)


@pytest.fixture(scope="module")
def by_id(outcomes: list[ScenarioOutcome]) -> dict[str, ScenarioOutcome]:
    return {o.scenario.sid: o for o in outcomes}


@pytest.fixture(scope="module")
def meta() -> dict:
    return json.loads((VECTORS / "scenarios.meta.json").read_text())


def _kind(outcomes: list[ScenarioOutcome], kind: str) -> list[ScenarioOutcome]:
    got = [o for o in outcomes if o.scenario.kind == kind]
    assert got, f"no {kind} scenario"
    return got


def _forks(o: ScenarioOutcome) -> list[str]:
    return o.scenario.sid.split("/")[1:3]


# ---------------------------------------------------------------------------
# The frozen side
# ---------------------------------------------------------------------------


def test_cbor_item_end() -> None:
    assert cbor_item_end(bytes.fromhex("830182020304"), 0) == 6
    assert cbor_item_end(bytes.fromhex("9f0102ff00"), 0) == 4
    assert cbor_item_end(bytes.fromhex("bf6161f5ff"), 0) == 5
    assert cbor_item_end(bytes.fromhex("d81843a1b2c3"), 0) == 6
    assert cbor_item_end(bytes.fromhex("5f41aa41bbff"), 0) == 6


def test_fixture_blocks_and_chains(fixture: tuple[dict[str, ForkBlock], dict], meta: dict) -> None:
    """Every block is once in ``blocks.bin``; each chain links by ``block_no`` from genesis."""
    blocks, chains = fixture
    assert sorted(chains) == ["all", "p1", "p12", "p13", "p2", "p23", "p3"]
    for name, c in chains.items():
        bnos = [blocks[h].block_no for h in c["hashes"]]
        assert bnos == list(range(len(bnos))), name
        assert c["recorded_tip"][1] == c["hashes"][-1], name
        assert c["recorded_chain"] == c["hashes"][-meta["k"] :], name
    assert len({h for c in chains.values() for h in c["hashes"]}) == len(blocks)
    for n, digest in meta["fixture_sha256"].items():
        assert hashlib.sha256((FORKS / n).read_bytes()).hexdigest() == digest, n


def test_load_fixture_refuses_a_changed_block(tmp_path: Path) -> None:
    shutil.copytree(FORKS, tmp_path / "f")
    index = json.loads((tmp_path / "f/blocks.json").read_text())
    data = bytearray((tmp_path / "f/blocks.bin").read_bytes())
    data[index[3]["offset"] + 40] ^= 1
    (tmp_path / "f/blocks.bin").write_bytes(bytes(data))
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        load_fixture(tmp_path / "f")


def test_scenarios_rebuild(
    fixture: tuple[dict[str, ForkBlock], dict], outcomes: list[ScenarioOutcome]
) -> None:
    """The frozen scenarios are exactly what ``build_scenarios`` makes, byte for byte."""
    blocks, chains = fixture
    built = build_scenarios({n: c["hashes"] for n, c in chains.items()}, blocks)
    assert [s for s in built] == [o.scenario for o in outcomes]
    for o in outcomes:
        assert steps_sha256(o.scenario, blocks) == o.blocks_sha256, o.scenario.sid
        assert len(o.steps) == len(o.scenario.steps)


def test_meta_matches_scenarios(outcomes: list[ScenarioOutcome], codec: Codec, meta: dict) -> None:
    text = (VECTORS / "scenarios.jsonl").read_text()
    assert render_outcomes(outcomes, codec) == text
    assert hashlib.sha256(text.encode()).hexdigest() == meta["scenarios_sha256"]
    assert meta["scenarios"] == len(outcomes)
    assert meta["steps"] == sum(len(o.steps) for o in outcomes)
    assert sorted(meta["counts"]) == sorted(KINDS)
    assert is_pinned(meta["oracle"]["image_id"])
    assert meta["oracle"]["target"] == "cardano-node 11.2.4"
    assert meta["k"] == 5


def test_step_hash_of_a_kes_flip_is_new(fixture: tuple[dict[str, ForkBlock], dict]) -> None:
    blocks, chains = fixture
    h = chains["all"]["hashes"][7]
    assert Step(h, "body_indefinite").hash(blocks) == h
    assert Step(h, "kes_flip").hash(blocks) != h


# ---------------------------------------------------------------------------
# The Haskell-vs-Haskell control
# ---------------------------------------------------------------------------


def test_control_linear_reaches_the_recorded_tip(
    by_id: dict[str, ScenarioOutcome], fixture: tuple[dict[str, ForkBlock], dict], meta: dict
) -> None:
    """Each fork given block by block ends where db-synthesizer's ChainDB ends."""
    _, chains = fixture
    for name, c in chains.items():
        o = by_id[f"linear/{name}"]
        assert list(o.final.tip) == c["recorded_tip"], name
        assert list(o.final.chain) == c["recorded_chain"], name
        assert meta["control"]["linear_vs_recorded"][name] == {
            "tip_equal": True,
            "chain_equal": True,
        }


def test_control_restart_selects_the_same_tip(outcomes: list[ScenarioOutcome], meta: dict) -> None:
    """``initialChainSelection`` after a restart agrees with incremental chain selection.

    Except where two candidates have the same length: the restart compares
    every candidate from the ImmutableDB tip at once, incremental selection
    keeps the incumbent, so a tie may go the other way (both are Haskell).
    """
    differ = [o for o in outcomes if o.reopen.tip != o.final.tip]
    assert sorted(o.scenario.sid for o in differ) == meta["control"]["restart_tip_differs"]
    for o in differ:
        assert o.reopen.tip[2] == o.final.tip[2], o.scenario.sid  # same length
        assert o.scenario.kind in ("tie", "invalid_body"), o.scenario.sid
    assert meta["control"]["restart_tip"] == {
        "other_tip": len(differ),
        "same_tip": len(outcomes) - len(differ),
    }


# ---------------------------------------------------------------------------
# Haskell behaviour per kind
# ---------------------------------------------------------------------------


def test_haskell_linear_extends_the_tip(outcomes: list[ScenarioOutcome]) -> None:
    for o in _kind(outcomes, "linear"):
        for st, h in zip(o.scenario.steps, o.steps, strict=True):
            assert h.tip[1] == st.block and h.written and h.valid, o.scenario.sid
            assert "AddedToCurrentChain" in h.events


def test_haskell_reverse_waits_for_the_predecessor(outcomes: list[ScenarioOutcome]) -> None:
    """A block whose predecessor the ChainDB lacks is stored, not selected.

    ``chainSelectionForBlock`` (ChainSel.hs:618-705) only builds candidates
    reachable from the current chain; the chain appears at once when the
    first block arrives last.
    """
    for o in _kind(outcomes, "reverse"):
        assert all(h.tip == GENESIS for h in o.steps[:-1]), o.scenario.sid
        assert o.steps[-1].tip == o.final.tip
        assert o.final.tip[1] == o.scenario.steps[0].block


def test_haskell_duplicates_change_nothing(outcomes: list[ScenarioOutcome]) -> None:
    for o in _kind(outcomes, "duplicate"):
        for h in o.steps:
            assert h.tip == o.setup_tip, o.scenario.sid
            assert h.events in (
                ("IgnoreBlockOlderThanImmTip",),
                ("IgnoreBlockAlreadyInVolatileDB",),
            )
            assert h.written == (h.events == ("IgnoreBlockAlreadyInVolatileDB",))


def test_haskell_pair_longer_fork_within_k(
    outcomes: list[ScenarioOutcome], fixture: tuple[dict[str, ForkBlock], dict], meta: dict
) -> None:
    """Y replaces X iff Y is longer and the switch rolls back at most ``k`` blocks."""
    blocks, chains = fixture
    for o in _kind(outcomes, "pair"):
        x, y = _forks(o)
        cx, cy = chains[x]["hashes"], chains[y]["hashes"]
        fp = next(
            i for i, (a, b) in enumerate(zip(cx + [None], cy + [None], strict=False)) if a != b
        )
        switch = len(cy) > len(cx) and len(cx) - fp <= meta["k"]
        want = cy[-1] if switch else cx[-1]
        assert o.final.tip[1] == want, o.scenario.sid
    assert any(
        len(chains[y]["hashes"]) > len(chains[x]["hashes"])
        and o.final.tip[1] == chains[x]["hashes"][-1]
        for o in _kind(outcomes, "pair")
        for x, y in [_forks(o)]
    ), "no fork deeper than k"


def test_haskell_tie_keeps_the_incumbent_but_for_the_tiebreaker(
    outcomes: list[ScenarioOutcome],
) -> None:
    """An equal-length fork replaces the selected chain only if the protocol's
    tiebreaker prefers it (``comparePraos``' VRF comparison, Praos/Common.hs:83-168).
    """
    switched = 0
    for o in _kind(outcomes, "tie"):
        assert o.final.tip in (o.setup_tip, o.steps[-1].tip), o.scenario.sid
        if o.final.tip != o.setup_tip:
            switched += 1
            assert o.final.tip[1] == o.scenario.steps[-1].block
            assert o.final.tip[2] == o.setup_tip[2]
            assert "SwitchedToAFork" in o.steps[-1].events
    assert 0 < switched < len(_kind(outcomes, "tie"))


def test_haskell_interleaved_selects_the_longest(
    by_id: dict[str, ScenarioOutcome], fixture: tuple[dict[str, ForkBlock], dict]
) -> None:
    _, chains = fixture
    for sid in ("interleaved", "interleaved_reverse"):
        assert list(by_id[sid].final.tip) == chains["all"]["recorded_tip"], sid


def test_haskell_invalid_body_blocks_its_hash(outcomes: list[ScenarioOutcome]) -> None:
    """A same-hash block with an indefinite-length body is invalid (BBODY), and
    the genuine block of that hash, given afterwards, is never selected:
    ``chainSelSync`` ignores it (ChainSel.hs:433-447).
    """
    marked = 0
    for o in _kind(outcomes, "invalid_body"):
        bad = next(st.block for st in o.scenario.steps if st.mutation)
        assert o.steps[-1].events in (
            ("IgnoreBlockAlreadyInVolatileDB",),
            ("IgnoreBlockOlderThanImmTip",),
        ), o.scenario.sid
        inv = dict(o.final.invalid)
        if bad in inv:
            marked += 1
            assert inv[bad] == LEDGER_ERR
            assert bad not in o.final.chain
    assert marked


def test_haskell_invalid_kes_then_genuine(
    outcomes: list[ScenarioOutcome], by_id: dict[str, ScenarioOutcome]
) -> None:
    """A flipped KES signature changes the hash: the genuine block still wins."""
    marked = 0
    for o in _kind(outcomes, "invalid_kes"):
        x, y = _forks(o)
        assert o.final.tip == by_id[f"pair/{x}/{y}"].final.tip, o.scenario.sid
        for _, path in o.final.invalid:
            marked += 1
            assert path == HEADER_ERR
    assert marked


def test_haskell_invalid_first_stops_the_chain(
    outcomes: list[ScenarioOutcome], fixture: tuple[dict[str, ForkBlock], dict]
) -> None:
    _, chains = fixture
    for o in _kind(outcomes, "invalid_first"):
        name, i = o.scenario.sid.split("/")[1], int(o.scenario.sid.split("/")[2])
        assert o.final.tip[1] == chains[name]["hashes"][i - 1], o.scenario.sid
        assert dict(o.final.invalid) == {chains[name]["hashes"][i]: LEDGER_ERR}


# ---------------------------------------------------------------------------
# vibe: the chain sink (the node's ChainDB since the M7.6.9d cutover)
# ---------------------------------------------------------------------------

CONFIG = FORKS / "env/configuration.yaml"


FORK_NAMES = ("all", "p1", "p12", "p13", "p2", "p23", "p3")
GROUPS = tuple(g for k in KINDS for g in ([f"tie/{x}" for x in FORK_NAMES] if k == "tie" else [k]))
"""One vibe test per kind; the 176 ties in one per first fork, to keep each test short."""


@pytest.mark.parametrize("group", GROUPS)
def test_vibe_chain_sink(
    outcomes: list[ScenarioOutcome], fixture: tuple[dict[str, ForkBlock], dict], group: str
) -> None:
    """The node's ChainDB (``openChainDB``, the real Conway era ledger) selects Haskell's tip
    after every block of every scenario of the group and ends with Haskell's invalid set;
    then, restarted on the same files (``closeDB``, ``openDB``: ``initialChainSelection``),
    it selects Haskell's post-restart tip and current chain and holds Haskell's
    post-restart invalid set (:func:`reopen_vibe`).

    The restart is compared for every scenario, the 73 where Haskell's restart picks
    the other equal-length tip (``meta["control"]["restart_tip_differs"]``) included.
    Stops at the first scenario that differs.
    """
    blocks, _ = fixture
    kind, _, first = group.partition("/")
    scenarios = [
        o for o in _kind(outcomes, kind) if o.scenario.sid.startswith(f"{group}/") or not first
    ]
    assert scenarios, group
    for o in scenarios:
        sink = ChainSelSink(config=CONFIG)
        try:
            diff = run_vibe(sink, o, blocks)
            invalid = sink.invalid_paths()
            restart = None if diff is not None else reopen_vibe(sink, o)
            restart_invalid = sink.invalid_paths()
        finally:
            sink.close()
        assert diff is None, diff
        want = dict(o.final.invalid)
        assert invalid == want, f"{o.scenario.sid}: vibe invalid {invalid}, Haskell {want}"
        assert restart is None, restart
        want = dict(o.reopen.invalid)
        assert restart_invalid == want, (
            f"{o.scenario.sid} after the restart: vibe invalid {restart_invalid}, Haskell {want}"
        )


class _StubReopenSink:
    """A sink whose restart lands on a fixed tip and chain: the negative controls below."""

    def __init__(self, tip: tuple, anchor: tuple, chain: tuple[str, ...]) -> None:
        self._tip, self._anchor, self._chain = tip, anchor, chain
        self.reopened = False

    def add_block(self, block_cbor: bytes) -> None:
        raise AssertionError("not fed")

    def reopen(self) -> None:
        self.reopened = True

    def tip(self) -> object:
        from vibe.cardano.network.block import TIP_GENESIS, Point, Tip

        slot, h, bno = self._tip
        return TIP_GENESIS if h is None else Tip(Point(slot, bytes.fromhex(h)), bno)

    def current_chain(self) -> tuple[tuple, tuple[str, ...]]:
        return self._anchor, self._chain


def test_reopen_vibe_catches_a_kept_incumbent(outcomes: list[ScenarioOutcome], meta: dict) -> None:
    """Control: a restart that keeps the pre-restart tip fails every scenario where
    Haskell's restart picks the other tip, and a restart that lands on Haskell's
    answer passes; a wrong current chain under the right tip fails too.
    """
    differ = [o for o in outcomes if o.scenario.sid in set(meta["control"]["restart_tip_differs"])]
    assert len(differ) == meta["control"]["restart_tip"]["other_tip"] == 73
    assert isinstance(_StubReopenSink(GENESIS, GENESIS, ()), ReopenableChainSelSink)
    for o in differ:
        kept = _StubReopenSink(o.final.tip, o.final.anchor, o.final.chain)
        diff = reopen_vibe(kept, o)
        assert kept.reopened
        assert diff is not None and "after the restart: vibe tip" in diff, o.scenario.sid
        right = _StubReopenSink(o.reopen.tip, o.reopen.anchor, o.reopen.chain)
        assert reopen_vibe(right, o) is None, o.scenario.sid
        wrong_chain = _StubReopenSink(o.reopen.tip, o.reopen.anchor, o.reopen.chain[:-1])
        diff = reopen_vibe(wrong_chain, o)
        assert diff is not None and "current chain" in diff, o.scenario.sid


# ---------------------------------------------------------------------------
# vibe: module 6.6a's ChainSel library (the library the node's ChainDB runs)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("group", GROUPS)
def test_vibe_chainsel_library_sink(
    outcomes: list[ScenarioOutcome], fixture: tuple[dict[str, ForkBlock], dict], group: str
) -> None:
    """Module 6.6a's ChainSel port selects Haskell's tip after every block and ends with
    Haskell's invalid set (hashes and the error's first three constructors).

    The validation behind the forker is the real HFC ``ExtLedgerState`` tick and
    ``applyHelper`` (Praos header checks included) and the real Conway era ledger
    (``ChainSelLibrarySink``'s docstring). Stops at the first scenario that differs.
    """
    blocks, _ = fixture
    kind, _, first = group.partition("/")
    scenarios = [
        o for o in _kind(outcomes, kind) if o.scenario.sid.startswith(f"{group}/") or not first
    ]
    assert scenarios, group
    for o in scenarios:
        sink = ChainSelLibrarySink(CONFIG)
        try:
            diff = run_vibe(sink, o, blocks)
            invalid = sink.invalid_paths()
        finally:
            sink.close()
        assert diff is None, diff
        want = dict(o.final.invalid)
        assert invalid == want, f"{o.scenario.sid}: vibe invalid {invalid}, Haskell {want}"


@pytest.mark.parametrize("kind", ["invalid_body", "invalid_kes", "invalid_first"])
def test_vibe_chainsel_library_sink_needs_its_validators(
    outcomes: list[ScenarioOutcome], fixture: tuple[dict[str, ForkBlock], dict], kind: str
) -> None:
    """Control: with every block accepted (no header or body check behind the
    forker) the library adopts the mutated block somewhere in each invalid kind,
    so its agreement there is the validators', not chain selection's alone.
    """
    blocks, _ = fixture
    for o in _kind(outcomes, kind):
        sink = ChainSelLibrarySink(CONFIG, validate=False)
        try:
            diff = run_vibe(sink, o, blocks)
        finally:
            sink.close()
        if diff is not None:
            return
    pytest.fail(f"every {kind} scenario agrees without validation")


# ---------------------------------------------------------------------------
# The trace events and ``written`` (M7.0.11f: chainsel-17, -19, -21, -24..29)
# ---------------------------------------------------------------------------


def _first_step(
    outcomes: list[ScenarioOutcome], pred: Callable[[HaskellStep], bool]
) -> tuple[ScenarioOutcome, int]:
    for o in outcomes:
        for i, h in enumerate(o.steps):
            if pred(h):
                return o, i
    raise AssertionError("no frozen step matches")


def test_haskell_events_and_written_are_frozen_for_every_ignore_and_switch(
    outcomes: list[ScenarioOutcome],
) -> None:
    """The events ``run_vibe`` compares reach every outcome ChainSel traces here but
    ``IgnoreInvalidBlock`` (no frozen scenario re-sends a block after its VolatileDB GC),
    and ``written`` is ``False`` exactly at ``IgnoreBlockOlderThanImmTip``.
    """
    names = {e.split(":")[0] for o in outcomes for h in o.steps for e in h.events}
    assert names == {
        "IgnoreBlockOlderThanImmTip",
        "IgnoreBlockAlreadyInVolatileDB",
        "TryAddToCurrentChain",
        "TrySwitchToAFork",
        "StoreButDontChange",
        "AddedToCurrentChain",
        "SwitchedToAFork",
        "InvalidBlock",
        "ValidCandidate",
    }
    for o in outcomes:
        for h in o.steps:
            assert h.written == ("IgnoreBlockOlderThanImmTip" not in h.events), o.scenario.sid


@pytest.mark.parametrize(
    "event", ["IgnoreBlockOlderThanImmTip", "IgnoreBlockAlreadyInVolatileDB", "SwitchedToAFork"]
)
def test_run_vibe_compares_the_events_and_written(
    outcomes: list[ScenarioOutcome], fixture: tuple[dict[str, ForkBlock], dict], event: str
) -> None:
    """Control: the node's ChainDB agrees on a step whose events include ``event``, and
    the same run differs once Haskell's recorded events or ``written`` are changed (the
    tip alone cannot tell an ignored block from a re-processed one, chainsel-17/19).
    """
    blocks, _ = fixture
    o, i = _first_step(outcomes, lambda h: event in h.events)

    def run(step: HaskellStep) -> str | None:
        steps = (*o.steps[:i], step, *o.steps[i + 1 :])
        sink = ChainSelSink(config=CONFIG)
        try:
            return run_vibe(sink, dataclasses.replace(o, steps=steps), blocks)
        finally:
            sink.close()

    h = o.steps[i]
    assert run(h) is None
    other = tuple("StoreButDontChange" if e == event else e for e in h.events)
    assert "vibe events" in (run(dataclasses.replace(h, events=other)) or "")
    assert "vibe written" in (run(dataclasses.replace(h, written=not h.written)) or "")


def test_vibe_event_names_follow_the_oracles_filter() -> None:
    """Queue, VolatileDB-write and selection-change events are not compared (the oracle's
    ``eventJson`` drops them); an invalid block carries its error's first three constructors.
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.hardfork.combinator.ledger import HardForkLedgerErrorFromEra
    from vibe.cardano.consensus.ledger.extended import ExtValidationErrorLedger
    from vibe.cardano.storage.chain_db import chain_sel_types as t

    err = ExtValidationErrorLedger(HardForkLedgerErrorFromEra(CardanoEra.CONWAY, ValueError()))
    evs = [
        t.AddedBlockToQueue(None, t.RisingEdge()),  # type: ignore[arg-type]
        t.TryAddToCurrentChain(None),  # type: ignore[arg-type]
        t.AddBlockValidation(t.InvalidBlock(err, None)),  # type: ignore[arg-type]
        t.ChangingSelection(None),  # type: ignore[arg-type]
        t.IgnoreInvalidBlock(None, err),  # type: ignore[arg-type]
    ]
    assert vibe_event_names(evs) == (
        "TryAddToCurrentChain",
        "InvalidBlock:ExtValidationErrorLedger>HardForkLedgerErrorFromEra>conway",
        "IgnoreInvalidBlock:ExtValidationErrorLedger>HardForkLedgerErrorFromEra>conway",
    )
