"""The V3 reject battery's console parser (vibe.tools.oracle.v3_reject_vectors)."""

from __future__ import annotations

import json

import pytest

from vibe.tools.oracle import v3_reject_vectors as V

pytestmark = pytest.mark.unit


def test_records_read_only_the_tagged_lines_and_drop_carriage_returns() -> None:
    console = (
        "devnet-run: project x\r\n"
        'V3REJ {"rec": "start", "n": 1}\r\n'
        "noise V3REJ\n"
        'prefix V3REJ {"rec": "end", "ok": true}\n'
    )
    assert V.records(console) == [{"rec": "start", "n": 1}, {"rec": "end", "ok": True}]


def test_scrub_replaces_the_container_work_paths_everywhere() -> None:
    raw = {"cli": {"stderr": "Command failed: /tmp/v3rej/12.tx and /tmp/v3rej/3.body"}}
    assert V._scrub(raw) == {"cli": {"stderr": "Command failed: <work> and <work>"}}


def test_an_unfinished_run_is_refused(tmp_path) -> None:  # noqa: ANN001
    console = "V3REJ " + json.dumps({"rec": "end", "ok": False, "error": "x"})
    with pytest.raises(SystemExit, match="did not finish"):
        V.freeze(console, "c", tmp_path)
