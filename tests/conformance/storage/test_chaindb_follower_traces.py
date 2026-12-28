"""Replay Haskell's ChainDB state-machine traces against vibe's followers (m7.6.5b).

The traces (``tests/conformance/vectors/storage/chaindb-sm/``, pass 3 of the
storage-model traces, :mod:`vibe.tools.oracle.chaindb_sm_traces`) are
command sequences from Haskell's own ChainDB q-s-m generator
(``Test.Ouroboros.Storage.ChainDB.StateMachine``, ouroboros-consensus
5.5.0.0), each step with the model's response (the response Haskell's real
ChainDB is checked to give) and the model's selected chain and ImmutableDB
after it. ``chaindb_sm_replay`` (next to this file, shared with the iterator
replay) runs them over vibe's ImmutableDB, VolatileDB, followers and
iterators, moving the rest of the ChainDB as Haskell's does; its docstring
says how.

Every ``NewFollower``, ``FollowerInstruction``, ``FollowerForward`` and
``FollowerClose`` response must equal Haskell's, components included (the
raw header bytes are Haskell's).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from storage.chaindb_sm_replay import FOLLOWER_COMMANDS, Replay, case_at, case_refs, load_part

from vibe.tools.oracle import chaindb_sm_traces as sm

REPO = Path(__file__).resolve().parents[3]
VENDOR = REPO / "vendor/ouroboros-consensus"

_FILES = sorted(sm.OUT_DIR.glob("*.jsonl")) if sm.OUT_DIR.exists() else []
pytestmark = pytest.mark.conformance  # frozen Haskell evidence: never skips (m7.0.15b audit)

_CASES = case_refs(_FILES)


@pytest.fixture
def case(request: pytest.FixtureRequest) -> sm.Case:
    """The case a parametrized id names, loaded from its part file."""
    return case_at(request.param)


@pytest.fixture(scope="module", autouse=True)
def _drop_loaded_part() -> Iterator[None]:
    """Free the last part file loaded once the module is done."""
    yield
    load_part.cache_clear()


@pytest.mark.parametrize(("case"), _CASES, ids=[r.id for r in _CASES], indirect=True)
def test_follower_responses_equal_haskell(case: sm.Case) -> None:
    """Every follower response of the case equals Haskell's (the model's, which the real ChainDB gave)."""
    assert case.header["real_ok"], case.header

    async def run() -> int:
        r = Replay(case.header)
        n = 0
        for s in case.steps:
            res = await r.step(s)
            if res is not None and s["cmd"]["cmd"] in FOLLOWER_COMMANDS:
                got, want = res
                assert got == want, (s["step"], s["cmd"], got, want)
                n += 1
        return n

    asyncio.run(run())


# ---------------------------------------------------------------------------
# The files themselves
# ---------------------------------------------------------------------------


def test_vendored_haskell_modules_match_the_exporter() -> None:
    """The modules the image compiled are the vendored ones at the 5.5.0.0 pin."""
    for rel, digest in sm.HASKELL_MODULES.items():
        assert hashlib.sha256((VENDOR / rel).read_bytes()).hexdigest() == digest, rel


@pytest.mark.parametrize("batch", sm.BATCHES, ids=[b.name for b in sm.BATCHES])
def test_meta_matches_files(batch: sm.Batch) -> None:
    """Each batch's meta names its files' SHA-256 and its coverage, recomputed here."""
    meta = json.loads(batch.meta_path.read_text())
    files = {f.name: f.read_bytes() for f in sm.batch_files(batch)}
    assert meta["files"] == {n: hashlib.sha256(d).hexdigest() for n, d in sorted(files.items())}
    cases = [c for d in files.values() for c in sm.load(d)]
    assert meta["coverage"] == sm.coverage(cases)
    assert all(sm.kept(batch, c) for c in cases)
    assert meta["exporter"]["image_id"] in {
        d for p in sm.PINNED_IMAGES for d in (p.manifest_digest, p.config_digest)
    }
    assert meta["generation"]["seed0"] == batch.seed0
    assert meta["generation"]["count"] == batch.count


def test_traces_reach_every_follower_response() -> None:
    """The follower batch has each kind of follower answer Haskell gives."""
    meta = json.loads(sm.BATCHES[1].meta_path.read_text())
    resps = meta["coverage"]["responses"]
    for kind in (
        "NewFollower Flr",
        "NewFollower ClosedDBError",
        "FollowerInstruction MbChainUpdate/RollBack",
        "FollowerInstruction MbChainUpdate/AddBlock",
        "FollowerInstruction MbChainUpdate/Nothing",
        "FollowerInstruction ClosedFollowerError",
        "FollowerForward MbPoint/Just",
        "FollowerForward MbPoint/Nothing",
        "FollowerForward ClosedFollowerError",
        "FollowerClose Unit",
    ):
        assert resps.get(kind, 0) > 0, kind
