"""The node's ChainDB tracer line, read back by the kill-cycle harness's parser.

``node/chain_db_trace.py`` renders the ported ``AddedToCurrentChain`` and
``SwitchedToAFork`` (ChainDB/Impl/Types.hs:948-964) from their old and new
chain fragments: ``headers`` is ``addedHdrsNewChain`` (ouroboros-consensus
``tracing/Ouroboros/Consensus/Tracing/ChainDB.hs:1183-1192``, the new chain
after the intersection, oldest first). ``vibe.tools.devnet.killcycle`` parses
every field back.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

import pytest

from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    AnchoredFragment,
    anchor_from_block,
)
from vibe.cardano.network.block import HeaderFields
from vibe.cardano.node import chain_db_trace as cdt
from vibe.cardano.storage.chain_db.chain_sel_types import (
    AddBlockTraceEvent,
    AddedToCurrentChain,
    SwitchedToAFork,
)
from vibe.tools.devnet import killcycle


@dataclass(frozen=True)
class _Hdr:
    slot: int
    block_no: int
    hash: bytes

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(self.slot, self.block_no, self.hash)


def _h(n: int, slot: int, fork: int = 0) -> _Hdr:
    return _Hdr(slot, n, bytes([fork, n]) * 16)


A = [_h(1, 10), _h(2, 20), _h(3, 30)]
B = [_h(3, 25, fork=1), _h(4, 35, fork=1)]  # forks off A[1]


def _frag(hdrs: list[_Hdr], anchor: object = ANCHOR_GENESIS) -> AnchoredFragment:
    return AnchoredFragment.from_oldest_first(anchor, hdrs)  # type: ignore[arg-type]


def _pt(h: _Hdr) -> killcycle.Point:
    return killcycle.Point(h.slot, h.hash.hex(), h.block_no)


def test_an_extension_parses_back() -> None:
    old, new = _frag(A[:2]), _frag(A)
    line = cdt.render_add_block_event(AddedToCurrentChain((), None, old, new, None))  # type: ignore[arg-type]
    assert line is not None
    ev = killcycle.parse_event(f"2026-12-28 INFO vibe {line}")
    assert ev is not None
    assert ev.kind == "AddedToCurrentChain"
    assert ev.new_tip == _pt(A[2])
    assert ev.headers == (_pt(A[2]),)
    assert ev.prev == A[1].hash.hex()
    assert (ev.rollback, ev.intersection) == (0, None)


def test_the_first_block_follows_genesis() -> None:
    line = cdt.render_add_block_event(
        AddedToCurrentChain((), None, _frag([]), _frag(A[:1]), None)  # type: ignore[arg-type]
    )
    ev = killcycle.parse_event(line or "")
    assert ev is not None and ev.prev == killcycle.GENESIS_PREV == cdt.GENESIS_PREV
    assert ev.headers == (_pt(A[0]),)


def test_a_switch_parses_back_with_its_rollback_and_intersection() -> None:
    old, new = _frag(A), _frag(A[:2] + B)
    line = cdt.render_add_block_event(SwitchedToAFork((), None, old, new, None))  # type: ignore[arg-type]
    ev = killcycle.parse_event(line or "")
    assert ev is not None
    assert ev.kind == "SwitchedToAFork"
    assert ev.new_tip == _pt(B[1])
    assert ev.headers == (_pt(B[0]), _pt(B[1]))
    assert ev.prev == A[1].hash.hex()
    assert ev.rollback == 1
    assert ev.intersection == _pt(A[1])


def test_fragments_anchored_past_genesis() -> None:
    """The selection is anchored at the ImmutableDB tip; the intersection may be that anchor."""
    anchor = anchor_from_block(A[0])
    old, new = _frag(A[1:], anchor), _frag(B[:1], anchor)
    line = cdt.render_add_block_event(SwitchedToAFork((), None, old, new, None))  # type: ignore[arg-type]
    ev = killcycle.parse_event(line or "")
    assert ev is not None
    assert ev.rollback == 2
    assert ev.prev == A[0].hash.hex()
    assert ev.intersection == _pt(A[0])


def test_the_tracer_logs_only_when_switched_on(caplog: pytest.LogCaptureFixture) -> None:
    ev = AddBlockTraceEvent(AddedToCurrentChain((), None, _frag(A[:2]), _frag(A), None))  # type: ignore[arg-type]
    with caplog.at_level(logging.INFO, logger="vibe.cardano.node.chain_db_trace"):
        cdt.node_chain_db_tracer(enabled=False)(ev)
        assert caplog.records == []
        tracer = cdt.node_chain_db_tracer(enabled=True)
        tracer(ev)
        tracer(object())  # another trace event: dropped
    [rec] = caplog.records
    assert rec.levelno == logging.INFO
    assert killcycle.parse_event(rec.getMessage()) is not None


def test_the_switch_is_the_environment_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    assert cdt.ADD_BLOCK_TRACE_ENV == "VIBE_TRACE_ADD_BLOCK"
    monkeypatch.delenv(cdt.ADD_BLOCK_TRACE_ENV, raising=False)
    assert not cdt.add_block_trace_enabled()
    monkeypatch.setenv(cdt.ADD_BLOCK_TRACE_ENV, "1")
    assert cdt.add_block_trace_enabled()


# ---------------------------------------------------------------------------
# The rejections (M7.3.8c): what the prepared-chain injector reads as vibe's reason
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Err:
    """A stand-in ``ExtValidationError`` whose repr names its constructor."""

    what: str

    def __repr__(self) -> str:
        return f"ExtValidationErrorHeader(HeaderEnvelopeFailure(error={self.what}(expected=5)))"


def test_an_invalid_block_renders_with_haskells_fields() -> None:
    from vibe.cardano.consensus.block.real_point import RealPoint
    from vibe.cardano.storage.chain_db.chain_sel_types import (
        AddBlockValidation,
        IgnoreInvalidBlock,
        InvalidBlock,
    )

    pt = RealPoint(73, b"\x0d" * 32)
    line = cdt.render_rejection_event(
        AddBlockValidation(InvalidBlock(_Err("UnexpectedBlockNo"), pt))
    )
    assert line is not None and line.startswith(
        "TraceAddBlockEvent.AddBlockValidation.InvalidBlock {"
    )
    body = json.loads(line.split(" ", 1)[1])
    assert body == {
        "kind": "InvalidBlock",
        "block": [73, "0d" * 32],
        "error": repr(_Err("UnexpectedBlockNo")),
    }
    ign = cdt.render_rejection_event(IgnoreInvalidBlock(pt, _Err("UnexpectedSlotNo")))
    assert ign is not None and json.loads(ign.split(" ", 1)[1])["kind"] == "IgnoreInvalidBlock"
    assert cdt.render_rejection_event(object()) is None
    # The kill-cycle parser reads only adoptions; the injector reads both.
    assert killcycle.parse_event(line) is None
    from vibe.tools.devnet import injector

    assert injector.vibe_rejections(f"2026 INFO x {line}\n") == [
        f"InvalidBlock: {_Err('UnexpectedBlockNo')!r}"
    ]
    assert injector.scan_log(line, ("UnexpectedBlockNo",)) == {"UnexpectedBlockNo": 1}


def test_the_tracer_logs_a_rejection_when_switched_on(caplog: pytest.LogCaptureFixture) -> None:
    from vibe.cardano.consensus.block.real_point import RealPoint
    from vibe.cardano.storage.chain_db.chain_sel_types import AddBlockValidation, InvalidBlock

    ev = AddBlockTraceEvent(
        AddBlockValidation(InvalidBlock(_Err("X"), RealPoint(1, b"\x01" * 32)))
    )
    with caplog.at_level(logging.INFO, logger="vibe.cardano.node.chain_db_trace"):
        cdt.node_chain_db_tracer(enabled=False)(ev)
        assert caplog.records == []
        cdt.node_chain_db_tracer(enabled=True)(ev)
    [rec] = caplog.records
    assert "AddBlockValidation.InvalidBlock" in rec.getMessage()
