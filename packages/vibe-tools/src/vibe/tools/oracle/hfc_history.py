"""Freeze Haskell's hard-fork history answers as JSONL vectors (m7.3.4).

Plan module 3.4 ports ``Ouroboros.Consensus.HardFork.History`` to
``vibe.cardano.consensus.hardfork.history``. The port is checked against
what Haskell itself answers, not against Python ports of Haskell's test
models. The ``hfc-history`` image (``infra/ledger-oracle``, ``--target
hfc-history``, README.md "HFC history vectors") links the
ouroboros-consensus 5.5.0.0 library and compiles its own
``Test.Consensus.HardFork.Infra`` generators unchanged. This module runs it
with fixed seeds and writes five files under
``tests/conformance/vectors/consensus/hfc-history/``, each with a
``.meta.json``:

* ``summary``: ``genSummary`` summaries (the generator of Haskell's Summary
  property tests), their bytes, ``invariantSummary`` and the answer of every
  query (``slotToEpoch``, ``slotToEpoch'``, ``slotToWallclock``,
  ``slotToSlotLength``, ``slotToGenesisWindow``, ``epochToSlot``,
  ``epochToSlot'``, ``epochToSize``, ``wallclockToSlot`` and the
  ``summaryToEpochInfo`` functions) at every slot and epoch up to two past
  the horizon and at bound and random times;
* ``summarize``: ``summarize`` of a ``genShape`` shape (the generator of the
  History property tests), transitions and a ledger tip, then the same
  queries;
* ``invariant``: ``genSummary`` summaries with one field moved, and
  ``invariantSummary``'s verdict;
* ``network``: mainnet- and preprod-shaped Byron..Conway summaries and a
  devnet-shaped one (every era starting at epoch 0), as ``summarize`` builds
  them from fixed transitions and tips;
* ``codec``: Haskell's decoder verdict and re-encoding of hand-written CBOR
  for ``Bound``, ``SafeZone``, ``EraParams``, ``EraEnd``, ``EraSummary`` and
  ``Summary``.

The replay is
``tests/conformance/consensus/test_hfc_history_replay.py``;
``tests/conformance/consensus/test_hfc_history_vectors.py`` checks that the
files agree with their meta and the vendored Haskell sources.

Usage (needs the pinned ``vibe-node/hfc-history:11.2.4`` image)::

    python -m vibe.tools.oracle.hfc_history           # write the vectors
    python -m vibe.tools.oracle.hfc_history --check   # regenerate, compare bytes
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.tools.oracle.ledger import image_id
from vibe.tools.oracle.toolbox import ImagePin

__all__ = [
    "CONSENSUS_COMMIT",
    "DEFAULT_IMAGE",
    "FIELDS",
    "HASKELL_MODULES",
    "INFRA_TEST",
    "INFRA_TEST_SHA256",
    "JSON_FORM",
    "OUT_DIR",
    "PINNED_IMAGES",
    "SPECS",
    "Spec",
    "coverage",
    "is_pinned",
    "load",
    "meta_for",
]

REPO = Path(__file__).resolve().parents[6]
OUT_DIR = REPO / "tests/conformance/vectors/consensus/hfc-history"
DEFAULT_IMAGE = "vibe-node/hfc-history:11.2.4"
ALLOW_UNPINNED_ENV = "VIBE_HFC_HISTORY_ALLOW_UNPINNED"

PINNED_IMAGES: tuple[ImagePin, ...] = (
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:e1e9019370ac509e21bdd3f61816b0e0a1055b7ac5be595489397a313ef69587",
        config_digest="sha256:594ef607e04e9d0ccb2242888826ef36dadda4a33bfe173ffbeeb781b47a901b",
    ),
)
"""Reproducible builds of ``infra/ledger-oracle --target hfc-history``.

``manifest_digest`` is the image ID under Docker's containerd image store,
``config_digest`` under the classic store. README.md, "HFC history vectors",
records the same IDs and the build command.
"""

#: ouroboros-consensus commit of the 5.5.0.0 release (vendor/pins.toml).
CONSENSUS_COMMIT = "88ae3dbc203891130b77247d9efd0f5606da1533"
#: Haskell's test generators the exporter compiles (path in the repo and in
#: the 5.5.0.0 tarball, under ``ouroboros-consensus/``).
INFRA_TEST = "ouroboros-consensus/test/consensus-test/Test/Consensus/HardFork/Infra.hs"
#: Checked by the Dockerfile against the tarball and by the loader test
#: against vendor/ouroboros-consensus.
INFRA_TEST_SHA256 = "51924c36a4a5a2ef5681768b5b33d917f7eae48e33a221703522140ab37b3785"
_HISTORY = "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/History"
#: The library modules whose functions answer, with their SHA-256 at the pin.
HASKELL_MODULES: dict[str, str] = {
    f"{_HISTORY}/EraParams.hs": "6c4037d90f1c34cdfd1f2db4533010553842b7d2782a3db332f52c50410916f6",
    f"{_HISTORY}/Summary.hs": "be5f9f578d5889de5c0bdf1c0a40f8737e0772ff802b273d286790581be16af4",
    f"{_HISTORY}/Qry.hs": "3e0ffe6b3ea1f3fa6fff47f6c8f355496fc002c6bd2a39792a7510f1f43575b7",
    f"{_HISTORY}/EpochInfo.hs": "b9837a8541403a7b0de9afab55a9461f850ac67602653f1a010573e99cb030e6",
}

_QUERIES = (
    f"runQueryEraIndexed ({_HISTORY}/Qry.hs:496-532), evalExprInEra (Qry.hs:263-445), "
    "the queries of Qry.hs:606-667 and slotToGenesisWindow (Qry.hs:813), "
    f"summaryToEpochInfo ({_HISTORY}/EpochInfo.hs:22)"
)


@dataclass(frozen=True, slots=True)
class Spec:
    """One vector file: which exporter command, which seeds, which Haskell code."""

    name: str
    command: tuple[str, ...]
    count: int
    function: str
    generator: str
    seed0: int | None = None
    sizes: int | None = None

    def argv(self) -> tuple[str, ...]:
        if self.seed0 is None:
            return self.command
        return (*self.command, str(self.seed0), str(self.count), str(self.sizes))


SPECS: tuple[Spec, ...] = (
    Spec(
        name="summary",
        command=("summary",),
        seed0=507_000_000,
        count=300,
        sizes=100,
        function=(
            f"Serialise (Summary xs) ({_HISTORY}/Summary.hs:573-679), invariantSummary "
            f"(Summary.hs:487), {_QUERIES}"
        ),
        generator=f"chooseEras and genSummary ({INFRA_TEST}:61,168)",
    ),
    Spec(
        name="summarize",
        command=("summarize",),
        seed0=507_100_000,
        count=200,
        sizes=100,
        function=(
            f"summarize ({_HISTORY}/Summary.hs:400-458), mkUpperBound (Summary.hs:126), "
            f"slotToEpochBound (Summary.hs:164), Serialise EraParams "
            f"({_HISTORY}/EraParams.hs:216-279), {_QUERIES}"
        ),
        generator=(
            f"chooseEras and genShape ({INFRA_TEST}:61,154); hfc-history summarizeCase "
            "(infra/ledger-oracle/hfc-history/app/Main.hs): transitions for the first k "
            "eras, k in 0..n-1, at strictly increasing epochs 1..10 apart; ledger tip "
            "Origin in a fifth of the cases, else a slot in 0..200"
        ),
    ),
    Spec(
        name="invariant",
        command=("invariant",),
        seed0=507_200_000,
        count=600,
        sizes=100,
        function=f"invariantSummary ({_HISTORY}/Summary.hs:487-567)",
        generator=(
            f"chooseEras and genSummary ({INFRA_TEST}:61,168); hfc-history invariantCase "
            "(infra/ledger-oracle/hfc-history/app/Main.hs): one era's start or end "
            "time/slot/epoch or epoch size moved by -10, -2, -1, 1, 2 or 10 (Word64 "
            "wrapping), or its end made unbounded or equal to its start"
        ),
    ),
    Spec(
        name="network",
        command=("network",),
        count=6,
        function=f"summarize ({_HISTORY}/Summary.hs:400-458), {_QUERIES}",
        generator=(
            "hfc-history networkCases (infra/ledger-oracle/hfc-history/app/Main.hs): "
            "Byron (k = 2160: epoch 21600 slots of 20 s, safe zone and genesis window "
            "4320) and Shelley-based (epoch 432000 slots of 1 s, 129600) era parameters "
            "with mainnet transitions [208,236,251,290,365,507] at tip 175000000, "
            "preprod transitions [4,5,6,7,12,163] at tips 115000000, 80000 (no "
            "transition known) and 85000 (Shelley only); a devnet shape (Byron epoch "
            "100 of 20 s, Shelley-based epoch 500 of 100 ms) with every era at epoch 0, "
            "at tip 1234 and at Origin; slots and epochs around every bound and the "
            "horizon, times at -0.5 s, -1 ps, 0, +1 ps, +0.5 s and +19.5 s of them"
        ),
    ),
    Spec(
        name="codec",
        command=("codec",),
        count=77,
        function=(
            f"the Serialise instances of Bound, EraEnd, EraSummary, Summary xs "
            f"({_HISTORY}/Summary.hs:573-679), SafeZone and EraParams "
            f"({_HISTORY}/EraParams.hs:216-279), run by cborg's deserialiseFromBytes "
            "and by serialise's deserialiseOrFail"
        ),
        generator=(
            "hfc-history codecCases (infra/ledger-oracle/hfc-history/app/Main.hs): "
            "hand-written CBOR inputs, valid and malformed (wrong lengths, indefinite "
            "lists, wrong tags, legacy SafeBeforeEpoch, bignums, trailing bytes)"
        ),
    ),
)

_QUERY_FORM = {
    "slots": (
        "[[slot, slotToEpoch -> [era, [epoch, slot_in_epoch, slots_left]], "
        "slotToEpoch' -> [era, [epoch, slot_in_epoch]], slotToWallclock -> [era, "
        "[time_ps, slot_length_ps]], slotToSlotLength -> [era, slot_length_ps], "
        "slotToGenesisWindow -> [era, window], epochInfoEpoch, "
        "epochInfoSlotToRelativeTime (ps), epochInfoSlotLength (ps)]]"
    ),
    "epochs": (
        "[[epoch, epochToSlot -> [era, [first_slot, epoch_size]], epochToSlot' -> "
        "[era, first_slot], epochToSize -> [era, epoch_size], epochInfoFirst, "
        "epochInfoSize]]"
    ),
    "times": "[[time_ps, wallclockToSlot -> [era, [slot, time_in_slot_ps, time_left_ps]]]]",
}

#: The JSON form, repeated in every meta file (README.md, "HFC history vectors").
JSON_FORM = {
    "bytes": "lowercase hex of the Serialise encoding",
    "time": "RelativeTime / NominalDiffTime / SlotLength as an integer of picoseconds",
    "answer": (
        "null when Haskell raised PastHorizonException, else [era index, value] for "
        "runQueryEraIndexed (era 0 = the first era of the summary) or the plain value "
        "for the EpochInfo functions"
    ),
    "invariant": "null when invariantSummary succeeded, else Haskell's message",
}

FIELDS: dict[str, dict[str, str]] = {
    "summary": {
        "seed": "int",
        "size": "int",
        "n_eras": "int: the length of the type-level era list",
        "summary": "bytes",
        "invariant": "invariant",
        **_QUERY_FORM,
    },
    "summarize": {
        "seed": "int",
        "size": "int",
        "shape": "[bytes]: the Shape's EraParams",
        "transitions": "[epoch]: the Transitions, oldest first",
        "ledger_tip": "null (Origin) or slot",
        "n_eras": "int",
        "summary": "bytes: summarize ledger_tip shape transitions",
        "invariant": "invariant",
        **_QUERY_FORM,
    },
    "invariant": {
        "seed": "int",
        "size": "int",
        "n_eras": "int",
        "era": "int: the era moved",
        "mutation": "str: the field moved",
        "delta": "int: by how much (unused for end_unbounded and zero_length)",
        "summary": "bytes: the moved summary",
        "invariant": "invariant",
    },
    "network": {
        "name": "str",
        "shape": "[bytes]",
        "transitions": "[epoch]",
        "ledger_tip": "null (Origin) or slot",
        "n_eras": "int",
        "summary": "bytes",
        "invariant": "invariant",
        **_QUERY_FORM,
    },
    "codec": {
        "type": "str: bound, safe_zone, era_params, era_end, era_summary or summary_N",
        "input": "bytes",
        "ok": "bool: the decoder succeeded",
        "reencode": "null or bytes: the decoded value's encoding",
        "leftover": "null or bytes: the bytes after the decoded value",
        "whole_ok": "bool: deserialiseOrFail on the whole input succeeded",
    },
}


def is_pinned(iid: str | None) -> bool:
    """True if ``iid`` is one of :data:`PINNED_IMAGES` (either store's ID)."""
    return iid is not None and any(
        iid in (p.manifest_digest, p.config_digest) for p in PINNED_IMAGES
    )


def _docker(iid: str, *args: str) -> bytes:
    proc = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", iid, *args],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"hfc-history {' '.join(args)} failed: {proc.stderr.decode()}")
    return proc.stdout


# --------------------------------------------------------------------------
# Coverage (also recomputed by the loader test)
# --------------------------------------------------------------------------


def _cov_queries(cases: list[dict[str, Any]]) -> dict[str, Any]:
    def rows(key: str) -> list[list[Any]]:
        return [r for c in cases for r in c[key]]

    slots, epochs, times = rows("slots"), rows("epochs"), rows("times")
    eras = Counter(c["n_eras"] for c in cases)
    return {
        "cases": len(cases),
        "n_eras": {str(k): v for k, v in sorted(eras.items())},
        "invariant_fails": sum(c["invariant"] is not None for c in cases),
        "slot_queries": len(slots),
        "slot_past_horizon": sum(r[1] is None for r in slots),
        "slot_answered_by_later_era": sum(r[1] is not None and r[1][0] > 0 for r in slots),
        "epoch_queries": len(epochs),
        "epoch_past_horizon": sum(r[1] is None for r in epochs),
        "time_queries": len(times),
        "time_past_horizon": sum(r[1] is None for r in times),
    }


def _cov_summarize(cases: list[dict[str, Any]]) -> dict[str, Any]:
    known = Counter(len(c["transitions"]) for c in cases)
    return {
        **_cov_queries(cases),
        "ledger_tip_origin": sum(c["ledger_tip"] is None for c in cases),
        "known_transitions": {str(k): v for k, v in sorted(known.items())},
    }


def _cov_invariant(cases: list[dict[str, Any]]) -> dict[str, Any]:
    by = Counter((c["mutation"], c["invariant"] is None) for c in cases)
    return {
        "cases": len(cases),
        "holds": sum(c["invariant"] is None for c in cases),
        "fails": sum(c["invariant"] is not None for c in cases),
        "by_mutation": {
            f"{m}:{'holds' if ok else 'fails'}": n for (m, ok), n in sorted(by.items())
        },
    }


def _cov_codec(cases: list[dict[str, Any]]) -> dict[str, Any]:
    by = Counter((c["type"], c["ok"]) for c in cases)
    return {
        "cases": len(cases),
        "ok": sum(c["ok"] for c in cases),
        "rejected": sum(not c["ok"] for c in cases),
        "reencode_differs": sum(c["ok"] and c["reencode"] != c["input"] for c in cases),
        "leftover": sum(bool(c["leftover"]) for c in cases),
        "whole_ok_with_leftover": sum(c["whole_ok"] and bool(c["leftover"]) for c in cases),
        "by_type": {f"{t}:{'ok' if ok else 'rejected'}": n for (t, ok), n in sorted(by.items())},
    }


_COVERAGE = {
    "summary": _cov_queries,
    "summarize": _cov_summarize,
    "invariant": _cov_invariant,
    "network": _cov_summarize,
    "codec": _cov_codec,
}


def coverage(name: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
    """The coverage summary the meta file of ``name`` records."""
    return _COVERAGE[name](cases)


def load(data: bytes) -> list[dict[str, Any]]:
    """The cases of one JSONL file, in order."""
    return [json.loads(line) for line in data.decode().splitlines()]


def meta_for(spec: Spec, data: bytes, iid: str, version: dict[str, Any]) -> dict[str, Any]:
    """The ``.meta.json`` of one vector file."""
    generation: dict[str, Any] = {"rule": "fixed inputs, in the exporter's order"}
    if spec.seed0 is not None:
        generation = {
            "seed0": spec.seed0,
            "count": spec.count,
            "sizes": spec.sizes,
            "rule": (
                "case i (line i, from 0): seed = seed0 + i, size = i mod sizes, "
                "case = unGen gen (mkQCGen seed) size"
            ),
        }
    return {
        "exporter": {
            "image": DEFAULT_IMAGE,
            "image_id": iid,
            "dockerfile": "infra/ledger-oracle/Dockerfile (--target hfc-history)",
            "compiler": version["compiler"],
            "packages": version["packages"],
            "freeze": "infra/ledger-oracle/cabal.project.freeze (cardano-node 11.2.4)",
            "command": list(spec.argv()),
        },
        "haskell": {
            "target": "cardano-node 11.2.4",
            "package": "ouroboros-consensus-5.5.0.0",
            "ouroboros_consensus_commit": CONSENSUS_COMMIT,
            "function": spec.function,
            "generator": spec.generator,
            "test_module": INFRA_TEST,
            "test_module_sha256": INFRA_TEST_SHA256,
            "library_modules": dict(HASKELL_MODULES),
        },
        "generation": generation,
        "cases": spec.count,
        "sha256": hashlib.sha256(data).hexdigest(),
        "coverage": coverage(spec.name, load(data)),
        "json_form": JSON_FORM,
        "fields": FIELDS[spec.name],
        "replay": (
            "tests/conformance/consensus/test_hfc_history_replay.py replays "
            "every case against vibe.cardano.consensus.hardfork.history"
        ),
        "regenerate": "python -m vibe.tools.oracle.hfc_history",
    }


def _paths(spec: Spec) -> tuple[Path, Path]:
    return OUT_DIR / f"{spec.name}.jsonl", OUT_DIR / f"{spec.name}.meta.json"


def _dump(meta: dict[str, Any]) -> str:
    return json.dumps(meta, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="regenerate and compare with the files")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    args = p.parse_args(argv)

    iid = image_id(args.image)
    if iid is None:
        print(f"{args.image} is not built (infra/ledger-oracle/README.md)", file=sys.stderr)
        return 2
    pinned = is_pinned(iid)
    if not pinned and os.environ.get(ALLOW_UNPINNED_ENV) != "1":
        print(f"{args.image} is {iid}, not a pinned build; nothing is run", file=sys.stderr)
        return 2
    version = json.loads(_docker(iid, "version", "--json"))
    status = 0
    for spec in SPECS:
        data = _docker(iid, *spec.argv())
        n = len(data.splitlines())
        if n != spec.count:
            print(f"{spec.name}: {n} cases, expected {spec.count}", file=sys.stderr)
            return 1
        meta = _dump(meta_for(spec, data, iid, version))
        jsonl, meta_path = _paths(spec)
        if args.check:
            same = jsonl.read_bytes() == data and meta_path.read_text() == meta
            print(f"{spec.name}: {spec.count} cases; " + ("identical" if same else "DIFFERENT"))
            status |= 0 if same else 1
            continue
        if not pinned:
            print(f"{spec.name}: unpinned image, not written", file=sys.stderr)
            status = 2
            continue
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        jsonl.write_bytes(data)
        meta_path.write_text(meta)
        print(f"{spec.name}: {spec.count} cases written to {jsonl.relative_to(REPO)}")
    return status


if __name__ == "__main__":
    sys.exit(main())
