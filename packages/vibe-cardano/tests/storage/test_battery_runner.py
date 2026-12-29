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
import signal
import stat
import subprocess
import sys
import time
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
    assert [[s["dir"] for s in b] for b in plan["batches"]][:6] == [
        ["01-vibe-follows"],
        ["02-chain-at-20"],
        ["03-tip-node-1", "04-tip-node-2"],
        ["05-start-tipmon", "06-tip-beside-start"],
        ["07-restart-tipmon"],
        ["08-wants-f-one"],
    ]
    starts = {s["name"]: s["starts"] for s in plan["steps"]}
    assert starts["start-tipmon"] == starts["restart-tipmon"] == ["tipmon"]
    # [battery].requires is merged under each step's own.
    wants = {s["name"]: s["requires"] for s in plan["steps"]}["wants-f-one"]
    assert wants["f"] == 1 and wants["profile"] == "conway"
    assert plan["up"] == ["haskell-node-1", "haskell-node-2"] and plan["stall_s"] == 120


@pytest.mark.parametrize(
    "manifest",
    sorted((REPO / "infra/devnet/batteries").glob("*.toml")),
    ids=lambda p: p.name,
)
def test_every_shipped_manifest_loads(manifest: Path) -> None:
    """Every manifest in infra/devnet/batteries/ passes the runner's own check
    (the drivers it names exist and are executable), as `battery.sh` with
    CHECK_ONLY=1 would.
    """
    plan = load_manifest(manifest.read_text(), REPO)
    assert plan["name"] == manifest.stem and plan["steps"]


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
  python3 -c 'import json,os,sys; p=sys.argv[1]; d=json.load(open(p)); d[sys.argv[2]]["running"]=False; json.dump(d,open(p+".tmp","w")); os.replace(p+".tmp",p)' "$STATE" "$3"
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


# ---- the review's runner passes: concurrency, process trees, stall, starts ----

#: A driver whose behaviour comes from the step's env: $DO runs first (sh).
EVAL_DRIVER = """#!/bin/sh
# $1: verdict to report, $2: exit code
[ -z "$DO" ] || eval "$DO"
printf '{"verdict": "%s", "reason": "driver"}' "$1" > "$DEVNET_LOG_DIR/summary.json"
exit "$2"
"""

#: ``set.py SERVICE FIELD VALUE``: edit the fake container table (JSON value). The
#: table is written to a temp file and renamed into place, so the runner's poll never
#: reads it half-written (a loaded suite once read it empty: VNODE-774).
SET_PY = """import json, os, sys
p, svc, field, value = sys.argv[1:5]
d = json.load(open(p))
d.setdefault(svc, {"id": svc, "running": False, "started_at": "t0", "image": "i", "image_id": "sha"})
d[svc][field] = json.loads(value)
with open(p + ".tmp", "w") as fh:
    json.dump(d, fh)
os.replace(p + ".tmp", p)
"""


class Harness:
    """A runner over real step processes, the docker calls replaced by a JSON container table."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self.out = tmp_path / "root", tmp_path / "out"
        drv = self.root / "infra/devnet/e.sh"
        drv.parent.mkdir(parents=True)
        drv.write_text(EVAL_DRIVER)
        drv.chmod(drv.stat().st_mode | stat.S_IXUSR)
        (self.root / "infra/devnet/c.yml").write_text("services: {}\n")
        self.state = tmp_path / "state.json"
        self.state.write_text(json.dumps({"haskell-node-1": c("1"), "haskell-node-2": c("2")}))
        setpy = tmp_path / "set.py"
        setpy.write_text(SET_PY)
        self.set = f'"{sys.executable}" "{setpy}" "{self.state}"'
        self.tip = [0]  # the fake tip: advances on every poll unless frozen
        self.frozen = tmp_path / "frozen"
        self.pids = tmp_path / "pids"
        monkeypatch.setenv("COMPOSE_PROJECT_NAME", "vibe-devnet-test")
        monkeypatch.setattr(battery, "snapshot", lambda _p: json.loads(self.state.read_text()))
        monkeypatch.setattr(battery, "tip_block", self.fake_tip)
        monkeypatch.setattr(battery, "needle_counts", lambda st, *_: {})
        monkeypatch.setattr(battery, "images_of", lambda snap: {})
        monkeypatch.setattr(battery.Runner, "TIP_POLL_S", 0.2)
        monkeypatch.setattr(battery.Runner, "LOOP_S", 0.05)

        def fake_setup(r: battery.Runner) -> None:
            r.devnet, r.shelley = DEVNET, KES

        monkeypatch.setattr(battery.Runner, "setup", fake_setup)

    def fake_tip(self, _snap: dict, _magic: object) -> int:
        if not self.frozen.exists():
            self.tip[0] += 1
        return self.tip[0]

    def run(self, steps: str, battery_extra: str = "") -> tuple[dict, int]:
        text = (
            f'[battery]\nname = "t"\ncompose_files = ["infra/devnet/c.yml"]\n{battery_extra}\n'
            + steps
        )
        self.out.mkdir(exist_ok=True)
        code = battery.Runner(load_manifest(text, self.root), self.root, self.out).run()
        rows = {r["name"]: r for r in json.loads((self.out / "steps.json").read_text())}
        return rows, code


def estep(name: str, do: str = "", verdict: str = "pass", code: int = 0, **extra: str) -> str:
    lines = [
        "[[step]]",
        f'name = "{name}"',
        'run = "infra/devnet/e.sh"',
        f'args = ["{verdict}", "{code}"]',
        f"env = {{ DO = {json.dumps(do)} }}",
    ]
    extra.setdefault("kind", '"passive"')
    return "\n".join(lines + [f"{k} = {v}" for k, v in extra.items()]) + "\n"


@pytest.fixture
def harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Harness:
    return Harness(tmp_path, monkeypatch)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A zombie (exited, not yet reaped by its parent) is not running.
    r = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return bool(r.stdout.strip()) and not r.stdout.strip().startswith("Z")


def test_a_group_runs_concurrently(harness: Harness) -> None:
    # Each step waits for the other's file: run one after the other, both time out.
    wait = 'touch "$BATTERY_DIR/{me}"; n=0; until [ -e "$BATTERY_DIR/{other}" ]; do sleep 0.1; n=$((n+1)); [ $n -lt 100 ] || exit 3; done'
    rows, code = harness.run(
        estep("a", wait.format(me="a", other="b"), group='"g"', timeout_s="15")
        + estep("b", wait.format(me="b", other="a"), group='"g"', timeout_s="15")
    )
    assert {n: r["verdict"] for n, r in rows.items()} == {"a": "pass", "b": "pass"}
    assert code == 0


def test_a_group_is_a_barrier(harness: Harness) -> None:
    # The step after a group starts only once every step of the group ended.
    rows, _ = harness.run(
        estep("a", "sleep 1", group='"g"')
        + estep("b", "sleep 2", group='"g"')
        + estep("c", kind='"state-changing"')
    )
    assert rows["c"]["started_utc"] >= rows["b"]["ended_utc"] == rows["a"]["ended_utc"]


def test_a_timeout_kills_the_step_s_whole_process_tree(harness: Harness) -> None:
    # The child ignores TERM: only the runner's KILL of the group ends it. The
    # step waits until the child has written its pid, and the timeout is long
    # enough for that under a loaded parallel suite (with 1 s the timeout once
    # fired before the child had started).
    do = (
        f'sh -c \'trap "" TERM; echo $$ > "{harness.pids}"; sleep 300\' & '
        f'while [ ! -s "{harness.pids}" ]; do sleep 0.05; done; sleep 300'
    )
    t0 = time.monotonic()
    rows, code = harness.run(estep("slow", do, timeout_s="5"))
    assert rows["slow"]["verdict"] == "error" and "timeout after 5s" in rows["slow"]["reason"]
    assert code == 1 and time.monotonic() - t0 < 30
    assert not _alive(int(harness.pids.read_text()))


def test_what_a_step_leaves_behind_is_killed(harness: Harness) -> None:
    do = f"sh -c 'echo $$ > \"{harness.pids}\"; exec sleep 300' & sleep 0.5"
    rows, _ = harness.run(estep("leaves", do))
    assert rows["leaves"]["verdict"] == "pass"
    assert not _alive(int(harness.pids.read_text()))


def test_a_stall_voids_the_step_and_only_needers_follow(harness: Harness) -> None:
    rows, code = harness.run(
        estep("stalls", f'touch "{harness.frozen}"; sleep 2; rm "{harness.frozen}"')
        + estep("needs-1", needs_services='["haskell-node-1"]')
        + estep("needs-2", "sleep 0.5", needs_services='["haskell-node-2"]'),
        "stall_s = 1\nstop_on_stall = false",
    )
    assert rows["stalls"]["verdict"] == "void"
    assert rows["stalls"]["reason"].startswith("network stalled: haskell-node-1's tip")
    assert rows["needs-1"]["voided_by"] == "stalls"
    assert rows["needs-2"]["verdict"] == "pass"
    assert code == 2


def test_a_restart_voids_a_passive_step_not_a_destructive_one(harness: Harness) -> None:
    bump = f"{harness.set} haskell-node-2 started_at '\"t{{n}}\"'"
    rows, _ = harness.run(
        estep("quiet", bump.format(n=1), kind='"read-only"')
        + estep("loud", bump.format(n=2), kind='"destructive"')
        + estep("crashed", bump.format(n=3) + f"; {harness.set} haskell-node-2 running false")
    )
    assert rows["quiet"]["verdict"] == "void"
    assert rows["quiet"]["reason"].startswith(
        "container restarted during a passive step: haskell-node-2 (the step said pass"
    )
    assert rows["loud"]["verdict"] == "pass"
    # Restarted and down again by the end of the window is still a restart.
    assert rows["crashed"]["reason"].startswith("container restarted during a passive step")


def test_starts_brings_up_a_service_once(harness: Harness) -> None:
    up = f"{harness.set} vibe-relay running true"
    rows, code = harness.run(
        estep("relay-up", up, starts='["vibe-relay"]', group='"g"')
        + estep("sibling", "sleep 0.3", group='"g"', needs_services='["haskell-node-1"]')
        + estep("needs-relay", needs_services='["vibe-relay"]')
        + estep("again", starts='["vibe-relay"]')
        + estep("down", f"{harness.set} vibe-relay running false", kind='"destructive"')
        + estep("third", starts='["vibe-relay"]')
    )
    assert rows["relay-up"]["verdict"] == "pass" and rows["sibling"]["verdict"] == "pass"
    assert rows["needs-relay"]["verdict"] == "pass"
    assert rows["again"]["reason"] == "would restart a running service: vibe-relay"
    assert rows["third"]["reason"] == "starts is for a first start only: vibe-relay ran before"
    assert code == 2


def test_a_stopped_battery_kills_its_steps_and_writes_its_records(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stop(self: battery.Runner, now: float) -> bool:
        # As devnet-run's teardown would, once the step's sleep is running.
        if harness.pids.exists() and harness.pids.read_text().strip():
            raise battery.Stopped("signal SIGTERM")
        return False

    monkeypatch.setattr(battery.Runner, "poll_tip", stop)
    do = f'sleep 300 & echo $! > "{harness.pids}"; wait'
    rows, code = harness.run(estep("long", do) + estep("next"))
    assert rows["long"]["reason"] == rows["next"]["reason"] == "battery stopped: signal SIGTERM"
    assert code == 2 and not _alive(int(harness.pids.read_text()))
    assert json.loads((harness.out / "battery.json").read_text())["exit"] == 2


def test_run_installs_its_signal_handlers(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = {}

    def fake_setup(r: battery.Runner) -> None:
        seen.update({s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP)})
        r.devnet, r.shelley = DEVNET, KES

    monkeypatch.setattr(battery.Runner, "setup", fake_setup)
    before = signal.getsignal(signal.SIGTERM)
    harness.run(estep("a"))
    assert set(seen.values()) == {battery._on_signal}
    assert signal.getsignal(signal.SIGTERM) == before
    with pytest.raises(battery.Stopped):
        battery._on_signal(signal.SIGTERM, None)


def test_setup_reads_the_kes_knobs_and_builds_only_in_the_long_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sg = {"slotsPerKESPeriod": 129600, "maxKESEvolutions": 60, "epochLength": 500}
    calls: list[tuple[str, ...]] = []

    def fake_sh(*cmd: str, **_kw: object) -> str:
        calls.append(cmd)
        if cmd[-1] == "/env/devnet.json":
            return json.dumps(DEVNET)
        return json.dumps(sg) if cmd[-1] == "/env/shelley-genesis.json" else ""

    monkeypatch.setattr(battery, "_sh", fake_sh)
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "p")
    plan = load_manifest(SMOKE.read_text(), REPO)
    for slot, builds in (("long", True), ("short", False)):
        calls.clear()
        monkeypatch.setenv("VIBE_DEVNET_SLOT", slot)
        r = battery.Runner(plan, REPO, tmp_path)
        r.setup()
        assert r.shelley == {"slotsPerKESPeriod": 129600, "maxKESEvolutions": 60}
        assert r.devnet == DEVNET
        assert any("build" in c for c in calls) is builds
        assert calls[-1][-4:] == ("-d", "--no-deps", "haskell-node-1", "haskell-node-2")
    assert env_mismatch({"max_kes_evolutions": 62}, r.devnet, r.shelley) == (
        "env mismatch: max_kes_evolutions wants 62, /env has 60"
    )


def test_wipe_refuses_a_volume_the_compose_files_do_not_declare(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_sh(*cmd: str, **_kw: object) -> str:
        calls.append(cmd)
        if cmd == battery.DECLARED_VOLUMES:
            return "env\nnode1\nnode2\nrelay\n"
        if cmd[:3] == ("docker", "volume", "ls"):
            return "p_relay\n"
        return "c1\n" if cmd[:2] == ("docker", "ps") else ""

    monkeypatch.setattr(battery, "_sh", fake_sh)
    with pytest.raises(RuntimeError, match="'reley' is not a volume"):
        battery.wipe("p", "reley")
    calls.clear()
    battery.wipe("p", "relay")
    # Every profile: relay belongs to a profiled service.
    assert battery.DECLARED_VOLUMES[2:4] == ("--profile", "*")
    assert ("docker", "volume", "rm", "p_relay") in calls
    assert any(c[:3] == ("docker", "stop", "-t") for c in calls)
    ls = next(c for c in calls if c[:3] == ("docker", "volume", "ls"))
    assert "label=com.docker.compose.project=p" in ls


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (step("a", env='{ COMPOSE_FILE = "x.yml" }'), "env may not set COMPOSE_FILE"),
        (step("a", "destructive", wipe_volumes='["env"]'), "may not name 'env'"),
        (
            step("a", starts='["r"]', needs_services='["r"]'),
            "cannot need a service it starts: r",
        ),
        (
            step("a", starts='["r"]', group='"g"')
            + step("b", group='"g"', needs_services='["r"]'),
            "b needs r, which a starts",
        ),
        (step("a", needs_services="5"), "needs_services must be a list of strings"),
    ],
)
def test_review_manifest_errors(body: str, expected: str) -> None:
    assert expected in errors(HEAD + body)


def test_cli_compose_file_is_the_pinned_set_absolute(tmp_path: Path) -> None:
    m = tmp_path / "m.toml"
    m.write_text(
        HEAD.replace(
            '["infra/devnet/docker-compose.yml"]',
            '["infra/devnet/docker-compose.yml", "infra/devnet/docker-compose.yml"]',
        )
        + step("a")
    )
    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "vibe.tools.devnet.battery",
            "compose-file",
            "--manifest",
            str(m),
            "--root",
            str(REPO),
        ],
        env={**os.environ, "PYTHONPATH": str(REPO / "packages/vibe-tools/src")},
        capture_output=True,
        text=True,
        check=True,
    )
    f = str(REPO / "infra/devnet/docker-compose.yml")
    assert r.stdout.strip() == f"{f}:{f}"


def test_a_stall_across_short_steps_is_seen(harness: Harness) -> None:
    # Each step is shorter than stall_s; the stall spans them.
    harness.frozen.touch()
    rows, _ = harness.run(
        estep("s1", "sleep 0.6") + estep("s2", "sleep 0.6") + estep("s3", "sleep 0.6"),
        "stall_s = 1\nstop_on_stall = false",
    )
    assert rows["s3"]["reason"].startswith("network stalled")


def test_a_stall_ends_the_battery_by_default(harness: Harness) -> None:
    # A halted devnet does not come back: the running steps are killed at once
    # (not left to their timeouts) and recorded void, every later step is void
    # without running, and the battery exits 2.
    # The step freezes the tip only after it has written its pid, so the stall
    # cannot end the battery before the pid file exists.
    do = f'echo $$ > "{harness.pids}"; touch "{harness.frozen}"; sleep 300'
    t0 = time.monotonic()
    rows, code = harness.run(
        estep("soak", do, group='"g"', timeout_s="600")
        + estep("beside", "sleep 300", group='"g"', timeout_s="600")
        + estep("later", kind='"state-changing"', needs_services='["haskell-node-2"]')
        + estep("last"),
        "stall_s = 1",
    )
    assert time.monotonic() - t0 < 30
    assert not _alive(int(harness.pids.read_text()))
    for name in ("soak", "beside"):
        assert rows[name]["verdict"] == "void"
        assert rows[name]["reason"].startswith("network stalled: haskell-node-1's tip")
    for name in ("later", "last"):
        assert rows[name]["verdict"] == "void"
        assert rows[name]["reason"].startswith("battery stopped: network stalled in soak")
        assert rows[name]["voided_by"] == "soak"
    assert code == 2
    battery_json = json.loads((harness.out / "battery.json").read_text())
    assert battery_json["exit"] == 2 and len(battery_json["steps"]) == 4


def test_stop_on_stall_must_be_a_bool() -> None:
    text = (
        '[battery]\nname = "t"\ncompose_files = ["infra/devnet/docker-compose.yml"]\n'
        'stop_on_stall = "yes"\n' + step("a")
    )
    with pytest.raises(ManifestError, match="stop_on_stall must be true or false"):
        load_manifest(text, REPO)
