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
    assert relay["environment"]["VIBE_PEERS"] == "haskell-node-1:3001,haskell-node-2:3001"
    assert relay["environment"]["VIBE_TRACE_ADD_BLOCK"] == "1"
    assert "--socket-path" in relay["command"]
    assert relay["command"][relay["command"].index("--socket-path") + 1] == "/data/node.socket"
    assert "relay" in _compose()["volumes"]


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
