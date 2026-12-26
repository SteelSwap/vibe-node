"""Mempool capacity (m7.8.3): ``computeMempoolCapacity`` and the Conway measure, against Haskell.

Evidence, strongest first:

1. ``capacityInBytes`` answered by a live cardano-node 11.2.4 over
   LocalTxMonitor (``cardano-cli conway query tx-mempool info``), frozen in
   ``tests/conformance/vectors/mempool/capacity.json`` by
   ``python -m vibe.tools.oracle.mempool_capacity_vectors``: the default
   capacity at the devnet ``conway`` profile and at preview's
   ``maxBlockBodySize``, and ``MempoolCapacityBytesOverride`` values that hit
   every branch of ``unitCount``. The test skips while the file is absent.
2. ``prop_Mempool_getCapacity`` transcribed from
   ouroboros-consensus ``test/consensus-test/Test/Consensus/Mempool.hs:282-298``
   over the mock block's ``simpleBlockCapacity = ByteSize32 512``
   (``src/unstable-mock-block/Ouroboros/Consensus/Mock/Ledger/Block.hs:659``)
   and its default ``simpleBlockCapacity <> simpleBlockCapacity``
   (Mempool.hs:458).
3. The constants read from the vendored Haskell sources, and the ``Word32``
   cases of ``Capacity.hs:79-90`` and ``Shelley/Ledger/Mempool.hs:414-439``.

4. Every component of the capacity (bytes, ExUnits memory and steps,
   reference-script bytes; m7.8.3b) against ``MsgReplyGetMeasures`` bytes a
   live 11.2.4 node wrote: the frozen devnet session
   ``tests/conformance/vectors/network/n2c_sessions.jsonl`` (no override),
   whose protocol parameters are shown to be those of
   ``capacity_devnet.json`` (``test_frozen_session_shares_the_devnet_pparams``),
   and ``tests/conformance/vectors/mempool/measures_devnet.json``, sizes,
   measures and protocol parameters recorded together in one run per case,
   with and without ``MempoolCapacityBytesOverride``, by
   ``tests/conformance/mempool_oracle/capture_mempool_measures.py`` under the
   devnet lock. That test skips while the file is absent.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import re
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoding import MIN_VERSION, Decoder
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.consensus.ledger.supports_mempool import (
    ByteSize32,
    TrivialTxMeasurePhase2,
    TxMeasure,
)
from vibe.cardano.consensus.shelley import mempool as cm
from vibe.cardano.consensus.shelley.mempool import (
    AlonzoMeasure,
    ExUnitsNatural,
    RefScriptSize,
    block_capacity_alonzo_measure,
    block_capacity_conway_measure,
    block_capacity_tx_measure_conway,
    from_ex_units,
    tx_in_block_size,
    txs_max_bytes,
)
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, OrdExUnits
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.mempool.api import (
    MempoolCapacityBytesOverride,
    NoMempoolCapacityBytesOverride,
)
from vibe.cardano.mempool.capacity import (
    compute_mempool_capacity,
    mempool_capacity_from_unit,
    mempool_capacity_unit_count,
)
from vibe.cardano.network.node_to_client.local_tx_monitor import codec as ltm_codec
from vibe.cardano.network.node_to_client.local_tx_monitor import type as ltm
from vibe.cardano.network.node_to_client.version import NodeToClientVersion

ROOT = Path(__file__).resolve().parents[4]
OC = ROOT / "vendor/ouroboros-consensus"
SHELLEY_MEMPOOL_HS = (
    OC / "ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Mempool.hs"
)
MOCK_BLOCK_HS = (
    OC / "ouroboros-consensus/src/unstable-mock-block/Ouroboros/Consensus/Mock/Ledger/Block.hs"
)
CONWAY_PPARAMS_HS = (
    ROOT / "vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/PParams.hs"
)
VECTORS = ROOT / "tests/conformance/vectors/mempool/capacity.json"

WORD32 = 2**32
NO = NoMempoolCapacityBytesOverride()


def _src(path: Path) -> str:
    if not path.is_file():
        pytest.fail(f"{path.relative_to(ROOT)} missing: run `git submodule update --init`")
    return path.read_text()


def _ov(n: int) -> MempoolCapacityBytesOverride:
    return MempoolCapacityBytesOverride(ByteSize32(n))


def _bytes(m: TxMeasure) -> int:  # type: ignore[type-arg]
    return m.tx_measure_byte_size().un_byte_size32


def _simple_block_capacity() -> int:
    m = re.search(r"^simpleBlockCapacity = ByteSize32 (\d+)$", _src(MOCK_BLOCK_HS), re.M)
    assert m
    return int(m.group(1))


def _simple(n: int) -> TxMeasure[ByteSize32, TrivialTxMeasurePhase2]:
    """The mock block's ``TxMeasure``: ``IgnoringOverflow ByteSize32`` and the trivial phase 2."""
    return TxMeasure(ByteSize32(n), TrivialTxMeasurePhase2())


class _Limits:
    """A ``TxLimits`` whose block capacity is fixed (the shape of the Haskell test blocks)."""

    def __init__(self, capacity: object) -> None:
        self.capacity = capacity

    def block_capacity_tx_measure(self, cfg: object, st: object) -> object:
        return self.capacity


class _ConwayLimits:
    """``blockCapacityTxMeasure`` of the Conway instance, over ``getPParams st`` (Mempool.hs:896)."""

    def block_capacity_tx_measure(self, cfg: object, st: ConwayPParams) -> object:
        return block_capacity_tx_measure_conway(st)


def _pp(
    max_bb: int, mem: int = 62_000_000, steps: int = 20_000_000_000, max_tx: int = 16384
) -> ConwayPParams:
    return dataclasses.replace(
        ConwayPParams.empty(),
        cpp_max_b_b_size=max_bb,
        cpp_max_tx_size=max_tx,
        cpp_max_block_ex_units=OrdExUnits(ExUnits(mem, steps)),
    )


# ---------------------------------------------------------------------------
# computeMempoolCapacity (Capacity.hs:56-90)
# ---------------------------------------------------------------------------


def test_default_capacity_is_two_blocks() -> None:
    """``NoMempoolCapacityBytesOverride -> 2``; the mock default is ``cap <> cap`` (Mempool.hs:458)."""
    cap = _simple_block_capacity()
    assert cap == 512
    got = compute_mempool_capacity(_Limits(_simple(cap)), None, None, NO)
    assert got == _simple(cap).plus(_simple(cap))
    assert _bytes(got) == 1024


@settings(max_examples=300, deadline=None)
@given(st.integers(0, 2**24))
def test_prop_mempool_get_capacity(capacity: int) -> None:
    """``prop_Mempool_getCapacity`` (Mempool.hs:282-298).

    ``stimes n simpleBlockCapacity`` with ``n = max 1 ((testCapacity + dnom - 1) `div` dnom)``.
    The Haskell generator draws capacities no larger than the mempool's txs, so
    the ``Word32`` sum never overflows there either.
    """
    dnom = _simple_block_capacity()
    got = compute_mempool_capacity(_Limits(_simple(dnom)), None, None, _ov(capacity))
    n = max(1, (capacity + dnom - 1) // dnom)
    assert got == _simple((n * dnom) % WORD32)


def test_unit_count_branches() -> None:
    """Every branch of ``unitCount`` at ``Word32`` (Capacity.hs:79-87)."""
    assert mempool_capacity_unit_count(64512, NO) == 2
    assert mempool_capacity_unit_count(64512, _ov(0)) == 1  # max 1
    assert mempool_capacity_unit_count(64512, _ov(1)) == 1
    assert mempool_capacity_unit_count(64512, _ov(64512)) == 1
    assert mempool_capacity_unit_count(64512, _ov(64513)) == 2  # rounded up
    # x + oneUnitBytes overflows Word32: rounds down instead.
    x = WORD32 - 1
    assert mempool_capacity_unit_count(64512, _ov(x)) == x // 64512
    x = WORD32 - 64512 + 1  # x + 64512 = 2^32 + 1
    assert mempool_capacity_unit_count(64512, _ov(x)) == x // 64512
    x = WORD32 - 64512 - 1  # x + 64512 = 2^32 - 1: no overflow, rounded up
    assert mempool_capacity_unit_count(64512, _ov(x)) == -(-x // 64512)
    # A zero-byte unit: ``div`` by zero throws in Haskell; the default does not divide.
    assert mempool_capacity_unit_count(0, NO) == 2
    with pytest.raises(ZeroDivisionError):
        mempool_capacity_unit_count(0, _ov(100))


def test_stimes_wraps_the_byte_size() -> None:
    """``stimes`` of ``IgnoringOverflow ByteSize32`` is ``Word32`` arithmetic (SupportsMempool.hs:549-553)."""
    unit = _simple(2**31 + 5)
    assert mempool_capacity_from_unit(unit, NO) == _simple(10)
    big = 1000
    assert mempool_capacity_from_unit(_simple(7), _ov(7 * big)) == _simple(7 * big)


def test_every_component_scales_with_the_unit_count() -> None:
    """``stimes`` multiplies the whole measure, not just its byte size (Capacity.hs:89-90)."""
    pp = _pp(65536)
    cap = compute_mempool_capacity(_ConwayLimits(), None, pp, _ov(300_000))
    unit = block_capacity_tx_measure_conway(pp)
    assert unit == TxMeasure(
        AlonzoMeasure(ByteSize32(64512), ExUnitsNatural(62_000_000, 20_000_000_000)),
        RefScriptSize(ByteSize32(1024 * 1024)),
    )
    n = 5  # ceil(300000 / 64512)
    assert cap == TxMeasure(
        AlonzoMeasure(ByteSize32(n * 64512), ExUnitsNatural(n * 62_000_000, n * 20_000_000_000)),
        RefScriptSize(ByteSize32(n * 1024 * 1024)),
    )
    assert cap.tx_measure_metric_ex_units_memory() == n * 62_000_000
    assert cap.tx_measure_metric_ex_units_steps() == n * 20_000_000_000
    assert cap.tx_measure_metric_ref_scripts_size_bytes() == ByteSize32(n * 1024 * 1024)


# ---------------------------------------------------------------------------
# The Conway measure (Shelley/Ledger/Mempool.hs)
# ---------------------------------------------------------------------------


def test_overhead_constants_match_the_haskell_source() -> None:
    """``fixedBlockBodyOverhead`` and ``perTxOverhead`` (Mempool.hs:200-205)."""
    src = _src(SHELLEY_MEMPOOL_HS)
    assert (
        int(re.search(r"^fixedBlockBodyOverhead = (\d+)$", src, re.M).group(1))
        == cm.FIXED_BLOCK_BODY_OVERHEAD
    )  # type: ignore[union-attr]
    assert int(re.search(r"^perTxOverhead = (\d+)$", src, re.M).group(1)) == cm.PER_TX_OVERHEAD  # type: ignore[union-attr]


def test_ref_script_limits_match_the_conway_pparams_source() -> None:
    """``ppMaxRefScriptSizePerTxG``/``PerBlockG`` are constants (Conway PParams.hs:982-983)."""
    src = _src(CONWAY_PPARAMS_HS)

    def const(name: str) -> int:
        m = re.search(rf"^\s+{name} = L\.to \. const \$ (\d+) \* (\d+)$", src, re.M)
        assert m, name
        return int(m.group(1)) * int(m.group(2))

    assert const("ppMaxRefScriptSizePerTxG") == cm.MAX_REF_SCRIPT_SIZE_PER_TX == 204_800
    assert const("ppMaxRefScriptSizePerBlockG") == cm.MAX_REF_SCRIPT_SIZE_PER_BLOCK == 1_048_576


def test_txs_max_bytes_is_word32_subtraction() -> None:
    """``maxBlockBodySize - fixedBlockBodyOverhead`` at ``Word32`` (Mempool.hs:414-424)."""
    assert txs_max_bytes(_pp(90112)) == ByteSize32(89088)
    assert txs_max_bytes(_pp(65536)) == ByteSize32(64512)
    assert txs_max_bytes(_pp(1024)) == ByteSize32(0)
    assert txs_max_bytes(_pp(1000)) == ByteSize32(WORD32 - 24)


def test_tx_in_block_size() -> None:
    """``guard (txsz <= limit)`` then ``txsz + perTxOverhead`` (Mempool.hs:426-439)."""
    pp = _pp(65536, max_tx=16384)
    assert tx_in_block_size(pp, 0) == ByteSize32(4)
    assert tx_in_block_size(pp, 300) == ByteSize32(304)
    assert tx_in_block_size(pp, 16384) == ByteSize32(16388)
    assert tx_in_block_size(pp, 16385) is None
    wide = _pp(65536, max_tx=WORD32 - 1)
    assert tx_in_block_size(wide, WORD32 - 2) == ByteSize32(2)  # Word32 sum wraps


def test_block_capacity_conway_measure() -> None:
    """``(blockCapacityAlonzoMeasure, RefScriptSize ppMaxRefScriptSizePerBlockG)`` (Mempool.hs:622-633, 739-753)."""
    pp = _pp(90112, mem=62_000_000, steps=20_000_000_000)
    alonzo = block_capacity_alonzo_measure(pp)
    assert alonzo == AlonzoMeasure(ByteSize32(89088), ExUnitsNatural(62_000_000, 20_000_000_000))
    assert block_capacity_conway_measure(pp) == (alonzo, RefScriptSize(ByteSize32(1_048_576)))
    assert block_capacity_tx_measure_conway(pp) == TxMeasure(
        alonzo, RefScriptSize(ByteSize32(1_048_576))
    )
    assert from_ex_units(ExUnits(3, 4)) == ExUnitsNatural(3, 4)


def test_alonzo_measure_is_componentwise() -> None:
    """The generic ``Measure`` of ``AlonzoMeasure`` and its metrics (Mempool.hs:593-617)."""
    a = AlonzoMeasure(ByteSize32(WORD32 - 1), ExUnitsNatural(5, 100))
    b = AlonzoMeasure(ByteSize32(2), ExUnitsNatural(7, 50))
    assert a.plus(b) == AlonzoMeasure(
        ByteSize32(1), ExUnitsNatural(12, 150)
    )  # bytes wrap, ExUnits do not
    assert a.min(b) == AlonzoMeasure(ByteSize32(2), ExUnitsNatural(5, 50))
    assert a.max(b) == AlonzoMeasure(ByteSize32(WORD32 - 1), ExUnitsNatural(7, 100))
    assert AlonzoMeasure.zero().plus(a) == a
    assert (
        a.tx_measure_byte_size() == a.tx_measure_metric_tx_size_bytes() == ByteSize32(WORD32 - 1)
    )
    assert (a.tx_measure_metric_ex_units_memory(), a.tx_measure_metric_ex_units_steps()) == (
        5,
        100,
    )
    r, s = RefScriptSize(ByteSize32(WORD32 - 1)), RefScriptSize(ByteSize32(3))
    assert r.plus(s) == RefScriptSize(ByteSize32(2))
    assert r.min(s) == s and r.max(s) == r and RefScriptSize.zero().plus(s) == s
    assert s.tx_measure_metric_ref_scripts_size_bytes() == ByteSize32(3)
    with pytest.raises(ValueError):
        ExUnitsNatural(-1, 0)


# ---------------------------------------------------------------------------
# Against a live cardano-node 11.2.4 (LocalTxMonitor GetSizes)
# ---------------------------------------------------------------------------


def _vector_cases() -> list[dict]:
    if not VECTORS.is_file():
        return []
    return json.loads(VECTORS.read_text())["cases"]


@pytest.mark.conformance
@pytest.mark.parametrize(
    "case", _vector_cases() or [None], ids=lambda c: c["label"] if c else "absent"
)
def test_capacity_in_bytes_matches_cardano_node(case: dict | None) -> None:
    """The vibe byte capacity equals ``capacityInBytes`` from a live 11.2.4 node.

    ``capacityInBytes = unByteSize32 (txMeasureByteSize capacity)``
    (MiniProtocol/LocalTxMonitor/Server.hs:68-73), where the capacity is
    ``computeMempoolCapacity`` of the ticked ledger state. The node starts on
    the case's genesis with no chain, so its mempool ledger is the Conway
    state ticked to slot 0, whose ``maxBlockBodySize`` and
    ``maxBlockExUnits`` are the genesis values recorded in the case.
    """
    if case is None:
        pytest.skip(
            "tests/conformance/vectors/mempool/capacity.json absent: "
            "run python -m vibe.tools.oracle.mempool_capacity_vectors"
        )
    assert case["tx_mempool_info"]["slot"] == 0, case  # the mempool ledger is ticked to slot 0
    pp = _pp(case["max_block_body_size"], *case["max_block_ex_units"])
    raw = case["override"]
    override = NO if raw is None or raw == "NoOverride" else _ov(raw)
    cap = compute_mempool_capacity(_ConwayLimits(), None, pp, override)
    assert _bytes(cap) == case["tx_mempool_info"]["capacityInBytes"]


DEVNET_VECTOR = ROOT / "tests/conformance/vectors/mempool/capacity_devnet.json"


@pytest.mark.conformance
def test_capacity_in_bytes_matches_devnet_node() -> None:
    """The devnet Haskell node's ``capacityInBytes`` against its own protocol parameters.

    Captured by ``infra/ledger-oracle/scripts/mempool_capacity_devnet.sh``
    under the devnet lock, on a node whose tip is a Conway block, with no
    ``MempoolCapacityBytesOverride``. Only the two parameters the capacity
    reads are taken from ``query protocol-parameters`` (``maxBlockBodySize``,
    ``maxBlockExecutionUnits``, the ``ppName``s of Conway PParams.hs).
    """
    if not DEVNET_VECTOR.is_file():
        pytest.skip(
            "tests/conformance/vectors/mempool/capacity_devnet.json absent: run "
            "infra/ledger-oracle/scripts/mempool_capacity_devnet.sh through infra/devnet/devnet-run"
        )
    doc = json.loads(DEVNET_VECTOR.read_text())
    assert doc["tip"]["era"] == "Conway" and doc["meta"]["override"] is None
    pp_json = doc["protocol_parameters"]
    ex = pp_json["maxBlockExecutionUnits"]
    pp = _pp(pp_json["maxBlockBodySize"], ex["memory"], ex["steps"])
    cap = compute_mempool_capacity(_ConwayLimits(), None, pp, NO)
    assert _bytes(cap) == doc["tx_mempool_info"]["capacityInBytes"]


# ---------------------------------------------------------------------------
# Every component against a live 11.2.4 MsgReplyGetMeasures (m7.8.3b)
# ---------------------------------------------------------------------------

N2C_SESSIONS = ROOT / "tests/conformance/vectors/network/n2c_sessions.jsonl"
N2C_SESSIONS_META = ROOT / "tests/conformance/vectors/network/n2c_sessions.meta.json"
SESSION_CAPTURE = ROOT / "infra/ledger-oracle/scripts/n2c_session_capture.py"
SESSION_CHAIN = ROOT / "infra/ledger-oracle/scripts/apply_tx_corpus.py"
DEVNET_CONWAY_ENV = ROOT / "tests/conformance/vectors/ledger/devnet-conway/env"
DB_SYNTHESIZER_HS = OC / "ouroboros-consensus-cardano/app/db-synthesizer.hs"
LTM_SERVER_HS = (
    OC / "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/"
    "LocalTxMonitor/Server.hs"
)
MEASURES_VECTOR = ROOT / "tests/conformance/vectors/mempool/measures_devnet.json"
MEASURES_CAPTURE = ROOT / "tests/conformance/mempool_oracle/capture_mempool_measures.py"
TEMPLATE_CONFIG = ROOT / "vendor/cardano-node/configuration/cardano/testnet-template-config.json"


def _raw(b: bytes) -> bytes:
    return b


def _read_raw(d: Decoder) -> bytes:
    return d.with_slice(lambda d: d.skip_term())[1]  # type: ignore[attr-defined]


def _word64(n: int) -> bytes:
    e = Encoder(MIN_VERSION)
    e.encode_word64(n)
    return e.result()


#: vibe's LocalTxMonitor codec at NodeToClientV_23 (tx ids and txs opaque).
LTM = ltm_codec.cardano_codec_local_tx_monitor(
    NodeToClientVersion.NodeToClientV_23,
    _raw,
    _read_raw,
    _raw,
    _read_raw,
    _word64,
    lambda d: d.decode_word64(),
)
GET_SIZES = ltm.StBusy(ltm.StBusyKind.GetSizes)
GET_MEASURES = ltm.StBusy(ltm.StBusyKind.GetMeasures)

#: The ``MeasureName`` patterns of Server.hs:142-152.
MEASURE_NAMES = {
    "TransactionBytes": "transaction_bytes",
    "ExUnitsSteps": "ex_units_steps",
    "ExUnitsMemory": "ex_units_memory",
    "ReferenceScriptsBytes": "reference_scripts_bytes",
}


def _mk_measures_map(size: TxMeasure, capacity: TxMeasure) -> dict:  # type: ignore[type-arg]
    """``mkMeasuresMap`` (Server.hs:105-140): each metric of the mempool's size and of its capacity.

    The byte metrics are ``fromIntegral . unByteSize32``, the ExUnits ones
    ``fromIntegral`` of the ``Natural``s (Server.hs:139-140).
    """
    sc = ltm.SizeAndCapacity
    return {
        MEASURE_NAMES["TransactionBytes"]: sc(
            size.tx_measure_metric_tx_size_bytes().un_byte_size32,
            capacity.tx_measure_metric_tx_size_bytes().un_byte_size32,
        ),
        MEASURE_NAMES["ExUnitsMemory"]: sc(
            size.tx_measure_metric_ex_units_memory(),
            capacity.tx_measure_metric_ex_units_memory(),
        ),
        MEASURE_NAMES["ExUnitsSteps"]: sc(
            size.tx_measure_metric_ex_units_steps(),
            capacity.tx_measure_metric_ex_units_steps(),
        ),
        MEASURE_NAMES["ReferenceScriptsBytes"]: sc(
            size.tx_measure_metric_ref_scripts_size_bytes().un_byte_size32,
            capacity.tx_measure_metric_ref_scripts_size_bytes().un_byte_size32,
        ),
    }


def _expected_measures(capacity: TxMeasure) -> ltm.MsgReplyGetMeasures:  # type: ignore[type-arg]
    """``recvMsgGetMeasures`` on an empty snapshot (Server.hs:75-84).

    ``txsMeasures = foldl plus zero []`` is the Conway ``zero`` and ``txCount``
    is 0.
    """
    zero = TxMeasure(AlonzoMeasure.zero(), RefScriptSize.zero())
    return ltm.MsgReplyGetMeasures(ltm.MempoolMeasures(0, _mk_measures_map(zero, capacity)))


def _check_ltm_session(rows: list[dict], capacity: TxMeasure) -> None:  # type: ignore[type-arg]
    """The node's ``MsgReplyGetSizes`` and ``MsgReplyGetMeasures`` against vibe's ``capacity``.

    Sizes: ``capacityInBytes = unByteSize32 (txMeasureByteSize capacity)`` on an
    empty mempool (Server.hs:66-74). Measures: decoded with vibe's codec and
    compared field by field, then vibe's expected reply re-encoded and compared
    with the node's bytes.
    """
    sizes = [r for r in rows if r.get("reply_state") == "StBusy GetSizes"]
    measures = [r for r in rows if r.get("reply_state") == "StBusy GetMeasures"]
    assert len(sizes) == len(measures) == 1, rows
    wire = bytes.fromhex(sizes[0]["received_hex"])
    got_sizes, rest = LTM.decode(GET_SIZES, wire)
    assert rest == b""
    assert got_sizes == ltm.MsgReplyGetSizes(
        ltm.MempoolSizeAndCapacity(
            capacity_in_bytes=_bytes(capacity), size_in_bytes=0, number_of_txs=0
        )
    )
    wire = bytes.fromhex(measures[0]["received_hex"])
    got, rest = LTM.decode(GET_MEASURES, wire)
    assert rest == b""
    want = _expected_measures(capacity)
    assert got == want
    assert LTM.encode(want) == wire


def _session_rows() -> list[dict]:
    if not N2C_SESSIONS.is_file():
        pytest.fail(f"{N2C_SESSIONS.relative_to(ROOT)} missing (it is committed)")
    return [
        r
        for r in (json.loads(x) for x in N2C_SESSIONS.read_text().splitlines() if x)
        if r["session"] == "local-tx-monitor"
    ]


def _devnet_doc() -> dict:
    if not DEVNET_VECTOR.is_file():
        pytest.fail(f"{DEVNET_VECTOR.relative_to(ROOT)} missing (it is committed)")
    return json.loads(DEVNET_VECTOR.read_text())


def _pp_of(pp_json: dict) -> ConwayPParams:
    """The parameters the capacity reads, by their ``query protocol-parameters`` names."""
    ex = pp_json["maxBlockExecutionUnits"]
    return _pp(pp_json["maxBlockBodySize"], ex["memory"], ex["steps"], pp_json["maxTxSize"])


def test_measure_names_match_the_haskell_source() -> None:
    """The four ``MeasureName`` patterns (Server.hs:142-152)."""
    found = dict(re.findall(r'^pattern (\w+) = MeasureName "(\w+)"$', _src(LTM_SERVER_HS), re.M))
    assert found == MEASURE_NAMES


def test_frozen_session_shares_the_devnet_pparams() -> None:
    """The frozen GetMeasures session and ``capacity_devnet.json`` ran on the same parameters.

    The session file records no protocol parameters, so this shows, from the
    repo, that the parameters ``computeMempoolCapacity`` reads were those
    ``capacity_devnet.json`` recorded:

    * the session's chain is ``apply_tx_corpus.chain``, a fresh
      ``init_env.py --profile conway`` environment (cardano-testnet
      ``create-env`` defaults; no flag changes a block limit), and the
      capacity capture's profile is ``conway`` too;
    * the frozen ``devnet-conway`` environment, an earlier output of the same
      ``apply_tx_corpus.chain``, has the recorded ``maxBlockBodySize``,
      ``maxTxSize``, ``maxBlockExUnits`` and protocol version in its genesis;
    * the session's chain is forged by ``db-synthesizer``, whose ``genTxs``
      is ``pure []`` (ouroboros-consensus-cardano app/db-synthesizer.hs:42):
      no transaction, so no governance action, so its Conway parameters stay
      the genesis ones at every epoch;
    * both nodes answered the same ``capacityInBytes``.
    """
    meta = json.loads(N2C_SESSIONS_META.read_text())
    assert meta["target"] == "cardano-node 11.2.4" and meta["network_magic"] == 42
    assert meta["tip"]["era"] == "Conway"
    assert "corpus.chain(args.out)" in _src(SESSION_CAPTURE)
    assert re.search(r'"/opt/devnet/init_env\.py", "--profile", "conway"', _src(SESSION_CHAIN)), (
        "the session chain's profile"
    )
    assert re.search(r"^  genTxs _ _ _ _ = pure \[\]$", _src(DB_SYNTHESIZER_HS), re.M)

    doc = _devnet_doc()
    assert doc["meta"]["profile"] == "conway" and doc["tip"]["era"] == "Conway"
    pp_json = doc["protocol_parameters"]
    shelley = json.loads((DEVNET_CONWAY_ENV / "shelley-genesis.json").read_text())
    alonzo = json.loads((DEVNET_CONWAY_ENV / "alonzo-genesis.json").read_text())
    assert shelley["protocolParams"]["maxBlockBodySize"] == pp_json["maxBlockBodySize"]
    assert shelley["protocolParams"]["maxTxSize"] == pp_json["maxTxSize"]
    assert shelley["protocolParams"]["protocolVersion"] == pp_json["protocolVersion"]
    assert alonzo["maxBlockExUnits"] == pp_json["maxBlockExecutionUnits"]

    sizes = [r for r in _session_rows() if r.get("reply_state") == "StBusy GetSizes"]
    got, _ = LTM.decode(GET_SIZES, bytes.fromhex(sizes[0]["received_hex"]))
    assert got.sizes.capacity_in_bytes == doc["tx_mempool_info"]["capacityInBytes"]


@pytest.mark.conformance
def test_every_capacity_component_matches_the_frozen_get_measures() -> None:
    """The vibe capacity at the devnet parameters, every component, against the node's GetMeasures.

    The node is the frozen m7.8.2a session (no ``MempoolCapacityBytesOverride``):
    ``830c00a4...`` carries ``transaction_bytes`` 129024, ``ex_units_memory``
    124000000, ``ex_units_steps`` 40000000000 and ``reference_scripts_bytes``
    2097152, each against a size of 0. Its parameters are
    ``capacity_devnet.json``'s (the test above).
    """
    pp = _pp_of(_devnet_doc()["protocol_parameters"])
    cap = compute_mempool_capacity(_ConwayLimits(), None, pp, NO)
    _check_ltm_session(_session_rows(), cap)


def _measures_cases() -> list[dict]:
    if not MEASURES_VECTOR.is_file():
        return []
    return json.loads(MEASURES_VECTOR.read_text())["cases"]


@pytest.mark.conformance
@pytest.mark.parametrize(
    "case", _measures_cases() or [None], ids=lambda c: c["label"] if c else "absent"
)
def test_every_capacity_component_matches_cardano_node(case: dict | None) -> None:
    """Sizes, measures and parameters from one 11.2.4 node run per case, with and without an override.

    The parameters are the node's own ``query protocol-parameters`` answer in
    the same run, so the comparison needs no provenance argument.
    """
    if case is None:
        pytest.skip(
            "tests/conformance/vectors/mempool/measures_devnet.json absent: run "
            "infra/devnet/devnet-run --purpose 'm7.8.3b mempool measures' --duration 20m -- "
            "python3 tests/conformance/mempool_oracle/capture_mempool_measures.py"
        )
    meta = json.loads(MEASURES_VECTOR.read_text())["meta"]
    assert meta["target"] == "cardano-node 11.2.4" and meta["profile"] == "conway"
    assert case["tip"]["era"] == "Conway"
    override = NO if case["override"] is None else _ov(case["override"])
    cap = compute_mempool_capacity(
        _ConwayLimits(), None, _pp_of(case["protocol_parameters"]), override
    )
    _check_ltm_session(case["local_tx_monitor"], cap)


def _measures_capture():
    spec = importlib.util.spec_from_file_location("capture_mempool_measures", MEASURES_CAPTURE)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_measures_capture_plan_is_vibes_encoding() -> None:
    """Every message the capture sends is vibe's encoding of the intended message in its state."""
    sent: list[tuple[str, bytes]] = []

    def send(state: str, msg: bytes, _reply: str | None) -> None:
        sent.append((state, msg))

    _measures_capture().ltm_plan(send)
    states = {"StIdle": ltm.StIdle, "StAcquired": ltm.StAcquired}
    kinds = []
    for state, msg in sent:
        decoded, rest = LTM.decode(states[state], msg)
        assert rest == b"" and decoded.from_state == states[state]
        assert LTM.encode(decoded) == msg
        kinds.append(type(decoded))
    assert kinds == [
        ltm.MsgAcquire,
        ltm.MsgGetSizes,
        ltm.MsgGetMeasures,
        ltm.MsgRelease,
        ltm.MsgDone,
    ]


def test_the_measures_capture_config_is_cardano_nodes_template() -> None:
    """The capture's legacy configuration is cardano-node's testnet template on the env's genesis.

    ``TEMPLATE`` is ``configuration/cardano/testnet-template-config.json`` less
    the genesis file names, ``DijkstraGenesisFile`` and ``TraceOptions``; the
    override is the top-level ``MempoolCapacityBytesOverride`` key, absent
    for the default (POM.hs:473-485).
    """
    mod = _measures_capture()
    template = json.loads(_src(TEMPLATE_CONFIG))
    for key in (
        "ByronGenesisFile",
        "ShelleyGenesisFile",
        "AlonzoGenesisFile",
        "ConwayGenesisFile",
        "DijkstraGenesisFile",
        "TraceOptions",
    ):
        template.pop(key)
    assert mod.TEMPLATE == template

    v2 = json.loads((DEVNET_CONWAY_ENV / "configuration.yaml").read_text())["Configuration"]
    cfg = mod.legacy_config(DEVNET_CONWAY_ENV, 300_000)
    assert cfg["MempoolCapacityBytesOverride"] == 300_000
    assert "MempoolCapacityBytesOverride" not in mod.legacy_config(DEVNET_CONWAY_ENV, None)
    for era in ("Byron", "Shelley", "Alonzo", "Conway"):
        assert cfg[f"{era}GenesisFile"] == str(
            DEVNET_CONWAY_ENV / v2["Protocol"][f"{era}GenesisFile"]
        )
        assert cfg[f"{era}GenesisHash"] == v2["Protocol"][f"{era}GenesisHash"]
    assert {k: cfg[k] for k in v2["Testing"]} == v2["Testing"]
    assert cfg["TestConwayHardForkAtEpoch"] == 0 and cfg["ExperimentalHardForksEnabled"] is False
    labels = [c[0] for c in mod.CASES]
    assert len(set(labels)) == len(labels)
    assert [c for c in mod.CASES if c[1] == "v2"] == [("v2-env-default", "v2", None)]
