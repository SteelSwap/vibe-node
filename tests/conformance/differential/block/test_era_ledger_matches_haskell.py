"""The Shelley ledger glue against Haskell's ledger states (m7.4.25, VNODE-529, LTX-1).

The single entry point ChainSel's ``validateFork`` and the LedgerDB's replay
call, ``ApplyBlock ExtLedgerState`` (vibe:
:class:`~vibe.cardano.storage.ledger_db.ext_ledger.ExtLedgerApplyBlock`, through
the hard fork combinator to the Conway era ledger and the real TICK, BBODY and
LEDGERS rules), run over the frozen m7.0.11a devnet chain
(tests/conformance/vectors/block, recorded by ``vibe.tools.oracle.block_vectors``
with the pinned e5 ledger oracle). The restricted-UTxO contract is the forker's:
``getBlockKeySets`` of the block, those keys' values read from the table, the
block's diff written back (:class:`vibe.tools.conformance.blockdiff.LibraryExtLedgerSink`).

* Every block of the chain, with ``tickThenApply`` (``ValidateAll``) and with
  ``tickThenReapply``, reaches Haskell's state digest for digest: the
  ``ExtLedgerState`` as the snapshot ``state`` file encodes it (which holds the
  ``NewEpochState`` without its UTxO, the transition info with its voting-deadline
  count, and the header state) and the UTxO table, plus the gov state, the
  protocol parameters, the pool distribution and the Praos state.
* The chain crosses three epoch boundaries (epochs 0 to 3, 500-slot epochs); the
  first block of each new epoch is checked by name.
* At each db-analyser ``--store-ledger`` snapshot along the chain (slots 671,
  1293, 1812) vibe's state, encoded, is that snapshot's ``state`` file and its
  table that snapshot's ``tables`` file, byte for byte, in both modes.

The chain is Conway from its first block: it crosses no hard-fork boundary, so
the HFC's era translation on a block (``translateLedgerState`` in the tick) is
not exercised here (the m7.4.25 status file's held-off rows).

Haskell: ouroboros-consensus ``Ledger/Abstract.hs`` ``tickThenApply`` and
``tickThenReapply`` (:244-262) over ``Ledger/Extended.hs`` (:371-405), the HFC
``HardFork/Combinator/Ledger.hs`` ``ApplyBlock`` (:244-284), and
ouroboros-consensus-cardano ``Shelley/Ledger/Ledger.hs``
``applyChainTickLedgerResult`` (:541-577), ``applyBlockLedgerResultWithValidation``
(:600-611), ``reapplyBlockLedgerResult`` (:615-616), ``applyHelper`` (:639-721).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.conformance.blockdiff import (
    BlockCase,
    ChainBlock,
    LedgerSinkState,
    LibraryExtLedgerSink,
    compare_digests,
    ledger_digests,
    load_cases,
    read_immutable,
)

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[4]
VECTORS = ROOT / "tests/conformance/vectors/block"
CHAIN = VECTORS / "devnet-conway-chain"
EPOCH_LENGTH = 500  # env/shelley-genesis.json epochLength
MODES = ("validate", "reapply")
BOUNDARIES = {40: "1", 69: "2", 96: "3"}
"""The first block of each new epoch and that epoch."""


@pytest.fixture(scope="module")
def chain() -> list[ChainBlock]:
    return read_immutable(CHAIN / "immutable")


@pytest.fixture(scope="module")
def cases() -> list[BlockCase]:
    return load_cases(VECTORS / "verdicts.jsonl")


@pytest.fixture(scope="module")
def listed() -> dict[str, Any]:
    return json.loads((CHAIN / "chain.json").read_text())


@pytest.fixture(scope="module")
def sink() -> LibraryExtLedgerSink:
    return LibraryExtLedgerSink(CHAIN / "env/configuration.yaml")


def _replay(
    sink: LibraryExtLedgerSink, chain: list[ChainBlock], listed: dict[str, Any], mode: str
) -> dict[int, LedgerSinkState]:
    """The vibe state after every block, from the first snapshot (block 0), in ``mode``."""
    state = sink.load_state(CHAIN / "snapshot" / listed["snapshots"][0]["snapshot"])
    out = {0: state}
    for b in chain[1:]:
        v = sink.apply(state, b.raw, mode)  # type: ignore[arg-type]
        assert v.accepted, f"{mode}: vibe rejects the chain's own block {b.index}: {v.err_text}"
        state = out[b.index] = v.state
    return out


@pytest.fixture(scope="module", params=MODES)
def replay(
    request: pytest.FixtureRequest,
    sink: LibraryExtLedgerSink,
    chain: list[ChainBlock],
    listed: dict[str, Any],
) -> tuple[str, dict[int, LedgerSinkState]]:
    return request.param, _replay(sink, chain, listed, request.param)


def _haskell(cases: list[BlockCase], mode: str) -> dict[int, BlockCase]:
    return {c.block: c for c in cases if c.kind == "valid" and c.mode == mode}


# ---------------------------------------------------------------------------
# The frozen side these tests rely on
# ---------------------------------------------------------------------------


def test_the_chain_crosses_three_epoch_boundaries_in_conway(chain: list[ChainBlock]) -> None:
    """Epochs 0 to 3, every block Conway (disk tag 7): no hard-fork boundary in the chain."""
    epochs = [b.slot // EPOCH_LENGTH for b in chain]
    assert sorted(set(epochs)) == [0, 1, 2, 3]
    assert [b.index for b in chain[1:] if epochs[b.index] != epochs[b.index - 1]] == sorted(
        BOUNDARIES
    )
    assert {b.raw[1] for b in chain} == {7}  # [7, block]: 0x82 0x07


# ---------------------------------------------------------------------------
# vibe against Haskell
# ---------------------------------------------------------------------------


def test_every_block_reaches_haskells_state(
    replay: tuple[str, dict[int, LedgerSinkState]], cases: list[BlockCase]
) -> None:
    """``tickThenApply``/``tickThenReapply`` of each block gives Haskell's digests, all of them."""
    mode, states = replay
    want = _haskell(cases, mode)
    assert sorted(want) == sorted(i for i in states if i) and len(want) == 108
    bad = []
    for i, c in sorted(want.items()):
        d = compare_digests(c.haskell, ledger_digests(states[i]))
        if d:
            bad.append(f"{mode} block {i}: {d}")
    assert not bad, bad[:5]


def test_epoch_boundary_blocks(
    replay: tuple[str, dict[int, LedgerSinkState]], cases: list[BlockCase]
) -> None:
    """The first block of each new epoch (the tick runs NEWEPOCH) reaches Haskell's state."""
    mode, states = replay
    want = _haskell(cases, mode)
    for block, epoch in BOUNDARIES.items():
        c = want[block]
        got = ledger_digests(states[block])
        assert got["epoch"] == c.haskell.digests["epoch"] == epoch, block
        assert compare_digests(c.haskell, got) is None, f"{mode} boundary block {block}"


def test_db_analyser_snapshots_byte_equal(
    replay: tuple[str, dict[int, LedgerSinkState]],
    sink: LibraryExtLedgerSink,
    chain: list[ChainBlock],
    listed: dict[str, Any],
) -> None:
    """At each db-analyser ``--store-ledger`` slot, vibe's ``state`` and ``tables`` files are Haskell's."""
    from vibe.cardano.consensus.ledger.snapshot import encode_ext_ledger_state_file

    mode, states = replay
    later = listed["snapshots"][1:]
    assert [s["slot"] for s in later] == [671, 1293, 1812]
    for s in later:
        (block,) = [b.index for b in chain if b.slot == s["slot"]]
        files = CHAIN / "snapshot" / s["snapshot"]
        st = states[block]
        assert encode_ext_ledger_state_file(st.ext) == (files / "state").read_bytes(), (mode, s)
        assert sink.encode_tables(st) == (files / "tables").read_bytes(), (mode, s)
