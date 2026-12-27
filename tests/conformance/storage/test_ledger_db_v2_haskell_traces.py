"""Replay Haskell LedgerDB state-machine traces against the V2 LedgerDB (plan 0.10b).

Plan module 0.10b runs Haskell's own LedgerDB state machine
(``Test.Ouroboros.Storage.LedgerDB.StateMachine``, in-memory V2 backend,
fixed seeds) in the oracle image and exports each run as a command/response
trace. vibe must replay every trace with identical responses; the tests skip
only when the trace directories are absent, and never pass on data vibe made
itself.

* ``tests/conformance/vectors/storage/ledgerdb-v2/*.jsonl``: every block valid.
* ``tests/conformance/vectors/storage/ledgerdb-v2-invalid/*.jsonl``: blocks with
  ``"valid": false``; a ``ValidateAndCommit`` that reaches one answers
  ``"invalid"``.

Trace format (one JSON object per line; ``point`` is ``"origin"`` or
``{"slot": s, "hash": [w, ...]}`` with the ``TestHash`` path newest first):

* ``{"cmd": "Init", "secParam": k}``
* ``{"cmd": "ValidateAndCommit", "rollback": n, "blocks": [block, ...],
  "resp": "ok" | "exceeded" | "invalid", "error": ...}``, where a block is
  ``{"slot": s, "hash": [...], "valid": bool, "tx": {"consumed": point,
  "produced": point}}``. On ``"invalid"`` the result must be
  ``ValidateLedgerError`` with ``InvalidBlock`` at the base point that
  ``error`` names (``annLedgerBaseRef``, StateMachine.hs:647), and the chain
  and volatile tip unchanged (the forker is never committed).
* ``{"cmd": "GetState", "resp": {"imm": point, "vol": point}}``
* ``{"cmd": "DropAndRestore", "n": n}``
* ``{"cmd": "OpenAndCloseForker"}``
* ``{"cmd": "ForceTakeSnapshot"}``, ``{"cmd": "TruncateSnapshots"}``,
  ``{"cmd": "WipeLedgerDB"}``: ``takeSnapshotNOW TakeAtImmutableTip Nothing``,
  ``truncateSnapshots`` and ``wipeLedgerDB`` (StateMachine.hs:615-623, :656-662).

Every line carries ``handles``: ``{"ledgerdb": getNumLedgerTablesHandles,
"traced": the open handles the tracer counted}`` (``handleCounts``,
infra/ledger-oracle/storage-traces/app/LedgerDBV2.hs:441-455), and every line
of a command that touches the disk (``Init``, ``DropAndRestore`` and the
three snapshot commands) carries ``fs``: every file of Haskell's simulated
file system and its size (``fsJ``, LedgerDBV2.hs:206-230). Both are checked
after every line. ``Init`` and ``DropAndRestore`` open the LedgerDB as
``openLedgerDB`` does (StateMachine.hs:528-597): through ``openDBInternal``,
so ``initialize`` picks the snapshot Haskell picked and deletes the ones
Haskell deleted, with the immutable part of the chain as the stream
(``dbStreamAPI``) and the greatest point of every block ever stored as the
replay goal (``last . Map.keys`` of ``dbBlocks``; ``ValidateAndCommit``
stores its blocks before validating them, refused ones included). The
snapshot files are written by the ``TestBlock`` snapshot codec
(:mod:`vibe.cardano.testing.ledger_db_test_block_codec`), so their sizes are
Haskell's sizes, and ``meta``'s length (the digits of its CRC) samples the
bytes.

Fields the exporter added for its own checks (``salt``, ``polarity``,
``post``, ``precondition``, ``haskell_model_unchanged``) are ignored.

:func:`test_replayer_self_check` runs the replayer on a hand-written trace
to keep the loader working; it is not evidence of agreement with Haskell.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import block_real_point, real_point_to_point
from vibe.cardano.consensus.ledger.extended import ExtValidationErrorLedger
from vibe.cardano.network.block import ORIGIN, Origin, Point
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.ledger_db.api import (
    ValidateExceededRollBack,
    ValidateLedgerError,
    ValidateSuccessful,
    WhereToTakeSnapshot,
    with_tip_forker,
)
from vibe.cardano.testing.ledger_db_test_block import (
    InvalidBlock,
    TestBlock,
    Token,
    Tx,
    test_hash_bytes,
)
from vibe.cardano.testing.ledger_db_test_block_codec import test_block_snapshot_codec
from vibe.cardano.testing.ledger_db_v2 import OpenedLedgerDB, open_ledger_db

TRACE_DIR = Path(__file__).resolve().parents[1] / "vectors" / "storage" / "ledgerdb-v2"
#: Traces whose blocks include invalid ones (``"valid": false``), kept apart by
#: the exporter so a replayer that builds every block valid does not see them.
INVALID_TRACE_DIR = TRACE_DIR.with_name("ledgerdb-v2-invalid")


def _point(p: Any) -> Any:
    if p == "origin":
        return ORIGIN
    return Point(p["slot"], test_hash_bytes(tuple(p["hash"])))


def _block(b: dict[str, Any], parent: Any) -> TestBlock:
    """The trace's block; ``valid`` and ``tx`` default to a valid block whose
    transaction consumes the parent's token and produces its own.
    """
    path = tuple(b["hash"])
    me = Point(b["slot"], test_hash_bytes(path))
    tx = b.get("tx")
    payload = (
        Tx(Token(_point(tx["consumed"])), Token(_point(tx["produced"])))
        if tx is not None
        else Tx(Token(parent), Token(me))
    )
    return TestBlock(path, b["slot"], b.get("valid", True), payload)


#: ``perform``'s whole message, anchored, so an exporter change to the error
#: type cannot still parse as ``InvalidBlock``.
_ERROR_POINT = re.compile(
    r"^Unexpected ledger errorExtValidationErrorLedger InvalidBlock on point Point (?:(?P<origin>Origin)|\(At \(Block \{blockPointSlot = "
    r"SlotNo (?P<slot>\d+), blockPointHash = \(testHashFromList \[(?P<hash>[\d,]*)\]\)\}\)\))$"
)


def _error_base_point(error: str) -> Any:
    """The base point of ``perform``'s ``"Unexpected ledger error ... on point p"``.

    ``p`` is ``annLedgerBaseRef``, the last valid point before the failing
    block (StateMachine.hs:647); only the ``InvalidBlock`` ledger error occurs
    in the traces.
    """
    m = _ERROR_POINT.fullmatch(error)
    assert m is not None, f"unrecognised Haskell ledger error: {error!r}"
    if m["origin"]:
        return ORIGIN
    # ``Show TestHash`` prints the path oldest first (``testHashFromList``,
    # Test/Util/TestBlock.hs:232-236); the trace's own paths are newest first.
    path = tuple(int(w) for w in reversed(m["hash"].split(",")) if w)
    return Point(int(m["slot"]), test_hash_bytes(path))


def load_trace(path: Path) -> list[dict[str, Any]]:
    """The commands of one exported trace, in order."""
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def fs_listing(root: Path) -> dict[str, int]:
    """Every file under ``root`` and its size, keyed ``"<dir>/<file>"`` (``fsJ``, LedgerDBV2.hs:206-230)."""
    out: dict[str, int] = {}
    for d, _dirs, files in os.walk(root):
        for f in files:
            p = Path(d, f)
            out["/".join(p.relative_to(root).parts)] = p.stat().st_size
    return dict(sorted(out.items()))


class Replayer:
    """Drives a V2 LedgerDB the way the Haskell ``perform`` does, checking each response.

    ``blocks``, ``chain`` and ``imm_tip`` are the state machine's ``ChainDB``
    (``dbBlocks``, ``dbChain`` oldest first, ``dbImmTip``; StateMachine.hs:430-447);
    ``root`` is the LedgerDB's file system.
    """

    def __init__(self, root: Path) -> None:
        self.db: OpenedLedgerDB | None = None
        self.k = 1
        self.blocks: dict[Any, TestBlock] = {}
        self.chain: list[TestBlock] = []
        self.imm_tip: Any = ORIGIN
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.fs = io_has_fs(MountPoint(str(root)))
        self.codec = test_block_snapshot_codec()

    def _gc(self) -> Any:
        assert self.db is not None
        pt = self.db.ldb.get_immutable_tip().last_applied_point
        self.db.ldb.garbage_collect(0 if isinstance(pt, Origin) else pt.slot)
        return pt

    def _open(self) -> None:
        """``perform (Init …)``: ``openLedgerDB``, then ``garbageCollect`` (StateMachine.hs:604-611)."""
        # dbStreamAPI: the chain up to the immutable tip is streamed, the rest
        # is re-added with validateFork (StateMachine.hs:449-466).
        idx = next((i + 1 for i, b in enumerate(self.chain) if b.point() == self.imm_tip), 0)
        goal = real_point_to_point(max(self.blocks)) if self.blocks else ORIGIN
        self.db = open_ledger_db(
            self.k,
            self.chain[:idx],
            blocks=self.blocks,
            has_fs=self.fs,
            codec=self.codec,
            replay_goal=goal,
        )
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
                return self._check(c)
            # dbBlocks gets the blocks before validateFork (StateMachine.hs:625-628).
            for blk in blks:
                self.blocks[block_real_point(blk)] = blk
            vr = self.db.validate(n, blks)
            if c["resp"] == "exceeded":
                assert isinstance(vr, ValidateExceededRollBack), vr
                return self._check(c)
            if c["resp"] == "invalid":
                # Haskell's forker is never committed: the chain, the tips
                # and the handles stay as they were.
                assert isinstance(vr, ValidateLedgerError), vr
                assert vr.error.ann_ledger_base_ref == _error_base_point(c["error"])
                # Haskell's state machine runs ``ExtLedgerState TestBlock``, so its
                # error is ``ExtValidationErrorLedger InvalidBlock``; this harness
                # runs the bare ``TestBlock`` ledger (the ExtLedgerState header
                # state is m7.3.13), whose error is the ``InvalidBlock`` inside.
                err = vr.error.ann_ledger_err
                inner = err.error if isinstance(err, ExtValidationErrorLedger) else err
                assert isinstance(inner, InvalidBlock), err
                assert self.db.ldb.get_volatile_tip().last_applied_point == (
                    self.chain[-1].point() if self.chain else ORIGIN
                )
                return self._check(c)
            assert isinstance(vr, ValidateSuccessful), vr
            self.chain = self.chain[: len(self.chain) - n] + blks
            self.imm_tip = self._gc()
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
        elif cmd == "ForceTakeSnapshot":
            assert self.db is not None
            self.db.internals.take_snapshot_now(WhereToTakeSnapshot.TakeAtImmutableTip, None)
        elif cmd == "TruncateSnapshots":
            assert self.db is not None
            self.db.internals.truncate_snapshots()
        elif cmd == "WipeLedgerDB":
            assert self.db is not None
            self.db.internals.wipe_ledger_db()
        else:
            raise AssertionError(f"unknown trace command {cmd!r}")
        self._check(c)

    def _check(self, c: dict[str, Any]) -> None:
        """The line's ``handles`` and ``fs`` against this LedgerDB and its directory."""
        assert self.db is not None
        assert self.db.handle_balance() == self.db.internals.get_num_ledger_tables_handles()
        if "handles" in c:
            got = {
                "ledgerdb": self.db.internals.get_num_ledger_tables_handles(),
                "traced": self.db.handle_balance(),
            }
            assert got == c["handles"], (c["cmd"], got, c["handles"])
        if "fs" in c:
            assert fs_listing(self.root) == dict(sorted(c["fs"].items())), c["cmd"]


def _traces() -> list[Path]:
    return sorted(TRACE_DIR.glob("*.jsonl")) if TRACE_DIR.is_dir() else []


def _invalid_traces() -> list[Path]:
    return sorted(INVALID_TRACE_DIR.glob("*.jsonl")) if INVALID_TRACE_DIR.is_dir() else []


def _replay(trace: Path, root: Path, record_property: Any) -> None:
    """Replay ``trace`` on a fresh LedgerDB directory ``root``; every response is checked."""
    r = Replayer(root)
    for c in load_trace(trace):
        r.step(c)
    record_property("agreement", "agreed")


@pytest.mark.oracle
@pytest.mark.skipif(
    not _traces(),
    reason="Haskell LedgerDB state-machine traces (plan 0.10b) not present",
)
@pytest.mark.parametrize("trace", _traces(), ids=lambda p: p.stem)
def test_replay_haskell_traces(trace: Path, tmp_path: Path, record_property: Any) -> None:
    """Every exported Haskell trace replays with identical responses, handles and files."""
    _replay(trace, tmp_path / trace.stem, record_property)


@pytest.mark.oracle
@pytest.mark.skipif(
    not _invalid_traces(),
    reason="Haskell LedgerDB traces with invalid blocks (plan 0.10b) not exported",
)
@pytest.mark.parametrize("trace", _invalid_traces(), ids=lambda p: p.stem)
def test_replay_haskell_invalid_block_traces(
    trace: Path, tmp_path: Path, record_property: Any
) -> None:
    """The traces with invalid blocks: a refused ``ValidateAndCommit`` gives
    ``ValidateLedgerError`` (``InvalidBlock``) at Haskell's base point and
    leaves the chain unchanged.
    """
    _replay(trace, tmp_path / trace.stem, record_property)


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
        {"cmd": "TruncateSnapshots"},
        {"cmd": "DropAndRestore", "n": 0},
        {"cmd": "ForceTakeSnapshot"},
        {"cmd": "WipeLedgerDB"},
    ]
    path = tmp_path / "self.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines))
    r = Replayer(tmp_path / "db")
    for c in load_trace(path):
        r.step(c)
    assert fs_listing(tmp_path / "db") == {}
