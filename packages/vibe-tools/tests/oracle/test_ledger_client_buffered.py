"""``SubprocessLedgerOracle`` reads its answers through buffered pipes (Docker-free).

The client used ``bufsize=0``: its pipes were raw ``FileIO`` objects, whose
``readline()`` makes one ``read`` system call per byte, so an answer of N bytes
cost N calls and a preview ``nes_cbor`` (over a gigabyte of hex) was not
readable in practice (held row "A preview NewEpochState digest", M7.0.11 oracle
client). The pipes are now ``io.BufferedReader``/``io.BufferedWriter``; these
tests pin that, carry a large answer intact, and check that the resync after an
interrupted request (``test_ledger_client_resync.py``) still holds when the
interruption leaves part of a line inside the reader's buffer.

The stand-in oracle speaks the oracle's protocol (one JSON line per request,
the request ``id`` echoed; LedgerOracle.Rpc.serve), as in the resync tests.
"""

from __future__ import annotations

import io
import signal
import sys
import textwrap
import time
from pathlib import Path

import pytest

from vibe.tools.oracle.ledger import SubprocessLedgerOracle

FAKE = textwrap.dedent(
    """
    import json, sys, time
    out = sys.stdout.buffer
    for line in sys.stdin.buffer:
        try:
            req = json.loads(line)
        except ValueError:
            out.write(b'{"id": null, "ok": false, "error_text": "bad request"}\\n')
            out.flush()
            continue
        rid, op = req.get("id"), req.get("op")
        body = {"id": rid, "op": op}
        if op in ("big", "split"):
            body["blob"] = "ab" * int(req["half_bytes"])
        data = json.dumps(body).encode() + b"\\n"
        if op == "split":
            # Half the line now, the rest later: a reader interrupted between
            # the two holds a partial line.
            out.write(data[: len(data) // 2])
            out.flush()
            time.sleep(float(req.get("seconds", 0.5)))
            out.write(data[len(data) // 2 :])
        else:
            out.write(data)
        out.flush()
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


def test_both_pipes_are_buffered(oracle) -> None:
    """The answer pipe is a BufferedReader (chunked reads), the request pipe a BufferedWriter."""
    stdout, stdin = oracle._proc.stdout, oracle._proc.stdin
    assert isinstance(stdout, io.BufferedReader)
    assert isinstance(stdin, io.BufferedWriter)
    assert oracle.request({"op": "ping"})["op"] == "ping"


def test_a_large_answer_arrives_whole(oracle) -> None:
    """A 16 MiB answer line, then the next request's own answer: nothing lost or shifted."""
    half = 8 << 20
    answer = oracle.request({"op": "big", "half_bytes": half})
    assert answer["blob"] == "ab" * half
    assert oracle.request({"op": "after"})["op"] == "after"


def test_pipelined_requests_with_large_answers(oracle) -> None:
    """``request_many`` over the buffered pipes: answers in order, each whole."""
    sizes = [1, 1 << 16, 1 << 20, 3]
    answers = oracle.request_many([{"op": "big", "half_bytes": n} for n in sizes])
    assert [len(a["blob"]) for a in answers] == [2 * n for n in sizes]
    assert oracle.request({"op": "after"})["op"] == "after"


def test_an_interrupt_inside_a_half_read_line_does_not_poison_the_next(oracle) -> None:
    """An interrupt while half an answer line is in the pipe does not poison the next request.

    The reader's buffer may hold that half line: the next request drops the rest of
    the line, or the whole line, and gets its own answer from the same process.
    """

    def handler(signum, frame):
        raise _Interrupted

    old = signal.signal(signal.SIGALRM, handler)
    signal.setitimer(signal.ITIMER_REAL, 0.2)
    try:
        with pytest.raises(_Interrupted):
            oracle.request({"op": "split", "half_bytes": 1 << 18, "seconds": 0.6})
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)
    time.sleep(0.6)  # the rest of the split line is written meanwhile
    answer = oracle.request({"op": "after"})
    assert answer["op"] == "after"
    assert oracle.discarded >= 1
    assert oracle.request({"op": "again"})["op"] == "again"
