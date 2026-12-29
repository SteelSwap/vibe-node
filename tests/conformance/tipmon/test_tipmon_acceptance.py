"""The frozen M7.0.7b acceptance pass, re-judged, and mutants of its control (VNODE-643).

Docker-free. ``infra/devnet/results/m7.0.7b/`` holds the followed rounds of
the smoke and of run 2 (``*.samples.jsonl.gz``). Replaying them with
``tipmon replay``'s code over each phase window (``*.events.json``) must give
the committed phase summaries, so the numbers in the README and the status
file come from the records and not from the run's report.

The control check is ``tipmon-check.sh``'s own acceptance code, taken from
the script, run on summaries of mutated run-2 control rounds: a check that
passed whatever it was given would be worthless. A fork of haskell-node-2
that some rounds see as divergence passes under the 30 s proven-fork bar
(Elder, 2026-12-24) and fails over it, and a head whose header the monitor
never received (no proof of two chains) fails at once.
"""

from __future__ import annotations

import copy
import gzip
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from vibe.tools.oracle.tipmon import Horizon, NodeSpec, Round, read_rounds, replay

REPO = Path(__file__).resolve().parents[3]
RESULTS = REPO / "infra" / "devnet" / "results" / "m7.0.7b"
CHECK = REPO / "infra" / "devnet" / "scripts" / "tipmon-check.sh"
NODES = [
    NodeSpec.parse(f"{name}={kind}:n2n:tipmon-{name}:3001")
    for name, kind in (
        ("haskell-node-1", "haskell"),
        ("haskell-node-2", "haskell"),
        ("vibe-uv-standin", "vibe"),
    )
]


def _json(name: str) -> dict:
    return json.loads((RESULTS / name).read_text())


def _rounds(run: str) -> list[Round]:
    with gzip.open(RESULTS / f"{run}.samples.jsonl.gz", "rt") as fh:
        return read_rounds(fh.read().splitlines())


def _horizon(summary: str) -> Horizon:
    """The genesis numbers the run's summary recorded (the genesis itself is not frozen)."""
    return Horizon(**_json(summary)["watchdog"]["horizon"])


# summary file -> (samples run, events file, from-event, to-event)
PHASES = {
    "smoke-control": ("smoke", "control.start", "control.end"),
    "smoke-stop-vibe": ("smoke", "stop-vibe.start", "stop-vibe.end"),
    "run2-control": ("run2", "control.start", "control.end"),
    "run2-stop-vibe": ("run2", "stop-vibe.start", "stop-vibe.end"),
    "run2-freeze": ("run2", "freeze.start", "freeze.end"),
    "run2-partition": ("run2-partition", "partition.start", "partition.end"),
    "run2-partition-heal": ("run2-partition", "partition-heal", "partition.end"),
}


def _window(run: str, a: str, b: str) -> tuple[float, float]:
    e = _json(f"{run}.events.json")
    if a == "partition-heal":  # tipmon-check.sh's window(): the second half of the recovery
        return (e["partition.reconnected"] + e[b]) / 2, e[b]
    return e[a], e[b]


def test_meta_names_every_frozen_file():
    meta = _json("meta.json")
    files = {p.name for p in RESULTS.iterdir()} - {"README.md", "meta.json"}
    assert sorted(files) == sorted(meta["covers"])
    assert meta["commit"] == "738b57708574eb14c6beb5326200d6aa0ab2e0e0"
    assert meta["image_id"].startswith("sha256:") and len(meta["image_id"]) == 71
    assert all("sha256:" in v for v in meta["vibe_images"].values())


@pytest.mark.parametrize("name", sorted(PHASES))
def test_the_frozen_rounds_replay_to_the_committed_summary(name):
    run, a, b = PHASES[name]
    since, until = _window(run, a, b)
    got = replay(
        _rounds(run), NODES, horizon=_horizon(f"{name}.summary.json"), since=since, until=until
    )
    want = _json(f"{name}.summary.json")
    for d in (got, want):
        d.pop("tool", None)
    assert json.loads(json.dumps(got, sort_keys=True)) == want


def _acceptance(tmp_path: Path, rounds: list[Round], phase: str = "control") -> dict:
    """``tipmon-check.sh``'s acceptance code, run on a replay of ``rounds`` over run 2's phase."""
    src = re.search(
        r"SHORT_FORK_SECONDS=\S+ python3 - \"\$OUT\" \"\$@\" <<'EOF'[^\n]*\n(.*?)\nEOF\n",
        CHECK.read_text(),
        re.S,
    )
    assert src, "tipmon-check.sh's acceptance block moved"
    since, until = _window("run2", f"{phase}.start", f"{phase}.end")
    summary = replay(rounds, NODES, since=since, until=until)
    (tmp_path / f"phase-{phase}.summary.json").write_text(json.dumps(summary))
    subprocess.run(
        [sys.executable, "-c", src.group(1), str(tmp_path), phase],
        check=True,
        capture_output=True,
        env={**os.environ, "SHORT_FORK_SECONDS": "30"},
    )
    return json.loads((tmp_path / "acceptance.json").read_text())


def _fork(rounds: list[Round], node: str, n: int, *, header: bool = True, same_slot: bool = False):
    """``node``'s head replaced, for ``n`` rounds of the control, by a sibling of its real head.

    The sibling has the real head's parent and block number (two blocks at one
    height). With ``header`` the monitor received the sibling's header, so the
    fork is proven; without it the head is a block it never saw.
    """
    rows = [json.loads(r.to_json()) for r in rounds]
    prev = {h[0]: h[3] for r in rows for h in r.get("headers", [])}
    e = _json("run2.events.json")
    first = next(i for i, r in enumerate(rows) if r["ts"] >= e["control.start"]) + 3000
    out = copy.deepcopy(rows)
    for i in range(first, first + n):
        t = out[i]["nodes"][node]
        fake = f"0x{i:064x}"
        slot = t["slot"] if same_slot else t["slot"] + 1
        if header:
            out[i]["headers"] = [*out[i]["headers"], [fake, slot, t["block"], prev[t["hash"]]]]
        t["hash"], t["slot"] = fake, slot
    return read_rounds(json.dumps(r) for r in out)


@pytest.fixture(scope="module")
def run2() -> list[Round]:
    return _rounds("run2")


def test_the_committed_control_acceptance_is_what_the_check_gives(tmp_path, run2):
    got = _acceptance(tmp_path, run2)
    want = _json("run2.acceptance.json")
    assert got["control"] == want["control"]
    assert got["short-fork/control"] == want["short-fork/control"]
    assert got["control"]["ok"] is True and got["control"]["strict"] is True


def test_a_proven_fork_under_30_s_passes_the_control_but_not_strict(tmp_path, run2):
    acc = _acceptance(tmp_path, _fork(run2, "haskell-node-2", 20))["control"]
    assert acc["ok"] is True and acc["strict"] is False
    assert acc["control"]["diverged_evidence"] == {"fork": 20}
    assert 0 < acc["longest_span_s"] <= 30


def test_a_same_slot_fork_is_proven_divergence(tmp_path, run2):
    acc = _acceptance(tmp_path, _fork(run2, "haskell-node-2", 5, same_slot=True))
    assert acc["control"]["ok"] is True and acc["control"]["strict"] is False
    assert acc["control"]["control"]["diverged_evidence"] == {"same_slot": 5}
    assert acc["short-fork/control"]["proven_diverged_rounds"] == 5
    assert acc["short-fork/control"]["ok"] is True


def test_a_proven_fork_over_30_s_fails_the_control(tmp_path, run2):
    acc = _acceptance(tmp_path, _fork(run2, "haskell-node-2", 40))["control"]
    assert acc["ok"] is False and acc["longest_span_s"] > 30
    assert acc["false_divergence_rounds"] == 0


def test_an_unproven_divergence_fails_the_control(tmp_path, run2):
    acc = _acceptance(tmp_path, _fork(run2, "haskell-node-2", 3, header=False))["control"]
    assert acc["ok"] is False
    assert acc["false_divergence_rounds"] == 3
    assert acc["control"]["diverged_evidence"] == {"unknown": 3}


def test_the_control_check_does_not_judge_vibe(tmp_path, run2):
    """A vibe fork of 10 minutes leaves the control ok: criterion 7 is vibe's own class.

    The acceptance pass therefore reads vibe's score from ``vibe`` (7,199/7,199
    in run 2), not from ``ok``; this mutant shows where a vibe divergence lands.
    """
    acc = _acceptance(tmp_path, _fork(run2, "vibe-uv-standin", 600))["control"]
    assert acc["ok"] is True and acc["strict"] is True
    assert acc["vibe"]["agreed"] == acc["vibe"]["rounds"] - 600
    assert acc["vibe"]["failures"] == {"diverged": 600}
