"""The hard-fork history codecs against ouroboros-consensus's own N2C goldens.

The goldens are ouroboros-consensus 5.5.0.0's
``ouroboros-consensus-cardano/golden/cardano/QueryVersion3/CardanoNodeToClientVersion19/``
files (vendor/ouroboros-consensus at the cardano-node 11.2.4 pin), written by
Haskell's golden tests from ``Test.Consensus.Cardano.Examples``:

* ``Result_HardFork``: the ``GetInterpreter`` result,
  ``mkInterpreter summary`` where ``summary`` is ``reconstructSummary`` of
  the eight-era ``cardanoShape`` with the Shelley transition known at epoch
  10 (Examples.hs:365-371, 496-498): an indefinite-length list of two
  ``EraSummary`` values;
* ``LedgerConfig``: the ``HardForkLedgerConfig``, whose first field is the
  ``Shape``'s eight ``EraParams`` (the last, Dijkstra's, with the Peras round
  length, five fields).

The random and network-shaped cases are in
tests/conformance/consensus/test_hfc_history_replay.py.
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest

from vibe.cardano.binary.reader import CborReader
from vibe.cardano.consensus.blockchain_time import RelativeTime, slot_length_from_millisec
from vibe.cardano.consensus.hardfork.history import (
    INIT_BOUND,
    Bound,
    PastHorizonException,
    Shape,
    StandardSafeZone,
    Transitions,
    interpret_query,
    qry,
    slot_to_epoch,
    summarize,
)
from vibe.cardano.consensus.hardfork.history import era_params as ep
from vibe.cardano.consensus.hardfork.history import summary as sm

pytestmark = pytest.mark.golden

REPO = Path(__file__).resolve().parents[4]
GOLDEN = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "QueryVersion3/CardanoNodeToClientVersion19"
)
CARDANO_ERAS = 8


def _golden(name: str) -> bytes:
    path = GOLDEN / name
    if not path.exists():
        pytest.skip(f"vendor/ouroboros-consensus not checked out ({name})")
    return path.read_bytes()


def _shape() -> tuple[bytes, list[ep.EraParams]]:
    """The ``Shape``'s bytes and values from the ``LedgerConfig`` golden."""
    data = _golden("LedgerConfig")
    r = CborReader(data)
    assert r.decode_list_len() == 2
    start = r.offset()
    assert r.decode_list_len() == CARDANO_ERAS
    params = [ep.decode_era_params_from(r) for _ in range(CARDANO_ERAS)]
    return data[start : r.offset()], params


def test_result_hard_fork_round_trips() -> None:
    data = _golden("Result_HardFork")
    interpreter = qry.decode_interpreter(data, CARDANO_ERAS)
    assert qry.encode_interpreter(interpreter) == data
    byron, shelley = interpreter.summary.eras
    assert byron.era_start == INIT_BOUND
    assert byron.era_end == Bound(RelativeTime(Fraction(7000)), 1000, 10, 0)
    assert byron.era_params.era_slot_length == slot_length_from_millisec(7000)
    assert byron.era_params.era_safe_zone == StandardSafeZone(20)
    assert shelley.era_end == Bound(RelativeTime(Fraction(7200)), 1100, 11, 0)


def test_ledger_config_era_params_round_trip() -> None:
    raw, params = _shape()
    buf = bytearray()
    for p in params:
        ep.encode_era_params_into(buf, p)
    assert bytes([0x88]) + bytes(buf) == raw
    assert params[-1].era_peras_round_length is not None
    assert all(p.era_peras_round_length is None for p in params[:-1])


def test_summarize_of_the_example_shape_gives_the_golden_summary() -> None:
    """``summarize`` of ``cardanoShape`` with the Shelley transition at epoch 10.

    Haskell built the golden with ``reconstructSummary`` from a Byron ledger
    state; with the transition known and no ledger tip past the Byron era,
    ``summarize`` (Summary.hs:400-458) gives the same two eras.
    """
    _, params = _shape()
    s = summarize(None, Shape(tuple(params)), Transitions((10,)))
    assert sm.encode_summary(s) == _golden("Result_HardFork")


def test_queries_on_the_golden_interpreter() -> None:
    """The horizon of the golden summary is the Shelley era's end, slot 1100."""
    interpreter = qry.decode_interpreter(_golden("Result_HardFork"), CARDANO_ERAS)
    assert interpret_query(interpreter, slot_to_epoch(999)) == (9, 99, 1)
    assert interpret_query(interpreter, slot_to_epoch(1000)) == (10, 0, 100)
    assert interpret_query(interpreter, slot_to_epoch(1099)) == (10, 99, 1)
    with pytest.raises(PastHorizonException):
        interpret_query(interpreter, slot_to_epoch(1100))
