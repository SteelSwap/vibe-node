"""The mempool does not favour small txs over large ones (m7.8.7a).

A port of consensus-test's ``Test.Consensus.Mempool.Fairness``
(``vendor/ouroboros-consensus/ouroboros-consensus/test/consensus-test/Test/Consensus/Mempool/Fairness.hs``,
ouroboros-consensus 5.5.0.0) and its test block (``Fairness/TestBlock.hs``):
a mempool of capacity 100 bytes (``mkCapacityBytesOverride 100`` over a
one-byte block capacity, TestBlock.hs:128-131), no timeouts; three threads
add 1-byte txs forever, three add 10-byte txs forever (after a 1 ms head
start of the small ones), and a remover takes the oldest tx out every 1 ms
until it has 1000. Fair means ``|small - large| / (small + large) <= 0.2``
(Fairness.hs:53-62, 93-174). The FIFOs of ``implAddTx`` (Update.hs:81-110)
are what make it hold: without them a large tx would rarely find 10 bytes
free.
"""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.ledger.supports_mempool import (
    ByteSize32,
    ReapplyTxsResult,
    TrivialTxMeasurePhase2,
    TxMeasure,
)
from vibe.cardano.mempool.api import (
    AddTxOnBehalfOf,
    MempoolCapacityBytesOverride,
    mk_capacity_bytes_override,
)
from vibe.cardano.mempool.init import MempoolImpl, open_mempool_without_sync_thread
from vibe.cardano.mempool.internal_state import LedgerInterface, MempoolLedgerDBView
from vibe.cardano.network.block import ORIGIN
from vibe.core.resource_registry import with_async
from vibe.core.stm import BLOCKING, RetryTransaction, atomically

MEMPOOL_MAX_CAPACITY = 100
SMALL_TX_SIZE = 1
LARGE_TX_SIZE = 10
NR_OF_TXS_TO_COLLECT = 1_000
TOLERANCE_THRESHOLD = 0.2


@dataclass(frozen=True, slots=True)
class Tx:
    """``data Tx = Tx {txNumber :: Int, txSize :: ByteSize32}`` (TestBlock.hs:55-57); ``GenTx`` and ``TxId`` alike."""

    tx_number: int
    tx_size: int


@dataclass(frozen=True, slots=True)
class ValidatedGenTx:
    """``newtype Validated (GenTx TestBlock) = ValidatedGenTx (GenTx TestBlock)`` (TestBlock.hs:88-91)."""

    tx: Tx


class FairnessInstances:
    """The instances of ``TestBlockWith Tx`` (TestBlock.hs:98-167): every tx valid, no ledger tables."""

    def apply_tx(
        self, cfg: Any, wti: Any, slot: int, tx: Tx, st: Any
    ) -> tuple[Any, ValidatedGenTx]:
        return st, ValidatedGenTx(tx)

    def reapply_txs(self, cfg: Any, slot: int, txs: Any, st: Any) -> ReapplyTxsResult:
        return ReapplyTxsResult((), tuple(txs), st)

    def tx_forget_validated(self, vtx: ValidatedGenTx) -> Tx:
        return vtx.tx

    def get_transaction_key_sets(self, tx: Tx) -> frozenset[Any]:
        return frozenset()

    def prepend_mempool_diffs(self, st1: Any, st2: Any) -> Any:
        return st2

    def apply_mempool_diffs(self, values: Any, keys: Any, st: Any) -> Any:
        return st

    def mk_mempool_apply_tx_error(self, st: Any, reason: str) -> None:
        return None  # nothingMkMempoolApplyTxError (TestBlock.hs:121)

    def tx_measure_phase1(self, cfg: Any, st: Any, tx: Tx) -> ByteSize32:
        return ByteSize32(tx.tx_size)

    def tx_measure_phase2(self, cfg: Any, st: Any, tx: Tx) -> TrivialTxMeasurePhase2:
        return TrivialTxMeasurePhase2()

    def block_capacity_tx_measure(self, cfg: Any, st: Any) -> TxMeasure:
        return TxMeasure(ByteSize32(1), TrivialTxMeasurePhase2())

    def tx_measure_zero(self) -> TxMeasure:
        return TxMeasure(ByteSize32(0), TrivialTxMeasurePhase2())

    def tx_id(self, tx: Tx) -> Tx:
        return tx

    def show_tx_id(self, txid: Tx) -> str:
        return repr(txid)

    def get_tip(self, st: Any) -> Any:
        return ORIGIN

    def apply_chain_tick(self, cfg: Any, slot: int, st: Any) -> Any:
        return st

    def minimum_possible_slot_no(self) -> int:
        return 0

    def empty_keys(self) -> frozenset[Any]:
        return frozenset()

    def union_keys(self, a: Any, b: Any) -> frozenset[Any]:
        return frozenset()

    def empty_values(self) -> dict[Any, Any]:
        return {}

    def union_values(self, a: Any, b: Any) -> dict[Any, Any]:
        return {}

    def restrict_values(self, values: Any, keys: Any) -> dict[Any, Any]:
        return {}

    def empty_diffs(self) -> dict[Any, Any]:
        return {}

    def raw_prepend_diffs(self, d1: Any, d2: Any) -> dict[Any, Any]:
        return {}

    def project_ledger_tables(self, st: Any) -> dict[Any, Any]:
        return {}

    def with_ledger_tables(self, st: Any, tables: Any) -> Any:
        return st

    def forget_ledger_tables(self, st: Any) -> Any:
        return st


class _Forker:
    def roforker_close(self) -> None:
        pass

    def roforker_read_tables(self, keys: Any) -> dict[Any, Any]:
        return {}


def _mempool() -> MempoolImpl:
    """Fairness.hs:98-130: a constant ledger, ``mkCapacityBytesOverride mempoolMaxCapacity``, no timeouts."""
    li = LedgerInterface(lambda _tx: MempoolLedgerDBView("NoPayLoadDependentState", _Forker))
    override: MempoolCapacityBytesOverride = mk_capacity_bytes_override(
        ByteSize32(MEMPOOL_MAX_CAPACITY)
    )
    return open_mempool_without_sync_thread(
        FairnessInstances(), li, None, override, None, lambda _e: None
    )


def _adders(mempool: MempoolImpl, size: int, stop: threading.Event, head_start: float) -> None:
    """``adders``: three threads adding txs of ``size`` with random ids forever (Fairness.hs:205-222)."""

    def adder() -> None:
        rng = random.Random()
        while not stop.is_set():
            mempool.add_tx(AddTxOnBehalfOf.ADD_TX_FOR_REMOTE_PEER, Tx(rng.getrandbits(62), size))

    def all3() -> None:
        time.sleep(head_start)
        with_async(
            adder,
            lambda _a: with_async(adder, lambda _b: with_async(adder, lambda _c: stop.wait())),
        )

    threading.Thread(target=all3, daemon=True).start()


def _remover(mempool: MempoolImpl, total: int) -> list[Tx]:
    """``remover``: every 1 ms take the oldest tx out, until ``total`` (Fairness.hs:224-252)."""
    removed: list[Tx] = []

    def get_a_tx(tx: Any) -> Tx:
        txs = mempool.get_snapshot(tx).snapshot_txs
        if not txs:
            raise RetryTransaction
        return txs[0][0].tx

    while len(removed) < total:
        time.sleep(0.001)
        gtx = atomically(get_a_tx, max_retries=BLOCKING)
        mempool.remove_txs_even_if_valid([gtx])
        removed.append(gtx)
    return removed


def test_tx_size_fairness() -> None:
    """``testTxSizeFairness``: "There is no substantial bias in added transaction sizes" (Fairness.hs:53-62)."""
    mempool = _mempool()
    stop = threading.Event()
    try:
        _adders(mempool, SMALL_TX_SIZE, stop, 0.0)
        _adders(mempool, LARGE_TX_SIZE, stop, 0.001)
        time.sleep(0.001)
        txs = _remover(mempool, NR_OF_TXS_TO_COLLECT)
    finally:
        stop.set()
    nr_small = sum(1 for t in txs if t.tx_size <= SMALL_TX_SIZE)
    nr_large = len(txs) - nr_small
    assert len(txs) == NR_OF_TXS_TO_COLLECT
    ratio = abs(nr_small - nr_large) / (nr_small + nr_large)
    assert ratio <= TOLERANCE_THRESHOLD, (nr_small, nr_large, ratio)
