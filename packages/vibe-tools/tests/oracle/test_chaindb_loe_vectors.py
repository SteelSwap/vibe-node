"""The LoE recorder's mapping, controls and meta, against a stand-in oracle (Docker-free).

``vibe.tools.oracle.chaindb_loe_vectors`` records Haskell's LoE chain-selection
answers from the e8 image; these tests pin how it turns an LoE session's
answers into ``loe-scenarios.jsonl`` rows and its meta without the image. The
stand-in answers in the shape ``LedgerOracle.ChainDB`` writes for an LoE
session (``stateJson``'s tip and ``invalid``, ``loe_debug`` by hashes) and
keeps, beside each wire answer, the typed answer it means; nothing here is
evidence about Haskell.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.conformance.chainsel_diff import (
    LOE_KINDS,
    LOE_SPEC_DISABLED,
    Codec,
    ForkBlock,
    HaskellLoEAnswer,
    LoECodec,
    LoEDebug,
    LoEScenario,
    LoEScenarioOutcome,
    LoESpec,
    fork_block,
    load_fixture,
    loe_steps_sha256,
)
from vibe.tools.oracle import chaindb_loe_vectors as rec
from vibe.tools.oracle import chaindb_vectors
from vibe.tools.oracle.ledger import PINNED_IMAGES, LedgerOracleError

FORKS = chaindb_vectors.FORKS
ALL_OPS = ["chaindb_open", "chaindb_add_block", "chaindb_tip", "chaindb_close", *rec.LOE_OPS]


class FakeLoEOracle:
    """Answers LoE session ops like the e8 source's shapes, with made-up chain selection.

    The tip follows the frozen blocks given; a block that is not a frozen one
    (a flipped KES signature) becomes invalid with a four-constructor error
    path; every add traces one ``ChainSelectionLoEDebug`` of the current LoE.
    ``expected`` holds the typed answer each wire answer means.
    """

    image_id = PINNED_IMAGES[0].config_digest

    def __init__(
        self,
        blocks: Mapping[str, ForkBlock],
        *,
        ops: Sequence[str] = ALL_OPS,
        fail_on: str | None = None,
    ) -> None:
        self.by_raw = {b.raw: b for b in blocks.values()}
        self.ops = list(ops)
        self.fail_on = fail_on
        self.requests: list[tuple[str, Any]] = []
        self.expected: list[HaskellLoEAnswer] = []
        self.closed = False
        self._reset()

    def _reset(self) -> None:
        self.tip: tuple[Any, Any, Any] = (None, None, None)
        self.invalid: list[tuple[str, tuple[str, ...]]] = []
        self.loe: Any = None
        self.debug: list[dict[str, Any]] = []

    def version(self) -> dict[str, Any]:
        return {"ops": self.ops, "target": "cardano-node 11.2.4"}

    def close(self) -> None:
        self.closed = True

    def _answer(self, extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
        a = {
            "ok": True,
            "tip_slot": self.tip[0],
            "tip_hash": self.tip[1],
            "tip_block_no": self.tip[2],
            "anchor": None,
            "chain": [],
            "invalid": [
                {"slot": 0, "hash": h, "err_path": [*p, "Deeper"], "err_text": "..."}
                for h, p in self.invalid
            ],
            "events": [],
            "loe_debug": self.debug,
            **(extra or {}),
        }
        self.expected.append(
            HaskellLoEAnswer(
                self.tip,
                tuple(self.invalid),
                tuple(
                    LoEDebug(
                        (d["cur"][0], d["cur"][1]),
                        LOE_SPEC_DISABLED
                        if d["loe"] is None
                        else LoESpec(True, d["loe"]["anchor"], tuple(d["loe"]["blocks"])),
                    )
                    for d in self.debug
                ),
            )
        )
        self.debug = []
        return a

    def _maybe_fail(self, op: str) -> None:
        if op == self.fail_on:
            raise LedgerOracleError(
                "oracle rejected the request: the chain selection runner died: boom"
            )

    def chaindb_open(self, config: str, from_db: str | None = None, *, loe: bool = False):
        self.requests.append(("open", {"config": config, "loe": loe}))
        self._reset()
        return {"ok": True, "session": 7, "k": 5, "loe": True, "loe_debug": []}

    def chaindb_add_block(self, session: int, block: bytes) -> dict[str, Any]:
        self.requests.append(("add", session))
        b = self.by_raw.get(block)
        if b is None:
            raw = fork_block(block, 0, 0)
            self.invalid.append((raw.hash.hex(), ("ExtValidationErrorHeader", "A", "B")))
        else:
            self.tip = (b.slot, b.hash.hex(), b.block_no)
        self.debug.append({"cur": [None, self.tip[1]], "loe": self.loe})
        return self._answer({"given": True})

    def chaindb_set_loe(
        self, session: int, *, enabled: bool, anchor: bytes | None = None, blocks=()
    ) -> dict[str, Any]:
        self.requests.append(("set_loe", enabled))
        self.loe = (
            {
                "anchor": None if anchor is None else self.by_raw[anchor].hash.hex(),
                "blocks": [self.by_raw[r].hash.hex() for r in blocks],
            }
            if enabled
            else None
        )
        return self._answer()

    def chaindb_trigger_reprocess(self, session: int) -> dict[str, Any]:
        self.requests.append(("trigger", session))
        self._maybe_fail("trigger")
        self.debug.append({"cur": [None, self.tip[1]], "loe": self.loe})
        return self._answer()

    def chaindb_restart(self, session: int) -> dict[str, Any]:
        self.requests.append(("restart", session))
        self._maybe_fail("restart")
        return self._answer()

    def chaindb_close(self, session: int) -> None:
        self.requests.append(("close", session))


@pytest.fixture(scope="module")
def fixture() -> tuple[dict[str, ForkBlock], dict]:
    return load_fixture(FORKS)


@pytest.fixture(scope="module")
def built() -> tuple[list, list[LoEScenario]]:
    return rec.scenarios(FORKS)


def _pick(loe: list[LoEScenario], *sids: str) -> list[str]:
    ids = {s.sid for s in loe}
    for sid in sids:
        assert sid in ids, sid
    return list(sids)


def test_rows_are_the_consumers_codec_of_the_answers(fixture, built) -> None:
    """Each op's wire answer becomes the row :meth:`LoECodec.outcome` writes for its typed answer."""
    blocks, _ = fixture
    base, loe = built
    sids = _pick(loe, "loe/genesis/linear/p2", "loe/behind/invalid_kes/p1/all/0")  # builder order
    fakes: list[FakeLoEOracle] = []

    def factory() -> FakeLoEOracle:
        fakes.append(FakeLoEOracle(blocks))
        return fakes[-1]

    run = rec.compute(FORKS, only=sids, oracle_factory=factory)
    assert not run.crashes and len(fakes) == 1 and fakes[0].closed
    assert [o.scenario.sid for o in run.outcomes] == sids
    assert run.k == 5 and run.image_id == FakeLoEOracle.image_id
    by_sid = {s.sid: s for s in base}
    lc = LoECodec(Codec(list(blocks), blocks))
    expected = iter(fakes[0].expected)
    want = []
    for o in run.outcomes:
        answers = tuple(next(expected) for _ in o.scenario.ops)
        sc = o.scenario
        want.append(
            json.dumps(
                lc.outcome(
                    LoEScenarioOutcome(sc, answers, loe_steps_sha256(sc, blocks)),
                    by_sid[sc.base],
                ),
                sort_keys=True,
            )
            + "\n"
        )
    text = rec.render(run.outcomes, FORKS)
    assert text == "".join(want)
    # The rows read back as the same outcomes, and the flipped block's hash is a step reference.
    rows = [json.loads(line) for line in text.splitlines()]
    assert [lc.outcome_of(r) for r in rows] == run.outcomes
    kes = rows[1]["haskell"][-1]["invalid"]
    assert kes and isinstance(kes[0][0], list) and kes[0][0][1] == "kes_flip"
    assert kes[0][1] == ["ExtValidationErrorHeader", "A", "B"]  # the first three constructors
    # One session per scenario, one request per op, each closed.
    reqs = fakes[0].requests
    assert [r for r, _ in reqs].count("open") == 2 == [r for r, _ in reqs].count("close")
    assert all(a["loe"] is True for r, a in reqs if r == "open")


def test_a_failed_session_is_reported_and_the_run_goes_on(fixture, built) -> None:
    blocks, _ = fixture
    _, loe = built
    sids = _pick(loe, "loe/common/linear/p1", "loe/common/linear/p2")
    made: list[FakeLoEOracle] = []

    def factory() -> FakeLoEOracle:
        made.append(FakeLoEOracle(blocks, fail_on="restart" if not made else None))
        return made[-1]

    run = rec.compute(FORKS, only=sids, oracle_factory=factory)
    assert list(run.crashes) == ["loe/common/linear/p1"]
    assert "runner died" in run.crashes["loe/common/linear/p1"]
    assert [o.scenario.sid for o in run.outcomes] == ["loe/common/linear/p2"]
    assert len(made) == 2 and all(f.closed for f in made)
    assert ("close", 7) in made[0].requests  # the failed session is closed too


def test_an_image_without_the_loe_ops_names_the_missing_arm64_pin(fixture) -> None:
    blocks, _ = fixture
    with pytest.raises(LedgerOracleError, match="no arm64 e8 pin"):
        rec.compute(
            FORKS,
            only=["loe/genesis/linear/p2"],
            oracle_factory=lambda: FakeLoEOracle(blocks, ops=ALL_OPS[:4]),
        )


def _outcome(sc: LoEScenario, tips: Sequence[Any]) -> LoEScenarioOutcome:
    return LoEScenarioOutcome(sc, tuple(HaskellLoEAnswer(t, (), ()) for t in tips))


def test_controls_count_agreement_and_disagreement(fixture, built) -> None:
    blocks, _ = fixture
    _, loe = built
    base = rec.base_outcomes(FORKS)
    by_sid = {s.sid: s for s in loe}
    common = by_sid["loe/common/linear/p2"]
    b = base["linear/p2"]
    adds = iter(h.tip for h in b.steps)
    good = [next(adds) if op.op == "add" else b.final.tip for op in common.ops]
    genesis = by_sid["loe/genesis/linear/p2"]
    chain = [h for h in b.final.chain]  # the last k headers; any frozen tips will do
    low = (blocks[chain[0]].slot, chain[0], blocks[chain[0]].block_no)
    assert low[2] is not None and low[2] > 4  # a tip past block k - 1
    genesis_bad = [low if op.op == "add" else (None, None, None) for op in genesis.ops]
    genesis_ok = [(None, None, None) for _ in genesis.ops]
    ctl = rec.control([_outcome(common, good), _outcome(genesis, genesis_ok)], base, 5)
    assert ctl["common_linear_adds"] == {"equal": 1}
    assert ctl["genesis_before_restart"] == {"within_k": 1}
    assert ctl["final_vs_base"] == {"other_tip": 1, "same_tip": 1}
    assert rec.control_failures(ctl) == []
    bad = list(good)
    bad[1] = (None, None, None)
    ctl = rec.control([_outcome(common, bad), _outcome(genesis, genesis_bad)], base, 5)
    assert ctl["common_linear_adds_differ"] == ["loe/common/linear/p2"]
    assert ctl["genesis_before_restart_exceeds"] == ["loe/genesis/linear/p2"]
    assert rec.control_failures(ctl) == ["common_linear_adds", "genesis_before_restart"]


def test_meta_records_the_pin_counts_and_hashes(fixture, built) -> None:
    blocks, _ = fixture
    _, loe = built
    picked = [s for s in loe if s.base == "linear/p2"]
    assert [s.loe_kind for s in picked] == list(LOE_KINDS)
    run = rec.Run(
        outcomes=[_outcome(s, [(None, None, None)] * len(s.ops)) for s in picked],
        k=5,
        image_id=PINNED_IMAGES[-1].manifest_digest,
        target="cardano-node 11.2.4",
    )
    text = rec.render(run.outcomes, FORKS)
    ctl = rec.control(run.outcomes, rec.base_outcomes(FORKS), 5)
    m = rec.meta(run, text, ctl, FORKS)
    assert m["oracle"] == {
        "image_id": PINNED_IMAGES[-1].manifest_digest,
        "target": "cardano-node 11.2.4",
        # e8's base (build_e8.sh), the deps image genesis-traces is pinned on.
        "base_deps_image_id": (
            "sha256:414a83719408ee94749e869bd8e2edb9ffd9ca98a10aca147c995b9e52423592"
        ),
    }
    assert m["fixture"] == "devnet-conway-forks"
    assert m["fixture_sha256"] == chaindb_vectors.fixture_hashes(FORKS)
    assert m["k"] == 5 and m["scenarios"] == 4
    assert m["ops"] == sum(len(s.ops) for s in picked)
    assert m["counts"] == {"loe_kind": dict.fromkeys(sorted(LOE_KINDS), 1), "kind": {"linear": 4}}
    assert m["scenarios_sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert m["control"] == ctl
    assert m["covers"] == sorted(f"devnet-conway-forks/{n}" for n in m["fixture_sha256"])
    with pytest.raises(LedgerOracleError, match="not a pinned build"):
        rec.meta(rec.Run(run.outcomes, k=5, image_id="sha256:unpinned"), text, ctl, FORKS)


def test_the_fixture_has_no_byron_slot_and_one_shelley_slot_length() -> None:
    """``loeSlotTime``'s justification (LedgerOracle.ChainDB): every era after Byron starts at
    epoch 0, so the Byron era holds no slot, and the Shelley-based eras' slot length is one value.
    """
    env = FORKS / "env"
    cfg = (env / "configuration.yaml").read_text()
    forks = dict(re.findall(r'"Test(\w+)HardForkAtEpoch":\s*(\d+)', cfg))
    assert set(forks) == {"Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway"}
    assert set(forks.values()) == {"0"}
    shelley = json.loads((env / "shelley-genesis.json").read_text())
    assert shelley["slotLength"] == 0.1


def test_the_recorder_writes_where_the_consumer_reads() -> None:
    consumer = Path(__file__).resolve().parents[4] / (
        "tests/conformance/differential/chainsel/test_chainsel_loe_differential.py"
    )
    assert "vectors/chaindb/loe-scenarios.jsonl" in consumer.read_text()
    assert rec.LOE_SCENARIOS == chaindb_vectors.VECTORS / "loe-scenarios.jsonl"


def test_probe_answers_whether_the_image_has_the_loe_ops(fixture, capsys) -> None:
    blocks, _ = fixture
    with_ops = FakeLoEOracle(blocks)
    assert rec.probe(lambda: with_ops) == 0 and with_ops.closed
    without = FakeLoEOracle(blocks, ops=ALL_OPS[:4])
    assert rec.probe(lambda: without) == rec.PROBE_LACKS_OPS == 3 and without.closed
    assert "no arm64 e8 pin" in capsys.readouterr().out


@pytest.mark.parametrize("controls_hold", [True, False])
def test_freeze_writes_nothing_when_a_control_fails(
    fixture, built, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, controls_hold: bool
) -> None:
    """``--freeze`` checks the controls before it writes, as it does for failed sessions."""
    _, loe = built
    sc = next(s for s in loe if s.sid == "loe/common/linear/p2")
    run = rec.Run(
        outcomes=[_outcome(sc, [(None, None, None)] * len(sc.ops))],
        k=5,
        image_id=PINNED_IMAGES[-1].manifest_digest,
        target="cardano-node 11.2.4",
    )
    ctl = rec.control(run.outcomes, rec.base_outcomes(FORKS), 5)
    if controls_hold:
        ctl = {**ctl, "common_linear_adds_differ": [], "genesis_before_restart_exceeds": []}
    else:
        assert rec.control_failures(ctl) == ["common_linear_adds"]
    monkeypatch.setattr(rec, "compute", lambda only=(): run)
    monkeypatch.setattr(rec, "control", lambda *_: ctl)
    monkeypatch.setattr(rec, "VECTORS", tmp_path)
    monkeypatch.setattr(rec, "LOE_SCENARIOS", tmp_path / "loe-scenarios.jsonl")
    monkeypatch.setattr(rec, "LOE_META", tmp_path / "loe-scenarios.meta.json")
    monkeypatch.setattr(rec, "REPO", tmp_path)
    assert rec.main(["--freeze"]) == (0 if controls_hold else 1)
    written = sorted(p.name for p in tmp_path.iterdir())
    assert written == (["loe-scenarios.jsonl", "loe-scenarios.meta.json"] if controls_hold else [])
