"""The ``plutus.*`` client methods of the ledger oracle send what the oracle expects and fail closed (no Docker).

``fixtures/ledger-oracle-plutus/answers.jsonl`` holds requests and the answers
the pinned m7.5.7r image gave to them (``infra/ledger-oracle/README.md``,
"Plutus ledger-API endpoints (m7.5.7)"). A stand-in process replays them: it
answers a request only if its body (without ``id``) is exactly a recorded one,
so each test checks the client's wire format against the oracle's, and the
oracle's verdicts and texts reach the caller unchanged. The oracle's own
error object (``error_text``, no answer keys) must raise.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from vibe.tools.oracle.ledger import LedgerOracleError, SubprocessLedgerOracle

pytestmark = pytest.mark.conformance

FIXTURE = Path(__file__).parent / "fixtures" / "ledger-oracle-plutus" / "answers.jsonl"

REPLAY = r"""
import json, sys
recorded = {}
for line in open(sys.argv[1]):
    row = json.loads(line)
    recorded[json.dumps(row["request"], sort_keys=True)] = row["answer"]
for line in sys.stdin:
    req = json.loads(line)
    rid = req.pop("id")
    answer = recorded.get(json.dumps(req, sort_keys=True))
    if answer is None:
        answer = {"ok": False, "error_text": "not recorded: " + json.dumps(req, sort_keys=True)}
    sys.stdout.write(json.dumps({"id": rid, **answer}) + "\n")
    sys.stdout.flush()
"""

ROWS = [json.loads(line) for line in FIXTURE.read_text().splitlines()]


def _answer(op: str, **fields: object) -> dict[str, object]:
    for row in ROWS:
        req = row["request"]
        if req["op"] == op and all(req.get(k) == v for k, v in fields.items()):
            return row["answer"]
    raise KeyError((op, fields))


@pytest.fixture()
def oracle() -> SubprocessLedgerOracle:
    o = SubprocessLedgerOracle([sys.executable, "-I", "-c", REPLAY, str(FIXTURE)])
    yield o
    o.close()


def test_deserialise_script_accepts_and_rejects(oracle: SubprocessLedgerOracle) -> None:
    ok = oracle.plutus_deserialise_script("PlutusV3", 10, bytes.fromhex("450101004981"))
    assert ok["ok"] is True and ok["plc_version"] == [1, 1, 0]
    bad = oracle.plutus_deserialise_script("PlutusV3", 10, bytes.fromhex("5f450101004981ff"))
    assert bad["ok"] is False
    assert bad["show"] == (
        "CBORDeserialiseError (DeserialiseFailureInfo {dfOffset = 0, dfReason = ExpectedBytes})"
    )
    assert bad == {
        "id": bad["id"],
        **_answer("plutus.deserialise_script", hex="5f450101004981ff", ll="PlutusV3"),
    }


def test_mk_evaluation_context(oracle: SubprocessLedgerOracle) -> None:
    for row in ROWS:
        req = row["request"]
        if req["op"] == "plutus.mk_evaluation_context":
            got = oracle.plutus_mk_evaluation_context(req["ll"], req["params"])
            assert got == {"id": got["id"], **row["answer"]}


def test_evaluate_script(oracle: SubprocessLedgerOracle) -> None:
    seen = 0
    for row in ROWS:
        req = row["request"]
        if req["op"] == "plutus.evaluate_script" and "error_text" not in row["answer"]:
            got = oracle.plutus_evaluate_script(
                req["ll"],
                req["pv"],
                bytes.fromhex(req["hex"]),
                [bytes.fromhex(a) for a in req["args"]],
                req["params"],
                budget=None if req["budget"] is None else tuple(req["budget"]),
                verbose=req["verbose"],
            )
            assert got == {"id": got["id"], **row["answer"]}
            seen += 1
    assert seen >= 2


def test_tx_info_to_data(oracle: SubprocessLedgerOracle) -> None:
    seen = 0
    for row in ROWS:
        req = row["request"]
        if req["op"] == "plutus.tx_info_to_data":
            got = oracle.plutus_tx_info_to_data(bytes.fromhex(req["tx_info"]))
            assert got == {"id": got["id"], **row["answer"]}
            seen += 1
    assert seen >= 4
    # Recorded: bytes that are not a VersionedTxInfo are Haskell's verdict, not an error object.
    bad = oracle.plutus_tx_info_to_data(b"\x00")
    assert bad["ok"] is False and bad["error"].startswith("DeserialiseFailure ")
    good = _answer("plutus.tx_info_to_data")
    assert good["ok"] is True and good["version"] == "PV1"


def test_ledger_api_from_data(oracle: SubprocessLedgerOracle) -> None:
    seen = 0
    for row in ROWS:
        req = row["request"]
        if req["op"] == "plutus.ledger_api_from_data" and "error_text" not in row["answer"]:
            got = oracle.plutus_ledger_api_from_data(req["type"], bytes.fromhex(req["data"]))
            assert got == {"id": got["id"], **row["answer"]}
            seen += 1
    assert seen >= 3
    # A recorded V1 TxInfo (the first tx_info_to_data answer) parses as V1.TxInfo,
    # re-encodes to the same bytes, and does not parse as V2.TxInfo.
    tx_info = _answer("plutus.tx_info_to_data")["data"]
    as_v1 = _answer("plutus.ledger_api_from_data", type="V1.TxInfo", data=tx_info)
    assert as_v1 == {"ok": True, "parsed": True, "data": tx_info}
    as_v2 = _answer("plutus.ledger_api_from_data", type="V2.TxInfo", data=tx_info)
    assert as_v2 == {"ok": True, "parsed": False}
    with pytest.raises(LedgerOracleError, match="unknown ledger API type"):
        oracle.plutus_ledger_api_from_data("V9.ScriptContext", bytes.fromhex("d87980"))


def test_oracle_error_object_raises(oracle: SubprocessLedgerOracle) -> None:
    """An answer without the op's keys is the oracle's error object, never a verdict."""
    # Recorded: the oracle's own answer to an unknown ledger language.
    assert "error_text" in _answer("plutus.deserialise_script", ll="PlutusV9")
    with pytest.raises(LedgerOracleError, match="unknown ledger language"):
        oracle.plutus_deserialise_script("PlutusV9", 10, bytes.fromhex("450101004981"))
    # Recorded: the oracle's own answer to a budget that is not [cpu, mem].
    bad = next(
        r["request"]
        for r in ROWS
        if r["request"]["op"] == "plutus.evaluate_script" and "error_text" in r["answer"]
    )
    with pytest.raises(LedgerOracleError, match="budget must be"):
        oracle.plutus_evaluate_script(
            bad["ll"],
            bad["pv"],
            bytes.fromhex(bad["hex"]),
            [bytes.fromhex(a) for a in bad["args"]],
            bad["params"],
            budget=tuple(bad["budget"]),  # type: ignore[arg-type]
            verbose=bad["verbose"],
        )
