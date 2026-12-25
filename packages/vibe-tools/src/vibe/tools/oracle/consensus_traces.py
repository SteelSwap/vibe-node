"""Freeze Haskell's own Praos chain-order answers as JSONL vectors (m7.3.5).

Plan module 3.5 (``m7.3.5-praos-chain-order``, Plane VNODE-554): vibe's chain
order (:mod:`vibe.cardano.consensus.protocol.praos_common`,
:mod:`vibe.cardano.consensus.protocol.abstract`) is checked against what the
Haskell library answers, not against a Python port of it. The
``consensus-traces`` image (``infra/ledger-oracle``,
``--target consensus-traces``, README.md "Consensus traces") compiles
ouroboros-consensus 5.5.0.0's protocol-test module
``Test.Consensus.Protocol.Praos.SelectView`` unchanged, draws cases with its
``Arbitrary`` instances and fixed seeds, and prints what the library's
``preferCandidate`` (on ``SelectView`` and on ``PraosTiebreakerView``, the
latter being ``comparePraos``) and ``compare`` answer. This module runs it,
writes the files under ``tests/conformance/vectors/consensus/chain-order/``
with a ``.meta.json`` each, and summarises their coverage.

* ``select_view_any``: ours, cand and the flavor as Haskell's generator draws them;
* ``select_view_equal_block_no``: cand redrawn until it has ours's block number;
* ``select_view_equal_slot``: also the same slot;
* ``select_view_equal_issuer_and_slot``: also the same issuer (the issue-number rule);
* ``named``: fixed cases built from constructors, under three flavors: the
  non-transitivity example of ``Praos/Common.hs:213-228``, the devnet fork
  scenarios (tips 2 and 10 slots apart, the same slot with ``issueNo + 1``),
  the edges of the 5-slot window and byte-order VRF cases;
* ``era_flavors``: ``shelleyVRFTiebreakerFlavor (mkShelleyBlockConfig ...)``
  for every Shelley-based era.

The replay against vibe is
``tests/conformance/consensus/test_chain_order_vectors.py``; it needs no
Docker.

Usage (needs the pinned ``vibe-node/consensus-traces:11.2.4`` image)::

    python -m vibe.tools.oracle.consensus_traces           # write the vectors
    python -m vibe.tools.oracle.consensus_traces --check   # regenerate, compare bytes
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
    "DEFAULT_IMAGE",
    "GENESIS",
    "OUT_DIR",
    "PINNED_IMAGES",
    "SELECT_VIEW_TEST",
    "SELECT_VIEW_TEST_SHA256",
    "SPECS",
    "Spec",
    "coverage",
    "is_pinned",
    "load",
    "meta_for",
]

REPO = Path(__file__).resolve().parents[6]
OUT_DIR = REPO / "tests/conformance/vectors/consensus/chain-order"
DEFAULT_IMAGE = "vibe-node/consensus-traces:11.2.4"
ALLOW_UNPINNED_ENV = "VIBE_CONSENSUS_TRACES_ALLOW_UNPINNED"

PINNED_IMAGES: tuple[ImagePin, ...] = (
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:fb435e885ac95a5436ed4aca50897f1a9cff30e6469060b7454a1b928889e6f9",
        config_digest="sha256:30705c0b2fdd444080a63076f502963749bdb0a561b6053a1e13a3bb62db5c94",
    ),
)
"""Reproducible builds of ``infra/ledger-oracle --target consensus-traces``.

As for the ledger oracle (:data:`vibe.tools.oracle.ledger.PINNED_IMAGES`):
``manifest_digest`` is the image ID under Docker's containerd image store,
``config_digest`` under the classic store. README.md, "Consensus traces",
records the same IDs and the build command.
"""

#: ouroboros-consensus commit of the 5.5.0.0 release (vendor/pins.toml).
CONSENSUS_COMMIT = "88ae3dbc203891130b77247d9efd0f5606da1533"
#: Haskell's protocol-test module the exporter compiles (path in the repo and
#: in the 5.5.0.0 tarball).
SELECT_VIEW_TEST = (
    "ouroboros-consensus-protocol/test/protocol-test/Test/Consensus/Protocol/Praos/SelectView.hs"
)
#: Checked by the Dockerfile against the tarball and by the replay test
#: against vendor/ouroboros-consensus.
SELECT_VIEW_TEST_SHA256 = "c0ca2a939198f556eb813e874155f74f4d20d3e46f837e17d2ccf49af75f235f"
COMMON = (
    "ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/"
    "Ouroboros/Consensus/Protocol/Praos/Common.hs"
)
ABSTRACT = "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Protocol/Abstract.hs"
SHELLEY_CONFIG = (
    "ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Config.hs"
)
#: The Shelley genesis ``era_flavors`` reads (mkShelleyBlockConfig only reads
#: its system start and network magic; the flavor does not depend on it).
GENESIS = REPO / "tests/conformance/vectors/ledger/devnet-conway/env/shelley-genesis.json"

_FUNCTIONS = (
    f"preferCandidate of ChainOrder (SelectView p) ({ABSTRACT}:376-385) over "
    f"ChainOrder (PraosTiebreakerView c) = comparePraos ({COMMON}:125-168, 267-270); "
    f"compare of Ord (SelectView p) ({ABSTRACT}:358-363) and Ord (PraosTiebreakerView c) "
    f"({COMMON}:181-185)"
)


@dataclass(frozen=True, slots=True)
class Spec:
    """One vector file: which exporter command, which seeds, which Haskell code."""

    name: str
    command: tuple[str, ...]
    function: str
    generator: str
    count: int
    seed0: int | None = None
    sizes: int | None = None
    stdin: Path | None = None


def _generated(name: str, mode: str, seed0: int, count: int, rule: str) -> Spec:
    return Spec(
        name=name,
        command=("chain-order", mode, str(seed0), str(count), "10"),
        function=_FUNCTIONS,
        generator=(
            "(cfg, ours, cand) with cfg, ours from instance Arbitrary VRFTiebreakerFlavor / "
            f"instance Arbitrary (SelectView (Praos c)) ({SELECT_VIEW_TEST}:42-102); {rule}"
        ),
        count=count,
        seed0=seed0,
        sizes=10,
    )


SPECS: tuple[Spec, ...] = (
    _generated("select_view_any", "any", 355_000_000, 400, "cand = arbitrary"),
    _generated(
        "select_view_equal_block_no",
        "equal-block-no",
        355_100_000,
        800,
        "cand = arbitrary, redrawn at the same size until it has ours's svBlockNo",
    ),
    _generated(
        "select_view_equal_slot",
        "equal-slot",
        355_200_000,
        500,
        "cand = arbitrary, redrawn at the same size until it has ours's svBlockNo and ptvSlotNo",
    ),
    _generated(
        "select_view_equal_issuer_and_slot",
        "equal-issuer-and-slot",
        355_300_000,
        300,
        "cand = arbitrary, redrawn at the same size until it has ours's svBlockNo, ptvSlotNo and ptvIssuer",
    ),
    Spec(
        name="named",
        command=("chain-order-named",),
        function=_FUNCTIONS,
        generator=(
            "consensus-traces namedCases (infra/ledger-oracle/consensus-traces/app/Main.hs): "
            "fixed (ours, cand) pairs built from constructors (issuers = Ed25519 keys of seed "
            "replicate 32 i, VRF outputs = mkTestOutputVRF n), each under "
            "UnrestrictedVRFTiebreaker, RestrictedVRFTiebreaker 5 and RestrictedVRFTiebreaker 0: "
            f"the non-transitivity example ({COMMON}:213-228), the devnet fork scenarios, "
            "the 5-slot window's edges, the issue-number rule's arming, VRF byte order"
        ),
        count=36 * 3,
    ),
    Spec(
        name="era_flavors",
        command=("era-flavors",),
        function=(
            f"shelleyVRFTiebreakerFlavor of mkShelleyBlockConfig ({SHELLEY_CONFIG}:67-93) "
            "for ShelleyBlock (TPraos c) Shelley..Alonzo and ShelleyBlock (Praos c) "
            "Babbage..Dijkstra (CardanoEras)"
        ),
        generator=f"none: one line per era; the Shelley genesis is {GENESIS.relative_to(REPO)}",
        count=7,
        stdin=GENESIS,
    ),
)

#: The JSON form, repeated in every meta file (README.md, "Consensus traces").
JSON_FORM = {
    "flavor": (
        '{"tag": "UnrestrictedVRFTiebreaker"} or '
        '{"tag": "RestrictedVRFTiebreaker", "max_dist": int}: VRFTiebreakerFlavor'
    ),
    "tiebreaker": (
        '{"slot", "issuer": hex of the 32-byte Ed25519 key, "issue_no", '
        '"vrf": hex of the 64-byte OutputVRF}: PraosTiebreakerView'
    ),
    "select_view": '{"block_no", "tiebreaker"}: SelectView (Praos StandardCrypto)',
    "ordering": "-1 (LT), 0 (EQ), 1 (GT)",
    "praos_reason": (
        '{"tag": "HigherOCert", "ours": int, "cand": int} or '
        '{"tag": "VRFTiebreak", "ours": hex, "cand": hex}: PraosReasonForSwitch'
    ),
    "select_view_reason": (
        '{"tag": "Longer", "ours": block_no, "cand": block_no} or '
        '{"tag": "SelectViewTiebreak", "reason": praos_reason}: SelectViewReasonForSwitch'
    ),
    "switch": (
        '{"switch": false, "ordering": ordering} (ShouldNotSwitch) or '
        '{"switch": true, "reason": reason} (ShouldSwitch)'
    ),
    "keys": "every object's keys are sorted (aeson); one case per line",
}
_PAIR_FIELDS = {
    "flavor": "flavor: the ChainOrderConfig",
    "ours": "select_view: our tip",
    "cand": "select_view: the candidate's tip",
    "prefer_candidate": "switch of select_view_reason: preferCandidate flavor ours cand",
    "compare_praos": (
        "switch of praos_reason: preferCandidate flavor on the two tiebreaker views "
        "(= comparePraos flavor)"
    ),
    "compare": "ordering: compare ours cand (Ord SelectView, unrestricted)",
    "compare_tiebreaker": "ordering: compare on the two tiebreaker views",
}
FIELDS = {
    "generated": {
        "seed": "int: mkQCGen seed of this case (seed0 + line index)",
        "size": "int: QuickCheck size (1 + line index mod sizes)",
        "mode": "the exporter's mode (which filter cand was redrawn against)",
        **_PAIR_FIELDS,
    },
    "named": {"name": "the case's name (Main.hs namedCases)", **_PAIR_FIELDS},
    "era_flavors": {"era": "era name", "flavor": "flavor"},
}


def _fields(spec: Spec) -> dict[str, str]:
    if spec.name in ("named", "era_flavors"):
        return FIELDS[spec.name]
    return FIELDS["generated"]


def is_pinned(iid: str | None) -> bool:
    """True if ``iid`` is one of :data:`PINNED_IMAGES` (either store's ID)."""
    return iid is not None and any(
        iid in (p.manifest_digest, p.config_digest) for p in PINNED_IMAGES
    )


def _docker(iid: str, *args: str, stdin: bytes | None = None) -> bytes:
    cmd = ["docker", "run", "--rm", "--network", "none"]
    if stdin is not None:
        cmd.append("-i")
    proc = subprocess.run([*cmd, iid, *args], input=stdin, capture_output=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"consensus-traces {' '.join(args)} failed: {proc.stderr.decode()}")
    return proc.stdout


def _generate(iid: str, spec: Spec) -> bytes:
    stdin = spec.stdin.read_bytes() if spec.stdin is not None else None
    return _docker(iid, *spec.command, stdin=stdin)


# --------------------------------------------------------------------------
# Coverage (also recomputed by the replay test)
# --------------------------------------------------------------------------


def _outcome(sw: dict[str, Any]) -> str:
    if not sw["switch"]:
        return f"ShouldNotSwitch {sw['ordering']}"
    reason = sw["reason"]
    if reason["tag"] == "SelectViewTiebreak":
        return f"ShouldSwitch {reason['reason']['tag']}"
    return f"ShouldSwitch {reason['tag']}"


def _flavor(f: dict[str, Any]) -> str:
    return "unrestricted" if f["tag"] == "UnrestrictedVRFTiebreaker" else "restricted"


def _cov_pairs(cases: list[dict[str, Any]]) -> dict[str, Any]:
    outcomes = Counter(_outcome(c["prefer_candidate"]) for c in cases)
    flavors = Counter(_flavor(c["flavor"]) for c in cases)

    def tv(c: dict[str, Any], side: str) -> dict[str, Any]:
        return c[side]["tiebreaker"]

    same_bn = [c for c in cases if c["ours"]["block_no"] == c["cand"]["block_no"]]
    restricted_out_of_window = sum(
        c["flavor"]["tag"] == "RestrictedVRFTiebreaker"
        and abs(tv(c, "ours")["slot"] - tv(c, "cand")["slot"]) > c["flavor"]["max_dist"]
        for c in same_bn
    )
    return {
        "cases": len(cases),
        "flavor": dict(sorted(flavors.items())),
        "prefer_candidate": dict(sorted(outcomes.items())),
        "equal_block_no": len(same_bn),
        "equal_block_no_restricted_out_of_window": restricted_out_of_window,
        "same_issuer_and_slot": sum(
            tv(c, "ours")["slot"] == tv(c, "cand")["slot"]
            and tv(c, "ours")["issuer"] == tv(c, "cand")["issuer"]
            for c in same_bn
        ),
        "ord_less_but_no_switch": sum(
            c["compare"] == -1 and not c["prefer_candidate"]["switch"] for c in cases
        ),
    }


def _cov_era_flavors(cases: list[dict[str, Any]]) -> dict[str, Any]:
    return {"cases": len(cases), "flavor": {c["era"]: _flavor(c["flavor"]) for c in cases}}


def coverage(name: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
    """The coverage summary the meta file of ``name`` records."""
    return _cov_era_flavors(cases) if name == "era_flavors" else _cov_pairs(cases)


def load(data: bytes) -> list[dict[str, Any]]:
    """The cases of one JSONL file, in order."""
    return [json.loads(line) for line in data.decode().splitlines()]


def meta_for(spec: Spec, data: bytes, iid: str, version: dict[str, Any]) -> dict[str, Any]:
    """The ``.meta.json`` of one vector file."""
    meta: dict[str, Any] = {
        "exporter": {
            "image": DEFAULT_IMAGE,
            "image_id": iid,
            "dockerfile": "infra/ledger-oracle/Dockerfile (--target consensus-traces)",
            "compiler": version["compiler"],
            "packages": version["packages"],
            "freeze": "infra/ledger-oracle/cabal.project.freeze (cardano-node 11.2.4)",
            "command": list(spec.command),
        },
        "haskell": {
            "target": "cardano-node 11.2.4",
            "package": "ouroboros-consensus-5.5.0.0",
            "ouroboros_consensus_commit": CONSENSUS_COMMIT,
            "function": spec.function,
            "generator": spec.generator,
            "test_module": SELECT_VIEW_TEST,
            "test_module_sha256": SELECT_VIEW_TEST_SHA256,
        },
        "cases": spec.count,
        "sha256": hashlib.sha256(data).hexdigest(),
        "coverage": coverage(spec.name, load(data)),
        "fields": _fields(spec),
        "json_form": JSON_FORM,
    }
    if spec.seed0 is not None:
        meta["generation"] = {
            "seed0": spec.seed0,
            "count": spec.count,
            "sizes": spec.sizes,
            "rule": (
                "case i (line i, from 0): seed = seed0 + i, size = 1 + i mod sizes, "
                "case = unGen (genCase mode) (mkQCGen seed) size"
            ),
        }
    if spec.stdin is not None:
        meta["exporter"]["stdin"] = str(spec.stdin.relative_to(REPO))
        meta["exporter"]["stdin_sha256"] = hashlib.sha256(spec.stdin.read_bytes()).hexdigest()
    return meta


def _paths(spec: Spec) -> tuple[Path, Path]:
    return OUT_DIR / f"{spec.name}.jsonl", OUT_DIR / f"{spec.name}.meta.json"


def _dump(meta: dict[str, Any]) -> str:
    return json.dumps(meta, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    """Write (or with ``--check`` compare) every vector file."""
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
        data = _generate(iid, spec)
        meta = _dump(meta_for(spec, data, iid, version))
        jsonl, meta_path = _paths(spec)
        n = len(data.splitlines())
        if n != spec.count:
            print(f"{spec.name}: {n} cases, expected {spec.count}", file=sys.stderr)
            status = 1
            continue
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
