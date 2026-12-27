"""Haskell's reward pulser on a real 11.2.4 chain, block by block (M7.4.15b).

The chain is the db-synthesizer ImmutableDB of the block vectors
(``tests/conformance/vectors/block/devnet-conway-chain``, 500-slot epochs, k = 5,
f = 0.05, so the randomness stabilisation window is 400 slots). The ledger oracle loads
its snapshot at slot 1293 (epoch 2, before the reward window) and applies every later
block with ``apply_block`` (the LedgerDB forker's ``tickThenApply``,
Storage/LedgerDB/Forker.hs:424-457). Haskell's own ``NewEpochState`` after each block
is frozen, so the reward update ``nesRu`` is seen at every step of
``rupdTransition`` (Shelley Rules/Rupd.hs:107-152) on a real state:

* 1417, the first block past slot 1400: ``startStep`` (``Pulsing``, nothing pulsed);
* 1419, 1432, 1451: one ``pulseStep`` each (``pulseM``, one delegator a pulse);
* 1462: the pulser is ``done``, ``completeStep`` gives ``Complete`` (Haskell's own
  pulser producing a ``RewardUpdate``);
* 1463, 1496: the ``Complete`` update is kept;
* 1519, the first block of epoch 3: Conway's NEWEPOCH applies it (``updateRewards``)
  and RUPD is too early again.

Ticks (``tick``: ``applyChainTick``, no block) of the states after some blocks add the
start, a pulse and the completion without a block (1399 to 1401, 1419 to 1425, 1451 to
1460) and the boundary from a ``Pulsing`` update (NEWEPOCH's ``completeRupd``,
Conway/Rules/NewEpoch.hs:170-173) never pulsed (after 1417), partly pulsed (after
1432) and from the ``Complete`` one (after 1462). **The control**: the state reached at
1812 must equal the snapshot ``db-analyser`` stored there (the ``ExtLedgerState`` hash).

Frozen under ``tests/conformance/vectors/ledger/rupd/``: ``pre.nes.cbor`` (the 1293
snapshot's state), ``block-<slot>.nes.cbor`` per block, ``tick-<name>.nes.cbor`` per
tick and ``meta.json`` (image ID, slots, SHA-256s, the control).
``packages/vibe-cardano/tests/ledger/eras/shelley/test_rupd_vectors.py`` runs vibe's
RUPD, TICK and NEWEPOCH on the same states offline.

Usage (needs the e5 oracle image or later, see infra/ledger-oracle/README.md)::

    VIBE_LEDGER_ORACLE_IMAGE=vibe-node/ledger-oracle:11.2.4-e5 \\
        python -m vibe.tools.oracle.rupd_vectors --freeze
    ... --check   # recompute, compare bytes, write nothing
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from vibe.tools.conformance.blockdiff import read_immutable
from vibe.tools.oracle.ledger import SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
CHAIN = REPO / "tests/conformance/vectors/block/devnet-conway-chain"
VECTORS = REPO / "tests/conformance/vectors/ledger/rupd"
META = VECTORS / "meta.json"
START = 1293
CONTROL = 1812
#: ``(name, the block after which the state is ticked, tick slot)``.
TICKS: tuple[tuple[str, int, int], ...] = (
    ("start-without-block", 1399, 1401),
    ("pulse-without-block", 1419, 1425),
    ("complete-without-block", 1451, 1460),
    ("start-to-boundary", 1417, 1500),
    ("pulsed-to-boundary", 1432, 1500),
    ("complete-to-boundary", 1462, 1500),
)


def compute() -> tuple[dict[str, bytes], dict[str, Any]]:
    """Every frozen file's bytes and the metadata (without the SHA-256s)."""
    chain = [b for b in read_immutable(CHAIN / "immutable") if b.slot > START]
    meta = json.loads((CHAIN / "chain.json").read_text())
    snapshots = {int(s["slot"]): str(s["snapshot"]) for s in meta["snapshots"]}
    cfg = str((CHAIN / "env/configuration.yaml").resolve())
    files: dict[str, bytes] = {}
    after: dict[int, str] = {}
    control: dict[str, Any] = {}
    with SubprocessLedgerOracle(mounts=[str(CHAIN.resolve())]) as oracle:
        sid = oracle.load_snapshot(str((CHAIN / "snapshot" / snapshots[START]).resolve()), cfg)
        files["pre.nes.cbor"] = bytes.fromhex(
            str(oracle.digests_detailed(sid, nes=True)["nes_cbor"])
        )
        after[START] = sid
        for b in chain:
            a = oracle.apply_block_detailed(sid, b.raw, "validate", digests=True)
            if not a["accepted"]:
                raise RuntimeError(
                    f"Haskell rejects the chain's block at {b.slot}: {a.get('err_text')}"
                )
            sid = str(a["state"])
            after[b.slot] = sid
            nes = oracle.digests_detailed(sid, nes=True)
            files[f"block-{b.slot}.nes.cbor"] = bytes.fromhex(str(nes["nes_cbor"]))
            if b.slot == CONTROL:
                ref = oracle.load_snapshot(
                    str((CHAIN / "snapshot" / snapshots[CONTROL]).resolve()), cfg
                )
                d = oracle.digests_detailed(ref)
                oracle.drop_state(ref)
                control = {
                    "slot": CONTROL,
                    "snapshot": snapshots[CONTROL],
                    "ext_ledger_state_equal": d["ext_ledger_state_sha256"]
                    == nes["ext_ledger_state_sha256"],
                    "tip_equal": (d.get("tip_slot"), d.get("tip_hash"))
                    == (a["tip_slot"], a["tip_hash"]),
                }
        for name, slot, tick_slot in TICKS:
            t = oracle.tick(after[slot], tick_slot)
            files[f"tick-{name}.nes.cbor"] = bytes.fromhex(
                str(oracle.digests_detailed(t, nes=True)["nes_cbor"])
            )
            oracle.drop_state(t)
        iid = require_freezable(oracle.image_id)
        target = oracle.version().get("target")
    if not control.get("ext_ledger_state_equal") or not control.get("tip_equal"):
        raise RuntimeError(f"the control failed: {control}")
    return files, {
        "oracle": {"image_id": iid, "target": target},
        "chain": str(CHAIN.relative_to(REPO)),
        "start": {"slot": START, "snapshot": snapshots[START]},
        "blocks": [b.slot for b in chain],
        "ticks": [{"name": n, "after": s, "tick_slot": t} for n, s, t in TICKS],
        "control": control,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--freeze", action="store_true", help="record every state")
    g.add_argument("--check", action="store_true", help="recompute and compare with the vectors")
    args = p.parse_args(argv)
    files, meta = compute()
    if args.check:
        bad = [
            f
            for f, data in files.items()
            if not (VECTORS / f).exists() or (VECTORS / f).read_bytes() != data
        ]
        frozen = json.loads(META.read_text())
        print(
            f"{len(files)} states; image {meta['oracle']['image_id']} "
            f"(frozen with {frozen['oracle']['image_id']}); control {meta['control']}"
        )
        if bad:
            print("differ:", *bad, sep="\n  ")
            return 1
        print("every vector agrees")
        return 0
    VECTORS.mkdir(parents=True, exist_ok=True)
    for f, data in files.items():
        (VECTORS / f).write_bytes(data)
    meta["sha256"] = {f: hashlib.sha256(data).hexdigest() for f, data in sorted(files.items())}
    META.write_text(json.dumps(meta, indent=2) + "\n")
    print(f"froze {len(files)} states under {VECTORS.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
