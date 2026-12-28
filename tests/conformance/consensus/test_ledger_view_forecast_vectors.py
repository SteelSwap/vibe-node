"""vibe's ledger-view forecast equals Haskell's ``ledgerViewForecastAt`` on real snapshots.

``tests/conformance/vectors/consensus/ledger-view-forecast/forecast.oracle.jsonl``
holds the ledger oracle's ``ledger_view_forecast`` and ``protocol_ledger_view``
answers (generator: ``python -m vibe.tools.oracle.ledger_view_forecast_vectors``)
for the db-analyser 11.2.4 V2 snapshots of the Conway devnet, written with the
pinned e3 image (infra/ledger-oracle/README.md, "Pinned image"). Without the
vector file every test here skips.

Checked by plan module 3.11a: ``forecast_at``; every ``OutsideForecastRange``
(``at``, ``max_for``, ``for``); the view at the tip; ``protocolLedgerView`` of
Haskell's within-epoch ticks. Rows that need the ledger's TICKF (the future
branch of the forecast, and a tick across the epoch boundary) are plan module
3.11b's and skip with that reason.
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
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.protocol.praos import PraosLedgerView
from vibe.cardano.consensus.shelley.ledger import (
    ShelleyLedgerConfig,
    ShelleyLedgerState,
    TickedShelleyLedgerState,
)
from vibe.cardano.ledger.core.state_codec import enc_pool_distr
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.tools.oracle.ledger import PINNED_IMAGES
from vibe.tools.oracle.ledger_view_forecast_vectors import META, OUT, VECTORS

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

PENDING = (
    "ledger-view-forecast vectors not frozen: run "
    "python -m vibe.tools.oracle.ledger_view_forecast_vectors with the pinned e3 image"
)
ROWS: list[dict[str, Any]] = (
    [json.loads(line) for line in OUT.read_text().splitlines()] if OUT.exists() else []
)
CONWAY = 6
EPOCH_LENGTH = 500  # the devnet's shelley-genesis epochLength


def test_meta_records_a_pinned_image() -> None:
    """The frozen answers name the pinned image that wrote them (README, "Pinned image")."""
    if not META.exists():
        pytest.skip(PENDING)
    meta = json.loads(META.read_text())
    pins = {d for p in PINNED_IMAGES for d in (p.manifest_digest, p.config_digest)}
    assert meta["oracle"]["image_id"] in pins
    assert meta["oracle"]["target"] == "cardano-node 11.2.4"
    assert meta["oracle"]["ops"] == ["ledger_view_forecast", "protocol_ledger_view"]
    assert meta["cases"] == len(ROWS)


def _rows() -> list[Any]:
    return ROWS or [pytest.param(None, marks=pytest.mark.skip(reason=PENDING))]


def _ledger(row: dict[str, Any]) -> ShelleyLedgerState:
    d = VersionedDecoder((VECTORS / row["snapshot"] / "state").read_bytes(), 2)
    enforce_size(d, "snapshot", 2)
    assert d.decode_word8() == 1
    enforce_size(d, "ExtLedgerState", 3)
    ledger = sd.decode_disk_ledger_state_from(d)
    return ledger.current.current_state


def _config(row: dict[str, Any]) -> ShelleyLedgerConfig:
    path = VECTORS / row["env"] / "env/configuration.yaml"
    npc = build_node_configuration(["run", "--config", str(path)]).protocol_config
    return (
        cardano_ledger_config(read_cardano_protocol_params(npc))
        .per_era[CONWAY]
        .shelley_ledger_config
    )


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


@pytest.mark.parametrize("row", _rows(), ids=lambda r: r["name"] if r else "pending")
def test_forecast_matches_haskell(row: dict[str, Any]) -> None:
    st = _ledger(row)
    f = fc.ledger_view_forecast_at(_config(row), st)
    assert (None if f.forecast_at is ORIGIN else f.forecast_at) == row["forecast_at"]
    checked = 0
    for v in row["views"]:
        slot = v["slot"]
        if not v["ok"]:
            with pytest.raises(fc.OutsideForecastRange) as e:
                f.forecast_for(slot)
            out = v["outside"]
            at = ORIGIN if out["at"] is None else out["at"]
            assert e.value == fc.OutsideForecastRange(at, out["max_for"], out["for"])
        elif slot == row["forecast_at"]:
            ours = _view_json(f.forecast_for(slot))
            assert ours == {k: v[k] for k in ours}
        else:
            continue  # the future branch (TICKF): plan module 3.11b
        checked += 1
    assert checked >= 1


@pytest.mark.parametrize("row", _rows(), ids=lambda r: r["name"] if r else "pending")
def test_protocol_ledger_view_matches_haskell(row: dict[str, Any]) -> None:
    st = _ledger(row)
    cfg = _config(row)
    epoch = row["tip"] // EPOCH_LENGTH
    within = [p for p in row["protocol_ledger_views"] if p["slot"] // EPOCH_LENGTH == epoch]
    assert within, "no within-epoch tick in the row"
    for p in within:
        # Within the epoch TICK leaves nesPd and the pparams alone (no NEWEPOCH); the
        # tick across the boundary needs the ledger's TICK (plan modules 3.13, 3.11b).
        ticked = TickedShelleyLedgerState(
            st.shelley_ledger_tip, st.shelley_ledger_transition, st.shelley_ledger_state
        )
        ours = _view_json(fc.protocol_ledger_view(cfg, ticked))
        assert ours == {k: p[k] for k in ours}
