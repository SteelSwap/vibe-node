"""Byte-exact CBOR goldens for the ledger base types and Coin.

Every expected byte string comes from a golden file the Haskell repositories
ship at the 11.2.4 pins (vendor/), produced by the Haskell encoders:

* ``cardano-ledger-api`` Conway state-query goldens
  (vendor/cardano-ledger/libs/cardano-ledger-api/golden/conway/cbor/queryCurrentPParams.cbor,
  written by Test.Cardano.Ledger.Api.State.QuerySpec:126 from
  ``queryCurrentPParamsExamples = [def, examplePParams]``,
  vendor/cardano-ledger/libs/cardano-ledger-api/testlib/Test/Cardano/Ledger/Api/State/Query/Examples.hs:140-141).
  Each ``PParams`` is the 31-element array of ``eraPParams``
  (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/PParams.hs:863-895;
  vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core/PParams.hs:204-207).
* ``ouroboros-consensus-cardano`` disk goldens ``ChainDepState_{Babbage,Conway}``
  holding a ``PraosState`` whose six ``Nonce`` fields are at positions 2-7
  (vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos.hs:270-300).

Each field is decoded with our decoder from the golden bytes, and our encoder
must reproduce the golden bytes exactly.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from vibe.cardano.ledger.core._cbor import Reader
from vibe.cardano.ledger.core.base_types import (
    Nonce,
    NonNegativeInterval,
    ProtVer,
    UnitInterval,
)
from vibe.cardano.ledger.core.coin import CoinPerByte, CompactCoin

pytestmark = pytest.mark.golden

REPO = Path(__file__).resolve().parents[5]
LEDGER_API_GOLDEN = REPO / "vendor/cardano-ledger/libs/cardano-ledger-api/golden/conway/cbor"
CONSENSUS_GOLDEN = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"

# Conway decoders run at the era's protocol versions; these goldens decode the
# same at 9, 10 and 11 (no version switch below 12 touches these types).
CONWAY_VERSIONS = (9, 10, 11)


def _require(path: Path) -> bytes:
    if not path.exists():
        pytest.skip(f"vendored golden missing (submodule not initialised): {path.name}")
    return path.read_bytes()


def _elements(data: bytes, start: int) -> tuple[list[tuple[int, int]], int]:
    """Byte ranges of the elements of the definite array that starts at ``start``."""
    r = Reader(data, 10)
    r.pos = start
    n = r.decode_list_len_or_indef()
    assert n is not None
    spans = []
    for _ in range(n):
        s = r.pos
        r.skip()
        spans.append((s, r.pos))
    return spans, r.pos


# eraPParams order (Conway/PParams.hs:863-895) → the base type each field uses.
# Fields whose types other modules own (EpochInterval, CostModels, Prices,
# ExUnits, voting thresholds, plain Word16/32) are skipped here; thresholds are
# checked element by element below.
_PPARAM_FIELDS = {
    0: CoinPerByte,  # ppTxFeePerByte
    1: CompactCoin,  # ppTxFeeFixed
    5: CompactCoin,  # ppKeyDeposit
    6: CompactCoin,  # ppPoolDeposit
    9: NonNegativeInterval,  # ppA0
    10: UnitInterval,  # ppRho
    11: UnitInterval,  # ppTau
    12: ProtVer,  # ppProtocolVersion
    13: CompactCoin,  # ppMinPoolCost
    14: CoinPerByte,  # ppCoinsPerUTxOByte
    27: CompactCoin,  # ppGovActionDeposit
    28: CompactCoin,  # ppDRepDeposit
    30: NonNegativeInterval,  # ppMinFeeRefScriptCostPerByte
}
_THRESHOLDS = {22: 5, 23: 10}  # PoolVotingThresholds, DRepVotingThresholds: UnitIntervals


def _pparams_cases():
    data = (LEDGER_API_GOLDEN / "queryCurrentPParams.cbor").read_bytes()
    examples, _ = _elements(data, 0)
    cases = []
    for ex_ix, (ex_start, _) in enumerate(examples):
        fields, _ = _elements(data, ex_start)
        assert len(fields) == 31
        for ix, cls in _PPARAM_FIELDS.items():
            s, e = fields[ix]
            cases.append(
                pytest.param(cls, data[s:e], id=f"example{ex_ix}-field{ix}-{cls.__name__}")
            )
        for ix, count in _THRESHOLDS.items():
            elems, _ = _elements(data, fields[ix][0])
            assert len(elems) == count
            for k, (s, e) in enumerate(elems):
                cases.append(
                    pytest.param(UnitInterval, data[s:e], id=f"example{ex_ix}-field{ix}.{k}")
                )
        # Prices = [prMem, prSteps], both NonNegativeInterval
        # (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/ExUnits.hs:162-172).
        elems, _ = _elements(data, fields[16][0])
        for k, (s, e) in enumerate(elems):
            cases.append(
                pytest.param(NonNegativeInterval, data[s:e], id=f"example{ex_ix}-prices.{k}")
            )
    return cases


_PP_PATH = LEDGER_API_GOLDEN / "queryCurrentPParams.cbor"


@pytest.mark.skipif(not _PP_PATH.exists(), reason="vendor/cardano-ledger not initialised")
@pytest.mark.parametrize(("cls", "golden"), _pparams_cases() if _PP_PATH.exists() else [])
@pytest.mark.parametrize("version", CONWAY_VERSIONS)
def test_pparams_field_golden(cls, golden, version):
    value = cls.from_cbor(golden, version)
    assert value.to_cbor() == golden


def test_pparams_golden_has_nontrivial_values():
    """Guard: the golden exercises non-zero rationals, coins and both PV fields."""
    data = _require(_PP_PATH)
    examples, _ = _elements(data, 0)
    fields, _ = _elements(data, examples[1][0])
    rho = UnitInterval.from_cbor(data[slice(*fields[10])], 10)
    assert rho.unbound_rational() != 0
    assert ProtVer.from_cbor(data[slice(*fields[12])], 10).major >= 9
    assert CompactCoin.from_cbor(data[slice(*fields[5])], 10).un_compact_coin > 0


@pytest.mark.parametrize("era", ["Babbage", "Conway"])
def test_praos_state_nonces_golden(era):
    data = _require(CONSENSUS_GOLDEN / "disk" / f"ChainDepState_{era}")
    telescope, end = _elements(data, 0)
    assert end == len(data)
    # Current era: [Bound, versioned [0, PraosState]].
    current, _ = _elements(data, telescope[-1][0])
    versioned, _ = _elements(data, current[1][0])
    praos_state, _ = _elements(data, versioned[1][0])
    assert len(praos_state) == 8
    kinds = set()
    for s, e in praos_state[2:8]:
        golden = data[s:e]
        nonce = Nonce.from_cbor(golden, 10)
        kinds.add(nonce.is_neutral)
        assert nonce.to_cbor() == golden
    assert kinds == {True, False}, "golden should cover both Nonce constructors"
