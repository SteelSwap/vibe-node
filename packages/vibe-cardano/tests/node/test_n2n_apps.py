"""The N2N initiator apps end to end over the real ChainSel (m7.7.12b, CDB-12, NET-7).

Each test is a peer-simulator scenario (ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-diffusion/test/consensus-test/Test/Consensus/PeerSimulator/``)
run with real threads: the node's three apps per peer
(:mod:`vibe.cardano.node.n2n_apps`), the block-fetch logic thread
(:mod:`vibe.cardano.node.kernel_fetch`), the ChainSel add-block runner, and
per peer a real mux pair whose other end serves a scheduled ``NodeState``
(``tests/node/n2n_harness.py``). The expectations are the Haskell tests'
(cited per test) or follow from the cited Haskell code. Abbreviations: C is
``.../MiniProtocol/ChainSync/Client.hs`` and CI
``.../MiniProtocol/BlockFetch/ClientInterface.hs`` (ouroboros-consensus); D is
``ouroboros-network/lib/Ouroboros/Network/BlockFetch/Decision.hs`` and R
``ouroboros-network/lib/Ouroboros/Network/KeepAlive/Registry.hs`` (ouroboros-network f4bf3dd0).
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.header_validation import HeaderEnvelopeFailure, UnexpectedBlockNo
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
    DiffusionPipeliningSupport,
)
from vibe.cardano.network import blockfetch_client_state as bcs
from vibe.cardano.network import chainsync_protocol as csp
from vibe.cardano.network.block import ORIGIN, block_point, encode_point, encode_tip
from vibe.cardano.network.blockfetch_client_registry import read_fetch_clients_status
from vibe.cardano.network.blockfetch_client_state import AddedFetchRequest
from vibe.cardano.network.blockfetch_decision import FetchDeclineChainNotPlausible
from vibe.cardano.network.blockfetch_state import PeersFetch
from vibe.cardano.network.chainsync_client import (
    REJECT_INVALID_BLOCKS_LABEL,
    AskedToTerminate,
    ControlMessage,
    HeaderError,
    InvalidBlock,
    NoMoreIntersection,
    RolledBackPastIntersection,
)
from vibe.cardano.network.chainsync_protocol import ChainSyncStateToken
from vibe.cardano.network.keepalive_registry import read_peer_gsvs
from vibe.cardano.network.peer_gsv import DEFAULT_GSV
from vibe.cardano.network.txsubmission import codec as tsc
from vibe.cardano.network.txsubmission import simple_mempool as sm
from vibe.cardano.node.n2n_connection import MUX, InitiatorConnection
from vibe.cardano.node.static_peers import shuts_down_node
from vibe.cardano.storage.chain_db.api import PeerSentAnInvalidBlockException
from vibe.cardano.storage.chain_db.chain_sel import _add_invalid_block
from vibe.core.protocols.limits import ExceededTimeLimit, ProtocolTimeLimitsWithRnd
from vibe.core.resource_registry import AsyncCancelled, ExceptionInLinkedThread, with_registry
from vibe.core.stm import atomically


def _load_harness() -> Any:
    path = Path(__file__).with_name("n2n_harness.py")
    spec = importlib.util.spec_from_file_location("vibe_tests_n2n_harness", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


H = _load_harness()
K = H.K

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _number_commits(monkeypatch: pytest.MonkeyPatch) -> None:
    H.number_commits(monkeypatch)


@pytest.fixture
def registry() -> Iterator[Any]:
    """The node's registry; closing it must end every thread the node and its peers started
    (``vibe-`` threads are vibe.core's process-wide helpers, started on first use).
    """
    before = set(threading.enumerate())

    def left() -> list[str]:
        return [
            t.name for t in set(threading.enumerate()) - before if not t.name.startswith("vibe-")
        ]

    with with_registry() as reg:
        yield reg
    try:
        H.wait_until(lambda: not left(), 5, "the node's threads end")
    except AssertionError:
        raise AssertionError(f"threads left: {left()}") from None


def peer_threads(pid: int) -> list[str]:
    return [t.name for t in threading.enumerate() if t.name.endswith(f" {pid}")]


def on_trunk(tree: Any, trunk: list[Any], p: Any) -> bool:
    """``hashOnTrunk`` (Rollback.hs:164-169): genesis, or a block whose path is a trunk prefix."""
    if not hasattr(p, "hash"):
        return True
    path = tree.paths.get(p.hash)
    return path is not None and list(path) == trunk[: len(path)]


# ---------------------------------------------------------------------------
# 1, 2. Rollback.hs:75-169
# ---------------------------------------------------------------------------


def _rollback_run(registry: Any, n: int) -> tuple[Any, Any, Any, list[Any]]:
    """``rollbackSchedule n``: the banal points of the prefix, ``takeOldest n`` of the trunk
    suffix, then the branch suffix (Rollback.hs:139-162). The node's tip is waited on after
    each trunk block, the peer simulator's ticks (1/30 s) being long enough for that.
    """
    node = H.Node(registry)
    prefix = H.chain(2)
    trunk_suffix = H.chain(K + 1, after=prefix[-1])
    branch_suffix = H.chain(K + 2, after=prefix[-1], fork_no=1)
    trunk = prefix + trunk_suffix
    tree = H.BlockTree(trunk, prefix + branch_suffix)
    peer = node.connect(H.Peer(1, tree))
    for b in prefix + trunk_suffix[:n]:
        peer.set_state(H.banal(b))
        node.wait_tip(b)
    for b in branch_suffix:
        peer.set_state(H.banal(b))
    return node, peer, tree, trunk


def test_can_rollback(registry: Any) -> None:
    """``can rollback`` (Rollback.hs:75-106): with ``n = k`` the selection ends off the trunk."""
    node, peer, tree, trunk = _rollback_run(registry, K)
    branch_tip = max(tree.paths.values(), key=len)[-1]
    node.wait_tip(branch_tip)
    assert not on_trunk(tree, trunk, node.db.tip())
    assert "ChainSyncClient" not in peer.outcomes


def test_cannot_rollback(registry: Any) -> None:
    """``cannot rollback`` (Rollback.hs:109-133): with ``n = k + 1`` the head stays on the trunk.

    The branch forks ``k + 1`` blocks back, before the anchor of our current chain, so the
    chain-sync client ends and the branch is never fetched. Which result it ends with depends
    on when it last saw our chain move, in Haskell too: ``RolledBackPastIntersection`` when the
    rollback point is before its candidate's anchor (``rollBackward``, C:1560-1582;
    ``attemptRollback``, C:2067-2082), or
    ``NoMoreIntersection`` when the rollback lands on that anchor and the next header's
    ``intersectsWithCurrentChain`` (C:944-992) finds our newer chain no longer intersecting.
    """
    node, peer, tree, trunk = _rollback_run(registry, K + 1)
    H.wait_until(lambda: "ChainSyncClient" in peer.outcomes, 10, "the chain-sync client ends")
    result = peer.outcomes["ChainSyncClient"].result
    assert isinstance(result, RolledBackPastIntersection | NoMoreIntersection), result
    assert on_trunk(tree, trunk, node.db.tip())
    assert node.db.tip() == block_point(trunk[-1])
    served = {p for kind, p in peer.served_log if kind == "Block"}
    assert served <= {block_point(b) for b in trunk}


# ---------------------------------------------------------------------------
# 3. LinkedThreads.hs:61-117
# ---------------------------------------------------------------------------

#: Test-scale ``shortWait`` for ``StNext StCanAwait``: the limit that fires is the peer
#: simulator's ``canAwaitTimeout = shortWait`` (10 s, GenChains.hs:242), after the server's
#: ``MsgAwaitReply`` (Handlers.hs:134-136).
_SHORT = 0.5


def _scaled_limits(peer_trustable: bool) -> Any:
    """``chainSyncTimeouts`` for the test: the node's ``timeLimitsChainSync`` with ``shortWait``
    scaled in ``StNext StCanAwait``, passed to ``mkApps`` as the node passes its own
    (``Node.hs:700``).
    """
    real = csp.time_limits_chain_sync(csp.DEFAULT_CHAIN_SYNC_IDLE_TIMEOUT, peer_trustable)

    def limit(token: object, rnd: Any) -> Any:
        if token is ChainSyncStateToken.StNextCanAwait:
            return _SHORT, rnd
        return real.time_limit_for_state_with_rnd(token, rnd)

    return ProtocolTimeLimitsWithRnd(time_limit_for_state_with_rnd=limit)


def test_chain_sync_kills_block_fetch(registry: Any) -> None:
    """``ChainSync kills BlockFetch`` (LinkedThreads.hs:61-117): the server sends one header (tip
    at the second block, header point at the first), then nothing. The chain-sync client ends
    with ``ExceededTimeLimit``, the fetch client with ``AsyncCancelled``, and the block is never
    served; another peer's apps keep running.

    The fetch client has asked for the first block and waits in ``recv`` for it. The mux's
    teardown cancels it (``closeJobPool``, network-mux ``Control/Concurrent/JobPool.hs:105-109``)
    and a network-mux channel never fails because the mux stops (``recv``,
    ``Network/Mux.hs:902-916``), so its end is the cancel, never the channel's
    ``MuxClosedError`` (the runner cancels before it closes the mux, m7.7.12d).

    Haskell's test has one peer. The second, honest peer here has :data:`H.K` blocks, never
    more, so peer 1's fork from Origin stays within ``k`` whatever the threads' order. With
    ``K + 1`` blocks adopted first, the honest fork's first block becomes the fragment's
    anchor, ``findIntersectionTop`` no longer offers Origin, and peer 1's client ends with
    ``ForkTooDeep GenesisPoint`` (ChainSync/Client.hs:876): a clean result, which demotes
    the peer (``RepromoteDelay 120``, Node/ExitPolicy.hs:29) and leaves its connection up.
    That order failed this test on CI.
    """
    node = H.Node(registry, chain_sync_timeouts=_scaled_limits)
    dull = H.chain(5, fork_no=1)
    peer = node.connect(H.Peer(1, H.BlockTree(dull), H.NodeState(tip=dull[1], header=dull[0])))
    other = H.chain(H.K, fork_no=2)
    honest = node.connect(H.Peer(2, H.BlockTree(other), H.banal(other[-1])))
    peer.wait_ended(10)
    node.wait_tip(other[-1])
    cs, bf = peer.outcomes["ChainSyncClient"], peer.outcomes["BlockFetchClient"]
    assert isinstance(cs.error, ExceededTimeLimit), cs
    assert isinstance(bf.error, AsyncCancelled), bf
    assert ("RollForward", block_point(dull[0])) in peer.served_log
    assert not any(kind == "Block" for kind, _ in peer.served_log)
    assert not node.db.in_volatile_db(dull[0])
    assert node.db.tip() == block_point(other[-1])
    assert honest.outcomes == {} and not honest.ended.is_set()
    assert node.handles() == {2}


# ---------------------------------------------------------------------------
# 4, 5, 6. CDB-12: every peer's candidate is fetched from, one peer at a time
# ---------------------------------------------------------------------------


def _withholding(registry: Any) -> tuple[Any, dict[str, float]]:
    """Peer A serves the trunk to ``h`` then only ``MsgAwaitReply``; B serves it to ``h + 5``."""
    node = H.Node(registry)
    h = 4
    trunk = H.chain(h + 5)
    tree = H.BlockTree(trunk)
    node.connect(H.Peer(1, tree, H.banal(trunk[h - 1])))
    node.wait_tip(trunk[h - 1])
    t0 = time.monotonic()
    b = node.connect(H.Peer(2, tree, H.banal(trunk[-1])))
    H.wait_until(lambda: any(k == "Block" for k, _ in b.served_log), 10, "B serves a block")
    t1 = time.monotonic()
    node.wait_tip(trunk[-1])
    t2 = time.monotonic()
    return node, {"connect_to_first_block_s": t1 - t0, "connect_to_tip_s": t2 - t0}


def test_withholding_first_peer(registry: Any) -> None:
    """CDB-12: the selection reaches B's tip although A, connected first, withholds.

    ``plausibleCandidateChain`` (CI:258-286) prefers B's longer candidate, and the decision
    fetches it from B, the only peer that has it.
    """
    node, timing = _withholding(registry)
    a, b = node.peers[1], node.peers[2]
    assert a.outcomes == {} and b.outcomes == {}
    assert node.handles() == {1, 2}
    print(f"\nwithholding-peer timing: {timing}")


def _adversarial(registry: Any) -> tuple[Any, list[Any], list[Any]]:
    """A serves fork F_A (+3 from the anchor), B fork F_B (+5); A connects and is served first.

    ``k`` is 4 so that F_A is still within the rollback window when B's candidate arrives.
    """
    node = H.Node(registry, k=4)
    anchor = H.chain(2)
    f_a = H.chain(3, after=anchor[-1], fork_no=1)
    f_b = H.chain(5, after=anchor[-1], fork_no=2)
    tree = H.BlockTree(anchor + f_a, anchor + f_b)
    node.connect(H.Peer(1, tree, H.banal(f_a[-1])))
    node.wait_tip(f_a[-1])
    node.connect(H.Peer(2, tree, H.banal(f_b[-1])))
    node.wait_tip(f_b[-1])
    return node, f_a, f_b


def test_adversarial_first_peer_on_shorter_fork(registry: Any) -> None:
    """CDB-12: the head ends on F_B; F_A's blocks stay in the VolatileDB unpunished, and once B's
    candidate is preferred A's is declined as ``FetchDeclineChainNotPlausible`` (D:148-153) and
    no F_A block is requested again.
    """
    node, f_a, f_b = _adversarial(registry)
    a, b = node.peers[1], node.peers[2]
    assert all(node.db.in_volatile_db(x) for x in f_a)
    assert a.outcomes == {} and b.outcomes == {}
    events = node.trace.events()
    f_a_points = {block_point(x) for x in f_a}
    requests = [
        (e.peer, [block_point(x) for f in e.event.request.fragments for x in f.to_oldest_first()])
        for e in node.trace.client_events()
        if isinstance(e.event, AddedFetchRequest)
    ]
    first_b = next(i for i, (p, _) in enumerate(requests) if p == 2)
    assert not any(set(pts) & f_a_points for _p, pts in requests[first_b:])
    requested_f_a = [x for _p, pts in requests for x in pts if x in f_a_points]
    assert sorted(requested_f_a, key=lambda q: q.slot) == sorted(f_a_points, key=lambda q: q.slot)
    declined_a = [
        d.event
        for e in events
        if isinstance(e, PeersFetch)
        for d in e.decisions
        if d.peer == 1 and isinstance(d.event, FetchDeclineChainNotPlausible)
    ]
    assert declined_a


@pytest.mark.parametrize("scenario", ["withholding", "adversarial"])
def test_one_peer_at_a_time_no_duplicates(registry: Any, scenario: str) -> None:
    """The m7.7.10 policy (``defaultBlockFetchConfiguration``, bulk sync with one peer): over the
    runs of tests 4 and 5, no block is requested from two peers
    (``tracePropertyNoDuplicateBlocksBetweenPeers``) and the in-flight accounting closes
    (``tracePropertyInFlight``, ouroboros-network ``tests/lib/Test/Ouroboros/Network/BlockFetch.hs``).
    """
    node = _withholding(registry)[0] if scenario == "withholding" else _adversarial(registry)[0]
    time.sleep(0.1)  # let the last batch's completion be traced
    events = node.trace.client_events()
    assert any(isinstance(e.event, AddedFetchRequest) for e in events)
    H.check_no_duplicate_blocks_between_peers(events)
    H.check_in_flight(events)


# ---------------------------------------------------------------------------
# 7. CI:194-230
# ---------------------------------------------------------------------------


def _invalid_run(registry: Any, pipelining: Any) -> tuple[Any, Any, Any, list[Any], Any]:
    node = H.Node(registry, pipelining=pipelining)
    trunk = H.chain(3)
    bad = H.chain(1, after=trunk[-1], fork_no=1, invalid_at=0)[0]
    tree = H.BlockTree(trunk + [bad])
    a = node.connect(H.Peer(1, tree, H.banal(trunk[-1])))
    node.wait_tip(trunk[-1])
    b = node.connect(H.Peer(2, tree, H.banal(bad)))
    H.wait_until(lambda: ("Block", block_point(bad)) in b.served_log, 10, "B serves the bad block")
    return node, a, b, trunk, bad


def test_invalid_block_punishes_the_fetching_thread_only(registry: Any) -> None:
    """``BlockItself`` with pipelining off disconnects (CI:223-224): B's fetch-client thread gets
    ``PeerSentAnInvalidBlockException`` and B's connection ends; A's apps keep running and A's
    chain stays selected.
    """
    node, a, b, trunk, bad = _invalid_run(
        registry, DiffusionPipeliningSupport.DIFFUSION_PIPELINING_OFF
    )
    b.wait_ended(10)
    # The punishment kills B's fetch-client thread (mkPunishThisThread, the throwTo landing in
    # its action). Its unregister then stops B's chain-sync client (bracketFetchClient,
    # CR:75-207), which ends B's connection, so the connection's teardown can reach the fetch
    # client in that masked release and supersede the punishment (``H.raised``). Haskell's
    # B would usually end first on chain-sync's InvalidBlock (invalidBlockRejector,
    # ChainSync/Client.hs:2103-2163), which vibe defers to M7.7.13; here the unregister's
    # 1 s wait for chain-sync times out and kills it.
    fetch = b.outcomes["BlockFetchClient"]
    assert H.raised(fetch, PeerSentAnInvalidBlockException), b.outcomes
    assert a.outcomes == {} and not a.ended.is_set()
    assert node.db.tip() == block_point(trunk[-1])
    assert node.pipelining_stand_in.headers == []
    H.wait_until(lambda: node.handles() == {1}, 5, "B's handle is gone")


def test_invalid_block_with_pipelining_defers_to_the_pipelining_punishment(registry: Any) -> None:
    """``BlockItself`` with pipelining on (CI:225-226): ``mkForDiffusionPipelining``'s punishment
    is called once with the block's header; a first invalid block passes the criterion, so it
    is forgiven and B keeps running.
    """
    node, a, b, trunk, bad = _invalid_run(
        registry, DiffusionPipeliningSupport.DIFFUSION_PIPELINING_ON
    )
    stand_in = node.pipelining_stand_in
    H.wait_until(lambda: stand_in.forgiven, 10, "the punishment is consulted")
    assert stand_in.headers == [bad.header]
    assert stand_in.forgiven == [bad.header]
    time.sleep(0.2)
    assert a.outcomes == {} and b.outcomes == {}
    assert node.db.tip() == block_point(trunk[-1])


# ---------------------------------------------------------------------------
# 8. N BlockFetch/ClientRegistry.hs:95-127
# ---------------------------------------------------------------------------


def test_keep_alive_gates_the_fetch_client(registry: Any) -> None:
    """``bracketFetchClient``'s register waits until the peer's keep-alive client is registered
    (ClientRegistry.hs:104-108): without it the fetch client does not register and the chain-sync
    client is never started; once it runs, both register and its pings update the peer's GSV.
    """
    node = H.Node(registry)
    trunk = H.chain(3)
    peer = node.connect(H.Peer(1, H.BlockTree(trunk), H.banal(trunk[-1]), with_keep_alive=False))
    fcr, kar = node.kernel.get_fetch_client_registry, node.kernel.get_keep_alive_registry
    time.sleep(0.3)
    assert atomically(lambda tx: read_fetch_clients_status(tx, fcr)) == {}
    assert atomically(lambda tx: read_peer_gsvs(tx, kar)) == {}
    assert node.handles() == set()
    assert node.db.tip() == H.pt(None)

    peer.start_keep_alive()
    H.wait_until(
        lambda: 1 in atomically(lambda tx: read_fetch_clients_status(tx, fcr)), 5, "fetch client"
    )
    H.wait_until(
        lambda: atomically(lambda tx: read_peer_gsvs(tx, kar)).get(1, DEFAULT_GSV) != DEFAULT_GSV,
        5,
        "a GSV sample",
    )
    node.wait_tip(trunk[-1])
    assert node.handles() == {1}


# ---------------------------------------------------------------------------
# 9. Teardown on Terminate
# ---------------------------------------------------------------------------


def _no_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the block-fetch waiter's fallback poll far longer than any test wait (m7.7.12d, row 515):
    an app that still ends promptly was woken by its control-message variable.
    """
    monkeypatch.setattr(bcs, "CONTROL_MESSAGE_POLL", 3600.0)


def _assert_left_cleanly(node: Any, peer: Any) -> None:
    fcr, kar = node.kernel.get_fetch_client_registry, node.kernel.get_keep_alive_registry
    assert atomically(lambda tx: read_fetch_clients_status(tx, fcr)) == {}
    assert atomically(lambda tx: read_peer_gsvs(tx, kar)) == {}
    # read_peer_gsvs is an intersection, and a keep-alive entry left alone would block the
    # peer's next keep-alive register (check(peer not in dr)): read each map on its own
    assert not kar.dq_registry.value and not kar.keep_registry.value
    assert not kar.dying_registry.value
    assert node.handles() == set()
    try:
        H.wait_until(lambda: peer_threads(1) == [], 5, "the peer's threads end")
    except AssertionError:
        raise AssertionError(f"threads left: {peer_threads(1)}") from None
    assert peer.pending_on_mux_loop == 0


def test_terminate_ends_the_apps_and_leaves_nothing_behind(
    registry: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``deactivatePeerConnection`` then ``closePeerConnection`` (PeerStateActions.hs:998-999,
    1057-1060): ``Terminate`` to the hot variable ends chain-sync with ``AskedToTerminate`` at its
    next message (``nextStep``, C:1258-1261) and block fetch with ``MsgClientDone``, while
    keep-alive and the connection run on; ``Terminate`` to every variable then ends keep-alive
    with ``MsgDone``, and the connection. Each app leaves its registry, and no thread or pending
    ``LoopChannel`` call is left. Keep-alive's return is recorded before the connection ends:
    the runner closes it once every app has returned, and the peer does not close first (a
    Haskell node keeps an idle inbound connection for ``protocolIdleTimeout``, ``H.Peer.peer_side``).
    """
    _no_poll(monkeypatch)
    node = H.Node(registry)
    trunk = H.chain(4)
    tree = H.BlockTree(trunk)
    peer = node.connect(H.Peer(1, tree, H.banal(trunk[-2])))
    node.wait_tip(trunk[-2])
    peer.control.hot.write(ControlMessage.TERMINATE)
    peer.set_state(H.banal(trunk[-1]))  # chain-sync reads the control message on its next message
    H.wait_until(
        lambda: {"ChainSyncClient", "BlockFetchClient"} <= set(peer.outcomes),
        5,
        "the hot apps end",
    )
    outs = peer.outcomes
    assert isinstance(outs["ChainSyncClient"].result, AskedToTerminate), outs
    assert outs["BlockFetchClient"].error is None, outs
    time.sleep(0.2)
    assert "KeepAliveClient" not in peer.outcomes and not peer.ended.is_set()
    peer.control.terminate()
    peer.wait_ended(5)
    assert peer.outcomes["KeepAliveClient"].error is None, peer.outcomes
    assert ("KeepAliveDone", None) in peer.served_log
    _assert_left_cleanly(node, peer)


def test_close_at_once_tears_the_connection_down(
    registry: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``closePeerConnection`` alone (``Terminate`` to every variable in one transaction): the
    apps end without a poll. Keep-alive sends ``MsgDone`` and returns. If its ``unregister``
    finds the fetch client still registered it throws ``AsyncCancelled`` to it (R:43-96); an
    app killed by an asynchronous exception shuts the mux down (``miniProtocolKilled``,
    ``network-mux/src/Network/Mux.hs:547-579``), which cancels chain-sync, still waiting for the
    server, and keep-alive too if its return is not recorded yet: its release waits for the
    fetch client to go (R:67-96), then races the mux's ``cancelGroup``, in Haskell as here.
    Otherwise the fetch client returns after ``MsgClientDone``, chain-sync ends at its next
    message, and keep-alive's return is recorded.

    The peer reads ``MsgDone`` in every branch, so the test requires it in each. Keep-alive
    reads ``Terminate`` in ``decisionSTM`` after its pong and answers ``SendMsgDone``
    (``keepAliveClient``, ouroboros-network
    ``ouroboros-network/lib/Ouroboros/Network/KeepAlive.hs:42-103``); the driver's ``send``
    has queued the bytes for the muxer when it returns (``muxChannel``,
    ``network-mux/src/Network/Mux.hs:850-900``), and only then does the client return and
    its ``unregister`` throw the ``AsyncCancelled`` that can kill the mux. The kill's
    ``cancelGroup`` stops the mini-protocol threads, not the muxer, which runs until the
    egress queue is empty, for up to 2 s (``miniProtocolKilled``,
    ``network-mux/src/Network/Mux.hs:547-556``). vibe's muxer writes the queued ``MsgDone``
    on its loop's next turn, before the runner's later close (``_close_mux``) runs there. A
    branch in which the peer never reads ``MsgDone`` is one Haskell's ordering rules out.
    Its one CI failure (2026-12-29: all three apps ``AsyncCancelled``, no ``KeepAliveDone``)
    was the harness: the peer's thread was cancelled when the node's connection ended,
    before it handled the ``MsgDone`` already written to it (``H.Peer.overview``,
    M7.7.12e).
    """
    _no_poll(monkeypatch)
    node = H.Node(registry)
    trunk = H.chain(4)
    tree = H.BlockTree(trunk)
    peer = node.connect(H.Peer(1, tree, H.banal(trunk[-2])))
    node.wait_tip(trunk[-2])
    peer.control.terminate()
    H.wait_until(lambda: "KeepAliveClient" in peer.outcomes, 5, "keep-alive ends")
    peer.set_state(H.banal(trunk[-1]))
    peer.wait_ended(5)
    outs = peer.outcomes
    ended = list(outs)  # in the order the outcomes were recorded
    ka, bf, cs = outs["KeepAliveClient"], outs["BlockFetchClient"], outs["ChainSyncClient"]
    assert ("KeepAliveDone", None) in peer.served_log, outs
    if isinstance(bf.error, AsyncCancelled):
        assert ka.error is None or (
            isinstance(ka.error, AsyncCancelled)
            and ended.index("BlockFetchClient") < ended.index("KeepAliveClient")
        ), outs
        assert isinstance(cs.error, AsyncCancelled) or isinstance(cs.result, AskedToTerminate), (
            outs
        )
    else:
        assert ka.error is None, outs
        assert bf.error is None, outs
        assert isinstance(cs.result, AskedToTerminate), outs
    _assert_left_cleanly(node, peer)


# ---------------------------------------------------------------------------
# 10. M7.7.13: a chain-sync client exception drops the peer's whole connection
# ---------------------------------------------------------------------------
#
# A ChainSyncClientException ends the client's thread (``disconnect = throwIO``, C:897);
# the mux records the mini-protocol's exception (``jobHandler``, network-mux
# ``network-mux/src/Network/Mux.hs:441-447``) and its monitor fails the whole mux with it
# (``MiniProtocolException``: ``muxStatus`` ``Failed``, ``throwIO``, Mux.hs:614-621), so
# every other mini-protocol of the connection ends too. The node's rethrow policy maps the
# exception to ``ShutdownPeer``, also inside ``ExceptionInLinkedThread``
# (``consensusRethrowPolicy``, ouroboros-consensus
# ``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/RethrowPolicy.hs:50-144``:
# ``ChainSyncClientException`` is ``theyBuggyOrEvil`` at :117, the nested dispatch at
# :119-122, ``theyBuggyOrEvil = ShutdownPeer`` at :139): the peer goes, the node stays.


def _scripted_chain_sync(monkeypatch: pytest.MonkeyPatch, tree: Any, script: list[Any]) -> None:
    """Serve ``script`` to the peer whose block tree is ``tree``, one ``MsgRollForward`` per
    ``MsgRequestNext``, whatever its headers are; other peers get the scheduled server.

    The script's last header is the tip it announces. ``MsgFindIntersect`` is answered at
    Origin (the node's chain is empty when the client starts). Once the script is spent it
    answers ``MsgAwaitReply`` and waits.
    """
    scheduled = H.chain_sync_server

    async def server(channel: Any, served: Any, sent: list[Any]) -> None:
        if served.tree is not tree:
            await scheduled(channel, served, sent)
            return
        reader = H._CborReader(channel)
        tip = encode_tip(H._tip_of(script[-1]))
        left = list(script)
        while True:
            msg = await reader.next()
            if msg == [7]:  # MsgDone
                return
            if msg[0] == 4:  # MsgFindIntersect
                assert ORIGIN in [H._point_of_term(p) for p in msg[1]], msg
                await channel.send(b"\x83\x05" + encode_point(ORIGIN) + tip)
                continue
            assert msg == [0], msg  # MsgRequestNext
            if not left:
                await channel.send(b"\x81\x01")  # MsgAwaitReply
                await asyncio.Event().wait()
            b = left.pop(0)
            sent.append(("RollForward", block_point(b)))
            await channel.send(H._cs_roll_forward(b, H._tip_of(script[-1])))

    monkeypatch.setattr(H, "chain_sync_server", server)


def _record_runs(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """Record how every ``InitiatorConnection.run`` ends: ``("returned", outcomes)`` or
    ``("raised", exc)``; a raise is re-raised.
    """
    runs: list[tuple[str, Any]] = []
    run = InitiatorConnection.run

    def recording(self: InitiatorConnection) -> Any:
        try:
            out = run(self)
        except BaseException as exc:
            runs.append(("raised", exc))
            raise
        runs.append(("returned", out))
        return out

    monkeypatch.setattr(InitiatorConnection, "run", recording)
    return runs


def _candidate_head(node: Any, pid: int) -> Any:
    """The head of peer ``pid``'s chain-sync candidate (``csCandidate`` of its handle), if registered."""
    handle = atomically(node.kernel.get_chain_sync_handles.cschc_map).get(pid)
    if handle is None:
        return None
    return atomically(lambda tx: tx.read(handle.csch_state)).cs_candidate.head_point()


def _assert_the_connection_dropped(peer: Any, failure: BaseException) -> None:
    """The connection ended on ``failure``: every app ended, the mux ended and was closed."""
    assert peer.connection is not None
    assert peer.connection.failure is failure, peer.connection.results()
    assert set(peer.outcomes) == set(H.APPS), peer.outcomes
    assert MUX in peer.connection.results()
    assert peer._mux is not None and peer._mux.is_closed


def test_a_header_error_drops_the_whole_connection_and_the_node_runs_on(
    registry: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G19 ``dup_header_repeat`` over a real connection: the peer serves blocks 0-5, then
    block 5's header again. The chain-sync client raises ``HeaderError`` (``UnexpectedBlockNo
    6 5``, ``validateEnvelope``, HeaderValidation.hs:377-389) through ``disconnect = throwIO``
    (C:897, C:1928-1932). The connection's runner ends the whole connection on it, as the mux
    fails on a mini-protocol exception (Mux.hs:614-621): the block-fetch, keep-alive and
    tx-submission threads end too and the mux is closed. The rethrow policy says
    ``ShutdownPeer`` (``consensusRethrowPolicy``, RethrowPolicy.hs:117, 139), so the node runs
    on: its ChainDB adopts a second peer's longer chain afterwards.

    Fails if the drop does not happen: an app that swallows the exception keeps the
    connection up, and :meth:`H.Peer.wait_ended` times out.
    """
    node = H.Node(registry)
    c = H.chain(6)
    tree = H.BlockTree(c)
    _scripted_chain_sync(monkeypatch, tree, [*c, c[5]])
    peer = node.connect(H.Peer(1, tree, H.banal(c[5])))
    peer.wait_ended(30)
    cs = peer.outcomes["ChainSyncClient"]
    exc = cs.error
    assert isinstance(exc, HeaderError), peer.outcomes
    assert exc.point == block_point(c[5])
    assert isinstance(exc.error, HeaderEnvelopeFailure), exc.error
    assert exc.error.error == UnexpectedBlockNo(expected=6, actual=5)
    assert [p for k, p in peer.served_log if k == "RollForward"] == [
        *(block_point(b) for b in c),
        block_point(c[5]),
    ]
    _assert_the_connection_dropped(peer, exc)
    assert shuts_down_node(exc) is False
    _assert_left_cleanly(node, peer)

    # The node runs on: a second peer's chain, one block past c[5], is adopted.
    more = H.chain(1, after=c[5])
    other = node.connect(H.Peer(2, H.BlockTree(c + more), H.banal(more[0])))
    node.wait_tip(more[0], 30)
    assert node.db.selection() == c + more
    assert other.outcomes == {} and not other.ended.is_set()
    assert node.handles() == {2}


def test_an_invalid_block_in_the_candidate_drops_the_connection_through_the_linked_watcher(
    registry: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``invalidBlockRejector`` (C:2103-2163) over a real connection, pipelining on.

    The peer serves five headers and withholds their blocks, so its candidate holds all five.
    Marking the candidate's tip invalid does nothing: under ``DiffusionPipeliningOn`` the tip
    may be tentative and is skipped (``drop 1``, C:2139-2152). Marking the header before it
    invalid (``addInvalidBlock``, ouroboros-consensus
    ``.../Storage/ChainDB/Impl/ChainSel.hs:1364-1370``) wakes the ``rejectInvalidBlocks`` watcher,
    which raises ``InvalidBlock`` through its ``disconnect`` (C:2155-2162). ``withWatcher``
    runs it in a ``withAsync`` thread ``link``-ed to the client (ouroboros-consensus
    ``Ouroboros/Consensus/Util/STM.hs:218-221``), so the client dies with
    ``ExceptionInLinkedThread "ChainSync.Client.rejectInvalidBlocks" (InvalidBlock ..)``, and
    the connection ends on it (Mux.hs:614-621). In vibe the wrapper is a ``SystemExit``
    subclass: the connection's runner records it and returns, nothing re-raises it into the
    peer's thread or the test's, and the rethrow policy looks through it to ``ShutdownPeer``
    (RethrowPolicy.hs:119-122, 139).

    Fails if the drop does not happen: an app that swallows the exception keeps the
    connection up, and :meth:`H.Peer.wait_ended` times out.
    """
    runs = _record_runs(monkeypatch)
    node = H.Node(registry, pipelining=DiffusionPipeliningSupport.DIFFUSION_PIPELINING_ON)
    trunk = H.chain(5)
    tree = H.BlockTree(trunk)
    peer = node.connect(H.Peer(1, tree, H.NodeState(tip=trunk[-1], header=trunk[-1])))
    H.wait_until(
        lambda: _candidate_head(node, 1) == block_point(trunk[-1]),
        30,
        "the candidate reaches the peer's tip",
    )
    assert node.db.tip() == H.pt(None)
    invalid = node.db.cdb.cdb_invalid

    def mark(b: Any, reason: str) -> None:
        _add_invalid_block(invalid, reason, RealPoint(b.header.slot, b.header.hash))

    mark(trunk[-1], "the tip")
    time.sleep(1.5)  # past the watcher's 1 s re-check, should the wake be missed
    assert peer.outcomes == {} and not peer.ended.is_set(), peer.outcomes

    mark(trunk[-2], "behind the tip")
    peer.wait_ended(30)
    exc = peer.outcomes["ChainSyncClient"].error
    assert isinstance(exc, ExceptionInLinkedThread), peer.outcomes
    assert isinstance(exc, SystemExit)
    assert exc.label == REJECT_INVALID_BLOCKS_LABEL
    inner = exc.exception
    assert isinstance(inner, InvalidBlock), inner
    assert inner.point == block_point(trunk[-2])
    assert inner.hash == trunk[-2].header.hash
    assert inner.reason == "behind the tip"
    _assert_the_connection_dropped(peer, exc)
    assert shuts_down_node(exc) is False
    # the runner returned the outcomes: the SystemExit did not escape it
    assert [kind for kind, _ in runs] == ["returned"], runs
    assert runs[0][1]["ChainSyncClient"].error is exc
    _assert_left_cleanly(node, peer)

    # The node runs on: a second peer's chain, short of the invalid blocks, is adopted.
    other = node.connect(H.Peer(2, H.BlockTree(trunk[:3]), H.banal(trunk[2])))
    node.wait_tip(trunk[2], 30)
    assert other.outcomes == {} and not other.ended.is_set()
    assert node.handles() == {2}


# ---------------------------------------------------------------------------
# aTxSubmission2Client (M7.7.11b): the fourth app relays the node's mempool
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Tx:
    """``Tx TxId`` of ouroboros-network's tests: an id and an advertised size."""

    txid: int
    size: int = 100


def _enc_tx(tx: _Tx) -> bytes:
    return cbor2.dumps([tx.txid, tx.size])


def _dec_tx(d: Any) -> _Tx:
    d.decode_list_len_of(2)
    return _Tx(d.decode_int(), d.decode_word32())


#: ``txSubmissionCodec2`` of the Haskell tests (``Serialise`` txids and txs).
_TX_CODEC = tsc.codec_tx_submission2(cbor2.dumps, lambda d: d.decode_int(), _enc_tx, _dec_tx)


class _RecordingWriter:
    """The peer's ``TxSubmissionMempoolWriter``: it takes every tx, in order."""

    def __init__(self) -> None:
        self.added: list[_Tx] = []
        self._lock = threading.Lock()

    def tx_id(self, tx: _Tx) -> int:
        return tx.txid

    async def mempool_add_txs(self, txs: list[_Tx]) -> tuple[list[int], list[tuple[int, Any]]]:
        with self._lock:
            self.added.extend(txs)
        return [t.txid for t in txs], []

    def seen(self) -> list[_Tx]:
        with self._lock:
            return list(self.added)


def _append(mp: Any, txs: list[_Tx]) -> None:
    """Add ``txs`` at the end of a ``Mempool.Simple`` in one transaction (as its tests ``modifyTVar``)."""

    def stm(t: Any) -> None:
        ms = t.read(mp.var)
        seq = ms.mempool_seq + tuple(sm.WithIndex(ms.next_idx + i, tx) for i, tx in enumerate(txs))
        t.write(
            mp.var,
            sm.MempoolSeq(ms.mempool_set | {tx.txid for tx in txs}, seq, ms.next_idx + len(txs)),
        )

    atomically(stm)


def test_tx_submission_client_relays_the_mempool_and_ends_on_terminate(registry: Any) -> None:
    """``aTxSubmission2Client`` (NTN:935-956) on its own thread, against a Haskell-style inbound.

    The peer runs the V1 inbound (``Inbound/V1.hs``) with no init delay; the node's client
    (``txSubmissionOutbound`` over the reader, ``maxUnacknowledgedTxIds = 10``) announces the
    mempool's transactions and sends the ones the inbound asks for, in mempool order. Two
    added while the inbound's blocking ``MsgRequestTxIds`` waits wake the client's wait (in
    the app's own thread, on the mempool ``TVar``). ``Terminate`` on the hot variable
    (``deactivatePeerConnection``, PeerStateActions.hs:996-1004) ends that wait: the client
    answers ``MsgDone`` and returns (``NoInitiatorResult``), the inbound reads the
    ``MsgDone``, and keep-alive runs on.

    The test deactivates, then closes, because a close alone races, in Haskell as here.
    ``Terminate`` to every variable also ends keep-alive. Its ``unregister`` throws
    ``AsyncCancelled`` to a fetch client still registered (``bracketKeepAliveClient``,
    ouroboros-network ``Ouroboros/Network/KeepAlive/Registry.hs:66-96``). The kill shuts
    the mux down (``miniProtocolKilled``, ``network-mux/src/Network/Mux.hs:547-579``), and
    its ``cancelGroup`` cancels a tx-submission client that has not yet answered
    ``MsgDone``. That branch is ``test_close_at_once_tears_the_connection_down``'s. A
    close-only version of this test failed once in CI (2026-12-30, the client
    ``AsyncCancelled`` with the fetch client killed).
    """
    first = [_Tx(i) for i in range(1, 4)]
    later = [_Tx(i) for i in range(4, 6)]
    mp = sm.new(lambda tx: tx.txid, first)
    node = H.Node(
        registry,
        tx_submission_reader=lambda _reg: sm.get_reader(
            lambda tx: tx.txid, lambda tx: tx.size, mp
        ),
        tx_codec=_TX_CODEC,
    )
    trunk = H.chain(3)
    writer = _RecordingWriter()
    peer = node.connect(
        H.Peer(1, H.BlockTree(trunk), H.banal(trunk[-2]), tx_codec=_TX_CODEC, tx_writer=writer)
    )
    H.wait_until(lambda: writer.seen() == first, 10, "the inbound adds the first three")
    _append(mp, later)
    H.wait_until(lambda: writer.seen() == first + later, 10, "the inbound adds the later two")
    assert "TxSubmissionClient" not in peer.outcomes
    node.wait_tip(trunk[-2])
    peer.control.hot.write(ControlMessage.TERMINATE)
    peer.set_state(H.banal(trunk[-1]))  # chain-sync reads the control message on its next message
    H.wait_until(
        lambda: (
            {"ChainSyncClient", "BlockFetchClient", "TxSubmissionClient"} <= set(peer.outcomes)
        ),
        10,
        "the hot apps end",
    )
    outs = peer.connection.results()  # every outcome, the mux's included
    out = outs["TxSubmissionClient"]
    assert out.error is None and out.result is None, outs
    H.wait_until(
        lambda: ("TxSubmissionDone", None) in peer.served_log, 5, "the inbound reads MsgDone"
    )
    assert "KeepAliveClient" not in peer.outcomes and not peer.ended.is_set(), outs
    peer.control.terminate()
    peer.wait_ended(10)
    assert peer.outcomes["TxSubmissionClient"] == out


# ---------------------------------------------------------------------------
# Measurement (recorded in docs/development/subsystems/miniprotocols-n2n.md; not a gate)
# ---------------------------------------------------------------------------


# The peer's own thread, its overview thread, the node's mux thread, the four app threads
# and the chain-sync client's rejectInvalidBlocks watcher (withWatcher, Client.hs:381-384).
PEER_THREADS = 8


def test_measure_threads_and_rss_per_peer(registry: Any) -> None:
    """Threads and RSS of 1 and of 10 connected peers, each with its four app threads.

    Per peer the harness also runs the peer's own thread, its overview thread and the
    node's mux thread, and the chain-sync client runs its rejectInvalidBlocks watcher in a
    thread of its own, so a peer adds eight threads here; on the node a connection adds
    the four app threads, the watcher and the connection's runner thread.
    """
    node = H.Node(registry)
    trunk = H.chain(3)
    tree = H.BlockTree(trunk)
    # Only the threads this test starts: a thread an earlier test left on this worker may
    # end at any time, which would move a process-wide count (threading.active_count).
    base = set(threading.enumerate())

    def ours() -> int:
        return len(set(threading.enumerate()) - base)

    base_threads, base_rss = 0, H.rss_bytes()
    node.connect(H.Peer(1, tree, H.banal(trunk[-1])))
    node.wait_tip(trunk[-1])
    H.wait_until(lambda: node.handles() == {1}, 5, "peer 1 registered")
    # A peer's chain-sync handle registers before all of its app threads have started,
    # so a count taken right then can miss one under load (6.9/peer on the runner): wait
    # until each peer's eight threads are up before measuring.
    H.wait_until(lambda: ours() == PEER_THREADS, 5, f"peer 1's {PEER_THREADS} threads")
    one_threads, one_rss = ours(), H.rss_bytes()
    for pid in range(2, 11):
        node.connect(H.Peer(pid, tree, H.banal(trunk[-1])))
    H.wait_until(lambda: node.handles() == set(range(1, 11)), 10, "10 peers registered")
    H.wait_until(lambda: ours() == 10 * PEER_THREADS, 10, f"10 peers' {10 * PEER_THREADS} threads")
    ten_threads, ten_rss = ours(), H.rss_bytes()
    print(
        "\nper-peer measurement:"
        f" threads base={base_threads} one={one_threads} ten={ten_threads}"
        f" ({(ten_threads - one_threads) / 9:.1f}/peer);"
        f" rss base={base_rss} one={one_rss} ten={ten_rss}"
        f" ({(ten_rss - one_rss) / 9 / 1024:.0f} KiB/peer)"
    )
    assert ten_threads - one_threads == 9 * (one_threads - base_threads)
