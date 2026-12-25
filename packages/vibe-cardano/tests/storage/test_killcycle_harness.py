"""The M7.2.6 devnet kill-cycle harness, checked locally (no devnet).

``infra/devnet/scripts/killcycle.sh`` runs on the devnet host through
``devnet-run``; here only what runs without a devnet is checked:

* the seeded kill schedule is deterministic, and the script's dry run
  (``DRY_RUN=1``) prints exactly that schedule without calling docker;
* the script passes ``bash -n`` (and shellcheck when installed);
* the ``vibe-relay`` compose service is keyless: the vibe-node service's
  ``run`` flags minus every ``--shelley-*`` key flag, no pool-keys mount, its
  own volume, ``restart: "no"``; ``vibe-uv-standin`` is untouched;
* ``docker compose config`` accepts the profile (when docker is installed);
* the host helper's replay (adopted, selected and dropped blocks, joined
  across restarts), resync bar and decisions, exit-code rule, and report
  (a crash before the kill, an untraced run, an empty trace, a stopped node
  at the end and an aborted harness all fail);
* an aborted run still writes report.json, marked aborted;
* ``probe_tip.py`` reads the tip from a chain-sync ``MsgIntersectFound``.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import socket
import struct
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import yaml

from vibe.tools.devnet import killcycle
from vibe.tools.devnet.killcycle import (
    AddBlockEvent,
    Point,
    build_report,
    decide_converged,
    decide_resynced,
    expected_exit_codes,
    kill_schedule,
    replay,
    resync_bar,
    resync_reason,
    signal_number,
)

REPO = Path(__file__).resolve().parents[4]
DEVNET = REPO / "infra/devnet"
SCRIPT = DEVNET / "scripts/killcycle.sh"


# ---- schedule -------------------------------------------------------------


def test_schedule_is_deterministic_per_seed() -> None:
    a = kill_schedule(1234, 100, 10, 60)
    assert a == kill_schedule(1234, 100, 10, 60)
    assert a != kill_schedule(1235, 100, 10, 60)
    assert len(a) == 100 and all(10 <= s <= 60 for s in a)
    # Pinned values: a change of the generator would change every recorded run.
    assert kill_schedule(42, 3, 10, 60) == [42.0, 11.3, 23.8]
    with pytest.raises(ValueError):
        kill_schedule(1, 3, 60, 10)


def _dry_run(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    marker = tmp_path / "docker-was-called"
    (fake / "docker").write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n")
    (fake / "docker").chmod(0o755)
    full = {
        "PATH": f"{fake}:/usr/bin:/bin",
        "DRY_RUN": "1",
        "PYTHON": sys.executable,
        **env,
    }
    proc = subprocess.run(
        ["bash", str(SCRIPT)], env=full, capture_output=True, text=True, timeout=60, cwd="/"
    )
    assert not marker.exists(), "the dry run called docker"
    return proc


def test_dry_run_prints_the_seeded_schedule_without_docker(tmp_path: Path) -> None:
    proc = _dry_run(tmp_path, SEED="9001", CYCLES="7", MIN_S="5", MAX_S="9")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "seed 9001" in out
    sleeps = [float(line.split()[-1]) for line in out.splitlines() if line.startswith("cycle ")]
    assert sleeps == kill_schedule(9001, 7, 5, 9)
    assert out.count("docker kill --signal=KILL") == 7
    assert "-m vibe.tools.devnet.killcheck --mode process-kill" in out
    assert ":/vol:ro" in out  # the checker mounts the data volume read-only
    # ... and the trace as a read-only bind mount (which rejects a relative
    # path), in a container the devnet-run sweep (vibe-devnet-*) removes.
    assert "type=bind,src=" in out and "dst=/in/adoptions.log,readonly" in out
    assert "--name vibe-devnet-dryrun-killcheck-7" in out
    assert "require VIBE_TRACE_ADD_BLOCK=1" in out
    assert out.count("require <vibe-relay container> running") == 7
    # Same seed, same schedule; no seed: one is chosen and printed.
    again = _dry_run(tmp_path, SEED="9001", CYCLES="7", MIN_S="5", MAX_S="9")
    assert again.stdout == out
    chosen = _dry_run(tmp_path, CYCLES="2")
    assert chosen.returncode == 0 and "SEED=" in chosen.stdout


def test_dry_run_rejects_an_unknown_signal(tmp_path: Path) -> None:
    proc = _dry_run(tmp_path, SEED="1", CYCLES="1", SIGNAL="NOPE")
    assert proc.returncode != 0 and "unknown signal" in proc.stderr


def test_aborted_run_writes_a_failing_report(tmp_path: Path) -> None:
    """Every docker call fails, so the run aborts at its first (the image
    build) under set -e: the EXIT trap still writes report.json, not ok.
    """
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "docker").write_text("#!/bin/sh\nexit 1\n")
    (fake / "docker").chmod(0o755)
    logs = tmp_path / "logs"
    logs.mkdir()
    env = {
        "PATH": f"{fake}:/usr/bin:/bin",
        "PYTHON": sys.executable,
        "PROJECT": "vibe-devnet-test",
        "PROFILE": "conway",
        "DEVNET_LOG_DIR": str(logs),
        "SEED": "3",
        "CYCLES": "2",
    }
    proc = subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60
    )
    assert proc.returncode != 0
    report = json.loads((logs / "vibe-devnet-test.killcycle/report.json").read_text())
    assert report["ok"] is False and report["seed"] == 3
    assert report["parameters"]["aborted_exit"] == proc.returncode
    assert any("aborted" in f["reason"] for f in report["failures"])


@pytest.mark.parametrize(
    "service", ["vibe-node", "haskell-node-1", "haskell-node-2", "probe", "vibe-relay "]
)
@pytest.mark.parametrize("dry_run", ["1", "0"])
def test_only_the_keyless_services_may_be_killed(
    tmp_path: Path, service: str, dry_run: str
) -> None:
    """vibe-node is the keyed producer and haskell-node-* the oracle: SERVICE
    naming either (or anything but the two keyless relays) exits 2 before any
    docker call, dry run or not.
    """
    proc = _dry_run(
        tmp_path,
        SERVICE=service,
        DRY_RUN=dry_run,
        SEED="1",
        CYCLES="1",
        PROJECT="vibe-devnet-test",
        PROFILE="conway",
        DEVNET_LOG_DIR=str(tmp_path / "logs"),
    )
    assert proc.returncode == 2, proc.stderr
    assert f"SERVICE={service} is not allowed" in proc.stderr
    assert "vibe-relay or vibe-uv-standin" in proc.stderr
    assert proc.stdout == ""
    assert not (tmp_path / "logs").exists()  # stopped before the output directory


def test_dry_run_names_the_profile_and_the_forge_guard(tmp_path: Path) -> None:
    out = _dry_run(tmp_path, SEED="1", CYCLES="1").stdout
    compose = "docker compose -f infra/devnet/docker-compose.yml -p vibe-devnet-dryrun"
    assert f"+ {compose} --profile vibe-relay build devnet-init vibe-relay" in out
    assert f"+ {compose} --profile vibe-relay up -d --no-deps haskell-node-1 haskell-node-2" in out
    assert f"+ {compose} --profile vibe-relay up --no-start --no-deps vibe-relay" in out
    assert "require no --shelley- --bulk-credentials-file" in out
    assert "never 'Node started: receive, serve, forge and chainsel threads'" in out
    # The argv guard comes before vibe's first start, the startup-line guard
    # after it, and both before the first kill.
    argv_guard = out.index("require no --shelley-")
    first_start = out.index("+ docker start <vibe-relay container>")
    assert argv_guard < first_start < out.index("require the startup line")
    assert out.index("require the startup line") < out.index("docker kill")
    standin = _dry_run(tmp_path, SEED="1", CYCLES="1", SERVICE="vibe-uv-standin").stdout
    assert (
        f"+ {compose} --profile vibe-relay --profile standin up --no-start --no-deps"
        " vibe-uv-standin" in standin
    )


@pytest.mark.parametrize("dry_run", ["true", "yes", "2", "1 "])
def test_dry_run_must_be_0_or_1(tmp_path: Path, dry_run: str) -> None:
    """DRY_RUN=true must not mean a real run: anything but 0 or 1 (unset is 0)
    exits 2 before any docker call.
    """
    proc = _dry_run(
        tmp_path,
        DRY_RUN=dry_run,
        SEED="1",
        CYCLES="1",
        PROJECT="vibe-devnet-test",
        PROFILE="conway",
        DEVNET_LOG_DIR=str(tmp_path / "logs"),
    )
    assert proc.returncode == 2, proc.stderr
    assert f"DRY_RUN must be 0 or 1, not '{dry_run}'" in proc.stderr
    assert proc.stdout == ""
    assert not (tmp_path / "logs").exists()


# ---- forge guard, through a fake docker -----------------------------------

# The relay's argv as docker resolves it: the image's entrypoint
# (Config.Entrypoint, whose first word is Path) and the service's command
# (Config.Cmd; Args is the rest of the entrypoint and then the command).
_RELAY_ENTRYPOINT = ["/app/.venv/bin/python", "-m", "vibe.cardano.node"]
_RELAY_ARGV = [
    "run",
    "--config",
    "/env/configuration.yaml",
    "--topology",
    "/env/node-data/node3/topology.json",
    "--database-path",
    "/data/db",
    "--socket-path",
    "/data/node.socket",
    "--host-addr",
    "0.0.0.0",
    "--port",
    "3001",
]
_RELAY_LOG = (
    "2026-12-22 00:00:00,000 vibe.cardano.node.__main__ INFO vibe-node starting "
    "(magic=42, 0.0.0.0:3001, 2 peers, producer=False)\n"
    "2026-12-22 00:00:01,000 vibe.cardano.node.run INFO "
    "Node started: receive, serve and chainsel threads\n"
)
_FORGE_LOG = _RELAY_LOG.replace("serve and chainsel", "serve, forge and chainsel")
# The same startup line with VIBE_LOG_FORMAT=json (logging_config.JsonFormatter).
_RELAY_JSON_LOG = (
    json.dumps(
        {
            "timestamp": "2026-12-22T00:00:01+00:00",
            "level": "INFO",
            "logger": "vibe.cardano.node.run",
            "message": "Node started: receive, serve and chainsel threads",
        }
    )
    + "\n"
)
_ARGV_FORMAT = "{{json .Path}} {{json .Args}} {{json .Config.Entrypoint}} {{json .Config.Cmd}}"

# Answers every docker call killcycle.sh makes up to the first kill, from the
# FAKE_* variables; records each call (one JSON argv per line) in FAKE_CALLS.
# An inspect format of {{json .X}} fields gets only the fields it names, from
# FAKE_FIELDS (a JSON object keyed by field); FAKE_ARGV_RC=1 makes that
# inspect fail.
_FAKE_DOCKER = """\
import json, os, re, sys
a = sys.argv[1:]
with open(os.environ["FAKE_CALLS"], "a") as f:
    f.write(json.dumps(a) + "\\n")
def out(s):
    sys.stdout.write(s)
    sys.exit(0)
if a[:1] == ["compose"]:
    if "cat" in a and "/env/devnet.json" in a:
        out(json.dumps({"testnet_magic": 42}) + "\\n")
    if "/opt/devnet/probe_tip.py" in a:
        tip = {"slot": 300, "hash": "ab" * 32, "block_no": 30}
        out(json.dumps({"tips": {"haskell-node-1": tip, "haskell-node-2": tip}}) + "\\n")
    if "ps" in a:
        out("fakecid\\n")
    sys.exit(0)
if a[:1] == ["inspect"]:
    fmt = a[a.index("-f") + 1]
    if ".Config.Env" in fmt:
        out("VIBE_TRACE_ADD_BLOCK=1\\n")
    names = re.findall(r"[{][{]json [.]([A-Za-z.]+)[}][}]", fmt)
    if names:
        if os.environ.get("FAKE_ARGV_RC") == "1":
            sys.stderr.write("Error: No such object\\n")
            sys.exit(1)
        fields = json.loads(os.environ["FAKE_FIELDS"])
        out(" ".join(json.dumps(fields[n]) for n in names) + "\\n")
    if '"/data"' in fmt:
        out("datavol\\n")
    if '"/env"' in fmt:
        out("envvol\\n")
    if ".Image" in fmt:
        out("sha256:fake\\n")
    if ".State.Running" in fmt:
        out("true\\n")
    sys.exit(1)
if a[:1] == ["logs"]:
    out(os.environ["FAKE_LOG"])
if a[:1] in (["start"], ["rm"]):
    sys.exit(0)
sys.exit(1)  # docker kill, docker run (the checker): never reached by these tests
"""


def _fields(entrypoint: list[str], cmd: list[str]) -> dict[str, object]:
    """The four argv fields docker inspect reports for ENTRYPOINT + CMD."""
    return {
        "Path": entrypoint[0],
        "Args": [*entrypoint[1:], *cmd],
        "Config.Entrypoint": entrypoint,
        "Config.Cmd": cmd,
    }


def _guarded_run(
    tmp_path: Path,
    argv: list[str],
    log: str,
    fields: dict[str, object] | None = None,
    **extra: str,
) -> tuple[subprocess.CompletedProcess[str], dict, list[list[str]]]:
    """killcycle.sh against the fake docker, up to the end of the first sync
    (RESTART_TIMEOUT_S=0: no block is ever adopted, so a run that passes the
    guard ends at "adopted no block before the first kill").
    """
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "docker").write_text(f"#!{sys.executable}\n{_FAKE_DOCKER}")
    (fake / "docker").chmod(0o755)
    logs = tmp_path / "logs"
    logs.mkdir()
    calls = tmp_path / "calls.jsonl"
    env = {
        "PATH": f"{fake}:/usr/bin:/bin",
        "PYTHON": sys.executable,
        "PROJECT": "vibe-devnet-test",
        "PROFILE": "conway",
        "DEVNET_LOG_DIR": str(logs),
        "SEED": "3",
        "CYCLES": "2",
        "POLL_S": "0",
        "RESTART_TIMEOUT_S": "0",
        "STARTUP_TIMEOUT_S": "0",
        "FAKE_CALLS": str(calls),
        "FAKE_FIELDS": json.dumps(fields or _fields(_RELAY_ENTRYPOINT, argv)),
        "FAKE_LOG": log,
        **extra,
    }
    proc = subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=120
    )
    report = json.loads((logs / "vibe-devnet-test.killcycle/report.json").read_text())
    return proc, report, [json.loads(line) for line in calls.read_text().splitlines()]


def _abort_reasons(report: dict) -> list[str]:
    return [f["reason"] for f in report["failures"] if "aborted" in f["reason"]]


def test_a_keyless_relay_passes_the_forge_guard(tmp_path: Path) -> None:
    proc, report, calls = _guarded_run(tmp_path, _RELAY_ARGV, _RELAY_LOG)
    assert proc.returncode == 1
    assert "adopted no block in 0s; no cycles run" in proc.stderr  # past the guard
    assert "forge" not in proc.stderr and "names --" not in proc.stderr
    assert report["ok"] is False and _abort_reasons(report) == []
    assert report["final_tips"]["reason"] == "vibe adopted no block before the first kill"
    assert not any(c[:1] == ["kill"] for c in calls)
    # Every compose call names the vibe-relay profile.
    compose = [c for c in calls if c[:1] == ["compose"]]
    assert compose and all(c[c.index("--profile") + 1] == "vibe-relay" for c in compose)
    assert ["compose", "-f", "infra/devnet/docker-compose.yml", "-p", "vibe-devnet-test"] + [
        "--profile",
        "vibe-relay",
        "up",
        "-d",
        "--no-deps",
        "haskell-node-1",
        "haskell-node-2",
    ] in calls
    # The container is created, not started, and its whole argv (all four
    # fields, this exact format) is inspected before its first start; the
    # environment after it.
    assert ["inspect", "-f", _ARGV_FORMAT, "fakecid"] in calls
    up = calls.index(
        ["compose", "-f", "infra/devnet/docker-compose.yml", "-p", "vibe-devnet-test"]
        + ["--profile", "vibe-relay", "up", "--no-start", "--no-deps", "vibe-relay"]
    )
    argv_at = calls.index(["inspect", "-f", _ARGV_FORMAT, "fakecid"])
    start_at = calls.index(["start", "fakecid"])
    env_at = next(i for i, c in enumerate(calls) if c[:1] == ["inspect"] and ".Config.Env" in c[2])
    assert up < argv_at < start_at < env_at
    # vibe is never started by compose (no "up -d" of it).
    assert not any(c[:1] == ["compose"] and "-d" in c and c[-1] == "vibe-relay" for c in calls)


@pytest.mark.parametrize(
    ("extra", "flag"),
    [
        (["--shelley-kes-key", "/env/pools-keys/pool3/kes.skey"], "--shelley-"),
        (["--shelley-vrf-key", "/env/pools-keys/pool3/vrf.skey"], "--shelley-"),
        (["--shelley-operational-certificate", "/env/pools-keys/pool3/opcert.cert"], "--shelley-"),
        (["--bulk-credentials-file", "/env/bulk.json"], "--bulk-credentials-file"),
    ],
)
def test_a_key_flag_in_the_argv_aborts_before_any_kill(
    tmp_path: Path, extra: list[str], flag: str
) -> None:
    proc, report, calls = _guarded_run(tmp_path, [*_RELAY_ARGV, *extra], _RELAY_LOG)
    assert proc.returncode == 1
    assert f"argv names {flag}" in proc.stderr
    assert report["ok"] is False
    (reason,) = _abort_reasons(report)
    assert reason.startswith("the harness aborted (exit 1): ") and f"names {flag}" in reason
    assert f"names {flag}" in report["final_tips"]["reason"]
    assert not any(c[:1] == ["kill"] for c in calls)
    assert not any(c[:1] == ["logs"] and "--since" in c for c in calls)  # no sync was awaited
    assert ["start", "fakecid"] not in calls  # vibe was never started
    assert ["rm", "-f", "fakecid"] in calls  # the EXIT trap removed the container


@pytest.mark.parametrize("field", ["Path", "Args", "Config.Entrypoint", "Config.Cmd"])
@pytest.mark.parametrize("flag", ["--shelley-kes-key", "--bulk-credentials-file=/env/b.json"])
def test_a_key_flag_in_any_one_argv_field_aborts(tmp_path: Path, field: str, flag: str) -> None:
    """The flag sits in exactly one of the four fields; each must be checked."""
    fields = _fields(_RELAY_ENTRYPOINT, _RELAY_ARGV)
    value = fields[field]
    fields[field] = f"{value} {flag}" if isinstance(value, str) else [*value, flag]
    proc, report, calls = _guarded_run(tmp_path, _RELAY_ARGV, _RELAY_LOG, fields=fields)
    prefix = "--shelley-" if flag.startswith("--shelley-") else "--bulk-credentials-file"
    assert proc.returncode == 1 and f"argv names {prefix}" in proc.stderr
    assert len(_abort_reasons(report)) == 1 and report["ok"] is False
    assert ["start", "fakecid"] not in calls
    assert not any(c[:1] == ["kill"] for c in calls)


def test_a_failing_argv_inspect_aborts(tmp_path: Path) -> None:
    """If docker cannot report the argv the run stops: vibe is never started
    and never killed, and the report is an aborted, failing one.
    """
    proc, report, calls = _guarded_run(tmp_path, _RELAY_ARGV, _RELAY_LOG, FAKE_ARGV_RC="1")
    assert proc.returncode == 1
    assert "cannot inspect vibe-relay's argv" in proc.stderr
    (reason,) = _abort_reasons(report)
    assert "cannot confirm it does not forge" in reason and report["ok"] is False
    assert ["start", "fakecid"] not in calls
    assert not any(c[:1] == ["kill"] for c in calls)
    assert ["rm", "-f", "fakecid"] in calls


def test_the_forge_startup_line_aborts_before_any_kill(tmp_path: Path) -> None:
    proc, report, calls = _guarded_run(tmp_path, _RELAY_ARGV, _FORGE_LOG)
    assert proc.returncode == 1
    assert "started the forge thread" in proc.stderr
    (reason,) = _abort_reasons(report)
    assert "Node started: receive, serve, forge and chainsel threads" in reason
    assert report["ok"] is False
    assert not any(c[:1] == ["kill"] for c in calls)


def test_the_forge_marker_is_matched_whole(tmp_path: Path) -> None:
    """Only the startup line counts: another line saying "forge" does not
    abort, and no startup line at all does (the relay cannot be confirmed).
    """
    noisy = _RELAY_LOG + "x vibe.cardano.node.run INFO forge loop not started (no pool keys)\n"
    proc, report, _calls = _guarded_run(tmp_path, _RELAY_ARGV, noisy)
    assert "adopted no block" in proc.stderr and _abort_reasons(report) == []
    silent = tmp_path / "silent"
    silent.mkdir()
    proc, report, _calls = _guarded_run(silent, _RELAY_ARGV, "starting\n")
    assert proc.returncode == 1 and "printed no startup line in 0s" in proc.stderr
    assert len(_abort_reasons(report)) == 1


@pytest.mark.parametrize(
    "line",
    [
        "x vibe.cardano.node.run INFO Node started: receive, serve and chainsel threads (no)",
        "x vibe.cardano.node.run INFO Node started",
        "x some.logger INFO quoting: Node started: receive, serve and chainsel threads",
        'x INFO {"note": "Node started: receive, serve and chainsel threads"}',
    ],
)
def test_the_keyless_line_must_be_a_whole_message(tmp_path: Path, line: str) -> None:
    """Only the keyless startup line itself passes: a longer message, a
    shorter one, or the string quoted inside another message does not.
    """
    proc, report, calls = _guarded_run(tmp_path, _RELAY_ARGV, line + "\n")
    assert proc.returncode == 1 and "printed no startup line in 0s" in proc.stderr
    assert len(_abort_reasons(report)) == 1
    assert not any(c[:1] == ["kill"] for c in calls)


def test_the_keyless_line_passes_in_the_json_log_format(tmp_path: Path) -> None:
    proc, report, _calls = _guarded_run(tmp_path, _RELAY_ARGV, _RELAY_JSON_LOG)
    assert "adopted no block" in proc.stderr and _abort_reasons(report) == []
    forge = _RELAY_JSON_LOG.replace("serve and chainsel", "serve, forge and chainsel")
    forged = tmp_path / "forge"
    forged.mkdir()
    proc, report, _calls = _guarded_run(forged, _RELAY_ARGV, forge)
    assert "started the forge thread" in proc.stderr and len(_abort_reasons(report)) == 1


def test_the_startup_line_matches_run_py() -> None:
    """The script's two startup lines are the format string in run.py with
    and without its ", forge" argument.
    """
    run_py = (REPO / "packages/vibe-cardano/src/vibe/cardano/node/run.py").read_text()
    assert '"Node started: receive, serve%s and chainsel threads",' in run_py
    assert '", forge" if config.is_block_producer else "",' in run_py
    script = SCRIPT.read_text()
    fmt = "Node started: receive, serve%s and chainsel threads"
    assert f"STARTED_RELAY='{fmt % ''}'" in script
    assert f"STARTED_FORGE='{fmt % ', forge'}'" in script


def test_script_requires_devnet_run_outside_dry_run(tmp_path: Path) -> None:
    proc = subprocess.run(
        ["bash", str(SCRIPT)],
        env={"PATH": "/usr/bin:/bin", "PYTHON": sys.executable},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode != 0 and "devnet-run" in proc.stderr


def test_script_syntax() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
    if shutil.which("shellcheck"):
        subprocess.run(["shellcheck", str(SCRIPT)], check=True)


# ---- compose --------------------------------------------------------------


def _compose() -> dict:
    return yaml.safe_load((DEVNET / "docker-compose.yml").read_text())


def _without_key_flags(argv: list[str]) -> list[str]:
    out, skip = [], False
    for a in argv:
        if skip:
            skip = False
            continue
        if a.startswith("--shelley-"):
            skip = True
            continue
        out.append(a)
    return out


def test_vibe_relay_is_the_keyless_vibe_node() -> None:
    services = _compose()["services"]
    relay, node = services["vibe-relay"], services["vibe-node"]
    assert relay["profiles"] == ["vibe-relay"]
    assert relay["command"] == _without_key_flags(node["command"])
    assert not any(str(a).startswith("--shelley-") for a in relay["command"])
    assert not any("pool" in str(v) for v in relay["volumes"])
    assert not any("pools-keys" in str(a) or ".skey" in str(a) for a in relay["command"])
    # The shared env volume (read-only) also holds pools-keys/, as for
    # vibe-uv-standin: the relay never names a key; the README says so.
    assert "pools-keys" in (DEVNET / "README.md").read_text()
    assert "relay:/data" in relay["volumes"] and "env:/env:ro" in relay["volumes"]
    assert relay["build"] == node["build"] and "target" not in relay["build"]
    assert "entrypoint" not in relay  # the image's: the venv's python -m vibe.cardano.node
    assert relay["restart"] == "no"
    assert relay["environment"]["VIBE_TRACE_ADD_BLOCK"] == "1"
    assert "--socket-path" in relay["command"]
    assert relay["command"][relay["command"].index("--socket-path") + 1] == "/data/node.socket"
    assert "relay" in _compose()["volumes"]


def test_vibe_services_dial_the_topology_roots() -> None:
    """m7.2.10b: every vibe-node service reads its peers from ``--topology``
    (node 3's topology.json, whose local roots init_env.rewrite_topologies
    sets to haskell-node-1 and haskell-node-2), as runNode does (cardano-node
    Run.hs:366-371). No service sets the old ``VIBE_PEERS`` variable.
    """
    services = _compose()["services"]
    for name in ("vibe-node", "vibe-uv-standin", "vibe-relay"):
        command = [str(a) for a in services[name]["command"]]
        assert command[command.index("--topology") + 1] == "/env/node-data/node3/topology.json"
    for name, service in services.items():
        env = service.get("environment") or {}
        assert "VIBE_PEERS" not in env, name
    # No image, compose file or script under infra/ may bring the variable back.
    for path in sorted((DEVNET.parent).rglob("*")):
        if path.is_file() and path.suffix not in {".hs", ".json", ".pcap"}:
            try:
                text = path.read_text()
            except UnicodeDecodeError:
                continue
            assert "VIBE_PEERS" not in text, path.relative_to(DEVNET.parent)


def test_vibe_uv_standin_is_untouched() -> None:
    """memsoak.sh STANDIN=1 depends on its name, argv and uv wrapper."""
    standin = _compose()["services"]["vibe-uv-standin"]
    assert standin["entrypoint"] == [
        "uv",
        "run",
        "--frozen",
        "--no-sync",
        "python",
        "-m",
        "vibe.cardano.node",
    ]
    assert standin["volumes"] == ["env:/env:ro", "standin:/data"]
    assert standin["profiles"] == ["standin"]


def test_compose_config_validates() -> None:
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")
    probe = subprocess.run(["docker", "compose", "version"], capture_output=True, timeout=30)
    if probe.returncode != 0:
        pytest.skip("docker compose is not available")
    base = ["docker", "compose", "-f", str(DEVNET / "docker-compose.yml"), "-p", "vibe-kc-check"]
    subprocess.run([*base, "--profile", "vibe-relay", "config", "-q"], check=True, timeout=60)
    profiles = subprocess.run(
        [*base, "config", "--profiles"], check=True, capture_output=True, text=True, timeout=60
    ).stdout.split()
    assert "vibe-relay" in profiles


# ---- host helper ----------------------------------------------------------


def _p(n: int, tag: str = "a") -> Point:
    return Point(n * 10, f"{tag}{n:063d}", n)


def _ev(headers: list[Point], prev: str, rollback: int = 0, inter: Point | None = None):
    kind = "SwitchedToAFork" if rollback else "AddedToCurrentChain"
    return AddBlockEvent(kind, headers[-1], tuple(headers), prev, rollback, inter)


def test_replay_follows_extensions_forks_and_restarts() -> None:
    a1, a2, a3 = _p(1), _p(2), _p(3)
    b2, b3, b4 = _p(2, "b"), _p(3, "b"), _p(4, "b")
    events = [
        _ev([a1], killcycle.GENESIS_PREV),
        _ev([a2], a1.hash),
        _ev([a3], a2.hash),
        _ev([b2, b3, b4], a1.hash, rollback=2, inter=a1),
    ]
    r = replay(events)
    assert r.selected == [a1, b2, b3, b4] and r.tip == b4
    assert set(r.adopted) == {p.hash for p in (a1, a2, a3, b2, b3, b4)}
    assert r.fork_switches == 1 and r.resets == 0
    assert r.dropped == {a2.hash, a3.hash}  # cut off by the fork switch
    # An event after an unknown block restarts the rebuilt chain; the old
    # chain's blocks are NOT dropped (nothing shows they left it).
    c9 = _p(9, "c")
    r = replay([*events, _ev([c9], _p(8, "c").hash)])
    assert r.selected == [c9] and r.resets == 1 and r.unlinked == 1 and len(r.adopted) == 7
    assert r.dropped == {a2.hash, a3.hash}


def test_replay_joins_a_restart_through_parent_links() -> None:
    a1, a2, a3 = _p(1), _p(2), _p(3)
    b3 = _p(3, "b")
    base = [_ev([a1], killcycle.GENESIS_PREV), _ev([a2], a1.hash), _ev([a3], a2.hash)]
    # The next run follows a2, known from the trace but no longer... still on
    # the chain: a plain cut, a3 dropped.
    r = replay([*base, _ev([b3], a2.hash)])
    assert r.selected == [a1, a2, b3] and r.dropped == {a3.hash} and r.resets == 0
    # Switch back to a3's branch: a3 is adopted again, so no longer dropped.
    a4 = _p(4)
    r = replay([*base, _ev([b3], a2.hash), _ev([a3, a4], a2.hash, rollback=1, inter=a2)])
    assert r.selected == [a1, a2, a3, a4] and r.dropped == {b3.hash}
    # A run whose first event follows an untraced block u (a2's child, read
    # from the VolatileDB): the replay walks u -> a2, cuts after a2 (a3
    # dropped) and keeps u on the chain.
    u, c4 = _p(3, "u"), _p(4, "c")
    vol = {u.hash: (a2.hash, u)}
    r = replay([*base, _ev([c4], u.hash)], parent_of=vol.get)
    assert r.selected == [a1, a2, u, c4] and r.dropped == {a3.hash}
    assert r.resets == 1 and r.unlinked == 0
    # Without the parent link the runs cannot be joined: nothing is dropped.
    r = replay([*base, _ev([c4], u.hash)])
    assert r.selected == [c4] and r.dropped == set() and r.unlinked == 1
    # A walk to genesis that never meets the chain: all of it left.
    g1 = _p(1, "g")
    vol = {g1.hash: (killcycle.GENESIS_PREV, g1)}
    r = replay([*base, _ev([_p(2, "g")], g1.hash)], parent_of=vol.get)
    assert r.dropped == {a1.hash, a2.hash, a3.hash} and r.unlinked == 0


def test_resync_and_convergence_decisions() -> None:
    before, h = _p(5), _p(7, "h")
    assert decide_resynced(None, _p(1), [h, h])
    assert not decide_resynced(before, None, [h, h])
    assert not decide_resynced(before, before, [h, h])
    assert decide_resynced(before, _p(6), [h, h])
    assert decide_resynced(before, before, [before, h])  # equal to a Haskell tip
    assert resync_reason(None, _p(1), []) == "first"
    assert resync_reason(before, _p(6), []) == "past"
    assert resync_reason(before, before, [before]) == "haskell-tip"
    assert resync_reason(before, before, [h]) is None
    # The bar: the restored tip when it is past the trace (an untraced block).
    assert resync_bar(before, _p(6, "u")) == _p(6, "u")
    assert resync_bar(before, _p(4)) == before
    assert resync_bar(before, None) == before and resync_bar(None, before) == before
    # The restored, untraced block alone is not a resync.
    assert not decide_resynced(resync_bar(before, _p(6, "u")), _p(6, "u"), [h, h])
    assert decide_converged(h, [h, h])
    assert not decide_converged(h, [h, _p(7, "x")])
    assert not decide_converged(h, [h])
    assert not decide_converged(None, [h, h])


def test_exit_codes_and_signals() -> None:
    assert signal_number("KILL") == signal_number("SIGKILL") == signal_number("9") == 9
    assert expected_exit_codes("KILL", False) == [137]
    assert expected_exit_codes("TERM", True) == [137]  # forced after STOP_TIMEOUT_S
    assert expected_exit_codes("TERM", False) == [143, 0]
    with pytest.raises(KeyError):
        signal_number("NOPE")


def test_cycle_and_report_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    check = tmp_path / "check.json"
    check.write_text(json.dumps({"verdict": "pass", "counts": {"missing": 0}}))
    resync = tmp_path / "resync.json"
    resync.write_text(
        json.dumps(
            {"resynced": True, "reason": "past", "vibe_tip": _p(6).to_json(), "via": "probe"}
        )
    )
    run_log = tmp_path / "run.log"
    run_log.write_text(
        "x INFO TraceAddBlockEvent.AddedToCurrentChain "
        + json.dumps(
            {"newtip": [50, _p(5).hash, 5], "headers": [[50, _p(5).hash, 5]], "prev": "aa"}
        )
        + "\n"
    )
    cycles = tmp_path / "cycles.jsonl"
    tip = json.dumps(_p(5).to_json())
    lines = []
    for i, resync_s in ((1, "3.5"), (2, "-1")):
        assert (
            killcycle.main(
                [
                    "cycle",
                    "--cycle",
                    str(i),
                    "--sleep",
                    "12.5",
                    "--signal",
                    "KILL",
                    "--kill-at",
                    "2026-12-22T00:00:00.000Z",
                    "--exit-code",
                    "137",
                    "--running-at-kill",
                    "1",
                    "--run-log",
                    str(run_log),
                    "--run-start",
                    str(resync),
                    "--resync-bar",
                    tip,
                    "--tip-before",
                    tip,
                    "--check",
                    str(check),
                    "--check-rc",
                    "0",
                    "--resync-s",
                    resync_s,
                    "--resync",
                    str(resync),
                ]
            )
            == 0
        )
        lines.append(capsys.readouterr().out)
    cycles.write_text("".join(lines))
    first = json.loads(lines[0])
    assert first["check"]["verdict"] == "pass" and first["restart_to_resync_s"] == 3.5
    assert first["tip_before_kill"] == _p(5).to_json() and first["exit_code"] == 137
    assert first["exit_ok"] and first["running_at_kill"] is True and first["run_events"] == 1
    assert first["run_resync_reason"] == "past" and first["resync_bar"] == _p(5).to_json()
    assert json.loads(lines[1])["restart_to_resync_s"] is None

    final = tmp_path / "final.json"
    final.write_text(json.dumps({"converged": True, "running_at_end": True}))
    out = tmp_path / "report.json"
    rc = killcycle.main(
        [
            "report",
            "--cycles",
            str(cycles),
            "--final",
            str(final),
            "--out",
            str(out),
            "--param",
            "seed=7",
            "--param",
            "cycles=2",
        ]
    )
    capsys.readouterr()
    report = json.loads(out.read_text())
    assert rc == 1 and not report["ok"]  # cycle 2 never resynced
    assert report["seed"] == 7
    assert report["counts"] == {
        "cycles_planned": 2,
        "cycles_run": 2,
        "check_passed": 2,
        "check_failed": 0,
        "check_errors": 0,
        "resync_timeouts": 1,
        "died_on_its_own": 0,
        "untraced_runs": 0,
        "traced_events": 2,
    }
    assert report["failures"][0]["cycle"] == 2
    assert report["restart_to_resync_s"]["max"] == 3.5


def test_report_ok_and_failed_check() -> None:
    ok = {
        "check": {"verdict": "pass"},
        "restart_to_resync_s": 2.0,
        "running_at_kill": True,
        "exit_ok": True,
        "run_events": 3,
        "run_resync_reason": "past",
    }
    bad = {**ok, "check": {"verdict": "fail", "details": {"missing": [1]}}}
    final = {"converged": True, "running_at_end": True}
    assert build_report([{**ok, "cycle": 1}], final, {"cycles": 1})["ok"]
    r = build_report([{**ok, "cycle": 1}, {**bad, "cycle": 2}], final, {"cycles": 2})
    assert not r["ok"] and r["counts"]["check_failed"] == 1
    assert not build_report([{**ok, "cycle": 1}], {**final, "converged": False}, {"cycles": 1})[
        "ok"
    ]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"running_at_kill": False}, "not running at the kill"),
        ({"exit_ok": False, "exit_code": 1}, "not running at the kill"),
        ({"run_events": 0}, "traced no adoption"),
    ],
)
def test_report_fails_a_crash_or_an_untraced_run(change: dict, reason: str) -> None:
    ok = {
        "cycle": 1,
        "check": {"verdict": "pass"},
        "restart_to_resync_s": 2.0,
        "running_at_kill": True,
        "exit_ok": True,
        "run_events": 3,
        "run_resync_reason": "past",
    }
    final = {"converged": True, "running_at_end": True}
    r = build_report([ok, {**ok, "cycle": 2, **change}], final, {"cycles": 2})
    assert not r["ok"] and any(reason in f["reason"] for f in r["failures"])


def test_report_fails_an_empty_trace_a_stopped_node_or_an_abort() -> None:
    c = {
        "cycle": 1,
        "check": {"verdict": "pass"},
        "restart_to_resync_s": 2.0,
        "running_at_kill": True,
        "exit_ok": True,
        "run_events": 0,
        "run_resync_reason": "haskell-tip",  # an untraced run is allowed ...
    }
    final = {"converged": True, "running_at_end": True}
    r = build_report([c], final, {"cycles": 1})
    assert not r["ok"]  # ... but not a run where nothing was ever traced
    assert any("no adoption was traced" in f["reason"] for f in r["failures"])
    traced = {**c, "run_events": 2}
    assert build_report([traced], final, {"cycles": 1})["ok"]
    assert not build_report([traced], {"converged": True}, {"cycles": 1})["ok"]
    assert not build_report([traced], final, {"cycles": 1, "aborted_exit": 1})["ok"]


# ---- probe_tip.py -----------------------------------------------------------


def _load_probe():
    sys.path.insert(0, str(DEVNET / "scripts"))
    try:
        spec = importlib.util.spec_from_file_location("probe_tip", DEVNET / "scripts/probe_tip.py")
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(DEVNET / "scripts"))


def _cbor(x: object) -> bytes:
    def head(major: int, n: int) -> bytes:
        if n < 24:
            return bytes([major << 5 | n])
        return bytes([major << 5 | 27]) + struct.pack(">Q", n)

    if isinstance(x, bool):
        return b"\xf5" if x else b"\xf4"
    if isinstance(x, int):
        return head(0, x)
    if isinstance(x, bytes):
        return head(2, len(x)) + x
    if isinstance(x, list):
        return head(4, len(x)) + b"".join(_cbor(i) for i in x)
    raise TypeError(type(x))


def _fake_node(tip_slot: int, tip_hash: bytes, tip_block: int) -> tuple[socket.socket, int]:
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def serve() -> None:
        conn, _ = srv.accept()
        with conn:
            for reply_proto, reply in (
                (0, [1, 14, [42, False, 0, False]]),  # MsgAcceptVersion
                (2, [5, [], [[tip_slot, tip_hash], tip_block]]),  # MsgIntersectFound
            ):
                hdr = conn.recv(8, socket.MSG_WAITALL)
                _ts, _proto, length = struct.unpack(">IHH", hdr)
                conn.recv(length, socket.MSG_WAITALL)
                payload = _cbor(reply)
                conn.sendall(struct.pack(">IHH", 0, 0x8000 | reply_proto, len(payload)) + payload)

    threading.Thread(target=serve, daemon=True).start()
    return srv, srv.getsockname()[1]


def test_probe_tip_reads_the_intersect_found_tip() -> None:
    probe = _load_probe()
    srv, port = _fake_node(1234, b"\xab" * 32, 77)
    try:
        got = probe.tip_of("127.0.0.1", port, 42)
    finally:
        srv.close()
    assert got == {"slot": 1234, "hash": "ab" * 32, "block_no": 77}
    assert killcycle._probe_tips(None) == {}


def test_empty_chain_tips_are_no_tip(tmp_path: Path) -> None:
    """vibe-node answers an empty chain with the all-zero hash at slot 0, not
    TipGenesis: that is no tip, so it can never count as a resync.
    """
    f = tmp_path / "tips.json"
    zero = {"slot": 0, "hash": "00" * 32, "block_no": 0}
    f.write_text(
        json.dumps(
            {
                "tips": {
                    "vibe-relay": zero,
                    "haskell-node-1": {"origin": True, "block_no": 0},
                    "haskell-node-2": {"error": "connect: refused"},
                }
            }
        )
    )
    tips = killcycle._probe_tips(f)
    assert tips == {"vibe-relay": None, "haskell-node-1": None, "haskell-node-2": None}
    assert killcycle.main(["resynced", "--probe", str(f), "--before", "null"]) == 1


def test_probe_tip_reports_unreachable_nodes() -> None:
    probe = _load_probe()
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert "error" in probe.tip_of("127.0.0.1", port, 42)
