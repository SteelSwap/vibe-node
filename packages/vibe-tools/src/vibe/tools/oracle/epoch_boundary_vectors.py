"""Tick real 11.2.4 ledger states through an epoch boundary and freeze the results.

Module m7.4.13 (SNAP, POOLREAP, ``nesPd``). Each case is a v1 ledger snapshot
``db-analyser --store-ledger`` wrote for a devnet chain, taken at or before the
end of the randomness stabilisation window of its epoch, so it has no reward
update yet (``nesRu = SNothing``). The ledger oracle loads it, then ticks it to
the first slot of the next epoch (``applyChainTick``: one NEWEPOCH, Conway
Rules/NewEpoch.hs:154-188, with EPOCH's SNAP then POOLREAP, Epoch.hs:289-294).
Both ``NewEpochState`` encodings are frozen; the offline test
tests/conformance/test_epoch_boundary_matches_haskell.py decodes the first,
runs vibe's SNAP, POOLREAP and ``nesPd`` step, and compares with the second
exactly.

Sources:

* ``devnet-conway`` and ``devnet-conway-n2c`` (tests/conformance/vectors/ledger/):
  the apply_tx and n2c_submit fixtures, epoch 2 into 3;
* ``chain`` (tests/conformance/vectors/ledger/epoch-boundary/chain/): one chain
  forged by infra/devnet/scripts/epoch_boundary_chain.py in the devnet-init
  image, with a snapshot in each of epochs 1, 2 and 3, so three consecutive
  boundaries (1 -> 2, 2 -> 3, 3 -> 4);
* ``chain-e1-<mutation>``: ``chain-e1``'s snapshot with its ledger state edited by
  ``vibe.tools.oracle.epoch_boundary_mutations`` (retirements, re-registrations,
  refunds, zero-stake and zero-delegator pools), so POOLREAP and
  ``calculatePoolDistr`` do real work; the oracle ticks the edited snapshot.

Usage (needs the oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.epoch_boundary_vectors --run DIR   # adopt DIR as ``chain``, freeze
    python -m vibe.tools.oracle.epoch_boundary_vectors --freeze    # freeze from the adopted chain
    python -m vibe.tools.oracle.epoch_boundary_vectors --check     # recompute, compare bytes
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

from vibe.tools.oracle.epoch_boundary_mutations import MUTATIONS, write_mutated_snapshot
from vibe.tools.oracle.ledger import SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
LEDGER = REPO / "tests/conformance/vectors/ledger"
VECTORS = LEDGER / "epoch-boundary"
CHAIN = VECTORS / "chain"
META = VECTORS / "meta.json"
GENESIS = (
    "configuration.yaml",
    "byron-genesis.json",
    "shelley-genesis.json",
    "alonzo-genesis.json",
    "conway-genesis.json",
)


def _cases() -> list[dict[str, object]]:
    """Every case: its name, fixture directory, snapshot and the slot it is ticked to."""
    out: list[dict[str, object]] = []
    for fx in ("devnet-conway", "devnet-conway-n2c"):
        chain = json.loads((LEDGER / fx / "chain.json").read_text())
        sg = json.loads((LEDGER / fx / "env/shelley-genesis.json").read_text())
        el = sg["epochLength"]
        e = chain["tip_slot"] // el
        out.append(
            {"name": f"{fx}-e{e}", "fixture": fx, "snapshot": chain["snapshot"],
             "tip_slot": chain["tip_slot"], "epoch": e, "tick_slot": (e + 1) * el}
        )  # fmt: skip
    chain = json.loads((CHAIN / "chain.json").read_text())
    for c in chain["cases"]:
        out.append({"name": f"chain-e{c['epoch']}", "fixture": "epoch-boundary/chain", **c})
    e1 = next(c for c in chain["cases"] if c["epoch"] == 1)
    for m in MUTATIONS:
        out.append(
            {"name": f"chain-e1-{m}", "fixture": "epoch-boundary/chain", **e1, "mutation": m}
        )
    return out


def _compute(cases: list[dict[str, object]]) -> tuple[dict[str, dict[str, bytes]], str, object]:
    fixtures = sorted({str(c["fixture"]) for c in cases})
    work = Path(tempfile.mkdtemp(prefix="vibe-epoch-boundary-"))
    mounts = [str((LEDGER / f).resolve()) for f in fixtures] + [str(work.resolve())]
    got: dict[str, dict[str, bytes]] = {}
    try:
        with SubprocessLedgerOracle(mounts=mounts) as oracle:
            for c in cases:
                fx = LEDGER / str(c["fixture"])
                cfg = str((fx / "env/configuration.yaml").resolve())
                snap = fx / "snapshot" / str(c["snapshot"])
                if "mutation" in c:
                    snap = write_mutated_snapshot(snap, work / str(c["name"]), str(c["mutation"]))
                s = oracle.load_snapshot(str(snap.resolve()), cfg)
                pre = oracle.digests_detailed(s, nes=True)
                t = oracle.tick(s, int(c["tick_slot"]))  # type: ignore[call-overload]
                post = oracle.digests_detailed(t, nes=True)
                oracle.drop_state(t)
                oracle.drop_state(s)
                got[str(c["name"])] = {
                    "pre.nes.cbor": bytes.fromhex(str(pre["nes_cbor"])),
                    "post.nes.cbor": bytes.fromhex(str(post["nes_cbor"])),
                    "post.pd.cbor": bytes.fromhex(str(post["pool_distr_cbor"])),
                }
            iid = oracle.image_id
            target = oracle.version().get("target")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return got, require_freezable(iid), target


def _adopt(src: Path) -> None:
    """Copy the chain directory's genesis files, snapshots and chain.json into ``CHAIN``."""
    shutil.rmtree(CHAIN, ignore_errors=True)
    (CHAIN / "env").mkdir(parents=True)
    for name in GENESIS:
        shutil.copy2(src / "env" / name, CHAIN / "env" / name)
    shutil.copytree(src / "snapshot", CHAIN / "snapshot")
    shutil.copy2(src / "chain.json", CHAIN / "chain.json")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--run", type=Path, help="adopt this chain directory and freeze every case")
    g.add_argument(
        "--freeze", action="store_true", help="freeze every case from the adopted chain"
    )
    g.add_argument("--check", action="store_true", help="recompute and compare with the vectors")
    args = p.parse_args(argv)
    if args.run:
        _adopt(args.run)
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
        # The files this record vouches for, by path (the evidence gate, m7.0.15b);
        # chain/ is epoch_boundary_chain.py's devnet-init output, not the oracle's.
        "covers": sorted(f"{name}/{f}" for name, files in got.items() for f in files),
    }
    META.write_text(json.dumps(meta, indent=2) + "\n")
    print(f"froze {len(got)} cases into {VECTORS.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
