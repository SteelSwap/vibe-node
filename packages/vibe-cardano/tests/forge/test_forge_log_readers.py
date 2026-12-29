"""The scripts that read the forge's log lines read the lines the forge writes.

Since M7.8.15a the forge logs Haskell's ``TraceForgeEvent`` texts, labelled
``With label "Cardano", `` (``forHuman`` of ``TraceLabelCreds``,
vendor/ouroboros-consensus/tracing/Ouroboros/Consensus/Tracing/Consensus.hs:116-121,
1560-1644 at 88ae3dbc; :mod:`vibe.cardano.forge.trace`). Two scripts read them:

* ``infra/devnet/scripts/run_f_one.sh`` counts elected slots
  (``TraceNodeIsLeader``, or ``TraceNodeCannotForge`` when ``praosCheckCanForge``
  refused after ``checkIsLeader`` gave a proof), forged blocks
  (``TraceForgedBlock``) and orphaned forges (``TraceDidntAdoptBlock``, where the
  loop used to log "orphaned (tip changed)");
* ``infra/preview-sync/scripts/forge_watcher.sh`` reads each forge's slot and
  hash from ``TraceAdoptedBlock`` and reports ``TraceDidntAdoptBlock``.

The log here is written by the real ``trace_forge_event`` through the node's
text formatter (``logging_config.configure_logging``), plus the forge loop's own
``Failed to forge`` line formatted from its format string
in ``node/forge_loop.py``. It is then fed to the scripts' own code: the Python
summary of ``run_f_one.sh`` and the bash regexes of ``forge_watcher.sh``.
"""

from __future__ import annotations

import io
import logging
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from vibe.cardano.consensus.forecast import OutsideForecastRange
from vibe.cardano.consensus.protocol.praos import PraosCannotForgeKeyNotUsableYet
from vibe.cardano.forge.trace import (
    TraceAdoptedBlock,
    TraceBlockContext,
    TraceDidntAdoptBlock,
    TraceForgedBlock,
    TraceForgedInvalidBlock,
    TraceLedgerState,
    TraceLedgerView,
    TraceNodeCannotForge,
    TraceNodeIsLeader,
    TraceNodeNotLeader,
    TraceNoLedgerView,
    TraceStartLeadershipCheck,
    trace_forge_event,
)
from vibe.cardano.network.block import Point
from vibe.cardano.node.logging_config import configure_logging

REPO = Path(__file__).resolve().parents[4]
RUN_F_ONE = REPO / "infra/devnet/scripts/run_f_one.sh"
FORGE_WATCHER = REPO / "infra/preview-sync/scripts/forge_watcher.sh"
FORGE_LOOP = REPO / "packages/vibe-cardano/src/vibe/cardano/node/forge_loop.py"

#: The forge loop's label (``hardForkBlockForging (const "Cardano")``).
LABEL = "Cardano"
HASH = {10: b"\xab" * 32, 14: b"\x01\x23" * 16}


@pytest.fixture(autouse=True)
def _no_error_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """``configure_logging`` would add an error-file handler for ``VIBE_ERROR_LOG``."""
    monkeypatch.delenv("VIBE_ERROR_LOG", raising=False)


def _forged(slot: int) -> SimpleNamespace:
    """What ``TraceForgedBlock`` / ``TraceAdoptedBlock`` read of a ``ForgedBlock``."""
    return SimpleNamespace(block=SimpleNamespace(block_hash=HASH.get(slot, b"\x00" * 32)))


def _loop_format(prefix: str) -> str:
    """The format string of the forge loop's log call whose text starts with ``prefix``."""
    src = FORGE_LOOP.read_text()
    m = re.search(r'"(' + re.escape(prefix) + r'[^"]*)"(?:\s*"([^"]*)")?', src)
    assert m, f"no {prefix!r} log line in forge_loop.py"
    return m.group(1) + (m.group(2) or "")


def _text_formatter() -> logging.Formatter:
    """The node's text formatter, as ``configure_logging`` installs it on the root logger."""
    root = logging.getLogger()
    saved = (root.handlers[:], root.level)
    try:
        configure_logging(fmt="text")
        formatter = root.handlers[0].formatter
    finally:
        root.handlers[:] = saved[0]
        root.setLevel(saved[1])
    assert formatter is not None
    return formatter


def _write_log(events: list[object], extra_lines: list[str]) -> str:
    """The log text the node writes for ``events``, then ``extra_lines``."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(_text_formatter())
    logger = logging.getLogger("vibe.cardano.node.forge_loop.test_log_readers")
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        for ev in events:
            trace_forge_event(logger, LABEL, ev)
        for line in extra_lines:
            logger.warning("%s", line)
    finally:
        logger.removeHandler(handler)
    return stream.getvalue()


def _slot_events(slot: int, outcome: str) -> list[object]:
    """The trace of one slot (``forge``, NodeKernel/Forge.hs:72-149) ending in ``outcome``."""
    prev = Point(slot - 1, b"\x11" * 32)
    head: list[object] = [
        TraceStartLeadershipCheck(slot),
        TraceBlockContext(slot, 7, prev),
        TraceLedgerState(slot, prev),
        TraceLedgerView(slot),
    ]
    if outcome == "not_leader":
        return [*head, TraceNodeNotLeader(slot)]
    if outcome == "cannot_forge":
        return [*head, TraceNodeCannotForge(slot, PraosCannotForgeKeyNotUsableYet(0, 2))]
    if outcome == "no_ledger_view":
        return [
            TraceStartLeadershipCheck(slot),
            TraceBlockContext(slot, 7, prev),
            TraceLedgerState(slot, prev),
            TraceNoLedgerView(slot, OutsideForecastRange(prev.slot, slot, slot)),
        ]
    forged = _forged(slot)
    if outcome == "adopted":
        tail: list[object] = [TraceAdoptedBlock(slot, forged, ())]
    elif outcome == "forged_invalid":
        tail = [TraceForgedInvalidBlock(slot, forged, "InvalidBlockReason")]
    else:
        tail = [TraceDidntAdoptBlock(slot, forged)]
    return [*head, TraceNodeIsLeader(slot), TraceForgedBlock(slot, prev, forged), *tail]


def _log(outcomes: dict[int, str], extra_lines: tuple[str, ...] = ()) -> str:
    events = [ev for slot, outcome in outcomes.items() for ev in _slot_events(slot, outcome)]
    return _write_log(events, list(extra_lines))


# ---------------------------------------------------------------------------
# run_f_one.sh: the vibe-node summary
# ---------------------------------------------------------------------------


def _run_f_one_summary(tmp_path: Path, log: str) -> subprocess.CompletedProcess[str]:
    """Run the Python summary that run_f_one.sh feeds vibe-node's log through."""
    text = RUN_F_ONE.read_text()
    m = re.search(r"""python3 - "\$VLOG" "\$running" <<'EOF'[^\n]*\n(.*?)\nEOF\n""", text, re.S)
    assert m, "run_f_one.sh has no vibe-node summary heredoc"
    script = tmp_path / "summary.py"
    script.write_text(m.group(1) + "\n")
    path = tmp_path / "vibe-node.log"
    path.write_text(log)
    return subprocess.run(
        [sys.executable, "-I", str(script), str(path), "true"],
        capture_output=True,
        text=True,
        check=False,
    )


def _counts(out: str) -> dict[str, int]:
    line = next(x for x in out.splitlines() if x.startswith("forged="))
    return {k: int(v) for k, v in (kv.split("=") for kv in line.split())}


def test_run_f_one_counts_the_new_texts(tmp_path: Path) -> None:
    """Elected: slots 10..14 (12 cannot forge); forged 10, 11, 13 and 14; orphaned 11
    (``TraceDidntAdoptBlock``); 14 forged invalid (``TraceForgedInvalidBlock``);
    slot 9 not leading, slot 15 no ledger view.
    """
    failed = _loop_format("Failed to forge block at slot ") % (17, "boom")
    log = _log(
        {
            9: "not_leader",
            10: "adopted",
            11: "didnt_adopt",
            12: "cannot_forge",
            13: "adopted",
            14: "forged_invalid",
            15: "no_ledger_view",
        },
        (failed,),
    )
    assert 'With label "Cardano", Leading slot 10' in log
    assert 'With label "Cardano", Not leading slot 9' in log
    res = _run_f_one_summary(tmp_path, log)
    assert "elected slots: 5 over 10..14; gaps: 0 []" in res.stdout, res.stdout + res.stderr
    counts = _counts(res.stdout)
    assert counts["forged"] == 4
    assert counts["orphaned"] == 1
    assert counts["cannot_forge"] == 1
    assert counts["forged_invalid"] == 1
    assert counts["failed_to_forge"] == 1
    assert counts["skipped_behind_peer"] == 0
    # An elected slot that was not forged (12) and a failed forge fail the check.
    assert "vibe-node check: FAIL" in res.stdout
    assert res.returncode == 1


def test_run_f_one_passes_when_every_elected_slot_is_forged(tmp_path: Path) -> None:
    """An orphaned forge is reported, not enforced (the script's header)."""
    res = _run_f_one_summary(tmp_path, _log({20: "adopted", 21: "didnt_adopt", 22: "adopted"}))
    assert "elected slots: 3 over 20..22; gaps: 0 []" in res.stdout, res.stdout + res.stderr
    counts = _counts(res.stdout)
    assert (counts["forged"], counts["orphaned"], counts["cannot_forge"]) == (3, 1, 0)
    assert "vibe-node check: PASS" in res.stdout
    assert res.returncode == 0


def test_run_f_one_sees_a_gap_in_the_elected_slots(tmp_path: Path) -> None:
    res = _run_f_one_summary(tmp_path, _log({30: "adopted", 31: "not_leader", 32: "adopted"}))
    assert "elected slots: 2 over 30..32; gaps: 1 [(30, 32)]" in res.stdout
    assert "vibe-node check: FAIL" in res.stdout


# ---------------------------------------------------------------------------
# forge_watcher.sh: slot and hash of each forge
# ---------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_forge_watcher_reads_slot_and_hash() -> None:
    """The watcher's grep keeps the adopted and the not-adopted lines only, and its
    bash regexes give each adopted forge's slot and full hash.
    """
    defs = [
        line
        for line in FORGE_WATCHER.read_text().splitlines()
        if re.match(r"(FORGE_LINE_RE|ADOPTED_RE|DIDNT_ADOPT_RE)=", line)
    ]
    assert len(defs) == 3
    probe = "\n".join(
        [
            *defs,
            'grep -E "${FORGE_LINE_RE}" | while IFS= read -r line; do',
            '  if [[ "${line}" =~ ${ADOPTED_RE} ]]; then',
            '    echo "adopted ${BASH_REMATCH[1]} ${BASH_REMATCH[2]}"',
            '  elif [[ "${line}" =~ ${DIDNT_ADOPT_RE} ]]; then',
            '    echo "not-adopted ${BASH_REMATCH[1]}"',
            "  else",
            '    echo "unparsed"',
            "  fi",
            "done",
        ]
    )
    log = _log(
        {9: "not_leader", 10: "adopted", 11: "didnt_adopt", 12: "cannot_forge", 14: "adopted"}
    )
    res = subprocess.run(
        ["bash", "-c", probe], input=log, capture_output=True, text=True, check=True
    )
    assert res.stdout.splitlines() == [
        f"adopted 10 {HASH[10].hex()}",
        "not-adopted 11",
        f"adopted 14 {HASH[14].hex()}",
    ]
