"""Freeze Haskell's own storage-test models as JSONL vectors (m7.0.10b).

Plan module 0.10b, "Haskell storage-model traces": vibe's storage code is
checked against what Haskell's own storage-test generators and functions
answer, not against Python ports of them. The ``storage-traces`` image
(``infra/ledger-oracle``, ``--target storage-traces``, README.md
"Storage-model traces") compiles ouroboros-consensus 5.5.0.0's
``Test.Ouroboros.Storage.ChainDB.Paths`` (storage-test) against
``unstable-consensus-testlib`` and the library's
``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths``, and prints one JSON case
per line. This module runs it with fixed seeds, writes the four files under
``tests/conformance/vectors/storage/chaindb-paths/`` with a ``.meta.json``
each, and summarises their coverage.

* ``is_reachable``: ``ReachableSetup`` exactly as Haskell's ``Arbitrary``
  instance makes it (Paths.hs test, ``instance Arbitrary (ReachableSetup
  TestBlock)``), the ``fork`` it expects and what ``isReachable`` returns;
* ``is_reachable_extra``: ``isReachable`` on the inputs that generator never
  makes (blocks missing from the VolatileDB, forks below the chain's anchor
  or from genesis), built from Haskell's generators, so that every branch of
  ``isReachable`` has cases;
* ``compute_path``: a VolatileDB block-info map (a ``ReachableSetup``'s, or a
  chain from genesis and a fork of it; some blocks removed in a third of the
  cases), ``StreamFrom`` /
  ``StreamTo`` bounds and ``computePath``'s ``Maybe Path``;
* ``maximal_candidates``: a chain and up to four forks of it (Haskell's
  ``generateChain`` / ``generateFork``), the successor index, a point and an
  optional size limit, and ``maximalCandidates``' list in Haskell's order.

Pass 2, the LedgerDB V2 state-machine traces under
``tests/conformance/vectors/storage/ledgerdb-v2/`` (and
``ledgerdb-v2-invalid/``), is :mod:`vibe.tools.oracle.ledgerdb_v2_traces`;
:func:`main` writes both passes from the same pinned image. Pass 3, the
ChainDB state-machine traces under ``tests/conformance/vectors/storage/chaindb-sm/``
(m7.6.5b), comes from its own image and is
:mod:`vibe.tools.oracle.chaindb_sm_traces`; ``--only chaindb-sm`` runs it.

The replay against vibe's ``storage/chain_db/paths.py`` belongs to the
consumer (PR #214, module 6.2). The offline loader test
(``tests/conformance/storage/test_chaindb_paths_vectors.py``) only checks
that the files are well formed and agree with their meta.

Usage (needs the pinned ``vibe-node/storage-traces:11.2.4`` image)::

    python -m vibe.tools.oracle.storage_traces           # write the vectors
    python -m vibe.tools.oracle.storage_traces --check   # regenerate, compare bytes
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
    "OUT_DIR",
    "PINNED_IMAGES",
    "SPECS",
    "Spec",
    "coverage",
    "is_pinned",
    "meta_for",
    "predecessor_walk",
]

REPO = Path(__file__).resolve().parents[6]
OUT_DIR = REPO / "tests/conformance/vectors/storage/chaindb-paths"
DEFAULT_IMAGE = "vibe-node/storage-traces:11.2.4"
ALLOW_UNPINNED_ENV = "VIBE_STORAGE_TRACES_ALLOW_UNPINNED"

PINNED_IMAGES: tuple[ImagePin, ...] = (
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:9ed286a89de766959256e87ea715dc04de34f11f36d3036eca5b6c8691690d43",
        config_digest="sha256:c1aadbfd1e7d9280399ef89487bea0b5745910ce26f3c257641a7211c3cb4d50",
    ),
)
"""Reproducible builds of ``infra/ledger-oracle --target storage-traces``.

As for the ledger oracle (:data:`vibe.tools.oracle.ledger.PINNED_IMAGES`):
``manifest_digest`` is the image ID under Docker's containerd image store,
``config_digest`` under the classic store. README.md, "Storage-model traces",
records the same IDs and the build command.
"""

#: ouroboros-consensus commit of the 5.5.0.0 release (vendor/pins.toml).
CONSENSUS_COMMIT = "88ae3dbc203891130b77247d9efd0f5606da1533"
#: Haskell's storage-test module the exporter compiles (path in the repo and
#: in the 5.5.0.0 tarball, under ``ouroboros-consensus/``).
PATHS_TEST = "ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ChainDB/Paths.hs"
#: Checked by the Dockerfile against the tarball and by the loader test
#: against vendor/ouroboros-consensus.
PATHS_TEST_SHA256 = "8bfcbe0084953c5e357e077eddfd96407f47b0ba0f0b5a6ff6593cc528763393"
PATHS_LIB = (
    "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs"
)
PATHS_LIB_SHA256 = "d376790dcc2de779803efea3349c2b44026afca9266368201b4a8fe8bc986161"


@dataclass(frozen=True, slots=True)
class Spec:
    """One vector file: which generator, which seeds, which Haskell code."""

    name: str
    kind: str
    seed0: int
    count: int
    sizes: int
    function: str
    generator: str


SPECS: tuple[Spec, ...] = (
    Spec(
        name="is_reachable",
        kind="is-reachable",
        seed0=545_000_000,
        count=300,
        sizes=100,
        function=f"isReachable ({PATHS_LIB}:393-482)",
        generator=(
            f"instance Arbitrary (ReachableSetup TestBlock) ({PATHS_TEST}:258-290); "
            f"the property is prop_isReachable ({PATHS_TEST}:42-46)"
        ),
    ),
    Spec(
        name="is_reachable_extra",
        kind="is-reachable-extra",
        seed0=545_050_000,
        count=150,
        sizes=100,
        function=f"isReachable ({PATHS_LIB}:393-482)",
        generator=(
            "storage-traces genReachableExtra (infra/ledger-oracle/storage-traces/app/Main.hs), "
            "the isReachable inputs Haskell's ReachableSetup Arbitrary never makes, a third each: "
            f"a ReachableSetup ({PATHS_TEST}:258-290) with a third of its blocks removed and P "
            "sometimes another stored block; a connected ReachableSetup without its intersection "
            f"block; a chain from genesis (genChainHelper, {PATHS_TEST}:108-149), its newest part "
            "as the current chain (all but the first block in a quarter of the cases) and a "
            "generateFork of the whole chain (of the empty chain in a quarter of the cases), a "
            "quarter of the blocks removed in a quarter of the cases"
        ),
    ),
    Spec(
        name="compute_path",
        kind="compute-path",
        seed0=545_100_000,
        count=300,
        sizes=100,
        function=f"computePath ({PATHS_LIB}:148-218), Path ({PATHS_LIB}:225-258), computeReversePath ({PATHS_LIB}:311-362)",
        generator=(
            "storage-traces genComputePath (infra/ledger-oracle/storage-traces/app/Main.hs): "
            "the blockInfo of Haskell's ReachableSetup Arbitrary or, in a quarter of the "
            f"cases, a chain from genesis (genChainHelper, {PATHS_TEST}:108-149) and one "
            "generateFork of it; a quarter of the blocks removed in a third of the cases; "
            "bounds from the end point's ancestors, other blocks and fresh hashes"
        ),
    ),
    Spec(
        name="maximal_candidates",
        kind="maximal-candidates",
        seed0=545_200_000,
        count=200,
        sizes=100,
        function=f"maximalCandidates ({PATHS_LIB}:73-99)",
        generator=(
            "storage-traces genMaximalCandidates (infra/ledger-oracle/storage-traces/app/Main.hs): "
            f"Haskell's generateChain and 0-4 generateFork results ({PATHS_TEST}:153-205), "
            "a sixth of the blocks removed in a quarter of the cases, B = origin or a stored "
            "block, size limit none or 0-12"
        ),
    ),
)

#: The JSON form, repeated in every meta file (README.md, "Storage-model traces").
JSON_FORM = {
    "hash": (
        "TestHeaderHash: the Int Haskell's hashable computes for the header "
        "(Test.Ouroboros.Storage.TestBlock.hashHeader), as a JSON integer (signed 64-bit); "
        "Ord is Int order, which decides Set/Map order"
    ),
    "chain_hash": '"genesis" (GenesisHash) or a hash (BlockHash)',
    "point": '"origin" (GenesisPoint) or {"slot", "hash"} (BlockPoint)',
    "real_point": '{"slot", "hash"}',
    "header": (
        '{"hash", "prev": chain_hash, "body_hash", "slot", "block_no", "chain_length", '
        '"ebb": null (RegularBlock) or the EBB epoch}: every field of TestHeader'
    ),
    "block_info": (
        '{"hash", "slot", "block_no", "prev": chain_hash, "is_ebb", "header_offset", '
        '"header_size"}: VolatileDB.BlockInfo; lists are in ascending hash order (Map.elems)'
    ),
    "anchor": '"genesis" (AnchorGenesis) or {"slot", "hash", "block_no"} (Anchor)',
    "fragment": '{"anchor", "headers": [header], oldest first}: AnchoredFragment (Header TestBlock)',
    "chain_diff": (
        'null (Nothing) or {"rollback", "suffix": {"anchor", "headers": '
        '[{"slot", "hash", "block_no"}], oldest first}}: ChainDiff (HeaderFields TestBlock)'
    ),
    "stream_from": '{"inclusive": real_point} or {"exclusive": point}',
    "stream_to": '{"inclusive": real_point}',
    "path": (
        'null (Nothing), {"tag": "NotInVolatileDB", "end": real_point}, '
        '{"tag": "CompletelyInVolatileDB", "points": [real_point]} or '
        '{"tag": "PartiallyInVolatileDB", "predecessor": hash, "points": [real_point]}; '
        "points oldest first"
    ),
    "successors": (
        '[{"prev": chain_hash, "succs": [hash]}] in Map order (genesis first, then ascending '
        "hash), sets ascending: the VolatileDB successor index (filterByPredecessor) of block_info"
    ),
    "keys": "every object's keys are sorted (aeson, ordered-keymap); one case per line",
}

FIELDS = {
    "is_reachable": {
        "seed": "int: mkQCGen seed of this case (seed0 + line index)",
        "size": "int: QuickCheck size (line index mod sizes)",
        "current_chain": "fragment",
        "fork_tip": "real_point",
        "block_info": "[block_info]: the LookupBlockInfo map",
        "expected": "chain_diff: the setup's fork, what prop_isReachable expects",
        "is_reachable": "chain_diff: isReachable (flip Map.lookup blockInfo) currentChain forkTip",
        "property_holds": "bool: is_reachable == expected (prop_isReachable)",
    },
    "is_reachable_extra": {
        "seed": "int",
        "size": "int",
        "current_chain": "fragment",
        "fork_tip": "real_point",
        "block_info": "[block_info]: the LookupBlockInfo map",
        "is_reachable": "chain_diff: isReachable (flip Map.lookup blockInfo) currentChain forkTip",
    },
    "compute_path": {
        "seed": "int",
        "size": "int",
        "block_info": "[block_info]: the LookupBlockInfo map",
        "from": "stream_from",
        "to": "stream_to",
        "result": "path: computePath (flip Map.lookup blockInfo) from to",
    },
    "maximal_candidates": {
        "seed": "int",
        "size": "int",
        "block_info": "[block_info]: the VolatileDB's blocks",
        "successors": "successors: succsOf, derived from block_info",
        "b": "point: B",
        "size_limit": "null or int: the Maybe Word64 size limit",
        "result": "[[hash]]: maximalCandidates succsOf size_limit b, in Haskell's order",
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
        raise RuntimeError(f"storage-traces {' '.join(args)} failed: {proc.stderr.decode()}")
    return proc.stdout


def _generate(iid: str, spec: Spec) -> bytes:
    return _docker(iid, "paths", spec.kind, str(spec.seed0), str(spec.count), str(spec.sizes))


# --------------------------------------------------------------------------
# Coverage (also recomputed by the loader test)
# --------------------------------------------------------------------------


def _hdr_len(frag: dict[str, Any]) -> int:
    return len(frag["headers"])


def _cov_is_reachable(cases: list[dict[str, Any]]) -> dict[str, Any]:
    reach = [c for c in cases if c["expected"] is not None]
    infos = [{b["hash"]: b for b in c["block_info"]} for c in cases]
    return {
        "cases": len(cases),
        "property_holds": sum(c["property_holds"] for c in cases),
        "reachable": len(reach),
        "unreachable": len(cases) - len(reach),
        "current_chain_anchored_at_genesis": sum(
            c["current_chain"]["anchor"] == "genesis" for c in cases
        ),
        "current_chain_empty": sum(_hdr_len(c["current_chain"]) == 0 for c in cases),
        "fork_anchored_at_genesis": sum(
            c["expected"]["suffix"]["anchor"] == "genesis" for c in reach
        ),
        "rollback_zero": sum(c["expected"]["rollback"] == 0 for c in reach),
        "rollback_whole_chain": sum(
            c["expected"]["rollback"] == _hdr_len(c["current_chain"]) > 0 for c in reach
        ),
        "fork_shorter_than_rollback": sum(
            len(c["expected"]["suffix"]["headers"]) < c["expected"]["rollback"] for c in reach
        ),
        "fork_suffix_empty": sum(not c["expected"]["suffix"]["headers"] for c in reach),
        "fork_tip_is_ebb": sum(
            bool(infos[i].get(c["fork_tip"]["hash"], {}).get("is_ebb"))
            for i, c in enumerate(cases)
        ),
        "ebb_on_current_chain": sum(
            any(h["ebb"] is not None for h in c["current_chain"]["headers"]) for c in cases
        ),
        "max_rollback": max((c["expected"]["rollback"] for c in reach), default=0),
        "max_fork_suffix": max(
            (len(c["expected"]["suffix"]["headers"]) for c in reach), default=0
        ),
        "max_current_chain": max(_hdr_len(c["current_chain"]) for c in cases),
    }


def predecessor_walk(
    infos: dict[int, dict[str, Any]], tip: int
) -> tuple[list[dict[str, Any]], Any] | None:
    """The stored blocks from ``tip`` back through ``prev``, newest first, and where it stops.

    The stop is ``"genesis"`` or the hash of the first predecessor not in
    ``infos``: the shape of ``computeReversePath`` (Impl/Paths.hs:311-345),
    without its block-number prediction. ``None`` when ``tip`` is not stored.
    Only used to classify cases; nothing here computes ``isReachable``.
    """
    if tip not in infos:
        return None
    blocks = [infos[tip]]
    while (prev := blocks[-1]["prev"]) != "genesis" and prev in infos:
        blocks.append(infos[prev])
    return blocks, prev


def _cov_is_reachable_extra(cases: list[dict[str, Any]]) -> dict[str, Any]:
    cov = Counter(
        {
            k: 0
            for k in (
                "fork_tip_not_stored",
                "stops_at_anchor",
                "stops_at_anchor_reachable",
                "stops_at_chain_header",
                "stops_at_chain_header_reachable",
                "stops_below_chain_unreachable",
                "passes_below_anchor_unreachable",
                "reaches_genesis_anchor_not_genesis_unreachable",
                "reaches_genesis_anchor_block_zero_unreachable",
            )
        }
    )
    for c in cases:
        reach = c["is_reachable"] is not None
        walk = predecessor_walk({b["hash"]: b for b in c["block_info"]}, c["fork_tip"]["hash"])
        if walk is None:
            cov["fork_tip_not_stored"] += 1
            continue
        blocks, stop = walk
        chain = c["current_chain"]
        anchor = chain["anchor"]
        headers = {h["hash"] for h in chain["headers"]}
        walked = {b["hash"] for b in blocks}
        if anchor != "genesis" and stop == anchor["hash"]:
            cov["stops_at_anchor"] += 1
            cov["stops_at_anchor_reachable"] += reach
        elif stop in headers:
            cov["stops_at_chain_header"] += 1
            cov["stops_at_chain_header_reachable"] += reach
        elif stop != "genesis" and not reach:
            cov["stops_below_chain_unreachable"] += 1
        if (
            anchor != "genesis"
            and not reach
            and not walked & (headers | {anchor["hash"]})
            and any(b["block_no"] < anchor["block_no"] for b in blocks)
        ):
            cov["passes_below_anchor_unreachable"] += 1
        if stop == "genesis" and anchor != "genesis" and not reach:
            cov["reaches_genesis_anchor_not_genesis_unreachable"] += 1
            # Impl/Paths.hs:463-469: the walk is never older than the anchor,
            # so isReachable gets to StoppedAtGenesis with a chain that is not
            # anchored at genesis.
            cov["reaches_genesis_anchor_block_zero_unreachable"] += anchor["block_no"] == 0
    reachable = sum(c["is_reachable"] is not None for c in cases)
    return {
        "cases": len(cases),
        "reachable": reachable,
        "unreachable": len(cases) - reachable,
        **dict(sorted(cov.items())),
    }


def _cov_compute_path(cases: list[dict[str, Any]]) -> dict[str, Any]:
    tags = Counter("Nothing" if c["result"] is None else c["result"]["tag"] for c in cases)

    def from_kind(f: dict[str, Any]) -> str:
        if "inclusive" in f:
            return "inclusive"
        return "exclusive_origin" if f["exclusive"] == "origin" else "exclusive_block"

    froms = Counter(from_kind(c["from"]) for c in cases)
    pts = [len(c["result"]["points"]) for c in cases if c["result"] and "points" in c["result"]]
    return {
        "cases": len(cases),
        "result": dict(sorted(tags.items())),
        "from": dict(sorted(froms.items())),
        "empty_point_list": sum(n == 0 for n in pts),
        "max_points": max(pts, default=0),
    }


def _length_orders(result: list[list[int]]) -> tuple[list[int], list[int]]:
    n = [len(x) for x in result]
    return sorted(n), sorted(n, reverse=True)


def _cov_maximal_candidates(cases: list[dict[str, Any]]) -> dict[str, Any]:
    n = [len(c["result"]) for c in cases]
    return {
        "cases": len(cases),
        "b_origin": sum(c["b"] == "origin" for c in cases),
        "size_limit_set": sum(c["size_limit"] is not None for c in cases),
        "size_limit_zero": sum(c["size_limit"] == 0 for c in cases),
        "size_limit_trims": sum(
            c["size_limit"] is not None and any(len(x) == c["size_limit"] for x in c["result"])
            for c in cases
        ),
        "duplicate_candidates": sum(
            len({tuple(x) for x in c["result"]}) < len(c["result"]) for c in cases
        ),
        "equal_length_candidates": sum(
            len({len(x) for x in c["result"]}) < len(c["result"]) for c in cases
        ),
        "not_sorted_by_length": sum(
            [len(x) for x in c["result"]] not in _length_orders(c["result"]) for c in cases
        ),
        "no_candidates": sum(k == 0 for k in n),
        "one_candidate": sum(k == 1 for k in n),
        "several_candidates": sum(k > 1 for k in n),
        "max_candidates": max(n, default=0),
        "max_candidate_length": max((len(x) for c in cases for x in c["result"]), default=0),
    }


_COVERAGE = {
    "is_reachable": _cov_is_reachable,
    "is_reachable_extra": _cov_is_reachable_extra,
    "compute_path": _cov_compute_path,
    "maximal_candidates": _cov_maximal_candidates,
}


def coverage(name: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
    """The coverage summary the meta file of ``name`` records."""
    return _COVERAGE[name](cases)


def load(data: bytes) -> list[dict[str, Any]]:
    """The cases of one JSONL file, in order."""
    return [json.loads(line) for line in data.decode().splitlines()]


def meta_for(spec: Spec, data: bytes, iid: str, version: dict[str, Any]) -> dict[str, Any]:
    """The ``.meta.json`` of one vector file."""
    return {
        "exporter": {
            "image": DEFAULT_IMAGE,
            "image_id": iid,
            "dockerfile": "infra/ledger-oracle/Dockerfile (--target storage-traces)",
            "compiler": version["compiler"],
            "packages": version["packages"],
            "freeze": "infra/ledger-oracle/cabal.project.freeze (cardano-node 11.2.4)",
            "command": ["paths", spec.kind, str(spec.seed0), str(spec.count), str(spec.sizes)],
        },
        "haskell": {
            "target": "cardano-node 11.2.4",
            "package": "ouroboros-consensus-5.5.0.0",
            "ouroboros_consensus_commit": CONSENSUS_COMMIT,
            "function": spec.function,
            "generator": spec.generator,
            "test_module": PATHS_TEST,
            "test_module_sha256": PATHS_TEST_SHA256,
            "library_module": PATHS_LIB,
            "library_module_sha256": PATHS_LIB_SHA256,
        },
        "generation": {
            "seed0": spec.seed0,
            "count": spec.count,
            "sizes": spec.sizes,
            "rule": (
                "case i (line i, from 0): seed = seed0 + i, size = i mod sizes, "
                "case = unGen gen (mkQCGen seed) size"
            ),
        },
        "cases": spec.count,
        "sha256": hashlib.sha256(data).hexdigest(),
        "coverage": coverage(spec.name, load(data)),
        "json_form": JSON_FORM,
        "fields": FIELDS[spec.name],
        "replay": (
            "consumer PR #214 (module 6.2, VNODE-520) replays every case against "
            "vibe.cardano.storage.chain_db.paths; this file is Haskell's answer only"
        ),
        "regenerate": "python -m vibe.tools.oracle.storage_traces",
    }


def _paths(spec: Spec) -> tuple[Path, Path]:
    return OUT_DIR / f"{spec.name}.jsonl", OUT_DIR / f"{spec.name}.meta.json"


def _dump(meta: dict[str, Any]) -> str:
    return json.dumps(meta, indent=2, sort_keys=True) + "\n"


def _ledgerdb_v2(iid: str, *, check: bool, pinned: bool, image: str) -> int:
    """Pass 2: the LedgerDB V2 state-machine traces (:mod:`.ledgerdb_v2_traces`)."""
    from vibe.tools.oracle import ledgerdb_v2_traces as l2

    version = json.loads(_docker(iid, "version", "--json", "ledgerdb-v2"))
    status = 0
    for batch in l2.BATCHES:
        cmd = ["ledgerdb-v2", batch.kind, str(batch.seed0), str(batch.count), str(batch.sizes)]
        traces = l2.split(_docker(iid, *cmd))
        assert len(traces) == batch.count, (batch.name, len(traces))
        want = {l2.file_name(batch, t.header["case"]): t.data for t in traces if t.header["steps"]}
        meta = l2.dump(l2.meta_for(batch, traces, iid, version, image))
        mpath = l2.meta_path(batch)
        if check:
            have = {f.name: f.read_bytes() for f in l2.batch_files(batch)}
            same = have == want and mpath.exists() and mpath.read_text() == meta
            print(f"{batch.name}: {len(want)} traces; " + ("identical" if same else "DIFFERENT"))
            status |= 0 if same else 1
            continue
        if not pinned:
            print(f"{batch.name}: unpinned image, not written", file=sys.stderr)
            status = 2
            continue
        batch.out_dir.mkdir(parents=True, exist_ok=True)
        for f in l2.batch_files(batch):
            if f.name not in want:
                f.unlink()
        for name, data in want.items():
            (batch.out_dir / name).write_bytes(data)
        mpath.write_text(meta)
        print(f"{batch.name}: {len(want)} traces written to {batch.out_dir.relative_to(REPO)}")
    return status


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="regenerate and compare with the files")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    p.add_argument(
        "--only",
        choices=("paths", "ledgerdb-v2", "chaindb-sm"),
        help="one pass only (default: paths and ledgerdb-v2; chaindb-sm has its own image)",
    )
    args = p.parse_args(argv)
    if args.only == "chaindb-sm":
        from vibe.tools.oracle import chaindb_sm_traces

        sm_args = ["--check"] if args.check else []
        if args.image != DEFAULT_IMAGE:
            sm_args += ["--image", args.image]
        return chaindb_sm_traces.main(sm_args)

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
    if args.only != "paths":
        status |= _ledgerdb_v2(iid, check=args.check, pinned=pinned, image=DEFAULT_IMAGE)
    if args.only == "ledgerdb-v2":
        return status
    for spec in SPECS:
        data = _generate(iid, spec)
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
