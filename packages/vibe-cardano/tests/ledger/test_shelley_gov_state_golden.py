"""``ShelleyGovState`` of the pre-Conway eras against the Haskell golden ledger states.

Each ``LedgerState_<Era>`` golden
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk/)
holds the era's ``ShelleyGovState`` (``[curProposals, futureProposals,
curPParams, prevPParams, futurePParams]``, Shelley/Governance.hs). The
``NewEpochState`` codec keeps it undecoded (route (b), m7.4.3 owns the typed
codec); the era translations type it with
:func:`vibe.cardano.ledger.eras.shelley.governance.decode_shelley_gov_state`.
Its encoding at the era's ``eraProtVerLow`` must give the golden bytes back.

The goldens carry no proposed update, so the ``PParamsUpdate`` codec is only
checked on the empty map here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.ledger.eras.shelley.governance import ERA_GOV, decode_shelley_gov_state
from vibe.cardano.ledger.eras.shelley.ledger_state_codec import UndecodedGovState

ROOT = Path(__file__).resolve().parents[4]
DISK = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
ERAS = ["Shelley", "Allegra", "Mary", "Alonzo", "Babbage"]
PPARAMS = {
    "Shelley": "ShelleyPParams",
    "Allegra": "ShelleyPParams",
    "Mary": "ShelleyPParams",
    "Alonzo": "AlonzoPParams",
    "Babbage": "BabbagePParams",
}


def _raw_gov_state(era: str) -> bytes:
    path = DISK / f"LedgerState_{era}"
    if not path.exists():
        pytest.skip("vendor/ouroboros-consensus not checked out")
    st = sd.decode_disk_ledger_state(path.read_bytes()).current.current_state
    gov = st.shelley_ledger_state.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    assert isinstance(gov, UndecodedGovState)
    return bytes(gov.raw)


@pytest.mark.parametrize("era", ERAS)
def test_gov_state_of_the_golden_round_trips(era: str) -> None:
    raw = _raw_gov_state(era)
    gs = decode_shelley_gov_state(raw, era)
    assert type(gs.sgs_cur_pparams).__name__ == PPARAMS[era]
    assert gs.to_cbor(ERA_GOV[era].low) == raw


@pytest.mark.parametrize("era", ERAS)
def test_gov_state_rejects_trailing_bytes(era: str) -> None:
    raw = _raw_gov_state(era)
    with pytest.raises(Exception):  # noqa: B017, PT011
        decode_shelley_gov_state(raw + b"\x00", era)
