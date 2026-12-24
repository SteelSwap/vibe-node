"""Freeze Haskell's per-pool reward information for M7.4.14 from the ledger oracle.

The reward pulser keeps everything it computed per pool in the ledger state: once
the RUPD rule has started it (``startStep``, after the randomness stabilisation
window), ``nesRu`` is ``Pulsing RewardSnapShot RSLP`` and the pulser's ``FreeVars``
hold ``fvPoolRewardInfo``, the ``PoolRewardInfo`` of every pool that made blocks
(``mkPoolRewardInfo``), while the ``RewardSnapShot`` holds every pool's new
likelihood (``likelihood``/``leaderProbability``) and the leader rewards
(cardano-ledger 8af7a3a9, eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/
PulsingReward.hs:94-212; RewardUpdate.hs:161-245, 284-356).

So no new oracle op is needed: the oracle loads a committed 11.2.4 devnet snapshot
(``load_snapshot``), ticks it past the stabilisation window (``tick``, the TICK rule
that runs RUPD), and returns the ticked ``NewEpochState`` (``digests`` with
``nes``). Those bytes, written by Haskell, are frozen here:

    tests/conformance/vectors/ledger/reward_info/<fixture>-<slot>.nes.cbor
    tests/conformance/vectors/ledger/reward_info/reward_info.meta.json

``packages/vibe-cardano/tests/ledger/eras/shelley/test_reward_info_devnet.py``
recomputes every pool's ``PoolRewardInfo`` and likelihood from the same state and
compares them, byte for byte, without the oracle.

Usage (needs the pinned oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.reward_info_vectors --freeze
    python -m vibe.tools.oracle.reward_info_vectors --check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
LEDGER = REPO / "tests/conformance/vectors/ledger"
OUT = LEDGER / "reward_info"
META = OUT / "reward_info.meta.json"

#: (committed snapshot fixture, slot to tick to). Both devnets have 500-slot epochs and
#: k = 5, f = 0.05: the stabilisation window is 4k/f = 400 slots, so slot 1401 (epoch 2,
#: slot 401 of the epoch) is the first slot at which RUPD starts the epoch-1 rewards.
SOURCES: tuple[tuple[str, int], ...] = (("devnet-conway", 1401), ("devnet-conway-n2c", 1401))


def vector_path(fixture: str, slot: int) -> Path:
    return OUT / f"{fixture}-{slot}.nes.cbor"


def fetch(image: str = DEFAULT_IMAGE) -> tuple[dict[tuple[str, int], bytes], dict]:
    """Tick each fixture's snapshot and return the ticked ``NewEpochState`` bytes."""
    out: dict[tuple[str, int], bytes] = {}
    mounts = sorted({str((LEDGER / f).resolve()) for f, _ in SOURCES})
    with SubprocessLedgerOracle(image=image, mounts=mounts) as oracle:
        for fixture, slot in SOURCES:
            root = (LEDGER / fixture).resolve()
            chain = json.loads((root / "chain.json").read_text())
            state = oracle.load_snapshot(
                str(root / "snapshot" / chain["snapshot"]),
                str(root / "env" / "configuration.yaml"),
            )
            ticked = oracle.tick(state, slot)
            answer = oracle.digests_detailed(ticked, nes=True)
            out[(fixture, slot)] = bytes.fromhex(str(answer["nes_cbor"]))
            oracle.drop_state(ticked)
            oracle.drop_state(state)
        version = oracle.version()
        meta = {
            "oracle": {"image_id": oracle.image_id, "target": version.get("target")},
            "vectors": [
                {
                    "fixture": f,
                    "snapshot": json.loads((LEDGER / f / "chain.json").read_text())["snapshot"],
                    "tick_slot": s,
                    "file": vector_path(f, s).name,
                    "sha256": hashlib.sha256(out[(f, s)]).hexdigest(),
                }
                for f, s in SOURCES
            ],
        }
    return out, meta


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--freeze", action="store_true", help="write the vectors and meta")
    g.add_argument("--check", action="store_true", help="re-run and compare with the frozen bytes")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    a = p.parse_args(argv)
    got, meta = fetch(a.image)
    if a.freeze:
        require_freezable(meta["oracle"]["image_id"])
        OUT.mkdir(parents=True, exist_ok=True)
        for (f, s), b in got.items():
            vector_path(f, s).write_bytes(b)
        META.write_text(json.dumps(meta, indent=2) + "\n")
        print(f"froze {len(got)} reward-info vectors in {OUT.relative_to(REPO)}")
        return 0
    frozen = json.loads(META.read_text())
    bad = [
        str(vector_path(f, s).relative_to(REPO))
        for (f, s), b in got.items()
        if not vector_path(f, s).is_file() or vector_path(f, s).read_bytes() != b
    ]
    if frozen["vectors"] != meta["vectors"]:
        bad.append("meta vectors differ")
    for line in bad:
        print(f"MISMATCH {line}", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
