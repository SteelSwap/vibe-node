"""The hard fork ``reapplyTxs`` over the M7.4.21 corpus (m7.8.9c, BHFC-M2 / LTX-2).

For every corpus case Haskell's ``applyTx`` accepts (outside the PlutusV3
``PHASE2_KINDS``, m7.4.9b), the HFC ``reapplyTxs``
(``HardFork/Combinator/Mempool.hs:132-222``, ``ReapplyTxs`` arm :182-197) on a
Conway ticked state must give exactly the verdicts of Conway's own
``reapplyTxs``, injected: an invalidated tx's reason wrapped in
``HardForkApplyTxErrFromEra``, a validated one in ``HardForkValidatedGenTx``
with its diffs and extra passed through, the state the era's.

Conway's instance (m7.8.9b's ``ConwayLedgerSupportsMempool``) is not on this
branch, so the era entry is :class:`StandInConwayMempool`: the class default
``reapplyTxs`` (a left fold of ``reapplyTx``, Ledger/SupportsMempool.hs:181-201)
over ``vibe.cardano.ledger.api.mempool.reapply_validated_tx``, the call
``reapplyShelleyTx`` makes (Shelley/Ledger/Mempool.hs:350-380). It is installed
with ``with_era_ledger_supports_mempool`` and never reaches ``src``. The real
run, with m7.8.9b's instance under ``MempoolImpl``'s revalidation, is m7.8.9d's
``test_cardano_mempool.py::test_revalidation_matches_haskell``; this file stays the
check that the HFC injects the era's verdicts unchanged.

The verdicts are also Haskell's frozen ones (``pv*/verdicts.jsonl.gz``): at the
state ``applyTx`` validated against, every accepted case is validated again;
at the other protocol version's state (the major version changed,
``reapplyValidatedTx`` validates in full, Ledger/API/Mempool.hs:428-436) the
verdict is Haskell's ``applyTx`` verdict there, error bytes included.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.combinator import mempool as hfm
from vibe.cardano.consensus.hardfork.combinator.ledger import TickedHardForkLedgerState
from vibe.cardano.consensus.hardfork.combinator.serialise_disk import decode_disk_ledger_state
from vibe.cardano.consensus.hardfork.combinator.state import (
    TRANSITION_IMPOSSIBLE,
    Current,
    HardForkLedgerConfig,
    HardForkState,
)
from vibe.cardano.consensus.ledger.supports_mempool import Invalidated, ReapplyTxsResult
from vibe.cardano.serialization.gentx import GenTx
from vibe.tools.conformance import tx_corpus, txdiff

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

ROWS = tx_corpus.load_cases()
SHARDS = tx_corpus.shards(len(ROWS))
PVS = tx_corpus.PVS
PHASE2 = tx_corpus.PHASE2_KINDS
CONWAY = int(CardanoEra.CONWAY)
GOLD = tx_corpus.REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
DISK = GOLD / "disk/LedgerState_Conway"
LEDGER_CONFIG = GOLD / "QueryVersion3/CardanoNodeToClientVersion19/LedgerConfig"


@dataclass(frozen=True, slots=True)
class StandInShelleyValidatedTx:
    """The shape of m7.8.9b's ``ShelleyValidatedTx(tx_id, vtx)`` (Shelley/Ledger/Mempool.hs:147)."""

    tx_id: Any
    vtx: Any


class StandInConwayMempool:
    """Conway's era entry for this test only (module docstring), on one corpus state."""

    def __init__(self, sink: tx_corpus.CorpusLibrarySink) -> None:
        self.sink = sink

    def tx_forget_validated(self, v: StandInShelleyValidatedTx) -> GenTx:
        """``ShelleyTx txid (SL.extractValidatedTx vtx)`` (Shelley/Ledger/Mempool.hs:217)."""
        return GenTx(CONWAY, v.tx_id, v.vtx.st_ann_tx.tx)

    def reapply_txs(self, _cfg: Any, _slot: int, txs: Any, st: Any) -> ReapplyTxsResult:
        """The class default: a left fold of ``reapplyTx`` (Ledger/SupportsMempool.hs:181-201)."""
        from vibe.cardano.ledger.api import mempool

        bad, good, cur = [], [], st
        for v, diffs, extra in txs:
            out = mempool.reapply_validated_tx(self.sink.globals, self.sink.env, cur, v.vtx)
            if isinstance(out, mempool.ApplyTxError):
                bad.append(Invalidated(self.tx_forget_validated(v), out))
            else:
                good.append((v, diffs, extra))
                cur = out
        return ReapplyTxsResult(tuple(bad), tuple(good), cur)


_SINKS: dict[int, tx_corpus.CorpusLibrarySink] = {}


def _prepared(pv: int) -> tx_corpus.CorpusLibrarySink:
    if pv not in _SINKS:
        s = tx_corpus.CorpusLibrarySink(pv)
        s.prepare(ROWS, tx_corpus.load_verdicts(pv))
        _SINKS[pv] = s
    return _SINKS[pv]


def _ticked(state: Any) -> TickedHardForkLedgerState:
    """A Conway ticked telescope (the Haskell ``LedgerState_Conway`` golden's past eras)
    whose current era is the corpus state.
    """
    if not DISK.is_file():
        pytest.skip("vendor/ouroboros-consensus is not checked out")
    tele = decode_disk_ledger_state(DISK.read_bytes())
    return TickedHardForkLedgerState(
        TRANSITION_IMPOSSIBLE, HardForkState(tele.past, Current(tele.current.current_start, state))
    )


def _cfg() -> HardForkLedgerConfig:
    """The Cardano shape of the Haskell N2C ``LedgerConfig`` golden; placeholder per-era configs
    (``completeLedgerConfig''`` of one that is neither Byron's nor Shelley's is ``id``, and
    the stand-in reads its globals from the corpus sink).
    """
    from vibe.cardano.binary.reader import CborReader
    from vibe.cardano.consensus.hardfork.history import era_params as ep
    from vibe.cardano.consensus.hardfork.history.summary import Shape

    r = CborReader(LEDGER_CONFIG.read_bytes())
    assert r.decode_list_len() == 2 and r.decode_list_len() == 8
    shape = Shape(tuple(ep.decode_era_params_from(r) for _ in range(8)))
    return HardForkLedgerConfig(shape, tuple(object() for _ in range(8)))


def _accepted(pv: int, shard: int) -> list[tuple[dict, Any]]:
    """The shard's generated cases Haskell accepts at ``pv``, each with vibe's ``ValidatedTx``."""
    from vibe.cardano.ledger.api import mempool

    here = _prepared(pv)
    verdicts = tx_corpus.load_verdicts(pv)
    out = []
    for r in ROWS[shard * tx_corpus.SHARD : (shard + 1) * tx_corpus.SHARD]:
        if r["family"] != "generated" or r["kind"] in PHASE2:
            continue
        if tx_corpus.state_key(r) is not None:
            continue  # the batch is reapplied on the tick; setup-state cases are not on it
        if verdicts[r["n"]]["stage"] != "accepted":
            continue
        tx = txdiff._decode_conway_tx(bytes.fromhex(r["cbor"]))
        applied = mempool.apply_tx_with_full_validation(here.globals, here.env, here.start, tx)
        assert not isinstance(applied, mempool.ApplyTxError), r["n"]
        out.append((r, StandInShelleyValidatedTx(tx.tx_id(), applied[1])))
    return out


def _hfc_reapply(sink: tx_corpus.CorpusLibrarySink, batch: list[Any]) -> tuple[Any, Any]:
    """The HFC ``reapplyTxs`` and the stand-in era's own, on the same batch."""
    era = StandInConwayMempool(sink)
    vtxs = [
        (hfm.HardForkValidatedGenTx(CONWAY, v), ("tk", i), ("df", i)) for i, v in enumerate(batch)
    ]
    with hfm.with_era_ledger_supports_mempool({CONWAY: era}):  # type: ignore[dict-item]
        hfc = hfm.reapply_txs(_cfg(), tx_corpus.MEMPOOL_SLOT, vtxs, _ticked(sink.start))
    own = era.reapply_txs(
        None,
        tx_corpus.MEMPOOL_SLOT,
        [(v, (), (("df", i), ("tk", i))) for i, v in enumerate(batch)],
        sink.start,
    )
    return hfc, own


def _assert_injected(hfc: Any, own: Any) -> None:
    era = CardanoEra.CONWAY
    assert [(x.get_invalidated, x.get_reason) for x in hfc.invalidated_txs] == [
        (x.get_invalidated, hfm.HardForkApplyTxErrFromEra(era, x.get_reason))
        for x in own.invalidated_txs
    ]
    assert hfc.validated_txs == tuple(
        (hfm.HardForkValidatedGenTx(CONWAY, v), tk, df) for v, _, (df, tk) in own.validated_txs
    )
    assert hfc.resulting_state.per_era.current.current_state == own.resulting_state


@pytest.mark.parametrize(
    ("pv", "shard"),
    [(pv, s) for pv in PVS for s in SHARDS],
    ids=[f"pv{pv}-{s:02d}" for pv in PVS for s in SHARDS],
)
def test_hfc_reapply_is_the_era_reapply_on_every_accepted_case(pv: int, shard: int) -> None:
    here = _prepared(pv)
    there = _prepared(next(p for p in PVS if p != pv))
    v_there = tx_corpus.load_verdicts(there.pv)
    for r, v in _accepted(pv, shard):
        # The same state: validated again, the era's verdict injected.
        hfc, own = _hfc_reapply(here, [v])
        _assert_injected(hfc, own)
        assert len(hfc.validated_txs) == 1 and hfc.invalidated_txs == (), r["n"]
        # The other version's state: Haskell's applyTx verdict there.
        hfc, own = _hfc_reapply(there, [v])
        _assert_injected(hfc, own)
        h = v_there[r["n"]]
        if h["stage"] == "accepted":
            assert len(hfc.validated_txs) == 1, (r["n"], hfc.invalidated_txs)
        elif h["mempool_stage"] == "applyTx":
            ((inv,),) = (hfc.invalidated_txs,)
            assert inv.get_reason.era == CardanoEra.CONWAY
            assert inv.get_reason.error.to_cbor().hex() == h["err"], r["n"]
            assert inv.get_invalidated.tx_id == v.tx_id


@pytest.mark.parametrize("pv", PVS)
def test_hfc_reapply_of_one_batch_keeps_the_era_order(pv: int) -> None:
    """One batch of the first shard with accepted cases: the era's fold threads the state,
    so later conflicting cases may be invalidated; the HFC gives the same, in order.
    """
    batch = next(b for s in SHARDS if (b := [v for _, v in _accepted(pv, s)]))
    hfc, own = _hfc_reapply(_prepared(pv), batch)
    _assert_injected(hfc, own)
    assert len(hfc.validated_txs) + len(hfc.invalidated_txs) == len(batch)
