"""Freeze the multi-epoch Praos header replay chain and Haskell's ledger views of it (m7.3.9b).

Plan part 3.9b (M7.3.9, VNODE-683). The chain is forged by
infra/devnet/scripts/praos_header_chain.py in the devnet-init image (the pinned
11.2.4 release binaries: ``cardano-testnet create-env``, ``db-synthesizer``,
``db-analyser``); this module adopts its output into
``tests/conformance/vectors/consensus/praos-header-replay/`` and asks the
ledger oracle for Haskell's ``protocolLedgerView`` at the slot of every header:

* ``protocol_ledger_view`` (infra/ledger-oracle/README.md, "Ledger-state
  endpoints"; first in the pinned e3 image) of the header's epoch snapshot
  (the one :class:`~vibe.tools.oracle.praos_header_replay.EpochLedgerViews`
  picks) ticked by the oracle's ``tick`` op to the header's slot:
  ``protocolLedgerView (configLedger cfg) (applyChainTick cfg slot st)``
  (HardFork/Combinator/Ledger.hs:448-473; per era
  Shelley/Ledger/SupportsProtocol.hs:86-98).

Adopted files: the genesis and configuration files, the ImmutableDB chunks
concatenated in order into one ``blocks.chunk`` (a chunk file is its blocks back
to back, so the concatenation reads the same), each snapshot directory
(``state``, which holds the views and the ``HeaderState``; ``tables`` and
``meta``, which the oracle's ``load_snapshot`` reads too) and
``chain.json`` with the devnet-init image ID added.

Usage (needs the devnet-init image for the chain and a pinned oracle image with
``protocol_ledger_view``)::

    python -m vibe.tools.oracle.praos_header_replay_vectors --run DIR --chain-image IMAGE
    python -m vibe.tools.oracle.praos_header_replay_vectors --freeze   # views only
    python -m vibe.tools.oracle.praos_header_replay_vectors --check    # recompute, compare
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable
from vibe.tools.oracle.praos_header_replay import EpochLedgerViews, load_replay_dir

REPO = Path(__file__).resolve().parents[6]
VECTORS = REPO / "tests/conformance/vectors/consensus/praos-header-replay"
VIEWS = VECTORS / "views.oracle.json"
META = VECTORS / "views.oracle.meta.json"
GENESIS = (
    "configuration.yaml",
    "byron-genesis.json",
    "shelley-genesis.json",
    "alonzo-genesis.json",
    "conway-genesis.json",
)


def _image_id(image: str) -> str:
    out = subprocess.run(
        ["docker", "image", "inspect", image, "--format", "{{.Id}}"],
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


def adopt(src: Path, chain_image: str) -> None:
    """Copy the chain directory's inputs into :data:`VECTORS` (see the module docstring)."""
    shutil.rmtree(VECTORS, ignore_errors=True)
    (VECTORS / "env").mkdir(parents=True)
    for name in GENESIS:
        shutil.copy2(src / "env" / name, VECTORS / "env" / name)
    with (VECTORS / "blocks.chunk").open("wb") as out:
        for chunk in sorted((src / "immutable").glob("*.chunk")):
            out.write(chunk.read_bytes())
    meta = json.loads((src / "chain.json").read_text())
    for s in meta["snapshots"]:
        d = VECTORS / "snapshot" / s["snapshot"]
        d.mkdir(parents=True, exist_ok=True)
        for f in ("state", "tables", "meta"):
            shutil.copy2(src / "snapshot" / s["snapshot"] / f, d / f)
    meta["start"] = "origin"
    meta["chain_image"] = {"image": chain_image, "image_id": _image_id(chain_image)}
    meta["generator"] = "infra/devnet/scripts/praos_header_chain.py"
    (VECTORS / "chain.json").write_text(json.dumps(meta, indent=2) + "\n")


def compute(image: str = DEFAULT_IMAGE) -> tuple[dict, str]:
    """Haskell's ledger view at every header's slot; returns the views and the image ID.

    ``{"pool_distrs": [hex], "views": [row]}``: each distinct ``pool_distr_cbor``
    once, each row naming its index (``pool_distr``), so the 161 rows do not
    repeat the same few distributions.
    """
    inputs = load_replay_dir(VECTORS)
    views = EpochLedgerViews(inputs.cfg.ledger, inputs.snapshots)
    config = str((VECTORS / "env/configuration.yaml").resolve())
    rows: list[dict] = []
    pool_distrs: list[str] = []
    with SubprocessLedgerOracle(image=image, mounts=[str(VECTORS.resolve())]) as o:
        ids: dict[str, str] = {}
        for h in inputs.headers:
            snap, _kernel = views.snapshot_for(h.slot)
            if snap.name not in ids:
                path = (VECTORS / "snapshot" / snap.name).resolve()
                ids[snap.name] = o.load_snapshot(str(path), config)
            tid = o.tick(ids[snap.name], h.slot)
            pv = o.request({"op": "protocol_ledger_view", "state": int(tid)})
            o.drop_state(tid)
            if not pv.get("ok"):
                raise RuntimeError(f"protocol_ledger_view at {h.slot}: {pv.get('error_text')}")
            row = {k: v for k, v in pv.items() if k not in ("id", "ok", "pool_distr_cbor")}
            pd = str(pv["pool_distr_cbor"])
            if pd not in pool_distrs:
                pool_distrs.append(pd)
            rows.append({"snapshot": snap.name, "pool_distr": pool_distrs.index(pd), **row})
        iid = o.image_id
    assert iid is not None
    return {"pool_distrs": pool_distrs, "views": rows}, iid


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--run", type=Path, help="adopt this chain directory, then freeze")
    g.add_argument("--freeze", action="store_true", help="freeze the views of the adopted chain")
    g.add_argument("--check", action="store_true", help="recompute and compare")
    p.add_argument("--chain-image", default="vibe-devnet-init:11.2.4")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    args = p.parse_args(argv)
    if args.run:
        adopt(args.run, args.chain_image)
    got, iid = compute(args.image)
    n = len(got["views"])
    if args.check:
        if json.loads(VIEWS.read_text()) != got:
            print("praos header replay views differ from the oracle", file=sys.stderr)
            return 1
        print(f"{n} views agree with the oracle ({iid})")
        return 0
    require_freezable(iid)
    VIEWS.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
    META.write_text(
        json.dumps(
            {
                "oracle": {
                    "image_id": iid,
                    "target": "cardano-node 11.2.4",
                    "ops": ["load_snapshot", "tick", "protocol_ledger_view"],
                },
                "views": n,
                "generator": "python -m vibe.tools.oracle.praos_header_replay_vectors",
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    print(f"wrote {n} views with {iid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
