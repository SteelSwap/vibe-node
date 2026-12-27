"""M7.4.24 on preview: the ``EpochInfo`` of the preview configuration crosses epochs where Haskell does.

The card asks, for preview, preprod and mainnet, that the tick at an epoch's first slot
crosses exactly where Haskell's epoch number changes, from the configuration files
alone. This is preview's; preprod's is ``test_epoch_info_preprod.py`` and mainnet is a
held row (no Haskell answer for it is on hand).

* The era transitions are those of the HFC telescope Haskell wrote into preview
  snapshot A's ``state`` file (db-analyser 11.2.4, slot 89,735,034): Byron, Shelley,
  Allegra and Mary end at slot 0, Alonzo at epoch 3 (slot 259,200), Babbage at epoch 646
  (slot 55,814,400); Conway is current. They are written below
  (:data:`HASKELL_BOUNDS`) and, where ``VIBE_PREVIEW_SNAPSHOT_A`` and
  ``VIBE_PREVIEW_SNAPSHOT_B`` are set, compared with both snapshots' telescopes.
* ``summaryToEpochInfo (summarize tip shape transitions)`` over
  ``infra/preview-deploy/haskell-preview/config`` (Byron's ``k`` and slot length, the
  Shelley-based eras' epoch size 86,400 and slot length 1 s; ``_boundary.hfc_epoch_info``)
  gives every bound's first slot and epoch back.
* Haskell's epoch number at each of the 51 digested blocks of the frozen preview replay
  (``vectors/block/preview-replay/replay.jsonl``, the e5 oracle's state after every 25th
  block and the first block of epoch 1039) equals the ``EpochInfo``'s epoch of its slot:
  1038 up to slot 89,769,383, 1039 from 89,769,610 (epoch 1039's first block).
* Shelley TICK (``apply_tick_no_events``) with the preview globals keeps epoch 1038 at
  slot 89,769,599 and runs NEWEPOCH into 1039 at 89,769,600, ``epochInfoFirst 1039``.

Haskell: ouroboros-consensus HardFork/History/Summary.hs:400-459 (``summarize``),
HardFork/History/EpochInfo.hs:22-23; cardano-ledger Shelley/Rules/Tick.hs:66-297,
Conway/Rules/NewEpoch.hs (``eNo /= succ (nesEL nes)`` leaves the state alone).
"""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core.base_types import Globals, mk_shelley_globals
from vibe.cardano.ledger.eras.shelley.api.validation import apply_tick_no_events
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json

from ._boundary import base_nes, hfc_epoch_info

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[6]
CONFIG = ROOT / "infra/preview-deploy/haskell-preview/config"
ROWS = ROOT / "tests/conformance/vectors/block/preview-replay/replay.jsonl"
TIP = 89_771_093  # snapshot B's tip: the last block of the frozen replay

#: The ``(slot, epoch)`` of every era's end in Haskell's telescope (``Past`` bounds),
#: then the current (Conway) era's start: preview snapshot A's ``state`` file.
HASKELL_BOUNDS: tuple[tuple[int, int], ...] = (
    (0, 0),  # Byron
    (0, 0),  # Shelley
    (0, 0),  # Allegra
    (0, 0),  # Mary
    (259_200, 3),  # Alonzo
    (55_814_400, 646),  # Babbage; Conway's start
)
#: The epochs the eras after Byron start at (``Transitions``), from those bounds.
TRANSITIONS = tuple(e for _s, e in HASKELL_BOUNDS)


def _epoch_info(transitions: tuple[int, ...] = TRANSITIONS) -> Any:
    return hfc_epoch_info(CONFIG, TIP, transitions)


def _globals(transitions: tuple[int, ...] = TRANSITIONS) -> Globals:
    shelley = shelley_genesis_from_json(a.loads((CONFIG / "shelley-genesis.json").read_bytes()))
    return mk_shelley_globals(shelley, _epoch_info(transitions))


def _haskell_epochs() -> list[tuple[int, int]]:
    rows = [json.loads(line) for line in ROWS.read_text().splitlines() if line.strip()]
    return [(r["slot"], r["epoch"]) for r in rows if "epoch" in r]


def test_the_epoch_info_gives_every_haskell_bound_back() -> None:
    ei = _epoch_info()
    for slot, epoch in HASKELL_BOUNDS:
        assert ei.epoch_info_first(epoch) == slot
        assert ei.epoch_info_epoch(slot) == epoch
    assert ei.epoch_info_size(1038) == 86_400


def test_every_replayed_blocks_epoch_is_haskells() -> None:
    ei = _epoch_info()
    seen = _haskell_epochs()
    assert len(seen) == 51
    assert {e for _s, e in seen} == {1038, 1039}
    for slot, epoch in seen:
        assert ei.epoch_info_epoch(slot) == epoch, slot
    last_1038 = max(s for s, e in seen if e == 1038)
    first_1039 = min(s for s, e in seen if e == 1039)
    assert (last_1038, first_1039) == (89_769_383, 89_769_610)
    assert last_1038 < ei.epoch_info_first(1039) <= first_1039


def test_the_tick_crosses_at_the_first_slot_of_1039() -> None:
    g = _globals()
    first = g.epoch_info.epoch_info_first(1039)
    assert first == 89_769_600
    nes = dataclasses.replace(base_nes(), nes_el=1038)
    assert apply_tick_no_events(g, nes, first - 1).nes_el == 1038
    assert apply_tick_no_events(g, nes, first).nes_el == 1039


def test_a_byron_epoch_misplaces_every_crossing() -> None:
    """The check is sensitive to the one era whose epochs differ: a Byron era of one
    epoch (10k = 4,320 slots, not 0) shifts the later epochs. (The Shelley-based eras
    all have 86,400-slot epochs of 1 s slots, so moving a transition between them is an
    equivalent change.)
    """
    ei = _epoch_info((1, 1, 1, 1, 3, 646))
    assert any(ei.epoch_info_epoch(s) != e for s, e in _haskell_epochs())


def _telescope(env: str) -> tuple[tuple[int, int], ...]:
    from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state

    raw = (Path(os.environ[env]) / "state").read_bytes()
    hfs = decode_ext_ledger_state(raw).ledger_state
    ends = tuple((p.past_end.bound_slot, p.past_end.bound_epoch) for p in hfs.past)
    start = hfs.current.current_start
    assert ends[-1] == (start.bound_slot, start.bound_epoch)
    return ends


@pytest.mark.conformance
@pytest.mark.oracle  # preview snapshots A and B are outside the repository (m7.0.15)
@pytest.mark.parametrize("env", ["VIBE_PREVIEW_SNAPSHOT_A", "VIBE_PREVIEW_SNAPSHOT_B"])
def test_the_bounds_are_haskells_telescope(env: str) -> None:
    if not os.environ.get(env):
        pytest.skip(f"{env} is not set")
    assert _telescope(env) == HASKELL_BOUNDS
