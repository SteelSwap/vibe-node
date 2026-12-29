"""The N1 tx-load step's judge, ``infra/devnet/scripts/load_step_judge.py`` (M7.8.7c).

No devnet: each test writes the step directory ``load_step.sh`` would leave
(load logs, windowed node logs, load-meta.json) and checks the verdict,
summary.json and the exit code.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
JUDGE = REPO / "infra/devnet/scripts/load_step_judge.py"
START, END = "2026-12-28T22:00:00.000Z", "2026-12-28T23:05:00.000Z"
IPS = {"haskell-node-1": ["192.0.2.3"], "haskell-node-2": ["192.0.2.4"]}


def _step(
    tmp: Path,
    *,
    accepted: int = 5,
    vlog: str = "",
    hlog: str = "",
    up: bool = True,
) -> Path:
    tmp.mkdir(parents=True, exist_ok=True)
    rows = [{"node": "n1p2", "txin": f"t#{i}", "txid": f"{i:064x}"} for i in range(accepted)]
    rows.append({"node": "n1p3", "txin": "u#0", "failed": "submit", "err": ["BadInputs"]})
    (tmp / "load-n1p2.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (tmp / "vibe-relay.log").write_text(vlog)
    (tmp / "haskell-node-1.log").write_text(hlog)
    meta = {
        "marks": {"LOAD_START": START, "LOAD_END": "2026-12-28T23:00:00.000Z", "DRAIN_END": END},
        "vibe_relay_running": up,
        "mempool_after_drain": {"numberOfTxs": 0},
        "payers": ["2", "3"],
        "haskell_ips": IPS,
    }
    (tmp / "load-meta.json").write_text(json.dumps(meta))
    return tmp


def _run(d: Path) -> tuple[int, dict]:
    p = subprocess.run([sys.executable, str(JUDGE), str(d)], capture_output=True, text=True)
    return p.returncode, json.loads((d / "summary.json").read_text())


def test_clean_load_passes_and_reports_fail_closed(tmp_path):
    code, s = _run(_step(tmp_path, vlog="MempoolFailClosedNoReply\nok\n"))
    assert (code, s["verdict"]) == (0, "pass")
    assert s["detail"]["accepted"] == 5
    assert s["detail"]["failed_by_step"] == {"submit": 1}
    assert s["detail"]["mempool_fail_closed_no_reply"] == 1


def test_nothing_accepted_is_void(tmp_path):
    code, s = _run(_step(tmp_path, accepted=0))
    assert (code, s["verdict"]) == (2, "void")


@pytest.mark.parametrize(
    ("kw", "needle"),
    [
        ({"vlog": "Traceback (most recent call last):\n"}, "tracebacks=1"),
        ({"vlog": "x DecoderFailure y\n"}, "vibe_decoder_failure=1"),
        ({"vlog": "Peer haskell-node-1:3001 connecting\n"}, "re-dialled haskell-node-1"),
        (
            {"vlog": "Peer ('192.0.2.4', 40122) connected (inbound)\n"},
            "haskell-node-2 reconnected",
        ),
        ({"hlog": '{"at":"2026-12-28T22:30:00.00Z","data":"MuxError"}\n'}, "haskell_MuxError=1"),
        ({"hlog": "ExceededTimeLimit StIdle\n"}, "haskell_ExceededTimeLimit=1"),
        ({"hlog": "TxSubmissionProtocolError\n"}, "haskell_TxSubmissionProtocolError=1"),
        ({"up": False}, "vibe-relay stopped"),
    ],
)
def test_each_fault_fails(tmp_path, kw, needle):
    code, s = _run(_step(tmp_path, **kw))
    assert (code, s["verdict"]) == (1, "fail")
    assert needle in s["reason"]


def test_haskell_lines_outside_the_window_are_ignored(tmp_path):
    hlog = '{"at":"2026-12-28T21:59:59.00Z","data":"MuxError"}\n'
    code, s = _run(_step(tmp_path, hlog=hlog))
    assert (code, s["verdict"]) == (0, "pass")


def test_missing_output_is_void(tmp_path):
    d = _step(tmp_path)
    (d / "load-meta.json").unlink()
    code, s = _run(d)
    assert (code, s["verdict"]) == (2, "void")


def test_driver_is_void_when_a_needed_service_is_down(tmp_path):
    """load_step.sh itself: a docker that reports no running container voids the step."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "docker"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    out = tmp_path / "step"
    out.mkdir()
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "DEVNET_LOG_DIR": str(out),
        "COMPOSE_FILE": "infra/devnet/docker-compose.yml",
        "COMPOSE_PROJECT_NAME": "t",
    }
    script = REPO / "infra/devnet/scripts/load_step.sh"
    p = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
    assert p.returncode == 2, p.stderr
    s = json.loads((out / "summary.json").read_text())
    assert s == {"verdict": "void", "reason": "haskell-node-1 is not running"}
