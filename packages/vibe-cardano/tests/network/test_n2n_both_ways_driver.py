"""The M7.7.4e soak driver ``infra/devnet/scripts/n2n_both_ways.sh``, checked locally.

No devnet runs here: a fake ``docker`` on ``PATH`` answers the driver's calls
from synthetic logs, so the tests check the control flow (battery mode, the
SKIP_SETUP, SKIP_PRECAPTURE and PRECAPTURE_ONLY switches, the SOAK_START and
SOAK_END marks, the window passed to ``docker compose logs``) and the soak
verdict over each needle (M7.7.4c StIdle, the M7.7.5 keep-alive StClient and
DecoderFailure, the redial count, the follower checks, the M7.7.7d
legacy-server needles in the Haskell logs).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / "infra/devnet/scripts/n2n_both_ways.sh"
OVERRIDE = REPO / "infra/devnet/docker-compose.relay-alias.yml"

FAKE_DOCKER = """#!{python}
import json, os, sys
from pathlib import Path
d = Path(os.environ["FAKE_DIR"])
args = sys.argv[1:]
with open(d / "calls.log", "a") as f:
    f.write(" ".join(args) + "\\n")
line = " ".join(args)
def out(s):
    sys.stdout.write(s)
    sys.exit(0)
if args[0] == "inspect":
    if "State.Running" in line:
        out("true\\n")
    out({{"cid-h1": "192.0.2.11 ", "cid-h2": "192.0.2.12 "}}.get(args[-1], "") + "\\n")
if "probe" in args:
    if (d / "probe-fails").exists():
        sys.exit(1)
    out(json.dumps({{"testnet_magic": 42}}))
if "config" in args:
    out(json.dumps({{"services": {{"vibe-relay": {{"networks": {{"default": {{"aliases": ["vibe-node"]}}}}}},
                                 "vibe-cli": {{}}}}}}))
if "ps" in args:
    svc = args[-1]
    if svc == "vibe-relay":
        if "-aq" in args or (d / "relay-up").exists():
            out("cid-relay\\n")
        out("")
    out({{"haskell-node-1": "cid-h1\\n", "haskell-node-2": "cid-h2\\n"}}[svc])
if "up" in args and "vibe-relay" in args:
    (d / "relay-up").touch()
    out("")
if "logs" in args:
    out((d / ("vibe.log" if "vibe-relay" in args else "haskell.log")).read_text())
if "exec" in args:
    out("cardano-node 11.2.4 - linux-x86_64\\n" if "--version" in args else "")
if "devnet-tests" in args and (d / "capture-fails").exists():
    sys.exit(1)
sys.exit(0)
"""

CLEAN_VIBE = """\
Node started: receive, serve and chainsel threads
Peer haskell-node-1:3001 connecting
Peer haskell-node-2:3001 connecting
Peer ('192.0.2.11', 40001) connected (inbound)
Peer ('192.0.2.12', 40002) connected (inbound)
ChainSync.Server.RollBack: to_slot=0
ChainSync.Server.RollBack: to_slot=0
N2C handshake accepted: version 20
"""
CLEAN_HASKELL = 'haskell-node-1  | {"at":"2020-01-01T00:00:00.00Z","ns":"old"}\n'


def _run(tmp_path: Path, vibe: str = CLEAN_VIBE, haskell: str = CLEAN_HASKELL, **env: str):
    fake = tmp_path / "fake"
    (fake / "bin").mkdir(parents=True, exist_ok=True)
    shim = fake / "bin" / "docker"
    shim.write_text(FAKE_DOCKER.format(python=sys.executable))
    shim.chmod(0o755)
    (fake / "vibe.log").write_text(vibe)
    (fake / "haskell.log").write_text(haskell)
    logs = tmp_path / "logs"
    full = {
        "PATH": f"{fake / 'bin'}:{os.environ['PATH']}",
        "FAKE_DIR": str(fake),
        "PROJECT": "devnet-test",
        "DEVNET_LOG_DIR": str(logs),
        "DURATION": "1",
        "POLL_S": "0",
        **env,
    }
    for name in env.get("_touch", "").split():
        (fake / name).touch()
    full.pop("_touch", None)
    proc = subprocess.run(
        ["bash", str(SCRIPT)], cwd=REPO, env=full, capture_output=True, text=True, timeout=120
    )
    calls = (fake / "calls.log").read_text().splitlines() if (fake / "calls.log").exists() else []
    return proc, calls, logs


def _battery(tmp_path: Path, **env: str) -> dict[str, str]:
    # SKIP_SETUP is left out on purpose: a battery implies it.
    return {"BATTERY_DIR": str(tmp_path), "SKIP_PRECAPTURE": "1", **env}


def test_battery_soak_passes_and_marks_the_window(tmp_path: Path) -> None:
    proc, calls, out = _run(tmp_path, **_battery(tmp_path))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    summary = json.loads((out / "summary.json").read_text())
    marks = json.loads((out / "marks.json").read_text())
    assert summary["verdict"] == "pass"
    assert summary["redials"] == 0 and summary["chainsync_server_rollbacks"] == 2
    assert marks["SOAK_START"] == summary["SOAK_START"] < marks["SOAK_END"] == summary["SOAK_END"]
    assert marks["SOAK_START"].endswith("Z") and len(marks["SOAK_START"]) == 24
    assert (out / "summary.txt").read_text().rstrip().endswith("PASS")
    assert (out / "vibe-relay.log").exists() and (out / "haskell-nodes.log").exists()
    # The runner owns the setup: plain `docker compose`, no build, no init, no Haskell up.
    compose = [c for c in calls if c.startswith("compose ")]
    assert compose and all(
        c.startswith("compose --profile ") or c.split()[1] in ("exec", "ps", "logs")
        for c in compose
    )
    assert not any(" -f " in f" {c} " or " -p " in f" {c} " for c in compose)
    assert not any("build" in c.split() or "devnet-init" in c.split() for c in calls)
    ups = [c for c in calls if "up" in c.split()]
    assert ups == ["compose --profile vibe-relay up -d --no-deps vibe-relay"]
    assert not any("devnet-tests" in c for c in calls)
    logs = [c for c in calls if " logs " in f" {c} "]
    assert len(logs) == 2
    assert all(f"--since {marks['SOAK_START']} --until {marks['SOAK_END']}" in c for c in logs)


NEEDLES = [
    (
        "vibe",
        "Responder haskell-node-1:3001: chain-sync error, closing the connection: "
        "ExceededTimeLimit: ExceededTimeLimit (<ChainSyncState.StIdle: 1>)",
        "M7.7.4c no StIdle time-out",
    ),
    (
        "vibe",
        "Responder haskell-node-2:3001: keep-alive error, closing the connection: "
        "ExceededTimeLimit: ExceededTimeLimit (<KeepAliveState.StClient: 'client'>)",
        "M7.7.5 no StClient time-out or DecoderFailure",
    ),
    (
        "haskell",
        'haskell-node-1  | {"data":{"reason":{"kind":"ProtocolLimitFailure","agency":"SingClient"}}}',
        "M7.7.5 no StClient time-out or DecoderFailure",
    ),
    (
        "vibe",
        "Initiator haskell-node-1:3001: block-fetch error, closing the connection: "
        "DecoderFailure: DecoderFailure (<BlockFetchState.BFStreaming: 3>) bad",
        "M7.7.5 no StClient time-out or DecoderFailure",
    ),
    ("vibe", "Peer haskell-node-2:3001 connecting", "one dial per Haskell node"),
    ("vibe", "ChainFollower.FollowerNoLongerInMem: follower=3 slot=12", "follower checks"),
    ("vibe", "ChainFollower.ImmutableTipNotOnMemChain: follower=3 slot=12", "follower checks"),
    ("vibe", "Peer ('192.0.2.11', 40003) connected (inbound)", "follower checks"),
    (
        "haskell",
        'haskell-node-2  | {"data":{"kind":"ChainSyncClientResult","result":'
        '"RolledBackPastIntersection (Point 10) (Our ...) (Their ...)"}}',
        "M7.7.7d legacy-server needles",
    ),
    (
        "haskell",
        'haskell-node-1  | {"data":"InvalidRollForward"}',
        "M7.7.7d legacy-server needles",
    ),
    (
        "haskell",
        'haskell-node-1  | {"data":"ExceededTimeLimit (ChainSync) ServerAgency '
        '(SingNext SingMustReply)"}',
        "M7.7.7d legacy-server needles",
    ),
    ("vibe", "Traceback (most recent call last):", "no traceback"),
    (
        "vibe",
        "ConnectionError: handshake outcome HandshakeRefused(version=14)",
        "no handshake failure",
    ),
    (
        "vibe",
        "N2N inbound ('192.0.2.11', 40005): handshake failed: "
        "HandshakeProtocolError(kind='VersionMismatch')",
        "no handshake failure",
    ),
]


@pytest.mark.parametrize(("side", "line", "check"), NEEDLES)
def test_each_needle_fails_the_soak(tmp_path: Path, side: str, line: str, check: str) -> None:
    logs = {"vibe": CLEAN_VIBE, "haskell": CLEAN_HASKELL}
    logs[side] += line + "\n"
    proc, _calls, out = _run(tmp_path, logs["vibe"], logs["haskell"], **_battery(tmp_path))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    summary = json.loads((out / "summary.json").read_text())
    assert summary["verdict"] == "fail"
    assert summary["reason"] == check
    assert summary["checks"][check] is False


def test_haskell_lines_outside_the_window_do_not_count(tmp_path: Path) -> None:
    old = (
        'haskell-node-1  | {"at":"2020-01-01T00:00:00.00Z","data":"RolledBackPastIntersection"}\n'
    )
    proc, _calls, out = _run(tmp_path, haskell=CLEAN_HASKELL + old, **_battery(tmp_path))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (
        json.loads((out / "summary.json").read_text())["haskell_rolled_back_past_intersection"]
        == 0
    )


def test_precapture_only_runs_the_three_captures(tmp_path: Path) -> None:
    proc, calls, out = _run(
        tmp_path, BATTERY_DIR=str(tmp_path), SKIP_SETUP="1", PRECAPTURE_ONLY="1"
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads((out / "summary.json").read_text())["verdict"] == "pass"
    tests = [c for c in calls if "devnet-tests" in c]
    assert [t.split()[-1] if "test_mux" not in t else "test_mux_teardown" for t in tests] == [
        "/out/n2n_handshake.json",
        "/out/mux_teardown.json",
        "test_mux_teardown",
    ]
    assert not any("vibe-relay" in c for c in calls)
    assert not (out / "marks.json").exists()


def test_precapture_failure_fails_the_step(tmp_path: Path) -> None:
    proc, _calls, out = _run(
        tmp_path,
        BATTERY_DIR=str(tmp_path),
        SKIP_SETUP="1",
        PRECAPTURE_ONLY="1",
        _touch="capture-fails",
    )
    assert proc.returncode == 1
    assert json.loads((out / "summary.json").read_text())["verdict"] == "fail"


def test_running_relay_and_setup_errors_are_void(tmp_path: Path) -> None:
    proc, calls, out = _run(tmp_path, **_battery(tmp_path), _touch="relay-up")
    assert proc.returncode == 2
    assert "already running" in json.loads((out / "summary.json").read_text())["reason"]
    assert not any("up" in c.split() for c in calls)
    proc, _calls, out = _run(tmp_path / "b", **_battery(tmp_path), _touch="probe-fails")
    assert proc.returncode == 2
    summary = json.loads((out / "summary.json").read_text())
    assert summary["verdict"] == "void" and "setup error" in summary["reason"]


def test_by_hand_keeps_the_defaults(tmp_path: Path) -> None:
    proc, calls, logs = _run(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = logs / "devnet-test.n2n"
    assert json.loads((out / "summary.json").read_text())["verdict"] == "pass"
    base = (
        "compose -f infra/devnet/docker-compose.yml -f infra/devnet/docker-compose.relay-alias.yml "
        "-p devnet-test"
    )
    assert all(c.startswith(base) or c.startswith("inspect") for c in calls)
    assert any(c == f"{base} build devnet-init" for c in calls)
    assert any(c == f"{base} up -d haskell-node-1 haskell-node-2" for c in calls)
    assert sum("run" in c.split() and "devnet-tests" in c for c in calls) == 3
    assert 'DURATION="${DURATION:-4500}"' in SCRIPT.read_text()


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker not installed")
def test_override_gives_the_relay_its_alias() -> None:
    proc = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            "infra/devnet/docker-compose.yml",
            "-f",
            str(OVERRIDE),
            "-p",
            "n2n-config-check",
            "--profile",
            "vibe-relay",
            "--profile",
            "vibe-cli",
            "config",
            "--format",
            "json",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        pytest.skip(f"docker compose config unavailable: {proc.stderr.strip()[:200]}")
    services = json.loads(proc.stdout)["services"]
    assert "vibe-node" in services["vibe-relay"]["networks"]["default"]["aliases"]
    assert services["vibe-cli"]["entrypoint"] == ["cardano-cli"]


def test_a_battery_refuses_setup(tmp_path: Path) -> None:
    proc, calls, out = _run(tmp_path, **_battery(tmp_path, SKIP_SETUP="0"))
    assert proc.returncode == 2, proc.stdout + proc.stderr
    summary = json.loads((out / "summary.json").read_text())
    assert summary["verdict"] == "void" and "SKIP_SETUP=0 in a battery" in summary["reason"]
    assert not calls  # no build, no init, no up
