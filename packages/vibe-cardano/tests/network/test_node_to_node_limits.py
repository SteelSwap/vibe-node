"""The node-to-node protocol table and its ingress budgets, against Haskell.

Every expectation is transcribed from the Haskell node at the
ouroboros-network pin f4bf3dd0:

* ``cardano-diffusion/tests/sim/Test/Cardano/Network/NodeToNode.hs:14-61``,
  Haskell's own unit tests of the budgets (one test here per ``testCase``,
  same parameters, same expected values);
* ``cardano-diffusion/lib/Cardano/Network/NodeToNode.hs``: the default
  parameters (:218-231), ``nodeToNodeProtocols`` (:250-335), the margin and
  framing helpers (:337-355), the budgets (:357-538) and the protocol numbers
  (:540-560);
* ``ouroboros-network/framework/lib/Ouroboros/Network/Mux.hs:288-327``,
  ``mkMiniProtocolInfo``: which directions a connection registers and which
  budget each direction gets.
"""

from __future__ import annotations

import pytest

from vibe.cardano.network import node_to_node as n2n
from vibe.cardano.network.blockfetch.codec import BLOCK_FETCH_N2N_ID
from vibe.cardano.network.chainsync import CHAIN_SYNC_N2N_ID
from vibe.cardano.network.keepalive import KEEP_ALIVE_PROTOCOL_ID
from vibe.cardano.network.peersharing import PEER_SHARING_PROTOCOL_ID
from vibe.cardano.network.txsubmission.codec import TX_SUBMISSION_N2N_ID
from vibe.core.multiplexer import Multiplexer, StartMode

pytestmark = pytest.mark.unit

DEFAULTS = n2n.DEFAULT_MINI_PROTOCOL_PARAMETERS
add_safety_margin = n2n.add_safety_margin


# ---------------------------------------------------------------------------
# Test/Cardano/Network/NodeToNode.hs, one test per testCase
# ---------------------------------------------------------------------------


def test_chain_sync_budgets_one_sdu_per_pipelined_block_header() -> None:
    """``ChainSync budgets one SDU per pipelined block header`` (:14-18)."""
    params = DEFAULTS.replace(chain_sync_pipelining_high_mark=400)
    limits = n2n.chain_sync_protocol_limits(params)
    assert limits.initiator == add_safety_margin(400 * (1_400 + 8))
    assert limits.responder == add_safety_margin(65_535 + 6 * 8)


def test_block_fetch_covers_the_byron_floor_and_the_configured_pipeline() -> None:
    """``BlockFetch covers the Byron floor and the configured pipeline`` (:20-29)."""
    params = DEFAULTS.replace(block_fetch_pipelining_max=1_000)
    # Each singleton batch adds two separately framed two-byte messages.
    byron_block = 2_097_154 + 171 * 8 + 2 * (2 + 8)
    block = 90_112 + 8 * 8 + 2 * (2 + 8)
    assert n2n.block_fetch_protocol_limits(DEFAULTS).initiator == add_safety_margin(
        10 * byron_block
    )
    assert n2n.block_fetch_protocol_limits(params).initiator == add_safety_margin(1_000 * block)
    assert n2n.block_fetch_protocol_limits(params).responder == add_safety_margin(1_000 * (90 + 8))
    # 800 separately framed range requests fit the default limit.
    assert 800 * (90 + 8) <= n2n.block_fetch_protocol_limits(DEFAULTS).responder


def test_tx_submission_covers_separate_requests_and_fragmented_replies() -> None:
    """``TxSubmission covers separate requests and fragmented replies`` (:31-39)."""
    limits = n2n.tx_submission_protocol_limits(DEFAULTS)
    params = DEFAULTS.replace(max_unacknowledged_tx_ids=2_000)
    # A full 1,242-entry request window fits the default limit.
    assert 1_242 * ((48 + 8) + 2 * (5 + 8)) <= limits.initiator
    assert n2n.tx_submission_protocol_limits(params).initiator == add_safety_margin(
        2_000 * ((48 + 8) + 2 * (5 + 8))
    )
    assert limits.responder == add_safety_margin(10 * ((48 + 8) + (65_540 + 6 * 8)))


def test_keep_alive_and_peer_sharing_ingress_byte_budgets() -> None:
    """``KeepAlive and PeerSharing ingress byte budgets`` (:41-47)."""
    keep_alive = n2n.keep_alive_protocol_limits(DEFAULTS)
    sharing = n2n.peer_sharing_protocol_limits(DEFAULTS)
    assert keep_alive.initiator == add_safety_margin(1_280 + 8)
    assert keep_alive.responder == keep_alive.initiator
    assert sharing.initiator == 4 * 1_440
    assert sharing.responder == add_safety_margin(1_440)


def test_peras_budgets_separate_object_id_and_object_replies() -> None:
    """``Peras budgets separate object ID and object replies`` (:49-55)."""
    certs = n2n.peras_cert_diffusion_protocol_limits(DEFAULTS)
    votes = n2n.peras_vote_diffusion_protocol_limits(DEFAULTS)
    assert certs.initiator == add_safety_margin(10 * ((4 + 9 + 8) + (4 + 20_000 + 2 * 8)))
    assert votes.initiator == add_safety_margin(50 * ((4 + 13 + 8) + (4 + 1_000 + 8)))
    assert certs.responder == certs.initiator
    assert votes.responder == votes.initiator


def test_the_largest_block_fetch_window_fits_the_mux_limit_type() -> None:
    """``the largest BlockFetch window fits the mux limit type`` (:57-61)."""
    params = DEFAULTS.replace(block_fetch_pipelining_max=0xFFFF)  # maxBound :: Word16
    nbytes = 65_535 * (90_112 + 8 * 8 + 2 * (2 + 8))
    assert n2n.block_fetch_protocol_limits(params).initiator == min(
        2**63 - 1, nbytes + nbytes // 10
    )


# ---------------------------------------------------------------------------
# NodeToNode.hs: the helpers and the default budget table, value by value
# ---------------------------------------------------------------------------


def test_default_mini_protocol_parameters() -> None:
    """``defaultMiniProtocolParameters`` (NodeToNode.hs:218-231) with
    ``defaultTxDecisionPolicy``'s ``maxUnacknowledgedTxIds = 10``
    (TxSubmission/Inbound/V2/Policy.hs:94).
    """
    assert DEFAULTS.chain_sync_pipelining_low_mark == 200
    assert DEFAULTS.chain_sync_pipelining_high_mark == 300
    assert DEFAULTS.block_fetch_pipelining_max == 100
    assert DEFAULTS.max_unacknowledged_tx_ids == 10
    assert DEFAULTS.peras_cert_diffusion_max_objects_unacknowledged == 10
    assert DEFAULTS.peras_vote_diffusion_max_objects_unacknowledged == 50


@pytest.mark.parametrize(
    ("payload", "framed"),
    [(1, 9), (1280, 1288), (12_288, 12_296), (12_289, 12_305), (65_535, 65_583)],
)
def test_framed_size_pays_one_header_per_12288_byte_sdu(payload: int, framed: int) -> None:
    """``framedSize`` (NodeToNode.hs:350-352): ``divRoundUp`` of 12,288-byte
    SDUs, ``msHeaderLength = 8`` (network-mux Types.hs:472).
    """
    assert n2n.framed_size(payload) == framed


def test_ingress_limit_with_margin_adds_a_tenth_rounded_down_and_saturates() -> None:
    """``ingressLimitWithMargin`` and ``addSafetyMargin`` (NodeToNode.hs:338-345)."""
    assert n2n.ingress_limit_with_margin(1288) == 1416
    assert n2n.ingress_limit_with_margin(9) == 9
    assert n2n.ingress_limit_with_margin(19) == 20
    assert n2n.ingress_limit_with_margin(2**64) == 2**63 - 1  # min (toInteger maxBound)
    assert add_safety_margin(1440) == 1584


#: Every default budget, computed by hand from NodeToNode.hs:366-538 with
#: smallByteLimit = 65,535 (Protocol/Limits.hs:108-109) and
#: max_TX_SIZE = 65,540 (TxSubmission/Inbound/V2/Policy.hs:27).
DEFAULT_BUDGETS = {
    # 300 * (1400 + 8) = 422,400; (65,535 + 6 * 8) = 65,583
    "chain-sync": (464_640, 72_141),
    # 10 * (10 + 2,098,522 + 10) = 20,985,420 > 100 * 90,196; 729 * 98 = 71,442
    "block-fetch": (23_083_962, 78_586),
    # 1,130 * (56 + 13 + 13) = 92,660; 10 * (56 + 65,588) = 656,440
    "tx-submission": (101_926, 722_084),
    "keep-alive": (1_416, 1_416),
    "peer-sharing": (5_760, 1_584),
    # 10 * (21 + 20,020) = 200,410; 50 * (25 + 1,012) = 51,850
    "peras-cert": (220_451, 220_451),
    "peras-vote": (57_035, 57_035),
}

_LIMIT_FNS = {
    "chain-sync": n2n.chain_sync_protocol_limits,
    "block-fetch": n2n.block_fetch_protocol_limits,
    "tx-submission": n2n.tx_submission_protocol_limits,
    "keep-alive": n2n.keep_alive_protocol_limits,
    "peer-sharing": n2n.peer_sharing_protocol_limits,
    "peras-cert": n2n.peras_cert_diffusion_protocol_limits,
    "peras-vote": n2n.peras_vote_diffusion_protocol_limits,
}


@pytest.mark.parametrize("name", list(DEFAULT_BUDGETS))
def test_default_budget_table(name: str) -> None:
    limits = _LIMIT_FNS[name](DEFAULTS)
    assert (limits.initiator, limits.responder) == DEFAULT_BUDGETS[name]


def test_the_keep_alive_budget_is_the_one_the_adversarial_harness_uses() -> None:
    """The harness's ``HASKELL_KEEP_ALIVE_INGRESS_LIMIT`` (1,416) is this table's."""
    assert n2n.keep_alive_protocol_limits(DEFAULTS).initiator == 1416


def test_protocol_numbers_match_haskell_and_the_codecs() -> None:
    """``*MiniProtocolNum`` (NodeToNode.hs:540-560), and the same numbers the
    codec modules use on the wire.
    """
    assert (
        n2n.CHAIN_SYNC_MINI_PROTOCOL_NUM,
        n2n.BLOCK_FETCH_MINI_PROTOCOL_NUM,
        n2n.TX_SUBMISSION_MINI_PROTOCOL_NUM,
        n2n.KEEP_ALIVE_MINI_PROTOCOL_NUM,
        n2n.PEER_SHARING_MINI_PROTOCOL_NUM,
        n2n.PERAS_CERT_DIFFUSION_MINI_PROTOCOL_NUM,
        n2n.PERAS_VOTE_DIFFUSION_MINI_PROTOCOL_NUM,
    ) == (2, 3, 4, 8, 10, 16, 17)
    assert (
        CHAIN_SYNC_N2N_ID,
        BLOCK_FETCH_N2N_ID,
        TX_SUBMISSION_N2N_ID,
        KEEP_ALIVE_PROTOCOL_ID,
        PEER_SHARING_PROTOCOL_ID,
    ) == (2, 3, 4, 8, 10)


# ---------------------------------------------------------------------------
# nodeToNodeProtocols (NodeToNode.hs:250-335): every branch
# ---------------------------------------------------------------------------


def _table(**kw: bool) -> dict[int, n2n.N2NMiniProtocol]:
    return {p.num: p for p in n2n.node_to_node_protocols(DEFAULTS, **kw)}


def test_peer_sharing_disabled_leaves_protocol_10_out() -> None:
    """``PeerSharingDisabled -> []`` (:332-333); no Peras (``PerasUnsupported
    -> mempty``, :293).
    """
    table = _table(peer_sharing=False, peras_support=False)
    assert list(table) == [2, 3, 4, 8]


def test_peer_sharing_enabled_adds_protocol_10_on_demand() -> None:
    """``PeerSharingEnabled -> [peerSharing ... StartOnDemand]`` (:325-331)."""
    table = _table(peer_sharing=True, peras_support=False)
    assert list(table) == [2, 3, 4, 8, 10]
    assert table[10].start is StartMode.ON_DEMAND
    assert table[10].limits == n2n.peer_sharing_protocol_limits(DEFAULTS)


def test_peras_supported_adds_the_two_diffusion_protocols() -> None:
    """``PerasSupported -> perasMiniProtocols`` (:292-307)."""
    table = _table(peer_sharing=False, peras_support=True)
    assert list(table) == [2, 3, 4, 16, 17, 8]
    assert table[16].limits == n2n.peras_cert_diffusion_protocol_limits(DEFAULTS)
    assert table[17].limits == n2n.peras_vote_diffusion_protocol_limits(DEFAULTS)


def test_start_modes_and_temperatures() -> None:
    """Hot protocols start on demand (:272-287); keep-alive, established,
    ``StartOnDemandAny`` (:318-322).
    """
    table = _table(peer_sharing=True, peras_support=False)
    for num in (2, 3, 4):
        assert table[num].start is StartMode.ON_DEMAND
        assert table[num].temperature is n2n.Temperature.HOT
    assert table[8].start is StartMode.ON_DEMAND_ANY
    assert table[8].temperature is n2n.Temperature.ESTABLISHED
    assert table[10].temperature is n2n.Temperature.ESTABLISHED
    assert table[2].limits == n2n.chain_sync_protocol_limits(DEFAULTS)
    assert table[3].limits == n2n.block_fetch_protocol_limits(DEFAULTS)
    assert table[4].limits == n2n.tx_submission_protocol_limits(DEFAULTS)
    assert table[8].limits == n2n.keep_alive_protocol_limits(DEFAULTS)


# ---------------------------------------------------------------------------
# mkMiniProtocolInfo (framework Mux.hs:288-327): directions and their budgets
# ---------------------------------------------------------------------------


class _Bearer:
    """A bearer the mux is never run on: registration does not touch it."""

    async def read_segment(self):  # pragma: no cover - never called
        raise AssertionError

    async def write_many(self, segments):  # pragma: no cover - never called
        raise AssertionError

    async def close(self) -> None:  # pragma: no cover - never called
        return None


_CASES = [
    # (provenance, duplex, directions registered): Mux.hs:319-327
    ("inbound", False, {False}),  # (Inbound, Unidirectional) -> [ResponderDirection]
    ("outbound", False, {True}),  # (Outbound, Unidirectional) -> [InitiatorDirection]
    ("inbound", True, {True, False}),  # (_p, Duplex) -> both
    ("outbound", True, {True, False}),
]


@pytest.mark.parametrize(("provenance", "duplex", "dirs"), _CASES)
def test_register_takes_the_directions_of_mk_mini_protocol_info(
    provenance: str, duplex: bool, dirs: set[bool]
) -> None:
    mux = Multiplexer(_Bearer(), is_initiator=provenance == "outbound")
    protocols = n2n.node_to_node_protocols(DEFAULTS, peer_sharing=True)
    init, resp = n2n.register_node_to_node_protocols(
        mux, protocols, outbound=provenance == "outbound", duplex=duplex
    )
    expected = {(p.num, d) for p in protocols for d in dirs}
    assert set(mux._channels) == expected
    assert set(init) == ({p.num for p in protocols} if True in dirs else set())
    assert set(resp) == ({p.num for p in protocols} if False in dirs else set())


@pytest.mark.parametrize(("provenance", "duplex", "dirs"), _CASES)
def test_each_direction_gets_its_own_budget_and_start_mode(
    provenance: str, duplex: bool, dirs: set[bool]
) -> None:
    """``InitiatorDir -> initiatorLimits``, ``ResponderDir -> responderLimits``;
    the responder starts by ``miniProtocolStart`` (Mux.hs:304-317).
    """
    mux = Multiplexer(_Bearer(), is_initiator=provenance == "outbound")
    protocols = n2n.node_to_node_protocols(DEFAULTS, peer_sharing=True)
    init, resp = n2n.register_node_to_node_protocols(
        mux, protocols, outbound=provenance == "outbound", duplex=duplex
    )
    for p in protocols:
        if p.num in init:
            assert init[p.num].max_ingress_size == p.limits.initiator
            assert init[p.num].is_initiator is True
        if p.num in resp:
            assert resp[p.num].max_ingress_size == p.limits.responder
            assert resp[p.num].is_initiator is False
            assert resp[p.num].start_mode is p.start
