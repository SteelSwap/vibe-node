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


# --- a whole (synthetic) console: the happy path and each refusal ---------------------

REV = "ab" * 20
HASKELL = V.PINNED_IMAGES[1].config_digest


def _console(**over: object) -> str:
    """A minimal complete console; ``over`` replaces or drops (None) whole records."""
    pv10, pv11 = {"major": 10, "minor": 0}, {"major": 11, "minor": 0}
    recs: dict[str, object] = {
        "image_init": {
            "rec": "image",
            "name": "vibe-devnet-init:11.2.4",
            "id": "sha256:" + "1" * 64,
        },
        "image_haskell": {
            "rec": "image",
            "name": "vibe-node/haskell-oracle:11.2.4",
            "id": HASKELL,
        },
        "start": {
            "rec": "start",
            "cardano_cli": ["cardano-cli 9.8.7.6 - linux"],
            "revision": REV,
        },
        "pp0": {"rec": "pparams", "label": "P0", "tip": {}, "pparams": {"protocolVersion": pv10}},
        "preflight": {
            "rec": "preflight",
            "environment": {"profile": "conway"},
            "tip": {},
            "drep_stake": {},
        },
        "preflight_checks": {"rec": "preflight_checks", "checks": {"pv_10_0": True}},
        "setup": {"rec": "setup", "tx": "00", "txid": "00", "outputs": []},
        "proposals": {"rec": "proposals", "tx": "00", "txid": "00"},
        "hardfork_votes": {"rec": "hardfork_votes", "tx": "00", "txid": "00"},
        "pp3": {"rec": "pparams", "label": "P3", "tip": {}, "pparams": {"protocolVersion": pv11}},
        "end": {"rec": "end", "ok": True, "elapsed_s": 1.0},
    }
    for i, name in enumerate(V.CASES):
        recs[f"case{i}"] = {
            "rec": "case",
            "case": name,
            "expect": "reject",
            "tx": "00",
            "txid": "00",
            "node": {"outcome": "MsgRejectTx", "reason_hex": "00"},
            "cli": {"rc": 1, "stderr": "Command failed: /tmp/v3rej/7.tx"},
            "protocol_version": pv10 if V.PHASE[name][1] == 10 else pv11,
            "tip": {},
        }
    recs.update(over)
    return "".join("V3REJ " + json.dumps(r) + "\n" for r in recs.values() if r is not None)


def test_a_complete_console_freezes_with_its_own_commit_and_scrubbed_paths(tmp_path) -> None:  # noqa: ANN001
    meta = V.freeze(_console(), None, tmp_path)
    assert meta["commit"] == REV
    assert meta["init_image_built_from"] == HASKELL
    rows = [json.loads(x) for x in (tmp_path / "cases.jsonl").read_text().splitlines()]
    assert {r["case"]: r["protocol_version"] for r in rows} == {n: V.PHASE[n][1] for n in V.CASES}
    assert all(r["cli"]["stderr"] == "Command failed: <work>" for r in rows)
    assert V.freeze(_console(), REV[:12], tmp_path)["commit"] == REV


@pytest.mark.parametrize(
    ("over", "commit", "match"),
    [
        (
            {
                "image_haskell": {
                    "rec": "image",
                    "name": "vibe-node/haskell-oracle:x",
                    "id": "sha256:" + "2" * 64,
                }
            },
            None,
            "not a pinned one",
        ),
        ({"case0": None}, None, "cases"),
        (
            {"start": {"rec": "start", "cardano_cli": [], "revision": ""}},
            None,
            "no shipped commit",
        ),
        ({}, "cd" * 20, "is not the shipped commit"),
        ({"end2": {"rec": "end", "ok": True}}, None, "exactly one 'end'"),
        ({"start2": {"rec": "start", "revision": REV}}, None, "exactly one 'start'"),
        ({"setup2": {"rec": "setup", "tx": "00"}}, None, "exactly one 'setup'"),
        ({"pp3": None}, None, "P0 and one P3"),
        ({"end": None}, None, "did not finish"),
    ],
)
def test_freeze_refuses(tmp_path, over: dict, commit: str | None, match: str) -> None:  # noqa: ANN001
    with pytest.raises(SystemExit, match=match):
        V.freeze(_console(**over), commit, tmp_path)
    assert not (tmp_path / "meta.json").exists()


def test_freeze_refuses_a_case_judged_at_the_wrong_protocol_version(tmp_path) -> None:  # noqa: ANN001
    i = V.CASES.index("v3_spend_input_also_referenced")
    row = json.loads(_console().splitlines()[11 + i][6:])
    assert row["case"] == V.CASES[i]
    row["protocol_version"] = {"major": 10, "minor": 0}
    with pytest.raises(SystemExit, match="judged at protocol version 10"):
        V.freeze(_console(**{f"case{i}": row}), None, tmp_path)


@pytest.mark.parametrize(
    "leak",
    [f"/{d}/someone/x" for d in ("home", "Users", "private")] + ["~/x", "192.0.2.7"],
)
def test_freeze_refuses_host_looking_text_the_scrub_left(tmp_path, leak: str) -> None:  # noqa: ANN001
    row = json.loads(_console().splitlines()[11][6:])
    row["cli"]["stderr"] = f"connect failed: {leak}"
    with pytest.raises(SystemExit, match="host-looking"):
        V.freeze(_console(case0=row), None, tmp_path)
    assert not (tmp_path / "meta.json").exists()


def test_a_ghc_unit_id_in_a_cli_call_stack_is_not_host_text(tmp_path) -> None:  # noqa: ANN001
    """A cardano-cli call stack's GHC unit ID is not host text; an address next to it is.

    The stack names units such as ``cardano-cli-11.7.0.0-<22-char hash>`` (measured on the
    first devnet run), whose four-part version reads as an IPv4 address.
    """
    stack = (
        "fromExceptTCli, called at src/Cardano/CLI/EraBased/Transaction/Run.hs:110:36 in "
        "cardano-cli-11.7.0.0-F7vHA5ed7B0GVVEjjIZLDa:Cardano.CLI.EraBased.Transaction.Run"
    )
    row = json.loads(_console().splitlines()[11][6:])
    row["cli"]["stderr"] = stack
    V.freeze(_console(case0=row), None, tmp_path)
    assert (tmp_path / "meta.json").exists()
    row["cli"]["stderr"] = stack + " peer 192.0.2.7"
    with pytest.raises(SystemExit, match="host-looking"):
        V.freeze(_console(case0=row), None, tmp_path / "again")
