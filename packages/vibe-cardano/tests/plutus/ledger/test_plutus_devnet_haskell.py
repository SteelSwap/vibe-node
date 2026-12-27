"""The live Plutus battery on the devnet (5.10, VNODE-571): its input, vibe's side, the live check.

``infra/devnet/scripts/plutus_battery.{sh,py}`` sends the cases of
:mod:`.plutus_devnet` to the devnet's ``haskell-node-1`` (11.2.4) as raw N2C
``MsgSubmitTx`` and prints the node's answers. Here:

* the runner's committed input is what :func:`.plutus_devnet.battery_input`
  exports from the 5.10 scripts (so the live and the derived-snapshot batteries
  run the same bytes);
* vibe's verdict on each case, built on the derived snapshot's UTxO, is the one
  recorded for it (Haskell's, through the 11.2.4 oracle, for every case that
  :mod:`.test_phase2_haskell` also runs; UTXOW's ``MalformedScriptWitnesses`` for
  the batch-6 scripts at PV 10);
* ``test_live_console_agrees_with_haskell`` compares vibe with the node on a run's
  console (``VIBE_DEVNET_PLUTUS_CONSOLE``): verdicts, ``MalformedScriptWitnesses``
  hashes, ``PlutusWithContext`` bytes, the ``PlutusFailure`` header text and, for
  every accepted transaction, the script integrity hash.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

from . import phase2_cases as C
from . import phase2_fixture as F
from . import plutus_devnet as P

RUNNER = P.ROOT / "infra/devnet/scripts/plutus_battery.py"

#: The live cases' spending scripts and the derived snapshot's outputs they guard.
_SPEND = {"v1_always": "v1", "v2_always": "v2", "v3_always": "v3", "v3_fail": "fail_a"}


def _runner():
    spec = importlib.util.spec_from_file_location("plutus_battery_runner", RUNNER)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    import sys

    sys.path.insert(0, str(P.ROOT / "infra/ledger-oracle/scripts"))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(P.ROOT / "infra/ledger-oracle/scripts"))
    return mod


@pytest.mark.unit
def test_runner_input_is_the_exported_battery() -> None:
    assert P.INPUT.read_text() == P.dumps_input(P.battery_input())


@pytest.mark.unit
def test_every_card_row_is_in_the_battery() -> None:
    labels = {c.label for c in P.CASES}
    assert len(labels) == len(P.CASES)
    for needed in (
        "v1_spend_passes",
        "v2_spend_passes",
        "v3_spend_passes",
        "v1_mint_passes",
        "v3_fails_is_valid_true",
        "v3_fails_is_valid_false",
        "budget_exact_passes",
        "budget_one_step_short",
        "budget_one_memory_unit_short",
        "v3_non_unit_return",
        "serialise_data_64_bytes",
        "serialise_data_65_bytes",
        "ecdsa_65_byte_key",
        "v2_cons_bytestring_256_pv10",
    ):
        assert needed in labels
    assert sum(lbl.startswith("batch6_") for lbl in labels) == 14
    assert sum(lbl.startswith("ndb_") for lbl in labels) == len(P.DEEP) == 6


def _build(case: P.LiveCase, snap: F.Snapshot, ex_units: list[int]) -> bytes:
    script = P.SCRIPTS[case.script]
    use = C.Use(script, ex_units=tuple(ex_units))
    if case.spend:
        use = C.Use(script, spend=_SPEND[case.script], ex_units=tuple(ex_units))
    return C.tx(snap, [use], is_valid=case.is_valid)


@pytest.mark.conformance
@pytest.mark.parametrize("case", P.CASES, ids=lambda c: c.label)
def test_vibe_gives_the_recorded_verdict(case: P.LiveCase) -> None:
    """Vibe's verdict on the case's script, on the derived snapshot's UTxO at PV 10."""
    snap = F.offline_snapshot(C.outputs())
    row = next(r for r in P.battery_input()["cases"] if r["label"] == case.label)
    tx = _build(case, snap, row["ex_units"])
    answer = P.vibe_answer(tx, snap.pparams, snap.utxo)
    assert answer.accepted is (case.expect == "accept"), answer
    if case.label.startswith("batch6_"):
        assert answer.malformed == [P.SCRIPTS[case.script].hash]
    if case.label.startswith("ndb_"):
        # The cause is printed as a NamedDeBruijn term over several lines.
        from vibe.cardano.ledger.core.plutus.evaluate import script_failure_header_lines

        assert answer.result is not None
        text = "\n".join(script_failure_header_lines(answer.result.failures[0]))  # type: ignore[union-attr]
        assert "i!" in text and "Caused by:" in text
    if answer.accepted:
        assert P.script_data_hash_agrees(tx, snap.pparams)


@pytest.mark.unit
def test_runner_helpers() -> None:
    """The stdlib runner: its CBOR byte-string head, its value-form fallback, the console."""
    r = _runner()
    assert r.cbor_bytes(b"\x01" * 23).hex() == "57" + "01" * 23
    assert r.cbor_bytes(b"\x01" * 24)[:2] == b"\x58\x18"
    assert r.cbor_bytes(b"\x01" * 300)[:3] == b"\x59\x01\x2c"
    battery = json.loads(P.INPUT.read_text())
    assert bytes.fromhex(battery["datum_cbor"]) == b"\x18\x2a"
    assert set(r.VALUE_FORMS) == {
        "--tx-out-inline-datum-cbor-file",
        "--tx-in-datum-cbor-file",
        "--tx-in-redeemer-cbor-file",
        "--mint-redeemer-cbor-file",
    }
    assert r.VALUE_FORMS["--tx-in-redeemer-cbor-file"][1] == "0"  # battery redeemer 0
    assert r.VALUE_FORMS["--tx-in-datum-cbor-file"][1] == "42"  # battery datum 42
    line = 'noise\r\nprefix BATTERY {"kind":"done","phase":"P1"}\r\n'
    assert P.parse_console(line) == [{"kind": "done", "phase": "P1"}]


@pytest.mark.devnet
def test_live_console_agrees_with_haskell() -> None:
    """Vibe agrees with haskell-node-1 on every case of a run's console."""
    path = os.environ.get("VIBE_DEVNET_PLUTUS_CONSOLE")
    if not path:
        pytest.skip("VIBE_DEVNET_PLUTUS_CONSOLE is not set (a plutus_battery.sh console)")
    run = P.Run(P.parse_console(Path(path).read_text()))
    results = P.compare_run(run)
    assert results, "the run answered no case"
    assert {k: v for k, v in results.items() if v} == {}
    expect = {c.label: c.expect for c in P.CASES}
    verdicts = {
        r["label"]: "accept" if r["outcome"] == "MsgAcceptTx" else "reject"
        for r in run.cases
        if r["label"] in results
    }
    assert verdicts == {k: expect[k] for k in verdicts}
