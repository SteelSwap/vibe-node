"""The ChainDB's adoption trace: Haskell's ``TraceAddBlockEvent``
``AddedToCurrentChain`` / ``SwitchedToAFork``.

Haskell's ``switchTo`` traces ``AddedToCurrentChain`` when the chain diff has
no rollback and ``SwitchedToAFork`` otherwise
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/ChainSel.hs:967-976),
with the new tip and the headers added to the selected chain
(ouroboros-consensus/tracing/Ouroboros/Consensus/Tracing/ChainDB.hs:700-722).
The devnet kill-cycle harness records these lines as the blocks vibe-node
adopted, so they must name every block that joined the selected chain, and
the replay of the rendered lines (``vibe.tools.devnet.killcycle.replay``)
must rebuild the ChainDB's own selected chain.
"""

from __future__ import annotations

from pathlib import Path

from vibe.cardano.storage.chaindb import (
    AddedToCurrentChain,
    ChainDB,
    SwitchedToAFork,
    TracePoint,
    render_add_block_event,
)
from vibe.cardano.storage.immutable import ImmutableDB
from vibe.cardano.storage.ledger import LedgerDB
from vibe.cardano.testing.chain_blocks import (
    ZERO_HASH,
    SynthBlock,
    add_inline,
    open_volatile_db,
    synth_block,
)
from vibe.tools.devnet.killcycle import parse_event, replay

#: The lowest VRF output: a block carrying it wins every tiebreak, so the
#: fork below wins only by length.
LOW_VRF = b"\x00" * 64


def _chain_db(tmp_path: Path, events: list, k: int = 10) -> ChainDB:
    return ChainDB(
        ImmutableDB(base_dir=tmp_path / "immutable", epoch_size=1000),
        open_volatile_db(),
        LedgerDB(k=k),
        k=k,
        add_block_tracer=events.append,
    )


def _pt(b: SynthBlock) -> TracePoint:
    return TracePoint(b.slot, b.hash, b.block_no)


def _chain(n: int, prev: bytes | None, start_slot: int, start_no: int, salt: str, vrf=None):
    out = []
    for i in range(n):
        b = synth_block(start_slot + i, start_no + i, prev, salt=salt, vrf_output=vrf)
        out.append(b)
        prev = b.hash
    return out


def test_extension_traces_added_to_current_chain(tmp_path: Path) -> None:
    events: list = []
    db = _chain_db(tmp_path, events)
    chain = _chain(3, None, 1, 1, "a")
    for b in chain:
        add_inline(db, b)
    assert events == [
        AddedToCurrentChain(_pt(chain[0]), (_pt(chain[0]),), ZERO_HASH),
        AddedToCurrentChain(_pt(chain[1]), (_pt(chain[1]),), chain[0].hash),
        AddedToCurrentChain(_pt(chain[2]), (_pt(chain[2]),), chain[1].hash),
    ]


def test_fork_switch_traces_switched_to_a_fork(tmp_path: Path) -> None:
    """a1-a2-a3, then the longer fork a1-b2-b3-b4: one SwitchedToAFork at b4."""
    events: list = []
    db = _chain_db(tmp_path, events)
    a = _chain(3, None, 1, 1, "a", vrf=LOW_VRF)
    b = _chain(3, a[0].hash, 10, 2, "b")
    for blk in a + b:
        add_inline(db, blk)
    assert len(events) == 4  # a1, a2, a3, then the switch at b4
    ev = events[-1]
    assert ev == SwitchedToAFork(
        new_tip=_pt(b[-1]),
        headers=tuple(_pt(x) for x in b),
        prev_hash=a[0].hash,
        rollback=2,
        intersection=_pt(a[0]),
    )
    assert db._tip is not None and db._tip.block_hash == b[-1].hash


def test_gap_fill_traces_every_added_block(tmp_path: Path) -> None:
    """a3 arrives before a2: when a2 fills the gap both join the chain, in one event."""
    events: list = []
    db = _chain_db(tmp_path, events)
    a = _chain(3, None, 1, 1, "a")
    add_inline(db, a[0])
    add_inline(db, a[2])  # its predecessor is missing: stored, not adopted
    assert len(events) == 1
    add_inline(db, a[1])
    assert events[-1] == AddedToCurrentChain(_pt(a[2]), (_pt(a[1]), _pt(a[2])), a[0].hash)


def test_rendered_events_replay_to_the_selected_chain(tmp_path: Path) -> None:
    """Render -> killcycle.parse_event -> replay gives the ChainDB's own chain,
    and every block that was ever on it.
    """
    events: list = []
    db = _chain_db(tmp_path, events)
    a = _chain(4, None, 1, 1, "a", vrf=LOW_VRF)
    b = _chain(4, a[1].hash, 20, 3, "b")
    for blk in a + b:
        add_inline(db, blk)
    lines = [
        f"2026-12-22 00:00:00,000 vibe.cardano.storage.chaindb.trace INFO {render_add_block_event(e)}"
        for e in events
    ]
    parsed = [parse_event(line) for line in lines]
    assert all(p is not None for p in parsed)
    r = replay(parsed)
    assert [p.hash for p in r.selected] == [e.block_hash.hex() for e in db.get_current_chain()]
    assert set(r.adopted) == {x.hash.hex() for x in a + b}
    assert r.fork_switches == 1 and r.resets == 0


def test_json_log_format_parses(tmp_path: Path) -> None:
    import json
    import logging

    from vibe.cardano.node.logging_config import JsonFormatter

    ev = AddedToCurrentChain(
        TracePoint(5, b"\x01" * 32, 2), (TracePoint(5, b"\x01" * 32, 2),), ZERO_HASH
    )
    rec = logging.LogRecord("x", logging.INFO, "f", 1, "%s", (render_add_block_event(ev),), None)
    line = JsonFormatter().format(rec)
    assert json.loads(line)["message"].startswith("TraceAddBlockEvent.AddedToCurrentChain ")
    got = parse_event(line)
    assert got is not None and got.new_tip.hash == "01" * 32 and got.prev == "00" * 32


def test_no_tracer_and_failing_tracer_do_not_change_selection(tmp_path: Path) -> None:
    def boom(_ev: object) -> None:
        raise RuntimeError("tracer failure")

    chain = _chain(3, None, 1, 1, "a")
    tips = []
    for tracer in (None, boom):
        db = ChainDB(
            ImmutableDB(base_dir=tmp_path / f"imm-{tracer is None}", epoch_size=1000),
            open_volatile_db(),
            LedgerDB(k=10),
            k=10,
            add_block_tracer=tracer,
        )
        for blk in chain:
            assert add_inline(db, blk).adopted
        tips.append(db._tip.block_hash if db._tip else None)
    assert tips == [chain[-1].hash, chain[-1].hash]
