"""The M7.8.1e C1 CASES driver (``infra/devnet/scripts/n2c_c1_cases.py``), without a devnet.

The driver runs the M7.8.1c handshake cases with cardano-cli against
vibe-relay's N2C socket inside a running devnet and judges them against the
frozen Haskell half (``vectors/network/n2c_cli_haskell.json``). Here a fake
``docker`` on ``PATH`` plays the devnet: it answers ``compose ps``/``exec``/
``config``/``logs`` and the cli runs from a scenario, records every call, and
appends the inbound_server.py line each case's handshake gives to a fake
vibe-relay log. Checked: the verdicts (pass, fail, void) and their exit codes,
both cli modes (the compose ``vibe-cli`` service and the ``docker run``
fallback with the relay volume read-only), that every case runs by ``docker
exec`` in the one detached cli container and never by ``compose run`` (whose
stderr newline on a non-zero exit made every refusal differ), that the
container is removed when the driver ends, void included, that the driver
never starts, stops or restarts a service and never sends a wrong-magic
handshake to the Haskell node, and the scrub.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
DRIVER = REPO / "infra/devnet/scripts/n2c_c1_cases.py"
FROZEN = json.loads((REPO / "tests/conformance/vectors/network/n2c_cli_haskell.json").read_text())
HASKELL = {c["label"]: c for c in FROZEN["cases"]}
CLI = "fakecli0123"  # the container id the fake docker's ``run -d`` prints
TIP = {"block": 9, "epoch": 0, "era": "Conway", "hash": "ab" * 32, "slot": 400}

FAKE_DOCKER = r"""
import datetime, json, os, sys
d = os.environ["FAKE_DOCKER_DIR"]
sc = json.load(open(os.path.join(d, "scenario.json")))
argv = sys.argv[1:]
CLI = "fakecli0123"
with open(os.path.join(d, "calls.jsonl"), "a") as f:
    f.write(json.dumps(argv) + "\n")
def now():
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
def out(text="", err="", code=0):
    sys.stdout.write(text); sys.stderr.write(err); sys.exit(code)
if "cardano-cli" in argv:
    args = argv[argv.index("cardano-cli") + 1:]
    if argv[:2] == ["compose", "--profile"] and "exec" in argv:
        out(json.dumps(sc["haskell_tip"]))
    label = next(lbl for lbl, a in sc["cases"].items() if a == args)
    r = sc["vibe"][label]
    if r.get("line"):
        with open(os.path.join(d, "log.jsonl"), "a") as f:
            f.write(json.dumps([now(), r["line"]]) + "\n")
    out(r["stdout"], r["stderr"], r["exit_code"])
if "run" in argv and "-d" in argv:
    out(CLI + "\n")
if argv[:3] == ["rm", "-f", CLI]:
    out()
if "ps" in argv:
    # "vibe_after_ps": vibe-relay is missing from the first N `ps` answers.
    n = len([1 for line in open(os.path.join(d, "calls.jsonl")) if '"ps"' in line])
    running = [s for s in sc["running"] if s != "vibe-relay" or n > sc.get("vibe_after_ps", 0)]
    out("\n".join(running) + "\n")
if "exec" in argv and "cat" in argv:
    out(json.dumps({"testnet_magic": sc["magic"]}))
if "config" in argv and "--services" in argv:
    out("\n".join(sc["services"]) + "\n")
if "config" in argv:
    out(json.dumps({"volumes": {"relay": {"name": "proj_relay"}}}))
if "logs" in argv:
    since = argv[argv.index("--since") + 1]
    rows = [json.loads(x) for x in open(os.path.join(d, "log.jsonl"))] if os.path.exists(os.path.join(d, "log.jsonl")) else []
    out("".join(f"vibe.cardano.node.inbound_server INFO {line}\n" for ts, line in rows if ts >= since))
out(err=f"fake docker: unexpected {argv}", code=99)
"""


def _load():
    spec = importlib.util.spec_from_file_location("n2c_c1_cases_under_test", DRIVER)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


drv = _load()


def _vibe_like_haskell() -> dict:
    """Answers from vibe equal to the frozen Haskell half, seen at /vibe/node.socket."""
    rows = {}
    for label, case in drv.capture.CASES.items():
        if label == "submit-wrong-magic":
            continue
        h = HASKELL[label]
        args = [drv.SOCK if a == drv.capture.SOCKET else a for a in case]
        rows[label] = {
            "stdout": h["stdout"].replace(drv.capture.SOCKET, drv.SOCK),
            "stderr": h["stderr"].replace(drv.capture.SOCKET, drv.SOCK),
            "exit_code": h["exit_code"],
            "line": drv.expected_line(args, 42),
        }
    # Protocol 7 fails closed on the legacy path: the cli's query fails after an accept.
    rows["query-tip"].update(stdout="", stderr="cardano-cli: MuxError ...\n", exit_code=1)
    return rows


def _run(
    tmp_path: Path, env_over: dict | None = None, **over
) -> tuple[int, dict, list[list[str]]]:
    tmp_path.mkdir(exist_ok=True)
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "docker").write_text(f"#!{sys.executable}\n{FAKE_DOCKER}")
    (fake / "docker").chmod(0o755)
    cases = {
        lbl: [drv.SOCK if a == drv.capture.SOCKET else a for a in case]
        for lbl, case in drv.capture.CASES.items()
    }
    scenario = {
        "running": ["devnet-init", "haskell-node-1", "haskell-node-2", "vibe-relay"],
        "services": ["haskell-node-1", "vibe-relay", "vibe-cli"],
        "magic": 42,
        "haskell_tip": TIP,
        "cases": cases,
        "vibe": _vibe_like_haskell(),
    }
    for key, val in over.items():
        if key == "vibe":
            for label, upd in val.items():
                scenario["vibe"][label].update(upd)
        else:
            scenario[key] = val
    (tmp_path / "scenario.json").write_text(json.dumps(scenario))
    log_dir = tmp_path / "step"
    log_dir.mkdir()
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")},
        "PATH": f"{fake}{os.pathsep}{os.environ['PATH']}",
        "FAKE_DOCKER_DIR": str(tmp_path),
        "DEVNET_LOG_DIR": str(log_dir),
        "PROJECT": "proj",
        "LOG_SETTLE_S": "0",
        **(env_over or {}),
    }
    p = subprocess.run([sys.executable, str(DRIVER)], env=env, capture_output=True, text=True)
    summary = json.loads((log_dir / "summary.json").read_text())
    calls = [json.loads(x) for x in (tmp_path / "calls.jsonl").read_text().splitlines()]
    return p.returncode, summary, calls


def _assert_read_only(calls: list[list[str]]) -> None:
    starts = [c for c in calls if "run" in c]
    assert len(starts) == 1, starts  # the one cli container
    assert {"-d", "--rm"} <= set(starts[0]) and starts[0][-1] == "infinity", starts[0]
    assert calls[-1] == ["rm", "-f", CLI], calls[-1]  # removed when the driver ends
    for argv in calls[:-1]:
        assert not {"up", "restart", "stop", "start", "down", "kill", "rm", "create"} & set(argv)
        if argv[:2] == ["exec", CLI]:  # the cli container
            assert argv[2] == "timeout", argv
        elif "exec" in argv:  # only `cat` and a right-magic `query tip` reach haskell-node-1
            right_magic_tip = ["--testnet-magic", "42", "--socket-path", "/data/node.socket"]
            assert "cat" in argv or argv[-4:] == right_magic_tip, argv
        if "cardano-cli" in argv and argv[0] != "exec":  # never `compose run` per case
            assert argv[:2] == ["compose", "--profile"] and "exec" in argv, argv


def test_all_cases_pass_through_the_vibe_cli_service(tmp_path: Path) -> None:
    code, summary, calls = _run(tmp_path)
    assert (code, summary["verdict"]) == (0, "pass"), summary
    assert summary["magic"] == 42
    assert sorted(summary["cases"]) == sorted(set(drv.capture.CASES) - {"submit-wrong-magic"})
    start = next(c for c in calls if "run" in c)
    assert start[start.index("run") :] == [
        "run",
        "-d",
        "--rm",
        "--no-deps",
        "--entrypoint",
        "sleep",
        "vibe-cli",
        "infinity",
    ]
    assert len([c for c in calls if c[:2] == ["exec", CLI] and "cardano-cli" in c]) == 7
    _assert_read_only(calls)
    cases = json.loads((tmp_path / "step/cases.json").read_text())["cases"]
    assert {r["label"]: r["vibe"]["expected_line"] for r in cases}["ping-query-wrong-magic"] == (
        "N2C handshake refused"
    )


def test_docker_run_fallback_mounts_the_relay_volume_read_only(tmp_path: Path) -> None:
    code, summary, calls = _run(tmp_path, services=["haskell-node-1", "vibe-relay"])
    assert code == 0, summary
    runs = [c for c in calls if c[0] == "run"]
    assert runs == [
        [
            "run",
            "-d",
            "--rm",
            "--network",
            "none",
            "-v",
            "proj_relay:/vibe:ro",
            "--entrypoint",
            "sleep",
            drv.CLI_IMAGE,
            "infinity",
        ]
    ]
    assert len([c for c in calls if c[:2] == ["exec", CLI] and "cardano-cli" in c]) == 7
    _assert_read_only(calls)


def test_a_different_refusal_text_fails_that_case(tmp_path: Path) -> None:
    code, summary, _ = _run(
        tmp_path,
        vibe={"query-tip-wrong-magic": {"stderr": "cardano-cli: HandshakeError (Refused x)"}},
    )
    assert (code, summary["verdict"]) == (1, "fail")
    assert summary["cases"]["query-tip-wrong-magic"] == "fail"
    assert summary["reason"].startswith("query-tip-wrong-magic: stderr")


def test_a_missing_log_line_fails(tmp_path: Path) -> None:
    code, summary, _ = _run(tmp_path, vibe={"ping-handshake": {"line": ""}})
    assert code == 1 and summary["cases"]["ping-handshake"] == "fail"
    assert "'N2C handshake accepted'" in summary["reason"]


def test_query_tip_is_handshake_only_but_an_answer_must_be_right(tmp_path: Path) -> None:
    good = {"stdout": json.dumps({**TIP, "slot": 420}), "stderr": "", "exit_code": 0}
    code, summary, _ = _run(tmp_path / "a", vibe={"query-tip": good})
    assert code == 0, summary
    far = {**good, "stdout": json.dumps({**TIP, "slot": 400 + 2161})}
    code, summary, _ = _run(tmp_path / "b", vibe={"query-tip": far})
    assert code == 1 and summary["cases"]["query-tip"] == "fail"
    hs = {"stderr": "cardano-cli: HandshakeError (Refused ...)", "exit_code": 1}
    code, summary, _ = _run(tmp_path / "c", vibe={"query-tip": hs})
    assert code == 1 and "HandshakeError" in summary["reason"]


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"running": ["haskell-node-1", "haskell-node-2"]}, "not running: ['vibe-relay']"),
        ({"magic": 43}, "devnet magic 43"),
    ],
)
def test_void_without_a_judgeable_devnet(tmp_path: Path, over: dict, why: str) -> None:
    code, summary, calls = _run(tmp_path, **over)
    assert (code, summary["verdict"]) == (2, "void")
    assert why in summary["reason"]
    assert not any("cardano-cli" in c for c in calls)
    assert not any("run" in c or c[:1] == ["rm"] for c in calls)  # judged void before the cli


def test_scrub_and_expected_lines() -> None:
    text = '{"handshake rtt":1.3e-2,"host":"/vibe/node.socket","network_rtt":2.9e-5}'
    assert drv.scrub(text, "/vibe/node.socket") == (
        '{"handshake rtt":<rtt>,"host":"<socket>","network_rtt":<rtt>}'
    )
    assert drv.scrub("/ipc/node.socket,      NodeToClientV_23", "/ipc/node.socket") == (
        "<socket>, NodeToClientV_23"
    )
    cases = drv.capture.CASES
    assert drv.expected_line(cases["ping-query"], 42) == "N2C handshake version query answered"
    assert drv.expected_line(cases["ping-handshake-wrong-magic"], 42) == "N2C handshake refused"
    assert drv.expected_line(cases["query-tip"], 42) == "N2C handshake accepted"
    assert drv.expected_line(cases["query-tip-wrong-magic"], 42) == "N2C handshake refused"


def _readiness_pings(calls: list[list[str]]) -> list[list[str]]:
    ping = ["ping", "--mode", "query", "-m", "42", "-j", "-q", drv.SOCK]
    return [c for c in calls if c[-len(ping) :] == ping]


def test_a_delayed_start_waits_for_the_relay_and_its_socket(tmp_path: Path) -> None:
    env = {"START_AFTER_S": "0", "READY_POLL_S": "0"}
    code, summary, calls = _run(tmp_path, env, vibe_after_ps=3)
    assert (code, summary["verdict"]) == (0, "pass"), summary
    assert sum("ps" in c for c in calls) == 4  # three polls without vibe-relay, then ready
    # one readiness ping, plus the ping-query case itself
    assert len(_readiness_pings(calls)) == 2
    _assert_read_only(calls)


def test_a_delayed_start_is_void_when_the_relay_never_comes(tmp_path: Path) -> None:
    env = {"START_AFTER_S": "0", "READY_POLL_S": "0", "READY_TIMEOUT_S": "0"}
    code, summary, calls = _run(tmp_path, env, vibe_after_ps=99)
    assert (code, summary["verdict"]) == (2, "void")
    assert "not ready 0s after the start time: not running: ['vibe-relay']" in summary["reason"]
    assert not _readiness_pings(calls)
    assert calls[-1] == ["rm", "-f", CLI]  # the cli container goes on a void too


def test_the_anchor_is_the_soak_steps_mark(tmp_path: Path) -> None:
    battery = tmp_path / "battery"
    (battery / "03-n2n-soak").mkdir(parents=True)
    (battery / "03-n2n-soak" / "marks.json").write_text(
        json.dumps({"SOAK_START": "2026-01-01T00:00:00.000Z"})
    )
    # A step whose name only starts with the anchor's is not it.
    (battery / "04-n2n-soak-extra").mkdir()
    (battery / "04-n2n-soak-extra" / "marks.json").write_text(
        json.dumps({"SOAK_END": "2026-01-01T00:00:00.000Z"})
    )
    env = {
        "BATTERY_DIR": str(battery),
        "START_ANCHOR": "n2n-soak:SOAK_START",
        "START_AFTER_S": "600",  # long past
        "READY_POLL_S": "0",
    }
    code, summary, _ = _run(tmp_path / "a", env)
    assert (code, summary["verdict"]) == (0, "pass"), summary
    env["START_ANCHOR"] = "n2n-soak:SOAK_END"
    env["READY_TIMEOUT_S"] = "0"
    code, summary, calls = _run(tmp_path / "b", env)
    assert (code, summary["verdict"]) == (2, "void")
    assert "no SOAK_END mark from step n2n-soak" in summary["reason"]
    assert not any("cardano-cli" in c for c in calls)
