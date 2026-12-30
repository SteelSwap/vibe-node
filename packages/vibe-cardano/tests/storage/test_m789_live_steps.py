"""The M7.8.9 live-check steps, checked without Docker.

``infra/devnet/scripts/submit_to_vibe.py`` (the transaction mutations, the
LocalTxMonitor client's bytes, the judge's retry rule), the step
``battery_steps/submit_to_vibe.sh`` (its dry run), the manifest
``batteries/m789-submit.toml`` and ``vibe.tools.devnet.sync_measure.analyse``.
The live run itself is in infra/devnet/results/m7.8.9/.
"""

from __future__ import annotations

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

from vibe.tools.devnet import battery
from vibe.tools.devnet.sync_measure import analyse, verdict

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
SCRIPTS = REPO / "infra/devnet/scripts"
VECTORS = REPO / "tests/conformance/vectors/ledger/n2c_submit.jsonl"


def _load():
    spec = importlib.util.spec_from_file_location("submit_to_vibe", SCRIPTS / "submit_to_vibe.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


stv = _load()


@pytest.fixture(scope="module")
def valid() -> tuple[bytes, bytes]:
    """A cardano-cli-signed Conway transaction from the 11.2.4 devnet, and its vkey."""
    for line in VECTORS.read_text().splitlines():
        r = json.loads(line)
        if r["label"] == "control_valid":
            tx = bytes.fromhex(r["cbor"])
            return tx, _witnesses(tx)[0][0]
    raise AssertionError("no control_valid row")


def _witnesses(tx: bytes) -> list:
    """Key 0 of the witness set, behind its tag 258 (probe_header_pv.dec: ("tag", n, v))."""
    raw = stv.dec(tx)[0][1][0]
    assert raw[:2] == ("tag", 258)
    return raw[2]


def test_signature_and_vkey_lengths(valid) -> None:
    tx, vkey = valid
    assert len(_witnesses(tx)[0][1]) == 64
    for how, (klen, slen) in {"sig-63": (32, 63), "sig-65": (32, 65), "vkey-31": (31, 64)}.items():
        w = _witnesses(stv.mutate(tx, vkey, how))
        assert [len(w[0][0]), len(w[0][1])] == [klen, slen], how
        # The body is untouched: the txid is the original's.
        assert stv.n2c.txid_of(stv.mutate(tx, vkey, how)) == stv.n2c.txid_of(tx)


def test_flip_changes_one_signature_byte(valid) -> None:
    tx, vkey = valid
    out = stv.mutate(tx, vkey, "sig-flip")
    assert len(out) == len(tx)
    diff = [i for i, (a, b) in enumerate(zip(tx, out, strict=True)) if a != b]
    assert len(diff) == 1
    assert _witnesses(out)[0][1][-1] == _witnesses(tx)[0][1][-1] ^ 1


def test_duplicate_witness_keeps_the_tag_and_doubles_the_set(valid) -> None:
    tx, vkey = valid
    out = stv.mutate(tx, vkey, "dup-witness")
    items = _witnesses(out)
    assert len(items) == 2 and items[0] == items[1] == _witnesses(tx)[0]
    assert len(out) == len(tx) + 1 + 2 + 32 + 2 + 64  # one witness more, same header width
    assert stv.n2c.txid_of(out) == stv.n2c.txid_of(tx)


def test_trailing_byte(valid) -> None:
    tx, vkey = valid
    assert stv.mutate(tx, vkey, "trailing") == tx + b"\x00"
    sent = stv.n2c.msg_submit_tx(tx + b"\x00")
    assert sent.startswith(b"\x82\x00\x82\x06\xd8\x18")


def test_verdict_and_settled() -> None:
    assert stv.verdict({"outcome": "MsgRejectTx", "reason_hex": "8201"}) == "MsgRejectTx:8201"
    assert stv.verdict({"outcome": "connection_closed", "closed_by": "EOF"}) == "connection_closed"
    assert stv.settled({"slot": 5}, {"slot": 5})
    assert not stv.settled({"slot": 5}, {"slot": 6})
    assert not stv.settled({"slot": 5}, {"error": "x"})


def test_judge_retries_only_a_rejection_pair_that_raced_a_tip(valid, monkeypatch) -> None:
    tx, _ = valid
    answers = iter(
        [
            (
                {"outcome": "MsgRejectTx", "reason_hex": "aa"},
                {"outcome": "MsgRejectTx", "reason_hex": "bb"},
            ),
            (
                {"outcome": "MsgRejectTx", "reason_hex": "aa"},
                {"outcome": "MsgRejectTx", "reason_hex": "aa"},
            ),
        ]
    )
    slots = iter([10, 11, 10, 11, 12, 12, 12, 12])  # moved, then settled
    pending: list = []

    def submit(sock, magic, t):
        if not pending:
            pending.extend(next(answers))
        return dict(pending.pop(0))

    monkeypatch.setattr(stv, "submit", submit)
    monkeypatch.setattr(
        stv, "monitor", lambda sock, magic, ids=(): {"slot": next(slots), "has": {}}
    )
    out = stv.judge("h", "v", 42, tx, retries=5)
    assert out["attempts"] == 2 and out["verdict_match"]

    # Settled slots and different bytes: a real disagreement, not sent again.
    monkeypatch.setattr(stv, "monitor", lambda sock, magic, ids=(): {"slot": 7, "has": {}})
    answers = iter(
        [
            (
                {"outcome": "MsgRejectTx", "reason_hex": "aa"},
                {"outcome": "MsgRejectTx", "reason_hex": "bb"},
            )
        ]
    )
    pending.clear()
    out = stv.judge("h", "v", 42, tx, retries=5)
    assert out["attempts"] == 1 and not out["verdict_match"]

    # An accept on one side is never sent again.
    answers = iter([({"outcome": "MsgAcceptTx"}, {"outcome": "connection_closed"})])
    pending.clear()
    monkeypatch.setattr(
        stv, "monitor", lambda sock, magic, ids=(): {"slot": next(iter([1, 2, 3, 4])), "has": {}}
    )
    out = stv.judge("h", "v", 42, tx, retries=5)
    assert out["attempts"] == 1 and not out["verdict_match"]


POOL = {"slot": 40, "capacity": 129024, "size": 237, "count": 1, "has": {}}


def _check(monkeypatch, capsys, tmp_path, cases, *, retries: int = 3) -> tuple[int, dict]:
    """``cmd_check`` end to end with the nodes scripted: ``cases`` maps a case to
    ``(haskell answer, vibe answer, haskell mempools, vibe mempools)``, the
    mempools a list of LocalTxMonitor answers (the last one repeats).
    """
    (tmp_path / "devnet.json").write_text('{"testnet_magic": 42}')
    monkeypatch.setattr(stv, "ENV", tmp_path)
    monkeypatch.setattr(stv, "SOCKETS", Path("/sockets"))
    monkeypatch.setattr(stv, "wait_synced", lambda *a: {"synced": True})
    monkeypatch.setattr(stv, "Cli", lambda *a: None)
    monkeypatch.setattr(stv, "Key", lambda *a: None)
    names = list(cases)
    monkeypatch.setattr(
        stv,
        "build_cases",
        lambda cli, key, cs: [{"case": c, "tx": bytes([i]) * 8} for i, c in enumerate(names)],
    )
    monkeypatch.setattr(stv.n2c, "txid_of", lambda tx: tx[:1].hex() * 32)
    state = {"case": None, "polls": {"h": 0, "v": 0}}

    def side(sock: str) -> str:
        return "h" if "/haskell-node-1/" in sock else "v"

    def submit(sock, magic, tx):
        state["case"] = names[tx[0]]
        state["polls"] = {"h": 0, "v": 0}
        h, v, _, _ = cases[state["case"]]
        return dict(h if side(sock) == "h" else v)

    def monitor(sock, magic, ids=()):
        if not ids:  # the snapshot before the submission
            return dict(POOL)
        _, _, hm, vm = cases[state["case"]]
        k = side(sock)
        seq = hm if k == "h" else vm
        out = seq[min(state["polls"][k], len(seq) - 1)]
        state["polls"][k] += 1
        return dict(out)

    monkeypatch.setattr(stv, "submit", submit)
    monkeypatch.setattr(stv, "monitor", monitor)
    args = stv.argparse.Namespace(
        haskell="haskell-node-1",
        vibe="vibe-relay",
        key=3,
        cases=",".join(c for c in names if c in stv.CASES) or "all",
        retries=retries,
        sync_timeout=1.0,
    )
    rc = stv.cmd_check(args)
    lines = capsys.readouterr().out.splitlines()
    summary = [ln for ln in lines if ln.startswith("SUBMIT-SUMMARY ")]
    return rc, json.loads(summary[-1][len("SUBMIT-SUMMARY ") :])


ACCEPT = {"outcome": "MsgAcceptTx"}


@pytest.mark.parametrize("failure", ["error", "timeout", "unexpected", "handshake_refused"])
def test_the_same_transport_failure_on_both_sides_is_void_not_agreement(
    failure, monkeypatch, capsys, tmp_path
) -> None:
    """No answer from the oracle voids the case: the old step passed (exit 0): both sides "error" counted as agreement."""
    gone = {"outcome": failure, "error": "x"}
    rc, out = _check(monkeypatch, capsys, tmp_path, {"valid": (gone, gone, [POOL], [POOL])})
    assert (rc, out["verdict"]) == (2, "void")
    assert out["void_cases"] == ["valid"]
    assert out["table"][0]["match"] is None


def test_a_missing_outcome_and_a_failed_haskell_monitor_are_void(
    monkeypatch, capsys, tmp_path
) -> None:
    rc, out = _check(
        monkeypatch,
        capsys,
        tmp_path,
        {
            "valid": ({}, {}, [POOL], [POOL]),
            "resubmit": (ACCEPT, ACCEPT, [{"error": "connect"}], [POOL]),
        },
    )
    assert (rc, out["verdict"]) == (2, "void")
    assert out["void_cases"] == ["valid", "resubmit"]


def test_vibe_alone_failing_where_haskell_answered_is_a_mismatch(
    monkeypatch, capsys, tmp_path
) -> None:
    rc, out = _check(
        monkeypatch,
        capsys,
        tmp_path,
        {"valid": (ACCEPT, {"outcome": "timeout"}, [POOL], [POOL])},
    )
    assert (rc, out["verdict"], out["verdict_mismatches"]) == (1, "fail", ["valid"])


def test_a_mismatch_outranks_a_void_case(monkeypatch, capsys, tmp_path) -> None:
    gone = {"outcome": "error", "error": "x"}
    rc, out = _check(
        monkeypatch,
        capsys,
        tmp_path,
        {
            "valid": (gone, gone, [POOL], [POOL]),
            "sig-flip": (
                {"outcome": "MsgRejectTx", "reason_hex": "aa"},
                {"outcome": "MsgRejectTx", "reason_hex": "bb"},
                [POOL],
                [POOL],
            ),
        },
    )
    assert (rc, out["verdict"]) == (1, "fail")
    assert out["verdict_mismatches"] == ["sig-flip"] and out["void_cases"] == ["valid"]


def test_a_mempool_mismatch_fails_the_step(monkeypatch, capsys, tmp_path) -> None:
    """Same verdicts, vibe's mempool not Haskell's at the same slot: the old step passed."""
    rc, out = _check(
        monkeypatch,
        capsys,
        tmp_path,
        {"valid": (ACCEPT, ACCEPT, [POOL], [dict(POOL, count=0, size=0)])},
    )
    assert (rc, out["verdict"], out["mempool_mismatches"]) == (1, "fail", ["valid"])
    assert out["verdict_mismatches"] == []
    # vibe's LocalTxMonitor failing is a mismatch too.
    rc, out = _check(
        monkeypatch, capsys, tmp_path, {"valid": (ACCEPT, ACCEPT, [POOL], [{"error": "x"}])}
    )
    assert (rc, out["mempool_mismatches"]) == (1, ["valid"])


def test_mempools_at_different_slots_are_asked_again(monkeypatch, capsys, tmp_path) -> None:
    moved = dict(POOL, slot=41, count=0, size=0)
    rc, out = _check(
        monkeypatch,
        capsys,
        tmp_path,
        {"valid": (ACCEPT, ACCEPT, [moved, moved], [POOL, moved])},
    )
    assert (rc, out["verdict"]) == (0, "pass")
    # Still apart after every retry: a mismatch.
    rc, out = _check(
        monkeypatch,
        capsys,
        tmp_path,
        {"valid": (ACCEPT, ACCEPT, [moved], [POOL])},
        retries=2,
    )
    assert (rc, out["mempool_mismatches"]) == (1, ["valid"])


def test_every_answer_the_same_passes(monkeypatch, capsys, tmp_path) -> None:
    closed = {"outcome": "connection_closed", "closed_by": "EOF"}
    rc, out = _check(
        monkeypatch,
        capsys,
        tmp_path,
        {"valid": (ACCEPT, ACCEPT, [POOL], [POOL]), "sig-63": (closed, closed, [POOL], [POOL])},
    )
    assert (rc, out["verdict"], out["void_cases"]) == (0, "pass", [])


def _sdu(proto: int, payload: bytes) -> bytes:
    return struct.pack(">IHH", 0, proto | 0x8000, len(payload)) + payload


def test_monitor_speaks_local_tx_monitor() -> None:
    """The client's bytes, against a scripted responder on a Unix socket."""
    short = tempfile.mkdtemp(prefix="m789", dir="/tmp")  # AF_UNIX paths are short
    path = os.path.join(short, "s")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(1)
    txid = "11" * 32
    got: list[tuple[int, bytes]] = []
    replies = {
        b"\x81\x01": b"\x82\x02\x19\x05\x4f",  # MsgAcquired 1359
        b"\x81\x09": b"\x82\x0a\x83\x1a\x00\x02\xc0\x00\x18\xcc\x01",  # sizes [180224, 204, 1]
        b"\x82\x07\x82\x06\x58\x20" + bytes.fromhex(txid): b"\x82\x08\xf5",
    }

    def serve() -> None:
        conn, _ = srv.accept()
        with conn:
            buf = b""
            while True:
                data = conn.recv(65536)
                if not data:
                    return
                buf += data
                while len(buf) >= 8:
                    _ts, proto, n = struct.unpack(">IHH", buf[:8])
                    if len(buf) < 8 + n:
                        break
                    msg, buf = buf[8 : 8 + n], buf[8 + n :]
                    got.append((proto, msg))
                    if proto == 0:
                        conn.sendall(_sdu(0, b"\x83\x01\x19\x80\x17\x82\x18\x2a\xf4"))
                    elif msg in replies:
                        conn.sendall(_sdu(9, replies[msg]))

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    out = stv.monitor(path, 42, [txid])
    t.join(timeout=5)
    srv.close()
    shutil.rmtree(short, ignore_errors=True)
    assert out == {
        "slot": 1359,
        "capacity": 180224,
        "size": 204,
        "count": 1,
        "sizes_hex": "820a831a0002c00018cc01",
        "has": {txid: True},
    }
    assert [p for p, _ in got] == [0, 9, 9, 9, 9, 9]
    assert got[-2:] == [(9, b"\x81\x03"), (9, b"\x81\x00")]


def test_submit_reports_a_close_during_the_handshake() -> None:
    """A node that closes before answering the handshake is a transport failure
    (``error``, no answer), not a ``Closed`` escaping ``submit`` and ending the
    step with no ``SUBMIT-SUMMARY``: on the Haskell side that case is void.
    """
    short = tempfile.mkdtemp(prefix="m789", dir="/tmp")  # AF_UNIX paths are short
    path = os.path.join(short, "s")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(1)

    def serve() -> None:
        conn, _ = srv.accept()
        with conn:
            conn.recv(65536)  # MsgProposeVersions, then close with no reply

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        out = stv.submit(path, 42, b"\x84\x80\x80\xf5\xf6")
    finally:
        t.join(timeout=5)
        srv.close()
        shutil.rmtree(short, ignore_errors=True)
    assert out["outcome"] == "error" and out["error"].startswith("Closed")
    assert not stv.answered(out)


def test_monitor_reports_a_missing_socket(tmp_path) -> None:
    assert "error" in stv.monitor(str(tmp_path / "none.socket"), 42)


def test_manifest_and_dry_run() -> None:
    m = battery.load_manifest((REPO / "infra/devnet/batteries/m789-submit.toml").read_text(), REPO)
    assert [s["name"] for s in m["steps"]] == ["chain-at-20", "start-vibe-relay", "submit-to-vibe"]
    env = {k: v for k, v in os.environ.items() if k not in ("DEVNET_LOG_DIR", "COMPOSE_FILE")}
    r = subprocess.run(
        [str(SCRIPTS / "battery_steps/submit_to_vibe.sh")],
        env={**env, "SUBMIT_DRY_RUN": "1", "SUBMIT_CASES": "valid,sig-63"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert "tx-submit /opt/submit/submit_to_vibe.py check" in r.stdout
    assert "--cases valid,sig-63" in r.stdout


def test_cases_are_documented() -> None:
    doc = stv.__doc__
    for c in stv.CASES:
        assert f"\n{c} " in doc, c


# ---------------------------------------------------------------------------
# sync_measure.analyse
# ---------------------------------------------------------------------------


def _tip(t: float, hb: int, vb: int | None, mem: dict | None = None) -> dict:
    row = {"t": t, "haskell-node-1": {"block_no": hb, "slot": hb * 20, "hash": f"h{hb}"}}
    row["vibe-relay"] = (
        {"error": "connect"} if vb is None else {"block_no": vb, "slot": vb * 20, "hash": f"h{vb}"}
    )
    if mem is not None:
        row["vibe-relay"]["mempool"] = mem
    return row


def _mem(ts: float, node: str, cur: int) -> dict:
    return {
        "ts": ts,
        "node": node,
        "kind": "vibe",
        "pid": 1,
        "vmrss_kb": cur // 1024,
        "cgroup_current_bytes": cur,
    }


def test_analyse_catchup_and_steady() -> None:
    tips = [_tip(99.0, 1000, None), _tip(101.0, 1000, None), _tip(110.0, 1001, 100)]
    tips += [_tip(110.0 + i, 1001, 100 + 100 * i) for i in range(1, 10)]
    tips += [_tip(120.0, 1002, 1002, {"capacity": 180224, "size": 400, "count": 2})]
    tips += [
        _tip(
            120.0 + i, 1002 + i // 10, 1002 + i // 10, {"capacity": 180224, "size": 0, "count": 0}
        )
        for i in range(1, 60)
    ]
    mem = [_mem(100.0 + i, "vibe-relay", 100_000_000 + i * 1000) for i in range(0, 80, 2)]
    out = analyse(
        tips,
        mem,
        haskell="haskell-node-1",
        vibe="vibe-relay",
        t_start=100.0,
        t_end=179.0,
        epoch_length=500,
    )
    c = out["catchup"]
    assert out["caught_up"] and c["block_no"] == 1002 and c["seconds_from_start"] == 20.0
    assert c["blocks_per_s_wall"] == round(1002 / 20, 3)
    assert c["blocks_per_s_sync"] == round((1002 - 100) / 10, 3)
    assert c["epoch"] == 1002 * 20 // 500
    assert out["haskell_at_start"]["block_no"] == 1000
    s = out["steady"]
    assert s["share_same_tip"] == 1.0 and s["in_sync_at_end"]
    assert out["vibe_mempool"]["steady"]["max_count"] == 2
    assert out["memory"]["catchup"]["vibe-relay"]["cgroup_current_bytes"]["samples"] == 11
    assert verdict(out)[0] == "pass"


def test_analyse_never_caught_up() -> None:
    tips = [_tip(100.0 + i, 1000 + i, 10 * i) for i in range(1, 5)]
    out = analyse(
        tips,
        [],
        haskell="haskell-node-1",
        vibe="vibe-relay",
        t_start=100.0,
        t_end=105.0,
        epoch_length=500,
    )
    assert not out["caught_up"] and verdict(out)[0] == "fail"


def test_sync_measure_step_is_executable() -> None:
    assert os.access(SCRIPTS / "battery_steps/sync_measure.sh", os.X_OK)
    assert sys.executable


def test_mempool_agreement_and_load_counts() -> None:
    from vibe.tools.devnet.sync_measure import load_counts, mempool_agreement

    pool = {"capacity": 129024, "size": 237, "count": 1, "slot": 40}
    tips = [_tip(10.0, 5, 5, dict(pool)), _tip(11.0, 5, 5, dict(pool, count=2))]
    tips[0]["haskell-node-1"]["mempool"] = dict(pool)
    tips[1]["haskell-node-1"]["mempool"] = dict(pool)
    out = mempool_agreement(tips, "haskell-node-1", "vibe-relay", 0.0, 20.0)
    assert out["polls"] == 2 and out["same"] == 1 and len(out["differ"]) == 1

    spent = "8182068182077844" + b"All inputs are spent.".hex()
    lines = [
        'LOAD {"haskell":"MsgAcceptTx","n":1,"t":5.0,"txid":"aa"}',
        'LOAD-VIBE {"outcome":"MsgRejectTx","reason_hex":"' + spent + '","txid":"aa"}',
        'LOAD {"haskell":"MsgAcceptTx","n":2,"t":15.0,"txid":"bb"}',
        'LOAD-VIBE {"outcome":"MsgAcceptTx","reason_hex":"","txid":"bb"}',
    ]
    c = load_counts(lines, 10.0)
    assert c["haskell"] == {"MsgAcceptTx": 2}
    assert c["vibe_after_catchup"] == {"MsgAcceptTx": 1}
    assert list(c["vibe_before_catchup"]) == ["MsgRejectTx:All inputs are spent."]


def test_measure_settings_leave_out_the_host_path() -> None:
    src = (REPO / "packages/vibe-tools/src/vibe/tools/devnet/sync_measure.py").read_text()
    assert 'k not in ("fn", "out", "cmd")' in src
