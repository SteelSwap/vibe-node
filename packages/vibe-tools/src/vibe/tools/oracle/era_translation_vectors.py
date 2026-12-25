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

Two helpers check vibe against each ``translate_era`` answer beyond its bytes
(the E3 review's checks, VNODE-530): :func:`vibe_translation_diff` gives the
UTxO table diff vibe's translation implies, to compare with the answer's
``diff_inserts`` / ``diff_deletes``, and :func:`undecoded_terms` lists the
``UndecodedTerm`` values left in a translated state, which must be none (an
undecoded term would be written back at the source era's version).

Usage (needs a pinned oracle image with both ops)::

    python -m vibe.tools.oracle.era_translation_vectors          # write
    python -m vibe.tools.oracle.era_translation_vectors --check  # compare
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence, Set
from dataclasses import fields, is_dataclass
from pathlib import Path
from typing import Any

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


def _stash_size(stash: Any) -> int:
    """The number of outputs in Shelley's ``stashedAVVMAddresses`` (``()`` after Shelley)."""
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.core.state_codec import UndecodedTerm

    if stash is None:
        return 0
    if isinstance(stash, UTxO):
        return len(stash.un_utxo)
    if isinstance(stash, UndecodedTerm):
        import cbor2

        return len(cbor2.loads(bytes(stash.raw)))
    raise TypeError(f"stashedAVVMAddresses: {type(stash).__name__}")


def vibe_translation_diff(from_era: str, before: Any, after: Any) -> tuple[int, int]:
    """``(inserts, deletes)`` of the UTxO table diff of one ledger translation.

    Haskell's diffs (``Ouroboros/Consensus/Cardano/CanHardFork.hs`` at 88ae3dbc):

    * Byron→Shelley (``translateLedgerStateByronToShelleyWrapper``, :342-367):
      ``valuesAsDiffs . unstowLedgerTables`` of the translated state, an insert
      for every output of the translated ``utxosUtxo``: ``after``'s, whether it
      is still in the ``NewEpochState`` or already unstowed into
      ``shelley_ledger_tables`` (plan module 3.16 unstows it);
    * Shelley→Allegra (``translateLedgerStateShelleyToAllegraWrapper``, :481-545):
      ``avvmsAsDeletions``, a delete for every output of
      ``shelleyToAllegraAVVMsToDelete`` (``before``'s ``stashedAVVMAddresses``);
    * every other boundary (:560-711): ``noNewTickingDiffs``, no diff. vibe's
      translation must then leave the state's tables as they were.
    """
    if from_era == "byron":
        from vibe.cardano.consensus.ledger.tables import iter_tables

        nes = after.shelley_ledger_state
        in_state = len(nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo)
        tables = after.shelley_ledger_tables
        in_tables = 0 if tables is None else sum(1 for _ in iter_tables(tables))
        return in_state + in_tables, 0
    if from_era == "shelley":
        return 0, _stash_size(before.shelley_ledger_state.stashed_avvm_addresses)
    if after.shelley_ledger_tables is not before.shelley_ledger_tables:
        raise AssertionError(f"{from_era}: noNewTickingDiffs, but vibe changed the tables")
    return 0, 0


def _slots(cls: type) -> tuple[str, ...]:
    s = cls.__dict__.get("__slots__", ())
    return (s,) if isinstance(s, str) else tuple(s)


def undecoded_terms(value: Any, path: str = "state") -> list[tuple[str, Any]]:
    """Every ``UndecodedTerm`` reachable from ``value``, with the path to it.

    Walks dataclass fields, ``__slots__`` and ``__dict__`` attributes, mappings
    (keys and values; any ``Mapping``, so the ``MappingProxyType`` maps the
    ledger state holds are walked too) and sequences and sets; bytes, strings
    and numbers are leaves.
    """
    from vibe.cardano.ledger.core.state_codec import UndecodedTerm

    found: list[tuple[str, Any]] = []
    seen: set[int] = set()
    stack: list[tuple[str, Any]] = [(path, value)]
    while stack:
        p, x = stack.pop()
        if isinstance(x, (bytes, bytearray, memoryview, str, int, float, type(None))):
            continue
        if id(x) in seen:
            continue
        seen.add(id(x))
        if isinstance(x, UndecodedTerm):
            found.append((p, x))
        elif is_dataclass(x) and not isinstance(x, type):
            stack.extend((f"{p}.{f.name}", getattr(x, f.name)) for f in fields(x))
        elif isinstance(x, Mapping):
            for k, v in x.items():
                stack.extend(((f"{p}[key]", k), (f"{p}[{k!r}]", v)))
        elif isinstance(x, (Sequence, Set)):
            stack.extend((f"{p}[{i}]", v) for i, v in enumerate(x))
        elif not isinstance(x, type):
            slots = [s for c in type(x).__mro__ for s in _slots(c)]
            stack.extend((f"{p}.{s}", getattr(x, s)) for s in slots if hasattr(x, s))
            stack.extend((f"{p}.{k}", v) for k, v in getattr(x, "__dict__", {}).items())
    return sorted(found, key=lambda t: t[0])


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
