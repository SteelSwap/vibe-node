"""The ChainDB ``Paths`` vectors exported from Haskell load and are self-consistent.

Plan module 0.10b exports Haskell's own storage-test models as JSONL
(``vibe.tools.oracle.storage_traces``; ``infra/ledger-oracle/README.md``,
"Storage-model traces"): ``is_reachable``, ``is_reachable_extra``,
``compute_path`` and ``maximal_candidates`` under ``tests/conformance/vectors/storage/chaindb-paths/``.

These tests need no Docker and run in the default selection. They check only
that the files are what their meta says (counts, seeds, hashes, coverage,
the pinned exporter image), that every case has the documented JSON form,
and that Haskell's answers are consistent with their own inputs (for
example ``prop_isReachable``: ``isReachable`` equals the expected fork in
every case). They do not run vibe's code: the replay of these vectors
against ``vibe.cardano.storage.chain_db.paths`` belongs to the consumer,
PR #214 (module 6.2).
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.oracle.storage_traces import (
    OUT_DIR,
    PATHS_LIB,
    PATHS_LIB_SHA256,
    PATHS_TEST,
    PATHS_TEST_SHA256,
    PINNED_IMAGES,
    SPECS,
    Spec,
    coverage,
    is_pinned,
    load,
    meta_for,
    predecessor_walk,
)

ROOT = Path(__file__).resolve().parents[3]
CONSENSUS = ROOT / "vendor" / "ouroboros-consensus"
SPEC_IDS = [s.name for s in SPECS]


def _files(spec: Spec) -> tuple[bytes, dict[str, Any]]:
    data = (OUT_DIR / f"{spec.name}.jsonl").read_bytes()
    meta = json.loads((OUT_DIR / f"{spec.name}.meta.json").read_text())
    return data, meta


def _spec(name: str) -> Spec:
    return next(s for s in SPECS if s.name == name)


# --------------------------------------------------------------------------
# The JSON form (storage_traces.JSON_FORM)
# --------------------------------------------------------------------------


def _int(x: Any) -> int:
    assert isinstance(x, int) and not isinstance(x, bool), x
    return x


def _nat(x: Any) -> int:
    assert _int(x) >= 0, x
    return x


def _hash(x: Any) -> int:
    assert -(2**63) <= _int(x) < 2**63, x
    return x


def _keys(x: Any, keys: set[str]) -> dict[str, Any]:
    assert isinstance(x, dict) and set(x) == keys, x
    return x


def _chain_hash(x: Any) -> None:
    if x != "genesis":
        _hash(x)


def _real_point(x: Any) -> None:
    p = _keys(x, {"slot", "hash"})
    _nat(p["slot"])
    _hash(p["hash"])


def _point(x: Any) -> None:
    if x != "origin":
        _real_point(x)


def _anchor(x: Any) -> None:
    if x != "genesis":
        a = _keys(x, {"slot", "hash", "block_no"})
        _nat(a["slot"])
        _hash(a["hash"])
        _nat(a["block_no"])


def _header(x: Any) -> None:
    h = _keys(x, {"hash", "prev", "body_hash", "slot", "block_no", "chain_length", "ebb"})
    _hash(h["hash"])
    _chain_hash(h["prev"])
    _hash(h["body_hash"])
    _nat(h["slot"])
    _nat(h["block_no"])
    assert _int(h["chain_length"]) >= 1
    if h["ebb"] is not None:
        _nat(h["ebb"])


def _block_info(xs: Any) -> dict[int, dict[str, Any]]:
    assert isinstance(xs, list)
    out: dict[int, dict[str, Any]] = {}
    for x in xs:
        b = _keys(
            x, {"hash", "slot", "block_no", "prev", "is_ebb", "header_offset", "header_size"}
        )
        _hash(b["hash"])
        _nat(b["slot"])
        _nat(b["block_no"])
        _chain_hash(b["prev"])
        assert isinstance(b["is_ebb"], bool)
        assert 0 <= _int(b["header_offset"]) < 2**16 and 0 <= _int(b["header_size"]) < 2**16
        out[b["hash"]] = b
    hashes = [b["hash"] for b in xs]
    assert hashes == sorted(set(hashes)), "block_info is Map.elems: ascending, unique hashes"
    return out


def _fragment(x: Any) -> None:
    f = _keys(x, {"anchor", "headers"})
    _anchor(f["anchor"])
    prev: Any = "genesis" if f["anchor"] == "genesis" else f["anchor"]["hash"]
    for h in f["headers"]:
        _header(h)
        assert h["prev"] == prev, "fragment headers fit onto the anchor and each other"
        prev = h["hash"]


def _chain_diff(x: Any) -> None:
    if x is None:
        return
    d = _keys(x, {"rollback", "suffix"})
    _nat(d["rollback"])
    s = _keys(d["suffix"], {"anchor", "headers"})
    _anchor(s["anchor"])
    for h in s["headers"]:
        f = _keys(h, {"slot", "hash", "block_no"})
        _nat(f["slot"])
        _hash(f["hash"])
        _nat(f["block_no"])


def _stream_from(x: Any) -> None:
    assert isinstance(x, dict) and len(x) == 1, x
    if "inclusive" in x:
        _real_point(x["inclusive"])
    else:
        _point(_keys(x, {"exclusive"})["exclusive"])


def _path(x: Any) -> None:
    if x is None:
        return
    tag = x.get("tag")
    if tag == "NotInVolatileDB":
        _real_point(_keys(x, {"tag", "end"})["end"])
        return
    keys = {"tag", "points"} | ({"predecessor"} if tag == "PartiallyInVolatileDB" else set())
    assert tag in ("CompletelyInVolatileDB", "PartiallyInVolatileDB"), x
    p = _keys(x, keys)
    if tag == "PartiallyInVolatileDB":
        _hash(p["predecessor"])
    for rp in p["points"]:
        _real_point(rp)


def _seed_size(spec: Spec, i: int, c: dict[str, Any]) -> None:
    assert c["seed"] == spec.seed0 + i and c["size"] == i % spec.sizes, (i, c["seed"], c["size"])


# --------------------------------------------------------------------------
# Files and metas
# --------------------------------------------------------------------------


@pytest.mark.parametrize("spec", SPECS, ids=SPEC_IDS)
def test_meta_describes_the_file(spec: Spec) -> None:
    data, meta = _files(spec)
    assert data.endswith(b"\n") and data.count(b"\n") == spec.count == meta["cases"]
    assert meta["sha256"] == hashlib.sha256(data).hexdigest()
    assert is_pinned(meta["exporter"]["image_id"]), "exported by a pinned storage-traces build"
    version = {
        "compiler": meta["exporter"]["compiler"],
        "packages": meta["exporter"]["packages"],
    }
    # The whole meta is a function of the file, the spec and the exporter.
    assert meta == meta_for(spec, data, meta["exporter"]["image_id"], version)
    assert meta["exporter"]["compiler"] == "ghc 9.6.7"
    assert meta["exporter"]["packages"]["ouroboros-consensus"] == "5.5.0.0"
    assert meta["exporter"]["packages"]["ouroboros-network"] == "2.1.1.0"


@pytest.mark.parametrize("spec", SPECS, ids=SPEC_IDS)
def test_one_compact_sorted_object_per_line(spec: Spec) -> None:
    data, _ = _files(spec)
    for line in data.decode().splitlines():
        obj = json.loads(line)
        assert json.dumps(obj, separators=(",", ":"), sort_keys=True) == line


def test_vendored_haskell_sources_match_the_exported_build() -> None:
    """The exporter compiled the 5.5.0.0 tarball's modules; vendor/ at the pin has the same bytes."""
    for rel, want in ((PATHS_TEST, PATHS_TEST_SHA256), (PATHS_LIB, PATHS_LIB_SHA256)):
        path = CONSENSUS / rel
        assert path.exists(), (
            f"{path} missing: git submodule update --init vendor/ouroboros-consensus"
        )
        assert hashlib.sha256(path.read_bytes()).hexdigest() == want, rel


def test_dockerfile_and_readme_carry_the_same_pins() -> None:
    """The hash the image build checks and the pinned IDs are written down once each place."""
    oracle = ROOT / "infra" / "ledger-oracle"
    assert f"ARG PATHS_TEST_SHA256={PATHS_TEST_SHA256}\n" in (oracle / "Dockerfile").read_text()
    readme = (oracle / "README.md").read_text()
    for pin in PINNED_IMAGES:
        assert pin.manifest_digest in readme and pin.config_digest in readme


# --------------------------------------------------------------------------
# Per-file schema and self-consistency
# --------------------------------------------------------------------------


def test_is_reachable_cases() -> None:
    spec = _spec("is_reachable")
    cases = load(_files(spec)[0])
    for i, c in enumerate(cases):
        _keys(
            c,
            {
                "seed",
                "size",
                "current_chain",
                "fork_tip",
                "block_info",
                "expected",
                "is_reachable",
                "property_holds",
            },
        )
        _seed_size(spec, i, c)
        _fragment(c["current_chain"])
        _real_point(c["fork_tip"])
        infos = _block_info(c["block_info"])
        _chain_diff(c["expected"])
        _chain_diff(c["is_reachable"])
        # prop_isReachable holds for Haskell on every exported case.
        assert c["property_holds"] is True and c["is_reachable"] == c["expected"], i
        # The generator puts the current chain into the VolatileDB.
        assert all(h["hash"] in infos for h in c["current_chain"]["headers"]), i
        if c["expected"] is not None:
            hdrs = c["expected"]["suffix"]["headers"]
            assert c["expected"]["rollback"] <= len(c["current_chain"]["headers"]), i
            if hdrs:
                assert hdrs[-1]["hash"] == c["fork_tip"]["hash"], "P is the suffix's last point"


def test_is_reachable_extra_cases() -> None:
    """The isReachable inputs Haskell's own Arbitrary never makes (blocks missing, deep forks)."""
    spec = _spec("is_reachable_extra")
    cases = load(_files(spec)[0])
    for i, c in enumerate(cases):
        _keys(c, {"seed", "size", "current_chain", "fork_tip", "block_info", "is_reachable"})
        _seed_size(spec, i, c)
        _fragment(c["current_chain"])
        _real_point(c["fork_tip"])
        infos = _block_info(c["block_info"])
        _chain_diff(c["is_reachable"])
        walk = predecessor_walk(infos, c["fork_tip"]["hash"])
        if walk is None:
            # Paths.hs:420-422: P not in the VolatileDB is unreachable.
            assert c["is_reachable"] is None, i
            continue
        blocks, stop = walk
        chain = c["current_chain"]
        on_chain = {h["hash"] for h in chain["headers"]}
        if chain["anchor"] != "genesis":
            on_chain.add(chain["anchor"]["hash"])
        if not on_chain & ({b["hash"] for b in blocks} | {stop}) and not (
            stop == "genesis" and chain["anchor"] == "genesis"
        ):
            # A ChainDiff is anchored at a block of the chain (or its anchor):
            # without one on P's predecessor walk there is none.
            assert c["is_reachable"] is None, i
        d = c["is_reachable"]
        if d is not None:
            assert d["rollback"] <= len(chain["headers"]), i
            if d["suffix"]["headers"]:
                assert d["suffix"]["headers"][-1]["hash"] == c["fork_tip"]["hash"], i


def test_compute_path_cases() -> None:
    spec = _spec("compute_path")
    cases = load(_files(spec)[0])
    for i, c in enumerate(cases):
        _keys(c, {"seed", "size", "block_info", "from", "to", "result"})
        _seed_size(spec, i, c)
        infos = _block_info(c["block_info"])
        _stream_from(c["from"])
        end = _keys(c["to"], {"inclusive"})["inclusive"]
        _real_point(end)
        _path(c["result"])
        r = c["result"]
        # Paths.hs:154-155: NotInVolatileDB exactly when the end hash is not stored.
        assert (end["hash"] not in infos) == (r is not None and r["tag"] == "NotInVolatileDB"), i
        if r is not None and r["tag"] == "NotInVolatileDB":
            assert r["end"] == end
        elif r is not None:
            for rp in r["points"]:
                assert infos[rp["hash"]]["slot"] == rp["slot"], "path points are stored blocks"
            if r["points"]:
                assert r["points"][-1]["hash"] == end["hash"], "the path ends at the end point"


def test_maximal_candidates_cases() -> None:
    spec = _spec("maximal_candidates")
    cases = load(_files(spec)[0])
    for i, c in enumerate(cases):
        _keys(c, {"seed", "size", "block_info", "successors", "b", "size_limit", "result"})
        _seed_size(spec, i, c)
        infos = _block_info(c["block_info"])
        _point(c["b"])
        if c["b"] != "origin":
            assert infos[c["b"]["hash"]]["slot"] == c["b"]["slot"], "precondition: B is stored"
        if c["size_limit"] is not None:
            _nat(c["size_limit"])
        # successors is block_info's successor index, in Map order.
        succ: dict[Any, list[int]] = defaultdict(list)
        for b in c["block_info"]:
            succ[b["prev"]].append(b["hash"])
        keys = sorted(succ, key=lambda k: (k != "genesis", 0 if k == "genesis" else k))
        assert c["successors"] == [{"prev": k, "succs": sorted(succ[k])} for k in keys], i
        start = "genesis" if c["b"] == "origin" else c["b"]["hash"]
        for cand in c["result"]:
            assert cand and all(_hash(h) in infos for h in cand)
            if c["size_limit"] is not None:
                assert len(cand) <= c["size_limit"]
            prev = start
            for h in cand:
                assert h in succ.get(prev, []), "each hash is a successor of the previous one"
                prev = h


# --------------------------------------------------------------------------
# Coverage: the meta's summary is recomputed, and the corner cases are there
# --------------------------------------------------------------------------


@pytest.mark.parametrize("spec", SPECS, ids=SPEC_IDS)
def test_coverage_matches_meta(spec: Spec) -> None:
    data, meta = _files(spec)
    assert meta["coverage"] == coverage(spec.name, load(data))


def test_corner_cases_are_covered() -> None:
    cov = {s.name: _files(s)[1]["coverage"] for s in SPECS}
    r = cov["is_reachable"]
    assert r["property_holds"] == r["cases"]
    for key in (
        "reachable",
        "unreachable",
        "current_chain_anchored_at_genesis",
        "current_chain_empty",
        "fork_anchored_at_genesis",
        "rollback_zero",
        "rollback_whole_chain",
        "fork_shorter_than_rollback",
        "fork_suffix_empty",
        "fork_tip_is_ebb",
        "ebb_on_current_chain",
    ):
        assert r[key] > 0, key
    assert r["max_rollback"] >= 50 and r["max_current_chain"] >= 90
    x = cov["is_reachable_extra"]
    # The isReachable branches (Paths.hs:445-482) Haskell's own Arbitrary
    # never reaches: P not stored; the walk stops at the missing anchor or
    # chain block (StoppedAt, both outcomes); it passes below the anchor (a
    # fork deeper than the fragment); it reaches genesis, the chain does not.
    for key in (
        "reachable",
        "unreachable",
        "fork_tip_not_stored",
        "stops_at_anchor",
        "stops_at_anchor_reachable",
        "stops_at_chain_header",
        "stops_at_chain_header_reachable",
        "stops_below_chain_unreachable",
        "passes_below_anchor_unreachable",
        "reaches_genesis_anchor_not_genesis_unreachable",
        "reaches_genesis_anchor_block_zero_unreachable",
    ):
        assert x[key] > 0, key
    p = cov["compute_path"]
    assert set(p["result"]) == {
        "Nothing",
        "NotInVolatileDB",
        "CompletelyInVolatileDB",
        "PartiallyInVolatileDB",
    }
    assert set(p["from"]) == {"inclusive", "exclusive_origin", "exclusive_block"}
    assert p["empty_point_list"] > 0
    m = cov["maximal_candidates"]
    # Impl/Paths.hs:85-99: the size limit trims after the walk, so trimmed
    # candidates can repeat (Haskell keeps the duplicates), and the order is
    # the depth-first walk over ascending successor sets, not by length.
    for key in (
        "b_origin",
        "size_limit_zero",
        "size_limit_trims",
        "duplicate_candidates",
        "equal_length_candidates",
        "not_sorted_by_length",
        "no_candidates",
        "one_candidate",
    ):
        assert m[key] > 0, key
    assert m["several_candidates"] > 0 and m["max_candidates"] >= 3
