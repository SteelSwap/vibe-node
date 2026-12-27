"""LocalStateQuery result codecs against the Haskell node (m7.8.12a).

Two layers, at the cardano-node 11.2.4 pins (ouroboros-consensus 88ae3dbc),
paths relative to
``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/``:

* the hard fork ``BlockQuery`` results (``SerialiseBlockQueryResult
  (HardForkBlock xs) BlockQuery``,
  HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:494-560, with
  ``encodeEitherMismatch``/``decodeEitherMismatch``, Serialisation/Common.hs:534-584,
  and ``encodeQueryAnytimeResult``/``encodeQueryHardForkResult``,
  HardFork/Combinator/Ledger/Query.hs:571-590);
* the top-level ``Query`` results (``SerialiseResult blk Query``,
  Ledger/Query.hs:511-538): ``SystemStart`` as cardano-binary's ``UTCTime``,
  ``WithOrigin BlockNo`` by generic ``Serialise``, ``Point`` by ``encodePoint``.

Positive evidence: the five hard-fork-level ``Result_*`` goldens, written by
``goldenTest_SerialiseNodeToClient`` (Test/Util/Serialisation/Golden.hs:385-392,
``encodeBlockQueryResult codecConfig blockVersion q r`` at
``CardanoNodeToClientVersion19``), each decoded to the value of its example
(ouroboros-consensus-cardano Test/Consensus/Cardano/Examples.hs:283-375,
415-500) and re-encoded byte for byte; and the two ``MsgResult`` payloads of
the live 11.2.4 LocalStateQuery capture (``GetSystemStart``, ``GetChainPoint``,
tests/conformance/vectors/network/n2c_sessions.jsonl). The negative cases are
the decoders' Haskell branch order and ``fail`` texts. The Shelley-era results
inside the ``[result]`` envelope are m7.8.13a's, checked against their goldens
in ``test_shelley_query_result_codec.py``.
"""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import (
    DecoderErrorCustom,
    DecoderErrorDeserialiseFailure,
    DecoderErrorSizeMismatch,
)
from vibe.cardano.consensus.blockchain_time import RelativeTime, SlotLength, SystemStart
from vibe.cardano.consensus.byron.network_protocol_version import ByronNodeToClientVersion
from vibe.cardano.consensus.hardfork.cardano.eras import (
    ByronBlockNotSupported,
    CardanoEra,
    UnsupportedEra,
)
from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
    CARDANO_NODE_TO_CLIENT_VERSION_19,
)
from vibe.cardano.consensus.hardfork.combinator import serialise_node_to_client as hfc
from vibe.cardano.consensus.hardfork.combinator import serialise_query_result as hfr
from vibe.cardano.consensus.hardfork.combinator.network_version import (
    EraNodeToClientDisabled,
    HardForkNodeToClientDisabled,
    HardForkNodeToClientEnabled,
)
from vibe.cardano.consensus.hardfork.history.era_params import EraParams, StandardSafeZone
from vibe.cardano.consensus.hardfork.history.qry import Interpreter
from vibe.cardano.consensus.hardfork.history.summary import (
    INIT_BOUND,
    Bound,
    EraSummary,
    Summary,
    mk_upper_bound,
)
from vibe.cardano.consensus.ledger import query as q
from vibe.cardano.consensus.ledger import query_result as qr
from vibe.cardano.consensus.shelley import query as sq
from vibe.cardano.network.block import ORIGIN, Point, encode_point, read_point
from vibe.cardano.network.node_to_client.local_state_query import codec as lsq_codec
from vibe.cardano.network.node_to_client.local_state_query import type as lsq
from vibe.cardano.network.node_to_client.version import NodeToClientVersion

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[5]
CARDANO_N2C = (
    ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "QueryVersion3/CardanoNodeToClientVersion19"
)
SESSIONS = ROOT / "tests/conformance/vectors/network/n2c_sessions.jsonl"

V19 = CARDANO_NODE_TO_CLIENT_VERSION_19
QV3 = q.QueryVersion.QueryVersion3
PICO = 10**12


def _golden(name: str) -> bytes:
    path = CARDANO_N2C / name
    if not path.is_file():
        pytest.skip(f"{path.relative_to(ROOT)} missing: git submodule update --init vendor/...")
    return path.read_bytes()


def _fail_message(excinfo: pytest.ExceptionInfo[BaseException]) -> str:
    err = excinfo.value
    assert isinstance(err, DecoderErrorDeserialiseFailure), err
    return err.message


def _decode_block_result(
    data: bytes, query: q.HardForkBlockQuery, version: object = V19
) -> object:
    return decode_full(
        0,
        "BlockQueryResult",
        lambda d: hfr.decode_block_query_result(d, query, version),  # type: ignore[arg-type]
        data,
    )


def _decode_result(data: bytes, query: q.Query, version: object = V19) -> object:
    return decode_full(0, "Result", lambda d: qr.decode_result(d, query, version), data)


# ---------------------------------------------------------------------------
# The Examples values (ouroboros-consensus-cardano Test/Consensus/Cardano/Examples.hs)
# ---------------------------------------------------------------------------

# byronEraParams Byron.ledgerConfig (Examples.hs:233-236; Byron/Ledger/Ledger.hs:326-336)
# over the dummy Byron genesis: k = 10 (cardano-ledger
# eras/byron/ledger/impl/testlib/Test/Cardano/Chain/Genesis/Dummy.hs:67-68), so
# 10k = 100 slots an epoch and a 2k = 20 safe zone and genesis window, and
# ppSlotDuration = 7000 ms (Dummy.hs:109).
BYRON_PARAMS = EraParams(100, SlotLength(Fraction(7)), StandardSafeZone(20), 20, None)
# shelleyEraParams testShelleyGenesis (Examples.hs:238-241; Shelley/Ledger/Ledger.hs:164-181):
# sgSlotLength 2 s, sgActiveSlotsCoeff 0.9 (cardano-ledger
# eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/Examples.hs:301-321), so the
# stability window 3k/f = ceiling (30 / 0.9) = 34 slots; 100 slots an epoch.
SHELLEY_PARAMS = EraParams(100, SlotLength(Fraction(2)), StandardSafeZone(34), 34, None)

# byronStartBound = initBound; shelleyStartBound = mkUpperBound byronEraParams
# byronStartBound shelleyTransitionEpoch, with shelleyTransitionEpoch = 10
# (Examples.hs:280-292).
BYRON_START = INIT_BOUND
SHELLEY_START = mk_upper_bound(BYRON_PARAMS, BYRON_START, 10)

# summary = reconstructSummary cardanoShape (TransitionKnown 10) <Byron ledger>
# (Examples.hs:365-372): Byron ends at the transition; Shelley, the first era
# without a known transition, ends at the first epoch boundary past its
# 34-slot safe zone from the Shelley start (slot 1000 + 34 is in epoch 10).
SUMMARY = Summary(
    (
        EraSummary(BYRON_START, SHELLEY_START, BYRON_PARAMS),
        EraSummary(
            SHELLEY_START, mk_upper_bound(SHELLEY_PARAMS, SHELLEY_START, 11), SHELLEY_PARAMS
        ),
    )
)

# eraInfoByron/eraInfoShelley: singleEraInfo, i.e. the era names (Examples.hs:374-378).
BYRON_INFO = q.SingleEraInfo("Byron")
SHELLEY_INFO = q.SingleEraInfo("Shelley")
# exampleEraMismatchByron = MR (Z eraInfoShelley) (LedgerEraInfo eraInfoByron): a
# Shelley query met a Byron ledger. exampleEraMismatchShelley = ML eraInfoByron (Z
# (LedgerEraInfo eraInfoShelley)): a Byron query met a Shelley ledger (Examples.hs:441-449).
MISMATCH_BYRON = q.MismatchEraInfo(1, SHELLEY_INFO, 0, BYRON_INFO)
MISMATCH_SHELLEY = q.MismatchEraInfo(0, BYRON_INFO, 1, SHELLEY_INFO)

# Byron.GetUpdateInterfaceState, the only Byron BlockQuery
# (ouroboros-consensus-cardano Byron/Ledger/Ledger.hs:240-252). vibe has no Byron
# query type (DEFER-LOW); a Left result never reads the era query.
BYRON_QUERY = hfr.BYRON_GET_UPDATE_INTERFACE_STATE

# Examples.hs:480-500 (exampleResult*): label -> (query, result).
HFC_RESULTS: dict[str, tuple[q.HardForkBlockQuery, object]] = {
    "EraMismatchByron": (q.QueryIfCurrent(1, sq.GetLedgerTip()), MISMATCH_BYRON),
    "EraMismatchShelley": (q.QueryIfCurrent(0, BYRON_QUERY), MISMATCH_SHELLEY),
    "AnytimeByron": (q.QueryAnytime(q.GetEraStart(), 0), BYRON_START),
    "AnytimeShelley": (q.QueryAnytime(q.GetEraStart(), 1), SHELLEY_START),
    "HardFork": (q.QueryHardFork(q.GetInterpreter()), Interpreter(SUMMARY)),
}


@pytest.mark.parametrize("label", sorted(HFC_RESULTS))
def test_hard_fork_result_goldens(label: str) -> None:
    """Each golden decodes to its Examples value and re-encodes byte for byte (Golden.hs:93-192)."""
    data = _golden(f"Result_{label}")
    query, value = HFC_RESULTS[label]
    assert _decode_block_result(data, query) == value
    assert hfr.encode_block_query_result(query, value, V19) == data
    # The same bytes behind the top-level BlockQuery (encodeResult, Query.hs:518-519).
    assert _decode_result(data, q.BlockQuery(query)) == value
    assert qr.encode_result(q.BlockQuery(query), value, V19) == data


def test_the_shelley_start_bound_is_the_examples_value() -> None:
    """The four fields of ``shelleyStartBound``, as the golden writes them: 7000 s, slot 1000, epoch 10."""
    assert SHELLEY_START == Bound(RelativeTime(Fraction(7000)), 1000, 10, 0)
    # [[4-field bound]]: Just as a one-element list, the time in picoseconds.
    assert _golden("Result_AnytimeShelley") == bytes.fromhex("81841b0018de76816d80001903e80a00")
    assert 0x0018DE76816D8000 == 7000 * PICO


# ---------------------------------------------------------------------------
# The live 11.2.4 LocalStateQuery capture
# ---------------------------------------------------------------------------


def _session_rows() -> list[dict]:
    if not SESSIONS.is_file():
        pytest.skip(f"{SESSIONS.relative_to(ROOT)} not captured (module m7.8.2a)")
    rows = [json.loads(x) for x in SESSIONS.read_text().splitlines() if x]
    return [r for r in rows if r["session"] == "local-state-query"]


def _decode_query(data: bytes) -> q.Query:
    return decode_full(0, "Query", lambda d: q.query_decode_node_to_client(d, QV3, V19), data)


#: The node's LocalStateQuery codec with vibe's query and result codecs.
LSQ = lsq_codec.cardano_codec_local_state_query(
    NodeToClientVersion.NodeToClientV_23,
    encode_point,
    read_point,
    lambda query: q.query_encode_node_to_client(query, QV3, V19),
    lambda d: q.query_decode_node_to_client(d, QV3, V19),
    lambda query, result: qr.encode_result(query, result, V19),
    lambda query, d: qr.decode_result(d, query, V19),
)


def _result_of(row: dict) -> tuple[q.Query, bytes]:
    sent = bytes.fromhex(row["sent_hex"])
    received = bytes.fromhex(row["received_hex"])
    # MsgQuery is [3, query], MsgResult [4, result] (LocalStateQuery/Codec.hs:63-73).
    assert sent[:2] == b"\x82\x03" and received[:2] == b"\x82\x04"
    return _decode_query(sent[2:]), received[2:]


def test_live_get_system_start_result() -> None:
    """Step 1: ``GetSystemStart`` is ``toCBOR (UTCTime day timeOfDay)`` (cardano-binary ToCBOR.hs:831-839)."""
    rows = {r["step"]: r for r in _session_rows()}
    query, payload = _result_of(rows[1])
    assert query == q.GetSystemStart()
    # [year, dayOfYear, timeOfDayPico]: 2026, day 359, 22:44:45.
    value = _decode_result(payload, query)
    assert value == qr.UTCTime(2026, 359, 81885 * PICO)
    assert qr.encode_result(query, value, V19) == payload
    start = qr.system_start_of_utc_time(value)  # type: ignore[arg-type]
    assert start.utc.isoformat() == "2026-12-25T22:44:45+00:00"
    assert qr.utc_time_of_system_start(start) == value


def test_live_get_chain_point_result() -> None:
    """Step 2: ``GetChainPoint`` is ``encodePoint encode`` (Query.hs:524-525; Block.hs:408-427)."""
    rows = {r["step"]: r for r in _session_rows()}
    query, payload = _result_of(rows[2])
    assert query == q.GetChainPoint()
    value = _decode_result(payload, query)
    assert value == Point(
        slot=1326,
        hash=bytes.fromhex("bc4ac93e25eecadd6041652b893a6cd5e895cd9f2ef78977f0dbee9a803503ab"),
    )
    assert qr.encode_result(query, value, V19) == payload


def test_live_results_replay_through_the_local_state_query_codec() -> None:
    """Every ``MsgResult`` of the capture decodes in ``StQuerying`` and re-encodes exactly."""
    seen = []
    for row in _session_rows():
        if row.get("reply_state", "").startswith("StQuerying"):
            query, _ = _result_of(row)
            wire = bytes.fromhex(row["received_hex"])
            f = lsq.StateQuerying(query)
            msg, rest = LSQ.decode(lsq.StQuerying, f, wire)
            assert rest == b""
            assert isinstance(msg, lsq.MsgResult)
            assert LSQ.encode(f, msg) == wire
            seen.append(type(query).__name__)
    assert seen == ["GetSystemStart", "GetChainPoint"]


# ---------------------------------------------------------------------------
# Hard fork results: branches and failures
# ---------------------------------------------------------------------------


def test_query_hard_fork_results() -> None:
    """``GetCurrentEra`` is ``encode`` of the ``EraIndex`` (Ledger/Query.hs:580-584; SingleEraBlock.hs:177-183)."""
    query = q.QueryHardFork(q.GetCurrentEra())
    for era in range(8):
        data = bytes([era])
        assert hfr.encode_block_query_result(query, era, V19) == data
        assert _decode_block_result(data, query) == era
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_block_result(b"\x08", query)
    assert _fail_message(ei) == "EraIndex: invalid index 8"
    with pytest.raises(ValueError):
        hfr.encode_block_query_result(query, 8, V19)
    # GetInterpreter keeps at most the 8 CardanoEras summaries (Summary.hs:669-679).
    interp = Interpreter(SUMMARY)
    data = hfr.encode_block_query_result(q.QueryHardFork(q.GetInterpreter()), interp, V19)
    assert _decode_block_result(data, q.QueryHardFork(q.GetInterpreter())) == interp


def test_query_anytime_results() -> None:
    """``GetEraStart`` is ``Serialise (Maybe Bound)``: ``[]`` or ``[bound]`` (Ledger/Query.hs:571-575)."""
    query = q.QueryAnytime(q.GetEraStart(), 7)
    assert hfr.encode_block_query_result(query, None, V19) == b"\x80"
    assert _decode_block_result(b"\x80", query) is None
    # The 3-field pre-Peras Bound decodes with round 0 and re-encodes in the 4-field form
    # (Summary.hs:573-601).
    assert _decode_block_result(bytes.fromhex("8183000000"), query) == INIT_BOUND
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_block_result(bytes.fromhex("8284000000008400000000"), query)
    assert _fail_message(ei) == "unknown tag"
    # A 5-field Bound: DecoderErrorCustom "Bound" "unexpected list length" (Summary.hs:583-601).
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_block_result(bytes.fromhex("81850000000000"), query)
    assert isinstance(ei.value.__cause__, DecoderErrorCustom)
    # cborError renders it with Buildable (FromCBOR.hs:131-183, 638-640).
    assert (
        _fail_message(ei)
        == "An error occured while decoding Bound.\nError: unexpected list length"
    )
    # QueryAnytime has no envelope whatever the version: the HFC-disabled one too.
    disabled = HardForkNodeToClientDisabled(ByronNodeToClientVersion.ByronNodeToClientVersion1)
    assert hfr.encode_block_query_result(query, INIT_BOUND, disabled) == bytes.fromhex(
        "818400000000"
    )


def test_either_mismatch_envelope_failures() -> None:
    """``decodeEitherMismatch`` with the HFC enabled (Serialisation/Common.hs:562-584)."""
    query = q.QueryIfCurrent(1, sq.GetLedgerTip())
    for hexs, message in (
        ("80", "dispatchDecoderErr: invalid tag 0"),
        ("83", "dispatchDecoderErr: invalid tag 3"),
        # The same era twice: matchNS finds a match.
        ("828201675368656c6c65798201675368656c6c6579", "dispatchDecoderErr: unexpected match"),
        # decodeNS: an index past the eras (AcrossEras.hs:140-158).
        ("828208675368656c6c65798200654279726f6e", "decodeNS: invalid index 8"),
    ):
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_block_result(bytes.fromhex(hexs), query)
        assert _fail_message(ei) == message, hexs
    # The mismatch names are kept as sent: a Left never looks at the era query.
    for era_index, era_query in ((0, BYRON_QUERY), (7, sq.GetLedgerTip())):
        other = q.QueryIfCurrent(era_index, era_query)
        data = hfr.encode_block_query_result(other, MISMATCH_SHELLEY, V19)
        assert data == _golden("Result_EraMismatchShelley")
        assert _decode_block_result(data, other) == MISMATCH_SHELLEY


def test_era_results_go_to_their_era_codecs() -> None:
    """A ``Right`` goes to the era's ``encodeBlockQueryResult`` (SerialiseNodeToClient.hs:527-541)."""
    # Shelley through Conway: encodeShelleyResult (m7.8.13a), inside the one-element list.
    for era in range(CardanoEra.SHELLEY, CardanoEra.CONWAY + 1):
        query = q.QueryIfCurrent(era, sq.GetEpochNo())
        golden = _golden(f"Result_{CardanoEra(era).name.title()}_EpochNo")
        assert hfr.encode_block_query_result(query, 10, V19) == golden
        assert _decode_block_result(golden, query) == 10
        # A constructor a later m7.8.13 part ports still names it.
        later = q.QueryIfCurrent(era, sq.GetStakePools())
        with pytest.raises(NotImplementedError, match="m7.8.13"):
            hfr.encode_block_query_result(later, frozenset(), V19)
        with pytest.raises(NotImplementedError, match="m7.8.13"):
            _decode_block_result(b"\x81\x80", later)
    # Byron is DEFER-LOW; Dijkstra is the upgrade track.
    for era_index, era_query, error in (
        (0, BYRON_QUERY, ByronBlockNotSupported),
        (7, sq.GetEpochNo(), UnsupportedEra),
    ):
        query = q.QueryIfCurrent(era_index, era_query)
        with pytest.raises(error):
            hfr.encode_block_query_result(query, 10, V19)
        with pytest.raises(error):
            _decode_block_result(b"\x81\x0a", query)


def test_disabled_era_in_an_enabled_version() -> None:
    """``qryDisabledEra``: the encoder throws, the decoder fails with ``show`` (SerialiseNodeToClient.hs:533-560)."""
    eras = list(V19.era_versions)
    eras[CardanoEra.CONWAY] = EraNodeToClientDisabled()
    version = HardForkNodeToClientEnabled(V19.hfc_version, tuple(eras))
    query = q.QueryIfCurrent(6, sq.GetEpochNo())
    with pytest.raises(hfc.HardForkEncoderDisabledEra) as ei:
        hfr.encode_block_query_result(query, 10, version)
    assert ei.value.era_name == "Conway"
    with pytest.raises(DecoderErrorDeserialiseFailure) as fi:
        _decode_block_result(b"\x81\x0a", query, version)
    assert _fail_message(fi) == (
        'HardForkEncoderDisabledEra (SingleEraInfo {singleEraName = "Conway"})'
    )
    # A Left is still written: encodeEitherMismatch never runs the era encoder.
    mismatch = q.MismatchEraInfo(6, q.SingleEraInfo("Conway"), 5, q.SingleEraInfo("Babbage"))
    data = hfr.encode_block_query_result(query, mismatch, version)
    assert _decode_block_result(data, query, version) == mismatch


def test_hard_fork_disabled_version_branches() -> None:
    """``HardForkNodeToClientDisabled``: no envelope, era 0 only (SerialiseNodeToClient.hs:497-524; Common.hs:540-545, 571-572)."""
    disabled = HardForkNodeToClientDisabled(ByronNodeToClientVersion.ByronNodeToClientVersion1)
    # QZ: the first era's own result codec, unwrapped (Byron: DEFER-LOW).
    with pytest.raises(ByronBlockNotSupported):
        hfr.encode_block_query_result(q.QueryIfCurrent(0, BYRON_QUERY), 10, disabled)
    with pytest.raises(ByronBlockNotSupported):
        _decode_block_result(b"\x0a", q.QueryIfCurrent(0, BYRON_QUERY), disabled)
    # QS: futureEraException (hardForkQueryInfo qry'), the query's era.
    later = q.QueryIfCurrent(1, sq.GetEpochNo())
    with pytest.raises(hfc.HardForkEncoderFutureEra) as ei:
        hfr.encode_block_query_result(later, 10, disabled)
    assert ei.value.era_name == "Shelley"
    with pytest.raises(hfc.HardForkEncoderFutureEra) as ei:
        _decode_block_result(b"\x0a", later, disabled)
    assert ei.value.era_name == "Shelley"
    # Left: futureEraException (mismatchFutureEra err), the later of the two eras.
    for mismatch, name in (
        (MISMATCH_BYRON, "Shelley"),
        (MISMATCH_SHELLEY, "Shelley"),
        (q.MismatchEraInfo(6, q.SingleEraInfo("Conway"), 3, q.SingleEraInfo("Mary")), "Conway"),
        (
            q.MismatchEraInfo(2, q.SingleEraInfo("Allegra"), 5, q.SingleEraInfo("Babbage")),
            "Babbage",
        ),
    ):
        with pytest.raises(hfc.HardForkEncoderFutureEra) as ei:
            hfr.encode_block_query_result(later, mismatch, disabled)
        assert ei.value.era_name == name


def test_mismatch_future_era_follows_sop_extras() -> None:
    """``mismatchFutureEra`` = the side that is not at the first differing position (Data.SOP.Match)."""
    assert hfr.mismatch_future_era(MISMATCH_BYRON) == SHELLEY_INFO
    assert hfr.mismatch_future_era(MISMATCH_SHELLEY) == SHELLEY_INFO
    m = q.MismatchEraInfo(4, q.SingleEraInfo("Alonzo"), 2, q.SingleEraInfo("Allegra"))
    assert hfr.mismatch_future_era(m) == q.SingleEraInfo("Alonzo")


# ---------------------------------------------------------------------------
# Top-level results
# ---------------------------------------------------------------------------


def test_utc_time_codec() -> None:
    """cardano-binary ``ToCBOR``/``FromCBOR UTCTime`` (ToCBOR.hs:831-839, FromCBOR.hs:622-632)."""
    query = q.GetSystemStart()
    # testShelleyGenesis's sgSystemStart = UTCTime (fromGregorian 2020 5 14) 0
    # (cardano-ledger Shelley/Examples.hs:304): 2020-05-14 is day 135 of a leap year.
    start = SystemStart(qr.system_start_of_utc_time(qr.UTCTime(2020, 135, 0)).utc)
    assert start.utc.isoformat() == "2020-05-14T00:00:00+00:00"
    assert qr.encode_result(query, qr.UTCTime(2020, 135, 0), V19) == bytes.fromhex(
        "831907e4188700"
    )
    # The year and the time of day are Integers: a bignum time of day still round-trips.
    big = qr.UTCTime(-5, 1, 2**70)
    data = qr.encode_result(query, big, V19)
    assert data == bytes.fromhex("832401c249400000000000000000")
    assert _decode_result(data, query) == big
    # fromOrdinalDate clips the day of the year to 1 .. 365/366.
    for year, day, clipped in (
        (2023, 400, 365),
        (2024, 400, 366),
        (2100, 366, 365),
        (2000, 366, 366),
        (2023, 0, 1),
        (2023, -3, 1),
    ):
        raw = decode_full(0, "UTCTime", qr.decode_utc_time, _utc_bytes(year, day, 7))
        assert raw == qr.UTCTime(year, clipped, 7)
        assert qr.encode_result(query, raw, V19) == _utc_bytes(year, clipped, 7)
    with pytest.raises(ValueError):
        qr.UTCTime(2023, 366, 0)
    # enforceSize "UTCTime" 3 (FromCBOR.hs:624): DecoderErrorSizeMismatch.
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_result(bytes.fromhex("821907e40a"), query)
    assert isinstance(ei.value.__cause__, DecoderErrorSizeMismatch)
    assert ei.value.__cause__.label == "UTCTime"
    # Python's datetime cannot hold every UTCTime: the conversion refuses, never rounds.
    for t in (qr.UTCTime(2020, 135, 1), qr.UTCTime(0, 1, 0), qr.UTCTime(2020, 135, 86400 * PICO)):
        with pytest.raises(ValueError):
            qr.system_start_of_utc_time(t)


def _utc_bytes(year: int, day: int, ps: int) -> bytes:
    from vibe.cardano.binary.decoding import MIN_VERSION
    from vibe.cardano.binary.encoder import Encoder

    e = Encoder(MIN_VERSION)
    e.encode_list_len(3)
    e.encode_integer(year)
    e.encode_int(day)
    e.encode_integer(ps)
    return e.result()


def test_chain_block_no_codec() -> None:
    """``WithOrigin BlockNo`` by GHC-generic ``Serialise`` (cardano-slotting Slot.hs:53-71; Block.hs:22-32)."""
    query = q.GetChainBlockNo()
    for value, hexs in ((ORIGIN, "8100"), (0, "820100"), (1405, "820119057d")):
        assert qr.encode_result(query, value, V19) == bytes.fromhex(hexs)
        assert _decode_result(bytes.fromhex(hexs), query) == value
    for hexs, message in (
        ("80", "Empty list encountered for sum type"),
        ("8102", "WithOrigin: bad constructor number 2"),
        ("820005", "Number of fields mismatch: expected=0 got=2"),
        ("8101", "Number of fields mismatch: expected=1 got=1"),
    ):
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode_result(bytes.fromhex(hexs), query)
        assert _fail_message(ei) == message, hexs


def test_chain_point_codec() -> None:
    """``encodePoint encode``/``decodePoint decode``: OneEraHash has no fixed size (AcrossEras.hs:436-437)."""
    query = q.GetChainPoint()
    assert qr.encode_result(query, ORIGIN, V19) == b"\x80"
    assert _decode_result(b"\x80", query) is ORIGIN
    short = Point(slot=3, hash=b"\x01\x02")
    assert _decode_result(qr.encode_result(query, short, V19), query) == short
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode_result(bytes.fromhex("8103"), query)
    assert _fail_message(ei) == "decodePoint: invalid tag"


def test_debug_ledger_config_result_is_part_b() -> None:
    """``DebugLedgerConfig`` needs the per-era ``LedgerConfig`` encoders (Query.hs:526-527, 537-538)."""
    with pytest.raises(NotImplementedError, match="m7.8.12b"):
        qr.encode_result(q.DebugLedgerConfig(), object(), V19)
    with pytest.raises(NotImplementedError, match="m7.8.12b"):
        _decode_result(b"\x80", q.DebugLedgerConfig())
