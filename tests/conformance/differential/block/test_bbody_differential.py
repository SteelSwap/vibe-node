"""BBODY against the frozen Haskell block verdicts (m7.4.22; the 0.11a block differential).

The verdicts are the e5 ledger oracle's ``tickThenApply`` of every case
(tests/conformance/vectors/block, recorded by ``vibe.tools.oracle.block_vectors``).
Where BBODY alone decides a case, vibe's Conway BBODY
(:mod:`vibe.cardano.ledger.eras.conway.rules.bbody`, through
``Shelley/API/Validation.hs`` ``applyBlockEither``) must give Haskell's
``BlockTransitionError`` exactly:

* ``body_indefinite`` (108 cases): the body re-written with an indefinite-length
  list, one byte longer, hash changed. Haskell: ``InvalidBodyHashBBODY`` then
  ``WrongBlockBodySizeBBODY``; compared as Haskell's ``Show`` text.
* ``foreign_body`` (12 cases): another chain's body (real transactions). Haskell: the
  LEDGERS failures, then BBODY's hash and size failures. BBODY's own two are compared
  as text with LEDGERS stubbed out; with the default LEDGERS (M7.4.21's
  ``conway_ledgers()``, the default since m7.4.25) the failure list has Haskell's
  length and BBODY's two close it. The LEDGERS failures' text is compared through the
  ``ExtLedgerState`` sink (test_block_differential.py).
* the ``valid`` cases (and the chain's own blocks): BBODY accepts, and the
  ``BlocksMade`` it accumulates over an epoch equals the ``nesBprev`` Haskell stored
  in the next ledger snapshot (``incrBlocks`` of every block, keyed by the issuer's
  Blake2b-224 key hash).

The ``kes_flip``, ``duplicate`` and ``orphan`` cases fail in Haskell before BBODY
(header validation, ``test_haskell_rejection_classes``): BBODY itself accepts their
bodies, as it does in Haskell (the body and header claims match).

The tick (``applyTick``, m7.4.24) is not run: within an epoch the tick leaves
everything BBODY reads unchanged (the protocol parameters, the in-memory UTxO, which
holds no outputs for these transaction-free blocks, and ``nesBcur``).
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Version
from vibe.cardano.consensus.blockchain_time import SlotLength
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.history.epoch_info import FixedEpochInfo
from vibe.cardano.consensus.shelley.snapshot_codec import with_typed_gov_state_nes
from vibe.cardano.ledger.eras.block import Block, decode_block
from vibe.cardano.ledger.eras.conway.rules import bbody as conway
from vibe.cardano.ledger.eras.shelley.api import validation as v
from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
from vibe.cardano.ledger.eras.shelley.rules.ledgers import make_ledgers
from vibe.cardano.ledger.small_steps import STS, VALIDATE_ALL, EventPolicy, Rule
from vibe.tools.conformance.blockdiff import (
    BlockCase,
    ChainBlock,
    LibraryExtLedgerSink,
    load_cases,
    read_immutable,
)

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[4]
VECTORS = ROOT / "tests/conformance/vectors/block"
CHAIN = VECTORS / "devnet-conway-chain"
EPOCH = 500  # shelley-genesis.json epochLength
CONWAY = CardanoEra.CONWAY
_DISCARD = EventPolicy.EVENT_POLICY_DISCARD


def _ledger_block(raw: bytes) -> Block:
    """The ledger ``Block`` of a Cardano block's bytes (``[7, block]``, Conway)."""

    def dec(d: Any) -> Block:
        d.decode_list_len_or_indef()
        assert d.decode_word() == 7
        return decode_block(d, "Conway")

    return decode_full(Version(9), "CardanoBlock", dec, raw)


@pytest.fixture(scope="module")
def chain() -> list[ChainBlock]:
    return read_immutable(CHAIN / "immutable")


@pytest.fixture(scope="module")
def cases() -> list[BlockCase]:
    return load_cases(VECTORS / "verdicts.jsonl")


@pytest.fixture(scope="module")
def foreign() -> bytes:
    return (CHAIN / "foreign-body.cbor").read_bytes()


@pytest.fixture(scope="module")
def sink() -> LibraryExtLedgerSink:
    return LibraryExtLedgerSink(CHAIN / "env/configuration.yaml")


@pytest.fixture(scope="module")
def snapshots(sink: LibraryExtLedgerSink) -> list[tuple[int, Any]]:
    """``(slot, NewEpochState)`` of every Haskell ledger snapshot along the chain."""
    listed = json.loads((CHAIN / "chain.json").read_text())
    out = []
    for s in listed["snapshots"]:
        st = sink.load(CHAIN / "snapshot" / s["snapshot"])
        out.append((s["slot"], st.ledger_state.current.current_state.shelley_ledger_state))
    return out


@pytest.fixture(scope="module")
def globals_(sink: LibraryExtLedgerSink) -> Any:
    """The Conway era's ``Globals`` (Testnet) with the devnet's fixed 500-slot epochs."""
    era = sink._ext_cfg().top_level_config.ledger.per_era[6]
    g = era.shelley_ledger_config.shelley_ledger_globals
    return dataclasses.replace(g, epoch_info=FixedEpochInfo(EPOCH, SlotLength(Fraction(1, 10))))


def _nes_before(snapshots: list[tuple[int, Any]], slot: int) -> Any:
    """The latest snapshot before ``slot``; the first one for the block at slot 0.

    BBODY reads the protocol parameters (equal at every snapshot), the UTxO and
    ``nesBcur``; the block at slot 0 (a ``duplicate`` case) has no earlier snapshot.
    """
    earlier = [nes for s, nes in snapshots if s < slot]
    return earlier[-1] if earlier else snapshots[0][1]


# ---------------------------------------------------------------------------
# Haskell's Show of BBODY's own failures
# ---------------------------------------------------------------------------


def _show(f: Any) -> str:
    """The derived ``Show`` of the two constructors the vectors exercise."""
    m = f.mismatch
    if isinstance(f, conway.InvalidBodyHashBBODY):
        return (
            f'InvalidBodyHashBBODY Mismatch (RelEQ) {{supplied: "{m.supplied.hex()}", '
            f'expected: "{m.expected.hex()}"}}'
        )
    if isinstance(f, conway.WrongBlockBodySizeBBODY):
        return (
            f"WrongBlockBodySizeBBODY Mismatch (RelEQ) {{supplied: {m.supplied}, "
            f"expected: {m.expected}}}"
        )
    raise AssertionError(f"no Show rendering for {f!r}")


def _show_non_empty(fs: tuple[Any, ...]) -> str:
    """``Show (NonEmpty a)``: ``x :| [y,z]``."""
    return f"{_show(fs[0])} :| [{','.join(_show(f) for f in fs[1:])}]"


def _haskell_failures(err_text: str) -> str:
    """The ``NonEmpty`` inside ``BlockTransitionErrorInternal (…)``."""
    start = err_text.index("BlockTransitionErrorInternal (") + len(
        "BlockTransitionErrorInternal ("
    )
    depth = 1
    for i in range(start, len(err_text)):
        c = err_text[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return err_text[start:i]
    raise AssertionError("unbalanced BlockTransitionErrorInternal")


def _of_kind(cases: list[BlockCase], kind: str, mode: str = "validate") -> Iterator[BlockCase]:
    mine = [c for c in cases if c.kind == kind and c.mode == mode]
    assert mine, kind
    yield from mine


# ---------------------------------------------------------------------------
# Haskell side used here
# ---------------------------------------------------------------------------


def test_snapshots_share_the_protocol_parameters(snapshots: list[tuple[int, Any]]) -> None:
    """What BBODY reads from the protocol parameters is the same at every snapshot."""
    pps = [cur_pparams_epoch_state(nes.nes_es) for _, nes in snapshots]
    assert all(pp == pps[0] for pp in pps)


# ---------------------------------------------------------------------------
# body_indefinite: BBODY alone decides
# ---------------------------------------------------------------------------


def test_body_indefinite_matches_haskell(
    chain: list[ChainBlock],
    cases: list[BlockCase],
    foreign: bytes,
    snapshots: list[tuple[int, Any]],
    globals_: Any,
) -> None:
    """Every ``body_indefinite`` case: Haskell's ``BlockTransitionError``, as ``Show`` text."""
    n = 0
    for c in _of_kind(cases, "body_indefinite"):
        blk = _ledger_block(c.block_bytes(chain, foreign))
        nes = _nes_before(snapshots, blk.block_header.body.slot_no)
        got = v.apply_block_either(_DISCARD, VALIDATE_ALL, globals_, nes, blk)
        assert isinstance(got, v.BlockTransitionError), c.case_id
        assert _show_non_empty(got.failures) == _haskell_failures(c.haskell.err_text), c.case_id
        n += 1
    assert n == 108


# ---------------------------------------------------------------------------
# foreign_body: BBODY's own failures; LEDGERS is m7.4.21's
# ---------------------------------------------------------------------------


class _NoLedgerFailures(STS):
    """A LEDGER that accepts every transaction (stands in for m7.4.21's)."""

    name = "LEDGER"

    @classmethod
    def transition_rules(cls) -> tuple:
        def rule(r: Rule) -> Any:
            return r.judgment_context().state

        return (rule,)


def test_foreign_body_bbody_failures_match_haskell(
    chain: list[ChainBlock],
    cases: list[BlockCase],
    foreign: bytes,
    snapshots: list[tuple[int, Any]],
    globals_: Any,
) -> None:
    """BBODY's hash and size failures close Haskell's list, after every LEDGERS failure."""
    sts = conway.make_conway_bbody(make_ledgers(_NoLedgerFailures, lambda *a: a[-1]))
    n = 0
    for c in _of_kind(cases, "foreign_body"):
        blk = _ledger_block(c.block_bytes(chain, foreign))
        nes = _nes_before(snapshots, blk.block_header.body.slot_no)
        got = v.apply_block_either(_DISCARD, VALIDATE_ALL, globals_, nes, blk, bbody=sts)
        assert isinstance(got, v.BlockTransitionError), c.case_id
        text = _haskell_failures(c.haskell.err_text)
        own = ",".join(_show(f) for f in got.failures)
        assert text.endswith(own + "]"), c.case_id
        head = text[: -len(own) - 1]
        assert "LedgersFailure" in head and "BBODY" not in head.replace("LedgersFailure", ""), (
            c.case_id
        )
        full = v.apply_block_either(
            _DISCARD, VALIDATE_ALL, globals_, with_typed_gov_state_nes(CONWAY, nes), blk
        )
        assert isinstance(full, v.BlockTransitionError), c.case_id
        assert full.failures[-len(got.failures) :] == got.failures, c.case_id
        assert len(full.failures) == text.count("LedgersFailure") + len(got.failures), c.case_id
        n += 1
    assert n == 12


# ---------------------------------------------------------------------------
# Accepted blocks and BlocksMade
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["valid", "kes_flip", "duplicate", "orphan"])
def test_bbody_accepts_bodies_that_match_their_header(
    chain: list[ChainBlock],
    cases: list[BlockCase],
    foreign: bytes,
    snapshots: list[tuple[int, Any]],
    globals_: Any,
    kind: str,
) -> None:
    """BBODY accepts: Haskell accepts ``valid`` and rejects the others at the header."""
    for c in _of_kind(cases, kind):
        assert c.haskell.accepted == (kind == "valid"), c.case_id
        if not c.haskell.accepted:
            assert c.haskell.err_path[0] == "ExtValidationErrorHeader", c.case_id
        blk = _ledger_block(c.block_bytes(chain, foreign))
        nes = _nes_before(snapshots, blk.block_header.body.slot_no)
        got = v.apply_block_either(_DISCARD, VALIDATE_ALL, globals_, nes, blk)
        assert not isinstance(got, v.BlockTransitionError), (c.case_id, got)


def test_blocks_made_over_an_epoch_matches_haskell(
    chain: list[ChainBlock], snapshots: list[tuple[int, Any]], globals_: Any
) -> None:
    """``incrBlocks`` over the rest of a snapshot's epoch gives the next snapshot's ``nesBprev``.

    From each Haskell snapshot, BBODY is applied to the chain's later blocks of the same
    epoch; Haskell's next snapshot (in a later epoch, after the tick moved ``nesBcur`` to
    ``nesBprev``) holds the same counts.
    """
    for (slot, nes), (_, later) in zip(snapshots, snapshots[1:], strict=False):
        epoch = slot // EPOCH
        assert later.nes_el == epoch + 1
        for b in chain:
            if slot < b.slot < (epoch + 1) * EPOCH:
                got = v.apply_block_either(
                    _DISCARD, VALIDATE_ALL, globals_, nes, _ledger_block(b.raw)
                )
                assert not isinstance(got, v.BlockTransitionError), (b.index, got)
                nes = got[0]
        assert dict(nes.nes_bcur.un_blocks_made) == dict(later.nes_bprev.un_blocks_made), slot
