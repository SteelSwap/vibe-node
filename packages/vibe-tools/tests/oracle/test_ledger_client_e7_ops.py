"""The client side of the e7 source's ops, against a stand-in oracle (Docker-free).

The e7 image is not built yet, so ``test_e7_ops_oracle_live.py`` skips; these
tests pin what the client sends and how it reads the answers, which the live
tests cannot until then. They are not evidence about Haskell: the stand-in
echoes each request and answers in the shape the e7 source writes
(``LedgerOracle.BlockTxIds.blockTxIdsOp``, ``LedgerOracle.Ledger.digestsExtOp``
and ``applyBlockOp``'s ``ext_digest``; error objects as
``LedgerOracle.Rpc.errorObject``).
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
    for line in sys.stdin.buffer:
        req = json.loads(line)
        rid, op = req["id"], req.get("op")
        body = {"id": rid, "request": req}
        if op == "block_txids" and req["block"] == "00":
            body.update(ok=False, error_text="leftover bytes after the value: 1")
        elif op == "block_txids":
            body.update(ok=True, era=6, header_hash="ab" * 32,
                        txs=[{"txid": "01" * 32, "size": 312, "outputs": 2, "is_valid": False},
                             {"txid": "02" * 32, "size": 200, "outputs": 1}])
        elif op == "digests_ext":
            body.update(ok=True, era="conway", ext_ledger_state_sha256="cd" * 32,
                        praos_state_cbor="80", tip_slot=95, tip_hash="ef" * 32)
        elif op == "apply_block":
            body.update(accepted=True, state=2)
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


def test_block_txids_reads_every_transaction(oracle) -> None:
    got = oracle.block_txids(b"\x82\x06")
    assert got.era == 6
    assert got.header_hash == bytes.fromhex("ab" * 32)
    assert [(t.txid, t.size, t.outputs, t.is_valid) for t in got.txs] == [
        (bytes.fromhex("01" * 32), 312, 2, False),
        (bytes.fromhex("02" * 32), 200, 1, None),
    ]


def test_block_txids_sends_the_block_and_only_given_options(oracle) -> None:
    plain = oracle.block_txids_detailed(b"\x82\x06")["request"]
    assert {k: v for k, v in plain.items() if k != "id"} == {"op": "block_txids", "block": "8206"}
    byron = oracle.block_txids_detailed(b"\x82\x06", byron_epoch_slots=4)["request"]
    assert byron["byron_epoch_slots"] == 4


def test_block_txids_error_object_raises(oracle) -> None:
    with pytest.raises(LedgerOracleError, match="leftover"):
        oracle.block_txids(b"\x00")


def test_digests_ext_sends_the_state_id(oracle) -> None:
    a = oracle.digests_ext("7")
    assert {k: v for k, v in a["request"].items() if k != "id"} == {
        "op": "digests_ext",
        "state": 7,
    }
    assert a["ext_ledger_state_sha256"] == "cd" * 32


def test_ext_digest_is_sent_only_when_set(oracle) -> None:
    """Without ``ext_digest`` the request is the e5/e6 one, key for key."""
    plain = oracle.apply_block_detailed("1", b"\x82\x06")["request"]
    assert "ext_digest" not in plain
    asked = oracle.apply_block_detailed("1", b"\x82\x06", ext_digest=True)["request"]
    assert asked["ext_digest"] is True
    assert {k: v for k, v in asked.items() if k not in ("id", "ext_digest")} == {
        k: v for k, v in plain.items() if k != "id"
    }
