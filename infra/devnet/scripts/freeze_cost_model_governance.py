#!/usr/bin/env python3
"""Freeze the console of a cost_model_governance.sh run as test vectors (m7.5.8 PLU-9).

Reads the console a ``devnet-run ... -- infra/devnet/scripts/cost_model_governance.sh``
printed (tee'd to a local file) and writes, next to ``inputs.json`` in
``tests/conformance/vectors/plutus/cost-model-governance/``:

* ``records.jsonl``: every ``GOVREC`` record, in order, as the runner printed it;
* ``cost_model_governance.meta.json``: the provenance: the shipped commit and the two
  image IDs (the pinned haskell-oracle toolbox, which host-run.sh checks, and the
  devnet-init image built on it), the record counts and the regeneration command.

The console names no host and no host path (README "Project runs"); every string is
checked again here, and a record that names a home or temporary directory of the
host is refused rather than frozen. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "tests/conformance/vectors/plutus/cost-model-governance"
REGEN = (
    'VIBE_DEVNET_SESSION=s5-batteries infra/devnet/devnet-run --purpose "m7.5.8 cost-model '
    'governance" --duration 40m -- infra/devnet/scripts/cost_model_governance.sh | tee <log>; '
    "python infra/devnet/scripts/freeze_cost_model_governance.py --log <log>"
)
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_PRIVATE = re.compile(r"/(Users|home|private|root)/|~/")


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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--log", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    records, images, commit = parse(args.log.read_text(errors="replace"))
    if not records:
        sys.exit("no GOVREC lines in the log")
    for r in records:
        for s in _strings(r):
            if _PRIVATE.search(s):
                sys.exit(
                    f"record {r.get('kind')} names a private path; scrub the runner, not the vector"
                )
    end = records[-1]
    if end.get("kind") != "end":
        sys.exit("the run did not finish (no end record)")
    submits = [r for r in records if r["kind"] == "submit"]
    meta = {
        "module": "m7.5.8",
        "findings": ["PLU-9"],
        "card": "VNODE-498; held row VNODE-571 (oracle-op spec governance.enact)",
        "target": "cardano-node 11.2.4 (cardano-ledger 8af7a3a9, plutus 261766ad)",
        "devnet": {
            "commit": commit,
            "script": "infra/devnet/scripts/cost_model_governance.sh",
            "images": images,
        },
        "ok": bool(end.get("ok")),
        "records": dict(sorted(Counter(r["kind"] for r in records).items())),
        "outcomes": dict(sorted(Counter(r["outcome"] for r in submits).items())),
        "regenerate": REGEN,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "records.jsonl").open("w") as f:
        for r in records:
            f.write(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n")
    (args.out / "cost_model_governance.meta.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True) + "\n"
    )
    print(f"froze {len(records)} records ({meta['outcomes']}) into {args.out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
