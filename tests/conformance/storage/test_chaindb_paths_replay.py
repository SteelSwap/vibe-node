"""vibe's ChainDB ``Paths`` replays every Haskell-exported case with Haskell's answer.

Plan module 6.2 (Plane VNODE-520), acceptance: "replays the 0.10b JSONL traces
exported from Haskell's Paths properties with identical results". The traces
are the m7.0.10b vectors under
``tests/conformance/vectors/storage/chaindb-paths/`` (exporter:
``vibe.tools.oracle.storage_traces``; the offline loader test is
``test_chaindb_paths_vectors.py`` next to this file). Haskell computed each
answer with ouroboros-consensus 5.5.0.0 (cardano-node 11.2.4):

* ``is_reachable`` and ``is_reachable_extra``: ``isReachable``
  (Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:393-482) against
  :func:`vibe.cardano.storage.chain_db.paths.is_reachable`, whose result is a
  :class:`vibe.cardano.storage.chain_db.chain_diff.ChainDiff`;
* ``compute_path``: ``computePath`` (Paths.hs:148-218, with
  ``computeReversePath``, :311-362) against
  :func:`~vibe.cardano.storage.chain_db.paths.compute_path`;
* ``maximal_candidates``: ``maximalCandidates`` (Paths.hs:73-99) against
  :func:`~vibe.cardano.storage.chain_db.paths.maximal_candidates`.

Every case of every file runs, no sampling; the case counts are asserted so a
truncated file fails. Inputs are built exactly as the meta's ``json_form``
says. Header hashes stay Python ``int`` (``TestHeaderHash`` is an ``Int``):
``sorted`` over them is Haskell's ``Ord Int``, so successor sets are visited in
``Set.toList`` order and candidates come out in Haskell's order. The headers of
a current chain are the storage-test ``TestHeader`` port
(``packages/vibe-cardano/tests/storage/chain_db/testblock.py``). vibe's result
is converted back to the same JSON form and must equal Haskell's field
exactly; a mismatch reports the line index, the seed and both values.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    Anchor,
    AnchoredFragment,
    AnchorGenesis,
    AnchorOrGenesis,
)
from vibe.cardano.network.block import (
    GENESIS_HASH,
    ORIGIN,
    BlockHash,
    ChainHash,
    HeaderFields,
    Point,
    PointOrOrigin,
)
from vibe.cardano.storage.chain_db.chain_diff import ChainDiff
from vibe.cardano.storage.chain_db.paths import (
    CompletelyInVolatileDB,
    NotInVolatileDB,
    PartiallyInVolatileDB,
    compute_path,
    is_reachable,
    maximal_candidates,
)
from vibe.cardano.storage.chain_db.paths import (
    Path as VolPath,
)
from vibe.cardano.storage.immutable_db.api import (
    StreamFrom,
    StreamFromExclusive,
    StreamFromInclusive,
    StreamToInclusive,
)
from vibe.cardano.storage.volatile_db.api import BlockInfo
from vibe.tools.oracle.storage_traces import OUT_DIR, SPECS, load

ROOT = Path(__file__).resolve().parents[3]
TESTBLOCK = ROOT / "packages/vibe-cardano/tests/storage/chain_db/testblock.py"

#: The case count of each file: a truncated or extended file fails.
CASE_COUNTS = {
    "is_reachable": 300,
    "is_reachable_extra": 150,
    "compute_path": 300,
    "maximal_candidates": 200,
}

#: How many mismatches a failure message lists in full.
SHOW = 5


def _load_testblock() -> ModuleType:
    """The storage-test ``TestBlock`` port, loaded from its file.

    It lives with the package's ChainDB tests (one package, one subsystem);
    this cross-package replay loads it by path rather than copying it.
    """
    name = "vibe_test_chaindb_testblock"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, TESTBLOCK)
    assert spec is not None and spec.loader is not None, TESTBLOCK
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


testblock = _load_testblock()


# --------------------------------------------------------------------------
# JSON form -> vibe inputs (json_form of the meta files)
# --------------------------------------------------------------------------


def _hash(x: Any) -> int:
    """``TestHeaderHash``: a signed 64-bit ``Int``, kept as a Python ``int``."""
    assert isinstance(x, int) and not isinstance(x, bool), x
    assert -(2**63) <= x < 2**63, x
    return x


def _chain_hash(x: Any) -> ChainHash:
    return GENESIS_HASH if x == "genesis" else BlockHash(_hash(x))


def _real_point(x: dict[str, Any]) -> RealPoint:
    return RealPoint(slot=x["slot"], hash=_hash(x["hash"]))


def _point(x: Any) -> PointOrOrigin:
    return ORIGIN if x == "origin" else Point(slot=x["slot"], hash=_hash(x["hash"]))


def _anchor(x: Any) -> AnchorOrGenesis:
    if x == "genesis":
        return ANCHOR_GENESIS
    return Anchor(slot=x["slot"], hash=_hash(x["hash"]), block_no=x["block_no"])


def _header(x: dict[str, Any]) -> Any:
    """Every field of ``TestHeader`` (``ebb`` is ``null`` or the EBB epoch)."""
    return testblock.TestHeader(
        hash=_hash(x["hash"]),
        prev_hash=_chain_hash(x["prev"]),
        body_hash=x["body_hash"],
        slot=x["slot"],
        block_no=x["block_no"],
        chain_length=x["chain_length"],
        ebb_epoch=x["ebb"],
    )


def _fragment(x: dict[str, Any]) -> AnchoredFragment[Any]:
    """``AnchoredFragment (Header TestBlock)``, headers oldest first."""
    return AnchoredFragment.from_oldest_first(
        _anchor(x["anchor"]), [_header(h) for h in x["headers"]]
    )


def _block_infos(xs: list[dict[str, Any]]) -> dict[int, BlockInfo]:
    """``VolatileDB.BlockInfo`` by hash: the ``LookupBlockInfo`` map."""
    out: dict[int, BlockInfo] = {}
    for x in xs:
        info = BlockInfo(
            hash=_hash(x["hash"]),  # type: ignore[arg-type]
            slot_no=x["slot"],
            block_no=x["block_no"],
            prev_hash=_chain_hash(x["prev"]),
            is_ebb=x["is_ebb"],
            header_offset=x["header_offset"],
            header_size=x["header_size"],
        )
        assert info.hash not in out, x
        out[info.hash] = info  # type: ignore[index]
    return out


def _stream_from(x: dict[str, Any]) -> StreamFrom:
    (key,) = x
    if key == "inclusive":
        return StreamFromInclusive(_real_point(x["inclusive"]))
    assert key == "exclusive", x
    return StreamFromExclusive(_point(x["exclusive"]))


def _stream_to(x: dict[str, Any]) -> StreamToInclusive:
    (key,) = x
    assert key == "inclusive", x
    return StreamToInclusive(_real_point(x["inclusive"]))


def _succs_of(xs: list[dict[str, Any]]) -> Callable[[ChainHash], frozenset[int]]:
    """``filterByPredecessor`` from the ``successors`` field (Map order, sets ascending)."""
    table = {_chain_hash(e["prev"]): frozenset(_hash(h) for h in e["succs"]) for e in xs}
    assert len(table) == len(xs), "one entry per predecessor"
    return lambda prev: table.get(prev, frozenset())


# --------------------------------------------------------------------------
# vibe results -> JSON form
# --------------------------------------------------------------------------


def _int_out(x: Any) -> int:
    assert isinstance(x, int) and not isinstance(x, bool), x
    return x


def _real_point_out(p: RealPoint) -> dict[str, Any]:
    assert isinstance(p, RealPoint), p
    return {"slot": _int_out(p.slot), "hash": _int_out(p.hash)}


def _anchor_out(a: AnchorOrGenesis) -> Any:
    if isinstance(a, AnchorGenesis):
        return "genesis"
    assert isinstance(a, Anchor), a
    return {"slot": _int_out(a.slot), "hash": _int_out(a.hash), "block_no": _int_out(a.block_no)}


def _chain_diff_out(d: ChainDiff[HeaderFields] | None) -> Any:
    """``ChainDiff (HeaderFields TestBlock)``: rollback and suffix (oldest first)."""
    if d is None:
        return None
    assert isinstance(d, ChainDiff), d
    headers = []
    for f in d.get_suffix.to_oldest_first():
        assert isinstance(f, HeaderFields), f
        headers.append(
            {"slot": _int_out(f.slot), "hash": _int_out(f.hash), "block_no": _int_out(f.block_no)}
        )
    return {
        "rollback": _int_out(d.get_rollback),
        "suffix": {"anchor": _anchor_out(d.get_suffix.anchor), "headers": headers},
    }


def _path_out(p: VolPath | None) -> Any:
    if p is None:
        return None
    if isinstance(p, NotInVolatileDB):
        return {"tag": "NotInVolatileDB", "end": _real_point_out(p.point)}
    if isinstance(p, CompletelyInVolatileDB):
        return {
            "tag": "CompletelyInVolatileDB",
            "points": [_real_point_out(rp) for rp in p.points],
        }
    assert isinstance(p, PartiallyInVolatileDB), p
    return {
        "tag": "PartiallyInVolatileDB",
        "predecessor": _int_out(p.predecessor),
        "points": [_real_point_out(rp) for rp in p.points],
    }


def _candidates_out(cs: list[tuple[Any, ...]]) -> list[list[int]]:
    assert isinstance(cs, list), cs
    return [[_int_out(h) for h in c] for c in cs]


# --------------------------------------------------------------------------
# The replays
# --------------------------------------------------------------------------


def _run_is_reachable(c: dict[str, Any]) -> Any:
    infos = _block_infos(c["block_info"])
    got = is_reachable(
        infos.get,  # type: ignore[arg-type]
        _fragment(c["current_chain"]),
        _real_point(c["fork_tip"]),
        header_to_is_ebb=testblock.header_to_is_ebb,
    )
    return _chain_diff_out(got)


def _run_compute_path(c: dict[str, Any]) -> Any:
    infos = _block_infos(c["block_info"])
    got = compute_path(infos.get, _stream_from(c["from"]), _stream_to(c["to"]))  # type: ignore[arg-type]
    return _path_out(got)


def _run_maximal_candidates(c: dict[str, Any]) -> Any:
    got = maximal_candidates(
        _succs_of(c["successors"]),  # type: ignore[arg-type]
        c["size_limit"],
        _point(c["b"]),
    )
    return _candidates_out(got)


#: Per file: the replay and the field holding Haskell's answer (the meta's ``fields``).
RUNNERS: dict[str, tuple[Callable[[dict[str, Any]], Any], str]] = {
    "is_reachable": (_run_is_reachable, "is_reachable"),
    "is_reachable_extra": (_run_is_reachable, "is_reachable"),
    "compute_path": (_run_compute_path, "result"),
    "maximal_candidates": (_run_maximal_candidates, "result"),
}


def _cases(name: str) -> list[dict[str, Any]]:
    return load((OUT_DIR / f"{name}.jsonl").read_bytes())


def _meta(name: str) -> dict[str, Any]:
    return json.loads((OUT_DIR / f"{name}.meta.json").read_text())


def test_every_vector_file_is_replayed() -> None:
    """The four files of the exporter, 950 cases, and nothing else in the directory."""
    assert {s.name for s in SPECS} == set(CASE_COUNTS) == set(RUNNERS)
    on_disk = {p.name.removesuffix(".jsonl") for p in OUT_DIR.glob("*.jsonl")}
    assert on_disk == set(CASE_COUNTS)
    assert sum(CASE_COUNTS.values()) == 950


@pytest.mark.parametrize("name", list(CASE_COUNTS))
def test_vibe_agrees_with_haskell_on_every_case(name: str) -> None:
    cases = _cases(name)
    meta = _meta(name)
    spec = next(s for s in SPECS if s.name == name)
    # A truncated file fails here, before any case is compared.
    assert len(cases) == meta["cases"] == meta["generation"]["count"] == spec.count
    assert len(cases) == CASE_COUNTS[name]

    run, field = RUNNERS[name]
    assert field in meta["fields"]
    mismatches: list[str] = []
    for i, c in enumerate(cases):
        assert c["seed"] == meta["generation"]["seed0"] + i, (name, i, c["seed"])
        want = c[field]
        try:
            got = run(c)
        except Exception as e:  # Haskell never raised: an exception is a disagreement
            got = f"raised {type(e).__name__}: {e}"
        if got != want:
            mismatches.append(
                f"{name}[{i}] seed={c['seed']} size={c['size']}\n"
                f"  haskell: {json.dumps(want, sort_keys=True)}\n"
                f"  vibe:    {json.dumps(got, sort_keys=True)}"
            )
    assert not mismatches, (
        f"vibe disagrees with Haskell on {len(mismatches)} of {len(cases)} {name} cases; "
        f"first {min(SHOW, len(mismatches))}:\n" + "\n".join(mismatches[:SHOW])
    )
