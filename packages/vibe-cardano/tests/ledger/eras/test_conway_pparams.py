"""``PParams ConwayEra`` / ``PParamsUpdate ConwayEra`` against Haskell goldens and test cases.

Every expected value comes from Haskell (vendor/ at the 11.2.4 pins):

* ``cardano-ledger-api`` state-query goldens, written by
  ``eraLedgerStateQueryGoldenSpec`` (CBOR at ``eraProtVerHigh`` = 11, JSON via
  ``encodePretty``;
  vendor/cardano-ledger/libs/cardano-ledger-api/test/Test/Cardano/Ledger/Api/State/QuerySpec.hs:96-101,
  126-131) from ``queryCurrentPParamsExamples = [def, examplePParams]`` and
  ``queryFuturePParamsExamples``
  (vendor/cardano-ledger/libs/cardano-ledger-api/testlib/Test/Cardano/Ledger/Api/State/Query/Examples.hs:140-141).
* The Conway golden ``tx.cbor`` (``exampleTx`` at ``eraProtVerLow`` = 9), whose
  ``ParameterChange`` proposal carries ``examplePParamsUpdate`` with every
  updatable field set.
* The Conway JSON goldens of Haskell's ``GoldenSpec``
  (vendor/cardano-ledger/libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Core/JSON.hs):
  ``pparams.json`` is only decoded (``goldenJsonPParamsSpec``, :70-76);
  ``pparams-update.json`` is Haskell's own output, compared text for text
  (``goldenJsonPParamsUpdateSpec``, :78-87: ``encodePretty`` of ``runGen 100 100
  arbitrary``, so its object keys are sorted).
* The GOV-rule "PPU needs to be wellformed" cases
  (vendor/cardano-ledger/eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/GovSpec.hs:182-236)
  and the version-gated clauses of ``ppuWellFormed``
  (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/PParams.hs:950-954).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import DecoderError, Version, decode_full_decoder
from vibe.cardano.binary.encoder import serialize_encoding
from vibe.cardano.ledger.core import _aeson
from vibe.cardano.ledger.core.base_types import EpochInterval, ProtVer, UnitInterval
from vibe.cardano.ledger.core.coin import CoinPerByte, CompactCoin
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits
from vibe.cardano.ledger.eras.conway.pparams import (
    ERA_PPARAMS,
    PP_GROUPS,
    ConwayPParams,
    DRepGroup,
    PParamsUpdate,
    PPGroups,
    StakePoolGroup,
    pp_u_well_formed,
)

pytestmark = pytest.mark.golden

REPO = Path(__file__).resolve().parents[5]
QUERY_GOLDEN = REPO / "vendor/cardano-ledger/libs/cardano-ledger-api/golden/conway"
CONWAY_GOLDEN = REPO / "vendor/cardano-ledger/eras/conway/impl/golden"
CONWAY_VERSIONS = (9, 10, 11)


def _require(path: Path) -> bytes:
    if not path.exists():
        pytest.skip(f"vendored golden missing (submodule not initialised): {path.name}")
    return path.read_bytes()


def _sorted_keys(v: Any) -> Any:
    """``encodePretty``'s key order: aeson ``Value`` objects print their keys sorted."""
    if isinstance(v, dict):
        return {k: _sorted_keys(v[k]) for k in sorted(v)}
    if isinstance(v, list):
        return [_sorted_keys(x) for x in v]
    return v


def _compact(text: str) -> str:
    # The goldens hold no strings with whitespace, so stripping it yields aeson's compact form.
    return re.sub(r"\s+", "", text)


def _enc(write) -> bytes:  # type: ignore[no-untyped-def]
    return serialize_encoding(Version(9), write)


def enc_list_len(n: int) -> bytes:
    return _enc(lambda e: e.encode_list_len(n))


def enc_map_len(n: int) -> bytes:
    return _enc(lambda e: e.encode_map_len(n))


def enc_uint(n: int) -> bytes:
    return _enc(lambda e: e.encode_word(n))


def _decode_query_pparams(data: bytes, version: int) -> list[ConwayPParams]:
    def body(r: VersionedDecoder) -> list[ConwayPParams]:
        n = r.decode_list_len_or_indef()
        assert n is not None
        return [ConwayPParams.decode(r) for _ in range(n)]

    return decode_full_decoder(Version(version), "[PParams]", body, data)


def _decode_future_pparams(data: bytes, version: int) -> list[ConwayPParams | None]:
    """``[Maybe (PParams era)]``: ``Maybe`` is a 0- or 1-element list (``encodeMaybe``)."""

    def body(r: VersionedDecoder) -> list[ConwayPParams | None]:
        n = r.decode_list_len_or_indef()
        assert n is not None
        out: list[ConwayPParams | None] = []
        for _ in range(n):
            m = r.decode_list_len_or_indef()
            out.append(ConwayPParams.decode(r) if m == 1 else None)
        return out

    return decode_full_decoder(Version(version), "[Maybe PParams]", body, data)


def _tx_parameter_change_ppu(data: bytes) -> tuple[int, int]:
    """Byte span of the ``PParamsUpdate`` in the golden tx's ``ParameterChange`` proposal.

    Tx body key 20 is the proposal set; a proposal is ``[deposit, return
    address, gov action, anchor]`` and ``ParameterChange`` is ``[0, prev id,
    ppu, policy hash]`` (Conway CDDL ``parameter_change_action``).
    """
    r = VersionedDecoder(data, Version(9))
    r.decode_list_len_or_indef()
    n = r.decode_map_len_or_indef()
    assert n is not None
    for _ in range(n):
        if r.decode_word() != 20:
            r.skip_term()
            continue
        assert r.decode_tag() == 258
        for _ in range(r.decode_list_len_or_indef() or 0):
            r.decode_list_len_or_indef()
            r.skip_term()
            r.skip_term()
            arity = r.decode_list_len_or_indef()
            assert arity is not None
            if r.decode_word() == 0:
                r.skip_term()
                start = r.offset()
                r.skip_term()
                return start, r.offset()
            for _ in range(arity - 1):
                r.skip_term()
            r.skip_term()
    raise AssertionError("no ParameterChange proposal in the golden tx")


# -- CBOR ---------------------------------------------------------------------


def test_query_current_pparams_cbor_roundtrip():
    data = _require(QUERY_GOLDEN / "cbor/queryCurrentPParams.cbor")
    for v in CONWAY_VERSIONS:
        pps = _decode_query_pparams(data, v)
        assert enc_list_len(len(pps)) + b"".join(p.to_cbor() for p in pps) == data
    # The first example is ``def`` = ``emptyConwayPParams`` (PParams.hs:987-1023).
    assert pps[0] == ConwayPParams.empty()


def test_query_future_pparams_cbor_roundtrip():
    data = _require(QUERY_GOLDEN / "cbor/queryFuturePParams.cbor")
    for v in CONWAY_VERSIONS:
        fps = _decode_future_pparams(data, v)
        enc = enc_list_len(len(fps)) + b"".join(
            b"\x80" if p is None else b"\x81" + p.to_cbor() for p in fps
        )
        assert enc == data
    assert fps[0] is None


def test_tx_parameter_change_ppu_cbor_roundtrip():
    data = _require(CONWAY_GOLDEN / "tx.cbor")
    start, end = _tx_parameter_change_ppu(data)
    ppu = PParamsUpdate.from_cbor(data[start:end], 9)
    # ``examplePParamsUpdate``: "All possible fields must be set"
    # (vendor/cardano-ledger/libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Era.hs:134-135).
    assert all(getattr(ppu, p.attr) is not None for p in ERA_PPARAMS if p.tag is not None)
    assert ppu.to_cbor() == data[start:end]
    assert PParamsUpdate.from_json(ppu.to_json()) == ppu


@pytest.mark.parametrize(
    "hex_bytes",
    [
        "a200010002",  # key 0 twice: decodeSparse "Duplicate key" (Coders.hs:636-640)
        "a10c820101",  # key 12 (Shelley's d): invalidField in Conway (Core/PParams.hs:264-300)
        "a10e820a00",  # key 14 (protocolVersion): HKDNoUpdate, so invalid in Conway
    ],
)
def test_ppu_decode_rejects_duplicate_and_invalid_keys(hex_bytes: str):
    with pytest.raises(DecoderError):
        PParamsUpdate.from_cbor(bytes.fromhex(hex_bytes), 11)


#: Frozen 11.2.4 ledger-oracle verdicts (infra/ledger-oracle, ``decode`` kind
#: ``tx``, era ``conway``) on the golden ``tx.cbor`` with one field of its
#: ``ParameterChange`` PPU re-encoded as an indefinite-length array. Below
#: version 12 ``ExUnits`` and ``Prices`` decode with the ``RecD`` coder, whose
#: length check runs before the fields (Coders.hs:482, ExUnits.hs:208-243);
#: ``DRepVotingThresholds`` uses ``decodeRecordNamed`` (PParams.hs:519-533).
_RECD_EXCESS = "An error occured while decoding RecD.\nError: Excess terms in array"
_INDEF_FIELD_ORACLE = {
    # tag: (Haskell accepts at PV 9 and 11, oracle DeserialiseFailure text)
    19: (False, _RECD_EXCESS),  # executionUnitPrices: Prices
    20: (False, _RECD_EXCESS),  # maxTxExecutionUnits: ExUnits
    26: (True, ""),  # dRepVotingThresholds
}


@pytest.mark.parametrize("tag", sorted(_INDEF_FIELD_ORACLE))
def test_ppu_indefinite_record_fields_match_oracle(tag: int):
    data = _require(CONWAY_GOLDEN / "tx.cbor")
    start, end = _tx_parameter_change_ppu(data)
    ppu = PParamsUpdate.from_cbor(data[start:end], 9)
    entries = []
    for p in ERA_PPARAMS:
        if p.tag is None:
            continue
        value = getattr(ppu, p.attr)
        enc = _enc(lambda e, p=p, value=value: p.codec.enc(e, value))
        if p.tag == tag:
            assert enc[0] in (0x82, 0x8A)  # a definite 2- or 10-element array
            enc = b"\x9f" + enc[1:] + b"\xff"
        entries.append(enc_uint(p.tag) + enc)
    mutated = enc_map_len(len(entries)) + b"".join(entries)
    accepts, _error = _INDEF_FIELD_ORACLE[tag]
    for v in CONWAY_VERSIONS:
        if accepts:
            assert PParamsUpdate.from_cbor(mutated, v) == ppu
        else:
            with pytest.raises(DecoderError):
                PParamsUpdate.from_cbor(mutated, v)


# -- JSON ---------------------------------------------------------------------


@pytest.mark.parametrize("query", ["queryCurrentPParams", "queryFuturePParams"])
def test_query_pparams_json_matches_haskell_text(query: str):
    data = _require(QUERY_GOLDEN / f"cbor/{query}.cbor")
    golden_text = _require(QUERY_GOLDEN / f"json/{query}.json").decode()
    if query == "queryCurrentPParams":
        values: list[ConwayPParams | None] = list(_decode_query_pparams(data, 11))
    else:
        values = _decode_future_pparams(data, 11)
    mine = [None if p is None else p.to_json() for p in values]
    # Every value, nested key order and number spelling matches Haskell's output.
    assert _aeson.dumps(_sorted_keys(mine)) == _compact(golden_text)
    golden = _aeson.loads(golden_text)
    for p, j in zip(values, golden, strict=True):
        if p is not None:
            assert ConwayPParams.from_json(j) == p
            # Top level follows ``eraPParams`` (``toEncoding = pairs``, Core/PParams.hs:191-194).
            assert list(p.to_json()) == [pp.name for pp in ERA_PPARAMS]


def test_pparams_json_golden():
    golden = _aeson.loads(_require(CONWAY_GOLDEN / "pparams.json"))
    pp = ConwayPParams.from_json(golden)
    assert pp.to_json() == golden
    assert ConwayPParams.from_cbor(pp.to_cbor(), 11) == pp


def test_pparams_update_json_golden():
    text = _require(CONWAY_GOLDEN / "pparams-update.json").decode()
    golden = _aeson.loads(text)
    ppu = PParamsUpdate.from_json(golden)
    assert ppu.to_json() == golden
    assert PParamsUpdate.from_cbor(ppu.to_cbor(), 11) == ppu


def test_pparams_update_json_golden_is_haskells_text():
    """``goldenJsonPParamsUpdateSpec`` (JSON.hs:78-87) writes the file with
    ``encodePretty``, which prints a ``Value``'s keys sorted: vibe's update, keys
    sorted, is the file's text, but for one number. aeson-pretty prints a coin above
    ``maxBound :: Int64``, 10124690807669371467, as ``1.0124690807669371467e19``
    (``stakeAddressDeposit``, the file's only such value); vibe writes it as aeson's
    ``encode`` does, in digits. Both parse to the same number.
    """
    text = _require(CONWAY_GOLDEN / "pparams-update.json").decode()
    ppu = PParamsUpdate.from_json(_aeson.loads(text))
    want = _compact(text).replace(
        '"stakeAddressDeposit":1.0124690807669371467e19',
        '"stakeAddressDeposit":10124690807669371467',
    )
    assert want != _compact(text)
    assert _aeson.dumps(_sorted_keys(ppu.to_json())) == want


@pytest.mark.parametrize(
    "text",
    [
        "-0.5",  # "Value is negative" (BaseTypes.hs:450)
        "0.12345678901234567891",  # 20 decimals: "too precise" (BaseTypes.hs:451-453)
        "1e20",  # "too big" (BaseTypes.hs:454-456)
        "1.5",  # "outside of bounds" for a UnitInterval (BaseTypes.hs:461-463)
    ],
)
def test_unit_interval_json_rejections(text: str):
    with pytest.raises(_aeson.JsonParseError):
        UnitInterval.from_json(_aeson.loads(text))


def test_ex_units_json_word64_bound_checked_after_alternative():
    """``checkWord64Bounds =<< (o .: "memory" <|> o .: "exUnitsMem")`` (ExUnits.hs:120-130).

    ``memory`` parses as a ``Natural``, so the alternative stops there and the
    ``Word64`` bound then fails; ``exUnitsMem`` is never consulted.
    """
    text = '{"memory": 18446744073709551616, "exUnitsMem": 1, "steps": 2}'
    with pytest.raises(_aeson.JsonParseError, match="Unit out of bounds for Word64"):
        ExUnits.from_json(_aeson.loads(text))
    # A ``memory`` that is not a ``Natural`` falls through to ``exUnitsMem``.
    ok = ExUnits.from_json(_aeson.loads('{"memory": -1, "exUnitsMem": 1, "exUnitsSteps": 2}'))
    assert ok == ExUnits(1, 2)


# -- ppuWellFormed --------------------------------------------------------------

_PV10 = ProtVer(10, 0)

# GovSpec.hs:191-230, one case per ``testMalformedProposal``.
_MALFORMED = {
    "ppuMaxBBSizeL": {"cpp_max_b_b_size": 0},
    "ppuMaxTxSizeL": {"cpp_max_tx_size": 0},
    "ppuMaxBHSizeL": {"cpp_max_b_h_size": 0},
    "ppuMaxValSizeL": {"cpp_max_val_size": 0},
    "ppuCollateralPercentageL": {"cpp_collateral_percentage": 0},
    "ppuCommitteeMaxTermLengthL": {"cpp_committee_max_term_length": EpochInterval(0)},
    "ppuGovActionLifetimeL": {"cpp_gov_action_lifetime": EpochInterval(0)},
    "ppuPoolDepositL": {"cpp_pool_deposit": CompactCoin(0)},
    "ppuGovActionDepositL": {"cpp_gov_action_deposit": CompactCoin(0)},
    "ppuDRepDepositL": {"cpp_d_rep_deposit": CompactCoin(0)},
    "PPU cannot be empty": {},  # GovSpec.hs:231-236
}


@pytest.mark.parametrize("case", list(_MALFORMED))
def test_ppu_well_formed_malformed_proposals(case: str):
    ppu = PParamsUpdate(**_MALFORMED[case])
    for major in CONWAY_VERSIONS:
        assert not pp_u_well_formed(ProtVer(major, 0), ppu)


def test_pp_groups_match_haskell_record():
    """Field order and ``THKD ('PPGroups d s)`` group of every field, read from the Haskell record.

    ``data ConwayPParams f era`` (vendor PParams.hs:644-711); ``modifiedPPGroups``
    (PParams.hs:174-182, 1234-1257) collects these groups, which pick the DRep
    and SPO thresholds a ``ParameterChange`` is ratified against.
    """
    src = _require(
        REPO / "vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/PParams.hs"
    ).decode()
    record = src[src.index("data ConwayPParams f era") : src.index("deriving (Generic)")]
    fields_re = re.compile(
        r"(cpp\w+)\s*::\s*!\((?:THKD \('PPGroups '(\w+) '(\w+)\)|HKDNoUpdate) f"
    )
    haskell = [
        (re.sub(r"[A-Z]", lambda m: "_" + m.group().lower(), name), d, s)
        for name, d, s in fields_re.findall(record)
    ]
    assert [a for a, _, _ in haskell] == [f.attr for f in ERA_PPARAMS]
    assert [a for a, _, _ in haskell] == list(ConwayPParams.__dataclass_fields__)
    for attr, d, s in haskell:
        group = PP_GROUPS.get(attr)
        if d:
            assert group == PPGroups(DRepGroup[d], StakePoolGroup[s]), attr
        else:  # cppProtocolVersion: HKDNoUpdate, no group
            assert group is None, attr


def test_ppu_well_formed_version_gates():
    # ``pvMajor pv < natVersion @11 || isValid (/= 0) ppuNOptL`` (PParams.hs:953-954).
    n_opt_zero = PParamsUpdate(cpp_n_opt=0)
    assert pp_u_well_formed(_PV10, n_opt_zero)
    assert not pp_u_well_formed(ProtVer(11, 0), n_opt_zero)
    # ``hardforkConwayBootstrapPhase pv || isValid (/= 0) ppuCoinsPerUTxOByteL`` (PParams.hs:950-951).
    no_utxo_cost = PParamsUpdate(cpp_coins_per_u_tx_o_byte=CoinPerByte(CompactCoin(0)))
    assert pp_u_well_formed(ProtVer(9, 0), no_utxo_cost)
    assert not pp_u_well_formed(_PV10, no_utxo_cost)
    # A non-zero value passes every clause.
    assert pp_u_well_formed(ProtVer(11, 0), PParamsUpdate(cpp_n_opt=500))


# -- conwayApplyPPUpdates -------------------------------------------------------


def test_apply_pp_update_overrides_set_fields_and_keeps_protocol_version():
    """``conwayApplyPPUpdates`` (PParams.hs:1184-1232) on Haskell's own example values."""
    data = _require(QUERY_GOLDEN / "cbor/queryCurrentPParams.cbor")
    _, example = _decode_query_pparams(data, 11)
    tx = _require(CONWAY_GOLDEN / "tx.cbor")
    start, end = _tx_parameter_change_ppu(tx)
    ppu = PParamsUpdate.from_cbor(tx[start:end], 9)
    applied = example.apply_pp_update(ppu)
    for p in ERA_PPARAMS:
        if p.attr == "cpp_protocol_version":
            assert applied.cpp_protocol_version == example.cpp_protocol_version
        elif p.attr != "cpp_cost_models":
            assert getattr(applied, p.attr) == getattr(ppu, p.attr)
    # ``updateCostModels``: the update's languages win, the others are kept.
    merged = applied.cpp_cost_models
    assert {**example.cpp_cost_models.valid, **ppu.cpp_cost_models.valid} == merged.valid


# -- CostModels JSON: named-parameter form ------------------------------------------


def test_cost_models_json_named_parameter_form():
    """``parseCostModelAsMap`` (CostModels.hs:248-252, 271-281) on Haskell's Alonzo genesis golden.

    PlutusV1 is an object keyed by parameter name (166 ``costModelInitParamNames``),
    PlutusV2 an array of 175; Haskell parses both (the names are
    ``costModelParamNames``, cost_models.py).
    """
    genesis = _aeson.loads(
        _require(
            REPO
            / "vendor/cardano-ledger/eras/alonzo/test-suite/golden/mainnet-alonzo-genesis.json"
        )
    )
    ppu = PParamsUpdate.from_json({"costModels": genesis["costModels"]})
    assert ppu.cpp_cost_models is not None
    counts = {int(lang): len(cm.params) for lang, cm in ppu.cpp_cost_models.valid.items()}
    assert counts == {0: 166, 1: 175}
