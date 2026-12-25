"""Freeze Haskell's ``hardForkSummary`` of real ledger snapshots (plan module m7.3.12).

The ledger oracle's ``summary`` op answers ``encode (mkInterpreter
(hardForkSummary (configLedger cfg) st))`` for a state it loaded with
``load_snapshot``: ``hardForkSummary`` of the hard fork block is
``reconstructSummaryLedger`` of the ledger config and the telescope
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Ledger.hs:326-331),
and the ``Serialise`` encoding of ``Interpreter`` is the CBOR list of era
summaries (HardFork/History/Qry.hs:558-564, History/Summary.hs:573-632), the
bytes a LocalStateQuery ``GetInterpreter`` answer carries
(HardFork/Combinator/Ledger/Query.hs:577-581).

Cases:

* ``devnet``: the two db-analyser 11.2.4 V2 snapshots of the Conway devnet
  (``tests/conformance/vectors/ledger/devnet-conway*/snapshot``) with their own
  node configuration;
* ``devnet-dijkstra-at-<e>``: the first snapshot with its configuration plus
  ``TestDijkstraHardForkAtEpoch: e``. The trigger out of Conway is then
  ``CardanoTriggerHardForkAtEpoch e`` (cardano-node
  ``Cardano/Node/Protocol/Cardano.hs:256-260``; db-analyser builds it the same
  way, ``unstable-cardano-tools/Cardano/Tools/Config.hs:248-287``), so
  ``singleEraTransition`` reports the transition and the summary gains a
  Dijkstra era summary (with its Peras round length). ``e`` = 2 is the epoch
  the tip is in, 3 and 5 are inside and past the safe zone, 1000 is far away.
* ``preview-<slot>``, only when ``--preview-state`` names a preview LedgerDB V2
  ``state`` file: the snapshot is offered to the oracle with its ``state``
  byte for byte, an empty ``tables`` file (``[{}]``,
  ``valuesMKDecoder``, Ouroboros/Consensus/Ledger/Tables.hs:286-292; the
  summary reads no tables) and a ``meta`` whose checksum is ``crcOfConcat``
  of the two files (Ouroboros/Consensus/Util/CRC.hs:20-27). The preview state
  on the local machine was written before cardano-node 10.7 (no
  ``tablesCodecVersion``, ``tables/tvar``, pre-ledger-core-1.23 pool state);
  11.2.4 rejects it, and the row records Haskell's ``DecoderError``. The
  offline test checks that vibe rejects the same file at the same byte for
  the same reason.

Usage (needs the pinned oracle image)::

    python -m vibe.tools.oracle.hfc_summary_vectors [--preview-state PATH]          # write
    python -m vibe.tools.oracle.hfc_summary_vectors --check [--preview-state PATH]  # compare
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import zlib
from pathlib import Path

from vibe.cardano.storage.ledger_db.snapshots import crc_of_concat
from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    LedgerOracleError,
    SubprocessLedgerOracle,
    require_freezable,
)

REPO = Path(__file__).resolve().parents[6]
VECTORS = REPO / "tests/conformance/vectors"
OUT_DIR = VECTORS / "consensus/hfc-summary"
OUT = OUT_DIR / "summary.oracle.jsonl"
META = OUT_DIR / "summary.oracle.meta.json"

DEVNET = "ledger/devnet-conway"
DEVNET_N2C = "ledger/devnet-conway-n2c"

CASES: tuple[dict, ...] = (
    {"name": "devnet-1349", "snapshot": f"{DEVNET}/snapshot/1349_db-analyser", "env": DEVNET},
    {
        "name": "devnet-n2c-1358",
        "snapshot": f"{DEVNET_N2C}/snapshot/1358_db-analyser",
        "env": DEVNET_N2C,
    },
    *(
        {
            "name": f"devnet-1349-dijkstra-at-{e}",
            "snapshot": f"{DEVNET}/snapshot/1349_db-analyser",
            "env": DEVNET,
            "test_dijkstra_hard_fork_at_epoch": e,
        }
        for e in (2, 3, 5, 1000)
    ),
)
"""The devnet cases; paths are relative to ``tests/conformance/vectors``."""

_CONWAY_LINE = '"TestConwayHardForkAtEpoch": 0,'


def case_config(case: dict, work: Path) -> Path:
    """The node configuration of ``case``: the env's own, or a copy with a Dijkstra epoch.

    The copy keeps the genesis files next to the configuration (they are
    resolved relative to it) and adds one ``TestDijkstraHardForkAtEpoch``
    line after ``TestConwayHardForkAtEpoch``.
    """
    env = VECTORS / case["env"] / "env"
    epoch = case.get("test_dijkstra_hard_fork_at_epoch")
    if epoch is None:
        return env / "configuration.yaml"
    d = work / case["name"]
    shutil.copytree(env, d)
    cfg = d / "configuration.yaml"
    text = cfg.read_text()
    if text.count(_CONWAY_LINE) != 1:
        raise ValueError(f"{cfg}: expected one {_CONWAY_LINE!r} line")
    indent = text.split(_CONWAY_LINE, 1)[0].rsplit("\n", 1)[1]
    cfg.write_text(
        text.replace(
            _CONWAY_LINE, f'{_CONWAY_LINE}\n{indent}"TestDijkstraHardForkAtEpoch": {epoch},'
        )
    )
    return cfg


def offered_snapshot(state: Path, work: Path) -> Path:
    """A V2 snapshot directory around ``state`` that 11.2.4's loader can open.

    ``state`` is copied byte for byte; ``tables`` is the empty table ``[{}]``;
    ``meta`` is ``{"backend": "utxohd-mem", "checksum": crcOfConcat,
    "tablesCodecVersion": 1}`` (Storage/LedgerDB/Snapshots.hs:212-249).
    """
    slot = state.parent.name.split("_", 1)[0]
    d = work / f"{slot}_preview"
    d.mkdir(parents=True)
    data = state.read_bytes()
    tables = bytes([0x81, 0xA0])
    (d / "state").write_bytes(data)
    (d / "tables").write_bytes(tables)
    crc = crc_of_concat(zlib.crc32(data), zlib.crc32(tables))
    (d / "meta").write_text(
        json.dumps({"backend": "utxohd-mem", "checksum": crc, "tablesCodecVersion": 1})
    )
    return d


def run(image: str = DEFAULT_IMAGE, preview_state: Path | None = None) -> tuple[list[dict], str]:
    """Ask the oracle about every case; returns the rows and the image ID."""
    rows: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="vibe-hfc-summary-") as tmp:
        work = Path(tmp)
        configs = {c["name"]: case_config(c, work) for c in CASES}
        mounts = [str(work), str(VECTORS)]
        preview_dir = None
        if preview_state is not None:
            preview_dir = offered_snapshot(preview_state, work / "preview")
        with SubprocessLedgerOracle(image=image, mounts=mounts) as o:
            iid = o.image_id
            for c in CASES:
                sid = o.load_snapshot(str(VECTORS / c["snapshot"]), str(configs[c["name"]]))
                rows.append(
                    {
                        **c,
                        "accepted": True,
                        "interpreter_cbor": o.summary(sid).hex(),
                        "error_text": None,
                    }
                )
                o.drop_state(sid)
            if preview_dir is not None and preview_state is not None:
                config = REPO / "infra/preview-deploy/haskell-preview/config/config.json"
                row: dict = {
                    "name": f"preview-{preview_dir.name.split('_', 1)[0]}",
                    "source_state_sha256": hashlib.sha256(preview_state.read_bytes()).hexdigest(),
                    "config": str(config.relative_to(REPO)),
                }
                try:
                    with SubprocessLedgerOracle(
                        image=image, mounts=[str(work), str(config.parent)]
                    ) as p:
                        sid = p.load_snapshot(str(preview_dir), str(config))
                        row.update(
                            accepted=True, interpreter_cbor=p.summary(sid).hex(), error_text=None
                        )
                except LedgerOracleError as e:
                    row.update(accepted=False, interpreter_cbor=None, error_text=str(e))
                rows.append(row)
    assert iid is not None
    return rows, iid


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--check", action="store_true", help="compare the frozen vectors with the oracle"
    )
    ap.add_argument("--image", default=DEFAULT_IMAGE)
    ap.add_argument(
        "--preview-state",
        type=Path,
        help="a preview LedgerDB V2 snapshot's state file (not in the repository)",
    )
    args = ap.parse_args(argv)
    rows, iid = run(args.image, args.preview_state)
    if args.check:
        frozen = [json.loads(line) for line in OUT.read_text().splitlines()]
        if args.preview_state is None:
            frozen = [r for r in frozen if not r["name"].startswith("preview-")]
        if frozen != rows:
            print("hfc summary vectors differ from the oracle", file=sys.stderr)
            return 1
        print(f"{len(rows)} vectors agree with the oracle ({iid})")
        return 0
    require_freezable(iid)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    META.write_text(
        json.dumps(
            {
                "oracle": {"image_id": iid, "target": "cardano-node 11.2.4", "op": "summary"},
                "cases": len(rows),
                "generator": "python -m vibe.tools.oracle.hfc_summary_vectors",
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
