"""Replay Haskell's own Genesis block-fetch decisions (M7.7.16a; vectors from M7.0.16 T8).

The vectors (``tests/conformance/vectors/genesis/fetch-decision-genesis/``) are
to hold, for generated decision inputs, what ouroboros-network 2.1.1.0's
``fetchDecisionsGenesisM`` (Decision/Genesis.hs:162-233) and its pure core
``fetchDecisionsGenesis`` (Decision/Genesis.hs:315-386) return, as the
``fetch-decision-traces`` exporter extended by M7.0.16 (VNODE-801, plan item
T8) will compute them under IOSim. This test runs
:mod:`vibe.cardano.network.blockfetch_decision_genesis` on the same inputs and
compares every answer. Until the vectors are frozen it is pending
(``pending_evidence``); the hand-traced unit tests are
``packages/vibe-cardano/tests/network/test_blockfetch_decision_genesis.py``.

The exporter format this consumer reads (one JSON object per line):

* ``case``: every field of the Praos exporter's case
  (``test_fetch_decision_vectors.Case``: ``id``, ``blocks``, ``mode``
  (ignored), ``flavor``, ``comparison``, ``policy``, ``current``,
  ``fetched``, ``fetched_max_slot``, ``peers``; the policy's
  ``bulkSyncGracePeriod`` is 10 s), plus ``starvation`` (``null`` for
  ``ChainSelStarvationOngoing``, else the ``ChainSelStarvationEndedAt`` time in
  picoseconds), ``peers_order`` (``{"current": peer | null, "all": [peer],
  "start": ps}``) and ``now`` (picoseconds: the IOSim clock when the call
  runs, reached by a ``threadDelay``; no time passes during the call).
* ``result``: ``decisions`` (``[{"peer", "decision"}]`` in result order),
  ``trace`` (``[peer]`` of each ``PeerStarvedUs``), ``demoted`` (``[peer]``,
  each ``demoteCSJDynamo`` call), ``written`` (every ``PeersOrder`` written, in
  the ``peers_order`` form), and ``genesis``, the pure
  ``fetchDecisionsGenesis`` on the input order: ``{"decision": {"peer",
  "request"} | null, "declines": [{"peer", "decline"}]}``.

Declines and requests are in the Praos exporter's form; a
``FetchDeclineConcurrencyLimit``'s mode is ``"GenesisFetchMode"`` or the
Praos mode's name.
"""

from __future__ import annotations

import json
import sys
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
    fetch_decisions_genesis,
    fetch_decisions_genesis_m,
)
from vibe.cardano.network.blockfetch_state import PeersOrder, PeerStarvedUs  # noqa: E402
from vibe.cardano.network.peer_gsv import PICO  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
VECTORS = REPO / "tests/conformance/vectors/genesis/fetch-decision-genesis"
META = VECTORS / "decisions.meta.json"

pytestmark = pytest.mark.conformance

PENDING = (
    "M7.0.16 (VNODE-801) T8: fetch-decision-traces extended with fetchDecisionsGenesisM "
    "(grace, starvation, current peer, PeersOrder) is not frozen yet"
)


def decline_j(d: FetchDecline) -> dict[str, Any]:
    if isinstance(d, FetchDeclineConcurrencyLimit) and isinstance(d.fetch_mode, GenesisFetchMode):
        return {"decline": type(d).__name__, "args": ["GenesisFetchMode", d.limit]}
    return fdv.decline_j(d)


def decision_j(d: Any) -> Any:
    return decline_j(d) if isinstance(d, FetchDecline) else fdv.request_j(d)


def order_j(o: PeersOrder) -> dict[str, Any]:
    return {"current": o.current, "all": list(o.all), "start": o.start}


def run_case(raw: dict[str, Any]) -> dict[str, Any]:
    """Every answer the exporter gives, from the Python port."""
    c = fdv.Case(raw)
    po = raw["peers_order"]
    order0 = PeersOrder(current=po["current"], all=tuple(po["all"]), start=po["start"])
    s = raw["starvation"]
    starvation = (
        ChainSelStarvationOngoing() if s is None else ChainSelStarvationEndedAt(Fraction(s, PICO))
    )
    trace: list[Any] = []
    demoted: list[Any] = []
    written: list[PeersOrder] = []
    candidates = list(zip(c.chains, c.peers, strict=True))
    fetched = c.fetched.__contains__
    final = fetch_decisions_genesis_m(
        trace.append,
        c.policy,
        c.cmp,
        c.current,
        fetched,
        c.fetched_max,
        starvation,  # type: ignore[arg-type]
        (order0, written.append, demoted.append),
        candidates,
        clock=lambda: raw["now"],
    )
    pure, declines = fetch_decisions_genesis(
        c.policy, c.cmp, c.current, fetched, c.fetched_max, candidates
    )
    return {
        "decisions": [{"peer": i.peer, "decision": decision_j(d)} for d, i in final],
        "trace": [e.peer for e in trace if isinstance(e, PeerStarvedUs)],
        "demoted": demoted,
        "written": [order_j(o) for o in written],
        "genesis": {
            "decision": None
            if pure is None
            else {"peer": pure[1].peer, "request": fdv.request_j(pure[0])},
            "declines": [{"peer": i.peer, "decline": decline_j(d)} for d, i in declines],
        },
    }


@pytest.mark.pending_evidence(path=str(META.relative_to(REPO)), reason=PENDING)
def test_genesis_fetch_decisions_replay_haskell() -> None:
    """Every case's decisions, trace, demotions, order writes and pure decision equal Haskell's."""
    meta = json.loads(META.read_text())
    cases = 0
    for batch in meta["batches"]:
        for line in (VECTORS / batch).read_text().splitlines():
            record = json.loads(line)
            assert run_case(record["case"]) == record["result"], f"case {record['case']['id']}"
            cases += 1
    assert cases == meta["coverage"]["cases"]
