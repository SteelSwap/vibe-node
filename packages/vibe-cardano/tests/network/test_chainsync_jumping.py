"""Hand-traced unit tests of the ChainSync jumping governor (M7.7.15a).

Each test mirrors the Haskell lines it cites, in ouroboros-consensus 88ae3dbc
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client/Jumping.hs``
(J) and ``.../Client/State.hs`` (ST). These expectations are read off the
Haskell code by hand; they are not Haskell's answers. The Haskell answers
come from the M7.0.16 ``genesis-traces`` image
(``tests/conformance/network/test_csj_governor_vectors.py``, pending), and
the whole-client evidence (the upstream CSJ tests run in the peer simulator)
from M7.7.15b.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
from vibe.cardano.network.block import ORIGIN, HeaderFields, block_point
from vibe.cardano.network.chainsync_client_state import (
    DYNAMO_STARTED,
    ChainSyncClientHandle,
    ChainSyncClientHandleCollection,
    Disengaged,
    DisengagedInitState,
    Dynamo,
    DynamoStarting,
    FoundIntersection,
    Happy,
    Jumper,
    JumperInitState,
    JumpInfo,
    LookingForIntersection,
    Objector,
    ObjectorInitState,
    initial_chain_sync_state,
    new_chain_sync_client_handle_collection,
)
from vibe.cardano.network.chainsync_jumping import (
    NO_JUMPING,
    RESTART,
    RUN_NORMALLY,
    AcceptedJump,
    BecomingObjector,
    BlockedOnJump,
    CsjInvariantViolation,
    InitializedAsDynamo,
    JumpInstruction,
    JumpTo,
    JumpToGoodPoint,
    NoLongerDynamo,
    NoLongerObjector,
    PeerContext,
    RejectedJump,
    RotatedDynamo,
    SentJumpInstruction,
    TraceCsjReason,
    elect_new_objector,
    make_context,
    mk_jumping,
    next_instruction,
    on_await_reply,
    on_roll_backward,
    on_roll_forward,
    process_jump_result,
    register_client,
    rotate_dynamo,
    strip_context,
    unregister_client,
    update_jump_info,
)
from vibe.cardano.node.gsm import GsmState
from vibe.core.stm import RetryTransaction, Transaction, TVar, atomically

DISENGAGED_DONE = Disengaged(DisengagedInitState.DISENGAGED_DONE)
FRESH = Happy(JumperInitState.FRESH_JUMPER, None)


# ---------------------------------------------------------------------------
# Helpers: a chain of headers, jump infos and a handle collection
# ---------------------------------------------------------------------------


def hdr(slot: int, fork: int = 0) -> HeaderFields:
    """A header at ``slot`` (block number = slot) on fork ``fork``."""
    return HeaderFields(slot=slot, block_no=slot, hash=bytes([fork]) + slot.to_bytes(31, "big"))


def chain(*slots: int, fork: int = 0) -> AnchoredFragment[HeaderFields]:
    """A genesis-anchored fragment of headers at ``slots``."""
    return AnchoredFragment(ANCHOR_GENESIS, [hdr(s, fork) for s in slots])


def ji(fragment: AnchoredFragment[HeaderFields]) -> JumpInfo:
    """A jump info whose theirs and ours are ``fragment`` (only theirs matters to J)."""
    return JumpInfo(
        most_recent_intersection=ORIGIN,
        our_fragment=AnchoredFragment.empty(ANCHOR_GENESIS),
        their_fragment=fragment,
        their_header_state_history=None,
    )


class Env:
    """A handle collection, its CSJ context and the traced events."""

    def __init__(self, jump_size: int = 10) -> None:
        self.col: ChainSyncClientHandleCollection[str] = new_chain_sync_client_handle_collection()
        self.events: list[Any] = []
        self.ctx = atomically(lambda tx: make_context(tx, self.col, jump_size, self.events.append))
        self.peers: dict[str, PeerContext[str]] = {}

    def register(self, peer: str, gsm: GsmState = GsmState.PRE_SYNCING) -> Any:
        """``acquireContext``'s registration (Client.hs:441-458), returning the trace."""
        cs_state = TVar(initial_chain_sync_state())

        def mk_handle(jumping: TVar) -> ChainSyncClientHandle:
            return ChainSyncClientHandle(
                csch_gdd_kill=lambda: None,
                csch_on_gsm_state_changed=lambda _tx, _s, _t: None,
                csch_state=cs_state,
                csch_jumping=jumping,
                csch_jump_info=TVar(None),
            )

        pctx, ev = atomically(
            lambda tx: register_client(tx, gsm, self.ctx, peer, cs_state, mk_handle)
        )
        self.peers[peer] = pctx
        return ev

    def state(self, peer: str) -> Any:
        return self.peers[peer].handle.csch_jumping.value

    def set_state(self, peer: str, st: Any) -> None:
        atomically(lambda tx: tx.write(self.peers[peer].handle.csch_jumping, st))

    def jump_info(self, peer: str) -> JumpInfo | None:
        return self.peers[peer].handle.csch_jump_info.value

    def set_jump_info(self, peer: str, j: JumpInfo | None) -> None:
        atomically(lambda tx: tx.write(self.peers[peer].handle.csch_jump_info, j))

    def candidate(self, peer: str) -> AnchoredFragment[HeaderFields]:
        return self.peers[peer].handle.csch_state.value.cs_candidate

    def seq(self) -> list[str]:
        return [p for p, _ in atomically(self.col.cschc_seq)]

    def run(self, f: Any, peer: str, *args: Any, **kwargs: Any) -> Any:
        return atomically(lambda tx: f(tx, self.peers[peer], *args, **kwargs))


# ---------------------------------------------------------------------------
# JumpInfo (ST:260-277)
# ---------------------------------------------------------------------------


def test_jump_info_equality_is_on_their_fragments_head_point() -> None:
    """``(==) = (==) `on` headPoint . jTheirFragment`` (ST:276-277)."""
    a = ji(chain(1, 2, 3))
    b = JumpInfo(block_point(hdr(3)), chain(9), chain(3), "other history")
    assert a == b
    assert hash(a) == hash(b)
    assert a != ji(chain(1, 2))


# ---------------------------------------------------------------------------
# registerClient / engageClient (J:842-882)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("gsm", [GsmState.PRE_SYNCING, GsmState.SYNCING])
def test_first_engaged_peer_is_the_dynamo_at_its_anchor_slot(gsm: GsmState) -> None:
    """No dynamo yet: ``Dynamo DynamoStarted (pointSlot (anchorPoint csCandidate))``,
    traced ``InitializedAsDynamo`` (J:876-879). A fresh candidate is anchored at genesis.
    """
    env = Env()
    assert env.register("a", gsm) == InitializedAsDynamo()
    assert env.state("a") == Dynamo(DYNAMO_STARTED, ORIGIN)
    assert env.seq() == ["a"]


def test_later_peers_are_fresh_jumpers_holding_the_dynamos_jump_info() -> None:
    """``newJumper mJustInfo (Happy FreshJumper Nothing)`` with the dynamo's
    ``cschJumpInfo`` (J:880-882); appended to the sequence (J:860-862).
    """
    env = Env()
    env.register("a")
    j = ji(chain(1, 2))
    env.set_jump_info("a", j)
    assert env.register("b") is None
    st = env.state("b")
    assert isinstance(st, Jumper)
    assert st.jumper_state == FRESH
    assert st.next_jump_var.value is j
    assert env.seq() == ["a", "b"]


def test_a_peer_registering_while_caught_up_is_disengaged() -> None:
    """``GSM.CaughtUp -> pure (Disengaged DisengagedDone, Nothing)`` (J:856),
    even when there is no dynamo yet.
    """
    env = Env()
    assert env.register("a", GsmState.CAUGHT_UP) is None
    assert env.state("a") == DISENGAGED_DONE
    env.register("b")
    assert env.state("b") == Dynamo(DYNAMO_STARTED, ORIGIN)


# ---------------------------------------------------------------------------
# nextInstruction (J:424-459)
# ---------------------------------------------------------------------------


def test_next_instruction_of_disengaged_peers() -> None:
    """``DisengagedDone -> RunNormally``; ``Disengaging -> DisengagedDone, Restart`` (J:431-434)."""
    env = Env()
    env.register("a", GsmState.CAUGHT_UP)
    assert env.run(next_instruction, "a", block=False) is RUN_NORMALLY
    env.set_state("a", Disengaged(DisengagedInitState.DISENGAGING))
    assert env.run(next_instruction, "a", block=False) is RESTART
    assert env.state("a") == DISENGAGED_DONE


def test_starting_dynamo_and_objector_jump_to_their_good_point_once() -> None:
    """``DynamoStarting ji -> DynamoStarted, JumpToGoodPoint ji``; ``Objector Starting``
    likewise; once started both run normally (J:435-445).
    """
    env = Env()
    env.register("a")
    env.register("b")
    j = ji(chain(1, 2))
    env.set_state("a", Dynamo(DynamoStarting(j), 5))
    assert env.run(next_instruction, "a", block=False) == JumpInstruction(JumpToGoodPoint(j))
    assert env.state("a") == Dynamo(DYNAMO_STARTED, 5)
    assert env.run(next_instruction, "a", block=False) is RUN_NORMALLY
    bad = block_point(hdr(3))
    env.set_state("b", Objector(ObjectorInitState.STARTING, j, bad))
    assert env.run(next_instruction, "b", block=False) == JumpInstruction(JumpToGoodPoint(j))
    assert env.state("b") == Objector(ObjectorInitState.STARTED, j, bad)
    assert env.run(next_instruction, "b", block=False) is RUN_NORMALLY


def test_a_jumper_with_no_jump_waits() -> None:
    """``Nothing -> Strict.Left <$> retry_`` (J:447-448): ``pure ()`` gives ``Left ()``
    (``None``), ``retry`` blocks.
    """
    env = Env()
    env.register("a")
    env.register("b")
    assert env.run(next_instruction, "b", block=False) is None
    with pytest.raises(RetryTransaction):
        next_instruction(Transaction(), env.peers["b"], block=True)


def test_a_jumper_jumps_once_and_a_fresh_jumper_becomes_started() -> None:
    """``Just jumpInfo -> writeTVar nextJumpVar Nothing``; ``Happy FreshJumper m ->
    Happy StartedJumper m``; ``JumpTo jumpInfo`` (J:449-457).
    """
    env = Env()
    env.register("a")
    j = ji(chain(1, 2))
    env.set_jump_info("a", j)
    env.register("b")
    assert env.run(next_instruction, "b", block=False) == JumpInstruction(JumpTo(j))
    st = env.state("b")
    assert st.next_jump_var.value is None
    assert st.jumper_state == Happy(JumperInitState.STARTED_JUMPER, None)
    # A jumper in another state keeps it (the ``_ -> pure ()`` arm, J:456).
    lfi = LookingForIntersection(j, j)
    env.set_state("b", Jumper(st.next_jump_var, lfi))
    atomically(lambda tx: tx.write(st.next_jump_var, j))
    assert env.run(next_instruction, "b", block=False) == JumpInstruction(JumpTo(j))
    assert env.state("b").jumper_state is lfi


# ---------------------------------------------------------------------------
# onRollForward (J:471-511)
# ---------------------------------------------------------------------------


def three_peers(jump_size: int = 10) -> Env:
    env = Env(jump_size)
    for p in ("a", "b", "c"):
        env.register(p)
    return env


def test_dynamo_triggers_jumps_strictly_past_the_boundary_from_origin() -> None:
    """``succWithOrigin (pointSlot point) > jumpSize + succWithOrigin lastJumpSlot`` (J:489-490):
    with ``lastJumpSlot = Origin`` and jump size 10, slot 9 does not trigger, slot 10 does.
    """
    env = three_peers()
    j = ji(chain(3, 6, 9))
    env.set_jump_info("a", j)
    assert env.run(on_roll_forward, "a", block_point(hdr(9))) is None
    assert env.state("b").next_jump_var.value is None
    ev = env.run(on_roll_forward, "a", block_point(hdr(10)))
    assert ev == SentJumpInstruction(block_point(hdr(9)))
    # The dynamo's last jump slot is its jump info's head slot (J:497-500).
    assert env.state("a") == Dynamo(DYNAMO_STARTED, 9)
    for p in ("b", "c"):
        assert env.state(p).next_jump_var.value is j


def test_dynamo_boundary_after_a_jump() -> None:
    """``lastJumpSlot = At 20``, jump size 10: ``slot + 1 > 31``, so 30 does not trigger, 31 does."""
    env = three_peers()
    env.set_state("a", Dynamo(DYNAMO_STARTED, 20))
    env.set_jump_info("a", ji(chain(20, 30)))
    assert env.run(on_roll_forward, "a", block_point(hdr(30))) is None
    assert env.run(on_roll_forward, "a", block_point(hdr(31))) == SentJumpInstruction(
        block_point(hdr(30))
    )


def test_only_happy_jumpers_are_told_to_jump() -> None:
    """``Jumper nextJumpVar Happy{} -> writeTVar nextJumpVar (Just jumpInfo)``; others not (J:502-505)."""
    env = three_peers()
    old = ji(chain(1))
    var_c = TVar(None)
    env.set_state("c", Jumper(var_c, LookingForIntersection(old, old)))
    j = ji(chain(5, 10))
    env.set_jump_info("a", j)
    env.run(on_roll_forward, "a", block_point(hdr(11)))
    assert env.state("b").next_jump_var.value is j
    assert var_c.value is None


def test_dynamo_without_jump_info_is_an_invariant_violation() -> None:
    """``setJumps Nothing = error "onRollForward: Dynamo without jump info"`` (J:495)."""
    env = three_peers()
    with pytest.raises(CsjInvariantViolation, match="Dynamo without jump info"):
        env.run(on_roll_forward, "a", block_point(hdr(50)))


def test_objector_receiving_its_bad_point_is_disengaged() -> None:
    """``Objector _ _ badPoint | badPoint == point -> disengage; electNewObjector``
    traced ``NoLongerObjector _ BecauseCsjDisengage`` (J:481-485). Other points: nothing.
    """
    env = three_peers()
    good = ji(chain(1))
    bad = block_point(hdr(4))
    env.set_state("b", Objector(ObjectorInitState.STARTED, good, bad))
    env.set_jump_info("b", good)
    found = FoundIntersection(ObjectorInitState.STARTING, good, block_point(hdr(6)))
    env.set_state("c", Jumper(TVar(None), found))
    assert env.run(on_roll_forward, "b", block_point(hdr(3))) is None
    ev = env.run(on_roll_forward, "b", bad)
    assert ev == NoLongerObjector("c", TraceCsjReason.BECAUSE_CSJ_DISENGAGE)
    assert env.state("b") == DISENGAGED_DONE
    assert env.jump_info("b") is None  # disengageWith clears the jump info (J:776)
    assert env.state("c") == Objector(ObjectorInitState.STARTING, good, block_point(hdr(6)))


@pytest.mark.parametrize("state", ["disengaged", "jumper"])
def test_roll_forward_of_disengaged_and_jumpers_does_nothing(state: str) -> None:
    """``Disengaged{} -> pure Nothing``; ``Jumper{} -> pure Nothing`` (J:486-487)."""
    env = three_peers()
    if state == "disengaged":
        env.set_state("b", DISENGAGED_DONE)
    before = env.state("b")
    assert env.run(on_roll_forward, "b", block_point(hdr(99))) is None
    assert env.state("b") == before


# ---------------------------------------------------------------------------
# onRollBackward (J:518-540)
# ---------------------------------------------------------------------------


def test_dynamo_rolling_back_before_its_last_jump_is_replaced() -> None:
    """``Dynamo _ lastJumpSlot | slot < lastJumpSlot -> disengage; backfillDynamo`` (J:536-540);
    ``Origin < At _``; a rollback to the last jump slot itself changes nothing.
    """
    env = three_peers()
    env.set_state("a", Dynamo(DYNAMO_STARTED, 20))
    assert env.run(on_roll_backward, "a", 20) is None
    ev = env.run(on_roll_backward, "a", ORIGIN)
    assert ev == NoLongerDynamo("b", TraceCsjReason.BECAUSE_CSJ_DISENGAGE)
    assert env.state("a") == DISENGAGED_DONE
    assert isinstance(env.state("b"), Dynamo)


def test_dynamo_at_origin_never_rolls_back_before_its_last_jump() -> None:
    """``slot < Origin`` is false for every slot (J:537)."""
    env = three_peers()
    assert env.run(on_roll_backward, "a", ORIGIN) is None
    assert env.state("a") == Dynamo(DYNAMO_STARTED, ORIGIN)


def test_objector_rolling_back_before_its_bad_point_is_disengaged() -> None:
    """``Objector _ _ badPoint | slot < pointSlot badPoint`` (J:529-533)."""
    env = three_peers()
    good = ji(chain(1))
    env.set_state("b", Objector(ObjectorInitState.STARTED, good, block_point(hdr(4))))
    assert env.run(on_roll_backward, "b", 4) is None
    ev = env.run(on_roll_backward, "b", 3)
    assert ev == NoLongerObjector(None, TraceCsjReason.BECAUSE_CSJ_DISENGAGE)
    assert env.state("b") == DISENGAGED_DONE


# ---------------------------------------------------------------------------
# onAwaitReply (J:546-566)
# ---------------------------------------------------------------------------


def test_await_reply_of_the_dynamo_promotes_a_started_objector() -> None:
    """``Dynamo{} -> disengage; backfillDynamo``; backfill prefers an ``Objector Started``
    (J:966-970), which becomes ``Dynamo DynamoStarted`` at its good jump's head slot
    (J:998-1002); every other engaged peer becomes a fresh jumper with the new dynamo's
    jump info (J:1014-1020).
    """
    env = three_peers()
    good = ji(chain(1, 2, 7))
    env.set_state("c", Objector(ObjectorInitState.STARTED, good, block_point(hdr(8))))
    jc = ji(chain(1, 2, 7, 8, 9))
    env.set_jump_info("c", jc)
    ev = env.run(on_await_reply, "a")
    assert ev == NoLongerDynamo("c", TraceCsjReason.BECAUSE_CSJ_DISENGAGE)
    assert env.state("a") == DISENGAGED_DONE
    assert env.state("c") == Dynamo(DYNAMO_STARTED, 7)
    st_b = env.state("b")
    assert st_b.jumper_state == FRESH
    assert st_b.next_jump_var.value is jc


def test_await_reply_of_the_dynamo_with_no_objector_takes_the_first_engaged_peer() -> None:
    """``findNonDisengaged`` in sequence order (J:971-972, :1027-1028); the promoted jumper
    with jump info ``j`` becomes ``Dynamo (DynamoStarting j) (headSlot csCandidate)``
    (J:1005-1011).
    """
    env = three_peers()
    env.set_state("b", DISENGAGED_DONE)
    j = ji(chain(1, 2))
    env.set_jump_info("c", j)
    ev = env.run(on_await_reply, "a")
    assert ev == NoLongerDynamo("c", TraceCsjReason.BECAUSE_CSJ_DISENGAGE)
    assert env.state("c") == Dynamo(DynamoStarting(j), ORIGIN)
    assert env.state("b") == DISENGAGED_DONE


def test_await_reply_of_the_last_dynamo_leaves_no_dynamo() -> None:
    """No engaged peer left: ``NoLongerDynamo Nothing`` (J:974)."""
    env = Env()
    env.register("a")
    assert env.run(on_await_reply, "a") == NoLongerDynamo(
        None, TraceCsjReason.BECAUSE_CSJ_DISENGAGE
    )
    assert env.state("a") == DISENGAGED_DONE


def test_await_reply_of_jumpers_and_disengaged_peers() -> None:
    """``Jumper{} -> disengage`` untraced; ``Disengaged{} -> Nothing`` (J:561-566)."""
    env = three_peers()
    env.set_jump_info("b", ji(chain(1)))
    assert env.run(on_await_reply, "b") is None
    assert env.state("b") == DISENGAGED_DONE
    assert env.jump_info("b") is None
    assert env.run(on_await_reply, "b") is None


# ---------------------------------------------------------------------------
# processJumpResult (J:574-735)
# ---------------------------------------------------------------------------


def test_dynamo_accepting_its_good_point_takes_it_as_candidate() -> None:
    """``updateChainSyncState``: candidate := ``jTheirFragment``, latest slot :=
    ``SJust (headSlot fragment)``, jump info := the jump (J:587-588, :665-670).
    """
    env = three_peers()
    j = ji(chain(1, 2, 3))
    assert env.run(process_jump_result, "a", AcceptedJump(JumpToGoodPoint(j))) is None
    assert env.candidate("a") == j.their_fragment
    assert env.peers["a"].handle.csch_state.value.cs_latest_slot == 3
    assert env.jump_info("a") is j


def test_dynamo_rejecting_its_good_point_restarts_and_is_replaced() -> None:
    """``RejectedJump JumpToGoodPoint{} -> startDisengaging; backfillDynamo`` (J:589-591)."""
    env = three_peers()
    ev = env.run(process_jump_result, "a", RejectedJump(JumpToGoodPoint(ji(chain(1)))))
    assert ev == NoLongerDynamo("b", TraceCsjReason.BECAUSE_CSJ_DISENGAGE)
    assert env.state("a") == Disengaged(DisengagedInitState.DISENGAGING)


def test_objector_rejecting_its_good_point_restarts_and_a_new_one_is_elected() -> None:
    """``Objector{}``, ``RejectedJump JumpToGoodPoint{} -> startDisengaging; electNewObjector`` (J:601-605)."""
    env = three_peers()
    good = ji(chain(1))
    env.set_state("b", Objector(ObjectorInitState.STARTING, good, block_point(hdr(3))))
    ev = env.run(process_jump_result, "b", RejectedJump(JumpToGoodPoint(good)))
    assert ev == NoLongerObjector(None, TraceCsjReason.BECAUSE_CSJ_DISENGAGE)
    assert env.state("b") == Disengaged(DisengagedInitState.DISENGAGING)


def test_jump_to_results_are_ignored_by_dynamo_objector_and_disengaged_peers() -> None:
    """``AcceptedJump JumpTo{}`` / ``RejectedJump JumpTo{}`` of a dynamo or objector, and any
    result of a disengaged peer: nothing (J:593-596, :607-609).
    """
    env = three_peers()
    j = ji(chain(1))
    for result in (AcceptedJump(JumpTo(j)), RejectedJump(JumpTo(j))):
        assert env.run(process_jump_result, "a", result) is None
    assert env.state("a") == Dynamo(DYNAMO_STARTED, ORIGIN)
    assert env.candidate("a") == AnchoredFragment.empty(ANCHOR_GENESIS)


def test_started_jumper_accepting_a_jump_records_it() -> None:
    """``AcceptedJump (JumpTo g)``, ``Happy StartedJumper _ -> Happy StartedJumper (Just g)``,
    after the candidate update (J:612-631).
    """
    env = three_peers()
    var = env.state("b").next_jump_var
    env.set_state("b", Jumper(var, Happy(JumperInitState.STARTED_JUMPER, None)))
    g = ji(chain(1, 2))
    assert env.run(process_jump_result, "b", AcceptedJump(JumpTo(g))) is None
    assert env.state("b") == Jumper(var, Happy(JumperInitState.STARTED_JUMPER, g))
    assert env.candidate("b") == g.their_fragment
    assert env.jump_info("b") is g


def test_fresh_jumper_ignores_the_result_state_but_takes_the_candidate() -> None:
    """``Happy FreshJumper _ -> pure Nothing``: the jumper was reset while the jump was in
    flight. The accepted jump's candidate update happens before the case (J:618-619, :632-633);
    a rejected one is ignored altogether (J:653-654).
    """
    env = three_peers()
    st = env.state("b")
    g = ji(chain(1, 2))
    assert env.run(process_jump_result, "b", AcceptedJump(JumpTo(g))) is None
    assert env.state("b") == st
    assert env.candidate("b") == g.their_fragment
    assert env.run(process_jump_result, "b", RejectedJump(JumpTo(ji(chain(5))))) is None
    assert env.state("b") == st
    assert env.state("b").next_jump_var.value is None


def test_found_intersection_jumpers_never_jump() -> None:
    """``FoundIntersection{} -> error`` for ``JumpTo`` results (J:634-638, :655-657)."""
    env = three_peers()
    g = ji(chain(1))
    env.set_state(
        "b",
        Jumper(TVar(None), FoundIntersection(ObjectorInitState.STARTING, g, block_point(hdr(2)))),
    )
    for result in (AcceptedJump(JumpTo(g)), RejectedJump(JumpTo(g))):
        with pytest.raises(CsjInvariantViolation, match="FoundIntersection"):
            env.run(process_jump_result, "b", result)


def test_bisection_from_a_first_rejection_to_an_objector() -> None:
    """A ``StartedJumper`` with no accepted jump rejects ``bad`` (8 headers): the good jump is
    ``bad`` truncated to its anchor (``AF.takeOldest 0``, J:672-678); the search fragment is
    all of ``bad`` (J:692-694), so the next jump drops ``8 div 2`` = 4 headers (J:704-709).
    Accepting it narrows the search to 4 headers, then 2; a rejection of a 1-header search
    settles the intersection: no objector exists, so the jumper becomes ``Objector Starting``
    traced ``BecomingObjector Nothing`` and its next jump is cleared (J:696-702, :719-722).
    """
    env = three_peers()
    var = env.state("b").next_jump_var
    env.set_state("b", Jumper(var, Happy(JumperInitState.STARTED_JUMPER, None)))
    bad = ji(chain(1, 2, 3, 4, 5, 6, 7, 8))

    assert env.run(process_jump_result, "b", RejectedJump(JumpTo(bad))) is None
    nxt = var.value
    assert [h.slot for h in nxt.their_fragment.to_oldest_first()] == [1, 2, 3, 4]
    st = env.state("b").jumper_state
    assert isinstance(st, LookingForIntersection)
    assert st.good.their_fragment == AnchoredFragment.empty(ANCHOR_GENESIS)
    assert st.bad is bad

    # Accepted at slot 4: search = bad after 4 = [5..8], length 4, next jump drops 2: [1..6].
    env.run(process_jump_result, "b", AcceptedJump(JumpTo(nxt)))
    assert env.candidate("b") == nxt.their_fragment
    nxt2 = var.value
    assert nxt2.their_fragment.head_slot() == 6
    # Accepted at 6: search = [7, 8], next jump drops 1: [1..7].
    env.run(process_jump_result, "b", AcceptedJump(JumpTo(nxt2)))
    nxt3 = var.value
    assert nxt3.their_fragment.head_slot() == 7
    # Rejected at 7: the good jump is the one at 6 and the bad fragment is now [1..7], so the
    # search fragment is [7] (length 1): the intersection is at 6. No objector exists.
    ev = env.run(process_jump_result, "b", RejectedJump(JumpTo(nxt3)))
    assert ev == BecomingObjector(None)
    assert env.state("b") == Objector(ObjectorInitState.STARTING, nxt2, block_point(hdr(7)))
    assert var.value is None


def _settle(env: Env, peer: str, good_slot: int, bad_slot: int) -> Any:
    """Make ``peer`` a ``LookingForIntersection`` jumper whose next rejection settles at
    ``good_slot``/``bad_slot`` and reject: returns the trace (J:688-702).
    """
    var = TVar(None)
    good = ji(chain(*range(1, good_slot + 1)))
    bad = ji(chain(*range(1, bad_slot + 1)))
    env.set_state(peer, Jumper(var, LookingForIntersection(good, bad)))
    return env.run(process_jump_result, peer, RejectedJump(JumpTo(bad)))


def test_an_older_objector_is_kept() -> None:
    """``pointSlot oBadPoint <= pointSlot badPoint`` keeps the objector; the jumper becomes
    ``FoundIntersection Starting`` (J:724-728). Ties keep it too.
    """
    env = Env()
    for p in ("a", "b", "c", "d"):
        env.register(p)
    assert _settle(env, "b", 3, 4) == BecomingObjector(None)
    assert _settle(env, "c", 5, 6) is None
    assert isinstance(env.state("c").jumper_state, FoundIntersection)
    assert _settle(env, "d", 3, 4) is None  # same slot: the existing objector stays
    assert isinstance(env.state("b"), Objector)


def test_a_younger_objector_is_replaced() -> None:
    """``otherwise``: the old objector becomes a fresh ``Jumper Nothing (FoundIntersection
    oInitState oGood oBad)``, this jumper ``Objector Starting``, traced ``BecomingObjector
    (Just old)`` (J:729-735).
    """
    env = three_peers()
    _settle(env, "b", 5, 6)
    st = env.state("b")
    env.set_state("b", Objector(ObjectorInitState.STARTED, st.good_jump, st.bad_point))
    ev = _settle(env, "c", 2, 3)
    assert ev == BecomingObjector("b")
    st_b = env.state("b")
    assert isinstance(st_b, Jumper)
    assert st_b.next_jump_var.value is None
    assert st_b.jumper_state.objector_init_state is ObjectorInitState.STARTED
    assert st_b.jumper_state.bad_point == block_point(hdr(6))
    assert env.state("c").bad_point == block_point(hdr(3))


# ---------------------------------------------------------------------------
# electNewObjector (J:1053-1075)
# ---------------------------------------------------------------------------


def test_elect_new_objector_takes_the_oldest_disagreement_first_in_sequence_on_ties() -> None:
    """``sortOn (pointSlot . badPoint)`` is stable (J:1061): among equal slots the first in the
    sequence wins; the objector keeps the jumper's init state (J:1064-1066).
    """
    env = Env()
    for p in ("a", "b", "c", "d"):
        env.register(p)
    g = ji(chain(1))
    env.set_state(
        "b",
        Jumper(TVar(None), FoundIntersection(ObjectorInitState.STARTED, g, block_point(hdr(5)))),
    )
    env.set_state(
        "c",
        Jumper(TVar(None), FoundIntersection(ObjectorInitState.STARTING, g, block_point(hdr(3)))),
    )
    env.set_state(
        "d",
        Jumper(TVar(None), FoundIntersection(ObjectorInitState.STARTED, g, block_point(hdr(3)))),
    )
    mk = atomically(lambda tx: elect_new_objector(tx, strip_context(env.peers["a"])))
    assert mk(TraceCsjReason.BECAUSE_CSJ_DISCONNECT) == NoLongerObjector(
        "c", TraceCsjReason.BECAUSE_CSJ_DISCONNECT
    )
    assert env.state("c") == Objector(ObjectorInitState.STARTING, g, block_point(hdr(3)))
    assert isinstance(env.state("d"), Jumper)


# ---------------------------------------------------------------------------
# unregisterClient (J:886-900) and updateJumpInfo (J:737-745)
# ---------------------------------------------------------------------------


def test_unregistering_the_dynamo_backfills_because_of_the_disconnect() -> None:
    """``cschcRemoveHandle``, then ``Dynamo{} -> backfillDynamo`` traced ``BecauseCsjDisconnect``."""
    env = three_peers()
    ev = env.run(lambda tx, c: unregister_client(tx, c), "a")
    assert ev == NoLongerDynamo("b", TraceCsjReason.BECAUSE_CSJ_DISCONNECT)
    assert env.seq() == ["b", "c"]
    assert isinstance(env.state("b"), Dynamo)


def test_unregistering_the_objector_elects_another_and_jumpers_leave_quietly() -> None:
    """``Objector{} -> electNewObjector``; ``Jumper{}``/``Disengaged{} -> Nothing`` (J:896-899)."""
    env = three_peers()
    g = ji(chain(1))
    env.set_state("b", Objector(ObjectorInitState.STARTED, g, block_point(hdr(2))))
    assert env.run(lambda tx, c: unregister_client(tx, c), "c") is None
    ev = env.run(lambda tx, c: unregister_client(tx, c), "b")
    assert ev == NoLongerObjector(None, TraceCsjReason.BECAUSE_CSJ_DISCONNECT)
    assert env.seq() == ["a"]


def test_update_jump_info_skips_disengaged_peers() -> None:
    """``Disengaged{} -> pure ()``; otherwise ``cschJumpInfo := Just jumpInfo`` (J:742-745)."""
    env = three_peers()
    j = ji(chain(1))
    env.run(update_jump_info, "a", j)
    assert env.jump_info("a") is j
    env.set_state("b", DISENGAGED_DONE)
    env.run(update_jump_info, "b", j)
    assert env.jump_info("b") is None


# ---------------------------------------------------------------------------
# rotateDynamo (J:908-947)
# ---------------------------------------------------------------------------


def test_rotate_dynamo_moves_it_to_the_end_and_promotes_the_next_engaged_peer() -> None:
    """``cschcRotateHandle``; the first non-disengaged peer of the rotated sequence is promoted;
    the old dynamo becomes a fresh jumper (then, being engaged, gets the new dynamo's jump info
    from ``promoteToDynamo``); traced ``RotatedDynamo old new`` (J:926-943).
    """
    env = three_peers()
    jb = ji(chain(1, 2))
    env.set_jump_info("b", jb)
    traces: list[RotatedDynamo] = []
    rotate_dynamo(traces.append, env.col, "a")
    assert traces == [RotatedDynamo("a", "b")]
    assert env.seq() == ["b", "c", "a"]
    assert env.state("b") == Dynamo(DynamoStarting(jb), ORIGIN)
    for p in ("a", "c"):
        assert env.state(p).jumper_state == FRESH
        assert env.state(p).next_jump_var.value is jb


def test_rotate_dynamo_no_ops() -> None:
    """Unknown peer, or not the dynamo: nothing, the sequence not rotated (J:920-923, :944-946).
    The only engaged peer: the sequence *is* rotated (the rotation precedes the check and
    commits), nothing else changes, nothing is traced (J:927-938).
    """
    env = three_peers()
    traces: list[RotatedDynamo] = []
    rotate_dynamo(traces.append, env.col, "zz")
    rotate_dynamo(traces.append, env.col, "b")
    assert env.seq() == ["a", "b", "c"]
    env.set_state("b", DISENGAGED_DONE)
    env.set_state("c", DISENGAGED_DONE)
    rotate_dynamo(traces.append, env.col, "a")
    assert traces == []
    assert env.seq() == ["b", "c", "a"]
    assert env.state("a") == Dynamo(DYNAMO_STARTED, ORIGIN)


# ---------------------------------------------------------------------------
# mkJumping and noJumping (J:274-312)
# ---------------------------------------------------------------------------


def test_no_jumping_hooks() -> None:
    """``noJumping``: run normally, every other hook ``pure ()`` (J:275-284)."""
    assert NO_JUMPING.jg_next_instruction() is RUN_NORMALLY
    assert NO_JUMPING.jg_on_await_reply() is None
    assert NO_JUMPING.jg_on_roll_forward(block_point(hdr(1))) is None


def test_mk_jumping_blocks_a_jumper_until_the_dynamo_triggers_a_jump() -> None:
    """``jgNextInstruction``: ``Left ()`` traces ``BlockedOnJump`` and re-runs with ``retry``
    (J:296-304); the dynamo's ``jgOnRollForward`` sets the jump in one transaction and traces
    ``SentJumpInstruction`` (J:305-312, :496-511).
    """
    env = three_peers()
    j = ji(chain(5, 10))
    env.set_jump_info("a", j)
    hooks_a = mk_jumping(env.peers["a"])
    hooks_b = mk_jumping(env.peers["b"])
    got: list[Any] = []
    t = threading.Thread(target=lambda: got.append(hooks_b.jg_next_instruction()), daemon=True)
    t.start()
    for _ in range(200):
        if BlockedOnJump() in env.events:
            break
        threading.Event().wait(0.01)
    assert BlockedOnJump() in env.events
    hooks_a.jg_on_roll_forward(block_point(hdr(11)))
    t.join(timeout=5)
    assert not t.is_alive()
    assert got == [JumpInstruction(JumpTo(j))]
    assert SentJumpInstruction(block_point(hdr(10))) in env.events


def test_mk_jumping_update_jump_info_runs_in_the_callers_transaction() -> None:
    """``jgUpdateJumpInfo = updateJumpInfo peerContext``: an ``STM m`` hook (J:309)."""
    env = three_peers()
    hooks = mk_jumping(env.peers["a"])
    j = ji(chain(1))
    atomically(lambda tx: hooks.jg_update_jump_info(tx, j))
    assert env.jump_info("a") is j
