"""Devnet acceptance for M7.0.14 (Plane VNODE-482, finding EVID-10): power-loss chaos.

Acceptance criterion 8 is recovery from a power loss at any time with no
intervention. The lane is ``infra/devnet/scripts/killcycle.sh MODE=power-loss``
over LazyFS (``infra/devnet/chaos/``; ``infra/devnet/README.md``, "Power-loss
cycles"): each cut must leave no clean-shutdown marker, the restart must trace
``LastShutdownUnclean`` (Haskell's ``Ouroboros.Consensus.Node.Recovery``,
Recovery.hs:82) and resync, and at the end the relay must be on both Haskell
nodes' tip. The Haskell 11.2.4 control (``haskell-relay``) must pass every
cycle of the same seeded schedule before a vibe result counts.

This test is the pytest wrapper over that harness. Unlike the rest of this
directory it does not run inside the compose network: it runs on the
operator's machine and starts the lane through ``infra/devnet/devnet-run``
(the devnet lock, the long slot), once for the control and then, only if the
control passed, once for ``vibe-relay``, with the same seed. A run passes when
``devnet-run`` exits 0 (``killcycle.sh`` exits non-zero unless its
``report.json`` is ok) and its console shows the harness ran with these
settings. The reports stay on the devnet host under
``$VIBE_DEVNET_DIR/logs/<project>.powerloss-<service>/``.

It is a ``devnet`` test (this directory's conftest marks it), so it may skip:

* with no devnet host configured (``VIBE_DEVNET_HOST``, from the environment
  or ``infra/devnet/devnet.local.env``, as ``devnet-run`` reads it), as in CI;
* unless ``VIBE_POWER_LOSS=1``: a run holds the devnet lock for hours (50
  cycles: about 3 h for the control and 6 h for vibe), so a configured host
  alone never starts one, not even from a full local suite.

``--require-oracles`` turns either skip into a failure.
``infra/devnet/scripts/run_devnet_tests.sh`` leaves this file out (it runs
this directory inside the compose network, where no host is configured).

Settings (environment; the defaults are run A's, ``results/m7.0.14``):

* ``VIBE_POWER_LOSS_SERVICES``: ``haskell-relay,vibe-relay`` (default) or
  ``haskell-relay`` (the control alone). vibe alone is refused;
* ``VIBE_POWER_LOSS_CYCLES`` (50) and ``VIBE_POWER_LOSS_SEED`` (1414);
* ``VIBE_POWER_LOSS_REF``: the git ref ``devnet-run`` ships (default ``HEAD``;
  only committed content is shipped);
* ``VIBE_POWER_LOSS_DURATION``: the ``--duration`` of each run (default
  3.6 min a cycle for the control and 7.2 for vibe, the documented 3 h and
  6 h for 50 cycles);
* ``VIBE_POWER_LOSS_KILLCYCLE_ENV``: more ``killcycle.sh`` settings, as
  ``NAME=VALUE`` words (run A's vibe run: ``RESTART_TIMEOUT_S=300
  FINAL_TIMEOUT_S=300``). The wrapper's own (``MODE``, ``SERVICE``, ``SEED``,
  ``CYCLES``, ``SIGNAL``), the trusted-operator ``CHECK`` and ``DRY_RUN`` are
  refused.

Run (an hours-long hold of the devnet lock)::

    VIBE_POWER_LOSS=1 .venv/bin/python -m pytest -p no:sugar -s --require-oracles \\
        tests/integration/devnet/test_power_loss.py

The offline checks of this wrapper (skips, settings, the ``devnet-run``
command, the verdict, with a fake runner and with ``devnet-run`` against a
stub ssh) are ``tests/conformance/devnet_lock/test_power_loss_wrapper.py``.
"""

from __future__ import annotations

import math
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
DEVNET_RUN = REPO / "infra/devnet/devnet-run"
DEFAULT_CONFIG = REPO / "infra/devnet/devnet.local.env"
KILLCYCLE = "infra/devnet/scripts/killcycle.sh"
CONTROL, VIBE = "haskell-relay", "vibe-relay"
# The documented commands' durations (infra/devnet/README.md): 3 h for the
# control's 50 cycles, 6 h for vibe's.
MINUTES_PER_CYCLE = {CONTROL: 3.6, VIBE: 7.2}
# killcycle.sh settings an operator may add (its header, "Settings").
PASSTHROUGH = frozenset(
    {
        "MIN_S",
        "MAX_S",
        "WEIGHTS",
        "ARM_TIMEOUT_S",
        "LAZYFS_WRITEBACK_S",
        "RESTART_TIMEOUT_S",
        "FINAL_TIMEOUT_S",
        "WARMUP_BLOCKS",
        "WARMUP_TIMEOUT_S",
        "STARTUP_TIMEOUT_S",
        "POLL_S",
    }
)
VALUE = re.compile(r"[A-Za-z0-9._,=-]+")
DURATION = re.compile(r"(?:\d+[hms]?)+")
REF = re.compile(r"[A-Za-z0-9._/@^~-]+")

# argv, working directory -> (exit code, console output)
Runner = Callable[[list[str], Path], tuple[int, str]]


@dataclass(frozen=True)
class Settings:
    """One invocation of the lane: the services in order (the control first)."""

    services: tuple[str, ...]
    cycles: int
    seed: int
    ref: str
    duration: str | None
    killcycle_env: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Outcome:
    service: str
    rc: int
    problems: tuple[str, ...]


def config_path(env: Mapping[str, str]) -> Path:
    """The file ``devnet-run`` reads its settings from."""
    return Path(env["VIBE_DEVNET_CONFIG"]) if env.get("VIBE_DEVNET_CONFIG") else DEFAULT_CONFIG


def configured_host(env: Mapping[str, str], config: Path) -> str:
    """``VIBE_DEVNET_HOST`` as ``devnet-run`` resolves it: the environment wins
    over the config file, which is sourced by bash as ``devnet-run`` sources it.
    Empty when neither sets it.
    """
    if env.get("VIBE_DEVNET_HOST"):
        return env["VIBE_DEVNET_HOST"]
    if not config.is_file():
        return ""
    clean = {k: v for k, v in env.items() if k != "VIBE_DEVNET_HOST"}
    r = subprocess.run(
        [
            "bash",
            "-c",
            '. "$1" >/dev/null 2>&1; printf %s "${VIBE_DEVNET_HOST:-}"',
            "_",
            str(config),
        ],
        env=clean,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=30,
    )
    return r.stdout.strip() if r.returncode == 0 else ""


def _count(env: Mapping[str, str], name: str, default: int, minimum: int) -> int:
    raw = env.get(name, "").strip() or str(default)
    if not raw.isdigit() or int(raw) < minimum:
        raise ValueError(f"{name}={raw!r} is not a whole number >= {minimum}")
    return int(raw)


def settings_from_env(env: Mapping[str, str]) -> Settings:
    """The lane's settings, checked; ``ValueError`` names the bad one."""
    raw = env.get("VIBE_POWER_LOSS_SERVICES", "").strip() or f"{CONTROL},{VIBE}"
    services = tuple(s.strip() for s in raw.split(","))
    if services not in ((CONTROL, VIBE), (CONTROL,)):
        raise ValueError(
            f"VIBE_POWER_LOSS_SERVICES={raw!r}: {CONTROL},{VIBE} or {CONTROL}. The Haskell"
            " control runs first, and a vibe result counts only next to a passing control"
            " of the same seed"
        )
    cycles = _count(env, "VIBE_POWER_LOSS_CYCLES", 50, 1)
    seed = _count(env, "VIBE_POWER_LOSS_SEED", 1414, 0)
    ref = env.get("VIBE_POWER_LOSS_REF", "").strip() or "HEAD"
    if not REF.fullmatch(ref) or ref.startswith("-"):
        raise ValueError(f"VIBE_POWER_LOSS_REF={ref!r} is not a git ref")
    duration = env.get("VIBE_POWER_LOSS_DURATION", "").strip() or None
    if duration is not None and not DURATION.fullmatch(duration):
        raise ValueError(f"VIBE_POWER_LOSS_DURATION={duration!r}: e.g. 900, 15m, 6h or 1h30m")
    extra: list[tuple[str, str]] = []
    for word in env.get("VIBE_POWER_LOSS_KILLCYCLE_ENV", "").split():
        name, eq, value = word.partition("=")
        if not eq or name not in PASSTHROUGH or not VALUE.fullmatch(value):
            raise ValueError(
                f"VIBE_POWER_LOSS_KILLCYCLE_ENV: {word!r} is not NAME=VALUE with NAME one of "
                f"{', '.join(sorted(PASSTHROUGH))}"
            )
        if any(n == name for n, _ in extra):
            raise ValueError(f"VIBE_POWER_LOSS_KILLCYCLE_ENV sets {name} twice")
        extra.append((name, value))
    return Settings(services, cycles, seed, ref, duration, tuple(extra))


def duration_for(service: str, settings: Settings) -> str:
    """``--duration``: the override, else the documented rate for ``service``."""
    if settings.duration:
        return settings.duration
    return f"{math.ceil(settings.cycles * MINUTES_PER_CYCLE[service])}m"


def devnet_run_argv(service: str, settings: Settings, devnet_run: Path = DEVNET_RUN) -> list[str]:
    """The ``devnet-run`` command for one service (the long slot)."""
    return [
        str(devnet_run),
        "--purpose",
        f"m7.0.14 power loss {service} {settings.cycles} cycles seed {settings.seed}",
        "--duration",
        duration_for(service, settings),
        "--ref",
        settings.ref,
        "--",
        "env",
        "MODE=power-loss",
        f"SERVICE={service}",
        f"SEED={settings.seed}",
        f"CYCLES={settings.cycles}",
        *(f"{n}={v}" for n, v in settings.killcycle_env),
        KILLCYCLE,
    ]


def check_console(service: str, settings: Settings, rc: int, out: str) -> tuple[str, ...]:
    """What is wrong with one run: a non-zero exit, or a console that does not
    show the harness running this service with these settings.
    """
    # devnet-run's ssh -tt gives the console a terminal: lines end in CR LF.
    out = out.replace("\r\n", "\n")
    problems = []
    if rc != 0:
        problems.append(f"devnet-run exited {rc}")
    if f"killcycle: seed {settings.seed} (" not in out:
        problems.append(f"no 'killcycle: seed {settings.seed}' line: the harness did not run")
    start = re.compile(
        rf"^killcycle: {settings.cycles} cycles of {re.escape(service)}, .*, mode power-loss$",
        re.M,
    )
    if not start.search(out):
        problems.append(f"no line for {settings.cycles} power-loss cycles of {service}")
    if re.search(r"^killcycle: aborted", out, re.M):
        problems.append("the harness aborted")
    return tuple(problems)


def run_lane(settings: Settings, runner: Runner, devnet_run: Path = DEVNET_RUN) -> list[Outcome]:
    """Each service in turn; after a failed control, vibe is not run."""
    outcomes = []
    for service in settings.services:
        rc, out = runner(devnet_run_argv(service, settings, devnet_run), REPO)
        outcomes.append(Outcome(service, rc, check_console(service, settings, rc, out)))
        if service == CONTROL and outcomes[-1].problems:
            if VIBE in settings.services:
                outcomes.append(
                    Outcome(
                        VIBE,
                        -1,
                        ("not run: the Haskell control failed, so no vibe result counts",),
                    )
                )
            break
    return outcomes


def stream(argv: list[str], cwd: Path) -> tuple[int, str]:
    """Run ``argv``, echoing its console as it comes (``-s`` shows it live)."""
    lines = []
    with subprocess.Popen(
        argv,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    ) as proc:
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.write(line)
            lines.append(line)
    return proc.returncode, "".join(lines)


def skip_reason(env: Mapping[str, str]) -> str | None:
    """Why the lane does not run here, or None when it runs."""
    if not configured_host(env, config_path(env)):
        return (
            "no devnet host configured (VIBE_DEVNET_HOST, environment or "
            "infra/devnet/devnet.local.env): the power-loss lane runs through infra/devnet/devnet-run"
        )
    if env.get("VIBE_POWER_LOSS") != "1":
        return (
            "VIBE_POWER_LOSS=1 is not set: the power-loss lane holds the devnet lock for hours, "
            "so a configured host alone does not start it"
        )
    return None


@pytest.fixture
def power_loss_runner() -> Runner:
    """How the lane runs ``devnet-run`` (a fake in the offline tests)."""
    return stream


@pytest.mark.chaos
@pytest.mark.timeout(0)
def test_power_loss_recovers_like_the_haskell_control(power_loss_runner: Runner) -> None:
    reason = skip_reason(os.environ)
    if reason:
        pytest.skip(reason)
    settings = settings_from_env(os.environ)
    outcomes = run_lane(settings, power_loss_runner)
    failed = [o for o in outcomes if o.problems]
    assert not failed, "; ".join(f"{o.service}: {', '.join(o.problems)}" for o in failed)
