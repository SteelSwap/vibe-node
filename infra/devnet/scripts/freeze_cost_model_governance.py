#!/usr/bin/env python3
"""Freeze the console of a cost_model_governance.sh run as test vectors (m7.5.8 PLU-9).

Reads the console a ``devnet-run ... -- infra/devnet/scripts/cost_model_governance.sh``
printed (tee'd to a local file) and writes, in
``tests/conformance/vectors/plutus/cost-model-governance/`` (the run's input is
``infra/devnet/scripts/cost_model_governance_inputs.json``):

* ``records.jsonl``: every ``GOVREC`` record, in order, as the runner printed it;
* ``cost_model_governance.meta.json``: the provenance: the shipped commit (resolved to
  all 40 hex digits in this checkout) and the two image IDs (the pinned haskell-oracle
  toolbox, which host-run.sh checks, and the devnet-init image built on it), the
  record counts and the regeneration command.

A log is refused, and nothing is written, when the commit line or either image line is
missing, when the run did not end with ``ok: true`` (a ``build_error`` makes the runner
end with ``ok: false``), or when any string of any record names a host detail: a home,
root or temporary directory (the runner prints its own temporary directory as
``<tmp>``), an IPv4 or IPv6 address, or a ``.lan``/``.local``/``.internal``/
``.localdomain``/``.home`` host name. The console should name none (README "Project
runs"); this is the second check, and the fix for a hit is in the runner, not the
vector. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "tests/conformance/vectors/plutus/cost-model-governance"
REGEN = (
    'infra/devnet/devnet-run --ref <devnet.commit> --purpose "m7.5.8 cost-model governance" '
    "--duration 40m -- infra/devnet/scripts/cost_model_governance.sh | tee <log>; "
    "python infra/devnet/scripts/freeze_cost_model_governance.py --log <log>"
)
INIT_IMAGE = "vibe-devnet-init:11.2.4"
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")  # CSI, private modes too (\x1b[?25h)
_HEX = r"[0-9A-Fa-f]{1,4}"
_PRIVATE = re.compile(
    r"/(Users|home|private|root|tmp|var/folders)/|~/"
    r"|(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])"  # IPv4
    rf"|(?<![\w:])(?:{_HEX}:){{7}}{_HEX}(?![\w:])"  # IPv6, full
    rf"|(?<![\w:])(?:{_HEX}:)+:(?:{_HEX}(?::{_HEX})*)?(?![\w:])"  # IPv6, compressed
    rf"|(?<![\w:])::{_HEX}(?::{_HEX})*(?![\w:])"
    r"|\b[\w-]+\.(?:lan|local|internal|localdomain|home)\b",
    re.IGNORECASE,
)
#: The runner's ``cli_version`` (``cardano-cli 11.7.0.0`` and the git rev line of
#: ``cardano-cli --version``): the one string whose dotted version reads as an IPv4 address.
_CLI_VERSION = re.compile(r"cardano-cli \d+(\.\d+){3}\ngit rev [0-9a-f]{40}")


def _strings(obj: object):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


def parse(text: str) -> tuple[list[dict], dict[str, str], str | None]:
    records: list[dict] = []
    images: dict[str, str] = {}
    commit = None
    for raw in text.splitlines():
        line = _ANSI.sub("", raw).rstrip("\r")
        if line.startswith("GOVREC "):
            records.append(json.loads(line[len("GOVREC ") :]))
        elif line.startswith("GOVIMG "):
            _, name, image_id = line.split()
            images[name] = image_id
        else:
            m = re.match(r"devnet-run: project \S+.* commit ([0-9a-f]{12})", line)
            if m:
                commit = m.group(1)
    return records, images, commit


def private_hits(record: dict) -> list[str]:
    """The strings of ``record`` that name a host detail (see the module docstring)."""
    hits = []
    for s in _strings(record):
        if record.get("kind") == "start" and s == record.get("cli_version"):
            if _CLI_VERSION.fullmatch(s):
                continue
        if _PRIVATE.search(s):
            hits.append(s)
    return hits


def full_commit(prefix: str) -> str | None:
    r = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{prefix}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    sha = r.stdout.strip()
    return sha if r.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", sha) else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--log", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    records, images, prefix = parse(args.log.read_text(errors="replace"))
    if not records:
        sys.exit("no GOVREC lines in the log")
    for r in records:
        if private_hits(r):
            sys.exit(
                f"record {r.get('kind')} names a host detail; scrub the runner, not the vector"
            )
    end = records[-1]
    if end.get("kind") != "end":
        sys.exit("the run did not finish (no end record)")
    if not end.get("ok"):
        sys.exit(f"the run ended with ok: false ({end.get('error') or end.get('build_errors')})")
    if prefix is None:
        sys.exit("no 'devnet-run: project ... commit <sha>' line in the log")
    commit = full_commit(prefix)
    if commit is None:
        sys.exit(f"commit {prefix} is not in this checkout (git fetch it first)")
    toolbox = [n for n in images if n != INIT_IMAGE]
    if INIT_IMAGE not in images or len(toolbox) != 1:
        sys.exit(f"expected two GOVIMG lines (the toolbox and {INIT_IMAGE}), got {images}")
    submits = [r for r in records if r["kind"] == "submit"]
    meta = {
        "module": "m7.5.8",
        "findings": ["PLU-9"],
        "card": "VNODE-498 (PLU-9); VNODE-571 governance row (live devnet route)",
        "target": "cardano-node 11.2.4 (cardano-ledger 8af7a3a9, plutus 261766ad)",
        "devnet": {
            "commit": commit,
            "script": "infra/devnet/scripts/cost_model_governance.sh",
            "images": images,
            "toolbox_image_id": images[toolbox[0]],
            "init_image_id": images[INIT_IMAGE],
        },
        "ok": bool(end.get("ok")),
        "records": dict(sorted(Counter(r["kind"] for r in records).items())),
        "outcomes": dict(sorted(Counter(r["outcome"] for r in submits).items())),
        "regenerate": REGEN,
        # The evidence gate's coverage: the record names the file it vouches for.
        "covers": ["records.jsonl"],
    }
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "records.jsonl").open("w") as f:
        for r in records:
            f.write(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n")
    (args.out / "cost_model_governance.meta.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True) + "\n"
    )
    out = args.out.resolve()
    shown = out.relative_to(ROOT) if out.is_relative_to(ROOT) else args.out
    print(f"froze {len(records)} records ({meta['outcomes']}) into {shown}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
