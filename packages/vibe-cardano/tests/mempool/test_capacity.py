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

The ExUnits and reference-script components of the capacity are checked
against the formula only: the live check of those needs LocalTxMonitor
``GetMeasures`` (module 8.2), which is deferred.
"""

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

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
