"""Replay Haskell's ChainDB state-machine traces against vibe's iterators (m7.6.5c).

The same pass-3 traces and replay as the follower half
(``test_chaindb_follower_traces.py``; ``chaindb_sm_replay`` says how the
replay moves the ChainDB). Here every ``Stream``, ``IteratorNext``,
``IteratorNextGCed`` and ``IteratorClose`` response must equal Haskell's,
compared as Haskell's ``postcondition`` compares them
(StateMachine.hs:1647-1660, the real response first):

* ``Stream``: ``Iter`` (under the model's iterator id), ``UnknownRange``
  or the error (``ClosedDBError``, ``InvalidIteratorRange`` with its bounds),
  exactly;
* ``IteratorNext``: the ``IteratorResult`` with every component (the raw
  block and header bytes are Haskell's), or ``IteratorExhausted``, exactly;
* ``IteratorNextGCed`` (the generator's command when the next block may have
  been garbage-collected, ``garbageCollectableIteratorNext``,
  StateMachine.hs:1464-1475): ``Eq (IteratorResultGCed blk)``
  (StateMachine.hs:640-656), which is exact unless the model answers
  ``IteratorBlockGCed`` (:func:`~chaindb_sm_replay.iterator_result_gced_eq`);
* ``IteratorClose``: ``Unit``.

The ``iterators`` batch is drawn for this replay: of Haskell's generated
cases it keeps those where an iterator reads a block after a VolatileDB
garbage collection (``chaindb_sm_traces.iterator_relevant``), the
condition for the GC and retry branches of ``implIteratorNext``
(Iterator.hs:645-792). ``test_iterator_branches_reached`` checks, from the
iterator's own trace events, that the replay takes them.

What the traces cannot check: Haskell's ``Eq`` accepts any real answer where
the model answers ``IteratorBlockGCed`` (the model forgets a dead-fork block
at once; the real VolatileDB deletes whole files), so where vibe answers
``IteratorBlockGCed`` itself (``BlockGCedFromVolatileDB``) the model also
said ``IteratorBlockGCed`` and the answer is only checked loosely. The
branch of ``nextInImmutableDBRetry`` that reaches the ImmutableDB tip with
points left (``DoneAfter`` with a non-empty rest, Iterator.hs:766-778) is not
reached by any trace. Both keep their code-derived unit tests
(``packages/vibe-cardano/tests/storage/chain_db/test_iterator.py``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from storage.chaindb_sm_replay import (
    ITERATOR_COMMANDS,
    Replay,
    case_at,
    case_refs,
    iterator_result_gced_eq,
    load_part,
)

from vibe.cardano.storage.chain_db.iterator_impl import (
    BlockGCedFromVolatileDB,
    BlockMissingFromVolatileDB,
    BlockWasCopiedToImmutableDB,
    StreamFromBoth,
    StreamFromImmutableDB,
    StreamFromVolatileDB,
    SwitchBackToVolatileDB,
)
from vibe.tools.oracle import chaindb_sm_traces as sm

REPO = Path(__file__).resolve().parents[3]
VENDOR = REPO / "vendor/ouroboros-consensus"

_FILES = sorted(sm.OUT_DIR.glob("*.jsonl")) if sm.OUT_DIR.exists() else []
pytestmark = pytest.mark.conformance  # frozen Haskell evidence: never skips (m7.0.15b audit)

_CASES = case_refs(_FILES, ITERATOR_COMMANDS)


@pytest.fixture
def case(request: pytest.FixtureRequest) -> sm.Case:
    """The case a parametrized id names, loaded from its part file."""
    return case_at(request.param)


@pytest.fixture(scope="module", autouse=True)
def _drop_loaded_part() -> Iterator[None]:
    """Free the last part file loaded once the module is done."""
    yield
    load_part.cache_clear()


def _resp_kind(name: str, resp: dict[str, Any]) -> str:
    if "error" in resp:
        return f"{name} {resp['error']}"
    if "result" in resp:
        return f"{name} {resp['result']['tag']}"
    if "range" in resp:
        return f"{name} UnknownRange/{resp['range']['tag']}"
    return f"{name} {resp['tag']}"


def replay(case: sm.Case) -> tuple[Counter[str], list[Any]]:
    """Replay one case, checking every iterator response; the kinds checked and vibe's iterator events."""
    assert case.header["real_ok"], case.header

    async def run() -> tuple[Counter[str], list[Any]]:
        r = Replay(case.header)
        kinds: Counter[str] = Counter()
        for s in case.steps:
            res = await r.step(s)
            name = s["cmd"]["cmd"]
            if res is None or name not in ITERATOR_COMMANDS:
                continue
            got, want = res
            if name == "IteratorNextGCed":
                assert iterator_result_gced_eq(got, want), (s["step"], s["cmd"], got, want)
                if got != want:
                    kinds["IteratorNextGCed lenient"] += 1
            else:
                assert got == want, (s["step"], s["cmd"], got, want)
            kinds[_resp_kind(name, want)] += 1
        return kinds, r.iterator_events

    return asyncio.run(run())


@pytest.mark.parametrize(("case"), _CASES, ids=[r.id for r in _CASES], indirect=True)
def test_iterator_responses_equal_haskell(case: sm.Case) -> None:
    """Every iterator response of the case equals Haskell's (the model's, which the real ChainDB gave)."""
    replay(case)


def _iterator_batch() -> sm.Batch:
    return next(b for b in sm.BATCHES if b.name == "iterators")


def test_iterator_branches_reached() -> None:
    """The iterator batch takes every branch of ``newIterator`` and ``implIteratorNext``.

    Read from vibe's own ``TraceIteratorEvent`` s (Impl/Types.hs:1090-1122),
    which mark the plan (``StreamFromImmutableDB``, ``StreamFromVolatileDB``,
    ``StreamFromBoth``, Iterator.hs:352-433) and the GC and retry branches:
    a block missing from the VolatileDB (``BlockMissingFromVolatileDB``,
    :660-662), found in the ImmutableDB (``BlockWasCopiedToImmutableDB``,
    :757, :770), the switch back (``SwitchBackToVolatileDB``, :777, :789) and
    a block in neither (``BlockGCedFromVolatileDB``, :692, :782). Each case's
    responses are also checked against Haskell's, so a branch counts only
    where Haskell agreed with what it gave (for ``BlockGCedFromVolatileDB``
    only loosely: see the module docstring).
    """
    batch = _iterator_batch()
    events: Counter[str] = Counter()
    kinds: Counter[str] = Counter()
    for f in sm.batch_files(batch):
        for c in sm.load(f.read_bytes()):
            k, evs = replay(c)
            kinds.update(k)
            events.update(type(e).__name__ for e in evs)
    for ev in (
        StreamFromImmutableDB,
        StreamFromVolatileDB,
        StreamFromBoth,
        BlockMissingFromVolatileDB,
        BlockWasCopiedToImmutableDB,
        SwitchBackToVolatileDB,
        BlockGCedFromVolatileDB,
    ):
        assert events[ev.__name__] > 0, (ev.__name__, events)
    for kind in (
        "Stream Iter",
        "Stream ClosedDBError",
        "Stream InvalidIteratorRange",
        "IteratorNext IteratorResult",
        "IteratorNextGCed IteratorResult",
        "IteratorNextGCed IteratorExhausted",
        "IteratorClose Unit",
    ):
        assert kinds[kind] > 0, (kind, kinds)


def test_vendored_iterator_modules_match_the_meta() -> None:
    """The iterator batch's extra modules (Impl/Iterator.hs, VolatileDB/Impl.hs) are the vendored ones."""
    meta = json.loads(_iterator_batch().meta_path.read_text())
    for rel, digest in sm.ITERATOR_MODULES.items():
        assert meta["haskell"]["modules"][rel] == digest, rel
        assert hashlib.sha256((VENDOR / rel).read_bytes()).hexdigest() == digest, rel
