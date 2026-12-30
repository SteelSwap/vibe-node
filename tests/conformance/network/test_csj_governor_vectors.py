"""Replay Haskell's own ChainSync-jumping governor runs (M7.7.15a; vectors from M7.0.16c).

The ``csj-governor`` family (``tests/conformance/vectors/genesis/csj-governor.jsonl``,
its meta beside it; README.md there, "csj-governor") holds scripted runs of
ouroboros-consensus 88ae3dbc's ``Jumping`` hooks
(``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client/Jumping.hs``,
J below) over a ``ChainSyncClientHandleCollection`` under IOSim (T1(e) on the
Genesis mode page): the ``genesis-traces csj-governor`` subcommand
(``infra/ledger-oracle/genesis-traces/app/GenesisTraces/Csj.hs``) runs every
operation of a script the way the ChainSync client calls it and writes, after
each one, the instruction or trace it gave and every peer's jumping state, next
jump, jump info, candidate and latest slot. The scripts are
:func:`vibe.tools.oracle.csj_governor_cases.csj_governor_cases` (the J branch
each one covers is listed there). This test runs
:mod:`vibe.cardano.network.chainsync_jumping` on the same scripts, through the
same hooks (:func:`~vibe.cardano.network.chainsync_jumping.mk_jumping`), and
compares every step. Until the rebuilt image's family is frozen the replay is
pending (``pending_evidence``); :func:`test_scripts_never_reach_j_error_paths`
runs now. The hand-traced unit tests are
``packages/vibe-cardano/tests/network/test_chainsync_jumping.py``. What the
frozen ``peer-sim`` family gives this library is checked at the end of this
module: every CSJ event the upstream peer simulator traced is one of this
library's events.

A row is ``{"case": case, "haskell": {"id", "steps"}}``, one step per op::

    case = {"id": int, "jump_size": int,
            "blocks": [[hash, slot, block_no], ...],
            "ops": [op, ...]}

* a hash is hex, the TestHash path's fork numbers as 8 big-endian bytes each
  (``block_no`` is the path's length); a fragment is ``{"anchor": null |
  [slot, hash, block_no], "blocks": [hash, ...]}``, a point ``null``
  (``GenesisPoint``) or ``[slot, hash]``, a slot ``null`` (``Origin``) or an
  int;
* ops (the client's calls, Client.hs:441-461, :1153-1156, :1270): ``{"op":
  "register", "peer", "gsm": "PreSyncing"|"Syncing"|"CaughtUp"}`` and
  ``{"op": "unregister", "peer"}`` (``registerClient``/``unregisterClient``,
  their events traced as ``acquireContext``/``releaseContext`` do),
  ``{"op": "set_candidate", "peer", "fragment"}`` (``jgUpdateJumpInfo``,
  ``setCandidate`` and ``setLatestSlot`` of the fragment's head in one
  transaction, Client.hs:1153-1156), ``{"op": "next_instruction", "peer"}``
  (``jgNextInstruction``, cut off by a ``timeout`` when it blocks: a
  ``null`` result after ``BlockedOnJump``), ``{"op": "roll_forward", "peer",
  "point"}``, ``{"op": "roll_backward", "peer", "slot"}``, ``{"op":
  "await_reply", "peer"}``, ``{"op": "jump_result", "peer", "accepted":
  bool, "kind": "JumpTo" | "JumpToGoodPoint", "fragment"}`` (the
  ``jgOnRollForward``, ``jgOnRollBackward``, ``jgOnAwaitReply`` and
  ``jgProcessJumpResult`` hooks), ``{"op": "rotate_dynamo", "peer"}``;
* a step is ``{"result": instruction | null, "trace": [event, ...], "seq":
  [peer, ...], "states": {peer: state}, "next_jumps": {peer: head | null},
  "jump_infos": {peer: head | null}, "candidates": {peer: head},
  "latest_slots": {peer: null | "origin" | slot}}`` where ``head`` is a jump
  info's or fragment's head point (``JumpInfo``'s ``Eq``, State.hs:276-277),
  ``next_jumps`` has the jumpers only and ``latest_slots`` is ``csLatestSlot``
  (``null`` is ``SNothing``), as :func:`state_j`, :func:`instruction_j` and
  :func:`event_j` below write them.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.network.anchored_fragment import Anchor, AnchoredFragment, AnchorGenesis
from vibe.cardano.network.block import ORIGIN, HeaderFields, Origin, Point, PointOrOrigin
from vibe.cardano.network.chainsync_client_state import (
    ChainSyncClientHandle,
    Disengaged,
    Dynamo,
    DynamoStarting,
    FoundIntersection,
    Happy,
    Jumper,
    JumpInfo,
    LookingForIntersection,
    Objector,
    initial_chain_sync_state,
    new_chain_sync_client_handle_collection,
)
from vibe.cardano.network.chainsync_jumping import (
    AcceptedJump,
    BecomingObjector,
    BlockedOnJump,
    InitializedAsDynamo,
    Jumping,
    JumpInstruction,
    JumpTo,
    JumpToGoodPoint,
    NoLongerDynamo,
    NoLongerObjector,
    PeerContext,
    RejectedJump,
    Restart,
    RotatedDynamo,
    RunNormally,
    SentJumpInstruction,
    TraceCsjReason,
    make_context,
    mk_jumping,
    register_client,
    rotate_dynamo,
    unregister_client,
)
from vibe.cardano.node.gsm import GsmState
from vibe.core.stm import TVar, atomically, set_retry_observer
from vibe.tools.oracle import genesis_traces as G
from vibe.tools.oracle.csj_governor_cases import csj_governor_cases

REPO = Path(__file__).resolve().parents[3]
DATA = G.CSJ_GOVERNOR.path
META = G.CSJ_GOVERNOR.meta_path

pytestmark = pytest.mark.conformance

PENDING = (
    "M7.0.16c (VNODE-807): the csj-governor family (T1(e): the Jumping hooks over a "
    "handle collection under IOSim) comes with the genesis-traces image rebuild; "
    "the frozen file is not committed yet"
)


# ---------------------------------------------------------------------------
# JSON in and out
# ---------------------------------------------------------------------------


def point_j(p: PointOrOrigin) -> Any:
    return None if isinstance(p, Origin) else [p.slot, p.hash.hex()]


def slot_j(s: Any) -> Any:
    return None if isinstance(s, Origin) else s


def latest_slot_j(s: Any) -> Any:
    """``csLatestSlot``: ``SNothing`` is ``null``, ``SJust Origin`` ``"origin"``."""
    if s is None:
        return None
    return "origin" if isinstance(s, Origin) else s


def head_j(j: JumpInfo | None) -> Any:
    return None if j is None else point_j(j.their_fragment.head_point())


def state_j(st: Any) -> dict[str, Any]:
    """A ``ChainSyncJumpingState`` as the exporter writes it (State.hs:216-306)."""
    match st:
        case Dynamo(init_state=init, last_jump_slot=last):
            init_j = (
                {"Starting": head_j(init.jump_info)}
                if isinstance(init, DynamoStarting)
                else "Started"
            )
            return {"tag": "Dynamo", "init": init_j, "last_jump_slot": slot_j(last)}
        case Objector(init_state=init, good_jump=good, bad_point=bad):
            return {
                "tag": "Objector",
                "init": init.value,
                "good": head_j(good),
                "bad": point_j(bad),
            }
        case Disengaged(init_state=init):
            return {"tag": "Disengaged", "init": init.value}
        case Jumper(next_jump_var=var, jumper_state=js):
            match js:
                case Happy(init_state=init, last_accepted=last):
                    inner = {"tag": "Happy", "init": init.value, "last": head_j(last)}
                case LookingForIntersection(good=good, bad=bad):
                    inner = {
                        "tag": "LookingForIntersection",
                        "good": head_j(good),
                        "bad": head_j(bad),
                    }
                case FoundIntersection(objector_init_state=init, good=good, bad_point=bad):
                    inner = {
                        "tag": "FoundIntersection",
                        "init": init.value,
                        "good": head_j(good),
                        "bad": point_j(bad),
                    }
            return {"tag": "Jumper", "state": inner}
    raise AssertionError(f"not a jumping state: {st!r}")


def instruction_j(instr: Any) -> Any:
    """``Instruction`` (Jumping.hs:358-366); ``null`` when the call blocked."""
    match instr:
        case None:
            return None
        case RunNormally():
            return "RunNormally"
        case Restart():
            return "Restart"
        case JumpInstruction(jump=JumpTo(jump_info=j)):
            return {"JumpTo": head_j(j)}
        case JumpInstruction(jump=JumpToGoodPoint(jump_info=j)):
            return {"JumpToGoodPoint": head_j(j)}
    raise AssertionError(f"not an instruction: {instr!r}")


def event_j(ev: Any) -> Any:
    """``TraceEventCsj`` and ``TraceEventDbf`` (Jumping.hs:1077-1099)."""
    match ev:
        case BecomingObjector(previous=p):
            return {"BecomingObjector": p}
        case BlockedOnJump():
            return "BlockedOnJump"
        case InitializedAsDynamo():
            return "InitializedAsDynamo"
        case NoLongerDynamo(new_dynamo=p, reason=r):
            return {"NoLongerDynamo": [p, r.value]}
        case NoLongerObjector(new_objector=p, reason=r):
            return {"NoLongerObjector": [p, r.value]}
        case SentJumpInstruction(point=p):
            return {"SentJumpInstruction": point_j(p)}
        case RotatedDynamo(old=o, new=n):
            return {"RotatedDynamo": [o, n]}
    raise AssertionError(f"not a CSJ event: {ev!r}")


# ---------------------------------------------------------------------------
# The replay
# ---------------------------------------------------------------------------


class _Blocked(Exception):
    """The replay thread's transaction would block in ``retry``."""


class _CutOffWhenBlocked:
    """Ends the replay thread's transaction at the moment it would block.

    Haskell's exporter runs ``timeout 1 (jgNextInstruction hooks)`` under
    IOSim: with no other thread to wake it, the blocked transaction is
    aborted by the timeout and nothing it read or wrote commits. A
    :class:`vibe.core.stm.RetryObserver` raising from ``retry_blocked``
    aborts this side's transaction at the same point (the commit lock is
    released on the way out), with no wall-clock wait. Other threads' waits
    are not touched.
    """

    def __init__(self) -> None:
        self.thread = threading.get_ident()

    def retry_blocked(self) -> None:
        if threading.get_ident() == self.thread:
            raise _Blocked

    def retry_woken(self) -> None:
        pass

    def waking_all(self) -> None:
        pass


@contextmanager
def _cut_off_when_blocked() -> Iterator[None]:
    previous = set_retry_observer(_CutOffWhenBlocked())
    try:
        yield
    finally:
        set_retry_observer(previous)


class Replay:
    """One case: the handle collection, the peers' contexts and hooks, the steps."""

    def __init__(self, case: dict[str, Any]) -> None:
        self.blocks = {
            h: HeaderFields(slot=s, block_no=b, hash=bytes.fromhex(h))
            for h, s, b in case["blocks"]
        }
        self.jump_size = case["jump_size"]
        self.col = new_chain_sync_client_handle_collection()
        self.events: list[Any] = []
        self.peers: dict[Any, PeerContext[Any]] = {}
        self.hooks: dict[Any, Jumping] = {}

    def frag(self, f: dict[str, Any]) -> AnchoredFragment[HeaderFields]:
        a = f["anchor"]
        anchor = AnchorGenesis() if a is None else Anchor(a[0], bytes.fromhex(a[1]), a[2])
        return AnchoredFragment(anchor, [self.blocks[h] for h in f["blocks"]])

    @staticmethod
    def point(p: Any) -> PointOrOrigin:
        return ORIGIN if p is None else Point(slot=p[0], hash=bytes.fromhex(p[1]))

    def jump_info(self, f: dict[str, Any]) -> JumpInfo:
        fragment = self.frag(f)
        return JumpInfo(ORIGIN, AnchoredFragment.empty(AnchorGenesis()), fragment, None)

    def apply(self, op: dict[str, Any]) -> Any:
        kind = op["op"]
        peer = op.get("peer")
        if kind == "register":
            # Client.hs:441-457 (acquireContext) and :436-438: a context per
            # client, register in one transaction, trace, then mkJumping.
            cs_state = TVar(initial_chain_sync_state())
            jump_info_var = TVar(None)

            def mk_handle(jumping: TVar) -> ChainSyncClientHandle:
                return ChainSyncClientHandle(
                    csch_gdd_kill=lambda: None,
                    csch_on_gsm_state_changed=lambda _tx, _s, _t: None,
                    csch_state=cs_state,
                    csch_jumping=jumping,
                    csch_jump_info=jump_info_var,
                )

            gsm = GsmState(op["gsm"])

            def acquire(tx: Any) -> Any:
                ctx = make_context(tx, self.col, self.jump_size, self.events.append)
                return register_client(tx, gsm, ctx, peer, cs_state, mk_handle)

            pctx, ev = atomically(acquire)
            if ev is not None:
                pctx.tracer(ev)
            self.peers[peer] = pctx
            self.hooks[peer] = mk_jumping(pctx)
            return None
        if kind == "rotate_dynamo":
            rotate_dynamo(self.events.append, self.col, peer)
            return None
        pctx = self.peers[peer]
        hooks = self.hooks[peer]
        if kind == "unregister":
            # Client.hs:459-461 (releaseContext).
            ev = atomically(lambda tx: unregister_client(tx, pctx))
            if ev is not None:
                pctx.tracer(ev)
            del self.peers[peer], self.hooks[peer]
            return None
        if kind == "set_candidate":
            j = self.jump_info(op["fragment"])

            def stm(tx: Any) -> None:
                # Client.hs:1153-1156: updateJumpInfoSTM, setCandidate, setLatestSlot.
                hooks.jg_update_jump_info(tx, j)
                st = tx.read(pctx.handle.csch_state)
                tx.write(
                    pctx.handle.csch_state,
                    replace(
                        st,
                        cs_candidate=j.their_fragment,
                        cs_latest_slot=j.their_fragment.head_slot(),
                    ),
                )

            atomically(stm)
            return None
        if kind == "next_instruction":
            # Client.hs:1270, under the exporter's timeout.
            with _cut_off_when_blocked():
                try:
                    return hooks.jg_next_instruction()
                except _Blocked:
                    return None
        if kind == "roll_forward":
            hooks.jg_on_roll_forward(self.point(op["point"]))
            return None
        if kind == "roll_backward":
            hooks.jg_on_roll_backward(ORIGIN if op["slot"] is None else op["slot"])
            return None
        if kind == "await_reply":
            hooks.jg_on_await_reply()
            return None
        if kind == "jump_result":
            j = self.jump_info(op["fragment"])
            jump = JumpTo(j) if op["kind"] == "JumpTo" else JumpToGoodPoint(j)
            hooks.jg_process_jump_result(
                AcceptedJump(jump) if op["accepted"] else RejectedJump(jump)
            )
            return None
        raise AssertionError(f"unknown op {kind!r}")

    def step(self, op: dict[str, Any]) -> dict[str, Any]:
        self.events.clear()
        result = self.apply(op)
        handles = atomically(self.col.cschc_seq)
        return {
            "result": instruction_j(result),
            "trace": [event_j(e) for e in self.events],
            "seq": [p for p, _ in handles],
            "states": {str(p): state_j(h.csch_jumping.value) for p, h in handles},
            "next_jumps": {
                str(p): head_j(h.csch_jumping.value.next_jump_var.value)
                for p, h in handles
                if isinstance(h.csch_jumping.value, Jumper)
            },
            "jump_infos": {str(p): head_j(h.csch_jump_info.value) for p, h in handles},
            "candidates": {
                str(p): point_j(h.csch_state.value.cs_candidate.head_point()) for p, h in handles
            },
            "latest_slots": {
                str(p): latest_slot_j(h.csch_state.value.cs_latest_slot) for p, h in handles
            },
        }


def replay_case(case: dict[str, Any]) -> list[dict[str, Any]]:
    """Every step of one script, run through this library."""
    replay = Replay(case)
    return [replay.step(op) for op in case["ops"]]


def test_scripts_never_reach_j_error_paths() -> None:
    """Every script runs through this library to the end (offline, no image).

    The library raises ``CsjInvariantViolation`` exactly where J calls
    ``error`` (J:495, :638, :656-657, :934), so a script that ran into one of
    them would fail here before Haskell's exporter ever saw it. Every
    ``next_instruction`` that blocks is a jumper's, after ``BlockedOnJump``.
    """
    for case in csj_governor_cases():
        steps = replay_case(case)
        assert len(steps) == len(case["ops"])
        for op, step in zip(case["ops"], steps, strict=True):
            if op["op"] == "next_instruction" and step["result"] is None:
                assert step["trace"] == ["BlockedOnJump"], (case["id"], op)
                assert step["states"][op["peer"]]["tag"] == "Jumper", (case["id"], op)


@pytest.mark.pending_evidence(path=str(META.relative_to(REPO)), reason=PENDING)
def test_csj_governor_replays_haskell() -> None:
    """Every step of every frozen script equals Haskell's."""
    meta = json.loads(META.read_text())
    data = DATA.read_bytes()
    assert meta["files"] == {DATA.name: hashlib.sha256(data).hexdigest()}
    rows = G.load(data)
    assert [r["case"] for r in rows] == csj_governor_cases()
    steps = 0
    for row in rows:
        case, haskell = row["case"], row["haskell"]
        assert haskell["id"] == case["id"]
        replay = Replay(case)
        for i, (op, expected) in enumerate(zip(case["ops"], haskell["steps"], strict=True)):
            got = replay.step(op)
            assert got == expected, f"case {case['id']} step {i} ({op})"
            steps += 1
    assert steps == sum(len(c["ops"]) for c in csj_governor_cases())


# ---------------------------------------------------------------------------
# The peer simulator's CSJ events (M7.0.16 peer-sim family)
# ---------------------------------------------------------------------------
#
# The frozen peer-sim records (tests/conformance/vectors/genesis/peer-sim_*.jsonl)
# keep every ``TraceCsjEvent`` the node under test traced, as Haskell's
# ``show`` of ``TraceEventCsj`` (Jumping.hs:1083-1099 at the pin, ``deriving
# Show``). They are whole-client runs (M7.7.15b's T2/T7 evidence), so this
# library cannot replay them; what it can check is that every event Haskell
# emitted is one of this library's events, with the same constructor, the
# same fields and the same reason, by reading each one into
# :mod:`vibe.cardano.network.chainsync_jumping`'s types and writing it back.

_PEER = r"(?:HonestPeer|AdversarialPeer) \d+"
#: A ``Maybe peer`` in argument position: ``Nothing`` or ``(Just (HonestPeer 1))``.
_MAYBE_PEER = rf"(?:Nothing|\(Just \((?:{_PEER})\)\))"
_REASON = r"\w+"
_POINT = (
    r"Point Origin|Point \(At \(Block \{blockPointSlot = SlotNo (?P<slot>\d+), "
    r"blockPointHash = \(testHashFromList \[(?P<hash>[\d,]*)\]\)\}\)\)"
)


def _maybe_peer(s: str) -> str | None:
    return None if s == "Nothing" else s.removeprefix("(Just (").removesuffix("))")


def _show_maybe_peer(p: str | None) -> str:
    return "Nothing" if p is None else f"(Just ({p}))"


def _show_point(p: PointOrOrigin) -> str:
    if isinstance(p, Origin):
        return "Point Origin"
    hs = ",".join(str(b) for b in p.hash)
    return (
        f"Point (At (Block {{blockPointSlot = SlotNo {p.slot}, "
        f"blockPointHash = (testHashFromList [{hs}])}}))"
    )


def csj_event_of_show(s: str) -> Any:
    """Read Haskell's ``show`` of one ``TraceEventCsj`` into this library's event."""
    if s == "BlockedOnJump":
        return BlockedOnJump()
    if s == "InitializedAsDynamo":
        return InitializedAsDynamo()
    if m := re.fullmatch(rf"BecomingObjector ({_MAYBE_PEER})", s):
        return BecomingObjector(_maybe_peer(m[1]))
    if m := re.fullmatch(rf"NoLongerDynamo ({_MAYBE_PEER}) ({_REASON})", s):
        return NoLongerDynamo(_maybe_peer(m[1]), TraceCsjReason(m[2]))
    if m := re.fullmatch(rf"NoLongerObjector ({_MAYBE_PEER}) ({_REASON})", s):
        return NoLongerObjector(_maybe_peer(m[1]), TraceCsjReason(m[2]))
    if m := re.fullmatch(rf"SentJumpInstruction \(({_POINT})\)", s):
        if m["slot"] is None:
            return SentJumpInstruction(ORIGIN)
        h = bytes(int(x) for x in m["hash"].split(",")) if m["hash"] else b""
        return SentJumpInstruction(Point(slot=int(m["slot"]), hash=h))
    raise AssertionError(f"not a TraceEventCsj this library has: {s!r}")


def show_csj_event(ev: Any) -> str:
    """Haskell's derived ``show`` of one of this library's CSJ events."""
    match ev:
        case BlockedOnJump():
            return "BlockedOnJump"
        case InitializedAsDynamo():
            return "InitializedAsDynamo"
        case BecomingObjector(previous=p):
            return f"BecomingObjector {_show_maybe_peer(p)}"
        case NoLongerDynamo(new_dynamo=p, reason=r):
            return f"NoLongerDynamo {_show_maybe_peer(p)} {r.value}"
        case NoLongerObjector(new_objector=p, reason=r):
            return f"NoLongerObjector {_show_maybe_peer(p)} {r.value}"
        case SentJumpInstruction(point=p):
            return f"SentJumpInstruction ({_show_point(p)})"
    raise AssertionError(f"not a CSJ event: {ev!r}")


def test_peer_sim_csj_events_are_this_librarys_events() -> None:
    """Every ``TraceCsjEvent`` of every frozen peer-sim record reads into
    :mod:`~vibe.cardano.network.chainsync_jumping`'s events and writes back to
    the same text: the constructors, their fields and the ``TraceCsjReason``
    values are Haskell's (Jumping.hs:1083-1099).
    """
    keys = G.load(G.PEER_SIM.keys_path.read_bytes())
    seen: set[str] = set()
    reasons: set[TraceCsjReason] = set()
    events = 0
    for k in keys:
        for r in G.load(G.PEER_SIM.key_path(k["key"]).read_bytes()):
            if r["discarded"]:
                continue
            for e in r["events"]:
                if e["event"] != "Csj":
                    continue
                assert re.fullmatch(_PEER, e["peer"]), e
                ev = csj_event_of_show(e["csj"])
                assert show_csj_event(ev) == e["csj"], (k["name"], r["case"], e)
                seen.add(type(ev).__name__)
                if isinstance(ev, NoLongerDynamo | NoLongerObjector):
                    reasons.add(ev.reason)
                events += 1
    # The frozen records exercise every constructor and both reasons.
    assert seen == {
        "BlockedOnJump",
        "InitializedAsDynamo",
        "BecomingObjector",
        "NoLongerDynamo",
        "NoLongerObjector",
        "SentJumpInstruction",
    }
    assert reasons == set(TraceCsjReason)
    assert events == 1396
