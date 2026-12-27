"""Freeze the live PlutusV3 reject battery (M7.5.9b, VNODE-564) from a devnet console.

``infra/devnet/scripts/v3_reject_battery.sh`` prints one ``V3REJ {json}`` line per
record: the images, the environment, the protocol parameters at PV 10 and PV 11, the
setup, proposal and vote transactions, and per case the transaction, the node's raw
N2C answer (``MsgAcceptTx`` or ``MsgRejectTx`` with its reason bytes) and the
``cardano-cli conway transaction submit`` exit code and stderr. This module reads a
saved console, checks the run is complete, scrubs container paths, and writes:

    tests/conformance/vectors/ledger/v3_reject/cases.jsonl     one row per case
    tests/conformance/vectors/ledger/v3_reject/run.json        setup, governance, pparams
    tests/conformance/vectors/ledger/v3_reject/meta.json       provenance

Usage::

    python -m vibe.tools.oracle.v3_reject_vectors --console FILE --commit SHA
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from vibe.tools.oracle.toolbox import PINNED_IMAGES

REPO = Path(__file__).resolve().parents[6]
OUT = REPO / "tests/conformance/vectors/ledger/v3_reject"
CASES = (
    "v2_mint_with_drep_vote",
    "v1_mint_with_plain_reference_input",
    "v1_mint_with_inline_datum_reference_input",
    "v3_spend_input_also_referenced",
    "v2_spend_input_also_referenced",
    "v3_always_fails_is_valid_true",
)
COMMAND = (
    "infra/devnet/devnet-run --purpose 'm7.5.9b live V3 reject battery' --duration 40m "
    "-- infra/devnet/scripts/v3_reject_battery.sh"
)
#: The runner's scratch directory inside its container (never a host path).
_WORK = re.compile(r"/tmp/v3rej/[0-9]+\.[a-z]+")


def records(console: str) -> list[dict]:
    out = []
    for line in console.splitlines():
        line = line.rstrip("\r")
        at = line.find("V3REJ {")
        if at >= 0:
            out.append(json.loads(line[at + 6 :]))
    return out


def _scrub(obj: object) -> object:
    if isinstance(obj, str):
        return _WORK.sub("<work>", obj)
    if isinstance(obj, list):
        return [_scrub(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _scrub(v) for k, v in obj.items()}
    return obj


def freeze(console: str, commit: str, out: Path = OUT) -> dict:
    recs = [_scrub(r) for r in records(console)]
    by: dict[str, list[dict]] = {}
    for r in recs:
        by.setdefault(r["rec"], []).append(r)
    end = by.get("end", [{}])[-1]
    if not end.get("ok"):
        raise SystemExit(f"the run did not finish: {end}")
    images = {r["name"]: r["id"] for r in by.get("image", [])}
    pinned = {p.config_digest for p in PINNED_IMAGES} | {p.manifest_digest for p in PINNED_IMAGES}
    haskell = [i for n, i in images.items() if "haskell-oracle" in n]
    if not haskell or haskell[0] not in pinned:
        raise SystemExit(f"the Haskell image is not a pinned one: {images}")
    cases = by["case"]
    names = [c["case"] for c in cases]
    if sorted(names) != sorted(CASES):
        raise SystemExit(f"cases {names} != {CASES}")
    pparams = {r["label"]: r for r in by["pparams"]}
    pre = by["preflight"][0]
    run = {
        "environment": pre["environment"],
        "preflight_tip": pre["tip"],
        "drep_stake": pre["drep_stake"],
        "preflight_checks": by["preflight_checks"][0],
        "pparams_pv10": pparams["P0"]["pparams"],
        "pparams_pv11": pparams["P3"]["pparams"],
        "setup": by["setup"][0],
        "proposals": by["proposals"][0],
        "hardfork_votes": by["hardfork_votes"][0],
        "epochs": by.get("epoch", []),
        "end": end,
    }
    phase = {
        "v2_mint_with_drep_vote": "P2",
        **{n: "P3" for n in CASES if n != "v2_mint_with_drep_vote"},
    }
    rows = []
    for c in cases:
        node = c["node"]
        rows.append(
            {
                "case": c["case"],
                "phase": phase[c["case"]],
                "protocol_version": 10 if phase[c["case"]] == "P2" else 11,
                "expect": c["expect"],
                "tx": c["tx"],
                "txid": c["txid"],
                "outcome": node.get("outcome"),
                "reason_hex": node.get("reason_hex"),
                "answer_hex": node.get("answer_hex"),
                "sent_hex": node.get("sent_hex"),
                "cli": c.get("cli"),
                "tip": c["tip"],
            }
        )
    out.mkdir(parents=True, exist_ok=True)
    (out / "cases.jsonl").write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    (out / "run.json").write_text(json.dumps(run, indent=1, sort_keys=True) + "\n")
    meta = {
        "module": "m7.5.9b",
        "card": "VNODE-564",
        "target": "cardano-node 11.2.4",
        "commit": commit,
        "images": images,
        "profile": pre["environment"].get("profile"),
        "regenerate": [
            COMMAND + "  # save the console (the V3REJ lines)",
            "python -m vibe.tools.oracle.v3_reject_vectors --console <saved console> "
            "--commit <the shipped commit>",
        ],
        "elapsed_s": end.get("elapsed_s"),
        "outcomes": {r["case"]: r["outcome"] for r in rows},
        "cardano_cli": by["start"][0].get("cardano_cli"),
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    return meta


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--console", type=Path, required=True)
    p.add_argument("--commit", required=True)
    p.add_argument("--out", type=Path, default=OUT)
    a = p.parse_args(argv)
    print(json.dumps(freeze(a.console.read_text(), a.commit, a.out), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
