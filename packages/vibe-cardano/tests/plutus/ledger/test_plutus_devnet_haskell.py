"""The live Plutus battery on the devnet (5.10, VNODE-571): its input, vibe's side, the live check.

``infra/devnet/scripts/plutus_battery.{sh,py}`` sends the cases of
:mod:`.plutus_devnet` to the devnet's ``haskell-node-1`` (11.2.4) as raw N2C
``MsgSubmitTx`` and prints the node's answers. Here:

* the runner's committed input is what :func:`.plutus_devnet.battery_input`
  exports from the 5.10 scripts (so the live and the derived-snapshot batteries
  run the same bytes);
* vibe's verdict on each case, built on the derived snapshot's UTxO, is the one
  recorded for it. Offline this pins vibe's own verdicts and the budget: for the
  17 cases that :mod:`.test_phase2_haskell` also runs the recorded verdict is
  Haskell's through the 11.2.4 oracle (checked here against that table). The 20
  others (the batch-6 scripts at PV 10, UTXOW's ``MalformedScriptWitnesses``, and
  the deep ``NamedDeBruijn`` failures) were vibe's expectation only until the live
  run: all 37 cases are in the frozen run below (11 ``MsgAcceptTx``, 26
  ``MsgRejectTx``), so :func:`test_live_run_agrees_with_haskell` compares every one
  of them with ``haskell-node-1``'s answer, in CI.
  The script integrity hash check is vibe against vibe here (the fixture writes
  body key 11 with vibe's own language views); only the oracle battery and a live
  run, where ``cardano-cli`` writes key 11, check it against Haskell;
* the comparison and the run checks are exercised on synthetic node answers built
  with the pinned ledger's tags, and the reject envelope on a real frozen N2C
  answer (``n2c_submit.jsonl``);
* ``test_live_run_agrees_with_haskell`` compares vibe with the node on the frozen
  run (``tests/conformance/vectors/ledger/plutus-devnet``, or a new run's console
  named by ``VIBE_DEVNET_PLUTUS_CONSOLE``): the run must be complete and pinned
  (:func:`.plutus_devnet.run_problems`), then verdicts, ``MalformedScriptWitnesses``
  hashes, ``CollectErrors``, ``PlutusWithContext`` bytes, the ``PlutusFailure``
  header text and, for every accepted transaction, the script integrity hash.
"""

from __future__ import annotations

import base64
import copy
import importlib.util
import json
from pathlib import Path

import cbor2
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


@pytest.mark.unit
def test_recorded_verdicts_are_the_oracle_backed_ones() -> None:
    """The live cases shared with :mod:`.test_phase2_haskell` carry Haskell's oracle verdict."""
    from . import test_phase2_haskell as H

    shared = [c for c in P.CASES if c.label in H.CASES]
    assert len(shared) == 17
    for c in shared:
        assert (c.expect == "accept") is H.CASES[c.label].accepted, c.label
    vibe_only = {c.label for c in P.CASES} - {c.label for c in shared}
    assert vibe_only == {c.label for c in P.CASES if c.label.startswith(("batch6_", "ndb_"))}


# --- the comparison on synthetic node answers --------------------------------------------


def _case(label: str) -> P.LiveCase:
    return next(c for c in P.CASES if c.label == label)


def _tx(case: P.LiveCase, *, is_valid: bool | None = None) -> tuple[bytes, F.Snapshot]:
    snap = F.offline_snapshot(C.outputs())
    row = next(r for r in P.battery_input()["cases"] if r["label"] == case.label)
    if is_valid is not None:
        case = P.LiveCase(**{**case.__dict__, "is_valid": is_valid})
    return _build(case, snap, row["ex_units"]), snap


def _reject(*failures: object) -> dict:
    """A ``MsgRejectTx`` reason as the node frames it: ``[[6, failures]]``."""
    return {
        "outcome": "MsgRejectTx",
        "node": {"reason_hex": cbor2.dumps([[6, list(failures)]]).hex()},
    }


def _utxos(x: list) -> list:
    """``ConwayUtxowFailure (UtxoFailure (UtxosFailure x))``: tags 1, 0, 0."""
    return [1, [0, [0, x]]]


def _plutus_failures(tx: bytes, snap: F.Snapshot) -> list:
    """Haskell's ``FailedUnexpectedly`` descriptions for vibe's own failures (agreeing)."""
    from vibe.cardano.ledger.core.plutus.evaluate import (
        encode_plutus_with_context,
        script_failure_header_lines,
    )

    answer = P.vibe_answer(tx, snap.pparams, snap.utxo)
    out = []
    for f in answer.result.failures:  # type: ignore[union-attr]
        text = "\n".join(script_failure_header_lines(f)) + "\nThe protocol version: 10\n"
        out.append([1, text, base64.b64encode(encode_plutus_with_context(f.plutus))])
    return out


@pytest.mark.unit
def test_reject_envelope_on_a_real_frozen_answer() -> None:
    """``reason_failures`` on the N2C answers frozen in ``n2c_submit.jsonl`` (11.2.4)."""
    rows = {
        json.loads(line)["label"]: json.loads(line)
        for line in (P.ROOT / "tests/conformance/vectors/ledger/n2c_submit.jsonl").open()
    }
    era, failures = P.reason_failures(rows["control_flip"]["node"]["reason_hex"])
    assert era == 6 and len(failures) == 1 and failures[0][0] == 1  # ConwayUtxowFailure
    assert P._utxos_failure(failures) is None and P._malformed(failures) is None
    era, failures = P.reason_failures(rows["control_valid_again"]["node"]["reason_hex"])
    assert era == 6 and failures[0][0] == 7  # ConwayMempoolFailure
    assert P._utxos_failure(failures) is None and P._malformed(failures) is None


@pytest.mark.conformance
def test_compare_case_failed_unexpectedly() -> None:
    tx, snap = _tx(_case("v3_fails_is_valid_true"))
    fds = _plutus_failures(tx, snap)
    row = {"cbor": tx.hex(), **_reject(_utxos([0, True, [1, fds]]))}
    assert P.compare_case(row, snap.pparams, snap.utxo) == []

    wrong_text = copy.deepcopy(fds)
    head = wrong_text[0][1]
    wrong_text[0][1] = head[:3] + chr(ord(head[3]) ^ 1) + head[4:]
    row = {"cbor": tx.hex(), **_reject(_utxos([0, True, [1, wrong_text]]))}
    assert P.compare_case(row, snap.pparams, snap.utxo) == [
        "failure 0: PlutusFailure header text differs"
    ]

    wrong_blob = copy.deepcopy(fds)
    blob = bytearray(base64.b64decode(wrong_blob[0][2]))
    blob[-1] ^= 1
    wrong_blob[0][2] = base64.b64encode(bytes(blob))
    row = {"cbor": tx.hex(), **_reject(_utxos([0, True, [1, wrong_blob]]))}
    assert P.compare_case(row, snap.pparams, snap.utxo) == [
        "failure 0: PlutusWithContext bytes differ"
    ]

    row = {"cbor": tx.hex(), **_reject(_utxos([0, True, [1, fds + fds]]))}
    assert P.compare_case(row, snap.pparams, snap.utxo) == [
        "FailedUnexpectedly: failure count differs"
    ]

    # Two ledger failures: not the single UTXOS failure vibe gives.
    two = _reject(_utxos([0, True, [1, fds]]), [1, [1, [b"\x00" * 32]]])
    assert P.compare_case({"cbor": tx.hex(), **two}, snap.pparams, snap.utxo)[0].startswith(
        "not a UTXOS failure"
    )
    # A CollectErrors rejection where vibe ran the scripts.
    row = {"cbor": tx.hex(), **_reject(_utxos([1, [[1, b"\x00" * 28]]]))}
    assert P.compare_case(row, snap.pparams, snap.utxo) == [
        "Haskell failed collecting, vibe ran the scripts"
    ]
    # Another era.
    row = {"cbor": tx.hex(), "outcome": "MsgRejectTx"}
    row["node"] = {"reason_hex": cbor2.dumps([[5, [_utxos([0, True, [1, fds]])]]]).hex()}
    assert P.compare_case(row, snap.pparams, snap.utxo) == ["era 5"]


@pytest.mark.conformance
def test_compare_case_passed_unexpectedly() -> None:
    """A passing script with ``is_valid`` false: ``ValidationTagMismatch False PassedUnexpectedly``."""
    tx, snap = _tx(_case("v3_mint_passes"), is_valid=False)
    row = {"cbor": tx.hex(), **_reject(_utxos([0, False, [0]]))}
    assert P.compare_case(row, snap.pparams, snap.utxo) == []
    row = {"cbor": tx.hex(), **_reject(_utxos([0, False, [1, []]]))}
    assert P.compare_case(row, snap.pparams, snap.utxo) == [
        "is_valid false: not PassedUnexpectedly"
    ]
    row = {"cbor": tx.hex(), **_reject(_utxos([0, True, [0]]))}
    assert P.compare_case(row, snap.pparams, snap.utxo) == [
        "ValidationTagMismatch: is_valid is not the transaction's"
    ]


@pytest.mark.conformance
def test_compare_case_malformed_script_witnesses() -> None:
    case = next(c for c in P.CASES if c.label.startswith("batch6_"))
    tx, snap = _tx(case)
    h = P.SCRIPTS[case.script].hash
    malformed = [1, [16, cbor2.CBORTag(258, [h])]]
    row = {"cbor": tx.hex(), **_reject(malformed)}
    assert P.compare_case(row, snap.pparams, snap.utxo) == []
    other = [1, [16, cbor2.CBORTag(258, [b"\x00" * 28])]]
    row = {"cbor": tx.hex(), **_reject(other)}
    assert P.compare_case(row, snap.pparams, snap.utxo)[0].startswith("MalformedScriptWitnesses")
    # Haskell ran the scripts (a UTXOS failure) where vibe found a malformed witness.
    row = {"cbor": tx.hex(), **_reject(_utxos([0, True, [1, []]]))}
    assert P.compare_case(row, snap.pparams, snap.utxo)[0].startswith("MalformedScriptWitnesses")


@pytest.mark.conformance
def test_compare_case_accepted() -> None:
    tx, snap = _tx(_case("v3_mint_passes"))
    assert (
        P.compare_case({"cbor": tx.hex(), "outcome": "MsgAcceptTx"}, snap.pparams, snap.utxo) == []
    )
    import cbor2 as _c

    key11 = bytes(_c.loads(tx)[0][11])
    at = tx.index(key11)
    bad = tx[:at] + bytes([key11[0] ^ 1]) + tx[at + 1 :]
    assert P.compare_case(
        {"cbor": bad.hex(), "outcome": "MsgAcceptTx"}, snap.pparams, snap.utxo
    ) == ["script_data_hash differs"]
    # Haskell accepted a transaction vibe rejects.
    tx, snap = _tx(_case("v3_fails_is_valid_true"))
    assert P.compare_case({"cbor": tx.hex(), "outcome": "MsgAcceptTx"}, snap.pparams, snap.utxo)[
        0
    ] == ("Haskell accepted, vibe rejected")
    # Haskell rejected one vibe accepts; an unanswered case is a disagreement.
    tx, snap = _tx(_case("v3_mint_passes"))
    row = {"cbor": tx.hex(), **_reject(_utxos([0, True, [1, []]]))}
    assert P.compare_case(row, snap.pparams, snap.utxo) == ["Haskell rejected, vibe accepted"]
    row = {"cbor": tx.hex(), "outcome": "timeout"}
    assert P.compare_case(row, snap.pparams, snap.utxo) == ["node outcome timeout"]


@pytest.mark.unit
def test_run_timing_is_the_genesis() -> None:
    """``Run.timing``: the run's ``systemStart`` and fixed epoch info (here the snapshot's)."""
    run = P.Run(
        [
            {
                "kind": "preflight",
                "devnet": {
                    "system_start": "2026-12-22T01:04:47Z",
                    "epoch_length": 500,
                    "slot_length": 0.1,
                    "testnet_magic": 42,
                },
            }
        ]
    )
    _, start = run.timing()
    assert start == C.SYSTEM_START


# --- the run checks and the freezer --------------------------------------------------------


def _complete_run() -> list[dict]:
    """A complete, pinned console's records (no transaction bytes: none are compared)."""
    from vibe.tools.oracle.toolbox import PINNED_IMAGES

    recs: list[dict] = [
        {
            "kind": "images",
            "haskell_oracle_image_id": PINNED_IMAGES[0].manifest_digest,
            "devnet_init_image_id": "sha256:" + "ab" * 32,
            "profile": "conway",
            "revision": "0" * 40,
        },
        {"kind": "tips_agree", "agreed": True, "node1": {}, "node2": {}},
        {
            "kind": "preflight",
            "phase": "P0",
            "cli_version": "cardano-cli (the release's version)",
            "devnet": {
                "system_start": "2026-12-27T00:00:00Z",
                "epoch_length": 500,
                "slot_length": 0.1,
            },
        },
        {"kind": "scripts", "phase": "P1", "policy_id_mismatches": {}},
        {"kind": "funding", "phase": "P1", "seen_at": {"slot": 9}},
    ]
    for c in P.CASES:
        outcome = "MsgAcceptTx" if c.expect == "accept" else "MsgRejectTx"
        recs.append({"kind": "case", "phase": "P1", "label": c.label, "outcome": outcome})
    for c in P.CASES:
        if c.expect == "accept":
            recs.append(
                {
                    "kind": "inclusion",
                    "label": c.label,
                    "seen_at": {"slot": 20},
                    "key_input_still_unspent": None if c.is_valid else True,
                }
            )
    recs.append({"kind": "done", "phase": "P1"})
    return recs


def _without(recs: list[dict], pred) -> list[dict]:
    return [r for r in recs if not pred(r)]


@pytest.mark.unit
def test_run_problems() -> None:
    recs = _complete_run()
    assert P.run_problems(P.Run(recs)) == []

    def problems(rs: list[dict]) -> list[str]:
        return P.run_problems(P.Run(rs))

    dropped = _without(recs, lambda r: r.get("label") == "ndb_force_wide_body")
    assert problems(dropped) == ["ndb_force_wide_body: 0 case records, want 1"]
    refused = copy.deepcopy(recs)
    for r in refused:
        if r.get("kind") == "case" and r["label"].startswith("batch6_"):
            r["outcome"] = "cli_refused"
    assert len(problems(refused)) == 14
    assert problems([*recs, {"kind": "aborted"}]) == ["the run aborted"]
    assert problems(_without(recs, lambda r: r.get("kind") == "done")) == [
        "0 done records, want 1"
    ]
    for key, value in (
        ("haskell_oracle_image_id", "sha256:" + "cd" * 32),
        ("haskell_oracle_image_id", ""),
        ("devnet_init_image_id", ""),
        ("revision", ""),
    ):
        bad = copy.deepcopy(recs)
        bad[0][key] = value
        assert problems(bad), (key, value)
    for kind, key, value in (
        ("tips_agree", "agreed", False),
        ("scripts", "policy_id_mismatches", {"work": "00"}),
        ("funding", "seen_at", None),
        ("preflight", "devnet", None),
    ):
        bad = copy.deepcopy(recs)
        next(r for r in bad if r["kind"] == kind)[key] = value
        assert problems(bad), (kind, key)
    unseen = copy.deepcopy(recs)
    next(r for r in unseen if r["kind"] == "inclusion")["seen_at"] = None
    assert problems(unseen) == ["v1_spend_passes: accepted but never seen in the ledger"]
    spent = copy.deepcopy(recs)
    next(
        r
        for r in spent
        if r.get("label") == "v3_fails_is_valid_false" and r["kind"] == "inclusion"
    )["key_input_still_unspent"] = False
    assert problems(spent) == [
        "v3_fails_is_valid_false: is_valid false but its key input was spent"
    ]
    no_inclusion = _without(
        recs, lambda r: r["kind"] == "inclusion" and r["label"] == "budget_exact_passes"
    )
    assert problems(no_inclusion) == ["budget_exact_passes: 0 inclusion records, want 1"]


def _console(recs: list[dict]) -> str:
    return "".join(f"noise\nBATTERY {json.dumps(r)}\n" for r in recs)


@pytest.mark.unit
def test_freeze_refuses_incomplete_unpinned_or_private(tmp_path: Path) -> None:
    out = tmp_path / "vectors"
    console = tmp_path / "run.console"
    partial = [r for r in _complete_run() if r.get("kind") != "done"]
    partial[0]["haskell_oracle_image_id"] = ""
    console.write_text(_console(partial))
    with pytest.raises(SystemExit, match="refusing to freeze"):
        P.freeze(console, out)
    assert not out.exists()
    leaky = _complete_run()
    # 192.0.2.0/24 is the RFC 5737 documentation range.
    leaky.append({"kind": "note", "text": "peer 192.0.2.7 answered"})
    console.write_text(_console(leaky))
    with pytest.raises(SystemExit, match="IPv4"):
        P.freeze(console, out)
    inside = P.ROOT / "packages/vibe-cardano/run.console"
    with pytest.raises(SystemExit, match="outside the repository"):
        P.freeze(inside, out)
    assert not out.exists()


@pytest.mark.unit
def test_freeze_writes_the_pinned_provenance(tmp_path: Path) -> None:
    out = tmp_path / "vectors"
    console = tmp_path / "run.console"
    recs = _complete_run()
    console.write_text(_console(recs))
    P.freeze(console, out)
    meta = json.loads((out / "battery.meta.json").read_text())
    assert meta["devnet"]["haskell_oracle_image_id"] == recs[0]["haskell_oracle_image_id"]
    assert f"--ref {'0' * 40}" in meta["regenerate"][0]
    assert "<scratch>/run.console" in meta["regenerate"][1]
    lines = (out / "battery.jsonl").read_text().splitlines()
    assert len(lines) == len(recs) - 1  # the images record goes to the meta


@pytest.mark.unit
def test_live_run_agrees_with_haskell() -> None:
    """Vibe agrees with haskell-node-1 on every case of a complete, pinned run.

    The frozen run (``tests/conformance/vectors/ledger/plutus-devnet``), or a new
    run's console named by ``VIBE_DEVNET_PLUTUS_CONSOLE`` before it is frozen.
    """
    run = P.live_run()
    assert P.run_problems(run) == []
    # The one-short cases sit on the boundary of the run's own cost model.
    battery = json.loads(P.INPUT.read_text())
    assert list(P.exact_budget(run.pparams())) == battery["exact_budget_work"]
    results = P.compare_run(run)
    assert set(results) == {c.label for c in P.CASES if c.phase == "P1"}
    assert {k: v for k, v in results.items() if v} == {}
    expect = {c.label: c.expect for c in P.CASES}
    verdicts = {
        r["label"]: "accept" if r["outcome"] == "MsgAcceptTx" else "reject" for r in run.cases
    }
    assert verdicts == expect
