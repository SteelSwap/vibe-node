"""The M7.7.12c cutover battery steps ``live_fetch.sh`` and ``haskell_needles.sh``, docker faked.

``vibe.tools.devnet.haskell_needles`` is checked on synthetic lines in the
Haskell nodes' machine format; both step drivers run for real (bash,
``lib.sh``'s ``finish``) with a fake ``docker`` on ``PATH`` that serves canned
logs, the devnet env and vibe-relay's address, as ``battery.sh`` runs them
(``DEVNET_LOG_DIR``, ``COMPOSE_FILE``, ``BATTERY_START``).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.devnet import haskell_needles as hn

ROOT = Path(__file__).resolve().parents[4]
STEPS = ROOT / "infra/devnet/scripts/battery_steps"
VIBE = "192.0.2.7"
OTHER = "192.0.2.8"
P1 = "127.0.0.1:1-127.0.0.1:3001"
P2 = "127.0.0.1:2-127.0.0.1:3002"


def _hs(ns: str, data: dict[str, Any], peer: str = OTHER) -> str:
    """A Haskell machine-format line, labelled with a connection to ``peer``."""
    return json.dumps(
        {
            "at": "2026-01-01T00:10:00.00Z",
            "ns": ns,
            "data": {"connectionId": f"192.0.2.1:3001 {peer}:40000", **data},
            "sev": "Info",
            "thread": "1",
            "host": "h",
        }
    )


QUIET = "\n".join(
    [
        _hs("ChainDB.AddBlockEvent.AddedToCurrentChain", {"kind": "AddedToCurrentChain"}),
        _hs("Net.Mux.Remote.StartEagerly", {"kind": "Mux.TraceStartEagerly"}, VIBE),
    ]
)
OTHER_ONLY = _hs("Net.Mux.Remote.StartEagerly", {"kind": "Mux.TraceStartEagerly"})
TIME_LIMIT = _hs(
    "Net.Mux.Remote.ExceptionExit",
    {
        "kind": "Mux.TraceExceptionExit",
        "msg": "Miniprotocol terminated with exception",
        "exception": "ExceededTimeLimit (ChainSync) ServerAgency (SingNext SingMustReply)",
    },
    VIBE,
)
BEARER_CLOSED = _hs(
    "Net.ConnectionManager.Remote.ConnectionCleanup",
    {"kind": "ConnectionCleanup", "error": 'BearerClosed "<socket: 33> closed when reading data"'},
)
CS_EXC = _hs("ChainSync.Client.Exception", {"kind": "Exception", "exception": "x"})
CS_EXC_VIBE = _hs("ChainSync.Client.Exception", {"kind": "Exception", "exception": "x"}, VIBE)


# ---- the needle checker ----------------------------------------------------


def test_needles_pass_on_a_quiet_log() -> None:
    r = hn.judge({"haskell-node-1": QUIET, "haskell-node-2": QUIET}, [VIBE])
    assert r["verdict"] == "pass", r


@pytest.mark.parametrize(
    ("line", "needle"),
    [
        (TIME_LIMIT, "exceeded_time_limit"),
        (TIME_LIMIT, "mux_exception_exit"),
        (BEARER_CLOSED, "mux_error"),
    ],
)
def test_needles_fail_on_a_time_limit_or_mux_error_whichever_peer(line: str, needle: str) -> None:
    r = hn.judge({"haskell-node-1": QUIET, "haskell-node-2": f"{QUIET}\n{line}"}, [VIBE])
    assert r["verdict"] == "fail"
    assert f"haskell-node-2 {needle} 1" in r["reason"]
    assert r["services"]["haskell-node-2"][needle]["first"] == [line]


def test_a_chain_sync_exception_fails_only_against_vibe() -> None:
    r = hn.judge({"haskell-node-1": f"{QUIET}\n{CS_EXC}", "haskell-node-2": QUIET}, [VIBE])
    assert r["verdict"] == "pass"
    assert r["services"]["haskell-node-1"]["chain_sync_client_exception"]["count"] == 1
    r = hn.judge({"haskell-node-1": f"{QUIET}\n{CS_EXC_VIBE}", "haskell-node-2": QUIET}, [VIBE])
    assert r["verdict"] == "fail"
    assert "chain_sync_client_exception against vibe 1" in r["reason"]


def test_needles_void_without_a_log_or_a_vibe_address() -> None:
    assert hn.judge({"haskell-node-1": QUIET, "haskell-node-2": ""}, [VIBE])["verdict"] == "void"
    assert hn.judge({"haskell-node-1": QUIET, "haskell-node-2": QUIET}, [])["verdict"] == "void"


def test_needles_void_when_no_line_names_vibe() -> None:
    """Neither node logged a connection with vibe in the window: nothing about vibe was seen."""
    r = hn.judge({"haskell-node-1": OTHER_ONLY, "haskell-node-2": OTHER_ONLY}, [VIBE])
    assert r["verdict"] == "void"
    assert "names vibe-relay's address" in r["reason"]


def test_the_pass_reason_says_whether_the_chain_sync_check_could_fire() -> None:
    logs = {"haskell-node-1": QUIET, "haskell-node-2": QUIET}
    assert "vacuous" in hn.judge(logs, [VIBE], False)["reason"]
    assert "runs a chain-sync client against vibe" in hn.judge(logs, [VIBE], True)["reason"]
    assert "not stated" in hn.judge(logs, [VIBE])["reason"]


def test_an_address_matches_whole() -> None:
    assert hn.names_addr(f'"{VIBE}:3001"', [VIBE])
    assert not hn.names_addr('"192.0.2.70:3001"', [VIBE])
    assert not hn.names_addr('"10.192.0.2.7"', [VIBE])


def test_the_mux_needles_are_the_haskell_texts() -> None:
    """``Show`` of a constructor and ``displayException`` text match; a timeout trace kind too."""
    mux = hn.NEEDLES["mux_error"]
    for text in (
        "IngressQueueOverRun (MiniProtocolNum 2) InitiatorDir",
        "SDU read timeout expired",
        "Mux.TraceSDUWriteTimeoutException",
        "Shutdown (Just AsyncCancelled) Dead",
        "mux shutdown error in state Dead",
    ):
        assert mux.search(text), text
    assert not mux.search("Mux.TraceCleanExit")


# ---- the step drivers, docker faked ----------------------------------------

FAKE_DOCKER = r"""#!/usr/bin/env bash
# The fake docker: argv to $FAKE/argv, canned answers from $FAKE.
echo "$*" >>"$FAKE/argv"
echo "$COMPOSE_FILE" >>"$FAKE/compose_files"
case "$*" in
    *" logs "*vibe-relay*) cat "$FAKE/vibe-relay.log" ;;
    *" logs "*haskell-node-1*) cat "$FAKE/haskell-node-1.log" ;;
    *" logs "*haskell-node-2*) cat "$FAKE/haskell-node-2.log" ;;
    *" run "*devnet.json*) cat "$FAKE/devnet.json" ;;
    *" ps "*vibe-relay*) [ -n "${VIBE_DOWN:-}" ] || echo cid-vibe-relay ;;
    "inspect "*cid-vibe-relay*) echo "$VIBE_ADDR " ;;
    *) echo "fake docker: unexpected $*" >&2; exit 9 ;;
esac
"""


@pytest.fixture
def fake(tmp_path: Path) -> Path:
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "docker").write_text(FAKE_DOCKER)
    (bin_ / "docker").chmod(0o755)
    # The steps' python3 is the suite's interpreter, as battery.sh's shim makes it PYTHON.
    (bin_ / "python3").symlink_to(sys.executable)
    (tmp_path / "devnet.json").write_text(
        json.dumps({"system_start": "2026-01-01T00:00:00Z", "slot_length": 0.1})
    )
    return tmp_path


def _run(
    fake: Path, step: str, *args: str, env_extra: dict[str, str] | None = None
) -> tuple[int, dict[str, Any]]:
    out = fake / "out"
    out.mkdir(exist_ok=True)
    env = {
        **os.environ,
        "PATH": f"{fake / 'bin'}:{os.environ['PATH']}",
        "FAKE": str(fake),
        "VIBE_ADDR": VIBE,
        "DEVNET_LOG_DIR": str(out),
        "COMPOSE_FILE": "infra/devnet/docker-compose.yml",
        "BATTERY_START": "2026-01-01T00:00:00.000Z",
        "STEP_START": "2026-01-01T01:00:00.000Z",
        "HASKELL_NEEDLES_SOAK_S": "0",
        **(env_extra or {}),
    }
    env.pop("PYTHONPATH", None)
    env.pop("LOG_SINCE", None)
    if env_extra and "LOG_SINCE" in env_extra:
        env["LOG_SINCE"] = env_extra["LOG_SINCE"]
    p = subprocess.run(
        ["bash", str(STEPS / step), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    summary = json.loads((out / "summary.json").read_text())
    return p.returncode, summary


def _vibe_line(ts: str, name: str, body: dict[str, Any]) -> str:
    """vibe-relay's text-format trace line behind docker's ``--timestamps`` prefix."""
    logger = "block_fetch_client" if name.startswith("BlockFetch.Client.") else "x"
    return (
        f"{ts} 2026-01-01 00:50:00,000 vibe.cardano.node.n2n_trace.{logger} INFO "
        f"{name} {json.dumps(body, separators=(',', ':'))}"
    )


def _vibe_log(
    *, dup: bool = False, rejects: bool = True, peers: tuple[str, ...] = (P1, P2)
) -> str:
    """Slots 10 to 20 at 00:50 (slot 30000): bulk sync; lines 10 s apart."""
    rng = [[10, "aa"], [20, "bb"], 2]
    events: list[tuple[str, dict[str, Any]]] = [
        ("ChainSync.Client.FoundIntersection", {"peer": p, "intersection": None}) for p in peers
    ]
    events.append(("BlockFetch.Client.AddedFetchRequest", {"peer": P1, "ranges": [rng]}))
    if dup:
        events.append(("BlockFetch.Client.AddedFetchRequest", {"peer": P2, "ranges": [rng]}))
    batch = "Rejected" if rejects else "Completed"
    events.append((f"BlockFetch.Client.{batch}FetchBatch", {"peer": P1, "range": rng[:2]}))
    if rejects:
        events.append(("BlockFetch.Client.AddedFetchRequest", {"peer": P2, "ranges": [rng]}))
    return "".join(
        _vibe_line(f"2026-01-01T00:50:{10 * i:02d}.000000000Z", name, body) + "\n"
        for i, (name, body) in enumerate(events)
    )


@pytest.mark.parametrize(
    ("log", "args", "code", "verdict"),
    [
        ({}, (), 0, "pass"),
        ({"dup": True}, (), 1, "fail"),
        ({"rejects": False}, (), 2, "void"),
        ({"rejects": False}, ("live1",), 0, "pass"),
        ({"rejects": False, "peers": (P1,)}, ("live1",), 2, "void"),
    ],
)
def test_live_fetch_step(
    fake: Path, log: dict[str, Any], args: tuple[str, ...], code: int, verdict: str
) -> None:
    (fake / "vibe-relay.log").write_text(_vibe_log(**log))
    rc, summary = _run(fake, "live_fetch.sh", *args)
    assert (rc, summary["verdict"]) == (code, verdict), summary
    assert summary["detail"]["live1"]["judged"] >= 1
    argv = (fake / "argv").read_text()
    assert "--timestamps --since 2026-01-01T00:00:00.000Z vibe-relay" in argv


def test_live_fetch_step_void_on_an_empty_log(fake: Path) -> None:
    (fake / "vibe-relay.log").write_text("")
    rc, summary = _run(fake, "live_fetch.sh")
    assert (rc, summary["verdict"]) == (2, "void")
    assert "logged nothing" in summary["reason"]


@pytest.mark.parametrize(
    ("h2", "code", "verdict"),
    [
        (QUIET, 0, "pass"),
        (f"{QUIET}\n{CS_EXC_VIBE}", 1, "fail"),
        (f"{QUIET}\n{TIME_LIMIT}", 1, "fail"),
    ],
)
def test_haskell_needles_step(fake: Path, h2: str, code: int, verdict: str) -> None:
    (fake / "haskell-node-1.log").write_text(QUIET + "\n")
    (fake / "haskell-node-2.log").write_text(h2 + "\n")
    rc, summary = _run(fake, "haskell_needles.sh")
    assert (rc, summary["verdict"]) == (code, verdict), summary
    assert summary["detail"]["vibe_addrs"] == [VIBE]


def test_haskell_needles_step_reads_its_own_window(fake: Path) -> None:
    """Never from BATTERY_START: its own soak from STEP_START, or LOG_SINCE when set.

    An earlier step's disconnects (BearerClosed, a mux exit) are outside it.
    """
    (fake / "haskell-node-1.log").write_text(QUIET + "\n")
    (fake / "haskell-node-2.log").write_text(QUIET + "\n")
    rc, summary = _run(fake, "haskell_needles.sh")
    assert rc == 0, summary
    argv = (fake / "argv").read_text()
    assert "ps -q --status running vibe-relay" in argv
    assert "--since 2026-01-01T01:00:00.000Z haskell-node-1" in argv
    assert "2026-01-01T00:00:00.000Z" not in argv
    (fake / "argv").unlink()
    rc, summary = _run(
        fake, "haskell_needles.sh", env_extra={"LOG_SINCE": "2026-01-01T02:00:00.000Z"}
    )
    assert rc == 0, summary
    argv = (fake / "argv").read_text()
    assert "--since 2026-01-01T02:00:00.000Z haskell-node-2" in argv
    assert "--status running" not in argv


def test_haskell_needles_step_void_without_vibe_relay_for_the_soak(fake: Path) -> None:
    rc, summary = _run(fake, "haskell_needles.sh", env_extra={"VIBE_DOWN": "1"})
    assert (rc, summary["verdict"]) == (2, "void")
    assert "vibe-relay is not running" in summary["reason"]


@pytest.mark.parametrize(
    ("compose_file", "dials"),
    [
        ("infra/devnet/docker-compose.yml", False),
        ("infra/devnet/docker-compose.yml:infra/devnet/docker-compose.relay-alias.yml", True),
    ],
)
def test_haskell_needles_step_states_the_relay_alias(
    fake: Path, compose_file: str, dials: bool
) -> None:
    (fake / "haskell-node-1.log").write_text(QUIET + "\n")
    (fake / "haskell-node-2.log").write_text(QUIET + "\n")
    rc, summary = _run(fake, "haskell_needles.sh", env_extra={"COMPOSE_FILE": compose_file})
    assert rc == 0, summary
    assert summary["detail"]["haskell_dials_vibe"] is dials
    assert ("vacuous" in summary["reason"]) is not dials


# ---- RELAY_COMPOSE_FILE: vibe-relay's own files, not the battery's ----------

CHAOS = "infra/devnet/docker-compose.yml:infra/devnet/docker-compose.chaos.yml"
RELAY = "infra/devnet/docker-compose.yml:infra/devnet/docker-compose.relay-alias.yml"


def test_live_fetch_step_reads_vibe_relay_through_relay_compose_file(fake: Path) -> None:
    (fake / "vibe-relay.log").write_text("starting\n")
    _run(fake, "live_fetch.sh", env_extra={"COMPOSE_FILE": CHAOS, "RELAY_COMPOSE_FILE": RELAY})
    used = set((fake / "compose_files").read_text().split())
    assert used == {RELAY}


def test_haskell_needles_step_uses_relay_compose_file_and_its_alias(fake: Path) -> None:
    (fake / "haskell-node-1.log").write_text(QUIET + "\n")
    (fake / "haskell-node-2.log").write_text(QUIET + "\n")
    rc, summary = _run(
        fake,
        "haskell_needles.sh",
        env_extra={"COMPOSE_FILE": CHAOS, "RELAY_COMPOSE_FILE": RELAY},
    )
    assert rc == 0, summary
    assert summary["detail"]["haskell_dials_vibe"] is True
    assert set((fake / "compose_files").read_text().split()) == {RELAY}


# ---- wait_slot.sh ------------------------------------------------------------


def _devnet_started(fake: Path, seconds_ago: float, slot_length: float) -> None:
    start = datetime.now(UTC) - timedelta(seconds=seconds_ago)
    (fake / "devnet.json").write_text(
        json.dumps(
            {"system_start": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "slot_length": slot_length}
        )
    )


def test_wait_slot_passes_at_once_when_the_slot_is_past(fake: Path) -> None:
    _devnet_started(fake, 3600, 0.1)  # slot ~36000
    rc, summary = _run(
        fake, "wait_slot.sh", env_extra={"WAIT_SLOT": "8000", "RELAY_COMPOSE_FILE": RELAY}
    )
    assert (rc, summary["verdict"]) == (0, "pass"), summary
    assert summary["detail"]["waited_s"] == 0
    assert summary["detail"]["slot"] >= 36000
    assert set((fake / "compose_files").read_text().split()) == {RELAY}


def test_wait_slot_waits_for_a_near_slot(fake: Path) -> None:
    _devnet_started(fake, 10, 0.1)  # slot ~100; slot 115 is ~1.5 s away
    rc, summary = _run(fake, "wait_slot.sh", env_extra={"WAIT_SLOT": "115"})
    assert (rc, summary["verdict"]) == (0, "pass"), summary
    assert 0 < summary["detail"]["waited_s"] <= 2.5
    assert summary["detail"]["slot"] >= 115


@pytest.mark.parametrize(
    ("env_extra", "needle"),
    [
        ({}, "WAIT_SLOT must be a positive integer"),
        ({"WAIT_SLOT": "abc"}, "WAIT_SLOT must be a positive integer"),
        ({"WAIT_SLOT": "0"}, "WAIT_SLOT must be a positive integer"),
        ({"WAIT_SLOT": "999999999", "WAIT_SLOT_MAX_S": "60"}, "over WAIT_SLOT_MAX_S (60 s)"),
    ],
)
def test_wait_slot_void(fake: Path, env_extra: dict[str, str], needle: str) -> None:
    _devnet_started(fake, 10, 0.1)
    rc, summary = _run(fake, "wait_slot.sh", env_extra=env_extra)
    assert (rc, summary["verdict"]) == (2, "void"), summary
    assert needle in summary["reason"]
