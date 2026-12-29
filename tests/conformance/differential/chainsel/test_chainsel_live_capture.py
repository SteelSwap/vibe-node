"""Chain selection on forks two live 11.2.4 nodes made (M7.0.11c, VNODE-748).

The forks are not generated: ``infra/devnet/scripts/chaindb_capture.sh`` ran two
Haskell 11.2.4 devnet nodes under a transaction load and partitioned them,
and recorded each node's selected chain at each split over node-to-client
chain-sync, the chain both healed to, and both stopped ChainDBs. The Haskell
side is frozen by ``python -m vibe.tools.oracle.chaindb_vectors --fixture
devnet-live-forks`` from the pinned e6 ledger-oracle image (a real ChainDB:
``openDB``, ``addBlockAsync``, ``getTipPoint``, ``getIsInvalidBlock``), for
every scenario :func:`vibe.tools.conformance.chainsel_diff.build_scenarios`
builds from those chains, ``body_swap`` included (a block carrying another
block's non-empty body). These tests run offline:

* the frozen side is self-consistent (block hashes, chains, scenarios, meta);
* the Haskell-vs-Haskell controls: each chain given block by block ends at
  the tip and fragment the live node selected (``final``: node 1's stopped
  ChainDB, opened by the oracle); node 2's stopped ChainDB selects the same
  chain; every block chain-sync served has the bytes the ChainDB exports; and
  in every round whose split forks have different lengths, the oracle's
  ChainDB given both forks (in either order) selects the longer one, and so
  did both live nodes when they healed;
* Haskell's behaviour per kind, as in test_chainsel_differential.py, and for
  ``body_swap``: the swapped block is invalid (a ledger error, BBODY) and the
  chain stops before it, since the genuine block of that hash is then ignored;
* vibe's chain sink (the node's ChainDB since the M7.6.9d cutover:
  ``openChainDB`` with the real Conway era ledger) and module 6.6a's ChainSel
  library (with the same era ledger) are compared tip by tip after every
  block and on the final invalid set.
* the library's ledger half (M7.0.11d, the real Conway era ledger): along
  node 1's final chain from genesis, its LedgerDB tip has the ledger digests
  Haskell froze for every block node 1's ImmutableDB holds.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from vibe.tools.conformance.blockdiff import (
    ChainSelSink,
    compare_digests,
    ledger_digests,
    load_cases,
)
from vibe.tools.conformance.chainsel_diff import (
    BODY_FROM,
    Codec,
    ForkBlock,
    ScenarioOutcome,
    build_scenarios,
    load_fixture,
    load_outcomes,
    render_outcomes,
    run_vibe,
    steps_sha256,
)
from vibe.tools.conformance.chainsel_library import ChainSelLibrarySink
from vibe.tools.oracle.chaindb_vectors import live_control
from vibe.tools.oracle.ledger import is_pinned

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[4]
VECTORS = ROOT / "tests/conformance/vectors/chaindb"
LIVE = VECTORS / "devnet-live-forks"
BLOCK_VECTORS = ROOT / "tests/conformance/vectors/block"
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
    "body_swap",
)
LEDGER_ERR = ("ExtValidationErrorLedger", "HardForkLedgerErrorFromEra", "conway")
HEADER_ERR = ("ExtValidationErrorHeader", "HeaderProtocolError", "HardForkValidationErrFromEra")
GENESIS = (None, None, None)


@pytest.fixture(scope="module")
def fixture() -> tuple[dict[str, ForkBlock], dict]:
    return load_fixture(LIVE)


@pytest.fixture(scope="module")
def forks() -> dict:
    return json.loads((LIVE / "forks.json").read_text())


@pytest.fixture(scope="module")
def codec(fixture: tuple[dict[str, ForkBlock], dict]) -> Codec:
    blocks, _ = fixture
    return Codec(list(blocks), blocks)


@pytest.fixture(scope="module")
def outcomes(codec: Codec) -> list[ScenarioOutcome]:
    return load_outcomes(VECTORS / "live-scenarios.jsonl", codec)


@pytest.fixture(scope="module")
def by_id(outcomes: list[ScenarioOutcome]) -> dict[str, ScenarioOutcome]:
    return {o.scenario.sid: o for o in outcomes}


@pytest.fixture(scope="module")
def meta() -> dict:
    return json.loads((VECTORS / "live-scenarios.meta.json").read_text())


def _kind(outcomes: list[ScenarioOutcome], kind: str) -> list[ScenarioOutcome]:
    got = [o for o in outcomes if o.scenario.kind == kind]
    assert got, f"no {kind} scenario"
    return got


# ---------------------------------------------------------------------------
# The frozen side
# ---------------------------------------------------------------------------


def test_fixture_blocks_and_chains(fixture: tuple[dict[str, ForkBlock], dict], meta: dict) -> None:
    blocks, chains = fixture
    assert "final" in chains and any(n.startswith("r") for n in chains)
    for name, c in chains.items():
        bnos = [blocks[h].block_no for h in c["hashes"]]
        assert bnos == list(range(len(bnos))), name
        assert c["recorded_tip"][1] == c["hashes"][-1], name
        assert c["recorded_chain"] == c["hashes"][-meta["k"] :], name
        assert c["recorded_invalid"] == [], name
    assert {h for c in chains.values() for h in c["hashes"]} == set(blocks)
    for n, digest in meta["fixture_sha256"].items():
        assert hashlib.sha256((LIVE / n).read_bytes()).hexdigest() == digest, n


def test_the_chains_carry_transactions(fixture: tuple[dict[str, ForkBlock], dict]) -> None:
    """The load reached the blocks: 20 of the final chain's 50 blocks carry a
    transaction, and so do the split forks' own blocks of rounds 1 and 3.
    """
    blocks, chains = fixture
    final = chains["final"]["hashes"]

    def with_txs(hs: list[str]) -> int:
        return sum(
            1 for h in hs if blocks[h].raw[blocks[h].header_offset + blocks[h].header_size] != 0x80
        )

    assert with_txs(final) == 20
    own = {n: [h for h in c["hashes"] if h not in final] for n, c in chains.items()}
    assert {n: (len(hs), with_txs(hs)) for n, hs in own.items() if hs} == {
        "r1-n1": (1, 1),
        "r2-n1": (1, 0),
        "r3-n2": (2, 2),
    }


def test_scenarios_rebuild(
    fixture: tuple[dict[str, ForkBlock], dict], outcomes: list[ScenarioOutcome]
) -> None:
    blocks, chains = fixture
    built = build_scenarios({n: c["hashes"] for n, c in chains.items()}, blocks, body_swaps=True)
    assert built == [o.scenario for o in outcomes]
    for o in outcomes:
        assert steps_sha256(o.scenario, blocks) == o.blocks_sha256, o.scenario.sid
        assert len(o.steps) == len(o.scenario.steps)


def test_meta_matches_scenarios(
    outcomes: list[ScenarioOutcome], codec: Codec, meta: dict, forks: dict
) -> None:
    text = (VECTORS / "live-scenarios.jsonl").read_text()
    assert render_outcomes(outcomes, codec) == text
    assert hashlib.sha256(text.encode()).hexdigest() == meta["scenarios_sha256"]
    assert meta["scenarios"] == len(outcomes)
    assert meta["steps"] == sum(len(o.steps) for o in outcomes)
    assert sorted(meta["counts"]) == sorted(KINDS)
    assert is_pinned(meta["oracle"]["image_id"])
    assert meta["oracle"]["target"] == "cardano-node 11.2.4"
    assert meta["k"] == forks["k"] == 5
    assert meta["capture"]["node_image_id"] == forks["capture"]["node_image_id"]
    assert forks["capture"]["node_version"].startswith("cardano-node 11.2.4 ")


# ---------------------------------------------------------------------------
# The Haskell-vs-Haskell controls
# ---------------------------------------------------------------------------


def test_control_linear_reaches_the_live_tip(
    by_id: dict[str, ScenarioOutcome], fixture: tuple[dict[str, ForkBlock], dict], meta: dict
) -> None:
    """Each chain given block by block ends where the live node's own selection ended."""
    _, chains = fixture
    for name, c in chains.items():
        o = by_id[f"linear/{name}"]
        assert list(o.final.tip) == c["recorded_tip"], name
        assert list(o.final.chain) == c["recorded_chain"], name
        assert meta["control"]["linear_vs_recorded"][name] == {
            "tip_equal": True,
            "chain_equal": True,
        }


def test_control_both_live_databases_and_the_served_bytes(meta: dict, forks: dict) -> None:
    live = meta["control"]["live"]
    assert live["node2_db_selects_node1_tip"] is True
    assert forks["node2_db"]["hashes_equal_node1"] is True
    assert live["served_bytes_equal_disk"] is True
    assert live["served_blocks_on_disk"] > 0
    assert forks["served_vs_disk"]["differ"] == []


def test_control_the_live_heal_is_the_oracles_selection(meta: dict, forks: dict) -> None:
    """Where the split forks differ in length, the oracle agrees with the live heal.

    Both live nodes healed to the longer fork, and the oracle's ChainDB given
    both forks, in either order, selects it.
    """
    rounds = meta["control"]["live"]["rounds"]
    assert [r["round"] for r in rounds] == [r["round"] for r in forks["rounds"]]
    forked = [r for r in rounds if r["forked"]]
    assert forked, "no round forked: the capture holds no competing chains"
    for r in rounds:
        if "longer" in r:
            assert r["agree"] is True, r
    # Every round of this capture forked into forks of different lengths, so the
    # control compares a selection in each (never vacuous).
    assert [("longer" in r) for r in rounds] == [True] * len(forks["rounds"]) == [True] * 3


def test_the_live_controls_recompute_from_the_frozen_files(
    outcomes: list[ScenarioOutcome], meta: dict
) -> None:
    """The meta's ``control.live`` is what the frozen forks and outcomes give (no oracle)."""
    assert live_control(outcomes, LIVE) == meta["control"]["live"]


def test_control_the_live_heal_from_the_frozen_record(
    by_id: dict[str, ScenarioOutcome], fixture: tuple[dict[str, ForkBlock], dict], forks: dict
) -> None:
    """The heal control, recomputed from the frozen files instead of the meta's booleans.

    In each round: the oracle's ``pair`` outcome, in both orders, is the
    longer split fork's tip; the tip both live nodes selected when they healed
    is on node 1's final chain and extends that fork's tip; the shorter fork's
    tip is not on it.
    """
    _, chains = fixture
    final = chains["final"]["hashes"]
    for rd in forks["rounds"]:
        a, b = rd["chains"]["n1"], rd["chains"]["n2"]
        ta, tb = rd["split_tips"]["n1"], rd["split_tips"]["n2"]
        assert rd["forked"] and a != b and ta[2] != tb[2], rd["round"]
        longer, shorter = (ta, tb) if ta[2] > tb[2] else (tb, ta)
        for x, y in ((a, b), (b, a)):
            assert list(by_id[f"pair/{x}/{y}"].final.tip) == longer, (rd["round"], x, y)
        healed = rd["healed_tip"]
        assert final[healed[2]] == healed[1], rd["round"]
        assert healed[2] >= longer[2] and final[longer[2]] == longer[1], rd["round"]
        assert shorter[1] not in final, rd["round"]
        assert rd["healed_extends"] == ["n1" if longer is ta else "n2"], rd["round"]


def _mutated_live(tmp_path: Path, change: Callable[[dict], None]) -> Path:
    """A copy of the live fixture's ``forks.json`` and ``chains.json`` with ``change`` applied."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    for n in ("forks.json", "chains.json"):
        (tmp_path / n).write_bytes((LIVE / n).read_bytes())
    forks = json.loads((tmp_path / "forks.json").read_text())
    change(forks)
    (tmp_path / "forks.json").write_text(json.dumps(forks))
    return tmp_path


def test_the_live_controls_catch_a_mutant(outcomes: list[ScenarioOutcome], tmp_path: Path) -> None:
    """Mutants: each live control fails when its live side says something else.

    A heal to the shorter fork, a split whose longer fork is the other one
    (the oracle's ``pair`` tips then differ from it), node 2's ChainDB on
    another tip, and a served block with other bytes.
    """

    def heal_to_shorter(f: dict) -> None:
        r = f["rounds"][0]
        r["healed_extends"] = ["n1" if r["healed_extends"] == ["n2"] else "n2"]

    def swap_lengths(f: dict) -> None:
        t = f["rounds"][1]["split_tips"]
        t["n1"][2], t["n2"][2] = t["n2"][2], t["n1"][2]

    def node2_elsewhere(f: dict) -> None:
        f["node2_db"]["tip"] = f["rounds"][2]["split_tips"]["n2"]

    def served_differ(f: dict) -> None:
        f["served_vs_disk"]["differ"] = [f["node2_db"]["tip"][1]]

    for i, change in enumerate((heal_to_shorter, swap_lengths)):
        live = live_control(outcomes, _mutated_live(tmp_path / f"m{i}", change))
        assert [r.get("agree") for r in live["rounds"]].count(False) == 1, change.__name__
    d = _mutated_live(tmp_path / "n2", node2_elsewhere)
    assert live_control(outcomes, d)["node2_db_selects_node1_tip"] is False
    d = _mutated_live(tmp_path / "served", served_differ)
    assert live_control(outcomes, d)["served_bytes_equal_disk"] is False


def test_control_restart_selects_the_same_tip(outcomes: list[ScenarioOutcome], meta: dict) -> None:
    """As part b's control: a restart may pick the other tip only between equal-length forks."""
    differ = [o for o in outcomes if o.reopen.tip != o.final.tip]
    assert sorted(o.scenario.sid for o in differ) == meta["control"]["restart_tip_differs"]
    for o in differ:
        assert o.reopen.tip[2] == o.final.tip[2], o.scenario.sid  # same length
        assert o.scenario.kind in ("tie", "invalid_body"), o.scenario.sid
    assert meta["control"]["restart_tip"] == {
        k: v
        for k, v in (("other_tip", len(differ)), ("same_tip", len(outcomes) - len(differ)))
        if v
    }


# ---------------------------------------------------------------------------
# Haskell behaviour
# ---------------------------------------------------------------------------


def test_haskell_linear_extends_the_tip(outcomes: list[ScenarioOutcome]) -> None:
    for o in _kind(outcomes, "linear"):
        for st, h in zip(o.scenario.steps, o.steps, strict=True):
            assert h.tip[1] == st.block and h.written and h.valid, o.scenario.sid
            assert "AddedToCurrentChain" in h.events, o.scenario.sid


def test_haskell_reverse_waits_for_the_predecessor(outcomes: list[ScenarioOutcome]) -> None:
    for o in _kind(outcomes, "reverse"):
        assert all(h.tip == GENESIS for h in o.steps[:-1]), o.scenario.sid
        assert o.steps[-1].tip == o.final.tip, o.scenario.sid
        assert o.final.tip[1] == o.scenario.steps[0].block


def test_haskell_duplicates_change_nothing(outcomes: list[ScenarioOutcome]) -> None:
    for o in _kind(outcomes, "duplicate"):
        for h in o.steps:
            assert h.tip == o.setup_tip, o.scenario.sid
            assert h.events in (
                ("IgnoreBlockOlderThanImmTip",),
                ("IgnoreBlockAlreadyInVolatileDB",),
            ), o.scenario.sid
            assert h.written == (h.events == ("IgnoreBlockAlreadyInVolatileDB",))


def test_haskell_tie_keeps_the_incumbent_but_for_the_tiebreaker(
    outcomes: list[ScenarioOutcome],
) -> None:
    """As part b: an equal-length fork wins only by the Praos tiebreaker."""
    switched = 0
    for o in _kind(outcomes, "tie"):
        assert o.final.tip in (o.setup_tip, o.steps[-1].tip), o.scenario.sid
        if o.final.tip != o.setup_tip:
            switched += 1
            assert o.final.tip[1] == o.scenario.steps[-1].block
            assert o.final.tip[2] == o.setup_tip[2]
            assert "SwitchedToAFork" in o.steps[-1].events
    assert 0 < switched < len(_kind(outcomes, "tie"))


def test_haskell_interleaved_selects_the_live_final_chain(
    by_id: dict[str, ScenarioOutcome], fixture: tuple[dict[str, ForkBlock], dict]
) -> None:
    """Every fork's blocks together: Haskell selects the longest, node 1's final chain."""
    _, chains = fixture
    for sid in ("interleaved", "interleaved_reverse"):
        assert list(by_id[sid].final.tip) == chains["final"]["recorded_tip"], sid


def test_haskell_invalid_body_blocks_its_hash(outcomes: list[ScenarioOutcome]) -> None:
    """As part b: the indefinite-length body is a ledger error and its genuine block is ignored."""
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


def test_haskell_pair_longer_fork_within_k(
    outcomes: list[ScenarioOutcome], fixture: tuple[dict[str, ForkBlock], dict], meta: dict
) -> None:
    _, chains = fixture
    for o in _kind(outcomes, "pair"):
        x, y = o.scenario.sid.split("/")[1:3]
        cx, cy = chains[x]["hashes"], chains[y]["hashes"]
        fp = next(
            i for i, (a, b) in enumerate(zip(cx + [None], cy + [None], strict=False)) if a != b
        )
        switch = len(cy) > len(cx) and len(cx) - fp <= meta["k"]
        if len(cy) == len(cx):
            assert o.final.tip[1] in (cx[-1], cy[-1]), o.scenario.sid  # the tiebreaker
        else:
            assert o.final.tip[1] == (cy[-1] if switch else cx[-1]), o.scenario.sid


def test_haskell_same_hash_invalid_blocks(outcomes: list[ScenarioOutcome]) -> None:
    """invalid_first and body_swap: the body-mutated block is a ledger error.

    The chain stops before it: the genuine block of that hash is then ignored.
    """
    for kind in ("invalid_first", "body_swap"):
        for o in _kind(outcomes, kind):
            bad = o.scenario.steps[0]
            assert bad.mutation is not None
            assert (bad.mutation == "body_indefinite") == (kind == "invalid_first")
            assert (bad.mutation.startswith(BODY_FROM)) == (kind == "body_swap")
            assert dict(o.final.invalid) == {bad.block: LEDGER_ERR}, o.scenario.sid
            assert o.final.tip == o.setup_tip, o.scenario.sid
            assert o.steps[1].events in (
                ("IgnoreBlockAlreadyInVolatileDB",),
                ("IgnoreBlockOlderThanImmTip",),
            ), o.scenario.sid


def test_haskell_invalid_kes_then_genuine(
    outcomes: list[ScenarioOutcome], by_id: dict[str, ScenarioOutcome]
) -> None:
    marked = 0
    for o in _kind(outcomes, "invalid_kes"):
        x, y = o.scenario.sid.split("/")[1:3]
        assert o.final.tip == by_id[f"pair/{x}/{y}"].final.tip, o.scenario.sid
        for _, path in o.final.invalid:
            marked += 1
            assert path == HEADER_ERR
    assert marked


# ---------------------------------------------------------------------------
# vibe
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_vibe_chain_sink(
    outcomes: list[ScenarioOutcome], fixture: tuple[dict[str, ForkBlock], dict], kind: str
) -> None:
    """The node's ChainDB (``openChainDB``, the real Conway era ledger) selects Haskell's tip
    after every block and ends with Haskell's invalid set (stops at the first difference).
    """
    blocks, _ = fixture
    for o in _kind(outcomes, kind):
        sink = ChainSelSink(config=LIVE / "env/configuration.yaml")
        try:
            diff = run_vibe(sink, o, blocks)
            invalid = sink.invalid_paths()
        finally:
            sink.close()
        assert diff is None, diff
        want = dict(o.final.invalid)
        assert invalid == want, f"{o.scenario.sid}: vibe invalid {invalid}, Haskell {want}"


@pytest.mark.parametrize("kind", KINDS)
def test_vibe_chainsel_library_sink(
    outcomes: list[ScenarioOutcome], fixture: tuple[dict[str, ForkBlock], dict], kind: str
) -> None:
    """Module 6.6a's ChainSel port: Haskell's tip after every block, and Haskell's invalid set."""
    blocks, _ = fixture
    for o in _kind(outcomes, kind):
        sink = ChainSelLibrarySink(LIVE / "env/configuration.yaml")
        try:
            diff = run_vibe(sink, o, blocks)
            invalid = sink.invalid_paths()
        finally:
            sink.close()
        assert diff is None, diff
        want = dict(o.final.invalid)
        assert invalid == want, f"{o.scenario.sid}: vibe invalid {invalid}, Haskell {want}"


def test_vibe_chainsel_library_ledger_is_haskells(
    fixture: tuple[dict[str, ForkBlock], dict],
) -> None:
    """The library's ledger half is the real Conway ledger, from genesis (M7.0.11d, CDB-01).

    Node 1's final chain given block by block: after every block that node 1's
    ImmutableDB also holds (``block/devnet-live-chain``, 44 blocks, 20 with a
    transaction), the LedgerDB tip's ``ExtLedgerState`` and whole UTxO table
    have the digests the e5 ledger oracle froze for that block (Haskell's
    ``apply_block`` from db-analyser's snapshot, ``valid/N`` of
    ``live-chain-verdicts.jsonl``): the transactions the chain carries were
    applied by the same rules, and the selected chain's ledger is Haskell's.
    """
    blocks, chains = fixture
    want = {
        c.haskell.tip_hash: c.haskell
        for c in load_cases(BLOCK_VECTORS / "live-chain-verdicts.jsonl")
        if c.kind == "valid"
    }
    final = chains["final"]["hashes"]
    assert len(set(final) & set(want)) == 44
    sink = ChainSelLibrarySink(LIVE / "env/configuration.yaml")
    compared = with_txs = 0
    try:
        for h in final:
            b = blocks[h]
            sink.add_block(b.raw)
            assert sink.tip().point.hash == b.hash, h
            if h in want:
                st = sink.ledger_state()
                diff = compare_digests(want[h], ledger_digests(st))
                assert diff is None, f"block {b.block_no} ({h[:16]}): {diff}"
                compared += 1
                with_txs += b.raw[b.header_offset + b.header_size] != 0x80
    finally:
        sink.close()
    assert (compared, with_txs) == (44, 20)
