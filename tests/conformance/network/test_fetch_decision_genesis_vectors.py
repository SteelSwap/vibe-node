"""Replay Haskell's own Genesis block-fetch decisions (M7.7.16a; vectors from M7.0.16 T8).

The vectors are the M7.0.16 ``genesis-traces`` family ``fetch-genesis``
(``tests/conformance/vectors/genesis/fetch-genesis.jsonl``, README "Fields per
family", **fetch-genesis**): 200 generated decision inputs and what
ouroboros-network 2.1.1.0's ``fetchDecisionsGenesisM``
(``Ouroboros/Network/BlockFetch/Decision/Genesis.hs:162-233``, f4bf3dd0)
returned for each under IOSim, one decision-loop round at the case's
``now`` (``infra/ledger-oracle/genesis-traces/app/GenesisTraces/FetchGenesis.hs``).
This test runs
:func:`vibe.cardano.network.blockfetch_decision_genesis.fetch_decisions_genesis_m`
on the same inputs and compares the whole answer with ``==`` on every row:
the decisions in the order the function returns them, every ``PeersOrder``
written, every ``demoteCSJDynamo`` call and the trace. The hand-traced unit
tests are ``packages/vibe-cardano/tests/network/test_blockfetch_decision_genesis.py``.

The case form is the M7.7.10 fetch-decision case
(:class:`test_fetch_decision_vectors.Case`) without ``mode`` (the Genesis
decision has none; the Praos mode the base class reads is not used) and with
``comparison`` always ``"praos"``, plus ``policy.grace_period`` (ps, the
policy's ``bulkSyncGracePeriod``), ``now`` (ps), ``starvation``
(``"ongoing"`` or ``{"ended_at": ps}``) and ``peers_order``. The answer
writes a ``FetchDeclineConcurrencyLimit``'s mode as ``"GenesisFetchMode"``
or the Praos mode's name, a ``PeersOrder`` as ``{current, all, start}`` with
``start`` in picoseconds, and each trace event as Haskell's ``show``
(``deriving Show`` of ``TraceDecisionEvent``, Decision/Trace.hs:7-9).
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_fetch_decision_vectors as fdv  # noqa: E402

from vibe.cardano.network.blockfetch.consensus_interface import (  # noqa: E402
    ChainSelStarvationEndedAt,
    ChainSelStarvationOngoing,
    GenesisFetchMode,
)
from vibe.cardano.network.blockfetch_decision import (  # noqa: E402
    FetchDecline,
    FetchDeclineConcurrencyLimit,
)
from vibe.cardano.network.blockfetch_decision_genesis import (  # noqa: E402
    fetch_decisions_genesis_m,
)
from vibe.cardano.network.blockfetch_state import PeersOrder, PeerStarvedUs  # noqa: E402
from vibe.cardano.network.peer_gsv import PICO  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
VECTORS = REPO / "tests/conformance/vectors/genesis/fetch-genesis.jsonl"

pytestmark = pytest.mark.conformance  # frozen Haskell evidence: never skips


def decline_j(d: FetchDecline) -> dict[str, Any]:
    if isinstance(d, FetchDeclineConcurrencyLimit) and isinstance(d.fetch_mode, GenesisFetchMode):
        return {"decline": type(d).__name__, "args": ["GenesisFetchMode", d.limit]}
    return fdv.decline_j(d)


def decision_j(d: Any) -> Any:
    return decline_j(d) if isinstance(d, FetchDecline) else fdv.request_j(d)


def order_j(o: PeersOrder) -> dict[str, Any]:
    return {"current": o.current, "all": list(o.all), "start": o.start}


def _show_int(n: int) -> str:
    """``showsPrec 11`` of an ``Int`` argument: negatives in parentheses."""
    return f"({n})" if n < 0 else str(n)


def event_j(e: Any) -> str:
    """Haskell's ``show`` of the one event ``fetchDecisionsGenesisM`` traces."""
    assert isinstance(e, PeerStarvedUs), f"unexpected trace event {e!r}"
    return f"PeerStarvedUs {_show_int(e.peer)}"


def run_case(raw: dict[str, Any]) -> dict[str, Any]:
    """Every answer the exporter's ``runCase`` gives, from the Python port."""
    assert raw["comparison"] == "praos" and "mode" not in raw
    c = fdv.Case({**raw, "mode": "bulk"})  # the base class's Praos mode is not read below
    policy = replace(c.policy, bulk_sync_grace_period=raw["policy"]["grace_period"])
    po = raw["peers_order"]
    order0 = PeersOrder(current=po["current"], all=tuple(po["all"]), start=po["start"])
    s = raw["starvation"]
    starvation = (
        ChainSelStarvationOngoing()
        if s == "ongoing"
        else ChainSelStarvationEndedAt(Fraction(s["ended_at"], PICO))
    )
    trace: list[Any] = []
    demoted: list[Any] = []
    written: list[PeersOrder] = []
    final = fetch_decisions_genesis_m(
        trace.append,
        policy,
        c.cmp,
        c.current,
        c.fetched.__contains__,
        c.fetched_max,
        starvation,  # type: ignore[arg-type]
        (order0, written.append, demoted.append),
        list(zip(c.chains, c.peers, strict=True)),
        clock=lambda: raw["now"],
    )
    return {
        "id": raw["id"],
        "decisions": [{"peer": i.peer, "decision": decision_j(d)} for d, i in final],
        "peers_order_written": [order_j(o) for o in written],
        "demoted_dynamos": demoted,
        "trace": [event_j(e) for e in trace],
    }


def test_show_int_matches_haskell() -> None:
    """The negative-argument form ``event_j`` writes is ``showsPrec 11``'s."""
    assert event_j(PeerStarvedUs(-5)) == "PeerStarvedUs (-5)"
    assert event_j(PeerStarvedUs(389)) == "PeerStarvedUs 389"


def test_genesis_fetch_decisions_replay_haskell() -> None:
    """Every case's decisions, order writes, demotions and trace equal Haskell's."""
    rows = [json.loads(line) for line in VECTORS.read_text().splitlines() if line]
    assert len(rows) == 200
    for record in rows:
        assert run_case(record["case"]) == record["haskell"], f"case {record['case']['id']}"
