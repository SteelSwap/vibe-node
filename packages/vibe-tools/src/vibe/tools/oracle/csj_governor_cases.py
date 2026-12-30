"""Scripts for the ``csj-governor`` genesis-traces family (M7.0.16c, T1(e)).

Each case is a script of ChainSync-client calls into Haskell's ChainSync
jumping governor, ouroboros-consensus 88ae3dbc
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client/Jumping.hs``
(J below). The exporter (``infra/ledger-oracle/genesis-traces/app/GenesisTraces/Csj.hs``)
runs every operation through the linked library under IOSim, the way the
ChainSync client calls it (``Client.hs``), and writes what each one returned,
traced and left in every peer's handle. The JSON form is in
``tests/conformance/vectors/genesis/README.md`` ("csj-governor").

The scripts are hand-written so that every branch of J runs at least once,
and none reaches J's three ``error`` calls:

* ``onRollForward`` on a dynamo with no jump info past the jump boundary
  (J:495): every dynamo is given a candidate (``set_candidate``) before it
  rolls forward past the boundary;
* a jump result to a ``FoundIntersection`` jumper (J:638, :656-657): no
  ``jump_result`` is sent to a peer while it is in that state;
* ``rotateDynamo`` with no engaged peer (J:934): unreachable, the dynamo
  itself is engaged.

Blocks are ``TestBlock``s (``Test/Util/TestBlock.hs``): a block's hash is
its path of fork numbers from genesis, its block number the path's length.
Here the hash is written as hex, each fork number as 8 big-endian bytes, so
that the hex decodes back to one path only. The tree (:data:`TREE`) is a
trunk ``t1``..``t12`` (block ``tN`` at slot ``2N``) and five forks:

=====  ==================  ====================  ===========================
fork   after               blocks (slot)         first block that disagrees
=====  ==================  ====================  ===========================
``e``  genesis (fork 1)    e1 (1) .. e3 (5)      t1 (slot 2)
``d``  t1 (fork 1)         d2 (3) .. d4 (7)      t2 (slot 4)
``a``  t3 (fork 1)         a4 (7) .. a8 (15)     t4 (slot 8)
``b``  t3 (fork 2)         b4 (7) .. b6 (11)     t4 (slot 8)
``c``  t5 (fork 1)         c6 (11) .. c8 (15)    t6 (slot 12)
=====  ==================  ====================  ===========================

J branch coverage (lines at the pin; the numbers are case ids, as a replay
through vibe-node's port classifies every step):

==============================================  ====================================
J branch                                        cases
==============================================  ====================================
registerClient: CaughtUp (856)                  1
registerClient: PreSyncing / Syncing (858-859)  0, 1 / every case but 1
engageClient: no dynamo (877-879)               every case; 1 and 2 beside
                                                disengaged peers
engageClient: a dynamo, its jump info none /
  some (880-882)                                every case but 1 and 13 / 0
nextInstruction (424-459):
  Disengaged DisengagedDone (431)               1, 2, 3, 4, 5
  Disengaged Disengaging (432-434)              4
  Dynamo DynamoStarting (435-438)               0, 4, 14
  Dynamo DynamoStarted (439-440)                0, 2, 3, 4, 8, 9
  Objector Starting (441-444)                   5, 7, 8, 9, 11
  Objector Started (445)                        5
  jumper with no jump: retry, BlockedOnJump,    0, 2, 10 (Happy FreshJumper),
    blocked (447-448, 296-304)                  0 (Happy StartedJumper), 5
                                                (LookingForIntersection), 7, 15
                                                (FoundIntersection)
  Happy FreshJumper with a jump (452-455)       every case but 1, 2 and 13
  other jumper with a jump (456-457)            0, 5, 6 (Happy StartedJumper);
                                                5-9, 11, 14, 15 (Looking...)
onRollForward (479-511):
  objector at its bad point (481-484)           5 (none elected), 7 (one elected)
  objector, another point (485)                 5
  Disengaged (486)                              1
  Jumper (487)                                  0 (Happy), 15 (Looking...),
                                                7, 15 (FoundIntersection)
  dynamo past the boundary (488-492, 496-511)   every case but 1, 2; from Origin
                                                in most; 12 with jump size 0; 3
                                                while DynamoStarting
  dynamo within the boundary (493)              0, 12 (at the last jump's slot),
                                                13 (from Origin)
onRollBackward (527-540):
  objector before its bad point (530-532)       7, 11 (to Origin)
  objector, not before (533)                    5 (to the bad point's slot)
  Disengaged / Jumper (534-535)                 1 / 0 (Happy), 15 (Looking...,
                                                FoundIntersection)
  dynamo before its last jump (537-539)         0
  dynamo, not before (540)                      5 (to the last jump), 12 (Origin)
onAwaitReply (553-566):
  Dynamo (555-557)                              2, 3, 4, 8, 10, 14
  Objector (558-560)                            8 (Starting), 11 (Started)
  Jumper (561-564)                              2 (Happy), 9 (Looking...), 15
                                                (FoundIntersection)
  Disengaged (565-566)                          1, 4 (Disengaging)
processJumpResult (583-660), Dynamo:
  accepted JumpToGoodPoint (587-588)            3
  rejected JumpToGoodPoint (589-591)            4
  accepted / rejected JumpTo (594-595)          3 / 3
processJumpResult, Disengaged (596)             1
processJumpResult, Objector:
  accepted JumpToGoodPoint (599-600)            5
  rejected JumpToGoodPoint (601-605)            11
  accepted / rejected JumpTo (608-609)          5 / 5
processJumpResult, jumper, accepted JumpTo:
  LookingForIntersection (621-625)              5, 6, 7, 8, 9, 11, 14, 15
  Happy StartedJumper (626-631)                 0, 3, 4, 5, 6
  Happy FreshJumper (632-633)                   10
processJumpResult, jumper, rejected JumpTo:
  LookingForIntersection (649-650)              5, 6, 7, 8, 9, 11, 14, 15
  Happy StartedJumper with a good jump (651)    5, 6
  Happy StartedJumper with none: the empty
    fragment (651-652, mkGoodJumpInfo 672-678)  6, 7, 8, 9, 11, 14, 15
  Happy FreshJumper (653-654)                   10
processJumpResult, jumper, JumpToGoodPoint
  accepted / rejected (659-660)                 3 / 3
lookForIntersection (688-710): the good point
  not in the bad fragment (splitAfterPoint
  gives Nothing, 692-694)                       6
  one block left / more (696-702 / 703-710)     5, 6, 7, 8, 9, 11, 14, 15 (both)
maybeElectNewObjector (717-735):
  no objector (719-722)                         5, 6, 7, 8, 9, 11, 14, 15
  objector kept (724-728)                       6, 9, 11, 14, 15; 7 (also a tie
                                                at the same slot)
  objector replaced (729-735)                   7 (it was Starting), 8 (Started)
updateJumpInfo: Disengaged / other (744-745)    1 / every case but 1
unregisterClient (893-900):
  Disengaged / Jumper (897-898)                 1 / 9
  Objector (899)                                6, 9 (one elected), 15 (none)
  Dynamo (900)                                  9 (a Started objector promoted)
rotateDynamo (917-947):
  unknown peer (921-923)                        1
  not the dynamo (944-946)                      1
  the only engaged peer, the sequence still
    rotated (927, 936-938)                      1
  a new dynamo (939-943)                        14 (an Objector Starting, then a
                                                jumper; a disengaged peer skipped)
backfillDynamo (964-977):
  an Objector Started (968-970)                 8, 9
  the first engaged peer (971-972, 975-977)     0, 2, 3, 4, 10, 14
  none left (974)                               2
promoteToDynamo (989-1020):
  Objector Started (998-1002)                   8, 9
  other, with / without jump info (1005-1011)   0, 3, 4, 14 / 2, 4, 10, 14
  Disengaged peers left alone (1018)            2, 8, 14
electNewObjector (1057-1075):
  none (1063)                                   5, 11, 15
  the oldest bad point (1061, 1064-1066)        6, 7, 8, 9, 11
  a tie: the earlier peer in the handle
    sequence (sortOn is stable)                 11 (p4 registered before p3)
==============================================  ====================================
"""

from __future__ import annotations

from typing import Any

__all__ = ["TREE", "block_hash", "csj_governor_cases"]


def block_hash(path: list[int]) -> str:
    """A TestHash path as hex: each fork number as 8 big-endian bytes."""
    return b"".join(x.to_bytes(8, "big") for x in path).hex()


def _tree() -> dict[str, tuple[list[int], int]]:
    tree: dict[str, tuple[list[int], int]] = {}
    for n in range(1, 13):
        tree[f"t{n}"] = ([0] * n, 2 * n)

    def fork(name: str, after: list[int], number: int, first: int, slots: list[int]) -> None:
        path = list(after)
        for i, slot in enumerate(slots):
            path = [*path, number if i == 0 else 0]
            tree[f"{name}{first + i}"] = (list(path), slot)

    fork("e", [], 1, 1, [1, 3, 5])
    fork("d", [0], 1, 2, [3, 5, 7])
    fork("a", [0, 0, 0], 1, 4, [7, 9, 11, 13, 15])
    fork("b", [0, 0, 0], 2, 4, [7, 9, 11])
    fork("c", [0] * 5, 1, 6, [11, 13, 15])
    return tree


#: Block name -> (TestHash path, slot).
TREE: dict[str, tuple[list[int], int]] = _tree()


def _blocks() -> list[list[Any]]:
    return [[block_hash(p), s, len(p)] for p, s in TREE.values()]


def _anchor(name: str | None) -> Any:
    if name is None:
        return None
    path, slot = TREE[name]
    return [slot, block_hash(path), len(path)]


def _frag(names: list[str], anchor: str | None = None) -> dict[str, Any]:
    return {"anchor": _anchor(anchor), "blocks": [block_hash(TREE[n][0]) for n in names]}


def _trunk(n: int, after: int = 0) -> dict[str, Any]:
    """Trunk blocks t(after+1)..tn, anchored at t(after) (genesis for 0)."""
    return _frag([f"t{i}" for i in range(after + 1, n + 1)], f"t{after}" if after else None)


def _point(name: str | None) -> Any:
    if name is None:
        return None
    path, slot = TREE[name]
    return [slot, block_hash(path)]


# --- operations (the client's calls) -----------------------------------------


def reg(peer: str, gsm: str = "Syncing") -> dict[str, Any]:
    return {"op": "register", "peer": peer, "gsm": gsm}


def unreg(peer: str) -> dict[str, Any]:
    return {"op": "unregister", "peer": peer}


def cand(peer: str, frag: dict[str, Any]) -> dict[str, Any]:
    return {"op": "set_candidate", "peer": peer, "fragment": frag}


def nxt(peer: str) -> dict[str, Any]:
    return {"op": "next_instruction", "peer": peer}


def fwd(peer: str, block: str) -> dict[str, Any]:
    return {"op": "roll_forward", "peer": peer, "point": _point(block)}


def back(peer: str, slot: int | None) -> dict[str, Any]:
    return {"op": "roll_backward", "peer": peer, "slot": slot}


def idle(peer: str) -> dict[str, Any]:
    return {"op": "await_reply", "peer": peer}


def jump(peer: str, accepted: bool, frag: dict[str, Any], kind: str = "JumpTo") -> dict[str, Any]:
    return {
        "op": "jump_result",
        "peer": peer,
        "accepted": accepted,
        "kind": kind,
        "fragment": frag,
    }


def rot(peer: str) -> dict[str, Any]:
    return {"op": "rotate_dynamo", "peer": peer}


def acc(peer: str, frag: dict[str, Any], kind: str = "JumpTo") -> dict[str, Any]:
    return jump(peer, True, frag, kind)


def rej(peer: str, frag: dict[str, Any], kind: str = "JumpTo") -> dict[str, Any]:
    return jump(peer, False, frag, kind)


# --- the scripts ---------------------------------------------------------------


def _scripts() -> list[tuple[int, list[dict[str, Any]]]]:
    T = _trunk
    return [
        # 0: the happy path. p1 is the dynamo (PreSyncing); p2 registers before
        # p1 has jump info, p3 after. Two jumps (Origin -> 8 -> 12), the
        # second boundary missed by one slot first; then p1 rolls back before
        # its last jump and p2 (Happy, with jump info) becomes DynamoStarting.
        (
            4,
            [
                reg("p1", "PreSyncing"),
                nxt("p1"),
                reg("p2"),
                nxt("p2"),
                cand("p1", T(4)),
                reg("p3"),
                fwd("p1", "t5"),
                nxt("p2"),
                acc("p2", T(4)),
                nxt("p3"),
                acc("p3", T(4)),
                cand("p1", T(5)),
                fwd("p1", "t6"),
                cand("p1", T(6)),
                fwd("p1", "t7"),
                nxt("p2"),
                acc("p2", T(6)),
                fwd("p2", "t7"),
                back("p2", None),
                nxt("p2"),
                nxt("p1"),
                back("p1", 10),
                nxt("p2"),
                nxt("p3"),
            ],
        ),
        # 1: CaughtUp peers are disengaged and stay out of every role; a
        # PreSyncing peer beside them is the dynamo. rotateDynamo: an unknown
        # peer, a disengaged one, the only engaged peer (the sequence still
        # rotates). Unregistering disengaged peers.
        (
            4,
            [
                reg("p1", "CaughtUp"),
                nxt("p1"),
                reg("p2", "PreSyncing"),
                reg("p3", "CaughtUp"),
                cand("p3", T(4)),
                fwd("p3", "t5"),
                back("p3", 2),
                idle("p3"),
                acc("p3", T(4)),
                rej("p3", T(4), "JumpToGoodPoint"),
                nxt("p3"),
                rot("p3"),
                rot("zz"),
                rot("p2"),
                unreg("p3"),
                unreg("p1"),
            ],
        ),
        # 2: the dynamo idles (MsgAwaitReply) three times; the new dynamos have
        # no jump info (DynamoStarted at their candidate's tip, Origin); the
        # last idle leaves no engaged peer. A Happy jumper idles too. Then a
        # new peer finds no dynamo and becomes one.
        (
            4,
            [
                reg("p1"),
                reg("p2"),
                reg("p3"),
                reg("p4"),
                nxt("p3"),
                cand("p1", T(4)),
                idle("p4"),
                idle("p1"),
                nxt("p1"),
                idle("p2"),
                idle("p3"),
                nxt("p3"),
                reg("p5"),
                nxt("p5"),
            ],
        ),
        # 3: a dynamo backfilled from a jumper with jump info starts at its
        # good point (DynamoStarting); a roll forward past the boundary while
        # still Starting sends jumps and marks it Started; JumpTo results to a
        # dynamo and JumpToGoodPoint results to a jumper change nothing.
        (
            4,
            [
                reg("p1"),
                reg("p2"),
                reg("p3"),
                cand("p1", T(4)),
                fwd("p1", "t5"),
                nxt("p2"),
                acc("p2", T(4)),
                idle("p1"),
                nxt("p1"),
                cand("p2", T(6)),
                fwd("p2", "t7"),
                nxt("p2"),
                nxt("p3"),
                acc("p3", T(6)),
                acc("p3", T(6), "JumpToGoodPoint"),
                rej("p3", T(6), "JumpToGoodPoint"),
                acc("p2", T(6), "JumpToGoodPoint"),
                acc("p2", T(6)),
                rej("p2", T(6)),
            ],
        ),
        # 4: a DynamoStarting rejects its good point: it is disengaging
        # (Restart, then RunNormally) and p3 (no jump info) is the dynamo.
        (
            4,
            [
                reg("p1"),
                reg("p2"),
                reg("p3"),
                cand("p1", T(4)),
                fwd("p1", "t5"),
                nxt("p2"),
                acc("p2", T(4)),
                idle("p1"),
                nxt("p2"),
                rej("p2", T(4), "JumpToGoodPoint"),
                idle("p2"),
                nxt("p2"),
                nxt("p2"),
                nxt("p3"),
            ],
        ),
        # 5: p2 follows fork c (disagrees from t6). A rejected jump from Happy
        # StartedJumper with a good jump bisects T4..T8 to the bad point t7
        # (both LookingForIntersection branches); p2 becomes the objector;
        # JumpTo results to an objector change nothing; the objector agreeing
        # with the dynamo at its bad point is disengaged and none is elected.
        (
            4,
            [
                reg("p1"),
                reg("p2"),
                cand("p1", T(4)),
                fwd("p1", "t5"),
                nxt("p2"),
                acc("p2", T(4)),
                cand("p1", T(8)),
                fwd("p1", "t9"),
                nxt("p2"),
                rej("p2", T(8)),
                nxt("p2"),
                acc("p2", T(6)),
                nxt("p2"),
                nxt("p2"),
                rej("p2", T(7)),
                nxt("p2"),
                nxt("p2"),
                acc("p2", T(6), "JumpToGoodPoint"),
                acc("p2", T(6)),
                rej("p2", T(6)),
                fwd("p2", "c6"),
                back("p2", 14),
                back("p1", 16),
                fwd("p2", "t7"),
                nxt("p2"),
            ],
        ),
        # 6: a jumper with no accepted jump (Happy StartedJumper Nothing)
        # rejects: its good jump is the bad fragment's anchor (genesis). Then
        # the dynamo's candidate is anchored at t3 while p3's good point is t2:
        # splitAfterPoint finds no t2 and the whole fragment is searched; p3
        # ends FoundIntersection behind the objector p2. p2 then unregisters
        # and p3 is elected (BecauseCsjDisconnect).
        (
            4,
            [
                reg("p1"),
                reg("p2"),
                reg("p3"),
                cand("p1", T(2)),
                fwd("p1", "t3"),
                nxt("p2"),
                rej("p2", T(2)),
                nxt("p2"),
                rej("p2", T(1)),
                nxt("p3"),
                acc("p3", T(2)),
                cand("p1", T(8, after=3)),
                fwd("p1", "t9"),
                nxt("p3"),
                rej("p3", T(8, after=3)),
                nxt("p3"),
                acc("p3", T(6, after=3)),
                nxt("p3"),
                rej("p3", T(7, after=3)),
                unreg("p2"),
            ],
        ),
        # 7: four jumpers bisect from one jump (T8). p2 (fork c, bad t6 at
        # slot 12) becomes the objector; p3 (fork a, bad t4 at slot 8) replaces
        # it (p2 FoundIntersection Starting); p4 (fork b, bad t4 at slot 8: a
        # tie) keeps p3. A later dynamo jump reaches only Happy jumpers. p3
        # agrees with the dynamo at its bad point: p4 (oldest bad slot) is
        # elected; p4 rolls back before its bad point: p2 is elected. An FI
        # jumper blocks and then idles (disengaged).
        (
            4,
            [
                reg("p1"),
                reg("p2"),
                reg("p3"),
                reg("p4"),
                reg("p5"),
                cand("p1", T(8)),
                fwd("p1", "t9"),
                # p2: genesis | T8 -> T4 accepted -> T6 rejected -> T5 accepted.
                nxt("p2"),
                rej("p2", T(8)),
                nxt("p2"),
                acc("p2", T(4)),
                nxt("p2"),
                rej("p2", T(6)),
                nxt("p2"),
                acc("p2", T(5)),
                # p3: T8 rejected -> T4 rejected -> T2 accepted -> T3 accepted.
                nxt("p3"),
                rej("p3", T(8)),
                nxt("p3"),
                rej("p3", T(4)),
                nxt("p3"),
                acc("p3", T(2)),
                nxt("p3"),
                acc("p3", T(3)),
                # p4: the same answers as p3.
                nxt("p4"),
                rej("p4", T(8)),
                nxt("p4"),
                rej("p4", T(4)),
                nxt("p4"),
                acc("p4", T(2)),
                nxt("p4"),
                acc("p4", T(3)),
                nxt("p4"),
                cand("p1", T(10)),
                fwd("p1", "t11"),
                fwd("p4", "t9"),
                nxt("p3"),
                fwd("p3", "t4"),
                back("p4", 6),
                nxt("p2"),
                nxt("p5"),
            ],
        ),
        # 8: the objector p2 has Started when p5 (fork d, bad t2) replaces it:
        # p2 is FoundIntersection Started. The objector p5 idles: p2 is elected
        # (Started); the dynamo idles: the Started objector p2 is the new
        # dynamo at its good point (DynamoStarted), disengaged peers untouched.
        (
            4,
            [
                reg("p1"),
                reg("p2"),
                reg("p5"),
                cand("p1", T(8)),
                fwd("p1", "t9"),
                nxt("p2"),
                rej("p2", T(8)),
                nxt("p2"),
                acc("p2", T(4)),
                nxt("p2"),
                rej("p2", T(6)),
                nxt("p2"),
                acc("p2", T(5)),
                nxt("p2"),
                # p5: T8 rejected -> T4 rejected -> T2 rejected -> T1 accepted.
                nxt("p5"),
                rej("p5", T(8)),
                nxt("p5"),
                rej("p5", T(4)),
                nxt("p5"),
                rej("p5", T(2)),
                nxt("p5"),
                acc("p5", T(1)),
                idle("p5"),
                idle("p1"),
                nxt("p2"),
            ],
        ),
        # 9: unregistering each role. p2 objector (fork d), p3
        # FoundIntersection (fork a), p4 LookingForIntersection, p5 Happy.
        # The objector leaves: p3 is elected; a jumper leaves; an LFI jumper
        # idles; p3 starts; the dynamo leaves: p3 (Started) is promoted.
        (
            4,
            [
                reg("p1"),
                reg("p2"),
                reg("p3"),
                reg("p4"),
                reg("p5"),
                cand("p1", T(8)),
                fwd("p1", "t9"),
                nxt("p2"),
                rej("p2", T(8)),
                nxt("p2"),
                rej("p2", T(4)),
                nxt("p2"),
                rej("p2", T(2)),
                nxt("p2"),
                acc("p2", T(1)),
                nxt("p3"),
                rej("p3", T(8)),
                nxt("p3"),
                rej("p3", T(4)),
                nxt("p3"),
                acc("p3", T(2)),
                nxt("p3"),
                acc("p3", T(3)),
                nxt("p4"),
                rej("p4", T(8)),
                unreg("p2"),
                unreg("p5"),
                idle("p4"),
                nxt("p3"),
                unreg("p1"),
                nxt("p3"),
            ],
        ),
        # 10: a jumper hands out its jump (StartedJumper), then the dynamo
        # idles and the promotion makes it a FreshJumper again: its accepted
        # JumpTo then updates its candidate and jump info only, and a
        # rejected one does nothing.
        (
            4,
            [
                reg("p1"),
                reg("p2"),
                reg("p3"),
                cand("p1", T(4)),
                fwd("p1", "t5"),
                nxt("p3"),
                idle("p1"),
                acc("p3", T(4)),
                rej("p3", T(4)),
                nxt("p3"),
            ],
        ),
        # 11: electNewObjector's tie order. Registered p1, p5, p4, p3: the
        # objector p5 (fork e, bad t1 at slot 2) keeps it against p4 (fork b)
        # and p3 (fork a), both FoundIntersection at t4 (slot 8). p5 rolls
        # back to Origin (before its bad point): p4, the earlier of the two in
        # the handle sequence, is elected. p4 rejects its good point
        # (disengaging): p3 is elected. p3 idles.
        (
            4,
            [
                reg("p1"),
                reg("p5"),
                reg("p4"),
                reg("p3"),
                cand("p1", T(8)),
                fwd("p1", "t9"),
                nxt("p5"),
                rej("p5", T(8)),
                nxt("p5"),
                rej("p5", T(4)),
                nxt("p5"),
                rej("p5", T(2)),
                nxt("p5"),
                rej("p5", T(1)),
                nxt("p3"),
                rej("p3", T(8)),
                nxt("p3"),
                rej("p3", T(4)),
                nxt("p3"),
                acc("p3", T(2)),
                nxt("p3"),
                acc("p3", T(3)),
                nxt("p4"),
                rej("p4", T(8)),
                nxt("p4"),
                rej("p4", T(4)),
                nxt("p4"),
                acc("p4", T(2)),
                nxt("p4"),
                acc("p4", T(3)),
                back("p5", None),
                nxt("p4"),
                rej("p4", T(3), "JumpToGoodPoint"),
                nxt("p3"),
                idle("p3"),
            ],
        ),
        # 12: jump size 0: a dynamo jumps on any header after its last jump's
        # slot (not on one at that slot). A rollback to Origin is not before
        # Origin.
        (
            0,
            [
                reg("p1"),
                reg("p2"),
                back("p1", None),
                cand("p1", T(1)),
                fwd("p1", "t2"),
                cand("p1", T(2)),
                fwd("p1", "t2"),
                fwd("p1", "t2"),
                fwd("p1", "t3"),
                nxt("p2"),
            ],
        ),
        # 13: the Origin boundary with jump size 3: a dynamo with no jump yet
        # jumps once a header's slot is at least the jump size (t1 at slot 2
        # does not, d2 at slot 3 does); then t2 (slot 4) is within 3 slots of
        # the jump at slot 2.
        (
            3,
            [
                reg("p1"),
                cand("p1", T(1)),
                fwd("p1", "t1"),
                fwd("p1", "d2"),
                fwd("p1", "t2"),
            ],
        ),
        # 14: rotateDynamo with a Starting objector, a FoundIntersection
        # jumper and a disengaged peer: the dynamo goes to the end of the
        # sequence, the first engaged peer is promoted and every other engaged
        # peer is a fresh Happy jumper. Rotating again promotes the next one.
        (
            4,
            [
                reg("p0"),
                reg("p1"),
                reg("p2"),
                reg("p3"),
                reg("p4"),
                idle("p0"),
                cand("p1", T(8)),
                fwd("p1", "t9"),
                nxt("p2"),
                rej("p2", T(8)),
                nxt("p2"),
                acc("p2", T(4)),
                nxt("p2"),
                rej("p2", T(6)),
                nxt("p2"),
                acc("p2", T(5)),
                nxt("p3"),
                rej("p3", T(8)),
                nxt("p3"),
                acc("p3", T(4)),
                nxt("p3"),
                rej("p3", T(6)),
                nxt("p3"),
                acc("p3", T(5)),
                rot("p1"),
                nxt("p2"),
                cand("p2", T(6)),
                rot("p2"),
                nxt("p3"),
                nxt("p4"),
            ],
        ),
        # 15: LookingForIntersection and FoundIntersection jumpers ignore roll
        # forwards and backwards; an FI jumper blocks, then idles (disengaged).
        # The objector p2 (fork e, bad t1) then unregisters with no FI jumper
        # left: no objector is elected.
        (
            4,
            [
                reg("p1"),
                reg("p2"),
                reg("p3"),
                cand("p1", T(8)),
                fwd("p1", "t9"),
                nxt("p2"),
                rej("p2", T(8)),
                nxt("p2"),
                rej("p2", T(4)),
                nxt("p2"),
                rej("p2", T(2)),
                nxt("p2"),
                rej("p2", T(1)),
                nxt("p3"),
                rej("p3", T(8)),
                fwd("p3", "a4"),
                back("p3", None),
                nxt("p3"),
                rej("p3", T(4)),
                nxt("p3"),
                acc("p3", T(2)),
                nxt("p3"),
                acc("p3", T(3)),
                fwd("p3", "a4"),
                back("p3", 2),
                nxt("p3"),
                idle("p3"),
                unreg("p2"),
            ],
        ),
    ]


def csj_governor_cases() -> list[dict[str, Any]]:
    """The scripts as stdin cases: ``{"id", "jump_size", "blocks", "ops"}``."""
    blocks = _blocks()
    return [
        {"id": i, "jump_size": js, "blocks": blocks, "ops": ops}
        for i, (js, ops) in enumerate(_scripts())
    ]
