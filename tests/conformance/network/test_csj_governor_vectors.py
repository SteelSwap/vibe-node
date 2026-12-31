"""Replay Haskell's own ChainSync-jumping governor runs (M7.7.15a; vectors from M7.0.16).

The vectors (``tests/conformance/vectors/genesis/csj-governor/``) are to hold
scripted runs of ouroboros-consensus 88ae3dbc's ``Jumping`` functions
(``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client/Jumping.hs``)
over a ``ChainSyncClientHandleCollection`` under IOSim (T1(e) on the
Genesis mode page): every operation of a script and, after it, the
instruction or trace it gave and every peer's jumping state, next jump, jump
info and candidate. This test runs
:mod:`vibe.cardano.network.chainsync_jumping` on the same scripts and
compares every step. The pinned M7.0.16 ``genesis-traces`` image (VNODE-801)
has no such subcommand, so the replay stays pending (``pending_evidence``);
the hand-traced unit tests are
``packages/vibe-cardano/tests/network/test_chainsync_jumping.py``. What the
frozen ``peer-sim`` family does give this library is checked at the end of
this module: every CSJ event the upstream peer simulator traced is one of
this library's events.

The exporter format this consumer reads (one JSON object per line)::

    {"case": {"id": int, "jump_size": int,
              "blocks": [[hash, slot, block_no], ...],
              "ops": [op, ...]},
     "steps": [step, ...]}            # one step per op

* a fragment is ``{"anchor": null | [slot, hash, block_no], "blocks": [hash, ...]}``,
  a point ``null`` (``GenesisPoint``) or ``[slot, hash]``, a slot ``null``
  (``Origin``) or an int;
* ops (the client's calls, Client.hs:441-461, :1153-1156, :1258-1298,
  :1401-1411, :1502-1522, :1617-1622; ClientInterface.hs:302-303):
  ``{"op": "register", "peer", "gsm": "PreSyncing"|"Syncing"|"CaughtUp"}``,
  ``{"op": "unregister", "peer"}``,
  ``{"op": "set_candidate", "peer", "fragment"}`` (``setCandidate`` and
  ``jgUpdateJumpInfo`` in one transaction, the jump info's fragment being the
  candidate), ``{"op": "next_instruction", "peer"}`` (``nextInstruction
  (pure ())``), ``{"op": "roll_forward", "peer", "point"}``,
  ``{"op": "roll_backward", "peer", "slot"}``, ``{"op": "await_reply", "peer"}``,
  ``{"op": "jump_result", "peer", "accepted": bool, "kind": "JumpTo" |
  "JumpToGoodPoint", "fragment"}``, ``{"op": "rotate_dynamo", "peer"}``;
* a step is ``{"result": instruction | null, "trace": [event, ...],
  "seq": [peer, ...], "states": {peer: state}, "next_jumps": {peer: head |
  null}, "jump_infos": {peer: head | null}, "candidates": {peer: head}}``
  where ``head`` is a jump info's or fragment's head point (``JumpInfo``'s
  ``Eq``, State.hs:276-277), as :func:`state_j`, :func:`instruction_j` and
  :func:`event_j` below write them.
"""

from __future__ import annotations

import json
import re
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
    next_instruction,
    on_await_reply,
    on_roll_backward,
    on_roll_forward,
    process_jump_result,
    register_client,
    rotate_dynamo,
    unregister_client,
    update_jump_info,
)
from vibe.cardano.node.gsm import GsmState
from vibe.core.stm import TVar, atomically
from vibe.tools.oracle import genesis_traces as G

REPO = Path(__file__).resolve().parents[3]
VECTORS = REPO / "tests/conformance/vectors/genesis/csj-governor"
META = VECTORS / "traces.meta.json"

pytestmark = pytest.mark.conformance

PENDING = (
    "M7.0.16 (VNODE-801): the pinned genesis-traces image has no csj-governor "
    "subcommand (T1(e): Jumping.hs functions over a handle collection under IOSim); "
    "no frozen family carries the Jumping operation sequences"
)


# ---------------------------------------------------------------------------
# JSON in and out
# ---------------------------------------------------------------------------


def point_j(p: PointOrOrigin) -> Any:
    return None if isinstance(p, Origin) else [p.slot, p.hash.hex()]


def slot_j(s: Any) -> Any:
    return None if isinstance(s, Origin) else s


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
    """``Instruction`` (Jumping.hs:358-366); ``null`` for ``Left ()``."""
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


class Replay:
    """One case: the handle collection, the peers' contexts and the steps."""

    def __init__(self, case: dict[str, Any]) -> None:
        self.blocks = {
            h: HeaderFields(slot=s, block_no=b, hash=bytes.fromhex(h))
            for h, s, b in case["blocks"]
        }
        self.col = new_chain_sync_client_handle_collection()
        self.events: list[Any] = []
        self.ctx = atomically(
            lambda tx: make_context(tx, self.col, case["jump_size"], self.events.append)
        )
        self.peers: dict[Any, PeerContext[Any]] = {}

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
        pctx = self.peers.get(peer)
        if kind == "register":
            cs_state = TVar(initial_chain_sync_state())

            def mk_handle(jumping: TVar) -> ChainSyncClientHandle:
                return ChainSyncClientHandle(
                    csch_gdd_kill=lambda: None,
                    csch_on_gsm_state_changed=lambda _tx, _s, _t: None,
                    csch_state=cs_state,
                    csch_jumping=jumping,
                    csch_jump_info=TVar(None),
                )

            gsm = GsmState(op["gsm"])
            ctx, ev = atomically(
                lambda tx: register_client(tx, gsm, self.ctx, peer, cs_state, mk_handle)
            )
            self.peers[peer] = ctx
            self._trace(ev)
            return None
        if kind == "unregister":
            self._trace(atomically(lambda tx: unregister_client(tx, pctx)))
            del self.peers[peer]
            return None
        if kind == "set_candidate":
            j = self.jump_info(op["fragment"])

            def stm(tx: Any) -> None:
                st = tx.read(pctx.handle.csch_state)
                tx.write(pctx.handle.csch_state, replace(st, cs_candidate=j.their_fragment))
                update_jump_info(tx, pctx, j)

            atomically(stm)
            return None
        if kind == "next_instruction":
            return atomically(lambda tx: next_instruction(tx, pctx, block=False))
        if kind == "roll_forward":
            p = self.point(op["point"])
            self._trace(atomically(lambda tx: on_roll_forward(tx, pctx, p)))
            return None
        if kind == "roll_backward":
            s = ORIGIN if op["slot"] is None else op["slot"]
            self._trace(atomically(lambda tx: on_roll_backward(tx, pctx, s)))
            return None
        if kind == "await_reply":
            self._trace(atomically(lambda tx: on_await_reply(tx, pctx)))
            return None
        if kind == "jump_result":
            j = self.jump_info(op["fragment"])
            jump = JumpTo(j) if op["kind"] == "JumpTo" else JumpToGoodPoint(j)
            result = AcceptedJump(jump) if op["accepted"] else RejectedJump(jump)
            self._trace(atomically(lambda tx: process_jump_result(tx, pctx, result)))
            return None
        if kind == "rotate_dynamo":
            rotate_dynamo(self.events.append, self.col, peer)
            return None
        raise AssertionError(f"unknown op {kind!r}")

    def _trace(self, ev: Any) -> None:
        if ev is not None:
            self.events.append(ev)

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
        }


@pytest.mark.pending_evidence(path=str(META.relative_to(REPO)), reason=PENDING)
def test_csj_governor_replays_haskell() -> None:
    """Every step of every frozen script equals Haskell's."""
    meta = json.loads(META.read_text())
    cases = 0
    for batch in meta["batches"]:
        for line in (VECTORS / batch).read_text().splitlines():
            record = json.loads(line)
            replay = Replay(record["case"])
            for i, (op, expected) in enumerate(
                zip(record["case"]["ops"], record["steps"], strict=True)
            ):
                got = replay.step(op)
                assert got == expected, f"case {record['case']['id']} step {i} ({op})"
            cases += 1
    assert cases == meta["coverage"]["cases"]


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
