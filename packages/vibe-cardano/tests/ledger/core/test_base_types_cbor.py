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
* ``ouroboros-consensus-cardano`` disk golden ``LedgerState_Conway``, whose
  ``NewEpochState`` holds ``nesBprev``/``nesBcur`` = ``BlocksMade`` singletons
  ``{mkKeyHash 1: 10}`` and ``{mkKeyHash 2: 3}``
  (vendor/cardano-ledger/eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/Examples.hs:215-218;
  NES layout as in Test/Cardano/Ledger/Shelley/Binary/Golden.hs:91-95).
* ``ouroboros-consensus-cardano`` query golden ``Result_Conway_GenesisConfig``,
  written by ``encodeShelleyGenesisNoExtraConfig``; element 4 is
  ``encCBOR sgSecurityParam``, a ``NonZero Word64``
  (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Query/LegacyShelleyGenesis.hs:29-34).

Each field is decoded with our decoder from the golden bytes, and our encoder
must reproduce the golden bytes exactly.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import serialize_encoding
from vibe.cardano.ledger.core.base_types import (
    BlocksMade,
    Nonce,
    NonNegativeInterval,
    NonZero,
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
    r = VersionedDecoder(data, Version(10), offset=start)
    n = r.decode_list_len_or_indef()
    assert n is not None
    spans = []
    for _ in range(n):
        s = r.offset()
        r.skip_term()
        spans.append((s, r.offset()))
    return spans, r.offset()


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


@pytest.mark.parametrize("version", CONWAY_VERSIONS)
def test_blocks_made_golden(version):
    data = _require(CONSENSUS_GOLDEN / "disk" / "LedgerState_Conway")
    # Telescope → current era [Bound, versioned] → [version, ShelleyLedgerState]
    # → [tip, NewEpochState, transition] → NewEpochState [nesEL, nesBprev, nesBcur, ...].
    telescope, _ = _elements(data, 0)
    current, _ = _elements(data, telescope[-1][0])
    versioned, _ = _elements(data, current[1][0])
    shelley_state, _ = _elements(data, versioned[1][0])
    nes, _ = _elements(data, shelley_state[1][0])
    counts = []
    for s, e in nes[1:3]:
        golden = data[s:e]
        bm = BlocksMade.from_cbor(golden, version)
        assert bm.to_cbor(version) == golden
        counts.append(sorted(bm.un_blocks_made.values()))
    assert counts == [[10], [3]]


def test_non_zero_security_param_golden():
    data = _require(
        CONSENSUS_GOLDEN / "QueryVersion3/CardanoNodeToClientVersion19/Result_Conway_GenesisConfig"
    )
    outer, _ = _elements(data, 0)
    genesis, _ = _elements(data, outer[0][0])
    assert len(genesis) == 15
    golden = data[slice(*genesis[4])]
    # Written and read at shelleyProtVer = 2 (LegacyShelleyGenesis.hs:28, 49;
    # cardano-ledger-binary Version.hs:166-167).
    k = NonZero.from_cbor(golden, 2, lambda r: r.decode_word())
    assert k == NonZero(10)
    assert (
        k.to_cbor(lambda w: serialize_encoding(Version(2), lambda e: e.encode_word64(w))) == golden
    )
