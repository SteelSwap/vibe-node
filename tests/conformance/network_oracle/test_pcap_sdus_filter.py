"""``pcap_sdus``'s host filter and its M7.7.2 part 1 judge, on synthetic pcaps.

The soak's capture (``infra/devnet/scripts/sdu_pcap.sh``) sits in
haskell-node-1's namespace and holds every N2N connection there except
haskell-node-2's, so the check of vibe-node's egress keeps only vibe-relay to
haskell-node-1 (``--src-host``/``--dst-host``), splits it per TCP connection
(redials included) and walks only connections whose SYN it saw. The SDU rules
are ``decodeSDUHeader``'s (ouroboros-network f4bf3dd0,
network-mux/src/Network/Mux/Codec.hs:70-99); 12,288 is the socket bearer's SDU
size (``makeSocketBearer'``, network-mux/src/Network/Mux/Bearer.hs:83-86).
"""

from __future__ import annotations

import json
import struct
import subprocess
import sys
from pathlib import Path

import pcap_sdus
import pytest

pytestmark = pytest.mark.unit

VIBE, HS1, HS2 = "192.0.2.3", "192.0.2.1", "192.0.2.2"
SCRIPT = Path(pcap_sdus.__file__)


def _sdus(num: int, message: bytes, *, responder: bool = False) -> bytes:
    """``message`` framed as Haskell's egress frames it: 12,288-byte SDUs."""
    word = num | (0x8000 if responder else 0)
    out = bytearray()
    for i in range(0, len(message), pcap_sdus.SDU_SIZE):
        chunk = message[i : i + pcap_sdus.SDU_SIZE]
        out += struct.pack(">IHH", 0, word, len(chunk)) + chunk
    return bytes(out)


def _segments(src, sport, dst, dport, stream, *, isn=1000, syn=True, skip=()):
    """(src, sport, dst, dport, seq, flags, payload): a SYN, then 1,448-byte segments."""
    out = [(src, sport, dst, dport, isn, 0x02, b"")] if syn else []
    first = isn + 1 if syn else isn
    for n, i in enumerate(range(0, len(stream), 1448)):
        if n not in skip:
            out.append((src, sport, dst, dport, first + i, 0x18, stream[i : i + 1448]))
    return out


def _pcap(segments, *, linktype: int = 113) -> bytes:
    """A classic pcap of IPv4/TCP segments, Linux cooked v1 (``tcpdump -i any``) by default."""
    out = bytearray(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 262144, linktype))
    for src, sport, dst, dport, seq, flags, data in segments:
        tcp = struct.pack(
            ">HHIIBBHHH", sport, dport, seq & 0xFFFFFFFF, 0, 5 << 4, flags, 65535, 0, 0
        )
        ip = struct.pack(
            ">BBHHHBBH4s4s",
            0x45,
            0,
            20 + len(tcp) + len(data),
            0,
            0,
            64,
            6,
            0,
            bytes(map(int, src.split("."))),
            bytes(map(int, dst.split("."))),
        )
        link = b"\x00" * 14 + b"\x08\x00" if linktype == 113 else b"\x00" * 12 + b"\x08\x00"
        frame = link + ip + tcp + data
        out += struct.pack("<IIII", 0, 0, len(frame), len(frame)) + frame
    return bytes(out)


BLOCK = bytes(range(256)) * 273 + b"\x01" * 112  # 70,000 bytes: 5 x 12,288 + 8,560


def _soak_capture() -> bytes:
    """What the sidecar sees: vibe to haskell-node-1 on two connections (vibe's
    dial and haskell-node-1's, both to port 3001), haskell-node-1's replies,
    another peer's malformed stream to haskell-node-1, and a vibe connection
    already open when the capture started (mid-SDU bytes).
    """
    vibe_dial = _sdus(2, b"\x00" * 900) + _sdus(3, BLOCK, responder=True)
    hs1_dial = _sdus(8, b"\x82\x00\x00")
    reply = _sdus(2, b"\x01" * 300, responder=True)
    bad = struct.pack(">IHH", 0, 8, 0)  # zero length: malformed
    return _pcap(
        [
            *_segments(VIBE, 3001, HS1, 3001, b"\xff" * 5000, isn=7, syn=False),
            *_segments(VIBE, 40000, HS1, 3001, vibe_dial),
            *_segments(HS1, 3001, VIBE, 3001, reply),
            *_segments(VIBE, 3001, HS1, 3001, hs1_dial, isn=0xFFFFFF00),
            *_segments("192.0.2.9", 41000, HS1, 3001, bad),
        ]
    )


def test_the_host_filter_keeps_vibe_to_haskell_node_1_per_connection() -> None:
    conns = pcap_sdus.read_connections(_soak_capture(), 3001, src_host=VIBE, dst_host=HS1)
    assert sorted(c.opened for c in conns) == [False, True, True]
    rep = pcap_sdus.judge(conns)
    assert rep["verdict"] == "pass", rep
    assert (rep["connections"], rep["joined_mid_stream"], rep["with_gap"]) == (2, 1, 0)
    assert rep["sdus"] == 1 + 6 + 1 and rep["full_sdus"] == 5 and rep["max_len"] == 12_288
    assert all(p["trailing_bytes"] == 0 for p in rep["per_connection"])


def test_without_the_filter_another_peers_bad_sdu_is_counted() -> None:
    rep = pcap_sdus.judge(pcap_sdus.read_connections(_soak_capture(), 3001))
    assert rep["verdict"] == "fail" and len(rep["malformed"]) == 1


def test_the_destination_filter_alone_drops_the_replies() -> None:
    conns = pcap_sdus.read_connections(_soak_capture(), 3001, dst_host=HS1)
    assert {c.opened for c in conns} == {True, False} and len(conns) == 4


def test_a_reused_four_tuple_is_two_connections() -> None:
    first = _segments(VIBE, 40000, HS1, 3001, _sdus(8, b"\x82\x00\x00"), isn=5)
    second = _segments(VIBE, 40000, HS1, 3001, _sdus(8, b"\x82\x00\x01"), isn=900_000)
    conns = pcap_sdus.read_connections(_pcap(first + second), 3001, src_host=VIBE)
    assert [c.stream() for c in conns] == [
        (_sdus(8, b"\x82\x00\x00"), False),
        (_sdus(8, b"\x82\x00\x01"), False),
    ]


def test_a_lost_segment_cuts_the_walk_there() -> None:
    stream = _sdus(3, BLOCK, responder=True)
    conns = pcap_sdus.read_connections(
        _pcap(_segments(VIBE, 40000, HS1, 3001, stream, skip={20})), 3001, src_host=VIBE
    )
    rep = pcap_sdus.judge(conns)
    assert rep["with_gap"] == 1 and rep["malformed"] == []
    assert rep["per_connection"][0]["bytes"] == 20 * 1448
    assert rep["verdict"] == "pass" and rep["full_sdus"] == 2  # 28,960 bytes: two whole


def test_an_oversized_sdu_fails() -> None:
    stream = struct.pack(">IHH", 0, 3, 13_000) + b"\x00" * 13_000
    rep = pcap_sdus.judge(
        pcap_sdus.read_connections(_pcap(_segments(VIBE, 40000, HS1, 3001, stream)), 3001)
    )
    assert rep["verdict"] == "fail" and rep["oversized"] == 1


def test_no_full_sdu_is_void_unless_waived() -> None:
    conns = pcap_sdus.read_connections(
        _pcap(_segments(VIBE, 40000, HS1, 3001, _sdus(8, b"\x82\x00\x00"))), 3001
    )
    assert pcap_sdus.judge(conns)["verdict"] == "void"
    assert pcap_sdus.judge(conns, require_full_sdu=False)["verdict"] == "pass"


def test_only_connections_opened_before_the_capture_is_void() -> None:
    conns = pcap_sdus.read_connections(
        _pcap(_segments(VIBE, 40000, HS1, 3001, b"\xff" * 3000, syn=False)), 3001
    )
    rep = pcap_sdus.judge(conns)
    assert rep["verdict"] == "void" and rep["joined_mid_stream"] == 1


def test_a_record_cut_short_at_the_end_is_ignored() -> None:
    pcap = _pcap(_segments(VIBE, 40000, HS1, 3001, _sdus(3, BLOCK)), linktype=1)
    conns = pcap_sdus.read_connections(pcap[:-100], 3001, src_host=VIBE)
    data, gap = conns[0].stream()
    assert not gap and len(data) < len(_sdus(3, BLOCK))


_HOSTS = ["--src-host", VIBE, "--dst-host", HS1]


@pytest.mark.parametrize(
    ("make", "hosts", "code", "verdict"),
    [
        (_soak_capture, _HOSTS, 0, "pass"),
        (lambda: _pcap(_segments("192.0.2.9", 1, HS1, 3001, b"\0" * 8)), _HOSTS, 2, "void"),
        (_soak_capture, ["--src-host", "192.0.2.9", "--dst-host", HS1], 1, "fail"),
        (lambda: b"not a pcap at all, just bytes", _HOSTS, 2, "void"),
    ],
    ids=["pass", "void", "fail", "unreadable"],
)
def test_the_cli_writes_the_battery_summary(tmp_path: Path, make, hosts, code, verdict) -> None:
    pcap = tmp_path / "sdu.pcap"
    pcap.write_bytes(make())
    summary = tmp_path / "summary.json"
    cmd = [sys.executable, str(SCRIPT), str(pcap), "--dst-port", "3001", *hosts]
    run = subprocess.run(
        [*cmd, "--summary", str(summary)], capture_output=True, text=True, check=False
    )
    assert run.returncode == code, run.stdout + run.stderr
    assert json.loads(summary.read_text())["verdict"] == verdict


# ---- the battery step, infra/devnet/scripts/sdu_pcap.sh, through a fake docker ----

DRIVER = Path(__file__).resolve().parents[3] / "infra/devnet/scripts/sdu_pcap.sh"

# Answers the calls sdu_pcap.sh makes: the compose containers by label, their
# names and default-network addresses, the sidecar's state. "docker run" stands
# in for tcpdump by writing FAKE_PCAP into the mounted folder. Every call is
# logged; anything else (compose, restart, kill, rm) fails, and so does any
# subcommand named in FAKE_FAIL ("run" with docker's 125).
_FAKE_DOCKER = r"""
import json, os, shutil, sys
a = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps(a) + "\n")
up = set(os.environ["FAKE_UP"].split(","))
if a[0] in os.environ.get("FAKE_FAIL", "").split(","):
    sys.exit(125 if a[0] == "run" else 1)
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
elif a[:2] == ["image", "inspect"] or a[0] == "stop":
    pass
elif a[0] == "run":
    mount = a[a.index("-v") + 1].split(":")[0]
    shutil.copy(os.environ["FAKE_PCAP"], os.path.join(mount, "sdu.pcap"))
    print("sidecar-id")
else:
    sys.exit(1)
"""


def _run_driver(tmp_path: Path, up: str, *args: str, **env: str):
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    (fake / "docker").write_text(f"#!{sys.executable}\n{_FAKE_DOCKER}")
    (fake / "docker").chmod(0o755)
    if not (fake / "python3").exists():
        (fake / "python3").symlink_to(sys.executable)
    (tmp_path / "fake.pcap").write_bytes(_soak_capture())
    battery = tmp_path / "battery"
    (battery / "03-n2n-soak").mkdir(parents=True, exist_ok=True)
    (battery / "03-n2n-soak" / "summary.json").write_text('{"verdict": "pass"}')
    step = battery / "04-sdu-pcap"
    full = {
        "PATH": f"{fake}:/usr/bin:/bin",
        "PROJECT": "vibe-devnet-test",
        "DEVNET_LOG_DIR": str(step),
        "BATTERY_DIR": str(battery),
        "UNTIL_STEP": "n2n-soak",
        "POLL_S": "0",
        "FAKE_LOG": str(tmp_path / "calls.jsonl"),
        "FAKE_UP": up,
        "FAKE_PCAP": str(tmp_path / "fake.pcap"),
        **env,
    }
    run = subprocess.run(
        ["bash", str(DRIVER), *args], env=full, capture_output=True, text=True, check=False
    )
    calls = [json.loads(line) for line in (tmp_path / "calls.jsonl").read_text().splitlines()]
    return run, step, calls


def test_the_step_captures_passively_and_judges_vibe_to_haskell_node_1(tmp_path: Path) -> None:
    run, step, calls = _run_driver(tmp_path, "haskell-node-1,haskell-node-2,vibe-relay")
    assert run.returncode == 0, run.stdout + run.stderr
    assert json.loads((step / "summary.json").read_text())["verdict"] == "pass"
    assert json.loads((step / "sdus.json").read_text())["connections"] == 2
    assert set(json.loads((step / "marks.json").read_text())) == {"CAPTURE_START", "CAPTURE_END"}
    assert {c[0] for c in calls} <= {"ps", "inspect", "image", "run", "stop"}
    [docker_run] = [c for c in calls if c[0] == "run"]
    assert "container:c1" in docker_run
    assert docker_run[-1] == "tcp port 3001 and not host 192.0.2.2"
    assert {c[-1] for c in calls if c[0] == "stop"} == {"vibe-devnet-test-sdupcap"}


def test_the_step_is_void_without_haskell_node_1(tmp_path: Path) -> None:
    run, step, calls = _run_driver(tmp_path, "haskell-node-2,vibe-relay")
    assert run.returncode == 2
    assert json.loads((step / "summary.json").read_text())["verdict"] == "void"
    assert not [c for c in calls if c[0] == "run"]


def test_the_step_is_void_when_vibe_never_ran(tmp_path: Path) -> None:
    run, step, _ = _run_driver(
        tmp_path, "haskell-node-1,haskell-node-2", UNTIL_STEP="", CAPTURE_S="0"
    )
    assert run.returncode == 2
    assert "never ran" in json.loads((step / "summary.json").read_text())["reason"]


def test_the_judge_reruns_on_the_step_folder(tmp_path: Path) -> None:
    run, step, before = _run_driver(
        tmp_path, "haskell-node-1,haskell-node-2,vibe-relay", "--capture-only"
    )
    assert run.returncode == 0 and not (step / "sdus.json").exists()
    run, step, after = _run_driver(tmp_path, "", "--judge")
    assert run.returncode == 0, run.stdout + run.stderr
    assert json.loads((step / "summary.json").read_text())["verdict"] == "pass"
    assert after == before  # the judge calls no docker


def test_a_failed_sidecar_start_is_a_void_setup_error(tmp_path: Path) -> None:
    run, step, calls = _run_driver(
        tmp_path, "haskell-node-1,haskell-node-2,vibe-relay", FAKE_FAIL="run"
    )
    assert run.returncode == 2, run.stdout + run.stderr
    summary = json.loads((step / "summary.json").read_text())
    assert summary == {"verdict": "void", "reason": "setup error: exit 125 before a verdict"}
    assert [c for c in calls if c[0] == "stop"]  # the EXIT trap still stops the sidecar


def test_a_sidecar_already_gone_at_the_end_is_still_judged(tmp_path: Path) -> None:
    run, step, _ = _run_driver(
        tmp_path, "haskell-node-1,haskell-node-2,vibe-relay", FAKE_FAIL="stop"
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert json.loads((step / "summary.json").read_text())["verdict"] == "pass"


def test_a_judge_crash_replaces_the_old_summary_with_a_void(tmp_path: Path) -> None:
    run, step, _ = _run_driver(
        tmp_path, "haskell-node-1,haskell-node-2,vibe-relay", "--capture-only"
    )
    assert json.loads((step / "summary.json").read_text())["verdict"] == "pass"
    shim = tmp_path / "bin" / "python3"
    shim.unlink()
    shim.write_text(
        "#!/bin/sh\n"
        'case "$1" in *pcap_sdus.py) echo Traceback >&2; exit 1 ;; esac\n'
        f'exec {sys.executable} "$@"\n'
    )
    shim.chmod(0o755)
    run, step, _ = _run_driver(tmp_path, "", "--judge")
    assert run.returncode == 2, run.stdout + run.stderr
    summary = json.loads((step / "summary.json").read_text())
    assert summary == {"verdict": "void", "reason": "setup error: exit 1 before a verdict"}


def test_from_step_judges_an_earlier_steps_capture(tmp_path: Path) -> None:
    """M7.7.2 part 1 on the tx-load capture: a later ``--judge`` step with
    ``FROM_STEP`` reads the capture step's folder, writes only its own.
    """
    run, capture_step, before = _run_driver(
        tmp_path, "haskell-node-1,haskell-node-2,vibe-relay", "--capture-only"
    )
    assert run.returncode == 0, run.stdout + run.stderr
    judge_step = tmp_path / "battery" / "05-sdu-judge"
    run, step, after = _run_driver(
        tmp_path, "", "--judge", FROM_STEP="sdu-pcap", DEVNET_LOG_DIR=str(judge_step)
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert step == capture_step  # the helper's default; the judge wrote judge_step
    assert json.loads((judge_step / "summary.json").read_text())["verdict"] == "pass"
    assert (judge_step / "sdus.json").exists() and not (judge_step / "sdu.pcap").exists()
    assert after == before  # the judge calls no docker


def test_from_step_without_a_capture_is_void(tmp_path: Path) -> None:
    (tmp_path / "calls.jsonl").write_text("")
    run, _, _ = _run_driver(
        tmp_path,
        "",
        "--judge",
        FROM_STEP="no-such-step",
        DEVNET_LOG_DIR=str(tmp_path / "battery" / "05-sdu-judge"),
    )
    assert run.returncode == 2
    summary = json.loads((tmp_path / "battery" / "05-sdu-judge" / "summary.json").read_text())
    assert summary["verdict"] == "void"


def test_from_step_needs_the_judge_mode(tmp_path: Path) -> None:
    (tmp_path / "calls.jsonl").write_text("")
    run, step, calls = _run_driver(tmp_path, "haskell-node-1,vibe-relay", FROM_STEP="sdu-pcap")
    assert run.returncode == 2
    assert json.loads((step / "summary.json").read_text())["verdict"] == "void"
    assert calls == []  # refused before any docker call


def _joined(stream: bytes, cut: int) -> list:
    """Vibe to haskell-node-1 on a connection open before the capture: its
    bytes from ``cut`` (mid-SDU) on, no SYN.
    """
    return pcap_sdus.read_connections(
        _pcap(_segments(VIBE, 40000, HS1, 3001, stream[cut:], syn=False)), 3001, VIBE, HS1
    )


LOAD = _sdus(4, b"\x02" * 300) + _sdus(3, BLOCK, responder=True) + _sdus(2, b"\x03" * 500)


def test_a_joined_connection_is_walked_from_its_first_n2n_sdu_start() -> None:
    conns = _joined(LOAD, 100)  # inside the first SDU's payload
    assert pcap_sdus.judge(conns)["verdict"] == "void"  # not joined: nothing to walk
    rep = pcap_sdus.judge(conns, join_mid_stream=True)
    assert rep["verdict"] == "pass", rep
    assert rep["per_connection"][0]["skipped"] == 8 + 300 - 100
    assert rep["full_sdus"] == 5 and rep["unsynced"] == 0


def test_an_oversized_sdu_after_the_start_of_a_joined_connection_fails() -> None:
    over = struct.pack(">IHH", 0, 0x8003, pcap_sdus.SDU_SIZE + 1) + b"\x00" * (
        pcap_sdus.SDU_SIZE + 1
    )
    keep_alive = _sdus(8, b"\x82\x00\x00") * pcap_sdus.SYNC_RUN  # the start is found before it
    rep = pcap_sdus.judge(_joined(LOAD + keep_alive + over, 100), join_mid_stream=True)
    assert rep["verdict"] == "fail" and rep["oversized"] == 1


def test_an_oversized_sdu_inside_the_sync_run_is_void_not_pass() -> None:
    over = struct.pack(">IHH", 0, 0x8003, pcap_sdus.SDU_SIZE + 1) + b"\x00" * (
        pcap_sdus.SDU_SIZE + 1
    )
    rep = pcap_sdus.judge(_joined(LOAD + over, 100), join_mid_stream=True)
    assert rep["verdict"] == "void" and rep["unsynced"] == 1


def test_a_joined_connection_with_no_n2n_start_is_void() -> None:
    rep = pcap_sdus.judge(_joined(b"\xff" * 20_000, 0), join_mid_stream=True)
    assert rep["verdict"] == "void" and rep["unsynced"] == 1


def test_a_joined_tail_shorter_than_an_sdu_is_only_counted() -> None:
    conns = [*_joined(b"\xff" * 300, 0)]
    conns += pcap_sdus.read_connections(
        _pcap(_segments(VIBE, 40001, HS1, 3001, LOAD)), 3001, VIBE, HS1
    )
    rep = pcap_sdus.judge(conns, join_mid_stream=True)
    assert rep["verdict"] == "pass" and rep["too_short"] == 1


def test_the_judge_step_passes_join_mid_stream_to_the_judge(tmp_path: Path) -> None:
    (tmp_path / "battery" / "04-sdu-pcap").mkdir(parents=True)
    run, _, _ = _run_driver(tmp_path, "haskell-node-1,haskell-node-2,vibe-relay", "--capture-only")
    assert run.returncode == 0, run.stdout + run.stderr
    judge_step = tmp_path / "battery" / "06-sdu-judge"
    run, _, _ = _run_driver(
        tmp_path,
        "",
        "--judge",
        FROM_STEP="sdu-pcap",
        JOIN_MID_STREAM="1",
        DEVNET_LOG_DIR=str(judge_step),
    )
    report = json.loads((judge_step / "sdus.json").read_text())
    # The soak capture's mid-stream vibe connection is 5,000 bytes of 0xff:
    # shorter than one SDU, so it is counted, and the verdict stays the soak's.
    assert report["too_short"] == 1 and report["verdict"] == "pass", report
