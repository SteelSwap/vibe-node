"""The battery step drivers, checked without Docker.

``infra/devnet/scripts/battery_steps/`` holds the drivers a battery manifest
runs (infra/devnet/README.md, "Battery runner"). Here a driver runs under
bash with a fake ``docker`` first on PATH that logs its argv and answers from
a small state directory, as ``test_killcycle_harness.py`` does:

* every driver passes shellcheck and is executable (``lib.sh`` is sourced);
* ``vibe_follows.sh``: pass once vibe-relay reports a Haskell node's tip at
  block >= MIN, vibe-relay built, started, logged and removed from the base
  compose file only while the tip question goes through the battery's files;
  fail at once on an undecodable block in its log, and when it has no tip, is
  on another chain or is below MIN at the timeout; void when vibe-relay
  already runs or in the short slot.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
STEPS = REPO / "infra/devnet/scripts/battery_steps"
KILLCYCLE = REPO / "infra/devnet/scripts/killcycle.sh"
PROJECT = "vibe-devnet-test"

#: The fake docker: every argv to calls.log (one line, words joined by a tab);
#: ``compose ... ps -q --status running SVC`` prints an id when $STATE/up-SVC
#: exists, ``compose ... up -d --no-deps SVC`` creates it, ``compose ... run``
#: prints $STATE/run.out when there is one. Anything else succeeds silently.
FAKE_DOCKER = r"""#!/usr/bin/env bash
printf '%s\t' "$@" >>"$STATE/calls.log"; echo >>"$STATE/calls.log"
[ "$1" = compose ] || exit 0
last="${!#}"
case " $* " in
    *" ps -q --status running "*) [ -e "$STATE/up-$last" ] && echo "cid-$last"; exit 0 ;;
    *" up -d --no-deps "*) touch "$STATE/up-$last"; exit 0 ;;
    *" run "*) [ -e "$STATE/run.out" ] && cat "$STATE/run.out"; exit "$(cat "$STATE/run.rc" 2>/dev/null || echo 0)" ;;
esac
exit 0
"""


class Bench:
    """A step's world: fake docker on PATH, a state dir, the step's log dir."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.bin = tmp / "bin"
        self.bin.mkdir()
        self.state = tmp / "state"
        self.state.mkdir()
        self.log = tmp / "step"
        self.log.mkdir()
        _exe(self.bin / "docker", FAKE_DOCKER)
        # The fakes append to these; created here, so a step that calls nothing reads empty.
        (self.state / "calls.log").touch()
        (self.state / "compose_files.log").touch()
        # python3 for the drivers' helpers: the interpreter running the tests.
        (self.bin / "python3").symlink_to(sys.executable)
        self.compose_file = f"{REPO}/infra/devnet/docker-compose.yml:{REPO}/infra/devnet/chaos/docker-compose.chaos.yml"

    def env(self, **extra: str) -> dict[str, str]:
        return {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "STATE": str(self.state),
            "DEVNET_LOG_DIR": str(self.log),
            "COMPOSE_FILE": self.compose_file,
            "COMPOSE_PROJECT_NAME": PROJECT,
            "PROJECT": PROJECT,
            "PROFILE": "conway",
            **extra,
        }

    def run(self, script: Path, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(script), *args],
            env=self.env(**extra),
            capture_output=True,
            text=True,
            timeout=60,
            cwd=REPO,
        )

    def summary(self) -> dict:
        return json.loads((self.log / "summary.json").read_text())

    def calls(self) -> list[list[str]]:
        text = (self.state / "calls.log").read_text()
        return [line.rstrip("\t").split("\t") for line in text.splitlines() if line]


def _exe(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(0o755)
    return path


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    return Bench(tmp_path)


def test_drivers_pass_shellcheck() -> None:
    if shutil.which("shellcheck") is None:
        pytest.skip("shellcheck not installed (CI installs it)")
    scripts = sorted(str(p) for p in STEPS.glob("*.sh")) + [str(KILLCYCLE)]
    r = subprocess.run(
        ["shellcheck", "-S", "warning", "-x", *scripts], capture_output=True, text=True, cwd=STEPS
    )
    assert r.returncode == 0, r.stdout


def test_drivers_are_executable() -> None:
    for p in STEPS.glob("*.sh"):
        assert os.access(p, os.X_OK) == (p.name != "lib.sh"), p


# ---- vibe_follows.sh --------------------------------------------------------

#: FAKE_DOCKER plus: each compose call's COMPOSE_FILE to compose_files.log,
#: ``logs`` prints $STATE/logs.out, ``rm -sf SVC`` removes the service.
FAKE_DOCKER_FOLLOWS = FAKE_DOCKER.replace(
    '[ "$1" = compose ] || exit 0\n',
    '[ "$1" = compose ] || exit 0\n'
    'printf \'%s\\t%s\\n\' "$COMPOSE_FILE" "$*" >>"$STATE/compose_files.log"\n'
    'case " $* " in\n'
    '    *" logs "*) [ -e "$STATE/logs.out" ] && cat "$STATE/logs.out"; exit 0 ;;\n'
    '    *" rm -sf "*) rm -f "$STATE/up-${!#}"; exit 0 ;;\n'
    "esac\n",
)
BASE = f"{REPO}/infra/devnet/docker-compose.yml"
HASH = "ab" * 32


def _follows(bench: Bench, tips: dict, logs: str = "", *args: str, **env: str):
    _exe(bench.bin / "docker", FAKE_DOCKER_FOLLOWS)
    # magic() and probe_tip.py both read `compose run`: one document answers both.
    (bench.state / "run.out").write_text(json.dumps({"testnet_magic": 42, "tips": tips}))
    if logs:
        (bench.state / "logs.out").write_text(logs)
    return bench.run(STEPS / "vibe_follows.sh", *(args or ("20", "5")), **env)


def _compose_files(bench: Bench) -> list[tuple[str, str]]:
    f = bench.state / "compose_files.log"
    return [tuple(line.split("\t", 1)) for line in f.read_text().splitlines()]  # type: ignore[misc]


def test_vibe_follows_passes_at_a_haskell_tip_and_removes_the_relay(bench: Bench) -> None:
    tip = {"hash": HASH, "block_no": 25}
    r = _follows(bench, {"haskell-node-1": tip, "haskell-node-2": {"hash": "cd" * 32, "block_no": 26},
                         "vibe-relay": tip})  # fmt: skip
    assert r.returncode == 0, r.stderr
    s = bench.summary()
    assert s["verdict"] == "pass" and s["detail"]["tips"]["vibe-relay"]["hash"] == HASH
    assert not (bench.state / "up-vibe-relay").exists()
    assert (bench.log / "vibe-relay.log").exists()
    calls = _compose_files(bench)
    # The relay is built, started, logged and removed from the base file only.
    relay = [f for f, argv in calls if "vibe-relay" in argv.split() and " run " not in f" {argv} "]
    assert relay and set(relay) == {BASE}
    assert any(
        a.startswith("compose --profile vibe-relay build vibe-relay")
        for f, a in calls
        if f == BASE
    )
    # The tip question goes to all three nodes through the battery's own files.
    assert any("probe_tip.py" in a and "vibe-relay:3001" in a and f == bench.compose_file
               for f, a in calls)  # fmt: skip


def test_vibe_follows_fails_at_once_on_an_undecodable_block(bench: Bench) -> None:
    tip = {"hash": HASH, "block_no": 25}
    line = 'block-fetch: DeserialiseFailure 0 "expected list len"; peer dropped\n'
    r = _follows(bench, {"haskell-node-1": tip, "vibe-relay": tip}, line)
    assert r.returncode == 1
    assert "could not decode" in bench.summary()["reason"]
    assert "expected list len" in bench.summary()["reason"]
    assert not (bench.state / "up-vibe-relay").exists()


@pytest.mark.parametrize(
    "vibe",
    [
        {"error": "connect: refused"},
        {"hash": "ee" * 32, "block_no": 25},
        {"hash": HASH, "block_no": 5},
    ],
    ids=["no-tip", "other-chain", "below-min"],
)
def test_vibe_follows_fails_when_vibe_is_not_at_a_haskell_tip_in_time(
    bench: Bench, vibe: dict
) -> None:
    tip = {"hash": HASH, "block_no": 25}
    r = _follows(
        bench, {"haskell-node-1": tip, "haskell-node-2": tip, "vibe-relay": vibe}, "", "20", "3"
    )
    assert r.returncode == 1
    assert "did not reach a Haskell node's tip" in bench.summary()["reason"]
    assert not (bench.state / "up-vibe-relay").exists()


def test_vibe_follows_is_void_when_the_relay_already_runs_or_in_the_short_slot(
    bench: Bench,
) -> None:
    (bench.state / "up-vibe-relay").touch()
    r = _follows(bench, {})
    assert r.returncode == 2 and "already runs" in bench.summary()["reason"]
    (bench.state / "up-vibe-relay").unlink()
    r = _follows(bench, {}, "", "20", "5", VIBE_DEVNET_SLOT="short")
    assert r.returncode == 2 and "long slot" in bench.summary()["reason"]
    assert not any("up -d" in a for _, a in _compose_files(bench))
