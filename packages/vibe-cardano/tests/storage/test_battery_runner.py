"""The devnet battery runner (``vibe.tools.devnet.battery``), checked without Docker.

``infra/devnet/scripts/battery.sh`` runs a manifest of steps on one devnet
through ``devnet-run``. Here: the manifest checks, the env guard against
``/env/devnet.json`` and the Shelley genesis KES knobs, the verdict of a step
from its exit code and ``summary.json``, the battery exit code, the voiding
rules, and one runner pass over real step processes with the docker calls
replaced by a fake container table.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from vibe.tools.devnet import battery
from vibe.tools.devnet.battery import (
    ManifestError,
    StallWatch,
    battery_exit,
    combine,
    env_mismatch,
    load_manifest,
    newly_down,
    pre_void,
    quiet_change,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
SMOKE = REPO / "infra/devnet/batteries/smoke.toml"
DEVNET = {
    "profile": "conway",
    "testnet_magic": 42,
    "epoch_length": 500,
    "slot_length": 0.1,
    "active_slots_coeff": 0.05,
    "security_param": 5,
    "genesis_protocol_version": {"major": 10, "minor": 0},
}
KES = {"slotsPerKESPeriod": 129600, "maxKESEvolutions": 60}

HEAD = '[battery]\nname = "t"\ncompose_files = ["infra/devnet/docker-compose.yml"]\n'


def step(name: str, kind: str = "passive", **extra: str) -> str:
    lines = [
        "[[step]]",
        f'name = "{name}"',
        'run = "infra/devnet/scripts/battery_steps/tip.sh"',
        f'kind = "{kind}"',
    ]
    return "\n".join(lines + [f"{k} = {v}" for k, v in extra.items()]) + "\n"


def errors(text: str) -> str:
    with pytest.raises(ManifestError) as exc:
        load_manifest(text, REPO)
    return str(exc.value)


# ---- the manifest -----------------------------------------------------------


def test_smoke_manifest_plans_one_concurrent_group() -> None:
    plan = load_manifest(SMOKE.read_text(), REPO)
    assert [[s["dir"] for s in b] for b in plan["batches"]][:3] == [
        ["01-chain-at-20"],
        ["02-tip-node-1", "03-tip-node-2"],
        ["04-wants-f-one"],
    ]
    # [battery].requires is merged under each step's own.
    wants = {s["name"]: s["requires"] for s in plan["steps"]}["wants-f-one"]
    assert wants["f"] == 1 and wants["profile"] == "conway"
    assert plan["up"] == ["haskell-node-1", "haskell-node-2"] and plan["stall_s"] == 120


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (step("Bad_Name"), "name must match [a-z0-9-]+"),
        (step("a") + step("a"), "duplicate step name"),
        (step("a", group='"g"') + step("b", "destructive", group='"g"'), "mixes kinds"),
        (step("a", group='"g"') + step("b") + step("c", group='"g"'), "is split"),
        (step("a", "read-only", wipe_volumes='["relay"]'), "wipe_volumes is for destructive"),
        (step("a", requires="{ k = 5 }"), "unknown requires key 'k'"),
        (step("a", requires='{ f = "1" }'), "requires.f has the wrong type"),
        (step("a", kind2='"x"'), "unknown key 'kind2'"),
        (step("a", needles='["Traceback"]'), "needles need needle_services"),
        (step("a", "sideways"), "kind 'sideways'"),
        (step("a", timeout_s="0"), "timeout_s must be a positive number"),
        ("", "no [[step]]"),
    ],
)
def test_manifest_errors(body: str, expected: str) -> None:
    assert expected in errors(HEAD + body)


def test_manifest_battery_level_errors() -> None:
    text = '[battery]\nname = "t"\ncompose_files = []\nrequires = { kes = 1 }\nstal_s = 3\n'
    msg = errors(text + step("a"))
    assert "compose_files must be a non-empty list" in msg
    assert "unknown requires key 'kes'" in msg and "unknown key 'stal_s'" in msg


def test_manifest_run_must_be_under_infra_devnet() -> None:
    assert "under infra/devnet/" in errors(
        HEAD + step("a").replace("infra/devnet/scripts", "/bin")
    )
    missing = step("a").replace("tip.sh", "nope.sh")
    assert "does not exist" in errors(HEAD + missing)
    # An argv list is the operator's own command line.
    argv = step("a").replace(
        'run = "infra/devnet/scripts/battery_steps/tip.sh"', 'run = ["sh", "-c"]'
    )
    plan = load_manifest(HEAD + argv + 'args = ["x"]\n', REPO)
    assert plan["steps"][0]["argv"] == ["sh", "-c", "x"]


def test_manifest_not_toml() -> None:
    assert "not TOML" in errors("[battery\n")


# ---- the env guard ----------------------------------------------------------


def test_env_guard_match() -> None:
    req = {
        "profile": "conway",
        "f": 0.05,
        "slot_length": 0.1,
        "epoch_length": 500.0,
        "security_param": 5,
        "testnet_magic": 42,
        "slots_per_kes_period": 129600,
        "max_kes_evolutions": 60,
        "genesis_protocol_version": "10.0",
    }
    assert env_mismatch(req, DEVNET, KES) is None


def test_env_guard_mismatch_names_both_values() -> None:
    assert env_mismatch({"f": 1}, DEVNET, KES) == "env mismatch: f wants 1, /env has 0.05"
    two = env_mismatch(
        {"profile": "conway-experimental", "genesis_protocol_version": "9.0"}, DEVNET, KES
    )
    assert two == (
        "env mismatch: profile wants conway-experimental, /env has conway; "
        "genesis_protocol_version wants 9.0, /env has 10.0"
    )


def test_env_guard_missing_kes_knob_is_a_mismatch() -> None:
    got = env_mismatch({"slots_per_kes_period": 129600}, DEVNET, {"maxKESEvolutions": 60})
    assert got == "env mismatch: slots_per_kes_period wants 129600, /env has none"


# ---- verdicts ---------------------------------------------------------------


def s(verdict: str) -> dict:
    return {"verdict": verdict, "reason": "r"}


@pytest.mark.parametrize(
    ("code", "summary", "verdict"),
    [
        (0, s("pass"), "pass"),
        (1, s("fail"), "fail"),
        (2, s("void"), "void"),
        (0, s("fail"), "fail"),  # the worse one wins
        (1, s("pass"), "fail"),
        (0, s("void"), "void"),  # void stays void
        (2, s("pass"), "void"),
        (1, s("void"), "fail"),
        (3, s("pass"), "error"),  # any other exit code is an error
        (-15, s("pass"), "error"),
        (0, None, "error"),  # a missing summary is an error
        (0, {"verdict": "ok"}, "error"),
        (0, [], "error"),
    ],
)
def test_combine(code: int, summary: object, verdict: str) -> None:
    assert combine(code, summary)[0] == verdict


def test_combine_says_why_they_disagree_and_timeouts_are_errors() -> None:
    assert combine(1, s("pass")) == ("fail", "r (summary says pass, exit 1 says fail)")
    assert combine(0, s("pass"), timed_out=60) == ("error", "timeout after 60s")


@pytest.mark.parametrize(
    ("verdicts", "code"),
    [
        (["pass", "pass"], 0),
        (["pass", "void"], 2),
        (["void", "fail"], 1),
        (["pass", "error"], 1),
    ],
)
def test_battery_exit(verdicts: list[str], code: int) -> None:
    assert battery_exit(verdicts) == code


# ---- voiding ----------------------------------------------------------------


def c(cid: str, running: bool = True, started: str = "t0") -> dict:
    return {"id": cid, "running": running, "started_at": started, "image": "i", "image_id": "sha"}


def test_pre_void_order() -> None:
    st = {"needs_services": ["a", "b"]}
    assert pre_void(st, {"a", "b"}, {}, "env mismatch: x") == ("env mismatch: x", None)
    assert pre_void(st, {"a"}, {"b": "stop-b"}, None) == (
        "voided by stop-b: b broke there",
        "stop-b",
    )
    assert pre_void(st, {"a"}, {}, None) == ("needed service not running: b", None)
    assert pre_void(st, {"a", "b"}, {"c": "x"}, None) is None


def test_quiet_change() -> None:
    before = {"a": c("1"), "b": c("2")}
    assert quiet_change(before, dict(before), ["a"]) is None
    restarted = {"a": c("1", started="t1"), "b": c("2")}
    assert quiet_change(before, restarted, []) == "container restarted during a passive step: a"
    recreated = {"a": c("9"), "b": c("2")}
    assert "restarted" in quiet_change(before, recreated, [])
    started = {**before, "x": c("3")}
    assert quiet_change(before, started, []) == "container restarted during a passive step: x"
    stopped = {"a": c("1", running=False), "b": c("2")}
    assert quiet_change(before, stopped, ["a"]) == "needed service stopped during the step: a"
    assert newly_down(before, stopped) == ["a"]


def test_stall_watch() -> None:
    w = StallWatch(120, 0.0)
    assert not w.observe(5, 10.0)
    assert not w.observe(5, 129.0)
    assert w.observe(5, 131.0)  # no new block for 121 s
    assert not w.observe(6, 132.0)
    assert w.observe(None, 253.0)  # unknown is not progress
    w.reset(260.0)
    assert not w.observe(None, 300.0)


# ---- one runner pass, docker replaced ---------------------------------------


DRIVER = """#!/bin/sh
# $1: verdict to report, $2: exit code, $3: optional service to stop
if [ -n "$3" ]; then
  python3 -c 'import json,sys; p=sys.argv[1]; d=json.load(open(p)); d[sys.argv[2]]["running"]=False; json.dump(d,open(p,"w"))' "$STATE" "$3"
fi
printf '{"verdict": "%s", "reason": "driver"}' "$1" > "$DEVNET_LOG_DIR/summary.json"
printf '{"SOAK_START": "%s"}' "$STEP_START" > "$DEVNET_LOG_DIR/marks.json"
exit "$2"
"""


def test_runner_records_fail_void_and_voided_by(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    drv = root / "infra/devnet/d.sh"
    drv.parent.mkdir(parents=True)
    drv.write_text(DRIVER)
    drv.chmod(drv.stat().st_mode | stat.S_IXUSR)
    (root / "infra/devnet/c.yml").write_text("services: {}\n")
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"haskell-node-1": c("1"), "haskell-node-2": c("2")}))
    monkeypatch.setenv("STATE", str(state))
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "vibe-devnet-test")
    monkeypatch.setattr(battery, "snapshot", lambda _p: json.loads(state.read_text()))
    monkeypatch.setattr(battery, "tip_block", lambda _s, _m: None)
    monkeypatch.setattr(
        battery, "needle_counts", lambda st, *_: {v: {} for v in st["needle_services"]}
    )
    monkeypatch.setattr(
        battery, "images_of", lambda snap: {k: {"id": v["image_id"]} for k, v in snap.items()}
    )

    def fake_setup(self: battery.Runner) -> None:
        self.devnet, self.shelley = DEVNET, KES

    monkeypatch.setattr(battery.Runner, "setup", fake_setup)
    text = (
        '[battery]\nname = "t"\ncompose_files = ["infra/devnet/c.yml"]\n'
        'requires = { profile = "conway" }\n'
        + "".join(
            f'[[step]]\nname = "{n}"\nrun = "infra/devnet/d.sh"\nargs = {json.dumps(a)}\n'
            f'kind = "{k}"\nneeds_services = {json.dumps(ns)}\n{extra}\n'
            for n, a, k, ns, extra in [
                ("ok-1", ["pass", "0"], "passive", ["haskell-node-1"], 'group = "g"'),
                ("ok-2", ["pass", "0"], "read-only", ["haskell-node-2"], 'group = "g"'),
                ("wants-f", ["pass", "0"], "passive", [], "requires = { f = 1 }"),
                ("fails", ["fail", "1"], "read-only", [], ""),
                ("stop-2", ["pass", "0", "haskell-node-2"], "destructive", [], ""),
                ("needs-2", ["pass", "0"], "read-only", ["haskell-node-2"], ""),
                ("needs-1", ["pass", "0"], "read-only", ["haskell-node-1"], ""),
            ]
        )
    )
    out = tmp_path / "out"
    out.mkdir()
    code = battery.Runner(load_manifest(text, root), root, out).run()
    rows = {r["name"]: r for r in json.loads((out / "steps.json").read_text())}
    assert {n: r["verdict"] for n, r in rows.items()} == {
        "ok-1": "pass",
        "ok-2": "pass",
        "wants-f": "void",
        "fails": "fail",
        "stop-2": "pass",
        "needs-2": "void",
        "needs-1": "pass",
    }
    assert rows["wants-f"]["reason"] == "env mismatch: f wants 1, /env has 0.05"
    assert rows["needs-2"]["voided_by"] == "stop-2"
    assert rows["needs-2"]["reason"].startswith("voided by stop-2")
    assert rows["ok-1"]["started_utc"] == rows["ok-2"]["started_utc"]  # one concurrent group
    assert rows["ok-1"]["marks"]["SOAK_START"] == rows["ok-1"]["started_utc"]
    assert code == 1
    summary = json.loads((out / "battery.json").read_text())
    assert summary["exit"] == 1 and len(summary["steps"]) == 7
    rec = json.loads((out / "06-needs-2/record.json").read_text())
    assert rec["verdict"] == "void" and rec["env"]["profile"] == "conway"
    assert json.loads((out / "images.json").read_text())["start"]["images"]["haskell-node-1"]


def test_cli_check_refuses_a_bad_manifest_before_docker(tmp_path: Path) -> None:
    bad = tmp_path / "bad.toml"
    bad.write_text(HEAD + step("a") + step("a"))
    env = {
        **os.environ,
        "PYTHONPATH": str(REPO / "packages/vibe-tools/src"),
        "PATH": os.environ["PATH"],
    }
    r = subprocess.run(
        ["bash", str(REPO / "infra/devnet/scripts/battery.sh"), str(bad)],
        env={**env, "CHECK_ONLY": "1", "PYTHON": sys.executable},
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 2 and "duplicate step name" in r.stderr
