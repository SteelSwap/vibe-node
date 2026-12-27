"""The Shelley ledger glue (m7.4.25): ``IsLedger``/``ApplyBlock``/``GetBlockKeySets`` of
``ShelleyBlock`` over Conway's real rules.

Haskell (ouroboros-consensus-cardano 11.2.4,
``src/shelley/Ouroboros/Consensus/Shelley/Ledger/Ledger.hs``, ``LL`` below):
``applyChainTickLedgerResult`` (LL:541-577), ``applyBlockLedgerResultWithValidation``
(LL:600-611), ``reapplyBlockLedgerResult`` (LL:615-616), ``getBlockKeySets``
(LL:618-627), ``ShelleyReapplyException`` (LL:629-637), ``applyHelper`` (LL:639-721);
``Shelley/Ledger/Mempool.hs`` ``getTransactionKeySets`` (:219-223); cardano-ledger
``neededTxInsForBlock`` (libs/cardano-ledger-core/src/Cardano/Ledger/Block.hs:90-109)
and ``babbageAllInputsTxBodyF`` (eras/babbage/impl/src/Cardano/Ledger/Babbage/TxBody.hs:228-236).

Haskell evidence: the frozen m7.0.11a block vectors (tests/conformance/vectors/block,
recorded by the e5 ledger oracle from a Haskell 11.2.4 devnet): the Haskell ledger
snapshot at slot 0, the chain's blocks, and Haskell's verdict and ``ExtLedgerState``
digest for each case. The byte-for-byte replay of the whole chain and every case is
the block differential's (tests/conformance/differential/block); the tests here pin
each decision of the glue on its own.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Version
from vibe.cardano.consensus.blockchain_time import SlotLength
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.combinator import ledger as hfl
from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
from vibe.cardano.consensus.hardfork.history.epoch_info import FixedEpochInfo
from vibe.cardano.consensus.ledger.extended import (
    ComputeLedgerEvents,
    ExtValidationErrorLedger,
    LedgerResult,
    tick_then_apply,
    tick_then_reapply,
)
from vibe.cardano.consensus.ledger.tables import InMemoryUTxOTables
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
    HardForkBlock,
    hard_fork_block,
)
from vibe.cardano.consensus.shelley import ledger as sl
from vibe.cardano.consensus.shelley.block import get_header
from vibe.cardano.consensus.shelley.mempool import get_transaction_key_sets
from vibe.cardano.core_types import TxId, TxIn
from vibe.cardano.ledger.core.tx_out import CompactTxOut
from vibe.cardano.ledger.eras.block import Block, decode_block, needed_tx_ins_for_block
from vibe.cardano.ledger.eras.conway.governance.state import ConwayGovState
from vibe.cardano.ledger.eras.conway.tx_body import all_inputs_tx_body
from vibe.cardano.ledger.eras.shelley.api import validation as v
from vibe.cardano.ledger.small_steps import VALIDATE_ALL, ValidateNone
from vibe.cardano.serialization.cardano_block import CardanoBlock
from vibe.cardano.serialization.gentx import GenTx
from vibe.cardano.storage.ledger_db import ext_ledger as xl

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[4]
VECTORS = ROOT / "tests/conformance/vectors/block"
CHAIN = VECTORS / "devnet-conway-chain"
CONWAY = CardanoEra.CONWAY
EVS = ComputeLedgerEvents.OmitLedgerEvents
EPOCH = 500  # the devnet's epochLength (env/shelley-genesis.json); slots of 0.1 s


class _Blk(HardForkBlock):
    """A ``HardForkBlock`` with ``getHeader``, as ChainSel's ``HardForkDbBlock`` (m7.6.9b) has."""

    def get_header(self) -> HardForkHeader:
        return HardForkHeader(self.era_index, get_header(self.block))


def _ledger_block(raw: bytes) -> Block:
    def dec(d: Any) -> Block:
        d.decode_list_len_or_indef()
        assert d.decode_word() == 7  # Conway's disk tag
        return decode_block(d, "Conway")

    return decode_full(Version(9), "CardanoBlock", dec, raw)


def _blk(raw: bytes) -> _Blk:
    hb = hard_fork_block(int(CONWAY), _ledger_block(raw))
    return _Blk(hb.era_index, hb.block)


@pytest.fixture(scope="module")
def chain() -> list[Any]:
    from vibe.tools.conformance.blockdiff import read_immutable

    return read_immutable(CHAIN / "immutable")


@pytest.fixture(scope="module")
def sink() -> Any:
    from vibe.tools.conformance.blockdiff import LibraryExtLedgerSink

    return LibraryExtLedgerSink(CHAIN / "env/configuration.yaml")


@pytest.fixture(scope="module")
def ext0(sink: Any) -> Any:
    """The Haskell ``ExtLedgerState`` at slot 0 (db-analyser, 11.2.4)."""
    listed = json.loads((CHAIN / "chain.json").read_text())
    return sink.load(CHAIN / "snapshot" / listed["snapshots"][0]["snapshot"])


@pytest.fixture(scope="module")
def ext_cfg(sink: Any) -> Any:
    return sink._ext_cfg()


@pytest.fixture(scope="module")
def cfg(ext_cfg: Any) -> sl.ShelleyLedgerConfig:
    """Conway's complete ledger config: the devnet's fixed 500-slot epochs."""
    lc = ext_cfg.top_level_config.ledger.per_era[CONWAY].shelley_ledger_config
    g = dataclasses.replace(
        lc.shelley_ledger_globals, epoch_info=FixedEpochInfo(EPOCH, SlotLength(Fraction(1, 10)))
    )
    return dataclasses.replace(lc, shelley_ledger_globals=g)


@pytest.fixture(scope="module")
def st0(ext0: Any) -> sl.ShelleyLedgerState:
    return ext0.ledger_state.current.current_state


@pytest.fixture(scope="module")
def cases() -> list[Any]:
    from vibe.tools.conformance.blockdiff import load_cases

    return load_cases(VECTORS / "verdicts.jsonl")


def _case(cases: list[Any], name: str) -> Any:
    return next(c for c in cases if c.case_id == name)


def _foreign_block(chain: list[Any]) -> Block:
    """The chain's block 1 with the foreign body (a real preview Conway transaction)."""
    from vibe.cardano.ledger.eras.alonzo.block_body import decode_alonzo_block_body

    raw = (CHAIN / "foreign-body.cbor").read_bytes()
    body = decode_full(Version(9), "BlockBody", decode_alonzo_block_body, raw)
    return dataclasses.replace(_ledger_block(chain[1].raw), block_body=body)


def _tx_out(coin: int) -> CompactTxOut:
    # ``TxOutCompact'``: tag 0, a 29-byte enterprise address, ada-only value.
    return CompactTxOut(bytes([0, 29, 0x60]) + bytes(28) + bytes([0, coin]))


def _ticked(cfg: Any, st: Any, slot: int, **changes: Any) -> sl.TickedShelleyLedgerState:
    ticked = sl.CONWAY_LEDGER.apply_chain_tick_ledger_result(EVS, cfg, slot, st).lr_result
    return dataclasses.replace(ticked, **changes) if changes else ticked


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_conway_is_registered_in_the_hfc_dispatch() -> None:
    """``_REAL_ERA_LEDGERS`` holds Conway's ``ShelleyBlock`` instance (m7.4.25)."""
    assert hfl.era_ledger(CONWAY) is sl.CONWAY_LEDGER
    assert hfl._REAL_ERA_LEDGERS == {CONWAY: sl.CONWAY_LEDGER}


# ---------------------------------------------------------------------------
# applyChainTickLedgerResult (LL:541-577)
# ---------------------------------------------------------------------------


def test_the_tick_resets_the_transition_only_on_a_new_epoch(cfg: Any, st0: Any) -> None:
    """``isNewEpoch ei (shelleyTipSlotNo <$> tip) slot``: 0 from the first slot of the
    next epoch, the count kept before it (LL:553-559); the tip is kept and the ticked
    tables are ``emptyLedgerTables`` (LL:561-563).
    """
    st = dataclasses.replace(st0, shelley_ledger_transition=sl.ShelleyTransitionInfo(7))
    same = sl.CONWAY_LEDGER.apply_chain_tick_ledger_result(EVS, cfg, EPOCH - 1, st)
    assert same.lr_events == ()
    assert same.lr_result.ticked_shelley_ledger_transition == sl.ShelleyTransitionInfo(7)
    assert same.lr_result.unticked_shelley_ledger_tip == st0.shelley_ledger_tip
    assert same.lr_result.ticked_shelley_ledger_tables is None
    nxt = sl.CONWAY_LEDGER.apply_chain_tick_ledger_result(EVS, cfg, EPOCH, st).lr_result
    assert nxt.ticked_shelley_ledger_transition == sl.ShelleyTransitionInfo(0)
    assert nxt.unticked_shelley_ledger_tip == st0.shelley_ledger_tip


def test_the_tick_runs_tick_on_the_typed_new_epoch_state(cfg: Any, st0: Any) -> None:
    """``SL.applyTickNoEvents globals nes slot`` (Validation.hs:186-193): across the
    boundary NEWEPOCH runs (``nesEL`` 0 to 1); the snapshot's undecoded gov state is
    typed first, as Haskell's always is.
    """
    nes0 = st0.shelley_ledger_state
    assert not isinstance(nes0.nes_es.es_l_state.ls_utxo_state.utxos_gov_state, ConwayGovState)
    within = _ticked(cfg, st0, EPOCH - 1).ticked_shelley_ledger_state
    assert within.nes_el == nes0.nes_el == 0
    gov = within.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    assert isinstance(gov, ConwayGovState)
    crossed = _ticked(cfg, st0, EPOCH).ticked_shelley_ledger_state
    assert crossed.nes_el == 1
    from vibe.cardano.consensus.shelley.snapshot_codec import with_typed_gov_state_nes

    assert crossed == v.apply_tick_no_events(
        cfg.shelley_ledger_globals, with_typed_gov_state_nes(CONWAY, nes0), EPOCH
    )


def test_tick_then_apply_crosses_the_epoch_boundary_to_haskells_state(
    ext_cfg: Any, ext0: Any, chain: list[Any], cases: list[Any]
) -> None:
    """``tickThenApply`` ticks to the block's slot before BBODY (Ledger/Abstract.hs:202-221):
    from Haskell's slot-0 snapshot, blocks 1 to 40 (block 40, slot 505, is the first of
    epoch 1) end in the ``ExtLedgerState`` Haskell wrote, byte for byte (its sha256 in
    the verdict vectors), in both ``tickThenApply`` and ``tickThenReapply``.
    """
    from vibe.cardano.consensus.ledger.snapshot import encode_ext_ledger_state_file

    for mode, f in (("validate", tick_then_apply), ("reapply", tick_then_reapply)):
        want = {
            c.block: c.haskell.digests["ext_ledger_state"]
            for c in cases
            if c.kind == "valid" and c.mode == mode
        }
        st = ext0
        for b in chain[1:41]:
            st = f(EVS, ext_cfg, _blk(b.raw), st)
        assert chain[40].slot == 505
        assert hashlib.sha256(encode_ext_ledger_state_file(st)).hexdigest() == want[40], mode


# ---------------------------------------------------------------------------
# applyHelper (LL:639-721)
# ---------------------------------------------------------------------------


def test_the_block_sets_the_tip(cfg: Any, st0: Any, chain: list[Any]) -> None:
    """``shelleyLedgerTip = NotOrigin ShelleyTip {blockNo, blockSlot, blockHash}`` (LL:684-690)."""
    blk = _blk(chain[1].raw)
    res = sl.CONWAY_LEDGER.apply_block_ledger_result(EVS, cfg, blk, _ticked(cfg, st0, 5))
    assert isinstance(res, LedgerResult) and res.lr_events == ()
    hdr = blk.get_header().get_header_fields()
    assert res.lr_result.shelley_ledger_tip == sl.ShelleyTip(5, 1, bytes(hdr.hash))


@pytest.mark.parametrize(
    ("window", "counted"),
    [
        ((EPOCH - 16) // 2, True),  # deadline == the block's slot (16): counted (>=)
        ((EPOCH - 16) // 2 + 1, True),  # deadline before the block
        ((EPOCH - 16) // 2 - 1, False),  # deadline after the block
        (300, False),  # the devnet's, epoch 0: 500 - 600 wraps as Word64, never reached
    ],
)
def test_after_voting_counts_blocks_at_or_after_the_voting_deadline(
    cfg: Any, st0: Any, chain: list[Any], window: int, counted: bool
) -> None:
    """``(if blockSlot blk >= votingDeadline then succ else id)`` with ``votingDeadline =
    subSlots (2 * swindow) startOfNextEpoch`` (LL:698, :706-721); ``subSlots``'s ``assert`` is
    off in release builds, so a window past the epoch start wraps (the devnet's epoch 0;
    from epoch 1 its deadline is before the epoch's first slot and every block counts,
    :func:`test_after_voting_is_haskells_at_every_stored_snapshot`).
    """
    blk = _blk(chain[3].raw)
    assert chain[3].slot == 16
    ticked = _ticked(cfg, st0, 16, ticked_shelley_ledger_transition=sl.ShelleyTransitionInfo(5))
    g = dataclasses.replace(cfg.shelley_ledger_globals, stability_window=window)
    res = sl.CONWAY_LEDGER.apply_block_ledger_result(
        EVS, dataclasses.replace(cfg, shelley_ledger_globals=g), blk, ticked
    )
    assert res.lr_result.shelley_ledger_transition == sl.ShelleyTransitionInfo(6 if counted else 5)


def test_after_voting_is_haskells_at_every_stored_snapshot(sink: Any, chain: list[Any]) -> None:
    """Haskell's own count: in each db-analyser snapshot of the frozen chain,
    ``shelleyAfterVoting`` is the number of the epoch's blocks up to the snapshot, and the
    glue's replay from slot 0 reaches the same count.

    The devnet's ``2 * stabilityWindow`` (600 slots, ``3k/f`` with k = 5, f = 0.05) is longer
    than its 500-slot epochs, so ``votingDeadline = subSlots 600 startOfNextEpoch`` is
    before the epoch's first slot from epoch 1 on (every block counts, LL:698) and wraps
    as ``Word64`` in epoch 0 (no block counts); the tick resets the count at each epoch
    (LL:553-559). Haskell: ``applyHelper`` (LL:639-721).
    """
    listed = json.loads((CHAIN / "chain.json").read_text())
    snaps = {s["slot"]: s["snapshot"] for s in listed["snapshots"]}
    st = sink.load_state(CHAIN / "snapshot" / snaps[0])
    seen = {}
    for b in chain[1:]:
        st = sink.apply(st, b.raw, "validate").state
        if b.slot in snaps:
            seen[b.slot] = st.ext.ledger_state.current.current_state.shelley_ledger_transition
    assert sorted(seen) == [671, 1293, 1812]
    for slot, got in seen.items():
        haskell = sink.load(CHAIN / "snapshot" / snaps[slot]).ledger_state.current.current_state
        start = slot // EPOCH * EPOCH
        in_epoch = sum(1 for b in chain[1:] if start <= b.slot <= slot)
        assert haskell.shelley_ledger_transition == sl.ShelleyTransitionInfo(in_epoch), slot
        assert got == haskell.shelley_ledger_transition, slot
        assert in_epoch > 0


def test_the_block_runs_on_the_stowed_values_and_returns_them_unstowed(
    cfg: Any, st0: Any, chain: list[Any]
) -> None:
    """``stowLedgerTables`` puts the ticked tables into ``utxosUtxo``; the result's UTxO
    is ``unstowLedgerTables``'d back out (LL:661-665, :682; ``slUtxoL`` LL:494-501).
    """
    k = TxIn(TxId(bytes([9]) * 32), 0)
    vals = InMemoryUTxOTables({k: _tx_out(7)})
    ticked = _ticked(cfg, st0, 5, ticked_shelley_ledger_tables=vals)
    res = sl.CONWAY_LEDGER.apply_block_ledger_result(EVS, cfg, _blk(chain[1].raw), ticked)
    new = res.lr_result
    assert dict(xl.iter_values(new.shelley_ledger_tables)) == {k: _tx_out(7)}
    assert new.shelley_ledger_state.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo == {}


def test_a_rejected_block_is_the_block_transition_error_wrapped_by_era(
    ext_cfg: Any, ext0: Any, cfg: Any, st0: Any, chain: list[Any], cases: list[Any]
) -> None:
    """``LedgerErr = SL.BlockTransitionError era`` (LL:539) is the ``Left`` of
    ``applyBlockLedgerResultWithValidation`` (``liftEither``, LL:600-602); the HFC wraps
    it as ``HardForkLedgerErrorFromEra`` and ``applyHelper`` as
    ``ExtValidationErrorLedger``: Haskell's verdict path of ``body_indefinite/1``.
    """
    c = _case(cases, "body_indefinite/1")
    assert list(c.haskell.err_path) == [
        "ExtValidationErrorLedger",
        "HardForkLedgerErrorFromEra",
        "conway",
        "BlockTransitionErrorInternal",
        "InvalidBodyHashBBODY",
    ]
    foreign = (CHAIN / "foreign-body.cbor").read_bytes()
    blk = _blk(c.block_bytes(chain, foreign))
    left = sl.CONWAY_LEDGER.apply_block_ledger_result(EVS, cfg, blk, _ticked(cfg, st0, 5))
    assert isinstance(left, v.BlockTransitionError)
    assert [type(f).__name__ for f in left.failures] == [
        "InvalidBodyHashBBODY",
        "WrongBlockBodySizeBBODY",
    ]
    with pytest.raises(ExtValidationErrorLedger) as ei:
        tick_then_apply(EVS, ext_cfg, blk, ext0)
    err = ei.value.error
    assert isinstance(err, hfl.HardForkLedgerErrorFromEra)
    assert err.era == CONWAY and err.error == left


def test_reapply_runs_no_check(
    ext_cfg: Any, ext0: Any, cfg: Any, st0: Any, chain: list[Any], cases: list[Any]
) -> None:
    """``reapplyBlockLedgerResult`` is ``ValidateNone`` (Ledger/Abstract.hs:127-139,
    :161-171): the block BBODY rejects under ``ValidateAll`` reapplies without a
    ``Left``, at the era and through ``tickThenReapply``.
    """
    foreign = (CHAIN / "foreign-body.cbor").read_bytes()
    blk = _blk(_case(cases, "body_indefinite/1").block_bytes(chain, foreign))
    res = sl.CONWAY_LEDGER.reapply_block_ledger_result(EVS, cfg, blk, _ticked(cfg, st0, 5))
    assert isinstance(res, LedgerResult)
    assert res.lr_result.shelley_ledger_tip.shelley_tip_slot_no == 5
    new = tick_then_reapply(EVS, ext_cfg, blk, ext0)
    assert new.ledger_state.current.current_state.shelley_ledger_tip.shelley_tip_slot_no == 5


def test_a_reapply_left_is_the_shelley_reapply_exception(
    cfg: Any, st0: Any, chain: list[Any]
) -> None:
    """``defaultReapplyBlockLedgerResult (throw . ShelleyReapplyException)`` (LL:615-637):
    a ``Left`` (impossible for a block applied before) is thrown, ``show``n as
    ``(ShelleyReapplyException <err>)``; the policy is ``ValidateNone``.
    """
    seen: list[Any] = []
    bte = v.BlockTransitionError(("boom",))

    @dataclasses.dataclass(frozen=True, slots=True)
    class _Left(sl.ShelleyEraLedger):
        def apply_block_ledger_result_with_validation(self, policy: Any, *_a: Any) -> Any:
            seen.append(policy)
            return bte

    with pytest.raises(sl.ShelleyReapplyException) as ei:
        _Left(CONWAY).reapply_block_ledger_result(
            EVS, cfg, _blk(chain[1].raw), _ticked(cfg, st0, 5)
        )
    assert ei.value.error is bte
    assert str(ei.value).startswith("(ShelleyReapplyException ") and str(ei.value).endswith(")")
    assert [type(p) for p in seen] == [ValidateNone]


def test_apply_with_validation_passes_the_policy_through(
    cfg: Any, st0: Any, chain: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``applyBlockEitherNoEvents doValidate`` (LL:604-611): the caller's policy reaches BBODY."""
    seen: list[Any] = []
    real = v.apply_block_either_no_events

    def spy(policy: Any, *a: Any, **k: Any) -> Any:
        seen.append(policy)
        return real(policy, *a, **k)

    monkeypatch.setattr(v, "apply_block_either_no_events", spy)
    blk, ticked = _blk(chain[1].raw), _ticked(cfg, st0, 5)
    sl.CONWAY_LEDGER.apply_block_ledger_result(EVS, cfg, blk, ticked)
    sl.CONWAY_LEDGER.apply_block_ledger_result_with_validation(
        ValidateNone(), EVS, cfg, blk, ticked
    )
    assert seen[0] is VALIDATE_ALL and isinstance(seen[1], ValidateNone)


# ---------------------------------------------------------------------------
# The block's table keys
# ---------------------------------------------------------------------------


class _Body:
    def __init__(self, tx_id: bytes, spend: set[Any], coll: set[Any], ref: set[Any]) -> None:
        self._id = TxId(tx_id)
        self.raw = dataclasses.make_dataclass(
            "Raw", ["spend_inputs", "collateral_inputs", "reference_inputs"]
        )(frozenset(spend), frozenset(coll), frozenset(ref))

    def tx_id(self) -> TxId:
        return self._id


def test_needed_tx_ins_drop_the_outputs_of_the_blocks_own_transactions(
    chain: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``Set.filter isNotNewInput (Set.unions allInputsTxBodyF)``: spending, collateral and
    reference inputs of every transaction, less those whose ``TxId`` is one of the
    block's (Block.hs:99-109), a later transaction's as well as an earlier one's
    (``newTxIds`` is every body of the block).
    """
    from vibe.cardano.ledger.eras.conway.rules import bbody

    a, b = bytes([1]) * 32, bytes([2]) * 32
    old = [TxIn(TxId(bytes([7]) * 32), i) for i in range(4)]
    txs = (
        type("T", (), {"body": _Body(a, {old[0]}, {old[1], TxIn(TxId(b), 0)}, {old[2]})})(),
        type("T", (), {"body": _Body(b, {TxIn(TxId(a), 0)}, set(), {old[3], TxIn(TxId(a), 1)})})(),
    )
    monkeypatch.setattr(bbody, "tx_seq_block_body", lambda _body: txs)
    blk = _foreign_block(chain)
    assert needed_tx_ins_for_block(blk, "Conway") == frozenset(old)


def test_needed_tx_ins_of_a_real_body_are_its_transactions_inputs(chain: list[Any]) -> None:
    """The foreign body's one transaction: its spending, collateral and reference inputs
    (``babbageAllInputsTxBodyF``); a body without transactions needs none.
    """
    from vibe.cardano.ledger.eras.conway.rules.bbody import tx_seq_block_body

    blk = _foreign_block(chain)
    (tx,) = tx_seq_block_body(blk.block_body)
    raw = tx.body.raw
    assert raw.spend_inputs and raw.collateral_inputs
    want = raw.spend_inputs | raw.collateral_inputs | raw.reference_inputs
    assert all_inputs_tx_body(tx.body) == want
    assert needed_tx_ins_for_block(blk, "Conway") == want
    assert needed_tx_ins_for_block(_ledger_block(chain[1].raw), "Conway") == frozenset()
    with pytest.raises(NotImplementedError, match="m7.1.15"):
        needed_tx_ins_for_block(blk, "Babbage")
    assert needed_tx_ins_for_block(_ledger_block(chain[1].raw), "Babbage") == frozenset()


def test_get_block_key_sets_of_every_block_form(chain: list[Any]) -> None:
    """``getBlockKeySets = neededTxInsForBlock . shelleyBlockRaw`` (LL:618-627) through the
    HFC's per-era dispatch (HardFork/Combinator/Ledger.hs:286-296): a ``HardForkBlock``,
    its ``ShelleyBlock`` and the raw ``CardanoBlock`` give the same keys.
    """
    from vibe.cardano.binary.encoder import Encoder
    from vibe.cardano.ledger.eras.block import encode_block

    blk = _foreign_block(chain)
    hb = hard_fork_block(int(CONWAY), blk)
    want = needed_tx_ins_for_block(blk, "Conway")
    assert want
    assert xl.get_block_key_sets(hb) == want
    assert sl.CONWAY_LEDGER.get_block_key_sets(hb.block) == want
    e = Encoder(Version(9))
    encode_block(e, blk)
    raw = CardanoBlock(int(CONWAY), e.result())
    assert xl.get_block_key_sets(raw) == want
    assert sl.era_shelley_block(CONWAY, raw).shelley_block_raw.block_body.hash == (
        blk.block_body.hash
    )
    with pytest.raises(TypeError, match="not a CONWAY block"):
        sl.era_shelley_block(CONWAY, HardForkHeader(int(CONWAY), None))


def test_get_transaction_key_sets_is_all_inputs(chain: list[Any]) -> None:
    """``getTransactionKeySets (ShelleyTx _ tx) = tx ^. bodyTxL . allInputsTxBodyF``
    (Mempool.hs:219-223); a pre-Conway ``GenTx`` has no transaction type here.
    """
    from vibe.cardano.ledger.eras.conway.rules.bbody import tx_seq_block_body

    (tx,) = tx_seq_block_body(_foreign_block(chain).block_body)
    gtx = GenTx(int(CONWAY), tx.tx_id(), tx)
    assert get_transaction_key_sets(gtx) == all_inputs_tx_body(tx.body)
    with pytest.raises(NotImplementedError, match="m7.1.15"):
        get_transaction_key_sets(GenTx(int(CardanoEra.BABBAGE), tx.tx_id(), tx))


# ---------------------------------------------------------------------------
# tickThenApply's tables (Ledger/Abstract.hs:202-242)
# ---------------------------------------------------------------------------


def test_tick_then_apply_hands_the_block_the_states_values(
    ext_cfg: Any, ext0: Any, chain: list[Any]
) -> None:
    """``applyDiffForKeys l (getBlockKeySets blk) (lrResult lrTick)``: the tick runs without
    tables, and the values the state carries reach the block (a Shelley tick has no
    diffs), so the result carries them after the block.
    """
    k = TxIn(TxId(bytes([9]) * 32), 0)
    cur = ext0.ledger_state.current
    era_st = dataclasses.replace(
        cur.current_state, shelley_ledger_tables=InMemoryUTxOTables({k: _tx_out(7)})
    )
    st = dataclasses.replace(
        ext0,
        ledger_state=dataclasses.replace(
            ext0.ledger_state, current=dataclasses.replace(cur, current_state=era_st)
        ),
    )
    for f in (tick_then_apply, tick_then_reapply):
        new = f(EVS, ext_cfg, _blk(chain[1].raw), st)
        tables = new.ledger_state.current.current_state.shelley_ledger_tables
        assert dict(xl.iter_values(tables)) == {k: _tx_out(7)}
