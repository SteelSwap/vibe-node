"""M7.4.24 on preprod: the ``EpochInfo`` of the preprod configuration crosses epochs where Haskell does.

The card asks, for preview, preprod and mainnet, that the tick at an epoch's first slot
crosses exactly where Haskell's epoch number changes, from the configuration files
alone. Preview's is ``test_epoch_info_preview.py``; this is preprod's (mainnet is a held
row: no Haskell mainnet ledger state is on hand).

* Haskell's answer is the HFC telescope and ``nesEL`` of a ledger snapshot that
  cardano-node 11.2.4 wrote during a preprod sync from genesis (slot 79,315,141, block
  3,018,265, Conway), frozen in ``vectors/ledger/epoch-info-preprod/telescope.json``
  (provenance and the input SHA-256s in ``telescope.meta.json``): every era's start and
  end bound (time, slot, epoch) and the snapshot's epoch, 187. Byron ends at epoch 4
  (slot 86,400), Shelley at 5, Allegra at 6, Mary at 7, Alonzo at 12, Babbage at 163
  (slot 68,774,400); Conway is current. Where ``VIBE_PREPROD_SNAPSHOT`` names that
  snapshot, :func:`test_the_vector_is_the_snapshots` decodes its ``state`` again and
  recomputes the vector.
* ``summarize tip shape transitions`` over the published preprod configuration
  (``tests/conformance/vectors/node/configs/preprod``: Byron's ``k`` = 2160 and 20 s
  slots, epochs of 21,600 slots; the Shelley-based eras' 432,000 slots of 1 s) with the
  telescope's transition epochs gives every bound back, time included; its
  ``EpochInfo`` gives Haskell's epoch at the first and last slot of every era, one slot
  either side of each bound, and the snapshot slot; and Shelley TICK
  (``apply_tick_no_events``) keeps epoch ``e - 1`` at ``epochInfoFirst e - 1`` and runs
  NEWEPOCH into ``e`` at ``epochInfoFirst e``, for every era's first epoch and for the
  snapshot's epoch.
* Mutants that must fail: Babbage ending one epoch late (only the bounds show it: Babbage
  and Conway epochs are the same length), Shelley starting one epoch late, and Byron
  given Shelley's epoch length.

The protocol magic (1) is not in a ledger state: it is the network the run synced, and
the vector's value is checked against the committed configuration's ``protocolMagic``
and ``networkMagic``.

Haskell: ouroboros-consensus HardFork/History/Summary.hs:400-459 (``summarize``),
HardFork/History/EpochInfo.hs:22-23, HardFork/Combinator/State/Types.hs (``Past``,
``Current``); cardano-ledger Shelley/Rules/Tick.hs:66-297, Conway/Rules/NewEpoch.hs
(``eNo /= succ (nesEL nes)`` leaves the state alone).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.history.epoch_info import summary_to_epoch_info
from vibe.cardano.consensus.shelley.ledger import shelley_era_params
from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core.base_types import Globals, mk_shelley_globals
from vibe.cardano.ledger.eras.shelley.api.validation import apply_tick_no_events
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json

from ._boundary import (
    PREPROD,
    PREPROD_TELESCOPE,
    base_nes,
    hfc_era_params,
    hfc_summary,
    preprod_telescope,
    preprod_transitions,
)

pytestmark = pytest.mark.unit

ERAS = ("Byron", "Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway")
META = PREPROD_TELESCOPE.with_name("telescope.meta.json")
ENV = "VIBE_PREPROD_SNAPSHOT"


def _bound(b: Any) -> dict[str, int]:
    seconds = Fraction(b.bound_time.seconds)
    assert seconds.denominator == 1, b
    return {"slot": b.bound_slot, "epoch": b.bound_epoch, "time_s": int(seconds)}


def telescope_vector(raw_state: bytes) -> dict[str, Any]:
    """What ``telescope.json`` freezes, from a snapshot's ``state`` file: the
    ``HardForkState`` telescope's bounds (``Past`` start and end, ``Current`` start), the
    header tip and the current era's ``nesEL``. (The network and its protocol magic are
    not in it.)
    """
    from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state

    ext = decode_ext_ledger_state(raw_state)
    hfs = ext.ledger_state
    assert len(hfs.past) == len(ERAS) - 1
    eras = [
        {"era": name, "start": _bound(p.past_start), "end": _bound(p.past_end)}
        for name, p in zip(ERAS, hfs.past, strict=False)
    ]
    eras.append({"era": ERAS[-1], "start": _bound(hfs.current.current_start), "end": None})
    tip = ext.header_state.header_state_tip
    return {
        "tip": {
            "slot": tip.ann_tip_slot_no,
            "block_no": tip.ann_tip_block_no,
            "hash": bytes(tip.ann_tip_info.tip_info).hex(),
        },
        "epoch": hfs.current.current_state.shelley_ledger_state.nes_el,
        "eras": eras,
    }


def _tip() -> int:
    return preprod_telescope()["tip"]["slot"]


def _check_slots() -> list[tuple[int, int]]:
    """``(slot, Haskell's epoch)``: each era's first and last slot, one either side of
    every bound, and the snapshot slot.
    """
    tel = preprod_telescope()
    out: list[tuple[int, int]] = []
    for era in tel["eras"]:
        start, end = era["start"], era["end"]
        out.append((start["slot"], start["epoch"]))
        if start["slot"] > 0:
            out.append((start["slot"] - 1, start["epoch"] - 1))
        if end is not None:
            out += [(end["slot"] - 1, end["epoch"] - 1), (end["slot"], end["epoch"])]
            if end["slot"] + 1 < tel["tip"]["slot"]:
                out.append((end["slot"] + 1, end["epoch"]))
    out.append((tel["tip"]["slot"], tel["epoch"]))
    return out


def _disagreements(summary: Any) -> dict[str, list[Any]]:
    """Where a ``Summary`` disagrees with Haskell's telescope: its bounds, and the epoch
    of each :func:`_check_slots` slot.
    """
    tel = preprod_telescope()
    bounds = []
    for i, era in enumerate(tel["eras"]):
        got = summary.eras[i]
        if _bound(got.era_start) != era["start"]:
            bounds.append((era["era"], "start", _bound(got.era_start)))
        if era["end"] is not None and _bound(got.era_end) != era["end"]:
            bounds.append((era["era"], "end", _bound(got.era_end)))
    ei = summary_to_epoch_info(summary)
    epochs = [(s, e, ei.epoch_info_epoch(s)) for s, e in _check_slots()]
    return {"bounds": bounds, "epochs": [x for x in epochs if x[1] != x[2]]}


def _summary(transitions: tuple[int, ...] | None = None, eras: Any = None) -> Any:
    t = preprod_transitions() if transitions is None else transitions
    return hfc_summary(PREPROD, _tip(), t, eras=eras)


def _globals() -> Globals:
    shelley = shelley_genesis_from_json(a.loads((PREPROD / "shelley-genesis.json").read_bytes()))
    return mk_shelley_globals(shelley, summary_to_epoch_info(_summary()))


def test_the_frozen_telescope_is_a_chain_of_seven_eras() -> None:
    tel = preprod_telescope()
    assert [e["era"] for e in tel["eras"]] == list(ERAS)
    assert tel["eras"][0]["start"] == {"slot": 0, "epoch": 0, "time_s": 0}
    for prev, nxt in zip(tel["eras"], tel["eras"][1:], strict=False):
        assert prev["end"] == nxt["start"]
    assert preprod_transitions() == (4, 5, 6, 7, 12, 163)
    assert (tel["tip"]["slot"], tel["epoch"]) == (79_315_141, 187)


def test_the_config_is_the_networks() -> None:
    byron = json.loads((PREPROD / "byron-genesis.json").read_text())
    shelley = json.loads((PREPROD / "shelley-genesis.json").read_text())
    magic = preprod_telescope()["protocol_magic"]
    assert byron["protocolConsts"]["protocolMagic"] == magic
    assert shelley["networkMagic"] == magic


def test_the_summary_gives_haskells_telescope_and_epochs_back() -> None:
    summary = _summary()
    assert _disagreements(summary) == {"bounds": [], "epochs": []}
    conway_end = summary.eras[-1].era_end
    assert conway_end is not None and conway_end.bound_slot > _tip()  # the horizon


def test_epoch_sizes_and_times_are_haskells() -> None:
    """Each era's epoch size is its bounds' slots over epochs, and every bound's slot
    has its time.
    """
    ei = summary_to_epoch_info(_summary())
    for era in preprod_telescope()["eras"]:
        start, end = era["start"], era["end"]
        assert ei.epoch_info_first(start["epoch"]) == start["slot"]
        rel = ei.epoch_info_slot_to_relative_time(start["slot"])
        assert Fraction(rel.seconds) == start["time_s"]
        if end is not None:
            size = (end["slot"] - start["slot"]) // (end["epoch"] - start["epoch"])
            assert ei.epoch_info_size(start["epoch"]) == size
            assert ei.epoch_info_size(end["epoch"] - 1) == size
    assert ei.epoch_info_size(0) == 21_600
    assert ei.epoch_info_size(187) == 432_000


@pytest.mark.parametrize(
    "epoch",
    [
        *(e["start"]["epoch"] for e in preprod_telescope()["eras"][1:]),
        preprod_telescope()["epoch"],
    ],
)
def test_the_tick_crosses_where_haskells_epoch_changes(epoch: int) -> None:
    """TICK from ``nesEL = e - 1`` keeps it up to the slot before ``epochInfoFirst e``
    and runs NEWEPOCH into ``e`` there: each era's first epoch (Haskell's bound) and
    the snapshot's epoch (Haskell's ``nesEL`` 187 at the snapshot slot).
    """
    g = _globals()
    tel = preprod_telescope()
    first = g.epoch_info.epoch_info_first(epoch)
    starts = {e["start"]["epoch"]: e["start"]["slot"] for e in tel["eras"]}
    if epoch in starts:
        assert first == starts[epoch]
    else:
        assert first <= tel["tip"]["slot"] < g.epoch_info.epoch_info_first(epoch + 1)
    nes = dataclasses.replace(base_nes(), nes_el=epoch - 1)
    assert apply_tick_no_events(g, nes, first - 1).nes_el == epoch - 1
    assert apply_tick_no_events(g, nes, first).nes_el == epoch


def test_the_tick_at_the_snapshot_slot_is_in_haskells_epoch() -> None:
    g = _globals()
    tel = preprod_telescope()
    nes = dataclasses.replace(base_nes(), nes_el=tel["epoch"])
    assert apply_tick_no_events(g, nes, tel["tip"]["slot"]).nes_el == tel["epoch"]


# -- mutants ---------------------------------------------------------------------------


def test_babbage_one_epoch_longer_misplaces_the_conway_bound() -> None:
    """Babbage and Conway epochs are both 432,000 slots, so the epoch numbers agree; the
    bounds do not.
    """
    out = _disagreements(_summary((4, 5, 6, 7, 12, 164)))
    assert out["epochs"] == []
    assert [(era, side) for era, side, _b in out["bounds"]] == [
        ("Babbage", "end"),
        ("Conway", "start"),
    ]


def test_shelley_one_epoch_later_misplaces_the_epochs() -> None:
    out = _disagreements(_summary((5, 5, 6, 7, 12, 163)))
    assert out["bounds"] and out["epochs"]


def test_byron_with_shelleys_epoch_length_misplaces_the_epochs() -> None:
    shelley = shelley_genesis_from_json(a.loads((PREPROD / "shelley-genesis.json").read_bytes()))
    eras = (shelley_era_params(shelley, 1), *hfc_era_params(PREPROD)[1:])
    out = _disagreements(_summary(eras=eras))
    assert out["bounds"] and out["epochs"]


# -- the frozen vector against the snapshot --------------------------------------------


@pytest.mark.conformance
@pytest.mark.oracle  # the preprod ledger snapshot is outside the repository (m7.0.15)
def test_the_vector_is_the_snapshots() -> None:
    """Decode the snapshot's ``state`` and recompute the vector (inputs by SHA-256)."""
    if not os.environ.get(ENV):
        pytest.skip(f"{ENV} is not set")
    snap = Path(os.environ[ENV])
    meta = json.loads(META.read_text())
    raw = (snap / "state").read_bytes()
    assert (
        hashlib.sha256((snap / "meta").read_bytes()).hexdigest() == meta["inputs_sha256"]["meta"]
    )
    assert hashlib.sha256(raw).hexdigest() == meta["inputs_sha256"]["state"]
    frozen = {
        k: v for k, v in preprod_telescope().items() if k not in ("network", "protocol_magic")
    }
    assert telescope_vector(raw) == frozen
