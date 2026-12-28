"""Tick real 11.2.4 ledger states to chosen slots and freeze the results.

Module m7.4.24 (TICK). The epoch-boundary vectors tick each snapshot to the first slot
of the next epoch only. These cases pick slots that reach TICK's other branches
(Shelley Rules/Tick.hs:111-278, Rules/Rupd.hs:101-152, Conway Rules/NewEpoch.hs:161-166):

* ``devnet-conway`` (slot 1349, epoch 2 of 500 slots, randomness stabilisation window
  400): to 1350 (inside the epoch: NEWEPOCH's non-boundary branch, RUPD too early);
  to 1400 (the last slot RUPD is too early, ``s <= first + sr``); to 1900 (across the
  boundary and to the last too-early slot of epoch 3). A tick two epochs ahead (to
  2000, ``eNo /= succ eL``) is not a case: its point of no return needs
  ``epochInfoFirst 5``, past this state's forecast horizon (the end of epoch 3), and
  the 11.2.4 oracle fails it with ``PastHorizon`` (``getTheSlotOfNoReturn``,
  Slot.hs:112), as vibe's HFC ``EpochInfo`` does;
* ``chain-e1`` (slot 873, epoch 1) edited by
  ``vibe.tools.oracle.epoch_boundary_mutations.TICK_MUTATIONS``: ``potential`` and
  ``potential-none`` to 874 (``solidifyNextEpochPParams``) and ``potential`` to 1000
  (the solidified parameters adopted at the boundary); ``gendelegs`` to 880, 900 and
  1000 (``adoptGenesisDelegs``).

Slots inside the reward-update window (m7.4.15b): ``devnet-conway`` to 1401 (the first
slot RUPD starts the pulser, ``startStep``), 1450 and 1499, and the unedited ``chain-e1``
to 901, 950 and 999 (its epoch 1). A tick from a state before the window can only start
the pulser; the pulses themselves are ``vibe.tools.oracle.rupd_vectors``'s (block by
block).

Previous against current parameters (M7.4.15b): ``devnet-conway`` edited by the
``prev-pparams`` mutation (``prevPParams`` with other ``rho``, ``tau``, ``a0`` and
``nOpt``) to 1401, where ``startStep`` reads them (``pr = es ^. prevPParamsEpochStateL``,
Shelley LedgerState/PulsingReward.hs:120), and to 1900, across the boundary, where EPOCH
sets ``prevPParams`` to ``curPParams`` (Conway Rules/Epoch.hs:328; no update is paid:
the tick passes the window without one, as ``devnet-conway`` to 1900 does); and edited
by ``cur-pparams`` (the same values in ``curPParams`` instead) to 1401, where Haskell's
pulser is the unedited state's. Completing the update reads no parameters
(``completeRupd``, :242-280): the pulser carries all it needs from ``startStep``.

The ledger oracle loads each snapshot and
ticks it (``tick``: ``applyChainTick``); both ``NewEpochState`` encodings are frozen
in tests/conformance/vectors/ledger/tick/. The offline test
packages/vibe-cardano/tests/ledger/eras/conway/test_tick_vectors.py runs vibe's TICK
(``apply_tick``) on the first and compares with the second.

Usage (needs a pinned oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.tick_vectors --freeze   # record every case
    python -m vibe.tools.oracle.tick_vectors --check    # recompute, compare bytes
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys

from vibe.tools.oracle.epoch_boundary_vectors import CHAIN, LEDGER, REPO, _compute

VECTORS = LEDGER / "tick"
META = VECTORS / "meta.json"

#: ``(fixture case, mutation or None, slot)``.
_TICKS: tuple[tuple[str, str | None, int], ...] = (
    ("devnet-conway", None, 1350),
    ("devnet-conway", None, 1400),
    ("devnet-conway", None, 1900),
    ("devnet-conway", None, 1401),
    ("devnet-conway", None, 1450),
    ("devnet-conway", None, 1499),
    ("chain-e1", "potential", 874),
    ("chain-e1", "potential", 1000),
    ("chain-e1", "potential-none", 874),
    ("chain-e1", "gendelegs", 880),
    ("chain-e1", "gendelegs", 900),
    ("chain-e1", "gendelegs", 1000),
    ("chain-e1", None, 901),
    ("chain-e1", None, 950),
    ("chain-e1", None, 999),
    ("devnet-conway", "prev-pparams", 1401),
    ("devnet-conway", "prev-pparams", 1900),
    ("devnet-conway", "cur-pparams", 1401),
)


def _cases() -> list[dict[str, object]]:
    devnet = json.loads((LEDGER / "devnet-conway/chain.json").read_text())
    chain = json.loads((CHAIN / "chain.json").read_text())
    e1 = next(c for c in chain["cases"] if c["epoch"] == 1)
    base = {
        "devnet-conway": {
            "fixture": "devnet-conway",
            "snapshot": devnet["snapshot"],
            "tip_slot": devnet["tip_slot"],
        },
        "chain-e1": {
            "fixture": "epoch-boundary/chain",
            "snapshot": e1["snapshot"],
            "tip_slot": e1["tip_slot"],
        },
    }
    out: list[dict[str, object]] = []
    for src, mutation, slot in _TICKS:
        name = f"{src}-{mutation}-t{slot}" if mutation else f"{src}-t{slot}"
        case: dict[str, object] = {"name": name, **base[src], "tick_slot": slot}
        if mutation:
            case["mutation"] = mutation
        out.append(case)
    return out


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
