"""Replay Haskell LedgerDB state-machine traces against the V2 LedgerDB (plan 0.10b).

Plan module 0.10b runs Haskell's own LedgerDB state machine
(``Test.Ouroboros.Storage.LedgerDB.StateMachine``, in-memory V2 backend,
fixed seeds) in the oracle image and exports each run as a command/response
trace. vibe must replay every trace with identical responses. The traces are
not produced yet, so :func:`test_replay_haskell_traces` skips until
``tests/conformance/vectors/storage/ledgerdb-v2/*.jsonl`` exists; it never
passes on data vibe made itself.

Trace format (one JSON object per line; ``point`` is ``"origin"`` or
``{"slot": s, "hash": [w, ...]}`` with the ``TestHash`` path newest first):

* ``{"cmd": "Init", "secParam": k}``
* ``{"cmd": "ValidateAndCommit", "rollback": n, "blocks": [{"slot": s, "hash": [...]}, ...],
  "resp": "ok" | "exceeded"}``
* ``{"cmd": "GetState", "resp": {"imm": point, "vol": point}}``
* ``{"cmd": "DropAndRestore", "n": n}``
* ``{"cmd": "OpenAndCloseForker"}``
* any other command (the snapshot ones) is recorded and must be skipped with
  a reason until module 6.4 lands.

:func:`test_replayer_self_check` runs the replayer on a hand-written trace
to keep the loader working; it is not evidence of agreement with Haskell.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.network.block import ORIGIN, Origin, Point
from vibe.cardano.storage.ledger_db.api import (
    ValidateExceededRollBack,
    ValidateSuccessful,
    with_tip_forker,
)
from vibe.cardano.testing.ledger_db_test_block import TestBlock, Token, Tx, test_hash_bytes
from vibe.cardano.testing.ledger_db_v2 import OpenedLedgerDB, open_ledger_db

TRACE_DIR = Path(__file__).resolve().parents[1] / "vectors" / "storage" / "ledgerdb-v2"
SNAPSHOT_COMMANDS = {"WipeLedgerDB", "TruncateSnapshots", "ForceTakeSnapshot"}


def _point(p: Any) -> Any:
    if p == "origin":
        return ORIGIN
    return Point(p["slot"], test_hash_bytes(tuple(p["hash"])))


def _block(b: dict[str, Any], parent: Any) -> TestBlock:
    path = tuple(b["hash"])
    me = Point(b["slot"], test_hash_bytes(path))
    return TestBlock(path, b["slot"], True, Tx(Token(parent), Token(me)))


def load_trace(path: Path) -> list[dict[str, Any]]:
    """The commands of one exported trace, in order."""
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


class Replayer:
    """Drives a V2 LedgerDB the way the Haskell ``perform`` does, checking each response."""

    def __init__(self) -> None:
        self.db: OpenedLedgerDB | None = None
        self.k = 1
        self.chain: list[TestBlock] = []
        self.imm_tip: Any = ORIGIN
        self.skipped: list[str] = []

    def _gc(self) -> None:
        assert self.db is not None
        pt = self.db.ldb.get_immutable_tip().last_applied_point
        self.db.ldb.garbage_collect(0 if isinstance(pt, Origin) else pt.slot)
        self.imm_tip = pt

    def _open(self) -> None:
        idx = next((i + 1 for i, b in enumerate(self.chain) if b.point() == self.imm_tip), 0)
        self.db = open_ledger_db(self.k, self.chain[:idx])
        if self.chain[idx:]:
            assert isinstance(self.db.validate(0, self.chain[idx:]), ValidateSuccessful)
        self._gc()

    def step(self, c: dict[str, Any]) -> None:
        cmd = c["cmd"]
        if cmd == "Init":
            self.k = c["secParam"]
            self._open()
        elif cmd == "ValidateAndCommit":
            assert self.db is not None
            n = c["rollback"]
            parent = self.chain[-n - 1].point() if len(self.chain) > n else ORIGIN
            blks = []
            for b in c["blocks"]:
                blk = _block(b, parent)
                blks.append(blk)
                parent = blk.point()
            if not blks:
                return
            vr = self.db.validate(n, blks)
            if c["resp"] == "exceeded":
                assert isinstance(vr, ValidateExceededRollBack), vr
                return
            assert isinstance(vr, ValidateSuccessful), vr
            self.chain = self.chain[: len(self.chain) - n] + blks
            self._gc()
        elif cmd == "GetState":
            assert self.db is not None
            imm = self.db.ldb.get_immutable_tip().last_applied_point
            vol = self.db.ldb.get_volatile_tip().last_applied_point
            assert (imm, vol) == (_point(c["resp"]["imm"]), _point(c["resp"]["vol"]))
        elif cmd == "DropAndRestore":
            assert self.db is not None
            self.chain = self.chain[: len(self.chain) - c["n"]]
            self.db.internals.close_ledger_db()
            self._open()
        elif cmd == "OpenAndCloseForker":
            assert self.db is not None
            with with_tip_forker(self.db.ldb):
                pass
        elif cmd in SNAPSHOT_COMMANDS:
            self.skipped.append(cmd)
        else:
            raise AssertionError(f"unknown trace command {cmd!r}")
        if self.db is not None:
            assert self.db.handle_balance() == self.db.internals.get_num_ledger_tables_handles()


def _traces() -> list[Path]:
    return sorted(TRACE_DIR.glob("*.jsonl")) if TRACE_DIR.is_dir() else []


@pytest.mark.oracle
@pytest.mark.skipif(
    not _traces(),
    reason="Haskell LedgerDB state-machine traces are produced by plan module 0.10b "
    "(oracle-extras), not exported yet",
)
@pytest.mark.parametrize("trace", _traces(), ids=lambda p: p.stem)
def test_replay_haskell_traces(trace: Path) -> None:
    """Every exported Haskell trace replays with identical responses."""
    r = Replayer()
    for c in load_trace(trace):
        r.step(c)
    if r.skipped:
        pytest.skip(f"snapshot commands need module 6.4: {sorted(set(r.skipped))}")


def test_replayer_self_check(tmp_path: Path) -> None:
    """The replayer on a hand-written trace (not Haskell evidence)."""
    lines = [
        {"cmd": "Init", "secParam": 2},
        {
            "cmd": "ValidateAndCommit",
            "rollback": 0,
            "resp": "ok",
            "blocks": [
                {"slot": 1, "hash": [0]},
                {"slot": 2, "hash": [0, 0]},
                {"slot": 3, "hash": [0, 0, 0]},
            ],
        },
        {
            "cmd": "GetState",
            "resp": {"imm": {"slot": 1, "hash": [0]}, "vol": {"slot": 3, "hash": [0, 0, 0]}},
        },
        {
            "cmd": "ValidateAndCommit",
            "rollback": 1,
            "resp": "ok",
            "blocks": [{"slot": 3, "hash": [5, 0, 0]}],
        },
        {
            "cmd": "ValidateAndCommit",
            "rollback": 3,
            "resp": "exceeded",
            "blocks": [{"slot": 1, "hash": [7]}],
        },
        {"cmd": "OpenAndCloseForker"},
        {"cmd": "DropAndRestore", "n": 1},
        {
            "cmd": "GetState",
            "resp": {"imm": {"slot": 1, "hash": [0]}, "vol": {"slot": 2, "hash": [0, 0]}},
        },
        {"cmd": "ForceTakeSnapshot"},
    ]
    path = tmp_path / "self.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines))
    r = Replayer()
    for c in load_trace(path):
        r.step(c)
    assert r.skipped == ["ForceTakeSnapshot"]
