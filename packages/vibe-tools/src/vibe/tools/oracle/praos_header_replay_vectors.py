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

The public-chain runs (preview now, preprod later) are too large to freeze
whole: their replay directory stays outside the repository (``--assemble``
builds it from an ImmutableDB and db-analyser snapshots) and only the evidence
is frozen into ``tests/conformance/vectors/consensus/praos-header-replay-<net>/``
(``--freeze-live``): ``summary.json``, Haskell's ``HeaderState`` bytes at each
snapshot (``header_state_<slot>.cbor``, cut by byte slicing) and the oracle's
ledger views (``views.oracle.json``). The recipe is in the docstring of
:mod:`vibe.tools.oracle.praos_header_replay`::

    python -m vibe.tools.oracle.praos_header_replay_vectors --assemble OUT --net preview \\
        --immutable IMMUTABLE --config-dir CONFIG --chunks 20720 20780 \\
        --start 89510405_db-analyser SNAPSHOT_DIR...
    python -m vibe.tools.oracle.praos_header_replay_vectors --freeze-live OUT --net preview

A run over another window of the same network freezes into its own directory
(``--out``; the PV 11 preview windows of VNODE-683 are
``praos-header-replay-preview-pv11-cut/`` and ``-pv11-tip/``)::

    python -m vibe.tools.oracle.praos_header_replay_vectors --freeze-live OUT --net preview \\
        --out tests/conformance/vectors/consensus/praos-header-replay-preview-pv11-cut
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import subprocess
import sys
import time
from collections import Counter
from fractions import Fraction
from pathlib import Path
from typing import Any

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable
from vibe.tools.oracle.praos_header_replay import (
    ChainHeader,
    EpochLedgerViews,
    ReplayInputs,
    encode_replayed_header_state,
    header_state_bytes,
    load_replay_dir,
    run_replay,
    slot_epoch,
)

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


# ---------------------------------------------------------------------------
# Public chains: a replay directory outside the repository, frozen evidence in it
# ---------------------------------------------------------------------------

#: Where the frozen evidence of a public-chain run goes.
LIVE = {
    net: REPO / f"tests/conformance/vectors/consensus/praos-header-replay-{net}"
    for net in ("preview", "preprod")
}
#: The configuration and genesis files a replay directory's ``env/`` takes from a
#: cardano-node config directory (``config.json`` is renamed ``configuration.yaml``).
LIVE_ENV = (
    "byron-genesis.json",
    "shelley-genesis.json",
    "alonzo-genesis.json",
    "conway-genesis.json",
    "checkpoints.json",
)


def _clone(src: Path, dst: Path) -> None:
    """Copy one file, as an APFS clone where ``cp -c`` can (the inputs are large)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if subprocess.run(["cp", "-c", str(src), str(dst)], capture_output=True).returncode:
        shutil.copy2(src, dst)


def _snapshot_slot(name: str) -> int:
    return int(name.split("_", 1)[0])


def assemble_live(
    out: Path,
    *,
    net: str,
    immutable: Path,
    config_dir: Path,
    chunks: tuple[int, int],
    start: str,
    snapshots: list[Path],
    epoch_length: int | None = None,
    chain_image: str,
) -> dict[str, Any]:
    """Build a replay directory (:class:`~vibe.tools.oracle.praos_header_replay.ReplayInputs`).

    ``immutable/`` gets the chunk files ``chunks[0]..chunks[1]`` (only those: the
    replay reads every header in them and keeps the ones after ``start``'s
    tip); ``snapshot/<name>/`` gets each db-analyser snapshot's ``state``,
    ``tables`` and ``meta`` (the oracle's ``load_snapshot`` reads all three);
    the latest snapshot is the ``final`` one. ``epoch_length`` is the Shelley
    genesis ``epochLength`` (given, it must agree). Returns ``chain.json``.
    """
    genesis = json.loads((config_dir / "shelley-genesis.json").read_text())
    if epoch_length is None:
        epoch_length = int(genesis["epochLength"])
    elif epoch_length != int(genesis["epochLength"]):
        raise ValueError(
            f"epoch length {epoch_length} is not the genesis {genesis['epochLength']}"
        )
    out = Path(out)
    if out.exists():
        shutil.rmtree(out)
    _clone(config_dir / "config.json", out / "env/configuration.yaml")
    for name in LIVE_ENV:
        _clone(config_dir / name, out / "env" / name)
    lo, hi = chunks
    for n in range(lo, hi + 1):
        _clone(immutable / f"{n:05d}.chunk", out / "immutable" / f"{n:05d}.chunk")
    snaps = sorted(snapshots, key=lambda p: _snapshot_slot(p.name))
    names = [p.name for p in snaps]
    if start not in names:
        raise ValueError(f"start snapshot {start} is not among the snapshots")
    for p in snaps:
        for f in ("state", "tables", "meta"):
            _clone(p / f, out / "snapshot" / p.name / f)
    rows = []
    for name in names:
        slot = _snapshot_slot(name)
        role = "start" if name == start else "final" if name == names[-1] else "checkpoint"
        # No epoch here: it is the era's ``slotToEpoch`` (``slot_epoch``), not
        # ``slot // epoch_length`` (preprod's Byron epochs are shorter).
        rows.append({"snapshot": name, "slot": slot, "role": role})
    meta = {
        "network": net,
        "start": start,
        "epoch_length": epoch_length,
        "chunks": [lo, hi],
        "snapshots": rows,
        "chain_image": {"image": chain_image, "image_id": _image_id(chain_image)},
        "generator": "db-analyser --in-mem --store-ledger (chained --analyse-from)",
    }
    (out / "chain.json").write_text(json.dumps(meta, indent=2) + "\n")
    return meta


def _sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def live_views(root: Path, image: str = DEFAULT_IMAGE) -> tuple[dict[str, Any], str]:
    """Haskell's ledger view at every header's slot of a replay directory.

    The same questions as :func:`compute` (``protocol_ledger_view`` of the
    snapshot :class:`EpochLedgerViews` picks, ticked to the header's slot),
    frozen run-length: consecutive headers with the same answer share one row
    listing their slots, and each distinct ``pool_distr_cbor`` is kept once.
    """
    root = Path(root).resolve()
    inputs = load_replay_dir(root)
    views = EpochLedgerViews(inputs.cfg.ledger, inputs.snapshots)
    config = str(root / "env/configuration.yaml")
    rows: list[dict[str, Any]] = []
    pool_distrs: list[str] = []
    with SubprocessLedgerOracle(image=image, mounts=[str(root)]) as o:
        ids: dict[str, str] = {}
        for h in inputs.headers:
            snap, _kernel = views.snapshot_for(h.slot)
            if snap.name not in ids:
                for old in ids.values():
                    o.drop_state(old)
                ids = {snap.name: o.load_snapshot(str(root / "snapshot" / snap.name), config)}
            tid = o.tick(ids[snap.name], h.slot)
            pv = o.request({"op": "protocol_ledger_view", "state": int(tid)})
            o.drop_state(tid)
            if not pv.get("ok") or pv.get("slot") != h.slot:
                raise RuntimeError(f"protocol_ledger_view at {h.slot}: {pv}")
            pd = str(pv["pool_distr_cbor"])
            if pd not in pool_distrs:
                pool_distrs.append(pd)
            row = {k: v for k, v in pv.items() if k not in ("id", "ok", "slot", "pool_distr_cbor")}
            row = {"snapshot": snap.name, "pool_distr": pool_distrs.index(pd), **row}
            if rows and {k: v for k, v in rows[-1].items() if k != "slots"} == row:
                rows[-1]["slots"].append(h.slot)
            else:
                rows.append({**row, "slots": [h.slot]})
        iid = o.image_id
    assert iid is not None
    return {"pool_distrs": pool_distrs, "views": rows}, iid


def header_protocol_versions(headers: list[ChainHeader]) -> dict[str, int]:
    """How many headers carry each ``hbProtVer``, keyed ``"<major>.<minor>"``.

    The header's own field (``hbProtVer``, Praos/Header.hs), not the ledger's
    protocol parameter: a block producer announces the version its node
    supports, so on a chain mid-upgrade one epoch carries several.
    """
    pv = Counter(f"{h.header.body.prot_ver.major}.{h.header.body.prot_ver.minor}" for h in headers)
    return dict(sorted(pv.items(), key=lambda kv: tuple(int(x) for x in kv[0].split("."))))


def nonce_cutoffs(root: Path, inputs: ReplayInputs) -> dict[str, Any]:
    """Where the replayed headers sit against each epoch's candidate-nonce cut-off.

    ``reupdateChainDepState`` (Protocol/Praos.hs:506-538) moves the candidate
    nonce with the evolving one only while ``slot + window < firstSlotNextEpoch``
    (Praos.hs:519), ``window`` = ``praosRandomnessStabilisationWindow`` =
    ``ceiling (4k/f)`` for Conway (``computeRandomnessStabilisationWindow``,
    Cardano/Node.hs:627-641). The cut-off slot of an epoch is
    ``firstSlotNextEpoch - window``: a header there freezes the candidate in
    Haskell, and a ``<=`` would not. Per replayed epoch: that slot, and the
    headers nearest it (signed distance ``slot - cutoff``; 0 is on it).
    """
    genesis = json.loads((Path(root) / "env/shelley-genesis.json").read_text())
    k = int(genesis["securityParam"])
    f = Fraction(str(genesis["activeSlotsCoeff"]))
    window = math.ceil(Fraction(4 * k) / f)
    rows = []
    for epoch in sorted({slot_epoch(inputs, h.slot) for h in inputs.headers}):
        cut = _epoch_first(inputs, epoch + 1) - window
        near = min(abs(h.slot - cut) for h in inputs.headers)
        rows.append(
            {
                "epoch": epoch,
                "cutoff_slot": cut,
                "nearest": [
                    {"slot": h.slot, "distance": h.slot - cut, "hash": h.hash.hex()}
                    for h in inputs.headers
                    if abs(h.slot - cut) == near
                ],
            }
        )
    return {"window": window, "epochs": rows}


def _epoch_first(inputs: ReplayInputs, epoch: int) -> int:
    """``epochInfoFirst`` of the final snapshot's current era (the inverse of ``slot_epoch``)."""
    hfs = inputs.final.ext.ledger_state
    start = hfs.current.current_start
    size = inputs.cfg.ledger.shape.eras[hfs.era].era_epoch_size
    return start.bound_slot + (epoch - start.bound_epoch) * size


def freeze_live(
    root: Path, net: str, image: str = DEFAULT_IMAGE, out: Path | None = None
) -> dict[str, Any]:
    """Replay a public-chain directory and freeze its evidence into ``out``
    (default :data:`LIVE` ``[net]``).

    Nothing is frozen unless every header validates and every snapshot's
    ``HeaderState`` (the final one included) equals vibe's byte for byte: the
    frozen files are the evidence of a passing run, not a record of a failing
    one (a failing run is reported, and the replay test fails on it).
    """
    root = Path(root)
    t0 = time.monotonic()
    inputs = load_replay_dir(root)
    t1 = time.monotonic()
    res, views = run_replay(inputs)
    t2 = time.monotonic()
    if res.rejected is not None:
        h, e = res.rejected
        raise RuntimeError(f"header at slot {h.slot} ({h.hash.hex()}) rejected: {e!r}")
    start = next(s for s in inputs.snapshots if s.name == inputs.meta["start"])
    checkpoints = []
    for snap in inputs.snapshots:
        haskell = header_state_bytes(snap.data)
        if snap is start:
            ours = encode_replayed_header_state(snap.ext.header_state)
        else:
            ours = encode_replayed_header_state(res.checkpoints[snap.tip_slot])
        if ours != haskell:
            raise RuntimeError(f"HeaderState at {snap.name} differs from db-analyser's")
        checkpoints.append((snap, haskell, ours))
    views_json, iid = live_views(root, image)
    t3 = time.monotonic()
    require_freezable(iid)
    out = LIVE[net] if out is None else Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("header_state_*.cbor"):
        old.unlink()
    roles = {s["snapshot"]: s["role"] for s in inputs.meta["snapshots"]}
    rows = []
    for snap, haskell, ours in checkpoints:
        (out / f"header_state_{snap.tip_slot}.cbor").write_bytes(haskell)
        rows.append(
            {
                "snapshot": snap.name,
                "slot": snap.tip_slot,
                "epoch": slot_epoch(inputs, snap.tip_slot),
                "role": roles[snap.name],
                "haskell_sha256": _sha256(haskell),
                "vibe_sha256": _sha256(ours),
                # The start state is the replay's input: vibe's side there is
                # 3.14a's decode re-encoded; every other one is the replay's state.
                "vibe_source": "decode" if snap is start else "replay",
                "bytes": len(haskell),
            }
        )
    first, last = inputs.headers[0], inputs.headers[-1]
    epoch_length = int(inputs.meta["epoch_length"])
    summary = {
        "network": net,
        "headers": len(inputs.headers),
        "validated": res.validated,
        "rejections": 0,
        "epochs": sorted({slot_epoch(inputs, h.slot) for h in inputs.headers}),
        "epoch_length": epoch_length,
        "chunks": inputs.meta["chunks"],
        "first": {"slot": first.slot, "block_no": first.block_no, "hash": first.hash.hex()},
        "last": {"slot": last.slot, "block_no": last.block_no, "hash": last.hash.hex()},
        "eras": sorted({int(h.era) for h in inputs.headers}),
        "header_protocol_versions": header_protocol_versions(inputs.headers),
        "nonce_cutoffs": nonce_cutoffs(root, inputs),
        "checkpoints": rows,
        "views_per_snapshot": {k: len(v) for k, v in sorted(views.used.items())},
        "chain_image": inputs.meta["chain_image"],
        "oracle": {
            "image_id": iid,
            "target": "cardano-node 11.2.4",
            "ops": ["load_snapshot", "tick", "protocol_ledger_view"],
        },
        "seconds": {
            "load": round(t1 - t0, 1),
            "replay": round(t2 - t1, 1),
            "oracle_views": round(t3 - t2, 1),
        },
        "generator": "python -m vibe.tools.oracle.praos_header_replay_vectors --freeze-live",
    }
    (out / "views.oracle.json").write_text(json.dumps(views_json, indent=1, sort_keys=True) + "\n")
    (out / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    return summary


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--run", type=Path, help="adopt this chain directory, then freeze")
    g.add_argument("--freeze", action="store_true", help="freeze the views of the adopted chain")
    g.add_argument("--check", action="store_true", help="recompute and compare")
    g.add_argument("--assemble", type=Path, help="build a public-chain replay directory here")
    g.add_argument("--freeze-live", type=Path, help="replay this directory, freeze the evidence")
    p.add_argument("--chain-image", default="vibe-devnet-init:11.2.4")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    p.add_argument("--net", choices=sorted(LIVE), default="preview")
    p.add_argument("--out", type=Path, help="--freeze-live: evidence directory (default: --net's)")
    p.add_argument("--immutable", type=Path, help="--assemble: the ImmutableDB's immutable/")
    p.add_argument("--config-dir", type=Path, help="--assemble: the node's config directory")
    p.add_argument("--chunks", type=int, nargs=2, metavar=("FIRST", "LAST"))
    p.add_argument("--start", help="--assemble: the snapshot the replay starts from")
    p.add_argument("--epoch-length", type=int, help="default: the Shelley genesis epochLength")
    p.add_argument("snapshots", type=Path, nargs="*", help="--assemble: db-analyser snapshots")
    args = p.parse_args(argv)
    if args.assemble:
        meta = assemble_live(
            args.assemble,
            net=args.net,
            immutable=args.immutable,
            config_dir=args.config_dir,
            chunks=tuple(args.chunks),
            start=args.start,
            snapshots=args.snapshots,
            epoch_length=args.epoch_length,
            chain_image=args.chain_image,
        )
        print(f"assembled {len(meta['snapshots'])} snapshots, chunks {meta['chunks']}")
        return 0
    if args.freeze_live:
        summary = freeze_live(args.freeze_live, args.net, args.image, args.out)
        print(
            f"{summary['headers']} headers over epochs {summary['epochs']}: 0 rejections, "
            f"{len(summary['checkpoints'])} HeaderStates equal db-analyser's"
        )
        return 0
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
