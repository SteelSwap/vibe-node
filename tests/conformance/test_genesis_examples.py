"""The typed genesis decoders against Haskell's own genesis test examples (m7.4.18).

``tests/conformance/genesis_examples.py`` ports the three examples the
cardano-ledger test suite compares its genesis files with. The Shelley and
Alonzo ones also run in the golden corpus (``golden_adapters/genesis.py``);
the Conway file is not in the corpus, so ``goldenConwayGenesisJSON``
(vendor/cardano-ledger/eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/GenesisSpec.hs:33-41)
runs here.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from genesis_examples import (
    example_shelley_genesis,
    expected_alonzo_genesis,
    expected_conway_genesis,
    genesis_eq,
    list_map_eq,
)

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.eras.alonzo.genesis import alonzo_genesis_from_json
from vibe.cardano.ledger.eras.conway.genesis import conway_genesis_from_json
from vibe.cardano.ledger.eras.conway.tx_cert import DelegVote, DRepAlwaysAbstain
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "vendor/cardano-ledger"
CASES = {
    "shelley": (
        "eras/shelley/test-suite/test/Golden/ShelleyGenesis",
        shelley_genesis_from_json,
        example_shelley_genesis,
    ),
    "alonzo": (
        "eras/alonzo/test-suite/golden/mainnet-alonzo-genesis.json",
        alonzo_genesis_from_json,
        expected_alonzo_genesis,
    ),
    "conway": (
        "eras/conway/impl/test/data/conway-genesis.json",
        conway_genesis_from_json,
        expected_conway_genesis,
    ),
}


def _decode(era: str) -> object:
    path, decode, _ = CASES[era]
    file = LEDGER / path
    if not file.exists():
        pytest.skip(f"vendor/cardano-ledger not checked out ({path})")
    return a.decode_strict(file.read_bytes(), decode)


@pytest.mark.parametrize("era", sorted(CASES))
def test_decoded_genesis_equals_the_haskell_example(era: str) -> None:
    assert genesis_eq(_decode(era), CASES[era][2]())


@pytest.mark.parametrize("era", sorted(CASES))
def test_a_changed_example_is_detected(era: str) -> None:
    """The comparison is not vacuous: changing any one top-level field breaks it."""
    value = _decode(era)
    example = CASES[era][2]()
    changed = 0
    for f in dataclasses.fields(example):
        v = getattr(example, f.name)
        w = _changed(v)
        if w is None:
            continue
        assert not genesis_eq(value, dataclasses.replace(example, **{f.name: w})), f.name
        changed += 1
    assert changed >= 3


def _changed(v: object) -> object | None:
    """``v`` with one leaf changed (an int, a Coin, a list's last pair), or ``None``."""
    if isinstance(v, int) and not isinstance(v, bool):
        return v + 1
    if isinstance(v, Coin):
        return Coin(v.un_coin + 1)
    if isinstance(v, tuple) and v:
        return v[:-1]
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        for f in dataclasses.fields(v):
            w = _changed(getattr(v, f.name))
            if w is not None:
                return dataclasses.replace(v, **{f.name: w})
    return None


def test_list_map_eq_is_order_insensitive() -> None:
    """``Eq (ListMap k v)`` sorts both sides (vendor/cardano-ledger/libs/cardano-data/src/Data/ListMap.hs:63-64)."""
    x = ((1, "a"), (2, "b"))
    assert list_map_eq(x, x[::-1])
    assert not list_map_eq(x, ((1, "a"),))
    assert not list_map_eq(x, ((1, "a"), (1, "a")))


def test_conway_delegs_are_typed() -> None:
    """The ``delegs`` values are ``Delegatee``s (TxCert.hs:401-409), not raw JSON."""
    cg = _decode("conway")
    assert any(d == DelegVote(DRepAlwaysAbstain()) for _, d in cg.cg_delegs)  # type: ignore[attr-defined]
