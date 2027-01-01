"""Scripts for the ``csj-governor`` genesis-traces family (M7.0.16c, T1(e)).

Each case is a script of calls into Haskell's ChainSync jumping governor,
ouroboros-consensus 88ae3dbc
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client/Jumping.hs``
(J below), at its hook level. The exporter (``infra/ledger-oracle/genesis-traces/app/GenesisTraces/Csj.hs``)
runs each operation as one invocation of one J entry point or hook in the
linked library under IOSim, in the transaction shape the ChainSync client
(``Client.hs``) gives it, and writes what each one returned, traced and left
in every peer's handle. The JSON form is in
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

Which script reaches which branch of J is :data:`COVERAGE` (J's lines at
the pin, then the branch; J's ``error`` calls are not branches the scripts
take). It is measured, not claimed:
``tests/conformance/network/test_csj_governor_vectors.py``
(``test_the_scripts_reach_every_listed_j_branch``) replays every script
through vibe-node's port, classifies each op by the peer's state before it
and the events it traced, and requires every branch to be reached by exactly
the cases listed here.

The scripts drive J at its hook level. Some sequences are not ones the
ChainSync client makes (hooks on a peer whose ``jgNextInstruction`` is still
blocked, as in cases 7 and 15; ``JumpTo`` and ``JumpToGoodPoint`` results
sent to a dynamo or a disengaged peer, as in cases 1 and 3). Every answer is
still J's own: a blocked call commits nothing (J:446-448 is a read-only
``Left`` path, and the exporter's timeout aborts the retrying transaction).
"""

from __future__ import annotations

from typing import Any

__all__ = ["COVERAGE", "TREE", "block_hash", "csj_governor_cases"]

#: For every branch of J (lines at the pin), the cases that reach it; checked
#: against a replay by test_the_scripts_reach_every_listed_j_branch.
COVERAGE: dict[str, tuple[int, ...]] = {
    "856 registerClient: CaughtUp": (1,),
    "858-859 registerClient: PreSyncing": (0, 1),
    "858-859 registerClient: Syncing": (0, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16),
    "877-879 engageClient: no dynamo": (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16),
    "877-879 engageClient: no dynamo, beside disengaged peers": (1, 2),
    "880-882 engageClient: a dynamo without jump info": (
        0,
        2,
        3,
        4,
        5,
        6,
        7,
        8,
        9,
        10,
        11,
        12,
        14,
        15,
        16,
    ),
    "880-882 engageClient: a dynamo with jump info": (0, 16),
    "431 nextInstruction: Disengaged DisengagedDone": (1, 2, 3, 4, 5),
    "432-434 nextInstruction: Disengaged Disengaging": (4,),
    "435-438 nextInstruction: Dynamo DynamoStarting": (0, 4, 14),
    "439-440 nextInstruction: Dynamo DynamoStarted": (0, 2, 3, 4, 8, 9),
    "441-444 nextInstruction: Objector Starting": (5, 7, 8, 9, 11),
    "445 nextInstruction: Objector Started": (5,),
    "447-448 nextInstruction: no jump, blocks: Happy FreshJumper": (0, 2, 10),
    "447-448 nextInstruction: no jump, blocks: Happy StartedJumper": (0,),
    "447-448 nextInstruction: no jump, blocks: LookingForIntersection": (5,),
    "447-448 nextInstruction: no jump, blocks: FoundIntersection": (7, 15),
    "452-455 nextInstruction: a jump: Happy FreshJumper": (
        0,
        3,
        4,
        5,
        6,
        7,
        8,
        9,
        10,
        11,
        12,
        14,
        15,
        16,
    ),
    "456-457 nextInstruction: a jump: Happy StartedJumper": (0, 5, 6, 16),
    "456-457 nextInstruction: a jump: LookingForIntersection": (5, 6, 7, 8, 9, 11, 14, 15, 16),
    "481-484 onRollForward: an objector at its bad point": (5, 7),
    "485 onRollForward: an objector, another point": (5,),
    "486 onRollForward: Disengaged": (1,),
    "487 onRollForward: a jumper: Happy StartedJumper": (0,),
    "487 onRollForward: a jumper: LookingForIntersection": (15,),
    "487 onRollForward: a jumper: FoundIntersection": (7, 15),
    "488-492, 496-511 onRollForward: a dynamo past the jump boundary": (
        0,
        3,
        4,
        5,
        6,
        7,
        8,
        9,
        10,
        11,
        12,
        13,
        14,
        15,
        16,
    ),
    "488-492, 496-511 onRollForward: a dynamo past the jump boundary, from Origin": (
        0,
        3,
        4,
        5,
        6,
        7,
        8,
        9,
        10,
        11,
        12,
        13,
        14,
        15,
        16,
    ),
    "488-492, 496-511 onRollForward: a dynamo past the jump boundary, jump size 0": (12,),
    "488-492, 496-511 onRollForward: a dynamo past the jump boundary, DynamoStarting": (3,),
    "493 onRollForward: a dynamo within the jump boundary": (0, 12, 13),
    "493 onRollForward: a dynamo within the jump boundary, from Origin": (13,),
    "530-532 onRollBackward: an objector, before its bad point": (7, 11),
    "533 onRollBackward: an objector, not before its bad point": (5,),
    "534 onRollBackward: Disengaged": (1,),
    "535 onRollBackward: a jumper: Happy StartedJumper": (0,),
    "535 onRollBackward: a jumper: LookingForIntersection": (15,),
    "535 onRollBackward: a jumper: FoundIntersection": (15,),
    "537-539 onRollBackward: a dynamo, before its last jump": (0,),
    "540 onRollBackward: a dynamo, not before its last jump": (5, 12),
    "555-557 onAwaitReply: a dynamo": (2, 3, 4, 8, 10, 14),
    "558-560 onAwaitReply: an objector": (8, 11),
    "561-564 onAwaitReply: a jumper: Happy FreshJumper": (2,),
    "561-564 onAwaitReply: a jumper: LookingForIntersection": (9,),
    "561-564 onAwaitReply: a jumper: FoundIntersection": (15,),
    "565-566 onAwaitReply: Disengaged DisengagedDone": (1,),
    "565-566 onAwaitReply: Disengaged Disengaging": (4,),
    "587-588 processJumpResult: a dynamo, accepted JumpToGoodPoint": (3,),
    "589-591 processJumpResult: a dynamo, rejected JumpToGoodPoint": (4,),
    "594 processJumpResult: a dynamo, accepted JumpTo": (3,),
    "595 processJumpResult: a dynamo, rejected JumpTo": (3,),
    "596 processJumpResult: Disengaged": (1,),
    "599-600 processJumpResult: an objector, accepted JumpToGoodPoint": (5,),
    "601-605 processJumpResult: an objector, rejected JumpToGoodPoint": (11,),
    "608 processJumpResult: an objector, accepted JumpTo": (5,),
    "609 processJumpResult: an objector, rejected JumpTo": (5,),
    "621-625 processJumpResult: accepted JumpTo: LookingForIntersection": (
        5,
        6,
        7,
        8,
        9,
        11,
        14,
        15,
        16,
    ),
    "626-631 processJumpResult: accepted JumpTo: Happy StartedJumper": (0, 3, 4, 5, 6, 16),
    "632-633 processJumpResult: accepted JumpTo: Happy FreshJumper": (10,),
    "649-650 processJumpResult: rejected JumpTo: LookingForIntersection": (
        5,
        6,
        7,
        8,
        9,
        11,
        14,
        15,
        16,
    ),
    "651-652 processJumpResult: rejected JumpTo: Happy StartedJumper with a good jump": (5, 6, 16),
    "651-652, 672-678 processJumpResult: rejected JumpTo: Happy StartedJumper with none": (
        6,
        7,
        8,
        9,
        11,
        14,
        15,
        16,
    ),
    "653-654 processJumpResult: rejected JumpTo: Happy FreshJumper": (10,),
    "659 processJumpResult: a jumper, accepted JumpToGoodPoint": (3,),
    "660 processJumpResult: a jumper, rejected JumpToGoodPoint": (3,),
    "692-694 lookForIntersection: the good point not in the bad fragment": (6,),
    "696-702 lookForIntersection: one block left": (5, 6, 7, 8, 9, 11, 14, 15, 16),
    "703-710 lookForIntersection: more than one block left": (5, 6, 7, 8, 9, 11, 14, 15, 16),
    "719-722 maybeElectNewObjector: no objector": (5, 6, 7, 8, 9, 11, 14, 15, 16),
    "724-728 maybeElectNewObjector: the objector kept": (6, 7, 9, 11, 14, 15),
    "724-728 maybeElectNewObjector: the objector kept, a tie at the same slot": (7, 14),
    "729-735 maybeElectNewObjector: the objector replaced": (7, 8),
    "744 updateJumpInfo: Disengaged": (1,),
    "745 updateJumpInfo: engaged": (0, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16),
    "897 unregisterClient: Disengaged": (1,),
    "898 unregisterClient: a jumper": (9,),
    "899 unregisterClient: an objector": (6, 9, 15),
    "900 unregisterClient: a dynamo": (9,),
    "921-923 rotateDynamo: an unknown peer": (1,),
    "936-938 rotateDynamo: the only engaged peer": (1,),
    "939-943 rotateDynamo: a new dynamo": (14,),
    "944-946 rotateDynamo: not the dynamo": (1,),
    "968-970 backfillDynamo: a Started objector": (8, 9),
    "971-972 backfillDynamo: the first engaged peer": (0, 2, 3, 4, 10, 14),
    "974 backfillDynamo: no engaged peer left": (2,),
    "998-1002 promoteToDynamo: an Objector Started": (8, 9),
    "1005-1011 promoteToDynamo: with jump info (DynamoStarting)": (0, 3, 4, 14),
    "1005-1011 promoteToDynamo: without jump info (DynamoStarted)": (2, 4, 10, 14),
    "1018 promoteToDynamo: disengaged peers left alone": (2, 4, 8, 9, 14),
    "1061 electNewObjector: a tie, the earlier peer in the handle sequence": (11,),
    "1063 electNewObjector: no FoundIntersection jumper": (5, 11, 15),
    "1064-1066 electNewObjector: the oldest bad point": (6, 7, 8, 9, 11),
}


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


# --- operations (one J call each) --------------------------------------------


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
        # 4: p2, promoted to DynamoStarting when p1 idles, takes its good point
        # (nxt: JumpToGoodPoint, now DynamoStarted) and rejects it (J:589-591):
        # it is disengaging (Restart, then RunNormally) and p3 (no jump info)
        # is the dynamo.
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
        # 16: jump infos headed at genesis in the Maybe slots. The dynamo's
        # candidate is empty and anchored at genesis: p3 registers with that
        # as its next jump (beside p2 with none), the dynamo's jump sends it
        # to both (SentJumpInstruction to genesis), and p2 accepts it (Happy
        # StartedJumper (Just it); its jump info is it too). p2 then rejects
        # the next jump with that genesis-headed good jump and bisects; p3,
        # with no accepted jump, rejects and gets mkGoodJumpInfo's empty
        # genesis-anchored fragment as its good jump (J:672-678; that value
        # only ever lands in non-Maybe slots).
        (
            4,
            [
                reg("p1"),
                reg("p2"),
                cand("p1", _frag([])),
                reg("p3"),
                fwd("p1", "t3"),
                nxt("p2"),
                acc("p2", _frag([])),
                cand("p1", T(4)),
                fwd("p1", "t5"),
                nxt("p2"),
                rej("p2", T(4)),
                nxt("p2"),
                acc("p2", T(2)),
                nxt("p2"),
                rej("p2", T(3)),
                nxt("p3"),
                rej("p3", T(4)),
                nxt("p3"),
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
