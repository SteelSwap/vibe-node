"""Replay Haskell's ChainDB state-machine traces through vibe's opened ChainDB (m7.6.6a, m7.6.7b).

The traces (``tests/conformance/vectors/storage/chaindb-sm/``, pass 3 of the
storage-model traces, :mod:`vibe.tools.oracle.chaindb_sm_traces`) are command
sequences from Haskell's own ChainDB q-s-m generator
(``Test.Ouroboros.Storage.ChainDB.StateMachine``, ouroboros-consensus
5.5.0.0), with the response Haskell's real ChainDB was checked to give
(``real_ok``) and the model's selected chain after each step.
``chaindb_sm_replay.ChainDbReplay`` (next to this file) runs them as
Haskell's q-s-m does (StateMachine.hs:446-559): through the ``ChainDB`` and
``Internal`` records of vibe's ``openDBInternal``
(``storage/chain_db/impl.py``), with ``intAddBlockRunner`` in a linked
thread, so vibe's ``ChainSel`` puts the blocks in the VolatileDB, validates
them in a V2 LedgerDB over the TestBlock's ``ExtLedgerState`` and switches
``cdbChain`` and the followers; its comment block says how.

Every one of these responses must equal Haskell's:

* each ``AddBlock`` tip point (``blockProcessed``, StateMachine.hs:521-527);
* each ``GetCurrentChain``, ``GetTipPoint`` and ``GetTipBlock``;
* each ``GetIsValid`` under ``Eq IsValidResult`` (StateMachine.hs:676-692):
  a real "unknown" matches anything, a real answer must be the model's;
* each ``GetMaxSlotNo`` and ``GetBlockComponent``, and each
  ``GetGCedBlockComponent`` under ``Eq (MaybeGCedBlock blk)``
  (StateMachine.hs:603-620);
* each ``PersistBlks`` / ``PersistBlksThenGC`` (``intCopyToImmutableDB``
  then ``intGarbageCollect``), after which vibe's ImmutableDB must be the
  model's, and each ``Close``;
* each ``WipeVolatileDB`` tip, which is ``initialChainSelection`` from the
  ImmutableDB tip over an empty VolatileDB (STOR-IV-8);
* each ``UpdateLedgerSnapshots`` on a closed ChainDB (``ClosedDBError``);
  on an open one ``intTryTakeSnapshot`` is plan module 6.7c and the step is
  skipped, and counted;
* each follower and iterator response (the 6.5b/6.5c checks, now over the
  chain vibe selected), and the model's selected chain after every step.

Findings: CDB-01 (the running node's ChainDB is not Haskell's ChainSel),
CDB-11, CDB-14, STOR-IV-8; and, through the opened ChainDB, STOR-IV-1,
CDB-04, RUN-8, STOR-IV-M4 and CDB-18 (m7.6.7b).
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Iterator

import pytest
from storage.chaindb_sm_replay import (
    CHAIN_SEL_COMMANDS,
    SKIPPED_SNAPSHOT,
    case_at,
    case_refs,
    gced_block_eq,
    is_valid_result_eq,
    iterator_result_gced_eq,
    load_part,
    replay_chain_sel,
    stream_cases,
)

from vibe.tools.oracle import chaindb_sm_traces as sm

_FILES = sorted(sm.OUT_DIR.glob("*.jsonl")) if sm.OUT_DIR.exists() else []
pytestmark = pytest.mark.conformance  # frozen Haskell evidence: never skips (m7.0.15b audit)
_CASES = case_refs(_FILES)

#: Responses per command and tag over every case (``all``, ``followers`` and
#: ``iterators``), as counted when the traces were exported.
EXPECTED_RESPONSES = {
    "AddBlock Point": 10048,
    "AddBlock ClosedDBError": 4111,
    "GetCurrentChain Chain": 878,
    "GetIsValid IsValid": 847,
    "GetTipBlock MbBlock": 850,
    "GetTipPoint Point": 858,
    "WipeVolatileDB Point": 725,
}

#: Commands per name over every case, for the commands first checked through
#: the opened ChainDB (m7.6.7b).
EXPECTED_COMMANDS = {
    "GetMaxSlotNo": 1240,
    "GetBlockComponent": 1011,
    "GetGCedBlockComponent": 349,
    "UpdateLedgerSnapshots": 1251,
}


def _eq(kind: str, got: object, want: object) -> bool:
    if kind == "GetIsValid":
        return is_valid_result_eq(got, want)  # type: ignore[arg-type]
    if kind == "IteratorNextGCed":
        return iterator_result_gced_eq(got, want)  # type: ignore[arg-type]
    if kind == "GetGCedBlockComponent":
        return gced_block_eq(got, want)  # type: ignore[arg-type]
    return got == want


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
def test_chain_selection_responses_equal_haskell(case: sm.Case) -> None:
    """Every checked response of the case equals Haskell's, through vibe's opened ChainDB.

    Every ChainDB command of the case is checked; only an
    ``UpdateLedgerSnapshots`` on an open ChainDB is skipped (6.7c), and each
    skip is counted.
    """
    assert case.header["real_ok"], case.header
    checked: Counter[str] = Counter()
    results, skipped = asyncio.run(replay_chain_sel(case))
    for step, kind, got, want in results:
        assert _eq(kind, got, want), (case.header["seed"], step, kind, got, want)
        checked[kind] += 1
    in_case = Counter(s["cmd"]["cmd"] for s in case.steps)
    for kind in CHAIN_SEL_COMMANDS:
        assert checked[kind] == in_case[kind], (kind, checked[kind], in_case[kind])
    assert checked[SKIPPED_SNAPSHOT] == skipped
    assert checked["UpdateLedgerSnapshots"] + skipped == in_case["UpdateLedgerSnapshots"]
    closed_snapshots = sum(
        1
        for s in case.steps
        if s["cmd"]["cmd"] == "UpdateLedgerSnapshots" and "error" in s["resp"]
    )
    assert checked["UpdateLedgerSnapshots"] == closed_snapshots


def test_traces_hold_every_chain_selection_response() -> None:
    """The files hold the response counts the batches' coverage records (no truncation)."""
    resps: Counter[str] = Counter()
    cmds: Counter[str] = Counter()
    ids = []
    for case in stream_cases(_FILES):
        ids.append(str(case.header["case"]))
        for s in case.steps:
            name = s["cmd"]["cmd"]
            cmds[name] += 1
            if name in CHAIN_SEL_COMMANDS:
                tag = s["resp"].get("tag", s["resp"].get("error"))
                resps[f"{name} {tag}"] += 1
    for kind, n in EXPECTED_RESPONSES.items():
        assert resps[kind] == n, (kind, resps[kind], n)
    for name, n in EXPECTED_COMMANDS.items():
        assert cmds[name] == n, (name, cmds[name], n)
    # The parametrized refs are these cases, in this order.
    assert ids == [r.id.rsplit(":", 1)[1] for r in _CASES]
