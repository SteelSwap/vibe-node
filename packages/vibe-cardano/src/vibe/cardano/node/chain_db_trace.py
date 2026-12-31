"""The node's ChainDB tracer: one log line per change of the selected chain.

The devnet kill-cycle harness (:mod:`vibe.tools.devnet.killcycle`) rebuilds
what the node adopted from these lines. With ``VIBE_TRACE_ADD_BLOCK=1`` the
boot's ChainDB tracer (``open_chain_db``'s ``updateTracer`` target) logs every
``TraceAddBlockEvent (AddedToCurrentChain ...)`` and ``TraceAddBlockEvent
(SwitchedToAFork ...)`` that ``switchTo`` traces through its ``mkTraceEvent``
(ChainDB/Impl/ChainSel.hs:968-981; the constructors are
ChainDB/Impl/Types.hs:948-964, ported in ``storage/chain_db/chain_sel_types.py``)
as::

    TraceAddBlockEvent.<kind> {"kind":..., "newtip":[slot, hash, block_no],
                               "headers":[[slot, hash, block_no], ...],
                               "prev":hash, "rollback":n, "intersection":[...]|null}

Haskell traces both constructors at ``Notice`` or above
(ouroboros-consensus ``tracing/Ouroboros/Consensus/Tracing/ChainDB.hs``,
``forMachine``, :699-775, severity :911-922). ``kind``, ``newtip``
(``AF.headPoint`` of the new chain) and ``headers`` (``addedHdrsNewChain old
new``: the new chain after the most recent intersection of the old and new
chains, oldest first, ChainDB.hs:1183-1192) are Haskell's fields (Haskell's
switch ``kind`` is ``"TraceAddBlockEvent.SwitchedToAFork"``, vibe's
``"SwitchedToAFork"``). ``prev`` (the hash the first
header follows), ``rollback`` (how many blocks of the old chain left it) and
``intersection`` (the point both chains share, ``null`` for an extension) are
vibe-only fields, computed from the same two fragments with ``AF.intersect``
(Network/AnchoredFragment.hs:656-717); points are ``[slot, hash hex, block number]``
where Haskell renders ``"slot"`` and ``"hash"`` objects (gap entry,
docs/specs/gaps/storage.md, "The add-block trace line is vibe's format"). Off
by default: during a bulk sync it is one line per block (vibe-only; Haskell's
severity filter decides).

The same switch logs the two rejections of a block (M7.3.8c: the prepared-chain
injector reads vibe's reason from them), with Haskell's ``forMachine`` fields
(``tracing/Ouroboros/Consensus/Tracing/ChainDB.hs:656-661`` and :1505-1510)::

    TraceAddBlockEvent.AddBlockValidation.InvalidBlock {"kind":"InvalidBlock",
                                                        "block":[slot, hash], "error":...}
    TraceAddBlockEvent.IgnoreInvalidBlock {"kind":"IgnoreInvalidBlock",
                                           "block":[slot, hash], "reason":...}

``error`` and ``reason`` are the Python ``repr`` of the ported
``ExtValidationError`` where Haskell has ``showT``: the constructor names are
the same, the rendering of their fields is not.

Implementation module (no contract marker).
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from typing import Any

from vibe.cardano.network.anchored_fragment import AnchorGenesis

__all__ = [
    "ADD_BLOCK_TRACE_ENV",
    "add_block_trace_enabled",
    "node_chain_db_tracer",
    "render_add_block_event",
    "render_rejection_event",
]

ADD_BLOCK_TRACE_ENV = "VIBE_TRACE_ADD_BLOCK"
"""``VIBE_TRACE_ADD_BLOCK=1`` makes the node log every adoption event (see the module docstring)."""

GENESIS_PREV = "00" * 32
"""The ``prev`` of the first block of a chain (``killcycle.GENESIS_PREV``)."""

_add_block_logger = logging.getLogger(__name__ + ".add_block")


def add_block_trace_enabled() -> bool:
    """Whether :data:`ADD_BLOCK_TRACE_ENV` is ``1``."""
    return os.environ.get(ADD_BLOCK_TRACE_ENV) == "1"


def _anchor_json(anchor: Any) -> list[Any] | None:
    if isinstance(anchor, AnchorGenesis):
        return None
    return [anchor.slot, anchor.hash.hex(), anchor.block_no]


def _header_json(hdr: Any) -> list[Any]:
    f = hdr.get_header_fields()
    return [f.slot, f.hash.hex(), f.block_no]


def render_add_block_event(ev: Any) -> str | None:
    """The log message of a ``TraceAddBlockEvent`` payload, or ``None`` for other events.

    ``ev`` is the ported ``AddedToCurrentChain`` or ``SwitchedToAFork``
    (``old_chain``, ``new_chain``: the selected fragments before and after).
    """
    from vibe.cardano.storage.chain_db.chain_sel_types import (
        AddedToCurrentChain,
        SwitchedToAFork,
    )

    if isinstance(ev, AddedToCurrentChain):
        kind = "AddedToCurrentChain"
    elif isinstance(ev, SwitchedToAFork):
        kind = "SwitchedToAFork"
    else:
        return None
    old, new = ev.old_chain, ev.new_chain
    found = old.intersect(new)
    if found is None:
        # ``addedHdrsNewChain`` gives no headers without an intersection.
        headers: list[Any] = []
        prev, rollback, intersection = GENESIS_PREV, 0, None
    else:
        _p1, _p2, old_suffix, new_suffix = found
        headers = new_suffix.to_oldest_first()
        anchor = new_suffix.anchor
        prev = GENESIS_PREV if isinstance(anchor, AnchorGenesis) else anchor.hash.hex()
        rollback = old_suffix.length()
        intersection = _anchor_json(anchor) if kind == "SwitchedToAFork" else None
    body = {
        "kind": kind,
        "newtip": _anchor_json(new.head_anchor()),
        "headers": [_header_json(h) for h in headers],
        "prev": prev,
        "rollback": rollback,
        "intersection": intersection,
    }
    return f"TraceAddBlockEvent.{kind} {json.dumps(body, separators=(',', ':'))}"


def render_rejection_event(ev: Any) -> str | None:
    """The log message of an ``InvalidBlock`` (inside ``AddBlockValidation``) or an
    ``IgnoreInvalidBlock``, or ``None`` for other events (see the module docstring).
    """
    from vibe.cardano.storage.chain_db.chain_sel_types import (
        AddBlockValidation,
        IgnoreInvalidBlock,
        InvalidBlock,
    )

    if isinstance(ev, AddBlockValidation) and isinstance(ev.event, InvalidBlock):
        name, kind, field, pt, why = (
            "AddBlockValidation.InvalidBlock",
            "InvalidBlock",
            "error",
            ev.event.point,
            ev.event.error,
        )
    elif isinstance(ev, IgnoreInvalidBlock):
        name, kind, field, pt, why = (
            "IgnoreInvalidBlock",
            "IgnoreInvalidBlock",
            "reason",
            ev.point,
            ev.reason,
        )
    else:
        return None
    body = {"kind": kind, "block": [pt.slot, pt.hash.hex()], field: repr(why)}
    return f"TraceAddBlockEvent.{name} {json.dumps(body, separators=(',', ':'))}"


def node_chain_db_tracer(enabled: bool | None = None) -> Callable[[object], None]:
    """The ChainDB tracer the boot passes to ``update_chain_db_defaults``.

    With ``enabled`` (default: :func:`add_block_trace_enabled`), every
    ``TraceAddBlockEvent`` whose payload :func:`render_add_block_event`
    or :func:`render_rejection_event` renders is logged at INFO on the
    ``vibe.cardano.node.chain_db_trace.add_block`` logger; every other event is dropped (vibe has no trace dispatcher for the
    ChainDB's other traces yet).
    """
    from vibe.cardano.storage.chain_db.chain_sel_types import AddBlockTraceEvent

    if not (add_block_trace_enabled() if enabled is None else enabled):
        return lambda _ev: None

    def trace(ev: object) -> None:
        if isinstance(ev, AddBlockTraceEvent):
            line = render_add_block_event(ev.event)
            if line is None:
                line = render_rejection_event(ev.event)
            if line is not None:
                _add_block_logger.info("%s", line)

    return trace
