"""The client side of the e8 source's LoE session ops, against a stand-in oracle (Docker-free).

``chaindb_loe_vectors`` asks the ops from the e8 image (pinned for amd64 only);
these tests pin what the client sends and that an error object raises, without
it. The stand-in echoes each request and answers in the shape the e8 source
writes (``LedgerOracle.ChainDB``: ``stateJson`` fields and ``loe_debug``;
error objects as ``LedgerOracle.Rpc.errorObject``). They are not evidence about
Haskell.
"""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path

import pytest

from vibe.tools.oracle.ledger import LedgerOracleError, SubprocessLedgerOracle

FAKE = textwrap.dedent(
    """
    import json, sys
    out = sys.stdout.buffer
    state = {"tip_slot": None, "tip_hash": None, "tip_block_no": None, "anchor": None,
             "chain": [], "invalid": []}
    for line in sys.stdin.buffer:
        req = json.loads(line)
        rid, op = req["id"], req.get("op")
        body = {"id": rid, "request": req}
        if req.get("session") == 99:
            body.update(ok=False, error_text="not an LoE session (chaindb_open with loe: true)")
        elif op == "chaindb_open":
            body.update(ok=True, session=1, k=5, copied=[], events=[], **state)
            if req.get("loe"):
                body.update(loe=True, loe_debug=[])
        elif op == "chaindb_set_loe":
            body.update(ok=True, loe_debug=[], **state)
        elif op in ("chaindb_trigger_reprocess", "chaindb_restart"):
            body.update(ok=True, events=[], loe_debug=[{"cur": [None, None], "loe": None}],
                        **state)
        elif op == "chaindb_close":
            body.update(ok=True)
        out.write(json.dumps(body).encode() + b"\\n")
        out.flush()
    """
)


@pytest.fixture
def oracle(tmp_path: Path):
    script = tmp_path / "fake_oracle.py"
    script.write_text(FAKE)
    with SubprocessLedgerOracle([sys.executable, "-u", str(script)]) as o:
        yield o


def test_open_sends_loe_only_when_set(oracle, tmp_path: Path) -> None:
    cfg = tmp_path / "configuration.yaml"
    plain = oracle.chaindb_open(str(cfg))
    assert plain["request"] == {"op": "chaindb_open", "config": str(cfg), "id": 1}
    assert "loe_debug" not in plain
    loe = oracle.chaindb_open(str(cfg), loe=True)
    assert loe["request"] == {"op": "chaindb_open", "config": str(cfg), "loe": True, "id": 2}
    assert loe["loe"] is True and loe["loe_debug"] == []


def test_set_loe_sends_the_fragment_or_null(oracle) -> None:
    a = oracle.chaindb_set_loe(1, enabled=True, anchor=None, blocks=[b"\x82\x06", b"\x82\x07"])
    assert a["request"]["loe"] == {"anchor": None, "blocks": ["8206", "8207"]}
    assert a["request"]["op"] == "chaindb_set_loe" and a["request"]["session"] == 1
    a = oracle.chaindb_set_loe(1, enabled=True, anchor=b"\x82\x05", blocks=[])
    assert a["request"]["loe"] == {"anchor": "8205", "blocks": []}
    a = oracle.chaindb_set_loe(1, enabled=False)
    assert "loe" in a["request"] and a["request"]["loe"] is None
    assert a["loe_debug"] == []


def test_trigger_and_restart_send_the_session(oracle) -> None:
    t = oracle.chaindb_trigger_reprocess(1)
    assert t["request"] == {"op": "chaindb_trigger_reprocess", "session": 1, "id": 1}
    assert t["loe_debug"] == [{"cur": [None, None], "loe": None}]
    r = oracle.chaindb_restart(1)
    assert r["request"] == {"op": "chaindb_restart", "session": 1, "id": 2}


@pytest.mark.parametrize(
    "call",
    [
        lambda o: o.chaindb_set_loe(99, enabled=False),
        lambda o: o.chaindb_trigger_reprocess(99),
        lambda o: o.chaindb_restart(99),
    ],
)
def test_an_error_object_raises(oracle, call) -> None:
    with pytest.raises(LedgerOracleError, match="not an LoE session"):
        call(oracle)


@pytest.mark.parametrize(
    ("machine", "arch"),
    [("x86_64", "amd64"), ("AMD64", "amd64"), ("arm64", "arm64"), ("aarch64", "arm64")],
)
def test_host_arch_is_dockers_spelling(
    monkeypatch: pytest.MonkeyPatch, machine: str, arch: str
) -> None:
    """The live LoE test skips only off :data:`LOE_SESSION_PIN_ARCHES`, so the spelling must match."""
    from vibe.tools.oracle import ledger

    monkeypatch.setattr(ledger.platform, "machine", lambda: machine)
    assert ledger.host_arch() == arch
    assert (arch in ledger.LOE_SESSION_PIN_ARCHES) == (arch == "amd64")
