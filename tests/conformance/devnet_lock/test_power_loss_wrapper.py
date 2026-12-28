"""The m7.0.14 power-loss pytest wrapper (VNODE-482), checked without a devnet.

``tests/integration/devnet/test_power_loss.py`` starts
``killcycle.sh MODE=power-loss`` through ``infra/devnet/devnet-run``, the
Haskell control first, then vibe with the same seed. Checked here, with a fake
runner and with the real ``devnet-run`` against the stub ssh of ``harness.py``:

* it skips, through the ``devnet`` mark, with no host configured (neither the
  environment nor the config file), and with a host but no
  ``VIBE_POWER_LOSS=1``; ``devnet-run``'s own precedence (the environment
  over the file) decides the host;
* the settings: run A's defaults, vibe never alone or first, counts, refs,
  durations, and only killcycle.sh's own operator settings pass through;
* the ``devnet-run`` command per service, which ``devnet-run`` ships to the
  host unchanged (stub ssh);
* the verdict: a non-zero exit, a console without the harness's seed and
  power-loss start lines (e.g. a ref whose harness lacks the mode), or an
  abort fails; a failed control means vibe is not run;
* ``run_devnet_tests.sh`` leaves the wrapper out (it would only skip in the
  compose network, and ``--require-oracles`` fails a skip).
"""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from devnet_lock.harness import REPO, install_stubs
from devnet_lock.test_devnet_lock import make_repo

pytestmark = pytest.mark.unit

WRAPPER = REPO / "tests/integration/devnet/test_power_loss.py"


def _load():
    spec = importlib.util.spec_from_file_location("power_loss_wrapper_under_test", WRAPPER)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses resolve their module by name
    spec.loader.exec_module(mod)
    return mod


W = _load()
ABSENT = {"VIBE_DEVNET_CONFIG": "/nonexistent/devnet.local.env"}


def console(service: str, cycles: int = 50, seed: int = 1414, *, crlf: bool = False) -> str:
    """A passing run's console, as killcycle.sh prints its first lines."""
    text = (
        "devnet-run: project vibe-devnet-x-1, profile conway, commit 0123456789ab\n"
        f"killcycle: seed {seed} (SEED={seed} reproduces this kill schedule)\n"
        f"killcycle: {cycles} cycles of {service}, sync 10-60s, signal KILL, mode power-loss\n"
        "killcycle: building images\n"
        "devnet-run: released the lock; logs in $VIBE_DEVNET_DIR/logs/x.log\n"
    )
    return text.replace("\n", "\r\n") if crlf else text


class FakeRunner:
    def __init__(self, results: dict[str, tuple[int, str]]):
        self.results = results
        self.calls: list[tuple[list[str], Path]] = []

    def __call__(self, argv: list[str], cwd: Path) -> tuple[int, str]:
        self.calls.append((argv, cwd))
        service = next(a.split("=", 1)[1] for a in argv if a.startswith("SERVICE="))
        return self.results[service]


# ---- skips ------------------------------------------------------------------


def test_no_host_configured_skips(tmp_path: Path):
    assert "no devnet host configured" in W.skip_reason({**ABSENT, "VIBE_POWER_LOSS": "1"})
    empty = tmp_path / "devnet.local.env"
    empty.write_text("VIBE_DEVNET_HOST=\nVIBE_DEVNET_SESSION=manual\n")
    assert "no devnet host" in W.skip_reason({"VIBE_DEVNET_CONFIG": str(empty)})


def test_a_host_without_the_opt_in_skips(tmp_path: Path):
    reason = W.skip_reason({**ABSENT, "VIBE_DEVNET_HOST": "devnet-host"})
    assert reason is not None and "VIBE_POWER_LOSS=1" in reason
    for value in ("", "0", "yes", "true"):
        env = {**ABSENT, "VIBE_DEVNET_HOST": "devnet-host", "VIBE_POWER_LOSS": value}
        assert W.skip_reason(env) is not None, value
    assert W.skip_reason({**ABSENT, "VIBE_DEVNET_HOST": "h", "VIBE_POWER_LOSS": "1"}) is None


def test_the_host_resolves_as_devnet_run_resolves_it(tmp_path: Path):
    cfg = tmp_path / "devnet.local.env"
    cfg.write_text("# a comment\nVIBE_DEVNET_HOST=from-file\nVIBE_DEVNET_DIR='$HOME/.d'\n")
    assert W.configured_host({}, cfg) == "from-file"
    # The environment wins over the file, as in devnet-run.
    assert W.configured_host({"VIBE_DEVNET_HOST": "from-env"}, cfg) == "from-env"
    assert W.configured_host({}, tmp_path / "absent.env") == ""
    assert W.config_path({"VIBE_DEVNET_CONFIG": str(cfg)}) == cfg
    assert W.config_path({}) == REPO / "infra/devnet/devnet.local.env"
    # A config file that fails is no host, not an error.
    bad = tmp_path / "bad.env"
    bad.write_text("exit 3\n")
    assert W.configured_host({}, bad) == ""


def run_wrapper(*args: str) -> subprocess.CompletedProcess[str]:
    """The wrapper as pytest collects it, its directory's conftest included,
    with no host configured.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("VIBE_")}
    env.update(ABSENT)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:sugar", "-p", "no:cacheprovider", "-q", "-rs"]
        + ["-n", "0", *args, str(WRAPPER)],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )


def test_the_wrapper_skips_cleanly_as_a_devnet_test():
    """Collected from its own directory: a ``devnet`` test that skips with no
    host, and that ``-m 'not devnet'`` deselects; ``--require-oracles`` turns
    the skip into a failure, as for every oracle marker.
    """
    r = run_wrapper()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "1 skipped" in r.stdout and "no devnet host configured" in r.stdout, r.stdout
    r = run_wrapper("-m", "not devnet")
    assert "1 deselected" in r.stdout, r.stdout
    r = run_wrapper("--require-oracles")
    assert r.returncode == 1, r.stdout
    assert "--require-oracles: devnet test was skipped" in r.stdout, r.stdout


# ---- settings ---------------------------------------------------------------


def test_the_defaults_are_run_a():
    s = W.settings_from_env({})
    assert s == W.Settings(("haskell-relay", "vibe-relay"), 50, 1414, "HEAD", None, ())
    assert W.duration_for("haskell-relay", s) == "180m"
    assert W.duration_for("vibe-relay", s) == "360m"


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"VIBE_POWER_LOSS_SERVICES": "vibe-relay"}, "a vibe result counts only"),
        ({"VIBE_POWER_LOSS_SERVICES": "vibe-relay,haskell-relay"}, "runs first"),
        ({"VIBE_POWER_LOSS_SERVICES": "vibe-node"}, "VIBE_POWER_LOSS_SERVICES"),
        ({"VIBE_POWER_LOSS_SERVICES": "haskell-relay,haskell-relay"}, "SERVICES"),
        ({"VIBE_POWER_LOSS_CYCLES": "0"}, "VIBE_POWER_LOSS_CYCLES"),
        ({"VIBE_POWER_LOSS_CYCLES": "5x"}, "VIBE_POWER_LOSS_CYCLES"),
        ({"VIBE_POWER_LOSS_SEED": "-1"}, "VIBE_POWER_LOSS_SEED"),
        ({"VIBE_POWER_LOSS_REF": "--upload-pack=x"}, "not a git ref"),
        ({"VIBE_POWER_LOSS_REF": "a b"}, "not a git ref"),
        ({"VIBE_POWER_LOSS_DURATION": "6 hours"}, "VIBE_POWER_LOSS_DURATION"),
        ({"VIBE_POWER_LOSS_KILLCYCLE_ENV": "CHECK=true"}, "not NAME=VALUE"),
        ({"VIBE_POWER_LOSS_KILLCYCLE_ENV": "SEED=1"}, "not NAME=VALUE"),
        ({"VIBE_POWER_LOSS_KILLCYCLE_ENV": "MODE=process-kill"}, "not NAME=VALUE"),
        ({"VIBE_POWER_LOSS_KILLCYCLE_ENV": "DRY_RUN=1"}, "not NAME=VALUE"),
        ({"VIBE_POWER_LOSS_KILLCYCLE_ENV": "SIGNAL=TERM"}, "not NAME=VALUE"),
        ({"VIBE_POWER_LOSS_KILLCYCLE_ENV": "MIN_S"}, "not NAME=VALUE"),
        ({"VIBE_POWER_LOSS_KILLCYCLE_ENV": "MIN_S=$(id)"}, "not NAME=VALUE"),
        ({"VIBE_POWER_LOSS_KILLCYCLE_ENV": "MIN_S=1 MIN_S=2"}, "sets MIN_S twice"),
    ],
)
def test_bad_settings_are_refused(env: dict[str, str], message: str):
    with pytest.raises(ValueError, match=message.replace("(", r"\(")):
        W.settings_from_env(env)


def test_settings_are_read():
    s = W.settings_from_env(
        {
            "VIBE_POWER_LOSS_SERVICES": " haskell-relay ",
            "VIBE_POWER_LOSS_CYCLES": "1000",
            "VIBE_POWER_LOSS_SEED": "0",
            "VIBE_POWER_LOSS_REF": "origin/m7.0.14-x",
            "VIBE_POWER_LOSS_DURATION": "1h30m",
            "VIBE_POWER_LOSS_KILLCYCLE_ENV": "RESTART_TIMEOUT_S=300  WEIGHTS=timed=1,volatile-block=2",
        }
    )
    assert s.services == ("haskell-relay",) and s.cycles == 1000 and s.seed == 0
    assert s.ref == "origin/m7.0.14-x" and W.duration_for("haskell-relay", s) == "1h30m"
    assert s.killcycle_env == (
        ("RESTART_TIMEOUT_S", "300"),
        ("WEIGHTS", "timed=1,volatile-block=2"),
    )
    # 1,000 cycles at the documented rate: 60 h for the control.
    assert W.duration_for(
        "haskell-relay", W.settings_from_env({"VIBE_POWER_LOSS_CYCLES": "1000"})
    ) == ("3600m")


def test_the_devnet_run_command():
    s = W.settings_from_env(
        {"VIBE_POWER_LOSS_KILLCYCLE_ENV": "RESTART_TIMEOUT_S=300 FINAL_TIMEOUT_S=300"}
    )
    argv = W.devnet_run_argv("vibe-relay", s)
    assert argv == [
        str(REPO / "infra/devnet/devnet-run"),
        "--purpose",
        "m7.0.14 power loss vibe-relay 50 cycles seed 1414",
        "--duration",
        "360m",
        "--ref",
        "HEAD",
        "--",
        "env",
        "MODE=power-loss",
        "SERVICE=vibe-relay",
        "SEED=1414",
        "CYCLES=50",
        "RESTART_TIMEOUT_S=300",
        "FINAL_TIMEOUT_S=300",
        "infra/devnet/scripts/killcycle.sh",
    ]
    # The long slot (no --slot, no --no-wait): a run builds its images and queues.
    assert "--slot" not in argv and "--no-wait" not in argv
    assert (REPO / argv[-1]).is_file()


def test_devnet_run_ships_the_command_unchanged(tmp_path: Path):
    """The real devnet-run, on a minimal repo, with the stub ssh: the host-side
    command is the wrapper's killcycle.sh command, word for word.
    """
    root = tmp_path / "r"
    root.mkdir()
    repo = make_repo(root, REPO / "infra/devnet/devnet-run")
    install_stubs(root / "bin")
    log = root / "ssh.jsonl"
    env = {k: v for k, v in os.environ.items() if not k.startswith("VIBE_")}
    env.update(
        PATH=f"{root / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}",
        STUB_SSH_LOG=str(log),
        VIBE_DEVNET_CONFIG=str(root / "absent.env"),
        VIBE_DEVNET_HOST="devnet-host",
    )
    s = W.settings_from_env({"VIBE_POWER_LOSS_KILLCYCLE_ENV": "WEIGHTS=timed=1,ledger-snapshot=2"})
    argv = W.devnet_run_argv("haskell-relay", s, repo / "infra/devnet/devnet-run")
    r = subprocess.run(argv, cwd=repo, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    remote = json.loads(log.read_text().splitlines()[-1])["argv"][-1]
    words = shlex.split(remote.split("; exec ", 1)[1])
    i = words.index("env", words.index("env") + 1)  # after the VIBE_DEVNET_REVISION env
    assert words[i:] == argv[argv.index("--") + 1 :], words
    purpose = "m7.0.14 power loss haskell-relay 50 cycles seed 1414"
    assert purpose in words and "180m" in words, words


# ---- the verdict --------------------------------------------------------------


def test_both_pass():
    runner = FakeRunner(
        {
            "haskell-relay": (0, console("haskell-relay")),
            "vibe-relay": (0, console("vibe-relay", crlf=True)),
        }
    )
    out = W.run_lane(W.settings_from_env({}), runner)
    assert [(o.service, o.problems) for o in out] == [("haskell-relay", ()), ("vibe-relay", ())]
    # The control first, from the repository root.
    assert [c[0][c[0].index("--") + 3] for c in runner.calls] == [
        "SERVICE=haskell-relay",
        "SERVICE=vibe-relay",
    ]
    assert {c[1] for c in runner.calls} == {REPO}


def test_a_failed_control_stops_the_lane():
    runner = FakeRunner({"haskell-relay": (1, console("haskell-relay"))})
    out = W.run_lane(W.settings_from_env({}), runner)
    assert len(runner.calls) == 1
    assert out[0].problems == ("devnet-run exited 1",)
    assert out[1].service == "vibe-relay" and "the Haskell control failed" in out[1].problems[0]


@pytest.mark.parametrize(
    ("rc", "text", "problem"),
    [
        (2, "devnet-run: VIBE_DEVNET_HOST is not set\n", "devnet-run exited 2"),
        (75, "devnet-run: lock held\n", "devnet-run exited 75"),
        # The stub ssh, or a host-run that never started the harness.
        (0, "devnet-run: released the lock\n", "the harness did not run"),
        # A ref whose killcycle.sh has no power-loss mode (process-kill only).
        (
            0,
            "killcycle: seed 1414 (SEED=1414 reproduces this kill schedule)\n"
            "killcycle: 50 cycles of vibe-relay, sync 10-60s, signal KILL, mode process-kill\n",
            "no line for 50 power-loss cycles of vibe-relay",
        ),
        (0, console("vibe-relay", seed=7), "no 'killcycle: seed 1414' line"),
        (0, console("vibe-relay", cycles=5), "no line for 50 power-loss cycles"),
        (0, console("haskell-relay"), "no line for 50 power-loss cycles of vibe-relay"),
        (
            1,
            console("vibe-relay") + "killcycle: aborted (exit 1); partial report in report.json\n",
            "the harness aborted",
        ),
    ],
)
def test_the_verdict_fails(rc: int, text: str, problem: str):
    problems = W.check_console("vibe-relay", W.settings_from_env({}), rc, text)
    assert any(problem in p for p in problems), problems


def test_the_verdict_passes_over_a_terminal():
    s = W.settings_from_env({})
    assert W.check_console("vibe-relay", s, 0, console("vibe-relay", crlf=True)) == ()


def test_the_test_fails_on_a_failed_lane(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("VIBE_DEVNET_HOST", "devnet-host")
    monkeypatch.setenv("VIBE_POWER_LOSS", "1")
    for k in [k for k in os.environ if k.startswith("VIBE_POWER_LOSS_")]:
        monkeypatch.delenv(k)
    ok = FakeRunner(
        {"haskell-relay": (0, console("haskell-relay")), "vibe-relay": (0, console("vibe-relay"))}
    )
    W.test_power_loss_recovers_like_the_haskell_control(ok)
    assert len(ok.calls) == 2
    bad = FakeRunner(
        {"haskell-relay": (0, console("haskell-relay")), "vibe-relay": (1, console("vibe-relay"))}
    )
    with pytest.raises(AssertionError, match="vibe-relay: devnet-run exited 1"):
        W.test_power_loss_recovers_like_the_haskell_control(bad)


def test_run_devnet_tests_leaves_the_wrapper_out():
    text = (REPO / "infra/devnet/scripts/run_devnet_tests.sh").read_text()
    assert "--ignore=tests/integration/devnet/test_power_loss.py" in text


def test_the_real_runner_streams_and_returns_the_exit_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    rc, out = W.stream(["sh", "-c", "echo one; echo two >&2; exit 3"], tmp_path)
    assert rc == 3 and out.splitlines() == ["one", "two"]
    assert capsys.readouterr().out.splitlines() == ["one", "two"]
