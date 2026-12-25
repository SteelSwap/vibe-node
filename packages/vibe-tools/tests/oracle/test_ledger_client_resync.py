"""``SubprocessLedgerOracle`` after an interrupted request (Docker-free).

A request interrupted mid-flight (pytest-timeout's SIGALRM inside the read,
a KeyboardInterrupt inside the write) leaves its answer, or half a line, in a
pipe. The next request on the same client must get its own answer, never the
stale one. The process is kept (the oracle holds load_snapshot/tick state),
so the client resynchronises: it ends a half-written request line and drops
every answer that is not its own. A stand-in oracle (Python, the same
one-JSON-line protocol; like LedgerOracle.Rpc.handleLine it echoes the
request ``id`` and answers a line it cannot parse with ``"id": null``)
replaces the Docker image.
"""

from __future__ import annotations

import signal
import sys
import textwrap
from pathlib import Path

import pytest

from vibe.tools.oracle.ledger import LedgerOracleError, SubprocessLedgerOracle

FAKE = textwrap.dedent(
    """
    import json, os, sys, time
    state = {}
    for line in sys.stdin.buffer:
        try:
            req = json.loads(line)
        except ValueError:
            out = {"id": None, "ok": False, "error_text": "bad request"}
        else:
            rid, op = req.get("id"), req.get("op")
            if op == "slow":
                time.sleep(float(req.get("seconds", 5)))
            if op == "put":
                state[req["key"]] = req["value"]
            if op == "future":
                rid = rid + 1
            out = {"id": rid, "op": op, "pid": os.getpid(), "state": dict(state)}
        sys.stdout.buffer.write(json.dumps(out).encode() + b"\\n")
        sys.stdout.buffer.flush()
    """
)


class _Interrupted(Exception):
    pass


@pytest.fixture
def oracle(tmp_path: Path):
    script = tmp_path / "fake_oracle.py"
    script.write_text(FAKE)
    with SubprocessLedgerOracle([sys.executable, "-u", str(script)]) as o:
        yield o


def _interrupt_after(seconds: float):
    def handler(signum, frame):
        raise _Interrupted

    old = signal.signal(signal.SIGALRM, handler)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    return old


def test_a_request_interrupted_in_the_read_does_not_poison_the_next(oracle):
    first = oracle.request({"op": "put", "key": "k", "value": 1})
    old = _interrupt_after(0.2)
    try:
        with pytest.raises(_Interrupted):
            oracle.request({"op": "slow", "seconds": 0.5})
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)
    # Without the resync the slow answer (id 2) is read as request 3's.
    answer = oracle.request({"op": "after"})
    assert answer["op"] == "after"
    assert answer["pid"] == first["pid"]  # same process ...
    assert answer["state"] == {"k": 1}  # ... with its state kept
    assert oracle.discarded >= 1
    assert oracle.request({"op": "again"})["op"] == "again"


def test_a_request_interrupted_in_the_write_does_not_poison_the_next(oracle, monkeypatch):
    stdin = oracle._proc.stdin
    real_write = stdin.write

    class _HalfWrite:
        def __getattr__(self, name):
            return getattr(stdin, name)

        def write(self, data):
            real_write(data[: len(data) // 2])  # half a request line reaches the oracle
            raise _Interrupted

    monkeypatch.setattr(oracle._proc, "stdin", _HalfWrite())
    with pytest.raises(_Interrupted):
        oracle.request({"op": "cut"})
    monkeypatch.setattr(oracle._proc, "stdin", stdin)
    answer = oracle.request({"op": "after"})
    assert answer["op"] == "after"
    assert oracle.request({"op": "again"})["op"] == "again"


def test_an_answer_for_a_later_request_is_an_error(oracle):
    with pytest.raises(LedgerOracleError, match="out-of-order answer"):
        oracle.request({"op": "future"})


def test_a_null_id_without_an_interruption_is_an_error_not_skipped(oracle):
    oracle._proc.stdin.write(b"not json\n")
    with pytest.raises(LedgerOracleError, match="out-of-order answer"):
        oracle.request({"op": "ping"})


def test_a_dead_oracle_is_an_error(oracle):
    oracle._proc.kill()
    oracle._proc.wait()
    with pytest.raises(LedgerOracleError, match="not running"):
        oracle.request({"op": "ping"})
