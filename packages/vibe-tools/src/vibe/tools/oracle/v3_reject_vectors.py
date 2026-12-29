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

    python -m vibe.tools.oracle.v3_reject_vectors --console FILE [--commit SHA]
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
_WORK = re.compile(r"/tmp/v3rej/[A-Za-z0-9_.-]+")
#: What must not survive the scrub: host-looking paths and IPv4 addresses.
_HOSTLIKE_PATH = re.compile(r"/(?:home|Users|private)/|(?<![\w/])~/")
_HOSTLIKE = re.compile(_HOSTLIKE_PATH.pattern + r"|(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
#: A GHC unit ID in a cardano-cli call stack (``cardano-cli-11.7.0.0-F7vHA5ed7B0GVVEjjIZLDa``):
#: its four-part version reads as an IPv4 address, so the version is masked before the scan.
_UNIT_ID_VERSION = re.compile(r"(?<=[a-z]-)\d+(?:\.\d+){3}(?=-[A-Za-z0-9]{22}\b)")
#: The phase each case runs in, and the protocol version it must be judged at.
PHASE = {n: ("P2", 10) if n == "v2_mint_with_drep_vote" else ("P3", 11) for n in CASES}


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


def _refuse_hostlike(obj: object, where: str = "") -> None:
    if isinstance(obj, str):
        m = _HOSTLIKE.search(_UNIT_ID_VERSION.sub("<version>", obj))
        if m:
            raise SystemExit(f"host-looking text survives the scrub at {where or '/'}")
    elif isinstance(obj, list):
        for i, x in enumerate(obj):
            _refuse_hostlike(x, f"{where}/{i}")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _refuse_hostlike(v, f"{where}/{k}")


def _one(by: dict[str, list[dict]], rec: str) -> dict:
    got = by.get(rec, [])
    if len(got) != 1:
        raise SystemExit(
            f"expected exactly one {rec!r} record, got {len(got)} (one run per console)"
        )
    return got[0]


def freeze(console: str, commit: str | None, out: Path = OUT) -> dict:
    recs = [_scrub(r) for r in records(console)]
    by: dict[str, list[dict]] = {}
    for r in recs:
        by.setdefault(r["rec"], []).append(r)
    if not by.get("end"):
        raise SystemExit("the run did not finish: no end record")
    end = _one(by, "end")
    if not end.get("ok"):
        raise SystemExit(f"the run did not finish: {end}")
    start = _one(by, "start")
    revision = start.get("revision") or ""
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
        raise SystemExit(
            f"the console names no shipped commit (VIBE_DEVNET_REVISION): {revision!r}"
        )
    if commit is not None and not (len(commit) >= 7 and revision.startswith(commit)):
        raise SystemExit(f"--commit {commit} is not the shipped commit {revision}")
    for rec in ("preflight", "preflight_checks", "setup", "proposals", "hardfork_votes"):
        _one(by, rec)
    images = {r["name"]: r["id"] for r in by.get("image", [])}
    pinned = {p.config_digest for p in PINNED_IMAGES} | {p.manifest_digest for p in PINNED_IMAGES}
    haskell = [i for n, i in images.items() if "haskell-oracle" in n]
    if len(haskell) != 1 or haskell[0] not in pinned:
        raise SystemExit(f"the Haskell image is not a pinned one: {images}")
    init = [i for n, i in images.items() if n.startswith("vibe-devnet-init:")]
    if len(init) != 1:
        raise SystemExit(f"expected one vibe-devnet-init image record: {images}")
    cases = by.get("case", [])
    names = [c["case"] for c in cases]
    if sorted(names) != sorted(CASES):
        raise SystemExit(f"cases {names} != {CASES}")
    for c in cases:
        pv = (c.get("protocol_version") or {}).get("major")
        if pv != PHASE[c["case"]][1]:
            raise SystemExit(
                f"{c['case']} was judged at protocol version {pv}, not {PHASE[c['case']][1]}"
            )
    labels = [r["label"] for r in by.get("pparams", [])]
    if sorted(labels) != ["P0", "P3"]:
        raise SystemExit(f"expected one P0 and one P3 pparams record, got {labels}")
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
    rows = []
    for c in cases:
        node = c["node"]
        rows.append(
            {
                "case": c["case"],
                "phase": PHASE[c["case"]][0],
                # Measured by the runner right before the submission (checked above).
                "protocol_version": c["protocol_version"]["major"],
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
    _refuse_hostlike(rows, "cases")
    _refuse_hostlike(run, "run")
    out.mkdir(parents=True, exist_ok=True)
    (out / "cases.jsonl").write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    (out / "run.json").write_text(json.dumps(run, indent=1, sort_keys=True) + "\n")
    meta = {
        "module": "m7.5.9b",
        "card": "VNODE-564",
        "target": "cardano-node 11.2.4",
        "commit": revision,
        "images": images,
        # The evidence gate's keys (tests/conformance/test_evidence_gate.py): both IDs
        # must be pinned. The init image is built on the devnet host (Dockerfile.init)
        # FROM the pinned Haskell image, adding Debian's python3; its ID is not
        # reproducible, so each frozen run's build is pinned in infra/devnet/README.md.
        "toolbox_image_id": haskell[0],
        "init_image_id": init[0],
        "init_image_built_from": haskell[0],
        "covers": ["cases.jsonl", "run.json"],
        "profile": pre["environment"].get("profile"),
        "regenerate": [
            COMMAND + "  # save the console (the V3REJ lines)",
            "python -m vibe.tools.oracle.v3_reject_vectors --console <saved console> "
            "--commit <the shipped commit>",
        ],
        "elapsed_s": end.get("elapsed_s"),
        "outcomes": {r["case"]: r["outcome"] for r in rows},
        "cardano_cli": start.get("cardano_cli"),
    }
    # cardano_cli is the pinned binary's ``--version`` line, whose four-part version
    # number reads like an IPv4 address; it is checked for paths only.
    _refuse_hostlike({k: v for k, v in meta.items() if k != "cardano_cli"}, "meta")
    if any(_HOSTLIKE_PATH.search(x) for x in meta["cardano_cli"] or []):
        raise SystemExit("host-looking path in the cardano-cli version line")
    (out / "meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    return meta


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--console", type=Path, required=True)
    p.add_argument(
        "--commit",
        help="the commit devnet-run shipped (checked against the console's own record)",
    )
    p.add_argument("--out", type=Path, default=OUT)
    a = p.parse_args(argv)
    print(json.dumps(freeze(a.console.read_text(), a.commit, a.out), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
