"""The N2C bad-prefix differential driver (M7.8.2b, M7.8.10 protocol 6), checked without a devnet.

``infra/ledger-oracle/scripts/n2c_bad_prefix.py`` runs against a fake N2C
responder on a Unix socket in this process: one that decodes head by head as
the 11.2.4 codecs do (``decodeListLen``, ``decodeWord``, then the
``(state, len, key)`` case of ``decodeLocalTxSubmission``,
LocalTxSubmission/Codec.hs:148-169, and of ``decode`` in
LocalTxMonitor/Codec.hs:120-172 and LocalStateQuery/Codec.hs:148-206), one
whose LocalTxMonitor frames a whole item first (the gap entry's vibe
behaviour), and one that dies mid-run. ``infra/devnet/scripts/n2c_bad_prefix.sh``
runs with a fake ``docker`` on PATH for its control flow: verdicts, exit
codes, the crash rule and the observer copy.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
_PY = _ROOT / "infra/ledger-oracle/scripts/n2c_bad_prefix.py"
_SH = _ROOT / "infra/devnet/scripts/n2c_bad_prefix.sh"
_spec = importlib.util.spec_from_file_location("n2c_bad_prefix", _PY)
bp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bp)
import n2c_submit  # noqa: E402 - on the path the driver put it on

_VALID = {
    (6, "idle"): {(2, 0), (1, 3)},
    (9, "idle"): {(1, 0), (1, 1)},
    (9, "acq"): {(1, 1), (1, 3), (1, 5), (2, 7), (1, 9), (1, 11)},
    (7, "idle"): {(2, 0), (1, 8), (1, 10), (1, 7)},
}


class FakeNode:
    """A V23 N2C responder; ``ltm_whole_item`` frames LocalTxMonitor items whole first."""

    def __init__(self, path: str, ltm_whole_item: bool = False, die_on: bytes | None = None):
        self.path, self.whole, self.die_on = path, ltm_whole_item, die_on
        self.lsock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.lsock.bind(path)
        self.lsock.listen(8)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.lsock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _decide(self, proto: int, state: str, buf: bytes) -> str:
        if not buf:
            return "wait"
        if proto == 9 and self.whole:
            try:
                if n2c_submit.item_end(buf) > len(buf):
                    return "wait"
            except IndexError:
                return "wait"
            if len(buf) < 2:
                return "close"  # a lone [] has no key: the whole-item decode fails
        if buf[0] >> 5 != 4:
            return "close"
        if len(buf) < 2:
            return "wait"
        if (buf[0] & 31, buf[1]) not in _VALID[(proto, state)]:
            return "close"
        return "acquire" if (proto, state, buf[:2]) == (9, "idle", b"\x81\x01") else "wait"

    def _serve(self, conn: socket.socket) -> None:
        bufs: dict[int, bytes] = {}
        ltm = "idle"
        try:
            while True:
                hdr = conn.recv(8, socket.MSG_WAITALL)
                if len(hdr) < 8:
                    return
                _ts, proto, n = struct.unpack(">IHH", hdr)
                payload = conn.recv(n, socket.MSG_WAITALL)
                if proto == 0:
                    reply = b"\x83\x01\x19\x80\x17\x82\x18\x2a\xf4"
                    conn.sendall(struct.pack(">IHH", 0, 0x8000, len(reply)) + reply)
                    continue
                if self.die_on is not None and payload == self.die_on:
                    self.lsock.close()
                    os.unlink(self.path)
                    return
                bufs[proto] = bufs.get(proto, b"") + payload
                d = self._decide(proto, ltm if proto == 9 else "idle", bufs[proto])
                if d == "close":
                    return
                if d == "acquire":
                    ltm, bufs[proto] = "acq", b""
                    reply = bytes.fromhex("820219052f")
                    conn.sendall(struct.pack(">IHH", 0, 0x8000 | 9, len(reply)) + reply)
        finally:
            conn.close()


@pytest.fixture
def sock_path():
    d = tempfile.mkdtemp(prefix="bp")  # AF_UNIX paths are short
    yield os.path.join(d, "n.sock")
    shutil.rmtree(d, ignore_errors=True)


def _run(path: str) -> list[dict]:
    return bp.run_all(path, 42, 0.5)


def _write(path: Path, rows: list[dict]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def test_haskell_like_node_gives_the_documented_outcomes(sock_path: str) -> None:
    FakeNode(sock_path)
    rows = _run(sock_path)
    assert [r["outcome"] for r in rows] == [c[4] for c in bp.CASES]
    acquired = [r for r in rows if r["state"] == "StAcquired"]
    assert len(acquired) == 3 and all(r["setup_hex"] == "820219052f" for r in acquired)
    s = bp.summarize("haskell", rows, None)
    assert s["verdict"] == "pass" and s["differs_from_documented"] == []


def test_case_list_covers_the_milestone_rows() -> None:
    ids = [c[0] for c in bp.CASES]
    assert len(ids) == len(set(ids)) == 16
    lts = {c[3] for c in bp.CASES if c[1] == 6}
    assert {"8205", "8300", "8100", "8203", bp.FLAT, "5820", "80"} == lts
    assert {(c[1], c[2]) for c in bp.CASES} == {
        (6, "StIdle"), (9, "StIdle"), (9, "StAcquired"), (7, "StIdle"),
    }  # fmt: skip


def test_vibe_half_fails_on_the_ltm_framing_gap(sock_path: str, tmp_path: Path) -> None:
    FakeNode(sock_path)
    frozen = _write(tmp_path / "frozen.jsonl", _run(sock_path))
    sock2 = sock_path + "2"
    FakeNode(sock2, ltm_whole_item=True)
    s = bp.summarize("vibe", _run(sock2), frozen)
    assert s["verdict"] == "fail" and s["crashed_after"] is None
    # A whole-item reader waits on a wrong head and fails on a lone [], the reverse of Haskell.
    assert {m["case"] for m in s["mismatches"]} == {c[0] for c in bp.CASES if c[1] == 9}
    assert bp.summarize("vibe", _run(sock_path), frozen)["verdict"] == "pass"


def test_vibe_crash_is_a_fail_naming_the_case(sock_path: str, tmp_path: Path) -> None:
    FakeNode(sock_path)
    frozen = _write(tmp_path / "frozen.jsonl", _run(sock_path))
    sock2 = sock_path + "2"
    FakeNode(sock2, die_on=bytes.fromhex("5820"))
    rows = _run(sock2)
    assert rows[5]["case"] == "lts-idle-bytes-head" and not rows[5]["alive_after"]
    assert all(r["outcome"] == "connect_failed" for r in rows[6:])
    s = bp.summarize("vibe", rows, frozen)
    assert s["verdict"] == "fail" and s["crashed_after"] == "lts-idle-bytes-head"


def test_void_rules(sock_path: str, tmp_path: Path) -> None:
    FakeNode(sock_path)
    rows = _run(sock_path)
    assert bp.summarize("vibe", rows, tmp_path / "missing.jsonl")["verdict"] == "void"
    short = _write(tmp_path / "short.jsonl", rows[:-1])
    assert bp.summarize("vibe", rows, short)["verdict"] == "void"
    assert bp.summarize("haskell", rows[:-1], None)["verdict"] == "void"
    dead = [dict(r, alive_after=False) for r in rows]
    assert bp.summarize("haskell", dead, None)["verdict"] == "void"


def test_run_preflight_exits_3_without_a_node(tmp_path: Path) -> None:
    a = argparse.Namespace(
        observer=None, socket=str(tmp_path / "none.sock"), magic=42, env=None, wait=0.1, out="-"
    )
    assert bp.cmd_run(a) == 3


# ---- the shell driver, with a fake docker ---------------------------------

_FAKE_DOCKER = r"""#!/bin/sh
case "$1 $2" in
  "image inspect") [ -n "$FAKE_NO_IMAGE" ] && exit 1; exit 0 ;;
  "compose ps") echo "$COMPOSE_FILE|$COMPOSE_PROJECT_NAME|$COMPOSE_PROFILES" >"$FAKE_DIR/compose_env"
                [ -n "$FAKE_NOT_RUNNING" ] || echo c0ffee; exit 0 ;;
  "compose logs") echo "fake log"; exit 0 ;;
esac
case "$1" in
  inspect) if [ -f "$FAKE_DIR/ran" ] && [ -n "$FAKE_STATE_AFTER" ]; then echo "$FAKE_STATE_AFTER";
           else echo "true 2026-12-28T00:00:00Z 0"; fi; exit 0 ;;
  run) touch "$FAKE_DIR/ran"
       for a in "$@"; do case "$a" in *:/out) cp "$FAKE_ROWS" "${a%:/out}/n2c_bad_prefix.jsonl" ;; esac; done
       case " $* " in *" --observer "*) exit "${FAKE_RC:-0}" ;; esac
       cat "$FAKE_ROWS"; exit "${FAKE_RC:-0}" ;;
esac
exit 1
"""


@pytest.fixture
def driver(tmp_path: Path, sock_path: str):
    FakeNode(sock_path)
    rows = _write(tmp_path / "rows.jsonl", _run(sock_path))
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "docker").write_text(_FAKE_DOCKER)
    (fake / "docker").chmod(0o755)

    def go(**env: str) -> tuple[int, dict]:
        log = tmp_path / f"log{len(list(tmp_path.glob('log*')))}"
        full = {
            "PATH": f"{fake}:/usr/bin:/bin",
            "PROJECT": "p",
            "DEVNET_LOG_DIR": str(log),
            "PYTHON": sys.executable,
            "FAKE_DIR": str(log),
            "FAKE_ROWS": str(rows),
            "FROZEN": str(rows),
            **env,
        }
        log.mkdir()
        r = subprocess.run(["bash", str(_SH)], env=full, capture_output=True, text=True)
        return r.returncode, json.loads((log / "summary.json").read_text())

    return go


def test_driver_script_lints() -> None:
    subprocess.run(["bash", "-n", str(_SH)], check=True)


def test_driver_vibe_half_pass_fail_void(driver, tmp_path: Path) -> None:
    rc, s = driver()
    assert (rc, s["verdict"], s["half"]) == (0, "pass", "vibe")
    rc, s = driver(FAKE_STATE_AFTER="false 2026-12-28T00:00:00Z 139")
    assert (rc, s["verdict"], s.get("crashed")) == (1, "fail", True)
    assert "exited or restarted" in s["reason"]
    rc, s = driver(FAKE_NOT_RUNNING="1")
    assert (rc, s["verdict"]) == (2, "void") and "not running" in s["reason"]
    rc, s = driver(FAKE_RC="3")
    assert (rc, s["verdict"]) == (2, "void") and "no V23 handshake" in s["reason"]
    rc, s = driver(FAKE_RC="3", FAKE_STATE_AFTER="false 2026-12-28T00:00:00Z 1")
    assert (rc, s["verdict"]) == (1, "fail")
    rc, s = driver(FROZEN=str(tmp_path / "missing.jsonl"))
    assert (rc, s["verdict"]) == (2, "void")
    rc, s = driver(FAKE_NO_IMAGE="1")
    assert (rc, s["verdict"]) == (2, "void")


def test_driver_haskell_half_observer_and_service(driver) -> None:
    rc, s = driver(HALF="haskell")
    assert (rc, s["verdict"], s["half"]) == (0, "pass", "haskell")
    rc, s = driver(HALF="haskell", SERVICE="haskell-node-1")
    assert (rc, s["verdict"]) == (0, "pass")
    rc, s = driver(HALF="haskell", FAKE_RC="1")
    assert (rc, s["verdict"]) == (2, "void")


def test_driver_defaults_the_devnet_compose_file(driver, tmp_path: Path) -> None:
    # By hand under devnet-run neither variable is exported, and the cwd's
    # compose file (the repository root's) has no vibe-relay.
    rc, _s = driver()
    assert rc == 0
    [seen] = [p.read_text().strip() for p in tmp_path.glob("log*/compose_env")]
    # vibe-relay's compose profile is on, since the runner exports no profiles.
    assert seen == f"{_ROOT}/infra/devnet/docker-compose.yml|p|vibe-relay"
    rc, _s = driver(COMPOSE_FILE="a.yml:b.yml", COMPOSE_PROJECT_NAME="vibe-devnet-x")
    assert rc == 0
    assert {p.read_text().strip() for p in tmp_path.glob("log*/compose_env")} == {
        seen,
        "a.yml:b.yml|vibe-devnet-x|vibe-relay",
    }


def test_driver_takes_the_frozen_half_from_an_earlier_step(driver, tmp_path: Path) -> None:
    battery = tmp_path / "battery"
    (battery / "05-bad-prefix-haskell").mkdir(parents=True)
    (battery / "05-bad-prefix-haskell" / "n2c_bad_prefix.jsonl").write_bytes(
        (tmp_path / "rows.jsonl").read_bytes()
    )
    (battery / "06-x-bad-prefix-haskell").mkdir()  # only a suffix match: not it
    env = {"BATTERY_DIR": str(battery), "FROZEN": str(tmp_path / "missing.jsonl")}
    rc, s = driver(FROZEN_STEP="bad-prefix-haskell", **env)
    assert (rc, s["verdict"]) == (0, "pass"), s
    rc, s = driver(FROZEN_STEP="no-such-step", **env)
    assert (rc, s["verdict"]) == (2, "void") and "no frozen Haskell half" in s["reason"]
    rc, s = driver(FROZEN_STEP="bad-prefix-haskell", FROZEN=str(tmp_path / "missing.jsonl"))
    assert (rc, s["verdict"]) == (2, "void") and "needs BATTERY_DIR" in s["reason"]
