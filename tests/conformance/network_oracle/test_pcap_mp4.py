"""``pcap_mp4``'s NET-18 judge on synthetic pcaps, and ``sdu_pcap.sh JUDGE=mp4``.

N1's tx-load capture sits in haskell-node-1's namespace while transactions
are submitted to haskell-node-1, whose tx-submission outbound offers them to
vibe-relay. The messages below are written out from ``encodeTxSubmission2``
(ouroboros-network f4bf3dd0, TxSubmission2/Codec.hs:311-360) with the Conway
``GenTxId`` of consensus's ``CardanoNodeToNodeVersion2`` golden
(``[6, bytes .size 32]``); 44 and 84 bytes are NET-18's sizes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pcap_mp4
import pytest
from test_pcap_sdus_filter import _pcap, _sdus, _segments

pytestmark = pytest.mark.unit

VIBE, HS1, HS2 = "192.0.2.3", "192.0.2.1", "192.0.2.2"
SCRIPT = Path(pcap_mp4.__file__)


def _gid(era: int = 6, n: int = 0) -> bytes:
    return bytes([0x82, era, 0x58, 0x20]) + bytes([n]) * 32


def _reply(*gids: bytes, size: bytes = b"\x19\x01\x2c") -> bytes:
    """``MsgReplyTxIds``: ``[1, [_ [txid, word32 300], ...]]``."""
    return b"\x82\x01\x9f" + b"".join(b"\x82" + g + size for g in gids) + b"\xff"


INIT = b"\x81\x06"
REQ_IDS = b"\x84\x00\xf5\x00\x03"  # MsgRequestTxIds blocking, ack 0, req 3
REQ_TXS = b"\x82\x02\x9f" + _gid() + b"\xff"
ONE, TWO = _reply(_gid()), _reply(_gid(n=1), _gid(n=2))
BIG = _reply(*(_gid(n=i % 256) for i in range(400)))  # 16,003 bytes: two SDUs
KEEP_ALIVE = _sdus(8, b"\x82\x00\x19\x01\x00")


def _capture(hs_msgs: bytes = INIT + ONE + TWO, *, extra=()) -> bytes:
    """haskell-node-1 dials vibe (its initiator, mode bit 0, sends the client's
    messages; vibe's responder answers); vibe's dial is already open, joined
    mid-SDU and mid-message; haskell-node-2 sends garbage to haskell-node-1.
    """
    hs_dial = _sdus(4, hs_msgs) + KEEP_ALIVE
    vibe_answers = _sdus(4, REQ_IDS, responder=True) + _sdus(4, REQ_TXS, responder=True)
    joined = _sdus(4, BIG) + _sdus(4, ONE) + KEEP_ALIVE * 10
    return _pcap(
        [
            *_segments(HS1, 3001, VIBE, 3001, hs_dial),
            *_segments(VIBE, 3001, HS1, 3001, vibe_answers),
            *_segments(HS1, 3001, VIBE, 40000, joined[5000:], syn=False),
            *_segments(HS2, 41000, HS1, 3001, _sdus(4, b"\x82\x01\x81\x00")),
            *extra,
        ]
    )


def test_both_directions_decode_and_the_net18_shapes_hold() -> None:
    rep = pcap_mp4.judge(_capture(), 3001, VIBE, HS1)
    assert rep["verdict"] == "pass", rep
    assert rep["net18_shapes"] == {
        "44: MsgReplyTxIds 1 txids, eras [6]": 2,  # one on each connection
        "84: MsgReplyTxIds 2 txids, eras [6]": 1,
    }
    by = {(c["from"], c["mode"], c["opened_in_capture"]): c for c in rep["channels"]}
    assert by["haskell-node-1", "initiator", True]["kinds"] == {"MsgInit": 1, "MsgReplyTxIds": 2}
    assert by["vibe-relay", "responder", True]["kinds"] == {
        "MsgRequestTxIds": 1,
        "MsgRequestTxs": 1,
    }
    joined = by["haskell-node-1", "initiator", False]
    # The capture joined inside BIG: its tail SDU is skipped, ONE decodes.
    assert joined["kinds"] == {"MsgReplyTxIds": 1} and joined["skipped_bytes"] > 0
    assert rep["unsynced"] == 0 and rep["failures"] == []
    assert len(rep["channels"]) == 3  # haskell-node-2's garbage is not counted


def test_a_message_vibe_cannot_decode_fails() -> None:
    definite = b"\x82\x01\x81\x82" + _gid() + b"\x19\x01\x2c"  # not decodeListLenIndef
    rep = pcap_mp4.judge(_capture(INIT + definite + ONE), 3001, VIBE, HS1)
    assert rep["verdict"] == "fail" and len(rep["failures"]) == 1
    assert rep["failures"][0]["from"] == "haskell-node-1" and rep["failures"][0]["bytes"] == 43


def test_malformed_cbor_fails_and_ends_the_channel() -> None:
    rep = pcap_mp4.judge(_capture(INIT + b"\x1c" + ONE), 3001, VIBE, HS1)
    assert rep["verdict"] == "fail" and "well-formed" in rep["failures"][0]["error"]


def test_a_44_byte_message_of_another_shape_refutes_net18() -> None:
    babbage = _reply(_gid(era=5))
    assert len(babbage) == 44
    rep = pcap_mp4.judge(_capture(INIT + babbage + TWO), 3001, VIBE, HS1)
    assert rep["verdict"] == "fail" and "refuted" in rep["reason"]


def test_no_reply_from_haskell_is_void() -> None:
    no_load = _pcap(_segments(HS1, 3001, VIBE, 3001, _sdus(4, INIT)))
    rep = pcap_mp4.judge(no_load, 3001, VIBE, HS1)
    assert rep["verdict"] == "void" and "no load" in rep["reason"]


def test_replies_without_a_44_byte_one_are_void() -> None:
    small = _reply(_gid(), size=b"\x18\xff")  # a 255-byte tx: 43 bytes
    rep = pcap_mp4.judge(_pcap(_segments(HS1, 3001, VIBE, 3001, _sdus(4, small))), 3001, VIBE, HS1)
    assert rep["verdict"] == "void" and "44-byte" in rep["reason"]


def test_nothing_between_the_two_is_void() -> None:
    only_hs2 = _pcap(_segments(HS2, 41000, HS1, 3001, _sdus(4, ONE)))
    assert pcap_mp4.judge(only_hs2, 3001, VIBE, HS1)["verdict"] == "void"


def test_sync_finds_the_first_sdu_boundary_of_a_stream_joined_mid_sdu() -> None:
    stream = KEEP_ALIVE * 400  # 5,200 bytes, joined 5 bytes into an SDU
    [(_key, conn)] = pcap_mp4.split_connections(
        _pcap(_segments(VIBE, 3001, HS1, 3001, stream[5:], syn=False)), lambda *_a: True
    )
    data, _gap = conn.stream()
    start = pcap_mp4.sync(conn, data)
    assert start == len(KEEP_ALIVE) - 5
    assert pcap_mp4.sync(conn, b"\xff" * len(data)) is None


@pytest.mark.parametrize(
    ("make", "code", "verdict"),
    [
        (_capture, 0, "pass"),
        (lambda: _capture(INIT + b"\x1c"), 1, "fail"),
        (lambda: b"not a pcap at all, just bytes", 2, "void"),
    ],
    ids=["pass", "fail", "unreadable"],
)
def test_the_cli_writes_the_battery_summary(tmp_path: Path, make, code, verdict) -> None:
    (tmp_path / "sdu.pcap").write_bytes(make())
    summary = tmp_path / "summary.json"
    run = subprocess.run(
        [sys.executable, str(SCRIPT), str(tmp_path / "sdu.pcap"), "--vibe-host", VIBE]
        + ["--haskell-host", HS1, "--summary", str(summary)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == code, run.stdout + run.stderr
    assert json.loads(summary.read_text())["verdict"] == verdict
    assert VIBE not in summary.read_text() and HS1 not in summary.read_text()


# ---- infra/devnet/scripts/sdu_pcap.sh JUDGE=mp4 through a fake docker ----

REPO = Path(__file__).resolve().parents[3]
DRIVER = REPO / "infra/devnet/scripts/sdu_pcap.sh"

# As test_pcap_sdus_filter's fake, plus the judge's "docker run" of the tests
# image, which runs pcap_mp4.py here with the step folder for /out.
_FAKE_DOCKER = r"""
import json, os, shutil, subprocess, sys
a = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps(a) + "\n")
up = set(os.environ["FAKE_UP"].split(","))
cids = {"haskell-node-1": "c1", "haskell-node-2": "c2", "vibe-relay": "c3"}
addrs = {"c1": "192.0.2.1", "c2": "192.0.2.2", "c3": "192.0.2.3"}
if a[0] == "ps":
    svc = [x.split("=", 2)[2] for x in a if x.startswith("label=com.docker.compose.service=")][0]
    if svc in up:
        print(cids[svc])
elif a[0] == "inspect" and a[2] == "{{.Name}}":
    print("/vibe-devnet-test-" + {v: k for k, v in cids.items()}[a[3]] + "-1")
elif a[0] == "inspect" and "vibe-devnet-test_default" in a[2]:
    print(addrs[a[3]])
elif a[0] == "inspect" and a[2] == "{{.State.Running}}":
    print("true")
elif a[:2] == ["image", "inspect"]:
    sys.exit(0 if a[2] in os.environ["FAKE_IMAGES"].split(",") else 1)
elif a[0] == "stop":
    pass
elif a[0] == "run" and "--entrypoint" in a:
    mount = a[a.index("-v") + 1].split(":")[0]
    rest = a[a.index("--entrypoint") + 3 :]
    args = [x.replace("/out/", mount + "/") for x in rest]
    sys.exit(subprocess.run([os.environ["FAKE_PY"], *args]).returncode)
elif a[0] == "run":
    mount = a[a.index("-v") + 1].split(":")[0]
    shutil.copy(os.environ["FAKE_PCAP"], os.path.join(mount, "sdu.pcap"))
    print("sidecar-id")
else:
    sys.exit(1)
"""


def _run_driver(tmp_path: Path, *args: str, pcap: bytes | None = None, **env: str):
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    (fake / "docker").write_text(f"#!{sys.executable}\n{_FAKE_DOCKER}")
    (fake / "docker").chmod(0o755)
    if not (fake / "python3").exists():
        (fake / "python3").symlink_to(sys.executable)
    (tmp_path / "fake.pcap").write_bytes(_capture() if pcap is None else pcap)
    battery = tmp_path / "battery"
    (battery / "07-tx-load").mkdir(parents=True, exist_ok=True)
    (battery / "07-tx-load" / "summary.json").write_text('{"verdict": "pass"}')
    step = battery / "08-mp4-pcap"
    full = {
        "PATH": f"{fake}:/usr/bin:/bin",
        "PROJECT": "vibe-devnet-test",
        "DEVNET_LOG_DIR": str(step),
        "BATTERY_DIR": str(battery),
        "UNTIL_STEP": "tx-load",
        "POLL_S": "0",
        "JUDGE": "mp4",
        "FAKE_LOG": str(tmp_path / "calls.jsonl"),
        "FAKE_UP": "haskell-node-1,haskell-node-2,vibe-relay",
        "FAKE_PCAP": str(tmp_path / "fake.pcap"),
        "FAKE_PY": sys.executable,
        "FAKE_IMAGES": "vibe-devnet-tcpdump:local,vibe-devnet-tests:local",
        # The fake judge imports the node's codecs, which load libsecp256k1:
        # keep the runner's library path when it sets one.
        **{k: os.environ[k] for k in ("PYSECP_SO",) if k in os.environ},
        **env,
    }
    run = subprocess.run(
        ["bash", str(DRIVER), *args], env=full, capture_output=True, text=True, check=False
    )
    calls = [json.loads(line) for line in (tmp_path / "calls.jsonl").read_text().splitlines()]
    return run, step, calls


def test_the_mp4_step_captures_passively_and_judges_in_the_tests_image(tmp_path: Path) -> None:
    run, step, calls = _run_driver(tmp_path)
    assert run.returncode == 0, run.stdout + run.stderr
    assert json.loads((step / "summary.json").read_text())["verdict"] == "pass"
    assert json.loads((step / "mp4.json").read_text())["messages"] == 6
    assert not (step / "sdus.json").exists()
    assert {c[0] for c in calls} <= {"ps", "inspect", "image", "run", "stop"}
    judge = [c for c in calls if c[0] == "run" and "--entrypoint" in c]
    assert len(judge) == 1 and "vibe-devnet-tests:local" in judge[0]
    assert judge[0][judge[0].index("--network") + 1] == "none"


def test_the_mp4_judge_reruns_and_fails_on_a_bad_message(tmp_path: Path) -> None:
    bad = _capture(INIT + b"\x1c")
    run, step, _ = _run_driver(tmp_path, "--capture-only", pcap=bad)
    assert run.returncode == 0
    run, step, calls = _run_driver(tmp_path, "--judge", FAKE_UP="")
    assert run.returncode == 1, run.stdout + run.stderr
    assert json.loads((step / "summary.json").read_text())["verdict"] == "fail"
    assert [c[0] for c in calls if c[0] not in ("ps", "inspect")][-2:] == ["image", "run"]


def test_the_mp4_judge_is_void_without_the_tests_image(tmp_path: Path) -> None:
    run, step, _ = _run_driver(tmp_path, FAKE_IMAGES="vibe-devnet-tcpdump:local")
    assert run.returncode == 2
    assert "vibe-devnet-tests:local" in json.loads((step / "summary.json").read_text())["reason"]


def test_an_unknown_judge_is_a_setup_error(tmp_path: Path) -> None:
    run = subprocess.run(
        ["bash", str(DRIVER)],
        env={"PATH": "/usr/bin:/bin", "PROJECT": "vibe-devnet-t", "DEVNET_LOG_DIR": str(tmp_path)}
        | {"JUDGE": "x"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 2 and "JUDGE" in run.stderr
