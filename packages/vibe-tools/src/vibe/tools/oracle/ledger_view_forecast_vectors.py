"""Freeze Haskell's ledger-view forecast of real ledger snapshots (plan module m7.3.11a).

Two ledger-oracle ops (infra/ledger-oracle/README.md, "Ledger view and
forecast"), neither in a pinned image yet (image queue: 5.7, 3.8a, then 3.11):

* ``ledger_view_forecast``: ``ledgerViewForecastAt (configLedger cfg) st`` of
  a state loaded with ``load_snapshot``, then ``forecastFor`` at each slot of
  ``SLOTS`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Ledger.hs:475-520,
  per era vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/SupportsProtocol.hs:100-127):
  the ledger view, or Haskell's ``OutsideForecastRange``;
* ``protocol_ledger_view``: ``protocolLedgerView (configLedger cfg)`` of the
  same state ticked by the oracle's ``tick`` op to each slot of ``TICKS``
  (HardFork/Combinator/Ledger.hs:450-473, SupportsProtocol.hs:86-98).

Slots, for the snapshot at 1349 (epoch 2 = slots 1000-1499, stability window
300): the tip, the next slot, the epoch boundary 1500 (the future branch
crosses NEWEPOCH: plan module 3.11b), the last slot in range (1649), the
bound and the slots after it. For the 1358 snapshot the same offsets.

Usage (needs a pinned oracle image with both ops)::

    python -m vibe.tools.oracle.ledger_view_forecast_vectors          # write
    python -m vibe.tools.oracle.ledger_view_forecast_vectors --check  # compare
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
VECTORS = REPO / "tests/conformance/vectors"
OUT_DIR = VECTORS / "consensus/ledger-view-forecast"
OUT = OUT_DIR / "forecast.oracle.jsonl"
META = OUT_DIR / "forecast.oracle.meta.json"

CASES: tuple[dict, ...] = (
    {
        "name": "devnet-1349",
        "snapshot": "ledger/devnet-conway/snapshot/1349_db-analyser",
        "env": "ledger/devnet-conway",
        "tip": 1349,
    },
    {
        "name": "devnet-n2c-1358",
        "snapshot": "ledger/devnet-conway-n2c/snapshot/1358_db-analyser",
        "env": "ledger/devnet-conway-n2c",
        "tip": 1358,
    },
)
"""Paths are relative to ``tests/conformance/vectors``."""

WINDOW = 300  # the devnet's stability window (Haskell's summary safe zone)


def slots(tip: int) -> list[int]:
    """The ``forecastFor`` slots of a case."""
    bound = tip + 1 + WINDOW
    return [tip, tip + 1, 1500, bound - 1, bound, bound + 1, bound + 500]


def ticks(tip: int) -> list[int]:
    """The ``tick`` slots whose ``protocolLedgerView`` is asked for."""
    return [tip + 1, 1499, 1500]


def run(image: str = DEFAULT_IMAGE) -> tuple[list[dict], str]:
    """Ask the oracle about every case; returns the rows and the image ID."""
    rows: list[dict] = []
    with SubprocessLedgerOracle(image=image, mounts=[str(VECTORS)]) as o:
        iid = o.image_id
        for c in CASES:
            config = VECTORS / c["env"] / "env/configuration.yaml"
            sid = o.load_snapshot(str(VECTORS / c["snapshot"]), str(config))
            answer = o.request(
                {"op": "ledger_view_forecast", "state": int(sid), "slots": slots(c["tip"])}
            )
            if not answer.get("ok"):
                raise RuntimeError(f"ledger_view_forecast: {answer.get('error_text')}")
            protocol_views = []
            for s in ticks(c["tip"]):
                tid = o.tick(sid, s)
                pv = o.request({"op": "protocol_ledger_view", "state": int(tid)})
                if not pv.get("ok"):
                    raise RuntimeError(f"protocol_ledger_view: {pv.get('error_text')}")
                protocol_views.append({k: v for k, v in pv.items() if k not in ("id", "ok")})
                o.drop_state(tid)
            o.drop_state(sid)
            rows.append(
                {
                    **c,
                    "forecast_at": answer["forecast_at"],
                    "views": answer["views"],
                    "protocol_ledger_views": protocol_views,
                }
            )
    assert iid is not None
    return rows, iid


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--check", action="store_true", help="compare the frozen vectors with the oracle"
    )
    ap.add_argument("--image", default=DEFAULT_IMAGE)
    args = ap.parse_args(argv)
    rows, iid = run(args.image)
    if args.check:
        frozen = [json.loads(line) for line in OUT.read_text().splitlines()]
        if frozen != rows:
            print("ledger view forecast vectors differ from the oracle", file=sys.stderr)
            return 1
        print(f"{len(rows)} vectors agree with the oracle ({iid})")
        return 0
    require_freezable(iid)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    META.write_text(
        json.dumps(
            {
                "oracle": {
                    "image_id": iid,
                    "target": "cardano-node 11.2.4",
                    "ops": ["ledger_view_forecast", "protocol_ledger_view"],
                },
                "cases": len(rows),
                "generator": "python -m vibe.tools.oracle.ledger_view_forecast_vectors",
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    print(f"wrote {len(rows)} vectors with {iid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
