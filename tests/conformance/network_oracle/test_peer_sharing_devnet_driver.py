"""The M7.7.5 peer-sharing devnet driver, checked without a devnet.

``infra/devnet/scripts/peer_sharing_capture.sh`` (N1's last battery step) and
its helper ``infra/devnet/scripts/peer_sharing_devnet.py``:

* the helper's stdlib ``MsgSharePeers`` decoder reads what vibe's ported
  codec (``encodeRemoteAddress``'s little-endian IPv4 word) writes;
* ``prepare`` turns the environment's configuration into a ``PeerSharing:
  true`` one with absolute genesis paths, and node3's topology into IP
  literals; ``psrelay`` writes the relay's one-root, no-ledger topology;
* the octet check's verdicts, on synthetic captures;
* the driver's control flow against a fake ``docker`` on ``PATH``: vibe-relay
  recreated with the override before the relay starts, the capture's
  ``--raw-request-hex`` rows, ``summary.json`` and ``marks.json``, retries,
  a void on a setup error, and the by-hand setup.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from vibe.cardano.network import peersharing
from vibe.cardano.network.peersharing import MsgSharePeers, PeerAddress

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
HELPER = REPO / "infra/devnet/scripts/peer_sharing_devnet.py"
DRIVER = REPO / "infra/devnet/scripts/peer_sharing_capture.sh"
ENV_CONFIG = REPO / "tests/conformance/vectors/network/n2c-cli/env/configuration.yaml"
H1, H2, VIBE = "192.0.2.11", "192.0.2.12", "192.0.2.13"


def _load():
    spec = importlib.util.spec_from_file_location("peer_sharing_devnet_under_test", HELPER)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


ps = _load()


def _share(*peers: tuple[str, int]) -> str:
    msg = MsgSharePeers(PeerAddress(ip, port) for ip, port in peers)
    return peersharing.encode_message(msg).hex()


def _capture(
    path: Path, share_hex: str | None, handshake: str = "8301" + "0e" + "84182af5f4f4"
) -> Path:
    rows = [{"kind": "handshake", "received_hex": handshake}]
    if share_hex is not None:
        rows.append(
            {"kind": "share-peers", "amount": 10, "received_hex": share_hex, "expected": []}
        )
    rows.append({"kind": "raw-request", "sent_hex": ["81000a"], "outcome": "share-peers"})
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def test_decoder_reads_vibe_codec_bytes() -> None:
    peers = [(H1, 3001), ("198.51.100.200", 65535), ("2001:db8::1", 3001)]
    assert ps.decode_share_peers(bytes.fromhex(_share(*peers))) == peers
    assert ps.decode_share_peers(bytes.fromhex(_share())) == []
    # Definite-length lists read too (the decoder is not the codec under test).
    definite = bytes.fromhex("820181" + "8300" + "1a0b0200c0" + "190bb9")
    assert ps.decode_share_peers(definite) == [(H1, 3001)]


def test_patch_config_sets_peer_sharing_and_absolute_genesis() -> None:
    cfg = ps.patch_config(json.loads(ENV_CONFIG.read_text()))
    body = cfg["Configuration"]
    assert body["Network"]["PeerSharing"] is True
    assert body["Protocol"]["ShelleyGenesisFile"] == "/env/shelley-genesis.json"
    assert body["Protocol"]["ByronGenesisFile"] == "/env/byron-genesis.json"
    original = json.loads(ENV_CONFIG.read_text())["Configuration"]
    assert body["Protocol"]["ShelleyGenesisHash"] == original["Protocol"]["ShelleyGenesisHash"]
    assert body["Testing"] == original["Testing"]
    flat = ps.patch_config({"PeerSharing": False, "ShelleyGenesisFile": "/abs/s.json"})
    assert flat == {"PeerSharing": True, "ShelleyGenesisFile": "/abs/s.json"}
    flat = ps.patch_config({"PeerSharing": False, "TraceOptions": {"": {"severity": "Notice"}}})
    assert flat["TraceOptions"]["Net.PeerSelection.Selection"] == {"severity": "Debug"}


def test_topologies() -> None:
    topo = {
        "localRoots": [
            {
                "accessPoints": [
                    {"address": "haskell-node-1", "port": 3001},
                    {"address": "haskell-node-2", "port": 3001},
                ],
                "advertise": False,
                "hotValency": 2,
            }
        ],
        "publicRoots": [],
    }
    pristine = json.dumps(topo)
    out = ps.ip_topology(topo, {"haskell-node-1": H1, "haskell-node-2": H2})
    assert [a["address"] for a in out["localRoots"][0]["accessPoints"]] == [H1, H2]
    assert out["localRoots"][0]["hotValency"] == 2
    with pytest.raises(ValueError):
        ps.ip_topology(json.loads(pristine), {"haskell-node-1": H1})
    relay = ps.psrelay_topology(VIBE)
    assert relay["useLedgerAfterSlot"] == -1 and relay["publicRoots"] == []
    (root,) = relay["localRoots"]
    assert root["accessPoints"] == [{"address": VIBE, "port": 3001}]
    assert root["advertise"] is False and "bootstrapPeers" not in relay


_KEYLESS = "Node started: receive, serve and chainsel threads\n"


def _results(peer: str, either: dict) -> str:
    """One haskell-psrelay ``PeerShareResults`` line in the node's machine format."""
    data = {"kind": "PeerShareResults", "result": [[{"address": peer, "port": "3001"}, either]]}
    ns = "Net.PeerSelection.Selection.PeerShareResults"
    return json.dumps({"at": "2026-12-28T00:00:00.00Z", "ns": ns, "data": data}) + "\n"


def _answer(*ips: str) -> dict:
    return {"Right": [{"address": ip, "port": "3001"} for ip in ips]}


_NEITHER = _results(VIBE, _answer(VIBE))
_EMPTY = _results(VIBE, _answer())
NEVER = f"{H1}:3999"


@pytest.mark.parametrize(
    ("share", "vlog", "running", "plog", "verdict", "why"),
    [
        (_share((H1, 3001), (H2, 3001)), _KEYLESS, "true", "", "pass", "learned 2"),
        (_share((H2, 3001)), _KEYLESS, "true", "", "pass", "learned 1"),
        (_share(("12.2.0.192", 3001)), _KEYLESS, "true", "", "fail", "byte-reversed"),
        (_share((H1, 3001), ("198.51.100.7", 3001)), _KEYLESS, "true", "", "fail", "not given"),
        # An empty share: vibe is blamed only on the relay's own trace of vibe's answer.
        (_share((VIBE, 3001)), _KEYLESS, "true", _NEITHER, "fail", "name neither"),
        (_share(), _KEYLESS, "true", _NEITHER, "fail", "name neither"),
        (_share(), _KEYLESS, "true", "", "void", "no peer-share answer from vibe"),
        (_share(), _KEYLESS, "true", _results(H1, _answer(H2)), "void", "no peer-share answer"),
        (
            _share(),
            _KEYLESS,
            "true",
            _results(VIBE, {"Right": "PeerSharingNotRegisteredYet"}),
            "void",
            "no peer-share answer",
        ),
        (_share(), _KEYLESS, "true", _results(VIBE, _answer(H1)), "void", "not connected"),
        (_share(), _KEYLESS, "true", _results(VIBE, {"Left": "timeout"}), "fail", "timeout"),
        (_share((H1, 3001)), _KEYLESS, "false", "", "fail", "stopped"),
        (
            _share((H1, 3001)),
            _KEYLESS + "Traceback (most recent call last)\n",
            "true",
            "",
            "fail",
            "traceback",
        ),
        (_share((H1, 3001)), "", "true", "", "fail", "keyless"),
        (
            _share((H1, 3001)),
            _KEYLESS,
            "true",
            "PeerShareResults 11.2.0.192\n",
            "fail",
            "byte-reversed",
        ),
        (None, _KEYLESS, "true", "", "void", "closed"),
    ],
)
def test_check_verdicts(tmp_path, share, vlog, running, plog, verdict, why) -> None:
    cap = _capture(tmp_path / "c.jsonl", share)
    (tmp_path / "v.log").write_text(vlog)
    (tmp_path / "p.log").write_text(plog)
    out = tmp_path / "summary.json"
    rc = ps.main(
        ["check", "--capture", str(cap), "--expect", f"{H1}:3001", "--expect", f"{H2}:3001"]
        + ["--vibe", f"{VIBE}:3001", "--vibe-log", str(tmp_path / "v.log")]
        + ["--vibe-running", running, "--psrelay-log", str(tmp_path / "p.log"), "--out", str(out)]
    )
    summary = json.loads(out.read_text())
    assert summary["verdict"] == verdict and why in summary["reason"], summary
    assert rc == {"pass": 0, "fail": 1, "void": 2}[verdict]


def test_check_void_on_refused_handshake_or_no_file(tmp_path) -> None:
    out = tmp_path / "s.json"
    cap = _capture(tmp_path / "c.jsonl", _share((H1, 3001)), handshake="820280")
    assert (
        ps.main(["check", "--capture", str(cap), "--vibe", f"{VIBE}:3001", "--out", str(out)]) == 2
    )
    assert "refused" in json.loads(out.read_text())["reason"]
    cap = _capture(tmp_path / "c.jsonl", "8201" + "9f" + "8302" + "00" + "00" + "ff")
    assert (
        ps.main(["check", "--capture", str(cap), "--vibe", f"{VIBE}:3001", "--out", str(out)]) == 2
    )
    assert "undecodable" in json.loads(out.read_text())["reason"]
    missing = str(tmp_path / "none.jsonl")
    assert (
        ps.main(["check", "--capture", missing, "--vibe", f"{VIBE}:3001", "--out", str(out)]) == 2
    )


FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, re, sys
from pathlib import Path
argv = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps({"argv": argv, "COMPOSE_FILE": os.environ.get("COMPOSE_FILE", ""),
                        "COMPOSE_PROJECT_NAME": os.environ.get("COMPOSE_PROJECT_NAME", "")}) + "\n")
ips = json.loads(os.environ["FAKE_IPS"])
if argv[0] == "inspect":
    fmt, cid = argv[2], argv[3]
    if "State.Running" in fmt:
        print("true")
    else:
        assert '"' + os.environ["PROJECT"] + '_default"' in fmt, fmt
        print(ips.get(cid[4:], ""))
    sys.exit(0)
assert argv[0] == "compose", argv
rest = []
it = iter(argv[1:])
for a in it:
    if a == "--profile":
        next(it)
    else:
        rest.append(a)
cmd = rest[0]
if cmd == "ps":
    print("cid-" + rest[-1])
elif cmd == "logs":
    p = Path(os.environ["FAKE_DIR"]) / (rest[-1] + ".log")
    print(p.read_text() if p.is_file() else "", end="")
elif cmd == "run":
    if "cat" in rest:
        name = {"/env/configuration.yaml": "configuration.yaml",
                "/env/node-data/node3/topology.json": "topology.json",
                "/env/devnet.json": "devnet.json"}[rest[-1]]
        print((Path(os.environ["FAKE_DIR"]) / name).read_text(), end="")
    elif any(a.endswith("n2n_peer_sharing_capture.py") for a in rest):
        vols = dict(rest[i + 1].split(":")[1::-1][:2] for i, a in enumerate(rest) if a == "-v")
        out = rest[rest.index("--out") + 1]
        host = Path(vols["/out"]) / Path(out).name
        host.write_text((Path(os.environ["FAKE_DIR"]) / "capture.jsonl").read_text())
"""


def _fake(tmp_path: Path, share: str, ips: dict[str, str] | None = None) -> dict[str, str]:
    bindir, fake = tmp_path / "bin", tmp_path / "fake"
    bindir.mkdir()
    fake.mkdir()
    docker = bindir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    (fake / "configuration.yaml").write_text(ENV_CONFIG.read_text())
    topo = {
        "localRoots": [
            {
                "accessPoints": [
                    {"address": "haskell-node-1", "port": 3001},
                    {"address": "haskell-node-2", "port": 3001},
                ],
                "advertise": False,
                "hotValency": 2,
                "warmValency": 2,
            }
        ],
        "publicRoots": [],
    }
    (fake / "topology.json").write_text(json.dumps(topo))
    (fake / "devnet.json").write_text(json.dumps({"testnet_magic": 42}))
    (fake / "vibe-relay.log").write_text(_KEYLESS)
    (fake / "haskell-psrelay.log").write_text(_EMPTY)  # the control: vibe answers []
    _capture(fake / "capture.jsonl", share)
    step = tmp_path / "step"
    step.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "BATTERY_"))}
    env.update(
        PATH=f"{bindir}{os.pathsep}{env['PATH']}",
        FAKE_LOG=str(tmp_path / "calls.jsonl"),
        FAKE_DIR=str(fake),
        FAKE_IPS=json.dumps(
            ips or {"haskell-node-1": H1, "haskell-node-2": H2, "vibe-relay": VIBE}
        ),
        PROJECT="p1",
        DEVNET_LOG_DIR=str(step),
        WARM_S="0",
        RETRY_S="0",
    )
    return env


def _battery(env: dict[str, str], tmp_path: Path) -> dict[str, str]:
    env = dict(env, BATTERY_DIR=str(tmp_path), COMPOSE_PROJECT_NAME="p1")
    env["COMPOSE_FILE"] = "infra/devnet/docker-compose.yml:infra/devnet/relay-alias.yml"
    return env


def _run(env: dict[str, str], tmp_path: Path) -> tuple[int, dict, list[dict]]:
    proc = subprocess.run(
        ["bash", str(DRIVER)], env=env, capture_output=True, text=True, timeout=120
    )
    summary = json.loads((tmp_path / "step/summary.json").read_text())
    calls = [json.loads(x) for x in (tmp_path / "calls.jsonl").read_text().splitlines()]
    assert proc.returncode in (0, 1, 2), proc.stderr
    return proc.returncode, summary, calls


def _compose(calls: list[dict], sub: str) -> list[dict]:
    return [c for c in calls if c["argv"][0] == "compose" and sub in c["argv"]]


def test_driver_pass_in_a_battery(tmp_path) -> None:
    rc, summary, calls = _run(_battery(_fake(tmp_path, _share((H1, 3001))), tmp_path), tmp_path)
    assert (rc, summary["verdict"]) == (0, "pass"), summary
    assert summary["learned"] == [f"{H1}:3001"]
    ups = _compose(calls, "up")
    assert [c["argv"][-1] for c in ups] == ["vibe-relay", "haskell-psrelay"] * 2  # control, main
    assert all("--force-recreate" in c["argv"] and "--no-deps" in c["argv"] for c in ups)
    assert not _compose(calls, "build"), "a battery step builds nothing"
    for c in _compose(calls, "compose"):
        assert c["COMPOSE_FILE"] == (
            "infra/devnet/docker-compose.yml:infra/devnet/relay-alias.yml"
            ":infra/devnet/peer-sharing/docker-compose.peer-sharing.yml"
        )
        assert "-f" not in c["argv"]
    (cap,) = [c for c in calls if "/scripts/n2n_peer_sharing_capture.py" in c["argv"]]
    a = cap["argv"]
    raw = [a[i + 1] for i, x in enumerate(a) if x == "--raw-request-hex"]
    assert raw == ["81000a", "8002,82000a"]
    assert [a[i + 1] for i, x in enumerate(a) if x == "--expect"] == [f"{H1}:3001", f"{H2}:3001"]
    step = tmp_path / "step"
    assert set(json.loads((step / "marks.json").read_text())) == {
        "VIBE_RECREATE_control",
        "PSRELAY_START_control",
        "VIBE_RECREATE",
        "PSRELAY_START",
        "CAPTURE_START",
    }
    assert json.loads((step / "control/summary.json").read_text())["verdict"] == "pass"
    for phase, advertise in (("control", False), ("ps", True)):
        topo = json.loads((step / f"{phase}/vibe-topology.json").read_text())
        roots, never = topo["localRoots"]
        assert [p["address"] for p in roots["accessPoints"]] == [H1, H2]
        assert roots["advertise"] is advertise
        assert never["accessPoints"] == [{"address": H1, "port": 3999}]
        assert never["advertise"] is True
    relay = json.loads((step / "ps/psrelay-topology.json").read_text())
    assert relay["localRoots"][0]["accessPoints"][0]["address"] == VIBE
    cfg = json.loads((step / "ps/configuration.yaml").read_text())
    assert cfg["Configuration"]["Network"]["PeerSharing"] is True
    options = cfg["Configuration"]["HermodTracing"]["TraceOptions"]
    assert options["Net.PeerSelection.Selection"] == {"severity": "Debug"}
    assert options["Net.PeerSelection"] == {"severity": "Silence"}  # the rest stays silent
    assert (step / "n2n_peer_sharing.jsonl").read_text() == (
        step / "n2n_peer_sharing.1.jsonl"
    ).read_text()


def test_driver_retries_then_fails(tmp_path) -> None:
    env = dict(_battery(_fake(tmp_path, _share()), tmp_path), TRIES="2")
    (tmp_path / "fake/haskell-psrelay.log").write_text(_NEITHER)
    rc, summary, calls = _run(env, tmp_path)
    assert (rc, summary["verdict"], summary["attempt"]) == (1, "fail", 2), summary
    assert len([c for c in calls if "/scripts/n2n_peer_sharing_capture.py" in c["argv"]]) == 2


def test_driver_void_without_an_address(tmp_path) -> None:
    env = _battery(_fake(tmp_path, _share((H1, 3001)), ips={"haskell-node-2": H2}), tmp_path)
    rc, summary, calls = _run(env, tmp_path)
    assert (rc, summary["verdict"]) == (2, "void"), summary
    assert "haskell-node-1" in summary["reason"]
    assert not _compose(calls, "up"), "nothing is recreated after a setup error"


def test_driver_by_hand_sets_up_the_network(tmp_path) -> None:
    rc, summary, calls = _run(_fake(tmp_path, _share((H1, 3001), (H2, 3001))), tmp_path)
    assert (rc, summary["verdict"]) == (0, "pass"), summary
    assert calls[0]["argv"][-2:] == ["devnet-init", "vibe-relay"] and "build" in calls[0]["argv"]
    assert [c["argv"][-2:] for c in _compose(calls, "up")][0] == [
        "haskell-node-1",
        "haskell-node-2",
    ]
    assert all(c["COMPOSE_PROJECT_NAME"] == "p1" for c in _compose(calls, "compose"))
    assert calls[0]["COMPOSE_FILE"].startswith("infra/devnet/docker-compose.yml:")


def test_driver_control_fail_stops_before_the_main_phase(tmp_path) -> None:
    env = _battery(_fake(tmp_path, _share((H1, 3001))), tmp_path)
    (tmp_path / "fake/haskell-psrelay.log").write_text(_results(VIBE, _answer(H1)))
    rc, summary, calls = _run(env, tmp_path)
    assert (rc, summary["verdict"], summary["phase"]) == (1, "fail", "control"), summary
    assert "with advertise false vibe shared" in summary["reason"]
    assert [c["argv"][-1] for c in _compose(calls, "up")] == ["vibe-relay", "haskell-psrelay"]
    assert not [c for c in calls if "/scripts/n2n_peer_sharing_capture.py" in c["argv"]]


def test_driver_without_the_control(tmp_path) -> None:
    env = dict(_battery(_fake(tmp_path, _share((H1, 3001))), tmp_path), CONTROL="0")
    rc, summary, calls = _run(env, tmp_path)
    assert (rc, summary["verdict"]) == (0, "pass"), summary
    assert [c["argv"][-1] for c in _compose(calls, "up")] == ["vibe-relay", "haskell-psrelay"]
    assert not (tmp_path / "step/control").exists()


@pytest.mark.parametrize(
    ("plog", "vlog", "verdict", "why"),
    [
        (_EMPTY, _KEYLESS, "pass", "no peer shared"),
        (_results(VIBE, _answer(VIBE)), _KEYLESS, "pass", "no peer shared"),
        (_results(VIBE, _answer(H2)), _KEYLESS, "fail", f"shared {H2}:3001"),
        (_results(VIBE, _answer(H1)), _KEYLESS, "fail", "advertise false"),
        (_results(VIBE, {"Right": [{"address": H1, "port": "3999"}]}), _KEYLESS, "fail", NEVER),
        (_results(VIBE, {"Left": "timeout"}), _KEYLESS, "fail", "timeout"),
        ("", _KEYLESS, "void", "no peer-share answer"),
        (_results(H1, _answer()), _KEYLESS, "void", "no peer-share answer"),
        (_EMPTY, "", "fail", "keyless"),
    ],
)
def test_control_verdicts(tmp_path, plog, vlog, verdict, why) -> None:
    (tmp_path / "v.log").write_text(vlog)
    (tmp_path / "p.log").write_text(plog)
    out = tmp_path / "summary.json"
    rc = ps.main(
        ["check-control", "--expect", f"{H1}:3001", "--expect", f"{H2}:3001", "--never", NEVER]
        + ["--vibe", f"{VIBE}:3001", "--vibe-log", str(tmp_path / "v.log")]
        + ["--vibe-running", "true", "--psrelay-log", str(tmp_path / "p.log"), "--out", str(out)]
    )
    summary = json.loads(out.read_text())
    assert summary["verdict"] == verdict and why in summary["reason"], summary
    assert rc == {"pass": 0, "fail": 1, "void": 2}[verdict]


@pytest.mark.parametrize(
    ("share", "plog"),
    [
        (_share((H1, 3001), (H1, 3999)), ""),
        (_share((H1, 3001)), _results(VIBE, {"Right": [{"address": H1, "port": "3999"}]})),
    ],
)
def test_a_never_connected_peer_shared_fails(tmp_path, share, plog) -> None:
    cap = _capture(tmp_path / "c.jsonl", share)
    (tmp_path / "v.log").write_text(_KEYLESS)
    (tmp_path / "p.log").write_text(plog)
    out = tmp_path / "summary.json"
    rc = ps.main(
        ["check", "--capture", str(cap), "--expect", f"{H1}:3001", "--expect", f"{H2}:3001"]
        + ["--never", NEVER, "--vibe", f"{VIBE}:3001", "--vibe-log", str(tmp_path / "v.log")]
        + ["--vibe-running", "true", "--psrelay-log", str(tmp_path / "p.log"), "--out", str(out)]
    )
    summary = json.loads(out.read_text())
    assert (rc, summary["verdict"]) == (1, "fail") and "never connected" in summary["reason"]


def test_topology_advertise_and_never() -> None:
    topo = {
        "localRoots": [
            {"accessPoints": [{"address": "haskell-node-1", "port": 3001}], "advertise": False}
        ],
        "publicRoots": [],
    }
    out = ps.ip_topology(topo, {"haskell-node-1": H1}, True, ((H1, 3999),))
    assert out["localRoots"][0]["advertise"] is True
    assert out["localRoots"][1]["accessPoints"] == [{"address": H1, "port": 3999}]
    assert out["localRoots"][1]["advertise"] is True
    with pytest.raises(ValueError):
        ps.ip_topology({"localRoots": []}, {}, None, (("not-an-ip", 1),))
