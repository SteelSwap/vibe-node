"""Tick hard-fork epoch boundaries through the 11.2.4 ledger and freeze the results.

Module m7.4.23b (Conway HARDFORK). Each case is ``chain-e1``'s pre-boundary snapshot
(tests/conformance/vectors/ledger/epoch-boundary/chain/) edited by one of
``vibe.tools.oracle.epoch_boundary_mutations.HARDFORK_MUTATIONS``: the gov state's
``futurePParams`` becomes a ``DefinitePParamsUpdate`` with a new protocol version, so
the boundary's EPOCH runs HARDFORK (Conway Rules/Epoch.hs:371-375,
Rules/HardFork.hs:66-118), over DRep delegations and VRF key hash counts edited to
show what ``updateDRepDelegations`` and ``oldPopulateVRFKeyHashes`` do. The ledger
oracle loads the edited snapshot, ticks it to the first slot of epoch 2 (``tick``:
TICK, NEWEPOCH, EPOCH) and returns both ``NewEpochState`` encodings (``digests`` with
``nes``), frozen in tests/conformance/vectors/ledger/epoch-boundary-hardfork/. The
offline test packages/vibe-cardano/tests/ledger/eras/conway/test_hard_fork.py runs
vibe's EPOCH on the first and compares the cert state, the protocol versions and the
pots with the second.

Kept apart from the epoch-boundary vectors (their own directory and ``meta.json``):
the m7.4.13 SNAP/POOLREAP test reads every case there and runs no HARDFORK.

Usage (needs a pinned oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.hardfork_vectors --freeze   # record every case
    python -m vibe.tools.oracle.hardfork_vectors --check    # recompute, compare bytes
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys

from vibe.tools.oracle.epoch_boundary_mutations import HARDFORK_MUTATIONS
from vibe.tools.oracle.epoch_boundary_vectors import CHAIN, LEDGER, REPO, _compute

VECTORS = LEDGER / "epoch-boundary-hardfork"
META = VECTORS / "meta.json"


def _cases() -> list[dict[str, object]]:
    chain = json.loads((CHAIN / "chain.json").read_text())
    e1 = next(c for c in chain["cases"] if c["epoch"] == 1)
    return [
        {"name": f"chain-e1-{m}", "fixture": "epoch-boundary/chain", **e1, "mutation": m}
        for m in HARDFORK_MUTATIONS
    ]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--freeze", action="store_true", help="record every case")
    g.add_argument("--check", action="store_true", help="recompute and compare with the vectors")
    args = p.parse_args(argv)
    cases = _cases()
    got, iid, target = _compute(cases)
    if args.check:
        bad = [
            f"{name}/{f}"
            for name, files in got.items()
            for f, data in files.items()
            if not (VECTORS / name / f).exists() or (VECTORS / name / f).read_bytes() != data
        ]
        meta = json.loads(META.read_text())
        print(f"{len(got)} cases; image {iid} (frozen with {meta['oracle']['image_id']})")
        if bad:
            print("differ:", *bad, sep="\n  ")
            return 1
        print("every vector agrees")
        return 0
    for name, files in got.items():
        d = VECTORS / name
        d.mkdir(parents=True, exist_ok=True)
        for f, data in files.items():
            (d / f).write_bytes(data)
    meta = {
        # The pinned image's ID, never a tag (a tag can name any build).
        "oracle": {"image_id": iid, "target": target},
        "cases": [
            {
                **c,
                "sha256": {
                    f: hashlib.sha256(data).hexdigest() for f, data in got[str(c["name"])].items()
                },
            }
            for c in cases
        ],
        # The files this record vouches for, by path (the evidence gate, m7.0.15b).
        "covers": sorted(f"{name}/{f}" for name, files in got.items() for f in files),
    }
    META.write_text(json.dumps(meta, indent=2) + "\n")
    print(f"froze {len(got)} cases into {VECTORS.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
