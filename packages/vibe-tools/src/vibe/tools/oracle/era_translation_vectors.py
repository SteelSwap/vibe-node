"""Freeze Haskell's era translations of the consensus golden states (plan module m7.3.15).

Two ledger-oracle ops (infra/ledger-oracle/README.md, "Era translation"),
both running the Cardano ``CanHardFork`` instance's ``hardForkEraTranslation``
(``Ouroboros/Consensus/Cardano/CanHardFork.hs:139-174``):

* ``translate_era``: ``translateLedgerStateWith`` of the boundary out of the
  state's era, on every golden ``LedgerState_{Shelley,Allegra,Mary,Alonzo,Babbage}``
  at epoch ``nesEL + 1`` (the epoch the HFC translates at: the first epoch of
  the next era);
* ``translate_chain_dep_state``: ``translateWith`` of ``translateChainDepState``
  on every golden ``ChainDepState_{Byron,Shelley,Allegra,Mary,Alonzo,Babbage}``
  (no chain-dependent translation reads the epoch; 0 is sent).

The golden files are ``vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk/``;
the configuration is the Conway devnet's
(``tests/conformance/vectors/ledger/devnet-conway/env/configuration.yaml``),
whose genesis files give the translation contexts. Byron's ledger state
(a non-empty Byron UTxO, m7.4.27) and Conway→Dijkstra (decision D1) are not
asked: the README's "Inputs that cannot be checked with these ops".

Usage (needs a pinned oracle image with both ops)::

    python -m vibe.tools.oracle.era_translation_vectors          # write
    python -m vibe.tools.oracle.era_translation_vectors --check  # compare
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
DISK = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
ENV = REPO / "tests/conformance/vectors/ledger/devnet-conway/env"
CONFIG = ENV / "configuration.yaml"
OUT_DIR = REPO / "tests/conformance/vectors/consensus/era-translation"
OUT = OUT_DIR / "vectors.json"

LEDGER_ERAS = ("Shelley", "Allegra", "Mary", "Alonzo", "Babbage")
CHAIN_DEP_ERAS = ("Byron", "Shelley", "Allegra", "Mary", "Alonzo", "Babbage")
OPS = ("translate_era", "translate_chain_dep_state")


def _ledger_epoch(data: bytes) -> int:
    """``nesEL + 1`` of a golden ``LedgerState_<Era>`` (decoded by vibe only to pick the input)."""
    from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd

    st = sd.decode_disk_ledger_state(data).current.current_state
    return int(st.shelley_ledger_state.nes_el) + 1


def _ask(o: SubprocessLedgerOracle, op: str, golden: str, epoch: int) -> dict:
    data = (DISK / golden).read_bytes()
    answer = o.request({"op": op, "config": str(CONFIG), "cbor": data.hex(), "epoch": epoch})
    if not answer.get("ok"):
        raise RuntimeError(f"{op} {golden}: {answer.get('error_text')}")
    return {
        "op": op,
        "golden": golden,
        "epoch": epoch,
        **{k: v for k, v in answer.items() if k not in ("id", "ok")},
    }


def run(image: str = DEFAULT_IMAGE) -> tuple[list[dict], str]:
    """Ask the oracle for every golden state; returns the rows and the image ID."""
    rows: list[dict] = []
    with SubprocessLedgerOracle(image=image, mounts=[str(ENV)]) as o:
        iid = o.image_id
        for era in LEDGER_ERAS:
            golden = f"LedgerState_{era}"
            rows.append(
                _ask(o, "translate_era", golden, _ledger_epoch((DISK / golden).read_bytes()))
            )
        for era in CHAIN_DEP_ERAS:
            rows.append(_ask(o, "translate_chain_dep_state", f"ChainDepState_{era}", 0))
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
        if not OUT.exists():
            print(f"{OUT} is not frozen", file=sys.stderr)
            return 1
        frozen = json.loads(OUT.read_text())["rows"]
        if frozen != rows:
            print("era translation vectors differ from the oracle", file=sys.stderr)
            return 1
        print(f"{len(rows)} vectors agree with the oracle ({iid})")
        return 0
    require_freezable(iid)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(
            {
                "oracle": {
                    "image_id": iid,
                    "target": "cardano-node 11.2.4",
                    "ops": list(OPS),
                },
                "config": str(CONFIG.relative_to(REPO)),
                "golden_dir": str(DISK.relative_to(REPO)),
                "generator": "python -m vibe.tools.oracle.era_translation_vectors",
                "rows": rows,
            },
            indent=1,
            sort_keys=True,
        )
        + "\n"
    )
    print(f"wrote {len(rows)} vectors with {iid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
