"""Replay Haskell's own Praos block-fetch decisions (m7.7.10).

The vectors (``tests/conformance/vectors/network/fetch-decision/``) hold, for
generated decision inputs, what ouroboros-network 2.1.1.0's
``fetchDecisions`` (Decision.hs:251-318) and each of its stages return, plus
the DeltaQ helpers, ``hashWithSalt`` and the consensus fragment comparison,
as the ``fetch-decision-traces`` exporter computed them
(:mod:`vibe.tools.oracle.fetch_decision_traces`, infra/ledger-oracle/README.md
"Fetch-decision traces"). This test runs
:mod:`vibe.cardano.network.blockfetch_decision` on the same inputs and
compares every answer. It skips when the vectors are absent.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
    PraosChainComparison,
)
from vibe.cardano.consensus.protocol.abstract import SelectView, should_switch
from vibe.cardano.consensus.protocol.praos_common import (
    PRAOS_CHAIN_ORDER,
    UNRESTRICTED_VRF_TIEBREAKER,
    PraosTiebreakerView,
    RestrictedVRFTiebreaker,
    compare_tiebreaker_views,
)
from vibe.cardano.consensus.util.anchored_fragment import prefer_anchored_candidate
from vibe.cardano.ledger.core.keys import VKey
from vibe.cardano.network.anchored_fragment import Anchor, AnchoredFragment, AnchorGenesis
from vibe.cardano.network.block import NO_MAX_SLOT_NO, HeaderFields, MaxSlotNo, Point
from vibe.cardano.network.blockfetch.consensus_interface import PraosFetchMode
from vibe.cardano.network.blockfetch_client_state import (
    PEER_FETCH_STATUS_ABERRANT,
    PEER_FETCH_STATUS_BUSY,
    PEER_FETCH_STATUS_SHUTDOWN,
    PEER_FETCH_STATUS_STARTING,
    FetchRequest,
    IsIdle,
    PeerFetchInFlight,
    PeerFetchStatusReady,
)
from vibe.cardano.network.blockfetch_decision import (
    ChainSuffix,
    FetchDecisionPolicy,
    FetchDecline,
    FetchDeclineConcurrencyLimit,
    PeerInfo,
    calculate_peer_fetch_in_flight_limits,
    compare_peer_gsv,
    compare_peer_gsv_prime,
    estimate_expected_response_duration,
    estimate_response_deadline_probability,
    fetch_decisions,
    fetch_request_decisions,
    filter_not_already_fetched,
    filter_not_already_in_flight_with_other_peers,
    filter_not_already_in_flight_with_peer,
    filter_plausible_candidates,
    hash_with_salt,
    prioritise_peer_chains,
    select_fork_suffixes,
)
from vibe.cardano.network.peer_gsv import GSV, PICO, PeerGSV

REPO = Path(__file__).resolve().parents[3]
VECTORS = REPO / "tests/conformance/vectors/network/fetch-decision"
META = VECTORS / "decisions.meta.json"
META_GSV = VECTORS / "gsv-order.meta.json"

pytestmark = pytest.mark.skipif(
    not (META.exists() and META_GSV.exists()),
    reason="fetch-decision vectors absent (python -m vibe.tools.oracle.fetch_decision_traces)",
)


@dataclass(frozen=True, slots=True)
class Hdr:
    """The exporter's header (``data instance Header B = HB {...}``, Main.hs)."""

    hash: int
    slot: int
    block_no: int
    issuer: int
    issue_no: int
    vrf: int
    size: int

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=self.slot, block_no=self.block_no, hash=self.hash)


def select_view(h: Hdr) -> SelectView[PraosTiebreakerView]:
    """``selectView``: block number and ``PraosTiebreakerView`` (only issuer equality matters)."""
    return SelectView(
        sv_block_no=h.block_no,
        sv_tiebreaker_view=PraosTiebreakerView(
            ptv_slot_no=h.slot,
            ptv_issuer=VKey(h.issuer.to_bytes(8, "big", signed=True)),
            ptv_issue_no=h.issue_no,
            ptv_tie_break_vrf=h.vrf.to_bytes(64, "big"),
        ),
    )


@dataclass(frozen=True, slots=True)
class ConstTrue:
    """The exporter's ``constTrueComparison``: plausible always, to reach IntersectionTooDeep."""

    inner: PraosChainComparison

    def plausible_candidate_chain(self, a: AnchoredFragment, b: AnchoredFragment) -> bool:
        return True

    def compare_candidate_chains(self, a: AnchoredFragment, b: AnchoredFragment) -> int:
        return self.inner.compare_candidate_chains(a, b)


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


class Case:
    def __init__(self, c: dict[str, Any]) -> None:
        self.raw = c
        self.blocks = {r[0]: Hdr(r[0], r[1], r[2], r[4], r[5], r[6], r[7]) for r in c["blocks"]}
        self.mode = (
            PraosFetchMode.FetchModeBulkSync
            if c["mode"] == "bulk"
            else PraosFetchMode.FetchModeDeadline
        )
        flavor = (
            UNRESTRICTED_VRF_TIEBREAKER
            if c["flavor"] is None
            else RestrictedVRFTiebreaker(max_dist=c["flavor"])
        )
        self.praos = PraosChainComparison(
            select_view=select_view,
            tiebreaker_order=PRAOS_CHAIN_ORDER,
            chain_order_config=flavor,
            compare_tiebreaker=compare_tiebreaker_views,
        )
        self.cmp = ConstTrue(self.praos) if c["comparison"] == "const-true" else self.praos
        pol = c["policy"]
        self.salt = pol["salt"]
        self.policy = FetchDecisionPolicy(
            max_in_flight_reqs_per_peer=pol["max_reqs"],
            max_concurrency_bulk_sync=pol["max_bulk"],
            max_concurrency_deadline=pol["max_deadline"],
            decision_loop_interval_genesis=40 * 10**9,
            decision_loop_interval_praos=10 * 10**9,
            peer_salt=self.salt,
            bulk_sync_grace_period=10 * PICO,
            block_fetch_size=lambda h: h.size,
        )
        self.current = self.frag(c["current"])
        self.fetched = frozenset(self.point(h) for h in c["fetched"])
        self.fetched_max = self.max_slot(c["fetched_max_slot"])
        self.peers = [self.peer(p) for p in c["peers"]]
        self.chains = [self.frag(p["chain"]) for p in c["peers"]]

    def point(self, h: int) -> Point:
        b = self.blocks[h]
        return Point(slot=b.slot, hash=b.hash)

    @staticmethod
    def max_slot(s: int | None) -> MaxSlotNo:
        return NO_MAX_SLOT_NO if s is None else MaxSlotNo(slot=s)

    def frag(self, f: dict[str, Any]) -> AnchoredFragment[Hdr]:
        a = f["anchor"]
        anchor = AnchorGenesis() if a is None else Anchor(a[0], a[1], a[2])
        return AnchoredFragment(anchor, [self.blocks[h] for h in f["blocks"]])

    def peer(self, p: dict[str, Any]) -> PeerInfo:
        st = p["status"]
        status = {
            "shutdown": PEER_FETCH_STATUS_SHUTDOWN,
            "starting": PEER_FETCH_STATUS_STARTING,
            "aberrant": PEER_FETCH_STATUS_ABERRANT,
            "busy": PEER_FETCH_STATUS_BUSY,
        }.get(st["tag"])
        if status is None:
            status = PeerFetchStatusReady(
                frozenset(self.point(h) for h in st["blocks"]),
                IsIdle.IS_IDLE if st["idle"] else IsIdle.IS_NOT_IDLE,
            )
        g = p["gsv"]
        return PeerInfo(
            status=status,
            in_flight=PeerFetchInFlight(
                p["reqs"],
                p["bytes"],
                frozenset(self.point(h) for h in p["inflight"]),
                self.max_slot(p["inflight_max_slot"]),
            ),
            gsv=PeerGSV(0, GSV(g[0], g[1], g[2]), GSV(g[3], g[4], g[5])),
            peer=p["peer"],
            extra=p["peer"],
        )


# ---------------------------------------------------------------------------
# Outputs, in the exporter's JSON form
# ---------------------------------------------------------------------------


def anchor_j(a: Any) -> Any:
    return None if isinstance(a, AnchorGenesis) else [a.slot, a.hash, a.block_no]


def frag_j(f: AnchoredFragment[Hdr]) -> dict[str, Any]:
    return {"anchor": anchor_j(f.anchor), "blocks": [h.hash for h in f.to_oldest_first()]}


def decline_j(d: FetchDecline) -> dict[str, Any]:
    args = list(d._args())
    if isinstance(d, FetchDeclineConcurrencyLimit):
        args = [d.fetch_mode.value, d.limit]
    return {"decline": type(d).__name__, "args": args}


def decision_j(d: Any, f: Any) -> Any:
    return decline_j(d) if isinstance(d, FetchDecline) else f(d)


def suffix_j(s: ChainSuffix) -> dict[str, Any]:
    return {"suffix": frag_j(s.suffix), "full": frag_j(s.full_candidate)}


def cand_frags_j(cf: tuple[ChainSuffix, list]) -> dict[str, Any]:
    s, fs = cf
    return {**suffix_j(s), "fragments": [frag_j(f) for f in fs]}


def frags_j(fs: list) -> dict[str, Any]:
    return {"fragments": [frag_j(f) for f in fs]}


def request_j(r: FetchRequest) -> dict[str, Any]:
    return frags_j(list(r.fragments))


def run_case(c: Case) -> dict[str, Any]:
    """Every answer the exporter's ``runCase`` gives, from the Python port."""
    infos = c.peers
    chains0 = list(zip(c.chains, infos, strict=True))
    fetched = c.fetched.__contains__
    s1 = filter_plausible_candidates(c.cmp.plausible_candidate_chain, c.current, chains0)
    s2 = select_fork_suffixes(c.current, s1)
    s3 = filter_not_already_fetched(fetched, c.fetched_max, s2)
    s4 = filter_not_already_in_flight_with_peer([(d, i.in_flight, i) for d, i in s3])
    s5 = prioritise_peer_chains(
        c.mode,
        c.salt,
        c.cmp.compare_candidate_chains,
        c.policy.block_fetch_size,
        [(d, i.in_flight, i.gsv, i.peer, i) for d, i in s4],
    )
    s6 = filter_not_already_in_flight_with_other_peers(
        c.mode, [(d, i.status, i.in_flight, i) for d, i in s5]
    )
    s7 = fetch_request_decisions(
        c.policy, c.mode, [(d, i.status, i.in_flight, i.gsv, i.peer, i) for d, i in s6]
    )
    final = fetch_decisions(c.policy, c.cmp, c.mode, c.current, fetched, c.fetched_max, chains0)
    active = frozenset(i.peer for i in infos if i.in_flight.reqs_in_flight > 0)

    def chain_matrix(f: Any) -> list[list[Any]]:
        return [
            [None if a.intersection_point(b) is None else f(a, b) for b in c.chains]
            for a in c.chains
        ]

    def prefer(a: AnchoredFragment, b: AnchoredFragment) -> bool:
        return should_switch(prefer_anchored_candidate(select_view, c.praos._prefer, a, b))

    return {
        "id": c.raw["id"],
        "plausible": [c.cmp.plausible_candidate_chain(c.current, ch) for ch in c.chains],
        "suffixes": [decision_j(d, suffix_j) for d, _ in s2],
        "not_fetched": [decision_j(d, cand_frags_j) for d, _ in s3],
        "not_in_flight_peer": [decision_j(d, cand_frags_j) for d, _ in s4],
        "prioritised": [{"peer": i.peer, "result": decision_j(d, frags_j)} for d, i in s5],
        "not_in_flight_other": [{"peer": i.peer, "result": decision_j(d, frags_j)} for d, i in s6],
        "staged": [{"peer": i.peer, "decision": decision_j(d, request_j)} for d, i in s7],
        "decisions": [{"peer": i.peer, "decision": decision_j(d, request_j)} for d, i in final],
        "limits": [
            [lim.in_flight_bytes_low_watermark, lim.in_flight_bytes_high_watermark]
            for lim in (calculate_peer_fetch_in_flight_limits(i.gsv) for i in infos)
        ],
        "estimates": [
            [
                {
                    "requested": req,
                    "duration": estimate_expected_response_duration(
                        i.gsv, i.in_flight.bytes_in_flight, req
                    ),
                    "probability": estimate_response_deadline_probability(
                        i.gsv, i.in_flight.bytes_in_flight, req, 2 * PICO
                    ),
                }
                for req in (0, 65536, 1000000)
            ]
            for i in infos
        ],
        "peer_hash": [hash_with_salt(c.salt, i.peer) for i in infos],
        "gsv_compare": [
            [compare_peer_gsv_prime(c.salt, (a.gsv, a.peer), (b.gsv, b.peer)) for b in infos]
            for a in infos
        ],
        "gsv_compare_active": [
            [compare_peer_gsv(active, c.salt, (a.gsv, a.peer), (b.gsv, b.peer)) for b in infos]
            for a in infos
        ],
        "chain_compare": chain_matrix(c.praos.compare_candidate_chains),
        "chain_prefer": chain_matrix(prefer),
    }


#: The batches (``Batch.name`` of the generator): mixed decisions, and the
#: peer-order batch that tells GHC's merge sort from any other sort.
BATCH_NAMES = ("decisions", "gsv-order")


def _batch_files(name: str) -> list[Path]:
    return sorted(VECTORS.glob(f"{name}_*.jsonl"))


def _load(name: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for f in _batch_files(name):
        out.extend(json.loads(line) for line in f.read_bytes().splitlines() if line.strip())
    return out


@pytest.fixture(scope="module")
def metas() -> dict[str, dict[str, Any]]:
    return {n: json.loads((VECTORS / f"{n}.meta.json").read_text()) for n in BATCH_NAMES}


@pytest.fixture(scope="module")
def batches() -> dict[str, list[dict[str, Any]]]:
    return {n: _load(n) for n in BATCH_NAMES}


@pytest.fixture(scope="module")
def vectors(batches: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    return [v for n in BATCH_NAMES for v in batches[n]]


@pytest.fixture(scope="module")
def results(vectors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [run_case(Case(v["case"])) for v in vectors]


@pytest.mark.parametrize("name", BATCH_NAMES)
def test_vector_files_match_meta(metas: dict[str, dict[str, Any]], name: str) -> None:
    """The part files are the ones the meta hashed, and the meta's coverage counts them."""
    have = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in _batch_files(name)}
    assert have == metas[name]["files"]
    assert metas[name]["coverage"]["cases"] == metas[name]["generation"]["count"]


def test_vendored_haskell_sources_match(metas: dict[str, dict[str, Any]]) -> None:
    """The vendored Haskell sources are the ones the image compiled (Dockerfile checks the tarballs)."""
    for meta in metas.values():
        for rel, sha in meta["haskell"]["sources"].items():
            repo, rest = rel.split("/", 1)
            data = (REPO / "vendor" / repo / rest).read_bytes()
            assert hashlib.sha256(data).hexdigest() == sha, rel


@pytest.mark.parametrize("name", BATCH_NAMES)
def test_inputs_are_the_generator_s(batches: dict[str, list[dict[str, Any]]], name: str) -> None:
    """Each frozen input is what the seeded generator gives: the vectors are reproducible."""
    gen = pytest.importorskip("vibe.tools.oracle.fetch_decision_traces")
    batch = next(b for b in gen.BATCHES if b.name == name)
    vs = batches[name]
    assert len(vs) == batch.count
    for v in vs[:: max(1, len(vs) // 50)]:
        assert v["case"] == json.loads(json.dumps(batch.generate(v["case"]["id"])))


def test_coverage_reaches_every_decline(vectors: list[dict[str, Any]]) -> None:
    """Every FetchDecline constructor and a request appear in Haskell's answers, in both modes."""
    seen: Counter[str] = Counter()
    for v in vectors:
        for stage in ("staged", "decisions"):
            for d in v["haskell"][stage]:
                seen[v["case"]["mode"] + " " + d["decision"].get("decline", "request")] += 1
    for mode in ("bulk", "deadline"):
        for name in (
            "FetchDeclineChainNotPlausible",
            "FetchDeclineChainIntersectionTooDeep",
            "FetchDeclineAlreadyFetched",
            "FetchDeclineInFlightThisPeer",
            "FetchDeclinePeerShutdown",
            "FetchDeclinePeerStarting",
            "FetchDeclinePeerSlow",
            "FetchDeclineReqsInFlightLimit",
            "FetchDeclineBytesInFlightLimit",
            "FetchDeclinePeerBusy",
            "FetchDeclineConcurrencyLimit",
            "request",
        ):
            assert seen[f"{mode} {name}"] > 0, (mode, name)
    # Only bulk sync filters blocks in flight with other peers (Decision.hs:651-692, :967-978).
    assert seen["bulk FetchDeclineInFlightOtherPeer"] > 0
    assert seen["deadline FetchDeclineInFlightOtherPeer"] == 0


FIELDS = (
    "plausible",
    "suffixes",
    "not_fetched",
    "not_in_flight_peer",
    "prioritised",
    "not_in_flight_other",
    "staged",
    "decisions",
    "limits",
    "estimates",
    "peer_hash",
    "gsv_compare",
    "gsv_compare_active",
    "chain_compare",
    "chain_prefer",
)


@pytest.mark.parametrize("field", FIELDS)
def test_matches_haskell(
    vectors: list[dict[str, Any]], results: list[dict[str, Any]], field: str
) -> None:
    """The Python port gives Haskell's answer for ``field`` on every case."""
    bad = [
        v["case"]["id"]
        for v, got in zip(vectors, results, strict=True)
        if got[field] != v["haskell"][field]
    ]
    assert not bad, f"{field}: {len(bad)} cases differ, first {bad[:10]}"


def test_gsv_order_batch_pins_ghc_sort_by(
    batches: dict[str, list[dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With Python's own sort in place of the GHC ``sortBy`` port, the peer-order batch fails.

    ``comparePeerGSV`` is not transitive, so the vectors only pin the decision
    if a different stable sort gives a different answer on some case.
    """
    import functools

    from vibe.cardano.network import blockfetch_decision

    monkeypatch.setattr(
        blockfetch_decision,
        "_sort_by",
        lambda cmp, xs: sorted(xs, key=functools.cmp_to_key(cmp)),
    )
    differ = sum(
        run_case(Case(v["case"]))["decisions"] != v["haskell"]["decisions"]
        for v in batches["gsv-order"]
    )
    assert differ > 0
