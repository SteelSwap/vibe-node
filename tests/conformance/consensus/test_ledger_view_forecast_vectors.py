"""vibe's ledger-view forecast equals Haskell's ``ledgerViewForecastAt`` on real snapshots.

``tests/conformance/vectors/consensus/ledger-view-forecast/forecast.oracle.jsonl``
holds the ledger oracle's ``ledger_view_forecast`` and ``protocol_ledger_view``
answers (generator: ``python -m vibe.tools.oracle.ledger_view_forecast_vectors``)
for the db-analyser 11.2.4 V2 snapshots of the Conway devnet, written with the
pinned e3 image (infra/ledger-oracle/README.md, "Pinned image"). Without the
vector file every test here skips.

Every row is checked (plan module 3.11, parts a and b):

* ``forecast_at`` and every ``OutsideForecastRange`` (``at``, ``max_for``, ``for``);
* the view at the tip (``currentForecast``);
* the future branch (``futureForecast``, the ledger's TICKF, m7.4.24): the next
  slot, the first slot of the next epoch (TICKF's boundary branch installs the
  mark's pool distribution and rotates the pparams: the ``transitionRules`` of
  ``STS (TICKF era)``, Conway Rules/Tickf.hs:22-66) and the last slot in range;
* ``protocolLedgerView`` of the state ticked by vibe's hard-fork ``applyChainTick``
  (the ledger's TICK, NEWEPOCH at the boundary) to each of Haskell's tick slots,
  within the epoch and across the boundary.

Both run under the HFC-completed ledger config: the era's partial config with
``SL.epochInfo`` replaced by the summary's ``EpochInfo``
(``completeLedgerConfig'``, HardFork/Combinator/Basics.hs:217-225, as the HFC's
``oneForecast`` and ``tickOne`` do, HardFork/Combinator/Ledger.hs:216-238). The
partial config's ``dummyEpochInfo`` cannot run TICKF, so a mutant that forecasts
with it fails the future rows.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, enforce_size
from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.consensus import forecast as fc
from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.combinator import ledger as hfc_ledger
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.hardfork.combinator.basics import complete_ledger_config
from vibe.cardano.consensus.hardfork.history.epoch_info import summary_to_epoch_info
from vibe.cardano.consensus.protocol.praos import PraosLedgerView
from vibe.cardano.consensus.shelley.ledger import ShelleyLedgerConfig, ShelleyLedgerState
from vibe.cardano.ledger.core.state_codec import enc_pool_distr
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.tools.oracle.ledger import PINNED_IMAGES
from vibe.tools.oracle.ledger_view_forecast_vectors import META, OUT, VECTORS

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

ROWS: list[dict[str, Any]] = [json.loads(line) for line in OUT.read_text().splitlines()]
CONWAY = 6
EPOCH_LENGTH = 500  # the devnet's shelley-genesis epochLength


def test_meta_records_a_pinned_image() -> None:
    """The frozen answers name the pinned image that wrote them (README, "Pinned image")."""
    meta = json.loads(META.read_text())
    pins = {d for p in PINNED_IMAGES for d in (p.manifest_digest, p.config_digest)}
    assert meta["oracle"]["image_id"] in pins
    assert meta["oracle"]["target"] == "cardano-node 11.2.4"
    assert meta["oracle"]["ops"] == ["ledger_view_forecast", "protocol_ledger_view"]
    assert meta["cases"] == len(ROWS)


def _hfc_ledger(row: dict[str, Any]) -> Any:
    """The snapshot's hard-fork ``LedgerState`` (the telescope)."""
    d = VersionedDecoder((VECTORS / row["snapshot"] / "state").read_bytes(), 2)
    enforce_size(d, "snapshot", 2)
    assert d.decode_word8() == 1
    enforce_size(d, "ExtLedgerState", 3)
    return sd.decode_disk_ledger_state_from(d)


def _ledger(row: dict[str, Any]) -> ShelleyLedgerState:
    """The current (Conway) era's ``ShelleyLedgerState`` of the snapshot."""
    ledger = _hfc_ledger(row)
    assert ledger.era == CONWAY
    return ledger.current.current_state


def _cardano_config(row: dict[str, Any]) -> Any:
    """The Cardano ``HardForkLedgerConfig`` of the row's devnet."""
    path = VECTORS / row["env"] / "env/configuration.yaml"
    npc = build_node_configuration(["run", "--config", str(path)]).protocol_config
    return cardano_ledger_config(read_cardano_protocol_params(npc))


def _partial_config(row: dict[str, Any]) -> ShelleyLedgerConfig:
    """The Conway era's partial config: its ``Globals`` hold ``dummyEpochInfo``."""
    return _cardano_config(row).per_era[CONWAY].shelley_ledger_config


def _config(row: dict[str, Any]) -> ShelleyLedgerConfig:
    """The Conway config completed with the snapshot's summary ``EpochInfo``
    (``completeLedgerConfig' (epochInfoLedger cfg st)``, Basics.hs:217-225).
    """
    cfg = _cardano_config(row)
    ei = summary_to_epoch_info(hfc_ledger.hard_fork_summary(cfg, _hfc_ledger(row)))
    return complete_ledger_config(cfg.per_era[CONWAY], ei)


def _view_json(view: PraosLedgerView) -> dict[str, Any]:
    e = Encoder(Version(9))
    enc_pool_distr(e, view.plv_pool_distr)
    pv = view.plv_protocol_version
    return {
        "era": "conway",
        "protocol": "praos",
        "pool_distr_cbor": e.result().hex(),
        "max_header_size": view.plv_max_header_size,
        "max_body_size": view.plv_max_body_size,
        "protocol_version": [int(pv.major), pv.minor],
    }


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r["name"])
def test_forecast_matches_haskell(row: dict[str, Any]) -> None:
    """Every ``forecastFor`` slot: the tip, the future branch (TICKF, across the
    boundary too) and the slots past ``maxFor``.
    """
    st = _ledger(row)
    f = fc.ledger_view_forecast_at(_config(row), st)
    assert (None if f.forecast_at is ORIGIN else f.forecast_at) == row["forecast_at"]
    boundary = (row["tip"] // EPOCH_LENGTH + 1) * EPOCH_LENGTH
    kinds = set()
    for v in row["views"]:
        slot = v["slot"]
        if not v["ok"]:
            with pytest.raises(fc.OutsideForecastRange) as e:
                f.forecast_for(slot)
            out = v["outside"]
            at = ORIGIN if out["at"] is None else out["at"]
            assert e.value == fc.OutsideForecastRange(at, out["max_for"], out["for"])
            kinds.add("outside")
            continue
        ours = _view_json(f.forecast_for(slot))
        assert ours == {k: v[k] for k in ours}, slot
        if slot == row["forecast_at"]:
            kinds.add("tip")
        else:
            kinds.add("future" if slot < boundary else "future-next-epoch")
    assert kinds == {"tip", "future", "future-next-epoch", "outside"}


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r["name"])
def test_the_boundary_row_needs_ticks_boundary_branch(row: dict[str, Any]) -> None:
    """Mutation checks for the future rows.

    The first slot of the next epoch has a pool distribution other than the tip's
    (so a forecast that skipped TICKF's boundary branch fails it), and the partial
    config's ``dummyEpochInfo`` cannot run TICKF at all (so the completed config is
    what makes the future rows pass).
    """
    boundary = (row["tip"] // EPOCH_LENGTH + 1) * EPOCH_LENGTH
    (tip,) = [v for v in row["views"] if v["slot"] == row["forecast_at"]]
    (nxt,) = [v for v in row["views"] if v["slot"] == boundary]
    assert nxt["ok"] and nxt["pool_distr_cbor"] != tip["pool_distr_cbor"]
    st = _ledger(row)
    with pytest.raises(RuntimeError, match="dummyEpochInfo used"):
        fc.ledger_view_forecast_at(_partial_config(row), st).forecast_for(boundary)


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r["name"])
def test_protocol_ledger_view_matches_haskell(row: dict[str, Any]) -> None:
    """``protocolLedgerView`` of the snapshot ticked to each of Haskell's tick slots.

    The tick is vibe's hard-fork ``applyChainTickLedgerResult`` (``extendToSlot``,
    then the era's TICK, NEWEPOCH at the boundary; HardFork/Combinator/Ledger.hs:168-238)
    and the view the hard-fork ``protocolLedgerView`` (Ledger.hs:448-473), as the
    oracle's ``tick`` and ``protocol_ledger_view`` ops do.
    """
    cfg = _cardano_config(row)
    st = _hfc_ledger(row)
    epoch = row["tip"] // EPOCH_LENGTH
    epochs = {p["slot"] // EPOCH_LENGTH for p in row["protocol_ledger_views"]}
    assert epochs == {epoch, epoch + 1}, "a within-epoch and a cross-boundary tick"
    for p in row["protocol_ledger_views"]:
        ticked = hfc_ledger.apply_chain_tick(None, cfg, p["slot"], st).lr_result
        view = hfc_ledger.protocol_ledger_view(cfg, ticked)
        ours = _view_json(view.per_era.current.current_state)
        assert ours == {k: p[k] for k in ours}, p["slot"]
