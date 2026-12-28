"""Replay Haskell's ChainDB state-machine traces over vibe's copy, GC and queries (m7.6.7a).

The pass-3 traces (``tests/conformance/vectors/storage/chaindb-sm/``,
:mod:`vibe.tools.oracle.chaindb_sm_traces`) record Haskell's own q-s-m
command sequences with the model's responses and the model's ImmutableDB
after every step; every case's real ChainDB passed ``prop_sequential``
(``real_ok``). :class:`~chaindb_sm_background.BackgroundReplay` runs them over
vibe's ``ChainDbEnv`` with vibe's ``copyToImmutableDB`` and
``garbageCollectBlocks`` (``persistBlks``, StateMachine.hs:553-559), and
checks, as Haskell's ``postcondition`` does (StateMachine.hs:1647-1660):

* after every ``PersistBlks`` / ``PersistBlksThenGC``, vibe's ImmutableDB
  holds exactly the model's ``immutableDbChain``: only the selected chain's
  blocks, in order (findings STOR-IV-1, CDB-04, RUN-8);
* ``GetCurrentChain``, ``GetTipBlock``, ``GetTipPoint``, ``GetMaxSlotNo`` and
  ``GetBlockComponent`` equal the model's answers, ``GetGCedBlockComponent``
  under ``Eq (MaybeGCedBlock blk)``, the errors (``ClosedDBError``) too;
* after every step, ``cdbChain`` is anchored at the ImmutableDB tip
  (``getTipAnchor``, block number included: STOR-IV-M4, CDB-18), and no
  block of the selected chain after it has been garbage-collected;
* the follower and iterator responses still equal Haskell's (the follower
  and iterator replays' checks, now over the ``ChainDbEnv`` views).

``GetIsValid`` is not answered: it needs chain selection's ``cdbInvalid``
and the LedgerDB (plan modules 6.6, 6.7b).
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Iterator
from typing import Any

import pytest
from storage.chaindb_sm_background import QUERIES, BackgroundReplay, Stats
from storage.chaindb_sm_replay import (
    FOLLOWER_COMMANDS,
    ITERATOR_COMMANDS,
    case_at,
    case_refs,
    iterator_result_gced_eq,
    load_part,
)

from vibe.tools.oracle import chaindb_sm_traces as sm

_FILES = sorted(sm.OUT_DIR.glob("*.jsonl")) if sm.OUT_DIR.exists() else []
pytestmark = pytest.mark.conformance  # frozen Haskell evidence: never skips (m7.0.15b audit)

_CASES = case_refs(_FILES, ("PersistBlks", "PersistBlksThenGC", *QUERIES))


@pytest.fixture
def case(request: pytest.FixtureRequest) -> sm.Case:
    """The case a parametrized id names, loaded from its part file."""
    return case_at(request.param)


@pytest.fixture(scope="module", autouse=True)
def _drop_loaded_part() -> Iterator[None]:
    """Free the last part file loaded once the module is done."""
    yield
    load_part.cache_clear()


def replay(case: sm.Case) -> tuple[Stats, Counter[str]]:
    """Replay one case with every check; what it reached and the response kinds compared."""
    assert case.header["real_ok"], case.header

    async def run() -> tuple[Stats, Counter[str]]:
        r = BackgroundReplay(case.header)
        kinds: Counter[str] = Counter()
        for s in case.steps:
            res = await r.step(s)
            if res is None:
                continue
            name = s["cmd"]["cmd"]
            got, want = res
            if name in QUERIES:
                assert BackgroundReplay.answers_equal(name, got, want), (
                    s["step"],
                    s["cmd"],
                    got,
                    want,
                )
                if got != want:
                    kinds[f"{name} lenient"] += 1
            elif name == "IteratorNextGCed":
                assert iterator_result_gced_eq(got, want), (s["step"], s["cmd"], got, want)
            else:
                assert name in (*FOLLOWER_COMMANDS, *ITERATOR_COMMANDS), name
                assert got == want, (s["step"], s["cmd"], got, want)
            kinds[f"{name} {want.get('error', want.get('tag'))}"] += 1
        return r.stats, kinds

    return asyncio.run(run())


@pytest.mark.parametrize("case", _CASES, ids=[r.id for r in _CASES], indirect=True)
def test_background_and_queries_equal_haskell(case: sm.Case) -> None:
    """The case's ImmutableDB, queries, anchors and follower/iterator answers equal Haskell's."""
    replay(case)


def test_background_branches_reached() -> None:
    """The traces copy blocks, collect garbage, fork at copied heights and ask every query.

    A fork at a copied height (another VolatileDB block with the same block
    number as one copied) is where copying by block number could pick the
    wrong block (the pre-M7.6.7 behaviour); the selected chain's block is
    the one the model's ImmutableDB holds.
    """
    total = Stats()
    kinds: Counter[str] = Counter()
    for ref in _CASES:
        st, k = replay(case_at(ref))
        total.copies += st.copies
        total.copied_blocks += st.copied_blocks
        total.gcs += st.gcs
        total.competing_at_copied_height += st.competing_at_copied_height
        total.ebb_anchors += st.ebb_anchors
        for q, n in st.queries.items():
            total.queries[q] = total.queries.get(q, 0) + n
        kinds.update(k)
    assert total.copied_blocks > 0 and total.gcs > 0
    assert total.competing_at_copied_height > 0
    assert total.ebb_anchors > 0
    for q in QUERIES:
        assert total.queries.get(q, 0) > 0, q
        assert kinds[f"{q} ClosedDBError"] > 0, (q, kinds)
    for kind in (
        "GetTipBlock MbBlock",
        "GetBlockComponent MbAllComponents",
        "GetGCedBlockComponent MbGCedAllComponents",
        "GetCurrentChain Chain",
        "GetMaxSlotNo MaxSlot",
        "GetTipPoint Point",
    ):
        assert kinds[kind] > 0, (kind, kinds)


def _stats_repr(st: Stats) -> dict[str, Any]:  # pragma: no cover - debugging aid
    return {
        "copies": st.copies,
        "copied_blocks": st.copied_blocks,
        "gcs": st.gcs,
        "competing": st.competing_at_copied_height,
        "ebb_anchors": st.ebb_anchors,
        "queries": st.queries,
    }
